from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.circuit_breaker import CircuitOpenError, get_circuit_breaker
from app.core.config import get_settings
from app.core.http_client import get_http_client
from app.models.email_job import EmailJob

# Defer Celery import inside enqueue helpers to avoid circular imports during
# worker bootstrap (email_tasks imports send_transactional_email from here).
send_email_task = None


TEMPLATES: dict[str, str] = {
    "welcome": "Hello {full_name}, welcome to NeuroQuant.",
    "password_reset": "Use token {reset_token} within {expires_minutes} minutes to reset your password.",
}
settings = get_settings()


class EmailDeliveryError(Exception):
    """Raised when an OTP email genuinely could not be sent.

    Callers (register/forgot-password) must surface this rather than
    pretending the code was delivered - silently swallowing it would leave
    the user staring at an OTP entry page for a code that never arrives.
    """


OTP_SUBJECTS: dict[str, str] = {
    "signup": "Your NeuroQuant verification code",
    "password_reset": "Your NeuroQuant password reset code",
}


def _render_otp_body(purpose: str, code: str, expires_minutes: int) -> str:
    if purpose == "signup":
        intent = "verify your email and activate your account"
    else:
        intent = "reset your password"
    return (
        f"Use the code below to {intent}. It expires in {expires_minutes} minutes "
        f"and can only be used once.\n\n"
        f"    {code}\n\n"
        f"If you didn't request this, you can safely ignore this email - "
        f"no changes will be made to your account."
    )


RESEND_API_URL = "https://api.resend.com/emails"
SENDGRID_API_URL = "https://api.sendgrid.com/v3/mail/send"
# Resend's shared test sender. It is a real, Resend-owned address that works
# without domain verification, but Resend only delivers it to the account
# owner's own inbox - set EMAIL_FROM to a verified domain sender for real users.
RESEND_TEST_SENDER = "onboarding@resend.dev"


def _configured_sender() -> str:
    return settings.EMAIL_FROM or settings.SENDGRID_FROM_EMAIL


def _smtp_send_blocking(to_email: str, subject: str, body: str) -> None:
    import smtplib
    import ssl
    from email.message import EmailMessage

    # Gmail only accepts mail "from" the authenticated account, so the SMTP
    # login is always the sender.
    msg = EmailMessage()
    msg["From"] = f"NeuroQuant <{settings.SMTP_USERNAME}>"
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.set_content(body)
    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=15) as server:
        server.starttls(context=ssl.create_default_context())
        server.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
        server.send_message(msg)


async def _send_via_smtp(to_email: str, subject: str, body: str) -> None:
    import asyncio

    await asyncio.to_thread(_smtp_send_blocking, to_email, subject, body)


async def _send_via_resend(to_email: str, subject: str, body: str) -> None:
    sender = settings.EMAIL_FROM or RESEND_TEST_SENDER
    http_client = get_http_client(timeout_seconds=10.0)
    resp = await http_client.post(
        RESEND_API_URL,
        headers={
            "Authorization": f"Bearer {settings.RESEND_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "from": f"NeuroQuant <{sender}>",
            "to": [to_email],
            "subject": subject,
            "text": body,
        },
    )
    resp.raise_for_status()


async def _send_via_sendgrid(to_email: str, subject: str, body: str) -> None:
    sender = _configured_sender()
    if not sender:
        raise EmailDeliveryError(
            "SendGrid sender not configured (set EMAIL_FROM to a verified sender)"
        )
    http_client = get_http_client(timeout_seconds=10.0)
    resp = await http_client.post(
        SENDGRID_API_URL,
        headers={
            "Authorization": f"Bearer {settings.SENDGRID_API_KEY}",
            "Content-Type": "application/json",
        },
        json={
            "personalizations": [{"to": [{"email": to_email}]}],
            "from": {"email": sender, "name": "NeuroQuant"},
            "subject": subject,
            "content": [{"type": "text/plain", "value": body}],
        },
    )
    resp.raise_for_status()


async def send_transactional_email(
    to_email: str,
    subject: str,
    body: str,
    *,
    purpose: str = "transactional",
) -> None:
    """Send an email across configured providers with circuit-breaker failover."""
    import logging

    from app.core.test_state import is_test_mode

    if is_test_mode():
        return

    providers = []
    if settings.SMTP_USERNAME and settings.SMTP_PASSWORD:
        providers.append(("smtp", _send_via_smtp))
    if settings.RESEND_API_KEY:
        providers.append(("resend", _send_via_resend))
    if settings.SENDGRID_API_KEY:
        providers.append(("sendgrid", _send_via_sendgrid))
    if not providers:
        raise EmailDeliveryError(
            "Email delivery is not configured (SMTP / RESEND_API_KEY / SENDGRID_API_KEY missing)"
        )

    log = logging.getLogger(__name__)
    last_exc: Exception | None = None
    for name, send in providers:
        breaker = get_circuit_breaker(
            f"email:{name}", failure_threshold=3, recovery_timeout_seconds=60.0
        )
        try:
            breaker.ensure_allowed()
            await send(to_email, subject, body)
            breaker.record_success()
            return
        except CircuitOpenError as exc:
            log.warning(f"{name} email delivery skipped (circuit open): {exc}")
            last_exc = exc
        except Exception as exc:
            breaker.record_failure()
            # Never include body/code in this log line.
            log.error(f"{name} email delivery failed for purpose={purpose}: {exc}")
            last_exc = exc
    raise EmailDeliveryError("Failed to send verification email") from last_exc


async def send_otp_email(to_email: str, code: str, purpose: str) -> None:
    """Send an OTP code immediately using configured providers."""
    subject = OTP_SUBJECTS.get(purpose, "Your NeuroQuant verification code")
    body = _render_otp_body(purpose, code, settings.OTP_EXPIRE_MINUTES)
    await send_transactional_email(to_email, subject, body, purpose=purpose)


async def enqueue_otp_email(to_email: str, code: str, purpose: str) -> bool:
    """Offload OTP email delivery to the ``email`` Celery queue with retries/DLQ.

    Falls back to direct ``send_otp_email()`` only when broker dispatch fails
    so users waiting on a reset/resend code are not silently dropped.
    """
    import logging

    from app.core.test_state import is_test_mode

    if is_test_mode():
        return True

    from app.core.celery_app import celery_app

    if celery_app.conf.task_always_eager:
        await send_otp_email(to_email, code, purpose)
        return True

    try:
        from app.tasks.email_tasks import send_otp_email_task

        send_otp_email_task.delay(
            to_email=to_email,
            purpose=purpose,
            payload={
                "otp_code": code,
                "expires_minutes": settings.OTP_EXPIRE_MINUTES,
            },
        )
        return True
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "otp_email_enqueue_failed_falling_back purpose=%s err=%s", purpose, type(exc).__name__
        )
        await send_otp_email(to_email, code, purpose)
        return False


async def enqueue_email(
    db: AsyncSession, to_email: str, template: str, payload: dict[str, object]
) -> str:
    if template not in TEMPLATES:
        raise ValueError(f"Unsupported email template: {template}")

    job = EmailJob(
        to_email=to_email,
        template=template,
        payload_json=json.dumps(payload),
        status="queued",
    )
    db.add(job)
    await db.flush()

    if not settings.ALERT_EMAIL_ENABLED:
        return str(job.id)

    import logging

    try:
        task_ref = send_email_task
        if task_ref is None:
            from app.tasks.email_tasks import (
                send_email_task as task_ref,  # type: ignore[assignment]
            )
        task_ref.delay(str(job.id), to_email, template, payload)
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"Failed to enqueue email task (Broker might be down): {e}"
        )

    return str(job.id)


def render_template(template: str, payload: dict[str, object]) -> str:
    body = TEMPLATES.get(template, "")
    return body.format(**payload)


def mark_email_job_state(
    job: EmailJob,
    status: str,
    error: str | None = None,
    *,
    last_error: str | None = None,
    attempts: int | None = None,
) -> None:
    job.status = status
    job.last_error = last_error if last_error is not None else error
    job.attempts = attempts if attempts is not None else (job.attempts or 0) + 1
    job.updated_at = datetime.now(UTC)
