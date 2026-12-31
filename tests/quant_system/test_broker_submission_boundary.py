"""只用内存传输核对盈透每次提交及嘉信无单号的认领边界。"""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from quant_system import runtime_config as config
from quant_system.broker.base import BrokerError
from quant_system.broker.live_broker import LiveBroker
from quant_system.engine import runner
from quant_system.venues.ibkr_client import IBKRClient
from test_equity_entry_evidence import NOW, automatic, local as local


@pytest.mark.parametrize("stage", ["contract", "first_prompt", "second_prompt"])
@pytest.mark.parametrize("case", ["fresh", "expired", "kill", "revoked", "paper"])
def test_ibkr_checks_authorization_after_each_wait(local, monkeypatch, stage, case):
    sends = []
    valid = True
    path = local.stop.with_name("ibkr-settings.json")
    monkeypatch.setattr(config, "DEFAULT_RUNTIME_CONFIG_PATH", path)
    config.save_runtime_config(config.UserRuntimeConfig(
        venue="ibkr", strategy_mode="core_index", execution_mode="live", live_auto_trade_enabled=True,
        dry_run_orders=False, crypto_exec_mode="spot",
    ), path)

    def on_wait(point):
        nonlocal valid
        if stage != point:
            return
        if case == "expired":
            local.now += timedelta(milliseconds=2)
        if case == "kill":
            local.stop.touch()
        if case == "revoked":
            valid = False
        if case == "paper":
            config.update_runtime_config_atomic(lambda _: {"execution_mode": "paper"}, path)

    def transport(method, url, *args):
        if method == "GET" and "/trsrv/stocks" in url:
            on_wait("contract")
            return {"SPY": [{"contracts": [{"conid": 900, "isUS": True}]}]}
        if method == "POST" and url.endswith("/orders"):
            sends.append("提交")
            on_wait("first_prompt")
            return [{"id": "one", "message": ["确认"]}]
        if method == "POST" and url.endswith("/iserver/reply/one"):
            sends.append("确认一")
            on_wait("second_prompt")
            return [{"id": "two", "message": ["再次确认"]}]
        if method == "POST" and url.endswith("/iserver/reply/two"):
            sends.append("确认二")
            return [{"order_id": "9900"}]
        if method == "GET" and "/iserver/account/order/status/" in url:
            return {"status": "Submitted", "filled": 0}
        pytest.fail("出现非预期模拟传输")

    venue = IBKRClient(account_id="demo", transport=transport, clock=lambda: local.now)
    venue.account_snapshot = lambda *a: ("demo", 100, {})
    venue.open_orders = lambda *a, **kw: []
    local.engine.market = local.broker._client = venue
    monkeypatch.setattr(runner, "verified_paper_report", lambda *a: {"pass": True} if valid else None)
    snapshot = runner.auto_execution_snapshot("ibkr", "core_index")
    assert snapshot is not None
    handle = runner._live_admission.set(("ibkr", "core_index", local.stop.with_name("unused"), {"pass": True}, snapshot))
    try:
        automatic(local)
    finally:
        runner._live_admission.reset(handle)
    expected = 3 if case == "fresh" else {"contract": 0, "first_prompt": 1, "second_prompt": 2}[stage]
    assert sends == ["提交", "确认一", "确认二"][:expected]
    assert local.broker.has_unresolved_intents() == (0 < expected < 3)


@pytest.mark.parametrize("restart", [False, True])
@pytest.mark.parametrize("case", [
    "matched", "other_account", "other_hash", "option", "multi_leg", "wrong_quantity",
    "overfilled", "partial_as_full", "missing_fill", "wrong_type", "same_second", "false_partial",
])
def test_schwab_lost_reply_requires_one_consistent_stock_order(local, monkeypatch, restart, case):
    raw = local.venue._client()
    reports = []

    def send(account, order):
        local.sent.append(True)
        leg = {"quantity": 1, "instruction": "BUY", "instrument": {"symbol": "SPY", "assetType": "EQUITY"}}
        row = {
            "orderId": "99", "quantity": 1, "price": 50, "status": "WORKING", "filledQuantity": 0,
            "orderLegCollection": [leg], "accountNumber": "demo", "accountHash": "synthetic",
            "enteredTime": (NOW + timedelta(seconds=1)).isoformat(),
        }
        if case == "other_account":
            row["accountNumber"] = "other"
        elif case == "other_hash":
            row["accountHash"] = "other"
        elif case == "option":
            leg["instrument"]["assetType"] = "OPTION"
        elif case == "multi_leg":
            row["orderLegCollection"].append(dict(leg, instruction="SELL"))
        elif case == "wrong_quantity":
            leg["quantity"] = 10
        elif case == "overfilled":
            row["filledQuantity"] = 10
        elif case == "partial_as_full":
            row.update(status="FILLED", filledQuantity=.5)
        elif case == "false_partial":
            row.update(status="PARTIALLY_FILLED", filledQuantity=0)
        elif case == "missing_fill":
            del row["filledQuantity"]
        elif case == "wrong_type":
            row["orderType"] = "STOP"
        elif case == "same_second":
            row["enteredTime"] = NOW.isoformat()
        reports.append(row)
        local.now += timedelta(seconds=1)
        if restart:
            raise TimeoutError
        return SimpleNamespace(status_code=201, headers={})

    raw.place_order = send
    visible = not restart
    raw.get_orders_for_account = lambda *a, **kw: SimpleNamespace(
        status_code=200, json=lambda: list(reports) if visible else [],
    )
    monkeypatch.setattr(local.venue, "_client", lambda: raw)
    broker = local.broker
    try:
        broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id="first", pre_submit_check=lambda: True)
    except BrokerError:
        assert restart or case != "matched"
    if restart:
        visible = True
        broker = LiveBroker(local.venue, broker.ledger_path, clock=lambda: local.now)
        try:
            broker.sync()
        except BrokerError:
            assert case != "matched"
    assert broker.has_unresolved_intents() == (case != "matched")
    if case != "matched":
        # 外部挂单消失也不能放行不同编号的重试。
        reports.clear()
        with pytest.raises(BrokerError):
            broker.submit_limit("SPY", "BUY", 1, 50, client_intent_id="retry", pre_submit_check=lambda: True)
    assert len(local.sent) == 1
