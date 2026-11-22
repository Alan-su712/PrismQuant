"""H5 Keller & Keuning BAA-G4：金丝雀广度 + 相对动量（纯函数，零未来函数）。

所有函数只会读取行索引 `t` 及之前的数据，传入更晚的行也不会改变结果。
对应研究登记：docs/research/H5_baa_canary_etf_registration.md（参数照搬论文，不得调参）。
论文：Keller & Keuning (2022), Bold Asset Allocation, SSRN 4166845。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar

CANARY_UNIVERSE: tuple[str, ...] = ("SPY", "EFA", "EEM", "AGG")
OFFENSIVE_G4: tuple[str, ...] = ("QQQ", "EFA", "EEM", "AGG")
OFFENSIVE_G12: tuple[str, ...] = (
    "SPY", "QQQ", "IWM", "EFA", "EEM", "VNQ", "GLD", "TLT", "IEF", "LQD", "AGG", "HYG",
)
DEFENSIVE_UNIVERSE: tuple[str, ...] = ("TIP", "TLT", "IEF", "LQD", "AGG", "SHY")
BAA_G4_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ", "EFA", "EEM", "AGG", "TIP", "TLT", "IEF", "LQD", "SHY")
MIN_DAILY_BARS = 253


@dataclass(frozen=True)
class BAAParams:
    offensive_universe: tuple[str, ...] = OFFENSIVE_G4
    offensive_top_k: int = 1
    defensive_top_k: int = 3
    canary_universe: tuple[str, ...] = CANARY_UNIVERSE
    defensive_universe: tuple[str, ...] = DEFENSIVE_UNIVERSE
    cash_proxy: str = "SHY"
    cash_defensive: bool = False


def _valid(x: float) -> bool:
    return bool(np.isfinite(x) and x > 0)


def canary_scores_13612w(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
    params: BAAParams | None = None,
) -> dict[str, float]:
    """13612W 动量；价格缺失/非正或历史不足则该标的得分为 NaN。只使用 adj[:t+1]。"""
    p = params or BAAParams()
    a = np.asarray(adj, dtype=float)[: t + 1]
    syms = list(symbols)
    out: dict[str, float] = {}
    for s in p.canary_universe:
        if s not in syms or t < 252:
            out[s] = float("nan")
            continue
        col = syms.index(s)
        px = [a[t - k, col] for k in (0, 21, 63, 126, 252)]
        if not all(_valid(v) for v in px):
            out[s] = float("nan")
            continue
        now = px[0]
        out[s] = (
            12.0 * (now / px[1] - 1.0) + 4.0 * (now / px[2] - 1.0)
            + 2.0 * (now / px[3] - 1.0) + 1.0 * (now / px[4] - 1.0)
        )
    return out


def sma13_rel_momentum(adj: np.ndarray, t: int) -> np.ndarray:
    """P[t] / mean(P[t-21k], k=0…12) - 1；任一检查点缺价/非正则为 NaN。只使用 adj[:t+1]。"""
    a = np.asarray(adj, dtype=float)[: t + 1]
    n = a.shape[1]
    if t < 252:
        return np.full(n, np.nan)
    pts = np.stack([a[t - 21 * k] for k in range(13)])
    with np.errstate(invalid="ignore", divide="ignore"):
        ok = np.isfinite(pts).all(axis=0) & (pts > 0).all(axis=0)
        rel = pts[0] / pts.mean(axis=0) - 1.0
    return np.where(ok, rel, np.nan)


def compute_baa_weights(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
    params: BAAParams | None = None,
) -> tuple[dict[str, float], str, dict[str, float]]:
    """返回 (权重, 状态 offensive|defensive|insufficient, 金丝雀得分)。权重和为 1（纯现金防御时为空）。"""
    p = params or BAAParams()
    syms = list(symbols)
    canary = canary_scores_13612w(adj, syms, t, p)
    if any(not np.isfinite(v) for v in canary.values()):
        return {}, "insufficient", canary
    rel = sma13_rel_momentum(adj, t)
    offensive = all(v > 0 for v in canary.values())

    def rel_of(s: str) -> float:
        return float(rel[syms.index(s)]) if s in syms else float("nan")

    if offensive:
        cands = [(s, rel_of(s)) for s in p.offensive_universe if np.isfinite(rel_of(s))]
        if not cands:
            return {}, "insufficient", canary
        cands.sort(key=lambda r: (-r[1], r[0]))
        top = cands[: p.offensive_top_k]
        return {s: 1.0 / len(top) for s, _ in top}, "offensive", canary

    if p.cash_defensive:
        return {}, "defensive", canary
    cash_rel = rel_of(p.cash_proxy)
    if not np.isfinite(cash_rel):
        return {}, "insufficient", canary
    cands = [(s, rel_of(s)) for s in p.defensive_universe if np.isfinite(rel_of(s))]
    cands.sort(key=lambda r: (-r[1], r[0]))
    top = cands[: p.defensive_top_k]
    weights: dict[str, float] = {}
    slot = 1.0 / p.defensive_top_k
    for s, r in top:
        target = s if r >= cash_rel else p.cash_proxy
        weights[target] = weights.get(target, 0.0) + slot
    missing = p.defensive_top_k - len(top)
    if missing > 0:
        weights[p.cash_proxy] = weights.get(p.cash_proxy, 0.0) + missing * slot
    return weights, "defensive", canary


def compute_baa_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    params: BAAParams | None = None,
) -> tuple[dict[str, float], str, dict[str, float]]:
    """用已收盘日线算在线目标权重；对齐到共同的美东日期，数据不足返回 ({}, 'insufficient', {})。"""
    p = params or BAAParams()
    needed = sorted(
        set(p.canary_universe) | set(p.offensive_universe) | set(p.defensive_universe) | {p.cash_proxy}
    )
    closes: dict[str, dict] = {}
    for sym in needed:
        by_date: dict = {}
        for b in sorted(bars_by_symbol.get(sym, []), key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) < MIN_DAILY_BARS:
            return {}, "insufficient", {}
        closes[sym] = by_date
    common = set(closes[needed[0]])
    for s in needed[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, "insufficient", {}
    adj = np.array([[closes[s][d] for s in needed] for d in dates], dtype=float)
    return compute_baa_weights(adj, needed, len(dates) - 1, p)
