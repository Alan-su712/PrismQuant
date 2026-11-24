"""Multi-Kernel Self-Exciting Hawkes Contagion & Criticality Filter.

Implements Group A.3 of the AI Quant V4.5 Experimental Mathematical Finance Suite:
  - Stateful 3-kernel exponential Hawkes process:
        lambda(t) = mu_0 + sum_{k=1}^3 alpha_k R_k(t),   betas = (0.40, 0.12, 0.04)
    where each kernel state R_k(t) = exp(-beta_k) R_k(t-1) + (1 - exp(-beta_k)) N(t-1)
    is unit-mass normalized so that the endogenous branching ratio is strictly
    eta(t) = sum_k alpha_k in [0.0, 0.96] and thermodynamic cluster susceptibility is
    chi(t) = 1.0 / (1.0 - eta(t)).
  - Online causal Majorization-Minimization / EM quasi-likelihood estimation on trailing
    shock histories guaranteeing mu_0 > 0, alpha_k >= 0, and strict subcriticality.
  - Strictly causal rolling cross-sectional market shock contagion monitor.
"""

from __future__ import annotations

import math
from collections import deque

import numpy as np


class HawkesContagionFilter:
    """Stateful multi-kernel exponential Hawkes contagion estimator with causal MM/EM.

    Parameters:
        betas: Exponential decay rates (fast, medium, slow). Default (0.40, 0.12, 0.04).
        window: Trailing causal history length used for online EM quasi-likelihood fitting.
        em_iters: Number of Majorization-Minimization / EM iterations per step.
        max_eta: Upper subcritical bound on the branching ratio sum_k alpha_k (default 0.96).
        mu_floor: Strict positivity floor for baseline intensity mu_0.
        alpha_prior_reg: Gamma shrinkage denominator on alpha_k to prevent spurious
            branching attribution in quiet / low-event regimes.
    """

    def __init__(
        self,
        betas: tuple[float, ...] = (0.40, 0.12, 0.04),
        *,
        window: int = 90,
        em_iters: int = 15,
        max_eta: float = 0.96,
        mu_floor: float = 1e-4,
        alpha_prior_reg: float = 1.5,
        mu_prior_a: float = 0.04,
        mu_prior_b: float = 1.0,
    ) -> None:
        if len(betas) == 0 or any(float(b) <= 0.0 for b in betas):
            raise ValueError(f"betas must be non-empty positive floats, got {betas}")
        if not (0.0 < float(max_eta) < 1.0):
            raise ValueError(f"max_eta must lie in (0, 1), got {max_eta}")

        self.betas: tuple[float, ...] = tuple(float(b) for b in betas)
        self.n_kernels: int = len(self.betas)
        self.window: int = max(8, int(window))
        self.em_iters: int = max(1, int(em_iters))
        self.max_eta: float = float(max_eta)
        self.mu_floor: float = max(1e-8, float(mu_floor))
        self.alpha_prior_reg: float = max(0.0, float(alpha_prior_reg))
        self.mu_prior_a: float = max(0.0, float(mu_prior_a))
        self.mu_prior_b: float = max(0.0, float(mu_prior_b))

        self._decays: np.ndarray = np.exp(-np.asarray(self.betas, dtype=np.float64))
        self._one_minus_decays: np.ndarray = 1.0 - self._decays

        self.mu0: float = 0.10
        self.alphas: np.ndarray = np.zeros(self.n_kernels, dtype=np.float64)
        self.kernel_states: np.ndarray = np.zeros(self.n_kernels, dtype=np.float64)
        self._intensity: float = self.mu0
        self._y_hist: deque[float] = deque(maxlen=self.window)
        self._r_hist: deque[np.ndarray] = deque(maxlen=self.window)
        self._n_obs: int = 0

    def reset(self) -> None:
        """Reset all stateful kernel recursions and trailing history."""
        self.mu0 = 0.10
        self.alphas = np.zeros(self.n_kernels, dtype=np.float64)
        self.kernel_states = np.zeros(self.n_kernels, dtype=np.float64)
        self._intensity = self.mu0
        self._y_hist.clear()
        self._r_hist.clear()
        self._n_obs = 0

    @property
    def branching_eta(self) -> float:
        """Current subcritical branching ratio eta = sum_k alpha_k in [0.0, max_eta]."""
        return float(np.clip(float(np.sum(self.alphas)), 0.0, self.max_eta))

    @property
    def susceptibility(self) -> float:
        """Current thermodynamic susceptibility chi = 1 / (1 - eta)."""
        return float(1.0 / (1.0 - self.branching_eta))

    @property
    def intensity(self) -> float:
        """Current Hawkes conditional intensity lambda(t)."""
        return float(self._intensity)

    def _fit_em_causal(self) -> None:
        """Fit (mu_0, alpha_1..K) by concave Poisson-Hawkes MM/EM on trailing window."""
        n_obs = len(self._y_hist)
        if n_obs < 4:
            self.mu0 = max(self.mu_floor, float(np.mean(self._y_hist)) if n_obs > 0 else 0.10)
            self.alphas[:] = 0.0
            return

        y = np.asarray(self._y_hist, dtype=np.float64)
        r_mat = np.asarray(self._r_hist, dtype=np.float64)  # shape (L, K)
        total_y = float(np.sum(y))
        if total_y <= 1e-12:
            self.mu0 = max(self.mu_floor, self.mu_prior_a / (float(n_obs) + self.mu_prior_b))
            self.alphas[:] = 0.0
            return

        # Fixed strictly positive interior initialization avoids multiplicative EM trap at 0
        # while converging monotonically to the unique concave MLE optimum.
        mu = max(self.mu_floor, 0.25 * (total_y / float(n_obs)) + 0.02)
        alpha = np.full(self.n_kernels, 0.24 / float(self.n_kernels), dtype=np.float64)
        r_col_sum = np.sum(r_mat, axis=0)
        denom_mu = float(n_obs) + self.mu_prior_b
        denom_alpha = r_col_sum + self.alpha_prior_reg

        for _ in range(self.em_iters):
            lam = np.maximum(mu + r_mat @ alpha, 1e-12)
            y_over_lam = y / lam

            mu_new = (mu * float(np.sum(y_over_lam)) + self.mu_prior_a) / denom_mu
            alpha_new = (alpha * (y_over_lam @ r_mat)) / np.maximum(denom_alpha, 1e-12)

            mu_new = max(self.mu_floor, float(mu_new))
            alpha_new = np.maximum(0.0, alpha_new)

            eta_sum = float(np.sum(alpha_new))
            if eta_sum > self.max_eta:
                alpha_new *= self.max_eta / eta_sum

            delta = abs(mu_new - mu) + float(np.sum(np.abs(alpha_new - alpha)))
            mu = mu_new
            alpha = alpha_new
            if delta < 1e-9:
                break

        self.mu0 = max(self.mu_floor, float(mu))
        self.alphas = np.maximum(0.0, alpha)
        eta_final = float(np.sum(self.alphas))
        if eta_final > self.max_eta:
            self.alphas *= self.max_eta / eta_final

    def update(self, shock: float) -> dict[str, float]:
        """Ingest one causal shock observation N(t) >= 0 and update Hawkes criticality.

        Returns:
            Dictionary with keys "branching_eta", "intensity", "susceptibility", "mu0".
        """
        y_t = float(shock) if math.isfinite(float(shock)) else 0.0
        y_t = max(0.0, y_t)

        # Record predictable kernel state R(t | F_{t-1}) paired with observed shock N(t)
        r_pred = self.kernel_states.copy()
        self._y_hist.append(y_t)
        self._r_hist.append(r_pred)
        self._n_obs += 1

        # Advance unit-mass exponential kernel states to incorporate N(t)
        self.kernel_states = self._decays * self.kernel_states + self._one_minus_decays * y_t

        # Causal MM/EM update using only observations up to and including t
        self._fit_em_causal()

        eta = self.branching_eta
        chi = 1.0 / (1.0 - eta)
        self._intensity = float(self.mu0 + float(np.dot(self.alphas, self.kernel_states)))

        return {
            "branching_eta": eta,
            "intensity": self._intensity,
            "susceptibility": float(chi),
            "mu0": float(self.mu0),
        }


def compute_rolling_hawkes_criticality(
    ret_mat: np.ndarray,
    vol_shock_mat: np.ndarray,
    active_mat: np.ndarray,
) -> dict[str, np.ndarray]:
    """Strictly causal day-by-day multi-kernel Hawkes contagion criticality series.

    Extracts cross-sectional downside return & volatility-shock exceedances on each
    day t using only trailing <= t scale estimates, then filters the resulting market
    contagion shock sequence through `HawkesContagionFilter`.

    Args:
        ret_mat: (T, M) asset return matrix.
        vol_shock_mat: (T, M) volatility/volume shock indicator matrix.
        active_mat: (T, M) boolean/numeric tradability mask.

    Returns:
        Dictionary with (T,) float64 arrays:
            - "branching_eta": subcritical branching ratio in [0.0, 0.96]
            - "intensity": Hawkes conditional shock intensity lambda(t) > 0
            - "susceptibility": thermodynamic amplification 1 / (1 - eta(t)) >= 1.0
    """
    rets = np.asarray(ret_mat, dtype=np.float64)
    vshk = np.asarray(vol_shock_mat, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)

    if rets.ndim != 2 or vshk.shape != rets.shape or active.shape != rets.shape:
        raise ValueError(
            f"ret_mat, vol_shock_mat, and active_mat must be 2D with identical shapes, "
            f"got {rets.shape}, {vshk.shape}, {active.shape}"
        )

    t_len, m_assets = rets.shape
    eta_out = np.zeros(t_len, dtype=np.float64)
    int_out = np.zeros(t_len, dtype=np.float64)
    sus_out = np.ones(t_len, dtype=np.float64)

    if t_len == 0 or m_assets == 0:
        return {
            "branching_eta": eta_out,
            "intensity": int_out,
            "susceptibility": sus_out,
        }

    hawkes = HawkesContagionFilter(betas=(0.40, 0.12, 0.04))

    # Strictly causal per-asset EWMA baselines (updated AFTER scoring day t!)
    ewma_var = np.full(m_assets, 0.015 * 0.015, dtype=np.float64)
    ewma_v_mean = np.zeros(m_assets, dtype=np.float64)
    ewma_v_var = np.full(m_assets, 0.25, dtype=np.float64)
    seen_counts = np.zeros(m_assets, dtype=np.int64)

    decay_ret = 0.94
    decay_vol = 0.94

    for t in range(t_len):
        act_t = active[t]
        r_row = rets[t]
        v_row = vshk[t]
        valid_r = act_t & np.isfinite(r_row)
        valid_v = act_t & np.isfinite(v_row)
        valid = valid_r | valid_v

        cols = np.flatnonzero(valid)
        if cols.size == 0:
            step = hawkes.update(0.0)
            eta_out[t] = step["branching_eta"]
            int_out[t] = step["intensity"]
            sus_out[t] = step["susceptibility"]
            continue

        r_c = np.where(valid_r[cols], r_row[cols], 0.0)
        v_c = np.where(valid_v[cols], v_row[cols], 0.0)

        # Score exceedances strictly against pre-day-t baselines (F_{t-1})
        sig_prev = np.maximum(np.sqrt(ewma_var[cols]), 0.006)
        neg_z = (-r_c) / sig_prev
        ret_exc = np.maximum(0.0, neg_z - 1.5)

        v_mu_prev = np.where(seen_counts[cols] > 0, ewma_v_mean[cols], v_c)
        v_sd_prev = np.maximum(np.sqrt(ewma_v_var[cols]), 0.5)
        vol_z = (v_c - v_mu_prev) / v_sd_prev
        vol_exc = np.maximum(0.0, vol_z - 1.5)

        marks = np.minimum(6.0, 0.65 * ret_exc + 0.35 * vol_exc)
        frac_shocked = float(np.mean(marks > 0.0))
        shock_t = float(np.mean(marks) * (1.0 + 2.5 * frac_shocked))

        step = hawkes.update(shock_t)
        eta_out[t] = step["branching_eta"]
        int_out[t] = step["intensity"]
        sus_out[t] = step["susceptibility"]

        # Update causal EWMA baselines with clipped shocks so a single crash does not blind next day
        r_upd_cols = np.flatnonzero(valid_r)
        if r_upd_cols.size > 0:
            r_u = r_row[r_upd_cols]
            # Clip squared return contribution at 4-sigma for robust baseline tracking
            r_cap = np.clip(r_u, -4.0 * np.sqrt(ewma_var[r_upd_cols]), 4.0 * np.sqrt(ewma_var[r_upd_cols]))
            first_r = seen_counts[r_upd_cols] == 0
            ewma_var[r_upd_cols] = np.where(
                first_r,
                np.maximum(r_u * r_u, 0.01 * 0.01),
                decay_ret * ewma_var[r_upd_cols] + (1.0 - decay_ret) * (r_cap * r_cap),
            )

        v_upd_cols = np.flatnonzero(valid_v)
        if v_upd_cols.size > 0:
            v_u = v_row[v_upd_cols]
            first_v = seen_counts[v_upd_cols] == 0
            prev_m = ewma_v_mean[v_upd_cols]
            new_m = np.where(first_v, v_u, decay_vol * prev_m + (1.0 - decay_vol) * v_u)
            diff_v = np.clip(v_u - prev_m, -4.0 * np.sqrt(ewma_v_var[v_upd_cols]), 4.0 * np.sqrt(ewma_v_var[v_upd_cols]))
            new_var = np.where(
                first_v,
                0.25,
                decay_vol * ewma_v_var[v_upd_cols] + (1.0 - decay_vol) * (diff_v * diff_v),
            )
            ewma_v_mean[v_upd_cols] = new_m
            ewma_v_var[v_upd_cols] = np.maximum(new_var, 0.04)

        seen_counts[cols] += 1

    return {
        "branching_eta": eta_out,
        "intensity": int_out,
        "susceptibility": sus_out,
    }
