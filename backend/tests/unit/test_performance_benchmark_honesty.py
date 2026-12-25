"""/portfolio/performance and /portfolio/risk-metrics must not invent a benchmark.

When the NIFTY 50 history could not be fetched the endpoint used to plot a
flat 100000 "benchmark" on calendar days (weekends included) and compute beta,
alpha and benchmark volatility against it.
"""

from __future__ import annotations

import types
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from app.api.v1 import portfolio


def _holdings():
    return types.SimpleNamespace(
        cash_balance=Decimal("1000"),
        holdings=[types.SimpleNamespace(symbol="RELIANCE", quantity=Decimal("2"), avg_price=Decimal("100"))],
        portfolio_value=Decimal("1200"),
    )


def _bars(start: datetime, closes: list[float]):
    return [
        {"timestamp": (start + timedelta(days=i)).isoformat(), "close": c}
        for i, c in enumerate(closes)
    ]


def _patch(monkeypatch, bench_bars):
    from app.services import market_data_service as mds

    async def fake_holdings(current_user=None, db=None):
        return _holdings()

    start = datetime(2026, 12, 1, tzinfo=UTC)

    async def fake_history(symbol, interval="1d", period="1mo"):
        if symbol == "^NSEI":
            if bench_bars is None:
                raise RuntimeError("benchmark down")
            return bench_bars
        return _bars(start, [100 + i for i in range(20)])

    monkeypatch.setattr(portfolio, "get_holdings", fake_holdings)
    monkeypatch.setattr(mds.MarketDataService, "get_history", staticmethod(fake_history))


@pytest.mark.asyncio
async def test_performance_without_benchmark_reports_null_on_weekdays(monkeypatch):
    _patch(monkeypatch, None)
    perf = await portfolio.get_performance(current_user=types.SimpleNamespace(id="u"), db=None)

    assert perf.benchmark_available is False
    assert perf.benchmark_return is None and perf.excess_return is None
    assert len(perf.series) == 10
    assert all(p.benchmark_value is None and p.benchmark_return is None for p in perf.series)
    assert all(p.date.weekday() < 5 for p in perf.series)
    dumped = perf.model_dump_json()
    assert "100000" not in dumped


@pytest.mark.asyncio
async def test_performance_with_benchmark_is_unchanged(monkeypatch):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    _patch(monkeypatch, _bars(start, [20000 + 10 * i for i in range(15)]))
    perf = await portfolio.get_performance(current_user=types.SimpleNamespace(id="u"), db=None)

    assert perf.benchmark_available is True
    assert perf.benchmark_return is not None and perf.excess_return is not None
    assert all(p.benchmark_value is not None for p in perf.series)


@pytest.mark.asyncio
async def test_zero_benchmark_closes_are_not_treated_as_prices(monkeypatch):
    start = datetime(2026, 12, 1, tzinfo=UTC)
    _patch(monkeypatch, _bars(start, [0.0] * 12))
    perf = await portfolio.get_performance(current_user=types.SimpleNamespace(id="u"), db=None)
    assert perf.benchmark_available is False


@pytest.mark.asyncio
async def test_risk_metrics_without_benchmark_null_benchmark_fields(monkeypatch):
    _patch(monkeypatch, None)
    m = await portfolio.get_risk_metrics(current_user=types.SimpleNamespace(id="u"), db=None)

    assert m.benchmark_available is False
    for field in ("beta", "alpha", "treynor_ratio", "information_ratio", "benchmark_volatility"):
        assert getattr(m, field) is None, field
    assert m.sharpe_ratio is not None and m.portfolio_volatility is not None


def test_last_weekdays_skips_weekends():
    sunday = datetime(2026, 12, 27, tzinfo=UTC)
    days = portfolio._last_weekdays(sunday, 5)
    assert [d.weekday() for d in days] == [0, 1, 2, 3, 4]
    assert days[-1].date() == datetime(2026, 12, 25).date()
