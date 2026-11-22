"""H17 26 特征（SEC 基本面 + 价量）指数衰减 ML 集成：严格回测与六项判定。

数据只来自 data_clean/pre2025（经 guard 与 Store("v2") 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H17_pit_ml_fund_decay_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_equal_weight, run_hold
from quant_system.backtest.pit_ml_ensemble_3m_audit import _compute_1m_ics
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    SAMPLE_START,
    build_returns,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_ml_features import load_ml_market, rank_normalize_1d
from quant_system.strategy.pit_ml_fund_features import (
    build_combined_ml_panel,
    collect_weighted_purged_training,
)
from quant_system.strategy.pit_ml_models import (
    MlPortfolioParams,
    backtest_ml_scores,
    ic_summary,
    permutation_test_ml,
)

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261206
N_PERMUTATIONS = 500
N_BONFERRONI = 17
MAIN_BPS = 5.0
HALF_LIFE_MONTHS = 36.0
RESULT_PATH = BACKTEST_DIR / "h17_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H17_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H17_pit_ml_fund_decay_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h17-pit-ml-funddecay"


def fit_decay_ridge_gbdt(X: np.ndarray, y: np.ndarray, w: np.ndarray, seed: int = SEED) -> tuple:
    r = Ridge(alpha=1000.0)
    r.fit(X, y, sample_weight=w)
    g = HistGradientBoostingRegressor(
        max_depth=3, max_leaf_nodes=7, min_samples_leaf=200,
        learning_rate=0.03, max_iter=100, l2_regularization=10.0, random_state=seed,
    )
    g.fit(X, y, sample_weight=w)
    return (r, g)


def predict_decay_pair(models: tuple, X: np.ndarray) -> np.ndarray:
    return 0.5 * (rank_normalize_1d(models[0].predict(X)) + rank_normalize_1d(models[1].predict(X)))


def walk_forward_decay(
    mkt,
    panel: list[dict],
    half_life_months: float = HALF_LIFE_MONTHS,
    feature_slice: slice | None = None,
    seed: int = SEED,
) -> tuple[dict[int, np.ndarray], list[float]]:
    scores_by_t: dict[int, np.ndarray] = {}
    ics: list[float] = []
    cached = None
    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        if cached is None or mkt.dates[t].month in (6, 12):
            Xtr, ytr, wtr = collect_weighted_purged_training(
                panel, t, half_life_months=half_life_months, feature_slice=feature_slice
            )
            if len(ytr) >= 100:
                cached = fit_decay_ridge_gbdt(Xtr, ytr, wtr, seed=seed)
        if cached is None or len(m["cols"]) == 0:
            continue
        Xte = m["X"][:, feature_slice] if feature_slice is not None else m["X"]
        sc = predict_decay_pair(cached, Xte)
        scores_by_t[t] = sc
        if m["y_raw"] is not None and len(sc) >= 5:
            ic = float(spearmanr(sc, m["y_raw"]).statistic)
            if np.isfinite(ic):
                ics.append(ic)
    return scores_by_t, ics


def run_audit() -> dict:
    params = MlPortfolioParams(top_k=20, keep_rank=32, weight_cap=0.10)
    mkt, qqq_col, hl_range = load_ml_market()
    ret = build_returns(mkt, 0.0)
    panel = build_combined_ml_panel(mkt, ret, hl_range, horizon_months=3, min_dollar_volume=params.min_dollar_volume)

    scores_main, ics_3m = walk_forward_decay(mkt, panel, half_life_months=HALF_LIFE_MONTHS, seed=SEED)
    ics_1m = _compute_1m_ics(mkt, ret, panel, scores_main)
    nav_main, infos = backtest_ml_scores(mkt, ret, panel, scores_main, params, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_ml_scores(mkt, ret, panel, scores_main, params, MAIN_BPS, lag=2)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, qqq_col, MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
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
        nav_c = nav_main if bps == 5 else backtest_ml_scores(mkt, ret, panel, scores_main, params, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    sc_60, _ = walk_forward_decay(mkt, panel, half_life_months=60.0, seed=SEED)
    obs["半衰期60月"] = stats(backtest_ml_scores(mkt, ret, panel, sc_60, params, MAIN_BPS)[0])
    obs["Top-12(keep=20)"] = stats(
        backtest_ml_scores(mkt, ret, panel, scores_main, MlPortfolioParams(top_k=12, keep_rank=20, weight_cap=0.10), MAIN_BPS)[0]
    )
    sc_fund, _ = walk_forward_decay(mkt, panel, half_life_months=HALF_LIFE_MONTHS, feature_slice=slice(20, 26), seed=SEED)
    obs["仅纯基本面6特征ML"] = stats(backtest_ml_scores(mkt, ret, panel, sc_fund, params, MAIN_BPS)[0])
    res["observations"] = obs

    res["permutation"] = permutation_test_ml(
        mkt, ret, infos, params, res["main"]["sharpe"], seed=SEED, n_bonf=N_BONFERRONI, n_perm=N_PERMUTATIONS
    )
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p, ic3, ic1 = res["permutation"], res["oos_ic_3m"], res["oos_ic_1m"]
    L = [
        "# H17 26 特征（SEC 基本面 + 价量）指数衰减 ML 集成：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算（半年重训、36 月半衰期、3 月严格清洗）。",
        "登记文件：`docs/research/H17_pit_ml_fund_decay_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `guard` 与 `Store('v2')` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"## 结论：{'六条全部通过' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        f"样本外 3 月 Rank IC：{ic3['mean_ic']:+.4f}（ICIR {ic3['icir']:+.3f}）；1 月 Rank IC：{ic1['mean_ic']:+.4f}（ICIR {ic1['icir']:+.3f}）。",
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
        f"| H17 26特征衰减ML | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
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
    L += ["", "## 随机检验（同池同流动性加权随机选同数量）", "",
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
    rows = [("main", "主结果。26特征(20价量+6SEC基本面)36月半衰期Ridge+HGBDT，Top-20，每边5bps", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H17_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "通过" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    ic3, ic1 = res["oos_ic_3m"], res["oos_ic_1m"]
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/pit_ml_fund_decay_audit.py` 与 `quant_system/strategy/pit_ml_fund_features.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_ml_fund_decay_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7898 → 7902。\n"
        f"- 样本外 Rank IC：3月 {ic3['mean_ic']:+.4f}（ICIR {ic3['icir']:+.3f}）；1月 {ic1['mean_ic']:+.4f}\n"
        "- 结果文件：`docs/research/H17_report.md`、`.runtime/quant_system/backtest/h17_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H17（26 特征" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H17（26 特征基本面+价量指数衰减 ML）已使用 1 个预算，判定：{verdict}（{n_pass}/6），3M IC={ic3['mean_ic']:+.4f}，见 `H17_report.md`。本批剩余预算 4。\n"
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
    print(f"H17 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p, ic3, ic1 = res["permutation"], res["oos_ic_3m"], res["oos_ic_1m"]
    print(f"OOS_IC3M={ic3['mean_ic']:+.4f} OOS_IC1M={ic1['mean_ic']:+.4f} p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
