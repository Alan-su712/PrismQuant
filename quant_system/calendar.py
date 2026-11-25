"""美股 NYSE 交易日历、节假日、半日市与常规时段判断（统一使用美东时间）。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BJ = ZoneInfo("Asia/Shanghai")
MARKET_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)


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


def nyse_holidays(year: int) -> set[date]:
    """返回指定年份涉及的 NYSE 法定休市日（遵循 NYSE Rule 7.2：周六元旦绝不在周五 12/31 补休）。"""
    holidays = {
        _nth_weekday(year, 1, 0, 3),    # 马丁·路德·金纪念日
        _nth_weekday(year, 2, 0, 3),    # 总统日
        _easter_sunday(year) - timedelta(days=2),  # 耶稣受难日
        _last_weekday(year, 5, 0),      # 阵亡将士纪念日
        _observed(date(year, 7, 4)),    # 独立日
        _nth_weekday(year, 9, 0, 1),    # 劳动节
        _nth_weekday(year, 11, 3, 4),   # 感恩节
        _observed(date(year, 12, 25)),  # 圣诞节
    }
    nyd = date(year, 1, 1)
    if nyd.weekday() == 6:
        holidays.add(date(year, 1, 2))
    elif nyd.weekday() < 5:
        holidays.add(nyd)
    if year >= 2022:
        holidays.add(_observed(date(year, 6, 19)))  # 六月节
    return holidays


def is_trading_day(day: date) -> bool:
    """判断是否为美股常规开市日（排除周末与 NYSE 节假日）。"""
    return day.weekday() < 5 and day not in nyse_holidays(day.year)


def is_early_close_day(day: date) -> bool:
    """判断是否为半日市（13:00 ET 收盘）：感恩节次日、平安夜（非假日工作日）。"""
    if not is_trading_day(day):
        return False
    thanksgiving = _nth_weekday(day.year, 11, 3, 4)
    day_after_thanksgiving = thanksgiving + timedelta(days=1)
    if day == day_after_thanksgiving:
        return True
    if day.month == 12 and day.day == 24:
        return True
    # 7 月 3 日若为独立日前最后一个工作日（且 7 月 4 日不在周五导致 7 月 3 日补休）
    if day.month == 7 and day.day == 3 and date(day.year, 7, 4).weekday() < 5:
        return True
    return False


def to_et(dt: datetime) -> datetime:
    """转换到美东时区；若为 naive datetime 则假定已是美东时间。"""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=ET)
    return dt.astimezone(ET)


def session_bounds(day: date) -> tuple[datetime, datetime] | None:
    """返回交易日常规时段的 (开盘, 收盘) 美东时间；非交易日返回 None。"""
    if not is_trading_day(day):
        return None
    close_t = EARLY_CLOSE if is_early_close_day(day) else REGULAR_CLOSE
    return (
        datetime.combine(day, MARKET_OPEN, tzinfo=ET),
        datetime.combine(day, close_t, tzinfo=ET),
    )


def is_regular_session(dt: datetime) -> bool:
    """判断时刻是否处于常规交易时段 [09:30, 收盘)。"""
    local = to_et(dt)
    bounds = session_bounds(local.date())
    if bounds is None:
        return False
    start_dt, end_dt = bounds
    return start_dt <= local < end_dt


def is_crypto_symbol(sym: str) -> bool:
    """判断标的代码是否为加密货币现货交易对（如 BTCUSDT、BTC-USD、ETH/USDT 等）。"""
    s = str(sym or "").strip().upper()
    if not s:
        return False
    for suffix in ("-USD", "-USDT", "-USDC", "/USD", "/USDT", "/USDC", "_USD", "_USDT", "_USDC"):
        if s.endswith(suffix):
            return len(s[: -len(suffix)]) >= 2
    if (s.endswith("USDT") or s.endswith("USDC")) and len(s) >= 6:
        return True
    return False


def is_market_open(dt: datetime, *, market_track: str = "us_equity") -> bool:
    """按交易赛道判断市场是否开市（crypto_spot 7×24 返回 True，其余走美股常规时段判断）。"""
    if str(market_track or "us_equity").strip().lower() == "crypto_spot":
        return True
    return is_regular_session(dt)


def effective_flatten_time(day: date, default_flatten_et: str = "15:55") -> datetime | None:
    """返回当日强制平仓时间点（半日市自动提前至收盘前 5 分钟）。"""
    bounds = session_bounds(day)
    if bounds is None:
        return None
    _open_dt, close_dt = bounds
    hour, minute = (int(part) for part in default_flatten_et.split(":", 1))
    configured = datetime.combine(day, time(hour, minute), tzinfo=ET)
    halfday_cap = close_dt - timedelta(minutes=5)
    return min(configured, halfday_cap)


def next_session_info(now: datetime | None = None) -> dict:
    """当前/下一个常规时段（美东与北京时间）及未来 7 天内的休市、半日市提醒。"""
    ref = to_et(now) if now is not None else datetime.now(timezone.utc).astimezone(ET)
    bounds = session_bounds(ref.date())
    open_now = is_regular_session(ref)
    if bounds is not None and ref < bounds[1]:
        start_dt, end_dt = bounds
    else:
        day = ref.date()
        found = None
        for _ in range(14):
            day += timedelta(days=1)
            found = session_bounds(day)
            if found is not None:
                break
        start_dt, end_dt = found  # type: ignore[misc]
    alerts: list[str] = []
    for offset in range(0, 8):
        day = ref.date() + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        if day in (nyse_holidays(day.year) | nyse_holidays(day.year + 1)):
            alerts.append(f"{day.isoformat()} 为美股法定休市日")
        elif is_early_close_day(day):
            alerts.append(f"{day.isoformat()} 为半日市（美东 13:00 收盘）")
    return {
        "now_et": ref.strftime("%Y-%m-%d %H:%M:%S"),
        "now_bj": ref.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "session_open": bool(open_now),
        "current_or_next_open_et": start_dt.strftime("%Y-%m-%d %H:%M"),
        "current_or_next_open_bj": start_dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M"),
        "current_or_next_close_et": end_dt.strftime("%Y-%m-%d %H:%M"),
        "current_or_next_close_bj": end_dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M"),
        "upcoming_alerts": alerts,
    }
