"""Prometheus metrics registry and HTTP instrumentation middleware.

All labels are bounded (matched FastAPI route templates rather than raw URLs)
so metric cardinality stays constant under arbitrary path parameters.
"""

from __future__ import annotations

import hmac
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from fastapi import Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from prometheus_client import multiprocess as _prom_multiprocess
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

# Use a dedicated registry so repeated create_app() calls in tests never fail
# with "Duplicated timeseries in CollectorRegistry".
METRICS_REGISTRY = CollectorRegistry(auto_describe=True)

HTTP_REQUESTS_TOTAL = Counter(
    "nq_http_requests_total",
    "Total HTTP requests handled by the API.",
    ["method", "route", "status_code"],
    registry=METRICS_REGISTRY,
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "nq_http_request_duration_seconds",
    "HTTP request latency in seconds.",
    ["method", "route"],
    buckets=(0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 1.5, 2.5, 5.0, 10.0, 30.0),
    registry=METRICS_REGISTRY,
)

HTTP_REQUESTS_IN_FLIGHT = Gauge(
    "nq_http_requests_in_flight",
    "Number of HTTP requests currently being processed.",
    multiprocess_mode="livesum",
    registry=METRICS_REGISTRY,
)

RATE_LIMIT_EXCEEDED_TOTAL = Counter(
    "nq_rate_limit_exceeded_total",
    "Total requests rejected by rate limiting.",
    ["scope"],
    registry=METRICS_REGISTRY,
)

PROVIDER_REQUESTS_TOTAL = Counter(
    "nq_provider_requests_total",
    "Total upstream market data provider calls by outcome.",
    ["provider", "operation", "outcome"],
    registry=METRICS_REGISTRY,
)

PROVIDER_DURATION_SECONDS = Histogram(
    "nq_provider_duration_seconds",
    "Upstream market data provider latency in seconds.",
    ["provider", "operation"],
    buckets=(0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 20.0),
    registry=METRICS_REGISTRY,
)

CIRCUIT_BREAKER_STATE = Gauge(
    "nq_circuit_breaker_state",
    "Circuit breaker state (0=closed, 1=open, 2=half_open).",
    ["name"],
    multiprocess_mode="livemax",
    registry=METRICS_REGISTRY,
)

CIRCUIT_BREAKER_TRANSITIONS_TOTAL = Counter(
    "nq_circuit_breaker_transitions_total",
    "Total circuit breaker state transitions.",
    ["name", "to_state"],
    registry=METRICS_REGISTRY,
)

CIRCUIT_BREAKER_REJECTIONS_TOTAL = Counter(
    "nq_circuit_breaker_rejections_total",
    "Total outbound calls short-circuited by an open circuit breaker.",
    ["name"],
    registry=METRICS_REGISTRY,
)

BACKGROUND_TASKS_ACTIVE = Gauge(
    "nq_background_tasks_active",
    "Number of active managed background tasks.",
    multiprocess_mode="livesum",
    registry=METRICS_REGISTRY,
)

BACKGROUND_TASK_FAILURES_TOTAL = Counter(
    "nq_background_task_failures_total",
    "Total failures in managed background tasks.",
    ["task"],
    registry=METRICS_REGISTRY,
)

BACKGROUND_TASK_RESTARTS_TOTAL = Counter(
    "nq_background_task_restarts_total",
    "Total automatic restarts of supervised background tasks.",
    ["task"],
    registry=METRICS_REGISTRY,
)

CACHE_OPERATIONS_TOTAL = Gauge(
    "nq_cache_operations_total",
    "In-process cache operation counters by type.",
    ["operation"],
    multiprocess_mode="livesum",
    registry=METRICS_REGISTRY,
)

CACHE_HIT_RATIO = Gauge(
    "nq_cache_hit_ratio",
    "Current in-process cache hit ratio (0..1).",
    multiprocess_mode="livemostrecent",
    registry=METRICS_REGISTRY,
)

WS_ACTIVE_CONNECTIONS = Gauge(
    "nq_ws_active_connections",
    "Active WebSocket connections managed by this instance.",
    multiprocess_mode="livesum",
    registry=METRICS_REGISTRY,
)

KILL_SWITCH_ACTIVE = Gauge(
    "nq_kill_switch_active",
    "Whether the emergency trading kill switch is engaged (1=active, 0=inactive).",
    multiprocess_mode="livemax",
    registry=METRICS_REGISTRY,
)

REDIS_RECONNECTS_TOTAL = Counter(
    "nq_redis_reconnects_total",
    "Total Redis reconnection attempts by outcome.",
    ["outcome"],
    registry=METRICS_REGISTRY,
)

DLQ_PUSHES_TOTAL = Counter(
    "nq_dlq_pushes_total",
    "Total background jobs moved to the dead-letter queue.",
    ["queue", "task"],
    registry=METRICS_REGISTRY,
)

DLQ_DEPTH = Gauge(
    "nq_dlq_depth",
    "Current approximate depth of the global dead-letter queue.",
    multiprocess_mode="livemostrecent",
    registry=METRICS_REGISTRY,
)

IDEMPOTENCY_EVENTS_TOTAL = Counter(
    "nq_idempotency_events_total",
    "Idempotency key outcomes (claimed, replay, conflict_409, mismatch_422, aborted).",
    ["outcome"],
    registry=METRICS_REGISTRY,
)

_STATE_VALUES: dict[str, int] = {"closed": 0, "open": 1, "half_open": 2}


def set_circuit_breaker_metric(name: str, state: str, *, transitioned: bool = False) -> None:
    """Update circuit breaker state gauge and optionally increment transition counter."""
    CIRCUIT_BREAKER_STATE.labels(name=name).set(_STATE_VALUES.get(state, -1))
    if transitioned:
        CIRCUIT_BREAKER_TRANSITIONS_TOTAL.labels(name=name, to_state=state).inc()


def record_circuit_breaker_rejection(name: str) -> None:
    """Increment short-circuit rejection counter for an open circuit breaker."""
    CIRCUIT_BREAKER_REJECTIONS_TOTAL.labels(name=name).inc()


def record_dlq_push(queue: str, task_name: str) -> None:
    """Increment DLQ push counter with bounded queue/task labels."""
    DLQ_PUSHES_TOTAL.labels(queue=(queue or "default")[:64], task=(task_name or "unknown")[:128]).inc()


def set_dlq_depth(depth: int) -> None:
    """Set the approximate global DLQ depth gauge."""
    DLQ_DEPTH.set(float(max(0, depth)))


def record_idempotency_event(outcome: str) -> None:
    """Increment idempotency outcome counter."""
    IDEMPOTENCY_EVENTS_TOTAL.labels(outcome=outcome).inc()


def record_provider_call(provider: str, operation: str, outcome: str, duration_s: float) -> None:
    """Record outcome and latency of an upstream market-data provider call."""
    PROVIDER_REQUESTS_TOTAL.labels(
        provider=provider, operation=operation, outcome=outcome
    ).inc()
    PROVIDER_DURATION_SECONDS.labels(provider=provider, operation=operation).observe(
        max(0.0, duration_s)
    )


def _sync_live_gauges() -> None:
    """Refresh pull-based gauges from live in-process subsystems before scrape."""
    try:
        from app.core.cache import get_cache_stats

        stats = get_cache_stats()
        for op in ("hits", "misses", "sets", "skipped", "errors", "invalidations", "coalesced"):
            CACHE_OPERATIONS_TOTAL.labels(operation=op).set(float(stats.get(op, 0)))
        hit_rate = stats.get("hit_rate")
        CACHE_HIT_RATIO.set(float(hit_rate) if hit_rate is not None else 0.0)
    except Exception:
        pass

    try:
        from app.core.background import active_task_count

        BACKGROUND_TASKS_ACTIVE.set(float(active_task_count()))
    except Exception:
        pass

    try:
        from app.core.websocket_manager import ws_manager

        WS_ACTIVE_CONNECTIONS.set(float(len(ws_manager._subscriptions)))
    except Exception:
        pass

    try:
        from app.core.safety import is_kill_switch_active_cached

        KILL_SWITCH_ACTIVE.set(1.0 if is_kill_switch_active_cached() else 0.0)
    except Exception:
        pass


def _multiprocess_dir() -> str | None:
    """Return configured PROMETHEUS_MULTIPROC_DIR when it exists as a directory."""
    raw = os.getenv("PROMETHEUS_MULTIPROC_DIR", "").strip()
    if raw and Path(raw).is_dir():
        return raw
    return None


def mark_process_dead(pid: int | None = None) -> None:
    """Remove this worker PID's Prometheus multiprocess gauge shards on shutdown."""
    if _multiprocess_dir() is None:
        return
    try:
        _prom_multiprocess.mark_process_dead(pid if pid is not None else os.getpid())  # type: ignore[no-untyped-call]
    except Exception:
        pass


def render_metrics() -> bytes:
    """Refresh gauges and serialize the Prometheus exposition format payload.

    When ``PROMETHEUS_MULTIPROC_DIR`` is configured (e.g. multi-worker Uvicorn
    or Gunicorn), aggregates counters/histograms/gauges across all worker PIDs.
    """
    _sync_live_gauges()
    if _multiprocess_dir() is not None:
        mp_registry = CollectorRegistry(auto_describe=True)
        _prom_multiprocess.MultiProcessCollector(mp_registry)  # type: ignore[no-untyped-call]
        return bytes(generate_latest(mp_registry))
    return bytes(generate_latest(METRICS_REGISTRY))


def verify_metrics_token(
    request: Request,
    configured_token: str,
    *,
    fail_closed: bool = False,
) -> bool:
    """Constant-time check for Bearer/header token protecting ``/metrics``.

    When ``fail_closed=True`` (production), an unset or blank token is rejected
    so ``/metrics`` can never be scraped unauthenticated by accident.
    """
    token = (configured_token or "").strip()
    if not token:
        return not fail_closed
    auth = request.headers.get("authorization", "")
    candidate = ""
    if auth.lower().startswith("bearer "):
        candidate = auth[7:].strip()
    if not candidate:
        candidate = request.headers.get("x-metrics-token", "").strip()
    if not candidate:
        return False
    return hmac.compare_digest(candidate, token)


def metrics_response(
    request: Request,
    *,
    enabled: bool,
    token: str = "",
    fail_closed: bool = False,
) -> Response:
    """Return Prometheus scrape payload, or 404/503/401 when disabled/misconfigured/unauthorized."""
    if not enabled:
        return JSONResponse(status_code=404, content={"detail": "Metrics endpoint disabled."})
    if fail_closed and not (token or "").strip():
        return JSONResponse(
            status_code=503,
            content={"detail": "METRICS_TOKEN is required in production (fail closed)."},
        )
    if not verify_metrics_token(request, token, fail_closed=fail_closed):
        return JSONResponse(status_code=401, content={"detail": "Unauthorized."})
    return Response(content=render_metrics(), media_type=CONTENT_TYPE_LATEST)


def _route_label(request: Request) -> str:
    """Return the matched route template to prevent high-cardinality labels."""
    route = request.scope.get("route")
    path = getattr(route, "path", None)
    if isinstance(path, str) and path:
        return path
    return "unmatched"


class PrometheusMetricsMiddleware(BaseHTTPMiddleware):
    """Collect HTTP request count, latency histogram, and in-flight gauge."""

    def __init__(self, app: Any, *, enabled: bool = True) -> None:
        super().__init__(app)
        self._enabled = enabled

    async def dispatch(self, request: Request, call_next: Callable[..., Any]) -> Response:
        if not self._enabled or request.url.path == "/metrics":
            passthrough: Response = await call_next(request)
            return passthrough

        method = request.method.upper()
        start = time.perf_counter()
        HTTP_REQUESTS_IN_FLIGHT.inc()
        status_code = 500
        try:
            response: Response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            duration = max(0.0, time.perf_counter() - start)
            route = _route_label(request)
            HTTP_REQUESTS_IN_FLIGHT.dec()
            HTTP_REQUESTS_TOTAL.labels(
                method=method, route=route, status_code=str(status_code)
            ).inc()
            HTTP_REQUEST_DURATION_SECONDS.labels(method=method, route=route).observe(duration)
