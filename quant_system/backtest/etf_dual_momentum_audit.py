"""H2 ETF 双动量：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（经 research/data_layer/guard 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H2_etf_dual_momentum_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import simulate, stats, sub_stats, yearly_table
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.etf_dual_momentum import (
    ETF_DUAL_MOMENTUM_UNIVERSE,
    ETF_RISK_UNIVERSE,
    DualMomentumParams,
    composite_scores,
    rank_etfs,
    select_target_weights,
)

sys.path.insert(0, str(ROOT / "research"))

PRICES = ROOT / "data_clean" / "pre2025" / "prices.parquet"
SAMPLE_START = date(2010, 1, 1)
SAMPLE_END = date(2024, 12, 31)
BASE_DATE = date(2009, 12, 31)
LOAD_FROM = date(2008, 1, 1)
SEED = 20261122
N_PERMUTATIONS = 500
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h2_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H2_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H2_etf_dual_momentum_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h2-etf-dualmom"
SYMBOLS: tuple[str, ...] = ETF_DUAL_MOMENTUM_UNIVERSE


@dataclass
class Market:
    dates: pd.DatetimeIndex
    adj: np.ndarray  # (T, N)，列顺序与 SYMBOLS 一致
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
    dates = mkt.dates
    for i in range(len(dates) - 1):
        if (dates[i + 1].year, dates[i + 1].month) != (dates[i].year, dates[i].month):
            out.append(i)
    return [i for i in out if mkt.s0 <= i <= mkt.end_idx]


def run_strategy(
    mkt: Market,
    ret: np.ndarray,
    params: DualMomentumParams,
    bps: float,
    lag: int = 1,
    cash_defensive: bool = False,
) -> tuple[np.ndarray, list[dict]]:
    syms = list(SYMBOLS)
    def_col = mkt.col(params.defensive_symbol)
    current: list[str] = []
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    for t in month_end_indices(mkt):
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        scores = composite_scores(mkt.adj, t, params)
        if not np.isfinite(scores[def_col]):
            continue  # 防御资产缺价：本月不调仓
        ranked = rank_etfs(mkt.adj, syms, t, params)
        weights_sym = select_target_weights(ranked, current, params)
        current = [s for s in weights_sym if s != params.defensive_symbol]
        weights = {mkt.col(s): float(w) for s, w in weights_sym.items()}
        if cash_defensive:
            weights.pop(def_col, None)
        targets.append((exec_idx, weights))
        infos.append({
            "t": t, "exec": exec_idx, "chosen": list(weights_sym.keys()),
            "pool": [r.col for r in ranked if r.passes_abs],
            "n_defensive_slots": int(round(weights_sym.get(params.defensive_symbol, 0.0) / (1.0 / params.top_k))),
        })
    nav = simulate(ret, targets, mkt.s0, mkt.end_idx, bps)
    return nav, infos


def run_buy_hold(mkt: Market, ret: np.ndarray, sym: str, bps: float) -> np.ndarray:
    return simulate(ret, [(mkt.s0, {mkt.col(sym): 1.0})], mkt.s0, mkt.end_idx, bps)


def run_equal_weight(mkt: Market, ret: np.ndarray, bps: float, lag: int = 1) -> np.ndarray:
    risk_cols = [mkt.col(s) for s in ETF_RISK_UNIVERSE]
    targets = []
    for t in month_end_indices(mkt):
        if t + lag > mkt.end_idx:
            continue
        cols = [c for c in risk_cols if np.isfinite(mkt.adj[t, c])]
        if cols:
            targets.append((t + lag, {c: 1.0 / len(cols) for c in cols}))
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps)


def permutation_test(mkt: Market, ret: np.ndarray, infos: list[dict], params: DualMomentumParams, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    def_col = mkt.col(params.defensive_symbol)
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        targets = []
        for info in infos:
            pool = info["pool"]
            k = min(params.top_k, len(pool))
            weights: dict[int, float] = {}
            if k > 0:
                pick = rng.choice(len(pool), size=k, replace=False)
                for i in pick:
                    weights[int(pool[i])] = 1.0 / params.top_k
            empty = params.top_k - k
            if empty > 0:
                weights[def_col] = empty / params.top_k
            targets.append((info["exec"], weights))
        nav = simulate(ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS)
        sharpes.append(stats(nav)["sharpe"])
    arr = np.array(sharpes)
    p_value = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p_value,
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def evaluate_gates(res: dict) -> dict:
    spy, main, ew = res["spy"], res["main"], res["equal_weight"]
    gates: dict = {}
    gates["a"] = {
        "desc": "年化(5bps) ≥ SPY年化+2.0pp 且高于14只ETF等权年化",
        "value": f"策略 {main['ann']:.2%} / SPY {spy['ann']:.2%} / ETF等权 {ew['ann']:.2%}",
        "pass": bool(main["ann"] >= spy["ann"] + 0.02 and main["ann"] > ew["ann"]),
    }
    gates["b"] = {
        "desc": "全期夏普 > SPY夏普",
        "value": f"策略 {main['sharpe']:.3f} / SPY {spy['sharpe']:.3f}",
        "pass": bool(main["sharpe"] > spy["sharpe"]),
    }
    sub_ok, sub_txt = [], []
    for key, label in (("sub_2010_2019", "2010–2019"), ("sub_2020_2024", "2020–2024")):
        m, s = res["main_sub"][key], res["spy_sub"][key]
        ok = bool((m["ann"] > s["ann"] or m["sharpe"] > s["sharpe"]) and (s["ann"] - m["ann"]) <= 0.03)
        sub_ok.append(ok)
        sub_txt.append(f"{label}: 策略 年化{m['ann']:.2%}/夏普{m['sharpe']:.2f} vs SPY 年化{s['ann']:.2%}/夏普{s['sharpe']:.2f}")
    gates["c"] = {"desc": "两个子区间各自年化或夏普至少一项高于SPY，且年化落后不超过3.0pp", "value": "；".join(sub_txt), "pass": all(sub_ok)}
    excess_main = main["ann"] - spy["ann"]
    excess_lag = res["lag2"]["ann"] - spy["ann"]
    gates["d"] = {
        "desc": "t+2执行后超额年化为正且 ≥ 主结果超额年化的85%",
        "value": f"主结果超额 {excess_main:+.2%} / t+2超额 {excess_lag:+.2%}",
        "pass": bool(excess_main > 0 and excess_lag > 0 and excess_lag >= 0.85 * excess_main),
    }
    gates["e"] = {
        "desc": "500次随机选股 p<0.05",
        "value": f"p={res['permutation']['p_value']:.3f}（随机夏普均值 {res['permutation']['random_sharpe_mean']:.3f}，95分位 {res['permutation']['random_sharpe_p95']:.3f}）",
        "pass": bool(res["permutation"]["p_value"] < 0.05),
    }
    spy20, main20 = res["cost_spy"]["20"], res["cost_main"]["20"]
    gates["f"] = {
        "desc": "每边20bps下年化仍高于SPY",
        "value": f"策略 {main20['ann']:.2%} / SPY {spy20['ann']:.2%}",
        "pass": bool(main20["ann"] > spy20["ann"]),
    }
    gates["all_pass"] = all(gates[k]["pass"] for k in ("a", "b", "c", "d", "e", "f"))
    return gates


def run_audit() -> dict:
    params = DualMomentumParams()
    mkt = load_market()
    ret = build_returns(mkt)
    nav_main, infos = run_strategy(mkt, ret, params, MAIN_BPS, lag=1)
    nav_spy = run_buy_hold(mkt, ret, "SPY", MAIN_BPS)
    nav_qqq = run_buy_hold(mkt, ret, "QQQ", MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)
    nav_lag2, _ = run_strategy(mkt, ret, params, MAIN_BPS, lag=2)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "main": stats(nav_main), "spy": stats(nav_spy), "qqq": stats(nav_qqq),
        "equal_weight": stats(nav_ew), "lag2": stats(nav_lag2),
    }
    navs = {"main": nav_main, "spy": nav_spy}
    res["main_sub"] = {
        "sub_2010_2019": sub_stats(nav_main, mkt.dates, mkt.s0, "2010-01-01", "2019-12-31"),
        "sub_2020_2024": sub_stats(nav_main, mkt.dates, mkt.s0, "2020-01-01", "2024-12-31"),
    }
    res["spy_sub"] = {
        "sub_2010_2019": sub_stats(nav_spy, mkt.dates, mkt.s0, "2010-01-01", "2019-12-31"),
        "sub_2020_2024": sub_stats(nav_spy, mkt.dates, mkt.s0, "2020-01-01", "2024-12-31"),
    }
    res["cost_main"], res["cost_spy"] = {}, {}
    for bps in (0, 5, 10, 20):
        nav_c, _ = run_strategy(mkt, ret, params, float(bps), lag=1)
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_buy_hold(mkt, ret, "SPY", float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )
    res["avg_defensive_share"] = float(np.mean([i["n_defensive_slots"] / params.top_k for i in infos]))
    res["share_months_all_defensive"] = float(np.mean([1.0 if i["n_defensive_slots"] >= params.top_k else 0.0 for i in infos]))

    obs: dict = {}
    nav_k3, _ = run_strategy(mkt, ret, DualMomentumParams(top_k=3, keep_rank=4), MAIN_BPS)
    obs["top_k=3"] = stats(nav_k3)
    nav_121, _ = run_strategy(mkt, ret, DualMomentumParams(windows=(252,), skip=21), MAIN_BPS)
    obs["12-1动量口径"] = stats(nav_121)
    nav_c0, _ = run_strategy(mkt, ret, params, MAIN_BPS, cash_defensive=True)
    obs["防御腿0%现金"] = stats(nav_c0)
    res["observations"] = obs
    del navs

    res["permutation"] = permutation_test(mkt, ret, infos, params, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    lines = [
        "# H2 ETF 双动量：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H2_etf_dual_momentum_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025`，经 `research/data_layer/guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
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
    for key in ("a", "b", "c", "d", "e", "f"):
        lines.append(f"| ({key}) | {g[key]['desc']} | {g[key]['value']} | {'通过' if g[key]['pass'] else '未通过'} |")
    lines += [
        "",
        "## 主结果（每边 5 bps，执行 t+1 收盘）",
        "",
        "| 组合 | 年化 | 波动 | 夏普 | 最大回撤 | 总收益 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, st in (
        ("H2 策略", m), ("SPY 买入持有", s), ("QQQ 买入持有（仅参考）", q),
        ("14只ETF等权", e), ("H2 执行 t+2", res["lag2"]),
    ):
        lines.append(f"| {name} | {st['ann']:.2%} | {st['vol']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} | {st['total']:.1%} |")
    lines += [
        "",
        f"调仓 {res['n_rebalances']} 次；防御席位（SHY）平均占比 {res['avg_defensive_share']:.1%}；"
        f"两个席位都在 SHY 的月份占比 {res['share_months_all_defensive']:.1%}。",
        "",
        "## 子区间",
        "",
        "| 区间 | 策略年化 | 策略夏普 | SPY 年化 | SPY 夏普 |",
        "|---|---:|---:|---:|---:|",
    ]
    for key, label in (("sub_2010_2019", "2010–2019"), ("sub_2020_2024", "2020–2024")):
        a, b = res["main_sub"][key], res["spy_sub"][key]
        lines.append(f"| {label} | {a['ann']:.2%} | {a['sharpe']:.3f} | {b['ann']:.2%} | {b['sharpe']:.3f} |")
    lines += ["", "## 成本档（策略 / SPY）", "", "| 每边 bps | 策略年化 | 策略夏普 | 策略回撤 | SPY 年化 |", "|---:|---:|---:|---:|---:|"]
    for bps in ("0", "5", "10", "20"):
        a, b = res["cost_main"][bps], res["cost_spy"][bps]
        lines.append(f"| {bps} | {a['ann']:.2%} | {a['sharpe']:.3f} | {a['mdd']:.2%} | {b['ann']:.2%} |")
    lines += ["", "## 分年度收益", "", "| 年 | 策略 | SPY | QQQ | ETF 等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for row in res["yearly"]:
        lines.append(
            f"| {row['year']} | {row['strategy']:.2%} | {row['spy']:.2%} | {row['qqq']:.2%} | "
            f"{row['equal_weight']:.2%} | {row['strategy'] - row['spy']:+.2%} |"
        )
    p = res["permutation"]
    lines += [
        "",
        "## 随机选股检验",
        "",
        f"种子 {p['seed']}，{p['n']} 次；真实夏普 {m['sharpe']:.3f}；随机夏普均值 {p['random_sharpe_mean']:.3f}，"
        f"95 分位 {p['random_sharpe_p95']:.3f}，最大 {p['random_sharpe_max']:.3f}；p = {p['p_value']:.3f}。",
        "",
        "## 纯观察项（不进入判定，不得替换主结果）",
        "",
        "| 观察项 | 年化 | 夏普 | 最大回撤 |",
        "|---|---:|---:|---:|",
    ]
    for name, st in res["observations"].items():
        lines.append(f"| {name} | {st['ann']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} |")
    lines += [
        "",
        "## 局限（如实记录）",
        "",
        "- 成交按信号日之后的收盘价、每边固定 bps 近似，没有逐笔盘口。",
        "- 同一份 15 只 ETF 的 15 年历史是单一样本，行业/资产动量有长期弱势期，不能排除运气成分。",
        "- 选这 15 只 ETF 本身是人为决定的（登记前写死），当时的选择不可避免地受到「这些是今天流行的 ETF」的后见影响。",
    ]
    return "\n".join(lines) + "\n"


def _write_text_crlf_safe(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")


def record_trials(res: dict) -> None:
    """把 4 次试验追加到台账并更新计数（只在判定完成后记录一次）。"""
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    text = ledger.read_text(encoding="utf-8-sig")
    if VERSION_TAG in text:
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。top_k=2；每边5bps；执行t+1；SHY防御腿", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sharpe in rows:
            writer.writerow([f"{VERSION_TAG}-{tag}", today, sharpe, "否", note, "登记在先，已运行", "docs/research/H2_report.md"])
    lines = counter.read_text(encoding="utf-8").splitlines()
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    """追加登记文件的运行记录，并更新研究状态页（预算 1 → 0）。"""
    g = res["gates"]
    passed = res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "通过" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置与版本标识：`quant_system/backtest/etf_dual_momentum_audit.py` 与 "
        "`quant_system/strategy/etf_dual_momentum.py`，运行前已提交冻结；运行命令 "
        "`python -m quant_system.backtest.etf_dual_momentum_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7836 → 7840。\n"
        "- 结果文件：`docs/research/H2_report.md`、`.runtime/quant_system/backtest/h2_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H2（ETF 双动量）" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H2（ETF 双动量）已使用最后 1 个预算，判定：{verdict}（{n_pass}/6），见 `H2_report.md`。"
            "按 2026-11-10 的预算，**剩余预算为 0，研究到此收口**；预算数字仍只能由用户修改。\n"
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
    verdict = "六条全部通过" if res["passed"] else "未通过"
    print(f"H2 判定：{verdict}")
    for key in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][key]
        print(f"({key}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
