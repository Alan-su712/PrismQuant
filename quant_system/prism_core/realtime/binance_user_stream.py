"""Binance USDⓈ-M Futures 私有 User-Data WebSocket 客户端。

职责（只读事件流，不下单、不改本地账本）：
- listenKey 生命周期：创建（POST）、保活（PUT，默认 1500s）、关闭（DELETE）；
- 连接 ``wss://fstream.binance.com/ws/<listenKey>`` 并解析 ``ORDER_TRADE_UPDATE`` /
  ``ACCOUNT_UPDATE``（复用 :mod:`quant_system.prism_core.realtime.ws_private_exec` 的解析器）；
- 以快照形式缓存交易所侧仓位/挂单，供周期对账器优先采用（事件新鲜时比 REST 轮询更及时）；
- 断线指数退避重连（复用 ws_stream 的 RFC 6455 帧编解码与 TLS 建连，含代理穿透）。

设计约束：默认关闭，由调用方显式创建；任何异常只记录日志并重连，不向外抛出。
"""

from __future__ import annotations

import json
import logging
import socket
import threading
import time
import urllib.parse
import urllib.request
from typing import Any, Callable

from quant_system.prism_core.realtime.ws_private_exec import parse_private_ws_event
from quant_system.prism_core.realtime.ws_stream import (
    _parse_ws_server_frame_ex,
    build_ws_client_frame,
    compute_reconnect_backoff,
    open_tls_socket,
)
from quant_system.venues.base import _resolve_live_proxies

logger = logging.getLogger(__name__)

DEFAULT_FAPI_BASE_URL = "https://fapi.binance.com"
DEFAULT_WS_HOST = "fstream.binance.com"
DEFAULT_WS_PORT = 443
LISTEN_KEY_PATH = "/fapi/v1/listenKey"
DEFAULT_KEEPALIVE_SECONDS = 1500.0
DEFAULT_RECV_TIMEOUT_S = 1.0
DEFAULT_MAX_BACKOFF_S = 30.0
MAX_BUFFER_BYTES = 4 * 1024 * 1024

RestCall = Callable[[str, str], dict[str, Any]]
ConnectFn = Callable[[str, int, float], Any]
EventCallback = Callable[[list[Any]], None]


def _default_rest_call(*, api_key: str, base_url: str, timeout: float) -> RestCall:
    """构造 listenKey REST 调用（仅 X-MBX-APIKEY 头，无需 HMAC 签名；走系统/自定义代理）。"""

    def _call(method: str, path: str) -> dict[str, Any]:
        url = f"{base_url.rstrip('/')}{path}"
        proxies = _resolve_live_proxies(url)
        handlers: list[Any] = []
        if proxies:
            handlers.append(urllib.request.ProxyHandler(proxies))
        opener = urllib.request.build_opener(*handlers)
        req = urllib.request.Request(
            url,
            method=method,
            headers={"X-MBX-APIKEY": api_key, "User-Agent": "PrismQuant/0.10"},
        )  # noqa: S310 - 固定官方域名
        with opener.open(req, timeout=max(1.0, float(timeout))) as resp:  # noqa: S310
            raw = resp.read() or b"{}"
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ConnectionError(f"Binance listenKey 响应不是 JSON: {exc}") from exc
        return payload if isinstance(payload, dict) else {}

    return _call


class BinanceUserDataStream:
    """Binance 合约私有 User-Data WS（只读缓存；线程安全快照）。"""

    def __init__(
        self,
        *,
        api_key: str,
        api_secret: str = "",
        base_url: str = DEFAULT_FAPI_BASE_URL,
        ws_host: str = DEFAULT_WS_HOST,
        ws_port: int = DEFAULT_WS_PORT,
        on_event: EventCallback | None = None,
        rest_call: RestCall | None = None,
        connect_fn: ConnectFn | None = None,
        keepalive_seconds: float = DEFAULT_KEEPALIVE_SECONDS,
        recv_timeout_s: float = DEFAULT_RECV_TIMEOUT_S,
        rest_timeout_s: float = 10.0,
    ) -> None:
        self._api_key = str(api_key or "").strip()
        if not self._api_key:
            raise ValueError("Binance 私有 WS 需要 API Key（仅交易权限，切勿开启提币）")
        self._api_secret = str(api_secret or "").strip()
        self._base_url = str(base_url or DEFAULT_FAPI_BASE_URL).strip().rstrip("/")
        self._ws_host = str(ws_host or DEFAULT_WS_HOST).strip()
        self._ws_port = int(ws_port or DEFAULT_WS_PORT)
        self._on_event = on_event
        self._rest = rest_call or _default_rest_call(api_key=self._api_key, base_url=self._base_url, timeout=rest_timeout_s)
        self._connect: ConnectFn = connect_fn or (
            lambda host, port, timeout: open_tls_socket(host, port, timeout=timeout)
        )
        self._keepalive_s = max(60.0, float(keepalive_seconds))
        self._recv_timeout_s = max(0.05, float(recv_timeout_s))

        self._lock = threading.RLock()
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None
        self._sock: Any = None
        self._listen_key = ""
        self._positions: dict[str, dict[str, Any]] = {}
        self._orders: dict[str, dict[str, Any]] = {}
        self._last_event_ts_ms = 0
        self._started_at = 0.0
        self.stats: dict[str, Any] = {
            "connects": 0,
            "reconnects": 0,
            "events": 0,
            "errors": 0,
            "last_error": "",
        }

    # ------------------------------------------------------------------ REST
    def create_listen_key(self) -> str:
        payload = self._rest("POST", LISTEN_KEY_PATH)
        key = str(payload.get("listenKey") or "").strip()
        if not key:
            raise ConnectionError("Binance listenKey 创建失败：响应缺少 listenKey")
        return key

    def keepalive_listen_key(self) -> None:
        self._rest("PUT", LISTEN_KEY_PATH)

    def close_listen_key(self) -> None:
        try:
            self._rest("DELETE", LISTEN_KEY_PATH)
        except Exception as exc:  # noqa: BLE001 - 关闭失败不影响本地停止
            logger.debug("Binance listenKey 关闭失败: %s", exc)

    # ------------------------------------------------------------- snapshots
    def positions_snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {sym: dict(rec) for sym, rec in self._positions.items()}

    def orders_snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            return {oid: dict(rec) for oid, rec in self._orders.items()}

    def last_event_ts_ms(self) -> int:
        with self._lock:
            return int(self._last_event_ts_ms)

    def is_fresh(self, max_age_s: float = 60.0) -> bool:
        ts = self.last_event_ts_ms()
        if ts <= 0:
            return False
        age_ms = time.time() * 1000.0 - ts
        return 0 <= age_ms <= max(0.0, float(max_age_s)) * 1000.0

    def apply_events(self, events: list[Any]) -> None:
        """把解析后的成交/持仓事件并入快照（纯内存，不落盘、不下单）。"""
        if not events:
            return
        with self._lock:
            for ev in events:
                ev_ts = int(getattr(ev, "event_ts_ms", 0) or 0)
                if ev_ts > self._last_event_ts_ms:
                    self._last_event_ts_ms = ev_ts
                kind = type(ev).__name__
                if kind == "OrderFillEvent":
                    oid = str(getattr(ev, "order_id", "") or "") or f"{getattr(ev, 'symbol', '')}:{ev_ts}"
                    self._orders[oid] = {
                        "order_id": str(getattr(ev, "order_id", "") or ""),
                        "client_order_id": str(getattr(ev, "client_order_id", "") or ""),
                        "symbol": str(getattr(ev, "symbol", "") or ""),
                        "side": str(getattr(ev, "side", "") or ""),
                        "status": str(getattr(ev, "status", "") or ""),
                        "filled_qty": float(getattr(ev, "filled_qty", 0.0) or 0.0),
                        "avg_price": float(getattr(ev, "avg_price", 0.0) or 0.0),
                        "is_maker": bool(getattr(ev, "is_maker", False)),
                        "updated_ts_ms": ev_ts,
                    }
                elif kind == "PositionSyncEvent":
                    sym = str(getattr(ev, "symbol", "") or "").upper()
                    qty = float(getattr(ev, "quantity", 0.0) or 0.0)
                    side = str(getattr(ev, "side", "") or "").upper()
                    if not sym:
                        continue
                    if side == "FLAT" or qty <= 1e-12:
                        self._positions.pop(sym, None)
                    else:
                        self._positions[sym] = {
                            "side": side,
                            "quantity": qty,
                            "entry_price": float(getattr(ev, "entry_price", 0.0) or 0.0),
                            "unrealized_pnl": float(getattr(ev, "unrealized_pnl", 0.0) or 0.0),
                            "updated_ts_ms": ev_ts,
                        }
        self.stats["events"] = int(self.stats["events"]) + len(events)

    # -------------------------------------------------------------- internal
    def _handle_payload(self, payload: bytes) -> None:
        try:
            msg = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self.stats["errors"] = int(self.stats["errors"]) + 1
            self.stats["last_error"] = "invalid_json"
            return
        if not isinstance(msg, dict):
            return
        try:
            events = parse_private_ws_event("binance", msg)
        except Exception as exc:  # noqa: BLE001 - 解析异常不应断流
            self.stats["errors"] = int(self.stats["errors"]) + 1
            self.stats["last_error"] = f"parse:{exc}"
            return
        if events:
            self.apply_events(events)
            if self._on_event is not None:
                try:
                    self._on_event(events)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("私有 WS 事件回调异常: %s", exc)

    def _handshake(self, sock: Any, path: str) -> None:
        key = __import__("base64").b64encode(__import__("os").urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {self._ws_host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        sock.sendall(req.encode("ascii"))
        head = b""
        while b"\r\n\r\n" not in head and len(head) < 16_384:
            chunk = sock.recv(1024)
            if not chunk:
                raise ConnectionError("私有 WS 握手 EOF")
            head += chunk
        first = head.split(b"\r\n", 1)[0].decode("latin-1", errors="replace")
        if " 101 " not in first:
            raise ConnectionError(f"私有 WS 握手失败: {first}")

    def _run(self) -> None:
        attempt = 0
        next_keepalive = time.monotonic() + self._keepalive_s
        while not self._stop_ev.is_set():
            sock = None
            try:
                if not self._listen_key:
                    self._listen_key = self.create_listen_key()
                path = f"/ws/{urllib.parse.quote(self._listen_key, safe='')}"
                sock = self._connect(self._ws_host, self._ws_port, 8.0)
                with self._lock:
                    self._sock = sock
                sock.settimeout(self._recv_timeout_s)
                self._handshake(sock, path)
                attempt = 0
                self.stats["connects"] = int(self.stats["connects"]) + 1
                buf = bytearray()
                while not self._stop_ev.is_set():
                    now = time.monotonic()
                    if now >= next_keepalive:
                        try:
                            self.keepalive_listen_key()
                        except Exception as exc:  # noqa: BLE001
                            logger.debug("listenKey 保活失败，稍后重建: %s", exc)
                            self._listen_key = ""
                            raise ConnectionError("listenKey 保活失败") from exc
                        next_keepalive = now + self._keepalive_s
                    try:
                        chunk = sock.recv(4096)
                    except socket.timeout:
                        continue
                    except OSError as exc:
                        raise ConnectionError(f"私有 WS 读失败: {exc}") from exc
                    if not chunk:
                        raise ConnectionError("私有 WS 连接被对端关闭")
                    buf.extend(chunk)
                    if len(buf) > MAX_BUFFER_BYTES:
                        raise ConnectionError("私有 WS 缓冲区超限")
                    while True:
                        frame = _parse_ws_server_frame_ex(buf)
                        if frame is None:
                            break
                        _fin, opcode, payload = frame
                        if opcode == 0x9:  # ping -> pong
                            try:
                                sock.sendall(build_ws_client_frame(payload, opcode=0xA))
                            except OSError:
                                pass
                        elif opcode in (0x8,):
                            raise ConnectionError("私有 WS 收到 Close")
                        elif opcode in (0x1, 0x2):
                            self._handle_payload(payload)
            except Exception as exc:  # noqa: BLE001 - 断线重连
                self.stats["errors"] = int(self.stats["errors"]) + 1
                self.stats["last_error"] = str(exc)[:200]
                attempt += 1
                self.stats["reconnects"] = int(self.stats["reconnects"]) + 1
                logger.debug("Binance 私有 WS 断开（第 %s 次），准备重连: %s", attempt, exc)
                self._stop_ev.wait(compute_reconnect_backoff(attempt, base_s=1.0, max_s=DEFAULT_MAX_BACKOFF_S))
            finally:
                with self._lock:
                    self._sock = None
                if sock is not None:
                    try:
                        sock.close()
                    except OSError:
                        pass

    # ------------------------------------------------------------- lifecycle
    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_ev.clear()
        self._started_at = time.time()
        self._thread = threading.Thread(target=self._run, name="binance-user-data-stream", daemon=True)
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_ev.set()
        with self._lock:
            sock = self._sock
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=max(0.1, float(timeout)))
        self._thread = None
        if self._listen_key:
            self.close_listen_key()
            self._listen_key = ""

    def __enter__(self) -> BinanceUserDataStream:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.stop()


__all__ = ["BinanceUserDataStream", "parse_private_ws_event"]
