"""PrismPulse-Crypto V2 Almgren-Chriss (2000) 最优冲击拆单器与 Micro-Price 定价引擎。"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any


def _normalize_side(side: str) -> str:
    norm = str(side or "").strip().upper()
    if norm not in {"BUY", "SELL"}:
        raise ValueError(f"Unsupported execution side: {side!r}; expected 'BUY' or 'SELL'")
    return norm


@dataclass(frozen=True)
class ExecutionSlice:
    """Almgren-Chriss 最优执行轨迹中的单个时间分片。"""

    slice_index: int
    offset_seconds: float
    weight: float
    notional_usd: float
    quantity: float
    limit_price: float
    remaining_ratio_after: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AlmgrenChrissPlan:
    """Almgren-Chriss 最优拆单轨迹与微观定价执行方案。"""

    symbol: str
    side: str
    total_notional_usd: float
    total_quantity: float
    mid_price: float
    bid_px: float
    ask_px: float
    bid_sz: float
    ask_sz: float
    micro_price: float
    spread_bps: float
    volatility_15m_pct: float
    horizon_seconds: int
    n_slices: int
    risk_aversion: float
    temp_impact_bps: float
    kappa: float
    kappa_horizon: float
    first_slice_weight: float
    twap_slice_weight: float
    saved_impact_bps: float
    fee_advantage_bps: float
    estimated_fee_saving_usd: float
    execution_style: str
    slices: tuple[ExecutionSlice, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["slices"] = [s.to_dict() for s in self.slices]
        return data


class AlmgrenChrissExecutionPlanner:
    """Almgren-Chriss (2000) 双曲正弦最优执行拆单器与 Micro-Price 定价器。"""

    def __init__(
        self,
        *,
        default_maker_fee_bps: float = 2.0,
        default_taker_fee_bps: float = 5.0,
    ) -> None:
        self.default_maker_fee_bps = max(0.0, float(default_maker_fee_bps))
        self.default_taker_fee_bps = max(0.0, float(default_taker_fee_bps))

    @staticmethod
    def compute_micro_price(
        bid_px: float,
        ask_px: float,
        bid_sz: float,
        ask_sz: float,
    ) -> float:
        """计算盘口量加权微观公允价 (Micro-Price)。"""
        b_px = float(bid_px)
        a_px = float(ask_px)
        b_sz = max(0.0, float(bid_sz))
        a_sz = max(0.0, float(ask_sz))
        denom = max(b_sz + a_sz, 1e-9)
        if b_sz + a_sz <= 0.0:
            return 0.5 * (b_px + a_px)
        return (b_px * a_sz + a_px * b_sz) / denom

    def plan(
        self,
        *,
        symbol: str,
        side: str,
        total_notional_usd: float,
        mid_price: float,
        bid_px: float,
        ask_px: float,
        bid_sz: float,
        ask_sz: float,
        volatility_15m_pct: float = 0.8,
        horizon_seconds: int = 120,
        n_slices: int = 6,
        risk_aversion: float = 1e-5,
        temp_impact_bps: float = 3.5,
        maker_fee_bps: float | None = None,
        taker_fee_bps: float | None = None,
    ) -> AlmgrenChrissPlan:
        """生成 Almgren-Chriss 最优拆单轨迹与 Micro-Price 限价挂单参考价。"""
        norm_symbol = str(symbol or "").strip().upper()
        if not norm_symbol:
            raise ValueError("symbol must be non-empty")
        norm_side = _normalize_side(side)

        notional = float(total_notional_usd)
        if notional <= 0.0:
            raise ValueError(f"total_notional_usd must be positive, got {total_notional_usd}")
        mid = float(mid_price)
        if mid <= 0.0:
            raise ValueError(f"mid_price must be positive, got {mid_price}")

        b_px = float(bid_px)
        a_px = float(ask_px)
        if b_px <= 0.0 or a_px <= 0.0 or a_px < b_px:
            raise ValueError(f"Invalid top-of-book prices: bid_px={bid_px}, ask_px={ask_px}")

        slices_count = int(n_slices)
        if slices_count < 1:
            raise ValueError(f"n_slices must be >= 1, got {n_slices}")

        horizon = max(1, int(horizon_seconds))
        vol_15m_pct = max(0.0, float(volatility_15m_pct))
        lam = max(0.0, float(risk_aversion))
        eta_bps = max(0.0, float(temp_impact_bps))

        micro_px = self.compute_micro_price(b_px, a_px, bid_sz, ask_sz)
        spread_bps = ((a_px - b_px) / mid) * 10_000.0
        total_qty = notional / mid

        # Almgren-Chriss 紧急度参数 kappa:
        # 15m 收益率方差按 900s 折算到每秒方差 sigma_s^2，eta_rel 为临时冲击率
        sigma_15m = vol_15m_pct / 100.0
        sigma_sq_per_sec = (sigma_15m * sigma_15m) / 900.0
        eta_rel = max(1e-9, eta_bps * 1e-4)
        kappa = math.sqrt((lam * notional * sigma_sq_per_sec) / eta_rel)
        kappa_t = kappa * float(horizon)

        # 计算各时间节点剩余库存比例 x(t_j) / X_0 = sinh(kappa * (T - t_j)) / sinh(kappa * T)
        tau = float(horizon) / float(slices_count)
        remaining_ratios: list[float] = []
        for j in range(slices_count + 1):
            t_j = float(j) * tau
            if j == 0:
                remaining_ratios.append(1.0)
            elif j == slices_count:
                remaining_ratios.append(0.0)
            elif kappa_t < 1e-6:
                remaining_ratios.append(max(0.0, 1.0 - float(j) / float(slices_count)))
            elif kappa_t > 50.0:
                # 大 kappa * T 时避免 sinh 溢出，使用精确指数渐近解
                remaining_ratios.append(math.exp(-kappa * t_j))
            else:
                ratio = math.sinh(kappa * (float(horizon) - t_j)) / math.sinh(kappa_t)
                remaining_ratios.append(max(0.0, min(1.0, ratio)))

        weights: list[float] = []
        for k in range(slices_count):
            w = max(0.0, remaining_ratios[k] - remaining_ratios[k + 1])
            weights.append(w)

        # 归一化消除极微小数值漂移，保证总权重严格为 1.0
        weight_sum = sum(weights)
        if weight_sum > 0.0:
            weights = [w / weight_sum for w in weights]
        else:
            weights = [1.0 / float(slices_count)] * slices_count

        # 构造分片并闭合最后一片确保 sum(quantity) == total_qty 且 sum(notional) == notional
        slice_objs: list[ExecutionSlice] = []
        cum_qty = 0.0
        cum_notional = 0.0
        for idx, weight in enumerate(weights):
            if idx == slices_count - 1:
                slice_qty = max(0.0, total_qty - cum_qty)
                slice_notional = max(0.0, notional - cum_notional)
            else:
                slice_qty = total_qty * weight
                slice_notional = notional * weight
                cum_qty += slice_qty
                cum_notional += slice_notional

            urgency_progress = 1.0 - (idx / float(max(1, slices_count - 1))) if slices_count > 1 else 1.0
            limit_px = self._compute_slice_limit_price(
                side=norm_side,
                bid_px=b_px,
                ask_px=a_px,
                micro_px=micro_px,
                urgency_progress=urgency_progress,
                kappa_t=kappa_t,
            )
            slice_objs.append(
                ExecutionSlice(
                    slice_index=idx + 1,
                    offset_seconds=round(idx * tau, 4),
                    weight=weight,
                    notional_usd=slice_notional,
                    quantity=slice_qty,
                    limit_price=round(limit_px, 8),
                    remaining_ratio_after=remaining_ratios[idx + 1],
                )
            )

        # 对比单笔全量市价冲击（权重平方和=1.0）估算冲击节省与手续费节省
        ac_sq_sum = sum(w * w for w in weights)
        saved_impact_bps = max(0.0, eta_bps * (1.0 - ac_sq_sum))

        eff_maker = self.default_maker_fee_bps if maker_fee_bps is None else max(0.0, float(maker_fee_bps))
        eff_taker = self.default_taker_fee_bps if taker_fee_bps is None else max(0.0, float(taker_fee_bps))
        fee_advantage_bps = max(0.0, eff_taker - eff_maker)
        estimated_fee_saving_usd = notional * (saved_impact_bps + fee_advantage_bps) / 10_000.0

        twap_weight = 1.0 / float(slices_count)
        first_weight = weights[0]
        if kappa_t >= 2.5:
            style = "FRONT_LOADED_URGENT"
        elif kappa_t >= 0.4:
            style = "BALANCED_ALMGREN_CHRISS"
        else:
            style = "NEAR_TWAP_PASSIVE"

        return AlmgrenChrissPlan(
            symbol=norm_symbol,
            side=norm_side,
            total_notional_usd=notional,
            total_quantity=total_qty,
            mid_price=mid,
            bid_px=b_px,
            ask_px=a_px,
            bid_sz=float(bid_sz),
            ask_sz=float(ask_sz),
            micro_price=micro_px,
            spread_bps=round(spread_bps, 4),
            volatility_15m_pct=vol_15m_pct,
            horizon_seconds=horizon,
            n_slices=slices_count,
            risk_aversion=lam,
            temp_impact_bps=eta_bps,
            kappa=round(kappa, 8),
            kappa_horizon=round(kappa_t, 6),
            first_slice_weight=first_weight,
            twap_slice_weight=twap_weight,
            saved_impact_bps=round(saved_impact_bps, 4),
            fee_advantage_bps=round(fee_advantage_bps, 4),
            estimated_fee_saving_usd=round(estimated_fee_saving_usd, 4),
            execution_style=style,
            slices=tuple(slice_objs),
        )

    generate_schedule = plan

    @staticmethod
    def _compute_slice_limit_price(
        *,
        side: str,
        bid_px: float,
        ask_px: float,
        micro_px: float,
        urgency_progress: float,
        kappa_t: float,
    ) -> float:
        """结合 Micro-Price 与切片紧迫度生成被动/贴价限价参考价。"""
        # 高紧迫度时适度向 micro_px 靠拢，否则锚定盘口本侧保持 Maker 队列优势
        blend = min(0.85, max(0.15, 0.25 + 0.15 * min(kappa_t, 4.0) * urgency_progress))
        if side == "BUY":
            anchor = max(bid_px, min(micro_px, ask_px))
            return bid_px + blend * (anchor - bid_px)
        anchor = min(ask_px, max(micro_px, bid_px))
        return ask_px - blend * (ask_px - anchor)
