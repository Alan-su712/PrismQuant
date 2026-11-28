"""Bybit Spot V5 纯标准库适配器：零密钥免费行情/K线 + V5 HMAC-SHA256 现货交易（硬锁 category=spot, isLeverage=0）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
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

DEFAULT_BYBIT_BASE_URL = "https://api.bybit.com"
BYBIT_FALLBACK_BASES: tuple[str, ...] = (
    "https://api.bybit.com",
    "https://api.bytick.com",
    "https://api.bybitglobal.com",
)
_CASH_COINS = {"USDT", "USD"}


def default_bybit_oauth_token_path() -> Path:
    """返回本机 Bybit 官方 OAuth 凭据默认路径（优先 Windows %APPDATA%\\bybit\\oauth_token.json）。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "bybit" / "oauth_token.json"
    return Path.home() / "AppData" / "Roaming" / "bybit" / "oauth_token.json"


def load_bybit_oauth_credentials(path: Path | str | None = None) -> dict[str, Any]:
    """只读解析本机 Bybit OAuth AI 子账户凭据（oauth_token.json -> ai-account），绝不回显明文。"""
    target = Path(path) if path is not None else default_bybit_oauth_token_path()
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    ai_acct = raw.get("ai-account") if isinstance(raw.get("ai-account"), dict) else raw
    api_key = str(ai_acct.get("api_key") or "").strip()
    api_secret = str(ai_acct.get("api_secret") or "").strip()
    if not (api_key and api_secret):
        return {}
    env_tag = str(raw.get("env") or "mainnet").strip().lower()
    return {
        "api_key": api_key,
        "api_secret": api_secret,
        "sub_member_id": ai_acct.get("sub_member_id"),
        "env": env_tag,
        "path": str(target),
    }


def bybit_v5_hmac_sha256(
    timestamp_ms: int | str,
    api_key: str,
    recv_window: int | str,
    payload: str,
    api_secret: str,
) -> str:
    """计算 Bybit V5 标准签名: HMAC_SHA256(secret, timestamp + api_key + recv_window + query_or_body)。"""
    prehash = f"{timestamp_ms}{api_key}{recv_window}{payload}"
    return hmac.new(
        api_secret.encode("utf-8"),
        prehash.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _fmt_decimal(value: float, decimals: int = 8) -> str:
    text = f"{float(value):.{decimals}f}".rstrip("0").rstrip(".")
    return text if text and text != "-0" else "0"


def _normalize_bybit_status(raw_status: Any) -> str:
    s = str(raw_status or "").strip().upper()
    if s in {"CANCELLED", "CANCELED", "DEACTIVATED"}:
        return "CANCELED"
    if s == "FILLED":
        return "FILLED"
    if s == "PARTIALLYFILLED":
        return "PARTIALLY_FILLED"
    if s == "PARTIALLYFILLED_CANCELED":
        return "CANCELED"
    if s == "REJECTED":
        return "REJECTED"
    if s in {"NEW", "CREATED", "UNTRIGGERED"}:
        return "NEW"
    return s or "UNKNOWN"


class BybitSpotClient:
    """Bybit V5 纯现货客户端（硬锁 category='spot' 且 isLeverage=0，严禁衍生品与杠杆）。"""

    venue_id = "bybit"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="bybit",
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
        base_url: str = DEFAULT_BYBIT_BASE_URL,
        recv_window: int = 5000,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.base_url = str(base_url or DEFAULT_BYBIT_BASE_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.recv_window = max(1000, int(recv_window))
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("bybit") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._transport = transport or make_json_transport(venue_label="Bybit Spot")
        self._order_symbols: dict[str, str] = {}
        self._last_prices: dict[str, float] = {}

    def sync_server_time(self) -> int:
        """调用 Bybit 免费公共授时接口 /v5/market/time 校准本机时钟偏移，根治 Windows 时钟漂移导致的 10002 拒签。"""
        t0 = int(ensure_utc(self._clock()).timestamp() * 1000)
        res = self._public_request("/v5/market/time")
        t1 = int(ensure_utc(self._clock()).timestamp() * 1000)
        srv_ms = 0
        if res.get("_top_time"):
            srv_ms = int(to_float(res.get("_top_time"), 0.0))
        elif res.get("timeNano"):
            srv_ms = int(res["timeNano"]) // 1_000_000
        elif res.get("timeSecond"):
            srv_ms = int(to_float(res.get("timeSecond"), 0.0) * 1000.0)
        if srv_ms > 0:
            self._time_offset_ms = compute_server_time_offset_ms(t0, t1, srv_ms)
            self._time_synced = True
            if self._auto_sync_time:
                set_cached_time_offset_ms("bybit", self._time_offset_ms)
        return self._time_offset_ms

    def _signed_timestamp_ms(self) -> int:
        return int(ensure_utc(self._clock()).timestamp() * 1000) + self._time_offset_ms

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _unwrap_v5(self, payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise BrokerError("other", "Bybit V5 返回结构无效")
        ret_code = payload.get("retCode", 0)
        try:
            code_int = int(ret_code)
        except (TypeError, ValueError):
            code_int = -1
        if code_int != 0:
            msg = str(payload.get("retMsg") or "未知错误")
            cat = "auth" if code_int in {10003, 10004, 10005, 33004} else "rejected"
            raise BrokerError(cat, f"Bybit 错误 ({code_int}): {msg}")
        res = payload.get("result")
        return res if isinstance(res, dict) else {}

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, BYBIT_FALLBACK_BASES)

    def _public_request(self, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None) -> dict[str, Any]:
        rel = path if path.startswith("/") else f"/{path}"
        items = list(params.items()) if isinstance(params, dict) else list(params or [])
        filtered = [(k, v) for k, v in items if v is not None and v != ""]
        for k, v in filtered:
            if k == "category" and str(v).lower() != "spot":
                raise BrokerError("blocked", f"Bybit 通道严禁访问非现货 category: {v}")
        query = urllib.parse.urlencode(filtered)
        suffix = f"{rel}?{query}" if query else rel
        last_err: BrokerError | None = None
        for base in self._candidate_bases():
            url = f"{base}{suffix}"
            try:
                raw = self._transport("GET", url, {}, None, self.timeout)
                payload = decode_transport_result(raw, "Bybit Spot")
                result = self._unwrap_v5(payload)
                if "time" in payload and "time" not in result:
                    result = dict(result, _top_time=payload.get("time"))
                if base != self.base_url:
                    self.base_url = base
                return result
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
        *,
        params: list[tuple[str, Any]] | dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Bybit Spot API Key / Secret")
        if self._auto_sync_time and not self._time_synced:
            try:
                self.sync_server_time()
            except Exception:  # noqa: BLE001
                pass
        rel = path if path.startswith("/") else f"/{path}"
        verb = method.upper()
        rw_str = str(self.recv_window)

        def _execute_once() -> dict[str, Any]:
            ts_str = str(self._signed_timestamp_ms())
            if verb == "GET":
                items = list(params.items()) if isinstance(params, dict) else list(params or [])
                filtered = [(k, v) for k, v in items if v is not None and v != ""]
                for k, v in filtered:
                    if k == "category" and str(v).lower() != "spot":
                        raise BrokerError("blocked", f"Bybit 通道严禁访问非现货 category: {v}")
                query_str = urllib.parse.urlencode(filtered)
                sign = bybit_v5_hmac_sha256(ts_str, self._api_key, rw_str, query_str, self._api_secret)
                suffix = f"{rel}?{query_str}" if query_str else rel
                body_bytes = None
                headers = {
                    "X-BAPI-API-KEY": self._api_key,
                    "X-BAPI-TIMESTAMP": ts_str,
                    "X-BAPI-RECV-WINDOW": rw_str,
                    "X-BAPI-SIGN": sign,
                }
                bases = self._candidate_bases()
            else:
                body_obj = dict(json_body or {})
                if "category" in body_obj and str(body_obj["category"]).lower() != "spot":
                    raise BrokerError("blocked", f"Bybit 通道严禁访问非现货 category: {body_obj['category']}")
                if "isLeverage" in body_obj and int(body_obj["isLeverage"]) != 0:
                    raise BrokerError("blocked", "Bybit 通道严禁开启现货杠杆 (isLeverage 必须为 0)")
                body_str = json.dumps(body_obj, separators=(",", ":"), ensure_ascii=False)
                sign = bybit_v5_hmac_sha256(ts_str, self._api_key, rw_str, body_str, self._api_secret)
                suffix = rel
                body_bytes = body_str.encode("utf-8")
                headers = {
                    "Content-Type": "application/json",
                    "X-BAPI-API-KEY": self._api_key,
                    "X-BAPI-TIMESTAMP": ts_str,
                    "X-BAPI-RECV-WINDOW": rw_str,
                    "X-BAPI-SIGN": sign,
                }
                # POST/DELETE 下单撤单严禁自动切节点重放以防重复委托
                bases = [self.base_url]

            last_err: BrokerError | None = None
            for base in bases:
                url = f"{base}{suffix}"
                try:
                    raw = self._transport(verb, url, headers, body_bytes, self.timeout)
                    payload = decode_transport_result(raw, "Bybit Spot")
                    result = self._unwrap_v5(payload)
                    if verb == "GET" and base != self.base_url:
                        self.base_url = base
                    return result
                except BrokerError as err:
                    last_err = err
                    if verb == "GET" and err.category == "network":
                        continue
                    raise
            assert last_err is not None
            raise last_err

        try:
            return _execute_once()
        except BrokerError as err:
            if is_timestamp_drift_error(err):
                if self._auto_sync_time:
                    clear_cached_time_offset_ms("bybit")
                self.sync_server_time()
                return _execute_once()
            raise

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        wanted = [to_venue_symbol(s, self.venue_id) for s in symbols if str(s).strip()]
        if not wanted:
            return {}
        params: list[tuple[str, Any]] = [("category", "spot")]
        if len(wanted) == 1:
            params.append(("symbol", wanted[0]))
        res = self._public_request("/v5/market/tickers", params)
        rows = res.get("list") or []
        if not isinstance(rows, list):
            return {}

        wanted_set = set(wanted)
        now = ensure_utc(self._clock())
        ts_default = ms_to_utc(res.get("time", res.get("_top_time")), fallback=now)
        out: dict[str, Quote] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
            if not sym or sym not in wanted_set:
                continue
            bid = to_float(row.get("bid1Price", row.get("bidPrice")))
            ask = to_float(row.get("ask1Price", row.get("askPrice")))
            last = to_float(row.get("lastPrice"))
            if last <= 0 and bid > 0 and ask > 0:
                last = round((bid + ask) / 2.0, 8)
            if last > 0:
                self._last_prices[sym] = last
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts_default)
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
        params: list[tuple[str, Any]] = [
            ("category", "spot"),
            ("symbol", venue_sym),
            ("interval", interval),
            ("limit", min(1000, max(1, int(limit)))),
        ]
        if start is not None:
            params.append(("start", int(ensure_utc(start).timestamp() * 1000)))
        if end is not None:
            params.append(("end", int(ensure_utc(end).timestamp() * 1000)))

        res = self._public_request("/v5/market/kline", params)
        rows = res.get("list") or []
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
        return self._klines(symbol, interval="D", start=start, end=end, limit=max(30, int(days)))

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        return self._klines(symbol, interval="1", start=start, end=end, limit=1000)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct = str(account_id or "bybit-spot").strip() or "bybit-spot"
        res = self._signed_request("GET", "/v5/account/wallet-balance", params=[("accountType", "UNIFIED")])
        acct_list = res.get("list") or []
        if not isinstance(acct_list, list) or not acct_list or not isinstance(acct_list[0], dict):
            raise BrokerError("other", "Bybit 钱包余额返回结构无效")
        coins = acct_list[0].get("coin") or []
        if not isinstance(coins, list):
            coins = []

        cash = 0.0
        positions: dict[str, Position] = {}
        for row in coins:
            if not isinstance(row, dict):
                continue
            coin = str(row.get("coin") or "").strip().upper()
            if not coin:
                continue
            borrow = to_float(row.get("borrowAmount"))
            if borrow > 1e-6:
                raise BrokerError("blocked", f"检测到 Bybit {coin} 借币负债 ({borrow})，系统仅支持无杠杆纯现货")
            wallet_bal = to_float(row.get("walletBalance", row.get("equity")))
            locked = to_float(row.get("locked"))
            if wallet_bal < -1e-6:
                raise BrokerError("blocked", f"检测到 Bybit {coin} 负资产 ({wallet_bal})，已阻断")
            if coin == "USDT":
                avail = row.get("free") if row.get("free") not in (None, "") else row.get("availableToWithdraw")
                cash = round(
                    to_float(avail, default=max(0.0, wallet_bal - locked)),
                    6,
                )
                continue
            if coin in _CASH_COINS or wallet_bal <= 1e-8:
                continue
            sym = f"{coin}USDT"
            avg_px = to_float(row.get("avgPrice"), default=self._last_prices.get(sym, 0.0))
            mkt_val = to_float(row.get("usdValue"), default=round(wallet_bal * avg_px, 4))
            positions[sym] = Position(symbol=sym, quantity=wallet_bal, avg_price=avg_px, market_value=mkt_val)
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
        params: list[tuple[str, Any]] = [("category", "spot")]
        if symbol:
            params.append(("symbol", to_venue_symbol(symbol, self.venue_id)))
        res = self._signed_request("GET", "/v5/order/realtime", params=params)
        rows = res.get("list") or []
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
            status = _normalize_bybit_status(row.get("orderStatus"))
            if status in {"FILLED", "CANCELED", "REJECTED"}:
                continue
            self._order_symbols[oid] = sym
            orders.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=str(row.get("side") or "").strip().upper(),
                    quantity=to_float(row.get("qty")),
                    filled_quantity=to_float(row.get("cumExecQty")),
                    limit_price=to_float(row.get("price")),
                    status=status,
                    created_at=ms_to_utc(row.get("createdTime"), fallback=ref),
                )
            )
        return orders

    def _resolve_order_symbol_and_id(self, order_id: str, explicit_symbol: str | None) -> tuple[str, str]:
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
        raise BrokerError("rejected", f"Bybit Spot 订单 {raw} 缺少对应交易对 symbol")

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        _acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(venue_sym, self.venue_id)
        norm_side = str(side or "").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"Bybit 不支持的委托方向：{side}")
        if qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "Bybit 下单数量与限价必须大于 0")

        # 硬锁纯现货与零杠杆：category="spot", isLeverage=0
        body = {
            "category": "spot",
            "symbol": venue_sym,
            "side": "Buy" if norm_side == "BUY" else "Sell",
            "orderType": "Limit",
            "qty": _fmt_decimal(qty, 6),
            "price": _fmt_decimal(limit_price, 6),
            "timeInForce": "GTC",
            "isLeverage": 0,
        }
        res = self._signed_request("POST", "/v5/order/create", json_body=body)
        oid = str(res.get("orderId") or "").strip()
        if not oid:
            raise BrokerError("other", "Bybit 下单未返回有效 orderId")
        self._order_symbols[oid] = internal_sym
        return oid

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        self._signed_request(
            "POST",
            "/v5/order/cancel",
            json_body={"category": "spot", "symbol": venue_sym, "orderId": raw_oid},
        )

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        raw = str(order_id or "").strip()
        raw_oid = raw.split(":", 1)[1].strip() if ":" in raw else raw
        params: list[tuple[str, Any]] = [("category", "spot"), ("orderId", raw_oid)]
        if explicit_sym:
            params.append(("symbol", to_venue_symbol(explicit_sym, self.venue_id)))
        res = self._signed_request("GET", "/v5/order/realtime", params=params)
        rows = res.get("list") or []
        if not rows:
            res = self._signed_request("GET", "/v5/order/history", params=params)
            rows = res.get("list") or []
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            item = rows[0]
            return _normalize_bybit_status(item.get("orderStatus")), to_float(item.get("cumExecQty"))
        raise BrokerError("other", f"Bybit 未找到订单状态: {raw_oid}")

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
                    "message": "Bybit Spot 公开行情未返回有效 BTCUSDT 报价",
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
                    "message": f"Bybit 公开实时行情正常 ({latency_ms:.0f}ms，免密钥可运行加密模拟盘)",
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
                "message": f"Bybit Spot 行情与账户鉴权正常 · 长连接热延迟 {auth_ms:.0f}ms（总耗时 {total_ms:.0f}ms）",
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
                "message": f"Bybit Spot 连通测试失败：{err}",
            }
