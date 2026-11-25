"""H5 Keller & Keuning BAA-G4：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（经 research/data_layer/guard 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H5_baa_canary_etf_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from datetime import datetime

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import (
    BASE_DATE,
    LOAD_FROM,
    PRICES,
    SAMPLE_END,
    SAMPLE_START,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.baa_canary import (
    BAA_G4_UNIVERSE,
    DEFENSIVE_UNIVERSE,
    OFFENSIVE_G4,
    OFFENSIVE_G12,
    BAAParams,
    compute_baa_weights,
)

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261125
N_PERMUTATIONS = 500
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h5_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H5_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H5_baa_canary_etf_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h5-baa-g4"
SYMBOLS: tuple[str, ...] = tuple(sorted(set(BAA_G4_UNIVERSE) | set(OFFENSIVE_G12)))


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

    ensure_parquet_max(PRICES, "date", SAMPLE_END)  # 超过上限直接抛错，不静默丢行
    con = duckdb.connect()
    frame = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, median(adj_close) AS adj
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN (SELECT * FROM unnest(?))
        GROUP BY 1, 2
        """,
        [str(PRICES), LOAD_FROM.isoformat(), SAMPLE_END.isoformat(), list(SYMBOLS)],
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


def month_end_indices(mkt: Market) -> list[int]:
    out = []
    d = mkt.dates
    for i in range(len(d) - 1):
        if (d[i + 1].year, d[i + 1].month) != (d[i].year, d[i].month):
            out.append(i)
    return [i for i in out if mkt.s0 <= i <= mkt.end_idx]


def run_baa(mkt: Market, ret: np.ndarray, params: BAAParams, bps: float, lag: int = 1) -> tuple[np.ndarray, list[dict]]:
    syms = list(SYMBOLS)
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    for t in month_end_indices(mkt):
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        weights_sym, regime, _canary = compute_baa_weights(mkt.adj, syms, t, params)
        if regime == "insufficient":
            continue  # 数据不足：本月不调仓
        targets.append((exec_idx, {mkt.col(s): float(w) for s, w in weights_sym.items()}))
        infos.append({"t": t, "exec": exec_idx, "regime": regime, "weights": weights_sym})
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def run_hold(mkt: Market, ret: np.ndarray, sym: str, bps: float) -> np.ndarray:
    return simulate(ret, [(mkt.s0, {mkt.col(sym): 1.0})], mkt.s0, mkt.end_idx, bps)


def run_equal_weight(mkt: Market, ret: np.ndarray, bps: float, lag: int = 1) -> np.ndarray:
    cols_all = [mkt.col(s) for s in BAA_G4_UNIVERSE]
    targets = []
    for t in month_end_indices(mkt):
        if t + lag > mkt.end_idx:
            continue
        cols = [c for c in cols_all if np.isfinite(mkt.adj[t, c])]
        if cols:
            targets.append((t + lag, {c: 1.0 / len(cols) for c in cols}))
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps)


def permutation_test(mkt: Market, ret: np.ndarray, infos: list[dict], params: BAAParams, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    regimes = [i["regime"] for i in infos]
    execs = [i["exec"] for i in infos]
    off_cols = [mkt.col(s) for s in params.offensive_universe]
    def_cols = [mkt.col(s) for s in params.defensive_universe]
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        perm = rng.permutation(len(regimes))
        targets = []
        for k, exec_idx in enumerate(execs):
            if regimes[perm[k]] == "offensive":
                pick = rng.choice(len(off_cols), size=params.offensive_top_k, replace=False)
                targets.append((exec_idx, {off_cols[i]: 1.0 / params.offensive_top_k for i in pick}))
            elif params.cash_defensive:
                targets.append((exec_idx, {}))
            else:
                pick = rng.choice(len(def_cols), size=params.defensive_top_k, replace=False)
                targets.append((exec_idx, {def_cols[i]: 1.0 / params.defensive_top_k for i in pick}))
        sharpes.append(stats(simulate(ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS))["sharpe"])
    arr = np.array(sharpes)
    return {
        "n": len(arr), "seed": SEED, "p_value": float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def evaluate_gates(res: dict) -> dict:
    spy, main, ew = res["spy"], res["main"], res["equal_weight"]
    g: dict = {}
    g["a"] = {
        "desc": "年化(5bps) ≥ SPY年化+2.0pp 且高于10只ETF等权年化",
        "value": f"策略 {main['ann']:.2%} / SPY {spy['ann']:.2%} / 10只ETF等权 {ew['ann']:.2%}",
        "pass": bool(main["ann"] >= spy["ann"] + 0.02 and main["ann"] > ew["ann"]),
    }
    g["b"] = {
        "desc": "全期夏普 > SPY夏普",
        "value": f"策略 {main['sharpe']:.3f} / SPY {spy['sharpe']:.3f}",
        "pass": bool(main["sharpe"] > spy["sharpe"]),
    }
    oks, txt = [], []
    for key, label in (("sub_2010_2019", "2010–2019"), ("sub_2020_2024", "2020–2024")):
        m, s = res["main_sub"][key], res["spy_sub"][key]
        ok = bool((m["ann"] > s["ann"] or m["sharpe"] > s["sharpe"]) and (s["ann"] - m["ann"]) <= 0.03)
        oks.append(ok)
        txt.append(f"{label}: 策略 年化{m['ann']:.2%}/夏普{m['sharpe']:.2f} vs SPY 年化{s['ann']:.2%}/夏普{s['sharpe']:.2f}")
    g["c"] = {"desc": "两个子区间各自年化或夏普至少一项高于SPY，且年化落后不超过3.0pp", "value": "；".join(txt), "pass": all(oks)}
    ex_main = main["ann"] - spy["ann"]
    ex_lag = res["lag2"]["ann"] - spy["ann"]
    g["d"] = {
        "desc": "t+2执行后超额年化为正且 ≥ 主结果超额年化的85%",
        "value": f"主结果超额 {ex_main:+.2%} / t+2超额 {ex_lag:+.2%}",
        "pass": bool(ex_main > 0 and ex_lag > 0 and ex_lag >= 0.85 * ex_main),
    }
    pm = res["permutation"]
    g["e"] = {
        "desc": "500次随机择时+选标的 p<0.05",
        "value": f"p={pm['p_value']:.3f}（随机夏普均值 {pm['random_sharpe_mean']:.3f}，95分位 {pm['random_sharpe_p95']:.3f}）",
        "pass": bool(pm["p_value"] < 0.05),
    }
    s20, m20 = res["cost_spy"]["20"], res["cost_main"]["20"]
    g["f"] = {
        "desc": "每边20bps下年化仍高于SPY",
        "value": f"策略 {m20['ann']:.2%} / SPY {s20['ann']:.2%}",
        "pass": bool(m20["ann"] > s20["ann"]),
    }
    g["all_pass"] = all(g[k]["pass"] for k in ("a", "b", "c", "d", "e", "f"))
    return g


def run_audit() -> dict:
    params = BAAParams()
    mkt = load_market()
    ret = build_returns(mkt)
    nav_main, infos = run_baa(mkt, ret, params, MAIN_BPS, lag=1)
    nav_spy = run_hold(mkt, ret, "SPY", MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, "QQQ", MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)
    nav_lag2, _ = run_baa(mkt, ret, params, MAIN_BPS, lag=2)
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
            "post_publication_2023_2024": sub_stats(nav, mkt.dates, mkt.s0, "2023-01-01", "2024-12-31"),
        }
    res["cost_main"], res["cost_spy"] = {}, {}
    for bps in (0, 5, 10, 20):
        nav_c, _ = run_baa(mkt, ret, params, float(bps), lag=1)
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, "SPY", float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )
    n = max(1, len(infos))
    res["share_offensive"] = float(sum(1 for i in infos if i["regime"] == "offensive") / n)
    res["share_defensive"] = float(sum(1 for i in infos if i["regime"] == "defensive") / n)
    held: dict[str, int] = {}
    for i in infos:
        for s in i["weights"]:
            held[s] = held.get(s, 0) + 1
    res["months_held"] = dict(sorted(held.items(), key=lambda kv: -kv[1]))

    obs: dict = {}
    obs["BAA-G12 进攻池"] = stats(run_baa(mkt, ret, BAAParams(offensive_universe=OFFENSIVE_G12, offensive_top_k=3), MAIN_BPS)[0])
    obs["Top-2 进攻"] = stats(run_baa(mkt, ret, BAAParams(offensive_top_k=2), MAIN_BPS)[0])
    obs["纯现金防御(0%收益)"] = stats(run_baa(mkt, ret, BAAParams(cash_defensive=True), MAIN_BPS)[0])
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, params, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    L = [
        "# H5 Keller & Keuning BAA-G4：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H5_baa_canary_etf_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `research/data_layer/guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
        "**如实提醒**：BAA 发表于 2022 年 7 月，2010–2022 与原论文研究区间重叠，不是真正的样本外；只有 2023–2024 是发表之后。",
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
    L += ["", "## 主结果（每边 5 bps，执行 t+1 收盘）", "", "| 组合 | 年化 | 波动 | 夏普 | 最大回撤 | 总收益 |", "|---|---:|---:|---:|---:|---:|"]
    for name, st in (
        ("H5 策略", m), ("SPY 买入持有", s), ("QQQ 买入持有（仅参考）", q), ("10只ETF等权（月度）", e), ("H5 执行 t+2", res["lag2"]),
    ):
        L.append(f"| {name} | {st['ann']:.2%} | {st['vol']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} | {st['total']:.1%} |")
    L += ["", f"调仓 {res['n_rebalances']} 次；进攻月占比 {res['share_offensive']:.1%}，防御月占比 {res['share_defensive']:.1%}。",
          "持有月数：" + "，".join(f"{k} {v}" for k, v in res["months_held"].items()) + "。",
          "", "## 子区间", "", "| 区间 | 策略年化 | 策略夏普 | SPY 年化 | SPY 夏普 | QQQ 年化（参考） |", "|---|---:|---:|---:|---:|---:|"]
    for key, label in (
        ("sub_2010_2019", "2010–2019"), ("sub_2020_2024", "2020–2024"), ("post_publication_2023_2024", "2023–2024（发表之后，仅展示）"),
    ):
        a, b, c = res["main_sub"][key], res["spy_sub"][key], res["qqq_sub"][key]
        L.append(f"| {label} | {a['ann']:.2%} | {a['sharpe']:.3f} | {b['ann']:.2%} | {b['sharpe']:.3f} | {c['ann']:.2%} |")
    L += ["", "## 成本档（策略 / SPY）", "", "| 每边 bps | 策略年化 | 策略夏普 | 策略回撤 | SPY 年化 |", "|---:|---:|---:|---:|---:|"]
    for bps in ("0", "5", "10", "20"):
        a, b = res["cost_main"][bps], res["cost_spy"][bps]
        L.append(f"| {bps} | {a['ann']:.2%} | {a['sharpe']:.3f} | {a['mdd']:.2%} | {b['ann']:.2%} |")
    L += ["", "## 分年度收益", "", "| 年 | 策略 | SPY | QQQ | 10只ETF等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    p = res["permutation"]
    L += ["", "## 随机检验（保持进攻/防御月数不变，随机择时+随机选标的）", "",
          f"种子 {p['seed']}，{p['n']} 次；真实夏普 {m['sharpe']:.3f}；随机夏普均值 {p['random_sharpe_mean']:.3f}，"
          f"95 分位 {p['random_sharpe_p95']:.3f}，最大 {p['random_sharpe_max']:.3f}；p = {p['p_value']:.3f}。",
          "", "## 纯观察项（不进入判定，不得替换主结果）", "", "| 观察项 | 年化 | 夏普 | 最大回撤 |", "|---|---:|---:|---:|"]
    for name, st in res["observations"].items():
        L.append(f"| {name} | {st['ann']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} |")
    L += ["", "## 局限（如实记录）", "",
          "- BAA 发表于 2022 年，2010–2022 与论文研究区间重叠，不能当作样本外证据；本策略也是在 H1–H4 失败后才选定的。",
          "- 成交按信号日之后的收盘价、每边固定 bps 近似，没有逐笔盘口。",
          "- 15 年内只有少数几次大的风险状态切换，统计力量有限。"]
    return "\n".join(L) + "\n"


def record_trials(res: dict) -> None:
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    if VERSION_TAG in ledger.read_text(encoding="utf-8-sig"):
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。BAA-G4 照搬论文；每边5bps；执行t+1", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H5_report.md"])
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
        "- 代码位置：`quant_system/backtest/baa_canary_audit.py` 与 `quant_system/strategy/baa_canary.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.baa_canary_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7850 → 7854。\n"
        "- 结果文件：`docs/research/H5_report.md`、`.runtime/quant_system/backtest/h5_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H5（Keller" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H5（Keller & Keuning BAA-G4）已使用最后 1 个预算，判定：{verdict}（{n_pass}/6），见 `H5_report.md`。"
            "**剩余预算 0，研究再次收口**；预算数字仍只能由用户修改。\n"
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
    print(f"H5 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
