"""仅用合成账户及临时账本验证委托归属、回执和最后提交边界。"""

import json
from contextlib import contextmanager
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quant_system.broker import live_broker
from quant_system.broker.base import BrokerError
from quant_system.broker.live_broker import LiveBroker
from quant_system.venues.ibkr_client import IBKRClient
from test_equity_entry_evidence import NOW, local as local


@pytest.mark.parametrize("change", ["legacy", "switch", "renumber"])
def test_pending_order_cannot_bind_to_an_unproven_account(local, monkeypatch, change):
    path = local.broker.ledger_path
    local.broker.submit_limit("SPY", "BUY", 1, 50)
    if change == "legacy":
        ledger = json.loads(path.read_text(encoding="utf-8"))
        ledger.pop("account_scope", None)
        path.write_text(json.dumps(ledger), encoding="utf-8")
    elif change == "switch":
        monkeypatch.setattr(local.venue, "account_snapshot", lambda _: ("another", 100., {}))
    else:
        monkeypatch.setattr(local.venue, "account_snapshot", lambda _: ("synthetic", 100., {}))
        local.venue._account_numbers["synthetic"] = "another"
    before = path.read_bytes()
    with pytest.raises(BrokerError):
        LiveBroker(local.venue, path, clock=lambda: NOW).sync()
    assert before == path.read_bytes()
    assert len(local.sent) == 1


@pytest.mark.parametrize("round_number", [1, 2])
def test_block_during_authorization_survives_old_writer(local, round_number):
    path = local.broker.ledger_path
    checks = 0

    def protect():
        nonlocal checks
        checks += 1
        if checks != round_number:
            return True
        other = LiveBroker(local.venue, path, clock=lambda: NOW)
        with pytest.raises(BrokerError):
            other._block("合成封停")
        return True

    with pytest.raises(BrokerError):
        local.broker.submit_limit("SPY", "BUY", 1, 50, pre_submit_check=protect)
    assert not local.sent
    assert json.loads(path.read_text(encoding="utf-8"))["blocked"]


def test_kill_while_waiting_for_ledger_lock(local, monkeypatch):
    original = live_broker.FileLock
    checks = []
    locked = False

    @contextmanager
    def wait(*args, **kwargs):
        nonlocal locked
        if checks:
            local.stop.touch()
        with original(*args, **kwargs):
            locked = True
            try:
                yield
            finally:
                locked = False

    def permitted():
        checks.append((locked, local.stop.exists()))
        return not local.stop.exists()

    monkeypatch.setattr(live_broker, "FileLock", wait)
    with pytest.raises(BrokerError):
        local.broker.submit_limit("SPY", "BUY", 1, 50, pre_submit_check=permitted)
    assert checks == [(False, False), (False, True)]
    assert not local.sent


@pytest.mark.parametrize("field", ["positions", "accountHash", "hashValue"])
def test_schwab_incomplete_or_conflicting_snapshot_cannot_submit(local, field):
    if field == "positions":
        del local.account[field]
    else:
        local.account[field] = "other"
    with pytest.raises(BrokerError):
        local.broker.submit_limit("SPY", "BUY", 1, 50)
    assert not local.sent


@pytest.mark.parametrize("case", ["valid", "list", "wrapper", "number", "malformed"])
def test_schwab_disclosed_identifiers_must_agree(local, monkeypatch, case):
    raw = local.venue._client()
    listing = {"accountNumber": "demo", "hashValue": "synthetic", "accountHash": "synthetic"}
    payload = {**listing, "securitiesAccount": {**local.account, **listing}}
    if case == "list":
        listing["accountHash"] = "other"
    elif case == "wrapper":
        payload["accountHash"] = "other"
    elif case == "number":
        payload["accountNumber"] = "other"
    elif case == "malformed":
        listing["hashValue"] = [listing["hashValue"]]
        del listing["accountHash"]
    raw.get_account_numbers = lambda: SimpleNamespace(status_code=200, json=lambda: [listing])
    raw.get_account = lambda *_a, **_kw: SimpleNamespace(status_code=200, json=lambda: payload)
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    if case == "valid":
        assert local.venue.account_snapshot() == ("synthetic", 100., {})
    else:
        with pytest.raises(BrokerError):
            local.venue.account_snapshot()


@pytest.mark.parametrize("phase,expected", [("regular", "NORMAL"), ("extended", "SEAMLESS")])
@pytest.mark.parametrize("shown", ["NORMAL", "SEAMLESS"])
def test_missing_id_requires_the_submitted_session(local, monkeypatch, phase, expected, shown):
    raw = local.venue._client()
    visible = []

    def accept(_, order):
        local.sent.append(order)
        local.now += timedelta(seconds=2)
        visible.append(dict(order, orderId="99", quantity=1, status="WORKING", filledQuantity=0,
                            remainingQuantity=1, accountHash="synthetic", session=shown,
                            enteredTime=local.now.isoformat()))
        return SimpleNamespace(status_code=201, headers={})

    def orders(*a, **kw):
        rows = visible[:]
        visible.clear()
        return SimpleNamespace(status_code=200, json=lambda: rows)

    raw.place_order, raw.get_orders_for_account = accept, orders
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    try:
        receipt = local.broker.submit_limit("SPY", "BUY", 1, 50, session_phase=phase, client_intent_id="first")
    except BrokerError:
        receipt = None
    assert len(local.sent) == 1 and local.sent[0]["session"] == expected
    assert receipt == ("99" if shown == expected else None)
    assert ("99" in local.broker._ledger["pending_orders"]) == (shown == expected)
    assert local.broker.has_unresolved_intents() == (shown != expected)


def test_transport_timeout_does_not_authorize_a_retry(local, monkeypatch):
    raw = local.venue._client()

    def timeout(*_):
        local.sent.append(True)
        return SimpleNamespace(status_code=408)

    raw.place_order = timeout
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    for _ in range(2):
        with pytest.raises(BrokerError):
            local.broker.submit_limit("SPY", "BUY", 1, 50)
    assert len(local.sent) == 1 and local.broker.has_unresolved_intents()


@pytest.mark.parametrize("patch", [
    {"hashValue": "other"}, {"duration": "GOOD_TILL_CANCEL"}, {"session": "SEAMLESS"},
    {"remainingQuantity": 5}, {"remainingQuantity": -1},
])
def test_conflicting_recent_order_cannot_clear_lost_receipt(local, monkeypatch, patch):
    raw = local.venue._client()
    visible = []

    def timeout(_, order):
        local.sent.append(order)
        raise TimeoutError

    raw.place_order = timeout
    raw.get_orders_for_account = lambda *a, **kw: SimpleNamespace(status_code=200, json=lambda: list(visible))
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    with pytest.raises(BrokerError):
        local.broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id="first")
    local.now += timedelta(seconds=2)
    row = dict(local.sent[0], orderId="99", quantity=1, status="CANCELED", filledQuantity=0,
               remainingQuantity=0, accountHash="synthetic", enteredTime=local.now.isoformat())
    visible.append({**row, **patch})
    restarted = LiveBroker(local.venue, local.broker.ledger_path, clock=lambda: local.now)
    try:
        restarted.sync()
    except BrokerError:
        pass
    assert restarted.has_unresolved_intents()
    visible.clear()
    with pytest.raises(BrokerError):
        restarted.submit_limit("SPY", "BUY", 1, 50, client_intent_id="second")
    assert len(local.sent) == 1


@pytest.mark.parametrize("change", [
    {"totalSize": 2}, {"price": 1}, {"secType": "OPT"}, {"conid": 2}, {"acctId": "other"},
    {"tif": "GTC"}, {"outsideRTH": True}, {"remainingQuantity": 5}, {"remainingQuantity": -1},
    "acctId", "conid", "price", "side", "totalQuantity", "lastExecutionTime_r",
])
def test_ibkr_status_must_match_all_order_fields(tmp_path, monkeypatch, change):
    venue = IBKRClient(account_id="synthetic", transport=lambda *_: pytest.fail("禁止外联"), clock=lambda: NOW)
    monkeypatch.setattr(venue, "account_snapshot", lambda _: ("synthetic", 100., {}))
    monkeypatch.setattr(venue, "resolve_conid", lambda _: 1)
    posts = []

    def reply(method, url, **kwargs):
        if method == "POST":
            posts.append(kwargs["json_body"]["orders"][0]["price"])
            return [{"orderId": len(posts)}]
        if url.endswith("/live_orders"):
            return {"orders": []}
        row = dict(orderId=len(posts), ticker="SPY", side="BUY", totalQuantity=1, order_status="Cancelled",
                   cum_fill=0., conid=1, acctId="synthetic", price=0.4999, secType="STK",
                   lastExecutionTime_r=int(NOW.timestamp() * 1000))
        if isinstance(change, str):
            del row[change]
        else:
            row.update(change)
        return row

    monkeypatch.setattr(venue, "_request", reply)
    broker = LiveBroker(venue, tmp_path / "orders.json", clock=lambda: NOW)
    broker.submit_limit("SPY", "BUY", 1, .4999, client_intent_id="first")
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "BUY", 1, .4999, client_intent_id="next")
    assert posts == [.4999]


@pytest.mark.parametrize("identity", ["none", "yesterday", "today", "client"])
def test_replayed_cancellation_must_identify_todays_order(tmp_path, monkeypatch, identity):
    path = tmp_path / "orders.json"
    venue = IBKRClient(account_id="synthetic", clock=lambda: NOW)
    monkeypatch.setattr(venue, "account_snapshot", lambda *_: ("synthetic", 100., {}))
    monkeypatch.setattr(venue, "resolve_conid", lambda _: 123)
    posts = []
    old = dict(acctId="synthetic", conid=123, ticker="SPY", side="BUY", orderId="99", order_status="Cancelled",
               totalQuantity=1, price=50, orderType="LMT", tif="DAY", outsideRTH=False, cum_fill=0,
               lastExecutionTime_r=int((NOW - timedelta(days=1)).timestamp() * 1000))

    def reply(method, url, **kw):
        if method == "POST":
            posts.append(kw["json_body"]["orders"][0]["cOID"])
            return [{"order_id": "99"}]
        if url.endswith("/live_orders"):
            return {"orders": [] if posts else [dict(old)]}
        detail = dict(old)
        if identity in ("none", "client"):
            del detail["lastExecutionTime_r"]
        if identity == "client":
            detail["cOID"] = posts[0]
        if identity == "today":
            detail["lastExecutionTime_r"] = int(NOW.timestamp() * 1000)
        return detail

    monkeypatch.setattr(venue, "_request", reply)
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id="first")
    verified = identity in ("today", "client")
    assert ("first" in broker._ledger.get("settled_intents", {})) == verified
    if not verified:
        with pytest.raises(BrokerError):
            LiveBroker(venue, path, clock=lambda: NOW).submit_limit("SPY", "BUY", 1, 50, client_intent_id="next")
    assert posts == ["first"]
