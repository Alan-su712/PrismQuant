"""Interactive Brokers (盈透证券) Client Portal Web API 纯标准库适配器。"""

from __future__ import annotations

import json
import re
import ssl
import threading
import time
import math
import urllib.parse
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    TransportFn,
    VenueCapabilities,
    decode_transport_result,
    make_json_transport,
    ms_to_utc,
    to_float,
    unpack_order_ref_args,
    unpack_place_limit_args,
)

DEFAULT_IBKR_GATEWAY_URL = "https://127.0.0.1:5000/v1/api"
_PRICE_PREFIX_RE = re.compile(r"^[^0-9+-]+")
_IBKR_CACHE_LOCK = threading.Lock()
_SHARED_CONID_CACHE: dict[str, dict[str, int]] = {}
_SHARED_ACCOUNT_CACHE: dict[str, str] = {}


def clear_ibkr_process_caches() -> None:
    """清空 IBKR 进程级 conid 与账户 ID 缓存（供测试或网关切换调用）。"""
    with _IBKR_CACHE_LOCK:
        _SHARED_CONID_CACHE.clear()
        _SHARED_ACCOUNT_CACHE.clear()


_IBKR_TERMINAL_STATUSES = {
    "FILLED",
    "CANCELLED",
    "CANCELED",
    "INACTIVE",
    "REJECTED",
    "EXPIRED",
}


def _parse_ibkr_price(raw: Any, default: float = 0.0) -> float:
    if raw is None or isinstance(raw, bool):
        return default
    if isinstance(raw, (int, float)):
        return to_float(raw, default=default)
    cleaned = _PRICE_PREFIX_RE.sub("", str(raw).strip()).replace(",", "")
    return to_float(cleaned, default=default)


def _normalize_ibkr_status(raw_status: Any) -> str:
    s = str(raw_status or "").strip().upper()
    if s in {"CANCELLED", "CANCELED", "PENDINGCANCEL"}:
        return "CANCELED" if s != "PENDINGCANCEL" else "PENDING_CANCEL"
    if s == "FILLED":
        return "FILLED"
    if s in {"INACTIVE", "REJECTED"}:
        return "REJECTED"
    if s in {"SUBMITTED", "PRESUBMITTED"}:
        return "OPEN"
    return s or "UNKNOWN"


class IBKRClient:
    """盈透证券 Client Portal Web API 适配器（纯美股正股/ETF 现券，无融资融券/期权衍生品下单）。"""

    venue_id = "ibkr"
    market_track = "us_equity"
    capabilities = VenueCapabilities(
        venue_id="ibkr",
        market_track="us_equity",
        supports_public_quotes_without_key=False,
        supports_fractional_qty=True,
        session_24_7=False,
        spot_only=True,
        qty_decimals=4,
        price_decimals=2,
    )

    def __init__(
        self,
        *,
        gateway_url: str = DEFAULT_IBKR_GATEWAY_URL,
        account_id: str = "",
        verify_ssl: bool = False,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        clean_url = str(gateway_url or DEFAULT_IBKR_GATEWAY_URL).strip().rstrip("/")
        if not (clean_url.startswith("https://") or clean_url.startswith("http://")):
            raise ValueError(f"无效的 IBKR Gateway URL: {gateway_url}")
        self.gateway_url = clean_url
        self.account_id = str(account_id or "").strip()
        self.verify_ssl = bool(verify_ssl)
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._use_shared_cache = transport is None
        self._conid_cache: dict[str, int] = {}
        self._conid_to_symbol: dict[int, str] = {}
        if self._use_shared_cache:
            with _IBKR_CACHE_LOCK:
                shared = _SHARED_CONID_CACHE.get(self.gateway_url)
                if shared:
                    self._conid_cache.update(shared)
                    for sym, cid in shared.items():
                        self._conid_to_symbol[cid] = sym
                if not self.account_id and self.gateway_url in _SHARED_ACCOUNT_CACHE:
                    self.account_id = _SHARED_ACCOUNT_CACHE[self.gateway_url]

        if transport is not None:
            self._transport = transport
        else:
            ssl_ctx = ssl.create_default_context()
            if not self.verify_ssl:
                ssl_ctx.check_hostname = False
                ssl_ctx.verify_mode = ssl.CERT_NONE
            self._transport = make_json_transport(venue_label="IBKR", ssl_context=ssl_ctx)

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> Any:
        rel = path if path.startswith("/") else f"/{path}"
        url = f"{self.gateway_url}{rel}"
        if params:
            clean_params = {k: v for k, v in params.items() if v is not None and v != ""}
            if clean_params:
                url = f"{url}?{urllib.parse.urlencode(clean_params)}"
        headers: dict[str, str] = {}
        body_bytes: bytes | None = None
        if json_body is not None:
            headers["Content-Type"] = "application/json"
            body_bytes = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        raw = self._transport(method.upper(), url, headers, body_bytes, self.timeout)
        return decode_transport_result(raw, "IBKR")

    def auth_status(self) -> dict[str, Any]:
        resp = self._request("GET", "/iserver/auth/status")
        if not isinstance(resp, dict):
            raise BrokerError("auth", "IBKR 鉴权状态返回结构无效")
        return resp

    def _ensure_authenticated(self) -> None:
        status = self.auth_status()
        if not bool(status.get("authenticated", False)):
            raise BrokerError("auth", "IBKR Client Portal Gateway 未登录或会话已过期")

    def _resolve_conids(self, symbols: Sequence[str]) -> dict[str, int]:
        wanted = [str(s).strip().upper() for s in symbols if str(s).strip()]
        missing = [s for s in wanted if s not in self._conid_cache]
        if missing:
            payload = self._request("GET", "/trsrv/stocks", params={"symbols": ",".join(missing)})
            if not isinstance(payload, dict):
                raise BrokerError("other", "IBKR /trsrv/stocks 返回结构无效")
            for sym in missing:
                entries = payload.get(sym)
                if not isinstance(entries, list) or not entries:
                    continue
                chosen_conid: int | None = None
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    contracts = entry.get("contracts")
                    if isinstance(contracts, list) and contracts:
                        us_contracts = [c for c in contracts if isinstance(c, dict) and c.get("isUS") is not False]
                        pool = us_contracts or [c for c in contracts if isinstance(c, dict)]
                        if pool and pool[0].get("conid") is not None:
                            chosen_conid = int(pool[0]["conid"])
                            break
                    if entry.get("conid") is not None:
                        chosen_conid = int(entry["conid"])
                        break
                if chosen_conid is not None and chosen_conid > 0:
                    self._conid_cache[sym] = chosen_conid
                    self._conid_to_symbol[chosen_conid] = sym
            if self._use_shared_cache and self._conid_cache:
                with _IBKR_CACHE_LOCK:
                    bucket = _SHARED_CONID_CACHE.setdefault(self.gateway_url, {})
                    bucket.update(self._conid_cache)
        return {sym: self._conid_cache[sym] for sym in wanted if sym in self._conid_cache}

    def resolve_conid(self, symbol: str) -> int:
        sym = str(symbol or "").strip().upper()
        mapping = self._resolve_conids([sym])
        if sym not in mapping:
            raise BrokerError("rejected", f"IBKR 无法解析美股合约 conid: {sym}")
        return mapping[sym]

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        wanted = [str(s).strip().upper() for s in symbols if str(s).strip()]
        if not wanted:
            return {}
        conid_map = self._resolve_conids(wanted)
        if not conid_map:
            return {}
        conids_csv = ",".join(str(conid_map[s]) for s in wanted if s in conid_map)
        rows = self._request(
            "GET",
            "/iserver/marketdata/snapshot",
            params={"conids": conids_csv, "fields": "31,84,86"},
        )
        if isinstance(rows, list) and rows and all(
            isinstance(r, dict) and not any(k in r for k in ("31", "84", "86")) for r in rows
        ):
            rows = self._request(
                "GET",
                "/iserver/marketdata/snapshot",
                params={"conids": conids_csv, "fields": "31,84,86"},
            )
        if not isinstance(rows, list):
            raise BrokerError("other", "IBKR snapshot 报价返回结构无效")

        now = ensure_utc(self._clock())
        out: dict[str, Quote] = {}
        for item in rows:
            if not isinstance(item, dict):
                continue
            raw_conid = item.get("conid")
            sym = ""
            if raw_conid is not None:
                try:
                    sym = self._conid_to_symbol.get(int(raw_conid), "")
                except (TypeError, ValueError):
                    sym = ""
            if not sym:
                sym = str(item.get("symbol") or item.get("55") or "").strip().upper()
            if not sym or sym not in conid_map:
                continue
            bid = _parse_ibkr_price(item.get("84"))
            ask = _parse_ibkr_price(item.get("86"))
            last = _parse_ibkr_price(item.get("31"))
            if last <= 0 and bid > 0 and ask > 0:
                last = round((bid + ask) / 2.0, 4)
            ts = ms_to_utc(item.get("_updated"), fallback=now)
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts)
        return out

    def _history_bars(
        self,
        symbol: str,
        *,
        period: str,
        bar: str,
        start: datetime | None,
        end: datetime | None,
        outside_rth: bool = False,
    ) -> list[Bar]:
        sym = str(symbol or "").strip().upper()
        conid = self.resolve_conid(sym)
        payload = self._request(
            "GET",
            "/iserver/marketdata/history",
            params={
                "conid": conid,
                "period": period,
                "bar": bar,
                "outsideRth": "true" if outside_rth else "false",
            },
        )
        if not isinstance(payload, dict):
            return []
        raw_bars = payload.get("data") or []
        start_utc = ensure_utc(start) if start is not None else None
        end_utc = ensure_utc(end) if end is not None else None

        bars: list[Bar] = []
        for item in raw_bars:
            if not isinstance(item, dict):
                continue
            ts = ms_to_utc(item.get("t"))
            if start_utc is not None and ts < start_utc:
                continue
            if end_utc is not None and ts > end_utc:
                continue
            o = to_float(item.get("o"))
            h = to_float(item.get("h"))
            l = to_float(item.get("l"))
            c = to_float(item.get("c"))
            v = to_float(item.get("v"))
            if c <= 0 or h <= 0 or l <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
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
        ref_end = ensure_utc(end) if end is not None else ensure_utc(self._clock())
        ref_start = ensure_utc(start) if start is not None else (ref_end - timedelta(days=max(30, int(days))))
        span_days = max(30, int((ref_end - ref_start).days) + 5)
        if span_days > 1825:
            period = "10y"
        elif span_days > 730:
            period = "5y"
        elif span_days > 365:
            period = "2y"
        else:
            period = f"{span_days}d"
        return self._history_bars(symbol, period=period, bar="1d", start=ref_start, end=ref_end)

    def intraday_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        frequency_minutes: int = 5,
        need_extended_hours: bool = False,
    ) -> list[Bar]:
        """拉取 IBKR 官方盘中历史 K 线（支持 1 / 5 / 10 / 15 / 30 / 60 分钟周期）。"""
        freq_map = {1: "1min", 5: "5min", 10: "10min", 15: "15min", 30: "30min", 60: "1h"}
        freq = int(frequency_minutes)
        if freq not in freq_map:
            raise BrokerError("invalid_interval", f"IBKR 不支持的分钟周期: {frequency_minutes}")
        ref_end = ensure_utc(end) if end is not None else ensure_utc(self._clock())
        default_days = 7 if freq == 1 else (90 if freq <= 10 else 270)
        ref_start = ensure_utc(start) if start is not None else (ref_end - timedelta(days=default_days))
        span_days = max(1, int((ref_end - ref_start).days) + 1)
        if freq == 1:
            period = f"{min(7, span_days)}d"
        elif span_days <= 30:
            period = f"{span_days}d"
        elif span_days <= 120:
            period = f"{max(1, min(4, (span_days + 29) // 30))}m"
        else:
            period = "1y"
        return self._history_bars(
            symbol,
            period=period,
            bar=freq_map[freq],
            start=ref_start,
            end=ref_end,
            outside_rth=need_extended_hours,
        )

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        need_extended_hours: bool = False,
    ) -> list[Bar]:
        ref_end = ensure_utc(end) if end is not None else ensure_utc(self._clock())
        ref_start = ensure_utc(start) if start is not None else (ref_end - timedelta(hours=6))
        return self.intraday_bars(
            symbol,
            ref_start,
            ref_end,
            frequency_minutes=1,
            need_extended_hours=need_extended_hours,
        )

    def _resolve_account_id(self, account_id: str | None = None) -> str:
        if account_id and str(account_id).strip():
            self.account_id = str(account_id).strip()
            return self.account_id
        if self.account_id:
            return self.account_id
        resp = self._request("GET", "/portfolio/accounts")
        if isinstance(resp, dict):
            selected = str(resp.get("selectedAccount") or "").strip()
            if selected:
                self.account_id = selected
                if self._use_shared_cache:
                    with _IBKR_CACHE_LOCK:
                        _SHARED_ACCOUNT_CACHE[self.gateway_url] = selected
                return selected
            acct_list = resp.get("accounts") or []
            if isinstance(acct_list, list) and len(acct_list) == 1:
                acct = acct_list[0].get("id") if isinstance(acct_list[0], dict) else acct_list[0]
                self.account_id = str(acct or "").strip()
                if self.account_id:
                    if self._use_shared_cache:
                        with _IBKR_CACHE_LOCK:
                            _SHARED_ACCOUNT_CACHE[self.gateway_url] = self.account_id
                    return self.account_id
        if isinstance(resp, list):
            if len(resp) != 1:
                raise BrokerError("rejected", f"IBKR 期望单账户或显式配置 account_id，实际看到 {len(resp)} 个账户")
            first = resp[0]
            acct = (
                first.get("accountId") or first.get("id")
                if isinstance(first, dict)
                else first
            )
            self.account_id = str(acct or "").strip()
            if self.account_id:
                if self._use_shared_cache:
                    with _IBKR_CACHE_LOCK:
                        _SHARED_ACCOUNT_CACHE[self.gateway_url] = self.account_id
                return self.account_id
        raise BrokerError("rejected", "IBKR 无法获取有效账户 ID")

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        self._ensure_authenticated()
        acct = self._resolve_account_id(account_id)
        summary = self._request("GET", f"/portfolio/{acct}/summary")
        if not isinstance(summary, dict):
            raise BrokerError("other", "IBKR 账户资金摘要结构无效")

        cash = -1.0
        for key in ("availablefunds", "totalcashvalue", "cashbalance", "settledcash"):
            node = summary.get(key)
            if isinstance(node, dict) and "amount" in node:
                cash = to_float(node.get("amount"), default=-1.0)
                if cash >= 0:
                    break
            elif isinstance(node, (int, float, str)):
                cash = to_float(node, default=-1.0)
                if cash >= 0:
                    break
        if cash < 0:
            raise BrokerError("other", "IBKR 账户摘要缺少有效可用资金字段")

        pos_rows = self._request("GET", f"/portfolio/{acct}/positions/0")
        if not isinstance(pos_rows, list):
            pos_rows = []
        positions: dict[str, Position] = {}
        for row in pos_rows:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("ticker") or row.get("contractDesc") or row.get("symbol") or "").strip().upper()
            if not sym:
                continue
            if row.get("conid") is not None:
                try:
                    cid = int(row["conid"])
                    self._conid_cache[sym] = cid
                    self._conid_to_symbol[cid] = sym
                except (TypeError, ValueError):
                    pass
            qty = to_float(row.get("position", row.get("quantity")))
            if qty < -1e-6:
                raise BrokerError("blocked", f"检测到 {sym} 空头持仓 ({qty})，系统仅支持纯多头")
            if qty <= 1e-6:
                continue
            avg_px = to_float(row.get("avgPrice", row.get("avgCost")))
            mkt_val = to_float(row.get("mktValue", row.get("marketValue")), default=round(qty * avg_px, 4))
            positions[sym] = Position(symbol=sym, quantity=qty, avg_price=avg_px, market_value=mkt_val)
        return acct, cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None) -> list[OpenOrder]:
        del account_id
        ref = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        payload = self._request("GET", "/iserver/live_orders")
        rows = payload.get("orders") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            return []
        orders: list[OpenOrder] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            raw_status = str(row.get("status") or "").strip().upper()
            if raw_status in _IBKR_TERMINAL_STATUSES:
                continue
            sym = str(row.get("ticker") or row.get("symbol") or "").strip().upper()
            side = str(row.get("side") or "").strip().upper()
            if side in {"B", "BOT"}:
                side = "BUY"
            elif side in {"S", "SLD"}:
                side = "SELL"
            filled = to_float(row.get("filledQuantity"))
            rem = to_float(row.get("remainingQuantity"))
            total_qty = to_float(row.get("totalSize", row.get("quantity")), default=filled + rem)
            price = to_float(row.get("price", row.get("limit_price")))
            oid = str(row.get("orderId") or row.get("order_id") or "").strip()
            if not oid or not sym:
                continue
            created = ms_to_utc(row.get("lastExecutionTime_r"), fallback=ref)
            orders.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=side,
                    quantity=total_qty,
                    filled_quantity=filled,
                    limit_price=price,
                    status=_normalize_ibkr_status(raw_status),
                    created_at=created,
                )
            )
        return orders

    supports_native_client_order_id = True

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        session_phase = str(kwargs.pop("session_phase", "") or "").strip().lower()
        client_order_id = kwargs.pop("client_order_id", None)
        acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        norm_sym = str(symbol or "").strip().upper()
        norm_side = str(side or "").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"IBKR 不支持的委托方向：{side}")
        raw_qty = float(qty)
        raw_px = float(limit_price)
        if not (math.isfinite(raw_qty) and math.isfinite(raw_px)):
            raise BrokerError("rejected", "IBKR 下单数量与限价必须为有限实数")
        clean_qty = round(raw_qty, 4)
        clean_price = round(raw_px, 2)
        if clean_qty <= 0 or clean_price <= 0:
            raise BrokerError("rejected", "IBKR 下单数量与限价必须大于 0")

        acct = self._resolve_account_id(acct_id)
        safe_acct = urllib.parse.quote(acct, safe="")
        conid = self.resolve_conid(norm_sym)
        outside_rth = session_phase in {"pre_market", "after_hours", "overnight", "extended"}
        order_payload: dict[str, Any] = {
            "acctId": acct,
            "conid": conid,
            "secType": f"{conid}:STK",
            "orderType": "LMT",
            "side": norm_side,
            "quantity": clean_qty,
            "price": clean_price,
            "tif": "DAY",
            "outsideRTH": outside_rth,
        }
        if client_order_id is not None and str(client_order_id).strip():
            order_payload["cOID"] = str(client_order_id).strip()[:48]
        order_body = {"orders": [order_payload]}
        resp = self._request("POST", f"/iserver/account/{safe_acct}/orders", json_body=order_body)

        # 处理 IBKR 下单前提示确认流 (/iserver/reply/{id})：严禁自动确认融资借贷/卖空/现金不足风险拦截！
        _DANGEROUS_REPLY_KEYWORDS = (
            "margin",
            "loan",
            "short",
            "insufficient cash",
            "leverage",
        )
        for _ in range(3):
            if not isinstance(resp, list) or not resp or not isinstance(resp[0], dict):
                break
            first = resp[0]
            if first.get("order_id") or first.get("orderId"):
                break
            reply_id = str(first.get("id") or "").strip()
            if not reply_id:
                break
            warn_txt = " ".join(str(x) for x in (first.get("message") or [])).lower()
            if any(kw in warn_txt for kw in _DANGEROUS_REPLY_KEYWORDS):
                raise BrokerError("rejected", f"IBKR 风控拦截（禁止自动越权确认融资/卖空/超限提示）：{first.get('message')}")
            safe_rid = urllib.parse.quote(reply_id, safe="")
            resp = self._request("POST", f"/iserver/reply/{safe_rid}", json_body={"confirmed": True})

        if isinstance(resp, list) and resp and isinstance(resp[0], dict):
            oid = str(resp[0].get("order_id") or resp[0].get("orderId") or "").strip()
            if oid:
                return oid
            err_msg = str(resp[0].get("error") or resp[0].get("text") or "未知下单响应")
            raise BrokerError("rejected", f"IBKR 委托被拒绝：{err_msg}")
        if isinstance(resp, dict) and resp.get("error"):
            raise BrokerError("rejected", f"IBKR 委托被拒绝：{resp.get('error')}")
        raise BrokerError("other", "IBKR 下单未返回有效 order_id")

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        acct_id, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        acct = urllib.parse.quote(self._resolve_account_id(acct_id), safe="")
        oid = str(order_id or "").strip()
        if not oid:
            raise BrokerError("rejected", "IBKR 撤单缺少有效 order_id")
        safe_oid = urllib.parse.quote(oid, safe="")
        self._request("DELETE", f"/iserver/account/{acct}/order/{safe_oid}")

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        oid = str(order_id or "").strip()
        if not oid:
            raise BrokerError("rejected", "IBKR 查询订单状态缺少有效 order_id")
        safe_oid = urllib.parse.quote(oid, safe="")
        payload = self._request("GET", f"/iserver/account/order/status/{safe_oid}")
        if isinstance(payload, dict) and (payload.get("order_status") or payload.get("status")):
            status = _normalize_ibkr_status(payload.get("order_status") or payload.get("status"))
            filled = to_float(payload.get("cum_fill", payload.get("filledQuantity", payload.get("filled"))))
            return status, filled
        raise BrokerError("other", f"IBKR 订单状态返回无效: {oid}")

    def test_connection(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            status = self.auth_status()
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            authed = bool(status.get("authenticated", False))
            connected = bool(status.get("connected", authed))
            ok = authed and connected
            return {
                "ok": ok,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": ok,
                "auth_configured": True,
                "auth_ok": ok,
                "latency_ms": latency_ms,
                "message": (
                    f"IBKR Client Portal 网关已登录并就绪 ({latency_ms:.0f}ms)"
                    if ok
                    else "IBKR 网关已响应但尚未在浏览器完成登录授权"
                ),
            }
        except BrokerError as err:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": False,
                "auth_configured": bool(self.account_id),
                "auth_ok": False,
                "latency_ms": latency_ms,
                "message": f"无法连接本地 IBKR Client Portal Gateway ({self.gateway_url})：{err}",
            }
