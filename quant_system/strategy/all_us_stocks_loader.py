"""全美股（5,367 只 NYSE + NASDAQ + AMEX，2016-10-31 至 2024-12-31）高速 DuckDB 加载器。

重要数据边界声明：
- 数据来源：data_clean/pre2025/schwab_all_stocks/daily/（严格校验 MAX(date) <= 2024-12-31，绝不读取 holdout/）。
- 幸存者偏差声明：该全美股快照仅包含当前存续上市代码，不含历史退市/破产公司；
  任何使用该加载器的回测必须同时报告：（1）显式 -2.0%/年 幸存者偏差压力测试；（2）同池随机置换检验（抵消股池级幸存偏差）。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import SAMPLE_END
from quant_system.paths import ROOT

SCHWAB_ALL_DIR = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks"
SCHWAB_DAILY_DIR = SCHWAB_ALL_DIR / "daily"
SCHWAB_UNIVERSE_CSV = SCHWAB_ALL_DIR / "current_stock_universe.csv"
NASDAQ_MARKETS = frozenset({"Q", "G", "S"})


@dataclass
class AllUsStocksMarket:
    dates: pd.DatetimeIndex
    tickers: list[str]
    markets: list[str]
    close: np.ndarray
    high: np.ndarray
    low: np.ndarray
    dollar_volume: np.ndarray
    ret: np.ndarray
    spy_col: int
    qqq_col: int
    stock_cols: list[int]
    nasdaq_mask: np.ndarray
    s0: int
    end_idx: int
    n_files_loaded: int
    n_sanitized_jumps: int


def _assert_ceiling(observed: date | None, label: str, max_date: date = SAMPLE_END) -> None:
    if observed is None:
        return
    if hasattr(observed, "date") and not isinstance(observed, date):
        observed = observed.date()
    if observed > max_date:
        raise RuntimeError(f"{label} contains {observed.isoformat()} after sealed ceiling {max_date.isoformat()}")


def load_all_us_stocks_market(
    eval_base_date: date = date(2017, 11, 30),
    max_date: date = SAMPLE_END,
) -> AllUsStocksMarket:
    """加载全部 NYSE+NASDAQ+AMEX 日线与 SPY/QQQ 基准，严格封死 <= 2024-12-31。"""
    if not SCHWAB_DAILY_DIR.exists() or not SCHWAB_UNIVERSE_CSV.exists():
        raise FileNotFoundError(f"Missing schwab_all_stocks directory: {SCHWAB_ALL_DIR}")

    glob_pat = (SCHWAB_DAILY_DIR / "t_*.csv").as_posix()
    spy_csv = (SCHWAB_DAILY_DIR / "spy.csv").as_posix()
    qqq_csv = (SCHWAB_DAILY_DIR / "qqq.csv").as_posix()
    uni_csv = SCHWAB_UNIVERSE_CSV.as_posix()

    con = duckdb.connect()
    try:
        # 1. Strict date ceiling verification across ALL files (never touch 2025+)
        obs_all = con.execute(
            f"""
            SELECT MAX(date), COUNT(DISTINCT filename)
            FROM read_csv('{glob_pat}',
              columns={{'date': 'DATE', 'open': 'DOUBLE', 'high': 'DOUBLE', 'low': 'DOUBLE', 'close': 'DOUBLE', 'volume': 'DOUBLE'}},
              header=true, filename=true, ignore_errors=true)
            WHERE date IS NOT NULL
            """
        ).fetchone()
        _assert_ceiling(obs_all[0], "schwab_all_stocks/daily/t_*.csv", max_date)
        n_files = int(obs_all[1] or 0)

        spy_df = con.execute(
            f"SELECT CAST(date AS DATE) AS d, close FROM read_csv('{spy_csv}', header=true) WHERE date IS NOT NULL ORDER BY 1"
        ).df()
        qqq_df = con.execute(
            f"SELECT CAST(date AS DATE) AS d, close FROM read_csv('{qqq_csv}', header=true) WHERE date IS NOT NULL ORDER BY 1"
        ).df()
        _assert_ceiling(pd.Timestamp(spy_df["d"].max()).date(), "spy.csv", max_date)
        _assert_ceiling(pd.Timestamp(qqq_df["d"].max()).date(), "qqq.csv", max_date)

        uni_df = con.execute(
            f"SELECT UPPER(cache_key) AS ck, symbol, listing_market FROM read_csv('{uni_csv}', header=true)"
        ).df()
        key_to_meta = {
            str(r.ck).upper(): (str(r.symbol), str(r.listing_market))
            for r in uni_df.itertuples(index=False)
        }

        raw_df = con.execute(
            f"""
            SELECT CAST(date AS DATE) AS d,
                   UPPER(regexp_extract(filename, '([^/\\\\]+)\\.csv$', 1)) AS ck,
                   close, high, low, volume
            FROM read_csv('{glob_pat}',
              columns={{'date': 'DATE', 'open': 'DOUBLE', 'high': 'DOUBLE', 'low': 'DOUBLE', 'close': 'DOUBLE', 'volume': 'DOUBLE'}},
              header=true, filename=true, ignore_errors=true)
            WHERE date IS NOT NULL AND close > 0 AND date <= CAST(? AS DATE)
            """,
            [max_date.isoformat()],
        ).df()
    finally:
        con.close()

    spy_df["d"] = pd.to_datetime(spy_df["d"])
    qqq_df["d"] = pd.to_datetime(qqq_df["d"])
    dates = pd.DatetimeIndex(spy_df["d"].sort_values().unique())
    date_to_idx = {d: i for i, d in enumerate(dates)}

    # Map cache keys to canonical symbols present in universe CSV
    raw_df["d"] = pd.to_datetime(raw_df["d"])
    raw_df = raw_df[raw_df["d"].isin(date_to_idx)]
    present_keys = sorted(k for k in raw_df["ck"].unique() if k in key_to_meta)
    # Deduplicate by symbol if any alias exists
    seen_sym: set[str] = set()
    kept_keys: list[str] = []
    stock_syms: list[str] = []
    stock_mkts: list[str] = []
    for k in present_keys:
        sym, mkt_code = key_to_meta[k]
        if sym in seen_sym or sym in ("SPY", "QQQ"):
            continue
        seen_sym.add(sym)
        kept_keys.append(k)
        stock_syms.append(sym)
        stock_mkts.append(mkt_code)

    key_to_col = {k: i for i, k in enumerate(kept_keys)}
    n_stk = len(stock_syms)
    tickers = stock_syms + ["SPY", "QQQ"]
    markets = stock_mkts + ["ETF", "ETF"]
    spy_col = n_stk
    qqq_col = n_stk + 1
    n_days, n_all = len(dates), len(tickers)

    close_mat = np.full((n_days, n_all), np.nan, dtype=float)
    high_mat = np.full((n_days, n_all), np.nan, dtype=float)
    low_mat = np.full((n_days, n_all), np.nan, dtype=float)
    dvol_mat = np.full((n_days, n_all), np.nan, dtype=float)

    # Fast vectorized scatter into dense numpy arrays
    sub = raw_df[raw_df["ck"].isin(key_to_col)]
    r_idx = sub["d"].map(date_to_idx).to_numpy(dtype=np.int64)
    c_idx = sub["ck"].map(key_to_col).to_numpy(dtype=np.int64)
    c_vals = sub["close"].to_numpy(dtype=float)
    h_vals = sub["high"].to_numpy(dtype=float)
    l_vals = sub["low"].to_numpy(dtype=float)
    v_vals = sub["volume"].to_numpy(dtype=float)

    close_mat[r_idx, c_idx] = c_vals
    high_mat[r_idx, c_idx] = h_vals
    low_mat[r_idx, c_idx] = l_vals
    dvol_mat[r_idx, c_idx] = c_vals * v_vals

    spy_s = spy_df.drop_duplicates("d").set_index("d")["close"].reindex(dates).to_numpy(float)
    qqq_s = qqq_df.drop_duplicates("d").set_index("d")["close"].reindex(dates).to_numpy(float)
    close_mat[:, spy_col] = spy_s
    close_mat[:, qqq_col] = qqq_s

    # Build daily returns matrix; sanitize absurd unadjusted reverse-split / bad-quote spikes (>300% single day)
    ret = np.zeros((n_days, n_all), dtype=float)
    with np.errstate(divide="ignore", invalid="ignore"):
        prev = close_mat[:-1]
        curr = close_mat[1:]
        valid = np.isfinite(prev) & np.isfinite(curr) & (prev > 0) & (curr > 0)
        raw_ret = np.where(valid, curr / prev - 1.0, 0.0)
    bad_jump = np.abs(raw_ret) > 3.0
    n_sanitized = int(bad_jump.sum())
    raw_ret = np.where(bad_jump, 0.0, raw_ret)
    ret[1:] = raw_ret

    s0 = int(np.searchsorted(dates.values, np.datetime64(eval_base_date), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(max_date), side="right") - 1)
    nasdaq_mask = np.array([m in NASDAQ_MARKETS for m in stock_mkts], dtype=bool)

    return AllUsStocksMarket(
        dates=dates,
        tickers=tickers,
        markets=markets,
        close=close_mat,
        high=high_mat,
        low=low_mat,
        dollar_volume=dvol_mat,
        ret=ret,
        spy_col=spy_col,
        qqq_col=qqq_col,
        stock_cols=list(range(n_stk)),
        nasdaq_mask=nasdaq_mask,
        s0=s0,
        end_idx=end_idx,
        n_files_loaded=n_files,
        n_sanitized_jumps=n_sanitized,
    )


def month_ends_all_us(dates: pd.DatetimeIndex, start_idx: int, end_idx: int) -> list[int]:
    out = []
    for i in range(len(dates) - 1):
        if (dates[i + 1].year, dates[i + 1].month) != (dates[i].year, dates[i].month):
            if start_idx <= i < end_idx:
                out.append(i)
    return out


def apply_survivorship_haircut(nav: np.ndarray, annual_haircut: float = 0.02) -> np.ndarray:
    """对存在幸存者偏差的净值曲线施加显式年化衰减压力测试（例如 -2.0%/年）。"""
    n = len(nav)
    if n <= 1:
        return nav.copy()
    daily_drag = (1.0 - annual_haircut) ** (1.0 / 252.0)
    factors = daily_drag ** np.arange(n, dtype=float)
    return nav * factors
