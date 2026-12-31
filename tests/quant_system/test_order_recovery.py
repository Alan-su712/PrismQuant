"""订单回执丢失、重启和延迟结算的离线回归。"""

from datetime import datetime, timedelta, timezone

import pytest

from quant_system.broker.base import BrokerError, OpenOrder, Position
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.schwab_client import SchwabClient
from quant_system.venues.alpaca_client import AlpacaClient
from quant_system.venues.bitget_client import BitgetSpotClient
from quant_system.venues.gateio_client import GateIOSpotClient
from quant_system.venues.kucoin_client import KuCoinSpotClient
from quant_system.venues.tradier_client import TradierClient


class Venue:
    now = datetime(2024, 1, 3, 15, tzinfo=timezone.utc)
    posts = 0
    position = 0.0
    match = None
    status = ("CANCELED", 2.0)

    def account_snapshot(self, account):
        positions = {"SPY": Position("SPY", self.position, 100)} if self.position else {}
        return "demo", 10000 - self.position * 100, positions

    def open_orders(self, account, now):
        return []

    def place_limit(self, account, symbol, side, qty, price, **kwargs):
        self.posts += 1
        if self.posts == 1:
            raise TimeoutError
        return str(self.posts)

    def get_order_by_client_id(self, cid):
        return self.match

    def get_order_status(self, account, oid):
        return self.status


def submit(broker, cid="first", side="BUY"):
    return broker.submit_limit("SPY", side, 4, 100, client_intent_id=cid)


def lost_receipt(path, venue, side="BUY"):
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(TimeoutError):
        submit(broker, side=side)
    return LiveBroker(venue, path, clock=lambda: venue.now)


@pytest.mark.parametrize("status,done,visible", [("WORKING", 0, False), ("FILLED", 1, False),
                                                 ("PARTIALLY_FILLED", 0.75, True)])
def test_gross_cap_keeps_orders_missing_from_account_after_restart(tmp_path, status, done, visible):
    venue = Venue()
    path = tmp_path / "demo.json"
    orders = []

    def accept(account, symbol, side, qty, price, **kwargs):
        orders.append(OpenOrder(str(len(orders) + 1), symbol, side, qty, done, price, status, venue.now))
        return orders[-1].order_id

    venue.status = status, done
    venue.place_limit = accept
    venue.open_orders = lambda *a, **kw: list(orders) if visible else []
    first = LiveBroker(venue, path, clock=lambda: venue.now)
    first.submit_limit("SPY", "BUY", 1, 80, gross_cap_usd=100)
    resumed = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(BrokerError):
        resumed.submit_limit("QQQ", "BUY", 1, 80, gross_cap_usd=100)
    assert len(orders) == 1


@pytest.mark.parametrize("side,by_amount", [("BUY", False), ("SELL", False), ("BUY", True)])
def test_terminal_repeat_while_order_visible_does_not_post_twice(tmp_path, monkeypatch, side, by_amount, manual_history):
    from types import SimpleNamespace

    from quant_system.trading_terminal import service

    class TerminalVenue(Venue, SchwabClient):
        pass

    venue = TerminalVenue(client_factory=lambda: None)
    venue.position = 1 if side == "SELL" else 0
    orders = []

    def accept(account, symbol, direction, qty, price, **kwargs):
        oid = str(len(orders) + 1)
        orders.append(OpenOrder(oid, symbol, direction, qty, 0, price, "WORKING", venue.now))
        return oid

    venue.place_limit = accept
    venue.open_orders = lambda account, now: list(orders)
    terminal = service.TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        runtime_config_path=tmp_path / "settings.json",
        kill_switch_path=tmp_path / "stop",
        security_vault=SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}),
        live_ledger_path=tmp_path / "ledger.json",
        live_broker_factory=lambda path: LiveBroker(venue, path, clock=lambda: venue.now),
    )
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    manual_history(terminal)
    monkeypatch.setattr(service, "_utc_now", lambda: venue.now)
    book = dict(symbol="SPY", market="tradfi", venue="schwab", product_type="equity", feed_source="schwab_l1_live",
                healthy=True, realtime=True, quote_executable=True, bid=100, ask=100, quote_time_ms=int(venue.now.timestamp() * 1000))
    monkeypatch.setattr(terminal, "get_book_and_trades", lambda *a, **kw: book)
    request = dict(market="tradfi", symbol="SPY", side=side, order_type="LIMIT", size_mode="asset",
                   session_check=lambda: True,
                   amount=1, limit_price=100, mode="live", live_confirmed=True, confirm_symbol="SPY")
    if by_amount:
        request.update(order_type="MARKET", size_mode="usd", amount=95, limit_price=None)
    assert terminal.submit_order(**request)[0] == 200
    venue.now += timedelta(seconds=1)
    book["ask"] = 101
    status, body = terminal.submit_order(**request)
    assert len(orders) == 1
    assert status >= 400 and not body["ok"]


@pytest.mark.parametrize("side,qty", [("SELL", 1.6), ("BUY", 1.2), ("SELL", 0.99999)])
def test_whole_share_venue_rejects_fraction_before_sending(side, qty):
    venue = TradierClient(account_id="demo")
    sent = []

    def record(*args, **kwargs):
        sent.append(kwargs["form_data"]["quantity"])
        return {"order": {"id": "1"}}

    venue._request = record
    with pytest.raises(BrokerError) as error:
        venue.place_limit("demo", "SPY", side, qty, 100)
    assert error.value.category == "rejected" and not sent
    assert venue.place_limit("demo", "SPY", side, 1, 100) == "1"
    assert sent == [1]


def test_broker_preserves_whole_share_rule_before_rounding(tmp_path):
    venue = Venue()
    venue.capabilities = TradierClient.capabilities
    venue.position = 2
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: venue.now)
    with pytest.raises(BrokerError, match="整股"):
        broker.submit_limit("SPY", "SELL", 0.99999, 100)
    assert venue.posts == 0


def test_active_partial_buy_blocks_repeat_of_original_quantity(tmp_path):
    venue = Venue()
    venue.position = 1
    venue.open_orders = lambda account, now: [OpenOrder("1", "SPY", "BUY", 4, 1, 100, "WORKING", now)]
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: venue.now)
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker)
    assert venue.posts == 0


@pytest.mark.parametrize("held,requested", [(0, 1), (1, 1.0001), (0.00006, 0.00006)])
def test_no_short_sale_after_quantity_rounding(tmp_path, held, requested):
    venue = Venue()
    venue.position = held
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: venue.now)
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "SELL", requested, 100)
    assert venue.posts == 0


def test_unknown_buy_allows_one_protective_sell_during_cancel(tmp_path):
    venue = Venue()
    venue.position = 4
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    venue.status = ("WORKING", 0)
    assert submit(broker, "protect", "SELL") == "2"
    venue.open_orders = lambda account, now: [OpenOrder("2", "SPY", "SELL", 4, 0, 100, "WORKING", now)]
    venue.cancel = lambda account, oid: None
    broker.cancel("2")
    with pytest.raises(BrokerError):
        submit(broker, "retry", "SELL")
    assert venue.posts == 2


@pytest.mark.parametrize("restart", [False, True])
def test_unfilled_buy_cannot_cover_second_sell_on_stale_position(tmp_path, restart):
    venue = Venue()
    venue.position = 4
    venue.status = ("FILLED", 4)
    sent = []

    def accept(account, symbol, side, qty, price, **kwargs):
        sent.append(side)
        return str(len(sent))

    venue.place_limit = accept
    venue.open_orders = lambda account, now: (
        [OpenOrder("1", "SPY", "BUY", 4, 0, 100, "WORKING", now)] if sent else []
    )
    path = tmp_path / "ledger.json"
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    assert submit(broker) == "1"
    assert submit(broker, "protect", "SELL") == "2"
    venue.now += timedelta(seconds=31)
    if restart:
        broker = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(BrokerError):
        submit(broker, "second", "SELL")
    assert sent == ["BUY", "SELL"]
    assert "2" in broker._ledger["pending_orders"]
    venue.position = 0
    broker.sync()
    assert "2" not in broker._ledger["pending_orders"]
    assert broker._ledger["positions"] == {}
    # 旧持仓重新出现也不能把未成交买单算成可卖库存。
    venue.position = 4
    with pytest.raises(BrokerError):
        submit(broker, "third", "SELL")
    assert sent == ["BUY", "SELL"]


def test_exit_of_confirmed_partial_buy_reconciles_after_buy_cancel(tmp_path):
    venue = Venue()
    orders = []
    venue.open_orders = lambda account, now: list(orders)
    venue.get_order_status = lambda account, oid: ("CANCELED" if oid == "BUY" else "FILLED", 2)

    def accept(account, symbol, side, qty, price, **kwargs):
        if side == "BUY":
            venue.position = 2
            orders.append(OpenOrder(side, symbol, side, qty, 2, price, "WORKING", venue.now))
        else:
            venue.position = 0
        return side

    venue.place_limit = accept
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: venue.now)
    assert submit(broker) == "BUY"
    assert broker.submit_limit("SPY", "SELL", 2, 99) == "SELL"
    venue.now += timedelta(seconds=31)
    broker.sync()
    venue.position = 2
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "SELL", 2, 99)
    venue.position = 0
    orders.clear()
    broker.sync()
    assert not broker._ledger["pending_orders"]
    assert broker._ledger["positions"] == {}
    assert not broker.is_blocked()


@pytest.mark.parametrize("observe", ["sync", "refresh_open_orders"])
@pytest.mark.parametrize("status,filled", [
    ("FILLED", 4), ("CANCELED", 2), ("UNKNOWN", 0), ("CANCELED", 0), ("REPLACED", 0), ("CANCELED", None)
])
def test_external_sell_disappearance_is_not_proof_of_cancellation(tmp_path, observe, status, filled):
    venue = Venue()
    venue.position = 4
    path = tmp_path / "ledger.json"
    orders = [OpenOrder("foreign", "SPY", "SELL", 4, 0, 100, "WORKING", venue.now)]
    venue.open_orders = lambda account, now: list(orders)
    venue.get_order_status = lambda account, oid: (status, filled) if oid == "foreign" else ("WORKING", 0)
    sent = []

    def accept(account, symbol, side, qty, price, **kwargs):
        sent.append(side)
        return "local"

    venue.place_limit = accept
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    getattr(broker, observe)()
    orders.clear()
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    if status == "CANCELED" and filled == 0:
        assert submit(broker, "protect", "SELL") == "local"
        assert sent == ["SELL"]
    else:
        with pytest.raises(BrokerError):
            submit(broker, "protect", "SELL")
        assert not sent
    assert "foreign" not in broker._ledger["pending_orders"]


@pytest.mark.parametrize("first_status,units", [("WORKING", 2), ("PARTIALLY_FILLED", 0)])
def test_external_sell_regressing_fill_does_not_release_symbol(tmp_path, first_status, units):
    venue = Venue()
    venue.position = 2
    orders = [OpenOrder("foreign", "SPY", "SELL", 4, units, 100, first_status, venue.now)]
    venue.open_orders = lambda account, now: list(orders)
    venue.status = ("CANCELED", 0)
    path = tmp_path / "ledger.json"
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    broker.sync()
    orders.clear()
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(BrokerError, match="阻断"):
        broker.submit_limit("SPY", "SELL", 2, 99)
    assert broker.blocked_symbols("SELL") == {"SPY"}
    assert venue.posts == 0


@pytest.mark.parametrize("symbol,side", [("", ""), ("QQQ", "SELL"), ("SPY", "BUY")])
def test_conflicting_active_identity_does_not_release_local_sell(tmp_path, symbol, side):
    venue = Venue()
    venue.position = 4
    venue.posts = 1
    venue.open_orders = lambda account, now: (
        [OpenOrder("2", symbol, side, 4, 1, 100, "WORKING", now)] if venue.posts > 1 else []
    )
    path = tmp_path / "ledger.json"
    assert submit(LiveBroker(venue, path, clock=lambda: venue.now), "first", "SELL") == "2"
    restarted = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(BrokerError, match="阻断"):
        submit(restarted, "second", "SELL")
    assert venue.posts == 2
    assert not restarted._ledger["pending_orders"]["2"].get("last_filled")


@pytest.mark.parametrize("source", ["recovered", "detail", "missing", "open"])
@pytest.mark.parametrize("status", ["REPLACED", "PARTIALLY_FILLED"])
def test_incomplete_sell_report_survives_restart_and_old_zero(tmp_path, source, status):
    venue = Venue()
    venue.position = 4
    path = tmp_path / "ledger.json"
    if source == "recovered":
        broker = lost_receipt(path, venue, "SELL")
        venue.match = {"order_id": "1", "status": status, "filled_quantity": 0}
        venue.status = ("CANCELED", 0)
        broker.sync()
    else:
        venue.posts = 1
        venue.status = (status, None if source == "missing" else 0)
        if source == "open":
            venue.open_orders = lambda account, now: (
                [OpenOrder("2", "SPY", "SELL", 4, -1, 100, status, now)] if venue.posts > 1 else []
            )
        assert submit(LiveBroker(venue, path, clock=lambda: venue.now), "first", "SELL") == "2"
        venue.open_orders = lambda account, now: []
    count = venue.posts
    venue.status = ("CANCELED", 0)
    with pytest.raises(BrokerError, match="阻断"):
        submit(LiveBroker(venue, path, clock=lambda: venue.now), "retry", "SELL")
    assert venue.posts == count


@pytest.mark.parametrize("source", ["refresh", "recovery", "late_match", "late_cancel", "early_refresh"])
def test_partial_fill_seen_before_regular_sync_survives_restart(tmp_path, source):
    venue = Venue()
    venue.position = 4
    path = tmp_path / "ledger.json"
    venue.status = ("WORKING", 0)
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    orders = []
    venue.open_orders = lambda account, now: list(orders)
    if source == "refresh":
        venue.posts = 1
        assert submit(broker, "sell", "SELL") == "2"
        orders.append(OpenOrder("2", "SPY", "SELL", 4, 2, 100, "WORKING", venue.now))
        broker.refresh_open_orders()
    else:
        def place(*args, **kwargs):
            venue.posts += 1
            orders.append(OpenOrder("1", "SPY", "SELL", 4, 2, 100, "WORKING", venue.now))
            if source == "early_refresh":
                broker.refresh_open_orders()
                orders.clear()
                venue.status = ("CANCELED", 0)
                return "1"
            if source == "recovery":
                venue.match = {"order_id": "1", "status": "WORKING", "filled_quantity": 0}
            raise TimeoutError

        venue.place_limit = place
        if source == "early_refresh":
            assert submit(broker, "sell", "SELL") == "1"
        else:
            with pytest.raises(TimeoutError):
                submit(broker, "sell", "SELL")
        del venue.place_limit
        if source in {"late_match", "late_cancel"}:
            status = "WORKING" if source == "late_match" else "CANCELED"
            venue.match = {"order_id": "1", "status": status, "filled_quantity": 0}
    orders.clear()
    venue.status = ("CANCELED", 0)
    restarted = LiveBroker(venue, path, clock=lambda: venue.now)
    count = venue.posts
    with pytest.raises(BrokerError, match="阻断"):
        submit(restarted, "retry", "SELL")
    assert venue.posts == count
    venue.status = ("CANCELED", 1)
    venue.position = 3
    restarted.sync()
    assert restarted.blocked_symbols("SELL") == {"SPY"}
    venue.status = ("CANCELED", 2)
    venue.position = 2
    restarted.sync()
    assert restarted.blocked_symbols("SELL") == set()
    venue.status = ("WORKING", 0)
    assert restarted.submit_limit("SPY", "SELL", 2, 100, client_intent_id="remaining")
    assert venue.posts == count + 1


@pytest.mark.parametrize("adapter", [AlpacaClient, TradierClient, BitgetSpotClient, GateIOSpotClient, KuCoinSpotClient])
def test_missing_receipt_is_not_a_rejection(tmp_path, adapter):
    venue = Venue()

    def empty_response(*args, **kwargs):
        venue.posts += 1
        return {}

    venue._request = venue._signed_request = empty_response
    venue._resolve_account_id = lambda account: account
    venue.place_limit = adapter.place_limit.__get__(venue)
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: venue.now)
    with pytest.raises(BrokerError) as error:
        submit(broker)
    assert error.value.category == "other"
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker, "next")
    assert venue.posts == 1
    assert broker.has_unresolved_intents()


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("delay", [29, 30, 120])
def test_partial_cancel_waits_for_actual_position_after_restart(tmp_path, side, delay):
    venue = Venue()
    venue.position = 4 if side == "SELL" else 0
    path = tmp_path / "ledger.json"
    broker = lost_receipt(path, venue, side)
    venue.match = {"order_id": "1", "status": "CANCELED", "filled_quantity": 2}
    broker.sync()
    venue.now += timedelta(seconds=delay)
    broker = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(BrokerError, match="阻断|未决"):
        submit(broker, "next", side)
    assert venue.posts == 1
    assert "1" in broker._ledger["pending_orders"]
    venue.position = 2
    broker.sync()
    assert broker._ledger["positions"] == {"SPY": 2}
    assert broker.cash() == 9800
    assert not broker._ledger["pending_orders"]


def test_same_explicit_intent_cannot_replay_after_settlement(tmp_path):
    venue = Venue()
    path = tmp_path / "ledger.json"
    broker = lost_receipt(path, venue)
    venue.position = 2
    venue.match = {"order_id": "1", "status": "CANCELED", "filled_quantity": 2}
    broker.sync()
    restarted = LiveBroker(venue, path, clock=lambda: venue.now)
    with pytest.raises(BrokerError, match="重复"):
        submit(restarted)
    assert venue.posts == 1
    venue.status = ("CANCELED", 0)
    assert submit(restarted, "independent") == "2"


def test_stale_writer_cannot_erase_another_brokers_unknown_order(tmp_path):
    venue = Venue()
    path = tmp_path / "ledger.json"
    stale = LiveBroker(venue, path, clock=lambda: venue.now)
    lost_receipt(path, venue)
    original = path.read_bytes()
    with pytest.raises(BrokerError, match="账本"):
        submit(stale)
    assert venue.posts == 1
    assert path.read_bytes() == original


@pytest.mark.parametrize("conflict", [{"side": "SELL"}, {"client_order_id": "other"}])
def test_uncertain_lookup_does_not_adopt_conflicting_order(tmp_path, conflict):
    venue = Venue()
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    venue.match = {"order_id": "other", "symbol": "SPY", "side": "BUY", "status": "CANCELED", "filled_quantity": 0, **conflict}
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker, "next")
    assert venue.posts == 1
    assert broker.has_unresolved_intents()


@pytest.mark.parametrize("restart", [True, False])
def test_partial_fill_must_survive_regressing_reports(tmp_path, restart):
    venue = Venue()
    path = tmp_path / "ledger.json"
    broker = lost_receipt(path, venue)
    venue.match = {"order_id": "1", "status": "CANCELED", "filled_quantity": 2}
    if restart:
        broker.sync()
        broker = LiveBroker(venue, path, clock=lambda: venue.now)
    venue.status = ("CANCELED", 0)
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker, "next")
    assert venue.posts == 1
    assert broker._ledger["pending_orders"]["1"]["last_filled"] == 2
    venue.status = ("CANCELED", 2)
    venue.position = 2
    broker.sync()
    assert broker._ledger["positions"] == {"SPY": 2}


@pytest.mark.parametrize("first", ["working", "terminal", "filled_zero", "lookup_filled_zero"])
def test_conflicting_snapshots_never_cancel_confirmed_fills(tmp_path, first):
    venue = Venue()
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    venue.match = {"order_id": "1", "status": "CANCELED", "filled_quantity": 0 if first == "working" else 2}
    if first == "filled_zero":
        venue.match = {"order_id": "1", "status": "WORKING", "filled_quantity": 0}
        venue.status = ("FILLED", 0)
    if first == "lookup_filled_zero":
        venue.match = {"order_id": "1", "status": "FILLED", "filled_quantity": 0}
    if first in {"terminal", "filled_zero"}:
        broker.sync()
    if first in {"working", "terminal"}:
        units = 2 if first == "working" else 0
        venue.open_orders = lambda account, now: [OpenOrder("1", "SPY", "BUY", 4, units, 100, "WORKING", now)]
    venue.status = ("CANCELED", 0)
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker, "next")
    venue.open_orders = lambda account, now: []
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker, "next")
    assert venue.posts == 1


@pytest.mark.parametrize("value", [None, "", -1, "nan", False, "0"])
def test_alpaca_settles_only_explicit_zero(tmp_path, value):
    venue = Venue()
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    result = {"id": "1", "client_order_id": "first", "symbol": "SPY", "side": "buy", "status": "canceled"}
    if value is not None:
        result["filled_qty"] = value
    venue._request = lambda *args, **kwargs: result
    venue.get_order_by_client_id = AlpacaClient.get_order_by_client_id.__get__(venue)
    venue.get_order_status = AlpacaClient.get_order_status.__get__(venue)
    if value == "0":
        broker.sync()
        assert not broker.blocked_symbols()
    else:
        with pytest.raises(BrokerError, match="阻断"):
            submit(broker, "next")
    assert venue.posts == 1


@pytest.mark.parametrize("track,units", [("us_equity", 0.0001), ("crypto_spot", 0.000001)])
def test_minimum_fill_is_not_zero(tmp_path, track, units):
    venue = Venue()
    venue.market_track = track
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    venue.match = {"order_id": "1", "status": "CANCELED", "filled_quantity": units}
    venue.status = ("CANCELED", units)
    broker.sync()
    assert "SPY" in broker.blocked_symbols()
    venue.position = units
    broker.sync()
    assert broker._ledger["positions"] == {"SPY": units}
    assert not broker.blocked_symbols()


def test_restarted_cancel_preserves_symbol_for_spot_venue(tmp_path):
    venue = Venue()
    path = tmp_path / "ledger.json"
    broker = lost_receipt(path, venue)
    venue.match = {"order_id": "1", "status": "WORKING", "filled_quantity": 0}
    venue.status = ("WORKING", 0)
    broker.sync()
    symbols = []

    def cancel(account, oid, *, symbol=None):
        symbols.append(symbol)
        venue.status = ("CANCELED", 0)

    venue.cancel = cancel
    restarted = LiveBroker(venue, path, clock=lambda: venue.now)
    restarted.cancel("1")
    assert symbols == ["SPY"]
    assert not restarted.blocked_symbols()


@pytest.mark.parametrize("timestamp", [None, Venue.now - timedelta(seconds=5)])
def test_fuzzy_matching_requires_a_fresh_timestamp(tmp_path, timestamp):
    venue = Venue()
    venue.get_order_by_client_id = None
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    venue.recent_orders = lambda account: [{
        "order_id": "old", "created_at": timestamp, "symbol": "SPY", "side": "BUY", "quantity": 4,
        "limit_price": 100, "status": "CANCELED", "filled_quantity": 0,
    }]
    with pytest.raises(BrokerError, match="阻断"):
        submit(broker, "next")
    assert venue.posts == 1
    assert broker.has_unresolved_intents()


def test_tradier_does_not_invent_submission_time(tmp_path):
    venue = Venue()
    venue.get_order_by_client_id = None
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    row = {"id": "9", "symbol": "SPY", "side": "buy", "quantity": 4, "price": 100, "status": "open"}
    venue._resolve_account_id = lambda account: account
    venue._request = lambda *args, **kwargs: {"orders": {"order": [row]}}
    venue.open_orders = TradierClient.open_orders.__get__(venue)
    assert len(venue.open_orders("demo")) == 1
    with pytest.raises(BrokerError, match="阻断"):
        broker.sync()
    assert broker.has_unresolved_intents()


@pytest.mark.parametrize("fields", [{}, {"filledQuantity": False}, {"filledQuantity": True}, {"filledQuantity": 0}])
def test_schwab_missing_quantity_does_not_prove_zero(fields):
    class Response:
        status_code = 200

        def json(self):
            return {"status": "CANCELED", **fields}

    class Raw:
        def get_order(self, oid, account):
            return Response()

    client = SchwabClient(client_factory=Raw, clock=lambda: Venue.now)
    expected = "CANCELED" if type(fields.get("filledQuantity")) is int else "UNKNOWN"
    assert client.get_order_status("demo", "1")[0] == expected


def test_ambiguous_orders_not_resolved_by_list_order(tmp_path):
    venue = Venue()
    venue.get_order_by_client_id = None
    broker = lost_receipt(tmp_path / "ledger.json", venue)
    orders = [OpenOrder(oid, "SPY", "BUY", 4, 0, 100, "WORKING", venue.now) for oid in ("1", "2")]
    venue.open_orders = lambda account, now: orders
    with pytest.raises(BrokerError, match="阻断"):
        broker.sync()
    assert broker.has_unresolved_intents()
    assert not broker._ledger["pending_orders"]


@pytest.mark.parametrize("case", ["older", "ambiguous"])
def test_schwab_does_not_claim_a_previous_or_ambiguous_order(case):
    now = Venue.now
    old = now - timedelta(seconds=10)
    times = [old] if case == "older" else [now, now + timedelta(seconds=1)]

    class Response:
        status_code = 200
        headers = {}

        def json(self):
            return [
                {
                    "orderId": str(i), "enteredTime": dt.isoformat(), "price": 100, "quantity": 4,
                    "status": "WORKING", "orderLegCollection": [{"instrument": {"symbol": "SPY"}, "instruction": "BUY"}],
                }
                for i, dt in enumerate(times, 1)
            ]

    class Raw:
        def get_orders_for_account(self, account, **kwargs):
            return Response()

        def place_order(self, account, spec):
            return Response()

    client = SchwabClient(client_factory=Raw, clock=lambda: now)
    assert client.find_recent_matching_order("demo", symbol="SPY", side="BUY", qty=4, limit_price=100, since=now) is None
    with pytest.raises(BrokerError):
        client.place_limit("demo", "SPY", "BUY", 4, 100)
