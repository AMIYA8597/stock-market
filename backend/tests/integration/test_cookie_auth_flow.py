"""End-to-end integration tests for HttpOnly auth cookies and CSRF origin protection."""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient

pytestmark = pytest.mark.asyncio


async def test_refresh_cookie_blocks_cross_origin_csrf(auth_client: AsyncClient):
    auth_client.cookies.set("nq_refresh_token", "tok")
    try:
        evil = await auth_client.post(
            "/api/v1/auth/refresh",
            json={},
            headers={"Origin": "https://attacker.example"},
        )
    finally:
        auth_client.cookies.clear()
    assert evil.status_code == 403


async def test_cookie_auth_flow_with_real_otp_login_refresh_and_logout(
    auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
):
    from app.api.v1 import auth as auth_mod

    sent_codes: dict[str, str] = {}

    async def fake_send_otp(email: str, code: str, purpose: str):
        sent_codes[email] = code

    monkeypatch.setattr(auth_mod, "send_otp_email", fake_send_otp)

    email = f"ckflow-{uuid.uuid4().hex[:8]}@example.com"
    pw = "StrongPass#2026!"
    reg = await auth_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": pw, "full_name": "Cookie Flow"},
    )
    assert reg.status_code == 201, reg.text
    verify = await auth_client.post(
        "/api/v1/auth/verify-signup-otp",
        json={"email": email, "otp": sent_codes[email], "password": pw},
    )
    assert verify.status_code == 200, verify.text
    set_cookies = verify.headers.get_list("set-cookie")
    assert any(
        c.startswith("nq_access_token=") and "HttpOnly" in c and "SameSite=lax" in c and "Max-Age=3600" in c
        for c in set_cookies
    )
    assert any(
        c.startswith("nq_refresh_token=")
        and "HttpOnly" in c
        and "Path=/api/v1/auth" in c
        and "Max-Age=604800" in c
        for c in set_cookies
    )
    assert verify.headers.get("cache-control") == "no-store"

    # Cookie-only GET /auth/me works (no Authorization header).
    me = await auth_client.get("/api/v1/auth/me")
    assert me.status_code == 200, me.text
    assert me.json()["email"] == email

    # Cookie-only POST /auth/logout without Origin/Referer is blocked by CSRF guard.
    csrf_block = await auth_client.post("/api/v1/auth/logout")
    assert csrf_block.status_code == 403

    # Cookie-only POST /auth/refresh with same-origin delegates to Supabase (no test-mode bypass)
    # and rotates HttpOnly cookies on a valid refresh response.
    import jwt

    orig_access = auth_client.cookies.get("nq_access_token")
    orig_sub = jwt.decode(orig_access, options={"verify_signature": False})["sub"]

    class _FakeRefreshResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            import time as _time
            import uuid as _uuid

            from app.core.test_state import TEST_JWT_SECRET

            now = int(_time.time())
            access = jwt.encode(
                {
                    "sub": orig_sub,
                    "type": "access",
                    "aud": "authenticated",
                    "iat": now,
                    "exp": now + 3600,
                    "jti": str(_uuid.uuid4()),
                },
                auth_mod.settings.SUPABASE_JWT_SECRET or TEST_JWT_SECRET,
                algorithm="HS256",
            )
            return {"access_token": access, "refresh_token": "rotated-refresh-tok", "expires_in": 3600}

    async def _fake_supabase_refresh(method: str, url: str, **kwargs):
        assert "grant_type=refresh_token" in url
        assert kwargs.get("json", {}).get("refresh_token")
        return _FakeRefreshResp()

    monkeypatch.setattr(auth_mod, "_supabase_request", _fake_supabase_refresh)
    ref_resp = await auth_client.post(
        "/api/v1/auth/refresh",
        json={},
        headers={"Origin": "http://localhost:3000"},
    )
    assert ref_resp.status_code == 200, ref_resp.text
    assert any(c.startswith("nq_access_token=") and "HttpOnly" in c for c in ref_resp.headers.get_list("set-cookie"))

    # Cookie-only POST /auth/logout with same-origin succeeds and clears both cookies.
    logout_resp = await auth_client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "http://localhost:3000"},
    )
    assert logout_resp.status_code == 204
    cleared = logout_resp.headers.get_list("set-cookie")
    assert any(c.startswith("nq_access_token=") and "Max-Age=0" in c and "Path=/" in c for c in cleared)
    assert any(
        c.startswith("nq_refresh_token=") and "Max-Age=0" in c and "Path=/api/v1/auth" in c
        for c in cleared
    )
