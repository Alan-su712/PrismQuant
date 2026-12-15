"""高盛级量化数值实现与回测因果性红队回归测试套件（P0-1 + P1-1 ~ P1-7）。

严格验证：
- P0-1: Gârleanu & Pedersen (2013) Eq.(22) 瞄准点折扣 w_aim = 1 / (1 + φ * a)，无 floor=0.25 与 1e8 哨兵；
- P1-1: κ 全定义域（0 到 1e308）数值稳定、无溢出/NaN/跳变/0.05 截断，严格满足 a^2+a=κ 与 ακ=a；
- P1-2: gp_comparison 采用同目标敞口 parity 基准 w_ref = aim_discount * w_ls，α=1 时换手降幅为 0；
- P1-3: CTA derivatives_active / fr_active / carry_source 严格逐时点因果，追加未来非零 funding/oi 不改变历史；
- P1-4: _align_universe_panel 上市前绝不回填未来 bar，未上市不参与特征/覆盖率/交易，追加晚上市标的不改变老标的早期因子；
- P1-5: _compute_multi_horizon_trend（tanh & man_ahl_bell）严格前缀不变，不依赖全样本长度 T；
- P1-6: 横截面 IS/OOS 严格按收益实现末端隔离（t+h < oos_split），扰动 close[oos_split:] 时全部 IS 收益与指标逐位不变；
- P1-7: 资金费结算周期逐 bar 因果前向填充，修改末 bar 或追加新 bar 的 funding_interval_sec 不改变历史资金费与收益。
"""

from __future__ import annotations

import copy
import math
from typing import Any

import numpy as np
import pytest

from quant_system.research_os import gp_rebalancer
from quant_system.research_os.cross_sectional import (
    _align_universe_panel,
    compute_cs_momentum_factors,
    run_cross_sectional_momentum_analysis,
)
from quant_system.research_os.cta_engine import (
    _build_causal_funding_interval_matrix,
    _compute_causal_derivatives_state,
    _compute_multi_horizon_trend,
    _compute_orthogonal_carry_matrix,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.gp_rebalancer import (
    compute_aim_decay_discount,
    compute_gp_trading_rate,
)


def _make_panel(
    n_syms: int = 8,
    t_bars: int = 240,
    *,
    seed: int = 17,
    step_sec: int = 3600,
    funding_rate_fn: Any = None,
    oi_fn: Any = None,
    funding_interval_sec: int | None = None,
) -> dict[str, list[dict[str, Any]]]:
    rng = np.random.default_rng(seed)
    t0 = 1_750_000_000
    out: dict[str, list[dict[str, Any]]] = {}
    for j in range(n_syms):
        sym = f"A{j:02d}USDT"
        drift = 0.00025 * ((j % 3) - 1)
        rets = rng.normal(drift, 0.011, size=t_bars)
        px = (80.0 + 15.0 * j) * np.exp(np.cumsum(rets))
        bars: list[dict[str, Any]] = []
        for t in range(t_bars):
            c = float(px[t])
            o = float(px[t - 1]) if t > 0 else c
            h = max(o, c) * 1.004
            lo = min(o, c) * 0.996
            v = 1500.0 + float(rng.uniform(0.0, 600.0))
            fr = float(funding_rate_fn(j, t)) if funding_rate_fn is not None else 0.0001 * (1 if j % 2 == 0 else -1)
            oi_v = float(oi_fn(j, t)) if oi_fn is not None else (50_000.0 + 120.0 * t)
            row: dict[str, Any] = {
                "t": t0 + t * step_sec,
                "o": o,
                "h": h,
                "l": lo,
                "c": c,
                "v": v,
                "qv": v * c,
                "n": 120,
                "tbv": v * (0.55 if c >= o else 0.45),
                "tbqv": v * c * (0.55 if c >= o else 0.45),
                "oi": oi_v,
                "oi_usd": oi_v * c,
                "funding_rate": fr,
                "taker_ls_ratio": 1.05 if c >= o else 0.95,
            }
            if funding_interval_sec is not None:
                row["funding_interval_sec"] = int(funding_interval_sec)
            bars.append(row)
        out[sym] = bars
    return out


# =============================================================================
# P0-1: GP-2013 瞄准点折扣 Eq.(22) 精确公式检验（移除 floor=0.25 与 1e8 哨兵）
# =============================================================================
def test_p0_1_gp_aim_decay_discount_exact_formula_and_no_floor_or_sentinel() -> None:
    # 验收反例：κ=0.35, φ=0.5 -> a=0.274597, 正确折扣=0.8793（非旧错误 0.3545）
    alpha_ref, a_ref = compute_gp_trading_rate(0.35)
    assert a_ref == pytest.approx(0.2745966692414834, rel=1e-9)
    assert alpha_ref == pytest.approx(1.0 / (1.0 + a_ref), rel=1e-12)
    disc_ref = compute_aim_decay_discount(0.5, a_ref)
    assert disc_ref == pytest.approx(0.8792767608, abs=1e-6)
    assert round(disc_ref, 4) == 0.8793

    # 覆盖 a<1, a=1, a>1, κ->0, φ=0 与 φ>0 逐点精确比对 1/(1 + φ*a)
    kappas = [0.0, 1e-15, 1e-9, 0.35, 1.0, 2.0, 10.0, 100.0, 1000.0]
    phis = [0.0, 0.05, 0.5, 0.95, 2.0]
    for k in kappas:
        _, a = compute_gp_trading_rate(k)
        if k == 2.0:
            assert a == pytest.approx(1.0, rel=1e-12)  # a = 1 精确点
        for phi in phis:
            expected = 1.0 / (1.0 + phi * a)
            got = compute_aim_decay_discount(phi, a)
            assert got == pytest.approx(expected, rel=1e-12, abs=1e-15)

    # 验证 floor=0.25 已移除：高成本高衰减下折扣自然低于 0.25
    assert compute_aim_decay_discount(0.9, 10.0) == pytest.approx(0.1, rel=1e-12)
    # 验证 a>=1e8 哨兵已移除：极大 a 时自然趋近 0 而非跳回 1.0
    disc_huge_a = compute_aim_decay_discount(0.5, 1e8)
    assert disc_huge_a == pytest.approx(1.0 / (1.0 + 0.5e8), rel=1e-12)
    assert disc_huge_a < 1e-7


# =============================================================================
# P1-1: κ 全定义域边界稳定性、单调性与无溢出验证
# =============================================================================
def test_p1_1_gp_trading_rate_boundaries_continuity_and_no_overflow() -> None:
    kappas = [0.0, 1e-15, 1e-9, 1.01e-9, 1.0, 380.0, 381.0, 1e307, 1e308]
    alphas: list[float] = []
    a_vals: list[float] = []
    discs: list[float] = []

    for k in kappas:
        alpha, a = compute_gp_trading_rate(k)
        disc = compute_aim_decay_discount(0.5, a)

        assert math.isfinite(alpha) and math.isfinite(a) and math.isfinite(disc)
        assert not math.isnan(alpha) and not math.isnan(a) and not math.isnan(disc)
        assert 0.0 < alpha <= 1.0
        assert a >= 0.0
        assert 0.0 < disc <= 1.0

        # 精确检验 α = 1 / (1 + a)
        assert alpha == pytest.approx(1.0 / (1.0 + a), rel=1e-12)

        # 检验 Riccati 恒等式 a^2 + a = κ 与 ακ = a（对超大 κ 用无溢出等价缩放校验）
        if k <= 1e150:
            assert (a * a + a) == pytest.approx(k, rel=1e-12, abs=1e-30)
            assert (alpha * k) == pytest.approx(a, rel=1e-12, abs=1e-30)
        else:
            sqrt_k = math.sqrt(k)
            assert (a / sqrt_k) == pytest.approx(1.0, rel=1e-12)
            assert (alpha * sqrt_k) == pytest.approx(1.0, rel=1e-12)

        alphas.append(alpha)
        a_vals.append(a)
        discs.append(disc)

    # κ=0 精确边界
    assert a_vals[0] == 0.0
    assert alphas[0] == 1.0
    assert discs[0] == 1.0

    # κ=1e-9 与 1.01e-9 之间连续平滑，无跳变到 0.25
    assert abs(discs[2] - 1.0) < 1e-8
    assert abs(discs[3] - 1.0) < 1e-8
    assert abs(discs[3] - discs[2]) < 1e-10

    # κ=380 -> α=0.05；κ=381 -> α 严格小于 0.05（已移除 0.05 截断）
    assert alphas[5] == pytest.approx(0.05, rel=1e-12)
    assert alphas[6] < 0.05

    # κ=1e308 时高成本 α 接近 0，绝不溢出翻转成 1.0
    assert alphas[-1] < 1e-150

    # 单调性：随 κ 增大，a 非减、α 非增、折扣（φ>0）非增
    for i in range(len(kappas) - 1):
        assert a_vals[i + 1] >= a_vals[i]
        assert alphas[i + 1] <= alphas[i]
        assert discs[i + 1] <= discs[i]


# =============================================================================
# P1-2: gp_comparison 必须与同目标敞口 parity 静态基准对照（α=1 时换手降幅为 0）
# =============================================================================
def test_p1_2_gp_comparison_parity_benchmark_eliminates_fake_deleverage_savings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = _make_panel(n_syms=8, t_bars=220, seed=101)

    # 极限测试：固定 α=1.0（完全无平滑）、aim_discount=0.60（纯去杠杆）
    def _fake_gp_no_smoothing(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        return {
            "kappa": 0.0,
            "alpha": 1.0,
            "a_coeff": 0.0,
            "aim_discount": 0.60,
            "is_rho_1": 0.5,
            "is_phi": 0.5,
            "half_life_steps": 1.0,
            "half_life_bars": 6.0,
        }

    monkeypatch.setattr(gp_rebalancer, "build_gp_schedule_params", _fake_gp_no_smoothing)
    res_lim = run_cross_sectional_momentum_analysis(
        panel,
        market="crypto",
        interval="1h",
        forward_horizon=6,
        fee_bps_one_way=8.0,
    )
    assert res_lim["ok"] is True
    sm = res_lim["summary"]
    gp = sm["gp_comparison"]
    assert gp["comparison_basis"] == "aim_discount_parity_static"
    # α=1 时 GP 与同目标敞口静态基准 w_ref = 0.6 * w_ls 完全等价，换手/收益/夏普差均为 0
    assert gp["gp_avg_turnover"] == pytest.approx(gp["parity_ref_avg_turnover"], abs=1e-9)
    assert gp["turnover_reduction_pct"] == pytest.approx(0.0, abs=1e-9)
    assert gp["net_ret_delta_pct"] == pytest.approx(0.0, abs=1e-9)
    assert gp["sharpe_oos_delta"] == pytest.approx(0.0, abs=1e-9)
    assert gp["gp_net_total_ret_pct"] == pytest.approx(gp["parity_ref_net_total_ret_pct"], abs=1e-9)
    # 确认 gross=1 的 ls_avg_turnover 不再被当作 gp_comparison 的比较对象
    assert gp["parity_ref_avg_turnover"] == pytest.approx(0.60 * sm["ls_avg_turnover"], abs=1e-3)
    assert gp["gp_avg_turnover"] < sm["ls_avg_turnover"]


# =============================================================================
# P1-3: CTA 衍生品覆盖率与 Carry/资金费分支严格逐时点因果
# =============================================================================
def test_p1_3_cta_derivatives_gate_and_carry_source_prefix_invariant() -> None:
    # A: 200 根全程 funding=0, oi=0
    panel_zero = _make_panel(
        n_syms=6,
        t_bars=200,
        seed=23,
        funding_rate_fn=lambda _j, _t: 0.0,
        oi_fn=lambda _j, _t: 0.0,
    )
    # B: 前 160 根完全一致（全 0），仅后 40 根追加非零 funding 与剧烈变化 oi（全样本覆盖率 20% >= 5%）
    panel_future_nz = copy.deepcopy(panel_zero)
    for j, sym in enumerate(sorted(panel_future_nz.keys())):
        for t in range(160, 200):
            panel_future_nz[sym][t]["funding_rate"] = 0.0008 * (1 if j % 2 == 0 else -1)
            oi_val = 20_000.0 + 1500.0 * (t - 159) * (j + 1)
            panel_future_nz[sym][t]["oi"] = oi_val
            panel_future_nz[sym][t]["oi_usd"] = oi_val * panel_future_nz[sym][t]["c"]

    # 1) 底层因果状态与 Carry 矩阵前缀严格不变
    p_a = _align_universe_panel(panel_zero)
    p_b = _align_universe_panel(panel_future_nz)
    _, _, da_a, fa_a = _compute_causal_derivatives_state(
        np.nan_to_num(p_a["tensors"]["funding_pressure"], nan=0.0),
        np.nan_to_num(p_a["tensors"]["oi_change_z"], nan=0.0),
        p_a["listed_mask"],
    )
    _, _, da_b, fa_b = _compute_causal_derivatives_state(
        np.nan_to_num(p_b["tensors"]["funding_pressure"], nan=0.0),
        np.nan_to_num(p_b["tensors"]["oi_change_z"], nan=0.0),
        p_b["listed_mask"],
    )
    assert not bool(np.any(da_b[:160]))
    assert not bool(np.any(fa_b[:160]))
    assert bool(da_b[-1]) is True
    assert bool(fa_b[-1]) is True
    assert np.array_equal(da_a[:160], da_b[:160])

    c_a, _, src_a = _compute_orthogonal_carry_matrix(
        p_a["symbols"], p_a["tensors"]["close"], np.maximum(np.nan_to_num(p_a["tensors"]["rv_14"], nan=0.003), 0.0008),
        np.nan_to_num(p_a["tensors"]["funding_pressure"], nan=0.0),
        np.nan_to_num(p_a["tensors"]["oi_change_z"], nan=0.0),
        market="crypto", derivatives_active=da_a, allow_short=True, listed_mask=p_a["listed_mask"], return_source_series=True,
    )
    c_b, _, src_b = _compute_orthogonal_carry_matrix(
        p_b["symbols"], p_b["tensors"]["close"], np.maximum(np.nan_to_num(p_b["tensors"]["rv_14"], nan=0.003), 0.0008),
        np.nan_to_num(p_b["tensors"]["funding_pressure"], nan=0.0),
        np.nan_to_num(p_b["tensors"]["oi_change_z"], nan=0.0),
        market="crypto", derivatives_active=da_b, allow_short=True, listed_mask=p_b["listed_mask"], return_source_series=True,
    )
    assert np.allclose(c_a[:160], c_b[:160], atol=1e-13, rtol=0.0)
    assert src_a[:160] == src_b[:160]
    assert all(s == "vol_term_structure_proxy" for s in src_b[:160])
    assert src_b[-1] == "funding_rate_basis"

    # 2) 完整 CTA 回测（T=200 <= 306 -> curves stride=1 逐 bar 记录）：前 160 根所有交易/收益/门控/carry_source 逐位不变
    res_a = run_pure_math_cta_pipeline(panel_zero, market="crypto", interval="1h", fast_mode=True)
    res_b = run_pure_math_cta_pipeline(panel_future_nz, market="crypto", interval="1h", fast_mode=True)
    assert res_a["ok"] and res_b["ok"]
    assert res_a["derivatives_active"] is False
    assert res_b["derivatives_active"] is True

    # curves 从 index=26 开始，前 134 个点对应 t=26..159
    curves_a = res_a["curves"]
    curves_b = res_b["curves"]
    assert len(curves_a) == 200 - 26
    for k in range(160 - 26):
        assert curves_a[k]["derivatives_active"] is False
        assert curves_b[k]["derivatives_active"] is False
        assert curves_b[k]["carry_source"] == "vol_term_structure_proxy"
        assert curves_a[k]["hifi_turn"] == pytest.approx(curves_b[k]["hifi_turn"], abs=1e-12)
        assert curves_a[k]["hifi_ret"] == pytest.approx(curves_b[k]["hifi_ret"], abs=1e-12)
        assert curves_a[k]["hifi_eq"] == pytest.approx(curves_b[k]["hifi_eq"], abs=1e-12)


# =============================================================================
# P1-4: 上市前禁止用未来第一根 bar 回填，且追加晚上市标的不改变早期因子与信号
# =============================================================================
def test_p1_4_no_pre_listing_future_backfill_and_late_symbol_invariance() -> None:
    # 构造 T=400, N=8：5 个从 t=0 开始有数据（OI=0），3 个到 t=310 才上市（OI>0）
    full_8 = _make_panel(
        n_syms=8,
        t_bars=400,
        seed=55,
        oi_fn=lambda j, _t: 0.0 if j < 5 else 80_000.0,
    )
    syms_sorted = sorted(full_8.keys())
    panel_8: dict[str, list[dict[str, Any]]] = {}
    for idx, sym in enumerate(syms_sorted):
        panel_8[sym] = full_8[sym] if idx < 5 else full_8[sym][310:]

    aligned = _align_universe_panel(panel_8)
    assert aligned["ok"] is True
    assert aligned["T"] == 400
    assert aligned["N"] == 8

    listed_mask = aligned["listed_mask"]
    assert bool(np.all(listed_mask[:, :5]))
    assert not bool(np.any(listed_mask[:310, 5:]))
    assert bool(np.all(listed_mask[310:, 5:]))

    # 上市前绝无未来价格、OI、funding 回填泄漏
    oi_ten = aligned["tensors"]["oi"]
    close_ten = aligned["tensors"]["close"]
    assert bool(np.all(np.isnan(oi_ten[:310, 5:])))
    assert bool(np.all(np.isnan(close_ten[:310, 5:])))
    assert bool(np.all(oi_ten[310:, 5:] > 1e-9))

    # 验证前 320 根真实非零 OI 覆盖：全矩阵口径 30/2560 = 1.171875% (1.17%)，条件已上市口径 30/1630 = 1.84%，绝非旧错误 37.5%
    eff_split = 320
    nz_is = listed_mask[:eff_split] & np.isfinite(oi_ten[:eff_split]) & (oi_ten[:eff_split] > 1e-9)
    raw_grid_cov_pct = float(np.mean(nz_is)) * 100.0
    listed_cond_cov_pct = float(np.sum(nz_is)) / float(np.sum(listed_mask[:eff_split])) * 100.0
    assert raw_grid_cov_pct == pytest.approx(30.0 / 2560.0 * 100.0, abs=1e-6)  # 1.171875%
    assert round(raw_grid_cov_pct, 2) == 1.17
    assert listed_cond_cov_pct == pytest.approx(30.0 / 1630.0 * 100.0, abs=1e-6)  # 1.84049%

    cs = run_cross_sectional_momentum_analysis(panel_8, market="crypto", interval="1h", forward_horizon=8)
    assert cs["ok"] is True
    assert cs["summary"]["is_oi_coverage_pct"] == pytest.approx(round(listed_cond_cov_pct, 2), abs=1e-6)
    assert cs["summary"]["is_oi_coverage_pct"] < 5.0  # 绝不是回填未来造成的 37.5%
    assert cs["summary"]["oi_covariate_shift_guarded"] is True

    # 追加一个晚上市标的（t=310 才上市）不能改变前 5 个已上市老标的在 t < 310 的任何截面因子与信号
    panel_5 = {sym: copy.deepcopy(full_8[sym]) for sym in syms_sorted[:5]}
    panel_6 = copy.deepcopy(panel_5)
    panel_6[syms_sorted[5]] = copy.deepcopy(full_8[syms_sorted[5]][310:])

    a5 = _align_universe_panel(panel_5)
    a6 = _align_universe_panel(panel_6)
    f5 = compute_cs_momentum_factors(a5, oos_split=320)
    f6 = compute_cs_momentum_factors(a6, oos_split=320)

    for fid in f5:
        np.testing.assert_allclose(f5[fid][:310, :], f6[fid][:310, :5], atol=1e-12, rtol=0.0, equal_nan=True)
        # 新标的上市前在所有因子张量上均为 NaN
        assert bool(np.all(np.isnan(f6[fid][:310, 5])))

    # 额外因果验证 1：5 老标的 OI>0，追加 3 个在 OOS (t=350) 才上市的新标的，老标的 IS OI 覆盖率严格保持 100% 不被稀释
    full_8_oi = _make_panel(n_syms=8, t_bars=400, seed=56, oi_fn=lambda _j, _t: 50_000.0)
    syms_oi = sorted(full_8_oi.keys())
    panel_5_oi = {sym: copy.deepcopy(full_8_oi[sym]) for sym in syms_oi[:5]}
    panel_8_oos_new = copy.deepcopy(panel_5_oi)
    for sym in syms_oi[5:]:
        panel_8_oos_new[sym] = copy.deepcopy(full_8_oi[sym][350:])
    cs_5_oi = run_cross_sectional_momentum_analysis(panel_5_oi, market="crypto", interval="1h", forward_horizon=8)
    cs_8_oi = run_cross_sectional_momentum_analysis(panel_8_oos_new, market="crypto", interval="1h", forward_horizon=8)
    assert cs_5_oi["ok"] and cs_8_oi["ok"]
    assert cs_5_oi["summary"]["is_oi_coverage_pct"] == 100.0
    assert cs_8_oi["summary"]["is_oi_coverage_pct"] == 100.0

    # 额外因果验证 2：CTA 管线复用 _align_universe_panel，追加晚上市标的（t=260 上市）绝不改变 t < 260 已上市标的交易与净值
    full_6_cta = _make_panel(n_syms=6, t_bars=280, seed=57, oi_fn=lambda _j, _t: 0.0, funding_rate_fn=lambda _j, _t: 0.0)
    syms_cta = sorted(full_6_cta.keys())
    p5_cta = {sym: copy.deepcopy(full_6_cta[sym]) for sym in syms_cta[:5]}
    p6_cta = copy.deepcopy(p5_cta)
    p6_cta[syms_cta[5]] = copy.deepcopy(full_6_cta[syms_cta[5]][260:])
    r5_cta = run_pure_math_cta_pipeline(p5_cta, market="crypto", interval="1h", fast_mode=True)
    r6_cta = run_pure_math_cta_pipeline(p6_cta, market="crypto", interval="1h", fast_mode=True)
    assert r5_cta["ok"] and r6_cta["ok"]
    # T=280 -> curves stride=1，从 t=26 开始，索引 0..233 对应 t=26..259
    for k in range(260 - 26):
        assert r5_cta["curves"][k]["hifi_turn"] == pytest.approx(r6_cta["curves"][k]["hifi_turn"], abs=1e-12)
        assert r5_cta["curves"][k]["hifi_ret"] == pytest.approx(r6_cta["curves"][k]["hifi_ret"], abs=1e-12)
        assert r5_cta["curves"][k]["hifi_eq"] == pytest.approx(r6_cta["curves"][k]["hifi_eq"], abs=1e-12)


# =============================================================================
# P1-5: Man AHL & tanh 多周期趋势窗口严格不依赖全样本长度 T（前缀不变性）
# =============================================================================
@pytest.mark.parametrize("response_mode", ["tanh", "man_ahl_bell"])
@pytest.mark.parametrize("interval", ["15m", "1h", "4h"])
def test_p1_5_multi_horizon_trend_prefix_invariance(response_mode: str, interval: str) -> None:
    rng = np.random.default_rng(77)
    T_long, T_short, N = 500, 241, 5
    close_long = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.012, size=(T_long, N)), axis=0))
    rv_long = np.clip(rng.normal(0.01, 0.002, size=(T_long, N)), 0.002, 0.05)

    score_short, dir_short = _compute_multi_horizon_trend(
        close_long[:T_short], rv_long[:T_short], interval, response_mode=response_mode
    )
    score_long, dir_long = _compute_multi_horizon_trend(
        close_long, rv_long, interval, response_mode=response_mode
    )

    np.testing.assert_allclose(score_short, score_long[:T_short], atol=1e-13, rtol=0.0)
    np.testing.assert_array_equal(dir_short, dir_long[:T_short])

    # 剧烈扰动未来 241..499 的价格与波动率，历史前 241 行输出仍逐位不变
    close_pert = close_long.copy()
    rv_pert = rv_long.copy()
    close_pert[T_short:] *= 8.0
    rv_pert[T_short:] *= 4.0
    score_pert, dir_pert = _compute_multi_horizon_trend(
        close_pert, rv_pert, interval, response_mode=response_mode
    )
    np.testing.assert_allclose(score_short, score_pert[:T_short], atol=1e-13, rtol=0.0)
    np.testing.assert_array_equal(dir_short, dir_pert[:T_short])


# =============================================================================
# P1-6: 横截面 IS/OOS 按收益实现末端严格隔离（扰动 close[oos_split:] 时 IS 逐位不变）
# =============================================================================
def test_p1_6_cross_sectional_is_strictly_invariant_to_oos_close_perturbation() -> None:
    # 验收反例参数：T=220, h=6, oos_ratio=0.20 -> oos_split=176（旧代码 t=174 会跨界用到 close[180]）
    panel_base = _make_panel(n_syms=8, t_bars=220, seed=88)
    oos_split = int(220 * 0.80)
    assert oos_split == 176

    panel_pert = copy.deepcopy(panel_base)
    for j, sym in enumerate(sorted(panel_pert.keys())):
        # 仅修改 close[oos_split:]（以及对应的 o/h/l），保持 [0..oos_split-1] 逐位不变
        mult = 2.2 if j % 2 == 0 else 0.45
        for t in range(oos_split, 220):
            b = panel_pert[sym][t]
            b["c"] = b["c"] * mult
            b["o"] = b["o"] * mult
            b["h"] = max(b["o"], b["c"]) * 1.005
            b["l"] = min(b["o"], b["c"]) * 0.995

    res_a = run_cross_sectional_momentum_analysis(
        panel_base, factor_id="csmom_vol_adj", forward_horizon=6, interval="1h", market="crypto", oos_ratio=0.20, fee_bps_one_way=6.0
    )
    res_b = run_cross_sectional_momentum_analysis(
        panel_pert, factor_id="csmom_vol_adj", forward_horizon=6, interval="1h", market="crypto", oos_ratio=0.20, fee_bps_one_way=6.0
    )
    assert res_a["ok"] and res_b["ok"]
    assert res_a["oos_split_idx"] == oos_split

    # 1) 全部 IS 收益列表必须逐位完全相等
    assert res_a["is_period_returns"]["ls"] == res_b["is_period_returns"]["ls"]
    assert res_a["is_period_returns"]["gp_ls"] == res_b["is_period_returns"]["gp_ls"]
    assert res_a["is_period_returns"]["gp_ref"] == res_b["is_period_returns"]["gp_ref"]
    assert len(res_a["is_period_returns"]["ls"]) > 10

    # 2) 全部 IS 汇总指标、榜单方向与 GP 参数必须逐位不变
    sa, sb = res_a["summary"], res_b["summary"]
    for key in ("direction", "direction_sign", "is_mean_ic", "is_icir", "is_t_stat", "ls_sharpe_is"):
        assert sa[key] == sb[key]
    ga, gb = sa["gp_comparison"], sb["gp_comparison"]
    for key in ("is_ar1_rho", "is_ar1_phi", "gp_alpha", "gp_aim_discount", "gp_sharpe_is", "parity_ref_sharpe_is"):
        assert ga[key] == gb[key]

    # 3) curves 中全部 IS 节点的时间戳严格 < split 时间戳，且净值逐位不变
    split_ts = int(panel_base[sorted(panel_base.keys())[0]][oos_split]["t"])
    is_curves_a = [c for c in res_a["curves"] if not c["is_oos"]]
    is_curves_b = [c for c in res_b["curves"] if not c["is_oos"]]
    assert is_curves_a == is_curves_b
    assert all(c["t"] < split_ts for c in is_curves_a)

    # 4) OOS 收益确实响应了 OOS 价格扰动
    assert res_a["oos_period_returns"]["ls"] != res_b["oos_period_returns"]["ls"]


# =============================================================================
# P1-7: 资金费结算周期严格逐 bar 因果，末 bar 变更或追加新 bar 不得回填历史
# =============================================================================
def test_p1_7_causal_funding_interval_no_last_bar_backfill() -> None:
    panel_8h = _make_panel(
        n_syms=6,
        t_bars=200,
        seed=91,
        funding_rate_fn=lambda j, _t: 0.0005 * (1 if j % 2 == 0 else -1),
        oi_fn=lambda _j, t: 50_000.0 + 100.0 * t,
        funding_interval_sec=28_800,
    )
    panel_last_1h = copy.deepcopy(panel_8h)
    for sym in panel_last_1h:
        panel_last_1h[sym][-1]["funding_interval_sec"] = 3600

    # 1) 逐 bar 矩阵断言：前 199 根仍为 28800s，仅最后 1 根变为 3600s
    syms = sorted(panel_8h.keys())
    ts_200 = np.array([b["t"] for b in panel_8h[syms[0]]], dtype=np.int64)
    mat_a, map_a = _build_causal_funding_interval_matrix(panel_8h, syms, ts_200)
    mat_b, map_b = _build_causal_funding_interval_matrix(panel_last_1h, syms, ts_200)
    assert np.all(mat_a == 28_800.0)
    assert np.all(mat_b[:199, :] == 28_800.0)
    assert np.all(mat_b[199, :] == 3600.0)
    assert all(v == 28_800 for v in map_a.values())
    assert all(v == 3600 for v in map_b.values())

    # 2) 整条 CTA 回测：仅改最后一条 bar 的 funding_interval_sec，所有历史资金费与收益逐位不变
    res_a = run_pure_math_cta_pipeline(panel_8h, market="crypto", interval="1h", fast_mode=True)
    res_b = run_pure_math_cta_pipeline(panel_last_1h, market="crypto", interval="1h", fast_mode=True)
    assert res_a["ok"] and res_b["ok"]
    assert res_a["stage_b_hifi_full"] == res_b["stage_b_hifi_full"]
    assert res_a["cost_breakdown"] == res_b["cost_breakdown"]
    for ca, cb in zip(res_a["curves"], res_b["curves"]):
        assert ca["hifi_ret"] == pytest.approx(cb["hifi_ret"], abs=1e-13)
        assert ca["hifi_eq"] == pytest.approx(cb["hifi_eq"], abs=1e-13)

    # 3) 再追加 1 条新 bar（t=200, funding_interval_sec=3600），旧前 200 根矩阵逐位不变
    panel_201 = copy.deepcopy(panel_last_1h)
    for sym in panel_201:
        prev_b = copy.deepcopy(panel_201[sym][-1])
        prev_b["t"] = int(prev_b["t"]) + 3600
        prev_b["funding_interval_sec"] = 3600
        panel_201[sym].append(prev_b)
    ts_201 = np.array([b["t"] for b in panel_201[syms[0]]], dtype=np.int64)
    mat_c, _ = _build_causal_funding_interval_matrix(panel_201, syms, ts_201)
    np.testing.assert_array_equal(mat_c[:200, :], mat_b)
    assert np.all(mat_c[200, :] == 3600.0)


# =============================================================================
# P1-15 / P2-5: CTA 市场别名规范化（crypto_broad / us_broad / us_equity 一致性）
# =============================================================================
def test_p1_15_cta_market_alias_canonicalization_and_blind_validation() -> None:
    from quant_system.research_os.cta_engine import run_cross_market_blind_validation

    panel = _make_panel(n_syms=6, t_bars=200, seed=151)

    # 1) Crypto vs crypto_broad 逐位一致
    r_cr = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h", allow_short=True, fast_mode=True)
    r_cr_alias = run_pure_math_cta_pipeline(panel, market="crypto_broad", interval="1h", allow_short=True, fast_mode=True)
    assert r_cr["ok"] and r_cr_alias["ok"]
    assert r_cr_alias["canonical_market"] == "crypto"
    assert r_cr_alias["max_gross_leverage"] == r_cr["max_gross_leverage"] == pytest.approx(1.80)
    assert r_cr_alias["stage_b_hifi_full"] == r_cr["stage_b_hifi_full"]
    assert r_cr_alias["stage_b_oos_20"] == r_cr["stage_b_oos_20"]
    assert r_cr_alias["cost_breakdown"] == r_cr["cost_breakdown"]
    assert r_cr_alias["orthogonal_carry_attribution"] == r_cr["orthogonal_carry_attribution"]
    assert r_cr_alias["curves"] == r_cr["curves"]

    # 2) TradFi vs us_broad / us_equity 逐位一致（杠杆=1.0、屏蔽 OI-FR、使用 vol_term_structure_carry 与 tradfi 成本口径）
    r_tf = run_pure_math_cta_pipeline(panel, market="tradfi", interval="1h", allow_short=False, fast_mode=True)
    for alias in ("us_broad", "us_equity"):
        r_al = run_pure_math_cta_pipeline(panel, market=alias, interval="1h", allow_short=False, fast_mode=True)
        assert r_al["ok"] is True
        assert r_al["canonical_market"] == "tradfi"
        assert r_al["max_gross_leverage"] == r_tf["max_gross_leverage"] == pytest.approx(1.00)
        assert r_al["weights_config"]["oi_funding"] == 0.0
        assert r_al["orthogonal_carry_attribution"]["carry_source"] == "vol_term_structure_carry"
        assert r_al["stage_b_hifi_full"] == r_tf["stage_b_hifi_full"]
        assert r_al["stage_b_oos_20"] == r_tf["stage_b_oos_20"]
        assert r_al["cost_breakdown"] == r_tf["cost_breakdown"]
        assert r_al["curves"] == r_tf["curves"]

    # 3) 跨市场盲测对别名 source_market="us_broad" / target_market="crypto_broad" 正确规范化
    blind = run_cross_market_blind_validation(
        panel, panel, source_market="us_broad", target_market="crypto_broad", interval="1h"
    )
    assert blind["ok"] is True
    assert blind["source_market"] == "tradfi"
    assert blind["target_market"] == "crypto"
    assert blind["validation_scope"] == "cross_market_universal"


# =============================================================================
# P2-5: CTA 上市后 NaN 缺口严格前向填充 (ffill) & 回撤熔断冷却后可确定性恢复再入场
# =============================================================================
def test_p2_5_cta_post_listing_nan_gap_ffill_and_dd_cooldown_recovery() -> None:
    from quant_system.research_os.cta_engine import _precompute_alphax_tactical_overlays

    # 1) 上市前 10 根为 NaN，第 10 根上市价 10.0，稳步涨至 500.0，第 55-56 根出现上市后缺口 NaN
    T_gap = 80
    close_gap = np.full((T_gap, 1), np.nan, dtype=np.float64)
    prices = np.linspace(10.0, 500.0, T_gap - 10)
    close_gap[10:, 0] = prices
    close_gap[55:57, 0] = np.nan
    rv = np.full((T_gap, 1), 0.005, dtype=np.float64)

    close_manual_ffill = close_gap.copy()
    close_manual_ffill[55, 0] = close_gap[54, 0]
    close_manual_ffill[56, 0] = close_gap[54, 0]

    mult_gap, mk_gap = _precompute_alphax_tactical_overlays(close_gap, rv)
    mult_ff, mk_ff = _precompute_alphax_tactical_overlays(close_manual_ffill, rv)

    # 上市前保持中性；上市后与严格 ffill 逐位一致，且缺口处绝不因回填首日价 10.0 而误触发过伸 Maker 标记
    assert np.all(mult_gap[:10, 0] == 1.0)
    assert not bool(np.any(mk_gap[:10, 0]))
    np.testing.assert_allclose(mult_gap, mult_ff, atol=1e-12, rtol=0.0)
    np.testing.assert_array_equal(mk_gap, mk_ff)
    assert not bool(mk_gap[55, 0]) and not bool(mk_gap[56, 0])

    # 2) 回撤熔断冷却再入场：先建立多头 -> 突发暴跌触发 max_dd_halt_pct=5.0 -> 冷却 24 bar -> 后段单边分化上涨
    T_dd = 200
    t0 = 1_750_000_000
    step = 3600
    panel_dd: dict[str, list[dict[str, Any]]] = {}
    for j in range(6):
        px = 100.0 + j * 10.0
        bars: list[dict[str, Any]] = []
        for t in range(T_dd):
            if t < 55:
                r = 0.0045 + 0.0015 * j  # 明确多头趋势，建立高仓位多单
            elif 55 <= t < 68:
                r = -0.045  # 集体急跌，击穿回撤熔断阈值
            elif 68 <= t < 95:
                r = 0.0005  # 冷却期间温和横盘
            else:
                r = 0.0065 + 0.002 * (j - 1)  # 冷却期满后强趋势分化，验证策略重新入场
            o = px
            c = max(1.0, o * (1.0 + r))
            v = 10_000.0
            bars.append({
                "t": t0 + t * step,
                "o": o,
                "h": max(o, c) * 1.002,
                "l": min(o, c) * 0.998,
                "c": c,
                "v": v,
                "qv": v * c,
                "n": 100,
                "tbv": v * (0.65 if c >= o else 0.35),
                "tbqv": v * c * (0.65 if c >= o else 0.35),
                "oi": 0.0,
                "oi_usd": 0.0,
                "funding_rate": 0.0,
                "taker_ls_ratio": 1.1 if c >= o else 0.9,
            })
            px = c
        panel_dd[f"D{j}USDT"] = bars

    res_dd = run_pure_math_cta_pipeline(
        panel_dd,
        market="crypto",
        interval="1h",
        rebalance_bars=4,
        target_vol_ann=2.5,
        max_dd_halt_pct=3.0,
        enable_alphax_tactical=False,
        allow_short=False,
        fast_mode=True,
    )
    assert res_dd["ok"] is True
    assert res_dd["oos_audit"]["dd_halt_bars"] >= 1
    # curves 从 t=26 开始 (stride=1)，验证冷却期之后（t >= 110）策略成功重新开仓并产生收益，不再永久锁死在 0 仓位
    post_cool_curves = res_dd["curves"][110 - 26 :]
    assert any(pt["hifi_turn"] > 1e-4 for pt in post_cool_curves)
    assert any(abs(pt["hifi_ret"]) > 1e-6 for pt in post_cool_curves)


# =============================================================================
# P2-5: cross_sectional 非破产维护保证金强平计费 & ic_stride > 1 全前缀累计 IC
# =============================================================================
def test_p2_5_cross_sectional_liquidation_fee_and_full_prefix_cum_ic() -> None:
    # 1) 非破产维护保证金强平（0 < raw_end_nav <= 0.15）：必须计入强平换手与手续费
    panel = _make_panel(n_syms=6, t_bars=180, seed=252)
    probe = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=6, interval="1h", market="crypto", fee_bps_one_way=0.0
    )
    assert probe["ok"] is True
    target_step = None
    for rec in probe["rebal_audit"][2:8]:
        short_syms = [s for s, w in rec["ls_weights"].items() if w < -0.1]
        if short_syms:
            target_step = (rec, short_syms)
            break
    assert target_step is not None
    rec0, short_syms = target_step
    t_entry = int(rec0["t"])
    h = 6
    # 计算令单只空头暴涨后 raw_end_nav 精确落在 (0.04, 0.12) 区间（触及 0.15 强平线且非破产）的涨幅
    short_sym = short_syms[0]
    w_short = float(rec0["ls_weights"][short_sym])  # 负值，如 -0.25 或 -0.50
    # 令 w_short * r_spike ≈ -0.90 => r_spike ≈ 0.90 / abs(w_short)
    r_spike = 0.90 / abs(w_short)
    panel_liq = copy.deepcopy(panel)
    # 保持 t_entry 价格不变，将 t_entry + h 处该空头标的拉升 (1 + r_spike) 倍，同时压平其他标的该步波动使 raw_end_nav 稳定在 ~0.10
    for sym, bars in panel_liq.items():
        base_c = bars[t_entry]["c"]
        target_c = base_c * (1.0 + r_spike) if sym == short_sym else base_c
        for k in range(t_entry + 1, min(len(bars), t_entry + h + 1)):
            bars[k]["c"] = target_c
            bars[k]["o"] = target_c
            bars[k]["h"] = target_c * 1.001
            bars[k]["l"] = target_c * 0.999

    res_liq_0 = run_cross_sectional_momentum_analysis(
        panel_liq, factor_id="csmom_vol_adj", forward_horizon=h, interval="1h", market="crypto", fee_bps_one_way=0.0
    )
    res_liq_50 = run_cross_sectional_momentum_analysis(
        panel_liq, factor_id="csmom_vol_adj", forward_horizon=h, interval="1h", market="crypto", fee_bps_one_way=50.0
    )
    assert res_liq_0["ok"] and res_liq_50["ok"]
    assert res_liq_0["summary"]["solvency_audit"]["ls_liquidations"] >= 1
    assert res_liq_0["summary"]["solvency_audit"]["ls_bankrupt"] is False
    assert res_liq_50["summary"]["solvency_audit"]["ls_liquidations"] >= 1

    # 找到该强平调仓步：50bps 单边费率下，强平步骤的换手必须包含强平名义头寸（> 初始调仓换手），且强平后的净收益严格低于仅扣建仓费
    step_idx_audit = [i for i, r in enumerate(res_liq_0["rebal_audit"]) if int(r["t"]) == t_entry][0]
    turn_at_liq = float(res_liq_0["rebal_audit"][step_idx_audit]["turnovers"]["ls"])
    # 强平名义含 |w_short| * (1 + r_spike) + 其他多空仓位，总换手必显著大于普通单次调仓（>= 1.8）
    assert turn_at_liq >= 1.8
    # 在 50bps 费率下，该步净收益较 0 费率之差精确等于 turn_at_liq * 0.005（含强平手续费）
    ret_0 = float(res_liq_0["is_period_returns"]["ls"][step_idx_audit])
    ret_50 = float(res_liq_50["is_period_returns"]["ls"][step_idx_audit])
    assert (ret_0 - ret_50) == pytest.approx(turn_at_liq * 0.005, abs=1e-9)

    # 2) ic_stride > 1 时，rolling_cs_ic["cum_ic"] 必须是全序列前缀累计 IC，不得缩小 ~ic_stride 倍
    # 构造 T=620（有效 IC 点约 580 > 220 -> ic_stride=3）且具有强正截面动量分化，并精确比对全前缀和 vs 旧抽样和
    T_ic = 620
    t0 = 1_750_000_000
    panel_ic: dict[str, list[dict[str, Any]]] = {}
    for j in range(8):
        px = 100.0
        bars = []
        drift = 0.0008 * (j - 3.5)
        for t in range(T_ic):
            o = px
            c = max(1.0, o * (1.0 + drift + 0.00005 * math.sin(t / 13.0 + j)))
            bars.append({
                "t": t0 + t * 3600,
                "o": o,
                "h": max(o, c) * 1.001,
                "l": min(o, c) * 0.999,
                "c": c,
                "v": 5000.0,
                "qv": 5000.0 * c,
                "n": 80,
                "tbv": 2700.0,
                "tbqv": 2700.0 * c,
                "oi": 0.0,
                "oi_usd": 0.0,
                "funding_rate": 0.0,
                "taker_ls_ratio": 1.0,
            })
            px = c
        panel_ic[f"M{j:02d}USDT"] = bars

    res_ic = run_cross_sectional_momentum_analysis(
        panel_ic, factor_id="tsmom_multi", forward_horizon=4, interval="1h", market="crypto"
    )
    assert res_ic["ok"] is True
    roll_ic = res_ic["rolling_cs_ic"]
    assert 150 <= len(roll_ic) <= 220
    # 强正截面分化下，tsmom_multi 平均 IC > 0.7 且有效 IC 观测约 590 个（ic_stride=3）
    assert float(res_ic["summary"]["is_mean_ic"]) > 0.7
    assert float(res_ic["summary"]["oos_mean_ic"]) > 0.7
    n_expected_ics = T_ic - 25 - 4  # ~591, ic_stride = 3
    mean_ic_approx = 0.8 * float(res_ic["summary"]["is_mean_ic"]) + 0.2 * float(res_ic["summary"]["oos_mean_ic"])
    expected_total_cum = mean_ic_approx * n_expected_ics
    last_cum_ic = float(roll_ic[-1]["cum_ic"])
    # 精确检验全前缀累计 IC（~500+），而非旧 Bug 按 ic_stride=3 缩水至 ~len(roll_ic)
    assert last_cum_ic == pytest.approx(expected_total_cum, rel=0.05)
    assert last_cum_ic > len(roll_ic) * 2.0
