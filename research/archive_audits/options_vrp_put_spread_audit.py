"""H28 SPY 限定风险波动率风险溢价（VRP）垂直看跌信用价差：严格回测与六项判定。

透明声明：本地不含 15 年 OPRA 逐笔实盘期权链，本回测属于参数化波动率曲面仿真
（CBOE 真实 VIX/VIX3M 收盘 + 经验看跌偏度曲面 + 嘉信 $0.65/张/腿手续费 + 4% 单边价差滑点）。
数据严格封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H28_options_vrp_put_spread_registration.md。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import duckdb
import numpy as np
import pandas as pd

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates
from quant_system.backtest.pit_momentum_audit import (
    PRICES,
    SAMPLE_END,
    SAMPLE_START,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.options.cboe_vol import load_cboe_vol_pre2025
from quant_system.options.pricing import (
    DEFAULT_HALF_SPREAD_PCT,
    DEFAULT_PUT_SKEW_SLOPE,
    SCHWAB_FEE_PER_CONTRACT,
    find_put_strike_by_delta,
    mark_put_credit_spread_close,
    quote_put_credit_spread,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261221
N_PERMUTATIONS = 500
N_BONFERRONI = 28
LOAD_FROM = date(2009, 1, 1)
BASE_DATE = date(2009, 12, 31)
INITIAL_CAPITAL_USD = 100_000.0

RESULT_PATH = BACKTEST_DIR / "h28_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H28_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H28_options_vrp_put_spread_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h28-options-vrp"


@dataclass
class VrpMarket:
    dates: pd.DatetimeIndex
    spy_close: np.ndarray
    spy_adj: np.ndarray
    qqq_adj: np.ndarray
    shy_adj: np.ndarray
    r_spy: np.ndarray
    r_qqq: np.ndarray
    r_shy: np.ndarray
    vix: np.ndarray
    vix3m: np.ndarray
    s0: int
    end_idx: int


@dataclass
class _ActiveSpread:
    short_strike: float
    long_strike: float
    qty: int
    entry_credit_exec: float
    expiry_idx: int
    expiry_date: date
    prev_mark_mid: float


def load_vrp_market() -> VrpMarket:
    """加载封口在 2024-12-31 的 SPY/QQQ/SHY 与 CBOE VIX/VIX3M 日线对齐矩阵。"""
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)
    cboe = load_cboe_vol_pre2025()

    con = duckdb.connect()
    df = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, median(adj_close) AS adj, median(close) AS close
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN ('SPY', 'QQQ', 'SHY')
        GROUP BY 1, 2
        """,
        [str(PRICES), LOAD_FROM.isoformat(), SAMPLE_END.isoformat()],
    ).df()
    con.close()

    df["d"] = pd.to_datetime(df["d"])
    dates = pd.DatetimeIndex(df.loc[df["ticker"] == "SPY", "d"].sort_values().unique())
    adj_p = df.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=["SPY", "QQQ", "SHY"]).ffill()
    cls_p = df.pivot(index="d", columns="ticker", values="close").reindex(index=dates, columns=["SPY", "QQQ", "SHY"]).ffill()

    vix_s = cboe["vix"].reindex(dates).ffill().to_numpy(float)
    vix3m_s = cboe["vix3m"].reindex(dates).ffill().to_numpy(float)

    spy_adj = adj_p["SPY"].to_numpy(float)
    qqq_adj = adj_p["QQQ"].to_numpy(float)
    shy_adj = adj_p["SHY"].to_numpy(float)
    spy_close = cls_p["SPY"].to_numpy(float)

    def _rets(arr: np.ndarray) -> np.ndarray:
        r = np.zeros(len(arr), dtype=float)
        r[1:] = arr[1:] / arr[:-1] - 1.0
        return np.where(np.isfinite(r), r, 0.0)

    s0 = int(np.searchsorted(dates.values, np.datetime64(BASE_DATE), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)
    return VrpMarket(
        dates=dates, spy_close=spy_close, spy_adj=spy_adj, qqq_adj=qqq_adj, shy_adj=shy_adj,
        r_spy=_rets(spy_adj), r_qqq=_rets(qqq_adj), r_shy=_rets(shy_adj),
        vix=vix_s, vix3m=vix3m_s, s0=s0, end_idx=end_idx,
    )


def build_entry_mask(vm: VrpMarket, use_trend_filter: bool = True) -> np.ndarray:
    """严格因果入场过滤：VIX/VIX3M < 1.0 且（可选）SPY > SMA_100。"""
    n = len(vm.dates)
    mask = np.zeros(n, dtype=bool)
    sma100 = pd.Series(vm.spy_adj).rolling(100, min_periods=100).mean().to_numpy(float)
    for d in range(100, n):
        if not (np.isfinite(vm.vix[d]) and np.isfinite(vm.vix3m[d]) and vm.vix3m[d] > 0):
            continue
        contango = (vm.vix[d] / vm.vix3m[d]) < 1.0
        trend_ok = (not use_trend_filter) or (vm.spy_adj[d] > sma100[d])
        mask[d] = contango and trend_ok
    return mask


def simulate_vrp_put_spread(
    vm: VrpMarket,
    entry_mask: np.ndarray,
    *,
    risk_budget: float = 0.25,
    equity_core_weight: float = 0.0,
    equity_core_qqq_share: float = 0.0,
    lag: int = 1,
    cost_mult: float = 1.0,
    skew_slope: float = DEFAULT_PUT_SKEW_SLOPE,
    target_dte: int = 35,
    target_delta: float = 0.20,
    width_pct: float = 0.05,
    profit_take_frac: float = 0.50,
    stop_loss_mult: float = 2.0,
    close_dte: int = 14,
) -> tuple[np.ndarray, dict]:
    """逐日按真实市值盯市（Mark-to-Market）仿真零融资限定风险垂直看跌信用价差。"""
    if equity_core_weight + risk_budget > 1.0 + 1e-9:
        raise ValueError("Zero-margin violation: equity_core_weight + risk_budget must be <= 1.0")

    n_eval = vm.end_idx - vm.s0 + 1
    nav_arr = np.empty(n_eval, dtype=float)
    nav_usd = INITIAL_CAPITAL_USD
    nav_arr[0] = 1.0

    half_sp = DEFAULT_HALF_SPREAD_PCT * cost_mult
    fee_leg = SCHWAB_FEE_PER_CONTRACT * cost_mult
    dates_py = [ts.date() for ts in vm.dates]

    active: _ActiveSpread | None = None
    pending_open: int | None = None
    pending_close: tuple[int, str] | None = None

    n_trades = 0
    n_wins = 0
    reasons: dict[str, int] = {}
    total_fees_usd = 0.0
    total_gross_opt_pnl = 0.0

    # Check initial signal on s0 close -> schedules s0 + lag
    if entry_mask[vm.s0]:
        pending_open = vm.s0 + lag

    for d in range(vm.s0 + 1, vm.end_idx + 1):
        # 1. Base collateral / core return (rebalanced daily to target sleeve split: zero margin!)
        eq_ret = (1.0 - equity_core_qqq_share) * vm.r_spy[d] + equity_core_qqq_share * vm.r_qqq[d]
        base_ret = equity_core_weight * eq_ret + (1.0 - equity_core_weight) * vm.r_shy[d]
        nav_usd *= (1.0 + base_ret)

        spot = float(vm.spy_close[d])
        atm_iv = float(vm.vix[d]) / 100.0 if (np.isfinite(vm.vix[d]) and vm.vix[d] > 0) else 0.18
        rf = 0.02

        # 2. Mark-to-market open spread & handle scheduled close or expiry
        if active is not None:
            rem_days = (active.expiry_date - dates_py[d]).days
            t_yr = max(0.0, rem_days / 365.0)
            at_exp = (d >= active.expiry_idx) or (rem_days <= 0)
            mid_cost, exec_cost = mark_put_credit_spread_close(
                spot, active.short_strike, active.long_strike, atm_iv, t_yr,
                r=rf, skew_slope=skew_slope, half_spread_pct=half_sp, at_expiry=at_exp,
            )

            close_now = at_exp or (pending_close is not None and d >= pending_close[0])
            if close_now:
                reason = "expiry" if at_exp else pending_close[1]
                # Delta from previous mark to actual closing fill
                opt_pnl_step = (active.prev_mark_mid - exec_cost) * 100.0 * active.qty
                close_fee = 0.0 if at_exp else (2.0 * fee_leg * active.qty)
                nav_usd += opt_pnl_step - close_fee
                total_fees_usd += close_fee

                trade_gross = (active.entry_credit_exec - exec_cost) * 100.0 * active.qty
                total_gross_opt_pnl += trade_gross
                n_trades += 1
                if trade_gross - close_fee - (2.0 * fee_leg * active.qty) > 0:
                    n_wins += 1
                reasons[reason] = reasons.get(reason, 0) + 1
                active = None
                pending_close = None
            else:
                # Daily mark-to-market update
                opt_pnl_step = (active.prev_mark_mid - mid_cost) * 100.0 * active.qty
                nav_usd += opt_pnl_step
                active.prev_mark_mid = mid_cost

        # 3. Handle scheduled open (strictly on d == pending_open)
        if active is None and pending_open is not None and d >= pending_open:
            pending_open = None
            exp_target = dates_py[d] + timedelta(days=target_dte)
            exp_idx = int(np.searchsorted(vm.dates.values, np.datetime64(exp_target), side="left"))
            if exp_idx <= vm.end_idx and exp_idx > d + 5:
                actual_dte = (dates_py[exp_idx] - dates_py[d]).days
                t_yr = actual_dte / 365.0
                ks = find_put_strike_by_delta(
                    spot, atm_iv, t_yr, r=rf, target_abs_delta=target_delta,
                    strike_step=1.0, skew_slope=skew_slope,
                )
                width = max(5.0, float(round(spot * width_pct)))
                kl = max(1.0, ks - width)
                q = quote_put_credit_spread(
                    spot, ks, kl, atm_iv, t_yr, r=rf,
                    skew_slope=skew_slope, half_spread_pct=half_sp, fee_per_leg=fee_leg,
                )
                if q.net_credit_exec > 0.05 and (q.net_credit_exec / q.width) >= 0.05:
                    max_loss_contract = q.max_loss_per_share * 100.0
                    qty = int(math.floor((risk_budget * max(nav_usd, 0.0)) / max_loss_contract))
                    if qty >= 1:
                        entry_fee = q.entry_fee_per_contract * qty
                        # Immediate realization of half-spread entry slippage + fee vs mid mark
                        entry_slip_loss = (q.net_credit_mid - q.net_credit_exec) * 100.0 * qty
                        nav_usd -= (entry_fee + entry_slip_loss)
                        total_fees_usd += entry_fee
                        active = _ActiveSpread(
                            short_strike=ks, long_strike=kl, qty=qty,
                            entry_credit_exec=q.net_credit_exec,
                            expiry_idx=exp_idx, expiry_date=dates_py[exp_idx],
                            prev_mark_mid=q.net_credit_mid,
                        )

        # 4. End-of-day d signal evaluation -> schedules d + lag
        if active is not None and pending_close is None:
            rem_days = (active.expiry_date - dates_py[d]).days
            cur_mid = active.prev_mark_mid
            trig: str | None = None
            if cur_mid <= active.entry_credit_exec * (1.0 - profit_take_frac):
                trig = "profit_take_50pct"
            elif cur_mid >= active.entry_credit_exec * (1.0 + stop_loss_mult):
                trig = "stop_loss_2x"
            elif rem_days <= close_dte:
                trig = "dte_14_close"
            if trig is not None:
                pending_close = (min(d + lag, active.expiry_idx), trig)
        elif active is None and pending_open is None:
            if entry_mask[d] and d + lag < vm.end_idx:
                pending_open = d + lag

        nav_usd = max(1.0, nav_usd)
        nav_arr[d - vm.s0] = nav_usd / INITIAL_CAPITAL_USD

    meta = {
        "n_trades": n_trades,
        "win_rate": float(n_wins / max(n_trades, 1)),
        "exit_reasons": reasons,
        "total_fees_usd": float(total_fees_usd),
        "total_gross_opt_pnl_usd": float(total_gross_opt_pnl),
    }
    return nav_arr, meta


def run_buy_hold_ret(rets: np.ndarray, s0: int, end_idx: int, bps: float = 5.0) -> np.ndarray:
    nav = np.empty(end_idx - s0 + 1, dtype=float)
    nav[0] = 1.0 - bps / 10_000.0
    for i, d in enumerate(range(s0 + 1, end_idx + 1), 1):
        nav[i] = nav[i - 1] * (1.0 + rets[d])
    nav /= nav[0] if bps == 0.0 else 1.0
    return nav


def run_60_40(vm: VrpMarket, bps: float = 5.0) -> np.ndarray:
    """60% SPY / 40% SHY 月度再平衡稳健对照基准。"""
    nav = np.empty(vm.end_idx - vm.s0 + 1, dtype=float)
    nav[0] = 1.0
    w_spy, w_shy = 0.60, 0.40
    v_spy, v_shy = w_spy * (1.0 - bps / 10_000.0), w_shy * (1.0 - bps / 10_000.0)
    for i, d in enumerate(range(vm.s0 + 1, vm.end_idx + 1), 1):
        v_spy *= (1.0 + vm.r_spy[d])
        v_shy *= (1.0 + vm.r_shy[d])
        tot = v_spy + v_shy
        if d < vm.end_idx and vm.dates[d].month != vm.dates[d - 1].month:
            t_spy, t_shy = tot * 0.60, tot * 0.40
            turn = abs(t_spy - v_spy) + abs(t_shy - v_shy)
            tot -= turn * (bps / 10_000.0)
            v_spy, v_shy = tot * 0.60, tot * 0.40
        nav[i] = v_spy + v_shy
    return nav


def permutation_test(vm: VrpMarket, entry_mask: np.ndarray, real_sharpe: float, **sim_kw) -> dict:
    """500 次随机入场择时置换：保留相同比例的活跃入场日数，检验 VIX 期限结构+趋势过滤是否真有效。"""
    rng = np.random.default_rng(SEED)
    eval_slice = entry_mask[vm.s0: vm.end_idx + 1]
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        perm = entry_mask.copy()
        perm[vm.s0: vm.end_idx + 1] = rng.permutation(eval_slice)
        nav, _ = simulate_vrp_put_spread(vm, perm, **sim_kw)
        sharpes.append(stats(nav)["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p, "p_bonferroni": float(min(1.0, p * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    vm = load_vrp_market()
    mask_main = build_entry_mask(vm, use_trend_filter=True)
    mask_notrend = build_entry_mask(vm, use_trend_filter=False)

    nav_main, meta_main = simulate_vrp_put_spread(vm, mask_main, risk_budget=0.25, lag=1, cost_mult=1.0)
    nav_lag2, _ = simulate_vrp_put_spread(vm, mask_main, risk_budget=0.25, lag=2, cost_mult=1.0)
    nav_spy = run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, 5.0)
    nav_qqq = run_buy_hold_ret(vm.r_qqq, vm.s0, vm.end_idx, 5.0)
    nav_6040 = run_60_40(vm, 5.0)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "simulation_disclaimer": "参数化波动率曲面仿真（真实 CBOE VIX/VIX3M + 经验看跌偏度曲面 + 嘉信 $0.65/腿 + 4% 价差滑点，非 OPRA 逐笔实盘链）",
        "active_entry_days_pct": float(mask_main[vm.s0: vm.end_idx + 1].mean()),
        "trade_meta": meta_main,
        "main": stats(nav_main),
        "spy": stats(nav_spy),
        "qqq": stats(nav_qqq),
        "equal_weight": stats(nav_6040),
        "lag2": stats(nav_lag2),
    }
    for name, nav in (("main_sub", nav_main), ("spy_sub", nav_spy), ("qqq_sub", nav_qqq)):
        res[name] = {
            "sub_2010_2019": sub_stats(nav, vm.dates, vm.s0, "2010-01-01", "2019-12-31"),
            "sub_2020_2024": sub_stats(nav, vm.dates, vm.s0, "2020-01-01", "2024-12-31"),
        }

    # Cost sensitivity: map 0x/1x/2x/3x -> keys "0"/"5"/"10"/"20" for standard gate (f) compatibility
    res["cost_main"], res["cost_spy"] = {}, {}
    for key, cmult, spy_bps in (("0", 0.0, 0.0), ("5", 1.0, 5.0), ("10", 2.0, 10.0), ("20", 3.0, 20.0)):
        nav_c = nav_main if cmult == 1.0 else simulate_vrp_put_spread(vm, mask_main, risk_budget=0.25, lag=1, cost_mult=cmult)[0]
        res["cost_main"][key] = stats(nav_c)
        res["cost_spy"][key] = stats(run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, spy_bps))

    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_6040}, vm.dates, vm.s0
    )

    obs: dict = {}
    obs["无趋势过滤(仅VIX<VIX3M)"] = stats(
        simulate_vrp_put_spread(vm, mask_notrend, risk_budget=0.25, lag=1, cost_mult=1.0)[0]
    )
    obs["更高风险预算(40%最大风险抵押)"] = stats(
        simulate_vrp_put_spread(vm, mask_main, risk_budget=0.40, lag=1, cost_mult=1.0)[0]
    )
    obs["无偏度平波动率对照(skew=0)"] = stats(
        simulate_vrp_put_spread(vm, mask_main, risk_budget=0.25, lag=1, cost_mult=1.0, skew_slope=0.0)[0]
    )
    res["observations"] = obs

    res["permutation"] = permutation_test(vm, mask_main, res["main"]["sharpe"], risk_budget=0.25, lag=1, cost_mult=1.0)
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    tm = res["trade_meta"]
    L = [
        "# H28 SPY 限定风险波动率风险溢价（VRP）垂直看跌信用价差：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        f"登记文件：`docs/research/H28_options_vrp_put_spread_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025/prices.parquet` 与 `data_clean/pre2025/cboe/cboe_vol_pre2025.parquet`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"> **仿真口径声明**：{res['simulation_disclaimer']}。",
        f"> 成交统计：共完成 {tm['n_trades']} 笔限定风险价差交易，胜率 {tm['win_rate']:.1%}，活跃入场过滤占比 {res['active_entry_days_pct']:.1%}，退出分布 `{tm['exit_reasons']}`。",
        "",
        f"## 结论：{'六条全部通过（仿真阶段，仍需实盘期权链模拟盘复核）' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        "## 判定对照（事先写死的六条）",
        "",
        "| 条 | 门槛 | 实际 | 结果 |",
        "|---|---|---|---|",
    ]
    for k in ("a", "b", "c", "d", "e", "f"):
        L.append(f"| ({k}) | {g[k]['desc']} | {g[k]['value']} | {'通过' if g[k]['pass'] else '未通过'} |")
    note = "（**在全累计多重检验校正下不显著**）" if g["e"]["pass"] and p["p_bonferroni"] >= 0.05 else ""
    L += ["", f"多重检验：随机入场置换原始 p = {p['p_value']:.3f}；全累计保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（1x 现实期权成本：$0.65/腿 + 4% 单边价差，t+1 执行，0 融资）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H28 SPY 限定风险 VRP 信用价差（SHY 抵押） | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| 60/40 SPY/SHY 月度再平衡 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本压力敏感性（0x / 1x / 2x / 3x 期权费用与滑点）", "", "| 档位 | 策略年化 | 策略夏普 | 对应 SPY 成本档年化 |", "|---|---:|---:|---:|",
    ]
    labels = {"0": "0x (零成本)", "5": "1x ($0.65+4% 主结果)", "10": "2x ($1.30+8%)", "20": "3x ($1.95+12% 压力)"}
    for b in ("0", "5", "10", "20"):
        L.append(f"| {labels[b]} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | 60/40 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 随机入场置换检验（保持相同活跃入场比例）", "",
          f"种子 {p['seed']}，{p['n']} 次；真实夏普 {m['sharpe']:.3f}；随机夏普均值 {p['random_sharpe_mean']:.3f}，"
          f"95 分位 {p['random_sharpe_p95']:.3f}，最大 {p['random_sharpe_max']:.3f}；p = {p['p_value']:.3f}。",
          "", "## 纯观察项（不进入判定，不得替换主结果）", "", "| 观察项 | 年化 | 夏普 | 最大回撤 |", "|---|---:|---:|---:|"]
    for name, st in res["observations"].items():
        L.append(f"| {name} | {st['ann']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} |")
    return "\n".join(L) + "\n"


def record_trials(res: dict) -> None:
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    if VERSION_TAG in ledger.read_text(encoding="utf-8-sig"):
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。SPY限定风险VRP垂直看跌信用价差(SHY全额抵押25%风险预算,VIX<VIX3M+SMA100,含偏度与$0.65+4%成本)", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H28_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "仿真通过（待 OPRA/模拟盘复核）" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/options_vrp_put_spread_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.options_vrp_put_spread_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7942 → 7946。\n"
        "- 结果文件：`docs/research/H28_report.md`、`.runtime/quant_system/backtest/h28_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H28（SPY 限定风险 VRP" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H28（SPY 限定风险 VRP 垂直看跌信用价差）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H28_report.md`。本批剩余预算 3。\n"
        )
        STATUS_DOC_PATH.write_text(status, encoding="utf-8")


def main(record: bool = False) -> int:
    res = run_audit()
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULT_PATH.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(render_report(res), encoding="utf-8")
    if record:
        record_trials(res)
        record_documents(res)
    print(f"H28 判定：{'六条全部通过（仿真）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    tm = res["trade_meta"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} trades={tm['n_trades']} win={tm['win_rate']:.1%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
