"""嘉信官方行情的只读缓存。不会读取账户、持仓或下单接口。"""

from __future__ import annotations

import csv
import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import zipfile
from zoneinfo import ZoneInfo
from universe import SEMICONDUCTOR_WATCHLIST
import schwab_oauth

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data_clean" / "pre2025" / "schwab"
DAILY_DIR = DATA_DIR / "daily"
MINUTE_DIR = DATA_DIR / "minute"
OPTION_ARCHIVE_DIR = DATA_DIR / "options"
OPTION_LATEST = DATA_DIR / "latest_options.json"
ALL_STOCKS_DIR = ROOT / "data_clean" / "pre2025" / "schwab_all_stocks"
ALL_STOCKS_DAILY_DIR = ALL_STOCKS_DIR / "daily"
ALL_STOCKS_UNIVERSE = ALL_STOCKS_DIR / "current_stock_universe.csv"
ALL_STOCKS_LATEST_QUOTES = ALL_STOCKS_DIR / "latest_quotes.csv"
ALL_STOCKS_QUOTE_REPORT = ALL_STOCKS_DIR / "latest_quotes_refresh.json"
API_ROOT = "https://api.schwabapi.com/marketdata/v1"
QUOTE_BATCH_SIZE = 500
NEW_YORK = ZoneInfo("America/New_York")
EXCLUDED = {"BNO", "EEM", "IWM", "QQQ", "SHY", "SPY", "USO", "UW"}
OPTION_SNAPSHOT_FIELDS = (
    "symbol", "description", "putCall", "underlyingSymbol", "expirationDate",
    "daysToExpiration", "strikePrice", "bid", "ask", "mark", "quoteTimeInLong",
    "tradeTimeInLong", "openInterest", "totalVolume", "volatility", "delta",
    "gamma", "theta", "vega", "rho", "multiplier",
)


class SchwabMarketDataError(RuntimeError):
    pass


def _refuse_sealed_write(path: Path) -> None:
    """The default cache is the pre-2025 extract. Do not write into it or holdout."""
    resolved = Path(path).resolve()
    for banned in (ROOT / "data_clean", ROOT / "holdout"):
        base = banned.resolve()
        if resolved == base or base in resolved.parents:
            raise SchwabMarketDataError(f"封存样本拒绝写入: {resolved}")


def credentials() -> str:
    return os.environ.get("SCHWAB_ACCESS_TOKEN", "").strip()


def ready() -> bool:
    return schwab_oauth.ready() or bool(credentials())


def _get_json(url: str, params: dict, timeout: int = 45) -> dict:
    if schwab_oauth.ready():
        try:
            response = schwab_oauth.client().session.get(
                url,
                params=params,
                headers={"Accept": "application/json"},
                timeout=timeout,
            )
            if response.status_code == 401:
                raise SchwabMarketDataError("嘉信授权无效或已过期，请重新授权")
            if response.status_code == 429:
                raise SchwabMarketDataError("嘉信行情请求触发限流")
            if response.status_code >= 400:
                raise SchwabMarketDataError(f"嘉信行情请求失败，HTTP {response.status_code}")
            return response.json()
        except SchwabMarketDataError:
            raise
        except Exception as error:
            raise SchwabMarketDataError(f"嘉信行情请求失败：{type(error).__name__}") from None

    token = credentials()
    if not token:
        raise SchwabMarketDataError("未配置嘉信官方只读行情访问令牌")
    query = urllib.parse.urlencode(params)
    request = urllib.request.Request(
        f"{url}?{query}",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise SchwabMarketDataError("嘉信行情访问令牌无效或已过期") from None
        if error.code == 429:
            raise SchwabMarketDataError("嘉信行情请求触发限流") from None
        raise SchwabMarketDataError(f"嘉信行情请求失败，HTTP {error.code}") from None
    except Exception as error:
        raise SchwabMarketDataError(f"嘉信行情请求失败：{type(error).__name__}") from None


def available_local_tickers() -> list[str]:
    source = ROOT / "Lean" / "Data" / "equity" / "usa" / "daily"
    symbols = {
        path.stem.upper()
        for path in source.glob("*.zip")
        if path.stem.upper() == "SPY" or path.stem.upper() not in EXCLUDED
    }
    return sorted(symbols | {"SPY", "QQQ", *SEMICONDUCTOR_WATCHLIST})


def _request(symbol: str, period_type: str, period: int, frequency_type: str, frequency: int) -> dict:
    payload = _get_json(
        f"{API_ROOT}/pricehistory",
        {
            "symbol": symbol,
            "periodType": period_type,
            "period": period,
            "frequencyType": frequency_type,
            "frequency": frequency,
            "needExtendedHoursData": "false",
        },
    )
    if not isinstance(payload, dict) or not isinstance(payload.get("candles"), list):
        raise SchwabMarketDataError(f"{symbol} 行情响应格式不完整")
    return payload


def chart_history(symbol: str, interval: str = "daily") -> dict:
    ticker = str(symbol or "").strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,9}", ticker):
        raise SchwabMarketDataError("请输入有效的美股代码")
    settings = {
        "daily": ("month", 6, "daily", 1),
        "5m": ("day", 5, "minute", 5),
    }
    if interval not in settings:
        raise SchwabMarketDataError("K线周期不受支持")
    if not ready():
        raise SchwabMarketDataError("尚未完成嘉信行情授权")
    period_type, period, frequency_type, frequency = settings[interval]
    payload = _request(ticker, period_type, period, frequency_type, frequency)
    candles = []
    for row in payload["candles"]:
        try:
            candle = {
                "datetime": int(row["datetime"]),
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row.get("volume") or 0),
            }
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if not all(math.isfinite(candle[key]) for key in ("open", "high", "low", "close", "volume")):
            continue
        if min(candle["open"], candle["high"], candle["low"], candle["close"]) <= 0:
            continue
        candles.append(candle)
    candles.sort(key=lambda candle: candle["datetime"])
    if not candles:
        raise SchwabMarketDataError(f"嘉信没有返回 {ticker} 的可用K线")
    return {
        "ticker": ticker,
        "interval": interval,
        "source": "嘉信官方历史行情",
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "candles": candles[-600:],
    }


def _factor_rows(ticker: str) -> list[tuple[date, float, float]]:
    path = ROOT / "Lean" / "Data" / "equity" / "usa" / "factor_files" / f"{ticker.lower()}.csv"
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        parts = line.split(",")
        try:
            rows.append((datetime.strptime(parts[0], "%Y%m%d").date(), float(parts[1]), float(parts[2])))
        except (IndexError, ValueError):
            continue
    return sorted(rows)


def _factor_on(rows: list[tuple[date, float, float]], day: date) -> tuple[float, float]:
    price_factor = split_factor = 1.0
    for factor_day, row_price_factor, row_split_factor in reversed(rows):
        if factor_day < day:
            break
        price_factor, split_factor = row_price_factor, row_split_factor
    return price_factor, split_factor


def _lean_raw_closes(ticker: str) -> dict[date, float]:
    path = ROOT / "Lean" / "Data" / "equity" / "usa" / "daily" / f"{ticker.lower()}.zip"
    if not path.exists():
        return {}
    result = {}
    try:
        with zipfile.ZipFile(path) as archive:
            names = [name for name in archive.namelist() if not name.endswith("/")]
            if not names:
                return {}
            for line in archive.read(names[0]).decode("utf-8", errors="replace").splitlines():
                parts = line.split(",")
                try:
                    day = datetime.strptime(parts[0][:8], "%Y%m%d").date()
                    result[day] = float(parts[4]) / 10000.0
                except (IndexError, ValueError):
                    continue
    except (OSError, zipfile.BadZipFile):
        return {}
    return result


def _verified_adjustment(candles_by_ticker: dict[str, list[dict]]) -> dict:
    combined: dict[str, list[float]] = {"raw": [], "split_adjusted": [], "total_return_adjusted": []}
    split_sensitive = {"raw": [], "split_adjusted": []}
    dividend_sensitive = {"split_adjusted": [], "total_return_adjusted": []}
    for ticker, candles in candles_by_ticker.items():
        raw_closes = _lean_raw_closes(ticker)
        factors = _factor_rows(ticker)
        if not factors:
            continue
        for candle in candles:
            try:
                day = datetime.fromtimestamp(int(candle["datetime"]) / 1000, timezone.utc).date()
                close = float(candle["close"])
                raw = raw_closes[day]
            except (KeyError, TypeError, ValueError, OSError):
                continue
            if close <= 0 or raw <= 0:
                continue
            price_factor, split_factor = _factor_on(factors, day)
            candidates = {
                "raw": raw,
                "split_adjusted": raw * split_factor,
                "total_return_adjusted": raw * price_factor * split_factor,
            }
            for mode, candidate in candidates.items():
                if candidate > 0:
                    error = abs(close / candidate - 1.0)
                    combined[mode].append(error)
                    if mode in split_sensitive and abs(split_factor - 1.0) > 0.005:
                        split_sensitive[mode].append(error)
                    if mode in dividend_sensitive and abs(price_factor - 1.0) > 0.002:
                        dividend_sensitive[mode].append(error)
    medians = {}
    means = {}
    counts = {}
    for mode, values in combined.items():
        counts[mode] = len(values)
        if values:
            values.sort()
            medians[mode] = round(values[len(values) // 2], 6)
            means[mode] = round(sum(values) / len(values), 6)
    def best_mode(values: dict[str, list[float]]) -> str | None:
        ranked = []
        for name, errors in values.items():
            if len(errors) < 100:
                continue
            ordered = sorted(errors)
            median = ordered[len(ordered) // 2]
            if median <= 0.02:
                ranked.append((name, median))
        ranked.sort(key=lambda item: item[1])
        if ranked and (len(ranked) == 1 or ranked[1][1] - ranked[0][1] >= 0.002):
            return ranked[0][0]
        return None

    dividend_mode = best_mode(dividend_sensitive)
    mode = (
        "total_return_adjusted"
        if dividend_mode == "total_return_adjusted"
        else best_mode(split_sensitive) or "unknown"
    )
    return {
        "mode": mode,
        "median_relative_error": medians,
        "mean_relative_error": means,
        "overlap_rows": counts,
        "split_sensitive_rows": {name: len(values) for name, values in split_sensitive.items()},
        "split_sensitive_median_relative_error": {
            name: round(sorted(values)[len(values) // 2], 6)
            for name, values in split_sensitive.items() if values
        },
        "dividend_sensitive_rows": {name: len(values) for name, values in dividend_sensitive.items()},
        "dividend_sensitive_median_relative_error": {
            name: round(sorted(values)[len(values) // 2], 6)
            for name, values in dividend_sensitive.items() if values
        },
        "verified_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }


def _write_candles(path: Path, candles: list[dict], minute: bool) -> int:
    _refuse_sealed_write(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    for candle in candles:
        try:
            stamp = int(candle["datetime"]) / 1000
            when = datetime.fromtimestamp(stamp, timezone.utc)
            key = when.isoformat(timespec="minutes") if minute else when.date().isoformat()
            values = [
                key,
                float(candle["open"]),
                float(candle["high"]),
                float(candle["low"]),
                float(candle["close"]),
                float(candle.get("volume") or 0),
            ]
        except (KeyError, TypeError, ValueError, OSError):
            continue
        if values[1] <= 0 or values[2] <= 0 or values[3] <= 0 or values[4] <= 0:
            continue
        rows.append(values)
    rows.sort(key=lambda row: row[0])
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["time" if minute else "date", "open", "high", "low", "close", "volume"])
        writer.writerows(rows)
    return len(rows)


def refresh(tickers: list[str] | None = None, include_minute: bool = True) -> dict:
    _refuse_sealed_write(DATA_DIR)
    symbols = sorted(set(item.upper() for item in (tickers or available_local_tickers())) | {"SPY", "QQQ"})
    if not symbols:
        raise SchwabMarketDataError("没有可更新的股票代码")
    if not ready():
        raise SchwabMarketDataError(
            "没有检测到嘉信官方行情访问令牌；本次未连接嘉信，现有本地数据仍可用于探索性研究"
        )
    updated = []
    failures = []
    minute_rows = 0
    verification_samples = {}
    for symbol in symbols:
        try:
            daily = _request(symbol, "year", 10, "daily", 1)
            count = _write_candles(DAILY_DIR / f"{symbol.lower()}.csv", daily["candles"], False)
            updated.append({"ticker": symbol, "daily_bars": count})
            verification_samples[symbol] = daily["candles"]
            if include_minute:
                time.sleep(0.12)
                minute = _request(symbol, "day", 10, "minute", 1)
                minute_rows += _write_candles(
                    MINUTE_DIR / f"{symbol.lower()}.csv", minute["candles"], True
                )
            time.sleep(0.12)
        except SchwabMarketDataError as error:
            failures.append({"ticker": symbol, "error": str(error)})
            if "令牌" in str(error):
                break
    adjustment = _verified_adjustment(verification_samples)
    report = {
        "source": "嘉信官方 Trader API 行情",
        "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "updated": updated,
        "failures": failures,
        "minute_bars": minute_rows,
        "corporate_action_adjustment": adjustment,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "refresh.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return report


def _quote_trade_date(quote: dict) -> date | None:
    for name in ("tradeTime", "quoteTime"):
        try:
            stamp = float(quote.get(name) or 0)
            if stamp > 100_000_000_000:
                return datetime.fromtimestamp(stamp / 1000, timezone.utc).astimezone(NEW_YORK).date()
        except (TypeError, ValueError, OSError):
            continue
    return None


def _last_daily_row(path: Path) -> dict | None:
    if not path.exists():
        return None
    last = None
    try:
        with path.open("r", newline="", encoding="utf-8-sig") as handle:
            for row in csv.DictReader(handle):
                last = row
    except OSError:
        return None
    return last


def refresh_full_universe_quotes() -> dict:
    _refuse_sealed_write(ALL_STOCKS_DIR)
    if not ready():
        raise SchwabMarketDataError("没有检测到嘉信官方行情访问令牌；全市场收盘快照未更新")
    if not ALL_STOCKS_UNIVERSE.exists():
        raise SchwabMarketDataError("缺少全市场股票代码映射；全市场收盘快照未更新")
    targets = []
    with ALL_STOCKS_UNIVERSE.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = (row.get("symbol") or "").strip().upper()
            api_symbol = (row.get("schwab_symbol") or symbol).strip().upper()
            cache_key = (row.get("cache_key") or "").strip().upper()
            if not symbol or not api_symbol or not cache_key:
                continue
            if not (ALL_STOCKS_DAILY_DIR / f"{cache_key.lower()}.csv").exists():
                continue
            targets.append({"symbol": symbol, "api_symbol": api_symbol, "cache_key": cache_key})
    for symbol in ("SPY", "QQQ"):
        if (ALL_STOCKS_DAILY_DIR / f"{symbol.lower()}.csv").exists():
            targets.append({"symbol": symbol, "api_symbol": symbol, "cache_key": symbol})
    unique = {row["api_symbol"]: row for row in targets}
    targets = list(unique.values())
    if not targets:
        raise SchwabMarketDataError("全市场股票缓存为空；收盘快照未更新")

    quotes = {}
    for offset in range(0, len(targets), QUOTE_BATCH_SIZE):
        batch = targets[offset:offset + QUOTE_BATCH_SIZE]
        response = _get_json(
            f"{API_ROOT}/quotes",
            {"symbols": ",".join(row["api_symbol"] for row in batch), "fields": "quote"},
            timeout=60,
        )
        if isinstance(response, dict):
            quotes.update(response)
        if offset + QUOTE_BATCH_SIZE < len(targets):
            time.sleep(0.15)

    spy_quote = (quotes.get("SPY") or {}).get("quote") or {}
    qqq_quote = (quotes.get("QQQ") or {}).get("quote") or {}
    as_of = _quote_trade_date(spy_quote)
    if not as_of or _quote_trade_date(qqq_quote) != as_of:
        raise SchwabMarketDataError("SPY 与 QQQ 批量报价日期不一致；全市场收盘快照未更新")
    now = datetime.now(NEW_YORK)
    if (now.weekday() < 5 and 570 <= now.hour * 60 + now.minute < 975 and as_of >= now.date()):
        raise SchwabMarketDataError("当日美股尚未收盘；请收盘后更新全市场日线")
    if (now.date() - as_of).days > 4:
        raise SchwabMarketDataError("嘉信批量报价已过期；全市场收盘快照未更新")

    lookup = {}
    for target in targets:
        lookup[target["api_symbol"].upper()] = target
        lookup[target["symbol"].upper()] = target
        lookup[target["symbol"].replace(".", "/").upper()] = target
    snapshot_rows = {}
    outliers = 0
    basis_mismatches = []
    for returned_symbol, record in quotes.items():
        target = lookup.get(str(returned_symbol).upper())
        quote = (record or {}).get("quote") or {}
        if target is None or _quote_trade_date(quote) != as_of:
            continue
        try:
            values = {
                "date": as_of.isoformat(),
                "open": float(quote.get("openPrice") or 0),
                "high": float(quote.get("highPrice") or 0),
                "low": float(quote.get("lowPrice") or 0),
                "close": float(quote.get("closePrice") or 0),
                "volume": float(quote.get("totalVolume") or 0),
            }
        except (TypeError, ValueError):
            continue
        if min(values[key] for key in ("open", "high", "low", "close")) <= 0:
            continue
        cache_path = ALL_STOCKS_DAILY_DIR / f"{target['cache_key'].lower()}.csv"
        last = _last_daily_row(cache_path)
        if last:
            try:
                last_date = date.fromisoformat(last["date"])
                last_close = float(last["close"])
            except (KeyError, TypeError, ValueError):
                last_date, last_close = None, 0.0
            if last_date == as_of and last_close > 0:
                if abs(values["close"] / last_close - 1.0) > 0.02:
                    basis_mismatches.append(target["symbol"])
                    continue
            elif last_date and last_date < as_of and last_close > 0:
                ratio = values["close"] / last_close
                if ratio > 11.0 or ratio < 1 / 11.0:
                    outliers += 1
                    continue
            elif last_date and last_date > as_of:
                continue
        snapshot_rows[target["cache_key"]] = {"ticker": target["symbol"], **values}

    report = {
        "source": "嘉信官方批量报价",
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "as_of": as_of.isoformat(),
        "requested": len(targets),
        "returned": len(quotes),
        "updated": len(snapshot_rows),
        "missing_or_stale": max(0, len(targets) - len(snapshot_rows)),
        "isolated_price_jumps": outliers,
        "same_day_basis_mismatches": len(basis_mismatches),
    }
    ALL_STOCKS_DIR.mkdir(parents=True, exist_ok=True)
    report_tmp = ALL_STOCKS_QUOTE_REPORT.with_suffix(".tmp")
    report_tmp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    report_tmp.replace(ALL_STOCKS_QUOTE_REPORT)
    if basis_mismatches:
        raise SchwabMarketDataError(
            f"有 {len(basis_mismatches)} 个代码的同日收盘与缓存相差超过 2%；未写入全市场快照"
        )
    quote_tmp = ALL_STOCKS_LATEST_QUOTES.with_suffix(".tmp")
    with quote_tmp.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=["cache_key", "ticker", "date", "open", "high", "low", "close", "volume"])
        writer.writeheader()
        for cache_key in sorted(snapshot_rows):
            writer.writerow({"cache_key": cache_key, **snapshot_rows[cache_key]})
    quote_tmp.replace(ALL_STOCKS_LATEST_QUOTES)
    return report


def _chain_request(symbol: str) -> dict:
    start = date.today()
    end = date.today() + timedelta(days=70)
    payload = _get_json(
        f"{API_ROOT}/chains",
        {
            "symbol": symbol,
            "contractType": "ALL",
            "includeUnderlyingQuote": "true",
            "strategy": "SINGLE",
            "fromDate": start.isoformat(),
            "toDate": end.isoformat(),
        },
    )
    if not isinstance(payload, dict):
        raise SchwabMarketDataError(f"{symbol} 期权链响应格式无效")
    return payload


def _flatten_chain(payload: dict, symbol: str) -> dict:
    contracts = []
    for field, put_call in (("callExpDateMap", "CALL"), ("putExpDateMap", "PUT")):
        expirations = payload.get(field)
        if not isinstance(expirations, dict):
            continue
        for expiry_group in expirations.values():
            if not isinstance(expiry_group, dict):
                continue
            for strikes in expiry_group.values():
                rows = strikes if isinstance(strikes, list) else [strikes]
                for contract in rows:
                    if not isinstance(contract, dict):
                        continue
                    row = {key: contract.get(key) for key in OPTION_SNAPSHOT_FIELDS if key in contract}
                    row.setdefault("putCall", put_call)
                    row.setdefault("underlyingSymbol", symbol)
                    contracts.append(row)
    underlying = payload.get("underlying")
    if isinstance(underlying, dict):
        underlying = {
            key: underlying.get(key)
            for key in ("symbol", "description", "last", "mark", "quoteTimeInLong", "tradeTimeInLong")
            if key in underlying
        }
    return {
        "symbol": symbol,
        "underlying": underlying,
        "underlyingPrice": payload.get("underlyingPrice"),
        "status": payload.get("status"),
        "contracts": contracts,
    }


def refresh_options(tickers: list[str]) -> dict:
    _refuse_sealed_write(OPTION_ARCHIVE_DIR)
    symbols = sorted({ticker.upper() for ticker in tickers if ticker})
    if not symbols:
        raise SchwabMarketDataError("没有可归档期权链的代码")
    if not ready():
        raise SchwabMarketDataError("没有检测到嘉信官方行情访问令牌；未采集期权链")
    captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    snapshots = {}
    failures = []
    for symbol in symbols:
        try:
            payload = _chain_request(symbol)
            snapshot = _flatten_chain(payload, symbol)
            snapshot["captured_at"] = captured_at
            snapshot["history_available"] = False
            snapshot["history_note"] = "嘉信期权链为当前报价快照；未取得可用于历史回测的期权报价。"
            snapshots[symbol] = snapshot
            archive = OPTION_ARCHIVE_DIR / symbol
            archive.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            (archive / f"{stamp}.json").write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8"
            )
            time.sleep(0.12)
        except SchwabMarketDataError as error:
            failures.append({"ticker": symbol, "error": str(error)})
    report = {
        "captured_at": captured_at,
        "history_available": False,
        "note": "期权仅从接入日起归档当前报价，不生成历史期权回测价格。",
        "snapshots": snapshots,
        "failures": failures,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    OPTION_LATEST.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report
