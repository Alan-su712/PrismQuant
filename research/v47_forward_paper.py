"""V47 自由现金流收益率策略的嘉信只读前瞻模拟。"""

from __future__ import annotations

import csv
import calendar
import hashlib
import importlib.util
import json
import math
import sys
import time
import urllib.request
from collections import defaultdict, deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
RESEARCH = ROOT / "research"
CONSOLE = ROOT / "console"
STATE_PATH = CONSOLE / "daily_logs" / "v47_forward_simulation.json"
DATA_DIR = CONSOLE / "daily_logs" / "v47_forward_data"
SNAPSHOT_DIR = DATA_DIR / "market_closes"
MEMBERSHIP_DIR = ROOT / "data_clean" / "pre2025"
MEMBERSHIP_META = MEMBERSHIP_DIR / "source.json"
AUDIT_PACKAGES = ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"
V43_DIR = RESEARCH / "experiments" / "v43_pit_sp500_fundamental_momentum"
V47_PATH = RESEARCH / "experiments" / "v47_fcf_yield_momentum" / "run_backtest.py"
SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
GITHUB_RELEASE_URL = "https://api.github.com/repos/Johnbrick123/sp500-data/releases/tags/data"
INITIAL_CAPITAL = 100_000.0
POSITION_COUNT = 50
WEIGHT_CAP = 0.0199
COST_BPS_PER_SIDE = 5.0
STRATEGY_VERSION = "V47-FWD-1"
MAX_HISTORY_GAP = 6
MIN_HISTORY = 240
MAX_SHARE_AGE_DAYS = 180
NEW_YORK = ZoneInfo("America/New_York")

sys.path.insert(0, str(RESEARCH))
sys.path.insert(0, str(V43_DIR))
sys.path.append(str(AUDIT_PACKAGES))

import pandas as pd
import run_backtest as base
import market_intelligence
import schwab_market_data

_v47_spec = importlib.util.spec_from_file_location("v47_frozen_strategy", V47_PATH)
if _v47_spec is None or _v47_spec.loader is None:
    raise RuntimeError("无法载入冻结的 V47 策略定义")
v47 = importlib.util.module_from_spec(_v47_spec)
_v47_spec.loader.exec_module(v47)


class ForwardPaperError(RuntimeError):
    pass


def _easter_sunday(year: int) -> date:
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = (h + l - 7 * m + 114) % 31 + 1
    return date(year, month, day)


def _observed(day: date) -> date:
    if day.weekday() == 5:
        return day - timedelta(days=1)
    if day.weekday() == 6:
        return day + timedelta(days=1)
    return day


def _nth_weekday(year: int, month: int, weekday: int, occurrence: int) -> date:
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (occurrence - 1))


def _last_weekday(year: int, month: int, weekday: int) -> date:
    next_month = date(year + (month == 12), month % 12 + 1, 1)
    last = next_month - timedelta(days=1)
    return last - timedelta(days=(last.weekday() - weekday) % 7)


def _market_holidays(year: int) -> set[date]:
    holidays = {
        _observed(date(year - 1, 1, 1)),
        _observed(date(year, 1, 1)),
        _observed(date(year + 1, 1, 1)),
        _nth_weekday(year, 1, 0, 3),
        _nth_weekday(year, 2, 0, 3),
        _easter_sunday(year) - timedelta(days=2),
        _last_weekday(year, 5, 0),
        _observed(date(year, 7, 4)),
        _nth_weekday(year, 9, 0, 1),
        _nth_weekday(year, 11, 3, 4),
        _observed(date(year, 12, 25)),
    }
    if year >= 2022:
        holidays.add(_observed(date(year, 6, 19)))
    return holidays


def _is_market_day(day: date) -> bool:
    return day.weekday() < 5 and day not in _market_holidays(day.year)


def _next_market_day(day: date) -> date:
    candidate = day + timedelta(days=1)
    while not _is_market_day(candidate):
        candidate += timedelta(days=1)
    return candidate


def _latest_completed_session(now: datetime | None = None) -> date:
    current = now or datetime.now(NEW_YORK)
    day = current.date()
    if _is_market_day(day):
        if current.hour * 60 + current.minute >= 16 * 60 + 20:
            return day
        day -= timedelta(days=1)
    while not _is_market_day(day):
        day -= timedelta(days=1)
    return day


def _is_month_end_session(day: date) -> bool:
    return _next_market_day(day).month != day.month


def _market_sessions(start: date, end: date) -> int:
    if end < start:
        return 0
    total = 0
    day = start
    while day <= end:
        if _is_market_day(day):
            total += 1
        day += timedelta(days=1)
    return total


def _month_after(day: date, months: int) -> date:
    month = day.month - 1 + months
    year = day.year + month // 12
    month = month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _safe_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    temp.write_text(text, encoding="utf-8")
    temp.replace(path)


def _request_bytes(url: str, headers: dict[str, str] | None = None, timeout: int = 60) -> bytes:
    request_headers = {"User-Agent": "AIQuantAxis/1.0"}
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, headers=request_headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except Exception as error:
        raise ForwardPaperError(f"公开成分数据读取失败：{type(error).__name__}") from None


def _refresh_membership_files() -> tuple[Path, Path, dict]:
    """Default membership is the pre-2025 extract. Do not download over it."""
    intervals = MEMBERSHIP_DIR / "membership_intervals.parquet"
    members = MEMBERSHIP_DIR / "members.parquet"
    if intervals.exists() and members.exists():
        return intervals, members, {"source": "data_clean/pre2025", "sealed_default": True}
    raise ForwardPaperError("封存后的默认成分路径不可用")


def _membership_for(day: date) -> tuple[set[str], dict]:
    intervals_path, members_path, meta = _refresh_membership_files()
    intervals = pd.read_parquet(intervals_path)
    intervals["ticker"] = intervals["ticker"].map(base.normalize_symbol)
    intervals["start"] = pd.to_datetime(intervals["start"]).dt.date
    intervals["end"] = pd.to_datetime(intervals["end"]).dt.date
    active = intervals.loc[
        (intervals["start"] <= day)
        & (intervals["end"].isna() | (intervals["end"] > day)),
        "ticker",
    ]
    symbols = set(active)
    source_date = day
    source_kind = "历史成分区间"
    if len(symbols) < 400:
        snapshot = pd.read_parquet(members_path)
        snapshot["date"] = pd.to_datetime(snapshot["date"]).dt.date
        available = snapshot.loc[snapshot["date"] <= day, "date"]
        if available.empty:
            raise ForwardPaperError("当前日期没有可用的点时标普成分快照")
        source_date = max(available)
        if (day - source_date).days > 7:
            raise ForwardPaperError("标普成分快照已过期；未生成新信号")
        symbols = set(snapshot.loc[snapshot["date"] == source_date, "ticker"].map(base.normalize_symbol))
        source_kind = "最近可用的成分快照"
    if len(symbols) < 450:
        raise ForwardPaperError(f"当前成分股覆盖只有 {len(symbols)} 只；未生成新信号")
    return symbols, {
        "source": meta.get("source", "公开历史成分数据"),
        "source_retrieved_at": meta.get("retrieved_at", ""),
        "membership_method": source_kind,
        "membership_as_of": source_date.isoformat(),
        "member_count": len(symbols),
    }


def _company_map() -> tuple[dict[str, str], str]:
    user_agent = market_intelligence._user_agent()
    if not user_agent:
        raise ForwardPaperError("缺少 SEC 只读请求联系信息；未生成新信号")
    payload = market_intelligence._cached_json(
        "company_tickers.json", SEC_TICKERS_URL, user_agent, timedelta(days=1)
    )
    tickers = {}
    for row in payload.values():
        if not isinstance(row, dict) or not row.get("ticker") or not row.get("cik_str"):
            continue
        ticker = base.normalize_symbol(str(row["ticker"]))
        tickers[ticker] = str(row["cik_str"]).zfill(10)
    return tickers, user_agent


def _point_in_time_fundamentals(symbols: set[str], day: date, tickers: dict[str, str], user_agent: str) -> tuple[dict, dict]:
    result = {}
    failures = 0
    cache_dir = market_intelligence.DATA_DIR / "cache"
    for symbol in sorted(symbols):
        cik = tickers.get(symbol)
        if not cik:
            failures += 1
            continue
        try:
            payload = market_intelligence._cached_json(
                f"facts_{cik}.json",
                f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json",
                user_agent,
                timedelta(hours=12),
            )
            series = base.fundamentals._company_series(payload)
            cash_ttm, cash_end, _ = base.fundamentals._ttm(series["operating_cash_flow"], day)
            capex_ttm, capex_end, _ = base.fundamentals._ttm(series["capex"], day)
            if (cash_ttm is None or capex_ttm is None or not cash_end or not capex_end
                    or abs((cash_end - capex_end).days) > 60):
                failures += 1
                continue
            share_rows, _source = v47.share_observations(payload)
            shares = v47.shares_asof(share_rows, day)
            if not shares or float(shares["value"]) <= 0:
                failures += 1
                continue
            fcf = float(cash_ttm - abs(capex_ttm))
            if not math.isfinite(fcf):
                failures += 1
                continue
            result[symbol] = {
                "cik": cik,
                "fcf": fcf,
                "shares": float(shares["value"]),
                "shares_filed": shares["filed"].isoformat(),
                "shares_end": shares["end"].isoformat(),
            }
        except Exception:
            failures += 1
    return result, {
        "eligible_sec_facts": len(result),
        "missing_or_invalid_sec_facts": failures,
        "source": "SEC Companyfacts 官方接口/本地缓存",
        "filing_cutoff": "filed < 信号日，end <= 信号日；股数不超过 180 日",
        "cache_directory_exists": cache_dir.exists(),
    }


def _universe_rows() -> dict[str, dict]:
    path = schwab_market_data.ALL_STOCKS_UNIVERSE
    if not path.exists():
        raise ForwardPaperError("缺少本地美股代码与嘉信代码映射")
    result = {}
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            symbol = base.normalize_symbol((row.get("symbol") or "").strip())
            if symbol:
                result[symbol] = {
                    "api_symbol": (row.get("schwab_symbol") or row.get("symbol") or symbol).strip().upper(),
                    "cache_key": (row.get("cache_key") or "").strip().upper(),
                }
    return result


def _quote_dates(quote: dict) -> list[date]:
    result = []
    for name in ("tradeTime", "quoteTime"):
        try:
            stamp = int(float(quote.get(name) or 0))
            if stamp > 100_000_000_000:
                result.append(datetime.fromtimestamp(stamp / 1000, timezone.utc).astimezone(NEW_YORK).date())
        except (TypeError, ValueError, OverflowError, OSError):
            continue
    return result


def _fetch_closes(members: set[str], held: set[str]) -> tuple[date, dict[str, dict], dict]:
    if not schwab_market_data.ready():
        raise ForwardPaperError("嘉信只读行情授权不可用；模拟记录未更新")
    now = datetime.now(NEW_YORK)
    if _is_market_day(now.date()) and now.hour * 60 + now.minute < 16 * 60 + 20:
        raise ForwardPaperError("当前交易日尚未收盘；未读取盘中价格作为收盘价")
    mappings = _universe_rows()
    target_symbols = set(members) | set(held) | {"SPY", "QQQ"}
    api_to_symbol = {}
    api_symbols = []
    for symbol in sorted(target_symbols):
        row = mappings.get(symbol)
        api_symbol = row["api_symbol"] if row and row.get("api_symbol") else symbol.replace("-", ".")
        api_symbols.append(api_symbol)
        api_to_symbol[api_symbol.upper()] = symbol
        api_to_symbol[symbol.upper()] = symbol
        api_to_symbol[symbol.replace("-", "/").upper()] = symbol
    received = {}
    for offset in range(0, len(api_symbols), schwab_market_data.QUOTE_BATCH_SIZE):
        batch = api_symbols[offset:offset + schwab_market_data.QUOTE_BATCH_SIZE]
        payload = schwab_market_data._get_json(
            f"{schwab_market_data.API_ROOT}/quotes",
            {"symbols": ",".join(batch), "fields": "quote"},
            timeout=60,
        )
        if isinstance(payload, dict):
            received.update(payload)
        if offset + schwab_market_data.QUOTE_BATCH_SIZE < len(api_symbols):
            time.sleep(0.15)
    benchmark_quotes = {
        symbol: ((received.get(symbol) or {}).get("quote") or {})
        for symbol in ("SPY", "QQQ")
    }
    benchmark_dates = [_quote_dates(row) for row in benchmark_quotes.values()]
    if any(not rows for rows in benchmark_dates):
        raise ForwardPaperError("嘉信未返回 SPY/QQQ 最新报价时间；模拟记录未更新")
    market_day = min(max(rows) for rows in benchmark_dates)
    if any(max(rows) != market_day for rows in benchmark_dates):
        raise ForwardPaperError("SPY 与 QQQ 报价日期不一致；模拟记录未更新")
    if not _is_market_day(market_day) or (now.date() == market_day and now.hour * 60 + now.minute < 16 * 60 + 20):
        raise ForwardPaperError("最新嘉信报价不是已收盘的有效交易日；模拟记录未更新")
    if (now.date() - market_day).days > 4:
        raise ForwardPaperError("嘉信收盘报价已过期；模拟记录未更新")

    closes = {}
    for returned_symbol, record in received.items():
        symbol = api_to_symbol.get(str(returned_symbol).upper())
        quote = (record or {}).get("quote") or {}
        if not symbol or market_day not in _quote_dates(quote):
            continue
        try:
            close = float(quote.get("closePrice") or 0)
        except (TypeError, ValueError):
            continue
        if close > 0 and math.isfinite(close):
            closes[symbol] = {
                "close": close,
                "trade_date": max(_quote_dates(quote)).isoformat(),
                "source": "嘉信官方行情",
            }
    for symbol in ("SPY", "QQQ"):
        if symbol not in closes:
            raise ForwardPaperError(f"嘉信未返回 {symbol} 当日收盘价；模拟记录未更新")
    report = {
        "source": "嘉信官方只读行情接口",
        "as_of": market_day.isoformat(),
        "requested": len(target_symbols),
        "fresh_closes": len(closes),
        "membership_quotes": sum(symbol in closes for symbol in members),
        "membership_count": len(members),
    }
    return market_day, closes, report


def _save_market_snapshot(day: date, closes: dict[str, dict], report: dict) -> None:
    SNAPSHOT_DIR.mkdir(parents=True, exist_ok=True)
    payload = {
        "date": day.isoformat(),
        "fetched_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "report": report,
        "quotes": closes,
    }
    _safe_write(SNAPSHOT_DIR / f"{day.isoformat()}.json", json.dumps(payload, ensure_ascii=False, indent=2))


def _cache_key_map() -> dict[str, str]:
    result = {symbol: row["cache_key"] for symbol, row in _universe_rows().items() if row.get("cache_key")}
    result.setdefault("SPY", "SPY")
    result.setdefault("QQQ", "QQQ")
    return result


def _market_history(day: date, members: set[str], closes: dict[str, dict]) -> tuple[list[date], dict[str, dict[date, float]]]:
    symbols = set(members) | set(closes)
    cache_keys = _cache_key_map()
    prices: dict[str, dict[date, float]] = defaultdict(dict)
    daily_dir = schwab_market_data.ALL_STOCKS_DAILY_DIR
    for symbol in symbols:
        cache_key = cache_keys.get(symbol)
        if not cache_key:
            continue
        path = daily_dir / f"{cache_key.lower()}.csv"
        if not path.exists():
            continue
        tail = deque(maxlen=300)
        try:
            with path.open("r", newline="", encoding="utf-8-sig") as handle:
                for row in csv.DictReader(handle):
                    try:
                        bar_day = date.fromisoformat(row["date"])
                        close = float(row["close"])
                    except (KeyError, TypeError, ValueError):
                        continue
                    if bar_day <= day and close > 0:
                        tail.append((bar_day, close))
        except OSError:
            continue
        for bar_day, close in tail:
            prices[symbol][bar_day] = close

    snapshot_days = []
    if SNAPSHOT_DIR.exists():
        for path in sorted(SNAPSHOT_DIR.glob("*.json")):
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
                bar_day = date.fromisoformat(payload["date"])
                if bar_day > day:
                    continue
                snapshot_days.append(bar_day)
                for symbol, row in (payload.get("quotes") or {}).items():
                    close = float(row.get("close") or 0)
                    if close > 0:
                        prices[base.normalize_symbol(symbol)][bar_day] = close
            except (OSError, json.JSONDecodeError, KeyError, TypeError, ValueError):
                continue
    spy_dates = sorted(prices.get("SPY", {}))
    calendar = sorted(set(spy_dates) | set(snapshot_days))
    if day not in calendar:
        calendar.append(day)
        calendar.sort()
    if len(calendar) < 253:
        raise ForwardPaperError("可用嘉信交易日线不足 253 个交易日；未生成信号")
    for symbol, row in closes.items():
        prices[symbol][day] = float(row["close"])
    return calendar[-253:], prices


def _generate_target(day: date, members: set[str], closes: dict[str, dict]) -> tuple[dict[str, float], dict]:
    calendar, prices = _market_history(day, members, closes)
    fundamentals, sec_audit = _point_in_time_fundamentals(
        members, day, *_company_map()
    )
    quote_eligible = 0
    price_eligible = 0
    fcf_yields = {}
    for symbol in members:
        close_row = closes.get(symbol)
        if not close_row or close_row.get("trade_date") != day.isoformat():
            continue
        quote_eligible += 1
        history = [prices.get(symbol, {}).get(bar_day) for bar_day in calendar]
        finite = [index for index, value in enumerate(history) if value is not None and value > 0]
        if (len(finite) < MIN_HISTORY or not finite or finite[-1] != len(history) - 1
                or len(history) < 22 or history[0] is None or history[-22] is None):
            continue
        if any(right - left > MAX_HISTORY_GAP for left, right in zip(finite, finite[1:])):
            continue
        price_eligible += 1
        facts = fundamentals.get(symbol)
        if not facts or facts["shares"] <= 0:
            continue
        market_cap = float(close_row["close"]) * facts["shares"]
        if market_cap <= 0:
            continue
        value = facts["fcf"] / market_cap
        if math.isfinite(value):
            fcf_yields[symbol] = value
    if len(fcf_yields) < POSITION_COUNT:
        raise ForwardPaperError(
            f"当日仅有 {len(fcf_yields)} 只可用点时 FCF 候选，少于 {POSITION_COUNT}；未产生模拟买入信号"
        )
    ranked = sorted(fcf_yields, key=lambda symbol: (-fcf_yields[symbol], symbol))[:POSITION_COUNT]
    target = {symbol: WEIGHT_CAP for symbol in ranked}
    return target, {
        "signal_date": day.isoformat(),
        "rank_factor": "SEC 点时自由现金流收益率",
        "position_count": len(ranked),
        "weight_per_position": WEIGHT_CAP,
        "gross_exposure": sum(target.values()),
        "fresh_member_quotes": quote_eligible,
        "price_history_eligible": price_eligible,
        "fcf_yield_eligible": len(fcf_yields),
        "sec": sec_audit,
        "top_positions": ranked,
        "future_quote_filter": "已移除；只使用信号日及更早的数据",
        "historical_share_price_basis_warning": "沿用 V47 市值口径；报告指出拆股调整价格与申报股数可能不匹配",
    }


def _initial_state(day: date, closes: dict[str, dict], membership_audit: dict, market_audit: dict) -> dict:
    benchmarks = {symbol: float(closes[symbol]["close"]) for symbol in ("SPY", "QQQ")}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return {
        "strategy_version": STRATEGY_VERSION,
        "based_on": "V47 fcf_yield_only",
        "model_version": "V47-FCFY-ONLY",
        "initial_capital": INITIAL_CAPITAL,
        "cost_bps_per_side": COST_BPS_PER_SIDE,
        "position_count": POSITION_COUNT,
        "weight_cap": WEIGHT_CAP,
        "rules_frozen_at": now,
        "start_date": day.isoformat(),
        "deadline": _month_after(day, 24).isoformat(),
        "last_market_date": day.isoformat(),
        "last_signal_date": "",
        "last_prices": {**benchmarks},
        "holdings_value": {},
        "cash": INITIAL_CAPITAL,
        "equity": INITIAL_CAPITAL,
        "benchmark_prices": benchmarks,
        "benchmark_equity": {"SPY": INITIAL_CAPITAL, "QQQ": INITIAL_CAPITAL},
        "pending_target": None,
        "curve": [{
            "date": day.isoformat(), "equity": INITIAL_CAPITAL, "cash": INITIAL_CAPITAL,
            "spy": INITIAL_CAPITAL, "qqq": INITIAL_CAPITAL, "cost": 0.0,
            "turnover": 0.0, "daily_return": 0.0, "holdings": 0,
        }],
        "signals": [],
        "data_gaps": [],
        "cumulative_cost": 0.0,
        "cumulative_turnover": 0.0,
        "membership": membership_audit,
        "last_market_audit": market_audit,
        "return_basis": "嘉信官方收盘价的价格收益；不含分红，故不能据此判定 SPY/QQQ 总回报验收",
        "orders_sent": False,
        "deepseek_called": False,
        "status": "初始化",
        "logs": [],
    }


def _add_log(state: dict, message: str, level: str = "info") -> None:
    state.setdefault("logs", []).append({
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "level": level,
        "message": str(message)[:300],
    })
    del state["logs"][:-200]


def _save_state(state: dict) -> None:
    _safe_write(STATE_PATH, json.dumps(state, ensure_ascii=False, indent=2))


def _chart_confirmed_return(symbol: str, old_price: float, new_price: float, previous_day: date, current_day: date) -> float:
    chart = schwab_market_data.chart_history(symbol, "daily")
    rows = {}
    for candle in chart.get("candles", []):
        try:
            candle_day = datetime.fromtimestamp(
                int(candle["datetime"]) / 1000, timezone.utc
            ).astimezone(NEW_YORK).date()
            rows[candle_day] = float(candle["close"])
        except (KeyError, TypeError, ValueError, OverflowError, OSError):
            continue
    left, right = rows.get(previous_day), rows.get(current_day)
    if not left or not right or left <= 0 or right <= 0:
        raise ForwardPaperError(f"{symbol} 大幅价格变动缺少嘉信日线核验；本交易日未入账")
    if abs(right / new_price - 1.0) > 0.02:
        raise ForwardPaperError(f"{symbol} 行情快照与嘉信日线差异超过 2%；本交易日未入账")
    return right / left - 1.0


def _apply_close(state: dict, day: date, closes: dict[str, dict], market_audit: dict) -> None:
    previous_day = date.fromisoformat(state["last_market_date"])
    if day <= previous_day:
        raise ForwardPaperError("当前收盘日已入账或早于账本日期；拒绝重复计算")
    for symbol in ("SPY", "QQQ", *state.get("holdings_value", {}).keys()):
        if symbol not in closes:
            raise ForwardPaperError(f"缺少 {symbol} 当日嘉信收盘报价；当前交易日未入账")

    gaps = max(0, _market_sessions(previous_day + timedelta(days=1), day) - 1)
    if gaps:
        state.setdefault("data_gaps", []).append({
            "from": previous_day.isoformat(), "to": day.isoformat(), "missing_sessions": gaps,
        })
        _add_log(state, f"行情更新间隔内缺少 {gaps} 个交易日记录；净值按本次可用收盘价跨日计量", "warning")

    new_holdings = {}
    for symbol, old_value in (state.get("holdings_value") or {}).items():
        old_price = float(state["last_prices"].get(symbol) or 0)
        new_price = float(closes[symbol]["close"])
        if old_price <= 0:
            raise ForwardPaperError(f"{symbol} 缺少上次有效价格；当前交易日未入账")
        daily_move = new_price / old_price - 1.0
        if abs(daily_move) > 0.50:
            daily_move = _chart_confirmed_return(symbol, old_price, new_price, previous_day, day)
        new_holdings[symbol] = float(old_value) * (1.0 + daily_move)

    cash_before = float(state.get("cash", 0.0))
    equity_before = cash_before + sum(new_holdings.values())
    if equity_before <= 0 or not math.isfinite(equity_before):
        raise ForwardPaperError("模拟组合净值无效；当前交易日未入账")
    old_benchmarks = state.get("benchmark_prices") or {}
    benchmark_equity = state.get("benchmark_equity") or {}
    for symbol in ("SPY", "QQQ"):
        old_price = float(old_benchmarks.get(symbol) or 0)
        new_price = float(closes[symbol]["close"])
        if old_price <= 0:
            raise ForwardPaperError(f"缺少 {symbol} 基准锚点；当前交易日未入账")
        benchmark_equity[symbol] = float(benchmark_equity[symbol]) * new_price / old_price

    state["holdings_value"] = new_holdings
    state["cash"] = cash_before
    total_cost = 0.0
    turnover = 0.0
    pending = state.get("pending_target")
    if pending and day > date.fromisoformat(pending["signal_date"]):
        targets = pending.get("weights") or {}
        missing_targets = [symbol for symbol in targets if symbol not in closes]
        if missing_targets:
            _add_log(state, f"待执行模拟组合有 {len(missing_targets)} 只缺少当日收盘报价，暂缓记成交", "warning")
        else:
            target_values = {symbol: equity_before * float(weight) for symbol, weight in targets.items()}
            symbols = set(new_holdings) | set(target_values)
            turnover = sum(abs(target_values.get(symbol, 0.0) - new_holdings.get(symbol, 0.0)) for symbol in symbols)
            total_cost = turnover * COST_BPS_PER_SIDE / 10_000.0
            state["holdings_value"] = target_values
            state["cash"] = equity_before - sum(target_values.values()) - total_cost
            state["pending_target"] = None
            _add_log(state, f"模拟调仓已按嘉信收盘价记账：{len(target_values)} 只股票，交易成本 ${total_cost:,.2f}；未发送订单")
            state["last_execution_date"] = day.isoformat()
    else:
        state["holdings_value"] = new_holdings
        state["cash"] = cash_before

    equity = equity_before - total_cost
    if state["cash"] < -0.01:
        raise ForwardPaperError("模拟现金余额为负；本次更新已拒绝")
    state["equity"] = equity
    state["cumulative_cost"] = float(state.get("cumulative_cost", 0.0)) + total_cost
    state["cumulative_turnover"] = float(state.get("cumulative_turnover", 0.0)) + turnover
    state["last_market_date"] = day.isoformat()
    state["last_prices"] = {
        **{symbol: float(closes[symbol]["close"]) for symbol in state["holdings_value"]},
        "SPY": float(closes["SPY"]["close"]),
        "QQQ": float(closes["QQQ"]["close"]),
    }
    state["benchmark_prices"] = {symbol: float(closes[symbol]["close"]) for symbol in ("SPY", "QQQ")}
    state["benchmark_equity"] = benchmark_equity
    state["last_market_audit"] = market_audit
    state["curve"].append({
        "date": day.isoformat(), "equity": equity, "cash": state["cash"],
        "spy": benchmark_equity["SPY"], "qqq": benchmark_equity["QQQ"],
        "cost": total_cost, "turnover": turnover,
        "daily_return": equity / float(state["curve"][-1]["equity"]) - 1.0,
        "holdings": len(state["holdings_value"]), "missing_sessions": gaps,
    })


def _queue_signal(state: dict, day: date, members: set[str], closes: dict[str, dict], membership_audit: dict) -> None:
    target, signal = _generate_target(day, members, closes)
    signal["membership"] = membership_audit
    state["pending_target"] = {"signal_date": day.isoformat(), "weights": target}
    state["last_signal_date"] = day.isoformat()
    state["membership"] = membership_audit
    state["signals"].append(signal)
    del state["signals"][:-24]
    state["status"] = "等待下一交易日收盘模拟成交" if not state["holdings_value"] else "模拟运行中"
    _add_log(state, f"{day.isoformat()} 已冻结新一月信号：{len(target)} 只股票，单股上限 1.99%；仅建立模拟目标，不下单")


def _load_state() -> dict | None:
    if not STATE_PATH.exists():
        return None
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raise ForwardPaperError("V47 前瞻账本无法读取；为保护已有记录，已停止写入") from None
    if state.get("strategy_version") != STRATEGY_VERSION or not isinstance(state.get("curve"), list):
        raise ForwardPaperError("V47 前瞻账本版本或结构无效；未覆盖已有记录")
    return state


def _record_error(error: Exception) -> None:
    try:
        state = _load_state()
    except ForwardPaperError:
        return
    if state is None:
        state = {
            "strategy_version": STRATEGY_VERSION,
            "based_on": "V47 fcf_yield_only",
            "status": "等待有效收盘行情",
            "orders_sent": False,
            "deepseek_called": False,
            "curve": [],
            "data_gaps": [],
            "logs": [],
        }
    state["last_error"] = str(error)[:300]
    state["last_error_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _add_log(state, str(error), "error")
    _save_state(state)


def run_once() -> dict:
    members, membership_audit = _membership_for(_latest_completed_session())
    state = _load_state()
    held = set((state or {}).get("holdings_value", {}))
    day, closes, market_audit = _fetch_closes(members, held)
    if state and day <= date.fromisoformat(state["last_market_date"]):
        return {"updated": False, "as_of": day.isoformat(), "status": "该嘉信收盘日已记录"}
    _save_market_snapshot(day, closes, market_audit)

    if state is None or not state.get("rules_frozen_at"):
        target, signal = _generate_target(day, members, closes)
        state = _initial_state(day, closes, membership_audit, market_audit)
        signal["membership"] = membership_audit
        state["pending_target"] = {"signal_date": day.isoformat(), "weights": target}
        state["last_signal_date"] = day.isoformat()
        state["signals"] = [signal]
        state["status"] = "等待下一交易日收盘模拟成交"
        _add_log(state, f"首次有效信号已冻结：{len(target)} 只股票，单股上限 1.99%；模拟起始 {day.isoformat()}，未发送订单")
        _save_state(state)
        return {"updated": True, "as_of": day.isoformat(), "status": state["status"], "eligible": signal["fcf_yield_eligible"]}

    old_day = date.fromisoformat(state["last_market_date"])
    _apply_close(state, day, closes, market_audit)
    if state.get("pending_target") is None and _is_month_end_session(day):
        try:
            _queue_signal(state, day, members, closes, membership_audit)
        except ForwardPaperError as error:
            state["status"] = "维持现有模拟持仓；本月没有合格新信号"
            _add_log(state, str(error), "warning")
    state["status"] = "等待下一交易日收盘模拟成交" if state.get("pending_target") else "模拟运行中"
    state.pop("last_error", None)
    state["last_error_at"] = ""
    _save_state(state)
    return {"updated": True, "as_of": day.isoformat(), "status": state["status"], "previous_date": old_day.isoformat()}


def _metrics(curve: list[dict], field: str, capital: float) -> dict:
    if not curve:
        return {"total_return": None, "cagr": None, "max_drawdown": None, "sharpe": None, "ending_equity": capital}
    values = [float(row[field]) for row in curve]
    start = date.fromisoformat(curve[0]["date"])
    end = date.fromisoformat(curve[-1]["date"])
    years = max(0.0, (end - start).days / 365.25)
    peak = capital
    drawdown = 0.0
    for value in values:
        peak = max(peak, value)
        drawdown = min(drawdown, value / peak - 1.0 if peak else 0.0)
    returns = [float(row.get("daily_return", 0.0)) for row in curve[1:]] if field == "equity" else [
        float(curve[index][field]) / float(curve[index - 1][field]) - 1.0
        for index in range(1, len(curve)) if float(curve[index - 1][field]) > 0
    ]
    deviation = 0.0
    if len(returns) > 1:
        mean = sum(returns) / len(returns)
        deviation = math.sqrt(sum((value - mean) ** 2 for value in returns) / (len(returns) - 1))
    sharpe = None if deviation <= 0 else sum(returns) / len(returns) / deviation * math.sqrt(252)
    ending = values[-1]
    cagr = None if years <= 0 or ending <= 0 else (ending / capital) ** (1.0 / years) - 1.0
    return {
        "total_return": ending / capital - 1.0,
        "cagr": cagr,
        "max_drawdown": drawdown,
        "sharpe": sharpe,
        "ending_equity": ending,
    }


def status_payload() -> dict:
    try:
        state = _load_state()
    except ForwardPaperError as error:
        return {
            "available": False,
            "strategy_version": STRATEGY_VERSION,
            "status": str(error),
            "data_source": "嘉信官方只读行情接口",
            "data_ready": bool(schwab_market_data.ready()),
            "scheduled_update": "每周一至周五 08:00（台北时间）检查前一美股收盘",
            "initial_capital": INITIAL_CAPITAL,
            "position_count": POSITION_COUNT,
            "weight_cap": WEIGHT_CAP,
            "cost_bps_per_side": COST_BPS_PER_SIDE,
            "orders_sent": False,
            "deepseek_called": False,
        }
    if not state:
        return {
            "available": False,
            "strategy_version": STRATEGY_VERSION,
            "status": "等待首个有效的嘉信收盘行情",
            "data_source": "嘉信官方只读行情接口",
            "data_ready": bool(schwab_market_data.ready()),
            "scheduled_update": "每周一至周五 08:00（台北时间）检查前一美股收盘",
            "initial_capital": INITIAL_CAPITAL,
            "position_count": POSITION_COUNT,
            "weight_cap": WEIGHT_CAP,
            "cost_bps_per_side": COST_BPS_PER_SIDE,
            "return_basis": "嘉信官方收盘价价格收益，不含分红",
            "orders_sent": False,
            "deepseek_called": False,
        }
    curve = state.get("curve", [])
    equity_metrics = _metrics(curve, "equity", float(state.get("initial_capital") or INITIAL_CAPITAL))
    benchmarks = {
        symbol: _metrics(curve, symbol.lower(), float(state.get("initial_capital") or INITIAL_CAPITAL))
        for symbol in ("SPY", "QQQ")
    }
    start = date.fromisoformat(state["start_date"]) if state.get("start_date") else None
    last = date.fromisoformat(state["last_market_date"]) if state.get("last_market_date") else None
    deadline = date.fromisoformat(state["deadline"]) if state.get("deadline") else None
    elapsed = 0.0 if not start or not last else round(max(0, (last - start).days) / 30.4375, 1)
    expected = _market_sessions(start, last) if start and last else 0
    coverage = min(1.0, len(curve) / expected) if expected else 0.0
    objective = bool(
        equity_metrics["cagr"] is not None and equity_metrics["cagr"] > 0.50
        and all(benchmarks[key]["cagr"] is not None and equity_metrics["cagr"] > benchmarks[key]["cagr"] for key in benchmarks)
    )
    complete = bool(deadline and last and last >= deadline and coverage >= 0.98 and not state.get("data_gaps"))
    if complete:
        label = "未验收：当前行情口径不含分红" if objective else "未达标"
    elif state.get("last_error"):
        label = "等待行情恢复"
    else:
        label = state.get("status") or "前瞻验证中"
    position_values = state.get("holdings_value") or {}
    equity = float(state.get("equity") or INITIAL_CAPITAL)
    positions = [
        {"ticker": symbol, "weight": value / equity if equity else 0.0, "market_value": value}
        for symbol, value in sorted(position_values.items(), key=lambda item: -item[1])
    ]
    return {
        "available": True,
        "strategy_version": state.get("strategy_version"),
        "based_on": state.get("based_on"),
        "model_version": state.get("model_version"),
        "rules_frozen_at": state.get("rules_frozen_at", ""),
        "status": label,
        "data_source": "嘉信官方只读行情接口",
        "data_ready": bool(schwab_market_data.ready()),
        "scheduled_update": "每周一至周五 08:00（台北时间）检查前一美股收盘",
        "initial_capital": state.get("initial_capital", INITIAL_CAPITAL),
        "position_count": state.get("position_count", POSITION_COUNT),
        "weight_cap": state.get("weight_cap", WEIGHT_CAP),
        "start_date": state.get("start_date", ""),
        "last_market_date": state.get("last_market_date", ""),
        "last_signal_date": state.get("last_signal_date", ""),
        "last_execution_date": state.get("last_execution_date", ""),
        "deadline": state.get("deadline", ""),
        "elapsed_months": elapsed,
        "required_months": 24,
        "sessions": len(curve),
        "coverage": coverage,
        "metrics": equity_metrics,
        "benchmarks": benchmarks,
        "cash": state.get("cash", INITIAL_CAPITAL),
        "cost_bps_per_side": COST_BPS_PER_SIDE,
        "cumulative_cost": state.get("cumulative_cost", 0.0),
        "cumulative_turnover": state.get("cumulative_turnover", 0.0),
        "positions": positions,
        "pending_target": (state.get("pending_target") or {}).get("weights", {}),
        "latest_signal": (state.get("signals") or [None])[-1],
        "membership": state.get("membership", {}),
        "market_data": state.get("last_market_audit", {}),
        "return_basis": state.get("return_basis", "嘉信官方收盘价价格收益，不含分红"),
        "data_gaps": state.get("data_gaps", [])[-20:],
        "last_error": state.get("last_error", ""),
        "last_error_at": state.get("last_error_at", ""),
        "objective_met_on_price_only_basis": objective,
        "passed": False,
        "orders_sent": False,
        "deepseek_called": False,
        "logs": state.get("logs", [])[-60:],
    }


def _preflight() -> dict:
    return {
        "schwab_market_data_ready": bool(schwab_market_data.ready()),
        "sec_contact_configured": bool(market_intelligence._user_agent()),
        "membership_release_available_locally": (ROOT / "data_clean" / "pre2025" / "membership_intervals.parquet").exists(),
        "history_cache_exists": schwab_market_data.ALL_STOCKS_UNIVERSE.exists(),
        "state_path": str(STATE_PATH),
        "scheduled_task": "AIQuant-V47-Forward",
        "orders_sent": False,
        "preflight_only": True,
    }


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="V47 嘉信只读前瞻模拟")
    parser.add_argument("--preflight", action="store_true", help="只检查本地行情授权和数据文件，不联网、不写入")
    args = parser.parse_args()
    try:
        result = _preflight() if args.preflight else run_once()
        print(json.dumps(result, ensure_ascii=False))
    except Exception as error:
        _record_error(error)
        print(json.dumps({"updated": False, "error": str(error)[:300], "orders_sent": False}, ensure_ascii=False))
        raise SystemExit(1)
