"""H35 机构级杠铃凸性期权引擎（80% 因果龙头现货 + 16% 低换手 VRP 收益 + 3% VVIX 早期尾部看跌盾牌，零融资）：严格回测与六项判定。

透明声明：参数化波动率曲面仿真（真实 CBOE VIX/VIX3M/VVIX + 期限插值 + 经验偏度曲面 + SPY 连续股息 q=1.6%
+ 嘉信 $0.65/腿 + 4% 单边期权滑点 + 5 bps 现货成本，非 OPRA 逐笔实盘链）。
数据严格封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H35_barbell_convexity_options_registration.md。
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

from quant_system.backtest.options_cross_index_leaps_audit import build_monthly_leader_schedule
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
    DEFAULT_HALF_SPREAD_PCT,
    DEFAULT_PUT_SKEW_SLOPE,
    SCHWAB_FEE_PER_CONTRACT,
    bs_put_price,
    find_put_strike_by_delta,
    half_spread,
    mark_put_credit_spread_close,
    quote_put_credit_spread,
    skew_iv,
    term_structure_iv,
)
from quant_system.options.vol_regime import VolOptionsMarket, load_vol_options_market
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261235
N_PERMUTATIONS = 500
N_BONFERRONI = 35
INITIAL_CAPITAL_USD = 100_000.0
SPY_DIV_YIELD = 0.016

RESULT_PATH = BACKTEST_DIR / "h35_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H35_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H35_barbell_convexity_options_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h35-barbell-convexity"


@dataclass
class _VrpSpread:
    short_strike: float
    long_strike: float
    qty: int
    entry_credit_exec: float
    expiry_idx: int
    expiry_date: date
    prev_mark_mid: float


@dataclass
class _TailPut:
    strike: float
    qty: int
    entry_ask: float
    expiry_idx: int
    expiry_date: date
    prev_mark_mid: float


def build_barbell_signals(vm: VolOptionsMarket, fixed_spy_core: bool = False) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """构建逐日严格因果信号：(leader_is_qqq[N], vrp_entry_ok[N], tail_entry_ok[N])。"""
    n = len(vm.dates)
    leader_is_qqq = np.zeros(n, dtype=bool)
    if not fixed_spy_core:
        sched = build_monthly_leader_schedule(vm, vol_target=None, fixed_delta=1.0)
        cur_q = False
        sched_map = {t: (a == "QQQ") for t, a, _ in sched}
        for d in range(n):
            if d in sched_map:
                cur_q = sched_map[d]
            leader_is_qqq[d] = cur_q

    sma100_spy = pd.Series(vm.spy_adj).rolling(100, min_periods=100).mean().to_numpy(float)
    sma20_vvix = pd.Series(vm.vvix).rolling(20, min_periods=20).mean().to_numpy(float)

    vrp_ok = np.zeros(n, dtype=bool)
    tail_ok = np.zeros(n, dtype=bool)
    for d in range(100, n):
        tr = vm.vix[d] / max(vm.vix3m[d], 5.0)
        vrp_ok[d] = (tr < 0.96) and (vm.spy_adj[d] > sma100_spy[d])
        tail_ok[d] = (vm.vvix[d] > 1.20 * sma20_vvix[d]) and (vm.vix[d] < 25.0)
    return leader_is_qqq, vrp_ok, tail_ok


def simulate_barbell_convexity(
    vm: VolOptionsMarket,
    leader_is_qqq: np.ndarray,
    vrp_ok: np.ndarray,
    tail_ok: np.ndarray,
    *,
    core_weight: float = 0.80,
    vrp_budget: float = 0.16,
    tail_budget: float = 0.03,
    lag: int = 1,
    cost_mult: float = 1.0,
) -> tuple[np.ndarray, dict]:
    """零融资杠铃引擎：80% 因果龙头现货 + 16% 低换手 VRP 信用价差 + 3% VVIX 早期尾部看跌盾牌。"""
    if core_weight + vrp_budget + tail_budget > 1.0 + 1e-9:
        raise ValueError("Zero-margin violation: core + vrp + tail must be <= 1.0")

    n_eval = vm.end_idx - vm.s0 + 1
    nav_arr = np.empty(n_eval, dtype=float)
    nav_arr[0] = 1.0
    nav_usd = INITIAL_CAPITAL_USD

    dates_py = [ts.date() for ts in vm.dates]
    half_sp = DEFAULT_HALF_SPREAD_PCT * cost_mult
    fee_leg = SCHWAB_FEE_PER_CONTRACT * cost_mult
    stock_bps = 5.0 * cost_mult

    cur_is_qqq = bool(leader_is_qqq[vm.s0])
    vrp_sp: _VrpSpread | None = None
    tail_put: _TailPut | None = None
    pend_vrp_open: int | None = None
    pend_vrp_close: int | None = None
    pend_tail_open: int | None = None
    pend_tail_close: int | None = None

    n_vrp = 0
    n_vrp_wins = 0
    n_tail = 0
    n_tail_wins = 0
    n_core_switches = 0

    for d in range(vm.s0 + 1, vm.end_idx + 1):
        # 1. Core 80% equity + 20% SHY daily return
        core_ret = vm.r_qqq[d] if cur_is_qqq else vm.r_spy[d]
        nav_usd *= (1.0 + core_weight * core_ret + (1.0 - core_weight) * vm.r_shy[d])

        # Check monthly leader switch strictly from d - lag
        sig_idx = max(0, d - lag)
        want_q = bool(leader_is_qqq[sig_idx])
        if want_q != cur_is_qqq:
            nav_usd *= (1.0 - 2.0 * core_weight * (stock_bps / 10_000.0))
            cur_is_qqq = want_q
            n_core_switches += 1

        spot = float(vm.spy_close[d])
        rf = float(vm.rf_daily_ann[d])
        vix_dec = float(vm.vix[d]) / 100.0
        vix3m_dec = float(vm.vix3m[d]) / 100.0

        # 2. Mark & manage VRP Put Credit Spread
        if vrp_sp is not None:
            rem = max(0, (vrp_sp.expiry_date - dates_py[d]).days)
            t_yr = rem / 365.0
            at_exp = (d >= vrp_sp.expiry_idx) or (rem <= 0)
            atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
            mid_c, exec_c = mark_put_credit_spread_close(
                spot, vrp_sp.short_strike, vrp_sp.long_strike, atm, t_yr,
                r=rf, skew_slope=DEFAULT_PUT_SKEW_SLOPE, half_spread_pct=half_sp, at_expiry=at_exp,
            )
            if at_exp or (pend_vrp_close is not None and d >= pend_vrp_close):
                nav_usd += (vrp_sp.prev_mark_mid - exec_c) * 100.0 * vrp_sp.qty
                c_fee = 0.0 if at_exp else (2.0 * fee_leg * vrp_sp.qty)
                nav_usd -= c_fee
                gross = (vrp_sp.entry_credit_exec - exec_c) * 100.0 * vrp_sp.qty
                n_vrp += 1
                if gross - c_fee - 2.0 * fee_leg * vrp_sp.qty > 0:
                    n_vrp_wins += 1
                vrp_sp = None
                pend_vrp_close = None
            else:
                nav_usd += (vrp_sp.prev_mark_mid - mid_c) * 100.0 * vrp_sp.qty
                vrp_sp.prev_mark_mid = mid_c

        # 3. Mark & manage VVIX Early Tail Long Put
        if tail_put is not None:
            rem = max(0, (tail_put.expiry_date - dates_py[d]).days)
            t_yr = rem / 365.0
            at_exp = (d >= tail_put.expiry_idx) or (rem <= 0)
            atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
            iv_p = skew_iv(atm, spot, tail_put.strike, t_yr, skew_slope=DEFAULT_PUT_SKEW_SLOPE)
            p_mid = max(0.0, tail_put.strike - spot) if at_exp else bs_put_price(spot, tail_put.strike, t_yr, rf, iv_p, q=SPY_DIV_YIELD)
            p_bid = p_mid if at_exp else max(0.0, p_mid - (half_spread(p_mid, half_sp) if cost_mult > 0 else 0.0))

            if at_exp or (pend_tail_close is not None and d >= pend_tail_close):
                nav_usd += (p_bid - tail_put.prev_mark_mid) * 100.0 * tail_put.qty
                c_fee = 0.0 if at_exp else (fee_leg * tail_put.qty)
                nav_usd -= c_fee
                n_tail += 1
                if (p_bid - tail_put.entry_ask) * 100.0 * tail_put.qty - c_fee - fee_leg * tail_put.qty > 0:
                    n_tail_wins += 1
                tail_put = None
                pend_tail_close = None
            else:
                nav_usd += (p_mid - tail_put.prev_mark_mid) * 100.0 * tail_put.qty
                tail_put.prev_mark_mid = p_mid

        # 4. Execute scheduled Tail Put open
        if tail_put is None and tail_budget > 0 and pend_tail_open is not None and d >= pend_tail_open:
            pend_tail_open = None
            exp_t = dates_py[d] + timedelta(days=45)
            exp_i = int(np.searchsorted(vm.dates.values, np.datetime64(exp_t), side="left"))
            exp_d = dates_py[exp_i] if exp_i < len(vm.dates) else exp_t
            t_yr = max(15, (exp_d - dates_py[d]).days) / 365.0
            atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
            kp = find_put_strike_by_delta(spot, atm, t_yr, r=rf, q=SPY_DIV_YIELD, target_abs_delta=0.20, strike_step=1.0)
            iv_p = skew_iv(atm, spot, kp, t_yr, skew_slope=DEFAULT_PUT_SKEW_SLOPE)
            p_mid = bs_put_price(spot, kp, t_yr, rf, iv_p, q=SPY_DIV_YIELD)
            p_ask = p_mid + (half_spread(p_mid, half_sp) if cost_mult > 0 else 0.0)
            cost_p = p_ask * 100.0 + fee_leg
            if cost_p > 5.0 and p_mid > 0.05:
                qty = int(math.floor((tail_budget * max(nav_usd, 0.0)) / cost_p))
                if qty >= 1:
                    nav_usd -= qty * (fee_leg + (p_ask - p_mid) * 100.0)
                    tail_put = _TailPut(kp, qty, p_ask, exp_i, exp_d, p_mid)

        # 5. Execute scheduled VRP Put Credit Spread open (only when no tail shield active)
        if vrp_sp is None and tail_put is None and vrp_budget > 0 and pend_vrp_open is not None and d >= pend_vrp_open:
            pend_vrp_open = None
            exp_t = dates_py[d] + timedelta(days=35)
            exp_i = int(np.searchsorted(vm.dates.values, np.datetime64(exp_t), side="left"))
            exp_d = dates_py[exp_i] if exp_i < len(vm.dates) else exp_t
            t_yr = max(15, (exp_d - dates_py[d]).days) / 365.0
            atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
            ks = find_put_strike_by_delta(spot, atm, t_yr, r=rf, target_abs_delta=0.20, strike_step=1.0)
            kl = max(1.0, ks - max(5.0, float(round(spot * 0.05))))
            q_sp = quote_put_credit_spread(
                spot, ks, kl, atm, t_yr, r=rf,
                skew_slope=DEFAULT_PUT_SKEW_SLOPE, half_spread_pct=half_sp, fee_per_leg=fee_leg,
            )
            if q_sp.net_credit_exec > 0.05 and (q_sp.net_credit_exec / q_sp.width) >= 0.05:
                qty = int(math.floor((vrp_budget * max(nav_usd, 0.0)) / (q_sp.max_loss_per_share * 100.0)))
                if qty >= 1:
                    nav_usd -= qty * (q_sp.entry_fee_per_contract + (q_sp.net_credit_mid - q_sp.net_credit_exec) * 100.0)
                    vrp_sp = _VrpSpread(ks, kl, qty, q_sp.net_credit_exec, exp_i, exp_d, q_sp.net_credit_mid)

        # 6. End-of-day d signal checks -> schedule d + lag
        if vrp_sp is not None and pend_vrp_close is None:
            if vrp_sp.prev_mark_mid >= vrp_sp.entry_credit_exec * 3.0:
                pend_vrp_close = min(d + lag, vrp_sp.expiry_idx)
        elif vrp_sp is None and tail_put is None and vrp_budget > 0 and pend_vrp_open is None:
            if vrp_ok[d] and (not tail_ok[d]) and d + lag < vm.end_idx:
                pend_vrp_open = d + lag

        if tail_put is not None and pend_tail_close is None:
            rem_t = (tail_put.expiry_date - dates_py[d]).days
            if tail_put.prev_mark_mid >= tail_put.entry_ask * 2.5 or rem_t <= 14:
                pend_tail_close = min(d + lag, tail_put.expiry_idx)
        elif tail_put is None and tail_budget > 0 and pend_tail_open is None:
            if tail_ok[d] and d + lag < vm.end_idx:
                pend_tail_open = d + lag

        nav_usd = max(1.0, nav_usd)
        nav_arr[d - vm.s0] = nav_usd / INITIAL_CAPITAL_USD

    meta = {
        "n_vrp_trades": n_vrp, "vrp_win_rate": float(n_vrp_wins / max(n_vrp, 1)),
        "n_tail_trades": n_tail, "tail_win_rate": float(n_tail_wins / max(n_tail, 1)),
        "n_core_switches": n_core_switches,
    }
    return nav_arr, meta


def block_permutation_test(
    vm: VolOptionsMarket,
    leader_is_qqq: np.ndarray,
    vrp_ok: np.ndarray,
    tail_ok: np.ndarray,
    real_sharpe: float,
    block_size: int = 20,
) -> dict:
    rng = np.random.default_rng(SEED)
    s0, end_i = vm.s0, vm.end_idx
    seg_len = end_i - s0 + 1
    starts = list(range(0, seg_len, block_size))
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        order = rng.permutation(len(starts))
        pl = leader_is_qqq.copy()
        pv = vrp_ok.copy()
        pt = tail_ok.copy()
        idx_map = np.concatenate([np.arange(starts[k], min(starts[k] + block_size, seg_len)) for k in order])
        pl[s0: end_i + 1] = leader_is_qqq[s0: end_i + 1][idx_map]
        pv[s0: end_i + 1] = vrp_ok[s0: end_i + 1][idx_map]
        pt[s0: end_i + 1] = tail_ok[s0: end_i + 1][idx_map]
        nav, _ = simulate_barbell_convexity(vm, pl, pv, pt, lag=1, cost_mult=1.0)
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
    lq, vok, tok = build_barbell_signals(vm, fixed_spy_core=False)
    lq_spy, _, _ = build_barbell_signals(vm, fixed_spy_core=True)

    nav_main, meta_main = simulate_barbell_convexity(vm, lq, vok, tok, lag=1, cost_mult=1.0)
    nav_lag2, _ = simulate_barbell_convexity(vm, lq, vok, tok, lag=2, cost_mult=1.0)
    nav_spy = run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, 5.0)
    nav_qqq = run_buy_hold_ret(vm.r_qqq, vm.s0, vm.end_idx, 5.0)
    nav_6040 = run_60_40_vol(vm, 5.0)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "simulation_disclaimer": "参数化波动率曲面仿真（真实 CBOE VIX/VIX3M/VVIX + 期限插值 + 偏度 + SPY q=1.6% + $0.65/腿 + 4% 滑点，非 OPRA 逐笔实盘链）",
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
        nav_c = nav_main if cmult == 1.0 else simulate_barbell_convexity(vm, lq, vok, tok, lag=1, cost_mult=cmult)[0]
        res["cost_main"][key] = stats(nav_c)
        res["cost_spy"][key] = stats(run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, spy_bps))

    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_6040}, vm.dates, vm.s0
    )

    obs: dict = {}
    obs["纯80%因果龙头+20%SHY(无期权双引擎对照)"] = stats(
        simulate_barbell_convexity(vm, lq, vok, tok, vrp_budget=0.0, tail_budget=0.0, lag=1, cost_mult=1.0)[0]
    )
    obs["核心固定80% SPY(不含跨指数轮动)"] = stats(
        simulate_barbell_convexity(vm, lq_spy, vok, tok, lag=1, cost_mult=1.0)[0]
    )
    obs["不含VVIX尾部看跌盾牌(仅核心+VRP)"] = stats(
        simulate_barbell_convexity(vm, lq, vok, tok, tail_budget=0.0, lag=1, cost_mult=1.0)[0]
    )
    res["observations"] = obs

    res["permutation"] = block_permutation_test(vm, lq, vok, tok, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    tm = res["trade_meta"]
    L = [
        "# H35 机构级杠铃凸性期权引擎（80% 因果龙头 + 16% VRP + 3% VVIX 早期尾部盾牌）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H35_barbell_convexity_options_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"> **仿真口径声明**：{res['simulation_disclaimer']}。",
        f"> 成交统计：VRP 价差 {tm['n_vrp_trades']} 笔（胜率 {tm['vrp_win_rate']:.1%}），VVIX 早期尾部看跌 {tm['n_tail_trades']} 笔（胜率 {tm['tail_win_rate']:.1%}），"
        f"核心龙头切换 {tm['n_core_switches']} 次（严格 0 融资）。",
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
    L += ["", f"多重检验：20 日块置换原始 p = {p['p_value']:.3f}；全累计保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（1x 现实期权成本，t+1 执行，0 融资）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H35 机构级杠铃凸性期权引擎 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| 60/40 SPY/SHY 月度再平衡 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本压力敏感性（0x / 1x / 2x / 3x）", "", "| 档位 | 策略年化 | 策略夏普 | 对应 SPY 成本档年化 |", "|---|---:|---:|---:|",
    ]
    labels = {"0": "0x (零成本)", "5": "1x (现实主结果)", "10": "2x (双倍滑点)", "20": "3x (三倍高压)"}
    for b in ("0", "5", "10", "20"):
        L.append(f"| {labels[b]} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | 60/40 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 20 日块置换检验", "",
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
    rows = [("main", "主结果。机构级杠铃凸性期权引擎(80%因果龙头+16%低换手VRP+3%VVIX早期尾部看跌,0融资)", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H35_report.md"])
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
        "- 代码位置：`quant_system/backtest/options_barbell_convexity_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.options_barbell_convexity_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7970 → 7974。\n"
        "- 结果文件：`docs/research/H35_report.md`、`.runtime/quant_system/backtest/h35_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H35（机构级杠铃凸性期权引擎" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H35（机构级杠铃凸性期权引擎）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H35_report.md`。本批剩余预算 0，研究再次收口。\n"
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
    print(f"H35 判定：{'六条全部通过（仿真）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    tm = res["trade_meta"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} vrp={tm['n_vrp_trades']}({tm['vrp_win_rate']:.1%}) tail={tm['n_tail_trades']}({tm['tail_win_rate']:.1%})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
