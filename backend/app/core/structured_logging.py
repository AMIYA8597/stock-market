"""Structured JSON logging configuration for production observability.

Provides:
- Single-line JSON output in production (and human-readable logs in dev)
- Request/correlation ID propagation via ``ContextVar``s
- Recursive secret and PII scrubbing across messages, ``extra`` fields,
  exception tracebacks, and structlog event dictionaries
- Consistent schema: ``timestamp``, ``level``, ``service``, ``logger``,
  ``message``, ``request_id``, ``correlation_id``, ``user_id``, ``duration_ms``

Usage:
    from app.core.structured_logging import get_logger

    logger = get_logger(__name__)
    logger.info("user_created", extra={"user_id": "123"})
"""

from __future__ import annotations

import logging
import logging.config
import re
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from pythonjsonlogger import jsonlogger

from app.core.config import get_settings

settings = get_settings()

# Redact credentials, tokens, and PII if accidentally formatted into log text.
_BEARER_RE = re.compile(r"(?i)(\bbearer\s+)[^\s,;\"']+")
_KV_SECRET_RE = re.compile(
    r"(?i)((?:password|passwd|secret|api_?key|access_?token|refresh_?token|id_?token|token|dsn|"
    r"client_?secret|webhook_?secret|key_?secret|private_?key|otp|pin|authorization|cookie)"
    r"\s*[:=]\s*['\"]?)[^\s,;\"'&]+"
)
_DSN_RE = re.compile(r"(postgres(?:ql)?(?:\+[^:\s]+)?://[^:\s/]+:)[^@\s/]+(@)")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?|0)?[6-9]\d{9}(?!\d)")

_SENSITIVE_KEYS = frozenset(
    {
        "password",
        "passwd",
        "secret",
        "api_key",
        "apikey",
        "access_token",
        "refresh_token",
        "id_token",
        "token",
        "authorization",
        "cookie",
        "set_cookie",
        "dsn",
        "database_url",
        "migrations_database_url",
        "redis_url",
        "client_secret",
        "webhook_secret",
        "key_secret",
        "private_key",
        "email",
        "user_email",
        "to_email",
        "from_email",
        "phone",
        "mobile",
        "phone_number",
        "otp",
        "pin",
        "pan",
        "aadhaar",
        "ssn",
        "credit_card",
        "card_number",
        "cvv",
        "x_metrics_token",
        "x_api_key",
    }
)


def _normalize_key(key: Any) -> str:
    return str(key).strip().lower().replace("-", "_")


def redact_sensitive_text(text: str) -> str:
    """Scrub common secret, token, and PII patterns from free-form text."""
    if not text:
        return text
    out = _BEARER_RE.sub(r"\1[REDACTED]", text)
    out = _KV_SECRET_RE.sub(r"\1[REDACTED]", out)
    out = _DSN_RE.sub(r"\1[REDACTED]\2", out)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _PAN_RE.sub("[REDACTED_PAN]", out)
    out = _PHONE_RE.sub("[REDACTED_PHONE]", out)
    return out


def redact_sensitive_data(value: Any, *, _depth: int = 0) -> Any:
    """Recursively scrub sensitive keys and text values in structured log data."""
    if _depth > 6:
        return "[TRUNCATED]"
    if isinstance(value, str):
        return redact_sensitive_text(value)
    if isinstance(value, dict):
        sanitized: dict[Any, Any] = {}
        for k, v in value.items():
            if _normalize_key(k) in _SENSITIVE_KEYS:
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_sensitive_data(v, _depth=_depth + 1)
        return sanitized
    if isinstance(value, list):
        return [redact_sensitive_data(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_data(item, _depth=_depth + 1) for item in value)
    return value


class RedactingFilter(logging.Filter):
    """Scrub secrets and PII from stdlib log records and extra attributes."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            msg = record.getMessage()
            redacted = redact_sensitive_text(msg)
            if redacted != msg:
                record.msg = redacted
                record.args = ()
        except Exception:
            pass

        try:
            for attr in list(vars(record).keys()):
                if attr in {
                    "name",
                    "msg",
                    "args",
                    "levelname",
                    "levelno",
                    "pathname",
                    "filename",
                    "module",
                    "exc_info",
                    "exc_text",
                    "stack_info",
                    "lineno",
                    "funcName",
                    "created",
                    "msecs",
                    "relativeCreated",
                    "thread",
                    "threadName",
                    "processName",
                    "process",
                    "message",
                    "asctime",
                    "taskName",
                }:
                    continue
                val = getattr(record, attr, None)
                if _normalize_key(attr) in _SENSITIVE_KEYS:
                    if val is not None:
                        setattr(record, attr, "[REDACTED]")
                elif isinstance(val, (str, dict, list, tuple)):
                    setattr(record, attr, redact_sensitive_data(val))
        except Exception:
            pass
        return True


# Context variables for request tracking (never store raw email PII).
request_id_var: ContextVar[str] = ContextVar("request_id", default="")
correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")
user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
user_email_var: ContextVar[str | None] = ContextVar("user_email", default=None)  # deprecated; never emitted


class ContextFilter(logging.Filter):
    """Inject correlation metadata (request ID, correlation ID, pseudonymous user ID)."""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id = request_id_var.get()
        corr_id = correlation_id_var.get() or req_id
        record.request_id = req_id or "-"
        record.correlation_id = corr_id or "-"
        record.user_id = user_id_var.get()
        record.service = settings.PROJECT_NAME.lower() + "-api"
        record.environment = settings.ENVIRONMENT
        try:
            from app.core.telemetry import span_id_var, trace_id_var

            record.trace_id = trace_id_var.get() or ""
            record.span_id = span_id_var.get() or ""
        except Exception:
            record.trace_id = ""
            record.span_id = ""
        return True


class ProdJsonFormatter(jsonlogger.JsonFormatter):
    """Production JSON formatter emitting consistent, PII-scrubbed records."""

    def add_fields(self, log_record: dict, record: logging.LogRecord, message_dict: dict) -> None:
        super().add_fields(log_record, record, message_dict)

        log_record["timestamp"] = datetime.now(UTC).isoformat()
        log_record["level"] = record.levelname
        log_record["service"] = getattr(record, "service", f"{settings.PROJECT_NAME.lower()}-api")
        log_record["environment"] = getattr(record, "environment", settings.ENVIRONMENT)
        log_record["logger"] = record.name
        log_record["message"] = redact_sensitive_text(record.getMessage())

        req_id = getattr(record, "request_id", "-")
        corr_id = getattr(record, "correlation_id", req_id)
        if req_id and req_id != "-":
            log_record["request_id"] = req_id
        if corr_id and corr_id != "-":
            log_record["correlation_id"] = corr_id
        if getattr(record, "user_id", None):
            log_record["user_id"] = record.user_id
        if getattr(record, "trace_id", ""):
            log_record["trace_id"] = record.trace_id
        if getattr(record, "span_id", ""):
            log_record["span_id"] = record.span_id

        # Never emit raw email PII even if a caller passes it in extra or context.
        for pii_key in ("user_email", "email"):
            log_record.pop(pii_key, None)

        if record.exc_info:
            log_record["exc_info"] = redact_sensitive_text(self.formatException(record.exc_info))

        if hasattr(record, "duration_ms"):
            log_record["duration_ms"] = record.duration_ms

        for key in list(log_record.keys()):
            if key in {"timestamp", "level", "service", "environment", "logger", "request_id", "correlation_id"}:
                continue
            if _normalize_key(key) in _SENSITIVE_KEYS:
                log_record[key] = "[REDACTED]"
            elif isinstance(log_record[key], (str, dict, list, tuple)):
                log_record[key] = redact_sensitive_data(log_record[key])


class DevFormatter(logging.Formatter):
    """Development formatter: human-readable with colors and correlation tags."""

    COLORS = {
        "DEBUG": "\033[36m",
        "INFO": "\033[32m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[41m",
    }
    RESET = "\033[0m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelname, self.RESET)

        context = ""
        if hasattr(record, "request_id") and record.request_id != "-":
            context += f" [req:{record.request_id}]"
        if hasattr(record, "user_id") and record.user_id:
            context += f" [user:{record.user_id}]"

        formatted = (
            f"{self.formatTime(record, self.datefmt)} "
            f"{color}[{record.levelname:8s}]{self.RESET} "
            f"{record.name}: "
            f"{redact_sensitive_text(record.getMessage())}"
            f"{context}"
        )

        if record.exc_info:
            formatted += f"\n{redact_sensitive_text(self.formatException(record.exc_info))}"

        return formatted


def configure_logging(environment: str = "development") -> None:
    """Configure root stdlib logging for development or production."""
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG if environment == "development" else logging.INFO)

    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    console_handler = logging.StreamHandler()
    console_handler.addFilter(ContextFilter())
    console_handler.addFilter(RedactingFilter())

    formatter: logging.Formatter
    if environment == "production":
        formatter = ProdJsonFormatter(
            fmt="%(timestamp)s %(level)s %(name)s %(message)s",
            timestamp=True,
        )
    else:
        formatter = DevFormatter(datefmt="%Y-%m-%d %H:%M:%S")

    console_handler.setFormatter(formatter)
    root_logger.addHandler(console_handler)

    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Get a logger with the given name."""
    return logging.getLogger(name)


configure_logging(settings.ENVIRONMENT)
