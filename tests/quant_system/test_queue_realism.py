"""执行真实性回归：队列感知撮合的浮点容差、击穿按主动流量封顶、零流量保守持有与指标汇总。

这些测试锁定 docs/EXECUTION_REALISM.md 里声明的模型假设，防止回测/演示悄悄退回
"触价即成交" 或 "击穿即全额成交" 的高估行为。
"""

from __future__ import annotations

import pytest

from quant_system.prism_core.pulse_kernel.queue_sim_engine import (
    QueueAwarePerpSimulator,
    summarize_fill_events,
)


def test_bar_touch_within_float_tolerance_is_touch_not_breach() -> None:
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=3.0)
    order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=50_000.0,
        order_notional_usd=2_000.0,
        queue_ahead_usd=0.0,
    )

    # low 比 limit 低 1e-12，但落在相对容差内 -> 视为触价，不触发逆向惩罚
    events = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_200.0,
        low=50_000.0 - 1e-12,
        aggressive_sell_notional_usd=500.0,
    )

    assert len(events) == 1
    assert events[0].reason == "BAR_TOUCH_QUEUE_FILL"
    assert events[0].filled_delta_usd == pytest.approx(500.0)
    assert events[0].adverse_selection_bps == pytest.approx(0.0)
    assert order.status == "PARTIAL"


def test_bar_breach_fill_is_capped_by_aggressive_flow() -> None:
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=3.0)
    order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=50_000.0,
        order_notional_usd=20_000.0,
        queue_ahead_usd=30_000.0,
    )

    events = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_020.0,
        low=49_900.0,
        aggressive_sell_notional_usd=6_000.0,
    )

    assert len(events) == 1
    assert events[0].reason == "BAR_BREACH_ADVERSE_FILL"
    assert events[0].filled_delta_usd == pytest.approx(6_000.0)
    assert events[0].adverse_selection_bps >= 3.0
    assert events[0].queue_ahead_remaining_usd == pytest.approx(0.0)
    assert order.status == "PARTIAL"
    assert order.remaining_notional_usd == pytest.approx(14_000.0)


def test_bar_breach_without_aggressive_flow_holds_conservatively() -> None:
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=3.0)
    order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=50_000.0,
        order_notional_usd=5_000.0,
        queue_ahead_usd=0.0,
    )

    events = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_200.0,
        low=49_800.0,
        aggressive_sell_notional_usd=0.0,
    )

    assert len(events) == 1
    assert events[0].reason == "BAR_BREACH_HOLD_NO_FLOW"
    assert events[0].filled_delta_usd == pytest.approx(0.0)
    assert order.status == "OPEN"
    assert order.remaining_notional_usd == pytest.approx(5_000.0)


def test_sell_side_breach_is_capped_by_buy_flow() -> None:
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=2.5)
    order = sim.submit_maker_order(
        symbol="ETHUSDT",
        side="SELL",
        limit_price=3_000.0,
        order_notional_usd=9_000.0,
        queue_ahead_usd=1_000.0,
    )

    events = sim.on_bar_fill_check(
        symbol="ETHUSDT",
        high=3_030.0,
        low=2_990.0,
        aggressive_buy_notional_usd=4_000.0,
    )

    assert len(events) == 1
    assert events[0].reason == "BAR_BREACH_ADVERSE_FILL"
    assert events[0].filled_delta_usd == pytest.approx(4_000.0)
    assert events[0].adverse_selection_bps >= 2.5
    assert order.remaining_notional_usd == pytest.approx(5_000.0)


def test_summarize_fill_events_reports_execution_quality_metrics() -> None:
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=3.0)
    sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=50_000.0,
        order_notional_usd=20_000.0,
        queue_ahead_usd=0.0,
    )
    events: list = []
    events.extend(
        sim.on_bar_fill_check(
            symbol="BTCUSDT",
            high=50_100.0,
            low=49_900.0,
            aggressive_sell_notional_usd=4_000.0,
        )
    )
    events.extend(
        sim.on_bar_fill_check(
            symbol="BTCUSDT",
            high=50_100.0,
            low=49_900.0,
            aggressive_sell_notional_usd=6_000.0,
        )
    )

    summary = summarize_fill_events(events)

    assert summary["fill_count"] == 2
    assert summary["filled_notional_usd"] == pytest.approx(10_000.0)
    assert summary["weighted_adverse_selection_bps"] >= 3.0
    assert summary["hold_no_flow_count"] == 0
    assert summary["reasons"]["BAR_BREACH_ADVERSE_FILL"] == 2
