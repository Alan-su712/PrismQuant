"""Bitget Spot V2 纯标准库真实协议适配器（免密钥 7x24 行情/K 线 + HMAC-SHA256 签名现货交易）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import time
import urllib.parse
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    confirmed_fill,
    SpotPosition,
    TransportFn,
    VenueCapabilities,
    decode_transport_result,
    from_venue_symbol,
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

DEFAULT_BITGET_BASE_URL = "https://api.bitget.com"


def bitget_sign(
    timestamp_ms: str,
    method: str,
    request_path: str,
    query_str: str,
    body_str: str,
    api_secret: str,
) -> str:
    """Bitget V2 官方 HMAC-SHA256 + Base64 签名算法。"""
    full_path = f"{request_path}?{query_str}" if query_str else request_path
    prehash = f"{timestamp_ms}{method.upper()}{full_path}{body_str}"
    digest = hmac.new(api_secret.encode("utf-8"), prehash.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("ascii")


def _unwrap_bitget(payload: Any, label: str = "Bitget") -> Any:
    if not isinstance(payload, dict):
        raise BrokerError("other", f"{label} 返回非对象响应")
    code = str(payload.get("code", "")).strip()
    if code and code != "00000":
        msg = str(payload.get("msg") or f"code={code}")
        cat = "auth" if code in {"40001", "40002", "40003", "40006", "40009", "40014"} else "rejected"
        raise BrokerError(cat, f"{label} API 错误 ({code}): {msg}")
    return payload.get("data")


def _normalize_bitget_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in {"filled", "full_fill"}:
        return "FILLED"
    if s in {"cancelled", "canceled"}:
        return "CANCELED"
    if s in {"partially_filled", "partial_fill"}:
        return "PARTIALLY_FILLED"
    if s in {"live", "new", "init", "open"}:
        return "OPEN"
    return s.upper() or "UNKNOWN"


class BitgetSpotClient:
    """Bitget V2 现货交易与 7x24 公开行情适配器。"""

    venue_id = "bitget"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="bitget",
        market_track="crypto_spot",
        supports_public_quotes_without_key=True,
        supports_fractional_qty=True,
        session_24_7=True,
        spot_only=True,
        qty_decimals=6,
        price_decimals=4,
    )

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        passphrase: str = "",
        base_url: str = DEFAULT_BITGET_BASE_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        self.api_secret = str(api_secret or "").strip()
        self.passphrase = str(passphrase or "").strip()
        self.base_url = (str(base_url or DEFAULT_BITGET_BASE_URL).strip() or DEFAULT_BITGET_BASE_URL).rstrip("/")
        self.timeout = max(3.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._transport = transport or make_json_transport(venue_label="Bitget Spot")

    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret and self.passphrase)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        res = self._transport("GET", url, {"Accept": "application/json", "locale": "en-US"}, None, self.timeout)
        return _unwrap_bitget(decode_transport_result(res, "Bitget Spot"), "Bitget Spot")

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "Bitget 缺少 API Key / Secret / Passphrase")
        query_str = ""
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                query_str = urllib.parse.urlencode(clean)
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_ms = str(int(ensure_utc(self._clock()).timestamp() * 1000))
        sig = bitget_sign(ts_ms, method, path, query_str, body_str, self.api_secret)
        headers = {
            "ACCESS-KEY": self.api_key,
            "ACCESS-SIGN": sig,
            "ACCESS-TIMESTAMP": ts_ms,
            "ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "locale": "en-US",
        }
        url = f"{self.base_url}{path}" + (f"?{query_str}" if query_str else "")
        res = self._transport(method.upper(), url, headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        payload = decode_transport_result(res, "Bitget Spot")
        data = _unwrap_bitget(payload, "Bitget Spot")
        if path == "/api/v2/spot/trade/unfilled-orders" and not str(payload.get("code", "")).strip():
            raise BrokerError("blocked", "Bitget 现货挂单缺少返回状态")
        return data

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        want = {from_venue_symbol(s, "bitget") for s in symbols if str(s or "").strip()}
        if not want:
            return {}
        now = ensure_utc(self._clock())
        data = self._public_get("/api/v2/spot/market/tickers")
        out: dict[str, Quote] = {}
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, dict):
                    continue
                sym = from_venue_symbol(str(row.get("symbol") or ""), "bitget")
                if sym not in want:
                    continue
                last = to_float(row.get("lastPr"), 0.0)
                bid = to_float(row.get("bidPr"), last)
                ask = to_float(row.get("askPr"), last)
                if last <= 0:
                    last = (bid + ask) / 2.0 if bid > 0 and ask > 0 else max(bid, ask)
                if last <= 0:
                    continue
                ts = ms_to_utc(row.get("ts"), fallback=now)
                out[sym] = Quote(symbol=sym, bid=bid or last, ask=ask or last, last=last, timestamp=ts)
        return out

    def _fetch_candles(self, symbol: str, granularity: str, *, limit: int = 200) -> list[Bar]:
        norm_sym = from_venue_symbol(symbol, "bitget")
        v_sym = to_venue_symbol(norm_sym, "bitget")
        data = self._public_get(
            "/api/v2/spot/market/candles",
            {"symbol": v_sym, "granularity": granularity, "limit": max(10, min(1000, int(limit)))},
        )
        bars: list[Bar] = []
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, (list, tuple)) or len(row) < 6:
                    continue
                o = to_float(row[1], 0.0)
                h = to_float(row[2], o)
                lo = to_float(row[3], o)
                c = to_float(row[4], 0.0)
                v = max(0.0, to_float(row[5], 0.0))
                if o <= 0 or c <= 0:
                    continue
                bars.append(Bar(symbol=norm_sym, timestamp=ms_to_utc(row[0]), open=o, high=h, low=lo, close=c, volume=v))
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
        del start, end
        return self._fetch_candles(symbol, "1day", limit=max(30, min(1000, int(days))))

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        del start, end
        return self._fetch_candles(symbol, "1min", limit=200)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        data = self._signed_request("GET", "/api/v2/spot/account/assets")
        cash = 0.0
        positions: dict[str, Position] = {}
        if not isinstance(data, list):
            raise BrokerError("blocked", "Bitget 现货账户余额明细无效")
        seen: set[str] = set()
        for row in data:
            if not isinstance(row, dict) or not isinstance(row.get("coin"), str):
                raise BrokerError("blocked", "Bitget 现货资产明细无效")
            coin = row["coin"].strip().upper()
            if not coin or coin in seen:
                raise BrokerError("blocked", "Bitget 资产币种缺失或重复")
            seen.add(coin)
            avail = to_float(row.get("available"), -1.0)
            frozen = to_float(row.get("frozen"), -1.0)
            locked = to_float(row.get("locked", 0), -1.0)
            total = avail + frozen + locked
            if min(avail, frozen, locked) < 0 or not math.isfinite(total):
                raise BrokerError("blocked", "Bitget 可用或冻结数量无效")
            avail = spot_available(row["available"])
            if coin == "USDT":
                cash = avail
            elif total > 0:
                sym = f"{coin}USDT"
                positions[sym] = SpotPosition(symbol=sym, quantity=total, available_quantity=avail, avg_price=0.0, market_value=0.0)
        if positions:
            try:
                qs = self.quotes(list(positions.keys()))
                for sym, pos in list(positions.items()):
                    if sym in qs:
                        px = qs[sym].last
                        positions[sym] = SpotPosition(symbol=sym, quantity=pos.quantity, available_quantity=pos.available_quantity,
                                                      avg_price=px, market_value=pos.quantity * px)
            except BrokerError:
                pass
        return str(account_id or "bitget_spot"), cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None) -> list[OpenOrder]:
        del account_id
        now_dt = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        page_size = 100
        data = self._signed_request("GET", "/api/v2/spot/trade/unfilled-orders", params={"limit": page_size})
        rows = verified_spot_open_orders(data, "size")
        if len(rows) >= page_size:
            raise BrokerError("blocked", "Bitget 现货挂单首个分页已满，无法核实完整列表")
        out: list[OpenOrder] = []
        for row in rows:
            out.append(
                OpenOrder(
                    order_id=str(row["orderId"]).strip(),
                    symbol=from_venue_symbol(row["symbol"], "bitget"),
                    side=row["side"].strip().upper(),
                    quantity=to_float(row["size"]),
                    filled_quantity=to_float(row.get("baseVolume"), 0.0),
                    limit_price=to_float(row.get("priceAvg") or row.get("price"), 0.0),
                    status=_normalize_bitget_status(row.get("status")),
                    created_at=ms_to_utc(row.get("cTime"), fallback=now_dt),
                )
            )
        return out

    supports_native_client_order_id = True

    def place_limit(self, *args: Any, report_submission: Any = None, **kwargs: Any) -> str:
        client_order_id = kwargs.pop("client_order_id", None) or kwargs.pop("clientOid", None)
        _acct, sym, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        clean_side = str(side or "").strip().lower()
        if clean_side not in {"buy", "sell"}:
            raise BrokerError("rejected", f"Bitget 不支持的下单方向: {side}")
        size, price = spot_limit_terms(self, sym, clean_side, qty, limit_price, report_submission)
        body: dict[str, Any] = {
            "symbol": to_venue_symbol(sym, "bitget"),
            "side": clean_side,
            "orderType": "limit",
            "force": "gtc",
            "price": price,
            "size": size,
        }
        if client_order_id is not None and str(client_order_id).strip():
            body["clientOid"] = str(client_order_id).strip()[:40]
        data = self._signed_request("POST", "/api/v2/spot/trade/place-order", body=body)
        return verified_spot_submission(
            data, body["symbol"], clean_side, float(size), body.get("clientOid"), quantity_key="size",
            client_key="clientOid", fill_key="baseVolume", report=report_submission, price=float(price),
        )

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct, order_id, sym = unpack_order_ref_args(*args, **kwargs)
        if not order_id:
            raise BrokerError("rejected", "Bitget 撤单缺少 order_id")
        body: dict[str, Any] = {"orderId": order_id}
        if sym:
            body["symbol"] = to_venue_symbol(sym, "bitget")
        self._signed_request("POST", "/api/v2/spot/trade/cancel-order", body=body)

    def get_order_by_client_id(
        self,
        client_order_id: str,
        *,
        symbol: str | None = None,
    ) -> dict[str, Any] | None:
        cid = str(client_order_id or "").strip()[:40]
        if not cid:
            return None
        try:
            data = self._signed_request("GET", "/api/v2/spot/trade/orderInfo", params={"clientOid": cid})
        except BrokerError as err:
            from quant_system.venues.perps.base import is_order_not_found_error

            if is_order_not_found_error(err):
                return None
            raise
        if not data:
            return None
        item = verified_spot_order(data, to_venue_symbol(symbol or "", self.venue_id), client_ref=("clientOid", cid))
        return {
            "order_id": str(item["orderId"]).strip(),
            "client_order_id": item["clientOid"],
            "symbol": from_venue_symbol(item["symbol"], "bitget"),
            "side": str(item.get("side") or "").strip().upper(),
            "quantity": to_float(item.get("size"), 0.0),
            "filled_quantity": confirmed_fill(item.get("baseVolume"), item.get("status")),
            "limit_price": to_float(item.get("price"), 0.0),
            "status": _normalize_bitget_status(item.get("status")),
        }

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct, order_id, sym = unpack_order_ref_args(*args, **kwargs)
        data = self._signed_request("GET", "/api/v2/spot/trade/orderInfo", params={"orderId": order_id})
        item = verified_spot_order(data, to_venue_symbol(sym or "", self.venue_id), order_id)
        verify_order_terms(item, expected_order, "size", "clientOid")
        status = _normalize_bitget_status(item.get("status"))
        return status, confirmed_fill(item.get("baseVolume"), status)

    def test_connection(self) -> dict[str, Any]:
        t0 = time.monotonic()
        res: dict[str, Any] = {
            "ok": False,
            "venue": self.venue_id,
            "market_track": self.market_track,
            "public_quotes_ok": False,
            "authenticated": self.has_credentials(),
        }
        try:
            q = self.quotes(["BTCUSDT"])
            res["latency_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            if "BTCUSDT" in q:
                res["public_quotes_ok"] = True
                res["sample_symbol"] = "BTCUSDT"
                res["sample_price"] = round(q["BTCUSDT"].last, 2)
                res["ok"] = True
                res["message"] = f"Bitget Spot 公开行情连通 · BTCUSDT ${q['BTCUSDT'].last:,.2f} ({res['latency_ms']}ms)"
            if self.has_credentials():
                _, cash, positions = self.account_snapshot()
                res["account_ok"] = True
                res["cash_usd"] = round(cash, 2)
                res["positions_count"] = len(positions)
                res["message"] = (res.get("message") or "Bitget 账户连通") + f" · 账户 USDT ${cash:,.2f}"
        except BrokerError as exc:
            res["error"] = str(exc)
            res["message"] = str(exc)
        return res
