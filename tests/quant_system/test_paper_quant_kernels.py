"""顶刊论文复现内核性质测试（M1 Gârleanu-Pedersen 2013 + M2 Man AHL 2015）。"""

from __future__ import annotations

import math

import numpy as np

from quant_system.research_os.cross_sectional import run_cross_sectional_momentum_analysis
from quant_system.research_os.cta_engine import (
    _compute_multi_horizon_trend,
    man_ahl_bell_response,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.gp_rebalancer import (
    build_gp_schedule_params,
    compute_aim_decay_discount,
    compute_gp_trading_rate,
    estimate_is_ar1_decay,
    step_gp_weights,
)


def _make_synthetic_panel(n_syms: int = 8, t_bars: int = 240, seed: int = 42) -> dict[str, list[dict]]:
    rng = np.random.default_rng(seed)
    panel: dict[str, list[dict]] = {}
    t0 = 1_750_000_000
    for i in range(n_syms):
        sym = f"SYM{i}USDT"
        drift = 0.0003 * (1 if i % 2 == 0 else -1)
        rets = rng.normal(drift, 0.012, size=t_bars)
        px = 100.0 * np.exp(np.cumsum(rets))
        bars = []
        for t in range(t_bars):
            c = float(px[t])
            o = float(px[t - 1]) if t > 0 else c
            h = max(o, c) * 1.004
            lo = min(o, c) * 0.996
            bars.append({
                "t": t0 + t * 3600,
                "o": o,
                "h": h,
                "l": lo,
                "c": c,
                "v": 1000.0 + float(rng.uniform(0, 500)),
                "funding_rate": 0.0001 * (1 if i < n_syms // 2 else -1),
                "oi": 50000.0 + 100.0 * t,
            })
        panel[sym] = bars
    return panel


def test_gp_trading_rate_and_aim_discount_monotonicity() -> None:
    """验证 Gârleanu-Pedersen 闭式性质（P0-1/P1-1 修正后）：
    - a^2 + a = κ, α = 1/(1+a), κ=0 -> (α=1, a=0)（原测试中 c_zero=1e9 为已移除的旧错误哨兵）
    - 瞄准点折扣 w_aim = 1/(1 + φ*a)，成本越高 α 越小，快因子折扣显著低于慢因子。
    """
    a_zero, c_zero = compute_gp_trading_rate(0.0)
    a_low, c_low = compute_gp_trading_rate(1.0)
    a_high, c_high = compute_gp_trading_rate(10.0)
    assert a_zero == 1.0
    assert c_zero == 0.0
    assert 0.0 < a_high < a_low < a_zero
    assert 0.0 == c_zero < c_low < c_high

    # 慢因子 (phi=0.05) 应比快因子 (phi=0.80) 获得更高的瞄准点保留权重，且精确匹配 1/(1 + φ*a)
    disc_slow = compute_aim_decay_discount(0.05, c_low)
    disc_fast = compute_aim_decay_discount(0.80, c_low)
    assert abs(disc_slow - 1.0 / (1.0 + 0.05 * c_low)) < 1e-12
    assert abs(disc_fast - 1.0 / (1.0 + 0.80 * c_low)) < 1e-12
    assert 0.0 < disc_fast < disc_slow <= 1.0
    assert compute_aim_decay_discount(0.5, c_zero) == 1.0


def test_gp_is_ar1_decay_zero_oos_leakage() -> None:
    """验证 80% IS AR(1) 衰减率估计对后 20% OOS 任意篡改保持 100% 不变。"""
    rng = np.random.default_rng(7)
    T, N = 200, 6
    mat = np.zeros((T, N), dtype=np.float64)
    for t in range(1, T):
        mat[t] = 0.75 * mat[t - 1] + rng.normal(0.0, 0.3, size=N)

    oos_split = 160
    res_orig = estimate_is_ar1_decay(mat, oos_split, step=2)

    mat_corrupted = mat.copy()
    mat_corrupted[oos_split:] = rng.normal(0.0, 50.0, size=(T - oos_split, N))
    res_corrupted = estimate_is_ar1_decay(mat_corrupted, oos_split, step=2)

    assert res_orig == res_corrupted
    assert 0.05 <= res_orig["phi"] <= 0.90


def test_gp_cross_sectional_strictly_reduces_turnover() -> None:
    """验证横截面 Gârleanu-Pedersen 动态平滑调仓严格降低平均换手率并输出完整 A/B 诊断。"""
    panel = _make_synthetic_panel(n_syms=8, t_bars=220, seed=101)
    res = run_cross_sectional_momentum_analysis(
        panel,
        market="crypto",
        interval="1h",
        forward_horizon=6,
        fee_bps_one_way=8.0,
    )
    assert res["ok"] is True
    gp = res["summary"]["gp_comparison"]
    assert gp["comparison_basis"] == "aim_discount_parity_static"
    assert gp["gp_alpha"] < 1.0
    assert gp["gp_avg_turnover"] < gp["parity_ref_avg_turnover"]
    assert gp["gp_avg_turnover"] < res["summary"]["ls_avg_turnover"]
    assert gp["turnover_reduction_pct"] > 20.0
    assert "gp_ls_eq" in res["curves"][0]
    assert "gp_ref_eq" in res["curves"][0]

    # 校验单步平滑权重性质
    w0 = np.array([0.5, -0.5, 0.0])
    wt = np.array([0.0, 0.5, -0.5])
    w1 = step_gp_weights(w0, wt, alpha=0.4, aim_discount=0.8, max_gross=1.0)
    assert float(np.sum(np.abs(w1 - w0))) < float(np.sum(np.abs(wt - w0)))


def test_man_ahl_bell_response_peaks_at_sqrt2_and_damps_extremes() -> None:
    """验证 Man AHL (2015) 钟形响应函数在 |z|=sqrt(2) 达峰值，且极端过热区 |z|=4.0 主动减仓。"""
    z = np.array([-4.0, -math.sqrt(2.0), 0.0, math.sqrt(2.0), 2.5, 4.0], dtype=np.float64)
    u = man_ahl_bell_response(z)
    assert abs(float(u[2])) < 1e-12
    assert float(u[3]) > float(u[4]) > float(u[5]) > 0.0
    assert float(u[1]) < 0.0 and abs(float(u[1]) + float(u[3])) < 1e-9
    assert abs(float(u[5])) < 0.25 * float(u[3])


def test_man_ahl_multi_horizon_trend_strictly_causal() -> None:
    """验证 Man AHL 双重波动率归一化多周期趋势严格因果（修改未来价格不改变历史信号）。"""
    rng = np.random.default_rng(19)
    T, N = 160, 4
    close = 100.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, size=(T, N)), axis=0))
    rv = np.full((T, N), 0.01, dtype=np.float64)

    s1, _ = _compute_multi_horizon_trend(close, rv, "1h", response_mode="man_ahl_bell")
    close2 = close.copy()
    close2[120:] *= 3.5
    s2, _ = _compute_multi_horizon_trend(close2, rv, "1h", response_mode="man_ahl_bell")
    assert np.allclose(s1[:120], s2[:120], atol=1e-12)


def test_cta_pipeline_supports_gp_dynamic_and_man_ahl_bell() -> None:
    """验证纯数学 CTA 管线同时支持 gp_dynamic 调仓与 man_ahl_bell 响应模式并输出 paper_kernels 遥测。"""
    panel = _make_synthetic_panel(n_syms=6, t_bars=220, seed=303)
    res_base = run_pure_math_cta_pipeline(panel, market="crypto", interval="1h", fast_mode=True)
    res_paper = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="1h",
        fast_mode=True,
        rebalance_mode="gp_dynamic",
        trend_response_mode="man_ahl_bell",
    )
    assert res_base["ok"] is True
    assert res_paper["ok"] is True
    pk = res_paper["paper_kernels"]
    assert pk["rebalance_mode"] == "gp_dynamic"
    assert pk["trend_response_mode"] == "man_ahl_bell"
    assert pk["live_gp_applied"] is True
    assert pk["live_prev_weights_source"] == "sim_hifi_last_state"
    assert res_paper["latest_live_allocation"] != res_base["latest_live_allocation"]
    assert 0.0 < pk["gp_params"]["alpha"] < 1.0
    gp_sched = build_gp_schedule_params(np.ones((40, 3)), 30, fee_bps_one_way=5.0)
    assert gp_sched["kappa"] > 0.0


def test_shadow_paper_bridge_live_alpha_decay_demotes_promotion(tmp_path) -> None:
    """验证 M4 反向衰减哨兵：滑点超回测假设 2× 时触发 DECAY_DEMOTE 并阻断实盘晋级。"""
    from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge

    bridge = ShadowPaperBridge(base_dir=tmp_path / "shadow", warehouse_path=tmp_path / "wh.duckdb")
    bridge.deploy_recipe({"id": "demo_cta", "market": "crypto", "interval": "1h", "expected_slippage_bps": 3.0})
    bridge._state["step_count"] = 10
    bridge._state["slippage_samples_bps"] = [9.5, 10.2, 8.8]  # > 2 * 3.0bp
    bridge._save_state()

    res = bridge.promote_to_live_candidate()
    assert res["ok"] is False
    assert "DECAY_DEMOTE" in res["error"]
    decay = res["live_promotion"]["alpha_decay"]
    assert decay["decay_alert"] is True
    assert decay["action"] == "DECAY_DEMOTE"
    assert res["live_promotion"]["checks"]["decay_clean"] is False

    # 强制预览导出依然可用
    forced = bridge.promote_to_live_candidate(force=True)
    assert forced["ok"] is True


def test_dispatcher_stage1_helper_and_warnings_contract() -> None:
    """验证 M3 阶段辅助方法与结构化 stage_warnings 契约。"""
    from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher

    panel = _make_synthetic_panel(n_syms=4, t_bars=30, seed=5)
    snap1 = ResearchCentralDispatcher._build_panel_snapshot_id("crypto", "1h", panel)
    snap2 = ResearchCentralDispatcher._build_panel_snapshot_id("crypto", "1h", panel)
    assert len(snap1) == 16 and snap1 == snap2

    sink: list[dict[str, str]] = []
    ResearchCentralDispatcher._record_stage_warning(sink, "warehouse_sync", RuntimeError("mock timeout"))
    assert len(sink) == 1 and sink[0]["stage"] == "warehouse_sync" and "mock timeout" in sink[0]["message"]


def test_llm_factor_mining_ast_guard_and_experiment_directive_sanitization(tmp_path, monkeypatch) -> None:
    """验证真·LLM 科研闭环 ①②：AST 白名单预检过滤恶意/越界公式 + 受控实验单硬边界钳制。"""
    import json
    from quant_system.research_os.llm_analyst import (
        propose_llm_factor_blueprints,
        sanitize_llm_experiment_directive,
    )
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-mock-key")
    cfg_path = tmp_path / "runtime_config.json"
    cfg = UserRuntimeConfig(llm_enabled=True, llm_provider="openai", llm_model="gpt-4o-mini")
    save_runtime_config(cfg, cfg_path)

    def _mock_post(_url, _headers, _body, _timeout):
        payload = {
            "candidates": [
                {
                    "id": "good_1",
                    "name_cn": "波动压缩动量",
                    "name_en": "Vol-Squeeze Mom",
                    "formula": "clip(ts_ret(close, 10) / (rv_14 + 0.0005), -3.0, 3.0)",
                    "rationale_cn": "低波后动量释放",
                },
                {
                    "id": "bad_eval",
                    "name_cn": "恶意注入",
                    "formula": "__import__('os').system('echo hack')",
                },
                {
                    "id": "bad_tradfi_deriv",
                    "name_cn": "美股非法资金费率",
                    "formula": "ts_zscore(funding_pressure, 12)",
                },
            ]
        }
        return {"choices": [{"message": {"content": json.dumps(payload, ensure_ascii=False)}}]}

    res = propose_llm_factor_blueprints(
        market="tradfi",
        interval="1h",
        current_regime="range",
        existing_formulas=[],
        runtime_config_path=cfg_path,
        use_llm=True,
        http_post=_mock_post,
    )
    assert res["ok"] is True
    assert res["mode"] == "llm"
    assert len(res["blueprints"]) == 1
    assert res["blueprints"][0]["origin"] == "llm_generated"
    assert res["rejected"] == 2  # 拦截了代码注入 + 美股非法资金费率字段

    # 验证闭环 ② 实验指令硬边界钳制（即使 LLM 传极端越界值也会被安全钳制）
    clean = sanitize_llm_experiment_directive({
        "label_cn": "LLM极端越界测试",
        "rebalance_mode": "unknown_hack",
        "trend_response_mode": "man_ahl_bell",
        "rebalance_bars": 999,
        "no_trade_band": 5.0,
        "w_csmom": 99.0,
        "w_tsmom": -5.0,
        "w_carry": 10.0,
    })
    assert clean is not None
    assert clean["rebalance_mode"] == "gp_dynamic"
    assert clean["trend_response_mode"] == "man_ahl_bell"
    assert clean["rebalance_bars"] == 24
    assert clean["no_trade_band"] == 0.10
    assert clean["w_carry"] == 0.30
    assert abs(clean["w_csmom"] + clean["w_tsmom"] + clean["w_orderflow"] + clean["w_oi_fr"] - 1.0) < 0.02


