"""硬风控闸门：所有订单在发往模拟盘或实盘前必须逐项通过检查。"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from quant_system.broker.base import OpenOrder, Position, Quote
from quant_system.calendar import (
    is_crypto_symbol,
    is_us_auction_buffer,
    is_us_session_open,
    normalize_us_session_mode,
    us_session_phase,
)
from quant_system.config import Settings

# 纯数学无 LLM 策略集合：不依赖 LLM 新闻情绪门控，也不受残留 yellow 黄灯误截半
_PURE_MATH_NO_LLM_STRATEGIES: frozenset[str] = frozenset({
    "pure_math_cta",
    "allweather_hrp_dual_mom",
})
# 防御安全港（defensive_symbol，如 SHY）允许全仓泊车的策略集合
_DEFENSIVE_FULL_CAP_STRATEGIES: frozenset[str] = frozenset({
    "etf_dual_momentum",
    "pure_math_cta",
    "allweather_hrp_dual_mom",
})


@dataclass(frozen=True)
class OrderIntent:
    """策略提交给风控闸门的交易意图。"""

    symbol: str
    side: str  # "BUY" 或 "SELL"
    quote: Quote | None
    desired_notional: float = 0.0
    desired_quantity: float = 0.0
    reason: str = ""
    sell_quantity: float | None = None
    reference_price: float | None = None
    allow_topup: bool = False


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
    max_gross_leverage: float = 1.0
    gross_position_notional: float = 0.0
    account_equity: float | None = None

    @property
    def open_buy_notional(self) -> float:
        return round(
            sum(
                float(o.quantity) * float(o.limit_price)
                for o in self.open_orders
                if str(o.side).upper() == "BUY"
            ),
            4,
        )

    @property
    def equity(self) -> float:
        if self.account_equity is not None:
            return round(float(self.account_equity), 4)
        pos_val = (
            float(self.gross_position_notional)
            if float(self.gross_position_notional) > 0.0
            else sum(
                (
                    float(p.market_value)
                    if float(p.market_value) > 0.0
                    else float(p.quantity) * float(p.avg_price)
                )
                for p in self.positions.values()
                if float(p.quantity) > 1e-6
            )
        )
        return round(float(self.cash) + pos_val, 4)


@dataclass(frozen=True)
class Approved:
    """风控放行后的规范化限价单参数。"""

    symbol: str
    side: str
    quantity: float
    limit_price: float
    notional_usd: float
    reason: str
    session_phase: str = "regular"


def us_session_position_scale(phase: str, settings: Settings) -> float:
    """按美股 5×23 子时段返回新开仓流动性仓位折减系数（常规盘为 1.0）。"""
    if phase == "overnight":
        return max(0.10, min(1.0, float(getattr(settings, "overnight_position_scale", 0.50))))
    if phase in {"pre_market", "after_hours"}:
        return max(0.10, min(1.0, float(getattr(settings, "extended_position_scale", 0.75))))
    return 1.0


@dataclass(frozen=True)
class Rejected:
    """风控拦截结果及原因。"""

    symbol: str
    side: str
    reason: str


def _is_finite_num(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(float(value))


def check_order(
    intent: OrderIntent,
    state: RiskState,
    settings: Settings,
) -> Approved | Rejected:
    """逐项核验风控硬限制；任何不确定或违规一律拒绝（Fail-Closed）。"""
    sym = intent.symbol.strip().upper()
    side = intent.side.strip().upper()

    if side not in {"BUY", "SELL"}:
        return Rejected(sym, side, f"非法委托方向：{intent.side}")

    # 入口浮点参数全量 Fail-Closed 有限性检查（杜绝 NaN/Inf 绕过任何比较分支）
    if not (
        _is_finite_num(state.cash)
        and _is_finite_num(state.daily_pnl)
        and _is_finite_num(state.max_gross_leverage)
        and _is_finite_num(state.gross_position_notional)
        and (state.account_equity is None or _is_finite_num(state.account_equity))
    ):
        return Rejected(sym, side, "风控账户状态包含非有限数值 (NaN/Inf)，Fail-Closed 拒单")
    if not (
        _is_finite_num(intent.desired_notional)
        and _is_finite_num(intent.desired_quantity)
        and (intent.sell_quantity is None or _is_finite_num(intent.sell_quantity))
        and (intent.reference_price is None or _is_finite_num(intent.reference_price))
    ):
        return Rejected(sym, side, f"{sym} 委托意图参数包含非有限数值 (NaN/Inf)，Fail-Closed 拒单")
    if not (
        _is_finite_num(settings.max_spread_bps)
        and _is_finite_num(settings.max_quote_age_s)
        and _is_finite_num(settings.limit_offset_bps)
        and _is_finite_num(settings.max_limit_deviation_pct)
        and _is_finite_num(settings.max_position_pct)
        and _is_finite_num(settings.max_order_notional_usd)
        and _is_finite_num(settings.min_order_notional_usd)
        and _is_finite_num(settings.daily_loss_limit_usd)
        and _is_finite_num(settings.capital_usd)
    ):
        return Rejected(sym, side, "风控配置参数包含非有限数值 (NaN/Inf)，Fail-Closed 拒单")
    for o in state.open_orders:
        if not (_is_finite_num(o.quantity) and _is_finite_num(o.limit_price)):
            return Rejected(sym, side, f"在途挂单 {o.order_id} 包含非有限数值 (NaN/Inf)，Fail-Closed 拒单")
    for p_sym, p in state.positions.items():
        if not (_is_finite_num(p.quantity) and _is_finite_num(p.avg_price) and _is_finite_num(p.market_value)):
            return Rejected(sym, side, f"持仓 {p_sym} 包含非有限数值 (NaN/Inf)，Fail-Closed 拒单")

    if state.kill_switch_active and side == "BUY":
        return Rejected(sym, side, "紧急停止开关 (KILL_SWITCH) 已激活，禁止开新仓")

    is_crypto = is_crypto_symbol(sym)
    sess_mode = normalize_us_session_mode(getattr(settings, "us_session_mode", "regular"), default="regular")
    phase = "crypto_24_7" if is_crypto else us_session_phase(state.now)

    if not is_crypto and not settings.allow_extended_hours_orders:
        if sess_mode == "regular":
            if phase != "regular":
                return Rejected(sym, side, "当前不在美东常规交易时段 (09:30–16:00)，禁止下单")
        elif not is_us_session_open(state.now, sess_mode):
            if phase == "maintenance":
                return Rejected(sym, side, "当前处于美股每日清算维护窗 (20:00–21:00 ET)，禁止下单")
            return Rejected(sym, side, f"当前处于美股休市时段 ({phase})，禁止下单")

    is_non_rth_us = (not is_crypto) and (phase in {"pre_market", "after_hours", "overnight"})
    if (
        not is_crypto
        and side == "BUY"
        and sess_mode != "regular"
        and bool(getattr(settings, "extended_auction_buffer_enabled", True))
        and is_us_auction_buffer(state.now)
    ):
        return Rejected(sym, side, "当前处于美股开/收盘集合竞价尖刺缓冲期，暂停开新仓")

    if any(o.symbol == sym and o.side == side for o in state.open_orders):
        return Rejected(sym, side, f"{sym} 已存在同向未成交委托")

    quote = intent.quote
    if (
        quote is None
        or not isinstance(quote.bid, (int, float))
        or isinstance(quote.bid, bool)
        or not isinstance(quote.ask, (int, float))
        or isinstance(quote.ask, bool)
        or not math.isfinite(quote.bid)
        or not math.isfinite(quote.ask)
        or quote.bid <= 0
        or quote.ask <= 0
        or quote.ask < quote.bid
    ):
        return Rejected(sym, side, f"{sym} 缺少有效买卖盘报价")

    age = quote.age_seconds(state.now)
    if not math.isfinite(age) or age > settings.max_quote_age_s or age < -5.0:
        return Rejected(sym, side, f"{sym} 报价已过期 ({age:.1f}s)")

    if is_non_rth_us and not settings.allow_extended_hours_orders:
        phase_spread_cap = (
            float(getattr(settings, "overnight_max_spread_bps", 50.0))
            if phase == "overnight"
            else float(getattr(settings, "extended_max_spread_bps", 35.0))
        )
        base_spread_limit = min(float(settings.max_spread_bps), phase_spread_cap)
    else:
        base_spread_limit = float(settings.max_spread_bps)
    spread_limit = base_spread_limit if side == "BUY" else max(base_spread_limit * 2.0, 50.0)
    # 保护性平仓 SELL 或 KILL_SWITCH 激活下的 SELL 豁免宽点差拦截，防止闪崩锁死止损出逃；BUY 仍严格拦截。
    exempt_sell_spread = side == "SELL"
    if not exempt_sell_spread and (not math.isfinite(quote.spread_bps) or quote.spread_bps > spread_limit):
        return Rejected(sym, side, f"{sym} 买卖点差过大 ({quote.spread_bps:.1f} bps)")

    mid = quote.mid
    if not math.isfinite(mid) or mid <= 0:
        return Rejected(sym, side, f"{sym} 中间价无效")

    if side == "BUY":
        # 仅对开新仓 (BUY) 启用 last 脏价/盘口冲突与参考价跳变拦截；保护性平仓 (SELL) 绝不被滞后 last 成交价阻拦
        if (
            not isinstance(quote.last, (int, float))
            or isinstance(quote.last, bool)
            or not math.isfinite(quote.last)
        ):
            return Rejected(sym, side, f"{sym} 最新价无效，禁止开新仓")

        if quote.last > 0 and settings.max_quote_last_mid_conflict_pct > 0:
            conflict_pct = abs(quote.last - mid) / mid * 100.0
            if conflict_pct > settings.max_quote_last_mid_conflict_pct:
                return Rejected(
                    sym,
                    side,
                    f"{sym} 盘口中间价与最新价严重冲突 ({conflict_pct:.2f}%)，疑似脏价，禁止开新仓",
                )

        if (
            intent.reference_price is not None
            and not isinstance(intent.reference_price, bool)
            and math.isfinite(intent.reference_price)
            and intent.reference_price > 0
            and settings.max_price_jump_pct > 0
        ):
            jump_pct = (mid - intent.reference_price) / intent.reference_price * 100.0
            if abs(jump_pct) > settings.max_price_jump_pct:
                return Rejected(
                    sym,
                    side,
                    f"{sym} 报价较参考价异常跳变 ({jump_pct:+.1f}%)，疑似脏价/除权异动，禁止开新仓",
                )
        if settings.max_orders_per_day > 0 and state.orders_today >= settings.max_orders_per_day:
            return Rejected(sym, side, f"已达到每日最大下单次数上限 ({settings.max_orders_per_day})")

        if state.daily_pnl <= -abs(settings.daily_loss_limit_usd):
            return Rejected(sym, side, f"当日亏损 ({state.daily_pnl:.2f} USD) 已触及停机线")

        held_sym = state.positions.get(sym)
        has_active_pos = held_sym is not None and float(held_sym.quantity) > 1e-6
        if has_active_pos and not intent.allow_topup:
            return Rejected(sym, side, f"{sym} 已有持仓，禁止重复开仓")

        active_pos_syms = {s for s, p in state.positions.items() if p.quantity > 1e-6}
        pending_buy_syms = {o.symbol for o in state.open_orders if o.side == "BUY"}
        if len(active_pos_syms | pending_buy_syms | {sym}) > settings.max_positions:
            return Rejected(sym, side, f"持仓数已达上限 ({settings.max_positions})")

        light = state.llm_lights.get(sym, "missing")
        if settings.llm_required and settings.strategy_mode not in _PURE_MATH_NO_LLM_STRATEGIES:
            if not state.llm_fresh:
                return Rejected(sym, side, "LLM 风险评估已过期或不可用，禁止开新仓")
            if light == "red":
                return Rejected(sym, side, f"{sym} 处于 LLM 风险红灯，禁止开新仓")
            if light not in {"green", "yellow"}:
                return Rejected(sym, side, f"{sym} 缺少有效 LLM 风险评估 ({light})")

        price_dec = 2 if quote.ask >= 1.0 else (4 if quote.ask >= 0.01 else 8)
        eff_offset_bps = (
            min(float(settings.limit_offset_bps), float(getattr(settings, "extended_limit_offset_bps", 2.0)))
            if (is_non_rth_us and not settings.allow_extended_hours_orders)
            else float(settings.limit_offset_bps)
        )
        limit_price = round(quote.ask * (1.0 + eff_offset_bps / 10_000.0), price_dec)
        if limit_price <= 0:
            return Rejected(sym, side, "计算限价无效 (<= 0)")
        dev_pct = abs(limit_price - mid) / mid * 100.0
        if dev_pct > settings.max_limit_deviation_pct:
            return Rejected(sym, side, f"限价偏离中间价 {dev_pct:.2f}% 超限")

        is_defensive_leg = (
            settings.strategy_mode in _DEFENSIVE_FULL_CAP_STRATEGIES
            and sym == settings.defensive_symbol
        )
        pos_pct = 1.0 if is_defensive_leg else settings.max_position_pct
        session_scale = (
            us_session_position_scale(phase, settings)
            if (is_non_rth_us and not settings.allow_extended_hours_orders)
            else 1.0
        )
        # 硬锁：仅 paper 模式允许 >1.0 模拟顺风杠杆，非 paper 模式一律强制锁死 1.0x 纯现金
        eff_lev = (
            float(state.max_gross_leverage)
            if (settings.mode == "paper" and float(state.max_gross_leverage) > 1.0)
            else 1.0
        )

        cur_equity = state.equity
        if not math.isfinite(cur_equity) or cur_equity <= 0.0:
            return Rejected(sym, side, f"账户净值无效或已归零 ({cur_equity})，禁止开新仓")

        current_pos_notional = float(held_sym.quantity) * mid if has_active_pos else 0.0
        if eff_lev <= 1.0 + 1e-9:
            base_eq = cur_equity
            target_pos_cap = base_eq * pos_pct * session_scale
            if light == "yellow" and settings.llm_required and settings.strategy_mode not in _PURE_MATH_NO_LLM_STRATEGIES:
                target_pos_cap *= 0.5
            max_pos_notional = (
                max(0.0, target_pos_cap - current_pos_notional)
                if intent.allow_topup
                else target_pos_cap
            )
            avail_cash = max(0.0, float(state.cash) - state.open_buy_notional)
            eff_max_order = settings.max_order_notional_usd
            allowed_cap = min(eff_max_order, max_pos_notional, avail_cash)
            final_bp_limit = avail_cash
        else:
            base_eq = max(cur_equity, settings.capital_usd)
            target_pos_cap = base_eq * pos_pct * eff_lev * session_scale
            if light == "yellow" and settings.llm_required and settings.strategy_mode not in _PURE_MATH_NO_LLM_STRATEGIES:
                target_pos_cap *= 0.5
            max_pos_notional = max(0.0, target_pos_cap - current_pos_notional)
            buying_power = max(
                0.0,
                cur_equity * eff_lev - float(state.gross_position_notional) - state.open_buy_notional,
            )
            eff_max_order = max(settings.max_order_notional_usd, base_eq * pos_pct * eff_lev)
            allowed_cap = min(eff_max_order, max_pos_notional, buying_power)
            final_bp_limit = buying_power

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
        if notional > final_bp_limit + 1e-6 or notional > eff_max_order + 1e-6:
            msg = (
                f"实际委托金额 ${notional:.2f} 超出购买力或单笔上限"
                if eff_lev > 1.0 + 1e-9
                else f"实际委托金额 ${notional:.2f} 超出现金或单笔上限"
            )
            return Rejected(sym, side, msg)

        return Approved(
            symbol=sym,
            side="BUY",
            quantity=qty,
            limit_price=limit_price,
            notional_usd=notional,
            reason=intent.reason,
            session_phase=phase,
        )

    # SELL 路径：绝不做空；卖出永不受 LLM 红灯/过期阻拦
    held = state.positions.get(sym)
    if held is None or held.quantity <= 1e-6:
        return Rejected(sym, side, f"未持有 {sym}，严禁裸卖空")

    if intent.sell_quantity is not None:
        if not _is_finite_num(intent.sell_quantity) or float(intent.sell_quantity) <= 0:
            return Rejected(sym, side, "卖出数量必须为有限正数 (> 0)")
        req_qty = min(held.quantity, float(intent.sell_quantity))
    else:
        req_qty = float(intent.desired_quantity) if intent.desired_quantity > 0 else held.quantity
        if req_qty > held.quantity + 1e-6:
            return Rejected(sym, side, f"卖出数量 {req_qty} 超过持仓 {held.quantity}，严禁做空")
    if not settings.allow_fractional:
        qty = float(math.floor(min(req_qty, held.quantity) + 1e-9))
    else:
        scale = 10 ** settings.qty_decimals
        qty = min(held.quantity, math.floor(min(req_qty, held.quantity) * scale + 1e-9) / scale)
    if qty <= 0:
        return Rejected(sym, side, "卖出数量必须大于 0")

    sell_price_dec = 2 if quote.bid >= 1.0 else (4 if quote.bid >= 0.01 else 8)
    limit_price = round(quote.bid * (1.0 - settings.limit_offset_bps / 10_000.0), sell_price_dec)
    if limit_price <= 0:
        return Rejected(sym, side, "卖出计算限价无效 (<= 0)")
    dev_pct = abs(limit_price - mid) / mid * 100.0
    eff_sell_spread = (
        max(spread_limit, quote.spread_bps)
        if math.isfinite(quote.spread_bps) and quote.spread_bps > 0
        else spread_limit
    )
    sell_max_dev_pct = max(
        settings.max_limit_deviation_pct,
        eff_sell_spread / 200.0 + settings.limit_offset_bps / 100.0 + 0.05,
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
        session_phase=phase,
    )
