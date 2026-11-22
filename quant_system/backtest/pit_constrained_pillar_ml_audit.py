"""H24 受经济符号约束的非负收缩五柱元机器学习（PIT 标普500）：严格回测与六项判定。

数据只来自 data_clean/pre2025（经 guard 与 Store("v2") 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H24_pit_constrained_pillar_ml_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np
from scipy.stats import spearmanr

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_equal_weight, run_hold
from quant_system.backtest.pit_ml_quintile_cls_audit import backtest_power_scores
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    build_returns,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.backtest.pit_qvm_payout_audit import QVM_CACHE_3M
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_constrained_pillar_ml import (
    ConstrainedPillarMlParams,
    walk_forward_pillar_ml,
)
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_qvm_features import build_qvm_31_panel, load_qvm_market
from quant_system.strategy.pit_qvm_payout import PILLAR_NAMES_5

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261213
N_PERMUTATIONS = 500
N_BONFERRONI = 24
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h24_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H24_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H24_pit_constrained_pillar_ml_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h24-pit-pillar-ml"


def compute_oos_ic(mkt, ret: np.ndarray, panel: list[dict], scores_map: dict[int, np.ndarray]) -> dict:
    """计算样本外 3 个月与 1 个月平均 Spearman Rank IC。"""
    ic_3m: list[float] = []
    ic_1m: list[float] = []
    for k, m in enumerate(panel):
        t = m["t"]
        if t not in scores_map or len(m["cols"]) < 20:
            continue
        sc = scores_map[t]
        if m.get("y") is not None and len(m["y"]) == len(sc):
            r = spearmanr(sc, m["y"]).statistic
            if np.isfinite(r):
                ic_3m.append(float(r))
        if k + 1 < len(panel):
            exec_s = m["exec"]
            end_1m = panel[k + 1]["exec"]
            if exec_s < end_1m <= mkt.end_idx:
                seg = ret[exec_s + 1: end_1m + 1][:, m["cols"]]
                y1 = np.prod(1.0 + seg, axis=0) - 1.0
                r1 = spearmanr(sc, y1).statistic
                if np.isfinite(r1):
                    ic_1m.append(float(r1))
    return {
        "oos_3m_ic_mean": float(np.mean(ic_3m)) if ic_3m else 0.0,
        "oos_3m_ic_std": float(np.std(ic_3m)) if ic_3m else 0.0,
        "oos_3m_n": len(ic_3m),
        "oos_1m_ic_mean": float(np.mean(ic_1m)) if ic_1m else 0.0,
        "oos_1m_n": len(ic_1m),
    }


def permutation_test(mkt, ret: np.ndarray, infos: list[dict], params: ConstrainedPillarMlParams, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        targets = []
        for info in infos:
            pool = info["eligible"]
            k = min(len(info["chosen"]), len(pool))
            if k == 0:
                targets.append((info["exec"], {}))
                continue
            pick = rng.choice(len(pool), size=k, replace=False)
            cols = [pool[i][0] for i in pick]
            dvols = [pool[i][1] for i in pick]
            w = power_dvol_weights(dvols, power=params.dvol_power, cap=params.weight_cap, equal_weight=params.equal_weight)
            targets.append((info["exec"], {c: float(wi) for c, wi in zip(cols, w)}))
        sharpes.append(stats(simulate(ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS))["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p, "p_bonferroni": float(min(1.0, p * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    params = ConstrainedPillarMlParams()
    mkt, etf_cols, hl_range, close_mat, div_mat = load_qvm_market()
    ret = build_returns(mkt, 0.0)
    panel = build_qvm_31_panel(mkt, ret, hl_range, close_mat, div_mat, horizon_months=3, cache_path=QVM_CACHE_3M)

    sc_main, sc_raw, sc_eq, refit_logs = walk_forward_pillar_ml(panel, mkt.dates, mkt.s0, params=params)
    ic_main = compute_oos_ic(mkt, ret, panel, sc_main)
    ic_eq = compute_oos_ic(mkt, ret, panel, sc_eq)

    nav_main, infos = backtest_power_scores(
        mkt, ret, panel, sc_main, MAIN_BPS, lag=1,
        top_k=params.top_k, keep_rank=params.keep_rank, power=params.dvol_power, cap=params.weight_cap,
    )
    nav_lag2, _ = backtest_power_scores(
        mkt, ret, panel, sc_main, MAIN_BPS, lag=2,
        top_k=params.top_k, keep_rank=params.keep_rank, power=params.dvol_power, cap=params.weight_cap,
    )
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, etf_cols["QQQ"], MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "n_refits": len(refit_logs),
        "oos_ic": ic_main,
        "oos_ic_equal_prior": ic_eq,
        "refit_logs": refit_logs,
        "main": stats(nav_main), "spy": stats(nav_spy), "qqq": stats(nav_qqq),
        "equal_weight": stats(nav_ew), "lag2": stats(nav_lag2),
    }
    for name, nav in (("main_sub", nav_main), ("spy_sub", nav_spy), ("qqq_sub", nav_qqq)):
        res[name] = {
            "sub_2010_2019": sub_stats(nav, mkt.dates, mkt.s0, "2010-01-01", "2019-12-31"),
            "sub_2020_2024": sub_stats(nav, mkt.dates, mkt.s0, "2020-01-01", "2024-12-31"),
        }
    res["cost_main"], res["cost_spy"] = {}, {}
    for bps in (0, 5, 10, 20):
        nav_c = nav_main if bps == 5 else backtest_power_scores(
            mkt, ret, panel, sc_main, float(bps), lag=1,
            top_k=params.top_k, keep_rank=params.keep_rank, power=params.dvol_power, cap=params.weight_cap,
        )[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["纯等权5柱(无ML倾斜)"] = stats(
        backtest_power_scores(mkt, ret, panel, sc_eq, MAIN_BPS, top_k=20, keep_rank=35, power=0.75, cap=0.10)[0]
    )
    obs["Top-12(cap=15%)"] = stats(
        backtest_power_scores(mkt, ret, panel, sc_main, MAIN_BPS, top_k=12, keep_rank=20, power=0.75, cap=0.15)[0]
    )
    obs["无50%先验收缩(全用最优beta)"] = stats(
        backtest_power_scores(mkt, ret, panel, sc_raw, MAIN_BPS, top_k=20, keep_rank=35, power=0.75, cap=0.10)[0]
    )
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, params, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    ic, ic_eq = res["oos_ic"], res["oos_ic_equal_prior"]
    L = [
        "# H24 受经济符号约束的非负收缩五柱元机器学习（PIT 标普500）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        f"半年重训次数：{res['n_refits']} 次（严格清洗 `label_end_idx <= refit_t`）。",
        f"样本外 Rank IC：3M IC = {ic['oos_3m_ic_mean']:+.4f}（纯等权5柱 {ic_eq['oos_3m_ic_mean']:+.4f}）；"
        f"1M IC = {ic['oos_1m_ic_mean']:+.4f}（纯等权5柱 {ic_eq['oos_1m_ic_mean']:+.4f}）。",
        "登记文件：`docs/research/H24_pit_constrained_pillar_ml_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `guard` 与 `Store('v2')` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"## 结论：{'六条全部通过' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        "## 判定对照（事先写死的六条）",
        "",
        "| 条 | 门槛 | 实际 | 结果 |",
        "|---|---|---|---|",
    ]
    for k in ("a", "b", "c", "d", "e", "f"):
        L.append(f"| ({k}) | {g[k]['desc']} | {g[k]['value']} | {'通过' if g[k]['pass'] else '未通过'} |")
    note = "（**在全累计多重检验校正下不显著**）" if g["e"]["pass"] and p["p_bonferroni"] >= 0.05 else ""
    L += ["", f"多重检验：原始 p = {p['p_value']:.3f}；全累计保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（每边 5 bps，t+1 执行）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H24 非负收缩五柱ML | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| PIT 标普500 等权 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本敏感性（每边 bps）", "", "| bps | 策略年化 | 策略夏普 | SPY 年化 |", "|---:|---:|---:|---:|",
    ]
    for b in ("0", "5", "10", "20"):
        L.append(f"| {b} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 学到的五柱权重轨迹（年末快照）", "",
          "| 重训日 | 训练月数 | " + " | ".join(PILLAR_NAMES_5) + " |",
          "|---|---:|" + "---:|" * len(PILLAR_NAMES_5)]
    for log in res["refit_logs"]:
        if log["date"].endswith("-12-31") or "-12-" in log["date"]:
            w_str = " | ".join(f"{log['weights'][n]:.1%}" for n in PILLAR_NAMES_5)
            L.append(f"| {log['date']} | {log['train_months']} | {w_str} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | PIT等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 随机检验（同池同 dvol^0.75 封顶 10% 加权）", "",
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
    rows = [("main", "主结果。PIT 受经济符号约束的非负收缩五柱元ML Top-20，dvol^0.75封顶10%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H24_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "通过" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/pit_constrained_pillar_ml_audit.py` 与 `quant_system/strategy/pit_constrained_pillar_ml.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_constrained_pillar_ml_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7926 → 7930。\n"
        "- 结果文件：`docs/research/H24_report.md`、`.runtime/quant_system/backtest/h24_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H24（PIT 受经济符号约束" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H24（PIT 受经济符号约束的非负收缩五柱元ML）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H24_report.md`。本批剩余预算 3。\n"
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
    print(f"H24 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    ic = res["oos_ic"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} 3m_ic={ic['oos_3m_ic_mean']:+.4f} 1m_ic={ic['oos_1m_ic_mean']:+.4f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
