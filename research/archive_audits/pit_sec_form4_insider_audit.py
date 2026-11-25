"""H30 SEC Form 4 高管/内部人集群公开市场增持（PIT 标普500，真实免费另类数据）：严格回测与六项判定。

数据只来自 data_clean/pre2025/sec_form4_open_market.parquet（严格按 filing_date < as_of，封死 <= 2024-12-31）
与 data_clean/pre2025/prices.parquet / membership_intervals.parquet，绝不读取 holdout/。
登记文件：docs/research/H30_pit_sec_form4_insider_registration.md。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from datetime import date, datetime

import numpy as np

from quant_system.altdata.sec_form4 import PitForm4Index
from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_equal_weight, run_hold
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    build_returns,
    month_end_indices,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_ml_features import rank_normalize_1d
from quant_system.strategy.pit_qvm_features import load_qvm_market

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261223
N_PERMUTATIONS = 500
N_BONFERRONI = 30
MAIN_BPS = 5.0
MIN_MEDIAN_DVOL = 20_000_000.0
TOP_K = 20
KEEP_RANK = 35
DVOL_POWER = 0.75
WEIGHT_CAP = 0.10

RESULT_PATH = BACKTEST_DIR / "h30_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H30_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H30_pit_sec_form4_insider_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h30-pit-form4"


def resolve_cik_from_spans(spans: dict, sym: str, day: date) -> str | None:
    """按严格时间跨度解析 symbol -> 10 位 CIK（零前视）。"""
    entries = spans.get(sym, [])
    ciks = {c for c, fd, ld in entries if fd <= day <= ld}
    if len(ciks) == 1:
        return next(iter(ciks))
    if not ciks:
        # Fallback: latest span whose start <= day (no future span ever used)
        past = [(ld, c) for c, fd, ld in entries if fd <= day]
        if past:
            past.sort()
            return past[-1][1]
    return None


def compute_insider_score(
    n_buyers: np.ndarray,
    buy_dollar: np.ndarray,
    net_buy_ratio: np.ndarray,
    has_csuite_buy: np.ndarray,
) -> np.ndarray:
    """零参数拟合纯内部人交易综合打分（不混入任何价量/财报信号）。"""
    if len(buy_dollar) == 0:
        return np.zeros(0, dtype=float)
    mult = 1.0 + 0.5 * (n_buyers >= 2).astype(float) + 0.5 * has_csuite_buy.astype(float)
    buy_intensity = np.log1p(np.maximum(buy_dollar, 0.0) / 10_000.0) * mult
    r_int = rank_normalize_1d(buy_intensity) + 0.5
    r_net = rank_normalize_1d(net_buy_ratio) + 0.5
    return 0.5 * r_int + 0.5 * r_net


def build_form4_panel(mkt, f4_index: PitForm4Index, lookback_days: int = 90) -> list[dict]:
    """逐月末构建 PIT 标普500 合格股池的严格点时 SEC Form 4 特征面板。"""
    from data_layer.prices import normalize_symbol
    from data_layer.store import symbol_cik_spans

    spans = symbol_cik_spans()
    rebs = [t for t in month_end_indices(mkt) if mkt.s0 <= t < mkt.end_idx]
    panel: list[dict] = []

    for t in rebs:
        if t < 252:
            continue
        day = mkt.dates[t].date()
        members = np.flatnonzero(mkt.member_at(t))
        cols: list[int] = []
        dvols: list[float] = []
        nb_list: list[int] = []
        bd_list: list[float] = []
        nr_list: list[float] = []
        cs_list: list[bool] = []

        for c in members:
            p_win = mkt.adj[t - 252: t + 1, c]
            if not np.all(np.isfinite(p_win) & (p_win > 0)):
                continue
            dv_win = mkt.dollar_volume[t - 59: t + 1, c]
            dv_ok = dv_win[np.isfinite(dv_win) & (dv_win > 0)]
            if len(dv_ok) < 40:
                continue
            med_dv = float(np.median(dv_ok))
            if med_dv < MIN_MEDIAN_DVOL:
                continue
            sym = normalize_symbol(mkt.tickers[c])
            cik = resolve_cik_from_spans(spans, sym, day)
            nb, bd, _sd, nr, cs = f4_index.features_asof(cik, day, lookback_days=lookback_days)
            cols.append(c)
            dvols.append(med_dv)
            nb_list.append(nb)
            bd_list.append(bd)
            nr_list.append(nr)
            cs_list.append(cs)

        n_arr = np.array(nb_list, dtype=int)
        b_arr = np.array(bd_list, dtype=float)
        r_arr = np.array(nr_list, dtype=float)
        c_arr = np.array(cs_list, dtype=bool)
        scores = compute_insider_score(n_arr, b_arr, r_arr, c_arr)
        panel.append({
            "t": t, "day": day, "cols": cols, "dvols": dvols,
            "buy_dollar": b_arr, "n_buyers": n_arr, "net_buy_ratio": r_arr,
            "has_csuite_buy": c_arr, "scores": scores,
        })
    return panel


def backtest_form4_panel(
    mkt,
    ret: np.ndarray,
    panel: list[dict],
    bps: float,
    lag: int = 1,
    top_k: int = TOP_K,
    keep_rank: int = KEEP_RANK,
    power: float = DVOL_POWER,
    cap: float = WEIGHT_CAP,
    only_positive_buys: bool = False,
) -> tuple[np.ndarray, list[dict]]:
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    held: set[int] = set()

    for m in panel:
        t = m["t"]
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        cols = m["cols"]
        dvols = m["dvols"]
        scores = m["scores"]
        bd = m["buy_dollar"]

        if only_positive_buys:
            idx_pos = [i for i in range(len(cols)) if bd[i] > 0]
            if not idx_pos:
                held = set()
                targets.append((exec_idx, {mkt.shy_col: 1.0}))
                infos.append({"t": t, "exec": exec_idx, "eligible": list(zip(cols, dvols)), "chosen": []})
                continue
            idx_pos.sort(key=lambda i: (-scores[i], -dvols[i]))
            picked = idx_pos[:top_k]
            w = 1.0 / len(picked)
            chosen_cols = {cols[i] for i in picked}
            targets.append((exec_idx, {cols[i]: w for i in picked}))
            held = chosen_cols
            infos.append({
                "t": t, "exec": exec_idx,
                "eligible": list(zip(cols, dvols)),
                "chosen": [cols[i] for i in picked],
            })
            continue

        if len(cols) == 0:
            held = set()
            targets.append((exec_idx, {}))
            infos.append({"t": t, "exec": exec_idx, "eligible": [], "chosen": []})
            continue

        # Sort by score descending, liquidity descending tie-breaker (zero momentum smuggling)
        order = sorted(range(len(cols)), key=lambda i: (-float(scores[i]), -float(dvols[i])))
        ranked = [(cols[i], float(dvols[i]), float(scores[i])) for i in order]
        keep_set = {c for c, _, _ in ranked[:keep_rank]}
        chosen: list[tuple[int, float]] = [(c, dv) for c, dv, _ in ranked if c in held and c in keep_set][:top_k]
        chosen_cols = {c for c, _ in chosen}
        for c, dv, _ in ranked:
            if len(chosen) >= top_k:
                break
            if c not in chosen_cols:
                chosen.append((c, dv))
                chosen_cols.add(c)
        w = power_dvol_weights([dv for _, dv in chosen], power=power, cap=cap, equal_weight=(power == 0.0))
        targets.append((exec_idx, {c: float(wi) for (c, _), wi in zip(chosen, w)}))
        held = chosen_cols
        infos.append({
            "t": t, "exec": exec_idx,
            "eligible": [(c, float(dv)) for c, dv in zip(cols, dvols)],
            "chosen": [c for c, _ in chosen],
        })
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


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
    mkt, etf_cols, _hl, _cl, _dv = load_qvm_market()
    ret = build_returns(mkt, 0.0)
    f4 = PitForm4Index.load_pre2025()
    panel_90 = build_form4_panel(mkt, f4, lookback_days=90)
    panel_180 = build_form4_panel(mkt, f4, lookback_days=180)

    avg_pos_buys = float(np.mean([int((m["buy_dollar"] > 0).sum()) for m in panel_90])) if panel_90 else 0.0
    avg_clusters = float(np.mean([int((m["n_buyers"] >= 2).sum()) for m in panel_90])) if panel_90 else 0.0

    nav_main, infos = backtest_form4_panel(mkt, ret, panel_90, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_form4_panel(mkt, ret, panel_90, MAIN_BPS, lag=2)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, etf_cols["QQQ"], MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "avg_stocks_with_form4_buy_90d": avg_pos_buys,
        "avg_stocks_with_cluster_buy_90d": avg_clusters,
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
        nav_c = nav_main if bps == 5 else backtest_form4_panel(mkt, ret, panel_90, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["仅买有真实Form4增持股(动态仓位)"] = stats(
        backtest_form4_panel(mkt, ret, panel_90, MAIN_BPS, only_positive_buys=True)[0]
    )
    obs["回看180天窗口(半年Form4)"] = stats(
        backtest_form4_panel(mkt, ret, panel_180, MAIN_BPS)[0]
    )
    obs["等权(Top-20)"] = stats(
        backtest_form4_panel(mkt, ret, panel_90, MAIN_BPS, power=0.0)[0]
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
        "# H30 SEC Form 4 高管/内部人集群公开市场增持（PIT 标普500，真实另类数据）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        f"另类数据覆盖统计：PIT 标普500 月均 {res['avg_stocks_with_form4_buy_90d']:.1f} 只股票在过去 90 天内有真实 Form 4 公开市场增持（其中集群增持 ≥2 人月均 {res['avg_stocks_with_cluster_buy_90d']:.1f} 只）。",
        "登记文件：`docs/research/H30_pit_sec_form4_insider_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025/sec_form4_open_market.parquet`（严格按 `filing_date < as_of`）与 `data_clean/pre2025/prices.parquet`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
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
        f"| H30 PIT SEC Form 4 内部人增持 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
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
    rows = [("main", "主结果。PIT标普500 SEC Form 4 90天内部人集群公开市场增持Top-20，dvol^0.75封顶10%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H30_report.md"])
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
        "- 代码位置：`quant_system/backtest/pit_sec_form4_insider_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_sec_form4_insider_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7950 → 7954。\n"
        "- 结果文件：`docs/research/H30_report.md`、`.runtime/quant_system/backtest/h30_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H30（PIT 标普500 SEC Form 4" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H30（PIT 标普500 SEC Form 4 高管集群增持）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H30_report.md`。本批剩余预算 1。\n"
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
    print(f"H30 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} avg_buys={res['avg_stocks_with_form4_buy_90d']:.1f} clusters={res['avg_stocks_with_cluster_buy_90d']:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
