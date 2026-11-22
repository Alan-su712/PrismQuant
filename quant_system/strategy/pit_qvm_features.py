"""严格因果的 31 特征 PIT 标普500 QVM + 股东回报面板（20 价量 + 6 SEC 质量成长 + 5 估值/回购/股息/投资）。

全部会计观测严格 filed < as_of 且 end <= as_of；训练标签严格清洗 label_end_idx <= decision_t。
"""

from __future__ import annotations

import math
import pickle
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import MEMBERS, PRICES, SAMPLE_END, Market
from quant_system.backtest.pit_pead_mcap_audit import CikStoreCache, resolve_cik_v2
from quant_system.strategy.pit_ml_features import (
    FEATURE_NAMES,
    ML_LOAD_FROM,
    build_ml_panel,
    rank_normalize_cs,
)
from quant_system.strategy.pit_ml_fund_features import (
    ALL_26_FEATURES,
    FUND_FEATURE_NAMES,
    extract_6_pit_fundamentals,
)
from quant_system.strategy.pit_quality_compounders import _fm

EXTRA_5_FEATURES: tuple[str, ...] = (
    "fcf_yield", "ebit_yield", "buyback_yield", "div_yield", "low_asset_growth",
)
ALL_31_FEATURES: tuple[str, ...] = ALL_26_FEATURES + EXTRA_5_FEATURES
MACRO_ETFS: tuple[str, ...] = ("SPY", "SHY", "QQQ", "HYG", "IEF", "GLD")


def load_qvm_market() -> tuple[Market, dict[str, int], np.ndarray, np.ndarray, np.ndarray]:
    """加载 2001-01-01 至 2024-12-31 的 PIT 标普500 + 宏观 ETF，含 close、hl_range、dividends。"""
    import duckdb
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)
    con = duckdb.connect()
    spans = con.execute(
        'SELECT ticker, CAST(start AS DATE) AS s, CAST("end" AS DATE) AS e FROM read_parquet(?) '
        'WHERE "end" IS NULL OR "end" >= TIMESTAMP \'2001-01-01\'',
        [str(MEMBERS)],
    ).df()
    tickers = sorted(set(spans["ticker"].astype(str)) | set(MACRO_ETFS))
    frame = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker,
               median(adj_close) AS adj, median(close) AS close,
               median(high) AS high, median(low) AS low,
               median(volume) AS volume, max(coalesce(dividends, 0.0)) AS div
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
    div = frame.pivot(index="d", columns="ticker", values="div").reindex(index=dates, columns=tickers).fillna(0.0)

    col_of = {t: i for i, t in enumerate(tickers)}
    far = pd.Timestamp("2100-01-01")
    member_spans = [
        (col_of[str(r.ticker)], pd.Timestamp(r.s), pd.Timestamp(r.e) if pd.notna(r.e) else far)
        for r in spans.itertuples(index=False)
    ]
    s0 = int(np.searchsorted(dates.values, np.datetime64(date(2009, 12, 31)), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)

    c_mat = np.array(close.to_numpy(float), copy=True)
    h_mat = high.to_numpy(float)
    l_mat = low.to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        ok_hl = (c_mat > 0) & (h_mat > 0) & (l_mat > 0) & (h_mat >= l_mat)
        hl_range = np.where(ok_hl, (h_mat - l_mat) / c_mat, np.nan)
    div_mat = np.array(div.to_numpy(float), copy=True)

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
    return mkt, {sym: col_of[sym] for sym in MACRO_ETFS}, hl_range, c_mat, div_mat


def extract_pit_valuation_payout(
    series: dict[str, list[dict]],
    share_rows: list[dict],
    as_of: date,
    close_t: float,
    sym: str,
    suffix: dict,
    max_filing_age_days: int = 457,
) -> tuple[float, float, float, float]:
    """提取 (fcf_yield, ebit_yield, buyback_yield, low_asset_growth)，严格 filed < as_of 且 end <= as_of。"""
    from data_layer.prices import company_cap_from_parts, suffix_product_after
    from data_layer.shares import class_labels, shares_asof

    fcf_y = ebit_y = buyback_y = low_ag = float("nan")
    fm = _fm()

    def _safe_ttm(key: str) -> float | None:
        val, _end, rows = fm._ttm(series.get(key) or [], as_of)
        if val is None or not rows:
            return None
        if any(not (r["filed"] < as_of and r["end"] <= as_of) for r in rows):
            return None
        if (as_of - max(r["filed"] for r in rows)).days > max_filing_age_days:
            return None
        v = float(val)
        return v if math.isfinite(v) else None

    # 1. 低资产增长（CMA）
    a_now = fm._latest_instant_row(series.get("assets") or [], as_of)
    a_prev = fm._latest_instant_row(series.get("assets") or [], as_of - timedelta(days=365))
    if (
        a_now is not None and a_prev is not None
        and a_now["filed"] < as_of and a_now["end"] <= as_of
        and a_prev["filed"] < as_of and a_prev["end"] < a_now["end"]
        and (as_of - a_now["filed"]).days <= max_filing_age_days
        and 270 <= (a_now["end"] - a_prev["end"]).days <= 460
        and float(a_now["value"]) > 0 and float(a_prev["value"]) > 0
    ):
        ag = float(a_now["value"]) / float(a_prev["value"]) - 1.0
        if math.isfinite(ag):
            low_ag = -ag

    # 2. 点时股数、点时市值与回购收益率（拆股一致）
    if not (math.isfinite(close_t) and close_t > 0) or not share_rows:
        return fcf_y, ebit_y, buyback_y, low_ag
    chosen_now = shares_asof(share_rows, as_of, max_filing_age_days)
    if not chosen_now or class_labels(chosen_now):
        return fcf_y, ebit_y, buyback_y, low_ag
    s_now = max(chosen_now, key=lambda r: (r["end"], r["filed"]))
    sh_now = float(s_now["value"])
    if not (math.isfinite(sh_now) and sh_now > 0):
        return fcf_y, ebit_y, buyback_y, low_ag

    mcap = company_cap_from_parts(close_t, sh_now, suffix, sym, s_now["end"])
    if math.isfinite(mcap) and mcap > 1e6:
        cfo = _safe_ttm("operating_cash_flow")
        capex = _safe_ttm("capex")
        oi = _safe_ttm("operating_income")
        if cfo is not None:
            fcf = cfo - max(0.0, capex) if capex is not None else cfo
            if math.isfinite(fcf):
                fcf_y = fcf / mcap
        if oi is not None and math.isfinite(oi):
            ebit_y = oi / mcap

    chosen_prev = shares_asof(share_rows, as_of - timedelta(days=365), max_filing_age_days)
    if chosen_prev and not class_labels(chosen_prev):
        s_prev = max(chosen_prev, key=lambda r: (r["end"], r["filed"]))
        sh_prev = float(s_prev["value"])
        gap = (s_now["end"] - s_prev["end"]).days
        if math.isfinite(sh_prev) and sh_prev > 0 and 270 <= gap <= 460:
            adj_now = sh_now * suffix_product_after(suffix, sym, s_now["end"])
            adj_prev = sh_prev * suffix_product_after(suffix, sym, s_prev["end"])
            if adj_prev > 0:
                ratio = adj_now / adj_prev - 1.0
                if math.isfinite(ratio) and -0.80 <= ratio <= 3.0:
                    buyback_y = -ratio

    return fcf_y, ebit_y, buyback_y, low_ag


def build_qvm_31_panel(
    mkt: Market,
    ret: np.ndarray,
    hl_range: np.ndarray,
    close_mat: np.ndarray,
    div_mat: np.ndarray,
    horizon_months: int = 3,
    min_dollar_volume: float = 20_000_000.0,
    cache_path: Path | None = None,
) -> list[dict]:
    """构建 31 特征 QVM + 股东回报严格点时面板（每个 CIK 只解析一次）。"""
    if cache_path is not None and cache_path.is_file():
        with cache_path.open("rb") as fh:
            return pickle.load(fh)
    from data_layer.plausibility import class_partner
    from data_layer.prices import normalize_symbol
    from data_layer.store import Store, symbol_cik_spans

    base_panel = build_ml_panel(
        mkt, ret, hl_range, horizon_months=horizon_months, min_dollar_volume=min_dollar_volume
    )
    spans = symbol_cik_spans()
    store = Store("v2")
    cache = CikStoreCache(store)
    suffix = store.suffix()

    for m in base_panel:
        t = m["t"]
        day = mkt.dates[t].date()
        cols = m["cols"]
        if len(cols) == 0:
            m["X"] = np.zeros((0, len(ALL_31_FEATURES)))
            continue
        f6 = np.full((len(cols), len(FUND_FEATURE_NAMES)), np.nan, dtype=float)
        e5 = np.full((len(cols), len(EXTRA_5_FEATURES)), np.nan, dtype=float)

        # 股息率（全期都有，仅用 [:t+1] 过去 252 个交易日）
        lo_d = max(0, t - 251)
        div_sum = div_mat[lo_d : t + 1, cols].sum(axis=0)
        cl_t = close_mat[t, cols]
        with np.errstate(divide="ignore", invalid="ignore"):
            e5[:, 3] = np.where((cl_t > 0) & np.isfinite(cl_t), div_sum / cl_t, np.nan)

        if day >= date(2009, 1, 1):
            for i, col in enumerate(cols):
                sym = normalize_symbol(mkt.tickers[int(col)])
                cik = resolve_cik_v2(cache, spans, sym, day)
                if cik is None:
                    continue
                series, srows, _ = cache.get(cik)
                f6[i] = extract_6_pit_fundamentals(series, day)
                if class_partner(sym) is None:
                    fcf_y, ebit_y, bb_y, low_ag = extract_pit_valuation_payout(
                        series, srows, day, float(cl_t[i]), sym, suffix
                    )
                    e5[i, 0], e5[i, 1], e5[i, 2], e5[i, 4] = fcf_y, ebit_y, bb_y, low_ag
        m["X"] = np.hstack([m["X"], rank_normalize_cs(f6), rank_normalize_cs(e5)])

    if cache_path is not None:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        with cache_path.open("wb") as fh:
            pickle.dump(base_panel, fh)
    return base_panel
