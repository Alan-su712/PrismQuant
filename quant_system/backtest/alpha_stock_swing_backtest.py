"""2020 年至今高弹性美股 20 股波段择时引擎（alpha_stock_swing）严格零未来函数回测脚本。

数据来源：直接通过嘉信只读历史日线接口拉取（本地缓存至 .runtime/quant_system/cache/alpha_bt_bars/），
绝不读取 holdout/ 目录；信号仅使用 t 日收盘已结算数据，严格在 t+1 日开盘价按双边滑点成本成交。
透明声明：20 只核心高弹性池按 2026 年视角选定，含成分选择/幸存者偏差，因此同时展示「同 20 股等权持有」
与 SPY/QQQ 对照，用于诚实检验择时、移动止盈与熊市盾牌本身的真实效果。
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.paths import BACKTEST_DIR, CACHE_DIR
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_BENCHMARK_SYMBOL,
    ALPHA_STOCK_UNIVERSE,
    AlphaParams,
    compute_stock_snapshot,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)

BT_BAR_CACHE = CACHE_DIR / "alpha_bt_bars"
BT_RESULT_PATH = BACKTEST_DIR / "alpha_stock_swing_2020_now.json"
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
    """从嘉信只读拉取 2019 年至今历史日线并本地 Parquet 缓存（绝不碰 holdout/）。"""
    BT_BAR_CACHE.mkdir(parents=True, exist_ok=True)
    today_tag = datetime.now(ET).strftime("%Y-%m-%d")
    start_dt = datetime(start_year, 6, 1, 0, 0, tzinfo=timezone.utc)
    end_dt = datetime.now(timezone.utc)

    client = None
    out: dict[str, list[Bar]] = {}
    for sym in symbols:
        cache_file = BT_BAR_CACHE / f"{sym}_{today_tag}.parquet"
        if cache_file.is_file():
            df = pd.read_parquet(cache_file)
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


def simulate_alpha_backtest(
    bars_by_sym: dict[str, list[Bar]],
    *,
    params: AlphaParams,
    start_date: date = date(2020, 1, 2),
    cost_bps: float = 10.0,
) -> dict:
    """严格 t 日收盘决策 -> t+1 日开盘按 cost_bps 单边滑点成交的零未来函数日线仿真。"""
    qqq_bars = bars_by_sym[ALPHA_BENCHMARK_SYMBOL]
    all_dates = [b.timestamp.astimezone(ET).date() for b in qqq_bars]
    eval_start = next(i for i, d in enumerate(all_dates) if d >= start_date)

    # 按日期索引每个标的的历史柱前缀
    bar_idx_by_sym: dict[str, dict[date, int]] = {}
    for sym, blist in bars_by_sym.items():
        bar_idx_by_sym[sym] = {b.timestamp.astimezone(ET).date(): idx for idx, b in enumerate(blist)}

    cash = INITIAL_CAPITAL
    positions: dict[str, _Pos] = {}
    pending_sells: set[str] = set()
    pending_buys: list[tuple[str, str, float]] = []  # (sym, entry_mode, weight)
    stopped_cooldown: dict[str, int] = {}

    nav_list: list[float] = []
    eval_dates: list[date] = []
    trade_pnls: list[float] = []
    exit_counts: dict[str, int] = {}
    entry_counts: dict[str, int] = {}
    cost_mult = cost_bps / 10_000.0

    for d_idx in range(eval_start, len(all_dates)):
        day = all_dates[d_idx]
        eval_dates.append(day)

        # 1. t+1 开盘执行昨日排定的卖出（先卖后买）
        if pending_sells:
            for sym in list(pending_sells):
                pos = positions.get(sym)
                if pos is None:
                    continue
                b_i = bar_idx_by_sym[sym].get(day)
                if b_i is None:
                    continue
                exec_px = bars_by_sym[sym][b_i].open * (1.0 - cost_mult)
                proceeds = pos.qty * exec_px
                cash += proceeds
                trade_pnls.append(exec_px / pos.entry_price - 1.0)
                positions.pop(sym, None)
            pending_sells.clear()

        # 2. t+1 开盘执行昨日排定的买入
        if pending_buys:
            # 按当日开盘总权益分配目标仓位，严格 0 融资
            open_eq = cash + sum(
                pos.qty * (bars_by_sym[s][bar_idx_by_sym[s][day]].open if day in bar_idx_by_sym[s] else pos.entry_price)
                for s, pos in positions.items()
            )
            for sym, mode, w in pending_buys:
                if sym in positions or len(positions) >= params.max_positions:
                    continue
                b_i = bar_idx_by_sym[sym].get(day)
                if b_i is None:
                    continue
                exec_px = bars_by_sym[sym][b_i].open * (1.0 + cost_mult)
                notional = min(open_eq * w, cash)
                if notional < 100.0 or exec_px <= 0:
                    continue
                qty = notional / exec_px
                cash -= notional
                positions[sym] = _Pos(
                    symbol=sym, qty=qty, entry_price=exec_px, high_water_mark=exec_px,
                    entry_mode=mode, entry_day_idx=d_idx,
                )
                entry_counts[mode] = entry_counts.get(mode, 0) + 1
            pending_buys.clear()

        # 3. 当日收盘按收盘价估值，并更新持仓最高价水印
        equity = cash
        for sym, pos in positions.items():
            b_i = bar_idx_by_sym[sym].get(day)
            if b_i is not None:
                bar = bars_by_sym[sym][b_i]
                pos.high_water_mark = max(pos.high_water_mark, bar.high)
                equity += pos.qty * bar.close
            else:
                equity += pos.qty * pos.entry_price
        nav_list.append(equity / INITIAL_CAPITAL)

        if d_idx >= len(all_dates) - 1:
            break

        # 4. t 日收盘后严格因果计算信号 -> 排定 t+1 日开盘执行
        regime = evaluate_market_regime(qqq_bars[: d_idx + 1], params=params)
        snapshots = {}
        for sym in ALPHA_STOCK_UNIVERSE:
            b_i = bar_idx_by_sym[sym].get(day)
            if b_i is None or b_i < 52:
                continue
            snap = compute_stock_snapshot(sym, bars_by_sym[sym][: b_i + 1], regime)
            if snap is not None:
                snapshots[sym] = snap

        # 出场检查
        for sym, pos in positions.items():
            b_i = bar_idx_by_sym[sym].get(day)
            if b_i is None:
                continue
            bar = bars_by_sym[sym][b_i]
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

        # 强弱轮动换仓
        active_cool = {s for s, until in stopped_cooldown.items() if d_idx <= until}
        ranked_all = sorted(snapshots.values(), key=lambda x: (-x.score, x.symbol))
        rank_of = {item.symbol: i + 1 for i, item in enumerate(ranked_all)}
        cands = rank_alpha_candidates(
            snapshots, held_symbols=set(positions), stopped_out=active_cool, llm_lights={s: "green" for s in ALPHA_STOCK_UNIVERSE}
        )
        if not pending_sells and len(positions) >= regime.max_positions and cands:
            top_c = cands[0]
            weak_sym, weak_sc = None, 999.0
            for sym, pos in positions.items():
                if (d_idx - pos.entry_day_idx) < params.min_hold_days_for_rotate:
                    continue
                sc_h = snapshots[sym].score if sym in snapshots else 50.0
                if rank_of.get(sym, 99) > params.rotate_rank_cutoff and sc_h < weak_sc:
                    weak_sc, weak_sym = sc_h, sym
            if weak_sym is not None and (top_c.score - weak_sc) >= params.rotate_min_score_gap:
                pending_sells.add(weak_sym)
                exit_counts["ROTATE_OUT"] = exit_counts.get("ROTATE_OUT", 0) + 1

        # 空槽补仓
        slots_after_sell = len(positions) - len(pending_sells)
        need = max(0, regime.max_positions - slots_after_sell)
        if need > 0 and cands:
            for c in cands[:need]:
                pending_buys.append((c.symbol, c.entry_mode, regime.target_weight))

    nav_arr = np.asarray(nav_list, dtype=float)
    wins = [x for x in trade_pnls if x > 0]
    losses = [x for x in trade_pnls if x <= 0]
    return {
        "stats": _calc_stats(nav_arr),
        "final_usd": round(float(nav_arr[-1] * INITIAL_CAPITAL), 2),
        "yearly": _yearly_returns(eval_dates, nav_arr),
        "n_trades": len(trade_pnls),
        "win_rate": round(len(wins) / max(len(trade_pnls), 1), 4),
        "avg_win": round(float(np.mean(wins)), 4) if wins else 0.0,
        "avg_loss": round(float(np.mean(losses)), 4) if losses else 0.0,
        "entry_counts": entry_counts,
        "exit_counts": exit_counts,
        "start_date": eval_dates[0].isoformat(),
        "end_date": eval_dates[-1].isoformat(),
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


def run_equal_weight_20(bars_by_sym: dict[str, list[Bar]], start_date: date) -> dict:
    """同 20 只个股每日等权再平衡基准（自动纳入上市后股票），用于诚实剥离选股幸存偏差。"""
    qqq_dates = [b.timestamp.astimezone(ET).date() for b in bars_by_sym[ALPHA_BENCHMARK_SYMBOL]]
    i0 = next(i for i, d in enumerate(qqq_dates) if d >= start_date)
    eval_dates = qqq_dates[i0:]
    px_map = {
        sym: {b.timestamp.astimezone(ET).date(): b.close for b in bars_by_sym[sym]}
        for sym in ALPHA_STOCK_UNIVERSE
    }
    nav = [1.0]
    for k in range(1, len(eval_dates)):
        d_prev, d_cur = eval_dates[k - 1], eval_dates[k]
        rets = []
        for sym in ALPHA_STOCK_UNIVERSE:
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


def main() -> int:
    syms = tuple(dict.fromkeys((*ALPHA_STOCK_UNIVERSE, "QQQ", "SPY")))
    print(f"拉取/读取 {len(syms)} 只美股 2019–2026 嘉信日线...", flush=True)
    bars_by_sym = fetch_or_load_daily_bars(syms, start_year=2019)
    start_d = date(2020, 1, 2)

    configs = {
        "V1_激进3槽默认(33%x3)": AlphaParams(max_positions=3, bull_target_weight=0.33),
        "V2_超激进2槽重仓(49%x2+宽追踪)": AlphaParams(
            max_positions=2, bull_target_weight=0.49, cautious_target_weight=0.35,
            bear_max_positions=1, bear_target_weight=0.30,
            hard_stop_atr_mult=2.4, hard_stop_min_pct=0.06, hard_stop_max_pct=0.10,
            trail_activate_gain=0.10, trail_tight_gain=0.25,
            trail_atr_mult=2.8, trail_tight_atr_mult=2.0,
            exhaustion_gain=0.25, exhaustion_rsi5=88.0,
            rotate_min_score_gap=25.0, min_hold_days_for_rotate=5,
        ),
        "V3_激进3槽宽止盈(让利润奔跑)": AlphaParams(
            max_positions=3, bull_target_weight=0.33, cautious_target_weight=0.28,
            bear_max_positions=1, bear_target_weight=0.25,
            hard_stop_atr_mult=2.4, hard_stop_min_pct=0.06, hard_stop_max_pct=0.10,
            trail_activate_gain=0.12, trail_tight_gain=0.30,
            trail_atr_mult=2.8, trail_tight_atr_mult=2.0,
            exhaustion_gain=0.28, exhaustion_rsi5=88.0,
            rotate_min_score_gap=24.0, min_hold_days_for_rotate=5,
        ),
    }

    results: dict = {"strategies": {}, "benchmarks": {}}
    for name, prm in configs.items():
        results["strategies"][name] = simulate_alpha_backtest(bars_by_sym, params=prm, start_date=start_d, cost_bps=10.0)
    results["benchmarks"]["SPY"] = run_benchmark_hold(bars_by_sym["SPY"], start_d)
    results["benchmarks"]["QQQ"] = run_benchmark_hold(bars_by_sym["QQQ"], start_d)
    results["benchmarks"]["EW20_同池20股等权"] = run_equal_weight_20(bars_by_sym, start_d)

    BT_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    BT_RESULT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")

    print("\n=== 2020-01 至 2026-11 严格零未来函数回测对照（初始 $10,000，单边 10bps 滑点）===")
    print(f"{'方案':<28} {'期末资金':>10} {'年化CAGR':>9} {'夏普':>7} {'最大回撤':>9} {'交易数':>6} {'胜率':>7}")
    print("-" * 82)
    for name, r in results["strategies"].items():
        st = r["stats"]
        print(
            f"{name:<28} ${r['final_usd']:>9,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} "
            f"{st['mdd']:>8.2%} {r['n_trades']:>6} {r['win_rate']:>6.1%}"
        )
    print("-" * 82)
    for name, r in results["benchmarks"].items():
        st = r["stats"]
        print(f"{name:<28} ${r['final_usd']:>9,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%}")

    print("\n=== 分年度收益率对照 ===")
    yrs = sorted(results["benchmarks"]["SPY"]["yearly"].keys())
    hdr = f"{'年份':<6}" + "".join(f"{k[:10]:>13}" for k in list(results["strategies"]) + list(results["benchmarks"]))
    print(hdr)
    for y in yrs:
        row = f"{y:<6}"
        for k in results["strategies"]:
            row += f"{results['strategies'][k]['yearly'].get(y, 0.0):>12.1%} "
        for k in results["benchmarks"]:
            row += f"{results['benchmarks'][k]['yearly'].get(y, 0.0):>12.1%} "
        print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
