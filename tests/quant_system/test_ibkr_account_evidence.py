"""仅用合成回包复核盈透美股身份、时间、资产与实际发送边界。"""

from datetime import datetime, timezone

import pytest

from quant_system.broker.base import BrokerError
from quant_system.broker.live_broker import LiveBroker
from quant_system.config import Settings
from quant_system.risk.gate import Approved, OrderIntent, RiskState, check_order
from quant_system.venues.ibkr_client import IBKRClient

NOW = datetime(2026, 11, 19, 15, 30, tzinfo=timezone.utc)
MS = int(NOW.timestamp() * 1000)


@pytest.fixture
def portal(monkeypatch):
    client = IBKRClient(account_id="demo", clock=lambda: NOW, transport=lambda *a: pytest.fail("禁止联网"))
    contract = {"isUS": True, "conid": 123}
    row = {"acctId": "demo", "assetClass": "STK", "currency": "USD", "ticker": "SPY",
           "conid": 123, "position": 1, "avgPrice": 15, "mktValue": 15}
    funds = {"amount": 100, "currency": "USD", "acctId": "demo"}
    quote = {"conid": 123, "conidEx": "123", "55": "SPY", "31": "100", "84": "99.98",
             "86": "100.02", "_updated": MS, "6509": "RpB"}
    data = {
        "/iserver/auth/status": {"authenticated": True},
        "/portfolio/demo/summary": {"accountId": "demo", "availablefunds": funds},
        "/portfolio/demo/positions/0": [row],
        "/trsrv/stocks": {"SPY": [{"assetClass": "STK", "contracts": [contract]}]},
        "/iserver/marketdata/snapshot": [quote],
        "/iserver/live_orders": {"orders": []},
    }
    posts = []

    def reply(method, path, **kwargs):
        if method == "POST":
            posts.append(kwargs["json_body"]["orders"][0]["conid"])
            raise BrokerError("blocked", "已记录本地调用")
        assert method == "GET"
        return data[path]

    monkeypatch.setattr(client, "_request", reply)
    return client, data, posts


@pytest.mark.parametrize("case", [
    "valid", "contradiction", "wrong_contract", "wrong_symbol", "wrong_field", "old", "future",
    "missing_time", "invalid_time", "fractional_time", "missing_status", "delayed", "frozen", "no_access",
    "missing_contract", "non_integral", "duplicate", "missing_trade",
])
def test_quote_provenance_precedes_risk_gate(portal, case):
    client, data, _ = portal
    rows = data["/iserver/marketdata/snapshot"]
    row = rows[0]
    changes = {
        "contradiction": {"conidEx": "456"}, "wrong_contract": {"conid": 456, "conidEx": "456"},
        "wrong_symbol": {"symbol": "QQQ"}, "wrong_field": {"55": "QQQ"},
        "old": {"_updated": MS - 3600000}, "future": {"_updated": MS + 1},
        "invalid_time": {"_updated": "unknown"}, "fractional_time": {"_updated": MS + 0.5},
        "non_integral": {"conid": 123.5}, "delayed": {"6509": "D"}, "frozen": {"6509": "Z"},
        "no_access": {"6509": "N"},
    }
    row.update(changes.get(case, {}))
    for condition, key in (("missing_time", "_updated"), ("missing_status", "6509"), ("missing_contract", "conid")):
        if case == condition:
            del row[key]
    if case == "duplicate":
        rows.append(dict(row, **{"31": "200"}))
    if case == "missing_trade":
        del row["31"]
    quotes = client.quotes(["SPY"])
    if case == "missing_trade":
        assert not quotes or quotes["SPY"].last <= 0
        return
    if case not in {"valid", "old"}:
        assert "SPY" not in quotes
        return
    quote = quotes["SPY"]
    assert quote.timestamp.timestamp() * 1000 == row["_updated"]
    state = RiskState(now=NOW, cash=100, positions={}, open_orders=[], orders_today=0,
                      daily_pnl=0, llm_fresh=True, llm_lights={"SPY": "green"}, kill_switch_active=False)
    intent = OrderIntent(symbol="SPY", side="BUY", quote=quote, desired_notional=50, reason="验证")
    assert isinstance(check_order(intent, state, Settings()), Approved) == (case == "valid")


@pytest.mark.parametrize("case", [
    "valid", "us_and_foreign", "wrong_account", "wrong_cash", "wrong_currency", "invalid_cash",
    "malformed", "full_page", "duplicate", "missing_qty", "not_us", "foreign", "option", "wrong_symbol",
    "zero_qty", "missing_contract", "wrong_contract", "fractional_contract", "two_contracts",
    "non_us_only", "no_market", "foreign_listing", "non_stock", "non_integral",
])
def test_held_contract_must_match_verified_stock_before_submit(portal, tmp_path, case):
    client, data, posts = portal
    listing = data["/trsrv/stocks"]["SPY"][0]
    contracts = listing["contracts"]
    summary = data["/portfolio/demo/summary"]
    path = "/portfolio/demo/positions/0"
    row = data[path][0]
    changes = {
        "wrong_account": {"acctId": "other"}, "missing_qty": {"position": None}, "not_us": {"isUS": False},
        "foreign": {"currency": "CAD"}, "option": {"assetClass": "OPT", "conid": 456},
        "wrong_symbol": {"symbol": "QQQ"}, "zero_qty": {"position": 0, "mktValue": 500},
        "wrong_contract": {"conid": 456}, "fractional_contract": {"conid": 123.5},
    }
    row.update(changes.get(case, {}))
    if case == "wrong_cash":
        summary["availablefunds"]["acctId"] = "other"
    elif case == "wrong_currency":
        summary["availablefunds"]["currency"] = "EUR"
    elif case == "invalid_cash":
        summary["availablefunds"]["isNull"] = True
    elif case == "malformed":
        data[path] = {}
    elif case == "full_page":
        data[path] = [dict(row, ticker=f"T{i}", position=0, mktValue=0) for i in range(100)]
    elif case == "duplicate":
        data[path].insert(0, dict(row, mktValue=500))
    elif case == "missing_contract":
        del row["conid"]
    elif case in ("two_contracts", "us_and_foreign"):
        contracts.insert(0, {"isUS": case == "two_contracts", "conid": 456})
    elif case in ("non_us_only", "no_market", "foreign_listing", "non_stock", "non_integral"):
        data[path] = []
        if case == "non_us_only":
            contracts[0]["isUS"] = False
        elif case == "no_market":
            del contracts[0]["isUS"]
        elif case == "foreign_listing":
            contracts[0]["currency"] = "CAD"
        elif case == "non_stock":
            listing["assetClass"] = "OPT"
        else:
            contracts[0]["conid"] = 123.5

    broker = LiveBroker(client, tmp_path / "ledger.json", clock=lambda: NOW)
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "BUY", 1, 20, gross_cap_usd=100, client_intent_id="synthetic")
    assert posts == ([123] if case in {"valid", "us_and_foreign"} else [])
    assert 456 not in client._conid_cache.values()
