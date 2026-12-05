"""全自动调度中心（Autopilot Command Center）与双引擎 7×24 全自动化专项单测。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.__main__ import main as cli_main
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server
from quant_system.prism_mind.memory import EpisodicReflectionMemory


def test_autopilot_registers_all_22_jobs_and_domain_isolation(tmp_path: Path) -> None:
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    st = orch.get_status()
    assert st["ok"] is True
    assert st["job_count"] == 31
    assert st["enabled_count"] == 31
    assert st["global_paused"] is False
    assert st["mind_auto_llm"] is False

    ids = {j["id"] for j in st["jobs"]}
    expected_tradfi = {
        "tradfi_risk_radar",
        "tradfi_dynamic_universe",
        "tradfi_h19_watchlist",
        "tradfi_lab_stress",
        "tradfi_lab_gex",
        "tradfi_lab_debate",
        "tradfi_lab_rmt",
        "tradfi_lab_overfit",
        "tradfi_lab_prismflow",
        "tradfi_lab_hypotheses",
        "tradfi_manifold_evolve",
        "tradfi_narrative_detective",
    }
    expected_crypto = {
        "crypto_omni_autopilot",
        "crypto_pulse_arb",
        "crypto_lev_audit",
        "crypto_narrative_detective",
    }
    expected_pred = {
        "prism_make_ws_sync",
        "prism_make_quotes_and_arb",
        "prism_make_causal_backtest",
        "prism_mind_auto_debate",
        "prism_mind_critic_and_forge",
        "prism_mind_hypothesis_evolution",
        "pred_arb_radar",
        "pred_deribit_surface",
        "pred_slow_lp_maker",
        "pred_calibration_lab",
        "pred_clob_preview",
        "pred_superforecaster_arena",
        "research_os_central_cycle",
        "research_os_shadow_paper",
        "research_os_warehouse_maintain",
    }
    assert ids == (expected_tradfi | expected_crypto | expected_pred)

    # 严格按域分区过滤：美股区只含 12 项美股核心+实验室作业，零加密/预测混入
    st_tf = orch.get_status(domain="tradfi")
    assert st_tf["domain"] == "tradfi"
    assert st_tf["job_count"] == 12
    assert {j["id"] for j in st_tf["jobs"]} == expected_tradfi
    assert all(j["domain"] == "tradfi" for j in st_tf["jobs"])

    st_cr = orch.get_status(domain="crypto")
    assert st_cr["job_count"] == 4
    assert {j["id"] for j in st_cr["jobs"]} == expected_crypto

    st_pr = orch.get_status(domain="prediction")
    assert st_pr["job_count"] == 15
    assert {j["id"] for j in st_pr["jobs"]} == expected_pred

    # 分区独立暂停/恢复：暂停美股绝不影响加密与预测市场
    pd = orch.pause_domain("tradfi")
    assert pd["ok"] is True and pd["domain_paused"] is True
    assert orch.get_status(domain="tradfi")["domain_paused"] is True
    assert orch.get_status(domain="crypto")["domain_paused"] is False
    assert orch.get_status(domain="prediction")["domain_paused"] is False

    # 单任务暂停 / 恢复
    p_res = orch.pause_job("tradfi_lab_stress")
    assert p_res["ok"] is True and p_res["enabled"] is False
    assert orch.get_status(domain="tradfi")["enabled_count"] == 11

    r_res = orch.resume_job("tradfi_lab_stress")
    assert r_res["ok"] is True and r_res["enabled"] is True
    assert orch.get_status(domain="tradfi")["enabled_count"] == 12

    # 全局暂停 / 恢复 与两个大模型开关的持久化落盘及清晰中文通知摘要
    assert orch.pause_all()["global_paused"] is True
    assert orch.get_status()["global_paused"] is True
    assert orch.resume_all()["global_paused"] is False

    llm_on = orch.set_mind_auto_llm(True)
    assert llm_on["mind_auto_llm"] is True
    assert "已更改为" in llm_on["summary"] and "set_mind_auto_llm" not in llm_on["summary"]

    deb_on = orch.set_mind_debate_llm(True)
    assert deb_on["mind_debate_use_llm"] is True
    assert "已更改为" in deb_on["summary"]

    # 模拟进程重启：重新实例化同一路径的 AutopilotOrchestrator，验证两大模型勾选与分区暂停态 100% 持久保留
    orch_reloaded = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    st_reloaded = orch_reloaded.get_status()
    assert st_reloaded["mind_auto_llm"] is True
    assert st_reloaded["mind_debate_use_llm"] is True
    assert st_reloaded["domain_paused_map"]["tradfi"] is True
    assert st_reloaded["domain_paused_map"]["crypto"] is False

    assert orch_reloaded.resume_domain("tradfi")["domain_paused"] is False
    assert orch_reloaded.set_mind_auto_llm(False)["mind_auto_llm"] is False
    assert orch_reloaded.set_mind_debate_llm(False)["mind_debate_use_llm"] is False
    assert len(orch.get_status()["recent_events"]) >= 5


def test_critic_loop_auto_ingests_causal_memory_dedup_and_forges(tmp_path: Path) -> None:
    ledger_path = tmp_path / "pred_ledger.json"
    mem_path = tmp_path / "critic_memory.jsonl"
    ledger_path.write_text(
        json.dumps(
            {
                "settled": [
                    {
                        "market_id": "mkt-btc-001",
                        "underlying_symbol": "BTCUSDT",
                        "question": "BTC 5m Up or Down",
                        "side": "YES",
                        "opened_utc": "2026-12-01T10:00:00+00:00",
                        "settled_utc": "2026-12-01T10:05:00+00:00",
                        "brier_available_utc": "2026-12-01T10:05:00+00:00",
                        "calibrated_prob_side": 0.68,
                        "mid_market_prob_side": 0.55,
                        "expiry_outcome_won": True,
                    },
                    {
                        "market_id": "mkt-eth-002",
                        "underlying_symbol": "ETHUSDT",
                        "question": "ETH 5m Up or Down",
                        "side": "NO",
                        "opened_utc": "2026-12-01T12:00:00+00:00",
                        "settled_utc": "2026-12-01T12:05:00+00:00",
                        "brier_available_utc": "2026-12-01T12:05:00+00:00",
                        "calibrated_prob_side": 0.60,
                        "mid_market_prob_side": 0.52,
                        "expiry_outcome_won": False,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_ledger_path=ledger_path,
        memory_path=mem_path,
    )
    res1 = orch.run_job_now("prism_mind_critic_and_forge")
    assert res1["ok"] is True
    payload1 = orch.get_cached_payload("prism_mind_critic_and_forge")
    assert payload1 is not None
    assert payload1["critic_added"] == 2
    assert payload1["forge_audit"]["prefix_invariance"]["passed"] is True

    # 再次运行严禁重复写入同一结算合约
    res2 = orch.run_job_now("prism_mind_critic_and_forge")
    assert res2["ok"] is True
    payload2 = orch.get_cached_payload("prism_mind_critic_and_forge")
    assert payload2["critic_added"] == 0
    assert payload2["memory_summary"]["total_records"] == 2

    # 严格因果检验：在 11:00 UTC 查询只能看见 10:05 结算的 BTC，绝不能泄漏 12:05 结算的 ETH
    mem = EpisodicReflectionMemory(path=mem_path)
    visible_11 = mem.query(
        subject="BTC ETH 5m",
        domain="prediction",
        as_of_utc="2026-12-01T11:00:00+00:00",
        limit=10,
    )
    assert len(visible_11) == 1
    assert "mkt-btc-001" in visible_11[0].record_id


def test_prism_mind_auto_debate_selects_top_candidates_zero_hallucination(tmp_path: Path) -> None:
    scan_path = tmp_path / "pred_scan.json"
    scan_path.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "market_id": "m1",
                        "question_zh": "BTC 5分钟高于开盘？",
                        "market_prob_yes": 0.52,
                        "calibrated_prob_yes": 0.64,
                        "net_edge_pct": 9.5,
                    },
                    {
                        "market_id": "m2",
                        "question_zh": "ETH 5分钟高于开盘？",
                        "market_prob_yes": 0.48,
                        "calibrated_prob_yes": 0.51,
                        "net_edge_pct": 1.2,
                    },
                ]
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=scan_path,
        memory_path=tmp_path / "mem.jsonl",
    )
    res = orch.run_job_now("prism_mind_auto_debate")
    assert res["ok"] is True
    payload = orch.get_cached_payload("prism_mind_auto_debate")
    assert payload is not None
    assert len(payload["verdicts"]) == 2
    assert payload["latest"]["market_id"] == "m1"
    for v in payload["verdicts"]:
        assert v["hallucination_rate"] == 0.0


def test_autopilot_http_routes_and_cli_json(tmp_path: Path, capsys) -> None:
    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=tmp_path / "rt.json",
        secrets_path=tmp_path / "secrets.json",
        enable_background_feeds=False,
    )
    port = srv.server_port
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/autopilot/center", timeout=5) as resp:
            center = json.loads(resp.read().decode("utf-8"))
        assert center["ok"] is True
        assert center["job_count"] == 31
        assert "dual_ws" in center
        assert set((center.get("domains") or {}).keys()) == {"tradfi", "crypto", "prediction"}

        # 按域分区查询：美股区严格只返回 12 项美股核心+实验室作业
        with urllib.request.urlopen(f"{base}/api/autopilot/center?domain=tradfi", timeout=5) as resp:
            tf_center = json.loads(resp.read().decode("utf-8"))
        assert tf_center["ok"] is True
        assert tf_center["domain"] == "tradfi"
        assert tf_center["job_count"] == 12
        assert all(j["domain"] == "tradfi" for j in tf_center["jobs"])

        with urllib.request.urlopen(f"{base}/api/prism-mind/status", timeout=5) as resp:
            mind_st = json.loads(resp.read().decode("utf-8"))
        assert mind_st["ok"] is True
        assert "auto_debates" in mind_st
        assert "memory" in mind_st

        # POST /api/autopilot/control 分区与单任务暂停/恢复、手跑美股实验室并校验 /api/lab/overview 缓存直推
        def _post(body: dict) -> tuple[int, dict]:
            req = urllib.request.Request(
                f"{base}/api/autopilot/control",
                data=json.dumps(body).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Origin": base,
                    "X-PrismQuant-Token": srv.csrf_token,
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as r:
                    return r.status, json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                return e.code, json.loads(e.read().decode("utf-8"))

        code, res = _post({"action": "pause_domain", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["domain_paused"] is True
        assert res["center"]["domain"] == "tradfi" and res["center"]["job_count"] == 12

        code, res = _post({"action": "resume_domain", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["domain_paused"] is False

        code, res = _post({"action": "run_domain_now", "domain": "crypto"})
        assert code == 200 and res["ok"] is True and res["queued_count"] == 4

        code, res = _post({"action": "pause_job", "job_id": "tradfi_lab_stress", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["enabled"] is False

        code, res = _post({"action": "resume_job", "job_id": "tradfi_lab_stress", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["enabled"] is True

        # 手动跑黑天鹅沙盒 + PrismFlow 因子进化，确认 /api/lab/overview 直接返回最新缓存载荷
        code, res = _post({"action": "run_now", "job_id": "tradfi_lab_stress", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True
        code, res = _post({"action": "run_now", "job_id": "tradfi_lab_prismflow", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True

        with urllib.request.urlopen(f"{base}/api/lab/overview", timeout=15) as resp:
            lab_ov = json.loads(resp.read().decode("utf-8"))
        assert lab_ov["ok"] is True
        assert isinstance(lab_ov.get("pf_eval"), dict) and lab_ov["pf_eval"].get("ok") is True
        assert isinstance(lab_ov.get("pf_evolve"), dict) and lab_ov["pf_evolve"].get("ok") is True
        assert lab_ov["autopilot_tradfi"]["domain"] == "tradfi"
        assert lab_ov["autopilot_tradfi"]["job_count"] == 12

        code, res = _post({"action": "run_now"})
        assert code == 400 and res["ok"] is False
    finally:
        srv.shutdown()
        srv.server_close()

    rc = cli_main(["autopilot", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["job_count"] == 31
