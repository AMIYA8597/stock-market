"""Razorpay order events grant the plan to the organization that paid for it.

Before this change the webhook only acted on Razorpay *Subscription* events
(subscription.activated and the like, keyed by a ``sub_...`` id). This app sells
one-time Razorpay *Orders*, so the events Razorpay actually sends for a payment
(order.paid, payment.captured) changed nothing: a customer whose browser never
reached /confirm paid and kept their old plan. Redeliveries were not
deduplicated either, because Razorpay bodies have no top-level "id"; the event
id travels in the x-razorpay-event-id header.

These tests run against a real in-memory SQLite database, so the lookup of the
order id inside the intent's JSON payload and the subscription upsert actually
execute instead of being faked.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import types
import uuid
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.api.v1 import payments as pay
from app.core.security import RequestContext
from app.models.billing import OrganizationSubscription, PaymentEvent, Plan
from app.models.identity import Organization

WEBHOOK_SECRET = "webhook-secret-for-unit-tests"
KEY_SECRET = "key-secret-for-unit-tests"


@pytest.fixture(autouse=True)
def production_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        pay,
        "settings",
        types.SimpleNamespace(
            ENVIRONMENT="production",
            RAZORPAY_KEY_ID="key-id-for-unit-tests",
            RAZORPAY_KEY_SECRET=KEY_SECRET,
            RAZORPAY_WEBHOOK_SECRET=WEBHOOK_SECRET,
        ),
    )


@pytest_asyncio.fixture
async def session(monkeypatch: pytest.MonkeyPatch):
    from app.core.celery_app import celery_app
    from app.tasks import webhook_tasks

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    tables = [m.__table__ for m in (Organization, Plan, OrganizationSubscription, PaymentEvent)]
    async with engine.begin() as conn:
        await conn.run_sync(lambda c: Plan.metadata.create_all(c, tables=tables))
    factory = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(webhook_tasks, "async_session_factory", factory)
    # Run inline so these unit tests stay deterministic even when a real Redis
    # broker is running (e.g. GitHub Actions redis:7 service container).
    monkeypatch.setattr(celery_app.conf, "task_always_eager", True)
    async with factory() as s:
        yield s
    await engine.dispose()


# ─── helpers ─────────────────────────────────────────────────────────────────


async def _seed(
    session: AsyncSession,
    *,
    order_id: str = "order_A",
    status: str = "pending",
    amount_inr: float | None = 499.0,
    paid_with: str | None = None,
) -> types.SimpleNamespace:
    """An organization, a plan, and the intent /payments/intents records for its order."""
    org = Organization(name="Acme", slug=f"acme-{uuid.uuid4().hex[:8]}")
    plan = Plan(name=f"Pro {uuid.uuid4().hex[:8]}", price_inr=Decimal("499.00"))
    session.add_all([org, plan])
    await session.flush()
    payload: dict[str, Any] = {
        "plan_id": str(plan.id),
        "organization_id": str(org.id),
        "provider_order_id": order_id,
        "currency": "INR",
        "method": None,
    }
    if amount_inr is not None:
        payload["amount_inr"] = amount_inr
    if paid_with is not None:
        payload["razorpay_payment_id"] = paid_with
    intent = PaymentEvent(
        provider="razorpay",
        provider_event_id=f"pi_{uuid.uuid4().hex[:16]}",
        event_type="intent.created",
        payload=payload,
        processing_status=status,
    )
    session.add(intent)
    await session.commit()
    return types.SimpleNamespace(org_id=org.id, plan_id=plan.id, intent_id=intent.provider_event_id)


def _event(
    event: str,
    *,
    order_id: str = "order_A",
    payment_id: str = "pay_1",
    amount: int = 49900,
    currency: str = "INR",
    status: str = "captured",
) -> dict[str, Any]:
    """A body shaped like Razorpay's documented webhook payloads (no top-level id)."""
    payment = {
        "id": payment_id,
        "entity": "payment",
        "amount": amount,
        "currency": currency,
        "status": status,
        "order_id": order_id,
        "method": "upi",
        "captured": status == "captured",
    }
    inner: dict[str, Any] = {"payment": {"entity": payment}}
    if event.startswith("order."):
        inner["order"] = {
            "entity": {
                "id": order_id,
                "entity": "order",
                "amount": amount,
                "amount_paid": amount,
                "amount_due": 0,
                "currency": currency,
                "status": "paid",
            }
        }
    return {
        "entity": "event",
        "account_id": "acc_unit_test",
        "event": event,
        "contains": list(inner),
        "payload": inner,
        "created_at": 1767000000,
    }


class _Request:
    def __init__(self, raw: bytes, headers: dict[str, str]) -> None:
        self._raw = raw
        self.headers = headers

    async def body(self) -> bytes:
        return self._raw


def _delivery(body: dict[str, Any], event_id: str | None = "evt_1", secret: str = WEBHOOK_SECRET) -> _Request:
    """A webhook request signed the way Razorpay signs it: HMAC-SHA256 of the raw body."""
    raw = json.dumps(body).encode()
    headers = {"x-razorpay-signature": hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()}
    if event_id is not None:
        headers["x-razorpay-event-id"] = event_id
    return _Request(raw, headers)


def _ctx(org_id: uuid.UUID) -> RequestContext:
    return RequestContext(user_id="user-1", organization_id=str(org_id), organization_role="OWNER")


async def _one(session: AsyncSession, stmt: Any) -> Any:
    # populate_existing: read what is in the database, not what the session holds.
    return (await session.execute(stmt.execution_options(populate_existing=True))).scalar_one_or_none()


async def _intent(session: AsyncSession, seed: types.SimpleNamespace) -> PaymentEvent:
    return await _one(session, select(PaymentEvent).where(PaymentEvent.provider_event_id == seed.intent_id))


async def _audit(session: AsyncSession, event_id: str) -> PaymentEvent:
    return await _one(session, select(PaymentEvent).where(PaymentEvent.provider_event_id == event_id))


async def _subscription(session: AsyncSession, org_id: uuid.UUID) -> OrganizationSubscription | None:
    return await _one(
        session, select(OrganizationSubscription).where(OrganizationSubscription.organization_id == org_id)
    )


async def _all_subscriptions(session: AsyncSession) -> list[OrganizationSubscription]:
    stmt = select(OrganizationSubscription).execution_options(populate_existing=True)
    return list((await session.execute(stmt)).scalars().all())


# ─── order events grant the plan ─────────────────────────────────────────────


async def test_order_paid_grants_the_plan_to_the_organization_that_paid(session):
    seed = await _seed(session, order_id="order_A")
    bystander = await _seed(session, order_id="order_B")

    out = await pay.razorpay_webhook(_delivery(_event("order.paid", order_id="order_A")), session)

    assert out == {"status": "ok"}
    sub = await _subscription(session, seed.org_id)
    assert sub is not None
    assert (sub.plan_id, sub.status, sub.provider) == (seed.plan_id, "active", "razorpay")
    assert sub.provider_subscription_id == "order_A"
    intent = await _intent(session, seed)
    assert intent.processing_status == "processed"
    assert intent.payload["razorpay_payment_id"] == "pay_1"
    audit = await _audit(session, "evt_1")
    assert (audit.event_type, audit.processing_status) == ("order.paid", "processed")
    # Another organization with its own unpaid order is untouched.
    assert await _subscription(session, bystander.org_id) is None
    assert (await _intent(session, bystander)).processing_status == "pending"


async def test_payment_captured_without_an_order_entity_also_grants_the_plan(session):
    seed = await _seed(session)

    await pay.razorpay_webhook(_delivery(_event("payment.captured")), session)

    sub = await _subscription(session, seed.org_id)
    assert sub is not None
    assert (sub.plan_id, sub.status) == (seed.plan_id, "active")


async def test_existing_subscription_switches_plan_and_keeps_its_first_order_id(session):
    seed = await _seed(session, order_id="order_NEW")
    old_plan = Plan(name=f"Basic {uuid.uuid4().hex[:8]}", price_inr=Decimal("99.00"))
    session.add(old_plan)
    await session.flush()
    session.add(
        OrganizationSubscription(
            organization_id=seed.org_id,
            plan_id=old_plan.id,
            status="cancelled",
            provider="razorpay",
            provider_subscription_id="order_OLD",
        )
    )
    await session.commit()

    await pay.razorpay_webhook(_delivery(_event("order.paid", order_id="order_NEW")), session)

    sub = await _subscription(session, seed.org_id)
    assert sub is not None
    assert (sub.plan_id, sub.status) == (seed.plan_id, "active")
    # Existing rows are not rewritten: the column keeps the order that first
    # created the subscription, and order events never read it.
    assert sub.provider_subscription_id == "order_OLD"


async def test_order_paid_and_payment_captured_for_one_payment_activate_once(session):
    seed = await _seed(session)

    await pay.razorpay_webhook(_delivery(_event("payment.captured"), event_id="evt_captured"), session)
    await pay.razorpay_webhook(_delivery(_event("order.paid"), event_id="evt_paid"), session)

    assert (await _audit(session, "evt_captured")).processing_status == "processed"
    assert (await _audit(session, "evt_paid")).processing_status == "processed"
    assert [(s.organization_id, s.status) for s in await _all_subscriptions(session)] == [(seed.org_id, "active")]


async def test_captured_payment_completes_an_intent_whose_browser_confirmation_failed(session):
    # /confirm marks the intent "failed" when the browser sends a bad or missing
    # checkout signature. Razorpay's signed event is still proof of payment.
    seed = await _seed(session, status="failed")

    await pay.razorpay_webhook(_delivery(_event("order.paid")), session)

    intent = await _intent(session, seed)
    assert (intent.processing_status, intent.error_message) == ("processed", None)
    sub = await _subscription(session, seed.org_id)
    assert sub is not None and sub.status == "active"


async def test_intent_from_before_amounts_were_recorded_is_still_activated(session):
    seed = await _seed(session, amount_inr=None)

    await pay.razorpay_webhook(_delivery(_event("order.paid")), session)

    sub = await _subscription(session, seed.org_id)
    assert sub is not None and sub.status == "active"


# ─── events that must not grant anything ─────────────────────────────────────


async def test_redelivered_event_is_acknowledged_once(session):
    await _seed(session)
    body = _event("order.paid")

    assert await pay.razorpay_webhook(_delivery(body, event_id="evt_retry"), session) == {"status": "ok"}
    assert await pay.razorpay_webhook(_delivery(body, event_id="evt_retry"), session) == {"status": "duplicate"}

    rows = (
        await session.execute(select(PaymentEvent).where(PaymentEvent.provider_event_id == "evt_retry"))
    ).scalars().all()
    assert len(rows) == 1


async def test_event_for_an_unknown_order_changes_nothing(session):
    seed = await _seed(session, order_id="order_A")

    out = await pay.razorpay_webhook(_delivery(_event("order.paid", order_id="order_ELSEWHERE")), session)

    assert out == {"status": "ok"}  # acknowledged, so Razorpay stops retrying
    audit = await _audit(session, "evt_1")
    assert (audit.processing_status, audit.error_message) == ("ignored", "No payment intent for order order_ELSEWHERE")
    assert await _subscription(session, seed.org_id) is None
    assert (await _intent(session, seed)).processing_status == "pending"


@pytest.mark.parametrize(("amount", "currency"), [(100, "INR"), (49900, "USD")])
async def test_payment_that_does_not_match_its_intent_is_not_applied(session, amount, currency):
    seed = await _seed(session)

    await pay.razorpay_webhook(_delivery(_event("order.paid", amount=amount, currency=currency)), session)

    assert (await _audit(session, "evt_1")).processing_status == "failed"
    assert await _subscription(session, seed.org_id) is None
    assert (await _intent(session, seed)).processing_status == "pending"


async def test_authorized_but_uncaptured_payment_grants_nothing(session):
    seed = await _seed(session)

    await pay.razorpay_webhook(_delivery(_event("payment.authorized", status="authorized")), session)

    assert (await _audit(session, "evt_1")).processing_status == "ignored"
    assert await _subscription(session, seed.org_id) is None


async def test_test_mode_intent_is_never_activated_by_a_webhook(session):
    seed = await _seed(session, status="test_mode")

    await pay.razorpay_webhook(_delivery(_event("order.paid")), session)

    assert (await _audit(session, "evt_1")).processing_status == "ignored"
    assert await _subscription(session, seed.org_id) is None
    assert (await _intent(session, seed)).processing_status == "test_mode"


async def test_second_captured_payment_for_a_paid_order_is_flagged_not_applied(session):
    seed = await _seed(session, status="processed", paid_with="pay_1")

    await pay.razorpay_webhook(_delivery(_event("payment.captured", payment_id="pay_2")), session)

    audit = await _audit(session, "evt_1")
    assert audit.processing_status == "failed"
    assert "pay_2" in (audit.error_message or "")
    assert (await _intent(session, seed)).payload["razorpay_payment_id"] == "pay_1"


async def test_order_event_with_null_entities_is_ignored(session):
    body = {"event": "order.paid", "payload": {"payment": None, "order": {"entity": None}}}

    assert await pay.razorpay_webhook(_delivery(body), session) == {"status": "ok"}

    audit = await _audit(session, "evt_1")
    assert (audit.processing_status, audit.error_message) == ("ignored", "Event has no order id or payment id")


async def test_unhandled_event_is_recorded_as_ignored(session):
    # Refunds are recorded but do not cancel a plan; that stays a manual decision.
    await pay.razorpay_webhook(_delivery({"event": "refund.processed", "payload": {}}), session)

    audit = await _audit(session, "evt_1")
    assert (audit.processing_status, audit.error_message) == (
        "ignored",
        "Unhandled webhook event_type=refund.processed",
    )


async def test_unverified_request_cannot_take_a_real_event_id(session):
    seed = await _seed(session)
    forged = _delivery(_event("order.paid"), event_id="evt_9", secret="not-the-webhook-secret")

    with pytest.raises(HTTPException) as exc:
        await pay.razorpay_webhook(forged, session)

    assert exc.value.status_code == 400
    # Unverified webhooks are rejected before persisting to prevent table-flooding DoS.
    stored = (
        await session.execute(select(PaymentEvent).where(PaymentEvent.event_type == "order.paid"))
    ).scalars().all()
    assert len(stored) == 0
    assert await _subscription(session, seed.org_id) is None

    # The genuine event with that id is processed, not dismissed as a duplicate.
    assert await pay.razorpay_webhook(_delivery(_event("order.paid"), event_id="evt_9"), session) == {"status": "ok"}
    sub = await _subscription(session, seed.org_id)
    assert sub is not None and sub.status == "active"


# ─── /confirm and the webhook agree ──────────────────────────────────────────


async def test_confirm_after_the_webhook_reports_the_same_payment_as_success(session):
    # The webhook can land before the browser's /confirm call. Answering 409
    # there made the checkout page tell a paying customer verification failed.
    seed = await _seed(session)
    await pay.razorpay_webhook(_delivery(_event("order.paid")), session)

    out = await pay.confirm_intent(
        pay.ConfirmPayload(intent_id=seed.intent_id, razorpay_payment_id="pay_1", razorpay_signature="unused"),
        _ctx(seed.org_id),
        session,
    )
    assert out["status"] == "success"
    assert out["completed_at"]

    with pytest.raises(HTTPException) as exc:
        await pay.confirm_intent(
            pay.ConfirmPayload(intent_id=seed.intent_id, razorpay_payment_id="pay_other", razorpay_signature="x"),
            _ctx(seed.org_id),
            session,
        )
    assert exc.value.status_code == 409


async def test_webhook_after_confirm_changes_nothing(session):
    seed = await _seed(session)
    signature = hmac.new(KEY_SECRET.encode(), b"order_A|pay_1", hashlib.sha256).hexdigest()
    out = await pay.confirm_intent(
        pay.ConfirmPayload(intent_id=seed.intent_id, razorpay_payment_id="pay_1", razorpay_signature=signature),
        _ctx(seed.org_id),
        session,
    )
    assert out["status"] == "success"

    await pay.razorpay_webhook(_delivery(_event("order.paid")), session)

    assert (await _audit(session, "evt_1")).processing_status == "processed"
    assert [(s.organization_id, s.status) for s in await _all_subscriptions(session)] == [(seed.org_id, "active")]


# ─── creating the intent ─────────────────────────────────────────────────────


def test_web_checkout_body_without_method_is_valid():
    # apps/web sends only {"plan_id": ...}; with method required, every web
    # checkout was rejected with a 422 before an order existed.
    body = pay.IntentPayload.model_validate({"plan_id": str(uuid.uuid4())})
    assert (body.method, body.currency) == (None, "INR")


async def test_intent_records_inr_and_no_method(session, monkeypatch):
    monkeypatch.setattr(pay.settings, "ENVIRONMENT", "development")
    seed = await _seed(session)

    out = await pay.create_intent(pay.IntentPayload(plan_id=str(seed.plan_id)), _ctx(seed.org_id), session)

    intent = await _one(session, select(PaymentEvent).where(PaymentEvent.provider_event_id == out["intent_id"]))
    assert intent.processing_status == "test_mode"
    assert (intent.payload["currency"], intent.payload["method"], intent.payload["amount_inr"]) == ("INR", None, 499.0)


async def test_intent_in_another_currency_is_refused(session, monkeypatch):
    # The amount is the plan's rupee price in paise; charging that many minor
    # units of a client-chosen currency could cost a small fraction of the price.
    from pydantic import ValidationError

    monkeypatch.setattr(pay.settings, "ENVIRONMENT", "development")
    seed = await _seed(session)

    with pytest.raises((HTTPException, ValidationError)) as exc:
        await pay.create_intent(
            pay.IntentPayload(plan_id=str(seed.plan_id), currency="IDR"), _ctx(seed.org_id), session
        )

    if isinstance(exc.value, HTTPException):
        assert exc.value.status_code == 400
    intents = (
        await session.execute(select(PaymentEvent).where(PaymentEvent.event_type == "intent.created"))
    ).scalars().all()
    assert [i.provider_event_id for i in intents] == [seed.intent_id]
