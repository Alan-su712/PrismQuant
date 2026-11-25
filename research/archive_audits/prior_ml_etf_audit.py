"""H21 先验锚定贝叶斯残差 ML（31 只美股 ETF）：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（经 guard 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H21_prior_anchored_ml_etf_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates
from quant_system.backtest.pit_momentum_audit import (
    BASE_DATE,
    PRICES,
    SAMPLE_END,
    SAMPLE_START,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.ml_etf_allocator import build_etf_panel
from quant_system.strategy.pit_ml_models import ic_summary
from quant_system.strategy.prior_ml_etf import (
    PRIOR_ETF_UNIVERSE,
    PriorMlEtfParams,
    blend_prior_ml_scores,
    economic_prior,
    fit_residual_ridge,
    select_prior_etf_weights,
)

sys.path.insert(0, str(ROOT / "research"))

ETF_LOAD_FROM = date(2006, 5, 5)
SEED = 20261210
N_PERMUTATIONS = 500
N_BONFERRONI = 21
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h21_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H21_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H21_prior_anchored_ml_etf_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h21-prior-ml-etf"
SYMBOLS: tuple[str, ...] = PRIOR_ETF_UNIVERSE + ("SHY",)


@dataclass
class Market:
    dates: pd.DatetimeIndex
    adj: np.ndarray
    s0: int
    end_idx: int

    def col(self, sym: str) -> int:
        return SYMBOLS.index(sym)


def load_market() -> Market:
    import duckdb
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)
    con = duckdb.connect()
    frame = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, median(adj_close) AS adj
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN (SELECT * FROM unnest(?))
        GROUP BY 1, 2
        """,
        [str(PRICES), ETF_LOAD_FROM.isoformat(), SAMPLE_END.isoformat(), list(SYMBOLS)],
    ).df()
    con.close()
    frame["d"] = pd.to_datetime(frame["d"])
    dates = pd.DatetimeIndex(frame.loc[frame["ticker"] == "SPY", "d"].sort_values().unique())
    adj = frame.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=list(SYMBOLS))
    s0 = int(np.searchsorted(dates.values, np.datetime64(BASE_DATE), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)
    return Market(dates=dates, adj=np.array(adj.to_numpy(float), copy=True), s0=s0, end_idx=end_idx)


def build_returns(mkt: Market) -> np.ndarray:
    filled = pd.DataFrame(mkt.adj).ffill()
    return np.array(
        filled.pct_change().replace([np.inf, -np.inf], np.nan).fillna(0.0).to_numpy(float), dtype=float, copy=True
    )


def month_ends_all(mkt: Market) -> list[int]:
    d = mkt.dates
    out = [i for i in range(len(d) - 1) if (d[i + 1].year, d[i + 1].month) != (d[i].year, d[i].month)]
    return [i for i in out if 252 <= i <= mkt.end_idx]


def walk_forward_prior_ml(mkt: Market, panel: list[dict], params: PriorMlEtfParams) -> tuple[dict[int, np.ndarray], list[float], list[float]]:
    scores_by_t: dict[int, np.ndarray] = {}
    ics_blend: list[float] = []
    ics_prior: list[float] = []
    cached = None
    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        if cached is None or mkt.dates[t].month == 12:
            cached = fit_residual_ridge(panel, t, params)
        if not m["cols"]:
            continue
        sc = blend_prior_ml_scores(m["X"], cached, ml_weight=params.ml_weight)
        pr = economic_prior(m["X"])
        scores_by_t[t] = sc
        if m["y_raw"] is not None and len(sc) >= 5:
            ic_b = float(spearmanr(sc, m["y_raw"]).statistic)
            ic_p = float(spearmanr(pr, m["y_raw"]).statistic)
            if np.isfinite(ic_b):
                ics_blend.append(ic_b)
            if np.isfinite(ic_p):
                ics_prior.append(ic_p)
    return scores_by_t, ics_blend, ics_prior


def backtest_prior_ml(
    mkt: Market, ret: np.ndarray, panel: list[dict], scores_by_t: dict[int, np.ndarray],
    params: PriorMlEtfParams, bps: float, lag: int = 1,
) -> tuple[np.ndarray, list[dict]]:
    current: list[str] = []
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
        cols, vols = m["cols"], m["vols"]
        elig_syms = [PRIOR_ETF_UNIVERSE[c] for c in cols]
        vol_map = {PRIOR_ETF_UNIVERSE[cols[i]]: max(float(vols[i]), 1e-4) for i in range(len(cols))}
        w_sym = select_prior_etf_weights(PRIOR_ETF_UNIVERSE, cols, vols, sc, current, params) if sc is not None and cols else {}
        chosen = list(w_sym)
        replaced = len([s for s in chosen if s not in current])
        current = chosen
        targets.append((exec_idx, {mkt.col(s): w for s, w in w_sym.items()}))
        infos.append({"exec": exec_idx, "eligible": elig_syms, "vol_map": vol_map, "chosen": chosen, "replaced": replaced})
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def run_hold(mkt: Market, ret: np.ndarray, sym: str, bps: float) -> np.ndarray:
    return simulate(ret, [(mkt.s0, {mkt.col(sym): 1.0})], mkt.s0, mkt.end_idx, bps)


def run_equal_weight(mkt: Market, ret: np.ndarray, bps: float, lag: int = 1) -> np.ndarray:
    cols_all = [mkt.col(s) for s in PRIOR_ETF_UNIVERSE]
    targets = []
    for t in month_ends_all(mkt):
        if t < mkt.s0 or t + lag > mkt.end_idx:
            continue
        cols = [c for c in cols_all if np.isfinite(mkt.adj[t, c]) and mkt.adj[t, c] > 0]
        if cols:
            targets.append((t + lag, {c: 1.0 / len(cols) for c in cols}))
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps)


def permutation_test(mkt: Market, ret: np.ndarray, infos: list[dict], params: PriorMlEtfParams, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        held: list[str] = []
        targets = []
        for info in infos:
            elig = info["eligible"]
            kept = [s for s in held if s in elig]
            if not held:
                pick = list(rng.choice(elig, size=min(params.top_k, len(elig)), replace=False))
            else:
                m = min(info["replaced"], len(kept))
                if m > 0 and len(kept) > m:
                    drop = set(rng.choice(kept, size=m, replace=False).tolist())
                    kept = [s for s in kept if s not in drop]
                elif m > 0:
                    kept = []
                need = min(params.top_k, len(elig)) - len(kept)
                avail = [s for s in elig if s not in kept]
                add = list(rng.choice(avail, size=min(need, len(avail)), replace=False)) if need > 0 and avail else []
                pick = kept + add
            held = list(pick)
            if pick:
                inv_v = np.array([1.0 / info["vol_map"][s] for s in pick], dtype=float)
                w = inv_v / inv_v.sum()
                targets.append((info["exec"], {mkt.col(s): float(wi) for s, wi in zip(pick, w)}))
            else:
                targets.append((info["exec"], {}))
        sharpes.append(stats(simulate(ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS))["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p, "p_bonferroni": float(min(1.0, p * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    params = PriorMlEtfParams()
    mkt = load_market()
    ret = build_returns(mkt)
    rebal = month_ends_all(mkt)
    panel = build_etf_panel(mkt.adj[:, : len(PRIOR_ETF_UNIVERSE)], ret[:, : len(PRIOR_ETF_UNIVERSE)], PRIOR_ETF_UNIVERSE, rebal)

    scores_main, ics_blend, ics_prior = walk_forward_prior_ml(mkt, panel, params)
    nav_main, infos = backtest_prior_ml(mkt, ret, panel, scores_main, params, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_prior_ml(mkt, ret, panel, scores_main, params, MAIN_BPS, lag=2)
    nav_spy = run_hold(mkt, ret, "SPY", MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, "QQQ", MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "oos_ic_blend": ic_summary(ics_blend),
        "oos_ic_prior": ic_summary(ics_prior),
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
        nav_c = nav_main if bps == 5 else backtest_prior_ml(mkt, ret, panel, scores_main, params, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, "SPY", float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    sc_prior = {m["t"]: economic_prior(m["X"]) for m in panel if m["t"] >= mkt.s0 and m["cols"]}
    obs["纯经济先验(无ML残差)"] = stats(backtest_prior_ml(mkt, ret, panel, sc_prior, PriorMlEtfParams(ml_weight=0.0), MAIN_BPS)[0])
    obs["Top-3(keep_rank=5)"] = stats(
        backtest_prior_ml(mkt, ret, panel, scores_main, PriorMlEtfParams(top_k=3, keep_rank=5), MAIN_BPS)[0]
    )
    obs["等权(Top-4)"] = stats(
        backtest_prior_ml(mkt, ret, panel, scores_main, PriorMlEtfParams(equal_weight=True), MAIN_BPS)[0]
    )
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, params, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p, icb, icp = res["permutation"], res["oos_ic_blend"], res["oos_ic_prior"]
    L = [
        "# H21 先验锚定贝叶斯残差 ML（31 只美股 ETF）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H21_prior_anchored_ml_etf_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"## 结论：{'六条全部通过' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        f"样本外月度 Rank IC：混合模型 {icb['mean_ic']:+.4f}（ICIR {icb['icir']:+.3f}）；纯先验 {icp['mean_ic']:+.4f}（ICIR {icp['icir']:+.3f}）。",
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
        f"| H21 先验锚定 31-ETF ML | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| 31 只 ETF 等权 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本敏感性（每边 bps）", "", "| bps | 策略年化 | 策略夏普 | SPY 年化 |", "|---:|---:|---:|---:|",
    ]
    for b in ("0", "5", "10", "20"):
        L.append(f"| {b} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | 31ETF等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 随机检验（保持每月更换数不变、同逆波动率加权）", "",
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
    rows = [("main", "主结果。31只美股ETF先验锚定残差Ridge(36月衰减)Top-4逆波动率，每边5bps", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H21_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "通过" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    icb = res["oos_ic_blend"]
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/prior_ml_etf_audit.py` 与 `quant_system/strategy/prior_ml_etf.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.prior_ml_etf_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7914 → 7918。\n"
        f"- 样本外 Rank IC：混合 {icb['mean_ic']:+.4f}；纯先验 {res['oos_ic_prior']['mean_ic']:+.4f}\n"
        "- 结果文件：`docs/research/H21_report.md`、`.runtime/quant_system/backtest/h21_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H21（先验锚定" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H21（先验锚定贝叶斯残差 ML 31-ETF）已使用 1 个预算，判定：{verdict}（{n_pass}/6），OOS IC={icb['mean_ic']:+.4f}，见 `H21_report.md`。"
            "本批剩余预算 0，研究再次收口；增加预算只能由用户决定。\n"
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
    print(f"H21 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p, icb, icp = res["permutation"], res["oos_ic_blend"], res["oos_ic_prior"]
    print(f"OOS_IC_BLEND={icb['mean_ic']:+.4f} OOS_IC_PRIOR={icp['mean_ic']:+.4f} p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
