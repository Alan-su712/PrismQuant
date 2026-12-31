# -*- coding: utf-8 -*-
"""按域名代理分流（proxy_router）的规则解析、匹配与接线测试。"""

from __future__ import annotations

import json
from pathlib import Path

from quant_system.net import proxy_router as pr


def _clear_env(monkeypatch):
    monkeypatch.delenv(pr.ENV_PROXY_RULES, raising=False)
    monkeypatch.setenv("PRISMQUANT_PROXY_RULES", "")


def test_parse_rule_and_parse_rules():
    assert pr.parse_rule("api.schwabapi.com=direct").mode == "direct"
    assert pr.parse_rule(" *.binance.com = PROXY ").pattern == "*.binance.com"
    assert pr.parse_rule("foo") is None
    assert pr.parse_rule("foo=bar") is None
    assert pr.parse_rule("=direct") is None
    assert pr.parse_rule("# comment") is None
    rules = pr.parse_rules("api.schwabapi.com=direct;*.binance.com=proxy\n# x\nbad")
    assert [(r.pattern, r.mode) for r in rules] == [
        ("api.schwabapi.com", "direct"),
        ("*.binance.com", "proxy"),
    ]


def test_match_rule_longest_and_exact_priority():
    rules = pr.parse_rules("*.binance.com=proxy;fapi.binance.com=direct;*")
    assert pr.match_proxy_rule(rules, "fapi.binance.com").mode == "direct"
    assert pr.match_proxy_rule(rules, "api.binance.com").mode == "proxy"
    assert pr.match_proxy_rule(rules, "example.com") is None  # 单独的 * 非法，被忽略


def test_catch_all_rule():
    rules = pr.parse_rules("*=proxy")
    assert pr.match_proxy_rule(rules, "anything.example.com").mode == "proxy"


def test_load_rules_from_json_file(tmp_path: Path):
    path = tmp_path / "proxy_rules.json"
    path.write_text(json.dumps({"rules": ["api.schwabapi.com=direct", "*.yahoo.com=proxy"]}), encoding="utf-8")
    rules = pr.load_proxy_rules_from_file(path)
    assert [(r.pattern, r.mode) for r in rules] == [
        ("api.schwabapi.com", "direct"),
        ("*.yahoo.com", "proxy"),
    ]
    plain = tmp_path / "rules.txt"
    plain.write_text("# comment\n*.binance.com=proxy\n", encoding="utf-8")
    assert [r.pattern for r in pr.load_proxy_rules_from_file(plain)] == ["*.binance.com"]


def test_resolve_proxy_route_direct_and_none(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv(pr.ENV_PROXY_RULES, "api.schwabapi.com=direct")
    pr.clear_rule_cache()
    route = pr.resolve_proxy_route("https://api.schwabapi.com/trader/v1/accounts")
    assert route is not None and route.mode == "direct" and route.matched_rule == "api.schwabapi.com"
    assert pr.resolve_proxy_route("https://example.com/x") is None
    assert pr.resolve_proxy_route("not-a-url") is None


def test_resolve_proxy_route_uses_runtime_proxy(monkeypatch):
    _clear_env(monkeypatch)
    monkeypatch.setenv(pr.ENV_PROXY_RULES, "*.binance.com=proxy")
    pr.clear_rule_cache()
    monkeypatch.setattr(pr, "_resolve_proxy_for_rules", lambda: "http://127.0.0.1:7890")
    route = pr.resolve_proxy_route("https://fapi.binance.com/fapi/v1/ping")
    assert route is not None and route.mode == "proxy"
    assert route.proxy_url == "http://127.0.0.1:7890"


def test_strict_proxy_overrides_rules_and_system(tmp_path, monkeypatch):
    from quant_system.venues import base

    _clear_env(monkeypatch)
    monkeypatch.setattr(base.urllib.request, "getproxies", lambda: {"https": "http://127.0.0.1:9"})
    pin = tmp_path / "proxy.pin"
    proxy = "http://127.0.0.1:32345"
    pin.write_text(proxy)
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    expected = {"http": proxy, "https": proxy}

    monkeypatch.setenv(pr.ENV_PROXY_RULES, "api.schwabapi.com=direct")
    pr.clear_rule_cache()
    assert base._resolve_live_proxies("https://api.schwabapi.com") == expected

    monkeypatch.setattr(pr, "_resolve_proxy_for_rules", lambda: "http://127.0.0.1:7891")
    monkeypatch.setenv(pr.ENV_PROXY_RULES, "*.binance.com=proxy")
    pr.clear_rule_cache()
    assert base._resolve_live_proxies("https://api.binance.com/api/v3/time") == expected

    monkeypatch.setenv(pr.ENV_PROXY_RULES, "")
    pr.clear_rule_cache()
    assert base._resolve_live_proxies("https://unmatched.example.com") == expected
