# -*- coding: utf-8 -*-
"""渠道连通性自检（channel_doctor）的判定逻辑与输出格式测试。"""

from __future__ import annotations

from quant_system.net.channel_doctor import (
    ProbeResult,
    ProbeTarget,
    format_report_text,
    mask_proxy_url,
    parse_custom_targets,
    run_channel_doctor,
)

TARGET = ProbeTarget(name="binance_spot", host="api.binance.com", port=443, path="/api/v3/ping")


def _doctor(monkeypatch, direct: ProbeResult, proxied: ProbeResult | None, **kwargs):
    monkeypatch.setattr(
        "quant_system.net.channel_doctor._system_proxy_info",
        lambda: {"effective_proxy": "http://127.0.0.1:7890", "local_port_reachable": True},
    )
    return run_channel_doctor(
        targets=[TARGET],
        proxy_url="http://127.0.0.1:7890",
        timeout=1.0,
        probe_direct_fn=lambda t, to: direct,
        probe_proxy_fn=lambda t, p, to: proxied or ProbeResult(False, 1.0, error="n/a"),
        **kwargs,
    )


def test_verdict_proxy_required(monkeypatch):
    report = _doctor(monkeypatch, ProbeResult(False, 10.0, error="TimeoutError"), ProbeResult(True, 20.0, status=200))
    row = report["rows"][0]
    assert row["verdict"] == "proxy_required"
    assert row["proxy"]["ok"] is True
    assert "需走代理" in row["advice_zh"]
    assert report["counts"]["proxy_required"] == 1


def test_verdict_proxy_geo_blocked(monkeypatch):
    report = _doctor(monkeypatch, ProbeResult(False, 10.0, error="TimeoutError"), ProbeResult(True, 20.0, status=451))
    row = report["rows"][0]
    assert row["verdict"] == "proxy_geo_blocked"
    assert "451" in row["advice_zh"]


def test_verdict_direct_only_proxy_451(monkeypatch):
    report = _doctor(monkeypatch, ProbeResult(True, 8.0, status=401), ProbeResult(False, 20.0, status=451))
    assert report["rows"][0]["verdict"] == "direct_only_proxy_451"


def test_verdict_ok_and_no_proxy(monkeypatch):
    monkeypatch.setattr(
        "quant_system.net.channel_doctor._system_proxy_info",
        lambda: {"effective_proxy": "", "local_port_reachable": None},
    )
    report = run_channel_doctor(
        targets=[TARGET],
        proxy_url="",
        timeout=1.0,
        include_proxy=False,
        probe_direct_fn=lambda t, to: ProbeResult(True, 8.0, status=200),
        probe_proxy_fn=lambda t, p, to: ProbeResult(False, 1.0, error="n/a"),
    )
    row = report["rows"][0]
    assert row["verdict"] == "ok"
    assert row["proxy"] is None
    assert report["proxy_used"] == ""


def test_verdict_blocked_both(monkeypatch):
    report = _doctor(monkeypatch, ProbeResult(False, 10.0, error="TimeoutError"), ProbeResult(False, 20.0, error="ProxyError"))
    assert report["rows"][0]["verdict"] == "blocked_both"


def test_mask_proxy_url_hides_credentials():
    assert mask_proxy_url("http://user:p%40ss@127.0.0.1:7890") == "http://***:***@127.0.0.1:7890"
    assert mask_proxy_url("http://127.0.0.1:7890") == "http://127.0.0.1:7890"
    assert mask_proxy_url("") == ""


def test_parse_custom_targets():
    targets = parse_custom_targets(["api.binance.com:443", "example.com", ""])
    assert [t.host for t in targets] == ["api.binance.com", "example.com"]
    assert targets[0].port == 443
    assert targets[1].port == 443


def test_format_report_text_contains_summary(monkeypatch):
    report = _doctor(monkeypatch, ProbeResult(False, 10.0, error="TimeoutError"), ProbeResult(True, 20.0, status=200))
    text = format_report_text(report)
    assert "channel-doctor" in text
    assert "binance_spot" in text
    assert "需代理" in text
    assert "渠道" in "\n".join(report["recommendations_zh"]) or report["recommendations_zh"]
