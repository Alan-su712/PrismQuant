"""网络诊断与按域名代理路由工具（纯标准库，无第三方依赖）。"""

from __future__ import annotations

from quant_system.net.proxy_router import (
    ENV_PROXY_RULES,
    ProxyRoute,
    ProxyRule,
    load_proxy_rules,
    match_proxy_rule,
    parse_rule,
    parse_rules,
    resolve_proxy_route,
)

__all__ = [
    "ENV_PROXY_RULES",
    "ProxyRoute",
    "ProxyRule",
    "load_proxy_rules",
    "match_proxy_rule",
    "parse_rule",
    "parse_rules",
    "resolve_proxy_route",
]
