"""Lumen OS 2.0 单元测试：时空近期度算子、单因子分布体检（直方图/PSI/半衰期）、不公平 AI 调度器与 CTA/HTTP 闭环。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np

from quant_system.dashboard.server import create_server
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.research_os.asymmetric_scheduler import AsymmetricFactorScheduler, _compute_dynamic_budgets
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark, upsert_rich_bars
from quant_system.research_os.factor_lab import (
    PRESET_FACTORS,
    compute_distribution_audit,
    evaluate_factor_expression,
    compile_and_eval_factor,
    extract_microstructure_features,
)


def _seed_tmp_warehouse(db_path: Path, market: str = "crypto") -> dict[str, list[dict]]:
    syms = (
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"]
        if market == "crypto"
        else ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"]
    )
    panel = generate_correlated_universe_benchmark(syms, interval="15m", count=420)
    src = "binance_vision_rich" if market == "crypto" else "schwab_1m_yahoo_5m_bvc"
    for sym, bars in panel.items():
        upsert_rich_bars(market, sym, "15m", bars, db_path=db_path, source=src)
    return panel


def test_ts_recency_and_concentration_math_exactness_and_causality() -> None:
    vol = np.array([10.0, 20.0, 30.0, 40.0, 50.0, 100.0, 10.0, 10.0, 10.0, 10.0], dtype=np.float64)
    fields = {"volume": vol, "close": np.linspace(100.0, 109.0, vol.size)}

    rec = compile_and_eval_factor("ts_recency(volume, 5)", fields)
    # t=4: (4*50 + 3*40 + 2*30 + 1*20 + 0*10) / (50+40+30+20+10) = 400 / 150
    expected_t4 = (4 * 50 + 3 * 40 + 2 * 30 + 1 * 20 + 0 * 10) / 150.0
    assert abs(float(rec[4]) - expected_t4) < 1e-12
    # 等价形式 (V1+V2+V3+V4)/V5 验证
    v1 = vol[5]
    v2 = vol[4] + vol[5]
    v3 = vol[3] + vol[4] + vol[5]
    v4 = vol[2] + vol[3] + vol[4] + vol[5]
    v5 = vol[1] + vol[2] + vol[3] + vol[4] + vol[5]
    assert abs(float(rec[5]) - ((v1 + v2 + v3 + v4) / v5)) < 1e-12

    # 严格因果性：修改 t >= 6 的未来值不得影响 t <= 5 的输出
    vol_tampered = vol.copy()
    vol_tampered[6:] = np.array([99999.0, 1.0, 88888.0, 2.0])
    rec_tampered = compile_and_eval_factor("ts_recency(volume, 5)", {"volume": vol_tampered, "close": fields["close"]})
    assert np.allclose(rec[:6], rec_tampered[:6], atol=1e-12, equal_nan=True)

    # 时间集中度 HHI：均匀序列 = 1/w = 0.20；单柱脉冲 = 1.0
    uniform_v = np.full(12, 25.0, dtype=np.float64)
    conc_u = compile_and_eval_factor("ts_concentration(volume, 5)", {"volume": uniform_v})
    assert abs(float(conc_u[-1]) - 0.20) < 1e-12

    spike_v = np.array([0.0, 0.0, 0.0, 0.0, 100.0, 0.0, 0.0, 0.0, 0.0, 0.0], dtype=np.float64)
    conc_s = compile_and_eval_factor("ts_concentration(volume, 5)", {"volume": spike_v})
    assert abs(float(conc_s[4]) - 1.0) < 1e-12


def test_distribution_audit_histogram_psi_and_half_life() -> None:
    rng = np.random.default_rng(2026)

    # 1) 稳态白噪声 -> PSI 极低、半衰期极短
    stable_white = rng.normal(loc=2.0, scale=0.45, size=600)
    aud_stable = compute_distribution_audit(stable_white)
    assert len(aud_stable["histogram"]["counts"]) == 24
    assert len(aud_stable["histogram"]["edges"]) == 25
    assert aud_stable["psi"]["psi_median"] < 0.10
    assert aud_stable["psi"]["status"] == "stable"
    assert aud_stable["persistence"]["half_life_bars"] < 2.0

    # 2) 剧烈跨期漂移 -> PSI >= 0.25 (severe_drift)
    drifting = np.concatenate([rng.normal(0.0, 0.5, 200), rng.normal(4.5, 0.5, 400)])
    aud_drift = compute_distribution_audit(drifting)
    assert aud_drift["psi"]["psi_median"] >= 0.25
    assert aud_drift["psi"]["status"] == "severe_drift"

    # 3) 高持续性 AR(1) (phi=0.92) -> 半衰期显著长于白噪声 (理论 ln(0.5)/ln(0.92) ≈ 8.3 bars)
    ar = np.zeros(800, dtype=np.float64)
    eps = rng.normal(0.0, 0.3, 800)
    for i in range(1, 800):
        ar[i] = 0.92 * ar[i - 1] + eps[i]
    aud_ar = compute_distribution_audit(ar)
    assert aud_ar["persistence"]["half_life_bars"] >= 4.0


def test_new_recency_preset_factors_evaluate_with_distribution_audit() -> None:
    panel = generate_correlated_universe_benchmark(["BTCUSDT"], interval="15m", count=360)
    bars = panel["BTCUSDT"]
    expected_ids = {
        "volume_recency_5",
        "price_recency_5",
        "recency_ignition",
        "recency_absorption",
        "recency_weighted_trend",
    }
    preset_map = {p["id"]: p for p in PRESET_FACTORS}
    assert expected_ids.issubset(preset_map.keys())

    for fid in expected_ids:
        res = evaluate_factor_expression(bars, preset_map[fid]["formula"], forward_horizon=4, rolling_window=40)
        assert res["ok"] is True, f"{fid} failed: {res.get('error')}"
        assert "distribution_audit" in res
        assert len(res["distribution_audit"]["histogram"]["counts"]) == 24
        assert "psi_median" in res["metrics"]
        assert "half_life_bars" in res["metrics"]


def test_asymmetric_scheduler_tiered_allocation_incubation_and_manual_controls(tmp_path: Path) -> None:
    panel = generate_correlated_universe_benchmark(["BTCUSDT"], interval="15m", count=420)
    bars = panel["BTCUSDT"]
    ledger_path = tmp_path / "asymmetric_ledger.json"

    sched = AsymmetricFactorScheduler(ledger_path=ledger_path)
    out = sched.run_asymmetric_cycle(bars, forward_horizon=4, allow_incubation=True, max_incubate=2)
    assert out["ok"] is True
    assert out["generation"] == 1
    alloc = out["budget_allocation"]
    assert alloc["elite_pct"] >= 25.0
    assert alloc["pruned_pct"] == 0.0
    assert "dynamic_telemetry" in out
    assert 0.0 <= out["dynamic_telemetry"]["recommended_elite_blend"] <= 0.35
    assert len(out["elite_factors"]) >= 1
    assert len(out["factors"]) >= len(PRESET_FACTORS)

    # AI 新孵化因子必须全部通过零未来函数 AST 检验
    feats = extract_microstructure_features(bars)["fields"]
    for ni in out["newly_incubated"]:
        series = compile_and_eval_factor(ni["formula"], feats)
        assert series.size == len(bars)

    # 人工管控：剔除、复活、置顶精英、恢复自动
    target_id = out["factors"][0]["id"]
    code, res_p = sched.apply_manual_action(target_id, "prune")
    assert code == 200 and res_p["ok"] is True
    snap = sched.get_snapshot()
    hit = next(x for x in snap["factors"] if x["id"] == target_id)
    assert hit["tier"] == "pruned" and hit["strategy_weight_pct"] == 0.0

    code, res_r = sched.apply_manual_action(target_id, "revive")
    assert code == 200 and res_r["ok"] is True
    code, res_e = sched.apply_manual_action(target_id, "pin_elite")
    assert code == 200 and res_e["ok"] is True
    snap2 = sched.get_snapshot()
    hit2 = next(x for x in snap2["factors"] if x["id"] == target_id)
    assert hit2["tier"] == "elite" and hit2["manual_override"] == "elite"

    code_bad, _ = sched.apply_manual_action(target_id, "invalid_action")
    assert code_bad == 400


def test_cta_engine_with_recency_gate_and_elite_factors() -> None:
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"],
        interval="15m",
        count=360,
    )
    elite_formulas = [
        {"id": "recency_weighted_trend", "formula": "ts_zscore(ret_5 * (ts_recency(volume, 5) - 2.0), 24)", "weight": 0.6, "sign": 1.0},
        {"id": "recency_ignition", "formula": "ts_zscore((ts_recency(volume, 5) - 2.0) * (ts_recency(abs(ret_1), 5) - 2.0), 24)", "weight": 0.4, "sign": 1.0},
    ]
    res = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="15m",
        rebalance_bars=6,
        top_k=2,
        recency_gate=True,
        elite_factor_formulas=elite_formulas,
    )
    assert res["ok"] is True
    assert "stage_b_oos_20" in res
    assert "total_return_pct" in res["stage_b_oos_20"]
    assert "tier3_hifi_simulation" in res["three_tier_bridge"]


def test_dispatcher_end_to_end_and_asymmetric_http_routes(tmp_path: Path) -> None:
    base = tmp_path / "ros"
    db_path = base / "market_warehouse.duckdb"
    _seed_tmp_warehouse(db_path, market="crypto")

    disp = ResearchCentralDispatcher(
        base_dir=base,
        warehouse_path=db_path,
        saved_runs_path=base / "saved_runs.json",
        saved_runs_lock=base / "saved_runs.lock",
        proposals_path=tmp_path / "proposals.json",
    )
    disp.update_config({
        "auto_enabled": False,
        "market_mode": "crypto",
        "auto_sync_if_stale": False,
        "use_llm": False,
        "allow_factor_incubation": True,
        "auto_shadow_sync": False,
    })
    rep = disp.run_cycle_sync(market="crypto", interval="15m", force_sync=False, use_llm=False, trigger="test_lumen2")
    assert rep["ok"] is True
    assert rep["asymmetric_dispatch"]["ok"] is True
    assert len(rep["asymmetric_dispatch"]["elite_factors"]) >= 1
    opt = rep["cta_optimization"]
    assert opt["incremental_audit"]["status"] == "insufficient"
    assert opt["elite_injected_ids"] == opt["selected_recipe"]["elite_factor_formulas"] == []
    assert opt["selected_recipe"]["elite_blend_weight"] == 0.0
    assert rep["plain_brief"]["headline_cn"]
    assert len(rep["plain_brief"]["bullets_cn"]) == 4
    assert len(rep["plain_brief"]["bullets_en"]) == 4

    # HTTP 路由端到端验收
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        runtime_config_path=tmp_path / "cfg.json",
        secrets_path=tmp_path / "sec.bin",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        root = f"http://127.0.0.1:{srv.server_port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        with opener.open(f"{root}/api/research/dispatcher/asymmetric", timeout=10) as r:
            assert r.status == 200
            asym_snap = json.loads(r.read().decode("utf-8"))
            assert asym_snap["ok"] is True

        # 构造带 CSRF + Origin 的 POST 测试 factor-action
        csrf = getattr(srv, "csrf_token", "")
        target_fid = PRESET_FACTORS[0]["id"]
        req = urllib.request.Request(
            f"{root}/api/research/dispatcher/factor-action",
            data=json.dumps({"factor_id": target_fid, "action": "prune"}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": root,
                "X-PrismQuant-Token": csrf,
            },
            method="POST",
        )
        with opener.open(req, timeout=10) as r:
            assert r.status == 200
            act_res = json.loads(r.read().decode("utf-8"))
            assert act_res["ok"] is True
            assert act_res["action"] == "prune"
    finally:
        srv.shutdown()
        srv.server_close()


def test_dynamic_asymmetric_v2_regime_vault_data_delta_shrinkage_and_panel_audit(tmp_path: Path) -> None:
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "LINKUSDT"],
        interval="15m",
        count=360,
    )
    anchor_bars = panel["BTCUSDT"]
    sched = AsymmetricFactorScheduler(ledger_path=tmp_path / "dyn2_ledger.json")

    # 1) 趋势市 + 6 标的联合体检 -> 防守槽 Top 因子必须获得体制保底豁免，且 panel_assets_checked == 6
    r1 = sched.run_asymmetric_cycle(
        anchor_bars,
        current_regime="trend_up",
        panel=panel,
        allow_incubation=True,
        max_incubate=2,
    )
    assert r1["ok"] is True
    assert r1["generation"] == 1
    tel1 = r1["dynamic_telemetry"]
    assert tel1["active_regime"] == "trend_up"
    assert tel1["protected_slot"] == "defensive"
    assert tel1["dormant_protected_count"] >= 1
    assert tel1["panel_assets_checked"] == 6
    assert tel1["data_delta_status"] == "init"
    protected_factors = [f for f in r1["factors"] if f.get("dormant_protected")]
    assert len(protected_factors) >= 1
    assert all(f["tier"] != "pruned" for f in protected_factors)

    # 2) 数据增量门控防空转：同一段历史 & 相同体制连跑第 2 轮 -> 冻结代数且暂停新孵化
    r2 = sched.run_asymmetric_cycle(
        anchor_bars,
        current_regime="trend_up",
        panel=panel,
        allow_incubation=True,
        max_incubate=2,
        force_step=False,
    )
    assert r2["generation"] == 1
    assert r2["dynamic_telemetry"]["data_delta_status"] == "stale_window"
    assert r2["newly_incubated"] == []

    # 3) 市场体制跳变 (trend_up -> high_vol) -> 立即解除冻结推进代数，并转为保护趋势槽
    r3 = sched.run_asymmetric_cycle(
        anchor_bars,
        current_regime="high_vol",
        panel=panel,
        allow_incubation=True,
        max_incubate=1,
        force_step=False,
    )
    assert r3["generation"] == 2
    assert r3["dynamic_telemetry"]["data_delta_status"] == "regime_shift"
    assert r3["dynamic_telemetry"]["protected_slot"] == "trend"

    # 4) 置信度自适应收缩硬边界验证：弱信号下触发探索倒灌 + CTA 注入收缩至 0%
    mock_tiers = {"elite": [{"id": "e1"}], "challenger": [{"id": "c1"}], "probation": [{"id": "p1"}], "pruned": []}
    eb_low, cb_low, _pb_low, blend_low, mode_low = _compute_dynamic_budgets(mock_tiers, 0.12, "range")
    assert mode_low == "exploration_boost"
    assert blend_low == 0.0
    assert cb_low > eb_low  # 算力反向倒灌给探索池

    eb_hi, cb_hi, _pb_hi, blend_hi, mode_hi = _compute_dynamic_budgets(mock_tiers, 0.85, "trend_up")
    assert mode_hi == "high_conviction"
    assert eb_hi > cb_hi
    assert 0.20 <= blend_hi <= 0.35

    # 高波体制额外 ×0.75 防守收缩
    _, _, _, blend_hv, _ = _compute_dynamic_budgets(mock_tiers, 0.85, "high_vol")
    assert blend_hv < blend_hi

    # 5) CTA 引擎支持 elite_blend_weight=0.0 零注入安全运行
    res_zero = run_pure_math_cta_pipeline(
        panel,
        market="crypto",
        interval="15m",
        rebalance_bars=6,
        top_k=2,
        recency_gate=True,
        elite_factor_formulas=r3["elite_factors"],
        elite_blend_weight=0.0,
    )
    assert res_zero["ok"] is True
