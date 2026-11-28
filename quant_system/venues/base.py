"""五通道统一市场/交易协议 (MarketVenue)、能力声明、符号映射与安全 HTTP 传输底座。"""

from __future__ import annotations

import json
import math
import re
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc

MAX_HTTP_RESPONSE_BYTES = 2_097_152
TransportFn = Callable[[str, str, dict[str, str], bytes | None, float], Any]

_CRYPTO_SEP_RE = re.compile(r"^([A-Z0-9]{2,12})[-/_](USDT|USDC|USD|BTC|ETH)$")
_CRYPTO_CONCAT_RE = re.compile(r"^([A-Z0-9]{2,12})(USDT|USDC)$")


@dataclass(frozen=True)
class VenueCapabilities:
    """交易通道静态能力与风控边界声明。"""

    venue_id: str
    market_track: str  # "us_equity" | "crypto_spot"
    supports_public_quotes_without_key: bool
    supports_fractional_qty: bool = True
    session_24_7: bool = False
    spot_only: bool = True
    qty_decimals: int = 6
    price_decimals: int = 4


def from_venue_symbol(symbol: str, venue_id: str | None = None) -> str:
    """将交易所原生交易对（如 OKX 的 BTC-USDT）统一归一化为内部标准代码（BTCUSDT / SPY）。"""
    del venue_id
    clean = str(symbol or "").strip().upper()
    if not clean:
        return ""
    m = _CRYPTO_SEP_RE.match(clean)
    if m:
        return f"{m.group(1)}{m.group(2)}"
    return clean


def to_venue_symbol(symbol: str, venue_id: str) -> str:
    """将内部标准代码转换为目标通道原生交易对格式（如 OKX: BTCUSDT -> BTC-USDT）。"""
    vid = str(venue_id or "").strip().lower()
    clean = str(symbol or "").strip().upper()
    if not clean:
        return ""
    if vid == "okx":
        m_sep = _CRYPTO_SEP_RE.match(clean)
        if m_sep:
            return f"{m_sep.group(1)}-{m_sep.group(2)}"
        m_cat = _CRYPTO_CONCAT_RE.match(clean)
        if m_cat:
            return f"{m_cat.group(1)}-{m_cat.group(2)}"
        if clean.endswith("USD") and len(clean) > 3 and "-" not in clean:
            return f"{clean[:-3]}-USD"
        return clean
    return from_venue_symbol(clean, vid)


def to_float(value: Any, default: float = 0.0) -> float:
    """安全有限浮点数转换（拒绝 bool、NaN、Inf，兼容字符串数值）。"""
    if isinstance(value, bool) or value is None or value == "":
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def ms_to_utc(raw: Any, fallback: datetime | None = None) -> datetime:
    """将毫秒/秒级时间戳或 ISO 字符串统一转换为 UTC datetime。"""
    fb = ensure_utc(fallback) if fallback is not None else datetime.now(timezone.utc)
    if raw is None or raw == "":
        return fb
    if isinstance(raw, datetime):
        return ensure_utc(raw)
    try:
        val = float(raw)
        if not math.isfinite(val) or val <= 0:
            return fb
        if val > 1e11:
            val /= 1000.0
        return datetime.fromtimestamp(val, tz=timezone.utc)
    except (TypeError, ValueError, OSError):
        pass
    text = str(raw).strip()
    try:
        iso_str = text[:-1] + "+00:00" if text.endswith("Z") else text
        return ensure_utc(datetime.fromisoformat(iso_str))
    except ValueError:
        return fb


def unpack_place_limit_args(*args: Any, **kwargs: Any) -> tuple[str | None, str, str, float, float]:
    """同时兼容 LiveBroker 5 参数 `(account_id, symbol, side, qty, limit_price)` 与直接 4 参数调用。"""
    if len(args) == 5:
        acct, sym, side, qty, price = args
        return (str(acct) if acct else None, str(sym), str(side), float(qty), float(price))
    if len(args) == 4:
        if "limit_price" in kwargs or "price" in kwargs:
            acct, sym, side, qty = args
            price = kwargs.get("limit_price", kwargs.get("price"))
            return (str(acct) if acct else None, str(sym), str(side), float(qty), float(price))
        sym, side, qty, price = args
        acct = kwargs.get("account_id", kwargs.get("account_hash"))
        return (str(acct) if acct else None, str(sym), str(side), float(qty), float(price))
    acct = kwargs.get("account_id", kwargs.get("account_hash"))
    if len(args) >= 1 and "symbol" not in kwargs:
        raise TypeError("place_limit 参数数量无效，期望 (symbol, side, qty, limit_price) 或 (account_id, symbol, side, qty, limit_price)")
    sym = kwargs["symbol"]
    side = kwargs["side"]
    qty = kwargs.get("qty", kwargs.get("quantity"))
    price = kwargs.get("limit_price", kwargs.get("price"))
    if qty is None or price is None:
        raise TypeError("place_limit 缺少 qty 或 limit_price")
    return (str(acct) if acct else None, str(sym), str(side), float(qty), float(price))


def unpack_order_ref_args(*args: Any, **kwargs: Any) -> tuple[str | None, str, str | None]:
    """同时兼容 `(account_id, order_id)`、`(order_id,)` 与显式 `symbol=` 关键字。"""
    symbol = kwargs.get("symbol")
    if len(args) == 3:
        acct, oid, sym = args
        return (str(acct) if acct else None, str(oid), str(sym) if sym else None)
    if len(args) == 2:
        acct, oid = args
        return (str(acct) if acct else None, str(oid), str(symbol) if symbol else None)
    if len(args) == 1:
        if "order_id" in kwargs:
            return (str(args[0]) if args[0] else None, str(kwargs["order_id"]), str(symbol) if symbol else None)
        acct = kwargs.get("account_id", kwargs.get("account_hash"))
        return (str(acct) if acct else None, str(args[0]), str(symbol) if symbol else None)
    if "order_id" in kwargs:
        acct = kwargs.get("account_id", kwargs.get("account_hash"))
        return (str(acct) if acct else None, str(kwargs["order_id"]), str(symbol) if symbol else None)
    raise TypeError("缺少有效的 order_id 参数")


def decode_transport_result(raw: Any, venue_label: str) -> Any:
    if isinstance(raw, (bytes, bytearray)):
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise BrokerError("other", f"{venue_label} 返回非合法 JSON") from None
    if isinstance(raw, str):
        if not raw.strip():
            return {}
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            raise BrokerError("other", f"{venue_label} 返回非合法 JSON") from None
    return raw


_IDEMPOTENT_HTTP_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_TIME_OFFSET_LOCK = threading.Lock()
_TIME_OFFSET_CACHE: dict[str, tuple[int, float]] = {}

_PROXY_CACHE_LOCK = threading.Lock()
_PROXY_CACHE_TS: float = 0.0
_PROXY_CACHE_FN: Any = None
_PROXY_CACHE_VALUE: dict[str, str] = {}

_HTTPX_POOL_LOCK = threading.Lock()
_HTTPX_POOLS: dict[tuple[str, int], Any] = {}


def get_cached_time_offset_ms(venue_key: str, *, ttl_seconds: float = 600.0) -> int | None:
    """读取进程级共享服务器时钟偏移缓存（默认 10 分钟 TTL），避免新建客户端重复发 /time 往返。"""
    key = str(venue_key or "").strip().lower()
    if not key:
        return None
    now = time.monotonic()
    with _TIME_OFFSET_LOCK:
        entry = _TIME_OFFSET_CACHE.get(key)
        if entry is None:
            return None
        offset_ms, saved_at = entry
        if now - saved_at <= max(1.0, float(ttl_seconds)):
            return offset_ms
        _TIME_OFFSET_CACHE.pop(key, None)
        return None


def set_cached_time_offset_ms(venue_key: str, offset_ms: int) -> None:
    key = str(venue_key or "").strip().lower()
    if not key:
        return
    with _TIME_OFFSET_LOCK:
        _TIME_OFFSET_CACHE[key] = (int(offset_ms), time.monotonic())


def clear_cached_time_offset_ms(venue_key: str | None = None) -> None:
    with _TIME_OFFSET_LOCK:
        if venue_key is None:
            _TIME_OFFSET_CACHE.clear()
        else:
            _TIME_OFFSET_CACHE.pop(str(venue_key).strip().lower(), None)


def compute_server_time_offset_ms(local_before_ms: int, local_after_ms: int, server_ms: int) -> int:
    """根据授时请求往返中点计算本机相对交易所服务器的精确毫秒偏移（server - local_mid）。"""
    mid_local = (int(local_before_ms) + int(local_after_ms)) // 2
    return int(server_ms) - mid_local


def is_timestamp_drift_error(err: Exception) -> bool:
    """判断异常是否为交易所网关层的时间戳漂移拒签（Binance -1021 / Bybit 10002 / OKX 50102）。"""
    msg = str(err or "").lower()
    if "-1021" in msg or "ahead of the server" in msg or "outside of the recvwindow" in msg:
        return True
    if "(10002)" in msg or ("10002" in msg and "timestamp" in msg) or "check your server timestamp" in msg:
        return True
    if "(50102)" in msg or "timestamp request expired" in msg:
        return True
    return False


def build_failover_bases(current_base: str, fallback_bases: Sequence[str]) -> list[str]:
    """构建主备节点轮换序列：仅当当前地址位于官方默认节点池内时启用多节点自动容灾，尊重用户自定义网关。"""
    clean_current = str(current_base or "").strip().rstrip("/")
    pool = [str(b).strip().rstrip("/") for b in fallback_bases if str(b).strip()]
    if not clean_current:
        return pool
    if clean_current not in pool:
        return [clean_current]
    ordered = [clean_current]
    for cand in pool:
        if cand not in ordered:
            ordered.append(cand)
    return ordered


def _is_local_host(url: str) -> bool:
    """判断目标 URL 是否为本机回环地址（如 IBKR Client Portal localhost:5000），避免被误导流至外部代理。"""
    try:
        host = (urllib.parse.urlparse(url).hostname or "").strip().lower()
    except Exception:  # noqa: BLE001
        return False
    return host in {"localhost", "127.0.0.1", "::1"} or host.startswith("127.") or host.endswith(".local")


def _is_proxy_conn_refused(err: Exception) -> bool:
    reason = getattr(err, "reason", err)
    if isinstance(reason, ConnectionRefusedError):
        return True
    txt = str(reason or "").lower()
    return "10061" in txt or "connection refused" in txt or "actively refused" in txt


def _resolve_live_proxies(target_url: str = "") -> dict[str, str]:
    """实时读取最新代理配置（2 秒轻量内存缓存免除逐请求读盘/读注册表，代理切换 2 秒内自动生效）。"""
    if target_url and _is_local_host(target_url):
        return {}
    global _PROXY_CACHE_TS, _PROXY_CACHE_FN, _PROXY_CACHE_VALUE
    now = time.monotonic()
    cur_fn = urllib.request.getproxies
    with _PROXY_CACHE_LOCK:
        if _PROXY_CACHE_FN is cur_fn and (now - _PROXY_CACHE_TS) < 2.0:
            return dict(_PROXY_CACHE_VALUE)

    resolved: dict[str, str] = {}
    try:
        from quant_system.runtime_config import load_runtime_config

        custom = str(load_runtime_config().http_proxy_url or "").strip()
        if custom:
            resolved = {"http": custom, "https": custom}
    except Exception:  # noqa: BLE001
        pass
    if not resolved:
        try:
            raw = cur_fn()
            if isinstance(raw, dict):
                resolved = {k: str(v) for k, v in raw.items() if k in {"http", "https", "no"} and v}
        except Exception:  # noqa: BLE001
            pass

    with _PROXY_CACHE_LOCK:
        _PROXY_CACHE_TS = now
        _PROXY_CACHE_FN = cur_fn
        _PROXY_CACHE_VALUE = dict(resolved)
    return resolved


def open_url_live(
    req: urllib.request.Request | str,
    *,
    timeout: float = 15.0,
    ssl_context: ssl.SSLContext | None = None,
    proxies: dict[str, str] | None = None,
):
    """使用逐请求实时代理构建 opener 发起标准 urllib 请求，彻底避免全局 _opener 缓存失效。"""
    target_url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    effective_proxies = proxies if proxies is not None else _resolve_live_proxies(target_url)
    handlers: list[Any] = [urllib.request.ProxyHandler(effective_proxies)]
    if ssl_context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
    opener = urllib.request.build_opener(*handlers)
    try:
        return opener.open(req, timeout=timeout)
    except urllib.error.URLError as err:
        # 仅当本地代理端口已关闭（秒拒）且为只读请求时，尝试一次直连兜底
        method = (req.get_method() if isinstance(req, urllib.request.Request) else "GET").upper()
        if effective_proxies and method in _IDEMPOTENT_HTTP_METHODS and _is_proxy_conn_refused(err):
            direct_handlers: list[Any] = [urllib.request.ProxyHandler({})]
            if ssl_context is not None:
                direct_handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
            return urllib.request.build_opener(*direct_handlers).open(req, timeout=timeout)
        raise


_DEFAULT_OPEN_URL_LIVE = open_url_live


def _get_httpx_pool(proxy_url: str, ssl_context: ssl.SSLContext | None) -> Any | None:
    """获取或按需创建进程级共享 httpx Keep-Alive 长连接池（代理切换自动回收旧代理池）。"""
    try:
        import httpx
    except ImportError:
        return None

    clean_proxy = str(proxy_url or "").strip()
    ssl_key = id(ssl_context) if ssl_context is not None else 0
    pool_key = (clean_proxy, ssl_key)
    stale_clients: list[Any] = []
    with _HTTPX_POOL_LOCK:
        existing = _HTTPX_POOLS.get(pool_key)
        if existing is not None:
            return existing
        # 回收同一个 ssl_key 下已过时的旧外部代理连接池，保留直连池 ("", ssl_key)
        if clean_proxy:
            for k in list(_HTTPX_POOLS.keys()):
                if k[1] == ssl_key and k[0] and k[0] != clean_proxy:
                    stale_clients.append(_HTTPX_POOLS.pop(k))
        kwargs: dict[str, Any] = {
            "trust_env": False,
            "verify": ssl_context if ssl_context is not None else True,
            "limits": httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=60.0),
        }
        if clean_proxy:
            kwargs["proxy"] = clean_proxy
        client = httpx.Client(**kwargs)
        _HTTPX_POOLS[pool_key] = client

    for old in stale_clients:
        try:
            old.close()
        except Exception:  # noqa: BLE001
            pass
    return client


def close_all_http_pools() -> None:
    """关闭所有进程级共享长连接池（供测试或退出清理调用）。"""
    with _HTTPX_POOL_LOCK:
        clients = list(_HTTPX_POOLS.values())
        _HTTPX_POOLS.clear()
    for c in clients:
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


def make_json_transport(
    *,
    venue_label: str,
    ssl_context: ssl.SSLContext | None = None,
    max_bytes: int = MAX_HTTP_RESPONSE_BYTES,
    retries: int = 2,
) -> TransportFn:
    """构建低延迟安全 JSON 传输器（优先进程级 httpx Keep-Alive 长连接池、动态代理感知、仅只读重试防下单重放、本机直连保护）。"""

    def _open_urllib(req: urllib.request.Request, timeout: float, proxies: dict[str, str] | None) -> Any:
        with open_url_live(req, timeout=timeout, ssl_context=ssl_context, proxies=proxies) as resp:
            raw = resp.read(max(1024, int(max_bytes)))
            if not raw:
                return {}
            return json.loads(raw.decode("utf-8"))

    def _open_httpx(
        verb: str,
        url: str,
        req_headers: dict[str, str],
        body: bytes | None,
        timeout: float,
        proxies: dict[str, str],
        is_idempotent: bool,
    ) -> Any:
        import httpx

        scheme = urllib.parse.urlparse(url).scheme.lower()
        proxy_url = str(proxies.get(scheme) or proxies.get("https") or proxies.get("http") or "").strip()
        pool = _get_httpx_pool(proxy_url, ssl_context)
        if pool is None:
            req = urllib.request.Request(url, data=body, headers=req_headers, method=verb)
            return _open_urllib(req, timeout, proxies)
        try:
            resp = pool.request(verb, url, headers=req_headers, content=body, timeout=timeout)
        except (httpx.ConnectError, httpx.ProxyError) as err:
            if proxy_url and is_idempotent and _is_proxy_conn_refused(err):
                direct_pool = _get_httpx_pool("", ssl_context)
                if direct_pool is not None:
                    resp = direct_pool.request(verb, url, headers=req_headers, content=body, timeout=timeout)
                else:
                    raise
            else:
                raise

        if resp.status_code >= 400:
            snippet = resp.text[:160].strip() if resp.content else ""
            if resp.status_code in {401, 403}:
                cat = "auth"
            elif resp.status_code == 429:
                cat = "rate_limit"
            else:
                cat = "rejected"
            detail = f" ({snippet})" if snippet else ""
            err = BrokerError(cat, f"{venue_label} HTTP {resp.status_code}{detail}")
            err._http_status = resp.status_code  # type: ignore[attr-defined]
            raise err

        raw = resp.content[: max(1024, int(max_bytes))]
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def _transport(
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes | None,
        timeout: float,
    ) -> Any:
        verb = method.upper()
        req_headers = {"User-Agent": "PrismQuant/2.0", "Accept": "application/json"}
        req_headers.update(headers)
        # 安全红线：仅幂等只读请求（GET/HEAD/OPTIONS）允许自动重试；POST/PUT/DELETE 绝不自动重放以防重复下单
        is_idempotent = verb in _IDEMPOTENT_HTTP_METHODS
        max_attempts = max(1, int(retries) + 1) if is_idempotent else 1
        use_httpx = open_url_live is _DEFAULT_OPEN_URL_LIVE
        last_err: BrokerError | None = None

        for attempt in range(max_attempts):
            try:
                proxies = _resolve_live_proxies(url)
                if use_httpx:
                    return _open_httpx(verb, url, req_headers, body, timeout, proxies, is_idempotent)
                req = urllib.request.Request(url, data=body, headers=req_headers, method=verb)
                return _open_urllib(req, timeout, proxies)
            except BrokerError as err:
                last_err = err
                code = int(getattr(err, "_http_status", 0) or 0)
                if is_idempotent and code in {429, 502, 503, 504} and attempt + 1 < max_attempts:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise
            except urllib.error.HTTPError as err:
                snippet = ""
                try:
                    err_bytes = err.read(1024)
                    snippet = err_bytes.decode("utf-8", errors="replace").strip()[:160]
                except Exception:  # noqa: BLE001
                    snippet = ""
                if err.code in {401, 403}:
                    cat = "auth"
                elif err.code == 429:
                    cat = "rate_limit"
                else:
                    cat = "rejected"
                detail = f" ({snippet})" if snippet else ""
                last_err = BrokerError(cat, f"{venue_label} HTTP {err.code}{detail}")
                if is_idempotent and err.code in {429, 502, 503, 504} and attempt + 1 < max_attempts:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise last_err from None
            except urllib.error.URLError as err:
                last_err = BrokerError("network", f"{venue_label} 网络连接失败：{err.reason}")
                if is_idempotent and attempt + 1 < max_attempts:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                raise last_err from None
            except (TimeoutError, OSError) as err:
                last_err = BrokerError("network", f"{venue_label} 请求超时或网络中断：{type(err).__name__}")
                if is_idempotent and attempt + 1 < max_attempts:
                    time.sleep(0.35 * (attempt + 1))
                    continue
                raise last_err from None
            except json.JSONDecodeError:
                raise BrokerError("other", f"{venue_label} 响应 JSON 解析失败") from None
            except Exception as err:  # noqa: BLE001
                # 捕获 httpx.TimeoutException / httpx.TransportError 等网络异常并脱敏归类为 network
                mod = type(err).__module__ or ""
                if mod.startswith(("httpx", "httpcore")):
                    last_err = BrokerError("network", f"{venue_label} 网络连接失败：{type(err).__name__}")
                    if is_idempotent and attempt + 1 < max_attempts:
                        time.sleep(0.35 * (attempt + 1))
                        continue
                    raise last_err from None
                raise

        if last_err is not None:
            raise last_err
        raise BrokerError("network", f"{venue_label} 请求失败")

    return _transport


@runtime_checkable
class MarketVenue(Protocol):
    """统一市场行情与现货/证券交易接口（美股 Schwab/IBKR + 加密现货 Binance/Bybit/OKX）。"""

    venue_id: str
    market_track: str
    capabilities: VenueCapabilities

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]: ...

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]: ...

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]: ...

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]: ...

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None) -> list[OpenOrder]: ...

    def place_limit(self, *args: Any, **kwargs: Any) -> str: ...

    def cancel(self, *args: Any, **kwargs: Any) -> None: ...

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]: ...

    def test_connection(self) -> dict[str, Any]: ...
