"""PrismQuant Microkernel Plugin Harness（微内核插件宿主与开放式扩展协议）。"""

from quant_system.harness.loader import (
    default_workspace_plugins_dir,
    discover_and_load_plugins,
    scaffold_plugin,
)
from quant_system.harness.protocols import (
    PluginContext,
    PluginKind,
    PluginManifest,
    PluginToolSpec,
    PrismPlugin,
    RiskHookDecision,
)
from quant_system.harness.registry import HarnessRegistry, register_builtin_plugins

__all__ = [
    "HarnessRegistry",
    "PluginContext",
    "PluginKind",
    "PluginManifest",
    "PluginToolSpec",
    "PrismPlugin",
    "RiskHookDecision",
    "default_workspace_plugins_dir",
    "discover_and_load_plugins",
    "register_builtin_plugins",
    "scaffold_plugin",
]
