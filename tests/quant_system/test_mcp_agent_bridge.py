"""Phase C 回归测试：标准 JSON-RPC 2.0 MCP Server + 三级权限红线 + 审计链 + 7 大 Agent 配置导出。"""

from __future__ import annotations

import io
import json
from pathlib import Path

from quant_system.agent_bridge import (
    SUPPORTED_CLIENTS,
    PrismQuantMCPServer,
    export_agent_configs,
)
from quant_system.security.audit_chain import TamperEvidentAuditChain


def _call_tool(srv: PrismQuantMCPServer, name: str, arguments: dict | None = None) -> dict:
    resp = srv.handle_request({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments or {}},
    })
    assert resp is not None and "result" in resp
    txt = resp["result"]["content"][0]["text"]
    return json.loads(txt)


def test_mcp_stdio_roundtrip_tiers_audit_chain_and_human_in_the_loop(tmp_path: Path) -> None:
    cfg_p = tmp_path / "user_config.json"
    kill_p = tmp_path / "KILL_SWITCH"
    prop_p = tmp_path / "proposals.json"
    audit = TamperEvidentAuditChain(path=tmp_path / "mcp_audit.jsonl")

    # 1) Tier 0 只读模式：STDIO JSON-RPC 端到端管道
    srv_ro = PrismQuantMCPServer(
        allow_paper_write=False,
        actor="agent:claude-code",
        config_path=cfg_p,
        kill_switch_path=kill_p,
        proposals_path=prop_p,
        audit_chain=audit,
    )
    req_stream = io.StringIO(
        "\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "resources/list", "params": {}}),
        ]) + "\n"
    )
    out_stream = io.StringIO()
    assert srv_ro.serve_stdio(stdin=req_stream, stdout=out_stream) == 0
    lines = [json.loads(x) for x in out_stream.getvalue().strip().splitlines()]
    assert len(lines) == 3  # notification produces no response
    assert lines[0]["result"]["serverInfo"]["name"] == "prismquant-mcp"
    assert len(lines[1]["result"]["tools"]) >= 10
    assert len(lines[2]["result"]["resources"]) >= 2

    # 2) Tier 0 查 0/35 科学证伪档案与硬件遥测
    ledger_res = _call_tool(srv_ro, "pq_query_falsification_ledger", {"hypothesis_id": "H19"})
    assert ledger_res["ok"] is True
    assert ledger_res["summary"]["passed_all_6_gates"] == 0
    assert ledger_res["matched_count"] == 1
    assert ledger_res["hypotheses"][0]["id"] == "H19"

    hw_res = _call_tool(srv_ro, "pq_hardware_telemetry")
    assert hw_res["ok"] is True
    assert hw_res["hardware"]["allowed_cpu_threads"] >= 1

    # 3) 只读模式下尝试 Tier 1 调参必须被拒绝
    denied = _call_tool(srv_ro, "pq_update_param_override", {"key": "half_risk_r", "value": 1.3})
    assert denied["ok"] is False and denied["error"] == "PERMISSION_DENIED_TIER1"

    # 4) 开启 --allow-paper-write 后允许热调参数
    srv_rw = PrismQuantMCPServer(
        allow_paper_write=True,
        actor="agent:opencode",
        config_path=cfg_p,
        kill_switch_path=kill_p,
        proposals_path=prop_p,
        audit_chain=audit,
    )
    upd = _call_tool(srv_rw, "pq_update_param_override", {"key": "half_risk_r", "value": 1.4})
    assert upd["ok"] is True and upd["effective_value"] == 1.4

    # 5) Tier 2 实盘提案只入队列待人工审批，绝不直接执行
    prop_res = _call_tool(
        srv_rw,
        "pq_propose_live_action",
        {
            "venue": "binance",
            "symbol": "BTCUSDT",
            "side": "LONG",
            "notional_usd": 100.0,
            "stop_price": 50000.0,
            "rationale": "Multi-TF squeeze breakout",
        },
    )
    assert prop_res["ok"] is True
    assert prop_res["executed"] is False
    assert prop_res["requires_human_approval"] is True
    pid = prop_res["proposal"]["proposal_id"]
    listed = _call_tool(srv_rw, "pq_list_proposals", {"status": "PENDING_HUMAN_APPROVAL"})
    assert any(p["proposal_id"] == pid for p in listed["proposals"])

    # 6) Tier 2 紧急 KILL 刹车可用，且无任何 Agent 解除急停工具
    tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
    assert "pq_resume_kill" not in tool_names
    kill_res = _call_tool(srv_rw, "pq_emergency_kill", {"reason": "spread anomaly detected"})
    assert kill_res["ok"] is True and kill_p.exists()

    # 7) 审计链必须完好通过 HMAC 校验
    verify = audit.verify_chain()
    assert verify["valid"] is True
    assert int(verify["entries_checked"]) >= 6


def test_export_agent_configs_supports_all_11_major_clients(tmp_path: Path) -> None:
    res = export_agent_configs(client="all", output_dir=tmp_path, allow_paper_write=True)
    assert res["ok"] is True
    assert len(SUPPORTED_CLIENTS) == 13
    assert set(res["clients"]) == set(SUPPORTED_CLIENTS)
    assert (tmp_path / "SKILL.md").exists()
    assert (tmp_path / "codex.mcp.toml").exists()
    for name in (
        "claude_code.mcp.json",
        "cursor.mcp.json",
        "opencode.mcp.json",
        "antigravity.mcp.json",
        "pi.mcp.json",
        "deepseek_harness.mcp.json",
        "openclaw.mcp.json",
        "hermes.mcp.json",
        "workbuddy.mcp.json",
        "qoder.mcp.json",
        "kimi_code.mcp.json",
        "zcode.mcp.json",
    ):
        parsed = json.loads((tmp_path / name).read_text(encoding="utf-8"))
        assert isinstance(parsed, dict)
    wb = json.loads((tmp_path / "workbuddy.mcp.json").read_text(encoding="utf-8"))
    assert wb["mcpServers"]["prismquant"]["type"] == "stdio"
    assert "--allow-paper-write" in wb["mcpServers"]["prismquant"]["args"]
    for extra in ("qoder.mcp.json", "kimi_code.mcp.json"):
        cfg = json.loads((tmp_path / extra).read_text(encoding="utf-8"))
        assert "prismquant" in cfg["mcpServers"]
        assert "--allow-paper-write" in cfg["mcpServers"]["prismquant"]["args"]
    zc = json.loads((tmp_path / "zcode.mcp.json").read_text(encoding="utf-8"))
    assert zc["mcp"]["servers"]["prismquant"]["type"] == "stdio"
    assert "--allow-paper-write" in zc["mcp"]["servers"]["prismquant"]["args"]
