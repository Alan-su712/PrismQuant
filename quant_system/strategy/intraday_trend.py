"""1 分钟日内趋势策略（只做多、固定规则、不使用未收盘 K 线）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Sequence

from quant_system.broker.base import Position
from quant_system.calendar import ET, effective_flatten_time, session_bounds, to_et
from quant_system.config import Settings
from quant_system.data.bars import Bar, filter_closed_bars
from quant_system.strategy.indicators import atr, ema, rsi, session_vwap


@dataclass(frozen=True)
class Signal:
    """策略产出的标准化交易信号（含原因说明）。"""

    symbol: str
    action: str  # "BUY" 或 "SELL"
    strength: float
    reason: str
    bar_time: datetime
    close: float
    atr14: float | None = None
    target_notional: float = 0.0
    stopped_out: bool = False


class IntradayTrendStrategy:
    """日内趋势策略：EMA9/EMA21 金叉 + 站上当日 VWAP + RSI(14)∈[50,70]，ATR 硬止损止盈。"""

    def evaluate(
        self,
        symbol: str,
        bars: Sequence[Bar],
        now: datetime,
        *,
        settings: Settings,
        position: Position | None = None,
        available_cash: float = 0.0,
        llm_light: str = "green",
        stopped_out_today: bool = False,
    ) -> Signal | None:
        sym = symbol.strip().upper()
        closed = filter_closed_bars(bars, now)
        if len(closed) < 22:
            return None

        now_et = to_et(now)
        bounds = session_bounds(now_et.date())
        if bounds is None:
            return None
        open_dt, _close_dt = bounds
        flatten_dt = effective_flatten_time(now_et.date(), settings.flatten_at_et)

        closes = [b.close for b in closed]
        ema9 = ema(closes, 9)
        ema21 = ema(closes, 21)
        rsi14 = rsi(closes, 14)
        atr14 = atr(closed, 14)
        vwap = session_vwap(closed)

        last_bar = closed[-1]
        c_last = last_bar.close
        e9_curr = ema9[-1]
        e21_curr = ema21[-1]
        r_curr = rsi14[-1]
        a_curr = atr14[-1]
        v_curr = vwap[-1]

        if e9_curr is None or e21_curr is None or r_curr is None or a_curr is None or v_curr is None:
            return None

        # 持仓管理（出场优先，永不受 LLM 阻拦）
        if position is not None and position.quantity > 1e-6:
            if flatten_dt is not None and now_et >= flatten_dt:
                return Signal(
                    symbol=sym,
                    action="SELL",
                    strength=1.0,
                    reason=f"临近收盘 ({flatten_dt.strftime('%H:%M')} ET) 强制平仓不隔夜",
                    bar_time=last_bar.timestamp,
                    close=c_last,
                    atr14=a_curr,
                )
            entry = position.avg_price
            if entry > 0 and a_curr > 0:
                if c_last <= entry - 1.5 * a_curr:
                    return Signal(
                        symbol=sym,
                        action="SELL",
                        strength=1.0,
                        reason=f"触发硬止损：现价 {c_last:.2f} ≤ 入场 {entry:.2f} - 1.5×ATR({a_curr:.2f})",
                        bar_time=last_bar.timestamp,
                        close=c_last,
                        atr14=a_curr,
                        stopped_out=True,
                    )
                if c_last >= entry + 3.0 * a_curr:
                    return Signal(
                        symbol=sym,
                        action="SELL",
                        strength=1.0,
                        reason=f"触发止盈：现价 {c_last:.2f} ≥ 入场 {entry:.2f} + 3.0×ATR({a_curr:.2f})",
                        bar_time=last_bar.timestamp,
                        close=c_last,
                        atr14=a_curr,
                    )
            if e9_curr < e21_curr:
                return Signal(
                    symbol=sym,
                    action="SELL",
                    strength=0.8,
                    reason=f"EMA9({e9_curr:.2f}) 低于 EMA21({e21_curr:.2f})，趋势转弱平仓",
                    bar_time=last_bar.timestamp,
                    close=c_last,
                    atr14=a_curr,
                )
            return None

        # 开仓条件（仅在常规时段开盘 15 分钟后至 15:30 ET 前；半日市同步提前）
        if stopped_out_today:
            return None
        entry_start = open_dt + timedelta(minutes=15)
        normal_cutoff = datetime.combine(now_et.date(), time(15, 30), tzinfo=ET)
        halfday_cutoff = (flatten_dt - timedelta(minutes=25)) if flatten_dt else normal_cutoff
        entry_end = min(normal_cutoff, halfday_cutoff)
        if not (entry_start <= now_et < entry_end):
            return None

        # 最近 3 根已收盘柱内出现 EMA9 上穿 EMA21，且当前仍维持 EMA9 > EMA21
        if e9_curr <= e21_curr:
            return None
        recent_cross = False
        n = len(closed)
        for idx in range(max(1, n - 3), n):
            prev_9, prev_21 = ema9[idx - 1], ema21[idx - 1]
            curr_9, curr_21 = ema9[idx], ema21[idx]
            if prev_9 is not None and prev_21 is not None and curr_9 is not None and curr_21 is not None:
                if prev_9 <= prev_21 and curr_9 > curr_21:
                    recent_cross = True
                    break
        if not recent_cross:
            return None

        if c_last <= v_curr:
            return None
        if not (50.0 <= r_curr <= 70.0):
            return None

        base_cap = min(max(0.0, available_cash), settings.capital_usd * settings.max_position_pct)
        if llm_light == "yellow":
            base_cap *= 0.5
        target_notional = round(base_cap, 2)
        if target_notional < settings.min_order_notional_usd:
            return None

        strength = min(1.0, max(0.2, (r_curr - 50.0) / 20.0 * 0.5 + 0.5))
        return Signal(
            symbol=sym,
            action="BUY",
            strength=round(strength, 3),
            reason=(
                f"EMA9({e9_curr:.2f})上穿EMA21({e21_curr:.2f})，站上VWAP({v_curr:.2f})，"
                f"RSI14={r_curr:.1f}"
            ),
            bar_time=last_bar.timestamp,
            close=c_last,
            atr14=a_curr,
            target_notional=target_notional,
        )
