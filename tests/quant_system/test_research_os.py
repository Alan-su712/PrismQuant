"""PrismQuant Research OS 全链路单元测试与 HTTP 端到端集成测试。

覆盖：
1. 4-State Gaussian HMM 体制识别（4 态语义标定、转移矩阵行和为 1、区间连续性、分体制策略拆账）
2. 扩展版 Order-Flow Volume Profile（POC / VAH / VAL 价值区、买卖额拆分、价位停留时长）与严格防前视 Method Contract 树模型特征筛查
3. Factor Lab AST 安全求值（禁止代码注入/未授权属性访问）、Result Compass 6 维雷达评分、Rolling IC、5 分位单调性、多因子相关性去冗余矩阵、Saved Runs 持久化 CRUD
4. Stage A Fast Backtest vs Stage B High-Fidelity Simulation 两阶段对比与 Reality Gap 鸿沟拆解
5. Dashboard HTTP /api/research/* 全端点（GET/POST/CSRF 校验）与 K 线 HMM 叠加层集成
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from quant_system.dashboard.server import create_server
from quant_system.research_os.factor_lab import (
    compile_and_eval_factor,
    compute_factor_correlation_matrix,
    delete_saved_factor_run,
    evaluate_factor_expression,
    list_saved_factor_runs,
    save_factor_run,
)
from quant_system.research_os.hmm_regime import REGIME_LABELS, decompose_strategy_by_regime, fit_hmm_regimes
from quant_system.research_os.orderflow_features import (
    compute_extended_volume_profile,
    extract_microstructure_features,
    run_tree_feature_research,
)
from quant_system.research_os.service import compute_kline_regime_overlay, generate_deterministic_benchmark_candles
from quant_system.research_os.two_stage_sim import run_two_stage_simulation


def test_hmm_four_state_regime_and_decomposition() -> None:
    candles = generate_deterministic_benchmark_candles("BTCUSDT", "15m", 320)
    hmm = fit_hmm_regimes(candles, interval="15m")
    assert hmm["ok"] is True
    assert len(hmm["regimes"]) == 320
    assert set(hmm["regimes"]).issubset(set(REGIME_LABELS))
    assert hmm["current_regime"] in REGIME_LABELS
    assert 0.0 <= hmm["current_prob"] <= 1.0
    assert len(hmm["segments"]) >= 2
    assert hmm["segments"][0]["start_idx"] == 0
    assert hmm["segments"][-1]["end_idx"] == 319

    # 马尔可夫状态转移矩阵每行概率和应近似为 1
    tm = hmm["transition_matrix"]["matrix"]
    assert len(tm) == 4
    for row in tm:
        assert len(row) == 4
        assert abs(sum(row) - 1.0) < 0.01

    # 分体制策略拆账覆盖全部 4 态
    bar_rets = [0.0002 if r == "trend_up" else -0.0001 for r in hmm["regimes"]]
    decomp = decompose_strategy_by_regime(bar_rets, hmm["regimes"], interval="15m")
    assert [d["regime"] for d in decomp] == list(REGIME_LABELS)

    # 主 K 线轻量叠加层
    ov = compute_kline_regime_overlay(candles, interval="15m")
    assert ov["ok"] is True
    assert len(ov["regimes"]) == 320
    assert len(ov["probs"]) == 320


def test_extended_volume_profile_and_tree_method_contract() -> None:
    candles = generate_deterministic_benchmark_candles("BTCUSDT", "15m", 300)
    vp = compute_extended_volume_profile(candles, num_bins=24)
    assert vp["ok"] is True
    assert len(vp["bins"]) == 24
    assert vp["orderflow_mode"] == "taker_exact"
    assert vp["val_price"] <= vp["poc_price"] <= vp["vah_price"]
    assert sum(1 for b in vp["bins"] if b["is_poc"]) == 1
    assert vp["total_buy_notional"] > 0 and vp["total_sell_notional"] > 0

    tree = run_tree_feature_research(candles, forward_horizon=4, embargo_bars=6, n_splits=4)
    assert tree["ok"] is True
    c = tree["contract"]
    assert c["embargo_bars"] == 6
    assert c["no_shuffle"] is True
    assert c["no_random_split"] is True
    assert c["no_full_sample_standardization"] is True
    assert c["disclaimer"] == "Research outputs are not trading signals"
    assert len(tree["importances"]) == 17
    assert len(tree["pdp"]) == 3
    for fold in tree["folds"]:
        assert fold["embargo_bars"] == 6


def test_factor_lab_ast_security_compass_correlation_and_saved_runs(tmp_path: Path) -> None:
    candles = generate_deterministic_benchmark_candles("BTCUSDT", "15m", 320)
    fields = extract_microstructure_features(candles)["fields"]

    # 安全护栏：拒绝任意属性、导入或未授权函数调用
    for bad in (
        "__import__('os').system('echo hacked')",
        "close.__class__",
        "open('x.txt')",
        "unknown_op(close, 5)",
    ):
        with pytest.raises(ValueError):
            compile_and_eval_factor(bad, fields)

    res = evaluate_factor_expression(
        candles,
        "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        forward_horizon=4,
        rolling_window=36,
    )
    assert res["ok"] is True
    assert 0.0 <= res["compass"]["score"] <= 100.0
    assert len(res["compass"]["axes"]) == 6
    assert res["compass"]["verdict"] in {"strong", "moderate", "weak", "noise"}
    assert len(res["quantiles"]) == 5
    assert len(res["rolling_ic"]) > 10
    assert len(res["regime_ic"]) == 4

    # 相关性去冗余矩阵：同一因子与其线性缩放版必须被标为冗余对
    corr = compute_factor_correlation_matrix(
        candles,
        [
            {"name": "OFI_A", "formula": "ts_zscore(orderflow_imbalance, 20)"},
            {"name": "OFI_B", "formula": "ts_zscore(orderflow_imbalance, 20) * 2.0"},
            {"name": "ENTROPY", "formula": "-ts_zscore(np_entropy, 20)"},
        ],
        redundancy_threshold=0.70,
    )
    assert corr["ok"] is True
    assert corr["count"] == 3
    assert corr["matrix"][0][1] > 0.99
    assert len(corr["redundant_pairs"]) >= 1

    # Saved Runs 原子持久化 CRUD
    runs_file = tmp_path / "saved_runs.json"
    lock_file = tmp_path / "saved_runs.lock"
    saved = save_factor_run(
        {
            "formula": res["formula"],
            "symbol": "BTCUSDT",
            "interval": "15m",
            "compass_score": res["compass"]["score"],
            "verdict": res["compass"]["verdict"],
            "metrics": res["metrics"],
        },
        path=runs_file,
        lock_path=lock_file,
    )
    listed = list_saved_factor_runs(runs_file)
    assert len(listed) == 1 and listed[0]["run_id"] == saved["run_id"]
    assert delete_saved_factor_run(saved["run_id"], path=runs_file, lock_path=lock_file) is True
    assert list_saved_factor_runs(runs_file) == []


def test_two_stage_simulation_exposes_reality_gap() -> None:
    candles = generate_deterministic_benchmark_candles("BTCUSDT", "15m", 320)
    sim = run_two_stage_simulation(
        candles,
        formula="ts_zscore(ts_ema(orderflow_imbalance, 6), 20)",
        interval="15m",
        market="crypto",
    )
    assert sim["ok"] is True
    assert "FAST SCREEN ONLY" in sim["stage_a_fast"]["badge"]
    assert "HIGH-FIDELITY" in sim["stage_b_simulation"]["badge"]
    assert len(sim["reality_gap"]["waterfall"]) == 5
    assert len(sim["curves"]) > 20
    assert len(sim["stage_b_simulation"]["regime_breakdown"]) == 4
    # 计入摩擦成本后至少有手续费与滑点损耗
    wf = {w["key"]: w["drag_pct"] for w in sim["reality_gap"]["waterfall"]}
    assert wf["fees"] <= 0.0
    assert wf["impact"] <= 0.0


def test_dashboard_research_os_http_endpoints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 离线确定性：不访问外部交易所网络
    monkeypatch.setattr(
        "quant_system.research_os.service.fetch_market_klines",
        lambda **kwargs: {"ok": False, "candles": []},
    )
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.bin",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"

        def _get(path: str) -> tuple[int, dict]:
            with urllib.request.urlopen(f"{base}{path}", timeout=10) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        def _post(path: str, payload: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Origin": base,
                    "X-PrismQuant-Token": srv.csrf_token,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=15) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as err:
                return err.code, json.loads(err.read().decode("utf-8"))

        st, ov = _get("/api/research/overview")
        assert st == 200 and ov["ok"] is True
        assert ov["disclaimer"] == "Research outputs are not trading signals"
        assert len(ov["preset_factors"]) >= 6

        st, feat = _post("/api/research/features", {"market": "crypto", "symbol": "BTCUSDT", "interval": "15m", "limit": 240})
        assert st == 200 and feat["ok"] is True
        assert feat["data_meta"]["is_synthetic_fallback"] is True

        st, fac = _post(
            "/api/research/factor/evaluate",
            {"market": "crypto", "symbol": "BTCUSDT", "interval": "15m", "limit": 240, "formula": "ts_zscore(s_log1p(trade_count), 20)"},
        )
        assert st == 200 and fac["ok"] is True
        assert fac["compass"]["score"] >= 0

        st, saved = _post(
            "/api/research/factor/save",
            {
                "name": "TradeCountZ",
                "formula": fac["formula"],
                "symbol": "BTCUSDT",
                "interval": "15m",
                "compass_score": fac["compass"]["score"],
                "verdict": fac["compass"]["verdict"],
                "metrics": fac["metrics"],
            },
        )
        assert st == 200 and saved["ok"] is True
        run_id = saved["entry"]["run_id"]

        st, corr = _post(
            "/api/research/factor/correlation",
            {
                "market": "crypto",
                "symbol": "BTCUSDT",
                "interval": "15m",
                "limit": 240,
                "formulas": ["ts_zscore(s_log1p(trade_count), 20)", "-ts_zscore(np_entropy, 20)"],
            },
        )
        assert st == 200 and corr["ok"] is True and corr["count"] == 2

        st, reg = _post("/api/research/regime", {"market": "crypto", "symbol": "BTCUSDT", "interval": "15m", "limit": 240})
        assert st == 200 and reg["ok"] is True and len(reg["segments"]) >= 2

        st, sim = _post(
            "/api/research/simulate",
            {"market": "crypto", "symbol": "BTCUSDT", "interval": "15m", "limit": 240, "formula": "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)"},
        )
        assert st == 200 and sim["ok"] is True and len(sim["curves"]) > 10

        st, deleted = _post("/api/research/factor/delete", {"run_id": run_id})
        assert st == 200 and deleted["ok"] is True and deleted["deleted"] is True

        # 确认静态资源 /static/research_os.js 可正常提供
        with urllib.request.urlopen(f"{base}/static/research_os.js", timeout=5) as js_resp:
            assert js_resp.status == 200
            assert b"initResearchOs" in js_resp.read()
    finally:
        srv.shutdown()
        srv.server_close()
