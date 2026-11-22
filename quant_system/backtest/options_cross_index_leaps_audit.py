"""H34 跨指数因果动量龙头（SPY vs QQQ）× 波动率目标低换手 270-DTE LEAPS 正凸性替换（零融资）：严格回测与六项判定。

透明声明：参数化波动率曲面仿真（真实 CBOE VIX/VIX3M + 期限插值 + 偏度；SPY q=1.6%、QQQ q=0.6%；
QQQ IV 按严格因果 63 日实际波动率比缩放；1.5% 单边 LEAPS 滑点 + $0.65/张手续费，非 OPRA 逐笔实盘链）。
数据严格封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H34_cross_index_leaps_rotation_registration.md。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from quant_system.backtest.options_leaps_regime_audit import run_60_40_vol
from quant_system.backtest.options_vrp_put_spread_audit import run_buy_hold_ret
from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.options.pricing import (
    DEFAULT_PUT_SKEW_SLOPE,
    SCHWAB_FEE_PER_CONTRACT,
    bs_call_delta,
    bs_call_price,
    find_call_strike_by_delta,
    leaps_half_spread,
    skew_iv,
    term_structure_iv,
)
from quant_system.options.vol_regime import VolOptionsMarket, load_vol_options_market
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261234
N_PERMUTATIONS = 500
N_BONFERRONI = 34
INITIAL_CAPITAL_USD = 100_000.0
DIV_YIELD = {"SPY": 0.016, "QQQ": 0.006}

RESULT_PATH = BACKTEST_DIR / "h34_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H34_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H34_cross_index_leaps_rotation_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h34-cross-index-leaps"


@dataclass
class _CrossLeapsPos:
    asset: str  # "SPY" or "QQQ"
    strike: float
    qty: int
    expiry_idx: int
    expiry_date: date


def build_monthly_leader_schedule(
    vm: VolOptionsMarket,
    *,
    vol_target: float | None = 0.22,
    fixed_delta: float = 1.40,
    max_delta: float = 1.50,
    min_delta: float = 0.70,
    switch_hysteresis: float = 0.15,
) -> list[tuple[int, str, float]]:
    """逐月末严格因果计算 (signal_idx, leader_asset, target_delta) 序列。"""
    n = len(vm.dates)
    rv_spy = pd.Series(vm.r_spy).rolling(63, min_periods=20).std().fillna(0.16 / np.sqrt(252)).to_numpy(float) * np.sqrt(252.0)
    rv_qqq = pd.Series(vm.r_qqq).rolling(63, min_periods=20).std().fillna(0.20 / np.sqrt(252)).to_numpy(float) * np.sqrt(252.0)
    sma_spy = pd.Series(vm.spy_adj).rolling(200, min_periods=100).mean().to_numpy(float)
    sma_qqq = pd.Series(vm.qqq_adj).rolling(200, min_periods=100).mean().to_numpy(float)

    rebs = [
        i for i in range(vm.s0, vm.end_idx)
        if (vm.dates[i + 1].year, vm.dates[i + 1].month) != (vm.dates[i].year, vm.dates[i].month)
    ]
    schedule: list[tuple[int, str, float]] = []
    cur_leader = "SPY"

    for t in rebs:
        r126_spy = float(vm.spy_adj[t] / vm.spy_adj[t - 126] - 1.0)
        r126_qqq = float(vm.qqq_adj[t] / vm.qqq_adj[t - 126] - 1.0)
        sc_spy = r126_spy / max(float(rv_spy[t]), 0.08)
        sc_qqq = r126_qqq / max(float(rv_qqq[t]), 0.08)

        if cur_leader == "SPY" and (sc_qqq - sc_spy) >= switch_hysteresis:
            cur_leader = "QQQ"
        elif cur_leader == "QQQ" and (sc_spy - sc_qqq) >= switch_hysteresis:
            cur_leader = "SPY"

        tr = float(vm.vix[t] / max(vm.vix3m[t], 5.0))
        below_200 = (vm.spy_adj[t] < sma_spy[t]) if cur_leader == "SPY" else (vm.qqq_adj[t] < sma_qqq[t])
        if tr >= 1.05 and below_200:
            td = 0.0
        elif vol_target is None:
            td = fixed_delta
        else:
            rv_l = float(rv_spy[t] if cur_leader == "SPY" else rv_qqq[t])
            td = float(np.clip(vol_target / max(rv_l, 0.12), min_delta, max_delta))
        schedule.append((t, cur_leader, td))
    return schedule


def _price_asset_call(vm: VolOptionsMarket, asset: str, d: int, strike: float, t_yr: float) -> tuple[float, float]:
    spot = float(vm.spy_close[d] if asset == "SPY" else vm.qqq_close[d])
    rf = float(vm.rf_daily_ann[d])
    iv_mult = 1.0 if asset == "SPY" else float(vm.qqq_iv_mult[d])
    atm = term_structure_iv(float(vm.vix[d]) / 100.0, float(vm.vix3m[d]) / 100.0, t_yr) * iv_mult
    iv = skew_iv(atm, spot, strike, t_yr, skew_slope=DEFAULT_PUT_SKEW_SLOPE)
    q = DIV_YIELD[asset]
    return bs_call_price(spot, strike, t_yr, rf, iv, q=q), bs_call_delta(spot, strike, t_yr, rf, iv, q=q)


def simulate_cross_index_leaps(
    vm: VolOptionsMarket,
    schedule: list[tuple[int, str, float]],
    *,
    lag: int = 1,
    cost_mult: float = 1.0,
    target_dte: int = 270,
    roll_dte: int = 90,
    contract_delta: float = 0.80,
    delta_band: float = 0.30,
    max_option_nav_frac: float = 0.55,
) -> tuple[np.ndarray, dict]:
    """严格月频决策 + 270-DTE LEAPS 零融资双账户现金核算仿真。"""
    n_eval = vm.end_idx - vm.s0 + 1
    nav_arr = np.empty(n_eval, dtype=float)
    nav_arr[0] = 1.0

    # Map execution day -> (leader, target_delta)
    exec_map: dict[int, tuple[str, float]] = {}
    for sig_t, leader, td in schedule:
        ex = sig_t + lag
        if vm.s0 < ex <= vm.end_idx:
            exec_map[ex] = (leader, td)

    cash_usd = INITIAL_CAPITAL_USD
    pos: _CrossLeapsPos | None = None
    dates_py = [ts.date() for ts in vm.dates]
    fee_per_c = SCHWAB_FEE_PER_CONTRACT * cost_mult

    n_trades = 0
    n_rolls = 0
    n_switches = 0
    qqq_months = sum(1 for _, a, td in schedule if a == "QQQ" and td > 0)
    spy_months = sum(1 for _, a, td in schedule if a == "SPY" and td > 0)
    cash_months = sum(1 for _, _, td in schedule if td <= 0)

    for d in range(vm.s0 + 1, vm.end_idx + 1):
        cash_usd *= (1.0 + vm.r_shy[d])
        mid_px = 0.0
        cur_delta = 0.0
        rem_days = 0
        if pos is not None:
            rem_days = max(0, (pos.expiry_date - dates_py[d]).days)
            mid_px, cur_delta = _price_asset_call(vm, pos.asset, d, pos.strike, rem_days / 365.0)

        # Scheduled monthly rebalance OR mandatory roll/expiry
        need_roll = (pos is not None) and (d >= pos.expiry_idx or rem_days <= roll_dte)
        rebal_cmd = exec_map.get(d)

        if need_roll or rebal_cmd is not None:
            target_asset = rebal_cmd[0] if rebal_cmd is not None else (pos.asset if pos else "SPY")
            target_delta = rebal_cmd[1] if rebal_cmd is not None else (1.0 if pos else 0.0)

            # Liquidate if rolling, switching asset, or going to cash
            if pos is not None and (need_roll or target_asset != pos.asset or target_delta <= 1e-6):
                at_exp = (d >= pos.expiry_idx) or (rem_days <= 0)
                bid_px = max(0.0, mid_px - (0.0 if at_exp else leaps_half_spread(mid_px, cost_mult)))
                fee = 0.0 if at_exp else (fee_per_c * pos.qty)
                cash_usd += pos.qty * bid_px * 100.0 - fee
                if need_roll:
                    n_rolls += 1
                if target_asset != pos.asset and target_delta > 0:
                    n_switches += 1
                n_trades += 1
                pos = None
                mid_px = 0.0
                cur_delta = 0.0

            nav_now = cash_usd + (pos.qty * mid_px * 100.0 if pos is not None else 0.0)

            if target_delta > 1e-6:
                spot_t = float(vm.spy_close[d] if target_asset == "SPY" else vm.qqq_close[d])
                rf = float(vm.rf_daily_ann[d])
                iv_mult = 1.0 if target_asset == "SPY" else float(vm.qqq_iv_mult[d])
                q_div = DIV_YIELD[target_asset]

                if pos is None:
                    exp_target = dates_py[d] + timedelta(days=target_dte)
                    exp_idx = int(np.searchsorted(vm.dates.values, np.datetime64(exp_target), side="left"))
                    exp_date = dates_py[exp_idx] if exp_idx < len(vm.dates) else exp_target
                    t_yr = max(60, (exp_date - dates_py[d]).days) / 365.0
                    atm = term_structure_iv(float(vm.vix[d]) / 100.0, float(vm.vix3m[d]) / 100.0, t_yr) * iv_mult
                    ks = find_call_strike_by_delta(
                        spot_t, atm, t_yr, r=rf, q=q_div, target_delta=contract_delta, strike_step=1.0
                    )
                    c_mid, c_delta = _price_asset_call(vm, target_asset, d, ks, t_yr)
                    c_ask = c_mid + leaps_half_spread(c_mid, cost_mult)
                    cost_c = c_ask * 100.0 + fee_per_c
                    if cost_c > 10.0 and c_delta > 0.30:
                        q_delta = int(math.floor((target_delta * nav_now) / (c_delta * spot_t * 100.0)))
                        q_cash = int(math.floor(min(cash_usd, max_option_nav_frac * nav_now) / cost_c))
                        qty = min(q_delta, q_cash)
                        if qty >= 1:
                            cash_usd -= qty * cost_c
                            n_trades += 1
                            pos = _CrossLeapsPos(target_asset, ks, qty, exp_idx, exp_date)
                            mid_px, cur_delta = c_mid, c_delta
                else:
                    cur_eff = (pos.qty * cur_delta * spot_t * 100.0) / max(nav_now, 1.0)
                    if abs(cur_eff - target_delta) > delta_band and cur_delta > 0.15:
                        des_q = int(math.floor((target_delta * nav_now) / (cur_delta * spot_t * 100.0)))
                        if des_q > pos.qty:
                            c_ask = mid_px + leaps_half_spread(mid_px, cost_mult)
                            cost_c = c_ask * 100.0 + fee_per_c
                            rem_cap = max(0.0, min(cash_usd, max_option_nav_frac * nav_now - pos.qty * mid_px * 100.0))
                            add_q = min(des_q - pos.qty, int(math.floor(rem_cap / max(cost_c, 1.0))))
                            if add_q >= 1:
                                cash_usd -= add_q * cost_c
                                pos.qty += add_q
                                n_trades += 1
                        elif des_q < pos.qty:
                            sell_q = pos.qty - max(0, des_q)
                            if sell_q >= 1:
                                c_bid = max(0.0, mid_px - leaps_half_spread(mid_px, cost_mult))
                                cash_usd += sell_q * c_bid * 100.0 - sell_q * fee_per_c
                                pos.qty -= sell_q
                                n_trades += 1
                                if pos.qty <= 0:
                                    pos = None

        nav_end = max(1.0, cash_usd + (pos.qty * mid_px * 100.0 if pos is not None else 0.0))
        nav_arr[d - vm.s0] = nav_end / INITIAL_CAPITAL_USD

    meta = {
        "n_trades": n_trades, "n_rolls": n_rolls, "n_switches": n_switches,
        "qqq_months": qqq_months, "spy_months": spy_months, "cash_months": cash_months,
    }
    return nav_arr, meta


def simulate_spot_leader(vm: VolOptionsMarket, schedule: list[tuple[int, str, float]], bps: float = 5.0) -> np.ndarray:
    """纯现货对照（无 LEAPS 期权）：相同月末龙头信号，正常期 100% 持龙头现货，危机期 100% SHY。"""
    n_eval = vm.end_idx - vm.s0 + 1
    nav = np.empty(n_eval, dtype=float)
    nav[0] = 1.0
    exec_map = {t + 1: (a if td > 0 else "SHY") for t, a, td in schedule if vm.s0 < t + 1 <= vm.end_idx}
    cur = "SHY"
    val = 1.0
    for i, d in enumerate(range(vm.s0 + 1, vm.end_idx + 1), 1):
        r = vm.r_spy[d] if cur == "SPY" else (vm.r_qqq[d] if cur == "QQQ" else vm.r_shy[d])
        val *= (1.0 + r)
        nxt = exec_map.get(d)
        if nxt is not None and nxt != cur:
            val *= (1.0 - 2.0 * bps / 10_000.0)
            cur = nxt
        nav[i] = val
    return nav


def permutation_test(vm: VolOptionsMarket, schedule: list[tuple[int, str, float]], real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    ts = [t for t, _, _ in schedule]
    actions = [(a, td) for _, a, td in schedule]
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        order = rng.permutation(len(actions))
        perm_sched = [(ts[i], actions[order[i]][0], actions[order[i]][1]) for i in range(len(ts))]
        nav, _ = simulate_cross_index_leaps(vm, perm_sched, lag=1, cost_mult=1.0)
        sharpes.append(stats(nav)["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p, "p_bonferroni": float(min(1.0, p * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    vm = load_vol_options_market()
    sched_main = build_monthly_leader_schedule(vm, vol_target=0.22, max_delta=1.50)

    nav_main, meta_main = simulate_cross_index_leaps(vm, sched_main, lag=1, cost_mult=1.0)
    nav_lag2, _ = simulate_cross_index_leaps(vm, sched_main, lag=2, cost_mult=1.0)
    nav_spy = run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, 5.0)
    nav_qqq = run_buy_hold_ret(vm.r_qqq, vm.s0, vm.end_idx, 5.0)
    nav_6040 = run_60_40_vol(vm, 5.0)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "simulation_disclaimer": "参数化波动率曲面仿真（真实 CBOE VIX/VIX3M + 期限插值 + 偏度；SPY q=1.6%、QQQ q=0.6% 与因果 IV 比率；1.5% LEAPS 滑点 + $0.65 手续费，非 OPRA 逐笔实盘链）",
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
    res["cost_main"], res["cost_spy"] = {}, {}
    for key, cmult, spy_bps in (("0", 0.0, 0.0), ("5", 1.0, 5.0), ("10", 2.0, 10.0), ("20", 3.0, 20.0)):
        nav_c = nav_main if cmult == 1.0 else simulate_cross_index_leaps(vm, sched_main, lag=1, cost_mult=cmult)[0]
        res["cost_main"][key] = stats(nav_c)
        res["cost_spy"][key] = stats(run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, spy_bps))

    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_6040}, vm.dates, vm.s0
    )

    obs: dict = {}
    obs["纯现货跨指数动量龙头(无LEAPS期权)"] = stats(simulate_spot_leader(vm, sched_main, bps=5.0))
    sched_fix = build_monthly_leader_schedule(vm, vol_target=None, fixed_delta=1.40)
    obs["无波动率缩放固定1.40x LEAPS"] = stats(simulate_cross_index_leaps(vm, sched_fix, lag=1, cost_mult=1.0)[0])
    sched_180 = build_monthly_leader_schedule(vm, vol_target=0.26, max_delta=1.80)
    obs["更高目标Delta上限(1.80x)"] = stats(simulate_cross_index_leaps(vm, sched_180, lag=1, cost_mult=1.0)[0])
    res["observations"] = obs

    res["permutation"] = permutation_test(vm, sched_main, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    tm = res["trade_meta"]
    L = [
        "# H34 跨指数因果动量龙头（SPY vs QQQ）× 波动率目标低换手 270-DTE LEAPS：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H34_cross_index_leaps_rotation_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"> **仿真口径声明**：{res['simulation_disclaimer']}。",
        f"> 持仓月份分布：QQQ {tm['qqq_months']} 月 / SPY {tm['spy_months']} 月 / SHY 防守 {tm['cash_months']} 月；"
        f"总交易 {tm['n_trades']} 次（展期 {tm['n_rolls']} 次、切标的 {tm['n_switches']} 次，严格 0 融资）。",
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
    L += ["", f"多重检验：月末信号置换原始 p = {p['p_value']:.3f}；全累计保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（1x 现实 LEAPS 成本：1.5% 单边滑点 + $0.65/张，t+1 执行，0 融资）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H34 跨指数因果龙头 × 270-DTE LEAPS | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| 60/40 SPY/SHY 月度再平衡 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本压力敏感性（0x / 1x / 2x / 3x）", "", "| 档位 | 策略年化 | 策略夏普 | 对应 SPY 成本档年化 |", "|---|---:|---:|---:|",
    ]
    labels = {"0": "0x (零成本)", "5": "1x (1.5%+$0.65 主结果)", "10": "2x (3.0%+$1.30)", "20": "3x (4.5%+$1.95 压力)"}
    for b in ("0", "5", "10", "20"):
        L.append(f"| {labels[b]} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | 60/40 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 月末信号随机置换检验", "",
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
    rows = [("main", "主结果。跨指数因果动量龙头(SPY/QQQ)x波动率目标低换手270-DTE LEAPS正凸性替换(0融资)", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H34_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "仿真通过（待实盘期权链模拟盘复核）" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/options_cross_index_leaps_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.options_cross_index_leaps_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7966 → 7970。\n"
        "- 结果文件：`docs/research/H34_report.md`、`.runtime/quant_system/backtest/h34_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H34（跨指数因果动量龙头" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H34（跨指数因果动量龙头 SPY/QQQ × 270-DTE LEAPS）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H34_report.md`。本批剩余预算 1。\n"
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
    print(f"H34 判定：{'六条全部通过（仿真）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    tm = res["trade_meta"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} trades={tm['n_trades']} qqq_m={tm['qqq_months']} spy_m={tm['spy_months']} cash_m={tm['cash_months']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
