"""仅供图表回补的公开延长时段成交。原始报价、策略数据与委托不使用这些柱。"""

import json
import math
import re
from datetime import datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

from quant_system.calendar import ET, is_trading_day
from quant_system.data.bars import Bar
from quant_system.data.market_data import resample_bars
from quant_system.io_utils import atomic_write_json
from quant_system.net.market_proxy import market_proxy, public_bytes, read_pin, tunnel_port

_SYMBOL = re.compile(r"[A-Z][A-Z0-9.-]{0,14}")
_MAX_BYTES = 3 * 1024 * 1024


def _day(local):
    return local.date() + timedelta(days=int(local.hour >= 20))


def _minutes(data, symbol, mode):
    if (data["symbol"], data["bounds"], data["interval"], data["span"]) != (symbol, "24_5", "minute", "day"):
        return []
    minutes = {}
    for row in data["historicals"]:
        if row["interpolated"] is not False or row["session"] not in {"overnight", "pre"}:
            continue
        stamp = datetime.fromisoformat(row["begins_at"])
        if stamp.tzinfo is None or stamp.second or stamp.microsecond:
            continue
        local = stamp.astimezone(ET)
        # 该来源的美东晚八点起归入下一交易日。
        if not is_trading_day(_day(local)):
            continue
        if row["session"] == "overnight":
            if mode != "23h" or 4 <= local.hour < 20:
                continue
        elif not 4 <= local.hour + local.minute / 60 < 9.5:
            continue
        o, h, l, c = (float(row[k + "_price"]) for k in ("open", "high", "low", "close"))
        v = row["volume"]
        if (type(v) is not int or v <= 0 or not all(map(math.isfinite, (o, h, l, c)))
                or not 0 < l <= min(o, c) <= max(o, c) <= h):
            continue
        if stamp in minutes:
            return []
        minutes[stamp] = Bar(symbol, stamp.astimezone(timezone.utc), o, h, l, c, v)
    return list(minutes.values())


@lru_cache(maxsize=512)
def _read(path, modified_ns, symbol, interval, mode):
    minutes = _minutes(json.loads(path.read_bytes()), symbol, mode)
    return resample_bars(minutes, interval)


def _archive(folder, symbol, day, now, check):
    port = tunnel_port(read_pin())
    if not port or market_proxy() != f"http://127.0.0.1:{port}":
        raise ConnectionError("夜盘行情需要虚拟网卡")
    raw = public_bytes(
        f"https://api.robinhood.com/marketdata/historicals/{symbol}/?interval=minute&span=day&bounds=24_5",
        7, {"Accept": "application/json", "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismQuant/1.0"},
        _MAX_BYTES,
    )
    if tunnel_port(read_pin()) != port:
        raise ConnectionError("行情通道已切换")
    data = json.loads(raw)
    stamps = {bar.timestamp for bar in _minutes(data, symbol, "23h")
              if _day(bar.timestamp.astimezone(ET)) == day and bar.timestamp + timedelta(minutes=1) <= now}
    if not stamps:
        return False
    rows = [row for row in data["historicals"] if datetime.fromisoformat(row["begins_at"]) in stamps]
    atomic_write_json(folder / symbol / f"{day}.json",
                      dict(symbol=symbol, bounds="24_5", interval="minute", span="day", historicals=rows),
                      indent=None, before_replace=check)
    return True


def refresh_history(folder, check, now=None):
    """盘前结束后抓取当日完整窗口。目录登记跨重启生效，兼容旧单文件。"""
    now = (now or datetime.now(ET)).astimezone(ET)
    day = now.date()
    if not is_trading_day(day) or not time(9, 45) <= now.time() < time(20) or not folder.is_dir():
        return {"ok": True, "skipped": True, "summary": "等待盘前结束或标的登记"}
    symbols = {p.name if p.is_dir() else p.stem for p in folder.iterdir() if p.is_dir() or p.suffix == ".json"}
    saved = failed = empty = 0
    for symbol in sorted(symbols):
        if not _SYMBOL.fullmatch(symbol) or (folder / symbol / f"{day}.json").exists():
            continue
        check()
        try:
            if _archive(folder, symbol, day, now, check):
                saved += 1
            else:
                empty += 1
        except Exception:
            check()
            failed += 1
    return {"ok": not failed, "summary": f"夜盘归档新增 {saved} 个标的，无有效成交 {empty} 个，失败 {failed} 个"}


def chart_supplement(folder: Path, symbol: str, interval: str, mode: str, primary: list) -> list:
    if (mode not in ("23h", "extended") or interval not in ("1m", "5m", "15m", "30m", "1h", "4h")
            or len(primary) < 2 or not _SYMBOL.fullmatch(symbol)):
        return []
    archive = folder / symbol
    paths = [folder / (symbol + ".json")]
    try:
        archive.mkdir(parents=True, exist_ok=True)
        first, last = (_day(datetime.fromtimestamp(bar["t"], ET)).isoformat() for bar in (primary[0], primary[-1]))
        paths.extend(p for p in archive.glob("*.json") if first <= p.stem <= last)
    except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
        pass
    known = {bar["t"] for bar in primary}
    result = {}
    for path in paths:
        try:
            stat = path.stat()
            if stat.st_size <= _MAX_BYTES:
                for bar in _read(path, stat.st_mtime_ns, symbol, interval, mode):
                    if primary[0]["t"] < bar["t"] < primary[-1]["t"] and bar["t"] not in known:
                        result[bar["t"]] = bar
        except (OSError, ValueError, KeyError, TypeError, OverflowError, RecursionError):
            continue
    return [result[t] for t in sorted(result)]


def equity_page(client, symbol, interval, before, mode):
    """按时间向前读一页，保留真实空档。"""
    from quant_system.calendar import is_us_session_open
    from quant_system.dashboard.kline_service import resample_bars as chart_bars

    minutes = {"1m": 1, "5m": 5, "15m": 15, "30m": 30, "1h": 30, "4h": 30}[interval]
    end = datetime.fromtimestamp(before, timezone.utc)
    start = max(end - timedelta(days=min(45, 6 * minutes)), datetime(2022, 1, 1, tzinfo=timezone.utc))
    start = start.replace(hour=0, minute=0, second=0, microsecond=0)
    raw = client.intraday_bars(symbol, start, end, frequency_minutes=minutes, need_extended_hours=mode != "regular")
    bars = {}
    for bar in raw:
        if not start <= bar.timestamp < end or not is_us_session_open(bar.timestamp, mode):
            continue
        if (bar.symbol != symbol or bar.timestamp in bars
                or not all(math.isfinite(v) for v in (bar.open, bar.high, bar.low, bar.close, bar.volume))
                or not 0 < bar.low <= min(bar.open, bar.close) <= max(bar.open, bar.close) <= bar.high
                or bar.volume < 0):
            raise ValueError("历史行情柱校验失败")
        bars[bar.timestamp] = bar
    return chart_bars([bars[t] for t in sorted(bars)], interval)[-1000:]
