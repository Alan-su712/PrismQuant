"""按域名分流的代理路由（opt-in：默认无规则 = 完全沿用现有系统/运行时代理行为）。

目的：解决「币安必须走代理、嘉信/Yahoo 直连更稳」这类混合网络需求。
规则来源（优先级从高到低）：

1. 环境变量 ``PRISMQUANT_PROXY_RULES``，形如::

       api.schwabapi.com=direct;*.yahoo.com=proxy;*.binance.com=proxy

2. 规则文件（存在即读取）::

       .runtime/proxy_rules.json        # {"rules": ["api.schwabapi.com=direct", ...]}
       .prismquant/proxy_rules.json

模式只有两种：``direct``（强制直连，不读系统代理）与 ``proxy``（强制使用
runtime_config.http_proxy_url，未配置时回退系统代理）。
没有匹配规则时返回 ``None``，调用方保持原有行为不变。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path

ENV_PROXY_RULES = "PRISMQUANT_PROXY_RULES"
RULES_FILE_CANDIDATES: tuple[Path, ...] = (
    Path(".runtime") / "proxy_rules.json",
    Path(".prismquant") / "proxy_rules.json",
)
_CACHE_TTL_S = 5.0
_RULES_CACHE_LOCK = threading.Lock()
_RULES_CACHE: tuple[str, float, tuple[ProxyRule, ...]] = ("", 0.0, ())


@dataclass(frozen=True)
class ProxyRule:
    """单条域名规则。pattern 支持精确域名、``*.example.com`` 后缀与 ``*``（全匹配）。"""

    pattern: str
    mode: str

    def matches(self, host: str) -> bool:
        h = _norm_host(host)
        if not h:
            return False
        p = self.pattern
        if p == "*":
            return True
        if p.startswith("*."):
            return h.endswith(p[1:]) and h != p[2:]
        return h == p

    def score(self, host: str) -> int:
        p = self.pattern
        if p == "*":
            return 0
        if p.startswith("*."):
            return len(p)
        return 10_000 + len(p)


@dataclass(frozen=True)
class ProxyRoute:
    """一次路由决策结果。mode 取值 direct / proxy。"""

    mode: str
    matched_rule: str = ""
    proxy_url: str = ""


def _norm_host(host: str) -> str:
    return str(host or "").strip().lower().rstrip(".")


def parse_rule(text: str) -> ProxyRule | None:
    """解析 ``pattern=mode`` 单条规则；非法返回 None。"""
    raw = str(text or "").strip()
    if not raw or raw.startswith("#"):
        return None
    if "=" not in raw:
        return None
    pattern, mode = raw.split("=", 1)
    pattern = _norm_host(pattern)
    mode = mode.strip().lower()
    if not pattern or mode not in {"direct", "proxy"}:
        return None
    return ProxyRule(pattern=pattern, mode=mode)


def parse_rules(raw: str | list[str] | tuple[str, ...] | None) -> list[ProxyRule]:
    """解析多条规则（分号/换行分隔，也接受已拆好的列表）。"""
    if raw is None:
        return []
    items: list[str]
    if isinstance(raw, str):
        items = []
        for line in raw.replace("\r", "\n").split("\n"):
            items.extend(part for part in line.split(";"))
    else:
        items = [str(x) for x in raw]
    rules: list[ProxyRule] = []
    seen: set[str] = set()
    for item in items:
        rule = parse_rule(item)
        if rule is None or rule.pattern in seen:
            continue
        seen.add(rule.pattern)
        rules.append(rule)
    return rules


def _rules_file_text() -> str:
    for path in RULES_FILE_CANDIDATES:
        try:
            if path.is_file():
                return path.read_text(encoding="utf-8")
        except OSError:
            continue
    return ""


def load_proxy_rules() -> list[ProxyRule]:
    """读取规则（环境变量优先，其次规则文件），5 秒 TTL 缓存。"""
    global _RULES_CACHE
    env_raw = str(os.environ.get(ENV_PROXY_RULES) or "").strip()
    file_raw = "" if env_raw else _rules_file_text()
    cache_key = f"env:{env_raw}|file:{file_raw}"
    now = time.monotonic()
    with _RULES_CACHE_LOCK:
        key, ts, cached = _RULES_CACHE
        if key == cache_key and (now - ts) < _CACHE_TTL_S:
            return list(cached)
    rules = parse_rules(env_raw or file_raw)
    with _RULES_CACHE_LOCK:
        _RULES_CACHE = (cache_key, now, tuple(rules))
    return rules


def load_proxy_rules_from_file(path: str | Path) -> list[ProxyRule]:
    """显式读取规则文件（JSON：{"rules": [...]} / 列表 / 纯文本），供测试与工具使用。"""
    p = Path(path)
    raw = p.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return parse_rules(raw)
    if isinstance(data, dict):
        return parse_rules(data.get("rules") or data.get("proxy_rules") or [])
    if isinstance(data, list):
        return parse_rules([str(x) for x in data])
    return []


def match_proxy_rule(rules: list[ProxyRule] | tuple[ProxyRule, ...], host: str) -> ProxyRule | None:
    """最长匹配优先；精确域名优先于同长度通配。"""
    best: ProxyRule | None = None
    best_score = -1
    for rule in rules:
        if not rule.matches(host):
            continue
        score = rule.score(host)
        if score > best_score:
            best, best_score = rule, score
    return best


def _resolve_proxy_for_rules() -> str:
    """规则要求走代理时使用的代理地址：运行时配置优先，否则系统代理。"""
    try:
        from quant_system.runtime_config import load_runtime_config

        custom = str(load_runtime_config().http_proxy_url or "").strip()
        if custom:
            return custom
    except Exception:  # noqa: BLE001
        pass
    try:
        proxies = urllib.request.getproxies() or {}
        return str(proxies.get("https") or proxies.get("http") or "").strip()
    except Exception:  # noqa: BLE001
        return ""


def resolve_proxy_route(target_url: str) -> ProxyRoute | None:
    """返回目标 URL 的代理路由；无匹配规则时返回 None（调用方保持旧行为）。

    direct 规则总是返回 ``ProxyRoute("direct")``；proxy 规则即使当前没有可用代理，
    也返回 ``ProxyRoute("proxy", proxy_url="")``，让调用方决定是否回退系统逻辑。
    """
    try:
        parsed = urllib.parse.urlparse(str(target_url or "").strip())
        host = _norm_host(parsed.hostname or "")
    except Exception:  # noqa: BLE001
        host = ""
    if not host:
        return None
    rule = match_proxy_rule(load_proxy_rules(), host)
    if rule is None:
        return None
    if rule.mode == "direct":
        return ProxyRoute(mode="direct", matched_rule=rule.pattern)
    return ProxyRoute(mode="proxy", matched_rule=rule.pattern, proxy_url=_resolve_proxy_for_rules())


def clear_rule_cache() -> None:
    """清空规则缓存（测试与设置变更后调用）。"""
    global _RULES_CACHE
    with _RULES_CACHE_LOCK:
        _RULES_CACHE = ("", 0.0, ())
