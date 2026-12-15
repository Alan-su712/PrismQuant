"""Gârleanu & Pedersen (2013) 动态交易成本最优调仓闭式内核。

Reference:
    Gârleanu, N., & Pedersen, L. H. (2013).
    Dynamic Trading with Predictable Returns and Transaction Costs.
    The Journal of Finance, 68(6), 2309-2340.

核心闭式解（无量纲风险厌恶归一化 γ = 1，成本/风险比 κ = λ / γ）：
    1) 最优交易速率（Partial Trading Rate，Riccati 方程 a^2 + a = κ）:
        a = 2κ / (sqrt(1 + 4κ) + 1)   (0 <= κ < 1)
        a = sqrt(κ + 0.25) - 0.5      (κ >= 1)
        α = 1 / (1 + a) ∈ (0, 1]      (满足 ακ = a)
    2) 多期瞄准点衰减折扣（Aim Portfolio Decay Discount, Eq. 22）:
        w_aim(φ) = 1 / (1 + φ * a)
       快信号（φ 大）或高成本（a 大）自动降权，κ→0（a→0）或 φ=0 时自然趋于 1。
    3) 最优持仓更新:
        x_t = (1 - α) * x_{t-1} + α * (w_aim * Markowitz_t)
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np


def estimate_is_ar1_decay(
    factor_matrix: np.ndarray,
    is_end_idx: int,
    *,
    step: int = 1,
    min_obs: int = 12,
) -> dict[str, float]:
    """严格仅在样本内 [0, is_end_idx) 按调仓步长 step 估计因子一阶自回归衰减率 φ = 1 - ρ_1。

    绝不触碰 is_end_idx 及其之后的任何样本外数据（零 OOS 泄漏）。
    """
    arr = np.asarray(factor_matrix, dtype=np.float64)
    if arr.ndim == 1:
        arr = arr[:, None]
    t_total = int(arr.shape[0])
    is_cut = max(0, min(t_total, int(is_end_idx)))
    st = max(1, int(step))
    if is_cut < st * 4 or arr.shape[1] == 0:
        return {
            "rho_1": 0.5,
            "phi": 0.5,
            "half_life_steps": 1.0,
            "half_life_bars": float(st),
            "valid_series": 0.0,
        }

    is_slice = arr[:is_cut:st]
    if is_slice.shape[0] < 4:
        return {
            "rho_1": 0.5,
            "phi": 0.5,
            "half_life_steps": 1.0,
            "half_life_bars": float(st),
            "valid_series": 0.0,
        }

    rhos: list[float] = []
    for j in range(is_slice.shape[1]):
        col = is_slice[:, j]
        x0 = col[:-1]
        x1 = col[1:]
        mask = np.isfinite(x0) & np.isfinite(x1)
        if int(np.sum(mask)) < max(4, min(min_obs, is_slice.shape[0] // 2)):
            continue
        a = x0[mask]
        b = x1[mask]
        sa = float(np.std(a))
        sb = float(np.std(b))
        if sa <= 1e-12 or sb <= 1e-12:
            continue
        corr = float(np.mean((a - np.mean(a)) * (b - np.mean(b))) / (sa * sb))
        if math.isfinite(corr):
            rhos.append(max(-0.95, min(0.99, corr)))

    if not rhos:
        rho_med = 0.5
    else:
        rho_med = float(np.median(rhos))

    # 均值回归速率 φ ∈ [0.01, 0.99]：负自相关（极端快反转）按快速衰减 φ -> 0.95 处理
    phi = float(min(0.99, max(0.01, 1.0 - max(0.0, rho_med))))
    one_minus_phi = max(1e-6, min(0.9999, 1.0 - phi))
    half_life_steps = float(math.log(2.0) / max(1e-6, -math.log(one_minus_phi)))
    return {
        "rho_1": round(rho_med, 4),
        "phi": round(phi, 4),
        "half_life_steps": round(half_life_steps, 2),
        "half_life_bars": round(half_life_steps * float(st), 2),
        "valid_series": float(len(rhos)),
    }


def derive_kappa_from_fee_bps(
    fee_bps_one_way: float,
    *,
    base_kappa: float = 0.35,
    fee_sensitivity: float = 0.45,
) -> float:
    """将单边交易成本（bps）单调映射为无量纲成本/风险厌恶比 κ = λ / γ。"""
    bps = max(0.0, float(fee_bps_one_way))
    return float(max(0.0, base_kappa + fee_sensitivity * bps))


def compute_gp_trading_rate(cost_risk_ratio: float) -> tuple[float, float]:
    """返回 Gârleanu-Pedersen 闭式解 (alpha, a_coeff)（全定义域数值稳定、无溢出/无截断）。

    参数:
        cost_risk_ratio: 无量纲成本风险比 κ = λ / γ >= 0。
    返回:
        alpha: 每期向瞄准点迈进的比例 α = 1 / (1 + a) ∈ (0, 1]（κ 越大，α 越小，换手越低）。
        a_coeff: 稳态 Riccati 系数，满足 a^2 + a = κ 与 ακ = a（κ=0 时 a=0, α=1）。
    """
    kappa = max(0.0, float(cost_risk_ratio))
    if not math.isfinite(kappa):
        return 0.0, math.inf
    if kappa == 0.0:
        return 1.0, 0.0
    if kappa < 1.0:
        a_coeff = (2.0 * kappa) / (math.sqrt(1.0 + 4.0 * kappa) + 1.0)
    else:
        a_coeff = math.sqrt(kappa + 0.25) - 0.5
    alpha = 1.0 / (1.0 + a_coeff)
    return float(alpha), float(a_coeff)


def compute_aim_decay_discount(phi: float, a_coeff: float) -> float:
    """计算 Gârleanu & Pedersen (2013) Eq.(22) 多期瞄准点权重折扣 w_aim = 1 / (1 + φ * a)（γ=1）。

    快因子（φ 大）或高成本（a 大）自动降权；κ→0（a→0）或 φ=0 时自然趋于 1.0。
    """
    phi_pos = max(0.0, float(phi))
    a_pos = max(0.0, float(a_coeff))
    if phi_pos == 0.0 or a_pos == 0.0:
        return 1.0
    prod = phi_pos * a_pos
    if not math.isfinite(prod):
        return 0.0
    return float(1.0 / (1.0 + prod))


def step_gp_weights(
    prev_w: np.ndarray,
    target_w: np.ndarray,
    *,
    alpha: float,
    aim_discount: float = 1.0,
    max_gross: float = 1.0,
    max_single_weight: float | None = None,
) -> np.ndarray:
    """执行单步 Gârleanu-Pedersen 最优平滑部分调仓：
        x_t = (1 - α) * x_{t-1} + α * (aim_discount * target_w)
    """
    pw = np.asarray(prev_w, dtype=np.float64)
    tw = np.asarray(target_w, dtype=np.float64)
    if tw.size == 0:
        return np.zeros(0, dtype=np.float64)
    if pw.size != tw.size:
        pw = np.zeros_like(tw)
    a = max(0.0, min(1.0, float(alpha)))
    disc = max(0.0, min(1.0, float(aim_discount)))
    aim = tw * disc
    w = (1.0 - a) * pw + a * aim
    if max_single_weight is not None and max_single_weight > 0.0:
        lim = float(max_single_weight)
        w = np.clip(w, -lim, lim)
    gross = float(np.sum(np.abs(w)))
    if max_gross > 0.0 and gross > max_gross:
        w = w * (float(max_gross) / gross)
    return w


def build_gp_schedule_params(
    factor_matrix: np.ndarray,
    is_end_idx: int,
    *,
    fee_bps_one_way: float = 4.0,
    step: int = 1,
    kappa_override: float | None = None,
) -> dict[str, Any]:
    """一步汇总样本内 AR(1) 衰减估计与 Gârleanu-Pedersen 调仓超参。"""
    decay = estimate_is_ar1_decay(factor_matrix, is_end_idx, step=step)
    kappa = (
        max(0.0, float(kappa_override))
        if kappa_override is not None
        else derive_kappa_from_fee_bps(fee_bps_one_way)
    )
    alpha, a_coeff = compute_gp_trading_rate(kappa)
    aim_discount = compute_aim_decay_discount(decay["phi"], a_coeff)

    def _fmt_num(val: float) -> float:
        if val == 0.0 or not math.isfinite(val):
            return float(val)
        return round(val, 6) if abs(val) >= 1e-5 else float(val)

    return {
        "kappa": _fmt_num(kappa),
        "alpha": _fmt_num(alpha),
        "a_coeff": _fmt_num(a_coeff),
        "aim_discount": _fmt_num(aim_discount),
        "is_rho_1": decay["rho_1"],
        "is_phi": decay["phi"],
        "half_life_steps": decay["half_life_steps"],
        "half_life_bars": decay["half_life_bars"],
    }
