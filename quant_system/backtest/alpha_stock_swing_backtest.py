"""2020 年至今高弹性美股波段择时引擎（alpha_stock_swing V2.1 vs V3）严格零未来函数对照回测脚本。

包含两组独立严格零未来函数验证（绝不触碰 holdout/）：
1. DS1 — 实时 20 只高弹性美股进攻池（2020-01 至今；明确披露存在主题/幸存者偏差）：
   - V2.1 基线 (0杠杆)：禁熊市飞刀 + 归一化逆波动率 (42% cap) + VIX 倒挂 0.78× + 无 SMA200/FastBull
   - V3 零杠杆 (ScorePow+SMA200)：ScorePower(2.0) 强弱配权 (16%–55%) + SMA200 深熊防死猫跳 + FastBull
   - V3 默认推荐 1.35x (10bps)：V3 + 平静牛市 1.35× 顺风融资（6.5% 年化日计息 + 退出顺风自动降杠杆减仓）
   - V3 1.35x 压力测试 (20bps)：双倍单边滑点压力检验
2. DS2 — 无幸存者偏差对照组（2017–2024 pre2025 标普 500 Top-40 流动股，严格按 2016 年历史成交额选池，绝不触碰 holdout/）。
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.experimental.quantum_lab_pipeline import (
    ExperimentalV45Engine,
    _bars_to_simple_array,
    precompute_experimental_feature_bank,
)
from quant_system.options.cboe_vol import load_cboe_vol_pre2025
from quant_system.options.live_vol_signal import fetch_cboe_vol_history
from quant_system.paths import BACKTEST_DIR, CACHE_DIR, ROOT
from quant_system.strategy.alpha_ml_scorer import (
    MLModelState,
    fit_causal_ridge_from_bars,
    predict_ml_score_bonus,
)
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_BENCHMARK_SYMBOL,
    ALPHA_STOCK_UNIVERSE,
    AlphaParams,
    MarketRegime,
    StockSnapshot,
    _ema_series,
    compute_calm_bull_multiplier,
    compute_normalized_slot_weights,
    compute_stock_snapshot,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)

BT_BAR_CACHE = CACHE_DIR / "alpha_bt_bars"
BT_RESULT_PATH = BACKTEST_DIR / "alpha_stock_swing_2020_now.json"
PRE2025_PRICES = ROOT / "data_clean" / "pre2025" / "prices.parquet"
INITIAL_CAPITAL = 10_000.0


@dataclass
class _Pos:
    symbol: str
    qty: float
    entry_price: float
    high_water_mark: float
    entry_mode: str
    entry_day_idx: int


def fetch_or_load_daily_bars(symbols: tuple[str, ...], start_year: int = 2019) -> dict[str, list[Bar]]:
    """从嘉信只读拉取历史日线并本地 Parquet 缓存（绝不碰 holdout/）。"""
    BT_BAR_CACHE.mkdir(parents=True, exist_ok=True)
    today_tag = datetime.now(ET).strftime("%Y-%m-%d")
    start_dt = datetime(start_year, 6, 1, 0, 0, tzinfo=timezone.utc)
    end_dt = datetime.now(timezone.utc)

    client = None
    out: dict[str, list[Bar]] = {}
    for sym in symbols:
        cache_file = BT_BAR_CACHE / f"{sym}_{today_tag}.parquet"
        if not cache_file.is_file():
            # 优先复用同日已有缓存，其次通过嘉信拉取
            existing = sorted(BT_BAR_CACHE.glob(f"{sym}_*.parquet"))
            if existing and existing[-1].stat().st_size > 0:
                df = pd.read_parquet(existing[-1])
            else:
                if client is None:
                    from quant_system.broker.schwab_client import SchwabClient

                    client = SchwabClient()
                bars = client.daily_bars(sym, start=start_dt, end=end_dt)
                rows = [
                    {
                        "date": b.timestamp.astimezone(ET).date().isoformat(),
                        "open": b.open, "high": b.high, "low": b.low, "close": b.close, "volume": b.volume,
                    }
                    for b in bars
                ]
                df = pd.DataFrame(rows).drop_duplicates(subset=["date"]).sort_values("date")
                if not df.empty:
                    df.to_parquet(cache_file, index=False)
        else:
            df = pd.read_parquet(cache_file)
        parsed: list[Bar] = []
        for r in df.itertuples(index=False):
            d = date.fromisoformat(str(r.date))
            ts = datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc)
            parsed.append(Bar(sym, ts, float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)))
        out[sym] = parsed
    return out


def _calc_stats(nav: np.ndarray) -> dict:
    n = len(nav)
    if n < 2:
        return {"total_ret": 0.0, "cagr": 0.0, "sharpe": 0.0, "mdd": 0.0, "vol": 0.0}
    rets = nav[1:] / nav[:-1] - 1.0
    years = (n - 1) / 252.0
    total = float(nav[-1] / nav[0] - 1.0)
    cagr = float((nav[-1] / nav[0]) ** (1.0 / max(years, 1e-6)) - 1.0)
    vol = float(np.std(rets, ddof=1) * math.sqrt(252.0)) if len(rets) > 1 else 0.0
    sharpe = float((np.mean(rets) * 252.0) / vol) if vol > 1e-9 else 0.0
    peak = np.maximum.accumulate(nav)
    mdd = float(np.min(nav / peak - 1.0))
    return {"total_ret": total, "cagr": cagr, "sharpe": sharpe, "mdd": mdd, "vol": vol}


def _yearly_returns(dates: list[date], nav: np.ndarray) -> dict[str, float]:
    out: dict[str, float] = {}
    years = sorted({d.year for d in dates})
    for yr in years:
        idxs = [i for i, d in enumerate(dates) if d.year == yr]
        if not idxs:
            continue
        i0 = max(0, idxs[0] - 1)
        i1 = idxs[-1]
        out[str(yr)] = float(nav[i1] / nav[i0] - 1.0)
    return out


def _wilder_rsi_all(closes: np.ndarray, period: int) -> np.ndarray:
    """精确复现 `alpha_stock_swing._rsi_wilder` 的滚动区间定义（尾窗 period*4+1 根涨跌）。"""
    n = len(closes)
    out = np.full(n, 50.0, dtype=float)
    if n < period + 2:
        return out
    d = np.diff(closes)
    g = np.where(d > 0.0, d, 0.0)
    lo = np.where(d < 0.0, -d, 0.0)
    w = period * 4 + 1
    for i in range(period + 1, n):
        s0 = max(0, i - w)
        gg = g[s0:i]
        ll = lo[s0:i]
        ag = float(gg[:period].mean())
        al = float(ll[:period].mean())
        for gv, lv in zip(gg[period:], ll[period:]):
            ag = (ag * (period - 1) + float(gv)) / period
            al = (al * (period - 1) + float(lv)) / period
        out[i] = (100.0 if ag > 1e-12 else 50.0) if al <= 1e-12 else (100.0 - 100.0 / (1.0 + ag / al))
    return out


def _wilder_atr_all(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> np.ndarray:
    """精确复现 `alpha_stock_swing._atr14` 的滚动定义（尾窗 period*3 根 TR）。"""
    n = len(closes)
    out = closes * 0.03
    if n < period + 1:
        return out
    pc = closes[:-1]
    tr = np.maximum(highs[1:] - lows[1:], np.maximum(np.abs(highs[1:] - pc), np.abs(lows[1:] - pc)))
    w = period * 3
    for i in range(period, n):
        s0 = max(0, i - w)
        t = tr[s0:i]
        val = float(t[:period].mean())
        for x in t[period:]:
            val = (val * (period - 1) + float(x)) / period
        out[i] = val if (math.isfinite(val) and val > 0.0) else closes[i] * 0.03
    return out


def precompute_stock_arrays(bars: list[Bar]) -> dict:
    """预计算单只标的严格因果日频技术指标数组，保持与在线策略数学等价。"""
    n = len(bars)
    dates = [b.timestamp.astimezone(ET).date() for b in bars]
    d2i = {d: i for i, d in enumerate(dates)}
    o = np.asarray([float(b.open) for b in bars], dtype=float)
    h = np.asarray([float(b.high) for b in bars], dtype=float)
    l = np.asarray([float(b.low) for b in bars], dtype=float)
    c = np.asarray([float(b.close) for b in bars], dtype=float)
    v = np.asarray([max(0.0, float(b.volume)) for b in bars], dtype=float)

    ema5 = _ema_series(c, 5)
    ema10 = _ema_series(c, 10)
    ema20 = _ema_series(c, 20)
    ema50 = _ema_series(c, 50)
    atr14 = _wilder_atr_all(h, l, c, 14)
    rsi2 = _wilder_rsi_all(c, 2)
    rsi5 = _wilder_rsi_all(c, 5)

    sma20 = np.full(n, np.nan)
    std20 = np.full(n, np.nan)
    avgv20 = np.full(n, np.nan)
    high20 = np.full(n, np.nan)
    vol20 = np.full(n, 0.35)
    if n >= 20:
        sw_c = np.lib.stride_tricks.sliding_window_view(c, 20)
        sma20[19:] = sw_c.mean(axis=1)
        std20[19:] = sw_c.std(axis=1, ddof=1)
        avgv20[19:] = np.lib.stride_tricks.sliding_window_view(v, 20).mean(axis=1)
        high20[19:] = np.lib.stride_tricks.sliding_window_view(h, 20).max(axis=1)
    if n >= 21:
        dr = c[1:] / c[:-1] - 1.0
        vol20[20:] = np.lib.stride_tricks.sliding_window_view(dr, 20).std(axis=1, ddof=1) * math.sqrt(252.0)

    ret5 = np.zeros(n)
    ret20 = np.zeros(n)
    ret63 = np.zeros(n)
    if n > 5:
        ret5[5:] = c[5:] / c[:-5] - 1.0
    if n > 20:
        ret20[20:] = c[20:] / c[:-20] - 1.0
    if n > 63:
        ret63[63:] = c[63:] / c[:-63] - 1.0
    ret63[:63] = ret20[:63]

    sma200 = np.empty(n, dtype=float)
    if n > 0:
        csum = np.cumsum(c)
        if n < 200:
            sma200 = csum / np.arange(1, n + 1, dtype=float)
        else:
            sma200[:199] = csum[:199] / np.arange(1, 200, dtype=float)
            sma200[199:] = np.lib.stride_tricks.sliding_window_view(c, 200).mean(axis=1)
    sma200_falling = np.zeros(n, dtype=bool)
    if n >= 220:
        sma200_falling[219:] = sma200[219:] < sma200[199 : n - 20]

    br = np.maximum(h - l, 1e-6)
    cpos = (c - l) / br
    rs_ok = (c > o) | (cpos >= 0.55)
    if n >= 2:
        rs_ok[1:] |= c[1:] >= c[:-1] * 1.003

    return {
        "n": n, "dates": dates, "d2i": d2i, "o": o, "h": h, "l": l, "c": c, "v": v,
        "ema5": ema5, "ema10": ema10, "ema20": ema20, "ema50": ema50, "atr14": atr14,
        "rsi2": rsi2, "rsi5": rsi5, "sma20": sma20, "std20": std20, "avgv20": avgv20,
        "high20": high20, "vol20": vol20, "ret5": ret5, "ret20": ret20, "ret63": ret63, "rs_ok": rs_ok,
        "sma200": sma200, "sma200_falling": sma200_falling,
    }


def make_snapshot_from_arrays(
    sym: str,
    arr: dict,
    i: int,
    reg: MarketRegime,
    p: AlphaParams,
) -> StockSnapshot | None:
    """用预计算数组在索引 i 处生成与 `compute_stock_snapshot` 等价的 StockSnapshot。"""
    if i < 52:
        return None
    px = float(arr["c"][i])
    e5 = float(arr["ema5"][i])
    e10 = float(arr["ema10"][i])
    e20 = float(arr["ema20"][i])
    e50 = float(arr["ema50"][i])
    atr = float(arr["atr14"][i])
    r2 = float(arr["rsi2"][i])
    r5 = float(arr["rsi5"][i])
    z20 = float((px - arr["sma20"][i]) / max(float(arr["std20"][i]), px * 0.005))
    r5d = float(arr["ret5"][i])
    r20d = float(arr["ret20"][i])
    r63d = float(arr["ret63"][i])
    rs20 = r20d - reg.ret20
    rs63 = r63d - reg.ret63
    vol20 = float(arr["vol20"][i])
    av20 = float(arr["avgv20"][i])
    vrat = float(arr["v"][i] / av20) if av20 > 1.0 else 1.0
    hi20 = float(arr["high20"][i])
    d_e20 = px / e20 - 1.0

    mode = "WATCH"
    rs20_s = rs20 * 80.0
    score = 40.0 + (-25.0 if rs20_s < -25.0 else (25.0 if rs20_s > 25.0 else rs20_s))
    is_bear = reg.state == "BEAR_CRASH"
    allow_dip = (not is_bear) or p.allow_bear_dip
    oversold = (r2 <= 10.0 and z20 <= -1.9) if is_bear else (r2 <= 18.0 or r5 <= 28.0 or z20 <= -1.55)
    not_broken = (px >= 0.72 * e50) if is_bear else (px >= 0.85 * e50)
    if allow_dip and oversold and not_broken and bool(arr["rs_ok"][i]):
        mode = "DIP_REVERSAL"
        t1 = (25.0 - r2) * 0.85
        t1 = 0.0 if t1 < 0.0 else (20.0 if t1 > 20.0 else t1)
        t2 = (-z20 - 1.0) * 10.0
        t2 = 0.0 if t2 < 0.0 else (14.0 if t2 > 14.0 else t2)
        t3 = rs63 * 22.0
        t3 = -8.0 if t3 < -8.0 else (10.0 if t3 > 10.0 else t3)
        raw_s = 64.0 + t1 + t2 + t3
        score = 0.0 if raw_s < 0.0 else (100.0 if raw_s > 100.0 else raw_s)
    elif not is_bear:
        rs_gate = 0.04 if reg.state == "CAUTIOUS" else 0.01
        tok = (px > e20) and (e20 > e50) and (rs20 >= rs_gate) and (rs63 >= -0.02)
        if reg.state == "CAUTIOUS":
            tok = tok and (px > e10)
        if tok and (r5 <= 82.0) and (d_e20 <= 0.22):
            mode = "TREND_LEADER"
            msh = r63d / max(vol20, 0.22)
            bo = 9.0 if (px >= hi20 * 0.985 and vrat >= 1.10) else 0.0
            pb_b = 8.0 if (-0.018 <= (px / e10 - 1.0) <= 0.025 and r5 <= 62.0) else 0.0
            t1 = msh * 18.0
            t1 = -12.0 if t1 < -12.0 else (26.0 if t1 > 26.0 else t1)
            t2 = rs20 * 110.0
            t2 = -8.0 if t2 < -8.0 else (18.0 if t2 > 18.0 else t2)
            raw_s = 52.0 + t1 + t2 + bo + pb_b
            score = 0.0 if raw_s < 0.0 else (100.0 if raw_s > 100.0 else raw_s)

    return StockSnapshot(
        symbol=sym, price=round(px, 4), prev_close=round(px, 4), prev_low=round(float(arr["l"][i]), 4),
        ema5=round(e5, 4), ema10=round(e10, 4), ema20=round(e20, 4), ema50=round(e50, 4), atr14=round(atr, 4),
        rsi2=round(r2, 2), rsi5=round(r5, 2), z20=round(z20, 3), ret5=round(r5d, 4), ret20=round(r20d, 4),
        ret63=round(r63d, 4), rs20=round(rs20, 4), rs63=round(rs63, 4), vol20_ann=round(vol20, 4),
        vol_ratio=round(vrat, 3), high20=round(hi20, 4), dist_ema20=round(d_e20, 4), entry_mode=mode,
        score=round(score, 1), reason="",
    )


def _regime_from_arrays(
    qqq_arr: dict,
    di: int,
    *,
    vix_level: float | None,
    params: AlphaParams,
) -> MarketRegime:
    """用预计算数组在索引 di 处生成与 `evaluate_market_regime` 比特级一致的 MarketRegime。"""
    qpx = float(qqq_arr["c"][di])
    qs200 = float(qqq_arr["sma200"][di])
    if di < 51:
        return MarketRegime(
            "CAUTIOUS", qpx, qpx, qpx, 0.0, 0.0,
            params.max_positions, params.cautious_target_weight, "",
            sma200=qs200, sma200_falling=False,
        )
    qe20 = float(qqq_arr["ema20"][di])
    qe50 = float(qqq_arr["ema50"][di])
    qr20 = float(qqq_arr["ret20"][di])
    qr63 = float(qqq_arr["ret63"][di])
    qs200_fall = bool(qqq_arr["sma200_falling"][di])
    below_falling_200 = bool(params.sma200_bull_guard and (di + 1) >= 200 and (qpx < qs200) and qs200_fall)
    vix_val = (
        float(vix_level)
        if (vix_level is not None and math.isfinite(float(vix_level)))
        else None
    )

    if (qpx < qe50 and qe20 < qe50) or (
        below_falling_200 and vix_val is not None and vix_val >= params.secular_bear_panic_vix
    ):
        bear_pos = params.bear_max_positions if params.allow_bear_dip else 0
        return MarketRegime(
            "BEAR_CRASH", qpx, qe20, qe50, qr20, qr63,
            bear_pos, params.bear_target_weight, "",
            sma200=qs200, sma200_falling=qs200_fall,
        )
    if qpx >= qe50 and (qe20 >= qe50 or (params.fast_bull_entry and not below_falling_200 and qpx >= qe20)):
        if below_falling_200:
            return MarketRegime(
                "CAUTIOUS", qpx, qe20, qe50, qr20, qr63,
                min(2, params.max_positions), 0.25, "防熊市死猫跳诱多",
                sma200=qs200, sma200_falling=qs200_fall,
            )
        return MarketRegime(
            "BULL_OFFENSE", qpx, qe20, qe50, qr20, qr63,
            params.max_positions, params.bull_target_weight, "",
            sma200=qs200, sma200_falling=qs200_fall,
        )
    c_slots = (
        1
        if (below_falling_200 and vix_val is not None and vix_val >= params.secular_bear_cautious_vix)
        else params.max_positions
    )
    return MarketRegime(
        "CAUTIOUS", qpx, qe20, qe50, qr20, qr63,
        c_slots, params.cautious_target_weight, "",
        sma200=qs200, sma200_falling=qs200_fall,
    )


def _build_exp_feature_bank_from_bars(
    bars_by_sym: dict[str, list[Bar]],
    universe: Sequence[str],
    cboe_hist: dict[str, dict[str, float]] | None = None,
) -> dict:
    """严格因果预计算 V4.5 十维实验数学特征库（供同数据集多方案共享复用）。"""
    qqq_arr = _bars_to_simple_array(bars_by_sym[ALPHA_BENCHMARK_SYMBOL])
    arrays_by_sym = {
        sym: _bars_to_simple_array(bars_by_sym[sym])
        for sym in universe
        if sym != ALPHA_BENCHMARK_SYMBOL and sym in bars_by_sym and bars_by_sym[sym]
    }
    return precompute_experimental_feature_bank(arrays_by_sym, qqq_arr, cboe_hist=cboe_hist)


def _print_v45_telemetry(title: str, res: dict) -> None:
    exp = res.get("experimental") if isinstance(res, dict) else None
    if not isinstance(exp, dict):
        return
    csevo = exp.get("csevo_weights") or {}
    csevo_str = " / ".join(f"{k}={float(v):.1%}" for k, v in csevo.items())
    print(f"\n  [{title} · V4.5 自进化遥测]")
    print(
        f"    SE-SymEvo: Gen {exp.get('generation', 0)} ｜ "
        f"已晋升 {exp.get('total_graduated', 0)} ｜ 已淘汰 {exp.get('total_culled', 0)} ｜ "
        f"育苗舱 {exp.get('nursery_count', 0)}"
    )
    print(
        f"    #1 符号公式: {exp.get('top_formula') or '(育苗演化中)'} "
        f"(OOS Rank IC = {float(exp.get('top_formula_ic', 0.0)):+.4f})"
    )
    print(f"    CSEvo 后验权重: {csevo_str}")


def simulate_alpha_backtest(
    bars_by_sym: dict[str, list[Bar]],
    *,
    params: AlphaParams,
    universe: Sequence[str] = ALPHA_STOCK_UNIVERSE,
    start_date: date = date(2020, 1, 2),
    cost_bps: float = 10.0,
    use_ml: bool = False,
    use_inv_vol: bool = False,
    use_vix_shield: bool = False,
    use_pct_rotate: bool = True,
    allow_margin: bool = False,
    margin_rate_ann: float = 0.065,
    cboe_hist: dict[str, dict[str, float]] | None = None,
    experimental_mode: str | None = None,
    exp_feature_bank: dict | None = None,
    precomputed_arrays: dict[str, dict] | None = None,
    exp_signal_cache: dict | None = None,
    monthly_universe_by_ym: Mapping[str, Sequence[str]] | None = None,
) -> dict:
    """严格 t 日收盘决策 -> t+1 日开盘按 cost_bps 单边滑点成交的零未来函数日线仿真（支持月度无后视镜动态选池、1.35× 顺风融资与 V4.5 实验引擎）。"""
    qqq_bars = bars_by_sym[ALPHA_BENCHMARK_SYMBOL]
    all_dates = [b.timestamp.astimezone(ET).date() for b in qqq_bars]
    eval_start = next(i for i, d in enumerate(all_dates) if d >= start_date)

    all_pool_syms = list(
        dict.fromkeys([
            *universe,
            *(
                sym
                for seq in (monthly_universe_by_ym.values() if monthly_universe_by_ym else ())
                for sym in seq
            ),
        ])
    )

    fast_arrs: dict[str, dict] | None = None
    if not use_ml:
        if precomputed_arrays is not None:
            fast_arrs = precomputed_arrays
        else:
            needed_syms = list(dict.fromkeys([ALPHA_BENCHMARK_SYMBOL, *all_pool_syms]))
            fast_arrs = {
                sym: precompute_stock_arrays(bars_by_sym[sym])
                for sym in needed_syms
                if sym in bars_by_sym and bars_by_sym[sym]
            }

    if experimental_mode is not None:
        eff_exp_mode = str(experimental_mode)
    elif (not use_inv_vol) or params.sizing_mode == "norm_invvol":
        eff_exp_mode = "off"
    else:
        eff_exp_mode = str(getattr(params, "experimental_mode", "off"))

    exp_fb: dict | None = None
    exp_engine: ExperimentalV45Engine | None = None
    if eff_exp_mode != "off":
        exp_fb = (
            exp_feature_bank
            if exp_feature_bank is not None
            else _build_exp_feature_bank_from_bars(bars_by_sym, universe, cboe_hist=cboe_hist)
        )
        exp_engine = ExperimentalV45Engine(
            experimental_mode=eff_exp_mode,
            feature_bank=exp_fb,
            cost_bps=cost_bps,
            margin_rate_ann=margin_rate_ann,
            signal_cache=exp_signal_cache,
        )

    bar_idx_by_sym: dict[str, dict[date, int]] = {}
    for sym, blist in bars_by_sym.items():
        bar_idx_by_sym[sym] = {b.timestamp.astimezone(ET).date(): idx for idx, b in enumerate(blist)}

    # 严格因果前向填充 CBOE 波动率指标（仅用 <= d 数据，绝不回填未来均值）
    cboe_hist = cboe_hist or {}
    vix_raw = cboe_hist.get("vix") or {}
    vix3m_raw = cboe_hist.get("vix3m") or {}
    vix_by_day: dict[str, float | None] = {}
    ratio_by_day: dict[str, float] = {}
    lv: float | None = None
    lv3: float | None = None
    for d in all_dates:
        ds = d.isoformat()
        if ds in vix_raw:
            lv = float(vix_raw[ds])
        if ds in vix3m_raw:
            lv3 = float(vix3m_raw[ds])
        vix_by_day[ds] = lv
        ratio_by_day[ds] = (lv / lv3) if (lv is not None and lv3 is not None and lv3 > 5.0) else 0.92

    cash = INITIAL_CAPITAL
    positions: dict[str, _Pos] = {}
    pending_sells: set[str] = set()
    pending_trims: dict[str, float] = {}
    pending_buys: list[tuple[str, str, float]] = []
    pending_buy_mult: float = 1.0
    stopped_cooldown: dict[str, int] = {}
    missing_bar_streak: dict[str, int] = {}
    last_known_close: dict[str, float] = {}

    nav_list: list[float] = []
    eval_dates: list[date] = []
    inv_ratios: list[float] = []
    trade_pnls: list[float] = []
    exit_counts: dict[str, int] = {}
    entry_counts: dict[str, int] = {}
    cost_mult = cost_bps / 10_000.0
    margin_interest_usd = 0.0
    max_gross_ratio = 0.0

    ml_model: MLModelState | None = None
    last_ml_fit_idx = -999

    for d_idx in range(eval_start, len(all_dates)):
        day = all_dates[d_idx]
        day_s = day.isoformat()
        eval_dates.append(day)

        # 0. 每日扣减过夜融资借入利息（年化 margin_rate_ann / 252）
        if cash < -1e-6:
            interest = abs(cash) * (margin_rate_ann / 252.0)
            cash -= interest
            margin_interest_usd += interest

        # 1. t+1 开盘执行昨日排定的清仓卖出
        if pending_sells:
            for sym in list(pending_sells):
                pending_trims.pop(sym, None)
                pos = positions.get(sym)
                if pos is None:
                    continue
                b_i = bar_idx_by_sym[sym].get(day)
                if b_i is None:
                    continue
                exec_px = bars_by_sym[sym][b_i].open * (1.0 - cost_mult)
                cash += pos.qty * exec_px
                trade_pnls.append(exec_px / pos.entry_price - 1.0)
                positions.pop(sym, None)
            pending_sells.clear()

        # 1b. t+1 开盘在买入前执行等比例降杠杆减仓卖出
        if pending_trims:
            for sym, trim_frac in list(pending_trims.items()):
                pos = positions.get(sym)
                if pos is None or trim_frac <= 0.0:
                    continue
                b_i = bar_idx_by_sym[sym].get(day)
                if b_i is None:
                    continue
                sell_qty = pos.qty * min(1.0, float(trim_frac))
                if sell_qty <= 1e-9:
                    continue
                exec_px = bars_by_sym[sym][b_i].open * (1.0 - cost_mult)
                cash += sell_qty * exec_px
                pos.qty -= sell_qty
                if pos.qty <= 1e-6:
                    trade_pnls.append(exec_px / pos.entry_price - 1.0)
                    positions.pop(sym, None)
            pending_trims.clear()

        # 2. t+1 开盘执行昨日排定的买入
        if pending_buys:
            open_pos_val = sum(
                pos.qty * (bars_by_sym[s][bar_idx_by_sym[s][day]].open if day in bar_idx_by_sym[s] else pos.entry_price)
                for s, pos in positions.items()
            )
            open_eq = cash + open_pos_val
            if open_eq > 0.0:
                max_lev = (
                    min(max(1.0, float(params.calm_bull_leverage)), max(1.0, pending_buy_mult))
                    if allow_margin
                    else 1.0
                )
                cur_gross = open_pos_val
                for sym, mode, w in pending_buys:
                    if sym in positions or len(positions) >= params.max_positions:
                        continue
                    b_i = bar_idx_by_sym[sym].get(day)
                    if b_i is None:
                        continue
                    exec_px = bars_by_sym[sym][b_i].open * (1.0 + cost_mult)
                    if exec_px <= 0.0:
                        continue
                    if allow_margin:
                        rem_gross = max(0.0, open_eq * max_lev - cur_gross)
                        notional = min(open_eq * w, rem_gross)
                    else:
                        notional = min(open_eq * w, max(0.0, cash))
                    if notional < 100.0:
                        continue
                    qty = notional / exec_px
                    cash -= notional
                    cur_gross += notional
                    positions[sym] = _Pos(
                        symbol=sym, qty=qty, entry_price=exec_px, high_water_mark=exec_px,
                        entry_mode=mode, entry_day_idx=d_idx,
                    )
                    entry_counts[mode] = entry_counts.get(mode, 0) + 1
            pending_buys.clear()
            pending_buy_mult = 1.0

        # 3. 当日收盘按收盘价估值并更新持仓最高价水印
        pos_val = 0.0
        for sym, pos in positions.items():
            b_i = bar_idx_by_sym[sym].get(day)
            if b_i is not None:
                bar = bars_by_sym[sym][b_i]
                pos.high_water_mark = max(pos.high_water_mark, bar.high)
                pos_val += pos.qty * bar.close
            else:
                pos_val += pos.qty * pos.entry_price
        equity = cash + pos_val
        nav_list.append(equity / INITIAL_CAPITAL)
        gross_ratio = (pos_val / equity) if equity > 1e-6 else 0.0
        inv_ratios.append(gross_ratio)
        if gross_ratio > max_gross_ratio:
            max_gross_ratio = gross_ratio

        if d_idx >= len(all_dates) - 1:
            break

        # 4. 每 21 个交易日在严格截断 [: d_idx + 1]（且仅含 t + 10 <= d_idx 样本）上滚动训练 Ridge ML
        vix_today = vix_by_day.get(day_s)
        vr_today = ratio_by_day.get(day_s, 0.92)
        if use_ml and (d_idx - last_ml_fit_idx) >= 21:
            prefix_map = {ALPHA_BENCHMARK_SYMBOL: qqq_bars[: d_idx + 1]}
            for sym in universe:
                b_i = bar_idx_by_sym[sym].get(day)
                if b_i is not None and b_i >= 52:
                    prefix_map[sym] = bars_by_sym[sym][: b_i + 1]
            v_prefix = {k: v for k, v in ratio_by_day.items() if k <= day_s}
            ml_model = fit_causal_ridge_from_bars(
                prefix_map,
                universe,
                bench_symbol=ALPHA_BENCHMARK_SYMBOL,
                vix_ratio_by_day=v_prefix,
                horizon_days=10,
                ridge_alpha=600.0,
                max_samples=6000,
                min_samples=300,
            )
            last_ml_fit_idx = d_idx

        # 5. t 日收盘后严格因果计算信号 -> 排定 t+1 日开盘执行
        if fast_arrs is not None and ALPHA_BENCHMARK_SYMBOL in fast_arrs:
            regime = _regime_from_arrays(
                fast_arrs[ALPHA_BENCHMARK_SYMBOL],
                d_idx,
                vix_level=vix_today,
                params=params,
            )
        else:
            regime = evaluate_market_regime(
                qqq_bars[max(0, d_idx + 1 - 350) : d_idx + 1],
                vix_level=vix_today,
                params=params,
            )
        if use_vix_shield or allow_margin:
            target_mult = compute_calm_bull_multiplier(
                regime,
                vix_level=vix_today,
                vix_term_ratio=vr_today,
                allow_margin=allow_margin,
                params=params,
            )
        else:
            target_mult = 1.0
        if exp_engine is not None:
            target_mult = exp_engine.modulate_leverage_multiplier(
                target_mult,
                di=d_idx,
                reg_state=regime.state,
            )

        active_universe = (
            tuple(monthly_universe_by_ym.get(day.strftime("%Y-%m"), universe))
            if monthly_universe_by_ym is not None
            else tuple(universe)
        )
        eval_syms = tuple(dict.fromkeys([*active_universe, *positions.keys()]))

        snapshots = {}
        for sym in eval_syms:
            b_i = bar_idx_by_sym[sym].get(day) if sym in bar_idx_by_sym else None
            if b_i is None or b_i < 52:
                continue
            if fast_arrs is not None and sym in fast_arrs:
                snap = make_snapshot_from_arrays(sym, fast_arrs[sym], b_i, regime, params)
                if snap is None:
                    continue
                snapshots[sym] = snap
            else:
                prefix_bars = bars_by_sym[sym][max(0, b_i + 1 - 350) : b_i + 1]
                base_snap = compute_stock_snapshot(sym, prefix_bars, regime, params=params)
                if base_snap is None:
                    continue
                if use_ml and ml_model is not None and ml_model.fitted:
                    _, ml_bonus = predict_ml_score_bonus(ml_model, base_snap, regime, vix_term_ratio=vr_today)
                    snap = compute_stock_snapshot(sym, prefix_bars, regime, params=params, ml_bonus=ml_bonus) or base_snap
                else:
                    snap = base_snap
                snapshots[sym] = snap

        for sym, pos in list(positions.items()):
            b_i = bar_idx_by_sym[sym].get(day)
            if b_i is None:
                # 严格因果退市/长期停牌清算保护：连续缺失 >= 5 个交易日无报价时按最后已知收盘价扣滑点强平并释放槽位
                miss_cnt = missing_bar_streak.get(sym, 0) + 1
                missing_bar_streak[sym] = miss_cnt
                if miss_cnt >= 5:
                    last_px = last_known_close.get(sym, pos.entry_price)
                    exec_px = max(1e-4, last_px * (1.0 - cost_mult))
                    cash += pos.qty * exec_px
                    trade_pnls.append(exec_px / pos.entry_price - 1.0)
                    positions.pop(sym, None)
                    pending_sells.discard(sym)
                    pending_trims.pop(sym, None)
                    exit_counts["DELISTED_LIQUIDATION"] = exit_counts.get("DELISTED_LIQUIDATION", 0) + 1
                continue
            missing_bar_streak[sym] = 0
            bar = bars_by_sym[sym][b_i]
            last_known_close[sym] = float(bar.close)
            dec = evaluate_position_exit(
                entry_price=pos.entry_price,
                high_water_mark=pos.high_water_mark,
                intraday_high=bar.high,
                bid_price=bar.close,
                snap=snapshots.get(sym),
                entry_mode=pos.entry_mode,
                regime=regime,
                ai_light="green",
                params=params,
            )
            if dec.should_exit:
                pending_sells.add(sym)
                exit_counts[dec.exit_type] = exit_counts.get(dec.exit_type, 0) + 1
                if dec.stopped_out:
                    stopped_cooldown[sym] = d_idx + 2

        eff_snapshots = snapshots
        if exp_engine is not None and snapshots:
            exp_step = exp_engine.score_and_allocate_step(
                step_t=d_idx,
                snapshots=snapshots,
                regime=regime,
                held_weight_ratio=0.0,
                vol_size_mult=target_mult,
                params=params,
                di=d_idx,
            )
            eff_snapshots = exp_step["adjusted_snapshots"]

        active_cool = {s for s, until in stopped_cooldown.items() if d_idx <= until}
        cand_pool_snaps = (
            {s: eff_snapshots[s] for s in active_universe if s in eff_snapshots}
            if monthly_universe_by_ym is not None
            else eff_snapshots
        )
        ranked_all = sorted(cand_pool_snaps.values(), key=lambda x: (-x.score, x.symbol))
        rank_of = {item.symbol: i + 1 for i, item in enumerate(ranked_all)}
        rot_cutoff = (
            max(params.rotate_rank_cutoff, int(round(len(ranked_all) * params.rotate_rank_pct)))
            if use_pct_rotate
            else params.rotate_rank_cutoff
        )
        cands = rank_alpha_candidates(
            cand_pool_snaps,
            held_symbols=set(positions),
            stopped_out=active_cool,
            llm_lights={s: "green" for s in active_universe},
        )
        if not pending_sells and regime.state != "BEAR_CRASH" and regime.max_positions > 0 and len(positions) >= regime.max_positions and cands:
            top_c = cands[0]
            weak_sym, weak_sc = None, 999.0
            for sym, pos in positions.items():
                if (d_idx - pos.entry_day_idx) < params.min_hold_days_for_rotate:
                    continue
                sc_h = eff_snapshots[sym].score if sym in eff_snapshots else 50.0
                if rank_of.get(sym, 99) > rot_cutoff and sc_h < weak_sc:
                    weak_sc, weak_sym = sc_h, sym
            if weak_sym is not None and (top_c.score - weak_sc) >= params.rotate_min_score_gap:
                pending_sells.add(weak_sym)
                exit_counts["ROTATE_OUT"] = exit_counts.get("ROTATE_OUT", 0) + 1

        # 5b. 自动降杠杆/缩容：若留存持仓市值超过 目标总敞口 × 1.03，排定次日开盘等比例减仓
        surv_syms = [s for s in positions if s not in pending_sells]
        surv_pos_val = sum(
            positions[s].qty * (
                bars_by_sym[s][bar_idx_by_sym[s][day]].close
                if day in bar_idx_by_sym[s]
                else positions[s].entry_price
            )
            for s in surv_syms
        )
        if surv_pos_val > max(0.0, equity) * target_mult * 1.03 and surv_pos_val > 1e-6:
            target_val = max(0.0, equity) * target_mult
            trim_frac = min(1.0, (surv_pos_val - target_val) / surv_pos_val)
            if trim_frac > 1e-4:
                for s in surv_syms:
                    pending_trims[s] = trim_frac
                exit_counts["DELEVERAGE_TRIM"] = exit_counts.get("DELEVERAGE_TRIM", 0) + 1

        slots_after_sell = len(positions) - len(pending_sells)
        need = max(0, regime.max_positions - slots_after_sell)
        if need > 0 and cands and not pending_trims:
            chosen = cands[:need]
            pending_buy_mult = target_mult
            if exp_engine is not None:
                held_w = surv_pos_val / max(equity, 1.0)
                w_map = exp_engine.allocate_for_candidates(
                    chosen,
                    base_snapshots=snapshots,
                    adjusted_snapshots=eff_snapshots,
                    regime=regime,
                    held_weight_ratio=held_w,
                    vol_size_mult=target_mult,
                    params=params,
                    di=d_idx,
                )
                for c in chosen:
                    w = w_map.get(c.symbol, 0.0)
                    if w > 0.0:
                        pending_buys.append((c.symbol, c.entry_mode, round(w, 4)))
            elif use_inv_vol:
                held_w = surv_pos_val / max(equity, 1.0)
                w_map = compute_normalized_slot_weights(
                    chosen,
                    regime=regime,
                    held_weight_ratio=held_w,
                    vol_size_mult=target_mult,
                    params=params,
                )
                for c in chosen:
                    w = w_map.get(c.symbol, 0.0)
                    if w > 0.0:
                        pending_buys.append((c.symbol, c.entry_mode, w))
            else:
                for c in chosen:
                    pending_buys.append((c.symbol, c.entry_mode, round(regime.target_weight * target_mult, 4)))

    nav_arr = np.asarray(nav_list, dtype=float)
    d_rets = (nav_arr[1:] / nav_arr[:-1] - 1.0) if len(nav_arr) > 2 else np.asarray([], dtype=float)
    n_obs_ret = int(len(d_rets))
    if n_obs_ret > 3 and float(np.std(d_rets, ddof=1)) > 1e-12:
        mu_r = float(np.mean(d_rets))
        sd_r = float(np.std(d_rets, ddof=1))
        z_r = (d_rets - mu_r) / sd_r
        ret_skew = float(np.mean(z_r ** 3))
        ret_kurt = float(np.mean(z_r ** 4))
    else:
        ret_skew = 0.0
        ret_kurt = 3.0
    wins = [x for x in trade_pnls if x > 0]
    losses = [x for x in trade_pnls if x <= 0]
    last_di = len(all_dates) - 1
    if exp_engine is not None:
        exp_engine.sync_telemetry_cache()
    exp_telemetry = (
        exp_engine._build_telemetry_payload(
            fb=exp_fb,
            di=last_di,
            as_of_date=eval_dates[-1].isoformat() if eval_dates else None,
        )
        if exp_engine is not None
        else None
    )
    return {
        "stats": _calc_stats(nav_arr),
        "daily_returns_summary": {
            "n_obs": n_obs_ret,
            "skewness": round(ret_skew, 4),
            "kurtosis": round(ret_kurt, 4),
        },
        "final_usd": round(float(nav_arr[-1] * INITIAL_CAPITAL), 2),
        "yearly": _yearly_returns(eval_dates, nav_arr),
        "n_trades": len(trade_pnls),
        "win_rate": round(len(wins) / max(len(trade_pnls), 1), 4),
        "avg_win": round(float(np.mean(wins)), 4) if wins else 0.0,
        "avg_loss": round(float(np.mean(losses)), 4) if losses else 0.0,
        "avg_invested": round(float(np.mean(inv_ratios)), 4) if inv_ratios else 0.0,
        "max_gross_ratio": round(max_gross_ratio, 4),
        "margin_interest_usd": round(margin_interest_usd, 2),
        "entry_counts": entry_counts,
        "exit_counts": exit_counts,
        "start_date": eval_dates[0].isoformat(),
        "end_date": eval_dates[-1].isoformat(),
        "experimental_mode": eff_exp_mode,
        "experimental": exp_telemetry,
    }


def run_benchmark_hold(bars: list[Bar], start_date: date) -> dict:
    dates = [b.timestamp.astimezone(ET).date() for b in bars]
    i0 = next(i for i, d in enumerate(dates) if d >= start_date)
    closes = np.asarray([b.close for b in bars[i0:]], dtype=float)
    nav = closes / closes[0]
    return {
        "stats": _calc_stats(nav),
        "final_usd": round(float(nav[-1] * INITIAL_CAPITAL), 2),
        "yearly": _yearly_returns(dates[i0:], nav),
    }


def run_equal_weight_pool(bars_by_sym: dict[str, list[Bar]], universe: Sequence[str], start_date: date) -> dict:
    qqq_dates = [b.timestamp.astimezone(ET).date() for b in bars_by_sym[ALPHA_BENCHMARK_SYMBOL]]
    i0 = next(i for i, d in enumerate(qqq_dates) if d >= start_date)
    eval_dates = qqq_dates[i0:]
    px_map = {
        sym: {b.timestamp.astimezone(ET).date(): b.close for b in bars_by_sym[sym]}
        for sym in universe
    }
    nav = [1.0]
    for k in range(1, len(eval_dates)):
        d_prev, d_cur = eval_dates[k - 1], eval_dates[k]
        rets = []
        for sym in universe:
            p0, p1 = px_map[sym].get(d_prev), px_map[sym].get(d_cur)
            if p0 and p1 and p0 > 0:
                rets.append(p1 / p0 - 1.0)
        nav.append(nav[-1] * (1.0 + (float(np.mean(rets)) if rets else 0.0)))
    arr = np.asarray(nav, dtype=float)
    return {
        "stats": _calc_stats(arr),
        "final_usd": round(float(arr[-1] * INITIAL_CAPITAL), 2),
        "yearly": _yearly_returns(eval_dates, arr),
    }


def _load_unbiased_pre2025_top40() -> tuple[dict[str, list[Bar]], tuple[str, ...]]:
    """无幸存者偏差验证集：严格仅用 data_clean/pre2025/（<= 2024-12-31），按 2016 年流动性选前 40 股。"""
    import duckdb

    sys.path.insert(0, str(ROOT / "research"))
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRE2025_PRICES, "date", date(2024, 12, 31))
    con = duckdb.connect()
    top40 = con.execute(
        """
        SELECT ticker, median(close * volume) AS dvol
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) BETWEEN DATE '2016-01-01' AND DATE '2016-12-31'
          AND ticker NOT IN ('SPY','QQQ','IWM','DIA','SHY','TLT','IEF','HYG','GLD')
        GROUP BY 1 HAVING count(*) >= 220
        ORDER BY dvol DESC LIMIT 40
        """,
        [str(PRE2025_PRICES)],
    ).df()["ticker"].tolist()
    all_syms = list(dict.fromkeys([*top40, "QQQ", "SPY"]))
    df = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, open, high, low, close, volume
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) BETWEEN DATE '2016-01-01' AND DATE '2024-12-31'
          AND ticker IN (SELECT unnest(?))
        ORDER BY ticker, d
        """,
        [str(PRE2025_PRICES), all_syms],
    ).df()
    con.close()

    bars_map: dict[str, list[Bar]] = {}
    for sym, grp in df.groupby("ticker"):
        bars_map[str(sym)] = [
            Bar(
                str(sym),
                datetime(r.d.year, r.d.month, r.d.day, 21, 0, tzinfo=timezone.utc),
                float(r.open),
                float(r.high),
                float(r.low),
                float(r.close),
                float(r.volume),
            )
            for r in grp.itertuples(index=False)
            if r.open > 0 and r.close > 0 and r.high >= r.low > 0
        ]
    return bars_map, tuple(top40)


def main() -> int:
    syms = tuple(dict.fromkeys((*ALPHA_STOCK_UNIVERSE, "QQQ", "SPY")))
    print(f"读取 {len(syms)} 只美股 2019–2026 日线 + CBOE 实时/历史 VIX 曲线...", flush=True)
    bars_by_sym = fetch_or_load_daily_bars(syms, start_year=2019)
    cboe_live = fetch_cboe_vol_history()
    start_d = date(2020, 1, 2)

    v21_params = AlphaParams(
        min_slot_weight=0.20,
        max_slot_weight=0.42,
        sizing_mode="norm_invvol",
        fast_bull_entry=False,
        sma200_bull_guard=False,
        experimental_mode="off",
    )
    v3_params = AlphaParams(experimental_mode="off")
    v45_wdro_params = AlphaParams(experimental_mode="wdro")
    v45_csevo_params = AlphaParams(experimental_mode="csevo")

    results: dict = {
        "methodology_note": (
            "DS1 (2020-2026 实时 20 股池) 存在主题与幸存者偏差，仅作当代进攻表现参考；"
            "DS2 (2017-2024 pre2025 标普500 Top-40) 严格按 2016 年历史成交额因果选池，无幸存者偏差，且绝不触碰 holdout/。"
        ),
        "strategies": {},
        "benchmarks": {},
        "unbiased_pre2025": {},
    }
    runs = {
        "V2.1_逆波基线(0x, 10bps)": dict(
            params=v21_params, cost_bps=10.0, use_ml=False, use_inv_vol=True, use_vix_shield=True,
            use_pct_rotate=True, allow_margin=False, experimental_mode="off",
        ),
        "V3_规则顺风1.35x(10bps)": dict(
            params=v3_params, cost_bps=10.0, use_ml=False, use_inv_vol=True, use_vix_shield=True,
            use_pct_rotate=True, allow_margin=True, margin_rate_ann=0.065, experimental_mode="off",
        ),
        "V4.5_WDRO实验流形1.35x(10bps)": dict(
            params=v45_wdro_params, cost_bps=10.0, use_ml=False, use_inv_vol=True, use_vix_shield=True,
            use_pct_rotate=True, allow_margin=True, margin_rate_ann=0.065, experimental_mode="wdro",
        ),
        "V4.5_CSEvo双环自进化1.35x(10bps)": dict(
            params=v45_csevo_params, cost_bps=10.0, use_ml=False, use_inv_vol=True, use_vix_shield=True,
            use_pct_rotate=True, allow_margin=True, margin_rate_ann=0.065, experimental_mode="csevo",
        ),
        "V4.5_CSEvo双环自进化_压力(20bps)": dict(
            params=v45_csevo_params, cost_bps=20.0, use_ml=False, use_inv_vol=True, use_vix_shield=True,
            use_pct_rotate=True, allow_margin=True, margin_rate_ann=0.065, experimental_mode="csevo",
        ),
    }
    print("预计算 DS1 指标数组与十维实验流形特征库（严格因果，供多方案共享复用）...", flush=True)
    arr_ds1 = {s: precompute_stock_arrays(bl) for s, bl in bars_by_sym.items() if bl}
    exp_fb_ds1 = precompute_experimental_feature_bank(
        {s: arr_ds1[s] for s in ALPHA_STOCK_UNIVERSE if s in arr_ds1},
        arr_ds1[ALPHA_BENCHMARK_SYMBOL],
        cboe_hist=cboe_live,
    )
    sig_cache_ds1: dict = {}
    for name, kw in runs.items():
        use_fb = exp_fb_ds1 if kw.get("experimental_mode") != "off" else None
        results["strategies"][name] = simulate_alpha_backtest(
            bars_by_sym,
            start_date=start_d,
            cboe_hist=cboe_live,
            exp_feature_bank=use_fb,
            precomputed_arrays=arr_ds1,
            exp_signal_cache=(sig_cache_ds1 if use_fb is not None else None),
            **kw,
        )
    results["benchmarks"]["SPY"] = run_benchmark_hold(bars_by_sym["SPY"], start_d)
    results["benchmarks"]["QQQ"] = run_benchmark_hold(bars_by_sym["QQQ"], start_d)
    results["benchmarks"]["EW20_同池20股等权"] = run_equal_weight_pool(bars_by_sym, ALPHA_STOCK_UNIVERSE, start_d)

    print("\n=== DS1. 2020-01 至 2026-11 实时 20 股池 V2.1 vs V3 vs V4.5 对照（初始 $10,000；注：含主题/幸存者偏差）===")
    print(f"{'方案':<34} {'期末资金':>11} {'年化CAGR':>9} {'夏普':>7} {'最大回撤':>9} {'峰值杠杆':>8} {'累计利息':>9} {'交易数':>6} {'胜率':>7}")
    print("-" * 110)
    for name, r in results["strategies"].items():
        st = r["stats"]
        print(
            f"{name:<34} ${r['final_usd']:>10,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} "
            f"{st['mdd']:>8.2%} {r['max_gross_ratio']:>7.2f}x ${r['margin_interest_usd']:>8,.0f} "
            f"{r['n_trades']:>6} {r['win_rate']:>6.1%}"
        )
    print("-" * 110)
    for name, r in results["benchmarks"].items():
        st = r["stats"]
        print(f"{name:<34} ${r['final_usd']:>10,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%}")
    _print_v45_telemetry("DS1", results["strategies"]["V4.5_CSEvo双环自进化1.35x(10bps)"])

    print("\n=== DS1 分年度收益率对照（2020–2026）===")
    yrs = sorted(results["benchmarks"]["SPY"]["yearly"].keys())
    cols = [
        "V2.1_逆波基线(0x, 10bps)",
        "V3_规则顺风1.35x(10bps)",
        "V4.5_WDRO实验流形1.35x(10bps)",
        "V4.5_CSEvo双环自进化1.35x(10bps)",
        "SPY",
        "QQQ",
    ]
    hdr = f"{'年份':<6}" + "".join(f"{c[:14]:>15}" for c in cols)
    print(hdr)
    for y in yrs:
        row = f"{y:<6}"
        for c in cols:
            src = results["strategies"].get(c) or results["benchmarks"].get(c)
            row += f"{src['yearly'].get(y, 0.0):>14.1%} "
        print(row)

    # 2. DS2 — 无幸存者偏差对照组：2017–2024 pre2025 标普500 Top-40 流动股
    if PRE2025_PRICES.is_file():
        print("\n=== DS2. 无幸存者偏差验证（2017–2024 pre2025 标普500 Top-40，严格按2016年成交额因果选池，不碰 holdout/）===", flush=True)
        pre_bars, top40 = _load_unbiased_pre2025_top40()
        cboe_pre_df = load_cboe_vol_pre2025()
        cboe_pre = {
            col: {d.date().isoformat(): float(v) for d, v in cboe_pre_df[col].dropna().items() if float(v) > 0}
            for col in ("vix", "vix3m", "vvix")
            if col in cboe_pre_df.columns
        }
        pre_start = date(2017, 1, 3)
        print("预计算 DS2 指标数组与十维实验流形特征库（严格因果，供多方案共享复用）...", flush=True)
        arr_ds2 = {s: precompute_stock_arrays(bl) for s, bl in pre_bars.items() if bl}
        exp_fb_ds2 = precompute_experimental_feature_bank(
            {s: arr_ds2[s] for s in top40 if s in arr_ds2},
            arr_ds2[ALPHA_BENCHMARK_SYMBOL],
            cboe_hist=cboe_pre,
        )
        sig_cache_ds2: dict = {}
        for name, kw in runs.items():
            use_fb = exp_fb_ds2 if kw.get("experimental_mode") != "off" else None
            results["unbiased_pre2025"][name] = simulate_alpha_backtest(
                pre_bars,
                universe=top40,
                start_date=pre_start,
                cboe_hist=cboe_pre,
                exp_feature_bank=use_fb,
                precomputed_arrays=arr_ds2,
                exp_signal_cache=(sig_cache_ds2 if use_fb is not None else None),
                **kw,
            )
        results["unbiased_pre2025"]["SPY"] = run_benchmark_hold(pre_bars["SPY"], pre_start)
        results["unbiased_pre2025"]["QQQ"] = run_benchmark_hold(pre_bars["QQQ"], pre_start)
        print(f"{'方案':<34} {'期末资金':>11} {'年化CAGR':>9} {'夏普':>7} {'最大回撤':>9} {'峰值杠杆':>8} {'累计利息':>9} {'交易数':>6} {'胜率':>7}")
        print("-" * 110)
        for name, r in results["unbiased_pre2025"].items():
            st = r["stats"]
            if "n_trades" in r:
                print(
                    f"{name:<34} ${r['final_usd']:>10,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} "
                    f"{st['mdd']:>8.2%} {r['max_gross_ratio']:>7.2f}x ${r['margin_interest_usd']:>8,.0f} "
                    f"{r['n_trades']:>6} {r['win_rate']:>6.1%}"
                )
            else:
                print(f"{name:<34} ${r['final_usd']:>10,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%}")
        _print_v45_telemetry("DS2", results["unbiased_pre2025"]["V4.5_CSEvo双环自进化1.35x(10bps)"])

    BT_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    BT_RESULT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
