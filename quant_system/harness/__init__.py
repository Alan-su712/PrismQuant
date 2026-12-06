"""PrismQuant Microkernel Plugin Harness（微内核插件宿主与开放式扩展协议）。"""

from quant_system.harness.loader import (
    DEFAULT_USER_PLUGIN_PERMISSIONS,
    KNOWN_PLUGIN_PERMISSIONS,
    PLUGIN_PERMISSIONS_ENV,
    default_workspace_plugins_dir,
    discover_and_load_plugins,
    plugin_security_report,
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
    "DEFAULT_USER_PLUGIN_PERMISSIONS",
    "KNOWN_PLUGIN_PERMISSIONS",
    "PLUGIN_PERMISSIONS_ENV",
    "HarnessRegistry",
    "PluginContext",
    "PluginKind",
    "PluginManifest",
    "PluginToolSpec",
    "PrismPlugin",
    "RiskHookDecision",
    "default_workspace_plugins_dir",
    "discover_and_load_plugins",
    "plugin_security_report",
    "register_builtin_plugins",
    "scaffold_plugin",
]
