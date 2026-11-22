"""H20 美股核心-卫星机制自适应 ETF 系统：纯函数（零未来函数）。

60% 宽基核心（SPY/QQQ/IWM 动量最强）+ 40% 细分行业卫星（20 行业 Top-2，缓冲 4），
仅在 SPY 同时跌破 SMA200 且 12M 跑输 SHY 的双确认熊市下将总权益降至 50%（其余转最强防御 ETF）。
对应研究登记：docs/research/H20_core_satellite_etf_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.strategy.us_industry_momentum import INDUSTRY_UNIVERSE

CORE_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ", "IWM")
DEFENSIVE_UNIVERSE: tuple[str, ...] = ("GLD", "IEF", "SHY")
CORE_SATELLITE_UNIVERSE: tuple[str, ...] = CORE_UNIVERSE + INDUSTRY_UNIVERSE + DEFENSIVE_UNIVERSE
MIN_DAILY_BARS = 253


@dataclass(frozen=True)
class CoreSatelliteParams:
    core_weight: float = 0.60
    sat_top_k: int = 2
    sat_keep_rank: int = 4
    bear_equity_scale: float = 0.50
    use_bear_guard: bool = True
    spy_sma_days: int = 200


def _valid(x: float) -> bool:
    return bool(np.isfinite(x) and x > 0)


def compute_core_satellite_weights(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
    current_sats: list[str] | tuple[str, ...] = (),
    params: CoreSatelliteParams | None = None,
) -> tuple[dict[str, float], dict]:
    """在索引 t 只读取 adj[:t+1]，返回 (权重字典, 状态信息)。"""
    p = params or CoreSatelliteParams()
    if t < 252:
        return {}, {"status": "insufficient"}
    a = np.asarray(adj, dtype=float)[: t + 1]
    idx = {s: i for i, s in enumerate(symbols)}

    # 1. 核心宽基选第 1 名
    core_scores: list[tuple[str, float]] = []
    for s in CORE_UNIVERSE:
        c = idx.get(s)
        if c is None:
            continue
        p0, p6, p12 = float(a[t, c]), float(a[t - 126, c]), float(a[t - 252, c])
        if _valid(p0) and _valid(p6) and _valid(p12):
            core_scores.append((s, 0.5 * (p0 / p6 - 1.0) + 0.5 * (p0 / p12 - 1.0)))
    if not core_scores:
        return {}, {"status": "insufficient"}
    core_scores.sort(key=lambda r: (-r[1], r[0]))
    core_pick = core_scores[0][0]

    # 2. 行业卫星（跳过近 21 日）选前 2 名（缓冲 4）
    sat_scores: list[tuple[str, float]] = []
    for s in INDUSTRY_UNIVERSE:
        c = idx.get(s)
        if c is None:
            continue
        p_cur, p_end, p6, p12 = float(a[t, c]), float(a[t - 21, c]), float(a[t - 126, c]), float(a[t - 252, c])
        if _valid(p_cur) and _valid(p_end) and _valid(p6) and _valid(p12):
            sat_scores.append((s, 0.5 * (p_end / p6 - 1.0) + 0.5 * (p_end / p12 - 1.0)))
    if len(sat_scores) < p.sat_top_k:
        return {}, {"status": "insufficient"}
    sat_scores.sort(key=lambda r: (-r[1], r[0]))
    rank_of = {s: r + 1 for r, (s, _) in enumerate(sat_scores)}
    kept = [s for s in current_sats if s in rank_of and rank_of[s] <= p.sat_keep_rank]
    kept.sort(key=lambda s: (rank_of[s], s))
    sat_picks = kept[: p.sat_top_k]
    for s, _ in sat_scores:
        if len(sat_picks) >= p.sat_top_k:
            break
        if s not in sat_picks:
            sat_picks.append(s)

    # 3. 双确认熊市护盾
    bear = False
    if p.use_bear_guard:
        c_spy, c_shy = idx.get("SPY"), idx.get("SHY")
        if c_spy is None or c_shy is None:
            return {}, {"status": "insufficient"}
        spy_win = a[t - p.spy_sma_days + 1 : t + 1, c_spy]
        if not np.all(np.isfinite(spy_win) & (spy_win > 0)):
            return {}, {"status": "insufficient"}
        spy_0, spy_12 = float(a[t, c_spy]), float(a[t - 252, c_spy])
        shy_0, shy_12 = float(a[t, c_shy]), float(a[t - 252, c_shy])
        if not (_valid(spy_0) and _valid(spy_12) and _valid(shy_0) and _valid(shy_12)):
            return {}, {"status": "insufficient"}
        bear = bool((spy_0 < float(spy_win.mean())) and ((spy_0 / spy_12) < (shy_0 / shy_12)))

    eq_scale = p.bear_equity_scale if bear else 1.0
    def_scale = 1.0 - eq_scale

    weights: dict[str, float] = {}
    if eq_scale > 1e-9:
        w_core = eq_scale * p.core_weight
        w_sat = eq_scale * (1.0 - p.core_weight) / len(sat_picks)
        weights[core_pick] = weights.get(core_pick, 0.0) + w_core
        for s in sat_picks:
            weights[s] = weights.get(s, 0.0) + w_sat

    def_pick = None
    if def_scale > 1e-9:
        def_scores: list[tuple[str, float]] = []
        for s in DEFENSIVE_UNIVERSE:
            c = idx.get(s)
            if c is None:
                continue
            p0, p6 = float(a[t, c]), float(a[t - 126, c])
            if _valid(p0) and _valid(p6):
                def_scores.append((s, p0 / p6 - 1.0))
        if not def_scores:
            return {}, {"status": "insufficient"}
        def_scores.sort(key=lambda r: (-r[1], r[0]))
        def_pick = def_scores[0][0]
        weights[def_pick] = weights.get(def_pick, 0.0) + def_scale

    return weights, {
        "status": "ok",
        "bear": bear,
        "eq_scale": eq_scale,
        "core": core_pick,
        "sats": sat_picks,
        "defensive": def_pick,
        "sat_eligible": [s for s, _ in sat_scores],
    }


def compute_core_satellite_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    current_symbols: list[str] | tuple[str, ...] = (),
    params: CoreSatelliteParams | None = None,
) -> tuple[dict[str, float], dict]:
    closes: dict[str, dict] = {}
    for sym in CORE_SATELLITE_UNIVERSE:
        by_date: dict = {}
        for b in sorted(bars_by_symbol.get(sym, []), key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) < MIN_DAILY_BARS:
            return {}, {"status": "insufficient"}
        closes[sym] = by_date
    common = set(closes[CORE_SATELLITE_UNIVERSE[0]])
    for s in CORE_SATELLITE_UNIVERSE[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, {"status": "insufficient"}
    adj = np.array([[closes[s][d] for s in CORE_SATELLITE_UNIVERSE] for d in dates], dtype=float)
    cur_sats = [s for s in current_symbols if s in INDUSTRY_UNIVERSE]
    return compute_core_satellite_weights(adj, CORE_SATELLITE_UNIVERSE, len(dates) - 1, cur_sats, params)
