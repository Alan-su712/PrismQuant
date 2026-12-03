"""Sliced-Wasserstein Optimal Transport Manifold & Log-Stabilized Sinkhorn Divergence.

Implements Group A.2 of the PrismQuant Experimental Mathematical Finance Suite:
  1. Deterministic golden-ratio / Roberts R_d quasi-random unit sphere directions on S^{d-1}
     (zero RNG seed dependence, exact unit norm);
  2. Exact 1D 2-Wasserstein quantile distance and multi-dimensional Sliced-Wasserstein-2
     metric SW_2 satisfying all metric axioms (identity, symmetry, non-negativity,
     triangle inequality);
  3. Debiased log-domain Sinkhorn divergence S_eps(X, Y) = OT_eps(X, Y) - 0.5 OT_eps(X, X)
     - 0.5 OT_eps(Y, Y) >= 0 via log-sum-exp stabilized dual potentials (Feydy et al. 2019);
  4. Strictly causal 4D empirical regime-shift manifold monitor comparing a 15-day current
     measure against a 45-day prior reference measure over (q_ret, rolling_vol,
     cross_sec_disp, vix_slope), producing sw2_distance, asymmetric fragility, and
     Wasserstein geodesic velocity.
"""

from __future__ import annotations

import math
from functools import lru_cache

import numpy as np

try:
    from scipy.special import ndtri as _scipy_ndtri
except ImportError:  # pragma: no cover - optional pure-NumPy fallback
    _scipy_ndtri = None


def _ndtri_numpy(p: np.ndarray) -> np.ndarray:
    """Pure-NumPy inverse standard normal CDF (Acklam rational approximation, |err| < 1.15e-9)."""
    arr = np.clip(np.asarray(p, dtype=np.float64), 1e-12, 1.0 - 1e-12)
    a = (
        -3.969683028665376e01,
        2.209460984245205e02,
        -2.759285104469687e02,
        1.383577518672690e02,
        -3.066479806614716e01,
        2.506628277459239e00,
    )
    b = (
        -5.447609879822406e01,
        1.615858368580409e02,
        -1.556989798598866e02,
        6.680131188771972e01,
        -1.328068155288572e01,
    )
    c = (
        -7.784894002430293e-03,
        -3.223964580411365e-01,
        -2.400758277161838e00,
        -2.549732539343734e00,
        4.374664141464968e00,
        2.938163982698783e00,
    )
    d = (
        7.784695709041462e-03,
        3.224671290700398e-01,
        2.445134137142996e00,
        3.754408661907416e00,
    )
    p_low = 0.02425
    p_high = 1.0 - p_low
    out = np.empty_like(arr, dtype=np.float64)

    m_low = arr < p_low
    if np.any(m_low):
        q = np.sqrt(-2.0 * np.log(arr[m_low]))
        out[m_low] = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )

    m_high = arr > p_high
    if np.any(m_high):
        q = np.sqrt(-2.0 * np.log(1.0 - arr[m_high]))
        out[m_high] = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / (
            (((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0
        )

    m_mid = ~(m_low | m_high)
    if np.any(m_mid):
        q = arr[m_mid] - 0.5
        r = q * q
        out[m_mid] = (
            (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q
            / (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
        )
    return out


def ndtri(p: np.ndarray) -> np.ndarray:
    """Inverse standard normal CDF (uses scipy.special.ndtri when installed, else pure NumPy)."""
    if _scipy_ndtri is not None:
        return np.asarray(_scipy_ndtri(p), dtype=np.float64)
    return _ndtri_numpy(p)

_PHI = 0.5 * (1.0 + math.sqrt(5.0))


def _generalized_golden_ratio(dim: int) -> float:
    """Solve x^(dim + 1) = x + 1 for its unique positive root phi_d > 1."""
    g = 1.5
    exp = 1.0 / float(dim + 1)
    for _ in range(48):
        g = (1.0 + g) ** exp
    return g


@lru_cache(maxsize=64)
def _cached_sphere_directions(dim: int, n_proj: int) -> np.ndarray:
    if dim < 1 or n_proj < 1:
        raise ValueError(f"dim and n_proj must be >= 1, got dim={dim}, n_proj={n_proj}")

    if dim == 1:
        dirs = np.ones((n_proj, 1), dtype=np.float64)
        dirs[1::2, 0] = -1.0
        dirs.setflags(write=False)
        return dirs

    if dim == 2:
        # Uniform half-circle directions (antipodal directions give identical 1D W_2)
        k = np.arange(n_proj, dtype=np.float64)
        angles = math.pi * ((k + 0.5) / float(n_proj))
        dirs = np.column_stack([np.cos(angles), np.sin(angles)]).astype(np.float64)
        dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
        dirs.setflags(write=False)
        return dirs

    if dim == 3:
        # Exact Fibonacci golden-spiral lattice on S^2
        k = np.arange(n_proj, dtype=np.float64)
        z = 1.0 - 2.0 * (k + 0.5) / float(n_proj)
        r = np.sqrt(np.maximum(0.0, 1.0 - z * z))
        theta = (2.0 * math.pi / _PHI) * k
        dirs = np.column_stack([r * np.cos(theta), r * np.sin(theta), z]).astype(np.float64)
        dirs /= np.linalg.norm(dirs, axis=1, keepdims=True)
        dirs.setflags(write=False)
        return dirs

    # General dim >= 4: Roberts R_d generalized golden-ratio Kronecker low-discrepancy
    # sequence mapped through inverse standard normal CDF -> isotropic unit hypersphere S^{d-1}.
    phi_d = _generalized_golden_ratio(dim)
    alpha = np.array([phi_d ** (-(j + 1)) for j in range(dim)], dtype=np.float64)
    idx = np.arange(1, n_proj + 1, dtype=np.float64)[:, None]
    u = np.mod(0.5 + idx * alpha[None, :], 1.0)
    u = np.clip(u, 1e-6, 1.0 - 1e-6)
    g = ndtri(u).astype(np.float64)
    norms = np.linalg.norm(g, axis=1, keepdims=True)
    bad = norms[:, 0] < 1e-12
    if np.any(bad):
        g[bad] = 0.0
        g[bad, 0] = 1.0
        norms = np.linalg.norm(g, axis=1, keepdims=True)
    dirs = g / norms
    dirs.setflags(write=False)
    return dirs


def fibonacci_sphere_directions(dim: int = 4, n_proj: int = 16) -> np.ndarray:
    """Generate deterministic golden-ratio quasi-random unit vectors on S^{dim-1}.

    Args:
        dim: Ambient Euclidean dimension (>= 1).
        n_proj: Number of projection directions (>= 1).

    Returns:
        Float64 array of shape (n_proj, dim) with every row having Euclidean norm 1.0.
    """
    return _cached_sphere_directions(int(dim), int(n_proj)).copy()


@lru_cache(maxsize=32)
def _quantile_grid(n_quantiles: int) -> np.ndarray:
    if n_quantiles < 1:
        raise ValueError(f"n_quantiles must be >= 1, got {n_quantiles}")
    if n_quantiles == 1:
        probs = np.array([0.5], dtype=np.float64)
    else:
        probs = np.linspace(0.0, 1.0, n_quantiles, dtype=np.float64)
    probs.setflags(write=False)
    return probs


def _sorted_linear_quantiles(arr: np.ndarray, probs: np.ndarray) -> np.ndarray:
    """Fast linear-interpolation quantiles along axis=0 for 1D or 2D finite arrays."""
    s = np.sort(arr, axis=0)
    n = s.shape[0]
    if n == 1:
        if arr.ndim == 1:
            return np.full(probs.shape[0], s[0], dtype=np.float64)
        return np.repeat(s, probs.shape[0], axis=0)
    pos = probs * float(n - 1)
    lo = np.floor(pos).astype(np.intp)
    hi = np.minimum(lo + 1, n - 1)
    frac = pos - lo
    if arr.ndim == 2:
        frac = frac[:, None]
    return s[lo] + frac * (s[hi] - s[lo])


def wasserstein_1d_p2(u: np.ndarray, v: np.ndarray, n_quantiles: int = 17) -> float:
    """Compute 1D 2-Wasserstein distance via uniform linear quantile discretization.

    Because W_2(u, v) = (1/Q sum_r |Q_u(p_r) - Q_v(p_r)|^2)^{1/2} is the normalized L^2
    distance in quantile space R^Q, it satisfies identity, symmetry, non-negativity,
    and the exact triangle inequality for arbitrary sample sizes len(u), len(v).
    """
    ua = np.asarray(u, dtype=np.float64).ravel()
    va = np.asarray(v, dtype=np.float64).ravel()
    ua = ua[np.isfinite(ua)]
    va = va[np.isfinite(va)]
    if ua.size == 0 or va.size == 0:
        return 0.0

    probs = _quantile_grid(int(n_quantiles))
    qu = _sorted_linear_quantiles(ua, probs)
    qv = _sorted_linear_quantiles(va, probs)
    diff = qu - qv
    return float(math.sqrt(float(np.mean(diff * diff))))


def sliced_wasserstein_2(X: np.ndarray, Y: np.ndarray, n_proj: int = 16) -> float:
    """Compute deterministic Sliced-Wasserstein-2 distance SW_2(X, Y).

    Projects both empirical point clouds onto `n_proj` deterministic golden-ratio
    unit vectors on S^{d-1} and aggregates the 1D 2-Wasserstein distances in L^2:
        SW_2(X, Y) = (1/K sum_{k=1}^K W_2(theta_k^T X, theta_k^T Y)^2)^{1/2}.
    """
    xa = np.asarray(X, dtype=np.float64)
    ya = np.asarray(Y, dtype=np.float64)
    if xa.ndim == 1:
        xa = xa[:, None]
    if ya.ndim == 1:
        ya = ya[:, None]
    if xa.ndim != 2 or ya.ndim != 2:
        raise ValueError(f"X and Y must be 2D arrays, got shapes {xa.shape} and {ya.shape}")
    if xa.shape[1] != ya.shape[1]:
        raise ValueError(f"Feature dimension mismatch: X has {xa.shape[1]}, Y has {ya.shape[1]}")
    if xa.shape[0] == 0 or ya.shape[0] == 0 or xa.shape[1] == 0:
        return 0.0

    xa = np.where(np.isfinite(xa), xa, 0.0)
    ya = np.where(np.isfinite(ya), ya, 0.0)

    dirs = _cached_sphere_directions(xa.shape[1], int(n_proj))
    probs = _quantile_grid(17)

    proj_x = xa @ dirs.T
    proj_y = ya @ dirs.T
    qx = _sorted_linear_quantiles(proj_x, probs)
    qy = _sorted_linear_quantiles(proj_y, probs)
    diff = qx - qy
    return float(math.sqrt(float(np.mean(diff * diff))))


def _logsumexp(a: np.ndarray, axis: int | None = None) -> np.ndarray:
    """Overflow/underflow-proof log-sum-exp."""
    m = np.max(a, axis=axis, keepdims=True)
    out = m + np.log(np.sum(np.exp(a - m), axis=axis, keepdims=True))
    if axis is None:
        return out.reshape(())
    return np.squeeze(out, axis=axis)


def _pairwise_half_sq_euclidean(X: np.ndarray, Y: np.ndarray) -> np.ndarray:
    """Compute exact 0.5 * ||x_i - y_j||_2^2 without catastrophic cancellation."""
    diff = X[:, None, :] - Y[None, :, :]
    return 0.5 * np.sum(diff * diff, axis=-1)


def _ot_eps_symmetric_log(C: np.ndarray, reg: float, max_iter: int) -> float:
    """Solve OT_eps(mu, mu) via Feydy et al. (2019) damped symmetric log-Sinkhorn."""
    n = C.shape[0]
    log_a = np.full(n, -math.log(float(n)), dtype=np.float64)
    a = np.full(n, 1.0 / float(n), dtype=np.float64)
    p = np.zeros(n, dtype=np.float64)

    for _ in range(max_iter):
        arg = log_a[None, :] + (p[None, :] - C) / reg
        p_next = -reg * _logsumexp(arg, axis=1)
        p_mid = 0.5 * (p + p_next)
        err = float(np.max(np.abs(p_next - p)))
        p = p_mid
        if err < 1e-11:
            break

    p_fin = -reg * _logsumexp(log_a[None, :] + (p[None, :] - C) / reg, axis=1)
    return float(np.dot(a, p_fin) + np.dot(a, p))


def _ot_eps_bipartite_log(C: np.ndarray, reg: float, max_iter: int) -> float:
    """Solve OT_eps(mu, nu) via symmetric log-stabilized Sinkhorn dual potentials (f, g)."""
    n, m = C.shape
    log_a = np.full(n, -math.log(float(n)), dtype=np.float64)
    log_b = np.full(m, -math.log(float(m)), dtype=np.float64)
    a = np.full(n, 1.0 / float(n), dtype=np.float64)
    b = np.full(m, 1.0 / float(m), dtype=np.float64)

    f = np.zeros(n, dtype=np.float64)
    g = np.zeros(m, dtype=np.float64)

    # Damped simultaneous updates preserve exact X <-> Y symmetry at every iteration
    # and match symmetric fixed-point trajectory identically when X == Y.
    for _ in range(max_iter):
        f_targ = -reg * _logsumexp(log_b[None, :] + (g[None, :] - C) / reg, axis=1)
        g_targ = -reg * _logsumexp(log_a[:, None] + (f[:, None] - C) / reg, axis=0)
        f_new = 0.5 * (f + f_targ)
        g_new = 0.5 * (g + g_targ)
        err = max(float(np.max(np.abs(f_targ - f))), float(np.max(np.abs(g_targ - g))))
        f, g = f_new, g_new
        if err < 1e-11:
            break

    # Polish with one exact symmetric dual projection pair if not yet converged
    f_fin = -reg * _logsumexp(log_b[None, :] + (g[None, :] - C) / reg, axis=1)
    g_fin = -reg * _logsumexp(log_a[:, None] + (f[:, None] - C) / reg, axis=0)

    # Evaluate exact dual objective for both (f_fin, g) and (f, g_fin) and average
    # so symmetry OT_eps(X, Y) == OT_eps(Y, X) is bit-exact.
    val_1 = float(np.dot(a, f_fin) + np.dot(b, g))
    val_2 = float(np.dot(a, f) + np.dot(b, g_fin))
    return 0.5 * (val_1 + val_2)


def sinkhorn_divergence_log_stabilized(
    X: np.ndarray,
    Y: np.ndarray,
    reg: float = 0.25,
    max_iter: int = 35,
) -> float:
    """Compute debiased log-stabilized Sinkhorn divergence S_eps(X, Y) >= 0.

    S_eps(X, Y) = OT_eps(X, Y) - 0.5 * OT_eps(X, X) - 0.5 * OT_eps(Y, Y)
    with quadratic cost C_ij = 0.5 * ||x_i - y_j||_2^2, solved strictly in the
    log-domain so arbitrarily large/small coordinates never overflow or underflow.
    """
    xa = np.asarray(X, dtype=np.float64)
    ya = np.asarray(Y, dtype=np.float64)
    if xa.ndim == 1:
        xa = xa[:, None]
    if ya.ndim == 1:
        ya = ya[:, None]
    if xa.ndim != 2 or ya.ndim != 2:
        raise ValueError(f"X and Y must be 2D arrays, got shapes {xa.shape} and {ya.shape}")
    if xa.shape[1] != ya.shape[1]:
        raise ValueError(f"Feature dimension mismatch: X has {xa.shape[1]}, Y has {ya.shape[1]}")
    if xa.shape[0] == 0 or ya.shape[0] == 0 or xa.shape[1] == 0:
        return 0.0

    eps = float(reg)
    if eps <= 0.0:
        raise ValueError(f"reg must be strictly positive, got {reg}")
    iters = max(1, int(max_iter))

    xa = np.where(np.isfinite(xa), xa, 0.0)
    ya = np.where(np.isfinite(ya), ya, 0.0)

    c_xy = _pairwise_half_sq_euclidean(xa, ya)
    c_xx = _pairwise_half_sq_euclidean(xa, xa)
    c_yy = _pairwise_half_sq_euclidean(ya, ya)

    ot_xy = _ot_eps_bipartite_log(c_xy, eps, iters)
    ot_xx = _ot_eps_symmetric_log(c_xx, eps, iters)
    ot_yy = _ot_eps_symmetric_log(c_yy, eps, iters)

    div = ot_xy - 0.5 * ot_xx - 0.5 * ot_yy
    return float(max(0.0, div))


def compute_rolling_wasserstein_regime(
    q_ret: np.ndarray,
    ret_mat: np.ndarray,
    active_mat: np.ndarray,
    vix_term_ratio: np.ndarray | None = None,
) -> dict[str, np.ndarray]:
    """Strictly causal 4D empirical regime-shift detector on Wasserstein manifold.

    Constructs the daily 4D state vector:
        s_t = [q_ret_t, rolling_vol_10d_t, cross_sec_disp_t, vix_slope_t]
    and compares the 15-day current empirical measure against the 45-day prior
    reference measure (standardized strictly causally by the prior reference window)
    via deterministic `sliced_wasserstein_2`.

    Returns:
        Dictionary with (T,) float64 arrays:
            - "sw2_distance": Sliced-Wasserstein-2 regime displacement
            - "fragility": Directional fragility (1.0x downside/stress shifts, 0.35x benign melt-ups)
            - "geodesic_velocity": 1-step Wasserstein metric speed SW_2(mu_t, mu_{t-1})
    """
    q = np.asarray(q_ret, dtype=np.float64).ravel()
    rets = np.asarray(ret_mat, dtype=np.float64)
    active = np.asarray(active_mat, dtype=bool)

    t_len = q.shape[0]
    if rets.ndim != 2 or rets.shape[0] != t_len or active.shape != rets.shape:
        raise ValueError(
            f"Shape mismatch: q_ret={q.shape}, ret_mat={rets.shape}, active_mat={active.shape}"
        )

    vix_arr: np.ndarray | None = None
    if vix_term_ratio is not None:
        vix_arr = np.asarray(vix_term_ratio, dtype=np.float64).ravel()
        if vix_arr.shape[0] != t_len:
            raise ValueError(f"vix_term_ratio length {vix_arr.shape[0]} != T ({t_len})")

    sw2_out = np.zeros(t_len, dtype=np.float64)
    frag_out = np.zeros(t_len, dtype=np.float64)
    vel_out = np.zeros(t_len, dtype=np.float64)

    if t_len == 0:
        return {
            "sw2_distance": sw2_out,
            "fragility": frag_out,
            "geodesic_velocity": vel_out,
        }

    q_clean = np.where(np.isfinite(q), q, 0.0)
    valid_r = active & np.isfinite(rets)

    # Strictly causal 4D state matrix built day-by-day (every index t uses only <= t)
    states = np.zeros((t_len, 4), dtype=np.float64)
    for t in range(t_len):
        # 1. Benchmark return
        states[t, 0] = q_clean[t]

        # 2. Causal 10-day rolling volatility of benchmark
        w10_start = max(0, t - 9)
        vol_10 = float(np.std(q_clean[w10_start : t + 1])) if t > 0 else abs(float(q_clean[t]))
        states[t, 1] = vol_10

        # 3. Causal cross-sectional return dispersion across active assets at day t
        act_mask = valid_r[t]
        if int(np.sum(act_mask)) >= 2:
            states[t, 2] = float(np.std(rets[t, act_mask]))
        else:
            states[t, 2] = 0.0

        # 4. VIX term slope (backwardation > 0, contango < 0), or causal vol term-structure proxy
        if vix_arr is not None and math.isfinite(float(vix_arr[t])) and float(vix_arr[t]) > 0.0:
            states[t, 3] = float(vix_arr[t]) - 1.0
        else:
            w5_start = max(0, t - 4)
            w20_start = max(0, t - 19)
            v5 = float(np.std(q_clean[w5_start : t + 1])) if t >= 2 else vol_10
            v20 = float(np.std(q_clean[w20_start : t + 1])) if t >= 2 else vol_10
            states[t, 3] = float(np.clip((v5 / (v20 + 1e-4)) - 1.0, -1.0, 2.0))

    cur_win = 15
    ref_win = 45
    min_ref = 15
    scale_floors = np.array([0.003, 0.002, 0.003, 0.02], dtype=np.float64)

    # Begin once we have 15 current days + at least 15 prior reference days (full 45d by t >= 59)
    for t in range(cur_win + min_ref - 1, t_len):
        cur_start = t - cur_win + 1
        ref_end = cur_start  # strictly before cur_start: [ref_start .. cur_start - 1]
        ref_start = max(0, ref_end - ref_win)

        cur_cloud = states[cur_start : t + 1]
        ref_cloud = states[ref_start:ref_end]

        mu_ref = np.mean(ref_cloud, axis=0, keepdims=True)
        sd_ref = np.maximum(np.std(ref_cloud, axis=0, keepdims=True), scale_floors[None, :])

        x_std = np.clip((cur_cloud - mu_ref) / sd_ref, -10.0, 10.0)
        y_std = np.clip((ref_cloud - mu_ref) / sd_ref, -10.0, 10.0)

        sw2 = sliced_wasserstein_2(x_std, y_std, n_proj=16)
        sw2_out[t] = sw2

        # Directional fragility: 1.0x on downside/stress shifts, 0.35x on benign upside melt-ups
        cur_ret_mean = float(np.mean(cur_cloud[:, 0]))
        cur_vix_slope = float(np.mean(cur_cloud[:, 3]))
        cur_vol_mean = float(np.mean(cur_cloud[:, 1]))
        ref_vol_mean = float(np.mean(ref_cloud[:, 1]))

        is_downside_stress = (
            (cur_ret_mean < 0.0)
            or (cur_vix_slope > 0.05)
            or (cur_vol_mean > 1.35 * max(ref_vol_mean, 1e-4) and cur_ret_mean <= 0.001)
        )
        dir_weight = 1.0 if is_downside_stress else 0.35
        frag_out[t] = dir_weight * sw2

        # 1-step Wasserstein geodesic velocity in the same reference-standardized space
        if cur_start >= 1:
            prev_cloud = states[cur_start - 1 : t]
            x_prev_std = np.clip((prev_cloud - mu_ref) / sd_ref, -10.0, 10.0)
            vel_out[t] = sliced_wasserstein_2(x_std, x_prev_std, n_proj=16)

    return {
        "sw2_distance": sw2_out,
        "fragility": frag_out,
        "geodesic_velocity": vel_out,
    }
