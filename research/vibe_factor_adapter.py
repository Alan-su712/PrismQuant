"""把 Vibe-Trading 因子思路适配到本地嘉信 OHLCV 日线。"""

from __future__ import annotations

import math
from statistics import stdev


def snapshot(rows: list[dict]) -> dict:
    if len(rows) < 21:
        return {}

    window = rows[-21:]
    try:
        closes = [float(row["close"]) for row in window]
        highs = [float(row["high"]) for row in window[1:]]
        lows = [float(row["low"]) for row in window[1:]]
    except (KeyError, TypeError, ValueError):
        return {}

    if any(not math.isfinite(value) or value <= 0 for value in closes + highs + lows):
        return {}

    daily_returns = [closes[index] / closes[index - 1] - 1.0 for index in range(1, len(closes))]
    if not all(math.isfinite(value) for value in daily_returns):
        return {}

    high = max(highs)
    low = min(lows)
    price_range = high - low
    gross_path = sum(abs(value) for value in daily_returns)
    if price_range <= 0 or gross_path <= 0:
        return {}

    return {
        "range_position_20": (closes[-1] - low) / price_range,
        "trend_efficiency_20": min(1.0, abs(closes[-1] / closes[0] - 1.0) / gross_path),
        "realized_volatility_20": stdev(daily_returns),
        "as_of": str(window[-1].get("date") or ""),
        "source": "Vibe-Trading/Qlib 因子思路的本地适配",
    }
