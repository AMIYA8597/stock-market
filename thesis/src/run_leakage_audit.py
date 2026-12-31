"""Empirically measure leakage inflation across P0-P6 protocols on real thesis/data/raw/*.csv."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score
from sklearn.model_selection import KFold, train_test_split
from sklearn.preprocessing import StandardScaler

SRC_DIR = Path(__file__).resolve().parent
THESIS_DIR = SRC_DIR.parent
RAW_DIR = THESIS_DIR / "data" / "raw"
RESULTS_DIR = THESIS_DIR / "results" / "leakage"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))


def _load_single_features(
    raw_dir: Path = RAW_DIR,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Load real daily return-lag features and next-day direction from raw CSVs.

    Computes all lags and same-stock forward returns strictly within each symbol
    so rolling/shifted leakage tests never bleed across different stocks.
    """
    rows_x, rows_y, rows_date, rows_sym, rows_next_ret = [], [], [], [], []
    for path in sorted(raw_dir.glob("*.NS.csv")):
        df = pd.read_csv(path, parse_dates=["Date"]).sort_values("Date").reset_index(drop=True)
        close = pd.to_numeric(df["Close"], errors="coerce")
        ret = close.pct_change().to_numpy(dtype=float)
        dates = df["Date"].dt.strftime("%Y-%m-%d").to_numpy()
        sym = path.stem
        for t in range(10, len(ret) - 1):
            feats = ret[t - 5 : t + 1]
            target_r = ret[t + 1]
            if not np.all(np.isfinite(feats)) or not np.isfinite(target_r):
                continue
            rows_x.append(feats)
            rows_y.append(1 if target_r > 0 else 0)
            rows_date.append(dates[t])
            rows_sym.append(sym)
            rows_next_ret.append(float(target_r))

    order = np.argsort(np.asarray(rows_date), kind="mergesort")
    return (
        np.asarray(rows_x, dtype=float)[order],
        np.asarray(rows_y, dtype=int)[order],
        np.asarray(rows_date)[order],
        np.asarray(rows_sym)[order],
        np.asarray(rows_next_ret, dtype=float)[order],
    )


def _eval_lr(
    X_tr: np.ndarray,
    y_tr: np.ndarray,
    X_te: np.ndarray,
    y_te: np.ndarray,
    *,
    leak_scaler: bool = False,
) -> float:
    scaler = StandardScaler()
    if leak_scaler:
        scaler.fit(np.vstack([X_tr, X_te]))
    else:
        scaler.fit(X_tr)
    clf = LogisticRegression(max_iter=500, random_state=42)
    clf.fit(scaler.transform(X_tr), y_tr)
    return float(accuracy_score(y_te, clf.predict(scaler.transform(X_te))))


def main() -> pd.DataFrame:
    print("Running Empirical Leakage Audit on real CSV data from thesis/data/raw/...")
    X, y, dates, symbols, next_rets = _load_single_features()
    split = int(len(y) * 0.7)
    X_tr, y_tr = X[:split], y[:split]
    X_te, y_te = X[split:], y[split:]

    # P0: Strictly clean chronological split, train-only scaler
    p0_acc = _eval_lr(X_tr, y_tr, X_te, y_te, leak_scaler=False)

    # P1: Random train/test split (shuffles across time)
    Xr_tr, Xr_te, yr_tr, yr_te = train_test_split(
        X, y, test_size=0.3, random_state=42, shuffle=True
    )
    p1_acc = _eval_lr(Xr_tr, yr_tr, Xr_te, yr_te)

    # P2: Chronological split with full-sample scaler leakage
    p2_acc = _eval_lr(X_tr, y_tr, X_te, y_te, leak_scaler=True)

    # P3: Shuffled 5-fold CV
    kf = KFold(n_splits=5, shuffle=True, random_state=42)
    p3_scores = [_eval_lr(X[tr], y[tr], X[te], y[te]) for tr, te in kf.split(X)]
    p3_acc = float(np.mean(p3_scores))

    # P4: Target/label sign accidentally included as feature
    X_leak = np.column_stack([X, y.astype(float)])
    p4_acc = _eval_lr(X_leak[:split], y_tr, X_leak[split:], y_te)

    # P6: Per-symbol forward return (t+1 of the SAME stock) accidentally included as feature.
    # Computed via groupby("symbol") shift(-1) on each stock's own return series,
    # never rolling across date-interleaved rows of different symbols.
    panel = pd.DataFrame(
        {"date": dates, "symbol": symbols, "ret_t": X[:, -1], "next_ret": next_rets}
    )
    panel = panel.sort_values(["symbol", "date"], kind="mergesort")
    panel["same_sym_next_ret"] = panel.groupby("symbol")["ret_t"].shift(-1)
    # Restore chronological order matching (X, y, dates)
    panel = panel.sort_index()
    valid_p6 = panel["same_sym_next_ret"].notna().to_numpy()
    X_p6 = np.column_stack([X[valid_p6], panel.loc[valid_p6, "same_sym_next_ret"].to_numpy(dtype=float)])
    y_p6 = y[valid_p6]
    sp_p6 = int(len(y_p6) * 0.7)
    p6_acc = _eval_lr(X_p6[:sp_p6], y_p6[:sp_p6], X_p6[sp_p6:], y_p6[sp_p6:])

    results = []
    for name, acc, n_samp in (
        ("P0_Clean", p0_acc, len(y)),
        ("P1_Random_Split", p1_acc, len(y)),
        ("P2_FullSample_Scaling", p2_acc, len(y)),
        ("P3_Shuffled_KFold", p3_acc, len(y)),
        ("P4_Label_in_Window", p4_acc, len(y)),
        ("P6_SameDay_Features", p6_acc, int(valid_p6.sum())),
    ):
        results.append(
            {
                "Protocol": name,
                "Accuracy": round(acc, 6),
                "Inflation": round(acc - p0_acc, 6),
                "N_Samples": int(n_samp),
                "Test_Start": str(dates[split]),
                "Test_End": str(dates[-1]),
            }
        )
        print(f"  {name}: acc={acc:.4f} (inflation={acc - p0_acc:+.4f}, n={n_samp})")

    df = pd.DataFrame(results)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(RESULTS_DIR / "inflation_table.csv", index=False)
    return df


if __name__ == "__main__":
    main()
