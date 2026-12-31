"""Alpaca Markets 美股 REST v2 + Market Data v2 真实协议适配器（支持 Paper 沙盒与 Live 实盘双端点）。"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    confirmed_fill,
    TransportFn,
    VenueCapabilities,
    decode_transport_result,
    make_json_transport,
    ms_to_utc,
    to_float,
    unpack_order_ref_args,
    unpack_place_limit_args,
)

DEFAULT_ALPACA_PAPER_URL = "https://paper-api.alpaca.markets"
DEFAULT_ALPACA_LIVE_URL = "https://api.alpaca.markets"
DEFAULT_ALPACA_DATA_URL = "https://data.alpaca.markets"


def _normalize_alpaca_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s in {"filled"}:
        return "FILLED"
    if s in {"canceled", "cancelled", "expired"}:
        return "CANCELED"
    if s in {"rejected", "suspended"}:
        return "REJECTED"
    if s in {"partially_filled"}:
        return "PARTIALLY_FILLED"
    if s in {"new", "accepted", "pending_new", "accepted_for_bidding", "calculated"}:
        return "OPEN"
    if s in {"pending_cancel"}:
        return "PENDING_CANCEL"
    return s.upper() or "UNKNOWN"


class AlpacaClient:
    """Alpaca Markets 美股零佣金 API 适配器（纯正股/ETF 现券，Paper/Live 双端点）。"""

    venue_id = "alpaca"
    market_track = "us_equity"
    capabilities = VenueCapabilities(
        venue_id="alpaca",
        market_track="us_equity",
        supports_public_quotes_without_key=False,
        supports_fractional_qty=True,
        session_24_7=False,
        spot_only=True,
        qty_decimals=6,
        price_decimals=2,
    )

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = DEFAULT_ALPACA_PAPER_URL,
        data_base_url: str = DEFAULT_ALPACA_DATA_URL,
        feed: str = "iex",
        timeout: float = 12.0,
        transport: TransportFn | None = None,
    ) -> None:
        self.api_key = str(api_key or "").strip()
        self.api_secret = str(api_secret or "").strip()
        self.base_url = (str(base_url or DEFAULT_ALPACA_PAPER_URL).strip() or DEFAULT_ALPACA_PAPER_URL).rstrip("/")
        self.data_base_url = (str(data_base_url or DEFAULT_ALPACA_DATA_URL).strip() or DEFAULT_ALPACA_DATA_URL).rstrip("/")
        self.feed = str(feed or "iex").strip().lower() or "iex"
        self.timeout = max(3.0, float(timeout))
        self._transport = transport or make_json_transport(venue_label="Alpaca")

    def _require_credentials(self) -> None:
        if not self.api_key or not self.api_secret:
            raise BrokerError("auth", "Alpaca 缺少 API Key ID 或 API Secret Key，请先在设置中心配置")

    def _auth_headers(self, *, has_body: bool = False) -> dict[str, str]:
        self._require_credentials()
        headers = {
            "APCA-API-KEY-ID": self.api_key,
            "APCA-API-SECRET-KEY": self.api_secret,
            "Accept": "application/json",
        }
        if has_body:
            headers["Content-Type"] = "application/json"
        return headers

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
        use_data_host: bool = False,
    ) -> Any:
        host = self.data_base_url if use_data_host else self.base_url
        url = f"{host}{path}"
        if params:
            clean_p = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean_p:
                url = f"{url}?{urllib.parse.urlencode(clean_p)}"
        raw_body = json.dumps(body, separators=(",", ":")).encode("utf-8") if body is not None else None
        headers = self._auth_headers(has_body=raw_body is not None)
        res = self._transport(method.upper(), url, headers, raw_body, self.timeout)
        return decode_transport_result(res, "Alpaca")

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        syms = [str(s or "").strip().upper() for s in symbols if str(s or "").strip()]
        if not syms:
            return {}
        now = datetime.now(timezone.utc)
        joined = ",".join(dict.fromkeys(syms))
        q_data = self._request(
            "GET",
            "/v2/stocks/quotes/latest",
            params={"symbols": joined, "feed": self.feed},
            use_data_host=True,
        )
        t_data: dict[str, Any] = {}
        try:
            t_res = self._request(
                "GET",
                "/v2/stocks/trades/latest",
                params={"symbols": joined, "feed": self.feed},
                use_data_host=True,
            )
            if isinstance(t_res, dict) and isinstance(t_res.get("trades"), dict):
                t_data = t_res["trades"]
        except BrokerError:
            t_data = {}

        quotes_map = q_data.get("quotes") if isinstance(q_data, dict) else {}
        if not isinstance(quotes_map, dict):
            quotes_map = {}

        out: dict[str, Quote] = {}
        for sym in syms:
            q_item = quotes_map.get(sym) if isinstance(quotes_map.get(sym), dict) else {}
            t_item = t_data.get(sym) if isinstance(t_data.get(sym), dict) else {}
            bid = to_float(q_item.get("bp"), 0.0)
            ask = to_float(q_item.get("ap"), 0.0)
            last = to_float(t_item.get("p"), 0.0)
            if last <= 0:
                last = (bid + ask) / 2.0 if bid > 0 and ask > 0 else max(bid, ask)
            if last <= 0:
                continue
            if bid <= 0:
                bid = last
            if ask <= 0:
                ask = last
            ts = ms_to_utc(t_item.get("t") or q_item.get("t"), fallback=now)
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts)
        return out

    def _fetch_bars(
        self,
        symbol: str,
        timeframe: str,
        start: datetime,
        end: datetime,
        *,
        limit: int = 1000,
        max_pages: int = 4,
    ) -> list[Bar]:
        sym = str(symbol or "").strip().upper()
        if not sym:
            return []
        start_iso = ensure_utc(start).strftime("%Y-%m-%dT%H:%M:%SZ")
        end_iso = ensure_utc(end).strftime("%Y-%m-%dT%H:%M:%SZ")
        bars_out: list[Bar] = []
        page_token: str | None = None
        for _ in range(max(1, min(12, int(max_pages)))):
            params: dict[str, Any] = {
                "timeframe": timeframe,
                "start": start_iso,
                "end": end_iso,
                "limit": max(1, min(10000, int(limit))),
                "adjustment": "split",
                "feed": self.feed,
                "sort": "asc",
            }
            if page_token:
                params["page_token"] = page_token
            payload = self._request(
                "GET",
                f"/v2/stocks/{urllib.parse.quote(sym, safe='')}/bars",
                params=params,
                use_data_host=True,
            )
            raw_list = payload.get("bars") if isinstance(payload, dict) else []
            if isinstance(raw_list, list):
                for item in raw_list:
                    if not isinstance(item, dict):
                        continue
                    c = to_float(item.get("c"), 0.0)
                    if c <= 0:
                        continue
                    o = to_float(item.get("o"), c)
                    h = to_float(item.get("h"), max(o, c))
                    lo = to_float(item.get("l"), min(o, c))
                    v = max(0.0, to_float(item.get("v"), 0.0))
                    ts = ms_to_utc(item.get("t"))
                    bars_out.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=lo, close=c, volume=v))
            page_token = str(payload.get("next_page_token") or "").strip() if isinstance(payload, dict) else ""
            if not page_token or len(bars_out) >= limit:
                break
        bars_out.sort(key=lambda b: b.timestamp)
        return bars_out

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]:
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=max(10, int(days)))
        return self._fetch_bars(symbol, "1Day", start_dt, end_dt, limit=max(400, int(days) + 30))

    def intraday_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        frequency_minutes: int = 5,
        need_extended_hours: bool = False,
    ) -> list[Bar]:
        """拉取 Alpaca 官方盘中历史 K 线（支持 1 / 5 / 10 / 15 / 30 / 60 分钟周期）。"""
        del need_extended_hours
        freq_map = {1: "1Min", 5: "5Min", 10: "10Min", 15: "15Min", 30: "30Min", 60: "1Hour"}
        freq = int(frequency_minutes)
        if freq not in freq_map:
            raise BrokerError("invalid_interval", f"Alpaca 不支持的分钟周期: {frequency_minutes}")
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        default_days = 10 if freq == 1 else (120 if freq <= 10 else 270)
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=default_days)
        return self._fetch_bars(
            symbol,
            freq_map[freq],
            start_dt,
            end_dt,
            limit=10000,
            max_pages=6,
        )

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=5)
        return self._fetch_bars(symbol, "1Min", start_dt, end_dt, limit=1500)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct = self._request("GET", "/v2/account")
        if not isinstance(acct, dict):
            raise BrokerError("other", "Alpaca /v2/account 响应异常")
        acct_id = str(account_id or acct.get("account_number") or acct.get("id") or "alpaca")
        cash = to_float(acct.get("cash"), to_float(acct.get("buying_power"), 0.0))

        pos_raw = self._request("GET", "/v2/positions")
        positions: dict[str, Position] = {}
        if isinstance(pos_raw, list):
            for item in pos_raw:
                if not isinstance(item, dict):
                    continue
                sym = str(item.get("symbol") or "").strip().upper()
                qty = to_float(item.get("qty"), 0.0)
                if not sym or abs(qty) <= 1e-12:
                    continue
                if str(item.get("side") or "").strip().lower() == "short" and qty > 0:
                    qty = -qty
                avg_cost = to_float(item.get("avg_entry_price"), 0.0)
                mkt_px = to_float(item.get("current_price"), avg_cost)
                positions[sym] = Position(symbol=sym, quantity=qty, avg_price=avg_cost, market_value=qty * mkt_px)
        return acct_id, cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None, include_terminal: bool = False) -> list[OpenOrder]:
        del account_id
        now_dt = ensure_utc(now) if now is not None else datetime.now(timezone.utc)
        raw = self._request("GET", "/v2/orders", params={"status": "all" if include_terminal else "open", "limit": 200})
        out: list[OpenOrder] = []
        if not isinstance(raw, list) or (include_terminal and len(raw) >= 200):
            raise BrokerError("blocked", "券商订单列表无效或可能被截断")
        for item in raw:
            if not isinstance(item, dict):
                raise BrokerError("blocked", "无法核实券商订单行")
            oid = str(item.get("id") or "").strip()
            sym = str(item.get("symbol") or "").strip().upper()
            side = str(item.get("side") or "").strip().upper()
            qty = to_float(item.get("qty"), 0.0)
            filled = to_float(item.get("filled_qty"), -1.0)
            lmt = to_float(item.get("limit_price"), 0.0)
            ts = ms_to_utc(item.get("created_at") or item.get("submitted_at"), fallback=now_dt)
            out.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=side,
                    quantity=qty,
                    filled_quantity=filled,
                    limit_price=lmt,
                    status=_normalize_alpaca_status(item.get("status")),
                    created_at=ts,
                )
            )
        return out

    supports_native_client_order_id = True

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        session_phase = str(kwargs.pop("session_phase", "") or "").strip().lower()
        client_order_id = kwargs.pop("client_order_id", None)
        _acct, sym, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        clean_sym = str(sym or "").strip().upper()
        clean_side = str(side or "").strip().lower()
        if clean_side not in {"buy", "sell"}:
            raise BrokerError("rejected", f"Alpaca 不支持的下单方向: {side}")
        if qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "Alpaca 下单数量与限价必须大于 0")
        body: dict[str, Any] = {
            "symbol": clean_sym,
            "qty": f"{qty:.6f}".rstrip("0").rstrip("."),
            "side": clean_side,
            "type": "limit",
            "time_in_force": "day",
            "limit_price": f"{limit_price:.2f}",
        }
        if client_order_id is not None and str(client_order_id).strip():
            body["client_order_id"] = str(client_order_id).strip()[:48]
        if session_phase in {"pre_market", "after_hours", "overnight", "extended"}:
            body["extended_hours"] = True
        res = self._request("POST", "/v2/orders", body=body)
        if not isinstance(res, dict) or not res.get("id"):
            raise BrokerError("other", "Alpaca 下单未返回订单编号，须查单确认")
        return str(res["id"])

    def get_order_by_client_id(self, client_order_id: str) -> dict[str, Any] | None:
        cid = str(client_order_id or "").strip()[:48]
        if not cid:
            return None
        try:
            res = self._request("GET", "/v2/orders:by_client_order_id", params={"client_order_id": cid})
        except BrokerError as err:
            if err.category == "rejected" and ("404" in str(err) or "not found" in str(err).lower()):
                return None
            raise
        if not isinstance(res, dict) or not res.get("id"):
            return None
        return {
            "order_id": str(res["id"]),
            "client_order_id": str(res.get("client_order_id") or cid),
            "symbol": str(res.get("symbol") or "").strip().upper(),
            "side": str(res.get("side") or "").strip().upper(),
            "status": _normalize_alpaca_status(res.get("status")),
            "filled_quantity": confirmed_fill(res.get("filled_qty")),
        }

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        if not order_id:
            raise BrokerError("rejected", "Alpaca 撤单缺少 order_id")
        self._request("DELETE", f"/v2/orders/{urllib.parse.quote(order_id, safe='')}")

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        _acct, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        if not order_id:
            raise BrokerError("rejected", "Alpaca 查单缺少 order_id")
        res = self._request("GET", f"/v2/orders/{urllib.parse.quote(order_id, safe='')}")
        if not isinstance(res, dict):
            return "UNKNOWN", 0.0
        return _normalize_alpaca_status(res.get("status")), confirmed_fill(res.get("filled_qty"))

    def test_connection(self) -> dict[str, Any]:
        is_paper = "paper-api" in self.base_url.lower()
        result: dict[str, Any] = {
            "ok": False,
            "venue": self.venue_id,
            "base_url": self.base_url,
            "mode": "paper_sandbox" if is_paper else "live",
            "authenticated": bool(self.api_key and self.api_secret),
        }
        try:
            acct_id, cash, positions = self.account_snapshot()
            result["account_id"] = acct_id
            result["cash_usd"] = round(cash, 2)
            result["positions_count"] = len(positions)
            q = self.quotes(["SPY"])
            if "SPY" in q:
                result["sample_symbol"] = "SPY"
                result["sample_price"] = round(q["SPY"].last, 2)
            result["ok"] = True
            result["message"] = (
                f"Alpaca {'Paper 沙盒' if is_paper else 'Live 实盘'}连通成功 · 现金 ${cash:,.2f} · 持仓 {len(positions)} 只"
            )
        except BrokerError as exc:
            result["error"] = str(exc)
            result["message"] = str(exc)
        return result
