"""审计嘉信日线与 MIT 许可的 S&P 500 点时成分、SEC CIK 覆盖。"""

from __future__ import annotations

import csv
import json
import re
import zipfile
from bisect import bisect_right
from collections import defaultdict
from datetime import date
from pathlib import Path

import duckdb


ROOT = Path(__file__).resolve().parents[3]
PIT_DIR = ROOT / ".runtime" / "pitindex_mit"
PRICE_GLOB = str(ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "daily" / "t_*.csv")
SPY_FILE = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "daily" / "spy.csv"
FINSABER_GLOB = str(ROOT / ".runtime" / "finsaber_v2_price" / "*.parquet")
COMPANYFACTS = ROOT / "data_clean" / "pre2025" / "companyfacts.zip"
SEC_TICKERS = ROOT / "research" / "data" / "intelligence" / "cache" / "company_tickers.json"
STOCK_UNIVERSE = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks" / "current_stock_universe.csv"
OUTPUT = ROOT / ".runtime" / "finsaber_v2_price" / "schwab_pit_audit.json"


def _normal_symbol(value: str) -> str:
    return re.sub(r"[./]", "-", value.strip().upper())


def _load_membership_events() -> list[tuple[date, str, str]]:
    events = []
    with (PIT_DIR / "sp500_seed.csv").open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            events.append((date.fromisoformat(row["effective_date"]), "seed", row["ticker"]))
    with (PIT_DIR / "sp500_changes.csv").open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            events.append((date.fromisoformat(row["date"]), row["action"], row["ticker"]))
    events.sort(key=lambda row: (row[0], 0 if row[1] == "seed" else 1, row[2]))
    return events


def _membership_on(events: list[tuple[date, str, str]], day: date) -> set[str]:
    members: set[str] = set()
    for event_day, action, ticker in events:
        if event_day > day:
            break
        symbol = _normal_symbol(ticker)
        if action == "seed" or action == "added":
            members.add(symbol)
        elif action == "removed":
            members.discard(symbol)
    return members


def _signal_dates(connection: duckdb.DuckDBPyConnection) -> list[date]:
    sessions = [row[0] for row in connection.execute(
        "SELECT CAST(date AS DATE) FROM read_csv_auto(?) ORDER BY 1",
        [str(SPY_FILE)],
    ).fetchall()]
    positions = []
    prior_month = None
    for index, day in enumerate(sessions):
        month = (day.year, day.month)
        if index and month != prior_month and day >= date(2017, 11, 1):
            positions.append(sessions[index - 1])
        prior_month = month
    return positions


def _current_cik_map() -> dict[str, str]:
    data = json.loads(SEC_TICKERS.read_text(encoding="utf-8"))
    rows = data.values() if isinstance(data, dict) else data
    mapping = {}
    for row in rows:
        symbol = _normal_symbol(str(row.get("ticker") or ""))
        if symbol:
            mapping[symbol] = str(row["cik_str"]).strip().zfill(10)
    with STOCK_UNIVERSE.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = _normal_symbol(str(row.get("symbol") or ""))
            schwab_symbol = _normal_symbol(str(row.get("schwab_symbol") or ""))
            if symbol in mapping and schwab_symbol:
                mapping.setdefault(schwab_symbol, mapping[symbol])
    return mapping


def run() -> dict:
    connection = duckdb.connect()
    signals = _signal_dates(connection)
    if not signals:
        raise RuntimeError("嘉信 SPY 日线没有可用调仓日")

    coverage_rows = connection.execute(
        """
        WITH raw AS (
            SELECT CAST(date AS DATE) AS day,
                   upper(regexp_extract(filename, 't_([^/]+)\\.csv', 1)) AS ticker
            FROM read_csv_auto(?, filename=true)
        ), signals AS (
            SELECT unnest(?) AS signal_day
        ), history AS (
            SELECT s.signal_day, r.ticker, count(*) AS bars
            FROM signals s
            JOIN raw r ON r.day > s.signal_day - INTERVAL '370 days'
                      AND r.day <= s.signal_day
            GROUP BY s.signal_day, r.ticker
        )
        SELECT signal_day, ticker, bars
        FROM history
        WHERE bars >= 240
        """,
        [PRICE_GLOB, signals],
    ).fetchall()
    schwab_symbols_by_day: dict[date, set[str]] = defaultdict(set)
    bars_by_day_symbol: dict[tuple[date, str], int] = {}
    for signal_day, ticker, bars in coverage_rows:
        normalized = _normal_symbol(ticker)
        schwab_symbols_by_day[signal_day].add(normalized)
        bars_by_day_symbol[(signal_day, normalized)] = bars

    cik_rows = connection.execute(
        """
        SELECT CAST(date AS DATE), symbol, cik
        FROM read_parquet(?)
        WHERE date IN (SELECT unnest(?))
        """,
        [FINSABER_GLOB, signals],
    ).fetchall()
    historical_cik_by_day_symbol: dict[tuple[date, str], str] = {}
    for signal_day, ticker, cik in cik_rows:
        if cik is not None:
            historical_cik_by_day_symbol[(signal_day, _normal_symbol(str(ticker)))] = (
                str(cik).strip().zfill(10)
            )

    finsaber_price_rows = connection.execute(
        """
        WITH raw AS (
            SELECT CAST(date AS DATE) AS day,
                   upper(symbol) AS ticker,
                   trim(CAST(cik AS VARCHAR)) AS cik
            FROM read_parquet(?)
        ), signals AS (
            SELECT unnest(?) AS signal_day
        ), history AS (
            SELECT s.signal_day, r.ticker, r.cik, count(*) AS bars
            FROM signals s
            JOIN raw r ON r.day > s.signal_day - INTERVAL '370 days'
                      AND r.day <= s.signal_day
            GROUP BY s.signal_day, r.ticker, r.cik
        )
        SELECT signal_day, ticker, cik
        FROM history
        WHERE bars >= 240
        """,
        [FINSABER_GLOB, signals],
    ).fetchall()
    finsaber_price_by_day_symbol: dict[tuple[date, str], set[str]] = defaultdict(set)
    for signal_day, ticker, cik in finsaber_price_rows:
        finsaber_price_by_day_symbol[(signal_day, _normal_symbol(str(ticker)))].add(
            str(cik).strip().zfill(10)
        )

    current_ciks = _current_cik_map()

    with zipfile.ZipFile(COMPANYFACTS) as archive:
        companyfacts_ciks = {
            Path(name).stem.upper().removeprefix("CIK").zfill(10)
            for name in archive.namelist()
            if Path(name).stem.upper().startswith("CIK")
        }

    events = _load_membership_events()
    monthly = []
    for signal_day in signals:
        members = _membership_on(events, signal_day)
        signal_ciks = {
            ticker: historical_cik_by_day_symbol.get((signal_day, ticker), current_ciks.get(ticker))
            for ticker in members
        }
        price_ciks = {
            historical_cik_by_day_symbol.get((signal_day, ticker), current_ciks.get(ticker))
            for ticker in schwab_symbols_by_day.get(signal_day, set())
        }
        price_ciks.discard(None)
        with_cik = {ticker for ticker, cik in signal_ciks.items() if cik is not None}
        with_schwab_price = {
            ticker for ticker in with_cik if signal_ciks[ticker] in price_ciks
        }
        with_finsaber_price = {
            ticker for ticker in with_cik
            if signal_ciks[ticker] in finsaber_price_by_day_symbol.get((signal_day, ticker), set())
        }
        with_price = with_schwab_price | with_finsaber_price
        with_facts = {
            ticker for ticker in with_cik if signal_ciks[ticker] in companyfacts_ciks
        }
        monthly.append({
            "signal_date": signal_day.isoformat(),
            "member_count": len(members),
            "schwab_price_and_240_bar_count": len(with_schwab_price),
            "schwab_price_coverage": len(with_schwab_price) / len(members) if members else 0.0,
            "finsaber_price_and_240_bar_count": len(with_finsaber_price),
            "finsaber_price_coverage": len(with_finsaber_price) / len(members) if members else 0.0,
            "combined_price_coverage": len(with_price) / len(members) if members else 0.0,
            "member_symbols_with_cik": len(with_cik),
            "sec_companyfacts_cik_count": len(with_facts),
            "companyfacts_coverage_of_members": len(with_facts) / len(members) if members else 0.0,
            "ambiguous_cik_symbols": sorted(
                ticker for ticker in with_cik
                if (signal_day, ticker) in historical_cik_by_day_symbol
                and ticker in current_ciks
                and historical_cik_by_day_symbol[(signal_day, ticker)] != current_ciks[ticker]
            ),
            "missing_schwab_symbols": sorted(members - with_price),
        })

    result = {
        "price_source": "嘉信本地日线 CSV；文件名按交易代码规范化",
        "pit_membership_source": "pitindex 公开数据；MIT 代码许可，种子成分来自 fja05680/sp500",
        "identity_crosswalk_source": "SEC company_tickers 当前代码映射；FINSABER-V2 本地历史 CIK 交叉表补历史代码，仅用于本地身份核对，不上传",
        "signal_period": [monthly[0]["signal_date"], monthly[-1]["signal_date"]],
        "rebalance_count": len(monthly),
        "minimum_schwab_price_coverage": min(row["schwab_price_coverage"] for row in monthly),
        "median_schwab_price_coverage": sorted(row["schwab_price_coverage"] for row in monthly)[len(monthly) // 2],
        "minimum_finsaber_price_coverage": min(row["finsaber_price_coverage"] for row in monthly),
        "median_finsaber_price_coverage": sorted(row["finsaber_price_coverage"] for row in monthly)[len(monthly) // 2],
        "minimum_combined_price_coverage": min(row["combined_price_coverage"] for row in monthly),
        "median_combined_price_coverage": sorted(row["combined_price_coverage"] for row in monthly)[len(monthly) // 2],
        "minimum_companyfacts_coverage": min(row["companyfacts_coverage_of_members"] for row in monthly),
        "median_companyfacts_coverage": sorted(
            row["companyfacts_coverage_of_members"] for row in monthly
        )[len(monthly) // 2],
        "monthly_coverage": monthly,
        "limitations": [
            "S&P 成分历史由免费公开资料重建，不是 S&P 官方授权数据库。",
            "FINSABER 页面将数据集许可证标为 other；这里只在本机核对 CIK，不上传其行情或交叉表。",
            "SEC CIK 文件存在不等于每个历史调仓日都有足够且已披露的财务字段，实际因子覆盖需逐期复核。",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    connection.close()
    return result


if __name__ == "__main__":
    report = run()
    print(json.dumps({
        "result_path": str(OUTPUT),
        "signal_period": report["signal_period"],
        "rebalance_count": report["rebalance_count"],
        "minimum_schwab_price_coverage": report["minimum_schwab_price_coverage"],
        "median_schwab_price_coverage": report["median_schwab_price_coverage"],
        "minimum_finsaber_price_coverage": report["minimum_finsaber_price_coverage"],
        "median_finsaber_price_coverage": report["median_finsaber_price_coverage"],
        "minimum_combined_price_coverage": report["minimum_combined_price_coverage"],
        "median_combined_price_coverage": report["median_combined_price_coverage"],
        "minimum_companyfacts_coverage": report["minimum_companyfacts_coverage"],
        "median_companyfacts_coverage": report["median_companyfacts_coverage"],
    }, ensure_ascii=False, indent=2))
