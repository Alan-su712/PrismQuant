"""Example external AGENT_CHANNEL plugin that dynamically adds a new MCP tool.

Once placed inside `plugins/`, both local AI Agents (via STDIO MCP) and the
Web Dashboard's Agent Hub automatically discover and execute `plugin_market_pulse_brief`.
"""

from __future__ import annotations

from datetime import datetime, timezone

from quant_system.harness.protocols import (
    PluginContext,
    PluginKind,
    PluginManifest,
    PluginToolSpec,
    PrismPlugin,
)
from quant_system.harness.registry import HarnessRegistry
from quant_system.runtime_config import load_runtime_config, resolve_param_group
from quant_system.strategy.registry import STRATEGY_REGISTRY


class AgentMarketBriefPlugin(PrismPlugin):
    manifest = PluginManifest(
        plugin_id="community.agent_market_brief",
        name="Agent Market Brief Tool (Example MCP Extension)",
        version="1.0.0",
        kind=PluginKind.AGENT_CHANNEL,
        description="Registers `plugin_market_pulse_brief` into the local MCP Server & Dashboard Agent workbench.",
        permissions=("agent:tier0_read", "market:read"),
        author="PrismQuant Community SDK",
        builtin=False,
        enabled_by_default=True,
    )

    def on_load(self, ctx: PluginContext) -> None:
        super().on_load(ctx)

    def health(self) -> dict:
        return {
            "ok": True,
            "plugin_id": self.manifest.plugin_id,
            "registered_tools": ["plugin_market_pulse_brief"],
        }

    def register_mcp_tools(self) -> list[PluginToolSpec]:
        def _brief(args: dict) -> dict:
            cfg = load_runtime_config()
            spec = STRATEGY_REGISTRY.get(cfg.strategy_mode)
            risk_params = resolve_param_group(cfg, "risk")
            focus = str(args.get("focus_symbol") or "").strip().upper()
            return {
                "ok": True,
                "generated_utc": datetime.now(timezone.utc).isoformat(),
                "workspace_partition": cfg.workspace_partition,
                "active_venue": cfg.venue,
                "strategy_mode": cfg.strategy_mode,
                "strategy_universe_size": len(spec.universe) if spec else 0,
                "max_positions": risk_params.get("max_positions", spec.max_positions if spec else None),
                "max_position_pct": risk_params.get("max_position_pct", spec.max_position_pct if spec else None),
                "focus_symbol": focus or (spec.universe[0] if spec and spec.universe else "SPY"),
                "source": "external_plugin:community.agent_market_brief",
            }

        return [
            PluginToolSpec(
                name="plugin_market_pulse_brief",
                tier=0,
                description="External plugin Tier-0 tool: return a concise workspace/strategy/slot brief for local AI Agents.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "focus_symbol": {
                            "type": "string",
                            "description": "Optional ticker to highlight in the brief (e.g. NVDA, BTCUSDT)",
                        }
                    },
                    "additionalProperties": False,
                },
                handler=_brief,
            )
        ]


def register_plugins(registry: HarnessRegistry) -> None:
    registry.register(AgentMarketBriefPlugin())
