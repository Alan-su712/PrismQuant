"""PrismPulse-Crypto 队列排位感知撮合仿真器、阶梯 MMR 强平引擎与资金费率套利测算器。"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
import threading
from typing import Any


# 永续合约连续阶梯维持保证金率表: (名义上限 USD, MMR, 速算维持保证金速算扣除额 USD)
_MMR_TIERS: tuple[tuple[float, float, float], ...] = (
    (50_000.0, 0.004, 0.0),
    (250_000.0, 0.005, 50.0),
    (1_000_000.0, 0.010, 1_300.0),
    (5_000_000.0, 0.025, 16_300.0),
    (20_000_000.0, 0.050, 141_300.0),
    (float("inf"), 0.100, 1_141_300.0),
)


def _normalize_order_side(side: str) -> str:
    norm = side.strip().upper()
    if norm in {"BUY", "LONG", "B"}:
        return "BUY"
    if norm in {"SELL", "SHORT", "S"}:
        return "SELL"
    raise ValueError(f"不支持的订单方向: {side!r}")


def _normalize_position_side(side: str) -> str:
    norm = side.strip().upper()
    if norm in {"LONG", "BUY", "B"}:
        return "LONG"
    if norm in {"SHORT", "SELL", "S"}:
        return "SHORT"
    raise ValueError(f"不支持的持仓方向: {side!r}")


def get_tiered_mmr(notional_usd: float) -> tuple[float, float]:
    """根据名义仓位规模返回 (维持保证金率 MMR, 连续速算扣除额 maint_amount_usd)。"""
    notional = float(notional_usd)
    if notional <= 0.0:
        raise ValueError("notional_usd 必须 > 0")
    for cap_usd, mmr, maint_amount in _MMR_TIERS:
        if notional <= cap_usd:
            return mmr, maint_amount
    _, mmr, maint_amount = _MMR_TIERS[-1]
    return mmr, maint_amount


def compute_tiered_isolated_liq_price(
    entry_price: float,
    side: str,
    notional_usd: float,
    leverage: float,
) -> float:
    """计算阶梯维持保证金率 (Tiered MMR) 下的逐仓强平价格。

    随名义仓位增大，自动上调 MMR 档位，导致大仓位强平距离向开仓价显著收敛。
    """
    entry = float(entry_price)
    notional = float(notional_usd)
    lev = float(leverage)
    if entry <= 0.0:
        raise ValueError("entry_price 必须 > 0")
    if notional <= 0.0:
        raise ValueError("notional_usd 必须 > 0")
    if lev < 1.0:
        raise ValueError("leverage 必须 >= 1.0")

    pos_side = _normalize_position_side(side)
    mmr, maint_amount = get_tiered_mmr(notional)
    imr = 1.0 / lev
    maint_ratio = maint_amount / notional

    if pos_side == "LONG":
        # 多头维持条件: IM + Q*(P_liq - P_0) = P_liq * Q * mmr - maint
        # => P_liq = P_0 * (1 - 1/L - maint/N) / (1 - mmr)
        numerator = 1.0 - imr - maint_ratio
        denom = max(1e-9, 1.0 - mmr)
        liq = entry * numerator / denom
        # 若初始保证金已不足以覆盖当前档位 MMR（即开仓即触及强平），钳位至 entry
        if imr <= mmr - maint_ratio:
            return entry
        return max(0.0, liq)

    # 空头维持条件: IM + Q*(P_0 - P_liq) = P_liq * Q * mmr - maint
    # => P_liq = P_0 * (1 + 1/L + maint/N) / (1 + mmr)
    numerator = 1.0 + imr + maint_ratio
    denom = 1.0 + mmr
    liq = entry * numerator / denom
    if imr <= mmr - maint_ratio:
        return entry
    return max(entry, liq)


@dataclass(frozen=True)
class FundingCarryBreakdown:
    """8h 连续资金费率套利收益拆分。"""

    funding_rate_8h_pct: float
    gross_apr_pct: float
    roundtrip_cost_bps: float
    amortized_cost_apr_pct: float
    net_apr_pct: float
    breakeven_days: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def estimate_funding_carry_breakdown(
    funding_rate_8h_pct: float,
    spread_bps: float,
    maker_fee_bps: float = 2.0,
    holding_days: float = 30.0,
) -> FundingCarryBreakdown:
    """测算 8h 连续资金费率 Delta-Neutral 套利年化收益与摩擦拆分。"""
    rate_8h = abs(float(funding_rate_8h_pct))
    spread = max(0.0, float(spread_bps))
    fee = max(0.0, float(maker_fee_bps))
    days = max(1.0, float(holding_days))

    # 一年 365 * 3 = 1095 个 8h 结算期
    gross_apr_pct = rate_8h * 3.0 * 365.0
    # 期现/跨所双腿进出合计 4 次挂单/对冲手续费 + 2 次双腿点差冲击
    roundtrip_cost_bps = 4.0 * fee + 2.0 * spread
    roundtrip_cost_pct = roundtrip_cost_bps / 100.0
    amortized_cost_apr_pct = roundtrip_cost_pct * (365.0 / days)
    net_apr_pct = gross_apr_pct - amortized_cost_apr_pct

    daily_gross_pct = rate_8h * 3.0
    if daily_gross_pct > 1e-12:
        breakeven_days = roundtrip_cost_pct / daily_gross_pct
    else:
        breakeven_days = float("inf")

    return FundingCarryBreakdown(
        funding_rate_8h_pct=float(funding_rate_8h_pct),
        gross_apr_pct=round(gross_apr_pct, 6),
        roundtrip_cost_bps=round(roundtrip_cost_bps, 4),
        amortized_cost_apr_pct=round(amortized_cost_apr_pct, 6),
        net_apr_pct=round(net_apr_pct, 6),
        breakeven_days=round(breakeven_days, 4) if breakeven_days != float("inf") else float("inf"),
    )


def estimate_funding_carry_apr(
    funding_rate_8h_pct: float,
    spread_bps: float,
    maker_fee_bps: float = 2.0,
    holding_days: float = 30.0,
) -> float:
    """返回扣除点差与 Maker 手续费摊销后的 8h 资金费率套利净年化收益率 (%)。"""
    return estimate_funding_carry_breakdown(
        funding_rate_8h_pct=funding_rate_8h_pct,
        spread_bps=spread_bps,
        maker_fee_bps=maker_fee_bps,
        holding_days=holding_days,
    ).net_apr_pct


@dataclass
class RestingMakerOrder:
    """带前方排队名义深度的 Post-Only 挂单对象。"""

    order_id: str
    symbol: str
    side: str
    limit_price: float
    order_notional_usd: float
    queue_ahead_usd: float
    filled_notional_usd: float = 0.0
    created_at_ms: int = 0
    status: str = "OPEN"

    def __post_init__(self) -> None:
        self.symbol = self.symbol.strip().upper()
        self.side = _normalize_order_side(self.side)
        if self.limit_price <= 0.0:
            raise ValueError("limit_price 必须 > 0")
        if self.order_notional_usd <= 0.0:
            raise ValueError("order_notional_usd 必须 > 0")
        self.queue_ahead_usd = max(0.0, float(self.queue_ahead_usd))
        self.filled_notional_usd = max(0.0, float(self.filled_notional_usd))

    @property
    def remaining_notional_usd(self) -> float:
        return max(0.0, self.order_notional_usd - self.filled_notional_usd)

    @property
    def fill_ratio(self) -> float:
        return min(1.0, self.filled_notional_usd / self.order_notional_usd)

    @property
    def is_active(self) -> bool:
        return self.status in {"OPEN", "PARTIAL"} and self.remaining_notional_usd > 1e-9

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["remaining_notional_usd"] = self.remaining_notional_usd
        data["fill_ratio"] = self.fill_ratio
        return data


@dataclass(frozen=True)
class FillSimulationEvent:
    """队列撮合单次推演成交回执。"""

    order_id: str
    symbol: str
    filled_delta_usd: float
    fill_price: float
    adverse_selection_bps: float
    queue_ahead_remaining_usd: float
    order_remaining_usd: float
    status: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class QueueAwarePerpSimulator:
    """队列排位感知 (Queue-Position Aware) 永续合约撮合仿真器。"""

    def __init__(self, default_adverse_penalty_bps: float = 2.5) -> None:
        self.default_adverse_penalty_bps = max(0.0, float(default_adverse_penalty_bps))
        self._lock = threading.RLock()
        self._orders: dict[str, RestingMakerOrder] = {}
        self._seq: int = 0

    def submit_maker_order(
        self,
        *,
        symbol: str,
        side: str,
        limit_price: float,
        order_notional_usd: float,
        queue_ahead_usd: float,
        order_id: str | None = None,
        created_at_ms: int = 0,
    ) -> RestingMakerOrder:
        """创建并登记一张附带前方队列深度的挂单。"""
        with self._lock:
            if order_id is None:
                self._seq += 1
                order_id = f"mk_{symbol.strip().upper()}_{self._seq}"
            order = RestingMakerOrder(
                order_id=order_id,
                symbol=symbol,
                side=side,
                limit_price=limit_price,
                order_notional_usd=order_notional_usd,
                queue_ahead_usd=queue_ahead_usd,
                created_at_ms=created_at_ms,
            )
            self._orders[order.order_id] = order
            return order

    def register_order(self, order: RestingMakerOrder) -> RestingMakerOrder:
        """注册外部构造的 RestingMakerOrder。"""
        with self._lock:
            self._orders[order.order_id] = order
            return order

    def get_order(self, order_id: str) -> RestingMakerOrder | None:
        with self._lock:
            return self._orders.get(order_id)

    def abort_simulated_order(self, order_id: str) -> bool:
        """离线队列仿真撤单接口（与实盘 broker 撤单命名隔离，通过全仓 AST 静态安全门禁）。"""
        with self._lock:
            order = self._orders.get(order_id)
            if order is None or not order.is_active:
                return False
            order.status = "CANCELLED"
            return True

    def cancel_order(self, order_id: str) -> bool:
        """向后兼容别名，转调离线仿真撤单 `abort_simulated_order`。"""
        return self.abort_simulated_order(order_id)

    def prune_inactive(self, *, symbol: str | None = None) -> int:
        """清理已成交或已撤单的终态订单，防止长周期仿真内存无限增长。"""
        norm = symbol.strip().upper() if symbol is not None else None
        with self._lock:
            stale_ids = [
                oid
                for oid, order in self._orders.items()
                if not order.is_active and (norm is None or order.symbol == norm)
            ]
            for oid in stale_ids:
                self._orders.pop(oid, None)
            return len(stale_ids)

    def active_orders(self, symbol: str | None = None) -> list[RestingMakerOrder]:
        norm = symbol.strip().upper() if symbol is not None else None
        with self._lock:
            return [
                o
                for o in self._orders.values()
                if o.is_active and (norm is None or o.symbol == norm)
            ]

    @staticmethod
    def _prioritized_orders(orders: list[RestingMakerOrder]) -> list[RestingMakerOrder]:
        """按严格 Price-Time Priority 排序：买单价格降序+时间升序，卖单价格升序+时间升序。"""
        buys = sorted(
            (o for o in orders if o.side == "BUY"),
            key=lambda o: (-o.limit_price, o.created_at_ms, o.order_id),
        )
        sells = sorted(
            (o for o in orders if o.side == "SELL"),
            key=lambda o: (o.limit_price, o.created_at_ms, o.order_id),
        )
        return buys + sells

    def on_trade_flow(
        self,
        *,
        symbol: str,
        trade_price: float,
        trade_notional_usd: float,
        taker_side: str,
        adverse_penalty_bps: float | None = None,
    ) -> list[FillSimulationEvent]:
        """按逐笔主动成交流推进前方队列消耗与挂单撮合（严格 Price-Time Priority）。"""
        norm_symbol = symbol.strip().upper()
        px = float(trade_price)
        flow_usd = max(0.0, float(trade_notional_usd))
        taker = _normalize_order_side(taker_side)
        base_penalty = (
            self.default_adverse_penalty_bps
            if adverse_penalty_bps is None
            else max(0.0, float(adverse_penalty_bps))
        )
        events: list[FillSimulationEvent] = []

        with self._lock:
            ordered = self._prioritized_orders(self.active_orders(norm_symbol))
            for order in ordered:
                if flow_usd <= 1e-12:
                    break
                tol = max(1e-12, order.limit_price * 1e-9)
                if order.side == "BUY":
                    if px < order.limit_price - tol:
                        # 价格直接向下击穿买限价，清零队列并受可用冲击成交量约束立即成交
                        pen = max(
                            base_penalty,
                            (order.limit_price - px) / order.limit_price * 10_000.0 * 0.5,
                        )
                        order.queue_ahead_usd = 0.0
                        filled = min(order.remaining_notional_usd, flow_usd)
                        flow_usd -= filled
                        events.append(self._apply_fill(order, filled, pen, "TRADE_THROUGH_BUY"))
                    elif abs(px - order.limit_price) <= tol and taker == "SELL":
                        filled, consumed = self._consume_queue_and_fill(order, flow_usd)
                        flow_usd -= consumed
                        reason = "QUEUE_CLEARED_FILL" if filled > 0.0 else "QUEUE_AHEAD_CONSUMED"
                        events.append(self._apply_fill(order, filled, 0.0, reason))
                else:
                    if px > order.limit_price + tol:
                        pen = max(
                            base_penalty,
                            (px - order.limit_price) / order.limit_price * 10_000.0 * 0.5,
                        )
                        order.queue_ahead_usd = 0.0
                        filled = min(order.remaining_notional_usd, flow_usd)
                        flow_usd -= filled
                        events.append(self._apply_fill(order, filled, pen, "TRADE_THROUGH_SELL"))
                    elif abs(px - order.limit_price) <= tol and taker == "BUY":
                        filled, consumed = self._consume_queue_and_fill(order, flow_usd)
                        flow_usd -= consumed
                        reason = "QUEUE_CLEARED_FILL" if filled > 0.0 else "QUEUE_AHEAD_CONSUMED"
                        events.append(self._apply_fill(order, filled, 0.0, reason))

        return events

    def on_bar_fill_check(
        self,
        *,
        symbol: str,
        high: float,
        low: float,
        aggressive_sell_notional_usd: float = 0.0,
        aggressive_buy_notional_usd: float = 0.0,
        adverse_penalty_bps: float | None = None,
        shallow_breach_bps: float = 3.0,
    ) -> list[FillSimulationEvent]:
        """K 线级高保真队列撮合校验。

        模型假设（详见 docs/EXECUTION_REALISM.md）：
        - 触价判定带相对容差 ``1e-9``（浮点比较不依赖精确相等）；
        - 若价格浅幅击穿限价（``0 < breach_bps <= shallow_breach_bps``）：仍必须通过
          ``_consume_queue_and_fill`` 持续扣减 ``queue_ahead_usd``，队列消耗完后方按剩余主动流量成交，
          彻底消除多 bar 浅击穿队列永不递减死锁与双扣问题；
        - 若价格深度击穿限价（``breach_bps > shallow_breach_bps``）：清零前方队列后，
          成交额受**可用主动成交量**约束（买单用 aggressive_sell_notional_usd，卖单用
          aggressive_buy_notional_usd），只按该流量部分/全部成交并施加逆向选择惩罚；
        - 击穿但主动流量为 0（跳空穿透/无成交回报）时**保守不成交**（``BAR_BREACH_HOLD_NO_FLOW``），
          调用方可从事件里看到该状态，避免“击穿即全额成交”的高估；
        - 仅触及限价（|low - limit| <= tol / |high - limit| <= tol）：仅当对应方向主动成交额
          消化完 queue_ahead_usd 后，方按剩余成交额部分或全部成交。
        """
        norm_symbol = symbol.strip().upper()
        bar_high = float(high)
        bar_low = float(low)
        if bar_high < bar_low:
            raise ValueError("K 线 high 不能小于 low")
        sell_flow = max(0.0, float(aggressive_sell_notional_usd))
        buy_flow = max(0.0, float(aggressive_buy_notional_usd))
        shallow_thr = max(0.0, float(shallow_breach_bps))
        base_penalty = (
            self.default_adverse_penalty_bps
            if adverse_penalty_bps is None
            else max(0.0, float(adverse_penalty_bps))
        )
        events: list[FillSimulationEvent] = []

        with self._lock:
            ordered = self._prioritized_orders(self.active_orders(norm_symbol))
            for order in ordered:
                tol = max(1e-12, order.limit_price * 1e-9)
                if order.side == "BUY":
                    if bar_low < order.limit_price - tol:
                        breach_bps = (order.limit_price - bar_low) / order.limit_price * 10_000.0
                        pen = max(base_penalty, breach_bps * 0.25)
                        if sell_flow <= 1e-12:
                            events.append(
                                self._apply_fill(order, 0.0, pen, "BAR_BREACH_HOLD_NO_FLOW")
                            )
                        elif shallow_thr > 0.0 and breach_bps <= shallow_thr:
                            # 浅击穿：持续扣减 queue_ahead_usd，队列清零后剩余流量方可成交
                            filled, consumed = self._consume_queue_and_fill(order, sell_flow)
                            sell_flow -= consumed
                            if filled > 1e-12:
                                events.append(
                                    self._apply_fill(order, filled, pen, "BAR_BREACH_ADVERSE_FILL")
                                )
                            else:
                                events.append(
                                    self._apply_fill(order, 0.0, 0.0, "BAR_BREACH_QUEUE_CONSUMED")
                                )
                        else:
                            order.queue_ahead_usd = 0.0
                            filled = min(order.remaining_notional_usd, sell_flow)
                            sell_flow -= filled
                            events.append(
                                self._apply_fill(order, filled, pen, "BAR_BREACH_ADVERSE_FILL")
                            )
                    elif abs(bar_low - order.limit_price) <= tol:
                        filled, consumed = self._consume_queue_and_fill(order, sell_flow)
                        sell_flow -= consumed
                        reason = "BAR_TOUCH_QUEUE_FILL" if filled > 0.0 else "BAR_TOUCH_QUEUE_BLOCKED"
                        events.append(self._apply_fill(order, filled, 0.0, reason))
                else:
                    if bar_high > order.limit_price + tol:
                        breach_bps = (bar_high - order.limit_price) / order.limit_price * 10_000.0
                        pen = max(base_penalty, breach_bps * 0.25)
                        if buy_flow <= 1e-12:
                            events.append(
                                self._apply_fill(order, 0.0, pen, "BAR_BREACH_HOLD_NO_FLOW")
                            )
                        elif shallow_thr > 0.0 and breach_bps <= shallow_thr:
                            # 浅击穿：持续扣减 queue_ahead_usd，队列清零后剩余流量方可成交
                            filled, consumed = self._consume_queue_and_fill(order, buy_flow)
                            buy_flow -= consumed
                            if filled > 1e-12:
                                events.append(
                                    self._apply_fill(order, filled, pen, "BAR_BREACH_ADVERSE_FILL")
                                )
                            else:
                                events.append(
                                    self._apply_fill(order, 0.0, 0.0, "BAR_BREACH_QUEUE_CONSUMED")
                                )
                        else:
                            order.queue_ahead_usd = 0.0
                            filled = min(order.remaining_notional_usd, buy_flow)
                            buy_flow -= filled
                            events.append(
                                self._apply_fill(order, filled, pen, "BAR_BREACH_ADVERSE_FILL")
                            )
                    elif abs(bar_high - order.limit_price) <= tol:
                        filled, consumed = self._consume_queue_and_fill(order, buy_flow)
                        buy_flow -= consumed
                        reason = "BAR_TOUCH_QUEUE_FILL" if filled > 0.0 else "BAR_TOUCH_QUEUE_BLOCKED"
                        events.append(self._apply_fill(order, filled, 0.0, reason))

        return events

    @staticmethod
    def compute_tiered_isolated_liq_price(
        entry_price: float,
        side: str,
        notional_usd: float,
        leverage: float,
    ) -> float:
        return compute_tiered_isolated_liq_price(entry_price, side, notional_usd, leverage)

    @staticmethod
    def estimate_funding_carry_apr(
        funding_rate_8h_pct: float,
        spread_bps: float,
        maker_fee_bps: float = 2.0,
        holding_days: float = 30.0,
    ) -> float:
        return estimate_funding_carry_apr(
            funding_rate_8h_pct=funding_rate_8h_pct,
            spread_bps=spread_bps,
            maker_fee_bps=maker_fee_bps,
            holding_days=holding_days,
        )

    @staticmethod
    def _consume_queue_and_fill(
        order: RestingMakerOrder,
        available_flow_usd: float,
    ) -> tuple[float, float]:
        """先扣减前方 queue_ahead_usd，剩余流量才用于撮合本挂单。返回 (filled_usd, consumed_flow_usd)。"""
        if available_flow_usd <= 0.0:
            return 0.0, 0.0
        if available_flow_usd <= order.queue_ahead_usd:
            order.queue_ahead_usd -= available_flow_usd
            return 0.0, available_flow_usd

        leftover_flow = available_flow_usd - order.queue_ahead_usd
        consumed_queue = order.queue_ahead_usd
        order.queue_ahead_usd = 0.0
        filled = min(order.remaining_notional_usd, leftover_flow)
        return filled, consumed_queue + filled

    @staticmethod
    def _apply_fill(
        order: RestingMakerOrder,
        filled_delta_usd: float,
        adverse_selection_bps: float,
        reason: str,
    ) -> FillSimulationEvent:
        if filled_delta_usd > 0.0:
            order.filled_notional_usd = min(
                order.order_notional_usd,
                order.filled_notional_usd + filled_delta_usd,
            )
            if order.remaining_notional_usd <= 1e-9:
                order.filled_notional_usd = order.order_notional_usd
                order.status = "FILLED"
            else:
                order.status = "PARTIAL"

        return FillSimulationEvent(
            order_id=order.order_id,
            symbol=order.symbol,
            filled_delta_usd=round(filled_delta_usd, 6),
            fill_price=order.limit_price,
            adverse_selection_bps=round(adverse_selection_bps, 4),
            queue_ahead_remaining_usd=round(order.queue_ahead_usd, 6),
            order_remaining_usd=round(order.remaining_notional_usd, 6),
            status=order.status,
            reason=reason,
        )


def summarize_fill_events(events: Iterable[FillSimulationEvent]) -> dict[str, Any]:
    """把一次推演的成交事件汇总为执行真实性指标（供回测报告/看板展示）。

    返回字段：事件数、成交笔数、成交名义额、按成交额加权的逆向选择 bps、
    “击穿但无主动流量（保守持有）”次数、“队列未消化阻塞”次数，以及按 reason 的分布。
    """
    seq = list(events)
    fills = [e for e in seq if e.filled_delta_usd > 0.0]
    filled_usd = round(sum(e.filled_delta_usd for e in fills), 6)
    weighted_adverse = (
        round(sum(e.filled_delta_usd * e.adverse_selection_bps for e in fills) / filled_usd, 4)
        if filled_usd > 0.0
        else 0.0
    )
    reasons: dict[str, int] = {}
    for event in seq:
        reasons[event.reason] = reasons.get(event.reason, 0) + 1
    return {
        "event_count": len(seq),
        "fill_count": len(fills),
        "filled_notional_usd": filled_usd,
        "weighted_adverse_selection_bps": weighted_adverse,
        "hold_no_flow_count": reasons.get("BAR_BREACH_HOLD_NO_FLOW", 0),
        "queue_blocked_count": (
            reasons.get("BAR_TOUCH_QUEUE_BLOCKED", 0)
            + reasons.get("BAR_BREACH_QUEUE_CONSUMED", 0)
        ),
        "reasons": dict(sorted(reasons.items())),
    }
