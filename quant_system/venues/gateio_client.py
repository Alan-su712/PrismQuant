"""Gate.io APIv4 现货纯标准库真实协议适配器（免密钥 7x24 行情/K 线 + HMAC-SHA512 强签名交易）。"""

from __future__ import annotations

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
    verified_spot_order,
    verified_spot_submission,
    verify_order_terms,
    unpack_place_limit_args,
)

DEFAULT_GATEIO_BASE_URL = "https://api.gateio.ws"


def gateio_sign(
    method: str,
    url_path: str,
    query_str: str,
    body_str: str,
    timestamp_sec: str,
    api_secret: str,
) -> str:
    """Gate.io APIv4 官方 HMAC-SHA512 签名算法。"""
    body_hash = hashlib.sha512(body_str.encode("utf-8")).hexdigest()
    sign_str = f"{method.upper()}\n{url_path}\n{query_str}\n{body_hash}\n{timestamp_sec}"
    return hmac.new(api_secret.encode("utf-8"), sign_str.encode("utf-8"), hashlib.sha512).hexdigest()


def _normalize_gateio_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in {"closed", "finished"}:
        return "FILLED"
    if s in {"cancelled", "canceled"}:
        return "CANCELED"
    if s == "open":
        return "OPEN"
    return s.upper() or "UNKNOWN"


class GateIOSpotClient:
    """Gate.io Spot v4 交易与 7x24 公开行情适配器。"""

    venue_id = "gateio"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="gateio",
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
        base_url: str = DEFAULT_GATEIO_BASE_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        self.api_secret = str(api_secret or "").strip()
        self.base_url = (str(base_url or DEFAULT_GATEIO_BASE_URL).strip() or DEFAULT_GATEIO_BASE_URL).rstrip("/")
        self.timeout = max(3.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._transport = transport or make_json_transport(venue_label="Gate.io Spot")

    def has_credentials(self) -> bool:
        return bool(self.api_key and self.api_secret)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        res = self._transport("GET", url, {"Accept": "application/json"}, None, self.timeout)
        return decode_transport_result(res, "Gate.io Spot")

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "Gate.io 缺少 APIv4 Key 或 Secret")
        query_str = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_sec = str(int(ensure_utc(self._clock()).timestamp()))
        sig = gateio_sign(method, path, query_str, body_str, ts_sec, self.api_secret)
        headers = {
            "KEY": self.api_key,
            "Timestamp": ts_sec,
            "SIGN": sig,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}{path}" + (f"?{query_str}" if query_str else "")
        res = self._transport(method.upper(), url, headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        return decode_transport_result(res, "Gate.io Spot")

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        want = {from_venue_symbol(s, "gateio") for s in symbols if str(s or "").strip()}
        if not want:
            return {}
        now = ensure_utc(self._clock())
        params = {"currency_pair": to_venue_symbol(next(iter(want)), "gateio")} if len(want) == 1 else None
        data = self._public_get("/api/v4/spot/tickers", params)
        out: dict[str, Quote] = {}
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, dict):
                    continue
                sym = from_venue_symbol(str(row.get("currency_pair") or ""), "gateio")
                if sym not in want:
                    continue
                last = to_float(row.get("last"), 0.0)
                bid = to_float(row.get("highest_bid"), last)
                ask = to_float(row.get("lowest_ask"), last)
                if last <= 0:
                    continue
                out[sym] = Quote(symbol=sym, bid=bid or last, ask=ask or last, last=last, timestamp=now)
        return out

    def _fetch_candlesticks(self, symbol: str, interval: str, *, limit: int = 200) -> list[Bar]:
        norm_sym = from_venue_symbol(symbol, "gateio")
        data = self._public_get(
            "/api/v4/spot/candlesticks",
            {"currency_pair": to_venue_symbol(norm_sym, "gateio"), "interval": interval, "limit": max(10, min(1000, int(limit)))},
        )
        bars: list[Bar] = []
        # Gate.io spot candlestick: [ts_sec, quote_vol, close, high, low, open, base_vol, closed]
        if isinstance(data, list):
            for row in data:
                if not isinstance(row, (list, tuple)) or len(row) < 6:
                    continue
                ts = ms_to_utc(int(to_float(row[0], 0.0)) * 1000)
                c = to_float(row[2], 0.0)
                h = to_float(row[3], c)
                lo = to_float(row[4], c)
                o = to_float(row[5], c)
                v = max(0.0, to_float(row[6], to_float(row[1], 0.0)) if len(row) > 6 else to_float(row[1], 0.0))
                if o <= 0 or c <= 0:
                    continue
                bars.append(Bar(symbol=norm_sym, timestamp=ts, open=o, high=h, low=lo, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def daily_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None, *, days: int = 400) -> list[Bar]:
        del start, end
        return self._fetch_candlesticks(symbol, "1d", limit=max(30, min(1000, int(days))))

    def minute_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None) -> list[Bar]:
        del start, end
        return self._fetch_candlesticks(symbol, "1m", limit=200)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        rows = self._signed_request("GET", "/api/v4/spot/accounts")
        if not isinstance(rows, list):
            raise BrokerError("blocked", "Gate.io 现货账户余额明细无效")
        cash = 0.0
        positions: dict[str, Position] = {}
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("currency"), str):
                raise BrokerError("blocked", "Gate.io 现货资产明细无效")
            coin = row["currency"].strip().upper()
            if not coin or coin in seen:
                raise BrokerError("blocked", "Gate.io 资产币种缺失或重复")
            seen.add(coin)
            available = to_float(row.get("available"), -1.0)
            locked = to_float(row.get("locked"), -1.0)
            total = available + locked
            if available < 0 or locked < 0 or not math.isfinite(total):
                raise BrokerError("blocked", "Gate.io 可用或冻结数量无效")
            available = spot_available(row["available"])
            if coin == "USDT":
                cash = available
            elif total > 0:
                sym = f"{coin}USDT"
                positions[sym] = SpotPosition(symbol=sym, quantity=total, available_quantity=available, avg_price=0.0, market_value=0.0)
        return str(account_id or "gateio_spot"), cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None) -> list[OpenOrder]:
        del account_id
        now_dt = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        limit = 100
        groups = self._signed_request("GET", "/api/v4/spot/open_orders", params={"page": 1, "limit": limit})
        out: list[OpenOrder] = []
        if not isinstance(groups, list):
            raise BrokerError("blocked", "Gate.io 现货挂单分组异常")
        for grp in groups:
            rows = grp.get("orders") if isinstance(grp, dict) else None
            # total 是当前交易对当页的行数。满页仍可能有下一页。
            if (not isinstance(rows, list) or len(rows) >= limit or str(grp.get("total")) != str(len(rows))
                    or not isinstance(grp.get("currency_pair"), str) or not grp["currency_pair"].strip()):
                raise BrokerError("blocked", "Gate.io 现货挂单快照不完整")
            for row in rows:
                if (not isinstance(row, dict) or not str(row.get("id") or "").strip() or not str(row.get("currency_pair") or "").strip()
                        or row.get("currency_pair") != grp["currency_pair"]
                        or str(row.get("side")).upper() not in {"BUY", "SELL"} or to_float(row.get("amount")) <= 0):
                    raise BrokerError("blocked", "Gate.io 现货挂单记录异常")
                out.append(
                    OpenOrder(
                        order_id=str(row["id"]),
                        symbol=from_venue_symbol(str(row["currency_pair"]), "gateio"),
                        side=str(row["side"]).upper(),
                        quantity=to_float(row["amount"]),
                        filled_quantity=to_float(row.get("filled_amount"), 0.0),
                        limit_price=to_float(row.get("price"), 0.0),
                        status=_normalize_gateio_status(row.get("status")),
                        created_at=ms_to_utc(row.get("create_time_ms") or row.get("create_time"), fallback=now_dt),
                    )
                )
        return out

    supports_native_client_order_id = True

    def place_limit(self, *args: Any, report_submission: Any = None, **kwargs: Any) -> str:
        client_order_id = kwargs.pop("client_order_id", None) or kwargs.pop("text", None)
        _acct, sym, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        clean_side = str(side or "").strip().lower()
        if clean_side not in {"buy", "sell"}:
            raise BrokerError("rejected", f"Gate.io 不支持的下单方向: {side}")
        size, price = spot_limit_terms(self, sym, clean_side, qty, limit_price, report_submission)
        body: dict[str, Any] = {
            "currency_pair": to_venue_symbol(sym, "gateio"),
            "type": "limit",
            "account": "spot",
            "side": clean_side,
            "amount": size,
            "price": price,
            "time_in_force": "gtc",
        }
        if client_order_id is not None and str(client_order_id).strip():
            raw_cid = "".join(ch for ch in str(client_order_id).strip() if ch.isalnum() or ch in {"-", "_", "."})
            if raw_cid:
                body["text"] = raw_cid[:28] if raw_cid.startswith("t-") else f"t-{raw_cid[:26]}"
        res = self._signed_request("POST", "/api/v4/spot/orders", body=body)
        return verified_spot_submission(
            res, body["currency_pair"], clean_side, float(size), body.get("text"), quantity_key="amount",
            client_key="text", symbol_key="currency_pair", id_key="id", fill_key="filled_amount",
            report=report_submission, price=float(price),
        )

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct, order_id, sym = unpack_order_ref_args(*args, **kwargs)
        if not order_id or not sym:
            raise BrokerError("rejected", "Gate.io 撤单需要 order_id 和 symbol")
        self._signed_request(
            "DELETE",
            f"/api/v4/spot/orders/{urllib.parse.quote(order_id, safe='')}",
            params={"currency_pair": to_venue_symbol(sym, "gateio")},
        )

    def get_order_by_client_id(
        self,
        client_order_id: str,
        *,
        symbol: str | None = None,
    ) -> dict[str, Any] | None:
        raw_cid = "".join(ch for ch in str(client_order_id or "").strip() if ch.isalnum() or ch in {"-", "_", "."})
        if not raw_cid:
            return None
        text_id = raw_cid[:28] if raw_cid.startswith("t-") else f"t-{raw_cid[:26]}"
        params: dict[str, Any] = {}
        if symbol:
            params["currency_pair"] = to_venue_symbol(symbol, "gateio")
        try:
            res = self._signed_request(
                "GET",
                f"/api/v4/spot/orders/{urllib.parse.quote(text_id, safe='')}",
                params=params,
            )
        except BrokerError as err:
            from quant_system.venues.perps.base import is_order_not_found_error

            if is_order_not_found_error(err):
                return None
            raise
        if not isinstance(res, dict) or not str(res.get("id") or "").strip():
            return None
        res = verified_spot_order(
            res, to_venue_symbol(symbol or "", self.venue_id), id_key="id",
            symbol_key="currency_pair", client_ref=("text", text_id),
        )
        return {
            "order_id": str(res.get("id") or "").strip(),
            "client_order_id": client_order_id,
            "symbol": from_venue_symbol(res["currency_pair"], "gateio"),
            "side": str(res.get("side") or "").strip().upper(),
            "quantity": to_float(res.get("amount"), 0.0),
            "filled_quantity": confirmed_fill(res.get("filled_amount"), res.get("status")),
            "limit_price": to_float(res.get("price"), 0.0),
            "status": _normalize_gateio_status(res.get("status")),
        }

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct, order_id, sym = unpack_order_ref_args(*args, **kwargs)
        if not order_id or not sym:
            return "UNKNOWN", 0.0
        res = self._signed_request(
            "GET",
            f"/api/v4/spot/orders/{urllib.parse.quote(order_id, safe='')}",
            params={"currency_pair": to_venue_symbol(sym, "gateio")},
        )
        if not isinstance(res, dict):
            return "UNKNOWN", 0.0
        verified_spot_order(res, to_venue_symbol(sym, self.venue_id), order_id, id_key="id", symbol_key="currency_pair")
        verify_order_terms(res, expected_order, "amount", "text")
        status = _normalize_gateio_status(res.get("status"))
        return status, confirmed_fill(res.get("filled_amount"), status)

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
                res["message"] = f"Gate.io Spot v4 公开行情连通 · BTCUSDT ${q['BTCUSDT'].last:,.2f} ({res['latency_ms']}ms)"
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
