"""Unit tests covering Prompt 3 P1 Celery tasks, onboarding, caching, metrics, and health gate."""

from __future__ import annotations

import asyncio
import importlib.util
import sys
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import numpy as np
import pandas as pd
import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]


def _load_deploy_gate():
    script_path = REPO_ROOT / "scripts" / "deploy_health_gate.py"
    spec = importlib.util.spec_from_file_location("deploy_health_gate_p1", script_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


# ─── Backtest multi-symbol & strict date filtering ───────────────────────────


@pytest.mark.asyncio
async def test_backtest_multi_symbol_aggregates_all_symbols_and_filters_dates():
    from app.tasks import backtest_tasks

    job = MagicMock()
    job.id = uuid.uuid4()
    job.user_id = uuid.uuid4()
    job.status = "PENDING"
    job.universe = ["SYM_A", "SYM_B"]
    job.initial_capital = 100000.0
    job.date_from = datetime(2024, 1, 2, tzinfo=UTC)
    job.date_to = datetime(2024, 1, 6, tzinfo=UTC)
    job.strategy_name = ""
    job.strategy_params = {}

    def _inst():
        r = MagicMock()
        obj = MagicMock()
        obj.id = uuid.uuid4()
        r.scalars.return_value.first.return_value = obj
        return r

    def _ohlcv(prices: list[float]):
        r = MagicMock()
        dates = pd.date_range("2024-01-01", periods=len(prices), tz="UTC")
        bars = []
        for dt, px in zip(dates, prices, strict=True):
            b = MagicMock()
            b.timestamp = dt
            b.open = b.high = b.low = b.close = px
            b.volume = 1000
            bars.append(b)
        r.scalars.return_value.all.return_value = bars
        return r

    def _sigs():
        r = MagicMock()
        # Includes out-of-window signal on 2024-01-01 that must be filtered out
        s_old = MagicMock(time=datetime(2024, 1, 1, tzinfo=UTC), signal=1.0, kelly_fraction=0.1)
        s_in = MagicMock(time=datetime(2024, 1, 3, tzinfo=UTC), signal=1.0, kelly_fraction=0.2)
        s_late = MagicMock(time=datetime(2024, 1, 10, tzinfo=UTC), signal=-1.0, kelly_fraction=0.2)
        r.scalars.return_value.all.return_value = [s_old, s_in, s_late]
        return r

    res_job = MagicMock()
    res_job.scalar_one_or_none.return_value = job
    res_claim = MagicMock()
    res_claim.scalar_one_or_none.return_value = job.id

    session = AsyncMock()
    session.execute = AsyncMock(
        side_effect=[
            res_job,
            res_claim,
            _inst(),
            _ohlcv([100, 101, 102, 103, 104, 105, 106]),
            _inst(),
            _ohlcv([200, 202, 204, 206, 208, 210, 212]),
            _sigs(),
            _sigs(),
        ]
    )
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    captured_capitals: list[float] = []
    captured_signals: list[np.ndarray] = []

    class _FakeBT:
        def __init__(self, *, prices, signals, dates, initial_capital, kelly_fraction, target_vol):
            captured_capitals.append(float(initial_capital))
            captured_signals.append(np.asarray(signals, dtype=float))
            self._dates = dates
            self._cap = float(initial_capital)

        def run(self, progress_callback=None):
            n = len(self._dates)
            eq = np.linspace(self._cap, self._cap * 1.1, n)
            pnl = np.zeros(n)
            pnl[-1] = self._cap * 0.1
            return SimpleNamespace(
                equity_curve=eq,
                pnl=pnl,
                daily_returns=np.zeros(n),
                positions=np.ones(n),
                trades_log=[{"date": str(self._dates[0]), "side": "BUY", "qty": 1, "price": 100.0}],
            )

    with (
        patch.object(backtest_tasks, "async_session_factory", return_value=db_cm),
        patch.object(backtest_tasks, "EventDrivenBacktester", _FakeBT),
        patch.object(backtest_tasks, "set_backtest_progress", AsyncMock()),
        patch.object(backtest_tasks, "clear_backtest_progress", AsyncMock()),
        patch.object(backtest_tasks.ws_manager, "broadcast", AsyncMock()),
    ):
        await backtest_tasks.run_backtest_async(str(job.id))

    assert job.status == "DONE"
    # Both symbols executed with half capital each, summed back to full 100k -> 110k
    assert captured_capitals == [50000.0, 50000.0]
    assert job.results["equity_curve"][0]["portfolio_value"] == pytest.approx(100000.0)
    assert job.results["equity_curve"][-1]["portfolio_value"] == pytest.approx(110000.0)
    symbols_traded = {t["symbol"] for t in job.results["trade_log"]}
    assert symbols_traded == {"SYM_A", "SYM_B"}
    # Only the in-window signal (2024-01-03, index 1 of [01-02..01-06]) should be non-zero
    for sig_arr in captured_signals:
        assert list(sig_arr) == [0.0, 1.0, 0.0, 0.0, 0.0]


# ─── Feature tasks UTC timestamp normalization ───────────────────────────────


@pytest.mark.asyncio
async def test_feature_tasks_normalizes_utc_timestamps():
    from app.tasks import feature_tasks

    inst = SimpleNamespace(id=uuid.uuid4(), canonical_symbol="TCS.NS")
    dates = pd.date_range("2024-01-01", periods=40, tz="UTC")
    bars = [
        SimpleNamespace(timestamp=d.to_pydatetime(), open=100 + i * 0.5, high=102 + i * 0.5, low=99 + i * 0.5, close=101 + i * 0.5, volume=1000)
        for i, d in enumerate(dates)
    ]
    news = [
        SimpleNamespace(published_at=datetime(2024, 1, 2, 10, 0, tzinfo=UTC), symbol_id=inst.id, sentiment_score=0.5),
    ]
    regimes = [
        SimpleNamespace(time=datetime(2024, 1, 2, 0, 0), viterbi_state=1, conditional_vol=0.2),  # naive timestamp
    ]

    r_inst = MagicMock()
    r_inst.scalars.return_value.first.return_value = inst
    r_ohlcv = MagicMock()
    r_ohlcv.scalars.return_value.all.return_value = bars
    r_news = MagicMock()
    r_news.scalars.return_value.all.return_value = news
    r_reg = MagicMock()
    r_reg.scalars.return_value.all.return_value = regimes
    r_exist = MagicMock()
    r_exist.scalars.return_value.all.return_value = []

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[r_inst, r_ohlcv, r_news, r_reg, r_exist])
    session.add = MagicMock()
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    with patch.object(feature_tasks, "async_session_factory", return_value=db_cm):
        out = await feature_tasks._build_feature_vectors_async("TCS.NS")

    assert out["status"] == "success"
    assert out["count"] > 0


# ─── Upstox instrument tasks hygiene ─────────────────────────────────────────


def test_upstox_instrument_task_inherits_retrying_dlq():
    from app.tasks.base import RetryingDLQTask
    from app.tasks.upstox_instrument_tasks import sync_upstox_instruments

    assert isinstance(sync_upstox_instruments, RetryingDLQTask)


# ─── Autotrade tasks: caching, rollback on failure, RetryingDLQTask ──────────


@pytest.mark.asyncio
async def test_autotrade_caches_per_tick_and_rolls_back_on_order_failure():
    from app.tasks import autotrade_tasks
    from app.tasks.base import RetryingDLQTask

    assert isinstance(autotrade_tasks.run_autotrade_scan, RetryingDLQTask)

    setting = SimpleNamespace(
        id=uuid.uuid4(),
        user_id=uuid.uuid4(),
        watchlist_id=1,
        min_confidence=50.0,
        max_open_positions=5,
        risk_per_trade_pct=0.1,
        last_scan_at=None,
        last_scan_result=None,
    )

    r_syms = MagicMock()
    r_syms.scalars.return_value.all.return_value = ["RELIANCE.NS"]
    r_count = MagicMock()
    r_count.scalar_one.return_value = 0
    r_pos = MagicMock()
    r_pos.scalar_one_or_none.return_value = None
    r_set = MagicMock()
    r_set.scalar_one_or_none.return_value = setting

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[r_syms, r_count, r_pos, r_set])
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    pred_mock = AsyncMock(
        return_value={"is_computed": True, "ensemble": {"direction": "BUY", "confidence": 0.9}}
    )
    quote_mock = AsyncMock(
        return_value={"price": 100.0, "timestamp": datetime.now(UTC).isoformat()}
    )
    wallet_mock = AsyncMock(return_value=SimpleNamespace(balance=10000.0, locked_margin=0.0))

    pred_cache: dict = {}
    quote_cache: dict = {}
    with (
        patch.object(autotrade_tasks, "async_session_factory", return_value=db_cm),
        patch.object(autotrade_tasks, "get_full_prediction", pred_mock),
        patch.object(autotrade_tasks.MarketDataService, "get_quote", quote_mock),
        patch.object(autotrade_tasks.PaperTradingService, "get_or_create_wallet", wallet_mock),
        patch.object(
            autotrade_tasks.BrokerAdapter,
            "place_order",
            AsyncMock(side_effect=RuntimeError("db constraint")),
        ),
    ):
        res = await autotrade_tasks._scan_one_user(
            setting, prediction_cache=pred_cache, quote_cache=quote_cache
        )

    assert pred_mock.await_args.kwargs == {}
    assert "bypass_cache" not in pred_mock.await_args.kwargs
    session.rollback.assert_awaited_once()
    assert len(res["skipped"]) == 1
    assert "order rejected" in res["skipped"][0]["reason"]


# ─── Prediction tasks return keys & shared worker event-loop helper ──────────


def test_prediction_tasks_returns_real_extracted_keys():
    from app.tasks import prediction_tasks

    sample = {
        "ensemble": {"raw_ensemble": 0.42, "confidence": 0.81},
        "quantile": {"p50_return": 0.035},
        "regime": {"regime": "bull"},
        "data_source": "canonical_db",
    }
    with (
        patch("app.services.prediction_engine.get_full_prediction", AsyncMock(return_value=sample)),
        patch.object(prediction_tasks, "_store_prediction"),
        patch.object(prediction_tasks, "_broadcast_prediction"),
    ):
        out = prediction_tasks._run_single_prediction("RELIANCE.NS")

    assert out["signal"] == pytest.approx(0.42)
    assert out["raw_signal"] == pytest.approx(0.42)
    assert out["p50_return"] == pytest.approx(0.035)
    assert out["confidence"] == pytest.approx(0.81)
    assert out["regime"] == "bull"
    assert out["data_source"] == "canonical_db"


# ─── Email sweeper recovers stuck 'sending' jobs ─────────────────────────────


@pytest.mark.asyncio
async def test_email_sweeper_includes_sending_and_pending():
    from app.tasks import email_tasks

    captured_stmt = {}
    job = SimpleNamespace(
        id=uuid.uuid4(),
        to_email="a@example.com",
        template="welcome",
        payload_json='{"name":"Test"}',
        updated_at=datetime(2024, 1, 1, tzinfo=UTC),
    )
    res_jobs = MagicMock()
    res_jobs.scalars.return_value.all.return_value = [job]

    session = AsyncMock()

    async def _exec(stmt):
        captured_stmt["sql"] = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        return res_jobs

    session.execute = AsyncMock(side_effect=_exec)
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    delay_mock = MagicMock()
    with (
        patch.object(email_tasks, "async_session_factory", return_value=db_cm),
        patch.object(email_tasks.send_email_task, "delay", delay_mock),
    ):
        count = await email_tasks._sweep_stuck_email_jobs()

    assert count == 1
    assert "'sending'" in captured_stmt["sql"]
    assert "'pending'" in captured_stmt["sql"]
    delay_mock.assert_called_once()


# ─── Onboarding persists preferences & onboarding_completed ──────────────────


@pytest.mark.asyncio
async def test_onboarding_persists_fields_and_surfaces_org_error():
    from fastapi import HTTPException

    from app.api.v1.onboarding import OnboardingRequest, complete_onboarding
    from app.core.security import RequestContext

    user = SimpleNamespace(
        id=uuid.uuid4(),
        full_name="Old Name",
        preferences=None,
        onboarding_completed=False,
    )
    org = SimpleNamespace(id=uuid.uuid4(), name="Old Org")
    ctx = RequestContext(user_id=str(user.id), organization_id=str(org.id))
    payload = OnboardingRequest(
        profile={"full_name": "New Name"},
        organization={"name": "Quant Lab"},
        marketPrefs={"exchange": "NSE"},
        workspace={"theme": "dark"},
    )

    r_user = MagicMock()
    r_user.scalar_one_or_none.return_value = user
    r_org = MagicMock()
    r_org.scalar_one_or_none.return_value = org

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[r_user, r_org])

    out = await complete_onboarding(payload=payload, ctx=ctx, db=session)
    assert out["onboarding_completed"] is True
    assert user.onboarding_completed is True
    assert user.preferences == {"market_prefs": {"exchange": "NSE"}, "workspace": {"theme": "dark"}}
    assert org.name == "Quant Lab"

    # Error updating org must NOT be swallowed silently
    session_err = AsyncMock()
    session_err.execute = AsyncMock(side_effect=[r_user, RuntimeError("org db error")])
    with pytest.raises(HTTPException) as exc:
        await complete_onboarding(payload=payload, ctx=ctx, db=session_err)
    assert exc.value.status_code == 500
    session_err.rollback.assert_awaited_once()


# ─── Metrics multiprocess_mode & mark_process_dead ───────────────────────────


def test_metrics_gauges_have_multiprocess_mode_and_mark_process_dead(monkeypatch, tmp_path):
    from app.core import metrics

    for name in (
        "HTTP_REQUESTS_IN_FLIGHT",
        "CIRCUIT_BREAKER_STATE",
        "BACKGROUND_TASKS_ACTIVE",
        "CACHE_OPERATIONS_TOTAL",
        "CACHE_HIT_RATIO",
        "WS_ACTIVE_CONNECTIONS",
        "KILL_SWITCH_ACTIVE",
        "DLQ_DEPTH",
    ):
        gauge = getattr(metrics, name)
        assert gauge._multiprocess_mode in ("livesum", "liveall", "livemax", "livemin", "livemostrecent")

    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(tmp_path))
    with patch.object(metrics._prom_multiprocess, "mark_process_dead") as mock_dead:
        metrics.mark_process_dead(4242)
    mock_dead.assert_called_once_with(4242)


# ─── Deploy health gate allows external provider degradation ─────────────────


def test_deploy_health_gate_does_not_rollback_on_provider_only_degradation():
    gate = _load_deploy_gate()
    ok, reason = gate._check_health_payload(
        {"status": "degraded", "db": "ok", "redis": "ok", "providers": "degraded"}
    )
    assert ok is True
    assert reason == "ok_provider_degraded"

    # Core DB failure must still fail
    ok_db, reason_db = gate._check_health_payload(
        {"status": "degraded", "db": "unhealthy", "redis": "ok", "providers": "degraded"}
    )
    assert ok_db is False
    assert "database" in reason_db

    # Core Redis in-memory fallback must still fail
    ok_redis, reason_redis = gate._check_health_payload(
        {"status": "degraded", "db": "ok", "redis": "degraded_in_memory_fallback", "providers": "degraded"}
    )
    assert ok_redis is False
    assert "redis" in reason_redis


# ─── Sentiment bounded concurrency ───────────────────────────────────────────


@pytest.mark.asyncio
async def test_sentiment_tasks_scrapes_with_bounded_concurrency():
    from app.tasks import sentiment_tasks

    in_flight = 0
    peak_in_flight = 0

    class _FakeAnalyzer:
        def initialize(self):
            return None

        def scrape_market_news(self):
            return []

        def scrape_google_news(self, query: str):
            nonlocal in_flight, peak_in_flight
            in_flight += 1
            peak_in_flight = max(peak_in_flight, in_flight)
            import time

            time.sleep(0.03)
            in_flight -= 1
            return []

        def analyze_sentiment_batch(self, texts):
            return []

    instruments = [
        SimpleNamespace(id=uuid.uuid4(), canonical_symbol=f"SYM{i}.NS", display_name=f"Sym {i}")
        for i in range(12)
    ]
    r_inst = MagicMock()
    r_inst.scalars.return_value.all.return_value = instruments
    r_news = MagicMock()
    r_news.scalars.return_value.all.return_value = []

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[r_inst, r_news])
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    with (
        patch.object(sentiment_tasks, "async_session_factory", return_value=db_cm),
        patch.object(sentiment_tasks, "FinBERTSentimentAnalyzer", _FakeAnalyzer),
    ):
        out = await sentiment_tasks._update_news_sentiment_async()

    assert out["status"] == "success"
    assert peak_in_flight <= 5
    _ = asyncio.sleep


# ─── Caching & HTTP client hygiene ───────────────────────────────────────────


def test_no_adhoc_httpx_async_clients_outside_shared_registry():
    app_root = REPO_ROOT / "backend" / "app"
    offenders = []
    for path in app_root.rglob("*.py"):
        if path.name == "http_client.py":
            continue
        if "httpx.AsyncClient(" in path.read_text(encoding="utf-8"):
            offenders.append(str(path.relative_to(REPO_ROOT)))
    assert offenders == []


@pytest.mark.asyncio
async def test_redis_client_reads_redis_url_lazily(monkeypatch):
    from app.database import redis_client as rc

    fake_settings = SimpleNamespace(
        REDIS_URL="",
        REDIS_MAX_CONNECTIONS=10,
        REDIS_CONNECT_TIMEOUT=1.0,
        REDIS_SOCKET_TIMEOUT=2.0,
        REDIS_FALLBACK_RETRY_SECONDS=15.0,
    )
    state = rc._get_loop_state()
    orig_client, orig_until = state.client, state.fallback_until_mono
    try:
        state.client = None
        state.fallback_until_mono = 0.0
        with patch.object(rc, "get_settings", return_value=fake_settings):
            client = await rc._redis_pool_singleton()
        assert isinstance(client, rc.InMemoryCache)
    finally:
        state.client = orig_client
        state.fallback_until_mono = orig_until


def test_k8s_network_policies_allow_ingress_and_prometheus_scrape():
    import yaml

    netpol_path = REPO_ROOT / "infrastructure" / "k8s" / "network-policies.yaml"
    docs = list(yaml.safe_load_all(netpol_path.read_text(encoding="utf-8")))
    by_name = {d["metadata"]["name"]: d for d in docs if d}

    # Backend must allow both Prometheus scrape AND Ingress/frontend traffic on 7860
    assert "backend-allow-prometheus-scrape" in by_name
    assert "backend-allow-ingress-and-frontend" in by_name
    assert "workers-allow-prometheus-scrape" in by_name

    ingress_pol = by_name["backend-allow-ingress-and-frontend"]
    ingress_ports = [p["port"] for rule in ingress_pol["spec"]["ingress"] for p in rule["ports"]]
    assert 7860 in ingress_ports
    sources = ingress_pol["spec"]["ingress"][0]["from"]
    assert any(
        s.get("namespaceSelector", {}).get("matchLabels", {}).get("kubernetes.io/metadata.name")
        == "ingress-nginx"
        for s in sources
    )
    assert any(
        s.get("podSelector", {}).get("matchLabels", {}).get("app") == "frontend" for s in sources
    )

    prom_backend_ports = [
        p["port"]
        for rule in by_name["backend-allow-prometheus-scrape"]["spec"]["ingress"]
        for p in rule["ports"]
    ]
    assert 7860 in prom_backend_ports

    prom_worker_ports = [
        p["port"]
        for rule in by_name["workers-allow-prometheus-scrape"]["spec"]["ingress"]
        for p in rule["ports"]
    ]
    assert 9100 in prom_worker_ports


@pytest.mark.asyncio
async def test_backtest_strategy_dispatch_uses_registry_signature():
    from app.tasks import backtest_tasks
    from research.strategies.base import StrategySignal, TradeDirection

    job = MagicMock()
    job.id = uuid.uuid4()
    job.user_id = uuid.uuid4()
    job.status = "PENDING"
    job.universe = ["SYM_A"]
    job.initial_capital = 100000.0
    job.date_from = datetime(2024, 1, 1, tzinfo=UTC)
    job.date_to = datetime(2024, 1, 5, tzinfo=UTC)
    job.strategy_name = "mock_strat"
    job.strategy_params = {"adx_threshold": 25}

    r_job = MagicMock()
    r_job.scalar_one_or_none.return_value = job
    r_claim = MagicMock()
    r_claim.scalar_one_or_none.return_value = job.id
    r_inst = MagicMock()
    r_inst.scalars.return_value.first.return_value = SimpleNamespace(id=uuid.uuid4())
    dates = pd.date_range("2024-01-01", periods=5, tz="UTC")
    r_ohlcv = MagicMock()
    r_ohlcv.scalars.return_value.all.return_value = [
        SimpleNamespace(timestamp=d, open=100 + i, high=102 + i, low=99 + i, close=101 + i, volume=1000)
        for i, d in enumerate(dates)
    ]
    r_sigs = MagicMock()
    r_sigs.scalars.return_value.all.return_value = []

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[r_job, r_claim, r_inst, r_ohlcv, r_sigs])
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    captured_signals: list[float] = []
    captured_params: dict = {}

    class _FakeStrategy:
        def reset(self) -> None:
            return None

        def compute_indicators(self, df: pd.DataFrame) -> pd.DataFrame:
            return df

        def generate_signals(self, df: pd.DataFrame, bar_index: int) -> list[StrategySignal]:
            if bar_index == 1:
                return [
                    StrategySignal(
                        bar_index=1,
                        direction=TradeDirection.LONG,
                        entry_price=102.0,
                        stop_loss=99.0,
                        take_profit=108.0,
                    )
                ]
            if bar_index == 3:
                return [
                    StrategySignal(
                        bar_index=3,
                        direction=TradeDirection.SHORT,
                        entry_price=104.0,
                        stop_loss=107.0,
                        take_profit=98.0,
                    )
                ]
            return []

    def _fake_get_strategy(name: str, params: dict | None = None):
        captured_params["name"] = name
        captured_params["params"] = params
        return _FakeStrategy()

    class _FakeBT:
        def __init__(self, *, prices, signals, dates, initial_capital, kelly_fraction, target_vol):
            captured_signals.extend(float(x) for x in signals)
            self._n = len(dates)
            self._cap = float(initial_capital)

        def run(self, progress_callback=None):
            return SimpleNamespace(
                equity_curve=np.full(self._n, self._cap),
                pnl=np.zeros(self._n),
                daily_returns=np.zeros(self._n),
                positions=np.zeros(self._n),
                trades_log=[],
            )

    with (
        patch.object(backtest_tasks, "async_session_factory", return_value=db_cm),
        patch.object(backtest_tasks, "EventDrivenBacktester", _FakeBT),
        patch.object(backtest_tasks, "set_backtest_progress", AsyncMock()),
        patch.object(backtest_tasks, "clear_backtest_progress", AsyncMock()),
        patch.object(backtest_tasks.ws_manager, "broadcast", AsyncMock()),
        patch("research.strategies.registry.get_strategy", _fake_get_strategy),
    ):
        await backtest_tasks.run_backtest_async(str(job.id))

    assert job.status == "DONE"
    assert captured_params == {"name": "mock_strat", "params": {"adx_threshold": 25}}
    assert captured_signals == [0.0, 1.0, 0.0, -1.0, 0.0]


@pytest.mark.asyncio
async def test_feature_tasks_skips_null_sentiment_scores():
    from app.tasks import feature_tasks

    inst = SimpleNamespace(id=uuid.uuid4(), canonical_symbol="INFY.NS")
    dates = pd.date_range("2024-01-01", periods=40, tz="UTC")
    bars = [
        SimpleNamespace(
            timestamp=d.to_pydatetime(),
            open=100 + i,
            high=102 + i,
            low=99 + i,
            close=101 + i,
            volume=1000,
        )
        for i, d in enumerate(dates)
    ]
    news = [
        SimpleNamespace(
            published_at=datetime(2024, 1, 2, 10, 0, tzinfo=UTC),
            symbol_id=inst.id,
            sentiment_score=None,
        ),
        SimpleNamespace(
            published_at=datetime(2024, 1, 3, 10, 0, tzinfo=UTC),
            symbol_id=inst.id,
            sentiment_score=0.4,
        ),
    ]

    r_inst = MagicMock()
    r_inst.scalars.return_value.first.return_value = inst
    r_ohlcv = MagicMock()
    r_ohlcv.scalars.return_value.all.return_value = bars
    r_news = MagicMock()
    r_news.scalars.return_value.all.return_value = news
    r_reg = MagicMock()
    r_reg.scalars.return_value.all.return_value = []
    r_exist = MagicMock()
    r_exist.scalars.return_value.all.return_value = []

    session = AsyncMock()
    session.execute = AsyncMock(side_effect=[r_inst, r_ohlcv, r_news, r_reg, r_exist])
    session.add = MagicMock()
    db_cm = AsyncMock()
    db_cm.__aenter__.return_value = session
    db_cm.__aexit__.return_value = False

    with patch.object(feature_tasks, "async_session_factory", return_value=db_cm):
        out = await feature_tasks._build_feature_vectors_async("INFY.NS")

    assert out["status"] == "success"
    assert out["count"] > 0

