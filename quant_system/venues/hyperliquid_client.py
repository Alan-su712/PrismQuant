"""Hyperliquid DEX 链上永续订单簿协议适配器（免密钥/零地域封锁公开行情 + 0x 钱包地址只读审计）。"""

from __future__ import annotations

import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc
from quant_system.venues.base import (
    TransportFn,
    VenueCapabilities,
    decode_transport_result,
    from_venue_symbol,
    make_json_transport,
    ms_to_utc,
    to_float,
    to_venue_symbol,
)

DEFAULT_HYPERLIQUID_BASE_URL = "https://api.hyperliquid.xyz"


class HyperliquidClient:
    """Hyperliquid DEX MarketVenue 适配器（公开 /info 全量直连 + 0x 地址只读查账）。"""

    venue_id = "hyperliquid"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="hyperliquid",
        market_track="crypto_spot",
        supports_public_quotes_without_key=True,
        supports_fractional_qty=True,
        session_24_7=True,
        spot_only=False,
        qty_decimals=5,
        price_decimals=4,
    )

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
        self.wallet_address = str(wallet_address or "").strip()
        self.private_key = str(private_key or "").strip()
        self.base_url = (str(base_url or DEFAULT_HYPERLIQUID_BASE_URL).strip() or DEFAULT_HYPERLIQUID_BASE_URL).rstrip("/")
        self.timeout = max(3.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._transport = transport or make_json_transport(venue_label="Hyperliquid DEX")

    def has_wallet_address(self) -> bool:
        addr = self.wallet_address
        return addr.startswith("0x") and len(addr) == 42

    def has_signing_key(self) -> bool:
        return bool(self.private_key and len(self.private_key.removeprefix("0x")) == 64)

    def info_post(self, payload: dict[str, Any]) -> Any:
        raw = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        res = self._transport(
            "POST",
            f"{self.base_url}/info",
            {"Content-Type": "application/json", "Accept": "application/json"},
            raw,
            self.timeout,
        )
        return decode_transport_result(res, "Hyperliquid DEX")

    def meta_and_asset_ctxs(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        data = self.info_post({"type": "metaAndAssetCtxs"})
        if not isinstance(data, list) or len(data) < 2:
            return [], []
        universe = data[0].get("universe") if isinstance(data[0], dict) else []
        ctxs = data[1] if isinstance(data[1], list) else []
        return [u for u in (universe or []) if isinstance(u, dict)], [c for c in ctxs if isinstance(c, dict)]

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        want_coins = {to_venue_symbol(s, "hyperliquid"): from_venue_symbol(s, "hyperliquid") for s in symbols if str(s or "").strip()}
        if not want_coins:
            return {}
        now = ensure_utc(self._clock())
        universe, ctxs = self.meta_and_asset_ctxs()
        out: dict[str, Quote] = {}
        for meta, ctx in zip(universe, ctxs):
            coin = str(meta.get("name") or "").strip().upper()
            if coin not in want_coins:
                continue
            norm_sym = want_coins[coin]
            mid = to_float(ctx.get("midPx"), to_float(ctx.get("markPx"), 0.0))
            if mid <= 0:
                continue
            impact = ctx.get("impactPxs")
            bid = to_float(impact[0], mid) if isinstance(impact, list) and len(impact) >= 2 else mid
            ask = to_float(impact[1], mid) if isinstance(impact, list) and len(impact) >= 2 else mid
            out[norm_sym] = Quote(symbol=norm_sym, bid=bid or mid, ask=ask or mid, last=mid, timestamp=now)
        return out

    def candle_snapshot(
        self,
        symbol: str,
        interval: str,
        *,
        start_ms: int,
        end_ms: int,
    ) -> list[Bar]:
        norm_sym = from_venue_symbol(symbol, "hyperliquid")
        coin = to_venue_symbol(norm_sym, "hyperliquid")
        rows = self.info_post({
            "type": "candleSnapshot",
            "req": {
                "coin": coin,
                "interval": interval,
                "startTime": int(start_ms),
                "endTime": int(end_ms),
            },
        })
        bars: list[Bar] = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                o = to_float(row.get("o"), 0.0)
                h = to_float(row.get("h"), o)
                lo = to_float(row.get("l"), o)
                c = to_float(row.get("c"), 0.0)
                v = max(0.0, to_float(row.get("v"), 0.0))
                if o <= 0 or c <= 0:
                    continue
                bars.append(Bar(symbol=norm_sym, timestamp=ms_to_utc(row.get("t")), open=o, high=h, low=lo, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def daily_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None, *, days: int = 400) -> list[Bar]:
        end_dt = ensure_utc(end) if end is not None else ensure_utc(self._clock())
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(days=max(10, int(days)))
        return self.candle_snapshot(
            symbol,
            "1d",
            start_ms=int(start_dt.timestamp() * 1000),
            end_ms=int(end_dt.timestamp() * 1000),
        )

    def minute_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None) -> list[Bar]:
        end_dt = ensure_utc(end) if end is not None else ensure_utc(self._clock())
        start_dt = ensure_utc(start) if start is not None else end_dt - timedelta(hours=6)
        return self.candle_snapshot(
            symbol,
            "1m",
            start_ms=int(start_dt.timestamp() * 1000),
            end_ms=int(end_dt.timestamp() * 1000),
        )

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        addr = str(account_id or self.wallet_address or "").strip()
        if not (addr.startswith("0x") and len(addr) == 42):
            raise BrokerError("auth", "Hyperliquid 查询链上账户需要填写合法的 0x 钱包地址（42 位，仅只读查账无需私钥）")
        state = self.info_post({"type": "clearinghouseState", "user": addr})
        if not isinstance(state, dict):
            raise BrokerError("other", "Hyperliquid clearinghouseState 响应异常")
        ms = state.get("marginSummary") or {}
        cash = to_float(state.get("withdrawable"), to_float(ms.get("accountValue"), 0.0))
        positions: dict[str, Position] = {}
        for item in state.get("assetPositions") or []:
            pos = item.get("position") if isinstance(item, dict) else None
            if not isinstance(pos, dict):
                continue
            coin = str(pos.get("coin") or "").strip().upper()
            szi = to_float(pos.get("szi"), 0.0)
            if not coin or abs(szi) <= 1e-12:
                continue
            sym = from_venue_symbol(coin, "hyperliquid")
            entry = to_float(pos.get("entryPx"), 0.0)
            pos_val = to_float(pos.get("positionValue"), 0.0)
            mkt = abs(pos_val / szi) if abs(szi) > 1e-12 and pos_val else entry
            positions[sym] = Position(symbol=sym, quantity=szi, avg_price=entry, market_value=pos_val or (abs(szi) * mkt))
        return addr, cash, positions

    def open_orders(self, account_id: str | None = None, *, now: datetime | None = None) -> list[OpenOrder]:
        addr = str(account_id or self.wallet_address or "").strip()
        if not (addr.startswith("0x") and len(addr) == 42):
            return []
        now_dt = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        rows = self.info_post({"type": "openOrders", "user": addr})
        out: list[OpenOrder] = []
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                side = "BUY" if str(row.get("side") or "").upper() in {"B", "BUY"} else "SELL"
                out.append(
                    OpenOrder(
                        order_id=str(row.get("oid") or ""),
                        symbol=from_venue_symbol(str(row.get("coin") or ""), "hyperliquid"),
                        side=side,
                        quantity=to_float(row.get("sz"), 0.0),
                        filled_quantity=0.0,
                        limit_price=to_float(row.get("limitPx"), 0.0),
                        status="OPEN",
                        created_at=ms_to_utc(row.get("timestamp"), fallback=now_dt),
                    )
                )
        return out

    def place_limit(self, *args: Any, **kwargs: Any) -> str:
        del args, kwargs
        raise BrokerError(
            "rejected",
            "Hyperliquid 链上实盘下单需 EIP-712 Agent Wallet 签名（请先在模拟盘验证，或安装 eth-account 并配置受限 Agent API Key）",
        )

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise BrokerError("rejected", "Hyperliquid 链上撤单需 EIP-712 Agent Wallet 签名")

    def get_order_status(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        del args, kwargs
        return "UNKNOWN", 0.0

    def test_connection(self) -> dict[str, Any]:
        t0 = time.monotonic()
        res: dict[str, Any] = {
            "ok": False,
            "venue": self.venue_id,
            "market_track": self.market_track,
            "public_quotes_ok": False,
            "authenticated": self.has_wallet_address(),
        }
        try:
            q = self.quotes(["BTCUSDT"])
            res["latency_ms"] = round((time.monotonic() - t0) * 1000.0, 1)
            if "BTCUSDT" in q:
                res["public_quotes_ok"] = True
                res["sample_symbol"] = "BTCUSDT"
                res["sample_price"] = round(q["BTCUSDT"].last, 2)
                res["ok"] = True
                res["message"] = f"Hyperliquid DEX 链上行情连通 · BTC ${q['BTCUSDT'].last:,.2f} ({res['latency_ms']}ms)"
            if self.has_wallet_address():
                _, cash, positions = self.account_snapshot()
                res["account_ok"] = True
                res["cash_usd"] = round(cash, 2)
                res["positions_count"] = len(positions)
                res["message"] += f" · 链上可提 ${cash:,.2f} · 持仓 {len(positions)} 个"
        except BrokerError as exc:
            res["error"] = str(exc)
            res["message"] = str(exc)
        return res
