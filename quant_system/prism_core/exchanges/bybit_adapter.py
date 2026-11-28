"""Bybit V5 Linear 永续合约与统一账户适配器（支持 947+ Linear 永续 / L2 盘口 / OAuth AI 子账户鉴权 / 原生 stopLoss）。"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance
from quant_system.venues.base import (
    TransportFn,
    build_failover_bases,
    clear_cached_time_offset_ms,
    compute_server_time_offset_ms,
    decode_transport_result,
    get_cached_time_offset_ms,
    is_timestamp_drift_error,
    make_json_transport,
    ms_to_utc,
    set_cached_time_offset_ms,
    to_float,
)
from quant_system.venues.bybit_client import (
    BYBIT_FALLBACK_BASES,
    DEFAULT_BYBIT_BASE_URL,
    bybit_v5_hmac_sha256,
    load_bybit_oauth_credentials,
)

BYBIT_PROFILE = ExchangeProfile(
    venue_id="bybit",
    display_name="Bybit",
    display_name_zh="Bybit",
    domain="crypto",
    perp_api_label="V5 Linear Perpetual",
    supports_perpetuals=True,
    supports_tradfi_perps=False,  # Bybit TradFi 需专用 MT5/股票子轨道，Linear 为加密永续
    supports_options=True,
    supports_alpha_pool=False,
    supports_funding_arb=True,
    maker_fee_bps=2.0,
    taker_fee_bps=5.5,
    default_min_notional_usd=5.0,
)

_BYBIT_INTERVAL_MAP = {
    "1m": "1",
    "5m": "5",
    "15m": "15",
    "30m": "30",
    "1h": "60",
    "4h": "240",
    "1d": "D",
}
_BYBIT_INTERVAL_MS = {
    "1": 60_000,
    "5": 300_000,
    "15": 900_000,
    "30": 1_800_000,
    "60": 3_600_000,
    "240": 14_400_000,
    "D": 86_400_000,
}


def _norm_bybit_symbol(symbol: str) -> str:
    clean = str(symbol or "").strip().upper().replace("/", "").replace("-", "")
    if clean and not clean.endswith(("USDT", "USDC")):
        clean = f"{clean}USDT"
    return clean


class BybitOmniAdapter:
    """实现 OmniExchangeAdapter 协议的 Bybit V5 Linear 永续衍生品适配器。"""

    profile = BYBIT_PROFILE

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
        self.recv_window = max(2000, int(recv_window))
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("bybit") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._transport = transport or make_json_transport(venue_label="Bybit V5 Linear")

    def sync_server_time(self) -> int:
        t0 = int(ensure_utc(self._clock()).timestamp() * 1000)
        res = self._public_get("/v5/market/time")
        t1 = int(ensure_utc(self._clock()).timestamp() * 1000)
        srv_ms = 0
        if res.get("timeNano"):
            srv_ms = int(res["timeNano"]) // 1_000_000
        elif res.get("timeSecond"):
            srv_ms = int(to_float(res.get("timeSecond"), 0.0) * 1000.0)
        if srv_ms > 0:
            self._time_offset_ms = compute_server_time_offset_ms(t0, t1, srv_ms)
            self._time_synced = True
            if self._auto_sync_time:
                set_cached_time_offset_ms("bybit", self._time_offset_ms)
        return self._time_offset_ms
        self._meta_cache: dict[str, dict[str, Any]] = {}

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> BybitOmniAdapter:
        from quant_system.secrets_store import get_secret

        key = get_secret("bybit_api_key", env_var="BYBIT_API_KEY", path=secrets_path)
        sec = get_secret("bybit_api_secret", env_var="BYBIT_API_SECRET", path=secrets_path)
        if not (key and sec):
            oauth = load_bybit_oauth_credentials()
            key = key or str(oauth.get("api_key") or "")
            sec = sec or str(oauth.get("api_secret") or "")
        return cls(api_key=key, api_secret=sec, timeout=timeout, transport=transport)

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, BYBIT_FALLBACK_BASES)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        suffix = path
        if params:
            qs = urllib.parse.urlencode([(k, v) for k, v in params.items() if v is not None and v != ""])
            if qs:
                suffix = f"{path}?{qs}"
        last_err: BrokerError | None = None
        for base in self._candidate_bases():
            url = f"{base}{suffix}"
            try:
                raw = self._transport("GET", url, {}, None, self.timeout)
                data = decode_transport_result(raw, "Bybit V5 Linear")
                if isinstance(data, dict) and int(data.get("retCode", 0) or 0) != 0:
                    raise BrokerError("rejected", f"Bybit V5 错误 ({data.get('retCode')}): {data.get('retMsg')}")
                if base != self.base_url:
                    self.base_url = base
                return data.get("result") if isinstance(data, dict) and isinstance(data.get("result"), dict) else {}
            except BrokerError as err:
                last_err = err
                if err.category == "network":
                    continue
                raise
        assert last_err is not None
        raise last_err

    def _signed_request(self, method: str, path: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Bybit API Key / Secret")
        if self._auto_sync_time and not self._time_synced:
            try:
                self.sync_server_time()
            except Exception:  # noqa: BLE001
                pass
        m = method.upper()

        def _execute_once() -> dict[str, Any]:
            ts_ms = int(ensure_utc(self._clock()).timestamp() * 1000) + self._time_offset_ms
            if m == "GET":
                qs = urllib.parse.urlencode([(k, v) for k, v in (params or {}).items() if v is not None and v != ""])
                sign = bybit_v5_hmac_sha256(ts_ms, self._api_key, self.recv_window, qs, self._api_secret)
                suffix = path + (f"?{qs}" if qs else "")
                body = None
                bases = self._candidate_bases()
            else:
                body_str = json.dumps(params or {}, separators=(",", ":"))
                sign = bybit_v5_hmac_sha256(ts_ms, self._api_key, self.recv_window, body_str, self._api_secret)
                suffix = path
                body = body_str.encode("utf-8")
                # POST/DELETE 严禁自动切节点重放以防重复委托
                bases = [self.base_url]
            headers = {
                "X-BAPI-API-KEY": self._api_key,
                "X-BAPI-TIMESTAMP": str(ts_ms),
                "X-BAPI-RECV-WINDOW": str(self.recv_window),
                "X-BAPI-SIGN": sign,
                "Content-Type": "application/json",
            }
            last_err: BrokerError | None = None
            for base in bases:
                url = f"{base}{suffix}"
                try:
                    raw = self._transport(m, url, headers, body, self.timeout)
                    data = decode_transport_result(raw, "Bybit V5 Linear")
                    if isinstance(data, dict) and int(data.get("retCode", 0) or 0) != 0:
                        code = int(data.get("retCode", -1))
                        cat = "auth" if code in {10003, 10004, 10005, 33004} else "rejected"
                        raise BrokerError(cat, f"Bybit V5 错误 ({code}): {data.get('retMsg')}")
                    if m == "GET" and base != self.base_url:
                        self.base_url = base
                    return data.get("result") if isinstance(data, dict) and isinstance(data.get("result"), dict) else {}
                except BrokerError as err:
                    last_err = err
                    if m == "GET" and err.category == "network":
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

    def exchange_info(self) -> dict[str, Any]:
        res = self._public_get("/v5/market/instruments-info", {"category": "linear", "limit": 1000})
        symbols_meta: dict[str, dict[str, Any]] = {}
        by_type: dict[str, list[str]] = {"COIN": []}
        for row in res.get("list") or []:
            if not isinstance(row, dict) or row.get("status") != "Trading":
                continue
            sym = str(row.get("symbol") or "").upper()
            if not sym.endswith("USDT"):
                continue
            lot = row.get("lotSizeFilter") or {}
            pf = row.get("priceFilter") or {}
            symbols_meta[sym] = {
                "symbol": sym,
                "underlying_type": "COIN",
                "contract_type": str(row.get("contractType") or "LinearPerpetual"),
                "base_asset": str(row.get("baseCoin") or ""),
                "quote_asset": str(row.get("quoteCoin") or "USDT"),
                "tick_size": max(1e-9, to_float(pf.get("tickSize"), 0.01)),
                "step_size": max(1e-9, to_float(lot.get("qtyStep"), 0.001)),
                "min_notional": max(5.0, to_float(lot.get("minNotionalValue"), 5.0)),
                "maint_margin_pct": 0.5,
            }
            by_type["COIN"].append(sym)
        self._meta_cache = dict(symbols_meta)
        return {
            "total_active": len(symbols_meta),
            "counts_by_type": {"COIN": len(by_type["COIN"])},
            "by_type": by_type,
            "symbols": symbols_meta,
        }

    def _fetch_tickers(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"category": "linear"}
        if symbol:
            params["symbol"] = _norm_bybit_symbol(symbol)
        res = self._public_get("/v5/market/tickers", params)
        return [r for r in (res.get("list") or []) if isinstance(r, dict)]

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = str(r.get("symbol") or "").upper()
            if not sym:
                continue
            mark = to_float(r.get("markPrice"), to_float(r.get("lastPrice"), 0.0))
            index = to_float(r.get("indexPrice"), mark)
            fr = to_float(r.get("fundingRate"), 0.0)
            basis_bps = ((mark - index) / index * 10000.0) if index > 1e-12 else 0.0
            out[sym] = {
                "symbol": sym,
                "mark_price": mark,
                "index_price": index,
                "basis_bps": round(basis_bps, 2),
                "last_funding_rate": fr,
                "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * 3.0 * 365.0 * 100.0, 2),
                "next_funding_ms": int(to_float(r.get("nextFundingTime"), 0.0)),
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = str(r.get("symbol") or "").upper()
            if not sym:
                continue
            out[sym] = {
                "symbol": sym,
                "last_price": to_float(r.get("lastPrice"), 0.0),
                "price_change_pct": round(to_float(r.get("price24hPcnt"), 0.0) * 100.0, 2),
                "quote_volume_usd": to_float(r.get("turnover24h"), 0.0),
                "high_price": to_float(r.get("highPrice24h"), 0.0),
                "low_price": to_float(r.get("lowPrice24h"), 0.0),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        sym = _norm_bybit_symbol(symbol)
        iv = "15min" if period in {"15m", "15min"} else "1h"
        try:
            res = self._public_get(
                "/v5/market/open-interest",
                {"category": "linear", "symbol": sym, "intervalTime": iv, "limit": max(2, min(20, int(limit)))},
            )
            lst = [r for r in (res.get("list") or []) if isinstance(r, dict)]
            if len(lst) >= 2:
                # Bybit 返回按时间倒序（index 0 最新）
                latest = to_float(lst[0].get("openInterest"), 0.0)
                oldest = to_float(lst[-1].get("openInterest"), 0.0)
                chg = ((latest - oldest) / oldest * 100.0) if oldest > 1e-12 else 0.0
                return {"symbol": sym, "open_interest": round(latest, 4), "open_interest_usd": 0.0, "oi_change_pct": round(chg, 3), "period": period}
        except Exception:  # noqa: BLE001
            pass
        return {"symbol": sym, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        """利用 Bybit V5 account-ratio / 近期成交主动买卖量计算 CVD 失衡比。"""
        sym = _norm_bybit_symbol(symbol)
        try:
            res = self._public_get("/v5/market/recent-trade", {"category": "linear", "symbol": sym, "limit": 60})
            buy_v = 0.0
            sell_v = 0.0
            for tr in res.get("list") or []:
                if not isinstance(tr, dict):
                    continue
                qty = to_float(tr.get("size"), 0.0) * to_float(tr.get("price"), 1.0)
                if str(tr.get("side") or "").lower() == "buy":
                    buy_v += qty
                else:
                    sell_v += qty
            ratio = (buy_v / sell_v) if sell_v > 1e-9 else (1.2 if buy_v > 0 else 1.0)
            return {
                "symbol": sym,
                "latest_ratio": round(ratio, 4),
                "window_ratio": round(ratio, 4),
                "buy_vol": round(buy_v, 2),
                "sell_vol": round(sell_v, 2),
                "period": period,
            }
        except Exception:  # noqa: BLE001
            return {"symbol": sym, "latest_ratio": 1.0, "window_ratio": 1.0, "buy_vol": 0.0, "sell_vol": 0.0, "period": period}

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        sym = _norm_bybit_symbol(symbol)
        try:
            res = self._public_get("/v5/market/orderbook", {"category": "linear", "symbol": sym, "limit": max(5, min(50, int(depth)))})
            bids = res.get("b") or []
            asks = res.get("a") or []
            best_bid = to_float(bids[0][0], 0.0) if bids else 0.0
            best_ask = to_float(asks[0][0], 0.0) if asks else 0.0
            mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
            spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 1e-12 else 0.0
            bid_val = sum(to_float(p, 0.0) * to_float(q, 0.0) for p, q in bids[:10])
            ask_val = sum(to_float(p, 0.0) * to_float(q, 0.0) for p, q in asks[:10])
            tot = bid_val + ask_val
            imb = ((bid_val - ask_val) / tot) if tot > 1e-12 else 0.0
            return OrderBookImbalance(sym, best_bid, best_ask, round(spread_bps, 2), round(bid_val, 2), round(ask_val, 2), round(imb, 4))
        except Exception:  # noqa: BLE001
            return OrderBookImbalance(sym, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def klines(
        self,
        symbol: str,
        *,
        interval: str = "1h",
        limit: int = 120,
        closed_only: bool = True,
    ) -> list[Bar]:
        sym = _norm_bybit_symbol(symbol)
        iv = _BYBIT_INTERVAL_MAP.get(str(interval).lower(), "60")
        iv_ms = _BYBIT_INTERVAL_MS.get(iv, 3_600_000)
        res = self._public_get(
            "/v5/market/kline",
            {"category": "linear", "symbol": sym, "interval": iv, "limit": max(5, min(200, int(limit)))},
        )
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars: list[Bar] = []
        # Bybit 返回按时间倒序 -> 需翻转为正序
        for row in reversed(res.get("list") or []):
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            start_ms = int(to_float(row[0], 0.0))
            if closed_only and (start_ms + iv_ms) > now_ms:
                continue
            o = to_float(row[1], 0.0)
            h = to_float(row[2], o)
            l = to_float(row[3], o)
            c = to_float(row[4], o)
            v = to_float(row[5], 0.0)
            if o <= 0.0 or c <= 0.0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ms_to_utc(start_ms, ensure_utc(self._clock())), open=o, high=h, low=l, close=c, volume=v))
        return bars

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        base = _norm_bybit_symbol(underlying).replace("USDT", "")
        if base not in {"BTC", "ETH", "SOL"}:
            return None
        try:
            res = self._public_get("/v5/market/tickers", {"category": "option", "baseCoin": base})
            lst = [r for r in (res.get("list") or []) if isinstance(r, dict)]
            ivs = [to_float(r.get("markIv"), 0.0) for r in lst if to_float(r.get("markIv"), 0.0) > 0]
            if not ivs:
                return None
            atm_iv = sum(ivs[:12]) / min(12, len(ivs))
            return {
                "underlying": f"{base}USDT",
                "spot_index": round(to_float(lst[0].get("underlyingPrice"), 0.0), 4),
                "n_contracts": len(ivs),
                "atm_iv_pct": round(atm_iv * 100.0, 2),
                "skew_25d_pct": None,
                "regime": "HIGH_VOL" if atm_iv * 100.0 >= 75.0 else "NEUTRAL",
            }
        except Exception:  # noqa: BLE001
            return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        return []

    def account_summary(self) -> dict[str, Any]:
        """100% 只读查询 Bybit UTA 统一账户永续权益与 Linear 持仓。"""
        if not self.has_credentials():
            return {
                "status": "unconfigured",
                "configured": False,
                "wallet_balance_usd": 0.0,
                "unrealized_pnl_usd": 0.0,
                "margin_balance_usd": 0.0,
                "available_balance_usd": 0.0,
                "maint_margin_usd": 0.0,
                "margin_ratio_pct": 0.0,
                "open_orders_count": 0,
                "positions": [],
                "message": "未配置 Bybit API 凭据",
            }
        try:
            wb = self._signed_request("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
            acct = (wb.get("list") or [{}])[0]
            wallet = to_float(acct.get("totalWalletBalance"), 0.0)
            unr = to_float(acct.get("totalPerpUPL"), 0.0)
            margin_bal = to_float(acct.get("totalMarginBalance"), wallet + unr)
            avail = to_float(acct.get("totalAvailableBalance"), 0.0)
            maint = to_float(acct.get("totalMaintenanceMargin"), 0.0)
            mm_rate = to_float(acct.get("accountMMRate"), 0.0) * 100.0

            pos_res = self._signed_request("GET", "/v5/position/list", {"category": "linear", "settleCoin": "USDT"})
            active_pos: list[dict[str, Any]] = []
            for p in pos_res.get("list") or []:
                if not isinstance(p, dict):
                    continue
                size = to_float(p.get("size"), 0.0)
                if size <= 1e-9:
                    continue
                side = "LONG" if str(p.get("side") or "").lower() == "buy" else "SHORT"
                entry = to_float(p.get("avgPrice"), 0.0)
                mark = to_float(p.get("markPrice"), entry)
                liq = to_float(p.get("liqPrice"), 0.0)
                buf = (abs(mark - liq) / mark * 100.0) if (mark > 0 and liq > 0) else 100.0
                active_pos.append({
                    "symbol": str(p.get("symbol") or "").upper(),
                    "side": side,
                    "quantity": size,
                    "entry_price": round(entry, 6),
                    "mark_price": round(mark, 6),
                    "liquidation_price": round(liq, 6),
                    "liq_buffer_pct": round(buf, 2),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealisedPnl"), 0.0), 4),
                    "notional_usd": round(to_float(p.get("positionValue"), size * mark), 2),
                    "leverage": int(to_float(p.get("leverage"), 1.0)),
                    "margin_mode": "ISOLATED" if int(to_float(p.get("tradeMode"), 0)) == 1 else "CROSS",
                })
            return {
                "status": "ready",
                "configured": True,
                "wallet_balance_usd": round(wallet, 2),
                "unrealized_pnl_usd": round(unr, 2),
                "margin_balance_usd": round(margin_bal, 2),
                "available_balance_usd": round(avail, 2),
                "maint_margin_usd": round(maint, 2),
                "margin_ratio_pct": round(mm_rate, 2),
                "open_orders_count": 0,
                "positions": active_pos,
                "message": "Bybit V5 Linear 统一交易账户只读同步正常",
            }
        except BrokerError as err:
            return {
                "status": "permission_denied" if err.category == "auth" else "error",
                "configured": True,
                "wallet_balance_usd": 0.0,
                "unrealized_pnl_usd": 0.0,
                "margin_balance_usd": 0.0,
                "available_balance_usd": 0.0,
                "maint_margin_usd": 0.0,
                "margin_ratio_pct": 0.0,
                "open_orders_count": 0,
                "positions": [],
                "message": str(err),
            }

    def ensure_isolated_and_leverage(self, symbol: str, leverage: int) -> dict[str, Any]:
        """强制切换 Bybit Linear 合约为逐仓并硬锁杠杆 <= 20x。"""
        sym = _norm_bybit_symbol(symbol)
        lev = int(leverage)
        if lev < 1 or lev > 20:
            raise BrokerError("rejected", f"风控硬锁拦截：请求杠杆 {lev}x 超出系统安全红线 [1x, 20x]")
        try:
            self._signed_request(
                "POST",
                "/v5/position/switch-isolated",
                {
                    "category": "linear",
                    "symbol": sym,
                    "tradeMode": 1,
                    "buyLeverage": str(lev),
                    "sellLeverage": str(lev),
                },
            )
        except BrokerError as err:
            msg_l = str(err).lower()
            if not any(code in msg_l for code in ("110026", "110043", "100028", "not modified", "unified")):
                raise
        try:
            lev_res = self._signed_request(
                "POST",
                "/v5/position/set-leverage",
                {
                    "category": "linear",
                    "symbol": sym,
                    "buyLeverage": str(lev),
                    "sellLeverage": str(lev),
                },
            )
        except BrokerError as err:
            if "110043" in str(err) or "not modified" in str(err).lower():
                lev_res = {"note": "leverage_unchanged"}
            else:
                raise
        return {"symbol": sym, "marginType": "ISOLATED", "leverage": lev, "exchange_ack": lev_res}

    def place_maker_protected_entry(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        leverage: int,
        limit_price: float,
        stop_price: float,
        take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        """Bybit V5 Linear PostOnly 限价开仓 + 原生单请求原子绑定 MarkPrice 服务端止损。"""
        from quant_system.prism_core.exchanges.base import format_step_value

        sym = _norm_bybit_symbol(symbol)
        raw_s = str(side or "").strip().upper()
        bybit_side = {"LONG": "Buy", "BUY": "Buy", "SHORT": "Sell", "SELL": "Sell"}.get(raw_s, "")
        if not bybit_side:
            raise BrokerError("rejected", f"非法 Bybit 合约方向: {side}")
        if float(quantity) <= 0.0 or float(limit_price) <= 0.0 or float(stop_price) <= 0.0:
            raise BrokerError("rejected", "开仓数量、限价与服务端止损价必须严格 > 0")

        self.ensure_isolated_and_leverage(sym, leverage)
        meta = self._meta_cache.get(sym) or {}
        step_sz = float(meta.get("step_size") or 0.001)
        tick_sz = float(meta.get("tick_size") or 0.0001)
        px_round = "down" if bybit_side == "Buy" else "up"
        qty_str = format_step_value(quantity, step_sz, rounding="down")
        px_str = format_step_value(limit_price, tick_sz, rounding=px_round)
        stop_str = format_step_value(stop_price, tick_sz, rounding="nearest")
        if to_float(qty_str, 0.0) <= 0.0:
            raise BrokerError("rejected", f"{sym} 规整后下单数量为 0（低于 Bybit qtyStep）")

        order_body: dict[str, Any] = {
            "category": "linear",
            "symbol": sym,
            "side": bybit_side,
            "orderType": "Limit",
            "qty": qty_str,
            "price": px_str,
            "timeInForce": "PostOnly",
            "positionIdx": 0,
            "stopLoss": stop_str,
            "slTriggerBy": "MarkPrice",
        }
        if take_profit_price is not None and float(take_profit_price) > 0.0:
            order_body["takeProfit"] = format_step_value(take_profit_price, tick_sz, rounding="nearest")
            order_body["tpTriggerBy"] = "MarkPrice"

        res = self._signed_request("POST", "/v5/order/create", order_body)
        return {
            "symbol": sym,
            "side": bybit_side.upper(),
            "margin_mode": "ISOLATED",
            "leverage": int(leverage),
            "entry_order": res,
            "stop_order": {"attached_stopLoss": stop_str, "triggerBy": "MarkPrice"},
        }

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        """撤销指定合约全部活动单，并用 reduceOnly 市价单清空持仓。"""
        sym = _norm_bybit_symbol(symbol)
        self._signed_request("POST", "/v5/order/cancel-all", {"category": "linear", "symbol": sym})
        pos_res = self._signed_request("GET", "/v5/position/list", {"category": "linear", "symbol": sym})
        closed = []
        for p in pos_res.get("list") or []:
            sz = to_float(p.get("size"), 0.0)
            if sz <= 1e-9:
                continue
            cur_side = str(p.get("side") or "")
            close_side = "Sell" if cur_side.lower() == "buy" else "Buy"
            r = self._signed_request(
                "POST",
                "/v5/order/create",
                {
                    "category": "linear",
                    "symbol": sym,
                    "side": close_side,
                    "orderType": "Market",
                    "qty": str(p.get("size") or sz),
                    "reduceOnly": True,
                    "positionIdx": int(to_float(p.get("positionIdx"), 0)),
                },
            )
            closed.append(r)
        return {"symbol": sym, "closed_orders": closed}
