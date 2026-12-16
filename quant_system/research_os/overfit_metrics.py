"""纯数学抗过拟合统计指标（Deflated Sharpe Ratio & Parameter Plateau Score）。"""

from __future__ import annotations

import math
import statistics
from typing import Any, Sequence

import numpy as np

from quant_system.research_os.hmm_regime import annual_trading_days

DEFAULT_CUMULATIVE_TRIALS = 36


def compute_deflated_sharpe_ratio(
    observed_sharpe: float,
    *,
    n_obs: int,
    n_trials: int = DEFAULT_CUMULATIVE_TRIALS,
    trials_sharpe_std: float = 0.45,
    skewness: float = 0.0,
    kurtosis: float = 3.0,
    periods_per_year: float | None = None,
    market: str | None = None,
    is_annualized: bool = True,
    trials_sharpe_std_is_per_obs: bool = False,
) -> dict[str, Any]:
    """计算 Bailey & López de Prado (2014) 缩水夏普比率 DSR 与检验结论。

    参数说明：
    - 当 `is_annualized=True`（默认）时，`observed_sharpe` 为按 `periods_per_year`（或 `market`
      对应的年交易日数：crypto=365、tradfi=252）年化后的夏普比率，将严格除以 `sqrt(eff_ppy)`
      还原为与 `n_obs` 同频率的单期夏普，彻底消除加密 365 日口径被错误除以 `sqrt(252)` 的虚高。
    - 当 `is_annualized=False` 时，`observed_sharpe` 直接视为与 `n_obs` 同频率的单期夏普。
    - `trials_sharpe_std` 默认按与 `observed_sharpe` 相同的年化口径（`sr_std_ann / sqrt(eff_ppy)`）
      换算到与 `n_obs` 一致的单期离散度，确保周频/月频/日频(252/365)/小时频等全频率量纲一致且
      年化零假设门槛 `expected_max_null_sharpe` 跨频率不变；若传入单期试验离散度，可设
      `trials_sharpe_std_is_per_obs=True`。
    """
    sr_in = float(observed_sharpe)
    if not math.isfinite(sr_in):
        raise ValueError(f"observed_sharpe 必须为有限数值，收到: {observed_sharpe!r}")
    t_len = int(n_obs)
    if t_len < 2:
        raise ValueError(f"n_obs 必须 >= 2 才可计算 DSR，收到: {n_obs!r}")
    n_tr = max(1, int(n_trials))
    sr_std_raw = float(trials_sharpe_std)
    if not math.isfinite(sr_std_raw) or sr_std_raw <= 0.0:
        raise ValueError(f"trials_sharpe_std 必须为正有限数值，收到: {trials_sharpe_std!r}")

    if periods_per_year is not None:
        eff_ppy = float(periods_per_year)
        if not math.isfinite(eff_ppy) or eff_ppy <= 0.0:
            raise ValueError(f"periods_per_year 必须为正有限数值，收到: {periods_per_year!r}")
    elif market is not None:
        eff_ppy = annual_trading_days(market)
    else:
        eff_ppy = 252.0

    if is_annualized:
        sr_d = sr_in / math.sqrt(eff_ppy)
        sr_ann = sr_in
    else:
        sr_d = sr_in
        sr_ann = sr_in * math.sqrt(eff_ppy)

    if trials_sharpe_std_is_per_obs:
        sigma_sr_d = max(1e-4, sr_std_raw)
        sr_std_ann = sigma_sr_d * math.sqrt(eff_ppy)
    else:
        sr_std_ann = max(0.05, sr_std_raw)
        # 严格与 sr_d 同频率缩放：年化试验夏普标准差除以 sqrt(eff_ppy) 还原为单期离散度，
        # 保留日频 252 行为不变的同时彻底消除周/月频虚高与小时频崩溃的量纲失配。
        sigma_sr_d = sr_std_ann / math.sqrt(eff_ppy)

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

    sk = float(skewness)
    ku = float(kurtosis)
    if not math.isfinite(sk):
        raise ValueError(f"skewness 必须为有限数值，收到: {skewness!r}")
    if not math.isfinite(ku) or ku < 1.0:
        raise ValueError(f"kurtosis 必须为 >= 1.0 的原始峰度（正态为 3.0），收到: {kurtosis!r}")
    var_adj = max(1e-8, 1.0 - sk * sr_d + ((ku - 1.0) / 4.0) * (sr_d ** 2))

    z_score = ((sr_d - sr0_d) * math.sqrt(t_len - 1)) / math.sqrt(var_adj)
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
        "observed_per_obs_sharpe": round(sr_d, 5),
        "expected_max_null_sharpe": round(sr0_d * math.sqrt(eff_ppy), 3) if is_annualized else round(sr0_d, 4),
        "periods_per_year": round(eff_ppy, 2),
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
    vals = [float(x) for x in sharpes if math.isfinite(float(x))]
    if not vals:
        return {"plateau_score": 0.0, "status": "FRAGILE_CLIFF", "min_sharpe": 0.0, "max_sharpe": 0.0, "retention_pct": 0.0}
    idx0 = max(0, min(len(vals) - 1, int(center_index)))
    base = vals[idx0]
    min_s = min(vals)
    max_s = max(vals)
    mean_s = float(np.mean(vals))
    std_s = float(np.std(vals, ddof=1)) if len(vals) > 1 else 0.0

    if base <= 0.0 or mean_s <= 0.0:
        # 中心夏普 <= 0 或邻域均值 <= 0：严禁因全负零波动 cv_penalty=1.0 拿到 35.0 高分
        retention = 0.0
        score = 0.0
    else:
        denom = max(base, 0.20)
        retention = max(0.0, min(1.05, min_s / denom))
        cv = std_s / max(mean_s, 0.20)
        cv_penalty = max(0.0, 1.0 - min(1.0, cv * 2.5))
        raw_score = 100.0 * (0.65 * min(1.0, retention) + 0.35 * cv_penalty)
        # 极微弱正夏普 (0, 0.20) 线性连续衰减至 0，避免在 0 边界出现跳变高分
        strength_scale = min(1.0, min(base, mean_s) / 0.20)
        score = max(0.0, min(100.0, raw_score * strength_scale))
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
