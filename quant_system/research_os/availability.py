"""按观测、申报、发布和实际接收中最晚的约束确定可用时间。"""
import re
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING
from typing import Any, Mapping


def iso_day(raw: Any) -> str | None:
    text = str(raw).strip()
    try:
        return text if date.fromisoformat(text).isoformat() == text else None
    except ValueError:
        return None


def day_start(day: str) -> int:
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


FILING_DATES = ("filed_date", "filing_date", "acceptance_date", "filed_at")


def filing_day(record: Mapping[str, Any]) -> str | None:
    """存在多个来源日期时，须满足每个约束。"""
    dates = [iso_day(record[k]) for k in FILING_DATES if k in record]
    return max(dates) if dates and all(dates) else None


def filing_availability(record: Mapping[str, Any]) -> tuple[int, int | None, int | None] | None:
    day = filing_day(record)
    if day is None and any(k in record for k in FILING_DATES):
        return None
    return resolve_availability(record, day)


def _iso_parts(text: str) -> tuple[datetime, str]:
    # 标准库会把 +00:65 自动进位，还会截断微秒后的有效位。
    match = re.fullmatch(
        r"(\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d)(?:\.(\d+))?(Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
        text,
    )
    if not match:
        raise ValueError("可用时刻或时区无效")
    second, fraction, zone = match.groups()
    stamp = datetime.fromisoformat(second + zone.replace("Z", "+00:00"))
    return stamp.astimezone(timezone.utc), (fraction or "").rstrip("0")


def capture_key(raw: Any) -> str | None:
    """等价时区和小数尾零归并，保留原始时间文案及所有有效小数位。"""
    try:
        stamp, fraction = _iso_parts(str(raw).strip())
    except (ValueError, OverflowError):
        return None
    return stamp.replace(tzinfo=None).isoformat() + ("." + fraction if fraction else "") + "Z"


def timestamp_ceiling(raw: Any) -> int:
    """不把尚未收到的亚秒数据提前到当前整秒。"""
    text = str(raw).strip()
    try:
        value = Decimal(text)
    except InvalidOperation:
        stamp, fraction = _iso_parts(text)
        value = Decimal(int(stamp.timestamp()) + int(bool(fraction)))
    if not value.is_finite() or not 0 < value < 10**20:
        raise ValueError("无效的可用时刻")
    for unit in (10**9, 10**6, 1000):
        if value >= 10**9 * unit:
            value /= unit
            break
    return int(value.to_integral_value(rounding=ROUND_CEILING))


def resolve_availability(record: Mapping[str, Any], event_day: Any) -> tuple[int, int | None, int | None] | None:
    """保留日频次日下限。缺少实际接收时刻时不能据此证明当时已收到。"""
    bounds = []
    if event_day is not None:
        observed = iso_day(event_day)
        if observed is None:
            return None
        bounds.append(day_start(observed) + 86400)
    if record.get("available_date") is not None:
        day = iso_day(record["available_date"])
        if day is None:
            return None
        bounds.append(day_start(day))
    try:
        release = timestamp_ceiling(record["available_ts"]) if record.get("available_ts") is not None else None
        receipt = timestamp_ceiling(record["received_ts"]) if record.get("received_ts") is not None else None
    except (ValueError, OverflowError, OSError):
        return None
    if not bounds and release is None:
        return None
    effective = max(*bounds, release or 0, receipt or 0)
    if not 0 < effective < 253402300800:
        return None
    return effective, release, receipt


def snapshot_available_ts(record: Mapping[str, Any]) -> int | None:
    """快照必须有带时区的采集时间，目录名不能代替采集时间。"""
    try:
        captured = datetime.fromisoformat(str(record["captured_utc"]).strip().replace("Z", "+00:00"))
        if captured.tzinfo is None:
            return None
        ts = timestamp_ceiling(record["captured_utc"])
    except (KeyError, ValueError, OverflowError, OSError):
        return None
    times = resolve_availability({**record, "available_ts": record.get("available_ts", ts)}, None)
    if times is None or (record.get("as_of_date") is not None and not iso_day(record["as_of_date"])):
        return None
    day = iso_day(record.get("as_of_date"))
    return max(ts, times[0], day_start(day) if day else 0)
