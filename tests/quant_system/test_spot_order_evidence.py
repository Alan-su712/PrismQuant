"""离线核对现货查单归属、外部挂单消失及盈透未确认回执。"""

from datetime import datetime, timezone

import pytest

from quant_system.broker.base import BrokerError, OpenOrder, Position
from quant_system.broker.live_broker import LiveBroker
from quant_system.venues.binance_client import BinanceSpotClient
from quant_system.venues.bitget_client import BitgetSpotClient
from quant_system.venues.bybit_client import BybitSpotClient
from quant_system.venues.gateio_client import GateIOSpotClient
from quant_system.venues.ibkr_client import IBKRClient
from quant_system.venues.kucoin_client import KuCoinSpotClient
from quant_system.venues.okx_client import OKXSpotClient


NOW = datetime(2024, 1, 3, 15, tzinfo=timezone.utc)


@pytest.mark.parametrize("client", [BybitSpotClient, KuCoinSpotClient, GateIOSpotClient])
@pytest.mark.parametrize("case", ["empty", "incomplete", "malformed", "bad_row", "wrong_scope", "open"])
def test_spot_order_page_must_establish_complete_snapshot(tmp_path, monkeypatch, client, case):
    venue = client()
    posts = []
    monkeypatch.setattr(venue, "account_snapshot", lambda *args, **kw: ("demo", 100, {}))

    def post(*args, **kwargs):
        posts.append(1)
        raise BrokerError("blocked", "仅记录本地调用")

    def reply(method, *args, **kwargs):
        assert method == "GET"
        row = {"id": "1", "orderId": "1", "symbol": "BTCUSDT", "currency_pair": "BTC_USDT", "side": "buy",
               "qty": "1", "size": "1", "amount": "1", "orderStatus": "New", "price": "20", "status": "open"}
        items = {"malformed": {}, "bad_row": [None], "open": [row]}.get(case, [])
        if client is BybitSpotClient:
            return {"list": items, "category": "linear" if case == "wrong_scope" else "spot",
                    "nextPageCursor": "next" if case == "incomplete" else ""}
        if client is KuCoinSpotClient:
            return {"items": items, "currentPage": 2 if case == "wrong_scope" else 1,
                    "totalPage": 2 if case == "incomplete" else 1, "totalNum": len(items)}
        return [{"currency_pair": "BTC_USDT", "total": len(items) + int(case == "incomplete"),
                 "orders": items}] if case != "wrong_scope" else {}

    monkeypatch.setattr(venue, "place_limit", post)
    monkeypatch.setattr(venue, "_signed_request", reply)
    broker = LiveBroker(venue, tmp_path / "local.json", clock=lambda: NOW)
    with pytest.raises(BrokerError):
        broker.submit_limit("BTCUSDT", "BUY", 1, 20, client_intent_id="demo")
    assert len(posts) == int(case == "empty")
    if case == "open":
        assert [order.order_id for order in venue.open_orders(now=NOW)] == ["1"]


@pytest.mark.parametrize("reply", [
    [{}], [{"status": "Submitted"}], [{"text": "pending"}],
    [{"error": "rejected"}, {"orderId": 2}], [{"orderId": True}],
    [{"orderId": 2, "order_id": 3}], [{"orderId": 2, "error": "rejected"}],
    [{"id": "ambiguous"}], [{"error": "request timed out"}], {"error": "unknown"},
    [{"id": "ambiguous", "message": "margin warning"}],
])
def test_unconfirmed_ibkr_reply_blocks_second_post_after_restart(tmp_path, monkeypatch, reply):
    venue = IBKRClient(account_id="demo")
    posts = []
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    monkeypatch.setattr(venue, "resolve_conid", lambda symbol: 123)
    monkeypatch.setattr(venue, "_request", lambda method, *a, **kw: posts.append(method) or reply)
    for cid in ("first", "next"):
        broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: NOW)
        with pytest.raises(BrokerError):
            broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id=cid)
    assert posts == ["POST"] and broker.has_unresolved_intents()


@pytest.mark.parametrize("reply", [[{"error": "rejected"}], {"error": "rejected"}, [{"status": "Rejected"}]])
def test_explicit_ibkr_rejection_stays_definitive(monkeypatch, reply):
    venue = IBKRClient(account_id="demo")
    monkeypatch.setattr(venue, "resolve_conid", lambda symbol: 123)
    monkeypatch.setattr(venue, "_request", lambda *a, **kw: reply)
    with pytest.raises(BrokerError) as exc:
        venue.place_limit("SPY", "BUY", 1, 50)
    assert exc.value.category == "rejected"


SPOT = [
    (BinanceSpotClient, "orderId", "symbol", "BTCUSDT", {"status": "CANCELED", "executedQty": "0"}),
    (BybitSpotClient, "orderId", "symbol", "BTCUSDT", {"orderStatus": "Cancelled", "cumExecQty": "0"}),
    (OKXSpotClient, "ordId", "instId", "BTC-USDT", {"state": "canceled", "accFillSz": "0"}),
    (BitgetSpotClient, "orderId", "symbol", "BTCUSDT", {"status": "canceled", "baseVolume": "0"}),
    (GateIOSpotClient, "id", "currency_pair", "BTC_USDT", {"status": "cancelled", "filled_amount": "0"}),
    (KuCoinSpotClient, "id", "symbol", "BTC-USDT", {"isActive": False, "cancelExist": True, "dealSize": "0"}),
]


@pytest.mark.parametrize("client,oid,symbol,payload", [
    (BinanceSpotClient, "990011", "BTCUSDT", {"orderId": 990011, "status": "FILLED", "executedQty": "0.02"}),
    (BybitSpotClient, "byb-ord-99", "ETHUSDT", {"list": [{"orderStatus": "Filled", "cumExecQty": "0.5"}]}),
    (OKXSpotClient, "okx-202", "BTCUSDT", [{"ordId": "okx-202", "state": "filled", "accFillSz": "0.01"}]),
])
def test_incomplete_fill_receipt_cannot_confirm_identity(monkeypatch, client, oid, symbol, payload):
    venue = client()
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: payload)
    with pytest.raises(BrokerError):
        venue.get_order_status(oid, symbol=symbol)


def test_ibkr_legacy_status_without_identity_cannot_prove_a_fill(monkeypatch):
    venue = IBKRClient(account_id="demo")
    monkeypatch.setattr(venue, "_request", lambda *a, **kw: {"order_status": "Filled", "cum_fill": 2.0})
    with pytest.raises(BrokerError):
        venue.get_order_status("ib-2002", symbol="AAPL")


def _spot_payload(client, row):
    if client is BybitSpotClient:
        return {"list": [row]}
    return [row] if client in (OKXSpotClient, BitgetSpotClient) else row


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT[1:4])
def test_multiple_order_details_are_ambiguous(monkeypatch, client, id_key, sym_key, native, fields):
    venue = client()
    row = {id_key: "1", sym_key: native, **fields}
    rows = [row, {**row, id_key: "2"}]
    payload = {"list": rows} if client is BybitSpotClient else rows
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: payload)
    with pytest.raises(BrokerError):
        venue.get_order_status("1", symbol="BTCUSDT")


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT)
@pytest.mark.parametrize("case", ["no_cid", "wrong_cid", "no_symbol", "valid", "alias"])
def test_native_lookup_never_supplies_its_own_proof(monkeypatch, client, id_key, sym_key, native, fields, case):
    venue = client()
    cid_key = {
        BinanceSpotClient: "clientOrderId", BybitSpotClient: "orderLinkId",
        OKXSpotClient: "clOrdId", GateIOSpotClient: "text",
    }.get(client, "clientOid")
    row = {id_key: "1", sym_key: native, cid_key: "t-first" if client is GateIOSpotClient else "first", **fields}
    if case == "no_cid":
        del row[cid_key]
    elif case == "wrong_cid":
        row[cid_key] = "other"
    elif case == "no_symbol":
        del row[sym_key]
    elif case == "alias":
        row["price" if client is OKXSpotClient else "px"] = "20"
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: _spot_payload(client, row))
    if case in {"valid", "alias"}:
        result = venue.get_order_by_client_id("first", symbol="BTCUSDT")
        assert (result["order_id"], result["client_order_id"], result["symbol"]) == ("1", "first", "BTCUSDT")
        if case == "alias":
            assert result["limit_price"] == 20
    else:
        with pytest.raises(BrokerError):
            venue.get_order_by_client_id("first", symbol="BTCUSDT")


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", [
    case for case in SPOT if case[0] in (BinanceSpotClient, OKXSpotClient)
])
@pytest.mark.parametrize("prices", [{"price": "20"}, {"px": "20"}, {"price": "20", "px": "50"}])
def test_lookup_without_symbol_preserves_explicit_price(monkeypatch, client, id_key, sym_key, native, fields, prices):
    venue = client()
    key = "clientOrderId" if client is BinanceSpotClient else "clOrdId"
    row = {id_key: "1", sym_key: native, key: "first", **fields, **prices}
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: [row])
    if len(prices) == 2:
        with pytest.raises(BrokerError):
            venue.get_order_by_client_id("first")
    else:
        assert venue.get_order_by_client_id("first")["limit_price"] == 20


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT)
@pytest.mark.parametrize("case", ["wrong_id", "wrong_symbol", "no_id", "no_symbol", "valid",
                                  "side", "qty", "cid", "matching"])
def test_spot_detail_requires_order_and_symbol(tmp_path, monkeypatch, client, id_key, sym_key, native, fields, case):
    venue = client()
    row = {id_key: 1, sym_key: native, **fields}
    qty_key, cid_key = {
        BinanceSpotClient: ("origQty", "clientOrderId"), BybitSpotClient: ("qty", "orderLinkId"),
        OKXSpotClient: ("sz", "clOrdId"), BitgetSpotClient: ("size", "clientOid"),
        GateIOSpotClient: ("amount", "text"), KuCoinSpotClient: ("size", "clientOid"),
    }[client]
    if case == "wrong_id":
        row[id_key] = "2"
    elif case == "wrong_symbol":
        row[sym_key] = native.replace("BTC", "ETH")
    elif case == "no_id":
        del row[id_key]
    elif case == "no_symbol":
        del row[sym_key]
    elif case in {"side", "qty", "cid", "matching"}:
        row.update(side="sell" if case == "side" else "buy")
        row[qty_key] = "2" if case == "qty" else "1.00"
        row[cid_key] = ("t-" if client is GateIOSpotClient else "") + ("other" if case == "cid" else "first")
    payload = _spot_payload(client, row)
    posts = []
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: payload)
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: posts.append("POST") or str(len(posts)))
    path = tmp_path / "ledger.json"
    first = LiveBroker(venue, path, clock=lambda: NOW)
    first.submit_limit("BTCUSDT", "BUY", 1, 60, client_intent_id="first")
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    if case in {"valid", "matching"}:
        assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == "1"
    else:
        with pytest.raises(BrokerError):
            resumed.submit_limit("BTCUSDT", "BUY", 1, 60, client_intent_id="next")
        assert posts == ["POST"] and "1" in resumed._ledger["pending_orders"]


@pytest.mark.parametrize("observe", ["sync", "refresh_open_orders"])
@pytest.mark.parametrize("status,filled,seen", [
    ("UNKNOWN", 0, 0), ("FILLED", 1, 0), ("CANCELED", 0.25, 0),
    ("CANCELED", 0, 0.25), ("CANCELED", 0, 0), ("REPLACED", 0, 0),
])
def test_external_buy_disappearance_needs_zero_fill_proof(tmp_path, monkeypatch, observe, status, filled, seen):
    venue = BinanceSpotClient()
    orders = [OpenOrder("external", "BTCUSDT", "BUY", 1, seen, 60, "NEW", NOW)]
    posts = []
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "get_order_status", lambda account, oid, **kw: (status, filled) if oid == "external" else ("NEW", 0))
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: posts.append("POST") or "local")
    path = tmp_path / "ledger.json"
    getattr(LiveBroker(venue, path, clock=lambda: NOW), observe)()
    orders.clear()
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    if status == "CANCELED" and filled == seen == 0:
        assert resumed.submit_limit("ETHUSDT", "BUY", 1, 60, gross_cap_usd=100) == "local"
    else:
        with pytest.raises(BrokerError):
            resumed.submit_limit("ETHUSDT", "BUY", 1, 60, gross_cap_usd=100)
        assert not posts


def test_unknown_external_buy_preserves_protective_sale(tmp_path, monkeypatch):
    venue = BinanceSpotClient()
    orders = [OpenOrder("external", "BTCUSDT", "BUY", 1, 0, 60, "NEW", NOW)]
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {"ETHUSDT": Position("ETHUSDT", 1, 20)}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "get_order_status", lambda *a, **kw: ("UNKNOWN", 0))
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: "exit")
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: NOW)
    broker.sync()
    orders.clear()
    assert broker.submit_limit("ETHUSDT", "SELL", 1, 20, protective_exit=True) == "exit"


@pytest.mark.parametrize("side", ["BUY", " buy "])
def test_active_external_buy_counts_once_within_cap(tmp_path, monkeypatch, side):
    venue = BinanceSpotClient()
    orders = [OpenOrder("external", "BTCUSDT", side, 1, 0, 60, "NEW", NOW)]
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "get_order_status", lambda *a, **kw: ("NEW", 0))
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: "local")
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: NOW)
    with pytest.raises(BrokerError):
        broker.submit_limit("ETHUSDT", "BUY", 1, 41, gross_cap_usd=100)
    assert broker.submit_limit("ETHUSDT", "BUY", 1, 40, gross_cap_usd=100) == "local"


@pytest.mark.parametrize("local_side", ["BUY", "SELL"])
def test_cancellation_on_one_symbol_cannot_release_another_buy(tmp_path, monkeypatch, local_side):
    venue = BinanceSpotClient()
    path = tmp_path / "ledger.json"
    orders, posts = [], []
    holdings = {"BTCUSDT": Position("BTCUSDT", 1, 20)} if local_side == "SELL" else {}
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, holdings))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: {
        "orderId": 1, "symbol": "BTCUSDT", "status": "CANCELED", "executedQty": "0",
    })

    def place(account, symbol, side, qty, price, **kwargs):
        posts.append(symbol)
        orders.append(OpenOrder(str(len(posts)), symbol, side, qty, 0, price, "NEW", NOW))
        return str(len(posts))

    monkeypatch.setattr(venue, "place_limit", place)
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    broker.submit_limit("BTCUSDT", local_side, 1, 20, client_intent_id="first")
    orders[:] = [OpenOrder("1", "ETHUSDT", "BUY", 1, 0, 60, "NEW", NOW)]
    broker.refresh_open_orders()
    orders.clear()
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    with pytest.raises(BrokerError):
        resumed.submit_limit("LTCUSDT", "BUY", 1, 60, gross_cap_usd=100)
    assert posts == ["BTCUSDT"]


@pytest.mark.parametrize("change", [
    {"origQty": "2"}, {"origQty": None}, {"side": ""}, {"side": "SELL"}, {"clientOrderId": None}, {},
])
def test_spot_lost_receipt_needs_matching_order(tmp_path, monkeypatch, change):
    venue = BinanceSpotClient()
    row = {
        "orderId": 1, "symbol": "BTCUSDT", "side": "BUY", "clientOrderId": "first",
        "origQty": "1", "status": "CANCELED", "executedQty": "0", **change,
    }
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: row)
    posts = []

    def place(*args, **kwargs):
        posts.append("POST")
        raise TimeoutError

    monkeypatch.setattr(venue, "place_limit", place)
    path = tmp_path / "ledger.json"
    with pytest.raises(TimeoutError):
        LiveBroker(venue, path, clock=lambda: NOW).submit_limit("BTCUSDT", "BUY", 1, 60, client_intent_id="first")
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    if change:
        assert resumed.has_unresolved_intents()
        with pytest.raises(BrokerError):
            resumed.submit_limit("BTCUSDT", "BUY", 1, 60, client_intent_id="next")
    else:
        assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == "1"
    assert posts == ["POST"]


@pytest.mark.parametrize("change", [{"isActive": None}, {"cancelExist": "false"}, {"cancelExist": None}])
def test_kucoin_requires_explicit_order_flags(monkeypatch, change):
    venue = KuCoinSpotClient()
    row = {
        "id": "1", "symbol": "BTC-USDT", "isActive": False, "cancelExist": True,
        "clientOid": "first", "dealSize": "0", **change,
    }
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: row)
    with pytest.raises(BrokerError):
        venue.get_order_status("1", symbol="BTCUSDT")
    with pytest.raises(BrokerError):
        venue.get_order_by_client_id("first", symbol="BTCUSDT")


def test_external_buy_seen_before_local_reply_keeps_fill_floor(tmp_path, monkeypatch):
    venue = BinanceSpotClient()
    path = tmp_path / "ledger.json"
    orders, positions = [], {}
    result = ["CANCELED", 0]
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, positions.copy()))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "get_order_status", lambda *a, **kw: tuple(result))
    broker = LiveBroker(venue, path, clock=lambda: NOW)

    def place(*args, **kwargs):
        orders.append(OpenOrder("1", "BTCUSDT", "BUY", 1, 0.25, 60, "NEW", NOW))
        broker.refresh_open_orders()
        orders.clear()
        return "1"

    monkeypatch.setattr(venue, "place_limit", place)
    assert broker.submit_limit("BTCUSDT", "BUY", 1, 60, client_intent_id="first") == "1"
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    assert resumed.settled_order_id("first", "BTCUSDT", "BUY") is None
    assert resumed._ledger["pending_orders"]["1"]["last_filled"] == 0.25
    result[1] = 0.25
    positions["BTCUSDT"] = Position("BTCUSDT", 0.25, 60)
    resumed.sync()
    assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == "1"


@pytest.mark.parametrize("identity", [
    {}, {"orderId": "2", "ticker": "SPY"}, {"orderId": "1", "ticker": "QQQ"},
    {"orderId": "1", "ticker": "SPY", "symbol": "QQQ"}, {"orderId": "1", "ticker": "SPY"},
    {"orderId": "1", "ticker": "SPY", "status": "Filled"},
    {"orderId": "1", "ticker": "SPY", "filledQuantity": 1},
    {"orderId": "1", "ticker": "SPY", "filled": 1},
    {"orderId": "1", "ticker": "SPY", "side": "SELL"},
])
def test_ibkr_detail_needs_the_observed_identity(tmp_path, monkeypatch, identity):
    venue = IBKRClient(account_id="demo")
    orders = [OpenOrder("1", "SPY", "BUY", 1, 0, 60, "OPEN", NOW)]
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    detail = dict(acctId="demo", side="BUY", totalQuantity=1, price=60, order_status="Cancelled", cum_fill=0,
                  lastExecutionTime_r=int(NOW.timestamp() * 1000))
    monkeypatch.setattr(venue, "_request", lambda *a, **kw: {**detail, **identity})
    posts = []
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: posts.append("POST") or "3")
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: NOW)
    broker.sync()
    orders.clear()
    if identity == {"orderId": "1", "ticker": "SPY"}:
        assert broker.submit_limit("QQQ", "BUY", 1, 60, gross_cap_usd=100) == "3"
    else:
        with pytest.raises(BrokerError):
            broker.submit_limit("QQQ", "BUY", 1, 60, gross_cap_usd=100)
        assert not posts


@pytest.mark.parametrize("cid", ["first", "other", None])
def test_ibkr_lost_reply_cannot_adopt_similar_manual_order(tmp_path, monkeypatch, cid):
    venue = IBKRClient(account_id="demo")
    posts = []
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "resolve_conid", lambda symbol: 123)

    def response(method, path, **kwargs):
        if method == "POST":
            posts.append(method)
            return [{}]
        assert path == "/iserver/live_orders"
        return {"orders": [{
            "orderId": 1, "ticker": "SPY", "side": "BUY", "totalSize": 1, "filledQuantity": 0,
            "acctId": "demo", "conid": 123, "secType": "STK",
            "price": 50, "lastExecutionTime_r": int(NOW.timestamp() * 1000), "status": "Submitted", "cOID": cid,
        }] if posts else []}

    monkeypatch.setattr(venue, "_request", response)
    path = tmp_path / "ledger.json"
    with pytest.raises(BrokerError):
        LiveBroker(venue, path, clock=lambda: NOW).submit_limit("SPY", "BUY", 1, 50, client_intent_id="first")
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    assert broker.has_unresolved_intents() == (cid != "first")
    assert ("1" in broker._ledger["pending_orders"]) == (cid == "first")
    assert posts == ["POST"]


def test_local_buy_number_must_not_hide_other_symbols_observed_sell(tmp_path, monkeypatch):
    venue = BinanceSpotClient()
    path = tmp_path / "ledger.json"
    orders, posts = [], []
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {"ETHUSDT": Position("ETHUSDT", 1, 20)}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: {
        "orderId": 1, "symbol": "BTCUSDT", "status": "CANCELED", "executedQty": "0",
    })

    def place(account, symbol, side, qty, price, **kwargs):
        posts.append(symbol)
        orders.append(OpenOrder(str(len(posts)), symbol, side, qty, 0, price, "NEW", NOW))
        return str(len(posts))

    monkeypatch.setattr(venue, "place_limit", place)
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    broker.submit_limit("BTCUSDT", "BUY", 1, 20, client_intent_id="first")
    orders.append(OpenOrder("1", "ETHUSDT", "SELL", 1, 0, 20, "NEW", NOW))
    broker.refresh_open_orders()
    orders.clear()
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    with pytest.raises(BrokerError):
        resumed.submit_limit("ETHUSDT", "SELL", 1, 20, protective_exit=True)
    assert posts == ["BTCUSDT"]


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT[:5])
def test_partial_status_without_quantity_survives_old_zero_after_restart(
    tmp_path, monkeypatch, client, id_key, sym_key, native, fields, side,
):
    venue = client()
    path = tmp_path / "ledger.json"
    orders = [OpenOrder("1", "BTCUSDT", side, 1, 0, 60, "NEW", NOW)]
    holdings = {"BTCUSDT": Position("BTCUSDT", 1, 60)} if side == "SELL" else {}
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, holdings))
    identity = {id_key: "1", sym_key: native}
    row = {**identity, next(iter(fields)): "PARTIALLY_FILLED"}
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: _spot_payload(client, row))
    posts = []
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: posts.append("POST") or "2")
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    broker.sync()
    orders.clear()
    broker.sync()
    row.update(fields)
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    with pytest.raises(BrokerError):
        resumed.submit_limit("BTCUSDT" if side == "SELL" else "ETHUSDT", side, 1, 60, gross_cap_usd=100)
    assert not posts


@pytest.mark.parametrize("reply", [
    [{"sCode": "1"}, {"sCode": "0", "ordId": "1"}], [{"sCode": None}],
    [{"sCode": "1", "ordId": "1"}], [{"sCode": "1"}],
])
def test_okx_only_explicit_reject_can_clear_submission(tmp_path, monkeypatch, reply):
    venue = OKXSpotClient()
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    monkeypatch.setattr(venue, "_signed_request", lambda method, *a, **kw: reply if method == "POST" else [])
    path = tmp_path / "ledger.json"
    with pytest.raises(BrokerError):
        LiveBroker(venue, path, clock=lambda: NOW).submit_limit("BTCUSDT", "BUY", 1, 60, client_intent_id="first")
    assert LiveBroker(venue, path, clock=lambda: NOW).has_unresolved_intents() == (reply != [{"sCode": "1"}])


@pytest.mark.parametrize("case", ["rounded", "lost", "partial", "missing"])
def test_binance_actual_sent_size_and_initial_fill_survive_restart(tmp_path, monkeypatch, case):
    import json

    venue = BinanceSpotClient()
    path = tmp_path / "ledger.json"
    orders, posts = [], []
    rounded = case in {"rounded", "lost"}
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "get_symbol_filters", lambda symbol: {"step_size": 0.01, "tick_size": 0.01})
    monkeypatch.setattr(venue, "_record_spot_fill", lambda *a: None)

    persisted = []

    def response(method, endpoint, params):
        if method == "POST":
            posts.append(float(dict(params)["quantity"]))
            persisted.append(json.loads(path.read_text(encoding="utf-8"))["pending_intents"]["first"]["quantity"])
            if case == "lost":
                raise TimeoutError
            if rounded:
                orders.append(OpenOrder("1", "BTCUSDT", "BUY", 0.1, 0, 60, "NEW", NOW))
                return {"orderId": 1, "status": "NEW"}
            return {"orderId": 1, "status": "PARTIALLY_FILLED", "executedQty": "0.25" if case == "partial" else None}
        return {"orderId": 1, "symbol": "BTCUSDT", "origQty": "0.10" if rounded else "1", "side": "BUY",
                "clientOrderId": "first", "status": "CANCELED", "executedQty": "0"}

    monkeypatch.setattr(venue, "_signed_request", response)
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    if case == "lost":
        with pytest.raises(TimeoutError):
            broker.submit_limit("BTCUSDT", "BUY", 0.101, 60, client_intent_id="first")
    else:
        broker.submit_limit("BTCUSDT", "BUY", 0.101 if rounded else 1, 60, client_intent_id="first")
    assert posts == ([0.1] if rounded else [1.0])
    assert persisted == posts
    orders.clear()
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    resumed.sync()
    if rounded:
        assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == "1"
    else:
        assert resumed.settled_order_id("first", "BTCUSDT", "BUY") is None
        assert "BTCUSDT" in resumed.blocked_symbols("BUY")
        if case == "partial":
            assert resumed._ledger["pending_orders"]["1"]["last_filled"] == 0.25


@pytest.mark.parametrize("state", ["PartiallyFilledCanceled", "PartiallyFilled_Canceled"])
def test_bybit_partial_cancel_with_missing_amount_preserves_fill_evidence(monkeypatch, state):
    venue = BybitSpotClient()
    row = {"orderId": "1", "symbol": "BTCUSDT", "orderStatus": state}
    monkeypatch.setattr(venue, "_signed_request", lambda *args, **kwargs: {"list": [row]})
    assert venue.get_order_status("1", symbol="BTCUSDT") == ("PARTIALLY_FILLED", -1)
    row["cumExecQty"] = "0.5"
    assert venue.get_order_status("1", symbol="BTCUSDT") == ("CANCELED", 0.5)


def test_rounded_duplicate_is_stopped_at_wire_size(tmp_path, monkeypatch):
    venue = BinanceSpotClient()
    orders, posts = [], []
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, {}))
    monkeypatch.setattr(venue, "get_symbol_filters", lambda symbol: {"step_size": 0.01, "tick_size": 0.01})

    def response(method, path, params):
        assert method == "POST"
        posts.append(float(dict(params)["quantity"]))
        orders.append(OpenOrder(str(len(posts)), "BTCUSDT", "BUY", posts[-1], 0, 60, "NEW", NOW))
        return {"orderId": len(posts), "status": "NEW"}

    monkeypatch.setattr(venue, "_signed_request", response)
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: NOW)
    broker.submit_limit("BTCUSDT", "BUY", 0.101, 60, client_intent_id="one")
    with pytest.raises(BrokerError):
        broker.submit_limit("BTCUSDT", "BUY", 0.103, 60, client_intent_id="two")
    assert not broker.has_unresolved_intents()
    broker.submit_limit("BTCUSDT", "BUY", 0.111, 60, client_intent_id="three")
    assert posts == [0.10, 0.11]


@pytest.mark.parametrize("target", ["BTCUSDT", "ETHUSDT", "SOLUSDT"])
def test_same_id_different_external_sells_are_all_reserved(tmp_path, monkeypatch, target):
    venue = BinanceSpotClient()
    positions = {s: Position(s, 1, 20) for s in ("BTCUSDT", "ETHUSDT", "SOLUSDT")}
    orders = [OpenOrder("1", sym, "SELL", 1, 0, 20, "NEW", NOW) for sym in ("BTCUSDT", "ETHUSDT")]
    posts = []
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: list(orders))
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100, positions))
    monkeypatch.setattr(venue, "get_order_status", lambda *a, **kw: ("UNKNOWN", 0))
    monkeypatch.setattr(venue, "place_limit", lambda *a, **kw: posts.append("POST") or "3")
    path = tmp_path / "ledger.json"
    LiveBroker(venue, path, clock=lambda: NOW).sync()
    orders.clear()
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    if target == "SOLUSDT":
        assert resumed.submit_limit(target, "SELL", 1, 20, protective_exit=True) == "3"
    else:
        with pytest.raises(BrokerError):
            resumed.submit_limit(target, "SELL", 1, 20, protective_exit=True)
        assert not posts


@pytest.mark.parametrize("change", [{"side": "SELL"}, {"origQty": "2"}, {"origQty": True}])
def test_conflicting_binance_submission_cannot_be_reported_as_success(monkeypatch, change):
    venue = BinanceSpotClient()
    monkeypatch.setattr(venue, "get_symbol_filters", lambda *_: {"step_size": 0.01, "tick_size": 0.01})
    monkeypatch.setattr(venue, "_signed_request", lambda *_: {"orderId": 1, "symbol": "BTCUSDT",
                                                             "clientOrderId": "a", **change})
    with pytest.raises(BrokerError):
        venue.place_limit("BTCUSDT", "BUY", 1, 20, client_order_id="a")


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT)
@pytest.mark.parametrize("case", [
    "symbol", "side", "quantity", "cid", "partial", "partial_no_id",
    "more_than_sent", "lookup_overfill", "full_before_partial", "small_fill", "valid", "rounded", "timeout",
    "post_price", "post_type", "post_rejected", "post_negative", "post_boolean",
    "get_price", "get_type", "cid_price", "cid_type",
    "post_alias", "get_alias", "cid_alias", "post_conflict", "get_conflict", "cid_conflict",
    "cid_matching_alias", "cid_matching_pair",
])
def test_spot_post_evidence_survives_cid_lookup_and_restart(
    tmp_path, monkeypatch, client, id_key, sym_key, native, fields, case,
):
    """首单身份冲突或已经出现成交证据时，旧撤零回报不可证明能安全重发。"""
    import json

    venue = client()
    path = tmp_path / "ledger.json"
    holdings = {}
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100., holdings))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    if client is BinanceSpotClient:
        monkeypatch.setattr(venue, "get_symbol_filters", lambda _: {"step_size": 0.000001, "tick_size": 0.01})
    if hasattr(venue, "_record_spot_fill"):
        monkeypatch.setattr(venue, "_record_spot_fill", lambda *a, **kw: None)
    qty_key, cid_key = {
        BinanceSpotClient: ("origQty", "clientOrderId"), BybitSpotClient: ("qty", "orderLinkId"),
        OKXSpotClient: ("sz", "clOrdId"), BitgetSpotClient: ("size", "clientOid"),
        GateIOSpotClient: ("amount", "text"), KuCoinSpotClient: ("size", "clientOid"),
    }[client]
    fill_key = list(fields)[-1]
    type_key = {BybitSpotClient: "orderType", BitgetSpotClient: "orderType", OKXSpotClient: "ordType"}.get(client, "type")
    price_key = "px" if client is OKXSpotClient else "price"
    sent, persisted = [], []
    lookups = []
    qty = 0.1000009 if case == "rounded" else 1.

    def response(method, path_arg, *args, **kwargs):
        if method == "POST":
            body = dict(args[0]) if args else kwargs.get("body", kwargs.get("json_body"))
            sent.append(float(body["quantity" if client is BinanceSpotClient else qty_key]))
            pending = json.loads(path.read_text(encoding="utf-8"))["pending_intents"]
            persisted.append(pending["first" if len(sent) == 1 else "next"]["quantity"])
            if (case == "timeout" or case.startswith("cid_")) and len(sent) == 1:
                raise TimeoutError
        cid = "first" if len(sent) == 1 else "next"
        row = {sym_key: native, "side": "buy", qty_key: str(sent[-1]),
               cid_key: f"t-{cid}" if client is GateIOSpotClient else cid, type_key: "limit", price_key: "20"}
        if len(sent) == 1 and case.startswith(("post_" if method == "POST" else ("get_", "cid_"))):
            if case.endswith("_price"):
                row[price_key] = "50"
            elif case.endswith("_type"):
                row[type_key] = "market"
            elif case.endswith(("_alias", "_conflict", "_pair")):
                alias = "price" if price_key == "px" else "px"
                row[alias] = "20.00" if "matching" in case else "50"
                if case.endswith("_alias"):
                    del row[price_key]
        if method == "POST":
            order_key = "orderId" if client is KuCoinSpotClient else id_key
            row[order_key] = str(len(sent))
            if client is OKXSpotClient:
                row["sCode"] = "0"
            if len(sent) == 1:
                row.update({
                    "symbol": {sym_key: native.replace("BTC", "ETH")},
                    "side": {"side": "sell"}, "quantity": {qty_key: "2"}, "cid": {cid_key: "other"},
                    "partial": {fill_key: "0.25"}, "partial_no_id": {fill_key: "0.25"},
                    "more_than_sent": {fill_key: "1.25"},
                    "post_negative": {fill_key: "-1"}, "post_boolean": {fill_key: True},
                    "post_rejected": {"status" if client is KuCoinSpotClient else next(iter(fields)): "REJECTED"},
                }.get(case, {}))
                if case == "partial_no_id":
                    del row[order_key]
                if case == "full_before_partial":
                    if client is KuCoinSpotClient:
                        row.update(isActive=False, cancelExist=False)
                    else:
                        row[next(iter(fields))] = "closed" if client is GateIOSpotClient else "filled"
                    holdings["BTCUSDT"] = Position("BTCUSDT", 0.25, 20.)
            return [row] if client is OKXSpotClient else row
        lookups.append(cid)
        row.update({id_key: str(len(sent)), **fields})
        if case == "lookup_overfill" and len(lookups) == 1:
            row[fill_key] = "1.25"
        if case == "small_fill":
            row[fill_key] = "0.00000001"
        if case == "full_before_partial":
            row[fill_key] = "0.25"
        return _spot_payload(client, row)

    monkeypatch.setattr(venue, "_signed_request", response)
    first = LiveBroker(venue, path, clock=lambda: NOW)
    error = None
    try:
        first.submit_limit("BTCUSDT", "BUY", qty, 20, client_intent_id="first")
    except (BrokerError, TimeoutError) as exc:
        error = exc
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    if case in {"valid", "rounded", "timeout", "cid_matching_alias", "cid_matching_pair"}:
        if case in {"valid", "rounded"}:
            assert error is None
        resumed.sync()
        assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == "1"
        assert resumed.submit_limit("BTCUSDT", "BUY", qty, 20, client_intent_id="next") == "2"
        assert sent == persisted == [0.1 if case == "rounded" else 1.] * 2
    else:
        with pytest.raises(BrokerError):
            resumed.submit_limit("BTCUSDT", "BUY", qty, 20, client_intent_id="next")
        assert sent == persisted == [1.] and resumed.settled_order_id("first", "BTCUSDT", "BUY") is None
        if case == "small_fill":
            holdings["BTCUSDT"] = Position("BTCUSDT", 1e-8, 20.)
            resumed.sync()
            assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == "1"
            assert json.loads(path.read_text(encoding="utf-8"))["positions"]["BTCUSDT"] == 1e-8
        if case in {"symbol", "side", "quantity", "cid"} or case.startswith("post_"):
            assert isinstance(error, BrokerError)


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT)
@pytest.mark.parametrize("side", ["BUY", "SELL"])
def test_wire_limit_never_crosses_requested_boundary(tmp_path, monkeypatch, client, id_key, sym_key, native, fields, side):
    """金额上限、账本和场馆请求使用同一份规整结果。"""
    import json

    venue = client()
    path = tmp_path / "ledger.json"
    holdings = {"BTCUSDT": Position("BTCUSDT", 1., 20)} if side == "SELL" else {}
    orders, posts = [], []
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100., holdings))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **k: list(orders))
    if client is BinanceSpotClient:
        monkeypatch.setattr(venue, "get_symbol_filters", lambda _: {"step_size": 0.01, "tick_size": 0.1})
    qty_key = {BinanceSpotClient: "quantity", BybitSpotClient: "qty", OKXSpotClient: "sz",
               GateIOSpotClient: "amount"}.get(client, "size")
    request_price = 20.0060009 if side == "BUY" else 20.0030001
    expected = (20.0 if side == "BUY" else 20.1) if client is BinanceSpotClient else (
        20.006 if side == "BUY" else 20.003001)

    def post(method, api, *args, **kw):
        assert method == "POST"
        body = dict(args[0]) if args else kw.get("body", kw.get("json_body"))
        qty, price = float(body[qty_key]), float(body["px" if client is OKXSpotClient else "price"])
        rec = json.loads(path.read_text(encoding="utf-8"))["pending_intents"]["first"]
        posts.append((qty, price, rec["quantity"], rec["limit_price"]))
        orders.append(OpenOrder("1", "BTCUSDT", side, qty, 0, price, "NEW", NOW))
        if client is OKXSpotClient:
            return [{"ordId": "1", "sCode": "0"}]
        return {"id" if client is GateIOSpotClient else "orderId": "1"}

    monkeypatch.setattr(venue, "_signed_request", post)
    broker = LiveBroker(venue, path, clock=lambda: NOW)
    # 略低于真实金额须拒绝且不能发送，刚好相等必须通过。
    if side == "BUY":
        with pytest.raises(BrokerError):
            broker.submit_limit("BTCUSDT", side, 0.1000009, request_price, gross_cap_usd=expected / 10 - 1e-6)
        assert not posts
    assert broker.submit_limit("BTCUSDT", side, 0.1000009, request_price, client_intent_id="first",
                               gross_cap_usd=round(expected / 10, 8)) == "1"
    assert posts == [(0.1, expected, 0.1, expected)]
    retry = LiveBroker(venue, path, clock=lambda: NOW)
    with pytest.raises(BrokerError):
        retry.submit_limit("BTCUSDT", side, 0.1000001, request_price, client_intent_id="second")
    assert len(posts) == 1


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT)
def test_tiny_request_never_rounded_up(monkeypatch, client, id_key, sym_key, native, fields):
    venue = client()
    if client is BinanceSpotClient:
        monkeypatch.setattr(venue, "get_symbol_filters", lambda _: {"step_size": 0.00000001})
    posts = []
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **k: posts.append(1) or {})
    with pytest.raises(BrokerError):
        venue.place_limit("BTCUSDT", "BUY", 0.000000009, 20.)
    assert not posts


@pytest.mark.parametrize("client,reply", [
    (BinanceSpotClient, {"balances": [{"asset": "BTC", "free": "0.00000001"}]}),
    (BybitSpotClient, {"list": [{"coin": [{"coin": "BTC", "walletBalance": "0.00000001", "avgPrice": "20"}]}]}),
    (OKXSpotClient, [{"details": [{"ccy": "BTC", "cashBal": "0.00000001"}]}]),
])
def test_smallest_spot_position_is_visible(tmp_path, monkeypatch, client, reply):
    venue = client() if client is OKXSpotClient else client(cost_basis_path=tmp_path / "demo.json")
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: reply)
    if client is BinanceSpotClient:
        monkeypatch.setattr(venue, "_reconcile_cost_from_my_trades", lambda *a: 0.)
    assert venue.account_snapshot()[2]["BTCUSDT"].quantity == 1e-8


def test_filter_change_between_risk_check_and_submission_cannot_change_amount(tmp_path, monkeypatch):
    venue = BinanceSpotClient()
    posts = []
    filters = iter([{"step_size": 0.01}, {"step_size": 0.1}])
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100., {}))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    monkeypatch.setattr(venue, "get_symbol_filters", lambda _: next(filters))
    monkeypatch.setattr(venue, "_signed_request", lambda *a, **kw: posts.append(1) or {})
    broker = LiveBroker(venue, tmp_path / "ledger.json", clock=lambda: NOW)
    with pytest.raises(BrokerError):
        broker.submit_limit("BTCUSDT", "BUY", 0.11, 20.)
    assert not posts and not broker.has_unresolved_intents()


@pytest.mark.parametrize("client,id_key,sym_key,native,fields", SPOT)
@pytest.mark.parametrize("timeout", [False, True])
@pytest.mark.parametrize("status,filled,settles", [
    ("FILLED", .25, False), ("FILLED", 0., False), ("FILLED", 1., True), ("CANCELED", .25, True),
])
def test_full_status_must_match_original_quantity_even_after_restart(
    tmp_path, monkeypatch, client, id_key, sym_key, native, fields, timeout, status, filled, settles,
):
    """全成与部分数量矛盾时，后续普通撤单回报和同量到账都不能自动消除冲突。"""
    venue = client()
    path = tmp_path / "ledger.json"
    holdings, calls = {}, []
    monkeypatch.setattr(venue, "account_snapshot", lambda account: ("demo", 100., holdings))
    monkeypatch.setattr(venue, "open_orders", lambda *a, **kw: [])
    if client is BinanceSpotClient:
        monkeypatch.setattr(venue, "get_symbol_filters", lambda _: {"step_size": .000001})
    if hasattr(venue, "_record_spot_fill"):
        monkeypatch.setattr(venue, "_record_spot_fill", lambda *a, **kw: None)
    qty_key, cid_key = {
        BinanceSpotClient: ("origQty", "clientOrderId"), BybitSpotClient: ("qty", "orderLinkId"),
        OKXSpotClient: ("sz", "clOrdId"), BitgetSpotClient: ("size", "clientOid"),
        GateIOSpotClient: ("amount", "text"), KuCoinSpotClient: ("size", "clientOid"),
    }[client]

    def reply(method, *args, **kw):
        calls.append(method)
        if method == "POST":
            holdings["BTCUSDT"] = Position("BTCUSDT", filled or 1., 20.)
            if timeout:
                raise TimeoutError
            if client is OKXSpotClient:
                return [{"ordId": "1", "sCode": "0"}]
            return {"id" if client is GateIOSpotClient else "orderId": "1"}
        row = {id_key: "1", sym_key: native, "side": "buy", qty_key: "1",
               cid_key: "t-first" if client is GateIOSpotClient else "first", **fields}
        row[list(fields)[-1]] = str(filled if calls.count("GET") == 1 else filled or 1.)
        if status == "FILLED" and calls.count("GET") == 1:
            if client is KuCoinSpotClient:
                row["cancelExist"] = False
            else:
                row[next(iter(fields))] = "closed" if client is GateIOSpotClient else "filled"
        return _spot_payload(client, row)

    monkeypatch.setattr(venue, "_signed_request", reply)
    first = LiveBroker(venue, path, clock=lambda: NOW)
    if timeout:
        with pytest.raises(TimeoutError):
            first.submit_limit("BTCUSDT", "BUY", 1., 20., client_intent_id="first")
    else:
        first.submit_limit("BTCUSDT", "BUY", 1., 20., client_intent_id="first")
    assert calls[:2] == ["POST", "GET"]
    resumed = LiveBroker(venue, path, clock=lambda: NOW)
    resumed.sync()
    assert resumed.settled_order_id("first", "BTCUSDT", "BUY") == ("1" if settles else None)
    if not settles:
        with pytest.raises(BrokerError):
            resumed.submit_limit("BTCUSDT", "BUY", 1., 20., client_intent_id="next")
        assert calls.count("POST") == 1


@pytest.mark.parametrize("first,held,allowed", [
    ({"ticker": "QQQ"}, 0., False), ({"symbol": "QQQ"}, 0., False),
    ({"ticker": "SPY", "symbol": "QQQ"}, 0., False),
    ({"side": "SELL"}, 0., False), ({"cOID": "other"}, 0., False),
    ({"acctId": "other"}, 0., False), ({"conid": 456}, 0., False),
    ({"totalQuantity": 2}, 0., False), ({"quantity": 2}, 0., False), ({"totalSize": 2}, 0., False),
    ({"order_status": "Filled", "cum_fill": 1}, 0., False), ({"status": "Filled"}, 0., False),
    ({"status": "Filled", "cum_fill": .25}, .25, False),
    ({"order_status": "Submitted", "filledQuantity": .25}, 0., False),
    ({"filled": .25}, 0., False), ({"cum_fill": 0., "filledQuantity": .25}, 0., False),
    ({"status": "PartiallyFilled"}, 0., False), ({"status": "Filled", "order_status": "Submitted"}, 0., False),
    ({}, 0., True),
    ({"ticker": "SPY", "side": "BUY", "cOID": "first", "totalQuantity": 1}, 0., True),
    ({"status": "Filled", "cum_fill": 1}, 1., True),
    ({"order_status": "Submitted", "filledQuantity": .25}, .25, True),
])
def test_ibkr_initial_evidence_survives_later_detail_and_restart(tmp_path, monkeypatch, first, held, allowed):
    venue = IBKRClient(account_id="demo")
    holdings, posts = {}, []
    path = tmp_path / "ledger.json"
    monkeypatch.setattr(venue, "account_snapshot", lambda *_: ("demo", 100., holdings))
    monkeypatch.setattr(venue, "resolve_conid", lambda _: 123)

    def reply(method, url, **kw):
        if method == "POST":
            posts.append(kw["json_body"]["orders"][0]["cOID"])
            if held:
                holdings["SPY"] = Position("SPY", held, 20.)
            return [dict(orderId=len(posts), **(first if len(posts) == 1 else {}))]
        if url == "/iserver/live_orders":
            return {"orders": []}
        return dict(orderId=len(posts), ticker="SPY", side="BUY", totalQuantity=1,
                    acctId="demo", conid=123, secType="STK", price=20., cOID=posts[-1],
                    order_status="Filled" if held == 1 else "Cancelled", cum_fill=held if len(posts) == 1 else 0.)

    monkeypatch.setattr(venue, "_request", reply)
    for cid in ("first", "next"):
        broker = LiveBroker(venue, path, clock=lambda: NOW)
        try:
            broker.submit_limit("SPY", "BUY", 1., 20., client_intent_id=cid)
        except BrokerError:
            assert not allowed
    assert posts == (["first", "next"] if allowed else ["first"])
    assert broker.settled_order_id("first", "SPY", "BUY") == ("1" if allowed else None)
