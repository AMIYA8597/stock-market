"""Regime detector by combining HMM posteriors and state GARCH dynamics."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from research.models.hmm_garch.forecaster import forecast_state_garch_vol
from research.models.hmm_garch.garch import GarchParams, fit_garch_11, garch_conditional_variance
from research.models.hmm_garch.hmm import StudentTHMM


@dataclass(slots=True)
class RegimeDetectionResult:
    states: np.ndarray
    posterior_probs: np.ndarray
    conditional_vol: np.ndarray
    forecast_5d: np.ndarray
    forecast_21d: np.ndarray
    state_garch_params: dict[int, GarchParams]


def detect_regime(
    returns: np.ndarray,
    hmm: StudentTHMM | None = None,
    *,
    train_size: int | None = None,
) -> RegimeDetectionResult:
    """Run causal HMM + per-state GARCH fit using forward-only filtering (no Viterbi leakage)."""
    r = np.asarray(returns, dtype=float).reshape(-1)
    model = hmm or StudentTHMM(n_states=4)
    if not hasattr(model, "fitted") or not model.fitted:
        fit_slice = r[:train_size] if train_size is not None and train_size > 10 else r
        model.fit(fit_slice)
        model.fitted = True

    # Strictly causal forward-only state filtering (never backward Viterbi on live/eval paths)
    probs = model.predict_live_filter(r)
    states = np.argmax(probs, axis=1)

    state_params: dict[int, GarchParams] = {}
    cond_vol = np.zeros_like(r)
    garch_fit_end = train_size if train_size is not None and train_size > 30 else len(r)

    for k in range(model.n_states):
        idx_fit = np.where(states[:garch_fit_end] == k)[0]
        idx_all = np.where(states == k)[0]
        if len(idx_fit) < 30:
            state_params[k] = GarchParams(omega=1e-6, alpha=0.05, beta=0.9)
            continue

        eps_fit = r[idx_fit] - model.mu_[k]
        params = fit_garch_11(eps_fit)
        state_params[k] = params

        init_var = float(np.var(eps_fit))
        eps_all = r[idx_all] - model.mu_[k]
        sigma2_k = garch_conditional_variance(eps_all, params, init_var=init_var)
        cond_vol[idx_all] = np.sqrt(sigma2_k)

    # Fill missing vols from nearest non-zero values.
    if np.any(cond_vol == 0.0):
        nz = cond_vol[cond_vol > 0]
        fallback = float(np.mean(nz)) if len(nz) > 0 else float(np.std(r))
        cond_vol[cond_vol == 0.0] = fallback

    current_state = int(states[-1])
    current_params = state_params[current_state]
    last_eps2 = float((r[-1] - model.mu_[current_state]) ** 2)
    last_sigma2 = float(cond_vol[-1] ** 2)

    forecast_5d = forecast_state_garch_vol(last_sigma2, last_eps2, current_params, 5)
    forecast_21d = forecast_state_garch_vol(last_sigma2, last_eps2, current_params, 21)

    return RegimeDetectionResult(
        states=states,
        posterior_probs=probs,
        conditional_vol=cond_vol,
        forecast_5d=forecast_5d,
        forecast_21d=forecast_21d,
        state_garch_params=state_params,
    )
