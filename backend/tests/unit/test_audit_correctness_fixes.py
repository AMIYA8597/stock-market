"""Regression tests for correctness defects found in the full-repo audit:
risk-ratio math, paper-trading P&L, and the JWKS fetch path.
"""

from __future__ import annotations

import types
from decimal import Decimal

import httpx
import numpy as np
import pytest

from app.core import security as sec
from app.services.paper_trading import realized_pnl_on_sell
from research.backtesting.analytics import cagr, sortino_ratio


def test_sortino_matches_worked_example():
    """Target downside deviation: sqrt(mean(min(r,0)^2)).

    mean = 0.004; downside squares = [0, 1e-4, 0, 9e-4, 0] -> mean 2e-4,
    deviation 0.014142; ratio 0.004 / 0.014142 * sqrt(252) ~= 4.49.
    The previous implementation (std of the clipped series) gives ~4.87.
    """
    r = np.array([0.02, -0.01, 0.03, -0.03, 0.01])
    assert sortino_ratio(r) == pytest.approx(4.49, rel=1e-3)


def test_sortino_zero_when_no_downside():
    assert sortino_ratio(np.array([0.01, 0.02, 0.03])) == 0.0


def test_cagr_uses_n_minus_one_periods_for_n_points():
    """252 equity points span 251 daily intervals, so the annualisation exponent is 252/251."""
    equity = np.linspace(100.0, 120.0, 252)
    expected = (120.0 / 100.0) ** (252.0 / 251.0) - 1.0
    assert cagr(equity) == pytest.approx(expected, rel=1e-9)


def test_realized_pnl_counts_slippage_exactly_once():
    """execute_price already nets slippage per unit. Subtracting slippage again in
    the fee term (the previous behaviour) would give 86.5 here instead of 91.5."""
    pnl = realized_pnl_on_sell(
        qty=Decimal("10"),
        execute_price=Decimal("109.5"),  # quote 110, slippage 0.5 per unit
        avg_buy_price=Decimal("100"),
        brokerage=Decimal("2"),
        stt=Decimal("1"),
        txn_charges=Decimal("0.5"),
    )
    assert pnl == Decimal("91.5")


def test_realized_loss_is_not_understated():
    pnl = realized_pnl_on_sell(
        qty=Decimal("10"),
        execute_price=Decimal("95.5"),  # quote 96, slippage 0.5 per unit
        avg_buy_price=Decimal("100"),
        brokerage=Decimal("2"),
        stt=Decimal("1"),
        txn_charges=Decimal("0.5"),
    )
    assert pnl == Decimal("-48.5")


@pytest.fixture
def jwks_state(monkeypatch):
    monkeypatch.setattr(sec, "settings", types.SimpleNamespace(SUPABASE_URL="https://proj.example.co"))
    sec._jwks_cache.clear()
    monkeypatch.setattr(sec, "_jwks_fetched_at", 0.0)
    monkeypatch.setattr(sec, "_jwks_last_failure", 0.0)
    yield
    sec._jwks_cache.clear()


@pytest.mark.asyncio
async def test_unreachable_jwks_endpoint_is_not_hit_on_every_request(monkeypatch, jwks_state):
    """Legacy HS256 projects have no JWKS endpoint. The previous code re-fetched
    it synchronously on every authenticated request, blocking the event loop."""
    calls = {"n": 0}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls["n"] += 1
            raise httpx.ConnectError("no jwks here")

    monkeypatch.setattr(sec, "get_http_client", lambda **kwargs: FakeAsyncClient())
    for _ in range(5):
        assert await sec._fetch_jwks_async() is None
    assert calls["n"] == 1


@pytest.mark.asyncio
async def test_successful_jwks_fetch_is_cached(monkeypatch, jwks_state):
    calls = {"n": 0}

    class Resp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"keys": [{"kid": "k1", "alg": "ES256"}]}

    class FakeAsyncClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            calls["n"] += 1
            return Resp()

    monkeypatch.setattr(sec, "get_http_client", lambda **kwargs: FakeAsyncClient())
    first = await sec._fetch_jwks_async()
    second = await sec._fetch_jwks_async()
    assert first is not None and second is not None
    assert calls["n"] == 1
