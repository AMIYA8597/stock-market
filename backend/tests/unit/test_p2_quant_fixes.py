"""Focused unit tests verifying Prompt 5 P2 quant, ML, optimizer, and risk fixes."""

from __future__ import annotations

from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from app.core.config import Settings
from research.backtesting.strategy_runner import StrategyBacktester
from research.feature_engineering.api import build_features
from research.models.ensemble.meta_learner import EnsembleMetaLearner
from research.models.lightgbm_model.classifier import LightGBMDirectionalClassifier
from research.models.xgboost_model.classifier import XGBoostDirectionalClassifier
from research.portfolio.cvar_optimization import optimize_cvar
from research.portfolio.hrp import hrp_weights
from research.portfolio.mean_variance import ledoit_wolf_shrinkage, optimize_mean_variance
from research.risk.research_config import (
    COST_AWARE_MONTHLY_CONFIG,
    COST_AWARE_WEEKLY_CONFIG,
    DailyLossCircuitBreaker,
)
from research.strategies.base import Strategy, StrategySignal, TradeDirection
from research.strategies.ema_cross_vwap_adx import EMACrossVWAPADXStrategy


def _make_ohlcv(n: int = 80) -> pd.DataFrame:
    idx = pd.date_range("2024-01-01", periods=n, freq="B")
    close = np.linspace(100.0, 120.0, n)
    return pd.DataFrame(
        {
            "time": idx,
            "open": close - 0.5,
            "high": close + 1.0,
            "low": close - 1.0,
            "close": close,
            "volume": np.full(n, 50_000.0),
        },
        index=idx,
    )


class _OneShotLongStrategy(Strategy):
    name = "one_shot_long"

    @classmethod
    def default_params(cls):
        return {"min_lots": 1.0, "max_lots": 100.0, "point_value": 1.0}

    def generate_signals(self, df: pd.DataFrame, bar_index: int) -> list[StrategySignal]:
        if bar_index == 5:
            price = float(df["close"].iloc[bar_index])
            return [
                StrategySignal(
                    bar_index=bar_index,
                    direction=TradeDirection.LONG,
                    entry_price=price,
                    stop_loss=price - 5.0,
                    take_profit=price + 5.0,
                    risk_per_trade=50.0,
                )
            ]
        return []


def test_strategy_runner_no_double_deduction_of_entry_cost() -> None:
    df = _make_ohlcv(40)
    bt = StrategyBacktester(
        strategy=_OneShotLongStrategy(),
        df=df,
        initial_capital=100_000.0,
        slippage_pct=0.0005,
        is_delivery=True,
        cost_model="indian",
    )
    res = bt.run()
    assert res.total_trades >= 1
    assert res.total_cost > 0.0
    expected_final = res.initial_capital + sum(t.pnl_net for t in res.trades)
    assert res.final_equity == pytest.approx(expected_final, abs=1e-6)


def test_ema_cross_does_not_deadlock_without_fill() -> None:
    strat = EMACrossVWAPADXStrategy(params={"adx_threshold": 0.0})
    n = 60
    idx = pd.date_range("2024-01-01", periods=n, freq="h")
    # Rising close to cross EMA fast above slow and trigger breakout on next bar
    close = np.concatenate([np.linspace(100, 95, 30), np.linspace(96, 120, 30)])
    df = pd.DataFrame(
        {
            "open": close - 0.2,
            "high": close + 1.0,
            "low": close - 0.5,
            "close": close,
            "volume": np.full(n, 1000.0),
        },
        index=idx,
    )
    df = strat.compute_indicators(df)
    emitted = []
    for i in range(len(df)):
        emitted.extend(strat.generate_signals(df, i))

    # Even if signals were emitted without on_fill being called, strategy must not lock in_trade=True
    assert strat._state.get("in_trade", False) is False
    if emitted:
        strat.on_fill(emitted[0].bar_index, emitted[0].entry_price, emitted[0].direction)
        assert strat._state["in_trade"] is True
        strat.on_exit(emitted[0].bar_index + 1, emitted[0].take_profit, "TP")
        assert strat._state["in_trade"] is False


def test_meta_learner_date_purged_splits_are_strictly_chronological() -> None:
    dates = pd.date_range("2024-01-01", periods=40, freq="B")
    rows = []
    # Deliberately interleave symbols in reverse order (stock B before stock A)
    for sym in ("B.NS", "A.NS"):
        for d in dates:
            rows.append(
                {
                    "date": d,
                    "symbol": sym,
                    "technical": 0.1,
                    "pattern": 0.0,
                    "momentum": 0.2,
                    "regime": 1.0,
                    "xgboost": 0.1,
                    "sentiment": 0.0,
                }
            )
    X = pd.DataFrame(rows)
    order = np.argsort(pd.to_datetime(X["date"]).to_numpy(), kind="mergesort")
    X_sorted = X.iloc[order].reset_index(drop=True)
    splits = EnsembleMetaLearner._build_date_purged_splits(X_sorted, n_splits=3, gap_dates=3)
    assert len(splits) > 0
    for tr_idx, te_idx in splits:
        assert pd.to_datetime(X_sorted.iloc[tr_idx]["date"]).max() < pd.to_datetime(
            X_sorted.iloc[te_idx]["date"]
        ).min()


def test_build_features_runs_validate_causality_in_backtest_mode() -> None:
    df = _make_ohlcv(40)
    with patch(
        "research.feature_engineering.pipeline.FeaturePipeline.validate_causality"
    ) as mock_val:
        build_features(df, mode="backtest")
        mock_val.assert_called_once()


def test_xgboost_feature_names_and_lgbm_persistence(tmp_path) -> None:
    xgb_clf = XGBoostDirectionalClassifier()
    assert "sentiment_mom_3" in xgb_clf.features
    assert "ewma_garch_vol" in xgb_clf.features
    assert "sentiment_momentum_3d" not in xgb_clf.features
    assert "garch_vol" not in xgb_clf.features

    rng = np.random.default_rng(42)
    X = pd.DataFrame(rng.normal(size=(80, 3)), columns=["f1", "f2", "f3"])
    y = pd.Series((X["f1"] + 0.2 * rng.normal(size=80) > 0).astype(int))
    lgb_clf = LightGBMDirectionalClassifier(n_estimators=10, max_depth=2, calibration="sigmoid")
    lgb_clf.fit(X, y)
    path = tmp_path / "lgb.joblib"
    lgb_clf.save(str(path))
    loaded = LightGBMDirectionalClassifier.load(str(path))
    assert loaded.base_model is not None
    assert len(loaded.get_feature_importances()) == 3


def test_portfolio_optimizers_respect_constraints_and_zero_var() -> None:
    rng = np.random.default_rng(7)
    rets = rng.normal(0.001, 0.02, size=(120, 8))
    max_w = 0.20

    w_cvar = optimize_cvar(rets, alpha=0.95, max_weight=max_w)
    assert np.isclose(w_cvar.sum(), 1.0, atol=1e-6)
    assert np.all(w_cvar >= -1e-12)
    assert np.all(w_cvar <= max_w + 1e-6)

    cov = ledoit_wolf_shrinkage(rets)
    exp_ret = np.array([0.5, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])
    w_mv = optimize_mean_variance(exp_ret, cov, risk_aversion=1.0, max_weight=max_w)
    assert np.isclose(w_mv.sum(), 1.0, atol=1e-6)
    assert np.all(w_mv >= -1e-12)
    assert np.all(w_mv <= max_w + 1e-6)

    # Zero-variance asset column must not produce NaNs or weights outside [0, 1]
    rets_zero = np.column_stack([rets, np.zeros(len(rets))])
    w_hrp = hrp_weights(rets_zero)
    assert np.all(np.isfinite(w_hrp))
    assert np.all(w_hrp >= 0.0) and np.all(w_hrp <= 1.0)
    assert np.isclose(w_hrp.sum(), 1.0, atol=1e-6)


def test_cost_aware_config_and_circuit_breaker() -> None:
    assert COST_AWARE_WEEKLY_CONFIG.horizon_days == 5
    assert COST_AWARE_MONTHLY_CONFIG.horizon_days == 21
    assert COST_AWARE_WEEKLY_CONFIG.round_trip_cost_pct > 0.003
    assert COST_AWARE_WEEKLY_CONFIG.should_trade_meta_label(0.001) is False
    assert COST_AWARE_WEEKLY_CONFIG.should_trade_meta_label(0.015) is True

    signals = COST_AWARE_WEEKLY_CONFIG.apply_ltt_abstention(np.array([0.51, 0.70, 0.25]), tau_star=0.60)
    assert signals.tolist() == [0, 1, -1]

    cb = DailyLossCircuitBreaker(max_daily_loss_pct=0.02)
    assert cb.check_equity(100_000.0) is True
    assert cb.check_equity(98_500.0) is True
    assert cb.check_equity(97_900.0) is False
    assert cb.check_equity(99_500.0) is False  # stays halted until session reset
    cb.reset_session(99_500.0)
    assert cb.check_equity(99_000.0) is True


def test_paper_trading_hard_locks() -> None:
    s = Settings(ENVIRONMENT="development")
    assert s.PAPER_TRADING_ONLY is True
    assert s.LIVE_ORDER_EXECUTION_ENABLED is False
    with pytest.raises(ValueError, match="PAPER_TRADING_ONLY"):
        Settings(ENVIRONMENT="development", PAPER_TRADING_ONLY=False)
    with pytest.raises(ValueError, match="LIVE_ORDER_EXECUTION_ENABLED"):
        Settings(ENVIRONMENT="development", LIVE_ORDER_EXECUTION_ENABLED=True)
