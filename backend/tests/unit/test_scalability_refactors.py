"""Unit tests for scalability and infrastructure-hardening refactors."""

from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    exponential_backoff_with_jitter,
)
from app.core.compression import CompressionMiddleware
from app.core.http_client import close_http_clients, get_http_client
from app.core.rate_limit import check_local_window, get_client_ip
from app.core.websocket_manager import ConnectionManager
from app.database.redis_client import InMemoryCache


def test_circuit_breaker_lifecycle():
    cb = CircuitBreaker("test-svc", failure_threshold=2, recovery_timeout_seconds=1.0)
    assert cb.state is CircuitState.CLOSED
    cb.ensure_allowed()

    cb.record_failure()
    assert cb.state is CircuitState.CLOSED

    cb.record_failure()
    assert cb.state is CircuitState.OPEN
    with pytest.raises(CircuitOpenError):
        cb.ensure_allowed()

    # Simulate timeout elapsed
    cb._opened_at = time.monotonic() - 2.0
    assert cb.state is CircuitState.HALF_OPEN
    cb.ensure_allowed()
    cb.record_success()
    assert cb.state is CircuitState.CLOSED


def test_exponential_backoff_with_jitter_bounds():
    for attempt in range(5):
        delay = exponential_backoff_with_jitter(attempt, base_seconds=1.0, cap_seconds=8.0)
        assert 0.25 <= delay <= 8.0


async def test_shared_http_client_reused_and_closed():
    c1 = get_http_client()
    c2 = get_http_client()
    assert c1 is c2
    await close_http_clients()
    c3 = get_http_client()
    assert c3 is not c1
    await close_http_clients()


def test_get_client_ip_respects_trusted_proxy_count(monkeypatch):
    from app.core import rate_limit

    req = SimpleNamespace(
        client=SimpleNamespace(host="10.0.0.1"),
        headers={"x-forwarded-for": "1.2.3.4, 203.0.113.5, 10.0.0.2"},
    )
    monkeypatch.setattr(
        rate_limit, "get_settings", lambda: SimpleNamespace(TRUSTED_PROXY_COUNT=0)
    )
    assert get_client_ip(req) == "10.0.0.1"

    monkeypatch.setattr(
        rate_limit, "get_settings", lambda: SimpleNamespace(TRUSTED_PROXY_COUNT=2)
    )
    # Anti-spoofing: ignores leftmost attacker-injected IP "1.2.3.4"
    assert get_client_ip(req) == "203.0.113.5"


def test_local_rate_limit_window_blocks_excess():
    key = f"test-local-{time.monotonic_ns()}"
    allowed1, rem1, _ = check_local_window(key, requests=2, window=60)
    allowed2, rem2, _ = check_local_window(key, requests=2, window=60)
    allowed3, rem3, retry_after = check_local_window(key, requests=2, window=60)
    assert (allowed1, rem1) == (True, 1)
    assert (allowed2, rem2) == (True, 0)
    assert allowed3 is False and rem3 == 0 and retry_after >= 1


async def test_compression_middleware_spills_large_stream_uncompressed():
    big_chunk = b"a" * 1024
    messages = []

    async def app(scope, receive, send):
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": big_chunk, "more_body": True})
        await send({"type": "http.response.body", "body": big_chunk, "more_body": False})

    async def send(msg):
        messages.append(msg)

    mw = CompressionMiddleware(app, minimum_size=128, max_buffer_bytes=1500)
    scope = {"type": "http", "method": "GET", "headers": [(b"accept-encoding", b"br, gzip")]}
    await mw(scope, lambda: None, send)

    start = messages[0]
    hdrs = {k.lower(): v for k, v in start["headers"]}
    assert b"content-encoding" not in hdrs
    body = b"".join(m.get("body", b"") for m in messages[1:])
    assert body == big_chunk * 2


async def test_in_memory_cache_bounds_all_keyspaces():
    cache = InMemoryCache(max_keys=3)
    for i in range(6):
        await cache.set(f"s:{i}", f"v:{i}", ex=60)
        await cache.hincrby(f"h:{i}", "f", 1)
        await cache.sadd(f"set:{i}", "m")
    assert len(cache.store) <= 3
    assert len(cache.hash_store) <= 3
    assert len(cache.set_store) <= 3


class _FakeWS:
    def __init__(self, host: str, send_side_effect=None):
        self.client = SimpleNamespace(host=host)
        self.headers = {}
        self.accept = AsyncMock()
        self.send_text = AsyncMock(side_effect=send_side_effect)
        self.close = AsyncMock()


async def test_ws_manager_fanout_deduplicates_exact_and_base_symbol():
    mgr = ConnectionManager()
    sent: list[str] = []

    ws = _FakeWS("198.51.100.1", send_side_effect=lambda msg: sent.append(msg))
    await mgr.connect(ws)
    await mgr.subscribe(ws, "market:RELIANCE.NS")
    await mgr.subscribe(ws, "market:RELIANCE")

    await mgr._fanout_tick("RELIANCE.NS", {"type": "tick", "symbol": "RELIANCE.NS", "price": 2500})
    assert len(sent) == 1
    assert json.loads(sent[0])["symbol"] == "RELIANCE.NS"

    # Second disconnect must not underflow IP counters
    await mgr.disconnect(ws)
    await mgr.disconnect(ws)
    assert "198.51.100.1" not in mgr._ip_counts
    await mgr.shutdown()


async def test_ws_manager_drops_socket_after_consecutive_timeouts():
    mgr = ConnectionManager()

    async def slow_send(_msg):
        await asyncio.sleep(5)

    ws = _FakeWS("198.51.100.2", send_side_effect=slow_send)
    await mgr.connect(ws)
    await mgr.subscribe(ws, "market:TCS.NS")

    for _ in range(3):
        await mgr._broadcast_to_sockets([ws], '{"type":"tick"}')

    assert ws not in mgr._heartbeats
    assert mgr.channel_count("market:TCS.NS") == 0
    await mgr.shutdown()
