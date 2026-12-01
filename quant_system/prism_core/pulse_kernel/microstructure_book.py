"""PrismPulse-Crypto 微结构盘口动力学、VPIN 知情流毒性与 Hawkes 清算级联防御内核。"""

from __future__ import annotations

import math
from collections import deque
from dataclasses import asdict, dataclass
from typing import Any


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class OrderBookTopSnapshot:
    """L1/L2 最优买卖盘口快照。"""

    symbol: str
    timestamp_ms: int
    bid_px: float
    bid_sz: float
    ask_px: float
    ask_sz: float
    mark_px: float = 0.0

    @property
    def mid_px(self) -> float:
        if self.bid_px > 0.0 and self.ask_px > 0.0:
            return 0.5 * (self.bid_px + self.ask_px)
        if self.mark_px > 0.0:
            return self.mark_px
        return max(self.bid_px, self.ask_px, 0.0)

    @property
    def effective_mark_px(self) -> float:
        return self.mark_px if self.mark_px > 0.0 else self.mid_px

    @property
    def spread_bps(self) -> float:
        mid = self.mid_px
        if mid <= 0.0 or self.ask_px <= 0.0 or self.bid_px <= 0.0:
            return 0.0
        return max(0.0, (self.ask_px - self.bid_px) / mid * 10_000.0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OFISample:
    """单步 Cont-Kukanov-Stoikov (2014) 订单流失衡输出。"""

    ofi: float
    ofi_zscore: float
    delta_bid: float
    delta_ask: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class ContKukanovStoikovOFI:
    """Cont-Kukanov-Stoikov (2014) 最优报价队列订单流失衡计算器。"""

    def __init__(self, window: int = 30) -> None:
        if window < 2:
            raise ValueError("window 必须 >= 2")
        self.window = int(window)
        self._prev: OrderBookTopSnapshot | None = None
        self._history: deque[float] = deque(maxlen=self.window)
        self._last_sample = OFISample(ofi=0.0, ofi_zscore=0.0, delta_bid=0.0, delta_ask=0.0)

    @property
    def last_sample(self) -> OFISample:
        return self._last_sample

    def reset(self) -> None:
        self._prev = None
        self._history.clear()
        self._last_sample = OFISample(ofi=0.0, ofi_zscore=0.0, delta_bid=0.0, delta_ask=0.0)

    def update(self, snapshot: OrderBookTopSnapshot) -> OFISample:
        """输入新盘口快照，返回当前帧增量 e_t 及滚动窗口 Z-Score。"""
        if self._prev is None:
            self._prev = snapshot
            self._last_sample = OFISample(ofi=0.0, ofi_zscore=0.0, delta_bid=0.0, delta_ask=0.0)
            return self._last_sample

        prev = self._prev
        # 买一变化贡献 ΔW_t
        if snapshot.bid_px > prev.bid_px:
            delta_bid = float(snapshot.bid_sz)
        elif snapshot.bid_px < prev.bid_px:
            delta_bid = -float(prev.bid_sz)
        else:
            delta_bid = float(snapshot.bid_sz) - float(prev.bid_sz)

        # 卖一变化贡献 ΔV_t
        if snapshot.ask_px > prev.ask_px:
            delta_ask = -float(prev.ask_sz)
        elif snapshot.ask_px < prev.ask_px:
            delta_ask = float(snapshot.ask_sz)
        else:
            delta_ask = float(snapshot.ask_sz) - float(prev.ask_sz)

        e_t = delta_bid - delta_ask
        self._prev = snapshot
        self._history.append(e_t)

        zscore = self._compute_zscore(e_t)
        self._last_sample = OFISample(
            ofi=e_t,
            ofi_zscore=zscore,
            delta_bid=delta_bid,
            delta_ask=delta_ask,
        )
        return self._last_sample

    def _compute_zscore(self, current_ofi: float) -> float:
        n = len(self._history)
        if n < 2:
            return 0.0
        mean = sum(self._history) / n
        var = sum((x - mean) ** 2 for x in self._history) / n
        std = math.sqrt(max(0.0, var))
        if std <= 1e-12:
            return 0.0
        return (current_ofi - mean) / std


class RollingVPINTracker:
    """基于等成交额容量桶 (Volume Bucket) 的滚动 VPIN 知情交易毒性追踪器。"""

    def __init__(
        self,
        bucket_notional_usd: float = 50_000.0,
        num_buckets: int = 20,
    ) -> None:
        if bucket_notional_usd <= 0.0:
            raise ValueError("bucket_notional_usd 必须 > 0")
        if num_buckets < 1:
            raise ValueError("num_buckets 必须 >= 1")
        self.bucket_notional_usd = float(bucket_notional_usd)
        self.num_buckets = int(num_buckets)
        self._cur_buy_usd: float = 0.0
        self._cur_sell_usd: float = 0.0
        self._completed_imbalances: deque[float] = deque(maxlen=self.num_buckets)
        self._completed_signed: deque[float] = deque(maxlen=self.num_buckets)

    @property
    def completed_bucket_count(self) -> int:
        return len(self._completed_imbalances)

    @property
    def vpin_toxicity(self) -> float:
        """返回归一化 VPIN 知情流毒性指标，严格位于 [0.0, 1.0]。"""
        if self._completed_imbalances:
            raw = sum(self._completed_imbalances) / len(self._completed_imbalances)
            return _clamp(raw, 0.0, 1.0)
        partial_imbalance = abs(self._cur_buy_usd - self._cur_sell_usd) / self.bucket_notional_usd
        return _clamp(partial_imbalance, 0.0, 1.0)

    @property
    def signed_imbalance(self) -> float:
        """带方向的净主动买卖失衡比例 [-1.0, +1.0]，正值代表买方扫单主导。"""
        if self._completed_signed:
            raw = sum(self._completed_signed) / len(self._completed_signed)
            return _clamp(raw, -1.0, 1.0)
        partial = (self._cur_buy_usd - self._cur_sell_usd) / self.bucket_notional_usd
        return _clamp(partial, -1.0, 1.0)

    def reset(self) -> None:
        self._cur_buy_usd = 0.0
        self._cur_sell_usd = 0.0
        self._completed_imbalances.clear()
        self._completed_signed.clear()

    def on_trade(
        self,
        price: float,
        size: float,
        *,
        is_buyer_maker: bool | None = None,
        side: str | None = None,
    ) -> float:
        """注入一笔逐笔成交，按等成交额容量桶切片并更新滚动 VPIN。"""
        notional_usd = max(0.0, float(price) * float(size))
        if notional_usd <= 0.0:
            return self.vpin_toxicity

        is_aggressive_buy = self._resolve_aggressive_buy(is_buyer_maker=is_buyer_maker, side=side)
        remaining = notional_usd

        while remaining > 1e-12:
            filled_in_bucket = self._cur_buy_usd + self._cur_sell_usd
            cap_left = max(0.0, self.bucket_notional_usd - filled_in_bucket)
            take = min(remaining, cap_left)
            if is_aggressive_buy:
                self._cur_buy_usd += take
            else:
                self._cur_sell_usd += take
            remaining -= take

            if self._cur_buy_usd + self._cur_sell_usd >= self.bucket_notional_usd - 1e-9:
                bucket_abs_ratio = (
                    abs(self._cur_buy_usd - self._cur_sell_usd) / self.bucket_notional_usd
                )
                bucket_signed_ratio = (
                    self._cur_buy_usd - self._cur_sell_usd
                ) / self.bucket_notional_usd
                self._completed_imbalances.append(_clamp(bucket_abs_ratio, 0.0, 1.0))
                self._completed_signed.append(_clamp(bucket_signed_ratio, -1.0, 1.0))
                self._cur_buy_usd = 0.0
                self._cur_sell_usd = 0.0

        return self.vpin_toxicity

    @staticmethod
    def _resolve_aggressive_buy(
        *,
        is_buyer_maker: bool | None,
        side: str | None,
    ) -> bool:
        if side is not None:
            norm = side.strip().upper()
            if norm in {"BUY", "B", "BID", "ASK_TAKER", "TAKER_BUY"}:
                return True
            if norm in {"SELL", "S", "ASK", "BID_TAKER", "TAKER_SELL"}:
                return False
            raise ValueError(f"未知的成交方向 side={side!r}")
        if is_buyer_maker is not None:
            # 买方是 Maker 说明卖方是主动 Taker
            return not bool(is_buyer_maker)
        raise ValueError("必须提供 is_buyer_maker 或 side 之一")


class HawkesCascadeEstimator:
    """自激 Hawkes 点过程强度递推器，用于捕捉连环清算与扫单级联。"""

    def __init__(
        self,
        *,
        mu: float = 0.25,
        alpha: float = 0.65,
        beta: float = 1.50,
    ) -> None:
        if mu <= 0.0:
            raise ValueError("基线强度 mu 必须 > 0")
        if alpha < 0.0:
            raise ValueError("自激系数 alpha 必须 >= 0")
        if beta <= 0.0:
            raise ValueError("衰减率 beta 必须 > 0")
        self.mu = float(mu)
        self.alpha = float(alpha)
        self.beta = float(beta)
        self._intensity: float = self.mu
        self._last_timestamp_ms: int | None = None

    @property
    def intensity(self) -> float:
        return self._intensity

    def reset(self) -> None:
        self._intensity = self.mu
        self._last_timestamp_ms = None

    def decay_to(self, timestamp_ms: int) -> float:
        """无新冲击到达时，将强度衰减到指定时间戳。"""
        return self.update(timestamp_ms=timestamp_ms, shock_weight=0.0)

    def update(self, timestamp_ms: int, shock_weight: float = 1.0) -> float:
        """递推更新自激强度: lambda_t = mu + (lambda_prev - mu) * exp(-beta * dt_sec) + alpha * shock_weight。"""
        ts = int(timestamp_ms)
        if self._last_timestamp_ms is None:
            dt_sec = 0.0
        else:
            dt_sec = max(0.0, (ts - self._last_timestamp_ms) / 1000.0)
            # 若遇乱序旧时间戳，保持单调时钟推进而不倒退
            ts = max(ts, self._last_timestamp_ms)

        decayed = self.mu + (self._intensity - self.mu) * math.exp(-self.beta * dt_sec)
        lambda_t = decayed + self.alpha * max(0.0, float(shock_weight))
        self._intensity = max(self.mu, lambda_t)
        self._last_timestamp_ms = ts
        return self._intensity


@dataclass(frozen=True)
class MicrostructureDiagnostics:
    """微结构物理引擎聚合诊断结果与风控护盾建议。"""

    symbol: str
    ofi_zscore: float
    vpin_toxicity: float
    hawkes_intensity: float
    spread_bps: float
    shield_active: bool
    recommended_maker_offset_bps: float
    regime_hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _SymbolMicrostructureState:
    """单标的微结构组件隔离状态。"""

    def __init__(
        self,
        *,
        ofi_window: int,
        vpin_bucket_notional_usd: float,
        vpin_num_buckets: int,
        hawkes_mu: float,
        hawkes_alpha: float,
        hawkes_beta: float,
    ) -> None:
        self.ofi = ContKukanovStoikovOFI(window=ofi_window)
        self.vpin = RollingVPINTracker(
            bucket_notional_usd=vpin_bucket_notional_usd,
            num_buckets=vpin_num_buckets,
        )
        self.hawkes = HawkesCascadeEstimator(
            mu=hawkes_mu,
            alpha=hawkes_alpha,
            beta=hawkes_beta,
        )
        self.last_snapshot: OrderBookTopSnapshot | None = None
        self.last_timestamp_ms: int = 0


class MicrostructureReflexShield:
    """L2 订单流失衡、VPIN 毒性与 Hawkes 级联三合一逆向选择防御护盾。"""

    def __init__(
        self,
        *,
        ofi_window: int = 30,
        vpin_bucket_notional_usd: float = 50_000.0,
        vpin_num_buckets: int = 20,
        hawkes_mu: float = 0.25,
        hawkes_alpha: float = 0.65,
        hawkes_beta: float = 1.50,
        vpin_threshold: float = 0.72,
        hawkes_threshold: float = 2.50,
        spread_threshold_bps: float = 15.0,
        base_maker_offset_bps: float = 1.5,
        max_maker_offset_bps: float = 25.0,
    ) -> None:
        self.ofi_window = int(ofi_window)
        self.vpin_bucket_notional_usd = float(vpin_bucket_notional_usd)
        self.vpin_num_buckets = int(vpin_num_buckets)
        self.hawkes_mu = float(hawkes_mu)
        self.hawkes_alpha = float(hawkes_alpha)
        self.hawkes_beta = float(hawkes_beta)
        self.vpin_threshold = float(vpin_threshold)
        self.hawkes_threshold = float(hawkes_threshold)
        self.spread_threshold_bps = float(spread_threshold_bps)
        self.base_maker_offset_bps = float(base_maker_offset_bps)
        self.max_maker_offset_bps = float(max_maker_offset_bps)
        self._states: dict[str, _SymbolMicrostructureState] = {}

    def _get_state(self, symbol: str) -> _SymbolMicrostructureState:
        key = symbol.strip().upper()
        if key not in self._states:
            self._states[key] = _SymbolMicrostructureState(
                ofi_window=self.ofi_window,
                vpin_bucket_notional_usd=self.vpin_bucket_notional_usd,
                vpin_num_buckets=self.vpin_num_buckets,
                hawkes_mu=self.hawkes_mu,
                hawkes_alpha=self.hawkes_alpha,
                hawkes_beta=self.hawkes_beta,
            )
        return self._states[key]

    def on_book_snapshot(self, snapshot: OrderBookTopSnapshot) -> MicrostructureDiagnostics:
        """接入新 L2 盘口快照，更新 CKS OFI 与点差状态并返回综合诊断。"""
        state = self._get_state(snapshot.symbol)
        prev_spread = state.last_snapshot.spread_bps if state.last_snapshot is not None else 0.0
        state.ofi.update(snapshot)
        state.last_snapshot = snapshot
        state.last_timestamp_ms = max(state.last_timestamp_ms, int(snapshot.timestamp_ms))

        # 若点差突然显著跳宽或盘口单边价位跳变，给 Hawkes 注入温和流动性撤单冲击
        cur_spread = snapshot.spread_bps
        if cur_spread >= self.spread_threshold_bps and cur_spread > prev_spread * 1.25:
            shock = _clamp(cur_spread / max(1.0, self.spread_threshold_bps), 0.25, 2.0)
            state.hawkes.update(snapshot.timestamp_ms, shock_weight=shock)
        else:
            state.hawkes.decay_to(snapshot.timestamp_ms)

        return self.evaluate(snapshot.symbol)

    def on_trade(
        self,
        symbol: str,
        timestamp_ms: int,
        price: float,
        size: float,
        *,
        is_buyer_maker: bool | None = None,
        side: str | None = None,
        shock_weight: float | None = None,
    ) -> MicrostructureDiagnostics:
        """接入逐笔成交事件，同步推进 VPIN 容量桶与 Hawkes 级联强度。"""
        state = self._get_state(symbol)
        state.vpin.on_trade(price, size, is_buyer_maker=is_buyer_maker, side=side)

        notional_usd = max(0.0, float(price) * float(size))
        if shock_weight is None:
            # 将单笔成交相对整桶容量的比例映射为自激冲击权重，避免常规均衡小单误触发级联告警
            ref_unit = max(1.0, self.vpin_bucket_notional_usd)
            eff_shock = _clamp(notional_usd / ref_unit, 0.05, 3.0) if notional_usd > 0.0 else 0.0
        else:
            eff_shock = max(0.0, float(shock_weight))

        state.hawkes.update(timestamp_ms, shock_weight=eff_shock)
        state.last_timestamp_ms = max(state.last_timestamp_ms, int(timestamp_ms))
        return self.evaluate(symbol)

    def evaluate(self, symbol: str, timestamp_ms: int | None = None) -> MicrostructureDiagnostics:
        """汇总当前标的状态并输出护盾判定与 Maker 安全退让 bps。"""
        norm_symbol = symbol.strip().upper()
        state = self._get_state(norm_symbol)
        if timestamp_ms is not None and timestamp_ms > state.last_timestamp_ms:
            state.hawkes.decay_to(timestamp_ms)
            state.last_timestamp_ms = int(timestamp_ms)

        ofi_z = state.ofi.last_sample.ofi_zscore
        vpin = state.vpin.vpin_toxicity
        hawkes = state.hawkes.intensity
        spread_bps = state.last_snapshot.spread_bps if state.last_snapshot is not None else 0.0

        vpin_breach = vpin >= self.vpin_threshold
        hawkes_breach = hawkes >= self.hawkes_threshold
        spread_breach = spread_bps >= self.spread_threshold_bps
        shield_active = vpin_breach or hawkes_breach or spread_breach

        maker_offset_bps = self._compute_maker_offset(
            ofi_z=ofi_z,
            vpin=vpin,
            hawkes=hawkes,
            spread_bps=spread_bps,
            shield_active=shield_active,
        )
        regime_hint = self._classify_regime(
            ofi_z=ofi_z,
            vpin_breach=vpin_breach,
            hawkes_breach=hawkes_breach,
            spread_breach=spread_breach,
        )

        return MicrostructureDiagnostics(
            symbol=norm_symbol,
            ofi_zscore=round(ofi_z, 6),
            vpin_toxicity=round(vpin, 6),
            hawkes_intensity=round(hawkes, 6),
            spread_bps=round(spread_bps, 4),
            shield_active=shield_active,
            recommended_maker_offset_bps=round(maker_offset_bps, 4),
            regime_hint=regime_hint,
        )

    def _compute_maker_offset(
        self,
        *,
        ofi_z: float,
        vpin: float,
        hawkes: float,
        spread_bps: float,
        shield_active: bool,
    ) -> float:
        offset = self.base_maker_offset_bps + min(2.0, abs(ofi_z) * 0.35)
        if not shield_active:
            return _clamp(offset, self.base_maker_offset_bps, self.max_maker_offset_bps)

        vpin_excess = max(0.0, vpin - self.vpin_threshold) / max(1e-6, 1.0 - self.vpin_threshold)
        hawkes_excess = max(0.0, hawkes - self.hawkes_threshold) / max(1.0, self.hawkes_threshold)
        spread_excess = max(0.0, spread_bps - self.spread_threshold_bps) / max(
            1.0, self.spread_threshold_bps
        )
        shield_boost = 4.0 + 10.0 * vpin_excess + 6.0 * hawkes_excess + 5.0 * spread_excess
        return _clamp(
            max(offset, self.base_maker_offset_bps + shield_boost),
            self.base_maker_offset_bps,
            self.max_maker_offset_bps,
        )

    @staticmethod
    def _classify_regime(
        *,
        ofi_z: float,
        vpin_breach: bool,
        hawkes_breach: bool,
        spread_breach: bool,
    ) -> str:
        if vpin_breach and hawkes_breach:
            return "TOXIC_CASCADE_SHIELD"
        if vpin_breach:
            return "VPIN_TOXIC_FLOW"
        if hawkes_breach:
            return "HAWKES_LIQUIDATION_CASCADE"
        if spread_breach:
            return "WIDE_SPREAD_ILLIQUID"
        if abs(ofi_z) >= 2.0:
            return "DIRECTIONAL_IMBALANCE"
        return "BALANCED_LIQUID"
