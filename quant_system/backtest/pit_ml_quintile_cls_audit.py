"""H18 26 特征极端五分位二分类 ML（Logistic + HistGBDT 分类器）：严格回测与六项判定。

数据只来自 data_clean/pre2025（经 guard 与 Store("v2") 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H18_pit_ml_quintile_cls_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_equal_weight, run_hold
from quant_system.backtest.pit_ml_ensemble_3m_audit import _compute_1m_ics
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    build_returns,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_ml_features import (
    all_month_end_indices,
    load_ml_market,
    rank_normalize_1d,
)
from quant_system.strategy.pit_ml_fund_features import (
    build_combined_ml_panel,
    collect_weighted_purged_training,
)
from quant_system.strategy.pit_ml_models import ic_summary

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261207
N_PERMUTATIONS = 500
N_BONFERRONI = 18
MAIN_BPS = 5.0
HALF_LIFE_MONTHS = 48.0
PANEL_CACHE_3M = BACKTEST_DIR / "pit_fund_26_panel_h3.pkl"
RESULT_PATH = BACKTEST_DIR / "h18_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H18_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H18_pit_ml_quintile_cls_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h18-pit-ml-qcls"


def fit_quintile_classifiers(
    X: np.ndarray, y_rank: np.ndarray, w: np.ndarray, logistic_only: bool = False, seed: int = SEED
) -> tuple | None:
    mask = (y_rank >= 0.30) | (y_rank <= -0.30)
    if int(mask.sum()) < 80:
        return None
    X_sub = X[mask]
    y_bin = (y_rank[mask] >= 0.30).astype(int)
    w_sub = w[mask]
    if len(np.unique(y_bin)) < 2:
        return None
    lr = LogisticRegression(C=0.05, max_iter=300)
    lr.fit(X_sub, y_bin, sample_weight=w_sub)
    if logistic_only:
        return (lr,)
    gb = HistGradientBoostingClassifier(
        max_depth=3, max_leaf_nodes=7, min_samples_leaf=150,
        learning_rate=0.03, max_iter=100, l2_regularization=10.0, random_state=seed,
    )
    gb.fit(X_sub, y_bin, sample_weight=w_sub)
    return (lr, gb)


def predict_quintile_proba(models: tuple, X: np.ndarray) -> np.ndarray:
    probs = [rank_normalize_1d(m.predict_proba(X)[:, 1]) for m in models]
    return np.mean(probs, axis=0)


def walk_forward_quintile(
    mkt,
    panel: list[dict],
    half_life_months: float = HALF_LIFE_MONTHS,
    logistic_only: bool = False,
    seed: int = SEED,
) -> tuple[dict[int, np.ndarray], list[float], list[float]]:
    scores_by_t: dict[int, np.ndarray] = {}
    ics: list[float] = []
    aucs: list[float] = []
    cached = None
    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        if cached is None or mkt.dates[t].month in (6, 12):
            Xtr, ytr, wtr = collect_weighted_purged_training(panel, t, half_life_months=half_life_months)
            if len(ytr) >= 200:
                fit = fit_quintile_classifiers(Xtr, ytr, wtr, logistic_only=logistic_only, seed=seed)
                if fit is not None:
                    cached = fit
        if cached is None or len(m["cols"]) == 0:
            continue
        sc = predict_quintile_proba(cached, m["X"])
        scores_by_t[t] = sc
        if m["y_raw"] is not None and len(sc) >= 10:
            ic = float(spearmanr(sc, m["y_raw"]).statistic)
            if np.isfinite(ic):
                ics.append(ic)
            if m["y"] is not None:
                ext = (m["y"] >= 0.30) | (m["y"] <= -0.30)
                yb = (m["y"][ext] >= 0.30).astype(int)
                if len(np.unique(yb)) == 2:
                    aucs.append(float(roc_auc_score(yb, sc[ext])))
    return scores_by_t, ics, aucs


def backtest_power_scores(
    mkt,
    ret: np.ndarray,
    panel: list[dict],
    scores_by_t: dict[int, np.ndarray],
    bps: float,
    lag: int = 1,
    top_k: int = 15,
    keep_rank: int = 25,
    power: float = 0.75,
    cap: float = 0.12,
) -> tuple[np.ndarray, list[dict]]:
    current: list[int] = []
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        sc = scores_by_t.get(t)
        cols, dvols = m["cols"], m["dvols"]
        elig = [(int(cols[i]), float(dvols[i])) for i in range(len(cols))]
        if sc is None or len(cols) == 0:
            current = []
            targets.append((exec_idx, {}))
            infos.append({"exec": exec_idx, "eligible": elig, "chosen": []})
            continue
        order = sorted(range(len(cols)), key=lambda i: (-float(sc[i]), int(cols[i])))
        rank_of = {int(cols[i]): r + 1 for r, i in enumerate(order)}
        dvol_of = {int(cols[i]): float(dvols[i]) for i in range(len(cols))}
        kept = [c for c in current if c in rank_of and rank_of[c] <= keep_rank]
        kept.sort(key=lambda c: (rank_of[c], c))
        chosen = kept[:top_k]
        chosen_set = set(chosen)
        for i in order:
            if len(chosen) >= top_k:
                break
            c = int(cols[i])
            if c not in chosen_set:
                chosen.append(c)
                chosen_set.add(c)
        w = power_dvol_weights([dvol_of[c] for c in chosen], power=power, cap=cap)
        weights = {c: float(wi) for c, wi in zip(chosen, w)}
        current = chosen
        targets.append((exec_idx, weights))
        infos.append({"exec": exec_idx, "eligible": elig, "chosen": chosen})
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def relabel_panel_1m(mkt, ret: np.ndarray, panel_3m: list[dict]) -> list[dict]:
    rebal = all_month_end_indices(mkt, min_t=252)
    next_exec = {rebal[i]: rebal[i + 1] + 1 for i in range(len(rebal) - 1)}
    out = []
    for m in panel_3m:
        t = m["t"]
        cols = m["cols"]
        end_1m = next_exec.get(t)
        y_rank, y_raw, label_end = None, None, None
        if end_1m is not None and end_1m <= mkt.end_idx and len(cols) > 0:
            seg = ret[t + 2 : end_1m + 1][:, cols]
            y_raw = np.prod(1.0 + seg, axis=0) - 1.0
            y_rank = rank_normalize_1d(y_raw)
            label_end = end_1m
        out.append({**m, "y": y_rank, "y_raw": y_raw, "label_end_idx": label_end})
    return out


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
            w = power_dvol_weights(dvols, power=0.75, cap=0.12)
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
    mkt, qqq_col, hl_range = load_ml_market()
    ret = build_returns(mkt, 0.0)
    panel = build_combined_ml_panel(mkt, ret, hl_range, horizon_months=3, cache_path=PANEL_CACHE_3M)

    scores_main, ics_3m, aucs = walk_forward_quintile(mkt, panel, half_life_months=HALF_LIFE_MONTHS, seed=SEED)
    ics_1m = _compute_1m_ics(mkt, ret, panel, scores_main)
    nav_main, infos = backtest_power_scores(mkt, ret, panel, scores_main, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_power_scores(mkt, ret, panel, scores_main, MAIN_BPS, lag=2)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, qqq_col, MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "oos_auc": float(np.mean(aucs)) if aucs else 0.5,
        "oos_ic_3m": ic_summary(ics_3m),
        "oos_ic_1m": ic_summary(ics_1m),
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
        nav_c = nav_main if bps == 5 else backtest_power_scores(mkt, ret, panel, scores_main, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["Top-25(cap=10%)"] = stats(
        backtest_power_scores(mkt, ret, panel, scores_main, MAIN_BPS, top_k=25, keep_rank=40, cap=0.10)[0]
    )
    sc_lr, _, _ = walk_forward_quintile(mkt, panel, half_life_months=HALF_LIFE_MONTHS, logistic_only=True, seed=SEED)
    obs["仅Logistic分类"] = stats(backtest_power_scores(mkt, ret, panel, sc_lr, MAIN_BPS)[0])
    panel_1m = relabel_panel_1m(mkt, ret, panel)
    sc_1m, _, _ = walk_forward_quintile(mkt, panel_1m, half_life_months=HALF_LIFE_MONTHS, seed=SEED)
    obs["1月期极值分类"] = stats(backtest_power_scores(mkt, ret, panel_1m, sc_1m, MAIN_BPS)[0])
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p, ic3, ic1 = res["permutation"], res["oos_ic_3m"], res["oos_ic_1m"]
    L = [
        "# H18 26 特征极端五分位二分类 ML（Logistic + HistGBDT）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H18_pit_ml_quintile_cls_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `guard` 与 `Store('v2')` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"## 结论：{'六条全部通过' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        f"样本外极端五分位 ROC-AUC：{res['oos_auc']:.4f}；3 月 Rank IC：{ic3['mean_ic']:+.4f}；1 月 Rank IC：{ic1['mean_ic']:+.4f}。",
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
        f"| H18 极端五分位分类 ML | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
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
    L += ["", "## 随机检验（同池同 dvol^0.75 封顶 12% 加权）", "",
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
    rows = [("main", "主结果。26特征极端五分位Logistic+HistGBDT二分类，Top-15 dvol^0.75封顶12%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H18_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "通过" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    ic3 = res["oos_ic_3m"]
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/pit_ml_quintile_cls_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_ml_quintile_cls_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7902 → 7906。\n"
        f"- 样本外极值 AUC：{res['oos_auc']:.4f}；3月 Rank IC：{ic3['mean_ic']:+.4f}\n"
        "- 结果文件：`docs/research/H18_report.md`、`.runtime/quant_system/backtest/h18_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H18（26 特征极端五分位" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H18（26 特征极端五分位二分类 ML）已使用 1 个预算，判定：{verdict}（{n_pass}/6），AUC={res['oos_auc']:.4f}，见 `H18_report.md`。本批剩余预算 3。\n"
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
    print(f"H18 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p, ic3 = res["permutation"], res["oos_ic_3m"]
    print(f"OOS_AUC={res['oos_auc']:.4f} OOS_IC3M={ic3['mean_ic']:+.4f} p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
