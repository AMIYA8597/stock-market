"""Targeted cross-service integration tests for critical user journeys.

Exercises real FastAPI routers, SQLAlchemy async sessions (in-memory SQLite
with StaticPool locally, or PostgreSQL when configured via Alembic/CI),
cache-aside invalidation, idempotency keys, HMAC-verified billing webhooks,
Celery queue routing/workers/sweeper/DLQ, safety kill-switch enforcement, and
Gateway -> Backend W3C trace propagation.
"""

from __future__ import annotations

import hashlib
import hmac
import importlib.util
import json
import sys
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.core.celery_app import celery_app
from app.core.config import get_settings
from app.core.dependencies import get_db
from app.core.dlq import list_dlq_entries, push_to_dlq
from app.core.safety import (
    KILL_SWITCH_REDIS_KEY,
    engage_kill_switch,
    get_kill_switch_status,
    reset_kill_switch,
    reset_local_kill_switch_for_tests,
)
from app.core.security import RequestContext, get_current_context
from app.core.test_state import reset_test_state
from app.database.connection import Base
from app.database.redis_client import InMemoryCache
from app.main import app
from app.models.billing import OrganizationSubscription, PaymentEvent, Plan
from app.models.identity import Organization, OrgMember, User
from app.models.journal import TradeJournal
from app.models.operational import AuditLog
from app.tasks import webhook_tasks

pytestmark = pytest.mark.anyio

STRONG_PASSWORD = "StrongPassword123!@#"
_REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_gateway_app():
    gw_path = _REPO_ROOT / "services" / "gateway" / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("nq_gateway_integration_mod", gw_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.app


@pytest_asyncio.fixture
async def integration_env():
    """Real async DB + ASGI client sharing one StaticPool SQLite database."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _register_set_config(dbapi_connection, _record):
        dbapi_connection.create_function("set_config", 3, lambda *_args: None)

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(
        autocommit=False,
        autoflush=False,
        bind=engine,
        expire_on_commit=False,
    )

    async def override_get_db():
        async with session_factory() as session:
            yield session

    fake_redis = InMemoryCache()
    reset_test_state()
    app.dependency_overrides[get_db] = override_get_db
    with (
        patch("app.database.redis_client.get_redis_client", return_value=fake_redis),
        patch("app.core.cache.get_redis_client", return_value=fake_redis),
        patch("app.core.dlq.get_redis_client", return_value=fake_redis),
        patch("app.core.safety.get_redis_client", return_value=fake_redis),
    ):
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://localhost",
        ) as client:
            yield client, session_factory, fake_redis

    app.dependency_overrides.pop(get_db, None)
    app.dependency_overrides.pop(get_current_context, None)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await engine.dispose()
    reset_test_state()


async def _register_and_login(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    email: str,
    full_name: str,
) -> dict[str, str]:
    import app.core.otp as otp_module

    real_generate_otp = otp_module.generate_otp
    captured: dict[str, str] = {}

    def _spy():
        code = real_generate_otp()
        captured["code"] = code
        return code

    monkeypatch.setattr(otp_module, "generate_otp", _spy)

    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": STRONG_PASSWORD, "full_name": full_name},
    )
    assert reg.status_code == 201, reg.text

    verify = await client.post(
        "/api/v1/auth/verify-signup-otp",
        json={"email": email, "otp": captured["code"], "password": STRONG_PASSWORD},
    )
    assert verify.status_code == 200, verify.text

    login = await client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": STRONG_PASSWORD},
    )
    assert login.status_code == 200, login.text
    return login.json()


async def _seed_user_with_org(
    session_factory,
    *,
    email: str,
    org_name: str,
    role: str = "OWNER",
) -> tuple[User, Organization]:
    async with session_factory() as db:
        user = User(email=email, full_name=org_name, status="active", email_verified=True)
        org = Organization(name=org_name, slug=f"slug-{uuid.uuid4().hex[:10]}")
        db.add_all([user, org])
        await db.flush()
        db.add(OrgMember(organization_id=org.id, user_id=user.id, role=role))
        await db.commit()
        await db.refresh(user)
        await db.refresh(org)
        return user, org


def _ctx_for(user: User, org: Organization, role: str = "OWNER") -> RequestContext:
    return RequestContext(
        user_id=str(user.id),
        user=user,
        organization_id=str(org.id),
        organization_role=role,
        auth_method="TEST",
    )


async def test_journey_gateway_to_backend_auth_and_trace_propagation(
    integration_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Gateway -> Backend preserves W3C traceparent, request ID, and correlation ID through auth."""
    client, _sf, _redis = integration_env
    gw_app = _load_gateway_app()

    trace_id = "4bf92f3577b34da6a3ce929d0e0e4736"
    incoming_tp = f"00-{trace_id}-00f067aa0ba902b7-01"
    headers = {
        "traceparent": incoming_tp,
        "X-Request-ID": "req-cross-001",
        "X-Correlation-ID": "corr-cross-001",
    }

    # 1. Request enters gateway edge service
    async with AsyncClient(transport=ASGITransport(app=gw_app), base_url="http://gateway") as gw:
        gw_resp = await gw.get("/api/v1/health", headers=headers)
        assert gw_resp.status_code == 200
        assert gw_resp.headers["x-request-id"] == "req-cross-001"
        assert gw_resp.headers["x-correlation-id"] == "corr-cross-001"
        gw_tp = gw_resp.headers["traceparent"]
        assert gw_tp.startswith(f"00-{trace_id}-")

    # 2. Backend completes full OTP auth lifecycle while forwarding gateway trace headers
    email = f"journey_{uuid.uuid4().hex[:8]}@example.com"
    tokens = await _register_and_login(client, monkeypatch, email, "Journey User")
    access_token = tokens["access_token"]
    refresh_token = tokens["refresh_token"]

    profile = await client.get(
        "/api/v1/users/profile",
        headers={
            "Authorization": f"Bearer {access_token}",
            "traceparent": gw_tp,
            "X-Correlation-ID": "corr-cross-001",
        },
    )
    assert profile.status_code == 200, profile.text
    assert profile.json()["email"] == email
    assert profile.headers["x-correlation-id"] == "corr-cross-001"
    assert profile.headers["traceparent"].startswith(f"00-{trace_id}-")

    # 3. Unauthenticated request fails closed (clear session cookie set by login),
    # refresh rotates tokens (mock upstream Supabase endpoint), logout revokes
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
    client.cookies.clear()
    assert (await client.get("/api/v1/users/profile")).status_code == 401
    refreshed = await client.post("/api/v1/auth/refresh", json={"refresh_token": refresh_token})
    assert refreshed.status_code == 200, refreshed.text
    new_access = refreshed.json()["access_token"]

    logout = await client.post(
        "/api/v1/auth/logout",
        headers={"Authorization": f"Bearer {new_access}"},
    )
    assert logout.status_code == 204


async def test_journey_core_crud_watchlist_journal_cache_and_idempotency(
    integration_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Watchlist cache coherence, journal idempotency conflicts, and cross-user isolation."""
    client, session_factory, _redis = integration_env

    alice_tokens = await _register_and_login(
        client, monkeypatch, f"alice_{uuid.uuid4().hex[:8]}@example.com", "Alice"
    )
    client.cookies.clear()
    bob_tokens = await _register_and_login(
        client, monkeypatch, f"bob_{uuid.uuid4().hex[:8]}@example.com", "Bob"
    )
    client.cookies.clear()
    alice_h = {"Authorization": f"Bearer {alice_tokens['access_token']}"}
    bob_h = {"Authorization": f"Bearer {bob_tokens['access_token']}"}

    # --- Watchlist CRUD + cache invalidation ---
    w_add = await client.post("/api/v1/watchlist", json={"symbol": "reliance"}, headers=alice_h)
    assert w_add.status_code == 200, w_add.text
    assert w_add.json()["symbols"] == ["RELIANCE"]

    # Populate cache via GET
    w_get_1 = await client.get("/api/v1/watchlist", headers=alice_h)
    assert w_get_1.status_code == 200
    assert w_get_1.json()["symbols"] == ["RELIANCE"]

    # Duplicate add is idempotent
    w_dup = await client.post("/api/v1/watchlist", json={"symbol": "RELIANCE"}, headers=alice_h)
    assert w_dup.status_code == 200
    assert w_dup.json()["symbols"] == ["RELIANCE"]

    # Bob's watchlist is isolated
    w_bob = await client.get("/api/v1/watchlist", headers=bob_h)
    assert w_bob.status_code == 200
    assert w_bob.json()["symbols"] == []

    # Delete invalidates cache so immediate GET reflects empty list
    w_del = await client.delete("/api/v1/watchlist/RELIANCE", headers=alice_h)
    assert w_del.status_code == 200
    w_get_2 = await client.get("/api/v1/watchlist", headers=alice_h)
    assert w_get_2.status_code == 200
    assert w_get_2.json()["symbols"] == []

    # --- Journal CRUD + Idempotency-Key + isolation ---
    payload = {
        "symbol": "TCS",
        "notes": "Breakout pullback review",
        "tags": "momentum,swing",
        "rating": 4,
        "entry_price": 3950.0,
        "exit_price": 4025.0,
        "quantity": 5,
        "direction": "LONG",
    }
    idem_headers = {**alice_h, "Idempotency-Key": "journal-create-001"}
    j1 = await client.post("/api/v1/journal", json=payload, headers=idem_headers)
    assert j1.status_code == 201, j1.text
    entry_id = j1.json()["id"]

    # Retry with same key & payload replays the exact same resource without duplicating rows
    j2 = await client.post("/api/v1/journal", json=payload, headers=idem_headers)
    assert j2.status_code == 201, j2.text
    assert j2.json()["id"] == entry_id

    async with session_factory() as db:
        rows = (await db.execute(select(TradeJournal))).scalars().all()
        assert len(rows) == 1

    # Reusing same Idempotency-Key with a different payload must return 422
    j_conflict = await client.post(
        "/api/v1/journal",
        json={**payload, "notes": "Mutated payload"},
        headers=idem_headers,
    )
    assert j_conflict.status_code == 422, j_conflict.text

    # Bob cannot delete Alice's journal entry
    assert (await client.delete(f"/api/v1/journal/{entry_id}", headers=bob_h)).status_code == 404

    # Alice deletes her entry cleanly, second delete is 404
    assert (await client.delete(f"/api/v1/journal/{entry_id}", headers=alice_h)).status_code == 204
    assert (await client.delete(f"/api/v1/journal/{entry_id}", headers=alice_h)).status_code == 404


async def test_journey_payments_intent_confirm_history_cancel_and_isolation(
    integration_env,
) -> None:
    """Server-side pricing, idempotent intent/confirm, org isolation, and cancellation."""
    client, session_factory, _redis = integration_env

    alice, alice_org = await _seed_user_with_org(
        session_factory, email="billing-alice@example.com", org_name="Alice Quant Org"
    )
    bob, bob_org = await _seed_user_with_org(
        session_factory, email="billing-bob@example.com", org_name="Bob Quant Org"
    )

    async with session_factory() as db:
        plan = Plan(
            name=f"Pro-{uuid.uuid4().hex[:6]}",
            description="Pro analytics plan",
            price_inr=1499.00,
            billing_period="monthly",
            is_active=True,
        )
        db.add(plan)
        await db.commit()
        await db.refresh(plan)
        plan_id = str(plan.id)

    # 1. Alice creates intent idempotently
    app.dependency_overrides[get_current_context] = lambda: _ctx_for(alice, alice_org)
    intent_h = {"Idempotency-Key": "pay-intent-001"}
    r1 = await client.post(
        "/api/v1/payments/intents",
        json={"plan_id": plan_id, "method": "UPI", "currency": "INR"},
        headers=intent_h,
    )
    assert r1.status_code == 200, r1.text
    intent_data = r1.json()
    assert intent_data["is_test_mode"] is True
    intent_id = intent_data["intent_id"]

    r2 = await client.post(
        "/api/v1/payments/intents",
        json={"plan_id": plan_id, "method": "UPI", "currency": "INR"},
        headers=intent_h,
    )
    assert r2.status_code == 200, r2.text
    assert r2.json()["intent_id"] == intent_id

    async with session_factory() as db:
        events = (
            await db.execute(select(PaymentEvent).where(PaymentEvent.event_type == "intent.created"))
        ).scalars().all()
        assert len(events) == 1
        assert events[0].payload["amount_inr"] == 1499.0

    # 2. Cross-org isolation: Bob cannot confirm Alice's intent
    app.dependency_overrides[get_current_context] = lambda: _ctx_for(bob, bob_org)
    cross_confirm = await client.post(
        "/api/v1/payments/confirm",
        json={"intent_id": intent_id, "razorpay_payment_id": "pay_cross_attempt"},
    )
    assert cross_confirm.status_code == 404

    # 3. Alice confirms intent idempotently -> activates OrganizationSubscription
    app.dependency_overrides[get_current_context] = lambda: _ctx_for(alice, alice_org)
    confirm_h = {"Idempotency-Key": "pay-confirm-001"}
    c1 = await client.post(
        "/api/v1/payments/confirm",
        json={"intent_id": intent_id, "razorpay_payment_id": "pay_test_001"},
        headers=confirm_h,
    )
    assert c1.status_code == 200, c1.text
    assert c1.json()["status"] == "success"

    c2 = await client.post(
        "/api/v1/payments/confirm",
        json={"intent_id": intent_id, "razorpay_payment_id": "pay_test_001"},
        headers=confirm_h,
    )
    assert c2.status_code == 200, c2.text
    assert c2.json()["intent_id"] == intent_id

    # 4. Payment history is tenant-scoped
    alice_hist = await client.get("/api/v1/payments/history")
    assert alice_hist.status_code == 200
    assert len(alice_hist.json()["items"]) == 1
    assert alice_hist.json()["items"][0]["amount"] == 1499.0

    app.dependency_overrides[get_current_context] = lambda: _ctx_for(bob, bob_org)
    bob_hist = await client.get("/api/v1/payments/history")
    assert bob_hist.status_code == 200
    assert bob_hist.json()["items"] == []

    # 5. Cancel subscription flips real DB flag
    app.dependency_overrides[get_current_context] = lambda: _ctx_for(alice, alice_org)
    cancel = await client.post(
        "/api/v1/payments/cancel-subscription",
        headers={"Idempotency-Key": "pay-cancel-001"},
    )
    assert cancel.status_code == 200, cancel.text
    assert cancel.json()["status"] == "pending_cancellation"

    async with session_factory() as db:
        sub = (
            await db.execute(
                select(OrganizationSubscription).where(
                    OrganizationSubscription.organization_id == alice_org.id
                )
            )
        ).scalar_one()
        assert sub.status == "active"
        assert sub.cancel_at_period_end is True


async def test_journey_webhook_hmac_queue_worker_sweeper_and_dlq(
    integration_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Webhook verifies HMAC, deduplicates, queues to webhooks worker, sweeps stale, and redacts DLQ."""
    client, session_factory, fake_redis = integration_env
    settings = get_settings()

    _user, org = await _seed_user_with_org(
        session_factory, email="webhook-org@example.com", org_name="Webhook Org"
    )
    async with session_factory() as db:
        plan = Plan(name=f"WH-{uuid.uuid4().hex[:6]}", price_inr=999.0, is_active=True)
        db.add(plan)
        await db.flush()
        db.add(
            OrganizationSubscription(
                organization_id=org.id,
                plan_id=plan.id,
                status="active",
                provider="razorpay",
                provider_subscription_id="sub_int_001",
            )
        )
        await db.commit()

    webhook_secret = "whsec_integration_test_secret"
    body = json.dumps(
        {
            "event": "subscription.cancelled",
            "payload": {"subscription": {"entity": {"id": "sub_int_001"}}},
        }
    ).encode("utf-8")
    valid_sig = hmac.new(webhook_secret.encode(), body, hashlib.sha256).hexdigest()

    import app.api.v1.payments as payments_api

    enqueued_ids: list[str] = []
    monkeypatch.setattr(settings, "ENVIRONMENT", "test")
    monkeypatch.setattr(settings, "RAZORPAY_WEBHOOK_SECRET", webhook_secret)
    monkeypatch.setattr(celery_app.conf, "task_always_eager", False)
    # Route subscription.cancelled through the async Celery queue path for this journey test.
    monkeypatch.setattr(payments_api, "SUBSCRIPTION_EVENTS", frozenset())
    monkeypatch.setattr(webhook_tasks, "async_session_factory", session_factory)
    monkeypatch.setattr(
        webhook_tasks.process_payment_webhook_event,
        "delay",
        lambda eid: enqueued_ids.append(eid),
    )

    # 1. Invalid signature rejected before any DB insert
    bad = await client.post(
        "/api/v1/payments/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "x-razorpay-signature": "bad_sig",
            "x-razorpay-event-id": "evt_bad_1",
        },
    )
    assert bad.status_code == 400
    assert enqueued_ids == []

    # 2. Valid signature persists pending event and enqueues worker
    ok = await client.post(
        "/api/v1/payments/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "x-razorpay-signature": valid_sig,
            "x-razorpay-event-id": "evt_valid_1",
        },
    )
    assert ok.status_code == 200, ok.text
    payload = ok.json()
    assert payload["status"] == "queued"
    event_id = payload["event_id"]
    assert enqueued_ids == [event_id]

    # 3. Duplicate webhook delivery is acknowledged without re-enqueueing
    dup = await client.post(
        "/api/v1/payments/webhook",
        content=body,
        headers={
            "Content-Type": "application/json",
            "x-razorpay-signature": valid_sig,
            "x-razorpay-event-id": "evt_valid_1",
        },
    )
    assert dup.status_code == 200
    assert dup.json()["status"] == "duplicate"
    assert enqueued_ids == [event_id]

    # 4. Worker processes event idempotently and transitions subscription status
    res1 = await webhook_tasks.process_payment_event_by_id(event_id)
    assert res1["status"] == "processed"
    res2 = await webhook_tasks.process_payment_event_by_id(event_id)
    assert res2["status"] == "already_processed"

    async with session_factory() as db:
        sub = (
            await db.execute(
                select(OrganizationSubscription).where(
                    OrganizationSubscription.provider_subscription_id == "sub_int_001"
                )
            )
        ).scalar_one()
        assert sub.status == "cancelled"

    # 5. Sweeper replays stale pending PaymentEvent rows
    async with session_factory() as db:
        stale = PaymentEvent(
            provider="razorpay",
            provider_event_id="evt_stale_001",
            event_type="subscription.activated",
            payload={"event": "subscription.activated"},
            processing_status="pending",
            received_at=datetime.now(UTC) - timedelta(minutes=10),
        )
        db.add(stale)
        await db.commit()
        await db.refresh(stale)
        stale_id = str(stale.id)

    enqueued_ids.clear()
    requeued = await webhook_tasks._sweep_pending_payment_events(max_age_minutes=2)
    assert requeued == 1
    assert enqueued_ids == [stale_id]

    # 6. DLQ persists terminal failure record with secrets scrubbed
    await push_to_dlq(
        task_name="app.tasks.webhook_tasks.process_payment_webhook_event",
        queue="webhooks",
        task_id="task-dlq-001",
        args=(stale_id,),
        kwargs={"signature": "sensitive-hmac", "api_key": "secret-key"},
        error="RuntimeError: upstream timeout",
        retries=5,
        redis_client=fake_redis,
    )
    entries = await list_dlq_entries(queue="webhooks", redis_client=fake_redis)
    assert len(entries) == 1
    assert entries[0]["kwargs"]["signature"] == "[REDACTED]"
    assert entries[0]["kwargs"]["api_key"] == "[REDACTED]"


async def test_journey_queue_isolation_and_kill_switch_audit(integration_env) -> None:
    """Celery isolates critical queues and kill-switch persists fail-closed audit state."""
    _client, session_factory, fake_redis = integration_env
    settings = get_settings()

    # Paper-trading safety defaults hold end-to-end
    assert settings.PAPER_TRADING_ONLY is True
    assert settings.LIVE_ORDER_EXECUTION_ENABLED is False

    # Critical queues are isolated from heavy ML/backtest queues
    routes = celery_app.conf.task_routes
    assert routes["app.tasks.webhook_tasks.*"]["queue"] == "webhooks"
    assert routes["app.tasks.email_tasks.*"]["queue"] == "email"
    assert routes["app.tasks.alert_tasks.*"]["queue"] == "alerts"
    assert routes["app.tasks.autotrade_tasks.*"]["queue"] == "trading"
    assert routes["app.tasks.backtest_tasks.*"]["queue"] == "backtest"
    assert routes["app.tasks.prediction_tasks.*"]["queue"] == "ml"

    # Kill-switch state persists and emits AuditLog entry
    reset_local_kill_switch_for_tests()
    async with session_factory() as db:
        state = await engage_kill_switch(
            reason="integration_test_trip",
            triggered_by=str(uuid.uuid4()),
            db=db,
        )
        assert state["active"] is True
        audits = (await db.execute(select(AuditLog))).scalars().all()
        assert any(a.action == "KILL_SWITCH_ENGAGED" for a in audits)

    assert await fake_redis.get(KILL_SWITCH_REDIS_KEY) is not None
    status = await get_kill_switch_status()
    assert status["active"] is True

    # Clean reset removes Redis key and records audit entry
    async with session_factory() as db:
        reset_state = await reset_kill_switch(
            reason="integration_test_reset",
            triggered_by=str(uuid.uuid4()),
            db=db,
        )
        assert reset_state["active"] is False
        audits = (await db.execute(select(AuditLog))).scalars().all()
        assert any(a.action == "KILL_SWITCH_RESET" for a in audits)
    assert await fake_redis.get(KILL_SWITCH_REDIS_KEY) is None
    reset_local_kill_switch_for_tests()
