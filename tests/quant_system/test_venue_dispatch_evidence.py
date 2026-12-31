"""离线复核交易所矛盾回报、开仓基线与实发记录。"""

from copy import deepcopy
from types import SimpleNamespace

import pytest

from quant_system.broker.base import BrokerError
from quant_system.prism_core.alpha_x.crypto_runner import _reconcile_crypto_pending_intent, _save_entry_submission
from quant_system.venues.crypto_protocol import unwrap_binance_payload, unwrap_bybit_v5_payload, unwrap_okx_v5_payload
from quant_system.venues.perps.binance_perp import BinanceOmniAdapter


@pytest.mark.parametrize(("unwrap", "reply"), [
    (unwrap_binance_payload, {"code": -1000}),
    (unwrap_binance_payload, {"code": -1001}),
    (unwrap_bybit_v5_payload, {"retCode": 10016}),
    (unwrap_okx_v5_payload, {"code": "1", "data": [{"sCode": "50026"}]}),
    (unwrap_binance_payload, {"code": -1021, "executedQty": "1"}),
    (unwrap_bybit_v5_payload, {"retCode": 10002, "result": {"orderId": "1"}}),
    (unwrap_okx_v5_payload, {"code": "50102", "data": [{"sCode": "0"}]}),
    (unwrap_okx_v5_payload, {"code": "50102", "data": [{"state": "live"}]}),
    (unwrap_bybit_v5_payload, {"retCode": 10002, "result": {"orderStatus": "Created"}}),
    (unwrap_bybit_v5_payload, {"retCode": 10002, "result": {"orderStatus": "PartiallyFilledCanceled"}}),
])
def test_execution_unknown_is_never_a_clear_rejection(unwrap, reply):
    with pytest.raises(BrokerError) as error:
        unwrap(reply)
    assert error.value.category == "unknown"


@pytest.mark.parametrize("code", [None, -1021, -5022, -1007])
def test_entry_requires_explicit_zero_before_retry(code):
    allowed, sent = True, []

    def revoke():
        nonlocal allowed
        allowed = False

    def transport(method, url, *args):
        if "/positionRisk?" in url:
            return [] if code is None else [{"symbol": "BTCUSDT", "positionAmt": "0"}]
        if "/order?" not in url:
            return {"code": 200}
        sent.append(allowed)
        if code != -1021:
            revoke()
        return {"code": code}

    venue = BinanceOmniAdapter(api_key="YOUR_API_KEY_HERE", api_secret="YOUR_API_SECRET_HERE", transport=transport)
    venue.futures.sync_server_time = revoke
    with pytest.raises(BrokerError) as error:
        venue.place_maker_protected_entry(
            symbol="BTCUSDT", side="LONG", quantity=1, leverage=1, limit_price=5, stop_price=4,
            client_order_id="sample", pre_submit_check=lambda: allowed,
        )
    assert sent == ([] if code is None else [True])
    assert allowed == (code is None)
    assert error.value.category == ("unknown" if code == -1007 else "rejected")


@pytest.mark.parametrize("case", [
    "hedge", "changed", "resigned", "missing", "duplicate", "wrong_price", "missing_type", "recorded",
])
def test_exact_entry_after_restart(case):
    sym = "BTCUSDT"
    intent = dict(symbol=sym, side="LONG", client_order_id="sample", quantity=1.006, entry_price=5.006,
                  baseline_position_known=True, baseline_position_long=0, baseline_position_short=0)
    state = dict(positions={}, pending_live_intents={sym: intent})
    saved = {}
    fsm = SimpleNamespace(state=state, save=lambda: saved.update(deepcopy(state)))
    rows, cancels, posts = [], [], []
    stale = False

    def wire(method, path, params=None, **kwargs):
        nonlocal stale
        if path.endswith("/positionRisk"):
            amounts = [1, -1] if case == "hedge" else [1 if stale or case == "changed" and rows else 0]
            return [dict(symbol=sym, positionAmt=q) for q in amounts]
        if path.endswith("/openOrders"):
            return rows + [dict(rows[0], orderId="9")] if case == "duplicate" else list(rows)
        if method == "POST":
            if params.get("closePosition") and case == "resigned":
                # 模拟校时后重签时，刚才的空仓已发生变化。
                stale = True
                if not kwargs.get("pre_submit_check", lambda: True)():
                    raise BrokerError("rejected", "仓位变化")
            posts.append(params["type"])
            if params["type"] == "STOP_MARKET":
                raise BrokerError("rejected", "-2022")
            terms = saved["pending_live_intents"][sym]["submitted_entry"]
            assert terms["sent_cid"] == params["newClientOrderId"] and terms["price"] == float(params["price"])
            if terms["sent_cid"] == "sample":
                raise BrokerError("rejected", "-5022")
            rows.append(dict(symbol=sym, side="BUY", orderId="8", status="NEW", type="LIMIT",
                             price=params["price"], origQty=params["quantity"], executedQty=0, clientOrderId=terms["sent_cid"]))
            return rows[0]
        if method == "DELETE":
            cancels.append(params["orderId"])
            rows[0]["status"] = "CANCELED"
        if params.get("origClientOrderId", rows[0]["clientOrderId"]) != rows[0]["clientOrderId"]:
            raise BrokerError("rejected", "-2013")
        return dict(rows[0])

    def adapter():
        venue = BinanceOmniAdapter(transport=lambda *args: pytest.fail("禁止外联"))
        venue.account_summary = lambda: {"status": "ready", "positions": []}
        venue.futures._meta_cache[sym] = dict(step_size=0.01, tick_size=0.01)
        venue.futures.ensure_isolated_and_leverage = lambda *a, **kw: None
        venue.futures._signed_request = wire
        return venue

    with pytest.raises(BrokerError):
        adapter().place_maker_protected_entry(
            symbol=sym, side="LONG", quantity=1.006, leverage=2, limit_price=5.006, stop_price=4,
            client_order_id="sample", pre_submit_check=lambda: True,
            report_submission=lambda terms: _save_entry_submission(fsm, intent, terms),
        )
    if case == "hedge":
        assert posts == []
        return
    if case in {"changed", "resigned"}:
        assert posts == ["LIMIT", "LIMIT", "STOP_MARKET"]
        return
    fsm.state = deepcopy(saved)
    pending = fsm.state["pending_live_intents"][sym]
    if case == "missing":
        pending.pop("submitted_entry")
    if case == "wrong_price":
        rows[0]["price"] = 4
    if case == "missing_type":
        rows[0].pop("type")
    done = _reconcile_crypto_pending_intent(adapter(), fsm, sym, pending, rt_cfg=None,
                                            live_executions=[], live_errors=[], step_events=[])
    assert done == (case == "recorded")
    assert len(cancels) == int(done)
