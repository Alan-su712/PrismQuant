"""桌面行情仅允许由用户确认的本机隧道，禁止继承系统绕过列表。"""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit


def read_pin() -> str:
    configured = os.environ.get("PRISMQUANT_MARKET_PROXY_FILE")
    if configured is None:
        if os.name != "nt" or not os.environ.get("LOCALAPPDATA"):
            raise ConnectionError("未指定行情代理")
        configured = str(Path(os.environ["LOCALAPPDATA"]) / "PrismQuant" / "market-proxy.pin")
    try:
        return Path(configured).read_text("ascii").strip()
    except (OSError, UnicodeError):
        raise ConnectionError("行情代理未指定或无法读取") from None


def tunnel_port(raw: str) -> int:
    tunnel = re.fullmatch(r"tun://Meta:([1-9][0-9]{3,4})", raw)
    return int(tunnel[1]) if tunnel and 1024 <= int(tunnel[1]) <= 65535 else 0


def tunnel_ready(port: int) -> bool:
    if os.name != "nt":
        return False
    import ctypes

    kernel = ctypes.windll.kernel32
    kernel.OpenEventW.restype = ctypes.c_void_p
    handle = kernel.OpenEventW(0x100000, False, rf"Local\PrismQuant.Meta.{port}")
    if handle:
        kernel.CloseHandle(ctypes.c_void_p(handle))
        return True
    return False


def market_proxy() -> str:
    raw = read_pin()
    if port := tunnel_port(raw):
        if not tunnel_ready(port):
            raise ConnectionError("虚拟网卡行情通道未就绪")
        return f"http://127.0.0.1:{port}"
    if not re.fullmatch(r"http://127[.]0[.]0[.]1:[1-9][0-9]{0,4}", raw) or int(raw.rsplit(":", 1)[1]) > 65535:
        raise ConnectionError("行情代理入口无效")
    return raw


def external_proxy(url: str) -> str:
    if urlsplit(url).hostname in {"127.0.0.1", "localhost", "::1"}:
        return ""
    return market_proxy()


def public_bytes(url: str, timeout: float, headers: dict, maximum: int) -> bytes:
    from quant_system.venues.base import _get_httpx_pool, _resolve_live_proxies

    proxy = _resolve_live_proxies(url).get(urlsplit(url).scheme, "")
    client = _get_httpx_pool(proxy, None)
    if client is None:
        raise ConnectionError("行情连接池不可用")
    with client.stream("GET", url, headers=headers, timeout=timeout) as response:
        response.raise_for_status()
        raw = bytearray()
        for part in response.iter_bytes():
            if len(raw) + len(part) > maximum:
                raise ValueError("行情响应体积超限")
            raw.extend(part)
    if (current := external_proxy(url)) and current != proxy:
        raise ConnectionError("行情代理已切换")
    return bytes(raw)
