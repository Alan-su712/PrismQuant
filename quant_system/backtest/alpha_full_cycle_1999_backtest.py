"""1999–2026 全周期美股波段策略压力回测（穿越 2000 科网泡沫、2008 金融危机、2020 疫情、2022 熊市、2023–2026 AI 牛市）。

包含两套严格零未来函数验证（绝不触碰 holdout/）：
1. 1999-06 至 2026-11（27.5 年）实时 20 只高弹性美股进攻池全周期：
   - 以 data_clean/pre2025/prices.parquet（1998–2024，含完整退市前历史复权）与本地嘉信 2019–2026 日线在最新重叠日按复权比例无缝拼接；
   - 个股严格在自身上市交易满 52 个交易日后因果入池。
2. 1999-06 至 2024-12（25.6 年）CRSP 点时无幸存者偏差标普 500 Top-40：
   - 每年严格依据上一年最后一个交易日真实标普 500 成分股（members.parquet）与上一年日成交额中位数选取前 40 名；
   - 完整包含历史退市与被收购标的，若持仓标的退市则按最后收盘价扣除 50 bps 清算。
"""

from __future__ import annotations

import json
import math
import sys
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

import duckdb
import numpy as np

from quant_system.backtest.alpha_stock_swing_backtest import (
    INITIAL_CAPITAL,
    PRE2025_PRICES,
    _calc_stats,
    _yearly_returns,
    fetch_or_load_daily_bars,
    run_benchmark_hold,
)
from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.options.cboe_vol import load_cboe_vol_pre2025
from quant_system.options.live_vol_signal import fetch_cboe_vol_history
from quant_system.paths import BACKTEST_DIR, ROOT
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_BENCHMARK_SYMBOL,
    ALPHA_STOCK_UNIVERSE,
    AlphaParams,
    MarketRegime,
    StockSnapshot,
    _ema_series,
    compute_normalized_slot_weights,
    compute_stock_snapshot,
    compute_target_weight,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)

PRE2025_MEMBERS = ROOT / "data_clean" / "pre2025" / "members.parquet"
FULL_CYCLE_RESULT_PATH = BACKTEST_DIR / "alpha_full_cycle_1999_now.json"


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
    score = 40.0 + float(np.clip(rs20 * 80.0, -25.0, 25.0))
    is_bear = reg.state == "BEAR_CRASH"
    allow_dip = (not is_bear) or p.allow_bear_dip
    oversold = (r2 <= 10.0 and z20 <= -1.9) if is_bear else (r2 <= 18.0 or r5 <= 28.0 or z20 <= -1.55)
    not_broken = (px >= 0.72 * e50) if is_bear else (px >= 0.85 * e50)
    if allow_dip and oversold and not_broken and bool(arr["rs_ok"][i]):
        mode = "DIP_REVERSAL"
        score = float(np.clip(
            64.0
            + np.clip((25.0 - r2) * 0.85, 0.0, 20.0)
            + np.clip((-z20 - 1.0) * 10.0, 0.0, 14.0)
            + np.clip(rs63 * 22.0, -8.0, 10.0),
            0.0, 100.0,
        ))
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
            score = float(np.clip(
                52.0 + np.clip(msh * 18.0, -12.0, 26.0) + np.clip(rs20 * 110.0, -8.0, 18.0) + bo + pb_b,
                0.0, 100.0,
            ))

    return StockSnapshot(
        symbol=sym, price=round(px, 4), prev_close=round(px, 4), prev_low=round(float(arr["l"][i]), 4),
        ema5=round(e5, 4), ema10=round(e10, 4), ema20=round(e20, 4), ema50=round(e50, 4), atr14=round(atr, 4),
        rsi2=round(r2, 2), rsi5=round(r5, 2), z20=round(z20, 3), ret5=round(r5d, 4), ret20=round(r20d, 4),
        ret63=round(r63d, 4), rs20=round(rs20, 4), rs63=round(rs63, 4), vol20_ann=round(vol20, 4),
        vol_ratio=round(vrat, 3), high20=round(hi20, 4), dist_ema20=round(d_e20, 4), entry_mode=mode,
        score=round(score, 1), reason="",
    )


def simulate_full_cycle(
    arrays_by_sym: dict[str, dict],
    qqq_arr: dict,
    universe_fn: Callable[[int], Sequence[str]],
    start_date: date,
    cboe_hist: dict[str, dict[str, float]],
    *,
    params: AlphaParams,
    sizing_mode: str = "norm_invvol",  # "flat" | "old_v2_cap33" | "norm_invvol"
    vix_th: float | None = 1.06,
    vix_mult: float = 0.78,
    use_pct_rotate: bool = True,
    cost_bps: float = 10.0,
) -> dict:
    """严格 t 收盘决策 -> t+1 开盘执行的零未来函数 1999–2026 长周期仿真（含真实退市清算处理）。"""
    all_dates: list[date] = qqq_arr["dates"]
    eval_start = next(i for i, d in enumerate(all_dates) if d >= start_date)

    # VIX3M 2009-09-18 起才有官方数据，在此之前严格保持 term_ratio=0.92，不用未来均值回填
    v_raw = cboe_hist.get("vix") or {}
    v3_raw = cboe_hist.get("vix3m") or {}
    ratio_by_day: dict[str, float] = {}
    lv: float | None = None
    lv3: float | None = None
    for d in all_dates:
        ds = d.isoformat()
        if ds in v_raw:
            lv = float(v_raw[ds])
        if ds in v3_raw:
            lv3 = float(v3_raw[ds])
        ratio_by_day[ds] = (lv / lv3) if (lv is not None and lv3 is not None and lv3 > 5.0) else 0.92

    cash = INITIAL_CAPITAL
    positions: dict[str, dict] = {}
    pending_sells: set[str] = set()
    pending_buys: list[tuple[str, str, float]] = []
    cool: dict[str, int] = {}
    nav_list: list[float] = []
    eval_dates: list[date] = []
    pnls: list[float] = []
    inv_ratios: list[float] = []
    delist_liquidations = 0
    cm = cost_bps / 10_000.0

    for di in range(eval_start, len(all_dates)):
        day = all_dates[di]
        ds = day.isoformat()
        eval_dates.append(day)
        univ = universe_fn(day.year)

        # 若持仓标的已退市/无后续K线，按最后有效收盘价扣 50bps 滑点强制清算
        for sym in list(positions.keys()):
            arr = arrays_by_sym.get(sym)
            if arr is not None and day > arr["dates"][-1]:
                pos = positions.pop(sym)
                px = pos["last_c"] * 0.995
                cash += pos["qty"] * px
                pnls.append(px / pos["entry"] - 1.0)
                pending_sells.discard(sym)
                delist_liquidations += 1

        if pending_sells:
            for sym in list(pending_sells):
                pos = positions.get(sym)
                if pos is None:
                    continue
                arr = arrays_by_sym.get(sym)
                bi = arr["d2i"].get(day) if arr else None
                if bi is None:
                    continue
                px = float(arr["o"][bi]) * (1.0 - cm)
                cash += pos["qty"] * px
                pnls.append(px / pos["entry"] - 1.0)
                positions.pop(sym, None)
            pending_sells.clear()

        if pending_buys:
            open_eq = cash + sum(
                pos["qty"] * (float(arrays_by_sym[s]["o"][arrays_by_sym[s]["d2i"][day]]) if day in arrays_by_sym[s]["d2i"] else pos["last_c"])
                for s, pos in positions.items()
            )
            for sym, mode, w in pending_buys:
                if sym in positions or len(positions) >= params.max_positions:
                    continue
                arr = arrays_by_sym.get(sym)
                bi = arr["d2i"].get(day) if arr else None
                if bi is None:
                    continue
                px = float(arr["o"][bi]) * (1.0 + cm)
                notional = min(open_eq * w, cash)
                if notional < 50.0 or px <= 0.0:
                    continue
                cash -= notional
                positions[sym] = {"qty": notional / px, "entry": px, "hwm": px, "mode": mode, "d0": di, "last_c": px}
            pending_buys.clear()

        eq = cash
        pos_val = 0.0
        for sym, pos in positions.items():
            arr = arrays_by_sym[sym]
            bi = arr["d2i"].get(day)
            if bi is not None:
                pos["hwm"] = max(pos["hwm"], float(arr["h"][bi]))
                pos["last_c"] = float(arr["c"][bi])
            v_pos = pos["qty"] * pos["last_c"]
            pos_val += v_pos
            eq += v_pos
        nav_list.append(eq / INITIAL_CAPITAL)
        inv_ratios.append(pos_val / max(eq, 1.0))

        if di >= len(all_dates) - 1:
            break

        qpx = float(qqq_arr["c"][di])
        qe20 = float(qqq_arr["ema20"][di])
        qe50 = float(qqq_arr["ema50"][di])
        qr20 = float(qqq_arr["ret20"][di])
        qr63 = float(qqq_arr["ret63"][di])
        if di < 52:
            reg = MarketRegime("CAUTIOUS", qpx, qpx, qpx, 0.0, 0.0, params.max_positions, params.cautious_target_weight, "")
        elif qpx < qe50 and qe20 < qe50:
            bear_pos = params.bear_max_positions if params.allow_bear_dip else 0
            reg = MarketRegime("BEAR_CRASH", qpx, qe20, qe50, qr20, qr63, bear_pos, params.bear_target_weight, "")
        elif qpx >= qe50 and qe20 >= qe50:
            reg = MarketRegime("BULL_OFFENSE", qpx, qe20, qe50, qr20, qr63, params.max_positions, params.bull_target_weight, "")
        else:
            reg = MarketRegime("CAUTIOUS", qpx, qe20, qe50, qr20, qr63, params.max_positions, params.cautious_target_weight, "")

        vr = ratio_by_day.get(ds, 0.92)
        vm = vix_mult if (vix_th is not None and vr >= vix_th) else 1.0

        snapshots: dict[str, StockSnapshot] = {}
        for sym in (set(univ) | set(positions.keys())):
            arr = arrays_by_sym.get(sym)
            if arr is None:
                continue
            bi = arr["d2i"].get(day)
            if bi is None or bi < 52:
                continue
            s_obj = make_snapshot_from_arrays(sym, arr, bi, reg, params)
            if s_obj is not None:
                snapshots[sym] = s_obj

        for sym, pos in positions.items():
            arr = arrays_by_sym[sym]
            bi = arr["d2i"].get(day)
            if bi is None:
                continue
            dec = evaluate_position_exit(
                entry_price=pos["entry"],
                high_water_mark=pos["hwm"],
                intraday_high=float(arr["h"][bi]),
                bid_price=float(arr["c"][bi]),
                snap=snapshots.get(sym),
                entry_mode=pos["mode"],
                regime=reg,
                ai_light="green",
                params=params,
            )
            if dec.should_exit:
                pending_sells.add(sym)
                if dec.stopped_out:
                    cool[sym] = di + 2

        active_cool = {s for s, until in cool.items() if di <= until}
        univ_snaps = {s: snapshots[s] for s in univ if s in snapshots}
        cands = rank_alpha_candidates(
            univ_snaps, held_symbols=set(positions), stopped_out=active_cool, llm_lights={s: "green" for s in univ_snaps}
        )
        ranked_all = sorted(univ_snaps.values(), key=lambda x: (-x.score, x.symbol))
        rank_of = {it.symbol: i + 1 for i, it in enumerate(ranked_all)}
        rot_cutoff = (
            max(params.rotate_rank_cutoff, int(round(len(ranked_all) * params.rotate_rank_pct)))
            if use_pct_rotate
            else params.rotate_rank_cutoff
        )
        if not pending_sells and reg.state != "BEAR_CRASH" and reg.max_positions > 0 and len(positions) >= reg.max_positions and cands:
            ws, wsc = None, 999.0
            for sym, pos in positions.items():
                if (di - pos["d0"]) < params.min_hold_days_for_rotate:
                    continue
                sh = snapshots[sym].score if sym in snapshots else 50.0
                if rank_of.get(sym, 999) > rot_cutoff and sh < wsc:
                    wsc, ws = sh, sym
            if ws is not None and (cands[0].score - wsc) >= params.rotate_min_score_gap:
                pending_sells.add(ws)

        slots_after = len(positions) - len(pending_sells)
        need = max(0, reg.max_positions - slots_after)
        chosen = cands[:need]
        if chosen:
            if sizing_mode == "norm_invvol":
                held_w = sum(
                    (positions[s]["qty"] * positions[s]["last_c"]) / max(eq, 1.0)
                    for s in positions if s not in pending_sells
                )
                w_map = compute_normalized_slot_weights(
                    chosen, regime=reg, held_weight_ratio=held_w, vol_size_mult=vm, params=params
                )
                for c in chosen:
                    w = w_map.get(c.symbol, 0.0)
                    if w > 0.0:
                        pending_buys.append((c.symbol, c.entry_mode, w))
            elif sizing_mode == "old_v2_cap33":
                cap33_params = AlphaParams(
                    max_positions=params.max_positions, vol_target_ref=0.50, vol_min_floor=0.34,
                    min_slot_weight=0.18, max_slot_weight=0.33,
                )
                for c in chosen:
                    pending_buys.append((c.symbol, c.entry_mode, compute_target_weight(reg.target_weight, c.vol20_ann, vol_size_mult=vm, params=cap33_params)))
            else:
                for c in chosen:
                    pending_buys.append((c.symbol, c.entry_mode, round(reg.target_weight * vm, 4)))

    nav_arr = np.asarray(nav_list, dtype=float)
    wins = [x for x in pnls if x > 0]
    return {
        "stats": _calc_stats(nav_arr),
        "final_usd": round(float(nav_arr[-1] * INITIAL_CAPITAL), 2),
        "yearly": _yearly_returns(eval_dates, nav_arr),
        "n_trades": len(pnls),
        "win_rate": round(len(wins) / max(len(pnls), 1), 4),
        "avg_invested": round(float(np.mean(inv_ratios)), 4),
        "delist_liquidations": delist_liquidations,
    }


def load_spliced_1999_2026_20stocks() -> dict[str, list[Bar]]:
    """本地拼接 pre2025 (1998–2024) + 本地嘉信缓存 (2019–2026)，严格仅读 `<= 2024-12-31` 的 pre2025，绝不触碰 holdout/。"""
    sys.path.insert(0, str(ROOT / "research"))
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRE2025_PRICES, "date", date(2024, 12, 31))
    syms = tuple(dict.fromkeys((*ALPHA_STOCK_UNIVERSE, "QQQ", "SPY")))
    recent_map = fetch_or_load_daily_bars(syms, start_year=2019)

    con = duckdb.connect()
    df_pre = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, open, high, low, close, volume
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) BETWEEN DATE '1998-06-01' AND DATE '2024-12-31'
          AND ticker IN (SELECT unnest(?))
        ORDER BY ticker, d
        """,
        [str(PRE2025_PRICES), list(syms)],
    ).df()
    con.close()

    out: dict[str, list[Bar]] = {}
    for sym in syms:
        rec_bars = recent_map.get(sym) or []
        rec_by_day = {b.timestamp.astimezone(ET).date(): b for b in rec_bars}
        sub = df_pre[df_pre["ticker"] == sym]
        if sub.empty:
            out[sym] = rec_bars
            continue
        ratio = 1.0
        for r in reversed(list(sub.itertuples(index=False))):
            rd = r.d.date() if hasattr(r.d, "date") else r.d
            if rd in rec_by_day and r.close > 0:
                ratio = rec_by_day[rd].close / float(r.close)
                break
        earliest_rec = min(rec_by_day.keys()) if rec_by_day else date(2099, 1, 1)
        prefix: list[Bar] = []
        for r in sub.itertuples(index=False):
            rd = r.d.date() if hasattr(r.d, "date") else r.d
            if rd < earliest_rec and r.open > 0 and r.close > 0 and r.high >= r.low > 0:
                prefix.append(Bar(
                    sym,
                    datetime(rd.year, rd.month, rd.day, 21, 0, tzinfo=timezone.utc),
                    float(r.open) * ratio,
                    float(r.high) * ratio,
                    float(r.low) * ratio,
                    float(r.close) * ratio,
                    float(r.volume),
                ))
        out[sym] = prefix + rec_bars
    return out


def load_pit_sp500_1999_2024() -> tuple[dict[str, list[Bar]], dict[int, tuple[str, ...]]]:
    """加载 1998–2024 CRSP 点时无幸存者偏差标普 500（按每年上一年成员与成交额滚动选 Top-40）。"""
    sys.path.insert(0, str(ROOT / "research"))
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRE2025_PRICES, "date", date(2024, 12, 31))
    con = duckdb.connect()
    top40_by_year: dict[int, tuple[str, ...]] = {}
    all_needed: set[str] = {"QQQ", "SPY"}
    for year in range(1999, 2025):
        rows = con.execute(
            """
            WITH mem AS (
                SELECT DISTINCT ticker FROM read_parquet(?)
                WHERE CAST(date AS DATE) = (
                    SELECT max(CAST(date AS DATE)) FROM read_parquet(?)
                    WHERE extract(year from CAST(date AS DATE)) = ?
                )
            )
            SELECT p.ticker, median(p.close * p.volume) AS dvol
            FROM read_parquet(?) p
            JOIN mem m ON p.ticker = m.ticker
            WHERE extract(year from CAST(p.date AS DATE)) = ?
              AND p.close > 0 AND p.volume > 0
            GROUP BY 1 HAVING count(*) >= 180
            ORDER BY dvol DESC LIMIT 40
            """,
            [str(PRE2025_MEMBERS), str(PRE2025_MEMBERS), year - 1, str(PRE2025_PRICES), year - 1],
        ).fetchall()
        tlist = tuple(str(r[0]) for r in rows)
        top40_by_year[year] = tlist
        all_needed.update(tlist)

    df = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, open, high, low, close, volume
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) BETWEEN DATE '1998-06-01' AND DATE '2024-12-31'
          AND ticker IN (SELECT unnest(?))
        ORDER BY ticker, d
        """,
        [str(PRE2025_PRICES), sorted(all_needed)],
    ).df()
    con.close()

    bars_map: dict[str, list[Bar]] = {}
    for sym, grp in df.groupby("ticker"):
        bars_map[str(sym)] = [
            Bar(
                str(sym),
                datetime(
                    (r.d.date() if hasattr(r.d, "date") else r.d).year,
                    (r.d.date() if hasattr(r.d, "date") else r.d).month,
                    (r.d.date() if hasattr(r.d, "date") else r.d).day,
                    21, 0, tzinfo=timezone.utc,
                ),
                float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume),
            )
            for r in grp.itertuples(index=False)
            if r.open > 0 and r.close > 0 and r.high >= r.low > 0
        ]
    return bars_map, top40_by_year


def _print_table(title: str, rows: list[tuple[str, dict]], benchmarks: dict[str, dict]) -> None:
    print(f"\n=== {title} ===")
    print(f"{'方案':<30} {'期末资金':>12} {'年化CAGR':>9} {'夏普':>7} {'最大回撤':>9} {'平均仓位':>8} {'2000-02':>9} {'2008':>7} {'2022':>7} {'交易数':>6} {'胜率':>6}")
    print("-" * 114)
    for name, r in rows:
        st = r["stats"]
        yr = r["yearly"]
        dc = (1.0 + yr.get("2000", 0.0)) * (1.0 + yr.get("2001", 0.0)) * (1.0 + yr.get("2002", 0.0)) - 1.0 if "2000" in yr else 0.0
        print(
            f"{name:<30} ${r['final_usd']:>11,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%} "
            f"{r['avg_invested']:>7.1%} {dc:>8.1%} {yr.get('2008', 0.0):>6.1%} {yr.get('2022', 0.0):>6.1%} "
            f"{r['n_trades']:>6} {r['win_rate']:>5.1%}"
        )
    print("-" * 114)
    for bm, r in benchmarks.items():
        st = r["stats"]
        yr = r["yearly"]
        dc = (1.0 + yr.get("2000", 0.0)) * (1.0 + yr.get("2001", 0.0)) * (1.0 + yr.get("2002", 0.0)) - 1.0 if "2000" in yr else 0.0
        print(
            f"{bm:<30} ${r['final_usd']:>11,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%} "
            f"{'100.0%':>8} {dc:>8.1%} {yr.get('2008', 0.0):>6.1%} {yr.get('2022', 0.0):>6.1%}"
        )


def main() -> int:
    print("正在从本地 pre2025 + 嘉信缓存构建 1998–2026 长周期日线（绝不触碰 holdout/）...", flush=True)
    bars_20 = load_spliced_1999_2026_20stocks()
    arr_20 = {s: precompute_stock_arrays(bl) for s, bl in bars_20.items() if bl}
    cboe_live = fetch_cboe_vol_history()

    # 与在线 compute_stock_snapshot 严格数学一致性校验
    p_chk = AlphaParams()
    reg_chk = evaluate_market_regime(bars_20[ALPHA_BENCHMARK_SYMBOL], params=p_chk)
    snap_ref = compute_stock_snapshot("NVDA", bars_20["NVDA"], reg_chk, params=p_chk)
    snap_fast = make_snapshot_from_arrays("NVDA", arr_20["NVDA"], arr_20["NVDA"]["n"] - 1, reg_chk, p_chk)
    assert snap_ref is not None and snap_fast is not None
    assert snap_ref.entry_mode == snap_fast.entry_mode and abs(snap_ref.score - snap_fast.score) <= 0.11, (
        f"Parity mismatch: ref={snap_ref} vs fast={snap_fast}"
    )
    print(f"公式一致性校验通过 (NVDA: score {snap_ref.score} == {snap_fast.score}, mode {snap_ref.entry_mode})", flush=True)

    p_v1 = AlphaParams(max_positions=3, bull_target_weight=0.33, bear_max_positions=2, allow_bear_dip=True)
    p_v21 = AlphaParams()  # 方案A: 3槽，归一化逆波动率满仓 (上限42%)，无熊市飞刀，Top-40%轮动
    p_top2 = AlphaParams(max_positions=2, bull_target_weight=0.49, cautious_target_weight=0.38, bear_max_positions=0, allow_bear_dip=False)

    specs = [
        ("V1_基线(10bps)", dict(params=p_v1, sizing_mode="flat", vix_th=None, use_pct_rotate=False, cost_bps=10.0)),
        ("V2_旧版封顶33%(10bps)", dict(params=p_v21, sizing_mode="old_v2_cap33", vix_th=1.06, use_pct_rotate=True, cost_bps=10.0)),
        ("V2.1_方案A_满仓逆波42%(10bps)", dict(params=p_v21, sizing_mode="norm_invvol", vix_th=1.06, use_pct_rotate=True, cost_bps=10.0)),
        ("方案B_双核49%x2(10bps)", dict(params=p_top2, sizing_mode="flat", vix_th=1.06, use_pct_rotate=True, cost_bps=10.0)),
        ("V1_基线_压力(20bps)", dict(params=p_v1, sizing_mode="flat", vix_th=None, use_pct_rotate=False, cost_bps=20.0)),
        ("V2.1_方案A_压力(20bps)", dict(params=p_v21, sizing_mode="norm_invvol", vix_th=1.06, use_pct_rotate=True, cost_bps=20.0)),
        ("方案B_双核_压力(20bps)", dict(params=p_top2, sizing_mode="flat", vix_th=1.06, use_pct_rotate=True, cost_bps=20.0)),
    ]

    start_99 = date(1999, 6, 1)
    suite1_rows = [
        (name, simulate_full_cycle(arr_20, arr_20["QQQ"], lambda _y: ALPHA_STOCK_UNIVERSE, start_99, cboe_live, **kw))
        for name, kw in specs
    ]
    suite1_bm = {bm: run_benchmark_hold(bars_20[bm], start_99) for bm in ("SPY", "QQQ")}
    _print_table("1. 1999-06 至 2026-11（27.5 年）实时 20 只进攻股全周期回测（个股上市满52日因果入池）", suite1_rows, suite1_bm)

    results = {
        "live_20_pool_1999_2026": {"strategies": dict(suite1_rows), "benchmarks": suite1_bm},
        "pit_sp500_top40_1999_2024": {},
    }

    if PRE2025_PRICES.is_file() and PRE2025_MEMBERS.is_file():
        print("\n正在加载 1998–2024 CRSP 点时无幸存者偏差标普 500 Top-40（含退市股）...", flush=True)
        bars_pit, top40_by_year = load_pit_sp500_1999_2024()
        arr_pit = {s: precompute_stock_arrays(bl) for s, bl in bars_pit.items() if bl}
        cboe_pre_df = load_cboe_vol_pre2025()
        cboe_pre = {
            col: {d.date().isoformat(): float(v) for d, v in cboe_pre_df[col].dropna().items() if float(v) > 0}
            for col in ("vix", "vix3m", "vvix")
            if col in cboe_pre_df.columns
        }
        suite2_rows = [
            (name, simulate_full_cycle(arr_pit, arr_pit["QQQ"], lambda y: top40_by_year.get(y, ()), start_99, cboe_pre, **kw))
            for name, kw in specs
        ]
        suite2_bm = {bm: run_benchmark_hold(bars_pit[bm], start_99) for bm in ("SPY", "QQQ")}
        _print_table("2. 1999-06 至 2024-12（25.6 年）CRSP 点时无幸存者偏差标普 500 Top-40（含退市股）", suite2_rows, suite2_bm)
        results["pit_sp500_top40_1999_2024"] = {"strategies": dict(suite2_rows), "benchmarks": suite2_bm}

    FULL_CYCLE_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    FULL_CYCLE_RESULT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
