"""Frozen plausibility rules for data-layer v2.

These thresholds were set before the coverage panel was rebuilt.
Do not move them because a year passes or fails.
"""

from __future__ import annotations

from datetime import date

MCAP_MIN_DOLLARS = 1_000_000_000
SHARE_JUMP_MULTIPLE = 3.0
CAP_PRICE_GAP = 2.0


def class_partner(symbol: str) -> str | None:
    """The other listed class of an -A/-B pair. No other pattern is inferred."""
    if symbol.endswith("-A"):
        return symbol[:-2] + "-B"
    if symbol.endswith("-B"):
        return symbol[:-2] + "-A"
    return None


def share_ratio_jumps(previous: float, current: float) -> bool:
    if previous <= 0 or current <= 0:
        return False
    ratio = current / previous
    return ratio > SHARE_JUMP_MULTIPLE or ratio < 1.0 / SHARE_JUMP_MULTIPLE


def cap_and_price_diverge(cap_multiple: float, price_multiple: float) -> bool:
    """True when the two multiples differ by more than a factor of two."""
    if cap_multiple <= 0 or price_multiple <= 0:
        return True
    high = max(cap_multiple, price_multiple)
    low = min(cap_multiple, price_multiple)
    return high / low > CAP_PRICE_GAP


def split_recorded(dates: list[date], start: date, end: date) -> bool:
    """A split or stock dividend on (start, end] is a recorded share-count event."""
    return any(start < day <= end for day in dates)
