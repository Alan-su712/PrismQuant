"""关闭/切换本机代理后无缝直连恢复、僵死 Keep-Alive 连接池自动淘汰与 80ms 死代理剔除测试。"""

from __future__ import annotations

import socket
from types import SimpleNamespace

import httpx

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


def test_switching_proxy_off_clears_stale_httpx_pools(monkeypatch) -> None:
    """当代理从开启切换为关闭时，应立刻回收全部旧 httpx 连接池（防止半开 TUN/代理 Socket 挂死）。"""
    vbase.close_all_http_pools()
    closed_flags: list[str] = []

    class _DummyPool:
        def __init__(self, label: str) -> None:
            self.label = label

        def close(self) -> None:
            closed_flags.append(self.label)

    # 先模拟进程处于开代理态，并存在旧代理池与旧直连池
    vbase._PROXY_CACHE_TS = 1.0
    vbase._PROXY_CACHE_FN = vbase.urllib.request.getproxies
    vbase._PROXY_CACHE_VALUE = {"http": "http://127.0.0.1:7890", "https": "http://127.0.0.1:7890"}
    with vbase._HTTPX_POOL_LOCK:
        vbase._HTTPX_POOLS[("http://127.0.0.1:7890", ("default_hardened", True, 2))] = _DummyPool("proxy_pool")
        vbase._HTTPX_POOLS[("", ("default_hardened", True, 2))] = _DummyPool("stale_direct_pool")

    # 模拟用户关掉了系统代理（缓存过期重新解析返回空）
    monkeypatch.setattr("quant_system.runtime_config.load_runtime_config", lambda: SimpleNamespace(http_proxy_url=""))
    monkeypatch.setattr(vbase.urllib.request, "getproxies", lambda: {})
    vbase._PROXY_CACHE_TS = 0.001

    res = vbase._resolve_live_proxies("https://api.binance.com/api/v3/ping")
    assert res == {}
    # 两个旧池子必须全都被强制关闭回收，彻底消除半开连接挂死
    assert "proxy_pool" in closed_flags
    assert "stale_direct_pool" in closed_flags
    assert len(vbase._HTTPX_POOLS) == 0


def test_httpx_proxy_timeout_auto_evicts_pool_and_falls_back_to_direct(monkeypatch) -> None:
    """代理请求触发 ProxyError / ConnectTimeout 时应淘汰坏池并立即无缝降级直连成功。"""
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

    monkeypatch.setattr(vbase, "_resolve_live_proxies", lambda _u="": {"https": "http://127.0.0.1:7890"})
    monkeypatch.setattr(
        vbase,
        "_get_httpx_pool",
        lambda proxy_url, ssl_ctx: bad_pool if proxy_url else good_pool,
    )
    monkeypatch.setattr(vbase, "_evict_httpx_pool", lambda proxy_url, _ssl: evicted.append(proxy_url or "direct"))

    tx = vbase.make_json_transport(venue_label="Binance", retries=1)
    out = tx("GET", "https://api.binance.com/api/v3/ping", {}, None, 5.0)
    assert out == {"status": "direct_ok"}
    assert calls == ["proxy", "direct"]
    assert "http://127.0.0.1:7890" in evicted
