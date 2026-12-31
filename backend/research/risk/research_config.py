"""Cost-aware research configuration and risk guardrails for Indian equities.

Enforces realistic lower-turnover horizons (weekly/monthly), round-trip NSE
transaction-cost-aware meta-labeling, Learn-then-Test (LTT) selective abstention,
and a max-daily-loss circuit breaker so research targets net OOS Sharpe after
STT, stamp duty, brokerage, GST, SEBI fees, exchange charges, and slippage.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np

from research.backtesting.cost_model import compute_indian_costs

RebalanceHorizon = Literal["weekly", "monthly"]

HORIZON_TRADING_DAYS: dict[RebalanceHorizon, int] = {
    "weekly": 5,
    "monthly": 21,
}


def estimate_round_trip_cost_pct(
    notional: float = 100_000.0,
    *,
    is_delivery: bool = True,
    slippage_pct: float = 0.0005,
) -> float:
    """Compute exact round-trip NSE cost as a fraction of notional."""
    if notional <= 0:
        raise ValueError("notional must be positive")
    buy_cost = compute_indian_costs(
        gross_amount=notional,
        side="BUY",
        is_delivery=is_delivery,
        slippage_pct=slippage_pct,
    )["total_cost"]
    sell_cost = compute_indian_costs(
        gross_amount=notional,
        side="SELL",
        is_delivery=is_delivery,
        slippage_pct=slippage_pct,
    )["total_cost"]
    return float((buy_cost + sell_cost) / notional)


@dataclass(frozen=True, slots=True)
class CostAwareResearchConfig:
    """Canonical configuration for lower-turnover, cost-aware alpha research."""

    rebalance_horizon: RebalanceHorizon = "weekly"
    is_delivery: bool = True
    reference_notional: float = 100_000.0
    slippage_pct: float = 0.0005
    # Safety buffer above estimated round-trip costs before taking a trade (in bps)
    cost_edge_buffer_bps: float = 10.0
    # Purge & embargo settings aligned with forward label horizon
    embargo_days: int = 5
    # Learn-then-Test (LTT) selective abstention parameters
    ltt_alpha: float = 0.45
    ltt_delta: float = 0.10
    ltt_min_confidence: float = 0.55
    # Portfolio & risk guardrails
    max_position_weight: float = 0.20
    max_daily_loss_pct: float = 0.02
    max_turnover_per_rebalance: float = 0.50

    @property
    def horizon_days(self) -> int:
        return HORIZON_TRADING_DAYS[self.rebalance_horizon]

    @property
    def purge_days(self) -> int:
        return self.horizon_days

    @property
    def round_trip_cost_pct(self) -> float:
        return estimate_round_trip_cost_pct(
            notional=self.reference_notional,
            is_delivery=self.is_delivery,
            slippage_pct=self.slippage_pct,
        )

    @property
    def min_expected_edge_pct(self) -> float:
        return self.round_trip_cost_pct + (self.cost_edge_buffer_bps / 10_000.0)

    def should_trade_meta_label(self, expected_return: float) -> bool:
        """Return True only when expected gross edge clears Indian costs + buffer."""
        return abs(float(expected_return)) > self.min_expected_edge_pct

    def apply_ltt_abstention(
        self,
        probabilities: np.ndarray,
        tau_star: float | None = None,
    ) -> np.ndarray:
        """Map upward probabilities to {-1, 0, +1}, abstaining below confidence gate.

        Uses ``max(tau_star, self.ltt_min_confidence)`` so abstention never relaxes
        below the configured floor even if calibration selects a looser threshold.
        """
        probs = np.asarray(probabilities, dtype=float)
        threshold = (
            max(float(tau_star), self.ltt_min_confidence)
            if tau_star is not None
            else self.ltt_min_confidence
        )
        conf = np.maximum(probs, 1.0 - probs)
        signals = np.zeros(len(probs), dtype=int)
        take = conf >= threshold
        signals[take & (probs >= 0.5)] = 1
        signals[take & (probs < 0.5)] = -1
        return signals


@dataclass
class DailyLossCircuitBreaker:
    """Halts new entries once intraday/session drawdown exceeds ``max_daily_loss_pct``."""

    max_daily_loss_pct: float = 0.02
    session_start_equity: float | None = None
    halted: bool = False

    def reset_session(self, equity: float) -> None:
        if equity <= 0:
            raise ValueError("session_start_equity must be positive")
        self.session_start_equity = float(equity)
        self.halted = False

    def check_equity(self, current_equity: float) -> bool:
        """Return True if trading may continue; False once the breaker trips."""
        if self.session_start_equity is None:
            self.reset_session(current_equity)
            return True
        if self.halted:
            return False
        drawdown = (float(current_equity) - self.session_start_equity) / self.session_start_equity
        if drawdown <= -abs(self.max_daily_loss_pct):
            self.halted = True
            return False
        return True


COST_AWARE_WEEKLY_CONFIG = CostAwareResearchConfig(
    rebalance_horizon="weekly",
    is_delivery=True,
    slippage_pct=0.0005,
    cost_edge_buffer_bps=10.0,
    embargo_days=5,
    max_daily_loss_pct=0.02,
)

COST_AWARE_MONTHLY_CONFIG = CostAwareResearchConfig(
    rebalance_horizon="monthly",
    is_delivery=True,
    slippage_pct=0.0005,
    cost_edge_buffer_bps=15.0,
    embargo_days=5,
    max_daily_loss_pct=0.03,
)
