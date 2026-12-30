"""
Label functions for NQML.

Incomplete trailing horizon bars are returned as ``pd.NA`` (nullable ``Int8``)
rather than fabricated ``0`` labels so downstream ``.dropna()`` excludes them.
"""

import numpy as np
import pandas as pd

from nqml.labels.registry import label


@label("dir_1d")
def dir_1d(bars: pd.DataFrame) -> pd.Series:
    """Direction of 1-day forward return (NA on final incomplete bar)."""
    ret = bars["adj_close"].pct_change(1).shift(-1)
    out = pd.Series(pd.NA, index=bars.index, dtype="Int8")
    valid = ret.notna()
    out.loc[valid] = np.sign(ret.loc[valid]).astype("int8")
    return out


@label("dir_1d_dz")
def dir_1d_dz(bars: pd.DataFrame) -> pd.Series:
    """Direction of 1-day forward return with 10bps deadzone (NA on final bar)."""
    ret = bars["adj_close"].pct_change(1).shift(-1)
    out = pd.Series(pd.NA, index=bars.index, dtype="Int8")
    valid = ret.notna()
    out.loc[valid] = 0
    out.loc[ret > 0.0010] = 1
    out.loc[ret < -0.0010] = -1
    return out


@label("dir_5d")
def dir_5d(bars: pd.DataFrame) -> pd.Series:
    """Direction of 5-day forward return (NA on trailing 5 incomplete bars)."""
    ret = bars["adj_close"].pct_change(5).shift(-5)
    out = pd.Series(pd.NA, index=bars.index, dtype="Int8")
    valid = ret.notna()
    out.loc[valid] = np.sign(ret.loc[valid]).astype("int8")
    return out


@label("triple_barrier")
def triple_barrier(bars: pd.DataFrame) -> pd.Series:
    """
    Vector triple barrier (pt=1%, sl=1%, window=5).
    Returns 1 if PT hit first, -1 if SL hit first, 0 if time expiry,
    and pd.NA for the trailing 5 incomplete horizon bars.
    """
    close = bars["adj_close"].to_numpy(dtype=float)
    n = len(close)
    horizon = 5
    out = pd.Series(pd.NA, index=bars.index, dtype="Int8")

    for i in range(max(0, n - horizon)):
        c0 = close[i]
        if c0 == 0 or np.isnan(c0):
            continue
        pt = c0 * 1.01
        sl = c0 * 0.99
        hit = 0
        for j in range(i + 1, i + horizon + 1):
            c1 = close[j]
            if c1 >= pt:
                hit = 1
                break
            elif c1 <= sl:
                hit = -1
                break
        out.iloc[i] = hit

    return out
