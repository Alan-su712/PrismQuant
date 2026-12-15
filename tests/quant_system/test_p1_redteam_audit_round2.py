"""红队二轮审计 3 项 P1 专项回归测试：
- P1-1: HMM anchor 必须仅依样本内 [:oos_split] 覆盖率选择，禁止 OOS 数据泄漏进 anchor 与 IS 体制/回测；
- P1-2: GP-2013 动态调仓必须在实时目标 latest_live_allocation 中真实执行，支持显式 live_prev_weights 并与 step_gp_weights 闭式一致；
- P1-3: _compute_drifted_weights 与横截面回测在净值触零/穿仓及低净值强平区严禁 1e-6 地板归一化与杠杆爆炸。
"""

from __future__ import annotations

import copy
import math
from typing import Any

import numpy as np
import pytest

from quant_system.research_os import cta_engine
from quant_system.research_os.cross_sectional import (
    DEFAULT_LIQUIDATION_NAV,
    DEFAULT_MAX_DRIFTED_GROSS,
    _compute_drifted_weights,
    run_cross_sectional_momentum_analysis,
)
from quant_system.research_os.cta_engine import (
    _bars_per_year,
    _estimate_lw_cov,
    _solve_math_risk_bridge_weights,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.cta_execution import compute_correlation_cluster_weights
from quant_system.research_os.gp_rebalancer import step_gp_weights
from tests.quant_system.test_paper_quant_kernels import _make_synthetic_panel


# =============================================================================
# P1-1: HMM anchor 严格仅依赖样本内 [:oos_split]，OOS 改动不得影响 anchor、IS 体制或 IS 回测
# =============================================================================
def test_p1_1_hmm_anchor_fallback_is_strictly_invariant_to_oos_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复现并回归验证：6 标的、T=316、oos_split=252 走 fallback 时，仅补齐 OOS 缺失 bar
    绝不得切换 anchor，IS 全部 252 根 HMM 体制标签、IS 总收益、IS 夏普与 IS 逐根交易/净值完全不变。
    """
    base6 = _make_synthetic_panel(n_syms=6, t_bars=316, seed=42)
    syms = list(base6.keys())

    # 构造走 fallback 且每根 >=4 标的（保持对齐 T=316, oos_split=252）的场景：
    # - preferred_anchor (syms[0]) 在 IS 前 20 根缺失（不满足 IS 全覆盖，迫使走 fallback）
    # - syms[1] 在 IS 满 252 根（IS 覆盖唯一最高），但缺全部 64 根 OOS（全样本仅 252 根）
    # - syms[2] 在 IS 缺前 10 根（242 根），但有完整 OOS（全样本 306 根 > 252 根）
    # - syms[3..5] 各自在 IS 中间错开缺 3 根（249 根），但有完整 OOS（全样本 313 根 > 252 根）
    # 旧代码用全样本 listed_mask 会在 missing_oos 选 syms[3]（313 根），补齐 syms[1] OOS 后切换为 syms[1]（316 根）
    p_missing_oos = copy.deepcopy(base6)
    p_missing_oos[syms[0]] = p_missing_oos[syms[0]][20:]
    p_missing_oos[syms[1]] = p_missing_oos[syms[1]][:252]
    p_missing_oos[syms[2]] = p_missing_oos[syms[2]][10:]
    p_missing_oos[syms[3]] = p_missing_oos[syms[3]][:40] + p_missing_oos[syms[3]][43:]
    p_missing_oos[syms[4]] = p_missing_oos[syms[4]][:80] + p_missing_oos[syms[4]][83:]
    p_missing_oos[syms[5]] = p_missing_oos[syms[5]][:120] + p_missing_oos[syms[5]][123:]

    # 仅补齐 syms[1] 的 OOS 后 64 根，同时极端扰动所有标的的 OOS 价格；IS 全部 bar 与 IS listed_mask 逐位不变
    p_filled_oos = copy.deepcopy(p_missing_oos)
    p_filled_oos[syms[1]] = copy.deepcopy(base6[syms[1]])
    for j, s in enumerate(syms):
        mult = 1.6 if j % 2 == 0 else 0.65
        for b in p_filled_oos[s]:
            if b["t"] >= base6[syms[1]][252]["t"]:
                b["o"] *= mult
                b["h"] *= mult
                b["l"] *= mult
                b["c"] *= mult

    captured_regimes: list[list[str]] = []
    orig_fit_hmm = cta_engine.fit_hmm_regimes

    def _spy_fit_hmm(*args: Any, **kwargs: Any) -> dict[str, Any]:
        out = orig_fit_hmm(*args, **kwargs)
        captured_regimes.append(list(out.get("regimes") or []))
        return out

    monkeypatch.setattr(cta_engine, "fit_hmm_regimes", _spy_fit_hmm)

    r1 = run_pure_math_cta_pipeline(p_missing_oos, market="crypto", interval="1h", fast_mode=True)
    r2 = run_pure_math_cta_pipeline(p_filled_oos, market="crypto", interval="1h", fast_mode=True)
    assert r1["ok"] and r2["ok"]
    assert r1["total_bars"] == 316 and r2["total_bars"] == 316
    oos_split = int(316 * 0.80)
    assert oos_split == 252

    # 1) 锚定标的必须严格按 IS 覆盖选出 syms[1]，不受 OOS 缺失/补齐影响
    assert r1["anchor_symbol"] == syms[1]
    assert r2["anchor_symbol"] == syms[1]

    # 2) IS 全部 252 根 HMM 体制标签逐根完全一致（不降采样）
    assert len(captured_regimes) == 2
    assert len(captured_regimes[0]) == 316
    assert captured_regimes[0][:oos_split] == captured_regimes[1][:oos_split]

    # 3) IS 总收益、IS 夏普、IS 全部回测曲线/换手/逐期收益完全一致
    assert r1["stage_b_in_sample_80"] == r2["stage_b_in_sample_80"]
    is_curves_1 = [c for c in r1["curves"] if not c["is_oos"]]
    is_curves_2 = [c for c in r2["curves"] if not c["is_oos"]]
    assert len(is_curves_1) == len(is_curves_2) and len(is_curves_1) > 100
    for c1, c2 in zip(is_curves_1, is_curves_2):
        assert c1["regime"] == c2["regime"]
        assert c1["hifi_turn"] == pytest.approx(c2["hifi_turn"], abs=1e-13)
        assert c1["hifi_ret"] == pytest.approx(c2["hifi_ret"], abs=1e-13)
        assert c1["hifi_eq"] == pytest.approx(c2["hifi_eq"], abs=1e-13)


def test_p1_1_preferred_anchor_check_also_ignores_oos_gaps() -> None:
    """当 preferred_anchor（如 BTCUSDT）在样本内 [:oos_split] 满覆盖但 OOS 存在缺口时，
    仍必须选 preferred_anchor，不得因 OOS 缺口触发 fallback 切换。
    """
    base = _make_synthetic_panel(n_syms=6, t_bars=260, seed=17)
    syms = list(base.keys())
    panel_oos_gap = copy.deepcopy(base)
    # preferred_anchor 为 syms[0]：保留全部 IS (0..207)，删掉最后 20 根 OOS
    panel_oos_gap[syms[0]] = panel_oos_gap[syms[0]][:240]

    r_full = run_pure_math_cta_pipeline(base, market="crypto", interval="1h", fast_mode=True)
    r_gap = run_pure_math_cta_pipeline(panel_oos_gap, market="crypto", interval="1h", fast_mode=True)
    assert r_full["ok"] and r_gap["ok"]
    assert r_full["anchor_symbol"] == syms[0]
    assert r_gap["anchor_symbol"] == syms[0]
    assert r_full["stage_b_in_sample_80"] == r_gap["stage_b_in_sample_80"]


# =============================================================================
# P1-2: GP-2013 动态调仓必须在实时目标 latest_live_allocation 中真实执行
# =============================================================================
def test_p1_2_gp_live_target_executes_closed_form_gp_recursion_and_responds_to_prev_w(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    panel = _make_synthetic_panel(n_syms=8, t_bars=320, seed=42)
    syms = sorted(panel.keys())

    # 1) 同一输入、同一 prev_w 下，直接验证 _solve_math_risk_bridge_weights 的 GP 分支与 step_gp_weights 闭式完全一致
    rng = np.random.default_rng(123)
    ret_win = rng.normal(0.0, 0.011, size=(60, 6))
    alpha_vec = np.array([1.15, 0.65, 0.15, -0.20, -0.75, -1.05], dtype=np.float64)
    prev_w_unit = np.array([0.12, -0.08, 0.05, 0.0, -0.10, 0.06], dtype=np.float64)
    gp_alpha_test = 0.456998
    gp_aim_test = 0.685569

    cov_shrunk = _estimate_lw_cov(ret_win, 6, shrinkage=0.35)
    sigma_norm = cov_shrunk / max(float(np.mean(np.diag(cov_shrunk))), 1e-6)
    w_mk = np.linalg.solve(4.5 * sigma_norm + 1e-4 * np.eye(6, dtype=np.float64), alpha_vec)
    w_mk = np.clip(w_mk, -0.35, 0.35)
    if float(np.sum(np.abs(w_mk))) > 1.0:
        w_mk /= float(np.sum(np.abs(w_mk)))
    expected_gp_closed = step_gp_weights(
        prev_w_unit,
        w_mk,
        alpha=gp_alpha_test,
        aim_discount=gp_aim_test,
        max_gross=1.0,
        max_single_weight=0.35,
    )
    actual_gp_no_cluster = _solve_math_risk_bridge_weights(
        alpha_vec,
        prev_w_unit,
        ret_win,
        allow_short=True,
        risk_aversion=4.5,
        turnover_penalty=0.90,
        shrinkage=0.35,
        max_single_weight=0.35,
        enable_cluster_decrowd=False,
        gp_alpha=gp_alpha_test,
        gp_aim_discount=gp_aim_test,
    )
    np.testing.assert_allclose(actual_gp_no_cluster, expected_gp_closed, atol=1e-12, rtol=0.0)

    # 2) 验证 run_pure_math_cta_pipeline 实时分支确实把 gp_alpha/gp_aim_discount/prev_w 传入目标求解函数，
    #    且输出的 live_bridge_weights 逐位匹配 step_gp_weights + 聚类去拥挤后的闭式结果
    live_calls: list[dict[str, Any]] = []
    orig_solve = cta_engine._solve_math_risk_bridge_weights

    def _spy_solve(*args: Any, **kwargs: Any) -> Any:
        res = orig_solve(*args, **kwargs)
        live_calls.append({"args": args, "kwargs": dict(kwargs), "res": res})
        return res

    monkeypatch.setattr(cta_engine, "_solve_math_risk_bridge_weights", _spy_solve)

    prev_map_a = {"SYM0USDT": 0.25, "SYM1USDT": -0.15, "SYM3USDT": -0.20, "SYM6USDT": 0.10}
    res_gp_a = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        fast_mode=True,
        rebalance_mode="gp_dynamic",
        live_prev_weights=prev_map_a,
    )
    assert res_gp_a["ok"] is True
    pk_a = res_gp_a["paper_kernels"]
    assert pk_a["rebalance_mode"] == "gp_dynamic"
    assert pk_a["live_gp_applied"] is True
    assert pk_a["live_prev_weights_source"] == "caller_supplied"

    # 最后一次对 _solve_math_risk_bridge_weights 的调用即为实时分支
    last_call = live_calls[-1]
    assert last_call["kwargs"]["gp_alpha"] == pytest.approx(pk_a["gp_params"]["alpha"], abs=1e-12)
    assert last_call["kwargs"]["gp_aim_discount"] == pytest.approx(pk_a["gp_params"]["aim_discount"], abs=1e-12)
    alpha_live_arg, prev_w_arg, ret_win_arg = last_call["args"][:3]
    expected_prev_arr = np.array([prev_map_a.get(s, 0.0) for s in res_gp_a["symbols"]], dtype=np.float64)
    np.testing.assert_allclose(prev_w_arg, expected_prev_arr, atol=1e-12)

    # 独立按 step_gp_weights 闭式 + 聚类去拥挤复算实时桥接权重，断言与 pipeline 输出精确相等
    n_live = alpha_live_arg.size
    cov_live = _estimate_lw_cov(ret_win_arg, n_live, shrinkage=0.35)
    sig_live = cov_live / max(float(np.mean(np.diag(cov_live))), 1e-6)
    w_mk_live = np.linalg.solve(4.5 * sig_live + 1e-4 * np.eye(n_live, dtype=np.float64), alpha_live_arg)
    w_mk_live = np.clip(w_mk_live, -0.35, 0.35)
    if float(np.sum(np.abs(w_mk_live))) > 1.0:
        w_mk_live /= float(np.sum(np.abs(w_mk_live)))
    w_gp_closed_live = step_gp_weights(
        prev_w_arg,
        w_mk_live,
        alpha=float(pk_a["gp_params"]["alpha"]),
        aim_discount=float(pk_a["gp_params"]["aim_discount"]),
        max_gross=1.0,
        max_single_weight=0.35,
    )
    w_gp_closed_live = np.clip(w_gp_closed_live, -0.35, 0.35)
    if float(np.sum(np.abs(w_gp_closed_live))) > 1.0:
        w_gp_closed_live /= float(np.sum(np.abs(w_gp_closed_live)))
    w_gp_expected_bridge = np.asarray(
        compute_correlation_cluster_weights(ret_win_arg, w_gp_closed_live, corr_threshold=0.70)["weights"],
        dtype=np.float64,
    )
    bridge_vec_out = np.array([pk_a["live_bridge_weights"].get(s, 0.0) for s in res_gp_a["symbols"]], dtype=np.float64)
    np.testing.assert_allclose(bridge_vec_out, w_gp_expected_bridge, atol=1e-5, rtol=0.0)

    monkeypatch.setattr(cta_engine, "_solve_math_risk_bridge_weights", orig_solve)

    # 3) 改变 prev_w 必须改变实时目标（正向 vs 反向持仓）
    prev_map_b = {"SYM0USDT": -0.25, "SYM1USDT": 0.25, "SYM3USDT": 0.20, "SYM6USDT": -0.10}
    res_gp_b = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        fast_mode=True,
        rebalance_mode="gp_dynamic",
        live_prev_weights=prev_map_b,
    )
    assert res_gp_a["latest_live_allocation"] != res_gp_b["latest_live_allocation"]
    assert res_gp_a["paper_kernels"]["live_target_weights"]["SYM0USDT"] > res_gp_b["paper_kernels"]["live_target_weights"]["SYM0USDT"]

    # 4) 默认未传 live_prev_weights 时采用回测末端状态 sim_hifi_last_state（非零默置），
    #    且 gp_dynamic vs qp_static 的 latest_live_allocation 不再相同（即便显式传全零 prev_w 也不相同），
    #    同时 latest_live_allocation 独立于最新信号计算而非直接复制 latest_sim_allocation
    res_gp_default = run_pure_math_cta_pipeline(
        panel, market="crypto", interval="1h", fast_mode=True, rebalance_mode="gp_dynamic"
    )
    res_gp_zero = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        fast_mode=True,
        rebalance_mode="gp_dynamic",
        live_prev_weights={s: 0.0 for s in syms},
    )
    res_qp = run_pure_math_cta_pipeline(
        panel, market="crypto", interval="1h", fast_mode=True, rebalance_mode="qp_static"
    )
    assert res_gp_default["paper_kernels"]["live_prev_weights_source"] == "sim_hifi_last_state"
    assert res_gp_default["paper_kernels"]["live_gp_applied"] is True
    assert res_qp["paper_kernels"]["live_gp_applied"] is False
    assert res_gp_default["latest_live_allocation"] != res_qp["latest_live_allocation"]
    assert res_gp_zero["latest_live_allocation"] != res_qp["latest_live_allocation"]
    assert res_gp_default["latest_live_allocation"] != res_gp_default["latest_sim_allocation"]


def test_p1_2_gp_live_vol_scaling_matches_backtest_actual_weight_variance_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归验证：gp_dynamic 实时分支与回测分支统一使用实际组合权重 w（含 tactical overlay）
    计算方差 port_var = w @ cov_lw @ w，严禁用单位方向 w/g 放大 port_rv_live 导致目标波动率被二次压低。
    """
    panel = _make_synthetic_panel(n_syms=8, t_bars=320, seed=42)
    bpy = _bars_per_year("1h")
    eff_max_lev = 1.80

    def _run_and_capture(
        *,
        target_vol_ann: float,
        enable_alphax_tactical: bool,
        high_vol_scale: float = 0.35,
    ) -> dict[str, Any]:
        solve_calls: list[tuple[tuple[Any, ...], dict[str, Any], Any]] = []
        tail_calls: list[tuple[tuple[Any, ...], dict[str, Any], dict[str, Any]]] = []
        tac_outputs: list[np.ndarray] = []

        orig_solve = cta_engine._solve_math_risk_bridge_weights
        orig_tail = cta_engine.compute_extreme_vol_deleverage_scale
        orig_tac = cta_engine._precompute_alphax_tactical_overlays

        def _spy_solve(*args: Any, **kwargs: Any) -> Any:
            out = orig_solve(*args, **kwargs)
            solve_calls.append((args, dict(kwargs), out))
            return out

        def _spy_tail(*args: Any, **kwargs: Any) -> dict[str, Any]:
            out = orig_tail(*args, **kwargs)
            tail_calls.append((args, dict(kwargs), dict(out)))
            return out

        def _spy_tac(*args: Any, **kwargs: Any) -> tuple[np.ndarray, np.ndarray]:
            out = orig_tac(*args, **kwargs)
            tac_outputs.append(out[0].copy())
            return out

        monkeypatch.setattr(cta_engine, "_solve_math_risk_bridge_weights", _spy_solve)
        monkeypatch.setattr(cta_engine, "compute_extreme_vol_deleverage_scale", _spy_tail)
        monkeypatch.setattr(cta_engine, "_precompute_alphax_tactical_overlays", _spy_tac)
        try:
            res = run_pure_math_cta_pipeline(
                panel,
                market="crypto",
                interval="1h",
                fast_mode=True,
                rebalance_mode="gp_dynamic",
                target_vol_ann=target_vol_ann,
                high_vol_scale=high_vol_scale,
                enable_alphax_tactical=enable_alphax_tactical,
            )
        finally:
            monkeypatch.setattr(cta_engine, "_solve_math_risk_bridge_weights", orig_solve)
            monkeypatch.setattr(cta_engine, "compute_extreme_vol_deleverage_scale", orig_tail)
            monkeypatch.setattr(cta_engine, "_precompute_alphax_tactical_overlays", orig_tac)

        assert res["ok"] is True
        syms = res["symbols"]
        last_solve_args, _, (w_bridge_act, live_c_diag) = solve_calls[-1]
        ret_win_act = last_solve_args[2]
        cov_lw = _estimate_lw_cov(ret_win_act, len(syms), shrinkage=0.35)

        # 按回测分支 (cta_engine.py:1285-1322) 完全同口径计算 w_tac、port_rv、vol_sc、tail_scale 与目标权重
        w_pre_vol = np.asarray(w_bridge_act, dtype=np.float64).copy()
        if enable_alphax_tactical and tac_outputs:
            ax_mult_last = tac_outputs[-1][-1]
            tac_w = w_pre_vol * ax_mult_last
            g_orig = float(np.sum(np.abs(w_pre_vol)))
            g_new = float(np.sum(np.abs(tac_w)))
            if g_orig > 1e-6 and g_new > 1e-6:
                w_pre_vol = tac_w * (g_orig / g_new)

        g_pre = float(np.sum(np.abs(w_pre_vol)))
        port_var_bt = float(w_pre_vol @ cov_lw @ w_pre_vol)
        port_rv_bt = math.sqrt(max(port_var_bt, 1e-10) * bpy)
        port_rv_dir_buggy = port_rv_bt / g_pre
        vol_sc_bt = min(eff_max_lev, max(0.30, float(target_vol_ann) / max(port_rv_bt, 0.06)))

        tail_args, _, tail_out = tail_calls[-1]
        port_rv_live_seen = float(tail_args[0])
        tail_scale = float(tail_out["tail_scale"])
        reg_live = str(res["curves"][-1]["regime"])
        reg_sc = float(high_vol_scale) if reg_live == "high_vol" else (0.70 if reg_live == "range" else 1.0)

        w_expected_final = w_pre_vol * vol_sc_bt * reg_sc * tail_scale
        g_exp = float(np.sum(np.abs(w_expected_final)))
        if g_exp > eff_max_lev:
            w_expected_final *= eff_max_lev / g_exp

        pk = res["paper_kernels"]
        w_actual_final = np.array([pk["live_target_weights"].get(s, 0.0) for s in syms], dtype=np.float64)
        w_stripped = w_actual_final / max(reg_sc * tail_scale, 1e-12)
        ann_vol_stripped = math.sqrt(float(w_stripped @ cov_lw @ w_stripped) * bpy)
        gross_stripped = float(np.sum(np.abs(w_stripped)))
        vol_sc_live_effective = gross_stripped / g_pre

        return {
            "res": res,
            "g_pre": g_pre,
            "port_rv_bt": port_rv_bt,
            "port_rv_dir_buggy": port_rv_dir_buggy,
            "port_rv_live_seen": port_rv_live_seen,
            "vol_sc_bt": vol_sc_bt,
            "vol_sc_live_effective": vol_sc_live_effective,
            "w_expected_final": w_expected_final,
            "w_actual_final": w_actual_final,
            "ann_vol_stripped": ann_vol_stripped,
            "gross_stripped": gross_stripped,
            "mean_abs_corr": float(live_c_diag.get("mean_abs_corr", 0.0)),
        }

    # 1) 独立反例场景（默认 tac=True, target_vol_ann=0.30）：
    #    live 分支必须与回测使用完全一致的实际权重方差（绝不使用被 1/g 放大的 port_rv_dir_buggy）
    c_default = _run_and_capture(target_vol_ann=0.30, enable_alphax_tactical=True)
    assert c_default["g_pre"] < 0.5  # GP 缩仓后 g ≈ 0.329366 < 1
    assert c_default["port_rv_live_seen"] == pytest.approx(c_default["port_rv_bt"], abs=1e-9)
    assert c_default["port_rv_live_seen"] < 0.5 * c_default["port_rv_dir_buggy"]
    assert c_default["vol_sc_live_effective"] == pytest.approx(c_default["vol_sc_bt"], abs=1e-4)
    np.testing.assert_allclose(c_default["w_actual_final"], c_default["w_expected_final"], atol=1e-5, rtol=0.0)
    # 不再被 g 二次压低到 ~0.0988，剥离 reg/tail 后精确达到目标波动率（或杠杆封顶后 port_rv * 1.8）
    expected_ann_vol_def = c_default["port_rv_bt"] * c_default["vol_sc_bt"]
    assert c_default["ann_vol_stripped"] == pytest.approx(expected_ann_vol_def, abs=1e-4)
    assert c_default["ann_vol_stripped"] > 0.28  # 远大于旧缺陷的 ~0.0988

    # 2) 杠杆上限生效场景（tac=False, target_vol_ann=0.30 -> 0.30 / 0.1654 > 1.80 触发 1.8 上限）：
    #    缩放后 gross = g * 1.8，年化波动率 = port_rv_actual * 1.8 ≈ 0.2977（绝非 ~0.10）
    c_capped = _run_and_capture(target_vol_ann=0.30, enable_alphax_tactical=False)
    assert c_capped["vol_sc_bt"] == pytest.approx(eff_max_lev, abs=1e-12)
    assert c_capped["port_rv_live_seen"] == pytest.approx(c_capped["port_rv_bt"], abs=1e-9)
    assert c_capped["vol_sc_live_effective"] == pytest.approx(eff_max_lev, abs=1e-4)
    assert c_capped["gross_stripped"] == pytest.approx(c_capped["g_pre"] * eff_max_lev, abs=1e-4)
    assert c_capped["ann_vol_stripped"] == pytest.approx(c_capped["port_rv_bt"] * eff_max_lev, abs=1e-4)
    np.testing.assert_allclose(c_capped["w_actual_final"], c_capped["w_expected_final"], atol=1e-5, rtol=0.0)

    # 3) 杠杆上限未触发场景（tac=False, target_vol_ann=0.22 -> vol_sc ≈ 1.443 < 1.80）：
    #    剥离 reg/tail 共同乘数后，组合实际年化波动率精确等于 target_vol_ann = 0.22，不再被 g 压成 g * 0.22
    c_uncapped = _run_and_capture(target_vol_ann=0.22, enable_alphax_tactical=False)
    assert 0.30 < c_uncapped["vol_sc_bt"] < eff_max_lev
    assert c_uncapped["port_rv_live_seen"] == pytest.approx(c_uncapped["port_rv_bt"], abs=1e-9)
    assert c_uncapped["vol_sc_live_effective"] == pytest.approx(c_uncapped["vol_sc_bt"], abs=1e-4)
    assert c_uncapped["ann_vol_stripped"] == pytest.approx(0.22, abs=1e-4)
    np.testing.assert_allclose(c_uncapped["w_actual_final"], c_uncapped["w_expected_final"], atol=1e-5, rtol=0.0)


# =============================================================================
# P1-3: _compute_drifted_weights 穿仓/极低净值防护 + 回测破产停止计费
# =============================================================================
def test_p1_3_drifted_weights_solvency_liquidation_and_no_leverage_explosion() -> None:
    w = np.array([0.5, 0.0, -0.5], dtype=np.float64)

    # 1) 正常温和收益：保持精确真实漂移权重 w*(1+r)/(1+w·r)
    r_normal = np.array([0.04, 0.01, -0.02], dtype=np.float64)
    wd_norm, st_norm = _compute_drifted_weights(w, r_normal, return_status=True)
    expected_norm = (w * (1.0 + r_normal)) / (1.0 + float(np.dot(w, r_normal)))
    np.testing.assert_allclose(wd_norm, expected_norm, atol=1e-12)
    assert st_norm["bankrupt"] is False and st_norm["liquidated"] is False

    # 2) 反例 A1: 空头暴涨 +100% -> gross_ret=-0.5, raw_end_nav=0.50 > 0.15，真实漂移 [1.0, 0.0, -2.0]，总杠杆 3.0 受控
    r_100 = np.array([0.0, 0.0, 1.0], dtype=np.float64)
    wd_100, st_100 = _compute_drifted_weights(w, r_100, return_status=True)
    assert np.all(np.isfinite(wd_100))
    np.testing.assert_allclose(wd_100, np.array([1.0, 0.0, -2.0]), atol=1e-12)
    assert float(np.sum(np.abs(wd_100))) == pytest.approx(3.0, abs=1e-12)
    assert float(np.sum(np.abs(wd_100))) <= DEFAULT_MAX_DRIFTED_GROSS
    assert st_100["bankrupt"] is False and st_100["liquidated"] is False

    # 3) 反例 A2: 空头暴涨 +190% -> gross_ret=-0.95, raw_end_nav=0.05 <= liquidation_nav(0.15)
    #    旧代码输出 [10, 0, -29]（39x 杠杆），修复后触发维护保证金强平，返回全零权重
    r_190 = np.array([0.0, 0.0, 1.9], dtype=np.float64)
    wd_190, st_190 = _compute_drifted_weights(w, r_190, return_status=True)
    assert np.all(np.isfinite(wd_190))
    np.testing.assert_array_equal(wd_190, np.zeros(3, dtype=np.float64))
    assert st_190["raw_end_nav"] == pytest.approx(0.05, abs=1e-12)
    assert st_190["liquidated"] is True
    assert st_190["bankrupt"] is False

    # 4) 反例 B1: 空头暴涨 +200% -> gross_ret=-1.0, raw_end_nav=0.0（穿仓破产）
    #    旧代码用 1e-6 地板输出 [500000, 0, -1500000]（2,000,000x 杠杆），修复后直接返回全零且标记破产
    r_200 = np.array([0.0, 0.0, 2.0], dtype=np.float64)
    wd_200, st_200 = _compute_drifted_weights(w, r_200, return_status=True)
    assert np.all(np.isfinite(wd_200))
    np.testing.assert_array_equal(wd_200, np.zeros(3, dtype=np.float64))
    assert st_200["bankrupt"] is True and st_200["liquidated"] is True

    # 5) 反例 B2: 空头暴涨 +300% -> gross_ret=-1.5, raw_end_nav=-0.5 < 0（深度穿仓）
    r_300 = np.array([0.0, 0.0, 3.0], dtype=np.float64)
    wd_300, st_300 = _compute_drifted_weights(w, r_300, return_status=True)
    assert np.all(np.isfinite(wd_300))
    np.testing.assert_array_equal(wd_300, np.zeros(3, dtype=np.float64))
    assert st_300["bankrupt"] is True and st_300["liquidated"] is True

    # 6) 自定义较低 liquidation_nav 时，仍受 max_gross_leverage 硬上限保护，绝不出现 39x 杠杆
    wd_low_liq, st_low_liq = _compute_drifted_weights(
        w, r_190, liquidation_nav=0.01, max_gross_leverage=DEFAULT_MAX_DRIFTED_GROSS, return_status=True
    )
    assert np.all(np.isfinite(wd_low_liq))
    assert float(np.sum(np.abs(wd_low_liq))) <= DEFAULT_MAX_DRIFTED_GROSS + 1e-9
    assert st_low_liq["leverage_capped"] is True
    assert DEFAULT_LIQUIDATION_NAV == pytest.approx(0.15)


def test_p1_3_cross_sectional_backtest_marks_bankruptcy_and_stops_trading_and_fees() -> None:
    """端到端横截面回测：构造单期空头标的暴涨触发 LS 穿仓破产，验证：
    - 破产后策略净值锁零（绝非 1e-6 续命）；
    - solvency_audit 明确标记 ls_bankrupt=True；
    - 破产后的所有调仓步不再建仓（ls_weights={}）、不再产生换手与费用（turnovers.ls=0.0）；
    - 期末不再产生清仓换手，全部汇总指标有限且不出现负净值继续放大。
    """
    panel = _make_synthetic_panel(n_syms=8, t_bars=180, seed=71)
    # 先跑一次定位某一个早中期调仓步的做空标的，然后制造该标的在持有期内暴涨 +400% 导致 LS 穿仓
    probe = run_cross_sectional_momentum_analysis(
        panel, factor_id="csmom_vol_adj", forward_horizon=6, interval="1h", market="crypto", fee_bps_one_way=6.0
    )
    assert probe["ok"] is True
    target_step = probe["rebal_audit"][5]
    short_syms = [s for s, wt in target_step["ls_weights"].items() if wt < 0.0]
    assert len(short_syms) >= 1
    exit_idx = int(target_step["exit_t"])

    panel_crash = copy.deepcopy(panel)
    # 在该调仓步持有期末及之后，被做空的标的整体暴涨 6 倍（+500%，LS 单期毛损约 -250%，必然穿仓破产）
    for s in short_syms:
        for t in range(exit_idx, len(panel_crash[s])):
            for fld in ("o", "h", "l", "c"):
                panel_crash[s][t][fld] *= 6.0

    res = run_cross_sectional_momentum_analysis(
        panel_crash, factor_id="csmom_vol_adj", forward_horizon=6, interval="1h", market="crypto", fee_bps_one_way=6.0
    )
    assert res["ok"] is True
    sm = res["summary"]
    solv = sm["solvency_audit"]
    assert solv["ls_bankrupt"] is True
    assert sm["ls_total_ret_pct"] == -100.0
    assert sm["terminal_liquidation"]["ls_turnover"] == 0.0

    # 找到破产发生步及后续全部步骤：破产后每步权重为空、换手严格为 0、曲线净值恒为 0.0
    bankrupt_curve_seen = False
    for pt in res["curves"]:
        assert math.isfinite(pt["ls_eq"]) and pt["ls_eq"] >= 0.0
        if pt["ls_eq"] == 0.0:
            bankrupt_curve_seen = True
        elif bankrupt_curve_seen:
            pytest.fail(f"破产后 ls_eq 不得死而复生或非零: {pt}")
    assert bankrupt_curve_seen is True

    # 破产发生后的后续调仓步全部空仓且零换手（停止计费）
    audit_after = [a for a in res["rebal_audit"] if a["t"] > exit_idx]
    assert len(audit_after) >= 5
    for a in audit_after:
        assert a["ls_weights"] == {}
        assert a["turnovers"]["ls"] == 0.0

    # 所有汇总指标有限、无 NaN / inf / 杠杆爆炸
    for k in ("ls_total_ret_pct", "ls_avg_turnover", "ls_total_turnover", "ls_sharpe_is", "ls_sharpe_oos"):
        assert math.isfinite(float(sm[k]))
    assert sm["ls_avg_turnover"] < 5.0
