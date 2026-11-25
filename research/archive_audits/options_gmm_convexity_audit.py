"""H33 在线因果 GMM 波动率曲面体制识别驱动的双向凸性期权引擎（零融资）：严格回测与六项判定。

透明声明：参数化波动率曲面仿真（真实 CBOE VIX/VIX3M/VVIX + 期限插值 + 偏度 + SPY 股息 q=1.6%
+ 因果 SHY 无风险利率 + LEAPS 1.5% / Put 4% 单边滑点 + 嘉信 $0.65/张手续费，非 OPRA 逐笔实盘链）。
数据严格封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H33_gmm_bidirectional_convexity_registration.md。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import numpy as np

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
    bs_call_delta,
    bs_call_price,
    bs_put_price,
    find_call_strike_by_delta,
    find_put_strike_by_delta,
    half_spread,
    leaps_half_spread,
    skew_iv,
    term_structure_iv,
)
from quant_system.options.vol_regime import (
    REGIME_CALM_BULL,
    REGIME_CAUTION,
    REGIME_CRISIS,
    VolOptionsMarket,
    fit_predict_causal_gmm_regimes,
    load_vol_options_market,
    rule_based_vol_regime,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261233
N_PERMUTATIONS = 500
N_BONFERRONI = 33
INITIAL_CAPITAL_USD = 100_000.0
SPY_DIV_YIELD = 0.016

RESULT_PATH = BACKTEST_DIR / "h33_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H33_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H33_gmm_bidirectional_convexity_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h33-gmm-convexity"


@dataclass
class _OptPos:
    kind: str  # "CALL" or "PUT"
    strike: float
    qty: int
    expiry_idx: int
    expiry_date: date


def apply_persistence_filter(raw_regime: np.ndarray, confirm_days: int = 5) -> np.ndarray:
    """严格因果体制持久化滤波：新体制须连续出现 confirm_days 个交易日才切换。"""
    n = len(raw_regime)
    out = np.empty(n, dtype=int)
    if n == 0:
        return out
    cur = int(raw_regime[0])
    streak_state = cur
    streak_len = 1
    out[0] = cur
    for i in range(1, n):
        r = int(raw_regime[i])
        if r == streak_state:
            streak_len += 1
        else:
            streak_state = r
            streak_len = 1
        if streak_state != cur and streak_len >= confirm_days:
            cur = streak_state
        out[i] = cur
    return out


def _price_opt(
    kind: str, spot: float, strike: float, t_yr: float, rf: float, vix_dec: float, vix3m_dec: float
) -> tuple[float, float]:
    atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
    iv = skew_iv(atm, spot, strike, t_yr, skew_slope=DEFAULT_PUT_SKEW_SLOPE)
    if kind == "CALL":
        return (
            bs_call_price(spot, strike, t_yr, rf, iv, q=SPY_DIV_YIELD),
            bs_call_delta(spot, strike, t_yr, rf, iv, q=SPY_DIV_YIELD),
        )
    return bs_put_price(spot, strike, t_yr, rf, iv, q=SPY_DIV_YIELD), 0.0


def simulate_gmm_bidirectional(
    vm: VolOptionsMarket,
    confirmed_regime: np.ndarray,
    *,
    lag: int = 1,
    cost_mult: float = 1.0,
    bull_delta: float = 1.40,
    caution_spy_weight: float = 0.75,
    crisis_put_budget: float = 0.06,
    max_option_nav_frac: float = 0.55,
) -> tuple[np.ndarray, dict]:
    """三态双向凸性期权引擎严格双桶/三桶零融资现金核算仿真。"""
    n_eval = vm.end_idx - vm.s0 + 1
    nav_arr = np.empty(n_eval, dtype=float)
    nav_arr[0] = 1.0

    cash_usd = INITIAL_CAPITAL_USD
    spy_shares = 0.0
    opt_pos: _OptPos | None = None
    active_mode: int = -1
    dates_py = [ts.date() for ts in vm.dates]

    fee_per_c = SCHWAB_FEE_PER_CONTRACT * cost_mult
    stock_bps = 5.0 * cost_mult
    put_half_pct = DEFAULT_HALF_SPREAD_PCT * cost_mult

    n_switches = 0
    n_trades = 0
    total_fees = 0.0

    def _sell_opt(pos: _OptPos, mid: float, at_exp: bool) -> float:
        nonlocal total_fees, n_trades
        if at_exp:
            slip = 0.0
            fee = 0.0
        elif pos.kind == "CALL":
            slip = leaps_half_spread(mid, cost_mult)
            fee = fee_per_c * pos.qty
        else:
            slip = half_spread(mid, put_half_pct) if cost_mult > 0 else 0.0
            fee = fee_per_c * pos.qty
        proceeds = pos.qty * max(0.0, mid - slip) * 100.0 - fee
        total_fees += fee
        n_trades += 1
        return proceeds

    for d in range(vm.s0 + 1, vm.end_idx + 1):
        cash_usd *= (1.0 + vm.r_shy[d])
        spot = float(vm.spy_close[d])
        spy_px = float(vm.spy_adj[d])
        rf = float(vm.rf_daily_ann[d])
        vix_dec = float(vm.vix[d]) / 100.0
        vix3m_dec = float(vm.vix3m[d]) / 100.0

        # Mark open option
        opt_mid = 0.0
        rem_days = 0
        if opt_pos is not None:
            rem_days = max(0, (opt_pos.expiry_date - dates_py[d]).days)
            opt_mid, _ = _price_opt(opt_pos.kind, spot, opt_pos.strike, rem_days / 365.0, rf, vix_dec, vix3m_dec)

        # Roll / expiry handling
        if opt_pos is not None:
            roll_thresh = 60 if opt_pos.kind == "CALL" else 21
            if d >= opt_pos.expiry_idx or rem_days <= roll_thresh:
                at_exp = (d >= opt_pos.expiry_idx) or (rem_days <= 0)
                cash_usd += _sell_opt(opt_pos, opt_mid, at_exp)
                opt_pos = None
                opt_mid = 0.0

        tgt_reg = int(confirmed_regime[max(0, d - lag)])

        # Regime switch: cleanly liquidate old positions into cash_usd first
        if tgt_reg != active_mode:
            if opt_pos is not None:
                cash_usd += _sell_opt(opt_pos, opt_mid, False)
                opt_pos = None
                opt_mid = 0.0
            if spy_shares > 0:
                proceeds = spy_shares * spy_px * (1.0 - stock_bps / 10_000.0)
                cash_usd += proceeds
                spy_shares = 0.0
                n_trades += 1
            active_mode = tgt_reg
            n_switches += 1

        nav_now = cash_usd + spy_shares * spy_px + (opt_pos.qty * opt_mid * 100.0 if opt_pos is not None else 0.0)

        # Populate target regime if position is missing (after switch or roll)
        if active_mode == REGIME_CALM_BULL and opt_pos is None:
            exp_target = dates_py[d] + timedelta(days=180)
            exp_idx = int(np.searchsorted(vm.dates.values, np.datetime64(exp_target), side="left"))
            exp_date = dates_py[exp_idx] if exp_idx < len(vm.dates) else exp_target
            t_yr = max(30, (exp_date - dates_py[d]).days) / 365.0
            atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
            ks = find_call_strike_by_delta(spot, atm, t_yr, r=rf, q=SPY_DIV_YIELD, target_delta=0.80, strike_step=1.0)
            c_mid, c_delta = _price_opt("CALL", spot, ks, t_yr, rf, vix_dec, vix3m_dec)
            c_ask = c_mid + leaps_half_spread(c_mid, cost_mult)
            cost_c = c_ask * 100.0 + fee_per_c
            if cost_c > 10.0 and c_delta > 0.30:
                q_delta = int(math.floor((bull_delta * nav_now) / (c_delta * spot * 100.0)))
                q_cash = int(math.floor(min(cash_usd, max_option_nav_frac * nav_now) / cost_c))
                qty = min(q_delta, q_cash)
                if qty >= 1:
                    cash_usd -= qty * cost_c
                    total_fees += qty * fee_per_c
                    n_trades += 1
                    opt_pos = _OptPos("CALL", ks, qty, exp_idx, exp_date)
                    opt_mid = c_mid

        elif active_mode == REGIME_CAUTION and spy_shares <= 0.0:
            spend = min(cash_usd, caution_spy_weight * nav_now)
            if spend > 10.0:
                spy_shares = (spend * (1.0 - stock_bps / 10_000.0)) / spy_px
                cash_usd -= spend
                n_trades += 1

        elif active_mode == REGIME_CRISIS and crisis_put_budget > 0.0:
            if opt_pos is None:
                exp_target = dates_py[d] + timedelta(days=60)
                exp_idx = int(np.searchsorted(vm.dates.values, np.datetime64(exp_target), side="left"))
                exp_date = dates_py[exp_idx] if exp_idx < len(vm.dates) else exp_target
                t_yr = max(22, (exp_date - dates_py[d]).days) / 365.0
                atm = term_structure_iv(vix_dec, vix3m_dec, t_yr)
                kp = find_put_strike_by_delta(spot, atm, t_yr, r=rf, q=SPY_DIV_YIELD, target_abs_delta=0.30, strike_step=1.0)
                p_mid, _ = _price_opt("PUT", spot, kp, t_yr, rf, vix_dec, vix3m_dec)
                p_ask = p_mid + (half_spread(p_mid, put_half_pct) if cost_mult > 0 else 0.0)
                cost_p = p_ask * 100.0 + fee_per_c
                if cost_p > 5.0:
                    qty = int(math.floor(min(cash_usd, crisis_put_budget * nav_now) / cost_p))
                    if qty >= 1:
                        cash_usd -= qty * cost_p
                        total_fees += qty * fee_per_c
                        n_trades += 1
                        opt_pos = _OptPos("PUT", kp, qty, exp_idx, exp_date)
                        opt_mid = p_mid
            else:
                # Monetize crisis put spikes when value >= 2x target budget
                cur_val = opt_pos.qty * opt_mid * 100.0
                if cur_val >= 2.0 * crisis_put_budget * nav_now and opt_pos.qty >= 2:
                    target_q = max(1, int(math.floor((crisis_put_budget * nav_now) / max(opt_mid * 100.0, 1.0))))
                    sell_q = opt_pos.qty - target_q
                    if sell_q >= 1:
                        slip = half_spread(opt_mid, put_half_pct) if cost_mult > 0 else 0.0
                        fee = sell_q * fee_per_c
                        cash_usd += sell_q * max(0.0, opt_mid - slip) * 100.0 - fee
                        total_fees += fee
                        opt_pos.qty -= sell_q
                        n_trades += 1

        nav_end = max(1.0, cash_usd + spy_shares * spy_px + (opt_pos.qty * opt_mid * 100.0 if opt_pos is not None else 0.0))
        nav_arr[d - vm.s0] = nav_end / INITIAL_CAPITAL_USD

    meta = {"n_switches": n_switches, "n_trades": n_trades, "total_fees_usd": float(total_fees)}
    return nav_arr, meta


def block_permutation_test(vm: VolOptionsMarket, confirmed_regime: np.ndarray, real_sharpe: float, block_size: int = 20) -> dict:
    rng = np.random.default_rng(SEED)
    seg = confirmed_regime[vm.s0: vm.end_idx + 1]
    blocks = [seg[i: i + block_size] for i in range(0, len(seg), block_size)]
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        order = rng.permutation(len(blocks))
        shuf = np.concatenate([blocks[i] for i in order])
        perm_r = confirmed_regime.copy()
        perm_r[vm.s0: vm.end_idx + 1] = shuf[: len(seg)]
        nav, _ = simulate_gmm_bidirectional(vm, perm_r, lag=1, cost_mult=1.0)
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
    raw_gmm, _probs, refit_logs = fit_predict_causal_gmm_regimes(vm, seed=SEED, ema_alpha=0.50)
    conf_gmm = apply_persistence_filter(raw_gmm, confirm_days=5)
    conf_rule = apply_persistence_filter(rule_based_vol_regime(vm), confirm_days=5)

    nav_main, meta_main = simulate_gmm_bidirectional(vm, conf_gmm, lag=1, cost_mult=1.0)
    nav_lag2, _ = simulate_gmm_bidirectional(vm, conf_gmm, lag=2, cost_mult=1.0)
    nav_spy = run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, 5.0)
    nav_qqq = run_buy_hold_ret(vm.r_qqq, vm.s0, vm.end_idx, 5.0)
    nav_6040 = run_60_40_vol(vm, 5.0)

    ev_r = conf_gmm[vm.s0: vm.end_idx + 1]
    regime_dist = {
        "calm_bull_pct": float(np.mean(ev_r == REGIME_CALM_BULL)),
        "caution_pct": float(np.mean(ev_r == REGIME_CAUTION)),
        "crisis_pct": float(np.mean(ev_r == REGIME_CRISIS)),
    }

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "simulation_disclaimer": "参数化波动率曲面仿真（真实 CBOE VIX/VIX3M/VVIX + 期限插值 + 偏度 + SPY 股息 q=1.6% + LEAPS 1.5%/Put 4% 滑点 + $0.65 手续费，非 OPRA 逐笔实盘链）",
        "n_gmm_refits": len(refit_logs),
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
        nav_c = nav_main if cmult == 1.0 else simulate_gmm_bidirectional(vm, conf_gmm, lag=1, cost_mult=cmult)[0]
        res["cost_main"][key] = stats(nav_c)
        res["cost_spy"][key] = stats(run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, spy_bps))

    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_6040}, vm.dates, vm.s0
    )

    obs: dict = {}
    obs["危机期仅100% SHY(不买看跌期权)"] = stats(
        simulate_gmm_bidirectional(vm, conf_gmm, lag=1, cost_mult=1.0, crisis_put_budget=0.0)[0]
    )
    obs["全规则三态替代GMM(对照GMM聚类价值)"] = stats(
        simulate_gmm_bidirectional(vm, conf_rule, lag=1, cost_mult=1.0)[0]
    )
    obs["平静期更高LEAPS目标(1.60x)"] = stats(
        simulate_gmm_bidirectional(vm, conf_gmm, lag=1, cost_mult=1.0, bull_delta=1.60)[0]
    )
    res["observations"] = obs

    res["permutation"] = block_permutation_test(vm, conf_gmm, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    tm, rd = res["trade_meta"], res["regime_dist"]
    L = [
        "# H33 在线因果 GMM 波动率曲面体制识别驱动的双向凸性期权引擎：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H33_gmm_bidirectional_convexity_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"> **仿真口径声明**：{res['simulation_disclaimer']}。",
        f"> 因果 GMM 半年重训 {res['n_gmm_refits']} 次；5日持久化体制占比：平静牛市 {rd['calm_bull_pct']:.1%} / 震荡过渡 {rd['caution_pct']:.1%} / 危机恐慌 {rd['crisis_pct']:.1%}；"
        f"总体制切换 {tm['n_switches']} 次，总交易 {tm['n_trades']} 次（0 融资）。",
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
        f"| H33 在线因果 GMM 双向凸性期权引擎 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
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
    rows = [("main", "主结果。在线因果GMM波动率曲面体制识别(5日确认)驱动双向凸性期权引擎(LEAPS看涨/现货/危机长看跌,0融资)", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H33_report.md"])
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
        "- 代码位置：`quant_system/backtest/options_gmm_convexity_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.options_gmm_convexity_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7962 → 7966。\n"
        "- 结果文件：`docs/research/H33_report.md`、`.runtime/quant_system/backtest/h33_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H33（在线因果 GMM 双向凸性" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H33（在线因果 GMM 双向凸性期权引擎）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H33_report.md`。本批剩余预算 2。\n"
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
    print(f"H33 判定：{'六条全部通过（仿真）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    tm = res["trade_meta"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} switches={tm['n_switches']} trades={tm['n_trades']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
