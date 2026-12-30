# backend/app/services/sr_service.py
"""Support and Resistance Zone Detection Engine.

Implements:
1. Classical Baseline: Pivot points & local swing point detection clustered with DBSCAN.
2. Deep Learning: BiLSTM network trained on OHLC sequences for sequence labeling.
Provides out-of-sample Precision, Recall, and F1 metrics on historical zone touch events.
"""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

try:
    import torch
    import torch.nn as nn
    import torch.optim as optim
    from sklearn.cluster import DBSCAN
except ImportError:
    torch = None
    nn = None
    optim = None
    DBSCAN = None

from app.core.artifact_store import MODEL_DIR
from app.core.config import get_settings

logger = logging.getLogger(__name__)
settings = get_settings()


_BaseClass = nn.Module if nn is not None else object


class SRBiLSTM(_BaseClass):
    """Bidirectional LSTM for sequence labeling of support/resistance zones."""

    def __init__(self, input_dim: int = 5, hidden_dim: int = 32, num_classes: int = 3):
        super().__init__()
        self.lstm = nn.LSTM(
            input_dim, hidden_dim, num_layers=1, batch_first=True, bidirectional=True
        )
        self.fc = nn.Linear(hidden_dim * 2, num_classes)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        # Input shape: (batch, seq_len, input_dim)
        lstm_out, _ = self.lstm(x)  # (batch, seq_len, hidden_dim * 2)
        logits = self.fc(lstm_out)  # (batch, seq_len, num_classes)
        return logits


class SupportResistanceEngine:
    """Computes and compares S/R detection algorithms (DBSCAN vs BiLSTM)."""

    @staticmethod
    def detect_classical_zones(
        df: pd.DataFrame, eps_pct: float = 0.012, min_touches: int = 2
    ) -> list[dict[str, Any]]:
        """Identify S/R zones using swing highs/lows clustered with DBSCAN."""
        if len(df) < 20:
            return []

        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values

        swing_highs = []
        swing_lows = []

        # Find local swing highs and lows (5-candle window)
        for i in range(2, len(df) - 2):
            if highs[i] == max(highs[i - 2 : i + 3]):
                swing_highs.append(highs[i])
            if lows[i] == min(lows[i - 2 : i + 3]):
                swing_lows.append(lows[i])

        # Default fallback to all highs/lows if swings are too few
        if len(swing_highs) < 3:
            swing_highs = list(highs)
        if len(swing_lows) < 3:
            swing_lows = list(lows)

        current_price = closes[-1]
        eps = current_price * eps_pct

        zones = []

        # Cluster support zones (from swing lows)
        if swing_lows:
            X_low = np.array(swing_lows).reshape(-1, 1)
            clustering_low = DBSCAN(eps=eps, min_samples=min_touches).fit(X_low)
            labels_low = clustering_low.labels_

            for cluster_idx in set(labels_low):
                if cluster_idx == -1:
                    continue  # Ignore noise
                cluster_prices = X_low[labels_low == cluster_idx]
                zones.append(
                    {
                        "type": "support",
                        "min": float(np.min(cluster_prices)),
                        "max": float(np.max(cluster_prices)),
                        "touches": int(len(cluster_prices)),
                        "avg": float(np.mean(cluster_prices)),
                    }
                )

        # Cluster resistance zones (from swing highs)
        if swing_highs:
            X_high = np.array(swing_highs).reshape(-1, 1)
            clustering_high = DBSCAN(eps=eps, min_samples=min_touches).fit(X_high)
            labels_high = clustering_high.labels_

            for cluster_idx in set(labels_high):
                if cluster_idx == -1:
                    continue  # Ignore noise
                cluster_prices = X_high[labels_high == cluster_idx]
                zones.append(
                    {
                        "type": "resistance",
                        "min": float(np.min(cluster_prices)),
                        "max": float(np.max(cluster_prices)),
                        "touches": int(len(cluster_prices)),
                        "avg": float(np.mean(cluster_prices)),
                    }
                )

        # Sort zones by price level
        zones.sort(key=lambda z: z["avg"])
        return zones

    @staticmethod
    def _prepare_sequence_data(
        df: pd.DataFrame, seq_len: int = 30
    ) -> tuple[np.ndarray, np.ndarray, list[dict[str, Any]]]:
        """Prepares normalized sequences and labels for sequence labeling."""
        highs = df["high"].values
        lows = df["low"].values
        closes = df["close"].values
        opens = df["open"].values
        volumes = df["volume"].values

        # 1. Get ground truth zones using full history DBSCAN
        classical_zones = SupportResistanceEngine.detect_classical_zones(
            df, eps_pct=0.012, min_touches=2
        )

        # 2. Label each candle: 0=neither, 1=support, 2=resistance
        labels = np.zeros(len(df), dtype=int)
        for i in range(len(df)):
            low_i = lows[i]
            high_i = highs[i]

            # Check support
            for zone in classical_zones:
                if zone["type"] == "support" and zone["min"] <= low_i <= zone["max"]:
                    labels[i] = 1
                    break

            # Check resistance (resistance takes priority or overrides if overlap)
            if labels[i] == 0:
                for zone in classical_zones:
                    if zone["type"] == "resistance" and zone["min"] <= high_i <= zone["max"]:
                        labels[i] = 2
                        break

        # 3. Build sliding window sequences
        features = np.column_stack([opens, highs, lows, closes, volumes])

        X_seq = []
        y_seq = []

        for i in range(len(df) - seq_len + 1):
            window = features[i : i + seq_len].copy()
            # Normalize price by the first candle close in sequence
            ref_close = window[0, 3] if window[0, 3] != 0 else 1.0
            window[:, 0:4] = window[:, 0:4] / ref_close

            # Normalize volume by its mean in sequence
            vol_mean = np.mean(window[:, 4]) if np.mean(window[:, 4]) != 0 else 1.0
            window[:, 4] = window[:, 4] / vol_mean

            X_seq.append(window)
            y_seq.append(labels[i : i + seq_len])

        return np.array(X_seq), np.array(y_seq), classical_zones

    @classmethod
    def train_and_evaluate_bilstm(
        cls, df: pd.DataFrame, symbol: str, seq_len: int = 30, epochs: int = 8
    ) -> dict[str, Any]:
        """Trains BiLSTM model on historical candles and reports out-of-sample performance."""
        if len(df) < seq_len + 20:
            return {"precision": None, "recall": None, "f1": None, "dl_zones": [], "is_available": False}

        X, y, classical_zones = cls._prepare_sequence_data(df, seq_len=seq_len)

        # Train-Test Split (Walk-forward out-of-sample: 80% train, 20% test)
        split_idx = int(len(X) * 0.8)
        X_train, X_test = X[:split_idx], X[split_idx:]
        y_train, y_test = y[:split_idx], y[split_idx:]

        device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
        model = SRSequenceLabeler(input_dim=5, hidden_dim=32, num_classes=3).to(device)
        criterion = nn.CrossEntropyLoss()
        optimizer = optim.Adam(model.parameters(), lr=0.01)

        # Convert to tensors
        X_tr_t = torch.tensor(X_train, dtype=torch.float32).to(device)
        y_tr_t = torch.tensor(y_train, dtype=torch.long).to(device)
        X_te_t = torch.tensor(X_test, dtype=torch.float32).to(device)
        torch.tensor(y_test, dtype=torch.long).to(device)

        # Lightweight training loop
        model.train()
        for _epoch in range(epochs):
            optimizer.zero_grad()
            outputs = model(X_tr_t)  # (batch, seq, 3)
            loss = criterion(outputs.view(-1, 3), y_tr_t.view(-1))
            loss.backward()
            optimizer.step()

        # Evaluate out-of-sample
        model.eval()
        with torch.no_grad():
            test_outputs = model(X_te_t)
            predictions = torch.argmax(test_outputs, dim=-1).cpu().numpy().flatten()
            targets = y_test.flatten()

        # Compute zone-touch event metrics (excluding class 0)
        mask = targets > 0
        if np.sum(mask) > 0:
            pred_events = predictions[mask]
            target_events = targets[mask]

            # Simple TP, FP, FN calculation
            tp = np.sum((pred_events == target_events) & (target_events > 0))
            fp = np.sum((pred_events != target_events) & (pred_events > 0))
            fn = np.sum((pred_events != target_events) & (target_events > 0))

            precision = float(tp / (tp + fp)) if (tp + fp) > 0 else 0.0
            recall = float(tp / (tp + fn)) if (tp + fn) > 0 else 0.0
            f1 = (
                float(2 * precision * recall / (precision + recall))
                if (precision + recall) > 0
                else 0.0
            )
        else:
            precision, recall, f1 = None, None, None


        # Generate predicted DL zones from the latest window
        latest_window = X[-1:]
        latest_window_t = torch.tensor(latest_window, dtype=torch.float32).to(device)

        with torch.no_grad():
            latest_out = model(latest_window_t)
            latest_preds = torch.argmax(latest_out, dim=-1).cpu().numpy()[0]

        # Map predictions back to price levels
        closes = df["close"].values
        lows = df["low"].values
        highs = df["high"].values

        dl_support_prices = []
        dl_resistance_prices = []

        # Map last seq_len items
        start_idx = len(df) - seq_len
        for offset in range(seq_len):
            idx = start_idx + offset
            pred_class = latest_preds[offset]
            if pred_class == 1:
                dl_support_prices.append(lows[idx])
            elif pred_class == 2:
                dl_resistance_prices.append(highs[idx])

        # Cluster DL prices
        dl_zones = []
        current_price = closes[-1]
        eps = current_price * 0.012

        if dl_support_prices:
            X_s = np.array(dl_support_prices).reshape(-1, 1)
            db_s = DBSCAN(eps=eps, min_samples=1).fit(X_s)
            for cid in set(db_s.labels_):
                c_pr = X_s[db_s.labels_ == cid]
                dl_zones.append(
                    {
                        "type": "support",
                        "min": float(np.min(c_pr)),
                        "max": float(np.max(c_pr)),
                        "touches": int(len(c_pr)),
                        "avg": float(np.mean(c_pr)),
                    }
                )

        if dl_resistance_prices:
            X_r = np.array(dl_resistance_prices).reshape(-1, 1)
            db_r = DBSCAN(eps=eps, min_samples=1).fit(X_r)
            for cid in set(db_r.labels_):
                c_pr = X_r[db_r.labels_ == cid]
                dl_zones.append(
                    {
                        "type": "resistance",
                        "min": float(np.min(c_pr)),
                        "max": float(np.max(c_pr)),
                        "touches": int(len(c_pr)),
                        "avg": float(np.mean(c_pr)),
                    }
                )

        dl_zones.sort(key=lambda z: z["avg"])

        # Persist trained weights and evaluation metrics only outside stateless
        # production pods; sanitize symbol to prevent path traversal and store
        # metrics as JSON instead of unsafe pickle.
        if not settings.is_production:
            safe_symbol = re.sub(r"[^A-Za-z0-9._-]", "_", symbol)
            model_path = MODEL_DIR / f"sr_lstm_{safe_symbol}.pth"
            metrics_path = MODEL_DIR / f"sr_metrics_{safe_symbol}.json"
            try:
                MODEL_DIR.mkdir(parents=True, exist_ok=True)
                torch.save(model.state_dict(), model_path)
                metrics_path.write_text(
                    json.dumps({"precision": precision, "recall": recall, "f1": f1}),
                    encoding="utf-8",
                )
            except Exception as e:
                logger.warning(f"Failed to persist sr_service model/metrics for {symbol}: {e}")

        return {
            "precision": float(round(precision, 4)) if precision is not None else None,
            "recall": float(round(recall, 4)) if recall is not None else None,
            "f1": float(round(f1, 4)) if f1 is not None else None,
            "dl_zones": dl_zones,
            "classical_zones": classical_zones,
        }


# Sequence Labeler model class alias
SRSequenceLabeler = SRBiLSTM
