"""纯函数技术指标：EMA、RSI、ATR 与按美东交易日重置的当日 VWAP。"""

from __future__ import annotations

from datetime import date
from typing import Sequence

import numpy as np
from scipy.stats import rankdata

from quant_system.calendar import ET
from quant_system.data.bars import Bar


def rank_normalize_cs(raw: np.ndarray) -> np.ndarray:
    """对二维矩阵每列独立截面分位秩缩放到 [-0.5, +0.5]；缺失填 0.0（截面中位数）。"""
    out = np.zeros_like(raw, dtype=float)
    for j in range(raw.shape[1]):
        col = raw[:, j]
        valid = np.isfinite(col)
        n = int(valid.sum())
        if n >= 2:
            out[valid, j] = (rankdata(col[valid], method="average") - 0.5) / n - 0.5
    return out


def rank_normalize_1d(vals: np.ndarray) -> np.ndarray:
    """对一维向量独立截面分位秩缩放到 [-0.5, +0.5]；缺失填 0.0。"""
    out = np.zeros(len(vals), dtype=float)
    valid = np.isfinite(vals)
    n = int(valid.sum())
    if n >= 2:
        out[valid] = (rankdata(vals[valid], method="average") - 0.5) / n - 0.5
    return out


def ema(values: Sequence[float], period: int) -> list[float | None]:
    """指数移动平均线；前 period-1 项返回 None，第 period 项以简单均值初始化。"""
    if period <= 0:
        raise ValueError("EMA period 必须大于 0")
    n = len(values)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    seed = sum(float(x) for x in values[:period]) / period
    out[period - 1] = seed
    k = 2.0 / (period + 1)
    prev = seed
    for i in range(period, n):
        curr = prev + k * (float(values[i]) - prev)
        out[i] = curr
        prev = curr
    return out


def rsi(closes: Sequence[float], period: int = 14) -> list[float | None]:
    """Wilder 口径 RSI；前 period 项返回 None。"""
    if period <= 0:
        raise ValueError("RSI period 必须大于 0")
    n = len(closes)
    out: list[float | None] = [None] * n
    if n <= period:
        return out
    gains = 0.0
    losses = 0.0
    for i in range(1, period + 1):
        diff = float(closes[i]) - float(closes[i - 1])
        if diff >= 0:
            gains += diff
        else:
            losses -= diff
    avg_gain = gains / period
    avg_loss = losses / period
    out[period] = 100.0 if avg_loss == 0 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for i in range(period + 1, n):
        diff = float(closes[i]) - float(closes[i - 1])
        gain = diff if diff > 0 else 0.0
        loss = -diff if diff < 0 else 0.0
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        if avg_loss == 0:
            out[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            out[i] = 100.0 - 100.0 / (1.0 + rs)
    return out


def atr(bars: Sequence[Bar], period: int = 14) -> list[float | None]:
    """Wilder 口径平均真实波幅 ATR；前 period-1 项返回 None。"""
    if period <= 0:
        raise ValueError("ATR period 必须大于 0")
    n = len(bars)
    out: list[float | None] = [None] * n
    if n < period:
        return out
    trs: list[float] = []
    for i, bar in enumerate(bars):
        if i == 0:
            tr = float(bar.high) - float(bar.low)
        else:
            prev_close = float(bars[i - 1].close)
            tr = max(
                float(bar.high) - float(bar.low),
                abs(float(bar.high) - prev_close),
                abs(float(bar.low) - prev_close),
            )
        trs.append(max(0.0, tr))
    seed = sum(trs[:period]) / period
    out[period - 1] = seed
    prev = seed
    for i in range(period, n):
        curr = (prev * (period - 1) + trs[i]) / period
        out[i] = curr
        prev = curr
    return out


def session_vwap(bars: Sequence[Bar]) -> list[float | None]:
    """按美东自然交易日重置的当日成交量加权均价（VWAP）。"""
    out: list[float | None] = []
    cur_day: date | None = None
    cum_pv = 0.0
    cum_vol = 0.0
    for bar in bars:
        day = bar.timestamp.astimezone(ET).date()
        if day != cur_day:
            cur_day = day
            cum_pv = 0.0
            cum_vol = 0.0
        typical = (float(bar.high) + float(bar.low) + float(bar.close)) / 3.0
        vol = max(0.0, float(bar.volume))
        cum_pv += typical * vol
        cum_vol += vol
        if cum_vol > 0:
            out.append(cum_pv / cum_vol)
        else:
            out.append(typical)
    return out
