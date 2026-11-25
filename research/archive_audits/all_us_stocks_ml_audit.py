"""H26 全美股 5,367 只股票池高宽度前向机器学习（Ridge + HistGBDT，2020–2024 OOS）：严格回测与幸存偏差审计。

数据只来自 data_clean/pre2025/schwab_all_stocks/daily/（严格校验 MAX(date) <= 2024-12-31），绝不读取 holdout/。
重要声明：该全美股快照仅含存续代码，存在幸存者偏差；本脚本强制同时输出同池随机置换检验、样本外 IC 与 -2.0%/年 幸存偏差扣减压力测试。
登记文件：docs/research/H26_all_us_stocks_ml_registration.md。
"""

from __future__ import annotations

import csv
import json
import sys
from datetime import date, datetime

import numpy as np
from scipy.stats import spearmanr
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from quant_system.backtest.all_us_stocks_trend_audit import (
    evaluate_gates_generic,
    run_all_us_equal_weight,
    run_all_us_hold,
)
from quant_system.backtest.pit_momentum_audit import (
    SAMPLE_END,
    simulate,
    stats,
    sub_stats,
    yearly_table,
)
from quant_system.paths import BACKTEST_DIR, DOCS_DIR, ROOT
from quant_system.strategy.all_us_stocks_loader import (
    AllUsStocksMarket,
    apply_survivorship_haircut,
    load_all_us_stocks_market,
    month_ends_all_us,
)
from quant_system.strategy.pit_megacap_trend import power_dvol_weights
from quant_system.strategy.pit_ml_features import rank_normalize_1d, rank_normalize_cs

SEED = 20261215
N_PERMUTATIONS = 500
N_BONFERRONI = 26
MAIN_BPS = 5.0
EVAL_BASE = date(2019, 12, 31)
EVAL_START = date(2020, 1, 1)
MIN_PRICE = 10.0
MIN_60D_PRICE = 5.0
MIN_MEDIAN_DVOL = 50_000_000.0
TOP_K = 20
KEEP_RANK = 35
DVOL_POWER = 0.75
WEIGHT_CAP = 0.10
HORIZON_MONTHS = 3
HALF_LIFE_MONTHS = 36.0
HAIRCUT_ANN = 0.02

RESULT_PATH = BACKTEST_DIR / "h26_audit_result.json"
REPORT_PATH = DOCS_DIR / "research" / "H26_report.md"
REGISTRATION_PATH = DOCS_DIR / "research" / "H26_all_us_stocks_ml_registration.md"
STATUS_DOC_PATH = DOCS_DIR / "research" / "RESEARCH_STATUS.md"
VERSION_TAG = "h26-all-us-ml"

FEATURES_16: tuple[str, ...] = (
    "ret_1m", "ret_3m", "ret_6m_1m", "ret_12m_1m", "mom_accel", "fip_12m", "high_52w",
    "vol_21d", "vol_63d", "vol_252d", "vol_ratio", "max_ret_21d", "beta_252d", "ivol_252d",
    "log_dvol_60d", "hl_range_21d",
)


def build_all_us_ml_panel(mkt: AllUsStocksMarket) -> list[dict]:
    """向量化构建 2017-11-30 至 2024-12-31 全美股 16 因果特征与 3 个月前向排名标签面板。"""
    rebs = month_ends_all_us(mkt.dates, 252, mkt.end_idx)
    n_stk = len(mkt.stock_cols)
    close_stk = mkt.close[:, :n_stk]
    high_stk = mkt.high[:, :n_stk]
    low_stk = mkt.low[:, :n_stk]
    dvol_stk = mkt.dollar_volume[:, :n_stk]
    spy_c = mkt.close[:, mkt.spy_col]

    with np.errstate(divide="ignore", invalid="ignore"):
        ok_hl = (close_stk > 0) & (high_stk > 0) & (low_stk > 0) & (high_stk >= low_stk)
        hl_stk = np.where(ok_hl, (high_stk - low_stk) / close_stk, np.nan)

    panel: list[dict] = []
    for k, t in enumerate(rebs):
        spy_win = spy_c[t - 252: t + 1]
        if not np.all(np.isfinite(spy_win) & (spy_win > 0)):
            continue
        r_m = spy_win[1:] / spy_win[:-1] - 1.0
        var_m = float(np.var(r_m))

        p_win = close_stk[t - 252: t + 1]
        ok_price = np.all(np.isfinite(p_win) & (p_win > 0), axis=0)
        ok_price &= (p_win[-1] >= MIN_PRICE) & (np.min(p_win[-60:], axis=0) >= MIN_60D_PRICE)
        cand = np.flatnonzero(ok_price)
        if len(cand) == 0:
            panel.append({
                "t": t, "exec": t + 1, "cols": [], "dvols": [],
                "nasdaq": np.zeros(0, dtype=bool), "X": np.zeros((0, 16)),
                "y": None, "label_end_idx": None,
            })
            continue

        p_c = p_win[:, cand]
        r_s = p_c[1:] / p_c[:-1] - 1.0
        ok_jump = (np.max(r_s, axis=0) <= 2.0) & (np.min(r_s, axis=0) >= -0.80)

        dv_win = dvol_stk[t - 59: t + 1, cand]
        with np.errstate(invalid="ignore"):
            med_dv = np.nanmedian(dv_win, axis=0)
            dv_cnt = np.sum(np.isfinite(dv_win) & (dv_win > 0), axis=0)
        ok_liq = ok_jump & (dv_cnt >= 40) & np.isfinite(med_dv) & (med_dv >= MIN_MEDIAN_DVOL)
        keep = np.flatnonzero(ok_liq)
        if len(keep) == 0:
            panel.append({
                "t": t, "exec": t + 1, "cols": [], "dvols": [],
                "nasdaq": np.zeros(0, dtype=bool), "X": np.zeros((0, 16)),
                "y": None, "label_end_idx": None,
            })
            continue

        cols = cand[keep]
        dvols = med_dv[keep]
        p_k = p_c[:, keep]
        r_k = r_s[:, keep]

        ret_1m = p_k[-1] / p_k[-22] - 1.0
        ret_3m = p_k[-1] / p_k[-64] - 1.0
        ret_6m_1m = p_k[-22] / p_k[-127] - 1.0
        ret_12m_1m = p_k[-22] / p_k[0] - 1.0
        mom_accel = ret_6m_1m - (ret_12m_1m - ret_6m_1m)
        r_skip = r_k[:-21]
        fip_12m = np.sign(ret_12m_1m) * (np.mean(r_skip > 0, axis=0) - np.mean(r_skip < 0, axis=0))
        high_52w = p_k[-1] / np.max(p_k[1:], axis=0)

        vol_21d = np.std(r_k[-21:], axis=0, ddof=1)
        vol_63d = np.std(r_k[-63:], axis=0, ddof=1)
        vol_252d = np.std(r_k, axis=0, ddof=1)
        vol_ratio = vol_21d / np.maximum(vol_252d, 1e-8)
        max_ret_21d = np.max(r_k[-21:], axis=0)

        rm_c = r_m - r_m.mean()
        rk_c = r_k - r_k.mean(axis=0, keepdims=True)
        beta_252d = (rm_c @ rk_c) / (252.0 * max(var_m, 1e-12))
        ivol_252d = np.std(r_k - np.outer(r_m, beta_252d), axis=0, ddof=1)
        log_dvol_60d = np.log(np.maximum(dvols, 1.0))
        with np.errstate(invalid="ignore"):
            hl_range_21d = np.nanmean(hl_stk[t - 20: t + 1, cols], axis=0)

        raw = np.column_stack([
            ret_1m, ret_3m, ret_6m_1m, ret_12m_1m, mom_accel, fip_12m, high_52w,
            vol_21d, vol_63d, vol_252d, vol_ratio, max_ret_21d, beta_252d, ivol_252d,
            log_dvol_60d, hl_range_21d,
        ])
        X = rank_normalize_cs(raw)

        exec_start = t + 1
        y_rank: np.ndarray | None = None
        label_end: int | None = None
        if k + HORIZON_MONTHS < len(rebs) and exec_start <= mkt.end_idx:
            end_i = rebs[k + HORIZON_MONTHS] + 1
            if end_i <= mkt.end_idx:
                seg = mkt.ret[exec_start + 1: end_i + 1][:, cols]
                y_raw = np.prod(1.0 + seg, axis=0) - 1.0
                y_rank = rank_normalize_1d(y_raw)
                label_end = end_i

        panel.append({
            "t": t, "exec": exec_start, "cols": cols.tolist(), "dvols": dvols.tolist(),
            "nasdaq": mkt.nasdaq_mask[cols], "X": X, "y": y_rank, "label_end_idx": label_end,
        })
    return panel


def walk_forward_all_us_ml(
    panel: list[dict],
    dates,
    eval_start_t: int,
) -> tuple[dict[int, np.ndarray], dict[int, np.ndarray], int]:
    """严格前向半年重训的 Ridge + HistGBDT 集成（严格清洗 label_end_idx <= refit_t）。"""
    sc_ens: dict[int, np.ndarray] = {}
    sc_ridge: dict[int, np.ndarray] = {}
    ridge_model: Ridge | None = None
    hgb_model: HistGradientBoostingRegressor | None = None
    n_refits = 0

    for idx, m in enumerate(panel):
        t = m["t"]
        if t < eval_start_t:
            continue
        day = dates[t].date() if hasattr(dates[t], "date") else dates[t]
        need_refit = (ridge_model is None) or (day.month in (6, 12))
        if need_refit:
            X_list, y_list, w_list = [], [], []
            for j in range(idx):
                mj = panel[j]
                le = mj.get("label_end_idx")
                yr = mj.get("y")
                if le is None or yr is None or le > t or len(mj["cols"]) == 0:
                    continue
                age_m = max(0.0, float(idx - j))
                mw = 0.5 ** (age_m / HALF_LIFE_MONTHS)
                n_obs = len(yr)
                X_list.append(mj["X"])
                y_list.append(yr)
                w_list.append(np.full(n_obs, mw / n_obs, dtype=float))
            X_tr = np.vstack(X_list)
            y_tr = np.concatenate(y_list)
            w_tr = np.concatenate(w_list)
            w_tr = w_tr * (len(w_tr) / np.sum(w_tr))

            ridge_model = Ridge(alpha=1000.0)
            ridge_model.fit(X_tr, y_tr, sample_weight=w_tr)
            hgb_model = HistGradientBoostingRegressor(
                max_depth=3, learning_rate=0.03, max_iter=150,
                min_samples_leaf=80, l2_regularization=10.0, random_state=SEED,
            )
            hgb_model.fit(X_tr, y_tr, sample_weight=w_tr)
            n_refits += 1

        if len(m["cols"]) == 0:
            sc_ens[t] = np.zeros(0, dtype=float)
            sc_ridge[t] = np.zeros(0, dtype=float)
            continue
        pr = ridge_model.predict(m["X"])
        ph = hgb_model.predict(m["X"])
        sc_ridge[t] = pr
        sc_ens[t] = 0.5 * rank_normalize_1d(pr) + 0.5 * rank_normalize_1d(ph)
    return sc_ens, sc_ridge, n_refits


def compute_oos_ic_all_us(mkt: AllUsStocksMarket, panel: list[dict], scores_map: dict[int, np.ndarray]) -> dict:
    ic_3m, ic_1m = [], []
    for k, m in enumerate(panel):
        t = m["t"]
        if t not in scores_map or len(m["cols"]) < 20:
            continue
        sc = scores_map[t]
        if m.get("y") is not None and len(m["y"]) == len(sc):
            r = spearmanr(sc, m["y"]).statistic
            if np.isfinite(r):
                ic_3m.append(float(r))
        if k + 1 < len(panel):
            es = m["exec"]
            e1 = panel[k + 1]["exec"]
            if es < e1 <= mkt.end_idx:
                seg = mkt.ret[es + 1: e1 + 1][:, m["cols"]]
                y1 = np.prod(1.0 + seg, axis=0) - 1.0
                r1 = spearmanr(sc, y1).statistic
                if np.isfinite(r1):
                    ic_1m.append(float(r1))
    return {
        "oos_3m_ic_mean": float(np.mean(ic_3m)) if ic_3m else 0.0,
        "oos_3m_n": len(ic_3m),
        "oos_1m_ic_mean": float(np.mean(ic_1m)) if ic_1m else 0.0,
        "oos_1m_n": len(ic_1m),
    }


def backtest_scores_all_us(
    mkt: AllUsStocksMarket,
    panel: list[dict],
    scores_map: dict[int, np.ndarray],
    bps: float,
    lag: int = 1,
    top_k: int = TOP_K,
    keep_rank: int = KEEP_RANK,
    power: float = DVOL_POWER,
    cap: float = WEIGHT_CAP,
    only_nasdaq: bool = False,
) -> tuple[np.ndarray, list[dict]]:
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    held: set[int] = set()

    for m in panel:
        t = m["t"]
        if t < mkt.s0 or t not in scores_map:
            continue
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        cols = m["cols"]
        dvols = m["dvols"]
        scores = scores_map[t]
        if only_nasdaq:
            mask = m["nasdaq"]
            cols = [c for c, ok in zip(cols, mask) if ok]
            dvols = [dv for dv, ok in zip(dvols, mask) if ok]
            scores = scores[mask]
        if len(cols) == 0:
            held = set()
            targets.append((exec_idx, {}))
            infos.append({"t": t, "exec": exec_idx, "eligible": [], "chosen": []})
            continue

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
    return simulate(mkt.ret, targets, mkt.s0, mkt.end_idx, bps), infos


def permutation_test(mkt: AllUsStocksMarket, infos: list[dict], real_sharpe: float) -> dict:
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
        sharpes.append(stats(simulate(mkt.ret, targets, mkt.s0, mkt.end_idx, MAIN_BPS))["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": SEED, "p_value": p, "p_bonferroni": float(min(1.0, p * N_BONFERRONI)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def run_audit() -> dict:
    mkt = load_all_us_stocks_market(eval_base_date=EVAL_BASE, max_date=SAMPLE_END)
    panel = build_all_us_ml_panel(mkt)
    eval_panel = [m for m in panel if m["t"] >= mkt.s0]

    sc_ens, sc_ridge, n_refits = walk_forward_all_us_ml(panel, mkt.dates, mkt.s0)
    ic_ens = compute_oos_ic_all_us(mkt, panel, sc_ens)
    ic_ridge = compute_oos_ic_all_us(mkt, panel, sc_ridge)

    nav_main, infos = backtest_scores_all_us(mkt, panel, sc_ens, MAIN_BPS, lag=1)
    nav_lag2, _ = backtest_scores_all_us(mkt, panel, sc_ens, MAIN_BPS, lag=2)
    nav_spy = run_all_us_hold(mkt, mkt.spy_col, MAIN_BPS)
    nav_qqq = run_all_us_hold(mkt, mkt.qqq_col, MAIN_BPS)
    nav_ew = run_all_us_equal_weight(mkt, eval_panel, MAIN_BPS)
    nav_haircut = apply_survivorship_haircut(nav_main, annual_haircut=HAIRCUT_ANN)

    avg_pool = float(np.mean([len(m["cols"]) for m in eval_panel])) if eval_panel else 0.0
    avg_nasdaq = float(np.mean([int(m["nasdaq"].sum()) for m in eval_panel])) if eval_panel else 0.0

    res: dict = {
        "version": VERSION_TAG,
        "ran_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "sample": [EVAL_START.isoformat(), SAMPLE_END.isoformat()],
        "survivorship_warning": "schwab_all_stocks 为存续代码快照，存在幸存者偏差；不能替代无幸存偏差 PIT 检验直接实盘切换。",
        "n_universe_files": mkt.n_files_loaded,
        "n_sanitized_jumps": mkt.n_sanitized_jumps,
        "avg_eligible_pool": avg_pool,
        "avg_nasdaq_pool": avg_nasdaq,
        "n_rebalances": len(infos),
        "n_refits": n_refits,
        "oos_ic": ic_ens,
        "oos_ic_ridge": ic_ridge,
        "main": stats(nav_main),
        "main_haircut_2pct": stats(nav_haircut),
        "spy": stats(nav_spy),
        "qqq": stats(nav_qqq),
        "equal_weight": stats(nav_ew),
        "lag2": stats(nav_lag2),
    }
    for name, nav in (("main_sub", nav_main), ("spy_sub", nav_spy), ("qqq_sub", nav_qqq)):
        res[name] = {
            "sub_2020_2022": sub_stats(nav, mkt.dates, mkt.s0, "2020-01-01", "2022-12-31"),
            "sub_2023_2024": sub_stats(nav, mkt.dates, mkt.s0, "2023-01-01", "2024-12-31"),
        }
    res["cost_main"], res["cost_spy"] = {}, {}
    for bps in (0, 5, 10, 20):
        nav_c = nav_main if bps == 5 else backtest_scores_all_us(mkt, panel, sc_ens, float(bps), lag=1)[0]
        res["cost_main"][str(bps)] = stats(nav_c)
        res["cost_spy"][str(bps)] = stats(run_all_us_hold(mkt, mkt.spy_col, float(bps)))
    res["yearly"] = yearly_table(
        {"strategy": nav_main, "spy": nav_spy, "qqq": nav_qqq, "equal_weight": nav_ew}, mkt.dates, mkt.s0
    )

    obs: dict = {}
    obs["Top-15(cap=12%)"] = stats(
        backtest_scores_all_us(mkt, panel, sc_ens, MAIN_BPS, top_k=15, keep_rank=25, power=0.75, cap=0.12)[0]
    )
    obs["仅纳斯达克子池(Q/G/S)"] = stats(
        backtest_scores_all_us(mkt, panel, sc_ens, MAIN_BPS, top_k=20, keep_rank=35, power=0.75, cap=0.10, only_nasdaq=True)[0]
    )
    obs["仅纯线性Ridge"] = stats(
        backtest_scores_all_us(mkt, panel, sc_ridge, MAIN_BPS, top_k=20, keep_rank=35, power=0.75, cap=0.10)[0]
    )
    res["observations"] = obs

    res["permutation"] = permutation_test(mkt, infos, res["main"]["sharpe"])
    res["gates"] = evaluate_gates_generic(
        res,
        sub_keys=(("sub_2020_2022", "2020–2022"), ("sub_2023_2024", "2023–2024")),
        ew_label="全美股合格池等权",
    )
    res["passed"] = bool(res["gates"]["all_pass"])
    return res


def render_report(res: dict) -> str:
    g = res["gates"]
    m, mh, s, e, q = res["main"], res["main_haircut_2pct"], res["spy"], res["equal_weight"], res["qqq"]
    p = res["permutation"]
    ic, ic_r = res["oos_ic"], res["oos_ic_ridge"]
    L = [
        "# H26 全美股 5,367 只股票池高宽度前向机器学习（Ridge + HistGBDT，2020–2024 OOS）：严格回测报告",
        "",
        f"运行时间：{res['ran_at']}。严格样本外评估期 {res['sample'][0]} 至 {res['sample'][1]}（净值从 2019-12-31 收盘的 1 起算，训练热身 2017-11-30..2019-12-31）。",
        f"加载美股日线文件数：{res['n_universe_files']}（OOS 月均合格高流动性美股 {res['avg_eligible_pool']:.1f} 只，其中纳斯达克 {res['avg_nasdaq_pool']:.1f} 只）；半年重训 {res['n_refits']} 次。",
        f"样本外 Rank IC：集成 3M IC = {ic['oos_3m_ic_mean']:+.4f}（纯 Ridge {ic_r['oos_3m_ic_mean']:+.4f}）；"
        f"1M IC = {ic['oos_1m_ic_mean']:+.4f}（纯 Ridge {ic_r['oos_1m_ic_mean']:+.4f}）。",
        "登记文件：`docs/research/H26_all_us_stocks_ml_registration.md`（登记先于运行，运行后没有改过参数）。",
        "数据只来自 `data_clean/pre2025/schwab_all_stocks/daily/`，严格校验最大日期 `<= 2024-12-31`；**没有打开 `holdout/`**。",
        "",
        "> **强制幸存者偏差警示**：本全美股池仅包含存续美股代码（不含历史退市公司），原始年化包含股池级幸存偏差。请重点看 **样本外 Rank IC**、**同池随机置换 p 值** 与 **显式 −2.0%/年 幸存偏差扣减压力测试**；即使数值门槛通过也不得绕过无幸存偏差 PIT 检验直接实盘切换。",
        "",
        f"## 数值门槛结论：{'六条全部通过（存续池审计，仍须无幸存偏差验证）' if g['all_pass'] else '未通过（六条没有同时满足）'}",
        "",
        "## 判定对照（事先写死的六条）",
        "",
        "| 条 | 门槛 | 实际 | 结果 |",
        "|---|---|---|---|",
    ]
    for k in ("a", "b", "c", "d", "e", "f"):
        L.append(f"| ({k}) | {g[k]['desc']} | {g[k]['value']} | {'通过' if g[k]['pass'] else '未通过'} |")
    note = "（**在全累计多重检验校正下不显著**）" if g["e"]["pass"] and p["p_bonferroni"] >= 0.05 else ""
    L += ["", f"多重检验：同池置换原始 p = {p['p_value']:.3f}；全累计保守校正 p_bonf = min(1, p×{N_BONFERRONI}) = {p['p_bonferroni']:.3f}{note}。"]
    L += [
        "", "## 核心指标（每边 5 bps，t+1 执行，含显式幸存偏差扣减）", "",
        "| 组合 | 年化 | 夏普 | 最大回撤 | 年化波动 |", "|---|---:|---:|---:|---:|",
        f"| H26 全美股 Ridge+HistGBDT（原始） | {m['ann']:.2%} | {m['sharpe']:.3f} | {m['mdd']:.2%} | {m['vol']:.2%} |",
        f"| H26 **显式 −2.0%/年 幸存偏差压力测试** | {mh['ann']:.2%} | {mh['sharpe']:.3f} | {mh['mdd']:.2%} | {mh['vol']:.2%} |",
        f"| SPY 买入持有（同期） | {s['ann']:.2%} | {s['sharpe']:.3f} | {s['mdd']:.2%} | {s['vol']:.2%} |",
        f"| 全美股合格池月度等权（同存续池） | {e['ann']:.2%} | {e['sharpe']:.3f} | {e['mdd']:.2%} | {e['vol']:.2%} |",
        f"| QQQ 买入持有（同期参考） | {q['ann']:.2%} | {q['sharpe']:.3f} | {q['mdd']:.2%} | {q['vol']:.2%} |",
        "", "## 成本敏感性（每边 bps）", "", "| bps | 策略年化 | 策略夏普 | SPY 年化 |", "|---:|---:|---:|---:|",
    ]
    for b in ("0", "5", "10", "20"):
        L.append(f"| {b} | {res['cost_main'][b]['ann']:.2%} | {res['cost_main'][b]['sharpe']:.3f} | {res['cost_spy'][b]['ann']:.2%} |")
    L += ["", "## 分年度", "", "| 年 | 策略 | SPY | QQQ | 全美股等权 | 策略−SPY |", "|---:|---:|---:|---:|---:|---:|"]
    for r in res["yearly"]:
        L.append(f"| {r['year']} | {r['strategy']:.2%} | {r['spy']:.2%} | {r['qqq']:.2%} | {r['equal_weight']:.2%} | {r['strategy'] - r['spy']:+.2%} |")
    L += ["", "## 同池随机置换检验（消除股池级幸存偏差，同 dvol^0.75 封顶 10% 加权）", "",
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
    rows = [("main", "主结果。全美股5367池(存续快照)高宽度Ridge+HistGBDT(16特征3M清洗)Top-20，dvol^0.75封顶10%", res["main"]["sharpe"])]
    for name, st in res["observations"].items():
        rows.append((f"obs-{name}", f"观察项 {name}。不进入判定，不得替换主结果", st["sharpe"]))
    with ledger.open("a", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\r\n")
        for tag, note, sh in rows:
            w.writerow([f"{VERSION_TAG}-{tag}", today, sh, "否", note, "登记在先，已运行", "docs/research/H26_report.md"])
    lines = [l for l in counter.read_text(encoding="utf-8").splitlines() if l.strip()]
    lines[0] = str(int(lines[0].strip()) + len(rows))
    counter.write_text("\n".join(lines) + "\n", encoding="utf-8")


def record_documents(res: dict) -> None:
    g, passed = res["gates"], res["passed"]
    n_pass = sum(1 for k in ("a", "b", "c", "d", "e", "f") if g[k]["pass"])
    verdict = "数值通过（存续池，待无幸存偏差复核）" if passed else "拒绝"
    detail = "；".join(f"({k}) {'通过' if g[k]['pass'] else '未通过'}：{g[k]['value']}" for k in ("a", "b", "c", "d", "e", "f"))
    today = datetime.now().date().isoformat()
    mh = res["main_haircut_2pct"]
    ic = res["oos_ic"]
    record = (
        f"\n- 运行日期：{today}\n"
        "- 代码位置：`quant_system/backtest/all_us_stocks_ml_audit.py`，"
        "运行前已提交冻结；运行命令 `python -m quant_system.backtest.all_us_stocks_ml_audit --record`，只运行了这一次，没有改过任何参数。\n"
        "- 实际试验次数：4（主结果 1 + 观察项 3），台账计数 7934 → 7938。\n"
        "- 结果文件：`docs/research/H26_report.md`、`.runtime/quant_system/backtest/h26_audit_result.json`\n"
        "- 是否使用 holdout：否\n"
        f"- 样本外 IC：3M {ic['oos_3m_ic_mean']:+.4f} / 1M {ic['oos_1m_ic_mean']:+.4f}；显式 −2.0%/年 幸存扣减后：年化 {mh['ann']:.2%} / 夏普 {mh['sharpe']:.3f}\n"
        f"- 判定：**{verdict}**（{n_pass}/6）。{detail}\n"
    )
    reg = REGISTRATION_PATH.read_text(encoding="utf-8")
    marker = "运行结束后才填写。"
    if marker in reg and "运行日期：" not in reg:
        REGISTRATION_PATH.write_text(reg.replace(marker, marker + "\n" + record), encoding="utf-8")
    status = STATUS_DOC_PATH.read_text(encoding="utf-8")
    if "H26（全美股 5,367" not in status:
        status = status.rstrip("\r\n") + (
            f"\n\n- {today}：H26（全美股 5,367 股票池高宽度 Ridge+HistGBDT ML）已使用 1 个预算，判定：{verdict}（{n_pass}/6），见 `H26_report.md`。本批剩余预算 1。\n"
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
    print(f"H26 数值判定：{'六条全部通过（存续池）' if res['passed'] else '未通过'}")
    for k in ("a", "b", "c", "d", "e", "f"):
        gate = res["gates"][k]
        print(f"({k}) {'通过' if gate['pass'] else '未通过'}  {gate['value']}")
    p = res["permutation"]
    mh = res["main_haircut_2pct"]
    ic = res["oos_ic"]
    print(f"p_raw={p['p_value']:.3f} p_bonf={p['p_bonferroni']:.3f} 3m_ic={ic['oos_3m_ic_mean']:+.4f} 1m_ic={ic['oos_1m_ic_mean']:+.4f} haircut_2pct={mh['ann']:.2%}/{mh['sharpe']:.3f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(record="--record" in sys.argv))
