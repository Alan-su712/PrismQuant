"""Bitget / Gate.io / KuCoin / Hyperliquid 永续合约统一衍生品适配器。"""

from __future__ import annotations

import json
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    TransportFn,
    decode_transport_result,
    from_venue_symbol,
    ms_to_utc,
    to_float,
    to_venue_symbol,
)
from quant_system.venues.bitget_client import DEFAULT_BITGET_BASE_URL, _unwrap_bitget, bitget_sign
from quant_system.venues.gateio_client import DEFAULT_GATEIO_BASE_URL, gateio_sign
from quant_system.venues.hyperliquid_client import DEFAULT_HYPERLIQUID_BASE_URL, HyperliquidClient
from quant_system.venues.kucoin_client import DEFAULT_KUCOIN_FUTURES_URL, _unwrap_kucoin, kucoin_sign
from quant_system.venues.perps.base import (
    BaseOmniPerpAdapter,
    ExchangeProfile,
    OrderBookImbalance,
    compute_orderbook_imbalance,
    format_step_value,
    quantize_step,
    unconfigured_account_summary,
)

# ---------------------------------------------------------------------------
# 1. Bitget USDT-M Mix Futures V2
# ---------------------------------------------------------------------------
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
    "1m": ("1m", 60_000), "5m": ("5m", 300_000), "15m": ("15m", 900_000),
    "30m": ("30m", 1_800_000), "1h": ("1H", 3_600_000), "4h": ("4H", 14_400_000),
    "1d": ("1Dutc", 86_400_000), "1w": ("1Wutc", 604_800_000), "1mo": ("1Mutc", 2_592_000_000),
}


class BitgetOmniAdapter(BaseOmniPerpAdapter):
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
        self._init_common(base_url=base_url, default_url=DEFAULT_BITGET_BASE_URL, venue_label="Bitget Mix V2", timeout=max(2.0, float(timeout)), transport=transport, clock=clock)
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._passphrase = str(passphrase or "").strip()

    @classmethod
    def from_runtime(cls, *, secrets_path: Path | None = None, timeout: float = 10.0, transport: TransportFn | None = None) -> BitgetOmniAdapter:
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
        qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        res = self._transport("GET", url, {"Accept": "application/json", "locale": "en-US"}, None, self.timeout)
        return _unwrap_bitget(decode_transport_result(res, "Bitget Mix V2"), "Bitget Mix V2")

    def _signed_request(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Bitget API Key / Secret / Passphrase")
        qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_ms = str(int(ensure_utc(self._clock()).timestamp() * 1000))
        headers = {
            "ACCESS-KEY": self._api_key,
            "ACCESS-SIGN": bitget_sign(ts_ms, method, path, qs, body_str, self._api_secret),
            "ACCESS-TIMESTAMP": ts_ms,
            "ACCESS-PASSPHRASE": self._passphrase,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "locale": "en-US",
        }
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        res = self._transport(method.upper(), url, headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        return _unwrap_bitget(decode_transport_result(res, "Bitget Mix V2"), "Bitget Mix V2")

    def exchange_info(self) -> dict[str, Any]:
        rows = self._public_get("/api/v2/mix/market/contracts", {"productType": "USDT-FUTURES"}) or []
        symbols_meta: dict[str, dict[str, Any]] = {}
        coins: list[str] = []
        for row in rows:
            if not isinstance(row, dict) or str(row.get("symbolStatus") or "").lower() not in {"normal", "listed", ""}:
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), "bitget")
            if not sym.endswith("USDT"):
                continue
            tick = max(1e-9, 10.0 ** (-max(0, int(to_float(row.get("pricePlace"), 2)))))
            step = max(1e-9, to_float(row.get("sizeMultiplier"), 10.0 ** (-max(0, int(to_float(row.get("volumePlace"), 3))))))
            symbols_meta[sym] = {
                "symbol": sym, "underlying_type": "COIN", "contract_type": "PERPETUAL",
                "base_asset": str(row.get("baseCoin") or sym[:-4]), "quote_asset": "USDT",
                "tick_size": tick, "step_size": step, "min_notional": max(5.0, to_float(row.get("minTradeUSDT"), 5.0)),
                "maint_margin_pct": 0.5,
            }
            coins.append(sym)
        self._meta_cache = dict(symbols_meta)
        return {"total_active": len(symbols_meta), "counts_by_type": {"COIN": len(coins)}, "by_type": {"COIN": coins}, "symbols": symbols_meta}

    def _fetch_tickers(self, symbol: str | None = None) -> list[dict[str, Any]]:
        if symbol:
            data = self._public_get("/api/v2/mix/market/ticker", {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(symbol, "bitget")})
            return [r for r in (data if isinstance(data, list) else [data]) if isinstance(r, dict)]
        return [r for r in (self._public_get("/api/v2/mix/market/tickers", {"productType": "USDT-FUTURES"}) or []) if isinstance(r, dict)]

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("symbol") or ""), "bitget")
            if not sym:
                continue
            mark = to_float(r.get("markPrice"), to_float(r.get("lastPr"), 0.0))
            index = to_float(r.get("indexPrice"), mark)
            fr = to_float(r.get("fundingRate"), 0.0)
            out[sym] = {
                "symbol": sym, "mark_price": mark, "index_price": index,
                "basis_bps": round(((mark - index) / index * 10000.0) if index > 1e-12 else 0.0, 2),
                "last_funding_rate": fr, "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * 3.0 * 365.0 * 100.0, 2), "next_funding_ms": int(to_float(r.get("ts"), 0.0)),
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("symbol") or ""), "bitget")
            if sym:
                out[sym] = {
                    "symbol": sym, "last_price": to_float(r.get("lastPr"), 0.0),
                    "price_change_pct": round(to_float(r.get("change24h"), 0.0) * 100.0, 2),
                    "quote_volume_usd": to_float(r.get("usdtVolume") or r.get("quoteVolume"), 0.0),
                    "high_price": to_float(r.get("high24h"), 0.0), "low_price": to_float(r.get("low24h"), 0.0),
                }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "bitget")
        try:
            data = self._public_get("/api/v2/mix/market/open-interest", {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget")})
            lst = data.get("openInterestList") if isinstance(data, dict) else []
            oi = to_float(lst[0].get("size"), 0.0) if isinstance(lst, list) and lst else 0.0
            return {"symbol": sym, "open_interest": round(oi, 4), "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}
        except Exception:  # noqa: BLE001
            return self._empty_oi(sym, period)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "bitget")
        try:
            fills = self._public_get("/api/v2/mix/market/fills", {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget"), "limit": 60})
            buy_v, sell_v = 0.0, 0.0
            for tr in fills or []:
                if not isinstance(tr, dict):
                    continue
                notional = to_float(tr.get("size"), 0.0) * to_float(tr.get("price"), 1.0)
                if str(tr.get("side") or "").lower() == "buy":
                    buy_v += notional
                else:
                    sell_v += notional
            ratio = (buy_v / sell_v) if sell_v > 1e-9 else (1.2 if buy_v > 0 else 1.0)
            return {"symbol": sym, "latest_ratio": round(ratio, 4), "window_ratio": round(ratio, 4), "buy_vol": round(buy_v, 2), "sell_vol": round(sell_v, 2), "period": period}
        except Exception:  # noqa: BLE001
            return self._empty_taker(sym, period)

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        sym = from_venue_symbol(symbol, "bitget")
        try:
            data = self._public_get("/api/v2/mix/market/merge-depth", {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget"), "limit": max(5, min(50, int(depth)))})
            bids = data.get("bids") or [] if isinstance(data, dict) else []
            asks = data.get("asks") or [] if isinstance(data, dict) else []
            return compute_orderbook_imbalance(sym, bids, asks)
        except Exception:  # noqa: BLE001
            return OrderBookImbalance(sym, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        sym = from_venue_symbol(symbol, "bitget")
        gran, iv_ms = _BITGET_MIX_INTERVALS.get(str(interval).lower(), ("1H", 3_600_000))
        rows = self._public_get("/api/v2/mix/market/candles", {"productType": "USDT-FUTURES", "symbol": to_venue_symbol(sym, "bitget"), "granularity": gran, "limit": max(10, min(1000, int(limit)))})
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars: list[Bar] = []
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            start_ms = int(to_float(row[0], 0.0))
            if closed_only and (start_ms + iv_ms) > now_ms:
                continue
            o, c = to_float(row[1], 0.0), to_float(row[4], 0.0)
            if o <= 0 or c <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ms_to_utc(start_ms), open=o, high=to_float(row[2], o), low=to_float(row[3], o), close=c, volume=max(0.0, to_float(row[5], 0.0))))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def account_summary(self) -> dict[str, Any]:
        if not self.has_credentials():
            return unconfigured_account_summary("未配置 Bitget API 凭据")
        try:
            accts = self._signed_request("GET", "/api/v2/mix/account/accounts", params={"productType": "USDT-FUTURES"}) or []
            acct = accts[0] if isinstance(accts, list) and accts else {}
            avail = to_float(acct.get("available"), 0.0)
            equity = to_float(acct.get("usdtEquity") or acct.get("accountEquity"), avail)
            unr = to_float(acct.get("unrealizedPL"), 0.0)
            pos_rows = self._signed_request("GET", "/api/v2/mix/position/all-position", params={"productType": "USDT-FUTURES", "marginCoin": "USDT"}) or []
            positions: list[dict[str, Any]] = []
            for p in pos_rows:
                if not isinstance(p, dict):
                    continue
                qty = to_float(p.get("total"), 0.0)
                if abs(qty) <= 1e-12:
                    continue
                positions.append({
                    "symbol": from_venue_symbol(str(p.get("symbol") or ""), "bitget"),
                    "side": "LONG" if str(p.get("holdSide") or "").lower() == "long" else "SHORT",
                    "qty": abs(qty),
                    "entry_price": to_float(p.get("openPriceAvg"), 0.0),
                    "mark_price": to_float(p.get("markPrice"), 0.0),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealizedPL"), 0.0), 4),
                    "leverage": int(to_float(p.get("leverage"), 1)),
                })
            return {
                "status": "ok", "configured": True,
                "wallet_balance_usd": round(equity - unr, 2), "unrealized_pnl_usd": round(unr, 2),
                "margin_balance_usd": round(equity, 2), "available_balance_usd": round(avail, 2),
                "maint_margin_usd": 0.0, "margin_ratio_pct": round(to_float(acct.get("crossedRiskRate"), 0.0) * 100.0, 2),
                "open_orders_count": 0, "positions": positions,
            }
        except BrokerError as exc:
            return {"status": "error", "configured": True, "error": str(exc), "positions": []}

    def place_maker_protected_entry(
        self, *, symbol: str, side: str, quantity: float, leverage: int, limit_price: float, stop_price: float, take_profit_price: float | None = None,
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
            self._signed_request("POST", "/api/v2/mix/account/set-leverage", body={"symbol": v_sym, "productType": "USDT-FUTURES", "marginCoin": "USDT", "leverage": str(max(1, min(20, int(leverage))))})
        except BrokerError:
            pass
        body: dict[str, Any] = {
            "symbol": v_sym, "productType": "USDT-FUTURES", "marginMode": "isolated", "marginCoin": "USDT",
            "size": q_str, "price": p_str, "side": clean_side, "orderType": "limit", "force": "post_only", "presetStopLossPrice": sl_str,
        }
        if take_profit_price and take_profit_price > 0:
            body["presetStopSurplusPrice"] = format_step_value(take_profit_price, meta.get("tick_size", 0.01), rounding="nearest")
        res = self._signed_request("POST", "/api/v2/mix/order/place-order", body=body)
        return {"ok": True, "venue": "bitget", "symbol": sym, "order_id": str((res or {}).get("orderId") or ""), "raw": res}

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        sym = from_venue_symbol(symbol, "bitget")
        res = self._signed_request("POST", "/api/v2/mix/order/close-positions", body={"symbol": to_venue_symbol(sym, "bitget"), "productType": "USDT-FUTURES"})
        return {"ok": True, "venue": "bitget", "symbol": sym, "raw": res}


# ---------------------------------------------------------------------------
# 2. Gate.io Futures USDT v4
# ---------------------------------------------------------------------------
GATEIO_PROFILE = ExchangeProfile(
    venue_id="gateio",
    display_name="Gate.io",
    display_name_zh="Gate.io 衍生品",
    domain="crypto",
    perp_api_label="Gate.io USDT Futures v4",
    supports_perpetuals=True,
    supports_tradfi_perps=False,
    supports_options=False,
    supports_alpha_pool=False,
    supports_funding_arb=True,
    maker_fee_bps=1.5,
    taker_fee_bps=5.0,
    default_min_notional_usd=5.0,
)
_GATE_INTERVALS = {
    "1m": ("1m", 60_000), "5m": ("5m", 300_000), "15m": ("15m", 900_000),
    "30m": ("30m", 1_800_000), "1h": ("1h", 3_600_000), "4h": ("4h", 14_400_000),
    "1d": ("1d", 86_400_000), "1w": ("7d", 604_800_000), "1mo": ("30d", 2_592_000_000),
}


class GateIOOmniAdapter(BaseOmniPerpAdapter):
    """Gate.io Futures USDT v4 永续合约适配器。"""

    profile = GATEIO_PROFILE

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
        self._init_common(base_url=base_url, default_url=DEFAULT_GATEIO_BASE_URL, venue_label="Gate.io Futures v4", timeout=max(2.0, float(timeout)), transport=transport, clock=clock)
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()

    @classmethod
    def from_runtime(cls, *, secrets_path: Path | None = None, timeout: float = 10.0, transport: TransportFn | None = None) -> GateIOOmniAdapter:
        from quant_system.secrets_store import get_secret

        return cls(
            api_key=get_secret("gateio_api_key", env_var="GATEIO_API_KEY", path=secrets_path),
            api_secret=get_secret("gateio_api_secret", env_var="GATEIO_API_SECRET", path=secrets_path),
            timeout=timeout,
            transport=transport,
        )

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        return decode_transport_result(self._transport("GET", url, {"Accept": "application/json"}, None, self.timeout), "Gate.io Futures v4")

    def _signed_request(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Gate.io APIv4 Key / Secret")
        qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_sec = str(int(ensure_utc(self._clock()).timestamp()))
        headers = {
            "KEY": self._api_key, "Timestamp": ts_sec,
            "SIGN": gateio_sign(method, path, qs, body_str, ts_sec, self._api_secret),
            "Accept": "application/json", "Content-Type": "application/json",
        }
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        res = self._transport(method.upper(), url, headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        return decode_transport_result(res, "Gate.io Futures v4")

    def exchange_info(self) -> dict[str, Any]:
        rows = self._public_get("/api/v4/futures/usdt/contracts") or []
        symbols_meta: dict[str, dict[str, Any]] = {}
        coins: list[str] = []
        for row in rows:
            if not isinstance(row, dict) or row.get("in_delisting"):
                continue
            sym = from_venue_symbol(str(row.get("name") or ""), "gateio")
            if not sym.endswith("USDT"):
                continue
            quanto = max(1e-9, to_float(row.get("quanto_multiplier"), 0.0001))
            symbols_meta[sym] = {
                "symbol": sym, "underlying_type": "COIN", "contract_type": "PERPETUAL",
                "base_asset": sym[:-4], "quote_asset": "USDT",
                "tick_size": max(1e-9, to_float(row.get("order_price_round"), 0.01)),
                "step_size": quanto, "quanto_multiplier": quanto, "min_notional": 5.0,
                "maint_margin_pct": to_float(row.get("maintenance_rate"), 0.005) * 100.0,
            }
            coins.append(sym)
        self._meta_cache = dict(symbols_meta)
        return {"total_active": len(symbols_meta), "counts_by_type": {"COIN": len(coins)}, "by_type": {"COIN": coins}, "symbols": symbols_meta}

    def _fetch_tickers(self, symbol: str | None = None) -> list[dict[str, Any]]:
        params = {"contract": to_venue_symbol(symbol, "gateio")} if symbol else None
        data = self._public_get("/api/v4/futures/usdt/tickers", params)
        return [r for r in (data if isinstance(data, list) else []) if isinstance(r, dict)]

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("contract") or ""), "gateio")
            if not sym:
                continue
            mark = to_float(r.get("mark_price"), to_float(r.get("last"), 0.0))
            index = to_float(r.get("index_price"), mark)
            fr = to_float(r.get("funding_rate"), 0.0)
            out[sym] = {
                "symbol": sym, "mark_price": mark, "index_price": index,
                "basis_bps": round(((mark - index) / index * 10000.0) if index > 1e-12 else 0.0, 2),
                "last_funding_rate": fr, "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * 3.0 * 365.0 * 100.0, 2), "next_funding_ms": 0,
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("contract") or ""), "gateio")
            if sym:
                out[sym] = {
                    "symbol": sym, "last_price": to_float(r.get("last"), 0.0),
                    "price_change_pct": round(to_float(r.get("change_percentage"), 0.0), 2),
                    "quote_volume_usd": to_float(r.get("volume_24h_quote") or r.get("volume_24h_settle"), 0.0),
                    "high_price": to_float(r.get("high_24h"), 0.0), "low_price": to_float(r.get("low_24h"), 0.0),
                }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        sym = from_venue_symbol(symbol, "gateio")
        iv = "15m" if period in {"15m", "15min"} else "1h"
        try:
            rows = self._public_get("/api/v4/futures/usdt/contract_stats", {"contract": to_venue_symbol(sym, "gateio"), "interval": iv, "limit": max(2, min(20, int(limit)))})
            lst = [r for r in (rows or []) if isinstance(r, dict)]
            if len(lst) >= 2:
                oldest = to_float(lst[0].get("open_interest_usd") or lst[0].get("open_interest"), 0.0)
                latest = to_float(lst[-1].get("open_interest_usd") or lst[-1].get("open_interest"), 0.0)
                chg = ((latest - oldest) / oldest * 100.0) if oldest > 1e-12 else 0.0
                return {"symbol": sym, "open_interest": round(to_float(lst[-1].get("open_interest"), 0.0), 4), "open_interest_usd": round(latest, 2), "oi_change_pct": round(chg, 3), "period": period}
        except Exception:  # noqa: BLE001
            pass
        return self._empty_oi(sym, period)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "gateio")
        try:
            trades = self._public_get("/api/v4/futures/usdt/trades", {"contract": to_venue_symbol(sym, "gateio"), "limit": 60})
            buy_v, sell_v = 0.0, 0.0
            for tr in trades or []:
                if not isinstance(tr, dict):
                    continue
                sz = to_float(tr.get("size"), 0.0)
                notional = abs(sz) * to_float(tr.get("price"), 1.0)
                if sz >= 0:
                    buy_v += notional
                else:
                    sell_v += notional
            ratio = (buy_v / sell_v) if sell_v > 1e-9 else (1.2 if buy_v > 0 else 1.0)
            return {"symbol": sym, "latest_ratio": round(ratio, 4), "window_ratio": round(ratio, 4), "buy_vol": round(buy_v, 2), "sell_vol": round(sell_v, 2), "period": period}
        except Exception:  # noqa: BLE001
            return self._empty_taker(sym, period)

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        sym = from_venue_symbol(symbol, "gateio")
        try:
            data = self._public_get("/api/v4/futures/usdt/order_book", {"contract": to_venue_symbol(sym, "gateio"), "limit": max(5, min(50, int(depth)))})
            bids = data.get("bids") or [] if isinstance(data, dict) else []
            asks = data.get("asks") or [] if isinstance(data, dict) else []
            return compute_orderbook_imbalance(sym, bids, asks, dict_price_key="p", dict_size_key="s")
        except Exception:  # noqa: BLE001
            return OrderBookImbalance(sym, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        sym = from_venue_symbol(symbol, "gateio")
        iv, iv_ms = _GATE_INTERVALS.get(str(interval).lower(), ("1h", 3_600_000))
        rows = self._public_get("/api/v4/futures/usdt/candlesticks", {"contract": to_venue_symbol(sym, "gateio"), "interval": iv, "limit": max(10, min(1000, int(limit)))})
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars: list[Bar] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            start_ms = int(to_float(row.get("t"), 0.0) * 1000)
            if closed_only and (start_ms + iv_ms) > now_ms:
                continue
            o, c = to_float(row.get("o"), 0.0), to_float(row.get("c"), 0.0)
            if o <= 0 or c <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ms_to_utc(start_ms), open=o, high=to_float(row.get("h"), o), low=to_float(row.get("l"), o), close=c, volume=max(0.0, to_float(row.get("v"), 0.0))))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def account_summary(self) -> dict[str, Any]:
        if not self.has_credentials():
            return unconfigured_account_summary("未配置 Gate.io APIv4 凭据")
        try:
            acct = self._signed_request("GET", "/api/v4/futures/usdt/accounts") or {}
            wallet = to_float(acct.get("total"), 0.0)
            unr = to_float(acct.get("unrealised_pnl"), 0.0)
            avail = to_float(acct.get("available"), 0.0)
            positions: list[dict[str, Any]] = []
            for p in (self._signed_request("GET", "/api/v4/futures/usdt/positions") or []):
                if not isinstance(p, dict):
                    continue
                sz = to_float(p.get("size"), 0.0)
                if abs(sz) <= 1e-12:
                    continue
                positions.append({
                    "symbol": from_venue_symbol(str(p.get("contract") or ""), "gateio"),
                    "side": "LONG" if sz > 0 else "SHORT", "qty": abs(sz),
                    "entry_price": to_float(p.get("entry_price"), 0.0), "mark_price": to_float(p.get("mark_price"), 0.0),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealised_pnl"), 0.0), 4), "leverage": int(to_float(p.get("leverage"), 1)),
                })
            return {
                "status": "ok", "configured": True, "wallet_balance_usd": round(wallet, 2),
                "unrealized_pnl_usd": round(unr, 2), "margin_balance_usd": round(wallet + unr, 2),
                "available_balance_usd": round(avail, 2), "maint_margin_usd": 0.0, "margin_ratio_pct": 0.0,
                "open_orders_count": 0, "positions": positions,
            }
        except BrokerError as exc:
            return {"status": "error", "configured": True, "error": str(exc), "positions": []}

    def place_maker_protected_entry(
        self, *, symbol: str, side: str, quantity: float, leverage: int, limit_price: float, stop_price: float, take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        raise BrokerError(
            "rejected",
            "gateio 实盘建仓暂不可用：尚未实现交易所侧止损单（避免无保护裸仓），请改用 paper 或 binance/bybit/okx",
        )

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        sym = from_venue_symbol(symbol, "gateio")
        res = self._signed_request("POST", "/api/v4/futures/usdt/orders", body={"contract": to_venue_symbol(sym, "gateio"), "size": 0, "price": "0", "tif": "ioc", "close": True})
        return {"ok": True, "venue": "gateio", "symbol": sym, "raw": res}


# ---------------------------------------------------------------------------
# 3. KuCoin Futures v1
# ---------------------------------------------------------------------------
KUCOIN_PROFILE = ExchangeProfile(
    venue_id="kucoin",
    display_name="KuCoin",
    display_name_zh="库币衍生品",
    domain="crypto",
    perp_api_label="KuCoin Futures v1",
    supports_perpetuals=True,
    supports_tradfi_perps=False,
    supports_options=False,
    supports_alpha_pool=False,
    supports_funding_arb=True,
    maker_fee_bps=2.0,
    taker_fee_bps=6.0,
    default_min_notional_usd=5.0,
)
_KUCOIN_FUT_GRANULARITY = {
    "1m": (1, 60_000), "5m": (5, 300_000), "15m": (15, 900_000), "30m": (30, 1_800_000),
    "1h": (60, 3_600_000), "4h": (240, 14_400_000), "1d": (1440, 86_400_000), "1w": (10080, 604_800_000),
}


def to_kucoin_futures_symbol(symbol: str) -> str:
    norm = from_venue_symbol(symbol, "kucoin")
    if norm.endswith("USDT"):
        base = norm[:-4]
        return f"{'XBT' if base == 'BTC' else base}USDTM"
    return norm


def from_kucoin_futures_symbol(symbol: str) -> str:
    return from_venue_symbol(symbol, "kucoin")


class KuCoinOmniAdapter(BaseOmniPerpAdapter):
    """KuCoin Futures v1 USDT 永续合约适配器。"""

    profile = KUCOIN_PROFILE

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        passphrase: str = "",
        base_url: str = DEFAULT_KUCOIN_FUTURES_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._init_common(base_url=base_url, default_url=DEFAULT_KUCOIN_FUTURES_URL, venue_label="KuCoin Futures", timeout=max(2.0, float(timeout)), transport=transport, clock=clock)
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._passphrase = str(passphrase or "").strip()

    @classmethod
    def from_runtime(cls, *, secrets_path: Path | None = None, timeout: float = 10.0, transport: TransportFn | None = None) -> KuCoinOmniAdapter:
        from quant_system.secrets_store import get_secret

        return cls(
            api_key=get_secret("kucoin_api_key", env_var="KUCOIN_API_KEY", path=secrets_path),
            api_secret=get_secret("kucoin_api_secret", env_var="KUCOIN_API_SECRET", path=secrets_path),
            passphrase=get_secret("kucoin_api_passphrase", env_var="KUCOIN_API_PASSPHRASE", path=secrets_path),
            timeout=timeout,
            transport=transport,
        )

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret and self._passphrase)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        url = f"{self.base_url}{path}" + (f"?{qs}" if qs else "")
        res = self._transport("GET", url, {"Accept": "application/json"}, None, self.timeout)
        return _unwrap_kucoin(decode_transport_result(res, "KuCoin Futures"), "KuCoin Futures")

    def _signed_request(self, method: str, path: str, *, params: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 KuCoin API Key / Secret / Passphrase")
        qs = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        endpoint = f"{path}?{qs}" if qs else path
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_ms = str(int(ensure_utc(self._clock()).timestamp() * 1000))
        sig, enc_pass = kucoin_sign(ts_ms, method, endpoint, body_str, self._api_secret, self._passphrase)
        headers = {
            "KC-API-KEY": self._api_key, "KC-API-SIGN": sig, "KC-API-TIMESTAMP": ts_ms,
            "KC-API-PASSPHRASE": enc_pass, "KC-API-KEY-VERSION": "2",
            "Content-Type": "application/json", "Accept": "application/json",
        }
        res = self._transport(method.upper(), f"{self.base_url}{endpoint}", headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        return _unwrap_kucoin(decode_transport_result(res, "KuCoin Futures"), "KuCoin Futures")

    def _active_contracts(self) -> list[dict[str, Any]]:
        return [r for r in (self._public_get("/api/v1/contracts/active") or []) if isinstance(r, dict)]

    def exchange_info(self) -> dict[str, Any]:
        symbols_meta: dict[str, dict[str, Any]] = {}
        coins: list[str] = []
        for row in self._active_contracts():
            raw_sym = str(row.get("symbol") or "").upper()
            if not raw_sym.endswith("USDTM"):
                continue
            sym = from_kucoin_futures_symbol(raw_sym)
            mult = max(1e-9, to_float(row.get("multiplier"), 0.001))
            symbols_meta[sym] = {
                "symbol": sym, "kucoin_symbol": raw_sym, "underlying_type": "COIN", "contract_type": "PERPETUAL",
                "base_asset": sym[:-4], "quote_asset": "USDT",
                "tick_size": max(1e-9, to_float(row.get("tickSize"), 0.01)), "step_size": mult, "multiplier": mult,
                "min_notional": 5.0, "maint_margin_pct": 0.5,
            }
            coins.append(sym)
        self._meta_cache = dict(symbols_meta)
        return {"total_active": len(symbols_meta), "counts_by_type": {"COIN": len(coins)}, "by_type": {"COIN": coins}, "symbols": symbols_meta}

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        target = from_kucoin_futures_symbol(symbol) if symbol else ""
        out: dict[str, dict[str, Any]] = {}
        for r in self._active_contracts():
            raw_sym = str(r.get("symbol") or "").upper()
            if not raw_sym.endswith("USDTM"):
                continue
            sym = from_kucoin_futures_symbol(raw_sym)
            if target and sym != target:
                continue
            mark = to_float(r.get("markPrice"), to_float(r.get("lastTradePrice"), 0.0))
            index = to_float(r.get("indexPrice"), mark)
            fr = to_float(r.get("fundingFeeRate"), 0.0)
            out[sym] = {
                "symbol": sym, "mark_price": mark, "index_price": index,
                "basis_bps": round(((mark - index) / index * 10000.0) if index > 1e-12 else 0.0, 2),
                "last_funding_rate": fr, "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * 3.0 * 365.0 * 100.0, 2),
                "next_funding_ms": int(to_float(r.get("nextFundingRateTime"), 0.0)),
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        target = from_kucoin_futures_symbol(symbol) if symbol else ""
        out: dict[str, dict[str, Any]] = {}
        for r in self._active_contracts():
            raw_sym = str(r.get("symbol") or "").upper()
            if not raw_sym.endswith("USDTM"):
                continue
            sym = from_kucoin_futures_symbol(raw_sym)
            if target and sym != target:
                continue
            out[sym] = {
                "symbol": sym, "last_price": to_float(r.get("lastTradePrice"), to_float(r.get("markPrice"), 0.0)),
                "price_change_pct": round(to_float(r.get("priceChgPct"), 0.0) * 100.0, 2),
                "quote_volume_usd": to_float(r.get("turnoverOf24h"), 0.0),
                "high_price": to_float(r.get("highPrice"), 0.0), "low_price": to_float(r.get("lowPrice"), 0.0),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        del limit
        sym = from_kucoin_futures_symbol(symbol)
        try:
            c = self._public_get(f"/api/v1/contracts/{urllib.parse.quote(to_kucoin_futures_symbol(sym), safe='')}") or {}
            oi = to_float(c.get("openInterest"), 0.0)
            mult = max(1e-9, to_float(c.get("multiplier"), 0.001))
            px = to_float(c.get("markPrice"), 0.0)
            return {"symbol": sym, "open_interest": round(oi * mult, 4), "open_interest_usd": round(oi * mult * px, 2), "oi_change_pct": 0.0, "period": period}
        except Exception:  # noqa: BLE001
            return self._empty_oi(sym, period)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_kucoin_futures_symbol(symbol)
        try:
            trades = self._public_get("/api/v1/trade/history", {"symbol": to_kucoin_futures_symbol(sym)}) or []
            buy_v, sell_v = 0.0, 0.0
            for tr in trades:
                if not isinstance(tr, dict):
                    continue
                notional = to_float(tr.get("size"), 0.0) * to_float(tr.get("price"), 1.0)
                if str(tr.get("side") or "").lower() == "buy":
                    buy_v += notional
                else:
                    sell_v += notional
            ratio = (buy_v / sell_v) if sell_v > 1e-9 else (1.2 if buy_v > 0 else 1.0)
            return {"symbol": sym, "latest_ratio": round(ratio, 4), "window_ratio": round(ratio, 4), "buy_vol": round(buy_v, 2), "sell_vol": round(sell_v, 2), "period": period}
        except Exception:  # noqa: BLE001
            return self._empty_taker(sym, period)

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        del depth
        sym = from_kucoin_futures_symbol(symbol)
        try:
            data = self._public_get("/api/v1/level2/depth20", {"symbol": to_kucoin_futures_symbol(sym)}) or {}
            return compute_orderbook_imbalance(sym, data.get("bids") or [] if isinstance(data, dict) else [], data.get("asks") or [] if isinstance(data, dict) else [])
        except Exception:  # noqa: BLE001
            return OrderBookImbalance(sym, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        sym = from_kucoin_futures_symbol(symbol)
        gran, iv_ms = _KUCOIN_FUT_GRANULARITY.get(str(interval).lower(), (60, 3_600_000))
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        from_ms = now_ms - max(10, min(200, int(limit))) * iv_ms
        rows = self._public_get("/api/v1/kline/query", {"symbol": to_kucoin_futures_symbol(sym), "granularity": gran, "from": from_ms, "to": now_ms})
        bars: list[Bar] = []
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            start_ms = int(to_float(row[0], 0.0))
            if closed_only and (start_ms + iv_ms) > now_ms:
                continue
            o, c = to_float(row[1], 0.0), to_float(row[4], 0.0)
            if o <= 0 or c <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ms_to_utc(start_ms), open=o, high=to_float(row[2], o), low=to_float(row[3], o), close=c, volume=max(0.0, to_float(row[5], 0.0))))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def account_summary(self) -> dict[str, Any]:
        if not self.has_credentials():
            return unconfigured_account_summary("未配置 KuCoin API 凭据")
        try:
            acct = self._signed_request("GET", "/api/v1/account-overview", params={"currency": "USDT"}) or {}
            equity = to_float(acct.get("accountEquity"), 0.0)
            unr = to_float(acct.get("unrealisedPNL"), 0.0)
            avail = to_float(acct.get("availableBalance"), 0.0)
            positions: list[dict[str, Any]] = []
            for p in (self._signed_request("GET", "/api/v1/positions") or []):
                if not isinstance(p, dict):
                    continue
                qty = to_float(p.get("currentQty"), 0.0)
                if abs(qty) <= 1e-12:
                    continue
                positions.append({
                    "symbol": from_kucoin_futures_symbol(str(p.get("symbol") or "")),
                    "side": "LONG" if qty > 0 else "SHORT", "qty": abs(qty),
                    "entry_price": to_float(p.get("avgEntryPrice"), 0.0), "mark_price": to_float(p.get("markPrice"), 0.0),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealisedPnl"), 0.0), 4), "leverage": int(to_float(p.get("realLeverage"), 1)),
                })
            return {
                "status": "ok", "configured": True, "wallet_balance_usd": round(equity - unr, 2),
                "unrealized_pnl_usd": round(unr, 2), "margin_balance_usd": round(equity, 2),
                "available_balance_usd": round(avail, 2), "maint_margin_usd": round(to_float(acct.get("positionMargin"), 0.0), 2),
                "margin_ratio_pct": 0.0, "open_orders_count": 0, "positions": positions,
            }
        except BrokerError as exc:
            return {"status": "error", "configured": True, "error": str(exc), "positions": []}

    def place_maker_protected_entry(
        self, *, symbol: str, side: str, quantity: float, leverage: int, limit_price: float, stop_price: float, take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        raise BrokerError(
            "rejected",
            "kucoin 实盘建仓暂不可用：尚未实现交易所侧止损单（避免无保护裸仓），请改用 paper 或 binance/bybit/okx",
        )

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        sym = from_kucoin_futures_symbol(symbol)
        res = self._signed_request(
            "POST",
            "/api/v1/orders",
            body={"clientOid": f"pq-close-{uuid.uuid4().hex[:12]}", "symbol": to_kucoin_futures_symbol(sym), "type": "market", "closeOrder": True},
        )
        return {"ok": True, "venue": "kucoin", "symbol": sym, "raw": res}


# ---------------------------------------------------------------------------
# 4. Hyperliquid DEX Perp
# ---------------------------------------------------------------------------
HYPERLIQUID_PROFILE = ExchangeProfile(
    venue_id="hyperliquid",
    display_name="Hyperliquid DEX",
    display_name_zh="Hyperliquid 链上永续",
    domain="crypto",
    perp_api_label="Hyperliquid L1 Perp DEX",
    supports_perpetuals=True,
    supports_tradfi_perps=False,
    supports_options=False,
    supports_alpha_pool=False,
    supports_funding_arb=True,
    maker_fee_bps=1.0,
    taker_fee_bps=3.5,
    default_min_notional_usd=10.0,
)
_HL_INTERVALS = {
    "1m": ("1m", 60_000), "5m": ("5m", 300_000), "15m": ("15m", 900_000), "30m": ("30m", 1_800_000),
    "1h": ("1h", 3_600_000), "4h": ("4h", 14_400_000), "1d": ("1d", 86_400_000), "1w": ("1w", 604_800_000), "1mo": ("1M", 2_592_000_000),
}


class HyperliquidOmniAdapter(BaseOmniPerpAdapter):
    """Hyperliquid DEX 统一衍生品适配器。"""

    profile = HYPERLIQUID_PROFILE

    def __init__(
        self,
        *,
        wallet_address: str = "",
        private_key: str = "",
        base_url: str = DEFAULT_HYPERLIQUID_BASE_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._client = HyperliquidClient(
            wallet_address=wallet_address, private_key=private_key, base_url=base_url,
            timeout=timeout, transport=transport, clock=self._clock,
        )

    @classmethod
    def from_runtime(cls, *, secrets_path: Path | None = None, timeout: float = 10.0, transport: TransportFn | None = None) -> HyperliquidOmniAdapter:
        from quant_system.secrets_store import get_secret

        return cls(
            wallet_address=get_secret("hyperliquid_wallet_address", env_var="HYPERLIQUID_WALLET_ADDRESS", path=secrets_path),
            private_key=get_secret("hyperliquid_private_key", env_var="HYPERLIQUID_PRIVATE_KEY", path=secrets_path),
            timeout=timeout,
            transport=transport,
        )

    def has_credentials(self) -> bool:
        return self._client.has_wallet_address()

    def exchange_info(self) -> dict[str, Any]:
        universe, _ = self._client.meta_and_asset_ctxs()
        symbols_meta: dict[str, dict[str, Any]] = {}
        coins: list[str] = []
        for row in universe:
            coin = str(row.get("name") or "").strip().upper()
            if not coin:
                continue
            sym = from_venue_symbol(coin, "hyperliquid")
            sz_dec = int(to_float(row.get("szDecimals"), 3))
            symbols_meta[sym] = {
                "symbol": sym, "coin": coin, "underlying_type": "COIN", "contract_type": "PERPETUAL",
                "base_asset": coin, "quote_asset": "USDC", "tick_size": 0.01,
                "step_size": max(1e-8, 10.0 ** (-max(0, sz_dec))), "min_notional": 10.0,
                "max_leverage": int(to_float(row.get("maxLeverage"), 20)), "maint_margin_pct": 0.5,
            }
            coins.append(sym)
        return {"total_active": len(symbols_meta), "counts_by_type": {"COIN": len(coins)}, "by_type": {"COIN": coins}, "symbols": symbols_meta}

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        target = to_venue_symbol(symbol, "hyperliquid") if symbol else ""
        universe, ctxs = self._client.meta_and_asset_ctxs()
        out: dict[str, dict[str, Any]] = {}
        for meta, ctx in zip(universe, ctxs):
            coin = str(meta.get("name") or "").strip().upper()
            if not coin or (target and coin != target):
                continue
            sym = from_venue_symbol(coin, "hyperliquid")
            mark = to_float(ctx.get("markPx"), to_float(ctx.get("midPx"), 0.0))
            oracle = to_float(ctx.get("oraclePx"), mark)
            fr_1h = to_float(ctx.get("funding"), 0.0)
            out[sym] = {
                "symbol": sym, "mark_price": mark, "index_price": oracle,
                "basis_bps": round(((mark - oracle) / oracle * 10000.0) if oracle > 1e-12 else 0.0, 2),
                "last_funding_rate": fr_1h * 8.0, "last_funding_pct": round(fr_1h * 8.0 * 100.0, 4),
                "annualized_funding_pct": round(fr_1h * 24.0 * 365.0 * 100.0, 2), "next_funding_ms": 0,
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        target = to_venue_symbol(symbol, "hyperliquid") if symbol else ""
        universe, ctxs = self._client.meta_and_asset_ctxs()
        out: dict[str, dict[str, Any]] = {}
        for meta, ctx in zip(universe, ctxs):
            coin = str(meta.get("name") or "").strip().upper()
            if not coin or (target and coin != target):
                continue
            sym = from_venue_symbol(coin, "hyperliquid")
            last = to_float(ctx.get("midPx"), to_float(ctx.get("markPx"), 0.0))
            prev = to_float(ctx.get("prevDayPx"), last)
            out[sym] = {
                "symbol": sym, "last_price": last,
                "price_change_pct": round(((last - prev) / prev * 100.0) if prev > 1e-12 else 0.0, 2),
                "quote_volume_usd": to_float(ctx.get("dayNtlVlm"), 0.0), "high_price": max(last, prev), "low_price": min(last, prev),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "hyperliquid")
        coin = to_venue_symbol(sym, "hyperliquid")
        try:
            universe, ctxs = self._client.meta_and_asset_ctxs()
            for meta, ctx in zip(universe, ctxs):
                if str(meta.get("name") or "").strip().upper() == coin:
                    oi = to_float(ctx.get("openInterest"), 0.0)
                    px = to_float(ctx.get("markPx"), 0.0)
                    return {"symbol": sym, "open_interest": round(oi, 4), "open_interest_usd": round(oi * px, 2), "oi_change_pct": 0.0, "period": period}
        except Exception:  # noqa: BLE001
            pass
        return self._empty_oi(sym, period)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "hyperliquid")
        try:
            imb = self.orderbook_imbalance(sym)
            ratio = (imb.bid_notional_top10 / imb.ask_notional_top10) if imb.ask_notional_top10 > 1e-9 else 1.0
            return {"symbol": sym, "latest_ratio": round(ratio, 4), "window_ratio": round(ratio, 4), "buy_vol": imb.bid_notional_top10, "sell_vol": imb.ask_notional_top10, "period": period}
        except Exception:  # noqa: BLE001
            return self._empty_taker(sym, period)

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        del depth
        sym = from_venue_symbol(symbol, "hyperliquid")
        try:
            book = self._client.info_post({"type": "l2Book", "coin": to_venue_symbol(sym, "hyperliquid")}) or {}
            levels = book.get("levels") if isinstance(book, dict) else []
            bids = levels[0] if isinstance(levels, list) and len(levels) >= 2 else []
            asks = levels[1] if isinstance(levels, list) and len(levels) >= 2 else []
            return compute_orderbook_imbalance(sym, bids, asks, dict_price_key="px", dict_size_key="sz")
        except Exception:  # noqa: BLE001
            return OrderBookImbalance(sym, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        sym = from_venue_symbol(symbol, "hyperliquid")
        hl_iv, iv_ms = _HL_INTERVALS.get(str(interval).lower(), ("1h", 3_600_000))
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars = self._client.candle_snapshot(sym, hl_iv, start_ms=now_ms - max(10, min(1000, int(limit))) * iv_ms, end_ms=now_ms)
        if closed_only:
            bars = [b for b in bars if (int(b.timestamp.timestamp() * 1000) + iv_ms) <= now_ms]
        return bars[-int(limit) :]

    def account_summary(self) -> dict[str, Any]:
        if not self._client.has_wallet_address():
            return unconfigured_account_summary("填入 0x 钱包地址即可免私钥只读审计 Hyperliquid 链上持仓与保证金")
        try:
            state = self._client.info_post({"type": "clearinghouseState", "user": self._client.wallet_address}) or {}
            ms = state.get("marginSummary") or {}
            equity = to_float(ms.get("accountValue"), 0.0)
            margin_used = to_float(ms.get("totalMarginUsed"), 0.0)
            withdrawable = to_float(state.get("withdrawable"), max(0.0, equity - margin_used))
            unr_total = 0.0
            positions: list[dict[str, Any]] = []
            for item in state.get("assetPositions") or []:
                p = item.get("position") if isinstance(item, dict) else None
                if not isinstance(p, dict):
                    continue
                szi = to_float(p.get("szi"), 0.0)
                if abs(szi) <= 1e-12:
                    continue
                unr = to_float(p.get("unrealizedPnl"), 0.0)
                unr_total += unr
                lev_obj = p.get("leverage") if isinstance(p.get("leverage"), dict) else {}
                positions.append({
                    "symbol": from_venue_symbol(str(p.get("coin") or ""), "hyperliquid"),
                    "side": "LONG" if szi > 0 else "SHORT", "qty": abs(szi),
                    "entry_price": to_float(p.get("entryPx"), 0.0),
                    "mark_price": abs(to_float(p.get("positionValue"), 0.0) / szi) if abs(szi) > 1e-12 else 0.0,
                    "unrealized_pnl_usd": round(unr, 4), "leverage": int(to_float(lev_obj.get("value"), 1)),
                })
            return {
                "status": "ok", "configured": True, "wallet_balance_usd": round(equity - unr_total, 2),
                "unrealized_pnl_usd": round(unr_total, 2), "margin_balance_usd": round(equity, 2),
                "available_balance_usd": round(withdrawable, 2), "maint_margin_usd": round(margin_used, 2),
                "margin_ratio_pct": round((margin_used / equity * 100.0) if equity > 1e-9 else 0.0, 2),
                "open_orders_count": len(self._client.open_orders()), "positions": positions,
            }
        except BrokerError as exc:
            return {"status": "error", "configured": True, "error": str(exc), "positions": []}

    def place_maker_protected_entry(
        self, *, symbol: str, side: str, quantity: float, leverage: int, limit_price: float, stop_price: float, take_profit_price: float | None = None,
    ) -> dict[str, Any]:
        del symbol, side, quantity, leverage, limit_price, stop_price, take_profit_price
        raise BrokerError("rejected", "Hyperliquid 链上实盘下单需 EIP-712 Agent Wallet 签名支持（当前支持免密钥 7x24 模拟盘与链上只读审计）")

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        del symbol
        raise BrokerError("rejected", "Hyperliquid 链上平仓需 EIP-712 Agent Wallet 签名支持")
