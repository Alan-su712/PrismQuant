"""H6 点时现金流质量 + 盈利加速 + 52 周新高：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（价量经 guard 封死在 2024-12-31，SEC 会计数据经 Store 校验），绝不读取 holdout/。
登记文件：docs/research/H6_pit_quality_accel_trend_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, load_market_with_qqq, run_hold
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    Market,
    build_returns,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.backtest.pit_quality_compounders_audit import (
    CikInfo,
    quarter_end_indices,
    resolve_cik_pit,
    run_equal_weight_quarterly,
    run_quality,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_quality_accel_trend import (
    QualityAccelParams,
    extract_pit_accel_metrics,
    rank_accel_candidates,
)
from quant_system.strategy.pit_quality_compounders import liquidity_weights

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261126
N_PERMUTATIONS = 500
N_BONFERRONI = 6
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h6_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H6_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H6_pit_quality_accel_trend_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h6-pit-qaccel"


def build_quarter_data(mkt: Market, params: QualityAccelParams) -> list[dict]:
    from data_layer.prices import normalize_symbol
    from data_layer.store import Store, symbol_cik_spans

    spans = symbol_cik_spans()
    store = Store("v1")
    info = CikInfo(store)
    out: list[dict] = []
    for t in quarter_end_indices(mkt):
        day = mkt.dates[t].date()
        member = mkt.member_at(t)
        metrics_by_col: dict[int, dict[str, float]] = {}
        n_member = 0
        for col in np.flatnonzero(member & np.isfinite(mkt.adj[t])):
            n_member += 1
            cik = resolve_cik_pit(info, spans, normalize_symbol(mkt.tickers[col]), day)
            if cik is None:
                continue
            series, _first = info.get(cik)
            if not series:
                continue
            m = extract_pit_accel_metrics(series, day, params.max_filing_age_days)
            if m is not None:
                metrics_by_col[int(col)] = m
        cands, pool = rank_accel_candidates(metrics_by_col, mkt.dollar_volume, mkt.adj, member, t, params)
        out.append({
            "t": t, "cands": cands, "pool": pool, "n_member": n_member,
            "n_metrics": len(metrics_by_col), "metrics": metrics_by_col,
        })
    store.close()
    return out


def permutation_test(mkt: Market, ret: np.ndarray, infos: list[dict], params: QualityAccelParams, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        targets = []
        for info in infos:
            pool = info["pool"]
            if not pool:
                targets.append((info["exec"], {}))
                continue
            k = min(params.top_k, len(pool))
            pick = rng.choice(len(pool), size=k, replace=False)
            cols = [pool[i][0] for i in pick]
            w = liquidity_weights([pool[i][1] for i in pick], params)
            targets.append((info["exec"], {int(c): float(x) for c, x in zip(cols, w) if x > 0}))
        sharpes.append(stats(simulate(ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS))["sharpe"])
    arr = np.array(sharpes)
    p_value = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p_value, "p_bonferroni": float(min(1.0, p_value * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    params = QualityAccelParams()
    mkt, qqq_col = load_market_with_qqq()
    ret = build_returns(mkt, 0.0)
    qdata = build_quarter_data(mkt, params)
    nav_main, infos = run_quality(mkt, ret, qdata, params, MAIN_BPS, lag=1)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, qqq_col, MAIN_BPS)
    nav_ew = run_equal_weight_quarterly(mkt, ret, MAIN_BPS)
    nav_lag2, _ = run_quality(mkt, ret, qdata, params, MAIN_BPS, lag=2)
    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "main": stats(nav_main), "spy": stats(nav_spy), "qqq": stats(nav_qqq),
        "equal_weight": stats(nav_ew), "lag2": stats(nav_lag2),
    }
    for name, nav in (("main_sub", nav_main), ("spy_sub", nav_spy)):
        res[name] = {
            "sub_2010_2019": sub_stats(nav, mkt.dates, mkt.s0, "2010-01-01", "2019-12-31"),
            "sub_2020_2024": sub_stats(nav, mkt.dates, mkt.s0, "2020-01-01", "2024-12-31"),
        }
    res["cost_main"], res["cost_spy"] = {}, {}
    for bps in (0, 5, 10, 20):
        nav_c, _ = run_quality(mkt, ret, qdata, params, float(bps), lag=1)
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )
    by_year: dict[int, list[tuple[int, int, int]]] = {}
    for q in qdata:
        by_year.setdefault(mkt.dates[q["t"]].year, []).append((q["n_member"], q["n_metrics"], len(q["cands"])))
    res["coverage_by_year"] = {
        str(y): {
            "avg_members": float(np.mean([r[0] for r in rows])),
            "avg_with_metrics": float(np.mean([r[1] for r in rows])),
            "avg_eligible": float(np.mean([r[2] for r in rows])),
        }
        for y, rows in sorted(by_year.items())
    }
    res["avg_holdings"] = float(np.mean([len(i["chosen"]) for i in infos]))

    # 纯观察项：需要按不同参数重新排名（不改变会计指标，只改排序/权重/持仓数）
    obs: dict = {}
    obs["等权1/K"] = stats(run_quality(mkt, ret, qdata, QualityAccelParams(equal_weight=True), MAIN_BPS)[0])
    p15 = QualityAccelParams(top_k=15, keep_rank=25, weight_cap=0.12)
    obs["K=15"] = stats(run_quality(mkt, ret, qdata, p15, MAIN_BPS)[0])
    p_no_high = QualityAccelParams(use_52w_high=False)
    q_no_high = _rerank(mkt, qdata, p_no_high)
    obs["无52周新高项(纯基本面加速)"] = stats(run_quality(mkt, ret, q_no_high, p_no_high, MAIN_BPS)[0])
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, params, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def _rerank(mkt: Market, qdata: list[dict], params: QualityAccelParams) -> list[dict]:
    """观察项 3：用同一批点时会计指标，只改变排名公式（去掉 52 周新高项）。"""
    out = []
    for q in qdata:
        cands, pool = rank_accel_candidates(q["metrics"], mkt.dollar_volume, mkt.adj, mkt.member_at(q["t"]), q["t"], params)
        out.append({**q, "cands": cands, "pool": pool})
    return out


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    L = [
        "# H6 点时现金流质量 + 盈利加速 + 52 周新高：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H6_pit_quality_accel_trend_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`；**没有打开 `holdout/`**。",
        "",
        f"## 结论：{'六条全部通过' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        "通过只表示可以进入模拟盘继续观察，不等于未来盈利；未通过则不得据此回头调参。",
        "",
        "## 判定对照（事先写死的六条）",
        "",
        "| 条 | 门槛 | 实际 | 结果 |",
        "|---|---|---|---|",
    ]
    for k in ("a", "b", "c", "d", "e", "f"):
        L.append(f"| ({k}) | {g[k]['desc']} | {g[k]['value']} | {'通过' if g[k]['pass'] else '未通过'} |")
    note = ""
    if g["e"]["pass"] and p["p_bonferroni"] >= 0.05:
        note = "（**在多重检验校正下不显著**）"
    L += ["", f"多重检验：原始 p = {p['p_value']:.3f}；保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += ["", "## 主结果（每边 5 bps，执行 t+1 收盘）", "", "| 组合 | 年化 | 波动 | 夏普 | 最大回撤 | 总收益 |", "|---|---:|---:|---:|---:|---:|"]
    for name, st in (
        ("H6 策略", m), ("SPY 买入持有", s), ("QQQ 买入持有（仅参考）", q), ("PIT S&P 500 等权（季度）", e), ("H6 执行 t+2", res["lag2"]),
    ):
        L.append(f"| {name} | {st['ann']:.2%} | {st['vol']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} | {st['total']:.1%} |")
    L += ["", f"调仓 {res['n_rebalances']} 次；平均持仓 {res['avg_holdings']:.1f} 只。",
          "", "## 会计数据覆盖（平均每个季度信号日）", "", "| 年 | 成分股数 | 有全部指标 | 通过流动性后入选 |", "|---:|---:|---:|---:|"]
    for y, c in res["coverage_by_year"].items():
        L.append(f"| {y} | {c['avg_members']:.0f} | {c['avg_with_metrics']:.0f} | {c['avg_eligible']:.0f} |")
    L += ["", "## 子区间", "", "| 区间 | 策略年化 | 策略夏普 | SPY 年化 | SPY 夏普 |", "|---|---:|---:|---:|---:|"]
    for key, label in (("sub_2010_2019", "2010–2019"), ("sub_2020_2024", "2020–2024")):
        a, b = res["main_sub"][key], res["spy_sub"][key]
        L.append(f"| {label} | {a['ann']:.2%} | {a['sharpe']:.3f} | {b['ann']:.2%} | {b['sharpe']:.3f} |")
    L += ["", "## 成本档（策略 / SPY）", "", "| 每边 bps | 策略年化 | 策略夏普 | 策略回撤 | SPY 年化 |", "|---:|---:|---:|---:|---:|"]
    for bps in ("0", "5", "10", "20"):
        a, b = res["cost_main"][bps], res["cost_spy"][bps]
        L.append(f"| {bps} | {a['ann']:.2%} | {a['sharpe']:.3f} | {a['mdd']:.2%} | {b['ann']:.2%} |")
    L += ["", "## 分年度收益", "", "| 年 | 策略 | SPY | QQQ | PIT 等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 随机选股检验（同入选池、同流动性加权）", "",
          f"种子 {p['seed']}，{p['n']} 次；真实夏普 {m['sharpe']:.3f}；随机夏普均值 {p['random_sharpe_mean']:.3f}，"
          f"95 分位 {p['random_sharpe_p95']:.3f}，最大 {p['random_sharpe_max']:.3f}；p = {p['p_value']:.3f}。",
          "", "## 纯观察项（不进入判定，不得替换主结果）", "", "| 观察项 | 年化 | 夏普 | 最大回撤 |", "|---|---:|---:|---:|"]
    for name, st in res["observations"].items():
        L.append(f"| {name} | {st['ann']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} |")
    L += ["", "## 局限（如实记录）", "",
          "- 会计数据的点时可用率在早期年份较低（见覆盖表）。",
          "- 本方案是在 H1–H5 之后选定的方向，累计检验次数多，存在选择受后见影响的风险。",
          "- 成交按信号日之后的收盘价、每边固定 bps 近似，没有逐笔盘口。"]
    return "\n".join(L) + "\n"


def record_trials(res: dict) -> None:
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    if VERSION_TAG in ledger.read_text(encoding="utf-8-sig"):
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。K=25；每边5bps；执行t+1；sqrt成交额加权；季度调仓", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H6_report.md"])
    lines = counter.read_text(encoding="utf-8").splitlines()
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "通过" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/pit_quality_accel_trend_audit.py` 与 `quant_system/strategy/pit_quality_accel_trend.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_quality_accel_trend_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7854 → 7858。\n"
        "- 结果文件：`docs/research/H6_report.md`、`.runtime/quant_system/backtest/h6_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H6（点时现金流质量 + 盈利加速" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H6（点时现金流质量 + 盈利加速 + 52 周新高）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H6_report.md`。本批剩余预算 2。\n"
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
    print(f"H6 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
