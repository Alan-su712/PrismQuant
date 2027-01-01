"""只取存量合约的最新公开盘口。所有行情由测试内存替身提供。"""

import json

import pytest

from quant_system.dashboard import routes_prediction_lab as routes
from tests.quant_system.test_prediction_conditional_orders import market as market


def read_book(market, side="YES"):
    return market.request("book", {"market_id": ["31"], "side": [side]})


@pytest.mark.parametrize("status,expected", [(404, "BOOK_UNAVAILABLE"), (410, "BOOK_UNAVAILABLE"),
                                             (429, "BOOK_RATE_LIMIT"), (502, "BOOK_NETWORK")])
def test_missing_book_is_not_a_network_failure(market, status, expected):
    from quant_system.broker.base import BrokerError

    def fail():
        error = BrokerError("rejected", "测试")
        error._http_status = status
        raise error

    market.on_quote = fail
    code, out = read_book(market)
    assert code != 200 and out["code"] == expected and "book" not in out
    assert not market.ledger.exists()


@pytest.mark.parametrize("source,side", [("scan", "YES"), ("scan", "NO"), ("position", "YES"), ("both", "YES"), ("options", "NO")])
def test_read_book_returns_only_confirmed_market_and_fresh_depth(market, source, side):
    assert "/api/prediction/book" in routes.PREDICTION_LAB_GET_PATHS
    if source in {"position", "both"}:
        market.opened()
    if source == "position":
        market.scan.unlink()
    if source == "options":
        market.scan.rename(market.options)
    original = market.ledger.read_bytes() if market.ledger.exists() else None
    for index in range(2):
        market.bid = .38 if index else .39
        code, out = read_book(market, side)
        assert code == 200 and out["ok"], out.get("code")
        assert set(out) == {"ok", "market_id", "side", "condition_id", "book"}
        assert (out["market_id"], out["side"], out["condition_id"]) == ("31", side, "c31")
        book = out["book"]
        assert book["token_id"] == side.lower() + "31" and book["market"] == "c31"
        assert book["book_verified"] and book["best_bid"] == market.bid and book["bids"][0]["size"] == 100
    assert market.calls == [side.lower() + "31"] * 2
    assert (market.ledger.read_bytes() if market.ledger.exists() else None) == original


@pytest.mark.parametrize("bad", [
    {"market_id": []}, {"market_id": [" "]}, {"market_id": ["31", "31"]},
    {"side": ["UP"]}, {"side": ["NO", "YES"]}, {"side": ["yes"]},
    {"token_id": ["bad"]}, {"url": ["not-a-market"]}, {"venue": ["other"]},
])
def test_book_rejects_unknown_or_ambiguous_query_before_fetch(market, bad):
    code, result = market.request("book", {"market_id": ["31"], "side": ["YES"], **bad})
    assert code == 400 and not result["ok"] and not market.calls


@pytest.mark.parametrize("case", [
    "unknown", "duplicate", "conflict", "wrong_side", "wrong_venue", "invalid_time", "expired",
    "research_only", "same_token", "wrong_pair", "corrupt", "other_scan", "inactive",
    "alias_conflict", "wrong_event", "wrong_book", "wrong_leg", "disabled", "missing_shares",
])
def test_book_rejects_inconsistent_or_unavailable_contract(market, case):
    rows = [market.row]
    if case in {"conflict", "wrong_side", "wrong_pair", "corrupt", "wrong_event", "missing_shares"}:
        market.opened()
    if case == "unknown":
        rows = []
    if case == "duplicate":
        rows.append(dict(market.row))
    if case == "conflict":
        market.row["condition_id"] = "different"
    if case == "wrong_venue":
        market.row["venue"] = "other"
    if case == "invalid_time":
        market.row.pop("end_date")
    if case == "expired":
        market.row["end_date"] = "2020-01-01T00:00:00Z"
    if case == "research_only":
        market.row["research_only"] = True
    if case == "same_token":
        market.row["clob_token_no"] = market.row["clob_token_yes"]
    if case == "wrong_pair":
        market.row["clob_token_yes"] = "different"
    if case == "other_scan":
        market.options.write_text(json.dumps({"rows": [dict(market.row, condition_id="other")]}), encoding="utf-8")
    if case == "inactive":
        market.row["acceptingOrders"] = False
    if case == "alias_conflict":
        market.row["conditionId"] = "other"
    if case == "wrong_event":
        market.row["event_id"] = "other"
    if case == "wrong_book":
        market.row["book_source"] = "KLINE_PROXY"
    if case == "wrong_leg":
        market.row["clob_token_id"] = "no31"
    if case == "disabled":
        market.row["enable_order_book"] = False
    if case == "missing_shares":
        state = json.loads(market.ledger.read_bytes())
        state["positions"][0].pop("shares")
        market.ledger.write_text(json.dumps(state), encoding="utf-8")
    market.scan.write_text("{" if case == "corrupt" else json.dumps({"rows": rows}), encoding="utf-8")
    code, result = read_book(market, "NO" if case == "wrong_side" else "YES")
    assert code == (404 if case == "unknown" else 409) and not result["ok"]
    assert not market.calls and "book" not in result


@pytest.mark.parametrize("change", [
    {"book_source": "SUMMARY"}, {"book_source": None}, {"token_id": "no31"}, {"market": "other"},
    {"book_ts": 1.0}, {"book_received_ts": 9999999999.0}, {"book_verified": False},
    {"bids": []}, {"best_ask": .30}, {"asks": []},
])
def test_book_never_reuses_stale_or_wrong_quote(market, change):
    market.override = change
    code, result = read_book(market)
    assert code == 409 and not result["ok"] and "book" not in result
    assert market.calls == ["yes31"]


def test_book_does_not_publish_a_replaced_contract(market):
    market.on_quote = lambda: market.scan.write_text(json.dumps({"rows": []}), encoding="utf-8")
    code, result = read_book(market)
    assert code == 409 and not result["ok"] and "book" not in result
    assert market.calls == ["yes31"]


def test_single_sided_book_cannot_invent_other_side(market):
    market.override = {"asks": [], "best_ask": 1.0}
    code, result = read_book(market)
    assert code == 200 and result["book"]["asks"] == [] and result["book"]["ask_depth_usd"] == 0


def test_readonly_book_response_is_not_cached(market):
    from types import SimpleNamespace
    from quant_system.dashboard.server import _Handler

    responses = []
    handler = SimpleNamespace(_send_payload_bytes=lambda body, **kwargs: responses.append((json.loads(body), kwargs)))
    handler._send_json = lambda *a, **kw: _Handler._send_json(handler, *a, **kw)
    assert routes.handle_prediction_lab_get(
        handler, object(), "/api/prediction/book", {"market_id": ["31"], "side": ["YES"]},
    )
    data, headers = responses[0]
    assert data["ok"] and headers["cache_control"] == "no-store" and not headers["etag"]
    assert not market.ledger.exists()


@pytest.mark.parametrize("side", ["YES", "NO"])
@pytest.mark.parametrize("source", ["GAMMA_FALLBACK", "CLOB_L2"])
def test_manual_pass_requires_independent_fresh_book(market, side, source):
    market.row.update(action="PASS", suggested_stake_usd=0, book_source=source, book_verified=False,
                      clob_best_ask_yes=None, clob_best_ask_no=None)
    market.scan.write_text(json.dumps({"rows": [market.row]}), encoding="utf-8")
    token = side.lower() + "31"
    code, quote = read_book(market, side)
    assert code == 200 and quote["book"]["token_id"] == token and not market.ledger.exists()
    order = dict(market.buy, side=side, expected=dict(market.expected, clob_token_id=token))
    market.override = {"market": "different"}
    assert market.request("paper-bet", order)[0] == 409 and not market.ledger.exists()
    market.override = {}
    code, result = market.request("paper-bet", order)
    assert code == 200 and result["ok"] and market.calls == [token] * 3
    pos = json.loads(market.ledger.read_bytes())["positions"][0]
    assert pos["book_verified"] and pos["side"] == side and pos["clob_token_id"] == token


def test_book_thousandth_tick_and_wide_tail():
    from quant_system.prediction.polymarket_client import snapshot_book

    book = snapshot_book({"bids": [[.001, 1], [.44, 10]], "asks": [[.999, 1], [.45, 10]]})
    assert book and book["best_bid"] == .44 and book["best_ask"] == .45
    assert snapshot_book({"bids": [[0, 1]], "asks": [[1, 1]]}) is None


@pytest.mark.parametrize("second,valid", [("fresh", True), ("stale", False), ("wrong", False), ("duplicate", False)])
def test_manual_book_retries_old_timestamp_once(second, valid):
    import time
    from quant_system.prediction.polymarket_client import PolymarketClient

    calls = []
    old = dict(asset_id="sample", market="demo", timestamp=int((time.time() - 12) * 1000),
               bids=[[.4, 1]], asks=[[.5, 1]])

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        if method == "GET":
            return old
        assert url.endswith("/books") and json.loads(body) == [{"token_id": "sample"}]
        assert 0 < timeout <= 6
        new = dict(old, timestamp=int(time.time() * 1000))
        return {"fresh": [new], "stale": [old], "wrong": [dict(new, asset_id="other")],
                "duplicate": [new, new]}[second]

    client = PolymarketClient(transport=transport)
    book = client.fetch_clob_book("sample", timeout=6)
    assert calls == ["GET", "POST"]
    assert bool(book) is valid
    assert not book.get("book_verified")


@pytest.mark.parametrize("offset,valid", [(0, True), (12, False), (-12, False)])
def test_manual_book_rechecks_future_exchange_time(offset, valid):
    import time
    from quant_system.prediction.polymarket_client import PolymarketClient

    calls = []
    now = int(time.time() * 1000)
    first = dict(asset_id="sample", market="demo", timestamp=now + 12000,
                 bids=[[.4, 1]], asks=[[.5, 1]])

    def transport(method, url, headers, body, timeout):
        calls.append(method)
        if method == "GET":
            return first
        assert json.loads(body) == [{"token_id": "sample"}] and 0 < timeout <= 6
        return [dict(first, timestamp=now + offset * 1000, asks=[[.6, 1]])]

    book = PolymarketClient(transport=transport).fetch_clob_book("sample", timeout=6)
    assert calls == ["GET", "POST"]
    assert bool(book) is valid
    if valid:
        assert book["book_ts"] == now / 1000 and book["best_ask"] == .6
        assert not book["book_verified"]


@pytest.mark.parametrize("result", ["fresh", "unchanged", "other", "late", "missing"])
def test_snapshot_recheck_has_fixed_deadline_and_identity(monkeypatch, result):
    import time
    from quant_system.prediction.polymarket_client import PolymarketClient

    clock = [1700000000.]
    monkeypatch.setattr(time, "time", lambda: clock[0])
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(time, "sleep", lambda delta: clock.__setitem__(0, clock[0] + delta))
    old = dict(asset_id="sample", market="demo", timestamp=int((clock[0] - 10) * 1000),
               hash="sample-hash", bids=[[.4, 2]], asks=[[.6, 1]])
    calls = []

    def transport(method, url, headers, body, timeout):
        assert 0 < timeout <= 6 - (clock[0] - 1700000000.)
        calls.append(method)
        if method == "GET":
            return old
        assert url.endswith("/books") and json.loads(body) == [{"token_id": "sample"}]
        if len(calls) == 2 or result == "unchanged":
            return [old]
        if result == "late":
            clock[0] += 7
        data = dict(old, timestamp=int(clock[0] * 1000))
        if result == "other":
            data["market"] = "different"
        if result == "missing":
            data.pop("timestamp")
        return [data]

    book = PolymarketClient(transport=transport).fetch_clob_book("sample", timeout=6)
    assert bool(book) == (result == "fresh")
    assert len(calls) == (4 if result == "unchanged" else 3)
    if book:
        assert book["book_ts"] == int(clock[0] * 1000) / 1000
        assert not book["book_verified"]


def test_future_snapshot_never_ages_into_confirmation(monkeypatch):
    import time
    from quant_system.prediction.polymarket_client import PolymarketClient

    now = [1700000000.]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(time, "monotonic", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda delay: now.__setitem__(0, now[0] + delay + .1))

    def transport(method, url, headers, body, timeout):
        assert method == "GET"
        now[0] += 4.5
        return dict(asset_id="sample", market="demo", timestamp=int((now[0] + .5) * 1000),
                    bids=[[.4, 2]], asks=[[.6, 1]])

    assert not PolymarketClient(transport=transport).fetch_clob_book("sample", timeout=6)


def test_fresh_fixture_never_rounds_receipt_into_the_future(monkeypatch, market):
    import time

    # 该时刻不能无损地转成整微秒。刚收到的盘口仍需通过严格的时间检查。
    received = 1798567900.1234567
    monkeypatch.setattr(time, "time", lambda: received)
    market.scan.rename(market.options)
    code, out = read_book(market, "NO")
    assert code == 200 and out["book"]["book_received_ts"] == 1798567900.123, out.get("code")


def test_preview_clock_does_not_round_before_receipt(monkeypatch):
    from datetime import datetime, timezone
    from quant_system.prediction import polymarket_client as pm

    received = 1798567900.1234567
    stamp = 1798567900.123
    book = dict(book_verified=True, market="m", token_id="t", book_ts=stamp, book_received_ts=received)
    monkeypatch.setattr(pm.time, "time", lambda: received)
    assert pm.visible_book_now(book, "t", "m")["book_verified"]
    earlier = datetime.fromtimestamp(1798567900.123456, timezone.utc)
    assert not pm.visible_book(book, "t", "m", earlier)
    assert not pm.visible_book_now(dict(book, book_received_ts=received + .000001), "t", "m")
    assert not pm.visible_book_now(dict(book, book_ts=received + .000001), "t", "m")
    monkeypatch.setattr(pm.time, "time", lambda: stamp + 5.000001)
    assert not pm.visible_book_now(book, "t", "m")


def test_preview_rechecks_complete_push_before_retry(monkeypatch):
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed
    from quant_system.prediction.polymarket_client import PolymarketClient

    pin = "http://127.0.0.1:1"
    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: pin)
    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    feed._clob_connected = True
    calls = []
    now = time.time() - .05
    event = dict(event_type="book", asset_id="a", market="m", hash="sample",
                 timestamp=int(now * 1000), bids=[[.4, 1]], asks=[[.6, 2]])
    old = dict(event, timestamp=int((now - 9) * 1000))

    def transport(method, *args):
        calls.append(method)
        feed._capture_depth(event, now, pin)
        return old if method == "GET" else [event]

    client = PolymarketClient(transport=transport)
    client.wait_for_depth = feed.wait_for_depth
    assert not client.fetch_clob_book("a", timeout=6)
    assert calls == ["GET"] and feed.selected_depth("a", "m")["book_verified"]
    assert not feed.wait_for_depth("a", "other", 0)
    feed._capture_depth(old, now, pin)
    assert not feed.wait_for_depth("a", "m", 0)
    assert not feed._selected_books
    # 提交路径无订阅回调，必须独立复取。
    assert PolymarketClient(transport=transport).fetch_clob_book("a", timeout=6)
    assert calls == ["GET", "GET", "POST"]


def test_selected_ws_snapshot_fails_closed(monkeypatch):
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    pin = "http://127.0.0.1:1"
    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: pin)
    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    feed._clob_connected = True
    now = time.time() - 0.05
    event = dict(event_type="book", asset_id="a", market="m", hash="sample",
                 timestamp=int(now * 1000), bids=[[.4, 1]], asks=[[.6, 2]])
    for delta in (1, -6):
        feed._capture_depth(dict(event, timestamp=int((now + delta) * 1000)), now, pin)
        assert not feed.selected_depth("a", "m")
    feed._capture_depth(dict(event, hash="", asks=[]), now, pin)
    assert not feed.selected_depth("a", "m")
    feed._capture_depth(dict(event, hash="", asks=[[.3, 2]]), now, pin)
    assert not feed.selected_depth("a", "m")
    feed._capture_depth(dict(event, hash=""), now, pin)
    assert not feed.selected_depth("b", "m") and not feed.selected_depth("a", "wrong")
    feed._capture_depth(dict(event, event_type="last_trade_price"), now + 2, pin)
    book = feed.selected_depth("a", "m")
    assert book["book_received_ts"] == now and book["book_verified"]
    feed._capture_depth(dict(event_type="price_change", price_changes=[{"asset_id": "a"}]), now, pin)
    assert not feed.selected_depth("a", "m")
    feed._capture_depth(event, now, pin)
    feed._capture_depth(dict(type="PRICE_CHANGE", changes=[{"asset_id": "a"}]), now, pin)
    assert not feed.selected_depth("a", "m")
    feed._capture_depth(event, now, pin)
    feed.prioritize_pair("c", "d")
    assert not feed.selected_depth("a", "m")
    feed.prioritize_pair("a", "b")
    feed._capture_depth(event, now, pin)
    feed.stop()
    assert not feed.selected_depth("a", "m")


def test_priority_switch_within_scan_pool_requests_one_new_snapshot(monkeypatch):
    import asyncio
    import websockets
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    feed = DualWebSocketFeed()
    feed.update_clob_assets(["a", "b", "c", "d"])
    feed.prioritize_pair("a", "b")
    sent = []

    class Socket:
        messages = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def send(self, data):
            sent.append(json.loads(data))

        async def recv(self):
            self.messages += 1
            feed.prioritize_pair("c", "d")
            if self.messages >= 3:
                feed._stop_evt.set()
            return "PONG"

    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: "http://127.0.0.1:1")
    monkeypatch.setattr(websockets, "connect", lambda *a, **k: Socket())
    asyncio.run(asyncio.wait_for(feed._polymarket_worker(), timeout=2))
    assert set(sent[0]["assets_ids"]) == {"a", "b", "c", "d"}
    assert sent[1:] == [
        {"operation": "unsubscribe", "assets_ids": ["c", "d"]},
        {"operation": "subscribe", "assets_ids": ["c", "d"]},
    ]


def test_old_initial_snapshot_does_not_consume_preview_wakeup():
    import threading
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    signal = feed._signals["a"] = threading.Event()
    now = time.time()
    feed._capture_depth(dict(event_type="book", market="m", asset_id="a", timestamp=int((now - 6) * 1000),
                             bids=[[.4, 1]], asks=[[.6, 1]]), now, "offline")
    assert not signal.is_set() and not feed._selected_books
    feed._capture_depth(dict(event_type="price_change", price_changes=[{"asset_id": "a"}]), now, "offline")
    assert signal.is_set() and not feed._selected_books


@pytest.mark.parametrize("fault", ["gap", "epoch", "unknown", "clock", "backward", "invalid", "crossed", "top", "pin", "duplicate", "other", "nochange"])
def test_selected_incremental_chain(monkeypatch, fault):
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: "test")
    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    feed._clob_connected = True
    now = time.time() - .01
    stamp = int(now * 1000)
    base = dict(event_type="book", asset_id="a", market="m", epoch="epoch", seq=42,
                timestamp=stamp - 10000, bids=[[.4, 1], [.35, 5]], asks=[[.6, 2], [.7, 4]])
    feed._capture_depth(base, now, "test")
    assert not feed.selected_depth("a", "m")
    change = dict(asset_id="a", seq=43, epoch="epoch", price=".4", size="0", side="BUY", best_bid=".35", best_ask=".6")
    row = dict(event_type="price_change", market="m", timestamp=stamp - 5, price_changes=[change])
    feed._capture_depth(row, now, "test")
    first = feed.selected_depth("a", "m")
    assert first and first["best_bid"] == .35 and first["book_ts"] == (stamp - 5) / 1000
    assert len(first["asks"]) == 2 and first["asks"][1]["size"] == 4
    next_change = dict(change, seq=44, price=".6", size="7", side="SELL")
    update = dict(row, timestamp=stamp - 3, price_changes=[next_change])
    feed._capture_depth(update, now, "test")
    assert feed.selected_depth("a", "m")["asks"][0]["size"] == 7
    bad = dict(next_change, seq=45, size="8")
    bad.update({"gap": {"seq": 46}, "epoch": {"epoch": "new"}, "unknown": {"seq": None},
                "invalid": {"size": "nan"}, "crossed": {"price": ".3"}, "top": {"best_ask": ".7"},
                "duplicate": {"seq": 44}, "nochange": {"size": "7"}}.get(fault, {}))
    bad_row = dict(update, market="x" if fault == "other" else "m", price_changes=[bad],
                   timestamp=stamp + {"clock": 1000, "backward": -10}.get(fault, -1))
    feed._capture_depth(bad_row, now, "bad" if fault == "pin" else "test")
    assert not feed.selected_depth("a", "m")
    feed._capture_depth(dict(update, price_changes=[dict(bad, seq=46)]), now, "test")
    assert not feed.selected_depth("a", "m")


def test_new_snapshot_covers_inflight_changes_without_refreshing_time(monkeypatch):
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: "test")
    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    feed._clob_connected = True
    now = time.time() - .01
    stamp = int(now * 1000) - 10
    base = dict(event_type="book", asset_id="a", market="m", epoch="one", seq=50,
                timestamp=stamp, bids=[[.4, 1]], asks=[[.6, 2]])
    feed._capture_depth(base, now, "test")
    change = dict(asset_id="a", seq=49, epoch="one", price=".4", size="9", side="BUY", best_bid=".4", best_ask=".6")
    row = dict(event_type="price_change", market="m", timestamp=stamp - 22, price_changes=[change])
    feed._capture_depth(row, now + .001, "test")
    current = feed.selected_depth("a", "m")
    assert current and current["book_received_ts"] == now and current["bids"][0]["size"] == 1
    feed._capture_depth(dict(row, timestamp=stamp + 1, price_changes=[dict(change, seq=51)]), now, "test")
    assert feed.selected_depth("a", "m")["bids"][0]["size"] == 9
    feed._capture_depth(base, now, "test")
    assert not feed.selected_depth("a", "m") and feed._resync == {"a"}


@pytest.mark.parametrize("fault", ["clock", "content", "identity"])
def test_subscription_conflicts_do_not_refresh_preview(monkeypatch, fault):
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: "test")
    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    feed._clob_connected = True
    now = time.time() - .01
    stamp = int(now * 1000)
    base = dict(event_type="book", asset_id="a", market="m", epoch="x", seq=2,
                timestamp=stamp - 100, bids=[[.4, 1]], asks=[[.6, 2]])
    if fault == "identity":
        feed._capture_depth(dict(base, token_id="b"), now, "test")
        change = dict(asset_id="a", epoch="x", seq=3, side="BUY", price=".4", size="7", best_bid=".4", best_ask=".6")
        feed._capture_depth(dict(event_type="price_change", market="m", timestamp=stamp, price_changes=[change]), now, "test")
    else:
        feed._capture_depth(base, now, "test")
        feed._capture_depth(dict(base), now + .001, "test")
        assert feed.selected_depth("a", "m")["book_received_ts"] == now
        bad = dict(base, timestamp=stamp) if fault == "clock" else dict(base, asks=[[.6, 3]])
        feed._capture_depth(bad, now + .002, "test")
    assert not feed.selected_depth("a", "m")


def test_replayed_change_and_matching_top_preserve_receipt(monkeypatch):
    import time
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed

    monkeypatch.setattr("quant_system.net.market_proxy.market_proxy", lambda: "test")
    feed = DualWebSocketFeed()
    feed.prioritize_pair("a", "b")
    feed._clob_connected = True
    now = time.time() - .05
    stamp = int(now * 1000)
    base = dict(event_type="book", asset_id="a", market="m", epoch="x", seq=9,
                timestamp=stamp, bids=[[.4, 1]], asks=[[.6, 2]])
    feed._capture_depth(base, now, "test")
    change = dict(asset_id="a", epoch="x", seq=9, side="BUY", price=".4", size="1", best_bid=".4", best_ask=".6")
    feed._capture_depth(dict(event_type="price_change", market="m", timestamp=stamp, price_changes=[change]), now + .01, "test")
    top = dict(event_type="best_bid_ask", market="m", timestamp=stamp, asset_id="a", best_bid=".4", best_ask=".6")
    feed._capture_depth(top, now + .02, "test")
    assert feed.selected_depth("a", "m")["book_received_ts"] == now and not feed._resync
    feed._capture_depth(dict(top, best_bid=".41"), now + .03, "test")
    assert not feed.selected_depth("a", "m") and feed._resync == {"a"}


@pytest.mark.parametrize("start", [None, 4095.994])
def test_stale_preview_waits_for_resync_after_empty_wakeup(monkeypatch, market, start):
    import time
    from types import SimpleNamespace
    from quant_system.prediction import dual_ws_feed, polymarket_client
    from tests.quant_system.prediction_evidence import paper_book

    waits = []
    if start is not None:
        # 模拟连续两次读到同一刻度，截止时刻刚好跨过浮点精度边界。
        monkeypatch.setattr(time, "monotonic", lambda: start + len(waits) * .25)

    def wake(token, condition, remaining):
        waits.append(remaining)
        assert token == "31" and condition == "c31" and 0 < remaining <= 8.5
        return len(waits) == 2

    feed = SimpleNamespace(prioritize_pair=lambda *_: None, start=lambda: None, wait_for_depth=wake,
                           selected_depth=lambda *args: paper_book("31", "c31", .4, .6) if len(waits) == 2 else None)
    monkeypatch.setattr(dual_ws_feed, "get_global_dual_ws", lambda: feed)
    monkeypatch.setattr(routes, "_stored_contract", lambda *a, **kw: ("c31", "31", "32", "", None))
    monkeypatch.setattr(polymarket_client, "PolymarketClient", lambda: SimpleNamespace(
        book_rejection="BOOK_STALE", fetch_clob_book=lambda *a, **kw: {}))
    code, body = read_book(market)
    assert code == 200 and body["book"]["token_id"] == "31" and len(waits) == 2, (body.get("code"), waits)
    if start is not None:
        assert waits == pytest.approx([8.5, 8.25], abs=1e-12)
    assert not market.ledger.exists()
