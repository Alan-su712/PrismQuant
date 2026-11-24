"""Unified Batch & Streaming Orchestrator for AI Quant V4.5 Experimental Suite.

Binds:
  - Group A (sibling modules from ``@neon-exp-geometry``, imported via
    ``try ... except ImportError`` with strictly causal built-in fallbacks):
      * ``rough_signature`` (Hermitian Lévy-Area lead-lag & Rough Hurst)
      * ``wasserstein_manifold`` (Sliced-Wasserstein regime fragility)
      * ``hawkes_contagion`` (Multi-kernel self-exciting Hawkes criticality)
      * ``tda_homology`` (Vietoris-Rips H0/H1 persistence instability)
  - Group B (Spectral Dynamics & Robust Optimization):
      * ``koopman_dmd`` (SVD Koopman spectral mode decomposition)
      * ``kalman_state_space`` (4D Joseph-form Student-t robust Kalman filter)
      * ``entropic_wdro`` (Ledoit-Wolf shrinkage + Entropic WDRO optimizer)
  - Group C (Proprietary Self-Evolving Engines):
      * ``conformal_eah`` (FACI-AdaHedge purged-embargo meta-learner)
      * ``self_evolving_sym`` (SE-SymEvo symbolic GP + Shadow Probationary Nursery)
      * ``csevo_meta_ledger`` (CSEvo counterfactual shadow-ledger meta-allocator)
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.experimental.conformal_eah import (
    DEFAULT_FACI_EXPERTS,
    FACIAdaHedgeEngine,
)
from quant_system.experimental.csevo_meta_ledger import (
    CounterfactualShadowLedgerAllocator,
)
from quant_system.experimental.entropic_wdro import (
    ledoit_wolf_shrinkage_corr,
    solve_entropic_wdro_weights,
)
from quant_system.experimental.kalman_state_space import (
    compute_rolling_kalman_kinematics,
)
from quant_system.experimental.koopman_dmd import (
    compute_rolling_koopman_modes,
)
from quant_system.experimental.self_evolving_sym import (
    SelfEvolvingSymbolicEngine,
)
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_BENCHMARK_SYMBOL,
    AlphaParams,
    MarketRegime,
    StockSnapshot,
    compute_normalized_slot_weights,
    compute_stock_snapshot,
    evaluate_market_regime,
)

# ---------------------------------------------------------------------------
# Group A Sibling Module Imports (auto-bind to @neon-exp-geometry when merged;
# clean, strictly causal deterministic fallbacks when running standalone).
# ---------------------------------------------------------------------------

_GEOMETRY_NATIVE_FLAGS: dict[str, bool] = {}

try:
    from quant_system.experimental.rough_signature import (
        compute_rolling_hermitian_impulse,
        compute_rolling_rough_hurst,
        estimate_rough_hurst,
        hermitian_lead_lag_step,
    )

    _GEOMETRY_NATIVE_FLAGS["rough_signature"] = True
except ImportError:
    _GEOMETRY_NATIVE_FLAGS["rough_signature"] = False

    def hermitian_lead_lag_step(window_returns: np.ndarray) -> dict:
        R = np.asarray(window_returns, dtype=np.float64)
        W, k = R.shape
        if W < 6 or k < 2:
            return {
                "impulse": np.zeros(k, dtype=np.float64),
                "levy_area": np.zeros((k, k), dtype=np.float64),
                "phases": np.zeros(k, dtype=np.float64),
                "amplitudes": np.zeros(k, dtype=np.float64),
                "top_eigenvalue": 0.0,
                "top_leader_idx": 0,
                "top_follower_idx": 0,
            }
        Rc = np.where(np.isfinite(R), R, 0.0)
        std = np.std(Rc, axis=0)
        Z = np.where(std[None, :] > 1e-10, (Rc - np.mean(Rc, axis=0, keepdims=True)) / np.maximum(std[None, :], 1e-10), 0.0)
        X = np.cumsum(Z, axis=0)
        X_prev = np.vstack([np.zeros((1, k)), X[:-1]])
        A = (X_prev.T @ Z - Z.T @ X_prev) / (2.0 * float(W))
        H = 1j * A
        evals, evecs = np.linalg.eigh(H)
        psi = evecs[:, -1]
        amp = np.abs(psi)
        phase = np.angle(psi)
        spec_edge = np.maximum(0.0, A) * np.outer(amp, amp)
        rec_move = np.mean(Z[-3:], axis=0)
        impulse = np.clip((spec_edge.T @ rec_move) / (np.sum(spec_edge, axis=0) + 1e-4) - 0.25 * rec_move, -3.0, 3.0)
        return {
            "impulse": impulse.astype(np.float64),
            "levy_area": A.astype(np.float64),
            "phases": phase.astype(np.float64),
            "amplitudes": amp.astype(np.float64),
            "top_eigenvalue": float(evals[-1]),
            "top_leader_idx": int(np.argmax(np.sum(np.maximum(0.0, A), axis=1))),
            "top_follower_idx": int(np.argmax(impulse)),
        }

    def compute_rolling_hermitian_impulse(
        ret_mat: np.ndarray,
        active_mat: np.ndarray,
        window: int = 20,
    ) -> dict:
        rets = np.asarray(ret_mat, dtype=np.float64)
        active = np.asarray(active_mat, dtype=bool)
        T, M = rets.shape
        impulse = np.zeros((T, M), dtype=np.float64)
        coherence = np.zeros(T, dtype=np.float64)
        top_pairs: list[tuple[int, int, float] | None] = [None] * T
        win = max(6, int(window))
        for t in range(win - 1, T):
            idx = np.where(np.all(active[t - win + 1 : t + 1], axis=0))[0]
            if len(idx) < 2:
                continue
            step_res = hermitian_lead_lag_step(rets[t - win + 1 : t + 1, idx])
            impulse[t, idx] = step_res["impulse"]
            coherence[t] = float(step_res["top_eigenvalue"])
            li = int(idx[step_res["top_leader_idx"]])
            fi = int(idx[step_res["top_follower_idx"]])
            strength = float(step_res["levy_area"][step_res["top_leader_idx"], step_res["top_follower_idx"]])
            top_pairs[t] = (li, fi, strength)
        return {"impulse": impulse, "spectral_coherence": coherence, "top_pairs": top_pairs}

    def estimate_rough_hurst(log_returns: np.ndarray) -> tuple[float, float]:
        r = np.asarray(log_returns, dtype=np.float64)
        r = r[np.isfinite(r)]
        if len(r) < 16:
            return 0.50, 0.0
        vol = np.maximum(np.abs(r), 1e-4)
        lv = np.log(vol)
        taus = np.array([1.0, 2.0, 4.0], dtype=np.float64)
        m1 = np.array([float(np.mean(np.abs(lv[int(tau) :] - lv[: -int(tau)]))) for tau in taus])
        m2 = np.array([float(np.mean((lv[int(tau) :] - lv[: -int(tau)]) ** 2)) for tau in taus])
        if np.any(m1 <= 1e-12) or np.any(m2 <= 1e-12):
            return 0.50, 0.0
        lt = np.log(taus)
        slope1 = float(np.polyfit(lt, np.log(m1), 1)[0])
        slope2 = float(np.polyfit(lt, np.log(m2), 1)[0])
        hurst = float(np.clip(slope1, 0.05, 0.95))
        intermittency = float(np.clip(2.0 * slope1 - slope2, 0.0, 1.0))
        return hurst, intermittency

    def compute_rolling_rough_hurst(
        ret_mat: np.ndarray,
        active_mat: np.ndarray,
    ) -> dict[str, np.ndarray]:
        rets = np.asarray(ret_mat, dtype=np.float64)
        active = np.asarray(active_mat, dtype=bool)
        T, M = rets.shape
        hurst = np.full((T, M), 0.50, dtype=np.float64)
        inter = np.zeros((T, M), dtype=np.float64)
        win = 32
        for t in range(win - 1, T):
            for m in range(M):
                if not active[t, m]:
                    continue
                sub = rets[t - win + 1 : t + 1, m]
                act_sub = active[t - win + 1 : t + 1, m]
                if int(np.sum(act_sub)) >= 16:
                    h, it = estimate_rough_hurst(sub[act_sub])
                    hurst[t, m] = h
                    inter[t, m] = it
        return {"hurst": hurst, "intermittency": inter}


try:
    from quant_system.experimental.wasserstein_manifold import (
        compute_rolling_wasserstein_regime,
        sliced_wasserstein_2,
    )

    _GEOMETRY_NATIVE_FLAGS["wasserstein_manifold"] = True
except ImportError:
    _GEOMETRY_NATIVE_FLAGS["wasserstein_manifold"] = False

    def sliced_wasserstein_2(X: np.ndarray, Y: np.ndarray, n_proj: int = 16) -> float:
        Xa = np.asarray(X, dtype=np.float64)
        Ya = np.asarray(Y, dtype=np.float64)
        if Xa.ndim == 1:
            Xa = Xa[:, None]
        if Ya.ndim == 1:
            Ya = Ya[:, None]
        if len(Xa) < 2 or len(Ya) < 2 or Xa.shape[1] != Ya.shape[1]:
            return 0.0
        d = Xa.shape[1]
        qs = np.linspace(0.05, 0.95, 17)
        acc = 0.0
        phi = (1.0 + math.sqrt(5.0)) / 2.0
        for p in range(max(1, int(n_proj))):
            vec = np.array([math.cos(2.0 * math.pi * ((p + 1) * (j + 1) * phi % 1.0)) for j in range(d)], dtype=np.float64)
            nrm = float(np.linalg.norm(vec))
            if nrm <= 1e-12:
                vec = np.eye(1, d, p % d).ravel()
            else:
                vec /= nrm
            ux = np.quantile(Xa @ vec, qs)
            uy = np.quantile(Ya @ vec, qs)
            acc += float(np.mean((ux - uy) ** 2))
        return float(math.sqrt(acc / float(max(1, int(n_proj)))))

    def compute_rolling_wasserstein_regime(
        q_ret: np.ndarray,
        ret_mat: np.ndarray,
        active_mat: np.ndarray,
        vix_term_ratio: np.ndarray | None = None,
    ) -> dict[str, np.ndarray]:
        q = np.asarray(q_ret, dtype=np.float64)
        rets = np.asarray(ret_mat, dtype=np.float64)
        active = np.asarray(active_mat, dtype=bool)
        T = len(q)
        sw2 = np.zeros(T, dtype=np.float64)
        fragility = np.zeros(T, dtype=np.float64)
        vel = np.zeros(T, dtype=np.float64)
        vr = np.full(T, 0.92, dtype=np.float64) if vix_term_ratio is None else np.asarray(vix_term_ratio, dtype=np.float64)

        feats = np.zeros((T, 4), dtype=np.float64)
        for t in range(T):
            q_val = float(q[t]) if math.isfinite(float(q[t])) else 0.0
            q_win = q[max(0, t - 14) : t + 1]
            rvol = float(np.std(q_win)) if len(q_win) >= 3 else 0.01
            act_r = rets[t, active[t]] if (rets.ndim == 2 and rets.shape[1] > 0) else np.zeros(0)
            disp = float(np.std(act_r)) if len(act_r) >= 2 else 0.01
            v_val = float(vr[t]) if (t < len(vr) and math.isfinite(float(vr[t]))) else 0.92
            feats[t] = [q_val * 50.0, rvol * 50.0, disp * 40.0, (v_val - 0.92) * 8.0]

        for t in range(60, T):
            cur = feats[t - 14 : t + 1]
            ref = feats[t - 59 : t - 14]
            d = sliced_wasserstein_2(cur, ref, n_proj=12)
            sw2[t] = d
            down_shift = float(np.mean(cur[:, 0]) < np.mean(ref[:, 0]))
            weight = 1.0 if down_shift else 0.35
            fragility[t] = d * weight
            vel[t] = sw2[t] - sw2[t - 1]
        return {"sw2_distance": sw2, "fragility": fragility, "geodesic_velocity": vel}


try:
    from quant_system.experimental.hawkes_contagion import (
        HawkesContagionFilter,
        compute_rolling_hawkes_criticality,
    )

    _GEOMETRY_NATIVE_FLAGS["hawkes_contagion"] = True
except ImportError:
    _GEOMETRY_NATIVE_FLAGS["hawkes_contagion"] = False

    class HawkesContagionFilter:  # type: ignore[no-redef]
        def __init__(self, betas: tuple[float, ...] = (0.40, 0.12, 0.04)) -> None:
            self.betas = tuple(float(b) for b in betas)
            self.mu0 = 0.08
            self.alphas = np.array([0.10, 0.08, 0.05], dtype=np.float64)[: len(self.betas)]
            self.R = np.zeros(len(self.betas), dtype=np.float64)
            self._shocks: list[float] = []

        def step(self, shock_val: float) -> dict[str, float]:
            s = max(0.0, float(shock_val) if math.isfinite(float(shock_val)) else 0.0)
            self.R = np.array([math.exp(-b) * r + s for b, r in zip(self.betas, self.R)], dtype=np.float64)
            self._shocks.append(s)
            if len(self._shocks) > 60:
                self._shocks = self._shocks[-60:]
            recent = float(np.mean(self._shocks[-10:])) if self._shocks else 0.0
            eta = float(np.clip(0.18 + 0.55 * math.tanh(0.8 * recent + 0.15 * float(np.sum(self.R))), 0.0, 0.96))
            intensity = float(self.mu0 + eta * float(np.mean(self.R)))
            susc = float(1.0 / max(1.0 - eta, 0.04))
            return {"branching_eta": eta, "intensity": intensity, "susceptibility": susc}

    def compute_rolling_hawkes_criticality(
        ret_mat: np.ndarray,
        vol_shock_mat: np.ndarray,
        active_mat: np.ndarray,
    ) -> dict[str, np.ndarray]:
        rets = np.asarray(ret_mat, dtype=np.float64)
        vsh = np.asarray(vol_shock_mat, dtype=np.float64)
        active = np.asarray(active_mat, dtype=bool)
        T, M = rets.shape
        eta = np.zeros(T, dtype=np.float64)
        inten = np.zeros(T, dtype=np.float64)
        susc = np.ones(T, dtype=np.float64)
        flt = HawkesContagionFilter()
        for t in range(T):
            act = active[t]
            if not np.any(act):
                res = flt.step(0.0)
            else:
                r = np.where(np.isfinite(rets[t, act]), rets[t, act], 0.0)
                v = np.where(np.isfinite(vsh[t, act]), vsh[t, act], 1.0)
                down_shock = float(np.mean((r < -0.025) * np.clip(v, 0.5, 3.0)))
                res = flt.step(down_shock * 3.0)
            eta[t] = res["branching_eta"]
            inten[t] = res["intensity"]
            susc[t] = res["susceptibility"]
        return {"branching_eta": eta, "intensity": inten, "susceptibility": susc}


try:
    from quant_system.experimental.tda_homology import (
        compute_rolling_tda_instability,
        vietoris_rips_h0_h1_persistence,
    )

    _GEOMETRY_NATIVE_FLAGS["tda_homology"] = True
except ImportError:
    _GEOMETRY_NATIVE_FLAGS["tda_homology"] = False

    def vietoris_rips_h0_h1_persistence(
        point_cloud: np.ndarray,
        max_edge_quantile: float = 0.65,
    ) -> dict:
        pts = np.asarray(point_cloud, dtype=np.float64)
        if pts.ndim != 2 or len(pts) < 3:
            return {"h0_l2_norm": 0.0, "h1_l2_norm": 0.0, "persistent_entropy": 0.0, "instability": 0.0}
        diff = pts[:, None, :] - pts[None, :, :]
        dist = np.sqrt(np.sum(diff * diff, axis=-1))
        n = len(pts)
        # Prim's MST for exact H0 persistence
        in_tree = np.zeros(n, dtype=bool)
        in_tree[0] = True
        min_edge = dist[0].copy()
        mst_edges: list[float] = []
        for _ in range(n - 1):
            cand = np.where(~in_tree, min_edge, np.inf)
            nxt = int(np.argmin(cand))
            w = float(cand[nxt])
            in_tree[nxt] = True
            if math.isfinite(w):
                mst_edges.append(w)
            min_edge = np.minimum(min_edge, dist[nxt])
        arr = np.asarray(mst_edges, dtype=np.float64)
        h0 = float(np.linalg.norm(arr)) if len(arr) else 0.0
        tot = float(np.sum(arr))
        if tot > 1e-12:
            p = arr / tot
            p = p[p > 1e-12]
            ent = float(-np.sum(p * np.log(p)))
        else:
            ent = 0.0
        return {"h0_l2_norm": h0, "h1_l2_norm": 0.0, "persistent_entropy": ent, "instability": h0}

    def compute_rolling_tda_instability(
        q_ret: np.ndarray,
        ret_mat: np.ndarray,
        active_mat: np.ndarray,
        window: int = 16,
    ) -> dict[str, np.ndarray]:
        q = np.asarray(q_ret, dtype=np.float64)
        rets = np.asarray(ret_mat, dtype=np.float64)
        active = np.asarray(active_mat, dtype=bool)
        T = len(q)
        instab = np.zeros(T, dtype=np.float64)
        h0 = np.zeros(T, dtype=np.float64)
        h1 = np.zeros(T, dtype=np.float64)
        pent = np.zeros(T, dtype=np.float64)
        win = max(6, int(window))
        pts_all = np.zeros((T, 3), dtype=np.float64)
        for t in range(T):
            qv = float(q[t]) if math.isfinite(float(q[t])) else 0.0
            act_r = rets[t, active[t]] if (rets.ndim == 2 and rets.shape[1] > 0) else np.zeros(0)
            mean_r = float(np.mean(act_r)) if len(act_r) else 0.0
            disp_r = float(np.std(act_r)) if len(act_r) >= 2 else 0.0
            pts_all[t] = [qv * 40.0, mean_r * 40.0, disp_r * 40.0]
            if t >= win - 1:
                res = vietoris_rips_h0_h1_persistence(pts_all[t - win + 1 : t + 1])
                instab[t] = res["instability"]
                h0[t] = res["h0_l2_norm"]
                h1[t] = res["h1_l2_norm"]
                pent[t] = res["persistent_entropy"]
        return {"instability": instab, "h0_norm": h0, "h1_loop_norm": h1, "persistent_entropy": pent}


# ---------------------------------------------------------------------------
# Feature Bank Precomputation (Strictly Causal Vectorized Batch Engine)
# ---------------------------------------------------------------------------

VALID_EXPERIMENTAL_MODES: tuple[str, ...] = ("off", "wdro", "sym_evo", "csevo")


def _clip_scalar(val: float, lo: float, hi: float) -> float:
    return lo if val < lo else (hi if val > hi else val)


def _project_bounded_simplex_kl_fast(
    log_u: list[float],
    budget: float,
    min_w: float,
    max_w: float,
) -> list[float]:
    """Exact water-filling KL projection onto bounded simplex (O(N^2), machine-precision)."""
    n = len(log_u)
    if n == 0 or budget <= 1e-12:
        return [0.0] * n
    if n == 1:
        return [_clip_scalar(budget, min_w, max_w)]
    if abs(budget - n * min_w) <= 1e-12:
        return [min_w] * n
    if abs(budget - n * max_w) <= 1e-12:
        return [max_w] * n

    m_lu = max(log_u)
    u = [math.exp(x - m_lu) if (x - m_lu) > -700.0 else 0.0 for x in log_u]
    state = [0] * n  # 0=free, -1=clamped min_w, +1=clamped max_w
    rem_b = budget

    for _ in range(n + 2):
        sum_u = 0.0
        for i in range(n):
            if state[i] == 0:
                sum_u += u[i]
        if sum_u <= 1e-300:
            free_cnt = sum(1 for s in state if s == 0)
            fill = _clip_scalar(rem_b / free_cnt, min_w, max_w) if free_cnt else 0.0
            return [min_w if state[i] == -1 else (max_w if state[i] == 1 else fill) for i in range(n)]

        c = rem_b / sum_u
        w_try = [min_w if state[i] == -1 else (max_w if state[i] == 1 else c * u[i]) for i in range(n)]
        lo_viols = [i for i in range(n) if state[i] == 0 and w_try[i] < min_w - 1e-14]
        hi_viols = [i for i in range(n) if state[i] == 0 and w_try[i] > max_w + 1e-14]
        if not lo_viols and not hi_viols:
            return [_clip_scalar(v, min_w, max_w) for v in w_try]

        tot_clip = 0.0
        for i in range(n):
            tot_clip += _clip_scalar(w_try[i], min_w, max_w)
        if tot_clip > budget:
            if lo_viols:
                for i in lo_viols:
                    state[i] = -1
                    rem_b -= min_w
            else:
                for i in hi_viols:
                    state[i] = 1
                    rem_b -= max_w
        else:
            if hi_viols:
                for i in hi_viols:
                    state[i] = 1
                    rem_b -= max_w
            else:
                for i in lo_viols:
                    state[i] = -1
                    rem_b -= min_w

    return [min_w if state[i] == -1 else (max_w if state[i] == 1 else _clip_scalar(rem_b, min_w, max_w)) for i in range(n)]


def _solve_entropic_wdro_fast(
    scores: np.ndarray,
    lcb_edges: np.ndarray,
    corr_mat: np.ndarray,
    vols: np.ndarray,
    *,
    budget: float,
    min_weight: float,
    max_weight: float,
    wasserstein_ambiguity: float = 1.0,
    score_power: float = 2.0,
    max_iter: int = 50,
) -> np.ndarray:
    """Mathematically equivalent fast Entropic-WDRO mirror-descent solver for small N <= 8."""
    n = len(scores)
    if n == 0 or budget <= 1e-12:
        return np.zeros(n, dtype=np.float64)
    if n > 8:
        return solve_entropic_wdro_weights(
            scores,
            lcb_edges,
            corr_mat,
            vols,
            budget=budget,
            min_weight=min_weight,
            max_weight=max_weight,
            wasserstein_ambiguity=wasserstein_ambiguity,
            score_power=score_power,
            max_iter=max_iter,
        )

    B = float(budget)
    eff_min = min(float(min_weight), B / n)
    eff_max = max(float(max_weight), B / n)
    if eff_min > eff_max:
        eff_min = eff_max = B / n
    if n == 1:
        return np.array([float(min(eff_max, max(eff_min, B)))], dtype=np.float64)

    sc = [float(x) if math.isfinite(float(x)) else 50.0 for x in scores]
    lcb = [min(3.0, max(-3.0, float(x))) if math.isfinite(float(x)) else 0.0 for x in lcb_edges]
    ev = [
        min(1.50, max(0.15, float(x))) if (math.isfinite(float(x)) and float(x) > 0.0) else 0.35
        for x in vols
    ]

    C = np.where(np.isfinite(corr_mat), corr_mat, 0.0).astype(np.float64)
    C = 0.5 * (C + C.T)
    C = np.clip(C, -1.0, 1.0)
    np.fill_diagonal(C, 1.0)
    evals, evecs = np.linalg.eigh(C)
    if float(evals[0]) < 1e-6:
        C = (evecs * np.maximum(evals, 1e-6)[None, :]) @ evecs.T
        C = 0.5 * (C + C.T)

    Sig = [[ev[i] * ev[j] * float(C[i, j]) for j in range(n)] for i in range(n)]
    red = [sum((max(0.0, float(C[i, j])) ** 2) for j in range(n) if j != i) for i in range(n)]

    amb = max(0.0, float(wasserstein_ambiguity))
    sp = float(score_power)
    log_prior_raw = [
        math.log(max((max(1.0, sc[i] - 35.0) ** sp) / (1.0 + 1.25 * amb * red[i]), 1e-12))
        for i in range(n)
    ]
    w_prior = _project_bounded_simplex_kl_fast(log_prior_raw, B, eff_min, eff_max)
    log_wp = [math.log(max(x, 1e-12)) for x in w_prior]

    mu_lcb = [max(0.0, sc[i] - 35.0) / 50.0 + 0.30 * lcb[i] for i in range(n)]
    lambda_cov = 2.8 * (0.4 + 0.6 * amb)
    rho_w = 0.08 * amb
    rho_crowd = 0.65 * amb
    tau_inv = 0.28

    def _obj(wv: list[float]) -> float:
        dot_m = 0.0
        quad = 0.0
        n2 = 0.0
        cr = 0.0
        kl = 0.0
        for i in range(n):
            wi = wv[i]
            dot_m += mu_lcb[i] * wi
            n2 += wi * wi
            cr += red[i] * wi * wi
            ws = wi if wi > 1e-12 else 1e-12
            kl += ws * (math.log(ws) - log_wp[i])
            srow = Sig[i]
            q_i = 0.0
            for j in range(n):
                q_i += srow[j] * wv[j]
            quad += wi * q_i
        return dot_m - 0.5 * lambda_cov * quad - rho_w * math.sqrt(n2 + 1e-16) - 0.5 * rho_crowd * cr - tau_inv * kl

    w = list(w_prior)
    cur_obj = _obj(w)
    for _ in range(max_iter):
        n2 = sum(wi * wi for wi in w)
        l2 = max(math.sqrt(n2), 1e-8)
        log_w: list[float] = []
        grad: list[float] = []
        for i in range(n):
            wi = w[i]
            ws = wi if wi > 1e-12 else 1e-12
            lw = math.log(ws)
            log_w.append(lw)
            sw_i = sum(Sig[i][j] * w[j] for j in range(n))
            g = (
                mu_lcb[i]
                - lambda_cov * sw_i
                - rho_w * (wi / l2)
                - rho_crowd * red[i] * wi
                - tau_inv * (lw - log_wp[i] + 1.0)
            )
            grad.append(50.0 if g > 50.0 else (-50.0 if g < -50.0 else g))

        step = 0.65
        accepted = False
        for _bt in range(12):
            lu = [log_w[i] + step * grad[i] for i in range(n)]
            wc = _project_bounded_simplex_kl_fast(lu, B, eff_min, eff_max)
            co = _obj(wc)
            if co >= cur_obj - 1e-12:
                dl1 = sum(abs(wc[i] - w[i]) for i in range(n))
                w = wc
                cur_obj = co
                accepted = True
                if dl1 < 1e-7:
                    return np.asarray(w, dtype=np.float64)
                break
            step *= 0.5
        if not accepted:
            break
    return np.asarray(w, dtype=np.float64)


def _date_key(d: Any) -> str:
    return d.isoformat() if hasattr(d, "isoformat") else str(d)


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix="expv45-",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp = Path(fh.name)
            fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    except OSError:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def _bars_to_simple_array(bars: Sequence[Bar]) -> dict:
    """Convert raw daily Bar sequence into causal array dict matching backtest schema."""
    valid = [b for b in bars if b.close > 0 and b.high >= b.low > 0]
    dates = [b.timestamp.astimezone(ET).date() for b in valid]
    d2i = {d: i for i, d in enumerate(dates)}
    c = np.asarray([float(b.close) for b in valid], dtype=np.float64)
    v = np.asarray([max(0.0, float(b.volume)) for b in valid], dtype=np.float64)
    n = len(valid)
    avgv20 = np.full(n, np.nan, dtype=np.float64)
    if n >= 20:
        avgv20[19:] = np.lib.stride_tricks.sliding_window_view(v, 20).mean(axis=1)
    return {"n": n, "dates": dates, "d2i": d2i, "c": c, "v": v, "avgv20": avgv20}


def precompute_experimental_feature_bank(
    arrays_by_sym: Mapping[str, dict],
    qqq_arr: dict,
    cboe_hist: Mapping[str, Mapping[str, float]] | None = None,
) -> dict:
    """Strictly causal precomputation of Group A + Group B experimental features.

    Aligns all symbols onto ``qqq_arr["dates"]`` and computes Hermitian lead-lag,
    Rough Hurst, Sliced-Wasserstein fragility, Hawkes contagion criticality,
    TDA persistence instability, Koopman DMD spectral modes, and 4D Robust
    Student-t Kalman kinematics.
    """
    all_dates: list = list(qqq_arr.get("dates") or [])
    T = len(all_dates)
    syms = sorted(s for s in arrays_by_sym.keys() if s != ALPHA_BENCHMARK_SYMBOL)
    M = len(syms)
    sym_to_idx = {s: i for i, s in enumerate(syms)}

    q_close = np.asarray(qqq_arr.get("c", np.ones(T)), dtype=np.float64)
    q_ret = np.zeros(T, dtype=np.float64)
    if T >= 2:
        prev_q = np.maximum(q_close[:-1], 1e-12)
        q_ret[1:] = np.where(np.isfinite(q_close[1:] / prev_q - 1.0), q_close[1:] / prev_q - 1.0, 0.0)

    # Strictly causal VIX / VIX3M term ratio forward-fill
    v_raw = (cboe_hist or {}).get("vix") or {}
    v3_raw = (cboe_hist or {}).get("vix3m") or {}
    vix_term_ratio = np.full(T, 0.92, dtype=np.float64)
    lv: float | None = None
    lv3: float | None = None
    for t, d in enumerate(all_dates):
        ds = _date_key(d)
        if ds in v_raw and math.isfinite(float(v_raw[ds])):
            lv = float(v_raw[ds])
        if ds in v3_raw and math.isfinite(float(v3_raw[ds])):
            lv3 = float(v3_raw[ds])
        if lv is not None and lv3 is not None and lv3 > 5.0:
            vix_term_ratio[t] = float(lv / lv3)
        else:
            vix_term_ratio[t] = 0.92

    ret_mat = np.zeros((T, M), dtype=np.float64)
    vol_shock_mat = np.ones((T, M), dtype=np.float64)
    close_mat = np.full((T, M), np.nan, dtype=np.float64)
    active_mat = np.zeros((T, M), dtype=bool)

    for m, sym in enumerate(syms):
        arr = arrays_by_sym[sym]
        c = np.asarray(arr["c"], dtype=np.float64)
        v = np.asarray(arr.get("v", np.ones(len(c))), dtype=np.float64)
        avgv20 = arr.get("avgv20")
        d2i = arr.get("d2i")
        if d2i is None:
            d2i = {d: i for i, d in enumerate(arr["dates"])}
        for t, d in enumerate(all_dates):
            bi = d2i.get(d)
            if bi is None or bi < 0 or bi >= len(c):
                continue
            px = float(c[bi])
            if not (math.isfinite(px) and px > 0.0):
                continue
            close_mat[t, m] = px
            active_mat[t, m] = True
            if bi >= 1 and c[bi - 1] > 0.0 and math.isfinite(float(c[bi - 1])):
                ret_mat[t, m] = px / float(c[bi - 1]) - 1.0
            if avgv20 is not None and bi < len(avgv20):
                av = float(avgv20[bi])
                if math.isfinite(av) and av > 1.0:
                    vol_shock_mat[t, m] = float(np.clip(float(v[bi]) / av, 0.0, 10.0))

    # Group A rolling computations (strictly causal)
    herm = compute_rolling_hermitian_impulse(ret_mat, active_mat, window=20)
    rough = compute_rolling_rough_hurst(ret_mat, active_mat)
    wass = compute_rolling_wasserstein_regime(q_ret, ret_mat, active_mat, vix_term_ratio=vix_term_ratio)
    hawkes = compute_rolling_hawkes_criticality(ret_mat, vol_shock_mat, active_mat)
    tda = compute_rolling_tda_instability(q_ret, ret_mat, active_mat, window=16)

    # Group B rolling computations (strictly causal)
    koop = compute_rolling_koopman_modes(ret_mat, active_mat, window=28, rank_r=3)
    kalm = compute_rolling_kalman_kinematics(ret_mat, q_ret, active_mat)

    # Causal baseline normalization for TDA instability ratio
    tda_instab = np.asarray(tda["instability"], dtype=np.float64)
    tda_ratio = np.ones(T, dtype=np.float64)
    ema_tda = 0.0
    n_pos_tda = 0
    for t in range(T):
        val = float(tda_instab[t]) if math.isfinite(float(tda_instab[t])) else 0.0
        if val > 1e-8:
            if n_pos_tda == 0:
                ema_tda = val
            else:
                tda_ratio[t] = float(np.clip(val / max(ema_tda, 1e-6), 0.0, 10.0))
                ema_tda = 0.96 * ema_tda + 0.04 * val
            n_pos_tda += 1

    return {
        "symbols": syms,
        "sym_to_idx": sym_to_idx,
        "dates": all_dates,
        "T": T,
        "M": M,
        "ret_mat": ret_mat,
        "vol_shock_mat": vol_shock_mat,
        "close_mat": close_mat,
        "active_mat": active_mat,
        "q_ret": q_ret,
        "vix_term_ratio": vix_term_ratio,
        # Group A
        "hermitian_impulse": np.asarray(herm["impulse"], dtype=np.float64),
        "spectral_coherence": np.asarray(herm["spectral_coherence"], dtype=np.float64),
        "top_pairs": list(herm["top_pairs"]),
        "rough_hurst": np.asarray(rough["hurst"], dtype=np.float64),
        "rough_intermittency": np.asarray(rough["intermittency"], dtype=np.float64),
        "wasserstein_sw2": np.asarray(wass["sw2_distance"], dtype=np.float64),
        "wasserstein_fragility": np.asarray(wass["fragility"], dtype=np.float64),
        "wasserstein_velocity": np.asarray(wass["geodesic_velocity"], dtype=np.float64),
        "hawkes_eta": np.asarray(hawkes["branching_eta"], dtype=np.float64),
        "hawkes_intensity": np.asarray(hawkes["intensity"], dtype=np.float64),
        "hawkes_susceptibility": np.asarray(hawkes["susceptibility"], dtype=np.float64),
        "tda_instability": tda_instab,
        "tda_instability_ratio": tda_ratio,
        "tda_h0_norm": np.asarray(tda["h0_norm"], dtype=np.float64),
        "tda_h1_loop_norm": np.asarray(tda["h1_loop_norm"], dtype=np.float64),
        "tda_persistent_entropy": np.asarray(tda["persistent_entropy"], dtype=np.float64),
        # Group B
        "koopman_mode": np.asarray(koop["mode_signal"], dtype=np.float64),
        "koopman_radius": np.asarray(koop["spectral_radius"], dtype=np.float64),
        "kalman_snr": np.asarray(kalm["snr_velocity"], dtype=np.float64),
        "kalman_uncertainty": np.asarray(kalm["uncertainty"], dtype=np.float64),
        "kalman_accel": np.asarray(kalm["accel"], dtype=np.float64),
        "kalman_beta": np.asarray(kalm["dynamic_beta"], dtype=np.float64),
        # Metadata
        "geometry_native": dict(_GEOMETRY_NATIVE_FLAGS),
    }


# ---------------------------------------------------------------------------
# Unified Controller: ExperimentalV45Engine
# ---------------------------------------------------------------------------


class ExperimentalV45Engine:
    """Unified V4.5 Experimental & Self-Evolving Controller.

    Supports ``experimental_mode in ("off", "wdro", "sym_evo", "csevo")``.
    """

    def __init__(
        self,
        *,
        experimental_mode: str = "csevo",
        feature_bank: dict | None = None,
        horizon_bars: int = 5,
        seed: int = 42,
        cost_bps: float = 10.0,
        margin_rate_ann: float = 0.065,
        corr_window: int = 40,
        signal_cache: dict[str, Any] | None = None,
    ) -> None:
        if experimental_mode not in VALID_EXPERIMENTAL_MODES:
            raise ValueError(
                f"Invalid experimental_mode={experimental_mode!r}; expected one of {VALID_EXPERIMENTAL_MODES}"
            )
        self.experimental_mode: str = str(experimental_mode)
        self.feature_bank: dict | None = feature_bank
        self.horizon_bars: int = max(1, int(horizon_bars))
        self.seed: int = int(seed)
        self.cost_bps: float = float(cost_bps)
        self.margin_rate_ann: float = float(margin_rate_ann)
        self.corr_window: int = max(10, int(corr_window))
        self._signal_cache: dict[str, Any] | None = signal_cache
        self._replayed_from_cache: bool = False

        self.faci = FACIAdaHedgeEngine(
            expert_names=DEFAULT_FACI_EXPERTS,
            horizon_bars=self.horizon_bars,
            anchor_weight=0.58,
        )
        self.sym_evo = SelfEvolvingSymbolicEngine(
            horizon_bars=self.horizon_bars,
            seed=self.seed,
        )
        self.csevo = CounterfactualShadowLedgerAllocator(
            cost_bps=self.cost_bps,
            margin_rate_ann=self.margin_rate_ann,
        )

        self.last_lw_delta: float = 0.25
        self.last_processed_date: str | None = None
        self.live_step_counter: int = 0
        self.last_telemetry: dict[str, Any] = {}
        self._last_lcb_by_sym: dict[str, float] = {}

    def attach_feature_bank(self, feature_bank: dict | None) -> None:
        self.feature_bank = feature_bank

    def modulate_leverage_multiplier(
        self,
        base_mult: float,
        *,
        di: int,
        reg_state: str,
    ) -> float:
        """Smoothly damp >1.0x leverage under Hawkes / Wasserstein / TDA tail stress.

        Thresholds:
          - ``hawkes_eta > 0.52``
          - ``wasserstein_fragility > 1.80``
          - ``tda_instability_ratio > 1.45``
        """
        mult = float(base_mult)
        if self.experimental_mode == "off" or mult <= 1.0 or self.feature_bank is None:
            return round(mult, 4)

        fb = self.feature_bank
        T = int(fb.get("T", 0))
        if T <= 0 or di < 0 or di >= T:
            return round(mult, 4)

        eta = float(fb["hawkes_eta"][di]) if "hawkes_eta" in fb else 0.0
        frag = float(fb["wasserstein_fragility"][di]) if "wasserstein_fragility" in fb else 0.0
        tda_ratio = float(fb["tda_instability_ratio"][di]) if "tda_instability_ratio" in fb else 1.0

        s_hawkes = max(0.0, (eta - 0.52) / 0.28)
        s_wass = max(0.0, (frag - 1.80) / 1.40)
        s_tda = max(0.0, (tda_ratio - 1.45) / 1.15)
        raw_stress = s_hawkes + s_wass + s_tda
        if raw_stress <= 1e-12:
            return round(mult, 4)

        # Smooth exponential damping of excess leverage above 1.0x
        damp_frac = 1.0 - math.exp(-1.15 * raw_stress)
        if reg_state != "BULL_OFFENSE":
            damp_frac = min(1.0, damp_frac * 1.25)
        eff_mult = 1.0 + (mult - 1.0) * max(0.0, 1.0 - damp_frac)
        return round(float(np.clip(eff_mult, 1.0, mult)), 4)

    def _extract_basis_features(
        self,
        snapshots: Mapping[str, StockSnapshot],
        di: int,
    ) -> dict[str, dict[str, float]]:
        fb = self.feature_bank
        sym_to_idx = fb["sym_to_idx"] if fb is not None else {}
        T = int(fb["T"]) if fb is not None else 0
        valid_di = fb is not None and (0 <= di < T)

        features_by_sym: dict[str, dict[str, float]] = {}
        herm_arr = fb["hermitian_impulse"] if valid_di else None
        kalm_arr = fb["kalman_snr"] if valid_di else None
        hurst_arr = fb["rough_hurst"] if valid_di else None
        koop_arr = fb["koopman_mode"] if valid_di else None
        for sym in sorted(snapshots.keys()):
            snap = snapshots[sym]
            base_z = _clip_scalar((float(snap.score) - 50.0) / 20.0, -3.0, 3.0)
            rs20 = float(snap.rs20)
            z20 = float(snap.z20)
            rel_mom = _clip_scalar(rs20 * 8.0 + float(snap.rs63) * 4.0, -3.0, 3.0)
            mean_rev = _clip_scalar(-z20, -3.0, 3.0)

            herm_val = 0.0
            kalm_val = 0.0
            hurst_val = 0.50
            koop_val = 0.0
            if valid_di and sym in sym_to_idx:
                m = sym_to_idx[sym]
                herm_val = float(herm_arr[di, m])  # type: ignore[index]
                kalm_val = float(kalm_arr[di, m])  # type: ignore[index]
                hurst_val = float(hurst_arr[di, m])  # type: ignore[index]
                koop_val = float(koop_arr[di, m])  # type: ignore[index]

            # Hurst alignment: persistent H>0.5 rewards trend RS; rough H<0.5 rewards dip reversal
            hurst_align = _clip_scalar(
                (hurst_val - 0.50) * 4.0 * math.tanh(rs20 * 10.0)
                + (0.50 - hurst_val) * 2.0 * math.tanh(-z20 * 0.5),
                -3.0,
                3.0,
            )
            features_by_sym[sym] = {
                "BaseScore": base_z,
                "HermLevy": _clip_scalar(herm_val if math.isfinite(herm_val) else 0.0, -3.0, 3.0),
                "KalmanSNR": _clip_scalar(kalm_val if math.isfinite(kalm_val) else 0.0, -3.0, 3.0),
                "HurstAlign": hurst_align,
                "KoopmanMode": _clip_scalar(koop_val if math.isfinite(koop_val) else 0.0, -3.0, 3.0),
                "RelMomRS": rel_mom,
                "MeanRevZ": mean_rev,
            }
        return features_by_sym

    def _trailing_corr_for_symbols(
        self,
        symbols: Sequence[str],
        di: int,
    ) -> tuple[np.ndarray, float]:
        n = len(symbols)
        if n <= 1:
            return np.eye(n, dtype=np.float64), 0.50
        fb = self.feature_bank
        if fb is None or di < 4 or di >= int(fb.get("T", 0)):
            return np.eye(n, dtype=np.float64), 0.50
        sym_to_idx = fb["sym_to_idx"]
        idxs = [sym_to_idx.get(s) for s in symbols]
        if any(i is None for i in idxs):
            return np.eye(n, dtype=np.float64), 0.50
        start = max(0, di - self.corr_window + 1)
        win = fb["ret_mat"][start : di + 1, idxs]
        if win.shape[0] < 4:
            return np.eye(n, dtype=np.float64), 0.50
        C, delta = ledoit_wolf_shrinkage_corr(win)
        self.last_lw_delta = float(delta)
        return C, float(delta)

    def _compute_budget_and_bounds(
        self,
        n_cands: int,
        *,
        regime: MarketRegime,
        held_weight_ratio: float,
        vol_size_mult: float,
        params: AlphaParams,
    ) -> tuple[float, float, float]:
        if n_cands <= 0 or regime.max_positions <= 0 or vol_size_mult <= 0.0:
            return 0.0, 0.0, 0.0
        if regime.state == "BULL_OFFENSE":
            target_tot = float(vol_size_mult) if vol_size_mult > 1.0 else min(0.99, float(vol_size_mult))
        else:
            target_tot = min(
                0.99,
                float(regime.target_weight) * int(regime.max_positions) * min(1.0, float(vol_size_mult)),
            )
        budget = max(0.0, target_tot - max(0.0, float(held_weight_ratio)))
        cap = float(params.max_slot_weight) * max(1.0, float(vol_size_mult))
        budget = min(budget, float(n_cands) * cap)
        fl = min(float(params.min_slot_weight), budget / float(n_cands), cap)
        return budget, fl, cap

    def score_and_allocate_step(
        self,
        *,
        step_t: int,
        snapshots: Mapping[str, StockSnapshot],
        chosen_candidates: Sequence[StockSnapshot] | None = None,
        regime: MarketRegime,
        held_weight_ratio: float = 0.0,
        vol_size_mult: float = 1.0,
        params: AlphaParams | None = None,
        di: int | None = None,
        prices_by_sym: Mapping[str, float] | None = None,
        returns_by_sym: Mapping[str, float] | None = None,
        enqueue: bool = True,
    ) -> dict[str, Any]:
        """Execute one strictly causal score + self-evolution + WDRO + CSEvo allocation step."""
        p = params or AlphaParams()
        idx_di = int(step_t) if di is None else int(di)

        px_map: dict[str, float] = (
            {str(k): float(v) for k, v in prices_by_sym.items()}
            if prices_by_sym is not None
            else {s: float(snap.price) for s, snap in snapshots.items()}
        )
        if returns_by_sym is not None:
            ret_map = {str(k): float(v) for k, v in returns_by_sym.items()}
        elif self.feature_bank is not None and 0 <= idx_di < int(self.feature_bank.get("T", 0)):
            fb = self.feature_bank
            ret_map = {
                s: float(fb["ret_mat"][idx_di, m])
                for s, m in fb["sym_to_idx"].items()
                if bool(fb["active_mat"][idx_di, m])
            }
        else:
            ret_map = {}

        # 1. Causal settlement of matured embargoed queues & shadow-ledger marking
        csevo_posterior = self.csevo.mark_returns(ret_map)

        # Mode "off": passthrough to exact V3 baseline
        if self.experimental_mode == "off":
            faci_settled = self.faci.settle(step_t, current_prices=px_map)
            sym_settle_info = self.sym_evo.settle(step_t, current_prices=px_map)
            cands = (
                list(chosen_candidates)
                if chosen_candidates is not None
                else sorted(
                    [s for s in snapshots.values() if s.entry_mode != "WATCH"],
                    key=lambda x: (-x.score, x.symbol),
                )[: max(0, int(regime.max_positions))]
            )
            w_v3 = compute_normalized_slot_weights(
                cands,
                regime=regime,
                held_weight_ratio=held_weight_ratio,
                vol_size_mult=vol_size_mult,
                params=p,
            )
            return {
                "weights": w_v3,
                "adjusted_snapshots": dict(snapshots),
                "policy_weights": {"v3_anchor": w_v3, "v4_wdro": w_v3, "v45_sym_evo": w_v3},
                "csevo_posterior": dict(csevo_posterior),
                "adahedge_weights": self.faci.get_weights_dict(),
                "lw_shrinkage_delta": float(self.last_lw_delta),
                "conformal_alpha": float(self.faci.alpha_t),
                "conformal_quantile": float(self.faci.current_quantile()),
                "faci_settled": faci_settled,
                "sym_settled": sym_settle_info,
            }

        # 2. Extract strictly causal basis features & run SE-SymEvo + FACI-AdaHedge
        #    (optional bit-exact replay tape when sharing identical dataset across modes/costs)
        cache_hit = False
        cache_key = None
        if self._signal_cache is not None and enqueue and snapshots:
            sorted_syms = sorted(snapshots.keys())
            s0, s1 = sorted_syms[0], sorted_syms[-1]
            cache_key = (
                self.seed,
                self.horizon_bars,
                int(step_t),
                idx_di,
                len(sorted_syms),
                s0,
                s1,
                round(float(snapshots[s0].score), 2),
                round(float(snapshots[s1].price), 4),
            )
            steps_map = self._signal_cache.setdefault("steps", {})
            cached_entry = steps_map.get(cache_key)
            if cached_entry is not None:
                cache_hit = True
                self._replayed_from_cache = True
                base_z_by_sym, sym_scores, faci_out, faci_settled, sym_settle_info, cached_ada, cached_alpha, cached_q = cached_entry

        if not cache_hit:
            faci_settled = self.faci.settle(step_t, current_prices=px_map)
            sym_settle_info = self.sym_evo.settle(step_t, current_prices=px_map)
            features_by_sym = self._extract_basis_features(snapshots, idx_di)
            base_z_by_sym = {s: feats["BaseScore"] for s, feats in features_by_sym.items()}
            sym_scores = self.sym_evo.score_and_enqueue(
                step_t,
                features_by_sym,
                px_map,
                enqueue=enqueue,
            )

            expert_signals_by_sym: dict[str, dict[str, float]] = {}
            for sym, feats in features_by_sym.items():
                expert_signals_by_sym[sym] = {
                    "BaseScore": feats["BaseScore"],
                    "HermLevy": feats["HermLevy"],
                    "KalmanSNR": feats["KalmanSNR"],
                    "HurstAlign": feats["HurstAlign"],
                    "KoopmanMode": feats["KoopmanMode"],
                    "SymEvo": float(sym_scores.get(sym, 0.0)),
                }

            faci_out = self.faci.predict_and_enqueue(
                step_t,
                expert_signals_by_sym,
                px_map,
                enqueue=enqueue,
            )
            cached_ada = self.faci.get_weights_dict()
            cached_alpha = float(self.faci.alpha_t)
            cached_q = float(self.faci.current_quantile())
            if self._signal_cache is not None and cache_key is not None:
                self._signal_cache["steps"][cache_key] = (
                    base_z_by_sym,
                    sym_scores,
                    faci_out,
                    faci_settled,
                    sym_settle_info,
                    cached_ada,
                    cached_alpha,
                    cached_q,
                )
        self._last_lcb_by_sym = {s: float(v["lcb_edge"]) for s, v in faci_out.items()}

        # Build adjusted snapshots (orthogonal non-base experimental residual; never mutate WATCH ranks)
        w0_ada = float(cached_ada.get("BaseScore", 0.58))
        pi_sym_share = (
            1.0
            if self.experimental_mode == "sym_evo"
            else float(self.csevo.posterior.get("v45_sym_evo", 0.28))
            + 0.35 * float(self.csevo.posterior.get("v4_wdro", 0.54))
        )
        adjusted_snapshots: dict[str, StockSnapshot] = {}
        for sym, snap in snapshots.items():
            if snap.entry_mode == "WATCH":
                adjusted_snapshots[sym] = snap
                continue
            base_z = base_z_by_sym[sym]
            pred_z = faci_out[sym]["score_adj"]
            sym_z = float(sym_scores.get(sym, 0.0))
            exp_tilt = (pred_z - w0_ada * base_z) / max(1.0 - w0_ada, 0.15)
            score_gain = 1.0 if self.experimental_mode == "sym_evo" else 0.28 * pi_sym_share
            delta_score = _clip_scalar((exp_tilt * 4.5 + 2.5 * sym_z) * score_gain, -9.0, 9.0)
            if self.experimental_mode in ("sym_evo", "csevo") and abs(delta_score) > 1e-6:
                new_score = round(_clip_scalar(float(snap.score) + delta_score, 0.0, 100.0), 1)
                adjusted_snapshots[sym] = replace(snap, score=new_score)
            else:
                adjusted_snapshots[sym] = snap

        # 3. Candidate selection (each shadow policy evaluates its own top-K when chosen_candidates is None)
        if chosen_candidates is not None:
            cand_syms = [c.symbol for c in chosen_candidates]
            base_cands = [snapshots.get(s, c) for s, c in zip(cand_syms, chosen_candidates)]
            adj_cands = [adjusted_snapshots.get(s, c) for s, c in zip(cand_syms, chosen_candidates)]
            sym_cand_syms = cand_syms
        else:
            max_k = max(0, int(regime.max_positions))
            base_cands = sorted(
                [s for s in snapshots.values() if s.entry_mode != "WATCH"],
                key=lambda x: (-x.score, x.symbol),
            )[:max_k]
            adj_cands = sorted(
                [s for s in adjusted_snapshots.values() if s.entry_mode != "WATCH"],
                key=lambda x: (-x.score, x.symbol),
            )[:max_k]
            cand_syms = [c.symbol for c in base_cands]
            sym_cand_syms = [c.symbol for c in adj_cands]

        # 4. Compute 3 counterfactual policy allocations (v3_anchor, v4_wdro, v45_sym_evo)
        w_v3 = compute_normalized_slot_weights(
            base_cands,
            regime=regime,
            held_weight_ratio=held_weight_ratio,
            vol_size_mult=vol_size_mult,
            params=p,
        )

        budget, fl, cap = self._compute_budget_and_bounds(
            len(cand_syms),
            regime=regime,
            held_weight_ratio=held_weight_ratio,
            vol_size_mult=vol_size_mult,
            params=p,
        )

        wass_frag = 0.0
        if self.feature_bank is not None and 0 <= idx_di < int(self.feature_bank.get("T", 0)):
            wass_frag = float(self.feature_bank["wasserstein_fragility"][idx_di])
        amb = float(np.clip(1.0 + 0.35 * max(0.0, wass_frag - 1.0), 0.5, 3.0))

        if cand_syms and budget > 1e-6:
            C_lw, lw_delta = self._trailing_corr_for_symbols(cand_syms, idx_di)
            vols_arr = np.array([float(c.vol20_ann) for c in base_cands], dtype=np.float64)
            base_scores_arr = np.array([float(c.score) for c in base_cands], dtype=np.float64)
            lcb_arr = np.array([float(faci_out[s]["lcb_edge"]) for s in cand_syms], dtype=np.float64)

            w_wdro_vec = _solve_entropic_wdro_fast(
                base_scores_arr,
                lcb_arr,
                C_lw,
                vols_arr,
                budget=budget,
                min_weight=fl,
                max_weight=cap,
                wasserstein_ambiguity=amb,
                score_power=p.score_power,
            )
            w_v4_wdro = {s: round(float(w), 6) for s, w in zip(cand_syms, w_wdro_vec) if w > 1e-6}
        else:
            lw_delta = float(self.last_lw_delta)
            w_v4_wdro = {}

        sym_budget, sym_fl, sym_cap = self._compute_budget_and_bounds(
            len(sym_cand_syms),
            regime=regime,
            held_weight_ratio=held_weight_ratio,
            vol_size_mult=vol_size_mult,
            params=p,
        )
        if sym_cand_syms and sym_budget > 1e-6:
            if sym_cand_syms == cand_syms and np.array_equal(
                np.array([float(c.score) for c in adj_cands], dtype=np.float64),
                np.array([float(c.score) for c in base_cands], dtype=np.float64),
            ):
                w_v45_sym = dict(w_v4_wdro)
            else:
                C_sym, _ = self._trailing_corr_for_symbols(sym_cand_syms, idx_di)
                sym_vols = np.array([float(c.vol20_ann) for c in adj_cands], dtype=np.float64)
                adj_scores_arr = np.array([float(c.score) for c in adj_cands], dtype=np.float64)
                sym_lcb = np.array([float(faci_out[s]["lcb_edge"]) for s in sym_cand_syms], dtype=np.float64)
                w_sym_vec = _solve_entropic_wdro_fast(
                    adj_scores_arr,
                    sym_lcb,
                    C_sym,
                    sym_vols,
                    budget=sym_budget,
                    min_weight=sym_fl,
                    max_weight=sym_cap,
                    wasserstein_ambiguity=amb,
                    score_power=p.score_power,
                )
                w_v45_sym = {s: round(float(w), 6) for s, w in zip(sym_cand_syms, w_sym_vec) if w > 1e-6}
        else:
            w_v45_sym = {}

        policy_weights = {
            "v3_anchor": w_v3,
            "v4_wdro": w_v4_wdro,
            "v45_sym_evo": w_v45_sym,
        }

        # 5. Select final weights BEFORE mutating CSEvo virtual targets for next bar
        if self.experimental_mode == "wdro":
            final_weights = w_v4_wdro
        elif self.experimental_mode == "sym_evo":
            final_weights = w_v45_sym
        else:
            final_weights = self.csevo.blend_slot_weights(
                policy_weights,
                budget=budget if budget > 0.0 else None,
                min_weight=0.0,
                max_weight=cap if cap > 0.0 else 1.5,
            )

        # Record virtual shadow ledger target weights on 3-bar swing cadence (matching min_hold_days=3)
        if chosen_candidates is not None or int(step_t) % 3 == 0 or not any(self.csevo.prev_weights.values()):
            self.csevo.record_targets(policy_weights)

        return {
            "weights": final_weights,
            "adjusted_snapshots": adjusted_snapshots,
            "policy_weights": policy_weights,
            "csevo_posterior": self.csevo.get_posterior_dict(),
            "adahedge_weights": cached_ada,
            "lw_shrinkage_delta": float(lw_delta),
            "conformal_alpha": float(cached_alpha),
            "conformal_quantile": float(cached_q),
            "faci_settled": faci_settled,
            "sym_settled": sym_settle_info,
        }

    def sync_telemetry_cache(self) -> None:
        """Persist/restore final SE-SymEvo & FACI-AdaHedge state when sharing a dataset signal_cache."""
        if self._signal_cache is None:
            return
        if not self._replayed_from_cache:
            self._signal_cache["final_sym_evo"] = self.sym_evo.to_dict()
            self._signal_cache["final_faci"] = self.faci.to_dict()
        else:
            if "final_sym_evo" in self._signal_cache:
                self.sym_evo = SelfEvolvingSymbolicEngine.from_dict(self._signal_cache["final_sym_evo"])
            if "final_faci" in self._signal_cache:
                self.faci = FACIAdaHedgeEngine.from_dict(self._signal_cache["final_faci"])

    def score_snapshots_online(
        self,
        snapshots: Mapping[str, StockSnapshot],
        *,
        di: int,
    ) -> tuple[dict[str, StockSnapshot], dict[str, float]]:
        """Side-effect-free causal score tilt for live/intraday snapshots (enqueue=False)."""
        if self.experimental_mode == "off" or not snapshots:
            return dict(snapshots), {}
        features_by_sym = self._extract_basis_features(snapshots, int(di))
        px_map = {s: float(snap.price) for s, snap in snapshots.items()}
        sym_scores = self.sym_evo.score_and_enqueue(
            self.live_step_counter,
            features_by_sym,
            px_map,
            enqueue=False,
        )
        expert_signals_by_sym: dict[str, dict[str, float]] = {}
        for sym, feats in features_by_sym.items():
            expert_signals_by_sym[sym] = {
                "BaseScore": feats["BaseScore"],
                "HermLevy": feats["HermLevy"],
                "KalmanSNR": feats["KalmanSNR"],
                "HurstAlign": feats["HurstAlign"],
                "KoopmanMode": feats["KoopmanMode"],
                "SymEvo": float(sym_scores.get(sym, 0.0)),
            }
        faci_out = self.faci.predict_and_enqueue(
            self.live_step_counter,
            expert_signals_by_sym,
            px_map,
            enqueue=False,
        )
        lcb_by_sym = {s: float(v["lcb_edge"]) for s, v in faci_out.items()}
        self._last_lcb_by_sym = dict(lcb_by_sym)

        w0_ada = float(self.faci.get_weights_dict().get("BaseScore", 0.58))
        pi_sym_share = (
            1.0
            if self.experimental_mode == "sym_evo"
            else float(self.csevo.posterior.get("v45_sym_evo", 0.28))
            + 0.35 * float(self.csevo.posterior.get("v4_wdro", 0.54))
        )
        adjusted_snapshots: dict[str, StockSnapshot] = {}
        for sym, snap in snapshots.items():
            if snap.entry_mode == "WATCH":
                adjusted_snapshots[sym] = snap
                continue
            base_z = features_by_sym[sym]["BaseScore"]
            pred_z = faci_out[sym]["score_adj"]
            sym_z = float(sym_scores.get(sym, 0.0))
            exp_tilt = (pred_z - w0_ada * base_z) / max(1.0 - w0_ada, 0.15)
            score_gain = 1.0 if self.experimental_mode == "sym_evo" else 0.28 * pi_sym_share
            delta_score = float(np.clip((exp_tilt * 4.5 + 2.5 * sym_z) * score_gain, -9.0, 9.0))
            if self.experimental_mode in ("sym_evo", "csevo") and abs(delta_score) > 1e-6:
                new_score = round(float(np.clip(float(snap.score) + delta_score, 0.0, 100.0)), 1)
                adjusted_snapshots[sym] = replace(snap, score=new_score)
            else:
                adjusted_snapshots[sym] = snap
        return adjusted_snapshots, lcb_by_sym

    def allocate_for_candidates(
        self,
        chosen_candidates: Sequence[StockSnapshot],
        *,
        base_snapshots: Mapping[str, StockSnapshot],
        adjusted_snapshots: Mapping[str, StockSnapshot],
        regime: MarketRegime,
        held_weight_ratio: float = 0.0,
        vol_size_mult: float = 1.0,
        params: AlphaParams | None = None,
        di: int = 0,
        lcb_by_sym: Mapping[str, float] | None = None,
    ) -> dict[str, float]:
        """Side-effect-free Entropic-WDRO / CSEvo slot weight allocation for chosen candidates."""
        if not chosen_candidates:
            return {}
        p = params or AlphaParams()
        cand_syms = [c.symbol for c in chosen_candidates]
        base_cands = [base_snapshots.get(s, c) for s, c in zip(cand_syms, chosen_candidates)]
        adj_cands = [adjusted_snapshots.get(s, c) for s, c in zip(cand_syms, chosen_candidates)]

        w_v3 = compute_normalized_slot_weights(
            base_cands,
            regime=regime,
            held_weight_ratio=held_weight_ratio,
            vol_size_mult=vol_size_mult,
            params=p,
        )
        if self.experimental_mode == "off":
            return w_v3

        budget, fl, cap = self._compute_budget_and_bounds(
            len(cand_syms),
            regime=regime,
            held_weight_ratio=held_weight_ratio,
            vol_size_mult=vol_size_mult,
            params=p,
        )
        if budget <= 1e-6:
            return {}

        idx_di = int(di)
        lcb_src = lcb_by_sym if lcb_by_sym is not None else self._last_lcb_by_sym
        C_lw, _lw_delta = self._trailing_corr_for_symbols(cand_syms, idx_di)
        vols_arr = np.array([float(c.vol20_ann) for c in base_cands], dtype=np.float64)
        base_scores_arr = np.array([float(c.score) for c in base_cands], dtype=np.float64)
        adj_scores_arr = np.array([float(c.score) for c in adj_cands], dtype=np.float64)
        lcb_arr = np.array([float(lcb_src.get(s, 0.0)) for s in cand_syms], dtype=np.float64)

        wass_frag = 0.0
        if self.feature_bank is not None and 0 <= idx_di < int(self.feature_bank.get("T", 0)):
            wass_frag = float(self.feature_bank["wasserstein_fragility"][idx_di])
        amb = float(np.clip(1.0 + 0.35 * max(0.0, wass_frag - 1.0), 0.5, 3.0))

        w_wdro_vec = _solve_entropic_wdro_fast(
            base_scores_arr,
            lcb_arr,
            C_lw,
            vols_arr,
            budget=budget,
            min_weight=fl,
            max_weight=cap,
            wasserstein_ambiguity=amb,
            score_power=p.score_power,
        )
        if np.array_equal(adj_scores_arr, base_scores_arr):
            w_sym_vec = w_wdro_vec
        else:
            w_sym_vec = _solve_entropic_wdro_fast(
                adj_scores_arr,
                lcb_arr,
                C_lw,
                vols_arr,
                budget=budget,
                min_weight=fl,
                max_weight=cap,
                wasserstein_ambiguity=amb,
                score_power=p.score_power,
            )
        w_v4_wdro = {s: round(float(w), 6) for s, w in zip(cand_syms, w_wdro_vec) if w > 1e-6}
        w_v45_sym = {s: round(float(w), 6) for s, w in zip(cand_syms, w_sym_vec) if w > 1e-6}

        if self.experimental_mode == "wdro":
            return w_v4_wdro
        if self.experimental_mode == "sym_evo":
            return w_v45_sym
        return self.csevo.blend_slot_weights(
            {"v3_anchor": w_v3, "v4_wdro": w_v4_wdro, "v45_sym_evo": w_v45_sym},
            budget=budget,
            min_weight=0.0,
            max_weight=cap,
        )

    def compute_live_telemetry(
        self,
        bars_by_sym: Mapping[str, Sequence[Bar]],
        *,
        bench_symbol: str = ALPHA_BENCHMARK_SYMBOL,
        vix_level: float | None = None,
        vix_term_ratio: float | None = None,
        state_path: Path | None = None,
    ) -> dict[str, Any]:
        """Incremental online telemetry helper for TradingRunner 60-second paper cycles.

        Loads/persists evolutionary genome & shadow ledger state atomically to
        ``state_path`` (when provided) and returns a rich JSON-serializable
        telemetry summary.
        """
        # 1. Restore persisted state if available
        if state_path is not None:
            sp = Path(state_path)
            if sp.exists():
                try:
                    saved = json.loads(sp.read_text(encoding="utf-8"))
                    self._load_state_dict_in_place(saved)
                except (OSError, ValueError, KeyError, TypeError):
                    pass

        bench_bars = list(bars_by_sym.get(bench_symbol) or [])
        if len(bench_bars) < 20:
            telemetry = self._build_telemetry_payload(
                fb=None,
                di=-1,
                as_of_date=None,
            )
            self.last_telemetry = telemetry
            return telemetry

        # Cap trailing bar history for fast <100ms 60s-cycle execution
        max_hist = 260
        bench_slice = bench_bars[-max_hist:]
        qqq_arr = _bars_to_simple_array(bench_slice)
        arrays_by_sym: dict[str, dict] = {}
        bars_slice_map: dict[str, list[Bar]] = {}
        for sym, bseq in bars_by_sym.items():
            if sym == bench_symbol or not bseq:
                continue
            sl = list(bseq)[-max_hist:]
            if len(sl) >= 20:
                arrays_by_sym[sym] = _bars_to_simple_array(sl)
                bars_slice_map[sym] = sl

        # Optional synthetic CBOE dict for latest bar if vix_term_ratio is supplied
        cboe_hist: dict[str, dict[str, float]] | None = None
        if qqq_arr["dates"] and vix_level is not None and vix_term_ratio is not None and vix_term_ratio > 0.0:
            last_ds = _date_key(qqq_arr["dates"][-1])
            cboe_hist = {
                "vix": {last_ds: float(vix_level)},
                "vix3m": {last_ds: float(vix_level) / float(vix_term_ratio)},
            }

        fb = precompute_experimental_feature_bank(arrays_by_sym, qqq_arr, cboe_hist=cboe_hist)
        self.attach_feature_bank(fb)

        all_dates: list = fb["dates"]
        T = int(fb["T"])
        if T <= 0:
            telemetry = self._build_telemetry_payload(fb=fb, di=-1, as_of_date=None)
            self.last_telemetry = telemetry
            return telemetry

        # Determine which trailing bars are new since last_processed_date (idempotent within same day!)
        date_strs = [_date_key(d) for d in all_dates]
        if self.last_processed_date is None:
            # Warm-start causally over the last ~60 bars (after 52-bar indicator warmup)
            start_di = max(52, T - 60)
        else:
            new_indices = [i for i, ds in enumerate(date_strs) if ds > self.last_processed_date and i >= 52]
            start_di = new_indices[0] if new_indices else T

        params = AlphaParams()
        for di in range(start_di, T):
            day = all_dates[di]
            reg = evaluate_market_regime(
                bench_slice[: di + 1],
                vix_level=vix_level if di == T - 1 else None,
                params=params,
            )
            snaps: dict[str, StockSnapshot] = {}
            for sym, sl in bars_slice_map.items():
                arr = arrays_by_sym[sym]
                bi = arr["d2i"].get(day)
                if bi is None or bi < 52:
                    continue
                s_obj = compute_stock_snapshot(sym, sl[: bi + 1], reg, params=params)
                if s_obj is not None:
                    snaps[sym] = s_obj
            if snaps:
                self.score_and_allocate_step(
                    step_t=self.live_step_counter,
                    snapshots=snaps,
                    regime=reg,
                    vol_size_mult=1.0,
                    params=params,
                    di=di,
                )
                self.live_step_counter += 1
            self.last_processed_date = date_strs[di]

        # Refresh LW shrinkage delta on the latest active cross-section
        last_di = T - 1
        active_syms = [
            s for s, m in fb["sym_to_idx"].items()
            if bool(fb["active_mat"][last_di, m])
        ]
        if len(active_syms) >= 2:
            self._trailing_corr_for_symbols(active_syms[:8], last_di)

        telemetry = self._build_telemetry_payload(
            fb=fb,
            di=last_di,
            as_of_date=date_strs[last_di],
        )
        self.last_telemetry = telemetry

        if state_path is not None:
            payload = self.to_dict()
            payload["telemetry"] = telemetry
            _atomic_write_json(Path(state_path), payload)

        return telemetry

    def _build_telemetry_payload(
        self,
        *,
        fb: dict | None,
        di: int,
        as_of_date: str | None,
    ) -> dict[str, Any]:
        top_forms = self.sym_evo.top_formulas(k=3)
        top_formula = top_forms[0]["formula"] if top_forms else ""
        top_formula_ic = float(top_forms[0]["ema_ic"]) if top_forms else 0.0

        hawkes_eta = 0.0
        wass_sw2 = 0.0
        wass_frag = 0.0
        tda_h1 = 0.0
        tda_ratio = 1.0
        koop_rad = 0.0
        top_pair_str: str | None = None

        if fb is not None and 0 <= di < int(fb.get("T", 0)):
            hawkes_eta = float(fb["hawkes_eta"][di])
            wass_sw2 = float(fb["wasserstein_sw2"][di])
            wass_frag = float(fb["wasserstein_fragility"][di])
            tda_h1 = float(fb["tda_h1_loop_norm"][di])
            tda_ratio = float(fb["tda_instability_ratio"][di])
            koop_rad = float(fb["koopman_radius"][di])
            pair = fb["top_pairs"][di] if di < len(fb["top_pairs"]) else None
            syms = fb["symbols"]
            if pair is not None and len(pair) >= 3:
                li, fi, strength = int(pair[0]), int(pair[1]), float(pair[2])
                if 0 <= li < len(syms) and 0 <= fi < len(syms):
                    top_pair_str = f"{syms[li]}->{syms[fi]} ({strength:+.3f})"

        def _clean(v: float) -> float:
            return round(float(v), 6) if math.isfinite(float(v)) else 0.0

        nursery_count = int(sum(1 for o in self.sym_evo.organisms if not o.is_graduated))
        graduated_active_count = int(sum(1 for o in self.sym_evo.organisms if o.is_graduated))
        population_size = int(len(self.sym_evo.organisms))

        return {
            "experimental_mode": self.experimental_mode,
            "as_of_date": as_of_date,
            "generation": int(self.sym_evo.generation),
            "total_culled": int(self.sym_evo.total_culled),
            "total_graduated": int(self.sym_evo.total_graduated),
            "nursery_count": nursery_count,
            "graduated_active_count": graduated_active_count,
            "population_size": population_size,
            "top_formula": str(top_formula),
            "top_formula_ic": _clean(top_formula_ic),
            "top_formulas": top_forms,
            "csevo_weights": self.csevo.get_posterior_dict(),
            "adahedge_weights": self.faci.get_weights_dict(),
            "conformal_alpha": _clean(self.faci.alpha_t),
            "conformal_quantile": _clean(self.faci.current_quantile()),
            "hawkes_eta": _clean(hawkes_eta),
            "wasserstein_sw2": _clean(wass_sw2),
            "wasserstein_fragility": _clean(wass_frag),
            "tda_h1_loop": _clean(tda_h1),
            "tda_instability_ratio": _clean(tda_ratio),
            "koopman_radius": _clean(koop_rad),
            "lw_shrinkage_delta": _clean(self.last_lw_delta),
            "top_lead_lag_pair": top_pair_str,
            "n_settled_faci": int(self.faci.n_settled),
            "n_settled_sym": int(self.sym_evo.settled_steps),
            "geometry_native": dict(_GEOMETRY_NATIVE_FLAGS),
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "experimental_mode": self.experimental_mode,
            "horizon_bars": self.horizon_bars,
            "seed": self.seed,
            "cost_bps": self.cost_bps,
            "margin_rate_ann": self.margin_rate_ann,
            "corr_window": self.corr_window,
            "last_lw_delta": float(self.last_lw_delta),
            "last_processed_date": self.last_processed_date,
            "live_step_counter": int(self.live_step_counter),
            "faci": self.faci.to_dict(),
            "sym_evo": self.sym_evo.to_dict(),
            "csevo": self.csevo.to_dict(),
        }

    def _load_state_dict_in_place(self, data: Mapping[str, Any]) -> None:
        if "faci" in data:
            self.faci = FACIAdaHedgeEngine.from_dict(data["faci"])
        if "sym_evo" in data:
            self.sym_evo = SelfEvolvingSymbolicEngine.from_dict(data["sym_evo"])
        if "csevo" in data:
            self.csevo = CounterfactualShadowLedgerAllocator.from_dict(data["csevo"])
        self.last_lw_delta = float(data.get("last_lw_delta", self.last_lw_delta))
        lpd = data.get("last_processed_date")
        self.last_processed_date = str(lpd) if lpd is not None else None
        self.live_step_counter = int(data.get("live_step_counter", 0))

    @classmethod
    def from_dict(
        cls,
        data: Mapping[str, Any],
        *,
        feature_bank: dict | None = None,
    ) -> ExperimentalV45Engine:
        eng = cls(
            experimental_mode=str(data.get("experimental_mode", "csevo")),
            feature_bank=feature_bank,
            horizon_bars=int(data.get("horizon_bars", 5)),
            seed=int(data.get("seed", 42)),
            cost_bps=float(data.get("cost_bps", 10.0)),
            margin_rate_ann=float(data.get("margin_rate_ann", 0.065)),
            corr_window=int(data.get("corr_window", 40)),
        )
        eng._load_state_dict_in_place(data)
        return eng


def compute_live_telemetry(
    bars_by_sym: Mapping[str, Sequence[Bar]],
    *,
    bench_symbol: str = ALPHA_BENCHMARK_SYMBOL,
    vix_level: float | None = None,
    vix_term_ratio: float | None = None,
    state_path: Path | None = None,
    experimental_mode: str = "csevo",
) -> dict[str, Any]:
    """Module-level convenience wrapper around ``ExperimentalV45Engine.compute_live_telemetry``."""
    engine = ExperimentalV45Engine(experimental_mode=experimental_mode)
    return engine.compute_live_telemetry(
        bars_by_sym,
        bench_symbol=bench_symbol,
        vix_level=vix_level,
        vix_term_ratio=vix_term_ratio,
        state_path=state_path,
    )
