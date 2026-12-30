"""Unit tests for production observability, safety checks, and recovery mechanisms."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import types
import uuid
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient

from app.api.v1 import trading as trading_api
from app.core.background import (
    get_background_task_status,
    spawn_supervised,
)
from app.core.circuit_breaker import (
    CircuitBreaker,
    CircuitOpenError,
    CircuitState,
    circuit_breakers,
    retry_async,
)
from app.core.errors import register_exception_handlers
from app.core.metrics import (
    PrometheusMetricsMiddleware,
    metrics_response,
)
from app.core.request_id_middleware import (
    RequestIDMiddleware,
    sanitize_request_id,
)
from app.core.safety import (
    engage_kill_switch,
    get_kill_switch_status,
    reset_kill_switch,
    reset_local_kill_switch_for_tests,
)
from app.core.security import RequestContext
from app.core.structured_logging import redact_sensitive_text, request_id_var
from app.database.redis_client import InMemoryCache
from app.services.broker_adapter import BrokerAdapter
from app.services.ingestion.base import ProviderError, Quote
from app.services.ingestion.provider_manager import ProviderManager

# ─── Circuit Breaker ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_circuit_breaker_opens_half_opens_and_recovers():
    now = [100.0]
    cb = CircuitBreaker(
        "test-recovery",
        failure_threshold=2,
        recovery_timeout=10.0,
        clock=lambda: now[0],
    )

    async def boom():
        raise RuntimeError("upstream down")

    async def ok():
        return "recovered"

    assert cb.state is CircuitState.CLOSED
    with pytest.raises(RuntimeError):
        await cb.call(boom)
    assert cb.state is CircuitState.CLOSED

    with pytest.raises(RuntimeError):
        await cb.call(boom)
    assert cb.state is CircuitState.OPEN

    # Fast-fails while OPEN without calling upstream
    called = False

    async def should_not_run():
        nonlocal called
        called = True
        return "nope"

    with pytest.raises(CircuitOpenError):
        await cb.call(should_not_run)
    assert not called
    assert cb.snapshot()["total_rejections"] == 1

    # Advance past recovery timeout -> HALF_OPEN probe fails -> reopens
    now[0] += 11.0
    assert cb.state is CircuitState.HALF_OPEN
    with pytest.raises(RuntimeError):
        await cb.call(boom)
    assert cb.state is CircuitState.OPEN

    # Advance again -> HALF_OPEN probe succeeds -> CLOSED
    now[0] += 11.0
    assert await cb.call(ok) == "recovered"
    assert cb.state is CircuitState.CLOSED
    assert cb.snapshot()["failure_count"] == 0


# ─── Bounded Retry ────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_retry_async_retries_transient_and_skips_non_retryable():
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    attempts = 0

    async def flaky():
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise TimeoutError("transient")
        return "ok"

    result = await retry_async(
        flaky,
        max_attempts=3,
        base_delay=0.1,
        jitter=0.0,
        retryable=lambda exc: isinstance(exc, TimeoutError),
        sleep=fake_sleep,
    )
    assert result == "ok"
    assert attempts == 3
    assert sleeps == [0.1, 0.2]

    sleeps.clear()
    non_retry_calls = 0

    async def bad_request():
        nonlocal non_retry_calls
        non_retry_calls += 1
        raise ValueError("permanent")

    with pytest.raises(ValueError):
        await retry_async(
            bad_request,
            max_attempts=3,
            retryable=lambda exc: isinstance(exc, TimeoutError),
            sleep=fake_sleep,
        )
    assert non_retry_calls == 1
    assert sleeps == []


# ─── Supervised Background Tasks ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_spawn_supervised_restarts_and_recovers():
    runs = 0
    done = asyncio.Event()

    async def flaky_loop():
        nonlocal runs
        runs += 1
        if runs < 3:
            raise RuntimeError(f"crash #{runs}")
        done.set()

    async def no_sleep(_delay: float) -> None:
        await asyncio.sleep(0)

    task_name = f"test-supervised-{uuid.uuid4().hex[:6]}"
    task = spawn_supervised(
        task_name,
        flaky_loop,
        max_restarts=5,
        base_backoff=0.01,
        sleep=no_sleep,
    )
    await asyncio.wait_for(done.wait(), timeout=2.0)
    await task

    status = get_background_task_status()["supervised"][task_name]
    assert runs == 3
    assert status["failures"] == 2
    assert status["restarts"] == 2
    assert status["status"] == "stopped"


# ─── Request ID, Error Correlation & Redaction ────────────────────────────────


def test_sanitize_request_id_blocks_injection():
    assert sanitize_request_id("web_abc123-45.6") == "web_abc123-45.6"
    bad_crlf = sanitize_request_id("abc\r\nX-Evil: 1")
    assert "\r" not in bad_crlf and "\n" not in bad_crlf and bad_crlf.startswith("req_")
    oversized = sanitize_request_id("a" * 200)
    assert oversized.startswith("req_")


def test_redact_sensitive_text_scrubs_secrets():
    sample = (
        "Authorization: Bearer eyJhbGci.secret.token "
        "password=supersecret api_key=abc123xyz "
        "postgresql+asyncpg://user:hunter2@db.example.com:5432/app"
    )
    redacted = redact_sensitive_text(sample)
    assert "eyJhbGci.secret.token" not in redacted
    assert "supersecret" not in redacted
    assert "abc123xyz" not in redacted
    assert "hunter2" not in redacted
    assert "[REDACTED]" in redacted


@pytest.mark.asyncio
async def test_request_id_propagates_to_errors_and_resets_context():
    app = FastAPI()
    app.add_middleware(RequestIDMiddleware)
    app.add_middleware(PrometheusMetricsMiddleware, enabled=True)
    register_exception_handlers(app)

    @app.get("/boom")
    async def boom():
        raise HTTPException(status_code=503, detail="down")

    @app.get("/metrics")
    async def metrics_endpoint(request: Request):
        return metrics_response(request, enabled=True, token="secret-metrics-token")

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        resp = await ac.get("/boom", headers={"X-Request-ID": "web_trace_99"})
        assert resp.status_code == 503
        assert resp.headers["X-Request-ID"] == "web_trace_99"
        assert resp.json()["request_id"] == "web_trace_99"
        # ContextVar must be reset after the request finishes
        assert request_id_var.get() == ""

        unauth = await ac.get("/metrics")
        assert unauth.status_code == 401

        wrong = await ac.get("/metrics", headers={"Authorization": "Bearer wrong"})
        assert wrong.status_code == 401

        ok = await ac.get("/metrics", headers={"Authorization": "Bearer secret-metrics-token"})
        assert ok.status_code == 200
        body = ok.text
        assert "nq_http_requests_total" in body
        assert "nq_http_request_duration_seconds" in body


# ─── Kill Switch & Audit Log ──────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_kill_switch_blocks_orders_and_respects_env_override(monkeypatch):
    reset_local_kill_switch_for_tests()
    monkeypatch.setenv("AUTOTRADE_ENABLED", "true")
    fake_redis = InMemoryCache()

    async def _get_redis():
        return fake_redis

    import app.core.safety as safety_mod

    monkeypatch.setattr(safety_mod, "get_redis_client", _get_redis)

    st = await get_kill_switch_status()
    assert st["active"] is False

    engaged = await engage_kill_switch(reason="volatility spike", triggered_by=str(uuid.uuid4()))
    assert engaged["active"] is True

    with pytest.raises(RuntimeError, match="kill switch"):
        await BrokerAdapter._assert_kill_switch_open()

    # Autotrade scan short-circuits immediately when kill switch is engaged
    import app.tasks.autotrade_tasks as autotrade_mod

    db_touched = False

    class _FailIfUsed:
        def __call__(self):
            nonlocal db_touched
            db_touched = True
            raise AssertionError("DB should not be queried while kill switch is active")

    monkeypatch.setattr(autotrade_mod, "async_session_factory", _FailIfUsed())
    await autotrade_mod.run_autotrade_scan_async()
    assert not db_touched

    # Reset clears runtime state when env allows
    cleared = await reset_kill_switch(reason="all clear")
    assert cleared["active"] is False

    # Env override ALWAYS wins even after runtime reset
    monkeypatch.setenv("AUTOTRADE_ENABLED", "false")
    forced = await reset_kill_switch(reason="try clear while env false")
    assert forced["active"] is True
    assert forced["env_override"] is True

    reset_local_kill_switch_for_tests()


@pytest.mark.asyncio
async def test_trading_kill_switch_rbac_and_audit_endpoint(monkeypatch):
    reset_local_kill_switch_for_tests()
    monkeypatch.setenv("AUTOTRADE_ENABLED", "true")
    fake_redis = InMemoryCache()

    import app.core.safety as safety_mod

    async def _get_redis():
        return fake_redis

    monkeypatch.setattr(safety_mod, "get_redis_client", _get_redis)

    org_id = uuid.uuid4()
    user_id = uuid.uuid4()

    viewer_ctx = RequestContext(
        user_id=str(user_id),
        organization_id=str(org_id),
        organization_role="VIEWER",
    )
    admin_ctx = RequestContext(
        user_id=str(user_id),
        organization_id=str(org_id),
        organization_role="ADMIN",
    )

    added: list[object] = []

    class _FakeScalar:
        def __init__(self, items):
            self._items = items

        def scalar(self):
            return len(self._items)

        def scalars(self):
            return self

        def all(self):
            return list(self._items)

    class _FakeDB:
        def add(self, obj):
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()
            added.append(obj)

        async def commit(self):
            return None

        async def rollback(self):
            return None

        async def execute(self, stmt):
            return _FakeScalar(added)

    db = _FakeDB()

    # Non-admin must be denied
    with pytest.raises(HTTPException) as exc:
        await trading_api.trigger_kill_switch(
            request=trading_api.KillSwitchRequest(reason="nope"),
            ctx=viewer_ctx,
            db=db,  # type: ignore[arg-type]
        )
    assert exc.value.status_code == 403

    # Admin can engage and audit log records the event
    resp = await trading_api.trigger_kill_switch(
        request=trading_api.KillSwitchRequest(reason="drill"),
        ctx=admin_ctx,
        db=db,  # type: ignore[arg-type]
    )
    assert resp.active is True
    assert len(added) == 1

    logs = await trading_api.get_audit_log(limit=20, offset=0, ctx=admin_ctx, db=db)  # type: ignore[arg-type]
    assert logs["total"] == 1
    assert logs["entries"][0]["action"] == "KILL_SWITCH_ENGAGED"

    reset_local_kill_switch_for_tests()


# ─── ProviderManager Circuit-Breaker Failover ─────────────────────────────────


@pytest.mark.asyncio
async def test_provider_manager_fast_fails_over_when_breaker_opens(monkeypatch):
    import app.services.ingestion.provider_manager as pm_mod

    fake_redis = InMemoryCache()

    async def _get_redis():
        return fake_redis

    monkeypatch.setattr(pm_mod, "get_redis_client", _get_redis)

    class _FakeSettings:
        CIRCUIT_BREAKER_FAILURE_THRESHOLD = 1
        CIRCUIT_BREAKER_RECOVERY_SECONDS = 60.0

    monkeypatch.setattr(pm_mod, "get_settings", lambda: _FakeSettings())

    primary_name = f"primary-{uuid.uuid4().hex[:6]}"
    secondary_name = f"secondary-{uuid.uuid4().hex[:6]}"
    primary_calls = 0

    class _BrokenProvider:
        name = primary_name

        async def get_quote(self, symbol: str) -> Quote:
            nonlocal primary_calls
            primary_calls += 1
            raise ProviderError("timeout")

    class _HealthyProvider:
        name = secondary_name

        async def get_quote(self, symbol: str) -> Quote:
            return Quote(
                symbol=symbol,
                price=1234.5,
                change=10.0,
                change_pct=0.8,
                volume=1000,
                timestamp=datetime.now(UTC),
            )

    mgr = ProviderManager(providers=[_BrokenProvider(), _HealthyProvider()])
    q1 = await mgr._fetch_and_cache_quote("RELIANCE.NS", "k1")
    assert q1.price == 1234.5
    assert primary_calls == 1

    # Breaker for primary is now OPEN -> second call skips primary entirely
    q2 = await mgr._fetch_and_cache_quote("INFY.NS", "k2")
    assert q2.price == 1234.5
    assert primary_calls == 1
    assert circuit_breakers.snapshots()[f"provider:{primary_name}"]["state"] == "open"


# ─── Backup & Restore Verification Script ─────────────────────────────────────


def test_db_backup_restore_verify_and_remote_guard(tmp_path: Path):
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "db_backup_restore.py"
    spec = importlib.util.spec_from_file_location("db_backup_restore", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["db_backup_restore"] = mod
    spec.loader.exec_module(mod)

    backup = tmp_path / "test.dump"
    backup.write_bytes(b"pgdump-bytes")
    digest = mod._sha256_file(backup)
    mod._manifest_path(backup).write_text(f"{digest}  test.dump\n", encoding="utf-8")

    # Valid manifest passes
    assert mod.cmd_verify(types.SimpleNamespace(backup=str(backup))) == 0

    # Tampered file fails verification
    backup.write_bytes(b"corrupted")
    assert mod.cmd_verify(types.SimpleNamespace(backup=str(backup))) == 1

    # Remote restore refused without explicit confirmation flag
    remote_args = types.SimpleNamespace(
        backup=str(backup),
        url="postgresql://user:pass@prod.supabase.com:5432/postgres",
        confirm_remote_restore=False,
        dry_run=True,
    )
    assert mod.cmd_restore(remote_args) == 2

    # Never leak credentials in host label
    label = mod._safe_host_label("postgresql://admin:supersecret@db.example.com:5432/app")
    assert "supersecret" not in label
    assert label == "db.example.com:5432/app"


def test_db_backup_gfs_retention_and_freshness(tmp_path: Path):
    script_path = Path(__file__).resolve().parents[3] / "scripts" / "db_backup_restore.py"
    spec = importlib.util.spec_from_file_location("db_backup_restore_gfs", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["db_backup_restore_gfs"] = mod
    spec.loader.exec_module(mod)

    # Create 40 daily backup files ending 2026-12-29
    from datetime import timedelta

    end_day = datetime.now(UTC).replace(hour=2, minute=0, second=0, microsecond=0)
    created: list[Path] = []
    for offset in range(40):
        day = end_day - timedelta(days=offset)
        dump = tmp_path / f"neuroquant-{day.strftime('%Y%m%dT%H%M%SZ')}-scheduled.dump"
        dump.write_bytes(b"data")
        mod._manifest_path(dump).write_text("abc  x\n", encoding="utf-8")
        mod._metadata_path(dump).write_text("{}\n", encoding="utf-8")
        created.append(dump)

    keep, delete = mod.select_retained_backups(
        created, keep_daily=7, keep_weekly=4, keep_monthly=12, now=end_day
    )
    assert len(keep) >= 7
    assert len(delete) > 0
    # Newest backup is always retained
    assert created[0] in keep
    # Dry-run must not delete files
    assert (
        mod.cmd_prune(
            types.SimpleNamespace(
                dir=str(tmp_path),
                pattern="*.dump",
                keep_daily=7,
                keep_weekly=4,
                keep_monthly=12,
                dry_run=True,
            )
        )
        == 0
    )
    assert all(p.exists() for p in created)

    # Real prune removes pruned dumps AND companion files
    assert (
        mod.cmd_prune(
            types.SimpleNamespace(
                dir=str(tmp_path),
                pattern="*.dump",
                keep_daily=7,
                keep_weekly=4,
                keep_monthly=12,
                dry_run=False,
            )
        )
        == 0
    )
    for p in delete:
        assert not p.exists()
        assert not mod._manifest_path(p).exists()
        assert not mod._metadata_path(p).exists()
    for p in keep:
        assert p.exists()

    # Freshness fails when backup timestamp is far in the past
    stale_dir = tmp_path / "stale"
    stale_dir.mkdir()
    old_dump = stale_dir / "neuroquant-20200101T000000Z-old.dump"
    old_dump.write_bytes(b"old")
    assert (
        mod.cmd_freshness(
            types.SimpleNamespace(dir=str(stale_dir), pattern="*.dump", max_age_hours=26.0)
        )
        == 1
    )


# ─── Live create_app() Wiring (/health & /metrics) ────────────────────────────


@pytest.mark.asyncio
async def test_create_app_exposes_metrics_and_diagnostic_health(monkeypatch):
    import app.main as main_mod

    app = main_mod.create_app()
    fake_settings = types.SimpleNamespace(
        ENABLE_PROMETHEUS_METRICS=True,
        METRICS_TOKEN="",
        REDIS_URL="",
        is_production=False,
    )
    monkeypatch.setattr(main_mod, "get_settings", lambda: fake_settings)

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        metrics = await ac.get("/metrics")
        assert metrics.status_code == 200
        assert "nq_http_requests_total" in metrics.text
        assert "nq_kill_switch_active" in metrics.text
        assert "nq_cache_operations_total" in metrics.text

        health = await ac.get("/health")
        assert health.status_code == 200
        payload = health.json()
        assert payload["redis"] == "not_configured"
        # Internal diagnostics are redacted from unauthenticated /health.
        assert "circuit_breakers" not in payload
        assert "background_tasks" not in payload
        assert "telemetry" not in payload
        assert "kill_switch_active" in payload

        detailed = await ac.get("/health/detailed")
        assert detailed.status_code in (401, 403)

        # Disabled flag must return 404 cleanly
        fake_settings.ENABLE_PROMETHEUS_METRICS = False
        disabled = await ac.get("/metrics")
        assert disabled.status_code == 404

