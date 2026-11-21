"""H1 点时 S&P 500 波动率调整动量：严格回测与六项判定（登记在先、只运行一次）。

数据只来自 data_clean/pre2025（经 research/data_layer/guard 封死在 2024-12-31），绝不读取 holdout/。
登记文件：docs/research/H1_pit_vol_adj_momentum_registration.md。
"""

from __future__ import annotations

import csv
import json
import math
import sys
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_momentum import (
    MomentumParams,
    inverse_vol_weights,
    market_scale,
    rank_candidates,
    select_holdings,
)

sys.path.insert(0, str(ROOT / "research"))

DATA_DIR = ROOT / "data_clean" / "pre2025"
PRICES = DATA_DIR / "prices.parquet"
MEMBERS = DATA_DIR / "membership_intervals.parquet"
SAMPLE_START = date(2010, 1, 1)
SAMPLE_END = date(2024, 12, 31)
BASE_DATE = date(2009, 12, 31)
LOAD_FROM = date(2008, 1, 1)
SEED = 20261121
N_PERMUTATIONS = 500
DELIST_GAP = 10
DELIST_SHOCK = -0.30
MAIN_BPS = 5.0
RESULT_PATH = BACKTEST_DIR / "h1_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H1_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H1_pit_vol_adj_momentum_registration.md"
VERSION_TAG = "h1-pit-volmom"


@dataclass
class Market:
    dates: pd.DatetimeIndex
    tickers: list[str]
    adj: np.ndarray          # (T, N) 含 NaN
    dollar_volume: np.ndarray
    member_spans: list[tuple[int, pd.Timestamp, pd.Timestamp]]
    spy_col: int
    shy_col: int
    s0: int                  # 2009-12-31 所在行
    end_idx: int             # 2024-12-31 所在行

    def member_at(self, t: int) -> np.ndarray:
        day = self.dates[t]
        mask = np.zeros(len(self.tickers), dtype=bool)
        for col, start, end in self.member_spans:
            if start <= day < end:
                mask[col] = True
        return mask


def load_market() -> Market:
    import duckdb
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)  # 超过上限直接抛错，不静默丢行
    con = duckdb.connect()
    spans = con.execute(
        'SELECT ticker, CAST(start AS DATE) AS s, CAST("end" AS DATE) AS e FROM read_parquet(?) '
        'WHERE "end" IS NULL OR "end" >= TIMESTAMP \'2009-01-01\'',
        [str(MEMBERS)],
    ).df()
    tickers = sorted(set(spans["ticker"].astype(str)) | {"SPY", "SHY"})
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
    spy_dates = frame.loc[frame["ticker"] == "SPY", "d"].sort_values().unique()
    dates = pd.DatetimeIndex(spy_dates)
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
    return Market(
        dates=dates, tickers=tickers, adj=adj.to_numpy(float),
        dollar_volume=(close * volume).to_numpy(float), member_spans=member_spans,
        spy_col=col_of["SPY"], shy_col=col_of["SHY"], s0=s0, end_idx=end_idx,
    )


def build_returns(mkt: Market, delist_shock: float = DELIST_SHOCK) -> np.ndarray:
    """日收益矩阵：缺价日沿用上一笔价格；连续缺价满 10 日且此后再无报价的标的，第 11 日记退市冲击。"""
    adj = pd.DataFrame(mkt.adj)
    filled = adj.ffill()
    ret = np.array(
        filled.pct_change().replace([np.inf, -np.inf], np.nan).fillna(0.0).to_numpy(float), dtype=float, copy=True
    )
    total = ret.shape[0]
    for col in range(mkt.adj.shape[1]):
        valid = np.flatnonzero(np.isfinite(mkt.adj[:, col]))
        if len(valid) == 0:
            continue
        last = int(valid[-1])
        hit = last + DELIST_GAP + 1
        if hit <= total - 1:
            ret[hit, col] = delist_shock
    return ret


def month_end_indices(mkt: Market) -> list[int]:
    out = []
    dates = mkt.dates
    for i in range(len(dates) - 1):
        if (dates[i + 1].year, dates[i + 1].month) != (dates[i].year, dates[i].month):
            out.append(i)
    return [i for i in out if i >= mkt.s0 and i <= mkt.end_idx]


def simulate(
    ret: np.ndarray,
    targets: list[tuple[int, dict[int, float]]],
    start_idx: int,
    end_idx: int,
    bps: float,
    shy_col: int | None = None,
) -> np.ndarray:
    """按目标权重与每边 bps 成本逐段滚动净值（持仓随收益漂移，调仓日收盘成交）。"""
    nav_series = np.empty(end_idx - start_idx + 1)
    nav_series[0] = 1.0
    values: dict[int, float] = {}
    cash = 1.0
    seg_start = start_idx
    events = sorted([t for t in targets if start_idx <= t[0] <= end_idx], key=lambda x: x[0])
    for exec_idx, weights in events + [(end_idx, None)]:
        if exec_idx > seg_start:
            cols = list(values.keys())
            lo, hi = seg_start + 1 - start_idx, exec_idx - start_idx + 1
            if cols:
                seg = ret[seg_start + 1 : exec_idx + 1][:, cols]
                growth = np.cumprod(1.0 + seg, axis=0) * np.array([values[c] for c in cols])
                nav_series[lo:hi] = cash + growth.sum(axis=1)
                values = dict(zip(cols, growth[-1].tolist()))
            else:
                nav_series[lo:hi] = cash
        if weights is not None:
            nav = cash + sum(values.values())
            w = dict(weights)
            if shy_col is not None:
                rest = max(0.0, 1.0 - sum(w.values()))
                if rest > 1e-12:
                    w[shy_col] = w.get(shy_col, 0.0) + rest
            target_vals = {c: wi * nav for c, wi in w.items()}
            union = set(values) | set(target_vals)
            turnover = sum(abs(target_vals.get(c, 0.0) - values.get(c, 0.0)) for c in union)
            nav_after = nav - turnover * bps / 10_000.0
            values = {c: wi * nav_after for c, wi in w.items()}
            cash = nav_after - sum(values.values())
            nav_series[exec_idx - start_idx] = nav_after
        seg_start = exec_idx
    return nav_series


def stats(nav: np.ndarray) -> dict:
    rets = nav[1:] / nav[:-1] - 1.0
    n = len(rets)
    ann = float(nav[-1] ** (252.0 / n) - 1.0) if n > 0 and nav[-1] > 0 else float("nan")
    vol = float(rets.std(ddof=1) * math.sqrt(252)) if n > 1 else float("nan")
    sharpe = float(rets.mean() / rets.std(ddof=1) * math.sqrt(252)) if n > 1 and rets.std(ddof=1) > 0 else 0.0
    peak = np.maximum.accumulate(nav)
    mdd = float((nav / peak - 1.0).min())
    return {"ann": ann, "vol": vol, "sharpe": sharpe, "mdd": mdd, "total": float(nav[-1] - 1.0), "days": n}


def sub_stats(nav: np.ndarray, dates: pd.DatetimeIndex, start_idx: int, a: str, b: str) -> dict:
    seg_dates = dates[start_idx : start_idx + len(nav)]
    mask = (seg_dates >= pd.Timestamp(a)) & (seg_dates <= pd.Timestamp(b))
    idx = np.flatnonzero(mask)
    if len(idx) < 2:
        return {}
    first = idx[0] - 1 if idx[0] > 0 else idx[0]
    part = nav[first : idx[-1] + 1]
    return stats(part / part[0])


def yearly_table(navs: dict[str, np.ndarray], dates: pd.DatetimeIndex, start_idx: int) -> list[dict]:
    seg_dates = dates[start_idx : start_idx + len(next(iter(navs.values())))]
    rows = []
    for year in range(SAMPLE_START.year, SAMPLE_END.year + 1):
        idx = np.flatnonzero(seg_dates.year == year)
        if len(idx) == 0:
            continue
        row = {"year": year}
        for name, nav in navs.items():
            prev = nav[idx[0] - 1] if idx[0] > 0 else nav[0]
            row[name] = float(nav[idx[-1]] / prev - 1.0)
        rows.append(row)
    return rows


def run_strategy(
    mkt: Market,
    ret: np.ndarray,
    params: MomentumParams,
    bps: float,
    lag: int = 1,
    shy: bool = False,
) -> tuple[np.ndarray, list[tuple[int, dict[int, float]]], list[dict]]:
    current: list[int] = []
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    for t in month_end_indices(mkt):
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        member = mkt.member_at(t)
        scale = market_scale(mkt.adj[:, mkt.spy_col], t, params)
        cands = rank_candidates(mkt.adj, mkt.dollar_volume, member, t, params)
        weights: dict[int, float] = {}
        chosen: list[int] = []
        if scale > 0.0 and cands:
            chosen = select_holdings(cands, current, params)
            by_col = {c.col: c for c in cands}
            w = inverse_vol_weights([by_col[c].vol for c in chosen], params) * scale
            weights = {c: float(x) for c, x in zip(chosen, w) if x > 0}
        current = list(weights.keys())
        targets.append((exec_idx, weights))
        infos.append({
            "t": t, "exec": exec_idx, "scale": scale, "n_eligible": len(cands),
            "pool": [(c.col, c.vol) for c in cands], "chosen": chosen,
        })
    nav = simulate(ret, targets, mkt.s0, mkt.end_idx, bps, shy_col=mkt.shy_col if shy else None)
    return nav, targets, infos


def run_spy(mkt: Market, ret: np.ndarray, bps: float) -> np.ndarray:
    return simulate(ret, [(mkt.s0, {mkt.spy_col: 1.0})], mkt.s0, mkt.end_idx, bps)


def run_equal_weight(mkt: Market, ret: np.ndarray, bps: float, lag: int = 1) -> np.ndarray:
    targets = []
    for t in month_end_indices(mkt):
        if t + lag > mkt.end_idx:
            continue
        member = mkt.member_at(t) & np.isfinite(mkt.adj[t])
        cols = np.flatnonzero(member)
        if len(cols) == 0:
            continue
        targets.append((t + lag, {int(c): 1.0 / len(cols) for c in cols}))
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps)


def permutation_test(
    mkt: Market, ret: np.ndarray, infos: list[dict], params: MomentumParams, real_sharpe: float,
) -> dict:
    rng = np.random.default_rng(SEED)
    sharpes = []
    for _ in range(N_PERMUTATIONS):
        targets = []
        for info in infos:
            pool = info["pool"]
            if info["scale"] <= 0.0 or not pool:
                targets.append((info["exec"], {}))
                continue
            k = min(params.top_k, len(pool))
            pick = rng.choice(len(pool), size=k, replace=False)
            cols = [pool[i][0] for i in pick]
            vols = [pool[i][1] for i in pick]
            w = inverse_vol_weights(vols, params) * info["scale"]
            targets.append((info["exec"], {c: float(x) for c, x in zip(cols, w) if x > 0}))
        nav = simulate(ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS)
        sharpes.append(stats(nav)["sharpe"])
    arr = np.array(sharpes)
    p_value = float((arr >= real_sharpe).sum() / len(arr))
    return {
        "n": len(arr), "seed": SEED, "p_value": p_value,
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def evaluate_gates(res: dict) -> dict:
    spy, main, ew = res["spy"], res["main"], res["equal_weight"]
    gates = {}
    gates["a"] = {
        "desc": "年化(5bps) ≥ SPY年化+2.0pp 且高于PIT等权年化",
        "value": f"策略 {main['ann']:.2%} / SPY {spy['ann']:.2%} / PIT等权 {ew['ann']:.2%}",
        "pass": bool(main["ann"] >= spy["ann"] + 0.02 and main["ann"] > ew["ann"]),
    }
    gates["b"] = {
        "desc": "全期夏普 > SPY夏普",
        "value": f"策略 {main['sharpe']:.3f} / SPY {spy['sharpe']:.3f}",
        "pass": bool(main["sharpe"] > spy["sharpe"]),
    }
    sub_ok = []
    sub_txt = []
    for key, label in (("sub_2010_2019", "2010–2019"), ("sub_2020_2024", "2020–2024")):
        m, s = res["main_sub"][key], res["spy_sub"][key]
        ok = bool(m["ann"] > s["ann"] or m["sharpe"] > s["sharpe"])
        sub_ok.append(ok)
        sub_txt.append(f"{label}: 策略 年化{m['ann']:.2%}/夏普{m['sharpe']:.2f} vs SPY 年化{s['ann']:.2%}/夏普{s['sharpe']:.2f}")
    gates["c"] = {"desc": "两个子区间各自年化或夏普至少一项高于SPY", "value": "；".join(sub_txt), "pass": all(sub_ok)}
    excess_main = main["ann"] - spy["ann"]
    excess_lag = res["lag2"]["ann"] - spy["ann"]
    gates["d"] = {
        "desc": "t+2执行后超额年化 ≥ 主结果超额年化的85%",
        "value": f"主结果超额 {excess_main:+.2%} / t+2超额 {excess_lag:+.2%}",
        "pass": bool(excess_main > 0 and excess_lag >= 0.85 * excess_main),
    }
    gates["e"] = {
        "desc": "500次随机选股 p<0.05",
        "value": f"p={res['permutation']['p_value']:.3f}（随机夏普均值 {res['permutation']['random_sharpe_mean']:.3f}，95分位 {res['permutation']['random_sharpe_p95']:.3f}）",
        "pass": bool(res["permutation"]["p_value"] < 0.05),
    }
    spy20 = res["cost_spy"]["20"]
    main20 = res["cost_main"]["20"]
    gates["f"] = {
        "desc": "每边20bps下年化仍高于SPY",
        "value": f"策略 {main20['ann']:.2%} / SPY {spy20['ann']:.2%}",
        "pass": bool(main20["ann"] > spy20["ann"]),
    }
    gates["all_pass"] = all(g["pass"] for g in gates.values())
    return gates


def run_audit() -> dict:
    params = MomentumParams()
    mkt = load_market()
    ret = build_returns(mkt, DELIST_SHOCK)
    nav_main, _targets, infos = run_strategy(mkt, ret, params, MAIN_BPS, lag=1)
    nav_spy = run_spy(mkt, ret, MAIN_BPS)
    nav_ew = run_equal_weight(mkt, ret, MAIN_BPS)
    nav_lag2, _t2, _i2 = run_strategy(mkt, ret, params, MAIN_BPS, lag=2)

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "main": stats(nav_main), "spy": stats(nav_spy), "equal_weight": stats(nav_ew),
        "lag2": stats(nav_lag2),
    }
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
        nav_c, _t, _i = run_strategy(mkt, ret, params, float(bps), lag=1)
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_spy(mkt, ret, float(bps)))
    res["yearly"] = yearly_table({"strategy": nav_main, "spy": nav_spy, "equal_weight": nav_ew}, mkt.dates, mkt.s0)
    res["avg_scale"] = float(np.mean([i["scale"] for i in infos]))
    res["avg_holdings"] = float(np.mean([len(i["chosen"]) for i in infos]))
    res["share_months_in_cash"] = float(np.mean([1.0 if i["scale"] <= 0 else 0.0 for i in infos]))

    # 纯观察项（不进入判定，不得替换主结果）
    obs = {}
    for k in (8, 12):
        p_k = MomentumParams(top_k=k)
        nav_k, _t, _i = run_strategy(mkt, ret, p_k, MAIN_BPS, lag=1)
        obs[f"K={k}"] = stats(nav_k)
    nav_shy, _t, _i = run_strategy(mkt, ret, params, MAIN_BPS, lag=1, shy=True)
    obs["SHY防御腿"] = stats(nav_shy)
    ret0 = build_returns(mkt, 0.0)
    nav_d0, _t, _i = run_strategy(mkt, ret0, params, MAIN_BPS, lag=1)
    obs["退市处理0%"] = stats(nav_d0)
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, ret, infos, params, res["main"]["sharpe"])
    res["gates"] = evaluate_gates(res)
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, s, e = res["main"], res["spy"], res["equal_weight"]
    lines = [
        "# H1 点时 S&P 500 波动率调整动量：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        "登记文件：`docs/research/H1_pit_vol_adj_momentum_registration.md`（登记先于运行，运行后没有改过参数）。",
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
        "## 主结果（每边 5 bps，现金收益 0，执行 t+1 收盘）",
        "",
        "| 组合 | 年化 | 波动 | 夏普 | 最大回撤 | 总收益 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for name, st in (("H1 策略", m), ("SPY 买入持有", s), ("PIT S&P 500 等权", e), ("H1 执行 t+2", res["lag2"])):
        lines.append(f"| {name} | {st['ann']:.2%} | {st['vol']:.2%} | {st['sharpe']:.3f} | {st['mdd']:.2%} | {st['total']:.1%} |")
    lines += [
        "",
        f"调仓 {res['n_rebalances']} 次；平均持仓 {res['avg_holdings']:.1f} 只；平均目标总仓位 {res['avg_scale']:.2f}；"
        f"月末处于空仓（SPY 跌破 200 日线）的比例 {res['share_months_in_cash']:.1%}。",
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
    lines += ["", "## 分年度收益", "", "| 年 | 策略 | SPY | PIT 等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|"]
    for row in res["yearly"]:
        lines.append(
            f"| {row['year']} | {row['strategy']:.2%} | {row['spy']:.2%} | {row['equal_weight']:.2%} | {row['strategy'] - row['spy']:+.2%} |"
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
        "- 成交按信号日之后的收盘价、每边固定 bps 近似，没有逐笔盘口；1 美元量级的实盘滑点与这里的假设不同。",
        "- `close × volume` 在拆股前后可能口径不一致，只用于 2000 万美元的粗略流动性门槛。",
        "- 退市按保守的 −30% 处理，并购被并入时会低估收益（见观察项「退市处理 0%」）。",
        "- 动量异象在 2000 年以来存在崩盘期与长期弱势期，15 年样本不足以排除运气成分。",
    ]
    return "\n".join(lines) + "\n"


def record_trials(res: dict) -> None:
    """把 5 次试验追加到台账并更新计数（只在判定完成后记录一次）。"""
    ledger = ROOT / "research" / "trials.csv"
    counter = ROOT / "research" / "trial_counter.txt"
    text = ledger.read_text(encoding="utf-8-sig")
    if VERSION_TAG in text:
        return
    today = datetime.now().date().isoformat()
    rows = [("main", "主结果。K=10；每边5bps；执行t+1；现金收益0", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        writer = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sharpe in rows:
            writer.writerow([f"{VERSION_TAG}-{tag}", today, sharpe, "否", note, "登记在先，已运行", "docs/research/H1_report.md"])
    lines = counter.read_text(encoding="utf-8").splitlines()
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")


def main(record: bool = False) -> int:
    res = run_audit()
    RESULT_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULT_PATH.write_text(json.dumps(res, ensure_ascii=False, indent=2, default=float), encoding="utf-8")
    REPORT_PATH.parent.mkdir(parents=True, exist_ok=True)
    REPORT_PATH.write_text(render_report(res), encoding="utf-8")
    if record:
        record_trials(res)
    verdict = "六条全部通过" if res["gates"]["all_pass"] else "未通过"
    print(f"H1 判定：{verdict}")
    for key in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][key]
        print(f"({key}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
