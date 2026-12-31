#!/usr/bin/env python3
"""Automated monorepo safety, observability, and recovery invariant checker.

Runs in CI and locally alongside ``scripts/honesty_guard.py`` and
``scripts/guard.py``. Exits non-zero if any critical invariant regresses.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _read(rel_path: str) -> str:
    return (ROOT / rel_path).read_text(encoding="utf-8")


def check_paper_only_invariants() -> list[str]:
    errors: list[str] = []
    config_text = _read("backend/app/core/config.py")
    if not re.search(r"PAPER_TRADING_ONLY:\s*bool\s*=\s*Field\(\s*default=True", config_text):
        errors.append("config.py: PAPER_TRADING_ONLY must default to True")
    if not re.search(
        r"LIVE_ORDER_EXECUTION_ENABLED:\s*bool\s*=\s*Field\(\s*default=False", config_text
    ):
        errors.append("config.py: LIVE_ORDER_EXECUTION_ENABLED must default to False")
    if "def validate_execution_guard" not in config_text:
        errors.append("config.py: validate_execution_guard validator is missing")

    broker_text = _read("backend/app/services/broker_adapter.py")
    if "_assert_paper_mode" not in broker_text:
        errors.append("broker_adapter.py: _assert_paper_mode guard is missing")
    if "_assert_kill_switch_open" not in broker_text:
        errors.append("broker_adapter.py: _assert_kill_switch_open guard is missing")

    autotrade_text = _read("backend/app/tasks/autotrade_tasks.py")
    if "get_kill_switch_status" not in autotrade_text:
        errors.append("autotrade_tasks.py: kill-switch check is missing")

    return errors


def _check_alerts_and_metrics(prom_text: str) -> list[str]:
    errors: list[str] = []
    if "alerts.yml" not in prom_text:
        errors.append("infrastructure/prometheus/prometheus.yml: rule_files must include alerts.yml")

    alerts_path = ROOT / "infrastructure/prometheus/alerts.yml"
    if not alerts_path.is_file():
        return [*errors, "infrastructure/prometheus/alerts.yml: missing Prometheus alert rules file"]

    alerts_text = alerts_path.read_text(encoding="utf-8")
    metrics_text = _read("backend/app/core/metrics.py")
    for metric_name in (
        "nq_http_requests_total",
        "nq_http_request_duration_seconds",
        "nq_circuit_breaker_state",
        "nq_circuit_breaker_rejections_total",
        "nq_background_task_failures_total",
        "nq_rate_limit_exceeded_total",
        "nq_kill_switch_active",
        "nq_dlq_pushes_total",
        "nq_idempotency_events_total",
        "nq_redis_reconnects_total",
    ):
        if metric_name not in alerts_text:
            errors.append(f"alerts.yml: missing alert referencing {metric_name}")
        if metric_name not in metrics_text:
            errors.append(f"metrics.py: missing metric definition {metric_name}")

    if "nq_gateway_requests_total" not in alerts_text:
        errors.append("alerts.yml: missing alert referencing nq_gateway_requests_total")
    return errors


def check_observability_invariants() -> list[str]:
    errors: list[str] = []

    main_text = _read("backend/app/main.py")
    for required, label in (
        ('"/liveness"', "/liveness probe"),
        ('"/readiness"', "/readiness probe"),
        ('"/health"', "/health endpoint"),
        ('"/metrics"', "/metrics Prometheus endpoint"),
        ("PrometheusMetricsMiddleware", "PrometheusMetricsMiddleware"),
        ("RequestIDMiddleware", "RequestIDMiddleware"),
        ("_scrub_sentry_event", "Sentry PII scrubbing hook"),
        ("all_breaker_snapshots", "unified circuit breaker health snapshots"),
    ):
        if required not in main_text:
            errors.append(f"backend/app/main.py: missing {label} ({required})")

    gateway_text = _read("services/gateway/app/main.py")
    for required, label in (
        ('"/metrics"', "gateway /metrics endpoint"),
        ("GatewayObservabilityMiddleware", "GatewayObservabilityMiddleware"),
        ("X-Request-ID", "gateway X-Request-ID header"),
    ):
        if required not in gateway_text:
            errors.append(f"services/gateway/app/main.py: missing {label}")

    prom_text = _read("infrastructure/prometheus/prometheus.yml")
    errors.extend(_check_alerts_and_metrics(prom_text))

    if "neuroquant-gateway" not in prom_text:
        errors.append("infrastructure/prometheus/prometheus.yml: missing neuroquant-gateway scrape job")

    if not (ROOT / "apps/web/src/app/global-error.tsx").is_file():
        errors.append("apps/web/src/app/global-error.tsx: missing root frontend recovery boundary")

    return errors


def _require_substrings(rel_path: str, checks: tuple[tuple[str, str], ...]) -> list[str]:
    text = _read(rel_path)
    return [f"{rel_path}: missing {label}" for token, label in checks if token not in text]


def check_recovery_and_deploy_invariants() -> list[str]:
    errors: list[str] = []

    deploy_text = _read(".github/workflows/deploy-backend.yml")
    if re.search(r"continue-on-error:\s*true", deploy_text):
        errors.append("deploy-backend.yml: continue-on-error: true must not mask deploy/migration failures")
    if "alembic upgrade head" not in deploy_text:
        errors.append("deploy-backend.yml: alembic upgrade head step is missing")
    if "ENVIRONMENT" not in deploy_text or "production" not in deploy_text:
        errors.append("deploy-backend.yml: ENVIRONMENT=production is missing")

    errors.extend(
        _require_substrings(
            "backend/app/core/events.py",
            (
                ("ws_manager.shutdown()", "ws_manager.shutdown() in shutdown_events"),
                ("shutdown_background_tasks", "managed background task draining"),
            ),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/services/ingestion/provider_manager.py",
            (("circuit_breakers", "circuit_breakers guard for upstream calls"),),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/api/v1/trading.py",
            (
                ('"/kill-switch"', "endpoint /kill-switch"),
                ('"/kill-switch/reset"', "endpoint /kill-switch/reset"),
                ('"/audit-log"', "endpoint /audit-log"),
            ),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/core/celery_app.py",
            (
                ("task_reject_on_worker_lost=True", "task_reject_on_worker_lost=True"),
                ("task_soft_time_limit=", "task_soft_time_limit"),
                ("purge_expired_idempotency_keys", "purge_expired_idempotency_keys maintenance task"),
            ),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/api/v1/payments.py",
            (
                ("run_idempotent", "run_idempotent on mutating endpoints"),
                ("IntegrityError", "IntegrityError handling on concurrent webhook duplicates"),
            ),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/api/v1/paper_trading.py",
            (("run_idempotent", "run_idempotent on order endpoints"),),
        )
    )
    if not (ROOT / "backend/app/models/idempotency.py").is_file():
        errors.append("backend/app/models/idempotency.py: missing IdempotencyKey model")

    ci_text = _read(".github/workflows/ci.yml")
    if "honesty_guard.py" not in ci_text:
        errors.append("ci.yml: honesty_guard.py check is missing")
    if "gitleaks" not in ci_text.lower():
        errors.append("ci.yml: gitleaks scan is missing")
    return errors


def check_backup_invariants() -> list[str]:
    errors: list[str] = []

    backup_wf = ROOT / ".github/workflows/db-backup.yml"
    if not backup_wf.is_file():
        errors.append(".github/workflows/db-backup.yml: missing scheduled backup workflow")
    else:
        wf_text = backup_wf.read_text(encoding="utf-8")
        for required, label in (
            ("schedule:", "cron schedule"),
            ("--symmetric --cipher-algo AES256", "AES-256 encryption before upload"),
            ("encrypted_upload_allowed", "fail-closed encryption upload guard"),
            ("--check-toc", "archive TOC integrity verification"),
            ("rm -rf backups", "temporary plaintext cleanup"),
        ):
            if required not in wf_text:
                errors.append(f"db-backup.yml: missing {label} ({required})")

    drill_wf = ROOT / ".github/workflows/db-restore-drill.yml"
    if not drill_wf.is_file():
        errors.append(".github/workflows/db-restore-drill.yml: missing weekly restore drill workflow")
    else:
        drill_text = drill_wf.read_text(encoding="utf-8")
        if "schedule:" not in drill_text or "drill_restore" not in drill_text:
            errors.append("db-restore-drill.yml: must run on a schedule against ephemeral drill_restore DB")

    if not (ROOT / "infrastructure/backup/gcs-backup-lifecycle.json").is_file():
        errors.append("infrastructure/backup/gcs-backup-lifecycle.json: missing GCS retention lifecycle config")

    if not (ROOT / "docs/BACKUP_AND_RESTORE_RUNBOOK.md").is_file():
        errors.append("docs/BACKUP_AND_RESTORE_RUNBOOK.md: missing backup & restoration runbook")

    script_text = _read("scripts/db_backup_restore.py")
    if "--confirm-remote-restore" not in script_text:
        errors.append("scripts/db_backup_restore.py: missing remote-restore safety guard")

    return errors


def _scan_files_for_pattern(
    rel_dirs: tuple[str, ...],
    suffixes: set[str],
    pattern: re.Pattern[str],
    message: str,
    *,
    skip_names: set[str] | None = None,
    skip_tests: bool = False,
) -> list[str]:
    errors: list[str] = []
    for rel_dir in rel_dirs:
        base = ROOT / rel_dir
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.suffix not in suffixes or "__pycache__" in path.parts:
                continue
            if skip_tests and (".test." in path.name or ".spec." in path.name):
                continue
            if skip_names and path.name in skip_names:
                continue
            if pattern.search(path.read_text(encoding="utf-8", errors="replace")):
                errors.append(f"{path.relative_to(ROOT)}: {message}")
    return errors


def check_structured_logging_invariants() -> list[str]:
    print_re = re.compile(r"(?:^\s*|[^a-zA-Z0-9_.])print\s*\(", re.MULTILINE)
    console_re = re.compile(r"\bconsole\.(?:log|warn|error|info|debug)\s*\(")
    errors = _scan_files_for_pattern(
        ("backend/app", "services"),
        {".py"},
        print_re,
        "ad-hoc print() found; use structured logger",
    )
    errors.extend(
        _scan_files_for_pattern(
            ("apps/web/src", "packages/ui/src"),
            {".ts", ".tsx"},
            console_re,
            "ad-hoc console.* found; use createLogger from @neuroquant/ui",
            skip_names={"logger.ts", "middleware.ts"},
            skip_tests=True,
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/core/structured_logging.py",
            (("redact_sensitive_data", "redact_sensitive_data PII scrubber"),),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/core/logging.py",
            (("scrub_pii_and_secrets", "scrub_pii_and_secrets structlog processor"),),
        )
    )
    errors.extend(
        _require_substrings(
            "services/gateway/app/main.py",
            (("_GatewayJsonFormatter", "_GatewayJsonFormatter"),),
        )
    )
    if not (ROOT / "packages/ui/src/lib/logger.ts").is_file():
        errors.append("packages/ui/src/lib/logger.ts: missing shared frontend structured logger")
    return errors


def check_telemetry_invariants() -> list[str]:
    errors: list[str] = []

    if not (ROOT / "backend/app/core/telemetry.py").is_file():
        errors.append("backend/app/core/telemetry.py: missing OpenTelemetry/W3C tracing module")
    else:
        tel_text = _read("backend/app/core/telemetry.py")
        for required, label in (
            ("parse_traceparent", "W3C traceparent parser"),
            ("instrument_sqlalchemy_engine", "SQLAlchemy tracing hook"),
            ("connect_celery_tracing", "Celery tracing signal propagation"),
            ("httpx_inject_trace_headers", "httpx trace header injector"),
        ):
            if required not in tel_text:
                errors.append(f"telemetry.py: missing {label} ({required})")

    if not (ROOT / "infrastructure/otel/otel-collector-config.yaml").is_file():
        errors.append("infrastructure/otel/otel-collector-config.yaml: missing OTel collector config")

    if "init_telemetry" not in _read("backend/app/main.py"):
        errors.append("backend/app/main.py: must call init_telemetry()")
    if "traceparent" not in _read("services/gateway/app/main.py"):
        errors.append("services/gateway/app/main.py: must propagate W3C traceparent header")
    if "traceparent" not in _read("apps/web/src/lib/api-client.ts"):
        errors.append("apps/web/src/lib/api-client.ts: must inject W3C traceparent header")

    return errors


def _find_missing_token_near_calls(
    rel_dirs: tuple[str, ...],
    suffixes: set[str],
    call_re: re.Pattern[str],
    required_tokens: tuple[str, ...],
    window: int,
    message: str,
    *,
    skip_tests: bool = False,
) -> list[str]:
    errors: list[str] = []
    for rel_dir in rel_dirs:
        base = ROOT / rel_dir
        if not base.is_dir():
            continue
        for path in base.rglob("*"):
            if path.suffix not in suffixes or "__pycache__" in path.parts:
                continue
            if skip_tests and (".test." in path.name or ".spec." in path.name):
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
            for match in call_re.finditer(text):
                snippet = text[match.start() : match.start() + window]
                if not any(tok in snippet for tok in required_tokens):
                    errors.append(f"{path.relative_to(ROOT)}: {message}")
    return errors


def check_timeout_invariants() -> list[str]:
    errors = _find_missing_token_near_calls(
        ("backend/app", "services"),
        {".py"},
        re.compile(r"\b(?:httpx\.(?:AsyncClient|Client)|aiohttp\.ClientSession)\s*\("),
        ("timeout=",),
        260,
        "HTTP client constructor missing explicit timeout=",
    )
    errors.extend(
        _find_missing_token_near_calls(
            ("backend/app",),
            {".py"},
            re.compile(r"\byf\.download\s*\("),
            ("timeout=",),
            360,
            "yf.download(...) missing explicit timeout=",
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/core/http_client.py",
            (("def build_timeout", "build_timeout"), ("connect=", "connect="), ("read=", "read=")),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/services/market_data_service.py",
            (("_TimeoutHTTPAdapter", "_TimeoutHTTPAdapter on MarketDataService.get_session()"),),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/database/connection.py",
            (("command_timeout", "command_timeout"), ("statement_timeout", "statement_timeout")),
        )
    )
    errors.extend(
        _require_substrings(
            "backend/app/tasks/prediction_tasks.py",
            (("connect_timeout", "connect_timeout"), ("statement_timeout", "statement_timeout")),
        )
    )
    errors.extend(
        _find_missing_token_near_calls(
            ("apps/web/src", "packages/ui/src"),
            {".ts", ".tsx"},
            re.compile(r"\bfetch\s*\("),
            ("signal:", "signal,", "signal }"),
            360,
            "fetch() call missing AbortSignal timeout",
            skip_tests=True,
        )
    )
    return errors


def check_auto_rollback_invariants() -> list[str]:
    errors: list[str] = []

    if not (ROOT / "scripts/deploy_health_gate.py").is_file():
        errors.append("scripts/deploy_health_gate.py: missing post-deploy health & error-budget gate")

    deploy_text = _read(".github/workflows/deploy-backend.yml")
    for required, label in (
        ("cancel-in-progress: false", "serialized deployment concurrency (never cancel rollback)"),
        ("github.sha", "immutable commit-SHA container image tagging"),
        ("--no-traffic", "canary deployment before shifting production traffic"),
        ("deploy_health_gate.py monitor", "automated health & error-budget monitoring"),
        ("Automatic Rollback on Failed or Degraded Release", "automatic rollback step"),
        ("--to-revisions=", "Cloud Run revision traffic rollback"),
    ):
        if required not in deploy_text:
            errors.append(f"deploy-backend.yml: missing {label} ({required})")

    if not (ROOT / ".github/workflows/rollback-backend.yml").is_file():
        errors.append(".github/workflows/rollback-backend.yml: missing manual emergency rollback workflow")

    return errors


def check_slo_and_latency_monitoring_invariants() -> list[str]:
    errors: list[str] = []

    rec_path = ROOT / "infrastructure/prometheus/recording_rules.yml"
    if not rec_path.is_file():
        errors.append("infrastructure/prometheus/recording_rules.yml: missing SLI recording rules")
    else:
        rec_text = rec_path.read_text(encoding="utf-8")
        for metric in (
            "nq:api_latency_p95:5m",
            "nq:api_latency_p99:5m",
            "nq:gateway_latency_p95:5m",
            "nq:gateway_latency_p99:5m",
            "nq:provider_latency_p95:5m",
        ):
            if metric not in rec_text:
                errors.append(f"recording_rules.yml: missing SLI rule {metric}")

    prom_text = _read("infrastructure/prometheus/prometheus.yml")
    if "recording_rules.yml" not in prom_text:
        errors.append("prometheus.yml: rule_files must include recording_rules.yml")

    alerts_text = _read("infrastructure/prometheus/alerts.yml")
    for alert_name in (
        "HighApiLatencyP95",
        "CriticalApiLatencyP95",
        "HighApiLatencyP99",
        "CriticalApiLatencyP99",
        "HighGatewayLatencyP95",
        "HighGatewayLatencyP99",
        "ApiSaturationInFlight",
        "GatewaySaturationInFlight",
        "DlqBacklogSaturation",
        "HighProviderLatencyP95",
    ):
        if alert_name not in alerts_text:
            errors.append(f"alerts.yml: missing alert {alert_name}")

    gw_text = _read("services/gateway/app/main.py")
    if "nq_gateway_request_duration_seconds_bucket" not in gw_text:
        errors.append("services/gateway/app/main.py: missing histogram bucket export for P95/P99 latency")

    dash_path = ROOT / "infrastructure/grafana/dashboards/neuroquant-slo-latency.json"
    if not dash_path.is_file():
        errors.append("infrastructure/grafana/dashboards/neuroquant-slo-latency.json: missing Grafana SLO dashboard")

    return errors


def check_no_tracked_env_files() -> list[str]:
    import subprocess

    errors: list[str] = []
    gitignore = _read(".gitignore")
    if ".env" not in gitignore:
        errors.append(".gitignore: missing .env exclusion rule")

    res = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0:
        for tracked in res.stdout.splitlines():
            norm = tracked.strip().replace("\\", "/")
            name = Path(norm).name
            if name.startswith(".env") and not name.endswith(".example"):
                errors.append(f"git tracked secret env file: {norm}")
            elif name == "cloudrun-env.yaml":
                errors.append(f"git tracked Cloud Run env file: {norm}")
            elif name.endswith(".db") and not norm.startswith("data/samples/"):
                errors.append(f"git tracked database file: {norm}")
    return errors


def main() -> int:
    checks = [
        ("Paper-trading safety invariants", check_paper_only_invariants),
        ("Observability invariants", check_observability_invariants),
        ("Recovery & deploy invariants", check_recovery_and_deploy_invariants),
        ("Backup & retention invariants", check_backup_invariants),
        ("Structured logging & PII invariants", check_structured_logging_invariants),
        ("OpenTelemetry tracing invariants", check_telemetry_invariants),
        ("API, DB, and SDK timeout invariants", check_timeout_invariants),
        ("CI/CD auto-rollback invariants", check_auto_rollback_invariants),
        ("SLO, P95/P99 latency & saturation invariants", check_slo_and_latency_monitoring_invariants),
        ("Env file hygiene", check_no_tracked_env_files),
    ]
    all_errors: list[str] = []
    for title, fn in checks:
        errs = fn()
        if errs:
            print(f"[FAIL] {title}")
            for err in errs:
                print(f"  - {err}")
            all_errors.extend(errs)
        else:
            print(f"[PASS] {title}")

    if all_errors:
        print(f"\nSafety check failed with {len(all_errors)} violation(s).")
        return 1
    print("\nSafety check passed: all observability, safety, and recovery invariants hold.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
