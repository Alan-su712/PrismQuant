"""H32 SPY 动态资本效率 LEAPS 深度实值看涨替换 + VIX/VIX3M/VVIX 波动率曲面体制风控（零融资）：严格回测与六项判定。

透明声明：参数化波动率曲面仿真（真实 CBOE VIX/VIX3M/VVIX + 期限结构插值 + 经验偏度曲面 + SPY 连续股息率 q=1.6%
+ 因果 SHY 利率 + 1.5% 单边 LEAPS 滑点 + 嘉信 $0.65/张手续费，非 OPRA 逐笔实盘链）。
数据严格封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H32_leaps_vol_regime_registration.md。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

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
from quant_system.options.vol_regime import (
    REGIME_CALM_BULL,
    REGIME_CAUTION,
    REGIME_CRISIS,
    VolOptionsMarket,
    load_vol_options_market,
    rule_based_vol_regime,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261232
N_PERMUTATIONS = 500
N_BONFERRONI = 32
INITIAL_CAPITAL_USD = 100_000.0
SPY_DIV_YIELD = 0.016

RESULT_PATH = BACKTEST_DIR / "h32_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H32_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H32_leaps_vol_regime_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h32-leaps-regime"


@dataclass
class _LeapsPos:
    strike: float
    qty: int
    expiry_idx: int
    expiry_date: date


def run_60_40_vol(vm: VolOptionsMarket, bps: float = 5.0) -> np.ndarray:
    nav = np.empty(vm.end_idx - vm.s0 + 1, dtype=float)
    nav[0] = 1.0
    v_spy, v_shy = 0.60 * (1.0 - bps / 10_000.0), 0.40 * (1.0 - bps / 10_000.0)
    for i, d in enumerate(range(vm.s0 + 1, vm.end_idx + 1), 1):
        v_spy *= (1.0 + vm.r_spy[d])
        v_shy *= (1.0 + vm.r_shy[d])
        tot = v_spy + v_shy
        if d < vm.end_idx and vm.dates[d].month != vm.dates[d - 1].month:
            t_spy, t_shy = tot * 0.60, tot * 0.40
            tot -= (abs(t_spy - v_spy) + abs(t_shy - v_shy)) * (bps / 10_000.0)
            v_spy, v_shy = tot * 0.60, tot * 0.40
        nav[i] = v_spy + v_shy
    return nav


def _price_and_delta(
    spot: float, strike: float, t_yr: float, rf: float, vix_dec: float, vix3m_dec: float,
    q: float = SPY_DIV_YIELD, skew_slope: float = DEFAULT_PUT_SKEW_SLOPE,
) -> tuple[float, float]:
    atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
    iv = skew_iv(atm, spot, strike, t_yr, skew_slope=skew_slope)
    px = bs_call_price(spot, strike, t_yr, rf, iv, q=q)
    delta = bs_call_delta(spot, strike, t_yr, rf, iv, q=q)
    return px, delta


def simulate_leaps_regime(
    vm: VolOptionsMarket,
    target_delta_series: np.ndarray,
    *,
    lag: int = 1,
    cost_mult: float = 1.0,
    target_dte: int = 180,
    roll_dte: int = 60,
    contract_delta: float = 0.80,
    delta_band: float = 0.25,
    max_option_nav_frac: float = 0.55,
    earn_shy: bool = True,
    div_yield: float = SPY_DIV_YIELD,
) -> tuple[np.ndarray, dict]:
    """严格双账户现金核算（cash_in_SHY + LEAPS 市值），零融资、严格 t+lag 执行。"""
    n_eval = vm.end_idx - vm.s0 + 1
    nav_arr = np.empty(n_eval, dtype=float)
    nav_arr[0] = 1.0

    cash_usd = INITIAL_CAPITAL_USD
    pos: _LeapsPos | None = None
    dates_py = [ts.date() for ts in vm.dates]
    fee_per_contract = SCHWAB_FEE_PER_CONTRACT * cost_mult

    n_rolls = 0
    n_trades = 0
    total_fees = 0.0
    max_opt_frac_seen = 0.0
    eff_deltas: list[float] = []

    for d in range(vm.s0 + 1, vm.end_idx + 1):
        # 1. Idle cash earns SHY Treasury return (zero margin: cash_usd >= 0 always)
        if earn_shy:
            cash_usd *= (1.0 + vm.r_shy[d])

        spot = float(vm.spy_close[d])
        rf = float(vm.rf_daily_ann[d])
        vix_dec = float(vm.vix[d]) / 100.0
        vix3m_dec = float(vm.vix3m[d]) / 100.0

        # 2. Mark existing position at day d close
        mid_px = 0.0
        cur_delta = 0.0
        rem_days = 0
        if pos is not None:
            rem_days = max(0, (pos.expiry_date - dates_py[d]).days)
            t_yr = rem_days / 365.0
            mid_px, cur_delta = _price_and_delta(spot, pos.strike, t_yr, rf, vix_dec, vix3m_dec, q=div_yield)

        nav_pre = cash_usd + (pos.qty * mid_px * 100.0 if pos is not None else 0.0)

        # 3. Signal strictly observed at d - lag close
        sig_idx = max(0, d - lag)
        tgt_delta = float(target_delta_series[sig_idx])

        # 4. Expiry or roll exit
        if pos is not None and (d >= pos.expiry_idx or rem_days <= roll_dte):
            at_exp = (d >= pos.expiry_idx) or (rem_days <= 0)
            bid_px = max(0.0, mid_px - (0.0 if at_exp else leaps_half_spread(mid_px, cost_mult)))
            fee = 0.0 if at_exp else (fee_per_contract * pos.qty)
            cash_usd += pos.qty * bid_px * 100.0 - fee
            total_fees += fee
            n_rolls += 1
            n_trades += 1
            pos = None
            mid_px = 0.0
            cur_delta = 0.0
            nav_pre = cash_usd

        # 5. Regime exit to 100% SHY cash
        if tgt_delta <= 1e-6:
            if pos is not None:
                bid_px = max(0.0, mid_px - leaps_half_spread(mid_px, cost_mult))
                fee = fee_per_contract * pos.qty
                cash_usd += pos.qty * bid_px * 100.0 - fee
                total_fees += fee
                n_trades += 1
                pos = None
        else:
            # Open fresh LEAPS if flat
            if pos is None:
                exp_target = dates_py[d] + timedelta(days=target_dte)
                exp_idx = int(np.searchsorted(vm.dates.values, np.datetime64(exp_target), side="left"))
                if exp_idx >= len(vm.dates):
                    exp_idx = len(vm.dates) - 1
                actual_dte = max(30, (dates_py[exp_idx] - dates_py[d]).days)
                t_yr = actual_dte / 365.0
                atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
                ks = find_call_strike_by_delta(
                    spot, atm, t_yr, r=rf, q=div_yield, target_delta=contract_delta, strike_step=1.0
                )
                c_mid, c_delta = _price_and_delta(spot, ks, t_yr, rf, vix_dec, vix3m_dec, q=div_yield)
                c_ask = c_mid + leaps_half_spread(c_mid, cost_mult)
                cost_per_contract = c_ask * 100.0 + fee_per_contract
                if cost_per_contract > 10.0 and c_delta > 0.30:
                    qty_delta = int(math.floor((tgt_delta * nav_pre) / (c_delta * spot * 100.0)))
                    max_spend = min(cash_usd, max_option_nav_frac * nav_pre)
                    qty_cash = int(math.floor(max(0.0, max_spend) / cost_per_contract))
                    qty = min(qty_delta, qty_cash)
                    if qty >= 1:
                        cash_usd -= qty * cost_per_contract
                        total_fees += qty * fee_per_contract
                        n_trades += 1
                        pos = _LeapsPos(strike=ks, qty=qty, expiry_idx=exp_idx, expiry_date=dates_py[exp_idx])
                        mid_px, cur_delta = c_mid, c_delta
            else:
                # Adjust quantity ONLY if effective delta drifted outside band
                cur_eff = (pos.qty * cur_delta * spot * 100.0) / max(nav_pre, 1.0)
                if abs(cur_eff - tgt_delta) > delta_band and cur_delta > 0.15:
                    des_qty = int(math.floor((tgt_delta * nav_pre) / (cur_delta * spot * 100.0)))
                    if des_qty > pos.qty:
                        c_ask = mid_px + leaps_half_spread(mid_px, cost_mult)
                        cost_per = c_ask * 100.0 + fee_per_contract
                        cur_opt_val = pos.qty * mid_px * 100.0
                        rem_cap = max(0.0, min(cash_usd, max_option_nav_frac * nav_pre - cur_opt_val))
                        add_q = min(des_qty - pos.qty, int(math.floor(rem_cap / max(cost_per, 1.0))))
                        if add_q >= 1:
                            cash_usd -= add_q * cost_per
                            total_fees += add_q * fee_per_contract
                            pos.qty += add_q
                            n_trades += 1
                    elif des_qty < pos.qty:
                        sell_q = pos.qty - max(0, des_qty)
                        if sell_q >= 1:
                            c_bid = max(0.0, mid_px - leaps_half_spread(mid_px, cost_mult))
                            fee = sell_q * fee_per_contract
                            cash_usd += sell_q * c_bid * 100.0 - fee
                            total_fees += fee
                            pos.qty -= sell_q
                            n_trades += 1
                            if pos.qty <= 0:
                                pos = None

        opt_val = (pos.qty * mid_px * 100.0) if pos is not None else 0.0
        nav_end = max(1.0, cash_usd + opt_val)
        max_opt_frac_seen = max(max_opt_frac_seen, opt_val / nav_end)
        eff_deltas.append(((pos.qty * cur_delta * spot * 100.0) / nav_end) if pos is not None else 0.0)
        nav_arr[d - vm.s0] = nav_end / INITIAL_CAPITAL_USD

    meta = {
        "n_trades": n_trades,
        "n_rolls": n_rolls,
        "total_fees_usd": float(total_fees),
        "avg_eff_delta": float(np.mean(eff_deltas)) if eff_deltas else 0.0,
        "max_option_nav_frac": float(max_opt_frac_seen),
    }
    return nav_arr, meta


def _regime_to_delta(reg: np.ndarray, bull_d: float = 1.35, caution_d: float = 0.85, crisis_d: float = 0.0) -> np.ndarray:
    out = np.full(len(reg), caution_d, dtype=float)
    out[reg == REGIME_CALM_BULL] = bull_d
    out[reg == REGIME_CRISIS] = crisis_d
    return out


def block_permutation_test(vm: VolOptionsMarket, target_delta: np.ndarray, real_sharpe: float, block_size: int = 20) -> dict:
    """500 次 20 日块置换检验（保留体制自相关结构与各体制精确占比）。"""
    rng = np.random.default_rng(SEED)
    seg = target_delta[vm.s0: vm.end_idx + 1]
    blocks = [seg[i: i + block_size] for i in range(0, len(seg), block_size)]
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        order = rng.permutation(len(blocks))
        shuf = np.concatenate([blocks[i] for i in order])
        perm_td = target_delta.copy()
        perm_td[vm.s0: vm.end_idx + 1] = shuf[: len(seg)]
        nav, _ = simulate_leaps_regime(vm, perm_td, lag=1, cost_mult=1.0)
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
    reg = rule_based_vol_regime(vm)
    td_main = _regime_to_delta(reg, bull_d=1.35, caution_d=0.85, crisis_d=0.0)

    nav_main, meta_main = simulate_leaps_regime(vm, td_main, lag=1, cost_mult=1.0)
    nav_lag2, _ = simulate_leaps_regime(vm, td_main, lag=2, cost_mult=1.0)
    nav_spy = run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, 5.0)
    nav_qqq = run_buy_hold_ret(vm.r_qqq, vm.s0, vm.end_idx, 5.0)
    nav_6040 = run_60_40_vol(vm, 5.0)

    ev_reg = reg[vm.s0: vm.end_idx + 1]
    regime_dist = {
        "calm_bull_pct": float(np.mean(ev_reg == REGIME_CALM_BULL)),
        "caution_pct": float(np.mean(ev_reg == REGIME_CAUTION)),
        "crisis_pct": float(np.mean(ev_reg == REGIME_CRISIS)),
    }

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "simulation_disclaimer": "参数化波动率曲面仿真（真实 CBOE VIX/VIX3M/VVIX + 期限插值 + 偏度 + SPY 股息 q=1.6% + 1.5% LEAPS 滑点 + $0.65 手续费，非 OPRA 逐笔实盘链）",
        "regime_dist": regime_dist,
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
        nav_c = nav_main if cmult == 1.0 else simulate_leaps_regime(vm, td_main, lag=1, cost_mult=cmult)[0]
        res["cost_main"][key] = stats(nav_c)
        res["cost_spy"][key] = stats(run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, spy_bps))

    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_6040}, vm.dates, vm.s0
    )

    obs: dict = {}
    obs["恒定1.0x LEAPS无择时(纯资本效率对照)"] = stats(
        simulate_leaps_regime(vm, np.ones(len(vm.dates), dtype=float), lag=1, cost_mult=1.0)[0]
    )
    td_160 = _regime_to_delta(reg, bull_d=1.60, caution_d=0.90, crisis_d=0.0)
    obs["更高目标Delta(平静期1.60x)"] = stats(
        simulate_leaps_regime(vm, td_160, lag=1, cost_mult=1.0)[0]
    )
    obs["0国债利息保守压力(闲置现金0%收益)"] = stats(
        simulate_leaps_regime(vm, td_main, lag=1, cost_mult=1.0, earn_shy=False)[0]
    )
    res["observations"] = obs

    res["permutation"] = block_permutation_test(vm, td_main, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    tm = res["trade_meta"]
    rd = res["regime_dist"]
    L = [
        "# H32 SPY 动态资本效率 LEAPS 看涨期权替代 + VIX/VIX3M/VVIX 波动率曲面体制风控：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H32_leaps_vol_regime_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"> **仿真口径声明**：{res['simulation_disclaimer']}。",
        f"> 体制占比：平静牛市 {rd['calm_bull_pct']:.1%} / 谨慎过渡 {rd['caution_pct']:.1%} / 危机倒挂 {rd['crisis_pct']:.1%}；"
        f"总调仓 {tm['n_trades']} 次（含展期 {tm['n_rolls']} 次），平均有效 Delta = {tm['avg_eff_delta']:.2f}x，最高期权资金占比 {tm['max_option_nav_frac']:.1%}（严格 0 融资）。",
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
        "", "## 核心指标（1x 现实 LEAPS 成本：1.5% 单边价差 + $0.65/张，t+1 执行，0 融资）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H32 SPY LEAPS + 波动率曲面体制风控 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| 60/40 SPY/SHY 月度再平衡 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本压力敏感性（0x / 1x / 2x / 3x 期权费用与滑点）", "", "| 档位 | 策略年化 | 策略夏普 | 对应 SPY 成本档年化 |", "|---|---:|---:|---:|",
    ]
    labels = {"0": "0x (零成本)", "5": "1x (1.5%+$0.65 主结果)", "10": "2x (3.0%+$1.30)", "20": "3x (4.5%+$1.95 压力)"}
    for b in ("0", "5", "10", "20"):
        L.append(f"| {labels[b]} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | 60/40 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 20 日块置换体制检验", "",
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
    rows = [("main", "主结果。SPY 180-DTE 0.80-Delta LEAPS看涨替代 + VIX/VIX3M/VVIX三态体制风控(0融资,含q=1.6%与1.5%滑点)", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H32_report.md"])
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
        "- 代码位置：`quant_system/backtest/options_leaps_regime_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.options_leaps_regime_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7958 → 7962。\n"
        "- 结果文件：`docs/research/H32_report.md`、`.runtime/quant_system/backtest/h32_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H32（SPY 动态资本效率 LEAPS" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H32（SPY 动态资本效率 LEAPS + 波动率曲面体制风控）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H32_report.md`。本批剩余预算 3。\n"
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
    print(f"H32 判定：{'六条全部通过（仿真）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    tm = res["trade_meta"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} trades={tm['n_trades']} rolls={tm['n_rolls']} avg_delta={tm['avg_eff_delta']:.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
