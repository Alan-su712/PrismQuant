"""H24 受经济符号约束的非负收缩五柱元机器学习（PIT 标普500）：纯函数模型模块。

对应研究登记：docs/research/H24_pit_constrained_pillar_ml_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.optimize import minimize

from quant_system.strategy.pit_qvm_payout import PILLAR_NAMES_5, compute_5_pillar_matrix


@dataclass(frozen=True)
class ConstrainedPillarMlParams:
    top_k: int = 20
    keep_rank: int = 35
    dvol_power: float = 0.75
    weight_cap: float = 0.10
    equal_weight: bool = False
    l2_prior: float = 0.05
    prior_shrinkage: float = 0.50
    half_life_months: float = 36.0
    min_train_months: int = 12


def fit_simplex_pillar_weights(
    P: np.ndarray,
    y: np.ndarray,
    sample_weight: np.ndarray,
    l2_prior: float = 0.05,
    prior_shrinkage: float = 0.50,
) -> tuple[np.ndarray, np.ndarray]:
    """在单纯形 {beta >= 0, sum(beta) = 1} 上求解带先验 L2 正则的加权最小二乘。

    返回 (shrunk_weights, raw_beta_hat)，均满足非负且和为 1。
    """
    k = P.shape[1]
    prior = np.full(k, 1.0 / k, dtype=float)
    if len(P) == 0 or np.sum(sample_weight) <= 0:
        return prior.copy(), prior.copy()

    w = np.asarray(sample_weight, dtype=float)
    w = w / np.sum(w)
    # Precompute weighted Gram matrix and cross-term for exact fast convex objective + gradient
    Pw = P * w[:, None]
    H = Pw.T @ P
    g = Pw.T @ y
    y2 = float(np.sum(w * y * y))

    def obj(beta: np.ndarray) -> float:
        diff = beta - prior
        return float(beta @ H @ beta - 2.0 * (g @ beta) + y2 + l2_prior * (diff @ diff))

    def grad(beta: np.ndarray) -> np.ndarray:
        return 2.0 * (H @ beta - g + l2_prior * (beta - prior))

    res = minimize(
        obj,
        x0=prior.copy(),
        jac=grad,
        method="SLSQP",
        bounds=[(0.0, 1.0)] * k,
        constraints=({"type": "eq", "fun": lambda b: float(np.sum(b) - 1.0), "jac": lambda _: np.ones(k)},),
        options={"ftol": 1e-12, "maxiter": 200},
    )
    beta_hat = np.clip(res.x if res.success and np.all(np.isfinite(res.x)) else prior, 0.0, 1.0)
    s = float(beta_hat.sum())
    beta_hat = beta_hat / s if s > 0 else prior.copy()
    shrunk = prior_shrinkage * prior + (1.0 - prior_shrinkage) * beta_hat
    shrunk = shrunk / float(shrunk.sum())
    return shrunk, beta_hat


def walk_forward_pillar_ml(
    panel: list[dict],
    dates,
    eval_start_t: int,
    params: ConstrainedPillarMlParams | None = None,
) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray], dict[int, np.ndarray], list[dict]]:
    """严格前向半年重训的五柱元 ML（严格清洗 label_end_idx <= refit_t）。

    返回 (scores_shrunk, scores_raw_beta, scores_equal, refit_logs)。
    """
    p = params or ConstrainedPillarMlParams()
    k_dim = len(PILLAR_NAMES_5)
    prior = np.full(k_dim, 1.0 / k_dim, dtype=float)

    # Precompute 5-pillar matrices per month
    pillars = [compute_5_pillar_matrix(m["X"]) for m in panel]

    scores_shrunk: dict[int, np.ndarray] = {}
    scores_raw: dict[int, np.ndarray] = {}
    scores_eq: dict[int, np.ndarray] = {}
    refit_logs: list[dict] = []

    cur_shrunk = prior.copy()
    cur_raw = prior.copy()
    has_fitted = False

    for idx, m in enumerate(panel):
        t = m["t"]
        if t < eval_start_t:
            continue
        day = dates[t].date() if hasattr(dates[t], "date") else dates[t]
        need_refit = (not has_fitted) or (day.month in (6, 12))
        if need_refit:
            # Gather strictly purged historical months: label_end_idx <= t
            P_list: list[np.ndarray] = []
            y_list: list[np.ndarray] = []
            w_list: list[np.ndarray] = []
            n_months = 0
            for j in range(idx):
                mj = panel[j]
                le = mj.get("label_end_idx")
                yr = mj.get("y")
                if le is None or yr is None or le > t or len(mj["cols"]) == 0:
                    continue
                age_m = max(0.0, float(idx - j))
                mw = 0.5 ** (age_m / p.half_life_months)
                n_obs = len(yr)
                P_list.append(pillars[j])
                y_list.append(yr)
                w_list.append(np.full(n_obs, mw / n_obs, dtype=float))
                n_months += 1

            if n_months >= p.min_train_months:
                P_tr = np.vstack(P_list)
                y_tr = np.concatenate(y_list)
                w_tr = np.concatenate(w_list)
                cur_shrunk, cur_raw = fit_simplex_pillar_weights(
                    P_tr, y_tr, w_tr, l2_prior=p.l2_prior, prior_shrinkage=p.prior_shrinkage,
                )
            else:
                cur_shrunk = prior.copy()
                cur_raw = prior.copy()
            has_fitted = True
            refit_logs.append({
                "date": day.isoformat(),
                "train_months": n_months,
                "weights": {name: float(val) for name, val in zip(PILLAR_NAMES_5, cur_shrunk)},
                "raw_beta": {name: float(val) for name, val in zip(PILLAR_NAMES_5, cur_raw)},
            })

        P_cur = pillars[idx]
        if len(P_cur) > 0:
            scores_shrunk[t] = P_cur @ cur_shrunk
            scores_raw[t] = P_cur @ cur_raw
            scores_eq[t] = P_cur @ prior
        else:
            scores_shrunk[t] = np.zeros(0, dtype=float)
            scores_raw[t] = np.zeros(0, dtype=float)
            scores_eq[t] = np.zeros(0, dtype=float)

    return scores_shrunk, scores_raw, scores_eq, refit_logs
