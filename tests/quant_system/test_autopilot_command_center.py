"""全自动调度中心（Autopilot Command Center）核心域隔离与 HTTP/CLI 回归测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.__main__ import main as cli_main
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server


def test_autopilot_registers_all_core_jobs_and_domain_isolation(tmp_path: Path) -> None:
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    st = orch.get_status()
    assert st["ok"] is True
    assert st["job_count"] == 27
    assert st["enabled_count"] == 27
    assert st["global_paused"] is False

    ids = {j["id"] for j in st["jobs"]}
    expected_tradfi = {
        "tradfi_chart_history",
        "tradfi_risk_radar",
        "tradfi_dynamic_universe",
        "tradfi_opra_options_sync",
        "tradfi_h19_watchlist",
        "tradfi_shadow_perp_l2_probe",
        "tradfi_macro_sec_pit_sync",
        "sec_structured_events_sync",
    }
    expected_crypto = {
        "crypto_omni_autopilot",
        "crypto_lev_audit",
        "crypto_pit_snapshot",
        "crypto_paper_drift_audit",
        "crypto_carry_shadow",
    }
    expected_pred = {
        "prism_make_ws_sync",
        "prism_make_quotes_and_arb",
        "prism_make_causal_backtest",
        "pred_arb_radar",
        "pred_deribit_surface",
        "pred_slow_lp_maker",
        "pred_tail_carry",
        "pred_calibration_lab",
        "pred_clob_preview",
    }
    expected_research = {
        "research_os_central_cycle",
        "research_os_shadow_paper",
        "research_os_warehouse_maintain",
        "dual_domain_paper_drift_daily",
        "execution_alpha_shadow_bench",
    }
    assert ids == (expected_tradfi | expected_crypto | expected_pred | expected_research)

    st_tf = orch.get_status(domain="tradfi")
    assert st_tf["domain"] == "tradfi"
    assert st_tf["job_count"] == 8
    assert {j["id"] for j in st_tf["jobs"]} == expected_tradfi
    assert all(j["domain"] == "tradfi" for j in st_tf["jobs"])

    st_cr = orch.get_status(domain="crypto")
    assert st_cr["job_count"] == 5
    assert {j["id"] for j in st_cr["jobs"]} == expected_crypto

    st_pr = orch.get_status(domain="prediction")
    assert st_pr["job_count"] == 9
    assert {j["id"] for j in st_pr["jobs"]} == expected_pred
    assert orch._jobs["execution_alpha_shadow_bench"].domain == "research"

    # 分区独立暂停/恢复：暂停美股绝不影响加密与预测市场
    pd = orch.pause_domain("tradfi")
    assert pd["ok"] is True and pd["domain_paused"] is True
    assert orch.get_status(domain="tradfi")["domain_paused"] is True
    assert orch.get_status(domain="crypto")["domain_paused"] is False
    assert orch.get_status(domain="prediction")["domain_paused"] is False

    # 单任务暂停 / 恢复
    p_res = orch.pause_job("tradfi_risk_radar")
    assert p_res["ok"] is True and p_res["enabled"] is False
    assert orch.get_status(domain="tradfi")["enabled_count"] == 7

    r_res = orch.resume_job("tradfi_risk_radar")
    assert r_res["ok"] is True and r_res["enabled"] is True
    assert orch.get_status(domain="tradfi")["enabled_count"] == 8

    # 全局暂停 / 恢复
    assert orch.pause_all()["global_paused"] is True
    assert orch.get_status()["global_paused"] is True
    assert orch.resume_all()["global_paused"] is False

    # 模拟进程重启持久化保留分区暂停态
    orch_reloaded = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    st_reloaded = orch_reloaded.get_status()
    assert st_reloaded["domain_paused_map"]["tradfi"] is True
    assert st_reloaded["domain_paused_map"]["crypto"] is False
    assert orch_reloaded.resume_domain("tradfi")["domain_paused"] is False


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
        assert center["job_count"] == 27
        assert "dual_ws" in center
        assert {"tradfi", "crypto", "prediction"}.issubset(set((center.get("domains") or {}).keys()))

        # 按域分区查询
        with urllib.request.urlopen(f"{base}/api/autopilot/center?domain=tradfi", timeout=5) as resp:
            tf_center = json.loads(resp.read().decode("utf-8"))
        assert tf_center["ok"] is True
        assert tf_center["domain"] == "tradfi"
        assert tf_center["job_count"] == 8
        assert all(j["domain"] == "tradfi" for j in tf_center["jobs"])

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
        assert res["center"]["domain"] == "tradfi" and res["center"]["job_count"] == 8

        code, res = _post({"action": "resume_domain", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["domain_paused"] is False

        code, res = _post({"action": "run_domain_now", "domain": "crypto"})
        assert code == 200 and res["ok"] is True and res["queued_count"] == 5

        code, res = _post({"action": "pause_job", "job_id": "tradfi_risk_radar", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["enabled"] is False

        code, res = _post({"action": "resume_job", "job_id": "tradfi_risk_radar", "domain": "tradfi"})
        assert code == 200 and res["ok"] is True and res["enabled"] is True

        with urllib.request.urlopen(f"{base}/api/research/overview", timeout=15) as resp:
            ro_ov = json.loads(resp.read().decode("utf-8"))
        assert ro_ov["ok"] is True

        code, res = _post({"action": "run_now"})
        assert code == 400 and res["ok"] is False
    finally:
        srv.shutdown()
        srv.server_close()

    rc = cli_main(["autopilot", "--json"])
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["ok"] is True
    assert out["job_count"] == 27
