"""Execute real baseline models on thesis/data/raw/*.csv (zero synthetic data)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

SRC_DIR = Path(__file__).resolve().parent
THESIS_DIR = SRC_DIR.parent
RAW_DIR = THESIS_DIR / "data" / "raw"
RESULTS_DIR = THESIS_DIR / "results" / "baselines"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from evaluate import evaluate_predictions
from models.baselines import MajorityClass, NaivePersistence, Reversal


def load_equity_panel(raw_dir: Path = RAW_DIR, lookback: int = 10) -> tuple[np.ndarray, np.ndarray, pd.DataFrame]:
    """Build strictly causal return-window features and next-day direction labels from real CSVs."""
    X_rows: list[np.ndarray] = []
    y_rows: list[int] = []
    meta_rows: list[dict[str, object]] = []

    csv_files = sorted(p for p in raw_dir.glob("*.NS.csv"))
    for path in csv_files:
        df = pd.read_csv(path, parse_dates=["Date"]).sort_values("Date").reset_index(drop=True)
        close = pd.to_numeric(df["Close"], errors="coerce")
        ret = close.pct_change().to_numpy(dtype=float)
        dates = df["Date"].to_numpy()

        for t in range(lookback, len(ret) - 1):
            window = ret[t - lookback + 1 : t + 1]
            next_ret = ret[t + 1]
            if not np.all(np.isfinite(window)) or not np.isfinite(next_ret):
                continue
            X_rows.append(window)
            y_rows.append(1 if next_ret > 0 else 0)
            meta_rows.append({"symbol": path.stem, "date": str(dates[t])[:10], "next_ret": float(next_ret)})

    return np.asarray(X_rows, dtype=np.float64), np.asarray(y_rows, dtype=int), pd.DataFrame(meta_rows)


def main() -> dict[str, dict]:
    print("Running baselines on real CSV data from thesis/data/raw/...")
    X, y, meta = load_equity_panel()
    if len(y) < 100:
        raise RuntimeError(f"Insufficient CSV samples loaded from {RAW_DIR}: {len(y)}")

    # Strictly chronological 70/30 train/test split by date
    order = np.argsort(meta["date"].to_numpy())
    X, y, meta = X[order], y[order], meta.iloc[order].reset_index(drop=True)
    split = int(len(y) * 0.7)
    X_train, y_train = X[:split], y[:split]
    X_test, y_test = X[split:], y[split:]

    models = {
        "Naive Persistence": NaivePersistence(h_days=1),
        "Reversal": Reversal(h_days=1),
        "Majority Class": MajorityClass(),
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    results: dict[str, dict] = {}
    for name, model in models.items():
        model.fit(X_train, y_train)
        y_pred = model.predict(X_test)
        res = evaluate_predictions(y_test, y_pred, y_prob=None)
        res["split_train_n"] = int(len(y_train))
        res["split_test_n"] = int(len(y_test))
        res["symbols"] = sorted(meta["symbol"].unique().tolist())
        results[name] = res

        out_path = RESULTS_DIR / f"{name.replace(' ', '_')}.json"
        out_path.write_text(json.dumps(res, indent=2, default=float), encoding="utf-8")
        print(f"  {name}: acc={res['accuracy']:.4f} p={res['p_value']:.4f} n={res['n_samples']}")

    return results


if __name__ == "__main__":
    main()
