"""OKX V5 SWAP 永续合约统一适配器（自动映射 BTCUSDT <-> BTC-USDT-SWAP / L2 深度 / 资金费率 / OI / 账户只读审计）。"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc, generate_client_order_id
from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance
from quant_system.security.host_sentinel import HostSecuritySentinel
from quant_system.venues.base import (
    TransportFn,
    build_failover_bases,
    get_cached_time_offset_ms,
    make_json_transport,
    ms_to_utc,
    to_float,
)
from quant_system.venues.crypto_protocol import (
    DEFAULT_OKX_BASE_URL,
    OKX_FALLBACK_BASES,
    execute_okx_v5_signed_request,
    execute_public_request,
    sync_okx_server_time,
    unwrap_okx_v5_payload,
)

# re-exports restored after lint autofix
from quant_system.venues.crypto_protocol import format_okx_iso_timestamp as format_okx_timestamp  # noqa: F401  # re-export (restored after lint autofix)

from quant_system.venues.crypto_protocol import sign_okx_v5_base64 as okx_sign_base64  # noqa: F401  # re-export (identity-tested)

OKX_PROFILE = ExchangeProfile(
    venue_id="okx",
    display_name="OKX",
    display_name_zh="OKX 欧易",
    domain="crypto",
    perp_api_label="V5 USDT-SWAP Perpetual",
    supports_perpetuals=True,
    supports_tradfi_perps=False,
    supports_options=False,
    supports_alpha_pool=False,
    supports_funding_arb=True,
    maker_fee_bps=2.0,
    taker_fee_bps=5.0,
    default_min_notional_usd=5.0,
)

_OKX_BAR_MAP = {
    "1m": "1m",
    "5m": "5m",
    "15m": "15m",
    "30m": "30m",
    "1h": "1H",
    "4h": "4H",
    "1d": "1Dutc",
}


def to_okx_swap_id(symbol: str) -> str:
    clean = str(symbol or "").strip().upper().replace("/", "-")
    if clean.endswith("-SWAP"):
        return clean
    clean = clean.replace("-", "")
    if clean.endswith("USDT") and len(clean) > 4:
        return f"{clean[:-4]}-USDT-SWAP"
    return f"{clean}-USDT-SWAP"


def from_okx_swap_id(inst_id: str) -> str:
    parts = str(inst_id or "").strip().upper().split("-")
    if len(parts) >= 2:
        return f"{parts[0]}{parts[1]}"
    return str(inst_id or "").strip().upper()


class OKXOmniAdapter:
    """实现 OmniExchangeAdapter 协议的 OKX V5 SWAP 衍生品适配器。"""

    profile = OKX_PROFILE

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        passphrase: str = "",
        base_url: str = DEFAULT_OKX_BASE_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.base_url = str(base_url or DEFAULT_OKX_BASE_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._passphrase = str(passphrase or "").strip()
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("okx") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._meta_cache: dict[str, dict[str, Any]] = {}
        self._has_custom_transport = transport is not None
        self._ssl_context = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
        self._transport = transport or make_json_transport(
            venue_label="OKX V5 SWAP",
            ssl_context=self._ssl_context,
            max_bytes=16 * 1024 * 1024,
        )

    def _set_base_url(self, base: str) -> None:
        self.base_url = base

    def sync_server_time(self) -> int:
        self._time_offset_ms = sync_okx_server_time(
            self._transport,
            self.base_url,
            timeout=self.timeout,
            cache_key="okx",
            clock=self._clock,
            persist_cache=self._auto_sync_time,
            fallback_bases=OKX_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
            default_offset_ms=self._time_offset_ms,
        )
        self._time_synced = True
        return self._time_offset_ms

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> OKXOmniAdapter:
        from quant_system.secrets_store import get_secret

        key = get_secret("okx_api_key", env_var="OKX_API_KEY", path=secrets_path)
        sec = get_secret("okx_api_secret", env_var="OKX_API_SECRET", path=secrets_path)
        pp = get_secret("okx_api_passphrase", env_var="OKX_API_PASSPHRASE", path=secrets_path)
        return cls(api_key=key, api_secret=sec, passphrase=pp, timeout=timeout, transport=transport)

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret and self._passphrase)

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, OKX_FALLBACK_BASES)

    def _signed_timestamp_dt(self) -> datetime:
        return ensure_utc(self._clock()) + timedelta(milliseconds=self._time_offset_ms)

    def _public_get(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        return execute_public_request(
            self._transport,
            self.base_url,
            path,
            params,
            timeout=self.timeout,
            venue_label="OKX V5 SWAP",
            unwrap_fn=lambda p: unwrap_okx_v5_payload(p, venue_label="OKX V5"),
            fallback_bases=OKX_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
        )

    def _signed_get(self, path: str, params: dict[str, Any] | None = None) -> list[Any]:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 OKX API Key / Secret / Passphrase")
        return execute_okx_v5_signed_request(
            self._transport,
            "GET",
            self.base_url,
            path,
            api_key=self._api_key,
            api_secret=self._api_secret,
            passphrase=self._passphrase,
            timestamp_ms_fn=self._signed_timestamp_dt,
            params=params,
            timeout=self.timeout,
            venue_label="OKX V5",
            fallback_bases=OKX_FALLBACK_BASES,
            resync_fn=self.sync_server_time,
            pre_sync_fn=self.sync_server_time if (self._auto_sync_time and not self._time_synced) else None,
            cache_key="okx",
            clear_cache_on_drift=self._auto_sync_time,
            on_base_switch=self._set_base_url,
        )

    def _signed_post(self, path: str, payload: dict[str, Any]) -> list[Any]:
        """发送签名 POST 写请求（自动应用时钟偏移与 50102 重签，网络异常绝不对备用节点重放）。"""
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 OKX API Key / Secret / Passphrase")
        return execute_okx_v5_signed_request(
            self._transport,
            "POST",
            self.base_url,
            path,
            api_key=self._api_key,
            api_secret=self._api_secret,
            passphrase=self._passphrase,
            timestamp_ms_fn=self._signed_timestamp_dt,
            json_body=payload or {},
            timeout=self.timeout,
            venue_label="OKX V5",
            fallback_bases=OKX_FALLBACK_BASES,
            resync_fn=self.sync_server_time,
            pre_sync_fn=self.sync_server_time if (self._auto_sync_time and not self._time_synced) else None,
            cache_key="okx",
            clear_cache_on_drift=self._auto_sync_time,
            check_sub_order=True,
        )

    def exchange_info(self) -> dict[str, Any]:
        rows = self._public_get("/api/v5/public/instruments", {"instType": "SWAP"})
        symbols_meta: dict[str, dict[str, Any]] = {}
        by_type: dict[str, list[str]] = {"COIN": []}
        for r in rows:
            if not isinstance(r, dict) or r.get("state") != "live":
                continue
            inst_id = str(r.get("instId") or "")
            if not inst_id.endswith("-USDT-SWAP"):
                continue
            sym = from_okx_swap_id(inst_id)
            symbols_meta[sym] = {
                "symbol": sym,
                "inst_id": inst_id,
                "underlying_type": "COIN",
                "contract_type": "SWAP",
                "base_asset": sym[:-4],
                "quote_asset": "USDT",
                "tick_size": max(1e-9, to_float(r.get("tickSz"), 0.01)),
                "step_size": max(1e-9, to_float(r.get("lotSz"), 1.0)),
                "ct_val": max(1e-9, to_float(r.get("ctVal"), 1.0)),
                "min_sz": max(1e-9, to_float(r.get("minSz"), 1.0)),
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
        out: dict[str, dict[str, Any]] = {}
        tickers = self.ticker_24hr(symbol)
        targets = [symbol] if symbol else list(tickers.keys())[:20]
        for sym in targets:
            if not sym:
                continue
            inst_id = to_okx_swap_id(sym)
            mark = float((tickers.get(from_okx_swap_id(inst_id)) or {}).get("last_price") or 0.0)
            fr = 0.0
            next_ms = 0
            try:
                frows = self._public_get("/api/v5/public/funding-rate", {"instId": inst_id})
                if frows and isinstance(frows[0], dict):
                    fr = to_float(frows[0].get("fundingRate"), 0.0)
                    next_ms = int(to_float(frows[0].get("fundingTime"), 0.0))
            except Exception:  # noqa: BLE001
                pass
            norm_sym = from_okx_swap_id(inst_id)
            out[norm_sym] = {
                "symbol": norm_sym,
                "mark_price": mark,
                "index_price": mark,
                "basis_bps": 0.0,
                "last_funding_rate": fr,
                "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * 3.0 * 365.0 * 100.0, 2),
                "next_funding_ms": next_ms,
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        if symbol:
            rows = self._public_get("/api/v5/market/ticker", {"instId": to_okx_swap_id(symbol)})
        else:
            rows = self._public_get("/api/v5/market/tickers", {"instType": "SWAP"})
        out: dict[str, dict[str, Any]] = {}
        for r in rows:
            if not isinstance(r, dict):
                continue
            inst_id = str(r.get("instId") or "")
            if not inst_id.endswith("-USDT-SWAP"):
                continue
            sym = from_okx_swap_id(inst_id)
            last = to_float(r.get("last"), 0.0)
            op24 = to_float(r.get("open24h"), last)
            chg = ((last - op24) / op24 * 100.0) if op24 > 1e-12 else 0.0
            out[sym] = {
                "symbol": sym,
                "last_price": last,
                "price_change_pct": round(chg, 2),
                "quote_volume_usd": to_float(r.get("volCcy24h"), 0.0) * last,
                "high_price": to_float(r.get("high24h"), last),
                "low_price": to_float(r.get("low24h"), last),
            }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        inst_id = to_okx_swap_id(symbol)
        sym = from_okx_swap_id(inst_id)
        try:
            rows = self._public_get("/api/v5/public/open-interest", {"instType": "SWAP", "instId": inst_id})
            if rows and isinstance(rows[0], dict):
                return {
                    "symbol": sym,
                    "open_interest": round(to_float(rows[0].get("oiCcy"), 0.0), 4),
                    "open_interest_usd": round(to_float(rows[0].get("oiUsd"), 0.0), 2),
                    "oi_change_pct": 0.0,
                    "period": period,
                }
        except Exception:  # noqa: BLE001
            pass
        return {"symbol": sym, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        inst_id = to_okx_swap_id(symbol)
        sym = from_okx_swap_id(inst_id)
        try:
            rows = self._public_get("/api/v5/market/trades", {"instId": inst_id, "limit": 60})
            buy_v = sum(to_float(r.get("sz"), 0.0) * to_float(r.get("px"), 1.0) for r in rows if isinstance(r, dict) and r.get("side") == "buy")
            sell_v = sum(to_float(r.get("sz"), 0.0) * to_float(r.get("px"), 1.0) for r in rows if isinstance(r, dict) and r.get("side") == "sell")
            ratio = (buy_v / sell_v) if sell_v > 1e-9 else (1.2 if buy_v > 0 else 1.0)
            return {"symbol": sym, "latest_ratio": round(ratio, 4), "window_ratio": round(ratio, 4), "buy_vol": round(buy_v, 2), "sell_vol": round(sell_v, 2), "period": period}
        except Exception:  # noqa: BLE001
            return {"symbol": sym, "latest_ratio": 1.0, "window_ratio": 1.0, "buy_vol": 0.0, "sell_vol": 0.0, "period": period}

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        inst_id = to_okx_swap_id(symbol)
        sym = from_okx_swap_id(inst_id)
        try:
            rows = self._public_get("/api/v5/market/books", {"instId": inst_id, "sz": max(5, min(20, int(depth)))})
            book = rows[0] if rows and isinstance(rows[0], dict) else {}
            bids = book.get("bids") or []
            asks = book.get("asks") or []
            best_bid = to_float(bids[0][0], 0.0) if bids else 0.0
            best_ask = to_float(asks[0][0], 0.0) if asks else 0.0
            mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
            spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 1e-12 else 0.0
            bid_val = sum(to_float(x[0], 0.0) * to_float(x[1], 0.0) for x in bids[:10])
            ask_val = sum(to_float(x[0], 0.0) * to_float(x[1], 0.0) for x in asks[:10])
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
        inst_id = to_okx_swap_id(symbol)
        sym = from_okx_swap_id(inst_id)
        bar_str = _OKX_BAR_MAP.get(str(interval).lower(), "1H")
        rows = self._public_get("/api/v5/market/candles", {"instId": inst_id, "bar": bar_str, "limit": max(5, min(200, int(limit)))})
        bars: list[Bar] = []
        for row in reversed(rows):
            if not isinstance(row, (list, tuple)) or len(row) < 9:
                continue
            # OKX 第 9 列 confirm == "1" 代表已收盘 K 线（严格零未来函数）
            if closed_only and str(row[8]) != "1":
                continue
            o = to_float(row[1], 0.0)
            h = to_float(row[2], o)
            l = to_float(row[3], o)
            c = to_float(row[4], o)
            v = to_float(row[5], 0.0)
            if o <= 0.0 or c <= 0.0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ms_to_utc(row[0], ensure_utc(self._clock())), open=o, high=h, low=l, close=c, volume=v))
        return bars

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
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
                "message": "未配置 OKX API 凭据",
            }
        try:
            bal_rows = self._signed_get("/api/v5/account/balance", {"ccy": "USDT"})
            pos_rows = self._signed_get("/api/v5/account/positions", {"instType": "SWAP"})
            first_bal = bal_rows[0] if (bal_rows and isinstance(bal_rows[0], dict)) else {}
            tot_eq = to_float(first_bal.get("totalEq"), 0.0)
            avail_eq = tot_eq
            details = first_bal.get("details")
            if isinstance(details, list) and details:
                acc_avail = sum(to_float(d.get("availEq", d.get("availBal")), 0.0) for d in details if isinstance(d, dict))
                if acc_avail > 0.0 or tot_eq == 0.0:
                    avail_eq = acc_avail
            active_pos: list[dict[str, Any]] = []
            for p in (pos_rows if isinstance(pos_rows, list) else []):
                if not isinstance(p, dict):
                    continue
                pos_sz = to_float(p.get("pos"), 0.0)
                if abs(pos_sz) <= 1e-9:
                    continue
                mark = to_float(p.get("markPx"), to_float(p.get("avgPx"), 0.0))
                liq = to_float(p.get("liqPx"), 0.0)
                buf = (abs(mark - liq) / mark * 100.0) if (mark > 0 and liq > 0) else 100.0
                active_pos.append({
                    "symbol": from_okx_swap_id(str(p.get("instId") or "")),
                    "side": "LONG" if pos_sz > 0 else "SHORT",
                    "quantity": abs(pos_sz),
                    "entry_price": round(to_float(p.get("avgPx"), 0.0), 6),
                    "mark_price": round(mark, 6),
                    "liquidation_price": round(liq, 6),
                    "liq_buffer_pct": round(buf, 2),
                    "unrealized_pnl_usd": round(to_float(p.get("upl"), 0.0), 4),
                    "notional_usd": round(to_float(p.get("notionalUsd"), 0.0), 2),
                    "leverage": int(to_float(p.get("lever"), 1.0)),
                    "margin_mode": "ISOLATED" if str(p.get("mgnMode") or "").lower() == "isolated" else "CROSS",
                })
            return {
                "status": "ready",
                "configured": True,
                "wallet_balance_usd": round(tot_eq, 2),
                "unrealized_pnl_usd": round(sum(p["unrealized_pnl_usd"] for p in active_pos), 2),
                "margin_balance_usd": round(tot_eq, 2),
                "available_balance_usd": round(avail_eq, 2),
                "maint_margin_usd": 0.0,
                "margin_ratio_pct": 0.0,
                "open_orders_count": 0,
                "positions": active_pos,
                "message": "OKX V5 SWAP 账户只读同步正常",
            }
        except BrokerError as err:
            err_status = "permission_denied" if getattr(err, "category", "") == "auth" else "network_error"
            return {
                "status": err_status,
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
        """对齐 OKX SWAP 逐仓 isolated 模式与用户设定的杠杆倍数（1x–125x）。"""
        inst_id = to_okx_swap_id(symbol)
        lev = int(leverage)
        if lev < 1 or lev > 125:
            raise BrokerError("rejected", f"无效杠杆倍数 {lev}x，需在交易所支持范围 [1x, 125x] 内。")
        ack = self._signed_post(
            "/api/v5/account/set-leverage",
            {"instId": inst_id, "lever": str(lev), "mgnMode": "isolated"},
        )
        return {"symbol": from_okx_swap_id(inst_id), "inst_id": inst_id, "marginType": "ISOLATED", "leverage": lev, "exchange_ack": ack}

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
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """OKX V5 SWAP post_only 限价挂单 + attachAlgoOrds 原子挂载标记价止损。"""
        from quant_system.prism_core.exchanges.base import format_step_value

        inst_id = to_okx_swap_id(symbol)
        sym = from_okx_swap_id(inst_id)
        raw_s = str(side or "").strip().upper()
        okx_side = {"LONG": "buy", "BUY": "buy", "SHORT": "sell", "SELL": "sell"}.get(raw_s, "")
        if not okx_side:
            raise BrokerError("rejected", f"非法 OKX SWAP 方向: {side}")
        if not (math.isfinite(float(quantity)) and math.isfinite(float(limit_price)) and math.isfinite(float(stop_price))):
            raise BrokerError("rejected", "开仓数量、限价与止损价必须为有限实数")
        if float(quantity) <= 0.0 or float(limit_price) <= 0.0 or float(stop_price) <= 0.0:
            raise BrokerError("rejected", "开仓数量、限价与服务端止损价必须严格 > 0")

        self.ensure_isolated_and_leverage(sym, leverage)
        if sym not in self._meta_cache and not self._has_custom_transport:
            try:
                self.exchange_info()
            except Exception:  # noqa: BLE001
                pass
        meta = self._meta_cache.get(sym) or {}
        ct_val = max(1e-9, float(meta.get("ct_val") or 1.0))
        lot_sz = max(1e-9, float(meta.get("step_size") or 1.0))
        min_sz = max(0.0, float(meta.get("min_sz") or lot_sz))
        tick_sz = max(1e-9, float(meta.get("tick_size") or 0.0001))

        raw_contracts = float(quantity) / ct_val
        sz_str = format_step_value(raw_contracts, lot_sz, rounding="down")
        if to_float(sz_str, 0.0) < max(1e-9, min_sz):
            raise BrokerError("rejected", f"{inst_id} 换算张数 ({sz_str}) 低于最小开仓张数 minSz={min_sz}")

        px_round = "down" if okx_side == "buy" else "up"
        px_str = format_step_value(limit_price, tick_sz, rounding=px_round)
        stop_str = format_step_value(stop_price, tick_sz, rounding="nearest")

        algo_ord: dict[str, Any] = {
            "slTriggerPx": stop_str,
            "slOrdPx": "-1",
            "slTriggerPxType": "mark",
        }
        if take_profit_price is not None and float(take_profit_price) > 0.0:
            algo_ord["tpTriggerPx"] = format_step_value(take_profit_price, tick_sz, rounding="nearest")
            algo_ord["tpOrdPx"] = "-1"
            algo_ord["tpTriggerPxType"] = "mark"

        cl_ord_id = str(client_order_id or generate_client_order_id("PQOKF"))
        res = self._signed_post(
            "/api/v5/trade/order",
            {
                "instId": inst_id,
                "tdMode": "isolated",
                "side": okx_side,
                "ordType": "post_only",
                "sz": sz_str,
                "px": px_str,
                "clOrdId": cl_ord_id,
                "attachAlgoOrds": [algo_ord],
            },
        )
        return {
            "symbol": sym,
            "inst_id": inst_id,
            "side": okx_side.upper(),
            "margin_mode": "ISOLATED",
            "leverage": int(leverage),
            "contracts": sz_str,
            "client_order_id": cl_ord_id,
            "entry_order": res,
            "stop_order": algo_ord,
        }

    def reduce_position(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """提交 OKX SWAP reduceOnly 市价减仓单（分批止盈同步）。"""
        from quant_system.prism_core.exchanges.base import format_step_value

        inst_id = to_okx_swap_id(symbol)
        sym = from_okx_swap_id(inst_id)
        raw_s = str(side or "").strip().upper()
        close_side = {"LONG": "sell", "SELL": "sell", "SHORT": "buy", "BUY": "buy"}.get(raw_s, "")
        if not close_side:
            raise BrokerError("rejected", f"非法 OKX SWAP 减仓方向: {side}")
        if not math.isfinite(float(quantity)) or float(quantity) <= 0.0:
            raise BrokerError("rejected", "OKX 减仓数量必须为有限正数 (> 0)")
        meta = self._meta_cache.get(sym) or {}
        ct_val = max(1e-9, float(meta.get("ct_val") or 1.0))
        lot_sz = max(1e-9, float(meta.get("step_size") or 1.0))
        sz_str = format_step_value(float(quantity) / ct_val, lot_sz, rounding="down")
        if to_float(sz_str, 0.0) <= 0.0:
            raise BrokerError("rejected", f"{inst_id} 换算减仓张数为 0")
        cl_ord_id = str(client_order_id or generate_client_order_id("PQR"))
        res = self._signed_post(
            "/api/v5/trade/order",
            {
                "instId": inst_id,
                "tdMode": "isolated",
                "side": close_side,
                "ordType": "market",
                "sz": sz_str,
                "reduceOnly": True,
                "clOrdId": cl_ord_id,
            },
        )
        return {"symbol": sym, "inst_id": inst_id, "side": close_side.upper(), "contracts": sz_str, "client_order_id": cl_ord_id, "order": res}

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        """通过 OKX V5 close-position 原生逐仓市价全平接口清空指定 SWAP 持仓。"""
        inst_id = to_okx_swap_id(symbol)
        ack = self._signed_post(
            "/api/v5/trade/close-position",
            {"instId": inst_id, "mgnMode": "isolated", "autoCxl": True},
        )
        return {"symbol": from_okx_swap_id(inst_id), "inst_id": inst_id, "closed_orders": ack}
