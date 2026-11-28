"""零外部依赖纯 Python RFC 6455 TLS WebSocket 实时盘口与主动成交流（Binance / Bybit / OKX）。

提供亚秒级 (100ms-1s) 实时买一/卖一、标记价、点差 bps 与近 15 秒主动成交 CVD，
支撑 Alpha-X 快通道每秒级保本/硬止损盯市与清算插针捕捉（零额外第三方依赖）。
"""

from __future__ import annotations

import base64
import collections
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
import time
import urllib.parse
from dataclasses import asdict, dataclass
from typing import Any, Deque, Sequence

_WS_MAGIC = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


@dataclass
class LiveMicroTick:
    """单标的实时微结构内存快照（由 WebSocket 逐笔事件驱动刷新）。"""

    symbol: str
    venue_id: str
    bid: float = 0.0
    ask: float = 0.0
    mid: float = 0.0
    mark_price: float = 0.0
    spread_bps: float = 0.0
    buy_vol_15s: float = 0.0
    sell_vol_15s: float = 0.0
    cvd_ratio_15s: float = 1.0
    trades_15s: int = 0
    last_update_ms: int = 0
    latency_ms: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def build_ws_client_frame(payload: bytes | str, *, opcode: int = 0x1) -> bytes:
    """按 RFC 6455 构造客户端加掩码 WebSocket 帧（文本=0x1，Ping=0x9，Pong=0xA，Close=0x8）。"""
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    n = len(raw)
    mask_key = os.urandom(4)
    header = bytearray()
    header.append(0x80 | (opcode & 0x0F))
    if n < 126:
        header.append(0x80 | n)
    elif n < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack("!Q", n))
    header.extend(mask_key)
    masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(raw))
    return bytes(header) + masked


def parse_ws_server_frame(buf: bytearray) -> tuple[int, bytes] | None:
    """从字节缓冲区增量解析一帧 RFC 6455 服务端帧；数据不足时返回 None。"""
    if len(buf) < 2:
        return None
    b0, b1 = buf[0], buf[1]
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    length = b1 & 0x7F
    idx = 2
    if length == 126:
        if len(buf) < 4:
            return None
        length = struct.unpack("!H", buf[2:4])[0]
        idx = 4
    elif length == 127:
        if len(buf) < 10:
            return None
        length = struct.unpack("!Q", buf[2:10])[0]
        idx = 10
    mask_key = b""
    if masked:
        if len(buf) < idx + 4:
            return None
        mask_key = bytes(buf[idx : idx + 4])
        idx += 4
    if len(buf) < idx + length:
        return None
    payload = bytes(buf[idx : idx + length])
    del buf[: idx + length]
    if masked and mask_key:
        payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
    return opcode, payload


def _to_f(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
        return v if v == v else default
    except (TypeError, ValueError):
        return default


def _norm_okx_inst_to_sym(inst_id: str) -> str:
    parts = str(inst_id or "").upper().split("-")
    if len(parts) >= 2:
        return f"{parts[0]}{parts[1]}"
    return str(inst_id or "").upper()


def is_tick_fresh(
    tick: dict[str, Any] | LiveMicroTick | None,
    *,
    max_age_ms: int = 15_000,
    now_ms: int | None = None,
) -> bool:
    """校验实时微结构快照是否在有效新鲜窗口内（默认 <= 15s），防止断流僵尸价污染特征。"""
    if tick is None:
        return False
    ts_now = int(now_ms if now_ms is not None else time.time() * 1000)
    upd = int(tick.last_update_ms if isinstance(tick, LiveMicroTick) else _to_f(tick.get("last_update_ms"), 0))
    mp = float(tick.mark_price if isinstance(tick, LiveMicroTick) else _to_f(tick.get("mark_price"), 0.0))
    if upd <= 0 or mp <= 0.0:
        return False
    age = ts_now - upd
    return -5_000 <= age <= max(1_000, int(max_age_ms))


def _calibrated_latency_ms(
    ts_now: int,
    ev_ms: int,
    clock_state: dict[str, float] | None,
) -> float:
    """剥离本机系统时钟与交易所 NTP 的固定秒级偏差，还原真实毫秒级网络传输延迟。"""
    if ev_ms <= 0:
        return 0.0
    raw_diff = float(ts_now - ev_ms)
    if clock_state is None:
        return round(max(0.0, min(5000.0, raw_diff)), 1)
    if abs(raw_diff) > 600_000.0:
        return round(max(5.0, min(5000.0, float(clock_state.get("rtt_ms", 60.0)) * 0.5)), 1)
    min_diff = clock_state.get("min_diff_ms")
    if min_diff is None or raw_diff < min_diff:
        min_diff = raw_diff
    else:
        min_diff = min_diff * 0.999 + raw_diff * 0.001
    clock_state["min_diff_ms"] = min_diff
    one_way_base = max(5.0, min(500.0, float(clock_state.get("rtt_ms", 60.0)) * 0.5))
    jitter = max(0.0, raw_diff - min_diff)
    return round(min(5000.0, one_way_base + jitter), 1)


def ingest_exchange_message(
    venue_id: str,
    msg: dict[str, Any],
    ticks: dict[str, LiveMicroTick],
    trade_windows: dict[str, Deque[tuple[int, bool, float]]],
    *,
    now_ms: int | None = None,
    clock_state: dict[str, float] | None = None,
) -> str | None:
    """纯函数解析 Binance / Bybit / OKX 逐笔 WebSocket JSON 并更新内存盘口与 15 秒 CVD。"""
    vid = str(venue_id or "binance").lower()
    ts_now = int(now_ms if now_ms is not None else time.time() * 1000)

    def _get_tick(sym: str) -> LiveMicroTick:
        s = str(sym or "").upper()
        if s not in ticks:
            ticks[s] = LiveMicroTick(symbol=s, venue_id=vid)
        return ticks[s]

    def _record_trade(sym: str, is_buy: bool, notional: float, ev_ms: int) -> None:
        s = str(sym or "").upper()
        q = trade_windows.setdefault(s, collections.deque(maxlen=400))
        q.append((ev_ms or ts_now, is_buy, max(0.0, notional)))
        cutoff = ts_now - 15_000
        while q and q[0][0] < cutoff:
            q.popleft()
        buy_v = sum(v for _, b, v in q if b)
        sell_v = sum(v for _, b, v in q if not b)
        t = _get_tick(s)
        t.buy_vol_15s = round(buy_v, 2)
        t.sell_vol_15s = round(sell_v, 2)
        t.trades_15s = len(q)
        t.cvd_ratio_15s = round((buy_v + 1.0) / (sell_v + 1.0), 3) if (buy_v + sell_v) > 0 else 1.0
        t.last_update_ms = ts_now
        if ev_ms > 0:
            t.latency_ms = _calibrated_latency_ms(ts_now, ev_ms, clock_state)

    if vid == "binance":
        data = msg.get("data") if isinstance(msg.get("data"), dict) else msg
        ev = str(data.get("e") or "")
        sym = str(data.get("s") or "").upper()
        if not sym:
            return None
        ev_ms = int(_to_f(data.get("E"), ts_now))
        if ev == "bookTicker" or ("b" in data and "a" in data and not ev):
            bid = _to_f(data.get("b"), 0.0)
            ask = _to_f(data.get("a"), 0.0)
            if bid > 0 and ask > 0:
                t = _get_tick(sym)
                t.bid = bid
                t.ask = ask
                t.mid = round((bid + ask) * 0.5, 6)
                t.spread_bps = round((ask - bid) / t.mid * 10_000.0, 2) if t.mid > 0 else 0.0
                if t.mark_price <= 0:
                    t.mark_price = t.mid
                t.last_update_ms = ts_now
                t.latency_ms = _calibrated_latency_ms(ts_now, ev_ms, clock_state)
                return sym
        elif ev == "markPriceUpdate":
            mp = _to_f(data.get("p"), 0.0)
            if mp > 0:
                t = _get_tick(sym)
                t.mark_price = mp
                if t.mid <= 0:
                    t.mid = mp
                t.last_update_ms = ts_now
                t.latency_ms = _calibrated_latency_ms(ts_now, ev_ms, clock_state)
                return sym
        elif ev == "aggTrade":
            px = _to_f(data.get("p"), 0.0)
            qty = _to_f(data.get("q"), 0.0)
            is_buyer_maker = bool(data.get("m"))
            if px > 0 and qty > 0:
                _record_trade(sym, not is_buyer_maker, px * qty, ev_ms)
                return sym
        return None

    if vid == "bybit":
        topic = str(msg.get("topic") or "")
        ev_ms = int(_to_f(msg.get("ts"), ts_now))
        data = msg.get("data")
        if topic.startswith("tickers.") and isinstance(data, dict):
            sym = str(data.get("symbol") or topic.split(".")[-1]).upper()
            t = _get_tick(sym)
            bid = _to_f(data.get("bid1Price"), t.bid)
            ask = _to_f(data.get("ask1Price"), t.ask)
            mp = _to_f(data.get("markPrice"), t.mark_price)
            lp = _to_f(data.get("lastPrice"), t.mid)
            if bid > 0:
                t.bid = bid
            if ask > 0:
                t.ask = ask
            if t.bid > 0 and t.ask > 0:
                t.mid = round((t.bid + t.ask) * 0.5, 6)
                t.spread_bps = round((t.ask - t.bid) / t.mid * 10_000.0, 2)
            elif lp > 0:
                t.mid = lp
            if mp > 0:
                t.mark_price = mp
            elif t.mid > 0 and t.mark_price <= 0:
                t.mark_price = t.mid
            t.last_update_ms = ts_now
            t.latency_ms = _calibrated_latency_ms(ts_now, ev_ms, clock_state)
            return sym
        if topic.startswith("publicTrade.") and isinstance(data, list):
            last_sym = None
            for tr in data:
                if not isinstance(tr, dict):
                    continue
                sym = str(tr.get("s") or topic.split(".")[-1]).upper()
                px = _to_f(tr.get("p"), 0.0)
                qty = _to_f(tr.get("v"), 0.0)
                side = str(tr.get("S") or "").lower()
                if px > 0 and qty > 0:
                    _record_trade(sym, side == "buy", px * qty, int(_to_f(tr.get("T"), ev_ms)))
                    last_sym = sym
            return last_sym
        return None

    if vid == "okx":
        arg = msg.get("arg") if isinstance(msg.get("arg"), dict) else {}
        ch = str(arg.get("channel") or "")
        rows = msg.get("data") if isinstance(msg.get("data"), list) else []
        last_sym = None
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = _norm_okx_inst_to_sym(str(row.get("instId") or arg.get("instId") or ""))
            if not sym:
                continue
            ev_ms = int(_to_f(row.get("ts"), ts_now))
            if ch == "mark-price":
                mp = _to_f(row.get("markPx"), 0.0)
                if mp > 0:
                    t = _get_tick(sym)
                    t.mark_price = mp
                    if t.mid <= 0:
                        t.mid = mp
                    t.last_update_ms = ts_now
                    t.latency_ms = _calibrated_latency_ms(ts_now, ev_ms, clock_state)
                    last_sym = sym
            elif ch == "tickers":
                t = _get_tick(sym)
                bid = _to_f(row.get("bidPx"), t.bid)
                ask = _to_f(row.get("askPx"), t.ask)
                lp = _to_f(row.get("last"), t.mid)
                if bid > 0:
                    t.bid = bid
                if ask > 0:
                    t.ask = ask
                if t.bid > 0 and t.ask > 0:
                    t.mid = round((t.bid + t.ask) * 0.5, 6)
                    t.spread_bps = round((t.ask - t.bid) / t.mid * 10_000.0, 2)
                elif lp > 0:
                    t.mid = lp
                if t.mark_price <= 0 and lp > 0:
                    t.mark_price = lp
                t.last_update_ms = ts_now
                t.latency_ms = _calibrated_latency_ms(ts_now, ev_ms, clock_state)
                last_sym = sym
            elif ch == "trades":
                px = _to_f(row.get("px"), 0.0)
                sz = _to_f(row.get("sz"), 0.0)
                side = str(row.get("side") or "").lower()
                if px > 0 and sz > 0:
                    _record_trade(sym, side == "buy", px * sz, ev_ms)
                    last_sym = sym
        return last_sym

    return None


class CryptoRealtimeFeed:
    """单线程常驻零依赖 TLS WebSocket 实时行情流（自动重连、心跳保活、线程安全快照读取）。"""

    def __init__(self, venue_id: str, symbols: Sequence[str]) -> None:
        self.venue_id = str(venue_id or "binance").strip().lower()
        self.symbols = tuple(dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip()))[:12]
        self._lock = threading.Lock()
        self._ticks: dict[str, LiveMicroTick] = {}
        self._trade_windows: dict[str, Deque[tuple[int, bool, float]]] = {}
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._connected = False
        self._messages_count = 0
        self._last_error = ""
        self._connected_at = 0.0
        self._clock_state: dict[str, float] = {"rtt_ms": 60.0}
        self._last_ping_perf: float = 0.0
        self._endpoint_idx = 0

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name=f"prism-ws-{self.venue_id}",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        self._connected = False

    def snapshot(self, symbol: str) -> LiveMicroTick | None:
        with self._lock:
            t = self._ticks.get(str(symbol or "").upper())
            return LiveMicroTick(**asdict(t)) if t is not None else None

    def all_snapshots(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {k: v.to_dict() for k, v in self._ticks.items()}

    def status(self) -> dict[str, Any]:
        with self._lock:
            now_ms = int(time.time() * 1000)
            lats = [t.latency_ms for t in self._ticks.values() if t.last_update_ms > 0 and (now_ms - t.last_update_ms) < 30_000]
            avg_lat = round(sum(lats) / len(lats), 1) if lats else None
            fresh_syms = sum(1 for t in self._ticks.values() if t.last_update_ms > 0 and (now_ms - t.last_update_ms) < 15_000)
            return {
                "venue": self.venue_id,
                "connected": bool(self._connected),
                "symbols_subscribed": list(self.symbols),
                "fresh_symbols": fresh_syms,
                "messages_received": self._messages_count,
                "avg_latency_ms": avg_lat,
                "ping_rtt_ms": round(float(self._clock_state.get("rtt_ms", 0.0)), 1) if self._connected else None,
                "last_error": self._last_error,
            }

    def _endpoint_candidates(self) -> tuple[list[str], list[dict[str, Any]]]:
        if self.venue_id == "binance":
            streams: list[str] = []
            for s in self.symbols:
                sl = s.lower()
                streams.extend([f"{sl}@bookTicker", f"{sl}@markPrice@1s", f"{sl}@aggTrade"])
            q = "/".join(streams)
            return [f"wss://fstream.binance.com/stream?streams={q}"], []
        if self.venue_id == "bybit":
            args: list[str] = []
            for s in self.symbols:
                args.extend([f"tickers.{s}", f"publicTrade.{s}"])
            return [
                "wss://stream.bybit.com/v5/public/linear",
                "wss://stream.bytick.com/v5/public/linear",
            ], [{"op": "subscribe", "args": args}]
        if self.venue_id == "okx":
            args_okx: list[dict[str, str]] = []
            for s in self.symbols:
                inst = f"{s[:-4]}-USDT-SWAP" if s.endswith("USDT") else f"{s}-USDT-SWAP"
                args_okx.append({"channel": "mark-price", "instId": inst})
                args_okx.append({"channel": "tickers", "instId": inst})
                args_okx.append({"channel": "trades", "instId": inst})
            return [
                "wss://ws.okx.com:8443/ws/v5/public",
                "wss://wsmy.okx.com:8443/ws/v5/public",
            ], [{"op": "subscribe", "args": args_okx}]
        raise ValueError(f"Unsupported WS venue: {self.venue_id}")

    def _endpoint_and_sub(self) -> tuple[str, list[dict[str, Any]]]:
        urls, subs = self._endpoint_candidates()
        idx = self._endpoint_idx % len(urls)
        return urls[idx], subs

    def _open_tls_socket(self, host: str, port: int, timeout: float = 8.0) -> ssl.SSLSocket:
        """建立直连或自动穿透 Windows/环境变量 HTTP 代理 (HTTP CONNECT) 的 TLS 套接字。"""
        proxy_url = ""
        try:
            from quant_system.runtime_config import load_runtime_config

            proxy_url = str(load_runtime_config().http_proxy_url or "").strip()
        except Exception:  # noqa: BLE001
            proxy_url = ""
        if not proxy_url:
            import urllib.request

            proxies = urllib.request.getproxies()
            proxy_url = str(proxies.get("https") or proxies.get("http") or "").strip()

        raw_sock: socket.socket
        if proxy_url and proxy_url.lower().startswith(("http://", "https://")):
            pp = urllib.parse.urlparse(proxy_url)
            p_host = pp.hostname or "127.0.0.1"
            p_port = pp.port or 8080
            try:
                raw_sock = socket.create_connection((p_host, p_port), timeout=timeout)
                connect_req = (
                    f"CONNECT {host}:{port} HTTP/1.1\r\n"
                    f"Host: {host}:{port}\r\n"
                    "Proxy-Connection: Keep-Alive\r\n\r\n"
                )
                raw_sock.sendall(connect_req.encode("ascii"))
                p_resp = b""
                while b"\r\n\r\n" not in p_resp and len(p_resp) < 4096:
                    ch = raw_sock.recv(1024)
                    if not ch:
                        raw_sock.close()
                        raise ConnectionError("Proxy CONNECT EOF")
                    p_resp += ch
                first_line = p_resp.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
                if " 200 " not in first_line and not first_line.endswith(" 200"):
                    raw_sock.close()
                    raise ConnectionError(f"Proxy CONNECT rejected: {first_line}")
            except ConnectionRefusedError:
                # 本地代理已关闭时自动回退直连
                raw_sock = socket.create_connection((host, port), timeout=timeout)
        else:
            raw_sock = socket.create_connection((host, port), timeout=timeout)

        ctx = ssl.create_default_context()
        sock = ctx.wrap_socket(raw_sock, server_hostname=host)
        sock.settimeout(3.0)
        return sock

    def _connect_and_stream_once(self) -> None:
        url, sub_msgs = self._endpoint_and_sub()
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port or 443
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        sock = self._open_tls_socket(host, port, timeout=8.0)
        try:
            key = base64.b64encode(os.urandom(16)).decode("ascii")
            req = (
                f"GET {path} HTTP/1.1\r\n"
                f"Host: {host}\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Key: {key}\r\n"
                "Sec-WebSocket-Version: 13\r\n"
                "User-Agent: PrismQuant/0.9.0\r\n\r\n"
            )
            t_hs0 = time.perf_counter()
            sock.sendall(req.encode("ascii"))
            resp = b""
            while b"\r\n\r\n" not in resp and len(resp) < 8192:
                chunk = sock.recv(2048)
                if not chunk:
                    raise ConnectionError("WebSocket handshake EOF")
                resp += chunk
            hs_rtt_ms = max(4.0, min(1000.0, (time.perf_counter() - t_hs0) * 1000.0))
            hdr_end = resp.index(b"\r\n\r\n") + 4
            hdr_text = resp[:hdr_end].decode("latin-1", errors="replace")
            if "101" not in hdr_text.splitlines()[0]:
                raise ConnectionError(f"WebSocket upgrade rejected: {hdr_text.splitlines()[0]}")
            exp_acc = base64.b64encode(hashlib.sha1((key + _WS_MAGIC).encode("ascii")).digest()).decode("ascii")
            if exp_acc not in hdr_text:
                raise ConnectionError("WebSocket Sec-WebSocket-Accept mismatch")

            for sub in sub_msgs:
                sock.sendall(build_ws_client_frame(json.dumps(sub, separators=(",", ":"))))

            with self._lock:
                self._clock_state = {"rtt_ms": hs_rtt_ms}
            self._last_ping_perf = 0.0
            self._connected = True
            self._last_error = ""
            self._connected_at = time.time()
            buf = bytearray(resp[hdr_end:])
            last_ping = time.time()

            while not self._stop_ev.is_set():
                while True:
                    frame = parse_ws_server_frame(buf)
                    if frame is None:
                        break
                    opcode, payload = frame
                    if opcode == 0x8:  # Close
                        return
                    if opcode == 0x9:  # Ping -> Pong
                        sock.sendall(build_ws_client_frame(payload, opcode=0xA))
                        continue
                    if opcode == 0xA:  # Pong
                        if self._last_ping_perf > 0:
                            rtt = max(4.0, min(1000.0, (time.perf_counter() - self._last_ping_perf) * 1000.0))
                            with self._lock:
                                self._clock_state["rtt_ms"] = rtt
                            self._last_ping_perf = 0.0
                        continue
                    if opcode == 0x1:  # Text
                        txt = payload.decode("utf-8", errors="ignore").strip()
                        if txt == "pong":
                            if self._last_ping_perf > 0:
                                rtt = max(4.0, min(1000.0, (time.perf_counter() - self._last_ping_perf) * 1000.0))
                                with self._lock:
                                    self._clock_state["rtt_ms"] = rtt
                                self._last_ping_perf = 0.0
                            continue
                        if txt == "ping":
                            sock.sendall(build_ws_client_frame("pong"))
                            continue
                        try:
                            obj = json.loads(txt)
                        except json.JSONDecodeError:
                            continue
                        if isinstance(obj, dict):
                            if str(obj.get("op") or obj.get("ret_msg") or "").lower() == "pong":
                                if self._last_ping_perf > 0:
                                    rtt = max(4.0, min(1000.0, (time.perf_counter() - self._last_ping_perf) * 1000.0))
                                    with self._lock:
                                        self._clock_state["rtt_ms"] = rtt
                                    self._last_ping_perf = 0.0
                                continue
                            with self._lock:
                                ingest_exchange_message(
                                    self.venue_id,
                                    obj,
                                    self._ticks,
                                    self._trade_windows,
                                    clock_state=self._clock_state,
                                )
                                self._messages_count += 1

                if time.time() - last_ping >= 18.0:
                    last_ping = time.time()
                    self._last_ping_perf = time.perf_counter()
                    if self.venue_id == "bybit":
                        sock.sendall(build_ws_client_frame('{"op":"ping"}'))
                    elif self.venue_id == "okx":
                        sock.sendall(build_ws_client_frame("ping"))
                    else:
                        sock.sendall(build_ws_client_frame(b"", opcode=0x9))

                try:
                    chunk = sock.recv(16384)
                    if not chunk:
                        return
                    buf.extend(chunk)
                except socket.timeout:
                    continue
        finally:
            self._connected = False
            try:
                sock.close()
            except OSError:
                pass

    def _run_loop(self) -> None:
        backoff = 1.5
        while not self._stop_ev.is_set():
            try:
                self._connect_and_stream_once()
                backoff = 1.5
            except Exception as err:  # noqa: BLE001
                self._connected = False
                self._last_error = f"{type(err).__name__}: {err}"
                self._endpoint_idx += 1
            if self._stop_ev.wait(backoff):
                break
            backoff = min(15.0, backoff * 1.6)


_FEED_LOCK = threading.Lock()
_FEEDS: dict[str, CryptoRealtimeFeed] = {}


def get_realtime_feed(venue_id: str, symbols: Sequence[str] | None = None, *, auto_start: bool = True) -> CryptoRealtimeFeed | None:
    """获取并按需启动指定加密交易所的常驻 WebSocket 实时流单例。"""
    vid = str(venue_id or "").strip().lower()
    if vid not in {"binance", "bybit", "okx"}:
        return None
    from quant_system.runtime_config import MICRO_CHALLENGE_UNIVERSE

    syms = tuple(dict.fromkeys(str(s).strip().upper() for s in (symbols or MICRO_CHALLENGE_UNIVERSE) if str(s).strip()))
    with _FEED_LOCK:
        feed = _FEEDS.get(vid)
        if feed is not None and symbols is not None and not set(syms).issubset(set(feed.symbols)):
            merged = tuple(dict.fromkeys([*feed.symbols, *syms]))[:12]
            if set(merged) != set(feed.symbols):
                feed.stop()
                feed = None
                syms = merged
        if feed is None:
            feed = CryptoRealtimeFeed(vid, syms)
            _FEEDS[vid] = feed
        if auto_start:
            feed.start()
        return feed
