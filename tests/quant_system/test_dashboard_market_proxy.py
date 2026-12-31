"""隔离验证看板的行情、补数和探测通道只连接指定代理。"""

import socket
import urllib.error

import pytest


@pytest.fixture
def offline(tmp_path, monkeypatch):
    pin = tmp_path / "market.pin"
    pin.write_text("http://127.0.0.1:32456")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    monkeypatch.setenv("NO_PROXY", "*")
    calls = []

    def reject(address, *args, **kwargs):
        calls.append(address)
        raise ConnectionRefusedError("模拟代理离线")

    monkeypatch.setattr(socket, "create_connection", reject)
    return calls


def test_market_readers_cannot_inherit_system_bypass(offline):
    from quant_system.altdata import pit_non_kline_sync
    from quant_system.prism_core.alpha_x import pure_math_cta_crypto
    from quant_system.research_os import crypto_pit_universe, data_warehouse, footprint_engine

    for read in (
        crypto_pit_universe._http_get_bytes,
        data_warehouse._http_get_json,
        footprint_engine._http_get_json,
        pure_math_cta_crypto._http_get_json,
        pit_non_kline_sync._default_http_get_text,
    ):
        with pytest.raises(urllib.error.URLError):
            read("https://market.invalid/")
    assert offline == [("127.0.0.1", 32456)] * 5


def test_filing_readers_cannot_inherit_system_bypass(offline, tmp_path, monkeypatch):
    from quant_system.altdata import pit_non_kline_sync, sec_8k_reader, sec_event_extractor

    monkeypatch.setattr(sec_8k_reader, "resolve_sec_user_agent", lambda: "test")
    monkeypatch.setattr(sec_8k_reader, "resolve_ticker_cik", lambda _: "0000000001")
    monkeypatch.setattr(sec_8k_reader, "throttle_sec_request", lambda: None)
    for sync in (pit_non_kline_sync.sync_sec_edgar_pit_to_warehouse,
                 sec_event_extractor.sync_sec_structured_events_to_warehouse):
        sync(symbols=["TEST"], db_path=tmp_path / "mock.duckdb")
    assert offline == [("127.0.0.1", 32456)] * 2


def test_certificate_and_time_probes_never_fall_back(offline, tmp_path):
    from quant_system.security.host_sentinel import HostSecuritySentinel

    sentinel = HostSecuritySentinel(pin_store_path=tmp_path / "test.json")
    for proxy in (None, "", "http://127.0.0.1:32457"):
        report = sentinel.inspect_tls_endpoint("market.invalid", proxy_url=proxy)
        assert not report["connected"]
    sentinel.inspect_host_posture(workspace_root=tmp_path, secrets_dir=tmp_path, check_network_clock=True)
    assert offline == [("127.0.0.1", 32456)] * 3
    (tmp_path / "market.pin").unlink()
    assert not sentinel.inspect_tls_endpoint("market.invalid")["connected"]
    assert len(offline) == 3


def test_tun_config_is_loopback_only(tmp_path, monkeypatch):
    from quant_system.net.market_proxy import external_proxy

    pin = tmp_path / "tunnel.pin"
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    pin.write_text("tun://Meta:8772")
    from quant_system.net import market_proxy as module
    monkeypatch.setattr(module, "tunnel_ready", lambda port: False, raising=False)
    with pytest.raises(ConnectionError):
        external_proxy("https://api.binance.com")
    monkeypatch.setattr(module, "tunnel_ready", lambda port: port == 8772)
    assert external_proxy("https://api.binance.com") == "http://127.0.0.1:8772"
    assert external_proxy("http://127.0.0.1:8771") == ""
    for invalid in ("tun://WLAN:8772", "tun://Meta:01234", "tun://Meta:23", "tun://Meta:99999"):
        pin.write_text(invalid)
        with pytest.raises(ConnectionError):
            external_proxy("https://api.binance.com")


def test_local_redirect_cannot_escape_proxy(monkeypatch):
    from quant_system.venues.base import open_url_live
    from http.server import HTTPServer, BaseHTTPRequestHandler
    from threading import Thread

    class Redirect(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", "https://market.invalid/")
            self.end_headers()

    with HTTPServer(("127.0.0.1", 0), Redirect) as server:
        th = Thread(target=server.handle_request, daemon=True)
        th.start()
        with pytest.raises(urllib.error.HTTPError) as exc:
            open_url_live(f"http://127.0.0.1:{server.server_port}/", timeout=2)
        assert exc.value.code == 302
        th.join(timeout=2)
