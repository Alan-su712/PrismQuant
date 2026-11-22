"""H9 美股细分行业 ETF 动量（Moskowitz & Grinblatt 1999）：纯函数（零未来函数）。

所有函数只读取行索引 `t` 及之前的数据，传入更晚的行不会改变结果。
对应研究登记：docs/research/H9_us_industry_momentum_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar

INDUSTRY_UNIVERSE: tuple[str, ...] = (
    "SOXX", "IGV", "IBB", "IHI", "IHF", "IHE", "ITA", "ITB", "IYT", "IAI",
    "IAK", "IAT", "IEO", "IEZ", "IYR", "IYZ", "XLP", "XLY", "XLU", "XLB",
)
MIN_DAILY_BARS = 253


@dataclass(frozen=True)
class IndustryMomParams:
    top_k: int = 3
    keep_rank: int = 5
    skip_days: int = 21
    lookback_short: int = 126
    lookback_long: int = 252
    use_spy_guard: bool = False
    spy_sma_days: int = 200
    cash_proxy: str = "SHY"


def _valid(x: float) -> bool:
    return bool(np.isfinite(x) and x > 0)


def rank_industries(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
    params: IndustryMomParams | None = None,
) -> list[tuple[str, float]]:
    """按 6M/12M（默认跳过近 21 日）等权复合得分从高到低排序，并列按代码字母序。"""
    p = params or IndustryMomParams()
    need = max(p.lookback_long, p.lookback_short, p.skip_days)
    if t < need:
        return []
    a = np.asarray(adj, dtype=float)[: t + 1]
    t_end = t - p.skip_days
    rows: list[tuple[str, float]] = []
    for col, sym in enumerate(symbols):
        p_cur = float(a[t, col])
        p_end = float(a[t_end, col])
        p_s = float(a[t - p.lookback_short, col])
        p_l = float(a[t - p.lookback_long, col])
        if not (_valid(p_cur) and _valid(p_end) and _valid(p_s) and _valid(p_l)):
            continue
        score = 0.5 * (p_end / p_s - 1.0) + 0.5 * (p_end / p_l - 1.0)
        if np.isfinite(score):
            rows.append((sym, float(score)))
    rows.sort(key=lambda r: (-r[1], r[0]))
    return rows


def spy_above_sma(adj_spy: np.ndarray, t: int, sma_days: int = 200) -> bool:
    if t < sma_days - 1:
        return False
    win = np.asarray(adj_spy, dtype=float)[t - sma_days + 1 : t + 1]
    if not np.all(np.isfinite(win) & (win > 0)):
        return False
    return bool(win[-1] > win.mean())


def select_industry_weights(
    ranked: list[tuple[str, float]],
    current_symbols: list[str] | tuple[str, ...],
    params: IndustryMomParams | None = None,
    spy_ok: bool = True,
) -> dict[str, float]:
    """缓冲选股（已持仓且排名 <= keep_rank 保留），剩余空位按得分补齐，等权。"""
    p = params or IndustryMomParams()
    if p.use_spy_guard and not spy_ok:
        return {p.cash_proxy: 1.0}
    if not ranked:
        return {}
    rank_of = {sym: idx + 1 for idx, (sym, _) in enumerate(ranked)}
    kept = [s for s in current_symbols if s in rank_of and rank_of[s] <= p.keep_rank]
    kept.sort(key=lambda s: rank_of[s])
    chosen = kept[: p.top_k]
    for sym, _ in ranked:
        if len(chosen) >= p.top_k:
            break
        if sym not in chosen:
            chosen.append(sym)
    w = 1.0 / len(chosen)
    return {s: w for s in chosen}


def compute_industry_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    current_symbols: list[str] | tuple[str, ...],
    params: IndustryMomParams | None = None,
) -> tuple[dict[str, float], list[tuple[str, float]]]:
    """用已收盘日线算在线目标权重；对齐共同美东日期，数据不足返回 ({}, [])。"""
    p = params or IndustryMomParams()
    needed = list(INDUSTRY_UNIVERSE) + (["SPY"] if p.use_spy_guard else [])
    closes: dict[str, dict] = {}
    for sym in needed:
        by_date: dict = {}
        for b in sorted(bars_by_symbol.get(sym, []), key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) < MIN_DAILY_BARS:
            return {}, []
        closes[sym] = by_date
    common = set(closes[needed[0]])
    for s in needed[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, []
    ind_syms = list(INDUSTRY_UNIVERSE)
    adj = np.array([[closes[s][d] for s in ind_syms] for d in dates], dtype=float)
    t = len(dates) - 1
    ranked = rank_industries(adj, ind_syms, t, p)
    if not ranked:
        return {}, []
    spy_ok = True
    if p.use_spy_guard:
        spy_series = np.array([closes["SPY"][d] for d in dates], dtype=float)
        spy_ok = spy_above_sma(spy_series, t, p.spy_sma_days)
    return select_industry_weights(ranked, current_symbols, p, spy_ok=spy_ok), ranked
