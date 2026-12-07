"""零重依赖标准 MCP Server（JSON-RPC 2.0 over STDIO），实现人与任意 AI Coding Agent 共同驾驭 PrismQuant。

兼容客户端：Claude Code · OpenCode · Antigravity · Codex · Cursor · Pi · DeepSeek Harness。
安全红线（三级权限）：
- Tier 0（只读研投，默认开启）：状态查询、0/35 证伪档案检索、硬件遥测与加速基准、插件目录、提案查看；
- Tier 1（模拟盘与参数热调，需显式 --allow-paper-write）：按 Schema 调参、热启停插件；
- Tier 2（实盘安全红线，永久 Human-in-the-Loop）：仅允许提交待审批提案或拉闸紧急 KILL_SWITCH，
  严禁外部 Agent 绕过人类确认与 PrismVault MFA 直接发真钱订单或解除急停。
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path
from typing import Any, TextIO

from quant_system import __version__
from quant_system.agent_bridge.proposal_queue import ProposalQueue
from quant_system.compute import HardwareBudgetGovernor, run_compute_benchmark
from quant_system.harness import discover_and_load_plugins
from quant_system.paths import KILL_SWITCH_PATH, LOGS_DIR
from quant_system.runtime_config import (
    DEVELOPER_PARAM_SPECS,
    collect_param_soft_warnings,
    load_runtime_config,
    resolve_param_group,
    save_runtime_config,
)
from quant_system.security.audit_chain import TamperEvidentAuditChain

MCP_PROTOCOL_VERSION = "2024-11-05"
_REPO_ROOT = Path(__file__).resolve().parents[2]
_BUNDLED_LEDGER = Path(__file__).resolve().parents[1] / "research_os" / "data" / "falsification_ledger.json"


def _ledger_path() -> Path:
    repo_candidate = _REPO_ROOT / "docs" / "research" / "falsification_ledger.json"
    if repo_candidate.is_file():
        return repo_candidate
    return _BUNDLED_LEDGER


TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "pq_get_system_status",
        "tier": 0,
        "description": "Read PrismQuant version, active venue/strategy, resolved parameter groups, soft warnings, and KILL_SWITCH state (Tier 0 read-only).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pq_query_falsification_ledger",
        "tier": 0,
        "description": "Query the pre-registered H1-H35 scientific falsification ledger (0/35 passed, 7,974 trials). Filter by family, hypothesis id, or max raw p-value (Tier 0 read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "hypothesis_id": {"type": "string", "description": "Optional exact ID such as H19 or H35"},
                "family": {"type": "string", "description": "Optional family filter (e.g. causal_machine_learning)"},
                "max_p_value": {"type": "number", "description": "Optional upper bound on raw p-value"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "pq_hardware_telemetry",
        "tier": 0,
        "description": "Inspect local CPU logical cores, allowed thread cap, GPU VRAM free/used (e.g. alongside Ollama), and active compute backend routing (Tier 0 read-only).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pq_run_compute_benchmark",
        "tier": 0,
        "description": "Run a throttled hardware-governed benchmark (Monte Carlo GBM, pairwise distances, RMT cov denoise) without maxing out CPU or GPU VRAM (Tier 0 read-only).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pq_list_plugins",
        "tier": 0,
        "description": "List all built-in and user-installed Microkernel Harness plugins with kind, permissions, enabled state, and health (Tier 0 read-only).",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "pq_list_proposals",
        "tier": 0,
        "description": "List Human-in-the-Loop live trade proposals awaiting review or already decided (Tier 0 read-only).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "status": {"type": "string", "description": "Optional status filter: PENDING_HUMAN_APPROVAL|APPROVED|REJECTED"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "pq_update_param_override",
        "tier": 1,
        "description": "Update a user-owned runtime parameter override in strategy/risk/alpha_x/hardware/network group (Tier 1; requires --allow-paper-write).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "key": {"type": "string", "description": "Parameter key in DEVELOPER_PARAM_SPECS (e.g. half_risk_r, max_cpu_ratio, ws_ping_interval_s)"},
                "value": {"description": "New value matching the parameter schema"},
            },
            "required": ["key", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pq_toggle_plugin",
        "tier": 1,
        "description": "Enable or disable a Harness plugin in user runtime config (Tier 1; requires --allow-paper-write).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "plugin_id": {"type": "string"},
                "enabled": {"type": "boolean"},
            },
            "required": ["plugin_id", "enabled"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pq_propose_live_action",
        "tier": 2,
        "description": "Submit a structured TradeProposal for human review & MFA approval. NEVER executes live orders directly (Tier 2 Human-in-the-Loop).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "venue": {"type": "string", "default": "binance"},
                "symbol": {"type": "string"},
                "side": {"type": "string", "enum": ["LONG", "SHORT", "BUY", "SELL", "CLOSE"]},
                "notional_usd": {"type": "number"},
                "stop_price": {"type": "number"},
                "take_profit_price": {"type": "number"},
                "rationale": {"type": "string"},
            },
            "required": ["symbol", "side", "notional_usd", "rationale"],
            "additionalProperties": False,
        },
    },
    {
        "name": "pq_emergency_kill",
        "tier": 2,
        "description": "Engage global KILL_SWITCH immediately to block new exposure while preserving protective reduceOnly exits. Agents cannot resume/clear KILL_SWITCH (Tier 2 safety brake).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "reason": {"type": "string", "description": "Mandatory reason logged to HMAC audit chain"},
            },
            "required": ["reason"],
            "additionalProperties": False,
        },
    },
]


class PrismQuantMCPServer:
    """标准 JSON-RPC 2.0 MCP Server（支持单元内直接 dispatch 与 STDIO 常驻运行）。"""

    def __init__(
        self,
        *,
        allow_paper_write: bool = False,
        actor: str = "agent:mcp",
        config_path: Path | None = None,
        kill_switch_path: Path | None = None,
        proposals_path: Path | None = None,
        audit_chain: TamperEvidentAuditChain | None = None,
        plugins_dir: Path | None = None,
    ) -> None:
        self.allow_paper_write = bool(allow_paper_write)
        self.actor = str(actor or "agent:mcp")[:64]
        self.config_path = config_path
        self.kill_switch_path = Path(kill_switch_path) if kill_switch_path is not None else KILL_SWITCH_PATH
        self.proposals = ProposalQueue(proposals_path)
        self.audit_chain = audit_chain or TamperEvidentAuditChain(
            path=LOGS_DIR / "agent_mcp_audit.jsonl"
        )
        self.plugins_dir = plugins_dir

    def _audit(self, tool: str, tier: int, args: dict[str, Any], outcome: str) -> None:
        digest = hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]
        try:
            self.audit_chain.append(
                "AGENT_MCP_TOOL_CALL",
                severity="INFO" if outcome == "ok" else "WARNING",
                details={
                    "actor": self.actor,
                    "tool": tool,
                    "tier": tier,
                    "args_sha256_16": digest,
                    "outcome": outcome,
                },
            )
        except Exception:  # noqa: BLE001
            pass

    def _load_cfg(self):
        return load_runtime_config(self.config_path) if self.config_path is not None else load_runtime_config()

    def _save_cfg(self, cfg) -> None:
        if self.config_path is not None:
            save_runtime_config(cfg, self.config_path)
        else:
            save_runtime_config(cfg)

    def _discover_registry(self):
        cfg = self._load_cfg()
        return discover_and_load_plugins(runtime_config=cfg, local_plugins_dir=self.plugins_dir)

    def list_all_tools(self) -> list[dict[str, Any]]:
        """返回核心内置工具 + 所有已启用外部插件动态注册的 MCP 工具。"""
        base = [{**t, "source": "builtin"} for t in TOOL_DEFINITIONS]
        reserved = {t["name"] for t in TOOL_DEFINITIONS}
        try:
            reg = self._discover_registry()
            ext_tools = reg.collect_mcp_tools(reserved_names=reserved)
            for et in ext_tools:
                base.append({
                    "name": et["name"],
                    "tier": int(et["tier"]),
                    "description": et["description"],
                    "inputSchema": et["inputSchema"],
                    "source": et["source"],
                    "plugin_id": et["plugin_id"],
                })
        except Exception:  # noqa: BLE001
            pass
        return base

    def _dispatch_tool(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        tdef = next((t for t in TOOL_DEFINITIONS if t["name"] == name), None)
        ext_tool = None
        if tdef is None:
            reserved = {t["name"] for t in TOOL_DEFINITIONS}
            try:
                reg = self._discover_registry()
                ext_tool = next((et for et in reg.collect_mcp_tools(reserved_names=reserved) if et["name"] == name), None)
            except Exception:  # noqa: BLE001
                ext_tool = None
            if ext_tool is None:
                self._audit(name, -1, args, "unknown_tool")
                raise KeyError(f"Unknown MCP tool: {name}")
            tier = int(ext_tool["tier"])
            if tier == 1 and not self.allow_paper_write:
                self._audit(name, tier, args, "denied_tier1_readonly")
                return {
                    "ok": False,
                    "error": "PERMISSION_DENIED_TIER1",
                    "message": "Server started in Tier-0 read-only mode. Pass --allow-paper-write to call Tier-1 plugin tools.",
                }
            try:
                res = ext_tool["handler"](dict(args or {}))
                if not isinstance(res, dict):
                    res = {"ok": True, "result": res}
                res.setdefault("ok", True)
                res.setdefault("plugin_id", ext_tool["plugin_id"])
                self._audit(name, tier, args, "ok")
                return res
            except Exception as err:  # noqa: BLE001
                self._audit(name, tier, args, f"plugin_error:{type(err).__name__}")
                return {
                    "ok": False,
                    "plugin_id": ext_tool["plugin_id"],
                    "error": f"{type(err).__name__}: {err}",
                }
        tier = int(tdef["tier"])
        if tier == 1 and not self.allow_paper_write:
            self._audit(name, tier, args, "denied_tier1_readonly")
            return {
                "ok": False,
                "error": "PERMISSION_DENIED_TIER1",
                "message": "Server started in Tier-0 read-only mode. Pass --allow-paper-write to enable parameter/plugin tuning.",
            }

        if name == "pq_get_system_status":
            cfg = self._load_cfg()
            res = {
                "ok": True,
                "version": __version__,
                "execution_mode": cfg.execution_mode,
                "live_auto_trade_enabled": cfg.live_auto_trade_enabled,
                "kill_switch_active": self.kill_switch_path.exists(),
                "venue": cfg.venue,
                "strategy_mode": cfg.strategy_mode,
                "alpha_x": resolve_param_group(cfg, "alpha_x"),
                "hardware": resolve_param_group(cfg, "hardware"),
                "network": resolve_param_group(cfg, "network"),
                "soft_warnings": collect_param_soft_warnings(cfg),
                "mcp_permissions": {
                    "tier0_read": True,
                    "tier1_paper_write": self.allow_paper_write,
                    "tier2_live_execution": "PROPOSAL_AND_KILL_ONLY",
                },
            }
            self._audit(name, tier, args, "ok")
            return res

        if name == "pq_query_falsification_ledger":
            lp = _ledger_path()
            if not lp.exists():
                self._audit(name, tier, args, "ledger_missing")
                return {"ok": False, "error": "falsification_ledger.json not found"}
            data = json.loads(lp.read_text(encoding="utf-8"))
            hyps = list(data.get("hypotheses") or [])
            hid = str(args.get("hypothesis_id") or "").strip().upper()
            fam = str(args.get("family") or "").strip().lower()
            max_p = args.get("max_p_value")
            if hid:
                hyps = [h for h in hyps if str(h.get("id", "")).upper() == hid]
            if fam:
                hyps = [h for h in hyps if str(h.get("family", "")).lower() == fam]
            if max_p is not None:
                hyps = [h for h in hyps if h.get("p_value_raw") is not None and float(h["p_value_raw"]) <= float(max_p)]
            self._audit(name, tier, args, "ok")
            return {
                "ok": True,
                "summary": data.get("summary"),
                "matched_count": len(hyps),
                "hypotheses": hyps,
            }

        if name == "pq_hardware_telemetry":
            cfg = self._load_cfg()
            gov = HardwareBudgetGovernor.from_runtime_config(cfg)
            snap = gov.probe_hardware()
            b_big, r_big = gov.select_backend(n_elements=250_000, est_vram_mb=256.0, snapshot=snap)
            self._audit(name, tier, args, "ok")
            return {
                "ok": True,
                "hardware": snap.to_dict(),
                "sample_large_task_route": {"backend": b_big, "reason": r_big},
            }

        if name == "pq_run_compute_benchmark":
            cfg = self._load_cfg()
            gov = HardwareBudgetGovernor.from_runtime_config(cfg)
            bench = run_compute_benchmark(governor=gov)
            self._audit(name, tier, args, "ok")
            return {"ok": True, **bench}

        if name == "pq_list_plugins":
            cfg = self._load_cfg()
            reg = discover_and_load_plugins(runtime_config=cfg, local_plugins_dir=self.plugins_dir)
            self._audit(name, tier, args, "ok")
            return {"ok": True, "plugins": reg.list_plugins()}

        if name == "pq_list_proposals":
            rows = self.proposals.list(status=args.get("status"))
            self._audit(name, tier, args, "ok")
            return {"ok": True, "count": len(rows), "proposals": rows}

        if name == "pq_update_param_override":
            key = str(args.get("key") or "").strip()
            val = args.get("value")
            spec = DEVELOPER_PARAM_SPECS.get(key)
            if spec is None:
                self._audit(name, tier, args, "invalid_key")
                return {"ok": False, "error": f"Unknown parameter key: {key}"}
            group = str(spec["group"])
            attr_map = {
                "strategy": "strategy_overrides",
                "risk": "risk_overrides",
                "alpha_x": "alpha_x_overrides",
                "hardware": "hardware_overrides",
                "network": "network_overrides",
            }
            cfg = self._load_cfg()
            d = dict(getattr(cfg, attr_map[group], {}) or {})
            d[key] = val
            setattr(cfg, attr_map[group], d)
            cfg.__post_init__()
            self._save_cfg(cfg)
            eff = resolve_param_group(cfg, group)
            self._audit(name, tier, args, "ok")
            return {
                "ok": True,
                "group": group,
                "key": key,
                "effective_value": eff.get(key),
                "soft_warnings": collect_param_soft_warnings(cfg),
            }

        if name == "pq_toggle_plugin":
            pid = str(args.get("plugin_id") or "").strip()
            en = bool(args.get("enabled", True))
            cfg = self._load_cfg()
            reg = discover_and_load_plugins(runtime_config=cfg, local_plugins_dir=self.plugins_dir)
            if reg.get(pid) is None:
                self._audit(name, tier, args, "unknown_plugin")
                return {"ok": False, "error": f"Unknown plugin: {pid}"}
            ov = dict(cfg.plugin_overrides or {})
            entry = dict(ov.get(pid) or {})
            entry["enabled"] = en
            ov[pid] = entry
            cfg.plugin_overrides = ov
            self._save_cfg(cfg)
            self._audit(name, tier, args, "ok")
            return {"ok": True, "plugin_id": pid, "enabled": en}

        if name == "pq_propose_live_action":
            prop = self.proposals.create(
                actor=self.actor,
                venue=str(args.get("venue") or "binance"),
                symbol=str(args.get("symbol") or ""),
                side=str(args.get("side") or ""),
                notional_usd=float(args.get("notional_usd") or 0.0),
                stop_price=args.get("stop_price"),
                take_profit_price=args.get("take_profit_price"),
                rationale=str(args.get("rationale") or ""),
            )
            self._audit(name, tier, args, "proposal_queued")
            return {
                "ok": True,
                "executed": False,
                "requires_human_approval": True,
                "proposal": prop,
            }

        if name == "pq_emergency_kill":
            from quant_system.engine.runner import enable_kill_switch

            reason = str(args.get("reason") or "Agent emergency brake").strip()
            path = enable_kill_switch(reason=f"[{self.actor}] {reason}", path=self.kill_switch_path)
            self._audit(name, tier, args, "kill_engaged")
            return {
                "ok": True,
                "kill_switch_active": True,
                "kill_switch_path": str(path),
                "note": "New exposure is blocked. Protective exits remain allowed. Only a human can resume.",
            }

        raise KeyError(name)

    def handle_request(self, req: dict[str, Any]) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 2.0 MCP 消息；通知类消息返回 None。"""
        req_id = req.get("id")
        method = str(req.get("method") or "")
        params = req.get("params") if isinstance(req.get("params"), dict) else {}

        if method == "notifications/initialized":
            return None

        try:
            if method == "initialize":
                result: Any = {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {"listChanged": False}, "resources": {"listChanged": False}},
                    "serverInfo": {"name": "prismquant-mcp", "version": __version__},
                }
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {
                    "tools": [
                        {
                            "name": t["name"],
                            "description": t["description"],
                            "inputSchema": t["inputSchema"],
                        }
                        for t in self.list_all_tools()
                    ]
                }
            elif method == "tools/call":
                tname = str(params.get("name") or "")
                targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
                payload = self._dispatch_tool(tname, targs)
                result = {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": not bool(payload.get("ok", True)),
                }
            elif method == "resources/list":
                result = {
                    "resources": [
                        {
                            "uri": "prismquant://research/falsification-ledger",
                            "name": "H1-H35 Scientific Falsification Ledger (0/35)",
                            "mimeType": "application/json",
                        },
                        {
                            "uri": "prismquant://config/parameter-schemas",
                            "name": "Zero-Dogma Declarative Parameter Schemas",
                            "mimeType": "application/json",
                        },
                    ]
                }
            elif method == "resources/read":
                uri = str(params.get("uri") or "")
                if uri == "prismquant://research/falsification-ledger":
                    lp = _ledger_path()
                    txt = lp.read_text(encoding="utf-8") if lp.exists() else "{}"
                elif uri == "prismquant://config/parameter-schemas":
                    txt = json.dumps(DEVELOPER_PARAM_SPECS, ensure_ascii=False, indent=2, default=list)
                else:
                    raise KeyError(f"Unknown resource URI: {uri}")
                result = {"contents": [{"uri": uri, "mimeType": "application/json", "text": txt}]}
            else:
                if req_id is None:
                    return None
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32601, "message": f"Method not found: {method}"},
                }

            if req_id is None:
                return None
            return {"jsonrpc": "2.0", "id": req_id, "result": result}
        except Exception as err:  # noqa: BLE001
            if req_id is None:
                return None
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32000, "message": f"{type(err).__name__}: {err}"},
            }

    def serve_stdio(self, *, stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
        """标准 STDIO JSON-RPC 循环（支持每行 JSON，兼容所有主流 MCP 客户端）。"""
        in_s = stdin if stdin is not None else sys.stdin
        out_s = stdout if stdout is not None else sys.stdout
        for raw_line in in_s:
            line = raw_line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
            except json.JSONDecodeError:
                err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
                out_s.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
                out_s.flush()
                continue
            if not isinstance(req, dict):
                continue
            resp = self.handle_request(req)
            if resp is not None:
                out_s.write(json.dumps(resp, ensure_ascii=False) + "\n")
                out_s.flush()
        return 0
