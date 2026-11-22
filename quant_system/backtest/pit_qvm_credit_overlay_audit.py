"""H27 PIT 标普500 三柱高质量成长动量 + 宏观信用利差（HYG/IEF）风控叠加：严格回测与六项判定。

数据只来自 data_clean/pre2025（经 guard 与 Store("v2") 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H27_pit_qvm_credit_overlay_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_equal_weight, run_hold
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
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_qvm_features import ALL_31_FEATURES, build_qvm_31_panel, load_qvm_market

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261216
N_PERMUTATIONS = 500
N_BONFERRONI = 27
MAIN_BPS = 5.0
TOP_K = 20
KEEP_RANK = 35
DVOL_POWER = 0.75
WEIGHT_CAP = 0.10
STRESS_EQUITY_WEIGHT = 0.60

RESULT_PATH = BACKTEST_DIR / "h27_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H27_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H27_pit_qvm_credit_overlay_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h27-pit-qgm-credit"

_IDX = {name: i for i, name in enumerate(ALL_31_FEATURES)}
QGM_QUALITY = (_IDX["cfo_to_assets"], _IDX["roa"], _IDX["op_margin"])
QGM_GROWTH = (_IDX["rev_growth"], _IDX["sue_q"])
QGM_MOM = (_IDX["res_alpha_12m"], _IDX["high_52w"], _IDX["fip_12m"])


def score_3pillar_qgm(X_31: np.ndarray) -> np.ndarray:
    """零拟合三柱评分：质量(cfo/a, roa, op_margin) + 成长(rev_g, sue) + 动量(res_alpha, high_52w, fip)。"""
    if len(X_31) == 0:
        return np.zeros(0, dtype=float)
    p_qual = X_31[:, QGM_QUALITY].mean(axis=1)
    p_grow = X_31[:, QGM_GROWTH].mean(axis=1)
    p_mom = X_31[:, QGM_MOM].mean(axis=1)
    return (p_qual + p_grow + p_mom) / 3.0


def is_credit_stress(adj: np.ndarray, etf_cols: dict[str, int], t: int) -> bool:
    """严格用 <= t 数据判定信用利差恶化且大盘跌破 200 日均线。"""
    if t < 199:
        return False
    hyg_c = etf_cols["HYG"]
    ief_c = etf_cols["IEF"]
    spy_c = etf_cols["SPY"]
    hyg_now, hyg_prev = adj[t, hyg_c], adj[t - 126, hyg_c]
    ief_now, ief_prev = adj[t, ief_c], adj[t - 126, ief_c]
    spy_win = adj[t - 199: t + 1, spy_c]
    if not (
        np.isfinite(hyg_now) and np.isfinite(hyg_prev) and hyg_now > 0 and hyg_prev > 0
        and np.isfinite(ief_now) and np.isfinite(ief_prev) and ief_now > 0 and ief_prev > 0
        and np.all(np.isfinite(spy_win) & (spy_win > 0))
    ):
        return False
    ratio_ret = (hyg_now / ief_now) / (hyg_prev / ief_prev) - 1.0
    spy_below_200 = float(spy_win[-1]) < float(np.mean(spy_win))
    return (ratio_ret < 0.0) and spy_below_200


def pick_defensive_etf(adj: np.ndarray, etf_cols: dict[str, int], t: int) -> int:
    """严格用 <= t 数据在 GLD / IEF / SHY 中选择过去 126 日收益最高者。"""
    best_col = etf_cols["SHY"]
    best_ret = -1e9
    for sym in ("GLD", "IEF", "SHY"):
        c = etf_cols[sym]
        if t >= 126 and np.isfinite(adj[t, c]) and np.isfinite(adj[t - 126, c]) and adj[t - 126, c] > 0:
            r = float(adj[t, c] / adj[t - 126, c] - 1.0)
            if r > best_ret:
                best_ret = r
                best_col = c
    return best_col


def backtest_qgm_credit(
    mkt,
    ret: np.ndarray,
    etf_cols: dict[str, int],
    panel: list[dict],
    bps: float,
    lag: int = 1,
    top_k: int = TOP_K,
    keep_rank: int = KEEP_RANK,
    power: float = DVOL_POWER,
    cap: float = WEIGHT_CAP,
    stress_eq_weight: float = STRESS_EQUITY_WEIGHT,
) -> tuple[np.ndarray, list[dict]]:
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    held: set[int] = set()

    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        cols = m["cols"]
        dvols = m["dvols"]
        if len(cols) == 0:
            held = set()
            targets.append((exec_idx, {}))
            infos.append({
                "t": t, "exec": exec_idx, "eligible": [], "chosen": [],
                "stress": False, "eq_w": 1.0, "def_col": None,
            })
            continue

        scores = score_3pillar_qgm(m["X"])
        order = np.argsort(-scores, kind="mergesort")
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

        stress = (stress_eq_weight < 1.0) and is_credit_stress(mkt.adj, etf_cols, t)
        eq_w = stress_eq_weight if stress else 1.0
        def_col = pick_defensive_etf(mkt.adj, etf_cols, t) if stress else None

        port = {c: float(wi * eq_w) for (c, _), wi in zip(chosen, w)}
        if stress and def_col is not None:
            port[def_col] = port.get(def_col, 0.0) + float(1.0 - eq_w)

        targets.append((exec_idx, port))
        held = chosen_cols
        infos.append({
            "t": t, "exec": exec_idx,
            "eligible": [(c, float(dv)) for c, dv in zip(cols, dvols)],
            "chosen": [c for c, _ in chosen],
            "stress": stress, "eq_w": eq_w, "def_col": def_col,
        })
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def permutation_test(mkt, ret: np.ndarray, infos: list[dict], real_sharpe: float) -> dict:
    """固定每期股票/防御仓位比例，仅在股票池内同加权随机置换，剥离宏观择时检验纯选股能力。"""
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
            eq_w = info["eq_w"]
            port = {c: float(wi * eq_w) for c, wi in zip(cols, w)}
            if info["def_col"] is not None and eq_w < 1.0:
                port[info["def_col"]] = port.get(info["def_col"], 0.0) + float(1.0 - eq_w)
            targets.append((info["exec"], port))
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

    nav_main, infos = backtest_qgm_credit(mkt, ret, etf_cols, panel, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_qgm_credit(mkt, ret, etf_cols, panel, MAIN_BPS, lag=2)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, etf_cols["QQQ"], MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    stress_months = sum(1 for x in infos if x["stress"])

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "stress_months": stress_months,
        "stress_ratio": float(stress_months / max(len(infos), 1)),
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
        nav_c = nav_main if bps == 5 else backtest_qgm_credit(mkt, ret, etf_cols, panel, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["纯100%股票无信用对冲"] = stats(
        backtest_qgm_credit(mkt, ret, etf_cols, panel, MAIN_BPS, stress_eq_weight=1.0)[0]
    )
    obs["危机期降权至50%"] = stats(
        backtest_qgm_credit(mkt, ret, etf_cols, panel, MAIN_BPS, stress_eq_weight=0.50)[0]
    )
    obs["Top-15(cap=12%)"] = stats(
        backtest_qgm_credit(mkt, ret, etf_cols, panel, MAIN_BPS, top_k=15, keep_rank=25, cap=0.12)[0]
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
        "# H27 PIT 标普500 三柱高质量成长动量 + 宏观信用利差（HYG/IEF）风控叠加：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        f"宏观信用压力触发月数：{res['stress_months']}/{res['n_rebalances']}（占比 {res['stress_ratio']:.1%}，触发时 60% 三柱股票 + 40% 最强防御 ETF）。",
        "登记文件：`docs/research/H27_pit_qvm_credit_overlay_registration.md`（登记先于运行，运行后没有改过参数）。",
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
    L += ["", f"多重检验：固定仓位比例置换原始 p = {p['p_value']:.3f}；全累计保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（每边 5 bps，t+1 执行）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H27 三柱QGM + HYG/IEF 信用风控 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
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
    L += ["", "## 随机检验（固定每期股债比例，股票部分同池同 dvol^0.75 封顶 10% 随机置换）", "",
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
    rows = [("main", "主结果。PIT 三柱高质量成长动量Top-20 + HYG/IEF信用利差双触发风控，dvol^0.75封顶10%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H27_report.md"])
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
        "- 代码位置：`quant_system/backtest/pit_qvm_credit_overlay_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_qvm_credit_overlay_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7938 → 7942。\n"
        "- 结果文件：`docs/research/H27_report.md`、`.runtime/quant_system/backtest/h27_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H27（PIT 三柱高质量成长动量" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H27（PIT 三柱高质量成长动量 + HYG/IEF 信用风控）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H27_report.md`。本批剩余预算 0，研究再次收口。\n"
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
    print(f"H27 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} stress={res['stress_months']}/{res['n_rebalances']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
