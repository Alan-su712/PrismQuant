"""H7 美股宽基 + 波动率管理 + 防御资产轮动：纯函数（零未来函数）。

所有函数只会读取行索引 `t` 及之前的数据，传入更晚的行也不会改变结果。
对应研究登记：docs/research/H7_us_vol_managed_core_registration.md（参数写死，不得调参）。
参考：Moreira & Muir (2017)；Faber (2007)；Antonacci (2014)。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar

EQUITY_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ", "IWM")
DEFENSIVE_UNIVERSE: tuple[str, ...] = ("GLD", "IEF", "SHY")
H7_UNIVERSE: tuple[str, ...] = EQUITY_UNIVERSE + DEFENSIVE_UNIVERSE
MIN_DAILY_BARS = 253


@dataclass(frozen=True)
class VolCoreParams:
    equity_universe: tuple[str, ...] = EQUITY_UNIVERSE
    defensive_universe: tuple[str, ...] = DEFENSIVE_UNIVERSE
    cash_proxy: str = "SHY"
    target_vol: float = 0.20
    vol_floor: float = 0.05
    vol_window: int = 21
    use_vol_scaling: bool = True
    top_equity: int = 1


def _valid(x: float) -> bool:
    return bool(np.isfinite(x) and x > 0)


def compute_vol_core_weights(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
    params: VolCoreParams | None = None,
) -> tuple[dict[str, float], dict]:
    """返回 (权重, 诊断信息)。数据不足时返回 ({}, {"status": "insufficient"})。只使用 adj[:t+1]。"""
    p = params or VolCoreParams()
    syms = list(symbols)
    a = np.asarray(adj, dtype=float)[: t + 1]
    if t < 252 or any(s not in syms for s in p.equity_universe + p.defensive_universe):
        return {}, {"status": "insufficient"}

    def px(s: str, k: int) -> float:
        return float(a[t - k, syms.index(s)])

    scores: list[tuple[str, float]] = []
    for s in p.equity_universe:
        if not all(_valid(px(s, k)) for k in (0, 126, 252)):
            continue
        scores.append((s, 0.5 * (px(s, 0) / px(s, 126) - 1.0) + 0.5 * (px(s, 0) / px(s, 252) - 1.0)))
    if not scores:
        return {}, {"status": "insufficient"}
    scores.sort(key=lambda r: (-r[1], r[0]))
    leader = scores[0][0]
    cash = p.cash_proxy
    if not (_valid(px(cash, 0)) and _valid(px(cash, 252))):
        return {}, {"status": "insufficient"}
    excess = (px(leader, 0) / px(leader, 252) - 1.0) - (px(cash, 0) / px(cash, 252) - 1.0)
    col = syms.index(leader)
    window = a[t - p.vol_window : t + 1, col]
    if not (np.isfinite(window).all() and (window > 0).all()):
        return {}, {"status": "insufficient"}
    rets = window[1:] / window[:-1] - 1.0
    vol = float(rets.std(ddof=1) * math.sqrt(252))
    if excess > 0:
        w_eq = min(1.0, p.target_vol / max(vol, p.vol_floor)) if p.use_vol_scaling else 1.0
    else:
        w_eq = 0.0
    weights: dict[str, float] = {}
    if w_eq > 0:
        top = scores[: p.top_equity]
        for s, _ in top:
            weights[s] = weights.get(s, 0.0) + w_eq / len(top)
    w_def = 1.0 - w_eq
    pick = None
    if w_def > 1e-6:
        cands = [(s, px(s, 0) / px(s, 126) - 1.0) for s in p.defensive_universe if _valid(px(s, 0)) and _valid(px(s, 126))]
        if not cands:
            return {}, {"status": "insufficient"}
        cands.sort(key=lambda r: (-r[1], r[0]))
        pick = cands[0][0]
        weights[pick] = weights.get(pick, 0.0) + w_def
    return weights, {
        "status": "ok", "leader": leader, "excess_12m": float(excess), "vol_21": vol,
        "w_eq": float(w_eq), "defensive": pick,
    }


def compute_vol_core_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    params: VolCoreParams | None = None,
) -> tuple[dict[str, float], dict]:
    """用已收盘日线算在线目标权重；对齐共同美东日期，数据不足返回 ({}, {"status": "insufficient"})。"""
    p = params or VolCoreParams()
    needed = sorted(set(p.equity_universe) | set(p.defensive_universe) | {p.cash_proxy})
    closes: dict[str, dict] = {}
    for sym in needed:
        by_date: dict = {}
        for b in sorted(bars_by_symbol.get(sym, []), key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) < MIN_DAILY_BARS:
            return {}, {"status": "insufficient"}
        closes[sym] = by_date
    common = set(closes[needed[0]])
    for s in needed[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, {"status": "insufficient"}
    adj = np.array([[closes[s][d] for s in needed] for d in dates], dtype=float)
    return compute_vol_core_weights(adj, needed, len(dates) - 1, p)
