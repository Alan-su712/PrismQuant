"""KuCoin Futures v1 永续合约统一适配器（自动完成 XBTUSDTM <-> BTCUSDT 映射，免 451）。"""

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
from quant_system.prism_core.exchanges.base import (
    ExchangeProfile,
    OrderBookImbalance,
    format_step_value,
)
from quant_system.security.host_sentinel import HostSecuritySentinel
from quant_system.venues.base import (
    TransportFn,
    decode_transport_result,
    from_venue_symbol,
    make_json_transport,
    ms_to_utc,
    to_float,
)
from quant_system.venues.kucoin_client import DEFAULT_KUCOIN_FUTURES_URL, _unwrap_kucoin, kucoin_sign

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

# KuCoin Futures kline granularity 单位为分钟
_KUCOIN_FUT_GRANULARITY = {
    "1m": (1, 60_000),
    "5m": (5, 300_000),
    "15m": (15, 900_000),
    "30m": (30, 1_800_000),
    "1h": (60, 3_600_000),
    "4h": (240, 14_400_000),
    "1d": (1440, 86_400_000),
    "1w": (10080, 604_800_000),
}


def to_kucoin_futures_symbol(symbol: str) -> str:
    norm = from_venue_symbol(symbol, "kucoin")
    if norm.endswith("USDT"):
        base = norm[:-4]
        return f"{'XBT' if base == 'BTC' else base}USDTM"
    return norm


def from_kucoin_futures_symbol(symbol: str) -> str:
    return from_venue_symbol(symbol, "kucoin")


class KuCoinOmniAdapter:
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
        self.base_url = str(base_url or DEFAULT_KUCOIN_FUTURES_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._passphrase = str(passphrase or "").strip()
        self.timeout = max(2.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._meta_cache: dict[str, dict[str, Any]] = {}
        self._ssl_context = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
        self._transport = transport or make_json_transport(
            venue_label="KuCoin Futures",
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
    ) -> KuCoinOmniAdapter:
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
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        res = self._transport("GET", url, {"Accept": "application/json"}, None, self.timeout)
        return _unwrap_kucoin(decode_transport_result(res, "KuCoin Futures"), "KuCoin Futures")

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 KuCoin API Key / Secret / Passphrase")
        query_str = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        endpoint = f"{path}?{query_str}" if query_str else path
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_ms = str(int(ensure_utc(self._clock()).timestamp() * 1000))
        sig, enc_pass = kucoin_sign(ts_ms, method, endpoint, body_str, self._api_secret, self._passphrase)
        headers = {
            "KC-API-KEY": self._api_key,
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
        return _unwrap_kucoin(decode_transport_result(res, "KuCoin Futures"), "KuCoin Futures")

    def _active_contracts(self) -> list[dict[str, Any]]:
        rows = self._public_get("/api/v1/contracts/active") or []
        return [r for r in rows if isinstance(r, dict)]

    def exchange_info(self) -> dict[str, Any]:
        symbols_meta: dict[str, dict[str, Any]] = {}
        by_type: dict[str, list[str]] = {"COIN": []}
        for row in self._active_contracts():
            raw_sym = str(row.get("symbol") or "").upper()
            if not raw_sym.endswith("USDTM"):
                continue
            sym = from_kucoin_futures_symbol(raw_sym)
            mult = max(1e-9, to_float(row.get("multiplier"), 0.001))
            symbols_meta[sym] = {
                "symbol": sym,
                "kucoin_symbol": raw_sym,
                "underlying_type": "COIN",
                "contract_type": "PERPETUAL",
                "base_asset": sym[:-4],
                "quote_asset": "USDT",
                "tick_size": max(1e-9, to_float(row.get("tickSize"), 0.01)),
                "step_size": mult,
                "multiplier": mult,
                "min_notional": 5.0,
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
            basis_bps = ((mark - index) / index * 10000.0) if index > 1e-12 else 0.0
            out[sym] = {
                "symbol": sym,
                "mark_price": mark,
                "index_price": index,
                "basis_bps": round(basis_bps, 2),
                "last_funding_rate": fr,
                "last_funding_pct": round(fr * 100.0, 4),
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
                "symbol": sym,
                "last_price": to_float(r.get("lastTradePrice"), to_float(r.get("markPrice"), 0.0)),
                "price_change_pct": round(to_float(r.get("priceChgPct"), 0.0) * 100.0, 2),
                "quote_volume_usd": to_float(r.get("turnoverOf24h"), 0.0),
                "high_price": to_float(r.get("highPrice"), 0.0),
                "low_price": to_float(r.get("lowPrice"), 0.0),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        del limit
        sym = from_kucoin_futures_symbol(symbol)
        try:
            k_sym = to_kucoin_futures_symbol(sym)
            c = self._public_get(f"/api/v1/contracts/{urllib.parse.quote(k_sym, safe='')}") or {}
            oi = to_float(c.get("openInterest"), 0.0)
            mult = max(1e-9, to_float(c.get("multiplier"), 0.001))
            px = to_float(c.get("markPrice"), 0.0)
            return {"symbol": sym, "open_interest": round(oi * mult, 4), "open_interest_usd": round(oi * mult * px, 2), "oi_change_pct": 0.0, "period": period}
        except Exception:  # noqa: BLE001
            return {"symbol": sym, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_kucoin_futures_symbol(symbol)
        try:
            trades = self._public_get("/api/v1/trade/history", {"symbol": to_kucoin_futures_symbol(sym)}) or []
            buy_v = 0.0
            sell_v = 0.0
            for tr in trades:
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
        del depth
        sym = from_kucoin_futures_symbol(symbol)
        try:
            data = self._public_get("/api/v1/level2/depth20", {"symbol": to_kucoin_futures_symbol(sym)}) or {}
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
        sym = from_kucoin_futures_symbol(symbol)
        gran, iv_ms = _KUCOIN_FUT_GRANULARITY.get(str(interval).lower(), (60, 3_600_000))
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        from_ms = now_ms - max(10, min(200, int(limit))) * iv_ms
        rows = self._public_get(
            "/api/v1/kline/query",
            {
                "symbol": to_kucoin_futures_symbol(sym),
                "granularity": gran,
                "from": from_ms,
                "to": now_ms,
            },
        )
        bars: list[Bar] = []
        # KuCoin Futures kline: [time_ms, open, high, low, close, volume]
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
                "message": "未配置 KuCoin API 凭据",
            }
        try:
            acct = self._signed_request("GET", "/api/v1/account-overview", params={"currency": "USDT"}) or {}
            equity = to_float(acct.get("accountEquity"), 0.0)
            unr = to_float(acct.get("unrealisedPNL"), 0.0)
            avail = to_float(acct.get("availableBalance"), 0.0)
            pos_rows = self._signed_request("GET", "/api/v1/positions") or []
            positions: list[dict[str, Any]] = []
            for p in pos_rows:
                if not isinstance(p, dict):
                    continue
                qty = to_float(p.get("currentQty"), 0.0)
                if abs(qty) <= 1e-12:
                    continue
                positions.append({
                    "symbol": from_kucoin_futures_symbol(str(p.get("symbol") or "")),
                    "side": "LONG" if qty > 0 else "SHORT",
                    "qty": abs(qty),
                    "entry_price": to_float(p.get("avgEntryPrice"), 0.0),
                    "mark_price": to_float(p.get("markPrice"), 0.0),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealisedPnl"), 0.0), 4),
                    "leverage": int(to_float(p.get("realLeverage"), 1)),
                })
            return {
                "status": "ok",
                "configured": True,
                "wallet_balance_usd": round(equity - unr, 2),
                "unrealized_pnl_usd": round(unr, 2),
                "margin_balance_usd": round(equity, 2),
                "available_balance_usd": round(avail, 2),
                "maint_margin_usd": round(to_float(acct.get("positionMargin"), 0.0), 2),
                "margin_ratio_pct": 0.0,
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
        # 安全门禁：KuCoin 条件单尚未实现，止损/止盈参数会被丢弃，直接下开仓单将造成实盘裸仓。
        # 在补齐交易所侧 STOP 条件单前，禁止 KuCoin 实盘建仓（paper 路径不受影响）。
        raise BrokerError(
            "rejected",
            "kucoin 实盘建仓暂不可用：尚未实现交易所侧止损单（避免无保护裸仓），请改用 paper 或 binance/bybit/okx",
        )

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        sym = from_kucoin_futures_symbol(symbol)
        res = self._signed_request(
            "POST",
            "/api/v1/orders",
            body={
                "clientOid": f"pq-close-{uuid.uuid4().hex[:12]}",
                "symbol": to_kucoin_futures_symbol(sym),
                "type": "market",
                "closeOrder": True,
            },
        )
        return {"ok": True, "venue": "kucoin", "symbol": sym, "raw": res}
