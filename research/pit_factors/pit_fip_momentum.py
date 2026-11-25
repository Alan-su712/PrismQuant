"""H3 点时 S&P 500「连续信息」动量（Frog-in-the-Pan）：纯函数选股（零未来函数）。

所有函数只会读取行索引 `t` 及之前的数据，传入更晚的行也不会改变结果。
对应研究登记：docs/research/H3_pit_fip_momentum_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class FIPParams:
    """H3 登记的全部固定参数。use_fip=False 仅用于登记里的「纯 12-1」观察项。"""

    top_k: int = 15
    keep_rank: int = 25
    mom_lookback: int = 252
    mom_skip: int = 21
    quintile_frac: float = 0.20
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 20
    use_fip: bool = True


@dataclass(frozen=True)
class FIPCandidate:
    col: int
    mom: float
    id_score: float
    rank: int


def rank_fip_candidates(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    member: np.ndarray,
    t: int,
    params: FIPParams | None = None,
) -> tuple[list[FIPCandidate], list[int]]:
    """返回 (按 ID 排序的第一层动量候选, 全部入选股票列号)。显式只取 [:t+1]。"""
    p = params or FIPParams()
    if t < p.mom_lookback:
        return [], []
    a = np.asarray(adj, dtype=float)[: t + 1]
    dv = np.asarray(dollar_volume, dtype=float)[: t + 1]
    window = a[t - p.mom_lookback : t + 1]  # 253 行：t-252 … t
    with np.errstate(invalid="ignore", divide="ignore"):
        complete = np.isfinite(window).all(axis=0) & (window > 0).all(axis=0)
        mom = window[-1 - p.mom_skip] / window[0] - 1.0
        dvol = np.median(dv[t - p.dollar_volume_window + 1 : t + 1], axis=0)
        eligible = member.astype(bool) & complete & (mom > 0.0) & (dvol >= p.min_dollar_volume)
    elig_cols = [int(c) for c in np.flatnonzero(eligible)]
    if not elig_cols:
        return [], []
    stage1 = sorted(elig_cols, key=lambda c: (-float(mom[c]), c))
    n_top = min(len(stage1), max(p.top_k, math.ceil(p.quintile_frac * len(stage1))))
    stage1 = stage1[:n_top]

    end = len(window) - p.mom_skip  # 232：窗口内到 t-21 为止
    scored: list[tuple[int, float, float]] = []
    with np.errstate(invalid="ignore", divide="ignore"):
        for c in stage1:
            rets = window[1:end, c] / window[0 : end - 1, c] - 1.0  # k ∈ [t-251, t-21]，共 231 个
            id_score = float((rets < 0).mean() - (rets > 0).mean())
            scored.append((c, float(mom[c]), id_score))
    if p.use_fip:
        scored.sort(key=lambda r: (r[2], -r[1], r[0]))
    else:
        scored.sort(key=lambda r: (-r[1], r[0]))
    cands = [FIPCandidate(col=c, mom=m, id_score=i, rank=k + 1) for k, (c, m, i) in enumerate(scored)]
    return cands, elig_cols


def select_fip_holdings(
    candidates: list[FIPCandidate],
    current_cols: list[int] | tuple[int, ...],
    params: FIPParams | None = None,
) -> list[int]:
    """保留缓冲：已持有且排名 ≤ keep_rank 的保留，空缺按排名补齐到 top_k。"""
    p = params or FIPParams()
    rank_of = {c.col: c.rank for c in candidates}
    kept = [c for c in current_cols if c in rank_of and rank_of[c] <= p.keep_rank]
    kept.sort(key=lambda c: (rank_of[c], c))
    kept = kept[: p.top_k]
    kept_set = set(kept)
    fill = [c.col for c in candidates if c.col not in kept_set][: max(0, p.top_k - len(kept))]
    return kept + fill
