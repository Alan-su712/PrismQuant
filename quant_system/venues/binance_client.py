"""Binance Spot (币安现货) 纯标准库适配器：零密钥免费实时行情/K线 + HMAC-SHA256 现货交易（严禁合约/杠杆）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    TransportFn,
    VenueCapabilities,
    build_failover_bases,
    clear_cached_time_offset_ms,
    compute_server_time_offset_ms,
    decode_transport_result,
    from_venue_symbol,
    get_cached_time_offset_ms,
    is_timestamp_drift_error,
    make_json_transport,
    ms_to_utc,
    set_cached_time_offset_ms,
    to_float,
    to_venue_symbol,
    unpack_order_ref_args,
    unpack_place_limit_args,
)

DEFAULT_BINANCE_BASE_URL = "https://api.binance.com"
BINANCE_SPOT_FALLBACK_BASES: tuple[str, ...] = (
    "https://api.binance.com",
    "https://api3.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
    "https://api4.binance.com",
    "https://api-gcp.binance.com",
)
_CASH_ASSETS = {"USDT", "USD"}
_FORBIDDEN_SUBSTRINGS = ("/fapi", "/dapi", "fapi.", "dapi.", "futures", "/sapi/v1/margin")


def binance_hmac_sha256(query_string: str, api_secret: str) -> str:
    """计算 Binance V3 标准 HMAC-SHA256 十六进制签名。"""
    return hmac.new(
        api_secret.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _fmt_decimal(value: float, decimals: int = 8) -> str:
    text = f"{float(value):.{decimals}f}".rstrip("0").rstrip(".")
    return text if text and text != "-0" else "0"


def _assert_spot_only_url(url_or_path: str) -> None:
    lower = url_or_path.lower()
    for token in _FORBIDDEN_SUBSTRINGS:
        if token in lower:
            raise BrokerError("blocked", f"Binance 通道严禁访问合约或杠杆接口: {token}")


class BinanceSpotClient:
    """币安纯现货 REST 客户端（/api/v3，严禁 /fapi 与 /dapi）。"""

    venue_id = "binance"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="binance",
        market_track="crypto_spot",
        supports_public_quotes_without_key=True,
        supports_fractional_qty=True,
        session_24_7=True,
        spot_only=True,
        qty_decimals=6,
        price_decimals=6,
    )

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = DEFAULT_BINANCE_BASE_URL,
        recv_window: int = 5000,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        clean_base = str(base_url or DEFAULT_BINANCE_BASE_URL).strip().rstrip("/")
        _assert_spot_only_url(clean_base)
        self.base_url = clean_base
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.recv_window = max(1000, int(recv_window))
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("binance_spot") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._transport = transport or make_json_transport(venue_label="Binance Spot")
        self._order_symbols: dict[str, str] = {}
        self._last_prices: dict[str, float] = {}

    def sync_server_time(self) -> int:
        """调用币安免费公共授时接口 /api/v3/time 校准本机时钟偏移，彻底根治 -1021 时间超前拒签。"""
        t0 = int(ensure_utc(self._clock()).timestamp() * 1000)
        payload = self._public_request("/api/v3/time")
        t1 = int(ensure_utc(self._clock()).timestamp() * 1000)
        if isinstance(payload, dict) and payload.get("serverTime"):
            srv_ms = int(payload["serverTime"])
            self._time_offset_ms = compute_server_time_offset_ms(t0, t1, srv_ms)
            self._time_synced = True
            if self._auto_sync_time:
                set_cached_time_offset_ms("binance_spot", self._time_offset_ms)
        return self._time_offset_ms

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _check_error_payload(self, payload: Any) -> None:
        if isinstance(payload, dict) and "code" in payload and "msg" in payload:
            code = payload.get("code")
            if isinstance(code, int) and code < 0:
                cat = "auth" if code in {-2014, -2015, -1022} else "rejected"
                raise BrokerError(cat, f"Binance 错误 ({code}): {payload.get('msg')}")

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, BINANCE_SPOT_FALLBACK_BASES)

    def _public_request(self, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None) -> Any:
        _assert_spot_only_url(path)
        rel = path if path.startswith("/") else f"/{path}"
        qs = ""
        if params:
            items = list(params.items()) if isinstance(params, dict) else list(params)
            filtered = [(k, v) for k, v in items if v is not None and v != ""]
            if filtered:
                qs = f"?{urllib.parse.urlencode(filtered)}"

        last_err: BrokerError | None = None
        for base in self._candidate_bases():
            url = f"{base}{rel}{qs}"
            try:
                raw = self._transport("GET", url, {}, None, self.timeout)
                payload = decode_transport_result(raw, "Binance Spot")
                self._check_error_payload(payload)
                if base != self.base_url:
                    self.base_url = base
                return payload
            except BrokerError as err:
                last_err = err
                if err.category == "network":
                    continue
                raise
        assert last_err is not None
        raise last_err

    def _signed_request(
        self,
        method: str,
        path: str,
        params: list[tuple[str, Any]] | dict[str, Any] | None = None,
    ) -> Any:
        _assert_spot_only_url(path)
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Binance Spot API Key / Secret")
        if self._auto_sync_time and not self._time_synced:
            try:
                self.sync_server_time()
            except Exception:  # noqa: BLE001
                pass
        rel = path if path.startswith("/") else f"/{path}"
        base_items: list[tuple[str, Any]] = []
        if params:
            raw_items = list(params.items()) if isinstance(params, dict) else list(params)
            base_items.extend((k, v) for k, v in raw_items if v is not None and v != "")
        headers = {"X-MBX-APIKEY": self._api_key}
        verb = method.upper()
        body = b"" if verb in {"POST", "DELETE", "PUT"} else None
        # 仅只读 GET 支持多节点自动容灾重试，POST/DELETE 绝不自动重放以防重复下单
        bases = self._candidate_bases() if verb == "GET" else [self.base_url]

        def _execute_once() -> Any:
            items = list(base_items)
            ts_ms = int(ensure_utc(self._clock()).timestamp() * 1000) + self._time_offset_ms
            items.append(("recvWindow", self.recv_window))
            items.append(("timestamp", ts_ms))
            query_str = urllib.parse.urlencode(items)
            signature = binance_hmac_sha256(query_str, self._api_secret)
            last_err: BrokerError | None = None
            for base in bases:
                url = f"{base}{rel}?{query_str}&signature={signature}"
                try:
                    raw = self._transport(verb, url, headers, body, self.timeout)
                    payload = decode_transport_result(raw, "Binance Spot")
                    self._check_error_payload(payload)
                    if base != self.base_url:
                        self.base_url = base
                    return payload
                except BrokerError as err:
                    last_err = err
                    if err.category == "network" and verb == "GET":
                        continue
                    raise
            assert last_err is not None
            raise last_err

        try:
            return _execute_once()
        except BrokerError as err:
            if is_timestamp_drift_error(err):
                if self._auto_sync_time:
                    clear_cached_time_offset_ms("binance_spot")
                self.sync_server_time()
                return _execute_once()
            raise

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        wanted = [to_venue_symbol(s, self.venue_id) for s in symbols if str(s).strip()]
        if not wanted:
            return {}
        if len(wanted) == 1:
            payload = self._public_request("/api/v3/ticker/bookTicker", {"symbol": wanted[0]})
            rows = [payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        else:
            symbols_json = json.dumps(wanted, separators=(",", ":"))
            payload = self._public_request("/api/v3/ticker/bookTicker", {"symbols": symbols_json})
            rows = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])

        wanted_set = set(wanted)
        now = ensure_utc(self._clock())
        out: dict[str, Quote] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
            if not sym or sym not in wanted_set:
                continue
            bid = to_float(row.get("bidPrice"))
            ask = to_float(row.get("askPrice"))
            last = to_float(row.get("lastPrice"))
            if last <= 0 and bid > 0 and ask > 0:
                last = round((bid + ask) / 2.0, 8)
            if last > 0:
                self._last_prices[sym] = last
            ts = ms_to_utc(row.get("time"), fallback=now)
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts)
        return out

    def _klines(
        self,
        symbol: str,
        *,
        interval: str,
        start: datetime | None,
        end: datetime | None,
        limit: int,
    ) -> list[Bar]:
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(venue_sym, self.venue_id)
        params: dict[str, Any] = {
            "symbol": venue_sym,
            "interval": interval,
            "limit": min(1000, max(1, int(limit))),
        }
        if start is not None:
            params["startTime"] = int(ensure_utc(start).timestamp() * 1000)
        if end is not None:
            params["endTime"] = int(ensure_utc(end).timestamp() * 1000)

        rows = self._public_request("/api/v3/klines", params)
        if not isinstance(rows, list):
            return []
        bars: list[Bar] = []
        for item in rows:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            ts = ms_to_utc(item[0])
            o = to_float(item[1])
            h = to_float(item[2])
            l = to_float(item[3])
            c = to_float(item[4])
            v = to_float(item[5])
            if c <= 0 or h <= 0 or l <= 0:
                continue
            bars.append(Bar(symbol=internal_sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]:
        return self._klines(symbol, interval="1d", start=start, end=end, limit=max(30, int(days)))

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        return self._klines(symbol, interval="1m", start=start, end=end, limit=1000)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct = str(account_id or "binance-spot").strip() or "binance-spot"
        payload = self._signed_request("GET", "/api/v3/account")
        if not isinstance(payload, dict):
            raise BrokerError("other", "Binance 账户信息结构无效")
        balances = payload.get("balances")
        if not isinstance(balances, list):
            raise BrokerError("other", "Binance 账户缺少 balances 列表")

        cash = 0.0
        positions: dict[str, Position] = {}
        for row in balances:
            if not isinstance(row, dict):
                continue
            asset = str(row.get("asset") or "").strip().upper()
            if not asset:
                continue
            free = to_float(row.get("free"))
            locked = to_float(row.get("locked"))
            total = free + locked
            if asset == "USDT":
                cash = round(free, 6)
                continue
            if asset in _CASH_ASSETS or total <= 1e-8:
                continue
            sym = f"{asset}USDT"
            px = self._last_prices.get(sym, 0.0)
            mkt_val = round(total * px, 4) if px > 0 else 0.0
            positions[sym] = Position(symbol=sym, quantity=total, avg_price=px, market_value=mkt_val)
        return acct, cash, positions

    def open_orders(
        self,
        account_id: str | None = None,
        *,
        symbol: str | None = None,
        now: datetime | None = None,
    ) -> list[OpenOrder]:
        del account_id
        ref = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = to_venue_symbol(symbol, self.venue_id)
        rows = self._signed_request("GET", "/api/v3/openOrders", params)
        if not isinstance(rows, list):
            return []
        orders: list[OpenOrder] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("orderId") or "").strip()
            sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
            if not oid or not sym:
                continue
            self._order_symbols[oid] = sym
            orders.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=str(row.get("side") or "").strip().upper(),
                    quantity=to_float(row.get("origQty")),
                    filled_quantity=to_float(row.get("executedQty")),
                    limit_price=to_float(row.get("price")),
                    status=str(row.get("status") or "NEW").strip().upper(),
                    created_at=ms_to_utc(row.get("time"), fallback=ref),
                )
            )
        return orders

    def _resolve_order_symbol_and_id(self, order_id: str, explicit_symbol: str | None) -> tuple[str, str]:
        raw = str(order_id or "").strip()
        if ":" in raw:
            prefix, oid = raw.split(":", 1)
            sym = to_venue_symbol(explicit_symbol or prefix, self.venue_id)
            return sym, oid.strip()
        if explicit_symbol:
            return to_venue_symbol(explicit_symbol, self.venue_id), raw
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        self.open_orders()
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        raise BrokerError("rejected", f"Binance Spot 订单 {raw} 缺少对应交易对 symbol")

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        _acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(venue_sym, self.venue_id)
        norm_side = str(side or "").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"Binance 不支持的委托方向：{side}")
        if qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "Binance 下单数量与限价必须大于 0")

        params = [
            ("symbol", venue_sym),
            ("side", norm_side),
            ("type", "LIMIT"),
            ("timeInForce", "GTC"),
            ("quantity", _fmt_decimal(qty, 6)),
            ("price", _fmt_decimal(limit_price, 6)),
        ]
        resp = self._signed_request("POST", "/api/v3/order", params)
        if not isinstance(resp, dict) or resp.get("orderId") is None:
            raise BrokerError("other", "Binance 下单返回缺少 orderId")
        oid = str(resp["orderId"])
        self._order_symbols[oid] = internal_sym
        return oid

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        self._signed_request(
            "DELETE",
            "/api/v3/order",
            [("symbol", venue_sym), ("orderId", raw_oid)],
        )

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        resp = self._signed_request(
            "GET",
            "/api/v3/order",
            [("symbol", venue_sym), ("orderId", raw_oid)],
        )
        if not isinstance(resp, dict):
            raise BrokerError("other", "Binance 订单状态返回无效")
        status = str(resp.get("status") or "").strip().upper()
        if status == "CANCELED":
            status = "CANCELED"
        filled = to_float(resp.get("executedQty"))
        return status, filled

    def test_connection(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            q = self.quotes(["BTCUSDT"])
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            pub_ok = "BTCUSDT" in q and q["BTCUSDT"].mid > 0
            if not pub_ok:
                return {
                    "ok": False,
                    "venue": self.venue_id,
                    "market_track": self.market_track,
                    "public_quotes_ok": False,
                    "auth_configured": self.has_credentials(),
                    "auth_ok": None,
                    "latency_ms": latency_ms,
                    "message": "Binance Spot 公开行情未返回有效 BTCUSDT 报价",
                }
            if not self.has_credentials():
                return {
                    "ok": True,
                    "venue": self.venue_id,
                    "market_track": self.market_track,
                    "public_quotes_ok": True,
                    "auth_configured": False,
                    "auth_ok": None,
                    "latency_ms": latency_ms,
                    "message": f"Binance 公开实时行情正常 ({latency_ms:.0f}ms，免密钥可运行加密模拟盘)",
                }
            if self._auto_sync_time and not self._time_synced:
                try:
                    self.sync_server_time()
                except Exception:  # noqa: BLE001
                    pass
            t_auth = time.perf_counter()
            self.account_snapshot()
            auth_ms = round((time.perf_counter() - t_auth) * 1000.0, 2)
            total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": True,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": True,
                "auth_configured": True,
                "auth_ok": True,
                "latency_ms": auth_ms,
                "auth_latency_ms": auth_ms,
                "total_latency_ms": total_ms,
                "message": f"Binance Spot 行情与账户鉴权正常 · 长连接热延迟 {auth_ms:.0f}ms（总耗时 {total_ms:.0f}ms）",
            }
        except BrokerError as err:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": err.category == "auth",
                "auth_configured": self.has_credentials(),
                "auth_ok": False if self.has_credentials() else None,
                "latency_ms": latency_ms,
                "message": f"Binance Spot 连通测试失败：{err}",
            }
