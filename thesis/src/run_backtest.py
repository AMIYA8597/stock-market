"""Economic backtest using real CSV returns, real RGS-Fusion OOS predictions, and NSE delivery costs.

Aggregates concurrent multi-stock positions into daily equal-weight portfolio returns
and annualizes strictly by calendar span (~3.3 yrs) instead of summing per-stock trade
days across concurrent holdings.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SRC_DIR = Path(__file__).resolve().parent
THESIS_DIR = SRC_DIR.parent
RESULTS_DIR = THESIS_DIR / "results" / "backtest"
PROPOSED_DIR = THESIS_DIR / "results" / "proposed"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from costs import calculate_delivery_round_trip


def main(capital: float = 100000.0, conf_threshold: float = 0.5) -> dict:
    print("Running Economic Backtest on real OOS predictions and verified NSE costs...")
    preds_path = PROPOSED_DIR / "test_predictions.npz"
    if not preds_path.is_file():
        from run_model import main as run_model_main

        run_model_main()

    data = np.load(preds_path, allow_pickle=False)
    p_test = data["p_test"].astype(float)
    next_rets = data["next_rets"].astype(float)
    dates = pd.to_datetime(data["dates"]) if "dates" in data.files else None

    # Compute exact round-trip NSE cost % on ₹100,000 notional per trade via costs.py
    trade_mask = p_test >= conf_threshold
    total_trades = int(np.sum(trade_mask))

    if total_trades == 0:
        metrics = {
            "CAGR": 0.0,
            "Sharpe_Gross": 0.0,
            "Sharpe_Net": 0.0,
            "Max_Drawdown": 0.0,
            "Win_Rate": 0.0,
            "Realised_RR": None,
            "Profit_Factor": None,
            "Expectancy_Per_Trade": 0.0,
            "Total_Trades": 0,
            "Calendar_Years": 0.0,
            "Trading_Days": 0,
            "Avg_Concurrent_Positions": 0.0,
            "Round_Trip_Cost_Pct": 0.0,
        }
    else:
        trade_gross = next_rets[trade_mask]
        trade_net = np.empty_like(trade_gross)
        cost_pcts = np.empty_like(trade_gross)
        for i, r in enumerate(trade_gross):
            buy_px = 1000.0
            qty = capital / buy_px
            sell_px = buy_px * (1.0 + float(r))
            trip = calculate_delivery_round_trip(buy_px, sell_px, qty)
            trade_net[i] = trip["net_pnl"] / capital
            cost_pcts[i] = (trip["gross_pnl"] - trip["net_pnl"]) / capital

        # Aggregate concurrent trades into a daily equal-weight portfolio return series
        if dates is not None and len(dates) == len(p_test):
            all_unique_dates = pd.Index(sorted(dates.unique()))
            trade_df = pd.DataFrame(
                {
                    "date": dates[trade_mask],
                    "gross_ret": trade_gross,
                    "net_ret": trade_net,
                }
            )
            daily_gross = (
                trade_df.groupby("date")["gross_ret"].mean().reindex(all_unique_dates, fill_value=0.0)
            )
            daily_net = (
                trade_df.groupby("date")["net_ret"].mean().reindex(all_unique_dates, fill_value=0.0)
            )
            gross_series = daily_gross.to_numpy(dtype=float)
            net_series = daily_net.to_numpy(dtype=float)
            avg_concurrent = float(trade_df.groupby("date").size().mean())
            span_days = (all_unique_dates.max() - all_unique_dates.min()).days
            n_years = max(span_days / 365.25, len(all_unique_dates) / 252.0, 1.0 / 252.0)
            trading_days = int(len(all_unique_dates))
            test_start = str(all_unique_dates.min().date())
            test_end = str(all_unique_dates.max().date())
        else:
            gross_series = trade_gross
            net_series = trade_net
            avg_concurrent = 1.0
            n_years = max(len(net_series) / 252.0, 1.0 / 252.0)
            trading_days = int(len(net_series))
            test_start = None
            test_end = None

        equity = np.cumprod(1.0 + net_series)
        running_max = np.maximum.accumulate(equity)
        max_dd = float(np.min(equity / running_max - 1.0))

        cagr = float(equity[-1] ** (1.0 / n_years) - 1.0) if equity[-1] > 0 else -1.0

        g_sd = float(np.std(gross_series, ddof=1)) if len(gross_series) > 1 else 0.0
        n_sd = float(np.std(net_series, ddof=1)) if len(net_series) > 1 else 0.0
        sharpe_gross = float(np.mean(gross_series) / g_sd * np.sqrt(252.0)) if g_sd > 0 else 0.0
        sharpe_net = float(np.mean(net_series) / n_sd * np.sqrt(252.0)) if n_sd > 0 else 0.0

        wins = trade_net[trade_net > 0]
        losses = trade_net[trade_net < 0]
        avg_win = float(np.mean(wins)) if len(wins) else 0.0
        avg_loss = float(np.mean(losses)) if len(losses) else 0.0
        rr = float(abs(avg_win / avg_loss)) if avg_loss < 0 else None
        pf = (
            float(np.sum(wins) / abs(np.sum(losses)))
            if len(losses) and np.sum(losses) < 0
            else None
        )

        metrics = {
            "CAGR": cagr,
            "Sharpe_Gross": sharpe_gross,
            "Sharpe_Net": sharpe_net,
            "Max_Drawdown": max_dd,
            "Win_Rate": float(len(wins) / len(trade_net)),
            "Realised_RR": rr,
            "Profit_Factor": pf,
            "Expectancy_Per_Trade": float(np.mean(trade_net)),
            "Total_Trades": total_trades,
            "Calendar_Years": round(float(n_years), 4),
            "Trading_Days": trading_days,
            "Avg_Concurrent_Positions": round(avg_concurrent, 2),
            "Round_Trip_Cost_Pct": float(np.mean(cost_pcts)),
            "Test_Start": test_start,
            "Test_End": test_end,
        }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(
        f"  Trades={metrics['Total_Trades']} Years={metrics.get('Calendar_Years', 0.0):.2f} "
        f"Sharpe_Gross={metrics['Sharpe_Gross']:.3f} Sharpe_Net={metrics['Sharpe_Net']:.3f} "
        f"CAGR={metrics['CAGR']:.3f} MDD={metrics['Max_Drawdown']:.3f}"
    )
    return metrics


if __name__ == "__main__":
    main()
