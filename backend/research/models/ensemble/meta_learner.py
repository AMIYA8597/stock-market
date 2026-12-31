"""Ensemble Meta-Learner — Trains Logistic Regression and LightGBM on layer scores."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.calibration import CalibratedClassifierCV, FrozenEstimator
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import brier_score_loss
from sklearn.model_selection import TimeSeriesSplit

logger = logging.getLogger(__name__)

MODEL_DIR = Path(__file__).parent.parent.parent.parent / "data" / "models"


class EnsembleMetaLearner:
    """Trains meta-models on sub-scores to predict direction probability."""

    def __init__(self, model_type: str = "logistic"):
        self.model_type = model_type
        self.lr_model: CalibratedClassifierCV | None = None
        self.lgb_model: CalibratedClassifierCV | None = None
        self.feature_names = ["technical", "pattern", "momentum", "regime", "xgboost", "sentiment"]
        self.best_model_name = "logistic"
        self.coefficients: dict[str, float] | None = None

    def save(self, path: Path | str | None = None) -> None:
        """Serialize meta-learner instance to disk with SHA-256 manifest."""
        from app.core.artifact_integrity import safe_pickle_dump

        os.makedirs(MODEL_DIR, exist_ok=True)
        target_path = path or (MODEL_DIR / "ensemble_meta_learner.pkl")
        safe_pickle_dump(self, target_path)
        logger.info(f"EnsembleMetaLearner saved to {target_path}")

    @classmethod
    def load(cls, path: Path | str | None = None) -> EnsembleMetaLearner:
        """Load meta-learner instance from disk after verifying SHA-256 manifest."""
        from app.core.artifact_integrity import safe_pickle_load

        target_path = path or (MODEL_DIR / "ensemble_meta_learner.pkl")
        if not os.path.exists(target_path):
            logger.warning(
                f"Meta-learner checkpoint not found at {target_path}, returning default instance."
            )
            return cls()
        obj = safe_pickle_load(target_path)
        logger.info(f"EnsembleMetaLearner loaded from {target_path}")
        return obj

    def prepare_training_data(self, symbols: list[str]) -> tuple[pd.DataFrame, pd.Series]:
        """Fetch historical data and generate sub-scores for training."""
        import yfinance as yf

        X_list = []
        y_list = []

        # Make imports dynamic to avoid circular dependencies
        from app.services.prediction_engine import (
            score_momentum,
            score_patterns,
            score_technical,
        )

        for symbol in symbols:
            logger.info(f"Generating training data for {symbol}...")
            # Fetch 2 years of history
            ticker = yf.Ticker(symbol)
            df = ticker.history(period="2y", interval="1d")
            if df.empty or len(df) < 120:
                logger.warning(f"Insufficient history for {symbol}")
                continue

            df.columns = [c.lower() for c in df.columns]
            df = df.rename(
                columns={"stock splits": "stock_splits", "capital gains": "capital_gains"}
            )
            df = df[["open", "high", "low", "close", "volume"]].dropna()
            df = df.reset_index().rename(columns={"Date": "time", "Datetime": "time"})
            df["time"] = pd.to_datetime(df["time"]).dt.tz_localize(None)
            df.index = pd.DatetimeIndex(df["time"])
            df.index.name = None

            # Add required indicator features to df
            from research.feature_engineering.price_factors import PriceFactorsBuilder
            from research.feature_engineering.volatility_factors import VolatilityFactorsBuilder

            df = PriceFactorsBuilder().transform(df)
            df = VolatilityFactorsBuilder().transform(df)

            df.ta.rsi(length=14, append=True)
            df.ta.macd(fast=12, slow=26, signal=9, append=True)
            df.ta.ema(length=9, append=True)
            df.ta.ema(length=21, append=True)
            df.ta.ema(length=50, append=True)
            df.ta.ema(length=200, append=True)
            df.ta.bbands(length=20, std=2, append=True)
            df.ta.atr(length=14, append=True)
            df.ta.vwap(append=True)
            df.ta.adx(length=14, append=True)
            df.ta.stoch(k=14, d=3, append=True)
            df.ta.obv(append=True)
            df.ta.supertrend(length=10, multiplier=3.0, append=True)
            df.ta.cdl_pattern(name="all", append=True)
            cols_to_drop = [c for c in df.columns if "SUPERTl" in c or "SUPERTs" in c]
            df = df.drop(columns=cols_to_drop, errors="ignore")

            # Standardize column names
            rename_map = {}
            RSI_col = (
                "RSI_14" if "RSI_14" in df.columns else [c for c in df.columns if "RSI" in c][0]
            )
            MACDh_col = (
                "MACDh_12_26_9"
                if "MACDh_12_26_9" in df.columns
                else [c for c in df.columns if "MACDh" in c][0]
            )
            BBP_col = (
                "BBP_20_2.0_2.0"
                if "BBP_20_2.0_2.0" in df.columns
                else (
                    "BBP_20_2.0"
                    if "BBP_20_2.0" in df.columns
                    else [c for c in df.columns if "BBP" in c][0]
                )
            )
            ATR_col = (
                "ATRr_14" if "ATRr_14" in df.columns else [c for c in df.columns if "ATR" in c][0]
            )
            ADX_col = (
                "ADX_14" if "ADX_14" in df.columns else [c for c in df.columns if "ADX" in c][0]
            )

            if RSI_col != "RSI_14":
                rename_map[RSI_col] = "RSI_14"
            if MACDh_col != "MACDh_12_26_9":
                rename_map[MACDh_col] = "MACDh_12_26_9"
            if BBP_col != "BBP_20_2.0":
                rename_map[BBP_col] = "BBP_20_2.0"
            if ATR_col != "ATRr_14":
                rename_map[ATR_col] = "ATRr_14"
            if ADX_col != "ADX_14":
                rename_map[ADX_col] = "ADX_14"

            if rename_map:
                df = df.rename(columns=rename_map)

            df = df.replace([np.inf, -np.inf], np.nan).dropna()

            if len(df) < 100:
                continue

            # Target: 5-day forward return direction
            df["target_5d"] = (df["close"].shift(-5) / df["close"]) - 1.0
            df["label"] = (df["target_5d"] > 0).astype(int)

            # We generate walk-forward predictions for XGBoost with a step size of 21 days
            xgb_scores = np.zeros(len(df))

            # Simple walk forward XGBoost simulation to prevent lookahead bias
            # Start at index 60
            for idx in range(60, len(df)):
                # We train a quick XGBoost model using data up to idx-6 to predict at idx
                df_slice = df.iloc[: idx + 1]
                # To make it fast, we fit a model every 21 steps and predict the block,
                # but for simplicity and correctness, let's train a lightweight XGBoost model
                # on historical slice.
                if idx % 21 == 0 or idx == 60:
                    train_df = df.iloc[: idx - 5]
                    # Simple train
                    import xgboost as xgb
                    from sklearn.preprocessing import StandardScaler

                    features_xgb = [
                        "ret_1d",
                        "ret_5d",
                        "ret_21d",
                        "momentum_63d",
                        "RSI_14",
                        "MACDh_12_26_9",
                        "BBP_20_2.0",
                        "ATRr_14",
                        "ADX_14",
                        "realized_vol_21d",
                        "yang_zhang_vol_21d",
                        "dist_52w_high",
                        "dist_52w_low",
                        "drawdown",
                        "range_pct",
                        "close_to_open",
                    ]
                    # Rename columns to avoid key errors
                    X_train = train_df[features_xgb].dropna()
                    y_train = train_df["label"].loc[X_train.index]
                    if len(X_train) > 20:
                        scaler = StandardScaler()
                        X_train_s = scaler.fit_transform(X_train)
                        clf = xgb.XGBClassifier(
                            n_estimators=30,
                            max_depth=3,
                            learning_rate=0.1,
                            use_label_encoder=False,
                            eval_metric="logloss",
                            random_state=42,
                            verbosity=0,
                        )
                        clf.fit(X_train_s, y_train)
                        self_scaler = scaler
                        self_clf = clf
                    else:
                        self_clf = None

                if "self_clf" in locals() and self_clf is not None:
                    row = df.iloc[[idx]][features_xgb]
                    if not row.isnull().any().any():
                        row_s = self_scaler.transform(row)
                        prob = float(self_clf.predict_proba(row_s)[0][1])
                        xgb_scores[idx] = (prob - 0.5) * 2.0
                    else:
                        xgb_scores[idx] = 0.0
                else:
                    xgb_scores[idx] = 0.0

            # Compute other subscores for each row from index 60 onwards
            for idx in range(60, len(df) - 5):
                df_slice = df.iloc[: idx + 1]
                tech = score_technical(df_slice)
                patt = score_patterns(df_slice)
                mom = score_momentum(df_slice)

                # Fast regime detection proxy to prevent statsmodels loop overhead
                ret_63d = (
                    float(
                        (
                            df_slice["close"].iloc[-1]
                            / df_slice["close"].iloc[max(0, len(df_slice) - 64)]
                        )
                        - 1.0
                    )
                    if len(df_slice) >= 64
                    else 0.0
                )
                realized_vol = (
                    float(
                        np.log(df_slice["close"] / df_slice["close"].shift(1))
                        .rolling(21)
                        .std()
                        .iloc[-1]
                    )
                    if len(df_slice) >= 22
                    else 0.02
                )
                ann_vol = realized_vol * np.sqrt(252)
                sharpe_proxy = ret_63d / (ann_vol + 1e-6)
                reg_val = 1.0 if sharpe_proxy > 0.5 else (-1.0 if sharpe_proxy < -0.5 else 0.0)

                # Use real observed sentiment only — never synthesize from return + hash noise
                sentiment_score = (
                    float(df_slice["sentiment_score"].iloc[-1])
                    if "sentiment_score" in df_slice.columns
                    and pd.notna(df_slice["sentiment_score"].iloc[-1])
                    else 0.0
                )

                X_list.append(
                    {
                        "date": pd.Timestamp(df["time"].iloc[idx]),
                        "symbol": symbol,
                        "technical": tech["score"],
                        "pattern": patt["pattern_score"],
                        "momentum": mom["momentum_score"],
                        "regime": reg_val,
                        "xgboost": xgb_scores[idx],
                        "sentiment": sentiment_score,
                        "target_5d": float(df["target_5d"].iloc[idx]),
                        "close": float(df["close"].iloc[idx]),
                    }
                )
                y_list.append(df["label"].iloc[idx])

        X_df = pd.DataFrame(X_list)
        y_ser = pd.Series(y_list)
        if not X_df.empty and "date" in X_df.columns:
            order = np.argsort(pd.to_datetime(X_df["date"]).to_numpy(), kind="mergesort")
            X_df = X_df.iloc[order].reset_index(drop=True)
            y_ser = y_ser.iloc[order].reset_index(drop=True)
        return X_df, y_ser

    @staticmethod
    def _build_date_purged_splits(
        X: pd.DataFrame, n_splits: int = 5, gap_dates: int = 5
    ) -> list[tuple[np.ndarray, np.ndarray]]:
        """Build chronological splits grouped strictly by date with purge/embargo gap.

        Guarantees no future date of stock A ever enters training for past/same date of stock B.
        """
        if "date" not in X.columns:
            n_samples = len(X)
            gap = max(1, min(gap_dates, n_samples // 20))
            return list(TimeSeriesSplit(n_splits=n_splits, gap=gap).split(X))

        dates = pd.to_datetime(X["date"]).to_numpy()
        unique_dates = np.sort(np.unique(dates))
        n_dates = len(unique_dates)
        if n_dates < n_splits + 2:
            gap = max(1, min(gap_dates, len(X) // 20))
            return list(TimeSeriesSplit(n_splits=n_splits, gap=gap).split(X))

        effective_gap = max(0, min(gap_dates, max(0, n_dates // (n_splits + 1) - 1)))
        date_tscv = TimeSeriesSplit(n_splits=n_splits, gap=effective_gap)
        splits: list[tuple[np.ndarray, np.ndarray]] = []
        for tr_d_idx, te_d_idx in date_tscv.split(unique_dates):
            tr_dates = unique_dates[tr_d_idx]
            te_dates = unique_dates[te_d_idx]
            train_idx = np.flatnonzero(np.isin(dates, tr_dates))
            test_idx = np.flatnonzero(np.isin(dates, te_dates))
            if len(train_idx) > 0 and len(test_idx) > 0:
                splits.append((train_idx, test_idx))
        if not splits:
            gap = max(1, min(gap_dates, len(X) // 20))
            return list(TimeSeriesSplit(n_splits=n_splits, gap=gap).split(X))
        return splits

    def train(self, X: pd.DataFrame, y: pd.Series) -> dict[str, Any]:
        """Train models using purged date-based TimeSeriesSplit and holdout calibration."""
        if "date" in X.columns:
            order = np.argsort(pd.to_datetime(X["date"]).to_numpy(), kind="mergesort")
            X = X.iloc[order].reset_index(drop=True)
            y = y.iloc[order].reset_index(drop=True)

        cv_splits = self._build_date_purged_splits(X, n_splits=5, gap_dates=5)

        lr_briers = []
        lgb_briers = []
        old_briers = []

        # Iterate splits for out-of-sample validation with separate fit & calibration windows
        for train_idx, test_idx in cv_splits:
            X_train, X_test = X.iloc[train_idx], X.iloc[test_idx]
            y_train, y_test = y.iloc[train_idx], y.iloc[test_idx]

            X_train_feat = X_train[self.feature_names]
            X_test_feat = X_test[self.feature_names]

            # Dedicated chronological calibration split inside train window (never in-sample)
            cal_split = max(1, int(len(X_train_feat) * 0.75))
            use_holdout_cal = (
                len(X_train_feat) - cal_split >= 10
                and y_train.iloc[:cal_split].nunique() >= 2
                and y_train.iloc[cal_split:].nunique() >= 2
            )
            if use_holdout_cal:
                X_fit, y_fit = X_train_feat.iloc[:cal_split], y_train.iloc[:cal_split]
                X_cal, y_cal = X_train_feat.iloc[cal_split:], y_train.iloc[cal_split:]
            else:
                X_fit, y_fit = X_train_feat, y_train
                X_cal, y_cal = None, None

            # 1. Old fixed weight prediction probability proxy
            old_signal = (
                X_test_feat["technical"] * 0.30
                + X_test_feat["pattern"] * 0.15
                + X_test_feat["momentum"] * 0.20
                + X_test_feat["regime"] * 0.10
                + X_test_feat["xgboost"] * 0.25
            )
            old_prob = (old_signal + 1.0) / 2.0
            old_brier = brier_score_loss(y_test, old_prob)
            old_briers.append(old_brier)

            # 2. Logistic Regression (fit on X_fit, calibrate on chronological holdout X_cal)
            lr = LogisticRegression(random_state=42)
            lr.fit(X_fit, y_fit)
            if X_cal is not None and y_cal is not None:
                cal_lr = CalibratedClassifierCV(estimator=FrozenEstimator(lr), method="sigmoid")
                cal_lr.fit(X_cal, y_cal)
                lr_prob = cal_lr.predict_proba(X_test_feat)[:, 1]
            else:
                lr_prob = lr.predict_proba(X_test_feat)[:, 1]
            lr_briers.append(brier_score_loss(y_test, lr_prob))

            # 3. LightGBM (fit on X_fit, calibrate on chronological holdout X_cal)
            lgb_clf = lgb.LGBMClassifier(
                n_estimators=30, max_depth=3, learning_rate=0.05, random_state=42, verbose=-1
            )
            lgb_clf.fit(X_fit, y_fit)
            if X_cal is not None and y_cal is not None:
                cal_lgb = CalibratedClassifierCV(estimator=FrozenEstimator(lgb_clf), method="isotonic")
                cal_lgb.fit(X_cal, y_cal)
                lgb_prob = cal_lgb.predict_proba(X_test_feat)[:, 1]
            else:
                lgb_prob = lgb_clf.predict_proba(X_test_feat)[:, 1]
            lgb_briers.append(brier_score_loss(y_test, lgb_prob))

        # Train final models with purged chronological date-level CV (never shuffled cv=5)
        final_splits = cv_splits
        lr_final = LogisticRegression(random_state=42)
        self.lr_model = CalibratedClassifierCV(estimator=lr_final, method="sigmoid", cv=final_splits)
        self.lr_model.fit(X[self.feature_names], y)

        lgb_final = lgb.LGBMClassifier(
            n_estimators=30, max_depth=3, learning_rate=0.05, random_state=42, verbose=-1
        )
        self.lgb_model = CalibratedClassifierCV(estimator=lgb_final, method="isotonic", cv=final_splits)
        self.lgb_model.fit(X[self.feature_names], y)

        # Log coefficients and feature importances
        coefs = self.lr_model.calibrated_classifiers_[0].estimator.coef_[0]
        self.coefficients = dict(zip(self.feature_names, [float(c) for c in coefs], strict=False))
        logger.info("Logistic Regression Meta-learner coefficients:")
        for name, coef in zip(self.feature_names, coefs, strict=False):
            logger.info(f"  {name}: {coef:.4f}")

        mean_lr_brier = np.mean(lr_briers)
        mean_lgb_brier = np.mean(lgb_briers)
        mean_old_brier = np.mean(old_briers)

        logger.info("Mean Out-Of-Sample Brier Scores:")
        logger.info(f"  Old Fixed-Weight: {mean_old_brier:.5f}")
        logger.info(f"  Logistic Meta:    {mean_lr_brier:.5f}")
        logger.info(f"  LightGBM Meta:    {mean_lgb_brier:.5f}")

        # Determine winner based on Brier score (lower is better)
        if mean_lr_brier <= mean_lgb_brier:
            self.best_model_name = "logistic"
        else:
            self.best_model_name = "lightgbm"

        logger.info(f"Selected best ensemble meta-learner model: {self.best_model_name}")

        return {
            "old_fixed_brier": mean_old_brier,
            "logistic_brier": mean_lr_brier,
            "lightgbm_brier": mean_lgb_brier,
            "best_model": self.best_model_name,
            "coefficients": dict(zip(self.feature_names, [float(c) for c in coefs], strict=False)),
        }

    def predict_proba(self, scores: list[float]) -> float:
        """Predict the probability of upward movement from layer scores."""
        X_pred = pd.DataFrame([scores], columns=self.feature_names)
        if self.best_model_name == "logistic" and self.lr_model is not None:
            return float(self.lr_model.predict_proba(X_pred)[0][1])
        elif self.lgb_model is not None:
            return float(self.lgb_model.predict_proba(X_pred)[0][1])
        else:
            # Fallback to simple average or predefined weights if not trained
            WEIGHTS = [0.30, 0.15, 0.20, 0.10, 0.25]
            raw = sum(s * w for s, w in zip(scores, WEIGHTS, strict=False))
            return float(np.clip((raw + 1.0) / 2.0, 0.0, 1.0))
