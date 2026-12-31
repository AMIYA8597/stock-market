"""Background Celery tasks for transactional emails and OTP delivery.

All deliveries execute off the HTTP request path with jittered exponential
backoff retries and terminal DLQ capture (redacting sensitive OTP codes and
payloads before writing to the DLQ or updating ``EmailJob``).
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from celery import shared_task
from sqlalchemy import select

from app.core.logging import get_logger
from app.database.connection import async_session_factory
from app.models.email_job import EmailJob
from app.services.email_service import (
    OTP_SUBJECTS,
    TEMPLATES,
    _render_otp_body,
    mark_email_job_state,
    send_transactional_email,
)
from app.tasks.base import RetryingDLQTask, run_async_in_worker

logger = get_logger(__name__)

_SUBJECT_BY_TEMPLATE: dict[str, str] = {
    "welcome": "Welcome to NeuroQuant",
    "password_reset": "Reset your NeuroQuant password",
}


async def _update_job_record(
    job_id: str | None,
    *,
    status: str,
    last_error: str | None = None,
    attempts: int | None = None,
    redact_payload: bool = False,
) -> None:
    if not job_id:
        return
    try:
        job_uuid = uuid.UUID(str(job_id))
    except (ValueError, TypeError):
        return
    async with async_session_factory() as db:
        res = await db.execute(select(EmailJob).where(EmailJob.id == job_uuid))
        job = res.scalar_one_or_none()
        if job is None:
            return
        mark_email_job_state(job, status=status, last_error=last_error, attempts=attempts)
        if redact_payload:
            job.payload_json = "{}"
        await db.commit()


async def _deliver_email_job(
    job_id: str | None,
    to_email: str,
    template: str,
    payload: dict[str, Any],
    *,
    attempt: int,
) -> dict[str, str]:
    tmpl = TEMPLATES.get(template)
    if tmpl is None:
        await _update_job_record(
            job_id,
            status="dead_letter",
            last_error=f"Unsupported email template: {template}",
            attempts=attempt,
            redact_payload=True,
        )
        raise ValueError(f"Unsupported email template: {template}")

    await _update_job_record(job_id, status="sending", attempts=attempt)
    subject = _SUBJECT_BY_TEMPLATE.get(template, "NeuroQuant notification")
    body = tmpl.format(**payload)
    await send_transactional_email(to_email, subject, body, purpose=template)
    await _update_job_record(
        job_id,
        status="sent",
        last_error=None,
        attempts=attempt,
        redact_payload=True,
    )
    return {"status": "sent", "job_id": str(job_id or "")}


@shared_task(
    name="app.tasks.email_tasks.send_email_task",
    base=RetryingDLQTask,
    bind=True,
    max_retries=5,
    soft_time_limit=30,
    time_limit=45,
)
def send_email_task(
    self: RetryingDLQTask,
    job_id: str | None,
    to_email: str,
    template: str,
    payload: dict[str, Any],
) -> dict[str, str]:
    """Deliver a queued templated email and track lifecycle on ``EmailJob``."""
    attempt = int(getattr(self.request, "retries", 0) or 0) + 1
    try:
        return dict(
            run_async_in_worker(
                _deliver_email_job(job_id, to_email, template, payload, attempt=attempt)
            )
        )
    except Exception as exc:
        from app.tasks.base import TRANSIENT_EXCEPTIONS

        is_transient = isinstance(exc, TRANSIENT_EXCEPTIONS)
        is_final = (not is_transient) or attempt > int(self.max_retries or 0)
        next_status = ("failed" if not is_transient else "dead_letter") if is_final else "retrying"
        run_async_in_worker(
            _update_job_record(
                job_id,
                status=next_status,
                last_error=f"{type(exc).__name__}: {exc}"[:1000],
                attempts=attempt,
                redact_payload=is_final,
            )
        )
        raise


@shared_task(
    name="app.tasks.email_tasks.send_otp_email_task",
    base=RetryingDLQTask,
    bind=True,
    max_retries=5,
    soft_time_limit=30,
    time_limit=45,
)
def send_otp_email_task(
    self: RetryingDLQTask,
    to_email: str,
    code: str | None = None,
    purpose: str = "signup",
    expires_minutes: int = 10,
    payload: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Deliver an OTP email asynchronously with retry and redacted DLQ fallback.

    Prefers ``payload={"otp_code": ..., "expires_minutes": ...}`` so the DLQ
    redacts sensitive keys instead of persisting plaintext OTP codes.
    """
    otp_code = (
        str(payload.get("otp_code", "")) if isinstance(payload, dict) and payload.get("otp_code") is not None else str(code or "")
    )
    ttl_minutes = (
        int(payload.get("expires_minutes", expires_minutes))
        if isinstance(payload, dict)
        else int(expires_minutes)
    )
    if not otp_code or otp_code == "[REDACTED]":
        raise ValueError("Missing or redacted OTP code; refusing to send empty/replayed OTP email.")
    subject = OTP_SUBJECTS.get(purpose, "Your NeuroQuant verification code")
    body = _render_otp_body(purpose, otp_code, ttl_minutes)
    run_async_in_worker(send_transactional_email(to_email, subject, body, purpose=purpose))
    return {"status": "sent", "purpose": purpose}


async def _sweep_stuck_email_jobs(max_age_minutes: int = 2, batch_size: int = 100) -> int:
    cutoff = datetime.now(UTC) - timedelta(minutes=max_age_minutes)
    requeued = 0
    async with async_session_factory() as db:
        res = await db.execute(
            select(EmailJob)
            .where(
                EmailJob.status.in_(("queued", "pending", "retrying", "sending")),
                EmailJob.updated_at <= cutoff,
                EmailJob.attempts < 5,
            )
            .order_by(EmailJob.updated_at.asc())
            .limit(batch_size)
            .with_for_update(skip_locked=True)
        )
        jobs = list(res.scalars().all())
        for job in jobs:
            try:
                payload = json.loads(job.payload_json) if job.payload_json else {}
            except (TypeError, ValueError):
                payload = {}
            send_email_task.delay(str(job.id), job.to_email, job.template, payload)
            job.updated_at = datetime.now(UTC)
            requeued += 1
        if requeued:
            await db.commit()
    return requeued


@shared_task(
    name="sweep_stuck_email_jobs",
    base=RetryingDLQTask,
    max_retries=2,
    soft_time_limit=45,
    time_limit=60,
    ignore_result=True,
)
def sweep_stuck_email_jobs() -> int:
    """Periodic sweeper that replays ``EmailJob`` rows stuck in queued/pending/retrying/sending."""
    return int(run_async_in_worker(_sweep_stuck_email_jobs()))
