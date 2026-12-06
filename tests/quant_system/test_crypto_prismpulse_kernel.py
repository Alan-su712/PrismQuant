"""PrismPulse-Crypto 微结构事件流与队列撮合底层架构核心单元测试。"""

from __future__ import annotations

import math

import pytest

from quant_system.prism_core.pulse_kernel import (
    ContKukanovStoikovOFI,
    CryptoStrategyManifest,
    HawkesCascadeEstimator,
    MicrostructureReflexShield,
    OrderBookTopSnapshot,
    PrismPulseOrchestrator,
    QueueAwarePerpSimulator,
    RollingVPINTracker,
    compute_tiered_isolated_liq_price,
    estimate_funding_carry_apr,
)


def test_cks_ofi_exact_signs_and_zscore() -> None:
    """验证 Cont-Kukanov-Stoikov (2014) 买/卖一变化精确正负号与滚动 Z-Score 响应。"""
    ofi = ContKukanovStoikovOFI(window=10)

    # 第 1 帧初始化：e_t = 0, zscore = 0
    s0 = ofi.update(OrderBookTopSnapshot("BTCUSDT", 1000, 100.0, 5.0, 100.5, 5.0))
    assert s0.ofi == pytest.approx(0.0)
    assert s0.ofi_zscore == pytest.approx(0.0)

    # 第 2 帧：买一价上移 (100.0 -> 100.2, bid_sz=4.0 => +4.0), 卖一价上移 (100.5 -> 100.8 => -prev_ask_sz = -5.0)
    # e_t = +4.0 - (-5.0) = +9.0 (强买压)
    s1 = ofi.update(OrderBookTopSnapshot("BTCUSDT", 1100, 100.2, 4.0, 100.8, 3.0))
    assert s1.delta_bid == pytest.approx(4.0)
    assert s1.delta_ask == pytest.approx(-5.0)
    assert s1.ofi == pytest.approx(9.0)

    # 第 3 帧：买一价下移 (100.2 -> 99.9 => -4.0), 卖一价下移 (100.8 -> 100.4, ask_sz=6.0 => +6.0)
    # e_t = -4.0 - (+6.0) = -10.0 (强卖压)
    s2 = ofi.update(OrderBookTopSnapshot("BTCUSDT", 1200, 99.9, 2.0, 100.4, 6.0))
    assert s2.delta_bid == pytest.approx(-4.0)
    assert s2.delta_ask == pytest.approx(6.0)
    assert s2.ofi == pytest.approx(-10.0)

    # 第 4 帧：同价位买盘增厚 (+3.0), 卖盘撤单 (-2.0) => e_t = +5.0
    s3 = ofi.update(OrderBookTopSnapshot("BTCUSDT", 1300, 99.9, 5.0, 100.4, 4.0))
    assert s3.ofi == pytest.approx(5.0)

    # 连续几帧小幅对称噪音，再注入极端买方扫单冲击，Z-Score 应显著为正
    for idx in range(6):
        bid_sz = 5.0 + (0.2 if idx % 2 == 0 else 0.0)
        ask_sz = 4.0 + (0.2 if idx % 2 == 1 else 0.0)
        ofi.update(OrderBookTopSnapshot("BTCUSDT", 1400 + idx * 100, 99.9, bid_sz, 100.4, ask_sz))

    shock = ofi.update(OrderBookTopSnapshot("BTCUSDT", 2500, 100.6, 25.0, 101.2, 1.0))
    # bid 上移 (+25.0), ask 上移 (-4.2) => +29.2
    assert shock.ofi > 25.0
    assert shock.ofi_zscore > 2.0


def test_unidirectional_sweep_triggers_vpin_and_hawkes_shield() -> None:
    """验证均衡成交低毒不触发护盾，而单边扫单立即触发 VPIN + Hawkes 逆向选择护盾。"""
    shield = MicrostructureReflexShield(
        vpin_bucket_notional_usd=10_000.0,
        vpin_num_buckets=6,
        hawkes_mu=0.2,
        hawkes_alpha=0.8,
        hawkes_beta=1.5,
        vpin_threshold=0.72,
        hawkes_threshold=2.2,
        spread_threshold_bps=15.0,
        base_maker_offset_bps=1.5,
    )

    # 先注入正常紧点差盘口与双向均衡成交 (50% 买 / 50% 卖)
    diag = shield.on_book_snapshot(
        OrderBookTopSnapshot("ETHUSDT", 1000, 2999.8, 10.0, 3000.2, 10.0)
    )
    assert diag.spread_bps < 2.0
    for i in range(6):
        ts = 2000 + i * 2000
        shield.on_trade("ETHUSDT", ts, 3000.0, 5_000.0 / 3000.0, is_buyer_maker=False)
        diag = shield.on_trade("ETHUSDT", ts + 100, 3000.0, 5_000.0 / 3000.0, is_buyer_maker=True)

    assert diag.vpin_toxicity < 0.15
    assert not diag.shield_active
    assert diag.recommended_maker_offset_bps < 4.0
    base_offset = diag.recommended_maker_offset_bps

    # 短时间内连续大额单边主动买扫单 (10ms 间隔，累计 70,000 USD 填满 7 个全买桶)
    for k in range(7):
        diag = shield.on_trade(
            "ETHUSDT",
            timestamp_ms=20_000 + k * 10,
            price=3005.0,
            size=10_000.0 / 3005.0,
            is_buyer_maker=False,
        )

    assert diag.vpin_toxicity >= 0.72
    assert diag.hawkes_intensity >= 2.2
    assert diag.shield_active is True
    assert diag.regime_hint == "TOXIC_CASCADE_SHIELD"
    assert diag.recommended_maker_offset_bps > base_offset + 5.0

    # 验证 Hawkes 强度按指数核衰减公式精确演化
    hawkes = HawkesCascadeEstimator(mu=0.2, alpha=0.8, beta=1.5)
    lam0 = hawkes.update(1000, shock_weight=1.0)
    assert lam0 == pytest.approx(1.0)
    lam1 = hawkes.decay_to(2000)  # dt = 1.0s
    expected = 0.2 + (1.0 - 0.2) * math.exp(-1.5 * 1.0)
    assert lam1 == pytest.approx(expected)


def test_spread_widening_and_vpin_bounds() -> None:
    """验证极端点差独立触发护盾，且 VPIN 严格保持在 [0.0, 1.0] 边界内。"""
    tracker = RollingVPINTracker(bucket_notional_usd=5_000.0, num_buckets=4)
    val = tracker.on_trade(price=100.0, size=1_000.0, side="BUY")  # 单笔 100,000 跨 20 个桶
    assert tracker.completed_bucket_count == 4
    assert 0.0 <= val <= 1.0
    assert val == pytest.approx(1.0)

    shield = MicrostructureReflexShield(spread_threshold_bps=12.0)
    diag = shield.on_book_snapshot(
        OrderBookTopSnapshot("SOLUSDT", 1000, 100.0, 10.0, 100.25, 10.0)  # ~24.97 bps
    )
    assert diag.spread_bps > 20.0
    assert diag.shield_active is True
    assert diag.regime_hint == "WIDE_SPREAD_ILLIQUID"


def test_queue_position_aware_matching_no_false_fill_before_queue_cleared() -> None:
    """验证队列排位未消化前触价绝不虚假成交，消化后精确部分/全部成交，击穿则带逆向惩罚成交。"""
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=3.0)

    # 挂限价买单：limit=50000, 名义 20,000 USD, 前方排队 30,000 USD
    buy_order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=50_000.0,
        order_notional_usd=20_000.0,
        queue_ahead_usd=30_000.0,
    )

    # Bar 1: K 线刚好触及 limit_price (low == 50000), 但卖方主动成交仅 18,000 < 30,000
    ev1 = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_200.0,
        low=50_000.0,
        aggressive_sell_notional_usd=18_000.0,
    )
    assert len(ev1) == 1
    assert ev1[0].filled_delta_usd == pytest.approx(0.0)
    assert ev1[0].queue_ahead_remaining_usd == pytest.approx(12_000.0)
    assert buy_order.filled_notional_usd == pytest.approx(0.0)
    assert buy_order.status == "OPEN"

    # Bar 2: 再次触价 low == 50000, 卖方主动成交 20,000 -> 先耗尽剩余 12,000 队列，溢出 8,000 部分成交
    ev2 = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_100.0,
        low=50_000.0,
        aggressive_sell_notional_usd=20_000.0,
    )
    assert ev2[0].filled_delta_usd == pytest.approx(8_000.0)
    assert ev2[0].queue_ahead_remaining_usd == pytest.approx(0.0)
    assert ev2[0].adverse_selection_bps == pytest.approx(0.0)
    assert buy_order.remaining_notional_usd == pytest.approx(12_000.0)
    assert buy_order.status == "PARTIAL"

    # Bar 3: 价格直接向下击穿买限价 (low < 50000) -> 受可用主动卖流 5,000 约束仅部分成交，并施加逆向选择惩罚
    ev3 = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_020.0,
        low=49_900.0,  # 向下击穿 20 bps
        aggressive_sell_notional_usd=5_000.0,
    )
    assert ev3[0].filled_delta_usd == pytest.approx(5_000.0)
    assert ev3[0].adverse_selection_bps >= 3.0
    assert ev3[0].queue_ahead_remaining_usd == pytest.approx(0.0)
    assert buy_order.status == "PARTIAL"
    assert buy_order.remaining_notional_usd == pytest.approx(7_000.0)

    # Bar 4: 剩余 7,000 由下一根 K 线的主动卖流成交，订单完成
    ev4 = sim.on_bar_fill_check(
        symbol="BTCUSDT",
        high=50_010.0,
        low=49_880.0,
        aggressive_sell_notional_usd=7_000.0,
    )
    assert ev4[0].filled_delta_usd == pytest.approx(7_000.0)
    assert buy_order.status == "FILLED"
    assert buy_order.remaining_notional_usd == pytest.approx(0.0)

    # 另测逐笔流对卖单的队列消化逻辑
    sell_order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="SELL",
        limit_price=50_500.0,
        order_notional_usd=10_000.0,
        queue_ahead_usd=15_000.0,
    )
    t1 = sim.on_trade_flow(
        symbol="BTCUSDT",
        trade_price=50_500.0,
        trade_notional_usd=10_000.0,
        taker_side="BUY",
    )
    assert t1[0].filled_delta_usd == pytest.approx(0.0)
    assert sell_order.queue_ahead_usd == pytest.approx(5_000.0)

    t2 = sim.on_trade_flow(
        symbol="BTCUSDT",
        trade_price=50_500.0,
        trade_notional_usd=12_000.0,
        taker_side="BUY",
    )
    assert t2[0].filled_delta_usd == pytest.approx(7_000.0)
    assert sell_order.status == "PARTIAL"


def test_tiered_mmr_liquidation_distance_convergence_and_funding_carry_apr() -> None:
    """验证大仓位下阶梯 MMR 自动上调导致强平距离向开仓价收敛，以及资金费率套利净收益计算。"""
    entry = 60_000.0
    leverage = 10.0

    # 多头：名义仓位从 20k -> 600k -> 8M，强平价应严格单调升高（距离开仓价越来越近）
    liq_long_small = compute_tiered_isolated_liq_price(entry, "LONG", 20_000.0, leverage)
    liq_long_mid = compute_tiered_isolated_liq_price(entry, "LONG", 600_000.0, leverage)
    liq_long_large = compute_tiered_isolated_liq_price(entry, "LONG", 8_000_000.0, leverage)

    assert 0.0 < liq_long_small < liq_long_mid < liq_long_large < entry
    assert (entry - liq_long_large) < (entry - liq_long_small)

    # 空头：名义仓位越大，强平价应严格单调降低（距离开仓价越来越近）
    liq_short_small = compute_tiered_isolated_liq_price(entry, "SHORT", 20_000.0, leverage)
    liq_short_mid = compute_tiered_isolated_liq_price(entry, "SHORT", 600_000.0, leverage)
    liq_short_large = compute_tiered_isolated_liq_price(entry, "SHORT", 8_000_000.0, leverage)

    assert entry < liq_short_large < liq_short_mid < liq_short_small

    # 8h 资金费率 0.03% => 毛 APR = 32.85%, 紧点差净 APR 应显著高于宽点差
    tight_apr = estimate_funding_carry_apr(funding_rate_8h_pct=0.03, spread_bps=1.5, maker_fee_bps=2.0)
    wide_apr = estimate_funding_carry_apr(funding_rate_8h_pct=0.03, spread_bps=25.0, maker_fee_bps=2.0)
    assert tight_apr > 25.0
    assert tight_apr > wide_apr


def test_orchestrator_routes_to_carry_harvest_in_high_funding_chop() -> None:
    """验证低效震荡且高资金费率时，Orchestrator 自动将主力预算切换至 Carry Harvest 引擎。"""
    shield = MicrostructureReflexShield()
    diag = shield.on_book_snapshot(
        OrderBookTopSnapshot("BTCUSDT", 1000, 60_000.0, 5.0, 60_002.0, 5.0)
    )
    assert diag.shield_active is False

    orch = PrismPulseOrchestrator(CryptoStrategyManifest())
    plan = orch.allocate(
        diag,
        ker_15m=0.16,  # < 0.24 低效震荡
        annualized_funding_pct=28.0,  # >= 18.0 高资金费率
        current_dd_pct=1.0,
    )

    assert plan.execution_tactic == "CARRY_HARVEST"
    assert plan.funding_carry_budget_pct >= 60.0
    assert plan.directional_budget_pct == pytest.approx(0.0)
    assert (
        plan.directional_budget_pct + plan.funding_carry_budget_pct + plan.cash_reserve_pct
    ) == pytest.approx(100.0)

    # 负极端资金费率同样应支持反向 Carry Harvesting
    neg_plan = orch.allocate(
        diag,
        ker_15m=0.18,
        annualized_funding_pct=-24.0,
        current_dd_pct=0.0,
    )
    assert neg_plan.execution_tactic == "CARRY_HARVEST"
    assert neg_plan.funding_carry_budget_pct >= 60.0


def test_orchestrator_trend_convexity_and_shield_override_priority() -> None:
    """验证高趋势低毒集中方向性凸性预算，以及微结构护盾与回撤熔断的最高优先级覆盖。"""
    shield = MicrostructureReflexShield(
        vpin_bucket_notional_usd=10_000.0,
        vpin_num_buckets=4,
        vpin_threshold=0.72,
    )
    calm_diag = shield.on_book_snapshot(
        OrderBookTopSnapshot("SOLUSDT", 1000, 150.0, 100.0, 150.02, 100.0)
    )
    orch = PrismPulseOrchestrator()

    # 高趋势效率 + 低微结构毒性 => 主力集中至 Alpha-X 方向性凸性
    trend_plan = orch.allocate(
        calm_diag,
        ker_15m=0.65,
        annualized_funding_pct=10.0,
        current_dd_pct=0.5,
    )
    assert trend_plan.execution_tactic == "MAKER_POST_ONLY"
    assert trend_plan.directional_budget_pct >= 60.0
    assert trend_plan.directional_budget_pct > trend_plan.funding_carry_budget_pct
    assert (
        trend_plan.directional_budget_pct
        + trend_plan.funding_carry_budget_pct
        + trend_plan.cash_reserve_pct
    ) == pytest.approx(100.0)

    # 注入单边毒流激活护盾后，即使 KER 很高也必须强制退防到 WIDEN_QUOTES_SHIELD
    for i in range(5):
        toxic_diag = shield.on_trade(
            "SOLUSDT",
            timestamp_ms=2000 + i * 20,
            price=150.5,
            size=10_000.0 / 150.5,
            side="SELL",
        )
    assert toxic_diag.shield_active is True

    shield_plan = orch.allocate(
        toxic_diag,
        ker_15m=0.75,
        annualized_funding_pct=30.0,
        current_dd_pct=1.0,
    )
    assert shield_plan.execution_tactic == "WIDEN_QUOTES_SHIELD"
    assert shield_plan.directional_budget_pct <= 10.0
    assert shield_plan.maker_offset_bps > trend_plan.maker_offset_bps
    assert shield_plan.cash_reserve_pct >= 70.0
    assert (
        shield_plan.directional_budget_pct
        + shield_plan.funding_carry_budget_pct
        + shield_plan.cash_reserve_pct
    ) == pytest.approx(100.0)

    # 回撤触及硬停机线 => 100% 现金防御垫
    halt_plan = orch.allocate(
        calm_diag,
        ker_15m=0.70,
        annualized_funding_pct=25.0,
        current_dd_pct=12.5,
    )
    assert halt_plan.execution_tactic == "DEFENSIVE_FLAT"
    assert halt_plan.directional_budget_pct == pytest.approx(0.0)
    assert halt_plan.funding_carry_budget_pct == pytest.approx(0.0)
    assert halt_plan.cash_reserve_pct == pytest.approx(100.0)
