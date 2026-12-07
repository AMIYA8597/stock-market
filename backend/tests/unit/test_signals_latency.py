"""Signals latency: shared, non-cancelled predictions and batched history prewarm.

Production (2026-12-07): /signals/bulk for 50 symbols took 21-25 s and every
symbol hit its 4 s timeout, which cancelled the computation, so the prediction
cache was never filled. These tests pin the fixed behaviour.
"""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

from app.services import prediction_engine
from app.services.intelligence_service import IntelligenceService
from app.services.market_data_service import MarketDataService


def _computed(symbol: str) -> dict:
    return {
        "symbol": symbol,
        "is_computed": True,
        "current_price": 100.0,
        "ensemble": {"raw_ensemble": 0.5, "confidence": 0.8, "direction": "BUY"},
        "forecast": [],
    }


@pytest.mark.asyncio
async def test_timeout_returns_computing_and_does_not_cancel_work():
    finished: list[str] = []

    async def slow(symbol, **_kwargs):
        await asyncio.sleep(0.3)
        finished.append(symbol)
        return _computed(symbol)

    service = IntelligenceService()
    with patch("app.services.intelligence_service.get_full_prediction", slow):
        first = await service.get_signal("SLOWSYM", timeout=0.05)
        assert first.is_fallback is True
        assert first.fallback_reason == "computing"

        # The shared computation keeps running after the deadline...
        await asyncio.sleep(0.4)
        assert finished == ["SLOWSYM"]

        # ...and a second concurrent caller reuses one task, not a new one.
        a, b = await asyncio.gather(
            service.get_signal("SLOWSYM2", timeout=1.0),
            service.get_signal("SLOWSYM2", timeout=1.0),
        )
    assert finished.count("SLOWSYM2") == 1
    assert a.is_fallback is False and b.is_fallback is False
    assert a.ensemble.signal == "STRONG_BUY"


@pytest.mark.asyncio
async def test_bulk_respects_overall_deadline():
    async def never_fast(symbol, **_kwargs):
        await asyncio.sleep(5)
        return _computed(symbol)

    service = IntelligenceService()
    symbols = [f"BULK{i}" for i in range(50)]
    with (
        patch("app.services.intelligence_service.get_full_prediction", never_fast),
        patch.object(IntelligenceService, "BULK_DEADLINE_SECONDS", 1.0),
    ):
        started = time.perf_counter()
        res = await service.get_bulk_signals(symbols)
        elapsed = time.perf_counter() - started

    assert len(res) == 50
    assert elapsed < 2.5
    assert all(r.is_fallback and r.fallback_reason == "computing" for r in res)
    for task in list(prediction_engine._inflight_predictions.values()):
        task.cancel()


@pytest.mark.asyncio
async def test_insufficient_data_is_labelled_no_data():
    async def no_data(symbol, **_kwargs):
        raise ValueError(f"Insufficient OHLCV data for {symbol} (need at least 60 rows)")

    service = IntelligenceService()
    with patch("app.services.intelligence_service.get_full_prediction", no_data):
        res = await service.get_signal("NODATA", timeout=1.0)
    assert res.is_fallback is True
    assert res.fallback_reason == "no_data"


@pytest.mark.asyncio
async def test_prewarm_daily_history_parses_batched_download():
    idx = pd.date_range("2025-01-01", periods=80, freq="D", tz="Asia/Kolkata")
    cols = pd.MultiIndex.from_product(
        [["AAA.NS", "BBB.NS"], ["Open", "High", "Low", "Close", "Volume"]]
    )
    data = pd.DataFrame(np.ones((80, 10)), index=idx, columns=cols)
    data[("BBB.NS", "Close")] = np.nan  # BBB has no data -> must stay uncached

    calls: list[list[str]] = []

    def fake_download(tickers, **_kwargs):
        calls.append(list(tickers))
        return data

    MarketDataService._daily_history_frames.clear()
    with (
        patch("app.core.test_state.is_test_mode", return_value=False),
        patch("app.services.market_data_service.yf.download", fake_download),
    ):
        count = await MarketDataService.prewarm_daily_history(["AAA", "BBB"])
        again = await MarketDataService.prewarm_daily_history(["AAA"])

    assert count == 1
    assert again == 0  # fresh cache entry, no second download
    assert calls == [["AAA.NS", "BBB.NS"]]
    frame = MarketDataService.prewarmed_daily_history("AAA")
    assert frame is not None and len(frame) == 80
    assert list(frame.columns) == ["time", "open", "high", "low", "close", "volume"]
    assert frame["time"].dt.tz is None
    assert MarketDataService.prewarmed_daily_history("BBB") is None
    MarketDataService._daily_history_frames.clear()


@pytest.mark.asyncio
async def test_none_valued_model_fields_do_not_break_signal():
    # Production 2026-12-07: a finished prediction had gnn.spillover_risk=None,
    # float(None) raised, and the whole /signals/bulk returned 500.
    async def with_nones(symbol, **_kwargs):
        out = _computed(symbol)
        out["ensemble"]["gnn"] = {"spillover_risk": None, "embedding_norm": None}
        out["ensemble"]["kelly"] = None
        return out

    service = IntelligenceService()
    with patch("app.services.intelligence_service.get_full_prediction", with_nones):
        res = await service.get_signal("NONEFIELDS", timeout=1.0)
    assert res.is_fallback is False
    assert res.models["gnn"].spillover_risk == 0.0
    assert res.ensemble.kelly_fraction == 0.0


@pytest.mark.asyncio
async def test_one_malformed_prediction_does_not_fail_bulk():
    async def mixed(symbol, **_kwargs):
        out = _computed(symbol)
        if symbol == "BADSYM":
            out["ensemble"]["model_weights"] = {"tft": None}  # unusable weights
        return out

    service = IntelligenceService()
    with patch("app.services.intelligence_service.get_full_prediction", mixed):
        res = await service.get_bulk_signals(["GOODSYM", "BADSYM"])
    by_symbol = {r.symbol: r for r in res}
    assert by_symbol["GOODSYM"].is_fallback is False
    assert by_symbol["BADSYM"].is_fallback is True
    assert by_symbol["BADSYM"].fallback_reason == "unavailable"
