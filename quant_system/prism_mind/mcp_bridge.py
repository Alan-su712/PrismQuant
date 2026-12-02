"""PrismQuant 标准 Model Context Protocol (MCP over stdio JSON-RPC 2.0) 工具服务器。

零重型第三方依赖，严格遵守 MCP 2024-11-05 JSON-RPC 2.0 协议规范：
- `initialize` -> 返回服务器能力与协议版本
- `notifications/initialized` -> 静默确认
- `tools/list` -> 列出 5 个受控量化研投工具及完整 JSON Schema
- `tools/call` -> 安全执行工具并返回结构化 JSON 文本内容（100% 只读/沙盒隔离，永不直接下实盘单）

支持外部 Claude Desktop / Cursor / Antigravity 直接通过 `prismquant mcp` 挂载。
"""

from __future__ import annotations

import json
import sys
from typing import Any

from quant_system.io_utils import safe_read_json
from quant_system.paths import PREDICTION_PAPER_LEDGER_PATH, PREDICTION_SCAN_PATH, STATUS_PATH
from quant_system.prediction.logit_market_maker import detect_cross_duration_arbitrage, run_causal_maker_backtest
from quant_system.prism_mind.agents import run_prism_mind_debate
from quant_system.prism_mind.hypothesis_registry import HypothesisRegistry
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.strategy_forge import forge_and_audit_strategy

MCP_PROTOCOL_VERSION = "2024-11-05"
MCP_SERVER_INFO = {"name": "prismquant-mcp", "version": "1.0.0"}

MCP_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "name": "get_portfolio_status",
        "description": "Read-only snapshot of PrismQuant paper/live status, prediction ledger equity, and Brier calibration.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "run_prism_make_backtest",
        "description": "Run strict zero-lookahead causal Logit Avellaneda-Stoikov market-making backtest on recorded Polymarket CLOB L2 snapshots.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "order_size_shares": {"type": "number", "default": 10.0},
                "max_inventory_shares": {"type": "number", "default": 30.0},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "scan_cross_duration_arbs",
        "description": "Scan active Polymarket 5m/15m markets for fee-adjusted binary complete-set and cross-duration monotonicity arbitrage.",
        "inputSchema": {
            "type": "object",
            "properties": {"min_net_roi_pct": {"type": "number", "default": 0.4}},
            "additionalProperties": False,
        },
    },
    {
        "name": "run_prism_mind_debate",
        "description": "Run anti-hallucination 5-Agent quantitative debate (Sentinel -> Quantist -> Skeptic -> GroundingAuditor -> RiskGate) with causal episodic memory.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "subject": {"type": "string", "description": "Event question or asset symbol to evaluate"},
                "domain": {"type": "string", "enum": ["prediction", "equity", "crypto"], "default": "prediction"},
                "market_prob": {"type": "number", "default": 0.5},
                "quant_prior_prob": {"type": "number"},
                "use_llm": {"type": "boolean", "default": False},
            },
            "required": ["subject"],
            "additionalProperties": False,
        },
    },
    {
        "name": "forge_and_audit_strategy",
        "description": "Compile or audit a Python quant strategy via dual AST sandbox + Prefix Invariance zero-lookahead proof + Purged Walk-Forward OOS evaluation.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Strategy idea description"},
                "custom_code": {"type": "string", "description": "Optional Python code defining generate_signals(bars)"},
            },
            "required": ["prompt"],
            "additionalProperties": False,
        },
    },
    {
        "name": "prism_hypothesis_registry",
        "description": "Read-only query of cross-market (tradfi / crypto / prediction) hypothesis lifecycle registry with Prefix Invariance, Benchmark Zoo, and DSR audit metrics.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "domain": {"type": "string", "enum": ["all", "tradfi", "crypto", "prediction"], "default": "all"},
            },
            "additionalProperties": False,
        },
    },
]


def dispatch_mcp_tool(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """执行单个受控 MCP 工具并返回结构化结果字典。"""
    args = arguments if isinstance(arguments, dict) else {}
    if name == "get_portfolio_status":
        st = safe_read_json(STATUS_PATH) or {}
        pred = safe_read_json(PREDICTION_PAPER_LEDGER_PATH) or {}
        mem = EpisodicReflectionMemory().summary(limit=5)
        return {
            "ok": True,
            "engine_status": {
                "updated_at": st.get("updated_at"),
                "session_open": st.get("session_open"),
                "equity_usd": st.get("equity_usd"),
            },
            "prediction_ledger": {
                "cash_usd": pred.get("cash_usd"),
                "settled_count": len(pred.get("settled") or []),
                "brier_score": pred.get("brier_score"),
                "market_brier_score": pred.get("market_brier_score"),
            },
            "prism_mind_memory": mem,
        }
    if name == "run_prism_make_backtest":
        return run_causal_maker_backtest(
            order_size_shares=float(args.get("order_size_shares", 10.0)),
            max_inventory_shares=float(args.get("max_inventory_shares", 30.0)),
        )
    if name == "scan_cross_duration_arbs":
        scan = safe_read_json(PREDICTION_SCAN_PATH) or {}
        opps = detect_cross_duration_arbitrage(
            scan.get("rows") or [],
            min_net_roi_pct=float(args.get("min_net_roi_pct", 0.4)),
        )
        return {"ok": True, "count": len(opps), "opportunities": opps}
    if name == "run_prism_mind_debate":
        subj = str(args.get("subject") or "").strip()
        if not subj:
            return {"ok": False, "error": "Missing required argument: subject"}
        qp = args.get("quant_prior_prob")
        return run_prism_mind_debate(
            subject=subj,
            domain=str(args.get("domain") or "prediction"),
            market_prob=float(args.get("market_prob", 0.5)),
            quant_prior_prob=float(qp) if qp is not None else None,
            use_llm=bool(args.get("use_llm", False)),
        )
    if name == "forge_and_audit_strategy":
        return forge_and_audit_strategy(
            prompt=str(args.get("prompt") or ""),
            custom_code=args.get("custom_code"),
        )
    if name == "prism_hypothesis_registry":
        dom = str(args.get("domain") or "all").strip().lower()
        return HypothesisRegistry().snapshot(domain=dom)
    raise KeyError(f"Unknown MCP tool: {name}")


def handle_mcp_request(req: dict[str, Any]) -> dict[str, Any] | None:
    """处理单条 JSON-RPC 2.0 MCP 请求；通知类消息返回 None。"""
    if not isinstance(req, dict):
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "Invalid Request"}}
    method = str(req.get("method") or "")
    req_id = req.get("id")
    params = req.get("params") if isinstance(req.get("params"), dict) else {}

    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": MCP_SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOLS_SPEC}}
    if method == "tools/call":
        t_name = str(params.get("name") or "")
        t_args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            payload = dispatch_mcp_tool(t_name, t_args)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False, indent=2)}],
                    "isError": False,
                },
            }
        except KeyError as err:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32602, "message": str(err)}}
        except Exception as err:  # noqa: BLE001
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps({"ok": False, "error": f"{type(err).__name__}: {err}"}, ensure_ascii=False)}],
                    "isError": True,
                },
            }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}


def serve_mcp_stdio() -> int:
    """以标准行分隔 JSON-RPC 2.0 (NDJSON stdio) 运行 PrismQuant MCP 服务器。"""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            resp = handle_mcp_request(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    return 0
