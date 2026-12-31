"""CVaR portfolio optimizer using scenario tail minimization."""

from __future__ import annotations

import numpy as np


def _project_capped_simplex(weights: np.ndarray, max_weight: float) -> np.ndarray:
    """Project weights onto {w >= 0, w <= max_weight, sum(w) == 1} without violating caps."""
    n_assets = len(weights)
    if n_assets == 0:
        return weights
    cap = float(max(max_weight, 1.0 / n_assets))
    w = np.clip(np.asarray(weights, dtype=float), 0.0, cap)
    if w.sum() <= 1e-12:
        return np.full(n_assets, 1.0 / n_assets, dtype=float)

    # Iterative water-filling redistribution respecting [0, cap]
    for _ in range(n_assets + 2):
        total = float(w.sum())
        diff = 1.0 - total
        if abs(diff) <= 1e-12:
            break
        if diff > 0:
            free = w < cap - 1e-12
            if not np.any(free):
                break
            free_sum = float(w[free].sum())
            if free_sum > 1e-12:
                w[free] += diff * (w[free] / free_sum)
            else:
                w[free] += diff / float(np.sum(free))
            w = np.minimum(w, cap)
        else:
            free = w > 1e-12
            if not np.any(free):
                break
            w[free] += diff * (w[free] / float(w[free].sum()))
            w = np.maximum(w, 0.0)
    return w


def optimize_cvar(returns: np.ndarray, alpha: float = 0.95, max_weight: float = 0.20) -> np.ndarray:
    """Approximate CVaR minimization via projected gradient on scenario losses."""
    r = np.asarray(returns, dtype=float)
    n_assets = r.shape[1]
    if n_assets == 0:
        return np.array([], dtype=float)
    w = np.ones(n_assets) / n_assets

    for _ in range(400):
        portfolio_returns = r @ w
        losses = -portfolio_returns
        var = np.quantile(losses, alpha)
        tail_mask = losses >= var

        if not np.any(tail_mask):
            break

        grad = -np.mean(r[tail_mask], axis=0)
        w = _project_capped_simplex(w - 0.05 * grad, max_weight)

    return w
