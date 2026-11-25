"""H16 PIT 标普500 超大盘 Top-100 集中趋势：纯函数（零未来函数）。

在每月末因果筛选 60 日成交额中位数最大的前 100 只 PIT 标普500 股票，
在池内按 (res_alpha_12m, high_52w, -ivol_252d) 等权截面秩打分并集中持仓。
对应研究登记：docs/research/H16_pit_megacap_trend_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.strategy.pit_ml_features import rank_normalize_1d


@dataclass(frozen=True)
class MegaCapParams:
    pool_top: int = 100
    top_k: int = 12
    keep_rank: int = 20
    dvol_power: float = 0.75
    weight_cap: float = 0.15
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 60
    equal_weight: bool = False


def power_dvol_weights(
    dvols: list[float] | np.ndarray,
    power: float = 0.75,
    cap: float = 0.15,
    equal_weight: bool = False,
) -> np.ndarray:
    """按成交额幂次加权并迭代封顶；equal_weight 时等权。"""
    v = np.asarray(dvols, dtype=float)
    n = len(v)
    if n == 0:
        return np.zeros(0)
    raw = np.ones(n) if equal_weight else np.power(np.maximum(v, 1.0), power)
    w = raw / raw.sum()
    capped = np.zeros(n, dtype=bool)
    for _ in range(n):
        over = (w > cap + 1e-12) & ~capped
        if not over.any():
            break
        capped |= over
        w[capped] = cap
        free = ~capped
        remaining = 1.0 - w[capped].sum()
        if free.any() and remaining > 0:
            w[free] = raw[free] / raw[free].sum() * remaining
        else:
            break
    return w


def rank_megacap_candidates(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    member: np.ndarray,
    spy_col: int,
    t: int,
    params: MegaCapParams | None = None,
) -> tuple[list[tuple[int, float, float]], list[tuple[int, float]]]:
    """返回 (排序后的 [(col, score, dvol), ...], Top-N 池 [(col, dvol), ...])；只读 [:t+1]。"""
    p = params or MegaCapParams()
    if t < 252:
        return [], []
    a_full = np.asarray(adj, dtype=float)[: t + 1]
    dv_full = np.asarray(dollar_volume, dtype=float)[: t + 1]

    spy_a = a_full[t - 252 : t + 1, spy_col]
    if not np.all(np.isfinite(spy_a) & (spy_a > 0)):
        return [], []

    win_px = a_full[t - 252 : t + 1]
    valid_px = np.all(np.isfinite(win_px) & (win_px > 0), axis=0)
    with np.errstate(invalid="ignore"):
        dvol_60 = np.nanmedian(dv_full[t - p.dollar_volume_window + 1 : t + 1], axis=0)

    elig = np.flatnonzero(
        np.asarray(member, dtype=bool) & valid_px & np.isfinite(dvol_60) & (dvol_60 >= p.min_dollar_volume)
    )
    if len(elig) == 0:
        return [], []

    # 按 60 日成交额中位数降序截断为超大盘池（并列按列序）
    pool_order = sorted(elig.tolist(), key=lambda c: (-float(dvol_60[c]), c))
    pool = np.array(pool_order[: p.pool_top], dtype=int)
    dvols = dvol_60[pool]

    a = win_px[:, pool]  # (253, M)
    r = a[1:] / a[:-1] - 1.0  # (252, M)
    r_spy = spy_a[1:] / spy_a[:-1] - 1.0
    X_capm = np.column_stack([np.ones(len(r_spy)), r_spy])

    coef_full = np.linalg.lstsq(X_capm, r, rcond=None)[0]
    ivol_252 = (r - X_capm @ coef_full).std(axis=0, ddof=2)

    r_skip = r[:231]
    coef_12 = np.linalg.lstsq(X_capm[:231], r_skip, rcond=None)[0]
    sig_12 = (r_skip - X_capm[:231] @ coef_12).std(axis=0, ddof=2)
    res_alpha = np.where(sig_12 > 1e-8, coef_12[0] / np.maximum(sig_12, 1e-8), 0.0)
    high_52w = a[252] / a[1:].max(axis=0)

    score = (
        rank_normalize_1d(res_alpha) + rank_normalize_1d(high_52w) + rank_normalize_1d(-ivol_252)
    ) / 3.0
    order = sorted(range(len(pool)), key=lambda i: (-float(score[i]), int(pool[i])))
    ranked = [(int(pool[i]), float(score[i]), float(dvols[i])) for i in order]
    return ranked, [(int(pool[i]), float(dvols[i])) for i in range(len(pool))]


def select_megacap_weights(
    ranked: list[tuple[int, float, float]],
    current_cols: list[int] | tuple[int, ...],
    params: MegaCapParams | None = None,
) -> dict[int, float]:
    p = params or MegaCapParams()
    if not ranked:
        return {}
    rank_of = {c: idx + 1 for idx, (c, _, _) in enumerate(ranked)}
    dvol_of = {c: dv for c, _, dv in ranked}
    kept = [c for c in current_cols if c in rank_of and rank_of[c] <= p.keep_rank]
    kept.sort(key=lambda c: (rank_of[c], c))
    chosen = kept[: p.top_k]
    chosen_set = set(chosen)
    for c, _, _ in ranked:
        if len(chosen) >= p.top_k:
            break
        if c not in chosen_set:
            chosen.append(c)
            chosen_set.add(c)
    if not chosen:
        return {}
    w = power_dvol_weights([dvol_of[c] for c in chosen], power=p.dvol_power, cap=p.weight_cap, equal_weight=p.equal_weight)
    return {c: float(wi) for c, wi in zip(chosen, w)}
