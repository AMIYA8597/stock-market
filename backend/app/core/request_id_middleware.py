"""Request ID middleware for distributed tracing.

Injects a unique request ID into every request, resets context variables in
``finally`` so values never bleed across concurrent requests, and emits a
structured completion log.
"""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Callable

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.core.logging import _correlation_id, _request_id, _user_id
from app.core.structured_logging import (
    correlation_id_var,
    get_logger,
    request_id_var,
    user_id_var,
)
from app.core.telemetry import format_traceparent, start_span

logger = get_logger(__name__)

_VALID_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


def sanitize_request_id(raw: str | None) -> str:
    """Accept safe client X-Request-ID values or mint a compact generated ID."""
    if raw:
        cleaned = raw.strip()
        if _VALID_REQUEST_ID_RE.match(cleaned):
            return cleaned
    return f"req_{uuid.uuid4().hex[:12]}"


class RequestIDMiddleware(BaseHTTPMiddleware):
    """Inject request ID into every request for correlation & tracing."""

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        """Add request ID to request context and response headers."""
        request_id = sanitize_request_id(request.headers.get("X-Request-ID"))
        correlation_id = sanitize_request_id(
            request.headers.get("X-Correlation-ID") or request_id
        )
        request.state.request_id = request_id
        request.state.correlation_id = correlation_id
        req_token = request_id_var.set(request_id)
        corr_token = correlation_id_var.set(correlation_id)
        sreq_token = _request_id.set(request_id)
        scorr_token = _correlation_id.set(correlation_id)
        uid_token = None
        suid_token = None
        start_time = time.monotonic()

        try:
            with start_span(
                f"http.{request.method.lower()}",
                kind="server",
                attributes={
                    "http.method": request.method.upper(),
                    "http.target": request.url.path,
                    "nq.request_id": request_id,
                },
                parent_traceparent=request.headers.get("traceparent"),
            ) as span:
                response = await call_next(request)
                span.set_attribute("http.status_code", response.status_code)
                if response.status_code >= 500:
                    span.set_status_error(f"HTTP {response.status_code}")

                # Extract pseudonymous user ID (never email PII) after dependencies run
                try:
                    user = getattr(request.state, "user", None)
                    if isinstance(user, dict):
                        uid = user.get("sub") or user.get("user_id")
                        if uid:
                            uid_token = user_id_var.set(str(uid))
                            suid_token = _user_id.set(str(uid))
                except Exception:
                    pass

                duration_ms = int((time.monotonic() - start_time) * 1000)
                response.headers["X-Request-ID"] = request_id
                response.headers["X-Correlation-ID"] = correlation_id
                response.headers["traceparent"] = format_traceparent(span.trace_id, span.span_id)
                response.headers["X-Process-Time"] = f"{duration_ms}ms"

                logger.info(
                    "http_request_completed",
                    extra={
                        "request_id": request_id,
                        "correlation_id": correlation_id,
                        "method": request.method,
                        "path": request.url.path,
                        "status_code": response.status_code,
                        "duration_ms": duration_ms,
                    },
                )
                return response
        finally:
            if suid_token is not None:
                _user_id.reset(suid_token)
            if uid_token is not None:
                user_id_var.reset(uid_token)
            _correlation_id.reset(scorr_token)
            _request_id.reset(sreq_token)
            correlation_id_var.reset(corr_token)
            request_id_var.reset(req_token)
