"""HTTP middleware for security headers, distributed rate limiting, and request timeouts."""

from __future__ import annotations

import asyncio
import posixpath
import re
import time
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from app.core.config import get_settings
from app.core.metrics import RATE_LIMIT_EXCEEDED_TOTAL
from app.core.rate_limit import check_rate_limit_status, get_client_ip
from app.core.request_id_middleware import sanitize_request_id
from app.core.structured_logging import request_id_var
from app.core.test_state import is_test_mode

settings = get_settings()

_LOCAL_ORIGIN_RE = re.compile(r"^https?://(localhost|127\.0\.0\.1)(:\d+)?$")


def _is_allowed_origin(origin: str) -> bool:
    if origin in settings.BACKEND_CORS_ORIGINS:
        return True
    if settings.is_production:
        return False
    return bool(_LOCAL_ORIGIN_RE.match(origin))


@dataclass(slots=True)
class RateLimitConfig:
    max_requests: int = 600
    window_seconds: int = 60


def parse_rate_limit(value: str | None) -> RateLimitConfig:
    """Parse limits in the form '100/minute' with safe defaults."""
    if not value:
        return RateLimitConfig()

    try:
        parts = value.strip().lower().split("/")
        max_requests = int(parts[0])
        unit = parts[1] if len(parts) > 1 else "minute"
        window = (
            60 if unit in {"minute", "min", "m"} else 1 if unit in {"second", "sec", "s"} else 3600
        )
        return RateLimitConfig(max_requests=max(1, max_requests), window_seconds=window)
    except Exception:
        return RateLimitConfig()


class RequestTimeoutMiddleware:
    """Pure ASGI timeout guard so slow handlers cannot pin workers indefinitely."""

    def __init__(self, app: Any, timeout_seconds: float = 60.0) -> None:
        self.app = app
        self.timeout_seconds = timeout_seconds

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http" or self.timeout_seconds <= 0:
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        # Never time out long-lived SSE/stream or metrics/probe routes.
        if path in ("/healthz", "/readyz", "/liveness", "/readiness", "/metrics") or path.startswith("/ws"):
            await self.app(scope, receive, send)
            return

        response_started = False

        async def _send(message: Any) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await asyncio.wait_for(
                self.app(scope, receive, _send),
                timeout=self.timeout_seconds,
            )
        except TimeoutError:
            if not response_started:
                req_id = request_id_var.get() or f"req_{uuid4().hex[:12]}"
                resp = JSONResponse(
                    status_code=504,
                    content={
                        "success": False,
                        "error": {
                            "code": "REQUEST_TIMEOUT",
                            "message": "Request exceeded server time limit.",
                        },
                        "request_id": req_id,
                    },
                    headers={"X-Request-ID": req_id},
                )
                await resp(scope, receive, send)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply baseline OWASP-aligned security headers to all HTTP responses."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers.setdefault(
            "Permissions-Policy", "geolocation=(), microphone=(), camera=()"
        )
        response.headers.setdefault("X-XSS-Protection", "0")
        response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        if request.url.path.startswith(settings.API_V1_PREFIX):
            response.headers.setdefault("Cross-Origin-Resource-Policy", "cross-origin")
        else:
            response.headers.setdefault("Cross-Origin-Resource-Policy", "same-origin")
        response.headers.setdefault("Content-Security-Policy", settings.SECURITY_CSP_POLICY)
        proto = (request.headers.get("x-forwarded-proto") or "").split(",")[0].strip().lower()
        if request.url.scheme == "https" or proto == "https":
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains; preload"
            )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Distributed Redis-backed sliding-window rate limiter with local fallback."""

    def __init__(self, app, config: RateLimitConfig | None = None):
        super().__init__(app)
        self._config = config or parse_rate_limit(settings.DEFAULT_RATE_LIMIT)

    async def dispatch(self, request: Request, call_next):
        raw_path = request.url.path or "/"
        path = posixpath.normpath(raw_path)
        if (
            path in ("/healthz", "/readyz", "/liveness", "/readiness", "/health", "/metrics")
            or path.startswith("/api/docs")
            or path.startswith("/api/openapi")
        ):
            return await call_next(request)

        api_prefix = settings.API_V1_PREFIX.rstrip("/")
        is_auth_path = path.startswith(f"{api_prefix}/auth/") or path == f"{api_prefix}/auth"
        is_search_path = path.startswith(f"{api_prefix}/market/search") or path.startswith(
            f"{api_prefix}/screener/run"
        )
        is_webhook_path = path == f"{api_prefix}/payments/webhook"
        is_write_method = request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}

        if is_auth_path:
            scope = "auth"
            active_limit = parse_rate_limit(settings.AUTH_RATE_LIMIT)
        elif is_search_path:
            scope = "search"
            active_limit = parse_rate_limit(settings.SEARCH_RATE_LIMIT)
        elif is_write_method and not is_webhook_path:
            scope = "write"
            active_limit = parse_rate_limit(settings.WRITE_RATE_LIMIT)
        else:
            scope = "default"
            active_limit = self._config

        client_ip = get_client_ip(request)
        bucket_key = f"{scope}:{client_ip}"

        allowed = True
        remaining = active_limit.max_requests
        retry_after = active_limit.window_seconds

        if not is_test_mode():
            allowed, remaining, retry_after = await check_rate_limit_status(
                bucket_key,
                active_limit.max_requests,
                active_limit.window_seconds,
            )

        if not allowed:
            RATE_LIMIT_EXCEEDED_TOTAL.labels(scope=scope).inc()
            request_id = (
                request_id_var.get()
                or sanitize_request_id(request.headers.get("X-Request-ID"))
            )
            origin = request.headers.get("origin")
            reset_ts = int(time.time() + retry_after)
            headers = {
                "Retry-After": str(retry_after),
                "X-Request-ID": request_id,
                "X-RateLimit-Limit": str(active_limit.max_requests),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(reset_ts),
            }
            if origin and _is_allowed_origin(origin):
                headers["Access-Control-Allow-Origin"] = origin
                headers["Access-Control-Allow-Credentials"] = "true"

            return JSONResponse(
                status_code=429,
                content={
                    "success": False,
                    "error": {
                        "code": "RATE_LIMIT_EXCEEDED",
                        "message": "Rate limit exceeded. Please retry later.",
                        "details": [
                            {
                                "field": "request",
                                "message": "Too many requests in the current time window.",
                                "code": "TOO_MANY_REQUESTS",
                            }
                        ],
                    },
                    "request_id": request_id,
                    "retry_after_seconds": retry_after,
                },
                headers=headers,
            )

        response: Response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(active_limit.max_requests)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(int(time.time() + active_limit.window_seconds))
        return response
