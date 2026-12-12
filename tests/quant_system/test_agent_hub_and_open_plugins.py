"""开放式开发者插件目录包（plugins/）、动态 MCP 工具与看板 Agent Hub API 端到端回归测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.agent_bridge.mcp_server import PrismQuantMCPServer
from quant_system.dashboard.server import create_server
from quant_system.harness import discover_and_load_plugins, scaffold_plugin
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_workspace_example_plugins_autodiscovery_and_dynamic_mcp_tool(tmp_path: Path):
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(), cfg_path)

    reg = discover_and_load_plugins()
    plugins = {p["plugin_id"]: p for p in reg.list_plugins()}
    assert "community.volatility_guard" in plugins
    assert "community.agent_market_brief" in plugins
    assert plugins["community.volatility_guard"]["source"] == "workspace_plugins"
    assert plugins["community.agent_market_brief"]["source"] == "workspace_plugins"

    # 风控示例插件实际参与风控钩子缩仓
    dec = reg.evaluate_risk_hooks({"symbol": "NVDA", "annualized_vol": 0.80, "reduce_only": False})
    assert dec["allowed"] is True
    assert dec["size_scale"] <= 0.35

    # 动态 MCP 工具自动出现在 tools/list 并可被本地 Agent 调用
    srv = PrismQuantMCPServer(allow_paper_write=False, config_path=cfg_path)
    list_resp = srv.handle_request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    assert list_resp is not None
    tool_names = [t["name"] for t in list_resp["result"]["tools"]]
    assert "plugin_market_pulse_brief" in tool_names

    call_resp = srv.handle_request({
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": "plugin_market_pulse_brief", "arguments": {"focus_symbol": "NVDA"}},
    })
    assert call_resp is not None
    assert call_resp["result"]["isError"] is False
    payload = json.loads(call_resp["result"]["content"][0]["text"])
    assert payload["ok"] is True
    assert payload["focus_symbol"] == "NVDA"
    assert payload["plugin_id"] == "community.agent_market_brief"


def test_scaffold_package_mode_hot_loads_custom_agent_tool(tmp_path: Path):
    out_py = scaffold_plugin(
        "alpha_radar_demo",
        kind="agent_channel",
        target_dir=tmp_path,
        package_mode=True,
        author="tester",
        description="Demo agent channel package",
    )
    assert out_py.name == "plugin.py"
    assert (out_py.parent / "plugin.json").exists()
    assert (out_py.parent / "README.md").exists()

    reg = discover_and_load_plugins(workspace_plugins_dir=tmp_path, local_plugins_dir=tmp_path / "empty_local")
    assert reg.get("user.alpha_radar_demo") is not None
    tools = reg.collect_mcp_tools()
    t = next((x for x in tools if x["name"] == "plugin_alpha_radar_demo_inspect"), None)
    assert t is not None
    res = t["handler"]({"symbol": "MSFT"})
    assert res["ok"] is True and res["symbol"] == "MSFT"


def test_dashboard_agent_hub_endpoints_end_to_end(tmp_path: Path):
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(), cfg_path)
    server = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_path,
        enable_background_feeds=False,
    )
    port = server.server_port
    th = threading.Thread(target=server.serve_forever, daemon=True)
    th.start()

    def _get(path: str) -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
            return json.loads(r.read().decode("utf-8"))

    def _post(path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-PrismQuant-Token": server.csrf_token,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        ov = _get("/api/agent-hub/overview")
        assert ov["ok"] is True
        assert len(ov["clients"]) == 13
        c_by_id = {c["id"]: c for c in ov["clients"]}
        for new_cid in ("openclaw", "hermes", "workbuddy", "qoder", "kimi-code", "zcode"):
            assert new_cid in c_by_id
            assert c_by_id[new_cid]["config_path_hint"]
        assert c_by_id["zcode"]["label"] == "ZCode"
        assert c_by_id["openclaw"]["label"] == "OpenClaw"
        assert c_by_id["hermes"]["label"] == "Hermes"
        assert ov["plugin_summary"]["external"] >= 2
        assert any(t["name"] == "plugin_market_pulse_brief" for t in ov["tools"])

        # 看板试跑外部插件 Tier-0 工具
        st, out = _post("/api/agent-hub/invoke-tool", {"tool": "plugin_market_pulse_brief", "arguments": {"focus_symbol": "SPY"}})
        assert st == 200 and out["ok"] is True
        assert out["result"]["focus_symbol"] == "SPY"

        # 看板试跑台严禁调用 Tier-1 写工具
        st_deny, out_deny = _post("/api/agent-hub/invoke-tool", {"tool": "pq_update_param_override", "arguments": {}})
        assert st_deny == 403 and out_deny["code"] == "WORKBENCH_READONLY_ONLY"

        # 热停用再热启用外部插件
        st_off, off_res = _post("/api/harness/plugins/toggle", {"plugin_id": "community.volatility_guard", "enabled": False})
        assert st_off == 200 and off_res["enabled"] is False
        st_on, on_res = _post("/api/harness/plugins/toggle", {"plugin_id": "community.volatility_guard", "enabled": True})
        assert st_on == 200 and on_res["enabled"] is True

        # 热重载扫描
        st_scan, scan_res = _post("/api/harness/plugins/rescan", {})
        assert st_scan == 200 and scan_res["ok"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_cloud_executor_dashboard_signed_control_and_ssrf_guard(tmp_path: Path):
    """端到端验证云端执行节点配置、SSRF 拦截、一键 256-bit 加密密钥生成与 HMAC 签名 ping/push/kill。"""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from quant_system.cloud import ALL_BENCH_VENUES, SignedControlChannel, validate_cloud_endpoint_url

    assert {"binance", "bybit", "okx", "schwab", "polymarket"}.issubset(set(ALL_BENCH_VENUES))
    assert validate_cloud_endpoint_url("http://169.254.169.254/latest/meta-data")[0] is False
    assert validate_cloud_endpoint_url("http://8.8.8.8:8770")[0] is False
    assert validate_cloud_endpoint_url("http://127.0.0.1:18770")[0] is True
    assert validate_cloud_endpoint_url("https://tokyo-exec.ts.net")[0] is True

    # 1. 启动本地 mock 云端执行节点，真实校验 HMAC-SHA256 签名与防重放
    received_cmds: list[dict] = []
    verifier_holder: dict[str, SignedControlChannel | None] = {"chan": None}

    class _MockCloudHandler(BaseHTTPRequestHandler):
        def log_message(self, _fmt, *_args):
            return None

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n).decode("utf-8"))
            chan = verifier_holder["chan"]
            ok, reason = chan.verify(body) if chan else (False, "no_secret")
            received_cmds.append({"ok": ok, "reason": reason, "command": body.get("command")})
            code = 200 if ok else 403
            resp = json.dumps({"ok": ok, "reason": reason, "echo": body.get("command")}).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    cloud_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockCloudHandler)
    cloud_port = cloud_srv.server_port
    threading.Thread(target=cloud_srv.serve_forever, daemon=True).start()

    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    save_runtime_config(UserRuntimeConfig(), cfg_path)
    dash = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        enable_background_feeds=False,
    )
    dport = dash.server_port
    threading.Thread(target=dash.serve_forever, daemon=True).start()

    def _post(path: str, payload: dict) -> tuple[int, dict]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{dport}{path}",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{dport}",
                "X-PrismQuant-Token": dash.csrf_token,
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status, json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        # SSRF 地址必须返回 400
        st_bad, _ = _post("/api/cloud/config", {"enabled": True, "url": "http://169.254.169.254", "region": "aws-tokyo"})
        assert st_bad == 400

        # 保存节点并一键生成 256-bit 加密共享密钥
        st_cfg, cfg_res = _post(
            "/api/cloud/config",
            {
                "enabled": True,
                "url": f"http://127.0.0.1:{cloud_port}",
                "region": "aws-tokyo",
                "generate_secret": True,
            },
        )
        assert st_cfg == 200 and cfg_res["ok"] is True
        gen_secret = cfg_res["generated_secret_once"]
        assert len(gen_secret) == 64
        assert "docker compose" in cfg_res["deploy_snippet"]
        # 严禁明文密钥落盘 user_config.json
        assert gen_secret not in cfg_path.read_text(encoding="utf-8")
        assert cfg_res["settings"]["cloud_executor"]["secret_status"]["configured"] is True

        verifier_holder["chan"] = SignedControlChannel(gen_secret)

        # 依次验证 HMAC 签名 ping / push-config / remote-kill
        for act in ("ping", "push-config", "remote-kill"):
            st_c, out_c = _post(f"/api/cloud/{act}", {})
            assert st_c == 200 and out_c["ok"] is True
            assert out_c["response"]["ok"] is True
        assert [c["command"] for c in received_cmds] == ["ping", "push_config", "remote_kill"]
        assert all(c["ok"] for c in received_cmds)
    finally:
        dash.shutdown()
        dash.server_close()
        cloud_srv.shutdown()
        cloud_srv.server_close()

