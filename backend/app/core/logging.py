"""Centralized structured logging configuration using structlog + stdlib logging.

Single source of truth for NeuroQuant backend logging:
- Single-line JSON output in production (and pretty human-readable output in dev)
- Unified request/correlation/user/trace ContextVars across structlog and stdlib
- Recursive secret and PII scrubbing (emails, tokens, passwords, OTPs, API keys,
  DSNs, PAN, phone numbers) across event dicts, stdlib messages, ``extra``
  fields, and exception tracebacks
- Writes logs to ``stderr`` so stdout-capturing commands (e.g. ``alembic --sql``)
  are never corrupted by interleaved log lines.
"""

from __future__ import annotations

import json
import logging
import re
import sys
from contextlib import suppress
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

import structlog

from app.core.config import get_settings

settings = get_settings()

# ─── Unified Context Variables (never store raw email PII) ────────────────
request_id_var: ContextVar[str] = ContextVar("request_id", default="")
correlation_id_var: ContextVar[str] = ContextVar("correlation_id", default="")
user_id_var: ContextVar[str | None] = ContextVar("user_id", default=None)
user_email_var: ContextVar[str | None] = ContextVar("user_email", default=None)  # deprecated; never emitted

# Backward-compatible aliases referencing the exact same ContextVars.
_request_id = request_id_var
_correlation_id = correlation_id_var
_user_id = user_id_var


def get_correlation_id() -> str:
    """Get current correlation ID from context."""
    return correlation_id_var.get()


def set_correlation_id(correlation_id: str) -> None:
    """Set correlation ID in context for request tracing."""
    correlation_id_var.set(correlation_id)


def get_user_id() -> str:
    """Get current pseudonymous user ID from context."""
    return user_id_var.get() or ""


def set_user_id(user_id: str) -> None:
    """Set pseudonymous user ID in context for request tracking."""
    user_id_var.set(user_id)


def get_request_id() -> str:
    """Get current request ID from context."""
    return request_id_var.get()


def set_request_id(request_id: str) -> None:
    """Set request ID in context."""
    request_id_var.set(request_id)


# ─── PII & Secret Redaction ───────────────────────────────────────────────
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

_STDLIB_LOG_RECORD_ATTRS = frozenset(
    {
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


# ─── Stdlib Filters & Formatters (sharing the same schema & scrubber) ─────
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
                if attr in _STDLIB_LOG_RECORD_ATTRS:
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


class ContextFilter(logging.Filter):
    """Inject correlation metadata (request ID, correlation ID, trace/span ID)."""

    def filter(self, record: logging.LogRecord) -> bool:
        req_id = request_id_var.get()
        corr_id = correlation_id_var.get() or req_id
        record.request_id = req_id or "-"
        record.correlation_id = corr_id or "-"
        record.user_id = user_id_var.get()
        record.service = f"{settings.PROJECT_NAME.lower()}-api"
        record.environment = settings.ENVIRONMENT
        try:
            from app.core.telemetry import span_id_var, trace_id_var

            record.trace_id = trace_id_var.get() or ""
            record.span_id = span_id_var.get() or ""
        except Exception:
            record.trace_id = ""
            record.span_id = ""
        return True


class ProdJsonFormatter(logging.Formatter):
    """Production single-line JSON formatter sharing the structlog schema."""

    def __init__(self, fmt: str | None = None, datefmt: str | None = None, timestamp: bool = True) -> None:
        super().__init__(fmt=fmt, datefmt=datefmt)
        self._include_timestamp = timestamp

    def format(self, record: logging.LogRecord) -> str:
        log_record: dict[str, Any] = {}
        if self._include_timestamp:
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
        uid = getattr(record, "user_id", None)
        if uid:
            log_record["user_id"] = uid
        trace_id = getattr(record, "trace_id", "")
        if trace_id:
            log_record["trace_id"] = trace_id
        span_id = getattr(record, "span_id", "")
        if span_id:
            log_record["span_id"] = span_id

        if hasattr(record, "duration_ms"):
            log_record["duration_ms"] = record.duration_ms

        for attr, val in vars(record).items():
            if attr in _STDLIB_LOG_RECORD_ATTRS or attr in {
                "service",
                "environment",
                "request_id",
                "correlation_id",
                "user_id",
                "trace_id",
                "span_id",
                "duration_ms",
            }:
                continue
            if _normalize_key(attr) in _SENSITIVE_KEYS:
                if attr in {"user_email", "email"}:
                    continue
                log_record[attr] = "[REDACTED]"
            else:
                log_record[attr] = redact_sensitive_data(val)

        if record.exc_info:
            log_record["exc_info"] = redact_sensitive_text(self.formatException(record.exc_info))
        if record.stack_info:
            log_record["stack_info"] = redact_sensitive_text(record.stack_info)

        # Never emit raw email PII even if injected upstream.
        for pii_key in ("user_email", "email"):
            log_record.pop(pii_key, None)

        return json.dumps(log_record, default=str)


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
        req_id = getattr(record, "request_id", "-")
        if req_id and req_id != "-":
            context += f" [req:{req_id}]"
        uid = getattr(record, "user_id", None)
        if uid:
            context += f" [user:{uid}]"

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


# ─── Structlog Processors ─────────────────────────────────────────────────
def add_correlation_ids(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Attach request, correlation, pseudonymous user, and trace IDs."""
    _ = (logger, method_name)
    req_id = request_id_var.get()
    corr_id = correlation_id_var.get() or req_id
    if req_id:
        event_dict.setdefault("request_id", req_id)
    if corr_id:
        event_dict.setdefault("correlation_id", corr_id)
    uid = user_id_var.get()
    if uid:
        event_dict.setdefault("user_id", uid)
    try:
        from app.core.telemetry import span_id_var, trace_id_var

        tid = trace_id_var.get()
        sid = span_id_var.get()
        if tid:
            event_dict.setdefault("trace_id", tid)
        if sid:
            event_dict.setdefault("span_id", sid)
    except Exception:
        pass
    return event_dict


def add_log_level(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Add upper-case log level to event dict."""
    _ = logger
    event_dict["level"] = method_name.upper()
    return event_dict


def scrub_pii_and_secrets(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Scrub secrets and PII from structlog event dicts before rendering."""
    _ = (logger, method_name)
    return redact_sensitive_data(event_dict)  # type: ignore[no-any-return]


def add_service_metadata(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Attach service and environment metadata to every structured log event."""
    _ = (logger, method_name)
    event_dict.setdefault("service", f"{settings.PROJECT_NAME.lower()}-api")
    event_dict.setdefault("environment", settings.ENVIRONMENT)
    return event_dict


def add_timestamp(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> dict[str, Any]:
    """Add ISO 8601 UTC timestamp to event dict."""
    _ = (logger, method_name)
    event_dict["timestamp"] = datetime.now(UTC).isoformat()
    return event_dict


def development_renderer(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> str:
    """Pretty-print logs for development (human-readable)."""
    _ = (logger, method_name)
    event = event_dict.pop("event", "")
    level = str(event_dict.get("level", "INFO")).upper()
    color_map = {
        "DEBUG": "\033[36m",
        "INFO": "\033[32m",
        "WARNING": "\033[33m",
        "ERROR": "\033[31m",
        "CRITICAL": "\033[35m",
    }
    reset = "\033[0m"
    color = color_map.get(level, "")
    log_parts = [f"{color}[{level}]{reset}", str(event)]
    for key in ("correlation_id", "user_id", "request_id", "trace_id"):
        if event_dict.get(key):
            log_parts.append(f"{key}={event_dict.pop(key)}")
    for key, value in event_dict.items():
        if key not in ("timestamp",):
            if isinstance(value, str):
                log_parts.append(f"{key}='{value}'")
            else:
                log_parts.append(f"{key}={value}")
    return " ".join(log_parts)


def json_renderer(
    logger: Any,
    method_name: str,
    event_dict: dict[str, Any],
) -> str:
    """Serialize logs to single-line JSON for production ingestion."""
    _ = (logger, method_name)
    return json.dumps(event_dict, default=str)


# ─── Safe Print Logger for Unicode/Windows Compatibility ──────────────────
class SafePrintLogger:
    """Structlog-compatible logger writing UTF-8 safely to stderr."""

    def __init__(self, file: Any = None) -> None:
        self._file = file or sys.stderr

    def msg(self, message: str) -> None:
        try:
            if hasattr(self._file, "buffer") and self._file.buffer is not None:
                self._file.buffer.write((message + "\n").encode("utf-8", errors="replace"))
                self._file.flush()
            else:
                self._file.write(message + "\n")
                self._file.flush()
        except Exception:
            try:
                self._file.write(message.encode("ascii", errors="replace").decode("ascii") + "\n")
                self._file.flush()
            except Exception:
                pass

    log = debug = info = warn = warning = error = err = fatal = critical = msg


class SafePrintLoggerFactory:
    """Factory for SafePrintLogger."""

    def __init__(self, file: Any = None) -> None:
        self._file = file

    def __call__(self, *args: Any, **kwargs: Any) -> SafePrintLogger:
        _ = (args, kwargs)
        return SafePrintLogger(self._file)


# ─── Unified Setup Functions ──────────────────────────────────────────────
def configure_stdlib_logging(environment: str | None = None) -> None:
    """Configure root stdlib logging to emit scrubbed JSON in production."""
    env = (environment or settings.ENVIRONMENT).strip().lower()
    is_prod = env == "production"
    root_logger = logging.getLogger()
    root_logger.setLevel(settings.LOG_LEVEL if is_prod else getattr(logging, settings.LOG_LEVEL, logging.INFO))

    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    handler = logging.StreamHandler(sys.stderr)
    handler.addFilter(ContextFilter())
    handler.addFilter(RedactingFilter())
    handler.setFormatter(
        ProdJsonFormatter(timestamp=True)
        if is_prod
        else DevFormatter(datefmt="%Y-%m-%d %H:%M:%S")
    )
    root_logger.addHandler(handler)

    for noisy_lib in ("yfinance", "urllib3", "urllib3.connectionpool", "peewee", "sqlalchemy.engine", "httpx", "asyncio"):
        logging.getLogger(noisy_lib).setLevel(logging.WARNING)


def configure_logging(environment: str | None = None) -> None:
    """Backward-compatible alias that configures the unified logging stack."""
    setup_logging(environment=environment)


def setup_logging(environment: str | None = None) -> None:
    """Configure unified structlog + stdlib JSON logging for prod or dev."""
    with suppress(AttributeError, OSError):
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    env = (environment or settings.ENVIRONMENT).strip().lower()
    is_prod = env == "production"

    configure_stdlib_logging(environment=env)

    log_renderer = json_renderer if is_prod else development_renderer
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            add_log_level,
            add_timestamp,
            add_service_metadata,
            add_correlation_ids,
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.UnicodeDecoder(),
            scrub_pii_and_secrets,
            log_renderer,
        ],
        context_class=dict,
        logger_factory=SafePrintLoggerFactory(sys.stderr),
        cache_logger_on_first_use=True,
    )

    logger = structlog.get_logger("app.core.logging")
    logger.info(
        "logging_configured",
        environment=env,
        debug=settings.DEBUG,
        log_level=settings.LOG_LEVEL,
    )


def get_logger(name: str) -> Any:
    """Return a centralized structlog logger bound to ``name``."""
    return structlog.get_logger(name)
