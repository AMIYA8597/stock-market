"""Economic backtest using real CSV returns, real RGS-Fusion OOS predictions, and NSE delivery costs."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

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
    p_test = data["p_test"]
    next_rets = data["next_rets"]

    # Go long whenever predicted P(up) >= conf_threshold
    trade_mask = p_test >= conf_threshold
    gross_rets = next_rets[trade_mask]
    if len(gross_rets) == 0:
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
        }
    else:
        # Compute real round-trip NSE cost % on ₹100,000 notional per trade via costs.py
        net_rets = np.empty_like(gross_rets)
        for i, r in enumerate(gross_rets):
            buy_px = 1000.0
            qty = capital / buy_px
            sell_px = buy_px * (1.0 + float(r))
            trip = calculate_delivery_round_trip(buy_px, sell_px, qty)
            net_rets[i] = trip["net_pnl"] / capital

        equity = np.cumprod(1.0 + net_rets)
        running_max = np.maximum.accumulate(equity)
        max_dd = float(np.min(equity / running_max - 1.0))

        n_years = max(len(net_rets) / 252.0, 1.0 / 252.0)
        cagr = float(equity[-1] ** (1.0 / n_years) - 1.0) if equity[-1] > 0 else -1.0

        g_sd = float(np.std(gross_rets, ddof=1)) if len(gross_rets) > 1 else 0.0
        n_sd = float(np.std(net_rets, ddof=1)) if len(net_rets) > 1 else 0.0
        sharpe_gross = float(np.mean(gross_rets) / g_sd * np.sqrt(252.0)) if g_sd > 0 else 0.0
        sharpe_net = float(np.mean(net_rets) / n_sd * np.sqrt(252.0)) if n_sd > 0 else 0.0

        wins = net_rets[net_rets > 0]
        losses = net_rets[net_rets < 0]
        avg_win = float(np.mean(wins)) if len(wins) else 0.0
        avg_loss = float(np.mean(losses)) if len(losses) else 0.0
        rr = float(abs(avg_win / avg_loss)) if avg_loss < 0 else None
        pf = float(np.sum(wins) / abs(np.sum(losses))) if len(losses) and np.sum(losses) < 0 else None

        metrics = {
            "CAGR": cagr,
            "Sharpe_Gross": sharpe_gross,
            "Sharpe_Net": sharpe_net,
            "Max_Drawdown": max_dd,
            "Win_Rate": float(len(wins) / len(net_rets)),
            "Realised_RR": rr,
            "Profit_Factor": pf,
            "Expectancy_Per_Trade": float(np.mean(net_rets)),
            "Total_Trades": int(len(net_rets)),
        }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(
        f"  Trades={metrics['Total_Trades']} Sharpe_Gross={metrics['Sharpe_Gross']:.3f} "
        f"Sharpe_Net={metrics['Sharpe_Net']:.3f} MDD={metrics['Max_Drawdown']:.3f}"
    )
    return metrics


if __name__ == "__main__":
    main()
