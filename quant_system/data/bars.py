"""1 分钟 K 线数据结构、已收盘严格过滤、内存滚动窗口与历史 CSV 读取。"""

from __future__ import annotations

import csv
from collections import deque
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Iterable

from quant_system.calendar import ET, is_regular_session
from quant_system.paths import ROOT

DEFAULT_MAX_HISTORY_DATE = date(2024, 12, 31)


@dataclass(frozen=True)
class Bar:
    """单根 1 分钟 K 线（时间戳为该分钟起点，UTC）。"""

    symbol: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float


def minute_start_utc(moment: datetime) -> datetime:
    """将任意时间向下取整到所在分钟起点（UTC）。"""
    utc = moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
    return utc.replace(second=0, microsecond=0)


def filter_closed_bars(bars: Iterable[Bar], now: datetime) -> list[Bar]:
    """严格剔除未收盘 K 线：仅保留 timestamp < 当前分钟起点 的已收盘柱。"""
    cutoff = minute_start_utc(now)
    closed = [
        bar for bar in bars
        if (bar.timestamp if bar.timestamp.tzinfo else bar.timestamp.replace(tzinfo=timezone.utc)) < cutoff
    ]
    closed.sort(key=lambda b: b.timestamp)
    return closed


def filter_closed_daily_bars(bars: Iterable[Bar], now: datetime) -> list[Bar]:
    """日线只保留美东日期严格早于今天的柱（今天的日线尚未收盘），并按美东日期去重（保留后者）。"""
    today = (now.astimezone(ET) if now.tzinfo else now.replace(tzinfo=timezone.utc).astimezone(ET)).date()
    by_day: dict[date, Bar] = {}
    for bar in sorted(bars, key=lambda b: b.timestamp):
        ts = bar.timestamp if bar.timestamp.tzinfo else bar.timestamp.replace(tzinfo=timezone.utc)
        day = ts.astimezone(ET).date()
        if day < today:
            by_day[day] = bar
    return [by_day[d] for d in sorted(by_day)]


class BarStore:
    """每个标的保存最近 400 根已收盘 1 分钟 K 线的内存滚动窗口。"""

    def __init__(self, maxlen: int = 400) -> None:
        self._maxlen = int(maxlen)
        self._bars: dict[str, deque[Bar]] = {}

    def update(self, symbol: str, bars: Iterable[Bar], now: datetime) -> list[Bar]:
        sym = symbol.strip().upper()
        closed = filter_closed_bars(bars, now)
        by_ts: dict[datetime, Bar] = {
            b.timestamp: b for b in self._bars.get(sym, ())
        }
        for bar in closed:
            ts = bar.timestamp if bar.timestamp.tzinfo else bar.timestamp.replace(tzinfo=timezone.utc)
            by_ts[ts] = Bar(
                symbol=sym,
                timestamp=ts,
                open=bar.open,
                high=bar.high,
                low=bar.low,
                close=bar.close,
                volume=bar.volume,
            )
        ordered = sorted(by_ts.values(), key=lambda b: b.timestamp)[-self._maxlen:]
        self._bars[sym] = deque(ordered, maxlen=self._maxlen)
        return list(self._bars[sym])

    def closed_bars(self, symbol: str, now: datetime) -> list[Bar]:
        sym = symbol.strip().upper()
        return filter_closed_bars(self._bars.get(sym, ()), now)


def _parse_csv_time(raw: str) -> datetime:
    text = raw.strip()
    if text.isdigit():
        val = int(text)
        if val > 10_000_000_000:
            val //= 1000
        return datetime.fromtimestamp(val, timezone.utc)
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ET)
    return dt.astimezone(timezone.utc)


def load_minute_csv(
    path: Path,
    symbol: str,
    *,
    max_date: date | None = DEFAULT_MAX_HISTORY_DATE,
    regular_only: bool = True,
) -> list[Bar]:
    """读取历史 1 分钟 CSV（time,open,high,low,close,volume），禁止触碰 holdout。"""
    holdout = (ROOT / "holdout").resolve()
    resolved = Path(path).resolve()
    if resolved == holdout or holdout in resolved.parents:
        raise PermissionError(f"严禁读取封存目录 holdout：{resolved}")
    if not resolved.is_file():
        return []
    sym = symbol.strip().upper()
    bars: list[Bar] = []
    with resolved.open("r", encoding="utf-8", newline="") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            raw_time = (row.get("time") or row.get("datetime") or "").strip()
            if not raw_time:
                continue
            ts = _parse_csv_time(raw_time)
            et_dt = ts.astimezone(ET)
            if max_date is not None and et_dt.date() > max_date:
                raise ValueError(f"历史分钟数据 {resolved.name} 含超出上限 {max_date} 的日期 {et_dt.date()}")
            if regular_only and not is_regular_session(et_dt):
                continue
            o = float(row["open"])
            h = float(row["high"])
            l = float(row["low"])
            c = float(row["close"])
            v = float(row.get("volume") or 0.0)
            if c <= 0 or h <= 0 or l <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
    bars.sort(key=lambda b: b.timestamp)
    return bars
