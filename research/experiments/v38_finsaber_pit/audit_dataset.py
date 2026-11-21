"""审计公开 S&P 500 历史行情档案的覆盖、键完整性与点时成分匹配。"""

from __future__ import annotations

import csv
import json
import re
import zipfile
from bisect import bisect_right
from datetime import date
from pathlib import Path

import duckdb


ROOT = Path(__file__).resolve().parents[3]
PRICE_GLOB = str(ROOT / ".runtime" / "finsaber_v2_price" / "*.parquet")
PIT_MEMBERS = ROOT / ".runtime" / "pit_universe" / "sp500_components_history.csv"
COMPANYFACTS = ROOT / "data_clean" / "pre2025" / "companyfacts.zip"
SCHWAB_DAILY = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "daily"
OUTPUT = ROOT / ".runtime" / "finsaber_v2_price" / "audit.json"


def _normal_symbol(value: str) -> str:
    return re.sub(r"[./]", "-", value.strip().upper())


def _membership_snapshots() -> list[tuple[date, str]]:
    snapshots = []
    with PIT_MEMBERS.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            snapshots.append((date.fromisoformat(row["date"]), row["tickers"]))
    snapshots.sort(key=lambda item: item[0])
    return snapshots


def run() -> dict:
    connection = duckdb.connect()
    profile_sql = """
        SELECT
            count(*) AS rows,
            count(DISTINCT symbol) AS symbols,
            count(DISTINCT cik) AS ciks,
            count(DISTINCT date) AS sessions,
            min(date) AS first_date,
            max(date) AS last_date,
            count(*) - count(DISTINCT (date, symbol)) AS duplicate_symbol_date_rows,
            count(*) FILTER (WHERE cik IS NULL OR trim(CAST(cik AS VARCHAR)) = '') AS missing_cik_rows,
            count(*) FILTER (WHERE adjusted_close IS NULL OR adjusted_close <= 0) AS invalid_adjusted_close_rows,
            count(*) FILTER (WHERE close IS NULL OR close <= 0) AS invalid_close_rows,
            count(*) FILTER (WHERE open IS NULL OR open <= 0) AS invalid_open_rows,
            count(*) FILTER (WHERE high IS NULL OR high <= 0 OR low IS NULL OR low <= 0) AS invalid_high_low_rows
        FROM read_parquet(?)
    """
    profile = connection.execute(profile_sql, [PRICE_GLOB]).fetchone()
    profile_columns = [item[0] for item in connection.description]
    yearly = connection.execute(
        """
        SELECT extract(year FROM date) AS year, count(*) AS rows,
               count(DISTINCT symbol) AS symbols, count(DISTINCT date) AS sessions
        FROM read_parquet(?) GROUP BY 1 ORDER BY 1
        """,
        [PRICE_GLOB],
    ).fetchall()

    symbol_cik_rows = connection.execute(
        "SELECT DISTINCT symbol, cik FROM read_parquet(?) WHERE cik IS NOT NULL",
        [PRICE_GLOB],
    ).fetchall()
    companyfacts_names = {
        Path(name).stem.upper()
        for name in zipfile.ZipFile(COMPANYFACTS).namelist()
    }
    cik_matches = {
        str(cik).strip().zfill(10)
        for _symbol, cik in symbol_cik_rows
        if "CIK" + str(cik).strip().zfill(10) in companyfacts_names
    }
    ticker_cik_counts: dict[str, set[str]] = {}
    for symbol, cik in symbol_cik_rows:
        ticker_cik_counts.setdefault(str(symbol).upper(), set()).add(str(cik).strip().zfill(10))

    dates = [row[0] for row in connection.execute(
        "SELECT DISTINCT date FROM read_parquet(?) ORDER BY date", [PRICE_GLOB]
    ).fetchall()]
    monthly = []
    previous_month = None
    for index, day in enumerate(dates):
        month = day.year, day.month
        if index >= 253 and month != previous_month:
            monthly.append((index, day))
        previous_month = month
    signal_dates = [dates[index - 1] for index, _day in monthly]
    daily_rows = connection.execute(
        """
        SELECT date, symbol, cik FROM read_parquet(?)
        WHERE date IN (SELECT unnest(?))
        """,
        [PRICE_GLOB, signal_dates],
    ).fetchall()
    symbols_by_signal: dict[date, dict[str, str]] = {}
    for day, symbol, cik in daily_rows:
        symbols_by_signal.setdefault(day, {})[_normal_symbol(str(symbol))] = str(cik).strip().zfill(10)

    snapshots = _membership_snapshots()
    snapshot_dates = [item[0] for item in snapshots]
    coverage_rows = []
    for signal_day in signal_dates:
        snapshot_index = bisect_right(snapshot_dates, signal_day) - 1
        if snapshot_index < 0:
            continue
        member_day, member_csv = snapshots[snapshot_index]
        members = {
            _normal_symbol(value)
            for value in member_csv.split(",")
            if value.strip()
        }
        available = symbols_by_signal.get(signal_day, {})
        present = members.intersection(available)
        with_companyfacts = sum(
            1 for symbol in present if available[symbol] in cik_matches
        )
        coverage_rows.append({
            "signal_date": signal_day.isoformat(),
            "membership_snapshot_date": member_day.isoformat(),
            "snapshot_age_days": (signal_day - member_day).days,
            "member_count": len(members),
            "rows_with_price": len(present),
            "price_coverage": len(present) / len(members) if members else 0.0,
            "matched_to_companyfacts": with_companyfacts,
            "companyfacts_coverage_of_members": with_companyfacts / len(members) if members else 0.0,
            "missing_members": sorted(members - present),
        })

    coverage_summary = {}
    for label, start, end in (
        ("2016_2025", date(2016, 1, 1), date(2025, 12, 31)),
        ("2000_2025", date(2000, 1, 1), date(2025, 12, 31)),
    ):
        rows = [
            row for row in coverage_rows
            if start.isoformat() <= row["signal_date"] <= end.isoformat()
        ]
        if rows:
            coverage_summary[label] = {
                "rebalance_dates": len(rows),
                "min_price_coverage": min(row["price_coverage"] for row in rows),
                "median_price_coverage": sorted(row["price_coverage"] for row in rows)[len(rows) // 2],
                "min_companyfacts_coverage": min(row["companyfacts_coverage_of_members"] for row in rows),
                "median_companyfacts_coverage": sorted(
                    row["companyfacts_coverage_of_members"] for row in rows
                )[len(rows) // 2],
                "max_membership_snapshot_age_days": max(row["snapshot_age_days"] for row in rows),
            }

    schwab_overlap = {}
    for symbol, file_name in (("AAPL", "t_aapl.csv"), ("NVDA", "t_nvda.csv"), ("MSFT", "t_msft.csv")):
        local_file = SCHWAB_DAILY / file_name
        if not local_file.exists():
            continue
        overlap = connection.execute(
            """
            SELECT count(*),
                   median(abs(f.close - s.close) / s.close),
                   max(abs(f.close - s.close) / s.close),
                   min(f.adjusted_close / f.close),
                   max(f.adjusted_close / f.close),
                   median(f.adjusted_close / f.close)
            FROM read_parquet(?) f
            JOIN read_csv_auto(?, header=true) s USING (date)
            WHERE f.symbol = ? AND s.close > 0
            """,
            [PRICE_GLOB, str(local_file), symbol],
        ).fetchone()
        schwab_overlap[symbol] = {
            "overlap_rows": overlap[0],
            "median_relative_error_split_adjusted_close": overlap[1],
            "max_relative_error_split_adjusted_close": overlap[2],
            "min_adjusted_close_to_close_factor": overlap[3],
            "max_adjusted_close_to_close_factor": overlap[4],
            "median_adjusted_close_to_close_factor": overlap[5],
        }

    invalid_sample = connection.execute(
        """
        SELECT symbol, date, open, high, low, close, adjusted_close, volume
        FROM read_parquet(?)
        WHERE open IS NULL OR open <= 0 OR high IS NULL OR high <= 0
           OR low IS NULL OR low <= 0 OR close IS NULL OR close <= 0
           OR adjusted_close IS NULL OR adjusted_close <= 0
        ORDER BY date, symbol LIMIT 20
        """,
        [PRICE_GLOB],
    ).fetchall()

    result = {
        "source": "finsaber-team/FINSABER-V2-Data price_daily parquet",
        "source_url": "https://huggingface.co/datasets/finsaber-team/FINSABER-V2-Data",
        "source_license_label": "other; use only for local research until source terms are clarified",
        "price_grain": "one row per date and symbol",
        "profile": dict(zip(profile_columns, profile)),
        "annual_coverage": [
            {"year": row[0], "rows": row[1], "symbols": row[2], "sessions": row[3]}
            for row in yearly
        ],
        "symbol_cik_pairs": len(symbol_cik_rows),
        "tickers_with_multiple_ciks": {
            ticker: sorted(ciks)
            for ticker, ciks in ticker_cik_counts.items()
            if len(ciks) > 1
        },
        "companyfacts_cik_matches": len(cik_matches),
        "companyfacts_match_share_of_distinct_data_ciks": len(cik_matches) / int(profile[2]),
        "invalid_price_rows_sample": [
            {"symbol": row[0], "date": row[1].isoformat(), "open": row[2], "high": row[3],
             "low": row[4], "close": row[5], "adjusted_close": row[6], "volume": row[7]}
            for row in invalid_sample
        ],
        "schwab_overlap_check": schwab_overlap,
        "benchmark_symbols_present": connection.execute(
            "SELECT DISTINCT symbol FROM read_parquet(?) WHERE upper(symbol) IN ('SPY','QQQ') ORDER BY symbol",
            [PRICE_GLOB],
        ).fetchall(),
        "pit_membership_coverage": coverage_summary,
        "pit_membership_monthly_samples": coverage_rows,
        "limitations": [
            "S&P 500 历史成分来自 GitHub 汇总档，定期快照并非官方公司行动数据库。",
            "按最近可用成分快照匹配调仓信号日；快照间的成分变化可能存在短暂滞后。",
            "FINSABER 数据截至 2025-12-31，不含 2026 年行情。",
            "adjusted_close 相对 close 的差异依赖该数据提供方的复权定义；嘉信重叠核验仅覆盖 2016 年末以后。",
            "数据集未包含 SPY/QQQ 行情，基准需要独立来源。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    connection.close()
    return result


if __name__ == "__main__":
    report = run()
    print(json.dumps({
        "result_path": str(OUTPUT),
        "profile": report["profile"],
        "pit_membership_coverage": report["pit_membership_coverage"],
        "companyfacts_match_share_of_distinct_data_ciks": report[
            "companyfacts_match_share_of_distinct_data_ciks"
        ],
        "tickers_with_multiple_ciks": report["tickers_with_multiple_ciks"],
    }, ensure_ascii=False, indent=2, default=str))
