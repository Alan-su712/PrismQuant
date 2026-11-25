"""1999–2026 全周期美股波段策略压力回测（V2.1 vs V3，穿越 2000 科网泡沫、2008 金融危机、2020 疫情、2022 熊市、2023–2026 AI 牛市）。

包含两套严格零未来函数验证（绝不触碰 holdout/）：
1. DS3 — 1999-06 至 2026-11（27.5 年）实时 20 只高弹性美股进攻池全周期（明确披露存在主题/幸存者偏差）：
   - 以 data_clean/pre2025/prices.parquet（1998–2024，含完整退市前历史复权）与本地嘉信 2019–2026 日线在最新重叠日按复权比例无缝拼接；
   - 个股严格在自身上市交易满 52 个交易日后因果入池。
2. DS4 — 1999-06 至 2024-12（25.6 年）CRSP 点时无幸存者偏差标普 500 Top-40：
   - 每年严格依据上一年最后一个交易日真实标普 500 成分股（members.parquet）与上一年日成交额中位数选取前 40 名；
   - 完整包含历史退市与被收购标的，若持仓标的退市则按最后收盘价扣除 50 bps 清算。
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Sequence

import duckdb
import numpy as np

from quant_system.backtest.alpha_stock_swing_backtest import (
    INITIAL_CAPITAL,
    PRE2025_PRICES,
    _calc_stats,
    _print_v45_telemetry,
    _regime_from_arrays,
    _yearly_returns,
    fetch_or_load_daily_bars,
    make_snapshot_from_arrays,
    precompute_stock_arrays,
    run_benchmark_hold,
)
from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.experimental.quantum_lab_pipeline import (
    ExperimentalV45Engine,
    precompute_experimental_feature_bank,
)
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
    compute_calm_bull_multiplier,
    compute_normalized_slot_weights,
    compute_stock_snapshot,
    compute_target_weight,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)

PRE2025_MEMBERS = ROOT / "data_clean" / "pre2025" / "members.parquet"
FULL_CYCLE_RESULT_PATH = BACKTEST_DIR / "alpha_full_cycle_1999_now.json"


def _build_pit_member_mat(
    exp_arrs: dict[str, dict],
    qqq_arr: dict,
    universe_fn: Callable[[int], Sequence[str]],
) -> np.ndarray:
    """按每年点时成分股函数构造严格零未来函数的 (T, M) 布尔入池掩码矩阵。"""
    all_dates: list[date] = list(qqq_arr.get("dates") or [])
    syms = sorted(s for s in exp_arrs.keys() if s != ALPHA_BENCHMARK_SYMBOL)
    T, M = len(all_dates), len(syms)
    mat = np.zeros((T, M), dtype=bool)
    if T == 0 or M == 0:
        return mat
    sym_to_idx = {s: i for i, s in enumerate(syms)}
    mask_by_year: dict[int, np.ndarray] = {}
    for t, d in enumerate(all_dates):
        yr = d.year
        ymask = mask_by_year.get(yr)
        if ymask is None:
            ymask = np.zeros(M, dtype=bool)
            for s in universe_fn(yr):
                idx = sym_to_idx.get(s)
                if idx is not None:
                    ymask[idx] = True
            mask_by_year[yr] = ymask
        mat[t] = ymask
    return mat


def simulate_full_cycle(
    arrays_by_sym: dict[str, dict],
    qqq_arr: dict,
    universe_fn: Callable[[int], Sequence[str]],
    start_date: date,
    cboe_hist: dict[str, dict[str, float]],
    *,
    params: AlphaParams,
    sizing_mode: str | None = None,  # None -> params.sizing_mode; "flat" | "old_v2_cap33" | "norm_invvol" | "score_pow"
    vix_th: float | None = 1.06,
    vix_mult: float = 0.78,
    use_pct_rotate: bool = True,
    allow_margin: bool = False,
    margin_rate_ann: float = 0.065,
    cost_bps: float = 10.0,
    experimental_mode: str | None = None,
    exp_feature_bank: dict | None = None,
    exp_signal_cache: dict | None = None,
) -> dict:
    """严格 t 收盘决策 -> t+1 开盘执行的零未来函数 1999–2026 长周期仿真（含退市清算、1.35× 顺风融资、自动降杠杆与 V4.5 实验自进化引擎）。"""
    all_dates: list[date] = qqq_arr["dates"]
    eval_start = next(i for i, d in enumerate(all_dates) if d >= start_date)
    eff_sizing = sizing_mode or params.sizing_mode
    eff_params = params
    if eff_sizing in ("norm_invvol", "score_pow") and eff_params.sizing_mode != eff_sizing:
        eff_params = replace(eff_params, sizing_mode=eff_sizing)
    if vix_th is not None and (
        eff_params.vix_backwardation_th != vix_th or eff_params.vix_backwardation_mult != vix_mult
    ):
        eff_params = replace(eff_params, vix_backwardation_th=vix_th, vix_backwardation_mult=vix_mult)

    if experimental_mode is not None:
        eff_exp_mode = str(experimental_mode)
    elif eff_sizing in ("flat", "old_v2_cap33", "norm_invvol"):
        eff_exp_mode = "off"
    else:
        eff_exp_mode = str(getattr(eff_params, "experimental_mode", "off"))

    exp_fb: dict | None = None
    exp_engine: ExperimentalV45Engine | None = None
    if eff_exp_mode != "off":
        if exp_feature_bank is not None:
            exp_fb = exp_feature_bank
        else:
            exp_arrs = {
                s: v for s, v in arrays_by_sym.items() if s not in (ALPHA_BENCHMARK_SYMBOL, "SPY")
            }
            pit_mat = _build_pit_member_mat(exp_arrs, qqq_arr, universe_fn)
            exp_fb = precompute_experimental_feature_bank(
                exp_arrs,
                qqq_arr,
                cboe_hist=cboe_hist,
                pit_member_mat=pit_mat,
            )
        exp_engine = ExperimentalV45Engine(
            experimental_mode=eff_exp_mode,
            feature_bank=exp_fb,
            cost_bps=cost_bps,
            margin_rate_ann=margin_rate_ann,
            signal_cache=exp_signal_cache,
        )

    # VIX 自 1990 年起即有官方数据；VIX3M 2009-09-18 起才有官方数据，在此之前严格保持 term_ratio=0.92，不用未来均值回填
    v_raw = cboe_hist.get("vix") or {}
    v3_raw = cboe_hist.get("vix3m") or {}
    vix_by_day: dict[str, float | None] = {}
    ratio_by_day: dict[str, float] = {}
    lv: float | None = None
    lv3: float | None = None
    for d in all_dates:
        ds = d.isoformat()
        if ds in v_raw:
            lv = float(v_raw[ds])
        if ds in v3_raw:
            lv3 = float(v3_raw[ds])
        vix_by_day[ds] = lv
        ratio_by_day[ds] = (lv / lv3) if (lv is not None and lv3 is not None and lv3 > 5.0) else 0.92

    cash = INITIAL_CAPITAL
    positions: dict[str, dict] = {}
    pending_sells: set[str] = set()
    pending_trims: dict[str, float] = {}
    pending_buys: list[tuple[str, str, float]] = []
    pending_buy_mult: float = 1.0
    cool: dict[str, int] = {}
    nav_list: list[float] = []
    eval_dates: list[date] = []
    pnls: list[float] = []
    inv_ratios: list[float] = []
    delist_liquidations = 0
    trim_events = 0
    margin_interest_usd = 0.0
    max_gross_ratio = 0.0
    cm = cost_bps / 10_000.0

    for di in range(eval_start, len(all_dates)):
        day = all_dates[di]
        ds = day.isoformat()
        eval_dates.append(day)
        univ = universe_fn(day.year)

        # 0. 每日扣减过夜融资利息（年化 margin_rate_ann / 252）
        if cash < -1e-6:
            interest = abs(cash) * (margin_rate_ann / 252.0)
            cash -= interest
            margin_interest_usd += interest

        # 若持仓标的已退市/无后续K线，按最后有效收盘价扣 50bps 滑点强制清算
        for sym in list(positions.keys()):
            arr = arrays_by_sym.get(sym)
            if arr is not None and day > arr["dates"][-1]:
                pos = positions.pop(sym)
                px = pos["last_c"] * 0.995
                cash += pos["qty"] * px
                pnls.append(px / pos["entry"] - 1.0)
                pending_sells.discard(sym)
                pending_trims.pop(sym, None)
                delist_liquidations += 1

        # 1. t+1 开盘执行全额清仓卖出
        if pending_sells:
            for sym in list(pending_sells):
                pending_trims.pop(sym, None)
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

        # 1b. t+1 开盘在买入前执行等比例降杠杆减仓
        if pending_trims:
            for sym, trim_frac in list(pending_trims.items()):
                pos = positions.get(sym)
                if pos is None or trim_frac <= 0.0:
                    continue
                arr = arrays_by_sym.get(sym)
                bi = arr["d2i"].get(day) if arr else None
                if bi is None:
                    continue
                sell_qty = pos["qty"] * min(1.0, float(trim_frac))
                if sell_qty <= 1e-9:
                    continue
                px = float(arr["o"][bi]) * (1.0 - cm)
                cash += sell_qty * px
                pos["qty"] -= sell_qty
                if pos["qty"] <= 1e-6:
                    pnls.append(px / pos["entry"] - 1.0)
                    positions.pop(sym, None)
            pending_trims.clear()

        # 2. t+1 开盘执行排定买入
        if pending_buys:
            open_pos_val = sum(
                pos["qty"] * (float(arrays_by_sym[s]["o"][arrays_by_sym[s]["d2i"][day]]) if day in arrays_by_sym[s]["d2i"] else pos["last_c"])
                for s, pos in positions.items()
            )
            open_eq = cash + open_pos_val
            if open_eq > 0.0:
                max_lev = (
                    min(max(1.0, float(eff_params.calm_bull_leverage)), max(1.0, pending_buy_mult))
                    if allow_margin
                    else 1.0
                )
                cur_gross = open_pos_val
                for sym, mode, w in pending_buys:
                    if sym in positions or len(positions) >= eff_params.max_positions:
                        continue
                    arr = arrays_by_sym.get(sym)
                    bi = arr["d2i"].get(day) if arr else None
                    if bi is None:
                        continue
                    px = float(arr["o"][bi]) * (1.0 + cm)
                    if px <= 0.0:
                        continue
                    if allow_margin:
                        rem_gross = max(0.0, open_eq * max_lev - cur_gross)
                        notional = min(open_eq * w, rem_gross)
                    else:
                        notional = min(open_eq * w, max(0.0, cash))
                    if notional < 50.0:
                        continue
                    cash -= notional
                    cur_gross += notional
                    positions[sym] = {"qty": notional / px, "entry": px, "hwm": px, "mode": mode, "d0": di, "last_c": px}
            pending_buys.clear()
            pending_buy_mult = 1.0

        pos_val = 0.0
        for sym, pos in positions.items():
            arr = arrays_by_sym[sym]
            bi = arr["d2i"].get(day)
            if bi is not None:
                pos["hwm"] = max(pos["hwm"], float(arr["h"][bi]))
                pos["last_c"] = float(arr["c"][bi])
            v_pos = pos["qty"] * pos["last_c"]
            pos_val += v_pos
        eq = cash + pos_val
        nav_list.append(eq / INITIAL_CAPITAL)
        gross_ratio = (pos_val / eq) if eq > 1e-6 else 0.0
        inv_ratios.append(gross_ratio)
        if gross_ratio > max_gross_ratio:
            max_gross_ratio = gross_ratio

        if di >= len(all_dates) - 1:
            break

        vix_today = vix_by_day.get(ds)
        vr = ratio_by_day.get(ds, 0.92)
        reg = _regime_from_arrays(qqq_arr, di, vix_level=vix_today, params=eff_params)
        if vix_th is not None or allow_margin:
            target_mult = compute_calm_bull_multiplier(
                reg,
                vix_level=vix_today,
                vix_term_ratio=vr,
                allow_margin=allow_margin,
                params=eff_params,
            )
        else:
            target_mult = 1.0
        if exp_engine is not None:
            target_mult = exp_engine.modulate_leverage_multiplier(
                target_mult,
                di=di,
                reg_state=reg.state,
            )

        snapshots: dict[str, StockSnapshot] = {}
        for sym in (set(univ) | set(positions.keys())):
            arr = arrays_by_sym.get(sym)
            if arr is None:
                continue
            bi = arr["d2i"].get(day)
            if bi is None or bi < 52:
                continue
            s_obj = make_snapshot_from_arrays(sym, arr, bi, reg, eff_params)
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
                params=eff_params,
            )
            if dec.should_exit:
                pending_sells.add(sym)
                if dec.stopped_out:
                    cool[sym] = di + 2

        active_cool = {s for s, until in cool.items() if di <= until}
        univ_snaps = {s: snapshots[s] for s in univ if s in snapshots}
        eff_univ_snaps = univ_snaps
        if exp_engine is not None and univ_snaps:
            exp_step = exp_engine.score_and_allocate_step(
                step_t=di,
                snapshots=univ_snaps,
                regime=reg,
                held_weight_ratio=0.0,
                vol_size_mult=target_mult,
                params=eff_params,
                di=di,
            )
            eff_univ_snaps = exp_step["adjusted_snapshots"]

        cands = rank_alpha_candidates(
            eff_univ_snaps, held_symbols=set(positions), stopped_out=active_cool, llm_lights={s: "green" for s in eff_univ_snaps}
        )
        ranked_all = sorted(eff_univ_snaps.values(), key=lambda x: (-x.score, x.symbol))
        rank_of = {it.symbol: i + 1 for i, it in enumerate(ranked_all)}
        rot_cutoff = (
            max(eff_params.rotate_rank_cutoff, int(round(len(ranked_all) * eff_params.rotate_rank_pct)))
            if use_pct_rotate
            else eff_params.rotate_rank_cutoff
        )
        if not pending_sells and reg.state != "BEAR_CRASH" and reg.max_positions > 0 and len(positions) >= reg.max_positions and cands:
            ws, wsc = None, 999.0
            for sym, pos in positions.items():
                if (di - pos["d0"]) < eff_params.min_hold_days_for_rotate:
                    continue
                sh = (
                    eff_univ_snaps[sym].score
                    if sym in eff_univ_snaps
                    else (snapshots[sym].score if sym in snapshots else 50.0)
                )
                if rank_of.get(sym, 999) > rot_cutoff and sh < wsc:
                    wsc, ws = sh, sym
            if ws is not None and (cands[0].score - wsc) >= eff_params.rotate_min_score_gap:
                pending_sells.add(ws)

        # 自动降杠杆/缩容：留存持仓市值超过 目标总敞口 × 1.03 时排定次日开盘等比例减仓
        surv_syms = [s for s in positions if s not in pending_sells]
        surv_pos_val = sum(positions[s]["qty"] * positions[s]["last_c"] for s in surv_syms)
        if surv_pos_val > max(0.0, eq) * target_mult * 1.03 and surv_pos_val > 1e-6:
            target_val = max(0.0, eq) * target_mult
            trim_frac = min(1.0, (surv_pos_val - target_val) / surv_pos_val)
            if trim_frac > 1e-4:
                for s in surv_syms:
                    pending_trims[s] = trim_frac
                trim_events += 1

        slots_after = len(positions) - len(pending_sells)
        need = max(0, reg.max_positions - slots_after)
        chosen = cands[:need]
        if chosen and not pending_trims:
            pending_buy_mult = target_mult
            if exp_engine is not None:
                held_w = surv_pos_val / max(eq, 1.0)
                w_map = exp_engine.allocate_for_candidates(
                    chosen,
                    base_snapshots=univ_snaps,
                    adjusted_snapshots=eff_univ_snaps,
                    regime=reg,
                    held_weight_ratio=held_w,
                    vol_size_mult=target_mult,
                    params=eff_params,
                    di=di,
                )
                for c in chosen:
                    w = w_map.get(c.symbol, 0.0)
                    if w > 0.0:
                        pending_buys.append((c.symbol, c.entry_mode, round(w, 4)))
            elif eff_sizing in ("norm_invvol", "score_pow"):
                held_w = surv_pos_val / max(eq, 1.0)
                w_map = compute_normalized_slot_weights(
                    chosen, regime=reg, held_weight_ratio=held_w, vol_size_mult=target_mult, params=eff_params
                )
                for c in chosen:
                    w = w_map.get(c.symbol, 0.0)
                    if w > 0.0:
                        pending_buys.append((c.symbol, c.entry_mode, w))
            elif eff_sizing == "old_v2_cap33":
                cap33_params = AlphaParams(
                    max_positions=eff_params.max_positions, vol_target_ref=0.50, vol_min_floor=0.34,
                    min_slot_weight=0.18, max_slot_weight=0.33,
                )
                for c in chosen:
                    pending_buys.append((c.symbol, c.entry_mode, compute_target_weight(reg.target_weight, c.vol20_ann, vol_size_mult=target_mult, params=cap33_params)))
            else:
                for c in chosen:
                    pending_buys.append((c.symbol, c.entry_mode, round(reg.target_weight * target_mult, 4)))

    nav_arr = np.asarray(nav_list, dtype=float)
    wins = [x for x in pnls if x > 0]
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
        "final_usd": round(float(nav_arr[-1] * INITIAL_CAPITAL), 2),
        "yearly": _yearly_returns(eval_dates, nav_arr),
        "n_trades": len(pnls),
        "win_rate": round(len(wins) / max(len(pnls), 1), 4),
        "avg_invested": round(float(np.mean(inv_ratios)), 4) if inv_ratios else 0.0,
        "max_gross_ratio": round(max_gross_ratio, 4),
        "margin_interest_usd": round(margin_interest_usd, 2),
        "trim_events": trim_events,
        "delist_liquidations": delist_liquidations,
        "experimental_mode": eff_exp_mode,
        "experimental": exp_telemetry,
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
    print(
        f"{'方案':<34} {'期末资金':>13} {'年化CAGR':>9} {'夏普':>7} {'最大回撤':>9} "
        f"{'平均仓位':>8} {'峰值杠杆':>8} {'累计利息':>10} {'2000-02':>9} {'2008':>7} {'2022':>7} {'交易数':>6} {'胜率':>6}"
    )
    print("-" * 140)
    for name, r in rows:
        st = r["stats"]
        yr = r["yearly"]
        dc = (1.0 + yr.get("2000", 0.0)) * (1.0 + yr.get("2001", 0.0)) * (1.0 + yr.get("2002", 0.0)) - 1.0 if "2000" in yr else 0.0
        print(
            f"{name:<34} ${r['final_usd']:>12,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%} "
            f"{r['avg_invested']:>7.1%} {r['max_gross_ratio']:>7.2f}x ${r['margin_interest_usd']:>9,.0f} "
            f"{dc:>8.1%} {yr.get('2008', 0.0):>6.1%} {yr.get('2022', 0.0):>6.1%} "
            f"{r['n_trades']:>6} {r['win_rate']:>5.1%}"
        )
    print("-" * 140)
    for bm, r in benchmarks.items():
        st = r["stats"]
        yr = r["yearly"]
        dc = (1.0 + yr.get("2000", 0.0)) * (1.0 + yr.get("2001", 0.0)) * (1.0 + yr.get("2002", 0.0)) - 1.0 if "2000" in yr else 0.0
        print(
            f"{bm:<34} ${r['final_usd']:>12,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%} "
            f"{'100.0%':>8} {'1.00x':>8} {'$0':>10} {dc:>8.1%} {yr.get('2008', 0.0):>6.1%} {yr.get('2022', 0.0):>6.1%}"
        )


def main() -> int:
    print("正在从本地 pre2025 + 嘉信缓存构建 1998–2026 长周期日线（绝不触碰 holdout/）...", flush=True)
    bars_20 = load_spliced_1999_2026_20stocks()
    arr_20 = {s: precompute_stock_arrays(bl) for s, bl in bars_20.items() if bl}
    cboe_live = fetch_cboe_vol_history()

    # 与在线 evaluate_market_regime + compute_stock_snapshot 严格数学一致性校验
    p_chk = AlphaParams()
    reg_chk = evaluate_market_regime(bars_20[ALPHA_BENCHMARK_SYMBOL], vix_level=20.0, params=p_chk)
    reg_fast = _regime_from_arrays(arr_20[ALPHA_BENCHMARK_SYMBOL], arr_20[ALPHA_BENCHMARK_SYMBOL]["n"] - 1, vix_level=20.0, params=p_chk)
    assert reg_chk.state == reg_fast.state and reg_chk.max_positions == reg_fast.max_positions
    assert abs(reg_chk.sma200 - reg_fast.sma200) <= 1e-6 and reg_chk.sma200_falling == reg_fast.sma200_falling
    snap_ref = compute_stock_snapshot("NVDA", bars_20["NVDA"], reg_chk, params=p_chk)
    snap_fast = make_snapshot_from_arrays("NVDA", arr_20["NVDA"], arr_20["NVDA"]["n"] - 1, reg_chk, p_chk)
    assert snap_ref is not None and snap_fast is not None
    assert snap_ref.entry_mode == snap_fast.entry_mode and abs(snap_ref.score - snap_fast.score) <= 0.11, (
        f"Parity mismatch: ref={snap_ref} vs fast={snap_fast}"
    )
    print(
        f"公式一致性校验通过 (QQQ: {reg_chk.state} SMA200={reg_chk.sma200:.2f} falling={reg_chk.sma200_falling}; "
        f"NVDA: score {snap_ref.score} == {snap_fast.score}, mode {snap_ref.entry_mode})",
        flush=True,
    )

    p_v21 = AlphaParams(
        min_slot_weight=0.20,
        max_slot_weight=0.42,
        sizing_mode="norm_invvol",
        fast_bull_entry=False,
        sma200_bull_guard=False,
        experimental_mode="off",
    )
    p_v3 = AlphaParams(experimental_mode="off")
    p_v45_wdro = AlphaParams(experimental_mode="wdro")
    p_v45_csevo = AlphaParams(experimental_mode="csevo")

    specs = [
        (
            "V2.1_逆波基线(0x, 10bps)",
            dict(
                params=p_v21, sizing_mode="norm_invvol", vix_th=1.06, use_pct_rotate=True,
                allow_margin=False, cost_bps=10.0, experimental_mode="off",
            ),
        ),
        (
            "V3_规则顺风1.35x(10bps)",
            dict(
                params=p_v3, sizing_mode="score_pow", vix_th=1.06, use_pct_rotate=True,
                allow_margin=True, margin_rate_ann=0.065, cost_bps=10.0, experimental_mode="off",
            ),
        ),
        (
            "V4.5_WDRO实验流形1.35x(10bps)",
            dict(
                params=p_v45_wdro, sizing_mode="score_pow", vix_th=1.06, use_pct_rotate=True,
                allow_margin=True, margin_rate_ann=0.065, cost_bps=10.0, experimental_mode="wdro",
            ),
        ),
        (
            "V4.5_CSEvo双环自进化1.35x(10bps)",
            dict(
                params=p_v45_csevo, sizing_mode="score_pow", vix_th=1.06, use_pct_rotate=True,
                allow_margin=True, margin_rate_ann=0.065, cost_bps=10.0, experimental_mode="csevo",
            ),
        ),
        (
            "V4.5_CSEvo双环自进化_压力(20bps)",
            dict(
                params=p_v45_csevo, sizing_mode="score_pow", vix_th=1.06, use_pct_rotate=True,
                allow_margin=True, margin_rate_ann=0.065, cost_bps=20.0, experimental_mode="csevo",
            ),
        ),
    ]

    start_99 = date(1999, 6, 1)
    print("预计算 DS3 十维实验流形特征库（严格因果，供 WDRO / CSEvo 共享复用）...", flush=True)
    exp_fb_20 = precompute_experimental_feature_bank(
        {s: v for s, v in arr_20.items() if s not in (ALPHA_BENCHMARK_SYMBOL, "SPY")},
        arr_20["QQQ"],
        cboe_hist=cboe_live,
    )
    sig_cache_20: dict = {}
    suite1_rows = [
        (
            name,
            simulate_full_cycle(
                arr_20,
                arr_20["QQQ"],
                lambda _y: ALPHA_STOCK_UNIVERSE,
                start_99,
                cboe_live,
                exp_feature_bank=(exp_fb_20 if kw.get("experimental_mode") != "off" else None),
                exp_signal_cache=(sig_cache_20 if kw.get("experimental_mode") != "off" else None),
                **kw,
            ),
        )
        for name, kw in specs
    ]
    suite1_bm = {bm: run_benchmark_hold(bars_20[bm], start_99) for bm in ("SPY", "QQQ")}
    _print_table(
        "DS3. 1999-06 至 2026-11（27.5 年）实时 20 只进攻股全周期 V2.1 vs V3 vs V4.5 对照（注：含主题/幸存者偏差）",
        suite1_rows,
        suite1_bm,
    )
    _print_v45_telemetry("DS3", dict(suite1_rows)["V4.5_CSEvo双环自进化1.35x(10bps)"])

    results = {
        "methodology_note": (
            "DS3 (1999-2026 实时 20 股全周期) 存在主题与幸存者偏差，仅作参考；"
            "DS4 (1999-2024 CRSP 点时 S&P500 Top-40) 严格按上年末真实成分与成交额选池并含历史退市清算，无幸存者偏差，绝不触碰 holdout/。"
        ),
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
        print("预计算 DS4 十维实验流形特征库（严格因果，供 WDRO / CSEvo 共享复用）...", flush=True)
        exp_arrs_pit = {s: v for s, v in arr_pit.items() if s not in (ALPHA_BENCHMARK_SYMBOL, "SPY")}
        pit_mat_ds4 = _build_pit_member_mat(
            exp_arrs_pit,
            arr_pit["QQQ"],
            lambda y: top40_by_year.get(y, ()),
        )
        exp_fb_pit = precompute_experimental_feature_bank(
            exp_arrs_pit,
            arr_pit["QQQ"],
            cboe_hist=cboe_pre,
            pit_member_mat=pit_mat_ds4,
        )
        sig_cache_pit: dict = {}
        suite2_rows = [
            (
                name,
                simulate_full_cycle(
                    arr_pit,
                    arr_pit["QQQ"],
                    lambda y: top40_by_year.get(y, ()),
                    start_99,
                    cboe_pre,
                    exp_feature_bank=(exp_fb_pit if kw.get("experimental_mode") != "off" else None),
                    exp_signal_cache=(sig_cache_pit if kw.get("experimental_mode") != "off" else None),
                    **kw,
                ),
            )
            for name, kw in specs
        ]
        suite2_bm = {bm: run_benchmark_hold(bars_pit[bm], start_99) for bm in ("SPY", "QQQ")}
        _print_table(
            "DS4. 1999-06 至 2024-12（25.6 年）CRSP 点时无幸存者偏差标普 500 Top-40 V2.1 vs V3 vs V4.5 对照（含退市股）",
            suite2_rows,
            suite2_bm,
        )
        _print_v45_telemetry("DS4", dict(suite2_rows)["V4.5_CSEvo双环自进化1.35x(10bps)"])
        results["pit_sp500_top40_1999_2024"] = {"strategies": dict(suite2_rows), "benchmarks": suite2_bm}

    FULL_CYCLE_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    FULL_CYCLE_RESULT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
