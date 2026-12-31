"""Empirically measure leakage inflation across P0-P7 protocols on real thesis/data/raw/*.csv."""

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


def _load_single_features(raw_dir: Path = RAW_DIR) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Load real daily return-lag features and next-day direction from raw CSVs."""
    rows_x, rows_y, rows_date = [], [], []
    for path in sorted(raw_dir.glob("*.NS.csv")):
        df = pd.read_csv(path, parse_dates=["Date"]).sort_values("Date").reset_index(drop=True)
        close = pd.to_numeric(df["Close"], errors="coerce")
        ret = close.pct_change().to_numpy(dtype=float)
        dates = df["Date"].dt.strftime("%Y-%m-%d").to_numpy()
        for t in range(10, len(ret) - 1):
            feats = ret[t - 5 : t + 1]
            target_r = ret[t + 1]
            if not np.all(np.isfinite(feats)) or not np.isfinite(target_r):
                continue
            rows_x.append(feats)
            rows_y.append(1 if target_r > 0 else 0)
            rows_date.append(dates[t])
    order = np.argsort(np.asarray(rows_date))
    return (
        np.asarray(rows_x, dtype=float)[order],
        np.asarray(rows_y, dtype=int)[order],
        np.asarray(rows_date)[order],
    )


def _eval_lr(X_tr: np.ndarray, y_tr: np.ndarray, X_te: np.ndarray, y_te: np.ndarray, *, leak_scaler: bool = False) -> float:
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
    X, y, dates = _load_single_features()
    split = int(len(y) * 0.7)
    X_tr, y_tr = X[:split], y[:split]
    X_te, y_te = X[split:], y[split:]

    # P0: Strictly clean chronological split, train-only scaler
    p0_acc = _eval_lr(X_tr, y_tr, X_te, y_te, leak_scaler=False)

    # P1: Random train/test split (shuffles across time)
    Xr_tr, Xr_te, yr_tr, yr_te = train_test_split(X, y, test_size=0.3, random_state=42, shuffle=True)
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

    # P6: Same-day return (t+1) accidentally included as feature (shifted leakage)
    same_day_feat = np.roll(X[:, -1], -1)
    X_same = np.column_stack([X[:-1], same_day_feat[:-1]])
    y_same = y[:-1]
    sp_same = int(len(y_same) * 0.7)
    p6_acc = _eval_lr(X_same[:sp_same], y_same[:sp_same], X_same[sp_same:], y_same[sp_same:])

    results = []
    for name, acc in (
        ("P0_Clean", p0_acc),
        ("P1_Random_Split", p1_acc),
        ("P2_FullSample_Scaling", p2_acc),
        ("P3_Shuffled_KFold", p3_acc),
        ("P4_Label_in_Window", p4_acc),
        ("P6_SameDay_Features", p6_acc),
    ):
        results.append(
            {
                "Protocol": name,
                "Accuracy": round(acc, 6),
                "Inflation": round(acc - p0_acc, 6),
                "N_Samples": int(len(y)),
                "Test_Start": str(dates[split]),
                "Test_End": str(dates[-1]),
            }
        )
        print(f"  {name}: acc={acc:.4f} (inflation={acc - p0_acc:+.4f})")

    df = pd.DataFrame(results)
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(RESULTS_DIR / "inflation_table.csv", index=False)
    return df


if __name__ == "__main__":
    main()
