"""Regression tests for the second full-repo audit (2026-12-25).

Each test pins one defect that was present on main and must not come back.
Database, Redis and network access are replaced with small fakes.
"""

from __future__ import annotations

import json
import types

import pytest
from starlette.requests import Request

from app.api.v1 import health
from app.api.v1 import websocket_url as ws

# ─── /api/v1/ready ───────────────────────────────────────────────────────────


class _OkSession:
    async def execute(self, *_a, **_k):
        return None


async def _db_ok():
    yield _OkSession()


async def _db_down():
    raise ConnectionError("db down")
    yield  # pragma: no cover


class _Redis:
    def __init__(self, ok: bool):
        self.ok = ok

    async def ping(self):
        if not self.ok:
            raise ConnectionError("redis down")
        return True


def _settings(redis_url: str, production: bool):
    return types.SimpleNamespace(REDIS_URL=redis_url, is_production=production)


async def _ready(monkeypatch, *, db, redis_ok: bool, redis_url: str, production: bool):
    import app.core.config as config

    monkeypatch.setattr(health, "get_db", db)

    async def _get_redis():
        return _Redis(redis_ok)

    monkeypatch.setattr(health, "get_redis", _get_redis)
    monkeypatch.setattr(config, "get_settings", lambda: _settings(redis_url, production))
    return await health.readiness_check()


def _status(resp):
    if isinstance(resp, dict):
        return 200, resp
    return resp.status_code, json.loads(resp.body)


@pytest.mark.asyncio
async def test_ready_without_redis_configured_is_ready_in_production(monkeypatch):
    # Production intentionally runs with REDIS_URL="" — readiness used to be a
    # permanent 503 there.
    code, body = _status(
        await _ready(monkeypatch, db=_db_ok, redis_ok=False, redis_url="", production=True)
    )
    assert code == 200
    assert body["status"] == "ready"
    assert body["dependencies"]["redis"] == "not_configured"


@pytest.mark.asyncio
async def test_ready_configured_but_unreachable_redis_blocks_production(monkeypatch):
    code, body = _status(
        await _ready(
            monkeypatch, db=_db_ok, redis_ok=False, redis_url="rediss://r:6379", production=True
        )
    )
    assert code == 503
    assert body["dependencies"]["redis"] == "down"


@pytest.mark.asyncio
async def test_ready_db_down_is_503(monkeypatch):
    code, body = _status(
        await _ready(monkeypatch, db=_db_down, redis_ok=True, redis_url="", production=False)
    )
    assert code == 503
    assert body["dependencies"]["database"] == "down"


# ─── /readiness ──────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_root_readiness_returns_503_when_db_unreachable(monkeypatch):
    import app.main as main_mod

    class _BrokenFactory:
        def __call__(self):
            return self

        async def __aenter__(self):
            raise ConnectionError("db down")

        async def __aexit__(self, *a):
            return False

    monkeypatch.setattr(main_mod, "async_session_factory", _BrokenFactory())
    app = main_mod.create_app() if hasattr(main_mod, "create_app") else main_mod.app
    route = next(r for r in app.routes if getattr(r, "path", None) == "/readiness")
    resp = await route.endpoint()  # type: ignore[attr-defined]
    assert getattr(resp, "status_code", 200) == 503


# ─── /api/v1/websocket_url/ws_url ────────────────────────────────────────────


def _request(host: str, headers: dict[str, str] | None = None, scheme: str = "http") -> Request:
    raw = [(b"host", host.encode())]
    for k, v in (headers or {}).items():
        raw.append((k.lower().encode(), v.encode()))
    return Request(
        {
            "type": "http",
            "method": "GET",
            "scheme": scheme,
            "path": "/api/v1/websocket_url/ws_url",
            "headers": raw,
            "query_string": b"",
            "server": (host, 443),
        }
    )


@pytest.mark.asyncio
async def test_ws_url_never_returns_localhost_for_a_deployed_host(monkeypatch):
    monkeypatch.setattr(
        ws,
        "get_settings",
        lambda: types.SimpleNamespace(
            WEBSOCKET_URL="ws://localhost:8000/ws",
            PUBLIC_API_BASE_URL="",
            ALLOWED_HOSTS=["api.example.run.app"],
        ),
    )
    req = _request("api.example.run.app", scheme="https")
    assert (await ws.get_ws_url(req)) == {"ws_url": "wss://api.example.run.app/ws"}


@pytest.mark.asyncio
async def test_ws_url_uses_configured_value(monkeypatch):
    monkeypatch.setattr(
        ws,
        "get_settings",
        lambda: types.SimpleNamespace(WEBSOCKET_URL="wss://rt.example.com/ws", PUBLIC_API_BASE_URL=""),
    )
    req = _request("api.example.run.app")
    assert (await ws.get_ws_url(req)) == {"ws_url": "wss://rt.example.com/ws"}
