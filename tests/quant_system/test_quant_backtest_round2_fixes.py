"""独立红队 Round-2 复审 5 项残留缺陷（1 个 P0 + 4 个 P1）确定性回归测试套件。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from quant_system.research_os.cross_sectional import run_cross_sectional_momentum_analysis
from quant_system.research_os.hmm_regime import _bars_per_year, decompose_strategy_by_regime
from quant_system.research_os.two_stage_sim import (
    _compute_perf_stats,
    _run_stage_b_sim_core,
    compute_calibrated_sharpe,
    run_two_stage_simulation,
)


def _make_cs_series(
    n: int,
    *,
    start_ts: int = 1_730_000_000,
    step_sec: int = 3600,
    start_price: float = 100.0,
    drift: float = 0.0004,
    phase: float = 0.0,
    seed: int = 11,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    px = float(start_price)
    rows: list[dict[str, Any]] = []
    for k in range(n):
        r = drift + 0.003 * math.sin(k / 6.0 + phase) + float(rng.normal(0.0, 0.0025))
        o = px
        c = max(1.0, o * (1.0 + r))
        v = 25_000.0 * (1.0 + 8.0 * abs(r))
        tbv = v * (0.62 if c >= o else 0.38)
        rows.append({
            "t": start_ts + k * step_sec,
            "o": o,
            "h": max(o, c) * 1.002,
            "l": min(o, c) * 0.998,
            "c": c,
            "v": v,
            "qv": v * c,
            "n": 120,
            "tbv": tbv,
            "tbqv": tbv * c,
            "oi": 100.0,
            "oi_usd": 100.0 * c,
            "funding_rate": 0.0,
            "taker_ls_ratio": 1.0,
        })
        px = c
    return rows


# =============================================================================
# 问题 1【P0】Stage B 开盘成交严禁使用当前 bar 未来信息，追价单不得白拿整段 open->close 收益
# =============================================================================
def test_round2_issue1_open_execution_no_current_bar_future_leak_and_miss_pnl_attribution() -> None:
    # 1) 红队数值反例：bar0 C=100；bar1 O=100, H=105, L=99, C=103；prior rv_14=1%(100bp)；queue_fill_prob=0.72
    #    bar 1 的 det_u=0.761 > 0.72*1.05=0.756 必然触发 queue miss（绝不挑不触发 miss 的参数绕开）
    opens = np.array([100.0, 100.0, 103.0], dtype=np.float64)
    highs = np.array([101.0, 105.0, 104.0], dtype=np.float64)
    lows = np.array([99.0, 99.0, 102.0], dtype=np.float64)
    closes = np.array([100.0, 103.0, 103.0], dtype=np.float64)
    vols = np.array([50_000.0, 50_000.0, 50_000.0], dtype=np.float64)
    rv_14 = np.array([0.01, 0.01, 0.01], dtype=np.float64)
    pos_target = np.array([0.0, 1.0, 1.0], dtype=np.float64)
    regimes = ["trend_up", "trend_up", "trend_up"]

    sim_base = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_14, pos_target, regimes,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.6,
        queue_fill_prob=0.72, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, liquidate_end=False,
    )
    # 确认确实触发了 miss 且成交 65%，但绝不可把 +3% 的 open->close 收益记给这笔追价单（旧 Bug 为 +1.3432%）
    assert sim_base["queue_misses"] == 1
    assert sim_base["pos_sim"][1] == pytest.approx(0.65, rel=1e-12)
    assert sim_base["ret_sim"][1] < 0.0, "追价成交前空仓，不得拿取 bar 1 整段 +3% open->close 收益"

    # 2) 修改当前 bar (bar 1) 的 high / low / close / volume，开盘已确定的成交判定、参与率与滑点不得改变
    highs_alt = np.array([101.0, 130.0, 104.0], dtype=np.float64)
    lows_alt = np.array([99.0, 75.0, 102.0], dtype=np.float64)
    closes_alt = np.array([100.0, 120.0, 103.0], dtype=np.float64)
    vols_alt = np.array([50_000.0, 500_000_000.0, 50_000.0], dtype=np.float64)

    sim_alt = _run_stage_b_sim_core(
        opens, highs_alt, lows_alt, closes_alt, vols_alt, rv_14, pos_target, regimes,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.6,
        queue_fill_prob=0.72, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=2, liquidate_end=False,
    )
    assert sim_alt["queue_misses"] == sim_base["queue_misses"] == 1
    assert sim_alt["pos_sim"][1] == pytest.approx(sim_base["pos_sim"][1], rel=1e-12)
    assert sim_alt["cost_fee_acc"] == pytest.approx(sim_base["cost_fee_acc"], rel=1e-12)
    assert sim_alt["cost_slip_acc"] == pytest.approx(sim_base["cost_slip_acc"], rel=1e-12)
    assert sim_alt["cost_queue_acc"] == pytest.approx(sim_base["cost_queue_acc"], rel=1e-12)
    # 即使 bar 1 暴涨 +20%（C=120），空仓错失开盘的追价买单仍不享有 bar 1 盘中收益，ret_sim[1] 仅含执行摩擦且与 base 相等
    assert sim_alt["ret_sim"][1] == pytest.approx(sim_base["ret_sim"][1], rel=1e-12)

    # 3) 修改未来 bar 的成交量（放大 10,000 倍），不得改变早期 bar 的订单规模与冲击成本
    n_long = 80
    o_l = np.full(n_long, 100.0, dtype=np.float64)
    c_l = np.full(n_long, 100.5, dtype=np.float64)
    h_l = np.full(n_long, 101.0, dtype=np.float64)
    l_l = np.full(n_long, 99.5, dtype=np.float64)
    v_base = np.full(n_long, 20_000.0, dtype=np.float64)
    v_future_shock = v_base.copy()
    v_future_shock[10:] = 200_000_000.0  # 仅修改 bar 10 及之后的未来成交量
    rv_l = np.full(n_long, 0.005, dtype=np.float64)
    pt_l = np.zeros(n_long, dtype=np.float64)
    pt_l[2:8] = 1.0  # 仅在早期 bar 2..7 有交易，bar 8 平仓

    r_early_base = _run_stage_b_sim_core(
        o_l, h_l, l_l, c_l, v_base, rv_l, pt_l, ["trend_up"] * n_long,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.6,
        queue_fill_prob=0.80, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=n_long, liquidate_end=False,
    )
    r_early_shock = _run_stage_b_sim_core(
        o_l, h_l, l_l, c_l, v_future_shock, rv_l, pt_l, ["trend_up"] * n_long,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.6,
        queue_fill_prob=0.80, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, start_idx=1, end_idx=n_long, liquidate_end=False,
    )
    np.testing.assert_allclose(r_early_base["ret_sim"][:10], r_early_shock["ret_sim"][:10], rtol=0.0, atol=1e-12)
    np.testing.assert_allclose(r_early_base["pos_sim"][:10], r_early_shock["pos_sim"][:10], rtol=0.0, atol=1e-12)
    assert r_early_base["cost_slip_acc"] == pytest.approx(r_early_shock["cost_slip_acc"], rel=1e-12)

    # 4) 验证主仿真 + 嵌套 Walk-Forward 共用该核心时，修改末尾未来成交量不影响早期曲线与折 1 结果
    candles_base = _make_cs_series(160, step_sec=900, seed=42)
    candles_fut_vol = [dict(b) for b in candles_base]
    for b in candles_fut_vol[140:]:
        b["v"] *= 5000.0
        b["qv"] = b["v"] * b["c"]
    sim_full_a = run_two_stage_simulation(candles_base, interval="15m", market="crypto")
    sim_full_b = run_two_stage_simulation(candles_fut_vol, interval="15m", market="crypto")
    assert sim_full_a["ok"] and sim_full_b["ok"]
    for pt_a, pt_b in zip(sim_full_a["curves"], sim_full_b["curves"]):
        if pt_a["idx"] < 120:
            assert pt_a["sim_eq"] == pytest.approx(pt_b["sim_eq"], rel=0.0, abs=1e-12)
            assert pt_a["sim_pos"] == pytest.approx(pt_b["sim_pos"], rel=0.0, abs=1e-12)


# =============================================================================
# 问题 2【P1】全样本最终 N 不得决定分组数，未来上市标的不得改变样本内分组/权重/收益
# =============================================================================
def test_round2_issue2_pit_quantile_count_invariant_to_future_listings() -> None:
    T = 200
    t0 = 1_730_000_000
    step = 3600
    oos_split = int(T * 0.80)  # 160

    # 场景 A：样本内仅 4 个全程可交易标的 vs OOS 额外上市 6 个未来标的（最终 N=10）
    panel_4: dict[str, list[dict[str, Any]]] = {
        f"CORE{i}": _make_cs_series(
            T, start_ts=t0, step_sec=step, start_price=100.0 + i * 8.0, drift=0.0005 * (i - 1.5), phase=i * 0.6, seed=201 + i
        )
        for i in range(4)
    }
    panel_4_plus_6 = {k: [dict(b) for b in v] for k, v in panel_4.items()}
    for j in range(6):
        panel_4_plus_6[f"OOS_NEW_{j}"] = _make_cs_series(
            T - oos_split,
            start_ts=t0 + oos_split * step,
            step_sec=step,
            start_price=60.0 + j * 4.0,
            drift=0.001,
            seed=250 + j,
        )

    res_4 = run_cross_sectional_momentum_analysis(
        panel_4, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto", fee_bps_one_way=4.0
    )
    res_10 = run_cross_sectional_momentum_analysis(
        panel_4_plus_6, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto", fee_bps_one_way=4.0
    )
    assert res_4["ok"] and res_10["ok"]
    assert res_4["universe_size"] == 4 and res_10["universe_size"] == 10

    is_audit_4 = [r for r in res_4["rebal_audit"] if r["t"] < oos_split]
    is_audit_10 = [r for r in res_10["rebal_audit"] if r["t"] < oos_split]
    assert len(is_audit_4) == len(is_audit_10) and len(is_audit_4) >= 10

    # 样本内每个调仓日的 q_cnt（必须为 3 而非被最终 N=10 拖成 5 导致归零）、权重与收益必须逐项完全一致
    for a4, a10 in zip(is_audit_4, is_audit_10):
        assert a4["t"] == a10["t"]
        assert a4["q_cnt"] == a10["q_cnt"] == 3
        assert len(a10["ls_weights"]) > 0, "样本内 4 标的不得因未来 OOS 新标的（最终 N=10）导致权重归零"
        assert a4["universe"] == a10["universe"]
        assert a4["q_weights"] == a10["q_weights"]
        assert a4["ls_weights"] == a10["ls_weights"]
        assert a4["gp_ls_weights"] == a10["gp_ls_weights"]
        assert a4["cta_weights"] == a10["cta_weights"]

    is_curves_4 = [c for c in res_4["curves"] if not c["is_oos"]]
    is_curves_10 = [c for c in res_10["curves"] if not c["is_oos"]]
    assert is_curves_4 == is_curves_10
    for key in ("ls", "gp_ls", "gp_ref"):
        np.testing.assert_allclose(
            res_4["is_period_returns"][key],
            res_10["is_period_returns"][key],
            rtol=0.0,
            atol=1e-15,
        )

    # 场景 B：早期有效数从 4 -> 6 -> 8 逐步增长，再额外追加只在 t>=170 上市的 4 个新标（最终 N=12），
    # 断言历史各阶段（4 标 / 6 标 / 8 标）的 q_cnt 仅由当时有效数决定，不受最终 N 改变
    panel_grow = {k: [dict(b) for b in v] for k, v in panel_4.items()}
    # t=30 上市 2 个（达到 6 标，满 24 根历史后在 t>=55 生效，仍为 q_t=3）
    for j in range(2):
        panel_grow[f"MID6_{j}"] = _make_cs_series(T - 30, start_ts=t0 + 30 * step, step_sec=step, seed=310 + j)
    # t=70 上市 2 个（达到 8 标，满 24 根历史后在 t>=95 生效，升级为 q_t=4）
    for j in range(2):
        panel_grow[f"MID8_{j}"] = _make_cs_series(T - 70, start_ts=t0 + 70 * step, step_sec=step, seed=320 + j)

    panel_grow_extra = {k: [dict(b) for b in v] for k, v in panel_grow.items()}
    for j in range(4):
        panel_grow_extra[f"LATE12_{j}"] = _make_cs_series(T - 170, start_ts=t0 + 170 * step, step_sec=step, seed=330 + j)

    rg_8 = run_cross_sectional_momentum_analysis(panel_grow, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h")
    rg_12 = run_cross_sectional_momentum_analysis(panel_grow_extra, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h")
    assert rg_8["ok"] and rg_12["ok"]

    hist_8 = [r for r in rg_8["rebal_audit"] if r["t"] < 160]
    hist_12 = [r for r in rg_12["rebal_audit"] if r["t"] < 160]
    assert len(hist_8) == len(hist_12) and len(hist_8) > 0
    seen_q_by_n: dict[int, set[int]] = {}
    for r8, r12 in zip(hist_8, hist_12):
        assert r8["q_cnt"] == r12["q_cnt"]
        assert r8["ls_weights"] == r12["ls_weights"]
        seen_q_by_n.setdefault(len(r12["universe"]), set()).add(r12["q_cnt"])
    assert seen_q_by_n.get(4) == {3}
    assert seen_q_by_n.get(6) == {3}
    assert seen_q_by_n.get(8) == {4}


# =============================================================================
# 问题 3【P1】无时间戳完整日频不得落入 0.45 兜底；tradfi 1h/4h 非整数 bpd 不得 round 失真
# =============================================================================
def test_round2_issue3_daily_without_timestamps_and_non_integer_tradfi_bpd() -> None:
    # 1) 红队原反例：252 根 tradfi 日线，timestamps=None vs 日级时间戳必须完全一致且 warning=False
    t_idx = np.arange(252, dtype=np.float64)
    rets_252 = 0.001 + 0.01 * np.sin(0.7 * t_idx) + 0.002 * np.cos(1.3 * t_idx)
    t0 = 1_700_000_000
    ts_252 = np.array([t0 + int(i) * 86400 for i in range(252)], dtype=np.int64)

    cal_no_ts, raw_no_ts, days_no_ts, warn_no_ts = compute_calibrated_sharpe(
        rets_252, "1d", market="tradfi", timestamps=None
    )
    cal_with_ts, raw_with_ts, days_with_ts, warn_with_ts = compute_calibrated_sharpe(
        rets_252, "1d", market="tradfi", timestamps=ts_252
    )
    assert days_no_ts == pytest.approx(252.0)
    assert warn_no_ts is False
    assert cal_no_ts == pytest.approx(cal_with_ts, rel=1e-12)
    assert raw_no_ts == pytest.approx(raw_with_ts, rel=1e-12)
    assert days_no_ts == pytest.approx(days_with_ts)
    assert warn_no_ts == warn_with_ts

    # 同样验证 365 根 crypto 日线 timestamps 有/无完全一致
    t_cr = np.arange(365, dtype=np.float64)
    rets_365 = 0.0008 + 0.012 * np.sin(0.5 * t_cr) + 0.003 * np.cos(1.1 * t_cr)
    ts_365 = np.array([t0 + int(i) * 86400 for i in range(365)], dtype=np.int64)
    cr_no = compute_calibrated_sharpe(rets_365, "1d", market="crypto", timestamps=None)
    cr_yes = compute_calibrated_sharpe(rets_365, "1d", market="crypto", timestamps=ts_365)
    assert cr_no[0] == pytest.approx(cr_yes[0], rel=1e-12)
    assert cr_no[2] == pytest.approx(365.0)
    assert cr_no[3] is False

    # 2) 仅真正不足 3 天（如 2 根日线）才触发 0.45 强收缩与 short_window_warning=True
    cal_2d, raw_2d, days_2d, warn_2d = compute_calibrated_sharpe(
        np.array([0.01, -0.006], dtype=np.float64), "1d", market="tradfi", timestamps=None
    )
    assert warn_2d is True
    assert days_2d < 3.0
    assert 0.0 < raw_2d < 15.0
    assert cal_2d == pytest.approx(raw_2d * math.sqrt(2.0 / 14.0) * 0.45, rel=1e-6)

    # 3) tradfi 1h (bpy=1638, exact_bpd=6.5) 与 4h (bpy=409.5, exact_bpd=1.625) 无时间戳 iid 类收益：
    #    夏普年化必须严格匹配 sqrt(bpy)，不得落入 round(6.5)=6 (sqrt(1512)) 或 round(1.625)=2 (sqrt(504))
    rng = np.random.default_rng(2026)
    for iv, n_bars in (("1h", 650), ("4h", 325)):
        bpy = _bars_per_year(iv, market="tradfi")
        z = rng.normal(0.0, 1.0, size=n_bars)
        z = (z - np.mean(z)) / np.std(z, ddof=1)
        # 构造无显著自相关（或按实际样本 rho1 精确核算）的 bar 级收益序列
        r_bar = 0.0005 + 0.005 * z
        cal_iv, _raw_iv, s_days, s_warn = compute_calibrated_sharpe(r_bar, iv, market="tradfi", timestamps=None)
        assert s_warn is False
        rho1 = float(np.corrcoef(r_bar[:-1], r_bar[1:])[0, 1])
        lo = math.sqrt(max(0.50, 1.0 + 2.0 * max(-0.25, min(0.65, rho1))))
        expected_bpy_sr = (float(np.mean(r_bar)) / float(np.std(r_bar, ddof=1))) * math.sqrt(bpy) / lo
        assert cal_iv == pytest.approx(expected_bpy_sr, rel=1e-6)
        # 与旧四舍五入硬分组产生的偏差（4h +10.94%, 1h -3.92%）显著区分
        wrong_bpd = int(round(bpy / 252.0))
        wrong_equiv_bpy = 252.0 * wrong_bpd
        wrong_sr = expected_bpy_sr * math.sqrt(wrong_equiv_bpy / bpy)
        assert abs(cal_iv - expected_bpy_sr) < 0.01
        assert abs(cal_iv - wrong_sr) > 0.08


# =============================================================================
# 问题 4【P1】分体制夏普对 tradfi 1h/4h 不得用 round(bars_per_day) 伪造自然日
# =============================================================================
def test_round2_issue4_regime_sharpe_tradfi_non_integer_bpd_and_timestamps() -> None:
    rng = np.random.default_rng(404)

    # 1) 无时间戳：tradfi 4h (bpy=409.5) 与 tradfi 1h (bpy=1638) 必须直接按 sqrt(bpy) 年化
    for iv, n_bars, expected_bpd in (("4h", 325, 1.625), ("1h", 650, 6.5)):
        bpy = _bars_per_year(iv, market="tradfi")
        z = rng.normal(0.0, 1.0, size=n_bars)
        z = (z - np.mean(z)) / np.std(z, ddof=1)
        r_bar = 0.0006 + 0.006 * z
        regs = ["trend_up"] * n_bars

        dec = decompose_strategy_by_regime(r_bar, regs, interval=iv, market="tradfi")
        up = [d for d in dec if d["regime"] == "trend_up"][0]
        assert up["bars_per_day"] == pytest.approx(expected_bpd, rel=1e-4)

        rho1 = float(np.corrcoef(r_bar[:-1], r_bar[1:])[0, 1])
        lo = math.sqrt(max(0.50, 1.0 + 2.0 * max(-0.25, min(0.65, rho1))))
        expected_sr = (float(np.mean(r_bar)) / float(np.std(r_bar, ddof=1))) * math.sqrt(bpy) / lo
        assert up["sharpe"] == pytest.approx(round(expected_sr, 2), abs=0.02)

        # 确认绝未落入旧错误口径 sqrt(252 * round(bpd))（4h=sqrt(504), 1h=sqrt(1512)）
        wrong_sr = expected_sr * math.sqrt((252.0 * int(round(expected_bpd))) / bpy)
        assert abs(up["sharpe"] - wrong_sr) > 0.06

    # 2) 传入可选真实 timestamps（保持向后兼容）：美股 4h 按真实交易日聚合日收益并乘 sqrt(252)
    t_day0 = 1_700_000_000 - (1_700_000_000 % 86400) + 14 * 3600  # 14:00 UTC (美东开盘)
    ts_list: list[int] = []
    r_list: list[float] = []
    # 40 个真实交易日，每天 2 根 4h（共 80 根）
    for d in range(40):
        day_base = t_day0 + d * 86400
        ts_list.extend([day_base, day_base + 4 * 3600])
        r_list.extend([0.002 + 0.001 * ((d % 3) - 1), -0.0005 + 0.0008 * ((d % 2) - 0.5)])
    r_arr = np.asarray(r_list, dtype=np.float64)
    ts_arr = np.asarray(ts_list, dtype=np.int64)
    dec_ts = decompose_strategy_by_regime(r_arr, ["trend_up"] * r_arr.size, interval="4h", market="tradfi", timestamps=ts_arr)
    up_ts = [d for d in dec_ts if d["regime"] == "trend_up"][0]
    # 手工按真实交易日聚合验算
    daily_r = np.array([(1.0 + r_list[2 * d]) * (1.0 + r_list[2 * d + 1]) - 1.0 for d in range(40)], dtype=np.float64)
    rho1_d = float(np.corrcoef(daily_r[:-1], daily_r[1:])[0, 1])
    lo_d = math.sqrt(max(0.50, 1.0 + 2.0 * max(-0.25, min(0.65, rho1_d))))
    exp_ts_sr = (float(np.mean(daily_r)) / float(np.std(daily_r, ddof=1))) * math.sqrt(252.0) / lo_d
    assert up_ts["sharpe"] == pytest.approx(round(max(-8.0, min(8.0, exp_ts_sr)), 2), abs=0.02)


# =============================================================================
# 问题 5【P1】删除 abs(sr_ratio)，确保负夏普绝不报告正 Sortino，且正夏普排序正常
# =============================================================================
def test_round2_issue5_sortino_sign_consistent_with_negative_and_positive_sharpe() -> None:
    # 1) 红队原反例：22 个交易日 4h 加密 bar，两组约 ±2%~3% 收益模式交替，
    #    使 bar 算术均值微正（raw_bar_sharpe > 0）而日复利收益均值为负（sharpe < 0）
    pat_a = [0.032, -0.031, 0.031, -0.030, 0.030, -0.031]  # 算术均值 +0.000167，日复利 -0.00191
    pat_b = [0.028, -0.030, 0.033, -0.031, 0.031, -0.030]  # 算术均值 +0.000167，日复利 -0.00188
    bars: list[float] = []
    for d in range(22):
        bars.extend(pat_a if d % 2 == 0 else pat_b)
    r_neg_day = np.asarray(bars, dtype=np.float64)
    pos = np.ones_like(r_neg_day)
    t0 = 1_730_000_000 - (1_730_000_000 % 86400)
    ts_4h = np.array([t0 + i * 14400 for i in range(r_neg_day.size)], dtype=np.int64)

    stats_neg = _compute_perf_stats(r_neg_day, pos, "4h", market="crypto", timestamps=ts_4h)
    assert stats_neg["raw_bar_sharpe"] > 0.0
    assert stats_neg["sharpe"] < 0.0
    assert stats_neg["sortino"] < 0.0, "sharpe < 0 时 Sortino 绝对不可能为正（旧 Bug 报 +8.0）"

    # 2) 验证另一组严格 4 根模式 [0.032,-0.031,0.031,-0.030] 与 [0.028,-0.030,0.033,-0.031] 交替配 22 天日级时间戳
    pat4_a = [0.032, -0.031, 0.031, -0.030]
    pat4_b = [0.028, -0.030, 0.033, -0.031]
    r4_list: list[float] = []
    ts4_list: list[int] = []
    for d in range(22):
        r4_list.extend(pat4_a if d % 2 == 0 else pat4_b)
        for k in range(4):
            ts4_list.append(t0 + d * 86400 + k * 14400)
    r4 = np.asarray(r4_list, dtype=np.float64)
    stats_neg4 = _compute_perf_stats(r4, np.ones_like(r4), "4h", market="crypto", timestamps=np.asarray(ts4_list))
    assert stats_neg4["raw_bar_sharpe"] > 0.0
    assert stats_neg4["sharpe"] < 0.0
    assert stats_neg4["sortino"] <= 0.0

    # 3) 正夏普策略：Sortino 必须为正，且同均值下“下行波动更小”的策略 Sortino 严格更高（不触及 +8.0 截断上限）
    n_days = 120
    ts_d = np.array([t0 + d * 86400 for d in range(n_days)], dtype=np.int64)
    # 两组同日均值 (+0.0004)，r_good 下行波动更小，r_tail 左尾回撤更深
    r_good = np.array([0.0034 if i % 3 != 0 else -0.0056 for i in range(n_days)], dtype=np.float64)
    r_tail = np.array([0.0064 if i % 3 != 0 else -0.0116 for i in range(n_days)], dtype=np.float64)
    st_good = _compute_perf_stats(r_good, np.ones(n_days), "1d", market="crypto", timestamps=ts_d)
    st_tail = _compute_perf_stats(r_tail, np.ones(n_days), "1d", market="crypto", timestamps=ts_d)
    assert 0.0 < st_good["sharpe"] < 8.0 and 0.0 < st_good["sortino"] < 8.0
    assert 0.0 < st_tail["sharpe"] < 8.0 and 0.0 < st_tail["sortino"] < 8.0
    assert st_good["sortino"] > st_tail["sortino"]
