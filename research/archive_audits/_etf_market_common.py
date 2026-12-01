"""Shared strictly-sealed pre-2025 ETF panel loader and calendar helpers for archive audits."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Sequence

import numpy as np
import pandas as pd

from quant_system.paths import ROOT

DEFAULT_PRE2025_PRICES = ROOT / "data_clean" / "pre2025" / "prices.parquet"
DEFAULT_SAMPLE_END = date(2024, 12, 31)
DEFAULT_BASE_DATE = date(2009, 12, 31)
DEFAULT_LOAD_FROM = date(2008, 1, 1)


@dataclass
class EtfAuditMarket:
    dates: pd.DatetimeIndex
    adj: np.ndarray
    s0: int
    end_idx: int
    symbols: tuple[str, ...]

    def col(self, sym: str) -> int:
        return self.symbols.index(sym)


def load_etf_audit_market(
    symbols: Sequence[str],
    *,
    prices_path: Path = DEFAULT_PRE2025_PRICES,
    load_from: date = DEFAULT_LOAD_FROM,
    base_date: date = DEFAULT_BASE_DATE,
    sample_end: date = DEFAULT_SAMPLE_END,
) -> EtfAuditMarket:
    """Load pre-2025 adjusted closes via DuckDB with strict holdout ceiling enforcement."""
    import duckdb
    from research.data_layer.guard import ensure_parquet_max

    syms = tuple(symbols)
    ensure_parquet_max(prices_path, "date", sample_end)
    con = duckdb.connect()
    try:
        frame = con.execute(
            """
            SELECT CAST(date AS DATE) AS d, ticker, median(adj_close) AS adj
            FROM read_parquet(?)
            WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
              AND ticker IN (SELECT * FROM unnest(?))
            GROUP BY 1, 2
            """,
            [str(prices_path), load_from.isoformat(), sample_end.isoformat(), list(syms)],
        ).df()
    finally:
        con.close()

    frame["d"] = pd.to_datetime(frame["d"])
    dates = pd.DatetimeIndex(frame.loc[frame["ticker"] == "SPY", "d"].sort_values().unique())
    adj = frame.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=list(syms))
    s0 = int(np.searchsorted(dates.values, np.datetime64(base_date), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(sample_end), side="right") - 1)
    return EtfAuditMarket(
        dates=dates,
        adj=np.array(adj.to_numpy(float), copy=True),
        s0=s0,
        end_idx=end_idx,
        symbols=syms,
    )


def build_panel_returns(mkt: EtfAuditMarket) -> np.ndarray:
    """Compute forward-filled daily simple returns matrix with NaNs/Infs sanitized to 0.0."""
    filled = pd.DataFrame(mkt.adj).ffill()
    return np.array(
        filled.pct_change().replace([np.inf, -np.inf], np.nan).fillna(0.0).to_numpy(float),
        dtype=float,
        copy=True,
    )


def find_month_end_indices(mkt: EtfAuditMarket, *, min_idx: int | None = None) -> list[int]:
    """Return trading-day indices of calendar month-ends within [min_idx or s0, end_idx]."""
    lo = mkt.s0 if min_idx is None else int(min_idx)
    d = mkt.dates
    out = [i for i in range(len(d) - 1) if (d[i + 1].year, d[i + 1].month) != (d[i].year, d[i].month)]
    return [i for i in out if lo <= i <= mkt.end_idx]
