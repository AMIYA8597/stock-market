"""Regression tests for the strict security hardening pass."""

from __future__ import annotations

import asyncio
import types
import uuid
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.api.v1 import blog, market, notifications
from app.api.v1 import paper_trading as pt_api
from app.api.v1 import payments as pay
from app.core.config import Settings
from app.core.dependencies import (
    require_billing_role,
    require_platform_admin,
    require_role,
)
from app.core.security import RequestContext, resolve_platform_role, safe_model_artifact_path


class _FakeResult:
    def __init__(self, value=None, rows=None):
        self._value = value
        self._rows = rows or []

    def scalar_one_or_none(self):
        return self._value

    def scalars(self):
        return self

    def all(self):
        return list(self._value or [])

    def first(self):
        return self._rows[0] if self._rows else None


class _FakeDB:
    def __init__(self, results=None):
        self._results = list(results or [])
        self.statements = []
        self.added = []
        self.commits = 0

    async def execute(self, stmt, *args, **kwargs):
        self.statements.append(stmt)
        if self._results:
            return self._results.pop(0)
        return _FakeResult()

    def add(self, obj):
        self.added.append(obj)

    async def commit(self):
        self.commits += 1

    async def refresh(self, obj):
        return None


# ─── Platform admin privilege escalation guards ──────────────────────────────


def test_personal_org_owner_is_not_platform_admin():
    ctx = RequestContext(
        user_id=str(uuid.uuid4()),
        organization_id=str(uuid.uuid4()),
        organization_role="OWNER",
        platform_role=None,
    )
    with pytest.raises(HTTPException) as exc:
        require_platform_admin(ctx)
    assert exc.value.status_code == 403


def test_resolve_platform_role_requires_verified_allowlisted_user(monkeypatch):
    from app.core import security

    uid = uuid.uuid4()
    monkeypatch.setattr(
        security,
        "get_settings",
        lambda: types.SimpleNamespace(
            PLATFORM_ADMIN_USER_IDS=[str(uid)],
            PLATFORM_ADMIN_EMAILS=["ops@example.com"],
        ),
    )
    assert (
        resolve_platform_role(
            types.SimpleNamespace(id=uid, email="a@example.com", email_verified=False)
        )
        is None
    )
    assert (
        resolve_platform_role(
            types.SimpleNamespace(id=uid, email="a@example.com", email_verified=True)
        )
        == "SUPERADMIN"
    )
    assert (
        resolve_platform_role(
            types.SimpleNamespace(id=uuid.uuid4(), email="OPS@example.com", email_verified=True)
        )
        == "SUPERADMIN"
    )
    assert (
        resolve_platform_role(
            types.SimpleNamespace(id=uuid.uuid4(), email="user@example.com", email_verified=True)
        )
        is None
    )


@pytest.mark.asyncio
async def test_global_endpoints_reject_personal_org_owner():
    ctx = RequestContext(
        user_id=str(uuid.uuid4()),
        organization_id=str(uuid.uuid4()),
        organization_role="OWNER",
        platform_role=None,
    )
    db = _FakeDB()

    with pytest.raises(HTTPException) as exc:
        await blog.create_post(
            blog.BlogPostCreate(
                slug="pwned-post",
                title="Pwned Post",
                excerpt="Unauthorized blog post excerpt",
                content="x" * 30,
                status="published",
            ),
            ctx=ctx,
            db=db,
        )
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        await notifications.create_notification(
            notifications.NotificationCreate(
                user_id=str(uuid.uuid4()),
                title="Fake Alert",
                message="Spoofed notification body",
                level="warning",
            ),
            ctx=ctx,
            db=db,
        )
    assert exc.value.status_code == 403

    with pytest.raises(HTTPException) as exc:
        await market.sync_upstox_instruments(force=False, ctx=ctx)
    assert exc.value.status_code == 403


# ─── BILLING_ADMIN isolation ─────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_billing_admin_cannot_pass_org_admin_role_check():
    checker = require_role("ADMIN")
    ctx = RequestContext(
        user_id=str(uuid.uuid4()),
        organization_id=str(uuid.uuid4()),
        organization_role="BILLING_ADMIN",
    )
    with pytest.raises(HTTPException) as exc:
        await checker(ctx)
    assert exc.value.status_code == 403


def test_billing_role_allows_billing_admin_and_blocks_viewer():
    for role in ("OWNER", "ADMIN", "BILLING_ADMIN"):
        ctx = RequestContext(organization_id="org-1", organization_role=role, user_id="u-1")
        assert require_billing_role(ctx) is ctx
    with pytest.raises(HTTPException) as exc:
        require_billing_role(
            RequestContext(organization_id="org-1", organization_role="VIEWER", user_id="u-1")
        )
    assert exc.value.status_code == 403


# ─── Path traversal protection before model artifact deserialization ─────────


def test_safe_model_artifact_path_blocks_traversal(tmp_path: Path):
    base = tmp_path / "models"
    base.mkdir()
    ok = safe_model_artifact_path(base, "lstm_attention_", "reliance.ns", ".pkl")
    assert ok == (base / "lstm_attention_RELIANCE.NS.pkl").resolve()

    for bad in ("../../etc/passwd", "../evil", "FOO/BAR", "FOO\\BAR", "A" * 25, ""):
        with pytest.raises(HTTPException) as exc:
            safe_model_artifact_path(base, "lstm_attention_", bad, ".pkl")
        assert exc.value.status_code == 400


# ─── Payment webhook & currency hardening ────────────────────────────────────


def test_webhook_rejects_bad_signature_before_db_lookup_or_insert(monkeypatch):
    monkeypatch.setattr(
        pay,
        "settings",
        types.SimpleNamespace(
            ENVIRONMENT="production",
            RAZORPAY_WEBHOOK_SECRET="whsec_test_secret_value",
        ),
    )
    db = _FakeDB()

    class _Req:
        headers = {"x-razorpay-signature": "bad-sig", "x-razorpay-event-id": "evt_victim_1"}

        async def body(self):
            return b'{"id":"evt_victim_1","event":"subscription.activated"}'

    with pytest.raises(HTTPException) as exc:
        asyncio.run(pay.razorpay_webhook(_Req(), db))
    assert exc.value.status_code == 400
    assert db.statements == []
    assert db.added == []
    assert db.commits == 0


def test_intent_payload_rejects_non_inr_currency():
    with pytest.raises(ValidationError):
        pay.IntentPayload(plan_id=str(uuid.uuid4()), method="UPI", currency="JPY")  # type: ignore[arg-type]


def test_confirm_intent_blocks_viewer(monkeypatch):
    monkeypatch.setattr(
        pay, "settings", types.SimpleNamespace(ENVIRONMENT="development")
    )
    db = _FakeDB()
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            pay.confirm_intent(
                pay.ConfirmPayload(intent_id="pi_1", razorpay_payment_id="pay_1"),
                RequestContext(organization_id="org-1", organization_role="VIEWER", user_id="u-1"),
                db,
            )
        )
    assert exc.value.status_code == 403
    assert db.statements == []


# ─── Blog draft protection ───────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_blog_get_post_filters_published_only(monkeypatch):
    monkeypatch.setattr(
        blog, "get_or_set", lambda _k, loader, _t: loader()
    )
    db = _FakeDB([_FakeResult(value=None)])
    with pytest.raises(HTTPException) as exc:
        await blog.get_post("secret-draft", db=db)
    assert exc.value.status_code == 404
    sql = str(db.statements[0].compile(dialect=postgresql.dialect()))
    assert "blog_posts.status" in sql


# ─── Paper trading NaN/Inf bounds ────────────────────────────────────────────


def test_paper_trading_order_rejects_non_finite_values():
    for bad in (float("nan"), float("inf"), float("-inf"), 0, -5):
        with pytest.raises(ValidationError):
            pt_api.OrderRequest(
                symbol="RELIANCE.NS", side="BUY", quantity=bad, order_type="MARKET"
            )
    with pytest.raises(ValidationError):
        pt_api.OrderRequest(
            symbol="RELIANCE.NS",
            side="BUY",
            quantity=1,
            order_type="LIMIT",
            limit_price=float("inf"),
        )


# ─── Production config refuses migration DB URL fallback ─────────────────────


def test_production_config_does_not_fallback_to_migrations_db_url(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("MIGRATIONS_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="DATABASE_URL"):
        Settings(
            _env_file=None,
            ENVIRONMENT="production",
            DATABASE_URL="",
            MIGRATIONS_DATABASE_URL="postgresql+psycopg2://nq_migrator:pw@db.example.com:5432/app",
            REDIS_URL="redis://cache.example.com:6379/0",
        )


# ─── Rate limiter uses route template, not raw path ──────────────────────────


@pytest.mark.asyncio
async def test_route_rate_limiter_uses_route_template(monkeypatch):
    from app.core import dependencies, rate_limit

    seen_keys: list[str] = []

    async def fake_check(key: str, requests: int, window: int) -> None:
        seen_keys.append(key)

    monkeypatch.setattr(rate_limit, "check_rate_limit", fake_check)
    limiter = dependencies.get_rate_limiter(requests=5, window=60)

    req_a = types.SimpleNamespace(
        client=types.SimpleNamespace(host="1.2.3.4"),
        url=types.SimpleNamespace(path="/api/v1/predictions/RELIANCE"),
        scope={"route": types.SimpleNamespace(path="/api/v1/predictions/{symbol}")},
    )
    req_b = types.SimpleNamespace(
        client=types.SimpleNamespace(host="1.2.3.4"),
        url=types.SimpleNamespace(path="/api/v1/predictions/TCS"),
        scope={"route": types.SimpleNamespace(path="/api/v1/predictions/{symbol}")},
    )
    await limiter(req_a)
    await limiter(req_b)
    assert seen_keys == [
        "route:/api/v1/predictions/{symbol}:1.2.3.4",
        "route:/api/v1/predictions/{symbol}:1.2.3.4",
    ]
