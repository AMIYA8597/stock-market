"""Prediction core runs in a worker process; HMM EM vectorisation is exact.

Production 2026-12-07: with predictions on threads, /signals/{sym} took
35 s despite a 10 s deadline (GIL-bound pandas/HMM code starved the event
loop). The HMM fit (500 EM iterations with per-step Python loops) was ~75 %
of a prediction's CPU time.
"""

from __future__ import annotations

import asyncio
import multiprocessing
from concurrent.futures import ProcessPoolExecutor

import numpy as np
import pytest

from app.services import prediction_engine
from research.models.hmm_garch.hmm import _EPS, StudentTHMM


def _xi_reference(model: StudentTHMM, alpha_hat, beta, log_b):
    """The original per-time-step loop, kept here as the reference."""
    t_steps, k_states = alpha_hat.shape
    xi = np.zeros((t_steps - 1, k_states, k_states))
    for t in range(t_steps - 1):
        bt1 = np.exp(log_b[t + 1] - np.max(log_b[t + 1]))
        numer = alpha_hat[t][:, None] * model.A_ * bt1[None, :] * beta[t + 1][None, :]
        xi[t] = numer / (np.sum(numer) + _EPS)
    return xi


def _beta_reference(model: StudentTHMM, log_b, c):
    t_steps, k_states = log_b.shape
    beta = np.zeros((t_steps, k_states))
    beta[-1] = 1.0
    for t in range(t_steps - 2, -1, -1):
        bt1 = np.exp(log_b[t + 1] - np.max(log_b[t + 1]))
        beta[t] = (model.A_ * bt1[None, :] @ beta[t + 1][:, None]).ravel() / (c[t + 1] + _EPS)
    return beta


def test_vectorised_em_steps_match_reference_loops():
    returns = np.random.default_rng(7).normal(0, 0.01, 300)
    model = StudentTHMM(n_states=4, max_iter=3)
    model.fit(returns)  # non-trivial A_, mu_, sigma2_, nu_

    log_b = model._emission_logprob(returns)
    alpha_hat, c, _ = model._forward(log_b)
    beta = model._backward(log_b, c)
    _, xi = model._gamma_xi(alpha_hat, beta, log_b)

    np.testing.assert_allclose(beta, _beta_reference(model, log_b, c), rtol=1e-12, atol=1e-14)
    np.testing.assert_allclose(
        xi, _xi_reference(model, alpha_hat, beta, log_b), rtol=1e-12, atol=1e-14
    )


def test_prediction_workers_disabled_under_pytest():
    # Tests patch prediction functions in-process, so the pool must be off.
    assert prediction_engine._prediction_workers() == 0
    assert prediction_engine._get_process_pool() is None


@pytest.mark.asyncio
async def test_hmm_fit_round_trips_through_spawned_process():
    # The production path pickles work into a spawned worker; make sure the
    # HMM (the heaviest part of the core) survives that and gives the same fit.
    returns = np.random.default_rng(3).normal(0, 0.01, 200)
    local = StudentTHMM(n_states=4, max_iter=5)
    local.fit(returns)

    with ProcessPoolExecutor(1, mp_context=multiprocessing.get_context("spawn")) as pool:
        remote_mu = await asyncio.get_running_loop().run_in_executor(pool, _fit_mu, returns)

    np.testing.assert_allclose(remote_mu, local.mu_, rtol=1e-12)


def _fit_mu(returns: np.ndarray) -> np.ndarray:
    model = StudentTHMM(n_states=4, max_iter=5)
    model.fit(returns)
    return model.mu_


@pytest.mark.asyncio
async def test_forecast_fit_does_not_block_event_loop():
    # Production 2026-12-07: the SARIMAX fit ran on the event loop and stalled
    # every concurrent request (/market/zones aborted at the 15 s client limit).
    import time
    from unittest.mock import AsyncMock, patch

    bars = [{"close": 100.0 + i * 0.1} for i in range(120)]

    def slow_fit(closes, steps):
        time.sleep(0.6)  # stands in for a multi-second SARIMAX fit
        return np.full(steps, closes[-1]), np.tile([closes[-1] * 0.99, closes[-1] * 1.01], (steps, 1))

    worst_lag = 0.0

    async def ticker(stop: asyncio.Event) -> None:
        nonlocal worst_lag
        while not stop.is_set():
            t0 = time.perf_counter()
            await asyncio.sleep(0.02)
            worst_lag = max(worst_lag, time.perf_counter() - t0 - 0.02)

    stop = asyncio.Event()
    with (
        patch.object(prediction_engine, "_fit_and_forecast", slow_fit),
        patch(
            "app.services.market_data_service.MarketDataService.get_history",
            new_callable=AsyncMock,
            return_value=bars,
        ),
    ):
        tick = asyncio.create_task(ticker(stop))
        result = await prediction_engine.forecast_multi_horizon("TESTSYM", ["1d"])
        stop.set()
        await tick

    assert result["horizons"]["1d"]["status"] == "ok"
    assert worst_lag < 0.3
