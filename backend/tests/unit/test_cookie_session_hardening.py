"""Unit tests for authentication cookie hardening, CSRF origin guards, and session revocation."""

from __future__ import annotations

import types

import pytest
from fastapi import FastAPI, HTTPException, Request, Response
from pydantic import ValidationError

from app.core.config import Settings
from app.core.cookies import (
    delete_auth_cookies,
    set_auth_cookies,
    should_use_secure_cookies,
    verify_cookie_csrf_origin,
)
from app.main import _CORSWrapper


def _make_settings(**overrides):
    defaults = dict(
        ENVIRONMENT="production",
        is_production=True,
        COOKIE_DOMAIN="",
        COOKIE_SECURE=None,
        COOKIE_SAMESITE="lax",
        ACCESS_TOKEN_COOKIE_NAME="nq_access_token",
        REFRESH_TOKEN_COOKIE_NAME="nq_refresh_token",
        ACCESS_COOKIE_MAX_AGE_SECONDS=3600,
        REFRESH_COOKIE_MAX_AGE_SECONDS=604800,
        API_V1_PREFIX="/api/v1",
        BACKEND_CORS_ORIGINS=["https://neuroquant-sm.vercel.app"],
    )
    defaults.update(overrides)
    return types.SimpleNamespace(**defaults)


def _make_request(
    method: str = "POST",
    scheme: str = "https",
    host: str = "api.neuroquant.example",
    headers: dict[str, str] | None = None,
    path: str = "/api/v1/alerts",
) -> Request:
    raw_headers = [(b"host", host.encode())]
    for k, v in (headers or {}).items():
        raw_headers.append((k.lower().encode(), v.encode()))
    return Request(
        {
            "type": "http",
            "method": method,
            "scheme": scheme,
            "path": path,
            "headers": raw_headers,
            "server": (host, 443 if scheme == "https" else 80),
        }
    )


def test_config_rejects_samesite_none_and_insecure_prod_cookies():
    with pytest.raises(ValidationError):
        Settings(COOKIE_SAMESITE="none")

    with pytest.raises(ValidationError):
        Settings(
            ENVIRONMENT="production",
            DATABASE_URL="postgresql+asyncpg://user:pass@db.example.com:5432/app",
            COOKIE_SECURE=False,
        )


def test_should_use_secure_cookies_rules():
    assert should_use_secure_cookies(settings=_make_settings(is_production=True, COOKIE_SECURE=None)) is True
    assert should_use_secure_cookies(
        request=_make_request(scheme="http", headers={"X-Forwarded-Proto": "https, http"}),
        settings=_make_settings(is_production=False, COOKIE_SECURE=None),
    ) is True
    assert should_use_secure_cookies(
        request=_make_request(scheme="http"),
        settings=_make_settings(is_production=False, COOKIE_SECURE=None),
    ) is False


def test_set_and_delete_auth_cookies_emit_hardened_attributes():
    s = _make_settings(is_production=True, COOKIE_SAMESITE="strict")
    resp = Response()
    set_auth_cookies(resp, "acc-tok", "ref-tok", expires_in=999999, settings=s)

    assert resp.headers["Cache-Control"] == "no-store"
    assert resp.headers["Pragma"] == "no-cache"

    set_cookies = resp.headers.getlist("set-cookie")
    assert len(set_cookies) == 2

    access_cookie = next(c for c in set_cookies if c.startswith("nq_access_token="))
    refresh_cookie = next(c for c in set_cookies if c.startswith("nq_refresh_token="))

    # Access cookie: HttpOnly, Secure, SameSite=strict, capped Max-Age=3600, host-only, Path=/
    assert "HttpOnly" in access_cookie
    assert "Secure" in access_cookie
    assert "SameSite=strict" in access_cookie
    assert "Max-Age=3600" in access_cookie
    assert "Path=/" in access_cookie
    assert "Domain=" not in access_cookie

    # Refresh cookie: scoped strictly to /api/v1/auth, Max-Age=604800
    assert "HttpOnly" in refresh_cookie
    assert "Secure" in refresh_cookie
    assert "SameSite=strict" in refresh_cookie
    assert "Max-Age=604800" in refresh_cookie
    assert "Path=/api/v1/auth" in refresh_cookie
    assert "Domain=" not in refresh_cookie

    del_resp = Response()
    delete_auth_cookies(del_resp, settings=s)
    del_cookies = del_resp.headers.getlist("set-cookie")
    assert any(
        c.startswith("nq_access_token=") and "Max-Age=0" in c and "Path=/" in c and "HttpOnly" in c and "Secure" in c
        for c in del_cookies
    )
    assert any(
        c.startswith("nq_refresh_token=") and "Max-Age=0" in c and "Path=/api/v1/auth" in c and "HttpOnly" in c and "Secure" in c
        for c in del_cookies
    )


def test_verify_cookie_csrf_origin_enforces_same_origin_on_mutations():
    s = _make_settings(is_production=True)

    # Safe methods are allowed without Origin.
    verify_cookie_csrf_origin(_make_request(method="GET"), settings=s)

    # Allowed configured Origin passes.
    verify_cookie_csrf_origin(
        _make_request(method="POST", headers={"Origin": "https://neuroquant-sm.vercel.app"}),
        settings=s,
    )

    # Missing Origin/Referer on mutation is blocked.
    with pytest.raises(HTTPException) as exc_missing:
        verify_cookie_csrf_origin(_make_request(method="POST"), settings=s)
    assert exc_missing.value.status_code == 403

    # Foreign Origin on mutation is blocked.
    with pytest.raises(HTTPException) as exc_evil:
        verify_cookie_csrf_origin(
            _make_request(method="DELETE", headers={"Origin": "https://evil.example"}),
            settings=s,
        )
    assert exc_evil.value.status_code == 403

    # Same-origin Referer fallback works when Origin is omitted.
    verify_cookie_csrf_origin(
        _make_request(method="PATCH", headers={"Referer": "https://neuroquant-sm.vercel.app/settings"}),
        settings=s,
    )


def test_cors_wrapper_rejects_arbitrary_vercel_subdomains_in_production():
    dummy_app = FastAPI()
    wrapper = _CORSWrapper(dummy_app)
    wrapper._is_production = True
    wrapper._origins = {"https://neuroquant-sm.vercel.app"}

    assert wrapper._allowed("https://neuroquant-sm.vercel.app") is True
    assert wrapper._allowed("https://neuroquant-attacker.vercel.app") is False
    assert wrapper._allowed("https://stock-market-evil.vercel.app") is False
    assert wrapper._allowed("http://localhost:3000") is False


def test_auth_endpoints_wire_cookie_helpers():
    from app.api.v1 import auth as auth_mod

    assert "set_auth_cookies" in auth_mod.register.__code__.co_names
    assert "set_auth_cookies" in auth_mod.login.__code__.co_names
    assert "set_auth_cookies" in auth_mod.verify_signup_otp.__code__.co_names
    assert "set_auth_cookies" in auth_mod.refresh.__code__.co_names
    assert "delete_auth_cookies" in auth_mod.logout.__code__.co_names
    assert "delete_auth_cookies" in auth_mod.reset_password.__code__.co_names


def test_revocation_guard_and_org_roles_manage_wiring():
    import inspect

    from app.api.v1 import admin as admin_mod
    from app.core import security as sec_mod

    sec_src = inspect.getsource(sec_mod.get_current_context)
    assert "TOKEN_BLACKLIST_ENABLED" in sec_src
    assert "token_iat is None or int(token_iat) <= int(revoked_raw)" in sec_src

    admin_src = inspect.getsource(admin_mod.update_user_role)
    assert "Permission.ORG_ROLES_MANAGE" in admin_src
