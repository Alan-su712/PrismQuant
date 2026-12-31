"""KuCoin Spot v1 纯标准库真实协议适配器（免密钥 7x24 行情/K 线 + API v2 HMAC-SHA256 签名）。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import time
import urllib.parse
import uuid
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
    verified_spot_order,
    verified_spot_submission,
    verify_order_terms,
    unpack_place_limit_args,
)

DEFAULT_KUCOIN_BASE_URL = "https://api.kucoin.com"
DEFAULT_KUCOIN_FUTURES_URL = "https://api-futures.kucoin.com"


def kucoin_sign(
    timestamp_ms: str,
    method: str,
    endpoint_with_query: str,
    body_str: str,
    api_secret: str,
    passphrase: str,
) -> tuple[str, str]:
    """KuCoin API v2 官方签名算法：返回 (KC-API-SIGN, 加密后的 KC-API-PASSPHRASE)。"""
    prehash = f"{timestamp_ms}{method.upper()}{endpoint_with_query}{body_str}"
    sig = base64.b64encode(
        hmac.new(api_secret.encode("utf-8"), prehash.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")
    enc_pass = base64.b64encode(
        hmac.new(api_secret.encode("utf-8"), passphrase.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")
    return sig, enc_pass


def _unwrap_kucoin(payload: Any, label: str = "KuCoin") -> Any:
    if not isinstance(payload, dict):
        raise BrokerError("other", f"{label} 返回非对象响应")
    code = str(payload.get("code", "")).strip()
    if code and code != "200000":
        msg = str(payload.get("msg") or f"code={code}")
        cat = "auth" if code.startswith("40000") else "rejected"
        raise BrokerError(cat, f"{label} API 错误 ({code}): {msg}")
    return payload.get("data")


def _confirmed_order_status(data: dict[str, Any]) -> tuple[str, float]:
    """不能将缺失的活动标记或字符串形式的假值解释成已撤单。"""
    active, canceled = data.get("isActive"), data.get("cancelExist")
    if not isinstance(active, bool) or not isinstance(canceled, bool):
        raise BrokerError("other", "KuCoin 订单缺少明确的活动或撤单标记")
    filled = confirmed_fill(data.get("dealSize"))
    if active:
        return ("PARTIALLY_FILLED" if filled > 0 else "OPEN"), filled
    return ("CANCELED" if canceled else "FILLED"), filled


class KuCoinSpotClient:
    """KuCoin Spot v1 交易与 7x24 公开行情适配器。"""

    venue_id = "kucoin"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="kucoin",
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
        base_url: str = DEFAULT_KUCOIN_BASE_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        self.api_secret = str(api_secret or "").strip()
        self.passphrase = str(passphrase or "").strip()
        self.base_url = (str(base_url or DEFAULT_KUCOIN_BASE_URL).strip() or DEFAULT_KUCOIN_BASE_URL).rstrip("/")
        self.timeout = max(3.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._transport = transport or make_json_transport(venue_label="KuCoin Spot")

    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret and self.passphrase)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        res = self._transport("GET", url, {"Accept": "application/json"}, None, self.timeout)
        return _unwrap_kucoin(decode_transport_result(res, "KuCoin Spot"), "KuCoin Spot")

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "KuCoin 缺少 API Key / Secret / Passphrase")
        query_str = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        endpoint = f"{path}?{query_str}" if query_str else path
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_ms = str(int(ensure_utc(self._clock()).timestamp() * 1000))
        sig, enc_pass = kucoin_sign(ts_ms, method, endpoint, body_str, self.api_secret, self.passphrase)
        headers = {
            "KC-API-KEY": self.api_key,
            "KC-API-SIGN": sig,
            "KC-API-TIMESTAMP": ts_ms,
            "KC-API-PASSPHRASE": enc_pass,
            "KC-API-KEY-VERSION": "2",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        res = self._transport(
            method.upper(),
            f"{self.base_url}{endpoint}",
            headers,
            body_str.encode("utf-8") if body_str else None,
            self.timeout,
        )
        return _unwrap_kucoin(decode_transport_result(res, "KuCoin Spot"), "KuCoin Spot")

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        want = {from_venue_symbol(s, "kucoin") for s in symbols if str(s or "").strip()}
        if not want:
            return {}
        now = ensure_utc(self._clock())
        data = self._public_get("/api/v1/market/allTickers")
        tickers = data.get("ticker") if isinstance(data, dict) else []
        out: dict[str, Quote] = {}
        for row in tickers or []:
            if not isinstance(row, dict):
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), "kucoin")
            if sym not in want:
                continue
            last = to_float(row.get("last"), 0.0)
            bid = to_float(row.get("buy"), last)
            ask = to_float(row.get("sell"), last)
            if last <= 0:
                continue
            out[sym] = Quote(symbol=sym, bid=bid or last, ask=ask or last, last=last, timestamp=now)
        return out

    def _fetch_candles(self, symbol: str, candle_type: str, *, limit: int = 200) -> list[Bar]:
        norm_sym = from_venue_symbol(symbol, "kucoin")
        rows = self._public_get(
            "/api/v1/market/candles",
            {"type": candle_type, "symbol": to_venue_symbol(norm_sym, "kucoin")},
        )
        bars: list[Bar] = []
        # KuCoin spot candle: [time_sec, open, close, high, low, volume, turnover] (倒序)
        for row in (rows or [])[: max(10, int(limit))]:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            ts = ms_to_utc(int(to_float(row[0], 0.0)) * 1000)
            o = to_float(row[1], 0.0)
            c = to_float(row[2], 0.0)
            h = to_float(row[3], max(o, c))
            lo = to_float(row[4], min(o, c))
            v = max(0.0, to_float(row[5], 0.0))
            if o <= 0 or c <= 0:
                continue
            bars.append(Bar(symbol=norm_sym, timestamp=ts, open=o, high=h, low=lo, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def daily_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None, *, days: int = 400) -> list[Bar]:
        del start, end
        return self._fetch_candles(symbol, "1day", limit=max(30, min(1000, int(days))))

    def minute_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None) -> list[Bar]:
        del start, end
        return self._fetch_candles(symbol, "1min", limit=200)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        rows = self._signed_request("GET", "/api/v1/accounts", params={"type": "trade"})
        if not isinstance(rows, list):
            raise BrokerError("blocked", "KuCoin 交易账户余额明细无效")
        cash = 0.0
        positions: dict[str, Position] = {}
        seen: set[str] = set()
        for row in rows:
            if (not isinstance(row, dict) or row.get("type", "trade") != "trade"
                    or not isinstance(row.get("currency"), str)):
                raise BrokerError("blocked", "KuCoin 交易账户类型或资产明细无效")
            coin = row["currency"].strip().upper()
            if not coin or coin in seen:
                raise BrokerError("blocked", "KuCoin 资产币种缺失或重复")
            seen.add(coin)
            bal = to_float(row.get("balance"), -1.0)
            available = to_float(row.get("available"), -1.0)
            held = to_float(row.get("holds"), -1.0)
            if (not 0 <= available <= bal or not 0 <= held <= bal
                    or not math.isclose(available + held, bal, rel_tol=1e-15)):
                raise BrokerError("blocked", "KuCoin 交易账户余额与可用、冻结数量不符")
            available = min(spot_available(row["available"]), spot_available(row["balance"], row["holds"]))
            if coin == "USDT":
                cash = available
            elif bal > 0:
                sym = f"{coin}USDT"
                positions[sym] = SpotPosition(symbol=sym, quantity=bal, available_quantity=available, avg_price=0.0, market_value=0.0)
        return str(account_id or "kucoin_spot"), cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None) -> list[OpenOrder]:
        del account_id
        now_dt = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        data = self._signed_request("GET", "/api/v1/orders", params={"status": "active"})
        items = data.get("items") if isinstance(data, dict) else None
        if (
            not isinstance(items, list)
            or str(data.get("currentPage")) != "1"
            or str(data.get("totalPage")) not in ({"1"} if items else {"0", "1"})
            or str(data.get("totalNum")) != str(len(items))
        ):
            raise BrokerError("blocked", "KuCoin 现货挂单快照不完整")
        out: list[OpenOrder] = []
        for row in items:
            if (not isinstance(row, dict) or not str(row.get("id") or "").strip() or not str(row.get("symbol") or "").strip()
                    or str(row.get("side")).upper() not in {"BUY", "SELL"} or to_float(row.get("size")) <= 0):
                raise BrokerError("blocked", "KuCoin 现货挂单记录异常")
            out.append(
                OpenOrder(
                    order_id=str(row.get("id") or ""),
                    symbol=from_venue_symbol(str(row.get("symbol") or ""), "kucoin"),
                    side=str(row["side"]).upper(),
                    quantity=to_float(row.get("size"), 0.0),
                    filled_quantity=to_float(row.get("dealSize"), 0.0),
                    limit_price=to_float(row.get("price"), 0.0),
                    status="OPEN",
                    created_at=ms_to_utc(row.get("createdAt"), fallback=now_dt),
                )
            )
        return out

    supports_native_client_order_id = True

    def place_limit(self, *args: Any, report_submission: Any = None, **kwargs: Any) -> str:
        client_order_id = kwargs.pop("client_order_id", None) or kwargs.pop("clientOid", None)
        _acct, sym, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        clean_side = str(side or "").strip().lower()
        if clean_side not in {"buy", "sell"}:
            raise BrokerError("rejected", f"KuCoin 不支持的下单方向: {side}")
        size, price = spot_limit_terms(self, sym, clean_side, qty, limit_price, report_submission)
        cid = str(client_order_id).strip()[:40] if (client_order_id is not None and str(client_order_id).strip()) else f"pq-{uuid.uuid4().hex[:16]}"
        body = {
            "clientOid": cid,
            "side": clean_side,
            "symbol": to_venue_symbol(sym, "kucoin"),
            "type": "limit",
            "price": price,
            "size": size,
        }
        data = self._signed_request("POST", "/api/v1/orders", body=body)
        return verified_spot_submission(
            data, body["symbol"], clean_side, float(size), cid, quantity_key="size",
            client_key="clientOid", fill_key="dealSize", report=report_submission, price=float(price),
        )

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        if not order_id:
            raise BrokerError("rejected", "KuCoin 撤单缺少 order_id")
        self._signed_request("DELETE", f"/api/v1/orders/{urllib.parse.quote(order_id, safe='')}")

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
            data = self._signed_request("GET", f"/api/v1/order/client-order/{urllib.parse.quote(cid, safe='')}")
        except BrokerError as err:
            from quant_system.venues.perps.base import is_order_not_found_error

            if is_order_not_found_error(err):
                return None
            raise
        if not isinstance(data, dict) or not str(data.get("id") or "").strip():
            return None
        data = verified_spot_order(data, to_venue_symbol(symbol or "", self.venue_id), id_key="id",
                                   client_ref=("clientOid", cid))
        status, deal_sz = _confirmed_order_status(data)
        return {
            "order_id": str(data.get("id") or "").strip(),
            "client_order_id": data["clientOid"],
            "symbol": from_venue_symbol(data["symbol"], "kucoin"),
            "side": str(data.get("side") or "").strip().upper(),
            "quantity": to_float(data.get("size"), 0.0),
            "filled_quantity": deal_sz,
            "limit_price": to_float(data.get("price"), 0.0),
            "status": status,
        }

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct, order_id, sym = unpack_order_ref_args(*args, **kwargs)
        data = self._signed_request("GET", f"/api/v1/orders/{urllib.parse.quote(order_id, safe='')}")
        if not isinstance(data, dict):
            return "UNKNOWN", 0.0
        verified_spot_order(data, to_venue_symbol(sym or "", self.venue_id), order_id, id_key="id")
        verify_order_terms(data, expected_order, "size", "clientOid")
        return _confirmed_order_status(data)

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
                res["message"] = f"KuCoin Spot 公开行情连通 · BTCUSDT ${q['BTCUSDT'].last:,.2f} ({res['latency_ms']}ms)"
            if self.has_credentials():
                _, cash, positions = self.account_snapshot()
                res["account_ok"] = True
                res["cash_usd"] = round(cash, 2)
                res["positions_count"] = len(positions)
                res["message"] += f" · 账户 USDT ${cash:,.2f}"
        except BrokerError as exc:
            res["error"] = str(exc)
            res["message"] = str(exc)
        return res
