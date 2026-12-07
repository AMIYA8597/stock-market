"""One-request yfinance prewarm for batch quotes (watchlist of ~50 symbols)."""

from __future__ import annotations

import pandas as pd
import pytest

from app.services.market_data_service import MarketDataService as M


def _frame(closes: dict[str, list[float]]) -> pd.DataFrame:
    idx = pd.to_datetime(["2026-12-04", "2026-12-07"])
    parts = {}
    for yf_sym, (prev, last) in closes.items():
        parts[yf_sym] = pd.DataFrame(
            {"Open": [prev, last], "High": [prev, last], "Low": [prev, last],
             "Close": [prev, last], "Volume": [100, 200]},
            index=idx,
        )
    return pd.concat(parts, axis=1)


@pytest.fixture(autouse=True)
def clean_cache():
    M._quote_cache.clear()
    yield
    M._quote_cache.clear()


async def test_prewarm_caches_all_symbols_from_one_download(monkeypatch):
    calls = []

    def fake_download(**kw):
        calls.append(kw["tickers"])
        return _frame({"RELIANCE.NS": [1341.6, 1339.0], "TCS.NS": [2600.0, 2664.6]})

    monkeypatch.setattr("yfinance.download", fake_download)
    n = await M._yfinance_batch_prewarm(["RELIANCE", "TCS"])
    assert n == 2
    assert len(calls) == 1 and sorted(calls[0]) == ["RELIANCE.NS", "TCS.NS"]
    q = M._quote_cache["RELIANCE"][1]
    assert q["price"] == 1339.0
    assert q["previous_close"] == 1341.6
    assert q["change"] == round(1339.0 - 1341.6, 2)
    assert q["source"] == "yfinance"


async def test_prewarm_skips_symbols_yahoo_has_no_data_for(monkeypatch):
    frame = _frame({"RELIANCE.NS": [1341.6, 1339.0], "TATAMOTORS.NS": [0.0, 0.0]})
    frame[("TATAMOTORS.NS", "Close")] = float("nan")
    monkeypatch.setattr("yfinance.download", lambda **kw: frame)
    n = await M._yfinance_batch_prewarm(["RELIANCE", "TATAMOTORS"])
    assert n == 1
    assert "TATAMOTORS" not in M._quote_cache


async def test_prewarm_failure_is_non_fatal(monkeypatch):
    def boom(**kw):
        raise RuntimeError("yahoo blocked")

    monkeypatch.setattr("yfinance.download", boom)
    assert await M._yfinance_batch_prewarm(["RELIANCE", "TCS"]) == 0
    assert M._quote_cache == {}


async def test_prewarm_skips_fresh_cache_entries(monkeypatch):
    import time

    M._quote_cache["RELIANCE"] = (time.monotonic(), {"price": 1.0})
    M._quote_cache["TCS"] = (time.monotonic(), {"price": 2.0})
    monkeypatch.setattr("yfinance.download", lambda **kw: pytest.fail("should not download"))
    assert await M._yfinance_batch_prewarm(["RELIANCE", "TCS"]) == 0
