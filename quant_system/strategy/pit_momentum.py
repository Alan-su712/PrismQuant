"""点时 S&P 500 波动率调整动量：纯函数选股与权重（零未来函数）。

所有函数只会读取行索引 `t` 及之前的数据，传入更晚的行也不会改变结果。
对应研究登记：docs/research/H1_pit_vol_adj_momentum_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class MomentumParams:
    """H1 登记的全部固定参数。"""

    top_k: int = 10
    keep_rank: int = 20
    mom_skip: int = 21
    mom_lookback: int = 252
    sma_window: int = 200
    vol_window: int = 63
    vol_floor: float = 0.10
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 20
    weight_cap: float = 0.20
    spy_vol_window: int = 21
    spy_vol_target: float = 0.25
    spy_vol_floor: float = 0.01
    annualization: int = 252


@dataclass(frozen=True)
class Candidate:
    """通过全部入选条件的候选股票。col 为价格矩阵中的列号。"""

    col: int
    score: float
    mom: float
    vol: float
    rank: int


def rank_candidates(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    member: np.ndarray,
    t: int,
    params: MomentumParams | None = None,
) -> list[Candidate]:
    """在信号日（行索引 t）按登记规则筛选并按得分从高到低排序。

    adj / dollar_volume 形状为 (交易日, 股票)，缺失为 NaN；member 为信号日是否 S&P 500 成分。
    函数内部显式只取 [:t+1]，更晚的数据无法影响结果。
    """
    p = params or MomentumParams()
    if t < p.mom_lookback:
        return []
    a = adj[: t + 1]
    dv = dollar_volume[: t + 1]
    window = a[t - p.mom_lookback : t + 1]  # t-252 … t，共 253 行
    with np.errstate(invalid="ignore", divide="ignore"):
        complete = np.isfinite(window).all(axis=0) & (window > 0).all(axis=0)
        mom = window[-1 - p.mom_skip] / window[0] - 1.0
        sma = a[t - p.sma_window + 1 : t + 1].mean(axis=0)
        recent = window[-(p.vol_window + 1):]
        rets = recent[1:] / recent[:-1] - 1.0
        vol = rets.std(axis=0, ddof=1) * np.sqrt(p.annualization)
        dvol = np.median(dv[t - p.dollar_volume_window + 1 : t + 1], axis=0)
        eligible = (
            member.astype(bool)
            & complete
            & (a[t] > sma)
            & (mom > 0.0)
            & np.isfinite(vol)
            & (dvol >= p.min_dollar_volume)
        )
        score = mom / np.maximum(vol, p.vol_floor)
    cols = np.flatnonzero(eligible)
    ordered = sorted(cols.tolist(), key=lambda c: (-float(score[c]), c))
    return [
        Candidate(col=c, score=float(score[c]), mom=float(mom[c]), vol=float(vol[c]), rank=i + 1)
        for i, c in enumerate(ordered)
    ]


def select_holdings(
    candidates: list[Candidate],
    current_cols: list[int] | tuple[int, ...],
    params: MomentumParams | None = None,
) -> list[int]:
    """保留缓冲：既有持仓仍入选且排名在前 keep_rank 内则保留，空缺按得分补齐到 top_k。"""
    p = params or MomentumParams()
    rank_of = {c.col: c.rank for c in candidates}
    score_of = {c.col: c.score for c in candidates}
    kept = [c for c in current_cols if c in rank_of and rank_of[c] <= p.keep_rank]
    kept.sort(key=lambda c: (-score_of[c], c))
    kept = kept[: p.top_k]
    kept_set = set(kept)
    fill = [c.col for c in candidates if c.col not in kept_set][: max(0, p.top_k - len(kept))]
    return kept + fill


def inverse_vol_weights(vols: list[float] | np.ndarray, params: MomentumParams | None = None) -> np.ndarray:
    """按 1/max(vol, 下限) 归一化，单股上限 weight_cap（迭代再分配，无法分配的部分留现金）。"""
    p = params or MomentumParams()
    v = np.asarray(vols, dtype=float)
    n = len(v)
    if n == 0:
        return np.zeros(0)
    raw = 1.0 / np.maximum(v, p.vol_floor)
    w = raw / raw.sum()
    capped = np.zeros(n, dtype=bool)
    for _ in range(n):
        over = (w > p.weight_cap + 1e-12) & ~capped
        if not over.any():
            break
        capped |= over
        w[capped] = p.weight_cap
        rest = 1.0 - p.weight_cap * capped.sum()
        free = ~capped
        if not free.any() or rest <= 0:
            break
        w[free] = raw[free] / raw[free].sum() * rest
    total = w.sum()
    if total > 1.0 + 1e-9:
        w = w / total
    return w


def market_scale(spy_adj: np.ndarray, t: int, params: MomentumParams | None = None) -> float:
    """SPY 趋势开关与波动缩放：低于 200 日均线为 0，否则 min(1, 0.25 / 21 日年化波动)。"""
    p = params or MomentumParams()
    if t < p.sma_window:
        return 0.0
    s = np.asarray(spy_adj[: t + 1], dtype=float)
    if not np.isfinite(s[t - p.sma_window + 1 : t + 1]).all():
        return 0.0
    sma = s[t - p.sma_window + 1 : t + 1].mean()
    if s[t] < sma:
        return 0.0
    recent = s[t - p.spy_vol_window : t + 1]
    if not np.isfinite(recent).all():
        return 0.0
    rets = recent[1:] / recent[:-1] - 1.0
    vol = float(rets.std(ddof=1) * np.sqrt(p.annualization))
    return float(min(1.0, p.spy_vol_target / max(vol, p.spy_vol_floor)))


def target_weights(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    member: np.ndarray,
    spy_col: int,
    t: int,
    current_cols: list[int] | tuple[int, ...],
    params: MomentumParams | None = None,
) -> tuple[dict[int, float], dict]:
    """给出信号日 t 的目标权重（列号 → 权重）与诊断信息。"""
    p = params or MomentumParams()
    scale = market_scale(adj[:, spy_col], t, p)
    cands = rank_candidates(adj, dollar_volume, member, t, p)
    info = {"scale": scale, "n_eligible": len(cands), "selected": []}
    if scale <= 0.0 or not cands:
        return {}, info
    chosen = select_holdings(cands, current_cols, p)
    by_col = {c.col: c for c in cands}
    w = inverse_vol_weights([by_col[c].vol for c in chosen], p) * scale
    info["selected"] = chosen
    return {c: float(wi) for c, wi in zip(chosen, w) if wi > 0}, info
