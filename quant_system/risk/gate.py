"""硬风控闸门：所有订单在发往模拟盘或实盘前必须逐项通过检查。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from quant_system.broker.base import OpenOrder, Position, Quote
from quant_system.calendar import is_regular_session
from quant_system.config import Settings


@dataclass(frozen=True)
class OrderIntent:
    """策略提交给风控闸门的交易意图。"""

    symbol: str
    side: str  # "BUY" 或 "SELL"
    quote: Quote | None
    desired_notional: float = 0.0
    desired_quantity: float = 0.0
    reason: str = ""


@dataclass(frozen=True)
class RiskState:
    """当前时刻的风控上下文快照。"""

    now: datetime
    kill_switch_active: bool
    cash: float
    positions: dict[str, Position]
    open_orders: list[OpenOrder]
    orders_today: int
    daily_pnl: float
    llm_fresh: bool
    llm_lights: dict[str, str]


@dataclass(frozen=True)
class Approved:
    """风控放行后的规范化限价单参数。"""

    symbol: str
    side: str
    quantity: float
    limit_price: float
    notional_usd: float
    reason: str


@dataclass(frozen=True)
class Rejected:
    """风控拦截结果及原因。"""

    symbol: str
    side: str
    reason: str


def check_order(
    intent: OrderIntent,
    state: RiskState,
    settings: Settings,
) -> Approved | Rejected:
    """逐项核验风控硬限制；任何不确定或违规一律拒绝（Fail-Closed）。"""
    sym = intent.symbol.strip().upper()
    side = intent.side.strip().upper()

    if state.kill_switch_active:
        return Rejected(sym, side, "紧急停止开关 (KILL_SWITCH) 已激活")

    if side not in {"BUY", "SELL"}:
        return Rejected(sym, side, f"非法委托方向：{intent.side}")

    if not settings.allow_extended_hours_orders and not is_regular_session(state.now):
        return Rejected(sym, side, "当前不在美东常规交易时段 (09:30–16:00)，禁止下单")

    if any(o.symbol == sym and o.side == side for o in state.open_orders):
        return Rejected(sym, side, f"{sym} 已存在同向未成交委托")

    quote = intent.quote
    if quote is None or quote.bid <= 0 or quote.ask <= 0 or quote.ask < quote.bid:
        return Rejected(sym, side, f"{sym} 缺少有效买卖盘报价")

    age = quote.age_seconds(state.now)
    if age > settings.max_quote_age_s or age < -5.0:
        return Rejected(sym, side, f"{sym} 报价已过期 ({age:.1f}s)")

    spread_limit = settings.max_spread_bps if side == "BUY" else max(settings.max_spread_bps * 2.0, 50.0)
    if quote.spread_bps > spread_limit:
        return Rejected(sym, side, f"{sym} 买卖点差过大 ({quote.spread_bps:.1f} bps)")

    mid = quote.mid
    if mid <= 0:
        return Rejected(sym, side, f"{sym} 中间价无效")

    if side == "BUY":
        if state.orders_today >= settings.max_orders_per_day:
            return Rejected(sym, side, f"已达到每日最大下单次数上限 ({settings.max_orders_per_day})")

        if state.daily_pnl <= -abs(settings.daily_loss_limit_usd):
            return Rejected(sym, side, f"当日亏损 ({state.daily_pnl:.2f} USD) 已触及停机线")

        if sym in state.positions and state.positions[sym].quantity > 1e-6:
            return Rejected(sym, side, f"{sym} 已有持仓，禁止重复开仓")

        pending_buy_syms = {o.symbol for o in state.open_orders if o.side == "BUY"}
        active_pos_count = sum(1 for p in state.positions.values() if p.quantity > 1e-6)
        if active_pos_count + len(pending_buy_syms - set(state.positions)) >= settings.max_positions:
            return Rejected(sym, side, f"持仓数已达上限 ({settings.max_positions})")

        light = state.llm_lights.get(sym, "missing")
        if settings.llm_required:
            if not state.llm_fresh:
                return Rejected(sym, side, "LLM 风险评估已过期或不可用，禁止开新仓")
            if light == "red":
                return Rejected(sym, side, f"{sym} 处于 LLM 风险红灯，禁止开新仓")
            if light not in {"green", "yellow"}:
                return Rejected(sym, side, f"{sym} 缺少有效 LLM 风险评估 ({light})")

        limit_price = round(quote.ask * (1.0 + settings.limit_offset_bps / 10_000.0), 2)
        dev_pct = abs(limit_price - mid) / mid * 100.0
        if dev_pct > settings.max_limit_deviation_pct:
            return Rejected(sym, side, f"限价偏离中间价 {dev_pct:.2f}% 超限")

        is_defensive_leg = settings.strategy_mode == "etf_dual_momentum" and sym == settings.defensive_symbol
        pos_pct = 1.0 if is_defensive_leg else settings.max_position_pct
        max_pos_notional = settings.capital_usd * pos_pct
        if light == "yellow":
            max_pos_notional *= 0.5
        allowed_cap = min(settings.max_order_notional_usd, max_pos_notional, state.cash)

        requested = float(intent.desired_notional)
        if requested <= 0 and intent.desired_quantity > 0:
            requested = intent.desired_quantity * limit_price
        if requested > allowed_cap + 1e-6:
            return Rejected(
                sym,
                side,
                f"买入金额 ${requested:.2f} 超过允许上限 ${allowed_cap:.2f}",
            )
        if requested < settings.min_order_notional_usd:
            return Rejected(
                sym,
                side,
                f"买入金额 ${requested:.2f} 低于最小限制 ${settings.min_order_notional_usd:.2f}",
            )

        raw_qty = requested / limit_price
        if settings.allow_fractional:
            scale = 10 ** settings.qty_decimals
            qty = math.floor(raw_qty * scale + 1e-9) / scale
        else:
            qty = float(math.floor(raw_qty))
        if qty <= 0:
            return Rejected(sym, side, "计算下单股数为 0")
        notional = round(qty * limit_price, 4)
        if notional > state.cash + 1e-6 or notional > settings.max_order_notional_usd + 1e-6:
            return Rejected(sym, side, f"实际委托金额 ${notional:.2f} 超出现金或单笔上限")

        return Approved(
            symbol=sym,
            side="BUY",
            quantity=qty,
            limit_price=limit_price,
            notional_usd=notional,
            reason=intent.reason,
        )

    # SELL 路径：绝不做空；卖出永不受 LLM 红灯/过期阻拦
    held = state.positions.get(sym)
    if held is None or held.quantity <= 1e-6:
        return Rejected(sym, side, f"未持有 {sym}，严禁裸卖空")

    req_qty = float(intent.desired_quantity) if intent.desired_quantity > 0 else held.quantity
    if req_qty > held.quantity + 1e-6:
        return Rejected(sym, side, f"卖出数量 {req_qty} 超过持仓 {held.quantity}，严禁做空")
    qty = min(round(req_qty, settings.qty_decimals), round(held.quantity, settings.qty_decimals))
    if qty <= 0:
        return Rejected(sym, side, "卖出数量必须大于 0")

    limit_price = round(quote.bid * (1.0 - settings.limit_offset_bps / 10_000.0), 2)
    dev_pct = abs(limit_price - mid) / mid * 100.0
    sell_max_dev_pct = max(
        settings.max_limit_deviation_pct,
        spread_limit / 200.0 + settings.limit_offset_bps / 100.0 + 0.05,
    )
    if dev_pct > sell_max_dev_pct:
        return Rejected(sym, side, f"卖出限价偏离中间价 {dev_pct:.2f}% 超限")

    return Approved(
        symbol=sym,
        side="SELL",
        quantity=qty,
        limit_price=limit_price,
        notional_usd=round(qty * limit_price, 4),
        reason=intent.reason,
    )
