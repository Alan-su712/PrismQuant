"""Hyperliquid DEX 链上永续衍生品统一适配器（实现 OmniExchangeAdapter，零封锁全量行情/K线/L2/OI）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance
from quant_system.venues.base import TransportFn, from_venue_symbol, to_float, to_venue_symbol
from quant_system.venues.hyperliquid_client import DEFAULT_HYPERLIQUID_BASE_URL, HyperliquidClient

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
    "1m": ("1m", 60_000),
    "5m": ("5m", 300_000),
    "15m": ("15m", 900_000),
    "30m": ("30m", 1_800_000),
    "1h": ("1h", 3_600_000),
    "4h": ("4h", 14_400_000),
    "1d": ("1d", 86_400_000),
    "1w": ("1w", 604_800_000),
    "1mo": ("1M", 2_592_000_000),
}


class HyperliquidOmniAdapter:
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
            wallet_address=wallet_address,
            private_key=private_key,
            base_url=base_url,
            timeout=timeout,
            transport=transport,
            clock=self._clock,
        )

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> HyperliquidOmniAdapter:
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
        by_type: dict[str, list[str]] = {"COIN": []}
        for row in universe:
            coin = str(row.get("name") or "").strip().upper()
            if not coin:
                continue
            sym = from_venue_symbol(coin, "hyperliquid")
            sz_dec = int(to_float(row.get("szDecimals"), 3))
            symbols_meta[sym] = {
                "symbol": sym,
                "coin": coin,
                "underlying_type": "COIN",
                "contract_type": "PERPETUAL",
                "base_asset": coin,
                "quote_asset": "USDC",
                "tick_size": 0.01,
                "step_size": max(1e-8, 10.0 ** (-max(0, sz_dec))),
                "min_notional": 10.0,
                "max_leverage": int(to_float(row.get("maxLeverage"), 20)),
                "maint_margin_pct": 0.5,
            }
            by_type["COIN"].append(sym)
        return {
            "total_active": len(symbols_meta),
            "counts_by_type": {"COIN": len(by_type["COIN"])},
            "by_type": by_type,
            "symbols": symbols_meta,
        }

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
            # Hyperliquid funding 为 1 小时费率
            fr_1h = to_float(ctx.get("funding"), 0.0)
            fr_8h_equiv = fr_1h * 8.0
            basis_bps = ((mark - oracle) / oracle * 10000.0) if oracle > 1e-12 else 0.0
            out[sym] = {
                "symbol": sym,
                "mark_price": mark,
                "index_price": oracle,
                "basis_bps": round(basis_bps, 2),
                "last_funding_rate": fr_8h_equiv,
                "last_funding_pct": round(fr_8h_equiv * 100.0, 4),
                "annualized_funding_pct": round(fr_1h * 24.0 * 365.0 * 100.0, 2),
                "next_funding_ms": 0,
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
            chg = ((last - prev) / prev * 100.0) if prev > 1e-12 else 0.0
            out[sym] = {
                "symbol": sym,
                "last_price": last,
                "price_change_pct": round(chg, 2),
                "quote_volume_usd": to_float(ctx.get("dayNtlVlm"), 0.0),
                "high_price": max(last, prev),
                "low_price": min(last, prev),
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
                    return {
                        "symbol": sym,
                        "open_interest": round(oi, 4),
                        "open_interest_usd": round(oi * px, 2),
                        "oi_change_pct": 0.0,
                        "period": period,
                    }
        except Exception:  # noqa: BLE001
            pass
        return {"symbol": sym, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        del limit
        sym = from_venue_symbol(symbol, "hyperliquid")
        try:
            imb = self.orderbook_imbalance(sym)
            ratio = (imb.bid_notional_top10 / imb.ask_notional_top10) if imb.ask_notional_top10 > 1e-9 else 1.0
            return {
                "symbol": sym,
                "latest_ratio": round(ratio, 4),
                "window_ratio": round(ratio, 4),
                "buy_vol": imb.bid_notional_top10,
                "sell_vol": imb.ask_notional_top10,
                "period": period,
            }
        except Exception:  # noqa: BLE001
            return {"symbol": sym, "latest_ratio": 1.0, "window_ratio": 1.0, "buy_vol": 0.0, "sell_vol": 0.0, "period": period}

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        del depth
        sym = from_venue_symbol(symbol, "hyperliquid")
        try:
            book = self._client.info_post({"type": "l2Book", "coin": to_venue_symbol(sym, "hyperliquid")}) or {}
            levels = book.get("levels") if isinstance(book, dict) else []
            bids = levels[0] if isinstance(levels, list) and len(levels) >= 2 else []
            asks = levels[1] if isinstance(levels, list) and len(levels) >= 2 else []
            best_bid = to_float(bids[0].get("px"), 0.0) if bids and isinstance(bids[0], dict) else 0.0
            best_ask = to_float(asks[0].get("px"), 0.0) if asks and isinstance(asks[0], dict) else 0.0
            mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
            spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 1e-12 else 0.0
            bid_val = sum(to_float(x.get("px"), 0.0) * to_float(x.get("sz"), 0.0) for x in bids[:10] if isinstance(x, dict))
            ask_val = sum(to_float(x.get("px"), 0.0) * to_float(x.get("sz"), 0.0) for x in asks[:10] if isinstance(x, dict))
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
        sym = from_venue_symbol(symbol, "hyperliquid")
        hl_iv, iv_ms = _HL_INTERVALS.get(str(interval).lower(), ("1h", 3_600_000))
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        start_ms = now_ms - max(10, min(1000, int(limit))) * iv_ms
        bars = self._client.candle_snapshot(sym, hl_iv, start_ms=start_ms, end_ms=now_ms)
        if closed_only:
            bars = [b for b in bars if (int(b.timestamp.timestamp() * 1000) + iv_ms) <= now_ms]
        return bars[-int(limit) :]

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        del underlying
        return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        del limit
        return []

    def account_summary(self) -> dict[str, Any]:
        if not self._client.has_wallet_address():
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
                "message": "填入 0x 钱包地址即可免私钥只读审计 Hyperliquid 链上持仓与保证金",
            }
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
                    "side": "LONG" if szi > 0 else "SHORT",
                    "qty": abs(szi),
                    "entry_price": to_float(p.get("entryPx"), 0.0),
                    "mark_price": abs(to_float(p.get("positionValue"), 0.0) / szi) if abs(szi) > 1e-12 else 0.0,
                    "unrealized_pnl_usd": round(unr, 4),
                    "leverage": int(to_float(lev_obj.get("value"), 1)),
                })
            return {
                "status": "ok",
                "configured": True,
                "wallet_balance_usd": round(equity - unr_total, 2),
                "unrealized_pnl_usd": round(unr_total, 2),
                "margin_balance_usd": round(equity, 2),
                "available_balance_usd": round(withdrawable, 2),
                "maint_margin_usd": round(margin_used, 2),
                "margin_ratio_pct": round((margin_used / equity * 100.0) if equity > 1e-9 else 0.0, 2),
                "open_orders_count": len(self._client.open_orders()),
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
        del symbol, side, quantity, leverage, limit_price, stop_price, take_profit_price
        raise BrokerError("rejected", "Hyperliquid 链上实盘下单需 EIP-712 Agent Wallet 签名支持（当前支持免密钥 7x24 模拟盘与链上只读审计）")

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        del symbol
        raise BrokerError("rejected", "Hyperliquid 链上平仓需 EIP-712 Agent Wallet 签名支持")
