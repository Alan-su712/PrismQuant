"""只用内存中的币安合约推送，核对标记价、盘口和增订。"""
import base64
import hashlib
import json
import socket
import threading
from urllib.parse import urlparse

import pytest

from quant_system.prism_core.realtime import ws_stream as ws


def test_depth_does_not_count_as_a_stop_mark(monkeypatch):
    monkeypatch.setattr(ws.time, "time", lambda: 100.)
    feed = ws.CryptoRealtimeFeed("binance", ["BTCUSDT"])
    tick = dict(s="BTCUSDT", E=100_000, e="depthUpdate", b=[["99", "1"]], a=[["101", "1"]])
    ws.ingest_exchange_message("binance", tick, feed._ticks, {}, now_ms=100_000)
    assert feed.snapshot("BTCUSDT").bid == 99
    assert feed.status()["fresh_symbols"] == 0
    for stamp, expected in ((100_001, 0), (80_000, 0), (99_999, 1)):
        event = dict(e="markPriceUpdate", s="BTCUSDT", p="102", E=stamp)
        ws.ingest_exchange_message("binance", event, feed._ticks, {}, now_ms=100_000)
        assert feed.status()["fresh_symbols"] == expected


def test_two_paths_cover_initial_batch_and_later_symbols():
    syms = [f"ASSET{k}USDT" for k in range(12)]
    feed = ws.CryptoRealtimeFeed("binance", syms)
    url, _ = feed._endpoint_and_sub()
    assert urlparse(url).path == "/market/stream"
    assert feed.subscribe_symbols(["NEWUSDT", "NEWUSDT"]) == ["NEWUSDT"]
    for stream, path, suffixes in (
        (feed, "/market/stream", ["markPrice@1s", "miniTicker"]),
        (feed._depth, "/public/stream", ["depth5@500ms"]),
    ):
        url, msgs = stream._endpoint_and_sub()
        assert urlparse(url).path == path
        listed = url.split("streams=")[1].split("/")
        listed.extend(s for m in msgs for s in m["params"])
        assert sorted(listed) == sorted(f"{s.lower()}@{kind}" for s in syms + ["NEWUSDT"] for kind in suffixes)
        assert stream._pending_sub_symbols == ["NEWUSDT"]


@pytest.mark.parametrize("venue", ["bybit", "okx"])
def test_other_venues_keep_their_single_stream(venue):
    f = ws.CryptoRealtimeFeed(venue, ["BTCUSDT"])
    assert "binance" not in f._endpoint_and_sub()[0]
    assert not getattr(f, "_depth", None)


def test_subscribe_while_connecting_survives_both_handshakes(monkeypatch):
    # 在收取握手回复之前增订。旧实现会把此时新增的标的从待发列表清除。
    feed = ws.CryptoRealtimeFeed("binance", ["BTCUSDT"])
    connecting, subscribed = threading.Event(), threading.Event()
    requests, later = {}, {}

    class Socket:
        def __init__(self):
            self.answer = None
            self.closed = threading.Event()

        def sendall(self, payload):
            if payload.startswith(b"GET "):
                path = payload.split()[1].decode().split("?")[0]
                self.path = path
                key = payload.split(b"Sec-WebSocket-Key: ")[1].split(b"\r")[0]
                answer = base64.b64encode(hashlib.sha1(key + ws._WS_MAGIC.encode()).digest())
                self.answer = b"HTTP/1.1 101 Switching Protocols\r\nSec-WebSocket-Accept: " + answer + b"\r\n\r\n"
                requests[path] = self
                if len(requests) == 2:
                    connecting.set()
            elif payload[0] == 0x81:
                off = 2 if payload[1] & 127 < 126 else 4
                mask = payload[off:off + 4]
                decoded = bytes(x ^ mask[i % 4] for i, x in enumerate(payload[off + 4:]))
                later[self.path] = json.loads(decoded)["params"]
                if len(later) == 2:
                    subscribed.set()

        def recv(self, _size):
            if self.answer:
                if not allow.wait(3):
                    return b""
                raw, self.answer = self.answer, None
                return raw
            if self.closed.wait(.01):
                return b""
            raise socket.timeout()

        def close(self):
            self.closed.set()

    allow = threading.Event()
    monkeypatch.setattr(ws.CryptoRealtimeFeed, "_open_tls_socket", lambda *a, **kw: Socket())
    feed.start()
    try:
        assert connecting.wait(2)
        feed.subscribe_symbols(["ETHUSDT"])
        allow.set()
        assert subscribed.wait(2)
        assert sorted(later["/market/stream"]) == ["ethusdt@markPrice@1s", "ethusdt@miniTicker"]
        assert later["/public/stream"] == ["ethusdt@depth5@500ms"]
    finally:
        allow.set()
        feed.stop()
    assert all(s.closed.is_set() for s in requests.values())
    assert all(not f._thread.is_alive() for f in (feed, feed._depth))


def test_stop_of_previous_generation_cannot_stop_new_book(monkeypatch):
    feed = ws.CryptoRealtimeFeed("binance", ["BTCUSDT"])
    online, closing, release = threading.Event(), threading.Event(), threading.Event()

    class Socket:
        def close(self):
            closing.set()
            release.wait(3)

    def connect(*a, **kw):
        feed._active_sock = Socket()
        online.set()
        feed._stop_ev.wait(5)
        raise ConnectionError("测试断开")

    monkeypatch.setattr(feed, "_open_tls_socket", connect)
    monkeypatch.setattr(feed._depth, "_run_loop", lambda: feed._depth._stop_ev.wait(5))
    feed.start()
    try:
        assert online.wait(2)
        old = feed._thread
        stopping = threading.Thread(target=feed.stop)
        stopping.start()
        assert closing.wait(2)
        old.join(2)
        assert not old.is_alive()
        online.clear()
        feed.start()
        assert online.wait(2)
        release.set()
        stopping.join(2)
        assert not stopping.is_alive()
        assert feed._thread.is_alive() and feed._depth._thread.is_alive()
    finally:
        release.set()
        feed.stop()
