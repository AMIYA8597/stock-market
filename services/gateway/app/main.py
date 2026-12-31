from __future__ import annotations

import asyncio
import gzip
import json
import logging
import os
import posixpath
import re
import secrets
import sys
import time
import uuid
from collections import OrderedDict, defaultdict, deque
from contextvars import ContextVar
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from fastapi import APIRouter, FastAPI, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

try:
    import brotli  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    brotli = None

try:
    from redis.asyncio import Redis as AsyncRedis  # type: ignore[import-untyped]
except ImportError:  # pragma: no cover
    AsyncRedis = None

_VALID_REQ_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_TRACEPARENT_RE = re.compile(r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_SECRET_RE = re.compile(
    r"(?i)(\bbearer\s+)[^\s,;\"']+|((?:password|secret|token|api_?key|authorization)=)[^\s,;\"'&]+"
)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+91[\s-]?|0)?[6-9]\d{9}(?!\d)")

_request_id_var: ContextVar[str] = ContextVar("gw_request_id", default="")
_correlation_id_var: ContextVar[str] = ContextVar("gw_correlation_id", default="")
_trace_id_var: ContextVar[str] = ContextVar("gw_trace_id", default="")
_span_id_var: ContextVar[str] = ContextVar("gw_span_id", default="")


def _parse_traceparent(raw: str | None) -> tuple[str, str, str] | None:
    if not raw:
        return None
    m = _TRACEPARENT_RE.match(raw.strip().lower())
    if not m:
        return None
    ver, tid, sid, flags = m.groups()
    if ver == "ff" or tid == "0" * 32 or sid == "0" * 16:
        return None
    return tid, sid, flags


def _redact_text(text: str) -> str:
    out = _SECRET_RE.sub(lambda m: (m.group(1) or m.group(2)) + "[REDACTED]", text)
    out = _EMAIL_RE.sub("[REDACTED_EMAIL]", out)
    out = _PAN_RE.sub("[REDACTED_PAN]", out)
    return _PHONE_RE.sub("[REDACTED_PHONE]", out)


class _GatewayJsonFormatter(logging.Formatter):
    """Single-line JSON log formatter with correlation IDs and PII scrubbing."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": "neuroquant-gateway",
            "environment": os.getenv("ENVIRONMENT", "development"),
            "logger": record.name,
            "message": _redact_text(record.getMessage()),
        }
        req_id = _request_id_var.get()
        corr_id = _correlation_id_var.get() or req_id
        if req_id:
            payload["request_id"] = req_id
        if corr_id:
            payload["correlation_id"] = corr_id
        trace_id = _trace_id_var.get()
        span_id = _span_id_var.get()
        if trace_id:
            payload["trace_id"] = trace_id
        if span_id:
            payload["span_id"] = span_id
        for key in ("method", "path", "status_code", "duration_ms"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc_info"] = _redact_text(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


def _configure_gateway_logger() -> logging.Logger:
    log = logging.getLogger("neuroquant.gateway")
    if not log.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(_GatewayJsonFormatter())
        log.addHandler(handler)
    log.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
    log.propagate = False
    return log


logger = _configure_gateway_logger()

# Lightweight zero-dependency Prometheus counters & latency histogram for the gateway container.
_GATEWAY_DURATION_BUCKETS: tuple[float, ...] = (
    0.005,
    0.01,
    0.025,
    0.05,
    0.1,
    0.25,
    0.5,
    1.0,
    1.5,
    2.5,
    5.0,
    10.0,
)
_req_counts: dict[tuple[str, str, int], int] = defaultdict(int)
_req_duration_sum: dict[tuple[str, str], float] = defaultdict(float)
_req_duration_count: dict[tuple[str, str], int] = defaultdict(int)
_req_duration_buckets: dict[tuple[str, str, float], int] = defaultdict(int)
_in_flight = 0


def _sanitize_request_id(raw: str | None) -> str:
    if raw and _VALID_REQ_ID_RE.match(raw.strip()):
        return raw.strip()
    return f"gw_{uuid.uuid4().hex[:12]}"


class GatewayObservabilityMiddleware(BaseHTTPMiddleware):
    """Add X-Request-ID, X-Correlation-ID, security headers, metrics, and JSON logs."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        global _in_flight
        req_id = _sanitize_request_id(request.headers.get("X-Request-ID"))
        corr_id = _sanitize_request_id(request.headers.get("X-Correlation-ID") or req_id)
        parsed_tp = _parse_traceparent(request.headers.get("traceparent"))
        trace_id = parsed_tp[0] if parsed_tp else secrets.token_hex(16)
        trace_flags = parsed_tp[2] if parsed_tp else "01"
        span_id = secrets.token_hex(8)
        traceparent = f"00-{trace_id}-{span_id}-{trace_flags}"
        req_tok = _request_id_var.set(req_id)
        corr_tok = _correlation_id_var.set(corr_id)
        tid_tok = _trace_id_var.set(trace_id)
        sid_tok = _span_id_var.set(span_id)
        start = time.perf_counter()
        _in_flight += 1
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            duration = max(0.0, time.perf_counter() - start)
            response.headers.setdefault("X-Request-ID", req_id)
            response.headers.setdefault("X-Correlation-ID", corr_id)
            response.headers["traceparent"] = traceparent
            response.headers["X-Process-Time"] = f"{int(duration * 1000)}ms"
            response.headers.setdefault("X-Content-Type-Options", "nosniff")
            response.headers.setdefault("X-Frame-Options", "DENY")
            response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
            logger.info(
                "gateway_request_completed",
                extra={
                    "method": request.method.upper(),
                    "path": request.url.path,
                    "status_code": status_code,
                    "duration_ms": int(duration * 1000),
                },
            )
            return response
        except Exception:
            logger.error(
                "gateway_request_failed",
                extra={
                    "method": request.method.upper(),
                    "path": request.url.path,
                    "duration_ms": int(max(0.0, time.perf_counter() - start) * 1000),
                },
                exc_info=True,
            )
            raise
        finally:
            duration = max(0.0, time.perf_counter() - start)
            _in_flight = max(0, _in_flight - 1)
            route = request.scope.get("route")
            route_path = getattr(route, "path", None) or "unmatched"
            method = request.method.upper()
            if route_path != "/metrics":
                _req_counts[(method, route_path, status_code)] += 1
                _req_duration_sum[(method, route_path)] += duration
                _req_duration_count[(method, route_path)] += 1
                for bound in _GATEWAY_DURATION_BUCKETS:
                    if duration <= bound:
                        _req_duration_buckets[(method, route_path, bound)] += 1
            _span_id_var.reset(sid_tok)
            _trace_id_var.reset(tid_tok)
            _correlation_id_var.reset(corr_tok)
            _request_id_var.reset(req_tok)


_rate_limit_exceeded: dict[str, int] = defaultdict(int)
_local_rl_windows: OrderedDict[str, deque[float]] = OrderedDict()
_local_rl_lock = Lock()
_LOCAL_RL_MAX_KEYS = 10_000
_gw_redis: Any = None
_gw_fallback_until_mono: float = 0.0
_GW_REDIS_RETRY_SECONDS = 15.0

_GW_LUA_SLIDING_WINDOW = """
local key = KEYS[1]
local now = tonumber(ARGV[1])
local window = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
local window_start = now - window
redis.call("ZREMRANGEBYSCORE", key, "-inf", window_start)
local count = redis.call("ZCARD", key)
if count >= limit then
    local oldest = redis.call("ZRANGE", key, 0, 0, "WITHSCORES")
    local retry_after = window
    if oldest and #oldest >= 2 then
        retry_after = math.max(1, math.floor(tonumber(oldest[2]) + window - now))
    end
    return {0, 0, retry_after}
end
redis.call("ZADD", key, now, member)
redis.call("EXPIRE", key, math.ceil(window))
return {1, math.max(0, limit - (count + 1)), math.ceil(window)}
"""


def _parse_limit(raw: str | None, default_req: int, default_win: int = 60) -> tuple[int, int]:
    if not raw:
        return default_req, default_win
    try:
        parts = raw.strip().lower().split("/")
        limit = max(1, int(parts[0]))
        unit = parts[1] if len(parts) > 1 else "minute"
        window = 60 if unit in {"minute", "min", "m"} else 1 if unit in {"second", "sec", "s"} else 3600
        return limit, window
    except Exception:
        return default_req, default_win


def _gateway_client_ip(request: Request) -> str:
    try:
        trusted = max(0, int(os.getenv("TRUSTED_PROXY_COUNT", "0")))
    except ValueError:
        trusted = 0
    direct_ip = request.client.host if request.client else "unknown"
    if trusted <= 0:
        return direct_ip
    xff = request.headers.get("x-forwarded-for")
    if xff:
        parts = [p.strip() for p in xff.split(",") if p.strip()]
        if parts:
            return parts[max(0, len(parts) - trusted)]
    x_real = request.headers.get("x-real-ip")
    return x_real.strip() if x_real else direct_ip


def _gw_check_local(key: str, limit: int, window: int) -> tuple[bool, int, int]:
    now = time.monotonic()
    cutoff = now - window
    with _local_rl_lock:
        if len(_local_rl_windows) >= _LOCAL_RL_MAX_KEYS and key not in _local_rl_windows:
            stale = [k for k, v in _local_rl_windows.items() if not v or v[-1] <= cutoff]
            for stale_key in stale:
                del _local_rl_windows[stale_key]
            while len(_local_rl_windows) >= _LOCAL_RL_MAX_KEYS:
                _local_rl_windows.popitem(last=False)
        bucket = _local_rl_windows.get(key)
        if bucket is None:
            bucket = deque()
            _local_rl_windows[key] = bucket
        else:
            _local_rl_windows.move_to_end(key)
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            return False, 0, max(1, int(bucket[0] + window - now))
        bucket.append(now)
        return True, max(0, limit - len(bucket)), window


async def _gw_check_rate_limit(key: str, limit: int, window: int) -> tuple[bool, int, int]:
    global _gw_redis, _gw_fallback_until_mono
    redis_url = (os.getenv("REDIS_URL") or "").strip()
    now_mono = time.monotonic()
    if redis_url and AsyncRedis is not None and now_mono >= _gw_fallback_until_mono:
        try:
            if _gw_redis is None:
                _gw_redis = AsyncRedis.from_url(
                    redis_url,
                    decode_responses=True,
                    socket_connect_timeout=0.2,
                    socket_timeout=0.2,
                )
            now = time.time()
            member = f"{now:.6f}:{uuid.uuid4().hex}"
            res = await _gw_redis.eval(
                _GW_LUA_SLIDING_WINDOW, 1, f"gw_rl:{key}", str(now), str(window), str(limit), member
            )
            _gw_fallback_until_mono = 0.0
            return bool(int(res[0])), int(res[1]), max(1, int(res[2]))
        except Exception:
            _gw_redis = None
            _gw_fallback_until_mono = now_mono + _GW_REDIS_RETRY_SECONDS
    return _gw_check_local(key, limit, window)


class GatewayRateLimitMiddleware(BaseHTTPMiddleware):
    """Distributed Redis-backed sliding-window rate limiter with LRU local fallback."""

    async def dispatch(self, request: Request, call_next: Any) -> Response:
        if os.getenv("RATE_LIMIT_ENABLED", "true").strip().lower() in {"0", "false", "no", "off"}:
            return await call_next(request)
        path = posixpath.normpath(request.url.path or "/")
        if path in {"/health", "/api/v1/health", "/metrics"}:
            return await call_next(request)

        if path.startswith("/api/v1/auth/") or path == "/api/v1/auth":
            scope = "auth"
            limit, window = _parse_limit(os.getenv("AUTH_RATE_LIMIT"), 10, 60)
        elif path.startswith("/api/v1/market/search") or path.startswith("/api/v1/screener/run"):
            scope = "search"
            limit, window = _parse_limit(os.getenv("SEARCH_RATE_LIMIT"), 60, 60)
        elif request.method.upper() in {"POST", "PUT", "PATCH", "DELETE"}:
            scope = "write"
            limit, window = _parse_limit(os.getenv("WRITE_RATE_LIMIT"), 60, 60)
        else:
            scope = "default"
            limit, window = _parse_limit(os.getenv("DEFAULT_RATE_LIMIT"), 300, 60)

        client_ip = _gateway_client_ip(request)
        allowed, remaining, retry_after = await _gw_check_rate_limit(
            f"{scope}:{client_ip}", limit, window
        )
        reset_ts = int(time.time() + retry_after)
        if not allowed:
            _rate_limit_exceeded[scope] += 1
            return JSONResponse(
                status_code=429,
                content={
                    "success": False,
                    "error": {
                        "code": "RATE_LIMIT_EXCEEDED",
                        "message": "Rate limit exceeded. Please retry later.",
                    },
                    "retry_after_seconds": retry_after,
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset_ts),
                },
            )

        response: Response = await call_next(request)
        response.headers["X-RateLimit-Limit"] = str(limit)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(reset_ts)
        return response


def _render_gateway_metrics() -> str:
    lines = [
        "# HELP nq_gateway_requests_in_flight Current in-flight gateway requests.",
        "# TYPE nq_gateway_requests_in_flight gauge",
        f"nq_gateway_requests_in_flight {_in_flight}",
        "# HELP nq_gateway_requests_total Total gateway HTTP requests.",
        "# TYPE nq_gateway_requests_total counter",
    ]
    for (method, route, status), count in sorted(_req_counts.items()):
        lines.append(
            f'nq_gateway_requests_total{{method="{method}",route="{route}",status_code="{status}"}} {count}'
        )
    lines.extend(
        [
            "# HELP nq_gateway_request_duration_seconds Gateway HTTP request latency histogram.",
            "# TYPE nq_gateway_request_duration_seconds histogram",
        ]
    )
    for (method, route), count in sorted(_req_duration_count.items()):
        for bound in _GATEWAY_DURATION_BUCKETS:
            bcount = _req_duration_buckets.get((method, route, bound), 0)
            lines.append(
                f'nq_gateway_request_duration_seconds_bucket{{method="{method}",route="{route}",le="{bound}"}} {bcount}'
            )
        lines.append(
            f'nq_gateway_request_duration_seconds_bucket{{method="{method}",route="{route}",le="+Inf"}} {count}'
        )
        total = _req_duration_sum.get((method, route), 0.0)
        lines.append(
            f'nq_gateway_request_duration_seconds_sum{{method="{method}",route="{route}"}} {total:.6f}'
        )
        lines.append(
            f'nq_gateway_request_duration_seconds_count{{method="{method}",route="{route}"}} {count}'
        )
    lines.extend(
        [
            "# HELP nq_gateway_rate_limit_exceeded_total Total requests rejected by gateway rate limits.",
            "# TYPE nq_gateway_rate_limit_exceeded_total counter",
        ]
    )
    for scope, count in sorted(_rate_limit_exceeded.items()):
        lines.append(f'nq_gateway_rate_limit_exceeded_total{{scope="{scope}"}} {count}')
    return "\n".join(lines) + "\n"


_GW_MAX_BUFFER_BYTES = 2 * 1024 * 1024
_GW_ASYNC_COMPRESS_THRESHOLD = 16_384
_GW_COMPRESSIBLE_EXACT = frozenset(
    {
        "application/json",
        "application/javascript",
        "application/ecmascript",
        "application/xml",
        "application/ld+json",
        "application/manifest+json",
        "image/svg+xml",
    }
)


def _is_compressible_mime(content_type: str | None) -> bool:
    if not content_type:
        return False
    mime = content_type.split(";", 1)[0].strip().lower()
    if mime == "text/event-stream":
        return False
    if mime in _GW_COMPRESSIBLE_EXACT or mime.startswith("text/"):
        return True
    return mime.endswith("+json") or mime.endswith("+xml")


def _negotiate_encoding(header_value: str | None, *, brotli_available: bool) -> str | None:
    if not header_value:
        return None
    qualities: dict[str, float] = {}
    for raw_part in header_value.split(","):
        part = raw_part.strip()
        if not part:
            continue
        tokens = [t.strip() for t in part.split(";")]
        enc = tokens[0].lower()
        q = 1.0
        for param in tokens[1:]:
            if param.lower().startswith("q="):
                try:
                    q = float(param[2:].strip())
                except ValueError:
                    q = 0.0
                break
        qualities[enc] = max(0.0, min(1.0, q))
    br_q = qualities.get("br", qualities.get("*", 0.0))
    gz_q = qualities.get("gzip", qualities.get("*", 0.0))
    candidates: list[tuple[float, int, str]] = []
    if brotli_available and br_q > 0.0:
        candidates.append((br_q, 2, "br"))
    if gz_q > 0.0:
        candidates.append((gz_q, 1, "gzip"))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


def _append_vary_header(headers: list[tuple[bytes, bytes]], value: str) -> list[tuple[bytes, bytes]]:
    target = value.lower()
    existing: list[str] = []
    out: list[tuple[bytes, bytes]] = []
    for k, v in headers:
        if k.lower() == b"vary":
            existing.extend(item.strip() for item in v.decode("latin-1").split(",") if item.strip())
        else:
            out.append((k, v))
    if target not in {item.lower() for item in existing}:
        existing.append(value)
    out.append((b"vary", ", ".join(existing).encode("latin-1")))
    return out


def _compress_payload(body: bytes, encoding: str, *, br_quality: int, gzip_level: int) -> bytes:
    if encoding == "br" and brotli is not None:
        return bytes(brotli.compress(body, quality=br_quality))
    return gzip.compress(body, compresslevel=gzip_level)


class GatewayCompressionMiddleware:
    """Single ASGI middleware negotiating Brotli (preferred) or GZip fallback."""

    def __init__(
        self,
        app: Any,
        minimum_size: int = 512,
        quality: int = 4,
        gzip_level: int = 6,
        max_buffer_bytes: int = _GW_MAX_BUFFER_BYTES,
    ) -> None:
        self.app = app
        self.minimum_size = minimum_size
        self.quality = quality
        self.gzip_level = gzip_level
        self.max_buffer_bytes = max_buffer_bytes

    def _should_compress_response(
        self, headers: list[tuple[bytes, bytes]], status: int
    ) -> bool:
        hdr_map = {k.lower().decode("latin-1"): v.decode("latin-1") for k, v in headers}
        compressible = _is_compressible_mime(hdr_map.get("content-type"))
        try:
            content_length = (
                int(hdr_map["content-length"]) if "content-length" in hdr_map else None
            )
        except ValueError:
            content_length = None
        too_large = content_length is not None and content_length > self.max_buffer_bytes
        return not (
            "content-encoding" in hdr_map
            or not compressible
            or status < 200
            or status in (204, 304)
            or too_large
        )

    async def _finalize_body(
        self, start_msg: dict[str, Any], raw: bytes, chosen: str
    ) -> tuple[dict[str, Any], bytes]:
        headers = _append_vary_header(list(start_msg["headers"]), "Accept-Encoding")
        if len(raw) >= self.minimum_size:
            if len(raw) >= _GW_ASYNC_COMPRESS_THRESHOLD:
                compressed = await asyncio.to_thread(
                    _compress_payload,
                    raw,
                    chosen,
                    br_quality=self.quality,
                    gzip_level=self.gzip_level,
                )
            else:
                compressed = _compress_payload(
                    raw,
                    chosen,
                    br_quality=self.quality,
                    gzip_level=self.gzip_level,
                )
            if len(compressed) < len(raw):
                raw = compressed
                headers = [
                    (k, v)
                    for k, v in headers
                    if k.lower() not in (b"content-length", b"content-encoding")
                ]
                headers.append((b"content-encoding", chosen.encode("latin-1")))
                headers.append((b"content-length", str(len(raw)).encode("latin-1")))
        start_msg["headers"] = headers
        return start_msg, raw

    async def _flush_passthrough(
        self,
        send: Any,
        start_msg: dict[str, Any],
        chunks: list[bytes],
        message: dict[str, Any],
    ) -> None:
        await send(start_msg)
        for prev in chunks:
            await send({"type": "http.response.body", "body": prev, "more_body": True})
        chunks.clear()
        await send(message)

    def _negotiate_request_encoding(self, scope: Any) -> str | None:
        if scope["type"] != "http" or scope.get("method") == "HEAD":
            return None
        accept = ", ".join(
            v.decode("latin-1")
            for k, v in scope.get("headers", [])
            if k.lower() == b"accept-encoding"
        )
        return _negotiate_encoding(accept, brotli_available=brotli is not None)

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        chosen = self._negotiate_request_encoding(scope)
        if chosen is None:
            await self.app(scope, receive, send)
            return

        start_msg: dict[str, Any] | None = None
        chunks: list[bytes] = []
        buffered_bytes = 0
        passthrough = False

        async def _send(message: dict[str, Any]) -> None:
            nonlocal start_msg, passthrough, buffered_bytes
            mtype = message["type"]
            if mtype == "http.response.start":
                status = int(message.get("status", 200))
                headers = list(message.get("headers", []))
                if not self._should_compress_response(headers, status):
                    passthrough = True
                    await send(message)
                    return
                start_msg = {"type": "http.response.start", "status": status, "headers": headers}
                return

            if mtype != "http.response.body" or passthrough:
                await send(message)
                return

            chunk = message.get("body", b"")
            if chunk:
                buffered_bytes += len(chunk)
                if buffered_bytes > self.max_buffer_bytes:
                    passthrough = True
                    assert start_msg is not None
                    await self._flush_passthrough(send, start_msg, chunks, message)
                    return
                chunks.append(chunk)
            if not message.get("more_body", False):
                assert start_msg is not None
                out_msg, raw = await self._finalize_body(start_msg, b"".join(chunks), chosen)
                await send(out_msg)
                await send({"type": "http.response.body", "body": raw, "more_body": False})

        await self.app(scope, receive, _send)


app = FastAPI(title="NeuroQuant Gateway")
app.add_middleware(GatewayRateLimitMiddleware)
app.add_middleware(GatewayObservabilityMiddleware)
app.add_middleware(GatewayCompressionMiddleware, minimum_size=512, quality=4, gzip_level=6)


@app.get("/healthz")
@app.get("/health")
async def health():
    return {"status": "running"}


@app.get("/readyz")
async def readiness():
    return {"status": "ready", "component": "gateway"}


@app.get("/metrics", include_in_schema=False)
async def metrics(request: Request) -> Response:
    token = (os.getenv("METRICS_TOKEN") or "").strip()
    env = (os.getenv("ENVIRONMENT") or "development").strip().lower()
    if env == "production" and not token:
        return JSONResponse(status_code=503, content={"detail": "Metrics token not configured"})
    if token:
        auth = request.headers.get("authorization", "")
        candidate = auth[7:].strip() if auth.lower().startswith("bearer ") else request.headers.get("x-metrics-token", "").strip()
        if not candidate or not secrets.compare_digest(candidate, token):
            return JSONResponse(status_code=401, content={"detail": "Unauthorized"})
    return Response(content=_render_gateway_metrics(), media_type="text/plain; version=0.0.4")


api_v1 = APIRouter(prefix="/api/v1")


@api_v1.get("/health")
async def api_health():
    return {"status": "running", "component": "gateway"}


@api_v1.get("/ping")
async def ping():
    return {"message": "pong from gateway"}


app.include_router(api_v1)
