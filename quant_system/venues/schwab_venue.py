"""Charles Schwab (嘉信理财) MarketVenue 薄适配器。"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from quant_system.broker import schwab_oauth
from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.schwab_client import SchwabClient
from quant_system.data.bars import Bar
from quant_system.venues.base import (
    VenueCapabilities,
    unpack_order_ref_args,
    unpack_place_limit_args,
)


class SchwabVenue:
    """将既有 SchwabClient 适配为标准 MarketVenue 协议。"""

    venue_id = "schwab"
    market_track = "us_equity"
    supports_native_client_order_id = False
    capabilities = VenueCapabilities(
        venue_id="schwab",
        market_track="us_equity",
        supports_public_quotes_without_key=False,
        supports_fractional_qty=False,
        session_24_7=False,
        spot_only=True,
        qty_decimals=4,
        price_decimals=2,
    )

    def __init__(
        self,
        client: SchwabClient | None = None,
        *,
        client_factory: Callable[[], object] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._has_custom_client = client is not None or client_factory is not None
        self._client = client or SchwabClient(client_factory=client_factory, clock=self._clock)
        self._account_hash: str | None = None

    def _resolve_account_hash(self, account_id: str | None) -> str:
        if account_id:
            self._account_hash = str(account_id).strip()
            return self._account_hash
        if self._account_hash:
            return self._account_hash
        self._account_hash = self._client.single_account_hash()
        return self._account_hash

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        return self._client.quotes(list(symbols))

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]:
        return self._client.daily_bars(symbol, start=start, end=end, days=days)

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        ref_end = end or self._clock()
        ref_start = start or (ref_end - timedelta(hours=6))
        return self._client.minute_bars(symbol, ref_start, ref_end)

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct_hash, cash, positions = self._client.account_snapshot(account_id or self._account_hash)
        self._account_hash = acct_hash
        return acct_hash, cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None, include_terminal: bool = False) -> list[OpenOrder]:
        acct = self._resolve_account_hash(account_id)
        return self._client.open_orders(acct, now=now, include_terminal=include_terminal)

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        session_phase = kwargs.pop("session_phase", None)
        client_order_id = kwargs.pop("client_order_id", None)
        acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kwargs)
        acct = self._resolve_account_hash(acct_id)
        if session_phase:
            return self._client.place_limit(
                acct, symbol, side, qty, limit_price, session_phase=session_phase, client_order_id=client_order_id
            )
        return self._client.place_limit(acct, symbol, side, qty, limit_price, client_order_id=client_order_id)

    def find_recent_matching_order(
        self,
        account_id: str | None = None,
        *,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        since: datetime | None = None,
        now: datetime | None = None,
        exclude_order_ids: set[str] | tuple[str, ...] | list[str] | None = None,
    ) -> dict[str, Any] | None:
        acct = self._resolve_account_hash(account_id)
        return self._client.find_recent_matching_order(
            acct,
            symbol=symbol,
            side=side,
            qty=qty,
            limit_price=limit_price,
            since=since,
            now=now,
            exclude_order_ids=exclude_order_ids,
        )

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        acct_id, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        acct = self._resolve_account_hash(acct_id)
        self._client.cancel(acct, order_id)

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        acct_id, order_id, _sym = unpack_order_ref_args(*args, **kwargs)
        acct = self._resolve_account_hash(acct_id)
        return self._client.get_order_status(acct, order_id)

    def test_connection(self) -> dict[str, Any]:
        if not self._has_custom_client and not schwab_oauth.ready():
            return {
                "ok": False,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": False,
                "auth_configured": schwab_oauth.has_app_credentials(),
                "auth_ok": False,
                "latency_ms": 0.0,
                "message": "嘉信 OAuth 尚未完成授权，请先配置 App Key 并完成登录",
            }
        was_warm = self._has_custom_client or schwab_oauth.is_client_warm()
        t0 = time.perf_counter()
        try:
            q = self.quotes(["SPY"])
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            ok = "SPY" in q and q["SPY"].mid > 0
            if ok and not was_warm:
                # 首次冷建连后顺带测一次热长连接 RTT，真实展示稳态执行延迟
                t_warm = time.perf_counter()
                q2 = self.quotes(["SPY"])
                if "SPY" in q2 and q2["SPY"].mid > 0:
                    warm_ms = round((time.perf_counter() - t_warm) * 1000.0, 2)
                    return {
                        "ok": True,
                        "venue": self.venue_id,
                        "market_track": self.market_track,
                        "public_quotes_ok": True,
                        "auth_configured": True,
                        "auth_ok": True,
                        "latency_ms": warm_ms,
                        "total_latency_ms": round((time.perf_counter() - t0) * 1000.0, 2),
                        "message": f"嘉信行情与授权正常 · 长连接热延迟 {warm_ms:.0f}ms（首次预热 {latency_ms:.0f}ms）",
                    }
            return {
                "ok": ok,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": ok,
                "auth_configured": True,
                "auth_ok": ok,
                "latency_ms": latency_ms,
                "message": (
                    f"嘉信行情与授权正常 · 长连接热延迟 {latency_ms:.0f}ms"
                    if ok
                    else "嘉信返回空的 SPY 报价"
                ),
            }
        except BrokerError as err:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": False,
                "auth_configured": True,
                "auth_ok": False,
                "latency_ms": latency_ms,
                "message": f"嘉信连通失败：{err}",
            }
