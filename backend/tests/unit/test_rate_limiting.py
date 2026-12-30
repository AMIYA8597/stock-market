"""Unit tests for distributed Redis-backed rate limiting (backend + API gateway)."""

from __future__ import annotations

import importlib.util
import pathlib
import types
import uuid

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient

from app.core import middleware as mw
from app.core import rate_limit as rl

REPO_ROOT = pathlib.Path(__file__).resolve().parents[3]


def _load_gateway_module():
    path = REPO_ROOT / "services" / "gateway" / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("nq_gateway_main_test", path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# ─── Backend check_rate_limit headers & Lua atomic path ─────────────────────


@pytest.mark.asyncio
async def test_check_rate_limit_emits_retry_after_and_headers(monkeypatch):
    monkeypatch.setattr(rl, "is_test_mode", lambda: False)

    async def fake_status(key: str, requests: int, window: int):
        return False, 0, 17

    monkeypatch.setattr(rl, "check_rate_limit_status", fake_status)
    with pytest.raises(HTTPException) as exc:
        await rl.check_rate_limit("test:hdr", requests=5, window=60)
    assert exc.value.status_code == 429
    assert exc.value.headers == {
        "Retry-After": "17",
        "X-RateLimit-Limit": "5",
        "X-RateLimit-Remaining": "0",
    }


@pytest.mark.asyncio
async def test_check_rate_limit_status_uses_atomic_lua_eval(monkeypatch):
    captured: list[tuple] = []

    class _LuaRedis:
        async def eval(self, script, numkeys, key, now, window, limit, member):
            captured.append((numkeys, key, window, limit))
            return [1, int(limit) - 1, int(window)]

    async def fake_pool():
        return _LuaRedis()

    monkeypatch.setattr(rl, "_redis_pool_singleton", fake_pool)
    allowed, remaining, retry_after = await rl.check_rate_limit_status("lua:key", 10, 60)
    assert (allowed, remaining, retry_after) == (True, 9, 60)
    assert captured == [(1, "rate_limit:lua:key", "60", "10")]


# ─── Backend RateLimitMiddleware tiered buckets & path normalization ────────


@pytest.mark.asyncio
async def test_backend_middleware_tiers_and_path_normalization(monkeypatch):
    seen_buckets: list[tuple[str, int, int]] = []

    async def fake_status(key: str, limit: int, window: int):
        seen_buckets.append((key, limit, window))
        if key.startswith("auth:"):
            return False, 0, 42
        return True, limit - 1, window

    fake_settings = types.SimpleNamespace(
        API_V1_PREFIX="/api/v1",
        RATE_LIMIT_ENABLED=True,
        DEFAULT_RATE_LIMIT="300/minute",
        AUTH_RATE_LIMIT="10/minute",
        SEARCH_RATE_LIMIT="60/minute",
        WRITE_RATE_LIMIT="30/minute",
        BACKEND_CORS_ORIGINS=[],
        is_production=True,
    )
    monkeypatch.setattr(mw, "check_rate_limit_status", fake_status)
    monkeypatch.setattr(mw, "settings", fake_settings)
    monkeypatch.setattr(mw, "get_settings", lambda: fake_settings)

    test_app = FastAPI()
    test_app.add_middleware(mw.RateLimitMiddleware)

    @test_app.post("/api/v1/auth/login")
    async def _login():
        return {"ok": True}

    @test_app.get("/api/v1/market/search")
    async def _search():
        return {"ok": True}

    @test_app.post("/api/v1/alerts")
    async def _write():
        return {"ok": True}

    @test_app.post("/api/v1/payments/webhook")
    async def _webhook():
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=test_app), base_url="http://test") as client:
        # Normalized double slash must still land in the auth bucket (429).
        r_auth = await client.post("/api/v1//auth/login")
        assert r_auth.status_code == 429
        assert r_auth.headers["Retry-After"] == "42"
        assert r_auth.headers["X-RateLimit-Remaining"] == "0"

        r_search = await client.get("/api/v1/market/search")
        assert r_search.status_code == 200
        assert r_search.headers["X-RateLimit-Limit"] == "60"

        r_write = await client.post("/api/v1/alerts")
        assert r_write.status_code == 200
        assert r_write.headers["X-RateLimit-Limit"] == "30"

        r_hook = await client.post("/api/v1/payments/webhook")
        assert r_hook.status_code == 200
        assert r_hook.headers["X-RateLimit-Limit"] == "300"

    scopes = [b[0].split(":", 1)[0] for b in seen_buckets]
    assert scopes == ["auth", "search", "write", "default"]


# ─── API Gateway distributed rate limiting & failover ───────────────────────


@pytest.mark.asyncio
async def test_gateway_rate_limit_enforces_tiers_and_exempts_health(monkeypatch):
    gw = _load_gateway_module()
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.setenv("RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("AUTH_RATE_LIMIT", "2/minute")
    monkeypatch.setenv("SEARCH_RATE_LIMIT", "3/minute")
    monkeypatch.setenv("WRITE_RATE_LIMIT", "4/minute")
    monkeypatch.setenv("TRUSTED_PROXY_COUNT", "1")
    gw._local_rl_windows.clear()

    auth_path = "/api/v1/auth/test-gw-" + uuid.uuid4().hex[:6]

    @gw.app.post(auth_path)
    async def _gw_auth():
        return {"ok": True}

    async with AsyncClient(transport=ASGITransport(app=gw.app), base_url="http://gw") as client:
        # Health endpoint is never throttled.
        for _ in range(5):
            assert (await client.get("/health")).status_code == 200

        # Auth tier allows 2 then blocks with 429 + Retry-After.
        headers = {"X-Forwarded-For": "spoofed-ip, 203.0.113.9"}
        first = await client.post(auth_path, headers=headers)
        assert first.status_code == 200
        assert first.headers["X-RateLimit-Limit"] == "2"
        assert first.headers["X-RateLimit-Remaining"] == "1"
        await client.post(auth_path, headers=headers)
        blocked = await client.post(auth_path, headers=headers)
        assert blocked.status_code == 429
        assert "Retry-After" in blocked.headers
        assert blocked.headers["X-RateLimit-Remaining"] == "0"

        # Different trusted client IP gets its own bucket even with same spoofed prefix.
        other = await client.post(
            auth_path, headers={"X-Forwarded-For": "spoofed-ip, 203.0.113.10"}
        )
        assert other.status_code == 200

        # Double-slash bypass must still hit the auth bucket (429 for blocked IP).
        bypass = await client.post(auth_path.replace("/auth/", "//auth/"), headers=headers)
        assert bypass.status_code == 429

        # Search and write tiers report their configured limits.
        search_resp = await client.get("/api/v1/market/search", headers=headers)
        assert search_resp.headers["X-RateLimit-Limit"] == "3"
        write_resp = await client.post("/api/v1/alerts", headers=headers)
        assert write_resp.headers["X-RateLimit-Limit"] == "4"


@pytest.mark.asyncio
async def test_gateway_redis_lua_eval_and_local_failover(monkeypatch):
    gw = _load_gateway_module()
    monkeypatch.setenv("REDIS_URL", "redis://fake:6379/0")
    gw._local_rl_windows.clear()
    gw._gw_fallback_until_mono = 0.0
    captured: list[tuple] = []

    class _FakeRedis:
        async def eval(self, script, numkeys, key, now, window, limit, member):
            captured.append((numkeys, key, window, limit))
            return [1, int(limit) - 1, int(window)]

    monkeypatch.setattr(gw, "AsyncRedis", object())
    monkeypatch.setattr(gw, "_gw_redis", _FakeRedis())
    allowed, remaining, retry_after = await gw._gw_check_rate_limit("auth:1.2.3.4", 5, 60)
    assert (allowed, remaining, retry_after) == (True, 4, 60)
    assert captured == [(1, "gw_rl:auth:1.2.3.4", "60", "5")]

    class _FailingRedis:
        async def eval(self, *args, **kwargs):
            raise ConnectionError("redis down")

    monkeypatch.setattr(gw, "_gw_redis", _FailingRedis())
    a1, _, _ = await gw._gw_check_rate_limit("auth:failover", 1, 60)
    assert gw._gw_fallback_until_mono > 0.0
    a2, _, _ = await gw._gw_check_rate_limit("auth:failover", 1, 60)
    assert (a1, a2) == (True, False)
    assert gw._gw_redis is None
    gw._gw_fallback_until_mono = 0.0


def test_middleware_cors_rejects_arbitrary_vercel_subdomain_in_prod(monkeypatch):
    import app.main as main_mod

    monkeypatch.setattr(
        main_mod,
        "get_settings",
        lambda: types.SimpleNamespace(
            BACKEND_CORS_ORIGINS=["https://neuroquant-sm.vercel.app"],
            CORS_ALLOW_METHODS=["GET", "POST"],
            CORS_ALLOW_HEADERS=["Authorization", "Content-Type"],
            is_production=True,
        ),
    )
    wrapper = main_mod._CORSWrapper(lambda *_args, **_kwargs: None)
    assert wrapper._allowed("https://neuroquant-sm.vercel.app") is True
    assert wrapper._allowed("https://neuroquant-attacker.vercel.app") is False
    assert wrapper._allowed("http://localhost:3000") is False


def test_sensitive_endpoints_wire_rate_limit_dependencies():
    import inspect

    from app.api.v1 import (
        alerts,
        auth,
        market,
        organizations,
        paper_trading,
        payments,
        screener,
    )

    for fn in (
        market.search_symbols,
        screener.post_screener_run,
        paper_trading.submit_order,
        paper_trading.reset_wallet,
        payments.create_intent,
        payments.confirm_intent,
        payments.cancel_subscription,
        organizations.invite_member,
        organizations.accept_invitation,
        organizations.create_api_key,
        alerts.create_alert,
    ):
        assert "_rate_limit" in inspect.signature(fn).parameters, f"{fn.__name__} missing _rate_limit"

    assert "check_rate_limit" in inspect.getsource(auth.refresh)
