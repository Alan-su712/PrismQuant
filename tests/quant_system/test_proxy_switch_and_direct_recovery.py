"""严格代理的失效、旧连接池回收与超时隔离测试。"""

from __future__ import annotations

import socket
from types import SimpleNamespace

import httpx
import pytest

import quant_system.venues.base as vbase


def test_dead_local_proxy_is_filtered_in_milliseconds() -> None:
    """本机未监听的死代理端口应在 80ms 探活中被直接过滤，绝不让业务请求去撞死代理。"""
    # 找一个临时空闲端口并立即关闭，确保它是关闭状态
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    dead_port = s.getsockname()[1]
    s.close()

    dead_url = f"http://127.0.0.1:{dead_port}"
    assert vbase._is_local_proxy_reachable(dead_url, probe_timeout=0.05) is False
    filtered = vbase._filter_dead_local_proxies({"http": dead_url, "https": dead_url, "no": "localhost"})
    assert "http" not in filtered
    assert "https" not in filtered
    assert filtered.get("no") == "localhost"


def test_missing_market_binding_never_uses_system_or_direct(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("PRISMQUANT_MARKET_PROXY_FILE", raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("NO_PROXY", "*")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:1")
    with pytest.raises(ConnectionError):
        vbase._resolve_live_proxies("https://api.binance.com/api/v3/ping")
    assert vbase._resolve_live_proxies("http://127.0.0.1:8771/rs/health") == {}


def test_unbound_proxy_fails_closed_and_clears_pools(tmp_path, monkeypatch) -> None:
    pin = tmp_path / "strict.pin"
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    pin.write_text("http://127.0.0.1:7890")
    url = "https://api.binance.com/api/v3/ping"
    vbase.close_all_http_pools()
    closed_flags: list[str] = []

    class _DummyPool:
        def __init__(self, label: str) -> None:
            self.label = label

        def close(self) -> None:
            closed_flags.append(self.label)

    # 先模拟进程处于开代理态，并存在旧代理池与旧直连池
    with vbase._HTTPX_POOL_LOCK:
        vbase._HTTPX_POOLS[("http://127.0.0.1:7890", ("default_hardened", True, 2))] = _DummyPool("proxy_pool")
        vbase._HTTPX_POOLS[("", ("default_hardened", True, 2))] = _DummyPool("stale_direct_pool")

    # 模拟用户关掉了系统代理（缓存过期重新解析返回空）
    monkeypatch.setattr("quant_system.runtime_config.load_runtime_config", lambda: SimpleNamespace(http_proxy_url=""))
    monkeypatch.setattr(vbase.urllib.request, "getproxies", lambda: {})
    assert vbase._resolve_live_proxies(url)["https"] == "http://127.0.0.1:7890"
    pin.unlink()
    with pytest.raises(ConnectionError):
        vbase._resolve_live_proxies(url)
    # 两个旧池子必须全都被强制关闭回收，彻底消除半开连接挂死
    assert "proxy_pool" in closed_flags
    assert "stale_direct_pool" in closed_flags
    assert len(vbase._HTTPX_POOLS) == 0


def test_timeout_evicts_pool_without_direct_retry(tmp_path, monkeypatch) -> None:
    pin = tmp_path / "strict.pin"
    pin.write_text("http://127.0.0.1:7890")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    vbase.close_all_http_pools()
    evicted: list[str] = []
    calls: list[str] = []

    class _FakeResp:
        status_code = 200
        content = b'{"status":"direct_ok"}'
        text = '{"status":"direct_ok"}'

    class _BadProxyPool:
        def request(self, *args, **kwargs):
            calls.append("proxy")
            raise httpx.ConnectTimeout("proxy tunnel timed out")

        def close(self) -> None:
            evicted.append("proxy")

    class _GoodDirectPool:
        def request(self, *args, **kwargs):
            calls.append("direct")
            return _FakeResp()

        def close(self) -> None:
            evicted.append("direct")

    bad_pool = _BadProxyPool()
    good_pool = _GoodDirectPool()

    monkeypatch.setattr(
        vbase,
        "_get_httpx_pool",
        lambda proxy_url, ssl_ctx: bad_pool if proxy_url else good_pool,
    )
    monkeypatch.setattr(vbase, "_evict_httpx_pool", lambda proxy_url, _ssl: evicted.append(proxy_url or "direct"))

    tx = vbase.make_json_transport(venue_label="Binance", retries=1)
    with pytest.raises(vbase.BrokerError):
        tx("GET", "https://api.binance.com/api/v3/ping", {}, None, 5.0)
    assert calls and set(calls) == {"proxy"}
    assert "direct" not in evicted
    assert "http://127.0.0.1:7890" in evicted
