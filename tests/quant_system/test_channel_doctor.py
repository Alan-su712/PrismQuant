# -*- coding: utf-8 -*-
"""渠道连通性自检（channel_doctor）的判定逻辑与输出格式测试。"""

from __future__ import annotations

import pytest

from quant_system.net.channel_doctor import (
    ProbeResult,
    ProbeTarget,
    format_report_text,
    mask_proxy_url,
    parse_custom_targets,
    run_channel_doctor,
)

TARGET = ProbeTarget(name="binance_spot", host="api.binance.com", port=443, path="/api/v3/ping")


@pytest.fixture(autouse=True)
def strict_proxy(tmp_path, monkeypatch):
    pin = tmp_path / "strict.pin"
    pin.write_text("http://127.0.0.1:33212")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))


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


def test_proxy_451_does_not_probe_direct():
    seen = []

    def restricted(_, proxy, timeout):
        seen.append(proxy)
        return ProbeResult(False, 20.0, status=451)

    report = run_channel_doctor(
        targets=[TARGET], proxy_url="http://127.0.0.1:7890",
        probe_direct_fn=lambda *_: pytest.fail("禁止直连"), probe_proxy_fn=restricted,
    )
    assert seen == ["http://127.0.0.1:33212"]
    row = report["rows"][0]
    assert row["verdict"] == "proxy_geo_blocked"
    assert not row["direct"]["ok"] and "建议直连" not in row["advice_zh"]


def test_disabling_proxy_probe_cannot_start_direct_probe():
    report = run_channel_doctor(
        targets=[TARGET], proxy_url="", include_proxy=False,
        probe_direct_fn=lambda *_: pytest.fail("禁止直连"),
        probe_proxy_fn=lambda *_: pytest.fail("已禁用代理探测"),
    )
    row = report["rows"][0]
    assert row["verdict"] == "not_probed"
    assert row["proxy"] is None and not row["direct"]["ok"]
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
