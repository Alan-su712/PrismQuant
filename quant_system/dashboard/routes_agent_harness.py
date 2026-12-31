"""本地 AI Agent 人机共驾台 & Everything-is-a-Plugin Harness 看板后端路由。"""

from __future__ import annotations

import json
import secrets
import shutil
import sys
from pathlib import Path
from typing import Any

from quant_system.agent_bridge.mcp_server import PrismQuantMCPServer
from quant_system.agent_bridge.proposal_queue import ProposalQueue
from quant_system.agent_bridge.skill_exporter import (
    SUPPORTED_CLIENTS,
    build_client_config,
    export_agent_configs,
)
from quant_system.cloud import (
    ALL_BENCH_VENUES,
    benchmark_venue_latency,
    send_signed_command,
    validate_cloud_endpoint_url,
)
from quant_system.compute import HardwareBudgetGovernor, run_compute_benchmark
from quant_system.harness import (
    PluginKind,
    default_workspace_plugins_dir,
    discover_and_load_plugins,
    scaffold_plugin,
)
from quant_system.paths import LOGS_DIR
from quant_system.runtime_config import load_runtime_config, resolve_param_group, save_runtime_config
from quant_system.secrets_store import get_secret, set_secret
from quant_system.security.audit_chain import TamperEvidentAuditChain
from quant_system.settings_service import build_settings_snapshot

AGENT_HARNESS_POST_PATHS: frozenset[str] = frozenset({
    "/api/agent-hub/export-skill",
    "/api/agent-hub/invoke-tool",
    "/api/agent-hub/proposals/decide",
    "/api/harness/plugins/toggle",
    "/api/harness/plugins/rescan",
    "/api/harness/plugins/scaffold",
    "/api/compute/benchmark",
    "/api/cloud/net-bench",
    "/api/cloud/config",
    "/api/cloud/ping",
    "/api/cloud/push-config",
    "/api/cloud/remote-kill",
})

_CLIENT_METADATA: dict[str, dict[str, Any]] = {
    "antigravity": {
        "label": "Antigravity",
        "binaries": ("agy", "antigravity"),
        "home_dirs": (".gemini/antigravity",),
        "badge": "Google DeepMind",
        "config_path_hint": "~/.gemini/antigravity/mcp_config.json",
    },
    "claude-code": {
        "label": "Claude Code",
        "binaries": ("claude",),
        "home_dirs": (".claude",),
        "badge": "Anthropic CLI",
        "config_path_hint": "~/.claude.json · .mcp.json",
    },
    "cursor": {
        "label": "Cursor",
        "binaries": ("cursor",),
        "home_dirs": (".cursor",),
        "badge": "AI IDE",
        "config_path_hint": "~/.cursor/mcp.json",
    },
    "codex": {
        "label": "OpenAI Codex",
        "binaries": ("codex",),
        "home_dirs": (".codex",),
        "badge": "OpenAI CLI",
        "config_path_hint": "~/.codex/config.toml",
    },
    "opencode": {
        "label": "OpenCode",
        "binaries": ("opencode",),
        "home_dirs": (".config/opencode", ".opencode"),
        "badge": "Open CLI",
        "config_path_hint": "~/.config/opencode/opencode.json",
    },
    "openclaw": {
        "label": "OpenClaw",
        "binaries": ("openclaw", "claw"),
        "home_dirs": (".openclaw", ".config/openclaw"),
        "badge": "Autonomous Agent",
        "config_path_hint": "~/.openclaw/openclaw.json · .openclaw/mcp.json",
    },
    "hermes": {
        "label": "Hermes",
        "binaries": ("hermes", "hermes-agent"),
        "home_dirs": (".hermes", ".config/hermes"),
        "badge": "Nous Agent",
        "config_path_hint": "~/.hermes/mcp.json · ~/.hermes/config.yaml",
    },
    "pi": {
        "label": "Pi Agent",
        "binaries": ("pi",),
        "home_dirs": (".pi",),
        "badge": "Minimal Agent",
        "config_path_hint": ".prismquant/agents/pi.mcp.json",
    },
    "deepseek-harness": {
        "label": "DeepSeek Harness",
        "binaries": ("deepseek",),
        "home_dirs": (".deepseek",),
        "badge": "Harness Runtime",
        "config_path_hint": ".prismquant/agents/deepseek_harness.mcp.json",
    },
    "zcode": {
        "label": "ZCode",
        "binaries": ("zcode", "z-code"),
        "home_dirs": (".zcode", ".zcode/cli"),
        "badge": "Z.ai Agentic IDE",
        "config_path_hint": "~/.zcode/cli/config.json · .zcode/config.json",
    },
    "workbuddy": {
        "label": "WorkBuddy",
        "binaries": ("workbuddy", "codebuddy"),
        "home_dirs": (".codebuddy", ".workbuddy"),
        "badge": "Tencent AI",
        "config_path_hint": "~/.codebuddy.json · ~/.codebuddy/.mcp.json",
    },
    "qoder": {
        "label": "Qoder",
        "binaries": ("qoder",),
        "home_dirs": (".qoder",),
        "badge": "Alibaba AI IDE",
        "config_path_hint": "~/.qoder/settings.json · .mcp.json",
    },
    "kimi-code": {
        "label": "Kimi Code",
        "binaries": ("kimi", "kimi-code"),
        "home_dirs": (".kimi-code", ".kimi"),
        "badge": "Moonshot CLI",
        "config_path_hint": "~/.kimi-code/mcp.json · .kimi-code/mcp.json",
    },
}


def _detect_local_client(meta: dict[str, Any]) -> bool:
    for binary in meta.get("binaries", ()):
        if binary and shutil.which(str(binary)):
            return True
    try:
        home = Path.home()
    except RuntimeError:
        return False
    for rel in meta.get("home_dirs", ()):
        if rel and (home / str(rel)).exists():
            return True
    return False

_PLUGIN_KIND_DESCRIPTIONS: list[dict[str, str]] = [
    {"id": PluginKind.STRATEGY_OPERATOR.value, "zh": "策略 / 因子算子", "en": "Strategy / Factor Operator"},
    {"id": PluginKind.RISK_HOOK.value, "zh": "风控拦截 / 缩仓钩子", "en": "Risk Guard / Tighten Hook"},
    {"id": PluginKind.AGENT_CHANNEL.value, "zh": "AI Agent MCP 工具扩展", "en": "AI Agent MCP Tool Extension"},
    {"id": PluginKind.DATA_FEED.value, "zh": "行情 / K 线数据源", "en": "Market / K-Line Data Feed"},
    {"id": PluginKind.VENUE_ADAPTER.value, "zh": "券商 / 交易所适配器", "en": "Broker / Venue Adapter"},
    {"id": PluginKind.COMPUTE_BACKEND.value, "zh": "CPU / GPU 算力后端", "en": "Compute Acceleration Backend"},
]


def _read_recent_agent_audit(limit: int = 15) -> list[dict[str, Any]]:
    audit_path = LOGS_DIR / "agent_mcp_audit.jsonl"
    if not audit_path.exists():
        return []
    try:
        lines = audit_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out: list[dict[str, Any]] = []
    for raw in lines[-max(1, limit) :]:
        try:
            item = json.loads(raw)
        except ValueError:
            continue
        if isinstance(item, dict):
            out.append({
                "timestamp_utc": item.get("timestamp_utc") or item.get("ts") or "",
                "event": item.get("event") or "",
                "severity": item.get("severity") or "INFO",
                "details": item.get("details") if isinstance(item.get("details"), dict) else {},
            })
    out.reverse()
    return out


def _proposal_overview(rows: list[dict[str, Any]]) -> dict[str, Any]:
    # 按落盘结果统计，旧提案缺少当时的验证凭据，不能依据当前开关补签。
    pending = [p for p in reversed(rows) if p.get("status") == "PENDING_HUMAN_APPROVAL"]
    automatic = [p for p in reversed(rows) if p.get("status") == "APPROVED"
                 and p.get("reviewed_by") == "system:research_gate"]
    return {
        "proposals": list(reversed(rows[-30:])),
        "pending_proposals": len(pending),
        "pending_items": pending,
        "research_approvals": automatic,
        "retained_proposals": len(rows),
    }


def _build_agent_hub_overview(srv: Any) -> dict[str, Any]:
    cfg = load_runtime_config(srv.runtime_config_path)
    mcp_srv = PrismQuantMCPServer(
        allow_paper_write=False,
        actor="dashboard:agent-hub",
        config_path=srv.runtime_config_path,
        kill_switch_path=srv.kill_switch_path,
    )
    reg = discover_and_load_plugins(runtime_config=cfg)
    plugins = reg.list_plugins()
    tools = mcp_srv.list_all_tools()

    clients_out: list[dict[str, Any]] = []
    for cid in SUPPORTED_CLIENTS:
        meta = _CLIENT_METADATA.get(cid, {"label": cid, "binaries": (cid,), "home_dirs": (), "badge": "MCP", "config_path_hint": ""})
        fname_ro, cfg_ro = build_client_config(cid, allow_paper_write=False, python_exe=sys.executable)
        fname_rw, cfg_rw = build_client_config(cid, allow_paper_write=True, python_exe=sys.executable)
        clients_out.append({
            "id": cid,
            "label": meta["label"],
            "badge": meta["badge"],
            "detected_on_path": _detect_local_client(meta),
            "filename": fname_ro,
            "config_path_hint": meta.get("config_path_hint", ""),
            "config_readonly": cfg_ro,
            "config_paper_write": cfg_rw,
            "filename_paper_write": fname_rw,
        })

    proposals = ProposalQueue().list()

    gov = HardwareBudgetGovernor.from_runtime_config(cfg)
    hw_snap = gov.probe_hardware()
    hw_route_backend, hw_route_reason = gov.select_backend(n_elements=250_000, est_vram_mb=256.0, snapshot=hw_snap)

    external_count = sum(1 for p in plugins if not bool(p.get("builtin", False)))
    enabled_count = sum(1 for p in plugins if bool(p.get("enabled", False)))

    return {
        "ok": True,
        "mcp_command": f"{sys.executable} -m quant_system mcp",
        "mcp_command_paper_write": f"{sys.executable} -m quant_system mcp --allow-paper-write",
        "workspace_plugins_dir": str(default_workspace_plugins_dir()),
        "clients": clients_out,
        "tools": tools,
        **_proposal_overview(proposals),
        "recent_audit": _read_recent_agent_audit(15),
        "plugins": plugins,
        "plugin_summary": {
            "total": len(plugins),
            "enabled": enabled_count,
            "external": external_count,
            "builtin": len(plugins) - external_count,
        },
        "plugin_kinds": _PLUGIN_KIND_DESCRIPTIONS,
        "hardware": {
            **hw_snap.to_dict(),
            "resolved_budget": resolve_param_group(cfg, "hardware"),
            "sample_route": {"backend": hw_route_backend, "reason": hw_route_reason},
        },
    }


def handle_agent_harness_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path == "/api/agent-hub/overview":
        handler._send_json(_build_agent_hub_overview(srv))
        return True
    return False


def handle_agent_harness_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/agent-hub/export-skill":
        client = str(body.get("client") or "all").strip().lower()
        allow_pw = bool(body.get("allow_paper_write", False))
        try:
            res = export_agent_configs(
                client=client,
                allow_paper_write=allow_pw,
                python_exe=sys.executable,
            )
            handler._send_json(res)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": f"{type(err).__name__}: {err}"}, 400)
        return True

    if path == "/api/agent-hub/invoke-tool":
        tool_name = str(body.get("tool") or "").strip()
        raw_args = body.get("arguments")
        targs = raw_args if isinstance(raw_args, dict) else {}
        if not tool_name:
            handler._send_json({"ok": False, "error": "tool 不能为空"}, 400)
            return True
        mcp_srv = PrismQuantMCPServer(
            allow_paper_write=False,
            actor="dashboard:workbench",
            config_path=srv.runtime_config_path,
            kill_switch_path=srv.kill_switch_path,
        )
        all_tools = {t["name"]: t for t in mcp_srv.list_all_tools()}
        tdef = all_tools.get(tool_name)
        if tdef is None:
            handler._send_json({"ok": False, "error": f"未找到 MCP 工具：{tool_name}"}, 404)
            return True
        if int(tdef.get("tier", 0)) > 0:
            handler._send_json(
                {
                    "ok": False,
                    "code": "WORKBENCH_READONLY_ONLY",
                    "error": f"看板试跑台仅允许执行 Tier-0 只读工具；{tool_name} 属于 Tier-{tdef.get('tier')} 受控工具。",
                },
                403,
            )
            return True
        try:
            result = mcp_srv._dispatch_tool(tool_name, targs)
            handler._send_json({"ok": True, "tool": tool_name, "result": result})
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "tool": tool_name, "error": f"{type(err).__name__}: {err}"}, 500)
        return True

    if path == "/api/agent-hub/proposals/decide":
        prop_id = body.get("proposal_id")
        approve = body.get("approve")
        note = str(body.get("note") or "").strip()[:300]
        if not isinstance(prop_id, str) or not prop_id.strip() or type(approve) is not bool:
            handler._send_json({"ok": False, "error": "需要提案编号和布尔值 approve"}, 400)
            return True
        try:
            updated = ProposalQueue().decide(prop_id, approve=approve, reviewer="human:dashboard", note=note)
            try:
                TamperEvidentAuditChain(path=LOGS_DIR / "agent_mcp_audit.jsonl").append(
                    "HUMAN_PROPOSAL_DECISION",
                    severity="INFO",
                    details={
                        "proposal_id": prop_id,
                        "decision": "APPROVED" if approve else "REJECTED",
                        "note": note,
                    },
                )
            except Exception:  # noqa: BLE001
                pass
            handler._send_json({"ok": True, "proposal": updated})
        except KeyError as err:
            handler._send_json({"ok": False, "error": str(err)}, 404)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": f"{type(err).__name__}: {err}"}, 400)
        return True

    if path == "/api/harness/plugins/toggle":
        plugin_id = str(body.get("plugin_id") or "").strip()
        enabled = bool(body.get("enabled", True))
        if not plugin_id:
            handler._send_json({"ok": False, "error": "plugin_id 不能为空"}, 400)
            return True
        cfg = load_runtime_config(srv.runtime_config_path)
        reg = discover_and_load_plugins(runtime_config=cfg)
        if reg.get(plugin_id) is None:
            handler._send_json({"ok": False, "error": f"未找到插件：{plugin_id}"}, 404)
            return True
        ov = dict(getattr(cfg, "plugin_overrides", {}) or {})
        entry = dict(ov.get(plugin_id, {})) if isinstance(ov.get(plugin_id), dict) else {}
        entry["enabled"] = enabled
        ov[plugin_id] = entry
        cfg.plugin_overrides = ov
        cfg.__post_init__()
        save_runtime_config(cfg, srv.runtime_config_path)
        refreshed = discover_and_load_plugins(runtime_config=cfg)
        handler._send_json({
            "ok": True,
            "plugin_id": plugin_id,
            "enabled": refreshed.is_enabled(plugin_id),
            "plugins": refreshed.list_plugins(),
        })
        return True

    if path == "/api/harness/plugins/rescan":
        handler._send_json(_build_agent_hub_overview(srv))
        return True

    if path == "/api/harness/plugins/scaffold":
        raw_name = str(body.get("name") or "").strip()
        kind = str(body.get("kind") or "strategy_operator").strip().lower()
        author = str(body.get("author") or "developer").strip()[:64]
        desc = str(body.get("description") or "").strip()[:240]
        if not raw_name:
            handler._send_json({"ok": False, "error": "插件名称不能为空"}, 400)
            return True
        try:
            out_file = scaffold_plugin(
                raw_name,
                kind=kind,
                target_dir=default_workspace_plugins_dir(),
                package_mode=True,
                author=author,
                description=desc,
            )
            overview = _build_agent_hub_overview(srv)
            handler._send_json({
                "ok": True,
                "created_file": str(out_file),
                "created_dir": str(out_file.parent),
                "overview": overview,
            })
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": f"{type(err).__name__}: {err}"}, 400)
        return True

    if path == "/api/compute/benchmark":
        cfg = load_runtime_config(srv.runtime_config_path)
        gov = HardwareBudgetGovernor.from_runtime_config(cfg)
        bench = run_compute_benchmark(governor=gov)
        handler._send_json({"ok": True, "benchmark": bench})
        return True

    if path == "/api/cloud/net-bench":
        raw_venues = body.get("venues")
        venues = (
            [str(v).strip().lower() for v in raw_venues if str(v).strip()]
            if isinstance(raw_venues, list) and raw_venues
            else list(ALL_BENCH_VENUES)
        )
        samples = max(1, min(5, int(body.get("samples") or 2)))
        res = benchmark_venue_latency(venues=venues, samples=samples, timeout_s=4.5)
        handler._send_json({"ok": True, **res})
        return True

    if path == "/api/cloud/config":
        url = str(body.get("url") or "").strip()
        region = str(body.get("region") or "aws-tokyo").strip() or "aws-tokyo"
        enabled = bool(body.get("enabled", False))
        secret_in = str(body.get("secret") or "").strip()
        gen_secret = bool(body.get("generate_secret", False))
        ok_u, u_err = validate_cloud_endpoint_url(url)
        if not ok_u:
            handler._send_json({"ok": False, "error": u_err}, 400)
            return True
        generated_secret = ""
        if gen_secret:
            generated_secret = secrets.token_hex(32)
            secret_in = generated_secret
        if secret_in:
            if len(secret_in.encode("utf-8")) < 16:
                handler._send_json({"ok": False, "error": "云端共享签名密钥长度至少需要 16 位"}, 400)
                return True
            set_secret("cloud_executor_secret", secret_in, path=srv.secrets_path)
        cfg = load_runtime_config(srv.runtime_config_path)
        cfg.cloud_executor_enabled = enabled
        cfg.cloud_executor_url = url
        cfg.cloud_executor_region = region
        save_runtime_config(cfg, srv.runtime_config_path)
        snap = build_settings_snapshot(config_path=srv.runtime_config_path, secrets_path=srv.secrets_path)
        deploy_snippet = ""
        if generated_secret:
            deploy_snippet = (
                f"# 在你的同机房 VPS ({region}) 上写入 deploy/cloud-executor/.env 并启动：\n"
                f"PRISMQUANT_CLOUD_CONTROL_SECRET={generated_secret}\n"
                f"PRISMQUANT_CLOUD_REGION={region}\n"
                "docker compose -f deploy/cloud-executor/docker-compose.yml up -d"
            )
        handler._send_json({
            "ok": True,
            "settings": snap,
            "generated_secret_once": generated_secret,
            "deploy_snippet": deploy_snippet,
        })
        return True

    if path in {"/api/cloud/ping", "/api/cloud/push-config", "/api/cloud/remote-kill"}:
        cfg = load_runtime_config(srv.runtime_config_path)
        if path in {"/api/cloud/push-config", "/api/cloud/remote-kill"} and not bool(
            getattr(cfg, "cloud_executor_enabled", False)
        ):
            handler._send_json({"ok": False, "error": "云端执行器未启用：请先在设置中开启 cloud_executor_enabled 后再执行该操作"}, 400)
            return True
        url = str(body.get("url") or cfg.cloud_executor_url or "").strip()
        secret = get_secret(
            "cloud_executor_secret",
            env_var="PRISMQUANT_CLOUD_CONTROL_SECRET",
            path=srv.secrets_path,
        )
        if not url:
            handler._send_json({"ok": False, "error": "请先填写并保存云端执行节点地址 (URL)"}, 400)
            return True
        if not secret or len(secret.encode("utf-8")) < 16:
            handler._send_json({"ok": False, "error": "请先设置或一键生成 256-bit 云端共享签名密钥"}, 400)
            return True
        if path == "/api/cloud/ping":
            cmd, cmd_payload = "ping", {"region": cfg.cloud_executor_region}
        elif path == "/api/cloud/push-config":
            cmd = "push_config"
            cmd_payload = {
                "strategy_mode": cfg.strategy_mode,
                "venue": cfg.venue,
                "strategy_overrides": dict(cfg.strategy_overrides),
                "risk_overrides": dict(cfg.risk_overrides),
                "alpha_x_overrides": dict(cfg.alpha_x_overrides),
                "network_overrides": dict(cfg.network_overrides),
            }
        else:
            reason = str(body.get("reason") or "Dashboard Remote KILL").strip()[:200]
            cmd, cmd_payload = "remote_kill", {"reason": reason}
        try:
            res = send_signed_command(url, secret, cmd, cmd_payload, timeout_s=6.0)
        except ValueError as err:
            handler._send_json({"ok": False, "error": str(err)}, 400)
            return True
        try:
            TamperEvidentAuditChain(path=LOGS_DIR / "agent_mcp_audit.jsonl").append(
                f"CLOUD_EXECUTOR_{cmd.upper()}",
                severity="WARNING" if cmd == "remote_kill" else "INFO",
                details={"url": url, "ok": bool(res.get("ok")), "rtt_ms": res.get("rtt_ms")},
            )
        except Exception:  # noqa: BLE001
            pass
        handler._send_json(res, 200 if res.get("ok") else 502)
        return True

    return False
