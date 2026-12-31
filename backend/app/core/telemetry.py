"""OpenTelemetry & W3C Trace Context instrumentation for NeuroQuant.

Provides end-to-end distributed tracing across:
- Incoming HTTP requests (FastAPI middleware + optional ``FastAPIInstrumentor``)
- Database operations (SQLAlchemy engine events + optional ``SQLAlchemyInstrumentor``)
- Redis cache operations (context-manager spans + optional ``RedisInstrumentor``)
- Outbound HTTP calls (``httpx`` event hook injecting W3C ``traceparent``)
- Celery tasks (signal hooks propagating ``traceparent`` via message headers)
- Managed background workers (explicit spans in ``background.py`` / evaluators)

Works in two modes seamlessly:
1. **Full OTel SDK mode** (when optional ``neuroquant-backend[otel]`` packages
   are installed and ``OTEL_ENABLED=true`` or ``OTEL_EXPORTER_OTLP_ENDPOINT``
   is configured): exports spans via OTLP/gRPC (or console) and enables native
   OpenTelemetry auto-instrumentors.
2. **Built-in W3C Trace Context mode** (zero external dependencies, always on):
   parses/generates valid W3C ``traceparent`` headers, propagates
   ``trace_id`` / ``span_id`` via ``ContextVar``s into structured JSON logs,
   records bounded in-memory finished spans for diagnostics/tests, and passes
   trace headers across HTTP and Celery boundaries.
"""

from __future__ import annotations

import os
import re
import secrets
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from app.core.logging import get_logger

logger = get_logger(__name__)

# W3C Trace Context format: version-trace_id-parent_id-trace_flags
_TRACEPARENT_RE = re.compile(
    r"^([0-9a-f]{2})-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$"
)
_INVALID_TRACE_ID = "0" * 32
_INVALID_SPAN_ID = "0" * 16

trace_id_var: ContextVar[str] = ContextVar("otel_trace_id", default="")
span_id_var: ContextVar[str] = ContextVar("otel_span_id", default="")
parent_span_id_var: ContextVar[str] = ContextVar("otel_parent_span_id", default="")
trace_flags_var: ContextVar[str] = ContextVar("otel_trace_flags", default="01")

_MAX_RECENT_SPANS = 200
_recent_spans: deque[dict[str, Any]] = deque(maxlen=_MAX_RECENT_SPANS)
_otel_initialized = False
_otel_sdk_active = False
_sql_instrumented_engines: set[int] = set()
_celery_signals_connected = False


@dataclass(slots=True)
class TraceContext:
    """Parsed W3C Trace Context."""

    version: str
    trace_id: str
    span_id: str
    trace_flags: str = "01"

    def to_header(self) -> str:
        return f"{self.version}-{self.trace_id}-{self.span_id}-{self.trace_flags}"


@dataclass(slots=True)
class LightweightSpan:
    """Dependency-free span object supporting attributes, exceptions, and timing."""

    name: str
    kind: str
    trace_id: str
    span_id: str
    parent_span_id: str
    start_time_ns: int = field(default_factory=time.time_ns)
    end_time_ns: int = 0
    status: str = "OK"
    attributes: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)
    _sdk_span: Any = None

    def set_attribute(self, key: str, value: Any) -> None:
        safe_val = _scrub_attr_value(key, value)
        self.attributes[key] = safe_val
        if self._sdk_span is not None:
            try:
                self._sdk_span.set_attribute(key, safe_val)
            except Exception:
                pass

    def record_exception(self, exc: BaseException) -> None:
        self.status = "ERROR"
        self.events.append(
            {
                "name": "exception",
                "type": type(exc).__name__,
                "message": str(exc)[:240],
                "time_ns": time.time_ns(),
            }
        )
        if self._sdk_span is not None:
            try:
                self._sdk_span.record_exception(exc)
            except Exception:
                pass

    def set_status_error(self, description: str = "") -> None:
        self.status = "ERROR"
        if description:
            self.attributes["error.message"] = description[:240]
        if self._sdk_span is not None:
            try:
                from opentelemetry.trace import Status, StatusCode  # type: ignore[import-not-found]

                self._sdk_span.set_status(Status(StatusCode.ERROR, description[:240]))
            except Exception:
                pass


_BLOCKED_ATTR_PARTS = ("password", "secret", "token", "authorization", "cookie", "email", "otp")


def _scrub_attr_value(key: str, value: Any) -> Any:
    k_low = key.lower()
    if any(part in k_low for part in _BLOCKED_ATTR_PARTS):
        return "[REDACTED]"
    if isinstance(value, str):
        return value[:240]
    if isinstance(value, (int, float, bool)):
        return value
    return str(value)[:240]


def new_trace_id() -> str:
    return secrets.token_hex(16)


def new_span_id() -> str:
    return secrets.token_hex(8)


def parse_traceparent(header: str | None) -> TraceContext | None:
    """Parse and validate a W3C ``traceparent`` header; return None if invalid."""
    if not header:
        return None
    match = _TRACEPARENT_RE.match(header.strip().lower())
    if not match:
        return None
    version, trace_id, span_id, flags = match.groups()
    if version == "ff" or trace_id == _INVALID_TRACE_ID or span_id == _INVALID_SPAN_ID:
        return None
    return TraceContext(version=version, trace_id=trace_id, span_id=span_id, trace_flags=flags)


def format_traceparent(
    trace_id: str | None = None,
    span_id: str | None = None,
    trace_flags: str | None = None,
) -> str:
    """Build a valid W3C ``traceparent`` header from active or explicit context."""
    tid = trace_id or trace_id_var.get() or new_trace_id()
    sid = span_id or span_id_var.get() or new_span_id()
    flags = trace_flags or trace_flags_var.get() or "01"
    return f"00-{tid}-{sid}-{flags}"


def get_active_trace_context() -> dict[str, str]:
    """Return active ``trace_id`` / ``span_id`` strings (empty when outside a span)."""
    return {
        "trace_id": trace_id_var.get(),
        "span_id": span_id_var.get(),
        "parent_span_id": parent_span_id_var.get(),
    }


def inject_trace_headers(headers: dict[str, str] | None = None) -> dict[str, str]:
    """Inject W3C ``traceparent`` into an outbound header mapping."""
    out = dict(headers) if headers is not None else {}
    existing = next((k for k in out if k.lower() == "traceparent"), None)
    if existing is None:
        out["traceparent"] = format_traceparent()
    return out


def get_recent_spans() -> list[dict[str, Any]]:
    """Return bounded list of recently completed spans (diagnostics / tests)."""
    return list(_recent_spans)


def clear_recent_spans() -> None:
    """Clear the bounded in-memory span buffer."""
    _recent_spans.clear()


def _get_sdk_tracer() -> Any:
    if not _otel_sdk_active:
        return None
    try:
        from opentelemetry import trace  # type: ignore[import-not-found]

        return trace.get_tracer("neuroquant")
    except Exception:
        return None


@contextmanager
def start_span(
    name: str,
    *,
    kind: str = "internal",
    attributes: dict[str, Any] | None = None,
    parent_traceparent: str | None = None,
) -> Iterator[LightweightSpan]:
    """Start a traced span linked to active context or an incoming ``traceparent``."""
    parsed = parse_traceparent(parent_traceparent)
    if parsed is not None:
        trace_id = parsed.trace_id
        parent_id = parsed.span_id
        flags = parsed.trace_flags
    else:
        trace_id = trace_id_var.get() or new_trace_id()
        parent_id = span_id_var.get()
        flags = trace_flags_var.get() or "01"

    span_id = new_span_id()
    tok_tid = trace_id_var.set(trace_id)
    tok_sid = span_id_var.set(span_id)
    tok_pid = parent_span_id_var.set(parent_id)
    tok_flg = trace_flags_var.set(flags)

    sdk_tracer = _get_sdk_tracer()
    sdk_cm = None
    sdk_span = None
    if sdk_tracer is not None:
        try:
            sdk_cm = sdk_tracer.start_as_current_span(name)
            sdk_span = sdk_cm.__enter__()
        except Exception:
            sdk_cm = None
            sdk_span = None

    span = LightweightSpan(
        name=name,
        kind=kind,
        trace_id=trace_id,
        span_id=span_id,
        parent_span_id=parent_id,
        _sdk_span=sdk_span,
    )
    if attributes:
        for k, v in attributes.items():
            span.set_attribute(k, v)

    try:
        yield span
    except BaseException as exc:
        span.record_exception(exc)
        span.set_status_error(str(exc))
        raise
    finally:
        span.end_time_ns = time.time_ns()
        duration_ms = round(max(0, span.end_time_ns - span.start_time_ns) / 1_000_000, 3)
        _recent_spans.append(
            {
                "name": span.name,
                "kind": span.kind,
                "trace_id": span.trace_id,
                "span_id": span.span_id,
                "parent_span_id": span.parent_span_id,
                "duration_ms": duration_ms,
                "status": span.status,
                "attributes": dict(span.attributes),
                "events": list(span.events),
            }
        )
        if sdk_cm is not None:
            try:
                sdk_cm.__exit__(None, None, None)
            except Exception:
                pass
        trace_flags_var.reset(tok_flg)
        parent_span_id_var.reset(tok_pid)
        span_id_var.reset(tok_sid)
        trace_id_var.reset(tok_tid)


def instrument_sqlalchemy_engine(engine: Any) -> bool:
    """Attach lightweight SQL query tracing listeners to a SQLAlchemy engine."""
    sync_engine = getattr(engine, "sync_engine", engine)
    engine_id = id(sync_engine)
    if engine_id in _sql_instrumented_engines:
        return True

    try:
        from sqlalchemy import event

        @event.listens_for(sync_engine, "before_cursor_execute")
        def _before_cursor_execute(
            conn: Any,
            cursor: Any,
            statement: str,
            parameters: Any,
            context: Any,
            executemany: bool,
        ) -> None:
            _ = (conn, cursor, parameters, executemany)
            context._nq_span_start_ns = time.time_ns()
            op = statement.strip().split(None, 1)[0].upper() if statement else "SQL"
            context._nq_db_op = op[:24]

        @event.listens_for(sync_engine, "after_cursor_execute")
        def _after_cursor_execute(
            conn: Any,
            cursor: Any,
            statement: str,
            parameters: Any,
            context: Any,
            executemany: bool,
        ) -> None:
            _ = (conn, cursor, statement, parameters, executemany)
            start_ns = getattr(context, "_nq_span_start_ns", None)
            if start_ns is None:
                return
            op = getattr(context, "_nq_db_op", "SQL")
            end_ns = time.time_ns()
            dialect = getattr(sync_engine.dialect, "name", "sql")
            _recent_spans.append(
                {
                    "name": f"db.{op.lower()}",
                    "kind": "client",
                    "trace_id": trace_id_var.get() or "",
                    "span_id": new_span_id(),
                    "parent_span_id": span_id_var.get(),
                    "duration_ms": round(max(0, end_ns - start_ns) / 1_000_000, 3),
                    "status": "OK",
                    "attributes": {
                        "db.system": dialect,
                        "db.operation": op,
                    },
                    "events": [],
                }
            )

        _sql_instrumented_engines.add(engine_id)
    except Exception as exc:
        logger.debug("sqlalchemy_trace_listener_skipped", error=str(exc))
        return False

    if _otel_sdk_active:
        try:
            from opentelemetry.instrumentation.sqlalchemy import (  # type: ignore[import-not-found]
                SQLAlchemyInstrumentor,
            )

            SQLAlchemyInstrumentor().instrument(engine=sync_engine)
        except ImportError:
            pass
        except Exception as exc:
            logger.debug("sqlalchemy_otel_instrumentor_skipped", error=str(exc))
    return True


async def httpx_inject_trace_headers(request: Any) -> None:
    """``httpx`` async request hook injecting W3C ``traceparent`` on outbound calls."""
    if "traceparent" not in request.headers:
        request.headers["traceparent"] = format_traceparent()


def connect_celery_tracing() -> bool:
    """Connect Celery signals to propagate W3C ``traceparent`` across workers."""
    global _celery_signals_connected
    if _celery_signals_connected:
        return True
    try:
        from celery import signals

        _task_tokens: dict[str, tuple[Any, Any, Any, Any]] = {}

        @signals.before_task_publish.connect
        def _before_publish(headers: dict[str, Any] | None = None, **kwargs: Any) -> None:
            _ = kwargs
            if isinstance(headers, dict) and "traceparent" not in headers:
                headers["traceparent"] = format_traceparent()

        @signals.task_prerun.connect
        def _task_prerun(task_id: str | None = None, task: Any = None, **kwargs: Any) -> None:
            _ = kwargs
            req = getattr(task, "request", None)
            incoming = None
            if req is not None:
                headers = getattr(req, "headers", None) or {}
                if isinstance(headers, dict):
                    incoming = headers.get("traceparent")
                if not incoming:
                    incoming = getattr(req, "traceparent", None)
            parsed = parse_traceparent(incoming)
            tid = parsed.trace_id if parsed else (trace_id_var.get() or new_trace_id())
            pid = parsed.span_id if parsed else span_id_var.get()
            flg = parsed.trace_flags if parsed else "01"
            sid = new_span_id()
            if task_id:
                _task_tokens[task_id] = (
                    trace_id_var.set(tid),
                    span_id_var.set(sid),
                    parent_span_id_var.set(pid),
                    trace_flags_var.set(flg),
                )

        @signals.task_postrun.connect
        def _task_postrun(
            task_id: str | None = None,
            task: Any = None,
            state: str | None = None,
            **kwargs: Any,
        ) -> None:
            _ = kwargs
            task_name = getattr(task, "name", "celery.task")
            _recent_spans.append(
                {
                    "name": f"celery.{task_name}",
                    "kind": "consumer",
                    "trace_id": trace_id_var.get(),
                    "span_id": span_id_var.get(),
                    "parent_span_id": parent_span_id_var.get(),
                    "duration_ms": 0.0,
                    "status": "ERROR" if state == "FAILURE" else "OK",
                    "attributes": {"messaging.system": "celery", "celery.task": task_name},
                    "events": [],
                }
            )
            tokens = _task_tokens.pop(task_id or "", None)
            if tokens is not None:
                t_tid, t_sid, t_pid, t_flg = tokens
                trace_id_var.reset(t_tid)
                span_id_var.reset(t_sid)
                parent_span_id_var.reset(t_pid)
                trace_flags_var.reset(t_flg)

        _celery_signals_connected = True
        return True
    except Exception as exc:
        logger.debug("celery_trace_signals_skipped", error=str(exc))
        return False


def init_telemetry(
    *,
    service_name: str = "neuroquant-api",
    environment: str = "development",
    otlp_endpoint: str = "",
    sample_ratio: float = 0.1,
    enabled: bool = False,
    app: Any = None,
) -> dict[str, Any]:
    """Initialize OpenTelemetry SDK when installed and enabled; safe no-op otherwise."""
    global _otel_initialized, _otel_sdk_active
    endpoint = (otlp_endpoint or os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")).strip()
    should_enable_sdk = bool(enabled or endpoint)

    if app is not None:
        try:
            from app.database.connection import engine, read_engine

            instrument_sqlalchemy_engine(engine)
            if read_engine is not engine:
                instrument_sqlalchemy_engine(read_engine)
        except Exception:
            pass
        connect_celery_tracing()

    if _otel_initialized or not should_enable_sdk:
        return {
            "sdk_active": _otel_sdk_active,
            "w3c_context_active": True,
            "service_name": service_name,
        }

    try:
        from opentelemetry import trace  # type: ignore[import-not-found]
        from opentelemetry.sdk.resources import Resource  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace import TracerProvider  # type: ignore[import-not-found]
        from opentelemetry.sdk.trace.export import (  # type: ignore[import-not-found]
            BatchSpanProcessor,
            ConsoleSpanExporter,
        )
        from opentelemetry.sdk.trace.sampling import (  # type: ignore[import-not-found]
            TraceIdRatioBased,
        )

        resource = Resource.create(
            {
                "service.name": service_name,
                "deployment.environment": environment,
            }
        )
        provider = TracerProvider(
            resource=resource,
            sampler=TraceIdRatioBased(max(0.0, min(1.0, sample_ratio))),
        )
        if endpoint:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import (  # type: ignore[import-not-found]
                OTLPSpanExporter,
            )

            provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        elif os.getenv("OTEL_CONSOLE_EXPORTER", "").lower() in {"1", "true", "yes"}:
            provider.add_span_processor(BatchSpanProcessor(ConsoleSpanExporter()))

        trace.set_tracer_provider(provider)
        _otel_sdk_active = True

        if app is not None:
            try:
                from opentelemetry.instrumentation.fastapi import (  # type: ignore[import-not-found]
                    FastAPIInstrumentor,
                )

                FastAPIInstrumentor.instrument_app(app)
            except ImportError:
                pass
        try:
            from opentelemetry.instrumentation.redis import (  # type: ignore[import-not-found]
                RedisInstrumentor,
            )

            RedisInstrumentor().instrument()
        except ImportError:
            pass
        try:
            from opentelemetry.instrumentation.httpx import (  # type: ignore[import-not-found]
                HTTPXClientInstrumentor,
            )

            HTTPXClientInstrumentor().instrument()
        except ImportError:
            pass
        try:
            from opentelemetry.instrumentation.celery import (  # type: ignore[import-not-found]
                CeleryInstrumentor,
            )

            CeleryInstrumentor().instrument()
        except ImportError:
            pass

        logger.info(
            "otel_sdk_initialized",
            service_name=service_name,
            environment=environment,
            otlp_configured=bool(endpoint),
        )
    except ImportError:
        logger.info(
            "otel_sdk_not_installed_using_w3c_context",
            service_name=service_name,
        )
    except Exception as exc:
        logger.warning("otel_sdk_init_failed", error=str(exc))

    _otel_initialized = True
    return {
        "sdk_active": _otel_sdk_active,
        "w3c_context_active": True,
        "service_name": service_name,
    }


def get_telemetry_status() -> dict[str, Any]:
    """Return telemetry runtime diagnostics for /health."""
    return {
        "w3c_context_active": True,
        "sdk_active": _otel_sdk_active,
        "sql_engines_instrumented": len(_sql_instrumented_engines),
        "celery_signals_connected": _celery_signals_connected,
        "buffered_spans": len(_recent_spans),
    }
