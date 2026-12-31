"""Train and evaluate real RGSFusion on thesis/data/raw/*.csv with Learn-then-Test selective prediction."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import torch

SRC_DIR = Path(__file__).resolve().parent
THESIS_DIR = SRC_DIR.parent
RAW_DIR = THESIS_DIR / "data" / "raw"
RESULTS_DIR = THESIS_DIR / "results" / "proposed"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from evaluate import evaluate_predictions
from models.rgs_fusion import RGSFusion, compute_loss
from selective import learn_then_test_selection


def build_multimodal_dataset(raw_dir: Path = RAW_DIR, seq_len: int = 16, img_dim: int = 8):
    """Build strictly causal sequence, Gramian-style 2D return-grid, and vol-regime tensors from real CSVs."""
    seq_list, img_list, reg_list, y_list, dates_list, ret_list = [], [], [], [], [], []
    csv_files = sorted(p for p in raw_dir.glob("*.NS.csv"))
    if not csv_files:
        raise RuntimeError(f"No equity CSV files found in {raw_dir}")

    for path in csv_files:
        df = pd.read_csv(path, parse_dates=["Date"]).sort_values("Date").reset_index(drop=True)
        close = pd.to_numeric(df["Close"], errors="coerce")
        ret = close.pct_change().to_numpy(dtype=float)
        dates = df["Date"].dt.strftime("%Y-%m-%d").to_numpy()
        # Use strictly trailing 20-day realized vol for regime posterior proxy (causal)
        vol20 = pd.Series(ret).rolling(20, min_periods=10).std().to_numpy(dtype=float)
        vol_med = np.nanmedian(vol20[: max(60, int(len(vol20) * 0.6))])

        for t in range(max(seq_len, 21), len(ret) - 1):
            seq_w = ret[t - seq_len + 1 : t + 1]
            next_r = ret[t + 1]
            v = vol20[t]
            if not np.all(np.isfinite(seq_w)) or not np.isfinite(next_r) or not np.isfinite(v):
                continue
            # Build causal 2D outer-product Gramian-style image of the last img_dim returns
            tail = seq_w[-img_dim:]
            img_2d = np.outer(tail, tail).astype(np.float32)
            # Soft 2-regime posterior [low_vol, high_vol] using train-prefix median
            z = float(np.clip((v - vol_med) / (vol_med + 1e-8), -5.0, 5.0))
            p_high = 1.0 / (1.0 + np.exp(-z))
            pi_t = np.array([1.0 - p_high, p_high], dtype=np.float32)

            seq_list.append(seq_w.astype(np.float32))
            img_list.append(img_2d[None, :, :])
            reg_list.append(pi_t)
            y_list.append(1.0 if next_r > 0 else 0.0)
            dates_list.append(dates[t])
            ret_list.append(float(next_r))

    order = np.argsort(np.asarray(dates_list))
    return (
        np.asarray(seq_list, dtype=np.float32)[order],
        np.asarray(img_list, dtype=np.float32)[order],
        np.asarray(reg_list, dtype=np.float32)[order],
        np.asarray(y_list, dtype=np.float32)[order],
        np.asarray(dates_list)[order],
        np.asarray(ret_list, dtype=np.float64)[order],
    )


def main(epochs: int = 8) -> dict:
    print("Training real RGSFusion on thesis/data/raw/*.csv...")
    torch.manual_seed(42)
    np.random.seed(42)

    X_seq, X_img, pi_t, y, dates, next_rets = build_multimodal_dataset()
    n = len(y)
    # Chronological 60% train / 20% calibration / 20% test split
    t_end = int(n * 0.6)
    c_end = int(n * 0.8)

    # Fit normalization strictly on training slice
    seq_mu = X_seq[:t_end].mean(axis=0, keepdims=True)
    seq_sd = X_seq[:t_end].std(axis=0, keepdims=True) + 1e-6
    X_seq_n = (X_seq - seq_mu) / seq_sd

    img_sd = float(X_img[:t_end].std()) + 1e-6
    X_img_n = X_img / img_sd

    model = RGSFusion(seq_dim=X_seq.shape[1], img_dim=X_img.shape[2], num_regimes=2, num_classes=1)
    optimizer = torch.optim.AdamW(model.parameters(), lr=1e-3, weight_decay=1e-4)

    xs_tr = torch.from_numpy(X_seq_n[:t_end])
    xi_tr = torch.from_numpy(X_img_n[:t_end])
    pi_tr = torch.from_numpy(pi_t[:t_end])
    y_tr = torch.from_numpy(y[:t_end]).unsqueeze(1)

    batch_size = 256
    model.train()
    for _epoch in range(epochs):
        perm = torch.randperm(len(xs_tr))
        for start in range(0, len(xs_tr), batch_size):
            idx = perm[start : start + batch_size]
            optimizer.zero_grad()
            out, alpha, z_i, z_s = model(xs_tr[idx], xi_tr[idx], pi_tr[idx])
            loss = compute_loss(out, y_tr[idx], z_i, z_s, alpha, entropy_weight=0.01)
            loss.backward()
            optimizer.step()

    model.eval()
    with torch.no_grad():
        p_cal, _, _, _ = model(
            torch.from_numpy(X_seq_n[t_end:c_end]),
            torch.from_numpy(X_img_n[t_end:c_end]),
            torch.from_numpy(pi_t[t_end:c_end]),
        )
        p_te, _, _, _ = model(
            torch.from_numpy(X_seq_n[c_end:]),
            torch.from_numpy(X_img_n[c_end:]),
            torch.from_numpy(pi_t[c_end:]),
        )

    p_cal_np = p_cal.squeeze(1).numpy()
    p_te_np = p_te.squeeze(1).numpy()
    y_cal_np = y[t_end:c_end].astype(int)
    y_te_np = y[c_end:].astype(int)

    full_pred = (p_te_np >= 0.5).astype(int)
    full_stats = evaluate_predictions(y_te_np, full_pred, y_prob=p_te_np)

    tau_star = float(learn_then_test_selection(p_cal_np, y_cal_np, alpha=0.45, delta=0.10))
    conf_te = np.maximum(p_te_np, 1.0 - p_te_np)
    sel_curve: dict[str, float | None] = {}
    for cov in (1.0, 0.5, 0.2, 0.1, 0.05):
        k = max(1, int(len(conf_te) * cov))
        top_idx = np.argsort(conf_te)[-k:]
        sel_curve[str(cov)] = float(np.mean(full_pred[top_idx] == y_te_np[top_idx]))

    sel_mask = conf_te >= tau_star
    ltt_acc = float(np.mean(full_pred[sel_mask] == y_te_np[sel_mask])) if np.any(sel_mask) else None

    res = {
        "model": "RGS-Fusion",
        "train_n": int(t_end),
        "calib_n": int(c_end - t_end),
        "test_n": int(n - c_end),
        "test_date_range": [str(dates[c_end]), str(dates[-1])],
        "full_coverage_acc": float(full_stats["accuracy"]),
        "full_coverage_stats": full_stats,
        "ltt_tau_star": tau_star,
        "ltt_test_coverage": float(np.mean(sel_mask)),
        "ltt_test_acc": ltt_acc,
        "selective_coverage": sel_curve,
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    (RESULTS_DIR / "rgs_fusion.json").write_text(json.dumps(res, indent=2, default=float), encoding="utf-8")
    # Save out-of-sample test predictions for run_backtest.py
    np.savez(
        RESULTS_DIR / "test_predictions.npz",
        p_test=p_te_np,
        y_test=y_te_np,
        next_rets=next_rets[c_end:],
        dates=dates[c_end:],
    )
    print(f"  RGS-Fusion OOS acc={res['full_coverage_acc']:.4f} p={full_stats['p_value']:.4f} n={len(y_te_np)}")
    return res


if __name__ == "__main__":
    main()
