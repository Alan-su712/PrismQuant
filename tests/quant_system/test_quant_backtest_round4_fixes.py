"""独立红队 Round-4 收口复核（Stage A/B 常规持仓路径权重漂移与换手）确定性回归测试。"""

from __future__ import annotations

import numpy as np
import pytest

from quant_system.research_os.two_stage_sim import _run_stage_b_sim_core, _simulate_stage_a_next_open


def test_round4_p1_regular_path_mark_to_market_drift_turnover_and_terminal_liq() -> None:
    # 1) 红队精确反例：
    #    opens=[100, 100, 110], closes=[100, 110, 121], pos_target=[0, 0.5, 0.5]
    #    队列命中、无跳空、无 funding、无点差/冲击、无期末清仓，taker/maker 均为 10bp (0.001)
    opens = np.array([100.0, 100.0, 110.0], dtype=np.float64)
    closes = np.array([100.0, 110.0, 121.0], dtype=np.float64)
    highs = np.maximum(opens, closes)
    lows = np.minimum(opens, closes)
    vols = np.array([10_000_000.0, 10_000_000.0, 10_000_000.0], dtype=np.float64)
    rv_14 = np.array([0.01, 0.01, 0.01], dtype=np.float64)
    pos_target = np.array([0.0, 0.5, 0.5], dtype=np.float64)
    regimes = ["trend_up", "trend_up", "trend_up"]
    fee_rate = 0.001  # 10bp

    pos_a, ret_a, trades_a, turnover_a = _simulate_stage_a_next_open(
        opens,
        closes,
        pos_target,
        fast_fee=fee_rate,
        start_idx=1,
        end_idx=3,
        liquidate_end=False,
    )
    sim_b = _run_stage_b_sim_core(
        opens,
        highs,
        lows,
        closes,
        vols,
        rv_14,
        pos_target,
        regimes,
        interval="15m",
        market="crypto",
        taker_fee_bps=10.0,
        maker_fee_bps=10.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        target_vol_ann=10.0,
        high_vol_scale=1.0,
        max_dd_halt_pct=50.0,
        start_idx=1,
        end_idx=3,
        liquidate_end=False,
    )

    # 严格乘性会计（eq_after_cost = eq_open*(1-cost), eq_close = eq_after_cost*(1+w*r)）下的精确解析值：
    # Bar 1: eq_after_cost = 0.9995, eq1 = 0.9995 * 1.05 = 1.049475,
    #        收盘实际权重 w1 = (0.5 * 1.10) / (1.0 + 0.5 * 0.10) = 0.5238095238095238
    # Bar 2: w_open_pre = w1 > 0.50 (风险减仓绕过 4% 死区), 卖出 delta2 = w1 - 0.5 = 0.0238095238095238,
    #        总换手 = 0.5 + delta2 = 0.5238095238095238,
    #        eq2 = 1.049475 * (1 - delta2 * 0.001) * 1.05 = 1.101922513125
    eq1_expected = (1.0 - 0.5 * fee_rate) * (1.0 + 0.5 * 0.10)
    w1_expected = (0.5 * 1.10) / (1.0 + 0.5 * 0.10)
    delta2_expected = w1_expected - 0.5
    turnover_expected = 0.5 + delta2_expected
    eq2_expected = eq1_expected * (1.0 - delta2_expected * fee_rate) * (1.0 + 0.5 * 0.10)
    old_bug_eq2 = eq1_expected * (1.0 + 0.5 * 0.10)  # 1.10194875（未扣漂移再平衡费用）

    eq_a = float(np.prod(1.0 + ret_a))
    eq_b = float(sim_b["final_equity"])

    # Stage A 与 Stage B 严格精确匹配解析值，且第一根 bar 收盘权重绝不再是 0.50
    assert eq1_expected == pytest.approx(1.049475, rel=1e-12)
    assert pos_a[1] == pytest.approx(w1_expected, rel=1e-12)
    assert sim_b["pos_sim"][1] == pytest.approx(w1_expected, rel=1e-12)
    assert abs(sim_b["pos_sim"][1] - 0.50) > 0.02

    assert trades_a == 2
    assert sim_b["executed_trades"] == 2
    assert turnover_a == pytest.approx(turnover_expected, rel=1e-12)
    assert sim_b["total_turnover"] == pytest.approx(turnover_expected, rel=1e-12)
    assert eq_a == pytest.approx(eq2_expected, rel=1e-12)
    assert eq_b == pytest.approx(eq2_expected, rel=1e-12)
    assert eq_b < old_bug_eq2 - 2e-5
    assert sim_b["cost_fee_acc"] == pytest.approx(turnover_expected * fee_rate, rel=1e-12)
    # 与红队手算量级对齐（乘性 eq_after_cost 与加性 0.55/1.0495 仅差 2.5 bps 费用二次耦合项）
    assert sim_b["pos_sim"][1] == pytest.approx(0.5240590758, abs=3e-4)
    assert sim_b["total_turnover"] == pytest.approx(0.5240590758, abs=3e-4)
    assert eq_b == pytest.approx(1.1019222381, abs=5e-7)
    np.testing.assert_allclose(pos_a, sim_b["pos_sim"], rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(ret_a, sim_b["ret_sim"], rtol=0.0, atol=1e-12)

    # 2) 验证期末清仓（liquidate_end=True）在 Stage A 与 Stage B 均按收盘实际盯市权重 w2 计费（非 0.50）
    pos_a_liq, ret_a_liq, trades_a_liq, turnover_a_liq = _simulate_stage_a_next_open(
        opens,
        closes,
        pos_target,
        fast_fee=fee_rate,
        start_idx=1,
        end_idx=3,
        liquidate_end=True,
    )
    sim_b_liq = _run_stage_b_sim_core(
        opens,
        highs,
        lows,
        closes,
        vols,
        rv_14,
        pos_target,
        regimes,
        interval="15m",
        market="crypto",
        taker_fee_bps=10.0,
        maker_fee_bps=10.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        target_vol_ann=10.0,
        high_vol_scale=1.0,
        max_dd_halt_pct=50.0,
        start_idx=1,
        end_idx=3,
        liquidate_end=True,
    )
    w2_expected = w1_expected  # Bar 2 回到 0.5 后盘中再涨 +10% => 收盘权重同为 0.5238095238
    turnover_liq_expected = turnover_expected + w2_expected
    eq_liq_expected = eq2_expected * (1.0 - w2_expected * fee_rate)

    assert trades_a_liq == 3
    assert sim_b_liq["executed_trades"] == 3
    assert pos_a_liq[2] == pytest.approx(0.0, abs=1e-12)
    assert sim_b_liq["pos_sim"][2] == pytest.approx(0.0, abs=1e-12)
    assert sim_b_liq["terminal_liquidation_delta"] == pytest.approx(w2_expected, rel=1e-12)
    assert turnover_a_liq == pytest.approx(turnover_liq_expected, rel=1e-12)
    assert sim_b_liq["total_turnover"] == pytest.approx(turnover_liq_expected, rel=1e-12)
    assert float(np.prod(1.0 + ret_a_liq)) == pytest.approx(eq_liq_expected, rel=1e-12)
    assert sim_b_liq["final_equity"] == pytest.approx(eq_liq_expected, rel=1e-12)


def test_round4_p1_deadband_hold_keeps_drifted_weight_and_gap_drift_rebalance() -> None:
    # 1) 下跌导致实际权重低于目标且加仓幅度 <= 4% 死区：Stage B 不成交，必须继续持有漂移后实际权重，绝不免费重置回 0.50
    opens_dn = np.array([100.0, 100.0, 95.0], dtype=np.float64)
    closes_dn = np.array([100.0, 95.0, 90.25], dtype=np.float64)  # 连续两根盘中 -5%
    highs_dn = np.maximum(opens_dn, closes_dn)
    lows_dn = np.minimum(opens_dn, closes_dn)
    vols = np.array([10_000_000.0, 10_000_000.0, 10_000_000.0], dtype=np.float64)
    rv_14 = np.array([0.01, 0.01, 0.01], dtype=np.float64)
    pos_target = np.array([0.0, 0.5, 0.5], dtype=np.float64)
    regimes = ["trend_up", "trend_up", "trend_up"]
    fee_rate = 0.001

    sim_dn = _run_stage_b_sim_core(
        opens_dn,
        highs_dn,
        lows_dn,
        closes_dn,
        vols,
        rv_14,
        pos_target,
        regimes,
        interval="15m",
        market="crypto",
        taker_fee_bps=10.0,
        maker_fee_bps=10.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        target_vol_ann=10.0,
        high_vol_scale=1.0,
        max_dd_halt_pct=50.0,
        start_idx=1,
        end_idx=3,
        liquidate_end=False,
    )
    eq1_dn = (1.0 - 0.5 * fee_rate) * (1.0 - 0.5 * 0.05)
    w1_dn = (0.5 * 0.95) / (1.0 - 0.5 * 0.05)  # 0.4871794872，距 0.5 仅 0.01282 <= 0.04（加仓死区）
    eq2_dn_hold = eq1_dn * (1.0 - w1_dn * 0.05)
    w2_dn_hold = (w1_dn * 0.95) / (1.0 - w1_dn * 0.05)  # 0.4743589744

    assert sim_dn["executed_trades"] == 1  # Bar 2 落入 4% 加仓死区，未触发交易
    assert sim_dn["total_turnover"] == pytest.approx(0.5, rel=1e-12)
    assert sim_dn["pos_sim"][1] == pytest.approx(w1_dn, rel=1e-12)
    assert sim_dn["pos_sim"][2] == pytest.approx(w2_dn_hold, rel=1e-12)
    assert sim_dn["final_equity"] == pytest.approx(eq2_dn_hold, rel=1e-12)
    # 若被免费重置为 0.50，bar 2 会多亏 (0.5 - w1_dn)*5%，净值会更低且权重仍错停在 0.50
    assert sim_dn["final_equity"] > eq1_dn * (1.0 - 0.5 * 0.05) + 5e-4

    # 2) 隔夜跳空（gap_ret = +10%，盘中 0%）同样在开盘前盯市并触发漂移再平衡换手
    opens_gap = np.array([100.0, 100.0, 110.0], dtype=np.float64)
    closes_gap = np.array([100.0, 100.0, 110.0], dtype=np.float64)
    pos_a_gap, ret_a_gap, trades_a_gap, turnover_a_gap = _simulate_stage_a_next_open(
        opens_gap, closes_gap, pos_target, fast_fee=fee_rate, start_idx=1, end_idx=3, liquidate_end=False
    )
    sim_b_gap = _run_stage_b_sim_core(
        opens_gap,
        opens_gap,
        opens_gap,
        closes_gap,
        vols,
        rv_14,
        pos_target,
        regimes,
        interval="15m",
        market="crypto",
        taker_fee_bps=10.0,
        maker_fee_bps=10.0,
        base_spread_bps=0.0,
        impact_coeff=0.0,
        queue_fill_prob=1.0,
        funding_annual_bps=0.0,
        target_vol_ann=10.0,
        high_vol_scale=1.0,
        max_dd_halt_pct=50.0,
        start_idx=1,
        end_idx=3,
        liquidate_end=False,
    )
    w_gap = (0.5 * 1.10) / (1.0 + 0.5 * 0.10)
    expected_gap_to = 0.5 + (w_gap - 0.5)
    assert trades_a_gap == 2 and sim_b_gap["executed_trades"] == 2
    assert turnover_a_gap == pytest.approx(expected_gap_to, rel=1e-12)
    assert sim_b_gap["total_turnover"] == pytest.approx(expected_gap_to, rel=1e-12)
    assert pos_a_gap[2] == pytest.approx(0.5, rel=1e-12)
    assert sim_b_gap["pos_sim"][2] == pytest.approx(0.5, rel=1e-12)
    np.testing.assert_allclose(ret_a_gap, sim_b_gap["ret_sim"], rtol=0.0, atol=1e-12)
