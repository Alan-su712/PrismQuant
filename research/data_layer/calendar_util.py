"""Calendar helpers for the 15-month stale rule."""

from __future__ import annotations

import calendar
from datetime import date


def shift_months(day: date, months: int) -> date:
    month_index = day.month - 1 + months
    year = day.year + month_index // 12
    month = month_index % 12 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def filed_older_than_15_months(filed: date, day: date) -> bool:
    """True when the filing date is strictly more than 15 calendar months before day."""
    return shift_months(filed, 15) < day
