"""现货余额只能来自所选账户。资产不完整时不得继续新增敞口。"""

import pytest

from quant_system.broker.base import BrokerError
from quant_system.broker.live_broker import LiveBroker
from quant_system.venues.bybit_client import BybitSpotClient
from quant_system.venues.gateio_client import GateIOSpotClient
from quant_system.venues.kucoin_client import KuCoinSpotClient


@pytest.fixture(params=["bybit", "kucoin", "gateio"])
def wallet(request, tmp_path, monkeypatch):
    venue = request.param
    if venue == "bybit":
        client = BybitSpotClient(cost_basis_path=tmp_path / "cost.json")
        rows = [
            {"coin": "USDT", "walletBalance": "100", "locked": "80"},
            {"coin": "BTC", "walletBalance": "1", "avgPrice": "200", "usdValue": "200"},
        ]
        data = {"list": [{"accountType": "UNIFIED", "coin": rows}]}
        field = "walletBalance"
    elif venue == "kucoin":
        client = KuCoinSpotClient()
        data = rows = [
            {"type": "trade", "currency": "USDT", "balance": "100", "available": "20", "holds": "80"},
            {"type": "trade", "currency": "BTC", "balance": "1", "available": "0.3", "holds": "0.7"},
        ]
        field = "balance"
    else:
        client = GateIOSpotClient()
        data = rows = [
            {"currency": "USDT", "available": "20", "locked": "80"},
            {"currency": "BTC", "available": "0.3", "locked": "0.7"},
        ]
        field = "available"

    def response(method, path, *args, **kwargs):
        assert method == "GET" and path in {"/v5/account/wallet-balance", "/api/v1/accounts", "/api/v4/spot/accounts"}
        return data

    monkeypatch.setattr(client, "_signed_request", response)
    monkeypatch.setattr(client, "open_orders", lambda *a, **kw: [])
    return client, rows, field, data


@pytest.mark.parametrize("case", ["valid", "other_currency", "tiny"])
def test_available_cash_and_total_non_cash(wallet, case):
    client, rows, field, _ = wallet
    if case == "other_currency":
        rows[0]["coin" if field == "walletBalance" else "currency"] = "USDC"
        rows[0]["avgPrice"] = "1"
    if case == "tiny":
        rows[1].update({field: "0.000000001", "available": "0.000000001", "locked": "0", "holds": "0"})
    _, cash, positions = client.account_snapshot()
    assert cash == (0 if case == "other_currency" else 20)
    assert positions["BTCUSDT"].quantity == (1e-9 if case == "tiny" else 1)


@pytest.mark.parametrize("value", [None, "bad", "NaN", "inf", "-0.01", True])
def test_bad_asset_cannot_disappear(wallet, value):
    client, rows, field, _ = wallet
    rows[1][field] = value
    with pytest.raises(BrokerError):
        client.account_snapshot()


@pytest.mark.parametrize("case", ["bad_row", "missing", "duplicate", "bad_lock", "bad_currency"])
def test_ambiguous_account_is_blocked(wallet, case):
    client, rows, field, _ = wallet
    if case == "bad_row":
        rows.append(None)
    elif case == "missing":
        del rows[1][field]
    elif case == "duplicate":
        rows.append(dict(rows[1]))
    elif case == "bad_lock":
        rows[0]["holds" if field == "balance" else "locked"] = "-1"
    else:
        rows[1]["coin" if field == "walletBalance" else "currency"] = ""
    with pytest.raises(BrokerError):
        client.account_snapshot()


@pytest.mark.parametrize("case", ["valid", "held", "unknown", "wrong_scope", "ambiguous"])
def test_uncertain_holdings_do_not_reach_submission(tmp_path, monkeypatch, wallet, case):
    client, rows, field, data = wallet
    if case == "valid":
        rows.pop()
    elif case == "unknown":
        rows[1][field] = None
    elif case in ("wrong_scope", "ambiguous"):
        if field == "walletBalance":
            if case == "wrong_scope":
                rows.pop()
                data["list"][0]["accountType"] = "FUND"
            else:
                data["list"].append({"accountType": "UNIFIED", "coin": [rows.pop()]})
        elif field == "balance":
            rows.pop()
            if case == "wrong_scope":
                rows[0]["type"] = "main"
            else:
                rows[0]["available"] = "99"
        else:
            rows.pop()
            if case == "wrong_scope":
                rows.append(dict(rows[0]))
            else:
                del rows[0]["available"]

    submitted = []

    def submit(*args, **kwargs):
        submitted.append(True)
        raise BrokerError("blocked", "仅记录本地调用")

    monkeypatch.setattr(client, "place_limit", submit)
    broker = LiveBroker(client, tmp_path / "ledger.json")
    with pytest.raises(BrokerError):
        broker.submit_limit("ETHUSDT", "BUY", 1, 20, gross_cap_usd=100, client_intent_id="synthetic")
    assert bool(submitted) == (case == "valid")


@pytest.mark.parametrize("change", [
    {"spotBorrow": "0.01"}, {"borrowAmount": "0.00000001"}, {"locked": "101"}, {"walletBalance": None, "equity": "10"},
])
def test_unified_wallet_cannot_promote_debt_or_equity_to_cash(tmp_path, monkeypatch, change):
    client = BybitSpotClient(cost_basis_path=tmp_path / "cost.json")
    row = {"coin": "USDT", "walletBalance": "100", "locked": "80", **change}
    monkeypatch.setattr(client, "_signed_request", lambda *a, **kw: {"list": [{"coin": [row]}]})
    with pytest.raises(BrokerError):
        client.account_snapshot()


@pytest.mark.parametrize("free,maximum", [("7", 7), ("100", 20)])
def test_legacy_free_cannot_expand_spendable_cash(tmp_path, monkeypatch, free, maximum):
    client = BybitSpotClient(cost_basis_path=tmp_path / "cost.json")
    row = {"coin": "USDT", "walletBalance": "100", "locked": "80", "free": free}
    monkeypatch.setattr(client, "_signed_request", lambda *a, **kw: {"list": [{"coin": [row]}]})
    assert client.account_snapshot()[1] == maximum


def test_wallet_value_alone_cannot_prove_free_cash(tmp_path, monkeypatch):
    client = BybitSpotClient(cost_basis_path=tmp_path / "cost.json")
    row = {"coin": "USDT", "walletBalance": "88", "usdValue": "88"}
    monkeypatch.setattr(client, "_signed_request", lambda *a, **kw: {"list": [{"coin": [row]}]})
    with pytest.raises(BrokerError):
        client.account_snapshot()
