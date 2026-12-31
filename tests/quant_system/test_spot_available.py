"""现货买卖只能使用本次对账的可用资金或可售数量，保留冻结资产的总敞口。"""

from datetime import datetime, timezone

import pytest

from quant_system.broker.base import BrokerError, OpenOrder
from quant_system.broker.live_broker import LiveBroker
from quant_system.venues.binance_client import BinanceSpotClient
from quant_system.venues.bitget_client import BitgetSpotClient
from quant_system.venues.bybit_client import BybitSpotClient
from quant_system.venues.gateio_client import GateIOSpotClient
from quant_system.venues.kucoin_client import KuCoinSpotClient
from quant_system.venues.okx_client import OKXSpotClient


@pytest.fixture(params=[BinanceSpotClient, BitgetSpotClient, BybitSpotClient, GateIOSpotClient, KuCoinSpotClient, OKXSpotClient])
def wallet(request, tmp_path, monkeypatch):
    cls = request.param
    client = cls(cost_basis_path=tmp_path / "basis.json") if cls in {BinanceSpotClient, BybitSpotClient} else cls()
    cash = {"asset": "USDT", "coin": "USDT", "currency": "USDT", "ccy": "USDT",
            "free": "20", "available": "20", "availBal": "20", "locked": "80", "holds": "80", "frozen": "80",
            "cashBal": "100", "balance": "100", "walletBalance": "100", "type": "trade"}
    token = {"asset": "BTC", "coin": "BTC", "currency": "BTC", "ccy": "BTC",
             "free": "0.3", "available": "0.3", "availBal": "0.3", "locked": "0.7", "holds": "0.7", "frozen": "0.7",
             "cashBal": "1", "balance": "1", "walletBalance": "1", "type": "trade", "avgPrice": "20"}
    rows = [cash, token]
    if cls is BitgetSpotClient:
        for row in rows:
            row.pop("locked")
    data = {BinanceSpotClient: {"accountType": "SPOT", "balances": rows}, OKXSpotClient: [{"details": rows}],
            BybitSpotClient: {"list": [{"accountType": "UNIFIED", "coin": rows}]}}.get(cls, rows)
    posts = []
    orders = []

    def transport(method, path, *args, **kwargs):
        if method == "POST":
            posts.append(path)
            raise BrokerError("blocked", "已到达内存替身")
        assert method == "GET"
        return data

    monkeypatch.setattr(client, "_signed_request", transport)
    monkeypatch.setattr(client, "quotes", lambda *args, **kwargs: {})
    monkeypatch.setattr(client, "open_orders", lambda *args, **kwargs: list(orders))
    if cls is BinanceSpotClient:
        monkeypatch.setattr(client, "get_symbol_filters", lambda *a: {})
        monkeypatch.setattr(client, "_reconcile_cost_from_my_trades", lambda *a: 20.0)
    return client, rows, orders, posts


@pytest.mark.parametrize("side,quantity,case,allowed", [
    ("BUY", 1, "exact", True), ("BUY", 1.000001, "too_much", False),
    ("BUY", 1, "missing", False), ("BUY", 1, "duplicate", False), ("BUY", 1, "bad", False),
    ("BUY", 1, "foreign", False), ("BUY", 1, "round_up", False), ("BUY", 1, "reserved", True),
    ("SELL", 0.3, "exact", True), ("SELL", 0.300001, "too_much", False),
    ("SELL", 1, "all", False), ("SELL", 0.2, "bad", False), ("SELL", 0.2, "duplicate", False),
])
def test_available_before_submit(wallet, tmp_path, side, quantity, case, allowed):
    venue, rows, orders, posts = wallet
    if side == "BUY":
        rows.pop()
    if case == "missing":
        rows.clear()
    elif case == "foreign":
        rows[0].update(asset="USDC", coin="USDC", currency="USDC", ccy="USDC", avgPrice="1")
    elif case == "duplicate":
        rows.append(dict(rows[-1]))
    elif case == "bad":
        rows[-1].update(free="bad", available="bad", availBal="bad", walletBalance="bad")
    elif case == "round_up":
        rows[0].update(free="19.99999999", available="19.99999999", availBal="19.99999999",
                       locked="80.00000001", holds="80.00000001", frozen="80.00000001")
        if isinstance(venue, BitgetSpotClient):
            rows[0].pop("locked")
    elif case == "reserved":
        orders.append(OpenOrder("active", "ETHUSDT", "BUY", 4, 0, 20, "OPEN", datetime.now(timezone.utc)))
    broker = LiveBroker(venue, tmp_path / "local.json")
    if case == "reserved":
        broker.sync()
        assert broker.available_cash() == 20
    with pytest.raises(BrokerError):
        broker.submit_limit("BTCUSDT", side, quantity, 20, gross_cap_usd=100, client_intent_id="demo")
    assert bool(posts) is allowed
    if side == "SELL" and case == "exact":
        assert broker.positions()["BTCUSDT"].quantity == 1


@pytest.mark.parametrize("cls,key", [
    (BybitSpotClient, "category"), (BybitSpotClient, "nextPageCursor"),
    (KuCoinSpotClient, "totalNum"), (KuCoinSpotClient, "totalPage"), (KuCoinSpotClient, "currentPage"),
    (GateIOSpotClient, "currency_pair"), (GateIOSpotClient, "total"),
])
def test_page_needs_explicit_identity_and_completeness(cls, key, monkeypatch):
    client = cls()
    data = {"list": [], "category": "spot", "nextPageCursor": "", "currentPage": 1, "totalPage": 1, "totalNum": 0,
            "items": [], "orders": [], "currency_pair": "BTC_USDT", "total": 0}
    data.pop(key)
    monkeypatch.setattr(client, "_signed_request", lambda *a, **kw: [data] if cls is GateIOSpotClient else data)
    with pytest.raises(BrokerError):
        client.open_orders()


@pytest.mark.parametrize("count", [0, 1, 99, 100])
def test_gate_full_page_does_not_prove_completion(monkeypatch, count):
    client = GateIOSpotClient()

    def response(method, path, *, params):
        assert method == "GET" and params == {"page": 1, "limit": 100}
        rows = [{"id": str(i), "currency_pair": "BTC_USDT", "amount": "1", "side": "sell"} for i in range(count)]
        return [{"currency_pair": "BTC_USDT", "total": count, "orders": rows}] if rows else []

    monkeypatch.setattr(client, "_signed_request", response)
    if count == 100:
        with pytest.raises(BrokerError):
            client.open_orders()
    else:
        assert len(client.open_orders()) == count


@pytest.mark.parametrize("cls", [OKXSpotClient, BitgetSpotClient])
@pytest.mark.parametrize("count", [0, 99, 100])
def test_spot_open_order_full_page_is_not_complete(monkeypatch, cls, count):
    venue = cls()
    rows = [{"ordId": str(i + 1), "orderId": str(i + 1), "instId": "BTC-USDT", "symbol": "BTCUSDT",
             "side": "buy", "sz": "1", "size": "1", "status": "live", "state": "live"} for i in range(count)]
    monkeypatch.setattr(venue, "_signed_request", lambda *args, **kwargs: rows)
    if count == 100:
        with pytest.raises(BrokerError):
            venue.open_orders()
    else:
        assert len(venue.open_orders()) == count


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("short", [False, True])
def test_spot_balance_must_not_round_up(wallet, tmp_path, side, short):
    venue, rows, _, posts = wallet
    if side == "BUY":
        rows.pop()
        qty, free, frozen = 1, "19.9999999999999999", "80.0000000000000001"
    else:
        qty, free, frozen = 0.3, "0.29999999999999999", "0.70000000000000001"
    if short:
        rows[-1].update(free=free, available=free, availBal=free, frozen=frozen, holds=frozen)
        if "locked" in rows[-1]:
            rows[-1]["locked"] = frozen
    with pytest.raises(BrokerError):
        LiveBroker(venue, tmp_path / "local.json").submit_limit(
            "BTCUSDT", side, qty, 20, gross_cap_usd=100, client_intent_id="demo")
    assert bool(posts) is not short


@pytest.mark.parametrize("enough", [False, True])
def test_available_after_pending_reservation_must_not_round_up(tmp_path, monkeypatch, enough):
    venue = BinanceSpotClient(cost_basis_path=tmp_path / "basis.json")
    monkeypatch.setattr(venue, "get_symbol_filters", lambda *_: {})
    sent = []

    def transport(method, path, *args, **kwargs):
        if method == "POST":
            sent.append(True)
            return {"orderId": len(sent), "status": "NEW"}
        if path.endswith("/account"):
            cash = "100010.000008" if enough else "100010.000007"
            return {"accountType": "SPOT", "balances": [{"asset": "USDT", "free": cash, "locked": "0"}]}
        if path.endswith("/openOrders"):
            return []
        assert path.endswith("/order")
        return {"symbol": "BTCUSDT", "orderId": 1, "status": "NEW", "origQty": "5.000001",
                "side": "BUY", "price": "2.000001", "executedQty": "0"}

    monkeypatch.setattr(venue, "_signed_request", transport)
    broker = LiveBroker(venue, tmp_path / "orders.json")
    # 首单仍在途，场内空列表还未体现占款，按实际委托额 10.000007000001 扣减。
    broker.submit_limit("BTCUSDT", "BUY", 5.000001, 2.000001, gross_cap_usd=110000, client_intent_id="first")
    try:
        broker.submit_limit("ETHUSDT", "BUY", 100, 1000, gross_cap_usd=110000, client_intent_id="second")
    except BrokerError:
        pass
    assert len(sent) == (2 if enough else 1)


@pytest.mark.parametrize("cls", [BinanceSpotClient, OKXSpotClient, BitgetSpotClient])
@pytest.mark.parametrize("case", ["empty", "missing", "object", "bad_row", "not_row", "partial", "side", "quantity",
                                   "missing_code", "wrong_track", "derivative", "valid"])
def test_open_orders_require_an_explicit_list_and_identifiable_rows(cls, case, tmp_path, monkeypatch):
    # 只替换底层收发，覆盖解包时把缺失字段或损坏的行吞成空列表的风险。
    cash = {"asset": "USDT", "coin": "USDT", "ccy": "USDT", "free": "100", "locked": "0",
            "available": "100", "frozen": "0", "availBal": "100", "cashBal": "100"}
    row = {"orderId": "1", "ordId": "1", "symbol": "BTCUSDT", "instId": "BTC-USDT", "side": "BUY",
           "origQty": "1", "size": "1", "sz": "1", "baseVolume": "0", "accFillSz": "0", "executedQty": "0",
           "price": "1", "px": "1", "state": "live", "status": "NEW"}
    if case == "side":
        row.pop("side")
    if case == "quantity":
        row.update(size="?", sz="?", origQty="?")
    if case == "wrong_track":
        row.update(instType="SWAP", category="linear")
    if case == "derivative":
        row.update(symbol="BTC-USDT-SWAP", instId="BTC-USDT-SWAP")
    orders = {"empty": [], "missing": {}, "object": {}, "bad_row": [{}], "not_row": [None],
              "partial": [{"orderId": "1"}]}.get(case, [row])
    sent = []

    def transport(method, url, *_):
        if method == "POST":
            sent.append(True)
            raise BrokerError("blocked", "已到达内存替身")
        assert method == "GET"
        pending = "order" in url.lower()
        if cls is BinanceSpotClient:
            if pending and case == "missing_code":
                return {"data": []}
            return orders if pending else {"accountType": "SPOT", "balances": [cash]}
        code = "0" if cls is OKXSpotClient else "00000"
        if pending and case == "missing":
            return {"code": code}
        if pending and case == "missing_code":
            return {"data": []}
        balances = [{"details": [cash]}] if cls is OKXSpotClient else [cash]
        return {"code": code, "data": orders if pending else balances}

    options = {"transport": transport, "api_key": "YOUR_API_KEY_HERE", "api_secret": "YOUR_API_SECRET_HERE"}
    if cls is BinanceSpotClient:
        options["cost_basis_path"] = tmp_path / "basis.json"
    else:
        options["passphrase"] = "YOUR_PASSPHRASE_HERE"
    venue = cls(**options)
    if cls is BinanceSpotClient:
        monkeypatch.setattr(venue, "get_symbol_filters", lambda *_: {})
    if case == "valid":
        assert [o.order_id for o in venue.open_orders()] == ["1"]
    with pytest.raises(BrokerError):
        LiveBroker(venue, tmp_path / "local.json").submit_limit(
            "ETHUSDT", "BUY", 1, 20, gross_cap_usd=100, client_intent_id="demo")
    assert bool(sent) == (case in {"empty", "valid"})
