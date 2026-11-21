"""Unadjusted closes from the local split-adjusted close and the split suffix.

The adjustment is the same identity V47 uses for fix C:
raw(t) * shares * splits_between(share_end, t) = adjusted_close(t) * shares * suffix_after(share_end).
No forward fill.
"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

from .guard import SAMPLE_END, ensure_parquet_max, reject_holdout
from .paths import DATA_DIR, ROOT

sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))


def normalize_symbol(value: str) -> str:
    return value.strip().upper().replace(".", "-").replace("/", "-")


def load_split_suffix(prices_path: Path | None = None, max_date: date | None = None) -> dict:
    import duckdb

    path = prices_path or (DATA_DIR / "prices.parquet")
    limit = SAMPLE_END if max_date is None else max_date
    reject_holdout(path)
    ensure_parquet_max(path, "date", limit)
    connection = duckdb.connect()
    frame = connection.execute(
        """
        SELECT upper(replace(replace(ticker, '.', '-'), '/', '-')) AS ticker,
               CAST(date AS DATE) AS day,
               CAST(stock_splits AS DOUBLE) AS ratio
        FROM read_parquet(?)
        WHERE stock_splits IS NOT NULL AND stock_splits > 0 AND stock_splits <> 1
        """,
        [str(path)],
    ).df()
    connection.close()
    suffix = {}
    if frame.empty:
        return suffix
    for ticker, rows in frame.groupby("ticker", sort=False):
        rows = rows.groupby("day", sort=True)["ratio"].median()
        dates = [value.date() if hasattr(value, "date") else value for value in rows.index]
        ratios = [float(value) for value in rows.tolist()]
        products = [1.0] * (len(ratios) + 1)
        for index in range(len(ratios) - 1, -1, -1):
            products[index] = products[index + 1] * ratios[index]
        suffix[str(ticker)] = (dates, products)
    return suffix


def suffix_product_after(suffix: dict, symbol: str, day: date) -> float:
    item = suffix.get(normalize_symbol(symbol))
    if not item:
        return 1.0
    dates, products = item
    lo, hi = 0, len(dates)
    while lo < hi:
        mid = (lo + hi) // 2
        if dates[mid] <= day:
            lo = mid + 1
        else:
            hi = mid
    return float(products[lo]) if lo < len(products) else 1.0


def load_closes(symbols: list[str], day: date, prices_path: Path | None = None,
                max_date: date | None = None) -> dict[str, float]:
    import duckdb

    limit = SAMPLE_END if max_date is None else max_date
    if day > limit:
        raise ValueError(f"close request {day.isoformat()} is after {limit.isoformat()}")
    if not symbols:
        return {}
    path = prices_path or (DATA_DIR / "prices.parquet")
    reject_holdout(path)
    ensure_parquet_max(path, "date", limit)
    wanted = sorted({normalize_symbol(symbol) for symbol in symbols})
    connection = duckdb.connect()
    frame = connection.execute(
        """
        SELECT upper(replace(replace(ticker, '.', '-'), '/', '-')) AS ticker,
               CAST(close AS DOUBLE) AS close
        FROM read_parquet(?)
        WHERE date = ? AND close > 0
          AND upper(replace(replace(ticker, '.', '-'), '/', '-')) IN (SELECT * FROM unnest(?))
        """,
        [str(path), day, wanted],
    ).df()
    connection.close()
    return {str(row.ticker): float(row.close) for row in frame.itertuples(index=False)}


def company_cap_from_parts(close_adjusted: float, shares: float, suffix: dict,
                           symbol: str, share_end: date) -> float:
    factor = suffix_product_after(suffix, symbol, share_end)
    return float(close_adjusted) * float(shares) * factor
