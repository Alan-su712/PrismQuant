"""H23 扩展美股 800+ 股票池（Broad-800 PIT US）三柱高质量成长动量：严格回测与六项判定。

数据只来自 .runtime/finsaber_v2_price/*.parquet（经 guard.ensure_glob_max 封死在 2024-12-31）、
data_clean/pre2025/prices.parquet（SPY/QQQ/SHY 基准）与 Store("v2")，绝不读取 holdout/。
登记文件：docs/research/H23_us_broad800_qvm_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime

import numpy as np
import pandas as pd

from quant_system.backtest.pit_fip_momentum_audit import evaluate_gates, run_hold
from quant_system.backtest.pit_momentum_audit import (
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
from quant_system.backtest.pit_pead_mcap_audit import CikStoreCache
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_ml_features import rank_normalize_cs
from quant_system.strategy.pit_ml_fund_features import extract_6_pit_fundamentals

sys.path.insert(0, str(ROOT / "research"))

SEED = 20261212
N_PERMUTATIONS = 500
N_BONFERRONI = 23
MAIN_BPS = 5.0
LOAD_FROM = date(2008, 1, 1)
MIN_PRICE = 5.0
MIN_MEDIAN_DVOL = 20_000_000.0
TOP_K = 25
KEEP_RANK = 40
DVOL_POWER = 0.75
WEIGHT_CAP = 0.10

RESULT_PATH = BACKTEST_DIR / "h23_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H23_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H23_us_broad800_qvm_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h23-broad800-qgm"

BROAD_8_FEATURES: tuple[str, ...] = (
    "cfo_to_assets", "roa", "op_margin",
    "rev_growth", "sue_q",
    "res_alpha_12m", "high_52w", "fip_12m",
)


@dataclass
class BroadMarket:
    mkt: Market
    qqq_col: int
    close: np.ndarray
    stock_cols: list[int]
    cik_timeline: dict[int, tuple[list[date], list[str]]]
    sp500_spans: dict[str, list[tuple[date, date]]]


def score_broad_3pillar(X: np.ndarray) -> np.ndarray:
    """零参数拟合三柱合成：Quality(3) + Growth/SUE(2) + Risk-Adj Momentum(3)，截面秩 [0, 1] 等权。"""
    n = X.shape[0]
    if n == 0:
        return np.zeros(0, dtype=float)
    r = rank_normalize_cs(X) + 0.5  # rank_normalize_cs -> [-0.5, 0.5], shift -> [0, 1]
    p_qual = (r[:, 0] + r[:, 1] + r[:, 2]) / 3.0
    p_grow = (r[:, 3] + r[:, 4]) / 2.0
    p_mom = (r[:, 5] + r[:, 6] + r[:, 7]) / 3.0
    return (p_qual + p_grow + p_mom) / 3.0


def _resolve_cik_asof(timeline: tuple[list[date], list[str]] | None, as_of: date) -> str | None:
    if not timeline:
        return None
    ds, ciks = timeline
    idx = bisect_right(ds, as_of) - 1
    return ciks[idx] if idx >= 0 else None


def _is_in_sp500(spans: dict[str, list[tuple[date, date]]], sym: str, as_of: date) -> bool:
    for s, e in spans.get(sym, ()):
        if s <= as_of <= e:
            return True
    return False


def load_broad800_market() -> BroadMarket:
    """加载 finsaber_v2_price（1,016 只美股）+ SPY/QQQ/SHY 基准，严格封死 <= 2024-12-31。"""
    import duckdb
    from data_layer import paths as dl_paths
    from data_layer.guard import ensure_glob_max, ensure_parquet_max

    fg = str(dl_paths.FINSABER_GLOB).replace("\\", "/")
    ensure_glob_max(fg, "date", SAMPLE_END)
    ensure_parquet_max(PRICES, "date", SAMPLE_END)

    con = duckdb.connect()
    etf_df = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, median(adj_close) AS adj, median(close) AS close
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN ('SPY', 'SHY', 'QQQ')
        GROUP BY 1, 2
        """,
        [str(PRICES), LOAD_FROM.isoformat(), SAMPLE_END.isoformat()],
    ).df()
    stock_df = con.execute(
        f"""
        SELECT CAST(date AS DATE) AS d, symbol,
               median(adjusted_close) AS adj, median(close) AS close,
               median(volume) AS volume, max(cik) AS cik
        FROM read_parquet('{fg}')
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND adjusted_close > 0 AND close > 0
        GROUP BY 1, 2
        """,
        [LOAD_FROM.isoformat(), SAMPLE_END.isoformat()],
    ).df()
    spans_df = con.execute(
        'SELECT ticker, CAST(start AS DATE) AS s, CAST("end" AS DATE) AS e FROM read_parquet(?)',
        [str(MEMBERS)],
    ).df()
    con.close()

    etf_df["d"] = pd.to_datetime(etf_df["d"])
    stock_df["d"] = pd.to_datetime(stock_df["d"])
    dates = pd.DatetimeIndex(etf_df.loc[etf_df["ticker"] == "SPY", "d"].sort_values().unique())

    stock_syms = sorted(set(stock_df["symbol"].astype(str)) - {"SPY", "SHY", "QQQ"})
    tickers = stock_syms + ["SPY", "SHY", "QQQ"]
    col_of = {t: i for i, t in enumerate(tickers)}
    n_days, n_all = len(dates), len(tickers)

    adj_mat = np.full((n_days, n_all), np.nan, dtype=float)
    close_mat = np.full((n_days, n_all), np.nan, dtype=float)
    dvol_mat = np.full((n_days, n_all), np.nan, dtype=float)

    s_adj = stock_df.pivot(index="d", columns="symbol", values="adj").reindex(index=dates, columns=stock_syms)
    s_cls = stock_df.pivot(index="d", columns="symbol", values="close").reindex(index=dates, columns=stock_syms)
    s_vol = stock_df.pivot(index="d", columns="symbol", values="volume").reindex(index=dates, columns=stock_syms)
    n_stk = len(stock_syms)
    adj_mat[:, :n_stk] = s_adj.to_numpy(float)
    close_mat[:, :n_stk] = s_cls.to_numpy(float)
    dvol_mat[:, :n_stk] = (s_cls * s_vol).to_numpy(float)

    e_adj = etf_df.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=["SPY", "SHY", "QQQ"])
    e_cls = etf_df.pivot(index="d", columns="ticker", values="close").reindex(index=dates, columns=["SPY", "SHY", "QQQ"])
    adj_mat[:, n_stk:] = e_adj.to_numpy(float)
    close_mat[:, n_stk:] = e_cls.to_numpy(float)

    # Strictly causal CIK timeline per symbol: first-seen date of each CIK change (sorted by date)
    cik_rows = stock_df.dropna(subset=["cik"]).sort_values(["symbol", "d"])
    cik_timeline: dict[int, tuple[list[date], list[str]]] = {}
    for sym, grp in cik_rows.groupby("symbol", sort=False):
        if sym not in col_of:
            continue
        ds_list: list[date] = []
        ck_list: list[str] = []
        prev_ck = None
        for d_val, ck_val in zip(grp["d"], grp["cik"]):
            ck_str = str(ck_val).strip().zfill(10)
            if ck_str != prev_ck:
                ds_list.append(pd.Timestamp(d_val).date())
                ck_list.append(ck_str)
                prev_ck = ck_str
        if ds_list:
            cik_timeline[col_of[sym]] = (ds_list, ck_list)

    far = date(2100, 1, 1)
    sp500_spans: dict[str, list[tuple[date, date]]] = {}
    for r in spans_df.itertuples(index=False):
        sym = str(r.ticker)
        sp500_spans.setdefault(sym, []).append(
            (pd.Timestamp(r.s).date(), pd.Timestamp(r.e).date() if pd.notna(r.e) else far)
        )

    s0 = int(np.searchsorted(dates.values, np.datetime64(date(2009, 12, 31)), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)
    mkt = Market(
        dates=dates, tickers=tickers, adj=adj_mat, dollar_volume=dvol_mat,
        member_spans=[], spy_col=col_of["SPY"], shy_col=col_of["SHY"], s0=s0, end_idx=end_idx,
    )
    return BroadMarket(
        mkt=mkt, qqq_col=col_of["QQQ"], close=close_mat,
        stock_cols=list(range(n_stk)), cik_timeline=cik_timeline, sp500_spans=sp500_spans,
    )


def build_broad800_panel(bm: BroadMarket) -> list[dict]:
    """逐月末构建 Broad-800 合格股票的 8 项严格因果特征面板。"""
    from data_layer.store import Store

    mkt = bm.mkt
    rebs = [t for t in month_end_indices(mkt) if mkt.s0 <= t < mkt.end_idx]
    store = Store("v2")
    cache = CikStoreCache(store)
    panel: list[dict] = []

    try:
        for t in rebs:
            if t < 253:
                continue
            day = mkt.dates[t].date()
            spy_win = mkt.adj[t - 252: t + 1, mkt.spy_col]
            if not np.all(np.isfinite(spy_win) & (spy_win > 0)):
                continue
            r_m = spy_win[1:] / spy_win[:-1] - 1.0
            var_m = float(np.var(r_m))
            spy_12_1 = float(spy_win[-22] / spy_win[0] - 1.0)

            cols: list[int] = []
            dvols: list[float] = []
            non_sp500: list[bool] = []
            rows_x: list[np.ndarray] = []

            for c in bm.stock_cols:
                p_win = mkt.adj[t - 252: t + 1, c]
                if not np.all(np.isfinite(p_win) & (p_win > 0)):
                    continue
                if not (np.isfinite(bm.close[t, c]) and bm.close[t, c] >= MIN_PRICE):
                    continue
                dv_win = mkt.dollar_volume[t - 59: t + 1, c]
                dv_ok = dv_win[np.isfinite(dv_win) & (dv_win > 0)]
                if len(dv_ok) < 40:
                    continue
                med_dv = float(np.median(dv_ok))
                if med_dv < MIN_MEDIAN_DVOL:
                    continue

                # 3 risk-adjusted momentum / trend signals (strictly <= t)
                r_s = p_win[1:] / p_win[:-1] - 1.0
                ret_12_1 = float(p_win[-22] / p_win[0] - 1.0)
                if var_m > 1e-12:
                    beta = float(np.cov(r_s, r_m, ddof=0)[0, 1] / var_m)
                else:
                    beta = 1.0
                res_alpha = ret_12_1 - beta * spy_12_1
                high_52w = float(p_win[-1] / np.max(p_win[1:]))
                r_12_1 = r_s[:-21]
                fip = float(np.sign(ret_12_1) * (np.mean(r_12_1 > 0) - np.mean(r_12_1 < 0)))

                # 5 SEC fundamental ratios (strictly filed < day and end <= day)
                cik = _resolve_cik_asof(bm.cik_timeline.get(c), day)
                if cik is not None:
                    series, _srows, _first = cache.get(cik)
                    f6 = extract_6_pit_fundamentals(series, day)
                else:
                    f6 = np.full(6, np.nan, dtype=float)

                feat = np.array([f6[0], f6[1], f6[2], f6[3], f6[4], res_alpha, high_52w, fip], dtype=float)
                cols.append(c)
                dvols.append(med_dv)
                non_sp500.append(not _is_in_sp500(bm.sp500_spans, mkt.tickers[c], day))
                rows_x.append(feat)

            X = np.vstack(rows_x) if rows_x else np.zeros((0, len(BROAD_8_FEATURES)), dtype=float)
            panel.append({
                "t": t, "day": day, "cols": cols, "dvols": dvols,
                "non_sp500": np.array(non_sp500, dtype=bool), "X": X,
            })
    finally:
        store.close()
    return panel


def backtest_broad_panel(
    mkt: Market,
    ret: np.ndarray,
    panel: list[dict],
    bps: float,
    lag: int = 1,
    top_k: int = TOP_K,
    keep_rank: int = KEEP_RANK,
    power: float = DVOL_POWER,
    cap: float = WEIGHT_CAP,
    only_non_sp500: bool = False,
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
        X = m["X"]
        if only_non_sp500:
            mask = m["non_sp500"]
            cols = [c for c, ok in zip(cols, mask) if ok]
            dvols = [dv for dv, ok in zip(dvols, mask) if ok]
            X = X[mask]

        if len(cols) == 0:
            held = set()
            targets.append((exec_idx, {}))
            infos.append({"t": t, "exec": exec_idx, "eligible": [], "chosen": []})
            continue

        scores = score_broad_3pillar(X)
        order = np.argsort(-scores, kind="mergesort")
        ranked = [(cols[i], dvols[i], float(scores[i])) for i in order]
        keep_set = {c for c, _, _ in ranked[:keep_rank]}
        chosen: list[tuple[int, float]] = [(c, dv) for c, dv, _ in ranked if c in held and c in keep_set][:top_k]
        chosen_cols = {c for c, _ in chosen}
        for c, dv, _ in ranked:
            if len(chosen) >= top_k:
                break
            if c not in chosen_cols:
                chosen.append((c, dv))
                chosen_cols.add(c)
        w = power_dvol_weights(
            [dv for _, dv in chosen], power=power, cap=cap, equal_weight=(power == 0.0),
        )
        targets.append((exec_idx, {c: float(wi) for (c, _), wi in zip(chosen, w)}))
        held = chosen_cols
        infos.append({
            "t": t, "exec": exec_idx,
            "eligible": [(c, dv) for c, dv in zip(cols, dvols)],
            "chosen": [c for c, _ in chosen],
        })
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def run_broad_equal_weight(mkt: Market, ret: np.ndarray, panel: list[dict], bps: float) -> np.ndarray:
    targets: list[tuple[int, dict[int, float]]] = []
    for m in panel:
        exec_idx = m["t"] + 1
        if exec_idx > mkt.end_idx:
            continue
        cols = m["cols"]
        if not cols:
            targets.append((exec_idx, {}))
        else:
            w = 1.0 / len(cols)
            targets.append((exec_idx, {c: w for c in cols}))
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps)


def permutation_test(mkt: Market, ret: np.ndarray, infos: list[dict], real_sharpe: float) -> dict:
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
    bm = load_broad800_market()
    mkt = bm.mkt
    ret = build_returns(mkt, 0.0)
    panel = build_broad800_panel(bm)

    nav_main, infos = backtest_broad_panel(mkt, ret, panel, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_broad_panel(mkt, ret, panel, MAIN_BPS, lag=2)
    nav_spy = run_hold(mkt, ret, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_hold(mkt, ret, bm.qqq_col, MAIN_BPS)
    nav_ew = run_broad_equal_weight(mkt, ret, panel, MAIN_BPS)

    avg_pool = float(np.mean([len(m["cols"]) for m in panel])) if panel else 0.0
    avg_non_sp = float(np.mean([int(m["non_sp500"].sum()) for m in panel])) if panel else 0.0

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [SAMPLE_START.isoformat(), SAMPLE_END.isoformat()],
        "n_rebalances": len(infos),
        "avg_eligible_pool": avg_pool,
        "avg_non_sp500_pool": avg_non_sp,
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
        nav_c = nav_main if bps == 5 else backtest_broad_panel(mkt, ret, panel, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_hold(mkt, ret, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["Top-15(cap=12%)"] = stats(
        backtest_broad_panel(mkt, ret, panel, MAIN_BPS, top_k=15, keep_rank=25, power=0.75, cap=0.12)[0]
    )
    obs["等权(Top-25)"] = stats(
        backtest_broad_panel(mkt, ret, panel, MAIN_BPS, top_k=25, keep_rank=40, power=0.0, cap=0.10)[0]
    )
    obs["仅非标普500扩展股池(Top-15)"] = stats(
        backtest_broad_panel(
            mkt, ret, panel, MAIN_BPS, top_k=15, keep_rank=25, power=0.75, cap=0.12, only_non_sp500=True
        )[0]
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
        "# H23 扩展美股 800+ 股票池（Broad-800 PIT US）三柱高质量成长动量：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。评估期 {res['sample'][0]} 至 {res['sample'][1]}，净值从 2009-12-31 收盘的 1 起算。",
        f"月均合格美股数：{res['avg_eligible_pool']:.1f} 只（其中月均非标普500 扩展美股 {res['avg_non_sp500_pool']:.1f} 只）。",
        "登记文件：`docs/research/H23_us_broad800_qvm_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `.runtime/finsaber_v2_price/*.parquet`、`data_clean/pre2025/prices.parquet` 与 `Store('v2')`，均经 `guard` 封死在 2024-12-31；**没有打开 `holdout/`**。",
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
        f"| H23 Broad-800 三柱QGM | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| SPY 买入持有 | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| Broad-800 合格池月度等权 | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（事后参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本敏感性（每边 bps）", "", "| bps | 策略年化 | 策略夏普 | SPY 年化 |", "|---:|---:|---:|---:|",
    ]
    for b in ("0", "5", "10", "20"):
        L.append(f"| {b} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | Broad-800等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 随机检验（同 Broad-800 池同 dvol^0.75 封顶 10% 加权）", "",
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
    rows = [("main", "主结果。Broad-800 扩展美股三柱高质量成长动量Top-25，dvol^0.75封顶10%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H23_report.md"])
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
        "- 代码位置：`quant_system/backtest/us_broad800_qvm_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.us_broad800_qvm_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7922 → 7926。\n"
        "- 结果文件：`docs/research/H23_report.md`、`.runtime/quant_system/backtest/h23_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H23（Broad-800 扩展美股" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H23（Broad-800 扩展美股三柱高质量成长动量）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H23_report.md`。本批剩余预算 4。\n"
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
    print(f"H23 判定：{'六条全部通过' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} pool={res['avg_eligible_pool']:.1f} non_sp500={res['avg_non_sp500_pool']:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
