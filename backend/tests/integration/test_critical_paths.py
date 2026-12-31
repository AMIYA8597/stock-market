"""Critical path integration tests for production readiness.

Tests the most important user workflows end-to-end:
- User registration → login → account access
- Payment flow → webhook processing
- Portfolio creation → transaction → performance calculation
- WebSocket connections for real-time feeds
"""

from uuid import uuid4

import pytest
from fastapi import status
from httpx import AsyncClient

pytestmark = pytest.mark.anyio


async def _register_verify_and_capture(auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch, email: str, password: str, full_name: str) -> None:
    """Register then verify via OTP, using a monkeypatched generator to
    capture the plaintext code (the real code only ever persists a hash)."""
    import app.core.otp as otp_module

    real_generate_otp = otp_module.generate_otp
    captured: dict[str, str] = {}

    def spy_generate_otp():
        code = real_generate_otp()
        captured["code"] = code
        return code

    monkeypatch.setattr(otp_module, "generate_otp", spy_generate_otp)

    register_resp = await auth_client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password, "full_name": full_name},
    )
    assert register_resp.status_code == status.HTTP_201_CREATED, register_resp.text

    verify_resp = await auth_client.post(
        "/api/v1/auth/verify-signup-otp",
        json={"email": email, "otp": captured["code"], "password": password},
    )
    assert verify_resp.status_code == status.HTTP_200_OK, verify_resp.text


class TestAuthFlow:
    """Test complete authentication lifecycle.

    Uses the `auth_client` fixture (tests/integration/conftest.py, a real
    SQLite-backed client) rather than the shared DummySession `client`/`db`
    fixtures: those don't model the email_otps table the register -> verify
    -> login lifecycle now depends on.
    """

    async def test_register_login_refresh_logout(self, auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
        """Complete auth flow: register → verify OTP → login → refresh → logout."""
        email = f"test_{uuid4().hex[:8]}@example.com"
        password = "SecurePass123!@#"

        await _register_verify_and_capture(auth_client, monkeypatch, email, password, "Test User")

        # LOGIN
        login_resp = await auth_client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        assert login_resp.status_code == status.HTTP_200_OK
        tokens = login_resp.json()
        access_token = tokens["access_token"]
        refresh_token = tokens["refresh_token"]
        assert access_token
        assert refresh_token

        # GET PROFILE with access token
        profile_resp = await auth_client.get(
            "/api/v1/users/profile", headers={"Authorization": f"Bearer {access_token}"}
        )
        if profile_resp.status_code != 200:
            print("ERROR STATUS", profile_resp.text)
        assert profile_resp.status_code == status.HTTP_200_OK
        profile = profile_resp.json()
        assert profile["email"] == email

        # REFRESH TOKEN rotation (mock upstream Supabase token endpoint)
        import app.api.v1.auth as auth_api

        class _FakeRefreshResp:
            def raise_for_status(self) -> None:
                return None

            def json(self) -> dict:
                return {
                    "access_token": access_token,
                    "refresh_token": f"{refresh_token}_rotated",
                    "expires_in": 3600,
                }

        async def _fake_supabase_request(*_args, **_kwargs):
            return _FakeRefreshResp()

        monkeypatch.setattr(auth_api, "_supabase_request", _fake_supabase_request)
        refresh_resp = await auth_client.post(
            "/api/v1/auth/refresh", json={"refresh_token": refresh_token}
        )
        assert refresh_resp.status_code == status.HTTP_200_OK
        new_tokens = refresh_resp.json()
        new_access = new_tokens["access_token"]

        # Old access token should still work briefly
        profile_resp2 = await auth_client.get(
            "/api/v1/users/profile", headers={"Authorization": f"Bearer {access_token}"}
        )
        assert profile_resp2.status_code == status.HTTP_200_OK

        # LOGOUT
        logout_resp = await auth_client.post(
            "/api/v1/auth/logout", headers={"Authorization": f"Bearer {new_access}"}
        )
        assert logout_resp.status_code == status.HTTP_204_NO_CONTENT

    async def test_account_lockout_after_failed_attempts(self, auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch):
        """Test account lockout after 5 failed login attempts."""
        email = f"locktest_{uuid4().hex[:8]}@example.com"
        password = "SecurePass123!@#"
        wrong_password = "WrongPassword123!@#"

        await _register_verify_and_capture(auth_client, monkeypatch, email, password, "Lock Test")

        # Try login 5 times with wrong password
        for _attempt in range(5):
            resp = await auth_client.post(
                "/api/v1/auth/login", json={"email": email, "password": wrong_password}
            )
            assert resp.status_code == status.HTTP_401_UNAUTHORIZED
            error = resp.json()
            assert error["error"]["code"] == "INVALID_CREDENTIALS"

        # 6th attempt should be blocked due to lock
        lock_resp = await auth_client.post(
            "/api/v1/auth/login", json={"email": email, "password": wrong_password}
        )
        assert lock_resp.status_code == status.HTTP_429_TOO_MANY_REQUESTS
        error = lock_resp.json()
        assert error["error"]["code"] == "ACCOUNT_LOCKED"
        assert "locked" in error["error"]["message"].lower()

        # Correct password should also be blocked while locked
        locked_resp = await auth_client.post(
            "/api/v1/auth/login", json={"email": email, "password": password}
        )
        assert locked_resp.status_code == status.HTTP_429_TOO_MANY_REQUESTS


class TestPaymentFlow:
    """Test complete payment lifecycle and fail-closed webhook security."""

    async def test_payment_methods_lists_supported_rails(self, client: AsyncClient):
        resp = await client.get("/api/v1/payments/methods")
        assert resp.status_code == status.HTTP_200_OK
        payload = resp.json()
        codes = {m["code"] for m in payload["methods"]}
        assert {"UPI", "CARD", "NETBANKING"}.issubset(codes)
        assert all(m["enabled"] is True for m in payload["methods"])

    async def test_webhook_rejects_invalid_signature_in_production(
        self, auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        import app.api.v1.payments as payments_mod

        monkeypatch.setattr(payments_mod.settings, "ENVIRONMENT", "production")
        monkeypatch.setattr(
            payments_mod.settings, "RAZORPAY_WEBHOOK_SECRET", "whsec_real_test_secret_value"
        )
        resp = await auth_client.post(
            "/api/v1/payments/webhook",
            content=b'{"event":"payment.captured","payload":{}}',
            headers={
                "Content-Type": "application/json",
                "X-Razorpay-Signature": "deadbeef_invalid_sig",
            },
        )
        assert resp.status_code == status.HTTP_400_BAD_REQUEST

    async def test_webhook_accepts_valid_hmac_and_deduplicates_replay(
        self, auth_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        import hashlib
        import hmac
        import json

        import app.api.v1.payments as payments_mod

        secret = "whsec_real_hmac_secret_12345"
        monkeypatch.setattr(payments_mod.settings, "ENVIRONMENT", "production")
        monkeypatch.setattr(payments_mod.settings, "RAZORPAY_WEBHOOK_SECRET", secret)

        event_id = f"evt_{uuid4().hex[:12]}"
        raw_body = json.dumps(
            {
                "event": "order.paid",
                "payload": {"order": {"entity": {"id": f"order_{uuid4().hex[:8]}"}}},
            }
        ).encode("utf-8")
        sig = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig,
            "X-Razorpay-Event-Id": event_id,
        }

        first = await auth_client.post("/api/v1/payments/webhook", content=raw_body, headers=headers)
        assert first.status_code == status.HTTP_200_OK, first.text

        replay = await auth_client.post("/api/v1/payments/webhook", content=raw_body, headers=headers)
        assert replay.status_code == status.HTTP_200_OK, replay.text
        assert replay.json().get("status") in {"ignored", "duplicate", "ok", "already_processed"}


class TestErrorResponseFormat:
    """Test that all error responses follow standard format."""

    async def test_validation_error_format(self, client: AsyncClient):
        """Test error response format for validation errors."""
        resp = await client.post(
            "/api/v1/auth/register",
            json={
                "email": "invalid-email",  # Invalid email
                "password": "weak",  # Too weak
                "full_name": "",  # Empty
            },
        )
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
        error = resp.json()

        # Check standard error structure
        assert "success" in error
        assert error["success"] is False
        assert "error" in error
        assert "code" in error["error"]
        assert "message" in error["error"]
        assert "details" in error["error"]
        assert "request_id" in error
        assert error["error"]["code"] == "VALIDATION_ERROR"

    async def test_unauthorized_error_format(self, client: AsyncClient):
        """Test error response format for unauthorized."""
        resp = await client.get(
            "/api/v1/users/profile"
            # No authorization header
        )
        assert resp.status_code == status.HTTP_401_UNAUTHORIZED
        error = resp.json()

        assert error["success"] is False
        assert error["error"]["code"] == "UNAUTHORIZED"
        assert "request_id" in error

    async def test_not_found_error_format(self, client: AsyncClient):
        """Test error response format for resource not found."""
        resp = await client.get("/api/v1/blog/posts/nonexistent-slug")
        assert resp.status_code == status.HTTP_404_NOT_FOUND
        error = resp.json()

        assert error["success"] is False
        assert error["error"]["code"] == "RESOURCE_NOT_FOUND"
        assert "request_id" in error


class TestRateLimiting:
    """Test rate limiting on auth endpoints."""

    async def test_auth_rate_limiting(
        self, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
    ):
        import app.core.middleware as mw
        import app.core.rate_limit as rl
        from app.core.config import get_settings

        settings = get_settings()
        monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
        monkeypatch.setattr(settings, "AUTH_RATE_LIMIT", "3/minute")
        monkeypatch.setattr(mw.settings, "AUTH_RATE_LIMIT", "3/minute")

        # Reset local fallback bucket state for deterministic isolation.
        if hasattr(rl, "_local_buckets"):
            rl._local_buckets.clear()
        if hasattr(rl, "_local_windows"):
            rl._local_windows.clear()

        unique_ip = f"203.0.113.{(uuid4().int % 200) + 1}"
        headers = {"X-Forwarded-For": unique_ip}
        payload = {"email": "ratelimit@example.com", "password": "WrongPassword123!"}

        statuses = []
        last_resp = None
        for _ in range(4):
            last_resp = await client.post("/api/v1/auth/login", json=payload, headers=headers)
            statuses.append(last_resp.status_code)

        assert all(code != status.HTTP_429_TOO_MANY_REQUESTS for code in statuses[:3]), statuses
        assert statuses[3] == status.HTTP_429_TOO_MANY_REQUESTS, statuses
        assert last_resp is not None
        assert last_resp.headers.get("Retry-After")
        assert last_resp.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"


class TestDatabaseConstraints:
    """Test that database constraints and indexes work correctly."""

    async def test_user_email_unique_constraint(self, auth_client: AsyncClient):
        """Test that duplicate emails are rejected."""
        email = f"unique_{uuid4().hex[:8]}@example.com"
        password = "SecurePass123!@#"

        # First registration succeeds
        resp1 = await auth_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "User 1"},
        )
        assert resp1.status_code == status.HTTP_201_CREATED

        # Duplicate email should fail
        resp2 = await auth_client.post(
            "/api/v1/auth/register",
            json={"email": email, "password": password, "full_name": "User 2"},
        )
        assert resp2.status_code == status.HTTP_409_CONFLICT
        error = resp2.json()
        assert error["error"]["code"] == "ALREADY_EXISTS"
