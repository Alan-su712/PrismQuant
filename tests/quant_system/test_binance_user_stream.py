"""Binance 私有 User-Data WS 客户端测试（假 REST + 假 socket，无网络）。"""

from __future__ import annotations

import json
import socket
import struct
import threading
import time
from typing import Any

import pytest

from quant_system.prism_core.realtime.binance_user_stream import BinanceUserDataStream
from quant_system.prism_core.realtime.ws_private_exec import OrderFillEvent, PositionSyncEvent


def _srv_frame(payload: str | bytes, opcode: int = 0x1) -> bytes:
    raw = payload.encode("utf-8") if isinstance(payload, str) else bytes(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    n = len(raw)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack("!H", n))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", n))
    return bytes(header) + raw


HANDSHAKE_OK = b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n\r\n"


class FakeSocket:
    def __init__(self, script: list[bytes]) -> None:
        self._script = list(script)
        self.sent = bytearray()
        self.closed = False
        self.timeout = 1.0

    def settimeout(self, value: float) -> None:
        self.timeout = value

    def sendall(self, data: bytes) -> None:
        self.sent.extend(data)

    def recv(self, n: int) -> bytes:
        if self._script:
            return self._script.pop(0)
        time.sleep(0.01)
        raise socket.timeout("recv timeout")

    def close(self) -> None:
        self.closed = True


def _acct_msg(qty: float = 1.5, side_price: str = "50000") -> dict[str, Any]:
    return {
        "e": "ACCOUNT_UPDATE",
        "E": int(time.time() * 1000),
        "a": {"P": [{"s": "BTCUSDT", "pa": str(qty), "ep": side_price, "up": "10.0"}]},
    }


def _order_msg() -> dict[str, Any]:
    return {
        "e": "ORDER_TRADE_UPDATE",
        "E": int(time.time() * 1000),
        "o": {
            "s": "BTCUSDT",
            "i": 123456,
            "c": "pq-cid-1",
            "S": "BUY",
            "X": "FILLED",
            "z": "0.5",
            "ap": "50001.0",
            "m": False,
        },
    }


def _stream(
    *,
    socket_script: list[bytes],
    rest_calls: list[tuple[str, str]],
    on_event: Any = None,
    connect_factory: Any = None,
) -> tuple[BinanceUserDataStream, FakeSocket]:

    def rest(method: str, path: str) -> dict[str, Any]:
        rest_calls.append((method, path))
        return {"listenKey": "lk-test-123"}

    sock = FakeSocket(socket_script)
    connects: list[tuple[str, int, float]] = []

    def connect(host: str, port: int, timeout: float) -> FakeSocket:
        connects.append((host, port, timeout))
        if connect_factory is not None:
            return connect_factory(host, port, timeout, len(connects))
        return sock

    stream = BinanceUserDataStream(
        api_key="test-key",
        rest_call=rest,
        connect_fn=connect,
        on_event=on_event,
        recv_timeout_s=0.05,
        keepalive_seconds=3600.0,
    )
    return stream, sock


def test_start_creates_listen_key_and_ingests_events() -> None:
    rest_calls: list[tuple[str, str]] = []
    got: list[Any] = []
    event = threading.Event()
    script = [
        HANDSHAKE_OK,
        _srv_frame(json.dumps(_acct_msg())),
        _srv_frame(json.dumps(_order_msg())),
    ]
    stream, sock = _stream(
        socket_script=script,
        rest_calls=rest_calls,
        on_event=lambda events: (got.extend(events), event.set()),
    )
    stream.start()
    assert event.wait(3.0), "私有 WS 事件未送达"

    assert ("POST", "/fapi/v1/listenKey") in rest_calls
    positions = stream.positions_snapshot()
    assert positions["BTCUSDT"]["side"] == "LONG"
    assert positions["BTCUSDT"]["quantity"] == pytest.approx(1.5)
    orders = stream.orders_snapshot()
    assert orders["123456"]["status"] == "FILLED"
    assert orders["123456"]["filled_qty"] == pytest.approx(0.5)
    assert stream.is_fresh(60.0) is True
    assert stream.last_event_ts_ms() > 0
    request = bytes(sock.sent)
    assert b"GET /private/ws/lk-test-123 HTTP/1.1" in request
    assert b"Sec-WebSocket-Key:" in request

    stream.stop(timeout=2.0)
    assert ("DELETE", "/fapi/v1/listenKey") in rest_calls
    assert sock.closed is True


def test_api_key_is_required() -> None:
    with pytest.raises(ValueError):
        BinanceUserDataStream(api_key="")


def test_apply_events_updates_and_removes_positions() -> None:
    rest_calls: list[tuple[str, str]] = []
    stream, _sock = _stream(socket_script=[], rest_calls=rest_calls)
    stream.apply_events(
        [
            PositionSyncEvent(
                venue="binance",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.5,
                entry_price=50000.0,
                unrealized_pnl=10.0,
                event_ts_ms=1_700_000_000_000,
            )
        ]
    )
    assert stream.positions_snapshot()["BTCUSDT"]["quantity"] == pytest.approx(1.5)
    stream.apply_events(
        [
            PositionSyncEvent(
                venue="binance",
                symbol="BTCUSDT",
                side="FLAT",
                quantity=0.0,
                entry_price=0.0,
                unrealized_pnl=0.0,
                event_ts_ms=1_700_000_001_000,
            )
        ]
    )
    assert stream.positions_snapshot() == {}
    stream.apply_events(
        [
            OrderFillEvent(
                venue="binance",
                symbol="ETHUSDT",
                order_id="999",
                client_order_id="c",
                side="SELL",
                status="PARTIALLY_FILLED",
                filled_qty=0.25,
                avg_price=3000.0,
                is_maker=True,
                event_ts_ms=1_700_000_002_000,
            )
        ]
    )
    assert stream.orders_snapshot()["999"]["status"] == "PARTIALLY_FILLED"
    assert stream.stats["events"] == 3


def test_stale_snapshot_is_not_fresh() -> None:
    rest_calls: list[tuple[str, str]] = []
    stream, _sock = _stream(socket_script=[], rest_calls=rest_calls)
    assert stream.is_fresh(60.0) is False
    old_ts = int(time.time() * 1000) - 120_000
    stream.apply_events(
        [
            PositionSyncEvent(
                venue="binance",
                symbol="BTCUSDT",
                side="LONG",
                quantity=1.0,
                entry_price=1.0,
                unrealized_pnl=0.0,
                event_ts_ms=old_ts,
            )
        ]
    )
    assert stream.is_fresh(60.0) is False
    assert stream.is_fresh(300.0) is True


def test_ping_is_answered_with_pong_and_bad_json_is_tolerated() -> None:
    rest_calls: list[tuple[str, str]] = []
    event = threading.Event()
    script = [
        HANDSHAKE_OK,
        _srv_frame(b"keepalive", opcode=0x9),
        _srv_frame("not-json-at-all"),
        _srv_frame(json.dumps(_acct_msg(qty=0.75))),
    ]
    stream, sock = _stream(
        socket_script=script,
        rest_calls=rest_calls,
        on_event=lambda events: event.set(),
    )
    stream.start()
    assert event.wait(3.0)
    assert stream.positions_snapshot()["BTCUSDT"]["quantity"] == pytest.approx(0.75)
    sent = bytes(sock.sent)
    # 客户端 Pong 帧：FIN + opcode 0xA + masked 位
    assert b"\x8a\x80" in sent or b"\x8a\x81" in sent or b"\x8a" in sent
    assert stream.stats["errors"] >= 1
    stream.stop(timeout=2.0)


def test_reconnects_after_connection_drop() -> None:
    rest_calls: list[tuple[str, str]] = []

    def connect_factory(host: str, port: int, timeout: float, attempt: int) -> FakeSocket:
        if attempt == 1:
            return FakeSocket([HANDSHAKE_OK, b""])
        raise OSError("connection refused")

    stream, _sock = _stream(
        socket_script=[],
        rest_calls=rest_calls,
        connect_factory=connect_factory,
    )
    stream.start()
    deadline = time.time() + 5.0
    while time.time() < deadline and stream.stats["reconnects"] < 2:
        time.sleep(0.05)
    stream.stop(timeout=2.0)
    assert stream.stats["reconnects"] >= 2
    assert stream.stats["errors"] >= 2
    assert rest_calls[0] == ("POST", "/fapi/v1/listenKey")
