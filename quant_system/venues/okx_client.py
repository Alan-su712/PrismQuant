"""OKX Spot (欧易现货币币) V5 纯标准库适配器：自动 BTCUSDT<->BTC-USDT 映射 + Base64 HMAC-SHA256（硬锁 tdMode=cash）。"""

from __future__ import annotations

import math
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc, generate_client_order_id
from quant_system.venues.base import (
    TransportFn,
    VenueCapabilities,
    build_failover_bases,
    from_venue_symbol,
    get_cached_time_offset_ms,
    make_json_transport,
    ms_to_utc,
    to_float,
    to_venue_symbol,
    unpack_order_ref_args,
    unpack_place_limit_args,
)
from quant_system.venues.crypto_protocol import (
    DEFAULT_OKX_BASE_URL,
    IDEMPOTENT_HTTP_METHODS,
    OKX_FALLBACK_BASES,
    execute_okx_v5_signed_request,
    execute_public_request,
    filter_query_items,
    format_decimal as _fmt_decimal,
    sync_okx_server_time,
    unwrap_okx_v5_payload,
)

# re-exports restored after lint autofix
from quant_system.venues.crypto_protocol import format_okx_iso_timestamp as format_okx_timestamp  # noqa: F401  # re-export (restored after lint autofix)
from quant_system.venues.crypto_protocol import sign_okx_v5_base64 as okx_sign_base64  # noqa: F401  # re-export (restored after lint autofix)

_CASH_CCYS = {"USDT", "USD"}


def _assert_okx_spot_params(filtered: list[tuple[str, Any]]) -> None:
    for k, v in filtered:
        if k == "instType" and str(v).upper() != "SPOT":
            raise BrokerError("blocked", f"OKX 通道严禁访问非 SPOT 品种: {v}")


def _normalize_okx_status(raw_state: Any) -> str:
    s = str(raw_state or "").strip().lower()
    if s == "filled":
        return "FILLED"
    if s in {"canceled", "cancelled", "mmp_canceled"}:
        return "CANCELED"
    if s == "partially_filled":
        return "PARTIALLY_FILLED"
    if s == "live":
        return "OPEN"
    return s.upper() if s else "UNKNOWN"


class OKXSpotClient:
    """OKX V5 纯现货币币客户端（硬锁 instType='SPOT' 且 tdMode='cash'，严禁全仓/逐仓杠杆与永续合约）。"""

    venue_id = "okx"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="okx",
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
        passphrase: str = "",
        base_url: str = DEFAULT_OKX_BASE_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.base_url = str(base_url or DEFAULT_OKX_BASE_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._passphrase = str(passphrase or "").strip()
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("okx") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._transport = transport or make_json_transport(venue_label="OKX Spot")
        self._order_symbols: dict[str, str] = {}
        self._last_prices: dict[str, float] = {}

    def _set_base_url(self, base: str) -> None:
        self.base_url = base

    def sync_server_time(self) -> int:
        """调用 OKX 公共授时接口 /api/v5/public/time 校准本机时钟偏移，防止 50102 时间戳过期拒签。"""
        self._time_offset_ms = sync_okx_server_time(
            self._transport,
            self.base_url,
            timeout=self.timeout,
            cache_key="okx",
            clock=self._clock,
            persist_cache=self._auto_sync_time,
            fallback_bases=OKX_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
            default_offset_ms=self._time_offset_ms,
        )
        self._time_synced = True
        return self._time_offset_ms

    def _signed_timestamp_dt(self) -> datetime:
        return ensure_utc(self._clock()) + timedelta(milliseconds=self._time_offset_ms)

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret and self._passphrase)

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, OKX_FALLBACK_BASES)

    def _public_request(self, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None) -> list[Any]:
        filtered = filter_query_items(params)
        _assert_okx_spot_params(filtered)
        return execute_public_request(
            self._transport,
            self.base_url,
            path,
            filtered,
            timeout=self.timeout,
            venue_label="OKX Spot",
            unwrap_fn=lambda p: unwrap_okx_v5_payload(p, venue_label="OKX"),
            fallback_bases=OKX_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
        )

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: list[tuple[str, Any]] | dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置完整的 OKX API Key / Secret / Passphrase")
        verb = method.upper()
        filtered = filter_query_items(params) if verb in IDEMPOTENT_HTTP_METHODS else []
        if verb in IDEMPOTENT_HTTP_METHODS:
            _assert_okx_spot_params(filtered)
            body_obj = None
        else:
            body_obj = dict(json_body or {})
            if "tdMode" in body_obj and str(body_obj["tdMode"]).lower() != "cash":
                raise BrokerError("blocked", f"OKX 通道严禁开启保证金/合约模式 (tdMode={body_obj['tdMode']})")
            inst_id = str(body_obj.get("instId") or "").upper()
            if inst_id.endswith("-SWAP") or "-FUTURES" in inst_id:
                raise BrokerError("blocked", f"OKX 通道严禁交易永续/交割合约: {inst_id}")

        return execute_okx_v5_signed_request(
            self._transport,
            verb,
            self.base_url,
            path,
            api_key=self._api_key,
            api_secret=self._api_secret,
            passphrase=self._passphrase,
            timestamp_ms_fn=self._signed_timestamp_dt,
            params=filtered,
            json_body=body_obj,
            timeout=self.timeout,
            venue_label="OKX",
            fallback_bases=OKX_FALLBACK_BASES,
            resync_fn=self.sync_server_time,
            pre_sync_fn=self.sync_server_time if (self._auto_sync_time and not self._time_synced) else None,
            cache_key="okx",
            clear_cache_on_drift=self._auto_sync_time,
            on_base_switch=self._set_base_url,
            dict_only=True,
        )

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        wanted_internal = [from_venue_symbol(s, self.venue_id) for s in symbols if str(s).strip()]
        if not wanted_internal:
            return {}
        wanted_set = set(wanted_internal)
        rows = self._public_request("/api/v5/market/tickers", [("instType", "SPOT")])
        now = ensure_utc(self._clock())
        out: dict[str, Quote] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            internal_sym = from_venue_symbol(str(row.get("instId") or ""), self.venue_id)
            if not internal_sym or internal_sym not in wanted_set:
                continue
            bid = to_float(row.get("bidPx"))
            ask = to_float(row.get("askPx"))
            last = to_float(row.get("last"))
            if last <= 0 and bid > 0 and ask > 0:
                last = round((bid + ask) / 2.0, 8)
            if last > 0:
                self._last_prices[internal_sym] = last
            ts = ms_to_utc(row.get("ts"), fallback=now)
            out[internal_sym] = Quote(symbol=internal_sym, bid=bid, ask=ask, last=last, timestamp=ts)
        return out

    def _candles(
        self,
        symbol: str,
        *,
        bar: str,
        start: datetime | None,
        end: datetime | None,
        limit: int,
    ) -> list[Bar]:
        inst_id = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(inst_id, self.venue_id)
        params: list[tuple[str, Any]] = [
            ("instId", inst_id),
            ("bar", bar),
            ("limit", min(300, max(1, int(limit)))),
        ]
        if end is not None:
            params.append(("after", int(ensure_utc(end).timestamp() * 1000) + 1))

        rows = self._public_request("/api/v5/market/candles", params)
        start_utc = ensure_utc(start) if start is not None else None
        end_utc = ensure_utc(end) if end is not None else None

        bars: list[Bar] = []
        for item in rows:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            ts = ms_to_utc(item[0])
            if start_utc is not None and ts < start_utc:
                continue
            if end_utc is not None and ts > end_utc:
                continue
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
        return self._candles(symbol, bar="1D", start=start, end=end, limit=min(300, max(30, int(days))))

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        return self._candles(symbol, bar="1m", start=start, end=end, limit=300)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct = str(account_id or "okx-spot").strip() or "okx-spot"
        data = self._signed_request("GET", "/api/v5/account/balance")
        if not data:
            return acct, 0.0, {}
        details = data[0].get("details") or []
        if not isinstance(details, list):
            details = []

        cash = 0.0
        positions: dict[str, Position] = {}
        for row in details:
            if not isinstance(row, dict):
                continue
            ccy = str(row.get("ccy") or "").strip().upper()
            if not ccy:
                continue
            liab = to_float(row.get("liab"))
            if liab > 1e-6:
                raise BrokerError("blocked", f"检测到 OKX {ccy} 杠杆负债 ({liab})，系统仅支持纯现货币币")
            cash_bal = to_float(row.get("cashBal", row.get("eq")))
            avail_bal = to_float(row.get("availBal"), default=cash_bal)
            if cash_bal < -1e-6:
                raise BrokerError("blocked", f"检测到 OKX {ccy} 负余额 ({cash_bal})，已阻断")
            if ccy == "USDT":
                cash = round(max(0.0, avail_bal), 6)
                continue
            if ccy in _CASH_CCYS or cash_bal <= 1e-8:
                continue
            sym = f"{ccy}USDT"
            avg_px = to_float(
                row.get("openAvgPx") or row.get("accAvgPx"),
                default=self._last_prices.get(sym, 0.0),
            )
            mkt_val = to_float(row.get("eqUsd"), default=round(cash_bal * avg_px, 4))
            positions[sym] = Position(symbol=sym, quantity=cash_bal, avg_price=avg_px, market_value=mkt_val)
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
        params: list[tuple[str, Any]] = [("instType", "SPOT")]
        if symbol:
            params.append(("instId", to_venue_symbol(symbol, self.venue_id)))
        rows = self._signed_request("GET", "/api/v5/trade/orders-pending", params=params)
        orders: list[OpenOrder] = []
        for row in rows:
            oid = str(row.get("ordId") or "").strip()
            sym = from_venue_symbol(str(row.get("instId") or ""), self.venue_id)
            if not oid or not sym:
                continue
            status = _normalize_okx_status(row.get("state"))
            if status in {"FILLED", "CANCELED", "REJECTED"}:
                continue
            self._order_symbols[oid] = sym
            orders.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=str(row.get("side") or "").strip().upper(),
                    quantity=to_float(row.get("sz")),
                    filled_quantity=to_float(row.get("accFillSz")),
                    limit_price=to_float(row.get("px")),
                    status=status,
                    created_at=ms_to_utc(row.get("cTime"), fallback=ref),
                )
            )
        return orders

    def _resolve_inst_and_ord_id(self, order_id: str, explicit_symbol: str | None) -> tuple[str, str]:
        raw = str(order_id or "").strip()
        if ":" in raw:
            prefix, oid = raw.split(":", 1)
            return to_venue_symbol(explicit_symbol or prefix, self.venue_id), oid.strip()
        if explicit_symbol:
            return to_venue_symbol(explicit_symbol, self.venue_id), raw
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        self.open_orders()
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        raise BrokerError("rejected", f"OKX Spot 订单 {raw} 缺少对应交易对 instId")

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        kw = dict(kwargs)
        explicit_cid = kw.pop("client_order_id", None) or kw.pop("clOrdId", None)
        _acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kw)
        inst_id = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(inst_id, self.venue_id)
        norm_side = str(side or "").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"OKX 不支持的委托方向：{side}")
        if not (math.isfinite(float(qty)) and math.isfinite(float(limit_price))) or qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "OKX 下单数量与限价必须为有限正数 (> 0)")
        qty_str = _fmt_decimal(qty, 8 if float(qty) < 0.001 else 6)
        px_str = _fmt_decimal(limit_price, 8 if float(limit_price) < 0.01 else 6)
        if to_float(qty_str, 0.0) <= 0.0 or to_float(px_str, 0.0) <= 0.0:
            raise BrokerError("rejected", "OKX 下单数量或限价经精度规整后为 0")

        cl_ord_id = str(explicit_cid or generate_client_order_id("PQOKS"))
        # 硬锁纯现货币币模式：tdMode="cash", ordType="limit"
        body = {
            "instId": inst_id,
            "tdMode": "cash",
            "side": norm_side.lower(),
            "ordType": "limit",
            "sz": qty_str,
            "px": px_str,
            "clOrdId": cl_ord_id,
        }
        rows = self._signed_request("POST", "/api/v5/trade/order", json_body=body)
        if not rows:
            raise BrokerError("other", "OKX 下单返回空 data")
        first = rows[0]
        s_code = str(first.get("sCode", "0")).strip()
        if s_code != "0":
            raise BrokerError("rejected", f"OKX 下单被拒绝 ({s_code}): {first.get('sMsg')}")
        oid = str(first.get("ordId") or "").strip()
        if not oid:
            raise BrokerError("other", "OKX 下单未返回有效 ordId")
        self._order_symbols[oid] = internal_sym
        return oid

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        inst_id, raw_oid = self._resolve_inst_and_ord_id(order_id, explicit_sym)
        rows = self._signed_request(
            "POST",
            "/api/v5/trade/cancel-order",
            json_body={"instId": inst_id, "ordId": raw_oid},
        )
        if rows and str(rows[0].get("sCode", "0")).strip() != "0":
            raise BrokerError("rejected", f"OKX 撤单失败: {rows[0].get('sMsg')}")

    def get_order_by_client_id(
        self,
        client_order_id: str,
        *,
        symbol: str | None = None,
    ) -> dict[str, Any] | None:
        cid = str(client_order_id or "").strip()
        if not cid:
            return None
        venue_sym = to_venue_symbol(symbol, self.venue_id) if symbol else None
        if not venue_sym:
            rows = self._signed_request("GET", "/api/v5/trade/orders-pending", params=[("instType", "SPOT")])
            for row in (rows if isinstance(rows, list) else []):
                if isinstance(row, dict) and str(row.get("clOrdId") or "").strip() == cid:
                    oid = str(row.get("ordId") or "").strip()
                    sym = from_venue_symbol(str(row.get("instId") or ""), self.venue_id)
                    if oid:
                        self._order_symbols[oid] = sym
                    return {
                        "order_id": oid,
                        "client_order_id": cid,
                        "symbol": sym,
                        "side": str(row.get("side") or "").strip().upper(),
                        "quantity": to_float(row.get("sz")),
                        "filled_quantity": to_float(row.get("accFillSz")),
                        "limit_price": to_float(row.get("px")),
                        "status": _normalize_okx_status(row.get("state")),
                    }
            return None
        try:
            rows = self._signed_request(
                "GET",
                "/api/v5/trade/order",
                params=[("instId", venue_sym), ("clOrdId", cid)],
            )
        except BrokerError as err:
            from quant_system.venues.perps.base import is_order_not_found_error

            if is_order_not_found_error(err):
                return None
            raise
        if not rows or not isinstance(rows[0], dict):
            return None
        item = rows[0]
        oid = str(item.get("ordId") or "").strip()
        sym = from_venue_symbol(str(item.get("instId") or venue_sym), self.venue_id)
        if oid:
            self._order_symbols[oid] = sym
        return {
            "order_id": oid,
            "client_order_id": str(item.get("clOrdId") or cid),
            "symbol": sym,
            "side": str(item.get("side") or "").strip().upper(),
            "quantity": to_float(item.get("sz")),
            "filled_quantity": to_float(item.get("accFillSz")),
            "limit_price": to_float(item.get("px")),
            "status": _normalize_okx_status(item.get("state")),
        }

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        inst_id, raw_oid = self._resolve_inst_and_ord_id(order_id, explicit_sym)
        rows = self._signed_request(
            "GET",
            "/api/v5/trade/order",
            params=[("instId", inst_id), ("ordId", raw_oid)],
        )
        if not rows:
            raise BrokerError("other", f"OKX 未找到订单详情: {raw_oid}")
        item = rows[0]
        return _normalize_okx_status(item.get("state")), to_float(item.get("accFillSz"))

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
                    "message": "OKX Spot 公开行情未返回有效 BTC-USDT 报价",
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
                    "message": f"OKX 公开实时行情正常 ({latency_ms:.0f}ms，免密钥可运行加密模拟盘)",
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
                "message": f"OKX Spot 行情与账户鉴权正常 · 长连接热延迟 {auth_ms:.0f}ms（总耗时 {total_ms:.0f}ms）",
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
                "message": f"OKX Spot 连通测试失败：{err}",
            }
