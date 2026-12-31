"""只用合成回报，检查合约的成交、仓位与对账时钟。"""

import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from quant_system.prism_core.alpha_x import live_reconcile as ledger
from quant_system.prism_core.realtime.binance_user_stream import BinanceUserDataStream
from quant_system.prism_core.realtime.ws_private_exec import (
    OrderFillEvent, PositionSyncEvent, PrivateExecutionSyncManager, parse_private_ws_event,
)

FILL = OrderFillEvent("binance", "BTCUSDT", "7", "client", "BUY", "PARTIALLY_FILLED", .5, 100, False, 950_000)
DONE = replace(FILL, status="FILLED", filled_qty=1., event_ts_ms=960_000)
OPEN = PositionSyncEvent("binance", "BTCUSDT", "LONG", 1., 100, 0., 950_000)
FLAT = replace(OPEN, side="FLAT", quantity=0., event_ts_ms=960_000)


@pytest.fixture
def stream(monkeypatch):
    from quant_system.prism_core.realtime import binance_user_stream

    monkeypatch.setattr(binance_user_stream.time, "time", lambda: 1000.)
    monkeypatch.setattr(ledger, "_PRIVATE_STREAMS", {})
    monkeypatch.setattr(ledger, "_LAST_RUN", {})
    return BinanceUserDataStream(api_key="demo", rest_call=lambda *_: pytest.fail("禁止访问账户"))


def pending():
    manager = PrivateExecutionSyncManager("binance")
    manager.register_pending_order("7", symbol="BTCUSDT", side="BUY", qty=1)
    manager.ingest_event(FILL)
    return manager


@pytest.mark.parametrize("change", [
    {"venue": "okx"}, {"symbol": "ETHUSDT"}, {"side": "SELL"}, {"client_order_id": "another"},
    {"event_ts_ms": 940_000}, {"event_ts_ms": 1_000_001}, {"event_ts_ms": 0},
    {"filled_qty": .25, "status": "PARTIALLY_FILLED"}, {"filled_qty": float("nan")},
    {"filled_qty": True}, {"filled_qty": 0.}, {"avg_price": float("inf")}, {"avg_price": 0.},
    {"status": "UNVERIFIED"}, {"status": "REJECTED"}, {"status": "NEW"},
])
def test_conflicting_fill_cannot_change_snapshot_or_pending(stream, change):
    manager = pending()
    stream.apply_events([FILL])
    bad = replace(DONE, **change)
    stream.apply_events([bad])
    result = manager.ingest_event(bad)
    assert stream.orders_snapshot()["7"]["status"] == "PARTIALLY_FILLED"
    assert stream.last_event_ts_ms() == FILL.event_ts_ms
    assert result.get("pending_reconcile") is True
    assert manager.confirmed_fills["7"] == FILL and "7" in manager.pending_orders


@pytest.mark.parametrize("status,qty", [
    ("FILLED", .75), ("FILLED", 2.), ("PARTIALLY_FILLED", 1.), ("CANCELED", 2.),
])
def test_cumulative_size_respects_requested_amount(stream, status, qty):
    manager = pending()
    manager.ingest_event(replace(DONE, status=status, filled_qty=qty))
    assert manager.confirmed_fills["7"] == FILL and "7" in manager.pending_orders


@pytest.mark.parametrize("status,qty", [("FILLED", 1.), ("CANCELED", .75), ("EXPIRED_IN_MATCH", .5)])
def test_final_fill_survives_replays(stream, status, qty):
    manager = pending()
    final = replace(DONE, status=status, filled_qty=qty)
    stream.apply_events([FILL, final, FILL, replace(FILL, event_ts_ms=970_000)])
    for event in (final, FILL, replace(FILL, event_ts_ms=970_000)):
        manager.ingest_event(event)
    assert stream.orders_snapshot()["7"]["status"] == status
    assert manager.confirmed_fills["7"] == final and "7" not in manager.pending_orders


def test_stop_requires_bound_order_side_and_quantity(stream):
    manager = PrivateExecutionSyncManager("binance")
    manager.active_stop_orders["BTCUSDT"] = dict(order_id="7", side="SELL", quantity=1., symbol="BTCUSDT")
    for update in (DONE, replace(DONE, side="SELL", filled_qty=2)):
        manager.ingest_event(update)
        assert "BTCUSDT" in manager.active_stop_orders
    assert manager.ingest_event(replace(DONE, side="SELL"))["kind"] == "stop_inactive"
    assert not manager.active_stop_orders


def test_flat_position_keeps_its_own_clock(stream):
    stream.apply_events([OPEN, FLAT, OPEN, replace(OPEN, event_ts_ms=FLAT.event_ts_ms)])
    assert stream.positions_snapshot() == {}
    stream.apply_events([replace(OPEN, symbol="ETHUSDT", event_ts_ms=940_000)])
    assert set(stream.positions_snapshot()) == {"ETHUSDT"}
    stream.apply_events([replace(OPEN, event_ts_ms=970_000)])
    assert stream.positions_snapshot()["BTCUSDT"]["quantity"] == 1


@pytest.mark.parametrize("change", [
    {"venue": "okx"}, {"quantity": float("nan")}, {"side": "SHORT"}, {"quantity": True},
    {"quantity": 1.}, {"event_ts_ms": 1_000_001}, {"event_ts_ms": 0}, {"position_side": "INVALID"},
])
def test_bad_close_does_not_erase_good_position(stream, change):
    stream.apply_events([OPEN, replace(FLAT, **change)])
    assert stream.positions_snapshot()["BTCUSDT"]["quantity"] == 1
    assert stream.last_position_ts_ms() == OPEN.event_ts_ms and stream.stats["events"] == 1


@pytest.mark.parametrize("stamp,amount", [
    (None, "0"), ("x", "0"), (None, "1"), (960_000, None), (960_000, False), (960_000, "bad"),
    (960_000, "NaN"), (940_000, "0"), (1_000_001, "0"),
])
def test_raw_invalid_events_cannot_notify_or_flatten(stream, stamp, amount):
    callbacks = []
    stream._on_event = callbacks.extend
    stream.apply_events([OPEN])
    row = {"s": "BTCUSDT", "pa": amount, "ep": "0"}
    msg = {"e": "ACCOUNT_UPDATE", "E": stamp, "a": {"P": [row]}}
    stream._handle_payload(json.dumps(msg).encode())
    assert callbacks == [] and stream.positions_snapshot()["BTCUSDT"]["quantity"] == 1


def test_seed_does_not_erase_newer_event_or_accept_older_replay(stream):
    stream.apply_events([OPEN])
    stream.seed_positions({}, ts_ms=930_000)
    stream.apply_events([replace(OPEN, symbol="ETHUSDT", event_ts_ms=920_000)])
    assert set(stream.positions_snapshot()) == {"BTCUSDT"}
    stream.seed_positions({}, ts_ms=970_000)
    stream.apply_events([OPEN])
    assert not stream.positions_snapshot()


def check(monkeypatch, stream, rows, local, now=1000):
    monkeypatch.setattr(ledger, "_get_private_stream", lambda *_: stream)
    ledger.reset_reconcile_throttle()
    return ledger.maybe_reconcile_live_positions(
        venue="binance", enabled=True, private_ws=True, private_ws_stale_seconds=60,
        account_summary={"positions": rows}, local_positions=local, now=now,
    )


@pytest.mark.parametrize("old", ["flat", "open", "future"])
def test_another_symbol_cannot_refresh_an_old_position(stream, monkeypatch, old):
    stream.seed_positions({}, ts_ms=800_000)
    btc = dict(symbol="BTCUSDT", quantity=2., side="LONG")
    eth = dict(symbol="ETHUSDT", quantity=1., side="LONG")
    stale = replace(FLAT if old == "flat" else OPEN, event_ts_ms=999_000 if old == "future" else 880_000)
    stream.apply_events([stale, replace(OPEN, symbol="ETHUSDT", event_ts_ms=980_000)])
    out = check(monkeypatch, stream, [btc], {"BTCUSDT": btc, "ETHUSDT": eth}, now=990.)
    assert out["in_sync"] and out["exchange_source"] == "private_ws"


@pytest.mark.parametrize("rows", [None, [None], [{"symbol": "BTCUSDT", "quantity": None}],
                                  [{"symbol": "BTCUSDT", "quantity": "NaN", "side": "LONG"}]])
def test_unusable_snapshot_never_counts_as_a_match(stream, monkeypatch, rows):
    stream.seed_positions({}, ts_ms=800_000)
    stream.apply_events([replace(FLAT, symbol="ETHUSDT", event_ts_ms=980_000)])
    out = check(monkeypatch, stream, rows, {})
    assert out.get("skipped") and not out["in_sync"] and not out["kill_switch_triggered"]


def test_changing_account_invalidates_previous_stream_and_throttle(stream, monkeypatch):
    started, stopped = [], []
    monkeypatch.setattr(BinanceUserDataStream, "start", lambda self: started.append(self))
    monkeypatch.setattr(BinanceUserDataStream, "stop", lambda self, **kw: stopped.append(self))

    def run(account):
        return ledger.maybe_reconcile_live_positions(
            venue="binance", enabled=True, private_ws=True, api_key=account,
            account_summary={"positions": []}, local_positions={}, now=1000.,
        )

    assert run("demo-a")["in_sync"] and run("demo-a") is None
    started[0].apply_events([replace(OPEN, event_ts_ms=1_000_000)])
    out = run("demo-b")
    assert out is not None and out["in_sync"] and len(started) == 2
    assert stopped == started[:1] and started[0] is not started[1]


def test_transaction_time_and_same_millisecond_execution(stream):
    manager = PrivateExecutionSyncManager("binance")
    manager.register_pending_order("7", symbol="BTCUSDT", side="BUY", qty=1)
    seen = []

    def deliver(status, qty, stamp, trade, **fields):
        row = {"s": "BTCUSDT", "i": 7, "S": "BUY", "X": status, "z": qty, "ap": 100, **fields}
        msg = {"e": "ORDER_TRADE_UPDATE", "E": stamp, "T": trade, "o": row}
        stream._handle_payload(json.dumps(msg).encode())

    stream._on_event = seen.extend
    deliver("NEW", 0, 910_000, 910_000, q=1)
    deliver("CANCELED", 0, 920_000, 900_000)
    deliver("PARTIALLY_FILLED", .25, 950_000, 940_000)
    deliver("PARTIALLY_FILLED", .25, 960_000, 950_000, ap=400)
    deliver("PARTIALLY_FILLED", .50, 960_000, 950_000, ap=1)
    deliver("FILLED", 3., 960_000, 950_000)
    deliver("FILLED", 1., 950_000, 940_000)
    assert [e.status for e in seen] == ["NEW", "PARTIALLY_FILLED", "FILLED"]
    for ev in seen:
        manager.ingest_event(ev)
    manager.register_pending_order("7", symbol="BTCUSDT", side="BUY", qty=1)
    manager.ingest_event(seen[1])
    assert manager.confirmed_fills["7"] == seen[-1] and not manager.pending_orders


@pytest.mark.parametrize("venue", ["bybit", "okx"])
@pytest.mark.parametrize("cumulative", [None, "bad", "0"])
def test_single_trade_is_not_cumulative(stream, venue, cumulative):
    manager = PrivateExecutionSyncManager(venue)
    manager.register_pending_order("7", symbol="BTCUSDT", side="BUY", qty=1)
    if venue == "bybit":
        row = dict(symbol="BTCUSDT", orderId="7", side="Buy", orderStatus="Cancelled", execQty="0.5",
                   avgPrice="100", cumExecQty=cumulative)
        msg = dict(topic="order", creationTime=1_000_000, data=[row])
    else:
        row = dict(instId="BTC-USDT-SWAP", ordId="7", state="canceled", side="buy", uTime="1000000",
                   accFillSz=cumulative, avgPx="100")
        msg = dict(arg={"channel": "orders"}, data=[row])
    for ev in parse_private_ws_event(venue, msg):
        manager.ingest_event(ev)
    assert ("7" in manager.pending_orders) == (cumulative != "0") and not manager.confirmed_fills


def test_unmatched_old_cancellation_does_not_release_a_new_intent(stream):
    manager = PrivateExecutionSyncManager("binance")
    manager.register_pending_order("7", symbol="BTCUSDT", side="BUY", qty=1)
    result = manager.ingest_event(replace(FILL, status="CANCELED", filled_qty=0.))
    assert result.get("pending_reconcile") and "7" in manager.pending_orders


@pytest.mark.parametrize("patch", [
    {"venue": "bybit"}, {"order_id": "7"}, {"submitted_stop_price": 5., "stopPrice": 5.},
])
def test_unproven_new_stop_never_releases_old_one(patch):
    manager = PrivateExecutionSyncManager("binance")
    manager.active_stop_orders["BTCUSDT"] = {"order_id": "7"}
    reply = dict(orderId="8", status="NEW", stopPrice=90., side="SELL", symbol="BTCUSDT", reduceOnly=True)
    venue = SimpleNamespace(place_stop_market_order=lambda **kw: {**reply, **patch},
                            cancel_order=lambda *_: pytest.fail("不能撤销原保护单"))
    result = manager.sync_dynamic_stop_order(
        venue, symbol="BTCUSDT", position_side="LONG", quantity=1., new_stop_price=90.,
    )
    assert not result["ok"] and manager.active_stop_orders["BTCUSDT"]["order_id"] == "7"


def test_cancel_checks_original_response_and_final_fill(stream):
    manager = PrivateExecutionSyncManager("binance")
    manager.active_stop_orders["BTCUSDT"] = {"order_id": "8"}
    ack = dict(order_id="8", status="CANCELED", raw={"orderId": "8", "symbol": "ETHUSDT"})
    venue = SimpleNamespace(place_stop_market_order=lambda **kw: {"orderId": "7", "status": "NEW", "stopPrice": 90.},
                            cancel_order=lambda *_: ack)
    result = manager.sync_dynamic_stop_order(
        venue, symbol="BTCUSDT", position_side="LONG", quantity=1., new_stop_price=90.,
    )
    assert not result["canceled_old"] and result["uncertain_old_stop_id"] == "8"
    for ev in (FILL, DONE):
        manager.ingest_event(replace(ev, side="SELL"))
    assert manager.confirmed_fills["7"].filled_qty == 1 and not manager.active_stop_orders


def test_hand_restart_requires_new_baseline(stream, monkeypatch):
    stream.seed_positions({}, ts_ms=950_000)
    stream.stop()
    stream.apply_events([replace(OPEN, symbol="ETHUSDT", event_ts_ms=980_000)])
    assert check(monkeypatch, stream, None, {}).get("skipped")


@pytest.mark.parametrize("events", [
    [(980_000, 970_000, 1), (990_000, 950_000, 0)],
    [(990_000, 950_000, 0), (990_000, 980_000, 1)],
])
def test_flat_and_reopen_use_transaction_clock(stream, events):
    for stamp, trade, qty in events:
        row = {"s": "BTCUSDT", "pa": str(qty), "ep": "100"}
        raw = {"e": "ACCOUNT_UPDATE", "E": stamp, "T": trade, "a": {"P": [row]}}
        stream._handle_payload(json.dumps(raw).encode())
    assert stream.positions_snapshot()["BTCUSDT"]["quantity"] == 1


def test_replacement_must_cover_full_quantity_after_rounding(monkeypatch):
    from quant_system.venues.perps.binance_perp import BinanceFuturesClient

    venue = BinanceFuturesClient()
    venue._meta_cache["BTCUSDT"] = {"step_size": .01, "tick_size": .1}
    calls = []

    def send(method, *_):
        calls.append(method)
        return {"orderId": "8", "status": "NEW"}

    monkeypatch.setattr(venue, "_signed_request", send)
    manager = PrivateExecutionSyncManager("binance")
    manager.active_stop_orders["BTCUSDT"] = {"order_id": "7"}
    res = manager.sync_dynamic_stop_order(
        venue, symbol="BTCUSDT", position_side="LONG", quantity=1.003, new_stop_price=90.04,
    )
    assert not res["ok"] and manager.active_stop_orders["BTCUSDT"]["order_id"] == "7"
    assert not calls


def test_newer_account_snapshot_replaces_old_close_and_survives_outage(stream, monkeypatch):
    btc = dict(symbol="BTCUSDT", quantity=1., side="LONG", positionSide="LONG", updateTime=980_000)
    stream.seed_positions({}, ts_ms=940_000)
    stream.apply_events([replace(FLAT, position_side="LONG")])
    assert check(monkeypatch, stream, [btc], {"BTCUSDT": btc}, now=990.)["in_sync"]
    assert check(monkeypatch, stream, None, {"BTCUSDT": btc})["in_sync"]
    stream.apply_events([replace(FLAT, position_side="LONG", event_ts_ms=995_000)])
    assert check(monkeypatch, stream, None, {})["in_sync"]


@pytest.mark.parametrize("patch", [{"quantity": 0, "positionAmt": 1}, {"updateTime": 1_000_001}])
def test_future_or_conflicting_account_row_is_not_a_drift(stream, monkeypatch, patch):
    row = {"symbol": "BTCUSDT", "quantity": 1., "side": "LONG", **patch}
    out = check(monkeypatch, stream, [row], {})
    assert out.get("skipped") and not out["in_sync"] and not out["critical_drifts"]
