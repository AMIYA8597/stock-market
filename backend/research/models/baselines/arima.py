"""ARIMA Baseline for Directional Classification (strictly out-of-sample)."""

from __future__ import annotations

import logging

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


class ARIMADirectionalClassifier:
    """ARIMA baseline fitted strictly on training returns and forecast out-of-sample."""

    def __init__(self, order: tuple[int, int, int] = (1, 0, 1)) -> None:
        self.order = order
        self._fitted_results = None

    def _extract_returns(self, X: pd.DataFrame | pd.Series) -> np.ndarray:
        if isinstance(X, pd.Series):
            return X.pct_change().dropna().to_numpy(dtype=float) if X.abs().mean() > 1.0 else X.dropna().to_numpy(dtype=float)
        if "ret_1d" in X.columns:
            return X["ret_1d"].dropna().to_numpy(dtype=float)
        if "close" in X.columns:
            return X["close"].pct_change().dropna().to_numpy(dtype=float)
        raise ValueError("ARIMA baseline requires 'ret_1d' or 'close' column.")

    def fit(self, X: pd.DataFrame | pd.Series, y: pd.Series | None = None) -> ARIMADirectionalClassifier:
        """Fit ARIMA strictly on the training window."""
        try:
            from statsmodels.tsa.arima.model import ARIMA
        except ImportError:
            logger.error("statsmodels is required for ARIMA baseline")
            self._fitted_results = None
            return self

        returns = self._extract_returns(X)
        if len(returns) < max(sum(self.order) + 5, 10):
            self._fitted_results = None
            return self

        try:
            model = ARIMA(returns, order=self.order, enforce_stationarity=False)
            self._fitted_results = model.fit()
        except Exception as exc:
            logger.error("ARIMA fitting failed: %s", exc)
            self._fitted_results = None
        return self

    def predict_proba(self, X: pd.DataFrame | pd.Series) -> pd.Series:
        """Forecast strictly forward out-of-sample from the training-window fit."""
        idx = X.index
        n = len(X)
        if n == 0:
            return pd.Series([], index=idx, dtype=float)
        if self._fitted_results is None:
            return pd.Series(0.5, index=idx, dtype=float)

        try:
            preds = np.asarray(self._fitted_results.forecast(steps=n), dtype=float)
            probs = (preds > 0.0).astype(float)
        except Exception as exc:
            logger.error("ARIMA forecast failed: %s", exc)
            probs = np.full(n, 0.5, dtype=float)

        return pd.Series(probs, index=idx, dtype=float)
