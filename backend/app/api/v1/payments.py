import hashlib
import hmac
import json
import logging
import uuid
from datetime import UTC, datetime
<<<<<<< HEAD
from typing import Any
=======
from typing import Annotated, Literal
>>>>>>> origin/fix/test-db-guard-invitations-ui

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.cache import CacheKey, CacheTTL, get_or_set, invalidate_subscription
from app.core.config import get_settings
from app.core.dependencies import get_rate_limiter, require_billing_role
from app.core.idempotency import (
    run_idempotent,
    validate_idempotency_key,
)
from app.core.rbac import Permission, require_permission
from app.core.security import RequestContext, get_current_context
from app.database.connection import get_db
from app.models.billing import OrganizationSubscription, PaymentEvent, Plan

logger = logging.getLogger(__name__)
settings = get_settings()
router = APIRouter(prefix="/payments", tags=["payments"])

def _is_placeholder(value: str | None) -> bool:
    if not value:
        return True
    return "replace_me" in value.lower()


def _is_production() -> bool:
    """Single source of truth for the production check used by every payment guard.

    Defaults to production when ENVIRONMENT is missing, so an unconfigured
    deployment fails closed (no test-mode payments, no unsigned webhooks).
    """
    return str(getattr(settings, "ENVIRONMENT", "production")).strip().lower() == "production"

class SubscriptionResponse(BaseModel):
    id: str
    status: str
    plan_name: str
    current_period_end: str | None
    cancel_at_period_end: bool = False

@router.get("/methods")
async def get_payment_methods():
    return {
        "methods": [
            {"code": "UPI", "label": "UPI", "enabled": True, "min_amount": 1, "max_amount": 100000},
            {"code": "CARD", "label": "Credit/Debit Card", "enabled": True, "min_amount": 100, "max_amount": 500000},
            {"code": "NETBANKING", "label": "Net Banking", "enabled": True, "min_amount": 100, "max_amount": 500000},
        ],
        "generated_at": datetime.now(UTC).isoformat(),
    }


@router.get("/balance")
async def get_wallet_balance(
    ctx: RequestContext = Depends(require_permission(Permission.BILLING_READ, require_org=True)),
):
    return {"currency": "INR", "wallet_balance": 0, "updated_at": datetime.now(UTC).isoformat()}


@router.get("/history")
async def get_payment_history(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    ctx: RequestContext = Depends(require_permission(Permission.BILLING_READ, require_org=True)),
    db: AsyncSession = Depends(get_db),
):
    if not ctx.organization_id:
        return {"items": [], "total": 0, "limit": limit, "offset": offset}

    # Scoped to the caller's organization. Only intent rows carry an
    # organization_id; webhook rows are provider-wide and must never be listed
    # here (that would expose other organizations' payment activity).
    result = await db.execute(
        select(PaymentEvent)
        .where(
            PaymentEvent.event_type == "intent.created",
            PaymentEvent.payload["organization_id"].as_string() == str(ctx.organization_id),
            PaymentEvent.processing_status.in_(["processed", "test_mode"]),
        )
        .order_by(PaymentEvent.received_at.desc())
        .offset(offset)
        .limit(limit)
    )
    events = result.scalars().all()
    items = []
    for e in events:
        payload = e.payload if isinstance(e.payload, dict) else {}
        items.append({
            "payment_id": str(e.id),
            "intent_id": e.provider_event_id,
            # Amount and method are recorded when the intent is created. Intents
            # from before that change report null rather than a fabricated 0.
            "amount": payload.get("amount_inr"),
            "currency": payload.get("currency", "INR"),
            "method": payload.get("method"),
            "status": e.processing_status,
            "created_at": e.received_at.isoformat() if e.received_at else None,
            "completed_at": e.processed_at.isoformat() if e.processed_at else None,
        })
    return {"items": items, "total": len(items), "limit": limit, "offset": offset}


@router.get("/plans")
async def get_plans(db: AsyncSession = Depends(get_db)):
    async def _load() -> dict:
        result = await db.execute(select(Plan).where(Plan.is_active))
        plans = result.scalars().all()
        return {
            "items": [
                {
                    "id": str(p.id),
                    "name": p.name,
                    "description": p.description,
                    "price_inr": str(p.price_inr),
                    "billing_period": p.billing_period,
                }
                for p in plans
            ]
        }

    return await get_or_set(
        CacheKey.payments_plans(),
        _load,
        CacheTTL.PAYMENTS_PLANS,
        should_cache=lambda payload: bool(payload.get("items")),
    )

@router.get("/subscription", response_model=SubscriptionResponse | None)
async def get_subscription(
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db)
):
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization context required")

    org_id = uuid.UUID(ctx.organization_id)

    async def _load() -> dict | None:
        result = await db.execute(
            select(OrganizationSubscription, Plan)
            .join(Plan, OrganizationSubscription.plan_id == Plan.id)
            .where(OrganizationSubscription.organization_id == org_id, OrganizationSubscription.status == "active")
            .order_by(OrganizationSubscription.created_at.desc())
            .limit(1)
        )
        row = result.first()
        if not row:
            return None
        sub, plan = row
        return SubscriptionResponse(
            id=str(sub.id),
            status=sub.status,
            plan_name=plan.name,
            current_period_end=sub.current_period_end.isoformat() if sub.current_period_end else None,
            cancel_at_period_end=sub.cancel_at_period_end,
        ).model_dump(mode="json")

    cached = await get_or_set(
        CacheKey.payments_subscription(ctx.organization_id),
        _load,
        CacheTTL.PAYMENTS_SUBSCRIPTION,
        cache_none=True,
    )
    if cached is None:
        return None
    return SubscriptionResponse.model_validate(cached)


@router.post("/cancel-subscription")
async def cancel_subscription(
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=10, window=60)),
):
    """Mark the organization's active subscription to not renew.

    This never fabricates success: it only flips a real flag on the real
    subscription row, and the row must actually exist and be active.
    Access remains until the already-paid period ends (current_period_end);
    there is no prorated refund path in this Test Mode integration.
    """
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization context required")
    require_billing_role(ctx)

    async def _op() -> dict:
        org_id = uuid.UUID(ctx.organization_id)
        result = await db.execute(
            select(OrganizationSubscription).where(
                OrganizationSubscription.organization_id == org_id,
                OrganizationSubscription.status == "active",
            )
        )
        sub = result.scalar_one_or_none()
        if sub is None:
            raise HTTPException(status_code=404, detail="No active subscription to cancel")

        sub.cancel_at_period_end = True
        await db.commit()
        await invalidate_subscription(ctx.organization_id)

        return {
            "status": "pending_cancellation",
            "current_period_end": sub.current_period_end.isoformat()
            if sub.current_period_end
            else None,
        }

    return await run_idempotent(
        db,
        scope="POST:/api/v1/payments/cancel-subscription",
        actor_key=f"org:{ctx.organization_id}",
        raw_key=idempotency_key,
        payload={},
        operation=_op,
    )


# Razorpay sends these for a one-time order once the money has been taken.
# payment.authorized is deliberately absent: an authorized payment can still be
# released without capture, so it must not grant a plan.
PAID_ORDER_EVENTS = frozenset({"order.paid", "payment.captured"})
SUBSCRIPTION_EVENTS = frozenset(
    {"subscription.activated", "subscription.charged", "subscription.cancelled", "subscription.halted"}
)


def _entity(inner: dict[str, Any], name: str) -> dict[str, Any]:
    """Return ``payload.<name>.entity`` of a webhook body, tolerating explicit nulls."""
    wrapper = inner.get(name)
    entity = wrapper.get("entity") if isinstance(wrapper, dict) else None
    return entity if isinstance(entity, dict) else {}


def _mark(audit: PaymentEvent, status: str, error: str | None = None) -> None:
    audit.processing_status = status
    audit.error_message = error[:1024] if error else None
    if status == "processed":
        audit.processed_at = datetime.now(UTC)


async def _activate_intent(db: AsyncSession, intent: PaymentEvent, razorpay_payment_id: str) -> None:
    """Mark a paid intent processed and give its organization the plan it paid for.

    /confirm and the webhook both call this with the intent row locked
    (SELECT ... FOR UPDATE), so whichever arrives second sees "processed" and
    does not activate again.

    ``provider_subscription_id`` keeps the id of the order that created the
    subscription. This integration sells one-time Razorpay orders, so there is
    no Razorpay subscription id to store; order events never read this column,
    they are matched through the intent's ``provider_order_id`` instead.
    """
    payload: dict[str, Any] = dict(intent.payload) if isinstance(intent.payload, dict) else {}
    payload["razorpay_payment_id"] = razorpay_payment_id
    intent.payload = payload
    intent.processing_status = "processed"
    intent.processed_at = datetime.now(UTC)
    intent.error_message = None

    plan_id = payload.get("plan_id")
    organization_id = payload.get("organization_id")
    if not plan_id or not organization_id:
        return
    org_id = uuid.UUID(str(organization_id))
    sub_result = await db.execute(
        select(OrganizationSubscription).where(OrganizationSubscription.organization_id == org_id)
    )
    sub = sub_result.scalar_one_or_none()
    if sub is None:
        db.add(
            OrganizationSubscription(
                organization_id=org_id,
                plan_id=uuid.UUID(str(plan_id)),
                status="active",
                provider="razorpay",
                provider_subscription_id=payload.get("provider_order_id") or None,
            )
        )
    else:
        sub.plan_id = uuid.UUID(str(plan_id))
        sub.status = "active"


async def _apply_paid_order_event(db: AsyncSession, audit: PaymentEvent, inner: dict[str, Any]) -> None:
    """Grant the plan for a Razorpay order that has been paid.

    The browser normally confirms a payment through /confirm, but that call
    never happens if the tab closes or the network drops after checkout. This
    event is Razorpay's server-to-server record of the same payment.
    """
    payment = _entity(inner, "payment")
    order = _entity(inner, "order")
    order_id = str(payment.get("order_id") or order.get("id") or "")
    payment_id = str(payment.get("id") or "")
    if not order_id or not payment_id:
        _mark(audit, "ignored", "Event has no order id or payment id")
        return
    if payment.get("status") != "captured":
        _mark(audit, "ignored", f"Payment {payment_id} is not captured")
        return

    intent_result = await db.execute(
        select(PaymentEvent)
        .where(
            PaymentEvent.event_type == "intent.created",
            PaymentEvent.payload["provider_order_id"].as_string() == order_id,
        )
        .with_for_update()
    )
    intent = intent_result.scalar_one_or_none()
    if intent is None:
        _mark(audit, "ignored", f"No payment intent for order {order_id}")
        return
    intent_payload: dict[str, Any] = intent.payload if isinstance(intent.payload, dict) else {}
    if intent.processing_status == "processed":
        recorded = intent_payload.get("razorpay_payment_id")
        if recorded and recorded != payment_id:
            # A second captured payment for an order that was already paid: the
            # customer may have been charged twice, and a person has to refund it.
            logger.critical(
                "Razorpay order %s was already paid by %s; payment %s was also captured and needs review",
                order_id,
                recorded,
                payment_id,
            )
            _mark(audit, "failed", f"Order {order_id} was already paid by {recorded}; {payment_id} needs review")
            return
        # /confirm, or an earlier event for the same payment, already granted it.
        _mark(audit, "processed")
        return
    if intent.processing_status not in ("pending", "failed"):
        # test_mode intents have no real Razorpay order behind them and are never
        # activated from here. "failed" only means the browser sent a bad or
        # missing checkout signature; a captured payment for this order still
        # proves it was paid.
        _mark(audit, "ignored", f"Intent {intent.provider_event_id} is {intent.processing_status}")
        return

    amount_inr = intent_payload.get("amount_inr")
    # Intents created before amount_inr was recorded have no amount to compare;
    # Razorpay itself refuses payments that differ from the order amount.
    expected = int(round(float(amount_inr) * 100)) if amount_inr is not None else None
    try:
        paid: int | None = int(payment.get("amount"))
    except (TypeError, ValueError):
        paid = None
    currency = payment.get("currency")
    expected_currency = intent_payload.get("currency", "INR")
    if (expected is not None and paid != expected) or (currency and currency != expected_currency):
        logger.critical(
            "Razorpay payment %s for order %s does not match its intent: paid %s %s, expected %s %s",
            payment_id,
            order_id,
            paid,
            currency,
            expected,
            expected_currency,
        )
        _mark(audit, "failed", f"Paid {paid} {currency}, intent expects {expected} {expected_currency}")
        return

    await _activate_intent(db, intent, payment_id)
    _mark(audit, "processed")


async def _apply_subscription_event(
    db: AsyncSession, audit: PaymentEvent, event_type: str, inner: dict[str, Any]
) -> None:
    """Razorpay Subscriptions events.

    This integration creates one-time orders, not Razorpay subscriptions, so
    these arrive only if Razorpay Subscriptions are adopted later.
    """
    sub_id = _entity(inner, "subscription").get("id")
    if not sub_id:
        _mark(audit, "ignored", "Event has no subscription id")
        return
    sub_result = await db.execute(
        select(OrganizationSubscription).where(OrganizationSubscription.provider_subscription_id == str(sub_id))
    )
    sub = sub_result.scalar_one_or_none()
    if sub is None:
        _mark(audit, "ignored", f"Subscription {sub_id} not found")
        return
    sub.status = "active" if event_type in ("subscription.activated", "subscription.charged") else "cancelled"
    _mark(audit, "processed")


@router.post("/webhook")
async def razorpay_webhook(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    raw_body = await request.body()
    signature = request.headers.get("x-razorpay-signature", "")

    secret = getattr(settings, "RAZORPAY_WEBHOOK_SECRET", "REPLACE_ME")
    is_production = _is_production()

    if is_production and _is_placeholder(secret):
        # A missing webhook secret in production must never be treated as
        # "test mode": that would let anyone POST a fake
        # subscription.activated event and get free access. Refuse instead
        # of silently bypassing signature verification.
        logger.critical(
            "Razorpay webhook received in production with no RAZORPAY_WEBHOOK_SECRET configured; rejecting."
        )
        raise HTTPException(status_code=503, detail="Payment webhook is not configured")

    is_verified = False
    if not _is_placeholder(secret):
        expected_sig = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
        is_verified = hmac.compare_digest(expected_sig, signature)
    elif not is_production:
        # Only a non-production environment with no secret configured may
        # bypass verification, and only there.
        is_verified = True

    # Reject unverified webhooks BEFORE any DB lookup/insert so unauthenticated
    # callers cannot poison provider_event_id deduplication or flood PaymentEvent.
    if not is_verified:
        logger.warning("Rejected Razorpay webhook with invalid signature")
        raise HTTPException(status_code=400, detail="Invalid webhook signature")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Invalid Razorpay webhook payload: %s", type(exc).__name__)
        raise HTTPException(status_code=400, detail="Invalid webhook payload") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload")

<<<<<<< HEAD
    event_type = str(payload.get("event") or "unknown")[:100]
    # Razorpay identifies an event by the x-razorpay-event-id header, which its
    # automatic retries keep; event bodies have no top-level "id" (the body id
    # stays as a fallback for other senders). An unverified request gets a
    # random id, so it can never occupy, and thereby suppress, a real event's id.
    claimed_event_id = str(request.headers.get("x-razorpay-event-id") or payload.get("id") or "").strip()
    if not is_verified:
        provider_event_id = f"unverified_{uuid.uuid4()}"
    elif claimed_event_id:
        provider_event_id = claimed_event_id[:255]
    else:
        provider_event_id = f"no_event_id_{uuid.uuid4()}"
    logger.info(f"Billing webhook received: event={event_type}, verified={is_verified}")
=======
    event_type = str(payload.get("event", "unknown"))
    header_event_id = (request.headers.get("x-razorpay-event-id") or "").strip()[:255]
    raw_idem_header = request.headers.get("idempotency-key")
    validated_idem = validate_idempotency_key(raw_idem_header) if raw_idem_header else None
    body_digest = hashlib.sha256(raw_body).hexdigest()[:40]
    provider_event_id = (
        header_event_id
        or validated_idem
        or str(payload.get("id") or "")[:255]
        or f"evt_sha256_{body_digest}"
    )
    logger.info("Billing webhook received: event=%s, verified=True", event_type)
>>>>>>> origin/fix/test-db-guard-invitations-ui

    if is_verified:
        # Razorpay redelivers events on any non-2xx or timeout. provider_event_id
        # is unique, so a redelivery must be acknowledged here, not re-inserted
        # (which would fail with an IntegrityError and trigger more redeliveries).
        existing = await db.execute(
            select(PaymentEvent.id).where(PaymentEvent.provider_event_id == provider_event_id)
        )
        if existing.first() is not None:
            return {"status": "duplicate"}

<<<<<<< HEAD
    # Every request is recorded, verified or not.
=======
    # 2. Persist verified event as pending so Razorpay gets a fast 200 ACK;
    # offload subscription state transitions & cache invalidation to the
    # `webhooks` Celery queue (with retries + DLQ + periodic sweeper).
>>>>>>> origin/fix/test-db-guard-invitations-ui
    audit = PaymentEvent(
        provider="razorpay",
        provider_event_id=provider_event_id,
        event_type=event_type,
        payload=payload,
        processing_status="pending",
        error_message=None,
    )
    db.add(audit)
    try:
        await db.commit()
    except IntegrityError:
        # Concurrent redelivery across replicas lost the unique insert race.
        await db.rollback()
        return {"status": "duplicate"}
    await db.refresh(audit)

<<<<<<< HEAD
    # Tolerate explicit nulls anywhere in the nested body.
    inner = payload.get("payload")
    inner = inner if isinstance(inner, dict) else {}
    if event_type in PAID_ORDER_EVENTS:
        await _apply_paid_order_event(db, audit, inner)
    elif event_type in SUBSCRIPTION_EVENTS:
        await _apply_subscription_event(db, audit, event_type, inner)
    else:
        _mark(audit, "ignored", f"Unhandled event type {event_type}")
=======
    from app.core.celery_app import celery_app

    if celery_app.conf.task_always_eager:
        # In eager/dev mode, avoid calling asyncio.run() inside this running loop;
        # process directly inline while preserving exact webhook semantics.
        if audit.id is not None:
            from app.tasks.webhook_tasks import process_payment_event_by_id

            await process_payment_event_by_id(str(audit.id))
        return {"status": "ok"}  # honesty: allow (processed after commit above)

    try:
        from app.tasks.webhook_tasks import process_payment_webhook_event

        process_payment_webhook_event.delay(str(audit.id))
        return {"status": "queued", "event_id": str(audit.id)}
    except Exception as exc:
        logger.warning(
            "webhook_enqueue_failed_processing_inline event_id=%s err=%s",
            audit.id,
            type(exc).__name__,
        )
        from app.tasks.webhook_tasks import process_payment_event_by_id
>>>>>>> origin/fix/test-db-guard-invitations-ui

        await process_payment_event_by_id(str(audit.id))
        return {"status": "ok"}  # honesty: allow (processed after commit above)

class IntentPayload(BaseModel):
    plan_id: str
<<<<<<< HEAD
    # The customer picks UPI, card or netbanking inside Razorpay Checkout, after
    # the order exists, so the web client does not send this. It was required,
    # which made every web checkout fail validation with a 422.
    method: str | None = None
    currency: str = "INR"
    description: str | None = None
=======
    method: str = Field(..., min_length=1, max_length=64)
    currency: Literal["INR"] = "INR"
    description: str | None = Field(default=None, max_length=255)
>>>>>>> origin/fix/test-db-guard-invitations-ui


class ConfirmPayload(BaseModel):
    intent_id: str
    razorpay_payment_id: str
    razorpay_signature: str | None = None


@router.post("/intents")
async def create_intent(
    payload: IntentPayload,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=10, window=60)),
):
    """Create a payment intent for a subscription plan.

    Unlike the previous implementation, this never fabricates a fake
    "created" response: it either creates a real Razorpay order (when real
    provider credentials are configured) or, in test/dev mode, records an
    honestly-labeled test intent that /confirm can only complete against.
    Supports ``Idempotency-Key`` so retries never create duplicate charges.
    """
    if not ctx.organization_id:
        raise HTTPException(status_code=403, detail="Organization context required")
    require_billing_role(ctx)

<<<<<<< HEAD
    try:
        plan_uuid = uuid.UUID(payload.plan_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Invalid plan_id") from exc
    # Plan prices are rupees and the order amount is computed in paise. Taking the
    # currency from the client would charge that many minor units of whatever
    # currency it names, some of them worth a small fraction of a paisa.
    if payload.currency.strip().upper() != "INR":
        raise HTTPException(status_code=400, detail="Only INR payments are supported")

    plan_result = await db.execute(select(Plan).where(Plan.id == plan_uuid, Plan.is_active))
    plan = plan_result.scalar_one_or_none()
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found or inactive")

    key_id = getattr(settings, "RAZORPAY_KEY_ID", "")
    key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
    is_production = _is_production()
    keys_configured = not (_is_placeholder(key_id) or _is_placeholder(key_secret))
    if is_production and not keys_configured:
        # Production must never fall back to a test-mode intent: those are
        # confirmed without any payment signature, which would grant a paid
        # plan for free. Refuse instead.
        raise HTTPException(status_code=503, detail="Payment provider is not configured.")
    is_test_mode = not is_production

    intent_id = f"pi_{uuid.uuid4().hex[:16]}"
    # Amount always comes from the server-side Plan record, never the client,
    # so a caller cannot pay less than the real plan price.
    amount_paise = int(round(float(plan.price_inr) * 100))

    provider_order_id: str
    if is_test_mode:
        provider_order_id = f"test_order_{uuid.uuid4().hex[:16]}"
    else:
        # Real Razorpay Orders API call. Any failure here is surfaced as a
        # 503, never as a fabricated "created" response.
=======
    async def _op() -> dict:
>>>>>>> origin/fix/test-db-guard-invitations-ui
        try:
            plan_uuid = uuid.UUID(payload.plan_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid plan_id") from exc

        plan_result = await db.execute(select(Plan).where(Plan.id == plan_uuid, Plan.is_active))
        plan = plan_result.scalar_one_or_none()
        if plan is None:
            raise HTTPException(status_code=404, detail="Plan not found or inactive")

        key_id = getattr(settings, "RAZORPAY_KEY_ID", "")
        key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
        is_production = _is_production()
        keys_configured = not (_is_placeholder(key_id) or _is_placeholder(key_secret))
        if is_production and not keys_configured:
            # Production must never fall back to a test-mode intent: those are
            # confirmed without any payment signature, which would grant a paid
            # plan for free. Refuse instead.
            raise HTTPException(status_code=503, detail="Payment provider is not configured.")
        is_test_mode = not is_production

        intent_id = f"pi_{uuid.uuid4().hex[:16]}"
        # Amount always comes from the server-side Plan record, never the client,
        # so a caller cannot pay less than the real plan price.
        amount_paise = int(round(float(plan.price_inr) * 100))

        provider_order_id: str
        if is_test_mode:
            provider_order_id = f"test_order_{uuid.uuid4().hex[:16]}"
        else:
            # Real Razorpay Orders API call protected by a circuit breaker.
            # Any failure or open circuit surfaces immediately as 503, never as a
            # fabricated "created" response.
            from app.core.circuit_breaker import (
                CircuitOpenError,
                get_circuit_breaker,
                is_trip_worthy_http_status,
            )
            from app.core.http_client import get_http_client

            breaker = get_circuit_breaker("payments:razorpay")
            try:
                breaker.ensure_allowed()
            except CircuitOpenError as exc:
                raise HTTPException(
                    status_code=503,
                    detail="Payment provider temporarily unavailable; please retry shortly.",
                    headers={"Retry-After": str(max(1, int(exc.retry_after_seconds)))},
                ) from exc

            try:
                from app.core.http_client import build_timeout

                client = get_http_client()
                resp = await client.post(
                    "https://api.razorpay.com/v1/orders",
                    auth=(key_id, key_secret),
                    json={
                        "amount": amount_paise,
                        "currency": "INR",
                        "receipt": intent_id,
                        "notes": {
                            "plan_id": payload.plan_id,
                            "organization_id": ctx.organization_id,
                        },
                    },
                    timeout=build_timeout(10.0, connect_seconds=5.0, pool_seconds=5.0),
                )
                if is_trip_worthy_http_status(resp.status_code):
                    breaker.record_failure(f"HTTP {resp.status_code} from Razorpay")
                elif resp.status_code >= 400:
                    breaker.release_probe()
                resp.raise_for_status()
                breaker.record_success()
                provider_order_id = resp.json()["id"]
            except HTTPException:
                raise
            except Exception as exc:
                import httpx as _httpx

                if not isinstance(exc, _httpx.HTTPStatusError):
                    breaker.record_failure(exc)
                logger.error(f"Razorpay order creation failed: {exc}")
                raise HTTPException(
                    status_code=503, detail="Payment provider unavailable; could not create order."
                ) from exc

        audit = PaymentEvent(
            provider="razorpay",
            provider_event_id=intent_id,
            event_type="intent.created",
            payload={
                "plan_id": payload.plan_id,
                "organization_id": ctx.organization_id,
                "provider_order_id": provider_order_id,
                "currency": payload.currency,
                "amount_inr": float(plan.price_inr),
                "method": payload.method,
            },
            processing_status="test_mode" if is_test_mode else "pending",
        )
        db.add(audit)
        await db.commit()

        return {
            "intent_id": intent_id,
            "provider_order_id": provider_order_id,
<<<<<<< HEAD
            "currency": "INR",
            "amount_inr": float(plan.price_inr),
            "method": payload.method,
        },
        processing_status="test_mode" if is_test_mode else "pending",
    )
    db.add(audit)
    await db.commit()
=======
            "status": "created",
            "is_test_mode": is_test_mode,
        }
>>>>>>> origin/fix/test-db-guard-invitations-ui

    return await run_idempotent(
        db,
        scope="POST:/api/v1/payments/intents",
        actor_key=f"org:{ctx.organization_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )


@router.post("/confirm")
async def confirm_intent(
    payload: ConfirmPayload,
    ctx: RequestContext = Depends(get_current_context),
    db: AsyncSession = Depends(get_db),
    idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    _rate_limit: None = Depends(get_rate_limiter(requests=15, window=60)),
):
    """Confirm a previously-created intent.

    Never reports success for an intent that was never created, and never
    skips signature verification outside the same explicit test-mode used
    by the webhook handler above. Supports ``Idempotency-Key`` so retries
    replay the original confirmation cleanly instead of returning 409.
    """
<<<<<<< HEAD
    # Locked so this and the order.paid / payment.captured webhook cannot both
    # activate the same intent.
    event_result = await db.execute(
        select(PaymentEvent)
        .where(
            PaymentEvent.provider_event_id == payload.intent_id,
            PaymentEvent.event_type == "intent.created",
        )
        .with_for_update()
    )
    intent = event_result.scalar_one_or_none()
    if intent is None:
        raise HTTPException(status_code=404, detail="Unknown or expired intent_id")
    # An intent is bound to the organization that created it. Without this check
    # any signed-in user who learns an intent_id could confirm it for their own org.
    intent_org = str((intent.payload or {}).get("organization_id") or "")
    if not ctx.organization_id or intent_org != str(ctx.organization_id):
        raise HTTPException(status_code=404, detail="Unknown or expired intent_id")
    if intent.processing_status == "test_mode" and _is_production():
        raise HTTPException(status_code=409, detail="Test-mode intents cannot be confirmed in production")
    if intent.processing_status == "processed":
        # The webhook can land before the browser's confirm call. For the same
        # payment, report the success that already happened: a 409 here is shown
        # to a paying customer as "Payment verification failed".
        recorded = intent.payload.get("razorpay_payment_id") if isinstance(intent.payload, dict) else None
        if recorded and recorded == payload.razorpay_payment_id:
            return {
                "intent_id": payload.intent_id,
                "status": "success",
                "completed_at": intent.processed_at.isoformat() if intent.processed_at else None,
            }
        raise HTTPException(status_code=409, detail="Intent already processed")
    if intent.processing_status not in ("pending", "test_mode"):
        raise HTTPException(status_code=409, detail=f"Intent already {intent.processing_status}")

    key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
    provider_order_id = intent.payload.get("provider_order_id", "")

    if intent.processing_status == "pending":
        # Real Razorpay checkout signature: HMAC-SHA256(order_id|payment_id, key_secret)
        if not payload.razorpay_signature or _is_placeholder(key_secret):
            intent.processing_status = "failed"
            intent.error_message = "Missing signature or provider not configured"
            await db.commit()
            raise HTTPException(status_code=400, detail="Payment signature verification failed")

        expected_sig = hmac.new(
            key_secret.encode(),
            f"{provider_order_id}|{payload.razorpay_payment_id}".encode(),
            hashlib.sha256,
        ).hexdigest()
        if not hmac.compare_digest(expected_sig, payload.razorpay_signature):
            intent.processing_status = "failed"
            intent.error_message = "Signature mismatch"
            await db.commit()
            raise HTTPException(status_code=400, detail="Payment signature verification failed")

    await _activate_intent(db, intent, payload.razorpay_payment_id)
    await db.commit()

    return {
        "intent_id": payload.intent_id,
        "status": "success",
        "completed_at": intent.processed_at.isoformat(),
    }
=======
    require_billing_role(ctx)

    async def _op() -> dict:
        event_result = await db.execute(
            select(PaymentEvent)
            .where(
                PaymentEvent.provider_event_id == payload.intent_id,
                PaymentEvent.event_type == "intent.created",
            )
            .with_for_update()
        )
        intent = event_result.scalar_one_or_none()
        if intent is None:
            raise HTTPException(status_code=404, detail="Unknown or expired intent_id")
        # An intent is bound to the organization that created it. Without this check
        # any signed-in user who learns an intent_id could confirm it for their own org.
        intent_org = str((intent.payload or {}).get("organization_id") or "")
        if not ctx.organization_id or intent_org != str(ctx.organization_id):
            raise HTTPException(status_code=404, detail="Unknown or expired intent_id")
        if intent.processing_status == "test_mode" and _is_production():
            raise HTTPException(
                status_code=409, detail="Test-mode intents cannot be confirmed in production"
            )
        if intent.processing_status not in ("pending", "test_mode"):
            raise HTTPException(status_code=409, detail=f"Intent already {intent.processing_status}")

        key_secret = getattr(settings, "RAZORPAY_KEY_SECRET", "")
        provider_order_id = intent.payload.get("provider_order_id", "")

        if intent.processing_status == "pending":
            # Real Razorpay checkout signature: HMAC-SHA256(order_id|payment_id, key_secret)
            if not payload.razorpay_signature or _is_placeholder(key_secret):
                intent.processing_status = "failed"
                intent.error_message = "Missing signature or provider not configured"
                await db.commit()
                raise HTTPException(status_code=400, detail="Payment signature verification failed")

            expected_sig = hmac.new(
                key_secret.encode(),
                f"{provider_order_id}|{payload.razorpay_payment_id}".encode(),
                hashlib.sha256,
            ).hexdigest()
            if not hmac.compare_digest(expected_sig, payload.razorpay_signature):
                intent.processing_status = "failed"
                intent.error_message = "Signature mismatch"
                await db.commit()
                raise HTTPException(status_code=400, detail="Payment signature verification failed")

        intent.processing_status = "processed"
        intent.processed_at = datetime.now(UTC)
        intent.payload = {**intent.payload, "razorpay_payment_id": payload.razorpay_payment_id}

        plan_id = intent.payload.get("plan_id")
        if plan_id and ctx.organization_id:
            org_id = uuid.UUID(ctx.organization_id)
            sub_result = await db.execute(
                select(OrganizationSubscription).where(
                    OrganizationSubscription.organization_id == org_id
                )
            )
            sub = sub_result.scalar_one_or_none()
            if sub is None:
                sub = OrganizationSubscription(
                    organization_id=org_id,
                    plan_id=uuid.UUID(plan_id),
                    status="active",
                    provider="razorpay",
                    provider_subscription_id=provider_order_id or None,
                )
                db.add(sub)
            else:
                sub.plan_id = uuid.UUID(plan_id)
                sub.status = "active"

        await db.commit()
        if plan_id and ctx.organization_id:
            await invalidate_subscription(ctx.organization_id)

        return {
            "intent_id": payload.intent_id,
            "status": "success",
            "completed_at": intent.processed_at.isoformat(),
        }

    return await run_idempotent(
        db,
        scope="POST:/api/v1/payments/confirm",
        actor_key=f"org:{ctx.organization_id}",
        raw_key=idempotency_key,
        payload=payload.model_dump(mode="json"),
        operation=_op,
    )
>>>>>>> origin/fix/test-db-guard-invitations-ui
