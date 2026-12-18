"""Phase VII (B 路线 · Execution Alpha) Lane 1 离线单元测试。

覆盖：
1. Almgren & Chriss (2001) 闭式最优执行轨迹：TWAP 退化、urgency 单调前端加速、参与率封顶投影与守恒铁律；
2. Avellaneda-Stoikov × Cont-Kukanov-Stoikov OFI 五态动态挂单状态机全路径与 Post-Only 硬不变量网格压测；
3. cta_execution.plan_cta_execution_slices() 向后兼容性（standard 逐位不变）与 adaptive_as_ofi / 保护性止损铁律集成。
"""

from __future__ import annotations

import math

import pytest

from quant_system.research_os.adaptive_execution_policy import (
    MAX_SCHEDULE_SLICES,
    compute_adaptive_maker_quote,
    compute_almgren_chriss_schedule,
)
from quant_system.research_os.cta_execution import plan_cta_execution_slices

EXPECTED_QUOTE_KEYS = {
    "action",
    "post_only",
    "limit_price",
    "reservation_price",
    "mid_price",
    "spread_bps",
    "offset_from_bbo_ticks",
    "expected_fill_prob",
    "toxic_flow_detected",
    "crossed_book_detected",
    "reasons",
}


def test_almgren_chriss_urgency_zero_degenerates_to_uniform_twap() -> None:
    sched = compute_almgren_chriss_schedule(12_000.0, 6, sigma_bar=0.005, urgency=0.0)
    assert sched["ok"] is True
    assert sched["n_slices"] == 6
    assert sched["kappa"] == 0.0
    assert sched["front_load_ratio"] == pytest.approx(1.0, abs=1e-4)
    assert sched["slice_notionals"] == [2000.0] * 6
    assert round(sum(sched["slice_notionals"]), 2) == 12_000.0
    assert round(sum(sched["slice_weights"]), 6) == 1.0
    assert sched["remaining_trajectory"] == [12_000.0, 10_000.0, 8_000.0, 6_000.0, 4_000.0, 2_000.0, 0.0]


def test_almgren_chriss_urgency_monotonic_front_loading_and_conservation() -> None:
    urgencies = [0.0, 0.25, 0.5, 0.8, 1.0]
    kappas: list[float] = []
    fl_ratios: list[float] = []
    first_weights: list[float] = []

    for u in urgencies:
        res = compute_almgren_chriss_schedule(10_000.37, 6, sigma_bar=0.006, urgency=u, eta_bps=4.0, gamma_bps=1.5)
        assert res["ok"] is True
        assert res["n_slices"] == 6
        assert round(sum(res["slice_notionals"]), 2) == res["total_notional_usd"] == 10_000.37
        assert round(sum(res["slice_weights"]), 6) == 1.0
        traj = res["remaining_trajectory"]
        assert len(traj) == 7
        assert traj[0] == 10_000.37
        assert traj[-1] == 0.0
        for idx, notional_part in enumerate(res["slice_notionals"]):
            assert round(traj[idx] - traj[idx + 1], 2) == notional_part
        # 权重单调非递增（前端优先）
        for i in range(len(res["slice_weights"]) - 1):
            assert res["slice_weights"][i] >= res["slice_weights"][i + 1] - 1e-6

        kappas.append(res["kappa"])
        fl_ratios.append(res["front_load_ratio"])
        first_weights.append(res["slice_weights"][0])

    for i in range(len(urgencies) - 1):
        assert kappas[i] < kappas[i + 1]
        assert fl_ratios[i] < fl_ratios[i + 1]
        assert first_weights[i] < first_weights[i + 1]

    # 更高波动或更小临时冲击导致更强前端加速
    low_vol = compute_almgren_chriss_schedule(10_000.0, 6, sigma_bar=0.002, urgency=0.6)
    high_vol = compute_almgren_chriss_schedule(10_000.0, 6, sigma_bar=0.020, urgency=0.6)
    assert high_vol["kappa"] > low_vol["kappa"]
    assert high_vol["front_load_ratio"] > low_vol["front_load_ratio"]

    # 极端高波动无 sinh 上溢
    extreme = compute_almgren_chriss_schedule(50_000.0, 12, sigma_bar=0.5, urgency=1.0, eta_bps=0.5)
    assert extreme["ok"] is True
    assert math.isfinite(extreme["kappa"])
    assert round(sum(extreme["slice_notionals"]), 2) == 50_000.0
    assert round(sum(extreme["slice_weights"]), 6) == 1.0


def test_almgren_chriss_cap_projection_and_auto_expand_limit() -> None:
    # 1) 不需增片，仅封顶投影（首片原超 3000，被压平并向后重分配且总和精确守恒）
    capped = compute_almgren_chriss_schedule(
        10_000.0,
        4,
        sigma_bar=0.008,
        urgency=0.95,
        max_slice_notional_usd=3_000.0,
    )
    assert capped["n_slices"] == 4
    assert max(capped["slice_notionals"]) <= 3_000.0
    assert round(sum(capped["slice_notionals"]), 2) == 10_000.0
    assert round(sum(capped["slice_weights"]), 6) == 1.0

    # 2) 初始片数不足以容纳 cap，自动增片至满足要求（10000 / 2000 = 5 片）
    expanded = compute_almgren_chriss_schedule(
        10_000.0,
        3,
        sigma_bar=0.005,
        urgency=0.7,
        max_slice_notional_usd=2_000.0,
    )
    assert expanded["n_slices"] == 5
    assert max(expanded["slice_notionals"]) <= 2_000.0
    assert round(sum(expanded["slice_notionals"]), 2) == 10_000.0
    assert expanded["remaining_trajectory"][-1] == 0.0

    # 3) 超大单触及 24 片硬上限，不越界且依然精确守恒
    maxed = compute_almgren_chriss_schedule(
        100_000.0,
        4,
        sigma_bar=0.005,
        urgency=0.8,
        max_slice_notional_usd=1_000.0,
    )
    assert maxed["n_slices"] == MAX_SCHEDULE_SLICES == 24
    assert round(sum(maxed["slice_notionals"]), 2) == 100_000.0
    assert round(sum(maxed["slice_weights"]), 6) == 1.0

    # 4) 零名义防御
    zero = compute_almgren_chriss_schedule(0.0, 4, urgency=0.5)
    assert zero["total_notional_usd"] == 0.0
    assert zero["slice_notionals"] == [0.0, 0.0, 0.0, 0.0]
    assert round(sum(zero["slice_weights"]), 6) == 1.0


def test_adaptive_quote_state1_protective_ioc_always_bypasses() -> None:
    q_buy = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.2,
        ofi=-0.95,
        vpin=0.95,
        urgency=0.0,
        elapsed_steps=0,
        horizon_steps=10,
        is_protective_exit=True,
    )
    assert set(q_buy.keys()) == EXPECTED_QUOTE_KEYS
    assert q_buy["action"] == "PROTECTIVE_IOC"
    assert q_buy["post_only"] is False
    assert q_buy["limit_price"] == pytest.approx(100.2 * (1.0 + 5e-4), rel=1e-6)
    assert q_buy["reasons"] == ["protective_exit_bypass"]

    q_sell = compute_adaptive_maker_quote(
        side="SELL",
        bid=100.0,
        ask=100.2,
        ofi=0.95,
        vpin=0.95,
        urgency=0.0,
        is_protective_exit=True,
    )
    assert q_sell["action"] == "PROTECTIVE_IOC"
    assert q_sell["post_only"] is False
    assert q_sell["limit_price"] == pytest.approx(100.0 * (1.0 - 5e-4), rel=1e-6)
    assert q_sell["reasons"] == ["protective_exit_bypass"]


def test_adaptive_quote_state2_cross_ioc_terminal_and_runaway() -> None:
    # 尾部收敛防踏空（剩余步数 <= 1 且 remaining_ratio > 0.05）
    q_term_buy = compute_adaptive_maker_quote(
        side="BUY",
        bid=99.95,
        ask=100.05,
        remaining_ratio=0.30,
        elapsed_steps=5,
        horizon_steps=6,
        urgency=0.2,
    )
    assert q_term_buy["action"] == "CROSS_IOC"
    assert q_term_buy["post_only"] is False
    assert q_term_buy["limit_price"] == pytest.approx(100.05, abs=1e-6)

    q_term_sell = compute_adaptive_maker_quote(
        side="SELL",
        bid=99.95,
        ask=100.05,
        remaining_ratio=0.25,
        elapsed_steps=6,
        horizon_steps=6,
        urgency=0.2,
    )
    assert q_term_sell["action"] == "CROSS_IOC"
    assert q_term_sell["post_only"] is False
    assert q_term_sell["limit_price"] == pytest.approx(99.95, abs=1e-6)

    # 尾部但剩余比例 <= 0.05 时不强行跨盘口
    q_tiny_rem = compute_adaptive_maker_quote(
        side="BUY",
        bid=99.98,
        ask=100.02,
        remaining_ratio=0.04,
        elapsed_steps=5,
        horizon_steps=6,
        urgency=0.2,
    )
    assert q_tiny_rem["action"] != "CROSS_IOC"
    assert q_tiny_rem["post_only"] is True

    # 高紧迫 + 窄点差 (<= 6bps) + 顺向踏空压力 -> CROSS_IOC
    q_runaway = compute_adaptive_maker_quote(
        side="BUY",
        bid=99.98,
        ask=100.02,  # 4 bps <= 6 bps
        bid_depth_usd=90_000.0,
        ask_depth_usd=10_000.0,
        ofi=0.70,
        urgency=0.90,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_runaway["action"] == "CROSS_IOC"
    assert q_runaway["post_only"] is False
    assert q_runaway["limit_price"] == pytest.approx(100.02, abs=1e-6)

    # 若点差 > 6 bps，即使高紧迫+顺向踏空也不盲目跨大点差吃单
    q_wide_no_cross = compute_adaptive_maker_quote(
        side="BUY",
        bid=99.90,
        ask=100.10,  # 20 bps > 6 bps
        bid_depth_usd=90_000.0,
        ask_depth_usd=10_000.0,
        ofi=0.70,
        urgency=0.90,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_wide_no_cross["action"] == "IMPROVE_TICK"
    assert q_wide_no_cross["post_only"] is True
    assert q_wide_no_cross["limit_price"] < 100.10


def test_adaptive_quote_state3_step_back_defensive_toxic_flow() -> None:
    # 1) 高 VPIN 触发轻度退让
    q_vpin = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.1,
        tick_size=0.01,
        vpin=0.70,
        ofi=0.0,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_vpin["action"] == "STEP_BACK_DEFENSIVE"
    assert q_vpin["post_only"] is True
    assert q_vpin["toxic_flow_detected"] is True
    assert q_vpin["limit_price"] == pytest.approx(99.99, abs=1e-6)
    assert q_vpin["offset_from_bbo_ticks"] == pytest.approx(-1.0, abs=1e-4)

    # 2) 重度毒流（高 VPIN + 强逆向 OFI）退让 3 ticks
    q_heavy = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.1,
        tick_size=0.01,
        bid_depth_usd=10_000.0,
        ask_depth_usd=90_000.0,
        vpin=0.92,
        ofi=-0.90,
    )
    assert q_heavy["action"] == "STEP_BACK_DEFENSIVE"
    assert q_heavy["post_only"] is True
    assert q_heavy["limit_price"] == pytest.approx(99.97, abs=1e-6)
    assert q_heavy["offset_from_bbo_ticks"] == pytest.approx(-3.0, abs=1e-4)
    assert q_heavy["limit_price"] < q_vpin["limit_price"] < 100.0

    # 3) SELL 侧正 OFI 逆向毒流退让（高于 ask）
    q_sell_toxic = compute_adaptive_maker_quote(
        side="SELL",
        bid=100.0,
        ask=100.1,
        tick_size=0.01,
        bid_depth_usd=80_000.0,
        ask_depth_usd=20_000.0,
        ofi=0.65,
        vpin=0.2,
    )
    assert q_sell_toxic["action"] == "STEP_BACK_DEFENSIVE"
    assert q_sell_toxic["post_only"] is True
    assert q_sell_toxic["toxic_flow_detected"] is True
    assert q_sell_toxic["limit_price"] > 100.1
    assert q_sell_toxic["offset_from_bbo_ticks"] <= -1.0


def test_adaptive_quote_state4_improve_tick_and_post_only_guard() -> None:
    # 宽点差 (10 bps >= 4 bps) 且 spread=0.10 > 2*0.01，三种子条件分别触发 IMPROVE_TICK
    q_urg = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        urgency=0.50,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_urg["action"] == "IMPROVE_TICK"
    assert q_urg["post_only"] is True
    assert q_urg["limit_price"] == pytest.approx(100.01, abs=1e-6)
    assert q_urg["limit_price"] < 100.10
    assert q_urg["offset_from_bbo_ticks"] == pytest.approx(1.0, abs=1e-4)

    q_half = compute_adaptive_maker_quote(
        side="SELL",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        urgency=0.10,
        elapsed_steps=3,
        horizon_steps=6,
    )
    assert q_half["action"] == "IMPROVE_TICK"
    assert q_half["post_only"] is True
    assert q_half["limit_price"] == pytest.approx(100.09, abs=1e-6)
    assert q_half["limit_price"] > 100.0
    assert q_half["offset_from_bbo_ticks"] == pytest.approx(1.0, abs=1e-4)

    q_queue = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.01,
        bid_depth_usd=50_000.0,
        queue_ahead_usd=35_000.0,  # > 50000 * 0.6
        urgency=0.10,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_queue["action"] == "IMPROVE_TICK"
    assert q_queue["post_only"] is True
    assert q_queue["limit_price"] == pytest.approx(100.01, abs=1e-6)

    # 当 spread <= 2 * tick 时（即便 spread_bps >= 4.0），严禁 IMPROVE_TICK 跨盘口，必须回落 JOIN_BBO
    q_two_ticks = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.10,
        tick_size=0.05,  # spread == 2 * tick，不满足 > 2 * tick
        urgency=0.70,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_two_ticks["action"] == "JOIN_BBO"
    assert q_two_ticks["post_only"] is True
    assert q_two_ticks["limit_price"] == pytest.approx(100.0, abs=1e-6)


def test_adaptive_quote_state5_join_bbo_reservation_direction_and_edge_books() -> None:
    q_steady = compute_adaptive_maker_quote(
        side="BUY",
        bid=100.0,
        ask=100.02,  # 2 bps < 4 bps
        urgency=0.30,
        elapsed_steps=0,
        horizon_steps=6,
    )
    assert q_steady["action"] == "JOIN_BBO"
    assert q_steady["post_only"] is True
    assert q_steady["limit_price"] == pytest.approx(100.0, abs=1e-6)
    assert q_steady["offset_from_bbo_ticks"] == pytest.approx(0.0, abs=1e-4)

    # 验证保留价对 OFI 方向单调：正向 OFI 推高买方保留价，逆向 OFI 压低买方保留价
    q_pos_ofi = compute_adaptive_maker_quote(side="BUY", bid=100.0, ask=100.04, ofi=0.40, urgency=0.3)
    q_neg_ofi = compute_adaptive_maker_quote(side="BUY", bid=100.0, ask=100.04, ofi=-0.40, urgency=0.3)
    assert q_pos_ofi["reservation_price"] > q_neg_ofi["reservation_price"]

    # 反转倒挂盘口（bid > ask）：显式标记 crossed_book_detected=True 并采用保守 Post-Only 价格，绝不静默互换
    q_inverted = compute_adaptive_maker_quote(side="BUY", bid=100.10, ask=100.00, urgency=0.3)
    assert q_inverted["crossed_book_detected"] is True
    assert q_inverted["action"] == "STEP_BACK_DEFENSIVE"
    assert q_inverted["post_only"] is True
    assert q_inverted["limit_price"] < 100.00 < 100.10

    # 锁定盘口（bid == ask）与极低价币种同样严守 Post-Only 绝不跨盘口
    q_locked_buy = compute_adaptive_maker_quote(side="BUY", bid=0.00012, ask=0.00012, urgency=0.2)
    assert q_locked_buy["post_only"] is True
    assert q_locked_buy["limit_price"] < 0.00012

    q_locked_sell = compute_adaptive_maker_quote(side="SELL", bid=0.00012, ask=0.00012, urgency=0.2)
    assert q_locked_sell["post_only"] is True
    assert q_locked_sell["limit_price"] > 0.00012


def test_adaptive_quote_exhaustive_post_only_invariant_grid() -> None:
    """暴力网格核验所有组合下的 Post-Only 硬不变量、数值有限性与契约字段完整性。"""
    books = [
        (99.99, 100.01),
        (99.95, 100.05),
        (50_000.0, 50_030.0),
        (0.00120, 0.00122),
    ]
    for side in ("BUY", "SELL"):
        for bid, ask in books:
            for ofi in (-0.8, -0.4, 0.0, 0.4, 0.8):
                for vpin in (0.1, 0.7):
                    for urgency in (0.0, 0.5, 0.9):
                        for elapsed in (0, 3, 5):
                            q = compute_adaptive_maker_quote(
                                side=side,
                                bid=bid,
                                ask=ask,
                                ofi=ofi,
                                vpin=vpin,
                                urgency=urgency,
                                elapsed_steps=elapsed,
                                horizon_steps=6,
                                is_protective_exit=False,
                            )
                            assert set(q.keys()) == EXPECTED_QUOTE_KEYS
                            assert math.isfinite(q["limit_price"])
                            assert math.isfinite(q["reservation_price"])
                            assert 0.0 <= q["expected_fill_prob"] <= 1.0
                            if q["action"] in {"PROTECTIVE_IOC", "CROSS_IOC"}:
                                assert q["post_only"] is False
                            else:
                                assert q["post_only"] is True
                                if side == "BUY":
                                    assert q["limit_price"] < ask
                                else:
                                    assert q["limit_price"] > bid


def test_cta_execution_standard_backward_compatibility() -> None:
    kwargs = dict(
        symbol="BTCUSDT",
        side="BUY",
        order_notional_usd=8_000.0,
        ref_price=60_000.0,
        bid=59_990.0,
        ask=60_010.0,
        bar_dollar_volume=100_000.0,
        market="crypto",
        ts=1_700_000_000,
        microstructure_context={"vpin_toxicity": 0.4, "ofi_z": 0.2},
    )
    res_default = plan_cta_execution_slices(**kwargs)
    res_standard = plan_cta_execution_slices(**kwargs, execution_style="standard", urgency=0.5)
    assert res_default == res_standard
    assert "adaptive_policy" not in res_default
    assert res_default["post_only"] is True
    assert res_default["limit_price"] < 60_010.0


def test_cta_execution_adaptive_as_ofi_integration_and_protective_override() -> None:
    # 1) 自适应模式：Almgren-Chriss 切片 + 宽点差内嵌/稳态挂单 + 完整 adaptive_policy 诊断
    plan_adaptive = plan_cta_execution_slices(
        symbol="ETHUSDT",
        side="BUY",
        order_notional_usd=10_000.0,
        ref_price=3_000.0,
        bid=2_998.5,
        ask=3_001.5,  # 10 bps
        bar_dollar_volume=150_000.0,
        market="crypto",
        ts=1_700_000_000,
        execution_style="adaptive_as_ofi",
        urgency=0.65,
        microstructure_context={"vpin_toxicity": 0.2, "ofi": 0.1, "tick_size": 0.1},
    )
    assert plan_adaptive["post_only"] is True
    assert plan_adaptive["limit_price"] < 3_001.5
    assert "adaptive_policy" in plan_adaptive
    assert plan_adaptive["adaptive_policy"]["execution_style"] == "adaptive_as_ofi"
    assert plan_adaptive["adaptive_policy"]["quote"]["action"] == "IMPROVE_TICK"
    assert plan_adaptive["adaptive_policy"]["schedule"]["ok"] is True
    assert plan_adaptive["slice_count"] == plan_adaptive["adaptive_policy"]["schedule"]["n_slices"]
    assert round(sum(s["notional_usd"] for s in plan_adaptive["slices"]), 2) == 10_000.0
    # AC 前端加速：第一片名义 >= 最后一片
    assert plan_adaptive["slices"][0]["notional_usd"] >= plan_adaptive["slices"][-1]["notional_usd"]

    # 2) 毒流场景：高 VPIN / 负 ofi_z 自动 STEP_BACK_DEFENSIVE 且严守 Post-Only
    plan_toxic = plan_cta_execution_slices(
        symbol="ETHUSDT",
        side="BUY",
        order_notional_usd=2_000.0,
        ref_price=3_000.0,
        bid=2_999.0,
        ask=3_001.0,
        market="crypto",
        ts=1_700_000_000,
        execution_style="adaptive_as_ofi",
        urgency=0.5,
        microstructure_context={"vpin_toxicity": 0.85, "ofi_z": -2.2, "tick_size": 0.1},
    )
    assert plan_toxic["post_only"] is True
    assert plan_toxic["adaptive_policy"]["quote"]["action"] == "STEP_BACK_DEFENSIVE"
    assert plan_toxic["limit_price"] < 2_999.0
    assert plan_toxic["microstructure_adjustment"]["toxic_flow_detected"] is True

    # 3) 尾部收敛触发 CROSS_IOC（仅 CROSS_IOC 允许 post_only=False）
    plan_cross = plan_cta_execution_slices(
        symbol="ETHUSDT",
        side="SELL",
        order_notional_usd=2_000.0,
        ref_price=3_000.0,
        bid=2_999.5,
        ask=3_000.5,
        market="crypto",
        ts=1_700_000_000,
        execution_style="adaptive_as_ofi",
        urgency=0.5,
        microstructure_context={"elapsed_steps": 5, "horizon_steps": 6, "remaining_ratio": 0.4},
    )
    assert plan_cross["order_mode"] == "ADAPTIVE_CROSS_IOC"
    assert plan_cross["post_only"] is False
    assert plan_cross["limit_price"] == pytest.approx(2_999.5, abs=1e-6)

    # 4) 保护性止损铁律：即便指定 execution_style="adaptive_as_ofi"，也永远走 PROTECTIVE_LIMIT_IOC 0 延迟直通
    plan_prot = plan_cta_execution_slices(
        symbol="ETHUSDT",
        side="SELL",
        order_notional_usd=25_000.0,
        ref_price=3_000.0,
        bid=2_999.0,
        ask=3_001.0,
        market="crypto",
        is_protective_exit=True,
        ts=1_700_000_000,
        execution_style="adaptive_as_ofi",
        urgency=0.0,
        microstructure_context={"vpin_toxicity": 0.95, "ofi": 0.95},
    )
    assert plan_prot["order_mode"] == "PROTECTIVE_LIMIT_IOC"
    assert plan_prot["post_only"] is False
    assert plan_prot["slice_count"] == 1
    assert plan_prot["slices"][0]["delay_sec"] == 0
    assert plan_prot["limit_price"] == pytest.approx(round(2_999.0 * 0.9995, 6), abs=1e-6)
    assert plan_prot["microstructure_adjustment"]["bypassed_protective"] is True
