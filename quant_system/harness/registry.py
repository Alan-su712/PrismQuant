"""Microkernel Harness 插件注册表、故障隔离调度器与安全风控钩子链。"""

from __future__ import annotations

import logging
import threading
from dataclasses import replace
from typing import Any, Callable

from quant_system.harness.protocols import (
    PluginContext,
    PluginKind,
    PluginManifest,
    PluginToolSpec,
    PrismPlugin,
    RiskHookDecision,
)

logger = logging.getLogger(__name__)


class _BuiltinPlugin(PrismPlugin):
    def __init__(self, manifest: PluginManifest, health_fn: Callable[[], dict[str, Any]] | None = None) -> None:
        self.manifest = manifest
        self._health_fn = health_fn

    def health(self) -> dict[str, Any]:
        if self._health_fn is not None:
            return self._health_fn()
        return {"ok": True, "plugin_id": self.manifest.plugin_id, "builtin": True}


class HarnessRegistry:
    """微内核插件宿主：负责插件生命周期、热启停、故障隔离与风控钩子组合。"""

    def __init__(self, *, runtime_config: Any = None) -> None:
        self._lock = threading.RLock()
        self._runtime_config = runtime_config
        self._plugins: dict[str, PrismPlugin] = {}
        self._enabled: dict[str, bool] = {}
        self._errors: dict[str, str] = {}

    def register(
        self,
        plugin: PrismPlugin,
        *,
        enable: bool | None = None,
        source: str | None = None,
        source_path: str | None = None,
    ) -> bool:
        pid = str(plugin.manifest.plugin_id).strip()
        if not pid:
            raise ValueError("plugin_id must not be empty")
        if source is not None or source_path is not None:
            plugin.manifest = replace(
                plugin.manifest,
                source=source if source is not None else plugin.manifest.source,
                source_path=source_path if source_path is not None else plugin.manifest.source_path,
            )
        with self._lock:
            self._plugins[pid] = plugin
            ov_map = getattr(self._runtime_config, "plugin_overrides", {}) or {}
            if enable is not None:
                want_en = bool(enable)
            elif pid in ov_map and isinstance(ov_map[pid], dict) and "enabled" in ov_map[pid]:
                want_en = bool(ov_map[pid]["enabled"])
            else:
                want_en = bool(plugin.manifest.enabled_by_default)
            self._enabled[pid] = False
            if want_en:
                return self.enable(pid)
            return True

    def enable(self, plugin_id: str) -> bool:
        with self._lock:
            plugin = self._plugins.get(plugin_id)
            if plugin is None:
                raise KeyError(f"Unknown plugin: {plugin_id}")
            if self._enabled.get(plugin_id):
                return True
            ov_map = getattr(self._runtime_config, "plugin_overrides", {}) or {}
            p_cfg = ov_map.get(plugin_id, {}) if isinstance(ov_map.get(plugin_id), dict) else {}
            ctx = PluginContext(runtime_config=self._runtime_config, plugin_config=dict(p_cfg))
            try:
                plugin.on_load(ctx)
                self._enabled[plugin_id] = True
                self._errors.pop(plugin_id, None)
                return True
            except Exception as err:  # noqa: BLE001
                # 单插件故障隔离：记录错误并自动停用，绝不拖垮微内核
                self._enabled[plugin_id] = False
                self._errors[plugin_id] = f"{type(err).__name__}: {err}"
                logger.warning("Plugin %s failed to load and was isolated: %s", plugin_id, err)
                return False

    def disable(self, plugin_id: str) -> bool:
        with self._lock:
            plugin = self._plugins.get(plugin_id)
            if plugin is None:
                raise KeyError(f"Unknown plugin: {plugin_id}")
            if self._enabled.get(plugin_id):
                try:
                    plugin.on_unload()
                except Exception as err:  # noqa: BLE001
                    self._errors[plugin_id] = f"unload:{type(err).__name__}: {err}"
            self._enabled[plugin_id] = False
            return True

    def get(self, plugin_id: str) -> PrismPlugin | None:
        with self._lock:
            return self._plugins.get(plugin_id)

    def is_enabled(self, plugin_id: str) -> bool:
        with self._lock:
            return bool(self._enabled.get(plugin_id, False))

    def by_kind(self, kind: PluginKind, *, enabled_only: bool = True) -> list[PrismPlugin]:
        with self._lock:
            out: list[PrismPlugin] = []
            for pid, p in self._plugins.items():
                if p.manifest.kind != kind:
                    continue
                if enabled_only and not self._enabled.get(pid, False):
                    continue
                out.append(p)
            return out

    def list_plugins(self) -> list[dict[str, Any]]:
        with self._lock:
            rows: list[dict[str, Any]] = []
            for pid in sorted(self._plugins.keys()):
                p = self._plugins[pid]
                en = bool(self._enabled.get(pid, False))
                health_info: dict[str, Any] = {"ok": False, "disabled": True}
                if en:
                    try:
                        health_info = p.health()
                    except Exception as err:  # noqa: BLE001
                        health_info = {"ok": False, "error": f"{type(err).__name__}: {err}"}
                rows.append({
                    **p.manifest.to_dict(),
                    "enabled": en,
                    "last_error": self._errors.get(pid, ""),
                    "health": health_info,
                })
            return rows

    def evaluate_risk_hooks(
        self,
        intent: dict[str, Any],
        *,
        kill_switch_active: bool = False,
    ) -> dict[str, Any]:
        """运行全部已启用 RISK_HOOK 插件。

        硬红线：
        1. KILL_SWITCH 激活且非减仓平仓指令时，微内核强制 REJECT（任何插件无权覆盖）；
        2. 插件只允许 REJECT 或按 size_scale <= 1.0 收紧仓位，绝不可放大风险；
        3. 单风控插件抛异常时按 Fail-Closed 隔离并记录告警。
        """
        is_reduce_only = bool(intent.get("reduce_only", False))
        if kill_switch_active and not is_reduce_only:
            return {
                "allowed": False,
                "size_scale": 0.0,
                "blocked_by": "kernel.kill_switch",
                "reasons": ["KILL_SWITCH active: opening new exposure is blocked by immutable kernel"],
            }

        scale = 1.0
        reasons: list[str] = []
        for plugin in self.by_kind(PluginKind.RISK_HOOK, enabled_only=True):
            pid = plugin.manifest.plugin_id
            try:
                dec: RiskHookDecision = plugin.evaluate_risk(dict(intent))
            except Exception as err:  # noqa: BLE001
                self._errors[pid] = f"risk_hook:{type(err).__name__}: {err}"
                return {
                    "allowed": False,
                    "size_scale": 0.0,
                    "blocked_by": pid,
                    "reasons": [f"Fail-Closed: risk hook {pid} raised {type(err).__name__}: {err}"],
                }
            if dec.action == "REJECT":
                return {
                    "allowed": False,
                    "size_scale": 0.0,
                    "blocked_by": pid,
                    "reasons": [dec.reason or f"Rejected by {pid}"],
                }
            if dec.action == "TIGHTEN":
                scale = min(scale, max(0.0, min(1.0, float(dec.size_scale))))
                if dec.reason:
                    reasons.append(f"[{pid}] {dec.reason}")
        return {"allowed": True, "size_scale": round(scale, 4), "blocked_by": "", "reasons": reasons}

    def collect_mcp_tools(self, *, reserved_names: set[str] | frozenset[str] = frozenset()) -> list[dict[str, Any]]:
        """收集所有已启用外部/内置插件动态注册的 MCP 扩展工具（单插件故障隔离）。"""
        out: list[dict[str, Any]] = []
        seen: set[str] = set(reserved_names)
        with self._lock:
            items = [(pid, p) for pid, p in sorted(self._plugins.items()) if self._enabled.get(pid, False)]
        for pid, plugin in items:
            try:
                specs = plugin.register_mcp_tools() or []
            except Exception as err:  # noqa: BLE001
                self._errors[pid] = f"mcp_tools:{type(err).__name__}: {err}"
                logger.warning("Plugin %s failed registering MCP tools: %s", pid, err)
                continue
            for spec in specs:
                if not isinstance(spec, PluginToolSpec):
                    continue
                tname = str(spec.name).strip()
                if not tname or tname in seen:
                    continue
                seen.add(tname)
                out.append({
                    "name": tname,
                    "tier": int(spec.tier),
                    "description": str(spec.description),
                    "inputSchema": dict(spec.input_schema or {"type": "object", "properties": {}}),
                    "plugin_id": pid,
                    "source": f"plugin:{pid}",
                    "handler": spec.handler,
                })
        return out


def register_builtin_plugins(registry: HarnessRegistry) -> None:
    """将 PrismQuant 核心内置能力统一注册进微内核插件目录。"""
    builtins = [
        PluginManifest(
            plugin_id="builtin.venue.binance",
            name="Binance Spot & USD-M Perpetuals",
            version="0.11.0",
            kind=PluginKind.VENUE_ADAPTER,
            description="7x24 Binance public/private REST & RFC 6455 TLS WebSocket adapter",
            permissions=("network:exchange", "market:read", "execution:paper_or_live"),
            builtin=True,
        ),
        PluginManifest(
            plugin_id="builtin.venue.bybit",
            name="Bybit V5 Linear & Spot",
            version="0.11.0",
            kind=PluginKind.VENUE_ADAPTER,
            description="Bybit V5 unified trading account adapter with honest UTA margin telemetry",
            permissions=("network:exchange", "market:read", "execution:paper_or_live"),
            builtin=True,
        ),
        PluginManifest(
            plugin_id="builtin.venue.okx",
            name="OKX V5 Swap & Spot",
            version="0.11.0",
            kind=PluginKind.VENUE_ADAPTER,
            description="OKX V5 perpetual swap & spot adapter",
            permissions=("network:exchange", "market:read", "execution:paper_or_live"),
            builtin=True,
        ),
        PluginManifest(
            plugin_id="builtin.compute.governor",
            name="Hardware Budget Governor (CPU/GPU)",
            version="0.11.0",
            kind=PluginKind.COMPUTE_BACKEND,
            description="Throttled multi-core CPU & VRAM-guarded CUDA/MPS math accelerator",
            permissions=("compute:cpu", "compute:gpu_guarded"),
            builtin=True,
        ),
        PluginManifest(
            plugin_id="builtin.strategy.alpha_x",
            name="Alpha-X Multi-Regime Derivatives Engine",
            version="0.11.0",
            kind=PluginKind.STRATEGY_OPERATOR,
            description="Multi-timeframe squeeze/reversion/carry router with two-stage protection",
            permissions=("market:read", "paper:write"),
            builtin=True,
        ),
        PluginManifest(
            plugin_id="builtin.channel.mcp",
            name="Universal AI Agent MCP Bridge",
            version="0.11.0",
            kind=PluginKind.AGENT_CHANNEL,
            description="Standard JSON-RPC 2.0 MCP server for Antigravity, Claude Code, Cursor, Codex, OpenCode, OpenClaw, Hermes, Pi, DeepSeek Harness, ZCode, WorkBuddy, Qoder & Kimi Code",
            permissions=("agent:tier0_read", "agent:tier1_paper_optin", "agent:tier2_proposal_only"),
            builtin=True,
        ),
    ]
    for mf in builtins:
        registry.register(_BuiltinPlugin(mf))
