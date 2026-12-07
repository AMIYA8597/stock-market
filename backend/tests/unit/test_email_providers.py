"""OTP email provider selection: SMTP, then Resend, then SendGrid."""

from __future__ import annotations

import pytest

from app.services import email_service
from app.services.email_service import EmailDeliveryError, send_otp_email


@pytest.fixture
def calls(monkeypatch):
    """Leave test mode for the send path and record which providers were hit."""
    monkeypatch.setattr("app.core.test_state.is_test_mode", lambda: False)
    recorded: list[str] = []

    async def ok(name):
        recorded.append(name)

    async def resend(to, subject, body):
        await ok("resend")

    async def sendgrid(to, subject, body):
        await ok("sendgrid")

    async def smtp(to, subject, body):
        await ok("smtp")

    monkeypatch.setattr(email_service, "_send_via_smtp", smtp)
    monkeypatch.setattr(email_service, "_send_via_resend", resend)
    monkeypatch.setattr(email_service, "_send_via_sendgrid", sendgrid)
    return recorded


def _keys(monkeypatch, resend: str, sendgrid: str, smtp: bool = False):
    monkeypatch.setattr(email_service.settings, "SMTP_USERNAME", "nq@gmail.com" if smtp else "")
    monkeypatch.setattr(email_service.settings, "SMTP_PASSWORD", "app-pass" if smtp else "")
    monkeypatch.setattr(email_service.settings, "RESEND_API_KEY", resend)
    monkeypatch.setattr(email_service.settings, "SENDGRID_API_KEY", sendgrid)


async def test_resend_is_used_first(monkeypatch, calls):
    _keys(monkeypatch, "re_x", "SG.x")
    await send_otp_email("a@example.com", "123456", "signup")
    assert calls == ["resend"]


async def test_falls_back_to_sendgrid_when_resend_fails(monkeypatch, calls):
    _keys(monkeypatch, "re_x", "SG.x")

    async def broken(to, subject, body):
        calls.append("resend")
        raise RuntimeError("401")

    monkeypatch.setattr(email_service, "_send_via_resend", broken)
    await send_otp_email("a@example.com", "123456", "signup")
    assert calls == ["resend", "sendgrid"]


async def test_sendgrid_only(monkeypatch, calls):
    _keys(monkeypatch, "", "SG.x")
    await send_otp_email("a@example.com", "123456", "password_reset")
    assert calls == ["sendgrid"]


async def test_all_providers_failing_raises(monkeypatch, calls):
    _keys(monkeypatch, "re_x", "")

    async def broken(to, subject, body):
        raise RuntimeError("down")

    monkeypatch.setattr(email_service, "_send_via_resend", broken)
    with pytest.raises(EmailDeliveryError):
        await send_otp_email("a@example.com", "123456", "signup")


async def test_no_provider_configured_raises(monkeypatch, calls):
    _keys(monkeypatch, "", "")
    with pytest.raises(EmailDeliveryError):
        await send_otp_email("a@example.com", "123456", "signup")
    assert calls == []


async def test_sendgrid_without_sender_refuses_instead_of_inventing_one(monkeypatch):
    monkeypatch.setattr(email_service.settings, "EMAIL_FROM", "")
    monkeypatch.setattr(email_service.settings, "SENDGRID_FROM_EMAIL", "")
    with pytest.raises(EmailDeliveryError):
        await email_service._send_via_sendgrid("a@example.com", "s", "b")


async def test_resend_ignores_legacy_sendgrid_sender(monkeypatch):
    sent: dict = {}

    class FakeResp:
        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, headers, json):
            sent.update(json)
            return FakeResp()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    monkeypatch.setattr(email_service.settings, "EMAIL_FROM", "")
    monkeypatch.setattr(email_service.settings, "SENDGRID_FROM_EMAIL", "old@sendgrid-only.example")
    await email_service._send_via_resend("a@example.com", "s", "b")
    assert sent["from"] == f"NeuroQuant <{email_service.RESEND_TEST_SENDER}>"


async def test_smtp_is_tried_first(monkeypatch, calls):
    _keys(monkeypatch, "re_x", "SG.x", smtp=True)
    await send_otp_email("a@example.com", "123456", "signup")
    assert calls == ["smtp"]


async def test_smtp_failure_falls_back_to_resend(monkeypatch, calls):
    _keys(monkeypatch, "re_x", "", smtp=True)

    async def broken(to, subject, body):
        calls.append("smtp")
        raise OSError("auth failed")

    monkeypatch.setattr(email_service, "_send_via_smtp", broken)
    await send_otp_email("a@example.com", "123456", "signup")
    assert calls == ["smtp", "resend"]


def test_smtp_message_uses_login_as_sender_and_starttls(monkeypatch):
    seen: dict = {}

    class FakeSMTP:
        def __init__(self, host, port, timeout):
            seen["host"], seen["port"] = host, port

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def starttls(self, context):
            seen["tls"] = True

        def login(self, user, password):
            seen["login"] = (user, password)

        def send_message(self, msg):
            seen["from"], seen["to"], seen["subject"] = msg["From"], msg["To"], msg["Subject"]

    monkeypatch.setattr("smtplib.SMTP", FakeSMTP)
    monkeypatch.setattr(email_service.settings, "SMTP_HOST", "smtp.gmail.com")
    monkeypatch.setattr(email_service.settings, "SMTP_PORT", 587)
    monkeypatch.setattr(email_service.settings, "SMTP_USERNAME", "nq@gmail.com")
    monkeypatch.setattr(email_service.settings, "SMTP_PASSWORD", "app-pass")
    email_service._smtp_send_blocking("user@example.com", "Code", "123456")
    assert seen == {
        "host": "smtp.gmail.com",
        "port": 587,
        "tls": True,
        "login": ("nq@gmail.com", "app-pass"),
        "from": "NeuroQuant <nq@gmail.com>",
        "to": "user@example.com",
        "subject": "Code",
    }
