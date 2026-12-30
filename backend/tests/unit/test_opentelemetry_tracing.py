"""Unit tests for OpenTelemetry / W3C Trace Context tracing across API, DB, HTTP, workers, and logs."""

from __future__ import annotations

import json
import logging

import httpx
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text

from app.core.background import spawn_supervised
from app.core.cache import CacheService
from app.core.request_id_middleware import RequestIDMiddleware
from app.core.structured_logging import ContextFilter, ProdJsonFormatter
from app.core.telemetry import (
    clear_recent_spans,
    format_traceparent,
    get_active_trace_context,
    get_recent_spans,
    get_telemetry_status,
    httpx_inject_trace_headers,
    init_telemetry,
    instrument_sqlalchemy_engine,
    parse_traceparent,
    start_span,
)
from app.database.redis_client import InMemoryCache


def test_parse_and_format_w3c_traceparent() -> None:
    raw = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    parsed = parse_traceparent(raw)
    assert parsed is not None
    assert parsed.trace_id == "4bf92f3577b34da6a3ce929d0e0e4736"
    assert parsed.span_id == "00f067aa0ba902b7"
    assert parsed.to_header() == raw

    assert parse_traceparent("invalid") is None
    assert parse_traceparent("00-" + "0" * 32 + "-00f067aa0ba902b7-01") is None
    assert parse_traceparent("00-4bf92f3577b34da6a3ce929d0e0e4736-" + "0" * 16 + "-01") is None
    assert parse_traceparent("ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01") is None

    generated = format_traceparent()
    assert parse_traceparent(generated) is not None


def test_nested_spans_scrub_attributes_and_correlate_json_logs() -> None:
    clear_recent_spans()
    incoming = "00-11112222333344445555666677778888-aaaabbbbccccdddd-01"
    with start_span("parent", parent_traceparent=incoming, attributes={"user.email": "a@b.com"}) as parent:
        assert parent.trace_id == "11112222333344445555666677778888"
        assert parent.parent_span_id == "aaaabbbbccccdddd"
        assert parent.attributes["user.email"] == "[REDACTED]"

        record = logging.LogRecord("app.trace", logging.INFO, __file__, 1, "inside span", (), None)
        ContextFilter().filter(record)
        parsed_log = json.loads(
            ProdJsonFormatter(fmt="%(timestamp)s %(level)s %(name)s %(message)s", timestamp=True).format(
                record
            )
        )
        assert parsed_log["trace_id"] == parent.trace_id
        assert parsed_log["span_id"] == parent.span_id

        with start_span("child") as child:
            assert child.trace_id == parent.trace_id
            assert child.parent_span_id == parent.span_id

    # Context vars reset cleanly outside spans
    assert get_active_trace_context()["trace_id"] == ""
    spans = get_recent_spans()
    assert [s["name"] for s in spans] == ["child", "parent"]


@pytest.mark.asyncio
async def test_fastapi_db_cache_and_httpx_propagate_trace_end_to_end() -> None:
    clear_recent_spans()
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)

    engine = create_engine("sqlite:///:memory:")
    assert instrument_sqlalchemy_engine(engine) is True
    cache = CacheService(client_factory=lambda: _async_val(InMemoryCache()))

    async def _async_val(v):
        return v

    @app.get("/trace-test")
    async def trace_test():
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
        await cache.get("nq:v1:test:key")
        req = httpx.Request("GET", "https://upstream.example/quote")
        await httpx_inject_trace_headers(req)
        return {"outbound_traceparent": req.headers["traceparent"]}

    incoming = "00-abcdef0123456789abcdef0123456789-0123456789abcdef-01"
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/trace-test", headers={"traceparent": incoming})

    assert resp.status_code == 200
    resp_tp = parse_traceparent(resp.headers["traceparent"])
    out_tp = parse_traceparent(resp.json()["outbound_traceparent"])
    assert resp_tp is not None and resp_tp.trace_id == "abcdef0123456789abcdef0123456789"
    assert out_tp is not None and out_tp.trace_id == "abcdef0123456789abcdef0123456789"
    assert out_tp.span_id == resp_tp.span_id

    span_names = [s["name"] for s in get_recent_spans()]
    assert "db.select" in span_names
    assert "cache.get" in span_names
    assert "http.get" in span_names
    for span in get_recent_spans():
        if span["name"] in {"db.select", "cache.get", "http.get"}:
            assert span["trace_id"] == "abcdef0123456789abcdef0123456789"


@pytest.mark.asyncio
async def test_supervised_worker_emits_span() -> None:
    clear_recent_spans()

    async def _job() -> None:
        return None

    task = spawn_supervised("trace-worker-job", _job, max_restarts=1)
    await task
    names = [s["name"] for s in get_recent_spans()]
    assert "worker.trace-worker-job" in names


def test_init_telemetry_and_status_safe_without_otel_sdk() -> None:
    res = init_telemetry(service_name="neuroquant-test", enabled=False)
    assert res["w3c_context_active"] is True
    status = get_telemetry_status()
    assert status["w3c_context_active"] is True
    assert "buffered_spans" in status


def test_celery_app_connects_tracing_on_import() -> None:
    import app.core.celery_app  # noqa: F401
    import app.core.telemetry as telemetry

    assert telemetry._celery_signals_connected is True
