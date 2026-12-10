"""纯数学抗过拟合统计指标（Deflated Sharpe Ratio & Parameter Plateau Score）。"""

from __future__ import annotations

import math
import statistics
from typing import Any, Sequence

import numpy as np

DEFAULT_CUMULATIVE_TRIALS = 36


def compute_deflated_sharpe_ratio(
    observed_sharpe: float,
    *,
    n_obs: int,
    n_trials: int = DEFAULT_CUMULATIVE_TRIALS,
    trials_sharpe_std: float = 0.45,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
) -> dict[str, Any]:
    """计算 Bailey & López de Prado (2014) 缩水夏普比率 DSR 与检验结论。"""
    sr_ann = float(observed_sharpe)
    t_len = max(10, int(n_obs))
    n_tr = max(1, int(n_trials))
    sr_std_ann = max(0.05, float(trials_sharpe_std))

    sr_d = sr_ann / math.sqrt(252.0)
    sigma_sr_d = sr_std_ann / math.sqrt(252.0)

    std_norm = statistics.NormalDist(0.0, 1.0)
    euler_gamma = 0.5772156649015329
    if n_tr >= 2:
        p1 = min(1.0 - 1e-12, max(1e-12, 1.0 - 1.0 / n_tr))
        p2 = min(1.0 - 1e-12, max(1e-12, 1.0 - 1.0 / (n_tr * math.e)))
        sr0_d = sigma_sr_d * (
            (1.0 - euler_gamma) * std_norm.inv_cdf(p1)
            + euler_gamma * std_norm.inv_cdf(p2)
        )
    else:
        sr0_d = 0.0

    sk = float(skewness) if math.isfinite(float(skewness)) else 0.0
    ku = float(kurtosis) if (math.isfinite(float(kurtosis)) and float(kurtosis) >= 1.0) else 3.0
    var_adj = max(1e-8, 1.0 - sk * sr_d + ((ku - 1.0) / 4.0) * (sr_d ** 2))

    z_score = ((sr_d - sr0_d) * math.sqrt(max(1, t_len - 1))) / math.sqrt(var_adj)
    dsr_prob = float(std_norm.cdf(z_score))

    if dsr_prob >= 0.95:
        verdict = "SIGNIFICANT_95"
    elif dsr_prob >= 0.80:
        verdict = "MODERATE_80"
    elif dsr_prob >= 0.60:
        verdict = "MARGINAL_60"
    else:
        verdict = "UNRELIABLE_OVERFIT"

    return {
        "dsr_prob": round(dsr_prob, 4),
        "dsr_pct": round(dsr_prob * 100.0, 2),
        "z_score": round(z_score, 3),
        "observed_sharpe": round(sr_ann, 3),
        "expected_max_null_sharpe": round(sr0_d * math.sqrt(252.0), 3),
        "n_trials": n_tr,
        "trials_sharpe_std": round(sr_std_ann, 3),
        "n_obs": t_len,
        "skewness": round(sk, 3),
        "kurtosis": round(ku, 3),
        "verdict": verdict,
    }


def score_parameter_plateau(
    sharpes: Sequence[float],
    *,
    center_index: int = 2,
) -> dict[str, Any]:
    """根据 [-20%, -10%, 0%, +10%, +20%] 邻域夏普波动计算参数高原稳健度得分 [0, 100]。"""
    vals = [float(x) for x in sharpes]
    if not vals:
        return {"plateau_score": 0.0, "status": "FRAGILE_CLIFF", "min_sharpe": 0.0, "max_sharpe": 0.0, "retention_pct": 0.0}
    idx0 = max(0, min(len(vals) - 1, int(center_index)))
    base = vals[idx0]
    min_s = min(vals)
    max_s = max(vals)
    mean_s = float(np.mean(vals))
    std_s = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0

    if max(base, mean_s) <= 0.05:
        retention = 0.0
        cv_penalty = 1.0
    else:
        denom = max(base, 0.20)
        retention = max(0.0, min(1.05, min_s / denom))
        cv = std_s / max(mean_s, 0.20)
        cv_penalty = max(0.0, 1.0 - min(1.0, cv * 2.5))

    score = max(0.0, min(100.0, 100.0 * (0.65 * min(1.0, retention) + 0.35 * cv_penalty)))
    if score >= 80.0:
        status = "ROBUST_PLATEAU"
    elif score >= 60.0:
        status = "MODERATE_SLOPE"
    else:
        status = "FRAGILE_CLIFF"
    return {
        "plateau_score": round(score, 1),
        "status": status,
        "min_sharpe": round(min_s, 3),
        "max_sharpe": round(max_s, 3),
        "retention_pct": round(retention * 100.0, 1),
    }
