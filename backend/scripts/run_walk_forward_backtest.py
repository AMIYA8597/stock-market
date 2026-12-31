"""True purged/embargoed walk-forward out-of-sample evaluation for EnsembleMetaLearner.

No pre-trained artifact is loaded and scored in-sample: every walk-forward fold
fits a fresh ``EnsembleMetaLearner`` strictly on past dates (purged and embargoed
by ``horizon`` trading days) and evaluates strictly on future out-of-sample dates.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

# Add backend directory to path
project_root = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(project_root))

from research.backtesting.statistical_tests import diebold_mariano_test
from research.models.ensemble.meta_learner import EnsembleMetaLearner


class LeakageError(Exception):
    pass


def calculate_max_drawdown(cum_returns: np.ndarray) -> float:
    peak = 0.0
    max_dd = 0.0
    running_cum = 0.0
    for r in cum_returns:
        running_cum += float(r)
        if running_cum > peak:
            peak = running_cum
        dd = running_cum - peak
        if dd < max_dd:
            max_dd = dd
    return float(max_dd)


def calculate_metrics(
    predictions: np.ndarray,
    actual_returns: np.ndarray,
    close_prices: np.ndarray,
    horizon: int = 5,
    txn_cost_rate: float = 0.002,
) -> dict[str, float]:
    """Compute honest out-of-sample directional and net-of-cost return metrics."""
    n = len(predictions)
    if n == 0:
        return {
            "precision": 0.0,
            "recall": 0.0,
            "f1": 0.0,
            "sortino": 0.0,
            "profit_factor": 0.0,
            "hit_rate": 0.0,
            "sharpe": 0.0,
            "max_dd": 0.0,
            "win_loss": 0.0,
        }

    active = predictions != 0
    hits = (predictions[active] * np.sign(actual_returns[active])) > 0
    hit_rate = float(np.mean(hits)) if np.any(active) else 0.0

    # Spread horizon return linearly across horizon days to avoid overlapping double-counting
    trading_returns = predictions * (actual_returns / max(1, horizon))

    trades_abs = np.abs(np.diff(np.insert(predictions, 0, 0.0)))
    costs = trades_abs * close_prices * txn_cost_rate
    safe_closes = np.where(close_prices == 0, np.nan, close_prices)
    net_returns = np.nan_to_num(trading_returns - (costs / safe_closes), nan=0.0)

    std = float(np.std(net_returns, ddof=1)) if len(net_returns) > 1 else 0.0
    sharpe = float(np.mean(net_returns) / std * np.sqrt(252.0)) if std > 0 else 0.0

    max_dd = calculate_max_drawdown(net_returns)

    wins = net_returns[net_returns > 0]
    losses = net_returns[net_returns < 0]
    win_loss = (
        float(np.mean(wins) / abs(np.mean(losses)))
        if len(losses) > 0 and len(wins) > 0
        else 0.0
    )

    tp = int(np.sum((predictions == 1) & (actual_returns > 0)))
    fp = int(np.sum((predictions == 1) & (actual_returns <= 0)))
    fn = int(np.sum((predictions != 1) & (actual_returns > 0)))
    precision = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
    recall = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
    f1 = float(2 * precision * recall / (precision + recall)) if (precision + recall) > 0 else 0.0

    downside = np.minimum(net_returns, 0.0)
    downside_std = float(np.sqrt(np.mean(np.square(downside))))
    sortino = float(np.mean(net_returns) / downside_std * np.sqrt(252.0)) if downside_std > 0 else 0.0
    profit_factor = float(np.sum(wins) / abs(np.sum(losses))) if len(losses) > 0 else 0.0

    return {
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "sortino": sortino,
        "profit_factor": profit_factor,
        "hit_rate": hit_rate,
        "sharpe": sharpe,
        "max_dd": max_dd * 100.0,
        "win_loss": win_loss,
    }


def run_purged_oos_walk_forward(
    X: pd.DataFrame,
    y: pd.Series,
    n_splits: int = 5,
    horizon: int = 5,
    embargo: int = 5,
) -> dict[str, np.ndarray]:
    """Run strictly out-of-sample date-purged walk-forward evaluation.

    Fits a fresh EnsembleMetaLearner on each training window and predicts strictly
    on future dates separated by ``purge + embargo`` trading days.
    """
    if "date" in X.columns:
        order = np.argsort(pd.to_datetime(X["date"]).to_numpy(), kind="mergesort")
        X = X.iloc[order].reset_index(drop=True)
        y = y.iloc[order].reset_index(drop=True)

    features_list = ["technical", "pattern", "momentum", "regime", "xgboost", "sentiment"]
    gap_dates = horizon + embargo
    splits = EnsembleMetaLearner._build_date_purged_splits(X, n_splits=n_splits, gap_dates=gap_dates)

    old_probs: list[np.ndarray] = []
    new_probs: list[np.ndarray] = []
    labels_oos: list[np.ndarray] = []
    returns_oos: list[np.ndarray] = []
    closes_oos: list[np.ndarray] = []

    for fold_idx, (train_idx, test_idx) in enumerate(splits):
        X_train, y_train = X.iloc[train_idx].reset_index(drop=True), y.iloc[train_idx].reset_index(drop=True)
        X_test, y_test = X.iloc[test_idx].reset_index(drop=True), y.iloc[test_idx].reset_index(drop=True)

        if y_train.nunique() < 2 or len(X_test) == 0:
            continue

        # Assert strict chronological ordering if dates exist
        if "date" in X_train.columns and "date" in X_test.columns:
            max_train_date = pd.to_datetime(X_train["date"]).max()
            min_test_date = pd.to_datetime(X_test["date"]).min()
            if max_train_date >= min_test_date:
                raise LeakageError(
                    f"Fold {fold_idx} date leakage: train max {max_train_date} >= test min {min_test_date}"
                )

        fold_learner = EnsembleMetaLearner()
        fold_learner.train(X_train, y_train)

        old_signal = (
            X_test["technical"] * 0.30
            + X_test["pattern"] * 0.15
            + X_test["momentum"] * 0.20
            + X_test["regime"] * 0.10
            + X_test["xgboost"] * 0.25
        )
        old_prob = np.clip((old_signal.to_numpy(dtype=float) + 1.0) / 2.0, 0.0, 1.0)
        new_prob = np.array(
            [fold_learner.predict_proba(row[features_list].tolist()) for _, row in X_test.iterrows()],
            dtype=float,
        )

        old_probs.append(old_prob)
        new_probs.append(new_prob)
        labels_oos.append(y_test.to_numpy(dtype=float))
        returns_oos.append(X_test["target_5d"].to_numpy(dtype=float))
        closes_oos.append(X_test["close"].to_numpy(dtype=float))

    if not labels_oos:
        return {
            "old_prob": np.array([], dtype=float),
            "new_prob": np.array([], dtype=float),
            "labels": np.array([], dtype=float),
            "actual_returns": np.array([], dtype=float),
            "closes": np.array([], dtype=float),
        }

    return {
        "old_prob": np.concatenate(old_probs),
        "new_prob": np.concatenate(new_probs),
        "labels": np.concatenate(labels_oos),
        "actual_returns": np.concatenate(returns_oos),
        "closes": np.concatenate(closes_oos),
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Run strictly purged/embargoed out-of-sample walk-forward backtest."
    )
    parser.add_argument(
        "--output-dir",
        default=None,
        help="Directory to write walk_forward_report.md (defaults to BACKTEST_REPORT_DIR or backend/data/reports).",
    )
    parser.add_argument("--splits", type=int, default=5)
    parser.add_argument("--horizon", type=int, default=5)
    parser.add_argument("--embargo", type=int, default=5)
    args, _ = parser.parse_known_args()

    symbols = ["RELIANCE.NS", "TCS.NS", "INFY.NS", "HDFCBANK.NS", "ICICIBANK.NS"]
    prep = EnsembleMetaLearner()

    print("Preparing date-sorted panel data for purged walk-forward OOS evaluation...")
    X, y = prep.prepare_training_data(symbols)
    if X.empty:
        print("Error: Empty dataset.")
        return

    print(
        f"Prepared {len(X)} panel rows. Running {args.splits}-fold purged/embargoed "
        f"OOS walk-forward (horizon={args.horizon}, embargo={args.embargo})..."
    )
    oos = run_purged_oos_walk_forward(
        X, y, n_splits=args.splits, horizon=args.horizon, embargo=args.embargo
    )
    if len(oos["labels"]) == 0:
        print("Error: No valid out-of-sample folds produced.")
        return

    old_prob = oos["old_prob"]
    new_prob = oos["new_prob"]
    labels = oos["labels"]
    actual_returns = oos["actual_returns"]
    closes = oos["closes"]

    old_preds = np.where(old_prob > 0.52, 1.0, np.where(old_prob < 0.48, -1.0, 0.0))
    new_preds = np.where(new_prob > 0.52, 1.0, np.where(new_prob < 0.48, -1.0, 0.0))

    brier_old = (old_prob - labels) ** 2
    brier_new = (new_prob - labels) ** 2
    mean_brier_old = float(np.mean(brier_old))
    mean_brier_new = float(np.mean(brier_new))

    metrics_old = calculate_metrics(old_preds, actual_returns, closes, horizon=args.horizon)
    metrics_new = calculate_metrics(new_preds, actual_returns, closes, horizon=args.horizon)

    if metrics_new["hit_rate"] > 0.75 or metrics_old["hit_rate"] > 0.75:
        max_hit = max(metrics_new["hit_rate"], metrics_old["hit_rate"])
        raise LeakageError(
            f"Look-ahead bias suspected: directional accuracy {max_hit * 100:.1f}% exceeds 75% sanity cap."
        )

    dm_stat, p_val = diebold_mariano_test(brier_old, brier_new)
    brier_delta_pct = (
        (mean_brier_old - mean_brier_new) / mean_brier_old * 100.0
        if mean_brier_old > 0
        else 0.0
    )

    report_content = f"""# NEUROQUANT Purged Walk-Forward Out-of-Sample Report

This report was produced by fitting a **fresh** `EnsembleMetaLearner` strictly on past dates inside each fold (purge={args.horizon}d, embargo={args.embargo}d, date-sorted panel across symbols) and scoring strictly on future out-of-sample dates (`N = {len(labels)}`).

## Out-of-Sample Performance Summary

| Metric | Old Fixed-Weight | Fresh Meta-Learner (OOS) |
| :--- | :---: | :---: |
| **Brier Score (lower is better)** | {mean_brier_old:.5f} | {mean_brier_new:.5f} ({brier_delta_pct:+.2f}% improvement) |
| **Directional Hit-Rate (active trades)** | {metrics_old["hit_rate"] * 100:.2f}% | {metrics_new["hit_rate"] * 100:.2f}% |
| **Sharpe Ratio (annualized, after costs)** | {metrics_old["sharpe"]:.4f} | {metrics_new["sharpe"]:.4f} |
| **Max Drawdown** | {metrics_old["max_dd"]:.2f}% | {metrics_new["max_dd"]:.2f}% |
| **Win/Loss Ratio** | {metrics_old["win_loss"]:.2f} | {metrics_new["win_loss"]:.2f} |

## Statistical Significance (Diebold-Mariano Test on Squared Error)

* **DM Statistic**: `{dm_stat:.4f}`
* **P-Value**: `{p_val:.6f}`
* **Verdict**: {"Statistically significant (p < 0.05)" if p_val < 0.05 else "Not statistically significant (p >= 0.05)"} at the 95% confidence level.

## Notes
All predictions are strictly out-of-sample from purged, date-ordered folds. No target range or guaranteed return claim is assumed.
"""

    output_dir = args.output_dir or os.environ.get(
        "BACKTEST_REPORT_DIR", str(project_root / "data" / "reports")
    )
    report_dir = Path(output_dir).resolve()
    report_dir.mkdir(parents=True, exist_ok=True)
    report_path = report_dir / "walk_forward_report.md"
    report_path.write_text(report_content, encoding="utf-8")

    print(f"OOS N={len(labels)} | Old Brier={mean_brier_old:.5f} | New Brier={mean_brier_new:.5f}")
    print(f"Old Hit={metrics_old['hit_rate']*100:.2f}% | New Hit={metrics_new['hit_rate']*100:.2f}%")
    print(f"DM Stat={dm_stat:.4f} | p={p_val:.6f}")
    print(f"Report written to: {report_path}")


if __name__ == "__main__":
    main()
