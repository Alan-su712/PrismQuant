"""Tradier Brokerage 美股原生 REST v1 真实协议适配器（Bearer Token 鉴权，支持 Sandbox 与 Live 双端点）。"""

from __future__ import annotations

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

DEFAULT_TRADIER_SANDBOX_URL = "https://sandbox.tradier.com"
DEFAULT_TRADIER_LIVE_URL = "https://api.tradier.com"


def _as_list(raw: Any) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [x for x in raw if isinstance(x, dict)]
    if isinstance(raw, dict):
        return [raw]
    return []


def _normalize_tradier_status(raw: Any) -> str:
    s = str(raw or "").strip().lower()
    if s == "filled":
        return "FILLED"
    if s in {"canceled", "cancelled", "expired"}:
        return "CANCELED"
    if s in {"rejected", "error"}:
        return "REJECTED"
    if s in {"partially_filled"}:
        return "PARTIALLY_FILLED"
    if s in {"open", "pending"}:
        return "OPEN"
    return s.upper() or "UNKNOWN"


class TradierClient:
    """Tradier Brokerage 美股 REST v1 适配器（极简 Bearer Token，Sandbox/Live 双端点）。"""

    venue_id = "tradier"
    market_track = "us_equity"
    capabilities = VenueCapabilities(
        venue_id="tradier",
        market_track="us_equity",
        supports_public_quotes_without_key=False,
        supports_fractional_qty=False,
        session_24_7=False,
        spot_only=True,
        qty_decimals=0,
        price_decimals=2,
    )

    def __init__(
        self,
        *,
        access_token: str = "",
        account_id: str = "",
        base_url: str = DEFAULT_TRADIER_SANDBOX_URL,
        timeout: float = 12.0,
        transport: TransportFn | None = None,
    ) -> None:
        self.access_token = str(access_token or "").strip()
        self.account_id = str(account_id or "").strip()
        self.base_url = (str(base_url or DEFAULT_TRADIER_SANDBOX_URL).strip() or DEFAULT_TRADIER_SANDBOX_URL).rstrip("/")
        self.timeout = max(3.0, float(timeout))
        self._transport = transport or make_json_transport(venue_label="Tradier")

    def _require_token(self) -> None:
        if not self.access_token:
            raise BrokerError("auth", "Tradier 缺少 Bearer Access Token，请先在设置中心配置")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        form_data: dict[str, Any] | None = None,
    ) -> Any:
        self._require_token()
        url = f"{self.base_url}{path}"
        if params:
            clean_p = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean_p:
                url = f"{url}?{urllib.parse.urlencode(clean_p)}"
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json",
        }
        raw_body: bytes | None = None
        if form_data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            raw_body = urllib.parse.urlencode({k: str(v) for k, v in form_data.items() if v is not None}).encode("utf-8")
        res = self._transport(method.upper(), url, headers, raw_body, self.timeout)
        return decode_transport_result(res, "Tradier")

    def _resolve_account_id(self, account_id: str | None = None) -> str:
        explicit = str(account_id or self.account_id or "").strip()
        if explicit:
            return explicit
        prof = self._request("GET", "/v1/user/profile")
        if isinstance(prof, dict):
            profile = prof.get("profile") if isinstance(prof.get("profile"), dict) else prof
            accts = _as_list(profile.get("account"))
            for item in accts:
                aid = str(item.get("account_number") or "").strip()
                if aid:
                    self.account_id = aid
                    return aid
        raise BrokerError("auth", "Tradier 无法从 /v1/user/profile 自动解析 Account ID，请手动填写")

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        syms = [str(s or "").strip().upper() for s in symbols if str(s or "").strip()]
        if not syms:
            return {}
        now = datetime.now(timezone.utc)
        payload = self._request(
            "GET",
            "/v1/markets/quotes",
            params={"symbols": ",".join(dict.fromkeys(syms)), "greeks": "false"},
        )
        q_root = payload.get("quotes") if isinstance(payload, dict) else {}
        items = _as_list(q_root.get("quote") if isinstance(q_root, dict) else None)
        out: dict[str, Quote] = {}
        for item in items:
            sym = str(item.get("symbol") or "").strip().upper()
            if not sym:
                continue
            bid = to_float(item.get("bid"), 0.0)
            ask = to_float(item.get("ask"), 0.0)
            last = to_float(item.get("last"), 0.0)
            if last <= 0:
                last = to_float(item.get("close"), 0.0) or ((bid + ask) / 2.0 if bid > 0 and ask > 0 else max(bid, ask))
            if last <= 0:
                continue
            if bid <= 0:
                bid = last
            if ask <= 0:
                ask = last
            ts = ms_to_utc(item.get("trade_date") or item.get("biddate"), fallback=now)
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts)
        return out

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]:
        sym = str(symbol or "").strip().upper()
        if not sym:
            return []
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=max(10, int(days)))
        payload = self._request(
            "GET",
            "/v1/markets/history",
            params={
                "symbol": sym,
                "interval": "daily",
                "start": start_dt.strftime("%Y-%m-%d"),
                "end": end_dt.strftime("%Y-%m-%d"),
            },
        )
        hist = payload.get("history") if isinstance(payload, dict) else {}
        rows = _as_list(hist.get("day") if isinstance(hist, dict) else None)
        out: list[Bar] = []
        for row in rows:
            c = to_float(row.get("close"), 0.0)
            if c <= 0:
                continue
            o = to_float(row.get("open"), c)
            h = to_float(row.get("high"), max(o, c))
            lo = to_float(row.get("low"), min(o, c))
            v = max(0.0, to_float(row.get("volume"), 0.0))
            date_s = str(row.get("date") or "").strip()
            ts = ms_to_utc(f"{date_s}T16:00:00Z" if len(date_s) == 10 else date_s)
            out.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=lo, close=c, volume=v))
        out.sort(key=lambda b: b.timestamp)
        return out

    def intraday_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        frequency_minutes: int = 5,
        need_extended_hours: bool = True,
    ) -> list[Bar]:
        """拉取 Tradier 官方盘中历史 K 线（原生支持 1 / 5 / 15 分钟，30/60 分钟使用 15 分钟子柱供上层聚合）。"""
        freq_map = {1: "1min", 5: "5min", 10: "5min", 15: "15min", 30: "15min", 60: "15min"}
        freq = int(frequency_minutes)
        if freq not in freq_map:
            raise BrokerError("invalid_interval", f"Tradier 不支持的分钟周期: {frequency_minutes}")
        sym = str(symbol or "").strip().upper()
        if not sym:
            return []
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        default_days = 5 if freq == 1 else (30 if freq <= 10 else 60)
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=default_days)
        payload = self._request(
            "GET",
            "/v1/markets/timesales",
            params={
                "symbol": sym,
                "interval": freq_map[freq],
                "start": start_dt.strftime("%Y-%m-%d %H:%M"),
                "end": end_dt.strftime("%Y-%m-%d %H:%M"),
                "session_filter": "all" if need_extended_hours else "open",
            },
        )
        series = payload.get("series") if isinstance(payload, dict) else {}
        rows = _as_list(series.get("data") if isinstance(series, dict) else None)
        out: list[Bar] = []
        for row in rows:
            c = to_float(row.get("close"), to_float(row.get("price"), 0.0))
            if c <= 0:
                continue
            o = to_float(row.get("open"), c)
            h = to_float(row.get("high"), max(o, c))
            lo = to_float(row.get("low"), min(o, c))
            v = max(0.0, to_float(row.get("volume"), 0.0))
            ts = ms_to_utc(row.get("timestamp") or row.get("time"))
            out.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=lo, close=c, volume=v))
        out.sort(key=lambda b: b.timestamp)
        return out

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        end_dt = ensure_utc(end) if end is not None else datetime.now(timezone.utc)
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=5)
        return self.intraday_bars(symbol, start_dt, end_dt, frequency_minutes=1, need_extended_hours=True)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        aid = self._resolve_account_id(account_id)
        bal_res = self._request("GET", f"/v1/accounts/{urllib.parse.quote(aid, safe='')}/balances")
        bal = bal_res.get("balances") if isinstance(bal_res, dict) else {}
        if not isinstance(bal, dict):
            bal = {}
        cash_block = bal.get("cash") if isinstance(bal.get("cash"), dict) else {}
        margin_block = bal.get("margin") if isinstance(bal.get("margin"), dict) else {}
        cash = to_float(
            bal.get("total_cash"),
            to_float(cash_block.get("cash_available"), to_float(margin_block.get("stock_buying_power"), 0.0)),
        )

        pos_res = self._request("GET", f"/v1/accounts/{urllib.parse.quote(aid, safe='')}/positions")
        pos_root = pos_res.get("positions") if isinstance(pos_res, dict) else {}
        rows = _as_list(pos_root.get("position") if isinstance(pos_root, dict) else None)
        positions: dict[str, Position] = {}
        for row in rows:
            sym = str(row.get("symbol") or "").strip().upper()
            qty = to_float(row.get("quantity"), 0.0)
            if not sym or abs(qty) <= 1e-12:
                continue
            cost_basis = to_float(row.get("cost_basis"), 0.0)
            avg_cost = abs(cost_basis / qty) if abs(qty) > 1e-12 and cost_basis else 0.0
            positions[sym] = Position(symbol=sym, quantity=qty, avg_price=avg_cost, market_value=qty * avg_cost)
        return aid, cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None, include_terminal: bool = False) -> list[OpenOrder]:
        aid = self._resolve_account_id(account_id)
        res = self._request("GET", f"/v1/accounts/{urllib.parse.quote(aid, safe='')}/orders")
        if not isinstance(res, dict) or "orders" not in res:
            raise BrokerError("blocked", "缺少券商订单列表")
        ord_root = res["orders"]
        if ord_root in (None, "null"):
            return []
        if not isinstance(ord_root, dict) or not isinstance(ord_root.get("order"), (dict, list)):
            raise BrokerError("blocked", "无法核实券商订单列表")
        rows = _as_list(ord_root["order"])
        if isinstance(ord_root["order"], list) and len(rows) != len(ord_root["order"]):
            raise BrokerError("blocked", "无法核实券商订单行")
        out: list[OpenOrder] = []
        for row in rows:
            status = _normalize_tradier_status(row.get("status"))
            if not include_terminal and status not in {"OPEN", "PARTIALLY_FILLED"}:
                continue
            out.append(
                OpenOrder(
                    order_id=str(row.get("id") or ""),
                    symbol=str(row.get("symbol") or "").strip().upper(),
                    side=str(row.get("side") or "").strip().upper(),
                    quantity=to_float(row.get("quantity"), 0.0),
                    filled_quantity=to_float(row.get("exec_quantity"), -1.0),
                    limit_price=to_float(row.get("price"), 0.0),
                    status=status,
                    created_at=ms_to_utc(row.get("create_date"), fallback=datetime.min.replace(tzinfo=timezone.utc)),
                )
            )
        return out

    supports_native_client_order_id = True

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        session_phase = str(kwargs.pop("session_phase", "") or "").strip().lower()
        client_order_id = kwargs.pop("client_order_id", None)
        acct, sym, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        clean_sym = str(sym or "").strip().upper()
        clean_side = str(side or "").strip().lower()
        if clean_side not in {"buy", "sell"}:
            raise BrokerError("rejected", f"Tradier 不支持的下单方向: {side}")
        if not qty.is_integer() or qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "Tradier 股票下单仅支持正整数股数且限价必须大于 0")
        aid = self._resolve_account_id(acct)
        duration = "pre" if session_phase == "pre_market" else ("post" if session_phase in {"after_hours", "overnight"} else "day")
        form_data: dict[str, Any] = {
            "class": "equity",
            "symbol": clean_sym,
            "side": clean_side,
            "quantity": int(qty),
            "type": "limit",
            "duration": duration,
            "price": f"{limit_price:.2f}",
        }
        if client_order_id is not None and str(client_order_id).strip():
            safe_tag = "".join(ch if (ch.isalnum() or ch == "-") else "-" for ch in str(client_order_id).strip())
            if safe_tag:
                form_data["tag"] = safe_tag[:255]
        res = self._request(
            "POST",
            f"/v1/accounts/{urllib.parse.quote(aid, safe='')}/orders",
            form_data=form_data,
        )
        ord_obj = res.get("order") if isinstance(res, dict) else {}
        oid = str(ord_obj.get("id") or "") if isinstance(ord_obj, dict) else ""
        if not oid:
            raise BrokerError("other", "Tradier 下单未返回订单编号，须查单确认")
        return oid

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        acct, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        aid = self._resolve_account_id(acct)
        if not order_id:
            raise BrokerError("rejected", "Tradier 撤单缺少 order_id")
        self._request(
            "DELETE",
            f"/v1/accounts/{urllib.parse.quote(aid, safe='')}/orders/{urllib.parse.quote(order_id, safe='')}",
        )

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        acct, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        aid = self._resolve_account_id(acct)
        if not order_id:
            raise BrokerError("rejected", "Tradier 查单缺少 order_id")
        res = self._request(
            "GET",
            f"/v1/accounts/{urllib.parse.quote(aid, safe='')}/orders/{urllib.parse.quote(order_id, safe='')}",
        )
        ord_obj = res.get("order") if isinstance(res, dict) else {}
        if not isinstance(ord_obj, dict):
            return "UNKNOWN", 0.0
        return _normalize_tradier_status(ord_obj.get("status")), confirmed_fill(ord_obj.get("exec_quantity"))

    def test_connection(self) -> dict[str, Any]:
        is_sandbox = "sandbox" in self.base_url.lower()
        result: dict[str, Any] = {
            "ok": False,
            "venue": self.venue_id,
            "base_url": self.base_url,
            "mode": "sandbox" if is_sandbox else "live",
            "authenticated": bool(self.access_token),
        }
        try:
            aid, cash, positions = self.account_snapshot()
            result["account_id"] = aid
            result["cash_usd"] = round(cash, 2)
            result["positions_count"] = len(positions)
            q = self.quotes(["SPY"])
            if "SPY" in q:
                result["sample_symbol"] = "SPY"
                result["sample_price"] = round(q["SPY"].last, 2)
            result["ok"] = True
            result["message"] = (
                f"Tradier {'Sandbox 沙盒' if is_sandbox else 'Live 实盘'}连通成功 · 现金 ${cash:,.2f} · 持仓 {len(positions)} 只"
            )
        except BrokerError as exc:
            result["error"] = str(exc)
            result["message"] = str(exc)
        return result
