"""Rough Path Signatures, Hermitian Lévy-Area Spectral Lead-Lag, and Rough Hurst Estimation.

Implements Group A.1 of the AI Quant V4.5 Experimental Mathematical Finance Suite:
  1. Depth-3 truncated path signatures in T^{(3)}(R^d) composed via exact Chen's Identity;
  2. Time-augmented lead-lag path lift (Hoff / Flint-Hambly-Lyons) encoding quadratic variation
     and directional lead-lag into second-level iterated integrals;
  3. Skew-symmetric Lévy area matrix A = 1/2 (S^(2) - (S^(2))^T) and Hermitian spectral
     decomposition H = i A (Cucuringu / Cartea-Casgrain directed graph clustering);
  4. Multi-scale log-realized-volatility structure function estimator for the rough Hurst
     exponent H and multifractal intermittency curvature (Gatheral-Jaisson-Rosenbaum 2018).

All rolling estimators are strictly causal (time index t depends exclusively on <= t) and
bit-exact prefix invariant.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

Signature3 = tuple[np.ndarray, np.ndarray, np.ndarray]

_LOG2 = math.log(2.0)


def chen_combine_sig3(sig_a: Signature3, sig_b: Signature3) -> Signature3:
    """Combine two depth-3 truncated path signatures via exact Chen's Identity.

    Given S(X) = (A^(1), A^(2), A^(3)) and S(Y) = (B^(1), B^(2), B^(3)) in the
    truncated tensor algebra T^{(3)}(R^d), returns S(X * Y) = (C^(1), C^(2), C^(3)):
        C^(1) = A^(1) + B^(1)
        C^(2) = A^(2) + B^(2) + A^(1) (x) B^(1)
        C^(3) = A^(3) + B^(3) + A^(2) (x) B^(1) + A^(1) (x) B^(2)
    """
    a1 = np.asarray(sig_a[0], dtype=np.float64)
    a2 = np.asarray(sig_a[1], dtype=np.float64)
    a3 = np.asarray(sig_a[2], dtype=np.float64)
    b1 = np.asarray(sig_b[0], dtype=np.float64)
    b2 = np.asarray(sig_b[1], dtype=np.float64)
    b3 = np.asarray(sig_b[2], dtype=np.float64)

    if a1.ndim != 1 or b1.ndim != 1 or a1.shape != b1.shape:
        raise ValueError(f"Level-1 signatures must be 1D with matching dim, got {a1.shape} and {b1.shape}")
    d = a1.shape[0]
    if a2.shape != (d, d) or b2.shape != (d, d):
        raise ValueError(f"Level-2 signatures must have shape ({d}, {d}), got {a2.shape} and {b2.shape}")
    if a3.shape != (d, d, d) or b3.shape != (d, d, d):
        raise ValueError(f"Level-3 signatures must have shape ({d}, {d}, {d}), got {a3.shape} and {b3.shape}")

    c1 = a1 + b1
    c2 = a2 + b2 + a1[:, None] * b1[None, :]
    c3 = (
        a3
        + b3
        + a2[:, :, None] * b1[None, None, :]
        + a1[:, None, None] * b2[None, :, :]
    )
    return (c1, c2, c3)


def compute_truncated_signature_3(path: np.ndarray) -> Signature3:
    """Compute the exact depth-3 truncated signature of a piecewise-linear path.

    Args:
        path: Array of shape (N, d) with N >= 2 (1D arrays are promoted to (N, 1)).

    Returns:
        Tuple (S1, S2, S3) with shapes (d,), (d, d), (d, d, d).
    """
    arr = np.asarray(path, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2:
        raise ValueError(f"path must be 2D (N, d), got shape {arr.shape}")
    n_pts, d = arr.shape
    if n_pts < 2 or d < 1:
        raise ValueError(f"path must have shape (N, d) with N >= 2 and d >= 1, got {arr.shape}")

    increments = np.diff(arr, axis=0)
    dx0 = increments[0]
    dx0_outer = dx0[:, None] * dx0[None, :]
    sig: Signature3 = (
        dx0.copy(),
        0.5 * dx0_outer,
        (1.0 / 6.0) * (dx0_outer[:, :, None] * dx0[None, None, :]),
    )

    for u in range(1, increments.shape[0]):
        dx = increments[u]
        dx_outer = dx[:, None] * dx[None, :]
        seg_sig: Signature3 = (
            dx,
            0.5 * dx_outer,
            (1.0 / 6.0) * (dx_outer[:, :, None] * dx[None, None, :]),
        )
        sig = chen_combine_sig3(sig, seg_sig)

    return sig


def time_lead_lag_lift(series_2d: np.ndarray) -> np.ndarray:
    """Lift a (N, d) series into its time-augmented lead-lag path of shape (2N - 1, 2d + 1).

    Even indices 2k hold (t_{2k}, X_k, X_k); odd indices 2k + 1 advance the lead channel
    before the lag channel: (t_{2k+1}, X_{k+1}, X_k), where t_j = j / max(1, 2N - 2) in [0, 1].
    """
    arr = np.asarray(series_2d, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2:
        raise ValueError(f"series_2d must be 2D (N, d), got shape {arr.shape}")
    n_pts, d = arr.shape
    if n_pts < 1 or d < 1:
        raise ValueError(f"series_2d must have N >= 1 and d >= 1, got shape {arr.shape}")

    out_len = 2 * n_pts - 1
    out = np.empty((out_len, 2 * d + 1), dtype=np.float64)

    if out_len == 1:
        out[0, 0] = 0.0
    else:
        out[:, 0] = np.linspace(0.0, 1.0, out_len, dtype=np.float64)

    # Even rows: (X_k, X_k)
    out[0::2, 1 : d + 1] = arr
    out[0::2, d + 1 :] = arr
    # Odd rows: (X_{k+1}, X_k)
    if n_pts > 1:
        out[1::2, 1 : d + 1] = arr[1:]
        out[1::2, d + 1 :] = arr[:-1]

    return out


def compute_levy_area_matrix(path: np.ndarray) -> np.ndarray:
    """Compute the exact skew-symmetric Lévy area matrix A = 1/2 (S^(2) - (S^(2))^T).

    Using translation-invariant increments dX_u = X_{u+1} - X_u and relative prefix
    positions Y_u = X_u - X_0, the symmetric diagonal/quadratic terms 1/2 dX (x) dX cancel
    identically, yielding A = 1/2 (Y_prev^T dX - dX^T Y_prev) in O(N d^2) time.
    """
    arr = np.asarray(path, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    if arr.ndim != 2:
        raise ValueError(f"path must be 2D (N, d), got shape {arr.shape}")
    n_pts, d = arr.shape
    if n_pts < 2 or d < 1:
        return np.zeros((max(d, 0), max(d, 0)), dtype=np.float64)

    y_prev = arr[:-1] - arr[0:1]
    dx = np.diff(arr, axis=0)
    a_mat = 0.5 * (y_prev.T @ dx - dx.T @ y_prev)
    # Enforce exact skew-symmetry to machine precision
    a_mat = 0.5 * (a_mat - a_mat.T)
    np.fill_diagonal(a_mat, 0.0)
    return a_mat


def hermitian_lead_lag_step(window_returns: np.ndarray) -> dict[str, Any]:
    """Compute Hermitian Lévy-area spectral lead-lag decomposition on a return window.

    Args:
        window_returns: Array of shape (W, k) with W >= 6, k >= 2.

    Returns:
        Dictionary containing:
            - "impulse": (k,) catch-up impulse clipped to [-3.0, 3.0]
            - "levy_area": (k, k) normalized skew-symmetric Lévy area matrix A
            - "phases": (k,) complex argument (radians) of top Hermitian eigenvector
            - "amplitudes": (k,) modulus |psi| of top Hermitian eigenvector
            - "top_eigenvalue": float largest real eigenvalue of H = i A
            - "top_leader_idx": int index with highest outgoing positive Lévy area
            - "top_follower_idx": int index with highest catch-up impulse
    """
    raw = np.asarray(window_returns, dtype=np.float64)
    if raw.ndim != 2:
        raise ValueError(f"window_returns must be 2D (W, k), got shape {raw.shape}")
    w_len, k = raw.shape
    if w_len < 6 or k < 2:
        return {
            "impulse": np.zeros(k, dtype=np.float64),
            "levy_area": np.zeros((k, k), dtype=np.float64),
            "phases": np.zeros(k, dtype=np.float64),
            "amplitudes": np.zeros(k, dtype=np.float64),
            "top_eigenvalue": 0.0,
            "top_leader_idx": 0,
            "top_follower_idx": 0,
        }

    clean = np.where(np.isfinite(raw), raw, 0.0)
    mean = np.mean(clean, axis=0, keepdims=True)
    std = np.std(clean, axis=0, keepdims=True)
    valid_std = std > 1e-12
    z_ret = np.where(valid_std, (clean - mean) / np.where(valid_std, std, 1.0), 0.0)

    # Cumulative standardized path X starting from origin 0: shape (W + 1, k)
    x_path = np.empty((w_len + 1, k), dtype=np.float64)
    x_path[0] = 0.0
    np.cumsum(z_ret, axis=0, out=x_path[1:])

    x_prev = x_path[:-1]
    dx = z_ret  # exact np.diff(x_path, axis=0)
    a_mat = (0.5 / float(w_len)) * (x_prev.T @ dx - dx.T @ x_prev)
    a_mat = 0.5 * (a_mat - a_mat.T)
    np.fill_diagonal(a_mat, 0.0)

    # Hermitian operator H = i * A has real eigenvalues symmetric about 0
    h_mat = 1j * a_mat
    evals, evecs = np.linalg.eigh(h_mat)

    top_eval = float(evals[-1])
    psi = evecs[:, -1]
    amp = np.abs(psi).astype(np.float64)
    phase = np.angle(psi).astype(np.float64)

    pos_a = np.maximum(0.0, a_mat)
    spec_edge = pos_a * np.outer(amp, amp)

    # Recent 3-bar standardized cumulative move (unit-variance scaled)
    rec_move = np.sum(z_ret[-3:], axis=0) / math.sqrt(3.0)
    in_strength = np.sum(spec_edge, axis=0) + 1e-4
    impulse = np.clip((spec_edge.T @ rec_move) / in_strength - 0.25 * rec_move, -3.0, 3.0)

    top_leader_idx = int(np.argmax(np.sum(pos_a, axis=1)))
    top_follower_idx = int(np.argmax(impulse))

    return {
        "impulse": impulse.astype(np.float64),
        "levy_area": a_mat.astype(np.float64),
        "phases": phase,
        "amplitudes": amp,
        "top_eigenvalue": top_eval,
        "top_leader_idx": top_leader_idx,
        "top_follower_idx": top_follower_idx,
    }


def compute_rolling_hermitian_impulse(
    ret_mat: np.ndarray,
    active_mat: np.ndarray,
    window: int = 20,
) -> dict[str, Any]:
    """Strictly causal day-by-day Hermitian Lévy-area lead-lag impulse across assets.

    Args:
        ret_mat: (T, M) return matrix.
        active_mat: (T, M) boolean/numeric tradability mask.
        window: Trailing lookback window length (minimum 6).

    Returns:
        Dictionary with:
            - "impulse": (T, M) float64 array
            - "spectral_coherence": (T,) float64 array in [0.0, 1.0]
            - "top_pairs": list of length T containing None or (leader_idx, follower_idx, strength)
    """
    rets = np.asarray(ret_mat, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)
    if rets.ndim != 2 or active.shape != rets.shape:
        raise ValueError(f"ret_mat and active_mat must be 2D with identical shapes, got {rets.shape} vs {active.shape}")

    t_len, m_assets = rets.shape
    win = max(6, int(window))

    impulse_out = np.zeros((t_len, m_assets), dtype=np.float64)
    coherence_out = np.zeros(t_len, dtype=np.float64)
    top_pairs: list[tuple[int, int, float] | None] = [None] * t_len

    min_active_bars = max(6, win // 2)

    for t in range(win - 1, t_len):
        start = t - win + 1
        win_act = active[start : t + 1]
        # Only assets active today and with sufficient active history in [start..t]
        eligible = active[t] & (np.sum(win_act, axis=0) >= min_active_bars)
        cols = np.flatnonzero(eligible)
        if cols.size < 2:
            continue

        win_r = rets[start : t + 1, cols]
        win_mask = win_act[:, cols] & np.isfinite(win_r)
        win_clean = np.where(win_mask, win_r, 0.0)

        step = hermitian_lead_lag_step(win_clean)
        impulse_out[t, cols] = step["impulse"]

        a_mat = step["levy_area"]
        amp = step["amplitudes"]
        top_eval = step["top_eigenvalue"]
        frob_sq = float(np.sum(a_mat * a_mat))
        if frob_sq > 1e-12:
            coherence_out[t] = float(np.clip((2.0 * top_eval * top_eval) / frob_sq, 0.0, 1.0))

        spec_edge = np.maximum(0.0, a_mat) * np.outer(amp, amp)
        flat_idx = int(np.argmax(spec_edge))
        li, fj = divmod(flat_idx, cols.size)
        best_strength = float(spec_edge[li, fj])
        if best_strength > 0.0 and li != fj:
            top_pairs[t] = (int(cols[li]), int(cols[fj]), best_strength)

    return {
        "impulse": impulse_out,
        "spectral_coherence": coherence_out,
        "top_pairs": top_pairs,
    }


def estimate_rough_hurst(log_returns: np.ndarray) -> tuple[float, float]:
    """Estimate rough volatility Hurst exponent H and intermittency from log returns.

    Uses the Gatheral-Jaisson-Rosenbaum (2018) multi-scale log-realized-volatility
    structure function E[|ln sigma_{t+tau} - ln sigma_t|^q] across lags tau in {1, 2, 4}
    and moments q in {1, 2}.

    Returns:
        Tuple (hurst, intermittency) where hurst is clipped to [0.05, 0.95] and
        intermittency = max(0.0, 2 * zeta(1) - zeta(2)) measures multifractal concavity.
    """
    r = np.asarray(log_returns, dtype=np.float64).ravel()
    r = r[np.isfinite(r)]
    if r.size < 10:
        return (0.5, 0.0)

    sq = r * r
    # Causal 3-bar local realized variance proxy (minimal overlap so tau=4 is disjoint)
    rv_sq = (sq[2:] + sq[1:-1] + sq[:-2]) / 3.0
    if rv_sq.size < 6:
        return (0.5, 0.0)

    # Check degenerate constant-zero returns
    if float(np.max(rv_sq)) <= 1e-14:
        return (0.5, 0.0)

    log_sig = 0.5 * np.log(rv_sq + 1e-10)
    taus = (1, 2, 4)
    log_m1 = np.empty(3, dtype=np.float64)
    log_m2 = np.empty(3, dtype=np.float64)

    for idx, tau in enumerate(taus):
        diffs = np.abs(log_sig[tau:] - log_sig[:-tau])
        m1 = float(np.mean(diffs))
        m2 = float(np.mean(diffs * diffs))
        log_m1[idx] = math.log(m1 + 1e-12)
        log_m2[idx] = math.log(m2 + 1e-12)

    # Exact OLS slope of log(m_q(tau)) on log(tau) for tau in {1, 2, 4}
    x = np.array([0.0, _LOG2, 2.0 * _LOG2], dtype=np.float64)
    x_c = x - float(np.mean(x))
    denom = float(np.dot(x_c, x_c))
    zeta_1 = float(np.dot(x_c, log_m1) / denom)
    zeta_2 = float(np.dot(x_c, log_m2) / denom)

    hurst = float(np.clip(0.5 * (zeta_1 + 0.5 * zeta_2), 0.05, 0.95))
    intermittency = float(np.clip(2.0 * zeta_1 - zeta_2, 0.0, 2.0))
    return (hurst, intermittency)


def compute_rolling_rough_hurst(
    ret_mat: np.ndarray,
    active_mat: np.ndarray,
    window: int = 60,
) -> dict[str, np.ndarray]:
    """Strictly causal rolling rough-volatility Hurst exponent and intermittency.

    Uses zero-copy sliding windows over causal local log-realized-volatility increments
    so every entry (t, m) depends bit-for-bit exclusively on indices <= t.

    Args:
        ret_mat: (T, M) return matrix.
        active_mat: (T, M) boolean/numeric tradability mask.
        window: Trailing lookback window length (default 60, minimum 12).

    Returns:
        Dictionary {"hurst": (T, M) float64 in [0.05, 0.95], "intermittency": (T, M) float64}.
    """
    rets = np.asarray(ret_mat, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)
    if rets.ndim != 2 or active.shape != rets.shape:
        raise ValueError(f"ret_mat and active_mat must be 2D with identical shapes, got {rets.shape} vs {active.shape}")

    t_len, m_assets = rets.shape
    win = max(12, int(window))

    hurst_out = np.full((t_len, m_assets), 0.5, dtype=np.float64)
    interm_out = np.zeros((t_len, m_assets), dtype=np.float64)

    if t_len < 10 or m_assets == 0:
        return {"hurst": hurst_out, "intermittency": interm_out}

    valid = active & np.isfinite(rets)
    clean_r = np.where(valid, rets, 0.0)
    sq = clean_r * clean_r

    # Causal 3-bar local realized variance at each t >= 2 (depends only on t-2, t-1, t)
    rv_sq = np.zeros((t_len, m_assets), dtype=np.float64)
    rv_sq[2:] = (sq[2:] + sq[1:-1] + sq[:-2]) / 3.0
    log_sig = 0.5 * np.log(rv_sq + 1e-10)

    # Precompute causal differences for lags tau in {1, 2, 4}
    # diff_tau[t] = |log_sig[t] - log_sig[t - tau]| (valid for t >= 2 + tau)
    d1 = np.zeros((t_len, m_assets), dtype=np.float64)
    d4 = np.zeros((t_len, m_assets), dtype=np.float64)
    d1[3:] = np.abs(log_sig[3:] - log_sig[2:-1])
    if t_len > 6:
        d4[6:] = np.abs(log_sig[6:] - log_sig[2:-4])

    d1_sq = d1 * d1
    d4_sq = d4 * d4

    # Exact sliding windows match estimate_rough_hurst on every full window [t - win + 1 .. t]:
    # In a window of length W, log_sig has W - 2 entries -> lag-1 has W - 3 diffs, lag-4 has W - 6 diffs.
    # For warmup steps 9 <= t < win - 1, use exact available causal slice [0 .. t].
    min_t = 9
    for t in range(min_t, min(win - 1, t_len)):
        w_eff = t + 1
        n1 = w_eff - 3
        n4 = w_eff - 6
        if n4 < 1:
            continue
        act_cnt = np.sum(valid[: t + 1], axis=0)
        max_rv = np.max(rv_sq[2 : t + 1], axis=0)
        full_mask = valid[t] & (act_cnt == w_eff) & (max_rv > 1e-14)
        if np.any(full_mask):
            m1_1 = np.mean(d1[3 : t + 1, full_mask], axis=0)
            m2_1 = np.mean(d1_sq[3 : t + 1, full_mask], axis=0)
            m1_4 = np.mean(d4[6 : t + 1, full_mask], axis=0)
            m2_4 = np.mean(d4_sq[6 : t + 1, full_mask], axis=0)
            zeta_1 = (np.log(m1_4 + 1e-12) - np.log(m1_1 + 1e-12)) / (2.0 * _LOG2)
            zeta_2 = (np.log(m2_4 + 1e-12) - np.log(m2_1 + 1e-12)) / (2.0 * _LOG2)
            hurst_out[t, full_mask] = np.clip(0.5 * (zeta_1 + 0.5 * zeta_2), 0.05, 0.95)
            interm_out[t, full_mask] = np.clip(2.0 * zeta_1 - zeta_2, 0.0, 2.0)

        part_cols = np.where(valid[t] & (act_cnt >= 12) & (act_cnt < w_eff))[0]
        for m in part_cols:
            h_val, i_val = estimate_rough_hurst(rets[: t + 1, m][valid[: t + 1, m]])
            hurst_out[t, m] = h_val
            interm_out[t, m] = i_val

    if t_len >= win:
        # Vectorized zero-copy sliding window view on full active windows (act_cnt == win)
        n1 = win - 3
        n4 = win - 6
        w_d1 = np.lib.stride_tricks.sliding_window_view(d1[3:], n1, axis=0)
        w_d1_sq = np.lib.stride_tricks.sliding_window_view(d1_sq[3:], n1, axis=0)
        w_d4 = np.lib.stride_tricks.sliding_window_view(d4[6:], n4, axis=0)
        w_d4_sq = np.lib.stride_tricks.sliding_window_view(d4_sq[6:], n4, axis=0)
        w_act = np.lib.stride_tricks.sliding_window_view(valid, win, axis=0)
        w_rv = np.lib.stride_tricks.sliding_window_view(rv_sq[2:], win - 2, axis=0)

        m1_1 = np.mean(w_d1, axis=-1)
        m2_1 = np.mean(w_d1_sq, axis=-1)
        m1_4 = np.mean(w_d4, axis=-1)
        m2_4 = np.mean(w_d4_sq, axis=-1)

        zeta_1 = (np.log(m1_4 + 1e-12) - np.log(m1_1 + 1e-12)) / (2.0 * _LOG2)
        zeta_2 = (np.log(m2_4 + 1e-12) - np.log(m2_1 + 1e-12)) / (2.0 * _LOG2)

        h_blk = np.clip(0.5 * (zeta_1 + 0.5 * zeta_2), 0.05, 0.95)
        i_blk = np.clip(2.0 * zeta_1 - zeta_2, 0.0, 2.0)

        act_cnt = np.sum(w_act, axis=-1)
        max_rv = np.max(w_rv, axis=-1)
        full_mask = valid[win - 1 :] & (act_cnt == win) & (max_rv > 1e-14)

        hurst_out[win - 1 :] = np.where(full_mask, h_blk, 0.5)
        interm_out[win - 1 :] = np.where(full_mask, i_blk, 0.0)

        # Partial active windows (12 <= act_cnt < win): evaluate strictly on valid active slice
        # to eliminate pre-IPO / missing-bar zero-padding cliff jumps.
        rel_ts, part_ms = np.where(valid[win - 1 :] & (act_cnt >= 12) & (act_cnt < win))
        for rt, m in zip(rel_ts, part_ms):
            t = (win - 1) + int(rt)
            m_idx = int(m)
            sub_valid = valid[t - win + 1 : t + 1, m_idx]
            h_val, i_val = estimate_rough_hurst(rets[t - win + 1 : t + 1, m_idx][sub_valid])
            hurst_out[t, m_idx] = h_val
            interm_out[t, m_idx] = i_val

    return {"hurst": hurst_out, "intermittency": interm_out}
