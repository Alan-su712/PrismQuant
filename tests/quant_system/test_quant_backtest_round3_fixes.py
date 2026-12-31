"""独立红队 Round-3 收口复核 2 项 P1 缺陷确定性回归测试套件。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_system.research_os.hmm_regime import decompose_strategy_by_regime
from quant_system.research_os.two_stage_sim import _run_stage_b_sim_core, compute_chase_slippage_bps


# =============================================================================
# 【P1-1】Stage B 追价成交收盘盯市权重漂移、hold_cost 分母、费用基准与期末清仓盯市权重
# =============================================================================
def test_round3_p1_1_chase_fill_mark_to_market_drift_fee_and_terminal_liquidation() -> None:
    # 1) 红队精确数值反例：
    #    prev_sim=0.50, target_pending=0, 队列错失, intraday_ret=+10%, hold_cost=0, taker_fee_bps=10.0
    opens = np.array([100.0, 100.0], dtype=np.float64)
    closes = np.array([100.0, 110.0], dtype=np.float64)
    highs = np.array([100.5, 110.5], dtype=np.float64)
    lows = np.array([99.5, 99.5], dtype=np.float64)
    vols = np.array([10_000_000.0, 10_000_000.0], dtype=np.float64)
    rv_14 = np.array([0.01, 0.01], dtype=np.float64)
    pos_target = np.array([0.0, 0.0], dtype=np.float64)
    regimes = ["trend_up", "trend_up"]

    sim = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_14, pos_target, regimes,
        interval="15m", market="crypto",
        taker_fee_bps=10.0, maker_fee_bps=2.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, initial_position=0.50, liquidate_end=False,
    )
    w_ret_expected = 0.50 * 1.10 / (1.0 + 0.50 * 0.10)  # 0.5238095238095238
    filled_expected = w_ret_expected * 0.65             # 0.3404761904761905
    fee_expected = filled_expected * 0.001              # 0.0003404761904761905
    bar0_hl_bps = (100.5 - 99.5) / 100.0 * 1e4
    chase_bps = compute_chase_slippage_bps(0.0, 100.0, bar0_hl_bps, interval="15m", market="crypto")
    net_chase_mult = 1.0 - fee_expected - filled_expected * chase_bps * 1e-4
    rem_expected = w_ret_expected / net_chase_mult - filled_expected

    assert sim["queue_misses"] == 1
    assert sim["total_turnover"] == pytest.approx(filled_expected, rel=1e-12)
    assert sim["pos_sim"][1] == pytest.approx(rem_expected, rel=1e-12)
    assert sim["cost_fee_acc"] == pytest.approx(fee_expected, rel=1e-12)

    # 校验收盘权益严格按 eq_before_chase * (1 - abs_fd*fee_rate - abs_fd*(impact+chase)*1e-4) 扣费
    eq_before_chase = 1.0 + 0.50 * 0.10
    expected_eq_close = eq_before_chase * net_chase_mult
    assert sim["final_equity"] == pytest.approx(expected_eq_close, rel=1e-12)
    assert sim["cost_queue_acc"] == pytest.approx(filled_expected * chase_bps * 1e-4, rel=1e-12)

    # 2) 验证非零 hold_cost 必须保留在 w_ret 分母中：
    #    funding_annual_bps = 35040 * 100 => funding_per_bar = 0.01 => hold_cost = 0.50 * 0.01 = 0.005
    sim_hc = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_14, pos_target, regimes,
        interval="15m", market="crypto",
        taker_fee_bps=10.0, maker_fee_bps=2.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=0.0, funding_annual_bps=35_040.0 * 100.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, initial_position=0.50, liquidate_end=False,
    )
    hold_cost_exp = 0.50 * 0.01
    w_ret_hc = 0.50 * 1.10 / (1.0 + 0.50 * 0.10 - hold_cost_exp)
    filled_hc = w_ret_hc * 0.65
    net_hc_mult = 1.0 - filled_hc * 0.001 - filled_hc * chase_bps * 1e-4
    rem_hc = w_ret_hc / net_hc_mult - filled_hc
    assert sim_hc["total_turnover"] == pytest.approx(filled_hc, rel=1e-12)
    assert sim_hc["pos_sim"][1] == pytest.approx(rem_hc, rel=1e-12)
    assert sim_hc["cost_fee_acc"] == pytest.approx(filled_hc * 0.001, rel=1e-12)
    # 若漏掉分母中的 hold_cost，结果会偏离 > 1e-3
    assert abs(sim_hc["total_turnover"] - filled_expected) > 1e-3

    # 3) 验证减仓碎股残余全清规则基于盯市后 delta_close：prev_sim=0.035, intraday=+10% => w_ret=0.03836 <= 0.04 => 全清
    sim_small = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_14, pos_target, regimes,
        interval="15m", market="crypto",
        taker_fee_bps=10.0, maker_fee_bps=2.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, initial_position=0.035, liquidate_end=False,
    )
    w_ret_small = 0.035 * 1.10 / (1.0 + 0.035 * 0.10)
    assert sim_small["pos_sim"][1] == pytest.approx(0.0, abs=1e-12)
    assert sim_small["total_turnover"] == pytest.approx(w_ret_small, rel=1e-12)
    assert sim_small["cost_fee_acc"] == pytest.approx(w_ret_small * 0.001, rel=1e-12)

    # 4) 验证期末清仓（liquidate_end=True）同样按收盘实际盯市权重计费：
    #    4a) 开盘无调仓（target == prev_sim == 0.50），盘中 +10% => 期末清仓权重必须为 0.5238095238（非 0.50）
    sim_end_hold = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_14, np.array([0.50, 0.50]), regimes,
        interval="15m", market="crypto",
        taker_fee_bps=10.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=0.0,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, initial_position=0.50, liquidate_end=True,
    )
    assert sim_end_hold["terminal_position"] == pytest.approx(0.0)
    assert sim_end_hold["terminal_liquidation_delta"] == pytest.approx(w_ret_expected, rel=1e-12)
    assert sim_end_hold["cost_fee_acc"] == pytest.approx(w_ret_expected * 0.001, rel=1e-12)
    assert sim_end_hold["cost_slip_acc"] == pytest.approx(w_ret_expected * 1.0 * 1e-4, rel=1e-12)  # half_sp_bps=1.0

    #    4b) 追价 65% + 同 bar 期末清仓残余 35%：两笔成交总和严格守恒等于收盘盯市权重 w_ret
    sim_end_chase = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_14, pos_target, regimes,
        interval="15m", market="crypto",
        taker_fee_bps=10.0, maker_fee_bps=2.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, initial_position=0.50, liquidate_end=True,
    )
    assert sim_end_chase["terminal_position"] == pytest.approx(0.0)
    assert sim_end_chase["terminal_liquidation_delta"] == pytest.approx(rem_expected, rel=1e-12)
    total_chase = filled_expected + rem_expected
    assert sim_end_chase["total_turnover"] == pytest.approx(total_chase, rel=1e-12)
    assert sim_end_chase["cost_fee_acc"] == pytest.approx(total_chase * 0.001, rel=1e-12)


# =============================================================================
# 【P1-2】无时间戳时，稀疏 regime 夏普按频率 sqrt(bpy * cnt / n) 调整，禁止跨日拼伪交易日
# =============================================================================
def test_round3_p1_2_sparse_regime_sharpe_tradfi_1h_and_crypto_1h() -> None:
    # 1) 红队 tradfi 1h 数值反例：1638 根 bar，覆盖 252 个交易日（交替 6 根与 7 根，均分 6.5 根/日），
    #    每个交易日第 1 根为 high_vol（共 252 根），其余为 range（共 1386 根）
    rng = np.random.default_rng(42)
    t_day0 = 1_700_000_000 - (1_700_000_000 % 86400) + 14 * 3600  # 14:00 UTC，美股常规时段不跨 UTC 日界
    z_hv = rng.normal(0.0, 1.0, size=252)
    z_hv = (z_hv - np.mean(z_hv)) / np.std(z_hv, ddof=1)
    r_hv_seq = 0.00083 + 0.010 * z_hv  # 单根夏普 ~0.083 -> 年化(252) ~1.31；旧 sqrt(1638) 虚增至 ~3.35

    z_rg = rng.normal(0.0, 1.0, size=1386)
    z_rg = (z_rg - np.mean(z_rg)) / np.std(z_rg, ddof=1)
    r_rg_seq = 0.00083 + 0.010 * z_rg  # 单根夏普 ~0.083 -> 年化(1386) ~3.10

    rets_list: list[float] = []
    regs_list: list[str] = []
    ts_list: list[int] = []
    hv_i = 0
    rg_i = 0
    for d in range(252):
        n_day_bars = 6 if (d % 2 == 0) else 7
        day_base = t_day0 + d * 86400
        for b in range(n_day_bars):
            ts_list.append(day_base + b * 3600)
            if b == 0:
                regs_list.append("high_vol")
                rets_list.append(float(r_hv_seq[hv_i]))
                hv_i += 1
            else:
                regs_list.append("range")
                rets_list.append(float(r_rg_seq[rg_i]))
                rg_i += 1

    assert len(rets_list) == 1638
    assert regs_list.count("high_vol") == 252
    assert regs_list.count("range") == 1386

    r_tradfi = np.asarray(rets_list, dtype=np.float64)
    ts_tradfi = np.asarray(ts_list, dtype=np.int64)
    with_ts = {
        d["regime"]: d["sharpe"]
        for d in decompose_strategy_by_regime(r_tradfi, regs_list, interval="1h", market="tradfi", timestamps=ts_tradfi)
    }
    no_ts = {
        d["regime"]: d["sharpe"]
        for d in decompose_strategy_by_regime(r_tradfi, regs_list, interval="1h", market="tradfi")
    }
    # 修复后：不传时间戳的 high_vol 夏普与带时间戳版本一致（均约 1.31，不再被固定 sqrt(1638) 放大 2.56 倍至 ~3.35）
    assert 1.15 <= with_ts["high_vol"] <= 1.50
    assert abs(no_ts["high_vol"] - with_ts["high_vol"]) <= 0.15
    assert no_ts["high_vol"] < 2.0
    assert abs(no_ts["range"] - with_ts["range"]) <= 0.25

    # 2) 加密 1h 稀疏 regime（覆盖整数 bars_per_day=24 分支）：
    #    365 天 × 24 根 = 8760 根，每天仅第 1 根为 high_vol（共 365 根 >= 24*3=72；
    #    旧代码会跨日 reshape(15, 24) 硬拼成 15 个伪交易日，将 high_vol 夏普错误放大 sqrt(24)≈4.9 倍顶到 8.0）
    rng_cr = np.random.default_rng(7788)
    n_days_cr = 365
    t_cr0 = 1_730_000_000 - (1_730_000_000 % 86400)
    z_cr_hv = rng_cr.normal(0.0, 1.0, size=n_days_cr)
    z_cr_hv = (z_cr_hv - np.mean(z_cr_hv)) / np.std(z_cr_hv, ddof=1)
    r_cr_hv = 0.0010 + 0.010 * z_cr_hv  # 单根夏普 0.10 -> 年化(365) ~1.99

    z_cr_rg = rng_cr.normal(0.0, 1.0, size=n_days_cr * 23)
    z_cr_rg = (z_cr_rg - np.mean(z_cr_rg)) / np.std(z_cr_rg, ddof=1)
    r_cr_rg = 0.0003 + 0.008 * z_cr_rg

    cr_rets: list[float] = []
    cr_regs: list[str] = []
    cr_ts: list[int] = []
    cr_hv_i = 0
    cr_rg_i = 0
    for d in range(n_days_cr):
        for h_i in range(24):
            cr_ts.append(t_cr0 + (d * 24 + h_i) * 3600)
            if h_i == 0:
                cr_regs.append("high_vol")
                cr_rets.append(float(r_cr_hv[cr_hv_i]))
                cr_hv_i += 1
            else:
                cr_regs.append("range")
                cr_rets.append(float(r_cr_rg[cr_rg_i]))
                cr_rg_i += 1

    r_cr = np.asarray(cr_rets, dtype=np.float64)
    ts_cr = np.asarray(cr_ts, dtype=np.int64)
    cr_with_ts = {
        d["regime"]: d["sharpe"]
        for d in decompose_strategy_by_regime(r_cr, cr_regs, interval="1h", market="crypto", timestamps=ts_cr)
    }
    cr_no_ts = {
        d["regime"]: d["sharpe"]
        for d in decompose_strategy_by_regime(r_cr, cr_regs, interval="1h", market="crypto")
    }
    # 无时间戳时 high_vol 精确对齐带时间戳口径（约 1.99，绝不再跨日拼伪交易日顶格到 8.0）
    assert 1.5 <= cr_with_ts["high_vol"] <= 2.5
    assert abs(cr_no_ts["high_vol"] - cr_with_ts["high_vol"]) <= 0.15
    assert cr_no_ts["high_vol"] < 3.0
    assert abs(cr_no_ts["range"] - cr_with_ts["range"]) <= 0.45

    # 3) 全样本单一 trend_up 场景：cnt == n 时 eff_bpy == bpy，结果精确保持不变
    z = rng.normal(0.0, 1.0, size=650)
    z = (z - np.mean(z)) / np.std(z, ddof=1)
    r_full = 0.0006 + 0.006 * z
    dec_full = decompose_strategy_by_regime(r_full, ["trend_up"] * 650, interval="1h", market="tradfi")
    up_full = [d for d in dec_full if d["regime"] == "trend_up"][0]
    rho1 = float(np.corrcoef(r_full[:-1], r_full[1:])[0, 1])
    lo = math.sqrt(max(0.50, 1.0 + 2.0 * max(-0.25, min(0.65, rho1))))
    exp_full = (float(np.mean(r_full)) / float(np.std(r_full, ddof=1))) * math.sqrt(1638.0) / lo
    assert up_full["sharpe"] == pytest.approx(round(exp_full, 2), abs=0.02)


@pytest.mark.parametrize("timestamps", [None, 1_700_000_000 + np.arange(16) * 86400])
@pytest.mark.parametrize("active", [0, -1])
def test_constant_lag_keeps_zero_autocorrelation_fallback(timestamps, active):
    values = np.zeros(16)
    values[active] = 0.01
    with np.errstate(invalid="raise", divide="raise"):
        result = decompose_strategy_by_regime(
            values, ["trend_up"] * 16, interval="1d", market="tradfi", timestamps=timestamps,
        )
    up = next(item for item in result if item["regime"] == "trend_up")
    assert up["sharpe"] == round(math.sqrt(252 / 16), 2)
