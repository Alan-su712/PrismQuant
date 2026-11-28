"""五通道统一市场/交易协议 (MarketVenue)、能力声明、符号映射与安全 HTTP 传输底座。"""

from __future__ import annotations

import json
import math
import re
import ssl
import urllib.error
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


def _resolve_live_proxies() -> dict[str, str]:
    """实时读取最新代理配置（优先运行期 http_proxy_url，否则动态读取 Windows/系统代理，避免 urllib 全局缓存失效）。"""
    try:
        from quant_system.runtime_config import load_runtime_config

        custom = str(load_runtime_config().http_proxy_url or "").strip()
        if custom:
            return {"http": custom, "https": custom}
    except Exception:  # noqa: BLE001
        pass
    try:
        raw = urllib.request.getproxies()
        if isinstance(raw, dict):
            return {k: str(v) for k, v in raw.items() if k in {"http", "https", "no"} and v}
    except Exception:  # noqa: BLE001
        pass
    return {}


def make_json_transport(
    *,
    venue_label: str,
    ssl_context: ssl.SSLContext | None = None,
    max_bytes: int = MAX_HTTP_RESPONSE_BYTES,
    retries: int = 2,
) -> TransportFn:
    """构建标准库 urllib 安全 JSON 传输器（实时刷新系统代理、断连短退避重试、防 OOM 截断、脱敏异常）。"""
    import time as _time

    def _open_once(req: urllib.request.Request, timeout: float, proxies: dict[str, str] | None) -> Any:
        handlers: list[Any] = [urllib.request.ProxyHandler(proxies if proxies is not None else _resolve_live_proxies())]
        if ssl_context is not None:
            handlers.append(urllib.request.HTTPSHandler(context=ssl_context))
        opener = urllib.request.build_opener(*handlers)
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(max(1024, int(max_bytes)))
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
        req_headers = {"User-Agent": "PrismQuant/2.0", "Accept": "application/json"}
        req_headers.update(headers)
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method.upper())
        max_attempts = max(1, int(retries) + 1)
        last_err: BrokerError | None = None

        for attempt in range(max_attempts):
            try:
                # 每次动态读取系统代理，彻底根治代理软件重启/换端口后进程永久超时
                proxies = _resolve_live_proxies()
                return _open_once(req, timeout, proxies)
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
                if err.code in {429, 502, 503, 504} and attempt + 1 < max_attempts:
                    _time.sleep(0.4 * (attempt + 1))
                    continue
                raise last_err from None
            except urllib.error.URLError as err:
                last_err = BrokerError("network", f"{venue_label} 网络连接失败：{err.reason}")
                if attempt + 1 < max_attempts:
                    _time.sleep(0.35 * (attempt + 1))
                    continue
                raise last_err from None
            except (TimeoutError, OSError) as err:
                last_err = BrokerError("network", f"{venue_label} 请求超时或网络中断：{type(err).__name__}")
                if attempt + 1 < max_attempts:
                    _time.sleep(0.35 * (attempt + 1))
                    continue
                raise last_err from None
            except json.JSONDecodeError:
                raise BrokerError("other", f"{venue_label} 响应 JSON 解析失败") from None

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
