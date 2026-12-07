from __future__ import annotations

import json
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.models.operational import AuditLog as EmailJob

# Optional email background task – use a local logger if Celery/RQ is not installed
try:
    from tasks.email_tasks import send_email_task  # type: ignore
except ModuleNotFoundError:

    class OfflineLogTask:
        def delay(self, job_id, to_email, template, payload):
            import logging

            logging.getLogger(__name__).info(
                f"Offline mode: simulated sending email to {to_email} with template {template}"
            )

    send_email_task = OfflineLogTask()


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
    import httpx

    # Only EMAIL_FROM: the legacy SENDGRID_FROM_EMAIL may hold an address verified
    # with SendGrid (or none at all) that Resend would reject.
    sender = settings.EMAIL_FROM or RESEND_TEST_SENDER
    async with httpx.AsyncClient(timeout=10.0) as http_client:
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
    import httpx

    sender = _configured_sender()
    if not sender:
        raise EmailDeliveryError(
            "SendGrid sender not configured (set EMAIL_FROM to a verified sender)"
        )
    async with httpx.AsyncClient(timeout=10.0) as http_client:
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


async def send_otp_email(to_email: str, code: str, purpose: str) -> None:
    """Send an OTP code by email synchronously.

    Providers are tried in order - SMTP (e.g. Gmail), then Resend, then
    SendGrid - skipping any without credentials and moving on when one fails. This intentionally bypasses
    the enqueue_email/Celery path above: that path silently no-ops whenever
    `tasks.email_tasks` isn't importable, which is acceptable for best-effort
    notifications but not for a code the user is actively waiting on.
    """
    import logging

    from app.core.test_state import is_test_mode

    if is_test_mode():
        return  # tests inject/know the code directly; never send real email in CI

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

    subject = OTP_SUBJECTS.get(purpose, "Your NeuroQuant verification code")
    body = _render_otp_body(purpose, code, settings.OTP_EXPIRE_MINUTES)
    log = logging.getLogger(__name__)
    last_exc: Exception | None = None
    for name, send in providers:
        try:
            await send(to_email, subject, body)
            return
        except Exception as exc:
            # Never include `code` in this log line.
            log.error(f"{name} OTP delivery failed for purpose={purpose}: {exc}")
            last_exc = exc
    raise EmailDeliveryError("Failed to send verification email") from last_exc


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
        send_email_task.delay(str(job.id), to_email, template, payload)
    except Exception as e:
        logging.getLogger(__name__).warning(
            f"Failed to enqueue email task (Broker might be down): {e}"
        )

    return str(job.id)


def render_template(template: str, payload: dict[str, object]) -> str:
    body = TEMPLATES.get(template, "")
    return body.format(**payload)


def mark_email_job_state(job: EmailJob, status: str, error: str | None = None) -> None:
    job.status = status
    job.last_error = error
    job.attempts += 1
    job.updated_at = datetime.now(UTC)
