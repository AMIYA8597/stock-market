"""Background Celery tasks for incoming billing webhook processing & replay.

The HTTP endpoint verifies the Razorpay HMAC signature, inserts a deduplicated
``PaymentEvent(processing_status="pending")``, and returns ``200`` immediately.
This worker processes state transitions with retries and DLQ capture on
terminal failure, plus a periodic sweeper for stale pending events.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from celery import shared_task
from sqlalchemy import select

from app.core.cache import invalidate_subscription
from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.models.billing import OrganizationSubscription, PaymentEvent
from app.tasks.base import RetryingDLQTask

logger = get_logger(__name__)

_SUPPORTED_SUBSCRIPTION_EVENTS: dict[str, str] = {
    "subscription.activated": "active",
    "subscription.charged": "active",
    "subscription.cancelled": "cancelled",
    "subscription.halted": "cancelled",
}


async def process_payment_event_by_id(event_id: str) -> dict[str, Any]:
    """Process a single persisted ``PaymentEvent`` row idempotently."""
    event_uuid = uuid.UUID(str(event_id))
    invalidated_org_id: str | None = None
    result_status = "ignored"

    async with async_session_factory() as db:
        res = await db.execute(
            select(PaymentEvent)
            .where(PaymentEvent.id == event_uuid)
            .with_for_update(skip_locked=True)
        )
        audit = res.scalar_one_or_none()
        if audit is None:
            return {"status": "missing_or_locked", "event_id": str(event_id)}
        if audit.processing_status == "processed":
            return {"status": "already_processed", "event_id": str(event_id)}

        payload = audit.payload if isinstance(audit.payload, dict) else {}
        event_type = str(audit.event_type or payload.get("event") or "unknown")
        inner = payload.get("payload") or {}
        sub_entity = ((inner.get("subscription") or {}).get("entity")) or {}
        sub_id = sub_entity.get("id") if isinstance(sub_entity, dict) else None

        target_status = _SUPPORTED_SUBSCRIPTION_EVENTS.get(event_type)
        if sub_id and target_status is not None:
            sub_res = await db.execute(
                select(OrganizationSubscription)
                .where(OrganizationSubscription.provider_subscription_id == sub_id)
                .with_for_update()
            )
            sub = sub_res.scalar_one_or_none()
            if sub is not None:
                sub.status = target_status
                if event_type in ("subscription.activated", "subscription.charged"):
                    current_end_ts = sub_entity.get("current_end") if isinstance(sub_entity, dict) else None
                    if current_end_ts:
                        sub.current_period_end = datetime.fromtimestamp(float(current_end_ts), tz=UTC)
                    else:
                        now_utc = datetime.now(UTC)
                        base = getattr(sub, "current_period_end", None)
                        base = base if isinstance(base, datetime) and base > now_utc else now_utc
                        sub.current_period_end = base + timedelta(days=30)
                invalidated_org_id = str(sub.organization_id)
                audit.processing_status = "processed"
                audit.error_message = None
                audit.processed_at = datetime.now(UTC)
                result_status = "processed"
            else:
                audit.processing_status = "ignored"
                audit.error_message = f"Subscription {sub_id} not found"
                audit.processed_at = datetime.now(UTC)
                result_status = "ignored"
        else:
            audit.processing_status = "ignored"
            audit.error_message = f"Unhandled webhook event_type={event_type}"
            audit.processed_at = datetime.now(UTC)
            result_status = "ignored"

        await db.commit()

    if invalidated_org_id:
        await invalidate_subscription(invalidated_org_id)

    return {"status": result_status, "event_id": str(event_id)}


async def _mark_payment_event_status(event_id: str, status: str, error_message: str) -> None:
    try:
        event_uuid = uuid.UUID(str(event_id))
    except (ValueError, TypeError):
        return
    async with async_session_factory() as db:
        res = await db.execute(select(PaymentEvent).where(PaymentEvent.id == event_uuid))
        audit = res.scalar_one_or_none()
        if audit is not None:
            audit.processing_status = status
            audit.error_message = error_message[:1024]
            await db.commit()


@shared_task(
    name="app.tasks.webhook_tasks.process_payment_webhook_event",
    base=RetryingDLQTask,
    bind=True,
    max_retries=5,
    soft_time_limit=30,
    time_limit=45,
)
def process_payment_webhook_event(self: RetryingDLQTask, event_id: str) -> dict[str, Any]:
    """Process a verified billing webhook event with retries and DLQ capture."""
    attempt = int(getattr(self.request, "retries", 0) or 0) + 1
    try:
        return asyncio.run(process_payment_event_by_id(event_id))
    except Exception as exc:
        from app.tasks.base import TRANSIENT_EXCEPTIONS

        is_transient = isinstance(exc, TRANSIENT_EXCEPTIONS)
        is_final = (not is_transient) or attempt > int(self.max_retries or 0)
        next_status = ("failed" if not is_transient else "dead_letter") if is_final else "pending"
        asyncio.run(
            _mark_payment_event_status(
                event_id,
                next_status,
                f"{type(exc).__name__}: {exc}",
            )
        )
        raise


async def _sweep_pending_payment_events(max_age_minutes: int = 2, batch_size: int = 100) -> int:
    cutoff = datetime.now(UTC) - timedelta(minutes=max_age_minutes)
    requeued = 0
    async with async_session_factory() as db:
        res = await db.execute(
            select(PaymentEvent.id)
            .where(
                PaymentEvent.processing_status == "pending",
                PaymentEvent.received_at <= cutoff,
            )
            .order_by(PaymentEvent.received_at.asc())
            .limit(batch_size)
        )
        event_ids = [str(row[0]) for row in res.all()]
    for eid in event_ids:
        process_payment_webhook_event.delay(eid)
        requeued += 1
    return requeued


@shared_task(
    name="sweep_pending_payment_events",
    base=RetryingDLQTask,
    max_retries=2,
    soft_time_limit=45,
    time_limit=60,
    ignore_result=True,
)
def sweep_pending_payment_events() -> int:
    """Periodic sweeper that replays stale pending ``PaymentEvent`` rows."""
    return asyncio.run(_sweep_pending_payment_events())
