"""一键生成适配主流 AI Coding/Ops Agent 的 MCP 配置文件与标准化 SKILL.md。

支持目标：Antigravity · Claude Code · Cursor · Codex · OpenCode · OpenClaw · Hermes · Pi · DeepSeek Harness · ZCode · WorkBuddy · Qoder · Kimi Code。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

SUPPORTED_CLIENTS: tuple[str, ...] = (
    "antigravity",
    "claude-code",
    "cursor",
    "codex",
    "opencode",
    "openclaw",
    "hermes",
    "pi",
    "deepseek-harness",
    "zcode",
    "workbuddy",
    "qoder",
    "kimi-code",
)


def _mcp_args(allow_paper_write: bool) -> list[str]:
    args = ["-m", "quant_system", "mcp"]
    if allow_paper_write:
        args.append("--allow-paper-write")
    return args


def build_client_config(client: str, *, allow_paper_write: bool = False, python_exe: str | None = None) -> tuple[str, str]:
    """返回指定客户端的 (相对文件名, 配置文本)。"""
    py = python_exe or sys.executable
    args = _mcp_args(allow_paper_write)
    c = str(client or "").strip().lower()

    if c in {"claude-code", "cursor", "antigravity", "openclaw", "hermes", "qoder", "kimi-code"}:
        fname = {
            "claude-code": "claude_code.mcp.json",
            "cursor": "cursor.mcp.json",
            "antigravity": "antigravity.mcp.json",
            "openclaw": "openclaw.mcp.json",
            "hermes": "hermes.mcp.json",
            "qoder": "qoder.mcp.json",
            "kimi-code": "kimi_code.mcp.json",
        }[c]
        payload = {
            "mcpServers": {
                "prismquant": {
                    "command": py,
                    "args": args,
                    "env": {"PYTHONUNBUFFERED": "1"},
                }
            }
        }
        return (fname, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    if c == "workbuddy":
        payload = {
            "mcpServers": {
                "prismquant": {
                    "type": "stdio",
                    "command": py,
                    "args": args,
                    "env": {"PYTHONUNBUFFERED": "1"},
                }
            }
        }
        return ("workbuddy.mcp.json", json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    if c in {"zcode", "z-code", "z-code-agents"}:
        payload = {
            "mcp": {
                "servers": {
                    "prismquant": {
                        "type": "stdio",
                        "command": py,
                        "args": args,
                        "env": {"PYTHONUNBUFFERED": "1"},
                    }
                }
            }
        }
        return ("zcode.mcp.json", json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    if c == "opencode":
        payload = {
            "mcp": {
                "prismquant": {
                    "type": "local",
                    "command": [py, *args],
                    "enabled": True,
                }
            }
        }
        return ("opencode.mcp.json", json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    if c == "codex":
        args_toml = ", ".join(json.dumps(a) for a in args)
        toml_txt = (
            "[mcp_servers.prismquant]\n"
            f"command = {json.dumps(py)}\n"
            f"args = [{args_toml}]\n"
        )
        return ("codex.mcp.toml", toml_txt)

    if c in {"pi", "deepseek-harness"}:
        fname = f"{c.replace('-', '_')}.mcp.json"
        payload = {
            "servers": [
                {
                    "id": "prismquant",
                    "transport": "stdio",
                    "command": py,
                    "args": args,
                    "safety_tier": "tier1_paper_write" if allow_paper_write else "tier0_readonly",
                }
            ]
        }
        return (fname, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")

    raise ValueError(f"Unsupported agent client: {client}")


def render_universal_skill_md() -> str:
    return """---
name: prismquant-co-pilot
description: Co-drive the local PrismQuant quantitative research & risk terminal via STDIO MCP across 13 local AI clients (Antigravity, Claude Code, Cursor, Codex, OpenCode, OpenClaw, Hermes, Pi, DeepSeek Harness, ZCode, WorkBuddy, Qoder, Kimi Code).
---

# PrismQuant Human + Agent Co-Driving Skill

## Core Scientific & Safety Guardrails (NEVER VIOLATE)
1. **Zero Look-Ahead & Holdout Embargo**: Never read or probe `holdout/` (`2025+`). Use `pq_query_falsification_ledger` to inspect the 0/35 pre-registered TradFi hypotheses before proposing new signals.
2. **Respect Hardware Budgets**: Call `pq_hardware_telemetry` before launching heavy Monte Carlo or matrix sweeps so local GPU VRAM (e.g. shared with Ollama) and CPU headroom stay protected.
3. **Human-in-the-Loop for Real Money & Local Auth**: Never attempt to bypass `PrismVault` / `SovereignVault`, optional local admin login lock (`/api/auth/*`), the 3x2 6-Layer Risk Command Center, or the 4-layer live order gates (even when the UI's session-scoped 1-Click Fast Live Order switch is enabled, all 4 backend hard gates & single-order caps remain enforced). Submit real-capital ideas strictly via `pq_propose_live_action` for human review, or pull `pq_emergency_kill` if an anomaly threatens capital.

## Recommended Co-Driving Workflow
1. Call `pq_get_system_status` and `pq_hardware_telemetry` to inspect active parameters, soft warnings, and hardware caps.
2. Query `pq_query_falsification_ledger` or inspect plugins via `pq_list_plugins`.
3. Tune paper/CTA/hardware/network parameters transparently via `pq_update_param_override` (requires `--allow-paper-write`), including CTA presets/controls (`cta_profile`, `cta_lookback_days`, `cta_target_vol_pct`, `cta_rebalance_bars`, `cta_turnover_buffer`, `cta_corr_cluster_damping`).
4. Queue live-capital proposals with explicit `stop_price` and `rationale` via `pq_propose_live_action`.

## Key Local CLI Commands & References
- `pquant data init --demo --market all` / `pquant data sync --market crypto --interval 15m --limit 3000` — Seed or sync the local DuckDB warehouse.
- `pquant dashboard --port 8770 --open` / `pquant up --all-markets --port 8770` — Launch the local Web Dashboard (5-step onboarding wizard, M3 Expressive / Aurora Glass dual UI styles, 3x2 6-Layer Risk Center, Independent Trading Terminal with Schwab 23H extended-hours quotes).
- `pquant backtest --mode cta --market crypto --interval 15m --limit 1000 --fast` — Run offline read-only pure-math CTA backtest.
- `pquant agent init --client all` — Export STDIO MCP configs and this `SKILL.md` for all 13 local AI clients (`antigravity`, `claude-code`, `cursor`, `codex`, `opencode`, `openclaw`, `hermes`, `pi`, `deepseek-harness`, `zcode`, `workbuddy`, `qoder`, `kimi-code`).
- Reference Docs: `docs/AGENT_INTEGRATION.md`, `docs/QUANT_BEGINNER_GUIDE.md`, `docs/QUICK_START.md`.
"""


def export_agent_configs(
    *,
    client: str = "all",
    output_dir: Path | None = None,
    allow_paper_write: bool = False,
    python_exe: str | None = None,
) -> dict[str, Any]:
    out_dir = Path(output_dir) if output_dir is not None else (Path.cwd() / ".prismquant" / "agents")
    out_dir.mkdir(parents=True, exist_ok=True)
    targets = SUPPORTED_CLIENTS if str(client).strip().lower() == "all" else (str(client).strip().lower(),)
    written: list[str] = []
    for c in targets:
        fname, text = build_client_config(c, allow_paper_write=allow_paper_write, python_exe=python_exe)
        p = out_dir / fname
        p.write_text(text, encoding="utf-8")
        written.append(str(p))
    skill_path = out_dir / "SKILL.md"
    skill_path.write_text(render_universal_skill_md(), encoding="utf-8")
    written.append(str(skill_path))
    return {"ok": True, "output_dir": str(out_dir), "clients": list(targets), "files": written}
