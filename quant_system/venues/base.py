"""五通道统一市场/交易协议 (MarketVenue)、能力声明、符号映射与安全 HTTP 传输底座。"""

from __future__ import annotations

import json
import math
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, DecimalException, localcontext, ROUND_CEILING, ROUND_FLOOR
from typing import Any, Callable, Protocol, Sequence, runtime_checkable

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.engine.journal import sanitize_text
from quant_system.io_utils import ensure_utc, quantize_floor_step

MAX_HTTP_RESPONSE_BYTES = 8_388_608
_DEFAULT_HARDENED_SSL_CTX: ssl.SSLContext | None = None
_SSL_CTX_INIT_LOCK = threading.Lock()


def _get_default_hardened_ssl_context() -> ssl.SSLContext:
    global _DEFAULT_HARDENED_SSL_CTX
    if _DEFAULT_HARDENED_SSL_CTX is not None:
        return _DEFAULT_HARDENED_SSL_CTX
    with _SSL_CTX_INIT_LOCK:
        if _DEFAULT_HARDENED_SSL_CTX is None:
            from quant_system.security.host_sentinel import HostSecuritySentinel

            _DEFAULT_HARDENED_SSL_CTX = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
        return _DEFAULT_HARDENED_SSL_CTX
TransportFn = Callable[[str, str, dict[str, str], bytes | None, float], Any]

_CRYPTO_SEP_RE = re.compile(r"^([A-Z0-9]{2,12})[-/_](USDT|USDC|USD|BTC|ETH)$")
_CRYPTO_CONCAT_RE = re.compile(r"^([A-Z0-9]{2,12})(USDT|USDC)$")


@dataclass(frozen=True, kw_only=True)
class SpotPosition(Position):
    """总量参与敞口核算，现货卖单另受场内可用数量限制。"""

    available_quantity: float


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
    """将交易所原生交易对（如 OKX/KuCoin BTC-USDT、Gate BTC_USDT、Hyperliquid BTC）统一归一化为内部标准代码。"""
    vid = str(venue_id or "").strip().lower()
    clean = str(symbol or "").strip().upper()
    if not clean:
        return ""
    if vid == "kucoin" and clean in {"XBTUSDTM", "XBT-USDT", "XBTUSDT"}:
        return "BTCUSDT"
    if clean.endswith("USDTM") and len(clean) > 5:
        base = clean[:-5]
        return "BTCUSDT" if base == "XBT" else f"{base}USDT"
    if clean.endswith("-USDT-SWAP"):
        return f"{clean[:-10]}USDT"
    if vid == "hyperliquid" and not clean.endswith(("USDT", "USDC", "USD")) and "-" not in clean and "_" not in clean:
        return f"{clean}USDT"
    m = _CRYPTO_SEP_RE.match(clean)
    if m:
        base = "BTC" if m.group(1) == "XBT" else m.group(1)
        return f"{base}{m.group(2)}"
    return clean


def to_venue_symbol(symbol: str, venue_id: str) -> str:
    """将内部标准代码转换为目标通道原生交易对格式。"""
    vid = str(venue_id or "").strip().lower()
    clean = str(symbol or "").strip().upper()
    if not clean:
        return ""
    if vid in {"okx", "kucoin"}:
        m_sep = _CRYPTO_SEP_RE.match(clean)
        if m_sep:
            return f"{m_sep.group(1)}-{m_sep.group(2)}"
        m_cat = _CRYPTO_CONCAT_RE.match(clean)
        if m_cat:
            return f"{m_cat.group(1)}-{m_cat.group(2)}"
        if clean.endswith("USD") and len(clean) > 3 and "-" not in clean:
            return f"{clean[:-3]}-USD"
        return clean
    if vid == "gateio":
        m_sep = _CRYPTO_SEP_RE.match(clean)
        if m_sep:
            return f"{m_sep.group(1)}_{m_sep.group(2)}"
        m_cat = _CRYPTO_CONCAT_RE.match(clean)
        if m_cat:
            return f"{m_cat.group(1)}_{m_cat.group(2)}"
        if clean.endswith("USD") and len(clean) > 3 and "_" not in clean:
            return f"{clean[:-3]}_USD"
        return clean
    if vid == "hyperliquid":
        norm = from_venue_symbol(clean)
        for suffix in ("USDT", "USDC", "USD"):
            if norm.endswith(suffix) and len(norm) > len(suffix):
                return norm[: -len(suffix)]
        return norm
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


def spot_available(balance: Any, held: Any = 0) -> float:
    """先按原始十进制余额扣冻结量，再转回既有接口；不能因向上舍入多买或多卖。"""
    try:
        total, frozen = Decimal(str(balance)), Decimal(str(held))
        if not total.is_finite() or not frozen.is_finite() or not 0 <= frozen <= total:
            raise ValueError
        with localcontext() as ctx:
            ctx.rounding = ROUND_FLOOR
            free = total - frozen
        amount = float(free)
        if not math.isfinite(amount):
            raise ValueError
        return math.nextafter(amount, 0.0) if Decimal(str(amount)) > free else amount
    except (DecimalException, ValueError, OverflowError) as exc:
        raise BrokerError("blocked", "现货可用金额或数量无效") from exc


def verified_spot_open_orders(
    rows: Any, quantity_key: str, *, id_key: str = "orderId", symbol_key: str = "symbol",
) -> list[dict[str, Any]]:
    """仅明确的空列表表示没有挂单，损坏的行不能静默丢弃。"""
    if not isinstance(rows, list):
        raise BrokerError("blocked", "现货挂单列表无效")
    for row in rows:
        if (not isinstance(row, dict) or type(row.get(id_key)) not in (int, str) or not str(row[id_key]).strip()
                or not isinstance(row.get(symbol_key), str) or not row[symbol_key].strip()
                or str(row.get("side")).strip().upper() not in {"BUY", "SELL"}
                or to_float(row.get(quantity_key)) <= 0):
            raise BrokerError("blocked", "现货挂单身份、方向或数量无效")
        # 必须在通用标的归一化之前核对，防止合约代码变为同名现货。
        if (row[symbol_key].strip().upper().endswith(("-SWAP", "USDTM"))
                or any(str(row[key]).strip().upper() != "SPOT" for key in ("instType", "category") if key in row)):
            raise BrokerError("blocked", "现货挂单产品类型不符")
    return rows


def confirmed_fill(value: Any, status: Any = "") -> float:
    """缺失、负数或非有限值不能证明零成交，交由上层保留未决状态。"""
    filled = to_float(value, -1.0)
    if filled < 0:
        # 已核实身份的成交、改单信息仍须传递给账本，不得在异常处理中丢掉成交性质。
        if str(status).upper() in {"PARTIALLY_FILLED", "PARTIALLYFILLED", "PARTIAL_FILL", "REPLACED", "FILLED"}:
            return -1.0
        raise BrokerError("other", "查单未返回有效累计成交量")
    return filled


def _matches_spot_limit(row: dict, price: float | None) -> bool:
    """只核对场馆明确返回的原始限价与类型，不拿成交均价代替委托价。"""
    prices = {to_float(row[k]) for k in ("price", "px") if k in row}
    return (all(str(row[k]).strip().upper() == "LIMIT" for k in ("type", "orderType", "ordType") if k in row)
            and (not prices or (len(prices) == 1 and min(prices) > 0 and (price is None or price in prices))))


def verify_order_terms(row: dict, expected: dict | None, quantity_key: str, client_key: str) -> None:
    """回执包含方向、原始委托量或客户单号时，必须与本地已知值一致。"""
    if not expected:
        return
    if client_key != "cOID" and expected.get("limit_price") and not _matches_spot_limit(row, expected["limit_price"]):
        raise BrokerError("other", "现货查单类型或原始限价与实发委托不符")
    if "side" in row and str(row["side"]).strip().upper() != expected["side"]:
        raise BrokerError("other", "回执方向与原订单不符")
    if quantity_key in row and to_float(row[quantity_key], -1) != expected["quantity"]:
        raise BrokerError("other", "回执委托量与实发数量不符")
    cid = expected.get("client_intent_id")
    if cid and client_key in row:
        if client_key == "text":
            raw = "".join(ch for ch in cid if ch.isalnum() or ch in {"-", "_", "."})
            cid = raw[:28] if raw.startswith("t-") else f"t-{raw[:26]}"
        elif client_key == "clientOid":
            cid = cid[:40]
        elif client_key == "cOID":
            cid = cid[:48]
        if row[client_key] != cid:
            raise BrokerError("other", "回执客户单号与原订单不符")


def spot_limit_terms(
    client: Any, symbol: str, side: str, qty: float, price: float, report: Any = None,
) -> tuple[str, str]:
    """风控和发送共用同一规整规则。数量和买价向下，卖价向上，不放宽原始限价。"""
    venue = getattr(client, "venue_id", "")
    filters = client.get_symbol_filters(to_venue_symbol(symbol, venue)) if venue == "binance" else {}
    fine = venue in {"binance", "bybit", "okx"}
    qty_digits = 8 if fine and qty < 0.001 else 6
    price_digits = 8 if fine and price < 0.01 else 6
    amount, size = quantize_floor_step(qty, filters.get("step_size"), fallback_decimals=qty_digits)
    if amount <= 0 or amount > qty or amount < to_float(filters.get("min_qty")) or round(amount, 8) != amount:
        raise BrokerError("rejected", "现货委托数量规整后无效或不足最小数量 minQty")
    tick = filters.get("tick_size")
    if side.upper() == "SELL" and math.isfinite(price) and price > 0:
        step = Decimal(str(tick)) if to_float(tick) > 0 else Decimal(1).scaleb(-price_digits)
        units = (Decimal(str(price)) / step).to_integral_value(rounding=ROUND_CEILING)
        price_text = format((units * step).normalize(), "f")
    else:
        _, price_text = quantize_floor_step(price, tick, fallback_decimals=price_digits)
    limit = to_float(price_text)
    if limit <= 0 or (limit < price if side.upper() == "SELL" else limit > price):
        raise BrokerError("rejected", "现货限价经精度规整后无效或越界")
    if report is not None:
        report(amount, sent_price=limit)
    return size, price_text


def valid_exchange_order_id(value: Any) -> bool:
    """整数委托号必须为正，保留带字母或分隔符的原生编号。"""
    if type(value) is int:
        return value > 0
    if not isinstance(value, str):
        return False
    text = value.strip()
    if text.isdecimal():
        return text.isascii() and bool(text.strip("0"))
    return (bool(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", text))
            and not re.fullmatch(r"[0-9]+\.[0-9]+", text)
            and text.lower() not in {"none", "null", "true", "false", "nan", "inf"})


def verified_spot_submission(
    row: Any, symbol: str, side: str, quantity: float, client_id: str | None, *,
    quantity_key: str, client_key: str, fill_key: str, report: Any, price: float,
    symbol_key: str = "symbol", id_key: str = "orderId", status_key: str = "status",
    rejected: bool = False,
) -> str:
    """下单回执可以只有编号，显式返回的身份不得冲突。丢编号前也须保存已报告的成交。"""
    if not isinstance(row, dict):
        raise BrokerError("other", "下单未返回唯一回执，须查单确认")
    status = str(row.get(status_key) or "").strip().upper()
    if status in {"PARTIALLYFILLED_CANCELED", "PARTIALLYFILLEDCANCELED", "PARTIAL_FILL"}:
        status = "PARTIALLY_FILLED"
    elif status in {"FULL_FILL", "CLOSED", "FINISHED"}:
        status = "FILLED"
    elif fill_key == "dealSize" and row.get("isActive") is False and row.get("cancelExist") is False:
        status = "FILLED"
    filled = to_float(row.get(fill_key), -1.0) if fill_key in row else 0.0
    if (str(row.get(symbol_key, symbol)).strip().upper() != symbol
            or str(row.get("side", side)).strip().upper() != side.upper()
            or not _matches_spot_limit(row, price)
            or to_float(row.get(quantity_key, quantity), -1.0) != quantity
            or (client_id and row.get(client_key, client_id) != client_id)
            or (status == "REJECTED" and row.get(id_key) is not None)
            or (filled < 0 and row.get(fill_key) is not None)
            or filled > quantity or (status == "FILLED" and fill_key in row and filled != quantity)
            or (rejected and (row.get(id_key) or filled != 0 or "FILL" in status))):
        if report:
            report(quantity, "CONFLICT")
        raise BrokerError("other", "下单回执与实发委托冲突，须核对")
    if rejected:
        raise BrokerError("rejected", "交易所已明确拒绝该委托")
    if report:
        report(quantity, status, quantity if status == "FILLED" else filled)
    oid = row.get(id_key)
    if not valid_exchange_order_id(oid):
        raise BrokerError("other", "下单回执缺少有效订单编号，须查单确认")
    return str(oid).strip()


def verified_spot_order(
    row: Any, native_symbol: str, order_id: str | None = None, *,
    id_key: str = "orderId", symbol_key: str = "symbol", client_ref: tuple[str, str] | None = None,
) -> dict[str, Any]:
    """仅接受唯一且身份相符的现货回报。原生交易对须直接核对，避免合约代码被归一成现货。"""
    if isinstance(row, list) and len(row) == 1:
        row = row[0]
    if not isinstance(row, dict):
        raise BrokerError("other", "查单未返回唯一订单")
    oid, symbol = row.get(id_key), row.get(symbol_key)
    if (not valid_exchange_order_id(oid) or not isinstance(symbol, str)
            or not symbol.strip() or symbol.strip().upper() != native_symbol):
        raise BrokerError("other", "查单缺失订单编号或交易对不符")
    if client_ref is None:
        if str(oid).strip() != order_id:
            raise BrokerError("other", "查单返回的订单编号与请求不符")
    elif row.get(client_ref[0]) != client_ref[1]:
        raise BrokerError("other", "查单返回的客户订单编号与请求不符")
    elif not _matches_spot_limit(row, None):
        raise BrokerError("other", "客户号对应订单不是有效限价委托")
    elif "px" in row and "price" not in row:
        # 客户号补查统一传回原始限价，不能把已核实的别名当成缺报的零值。
        return {**row, "price": row["px"]}
    return row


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


_DEFAULT_GETPROXIES = urllib.request.getproxies
_LOCAL_PROXY_PROBE_LOCK = threading.Lock()
_LOCAL_PROXY_PROBE_CACHE: dict[tuple[str, int], tuple[float, bool]] = {}


def _is_proxy_conn_refused(err: Exception) -> bool:
    reason = getattr(err, "reason", err)
    if isinstance(reason, ConnectionRefusedError):
        return True
    txt = str(reason or "").lower()
    return "10061" in txt or "connection refused" in txt or "actively refused" in txt


def _is_proxy_transport_failure(err: Exception) -> bool:
    """判断错误是否属于代理隧道不可达/超时/断连（可安全回退直连重试）。"""
    if _is_proxy_conn_refused(err):
        return True
    name = type(err).__name__.lower()
    if any(k in name for k in ("proxy", "connecterror", "connecttimeout", "remoteprotocol", "connectionreset")):
        return True
    txt = str(getattr(err, "reason", err) or "").lower()
    return any(
        k in txt
        for k in (
            "proxy",
            "10061",
            "10054",
            "connection refused",
            "connection reset",
            "timed out",
            "cannot connect",
            "tunnel",
        )
    )


def _is_local_proxy_reachable(proxy_url: str, *, probe_timeout: float = 0.08) -> bool:
    """对指向本机回环的代理端口执行 80ms 快速 TCP 探活（2.5s 缓存），关闭代理软件后毫秒级免撞墙切直连。"""
    raw = str(proxy_url or "").strip()
    if not raw:
        return False
    candidate = raw if "://" in raw else f"http://{raw}"
    try:
        parsed = urllib.parse.urlparse(candidate)
        host = (parsed.hostname or "").strip().lower()
        port = int(parsed.port or (443 if parsed.scheme == "https" else 80))
    except Exception:  # noqa: BLE001
        return True
    if host not in {"127.0.0.1", "localhost", "::1"}:
        return True
    key = (host, port)
    now = time.monotonic()
    with _LOCAL_PROXY_PROBE_LOCK:
        cached = _LOCAL_PROXY_PROBE_CACHE.get(key)
        if cached is not None and (now - cached[0]) < 2.5:
            return cached[1]
    ok = False
    try:
        with socket.create_connection((host, port), timeout=probe_timeout):
            ok = True
    except OSError:
        ok = False
    with _LOCAL_PROXY_PROBE_LOCK:
        _LOCAL_PROXY_PROBE_CACHE[key] = (now, ok)
    return ok


def _filter_dead_local_proxies(proxies: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in proxies.items():
        if k == "no":
            out[k] = v
            continue
        if v and _is_local_proxy_reachable(v):
            out[k] = v
    return out


def _proxy_route_for(target_url: str):
    """按域名规则返回代理路由（opt-in）；无规则或异常时返回 None，保持旧行为。"""
    try:
        from quant_system.net.proxy_router import resolve_proxy_route

        return resolve_proxy_route(target_url)
    except Exception:  # noqa: BLE001
        return None


def _resolve_live_proxies(target_url: str = "") -> dict[str, str]:
    """实时读取最新代理配置（2 秒轻量缓存 + 本机死代理 80ms 剔除 + 代理拓扑切换自动清连接池）。"""
    from quant_system.net.market_proxy import external_proxy

    try:
        pin = external_proxy(target_url)
    except ConnectionError:
        # 绑定已失效，不能继续使用旧代理池或缓存的直连池。
        close_all_http_pools()
        raise
    if pin:
        return {"http": pin, "https": pin}
    if target_url and _is_local_host(target_url):
        return {}
    route = _proxy_route_for(target_url)
    if route is not None:
        if route.mode == "direct":
            return {}
        if route.proxy_url:
            return {"http": route.proxy_url, "https": route.proxy_url}
    global _PROXY_CACHE_TS, _PROXY_CACHE_FN, _PROXY_CACHE_VALUE
    now = time.monotonic()
    cur_fn = urllib.request.getproxies
    with _PROXY_CACHE_LOCK:
        if _PROXY_CACHE_FN is cur_fn and (now - _PROXY_CACHE_TS) < 2.0:
            return dict(_PROXY_CACHE_VALUE)
        prev_value = dict(_PROXY_CACHE_VALUE)
        had_prev = _PROXY_CACHE_TS > 0.0

    is_default_fn = cur_fn is _DEFAULT_GETPROXIES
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
            if is_default_fn and os.name == "nt" and hasattr(urllib.request, "getproxies_registry"):
                # Windows 上优先读实时注册表（用户在代理软件里一键关闭系统代理后立即清空，不被进程启动时冻结的环境变量绑架）
                raw_reg = urllib.request.getproxies_registry()
                if isinstance(raw_reg, dict) and any(raw_reg.get(k) for k in ("http", "https")):
                    resolved = {k: str(v) for k, v in raw_reg.items() if k in {"http", "https", "no"} and v}
                else:
                    raw_env = urllib.request.getproxies_environment()
                    if isinstance(raw_env, dict):
                        resolved = {k: str(v) for k, v in raw_env.items() if k in {"http", "https", "no"} and v}
            else:
                raw = cur_fn()
                if isinstance(raw, dict):
                    resolved = {k: str(v) for k, v in raw.items() if k in {"http", "https", "no"} and v}
        except Exception:  # noqa: BLE001
            pass

    # 真实运行模式下自动过滤已关闭的本机死代理端口（保留单测 monkeypatch getproxies 行为不变）
    if is_default_fn and resolved:
        resolved = _filter_dead_local_proxies(resolved)

    proxy_changed = had_prev and (prev_value != resolved)
    with _PROXY_CACHE_LOCK:
        _PROXY_CACHE_TS = now
        _PROXY_CACHE_FN = cur_fn
        _PROXY_CACHE_VALUE = dict(resolved)

    # 代理开/关或端口切换时，强制销毁所有旧 Keep-Alive 连接池，根治旧 TUN/代理半开 Socket 挂死
    if proxy_changed:
        close_all_http_pools()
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
    parsed_target = urllib.parse.urlparse(target_url)
    scheme_l = parsed_target.scheme.lower()
    if scheme_l not in {"http", "https"}:
        raise BrokerError("rejected", f"禁止访问非 HTTP(S) 协议地址: {scheme_l or 'unknown'}")
    eff_ssl = ssl_context
    if eff_ssl is None and scheme_l == "https":
        eff_ssl = _get_default_hardened_ssl_context()
    from quant_system.net.market_proxy import external_proxy

    # 本地回环也不得跟随跳转进入外网。外部请求必须通过已绑定的专用通道。
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    request = urllib.request.Request(req) if isinstance(req, str) else req
    if pin := external_proxy(target_url):
        request.set_proxy(urllib.parse.urlparse(pin).netloc, "http")
    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect(),
                                      urllib.request.HTTPSHandler(context=eff_ssl)).open(request, timeout=timeout)


_DEFAULT_OPEN_URL_LIVE = open_url_live


def _ssl_context_semantic_key(ssl_context: ssl.SSLContext | None) -> tuple[Any, ...]:
    """用 TLS 安全属性元组替代易发生 GC 内存地址复用的 `id(ssl_context)`，消除连接池无限膨胀与串台风险。"""
    if ssl_context is None:
        return ("default_hardened", True, int(ssl.CERT_REQUIRED))
    return (
        "custom_ctx",
        bool(ssl_context.check_hostname),
        int(ssl_context.verify_mode),
        int(getattr(ssl_context, "minimum_version", 0)),
    )


def _get_httpx_pool(proxy_url: str, ssl_context: ssl.SSLContext | None) -> Any | None:
    """获取或按需创建进程级共享 httpx Keep-Alive 长连接池（代理切换自动回收旧代理池）。"""
    try:
        import httpx
    except ImportError:
        return None

    clean_proxy = str(proxy_url or "").strip()
    eff_ctx = ssl_context if ssl_context is not None else _get_default_hardened_ssl_context()
    ssl_key = _ssl_context_semantic_key(eff_ctx)
    pool_key = (clean_proxy, ssl_key)
    stale_clients: list[Any] = []
    with _HTTPX_POOL_LOCK:
        existing = _HTTPX_POOLS.get(pool_key)
        if existing is not None:
            return existing
        # 回收同一个 ssl_key 下已过时的旧外部代理连接池，保留直连池 ("", ssl_key)（真正网络切换时由 _resolve_live_proxies 全量清池）
        if clean_proxy:
            for k in list(_HTTPX_POOLS.keys()):
                if k[1] == ssl_key and k[0] and k[0] != clean_proxy:
                    stale_clients.append(_HTTPX_POOLS.pop(k))
        kwargs: dict[str, Any] = {
            "trust_env": False,
            "verify": eff_ctx,
            "limits": httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=25.0),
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


def _evict_httpx_pool(proxy_url: str, ssl_context: ssl.SSLContext | None) -> None:
    """在连接超时/断流/代理故障时主动淘汰并关闭损坏连接池，避免重试时继续复用半开僵死 Socket。"""
    clean_proxy = str(proxy_url or "").strip()
    eff_ctx = ssl_context if ssl_context is not None else _get_default_hardened_ssl_context()
    ssl_key = _ssl_context_semantic_key(eff_ctx)
    pool_key = (clean_proxy, ssl_key)
    stale = None
    with _HTTPX_POOL_LOCK:
        stale = _HTTPX_POOLS.pop(pool_key, None)
    if stale is not None:
        try:
            stale.close()
        except Exception:  # noqa: BLE001
            pass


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
    required_tunnel: int | None = None,
) -> TransportFn:
    """构建低延迟安全 JSON 传输器（优先进程级 httpx Keep-Alive 长连接池、动态代理感知、仅只读重试防下单重放、本机直连保护）。"""

    def _open_urllib(req: urllib.request.Request, timeout: float, proxies: dict[str, str] | None) -> Any:
        cap = max(1024, int(max_bytes))
        with open_url_live(req, timeout=timeout, ssl_context=ssl_context, proxies=proxies) as resp:
            raw = resp.read(cap + 1)
            if not raw:
                return {}
            if len(raw) > cap:
                raise BrokerError("other", f"{venue_label} 响应体积超过安全上限 ({cap} bytes)")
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
        req_timeout = httpx.Timeout(timeout, connect=min(5.0, float(timeout)))
        try:
            resp = pool.request(verb, url, headers=req_headers, content=body, timeout=req_timeout)
        except (httpx.ConnectError, httpx.ProxyError, httpx.ConnectTimeout, httpx.RemoteProtocolError, httpx.ReadTimeout) as err:
            # 发生连接/代理/读超时立即淘汰损坏池，防止半开僵死 Keep-Alive 连接污染后续重试
            _evict_httpx_pool(proxy_url, ssl_context)
            from quant_system.net.market_proxy import external_proxy
            if required_tunnel is None and proxy_url and is_idempotent and not external_proxy(url) and _is_proxy_transport_failure(err):
                # 同步失效代理缓存，避免后续请求继续撞死代理
                global _PROXY_CACHE_TS
                with _PROXY_CACHE_LOCK:
                    _PROXY_CACHE_TS = 0.0
                direct_pool = _get_httpx_pool("", ssl_context)
                if direct_pool is not None:
                    resp = direct_pool.request(verb, url, headers=req_headers, content=body, timeout=req_timeout)
                else:
                    raise
            else:
                raise

        if resp.status_code >= 400:
            snippet = sanitize_text(resp.text[:160].strip()) if resp.content else ""
            if resp.status_code in {401, 403}:
                cat = "auth"
            elif resp.status_code == 429:
                cat = "rate_limit"
            elif resp.status_code == 408 or resp.status_code >= 500:
                cat = "network"
            else:
                cat = "rejected"
            detail = f" ({snippet})" if snippet else ""
            err = BrokerError(cat, f"{venue_label} HTTP {resp.status_code}{detail}")
            err._http_status = resp.status_code  # type: ignore[attr-defined]
            raise err

        cap = max(1024, int(max_bytes))
        if len(resp.content) > cap:
            raise BrokerError("other", f"{venue_label} 响应体积超过安全上限 ({cap} bytes)")
        raw = resp.content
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
                if required_tunnel is not None:
                    from quant_system.net.market_proxy import read_pin, tunnel_port, tunnel_ready

                    if (not required_tunnel or proxies.get("https") != f"http://127.0.0.1:{required_tunnel}"
                            or tunnel_port(read_pin()) != required_tunnel or not tunnel_ready(required_tunnel)):
                        raise BrokerError("blocked", "委托隧道已变化或不可用")
                    if not is_idempotent:
                        from quant_system.venues.crypto_protocol import recheck_spot_submission

                        recheck_spot_submission()
                if use_httpx:
                    result = _open_httpx(verb, url, req_headers, body, timeout, proxies, is_idempotent)
                    from quant_system.net.market_proxy import external_proxy
                    if is_idempotent and (pin := external_proxy(url)) and pin != proxies.get("https"):
                        raise BrokerError("network", "行情代理已切换")
                    return result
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
                    snippet = sanitize_text(err_bytes.decode("utf-8", errors="replace").strip()[:160])
                except Exception:  # noqa: BLE001
                    snippet = ""
                if err.code in {401, 403}:
                    cat = "auth"
                elif err.code == 429:
                    cat = "rate_limit"
                elif err.code == 408 or err.code >= 500:
                    cat = "network"
                else:
                    cat = "rejected"
                detail = f" ({snippet})" if snippet else ""
                last_err = BrokerError(cat, f"{venue_label} HTTP {err.code}{detail}")
                last_err._http_status = err.code  # type: ignore[attr-defined]
                if is_idempotent and err.code in {429, 502, 503, 504} and attempt + 1 < max_attempts:
                    time.sleep(0.4 * (attempt + 1))
                    continue
                raise last_err from None
            except urllib.error.URLError as err:
                safe_reason = sanitize_text(str(err.reason))
                last_err = BrokerError("network", f"{venue_label} 网络连接失败：{safe_reason}")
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
            except (json.JSONDecodeError, UnicodeDecodeError):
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
