"""严格因果的 PIT 标普500 机器学习截面特征、防泄露标签清洗与组合构造。

所有特征在决策日 `t` 只读取 `[:t+1]`；训练标签严格清洗到 `label_end_idx <= decision_t`。
"""

from __future__ import annotations

import math
from datetime import date

import numpy as np
import pandas as pd
from scipy.stats import rankdata

from quant_system.backtest.pit_momentum_audit import MEMBERS, PRICES, SAMPLE_END, Market
from quant_system.strategy.pit_quality_compounders import liquidity_weights

ML_LOAD_FROM = date(2001, 1, 1)

FEATURE_NAMES: tuple[str, ...] = (
    "ret_1m", "ret_3m", "ret_6m_1m", "ret_12m_1m", "mom_accel",
    "fip_12m", "high_52w", "vol_21d", "vol_63d", "vol_252d",
    "vol_ratio", "max_ret_21d", "skew_63d", "beta_252d", "ivol_252d",
    "res_alpha_12m", "log_dvol_60d", "dvol_ratio", "amihud_63d", "hl_range_21d",
)


def load_ml_market() -> tuple[Market, int, np.ndarray]:
    """加载 2001-01-01 至 2024-12-31 的 PIT 标普500 + SPY/SHY/QQQ 与日内振幅。"""
    import duckdb
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)
    con = duckdb.connect()
    spans = con.execute(
        'SELECT ticker, CAST(start AS DATE) AS s, CAST("end" AS DATE) AS e FROM read_parquet(?) '
        'WHERE "end" IS NULL OR "end" >= TIMESTAMP \'2001-01-01\'',
        [str(MEMBERS)],
    ).df()
    tickers = sorted(set(spans["ticker"].astype(str)) | {"SPY", "SHY", "QQQ"})
    frame = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker,
               median(adj_close) AS adj, median(close) AS close,
               median(high) AS high, median(low) AS low, median(volume) AS volume
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN (SELECT * FROM unnest(?))
        GROUP BY 1, 2
        """,
        [str(PRICES), ML_LOAD_FROM.isoformat(), SAMPLE_END.isoformat(), tickers],
    ).df()
    con.close()
    frame["d"] = pd.to_datetime(frame["d"])
    dates = pd.DatetimeIndex(frame.loc[frame["ticker"] == "SPY", "d"].sort_values().unique())
    adj = frame.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=tickers)
    close = frame.pivot(index="d", columns="ticker", values="close").reindex(index=dates, columns=tickers)
    high = frame.pivot(index="d", columns="ticker", values="high").reindex(index=dates, columns=tickers)
    low = frame.pivot(index="d", columns="ticker", values="low").reindex(index=dates, columns=tickers)
    volume = frame.pivot(index="d", columns="ticker", values="volume").reindex(index=dates, columns=tickers)

    col_of = {t: i for i, t in enumerate(tickers)}
    far = pd.Timestamp("2100-01-01")
    member_spans = [
        (col_of[str(r.ticker)], pd.Timestamp(r.s), pd.Timestamp(r.e) if pd.notna(r.e) else far)
        for r in spans.itertuples(index=False)
    ]
    s0 = int(np.searchsorted(dates.values, np.datetime64(date(2009, 12, 31)), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)

    c_mat = close.to_numpy(float)
    h_mat = high.to_numpy(float)
    l_mat = low.to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        ok_hl = (c_mat > 0) & (h_mat > 0) & (l_mat > 0) & (h_mat >= l_mat)
        hl_range = np.where(ok_hl, (h_mat - l_mat) / c_mat, np.nan)

    mkt = Market(
        dates=dates,
        tickers=tickers,
        adj=np.array(adj.to_numpy(float), copy=True),
        dollar_volume=np.array((close * volume).to_numpy(float), copy=True),
        member_spans=member_spans,
        spy_col=col_of["SPY"],
        shy_col=col_of["SHY"],
        s0=s0,
        end_idx=end_idx,
    )
    return mkt, col_of["QQQ"], hl_range


def all_month_end_indices(mkt: Market, min_t: int = 252) -> list[int]:
    d = mkt.dates
    out = [i for i in range(len(d) - 1) if (d[i + 1].year, d[i + 1].month) != (d[i].year, d[i].month)]
    return [i for i in out if min_t <= i <= mkt.end_idx]


def rank_normalize_cs(raw: np.ndarray) -> np.ndarray:
    """对二维矩阵每列独立截面分位秩缩放到 [-0.5, +0.5]；缺失填 0.0（截面中位数）。"""
    out = np.zeros_like(raw, dtype=float)
    for j in range(raw.shape[1]):
        col = raw[:, j]
        valid = np.isfinite(col)
        n = int(valid.sum())
        if n >= 2:
            out[valid, j] = (rankdata(col[valid], method="average") - 0.5) / n - 0.5
    return out


def rank_normalize_1d(vals: np.ndarray) -> np.ndarray:
    out = np.zeros(len(vals), dtype=float)
    valid = np.isfinite(vals)
    n = int(valid.sum())
    if n >= 2:
        out[valid] = (rankdata(vals[valid], method="average") - 0.5) / n - 0.5
    return out


def compute_stock_features(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    hl_range: np.ndarray,
    spy_col: int,
    member: np.ndarray,
    t: int,
    min_dollar_volume: float = 20_000_000.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """在时刻 t 只用 [:t+1] 提取合格股票池及其 20 个截面标准化特征。"""
    if t < 252:
        return np.zeros(0, dtype=int), np.zeros(0), np.zeros((0, len(FEATURE_NAMES)))
    a_full = np.asarray(adj, dtype=float)[: t + 1]
    dv_full = np.asarray(dollar_volume, dtype=float)[: t + 1]
    hl_full = np.asarray(hl_range, dtype=float)[: t + 1]

    spy_a = a_full[t - 252 : t + 1, spy_col]
    if not np.all(np.isfinite(spy_a) & (spy_a > 0)):
        return np.zeros(0, dtype=int), np.zeros(0), np.zeros((0, len(FEATURE_NAMES)))

    win_px = a_full[t - 252 : t + 1]
    valid_px = np.all(np.isfinite(win_px) & (win_px > 0), axis=0)
    with np.errstate(invalid="ignore"):
        dvol_60 = np.nanmedian(dv_full[t - 59 : t + 1], axis=0)
    cols = np.flatnonzero(
        np.asarray(member, dtype=bool) & valid_px & np.isfinite(dvol_60) & (dvol_60 >= min_dollar_volume)
    )
    if len(cols) == 0:
        return cols, np.zeros(0), np.zeros((0, len(FEATURE_NAMES)))

    a = win_px[:, cols]  # (253, M) -> idx 252 is t
    r = a[1:] / a[:-1] - 1.0  # (252, M) -> t-251 .. t
    r_spy = spy_a[1:] / spy_a[:-1] - 1.0

    ret_1m = a[252] / a[231] - 1.0
    ret_3m = a[252] / a[189] - 1.0
    ret_6m_1m = a[231] / a[126] - 1.0
    ret_12m_1m = a[231] / a[0] - 1.0
    mom_accel = ret_6m_1m - (a[126] / a[0] - 1.0)
    r_skip = r[:231]
    fip_12m = -np.sign(ret_12m_1m) * ((r_skip < 0).mean(axis=0) - (r_skip > 0).mean(axis=0))
    high_52w = a[252] / a[1:].max(axis=0)

    vol_21d = r[231:].std(axis=0, ddof=1)
    vol_63d = r[189:].std(axis=0, ddof=1)
    vol_252d = r.std(axis=0, ddof=1)
    vol_ratio = vol_21d / np.maximum(vol_252d, 1e-8)
    max_ret_21d = r[231:].max(axis=0)

    r63 = r[189:]
    mu63 = r63.mean(axis=0)
    sd63 = r63.std(axis=0, ddof=1)
    skew_63d = np.where(sd63 > 1e-10, (((r63 - mu63) ** 3).mean(axis=0)) / np.maximum(sd63, 1e-10) ** 3, 0.0)

    X_capm = np.column_stack([np.ones(len(r_spy)), r_spy])
    coef_full = np.linalg.lstsq(X_capm, r, rcond=None)[0]
    beta_252d = coef_full[1]
    ivol_252d = (r - X_capm @ coef_full).std(axis=0, ddof=2)

    coef_12 = np.linalg.lstsq(X_capm[:231], r_skip, rcond=None)[0]
    sig_12 = (r_skip - X_capm[:231] @ coef_12).std(axis=0, ddof=2)
    res_alpha_12m = np.where(sig_12 > 1e-8, coef_12[0] / np.maximum(sig_12, 1e-8), 0.0)

    dv60_elig = dvol_60[cols]
    with np.errstate(invalid="ignore"):
        dv21 = np.nanmedian(dv_full[t - 20 : t + 1, cols], axis=0)
        dv126 = np.nanmedian(dv_full[t - 125 : t + 1, cols], axis=0)
        dv_63_mat = dv_full[t - 62 : t + 1, cols]
        amihud_63d = np.nanmean(np.abs(r63) / np.where(dv_63_mat > 1.0, dv_63_mat, np.nan), axis=0)
        hl_21d = np.nanmean(hl_full[t - 20 : t + 1, cols], axis=0)

    log_dvol_60d = np.log(np.maximum(dv60_elig, 1.0))
    dvol_ratio = dv21 / np.maximum(dv126, 1.0)

    raw = np.column_stack([
        ret_1m, ret_3m, ret_6m_1m, ret_12m_1m, mom_accel,
        fip_12m, high_52w, vol_21d, vol_63d, vol_252d,
        vol_ratio, max_ret_21d, skew_63d, beta_252d, ivol_252d,
        res_alpha_12m, log_dvol_60d, dvol_ratio, amihud_63d, hl_21d,
    ])
    return cols, dv60_elig, rank_normalize_cs(raw)


def build_ml_panel(
    mkt: Market,
    ret: np.ndarray,
    hl_range: np.ndarray,
    horizon_months: int = 1,
    min_dollar_volume: float = 20_000_000.0,
) -> list[dict]:
    """构造所有月末的严格因果特征 + 标签面板；每个标签记录完整已实现结束日 label_end_idx。"""
    rebal = all_month_end_indices(mkt, min_t=252)
    panel: list[dict] = []
    for k, t in enumerate(rebal):
        cols, dvols, X = compute_stock_features(
            mkt.adj, mkt.dollar_volume, hl_range, mkt.spy_col, mkt.member_at(t), t, min_dollar_volume
        )
        exec_start = t + 1
        y_rank: np.ndarray | None = None
        y_raw: np.ndarray | None = None
        label_end: int | None = None
        if k + horizon_months < len(rebal) and exec_start <= mkt.end_idx:
            end_i = rebal[k + horizon_months] + 1
            if end_i <= mkt.end_idx and len(cols) > 0:
                seg = ret[exec_start + 1 : end_i + 1][:, cols]
                y_raw = np.prod(1.0 + seg, axis=0) - 1.0
                y_rank = rank_normalize_1d(y_raw)
                label_end = end_i
        panel.append({
            "t": t,
            "exec": exec_start,
            "cols": cols,
            "dvols": dvols,
            "X": X,
            "y": y_rank,
            "y_raw": y_raw,
            "label_end_idx": label_end,
        })
    return panel


def collect_purged_training(
    panel: list[dict],
    decision_t: int,
    rolling_months: int | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """严格标签清洗：仅保留 label_end_idx <= decision_t 的样本，绝不泄露未来收益。"""
    chosen = [
        m for m in panel
        if m["y"] is not None and m["label_end_idx"] is not None and m["label_end_idx"] <= decision_t and len(m["cols"]) > 0
    ]
    if rolling_months is not None and len(chosen) > rolling_months:
        chosen = chosen[-rolling_months:]
    if not chosen:
        return np.zeros((0, len(FEATURE_NAMES))), np.zeros(0)
    return np.vstack([m["X"] for m in chosen]), np.concatenate([m["y"] for m in chosen])


def select_ml_weights(
    cols: np.ndarray,
    dvols: np.ndarray,
    scores: np.ndarray,
    current_cols: list[int] | tuple[int, ...],
    top_k: int = 25,
    keep_rank: int = 40,
    weight_cap: float = 0.10,
    equal_weight: bool = False,
) -> dict[int, float]:
    """按预测得分降序排名 + 缓冲选股 + sqrt(成交额) 封顶加权。"""
    if len(cols) == 0:
        return {}
    order = sorted(range(len(cols)), key=lambda i: (-float(scores[i]), int(cols[i])))
    rank_of = {int(cols[i]): r + 1 for r, i in enumerate(order)}
    dvol_of = {int(cols[i]): float(dvols[i]) for i in range(len(cols))}

    kept = [c for c in current_cols if c in rank_of and rank_of[c] <= keep_rank]
    kept.sort(key=lambda c: (rank_of[c], c))
    chosen = kept[:top_k]
    chosen_set = set(chosen)
    for i in order:
        if len(chosen) >= top_k:
            break
        col = int(cols[i])
        if col not in chosen_set:
            chosen.append(col)
            chosen_set.add(col)
    if not chosen:
        return {}

    class _P:
        pass

    p = _P()
    p.equal_weight = equal_weight  # type: ignore[attr-defined]
    p.weight_cap = weight_cap  # type: ignore[attr-defined]
    w = liquidity_weights([dvol_of[c] for c in chosen], p)  # type: ignore[arg-type]
    return {c: float(wi) for c, wi in zip(chosen, w)}
