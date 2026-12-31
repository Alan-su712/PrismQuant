"""美股 NYSE / Nasdaq 5×23 交易日历、节假日、半日市与全时段（夜盘/盘前/常规/盘后/清算维护）判断。"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BJ = ZoneInfo("Asia/Shanghai")
PRE_MARKET_OPEN = time(4, 0)
MARKET_OPEN = time(9, 30)
REGULAR_CLOSE = time(16, 0)
EARLY_CLOSE = time(13, 0)
AFTER_HOURS_CLOSE = time(20, 0)
EARLY_AFTER_HOURS_CLOSE = time(17, 0)
OVERNIGHT_OPEN = time(21, 0)

# 临时休市不进入全年假期缓存。仅核实到公告日期，保守地从美东次日零点起可见。
# 依据为芝加哥交易所 2012 年 10 月 28、29 日通知及纽交所 2018 年 12 月 1 日公告。
_CLOSURE_KNOWN_FROM = {
    date(2012, 10, 29): date(2012, 10, 29),
    date(2012, 10, 30): date(2012, 10, 30),
    date(2018, 12, 5): date(2018, 12, 2),
}

US_SESSION_MODES = ("regular", "extended", "23h")
US_ACTIVE_PHASES_BY_MODE: dict[str, frozenset[str]] = {
    "regular": frozenset({"regular"}),
    "extended": frozenset({"pre_market", "regular", "after_hours"}),
    "23h": frozenset({"overnight", "pre_market", "regular", "after_hours"}),
}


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


@lru_cache(maxsize=64)
def _nyse_holidays_cached(year: int) -> frozenset[date]:
    """按年份缓存不可变 NYSE 休市日集合，消除高并发校验中的重复日历推算。"""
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
    return frozenset(holidays)


def nyse_holidays(year: int) -> set[date]:
    """返回指定年份涉及的 NYSE 法定休市日（遵循 NYSE Rule 7.2：周六元旦绝不在周五 12/31 补休）。"""
    return set(_nyse_holidays_cached(year))


def is_trading_day(day: date, *, as_of: date | None = None) -> bool:
    """默认核对当日实际开市情况。查询未来日程须传入决策时的美东日期。"""
    known_from = _CLOSURE_KNOWN_FROM.get(day)
    if known_from is not None and (as_of or day) >= known_from:
        return False
    return day.weekday() < 5 and day not in _nyse_holidays_cached(day.year)


def is_early_close_day(day: date, *, as_of: date | None = None) -> bool:
    """判断是否为半日市（13:00 ET 收盘）：感恩节次日、平安夜（非假日工作日）。"""
    if not is_trading_day(day, as_of=as_of):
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


def session_bounds(day: date, *, as_of: date | None = None) -> tuple[datetime, datetime] | None:
    """返回交易日常规时段的 (开盘, 收盘) 美东时间；非交易日返回 None。"""
    if not is_trading_day(day, as_of=as_of):
        return None
    close_t = EARLY_CLOSE if is_early_close_day(day, as_of=as_of) else REGULAR_CLOSE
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


def normalize_us_session_mode(mode: str | None, *, default: str = "regular") -> str:
    """归一化美股交易时段模式：'regular' | 'extended' | '23h'。"""
    clean = str(mode or "").strip().lower()
    if clean in {"23h", "24h", "overnight", "5x23", "23_5", "full_23h"}:
        return "23h"
    if clean in {"extended", "16h", "pre_post", "day"}:
        return "extended"
    if clean in {"regular", "rth", "normal"}:
        return "regular"
    return default if default in US_SESSION_MODES else "regular"


def us_session_phase(dt: datetime) -> str:
    """返回美股 5×23 精确子时段（严格按 America/New_York 自动适配夏令时/冬令时）。

    返回值：
    - 'regular'     : 常规盘 09:30–16:00 ET（半日市 09:30–13:00 ET）
    - 'pre_market'  : 盘前 04:00–09:30 ET（开市日）
    - 'after_hours' : 盘后 16:00–20:00 ET（半日市 13:00–17:00 ET）
    - 'overnight'   : 夜盘 21:00–04:00 ET（周日 21:00 起至周五 04:00 止，要求归属的下一交易日开市）
    - 'maintenance' : 清算与公司行动维护窗 20:00–21:00 ET（半日市 17:00–21:00 ET），禁止下单
    - 'closed'      : 周末或 NYSE 法定休市日
    """
    local = to_et(dt)
    day = local.date()
    t = local.time()

    # 1) 凌晨 00:00–04:00 ET：归属当日（例如周一 00:00–04:00 为周日夜盘延续）
    if t < PRE_MARKET_OPEN:
        return "overnight" if is_trading_day(day) else "closed"

    # 2) 晚间 21:00–24:00 ET：归属次日（例如周日 21:00 开启周一交易日夜盘；周五 21:00 次日周六不开市）
    if t >= OVERNIGHT_OPEN:
        next_day = day + timedelta(days=1)
        return "overnight" if is_trading_day(next_day, as_of=day) else "closed"

    # 3) 日间 04:00–21:00 ET：按当日是否为开市日细分
    if not is_trading_day(day):
        return "closed"

    early = is_early_close_day(day)
    reg_close = EARLY_CLOSE if early else REGULAR_CLOSE
    ah_close = EARLY_AFTER_HOURS_CLOSE if early else AFTER_HOURS_CLOSE

    if PRE_MARKET_OPEN <= t < MARKET_OPEN:
        return "pre_market"
    if MARKET_OPEN <= t < reg_close:
        return "regular"
    if reg_close <= t < ah_close:
        return "after_hours"
    # ah_close (20:00 / 半日市 17:00) 至 21:00 ET：若次日为交易日则属每日清算维护窗，否则休市（如周五晚 20:00 后）
    next_day = day + timedelta(days=1)
    return "maintenance" if is_trading_day(next_day, as_of=day) else "closed"


def is_extended_23h_session(dt: datetime) -> bool:
    """判断时刻是否处于美股 5×23 可交易时段（排除 20:00–21:00 清算维护窗及周末/假日）。"""
    return us_session_phase(dt) in US_ACTIVE_PHASES_BY_MODE["23h"]


def is_us_session_open(dt: datetime, session_mode: str = "regular") -> bool:
    """按指定美股时段模式（regular / extended / 23h）判断当前是否允许交易。"""
    norm = normalize_us_session_mode(session_mode, default="regular")
    return us_session_phase(dt) in US_ACTIVE_PHASES_BY_MODE[norm]


def effective_us_trading_date(dt: datetime) -> date:
    """返回美股 5×23 归属交易日：美东 21:00 之后的夜盘归属次日（T+1），防止跨午夜重复拉取日线与调仓抖动。"""
    local = to_et(dt)
    if local.time() >= OVERNIGHT_OPEN:
        return local.date() + timedelta(days=1)
    return local.date()


def is_us_auction_buffer(dt: datetime) -> bool:
    """判断时刻是否处于美股开/收盘集合竞价尖刺缓冲期（09:28–09:31 或收盘前1分至后1分 ET）。"""
    local = to_et(dt)
    day = local.date()
    if not is_trading_day(day):
        return False
    t = local.time()
    # 开盘集合竞价尖刺窗 09:28:00 – 09:31:00 ET
    if time(9, 28) <= t < time(9, 31):
        return True
    # 收盘 MOC 竞价尖刺窗 15:59:00 – 16:01:00 ET（半日市 12:59:00 – 13:01:00 ET）
    close_t = EARLY_CLOSE if is_early_close_day(day) else REGULAR_CLOSE
    close_dt = datetime.combine(day, close_t, tzinfo=ET)
    return (close_dt - timedelta(minutes=1)) <= local < (close_dt + timedelta(minutes=1))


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


def is_market_open(
    dt: datetime,
    *,
    market_track: str = "us_equity",
    us_session_mode: str = "regular",
) -> bool:
    """按交易赛道判断市场是否开市（crypto_spot 7×24 返回 True，美股按 us_session_mode 判断）。"""
    if str(market_track or "us_equity").strip().lower() == "crypto_spot":
        return True
    return is_us_session_open(dt, us_session_mode)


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


def next_session_info(now: datetime | None = None, *, session_mode: str = "regular") -> dict:
    """当前/下一个常规与 5×23 时段（美东与北京时间）及未来 7 天内的休市、半日市提醒。"""
    ref = to_et(now) if now is not None else datetime.now(timezone.utc).astimezone(ET)
    norm_mode = normalize_us_session_mode(session_mode, default="regular")
    phase = us_session_phase(ref)
    bounds = session_bounds(ref.date())
    regular_open_now = is_regular_session(ref)
    open_now = is_us_session_open(ref, norm_mode)
    if bounds is not None and ref < bounds[1]:
        start_dt, end_dt = bounds
    else:
        day = ref.date()
        found = None
        for _ in range(14):
            day += timedelta(days=1)
            found = session_bounds(day, as_of=ref.date())
            if found is not None:
                break
        start_dt, end_dt = found  # type: ignore[misc]
    alerts: list[str] = []
    for offset in range(0, 8):
        day = ref.date() + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        if day in _CLOSURE_KNOWN_FROM and ref.date() >= _CLOSURE_KNOWN_FROM[day]:
            alerts.append(f"{day.isoformat()} 为美股临时休市日")
        elif day in (nyse_holidays(day.year) | nyse_holidays(day.year + 1)):
            alerts.append(f"{day.isoformat()} 为美股法定休市日")
        elif is_early_close_day(day, as_of=ref.date()):
            alerts.append(f"{day.isoformat()} 为半日市（美东 13:00 收盘）")
    return {
        "now_et": ref.strftime("%Y-%m-%d %H:%M:%S"),
        "now_bj": ref.astimezone(BJ).strftime("%Y-%m-%d %H:%M:%S"),
        "session_open": bool(open_now),
        "regular_session_open": bool(regular_open_now),
        "session_phase": phase,
        "session_mode": norm_mode,
        "is_extended_hours": phase in {"pre_market", "after_hours", "overnight"},
        "maintenance_window_et": "20:00-21:00 ET",
        "trading_date_et": effective_us_trading_date(ref).isoformat(),
        "current_or_next_open_et": start_dt.strftime("%Y-%m-%d %H:%M"),
        "current_or_next_open_bj": start_dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M"),
        "current_or_next_close_et": end_dt.strftime("%Y-%m-%d %H:%M"),
        "current_or_next_close_bj": end_dt.astimezone(BJ).strftime("%Y-%m-%d %H:%M"),
        "upcoming_alerts": alerts,
    }
