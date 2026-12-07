"""PrismMake 双路并发 WebSocket 毫秒级流引擎（Binance bookTicker/aggTrade + Polymarket CLOB Market WS）。

设计原则：
- 严格遵循 Polymarket CLOB Market WebSocket 公开频道规范：
  - URL: wss://ws-subscriptions-clob.polymarket.com/ws/market
  - 订阅: {"assets_ids": [...], "type": "market", "custom_feature_enabled": true}
  - 心跳: 每 10 秒发送纯文本帧 "PING"
  - 解析: book / price_change / best_bid_ask / last_trade_price / tick_size_change
- 同步直连 Binance Combined Stream（bookTicker + aggTrade），维护 250ms 瞬时价格脉冲与主动买卖失衡（OFI），
  用于做市毒流撤单（Cancel-on-Toxicity）与毫秒级现货领航定价。
- 全程线程安全锁隔离、指数退避自动重连；无网络或离线环境下优雅降级，永不阻塞主流程。
"""

from __future__ import annotations

import asyncio
import json
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any

BINANCE_COMBINED_WS_URL = "wss://data-stream.binance.vision/stream"
POLYMARKET_CLOB_WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"
DEFAULT_CRYPTO_SYMBOLS: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT")


@dataclass
class SpotTickState:
    symbol: str
    bid: float = 0.0
    ask: float = 0.0
    mid: float = 0.0
    updated_ms: float = 0.0
    latency_ms: float = 0.0
    pulse_250ms_bps: float = 0.0
    ofi_imbalance: float = 0.0  # [-1, +1]
    _mid_ring: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=64))
    _flow_ring: deque[tuple[float, float]] = field(default_factory=lambda: deque(maxlen=64))

    def on_book_ticker(self, bid: float, ask: float, now_ms: float, event_ms: float | None = None) -> None:
        if bid <= 0.0 or ask <= 0.0:
            return
        self.bid = bid
        self.ask = ask
        self.mid = 0.5 * (bid + ask)
        self.updated_ms = now_ms
        if event_ms and event_ms > 0.0:
            self.latency_ms = max(0.0, min(60_000.0, now_ms - event_ms))
        self._mid_ring.append((now_ms, self.mid))
        # 计算 250ms~1000ms 瞬时价格脉冲（严格仅用历史点，零未来函数）
        cutoff = now_ms - 1000.0
        ref_mid = self.mid
        for ts, px in self._mid_ring:
            if ts >= cutoff:
                ref_mid = px
                if now_ms - ts >= 200.0:
                    break
        if ref_mid > 0.0:
            self.pulse_250ms_bps = ((self.mid - ref_mid) / ref_mid) * 10_000.0

    def on_agg_trade(self, price: float, qty: float, is_buyer_maker: bool, now_ms: float) -> None:
        if price <= 0.0 or qty <= 0.0:
            return
        signed_usd = (-1.0 if is_buyer_maker else 1.0) * price * qty
        self._flow_ring.append((now_ms, signed_usd))
        cutoff = now_ms - 5000.0
        buy_v = 0.0
        sell_v = 0.0
        for ts, sv in self._flow_ring:
            if ts >= cutoff:
                if sv >= 0.0:
                    buy_v += sv
                else:
                    sell_v += -sv
        tot = buy_v + sell_v
        self.ofi_imbalance = ((buy_v - sell_v) / tot) if tot > 1e-6 else 0.0

    def snapshot(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "bid": round(self.bid, 6),
            "ask": round(self.ask, 6),
            "mid": round(self.mid, 6),
            "latency_ms": round(self.latency_ms, 1),
            "pulse_250ms_bps": round(self.pulse_250ms_bps, 2),
            "ofi_imbalance": round(self.ofi_imbalance, 3),
            "updated_ms": round(self.updated_ms, 1),
        }


@dataclass
class ClobTokenBookState:
    asset_id: str
    bids: dict[float, float] = field(default_factory=dict)
    asks: dict[float, float] = field(default_factory=dict)
    best_bid: float = 0.0
    best_ask: float = 0.0
    best_bid_size: float = 0.0
    best_ask_size: float = 0.0
    tick_size: float = 0.01
    last_trade_price: float = 0.0
    fee_rate_bps: float = 0.0
    updated_ms: float = 0.0

    def _recompute_top(self) -> None:
        if self.bids:
            bb = max(self.bids.keys())
            self.best_bid = bb
            self.best_bid_size = self.bids[bb]
        else:
            self.best_bid = 0.0
            self.best_bid_size = 0.0
        if self.asks:
            ba = min(self.asks.keys())
            self.best_ask = ba
            self.best_ask_size = self.asks[ba]
        else:
            self.best_ask = 0.0
            self.best_ask_size = 0.0

    def apply_book_snapshot(self, bids_raw: list[dict[str, Any]], asks_raw: list[dict[str, Any]], now_ms: float) -> None:
        self.bids.clear()
        self.asks.clear()
        for lv in bids_raw or []:
            px = _safe_f(lv.get("price"))
            sz = _safe_f(lv.get("size"))
            if 0.0 < px < 1.0 and sz > 0.0:
                self.bids[px] = sz
        for lv in asks_raw or []:
            px = _safe_f(lv.get("price"))
            sz = _safe_f(lv.get("size"))
            if 0.0 < px < 1.0 and sz > 0.0:
                self.asks[px] = sz
        self._recompute_top()
        self.updated_ms = now_ms

    def apply_price_change(self, change: dict[str, Any], now_ms: float) -> None:
        px = _safe_f(change.get("price"))
        sz = _safe_f(change.get("size"))
        side = str(change.get("side") or "").upper()
        if 0.0 < px < 1.0:
            book = self.bids if side in {"BUY", "BID"} else self.asks
            if sz <= 0.0:
                book.pop(px, None)
            else:
                book[px] = sz
        self._recompute_top()
        bb_hint = _safe_f(change.get("best_bid"))
        ba_hint = _safe_f(change.get("best_ask"))
        if 0.0 < bb_hint < 1.0 and self.best_bid <= 0.0:
            self.best_bid = bb_hint
        if 0.0 < ba_hint < 1.0 and self.best_ask <= 0.0:
            self.best_ask = ba_hint
        self.updated_ms = now_ms

    def snapshot(self) -> dict[str, Any]:
        mid = 0.5 * (self.best_bid + self.best_ask) if (self.best_bid > 0.0 and self.best_ask > 0.0) else (self.best_bid or self.best_ask)
        spread = (self.best_ask - self.best_bid) if (self.best_bid > 0.0 and self.best_ask > 0.0) else 0.0
        return {
            "asset_id": self.asset_id,
            "best_bid": round(self.best_bid, 4),
            "best_ask": round(self.best_ask, 4),
            "mid": round(mid, 4),
            "spread": round(max(0.0, spread), 4),
            "best_bid_usd": round(self.best_bid * self.best_bid_size, 2),
            "best_ask_usd": round(self.best_ask * self.best_ask_size, 2),
            "tick_size": self.tick_size,
            "fee_rate_bps": self.fee_rate_bps,
            "updated_ms": round(self.updated_ms, 1),
        }


def _safe_f(val: Any, default: float = 0.0) -> float:
    try:
        out = float(val)
        return out if math.isfinite(out) else default
    except (TypeError, ValueError):
        return default


def parse_polymarket_ws_message(
    raw_msg: str | dict[str, Any] | list[Any],
    books: dict[str, ClobTokenBookState],
    *,
    now_ms: float | None = None,
) -> int:
    """无副作用解析 Polymarket CLOB Market WebSocket 消息并原地更新本地 L2 订单簿状态，返回更新事件数。"""
    ts = now_ms if now_ms is not None else (time.time() * 1000.0)
    if isinstance(raw_msg, str):
        s = raw_msg.strip()
        if not s or s.upper() == "PONG":
            return 0
        try:
            payload = json.loads(s)
        except json.JSONDecodeError:
            return 0
    else:
        payload = raw_msg

    events = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])
    applied = 0
    for ev in events:
        if not isinstance(ev, dict):
            continue
        etype = str(ev.get("event_type") or ev.get("type") or "").lower()
        aid = str(ev.get("asset_id") or "").strip()

        if etype == "book" and aid:
            st = books.setdefault(aid, ClobTokenBookState(asset_id=aid))
            st.apply_book_snapshot(ev.get("bids") or [], ev.get("asks") or [], ts)
            applied += 1
        elif etype == "price_change":
            changes = ev.get("price_changes") or ev.get("changes") or []
            for ch in changes:
                if not isinstance(ch, dict):
                    continue
                c_aid = str(ch.get("asset_id") or aid).strip()
                if not c_aid:
                    continue
                st = books.setdefault(c_aid, ClobTokenBookState(asset_id=c_aid))
                st.apply_price_change(ch, ts)
                applied += 1
        elif etype == "best_bid_ask" and aid:
            st = books.setdefault(aid, ClobTokenBookState(asset_id=aid))
            bb = _safe_f(ev.get("best_bid"))
            ba = _safe_f(ev.get("best_ask"))
            if 0.0 < bb < 1.0:
                st.best_bid = bb
            if 0.0 < ba < 1.0:
                st.best_ask = ba
            st.updated_ms = ts
            applied += 1
        elif etype == "tick_size_change" and aid:
            st = books.setdefault(aid, ClobTokenBookState(asset_id=aid))
            new_tick = _safe_f(ev.get("new_tick_size") or ev.get("tick_size"), 0.01)
            if 0.0001 <= new_tick <= 0.1:
                st.tick_size = new_tick
            st.updated_ms = ts
            applied += 1
        elif etype == "last_trade_price" and aid:
            st = books.setdefault(aid, ClobTokenBookState(asset_id=aid))
            ltp = _safe_f(ev.get("price"))
            if 0.0 < ltp < 1.0:
                st.last_trade_price = ltp
            fee_bps = _safe_f(ev.get("fee_rate_bps"), -1.0)
            if fee_bps >= 0.0:
                st.fee_rate_bps = fee_bps
            st.updated_ms = ts
            applied += 1
    return applied


class DualWebSocketFeed:
    """Binance + Polymarket CLOB 双路后台守护 WebSocket 引擎（线程安全快照读取）。"""

    def __init__(self, symbols: tuple[str, ...] = DEFAULT_CRYPTO_SYMBOLS) -> None:
        self.symbols = tuple(str(s).upper() for s in symbols)
        self._lock = threading.Lock()
        self._spots: dict[str, SpotTickState] = {s: SpotTickState(symbol=s) for s in self.symbols}
        self._books: dict[str, ClobTokenBookState] = {}
        self._asset_ids: set[str] = set()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._binance_connected = False
        self._clob_connected = False
        self._binance_msg_count = 0
        self._clob_msg_count = 0
        self._last_error = ""

    def update_clob_assets(self, asset_ids: list[str]) -> None:
        clean = {str(a).strip() for a in (asset_ids or []) if str(a).strip()}
        with self._lock:
            self._asset_ids = clean

    def start(self) -> bool:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return True
            self._stop_evt.clear()
            self._thread = threading.Thread(target=self._run_loop, name="prism-dual-ws", daemon=True)
            self._thread.start()
            return True

    def stop(self) -> None:
        self._stop_evt.set()

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            now_ms = time.time() * 1000.0
            spots = {k: v.snapshot() for k, v in self._spots.items()}
            books = {k: v.snapshot() for k, v in self._books.items()}
            spot_lats = [v.latency_ms for v in self._spots.values() if v.updated_ms > 0.0 and v.latency_ms > 0.0]
            clob_ages = [max(0.0, now_ms - v.updated_ms) for v in self._books.values() if v.updated_ms > 0.0]
            return {
                "running": bool(self._thread is not None and self._thread.is_alive()),
                "binance_connected": self._binance_connected,
                "clob_connected": self._clob_connected,
                "binance_msg_count": self._binance_msg_count,
                "clob_msg_count": self._clob_msg_count,
                "binance_avg_latency_ms": round(sum(spot_lats) / len(spot_lats), 1) if spot_lats else None,
                "clob_min_age_ms": round(min(clob_ages), 1) if clob_ages else None,
                "subscribed_assets": len(self._asset_ids),
                "books_loaded": len(books),
                "last_error": self._last_error,
                "spots": spots,
                "books": books,
            }

    @staticmethod
    def _loop_exception_handler(loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        exc = context.get("exception")
        msg = str(context.get("message") or "")
        # 静默吞掉 websockets 17.4 在 Windows Proactor 握手期遇到 RST 时的已知噪声异常，防止刷爆 dashboard.log
        if isinstance(exc, AttributeError) and "recv_messages" in str(exc):
            return
        if "recv_messages" in msg and "ClientConnection" in msg:
            return
        loop.default_exception_handler(context)

    def _run_loop(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop.set_exception_handler(self._loop_exception_handler)
        try:
            loop.run_until_complete(self._async_main())
        except Exception as err:  # noqa: BLE001
            with self._lock:
                self._last_error = f"{type(err).__name__}: {err}"
        finally:
            try:
                loop.close()
            except Exception:  # noqa: BLE001
                pass

    async def _async_main(self) -> None:
        await asyncio.gather(
            self._binance_worker(),
            self._polymarket_worker(),
            return_exceptions=True,
        )

    async def _binance_worker(self) -> None:
        try:
            import websockets
        except Exception as err:  # noqa: BLE001
            with self._lock:
                self._last_error = f"websockets unavailable: {err}"
            return
        streams = []
        for s in self.symbols:
            sl = s.lower()
            streams.append(f"{sl}@bookTicker")
            streams.append(f"{sl}@aggTrade")
        url = f"{BINANCE_COMBINED_WS_URL}?streams={'/'.join(streams)}"
        backoff = 1.0
        while not self._stop_evt.is_set():
            try:
                async with websockets.connect(url, ping_interval=20, ping_timeout=15, open_timeout=10) as ws:
                    with self._lock:
                        self._binance_connected = True
                    backoff = 1.0
                    while not self._stop_evt.is_set():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
                        except asyncio.TimeoutError:
                            continue
                        now_ms = time.time() * 1000.0
                        msg = json.loads(raw)
                        data = msg.get("data") if isinstance(msg, dict) else None
                        if not isinstance(data, dict):
                            continue
                        sym = str(data.get("s") or "").upper()
                        with self._lock:
                            st = self._spots.get(sym)
                            if st is not None:
                                if "b" in data and "a" in data:
                                    st.on_book_ticker(
                                        _safe_f(data.get("b")),
                                        _safe_f(data.get("a")),
                                        now_ms,
                                        _safe_f(data.get("E") or data.get("T"), 0.0) or None,
                                    )
                                elif data.get("e") == "aggTrade":
                                    st.on_agg_trade(
                                        _safe_f(data.get("p")),
                                        _safe_f(data.get("q")),
                                        bool(data.get("m")),
                                        now_ms,
                                    )
                                self._binance_msg_count += 1
            except Exception as err:  # noqa: BLE001
                with self._lock:
                    self._binance_connected = False
                    self._last_error = f"Binance WS: {type(err).__name__}"
                await asyncio.sleep(min(20.0, backoff))
                backoff = min(20.0, backoff * 1.8)

    async def _polymarket_worker(self) -> None:
        try:
            import websockets
        except Exception:  # noqa: BLE001
            return
        backoff = 1.0
        while not self._stop_evt.is_set():
            with self._lock:
                target_assets = sorted(self._asset_ids)
            if not target_assets:
                await asyncio.sleep(1.5)
                continue
            try:
                async with websockets.connect(
                    POLYMARKET_CLOB_WS_URL,
                    ping_interval=None,
                    open_timeout=10,
                ) as ws:
                    sub_payload = {
                        "assets_ids": target_assets[:80],
                        "type": "market",
                        "custom_feature_enabled": True,
                    }
                    await ws.send(json.dumps(sub_payload))
                    with self._lock:
                        self._clob_connected = True
                    backoff = 1.0
                    last_ping = time.monotonic()
                    last_sub_set = set(target_assets[:80])
                    while not self._stop_evt.is_set():
                        # 每 10s 按 Polymarket CLOB 规范发送文本帧 PING
                        if time.monotonic() - last_ping >= 10.0:
                            await ws.send("PING")
                            last_ping = time.monotonic()
                        # 若活跃 5m/15m 合约轮换，重连订阅新资产集
                        with self._lock:
                            cur_set = set(sorted(self._asset_ids)[:80])
                        if cur_set and cur_set != last_sub_set:
                            break
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                        except asyncio.TimeoutError:
                            continue
                        with self._lock:
                            n_upd = parse_polymarket_ws_message(raw, self._books)
                            if n_upd > 0:
                                self._clob_msg_count += n_upd
            except Exception as err:  # noqa: BLE001
                with self._lock:
                    self._clob_connected = False
                    self._last_error = f"CLOB WS: {type(err).__name__}"
                await asyncio.sleep(min(20.0, backoff))
                backoff = min(20.0, backoff * 1.8)


_GLOBAL_DUAL_WS: DualWebSocketFeed | None = None
_GLOBAL_WS_LOCK = threading.Lock()


def get_global_dual_ws(*, auto_start: bool = False) -> DualWebSocketFeed:
    global _GLOBAL_DUAL_WS
    with _GLOBAL_WS_LOCK:
        if _GLOBAL_DUAL_WS is None:
            _GLOBAL_DUAL_WS = DualWebSocketFeed()
        if auto_start:
            _GLOBAL_DUAL_WS.start()
        return _GLOBAL_DUAL_WS
