"""PrismQuant Microkernel Plugin Harness 协议定义（一切皆插件，内核守底线）。"""

from __future__ import annotations

from abc import ABC
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Callable


class PluginKind(str, Enum):
    DATA_FEED = "data_feed"
    VENUE_ADAPTER = "venue_adapter"
    COMPUTE_BACKEND = "compute_backend"
    STRATEGY_OPERATOR = "strategy_operator"
    RISK_HOOK = "risk_hook"
    AGENT_CHANNEL = "agent_channel"


@dataclass(frozen=True)
class PluginManifest:
    plugin_id: str
    name: str
    version: str
    kind: PluginKind
    description: str
    permissions: tuple[str, ...] = ()
    config_schema: dict[str, Any] = field(default_factory=dict)
    builtin: bool = False
    enabled_by_default: bool = True
    author: str = ""
    source: str = "builtin"  # "builtin" | "workspace_plugins" | "user_plugins" | "entry_point"
    source_path: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["kind"] = self.kind.value
        return d


@dataclass(frozen=True)
class PluginToolSpec:
    """开发者插件动态注册到 MCP Server / 看板 Agent 工具台的扩展工具声明。

    安全红线：外部插件工具仅允许 Tier 0（只读研投）或 Tier 1（模拟盘调参），
    物理禁止外部插件越权声明 Tier 2 实盘执行权限。
    """

    name: str
    description: str
    input_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]
    tier: int = 0

    def __post_init__(self) -> None:
        clean = str(self.name or "").strip()
        if not clean:
            raise ValueError("PluginToolSpec.name must not be empty")
        if int(self.tier) not in {0, 1}:
            raise ValueError("PluginToolSpec.tier must be 0 (read-only) or 1 (paper-write)")


@dataclass(frozen=True)
class RiskHookDecision:
    """风控插件决策：仅允许放行、收紧仓位/杠杆或拒单，严禁绕过内核 KILL_SWITCH。"""

    action: str  # "ALLOW" | "TIGHTEN" | "REJECT"
    reason: str = ""
    size_scale: float = 1.0  # 仅允许 <= 1.0，物理禁止插件放大风险

    def __post_init__(self) -> None:
        act = str(self.action or "ALLOW").upper()
        if act not in {"ALLOW", "TIGHTEN", "REJECT"}:
            raise ValueError(f"Invalid RiskHookDecision action: {self.action}")
        if self.size_scale > 1.0 or self.size_scale < 0.0:
            raise ValueError("RiskHookDecision.size_scale must be within [0.0, 1.0]")


@dataclass
class PluginContext:
    """暴露给插件的受控宿主上下文（不含绕过内核门禁的能力）。"""

    runtime_config: Any
    plugin_config: dict[str, Any] = field(default_factory=dict)
    kernel_version: str = "0.11.0"


class PrismPlugin(ABC):
    """所有 PrismQuant 插件的统一基类。"""

    manifest: PluginManifest

    def on_load(self, ctx: PluginContext) -> None:
        self._ctx = ctx

    def on_unload(self) -> None:
        return None

    def health(self) -> dict[str, Any]:
        return {"ok": True, "plugin_id": self.manifest.plugin_id}

    def evaluate_risk(self, intent: dict[str, Any]) -> RiskHookDecision:
        """仅 RISK_HOOK 类型插件实现：对下单意图做额外风控拦截或减仓。"""
        return RiskHookDecision(action="ALLOW")

    def compute_signal(self, context: dict[str, Any]) -> dict[str, Any]:
        """仅 STRATEGY_OPERATOR 类型插件实现：返回自定义因子/权重或研究信号快照。"""
        return {"ok": True, "plugin_id": self.manifest.plugin_id, "signals": {}}

    def register_mcp_tools(self) -> list[PluginToolSpec]:
        """任意插件均可动态注册供本地 AI Agent（Claude Code / Cursor / Antigravity 等）调用的 MCP 工具。"""
        return []
