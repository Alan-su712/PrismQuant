"""2020 年至今高弹性美股波段择时引擎（alpha_stock_swing V1 vs V2）严格零未来函数对照回测脚本。

包含两组独立严格零未来函数验证：
1. 实时 20 只高弹性美股进攻池（2020-01 至今，10 bps 与 20 bps 压力成本对照 V1 与 V2）：
   - V1 基线：允许熊市接下跌飞刀 (`allow_bear_dip=True`)、固定均仓、固定前8名轮动、无 VIX 盾牌
   - V2 进化：禁接熊市飞刀 (`allow_bear_dip=False`) + 波动率去杠杆控仓 (0.50/0.33) + 急性 VIX 期限倒挂盾牌 (>=1.06×0.78) + 比例自适应前40%轮动 + 因果 Ridge ML 影子消融对照
2. 无幸存者偏差对照组（2017–2024 pre2025 标普 500 Top-40 流动股，严格按 2016 年历史成交额选池，绝不触碰 holdout/）。
"""

from __future__ import annotations

import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.options.cboe_vol import load_cboe_vol_pre2025
from quant_system.options.live_vol_signal import compute_vol_signal, fetch_cboe_vol_history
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
    cboe_hist: dict[str, dict[str, float]] | None = None,
) -> dict:
    """严格 t 日收盘决策 -> t+1 日开盘按 cost_bps 单边滑点成交的零未来函数日线仿真。"""
    qqq_bars = bars_by_sym[ALPHA_BENCHMARK_SYMBOL]
    all_dates = [b.timestamp.astimezone(ET).date() for b in qqq_bars]
    eval_start = next(i for i, d in enumerate(all_dates) if d >= start_date)

    bar_idx_by_sym: dict[str, dict[date, int]] = {}
    for sym, blist in bars_by_sym.items():
        bar_idx_by_sym[sym] = {b.timestamp.astimezone(ET).date(): idx for idx, b in enumerate(blist)}

    # 严格因果前向填充 CBOE 波动率指标（仅用 <= d 数据）
    cboe_hist = cboe_hist or {}
    vix_raw = cboe_hist.get("vix") or {}
    vix3m_raw = cboe_hist.get("vix3m") or {}
    vvix_raw = cboe_hist.get("vvix") or {}
    vix_by_day: dict[str, float] = {}
    vix3m_by_day: dict[str, float] = {}
    vvix_by_day: dict[str, float] = {}
    ratio_by_day: dict[str, float] = {}
    lv, lv3, lvv = 15.0, 17.0, 90.0
    for d in all_dates:
        ds = d.isoformat()
        lv = float(vix_raw.get(ds, lv))
        lv3 = float(vix3m_raw.get(ds, lv3))
        lvv = float(vvix_raw.get(ds, lvv))
        vix_by_day[ds] = lv
        vix3m_by_day[ds] = lv3
        vvix_by_day[ds] = lvv
        ratio_by_day[ds] = lv / max(lv3, 5.0)

    cash = INITIAL_CAPITAL
    positions: dict[str, _Pos] = {}
    pending_sells: set[str] = set()
    pending_buys: list[tuple[str, str, float]] = []
    stopped_cooldown: dict[str, int] = {}

    nav_list: list[float] = []
    eval_dates: list[date] = []
    trade_pnls: list[float] = []
    exit_counts: dict[str, int] = {}
    entry_counts: dict[str, int] = {}
    cost_mult = cost_bps / 10_000.0

    ml_model: MLModelState | None = None
    last_ml_fit_idx = -999

    for d_idx in range(eval_start, len(all_dates)):
        day = all_dates[d_idx]
        day_s = day.isoformat()
        eval_dates.append(day)

        # 1. t+1 开盘执行昨日排定的卖出
        if pending_sells:
            for sym in list(pending_sells):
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

        # 2. t+1 开盘执行昨日排定的买入
        if pending_buys:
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

        # 3. 当日收盘按收盘价估值并更新持仓最高价水印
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

        # 4. 每 21 个交易日在严格截断 [: d_idx + 1]（且仅含 t + 10 <= d_idx 样本）上滚动训练 Ridge ML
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

        vol_mult = 1.0
        if use_vix_shield:
            vs = compute_vol_signal(
                vix_by_day.get(day_s),
                vix3m_by_day.get(day_s),
                vvix_by_day.get(day_s),
                as_of=day_s,
                source="cboe",
            )
            vol_mult = vs.size_multiplier

        # 5. t 日收盘后严格因果计算信号 -> 排定 t+1 日开盘执行（EMA50 取最近 350 根精度 < 1e-6）
        regime = evaluate_market_regime(qqq_bars[max(0, d_idx + 1 - 350) : d_idx + 1], params=params)
        snapshots = {}
        for sym in universe:
            b_i = bar_idx_by_sym[sym].get(day)
            if b_i is None or b_i < 52:
                continue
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

        active_cool = {s for s, until in stopped_cooldown.items() if d_idx <= until}
        ranked_all = sorted(snapshots.values(), key=lambda x: (-x.score, x.symbol))
        rank_of = {item.symbol: i + 1 for i, item in enumerate(ranked_all)}
        rot_cutoff = (
            max(params.rotate_rank_cutoff, int(round(len(ranked_all) * params.rotate_rank_pct)))
            if use_pct_rotate
            else params.rotate_rank_cutoff
        )
        cands = rank_alpha_candidates(
            snapshots, held_symbols=set(positions), stopped_out=active_cool, llm_lights={s: "green" for s in universe}
        )
        if not pending_sells and regime.state != "BEAR_CRASH" and regime.max_positions > 0 and len(positions) >= regime.max_positions and cands:
            top_c = cands[0]
            weak_sym, weak_sc = None, 999.0
            for sym, pos in positions.items():
                if (d_idx - pos.entry_day_idx) < params.min_hold_days_for_rotate:
                    continue
                sc_h = snapshots[sym].score if sym in snapshots else 50.0
                if rank_of.get(sym, 99) > rot_cutoff and sc_h < weak_sc:
                    weak_sc, weak_sym = sc_h, sym
            if weak_sym is not None and (top_c.score - weak_sc) >= params.rotate_min_score_gap:
                pending_sells.add(weak_sym)
                exit_counts["ROTATE_OUT"] = exit_counts.get("ROTATE_OUT", 0) + 1

        slots_after_sell = len(positions) - len(pending_sells)
        need = max(0, regime.max_positions - slots_after_sell)
        if need > 0 and cands:
            chosen = cands[:need]
            if use_inv_vol:
                held_w = sum(
                    (
                        positions[s].qty
                        * (
                            bars_by_sym[s][bar_idx_by_sym[s][day]].close
                            if day in bar_idx_by_sym[s]
                            else positions[s].entry_price
                        )
                    )
                    / max(equity, 1.0)
                    for s in positions
                    if s not in pending_sells
                )
                w_map = compute_normalized_slot_weights(
                    chosen,
                    regime=regime,
                    held_weight_ratio=held_w,
                    vol_size_mult=vol_mult,
                    params=params,
                )
                for c in chosen:
                    w = w_map.get(c.symbol, 0.0)
                    if w > 0.0:
                        pending_buys.append((c.symbol, c.entry_mode, w))
            else:
                for c in chosen:
                    pending_buys.append((c.symbol, c.entry_mode, round(regime.target_weight * vol_mult, 4)))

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
        WHERE CAST(date AS DATE) BETWEEN DATE '2016-06-01' AND DATE '2024-12-31'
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

    v1_params = AlphaParams(max_positions=3, bull_target_weight=0.33, bear_max_positions=2, allow_bear_dip=True)
    v2_params = AlphaParams()  # allow_bear_dip=False, bear_max_positions=0, normalized inv-vol 42% cap, top-40% rotate

    results: dict = {"strategies": {}, "benchmarks": {}, "unbiased_pre2025": {}}
    runs = {
        "V1_基线(含熊市抄底_10bps)": dict(
            params=v1_params, cost_bps=10.0, use_ml=False, use_inv_vol=False, use_vix_shield=False, use_pct_rotate=False
        ),
        "V2.1_满仓逆波(无飞刀+Vol42+VIX_10bps)": dict(
            params=v2_params, cost_bps=10.0, use_ml=False, use_inv_vol=True, use_vix_shield=True, use_pct_rotate=True
        ),
        "V2.1+ML对照(实证降夏普已切影子)": dict(
            params=v2_params, cost_bps=10.0, use_ml=True, use_inv_vol=True, use_vix_shield=True, use_pct_rotate=True
        ),
        "V1_压力成本(20bps)": dict(
            params=v1_params, cost_bps=20.0, use_ml=False, use_inv_vol=False, use_vix_shield=False, use_pct_rotate=False
        ),
        "V2.1_压力成本(20bps)": dict(
            params=v2_params, cost_bps=20.0, use_ml=False, use_inv_vol=True, use_vix_shield=True, use_pct_rotate=True
        ),
    }
    for name, kw in runs.items():
        results["strategies"][name] = simulate_alpha_backtest(
            bars_by_sym, start_date=start_d, cboe_hist=cboe_live, **kw
        )
    results["benchmarks"]["SPY"] = run_benchmark_hold(bars_by_sym["SPY"], start_d)
    results["benchmarks"]["QQQ"] = run_benchmark_hold(bars_by_sym["QQQ"], start_d)
    results["benchmarks"]["EW20_同池20股等权"] = run_equal_weight_pool(bars_by_sym, ALPHA_STOCK_UNIVERSE, start_d)

    print("\n=== 1. 2020-01 至 2026-11 严格零未来函数 V1 vs V2.1 对照（初始 $10,000）===")
    print(f"{'方案':<38} {'期末资金':>10} {'年化CAGR':>9} {'夏普':>7} {'最大回撤':>9} {'交易数':>6} {'胜率':>7}")
    print("-" * 92)
    for name, r in results["strategies"].items():
        st = r["stats"]
        print(
            f"{name:<38} ${r['final_usd']:>9,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} "
            f"{st['mdd']:>8.2%} {r['n_trades']:>6} {r['win_rate']:>6.1%}"
        )
    print("-" * 92)
    for name, r in results["benchmarks"].items():
        st = r["stats"]
        print(f"{name:<38} ${r['final_usd']:>9,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%}")

    print("\n=== 分年度收益率对照（2020–2026）===")
    yrs = sorted(results["benchmarks"]["SPY"]["yearly"].keys())
    cols = ["V1_基线(含熊市抄底_10bps)", "V2.1_满仓逆波(无飞刀+Vol42+VIX_10bps)", "SPY", "QQQ", "EW20_同池20股等权"]
    hdr = f"{'年份':<6}" + "".join(f"{c[:12]:>14}" for c in cols)
    print(hdr)
    for y in yrs:
        row = f"{y:<6}"
        for c in cols:
            src = results["strategies"].get(c) or results["benchmarks"].get(c)
            row += f"{src['yearly'].get(y, 0.0):>13.1%} "
        print(row)

    # 2. 无幸存者偏差对照组：2017–2024 pre2025 标普500 Top-40 流动股
    if PRE2025_PRICES.is_file():
        print("\n=== 2. 无幸存者偏差验证（2017–2024 pre2025 Top-40，严格按2016年成交额选池）===", flush=True)
        pre_bars, top40 = _load_unbiased_pre2025_top40()
        cboe_pre_df = load_cboe_vol_pre2025()
        cboe_pre = {
            col: {d.date().isoformat(): float(v) for d, v in cboe_pre_df[col].dropna().items() if float(v) > 0}
            for col in ("vix", "vix3m", "vvix")
            if col in cboe_pre_df.columns
        }
        pre_start = date(2017, 1, 3)
        results["unbiased_pre2025"]["V1_基线(10bps)"] = simulate_alpha_backtest(
            pre_bars, params=v1_params, universe=top40, start_date=pre_start, cost_bps=10.0,
            use_pct_rotate=False,
        )
        results["unbiased_pre2025"]["V1_压力(20bps)"] = simulate_alpha_backtest(
            pre_bars, params=v1_params, universe=top40, start_date=pre_start, cost_bps=20.0,
            use_pct_rotate=False,
        )
        results["unbiased_pre2025"]["V2.1_进化(10bps)"] = simulate_alpha_backtest(
            pre_bars, params=v2_params, universe=top40, start_date=pre_start, cost_bps=10.0,
            use_ml=False, use_inv_vol=True, use_vix_shield=True, use_pct_rotate=True, cboe_hist=cboe_pre,
        )
        results["unbiased_pre2025"]["V2.1_压力(20bps)"] = simulate_alpha_backtest(
            pre_bars, params=v2_params, universe=top40, start_date=pre_start, cost_bps=20.0,
            use_ml=False, use_inv_vol=True, use_vix_shield=True, use_pct_rotate=True, cboe_hist=cboe_pre,
        )
        results["unbiased_pre2025"]["SPY"] = run_benchmark_hold(pre_bars["SPY"], pre_start)
        results["unbiased_pre2025"]["QQQ"] = run_benchmark_hold(pre_bars["QQQ"], pre_start)
        for name, r in results["unbiased_pre2025"].items():
            st = r["stats"]
            tr = f"{r['n_trades']:>6} {r['win_rate']:>6.1%}" if "n_trades" in r else ""
            print(f"{name:<18} ${r['final_usd']:>9,.0f} {st['cagr']:>8.2%} {st['sharpe']:>7.3f} {st['mdd']:>8.2%} {tr}")

    BT_RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    BT_RESULT_PATH.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
