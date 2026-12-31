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
    confirmed_fill,
    SpotPosition,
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
    spot_limit_terms,
    spot_available,
    verified_spot_open_orders,
    verified_spot_order,
    verified_spot_submission,
    verify_order_terms,
    unpack_place_limit_args,
)
from quant_system.venues.crypto_protocol import (
    guarded_spot_submission,
    DEFAULT_OKX_BASE_URL,
    IDEMPOTENT_HTTP_METHODS,
    OKX_FALLBACK_BASES,
    execute_okx_v5_signed_request,
    execute_public_request,
    filter_query_items,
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
            strict_rows=path == "/api/v5/trade/orders-pending",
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
        if not isinstance(data, list) or len(data) != 1 or not isinstance(data[0], dict):
            raise BrokerError("blocked", "OKX 交易账户余额快照缺失或存在歧义")
        details = data[0].get("details")
        if not isinstance(details, list):
            raise BrokerError("blocked", "OKX 缺少账户资产明细")

        cash = 0.0
        positions: dict[str, Position] = {}
        seen: set[str] = set()
        for row in details:
            if not isinstance(row, dict) or not isinstance(row.get("ccy"), str):
                raise BrokerError("blocked", "OKX 现货资产明细无效")
            ccy = row["ccy"].strip().upper()
            if not ccy or ccy in seen:
                raise BrokerError("blocked", "OKX 资产币种缺失或重复")
            seen.add(ccy)
            if to_float(row.get("liab", 0), -1.0) != 0:
                raise BrokerError("blocked", "OKX 杠杆负债未知或非零，仅支持纯现货")
            # 统一账户权益可能含衍生品盈亏，不能用 eq 代替现货数量。
            cash_bal = to_float(row.get("cashBal"), -1.0)
            avail_bal = to_float(row.get("availBal", 0), -1.0)
            if not 0 <= avail_bal <= cash_bal:
                raise BrokerError("blocked", "OKX 可用余额与现货总量不符")
            avail_bal = min(spot_available(row.get("availBal", 0)), spot_available(row["cashBal"]))
            if ccy == "USDT":
                cash = avail_bal
                continue
            if ccy in _CASH_CCYS or cash_bal == 0:
                continue
            sym = f"{ccy}USDT"
            avg_px = to_float(
                row.get("openAvgPx") or row.get("accAvgPx"),
                default=self._last_prices.get(sym, 0.0),
            )
            mkt_val = to_float(row.get("eqUsd"), default=round(cash_bal * avg_px, 4))
            positions[sym] = SpotPosition(symbol=sym, quantity=cash_bal, available_quantity=avail_bal, avg_price=avg_px, market_value=mkt_val)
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
        page_size = 100
        params: list[tuple[str, Any]] = [("instType", "SPOT"), ("limit", page_size)]
        if symbol:
            params.append(("instId", to_venue_symbol(symbol, self.venue_id)))
        rows = self._signed_request("GET", "/api/v5/trade/orders-pending", params=params)
        rows = verified_spot_open_orders(rows, "sz", id_key="ordId", symbol_key="instId")
        if len(rows) >= page_size:
            raise BrokerError("blocked", "OKX 现货挂单首个分页已满，无法核实完整列表")
        orders: list[OpenOrder] = []
        for row in rows:
            oid = str(row["ordId"]).strip()
            sym = from_venue_symbol(row["instId"], self.venue_id)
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

    def place_limit(self, *args: Any, report_submission: Any = None, pre_submit_check: Callable[[], bool] | None = None, **kwargs: Any) -> str:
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
        qty_str, px_str = spot_limit_terms(self, inst_id, norm_side, qty, limit_price, report_submission)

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
        with guarded_spot_submission(pre_submit_check):
            rows = self._signed_request("POST", "/api/v5/trade/order", json_body=body)
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            raise BrokerError("other", "OKX 下单未返回唯一回执")
        first = rows[0]
        s_code = str(first.get("sCode")).strip()
        if not s_code.isdecimal():
            raise BrokerError("other", "OKX 下单回执不明确，须查单确认")
        oid = verified_spot_submission(
            first, inst_id, norm_side, float(qty_str), cl_ord_id, quantity_key="sz", client_key="clOrdId",
            fill_key="accFillSz", symbol_key="instId", id_key="ordId", status_key="state",
            report=report_submission, rejected=s_code != "0", price=float(px_str),
        )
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
                    row = verified_spot_order(row, to_venue_symbol(sym, self.venue_id), id_key="ordId",
                                              symbol_key="instId", client_ref=("clOrdId", cid))
                    if oid:
                        self._order_symbols[oid] = sym
                    return {
                        "order_id": oid,
                        "client_order_id": cid,
                        "symbol": sym,
                        "side": str(row.get("side") or "").strip().upper(),
                        "quantity": to_float(row.get("sz")),
                        "filled_quantity": confirmed_fill(row.get("accFillSz"), row.get("state")),
                        "limit_price": to_float(row.get("price")),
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
        item = verified_spot_order(rows, venue_sym, id_key="ordId", symbol_key="instId", client_ref=("clOrdId", cid))
        oid = str(item["ordId"]).strip()
        sym = from_venue_symbol(item["instId"], self.venue_id)
        if oid:
            self._order_symbols[oid] = sym
        return {
            "order_id": oid,
            "client_order_id": item["clOrdId"],
            "symbol": sym,
            "side": str(item.get("side") or "").strip().upper(),
            "quantity": to_float(item.get("sz")),
            "filled_quantity": confirmed_fill(item.get("accFillSz"), item.get("state")),
            "limit_price": to_float(item.get("price")),
            "status": _normalize_okx_status(item.get("state")),
        }

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        inst_id, raw_oid = self._resolve_inst_and_ord_id(order_id, explicit_sym)
        rows = self._signed_request(
            "GET",
            "/api/v5/trade/order",
            params=[("instId", inst_id), ("ordId", raw_oid)],
        )
        if not isinstance(rows, list) or not rows:
            raise BrokerError("other", f"OKX 未找到订单详情: {raw_oid}")
        item = verified_spot_order(rows, inst_id, raw_oid, id_key="ordId", symbol_key="instId")
        verify_order_terms(item, expected_order, "sz", "clOrdId")
        status = _normalize_okx_status(item.get("state"))
        return status, confirmed_fill(item.get("accFillSz"), status)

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
