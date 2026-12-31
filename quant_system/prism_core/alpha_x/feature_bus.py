"""PrismCore Alpha-X 多周期零未来特征总线（15m / 1h / 4h 收盘 K 线 + L2 盘口失衡 + 波动率挤压 + KER 趋势效率）。"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from quant_system.data.bars import Bar
from quant_system.venues.perps.base import OmniExchangeAdapter


@dataclass(frozen=True)
class MultiTimeframeFeatures:
    """单标的严格零未来多周期微观结构与波动率特征向量。"""

    symbol: str
    venue_id: str
    mark_price: float
    min_notional_usd: float
    # 趋势与体制效率
    trend_4h_bias: float  # [-1.0, +1.0], >0 多头排列, <0 空头排列
    trend_1h_bias: float
    ker_15m: float  # Kaufman Efficiency Ratio [0..1], <0.22 为无序震荡市
    # 波动率与挤压突破
    atr_15m_pct: float
    atr_1h_pct: float
    squeeze_ratio: float  # BB_width / KC_width, <0.85 为波动率极度压缩
    breakout_z_15m: float  # 收盘价相对近 20 根 15m 通道突破幅度 (ATR 倍数)
    # 短期超买超卖与插针
    rsi6_15m: float
    wick_lower_atr: float  # 最新收盘 15m 下影线 / ATR (捕捉多头清算插针)
    wick_upper_atr: float  # 最新收盘 15m 上影线 / ATR (捕捉空头清算插针)
    # 衍生品微观结构
    funding_rate_pct: float
    annualized_funding_pct: float
    oi_change_pct: float
    taker_cvd_ratio: float
    l2_imbalance: float  # [-1.0, +1.0]
    l2_spread_bps: float
    volume_24h_usd: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _ema(values: Sequence[float], span: int) -> float:
    if not values:
        return 0.0
    k = 2.0 / (max(1, span) + 1.0)
    val = float(values[0])
    for x in values[1:]:
        val = float(x) * k + val * (1.0 - k)
    return val


def _atr_pct(bars: Sequence[Bar], period: int = 14) -> float:
    if len(bars) < 3:
        return 1.0
    use = bars[-max(3, period + 1) :]
    trs: list[float] = []
    for i in range(1, len(use)):
        b = use[i]
        pc = use[i - 1].close
        tr = max(b.high - b.low, abs(b.high - pc), abs(b.low - pc))
        trs.append(tr)
    last_c = use[-1].close
    if not trs or last_c <= 1e-12:
        return 1.0
    return max(0.15, min(12.0, (sum(trs) / len(trs)) / last_c * 100.0))


def _rsi(closes: Sequence[float], period: int = 6) -> float:
    if len(closes) < period + 1:
        return 50.0
    gains: list[float] = []
    losses: list[float] = []
    for i in range(len(closes) - period, len(closes)):
        d = closes[i] - closes[i - 1]
        gains.append(max(0.0, d))
        losses.append(max(0.0, -d))
    ag = sum(gains) / period
    al = sum(losses) / period
    if al <= 1e-12:
        return 85.0 if ag > 0 else 50.0
    rs = ag / al
    return 100.0 - (100.0 / (1.0 + rs))


def _kaufman_er(closes: Sequence[float], window: int = 16) -> float:
    """考夫曼效率比 (KER = 净位移 / 总路径长度)，用于硬过滤震荡锯齿市。"""
    if len(closes) < window + 1:
        return 0.35
    seg = closes[-(window + 1) :]
    net = abs(seg[-1] - seg[0])
    path = sum(abs(seg[i] - seg[i - 1]) for i in range(1, len(seg)))
    if path <= 1e-12:
        return 0.0
    return max(0.0, min(1.0, net / path))


def _trend_bias(bars: Sequence[Bar]) -> float:
    closes = [b.close for b in bars]
    if len(closes) < 25:
        return 0.0
    e9 = _ema(closes[-30:], 9)
    e21 = _ema(closes[-45:], 21)
    e50 = _ema(closes[-60:], 50) if len(closes) >= 50 else e21
    last_c = closes[-1]
    if last_c <= 1e-12:
        return 0.0
    slope = ((e9 - e21) / last_c) * 45.0 + ((e21 - e50) / last_c) * 25.0
    return max(-1.0, min(1.0, slope))


def extract_features_from_bars(
    *,
    symbol: str,
    venue_id: str,
    bars_15m: Sequence[Bar],
    bars_1h: Sequence[Bar],
    bars_4h: Sequence[Bar],
    mark_price: float,
    min_notional_usd: float = 5.0,
    funding_rate_pct: float = 0.0,
    annualized_funding_pct: float = 0.0,
    oi_change_pct: float = 0.0,
    taker_cvd_ratio: float = 1.0,
    l2_imbalance: float = 0.0,
    l2_spread_bps: float = 1.5,
    volume_24h_usd: float = 0.0,
) -> MultiTimeframeFeatures:
    """纯函数特征抽取（可 100% 确定性回放与单元测试，零未来函数）。"""
    c15 = [b.close for b in bars_15m]
    atr15_pct = _atr_pct(bars_15m, 14)
    atr1h_pct = _atr_pct(bars_1h, 14)
    ker15 = _kaufman_er(c15, 16)
    rsi6 = _rsi(c15, 6)
    t4h = _trend_bias(bars_4h if len(bars_4h) >= 25 else bars_1h)
    t1h = _trend_bias(bars_1h)

    # 波动率挤压 (BB 20 宽度 vs Keltner 1.5*ATR 宽度) 与 20 根通道突破 Z
    squeeze_ratio = 1.0
    breakout_z = 0.0
    wick_low_atr = 0.0
    wick_high_atr = 0.0

    if len(bars_15m) >= 22:
        win20 = c15[-21:-1]  # 严格用前 20 根已收盘通道，与最新收盘柱比较
        mean20 = sum(win20) / len(win20)
        std20 = math.sqrt(sum((x - mean20) ** 2 for x in win20) / len(win20))
        atr_abs = max(1e-9, (atr15_pct / 100.0) * c15[-1])
        bb_half = 2.0 * std20
        kc_half = 1.5 * atr_abs
        squeeze_ratio = (bb_half / kc_half) if kc_half > 1e-12 else 1.0

        prev_hi = max(b.high for b in bars_15m[-21:-1])
        prev_lo = min(b.low for b in bars_15m[-21:-1])
        last_b = bars_15m[-1]
        if last_b.close > prev_hi:
            breakout_z = (last_b.close - prev_hi) / atr_abs
        elif last_b.close < prev_lo:
            breakout_z = -((prev_lo - last_b.close) / atr_abs)
        else:
            breakout_z = (last_b.close - mean20) / (2.0 * atr_abs)

        body_lo = min(last_b.open, last_b.close)
        body_hi = max(last_b.open, last_b.close)
        wick_low_atr = max(0.0, (body_lo - last_b.low) / atr_abs)
        wick_high_atr = max(0.0, (last_b.high - body_hi) / atr_abs)

    eff_mark = float(mark_price) if mark_price > 0 else (c15[-1] if c15 else 0.0)
    return MultiTimeframeFeatures(
        symbol=symbol.upper(),
        venue_id=venue_id.lower(),
        mark_price=round(eff_mark, 6 if eff_mark < 10 else 4),
        min_notional_usd=float(min_notional_usd),
        trend_4h_bias=round(t4h, 3),
        trend_1h_bias=round(t1h, 3),
        ker_15m=round(ker15, 3),
        atr_15m_pct=round(atr15_pct, 3),
        atr_1h_pct=round(atr1h_pct, 3),
        squeeze_ratio=round(squeeze_ratio, 3),
        breakout_z_15m=round(breakout_z, 3),
        rsi6_15m=round(rsi6, 1),
        wick_lower_atr=round(wick_low_atr, 2),
        wick_upper_atr=round(wick_high_atr, 2),
        funding_rate_pct=round(float(funding_rate_pct), 4),
        annualized_funding_pct=round(float(annualized_funding_pct), 2),
        oi_change_pct=round(float(oi_change_pct), 2),
        taker_cvd_ratio=round(float(taker_cvd_ratio), 3),
        l2_imbalance=round(float(l2_imbalance), 3),
        l2_spread_bps=round(float(l2_spread_bps), 2),
        volume_24h_usd=round(float(volume_24h_usd), 0),
    )


def fetch_symbol_features(
    adapter: OmniExchangeAdapter,
    symbol: str,
    *,
    prem_cache: dict[str, dict[str, Any]] | None = None,
    tik_cache: dict[str, dict[str, Any]] | None = None,
    meta_cache: dict[str, dict[str, Any]] | None = None,
    as_of: datetime | None = None,
) -> MultiTimeframeFeatures:
    """通过统一多所协议拉取单标的完整多周期特征。"""
    sym = symbol.upper()
    prem = (prem_cache or {}).get(sym) or adapter.premium_index(sym).get(sym) or {}
    tik = (tik_cache or {}).get(sym) or adapter.ticker_24hr(sym).get(sym) or {}
    meta = (meta_cache or {}).get(sym) or {}

    b15 = adapter.klines(sym, interval="15m", limit=64, closed_only=True)
    b1h = adapter.klines(sym, interval="1h", limit=64, closed_only=True)
    b4h = adapter.klines(sym, interval="4h", limit=48, closed_only=True)
    oi = adapter.open_interest_change(sym, period="15m", limit=8)
    taker = adapter.taker_long_short_ratio(sym, period="15m", limit=4)
    l2 = adapter.orderbook_imbalance(sym, depth=20)

    received = getattr(adapter, "observed_at", None) or datetime.now(timezone.utc)
    cutoff = as_of or datetime.now(timezone.utc)
    if received > cutoff or any(
        row.get("observed_at_ms", 0) > cutoff.timestamp() * 1000 for row in (prem, tik, oi, taker)
    ):
        raise ValueError("即时行情在决策时点尚不可用")
    b15 = [bar for bar in b15 if bar.timestamp + timedelta(minutes=15) <= cutoff]
    b1h = [bar for bar in b1h if bar.timestamp + timedelta(hours=1) <= cutoff]
    b4h = [bar for bar in b4h if bar.timestamp + timedelta(hours=4) <= cutoff]
    mark = float(prem.get("mark_price") or tik.get("last_price") or (b15[-1].close if b15 else 0.0))
    return extract_features_from_bars(
        symbol=sym,
        venue_id=adapter.profile.venue_id,
        bars_15m=b15,
        bars_1h=b1h,
        bars_4h=b4h,
        mark_price=mark,
        min_notional_usd=float(meta.get("min_notional") or adapter.profile.default_min_notional_usd),
        funding_rate_pct=float(prem.get("last_funding_pct") or 0.0),
        annualized_funding_pct=float(prem.get("annualized_funding_pct") or 0.0),
        oi_change_pct=float(oi.get("oi_change_pct") or 0.0),
        taker_cvd_ratio=float(taker.get("window_ratio") or 1.0),
        l2_imbalance=l2.imbalance_ratio,
        l2_spread_bps=l2.spread_bps,
        volume_24h_usd=float(tik.get("quote_volume_usd") or 0.0),
    )
