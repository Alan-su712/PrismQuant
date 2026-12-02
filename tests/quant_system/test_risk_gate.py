"""硬风控闸门全规则拒绝/放行测试。"""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta

from quant_system.broker.base import OpenOrder, Position, Quote
from quant_system.calendar import ET
from quant_system.config import Settings
from quant_system.risk.gate import Approved, OrderIntent, Rejected, RiskState, check_order


def _now() -> datetime:
    return datetime(2026, 11, 19, 10, 30, tzinfo=ET)


def _quote(sym: str = "SPY", bid: float = 99.98, ask: float = 100.02, age_s: float = 2.0) -> Quote:
    return Quote(
        symbol=sym,
        bid=bid,
        ask=ask,
        last=(bid + ask) / 2,
        timestamp=_now() - timedelta(seconds=age_s),
    )


def _state(**overrides) -> RiskState:
    base = RiskState(
        now=_now(),
        kill_switch_active=False,
        cash=100.0,
        positions={},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green", "QQQ": "green"},
    )
    return RiskState(**{**base.__dict__, **overrides})


def test_risk_gate_all_rules():
    cfg = Settings()
    buy_intent = OrderIntent(symbol="SPY", side="BUY", quote=_quote(), desired_notional=50.0, reason="trend")

    # 正常放行（支持碎股）
    res = check_order(buy_intent, _state(), cfg)
    assert isinstance(res, Approved)
    assert res.quantity == int(50.0 / res.limit_price * 10_000) / 10_000
    assert res.notional_usd <= 50.0

    # 1. KILL_SWITCH：严格阻断一切 BUY 开仓与无仓裸卖空，但放行已有持仓的保护性 SELL 平仓止损
    assert isinstance(check_order(buy_intent, _state(kill_switch_active=True), cfg), Rejected)
    ks_pos_state = _state(kill_switch_active=True, positions={"SPY": Position("SPY", 0.5, 100.0)})
    assert isinstance(
        check_order(OrderIntent("SPY", "SELL", _quote(), desired_quantity=0.5, reason="emergency_stop"), ks_pos_state, cfg),
        Approved,
    )
    assert isinstance(
        check_order(OrderIntent("QQQ", "SELL", _quote("QQQ"), desired_quantity=0.5, reason="naked_short"), ks_pos_state, cfg),
        Rejected,
    )

    # 2. 非交易时段（周末/夜盘）
    night = datetime(2026, 11, 19, 20, 0, tzinfo=ET)
    night_q = Quote("SPY", 99.98, 100.02, 100.0, night)
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", night_q, desired_notional=50.0), _state(now=night), cfg),
        Rejected,
    )

    # 3. 当日亏损线禁止 BUY，但允许 SELL 止损
    loss_state = _state(daily_pnl=-5.0, positions={"SPY": Position("SPY", 0.5, 100.0)})
    assert isinstance(check_order(buy_intent, loss_state, cfg), Rejected)
    sell_intent = OrderIntent("SPY", "SELL", _quote(), desired_quantity=0.5, reason="stop")
    assert isinstance(check_order(sell_intent, loss_state, cfg), Approved)

    # 4. 每日下单次数默认 0=不限；显式设置正数上限时仅限制 BUY，不阻拦持仓止损/平仓 SELL
    max_orders_state = _state(orders_today=200, positions={"SPY": Position("SPY", 0.5, 100.0)})
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", _quote("QQQ"), desired_notional=50.0), max_orders_state, cfg), Approved)
    capped_cfg = replace(cfg, max_orders_per_day=8)
    capped_state = _state(orders_today=8, positions={"SPY": Position("SPY", 0.5, 100.0)})
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", _quote("QQQ"), desired_notional=50.0), capped_state, capped_cfg), Rejected)
    assert isinstance(check_order(sell_intent, capped_state, capped_cfg), Approved)

    # 5. 最大持仓数上限
    full_pos = {
        "QQQ": Position("QQQ", 0.1, 400.0),
        "IWM": Position("IWM", 0.2, 200.0),
    }
    assert isinstance(check_order(buy_intent, _state(positions=full_pos), cfg), Rejected)

    # 6. 报价过期与点差过大
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", _quote(age_s=20.0), desired_notional=50.0), _state(), cfg),
        Rejected,
    )
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", _quote(bid=99.0, ask=101.0), desired_notional=50.0), _state(), cfg),
        Rejected,
    )

    # 7. 金额超过单笔上限或低于 $1
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", _quote(), desired_notional=80.0), _state(), cfg),
        Rejected,
    )
    assert isinstance(
        check_order(OrderIntent("SPY", "BUY", _quote(), desired_notional=0.5), _state(), cfg),
        Rejected,
    )

    # 8. 严禁裸卖空或超额卖出
    assert isinstance(check_order(sell_intent, _state(), cfg), Rejected)
    over_sell = OrderIntent("SPY", "SELL", _quote(), desired_quantity=1.0)
    assert isinstance(
        check_order(over_sell, _state(positions={"SPY": Position("SPY", 0.5, 100.0)}), cfg),
        Rejected,
    )

    # 9. LLM 红灯 / 过期禁止 BUY，但绝不阻拦 SELL
    red_state = _state(llm_lights={"SPY": "red"}, positions={"SPY": Position("SPY", 0.5, 100.0)})
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", _quote("QQQ"), desired_notional=50.0), _state(llm_lights={"QQQ": "red"}), cfg), Rejected)
    assert isinstance(check_order(OrderIntent("QQQ", "BUY", _quote("QQQ"), desired_notional=50.0), _state(llm_fresh=False), cfg), Rejected)
    assert isinstance(check_order(sell_intent, red_state, cfg), Approved)

    # 10. 已有同向挂单拦截
    dup_order = [OpenOrder("O1", "SPY", "BUY", 0.2, 0.0, 100.0, "WORKING", _now())]
    assert isinstance(check_order(buy_intent, _state(open_orders=dup_order), cfg), Rejected)

    # 11. 暴跌期间宽点差（例如 36 bps）拦 BUY，但放行止损 SELL（不把持仓锁死在暴跌股里）
    wide_q = _quote(bid=99.82, ask=100.18)  # 36 bps
    assert isinstance(check_order(OrderIntent("SPY", "BUY", wide_q, desired_notional=50.0), _state(), cfg), Rejected)
    assert isinstance(
        check_order(
            OrderIntent("SPY", "SELL", wide_q, desired_quantity=0.5, reason="stop"),
            _state(positions={"SPY": Position("SPY", 0.5, 100.0)}),
            cfg,
        ),
        Approved,
    )

    # 12. alpha_stock_swing 暴跌 88 bps 点差下，SELL 限价偏离限制与放宽点差数学一致，绝不误拦止损单
    from quant_system.config import settings_for_strategy

    alpha_cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0)
    crash_q = _quote("NVDA", bid=99.56, ask=100.44)  # 88 bps
    assert isinstance(
        check_order(
            OrderIntent("NVDA", "BUY", crash_q, desired_notional=1000.0),
            _state(cash=10_000.0, llm_lights={"NVDA": "green"}),
            alpha_cfg,
        ),
        Rejected,
    )
    assert isinstance(
        check_order(
            OrderIntent("NVDA", "SELL", crash_q, desired_quantity=10.0, reason="hard_stop"),
            _state(cash=10_000.0, positions={"NVDA": Position("NVDA", 10.0, 110.0)}, llm_lights={"NVDA": "red"}),
            alpha_cfg,
        ),
        Approved,
    )
