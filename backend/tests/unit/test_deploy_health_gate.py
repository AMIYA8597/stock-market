"""Unit tests for scripts/deploy_health_gate.py post-deploy error-budget monitoring."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_gate():
    script_path = REPO_ROOT / "scripts" / "deploy_health_gate.py"
    spec = importlib.util.spec_from_file_location("deploy_health_gate_mod", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


gate = _load_gate()


def test_parse_http_metrics_counts_total_and_5xx() -> None:
    sample = """
    # HELP nq_http_requests_total Total HTTP requests.
    # TYPE nq_http_requests_total counter
    nq_http_requests_total{method="GET",route="/health",status_code="200"} 100
    nq_http_requests_total{method="GET",route="/api/v1/signals",status_code="404"} 5
    nq_http_requests_total{method="POST",route="/api/v1/payments/intents",status_code="500"} 3
    nq_http_requests_total{method="GET",route="/api/v1/market/quotes",status_code="503"} 2
    other_metric{status_code="500"} 999
    """
    parsed = gate.parse_http_metrics(sample)
    assert parsed.total_requests == 110.0
    assert parsed.server_errors_5xx == 5.0


def test_evaluate_release_promotes_healthy_service() -> None:
    metrics_calls = [0]

    def _fake_get(url: str, *, timeout: float, headers=None):
        if url.endswith("/liveness"):
            return 200, '{"status":"running"}', 45.0, ""
        if url.endswith("/readiness"):
            return 200, '{"status":"ready","database":"ok"}', 60.0, ""
        if url.endswith("/health"):
            return 200, '{"status":"healthy","database":"up"}', 80.0, ""
        if url.endswith("/metrics"):
            metrics_calls[0] += 1
            total = 100 if metrics_calls[0] == 1 else 200
            return (
                200,
                f'nq_http_requests_total{{method="GET",route="/health",status_code="200"}} {total}\n',
                30.0,
                "",
            )
        return 404, "", 10.0, "http_404"

    now = [0.0]
    with patch.object(gate, "_http_get", side_effect=_fake_get):
        report = gate.evaluate_release(
            base_url="https://example.run.app",
            duration_seconds=10.0,
            interval_seconds=5.0,
            sleep_fn=lambda s: now.__setitem__(0, now[0] + s),
            clock_fn=lambda: now[0],
        )

    assert report.decision == "promote"
    assert report.failed_probes == 0
    assert report.metrics_available is True
    assert report.metrics_5xx_rate == 0.0
    assert report.reasons == []


def test_evaluate_release_rolls_back_on_readiness_503() -> None:
    def _fake_get(url: str, *, timeout: float, headers=None):
        if url.endswith("/liveness"):
            return 200, '{"status":"running"}', 20.0, ""
        if url.endswith("/readiness"):
            return 503, '{"status":"not_ready","database":"unavailable"}', 30.0, "http_503"
        if url.endswith("/health"):
            return 200, '{"status":"degraded","database":"down"}', 40.0, ""
        return 401, "", 10.0, "http_401"

    with patch.object(gate, "_http_get", side_effect=_fake_get):
        report = gate.evaluate_release(
            base_url="https://example.run.app",
            duration_seconds=0.0,
            max_consecutive_failures=2,
            max_error_rate=0.05,
        )

    assert report.decision == "rollback"
    assert report.failed_probes == 2
    assert report.metrics_available is False
    assert any("probe_error_rate" in r for r in report.reasons)
    assert any("consecutive_failures" in r for r in report.reasons)


def test_evaluate_release_rolls_back_on_5xx_error_budget_breach() -> None:
    calls = [0]

    def _fake_get(url: str, *, timeout: float, headers=None):
        if url.endswith("/liveness"):
            return 200, '{"status":"running"}', 20.0, ""
        if url.endswith("/readiness"):
            return 200, '{"status":"ready"}', 20.0, ""
        if url.endswith("/health"):
            return 200, '{"status":"healthy","database":"up"}', 20.0, ""
        if url.endswith("/metrics"):
            calls[0] += 1
            if calls[0] == 1:
                body = (
                    'nq_http_requests_total{method="GET",route="/ok",status_code="200"} 100\n'
                    'nq_http_requests_total{method="GET",route="/err",status_code="500"} 0\n'
                )
            else:
                body = (
                    'nq_http_requests_total{method="GET",route="/ok",status_code="200"} 190\n'
                    'nq_http_requests_total{method="GET",route="/err",status_code="500"} 10\n'
                )
            return 200, body, 15.0, ""
        return 404, "", 5.0, "http_404"

    with patch.object(gate, "_http_get", side_effect=_fake_get):
        report = gate.evaluate_release(
            base_url="https://example.run.app",
            duration_seconds=0.0,
            max_5xx_rate=0.01,
            min_metric_requests=10.0,
        )

    assert report.decision == "rollback"
    assert report.metrics_delta_total == 100.0
    assert report.metrics_delta_5xx == 10.0
    assert report.metrics_5xx_rate == 0.1
    assert any("metrics_5xx_rate" in r for r in report.reasons)


def test_evaluate_release_rolls_back_on_latency_budget_breach() -> None:
    def _fake_get(url: str, *, timeout: float, headers=None):
        if url.endswith("/metrics"):
            return 403, "", 10.0, "http_403"
        return 200, '{"status":"ready"}' if url.endswith("/readiness") else '{"status":"running"}', 3200.0, ""

    with patch.object(gate, "_http_get", side_effect=_fake_get):
        report = gate.evaluate_release(
            base_url="https://example.run.app",
            duration_seconds=0.0,
            max_p95_ms=2500.0,
        )

    assert report.decision == "rollback"
    assert report.p95_latency_ms == 3200.0
    assert any("p95_latency_ms" in r for r in report.reasons)


def test_evaluate_release_rejects_degraded_and_fails_closed_when_metrics_required() -> None:
    def _fake_get(url: str, *, timeout: float, headers=None):
        if url.endswith("/liveness"):
            return 200, '{"status":"running"}', 20.0, ""
        if url.endswith("/readiness"):
            return 200, '{"status":"ready"}', 20.0, ""
        if url.endswith("/health"):
            return 200, '{"status":"degraded","db":"ok"}', 20.0, ""
        return 401, "", 10.0, "http_401"

    with patch.object(gate, "_http_get", side_effect=_fake_get):
        report = gate.evaluate_release(
            base_url="https://example.run.app",
            duration_seconds=0.0,
            require_metrics=True,
            max_consecutive_failures=1,
        )

    assert report.decision == "rollback"
    assert report.failed_probes == 1
    assert report.metrics_available is False
    assert "metrics_unavailable_fail_closed" in report.reasons
    assert any("health_status_degraded" in p["reason"] for p in report.probes)
