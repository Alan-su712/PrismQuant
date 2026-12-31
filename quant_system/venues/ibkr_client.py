"""Interactive Brokers (盈透证券) Client Portal Web API 纯标准库适配器。"""

from __future__ import annotations

import json
import re
import ssl
import threading
import time
import math
import urllib.parse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.schwab_client import EquityOrder, equity_limit_terms, extended_session, remaining_matches
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    confirmed_fill,
    verify_order_terms,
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


def _contract_id(value: Any) -> int | None:
    """合约号必须是正整数，不能把布尔值或小数截成另一份合约。"""
    if type(value) is int:
        return value if value > 0 else None
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]*", value):
        return int(value)
    return None


def _stock_matches(row: dict, symbol: str) -> bool:
    return (row.get("assetClass", "STK") == "STK" and row.get("secType", "STK") == "STK"
            and row.get("currency", "USD") == "USD" and row.get("isUS", True) is True
            and all(str(row.get(k, symbol)).strip().upper() == symbol for k in ("ticker", "symbol", "55")))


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


def _order_terms_match(row: dict, account: str, symbol: str, contract: int | None, qty: float, price: float | None) -> bool:
    """委托返回的所有同义字段都必须一致，不能让首个正确值掩盖冲突。"""
    security = row.get("secType", "STK")
    return (
        (security == "STK" or (contract is not None and security == f"{contract}:STK"))
        and _stock_matches(dict(row, secType="STK"), symbol)
        and all(str(row[k]).strip() == account for k in ("acctId", "accountId", "account") if k in row)
        and all(contract is not None and _contract_id(row[k]) == contract for k in ("conid", "conId") if k in row)
        and all(to_float(row[k], -1.) == qty for k in ("quantity", "totalQuantity", "totalSize") if k in row)
        and all(price and to_float(row[k], -1.) == price for k in ("price", "limit_price", "lmtPrice") if k in row)
        and all(str(row[k]).strip().upper() in {"LMT", "LIMIT"} for k in ("orderType", "order_type") if k in row)
    )


@dataclass(frozen=True)
class _IBKROrder(EquityOrder):
    client_order_id: str
    contract_id: int | None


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
        self._order_symbols: dict[str, str] = {}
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
                ids: set[int] = set()
                for entry in entries:
                    if not isinstance(entry, dict) or not _stock_matches(entry, sym):
                        continue
                    contracts = entry.get("contracts")
                    if not isinstance(contracts, list):
                        continue
                    for contract in contracts:
                        if (isinstance(contract, dict) and contract.get("isUS") is True
                                and _stock_matches(contract, sym)):
                            cid = _contract_id(contract.get("conid"))
                            if cid is not None:
                                ids.add(cid)
                # 同名跨币种合约可能不同，不能取列表首项或退回境外市场。
                if len(ids) == 1:
                    cid = ids.pop()
                    if self._conid_to_symbol.get(cid, sym) != sym:
                        raise BrokerError("blocked", "盈透合约号指向多个标的")
                    self._conid_cache[sym] = cid
                    self._conid_to_symbol[cid] = sym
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
        params = {"conids": ",".join(map(str, conid_map.values())), "fields": "31,55,84,86,6509"}
        rows = self._request(
            "GET",
            "/iserver/marketdata/snapshot",
            params=params,
        )
        if isinstance(rows, list) and rows and all(
            isinstance(r, dict) and not any(k in r for k in ("31", "84", "86")) for r in rows
        ):
            rows = self._request(
                "GET",
                "/iserver/marketdata/snapshot",
                params=params,
            )
        if not isinstance(rows, list):
            raise BrokerError("other", "IBKR snapshot 报价返回结构无效")

        now = ensure_utc(self._clock())
        out: dict[str, Quote] = {}
        seen: set[str] = set()
        for item in rows:
            if not isinstance(item, dict):
                continue
            cid = _contract_id(item.get("conid"))
            if cid is None:
                continue
            sym = self._conid_to_symbol.get(cid, "")
            if not sym or conid_map.get(sym) != cid:
                continue
            if sym in seen:
                out.pop(sym, None)
                continue
            seen.add(sym)
            # 6509 首字符 R 才是实时行情。缺失时间不能用本机收包时间补齐。
            updated = item.get("_updated")
            if (not _stock_matches(item, sym) or str(item.get("conidEx", cid)).split("@", 1)[0] != str(cid)
                    or not str(item.get("6509", "")).startswith("R")
                    or type(updated) is not int or not 10**12 <= updated < 10**13):
                continue
            ts = datetime.fromtimestamp(updated / 1000, tz=timezone.utc)
            if ts > now:
                continue
            bid = _parse_ibkr_price(item.get("84"))
            ask = _parse_ibkr_price(item.get("86"))
            last = _parse_ibkr_price(item.get("31"))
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
        acct, cash, positions = self._read_portfolio(account_id, radar=False)
        if cash is None:
            raise BrokerError("other", "IBKR 账户摘要缺少有效可用资金字段")
        return acct, cash, positions

    def radar_snapshot(self) -> tuple[str, float | None, dict[str, Position]]:
        """雷达只接受现金和实际市值，交易端继续按可用资金做风险检查。"""
        return self._read_portfolio(None, radar=True)

    def _read_portfolio(
        self, account_id: str | None, *, radar: bool,
    ) -> tuple[str, float | None, dict[str, Position]]:
        self._ensure_authenticated()
        acct = self._resolve_account_id(account_id)
        summary = self._request("GET", f"/portfolio/{acct}/summary")
        if not isinstance(summary, dict):
            raise BrokerError("other", "IBKR 账户资金摘要结构无效")

        def verify_owner(data: dict) -> None:
            if any(str(data[k]).strip() != acct for k in ("acctId", "accountId", "acctid", "account_id") if k in data):
                raise BrokerError("other", "盈透所属账户不匹配")

        verify_owner(summary)
        cash = None
        keys = ("totalcashvalue", "cashbalance") if radar else ("availablefunds", "totalcashvalue", "cashbalance", "settledcash")
        for key in keys:
            if key not in summary:
                continue
            node = summary.get(key)
            if isinstance(node, dict):
                verify_owner(node)
                if node.get("currency", "USD") != "USD" or node.get("isNull", False) is not False:
                    if not radar:
                        raise BrokerError("blocked", "盈透可用资金币种或金额无法核实")
                    continue
                node = node.get("amount")
            value = to_float(node, default=float("nan"))
            if math.isfinite(value) and (radar or value >= 0):
                cash = value
                break
            if not radar:
                raise BrokerError("blocked", "盈透可用资金无效")
        if cash is None and not radar:
            raise BrokerError("other", "IBKR 账户摘要缺少有效可用资金字段")

        pos_rows = self._request("GET", f"/portfolio/{acct}/positions/0")
        if not isinstance(pos_rows, list):
            raise BrokerError("other", "盈透持仓快照不可核实")
        if len(pos_rows) >= 100:
            # 只读第 0 页时，满页不能证明账户已完整列出。
            raise BrokerError("other", "盈透持仓首个分页已满，无法核实完整估值")
        positions: dict[str, Position] = {}
        observed: dict[str, int] = {}
        seen: set[str] = set()
        for row in pos_rows:
            if (not isinstance(row, dict) or row.get("assetClass", "STK") != "STK"
                    or row.get("secType", "STK") != "STK"):
                raise BrokerError("other", "盈透持仓所属账户或资产类别不可核实")
            verify_owner(row)
            sym = str(row.get("ticker") or row.get("symbol") or row.get("contractDesc") or "").strip().upper()
            if not sym or sym in seen or str(row.get("symbol", sym)).strip().upper() != sym:
                raise BrokerError("other", "盈透持仓标的缺失、重复或冲突")
            seen.add(sym)
            for left, right in (("position", "quantity"), ("mktValue", "marketValue")):
                if left in row and right in row and to_float(row[left], math.nan) != to_float(row[right], math.nan):
                    raise BrokerError("other", "盈透持仓数量或市值字段冲突")
            qty = to_float(row.get("position", row.get("quantity")), default=math.nan)
            if not math.isfinite(qty):
                raise BrokerError("other", "盈透持仓数量不可核实")
            if qty < 0:
                raise BrokerError("blocked", f"检测到 {sym} 空头持仓 ({qty})，系统仅支持纯多头")
            if qty == 0:
                if to_float(row.get("mktValue", row.get("marketValue", 0)), math.nan) != 0:
                    raise BrokerError("other", "盈透持仓数量与市值不符")
                continue
            if not radar:
                cid = _contract_id(row.get("conid"))
                if cid is None or not _stock_matches(row, sym):
                    raise BrokerError("blocked", "盈透美股持仓合约无法核实")
                observed[sym] = cid
            avg_px = to_float(row.get("avgPrice", row.get("avgCost")))
            mkt_val = to_float(row.get("mktValue", row.get("marketValue")), default=0.0 if radar else round(qty * avg_px, 4))
            if radar and row.get("currency", "USD") != "USD":
                avg_px = mkt_val = 0.0
            positions[sym] = Position(symbol=sym, quantity=qty, avg_price=avg_px, market_value=mkt_val)
        # 持仓行不能写入下单缓存，必须由独立美股合约查询确认。
        if observed and self._resolve_conids(list(observed)) != observed:
            raise BrokerError("blocked", "盈透持仓与美股合约不匹配")
        return acct, cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None, include_terminal: bool = False) -> list[OpenOrder]:
        account = account_id or self.account_id
        payload = self._request("GET", "/iserver/live_orders")
        rows = payload.get("orders") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise BrokerError("blocked", "无法核实券商订单列表")
        orders: list[OpenOrder] = []
        for row in rows:
            if not isinstance(row, dict):
                raise BrokerError("blocked", "无法核实券商订单行")
            raw_status = str(row.get("status") or row.get("order_status") or "").strip().upper()
            if not include_terminal and raw_status in _IBKR_TERMINAL_STATUSES:
                continue
            sym = str(row.get("ticker") or row.get("symbol") or "").strip().upper()
            side = str(row.get("side") or "").strip().upper()
            if side in {"B", "BOT"}:
                side = "BUY"
            elif side in {"S", "SLD"}:
                side = "SELL"
            fills = {to_float(row[k], -1.) for k in ("cum_fill", "filledQuantity", "filled") if k in row}
            filled = next(iter(fills), -1.0)
            rem = to_float(row.get("remainingQuantity"), -1.0)
            total_qty = to_float(row.get("totalSize", row.get("quantity", row.get("totalQuantity"))), default=-1.0)
            if total_qty < 0 and filled >= 0 and rem >= 0:
                total_qty = filled + rem
            if include_terminal and (total_qty <= 0 or total_qty < rem or total_qty < filled
                                     or (filled >= 0 and rem >= 0 and filled + rem > total_qty + 1e-10)):
                raise BrokerError("blocked", "委托总量缺失或与成交和剩余数量冲突")
            price = to_float(row.get("price", row.get("limit_price", row.get("lmtPrice"))))
            oid = str(row.get("orderId") or row.get("order_id") or "").strip()
            contract = _contract_id(row.get("conid", row.get("conId")))
            if (not oid or not sym or side not in {"BUY", "SELL"} or len(fills) > 1
                    or any(type(row[k]) not in (str, int) or str(row[k]).strip() != oid for k in ("orderId", "order_id") if k in row)
                    or not _order_terms_match(row, account, sym, contract, total_qty, price)
                    or not remaining_matches(row, total_qty, filled)
                    or ("outsideRTH" in row and type(row["outsideRTH"]) is not bool)
                    or len({_normalize_ibkr_status(row[k]) for k in ("status", "order_status") if k in row}) != 1
                    or (include_terminal and (not account or not any(k in row for k in ("acctId", "accountId", "account"))))):
                raise BrokerError("blocked", "盈透委托身份或回报字段不一致")
            created = ms_to_utc(row.get("lastExecutionTime_r"), fallback=datetime.min.replace(tzinfo=timezone.utc))
            orders.append(
                _IBKROrder(
                    duration=row.get("tif", "DAY"),
                    outside_rth=row.get("outsideRTH"),
                    order_id=oid,
                    client_order_id=str(row.get("cOID") or "").strip(),
                    contract_id=contract,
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

    def place_limit(
        self, *args: Any, report_submission: Any = None,
        expected_contract: int | None = None,
        pre_submit_check: Callable[[], bool] | None = None, **kwargs: Any,
    ) -> str:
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
        clean_qty, clean_price = equity_limit_terms(norm_side, raw_qty, raw_px)
        if clean_qty <= 0 or clean_price <= 0:
            raise BrokerError("rejected", "IBKR 下单数量与限价必须大于 0")

        acct = self._resolve_account_id(acct_id)
        safe_acct = urllib.parse.quote(acct, safe="")
        conid = self.resolve_conid(norm_sym)
        if _contract_id(conid) is None or (expected_contract is not None and conid != expected_contract):
            raise BrokerError("rejected", "盈透提交前合约已变化")
        outside_rth = extended_session(session_phase, "ibkr")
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
            if len(str(client_order_id).strip()) > 48:
                raise BrokerError("rejected", "盈透客户单号过长，禁止截断后提交")
            order_payload["cOID"] = str(client_order_id).strip()

        def verify_receipt(row: dict, *, warning: bool = False) -> None:
            """提示和最终回执均须归属本单，首个累计成交量在复查前落账。"""
            side = str(row.get("side", norm_side)).strip().upper()
            side = {"B": "BUY", "BOT": "BUY", "S": "SELL", "SLD": "SELL"}.get(side, side)
            statuses = {_normalize_ibkr_status(row[k]) for k in ("status", "order_status") if k in row}
            status = next(iter(statuses), "UNKNOWN")
            fills = {to_float(row[k], -1.) for k in ("cum_fill", "filledQuantity", "filled") if k in row}
            filled = next(iter(fills), 0.)
            if (not _order_terms_match(row, acct, norm_sym, conid, clean_qty, clean_price)
                    or row.get("tif", "DAY") != "DAY" or row.get("outsideRTH", outside_rth) is not outside_rth
                    or not remaining_matches(row, clean_qty, filled)
                    or side != norm_side
                    or ("cOID" in order_payload and row.get("cOID", order_payload["cOID"]) != order_payload["cOID"])
                    or len(statuses) > 1 or len(fills) > 1 or not 0 <= filled <= clean_qty
                    or (status == "FILLED" and filled != clean_qty)
                    or (filled and (warning or status == "REJECTED" or row.get("error")))):
                if report_submission:
                    report_submission(clean_qty, "CONFLICT")
                raise BrokerError("other", "盈透下单回执与实发委托或成交数量不符")
            if report_submission and not warning:
                report_submission(clean_qty, status, filled)

        def verify_before_send(*, confirmation: bool) -> None:
            # 查合约和每次提示均可能耗时。首发之后若无法继续，须保留未决意图供查单。
            if pre_submit_check is None:
                return
            try:
                permitted = pre_submit_check() is True
            except Exception:
                permitted = False
            if not permitted:
                raise BrokerError("unknown" if confirmation else "rejected", "盈透提交前实盘授权失效")

        order_body = {"orders": [order_payload]}
        verify_before_send(confirmation=False)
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
            if not isinstance(resp, list) or len(resp) != 1 or not isinstance(resp[0], dict):
                break
            first = resp[0]
            if any(k in first for k in ("order_id", "orderId", "order_status", "status", "error")):
                break
            reply_id, messages = first.get("id"), first.get("message")
            if (not isinstance(reply_id, str) or not reply_id.strip() or not isinstance(messages, list)
                    or not messages or not all(isinstance(m, str) and m.strip() for m in messages)):
                break
            verify_receipt(first, warning=True)
            warn_txt = " ".join(messages).lower()
            if any(kw in warn_txt for kw in _DANGEROUS_REPLY_KEYWORDS):
                raise BrokerError("rejected", f"IBKR 风控拦截（禁止自动越权确认融资/卖空/超限提示）：{first.get('message')}")
            safe_rid = urllib.parse.quote(reply_id, safe="")
            verify_before_send(confirmation=True)
            resp = self._request("POST", f"/iserver/reply/{safe_rid}", json_body={"confirmed": True})

        # 只有明确拒单才允许删除意图。缺号、冲突或一笔请求收到多条回报均须保留待查。
        result = resp[0] if isinstance(resp, list) and len(resp) == 1 else resp
        if isinstance(result, dict):
            verify_receipt(result)
            ids = [result[key] for key in ("order_id", "orderId") if key in result]
            statuses = {str(result[k]).strip().upper() for k in ("status", "order_status") if result.get(k)}
            error = result.get("error")
            if not ids and (statuses == {"REJECTED"} or (not statuses and str(error).strip().upper() == "REJECTED")):
                raise BrokerError("rejected", "IBKR 委托被拒绝")
            if (ids and not error and "REJECTED" not in statuses and len(statuses) <= 1
                    and all(type(oid) in (str, int) and oid and str(oid).strip() for oid in ids)
                    and len({str(oid).strip() for oid in ids}) == 1):
                oid = str(ids[0]).strip()
                self._order_symbols[oid] = norm_sym
                return oid
        raise BrokerError("other", "IBKR 下单未返回有效 order_id")

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        acct_id, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        acct = urllib.parse.quote(self._resolve_account_id(acct_id), safe="")
        oid = str(order_id or "").strip()
        if not oid:
            raise BrokerError("rejected", "IBKR 撤单缺少有效 order_id")
        safe_oid = urllib.parse.quote(oid, safe="")
        self._request("DELETE", f"/iserver/account/{acct}/order/{safe_oid}")

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, symbol = unpack_order_ref_args(*args, **kwargs)
        oid = str(order_id or "").strip()
        if not oid:
            raise BrokerError("rejected", "IBKR 查询订单状态缺少有效 order_id")
        safe_oid = urllib.parse.quote(oid, safe="")
        payload = self._request("GET", f"/iserver/account/order/status/{safe_oid}")
        if isinstance(payload, dict) and (payload.get("order_status") or payload.get("status")):
            expected = str(symbol or self._order_symbols.get(oid) or "").strip().upper()
            ids = [payload[k] for k in ("orderId", "order_id") if k in payload]
            symbols = [payload[k] for k in ("ticker", "symbol") if k in payload]
            account = _acct_id or self.account_id
            if (not expected or not ids or not symbols
                    or any(str(payload[k]).strip() != account for k in ("acctId", "accountId", "account") if k in payload)
                    or any(type(v) not in (int, str) or str(v).strip() != oid for v in ids)
                    or any(not isinstance(v, str) or v.strip().upper() != expected for v in symbols)):
                raise BrokerError("other", "盈透查单编号或标的不符")
            verify_order_terms(payload, expected_order, "totalQuantity", "cOID")
            if expected_order:
                contract = expected_order.get("contract_id")
                price = expected_order.get("limit_price")
                outside = extended_session(expected_order.get("session_phase"), "ibkr")
                if ("side" not in payload or not any(k in payload for k in ("quantity", "totalQuantity", "totalSize"))
                        or payload.get("tif", "DAY") != "DAY" or payload.get("outsideRTH", outside) is not outside
                        or not _order_terms_match(payload, account, expected, contract, expected_order["quantity"], price)
                        or (not expected_order.get("recovered") and (
                            not any(k in payload for k in ("acctId", "accountId", "account"))
                            or (contract and not any(k in payload for k in ("conid", "conId")))
                            or (price and not any(k in payload for k in ("price", "limit_price", "lmtPrice")))))):
                    raise BrokerError("other", "盈透查单账户、合约或委托条款不符")
                if "lastExecutionTime_r" in payload:
                    time = ms_to_utc(payload["lastExecutionTime_r"], fallback=datetime.min.replace(tzinfo=timezone.utc))
                    if not datetime.fromisoformat(expected_order["submitted_at"]) <= time <= expected_order["checked_at"]:
                        raise BrokerError("other", "盈透回报时间与委托不符")
                elif not expected_order.get("client_intent_id") or payload.get("cOID") != expected_order["client_intent_id"]:
                    raise BrokerError("other", "盈透回报缺少可核对的时间或原始客户单号")
            statuses = {_normalize_ibkr_status(payload[k]) for k in ("order_status", "status") if k in payload}
            if len(statuses) != 1:
                raise BrokerError("other", "盈透查单状态互相矛盾")
            status = statuses.pop()
            fills = {confirmed_fill(payload[k], status) for k in ("cum_fill", "filledQuantity", "filled") if k in payload}
            if len(fills) > 1:
                raise BrokerError("other", "盈透累计成交量互相矛盾")
            filled = fills.pop() if fills else confirmed_fill(None, status)
            if expected_order and not remaining_matches(payload, expected_order["quantity"], filled):
                raise BrokerError("other", "盈透回报的剩余数量与委托冲突")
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
