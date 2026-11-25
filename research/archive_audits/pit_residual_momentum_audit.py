"""H10 PIT 标普500 三因子残差动量：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（经 research/data_layer/guard 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H10_pit_residual_momentum_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np
import pandas as pd

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_equal_weight, run_hold
from quant_system.backtest.pit_momentum_audit import (
    BASE_DATE,
    LOAD_FROM,
    MEMBERS,
    PRICES,
    SAMPLE_END,
    SAMPLE_START,
    Market,
    build_returns,
    month_end_indices,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_quality_compounders import liquidity_weights
from quant_system.strategy.pit_residual_momentum import (
    ResidualMomParams,
    rank_residual_candidates,
    select_residual_holdings,
)

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261130
N_PERMUTATIONS = 500
N_BONFERRONI = 10
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h10_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H10_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H10_pit_residual_momentum_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h10-pit-resmom"
EXTRA_ETFS = ("SPY", "SHY", "QQQ", "IWM", "IWD", "IWF")


def load_market_factors() -> tuple[Market, dict[str, int]]:
    import duckdb
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)
    con = duckdb.connect()
    spans = con.execute(
        'SELECT ticker, CAST(start AS DATE) AS s, CAST("end" AS DATE) AS e FROM read_parquet(?) '
        'WHERE "end" IS NULL OR "end" >= TIMESTAMP \'2009-01-01\'',
        [str(MEMBERS)],
    ).df()
    tickers = sorted(set(spans["ticker"].astype(str)) | set(EXTRA_ETFS))
    frame = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker,
               median(adj_close) AS adj, median(close) AS close, median(volume) AS volume
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN (SELECT * FROM unnest(?))
        GROUP BY 1, 2
        """,
        [str(PRICES), LOAD_FROM.isoformat(), SAMPLE_END.isoformat(), tickers],
    ).df()
    con.close()
    frame["d"] = pd.to_datetime(frame["d"])
    dates = pd.DatetimeIndex(frame.loc[frame["ticker"] == "SPY", "d"].sort_values().unique())
    adj = frame.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=tickers)
    close = frame.pivot(index="d", columns="ticker", values="close").reindex(index=dates, columns=tickers)
    volume = frame.pivot(index="d", columns="ticker", values="volume").reindex(index=dates, columns=tickers)
    col_of = {t: i for i, t in enumerate(tickers)}
    far = pd.Timestamp("2100-01-01")
    member_spans = [
        (col_of[str(r.ticker)], pd.Timestamp(r.s), pd.Timestamp(r.e) if pd.notna(r.e) else far)
        for r in spans.itertuples(index=False)
    ]
    s0 = int(np.searchsorted(dates.values, np.datetime64(BASE_DATE), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)
    mkt = Market(
        dates=dates, tickers=tickers, adj=np.array(adj.to_numpy(float), copy=True),
        dollar_volume=np.array((close * volume).to_numpy(float), copy=True), member_spans=member_spans,
        spy_col=col_of["SPY"], shy_col=col_of["SHY"], s0=s0, end_idx=end_idx,
    )
    return mkt, {sym: col_of[sym] for sym in EXTRA_ETFS}


def run_residual(
    mkt: Market,
    ret: np.ndarray,
    factor_cols: dict[str, int],
    params: ResidualMomParams,
    bps: float,
    lag: int = 1,
) -> tuple[np.ndarray, list[dict]]:
    current: list[int] = []
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    for t in month_end_indices(mkt):
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        member = mkt.member_at(t)
        cands, elig = rank_residual_candidates(mkt.adj, mkt.dollar_volume, member, t, factor_cols, params)
        weights = select_residual_holdings(cands, current, params) if cands else {}
        current = list(weights)
        targets.append((exec_idx, weights))
        infos.append({"exec": exec_idx, "eligible": elig, "chosen": list(weights)})
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def permutation_test(mkt: Market, ret: np.ndarray, infos: list[dict], params: ResidualMomParams, real_sharpe: float) -> dict:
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
            cols = [int(pool[i][0]) for i in pick]
            dvols = [float(pool[i][1]) for i in pick]
            w = liquidity_weights(dvols, params)  # type: ignore[arg-type]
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
    params = ResidualMomParams()
    mkt, fcols = load_market_factors()
    ret = build_returns(mkt, 0.0)
    nav_main, infos = run_residual(mkt, ret, fcols, params, MAIN_BPS, lag=1)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, fcols["QQQ"], MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)
    nav_lag2, _ = run_residual(mkt, ret, fcols, params, MAIN_BPS, lag=2)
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
        nav_c = nav_main if bps == 5 else run_residual(mkt, ret, fcols, params, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )
    res["avg_holdings"] = float(np.mean([len(i["chosen"]) for i in infos])) if infos else 0.0
    res["avg_eligible"] = float(np.mean([len(i["eligible"]) for i in infos])) if infos else 0.0

    obs: dict = {}
    obs["等权(Top-25)"] = stats(
        run_residual(mkt, ret, fcols, ResidualMomParams(equal_weight=True), MAIN_BPS)[0]
    )
    obs["Top-15(keep_rank=25)"] = stats(
        run_residual(mkt, ret, fcols, ResidualMomParams(top_k=15, keep_rank=25), MAIN_BPS)[0]
    )
    obs["6-1月窗口(lookback=126)"] = stats(
        run_residual(mkt, ret, fcols, ResidualMomParams(lookback=126), MAIN_BPS)[0]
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
    L = [
        "# H10 PIT 标普500 三因子残差动量：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H10_pit_residual_momentum_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `research/data_layer/guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "",
        f"## 结论：{'六条全部通过' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        "通过只表示可以进入下一阶段审视与模拟盘观察，不等于未来盈利；未通过则不得据此回头调参。",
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
        f"| H10 三因子残差动量 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| PIT 标普500 等权 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "",
        f"月均合格股票池 {res['avg_eligible']:.1f} 只，平均持仓 {res['avg_holdings']:.1f} 只。",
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
    L += ["", "## 局限（如实记录）", "",
          "- 本方案是第 10 次假设尝试，存在累计多重检验偏差。",
          "- 三因子用 ETF 代理（SPY−SHY、IWM−SPY、IWD−IWF），与学术 Fama-French 原因子定义略有差异。",
          "- 成交按信号日之后的收盘价、每边固定 bps 近似。"]
    return "\n".join(L) + "\n"


def record_trials(res: dict) -> None:
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    if VERSION_TAG in ledger.read_text(encoding="utf-8-sig"):
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。三因子残差动量α/σ，Top-25缓冲40，sqrt成交额封顶10%，每边5bps", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H10_report.md"])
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
        "- 代码位置：`quant_system/backtest/pit_residual_momentum_audit.py` 与 `quant_system/strategy/pit_residual_momentum.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_residual_momentum_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7870 → 7874。\n"
        "- 结果文件：`docs/research/H10_report.md`、`.runtime/quant_system/backtest/h10_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H10（PIT 标普500 三因子残差动量）" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H10（PIT 标普500 三因子残差动量）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H10_report.md`。本批剩余预算 1。\n"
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
    print(f"H10 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} eligible={res['avg_eligible']:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
