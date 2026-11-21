"""Append Yahoo daily bars after the last local Lean bar and extend factor files.

Old bars stay as they are. New prices are the traded prices, stored in deci-cents.
New dividends and splits are inserted ahead of the 20501231 sentinel. Older factor
rows are scaled so their existing ratios stay the same.
"""

from __future__ import annotations

import json
import shutil
import urllib.request
import zipfile
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
ROOT = Path(r"F:\AI Quant\Lean\Data\equity\usa")
DAILY = ROOT / "daily"
FACTORS = ROOT / "factor_files"
BACKUP = ROOT / "_backup_20210331"
TICKERS = ["spy", "qqq", "iwm", "aapl", "ibm", "bac"]
PERIOD1 = 1614556800  # 2021-03-01
PERIOD2 = 1900000000
Q7 = Decimal("0.0000001")
Q8 = Decimal("0.00000001")


def fetch(symbol: str, period1: int = PERIOD1, period2: int = PERIOD2) -> dict:
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{symbol}?interval=1d&period1={period1}&period2={period2}"
        "&events=div%2Csplit&includeAdjustedClose=false"
    )
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=90) as response:
        payload = json.load(response)
    result = payload["chart"]["result"]
    if not result:
        raise RuntimeError(f"{symbol}: empty chart")
    return result[0]


def ny_date(timestamp: int):
    return datetime.fromtimestamp(timestamp, timezone.utc).astimezone(NY).date()


def deci(price: float) -> int:
    return int((Decimal(str(price)) * Decimal(10000)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def read_bars(ticker: str) -> tuple[str, list[str]]:
    path = DAILY / f"{ticker}.zip"
    with zipfile.ZipFile(path) as archive:
        name = archive.namelist()[0]
        lines = archive.read(name).decode("utf-8").splitlines()
    return name, [line for line in lines if line.strip()]


def parse_bar(line: str) -> tuple[str, int]:
    date = line.split(" ", 1)[0]
    close = int(line.split(",")[4])
    return date, close


def write_bars(ticker: str, entry_name: str, lines: list[str]) -> None:
    path = DAILY / f"{ticker}.zip"
    temp = path.with_suffix(".zip.tmp")
    with zipfile.ZipFile(temp, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(entry_name, "\n".join(lines) + "\n")
    temp.replace(path)


def price_scale(lines: list[str], bars: list[dict]) -> Decimal:
    """Local IBM closes sit 4.6% above Yahoo for every overlap year. Scale when that ratio is flat."""
    yahoo = {bar["date"].strftime("%Y%m%d"): Decimal(bar["close"]) for bar in bars}
    ratios = []
    for line in lines[-8:]:
        date, close = parse_bar(line)
        if date not in yahoo or yahoo[date] == 0:
            continue
        ratios.append(Decimal(close) / yahoo[date])
    if len(ratios) < 4:
        raise RuntimeError("not enough overlap bars to check the price scale")
    if max(ratios) / min(ratios) > Decimal("1.002"):
        raise RuntimeError(f"overlap scale is not stable: {min(ratios)} to {max(ratios)}")
    scale = sum(ratios) / Decimal(len(ratios))
    if abs(scale - 1) <= Decimal("0.002"):
        return Decimal("1")
    return scale


def previous_trading_day(dates: list, ex_date):
    prior = [item for item in dates if item < ex_date]
    if not prior:
        return None
    return prior[-1]


def drop_baked_splits(events: list[dict], scale: Decimal) -> list[dict]:
    """Drop a split already present as a flat price-level gap versus Yahoo.

    IBM's local bars sit on the pre-2021 basis, about 1046/1000 above Yahoo.
    Yahoo's quote series does not gap by that ratio, so writing the split
    again would adjust the same event twice.
    """
    kept = []
    for event in events:
        split = event["split"]
        if split != 1 and abs(scale * split - 1) <= Decimal("0.002"):
            print(f"skip baked split {event['date']} factor {split} scale {scale}")
            if event["dividend"] <= 0:
                continue
            event = {"date": event["date"], "dividend": event["dividend"], "split": Decimal("1")}
        kept.append(event)
    return kept


def load_events(chart: dict, trading_dates: list, last_factor_date: str) -> list[dict]:
    events = chart.get("events") or {}
    grouped: dict = {}
    last = datetime.strptime(last_factor_date, "%Y%m%d").date()

    for item in (events.get("dividends") or {}).values():
        ex_date = ny_date(int(item["date"]))
        row_date = previous_trading_day(trading_dates, ex_date)
        if row_date is None or row_date <= last:
            continue
        bucket = grouped.setdefault(row_date, {"dividend": Decimal("0"), "split": Decimal("1")})
        bucket["dividend"] += Decimal(str(item["amount"]))

    for item in (events.get("splits") or {}).values():
        numerator = Decimal(str(item.get("numerator") or "1"))
        denominator = Decimal(str(item.get("denominator") or "1"))
        if numerator == 0:
            raise RuntimeError(f"split numerator is 0: {item}")
        ex_date = ny_date(int(item["date"]))
        row_date = previous_trading_day(trading_dates, ex_date)
        if row_date is None or row_date <= last:
            continue
        bucket = grouped.setdefault(row_date, {"dividend": Decimal("0"), "split": Decimal("1")})
        bucket["split"] *= denominator / numerator

    return [{"date": day, **value} for day, value in sorted(grouped.items())]


def scale_factors(ticker: str, new_events: list[dict], closes: dict) -> tuple[int, int]:
    path = FACTORS / f"{ticker}.csv"
    original = [line.strip() for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    if not original or not original[-1].startswith("20501231"):
        raise RuntimeError(f"{ticker}: factor file has no 20501231 sentinel")

    price_factor = Decimal("1")
    split_factor = Decimal("1")
    built = []
    for event in reversed(new_events):
        reference = closes[event["date"]]
        if event["dividend"] > 0:
            if reference <= 0 or event["dividend"] >= reference:
                raise RuntimeError(f"{ticker}: dividend {event['dividend']} against close {reference} on {event['date']}")
            price_factor *= 1 - (event["dividend"] / reference)
        if event["split"] != 1:
            split_factor *= event["split"]
        built.append((event["date"], price_factor, split_factor, reference))
    built.reverse()

    rewritten = []
    for line in original[:-1]:
        date_text, price_text, split_text, reference_text = line.split(",")[:4]
        scaled_price = (Decimal(price_text) * price_factor).quantize(Q7, rounding=ROUND_HALF_UP)
        scaled_split = (Decimal(split_text) * split_factor).quantize(Q8, rounding=ROUND_HALF_UP)
        rewritten.append(f"{date_text},{format_number(scaled_price, 7)},{format_number(scaled_split, 8)},{reference_text}")

    for day, price, split, reference in built:
        rewritten.append(
            f"{day.strftime('%Y%m%d')},{format_number(price.quantize(Q7, rounding=ROUND_HALF_UP), 7)},"
            f"{format_number(split.quantize(Q8, rounding=ROUND_HALF_UP), 8)},{format_number(reference, 4)}"
        )
    rewritten.append(original[-1])
    path.write_text("\n".join(rewritten) + "\n", encoding="utf-8")
    dividends = sum(1 for event in new_events if event["dividend"] > 0)
    splits = sum(1 for event in new_events if event["split"] != 1)
    return dividends, splits


def format_number(value: Decimal, places: int) -> str:
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return text if text else "0"


def complete_bars(chart: dict) -> list[dict]:
    timestamps = chart["timestamp"]
    quote = chart["indicators"]["quote"][0]
    now = datetime.now(NY)
    bars = []
    for index, timestamp in enumerate(timestamps):
        close = quote["close"][index]
        if close is None or quote["open"][index] is None:
            continue
        day = ny_date(int(timestamp))
        if day == now.date() and now.time() < time(16, 5):
            continue
        bars.append(
            {
                "date": day,
                "open": deci(quote["open"][index]),
                "high": deci(quote["high"][index]),
                "low": deci(quote["low"][index]),
                "close": deci(close),
                "volume": int(quote["volume"][index] or 0),
            }
        )
    return bars


def backup_once() -> None:
    if BACKUP.exists():
        return
    BACKUP.mkdir()
    for ticker in TICKERS:
        shutil.copy2(DAILY / f"{ticker}.zip", BACKUP / f"{ticker}.zip")
        shutil.copy2(FACTORS / f"{ticker}.csv", BACKUP / f"{ticker}.factor.csv")


def rebuild_factors_only(ticker: str) -> None:
    """Rewrite one factor file from the pre-update backup. The price zip stays as it is."""
    backup = BACKUP / f"{ticker}.factor.csv"
    target = FACTORS / f"{ticker}.csv"
    if not backup.exists():
        raise RuntimeError(f"missing factor backup {backup}")
    shutil.copy2(backup, target)
    _entry_name, lines = read_bars(ticker)
    chart = fetch(ticker.upper())
    bars = complete_bars(chart)
    scale = price_scale(lines, bars)
    closes = {bar["date"]: (Decimal(bar["close"]) / Decimal(10000)) * scale for bar in bars}
    trading_dates = [bar["date"] for bar in bars]
    factor_lines = target.read_text(encoding="utf-8").splitlines()
    last_factor = [line.split(",")[0] for line in factor_lines if line and not line.startswith("20501231")][-1]
    events = drop_baked_splits(load_events(chart, trading_dates, last_factor), scale)
    for event in events:
        event["dividend"] *= scale
    missing = [event["date"] for event in events if event["date"] not in closes]
    if missing:
        raise RuntimeError(f"{ticker}: no close for {missing}")
    dividends, splits = scale_factors(ticker, events, closes)
    print(f"rebuilt {ticker} scale {scale} dividends {dividends} splits {splits} from {last_factor}")


def fill_price_gap(ticker: str) -> None:
    """Insert Yahoo bars into one internal hole. Factor rows are left as they are."""
    entry_name, lines = read_bars(ticker)
    dates = [parse_bar(line)[0] for line in lines]
    holes = []
    for left, right in zip(dates, dates[1:]):
        span = (datetime.strptime(right, "%Y%m%d") - datetime.strptime(left, "%Y%m%d")).days
        if span > 10:
            holes.append((left, right, span))
    if not holes:
        print(f"{ticker} has no price hole")
        return
    if len(holes) != 1:
        raise RuntimeError(f"{ticker}: expected one hole, found {holes}")
    left, right, span = holes[0]
    period1 = int(datetime(2004, 10, 1, tzinfo=timezone.utc).timestamp())
    period2 = int(datetime(2011, 5, 1, tzinfo=timezone.utc).timestamp())
    bars = complete_bars(fetch(ticker.upper(), period1, period2))
    by_date = {bar["date"].strftime("%Y%m%d"): bar for bar in bars}
    for edge in (left, right):
        if edge not in by_date:
            raise RuntimeError(f"{ticker}: Yahoo has no bar on {edge}")
        file_close = next(parse_bar(line)[1] for line in lines if line.startswith(edge))
        if abs(by_date[edge]["close"] - file_close) > 100:
            raise RuntimeError(
                f"{ticker}: edge {edge} file {file_close} yahoo {by_date[edge]['close']}"
            )
    mismatches = []
    for line in (FACTORS / f"{ticker}.csv").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("20501231"):
            continue
        date, _price, _split, reference = line.split(",")[:4]
        if not (left < date < right):
            continue
        if date not in by_date:
            mismatches.append(f"no yahoo bar {date}")
            continue
        yahoo_close = Decimal(by_date[date]["close"]) / Decimal(10000)
        if abs(yahoo_close - Decimal(reference)) > Decimal("0.05"):
            mismatches.append(f"{date} factor {reference} yahoo {yahoo_close}")
    if mismatches:
        raise RuntimeError(f"{ticker}: factor reference mismatch: {mismatches[:8]}")
    fresh = [bar for bar in bars if left < bar["date"].strftime("%Y%m%d") < right]
    if len(fresh) < 100:
        raise RuntimeError(f"{ticker}: only {len(fresh)} bars inside the hole")
    added = [
        f"{bar['date'].strftime('%Y%m%d')} 00:00,{bar['open']},{bar['high']},{bar['low']},{bar['close']},{bar['volume']}"
        for bar in fresh
    ]
    merged = []
    inserted = False
    for line in lines:
        if not inserted and line.startswith(right):
            merged.extend(added)
            inserted = True
        merged.append(line)
    if not inserted:
        raise RuntimeError(f"{ticker}: did not find the right edge {right}")
    backup = ROOT / "_backup_qqq_gap"
    backup.mkdir(exist_ok=True)
    destination = backup / f"{ticker}.zip"
    if not destination.exists():
        shutil.copy2(DAILY / f"{ticker}.zip", destination)
    write_bars(ticker, entry_name, merged)
    print(f"{ticker} filled {left} -> {right} calendar_days {span} bars {len(fresh)}")


def main() -> None:
    backup_once()
    ends = []
    for ticker in TICKERS:
        entry_name, lines = read_bars(ticker)
        last_date, last_close = parse_bar(lines[-1])
        chart = fetch(ticker.upper())
        bars = complete_bars(chart)
        scale = price_scale(lines, bars)
        match = next((bar for bar in bars if bar["date"].strftime("%Y%m%d") == last_date), None)
        if match is None:
            raise RuntimeError(f"{ticker}: Yahoo has no bar on {last_date}")
        scaled_close = int((Decimal(match["close"]) * scale).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if abs(scaled_close - last_close) > 100:
            raise RuntimeError(
                f"{ticker}: close mismatch on {last_date}. file {last_close} yahoo {match['close']} scale {scale}"
            )
        fresh = [bar for bar in bars if bar["date"].strftime("%Y%m%d") > last_date]
        if not fresh:
            print(f"{ticker} already current through {last_date[:4]}-{last_date[4:6]}-{last_date[6:]}")
            ends.append(f"{last_date[:4]}-{last_date[4:6]}-{last_date[6:]}")
            continue
        closes = {bar["date"]: (Decimal(bar["close"]) / Decimal(10000)) * scale for bar in bars}
        for bar in fresh:
            for field in ("open", "high", "low", "close"):
                bar[field] = int((Decimal(bar[field]) * scale).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        trading_dates = [bar["date"] for bar in bars]
        factor_lines = (FACTORS / f"{ticker}.csv").read_text(encoding="utf-8").splitlines()
        last_factor = [line.split(",")[0] for line in factor_lines if line and not line.startswith("20501231")][-1]
        events = drop_baked_splits(load_events(chart, trading_dates, last_factor), scale)
        for event in events:
            event["dividend"] *= scale
        added = [
            f"{bar['date'].strftime('%Y%m%d')} 00:00,{bar['open']},{bar['high']},{bar['low']},{bar['close']},{bar['volume']}"
            for bar in fresh
        ]
        write_bars(ticker, entry_name, lines + added)
        dividends, splits = scale_factors(ticker, events, closes)
        end = fresh[-1]["date"].isoformat()
        ends.append(end)
        print(
            f"{ticker} {last_date} -> {end} bars {len(fresh)} dividends {dividends} splits {splits} "
            f"close {fresh[-1]['close'] / 10000:.2f}"
        )
    print("COMMON_END", min(ends))


if __name__ == "__main__":
    import sys

    if len(sys.argv) == 3 and sys.argv[1] == "--rebuild-factors":
        rebuild_factors_only(sys.argv[2])
    elif len(sys.argv) == 3 and sys.argv[1] == "--fill-gap":
        fill_price_gap(sys.argv[2])
    else:
        main()
