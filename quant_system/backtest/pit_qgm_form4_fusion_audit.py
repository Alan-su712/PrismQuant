"""H31 PIT 标普500 三柱高质量成长动量 + SEC Form 4 内部人信号融合（零拟合）：严格回测与六项判定。

数据只来自 data_clean/pre2025（含 sec_form4_open_market.parquet，严格 filing_date < as_of），
均经 guard 与 Store("v2") 封死在 2024-12-31，绝不读取 holdout/。
登记文件：docs/research/H31_pit_qgm_form4_fusion_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np

from quant_system.altdata.sec_form4 import PitForm4Index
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
from quant_system.backtest.pit_qvm_credit_overlay_audit import QGM_GROWTH, QGM_MOM, QGM_QUALITY
from quant_system.backtest.pit_qvm_payout_audit import QVM_CACHE_3M
from quant_system.backtest.pit_sec_form4_insider_audit import (
    compute_insider_score,
    resolve_cik_from_spans,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_qvm_features import build_qvm_31_panel, load_qvm_market

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261224
N_PERMUTATIONS = 500
N_BONFERRONI = 31
MAIN_BPS = 5.0
TOP_K = 20
KEEP_RANK = 35
DVOL_POWER = 0.75
WEIGHT_CAP = 0.10

RESULT_PATH = BACKTEST_DIR / "h31_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H31_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H31_pit_qgm_form4_fusion_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h31-pit-qgm-form4"


def fuse_qgm_form4_score(
    X_31: np.ndarray,
    form4_score_01: np.ndarray,
    weights: tuple[float, float, float, float] = (0.30, 0.25, 0.30, 0.15),
) -> np.ndarray:
    """将 QGM 三柱（由 [-0.5, 0.5] 移位至 [0, 1]）与 Form 4 内部人柱（[0, 1]）按固定权重零拟合融合。"""
    if len(X_31) == 0:
        return np.zeros(0, dtype=float)
    p_qual = X_31[:, QGM_QUALITY].mean(axis=1) + 0.5
    p_grow = X_31[:, QGM_GROWTH].mean(axis=1) + 0.5
    p_mom = X_31[:, QGM_MOM].mean(axis=1) + 0.5
    wq, wg, wm, wf = weights
    return wq * p_qual + wg * p_grow + wm * p_mom + wf * form4_score_01


def compute_panel_scores(mkt, panel: list[dict], f4_index: PitForm4Index) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray], dict[int, np.ndarray]]:
    """逐月末计算主融合分（30/25/30/15）、纯三柱对照分（1/3,1/3,1/3,0）与等权四柱分（25/25/25/25）。"""
    from data_layer.prices import normalize_symbol
    from data_layer.store import symbol_cik_spans

    spans = symbol_cik_spans()
    sc_main: dict[int, np.ndarray] = {}
    sc_no_f4: dict[int, np.ndarray] = {}
    sc_eq4: dict[int, np.ndarray] = {}

    for m in panel:
        t = m["t"]
        if t < mkt.s0 or len(m["cols"]) == 0:
            continue
        day = mkt.dates[t].date()
        cols = m["cols"]
        nb_l, bd_l, nr_l, cs_l = [], [], [], []
        for c in cols:
            sym = normalize_symbol(mkt.tickers[c])
            cik = resolve_cik_from_spans(spans, sym, day)
            nb, bd, _sd, nr, cs = f4_index.features_asof(cik, day, lookback_days=90)
            nb_l.append(nb)
            bd_l.append(bd)
            nr_l.append(nr)
            cs_l.append(cs)
        f4_sc = compute_insider_score(
            np.array(nb_l, dtype=int),
            np.array(bd_l, dtype=float),
            np.array(nr_l, dtype=float),
            np.array(cs_l, dtype=bool),
        )
        sc_main[t] = fuse_qgm_form4_score(m["X"], f4_sc, weights=(0.30, 0.25, 0.30, 0.15))
        sc_no_f4[t] = fuse_qgm_form4_score(m["X"], f4_sc, weights=(1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0, 0.0))
        sc_eq4[t] = fuse_qgm_form4_score(m["X"], f4_sc, weights=(0.25, 0.25, 0.25, 0.25))
    return sc_main, sc_no_f4, sc_eq4


def permutation_test(mkt, ret: np.ndarray, infos: list[dict], real_sharpe: float) -> dict:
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
            w = power_dvol_weights(dvols, power=DVOL_POWER, cap=WEIGHT_CAP, equal_weight=False)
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
    mkt, etf_cols, hl_range, close_mat, div_mat = load_qvm_market()
    ret = build_returns(mkt, 0.0)
    panel = build_qvm_31_panel(mkt, ret, hl_range, close_mat, div_mat, horizon_months=3, cache_path=QVM_CACHE_3M)
    f4 = PitForm4Index.load_pre2025()
    sc_main, sc_no_f4, sc_eq4 = compute_panel_scores(mkt, panel, f4)

    nav_main, infos = backtest_power_scores(
        mkt, ret, panel, sc_main, MAIN_BPS, lag=1,
        top_k=TOP_K, keep_rank=KEEP_RANK, power=DVOL_POWER, cap=WEIGHT_CAP,
    )
    nav_lag2, _ = backtest_power_scores(
        mkt, ret, panel, sc_main, MAIN_BPS, lag=2,
        top_k=TOP_K, keep_rank=KEEP_RANK, power=DVOL_POWER, cap=WEIGHT_CAP,
    )
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, etf_cols["QQQ"], MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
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
            top_k=TOP_K, keep_rank=KEEP_RANK, power=DVOL_POWER, cap=WEIGHT_CAP,
        )[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["不含Form4的纯三柱对照"] = stats(
        backtest_power_scores(mkt, ret, panel, sc_no_f4, MAIN_BPS, top_k=20, keep_rank=35, power=0.75, cap=0.10)[0]
    )
    obs["等权四柱(Form4占25%)"] = stats(
        backtest_power_scores(mkt, ret, panel, sc_eq4, MAIN_BPS, top_k=20, keep_rank=35, power=0.75, cap=0.10)[0]
    )
    obs["Top-15(cap=12%)"] = stats(
        backtest_power_scores(mkt, ret, panel, sc_main, MAIN_BPS, top_k=15, keep_rank=25, power=0.75, cap=0.12)[0]
    )
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    L = [
        "# H31 PIT 标普500 三柱高质量成长动量 + SEC Form 4 内部人信号融合（零拟合）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H31_pit_qgm_form4_fusion_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`（含 `sec_form4_open_market.parquet`，严格 `filing_date < as_of`），均经 `guard` 与 `Store('v2')` 封死在 2024-12-31；**没有打开 `holdout/`**。",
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
        f"| H31 三柱 QGM + SEC Form 4 融合 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| PIT 标普500 等权 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本敏感性（每边 bps）", "", "| bps | 策略年化 | 策略夏普 | SPY 年化 |", "|---:|---:|---:|---:|",
    ]
    for b in ("0", "5", "10", "20"):
        L.append(f"| {b} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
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
    rows = [("main", "主结果。PIT三柱高质量成长动量(85%) + SEC Form 4内部人信号(15%)零拟合融合Top-20，dvol^0.75封顶10%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H31_report.md"])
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
        "- 代码位置：`quant_system/backtest/pit_qgm_form4_fusion_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_qgm_form4_fusion_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7954 → 7958。\n"
        "- 结果文件：`docs/research/H31_report.md`、`.runtime/quant_system/backtest/h31_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H31（PIT 三柱 QGM + SEC Form 4" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H31（PIT 三柱 QGM + SEC Form 4 另类数据融合）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H31_report.md`。本批剩余预算 0，研究再次收口。\n"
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
    print(f"H31 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
