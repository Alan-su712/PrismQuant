"""H8 PIT 标普500 日频 RSI(2) 超跌反转：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（经 research/data_layer/guard 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H8_pit_short_term_reversal_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import datetime

import numpy as np
import pandas as pd

from quant_system.backtest.pit_fip_momentum_audit import (
    evaluate_gates,
    load_market_with_qqq,
    run_equal_weight,
    run_hold,
)
from quant_system.backtest.pit_momentum_audit import (
    Market,
    build_returns,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.backtest.pit_momentum_audit import SAMPLE_END, SAMPLE_START
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_short_term_reversal import (
    ReversalParams,
    compute_indicators,
    rank_reversal_entries,
    uptrend_eligible_cols,
)

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261128
N_PERMUTATIONS = 500
N_BONFERRONI = 8
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h8_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H8_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H8_pit_short_term_reversal_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h8-pit-rsi2"


def member_matrix(mkt: Market) -> np.ndarray:
    """(T, N) 布尔：点时成分股资格，与 Market.member_at 同一定义（start <= day < end）。"""
    mat = np.zeros(mkt.adj.shape, dtype=bool)
    dates = mkt.dates.values
    for col, start, end in mkt.member_spans:
        lo = int(np.searchsorted(dates, np.datetime64(start), side="left"))
        hi = int(np.searchsorted(dates, np.datetime64(end), side="left"))
        mat[lo:hi, col] = True
    return mat


def run_reversal(
    mkt: Market,
    ret: np.ndarray,
    ind: dict[str, np.ndarray],
    member: np.ndarray,
    params: ReversalParams,
    bps: float,
    lag: int = 1,
    rng: np.random.Generator | None = None,
    schedule: dict[int, int] | None = None,
    elig_by_t: dict[int, np.ndarray] | None = None,
) -> dict:
    """逐日精确净值模拟。rng 为 None 时用真实规则，否则按 schedule 每天随机选同数量的合格标的。"""
    s0, end = mkt.s0, mkt.end_idx
    cost = bps / 10_000.0
    nav_series = np.empty(end - s0 + 1)
    nav_series[0] = 1.0
    cash = 1.0
    pos: dict[int, list[float]] = {}  # col -> [value, entry_exec_idx]
    pend_buy: dict[int, list[int]] = {}
    pend_sell: dict[int, list[int]] = {}
    selling: set[int] = set()
    out_sched: dict[int, int] = {}
    hold_days: list[int] = []
    invested: list[float] = []
    traded_frac = 0.0
    n_trades = 0
    spy = mkt.spy_col

    def signal(t: int) -> None:
        exec_idx = t + lag
        if exec_idx > end:
            return
        for c, p in pos.items():
            if c in selling:
                continue
            if t - p[1] >= params.max_hold_days - 1 or bool(ind["above_exit"][t, c]):
                pend_sell.setdefault(exec_idx, []).append(c)
                selling.add(c)
        pending = [c for v in pend_buy.values() for c in v]
        slots = params.max_positions - (len(pos) - len(selling) + len(pending))
        if slots <= 0:
            return
        held = set(pos) | set(pending)
        if rng is None:
            ranked, _ = rank_reversal_entries(mkt.adj, ind, member[t], t, held, params)
            take = ranked[:slots]
        else:
            avail = [int(c) for c in (elig_by_t[t] if elig_by_t is not None else []) if int(c) not in held]
            m = min(int((schedule or {}).get(t, 0)), slots, len(avail))
            take = [int(avail[i]) for i in rng.choice(len(avail), size=m, replace=False)] if m > 0 else []
        if take:
            out_sched[t] = len(take)
            pend_buy.setdefault(exec_idx, []).extend(take)

    signal(s0)
    for idx in range(s0 + 1, end + 1):
        r = ret[idx]
        for c, p in pos.items():
            p[0] *= 1.0 + r[c]
        if params.idle_in_spy:
            cash *= 1.0 + r[spy]
        nav_pre = cash + sum(p[0] for p in pos.values())
        for c in pend_sell.pop(idx, []):
            v, entry = pos.pop(c)
            selling.discard(c)
            proceeds = v * (1.0 - cost)
            if params.idle_in_spy:
                proceeds *= 1.0 - cost
            cash += proceeds
            traded_frac += v / nav_pre
            hold_days.append(idx - int(entry))
        buys = pend_buy.pop(idx, [])
        if buys:
            nav = cash + sum(p[0] for p in pos.values())
            for c in buys:
                if not np.isfinite(mkt.adj[idx, c]) or c in pos:
                    continue
                spend = min(params.slot_pct * nav, cash)
                if spend <= 1e-12:
                    continue
                cash -= spend
                if params.idle_in_spy:
                    cash = max(0.0, cash - spend * cost)
                pos[c] = [spend * (1.0 - cost), float(idx)]
                traded_frac += spend / nav_pre
                n_trades += 1
        nav_now = cash + sum(p[0] for p in pos.values())
        nav_series[idx - s0] = nav_now
        invested.append(sum(p[0] for p in pos.values()) / nav_now if nav_now > 0 else 0.0)
        signal(idx)
    years = (end - s0) / 252.0
    return {
        "nav": nav_series,
        "schedule": out_sched,
        "n_trades": n_trades,
        "avg_hold_days": float(np.mean(hold_days)) if hold_days else 0.0,
        "avg_invested": float(np.mean(invested)) if invested else 0.0,
        "annual_turnover": float(traded_frac / 2.0 / years),
    }


def permutation_test(mkt, ret, ind, member, params, schedule, elig_by_t, real_sharpe: float) -> dict:
    rng = np.random.default_rng(SEED)
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        sim = run_reversal(mkt, ret, ind, member, params, MAIN_BPS, 1, rng=rng, schedule=schedule, elig_by_t=elig_by_t)
        sharpes.append(stats(sim["nav"])["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p, "p_bonferroni": float(min(1.0, p * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    params = ReversalParams()
    mkt, qqq_col = load_market_with_qqq()
    ret = build_returns(mkt, 0.0)
    ind = compute_indicators(mkt.adj, mkt.dollar_volume, params)
    member = member_matrix(mkt)
    main = run_reversal(mkt, ret, ind, member, params, MAIN_BPS, 1)
    lag2 = run_reversal(mkt, ret, ind, member, params, MAIN_BPS, 2)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, qqq_col, MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)
    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "main": stats(main["nav"]), "spy": stats(nav_spy), "qqq": stats(nav_qqq),
        "equal_weight": stats(nav_ew), "lag2": stats(lag2["nav"]),
        "n_trades": main["n_trades"], "avg_hold_days": main["avg_hold_days"],
        "avg_invested": main["avg_invested"], "annual_turnover": main["annual_turnover"],
    }
    for name, nav in (("main_sub", main["nav"]), ("spy_sub", nav_spy), ("qqq_sub", nav_qqq)):
        res[name] = {
            "sub_2010_2019": sub_stats(nav, mkt.dates, mkt.s0, "2010-01-01", "2019-12-31"),
            "sub_2020_2024": sub_stats(nav, mkt.dates, mkt.s0, "2020-01-01", "2024-12-31"),
        }
    res["cost_main"], res["cost_spy"] = {}, {}
    for bps in (0, 5, 10, 20):
        nav_c = main["nav"] if bps == 5 else run_reversal(mkt, ret, ind, member, params, float(bps), 1)["nav"]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": main["nav"], "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )
    obs: dict = {}
    obs["RSI(2)<5"] = stats(run_reversal(mkt, ret, ind, member, ReversalParams(rsi_entry=5.0), MAIN_BPS)["nav"])
    obs["最多5仓(每仓20%)"] = stats(
        run_reversal(mkt, ret, ind, member, ReversalParams(max_positions=5, slot_pct=0.20), MAIN_BPS)["nav"]
    )
    obs["闲置现金放入SPY"] = stats(
        run_reversal(mkt, ret, ind, member, ReversalParams(idle_in_spy=True), MAIN_BPS)["nav"]
    )
    res["observations"] = obs

    elig_by_t = {t: uptrend_eligible_cols(mkt.adj, ind, member[t], t, params) for t in range(mkt.s0, mkt.end_idx + 1)}
    res["permutation"] = permutation_test(
        mkt, ret, ind, member, params, main["schedule"], elig_by_t, res["main"]["sharpe"]
    )
    res["gates"] = evaluate_gates(res)
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e, q = res["main"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    L = [
        "# H8 PIT 标普500 日频 RSI(2) 超跌反转：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H8_pit_short_term_reversal_registration.md`（登记先于运行，运行后没有改过参数）。",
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
    for k in ("a", "b", "c", "d", "e", "f"):
        L.append(f"| ({k}) | {g[k]['desc']} | {g[k]['value']} | {'通过' if g[k]['pass'] else '未通过'} |")
    note = "（**在多重检验校正下不显著**）" if g["e"]["pass"] and p["p_bonferroni"] >= 0.05 else ""
    L += ["", f"多重检验：原始 p = {p['p_value']:.3f}；保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（每边 5 bps，t+1 执行）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H8 RSI(2) 反转 | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| PIT 标普500 等权 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "",
        f"交易 {res['n_trades']} 笔；平均持有 {res['avg_hold_days']:.1f} 个交易日；平均仓位占净值 {res['avg_invested']:.1%}；"
        f"年换手（单边）{res['annual_turnover']:.1f} 倍。",
        "", "## 成本敏感性（每边 bps）", "", "| bps | 策略年化 | 策略夏普 | SPY 年化 |", "|---:|---:|---:|---:|",
    ]
    for b in ("0", "5", "10", "20"):
        L.append(f"| {b} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | PIT等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 随机检验（同日同数量随机挑上升趋势合格股）", "",
          f"种子 {p['seed']}，{p['n']} 次；真实夏普 {m['sharpe']:.3f}；随机夏普均值 {p['random_sharpe_mean']:.3f}，"
          f"95 分位 {p['random_sharpe_p95']:.3f}，最大 {p['random_sharpe_max']:.3f}；p = {p['p_value']:.3f}。",
          "", "## 纯观察项（不进入判定，不得替换主结果）", "", "| 观察项 | 年化 | 夏普 | 最大回撤 |", "|---|---:|---:|---:|"]
    for name, st in res["observations"].items():
        L.append(f"| {name} | {st['ann']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} |")
    L += ["", "## 局限（如实记录）", "",
          "- 本方案是 H1–H7 之后的第 8 次尝试，累计检验次数多，选择方向存在后见偏差。",
          "- 成交按信号日之后的收盘价、每边固定 bps 近似，没有逐笔盘口；日频反转的真实滑点可能高于 5 bps。",
          "- 退市标的按数据里最后一笔真实价格计价，没有额外退市冲击。"]
    return "\n".join(L) + "\n"


def record_trials(res: dict) -> None:
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    if VERSION_TAG in ledger.read_text(encoding="utf-8-sig"):
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。RSI(2)<10、上升趋势、10仓、SMA5出场；每边5bps；执行t+1；PIT标普500", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H8_report.md"])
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
        "- 代码位置：`quant_system/backtest/pit_short_term_reversal_audit.py` 与 `quant_system/strategy/pit_short_term_reversal.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.pit_short_term_reversal_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7862 → 7866。\n"
        "- 结果文件：`docs/research/H8_report.md`、`.runtime/quant_system/backtest/h8_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H8（PIT 标普500" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H8（PIT 标普500 日频 RSI(2) 反转）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H8_report.md`。"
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
    print(f"H8 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} turnover={res['annual_turnover']:.1f} trades={res['n_trades']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
