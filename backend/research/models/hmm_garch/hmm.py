"""Hidden Markov Model with Student-t emissions and EM fitting."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.special import gammaln, polygamma, psi

_EPS = 1e-12


def _student_t_logpdf(x: np.ndarray, mu: float, sigma2: float, nu: float) -> np.ndarray:
    """Compute Student-t log density for one state.

    Args:
        x: Return series.
        mu: State mean.
        sigma2: State variance.
        nu: Degrees of freedom.

    Returns:
        Log-probability for each observation.
    """
    sigma2 = max(float(sigma2), _EPS)
    nu = max(float(nu), 2.1)
    z2 = ((x - mu) ** 2) / sigma2
    c0 = gammaln((nu + 1.0) / 2.0) - gammaln(nu / 2.0)
    c1 = -0.5 * np.log(nu * np.pi * sigma2)
    c2 = -((nu + 1.0) / 2.0) * np.log1p(z2 / nu)
    return c0 + c1 + c2


@dataclass
class StudentTHMM:
    """HMM with Student-t emissions, Baum-Welch EM and Viterbi decoding."""

    n_states: int = 4
    max_iter: int = 500
    tol: float = 1e-6

    def __post_init__(self) -> None:
        self.pi_ = np.full(self.n_states, 1.0 / self.n_states)
        self.A_ = np.full((self.n_states, self.n_states), 1.0 / self.n_states)
        self.mu_ = np.zeros(self.n_states)
        self.sigma2_ = np.ones(self.n_states)
        self.nu_ = np.full(self.n_states, 8.0)

    def init_params(self, seed: int | None = None) -> None:
        """Initialize parameters randomly for reproducible experimentation.

        Args:
            seed: Random seed for reproducibility. If None, uses unseeded random state.

        **Initialization:**
            - π: Uniform (K=4 states equally probable)
            - A: Uniform transition matrix (persistent but not deterministic)
            - μ: Random quantiles of standard normal
            - σ²: Random in [0.25, 1.0]²
            - ν: Random degrees of freedom in [4, 15]
        """
        if seed is not None:
            np.random.seed(seed)

        # Initialize transition probabilities: slightly biased toward diagonal (persistence)
        self.A_ = np.random.dirichlet([1.0] * self.n_states, size=self.n_states)

        # Initialize state probabilities uniformly
        self.pi_ = np.ones(self.n_states) / self.n_states

        # Initialize means: random quantiles
        self.mu_ = np.random.randn(self.n_states) * 0.02

        # Initialize variances: random in [0.25, 1.0]
        self.sigma2_ = 0.25 + 0.75 * np.random.rand(self.n_states)

        # Initialize degrees of freedom: in [4, 15] (heavier tails than Gaussian)
        self.nu_ = 4.0 + 11.0 * np.random.rand(self.n_states)

    def _emission_logprob(self, returns: np.ndarray) -> np.ndarray:
        return np.column_stack(
            [
                _student_t_logpdf(returns, self.mu_[k], self.sigma2_[k], self.nu_[k])
                for k in range(self.n_states)
            ]
        )

    @staticmethod
    def _scaled_emissions(log_b: np.ndarray) -> np.ndarray:
        """exp(log_b) rescaled per time step (row max = 1) - computed once per
        EM iteration and shared by forward, backward and xi."""
        return np.exp(log_b - np.max(log_b, axis=1, keepdims=True))

    def _forward(
        self, log_b: np.ndarray, b: np.ndarray | None = None
    ) -> tuple[np.ndarray, np.ndarray, float]:
        row_max = np.max(log_b, axis=1)
        if b is None:
            b = np.exp(log_b - row_max[:, None])
        t_steps, k_states = b.shape
        alpha_hat = np.zeros((t_steps, k_states))
        c = np.zeros(t_steps)
        a_mat = self.A_

        alpha = self.pi_ * b[0]
        c[0] = alpha.sum() + _EPS
        alpha_hat[0] = alpha / c[0]

        for t in range(1, t_steps):
            alpha = b[t] * (alpha_hat[t - 1] @ a_mat)
            ct = alpha.sum() + _EPS
            c[t] = ct
            alpha_hat[t] = alpha / ct

        # Add back the per-step row_max removed during scaling so EM log-likelihood is exact
        log_likelihood = float(np.sum(np.log(c + _EPS) + row_max))
        return alpha_hat, c, log_likelihood

    def _backward(
        self, log_b: np.ndarray, c: np.ndarray, b: np.ndarray | None = None
    ) -> np.ndarray:
        if b is None:
            b = self._scaled_emissions(log_b)
        t_steps, k_states = b.shape
        beta = np.zeros((t_steps, k_states))
        beta[-1] = 1.0
        a_mat = self.A_

        for t in range(t_steps - 2, -1, -1):
            beta[t] = (a_mat @ (b[t + 1] * beta[t + 1])) / (c[t + 1] + _EPS)

        return beta

    def _gamma_xi(
        self,
        alpha_hat: np.ndarray,
        beta: np.ndarray,
        log_b: np.ndarray,
        b: np.ndarray | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        if b is None:
            b = self._scaled_emissions(log_b)
        gamma = alpha_hat * beta
        gamma /= np.sum(gamma, axis=1, keepdims=True) + _EPS

        # Vectorised over t (was a per-step Python loop):
        # xi[t] = alpha_hat[t][:, None] * A * b[t+1][None, :] * beta[t+1][None, :], normalised
        numer = (
            alpha_hat[:-1, :, None]
            * self.A_[None, :, :]
            * (b[1:] * beta[1:])[:, None, :]
        )
        xi = numer / (np.sum(numer, axis=(1, 2), keepdims=True) + _EPS)

        return gamma, xi

    def _update_nu_newton(
        self, returns: np.ndarray, gamma_k: np.ndarray, mu: float, sigma2: float, nu0: float
    ) -> float:
        """Update Student-t degrees of freedom via Newton-Raphson with exact trigamma Hessian."""
        nu = max(float(nu0), 2.1)
        z2 = ((returns - mu) ** 2) / max(float(sigma2), _EPS)
        w_sum = float(np.sum(gamma_k)) + _EPS

        for _ in range(10):
            term = np.log1p(z2 / nu) - (z2 / (nu + z2))
            # First derivative of Q(nu)
            g = (
                0.5 * (np.log(nu / 2.0) + 1.0 - float(psi(nu / 2.0)))
                - 0.5 * float(np.sum(gamma_k * term)) / w_sum
            )
            # Second derivative using exact trigamma polygamma(1, nu/2)
            # d/dnu [log(nu/2) - psi(nu/2)] = 1/nu - 0.5 * psi_1(nu/2)
            h = 0.5 / nu - 0.25 * float(polygamma(1, nu / 2.0))
            if abs(h) < 1e-8:
                break
            step = float(np.clip(g / h, -10.0, 10.0))
            nu = float(np.clip(nu - step, 2.1, 200.0))
            if abs(step) < 1e-4:
                break

        return nu

    def fit(self, returns: np.ndarray) -> list[float]:
        """Fit HMM parameters with Baum-Welch EM.

        Args:
            returns: 1D log-return array.

        Returns:
            Log-likelihood trace over EM iterations.
        """
        r = np.asarray(returns, dtype=float).reshape(-1)
        q = np.quantile(r, np.linspace(0, 1, self.n_states + 2)[1:-1])
        self.mu_ = q
        self.sigma2_[:] = np.var(r) + _EPS

        ll_trace: list[float] = []
        prev_ll = -np.inf

        for _ in range(self.max_iter):
            log_b = self._emission_logprob(r)
            b = self._scaled_emissions(log_b)
            alpha_hat, c, ll = self._forward(log_b, b)
            beta = self._backward(log_b, c, b)
            gamma, xi = self._gamma_xi(alpha_hat, beta, log_b, b)

            self.pi_ = gamma[0]
            self.A_ = np.sum(xi, axis=0) / (np.sum(gamma[:-1], axis=0)[:, None] + _EPS)
            self.A_ /= np.sum(self.A_, axis=1, keepdims=True) + _EPS

            for k in range(self.n_states):
                w = gamma[:, k]
                w_sum = np.sum(w) + _EPS
                mu = float(np.sum(w * r) / w_sum)
                sigma2 = float(np.sum(w * (r - mu) ** 2) / w_sum)

                self.mu_[k] = mu
                self.sigma2_[k] = max(sigma2, _EPS)
                self.nu_[k] = self._update_nu_newton(r, w, mu, sigma2, self.nu_[k])

            ll_trace.append(ll)
            if abs(ll - prev_ll) < self.tol:
                break
            prev_ll = ll

        return ll_trace

    def posterior(self, returns: np.ndarray) -> np.ndarray:
        """Return smoothed posterior probabilities gamma_t(k) (LEAKS FUTURE)."""
        r = np.asarray(returns, dtype=float).reshape(-1)
        log_b = self._emission_logprob(r)
        alpha_hat, c, _ = self._forward(log_b)
        beta = self._backward(log_b, c)
        gamma = alpha_hat * beta
        gamma /= np.sum(gamma, axis=1, keepdims=True) + _EPS
        return gamma

    def predict_live_filter(self, returns: np.ndarray) -> np.ndarray:
        """Return live filtered probabilities alpha_t(k) (NO FUTURE LEAKAGE)."""
        r = np.asarray(returns, dtype=float).reshape(-1)
        log_b = self._emission_logprob(r)
        alpha_hat, _, _ = self._forward(log_b)
        return alpha_hat

    def viterbi(self, returns: np.ndarray) -> np.ndarray:
        """Decode optimal hidden-state sequence using Viterbi algorithm."""
        r = np.asarray(returns, dtype=float).reshape(-1)
        log_b = self._emission_logprob(r)

        t_steps, k_states = log_b.shape
        log_pi = np.log(self.pi_ + _EPS)
        log_a = np.log(self.A_ + _EPS)

        delta = np.zeros((t_steps, k_states))
        psi_idx = np.zeros((t_steps, k_states), dtype=int)

        delta[0] = log_pi + log_b[0]
        for t in range(1, t_steps):
            score = delta[t - 1][:, None] + log_a
            psi_idx[t] = np.argmax(score, axis=0)
            delta[t] = np.max(score, axis=0) + log_b[t]

        states = np.zeros(t_steps, dtype=int)
        states[-1] = int(np.argmax(delta[-1]))
        for t in range(t_steps - 2, -1, -1):
            states[t] = psi_idx[t + 1, states[t + 1]]

        return states
