"""4D Joseph-Form Variational Student-t Robust Kalman Filter.

Tracks per-asset kinematics in state space:
    x_t = [level l_t, drift nu_t, accel a_t, beta beta_t]^T

relative to benchmark return ``q_ret[t]``, using:
  1. Numerically stabilized Joseph-form covariance updates with symmetrization
     and strict SPD eigenvalue flooring;
  2. 2-step Variational Student-t (df = 4) scale weighting
     ``R_eff = R_t * (nu + NIS_t) / (nu + 1)`` to down-weight >3-sigma
     flash-wick outliers without corrupting drift velocity or beta.
"""

from __future__ import annotations

import math

import numpy as np


_I4 = np.eye(4, dtype=np.float64)
_H = np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float64)


def _enforce_spd(P: np.ndarray, floor: float = 1e-10) -> np.ndarray:
    """Symmetrize covariance matrix and enforce strict positive-definiteness."""
    P_sym = 0.5 * (P + P.T)
    if not np.all(np.isfinite(P_sym)):
        return np.eye(P.shape[0], dtype=np.float64) * max(floor, 1e-6)
    evals, evecs = np.linalg.eigh(P_sym)
    if float(evals[0]) < floor:
        evals_clipped = np.maximum(evals, floor)
        P_sym = (evecs * evals_clipped[None, :]) @ evecs.T
        P_sym = 0.5 * (P_sym + P_sym.T)
    return P_sym


class RobustStudentTKalman4D:
    """4D kinematic state-space tracker with Joseph-form covariance & Student-t noise.

    State vector: ``x_t = [level, drift, accel, dynamic_beta]^T``.
    Observation: cumulative log-price ``y_t = sum_{s<=t} log1p(r_s)`` (or
    cumulative return when ``use_log_return=False``), with time-varying
    benchmark coupling in the state transition:
        l_t    = l_{t-1} + nu_{t-1} + 0.5 * a_{t-1} + beta_{t-1} * q_t + w_l
        nu_t   = phi_v * nu_{t-1} + a_{t-1} + w_nu
        a_t    = phi_a * a_{t-1} + w_a
        beta_t = phi_b * beta_{t-1} + (1 - phi_b) * beta_prior + w_beta
    """

    def __init__(
        self,
        *,
        df: float = 4.0,
        phi_v: float = 0.92,
        phi_a: float = 0.72,
        phi_b: float = 0.996,
        beta_prior: float = 1.0,
        base_r_std: float = 0.022,
        spd_floor: float = 1e-10,
        use_log_return: bool = True,
    ) -> None:
        self.df = max(2.1, float(df))
        self.phi_v = float(phi_v)
        self.phi_a = float(phi_a)
        self.phi_b = float(phi_b)
        self.beta_prior = float(beta_prior)
        self.spd_floor = float(spd_floor)
        self.use_log_return = bool(use_log_return)

        self.x = np.array([0.0, 0.0, 0.0, self.beta_prior], dtype=np.float64)
        self.P = np.diag([
            base_r_std ** 2,
            (0.008) ** 2,
            (0.004) ** 2,
            0.35 ** 2,
        ]).astype(np.float64)
        self.Q = np.diag([
            (0.004) ** 2,
            (0.0022) ** 2,
            (0.0012) ** 2,
            (0.025) ** 2,
        ]).astype(np.float64)

        self.r_var = float(base_r_std ** 2)
        self.cum_y = 0.0
        self.n_steps = 0
        self.last_nis = 0.0
        self.last_r_eff = self.r_var
        self.last_scale_weight = 1.0

    def reset(self) -> None:
        """Reset filter to initial prior state."""
        base_r_std = math.sqrt(max(self.r_var, 1e-6))
        self.x = np.array([0.0, 0.0, 0.0, self.beta_prior], dtype=np.float64)
        self.P = np.diag([
            base_r_std ** 2,
            (0.008) ** 2,
            (0.004) ** 2,
            0.35 ** 2,
        ]).astype(np.float64)
        self.cum_y = 0.0
        self.n_steps = 0
        self.last_nis = 0.0
        self.last_r_eff = self.r_var
        self.last_scale_weight = 1.0

    def step(self, ret_t: float, q_ret_t: float) -> dict[str, float]:
        """Advance filter strictly causally by one observation ``(ret_t, q_ret_t)``."""
        r_val = float(ret_t) if math.isfinite(float(ret_t)) else 0.0
        q_val = float(q_ret_t) if math.isfinite(float(q_ret_t)) else 0.0
        if self.use_log_return:
            dy = math.log1p(max(-0.95, r_val))
            dq = math.log1p(max(-0.95, q_val))
        else:
            dy = r_val
            dq = q_val

        self.cum_y += dy
        y_t = self.cum_y

        # 1. State & covariance prediction
        F = np.array(
            [
                [1.0, 1.0, 0.5, dq],
                [0.0, self.phi_v, 1.0, 0.0],
                [0.0, 0.0, self.phi_a, 0.0],
                [0.0, 0.0, 0.0, self.phi_b],
            ],
            dtype=np.float64,
        )
        u_vec = np.array([0.0, 0.0, 0.0, (1.0 - self.phi_b) * self.beta_prior], dtype=np.float64)
        x_pred = F @ self.x + u_vec
        P_pred = _enforce_spd(F @ self.P @ F.T + self.Q, floor=self.spd_floor)

        # Prior innovation
        innov = y_t - float(x_pred[0])
        R_t = float(np.clip(self.r_var, 0.005 ** 2, 0.15 ** 2))
        nu = self.df

        # 2. 2-step Variational Student-t (df=4) scale weight & Joseph-form update
        P_h = P_pred[:, 0]  # P_pred @ H^T since H = [1, 0, 0, 0]
        h_P_h = max(float(P_pred[0, 0]), self.spd_floor)

        # Step 1: initial NIS against prior predictive variance
        S_0 = h_P_h + R_t
        nis = (innov * innov) / max(S_0, 1e-12)
        scale_w = max(1.0, (nu + nis) / (nu + 1.0))
        R_eff = R_t * scale_w

        K = P_h / max(h_P_h + R_eff, 1e-12)
        x_post = x_pred + K * innov
        I_KH = _I4 - np.outer(K, _H)
        P_post = _enforce_spd(
            I_KH @ P_pred @ I_KH.T + R_eff * np.outer(K, K),
            floor=self.spd_floor,
        )

        # Step 2: variational refinement using posterior expected squared residual vs R_t
        res_post = y_t - float(x_post[0])
        nis_post = (res_post * res_post + float(P_post[0, 0])) / max(R_t, 1e-12)
        scale_w = max(1.0, (nu + nis_post) / (nu + 1.0))
        R_eff = R_t * scale_w

        K = P_h / max(h_P_h + R_eff, 1e-12)
        x_upd = x_pred + K * innov
        I_KH = _I4 - np.outer(K, _H)
        P_upd = _enforce_spd(
            I_KH @ P_pred @ I_KH.T + R_eff * np.outer(K, K),
            floor=self.spd_floor,
        )

        # Softly bound dynamic beta state while keeping filter stable
        x_upd[3] = float(np.clip(x_upd[3], -1.5, 4.5))

        self.x = x_upd
        self.P = P_upd
        self.last_nis = float(nis_post)
        self.last_r_eff = float(R_eff)
        self.last_scale_weight = float(scale_w)
        self.n_steps += 1

        # Robust causal update of baseline observation variance R_t (winsorized residual)
        r_std = math.sqrt(R_t)
        clipped_innov = float(np.clip(innov, -2.5 * r_std, 2.5 * r_std))
        self.r_var = float(
            np.clip(0.94 * R_t + 0.06 * (clipped_innov * clipped_innov), 0.006 ** 2, 0.12 ** 2)
        )

        vel_std = math.sqrt(max(float(self.P[1, 1]), 1e-12))
        snr_velocity = float(np.clip(float(self.x[1]) / max(vel_std, 1e-4), -5.0, 5.0))
        return {
            "level": float(self.x[0]),
            "drift": float(self.x[1]),
            "snr_velocity": snr_velocity,
            "uncertainty": float(vel_std),
            "accel": float(self.x[2]),
            "dynamic_beta": float(np.clip(self.x[3], -1.0, 4.0)),
            "nis": self.last_nis,
            "r_eff": self.last_r_eff,
        }


def compute_rolling_kalman_kinematics(
    ret_mat: np.ndarray,
    q_ret: np.ndarray,
    active_mat: np.ndarray,
    *,
    df: float = 4.0,
) -> dict[str, np.ndarray]:
    """Run strictly causal 4D Robust Student-t Kalman filter per asset.

    Parameters
    ----------
    ret_mat:
        Daily return matrix ``(T, M)``.
    q_ret:
        Benchmark daily return series ``(T,)``.
    active_mat:
        Boolean activity mask ``(T, M)``.
    df:
        Student-t degrees of freedom (default ``4.0``).

    Returns
    -------
    dict[str, np.ndarray]
        ``{"snr_velocity": (T, M), "uncertainty": (T, M), "accel": (T, M),
        "dynamic_beta": (T, M)}``
    """
    rets = np.asarray(ret_mat, dtype=np.float64)
    q = np.asarray(q_ret, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)
    if rets.ndim != 2 or active.shape != rets.shape:
        raise ValueError(f"Shape mismatch: ret_mat={rets.shape}, active_mat={active.shape}")
    T, M = rets.shape
    if q.ndim != 1 or len(q) != T:
        raise ValueError(f"q_ret length {len(q)} does not match T={T}")

    snr_velocity = np.zeros((T, M), dtype=np.float64)
    uncertainty = np.full((T, M), 0.008, dtype=np.float64)
    accel = np.zeros((T, M), dtype=np.float64)
    dynamic_beta = np.ones((T, M), dtype=np.float64)

    if T == 0 or M == 0:
        return {
            "snr_velocity": snr_velocity,
            "uncertainty": uncertainty,
            "accel": accel,
            "dynamic_beta": dynamic_beta,
        }

    # Vectorized across M assets in lockstep for fast multi-decade precomputation
    # while remaining mathematically identical to running M independent
    # RobustStudentTKalman4D instances.
    nu = max(2.1, float(df))
    phi_v = 0.92
    phi_a = 0.72
    phi_b = 0.996
    beta_prior = 1.0
    spd_floor = 1e-10
    base_r_std = 0.022

    x = np.zeros((M, 4), dtype=np.float64)
    x[:, 3] = beta_prior
    P = np.zeros((M, 4, 4), dtype=np.float64)
    P[:, 0, 0] = base_r_std ** 2
    P[:, 1, 1] = 0.008 ** 2
    P[:, 2, 2] = 0.004 ** 2
    P[:, 3, 3] = 0.35 ** 2
    Q_diag = np.array([0.004 ** 2, 0.0022 ** 2, 0.0012 ** 2, 0.025 ** 2], dtype=np.float64)
    r_var = np.full(M, base_r_std ** 2, dtype=np.float64)
    cum_y = np.zeros(M, dtype=np.float64)

    for t in range(T):
        act_t = active[t]
        if not np.any(act_t):
            continue
        idx = np.where(act_t)[0]
        q_raw = float(q[t]) if math.isfinite(float(q[t])) else 0.0
        dq = math.log1p(max(-0.95, q_raw))

        r_raw = rets[t, idx]
        r_clean = np.where(np.isfinite(r_raw), r_raw, 0.0)
        dy = np.log1p(np.maximum(-0.95, r_clean))
        cum_y[idx] += dy
        y_t = cum_y[idx]

        F = np.array(
            [
                [1.0, 1.0, 0.5, dq],
                [0.0, phi_v, 1.0, 0.0],
                [0.0, 0.0, phi_a, 0.0],
                [0.0, 0.0, 0.0, phi_b],
            ],
            dtype=np.float64,
        )
        x_sub = x[idx]
        P_sub = P[idx]
        x_pred = x_sub @ F.T
        x_pred[:, 3] += (1.0 - phi_b) * beta_prior

        # Batched F @ P @ F^T + Q
        P_pred = np.einsum("ij,mjk,lk->mil", F, P_sub, F)
        P_pred[:, 0, 0] += Q_diag[0]
        P_pred[:, 1, 1] += Q_diag[1]
        P_pred[:, 2, 2] += Q_diag[2]
        P_pred[:, 3, 3] += Q_diag[3]
        P_pred = 0.5 * (P_pred + np.swapaxes(P_pred, 1, 2))

        innov = y_t - x_pred[:, 0]
        R_t = np.clip(r_var[idx], 0.005 ** 2, 0.15 ** 2)
        P_h = P_pred[:, :, 0]  # (k, 4)
        h_P_h = np.maximum(P_pred[:, 0, 0], spd_floor)

        # Step 1 variational Student-t weight
        nis_0 = (innov * innov) / np.maximum(h_P_h + R_t, 1e-12)
        R_eff_0 = R_t * np.maximum(1.0, (nu + nis_0) / (nu + 1.0))
        K_0 = P_h / np.maximum(h_P_h + R_eff_0, 1e-12)[:, None]
        x_post = x_pred + K_0 * innov[:, None]

        # Joseph form step 1 (only P_post[:, 0, 0] needed for step 2 NIS,
        # computed exactly via Joseph formula for full fidelity)
        I_KH_0 = _I4[None, :, :] - K_0[:, :, None] * _H[None, None, :]
        P_post_0 = (
            np.einsum("mij,mjk,mlk->mil", I_KH_0, P_pred, I_KH_0)
            + R_eff_0[:, None, None] * (K_0[:, :, None] * K_0[:, None, :])
        )
        P_post_0 = 0.5 * (P_post_0 + np.swapaxes(P_post_0, 1, 2))

        # Step 2 variational Student-t refinement
        res_post = y_t - x_post[:, 0]
        nis_post = (res_post * res_post + np.maximum(P_post_0[:, 0, 0], spd_floor)) / np.maximum(R_t, 1e-12)
        R_eff = R_t * np.maximum(1.0, (nu + nis_post) / (nu + 1.0))
        K = P_h / np.maximum(h_P_h + R_eff, 1e-12)[:, None]
        x_upd = x_pred + K * innov[:, None]
        I_KH = _I4[None, :, :] - K[:, :, None] * _H[None, None, :]
        P_upd = (
            np.einsum("mij,mjk,mlk->mil", I_KH, P_pred, I_KH)
            + R_eff[:, None, None] * (K[:, :, None] * K[:, None, :])
        )
        P_upd = 0.5 * (P_upd + np.swapaxes(P_upd, 1, 2))

        # SPD floor check (only eigendecompose if any matrix has tiny/negative eigenvalue)
        min_diag = np.min(np.diagonal(P_upd, axis1=1, axis2=2), axis=1)
        if np.any(min_diag < spd_floor * 10.0):
            for j in range(len(idx)):
                P_upd[j] = _enforce_spd(P_upd[j], floor=spd_floor)
        else:
            evals_all = np.linalg.eigvalsh(P_upd)
            bad = np.where(evals_all[:, 0] < spd_floor)[0]
            for j in bad:
                P_upd[j] = _enforce_spd(P_upd[j], floor=spd_floor)

        x_upd[:, 3] = np.clip(x_upd[:, 3], -1.5, 4.5)
        x[idx] = x_upd
        P[idx] = P_upd

        r_std = np.sqrt(R_t)
        clipped_innov = np.clip(innov, -2.5 * r_std, 2.5 * r_std)
        r_var[idx] = np.clip(0.94 * R_t + 0.06 * (clipped_innov * clipped_innov), 0.006 ** 2, 0.12 ** 2)

        vel_std = np.sqrt(np.maximum(P_upd[:, 1, 1], 1e-12))
        snr_velocity[t, idx] = np.clip(x_upd[:, 1] / np.maximum(vel_std, 1e-4), -5.0, 5.0)
        uncertainty[t, idx] = vel_std
        accel[t, idx] = x_upd[:, 2]
        dynamic_beta[t, idx] = np.clip(x_upd[:, 3], -1.0, 4.0)

    return {
        "snr_velocity": snr_velocity,
        "uncertainty": uncertainty,
        "accel": accel,
        "dynamic_beta": dynamic_beta,
    }
