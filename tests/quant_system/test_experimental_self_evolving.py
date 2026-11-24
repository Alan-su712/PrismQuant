"""Comprehensive mathematical axiom, nursery, and bit-exact causality tests
for AI Quant V4.5 Experimental Groups B & C and Self-Evolving Pipeline.
"""

from __future__ import annotations

import json
import math
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from quant_system.data.bars import Bar
from quant_system.experimental import (
    BASIS_FEATURES,
    DEFAULT_CSEVO_POLICIES,
    DEFAULT_FACI_EXPERTS,
    OPERATORS,
    CounterfactualShadowLedgerAllocator,
    ExperimentalV45Engine,
    FACIAdaHedgeEngine,
    RobustStudentTKalman4D,
    SelfEvolvingSymbolicEngine,
    SymbolicOrganism,
    compute_live_telemetry,
    compute_rolling_kalman_kinematics,
    compute_rolling_koopman_modes,
    ledoit_wolf_shrinkage_corr,
    precompute_experimental_feature_bank,
    solve_entropic_wdro_weights,
    svd_koopman_step,
)
from quant_system.strategy.alpha_stock_swing import (
    AlphaParams,
    MarketRegime,
    StockSnapshot,
)


# ---------------------------------------------------------------------------
# Helpers for deterministic synthetic markets
# ---------------------------------------------------------------------------


def _make_synthetic_market(n_days: int = 120, n_stocks: int = 8, seed: int = 7) -> tuple[dict[str, dict], dict, dict[str, list[Bar]]]:
    rng = np.random.default_rng(seed)
    start = date(2024, 1, 2)
    dates: list[date] = []
    cur = start
    while len(dates) < n_days:
        if cur.weekday() < 5:
            dates.append(cur)
        cur += timedelta(days=1)

    q_rets = rng.normal(0.0008, 0.011, size=n_days)
    q_rets[0] = 0.0
    q_c = 400.0 * np.cumprod(1.0 + q_rets)
    q_v = rng.uniform(2e7, 4e7, size=n_days)
    q_bars = [
        Bar(
            symbol="QQQ",
            timestamp=datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc),
            open=float(q_c[i] * 0.998),
            high=float(q_c[i] * 1.006),
            low=float(q_c[i] * 0.994),
            close=float(q_c[i]),
            volume=float(q_v[i]),
        )
        for i, d in enumerate(dates)
    ]
    qqq_arr = {
        "n": n_days,
        "dates": dates,
        "d2i": {d: i for i, d in enumerate(dates)},
        "c": q_c,
        "v": q_v,
    }

    arrays_by_sym: dict[str, dict] = {}
    bars_by_sym: dict[str, list[Bar]] = {"QQQ": q_bars}
    sym_names = [f"STK{i}" for i in range(n_stocks)]
    for idx, sym in enumerate(sym_names):
        beta = 0.7 + 0.2 * idx
        drift = 0.0004 + 0.0003 * (idx % 4)
        idio = rng.normal(drift, 0.018, size=n_days)
        rets = beta * q_rets + idio
        rets[0] = 0.0
        c = (50.0 + 15.0 * idx) * np.cumprod(1.0 + np.clip(rets, -0.25, 0.25))
        v = rng.uniform(1e6, 5e6, size=n_days)
        avgv20 = np.full(n_days, np.nan)
        avgv20[19:] = np.lib.stride_tricks.sliding_window_view(v, 20).mean(axis=1)
        arrays_by_sym[sym] = {
            "n": n_days,
            "dates": dates,
            "d2i": {d: i for i, d in enumerate(dates)},
            "c": c,
            "v": v,
            "avgv20": avgv20,
        }
        bars_by_sym[sym] = [
            Bar(
                symbol=sym,
                timestamp=datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc),
                open=float(c[i] * 0.997),
                high=float(c[i] * 1.010),
                low=float(c[i] * 0.990),
                close=float(c[i]),
                volume=float(v[i]),
            )
            for i, d in enumerate(dates)
        ]

    return arrays_by_sym, qqq_arr, bars_by_sym


def _make_snapshot(sym: str, price: float, score: float, rs20: float, z20: float, vol: float = 0.38) -> StockSnapshot:
    return StockSnapshot(
        symbol=sym,
        price=round(price, 4),
        prev_close=round(price, 4),
        prev_low=round(price * 0.99, 4),
        ema5=round(price * 0.99, 4),
        ema10=round(price * 0.98, 4),
        ema20=round(price * 0.96, 4),
        ema50=round(price * 0.92, 4),
        atr14=round(price * 0.025, 4),
        rsi2=55.0,
        rsi5=58.0,
        z20=round(z20, 3),
        ret5=0.02,
        ret20=round(rs20 + 0.03, 4),
        ret63=round(rs20 * 1.5 + 0.05, 4),
        rs20=round(rs20, 4),
        rs63=round(rs20 * 1.3, 4),
        vol20_ann=round(vol, 4),
        vol_ratio=1.2,
        high20=round(price * 1.01, 4),
        dist_ema20=0.04,
        entry_mode="TREND_LEADER",
        score=round(score, 1),
        reason="synthetic",
    )


# ---------------------------------------------------------------------------
# 1. Koopman DMD Tests
# ---------------------------------------------------------------------------


def test_koopman_dmd_persistent_vs_transient_and_radius_clip() -> None:
    W = 28
    t = np.arange(W + 1, dtype=np.float64)

    # Pure persistent rank-1 mode (eigenvalue 0.96 >= 0.88): should preserve sign & magnitude
    u_vec = np.array([1.2, -0.9, 0.7, -0.4], dtype=np.float64)
    Z_persist = np.outer(u_vec, 0.96 ** t)
    res_p = svd_koopman_step(Z_persist, rank_r=3, max_spectral_radius=1.04)
    assert res_p["spectral_radius"] == pytest.approx(0.96, abs=1e-4)
    assert np.all(np.sign(res_p["mode_signal"]) == np.sign(u_vec))
    assert np.all(np.abs(res_p["mode_signal"]) <= 3.0)

    # Pure transient mean-reverting mode (eigenvalue -0.45, |-0.45| < 0.88):
    # MUST be filtered out so transient modes never invert strong trend breakouts!
    Z_transient = np.outer(u_vec, (-0.45) ** t)
    res_tr = svd_koopman_step(Z_transient, rank_r=3, max_spectral_radius=1.04)
    assert res_tr["spectral_radius"] == pytest.approx(0.45, abs=1e-4)
    assert np.allclose(res_tr["mode_signal"], 0.0, atol=1e-12)

    # Explosive mode (eigenvalue 1.18 > 1.04): spectral radius must be clipped <= 1.04
    Z_explosive = np.outer(u_vec, 1.18 ** t)
    res_ex = svd_koopman_step(Z_explosive, rank_r=3, max_spectral_radius=1.04)
    assert res_ex["spectral_radius"] <= 1.04 + 1e-12


def test_rolling_koopman_prefix_causality() -> None:
    rng = np.random.default_rng(101)
    T, M = 80, 6
    rets = rng.normal(0.001, 0.02, size=(T, M))
    active = np.ones((T, M), dtype=bool)
    cut = 55

    out_clean = compute_rolling_koopman_modes(rets, active, window=28, rank_r=3)
    rets_corrupt = rets.copy()
    rets_corrupt[cut + 1 :] = 999.0
    out_corrupt = compute_rolling_koopman_modes(rets_corrupt, active, window=28, rank_r=3)

    assert np.array_equal(out_clean["mode_signal"][: cut + 1], out_corrupt["mode_signal"][: cut + 1])
    assert np.array_equal(out_clean["spectral_radius"][: cut + 1], out_corrupt["spectral_radius"][: cut + 1])


# ---------------------------------------------------------------------------
# 2. 4D Joseph-Form Variational Student-t Kalman Filter Tests
# ---------------------------------------------------------------------------


def test_kalman_joseph_spd_and_student_t_flash_wick_suppression() -> None:
    kf = RobustStudentTKalman4D(df=4.0)
    rng = np.random.default_rng(19)

    # Warm up on calm 1% volatility returns with slight positive drift
    ema_vel = 0.0
    ema_alpha = 2.0 / 11.0  # 10-bar linear EMA
    for _ in range(40):
        q = float(rng.normal(0.0005, 0.01))
        r = 0.001 + 1.1 * q + float(rng.normal(0.0, 0.012))
        kf.step(r, q)
        ema_vel = ema_alpha * r + (1.0 - ema_alpha) * ema_vel
        assert np.allclose(kf.P, kf.P.T, atol=1e-12)
        assert np.all(np.linalg.eigvalsh(kf.P) > 0.0)

    vel_before = float(kf.x[1])
    ema_before = float(ema_vel)

    # Inject an extreme 20-sigma flash-wick shock (+0.45 single-bar jump!)
    shock_ret = 0.45  # > 20 * 0.015 sigma
    res_shock = kf.step(shock_ret, 0.0)
    ema_after = ema_alpha * shock_ret + (1.0 - ema_alpha) * ema_before

    # Covariance MUST remain strictly symmetric positive-definite after 20-sigma shock
    assert np.allclose(kf.P, kf.P.T, atol=1e-12)
    evals = np.linalg.eigvalsh(kf.P)
    assert np.all(evals > 0.0), f"Non-SPD eigenvalues after 20-sigma shock: {evals}"

    # Variational Student-t weight must inflate R_eff drastically and suppress velocity jump vs linear EMA
    assert kf.last_scale_weight > 10.0
    assert res_shock["r_eff"] > 10.0 * kf.r_var
    kf_vel_jump = abs(float(kf.x[1]) - vel_before)
    ema_vel_jump = abs(ema_after - ema_before)
    assert kf_vel_jump < 0.25 * ema_vel_jump, (
        f"Student-t Kalman jump ({kf_vel_jump:.5f}) was not strongly suppressed vs linear EMA ({ema_vel_jump:.5f})"
    )

    # Follow with flash-wick snapback (-0.31) and another extreme 50-sigma stress test
    kf.step(-0.31, 0.0)
    kf.step(1.20, -0.05)
    kf.step(-0.65, 0.04)
    assert np.allclose(kf.P, kf.P.T, atol=1e-12)
    assert np.all(np.linalg.eigvalsh(kf.P) > 0.0)


def test_kalman_dynamic_beta_and_rolling_causality() -> None:
    rng = np.random.default_rng(77)
    T = 120
    q_ret = rng.normal(0.0, 0.015, size=T)
    ret_mat = np.column_stack(
        [
            1.8 * q_ret + rng.normal(0.0, 0.005, size=T),
            0.35 * q_ret + rng.normal(0.0, 0.005, size=T),
        ]
    )
    active = np.ones((T, 2), dtype=bool)

    res = compute_rolling_kalman_kinematics(ret_mat, q_ret, active)
    # High-beta stock must track significantly above low-beta stock
    assert float(res["dynamic_beta"][-1, 0]) > float(res["dynamic_beta"][-1, 1]) + 0.7

    # Exact prefix causality under brutal future corruption
    cut = 75
    ret_bad = ret_mat.copy()
    q_bad = q_ret.copy()
    ret_bad[cut + 1 :] = 999.0
    q_bad[cut + 1 :] = -0.90
    res_bad = compute_rolling_kalman_kinematics(ret_bad, q_bad, active)
    for key in ("snr_velocity", "uncertainty", "accel", "dynamic_beta"):
        assert np.array_equal(res[key][: cut + 1], res_bad[key][: cut + 1])


# ---------------------------------------------------------------------------
# 3. Ledoit-Wolf Shrinkage & Entropic-WDRO Optimizer Tests
# ---------------------------------------------------------------------------


def test_ledoit_wolf_and_entropic_wdro_axioms() -> None:
    rng = np.random.default_rng(314)
    W = 60
    f1 = rng.normal(0.0, 0.02, size=W)
    f2 = rng.normal(0.0, 0.02, size=W)
    # Stock 0 & Stock 1 are nearly identical (corr ~ 0.999); Stock 2 is orthogonal
    ret_win = np.column_stack([f1, f1 + rng.normal(0.0, 0.0005, size=W), f2])

    C, delta = ledoit_wolf_shrinkage_corr(ret_win)
    assert C.shape == (3, 3)
    assert 0.10 <= delta <= 0.90
    assert np.allclose(C, C.T, atol=1e-12)
    assert np.allclose(np.diag(C), 1.0, atol=1e-12)
    assert np.all(np.linalg.eigvalsh(C) > 0.0)
    assert C[0, 1] > 0.70

    # Exact correlation matrix with two 0.999-correlated clones vs one orthogonal stock
    corr_exact = np.array(
        [
            [1.0, 0.999, 0.0],
            [0.999, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
        dtype=np.float64,
    )
    scores = np.array([82.0, 82.0, 82.0], dtype=np.float64)
    lcb_edges = np.array([0.4, 0.4, 0.4], dtype=np.float64)
    vols = np.array([0.40, 0.40, 0.40], dtype=np.float64)

    for corr_use in (corr_exact, C):
        for budget, min_w, max_w in [(1.0, 0.08, 0.70), (1.35, 0.16, 0.75), (0.65, 0.10, 0.45)]:
            w = solve_entropic_wdro_weights(
                scores,
                lcb_edges,
                corr_use,
                vols,
                budget=budget,
                min_weight=min_w,
                max_weight=max_w,
                wasserstein_ambiguity=1.0,
                score_power=2.0,
            )
            assert len(w) == 3
            assert float(np.sum(w)) == pytest.approx(budget, abs=1e-9)
            assert np.all(w >= min_w - 1e-9)
            assert np.all(w <= max_w + 1e-9)
            # Strictly less COMBINED weight to the two 0.999-correlated stocks than to the orthogonal stock!
            assert (w[0] + w[1]) < w[2], (
                f"Expected w0+w1 ({w[0]+w[1]:.4f}) < w2 ({w[2]:.4f}) for budget={budget}"
            )
            if corr_use is corr_exact:
                assert w[0] == pytest.approx(w[1], abs=1e-6)

    # Uncorrelated stocks: higher conviction score strictly earns higher weight
    w_mono = solve_entropic_wdro_weights(
        np.array([92.0, 75.0, 58.0]),
        np.array([0.6, 0.3, 0.0]),
        np.eye(3),
        vols,
        budget=1.0,
        min_weight=0.10,
        max_weight=0.60,
    )
    assert float(np.sum(w_mono)) == pytest.approx(1.0, abs=1e-9)
    assert w_mono[0] > w_mono[1] > w_mono[2]


# ---------------------------------------------------------------------------
# 4. SE-SymEvo Probationary Nursery, Graduation, Culling & Serialization Tests
# ---------------------------------------------------------------------------


def test_se_symevo_probationary_nursery_graduation_culling_and_roundtrip() -> None:
    eng = SelfEvolvingSymbolicEngine(
        population_size=8,
        horizon_bars=5,
        probation_min_settled=25,
        graduation_min_ic=0.02,
        graduation_min_tstat=1.6,
        speciation_interval=25,
        seed=123,
        init_population=False,
    )

    # Inject a strong positive-IC synthetic organism and strong negative-IC organisms
    good_tree = {
        "op": "signed_pow_sum",
        "left": {"op": "var", "name": "KalmanSNR", "sign": 1.0},
        "right": {"op": "var", "name": "BaseScore", "sign": 1.0},
    }
    bad_tree_1 = {
        "op": "signed_pow_sum",
        "left": {"op": "var", "name": "KalmanSNR", "sign": -1.0},
        "right": {"op": "var", "name": "BaseScore", "sign": -1.0},
    }
    bad_tree_2 = {
        "op": "inter_prod",
        "left": {"op": "var", "name": "KalmanSNR", "sign": -1.0},
        "right": {"op": "var", "name": "RelMomRS", "sign": 1.0},
    }
    neutral_tree = {
        "op": "soft_rank_diff",
        "left": {"op": "var", "name": "HermLevy", "sign": 1.0},
        "right": {"op": "var", "name": "MeanRevZ", "sign": 1.0},
    }

    good_org = eng.add_organism(good_tree, organism_id="good_alpha")
    bad_org_1 = eng.add_organism(bad_tree_1, organism_id="bad_alpha_1")
    eng.add_organism(bad_tree_2, organism_id="bad_alpha_2")
    for idx in range(5):
        eng.add_organism(neutral_tree, organism_id=f"neutral_{idx}")

    syms = [f"S{i}" for i in range(8)]
    rng = np.random.default_rng(55)
    prices = {s: 100.0 for s in syms}

    # Drive 24 settled steps first (steps 0..28 because horizon_bars=5 -> 24 settlements at t=5..28)
    for t in range(29):
        # Construct features where KalmanSNR + BaseScore predicts future 5-bar return cleanly
        signal_rank = np.linspace(-2.0, 2.0, len(syms))
        perm = rng.permutation(len(syms))
        ordered_sig = signal_rank[perm]

        feats = {}
        for i, s in enumerate(syms):
            feats[s] = {
                "BaseScore": float(ordered_sig[i]),
                "KalmanSNR": float(ordered_sig[i] + rng.normal(0.0, 0.15)),
                "HermLevy": float(rng.normal(0.0, 1.0)),
                "HurstAlign": float(rng.normal(0.0, 1.0)),
                "KoopmanMode": float(rng.normal(0.0, 1.0)),
                "RelMomRS": 1.0,  # constant positive -> bad_tree_2 is negatively correlated with KalmanSNR
                "MeanRevZ": float(rng.normal(0.0, 1.0)),
            }

        # Realized 5-bar forward return aligned with the item settling at step t
        realized = None
        if t >= 5:
            # Find the pending entry settling at t to give clean synthetic positive IC for good_alpha
            for item in eng.pending_queue:
                if item["settle_step"] == t:
                    gp = item["org_preds"]["good_alpha"]
                    realized = {
                        s: float(0.03 * gp[k] + rng.normal(0.0, 0.005))
                        for k, s in enumerate(item["symbols"])
                    }
                    break

        eng.settle(t, realized_returns=realized)
        ens_scores = eng.score_and_enqueue(t, feats, prices)

        # Shadow Probationary Nursery invariant: for < 25 settlements, EVERY weight MUST be strictly 0.0!
        assert good_org.n_settled < 25
        assert not good_org.is_graduated
        w_now = eng.active_weights()
        assert all(w == 0.0 for w in w_now.values())
        assert all(v == 0.0 for v in ens_scores.values())

    assert eng.settled_steps == 24
    assert eng.generation == 0
    assert eng.total_graduated == 0

    # Step t=29 completes the 25th settlement -> triggers graduation AND Speciation Epoch!
    realized_25 = None
    for item in eng.pending_queue:
        if item["settle_step"] == 29:
            gp = item["org_preds"]["good_alpha"]
            realized_25 = {s: float(0.03 * gp[k]) for k, s in enumerate(item["symbols"])}
            break

    info = eng.settle(29, realized_returns=realized_25)
    assert info["settled"] == 1
    assert good_org.is_graduated is True
    assert eng.total_graduated >= 1
    assert eng.generation == 1
    assert eng.total_culled >= 1

    # Negative-IC bad_alpha_1 must have been culled at the 25-step Speciation Epoch
    remaining_ids = {o.organism_id for o in eng.organisms}
    assert "good_alpha" in remaining_ids
    assert "bad_alpha_1" not in remaining_ids

    # Active weights now allocate > 0 to graduated good_alpha and strictly 0.0 to all newborns!
    w_post = eng.active_weights()
    assert w_post["good_alpha"] > 0.0
    for org in eng.organisms:
        if not org.is_graduated:
            assert w_post[org.organism_id] == 0.0

    # Human-readable formulas export cleanly
    top_f = eng.top_formulas(k=3)
    assert len(top_f) >= 1
    assert top_f[0]["organism_id"] == "good_alpha"
    assert "KalmanSNR" in top_f[0]["formula"]

    # JSON round-trip via to_dict / from_dict must be exact and preserve future evolution
    payload = json.loads(json.dumps(eng.to_dict()))
    restored = SelfEvolvingSymbolicEngine.from_dict(payload)
    assert restored.to_dict() == eng.to_dict()
    assert restored.active_weights() == eng.active_weights()
    assert restored.top_formulas(k=3) == eng.top_formulas(k=3)


# ---------------------------------------------------------------------------
# 5. FACI-AdaHedge Embargo, KL Anchor & ACI Tests
# ---------------------------------------------------------------------------


def test_faci_adahedge_embargo_kl_anchor_aci_and_roundtrip() -> None:
    faci = FACIAdaHedgeEngine(horizon_bars=5, anchor_weight=0.58, alpha_target=0.15, aci_gamma=0.04)
    w_init = faci.weights.copy()

    syms = ["A", "B", "C", "D"]
    prices = {"A": 100.0, "B": 100.0, "C": 100.0, "D": 100.0}
    signals = {
        "A": {"BaseScore": -2.0, "HermLevy": 2.0, "KalmanSNR": 0.0, "HurstAlign": 0.0, "KoopmanMode": 0.0, "SymEvo": 0.0},
        "B": {"BaseScore": -1.0, "HermLevy": 1.0, "KalmanSNR": 0.0, "HurstAlign": 0.0, "KoopmanMode": 0.0, "SymEvo": 0.0},
        "C": {"BaseScore": 1.0, "HermLevy": -1.0, "KalmanSNR": 0.0, "HurstAlign": 0.0, "KoopmanMode": 0.0, "SymEvo": 0.0},
        "D": {"BaseScore": 2.0, "HermLevy": -2.0, "KalmanSNR": 0.0, "HurstAlign": 0.0, "KoopmanMode": 0.0, "SymEvo": 0.0},
    }

    faci.predict_and_enqueue(step_t=10, signals_by_sym=signals, prices_by_sym=prices)

    # Purged Embargo Queue: steps 10..14 MUST NOT settle or mutate weights!
    for s_step in range(10, 15):
        n_set = faci.settle(s_step, realized_returns={"A": 0.10, "B": 0.05, "C": -0.05, "D": -0.10})
        assert n_set == 0
        assert np.array_equal(faci.weights, w_init)

    # At step 15 (== 10 + 5), item settles cleanly
    n_set = faci.settle(15, realized_returns={"A": 0.10, "B": 0.05, "C": -0.05, "D": -0.10})
    assert n_set == 1
    assert faci.n_settled == 1
    # Prior-Anchored KL projection MUST keep BaseScore weight >= 0.58 even when BaseScore was inverted!
    assert faci.weights[0] >= 0.58 - 1e-12
    assert float(np.sum(faci.weights)) == pytest.approx(1.0, abs=1e-12)
    # HermLevy (perfect correlation) must gain more weight than uninformative KalmanSNR
    assert faci.weights[1] > faci.weights[2]

    # Run several miscoverage shocks -> alpha_t must stay bounded in [0.05, 0.35]
    for step in range(20, 45):
        faci.predict_and_enqueue(step_t=step, signals_by_sym=signals, prices_by_sym=prices)
        faci.settle(step, realized_returns={"A": 0.15, "B": 0.05, "C": -0.05, "D": -0.15})
        assert 0.05 <= faci.alpha_t <= 0.35
        assert faci.weights[0] >= 0.58 - 1e-12

    # JSON round-trip check
    restored = FACIAdaHedgeEngine.from_dict(json.loads(json.dumps(faci.to_dict())))
    assert restored.to_dict() == faci.to_dict()


# ---------------------------------------------------------------------------
# 6. CSEvo Counterfactual Shadow Ledger Tests
# ---------------------------------------------------------------------------


def test_csevo_turnover_margin_replicator_and_roundtrip() -> None:
    csevo = CounterfactualShadowLedgerAllocator(
        priors=(0.18, 0.54, 0.28),
        cost_bps=10.0,
        margin_rate_ann=0.065,
    )
    assert tuple(csevo.policies) == DEFAULT_CSEVO_POLICIES
    assert csevo.posterior["v4_wdro"] == pytest.approx(0.54, abs=1e-9)

    # Policy v45_sym_evo picks winning stock A (1.35x leverage -> incurs margin interest);
    # v3_anchor picks losing stock B; v4_wdro splits 50/50.
    targets = {
        "v3_anchor": {"B": 1.0},
        "v4_wdro": {"A": 0.5, "B": 0.5},
        "v45_sym_evo": {"A": 1.35},
    }
    csevo.record_targets(targets)
    assert csevo.cum_turnover["v45_sym_evo"] == pytest.approx(1.35, abs=1e-9)
    # 10bps turnover deducted from NAV on initial entry
    assert csevo.nav["v45_sym_evo"] == pytest.approx(1.0 - 1.35 * 0.001, abs=1e-9)

    for _ in range(20):
        csevo.step_shadow_ledgers({"A": 0.012, "B": -0.008}, targets)

    # Margin interest must have accrued ONLY on levered v45_sym_evo (> 1.0 gross)
    assert csevo.cum_margin_interest["v45_sym_evo"] > 0.0
    assert csevo.cum_margin_interest["v3_anchor"] == 0.0
    # Replicator posterior must shift sharply toward outperforming v45_sym_evo
    assert csevo.posterior["v45_sym_evo"] > csevo.posterior["v3_anchor"]
    assert float(sum(csevo.posterior.values())) == pytest.approx(1.0, abs=1e-9)

    blended = csevo.blend_slot_weights(targets, budget=1.20, max_weight=1.20)
    assert float(sum(blended.values())) <= 1.20 + 1e-6
    assert blended["A"] > blended["B"]

    restored = CounterfactualShadowLedgerAllocator.from_dict(json.loads(json.dumps(csevo.to_dict())))
    assert restored.to_dict() == csevo.to_dict()


# ---------------------------------------------------------------------------
# 7. Bit-Exact Prefix Causality Theorem (FACI-AdaHedge + SE-SymEvo + CSEvo + Pipeline)
# ---------------------------------------------------------------------------


def test_bit_exact_prefix_causality_full_v45_pipeline() -> None:
    """Corrupting bars t+1..T MUST yield 0.0 difference on ALL feature banks,
    AdaHedge weights, evolved symbolic genes, CSEvo posteriors, leverage
    multipliers, and slot allocations at every step <= t.
    """
    n_days = 115
    cut = 80
    arrays_clean, qqq_clean, _ = _make_synthetic_market(n_days=n_days, n_stocks=8, seed=2026)

    # Deep copy and brutally corrupt bars cut+1..T
    arrays_corrupt = {}
    for sym, arr in arrays_clean.items():
        c_bad = arr["c"].copy()
        v_bad = arr["v"].copy()
        avgv_bad = arr["avgv20"].copy()
        c_bad[cut + 1 :] = 99999.0
        v_bad[cut + 1 :] = 1e12
        avgv_bad[cut + 1 :] = 1.0
        arrays_corrupt[sym] = {
            "n": arr["n"],
            "dates": list(arr["dates"]),
            "d2i": dict(arr["d2i"]),
            "c": c_bad,
            "v": v_bad,
            "avgv20": avgv_bad,
        }
    q_c_bad = qqq_clean["c"].copy()
    q_c_bad[cut + 1 :] = 1.0
    qqq_corrupt = {
        "n": qqq_clean["n"],
        "dates": list(qqq_clean["dates"]),
        "d2i": dict(qqq_clean["d2i"]),
        "c": q_c_bad,
        "v": qqq_clean["v"].copy(),
    }

    fb_clean = precompute_experimental_feature_bank(arrays_clean, qqq_clean)
    fb_corrupt = precompute_experimental_feature_bank(arrays_corrupt, qqq_corrupt)

    # 1. Bit-exact prefix equality across ALL precomputed feature bank arrays on [0..cut]
    array_keys = (
        "ret_mat",
        "vol_shock_mat",
        "active_mat",
        "q_ret",
        "hermitian_impulse",
        "spectral_coherence",
        "rough_hurst",
        "rough_intermittency",
        "wasserstein_sw2",
        "wasserstein_fragility",
        "wasserstein_velocity",
        "hawkes_eta",
        "hawkes_intensity",
        "hawkes_susceptibility",
        "tda_instability",
        "tda_instability_ratio",
        "tda_h0_norm",
        "tda_h1_loop_norm",
        "tda_persistent_entropy",
        "koopman_mode",
        "koopman_radius",
        "kalman_snr",
        "kalman_uncertainty",
        "kalman_accel",
        "kalman_beta",
    )
    for k in array_keys:
        assert np.array_equal(fb_clean[k][: cut + 1], fb_corrupt[k][: cut + 1]), (
            f"Prefix causality violated in feature bank key {k!r}"
        )

    # 2. Bit-exact prefix equality across FACI-AdaHedge, SE-SymEvo, WDRO, CSEvo & leverage modulation
    eng_clean = ExperimentalV45Engine(experimental_mode="csevo", feature_bank=fb_clean, seed=42)
    eng_corrupt = ExperimentalV45Engine(experimental_mode="csevo", feature_bank=fb_corrupt, seed=42)
    params = AlphaParams()
    reg = MarketRegime("BULL_OFFENSE", 450.0, 440.0, 420.0, 0.04, 0.12, 3, 0.33, "bull", sma200=400.0)

    for di in range(30, cut + 1):
        snaps_clean: dict[str, StockSnapshot] = {}
        snaps_corrupt: dict[str, StockSnapshot] = {}
        for idx, sym in enumerate(fb_clean["symbols"]):
            px_c = float(arrays_clean[sym]["c"][di])
            px_b = float(arrays_corrupt[sym]["c"][di])
            score = 65.0 + 4.0 * ((di + idx) % 6)
            rs20 = 0.02 + 0.01 * ((di + idx) % 5)
            z20 = -0.5 + 0.3 * (idx % 4)
            snaps_clean[sym] = _make_snapshot(sym, px_c, score, rs20, z20)
            snaps_corrupt[sym] = _make_snapshot(sym, px_b, score, rs20, z20)

        lev_c = eng_clean.modulate_leverage_multiplier(1.35, di=di, reg_state="BULL_OFFENSE")
        lev_b = eng_corrupt.modulate_leverage_multiplier(1.35, di=di, reg_state="BULL_OFFENSE")
        assert lev_c == lev_b

        out_c = eng_clean.score_and_allocate_step(
            step_t=di,
            snapshots=snaps_clean,
            regime=reg,
            vol_size_mult=lev_c,
            params=params,
            di=di,
        )
        out_b = eng_corrupt.score_and_allocate_step(
            step_t=di,
            snapshots=snaps_corrupt,
            regime=reg,
            vol_size_mult=lev_b,
            params=params,
            di=di,
        )

        assert out_c["weights"] == out_b["weights"]
        assert out_c["policy_weights"] == out_b["policy_weights"]
        assert out_c["csevo_posterior"] == out_b["csevo_posterior"]
        assert out_c["adahedge_weights"] == out_b["adahedge_weights"]
        assert out_c["conformal_alpha"] == out_b["conformal_alpha"]
        assert out_c["lw_shrinkage_delta"] == out_b["lw_shrinkage_delta"]

    # Full internal state of FACI, SE-SymEvo (including evolved genes!), and CSEvo MUST be bit-identical
    assert eng_clean.to_dict() == eng_corrupt.to_dict()


# ---------------------------------------------------------------------------
# 8. Leverage Modulation & Live Telemetry Persistence Tests
# ---------------------------------------------------------------------------


def test_leverage_modulation_and_live_telemetry_persistence(tmp_path: Path) -> None:
    # Leverage modulation behavior under calm vs stressed indicators
    fb_mock = {
        "T": 3,
        "hawkes_eta": np.array([0.30, 0.82, 0.30]),
        "wasserstein_fragility": np.array([0.80, 0.90, 3.20]),
        "tda_instability_ratio": np.array([1.00, 1.00, 2.20]),
    }
    eng = ExperimentalV45Engine(experimental_mode="csevo", feature_bank=fb_mock)
    assert eng.modulate_leverage_multiplier(1.35, di=0, reg_state="BULL_OFFENSE") == 1.35
    damped_hawkes = eng.modulate_leverage_multiplier(1.35, di=1, reg_state="BULL_OFFENSE")
    damped_wass_tda = eng.modulate_leverage_multiplier(1.35, di=2, reg_state="BULL_OFFENSE")
    assert 1.0 <= damped_hawkes < 1.35
    assert 1.0 <= damped_wass_tda < 1.35
    # Never alters <= 1.0x base_mult
    assert eng.modulate_leverage_multiplier(0.78, di=1, reg_state="CAUTIOUS") == 0.78

    # Live telemetry cycle with atomic JSON state persistence & same-day idempotency
    _, _, bars_by_sym = _make_synthetic_market(n_days=95, n_stocks=6, seed=99)
    state_file = tmp_path / "experimental_state.json"

    tel_1 = compute_live_telemetry(
        bars_by_sym,
        bench_symbol="QQQ",
        vix_level=16.5,
        vix_term_ratio=0.91,
        state_path=state_file,
    )
    assert state_file.exists()

    required_keys = {
        "experimental_mode",
        "generation",
        "total_culled",
        "total_graduated",
        "top_formula",
        "top_formula_ic",
        "csevo_weights",
        "adahedge_weights",
        "hawkes_eta",
        "wasserstein_sw2",
        "tda_h1_loop",
        "koopman_radius",
        "lw_shrinkage_delta",
        "top_lead_lag_pair",
    }
    assert required_keys.issubset(set(tel_1.keys()))
    # Must be strictly JSON-serializable without NaN/Inf
    dumped = json.dumps(tel_1, allow_nan=False)
    assert len(dumped) > 50
    assert tel_1["n_settled_faci"] > 0
    assert tel_1["n_settled_sym"] > 0

    # Calling again on the same trading day MUST be idempotent (no double-stepping!)
    tel_2 = compute_live_telemetry(
        bars_by_sym,
        bench_symbol="QQQ",
        vix_level=16.5,
        vix_term_ratio=0.91,
        state_path=state_file,
    )
    assert tel_2["n_settled_faci"] == tel_1["n_settled_faci"]
    assert tel_2["n_settled_sym"] == tel_1["n_settled_sym"]
    assert tel_2["generation"] == tel_1["generation"]
    assert tel_2["csevo_weights"] == tel_1["csevo_weights"]
    assert tel_2["adahedge_weights"] == tel_1["adahedge_weights"]


def test_kalman_scalar_vs_vectorized_parity_and_symevo_mdl_ortho_and_modes() -> None:
    # 1. Scalar vs vectorized Kalman numerical parity
    rng = np.random.default_rng(512)
    T, M = 60, 3
    rets = rng.normal(0.0008, 0.018, size=(T, M))
    q = rng.normal(0.0004, 0.011, size=T)
    active = np.ones((T, M), dtype=bool)
    vec = compute_rolling_kalman_kinematics(rets, q, active)
    for m in range(M):
        kf = RobustStudentTKalman4D()
        for t in range(T):
            step = kf.step(rets[t, m], q[t])
            assert step["snr_velocity"] == pytest.approx(vec["snr_velocity"][t, m], abs=1e-10)
            assert step["uncertainty"] == pytest.approx(vec["uncertainty"][t, m], abs=1e-10)
            assert step["accel"] == pytest.approx(vec["accel"][t, m], abs=1e-10)
            assert step["dynamic_beta"] == pytest.approx(vec["dynamic_beta"][t, m], abs=1e-10)

    # 2. SE-SymEvo MDL complexity penalty, orthogonality penalty & depth 2-3 invariant
    sym_eng = SelfEvolvingSymbolicEngine(population_size=10, seed=7)
    for org in sym_eng.organisms:
        assert 2 <= org.depth() <= 3
        assert org.fitness(corr_penalty=0.0) == pytest.approx(org.ema_ic - 0.004 * org.complexity(), abs=1e-12)

    # Duplicate signal organism must incur strict mutual-correlation orthogonality penalty
    simple_tree = {
        "op": "inter_prod",
        "left": {"op": "var", "name": "BaseScore", "sign": 1.0},
        "right": {"op": "var", "name": "KalmanSNR", "sign": 1.0},
    }
    e_ortho = SelfEvolvingSymbolicEngine(population_size=4, init_population=False, seed=9)
    o1 = e_ortho.add_organism(simple_tree, organism_id="elite_1")
    o2 = e_ortho.add_organism(simple_tree, organism_id="clone_2")
    o1.ema_ic = 0.25
    o2.ema_ic = 0.20
    e_ortho._last_cross_preds = {
        "elite_1": [1.0, 0.5, -0.5, -1.0, 0.2],
        "clone_2": [1.0, 0.5, -0.5, -1.0, 0.2],
    }
    e_ortho._update_orthogonality_penalties()
    assert o1.last_ortho_penalty == 0.0
    assert o2.last_ortho_penalty == pytest.approx(e_ortho.ortho_penalty_weight, abs=1e-9)

    # 3. All 4 ExperimentalV45Engine modes + invalid mode guard + round-trip
    with pytest.raises(ValueError):
        ExperimentalV45Engine(experimental_mode="invalid_mode")

    arrays, qqq_arr, _ = _make_synthetic_market(n_days=70, n_stocks=5, seed=31)
    fb = precompute_experimental_feature_bank(arrays, qqq_arr)
    reg = MarketRegime("BULL_OFFENSE", 450.0, 440.0, 420.0, 0.04, 0.12, 3, 0.33, "bull", sma200=400.0)
    snaps = {
        sym: _make_snapshot(sym, float(arrays[sym]["c"][60]), 70.0 + 4.0 * i, 0.03 + 0.01 * i, 0.2)
        for i, sym in enumerate(fb["symbols"])
    }
    for mode in ("off", "wdro", "sym_evo", "csevo"):
        eng_m = ExperimentalV45Engine(experimental_mode=mode, feature_bank=fb, seed=42)
        out = eng_m.score_and_allocate_step(step_t=60, snapshots=snaps, regime=reg, vol_size_mult=1.0, di=60)
        assert len(out["weights"]) == 3
        assert sum(out["weights"].values()) == pytest.approx(0.99, abs=1e-2)
        restored = ExperimentalV45Engine.from_dict(json.loads(json.dumps(eng_m.to_dict())), feature_bank=fb)
        assert restored.to_dict() == eng_m.to_dict()

