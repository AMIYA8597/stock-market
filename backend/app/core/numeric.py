"""Shared numeric helpers for API response serialization."""

import logging
import math

logger = logging.getLogger(__name__)


def safe_round(val: float | None, places: int) -> float:
    """Round a float for wire serialization, guarding against NaN/Inf.

    A NaN/Inf value here means the underlying metric is genuinely undefined
    (e.g. Sharpe ratio with zero volatility), not that it equals zero. The
    response schemas this feeds are non-nullable Decimal fields, so the
    metric is coerced to 0.0 rather than failing the whole response — but
    that coercion is logged so it never passes as a silent, accidental fact.
    """
    if val is None or math.isnan(val) or math.isinf(val):
        logger.warning("safe_round: coercing undefined value (%r) to 0.0", val)
        return 0.0
    return round(float(val), places)


def wilder_rsi(closes, period: int = 14) -> float:
    """Latest Wilder RSI (the standard charting RSI), or 50.0 without enough data.

    Seeds with the simple mean of the first ``period`` moves, then applies
    Wilder smoothing avg = (prev * (period - 1) + current) / period.
    A series with no movement is neutral (50), not overbought (100).
    """
    import numpy as np

    arr = np.asarray(closes, dtype=float)
    deltas = np.diff(arr)
    if len(deltas) < period:
        return 50.0
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    for g, loss in zip(gains[period:], losses[period:], strict=True):
        avg_gain = (avg_gain * (period - 1) + g) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_gain == 0 and avg_loss == 0:
        return 50.0
    if avg_loss == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
