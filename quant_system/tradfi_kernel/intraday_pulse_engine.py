"""PrismPulse-US 美股秒级微观动量与 VWAP 脉冲短线量化引擎（1s 盘口追踪 · 零未来函数 · 快进快出）。

核心设计目标：
1. 彻底摒弃“大盘跌破 50 日均线即全仓踏空观望数周”的低频公募波段枷锁，全天候在 20 只高流动性
   美股核心池中捕捉日内秒级微观 Alpha；
2. 双频融合微观感知：
   - 1s~2s 滑动盘口环状缓冲 (`TickRingBuffer`)：实时追踪最近 120 秒 Mid/Bid/Ask 价格速度
     (`vel_15s`, `vel_45s`)、加速度、点差收敛度、日内高低点与合成 Tick-VWAP；
   - 1m 盘中真实微结构 (`MinuteMicroContext`)：锚定当日成交量加权 Session VWAP、开盘区间
     突破上下沿 (`ORB High/Low`)、1m Wilder RSI(6)、EMA(9/21) 与 1m ATR(14)；当盘初或分钟线
     尚未就绪时无缝降级至 Tick 微结构特征，确保开盘第 1 秒起 100% 标的实时评分在线；
3. 四大短线秒级果断出手形态 (`BUY`)：
   - `ORB_BREAKOUT`（突破狙击）：突破开盘区间/近 15m 箱体高点 + 站稳 VWAP + 跑赢基准 QQQ + 秒级买盘提速；
   - `VWAP_PULLBACK`（回踩起涨）：日内相对强势股回踩当日 VWAP 承接带后秒级买盘翻正抬升；
   - `MICRO_REVERSAL`（超跌脉冲）：日内急杀偏离 VWAP / 低 RSI 极值后自低点右侧有力回升 V 反；
   - `ALPHA_SURGE`（异动抢筹）：近 15~45 秒个股相对 QQQ 爆发独立买盘脉冲且点差紧密；
4. 五重秒级果断平仓机制 (`SELL`)：
   - 日内紧硬止损（`-0.45% ~ -1.15%`，看错秒砍，绝不套成股东）；
   - `+0.50%` 极速上移保本护盾（杜绝盈利单倒亏）；
   - `+0.80%` / `+1.60%` 双阶秒级高水位吊灯移动止盈（冲高回吐即刻落袋）；
   - 高位 RSI 脉冲衰竭或跌破 VWAP 叠加负向 Tick 斜率当秒清仓；
   - 25 分钟滞涨死水自动换马高分新龙头 + `15:55 ET` 收盘前日内平仓。
"""

from __future__ import annotations

import collections
import math
from dataclasses import dataclass
from datetime import datetime, time
from typing import Deque, Mapping, Sequence

import numpy as np

from quant_system.broker.base import Position, Quote
from quant_system.calendar import ET, effective_flatten_time
from quant_system.data.bars import Bar, filter_closed_bars


@dataclass(frozen=True)
class PulseParams:
    """美股日内精选脉冲短线引擎核心可调参数（严选高胜率信号、杜绝高频乱刷）。"""

    max_positions: int = 4
    slot_weight: float = 0.24
    min_entry_score: float = 72.0
    max_spread_bps: float = 35.0
    hard_stop_min_pct: float = 0.0075
    hard_stop_max_pct: float = 0.0150
    hard_stop_atr_mult: float = 2.0
    breakeven_activate_pct: float = 0.0050
    breakeven_lock_pct: float = 0.0008
    trail_activate_pct: float = 0.0080
    trail_tight_activate_pct: float = 0.0160
    trail_retrace_min_pct: float = 0.0028
    trail_retrace_max_pct: float = 0.0055
    trail_tight_retrace_pct: float = 0.0020
    trail_atr_mult: float = 1.15
    stagnant_minutes: float = 45.0
    stagnant_band_pct: float = 0.0018
    rotate_score_gap: float = 18.0
    cooldown_seconds_after_exit: float = 600.0
    cooldown_seconds_after_stop: float = 1200.0
    max_stopouts_per_symbol_per_day: int = 2
    min_confirm_ticks: int = 2
    min_hold_minutes_soft_exit: float = 3.0
    open_warmup_minutes: float = 15.0
    entry_cutoff_et: str = "15:40"
    flatten_at_et: str = "15:55"


@dataclass(frozen=True)
class TickSample:
    ts: float
    mid: float
    bid: float
    ask: float
    last: float


@dataclass(frozen=True)
class PulseSnapshot:
    """单只标的的秒级微观短线评估快照。"""

    symbol: str
    price: float
    bid: float
    ask: float
    spread_bps: float
    vwap: float
    orb_high: float
    orb_low: float
    session_open: float
    session_high: float
    session_low: float
    intraday_ret: float
    rel_strength_qqq: float
    vel_15s: float
    vel_45s: float
    rel_vel_45s: float
    rsi6: float
    ema9: float
    ema21: float
    atr_pct: float
    dist_vwap: float
    entry_mode: str  # "ORB_BREAKOUT" | "VWAP_PULLBACK" | "MICRO_REVERSAL" | "ALPHA_SURGE" | "WATCH"
    score: float
    reason: str


@dataclass(frozen=True)
class PulseExitDecision:
    should_exit: bool
    exit_type: str
    reason: str
    hard_stop_price: float
    trailing_stop_price: float | None
    stopped_out: bool = False


def _ema_last(values: Sequence[float], span: int) -> float:
    if not values:
        return 0.0
    alpha = 2.0 / (span + 1.0)
    acc = float(values[0])
    for v in values[1:]:
        acc = alpha * float(v) + (1.0 - alpha) * acc
    return acc


def _wilder_rsi_last(values: Sequence[float], period: int = 6) -> float:
    n = len(values)
    if n < 3:
        return 52.0
    diffs = np.diff(np.asarray(values, dtype=np.float64))
    gains = np.maximum(diffs, 0.0)
    losses = np.maximum(-diffs, 0.0)
    w = min(period, len(diffs))
    avg_g = float(np.mean(gains[:w]))
    avg_l = float(np.mean(losses[:w]))
    for i in range(w, len(diffs)):
        avg_g = (avg_g * (w - 1) + float(gains[i])) / w
        avg_l = (avg_l * (w - 1) + float(losses[i])) / w
    if avg_l <= 1e-12:
        return 85.0 if avg_g > 1e-12 else 52.0
    rs = avg_g / avg_l
    return float(100.0 - (100.0 / (1.0 + rs)))


class TickRingBuffer:
    """进程内 120 秒高速盘口环状缓存与当日秒级高低点/合成 VWAP 追踪器。"""

    def __init__(self, max_samples: int = 180) -> None:
        self._max_samples = max(30, int(max_samples))
        self._day_et: str = ""
        self._rings: dict[str, Deque[TickSample]] = {}
        self._day_stats: dict[str, dict[str, float]] = {}

    def reset_if_new_day(self, day_et: str) -> None:
        if self._day_et != day_et:
            self._day_et = day_et
            self._rings.clear()
            self._day_stats.clear()

    def ingest_quotes(self, quotes: Mapping[str, Quote], now_ts: float, day_et: str) -> None:
        self.reset_if_new_day(day_et)
        for raw_sym, q in quotes.items():
            if q is None:
                continue
            mid = float(q.mid)
            if not (math.isfinite(mid) and mid > 0.0):
                continue
            sym = str(raw_sym).strip().upper()
            bid = float(q.bid) if (math.isfinite(q.bid) and q.bid > 0) else mid
            ask = float(q.ask) if (math.isfinite(q.ask) and q.ask > 0) else mid
            last = float(q.last) if (math.isfinite(q.last) and q.last > 0) else mid

            ring = self._rings.get(sym)
            if ring is None:
                ring = collections.deque(maxlen=self._max_samples)
                self._rings[sym] = ring
            if not ring or (now_ts - ring[-1].ts) >= 0.4 or abs(mid - ring[-1].mid) > 1e-6:
                ring.append(TickSample(ts=now_ts, mid=mid, bid=bid, ask=ask, last=last))

            st = self._day_stats.get(sym)
            if st is None:
                self._day_stats[sym] = {
                    "open": mid,
                    "high": max(mid, last),
                    "low": min(mid, last),
                    "orb_high": max(mid, last),
                    "orb_low": min(mid, last),
                    "first_ts": now_ts,
                    "twap_sum": mid,
                    "twap_n": 1.0,
                }
            else:
                st["high"] = max(st["high"], mid, last)
                st["low"] = min(st["low"], mid, last)
                if (now_ts - st["first_ts"]) <= 900.0:
                    st["orb_high"] = max(st["orb_high"], mid, last)
                    st["orb_low"] = min(st["orb_low"], mid, last)
                st["twap_sum"] += mid
                st["twap_n"] += 1.0

    def velocity(self, symbol: str, lookback_sec: float, now_ts: float) -> float:
        ring = self._rings.get(symbol.upper())
        if not ring or len(ring) < 2:
            return 0.0
        cur = ring[-1].mid
        ref = ring[0].mid
        target_ts = now_ts - max(1.0, float(lookback_sec))
        for sample in reversed(ring):
            ref = sample.mid
            if sample.ts <= target_ts:
                break
        return (cur / ref - 1.0) if ref > 1e-9 else 0.0

    def recent_mids(self, symbol: str, limit: int = 30) -> list[float]:
        ring = self._rings.get(symbol.upper())
        if not ring:
            return []
        if len(ring) <= limit:
            return [s.mid for s in ring]
        return [ring[i].mid for i in range(len(ring) - limit, len(ring))]

    def day_summary(self, symbol: str, fallback_px: float) -> dict[str, float]:
        st = self._day_stats.get(symbol.upper())
        if st is None:
            return {
                "open": fallback_px,
                "high": fallback_px,
                "low": fallback_px,
                "orb_high": fallback_px,
                "orb_low": fallback_px,
                "twap": fallback_px,
            }
        n = max(1.0, st["twap_n"])
        return {
            "open": st["open"],
            "high": st["high"],
            "low": st["low"],
            "orb_high": st["orb_high"],
            "orb_low": st["orb_low"],
            "twap": st["twap_sum"] / n,
        }


def compute_pulse_snapshot(
    symbol: str,
    quote: Quote,
    *,
    session_minute_bars: Sequence[Bar],
    prev_daily_close: float | None,
    tick_buf: TickRingBuffer,
    bench_intraday_ret: float,
    bench_vel_45s: float,
    now_ts: float,
    params: PulseParams | None = None,
    ml_shadow_bonus: float = 0.0,
) -> PulseSnapshot | None:
    """结合 1s 盘口速度环与当日 1m K 线微结构，生成零延迟短线交易信号与 0-100 动态量化评分。"""
    p = params or PulseParams()
    sym = str(symbol or "").strip().upper()
    mid = float(quote.mid)
    if not (math.isfinite(mid) and mid > 0.0):
        return None
    bid = float(quote.bid) if (math.isfinite(quote.bid) and quote.bid > 0) else mid
    ask = float(quote.ask) if (math.isfinite(quote.ask) and quote.ask > 0) else mid
    spread_bps = float(quote.spread_bps) if math.isfinite(quote.spread_bps) else 0.0

    t_day = tick_buf.day_summary(sym, mid)
    vel_15s = tick_buf.velocity(sym, 15.0, now_ts)
    vel_45s = tick_buf.velocity(sym, 45.0, now_ts)
    rel_vel_45s = vel_45s - bench_vel_45s

    valid_mbars = [b for b in session_minute_bars if b.close > 0 and b.high >= b.low > 0]
    if valid_mbars:
        s_open = float(valid_mbars[0].open) if valid_mbars[0].open > 0 else t_day["open"]
        s_high = max(max(float(b.high) for b in valid_mbars), t_day["high"], mid)
        s_low = min(min(float(b.low) for b in valid_mbars), t_day["low"], mid)
        orb_slice = valid_mbars[: min(15, len(valid_mbars))]
        orb_high = max(float(b.high) for b in orb_slice)
        orb_low = min(float(b.low) for b in orb_slice)
        if len(valid_mbars) >= 4:
            box_15m_high = max(float(b.high) for b in valid_mbars[-min(15, len(valid_mbars)) : -1])
        else:
            box_15m_high = orb_high

        typ = np.asarray([(b.high + b.low + b.close) / 3.0 for b in valid_mbars], dtype=np.float64)
        vol = np.asarray([max(1.0, float(b.volume)) for b in valid_mbars], dtype=np.float64)
        vwap = float(np.sum(typ * vol) / np.sum(vol))

        closes_seq = [float(b.close) for b in valid_mbars] + [mid]
        ema9 = _ema_last(closes_seq[-30:], 9)
        ema21 = _ema_last(closes_seq[-45:], 21)
        rsi6 = _wilder_rsi_last(closes_seq[-20:], 6)

        if len(valid_mbars) >= 3:
            trs = []
            prev_c = float(valid_mbars[0].close)
            for b in valid_mbars[1:]:
                tr = max(float(b.high) - float(b.low), abs(float(b.high) - prev_c), abs(float(b.low) - prev_c))
                trs.append(tr)
                prev_c = float(b.close)
            atr_1m = float(np.mean(trs[-14:]))
            atr_pct = float(np.clip(atr_1m / mid, 0.0018, 0.0120))
        else:
            atr_pct = 0.0035

        if len(valid_mbars) >= 5:
            avg_bar_vol = float(np.mean(vol[:-1])) if len(vol) > 1 else float(vol[-1])
            vol_ratio = float(vol[-1] / max(avg_bar_vol, 1.0))
        else:
            vol_ratio = 1.25
    else:
        # 盘初或分钟线尚未就绪：无缝使用 1s Tick 环状缓冲实时合成微观指标，绝不空白卡死
        s_open = float(prev_daily_close) if (prev_daily_close and prev_daily_close > 0) else t_day["open"]
        s_high = max(t_day["high"], mid)
        s_low = min(t_day["low"], mid)
        orb_high = t_day["orb_high"]
        orb_low = t_day["orb_low"]
        box_15m_high = orb_high
        vwap = t_day["twap"] if t_day["twap"] > 0 else mid
        tick_series = tick_buf.recent_mids(sym, 36) or [s_open, mid]
        ema9 = _ema_last(tick_series, 9)
        ema21 = _ema_last(tick_series, 21)
        rsi6 = _wilder_rsi_last(tick_series, 6)
        intraday_rng = max(0.0025, (s_high - s_low) / max(mid, 1e-6) * 0.35)
        atr_pct = float(np.clip(intraday_rng, 0.0025, 0.0090))
        vol_ratio = 1.25

    anchor_open = float(prev_daily_close) if (prev_daily_close and prev_daily_close > 0) else s_open
    intraday_ret = (mid / anchor_open - 1.0) if anchor_open > 1e-9 else 0.0
    rel_qqq = intraday_ret - bench_intraday_ret
    dist_vwap = (mid / vwap - 1.0) if vwap > 1e-9 else 0.0
    bounce_from_low = (mid / s_low - 1.0) if s_low > 1e-9 else 0.0
    pullback_from_high = (mid / s_high - 1.0) if s_high > 1e-9 else 0.0

    spread_ok = spread_bps <= p.max_spread_bps
    trend_up = ema9 >= ema21 * 0.9995
    entry_mode = "WATCH"

    # 基础实时连续量化分（随每一秒盘口、相对强弱、VWAP 偏离与秒级脉冲跳动）
    base_score = (
        46.0
        + float(np.clip(rel_qqq * 900.0, -16.0, 18.0))
        + float(np.clip(dist_vwap * 650.0, -10.0, 9.0))
        + float(np.clip(vel_45s * 1600.0, -8.0, 10.0))
    )
    score = float(np.clip(base_score, 8.0, 98.0))
    reason = (
        f"盯盘追踪 日内{intraday_ret:+.2%} (超额{rel_qqq:+.2%}) "
        f"VWAP偏离{dist_vwap:+.2%} 45s脉冲{vel_45s:+.2%} RSI6={rsi6:.0f}"
    )

    # 1) ORB_BREAKOUT：仅在新鲜突破带内触发（严禁全天 6 小时高位常亮追高），需均线多头+站稳VWAP+量价共振
    breakout_ref = box_15m_high if valid_mbars else orb_high
    in_fresh_breakout_band = (
        breakout_ref > 0.0
        and (breakout_ref * 0.9998 <= mid <= breakout_ref * 1.0085)
        and mid > s_open * 1.0020
    )
    if (
        spread_ok
        and in_fresh_breakout_band
        and trend_up
        and 0.0010 <= dist_vwap <= 0.0150
        and (dist_vwap <= 0.0100 or rsi6 <= 88.0)
        and rel_qqq >= 0.0025
        and vel_15s >= 0.0002
        and vel_45s >= 0.0008
        and rsi6 >= 50.0
        and vol_ratio >= 1.05
    ):
        entry_mode = "ORB_BREAKOUT"
        score = (
            71.0
            + float(np.clip(rel_qqq * 1100.0, 0.0, 14.0))
            + float(np.clip(vel_45s * 2200.0, 0.0, 9.0))
            + float(np.clip((vol_ratio - 1.0) * 6.0, 0.0, 5.0))
        )
        reason = (
            f"新鲜突破狙击：刚攻克箱体高点(${breakout_ref:.2f})且站稳VWAP(${vwap:.2f})，"
            f"跑赢QQQ {rel_qqq:+.2%}，45s脉冲{vel_45s:+.2%}"
        )

    # 2) ALPHA_SURGE：近 45s 相对大盘爆发显著独立抢筹脉冲（需均线多头且未严重乖离）
    elif (
        spread_ok
        and trend_up
        and 0.0005 <= dist_vwap <= 0.0140
        and (dist_vwap <= 0.0100 or rsi6 <= 88.0)
        and rel_vel_45s >= 0.0022
        and vel_15s >= 0.0005
        and rel_qqq >= 0.0040
    ):
        entry_mode = "ALPHA_SURGE"
        score = (
            70.5
            + float(np.clip(rel_vel_45s * 2400.0, 0.0, 14.0))
            + float(np.clip(rel_qqq * 900.0, 0.0, 11.0))
            + float(np.clip(vel_15s * 1800.0, 0.0, 4.0))
        )
        reason = (
            f"异动抢筹：秒级超额脉冲{rel_vel_45s:+.2%} (15s斜率{vel_15s:+.2%})，"
            f"相对QQQ超额{rel_qqq:+.2%}，站上VWAP(${vwap:.2f})"
        )

    # 3) VWAP_PULLBACK：日内明确强势股缩量回踩 VWAP 黄金承接带后双周期买盘同步翻正起涨
    elif (
        spread_ok
        and intraday_ret >= 0.0040
        and rel_qqq >= 0.0035
        and ema9 > ema21
        and -0.0015 <= dist_vwap <= 0.0030
        and vel_15s >= 0.0003
        and vel_45s >= 0.0004
        and 42.0 <= rsi6 <= 70.0
    ):
        entry_mode = "VWAP_PULLBACK"
        score = (
            70.5
            + float(np.clip(rel_qqq * 1000.0, 0.0, 14.0))
            + float(np.clip((0.0030 - abs(dist_vwap)) * 1800.0, 0.0, 7.0))
            + float(np.clip(vel_15s * 2200.0, 0.0, 7.0))
        )
        reason = (
            f"回踩起涨：强势股(超额{rel_qqq:+.2%})回踩VWAP(${vwap:.2f})承接确认，"
            f"15s买盘抬升{vel_15s:+.2%}，RSI6={rsi6:.0f}"
        )

    # 4) MICRO_REVERSAL：严禁在 VWAP 上方误报超跌！必须真正在 VWAP 下方超卖后自低点右侧 V 反确认
    elif (
        spread_ok
        and dist_vwap <= -max(0.0050, min(0.0080, 1.5 * atr_pct))
        and 0.0030 <= bounce_from_low <= 0.0120
        and vel_15s >= 0.0005
        and (vel_45s >= -0.0010 or bounce_from_low >= 0.0050)
        and rsi6 <= 55.0
    ):
        entry_mode = "MICRO_REVERSAL"
        score = (
            70.5
            + float(np.clip(abs(dist_vwap) * 850.0, 0.0, 12.0))
            + float(np.clip(bounce_from_low * 1400.0, 0.0, 10.0))
            + float(np.clip((45.0 - rsi6) * 0.25, 0.0, 6.0))
        )
        reason = (
            f"超跌脉冲：偏离VWAP {dist_vwap:+.2%}后自低点(${s_low:.2f})右侧V反{bounce_from_low:+.2%}，"
            f"15s脉冲{vel_15s:+.2%}"
        )

    score = float(np.clip(score, 5.0, 99.0))
    return PulseSnapshot(
        symbol=sym,
        price=round(mid, 4),
        bid=round(bid, 4),
        ask=round(ask, 4),
        spread_bps=round(spread_bps, 2),
        vwap=round(vwap, 4),
        orb_high=round(orb_high, 4),
        orb_low=round(orb_low, 4),
        session_open=round(s_open, 4),
        session_high=round(s_high, 4),
        session_low=round(s_low, 4),
        intraday_ret=round(intraday_ret, 5),
        rel_strength_qqq=round(rel_qqq, 5),
        vel_15s=round(vel_15s, 5),
        vel_45s=round(vel_45s, 5),
        rel_vel_45s=round(rel_vel_45s, 5),
        rsi6=round(rsi6, 2),
        ema9=round(ema9, 4),
        ema21=round(ema21, 4),
        atr_pct=round(atr_pct, 5),
        dist_vwap=round(dist_vwap, 5),
        entry_mode=entry_mode,
        score=round(score, 1),
        reason=reason,
    )


def evaluate_pulse_exit(
    *,
    symbol: str,
    entry_price: float,
    high_water_mark: float,
    bid_price: float,
    held_minutes: float,
    snap: PulseSnapshot | None,
    ai_light: str,
    now_et: datetime,
    top_outside_score: float = 0.0,
    top_outside_symbol: str = "",
    params: PulseParams | None = None,
) -> PulseExitDecision:
    """每秒基于实时 Bid 价评估五重短线果断平仓条件（该抛就抛，绝不拖泥带水）。"""
    p = params or PulseParams()
    entry = max(1e-6, float(entry_price))
    hwm = max(entry, float(high_water_mark), float(bid_price))
    bid = float(bid_price) if (math.isfinite(bid_price) and bid_price > 0) else entry
    atr_pct = snap.atr_pct if snap is not None else 0.0035

    stop_dist_pct = float(np.clip(p.hard_stop_atr_mult * atr_pct, p.hard_stop_min_pct, p.hard_stop_max_pct))
    hard_stop_px = round(entry * (1.0 - stop_dist_pct), 4)

    peak_gain = hwm / entry - 1.0
    cur_gain = bid / entry - 1.0

    # 保本棘轮：最高浮盈曾达 +0.50%，硬止损直接上移至成本 +0.08%
    breakeven_armed = peak_gain >= p.breakeven_activate_pct
    if breakeven_armed:
        hard_stop_px = max(hard_stop_px, round(entry * (1.0 + p.breakeven_lock_pct), 4))

    # 双阶秒级吊灯移动止盈线
    trail_px: float | None = None
    if peak_gain >= p.trail_tight_activate_pct:
        trail_px = round(hwm * (1.0 - p.trail_tight_retrace_pct), 4)
    elif peak_gain >= p.trail_activate_pct:
        retrace = float(np.clip(p.trail_atr_mult * atr_pct, p.trail_retrace_min_pct, p.trail_retrace_max_pct))
        trail_px = round(hwm * (1.0 - retrace), 4)

    # 0) 尾盘日内强制清仓（15:55 ET）
    flatten_dt = effective_flatten_time(now_et.date(), p.flatten_at_et)
    if flatten_dt is not None and now_et >= flatten_dt:
        return PulseExitDecision(
            True,
            "EOD_FLATTEN",
            f"尾盘日内平仓 ({flatten_dt.strftime('%H:%M')} ET)：短线落袋不隔夜 (盈亏 {cur_gain:+.2%})",
            hard_stop_px,
            trail_px,
            stopped_out=False,
        )

    # 1) 触发秒级紧硬止损或保本止损
    if bid <= hard_stop_px:
        if breakeven_armed and hard_stop_px > entry:
            return PulseExitDecision(
                True,
                "BREAKEVEN_LOCK",
                f"保本护盾触发：最高浮盈 {peak_gain:+.2%} 后回落至保本线 ${hard_stop_px:.2f}，果断平仓锁本",
                hard_stop_px,
                trail_px,
                stopped_out=False,
            )
        return PulseExitDecision(
            True,
            "PULSE_HARD_STOP",
            f"秒级硬止损砍仓：Bid ${bid:.2f} ≤ 止损线 ${hard_stop_px:.2f} ({cur_gain:+.2%})，严控回撤",
            hard_stop_px,
            trail_px,
            stopped_out=True,
        )

    # 2) 触发高水位秒级移动止盈
    if trail_px is not None and bid <= trail_px:
        return PulseExitDecision(
            True,
            "PULSE_TRAILING_TP",
            f"秒级移动止盈落袋：冲高 ${hwm:.2f}({peak_gain:+.2%}) 后回撤触及止盈线 ${trail_px:.2f}，锁利 {cur_gain:+.2%}",
            hard_stop_px,
            trail_px,
            stopped_out=False,
        )

    # 3) AI 突发红灯暴雷立即保护性撤离
    if ai_light == "red":
        return PulseExitDecision(
            True,
            "AI_RED_ESCAPE",
            f"AI 突发红灯预警：立即保护性清仓 {symbol} ({cur_gain:+.2%})",
            hard_stop_px,
            trail_px,
            stopped_out=False,
        )

    # 4) 盘口微观动能衰竭 / 有效跌破当日 VWAP 快抛（至少持仓满 min_hold_minutes_soft_exit 防微噪秒洗）
    if snap is not None and held_minutes >= p.min_hold_minutes_soft_exit:
        if cur_gain >= 0.0055 and snap.rsi6 >= 85.0 and snap.vel_15s <= -0.0006:
            return PulseExitDecision(
                True,
                "PULSE_EXHAUSTION_TP",
                f"短线冲高衰竭止盈：RSI6={snap.rsi6:.0f} 且秒级卖压涌现({snap.vel_15s:+.2%})，主动逃顶 {cur_gain:+.2%}",
                hard_stop_px,
                trail_px,
                stopped_out=False,
            )
        if snap.dist_vwap <= -0.0030 and snap.vel_45s <= -0.0012 and snap.entry_mode != "MICRO_REVERSAL":
            return PulseExitDecision(
                True,
                "VWAP_BREAKDOWN_EXIT",
                f"跌破VWAP(${snap.vwap:.2f})且45s买盘溃退({snap.vel_45s:+.2%})，短线果断止损/换防 ({cur_gain:+.2%})",
                hard_stop_px,
                trail_px,
                stopped_out=cur_gain < 0,
            )

    # 5) 时间效率换马：持仓超时死水横盘且池内出现显著更强新脉冲龙头（需显著分差防频繁倒腾）
    my_score = snap.score if snap is not None else 45.0
    if (
        held_minutes >= p.stagnant_minutes
        and abs(cur_gain) <= p.stagnant_band_pct
        and top_outside_score >= max(76.0, my_score + p.rotate_score_gap)
    ):
        return PulseExitDecision(
            True,
            "TIME_DECAY_ROTATE",
            f"时间效率换马：持仓 {held_minutes:.0f}m 横盘滞涨({cur_gain:+.2%})，切换新脉冲龙头 {top_outside_symbol}({top_outside_score:.0f}分)",
            hard_stop_px,
            trail_px,
            stopped_out=False,
        )

    return PulseExitDecision(
        False,
        "HOLD",
        "",
        hard_stop_px,
        trail_px,
        stopped_out=False,
    )
