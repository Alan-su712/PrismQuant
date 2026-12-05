"""Bitget USDT-M Mix Futures V2 衍生品统一适配器（实现 OmniExchangeAdapter，全球直连免 451）。"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.prism_core.exchanges.base import (
    ExchangeProfile,
    OrderBookImbalance,
    format_step_value,
    quantize_step,
)
from quant_system.security.host_sentinel import HostSecuritySentinel
from quant_system.venues.base import (
    TransportFn,
    decode_transport_result,
    from_venue_symbol,
    make_json_transport,
    ms_to_utc,
    to_float,
    to_venue_symbol,
)
from quant_system.venues.bitget_client import DEFAULT_BITGET_BASE_URL, _unwrap_bitget, bitget_sign

BITGET_PROFILE = ExchangeProfile(
    venue_id="bitget",
    display_name="Bitget",
    display_name_zh="Bitget 衍生品",
    domain="crypto",
    perp_api_label="Bitget USDT-M Mix V2",
    supports_perpetuals=True,
    supports_tradfi_perps=False,
    supports_options=False,
    supports_alpha_pool=False,
    supports_funding_arb=True,
    maker_fee_bps=2.0,
    taker_fee_bps=6.0,
    default_min_notional_usd=5.0,
)

_BITGET_MIX_INTERVALS = {
    "1m": ("1m", 60_000),
    "5m": ("5m", 300_000),
    "15m": ("15m", 900_000),
    "30m": ("30m", 1_800_000),
    "1h": ("1H", 3_600_000),
    "4h": ("4H", 14_400_000),
    "1d": ("1Dutc", 86_400_000),
    "1w": ("1Wutc", 604_800_000),
    "1mo": ("1Mutc", 2_592_000_000),
}


class BitgetOmniAdapter:
    """Bitget V2 USDT-FUTURES 永续合约适配器。"""

    profile = BITGET_PROFILE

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
        self.base_url = str(base_url or DEFAULT_BITGET_BASE_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._passphrase = str(passphrase or "").strip()
        self.timeout = max(2.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._meta_cache: dict[str, dict[str, Any]] = {}
        self._ssl_context = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
        self._transport = transport or make_json_transport(
            venue_label="Bitget Mix V2",
            ssl_context=self._ssl_context,
            max_bytes=16 * 1024 * 1024,
        )

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> BitgetOmniAdapter:
        from quant_system.secrets_store import get_secret

        return cls(
            api_key=get_secret("bitget_api_key", env_var="BITGET_API_KEY", path=secrets_path),
            api_secret=get_secret("bitget_api_secret", env_var="BITGET_API_SECRET", path=secrets_path),
            passphrase=get_secret("bitget_api_passphrase", env_var="BITGET_API_PASSPHRASE", path=secrets_path),
            timeout=timeout,
            transport=transport,
        )

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret and self._passphrase)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        res = self._transport("GET", url, {"Accept": "application/json", "locale": "en-US"}, None, self.timeout)
        return _unwrap_bitget(decode_transport_result(res, "Bitget Mix V2"), "Bitget Mix V2")

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Bitget API Key / Secret / Passphrase")
        query_str = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_ms = str(int(ensure_utc(self._clock()).timestamp() * 1000))
        sig = bitget_sign(ts_ms, method, path, query_str, body_str, self._api_secret)
        headers = {
            "ACCESS-KEY": self._api_key,
            "ACCESS-SIGN": sig,
            "ACCESS-TIMESTAMP": ts_ms,
            "ACCESS-PASSPHRASE": self._passphrase,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "locale": "en-US",
        }
        url = f"{self.base_url}{path}" + (f"?{query_str}" if query_str else "")
        res = self._transport(method.upper(), url, headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        return _unwrap_bitget(decode_transport_result(res, "Bitget Mix V2"), "Bitget Mix V2")

    def exchange_info(self) -> dict[str, Any]:
        rows = self._public_get("/api/v2/mix/market/contracts", {"productType": "USDT-FUTURES"}) or []
        symbols_meta: dict[str, dict[str, Any]] = {}
        by_type: dict[str, list[str]] = {"COIN": []}
        for row in rows:
            if not isinstance(row, dict) or str(row.get("symbolStatus") or "").lower() not in {"normal", "listed", ""}:
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), "bitget")
            if not sym.endswith("USDT"):
                continue
            price_place = int(to_float(row.get("pricePlace"), 2))
            vol_place = int(to_float(row.get("volumePlace"), 3))
            tick = max(1e-9, 10.0 ** (-max(0, price_place)))
            step = max(1e-9, to_float(row.get("sizeMultiplier"), 10.0 ** (-max(0, vol_place))))
            symbols_meta[sym] = {
                "symbol": sym,
                "underlying_type": "COIN",
                "contract_type": "PERPETUAL",
                "base_asset": str(row.get("baseCoin") or sym[:-4]),
                "quote_asset": "USDT",
                "tick_size": tick,
                "step_size": step,
                "min_notional": max(5.0, to_float(row.get("minTradeUSDT"), 5.0)),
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
        if symbol:
            v_sym = to_venue_symbol(symbol, "bitget")
            data = self._public_get("/api/v2/mix/market/ticker", {"productType": "USDT-FUTURES", "symbol": v_sym})
            return [r for r in (data if isinstance(data, list) else [data]) if isinstance(r, dict)]
        data = self._public_get("/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"})
        return [r for r in (data or []) if isinstance(r, dict)]

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("symbol") or ""), "bitget")
            if not sym:
                continue
            mark = to_float(r.get("markPrice"), to_float(r.get("lastPr"), 0.0))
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
                "next_funding_ms": int(to_float(r.get("ts"), 0.0)),
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("symbol") or ""), "bitget")
            if not sym:
                continue
            out[sym] = {
                "symbol": sym,
                "last_price": to_float(r.get("lastPr"), 0.0),
                "price_change_pct": round(to_float(r.get("change24h"), 0.0) * 100.0, 2),
                "quote_volume_usd": to_float(r.get("usdtVolume") or r.get("quoteVolume"), 0.0),
                "high_price": to_float(r.get("high24h"), 0.0),
                "low_price": to_float(r.get("low24h"), 0.0),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "bitget")
        try:
            data = self._public_get(
                "/api/v2/mix/market/open-interest",
                {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget")},
            )
            lst = data.get("openInterestList") if isinstance(data, dict) else []
            oi = to_float(lst[0].get("size"), 0.0) if isinstance(lst, list) and lst else 0.0
            return {"symbol": sym, "open_interest": round(oi, 4), "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}
        except Exception:  # noqa: BLE001
            return {"symbol": sym, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "bitget")
        try:
            fills = self._public_get(
                "/api/v2/mix/market/fills",
                {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget"), "limit": 60},
            )
            buy_v = 0.0
            sell_v = 0.0
            for tr in fills or []:
                if not isinstance(tr, dict):
                    continue
                notional = to_float(tr.get("size"), 0.0) * to_float(tr.get("price"), 1.0)
                if str(tr.get("side") or "").lower() == "buy":
                    buy_v += notional
                else:
                    sell_v += notional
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
        sym = from_venue_symbol(symbol, "bitget")
        try:
            data = self._public_get(
                "/api/v2/mix/market/merge-depth",
                {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget"), "limit": max(5, min(50, int(depth)))},
            )
            bids = data.get("bids") or [] if isinstance(data, dict) else []
            asks = data.get("asks") or [] if isinstance(data, dict) else []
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
        sym = from_venue_symbol(symbol, "bitget")
        gran, iv_ms = _BITGET_MIX_INTERVALS.get(str(interval).lower(), ("1H", 3_600_000))
        rows = self._public_get(
            "/api/v2/mix/market/candles",
            {
                "productType": "USDT-FUTURES",
                "symbol": to_venue_symbol(sym, "bitget"),
                "granularity": gran,
                "limit": max(10, min(1000, int(limit))),
            },
        )
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars: list[Bar] = []
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            start_ms = int(to_float(row[0], 0.0))
            if closed_only and (start_ms + iv_ms) > now_ms:
                continue
            o = to_float(row[1], 0.0)
            h = to_float(row[2], o)
            lo = to_float(row[3], o)
            c = to_float(row[4], 0.0)
            v = max(0.0, to_float(row[5], 0.0))
            if o <= 0 or c <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ms_to_utc(start_ms), open=o, high=h, low=lo, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        del underlying
        return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        del limit
        return []

    def account_summary(self) -> dict[str, Any]:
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
                "message": "未配置 Bitget API 凭据",
            }
        try:
            accts = self._signed_request("GET", "/api/v2/mix/account/accounts", params={"productType": "USDT-FUTURES"}) or []
            acct = accts[0] if isinstance(accts, list) and accts else {}
            avail = to_float(acct.get("available"), 0.0)
            equity = to_float(acct.get("usdtEquity") or acct.get("accountEquity"), avail)
            unr = to_float(acct.get("unrealizedPL"), 0.0)
            wallet = equity - unr
            pos_rows = self._signed_request("GET", "/api/v2/mix/position/all-position", params={"productType": "USDT-FUTURES", "marginCoin": "USDT"}) or []
            positions: list[dict[str, Any]] = []
            for p in pos_rows:
                if not isinstance(p, dict):
                    continue
                qty = to_float(p.get("total"), 0.0)
                if abs(qty) <= 1e-12:
                    continue
                side = "LONG" if str(p.get("holdSide") or "").lower() == "long" else "SHORT"
                positions.append({
                    "symbol": from_venue_symbol(str(p.get("symbol") or ""), "bitget"),
                    "side": side,
                    "qty": abs(qty),
                    "entry_price": to_float(p.get("openPriceAvg"), 0.0),
                    "mark_price": to_float(p.get("markPrice"), 0.0),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealizedPL"), 0.0), 4),
                    "leverage": int(to_float(p.get("leverage"), 1)),
                })
            return {
                "status": "ok",
                "configured": True,
                "wallet_balance_usd": round(wallet, 2),
                "unrealized_pnl_usd": round(unr, 2),
                "margin_balance_usd": round(equity, 2),
                "available_balance_usd": round(avail, 2),
                "maint_margin_usd": 0.0,
                "margin_ratio_pct": round(to_float(acct.get("crossedRiskRate"), 0.0) * 100.0, 2),
                "open_orders_count": 0,
                "positions": positions,
            }
        except BrokerError as exc:
            return {"status": "error", "configured": True, "error": str(exc), "positions": []}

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
        sym = from_venue_symbol(symbol, "bitget")
        v_sym = to_venue_symbol(sym, "bitget")
        if not self._meta_cache:
            try:
                self.exchange_info()
            except Exception:  # noqa: BLE001
                pass
        meta = self._meta_cache.get(sym, {})
        q_str = format_step_value(quantity, meta.get("step_size", 0.001), rounding="down")
        p_str = format_step_value(limit_price, meta.get("tick_size", 0.01), rounding="nearest")
        sl_str = format_step_value(stop_price, meta.get("tick_size", 0.01), rounding="nearest")
        if quantize_step(float(q_str), meta.get("step_size", 0.001)) <= 0:
            raise BrokerError("rejected", f"Bitget 下单数量过小: {quantity}")
        clean_side = "buy" if str(side).upper() in {"BUY", "LONG"} else "sell"
        try:
            self._signed_request(
                "POST",
                "/api/v2/mix/account/set-leverage",
                body={
                    "symbol": v_sym,
                    "productType": "USDT-FUTURES",
                    "marginCoin": "USDT",
                    "leverage": str(max(1, min(20, int(leverage)))),
                },
            )
        except BrokerError:
            pass
        body: dict[str, Any] = {
            "symbol": v_sym,
            "productType": "USDT-FUTURES",
            "marginMode": "isolated",
            "marginCoin": "USDT",
            "size": q_str,
            "price": p_str,
            "side": clean_side,
            "orderType": "limit",
            "force": "post_only",
            "presetStopLossPrice": sl_str,
        }
        if take_profit_price and take_profit_price > 0:
            body["presetStopSurplusPrice"] = format_step_value(take_profit_price, meta.get("tick_size", 0.01), rounding="nearest")
        res = self._signed_request("POST", "/api/v2/mix/order/place-order", body=body)
        return {"ok": True, "venue": "bitget", "symbol": sym, "order_id": str((res or {}).get("orderId") or ""), "raw": res}

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        sym = from_venue_symbol(symbol, "bitget")
        res = self._signed_request(
            "POST",
            "/api/v2/mix/order/close-positions",
            body={"symbol": to_venue_symbol(sym, "bitget"), "productType": "USDT-FUTURES"},
        )
        return {"ok": True, "venue": "bitget", "symbol": sym, "raw": res}
