"""Mathematical axiom, geometry, criticality, and bit-exact prefix causality tests
for AI Quant V4.5 Experimental Group A modules:
  - quant_system.experimental.rough_signature
  - quant_system.experimental.wasserstein_manifold
  - quant_system.experimental.hawkes_contagion
  - quant_system.experimental.tda_homology
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_system.experimental.hawkes_contagion import (
    HawkesContagionFilter,
    compute_rolling_hawkes_criticality,
)
from quant_system.experimental.rough_signature import (
    chen_combine_sig3,
    compute_levy_area_matrix,
    compute_rolling_hermitian_impulse,
    compute_rolling_rough_hurst,
    compute_truncated_signature_3,
    estimate_rough_hurst,
    hermitian_lead_lag_step,
    time_lead_lag_lift,
)
from quant_system.experimental.tda_homology import (
    compute_rolling_tda_instability,
    takens_delay_embedding,
    vietoris_rips_h0_h1_persistence,
)
from quant_system.experimental.wasserstein_manifold import (
    compute_rolling_wasserstein_regime,
    fibonacci_sphere_directions,
    sinkhorn_divergence_log_stabilized,
    sliced_wasserstein_2,
    wasserstein_1d_p2,
)


# ---------------------------------------------------------------------------
# 1. Rough Path Signatures, Chen's Identity, Lévy Area & Hermitian Lead-Lag
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dim", [2, 3, 5])
def test_chen_identity_exact_across_dimensions(dim: int) -> None:
    rng = np.random.default_rng(42 + dim)
    path = np.cumsum(rng.normal(0.0, 0.35, size=(25, dim)), axis=0)

    full_s1, full_s2, full_s3 = compute_truncated_signature_3(path)

    for split in (3, 10, 18, 23):
        sig_left = compute_truncated_signature_3(path[: split + 1])
        sig_right = compute_truncated_signature_3(path[split:])
        c1, c2, c3 = chen_combine_sig3(sig_left, sig_right)

        assert np.max(np.abs(full_s1 - c1)) < 1e-12
        assert np.max(np.abs(full_s2 - c2)) < 1e-12
        assert np.max(np.abs(full_s3 - c3)) < 1e-12

    # Associativity: (A * B) * C == A * (B * C)
    sa = compute_truncated_signature_3(path[:8])
    sb = compute_truncated_signature_3(path[7:16])
    sc = compute_truncated_signature_3(path[15:])
    lhs = chen_combine_sig3(chen_combine_sig3(sa, sb), sc)
    rhs = chen_combine_sig3(sa, chen_combine_sig3(sb, sc))
    for k in range(3):
        assert np.max(np.abs(lhs[k] - rhs[k])) < 1e-12

    # Translation invariance
    shifted = compute_truncated_signature_3(path + np.arange(1, dim + 1, dtype=np.float64) * 17.5)
    assert np.max(np.abs(full_s1 - shifted[0])) < 1e-12
    assert np.max(np.abs(full_s2 - shifted[1])) < 1e-12
    assert np.max(np.abs(full_s3 - shifted[2])) < 1e-12


def test_time_lead_lag_lift_shape_and_quadratic_variation() -> None:
    rng = np.random.default_rng(101)
    series = np.cumsum(rng.normal(0.0, 0.5, size=(18, 2)), axis=0)
    lifted = time_lead_lag_lift(series)

    assert lifted.shape == (2 * 18 - 1, 2 * 2 + 1)
    assert math.isclose(float(lifted[0, 0]), 0.0, abs_tol=1e-15)
    assert math.isclose(float(lifted[-1, 0]), 1.0, abs_tol=1e-15)
    assert np.all(np.diff(lifted[:, 0]) > 0.0)

    # Flint-Hambly-Lyons theorem: Lévy area between lead and lag equals 0.5 * quadratic variation
    x1d = series[:, 0:1]
    lifted_1d = time_lead_lag_lift(x1d)  # cols: [time, lead, lag]
    levy = compute_levy_area_matrix(lifted_1d)
    expected_half_qv = 0.5 * float(np.sum(np.diff(x1d[:, 0]) ** 2))
    assert math.isclose(float(levy[1, 2]), expected_half_qv, rel_tol=1e-12, abs_tol=1e-12)


def test_levy_area_exact_signed_geometric_area_and_hermitian_spectrum() -> None:
    # Counter-clockwise unit square: exact signed area = +1.0
    ccw_square = np.array(
        [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0], [0.0, 0.0]],
        dtype=np.float64,
    )
    a_sq = compute_levy_area_matrix(ccw_square)
    assert np.allclose(a_sq, -a_sq.T, atol=1e-15)
    assert math.isclose(float(a_sq[0, 1]), 1.0, abs_tol=1e-14)
    assert math.isclose(float(a_sq[1, 0]), -1.0, abs_tol=1e-14)

    # Clockwise traversal flips sign to -1.0
    cw_square = ccw_square[::-1]
    a_cw = compute_levy_area_matrix(cw_square)
    assert math.isclose(float(a_cw[0, 1]), -1.0, abs_tol=1e-14)

    # Counter-clockwise circle of radius R = 2.0: signed area -> pi * R^2
    n_seg = 2000
    radius = 2.0
    theta = np.linspace(0.0, 2.0 * math.pi, n_seg + 1, dtype=np.float64)
    circle = np.column_stack([radius * np.cos(theta), radius * np.sin(theta)])
    a_circ = compute_levy_area_matrix(circle)
    exact_poly_area = 0.5 * n_seg * (radius ** 2) * math.sin(2.0 * math.pi / n_seg)
    assert math.isclose(float(a_circ[0, 1]), exact_poly_area, rel_tol=1e-12, abs_tol=1e-12)
    assert math.isclose(float(a_circ[0, 1]), math.pi * (radius ** 2), rel_tol=1e-4)

    # Exact consistency between compute_levy_area_matrix and 0.5 * (S^(2) - (S^(2))^T)
    rng = np.random.default_rng(7)
    path_4d = np.cumsum(rng.normal(0.0, 1.0, size=(15, 4)), axis=0)
    _, s2, _ = compute_truncated_signature_3(path_4d)
    a_from_sig = 0.5 * (s2 - s2.T)
    a_direct = compute_levy_area_matrix(path_4d)
    assert np.max(np.abs(a_from_sig - a_direct)) < 1e-12

    # Hermitian H = i * A must be Hermitian with real eigenvalues symmetric around 0
    h_mat = 1j * a_direct
    assert np.allclose(h_mat, h_mat.conj().T, atol=1e-14)
    evals = np.linalg.eigvalsh(h_mat)
    assert np.all(np.isreal(evals))
    assert np.allclose(evals, -evals[::-1], atol=1e-12)


def test_hermitian_lead_lag_detects_leader_follower_and_impulse() -> None:
    # Construct a clear 1-bar lead-lag system: asset 0 leads asset 1 by 1 bar
    rng = np.random.default_rng(123)
    w = 30
    t_grid = np.linspace(0.0, 4.0 * math.pi, w + 1, dtype=np.float64)
    base = 0.025 * np.sin(t_grid) + rng.normal(0.0, 0.004, size=w + 1)
    # Leader breaks higher on the latest bars before follower fully catches up
    base[-2:] = np.array([0.035, 0.055], dtype=np.float64)

    r_leader = base[1:]
    r_follower = base[:-1] + rng.normal(0.0, 0.001, size=w)
    r_noise = rng.normal(0.0, 0.02, size=w)

    win_ret = np.column_stack([r_leader, r_follower, r_noise])
    res = hermitian_lead_lag_step(win_ret)

    assert res["levy_area"].shape == (3, 3)
    assert np.allclose(res["levy_area"], -res["levy_area"].T, atol=1e-14)
    assert res["levy_area"][0, 1] > 0.25
    assert res["top_leader_idx"] == 0
    assert res["top_eigenvalue"] > 0.25
    assert res["impulse"][1] > 0.0
    assert np.all(res["impulse"] >= -3.0) and np.all(res["impulse"] <= 3.0)


def test_rough_hurst_bounds_and_rough_vs_smooth_separation() -> None:
    rng = np.random.default_rng(77)
    n = 400
    eps = rng.normal(0.0, 1.0, size=n)

    # Smooth persistent volatility (slow random walk in log-vol)
    log_vol_smooth = np.cumsum(rng.normal(0.0, 0.08, size=n))
    log_vol_smooth = np.clip(log_vol_smooth - np.mean(log_vol_smooth), -1.5, 1.5)
    r_smooth = 0.015 * np.exp(log_vol_smooth) * eps

    # Rough anti-persistent volatility (alternating / fast-reverting bursts)
    lv_rough = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        lv_rough[i] = -0.65 * lv_rough[i - 1] + rng.normal(0.0, 0.9)
    r_rough = 0.015 * np.exp(np.clip(lv_rough, -2.0, 2.0)) * eps

    h_smooth, i_smooth = estimate_rough_hurst(r_smooth)
    h_rough, i_rough = estimate_rough_hurst(r_rough)

    assert 0.05 <= h_smooth <= 0.95
    assert 0.05 <= h_rough <= 0.95
    assert i_smooth >= 0.0 and i_rough >= 0.0
    assert h_smooth > h_rough


# ---------------------------------------------------------------------------
# 2. Sliced-Wasserstein-2 & Log-Stabilized Sinkhorn Divergence Axioms
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("dim", [1, 2, 3, 4, 7])
def test_fibonacci_sphere_directions_unit_norm_and_deterministic(dim: int) -> None:
    d1 = fibonacci_sphere_directions(dim=dim, n_proj=16)
    d2 = fibonacci_sphere_directions(dim=dim, n_proj=16)

    assert d1.shape == (16, dim)
    assert np.array_equal(d1, d2)
    norms = np.linalg.norm(d1, axis=1)
    assert np.allclose(norms, 1.0, atol=1e-14)


def test_wasserstein_1d_and_sw2_metric_axioms() -> None:
    rng = np.random.default_rng(2026)

    # 1D W_2 shift equivariance & metric axioms
    u = rng.normal(0.0, 1.0, size=30)
    v = rng.normal(0.7, 1.4, size=45)
    w = rng.normal(-0.5, 0.8, size=22)

    assert wasserstein_1d_p2(u, u) == 0.0
    assert math.isclose(wasserstein_1d_p2(u, u + 2.5), 2.5, rel_tol=1e-12, abs_tol=1e-12)
    assert math.isclose(wasserstein_1d_p2(u, v), wasserstein_1d_p2(v, u), abs_tol=1e-15)
    assert wasserstein_1d_p2(u, w) <= wasserstein_1d_p2(u, v) + wasserstein_1d_p2(v, w) + 1e-12

    # 4D SW_2 metric axioms across unequal empirical cloud sizes
    X = rng.normal(0.0, 1.0, size=(15, 4))
    Y = rng.normal(0.8, 1.3, size=(45, 4))
    Z = rng.normal(-0.6, 0.9, size=(27, 4))

    assert sliced_wasserstein_2(X, X) == 0.0
    d_xy = sliced_wasserstein_2(X, Y)
    d_yx = sliced_wasserstein_2(Y, X)
    d_yz = sliced_wasserstein_2(Y, Z)
    d_xz = sliced_wasserstein_2(X, Z)

    assert d_xy > 0.0
    assert math.isclose(d_xy, d_yx, abs_tol=1e-14)
    assert d_xz <= d_xy + d_yz + 1e-12


def test_sinkhorn_divergence_axioms_and_numerical_stability() -> None:
    rng = np.random.default_rng(314)
    X = rng.normal(0.0, 0.7, size=(14, 4))
    Y = rng.normal(0.6, 0.9, size=(18, 4))
    Z = rng.normal(-0.5, 0.8, size=(16, 4))

    # Identity (including under row permutation)
    assert sinkhorn_divergence_log_stabilized(X, X) == 0.0
    perm = rng.permutation(X.shape[0])
    assert sinkhorn_divergence_log_stabilized(X, X[perm]) < 1e-12

    # Symmetry and strict positivity for distinct clouds
    s_xy = sinkhorn_divergence_log_stabilized(X, Y, reg=0.25, max_iter=50)
    s_yx = sinkhorn_divergence_log_stabilized(Y, X, reg=0.25, max_iter=50)
    s_yz = sinkhorn_divergence_log_stabilized(Y, Z, reg=0.25, max_iter=50)
    s_xz = sinkhorn_divergence_log_stabilized(X, Z, reg=0.25, max_iter=50)

    assert s_xy > 0.0
    assert math.isclose(s_xy, s_yx, rel_tol=1e-12, abs_tol=1e-12)
    # Square-root Sinkhorn divergence satisfies triangle inequality (quadratic cost)
    assert math.sqrt(s_xz) <= math.sqrt(s_xy) + math.sqrt(s_yz) + 1e-6

    # Extreme scale log-stabilization test: must not overflow/underflow to NaN/Inf
    X_big = X * 500.0 + 1e5
    Y_big = Y * 500.0 + 1e5 + 250.0
    s_big = sinkhorn_divergence_log_stabilized(X_big, Y_big, reg=0.25, max_iter=35)
    assert math.isfinite(s_big) and s_big > 0.0


def test_rolling_wasserstein_asymmetric_fragility_downside_vs_meltup() -> None:
    rng = np.random.default_rng(88)
    t_len, m = 95, 8
    active = np.ones((t_len, m), dtype=bool)

    # Calm 70-day baseline
    q_base = rng.normal(0.0004, 0.008, size=t_len)
    r_base = rng.normal(0.0004, 0.012, size=(t_len, m))
    vix_base = np.full(t_len, 0.92, dtype=np.float64)

    # Scenario A: downside crash over final 15 days
    q_crash = q_base.copy()
    r_crash = r_base.copy()
    vix_crash = vix_base.copy()
    q_crash[-15:] = rng.normal(-0.025, 0.032, size=15)
    r_crash[-15:] = rng.normal(-0.030, 0.045, size=(15, m))
    vix_crash[-15:] = 1.16

    # Scenario B: benign upside melt-up over final 15 days (calm VIX contango)
    q_melt = q_base.copy()
    r_melt = r_base.copy()
    vix_melt = vix_base.copy()
    q_melt[-15:] = rng.normal(+0.018, 0.010, size=15)
    r_melt[-15:] = rng.normal(+0.020, 0.015, size=(15, m))
    vix_melt[-15:] = 0.88

    out_crash = compute_rolling_wasserstein_regime(q_crash, r_crash, active, vix_crash)
    out_melt = compute_rolling_wasserstein_regime(q_melt, r_melt, active, vix_melt)

    assert out_crash["fragility"][-1] > 1.80
    assert out_crash["fragility"][-1] > out_melt["fragility"][-1] * 2.0
    # Verify benign melt-up applies 0.35x damping to sw2_distance
    assert math.isclose(
        float(out_melt["fragility"][-1]),
        0.35 * float(out_melt["sw2_distance"][-1]),
        rel_tol=1e-12,
    )
    assert np.all(out_crash["geodesic_velocity"] >= 0.0)


# ---------------------------------------------------------------------------
# 3. Exact Z_2 TDA Persistent Homology (H_0 MST & H_1 1-Cycles)
# ---------------------------------------------------------------------------


def test_tda_z2_h1_circle_vs_straight_line() -> None:
    # 1. Points evenly sampled on a 2D unit circle -> large persistent H_1 loop
    n_pts = 20
    angles = np.linspace(0.0, 2.0 * math.pi, n_pts, endpoint=False, dtype=np.float64)
    circle = np.column_stack([np.cos(angles), np.sin(angles)])

    res_circle = vietoris_rips_h0_h1_persistence(circle, max_edge_quantile=0.65)
    assert res_circle["h1_l2_norm"] > 0.3
    assert len(res_circle["h1_intervals"]) == 1
    assert res_circle["h0_l2_norm"] > 0.0
    assert res_circle["persistent_entropy"] > 0.0

    # Also verify exact death time at inscribed minimal triangle on 20-gon (steps 7+7+6 -> 2*sin(7*pi/20))
    res_circle_full = vietoris_rips_h0_h1_persistence(circle, max_edge_quantile=0.85)
    assert len(res_circle_full["h1_intervals"]) == 1
    b_circ, d_circ = res_circle_full["h1_intervals"][0]
    expected_birth = 2.0 * math.sin(math.pi / n_pts)
    expected_death_20 = 2.0 * math.sin(7.0 * math.pi / n_pts)
    assert math.isclose(b_circ, expected_birth, rel_tol=1e-12)
    assert math.isclose(d_circ, expected_death_20, rel_tol=1e-12)
    assert res_circle_full["h1_l2_norm"] > 1.0

    # And on a regular 18-gon (18 = 6 + 6 + 6), exact equilateral triangle death is sqrt(3)!
    ang18 = np.linspace(0.0, 2.0 * math.pi, 18, endpoint=False, dtype=np.float64)
    circle18 = np.column_stack([np.cos(ang18), np.sin(ang18)])
    res_c18 = vietoris_rips_h0_h1_persistence(circle18, max_edge_quantile=0.85)
    assert len(res_c18["h1_intervals"]) == 1
    assert math.isclose(res_c18["h1_intervals"][0][0], 2.0 * math.sin(math.pi / 18), rel_tol=1e-12)
    assert math.isclose(res_c18["h1_intervals"][0][1], math.sqrt(3.0), rel_tol=1e-12)

    # 2. Points on a straight line segment (uniform and non-uniform) -> exact H_1 == 0.0
    t_unif = np.linspace(0.0, 4.0, 20, dtype=np.float64)
    line_unif = np.column_stack([t_unif, 0.5 * t_unif + 1.0])
    res_line = vietoris_rips_h0_h1_persistence(line_unif, max_edge_quantile=0.65)
    assert res_line["h1_l2_norm"] == 0.0
    assert res_line["h1_intervals"] == []

    t_nonunif = np.array([0.0, 0.1, 0.25, 0.6, 1.2, 1.25, 2.5, 4.0, 4.1, 7.0], dtype=np.float64)
    line_nonunif = np.column_stack([t_nonunif, np.zeros_like(t_nonunif)])
    res_line2 = vietoris_rips_h0_h1_persistence(line_nonunif, max_edge_quantile=0.80)
    assert res_line2["h1_l2_norm"] == 0.0
    assert res_line2["h1_intervals"] == []


def test_tda_z2_exact_square_and_double_ring_and_takens() -> None:
    # Exact unit square with full filtration: H_0 deaths = [1, 1, 1], H_1 = [(1.0, sqrt(2))]
    square = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], dtype=np.float64)
    res_sq = vietoris_rips_h0_h1_persistence(square, max_edge_quantile=1.0)
    assert len(res_sq["h0_intervals"]) == 3
    assert all(math.isclose(d, 1.0, abs_tol=1e-12) for _, d in res_sq["h0_intervals"])
    assert len(res_sq["h1_intervals"]) == 1
    assert math.isclose(res_sq["h1_intervals"][0][0], 1.0, abs_tol=1e-12)
    assert math.isclose(res_sq["h1_intervals"][0][1], math.sqrt(2.0), abs_tol=1e-12)

    # Two disjoint unit circles -> 2 persistent H_1 loops
    ang = np.linspace(0.0, 2.0 * math.pi, 12, endpoint=False, dtype=np.float64)
    c1 = np.column_stack([np.cos(ang), np.sin(ang)])
    c2 = np.column_stack([np.cos(ang) + 6.0, np.sin(ang)])
    res_two = vietoris_rips_h0_h1_persistence(np.vstack([c1, c2]), max_edge_quantile=0.50)
    assert len(res_two["h1_intervals"]) == 2
    assert res_two["h1_l2_norm"] > 0.8

    # Takens embedding of a pure sine wave (period=20 samples) lifts into a closed loop in R^3
    t_grid = np.arange(60, dtype=np.float64) * (2.0 * math.pi / 20.0)
    sine = np.sin(t_grid)
    sine_corrupted = sine.copy()
    sine_corrupted[36:] = 99999.0
    cloud_a = takens_delay_embedding([sine], end_idx=35, window=20, delay=4)
    cloud_b = takens_delay_embedding([sine_corrupted], end_idx=35, window=20, delay=4)
    assert np.array_equal(cloud_a, cloud_b)
    assert cloud_a.shape == (20, 3)
    res_sin = vietoris_rips_h0_h1_persistence(cloud_a, max_edge_quantile=0.65)
    assert res_sin["h1_l2_norm"] > 0.3


# ---------------------------------------------------------------------------
# 4. Multi-Kernel Self-Exciting Hawkes Criticality
# ---------------------------------------------------------------------------


def test_hawkes_filter_subcritical_bounds_and_burst_jump() -> None:
    hf = HawkesContagionFilter(betas=(0.40, 0.12, 0.04))

    calm_etas = []
    for _ in range(60):
        step = hf.update(0.0)
        assert 0.0 <= step["branching_eta"] <= 0.96
        assert step["mu0"] > 0.0
        assert np.all(hf.alphas >= 0.0)
        assert math.isclose(
            step["susceptibility"],
            1.0 / (1.0 - step["branching_eta"]),
            rel_tol=1e-12,
        )
        calm_etas.append(step["branching_eta"])

    assert max(calm_etas) < 0.10

    # Clustered shock burst drives branching ratio sharply toward criticality
    burst_etas = []
    for _ in range(12):
        step = hf.update(4.0)
        assert 0.0 <= step["branching_eta"] <= 0.96
        assert step["mu0"] > 0.0
        assert np.all(hf.alphas >= 0.0)
        assert math.isclose(
            step["susceptibility"],
            1.0 / (1.0 - step["branching_eta"]),
            rel_tol=1e-12,
        )
        burst_etas.append(step["branching_eta"])

    assert max(burst_etas) > 0.65
    assert burst_etas[-1] > calm_etas[-1] + 0.50


def test_rolling_hawkes_criticality_detects_clustered_selloff() -> None:
    rng = np.random.default_rng(55)
    t_len, m = 110, 10
    active = np.ones((t_len, m), dtype=bool)
    ret_mat = rng.normal(0.0005, 0.010, size=(t_len, m))
    vol_shock = rng.normal(1.0, 0.15, size=(t_len, m))

    # Inject a synchronized 10-day contagion selloff + volume spike burst at t = 85..94
    ret_mat[85:95, :] = rng.normal(-0.045, 0.012, size=(10, m))
    vol_shock[85:95, :] = rng.normal(3.5, 0.4, size=(10, m))

    out = compute_rolling_hawkes_criticality(ret_mat, vol_shock, active)
    eta = out["branching_eta"]
    sus = out["susceptibility"]
    inten = out["intensity"]

    assert eta.shape == (t_len,)
    assert np.all((eta >= 0.0) & (eta <= 0.96))
    assert np.all(inten > 0.0)
    assert np.allclose(sus, 1.0 / (1.0 - eta), rtol=1e-12, atol=1e-12)

    calm_mean_eta = float(np.mean(eta[20:80]))
    burst_peak_eta = float(np.max(eta[86:96]))
    assert calm_mean_eta < 0.35
    assert burst_peak_eta > 0.60
    assert burst_peak_eta > calm_mean_eta + 0.30


# ---------------------------------------------------------------------------
# 5. Bit-Exact Prefix Causality Across All Rolling Functions
# ---------------------------------------------------------------------------


def test_bit_exact_prefix_causality_all_rolling_functions() -> None:
    rng = np.random.default_rng(999)
    t_len, m = 120, 6
    cutoff = 85  # All outputs on [0..cutoff] must be bit-identical after corrupting [cutoff+1..T]

    q_ret = rng.normal(0.0003, 0.012, size=t_len)
    ret_mat = rng.normal(0.0004, 0.018, size=(t_len, m))
    vol_shock = np.abs(rng.normal(1.0, 0.4, size=(t_len, m)))
    active_mat = np.ones((t_len, m), dtype=bool)
    active_mat[:12, -1] = False  # Simulate staggered IPO
    vix_ratio = 0.94 + rng.normal(0.0, 0.04, size=t_len)

    # Create future-corrupted copies: everything strictly after `cutoff` is poisoned with 999.0
    q_bad = q_ret.copy()
    r_bad = ret_mat.copy()
    v_bad = vol_shock.copy()
    a_bad = active_mat.copy()
    vix_bad = vix_ratio.copy()

    q_bad[cutoff + 1 :] = 999.0
    r_bad[cutoff + 1 :, :] = 999.0
    v_bad[cutoff + 1 :, :] = 999.0
    a_bad[cutoff + 1 :, :] = False
    vix_bad[cutoff + 1 :] = 999.0

    # 1. Rolling Hermitian Lévy-Area Impulse
    h_clean = compute_rolling_hermitian_impulse(ret_mat, active_mat, window=20)
    h_corrupt = compute_rolling_hermitian_impulse(r_bad, a_bad, window=20)
    assert np.array_equal(h_clean["impulse"][: cutoff + 1], h_corrupt["impulse"][: cutoff + 1])
    assert np.array_equal(
        h_clean["spectral_coherence"][: cutoff + 1],
        h_corrupt["spectral_coherence"][: cutoff + 1],
    )
    assert h_clean["top_pairs"][: cutoff + 1] == h_corrupt["top_pairs"][: cutoff + 1]

    # 2. Rolling Rough Hurst
    rh_clean = compute_rolling_rough_hurst(ret_mat, active_mat)
    rh_corrupt = compute_rolling_rough_hurst(r_bad, a_bad)
    assert np.array_equal(rh_clean["hurst"][: cutoff + 1], rh_corrupt["hurst"][: cutoff + 1])
    assert np.array_equal(
        rh_clean["intermittency"][: cutoff + 1],
        rh_corrupt["intermittency"][: cutoff + 1],
    )

    # 3. Rolling Wasserstein Regime (with and without vix_term_ratio)
    w_clean = compute_rolling_wasserstein_regime(q_ret, ret_mat, active_mat, vix_ratio)
    w_corrupt = compute_rolling_wasserstein_regime(q_bad, r_bad, a_bad, vix_bad)
    for key in ("sw2_distance", "fragility", "geodesic_velocity"):
        assert np.array_equal(w_clean[key][: cutoff + 1], w_corrupt[key][: cutoff + 1])

    w_novix_clean = compute_rolling_wasserstein_regime(q_ret, ret_mat, active_mat, None)
    w_novix_corrupt = compute_rolling_wasserstein_regime(q_bad, r_bad, a_bad, None)
    for key in ("sw2_distance", "fragility", "geodesic_velocity"):
        assert np.array_equal(w_novix_clean[key][: cutoff + 1], w_novix_corrupt[key][: cutoff + 1])

    # 4. Rolling Hawkes Criticality
    hk_clean = compute_rolling_hawkes_criticality(ret_mat, vol_shock, active_mat)
    hk_corrupt = compute_rolling_hawkes_criticality(r_bad, v_bad, a_bad)
    for key in ("branching_eta", "intensity", "susceptibility"):
        assert np.array_equal(hk_clean[key][: cutoff + 1], hk_corrupt[key][: cutoff + 1])

    # 5. Rolling TDA Instability
    tda_clean = compute_rolling_tda_instability(q_ret, ret_mat, active_mat, window=16)
    tda_corrupt = compute_rolling_tda_instability(q_bad, r_bad, a_bad, window=16)
    for key in ("instability", "h0_norm", "h1_loop_norm", "persistent_entropy"):
        assert np.array_equal(tda_clean[key][: cutoff + 1], tda_corrupt[key][: cutoff + 1])


def test_rolling_rough_hurst_matches_single_series_estimator_exact() -> None:
    rng = np.random.default_rng(2025)
    t_len, m = 90, 3
    ret_mat = rng.normal(0.0, 0.015, size=(t_len, m))
    active = np.ones((t_len, m), dtype=bool)
    win = 40

    rolled = compute_rolling_rough_hurst(ret_mat, active, window=win)
    for t in (win - 1, 55, t_len - 1):
        for j in range(m):
            h_single, i_single = estimate_rough_hurst(ret_mat[t - win + 1 : t + 1, j])
            assert math.isclose(float(rolled["hurst"][t, j]), h_single, abs_tol=1e-12)
            assert math.isclose(float(rolled["intermittency"][t, j]), i_single, abs_tol=1e-12)


@pytest.mark.parametrize("t_len", [0, 1, 5, 25])
def test_edge_cases_short_nan_zero_and_inactive_inputs(t_len: int) -> None:
    m = 4
    q_ret = np.zeros(t_len, dtype=np.float64)
    ret_mat = np.zeros((t_len, m), dtype=np.float64)
    vol_shock = np.zeros((t_len, m), dtype=np.float64)
    active = np.ones((t_len, m), dtype=bool)

    if t_len >= 5:
        q_ret[2] = np.nan
        ret_mat[1, 0] = np.nan
        ret_mat[3, 1] = np.inf
        vol_shock[2, 2] = np.nan
        active[:, 3] = False

    h = compute_rolling_hermitian_impulse(ret_mat, active, window=20)
    rh = compute_rolling_rough_hurst(ret_mat, active)
    w = compute_rolling_wasserstein_regime(q_ret, ret_mat, active, None)
    hk = compute_rolling_hawkes_criticality(ret_mat, vol_shock, active)
    tda = compute_rolling_tda_instability(q_ret, ret_mat, active, window=16)

    assert h["impulse"].shape == (t_len, m) and np.all(np.isfinite(h["impulse"]))
    assert h["spectral_coherence"].shape == (t_len,) and np.all(np.isfinite(h["spectral_coherence"]))
    assert len(h["top_pairs"]) == t_len

    assert rh["hurst"].shape == (t_len, m) and np.all((rh["hurst"] >= 0.05) & (rh["hurst"] <= 0.95))
    assert rh["intermittency"].shape == (t_len, m) and np.all(np.isfinite(rh["intermittency"]))

    for k in ("sw2_distance", "fragility", "geodesic_velocity"):
        assert w[k].shape == (t_len,) and np.all(np.isfinite(w[k])) and np.all(w[k] >= 0.0)

    assert hk["branching_eta"].shape == (t_len,) and np.all((hk["branching_eta"] >= 0.0) & (hk["branching_eta"] <= 0.96))
    assert hk["intensity"].shape == (t_len,) and np.all(np.isfinite(hk["intensity"]))
    assert hk["susceptibility"].shape == (t_len,) and np.all(hk["susceptibility"] >= 1.0)

    for k in ("instability", "h0_norm", "h1_loop_norm", "persistent_entropy"):
        assert tda[k].shape == (t_len,) and np.all(np.isfinite(tda[k])) and np.all(tda[k] >= 0.0)
