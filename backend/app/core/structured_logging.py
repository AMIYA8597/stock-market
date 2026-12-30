"""Backward-compatibility shim for centralized structured logging.

All logging, ContextVars, formatters, and PII/secret redaction now live in
``app.core.logging`` (the single unified structlog + stdlib JSON pipeline).
"""

from __future__ import annotations

from app.core.logging import (
    ContextFilter,
    DevFormatter,
    ProdJsonFormatter,
    RedactingFilter,
    configure_logging,
    correlation_id_var,
    get_logger,
    redact_sensitive_data,
    redact_sensitive_text,
    request_id_var,
    user_email_var,
    user_id_var,
)

__all__ = [
    "ContextFilter",
    "DevFormatter",
    "ProdJsonFormatter",
    "RedactingFilter",
    "configure_logging",
    "correlation_id_var",
    "get_logger",
    "redact_sensitive_data",
    "redact_sensitive_text",
    "request_id_var",
    "user_email_var",
    "user_id_var",
]
