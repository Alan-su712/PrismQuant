"""Gate.io Futures USDT v4 衍生品统一适配器（实现 OmniExchangeAdapter，全球直连免 451）。"""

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
from quant_system.venues.gateio_client import DEFAULT_GATEIO_BASE_URL, gateio_sign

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
    "1m": ("1m", 60_000),
    "5m": ("5m", 300_000),
    "15m": ("15m", 900_000),
    "30m": ("30m", 1_800_000),
    "1h": ("1h", 3_600_000),
    "4h": ("4h", 14_400_000),
    "1d": ("1d", 86_400_000),
    "1w": ("7d", 604_800_000),
    "1mo": ("30d", 2_592_000_000),
}


class GateIOOmniAdapter:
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
        self.base_url = str(base_url or DEFAULT_GATEIO_BASE_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.timeout = max(2.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._meta_cache: dict[str, dict[str, Any]] = {}
        self._ssl_context = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
        self._transport = transport or make_json_transport(
            venue_label="Gate.io Futures v4",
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
    ) -> GateIOOmniAdapter:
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
        url = f"{self.base_url}{path}"
        if params:
            clean = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        res = self._transport("GET", url, {"Accept": "application/json"}, None, self.timeout)
        return decode_transport_result(res, "Gate.io Futures v4")

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        body: dict[str, Any] | None = None,
    ) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Gate.io APIv4 Key / Secret")
        query_str = urllib.parse.urlencode({k: str(v) for k, v in (params or {}).items() if v is not None and v != ""})
        body_str = json.dumps(body, separators=(",", ":")) if body is not None else ""
        ts_sec = str(int(ensure_utc(self._clock()).timestamp()))
        sig = gateio_sign(method, path, query_str, body_str, ts_sec, self._api_secret)
        headers = {
            "KEY": self._api_key,
            "Timestamp": ts_sec,
            "SIGN": sig,
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        url = f"{self.base_url}{path}" + (f"?{query_str}" if query_str else "")
        res = self._transport(method.upper(), url, headers, body_str.encode("utf-8") if body_str else None, self.timeout)
        return decode_transport_result(res, "Gate.io Futures v4")

    def exchange_info(self) -> dict[str, Any]:
        rows = self._public_get("/api/v4/futures/usdt/contracts") or []
        symbols_meta: dict[str, dict[str, Any]] = {}
        by_type: dict[str, list[str]] = {"COIN": []}
        for row in rows:
            if not isinstance(row, dict) or row.get("in_delisting"):
                continue
            sym = from_venue_symbol(str(row.get("name") or ""), "gateio")
            if not sym.endswith("USDT"):
                continue
            quanto = max(1e-9, to_float(row.get("quanto_multiplier"), 0.0001))
            symbols_meta[sym] = {
                "symbol": sym,
                "underlying_type": "COIN",
                "contract_type": "PERPETUAL",
                "base_asset": sym[:-4],
                "quote_asset": "USDT",
                "tick_size": max(1e-9, to_float(row.get("order_price_round"), 0.01)),
                "step_size": quanto,
                "quanto_multiplier": quanto,
                "min_notional": 5.0,
                "maint_margin_pct": to_float(row.get("maintenance_rate"), 0.005) * 100.0,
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
            basis_bps = ((mark - index) / index * 10000.0) if index > 1e-12 else 0.0
            out[sym] = {
                "symbol": sym,
                "mark_price": mark,
                "index_price": index,
                "basis_bps": round(basis_bps, 2),
                "last_funding_rate": fr,
                "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * 3.0 * 365.0 * 100.0, 2),
                "next_funding_ms": 0,
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for r in self._fetch_tickers(symbol):
            sym = from_venue_symbol(str(r.get("contract") or ""), "gateio")
            if not sym:
                continue
            out[sym] = {
                "symbol": sym,
                "last_price": to_float(r.get("last"), 0.0),
                "price_change_pct": round(to_float(r.get("change_percentage"), 0.0), 2),
                "quote_volume_usd": to_float(r.get("volume_24h_quote") or r.get("volume_24h_settle"), 0.0),
                "high_price": to_float(r.get("high_24h"), 0.0),
                "low_price": to_float(r.get("low_24h"), 0.0),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        sym = from_venue_symbol(symbol, "gateio")
        iv = "15m" if period in {"15m", "15min"} else "1h"
        try:
            rows = self._public_get(
                "/api/v4/futures/usdt/contract_stats",
                {"contract": to_venue_symbol(sym, "gateio"), "interval": iv, "limit": max(2, min(20, int(limit)))},
            )
            lst = [r for r in (rows or []) if isinstance(r, dict)]
            if len(lst) >= 2:
                oldest = to_float(lst[0].get("open_interest_usd") or lst[0].get("open_interest"), 0.0)
                latest = to_float(lst[-1].get("open_interest_usd") or lst[-1].get("open_interest"), 0.0)
                chg = ((latest - oldest) / oldest * 100.0) if oldest > 1e-12 else 0.0
                return {
                    "symbol": sym,
                    "open_interest": round(to_float(lst[-1].get("open_interest"), 0.0), 4),
                    "open_interest_usd": round(latest, 2),
                    "oi_change_pct": round(chg, 3),
                    "period": period,
                }
        except Exception:  # noqa: BLE001
            pass
        return {"symbol": sym, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "gateio")
        try:
            trades = self._public_get(
                "/api/v4/futures/usdt/trades",
                {"contract": to_venue_symbol(sym, "gateio"), "limit": 60},
            )
            buy_v = 0.0
            sell_v = 0.0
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
        sym = from_venue_symbol(symbol, "gateio")
        try:
            data = self._public_get(
                "/api/v4/futures/usdt/order_book",
                {"contract": to_venue_symbol(sym, "gateio"), "limit": max(5, min(50, int(depth)))},
            )
            bids = data.get("bids") or [] if isinstance(data, dict) else []
            asks = data.get("asks") or [] if isinstance(data, dict) else []
            best_bid = to_float(bids[0].get("p"), 0.0) if bids and isinstance(bids[0], dict) else 0.0
            best_ask = to_float(asks[0].get("p"), 0.0) if asks and isinstance(asks[0], dict) else 0.0
            mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
            spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 1e-12 else 0.0
            bid_val = sum(to_float(x.get("p"), 0.0) * abs(to_float(x.get("s"), 0.0)) for x in bids[:10] if isinstance(x, dict))
            ask_val = sum(to_float(x.get("p"), 0.0) * abs(to_float(x.get("s"), 0.0)) for x in asks[:10] if isinstance(x, dict))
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
        sym = from_venue_symbol(symbol, "gateio")
        iv, iv_ms = _GATE_INTERVALS.get(str(interval).lower(), ("1h", 3_600_000))
        rows = self._public_get(
            "/api/v4/futures/usdt/candlesticks",
            {"contract": to_venue_symbol(sym, "gateio"), "interval": iv, "limit": max(10, min(1000, int(limit)))},
        )
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars: list[Bar] = []
        for row in rows or []:
            if not isinstance(row, dict):
                continue
            start_ms = int(to_float(row.get("t"), 0.0) * 1000)
            if closed_only and (start_ms + iv_ms) > now_ms:
                continue
            o = to_float(row.get("o"), 0.0)
            h = to_float(row.get("h"), o)
            lo = to_float(row.get("l"), o)
            c = to_float(row.get("c"), 0.0)
            v = max(0.0, to_float(row.get("v"), 0.0))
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
                "message": "未配置 Gate.io APIv4 凭据",
            }
        try:
            acct = self._signed_request("GET", "/api/v4/futures/usdt/accounts") or {}
            wallet = to_float(acct.get("total"), 0.0)
            unr = to_float(acct.get("unrealised_pnl"), 0.0)
            avail = to_float(acct.get("available"), 0.0)
            pos_rows = self._signed_request("GET", "/api/v4/futures/usdt/positions") or []
            positions: list[dict[str, Any]] = []
            for p in pos_rows:
                if not isinstance(p, dict):
                    continue
                sz = to_float(p.get("size"), 0.0)
                if abs(sz) <= 1e-12:
                    continue
                positions.append({
                    "symbol": from_venue_symbol(str(p.get("contract") or ""), "gateio"),
                    "side": "LONG" if sz > 0 else "SHORT",
                    "qty": abs(sz),
                    "entry_price": to_float(p.get("entry_price"), 0.0),
                    "mark_price": to_float(p.get("mark_price"), 0.0),
                    "unrealized_pnl_usd": round(to_float(p.get("unrealised_pnl"), 0.0), 4),
                    "leverage": int(to_float(p.get("leverage"), 1)),
                })
            return {
                "status": "ok",
                "configured": True,
                "wallet_balance_usd": round(wallet, 2),
                "unrealized_pnl_usd": round(unr, 2),
                "margin_balance_usd": round(wallet + unr, 2),
                "available_balance_usd": round(avail, 2),
                "maint_margin_usd": 0.0,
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
        # 安全门禁：Gate.io 条件单尚未实现，止损/止盈参数会被丢弃，直接下开仓单将造成实盘裸仓。
        # 在补齐交易所侧 STOP_MARKET 条件单前，禁止 Gate.io 实盘建仓（paper 路径不受影响）。
        raise BrokerError(
            "rejected",
            "gateio 实盘建仓暂不可用：尚未实现交易所侧止损单（避免无保护裸仓），请改用 paper 或 binance/bybit/okx",
        )

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        sym = from_venue_symbol(symbol, "gateio")
        contract = to_venue_symbol(sym, "gateio")
        res = self._signed_request(
            "POST",
            "/api/v4/futures/usdt/orders",
            body={"contract": contract, "size": 0, "price": "0", "tif": "ioc", "close": True},
        )
        return {"ok": True, "venue": "gateio", "symbol": sym, "raw": res}
