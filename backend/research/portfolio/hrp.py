"""Hierarchical Risk Parity implementation."""

from __future__ import annotations

import numpy as np
from scipy.cluster.hierarchy import leaves_list, linkage


def _corr_distance(corr: np.ndarray) -> np.ndarray:
    clipped = np.clip(np.nan_to_num(corr, nan=0.0), -1.0, 1.0)
    return np.sqrt(np.clip((1.0 - clipped) / 2.0, 0.0, 1.0))


def _cluster_variance(cov: np.ndarray, idx: np.ndarray) -> float:
    sub = cov[np.ix_(idx, idx)]
    diag = np.maximum(np.diag(sub), 1e-12)
    ivp = 1.0 / diag
    ivp_sum = float(ivp.sum())
    ivp = ivp / ivp_sum if ivp_sum > 0 else np.full(len(idx), 1.0 / len(idx))
    return float(max(float(ivp.T @ sub @ ivp), 0.0))


def _recursive_bisection(cov: np.ndarray, sort_ix: np.ndarray) -> np.ndarray:
    w = np.ones(len(sort_ix))
    clusters = [sort_ix]

    while clusters:
        cluster = clusters.pop(0)
        if len(cluster) <= 1:
            continue

        split = len(cluster) // 2
        left = cluster[:split]
        right = cluster[split:]

        v_left = _cluster_variance(cov, left)
        v_right = _cluster_variance(cov, right)
        denom = v_left + v_right
        alpha = 0.5 if denom <= 1e-12 else v_right / denom

        left_mask = np.isin(sort_ix, left)
        right_mask = np.isin(sort_ix, right)
        w[left_mask] *= alpha
        w[right_mask] *= 1.0 - alpha

        clusters.append(left)
        clusters.append(right)

    w = np.clip(w, 0.0, 1.0)
    w_sum = float(w.sum())
    if w_sum <= 1e-12:
        return np.full(len(sort_ix), 1.0 / len(sort_ix))
    return w / w_sum


def hrp_weights(returns: np.ndarray) -> np.ndarray:
    """Compute HRP weights using Ward linkage and recursive bisection."""
    r = np.asarray(returns, dtype=float)
    if r.ndim == 1:
        r = r[:, None]
    n_assets = r.shape[1]
    if n_assets == 0:
        return np.array([], dtype=float)
    if n_assets == 1:
        return np.array([1.0], dtype=float)

    cov = np.atleast_2d(np.cov(r, rowvar=False))
    cov = np.nan_to_num(cov, nan=0.0, posinf=0.0, neginf=0.0)
    std = np.sqrt(np.maximum(np.diag(cov), 0.0))
    outer = np.outer(std, std)
    with np.errstate(divide="ignore", invalid="ignore"):
        corr = np.where(outer > 1e-12, cov / outer, 0.0)
    np.fill_diagonal(corr, 1.0)
    dist = _corr_distance(corr)

    tri = dist[np.triu_indices(dist.shape[0], k=1)]
    tri = np.nan_to_num(tri, nan=0.0, posinf=1.0, neginf=0.0)
    z = linkage(tri, method="ward")
    sort_ix = np.asarray(leaves_list(z), dtype=int)

    if len(sort_ix) < cov.shape[0]:
        missing = np.setdiff1d(np.arange(cov.shape[0]), sort_ix)
        sort_ix = np.concatenate([sort_ix, missing])

    w_sorted = _recursive_bisection(cov, sort_ix)
    w = np.zeros(cov.shape[0])
    for i, idx in enumerate(sort_ix):
        w[idx] = w_sorted[i]
    w = np.clip(w, 0.0, 1.0)
    w_sum = float(w.sum())
    if w_sum <= 1e-12:
        return np.full(cov.shape[0], 1.0 / cov.shape[0])
    return np.clip(w / w_sum, 0.0, 1.0)
