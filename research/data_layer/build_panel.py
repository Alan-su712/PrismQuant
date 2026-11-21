"""Coverage panel and spot table. Does not run a strategy and does not write a NAV."""

from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))
sys.path.insert(0, str(ROOT / "research"))

import duckdb
import pandas as pd

import fundamental_momentum_backtest as fundamentals

from data_layer.evaluate import evaluate
from data_layer.guard import SAMPLE_END, ensure_glob_max, ensure_parquet_max
from data_layer.paths import DATA_DIR, FINSABER_GLOB, OUTPUT_DIR, OUTPUT_V2_DIR
from data_layer.plausibility import cap_and_price_diverge, class_partner
from data_layer.prices import normalize_symbol
from data_layer.status import (
    COVERAGE_FAIL_TEXT,
    MCAP_IMPLAUSIBLE,
    MULTICLASS_PRICE_MISSING,
    OK,
    SHARES_JUMP,
    SHARES_MISSING,
    STALE,
    CIK_GAP,
    year_disqualified,
)
from data_layer.store import Store

SAMPLE_END = date(2024, 12, 31)
FIRST_SIGNAL = date(2010, 1, 1)
HOLDINGS = ROOT / "research" / "experiments" / "v47_fcf_yield_momentum" / "fixed_outputs" / "adopted_holdings.csv"
SPOTS = (
    ("BRK-B", (date(2011, 9, 30), date(2014, 3, 31), date(2016, 12, 30), date(2020, 12, 31), date(2024, 6, 28))),
    ("META", (date(2014, 3, 31), date(2016, 12, 30), date(2018, 12, 31), date(2020, 12, 31), date(2024, 6, 28))),
    ("GOOGL", (date(2014, 3, 31), date(2016, 12, 30), date(2018, 12, 31), date(2020, 12, 31), date(2024, 6, 28))),
    ("GOOG", (date(2014, 3, 31), date(2016, 12, 30), date(2018, 12, 31), date(2020, 12, 31), date(2024, 6, 28))),
)


def as_date(value) -> date:
    if isinstance(value, date) and not hasattr(value, "hour"):
        return value
    return pd.Timestamp(value).date()


def month_ends(calendar: list[date]) -> list[date]:
    return [
        day for index, day in enumerate(calendar)
        if day >= FIRST_SIGNAL and day <= SAMPLE_END and index + 1 < len(calendar)
        and (calendar[index + 1].year, calendar[index + 1].month) != (day.year, day.month)
    ]


def load_calendar(max_date: date | None = None) -> list[date]:
    limit = SAMPLE_END if max_date is None else max_date
    ensure_parquet_max(DATA_DIR / "prices.parquet", "date", limit)
    connection = duckdb.connect()
    frame = connection.execute(
        """
        SELECT DISTINCT CAST(date AS DATE) AS day
        FROM read_parquet(?)
        WHERE ticker = 'SPY' AND close > 0
        ORDER BY 1
        """,
        [str(DATA_DIR / "prices.parquet")],
    ).df()
    connection.close()
    return [as_date(value) for value in frame["day"].tolist()]


def load_membership(signal_days: list[date], max_date: date | None = None) -> dict[date, set[str]]:
    limit = SAMPLE_END if max_date is None else max_date
    path = DATA_DIR / "membership_intervals.parquet"
    ensure_parquet_max(path, "start", limit)
    ensure_parquet_max(path, "end", limit)
    intervals = pd.read_parquet(path)
    intervals["ticker"] = intervals["ticker"].map(normalize_symbol)
    intervals["start"] = pd.to_datetime(intervals["start"]).dt.date
    intervals["end"] = pd.to_datetime(intervals["end"]).dt.date
    by_day = {}
    for day in signal_days:
        active = intervals.loc[
            (intervals["start"] <= day) & (intervals["end"].isna() | (intervals["end"] > day)),
            "ticker",
        ]
        by_day[day] = set(active)
    return by_day


def load_vendor(signal_days: list[date], max_date: date | None = None) -> pd.DataFrame:
    limit = SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"vendor request extends after {limit.isoformat()}")
    ensure_glob_max(FINSABER_GLOB, "date", limit)
    values = ",".join(f"(DATE '{day.isoformat()}')" for day in signal_days)
    connection = duckdb.connect()
    frame = connection.execute(
        f"""
        WITH signal_days(day) AS (VALUES {values}),
        raw AS (
            SELECT CAST(p.date AS DATE) AS day,
                   upper(replace(replace(CAST(p.symbol AS VARCHAR), '.', '-'), '/', '-')) AS symbol,
                   lpad(regexp_replace(CAST(p.cik AS VARCHAR), '\\.0$', ''), 10, '0') AS cik,
                   CAST(p.close AS DOUBLE) AS close
            FROM read_parquet(?) AS p
            JOIN signal_days AS s ON CAST(p.date AS DATE) = s.day
            WHERE p.cik IS NOT NULL
        )
        SELECT day, symbol,
               CASE WHEN count(DISTINCT cik) = 1 THEN min(cik) ELSE NULL END AS cik,
               median(close) AS close
        FROM raw
        GROUP BY day, symbol
        """,
        [FINSABER_GLOB],
    ).df()
    connection.close()
    frame["day"] = frame["day"].map(as_date)
    return frame


def load_price_map(signal_days: list[date], max_date: date | None = None) -> dict[tuple[date, str], float]:
    limit = SAMPLE_END if max_date is None else max_date
    if any(day > limit for day in signal_days):
        raise ValueError(f"price request extends after {limit.isoformat()}")
    ensure_parquet_max(DATA_DIR / "prices.parquet", "date", limit)
    values = ",".join(f"(DATE '{day.isoformat()}')" for day in signal_days)
    connection = duckdb.connect()
    frame = connection.execute(
        f"""
        WITH signal_days(day) AS (VALUES {values})
        SELECT CAST(p.date AS DATE) AS day,
               upper(replace(replace(p.ticker, '.', '-'), '/', '-')) AS ticker,
               median(CAST(p.close AS DOUBLE)) AS close
        FROM read_parquet(?) AS p
        JOIN signal_days AS s ON CAST(p.date AS DATE) = s.day
        WHERE p.close > 0
        GROUP BY 1, 2
        """,
        [str(DATA_DIR / "prices.parquet")],
    ).df()
    connection.close()
    return {
        (as_date(row.day), str(row.ticker)): float(row.close)
        for row in frame.itertuples(index=False)
    }


def has_fcf(series: dict, day: date) -> bool:
    cash, cash_end, _ = fundamentals._ttm(series.get("operating_cash_flow") or [], day)
    capex, capex_end, _ = fundamentals._ttm(series.get("capex") or [], day)
    if cash is None or capex is None or not cash_end or not capex_end:
        return False
    if abs((cash_end - capex_end).days) > 60:
        return False
    return math.isfinite(float(cash) - abs(float(capex)))


def assign_buckets(rows: list[dict]) -> None:
    by_year: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        if row["status"] == OK and row["market_cap"] is not None:
            by_year[row["year"]].append(row)
    for group in by_year.values():
        ordered = sorted(group, key=lambda item: item["market_cap"])
        count = len(ordered)
        for index, row in enumerate(ordered):
            if count < 3:
                row["size_bucket"] = "未分档"
                continue
            if index < count / 3:
                row["size_bucket"] = "小"
            elif index < 2 * count / 3:
                row["size_bucket"] = "中"
            else:
                row["size_bucket"] = "大"


def summarize(rows: list[dict]) -> dict:
    fcf_rows = [row for row in rows if row["fcf"]]
    def pack(group: list[dict]) -> dict:
        total = len(group)
        counts = defaultdict(int)
        for row in group:
            counts[row["status"]] += 1
        ok = counts[OK]
        ratio = (ok / total) if total else None
        return {
            "rows": total,
            "counts": dict(counts),
            "ok_ratio": ratio,
            "disqualified": bool(ratio is not None and year_disqualified(ratio)),
        }

    by_year = {}
    for year in sorted({row["year"] for row in fcf_rows}):
        by_year[str(year)] = pack([row for row in fcf_rows if row["year"] == year])
    by_year_bucket = {}
    for year in sorted({row["year"] for row in fcf_rows}):
        by_year_bucket[str(year)] = {}
        for bucket in ("大", "中", "小", "未分档"):
            subset = [row for row in fcf_rows if row["year"] == year and row["size_bucket"] == bucket]
            if subset:
                by_year_bucket[str(year)][bucket] = pack(subset)
    failed = {
        year: body for year, body in by_year.items() if body["disqualified"]
    }
    return {
        "member_months": len(rows),
        "fcf_months": len(fcf_rows),
        "by_year": by_year,
        "by_year_bucket": by_year_bucket,
        "failed_years": failed,
        "fail_text": COVERAGE_FAIL_TEXT if failed else "",
    }


def concentration(rows: list[dict]) -> list[dict]:
    missed = [row for row in rows if row["fcf"] and row["status"] != OK]
    counts = defaultdict(int)
    years = defaultdict(set)
    reasons = defaultdict(lambda: defaultdict(int))
    for row in missed:
        counts[row["symbol"]] += 1
        years[row["symbol"]].add(row["year"])
        reasons[row["symbol"]][row["status"]] += 1
    ordered = sorted(counts, key=lambda symbol: (-counts[symbol], symbol))
    return [
        {
            "symbol": symbol,
            "months": counts[symbol],
            "years": sorted(years[symbol]),
            "reasons": dict(reasons[symbol]),
        }
        for symbol in ordered[:40]
    ]


def holdings_impact(rows: list[dict], calendar: list[date]) -> dict:
    if not HOLDINGS.exists():
        return {"error": "adopted_holdings.csv missing"}
    held = pd.read_csv(HOLDINGS)
    previous = {calendar[index]: calendar[index - 1] for index in range(1, len(calendar))}
    held["signal"] = held["date"].map(lambda value: previous.get(date.fromisoformat(str(value))))
    lookup = {(row["day"], row["symbol"]): row for row in rows}
    matched = 0
    affected = 0
    reasons = defaultdict(int)
    for record in held.itertuples(index=False):
        signal = record.signal
        if signal is None:
            continue
        matched += 1
        row = lookup.get((signal.isoformat(), normalize_symbol(str(record.ticker))))
        if row is None or row["status"] != OK:
            affected += 1
            reasons[None if row is None else row["status"]] += 1
    return {
        "holding_rows": int(len(held)),
        "matched_to_prior_session": matched,
        "affected": affected,
        "affected_ratio": (affected / matched) if matched else None,
        "reasons": {str(key): value for key, value in reasons.items()},
        "note": "只读 adopted_holdings.csv。没有重算净值。",
    }


def apply_r3(rows: list[dict]) -> None:
    """Adjacent signal months. A flagged row stays missing and is not a cap."""
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        grouped[row["symbol"]].append(row)
    for group in grouped.values():
        group.sort(key=lambda item: item["day"])
        for previous, row in zip(group, group[1:]):
            if row["status"] != OK:
                continue
            if previous.get("raw_cap") is None or row.get("raw_cap") is None:
                continue
            if not previous.get("unadjusted_close") or not row.get("unadjusted_close"):
                continue
            cap_multiple = row["raw_cap"] / previous["raw_cap"]
            price_multiple = row["unadjusted_close"] / previous["unadjusted_close"]
            if cap_and_price_diverge(cap_multiple, price_multiple):
                row["shadow_cap"] = row["market_cap"]
                row["market_cap"] = None
                row["status"] = SHARES_JUMP
                row["detail"] = "相邻月份市值倍数与未复权价格倍数相差超过 2 倍"


def assign_carried_buckets(rows: list[dict]) -> None:
    """Terciles use the latest earlier OK cap, not a cap this rule just refused."""
    last: dict[str, float] = {}
    ordered = sorted(rows, key=lambda item: (item["day"], item["symbol"]))
    for row in ordered:
        symbol = row["symbol"]
        if row["status"] == OK and row["market_cap"] is not None:
            last[symbol] = float(row["market_cap"])
            row["carried_cap"] = float(row["market_cap"])
        else:
            row["carried_cap"] = last.get(symbol)
    by_year: dict[int, list[dict]] = defaultdict(list)
    for row in rows:
        if row.get("carried_cap") is not None:
            by_year[row["year"]].append(row)
    for group in by_year.values():
        ordered_caps = sorted(group, key=lambda item: item["carried_cap"])
        count = len(ordered_caps)
        for index, row in enumerate(ordered_caps):
            if count < 3:
                row["size_bucket"] = "未分档"
            elif index < count / 3:
                row["size_bucket"] = "小"
            elif index < 2 * count / 3:
                row["size_bucket"] = "中"
            else:
                row["size_bucket"] = "大"


def _pack_counts(group: list[dict]) -> dict:
    total = len(group)
    counts = defaultdict(int)
    for row in group:
        counts[row["status"]] += 1
    ok = counts[OK]
    ratio = (ok / total) if total else None
    return {
        "rows": total,
        "counts": dict(counts),
        "ok_ratio": ratio,
        "disqualified": bool(ratio is not None and year_disqualified(ratio)),
    }


def v2_breakdown(rows: list[dict]) -> dict:
    fcf_rows = [row for row in rows if row["fcf"]]
    codes = (
        OK, SHARES_MISSING, MULTICLASS_PRICE_MISSING, STALE, CIK_GAP,
        MCAP_IMPLAUSIBLE, SHARES_JUMP,
    )
    by_year = {}
    for year in sorted({row["year"] for row in fcf_rows}):
        group = [row for row in fcf_rows if row["year"] == year]
        packed = _pack_counts(group)
        total = packed["rows"] or 1
        packed["share"] = {code: packed["counts"].get(code, 0) / total for code in codes}
        by_year[str(year)] = packed
    by_bucket = {}
    for year in sorted({row["year"] for row in fcf_rows}):
        by_bucket[str(year)] = {}
        for bucket in ("大", "中", "小", "未分档"):
            subset = [
                row for row in fcf_rows
                if row["year"] == year and row["size_bucket"] == bucket
            ]
            if subset:
                by_bucket[str(year)][bucket] = _pack_counts(subset)
    top100 = {}
    for year in sorted({row["year"] for row in fcf_rows}):
        latest: dict[str, float] = {}
        for row in fcf_rows:
            if row["year"] == year and row.get("carried_cap") is not None:
                latest[row["symbol"]] = float(row["carried_cap"])
        names = sorted(latest, key=lambda symbol: (-latest[symbol], symbol))[:100]
        chosen = set(names)
        subset = [row for row in fcf_rows if row["year"] == year and row["symbol"] in chosen]
        top100[str(year)] = _pack_counts(subset)
        top100[str(year)]["names"] = len(chosen)
    missed = [row for row in fcf_rows if row["status"] != OK]
    missed_total = len(missed)
    by_symbol = defaultdict(int)
    for row in missed:
        by_symbol[row["symbol"]] += 1
    ordered_symbols = sorted(by_symbol, key=lambda symbol: (-by_symbol[symbol], symbol))
    running = 0
    top30 = []
    for symbol in ordered_symbols[:30]:
        running += by_symbol[symbol]
        top30.append({
            "symbol": symbol,
            "months": by_symbol[symbol],
            "cumulative_share": (running / missed_total) if missed_total else None,
        })
    multiclass_symbols = {
        row["symbol"] for row in rows if row.get("multiclass")
    }
    for symbol in list(multiclass_symbols):
        partner = class_partner(symbol)
        if partner:
            multiclass_symbols.add(partner)
    excluded = {}
    for year in sorted({row["year"] for row in fcf_rows}):
        group = [
            row for row in fcf_rows
            if row["year"] == year and row["symbol"] not in multiclass_symbols
        ]
        excluded[str(year)] = _pack_counts(group)
    return {
        "by_year": by_year,
        "by_bucket": by_bucket,
        "top100": top100,
        "missing_top30": top30,
        "missing_months": missed_total,
        "multiclass_symbols": sorted(multiclass_symbols),
        "excluding_multiclass": excluded,
        "note": "排除多类别只是计数。95% 门槛没有改，也没有据此决定能否使用某一年。",
    }


def spot_rows(versions: tuple[str, ...]) -> list[dict]:
    rows = []
    stores = {version: Store(version) for version in versions}
    try:
        for symbol, days in SPOTS:
            for day in days:
                for version in versions:
                    result = evaluate(
                        symbol, day, version, store=stores[version], is_member=True,
                    )
                    rows.append({
                        "symbol": symbol,
                        "day": day.isoformat(),
                        "version": version,
                        "cik": result.cik,
                        "vendor_cik": result.vendor_cik,
                        "status": result.status,
                        "unresolved": result.unresolved or "UNRESOLVED" in result.detail,
                        "shares": result.shares,
                        "share_end": result.share_end,
                        "share_filed": result.share_filed,
                        "share_tag": result.share_tag,
                        "market_cap": result.market_cap,
                        "shadow_cap": result.shadow_cap,
                        "unadjusted_close": result.unadjusted_close,
                        "siblings": list(result.siblings),
                        "detail": result.detail,
                    })
    finally:
        for item in stores.values():
            item.close()
    return rows


def main(version: str = "v1") -> None:
    out_dir = OUTPUT_V2_DIR if version == "v2" else OUTPUT_DIR
    out_dir.mkdir(parents=True, exist_ok=True)
    print("calendar", flush=True)
    calendar = load_calendar()
    signal_days = month_ends(calendar)
    print(f"signal_days {len(signal_days)} {signal_days[0]} {signal_days[-1]}", flush=True)
    membership = load_membership(signal_days)
    print("vendor", flush=True)
    vendor = load_vendor(signal_days)
    vendor_lookup = {}
    quote_lookup = {}
    for row in vendor.itertuples(index=False):
        cik = None if row.cik is None or (isinstance(row.cik, float) and math.isnan(row.cik)) else str(row.cik).zfill(10)
        vendor_lookup[(row.day, row.symbol)] = cik
        if row.close is not None and not (isinstance(row.close, float) and math.isnan(row.close)):
            quote_lookup[(row.day, row.symbol)] = float(row.close)
    print("prices", flush=True)
    price_map = load_price_map(signal_days)
    siblings: dict[tuple[date, str], list[str]] = defaultdict(list)
    for (day, symbol), cik in vendor_lookup.items():
        if cik:
            siblings[(day, cik)].append(symbol)
    store = Store(version)
    series_cache: dict[str, dict] = {}
    rows = []
    try:
        for index, day in enumerate(signal_days, start=1):
            if index % 20 == 0:
                print(f"month {index}/{len(signal_days)}", flush=True)
            for symbol in sorted(membership[day]):
                vendor_cik = vendor_lookup.get((day, symbol))
                sib = tuple(sorted(siblings.get((day, vendor_cik), [symbol]))) if vendor_cik else tuple()
                prices = {
                    name: price_map[(day, name)]
                    for name in sib
                    if (day, name) in price_map
                }
                if symbol not in prices and (day, symbol) in price_map:
                    prices[symbol] = price_map[(day, symbol)]
                partner = class_partner(symbol)
                if partner and (day, partner) in price_map:
                    prices[partner] = price_map[(day, partner)]
                sibling_quotes = {
                    name: quote_lookup[(day, name)]
                    for name in sib
                    if (day, name) in quote_lookup
                }
                result = evaluate(
                    symbol, day, version, store=store, vendor_cik=vendor_cik, siblings=sib,
                    prices=prices, sibling_quotes=sibling_quotes, is_member=True,
                )
                fcf = False
                if result.cik:
                    if result.cik not in series_cache:
                        payload = store.payload(result.cik) or {}
                        try:
                            series_cache[result.cik] = fundamentals._company_series(payload)
                        except (ValueError, KeyError, TypeError):
                            series_cache[result.cik] = {}
                    fcf = has_fcf(series_cache[result.cik], day)
                rows.append({
                    "day": day.isoformat(),
                    "year": day.year,
                    "symbol": symbol,
                    "cik": result.cik,
                    "status": result.status,
                    "unresolved": bool(result.unresolved or "UNRESOLVED" in result.detail),
                    "market_cap": result.market_cap,
                    "raw_cap": result.raw_cap,
                    "shadow_cap": result.shadow_cap,
                    "unadjusted_close": result.unadjusted_close,
                    "multiclass": bool(result.multiclass),
                    "detail": result.detail,
                    "fcf": fcf,
                    "size_bucket": "未分档",
                })
    finally:
        store.close()
    if version == "v2":
        apply_r3(rows)
        assign_carried_buckets(rows)
    else:
        assign_buckets(rows)
    summary = summarize(rows)
    summary["concentration"] = concentration(rows)
    summary["v47_holdings"] = holdings_impact(rows, calendar)
    if version == "v2":
        summary["v2"] = v2_breakdown(rows)
        summary["v1_brk_in_affected"] = brk_in_v1_affected(calendar)
        summary["v2_holdings_brk"] = holding_ticker_overlap(rows, calendar, "BRK-B")
    print("spots", flush=True)
    spot_versions = ("legacy", "v1", "v2") if version == "v2" else ("legacy", "v1")
    spots = spot_rows(spot_versions)
    if version == "v2":
        spots.extend(focus_year_rows(signal_days, membership))
    (out_dir / "coverage_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out_dir / "spots.json").write_text(
        json.dumps(spots, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    pd.DataFrame(rows).to_csv(out_dir / "coverage_rows.csv", index=False)
    print(
        f"rows {len(rows)} fcf {summary['fcf_months']} failed_years {sorted(summary['failed_years'])}",
        flush=True,
    )


def holding_ticker_overlap(rows: list[dict], calendar: list[date], ticker: str) -> dict:
    held = pd.read_csv(HOLDINGS)
    previous = {calendar[index]: calendar[index - 1] for index in range(1, len(calendar))}
    lookup = {(row["day"], row["symbol"]): row for row in rows}
    matched = 0
    affected = 0
    ticker_rows = 0
    ticker_affected = 0
    wanted = normalize_symbol(ticker)
    for record in held.itertuples(index=False):
        signal = previous.get(date.fromisoformat(str(record.date)))
        if signal is None:
            continue
        matched += 1
        name = normalize_symbol(str(record.ticker))
        row = lookup.get((signal.isoformat(), name))
        bad = row is None or row["status"] != OK
        if bad:
            affected += 1
        if name == wanted:
            ticker_rows += 1
            if bad:
                ticker_affected += 1
    return {
        "holding_rows": int(len(held)),
        "affected": affected,
        "matched": matched,
        "ticker": wanted,
        "ticker_rows": ticker_rows,
        "ticker_affected": ticker_affected,
    }


def brk_in_v1_affected(calendar: list[date]) -> dict:
    """How many of the saved v1 affected holding rows are BRK-B. Does not rerun v1."""
    path = OUTPUT_DIR / "coverage_rows.csv"
    if not path.exists() or not HOLDINGS.exists():
        return {"error": "v1 coverage or holdings missing"}
    frame = pd.read_csv(path)
    lookup = {
        (str(row.day), str(row.symbol)): str(row.status)
        for row in frame.itertuples(index=False)
    }
    previous = {calendar[index]: calendar[index - 1] for index in range(1, len(calendar))}
    held = pd.read_csv(HOLDINGS)
    affected = 0
    brk = 0
    brk_rows = 0
    for record in held.itertuples(index=False):
        signal = previous.get(date.fromisoformat(str(record.date)))
        if signal is None:
            continue
        status = lookup.get((signal.isoformat(), normalize_symbol(str(record.ticker))))
        ticker = normalize_symbol(str(record.ticker))
        if ticker == "BRK-B":
            brk_rows += 1
        if status != OK:
            affected += 1
            if ticker == "BRK-B":
                brk += 1
    return {
        "affected": affected,
        "brk_b_affected": brk,
        "brk_b_holding_rows": brk_rows,
        "holding_rows": int(len(held)),
    }


def focus_year_rows(signal_days: list[date], membership: dict[date, set[str]]) -> list[dict]:
    names = ("BRK-A", "BRK-B", "GOOGL", "GOOG", "META", "FB", "FOX", "FOXA", "NWS", "NWSA")
    last_by_year: dict[int, date] = {}
    for day in signal_days:
        last_by_year[day.year] = day
    store = Store("v2")
    rows = []
    try:
        for year, day in sorted(last_by_year.items()):
            for symbol in names:
                result = evaluate(
                    symbol, day, "v2", store=store,
                    is_member=symbol in membership.get(day, set()),
                )
                rows.append({
                    "symbol": symbol,
                    "day": day.isoformat(),
                    "version": "v2-year-end",
                    "status": result.status,
                    "shares": result.shares,
                    "share_end": result.share_end,
                    "market_cap": result.market_cap,
                    "shadow_cap": result.shadow_cap,
                    "unadjusted_close": result.unadjusted_close,
                    "in_panel": symbol in membership.get(day, set()),
                    "detail": result.detail,
                    "year": year,
                })
    finally:
        store.close()
    return rows


if __name__ == "__main__":
    chosen = sys.argv[1] if len(sys.argv) > 1 else "v1"
    main(chosen)
