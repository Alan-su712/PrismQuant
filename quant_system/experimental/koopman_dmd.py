"""Koopman Operator SVD Spectral Mode Decomposition (Exact DMD).

Extracts persistent/growing dynamical modes of standardized cross-sectional
return states via truncated SVD Dynamic Mode Decomposition while filtering out
transient mean-reverting modes (|mu_j| < 0.88) so breakout trends are never
inverted. Strictly causal across rolling windows.
"""

from __future__ import annotations

import math

import numpy as np


def svd_koopman_step(
    Z_window: np.ndarray,
    rank_r: int = 3,
    max_spectral_radius: float = 1.04,
    min_persistent_modulus: float = 0.88,
) -> dict:
    """Perform single-step truncated-SVD Koopman DMD on state window ``Z_window``.

    Parameters
    ----------
    Z_window:
        Array of shape ``(k, W + 1)`` containing EMA-smoothed standardized
        return states for ``k`` active assets across ``W + 1`` consecutive bars.
    rank_r:
        Target truncation rank for SVD.
    max_spectral_radius:
        Upper bound applied to the spectral radius of the reduced Koopman
        operator ``K_tilde`` to avoid explosive extrapolation.
    min_persistent_modulus:
        Eigenvalue modulus threshold below which transient/mean-reverting modes
        are excluded from the forward mode projection (default ``0.88``).

    Returns
    -------
    dict
        ``{"mode_signal": np.ndarray (k,), "spectral_radius": float,
        "dominant_period": float}``
    """
    Z = np.asarray(Z_window, dtype=np.float64)
    if Z.ndim != 2:
        raise ValueError(f"Z_window must be 2D (k, W+1), got shape {Z.shape}")
    k, n_cols = Z.shape
    if k == 0:
        return {
            "mode_signal": np.zeros(0, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }
    if n_cols < 4:
        return {
            "mode_signal": np.zeros(k, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }

    Z_clean = np.where(np.isfinite(Z), Z, 0.0)
    X = Z_clean[:, :-1]  # (k, W)
    Y = Z_clean[:, 1:]   # (k, W)

    try:
        U, s, Vt = np.linalg.svd(X, full_matrices=False)
    except np.linalg.LinAlgError:
        return {
            "mode_signal": np.zeros(k, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }

    if len(s) == 0 or not math.isfinite(float(s[0])) or float(s[0]) <= 1e-10:
        return {
            "mode_signal": np.zeros(k, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }

    s_tol = max(1e-8, 1e-6 * float(s[0]))
    valid_rank = int(np.sum(s > s_tol))
    r = min(max(1, int(rank_r)), valid_rank, k, X.shape[1])
    if r <= 0:
        return {
            "mode_signal": np.zeros(k, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }

    U_r = U[:, :r]          # (k, r)
    s_r = s[:r]             # (r,)
    V_r = Vt[:r, :].T       # (W, r)

    # Reduced Koopman operator: K_tilde = U_r^T Y V_r Sigma_r^{-1}
    Y_V_invS = (Y @ V_r) / s_r[None, :]  # (k, r)
    K_tilde = U_r.T @ Y_V_invS           # (r, r)

    try:
        eigvals, W_eig = np.linalg.eig(K_tilde)
    except np.linalg.LinAlgError:
        return {
            "mode_signal": np.zeros(k, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }

    moduli = np.abs(eigvals)
    raw_radius = float(np.max(moduli)) if len(moduli) else 0.0
    if not math.isfinite(raw_radius) or raw_radius <= 1e-12:
        return {
            "mode_signal": np.zeros(k, dtype=np.float64),
            "spectral_radius": 0.0,
            "dominant_period": 0.0,
        }

    max_rad = float(max_spectral_radius)
    if raw_radius > max_rad:
        scale = max_rad / raw_radius
        eigvals_clipped = eigvals * scale
        spectral_radius = max_rad
    else:
        eigvals_clipped = eigvals
        spectral_radius = raw_radius

    clipped_moduli = np.abs(eigvals_clipped)

    # Project current state Z[:, -1] onto the eigenbasis of K_tilde
    z_last = Z_clean[:, -1]
    z_tilde = U_r.T @ z_last
    coeffs, _, _, _ = np.linalg.lstsq(W_eig, z_tilde.astype(np.complex128), rcond=None)

    # Keep ONLY persistent/growing eigenmodes (|mu_j| >= min_persistent_modulus)
    # so transient mean-reverting modes never invert strong trend breakouts.
    persistent_mask = clipped_moduli >= float(min_persistent_modulus)
    if np.any(persistent_mask):
        filtered_advance = eigvals_clipped * coeffs * persistent_mask.astype(np.float64)
        z_next_tilde = W_eig @ filtered_advance
        mode_pred = np.real(U_r @ z_next_tilde)
        mode_signal = np.clip(np.where(np.isfinite(mode_pred), mode_pred, 0.0), -3.0, 3.0)
    else:
        mode_signal = np.zeros(k, dtype=np.float64)

    # Dominant oscillation period among persistent (or all) modes with non-zero phase
    angles = np.abs(np.angle(eigvals_clipped))
    mode_power = np.abs(coeffs) * clipped_moduli
    osc_candidates = np.where((angles > 1e-3) & persistent_mask)[0]
    if len(osc_candidates) == 0:
        osc_candidates = np.where(angles > 1e-3)[0]
    if len(osc_candidates) > 0:
        best_j = int(osc_candidates[int(np.argmax(mode_power[osc_candidates]))])
        dominant_period = float(min(252.0, (2.0 * math.pi) / float(angles[best_j])))
    else:
        dominant_period = 0.0

    return {
        "mode_signal": mode_signal.astype(np.float64),
        "spectral_radius": float(spectral_radius),
        "dominant_period": float(dominant_period),
    }


def compute_rolling_koopman_modes(
    ret_mat: np.ndarray,
    active_mat: np.ndarray,
    window: int = 28,
    rank_r: int = 3,
    max_spectral_radius: float = 1.04,
) -> dict[str, np.ndarray]:
    """Compute strictly causal rolling Koopman spectral mode signals.

    Parameters
    ----------
    ret_mat:
        Daily return matrix of shape ``(T, M)``.
    active_mat:
        Boolean/binary activity mask of shape ``(T, M)``.
    window:
        Rolling transition window length ``W`` (uses ``W + 1`` bars ``[t-W .. t]``).
    rank_r:
        SVD truncation rank.
    max_spectral_radius:
        Maximum allowed spectral radius.

    Returns
    -------
    dict[str, np.ndarray]
        ``{"mode_signal": (T, M), "spectral_radius": (T,)}``
    """
    rets = np.asarray(ret_mat, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)
    if rets.ndim != 2 or active.shape != rets.shape:
        raise ValueError(f"Shape mismatch: ret_mat={rets.shape}, active_mat={active.shape}")

    T, M = rets.shape
    mode_signal = np.zeros((T, M), dtype=np.float64)
    spectral_radius = np.zeros(T, dtype=np.float64)
    if T == 0 or M == 0:
        return {"mode_signal": mode_signal, "spectral_radius": spectral_radius}

    win = max(4, int(window))
    alpha_ret = 2.0 / 6.0   # 5-bar causal EMA smoothing of returns
    alpha_var = 2.0 / 21.0  # 20-bar causal EWMA variance for stationarity

    # Strictly causal standardized EMA state matrix Z_all (T, M)
    Z_all = np.zeros((T, M), dtype=np.float64)
    ema_ret = np.zeros(M, dtype=np.float64)
    ema_var = np.full(M, 0.02 * 0.02, dtype=np.float64)
    inactive_streak = np.zeros(M, dtype=np.int32)
    active_cumsum = np.zeros((T + 1, M), dtype=np.int32)

    for t in range(T):
        act_t = active[t]
        r_raw = rets[t]
        valid_t = act_t & np.isfinite(r_raw)
        r_clean = np.where(valid_t, np.clip(r_raw, -0.35, 0.35), 0.0)
        inactive_streak = np.where(valid_t, 0, inactive_streak + 1)

        # Hold ema_ret across a single inactive bar instead of abruptly resetting to 0.0
        ema_ret = np.where(
            valid_t,
            alpha_ret * r_clean + (1.0 - alpha_ret) * ema_ret,
            np.where(inactive_streak <= 1, ema_ret, 0.0),
        )
        dev_sq = (r_clean - ema_ret) ** 2
        ema_var = np.where(
            valid_t,
            alpha_var * dev_sq + (1.0 - alpha_var) * ema_var,
            ema_var,
        )
        scale = np.sqrt(np.maximum(ema_var, 1e-6))
        Z_all[t] = np.where(act_t, np.clip(ema_ret / scale, -4.0, 4.0), 0.0)
        active_cumsum[t + 1] = active_cumsum[t] + act_t.astype(np.int32)

        if t < win:
            continue

        # Select assets active at bar t with sufficient presence across [t - win .. t]
        win_counts = active_cumsum[t + 1] - active_cumsum[t - win]
        min_obs = max(6, win // 2)
        idx = np.where(act_t & (win_counts >= min_obs))[0]
        if len(idx) < 2:
            continue

        Z_win = Z_all[t - win : t + 1, idx].T  # (k, win + 1)
        res = svd_koopman_step(
            Z_win,
            rank_r=rank_r,
            max_spectral_radius=max_spectral_radius,
        )
        mode_signal[t, idx] = res["mode_signal"]
        spectral_radius[t] = res["spectral_radius"]

    return {
        "mode_signal": mode_signal,
        "spectral_radius": spectral_radius,
    }
