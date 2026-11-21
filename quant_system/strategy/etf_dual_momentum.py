"""H2 ETF 双动量：纯函数打分、排名与目标权重（零未来函数）。

所有函数只会读取行索引 `t` 及之前的数据，传入更晚的行也不会改变结果。
对应研究登记：docs/research/H2_etf_dual_momentum_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar

ETF_RISK_UNIVERSE: tuple[str, ...] = (
    "SPY", "QQQ", "IWM", "XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB", "GLD", "TLT",
)
DEFENSIVE_SYMBOL = "SHY"
ETF_DUAL_MOMENTUM_UNIVERSE: tuple[str, ...] = ETF_RISK_UNIVERSE + (DEFENSIVE_SYMBOL,)
MIN_DAILY_BARS = 253


@dataclass(frozen=True)
class DualMomentumParams:
    """H2 登记的全部固定参数。skip 仅用于登记里的 12-1 纯观察项。"""

    top_k: int = 2
    keep_rank: int = 3
    windows: tuple[int, ...] = (63, 126, 252)
    skip: int = 0
    defensive_symbol: str = DEFENSIVE_SYMBOL


@dataclass(frozen=True)
class RankedETF:
    symbol: str
    col: int
    score: float
    passes_abs: bool
    rank: int


def composite_scores(adj: np.ndarray, t: int, params: DualMomentumParams | None = None) -> np.ndarray:
    """每个标的的综合动量得分；任一点缺价/非正则为 NaN。只使用 adj[:t+1]。"""
    p = params or DualMomentumParams()
    a = np.asarray(adj, dtype=float)[: t + 1]
    n = a.shape[1]
    need = max(p.windows)
    if t < need or t - p.skip < 0:
        return np.full(n, np.nan)
    with np.errstate(invalid="ignore", divide="ignore"):
        end = a[t - p.skip]
        total = np.zeros(n)
        ok = np.isfinite(end) & (end > 0)
        for w in p.windows:
            start = a[t - w]
            ok &= np.isfinite(start) & (start > 0)
            total = total + (end / start - 1.0)
        score = total / len(p.windows)
    return np.where(ok, score, np.nan)


def rank_etfs(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
    params: DualMomentumParams | None = None,
) -> list[RankedETF]:
    """对风险资产按得分排名（不含防御资产）；passes_abs 表示得分高于防御资产。"""
    p = params or DualMomentumParams()
    syms = list(symbols)
    scores = composite_scores(adj, t, p)
    if p.defensive_symbol not in syms:
        return []
    def_score = scores[syms.index(p.defensive_symbol)]
    rows: list[tuple[str, int, float]] = [
        (s, i, float(scores[i]))
        for i, s in enumerate(syms)
        if s != p.defensive_symbol and np.isfinite(scores[i])
    ]
    rows.sort(key=lambda r: (-r[2], r[0]))
    out: list[RankedETF] = []
    for rank, (sym, col, sc) in enumerate(rows, start=1):
        passes = bool(np.isfinite(def_score) and sc > def_score)
        out.append(RankedETF(symbol=sym, col=col, score=sc, passes_abs=passes, rank=rank))
    return out


def select_target_weights(
    ranked: list[RankedETF],
    current_symbols: list[str] | tuple[str, ...],
    params: DualMomentumParams | None = None,
) -> dict[str, float]:
    """保留缓冲 + 补位；补不满的席位放防御资产。"""
    p = params or DualMomentumParams()
    by_sym = {r.symbol: r for r in ranked}
    kept = [
        s for s in current_symbols
        if s in by_sym and by_sym[s].passes_abs and by_sym[s].rank <= p.keep_rank
    ]
    kept.sort(key=lambda s: (-by_sym[s].score, s))
    kept = kept[: p.top_k]
    kept_set = set(kept)
    fill = [r.symbol for r in ranked if r.passes_abs and r.symbol not in kept_set][: max(0, p.top_k - len(kept))]
    chosen = kept + fill
    weights: dict[str, float] = {s: 1.0 / p.top_k for s in chosen}
    empty = p.top_k - len(chosen)
    if empty > 0:
        weights[p.defensive_symbol] = empty / p.top_k
    return weights


def compute_target_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    current_symbols: list[str] | tuple[str, ...],
    params: DualMomentumParams | None = None,
) -> tuple[dict[str, float], list[RankedETF]]:
    """用已收盘日线算在线目标权重。防御资产或所有风险资产数据不足则返回空。"""
    p = params or DualMomentumParams()
    closes: dict[str, dict] = {}
    for sym, bars in bars_by_symbol.items():
        by_date: dict = {}
        for b in sorted(bars, key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) >= MIN_DAILY_BARS:
            closes[sym] = by_date
    if p.defensive_symbol not in closes:
        return {}, []
    risk_syms = [s for s in ETF_RISK_UNIVERSE if s in closes]
    if not risk_syms:
        return {}, []
    syms = risk_syms + [p.defensive_symbol]
    common = set(closes[syms[0]])
    for s in syms[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, []
    adj = np.array([[closes[s][d] for s in syms] for d in dates], dtype=float)
    t = len(dates) - 1
    ranked = rank_etfs(adj, tuple(syms), t, p)
    if not ranked:
        return {}, []
    return select_target_weights(ranked, list(current_symbols), p), ranked
