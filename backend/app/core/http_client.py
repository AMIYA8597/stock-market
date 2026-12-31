"""Shared pooled ``httpx.AsyncClient`` registry (per event loop).

Reusing persistent HTTP/1.1 keep-alive connections avoids TCP/TLS handshake
overhead and ephemeral-port exhaustion under high concurrency. Per-loop keying
keeps Celery tasks and test suites running on different event loops isolated.
"""

from __future__ import annotations

import asyncio
from typing import Final

import httpx

DEFAULT_TIMEOUT_SECONDS: Final[float] = 10.0
DEFAULT_CONNECT_TIMEOUT_SECONDS: Final[float] = 5.0
DEFAULT_POOL_TIMEOUT_SECONDS: Final[float] = 5.0
DEFAULT_MAX_CONNECTIONS: Final[int] = 100
DEFAULT_MAX_KEEPALIVE: Final[int] = 30

_clients: dict[int, httpx.AsyncClient] = {}


def build_timeout(
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    *,
    connect_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    pool_seconds: float = DEFAULT_POOL_TIMEOUT_SECONDS,
) -> httpx.Timeout:
    """Build an explicit httpx.Timeout with separate connect, read, write, and pool bounds."""
    total = max(0.5, float(timeout_seconds))
    connect = max(0.5, min(float(connect_seconds), total))
    pool = max(0.5, min(float(pool_seconds), total))
    return httpx.Timeout(timeout=total, connect=connect, read=total, write=total, pool=pool)


def get_http_client(
    *,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    connect_timeout_seconds: float = DEFAULT_CONNECT_TIMEOUT_SECONDS,
) -> httpx.AsyncClient:
    """Return a shared ``httpx.AsyncClient`` bound to the running event loop.

    Callers can pass a per-request ``timeout=...`` override to ``client.get`` /
    ``client.post`` without instantiating a new connection pool.
    """
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0

    client = _clients.get(loop_id)
    if client is None or client.is_closed:
        limits = httpx.Limits(
            max_connections=DEFAULT_MAX_CONNECTIONS,
            max_keepalive_connections=DEFAULT_MAX_KEEPALIVE,
            keepalive_expiry=30.0,
        )
        timeout = build_timeout(
            timeout_seconds,
            connect_seconds=connect_timeout_seconds,
            pool_seconds=DEFAULT_POOL_TIMEOUT_SECONDS,
        )
        from app.core.telemetry import httpx_inject_trace_headers

        client = httpx.AsyncClient(
            limits=limits,
            timeout=timeout,
            follow_redirects=False,
            event_hooks={"request": [httpx_inject_trace_headers]},
        )
        _clients[loop_id] = client
    return client


async def close_http_clients() -> None:
    """Close the shared client for the current event loop (and prune closed entries)."""
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        loop_id = 0

    client = _clients.pop(loop_id, None)
    if client is not None and not getattr(client, "is_closed", False):
        await client.aclose()

    for key, other in list(_clients.items()):
        if getattr(other, "is_closed", False):
            _clients.pop(key, None)
