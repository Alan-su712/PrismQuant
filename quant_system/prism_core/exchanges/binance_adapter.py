"""Binance 综合衍生品统一适配器（USDⓈ-M 817+ 合约含 209 美股永续 / L2 深度 / eapi 期权 / Alpha 池）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.crypto_derivs.binance_omni_client import (
    DEFAULT_BINANCE_ALPHA_URL,
    DEFAULT_BINANCE_EAPI_URL,
    DEFAULT_BINANCE_FAPI_URL,
    BinanceFuturesClient,
    BinanceOptionsAndAlphaClient,
    _norm_fapi_symbol,
)
from quant_system.data.bars import Bar
from quant_system.io_utils import generate_client_order_id
from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance
from quant_system.venues.base import TransportFn, to_float

BINANCE_PROFILE = ExchangeProfile(
    venue_id="binance",
    display_name="Binance",
    display_name_zh="币安",
    domain="crypto",
    perp_api_label="USD-M Perpetual (fapi)",
    supports_perpetuals=True,
    supports_tradfi_perps=True,
    supports_options=True,
    supports_alpha_pool=True,
    supports_funding_arb=True,
    maker_fee_bps=2.0,
    taker_fee_bps=5.0,
    default_min_notional_usd=5.0,
)


class BinanceOmniAdapter:
    """实现 OmniExchangeAdapter 协议的币安综合市场适配器。"""

    profile = BINANCE_PROFILE

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        fapi_url: str = DEFAULT_BINANCE_FAPI_URL,
        eapi_url: str = DEFAULT_BINANCE_EAPI_URL,
        alpha_url: str = DEFAULT_BINANCE_ALPHA_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        options_transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.futures = BinanceFuturesClient(
            api_key=api_key,
            api_secret=api_secret,
            base_url=fapi_url,
            timeout=timeout,
            transport=transport,
            clock=clock,
        )
        self.opt_alpha = BinanceOptionsAndAlphaClient(
            eapi_base_url=eapi_url,
            alpha_url=alpha_url,
            timeout=timeout,
            transport=options_transport or transport,
        )

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> BinanceOmniAdapter:
        from quant_system.secrets_store import get_secret

        key = get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path)
        sec = get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path)
        return cls(api_key=key, api_secret=sec, timeout=timeout, transport=transport)

    def has_credentials(self) -> bool:
        return self.futures.has_credentials()

    def exchange_info(self) -> dict[str, Any]:
        return self.futures.exchange_info()

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return self.futures.premium_index(symbol)

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return self.futures.ticker_24hr(symbol)

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        return self.futures.open_interest_change(symbol, period=period, limit=limit)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        return self.futures.taker_long_short_ratio(symbol, period=period, limit=limit)

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        sym = _norm_fapi_symbol(symbol)
        try:
            book = self.futures._public_request("/fapi/v1/depth", {"symbol": sym, "limit": max(5, min(50, int(depth)))})
            bids = book.get("bids") or []
            asks = book.get("asks") or []
            best_bid = to_float(bids[0][0], 0.0) if bids else 0.0
            best_ask = to_float(asks[0][0], 0.0) if asks else 0.0
            mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
            spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 1e-12 else 0.0
            bid_val = sum(to_float(p, 0.0) * to_float(q, 0.0) for p, q in bids[:10])
            ask_val = sum(to_float(p, 0.0) * to_float(q, 0.0) for p, q in asks[:10])
            tot = bid_val + ask_val
            imb = ((bid_val - ask_val) / tot) if tot > 1e-12 else 0.0
            return OrderBookImbalance(
                symbol=sym,
                best_bid=best_bid,
                best_ask=best_ask,
                spread_bps=round(spread_bps, 2),
                bid_notional_top10=round(bid_val, 2),
                ask_notional_top10=round(ask_val, 2),
                imbalance_ratio=round(imb, 4),
            )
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
        return self.futures.klines(symbol, interval=interval, limit=limit, closed_only=closed_only)

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        return self.opt_alpha.options_iv_summary(underlying)

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        return self.opt_alpha.alpha_hot_tokens(limit=limit)

    def account_summary(self) -> dict[str, Any]:
        return self.futures.account_summary()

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
        """Maker Post-Only (GTX) 限价入场 + 原子服务端 STOP_MARKET 保护（省 60% 手续费）。"""
        new_client_order_id = str(client_order_id or generate_client_order_id("PQBF"))
        return self.futures.place_protected_entry(
            symbol=symbol,
            side=side,
            quantity=quantity,
            leverage=leverage,
            stop_price=stop_price,
            limit_price=limit_price,
            order_type="LIMIT",
            take_profit_price=take_profit_price,
            post_only=True,
            client_order_id=new_client_order_id,
        )

    def reduce_position(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """提交 reduceOnly 市价减仓单（分批止盈同步）。"""
        return self.futures.reduce_position(
            symbol,
            side,
            quantity,
            client_order_id=client_order_id or generate_client_order_id("PQR"),
        )

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        """撤销指定合约挂单并 reduceOnly 市价全平。"""
        return self.futures.flatten_position(symbol)
