"""Unit tests validating P95/P99 latency histograms, recording rules, alerts, and Grafana dashboard."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
import yaml
from httpx import ASGITransport, AsyncClient

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_gateway_app():
    gw_path = REPO_ROOT / "services" / "gateway" / "app" / "main.py"
    spec = importlib.util.spec_from_file_location("nq_gateway_metrics_test", gw_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod.app


@pytest.mark.asyncio
async def test_gateway_exports_cumulative_latency_histogram_buckets() -> None:
    gw_app = _load_gateway_app()
    async with AsyncClient(transport=ASGITransport(app=gw_app), base_url="http://gateway") as client:
        assert (await client.get("/api/v1/health")).status_code == 200
        metrics_resp = await client.get("/metrics")
        assert metrics_resp.status_code == 200
        text = metrics_resp.text

    assert "# TYPE nq_gateway_request_duration_seconds histogram" in text
    assert 'nq_gateway_request_duration_seconds_bucket{method="GET",route="/api/v1/health",le="0.5"}' in text
    assert 'nq_gateway_request_duration_seconds_bucket{method="GET",route="/api/v1/health",le="+Inf"}' in text
    assert 'nq_gateway_request_duration_seconds_sum{method="GET",route="/api/v1/health"}' in text
    assert 'nq_gateway_request_duration_seconds_count{method="GET",route="/api/v1/health"}' in text
    assert "nq_gateway_requests_in_flight" in text


def test_prometheus_recording_rules_and_alerts_are_valid() -> None:
    rec = yaml.safe_load((REPO_ROOT / "infrastructure/prometheus/recording_rules.yml").read_text("utf-8"))
    alerts = yaml.safe_load((REPO_ROOT / "infrastructure/prometheus/alerts.yml").read_text("utf-8"))
    prom = yaml.safe_load((REPO_ROOT / "infrastructure/prometheus/prometheus.yml").read_text("utf-8"))

    assert "/etc/prometheus/recording_rules.yml" in prom["rule_files"]
    assert "/etc/prometheus/alerts.yml" in prom["rule_files"]

    rec_names = [r["record"] for g in rec["groups"] for r in g["rules"]]
    assert len(rec_names) == len(set(rec_names)), "duplicate recording rule names"
    for expected in (
        "nq:api_latency_p50:5m",
        "nq:api_latency_p95:5m",
        "nq:api_latency_p99:5m",
        "nq:gateway_latency_p95:5m",
        "nq:gateway_latency_p99:5m",
        "nq:provider_latency_p95:5m",
        "nq:api_error_rate_5xx:5m",
        "nq:gateway_error_rate_5xx:5m",
    ):
        assert expected in rec_names

    alert_names = [r["alert"] for g in alerts["groups"] for r in g["rules"]]
    assert len(alert_names) == len(set(alert_names)), "duplicate alert names"
    for expected in (
        "ElevatedHttp5xxErrorRate",
        "HighHttp5xxErrorRate",
        "HighApiLatencyP95",
        "CriticalApiLatencyP95",
        "HighApiLatencyP99",
        "CriticalApiLatencyP99",
        "HighGatewayLatencyP95",
        "HighGatewayLatencyP99",
        "ApiSaturationInFlight",
        "GatewaySaturationInFlight",
        "DlqBacklogSaturation",
        "WebSocketSaturation",
        "BackgroundTaskSaturation",
        "HighProviderLatencyP95",
        "ElevatedProviderErrorRate",
    ):
        assert expected in alert_names


def test_grafana_slo_dashboard_covers_all_golden_signals() -> None:
    dash = json.loads(
        (REPO_ROOT / "infrastructure/grafana/dashboards/neuroquant-slo-latency.json").read_text("utf-8")
    )
    assert dash["uid"] == "neuroquant-slo-latency"
    exprs = " ".join(
        target.get("expr", "")
        for panel in dash["panels"]
        for target in panel.get("targets", [])
    )
    for required in (
        "nq:api_latency_p95:5m",
        "nq:api_latency_p99:5m",
        "nq:api_error_rate_5xx:5m",
        "nq_http_requests_in_flight",
        "nq:gateway_latency_p95:5m",
        "nq:gateway_latency_p99:5m",
        "nq_gateway_requests_in_flight",
        "nq:provider_latency_p95:5m",
        "nq_dlq_depth",
        "nq_ws_active_connections",
        "nq_background_tasks_active",
        "nq_cache_hit_ratio",
    ):
        assert required in exprs, f"Grafana dashboard missing query for {required}"

    by_id = {p["id"]: p for p in dash["panels"]}
    for panel_id in (4, 8, 11):
        overrides = by_id[panel_id]["fieldConfig"].get("overrides", [])
        assert overrides, f"Panel {panel_id} must separate mixed units with axis overrides"
