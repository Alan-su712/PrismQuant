"""只用内存传输验证提交前复核和未知回执的持久化。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quant_system.broker.base import BrokerError
from quant_system.prism_core.alpha_x.crypto_runner import _bind_entry_stop, _reconcile_crypto_pending_intent
from quant_system.venues.base import verified_spot_order, verified_spot_submission
from quant_system.venues.crypto_protocol import (
    execute_signed_request, guarded_spot_submission, unwrap_binance_payload, unwrap_bybit_v5_payload, unwrap_okx_v5_payload,
)
from quant_system.venues.perps.binance_perp import BinanceOmniAdapter


@pytest.mark.parametrize("oid", [0, -1, False, True, "0", " 000 ", "-1", "0.0", 1, "001", "native-42"])
def test_submission_and_lookup_use_same_valid_order_number(oid):
    row = dict(symbol="BTCUSDT", orderId=oid, clientOrderId="sample")

    def submit():
        return verified_spot_submission(row, "BTCUSDT", "BUY", 1, "sample", quantity_key="origQty",
                                        client_key="clientOrderId", fill_key="executedQty", report=None, price=5)

    if type(oid) is not bool and oid in (1, "001", "native-42"):
        assert submit() == str(oid)
        assert verified_spot_order(row, "BTCUSDT", str(oid)) == row
    else:
        with pytest.raises(BrokerError):
            submit()
        with pytest.raises(BrokerError):
            verified_spot_order(row, "BTCUSDT", str(oid))


@pytest.mark.parametrize(("unwrap", "payload"), [
    (unwrap_binance_payload, {"code": -1007, "msg": "timestamp -1021"}),
    (unwrap_binance_payload, {"code": "-1006"}),
    (unwrap_bybit_v5_payload, {"retCode": 10000}),
    (unwrap_okx_v5_payload, {"code": "50004"}),
    (unwrap_okx_v5_payload, {"code": "1", "data": [{"sCode": "50004"}]}),
])
def test_uncertain_response_is_not_a_timestamp_retry(unwrap, payload):
    attempts = []
    with pytest.raises(BrokerError) as raised:
        execute_signed_request(lambda *args: attempts.append(True) or payload, "POST", "https://example.invalid",
                               build_signed_call=lambda: ("", {}, None), unwrap_fn=unwrap,
                               resync_fn=lambda: pytest.fail("未知结果不应重签"))
    assert raised.value.category == "unknown" and attempts == [True]


def test_resigned_submission_rechecks_revocation_at_transport():
    sent = []
    allowed = True

    def revoke():
        nonlocal allowed
        allowed = False

    with guarded_spot_submission(lambda: allowed), pytest.raises(BrokerError):
        execute_signed_request(lambda *args: sent.append(allowed) or {"code": -1021}, "POST", "https://example.invalid",
                               build_signed_call=lambda: ("", {}, None), unwrap_fn=unwrap_binance_payload, resync_fn=revoke)
    assert sent == [True]


@pytest.mark.parametrize("code", [-1021, -5022, -1007])
def test_perpetual_retry_cannot_submit_after_revocation(code):
    allowed = True
    sent = []

    def revoke():
        nonlocal allowed
        allowed = False

    def transport(method, url, *args):
        if "/positionRisk?" in url:
            return [{"symbol": "BTCUSDT", "positionAmt": "0"}]
        if "/order?" not in url:
            return {"code": 200}
        assert method == "POST"
        sent.append(allowed)
        if code != -1021:
            revoke()
        return {"code": code, "msg": "post only -5022 timestamp -1021"}

    venue = BinanceOmniAdapter(api_key="YOUR_API_KEY_HERE", api_secret="YOUR_API_SECRET_HERE", transport=transport)
    venue.futures.sync_server_time = revoke
    with pytest.raises(BrokerError) as exc:
        venue.place_maker_protected_entry(symbol="BTCUSDT", side="LONG", quantity=1, leverage=1, limit_price=5,
                                          stop_price=4, client_order_id="sample", pre_submit_check=lambda: allowed)
    assert sent == [True] and not allowed
    assert exc.value.category == ("unknown" if code == -1007 else "rejected")


@pytest.mark.parametrize("change", [{}, {"clientOrderId": "other"}, {"executedQty": 0}, {"orderId": "0"}, {"orderId": -1}])
def test_entry_requires_own_order_and_fill(change):
    pos = dict(symbol="BTCUSDT", side="LONG", quantity=1, entry_price=5, server_stop_price=4, client_order_id="sample")
    entry = dict(orderId="1", clientOrderId="sample", symbol="BTCUSDT", side="BUY", price=5, origQty=1, executedQty=1, status="FILLED")
    stop = dict(orderId="2", symbol="BTCUSDT", side="SELL", status="NEW", reduceOnly=True, type="STOP_MARKET", origQty=1, stopPrice=4)
    ack = dict(client_order_id="sample", entry_order={**entry, **change}, stop_order=stop)
    if change:
        with pytest.raises(ValueError):
            _bind_entry_stop(pos, ack)
        assert "stop_order_id" not in pos
    else:
        _bind_entry_stop(pos, ack)
        assert pos["stop_order_id"] == "2"


@pytest.mark.parametrize("case", ["confirmed", "timeout", "stale", "wrong_receipt"])
def test_compensation_is_persisted_once_and_requires_matching_fill_and_position(case):
    sym = "BTCUSDT"
    intent = dict(client_order_id="sample", symbol=sym, side="LONG", quantity=1, entry_price=5,
                  baseline_position_known=True, baseline_position_long=0, baseline_position_short=0)
    saved = {}
    fsm = SimpleNamespace(state={"positions": {}, "pending_live_intents": {sym: intent}})
    fsm.save = lambda: saved.update(deepcopy(fsm.state))
    posts = []
    balance = [0.4]
    receipt = {}

    def lookup(symbol, *, client_order_id, **kwargs):
        if client_order_id == "sample":
            return dict(found=True, symbol=symbol, order_id="1", client_order_id=client_order_id, side="BUY",
                        quantity=1, filled_quantity=0.4, status="CANCELED", price=5)
        return dict(found=True, client_order_id=client_order_id, raw=receipt)

    def reduce(symbol, side, qty, *, client_order_id):
        assert saved["pending_live_intents"][sym]["reduce_client_order_id"] == client_order_id
        posts.append(qty)
        receipt.update(orderId="2", symbol=symbol, clientOrderId=client_order_id, side="SELL",
                       executedQty=qty, reduceOnly=True, status="FILLED")
        if case == "timeout":
            raise TimeoutError
        if case == "wrong_receipt":
            receipt["clientOrderId"] = "other"
        if case != "stale":
            balance[0] = 0
        return dict(client_order_id=client_order_id, order=receipt)

    ex = SimpleNamespace(get_entry_order_status=lookup, list_open_orders=lambda *a, **kw: [], reduce_position=reduce,
                         account_summary=lambda: dict(status="ready", positions=[dict(symbol=sym, side="LONG", qty=balance[0])]))

    def reconcile():
        return _reconcile_crypto_pending_intent(ex, fsm, sym, fsm.state["pending_live_intents"][sym],
                                                rt_cfg=None, live_executions=[], live_errors=[], step_events=[])

    assert reconcile() == (case == "confirmed")
    if case != "confirmed":
        fsm.state = deepcopy(saved)
        assert not reconcile()
        balance[0] = 0
        assert reconcile() == (case != "wrong_receipt")
    assert posts == [0.4]
