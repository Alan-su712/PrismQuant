"""P0-1 ~ P0-3 & P1-1 ~ P1-12 量化回测缺陷确定性回归测试套件（纯合成数据，零联网依赖）。"""

from __future__ import annotations

import math
from typing import Any

import numpy as np
import pytest

from quant_system.research_os.cross_sectional import (
    _align_universe_panel,
    _compute_drifted_weights,
    _compute_newey_west_tstat,
    compute_cs_momentum_factors,
    run_cross_sectional_momentum_analysis,
)
from quant_system.research_os.hmm_regime import (
    _bars_per_year,
    annual_trading_days,
    canonicalize_market,
    decompose_strategy_by_regime,
    fit_hmm_regimes,
)
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio
from quant_system.research_os.service import run_two_stage_simulation_service
from quant_system.research_os.two_stage_sim import (
    _compute_perf_stats,
    _run_stage_b_sim_core,
    _simulate_stage_a_next_open,
    _vectorized_hysteresis_pos,
    compute_calibrated_sharpe,
    compute_chase_slippage_bps,
    run_two_stage_simulation,
)


def _make_bar(
    t: int,
    o: float,
    c: float,
    *,
    h: float | None = None,
    l: float | None = None,
    v: float = 10_000.0,
    tbv_ratio: float = 0.55,
    n_trades: int = 120,
    oi: float = 0.0,
    funding_rate: float = 0.0,
    taker_ls_ratio: float = 1.0,
) -> dict[str, Any]:
    hi = max(o, c) * 1.002 if h is None else h
    lo = min(o, c) * 0.998 if l is None else l
    tbv = v * tbv_ratio
    return {
        "t": int(t),
        "o": float(o),
        "h": float(hi),
        "l": float(lo),
        "c": float(c),
        "v": float(v),
        "qv": float(v * c),
        "n": int(n_trades),
        "tbv": float(tbv),
        "tbqv": float(tbv * c),
        "oi": float(oi),
        "oi_usd": float(oi * c),
        "funding_rate": float(funding_rate),
        "taker_ls_ratio": float(taker_ls_ratio),
    }


def _make_synth_series(
    n: int,
    *,
    start_ts: int = 1_730_000_000,
    step_sec: int = 900,
    start_price: float = 100.0,
    drift: float = 0.0005,
    amp: float = 0.004,
    phase: float = 0.0,
    seed: int = 42,
    oi: float = 0.0,
    funding_rate: float = 0.0,
) -> list[dict[str, Any]]:
    rng = np.random.default_rng(seed)
    px = float(start_price)
    rows: list[dict[str, Any]] = []
    for k in range(n):
        r = drift + amp * math.sin(k / 7.0 + phase) + float(rng.normal(0.0, 0.003))
        o = px
        c = max(1.0, o * (1.0 + r))
        tbv_ratio = 0.62 if c >= o else 0.38
        rows.append(
            _make_bar(
                start_ts + k * step_sec,
                o,
                c,
                v=20_000.0 * (1.0 + 10.0 * abs(r)),
                tbv_ratio=tbv_ratio,
                n_trades=100 + int(abs(r) * 5000),
                oi=oi,
                funding_rate=funding_rate,
            )
        )
        px = c
    return rows


# =============================================================================
# P0-1: 上市前不得回填未来 K 线，未来 funding/OI 不得进入历史
# =============================================================================
def test_p0_1_no_pre_listing_future_backfill_and_oi_coverage() -> None:
    T = 500
    split = 400
    t0 = 1_730_000_000
    step = 900

    base_panel: dict[str, list[dict[str, Any]]] = {}
    for idx in range(6):
        base_panel[f"OLD{idx}"] = _make_synth_series(
            T,
            start_ts=t0,
            step_sec=step,
            start_price=100.0 + idx * 10.0,
            drift=0.0002 * (idx - 2.5),
            phase=idx * 0.7,
            seed=100 + idx,
            oi=0.0,
            funding_rate=0.0,
        )

    panel_with_new = {k: [dict(b) for b in v] for k, v in base_panel.items()}
    # 2 个仅在 t=401 与 t=402 之后上市的新标的，首根 funding_rate=0.0123, oi=1.0
    for new_i, start_idx in enumerate((401, 402)):
        new_bars = _make_synth_series(
            T - start_idx,
            start_ts=t0 + start_idx * step,
            step_sec=step,
            start_price=50.0 + new_i * 5.0,
            drift=0.0004,
            seed=200 + new_i,
            oi=1.0,
            funding_rate=0.0123,
        )
        new_bars[0]["funding_rate"] = 0.0123
        new_bars[0]["oi"] = 1.0
        panel_with_new[f"NEW{new_i}"] = new_bars

    aligned_base = _align_universe_panel(base_panel)
    aligned_new = _align_universe_panel(panel_with_new)
    assert aligned_base["ok"] and aligned_new["ok"]
    assert aligned_new["T"] == T
    assert aligned_new["N"] == 8

    idx_new0 = aligned_new["symbols"].index("NEW0")
    idx_new1 = aligned_new["symbols"].index("NEW1")
    obs_mask = aligned_new["observed_mask"]
    oi_mask = aligned_new["oi_observed_mask"]

    # t < 401 时新标的完全未上市，不得伪造 close / oi / funding
    assert not np.any(obs_mask[:401, idx_new0])
    assert not np.any(obs_mask[:402, idx_new1])
    assert not np.any(oi_mask[:401, idx_new0])
    assert not np.any(oi_mask[:402, idx_new1])
    assert np.all(np.isnan(aligned_new["tensors"]["close"][:401, idx_new0]))
    assert np.all(np.isnan(aligned_new["tensors"]["oi"][:401, idx_new0]))
    assert np.all(np.isnan(aligned_new["tensors"]["funding_pressure"][:401, idx_new0]))

    # split 前（[:400]）真实 OI 覆盖率必须严格为 0，绝不得算成 25%
    is_oi_cov = float(np.sum(oi_mask[:split])) / float(np.sum(obs_mask[:split]))
    assert is_oi_cov == pytest.approx(0.0)

    fac_base = compute_cs_momentum_factors(aligned_base, oos_split=split)
    fac_new = compute_cs_momentum_factors(aligned_new, oos_split=split)

    # t < 401 时新标的在所有因子中均为 NaN
    for fid, mat in fac_new.items():
        assert np.all(np.isnan(mat[:401, idx_new0])), f"{fid} leaked pre-listing into NEW0"
        assert np.all(np.isnan(mat[:402, idx_new1])), f"{fid} leaked pre-listing into NEW1"

    # t=0 与 t=400 处，老标的 oi_funding_momentum 不得受未来字段任何影响
    old_idx_new = [aligned_new["symbols"].index(f"OLD{i}") for i in range(6)]
    old_idx_base = [aligned_base["symbols"].index(f"OLD{i}") for i in range(6)]
    for check_t in (0, 400):
        np.testing.assert_allclose(
            fac_new["oi_funding_momentum"][check_t, old_idx_new],
            fac_base["oi_funding_momentum"][check_t, old_idx_base],
            rtol=0.0,
            atol=1e-12,
            equal_nan=True,
        )

    # 端到端分析中 split 前 OI 覆盖率也必须报告为 0.0%（而非 25%）
    res = run_cross_sectional_momentum_analysis(
        panel_with_new,
        factor_id="oi_funding_momentum",
        forward_horizon=8,
        interval="15m",
        market="crypto",
        oos_ratio=0.20,
    )
    assert res["ok"] is True
    assert res["summary"]["is_oi_coverage_pct"] == pytest.approx(0.0)


# =============================================================================
# P0-2: 标的池和时间戳不得使用全样本未来可得性
# =============================================================================
def test_p0_2_point_in_time_universe_delisting_and_future_invariance() -> None:
    t0 = 1_730_000_000
    step = 3600

    # 场景 A：总长 T=990，6 个全程标的 + 1 个仅在最后 10% 上市且只有 99 根 K 线的标的
    T_long = 990
    panel_a: dict[str, list[dict[str, Any]]] = {
        f"CORE{i}": _make_synth_series(
            T_long, start_ts=t0, step_sec=step, drift=0.0002 * (i - 2.5), seed=300 + i
        )
        for i in range(6)
    }
    late_start = T_long - 99  # 891，恰好最后 10%
    panel_a["LATE99"] = _make_synth_series(
        99, start_ts=t0 + late_start * step, step_sec=step, drift=0.003, seed=399
    )

    al_a = _align_universe_panel(panel_a)
    assert al_a["ok"] is True
    late_j = al_a["symbols"].index("LATE99")
    split_80 = int(T_long * 0.80)
    assert not np.any(al_a["observed_mask"][:split_80, late_j])
    assert not np.any(al_a["tradable_mask"][:split_80, late_j])
    fac_a = compute_cs_momentum_factors(al_a, oos_split=split_80)
    for fid, mat in fac_a.items():
        assert np.all(np.isnan(mat[:split_80, late_j])), f"LATE99 appeared in first 80% of {fid}"
    cs_a = run_cross_sectional_momentum_analysis(
        panel_a, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto"
    )
    assert cs_a["ok"] is True
    for rec in cs_a["rebal_audit"]:
        if rec["t"] < split_80:
            assert "LATE99" not in rec["universe"]

    # 场景 B：T=260，6 个全程标的 + 1 个早期活跃但全样本仅 79 根且随后退出的标的
    T_mid = 260
    panel_b: dict[str, list[dict[str, Any]]] = {
        f"CORE{i}": _make_synth_series(
            T_mid, start_ts=t0, step_sec=step, drift=0.0001 * (i - 2.5), seed=400 + i
        )
        for i in range(6)
    }
    # 早期强势上涨的 79 根标（t=0..78），随后退市
    panel_b["EARLY79"] = _make_synth_series(
        79, start_ts=t0, step_sec=step, drift=0.004, amp=0.001, seed=479
    )

    al_b = _align_universe_panel(panel_b)
    assert al_b["ok"] is True
    assert "EARLY79" in al_b["symbols"], "全样本仅 79 根的早期活跃标的不得被 len(bars)>=80 规则剔除"
    e_j = al_b["symbols"].index("EARLY79")
    assert np.all(al_b["tradable_mask"][:79, e_j])
    assert not np.any(al_b["tradable_mask"][79:, e_j]), "退市后不得继续保留在 tradable_mask 中"

    cs_b = run_cross_sectional_momentum_analysis(
        panel_b, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto"
    )
    assert cs_b["ok"] is True
    early_steps = [r for r in cs_b["rebal_audit"] if 25 <= r["t"] < 79]
    post_steps = [r for r in cs_b["rebal_audit"] if r["t"] >= 79]
    assert early_steps and all("EARLY79" in r["universe"] for r in early_steps)
    assert post_steps and all("EARLY79" not in r["universe"] for r in post_steps)
    assert all("EARLY79" not in r["ls_weights"] for r in post_steps)
    assert all("EARLY79" not in r["gp_ls_weights"] for r in post_steps)

    # 场景 C：变更未来区段数据（t > 140 删改价格、新增 6 个未来新标、让一老标在 t=180 退市），
    # 不得改变 t <= 140 任一时点的 universe、持仓资格或历史时间戳
    cutoff = 140
    panel_c = {k: [dict(b) for b in v] for k, v in panel_b.items()}
    # 未来截断 CORE0 退市，剧烈改动其他老标未来价格，并新增 6 个未来新标
    panel_c["CORE0"] = panel_c["CORE0"][:180]
    for sym in ("CORE1", "CORE2", "CORE3", "CORE4", "CORE5"):
        for b in panel_c[sym][cutoff + 1 :]:
            b["c"] *= 2.5
            b["h"] *= 2.5
            b["l"] *= 2.5
            b["o"] *= 2.5
    for k in range(6):
        panel_c[f"FUTURE_NEW_{k}"] = _make_synth_series(
            T_mid - (cutoff + 10),
            start_ts=t0 + (cutoff + 10) * step,
            step_sec=step,
            seed=500 + k,
        )

    cs_c = run_cross_sectional_momentum_analysis(
        panel_c, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto"
    )
    assert cs_c["ok"] is True
    hist_b = [r for r in cs_b["rebal_audit"] if r["t"] <= cutoff]
    hist_c = [r for r in cs_c["rebal_audit"] if r["t"] <= cutoff]
    assert len(hist_b) == len(hist_c) and len(hist_b) > 0
    for rb, rc in zip(hist_b, hist_c):
        assert rb["t"] == rc["t"]
        assert rb["universe"] == rc["universe"]


# =============================================================================
# P0-3: 消除同收盘价执行前视（Cross-Sectional 与 Two-Stage Sim）
# =============================================================================
def test_p0_3_eliminate_same_close_lookahead_cross_sectional_and_two_stage() -> None:
    t0 = 1_730_000_000
    step = 3600
    T = 240
    h = 8
    panel: dict[str, list[dict[str, Any]]] = {
        f"SYM{i}": _make_synth_series(
            T, start_ts=t0, step_sec=step, start_price=100.0 + i * 5.0, drift=0.0003 * (i - 2.5), seed=600 + i
        )
        for i in range(6)
    }

    res_base = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=h, interval="1h", market="crypto", fee_bps_one_way=0.0
    )
    assert res_base["ok"] is True
    assert res_base["execution_rule"] == "t_minus_1_signal_to_t_close"

    # 选定一个 IS 调仓时点 t_pick：扰动 close[t_pick] 与 close[t_pick + h] 不得改变 t_pick 的持仓权重
    target_step = res_base["rebal_audit"][3]
    t_pick = int(target_step["t"])
    assert target_step["signal_t"] == t_pick - 1

    # 仅扰动 OOS 内调仓点或 t_pick 及之后（为避免影响 IS 定向，挑一个 OOS 调仓点同时检验 IS/OOS 权重不变）
    oos_steps = [r for r in res_base["rebal_audit"] if r["t"] >= res_base["oos_split_idx"]]
    assert oos_steps
    t_oos = int(oos_steps[0]["t"])
    panel_pert = {k: [dict(b) for b in v] for k, v in panel.items()}
    # 极端反向扰动 close[t_oos] 和 close[t_oos + h]
    for idx_s, sym in enumerate(panel_pert):
        mult = 1.6 if idx_s % 2 == 0 else 0.55
        for idx_t in (t_oos, min(T - 1, t_oos + h)):
            panel_pert[sym][idx_t]["c"] *= mult
            panel_pert[sym][idx_t]["h"] = max(panel_pert[sym][idx_t]["h"], panel_pert[sym][idx_t]["c"])
            panel_pert[sym][idx_t]["l"] = min(panel_pert[sym][idx_t]["l"], panel_pert[sym][idx_t]["c"])

    res_pert = run_cross_sectional_momentum_analysis(
        panel_pert, factor_id="csmom_vol_adj", forward_horizon=h, interval="1h", market="crypto", fee_bps_one_way=0.0
    )
    assert res_pert["ok"] is True
    oos_pert = [r for r in res_pert["rebal_audit"] if r["t"] == t_oos][0]
    assert oos_pert["ls_weights"] == oos_steps[0]["ls_weights"]
    assert oos_pert["cta_weights"] == oos_steps[0]["cta_weights"]
    assert oos_pert["gp_ls_weights"] == oos_steps[0]["gp_ls_weights"]

    # 验证 Two-Stage Stage A/B 的 Next-Bar Open 执行：收益严格从成交价 open[i] 起算，绝不把 open[i] 之前的隔夜跳空算给新仓位
    opens = np.array([100.0, 100.0, 110.0, 110.0, 110.0], dtype=np.float64)  # bar 2 跳空 +10% 开盘
    closes = np.array([100.0, 100.0, 112.2, 112.2, 112.2], dtype=np.float64)  # bar 2 盘中 +2%
    highs = closes * 1.001
    lows = opens * 0.999
    vols = np.full(5, 100_000.0)
    rv = np.full(5, 0.002)
    sig_z = np.array([0.0, 3.0, 0.0, 0.0, 0.0], dtype=np.float64)  # bar 1 收盘才产生信号
    pos_target = _vectorized_hysteresis_pos(sig_z, 0.85, 0.15, True)

    pos_a, ret_a, _, _ = _simulate_stage_a_next_open(opens, closes, pos_target, fast_fee=0.0, liquidate_end=False)
    sim_b = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_target, ["trend_up"] * 5,
        interval="15m", market="crypto",
        taker_fee_bps=0.0, maker_fee_bps=0.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=99.0, liquidate_end=False,
    )
    # 建仓发生在 bar 2 开盘（open[2]=110），收益必须严格是盘中 (112.2-110)/110 = +2.0%，绝不含跳空 +10%
    assert pos_a[2] == pytest.approx(1.0)
    assert sim_b["pos_sim"][2] == pytest.approx(1.0)
    assert ret_a[2] == pytest.approx(0.02, rel=1e-9)
    assert sim_b["ret_sim"][2] == pytest.approx(0.02, rel=1e-9)
    assert ret_a[1] == pytest.approx(0.0)
    assert sim_b["ret_sim"][1] == pytest.approx(0.0)


# =============================================================================
# P1-1: Newey-West 在重叠期 h 较大时不得截断到 n_eff//3
# =============================================================================
def test_p1_1_newey_west_no_truncation_to_n_div_3_and_insufficient_obs_invalid() -> None:
    # 场景 1：h=48, T=148（有效 IS IC 观测仅 ~45-46 根，远不足以估计 L=47 阶自协方差）
    T = 148
    h = 48
    t0 = 1_730_000_000
    panel = {
        f"S{i}": _make_synth_series(T, start_ts=t0, step_sec=3600, drift=0.0005 * (i - 2.5), seed=700 + i)
        for i in range(6)
    }
    res = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=h, interval="1h", market="crypto"
    )
    assert res["ok"] is True
    sm = res["summary"]
    assert sm["is_t_stat"] is None, "h=48、T=148 有效样本不足时不得悄悄截断到 max_lag=15 输出有限 t 值"
    assert sm["is_t_stat_valid"] is False
    assert sm["is_hac_lag"] is None
    assert sm["is_hac_status"] in {"INSUFFICIENT_SAMPLES_FOR_HAC", "INSUFFICIENT_SAMPLES"}
    # 依赖显著性的反向定向必须不通过（保持默认 momentum）
    for row in res["leaderboard"]:
        assert row["is_t_stat"] is None
        assert row["is_t_stat_valid"] is False
        assert row["direction"] == "momentum"

    # 场景 2：样本量充足时验证实际滞后阶数精确达到 h - 1，且保留 Bartlett 权重 1 - lag/(L+1) 与 2x 系数
    rng = np.random.default_rng(123)
    n_big = 200
    h_big = 48
    x = 0.05 + rng.normal(0.0, 0.2, size=n_big)
    hac = _compute_newey_west_tstat(x, horizon=h_big)
    assert hac["t_stat_valid"] is True
    assert hac["hac_lag"] == h_big - 1 == 47
    # 手工 Bartlett 精确验算
    mu = float(np.mean(x))
    u = x - mu
    L = h_big - 1
    nw_manual = float(np.dot(u, u)) / n_big
    for lag in range(1, L + 1):
        w_k = 1.0 - lag / (L + 1.0)
        g_k = float(np.dot(u[lag:], u[:-lag])) / n_big
        nw_manual += 2.0 * w_k * g_k
    assert hac["nw_var"] == pytest.approx(nw_manual, rel=1e-12)
    assert hac["t_stat"] == pytest.approx(mu / math.sqrt(nw_manual / n_big), rel=1e-12)


# =============================================================================
# P1-2: 禁止用 0.5*gamma0 人为托底 Newey-West 方差
# =============================================================================
def test_p1_2_newey_west_no_half_gamma0_floor_and_non_positive_var_invalid() -> None:
    # 1) 偶数长度交替残差 u_t = a * (-1)^t, h=2 => 原始 NW 方差精确为 a^2 / n（而非 0.5 * a^2）
    n = 20
    a = 0.2
    mu = 0.05
    arr = np.array([mu + (a if t % 2 == 0 else -a) for t in range(n)], dtype=np.float64)
    hac = _compute_newey_west_tstat(arr, horizon=2)
    expected_nw_var = (a ** 2) / n  # 0.002，远小于旧错误下限 0.5 * gamma0 = 0.02
    expected_t = mu / math.sqrt(expected_nw_var / n)

    assert hac["t_stat_valid"] is True
    assert hac["nw_var"] == pytest.approx(expected_nw_var, rel=1e-12)
    assert hac["nw_var"] < 0.5 * hac["gamma0"]
    assert hac["t_stat"] == pytest.approx(expected_t, rel=1e-12)

    # 2) 会得到非正方差的样本必须标记不可用，绝不套固定下限返回有限 t 值
    const_arr = np.full(24, 0.05, dtype=np.float64)
    hac_zero = _compute_newey_west_tstat(const_arr, horizon=2)
    assert hac_zero["t_stat"] is None
    assert hac_zero["t_stat_valid"] is False
    assert hac_zero["hac_status"] == "NON_POSITIVE_VARIANCE"

    # 无偏分母下交替残差产生 0 方差（以及 h=3 严格负方差）同样必须返回不可用
    hac_unbiased_zero = _compute_newey_west_tstat(arr, horizon=2, autocov_divisor="n-k")
    assert hac_unbiased_zero["t_stat"] is None
    assert hac_unbiased_zero["t_stat_valid"] is False
    assert hac_unbiased_zero["hac_status"] == "NON_POSITIVE_VARIANCE"


# =============================================================================
# P1-3: 修复加密 1d 年化根数（365 而非 252）与 365 天日历一致性
# =============================================================================
def test_p1_3_crypto_1d_annualization_365_and_calendar_consistency() -> None:
    assert _bars_per_year("1d", market="crypto") == pytest.approx(365.0)
    assert _bars_per_year("1w", market="crypto") == pytest.approx(365.0 / 7.0)
    assert _bars_per_year("1mo", market="crypto") == pytest.approx(12.0)
    assert _bars_per_year("4h", market="crypto") == pytest.approx(365.0 * 6.0)
    assert _bars_per_year("1h", market="crypto") == pytest.approx(365.0 * 24.0)
    assert _bars_per_year("15m", market="crypto") == pytest.approx(365.0 * 96.0)
    # TradFi 周期不回归
    assert _bars_per_year("1d", market="tradfi") == pytest.approx(252.0)
    assert _bars_per_year("15m", market="tradfi") == pytest.approx(6552.0)
    assert _bars_per_year("1h", market="tradfi") == pytest.approx(1638.0)

    # 数值校验日频加密波动、夏普与 CAGR 均严格使用 365 天口径
    n_days = 365
    t0 = 1_730_000_000
    ts = np.array([t0 + i * 86400 for i in range(n_days)], dtype=np.int64)
    # 交替收益：均值为正、标准差已知，验证 raw_bar_sharpe 使用 sqrt(365) 且 365 天 CAGR == 总收益
    rets = np.array([0.002 if i % 2 == 0 else -0.0005 for i in range(n_days)], dtype=np.float64)
    pos = np.ones(n_days, dtype=np.float64)
    cal_sr, raw_sr, sample_days, _ = compute_calibrated_sharpe(rets, "1d", market="crypto", timestamps=ts)
    expected_raw_sr = (float(np.mean(rets)) / float(np.std(rets))) * math.sqrt(365.0)
    assert raw_sr == pytest.approx(expected_raw_sr, rel=1e-6)
    assert sample_days == pytest.approx(365.0)

    perf = _compute_perf_stats(rets, pos, "1d", market="crypto", timestamps=ts)
    # 恰好 365 根 1d 加密数据 -> years == 1.0 -> CAGR 精确等于 total_return_pct
    assert perf["cagr_pct"] == pytest.approx(perf["total_return_pct"], abs=0.05)

    # HMM 1d 加密年化波动也使用 365 口径
    daily_candles = _make_synth_series(120, start_ts=t0, step_sec=86400, seed=811)
    hmm_1d = fit_hmm_regimes(daily_candles, interval="1d", market="crypto", train_end=96, causal_only=True)
    assert hmm_1d["ok"] is True
    assert hmm_1d["bars_per_year"] == pytest.approx(365.0)


# =============================================================================
# P1-4: 统一市场识别（tradfi 别名与 crypto），年化、funding、vol_scale 与区间分解一致
# =============================================================================
def test_p1_4_canonical_market_consistency_aliases_funding_vol_scale_and_regime() -> None:
    tradfi_aliases = ("tradfi", "tradfi_50", "us", "us_equity", "stock", "equity")
    for alias in tradfi_aliases:
        assert canonicalize_market(alias) == "tradfi"
        assert annual_trading_days(alias) == pytest.approx(252.0)
        assert _bars_per_year("15m", market=alias) == pytest.approx(6552.0)
    assert canonicalize_market("crypto") == "crypto"
    assert annual_trading_days("crypto") == pytest.approx(365.0)
    assert _bars_per_year("15m", market="crypto") == pytest.approx(35040.0)

    # 美股 15m：bpy=6552, rv=0.002 => ann_vol ≈ 16.19%, target_vol_ann=0.25 => vol_scale == 1.0
    n = 120
    t0 = 1_730_000_000
    candles = _make_synth_series(n, start_ts=t0, step_sec=900, seed=901)
    opens = np.array([c["o"] for c in candles], dtype=np.float64)
    highs = np.array([c["h"] for c in candles], dtype=np.float64)
    lows = np.array([c["l"] for c in candles], dtype=np.float64)
    closes = np.array([c["c"] for c in candles], dtype=np.float64)
    vols = np.array([c["v"] for c in candles], dtype=np.float64)
    rv_const = np.full(n, 0.002, dtype=np.float64)
    pos_t = np.ones(n, dtype=np.float64)

    sim_tradfi = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv_const, pos_t, ["trend_up"] * n,
        interval="15m", market="us_equity",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.6,
        queue_fill_prob=0.72, funding_annual_bps=900.0, target_vol_ann=0.25,
        high_vol_scale=0.35, max_dd_halt_pct=20.0,
    )
    ann_vol_expected = 0.002 * math.sqrt(6552.0)
    assert ann_vol_expected == pytest.approx(0.16188885, rel=1e-4)
    assert sim_tradfi["bars_per_year"] == pytest.approx(6552.0)
    assert np.allclose(sim_tradfi["vol_scale_arr"], 1.0)
    # tradfi 0.35 折扣只应用一次
    expected_tradfi_fund = (900.0 * 1e-4 / 6552.0) * 0.35
    assert sim_tradfi["funding_per_bar"] == pytest.approx(expected_tradfi_fund, rel=1e-12)

    # 对比 tradfi、us_equity、tradfi_50 在显式融资费率下端到端两阶段模拟结果完全一致，且 0.35 折扣只应用一次
    r_tradfi = run_two_stage_simulation(candles, interval="15m", market="tradfi", funding_annual_bps=900.0)
    r_useq = run_two_stage_simulation(candles, interval="15m", market="us_equity", funding_annual_bps=900.0)
    r_t50 = run_two_stage_simulation(candles, interval="15m", market="tradfi_50", funding_annual_bps=900.0)
    r_crypto = run_two_stage_simulation(candles, interval="15m", market="crypto")

    for r_alias in (r_useq, r_t50):
        assert r_alias["bars_per_year"] == pytest.approx(6552.0)
        assert r_alias["stage_b_simulation"]["execution_diagnostics"]["funding_per_bar"] == pytest.approx(expected_tradfi_fund, rel=1e-12)
        assert r_alias["stage_b_simulation"]["metrics"] == r_tradfi["stage_b_simulation"]["metrics"]
        assert r_alias["stage_b_simulation"]["regime_breakdown"] == r_tradfi["stage_b_simulation"]["regime_breakdown"]
    # 默认不传 funding_annual_bps 时，美股现货无永续资金费率（0.0）
    r_tradfi_default = run_two_stage_simulation(candles, interval="15m", market="tradfi")
    assert r_tradfi_default["stage_b_simulation"]["execution_diagnostics"]["funding_per_bar"] == pytest.approx(0.0)
    assert r_crypto["bars_per_year"] == pytest.approx(35040.0)
    assert r_crypto["stage_b_simulation"]["execution_diagnostics"]["funding_per_bar"] == pytest.approx(900.0 * 1e-4 / 35040.0, rel=1e-12)

    # regime 分解：美股 15m 每天 26 根（252 日口径），加密 15m 每天 96 根（365 日口径）
    bar_rets = np.full(104, 0.0005, dtype=np.float64)
    regs = ["trend_up"] * 104
    dec_us = decompose_strategy_by_regime(bar_rets, regs, interval="15m", market="us_equity")
    dec_t50 = decompose_strategy_by_regime(bar_rets, regs, interval="15m", market="tradfi_50")
    dec_cr = decompose_strategy_by_regime(bar_rets, regs, interval="15m", market="crypto")
    up_us = [d for d in dec_us if d["regime"] == "trend_up"][0]
    up_t50 = [d for d in dec_t50 if d["regime"] == "trend_up"][0]
    up_cr = [d for d in dec_cr if d["regime"] == "trend_up"][0]
    assert up_us["bars_per_day"] == 26 and up_us["annual_days"] == pytest.approx(252.0)
    assert up_t50["bars_per_day"] == 26 and up_t50["annual_days"] == pytest.approx(252.0)
    assert up_cr["bars_per_day"] == 96 and up_cr["annual_days"] == pytest.approx(365.0)


# =============================================================================
# P1-5: DSR 必须按样本实际频率/市场年化，不能一律除 sqrt(252)
# =============================================================================
def test_p1_5_dsr_frequency_alignment_crypto_365_and_sample_sizes() -> None:
    sr_daily = 0.10
    sr_ann_crypto = sr_daily * math.sqrt(365.0)

    # 加密日频日夏普 0.10、n_days=252、n_trials=15、峰度 3、偏度 0：
    # sigma_sr_d 与 sr_d 均按 sqrt(eff_ppy) 同频缩放 -> 精确约 0.8215（绝非误按 252 还原的 0.8660）
    d_by_mkt = compute_deflated_sharpe_ratio(
        sr_ann_crypto, n_obs=252, n_trials=15, skewness=0.0, kurtosis=3.0, market="crypto"
    )
    d_by_ppy = compute_deflated_sharpe_ratio(
        sr_ann_crypto, n_obs=252, n_trials=15, skewness=0.0, kurtosis=3.0, periods_per_year=365.0
    )
    d_raw = compute_deflated_sharpe_ratio(
        sr_daily, n_obs=252, n_trials=15, skewness=0.0, kurtosis=3.0, market="crypto", is_annualized=False
    )
    for res in (d_by_mkt, d_by_ppy, d_raw):
        assert res["dsr_prob"] == pytest.approx(0.8215, abs=1e-4)
        assert abs(res["dsr_prob"] - 0.8660) > 0.04

    # 验证 n_days=60 等不同样本量（防止硬编码单点）
    d_60 = compute_deflated_sharpe_ratio(
        sr_ann_crypto, n_obs=60, n_trials=15, skewness=0.0, kurtosis=3.0, market="crypto"
    )
    assert d_60["dsr_prob"] == pytest.approx(0.6724, abs=1e-4)
    d_120 = compute_deflated_sharpe_ratio(
        sr_ann_crypto, n_obs=120, n_trials=15, skewness=0.0, kurtosis=3.0, market="crypto"
    )
    assert d_60["dsr_prob"] < d_120["dsr_prob"] < d_by_mkt["dsr_prob"]

    # P1-15: 跨频率量纲一致性（月频 12 / 周频 52 / 日频 252 / 加密日频 365 / 4h 2190 / 小时频 8760）
    # 年化零假设最大期望夏普 expected_max_null_sharpe 必须跨频率严格不变，且同样本年数(2年)下 DSR 保持稳定
    dsr_by_freq: dict[float, dict[str, Any]] = {}
    for ppy in (12.0, 52.0, 252.0, 365.0, 2190.0, 8760.0):
        n_obs_2y = int(round(2.0 * ppy)) + 1
        dsr_by_freq[ppy] = compute_deflated_sharpe_ratio(
            1.5, n_obs=n_obs_2y, n_trials=15, trials_sharpe_std=0.45, skewness=0.0, kurtosis=3.0, periods_per_year=ppy
        )
    null_srs = [d["expected_max_null_sharpe"] for d in dsr_by_freq.values()]
    assert all(x == pytest.approx(null_srs[0], abs=1e-3) for x in null_srs)
    # 2 年样本、年化夏普 1.5 下，小时频(8760)绝不崩溃（旧硬编码 sqrt(252) 会崩溃至 <0.10），周频(52)绝不虚高
    assert dsr_by_freq[8760.0]["dsr_prob"] == pytest.approx(dsr_by_freq[252.0]["dsr_prob"], abs=0.02)
    assert dsr_by_freq[52.0]["dsr_prob"] == pytest.approx(dsr_by_freq[252.0]["dsr_prob"], abs=0.02)
    # 保留日频 252 精确行为不变
    d_252_ref = compute_deflated_sharpe_ratio(
        0.10 * math.sqrt(252.0), n_obs=252, n_trials=15, skewness=0.0, kurtosis=3.0, periods_per_year=252.0
    )
    assert d_252_ref["dsr_prob"] == pytest.approx(0.7844, abs=1e-4)

    # 验证 two_stage_sim._compute_perf_stats 在加密日频下按 365 还原，不再固定除以 sqrt(252)
    rng = np.random.default_rng(77)
    n_days = 252
    t0 = 1_730_000_000
    ts = np.array([t0 + i * 86400 for i in range(n_days)], dtype=np.int64)
    noise = rng.normal(0.0, 1.0, size=n_days)
    noise = (noise - np.mean(noise)) / np.std(noise, ddof=1)
    daily_rets = 0.001 + 0.01 * noise  # 日夏普精确约 0.10
    perf_cr = _compute_perf_stats(daily_rets, np.ones(n_days), "1d", n_trials=15, market="crypto", timestamps=ts)
    cal_sr_exact, _, _, _ = compute_calibrated_sharpe(daily_rets, "1d", market="crypto", timestamps=ts)
    expected_from_cal = compute_deflated_sharpe_ratio(
        cal_sr_exact, n_obs=252, n_trials=15, market="crypto"
    )["dsr_prob"]
    wrong_252_val = compute_deflated_sharpe_ratio(
        cal_sr_exact, n_obs=252, n_trials=15, periods_per_year=252.0
    )["dsr_prob"]
    assert perf_cr["dsr_prob"] == pytest.approx(expected_from_cal, abs=1e-4)
    assert perf_cr["dsr_prob"] < wrong_252_val - 0.02


# =============================================================================
# P1-6: 换手必须按持有期漂移后的真实权重计算，并计入期末清仓（q/LS/GP/CTA 全覆盖）
# =============================================================================
def test_p1_6_drifted_weight_turnover_zero_target_and_terminal_liquidation() -> None:
    # 1) 核心数值验收：w=[0.5, 0.5], 收益 [100%, 0%] => 漂移权重 [2/3, 1/3] => 换手=1/3, 单边4bp成本=1.3333bp
    w0 = np.array([0.5, 0.5], dtype=np.float64)
    r_pos = np.array([1.0, 0.0], dtype=np.float64)
    w_drift = _compute_drifted_weights(w0, r_pos)
    assert w_drift[0] == pytest.approx(2.0 / 3.0, rel=1e-12)
    assert w_drift[1] == pytest.approx(1.0 / 3.0, rel=1e-12)
    turnover = float(np.sum(np.abs(w0 - w_drift)))
    assert turnover == pytest.approx(1.0 / 3.0, rel=1e-12)
    cost_bps = turnover * 4.0
    assert cost_bps == pytest.approx(4.0 / 3.0, rel=1e-12)

    # 2) 反向收益导致的漂移（多空 [0.5, -0.5] 遇 [+20%, -20%] 及 [+20%, +20%]）
    w_ls = np.array([0.5, -0.5], dtype=np.float64)
    w_ls_d1 = _compute_drifted_weights(w_ls, np.array([0.20, -0.20]))
    assert w_ls_d1[0] == pytest.approx(0.5, rel=1e-12)
    assert w_ls_d1[1] == pytest.approx(-1.0 / 3.0, rel=1e-12)
    assert float(np.sum(np.abs(w_ls - w_ls_d1))) == pytest.approx(1.0 / 6.0, rel=1e-12)

    w_ls_d2 = _compute_drifted_weights(w_ls, np.array([0.20, 0.20]))
    assert w_ls_d2[0] == pytest.approx(0.60, rel=1e-12)
    assert w_ls_d2[1] == pytest.approx(-0.60, rel=1e-12)
    assert float(np.sum(np.abs(w_ls - w_ls_d2))) == pytest.approx(0.20, rel=1e-12)

    # 3) 端到端覆盖 Q 分组、LS、GP、CTA 四类：排名稳定但存在收益漂移 + CTA 中间归零 + 期末强制清仓
    t0 = 1_730_000_000
    step = 3600
    T = 180
    panel: dict[str, list[dict[str, Any]]] = {}
    # 前半段稳健分化（CTA 持仓），中段全体转为下行（触发 CTA 中间目标归零），末段恢复上涨（期末持仓需清仓）
    for idx in range(6):
        px = 100.0 + idx * 5.0
        rows: list[dict[str, Any]] = []
        for k in range(T):
            if 75 <= k < 125:
                drift = -0.008 + idx * 0.0005  # 全部下跌，驱动 TSMOM < 0 迫使 CTA 归零
            else:
                drift = -0.001 + idx * 0.0022  # 强截面分化，同时同组内存在收益漂移
            o = px
            c = max(1.0, o * (1.0 + drift))
            rows.append(_make_bar(t0 + k * step, o, c, v=50_000.0, tbv_ratio=0.6 if drift > 0 else 0.4, oi=100.0))
            px = c
        panel[f"A{idx}"] = rows

    res_0 = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto", fee_bps_one_way=0.0
    )
    res_4 = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=8, interval="1h", market="crypto", fee_bps_one_way=4.0
    )
    assert res_0["ok"] and res_4["ok"]
    sm0 = res_0["summary"]
    sm4 = res_4["summary"]

    # 零费率下四类毛净值 == 净净值
    assert sm0["ls_total_ret_pct"] == pytest.approx(sm0["ls_gross_total_ret_pct"], abs=1e-6)
    assert sm0["cta_top_total_ret_pct"] == pytest.approx(sm0["cta_top_gross_total_ret_pct"], abs=1e-6)
    assert sm0["q_final_returns_pct"] == sm0["q_gross_final_returns_pct"]
    assert sm0["gp_comparison"]["gp_net_total_ret_pct"] == pytest.approx(sm0["gp_comparison"]["gp_gross_total_ret_pct"], abs=1e-6)

    # 4bp 费率下四类全部发生真实换手与期末清仓，净收益均严格低于毛收益
    tl = sm4["terminal_liquidation"]
    assert all(x > 0.0 for x in tl["q_turnovers"])
    assert tl["ls_turnover"] > 0.0
    assert tl["gp_ls_turnover"] > 0.0
    assert tl["gp_ref_turnover"] > 0.0
    assert tl["cta_turnover"] > 0.0

    assert sm4["ls_total_ret_pct"] < sm4["ls_gross_total_ret_pct"]
    assert sm4["cta_top_total_ret_pct"] < sm4["cta_top_gross_total_ret_pct"]
    assert sm4["gp_comparison"]["gp_net_total_ret_pct"] < sm4["gp_comparison"]["gp_gross_total_ret_pct"]
    for q_net, q_gross in zip(sm4["q_final_returns_pct"], sm4["q_gross_final_returns_pct"]):
        assert q_net < q_gross

    # 验证 CTA 确实经历了持仓 -> 中间归零（发生清仓换手）-> 重新开仓
    cta_non_empty = [bool(r["cta_weights"]) for r in res_4["rebal_audit"]]
    assert any(cta_non_empty) and any(not x for x in cta_non_empty)
    zero_after_pos = [
        res_4["rebal_audit"][k]["turnovers"]["cta"]
        for k in range(1, len(res_4["rebal_audit"]))
        if cta_non_empty[k - 1] and not cta_non_empty[k]
    ]
    assert zero_after_pos and all(t_val > 0.5 for t_val in zero_after_pos)


# =============================================================================
# P1-7: 对齐 Stage A 与 Stage B 的执行延迟及多空切换时点
# =============================================================================
def test_p1_7_stage_a_and_stage_b_aligned_execution_latency_and_flip() -> None:
    n = 12
    opens = np.full(n, 100.0, dtype=np.float64)
    closes = np.array([100.0, 100.0, 103.0, 103.0, 103.0, 103.0, 99.0, 99.0, 99.0, 99.0, 99.0, 99.0], dtype=np.float64)
    # 令 open[i] == close[i-1]，方便直接看每根 bar 的盘中收益
    for i in range(1, n):
        opens[i] = closes[i - 1]
    highs = np.maximum(opens, closes) * 1.001
    lows = np.minimum(opens, closes) * 0.999
    vols = np.full(n, 100_000.0)
    rv = np.full(n, 0.002)

    # 1) 单次信号 sig[1] = 3.0：Stage A 与 Stage B 首次获非零暴露/收益均在 bar 2；bar 0/1 零费用零暴露
    sig_single = np.zeros(n, dtype=np.float64)
    sig_single[1] = 3.0
    pos_t1 = _vectorized_hysteresis_pos(sig_single, 0.85, 0.15, True)
    pos_a1, ret_a1, _, _ = _simulate_stage_a_next_open(opens, closes, pos_t1, fast_fee=0.0001, liquidate_end=False)
    sim_b1 = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_t1, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, liquidate_end=False,
    )
    first_pos_a = int(np.flatnonzero(np.abs(pos_a1) > 1e-9)[0])
    first_pos_b = int(np.flatnonzero(np.abs(sim_b1["pos_sim"]) > 1e-9)[0])
    first_ret_a = int(np.flatnonzero(np.abs(ret_a1) > 1e-9)[0])
    first_ret_b = int(np.flatnonzero(np.abs(sim_b1["ret_sim"]) > 1e-9)[0])
    assert first_pos_a == first_pos_b == 2
    assert first_ret_a == first_ret_b == 2
    # 延迟期间（bar 0, 1）绝无提前扣费
    assert ret_a1[0] == 0.0 and ret_a1[1] == 0.0
    assert sim_b1["ret_sim"][0] == 0.0 and sim_b1["ret_sim"][1] == 0.0

    # 2) 多空切换：sig[1]=+3（bar 2 做多赚钱）, sig[5]=-3（bar 6 翻空且价格下跌 103->99，两阶段同在 bar 6 获正收益）
    sig_flip = np.zeros(n, dtype=np.float64)
    sig_flip[1] = 3.0
    sig_flip[2:5] = 0.5  # 保持在退出阈值之上持续持多
    sig_flip[5] = -3.0
    pos_t2 = _vectorized_hysteresis_pos(sig_flip, 0.85, 0.15, True)
    pos_a2, ret_a2, _, _ = _simulate_stage_a_next_open(opens, closes, pos_t2, fast_fee=0.0001, liquidate_end=False)
    sim_b2 = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_t2, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, liquidate_end=False,
    )
    assert pos_a2[2] > 0 and sim_b2["pos_sim"][2] > 0
    assert ret_a2[2] > 0 and sim_b2["ret_sim"][2] > 0
    assert pos_a2[6] < 0 and sim_b2["pos_sim"][6] < 0
    assert ret_a2[6] > 0 and sim_b2["ret_sim"][6] > 0


# =============================================================================
# P1-8: 熔断冷却不得重置高水位导致连续复利式回撤
# =============================================================================
def test_p1_8_drawdown_halt_cooldown_never_resets_high_water_mark() -> None:
    # 构造 5 轮间隔 30 根（大于 24 根冷却期）的连续 -12.5% 暴跌窗口，信号全程满仓做多
    n = 200
    opens = np.zeros(n, dtype=np.float64)
    closes = np.zeros(n, dtype=np.float64)
    px = 100.0
    crash_starts = (10, 45, 80, 115, 150)
    for i in range(n):
        opens[i] = px
        in_crash = any(cs <= i < cs + 5 for cs in crash_starts)
        r = -0.027 if in_crash else 0.0  # 5 根连跌约 -12.8%
        px = px * (1.0 + r)
        closes[i] = px
    highs = np.maximum(opens, closes) * 1.001
    lows = np.minimum(opens, closes) * 0.999
    vols = np.full(n, 1_000_000.0)
    rv = np.full(n, 0.001)
    pos_target = np.ones(n, dtype=np.float64)

    sim = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_target, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=2.0, maker_fee_bps=1.0, base_spread_bps=1.0, impact_coeff=0.5,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=12.0,
    )
    perf = _compute_perf_stats(
        sim["ret_sim"], sim["pos_sim"], "15m", market="crypto", executed_trades=sim["executed_trades"]
    )
    # 首次触发 >=12% 回撤熔断后，即使经过 4 次冷却期也不得重置高水位再次入场，
    # 最大回撤必须远低于旧 Bug 的 1 - 0.88^5 ≈ 47.19%，且后续暴跌窗口仓位全程为 0
    assert sim["halt_triggered_count"] == 1
    assert perf["max_drawdown_pct"] < 18.0
    assert np.allclose(sim["pos_sim"][20:], 0.0)


# =============================================================================
# P1-9: 风险降低/归零交易必须绕过 4% 死区（含残余清零、熔断、冷却与样本末）
# =============================================================================
def test_p1_9_risk_reducing_and_flattening_bypass_4pct_deadband() -> None:
    n = 30
    opens = np.full(n, 100.0, dtype=np.float64)
    closes = np.full(n, 100.0, dtype=np.float64)
    highs = np.full(n, 100.1, dtype=np.float64)
    lows = np.full(n, 99.9, dtype=np.float64)
    vols = np.full(n, 1_000_000.0)
    rv = np.full(n, 0.002)
    pos_zero = np.zeros(n, dtype=np.float64)

    # Case 1: cur_sim=0.04, target=0 -> 必须绕过 4% 死区清零，且交易笔数 > 0
    sim_04 = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_zero, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=20.0, initial_position=0.04, liquidate_end=False,
    )
    assert sim_04["pos_sim"][1] == pytest.approx(0.0)
    assert sim_04["terminal_position"] == pytest.approx(0.0)
    assert sim_04["executed_trades"] >= 1
    perf_04 = _compute_perf_stats(
        sim_04["ret_sim"], sim_04["pos_sim"], "15m", market="crypto", executed_trades=sim_04["executed_trades"]
    )
    assert perf_04["trade_count"] >= 1

    # Case 2: cur_sim=0.05, target=0, queue_fill_prob=0.0（强制错失排队先 65% 成交剩 0.0175 < 0.04），
    # 下一根必须继续绕过死区彻底清零，绝不能永久卡在残余仓位
    sim_05 = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_zero, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=20.0, initial_position=0.05, liquidate_end=False,
    )
    assert 0.0 < sim_05["pos_sim"][1] < 0.04  # 首次 65% 部分成交后残余 0.0175
    assert sim_05["pos_sim"][2] == pytest.approx(0.0)  # 后续 bar 彻底清零
    assert sim_05["terminal_position"] == pytest.approx(0.0)
    assert sim_05["executed_trades"] >= 2

    # Case 3a: 熔断清仓时即使 queue_fill_prob=0 且产生 <= 0.04 残余也必须清零
    # 注：bar 1 追价建仓至 0.65，bar 2 盘中跌 -20% 使持仓 0.65 真实回撤 13% >= 12% 触发熔断
    opens_h = np.full(n, 100.0)
    closes_h = np.full(n, 100.0)
    closes_h[2:] = 80.0  # -20%，使 0.65 仓位回撤 13% 触发 12% 熔断
    opens_h[3:] = 80.0
    sim_halt = _run_stage_b_sim_core(
        opens_h, np.maximum(opens_h, closes_h) * 1.001, np.minimum(opens_h, closes_h) * 0.999,
        closes_h, vols, rv, np.ones(n), ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=12.0, liquidate_end=False,
    )
    assert sim_halt["halt_bars"] > 0
    assert sim_halt["terminal_position"] == pytest.approx(0.0)

    # Case 3b: 冷却期满恢复但目标归零时，残余小仓位同样必须绕过 4% 死区清零
    sim_post_cool = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_zero, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=20.0, initial_position=0.024, liquidate_end=False,
    )
    assert sim_post_cool["pos_sim"][1] == pytest.approx(0.0)
    assert sim_post_cool["terminal_position"] == pytest.approx(0.0)
    assert sim_post_cool["executed_trades"] >= 1

    # Case 3c: 样本末即使目标仍为满仓 1.0，liquidate_end=True 必须强制清零
    sim_end = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, np.ones(n), ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=1.0,
        queue_fill_prob=1.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=20.0, liquidate_end=True,
    )
    assert sim_end["pos_sim"][-2] > 0.5
    assert sim_end["pos_sim"][-1] == pytest.approx(0.0)
    assert sim_end["terminal_position"] == pytest.approx(0.0)
    assert sim_end["terminal_liquidation_delta"] > 0.5


# =============================================================================
# P1-10: 去掉无依据的追价滑点硬上限，改为与执行时长一致的模型
# =============================================================================
def test_p1_10_chase_slippage_no_arbitrary_cap_and_low_vol_stability() -> None:
    # 1) 默认 15m、base=2bp、sigma=100bp、bar high-low=200bp：不得被无依据地封顶到 17bp
    chase_15m = compute_chase_slippage_bps(2.0, 100.0, 200.0, interval="15m", market="crypto")
    legacy_cap_15m = max(8.0, 2.5 * 2.0 + 0.12 * 100.0)  # 旧错误硬封顶 17.0bp
    assert chase_15m > 40.0  # 远高于旧错误 17bp 封顶
    assert chase_15m - legacy_cap_15m > 25.0  # 显式量化不封顶与旧硬封顶的敏感性差异

    # 2) 4h 与 1d 下追价滑点随波动率严格单调上升（无任何常数封顶平台）
    for iv in ("4h", "1d"):
        c_low = compute_chase_slippage_bps(2.0, 40.0, 80.0, interval=iv, market="crypto")
        c_mid = compute_chase_slippage_bps(2.0, 100.0, 200.0, interval=iv, market="crypto")
        c_hi = compute_chase_slippage_bps(2.0, 250.0, 500.0, interval=iv, market="crypto")
        assert c_low < c_mid < c_hi
        assert c_mid > 17.0
        # 波动率线性标度：去除 base_spread 后 c_hi / c_mid ≈ 2.5
        assert (c_hi - 2.0) / (c_mid - 2.0) == pytest.approx(2.5, rel=1e-9)

    # 3) 低波动时点差不被错误放大（sigma=0, hl=0 精确等于 base_spread；低波 3bp/4bp 保持温和）
    assert compute_chase_slippage_bps(2.0, 0.0, 0.0, interval="15m", market="crypto") == pytest.approx(2.0)
    chase_quiet = compute_chase_slippage_bps(2.0, 3.0, 4.0, interval="15m", market="crypto")
    assert 2.0 < chase_quiet < 4.0

    # 4) 验证 65% 部分成交在 Stage B 中严格按实际成交比例 0.65 * abs_d 计费
    n = 6
    opens = np.full(n, 100.0)
    closes = np.full(n, 100.0)
    highs = np.full(n, 101.0)  # bar_hl_bps = (101 - 99) / 100 * 1e4 = 200bp
    lows = np.full(n, 99.0)
    vols = np.full(n, 10_000_000.0)
    rv = np.full(n, 0.01)  # sigma_bps = 100bp
    pos_target = np.array([0.0, 0.0, 1.0, 1.0, 1.0, 1.0], dtype=np.float64)

    sim_miss = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_target, ["trend_up"] * n,
        interval="15m", market="crypto",
        taker_fee_bps=5.0, maker_fee_bps=2.0, base_spread_bps=2.0, impact_coeff=0.0,
        queue_fill_prob=0.0, funding_annual_bps=0.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, end_idx=3, liquidate_end=False,
    )
    # 仅在 bar 2 发生一次买单：abs_d=1.0 -> 队列错失成交 0.65 -> cost_queue_acc == 0.65 * chase_15m * 1e-4
    assert sim_miss["pos_sim"][2] == pytest.approx(0.65, rel=1e-12)
    assert sim_miss["cost_queue_acc"] == pytest.approx(0.65 * chase_15m * 1e-4, rel=1e-9)
    assert sim_miss["cost_fee_acc"] == pytest.approx(0.65 * 5.0 * 1e-4, rel=1e-9)


# =============================================================================
# P1-11: 预计算 HMM 必须验证因果性，否则重新因果拟合
# =============================================================================
def test_p1_11_precomputed_hmm_strict_causality_and_provenance_validation(tmp_path) -> None:
    candles = _make_synth_series(160, step_sec=900, seed=1111)
    oos_split = max(36, int(len(candles) * 0.80))

    # 1) 传入默认非因果 fit_hmm_regimes（整段 Baum-Welch + Viterbi 平滑）必须被拒绝并触发因果重算
    non_causal_hmm = fit_hmm_regimes(candles, interval="15m", market="crypto")
    assert non_causal_hmm["causal_mode"] is False
    sim_nc = run_two_stage_simulation(
        candles, interval="15m", market="crypto", precomputed_hmm=non_causal_hmm
    )
    assert sim_nc["ok"] is True
    assert sim_nc["precomputed_hmm_accepted"] is False
    assert sim_nc["precomputed_hmm_status"] == "non_causal_mode"
    assert sim_nc["causal_hmm"] is True
    assert sim_nc["hmm_train_end_idx"] <= oos_split

    # 2) 传入伪造长度相同但篡改/冒充因果的字典必须被拒绝
    forged_hmm = {
        "ok": True,
        "count": len(candles),
        "market": "crypto",
        "interval": "15m",
        "causal_mode": True,
        "train_end_idx": oos_split,
        "regimes": ["trend_up"] * len(candles),
        "posteriors": [{"trend_up": 1.0, "trend_down": 0.0, "range": 0.0, "high_vol": 0.0}] * len(candles),
        "candles_fingerprint": non_causal_hmm["candles_fingerprint"],
        "provenance_hash": "forged_hash_deadbeef",
    }
    sim_forged = run_two_stage_simulation(
        candles, interval="15m", market="crypto", precomputed_hmm=forged_hmm
    )
    assert sim_forged["ok"] is True
    assert sim_forged["precomputed_hmm_accepted"] is False
    assert sim_forged["precomputed_hmm_status"] == "provenance_hash_mismatch"
    assert sim_forged["causal_hmm"] is True

    # 3) 市场不匹配或 train_end > oos_split 的因果对象也必须被拒绝
    late_cut_hmm = fit_hmm_regimes(
        candles, interval="15m", market="crypto", train_end=oos_split + 10, causal_only=True
    )
    sim_late = run_two_stage_simulation(
        candles, interval="15m", market="crypto", precomputed_hmm=late_cut_hmm
    )
    assert sim_late["precomputed_hmm_accepted"] is False
    assert sim_late["precomputed_hmm_status"] == "train_end_exceeds_oos_split"

    wrong_mkt_hmm = fit_hmm_regimes(
        candles, interval="15m", market="tradfi", train_end=oos_split, causal_only=True
    )
    sim_wrong_mkt = run_two_stage_simulation(
        candles, interval="15m", market="crypto", precomputed_hmm=wrong_mkt_hmm
    )
    assert sim_wrong_mkt["precomputed_hmm_accepted"] is False
    assert sim_wrong_mkt["precomputed_hmm_status"] == "market_mismatch"

    # 4) 合法因果预计算对象必须被接受，且主服务 service.py 路径工作正常
    valid_causal_hmm = fit_hmm_regimes(
        candles, interval="15m", market="crypto", train_end=oos_split, causal_only=True
    )
    sim_ok = run_two_stage_simulation(
        candles, interval="15m", market="crypto", precomputed_hmm=valid_causal_hmm
    )
    assert sim_ok["ok"] is True
    assert sim_ok["precomputed_hmm_accepted"] is True
    assert sim_ok["precomputed_hmm_status"] == "accepted"
    assert sim_ok["causal_hmm"] is True
    assert sim_ok["hmm_provenance_hash"] == valid_causal_hmm["provenance_hash"]

    svc_res = run_two_stage_simulation_service(
        formula="ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        market="tradfi",
        symbol="SPY",
        interval="15m",
        candles_override=candles,
        warehouse_path=tmp_path / "empty.duckdb",
    )
    assert svc_res["ok"] is True
    assert svc_res["precomputed_hmm_accepted"] is True
    assert svc_res["causal_hmm"] is True


# =============================================================================
# P1-12: 四折统计不得把 HMM 训练期样本标成 Walk-Forward OOS（嵌套重训 + 未来不变性）
# =============================================================================
def test_p1_12_walk_forward_strict_oos_nested_retrain_and_future_invariance() -> None:
    n = 1000
    candles = _make_synth_series(n, step_sec=900, seed=1212)
    res_base = run_two_stage_simulation(candles, interval="15m", market="crypto")
    assert res_base["ok"] is True
    assert res_base["oos_split_idx"] == 800

    wf = res_base["walk_forward"]
    assert wf["strict_oos_only"] is True
    assert wf["oos_split_idx"] == 800
    assert wf["mode"] == "expanding_window_nested_oos"
    assert wf["total_folds"] == 4

    # 所有被标为 OOS 的折均严格 >= 800（绝不把 35%–80% HMM 训练期标成 OOS）
    for f in wf["folds"]:
        assert f["start_idx"] >= 800
        assert f["train_end_idx"] == f["start_idx"]
        assert f["is_strict_oos"] is True
        assert f["nested_retrain"] is True
        assert f["state_reset"] is True
        assert f["hmm_causal_mode"] is True

    # 剧烈变更折 1 结束边界（850）之后的未来数据，折 1 的模型参数（HMM 哈希/似然）与绩效必须比特级完全不变
    fold1_end = wf["folds"][0]["end_idx"]
    assert fold1_end == 850
    perturbed = [dict(c) for c in candles]
    for i in range(fold1_end, n):
        mult = 4.0 if i % 2 == 0 else 0.25
        perturbed[i]["o"] *= mult
        perturbed[i]["c"] *= mult
        perturbed[i]["h"] = max(perturbed[i]["o"], perturbed[i]["c"]) * 1.1
        perturbed[i]["l"] = min(perturbed[i]["o"], perturbed[i]["c"]) * 0.9
        perturbed[i]["v"] *= 5.0

    res_pert = run_two_stage_simulation(perturbed, interval="15m", market="crypto")
    assert res_pert["ok"] is True
    f1_base = res_base["walk_forward"]["folds"][0]
    f1_pert = res_pert["walk_forward"]["folds"][0]
    assert f1_pert["hmm_provenance_hash"] == f1_base["hmm_provenance_hash"]
    assert f1_pert["hmm_log_likelihood"] == f1_base["hmm_log_likelihood"]
    assert f1_pert["return_pct"] == f1_base["return_pct"]
    assert f1_pert["sharpe"] == f1_base["sharpe"]
    assert f1_pert["max_drawdown_pct"] == f1_base["max_drawdown_pct"]


# =============================================================================
# P1-15: Crypto EDFS L3 纯 OOS per-bar 收益与真实 market/periods_per_year 对齐
# =============================================================================
def test_p1_15_crypto_edfs_l3_pure_oos_returns_and_frequency_alignment() -> None:
    from quant_system.research_os.crypto_cta_experiments import crypto_cta_l3_evaluator
    from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
    from quant_system.research_os.edfs.adapters import PrismQuantL3Adapter
    from quant_system.research_os.edfs.breakers import verify_panel_for_air_gap
    from quant_system.research_os.edfs.models import AirGapMode, HypothesisTask, TriggerEventType

    # T=360 (> 280 使 UI curves 发生 stride>1 降采样)，清晰验证 L3 取的是未降采样的纯 20% OOS 逐 bar 收益
    T = 360
    t0 = 1_710_000_000  # 2024-03 (<= 2024-12-31)
    panel = {
        f"CR{i}USDT": _make_synth_series(
            T, start_ts=t0, step_sec=3600, start_price=100.0 + i * 8.0, drift=0.0003 * (i - 2), seed=1500 + i
        )
        for i in range(6)
    }
    verified_ds = verify_panel_for_air_gap(panel)
    task = HypothesisTask(
        trial_id="t_l3_oos_1",
        batch_id="b_l3_oos",
        hypothesis_id="crypto_cta_funding_oi_cool_filter",
        trigger_event=TriggerEventType.MANUAL_HYPOTHESIS,
        strategy_code="signal = breakout_filter(csmom, tsmom, oi_z, funding_bps)",
        params={"rebalance_bars": 12, "top_k": 3, "w_oi_fr": 0.25},
        data_end_date="2024-12-31",
        air_gap_mode=AirGapMode.ARCHIVE,
        actual_data_max_date=verified_ds.max_utc_date.isoformat(),
    )
    cfg = {
        "interval": "1h",
        "rebalance_bars": 12,
        "funding_oi_filter_mode": "breakout_moderate_oi_cool_fr",
        "pit_active_windows": None,
        "funding_intervals_sec": None,
        "l1_fee_multiplier": 1.5,
        "hist_srs_snapshot": [0.4, 0.8, 1.2],
    }
    session_state: dict[str, Any] = {"last_l2_sharpes": [0.9, 1.1, 1.0]}

    raw_l3 = crypto_cta_l3_evaluator(
        task, 2.0, 100_000, dataset=verified_ds, config=cfg, session_state=session_state
    )
    # 对比直接运行 CTA 管线的纯 20% OOS 逐 bar 收益
    direct = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        top_k=3,
        rebalance_bars=12,
        w_oi_fr=0.25,
        taker_fee_bps=7.5,
        maker_fee_bps=3.0,
        slippage_bps=6.0,
        funding_oi_filter_mode="breakout_moderate_oi_cool_fr",
        fast_mode=True,
    )
    assert direct["ok"] is True
    expected_oos_bars = T - int(T * 0.80)
    assert len(direct["oos_bar_returns"]) == expected_oos_bars
    assert len(raw_l3["returns"]) == expected_oos_bars
    assert len(raw_l3["returns"]) < len(direct["curves"])  # 未混入 80% IS 曲线
    np.testing.assert_allclose(raw_l3["returns"], direct["oos_bar_returns"], atol=1e-12, rtol=0.0)

    # 验证 PrismQuantL3Adapter 严格透传 market="crypto" 与 periods_per_year=8760.0（绝不回落 252）
    l3_adapter = PrismQuantL3Adapter(min_dsr=0.90, market="crypto", periods_per_year=8760.0)
    ev_synth = {
        "sharpe_after_2x_slip": 1.6,
        "n_obs": 1800,
        "skewness": 0.0,
        "kurtosis": 3.0,
        "trials_sharpe_std": 0.45,
        "cross_market_passed": True,
        "token_cost": 0,
    }
    stage_crypto = l3_adapter.evaluate_raw_output(
        ev_synth, cumulative_effective_n=15.0, slippage_multiplier=2.0, max_token_budget=100_000
    )
    expected_dsr_crypto = compute_deflated_sharpe_ratio(
        1.6, n_obs=1800, n_trials=15, trials_sharpe_std=0.45, skewness=0.0, kurtosis=3.0,
        market="crypto", periods_per_year=8760.0,
    )
    wrong_252_dsr = compute_deflated_sharpe_ratio(
        1.6, n_obs=1800, n_trials=15, trials_sharpe_std=0.45, skewness=0.0, kurtosis=3.0,
        periods_per_year=252.0,
    )
    assert stage_crypto.metrics["periods_per_year"] == pytest.approx(8760.0)
    assert stage_crypto.metrics["dsr_score"] == pytest.approx(expected_dsr_crypto["dsr_prob"], abs=1e-4)
    assert stage_crypto.metrics["dsr_score"] < wrong_252_dsr["dsr_prob"] - 0.15


# =============================================================================
# P1-15: pit_guard.require_on_or_before 支持 datetime / pd.Timestamp / 自定义 .date()
# =============================================================================
def test_p1_15_pit_guard_require_on_or_before_datetime_and_timestamp() -> None:
    from datetime import date, datetime, timezone

    import pandas as pd

    from quant_system.data.pit_guard import OutOfRange, require_on_or_before

    class _DateCarrier:
        def __init__(self, d: date) -> None:
            self._d = d

        def date(self) -> date:
            return self._d

    # 上限内（含边界日 2024-12-31）的各类时间对象均不抛 TypeError 或 OutOfRange
    for valid_obs in (
        date(2024, 12, 31),
        datetime(2024, 12, 31, 23, 59, 59),
        datetime(2024, 12, 31, 23, 59, 59, tzinfo=timezone.utc),
        pd.Timestamp("2024-12-31 23:59:59"),
        pd.Timestamp("2024-12-31 12:00:00", tz="UTC"),
        _DateCarrier(date(2024, 12, 31)),
    ):
        require_on_or_before(valid_obs, max_date=date(2024, 12, 31), label="pit_ok")

    # 越界对象（2025-01-01）一律精确抛出 OutOfRange（绝不因 datetime 继承 date 导致 TypeError）
    for oob_obs in (
        date(2025, 1, 1),
        datetime(2025, 1, 1, 0, 0, 0),
        datetime(2025, 1, 1, 0, 0, 0, tzinfo=timezone.utc),
        pd.Timestamp("2025-01-01 00:00:00"),
        pd.Timestamp("2025-01-01 00:00:00", tz="UTC"),
        _DateCarrier(date(2025, 1, 1)),
    ):
        with pytest.raises(OutOfRange):
            require_on_or_before(oob_obs, max_date=date(2024, 12, 31), label="pit_oob")

    # max_date 传入 datetime / pd.Timestamp 时也同样安全归一化
    with pytest.raises(OutOfRange):
        require_on_or_before(datetime(2024, 7, 1, 9, 30), max_date=datetime(2024, 6, 30, 16, 0), label="dt_limit")


# =============================================================================
# P2-5: two_stage_sim 离场 bar 盈亏计入胜率/PF & 嵌套 Walk-Forward 滞回状态折边界重置
# =============================================================================
def test_p2_5_two_stage_exit_bar_pnl_and_wf_hysteresis_state_reset(monkeypatch: pytest.MonkeyPatch) -> None:
    import quant_system.research_os.two_stage_sim as ts_mod

    # 1) 离场 bar（bar 2 进入时 prev_pos=1.0，平仓后 pos=0.0，收益 -0.04）必须纳入 win_rate 与 profit_factor
    rets = np.array([0.0, 0.02, -0.04, 0.0], dtype=np.float64)
    positions = np.array([0.0, 1.0, 0.0, 0.0], dtype=np.float64)
    perf = _compute_perf_stats(rets, positions, "1h", market="crypto")
    assert perf["win_rate_pct"] == pytest.approx(50.0, abs=1e-6)
    assert perf["profit_factor"] == pytest.approx(0.50, abs=1e-6)

    # 2) 嵌套 Walk-Forward 折边界重置滞回状态机：折 1 之前在 s0-5 触发强信号 +3.0，
    #    但在 [s0-1, s1) 期间信号停留在滞回中段 0.5（exit_z=0.15 < 0.5 < entry_z=0.85）；
    #    折 1 重置空仓状态后不得继承折前滞回多单，应全程保持 0 仓位与 0 收益。
    n = 240
    candles = _make_synth_series(n, step_sec=3600, drift=0.004, amp=0.001, seed=2501)
    oos_split = max(36, int(n * 0.80))  # 192

    def _fake_sig_z(_formula: str, fields: dict[str, np.ndarray], _direction: int) -> np.ndarray:
        m = fields["close"].size
        z = np.zeros(m, dtype=np.float64)
        z[oos_split - 5] = 3.0  # 折前触发多头滞回
        z[oos_split - 4 :] = 0.5  # 进入 OOS 折后始终在 (exit_z=0.15, entry_z=0.85) 中间带
        return z

    monkeypatch.setattr(ts_mod, "_build_signal_z", _fake_sig_z)
    sim_res = run_two_stage_simulation(
        candles, interval="1h", market="crypto", entry_z=0.85, exit_z=0.15
    )
    assert sim_res["ok"] is True
    wf_folds = sim_res["walk_forward"]["folds"]
    assert len(wf_folds) >= 1
    for fold in wf_folds:
        assert fold["return_pct"] == pytest.approx(0.0, abs=1e-9)
        assert fold["sharpe"] == pytest.approx(0.0, abs=1e-9)
        assert fold["max_drawdown_pct"] == pytest.approx(0.0, abs=1e-9)
