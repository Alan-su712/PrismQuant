"""Ledoit-Wolf Analytical Shrinkage Correlation & Entropic-WDRO Portfolio Optimizer.

Combines:
  1. Analytical Ledoit-Wolf (2004) oracle shrinkage correlation matrix estimation
     with shrinkage intensity ``delta in [0.10, 0.90]``;
  2. Bregman KL Mirror-Descent (Exponentiated Gradient) solver on the bounded
     simplex ``{w : sum(w) = budget, min_weight <= w_i <= max_weight}``
     maximizing the concave Wasserstein-DRO + prior-anchored entropic objective:
         <mu_LCB, w> - (lambda_cov/2) w^T Sigma_LW w - rho_W ||w||_2
         - (rho_crowd/2) sum_i r_i w_i^2 - tau^{-1} D_KL(w || w_prior)
     where correlation-crowding redundancy ``r_i = sum_{j!=i} max(0, C_ij)^2``
     and factor-deduplicated priors prevent double-allocating to redundant
     near-identical correlated stocks.
"""

from __future__ import annotations

import math

import numpy as np


def ledoit_wolf_shrinkage_corr(
    returns_window: np.ndarray,
    *,
    min_delta: float = 0.10,
    max_delta: float = 0.90,
) -> tuple[np.ndarray, float]:
    """Compute analytical Ledoit-Wolf shrinkage correlation matrix ``(C, delta)``.

    Parameters
    ----------
    returns_window:
        Array of shape ``(W, N)`` containing ``W`` trailing return observations
        for ``N`` assets.
    min_delta, max_delta:
        Bounds on the shrinkage intensity ``delta`` (default ``[0.10, 0.90]``).

    Returns
    -------
    tuple[np.ndarray, float]
        ``(C, delta)`` where ``C`` is a symmetric SPD ``(N, N)`` correlation
        matrix with unit diagonal and ``delta in [min_delta, max_delta]``.
    """
    X = np.asarray(returns_window, dtype=np.float64)
    if X.ndim != 2:
        raise ValueError(f"returns_window must be 2D (W, N), got shape {X.shape}")
    W, N = X.shape
    if N == 0:
        return np.empty((0, 0), dtype=np.float64), float(0.5 * (min_delta + max_delta))
    if N == 1:
        return np.ones((1, 1), dtype=np.float64), float(0.5 * (min_delta + max_delta))
    if W < 4:
        return np.eye(N, dtype=np.float64), float(max_delta)

    X_clean = np.where(np.isfinite(X), X, 0.0)
    mean = X_clean.mean(axis=0, keepdims=True)
    Xc = X_clean - mean
    std = np.sqrt(np.mean(Xc * Xc, axis=0))
    valid_col = std > 1e-10

    Z = np.zeros_like(Xc)
    if np.any(valid_col):
        Z[:, valid_col] = Xc[:, valid_col] / std[None, valid_col]

    # Sample correlation matrix on standardized returns
    S = (Z.T @ Z) / float(W)
    S = 0.5 * (S + S.T)
    S = np.clip(S, -1.0, 1.0)
    np.fill_diagonal(S, 1.0)

    # Analytical Ledoit-Wolf (2004) oracle shrinkage toward identity F = I_N:
    # pi_hat = (1 / W^2) * sum_t ||z_t z_t^T - S||_F^2
    # gamma_hat = ||S - I_N||_F^2
    # Note: ||z_t z_t^T - S||_F^2 = (||z_t||_2^2)^2 - 2 z_t^T S z_t + ||S||_F^2
    row_sq_norms = np.sum(Z * Z, axis=1)  # (W,)
    z_S_z = np.einsum("ti,ij,tj->t", Z, S, Z)
    S_frob_sq = float(np.sum(S * S))
    pi_terms = np.maximum(0.0, row_sq_norms * row_sq_norms - 2.0 * z_S_z + S_frob_sq)
    pi_hat = float(np.sum(pi_terms)) / float(W * W)

    F = np.eye(N, dtype=np.float64)
    gamma_hat = float(np.sum((S - F) ** 2))

    if gamma_hat <= 1e-12:
        delta = float(max_delta)
    else:
        raw_delta = pi_hat / gamma_hat
        if not math.isfinite(raw_delta):
            raw_delta = max_delta
        delta = float(np.clip(raw_delta, min_delta, max_delta))

    C = (1.0 - delta) * S + delta * F
    C = 0.5 * (C + C.T)
    np.fill_diagonal(C, 1.0)

    # Guarantee strict SPD
    evals, evecs = np.linalg.eigh(C)
    if float(evals[0]) < 1e-6:
        evals_spd = np.maximum(evals, 1e-6)
        C = (evecs * evals_spd[None, :]) @ evecs.T
        d_inv = 1.0 / np.sqrt(np.maximum(np.diag(C), 1e-12))
        C = C * np.outer(d_inv, d_inv)
        C = 0.5 * (C + C.T)
        np.fill_diagonal(C, 1.0)

    return C, float(delta)


def _project_bounded_simplex_kl(
    log_u: np.ndarray,
    budget: float,
    min_w: float,
    max_w: float,
) -> np.ndarray:
    """Exact Bregman KL projection of ``exp(log_u)`` onto bounded simplex.

    Solves ``min_w D_KL(w || exp(log_u))`` subject to ``sum(w) = budget`` and
    ``min_w <= w_i <= max_w`` via monotone bisection on the Lagrange multiplier
    ``lam`` in ``w_i(lam) = clip(exp(log_u_i + lam), min_w, max_w)``.
    """
    n = len(log_u)
    if n == 0 or budget <= 1e-12:
        return np.zeros(n, dtype=np.float64)
    if n == 1:
        return np.array([float(np.clip(budget, min_w, max_w))], dtype=np.float64)

    if abs(budget - n * min_w) <= 1e-12:
        return np.full(n, min_w, dtype=np.float64)
    if abs(budget - n * max_w) <= 1e-12:
        return np.full(n, max_w, dtype=np.float64)

    lu = log_u - float(np.max(log_u))
    # Bracket lambda strictly so f(lo) <= budget <= f(hi)
    min_lu = float(np.min(lu))
    lo = math.log(max(min_w, 1e-15)) - 2.0
    hi = math.log(max(max_w, budget, 1e-6)) - min_lu + 2.0

    # Expand brackets if needed
    for _ in range(30):
        w_lo = np.clip(np.exp(np.clip(lu + lo, -500.0, 500.0)), min_w, max_w)
        if float(np.sum(w_lo)) <= budget:
            break
        lo -= 10.0
    for _ in range(30):
        w_hi = np.clip(np.exp(np.clip(lu + hi, -500.0, 500.0)), min_w, max_w)
        if float(np.sum(w_hi)) >= budget:
            break
        hi += 10.0

    for _ in range(64):
        mid = 0.5 * (lo + hi)
        w_mid = np.clip(np.exp(np.clip(lu + mid, -500.0, 500.0)), min_w, max_w)
        s_mid = float(np.sum(w_mid))
        if abs(s_mid - budget) <= 1e-12:
            return w_mid
        if s_mid < budget:
            lo = mid
        else:
            hi = mid

    w_out = np.clip(np.exp(np.clip(lu + 0.5 * (lo + hi), -500.0, 500.0)), min_w, max_w)
    # Final tiny residual polish on free coordinates for exact sum == budget
    diff = budget - float(np.sum(w_out))
    if abs(diff) > 1e-13:
        if diff > 0.0:
            free = np.where(w_out < max_w - 1e-12)[0]
            if len(free) > 0:
                slack = max_w - w_out[free]
                tot_slack = float(np.sum(slack))
                if tot_slack > 1e-15:
                    w_out[free] += diff * (slack / tot_slack)
        else:
            free = np.where(w_out > min_w + 1e-12)[0]
            if len(free) > 0:
                slack = w_out[free] - min_w
                tot_slack = float(np.sum(slack))
                if tot_slack > 1e-15:
                    w_out[free] += diff * (slack / tot_slack)
    return np.clip(w_out, min_w, max_w)


def _clip_scalar(val: float, lo: float, hi: float) -> float:
    if not math.isfinite(val):
        return 0.0 if lo <= 0.0 <= hi else 0.5 * (lo + hi)
    return lo if val < lo else (hi if val > hi else val)


def _project_bounded_simplex_kl_small(
    log_u: list[float],
    budget: float,
    min_w: float,
    max_w: float,
) -> list[float]:
    """Exact water-filling KL projection onto bounded simplex for small N <= 8."""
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


def solve_entropic_wdro_weights(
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
    max_iter: int = 80,
) -> np.ndarray:
    """Solve Entropic Wasserstein-DRO portfolio allocation via KL Mirror Descent.

    Maximizes the strictly concave objective over the bounded simplex
    ``{w : sum(w) = budget, min_weight <= w_i <= max_weight}``:
        J(w) = <mu_LCB, w> - (lambda_cov / 2) w^T Sigma_LW w
               - rho_W ||w||_2 - (rho_crowd / 2) sum_i r_i w_i^2
               - tau^{-1} D_KL(w || w_prior)

    Parameters
    ----------
    scores:
        Conviction scores ``(N,)`` (typically in ``[0, 100]``).
    lcb_edges:
        Conformal lower-confidence-bound expected edge estimates ``(N,)``.
    corr_mat:
        Shrunk correlation matrix ``(N, N)``.
    vols:
        Annualized asset volatilities ``(N,)``.
    budget:
        Target total weight ``B``.
    min_weight, max_weight:
        Per-asset lower and upper bounds.
    wasserstein_ambiguity:
        Wasserstein ambiguity scale ``>= 0`` controlling risk aversion and
        correlation-crowding protection.
    score_power:
        Exponent for V3 ScorePower conviction prior.
    max_iter:
        Maximum Bregman mirror-descent iterations.

    Returns
    -------
    np.ndarray
        Optimal portfolio weight vector ``(N,)``.
    """
    sc = np.asarray(scores, dtype=np.float64).reshape(-1)
    n = len(sc)
    if n == 0 or budget <= 1e-12:
        return np.zeros(n, dtype=np.float64)

    B = float(budget)
    # Respect bounds whenever feasible; gracefully clamp only if infeasible
    eff_min = min(float(min_weight), B / n)
    eff_max = max(float(max_weight), B / n)
    if eff_min > eff_max:
        eff_min = eff_max = B / n
    if n == 1:
        return np.array([float(np.clip(B, eff_min, eff_max))], dtype=np.float64)

    lcb = np.asarray(lcb_edges, dtype=np.float64).reshape(-1)
    if len(lcb) != n:
        raise ValueError(f"lcb_edges length {len(lcb)} != scores length {n}")
    v = np.asarray(vols, dtype=np.float64).reshape(-1)
    if len(v) != n:
        raise ValueError(f"vols length {len(v)} != scores length {n}")
    C = np.asarray(corr_mat, dtype=np.float64)
    if C.shape != (n, n):
        raise ValueError(f"corr_mat shape {C.shape} != ({n}, {n})")

    sc_clean = np.where(np.isfinite(sc), sc, 50.0)
    lcb_clean = np.clip(np.where(np.isfinite(lcb), lcb, 0.0), -3.0, 3.0)
    eff_vols = np.clip(np.where(np.isfinite(v) & (v > 0.0), v, 0.35), 0.15, 1.50)

    C_clean = np.where(np.isfinite(C), C, 0.0)
    C_clean = 0.5 * (C_clean + C_clean.T)
    C_clean = np.clip(C_clean, -1.0, 1.0)
    np.fill_diagonal(C_clean, 1.0)
    # PSD safety on C_clean with unit-diagonal renormalization
    evals, evecs = np.linalg.eigh(C_clean)
    if float(evals[0]) < 1e-6:
        evals_spd = np.maximum(evals, 1e-6)
        C_clean = (evecs * evals_spd[None, :]) @ evecs.T
        d_inv = 1.0 / np.sqrt(np.maximum(np.diag(C_clean), 1e-12))
        C_clean = C_clean * np.outer(d_inv, d_inv)
        C_clean = 0.5 * (C_clean + C_clean.T)
        np.fill_diagonal(C_clean, 1.0)

    if n <= 8:
        sc_l = [float(x) for x in sc_clean]
        lcb_l = [float(x) for x in lcb_clean]
        ev_l = [float(x) for x in eff_vols]
        Sig = [[ev_l[i] * ev_l[j] * float(C_clean[i, j]) for j in range(n)] for i in range(n)]
        red = [sum((max(0.0, float(C_clean[i, j])) ** 2) for j in range(n) if j != i) for i in range(n)]
        amb = max(0.0, float(wasserstein_ambiguity))
        sp = float(score_power)
        log_prior_raw = [
            math.log(max((max(1.0, sc_l[i] - 35.0) ** sp) / (1.0 + 1.25 * amb * red[i]), 1e-12))
            for i in range(n)
        ]
        w_p = _project_bounded_simplex_kl_small(log_prior_raw, B, eff_min, eff_max)
        log_wp = [math.log(max(x, 1e-12)) for x in w_p]
        mu_l = [max(0.0, sc_l[i] - 35.0) / 50.0 + 0.30 * lcb_l[i] for i in range(n)]
        lam_cov = 2.8 * (0.4 + 0.6 * amb)
        rw = 0.08 * amb
        rc = 0.65 * amb
        t_inv = 0.28

        def _obj_s(wv: list[float]) -> float:
            dot_m = 0.0
            quad = 0.0
            n2 = 0.0
            cr = 0.0
            kl = 0.0
            for i in range(n):
                wi = wv[i]
                dot_m += mu_l[i] * wi
                n2 += wi * wi
                cr += red[i] * wi * wi
                ws = wi if wi > 1e-12 else 1e-12
                kl += ws * (math.log(ws) - log_wp[i])
                srow = Sig[i]
                q_i = 0.0
                for j in range(n):
                    q_i += srow[j] * wv[j]
                quad += wi * q_i
            return dot_m - 0.5 * lam_cov * quad - rw * math.sqrt(n2 + 1e-16) - 0.5 * rc * cr - t_inv * kl

        ws_cur = list(w_p)
        cur_val = _obj_s(ws_cur)
        for _ in range(max_iter):
            n2 = sum(wi * wi for wi in ws_cur)
            l2 = max(math.sqrt(n2), 1e-8)
            lw_list: list[float] = []
            g_list: list[float] = []
            for i in range(n):
                wi = ws_cur[i]
                ws = wi if wi > 1e-12 else 1e-12
                lw = math.log(ws)
                lw_list.append(lw)
                sw_i = sum(Sig[i][j] * ws_cur[j] for j in range(n))
                g = (
                    mu_l[i]
                    - lam_cov * sw_i
                    - rw * (wi / l2)
                    - rc * red[i] * wi
                    - t_inv * (lw - log_wp[i] + 1.0)
                )
                g_list.append(50.0 if g > 50.0 else (-50.0 if g < -50.0 else g))
            step = 0.65
            accepted = False
            for _bt in range(12):
                lu = [lw_list[i] + step * g_list[i] for i in range(n)]
                wc = _project_bounded_simplex_kl_small(lu, B, eff_min, eff_max)
                co = _obj_s(wc)
                if co >= cur_val - 1e-12:
                    dl1 = sum(abs(wc[i] - ws_cur[i]) for i in range(n))
                    ws_cur = wc
                    cur_val = co
                    accepted = True
                    if dl1 < 1e-9:
                        return np.asarray(ws_cur, dtype=np.float64)
                    break
                step *= 0.5
            if not accepted:
                break
        return np.asarray(ws_cur, dtype=np.float64)

    Sigma = np.outer(eff_vols, eff_vols) * C_clean
    Sigma = 0.5 * (Sigma + Sigma.T)

    # Positive off-diagonal correlation redundancy per asset:
    # r_i = sum_{j != i} max(0, C_ij)^2  (0.0 for orthogonal assets, ~1.0 for 0.999 clone pair)
    C_off = np.maximum(0.0, C_clean.copy())
    np.fill_diagonal(C_off, 0.0)
    redundancy = np.sum(C_off * C_off, axis=1)

    amb = max(0.0, float(wasserstein_ambiguity))
    # Factor-deduplicated ScorePower prior on bounded simplex:
    # Reduces to pure V3 ScorePower prior when assets are orthogonal (redundancy == 0).
    raw_score_pow = np.maximum(1.0, sc_clean - 35.0) ** float(score_power)
    dedup_denom = 1.0 + (1.25 * amb) * redundancy
    prior_raw = np.maximum(raw_score_pow / dedup_denom, 1e-12)
    w_prior = _project_bounded_simplex_kl(np.log(prior_raw), B, eff_min, eff_max)
    log_w_prior = np.log(np.maximum(w_prior, 1e-12))

    # Calibrated concave objective parameters
    mu_score = np.maximum(0.0, sc_clean - 35.0) / 50.0
    mu_lcb = mu_score + 0.30 * lcb_clean
    lambda_cov = 2.8 * (0.4 + 0.6 * amb)
    rho_w = 0.08 * amb
    rho_crowd = 0.65 * amb
    tau_inv = 0.28

    def _objective(w_vec: np.ndarray) -> float:
        w_safe = np.maximum(w_vec, 1e-12)
        quad = float(w_vec @ Sigma @ w_vec)
        l2_norm = float(np.sqrt(np.dot(w_vec, w_vec) + 1e-16))
        crowd = float(np.sum(redundancy * (w_vec * w_vec)))
        kl = float(np.sum(w_safe * (np.log(w_safe) - log_w_prior)))
        return (
            float(np.dot(mu_lcb, w_vec))
            - 0.5 * lambda_cov * quad
            - rho_w * l2_norm
            - 0.5 * rho_crowd * crowd
            - tau_inv * kl
        )

    w = w_prior.copy()
    cur_obj = _objective(w)
    base_step = 0.65

    for _ in range(max_iter):
        w_safe = np.maximum(w, 1e-12)
        l2_norm = max(float(np.sqrt(np.dot(w, w))), 1e-8)
        grad = (
            mu_lcb
            - lambda_cov * (Sigma @ w)
            - rho_w * (w / l2_norm)
            - rho_crowd * (redundancy * w)
            - tau_inv * (np.log(w_safe) - log_w_prior + 1.0)
        )
        grad = np.clip(grad, -50.0, 50.0)

        step = base_step
        accepted = False
        log_w = np.log(w_safe)
        for _bt in range(12):
            w_cand = _project_bounded_simplex_kl(log_w + step * grad, B, eff_min, eff_max)
            cand_obj = _objective(w_cand)
            if cand_obj >= cur_obj - 1e-12:
                delta_l1 = float(np.sum(np.abs(w_cand - w)))
                w = w_cand
                cur_obj = cand_obj
                accepted = True
                if delta_l1 < 1e-9:
                    return w
                break
            step *= 0.5
        if not accepted:
            break

    return w
