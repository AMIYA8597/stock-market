"""Unit tests for centralized structured JSON logging, correlation IDs, and PII scrubbing."""

from __future__ import annotations

import json
import logging

from app.core.logging import scrub_pii_and_secrets
from app.core.structured_logging import (
    ContextFilter,
    ProdJsonFormatter,
    RedactingFilter,
    correlation_id_var,
    redact_sensitive_data,
    redact_sensitive_text,
    request_id_var,
    user_email_var,
    user_id_var,
)


def test_redact_sensitive_text_scrubs_secrets_and_pii() -> None:
    raw = (
        "user=alice@example.com phone=+919876543210 pan=ABCDE1234F "
        "Authorization: Bearer eyJhbGci.token.sig password=secretpass "
        "postgresql+asyncpg://nq:hunter2@db.example.com:5432/app"
    )
    out = redact_sensitive_text(raw)
    for forbidden in (
        "alice@example.com",
        "9876543210",
        "ABCDE1234F",
        "eyJhbGci.token.sig",
        "secretpass",
        "hunter2",
    ):
        assert forbidden not in out
    assert "[REDACTED_EMAIL]" in out
    assert "[REDACTED_PHONE]" in out
    assert "[REDACTED_PAN]" in out
    assert "[REDACTED]" in out


def test_redact_sensitive_data_nested_structures() -> None:
    payload = {
        "event": "login_attempt",
        "email": "bob@example.org",
        "nested": {
            "Authorization": "Bearer abc.def.ghi",
            "items": ["contact carol@example.net", {"phone_number": "9876543210"}],
            "safe": "RELIANCE.NS",
        },
    }
    clean = redact_sensitive_data(payload)
    assert clean["email"] == "[REDACTED]"
    assert clean["nested"]["Authorization"] == "[REDACTED]"
    assert clean["nested"]["items"][0] == "contact [REDACTED_EMAIL]"
    assert clean["nested"]["items"][1]["phone_number"] == "[REDACTED]"
    assert clean["nested"]["safe"] == "RELIANCE.NS"


def test_prod_json_formatter_emits_correlation_ids_and_drops_email_pii() -> None:
    req_tok = request_id_var.set("req_abc123")
    corr_tok = correlation_id_var.set("corr_xyz789")
    uid_tok = user_id_var.set("user-uuid-42")
    email_tok = user_email_var.set("secret.person@example.com")
    try:
        record = logging.LogRecord(
            name="app.test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="Created account for alice@example.com with token=%s",
            args=("super-secret-token",),
            exc_info=None,
        )
        record.email = "extra.email@example.com"  # type: ignore[attr-defined]
        record.api_key = "sk-live-secret"  # type: ignore[attr-defined]
        record.duration_ms = 42  # type: ignore[attr-defined]

        ContextFilter().filter(record)
        RedactingFilter().filter(record)
        formatted = ProdJsonFormatter(
            fmt="%(timestamp)s %(level)s %(name)s %(message)s",
            timestamp=True,
        ).format(record)
        parsed = json.loads(formatted)

        assert parsed["level"] == "INFO"
        assert parsed["logger"] == "app.test"
        assert parsed["request_id"] == "req_abc123"
        assert parsed["correlation_id"] == "corr_xyz789"
        assert parsed["user_id"] == "user-uuid-42"
        assert parsed["duration_ms"] == 42
        assert parsed["service"].endswith("-api")
        assert "user_email" not in parsed
        assert "email" not in parsed
        assert parsed["api_key"] == "[REDACTED]"
        assert "alice@example.com" not in parsed["message"]
        assert "super-secret-token" not in parsed["message"]
        assert "secret.person@example.com" not in formatted
    finally:
        user_email_var.reset(email_tok)
        user_id_var.reset(uid_tok)
        correlation_id_var.reset(corr_tok)
        request_id_var.reset(req_tok)


def test_structlog_pii_processor_scrubs_event_dict() -> None:
    event = {
        "event": "otp_failed for jane@example.com",
        "email": "jane@example.com",
        "otp": "123456",
        "symbol": "TCS.NS",
    }
    out = scrub_pii_and_secrets(None, "warning", event)
    assert "jane@example.com" not in out["event"]
    assert out["email"] == "[REDACTED]"
    assert out["otp"] == "[REDACTED]"
    assert out["symbol"] == "TCS.NS"
