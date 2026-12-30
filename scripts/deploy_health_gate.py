#!/usr/bin/env python3
"""Post-deploy health check and error-budget gate for automated rollbacks.

Uses only the Python standard library so it runs directly inside CI/CD jobs
(Cloud Run / GitHub Actions) without installing backend dependencies.

Exit codes:
    0 -> Healthy release (promote / keep revision).
    1 -> Failed or degraded release (trigger automatic rollback).
    2 -> Invalid CLI arguments or configuration.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_PROM_LINE_RE = re.compile(
    r"^([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{([^}]*)\})?\s+([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|NaN|[+-]?Inf)$"
)
_PROM_LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"')


@dataclass
class HttpMetricsSample:
    total_requests: float = 0.0
    server_errors_5xx: float = 0.0


@dataclass
class ProbeResult:
    timestamp: str
    endpoint: str
    status_code: int | None
    latency_ms: float
    ok: bool
    reason: str = ""


@dataclass
class GateReport:
    base_url: str
    started_at: str
    finished_at: str
    decision: str
    total_probes: int
    failed_probes: int
    probe_error_rate: float
    max_consecutive_failures: int
    p95_latency_ms: float
    metrics_available: bool
    metrics_delta_total: float | None = None
    metrics_delta_5xx: float | None = None
    metrics_5xx_rate: float | None = None
    reasons: list[str] = field(default_factory=list)
    probes: list[dict[str, Any]] = field(default_factory=list)


def parse_http_metrics(prometheus_text: str) -> HttpMetricsSample:
    """Extract total and 5xx request counts from ``nq_http_requests_total``."""
    total = 0.0
    errors_5xx = 0.0
    for raw_line in prometheus_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        match = _PROM_LINE_RE.match(line)
        if not match or match.group(1) != "nq_http_requests_total":
            continue
        labels_raw = match.group(2) or ""
        try:
            value = float(match.group(3))
        except ValueError:
            continue
        if not math.isfinite(value) or value < 0:
            continue
        labels = {k: v for k, v in _PROM_LABEL_RE.findall(labels_raw)}
        status = labels.get("status_code") or labels.get("status") or ""
        total += value
        if status.startswith("5"):
            errors_5xx += value
    return HttpMetricsSample(total_requests=total, server_errors_5xx=errors_5xx)


def percentile(values: list[float], pct: float) -> float:
    """Nearest-rank percentile for a non-empty list of floats."""
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((pct / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _http_get(url: str, *, timeout: float, headers: dict[str, str] | None = None) -> tuple[int | None, str, float, str]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    started = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            elapsed_ms = (time.monotonic() - started) * 1000.0
            return int(resp.status), body, elapsed_ms, ""
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        elapsed_ms = (time.monotonic() - started) * 1000.0
        return int(exc.code), body, elapsed_ms, f"http_{exc.code}"
    except Exception as exc:  # timeout, connection refused, DNS, TLS
        elapsed_ms = (time.monotonic() - started) * 1000.0
        return None, "", elapsed_ms, f"{type(exc).__name__}: {exc}"


def _extract_dep_status(data: dict[str, Any], *keys: str) -> str:
    for key in keys:
        val = data.get(key)
        if isinstance(val, str):
            return val.lower()
        if isinstance(val, dict):
            return str(val.get("status", "")).lower()
    return ""


def _check_health_payload(data: dict[str, Any]) -> tuple[bool, str]:
    status = str(data.get("status", "")).lower()
    if status in {"unhealthy", "critical", "error", "down", "mismatch"}:
        return False, f"health_status_{status}"

    schema_status = _extract_dep_status(data, "schema")
    if schema_status == "mismatch":
        return False, "schema_mismatch"

    db_status = _extract_dep_status(data, "database", "db")
    if db_status in {"down", "unavailable", "error", "unhealthy"}:
        return False, f"database_{db_status}"

    redis_status = _extract_dep_status(data, "redis")
    if redis_status in {"down", "unavailable", "error", "unhealthy", "degraded_in_memory_fallback"}:
        return False, f"redis_{redis_status}"

    if status == "degraded":
        providers_status = _extract_dep_status(data, "providers")
        core_ok = db_status in {"", "ok", "up", "healthy"} and redis_status in {
            "",
            "ok",
            "up",
            "healthy",
            "not_configured",
        }
        # Do not trigger a full rollback solely because an external third-party
        # market-data provider circuit breaker is open/degraded.
        if providers_status == "degraded" and core_ok:
            return True, "ok_provider_degraded"
        return False, "health_status_degraded"

    return True, "ok"


def _check_endpoint_status(endpoint: str, data: dict[str, Any]) -> tuple[bool, str]:
    status = str(data.get("status", "")).lower()
    if endpoint == "/liveness":
        return (True, "ok") if status in {"running", "ok", "healthy"} else (False, f"unexpected_liveness_status:{data.get('status')}")
    if endpoint == "/readiness":
        return (True, "ok") if status == "ready" else (False, f"readiness_not_ready:{data.get('status')}")
    if endpoint == "/health":
        return _check_health_payload(data)
    return True, "ok"


def _evaluate_probe_body(endpoint: str, status_code: int | None, body: str, err: str) -> tuple[bool, str]:
    if status_code is None:
        return False, err or "request_failed"
    if status_code != 200:
        return False, f"expected_200_got_{status_code}"
    if not body.strip():
        return False, "empty_response_body"
    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        return False, "invalid_json"
    if not isinstance(data, dict):
        return False, "non_object_json"
    return _check_endpoint_status(endpoint, data)


def _fetch_metrics(base_url: str, *, timeout: float, metrics_token: str) -> HttpMetricsSample | None:
    headers: dict[str, str] = {}
    if metrics_token:
        headers["Authorization"] = f"Bearer {metrics_token}"
    status_code, body, _elapsed, _err = _http_get(
        f"{base_url.rstrip('/')}/metrics", timeout=timeout, headers=headers
    )
    if status_code != 200 or not body:
        return None
    if "nq_http_requests_total" not in body:
        return None
    return parse_http_metrics(body)


def _evaluate_metrics_delta(
    baseline: HttpMetricsSample | None,
    final: HttpMetricsSample | None,
    *,
    min_metric_requests: float,
    max_5xx_rate: float,
) -> tuple[bool, float | None, float | None, float | None, str | None]:
    if baseline is None or final is None:
        return False, None, None, None, None
    delta_total = final.total_requests - baseline.total_requests
    delta_5xx = final.server_errors_5xx - baseline.server_errors_5xx
    if delta_total < 0 or delta_5xx < 0:
        delta_total = final.total_requests
        delta_5xx = final.server_errors_5xx
    if delta_total < min_metric_requests:
        return True, delta_total, delta_5xx, None, None
    rate_5xx = round(delta_5xx / delta_total, 4)
    reason = (
        f"metrics_5xx_rate {rate_5xx:.2%} exceeded budget {max_5xx_rate:.2%} "
        f"({int(delta_5xx)}/{int(delta_total)} requests)"
        if rate_5xx > max_5xx_rate
        else None
    )
    return True, delta_total, delta_5xx, rate_5xx, reason


def _collect_probe_reasons(
    *,
    total_probes: int,
    failed_probes: int,
    probe_error_rate: float,
    peak_consecutive_failures: int,
    p95_ms: float,
    max_error_rate: float,
    max_consecutive_failures: int,
    max_p95_ms: float,
) -> list[str]:
    reasons: list[str] = []
    if total_probes == 0:
        reasons.append("no_probes_executed")
    if failed_probes > 0 and probe_error_rate > max_error_rate:
        reasons.append(
            f"probe_error_rate {probe_error_rate:.2%} exceeded budget {max_error_rate:.2%} "
            f"({failed_probes}/{total_probes} failed)"
        )
    if peak_consecutive_failures >= max(1, max_consecutive_failures):
        reasons.append(
            f"consecutive_failures {peak_consecutive_failures} reached limit {max_consecutive_failures}"
        )
    if p95_ms > max_p95_ms:
        reasons.append(f"p95_latency_ms {p95_ms:.1f}ms exceeded budget {max_p95_ms:.1f}ms")
    return reasons


def evaluate_release(
    *,
    base_url: str,
    duration_seconds: float = 60.0,
    interval_seconds: float = 10.0,
    request_timeout: float = 8.0,
    max_error_rate: float = 0.05,
    max_5xx_rate: float = 0.01,
    max_p95_ms: float = 2500.0,
    max_consecutive_failures: int = 2,
    min_metric_requests: float = 5.0,
    endpoints: tuple[str, ...] = ("/liveness", "/readiness", "/health"),
    metrics_token: str = "",
    require_metrics: bool = False,
    sleep_fn=time.sleep,
    clock_fn=time.monotonic,
) -> GateReport:
    """Monitor target release endpoints and error budgets over a soak window."""
    clean_url = base_url.rstrip("/")
    started_at = datetime.now(UTC).isoformat()
    deadline = clock_fn() + max(0.0, duration_seconds)
    baseline_metrics = _fetch_metrics(clean_url, timeout=request_timeout, metrics_token=metrics_token)

    probes: list[ProbeResult] = []
    consecutive_failures = 0
    peak_consecutive_failures = 0

    while True:
        for endpoint in endpoints:
            status_code, body, latency_ms, err = _http_get(
                f"{clean_url}{endpoint}", timeout=request_timeout
            )
            ok, reason = _evaluate_probe_body(endpoint, status_code, body, err)
            probes.append(
                ProbeResult(
                    timestamp=datetime.now(UTC).isoformat(),
                    endpoint=endpoint,
                    status_code=status_code,
                    latency_ms=round(latency_ms, 2),
                    ok=ok,
                    reason=reason,
                )
            )
            consecutive_failures = 0 if ok else consecutive_failures + 1
            peak_consecutive_failures = max(peak_consecutive_failures, consecutive_failures)

        remaining = deadline - clock_fn()
        if duration_seconds <= 0 or remaining <= 0:
            break
        sleep_fn(min(max(0.1, interval_seconds), remaining))

    final_metrics = _fetch_metrics(clean_url, timeout=request_timeout, metrics_token=metrics_token)
    total_probes = len(probes)
    failed_probes = sum(1 for p in probes if not p.ok)
    probe_error_rate = round(failed_probes / total_probes, 4) if total_probes else 1.0
    p95_ms = percentile([p.latency_ms for p in probes], 95.0)

    reasons = _collect_probe_reasons(
        total_probes=total_probes,
        failed_probes=failed_probes,
        probe_error_rate=probe_error_rate,
        peak_consecutive_failures=peak_consecutive_failures,
        p95_ms=p95_ms,
        max_error_rate=max_error_rate,
        max_consecutive_failures=max_consecutive_failures,
        max_p95_ms=max_p95_ms,
    )
    metrics_available, delta_total, delta_5xx, rate_5xx, metrics_reason = _evaluate_metrics_delta(
        baseline_metrics,
        final_metrics,
        min_metric_requests=min_metric_requests,
        max_5xx_rate=max_5xx_rate,
    )
    if require_metrics and not metrics_available:
        reasons.append("metrics_unavailable_fail_closed")
    if metrics_reason:
        reasons.append(metrics_reason)

    return GateReport(
        base_url=clean_url,
        started_at=started_at,
        finished_at=datetime.now(UTC).isoformat(),
        decision="rollback" if reasons else "promote",
        total_probes=total_probes,
        failed_probes=failed_probes,
        probe_error_rate=probe_error_rate,
        max_consecutive_failures=peak_consecutive_failures,
        p95_latency_ms=p95_ms,
        metrics_available=metrics_available,
        metrics_delta_total=delta_total,
        metrics_delta_5xx=delta_5xx,
        metrics_5xx_rate=rate_5xx,
        reasons=reasons,
        probes=[asdict(p) for p in probes],
    )


def _cmd_monitor(args: argparse.Namespace) -> int:
    if not args.base_url.startswith(("https://", "http://")):
        print("Error: --base-url must start with http:// or https://", file=sys.stderr)
        return 2
    endpoints = tuple(ep.strip() if ep.strip().startswith("/") else f"/{ep.strip()}" for ep in args.endpoints.split(",") if ep.strip())
    if not endpoints:
        print("Error: at least one endpoint is required", file=sys.stderr)
        return 2

    metrics_token = os.environ.get("METRICS_TOKEN", "").strip()
    if args.metrics_token:
        print(
            "Warning: ignoring --metrics-token CLI flag; set METRICS_TOKEN in environment instead.",
            file=sys.stderr,
        )
    report = evaluate_release(
        base_url=args.base_url,
        duration_seconds=args.duration_seconds,
        interval_seconds=args.interval_seconds,
        request_timeout=args.request_timeout,
        max_error_rate=args.max_error_rate,
        max_5xx_rate=args.max_5xx_rate,
        max_p95_ms=args.max_p95_ms,
        max_consecutive_failures=args.max_consecutive_failures,
        min_metric_requests=args.min_metric_requests,
        endpoints=endpoints,
        metrics_token=metrics_token,
        require_metrics=bool(args.require_metrics),
    )

    if args.report_path:
        out_path = Path(args.report_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(asdict(report), indent=2), encoding="utf-8")

    summary = {
        "base_url": report.base_url,
        "decision": report.decision,
        "total_probes": report.total_probes,
        "failed_probes": report.failed_probes,
        "probe_error_rate": report.probe_error_rate,
        "max_consecutive_failures": report.max_consecutive_failures,
        "p95_latency_ms": report.p95_latency_ms,
        "metrics_available": report.metrics_available,
        "metrics_5xx_rate": report.metrics_5xx_rate,
        "reasons": report.reasons,
    }
    print(json.dumps(summary, indent=2))
    return 0 if report.decision == "promote" else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Post-deploy health & error-budget gate")
    sub = parser.add_subparsers(dest="command", required=True)

    mon = sub.add_parser("monitor", help="Monitor health endpoints and error budget over a soak window")
    mon.add_argument("--base-url", required=True, help="Target service URL")
    mon.add_argument("--duration-seconds", type=float, default=60.0)
    mon.add_argument("--interval-seconds", type=float, default=10.0)
    mon.add_argument("--request-timeout", type=float, default=8.0)
    mon.add_argument("--max-error-rate", type=float, default=0.05)
    mon.add_argument("--max-5xx-rate", type=float, default=0.01)
    mon.add_argument("--max-p95-ms", type=float, default=2500.0)
    mon.add_argument("--max-consecutive-failures", type=int, default=2)
    mon.add_argument("--min-metric-requests", type=float, default=5.0)
    mon.add_argument("--endpoints", default="/liveness,/readiness,/health")
    mon.add_argument("--metrics-token", default="", help="Deprecated; use METRICS_TOKEN env var.")
    mon.add_argument(
        "--require-metrics",
        action="store_true",
        help="Fail closed (rollback) if /metrics scrape fails or is unavailable.",
    )
    mon.add_argument("--report-path", default="")
    mon.set_defaults(func=_cmd_monitor)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
