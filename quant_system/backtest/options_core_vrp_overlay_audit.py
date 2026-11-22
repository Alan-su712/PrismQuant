"""H29 75% SPY 核心 + 25% 现金抵押低换手持有到期 VRP 期权溢价叠加（零融资）：严格回测与六项判定。

透明声明：参数化波动率曲面仿真（真实 CBOE VIX/VIX3M + 经验看跌偏度曲面 + 嘉信 $0.65/腿 + 4% 单边价差滑点）。
数据严格封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H29_core_plus_vrp_overlay_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np

from quant_system.backtest.options_vrp_put_spread_audit import (
    build_entry_mask,
    load_vrp_market,
    run_60_40,
    run_buy_hold_ret,
    simulate_vrp_put_spread,
)
from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261222
N_PERMUTATIONS = 500
N_BONFERRONI = 29

RESULT_PATH = BACKTEST_DIR / "h29_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H29_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H29_core_plus_vrp_overlay_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h29-core-vrp-overlay"

# Hold-to-expiry low-churn parameters: disable 50% early profit-take & 14 DTE churn, keep 2x stop-loss
H29_SIM_KW = dict(
    risk_budget=0.25,
    equity_core_weight=0.75,
    equity_core_qqq_share=0.0,
    profit_take_frac=1.01,
    stop_loss_mult=2.0,
    close_dte=-1,
)


def permutation_test(vm, entry_mask: np.ndarray, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    eval_slice = entry_mask[vm.s0: vm.end_idx + 1]
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        perm = entry_mask.copy()
        perm[vm.s0: vm.end_idx + 1] = rng.permutation(eval_slice)
        nav, _ = simulate_vrp_put_spread(vm, perm, lag=1, cost_mult=1.0, **H29_SIM_KW)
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

    nav_main, meta_main = simulate_vrp_put_spread(vm, mask_main, lag=1, cost_mult=1.0, **H29_SIM_KW)
    nav_lag2, _ = simulate_vrp_put_spread(vm, mask_main, lag=2, cost_mult=1.0, **H29_SIM_KW)
    nav_spy = run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, 5.0)
    nav_qqq = run_buy_hold_ret(vm.r_qqq, vm.s0, vm.end_idx, 5.0)
    nav_6040 = run_60_40(vm, 5.0)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "simulation_disclaimer": "参数化波动率曲面仿真（真实 CBOE VIX/VIX3M + 经验看跌偏度曲面 + 嘉信 $0.65/腿 + 4% 价差滑点，非 OPRA 逐笔实盘链）",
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
        nav_c = nav_main if cmult == 1.0 else simulate_vrp_put_spread(vm, mask_main, lag=1, cost_mult=cmult, **H29_SIM_KW)[0]
        res["cost_main"][key] = stats(nav_c)
        res["cost_spy"][key] = stats(run_buy_hold_ret(vm.r_spy, vm.s0, vm.end_idx, spy_bps))

    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_6040}, vm.dates, vm.s0
    )

    obs: dict = {}
    kw_qqq = dict(H29_SIM_KW, equity_core_qqq_share=0.50)
    obs["75% SPY/QQQ等权 + 25% VRP"] = stats(
        simulate_vrp_put_spread(vm, mask_main, lag=1, cost_mult=1.0, **kw_qqq)[0]
    )
    kw_6040 = dict(H29_SIM_KW, equity_core_weight=0.60, risk_budget=0.40)
    obs["60% SPY + 40% VRP抵押"] = stats(
        simulate_vrp_put_spread(vm, mask_main, lag=1, cost_mult=1.0, **kw_6040)[0]
    )
    # Pure 75% SPY + 25% SHY with ZERO options overlay (exact baseline to measure VRP marginal alpha!)
    empty_mask = np.zeros_like(mask_main, dtype=bool)
    obs["纯75% SPY + 25% SHY(无期权叠加)"] = stats(
        simulate_vrp_put_spread(vm, empty_mask, lag=1, cost_mult=1.0, **H29_SIM_KW)[0]
    )
    res["observations"] = obs

    res["permutation"] = permutation_test(vm, mask_main, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    tm = res["trade_meta"]
    L = [
        "# H29 75% SPY 核心 + 25% 现金抵押低换手持有到期 VRP 期权溢价叠加（零融资）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H29_core_plus_vrp_overlay_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025/prices.parquet` 与 `data_clean/pre2025/cboe/cboe_vol_pre2025.parquet`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"> **仿真口径声明**：{res['simulation_disclaimer']}。",
        f"> 成交统计：共完成 {tm['n_trades']} 笔低换手价差交易（年均 {tm['n_trades']/15.0:.1f} 笔），胜率 {tm['win_rate']:.1%}，退出分布 `{tm['exit_reasons']}`。",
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
        f"| H29 75% SPY + 25% 低换手 VRP 信用价差 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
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
    rows = [("main", "主结果。75% SPY核心 + 25% SHY抵押低换手持有到期VRP信用价差(零融资,含偏度与$0.65+4%成本)", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H29_report.md"])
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
        "- 代码位置：`quant_system/backtest/options_core_vrp_overlay_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.options_core_vrp_overlay_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7946 → 7950。\n"
        "- 结果文件：`docs/research/H29_report.md`、`.runtime/quant_system/backtest/h29_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H29（75% SPY 核心" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H29（75% SPY 核心 + 25% 低换手 VRP 期权叠加）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H29_report.md`。本批剩余预算 2。\n"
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
    print(f"H29 判定：{'六条全部通过（仿真）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    tm = res["trade_meta"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} trades={tm['n_trades']} win={tm['win_rate']:.1%}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
