"""只使用临时账本、受控时钟和合成回报，不连接任何真实账户。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.broker.base import BrokerError, Position
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.schwab_client import SchwabClient
from quant_system.prism_core.alpha_x import crypto_runner
from quant_system.prism_core.realtime.ws_private_exec import PrivateExecutionSyncManager
from quant_system.venues.perps.binance_perp import BinanceFuturesClient

NOW = datetime(2024, 1, 3, 15, tzinfo=timezone.utc)


def test_web_retry_survives_reload_and_transient_rejection():
    import subprocess

    probe = r"""
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const source = fs.readFileSync('quant_system/dashboard/trading_terminal.js', 'utf8');
const body = source.slice(source.indexOf('function _matchesLiveOrder'), source.indexOf('window.ttSubmitOrder ='));
const ids = [], saved = new Map(), messages = [];
const noop = () => {};
const shared = {
  crypto:require('node:crypto').webcrypto, TextEncoder,
  localStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v),removeItem:k=>saved.delete(k)},
  document:{getElementById:id=>id==='ttAmountInput'?{value:'1'}:null}, _L:x=>x, _setFeedback:ok=>messages.push(ok),
  _canTrade:()=>true, _sameSource:p=>p.symbol==='SPY' && p.venue==='schwab' && p.product_type==='equity',
  _renderOrderBookAndTrades:noop, _renderAccountSummary:noop, _renderBottomPanel:noop, _renderAllCharts:noop,
  _ttPost:async (_,p)=>{
    ids.push(p.client_intent_id);
    if (ids.length===1) throw Error('模拟丢回执');
    if (ids.length===2) return {ok:false,status:409};
    if (ids.length===3) return {ok:true,data:{ok:true,result:{status:'REJECTED'}}};
    if (ids.length===4) return {ok:false,status:409,data:{code:'ORDER_RECONCILED',order_id:'demo'}};
    return {ok:true,data:{ok:true,result:{status:'SUBMITTED',order_id:'demo'}}};
  },
};
(async()=>{
  for(let i=0;i<5;i++){
    const ctx = {...shared,window:shared,_TT:{mode:'live',side:'BUY',orderType:'MARKET',sizeMode:'asset',liveIntents:new Map()}};
    const submit = vm.runInNewContext(body+'\n_executeOrderPayload',ctx);
    await submit({symbol:'SPY',side:'BUY',mode:'live',amount:1,market:'tradfi',venue:'schwab',
      product_type:'equity',order_type:'MARKET',size_mode:'asset'}).catch(e=>{if(i) throw e});
    assert(!JSON.stringify([...saved]).includes('SPY'));
  }
  assert(ids[0] && ids.length===5 && ids.slice(0,4).every(k=>k===ids[0]) && ids[4]!==ids[0]);
  assert.deepEqual(messages.slice(-4),[false,false,false,true]);
  assert.equal(saved.size,0);
})();
"""
    result = subprocess.run(["node", "-"], input=probe, text=True, encoding="utf-8", capture_output=True, timeout=20)
    assert result.returncode == 0, result.stderr[:300]


class Exchange(SchwabClient):
    def __init__(self):
        super().__init__(clock=lambda: self.now)
        self.now = NOW
        self.held = 0
        self.posted = []
        self.rows = []
        self.terminal = ("FILLED", 1)

    def account_snapshot(self, account):
        positions = {"SPY": Position("SPY", self.held, 10)} if self.held else {}
        return "demo", 100 - self.held * 10, positions

    def _call_client(self, label, method, *args, **kwargs):
        assert method == "get_orders_for_account"
        return self.rows

    def _json(self, raw, label):
        return raw

    def place_limit(self, account, symbol, side, quantity, price, **kwargs):
        self.posted.append((symbol, side, quantity))
        self.held += (1 if side == "BUY" else -1) * self.terminal[1]
        return str(len(self.posted))

    def get_order_status(self, account, oid):
        return self.terminal


def terminal_row(status, qty, side="SELL", oid="external"):
    return {"orderId": oid, "status": status, "quantity": 1, "filledQuantity": qty,
            "enteredTime": NOW.isoformat(), "orderLegCollection": [
                {"instruction": side, "instrument": {"symbol": "SPY"}}]}


@pytest.mark.parametrize("side", ["BUY", "SELL"])
@pytest.mark.parametrize("restart", [True, False])
@pytest.mark.parametrize("status,filled", [("FILLED", 1), ("CANCELED", 0.5)])
def test_anonymous_settled_retry_needs_new_intent(tmp_path, restart, side, status, filled):
    ex = Exchange()
    ex.held = 4 if side == "SELL" else 0
    ex.terminal = (status, filled)
    path = tmp_path / "book.json"
    broker = LiveBroker(ex, path, clock=lambda: ex.now)
    assert broker.submit_limit("SPY", side, 1, 10) == "1"
    ex.now += timedelta(seconds=90)
    if restart:
        broker = LiveBroker(ex, path, clock=lambda: ex.now)
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", side, 1, 10.02)
    assert len(ex.posted) == 1
    assert broker.submit_limit("SPY", side, 1, 10.02, client_intent_id="next") == "2"


@pytest.mark.parametrize("intent", [None, "same-confirmation"])
def test_manual_receipt_lost_after_full_fill(tmp_path, monkeypatch, manual_history, intent):
    from quant_system.trading_terminal import service

    ex = Exchange()
    terminal = service.TradingTerminalService(
        runtime_dir=tmp_path / "terminal", runtime_config_path=tmp_path / "settings.json",
        kill_switch_path=tmp_path / "stop", live_ledger_path=tmp_path / "ledger.json",
        security_vault=SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}),
        live_broker_factory=lambda path: LiveBroker(ex, path, clock=lambda: ex.now),
    )
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    manual_history(terminal)
    monkeypatch.setattr(service, "_utc_now", lambda: ex.now)
    book = dict(symbol="SPY", market="tradfi", venue="schwab", product_type="equity", feed_source="schwab_l1_live",
                healthy=True, realtime=True, quote_executable=True, bid=10, ask=10, quote_time_ms=int(NOW.timestamp() * 1000))
    monkeypatch.setattr(terminal, "get_book_and_trades", lambda *a, **kw: book)
    request = dict(market="tradfi", symbol="SPY", side="BUY", order_type="MARKET", size_mode="usd",
                   session_check=lambda: True,
                   amount=10, mode="live", live_confirmed=True, confirm_symbol="SPY", client_intent_id=intent)
    assert terminal.submit_order(**request, fast_order=True)[0] == 403
    assert not ex.posted
    assert terminal.submit_order(**request)[0] == 200
    ex.now += timedelta(seconds=1)
    book.update(bid=11, ask=11)
    status, response = terminal.submit_order(**request)
    assert status >= 400
    assert len(ex.posted) == 1
    if intent:
        assert status == 409 and response["code"] == "ORDER_RECONCILED"
        assert response["order_id"] == "1"


@pytest.mark.parametrize("status,filled", [("FILLED", 1), ("CANCELED", 0.5), ("EXPIRED", None), ("REPLACED", 0)])
@pytest.mark.parametrize("first", [True, False])
def test_external_sale_finished_before_first_observation(tmp_path, status, filled, first):
    ex = Exchange()
    ex.held = 1
    path = tmp_path / "book.json"
    broker = LiveBroker(ex, path, clock=lambda: ex.now)
    if not first:
        broker.sync()
    ex.rows = [terminal_row(status, filled)]
    broker.sync()
    ex.rows.clear()
    with pytest.raises(BrokerError):
        LiveBroker(ex, path, clock=lambda: ex.now).submit_limit("SPY", "SELL", 1, 10)
    assert not ex.posted


@pytest.mark.parametrize("status", ["CANCELED", "REJECTED", "EXPIRED"])
def test_external_no_fill_preserves_protective_sale(tmp_path, status):
    ex = Exchange()
    ex.held = 1
    ex.rows = [terminal_row(status, 0)]
    broker = LiveBroker(ex, tmp_path / "book.json", clock=lambda: NOW)
    assert broker.submit_limit("SPY", "SELL", 1, 10) == "1"


def test_unreconciled_external_purchase_freezes_new_risk_only(tmp_path):
    ex = Exchange()
    ex.held = 1
    ex.rows = [terminal_row("FILLED", 1, "BUY")]
    broker = LiveBroker(ex, tmp_path / "book.json", clock=lambda: NOW)
    with pytest.raises(BrokerError):
        broker.submit_limit("QQQ", "BUY", 1, 10)
    assert broker.submit_limit("SPY", "SELL", 1, 10) == "1"


def test_early_local_buy_report_released_only_after_settlement(tmp_path, monkeypatch):
    ex = Exchange()
    path = tmp_path / "book.json"
    broker = LiveBroker(ex, path, clock=lambda: NOW)
    original = ex.place_limit

    def place(*args, **kwargs):
        oid = original(*args, **kwargs)
        ex.rows = [terminal_row("FILLED", 1, "BUY", oid)]
        broker.refresh_open_orders()
        return oid

    monkeypatch.setattr(ex, "place_limit", place)
    assert broker.submit_limit("SPY", "BUY", 1, 10, client_intent_id="first") == "1"
    monkeypatch.setattr(ex, "place_limit", original)
    restarted = LiveBroker(ex, path, clock=lambda: NOW)
    assert restarted.submit_limit("SPY", "BUY", 1, 10, client_intent_id="second") == "2"


def test_late_fill_after_zero_cancel_is_not_ignored(tmp_path):
    ex = Exchange()
    ex.held = 1
    ex.terminal = ("CANCELED", 0)
    broker = LiveBroker(ex, tmp_path / "book.json", clock=lambda: NOW)
    assert broker.submit_limit("SPY", "SELL", 1, 10) == "1"
    ex.rows = [terminal_row("FILLED", 1, "SELL", "1")]
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "SELL", 1, 10, client_intent_id="second")
    assert len(ex.posted) == 1


def test_replaced_order_is_not_a_zero_cancel(monkeypatch):
    from quant_system.venues.alpaca_client import AlpacaClient

    ex = AlpacaClient()
    row = {"id": "ext", "symbol": "SPY", "qty": "1", "filled_qty": "0", "side": "sell", "status": "replaced"}
    monkeypatch.setattr(ex, "_request", lambda *a, **kw: [row])
    assert ex.open_orders(now=NOW, include_terminal=True)[0].status == "REPLACED"


@pytest.mark.parametrize("patch", [{"closeTime": (NOW + timedelta(seconds=1)).isoformat()},
                                    {"enteredTime": True}, {"closeTime": "2024-01-03T09:00:00-04:60"},
                                    {"orderId": "wrong"}, {"enteredTime": "invalid"}])
def test_bad_schwab_detail_cannot_prove_zero_fill(patch, monkeypatch):
    ex = Exchange()
    report = {**terminal_row("CANCELED", 0), **patch}
    monkeypatch.setattr(ex, "_call_client", lambda *a, **kw: report)
    assert SchwabClient.get_order_status(ex, "demo", "external")[0] == "UNKNOWN"


@pytest.mark.parametrize("venue", ["ibkr", "ibkr_missing_id", "ibkr_conflict", "tradier", "tradier_missing", "alpaca"])
def test_bad_venue_order_cannot_be_mispriced_or_hidden(venue, monkeypatch, tmp_path):
    from quant_system.venues.alpaca_client import AlpacaClient
    from quant_system.venues.ibkr_client import IBKRClient
    from quant_system.venues.tradier_client import TradierClient

    if venue.startswith("ibkr"):
        ex = IBKRClient()
        row = dict(ticker="SPY", side="B", remainingQuantity=2, price=40, status="Submitted")
        if venue == "ibkr":
            row["orderId"] = "ext"
        elif venue == "ibkr_conflict":
            row.update(orderId="ext", totalSize=2, filledQuantity=1, price=30)
        else:
            row.update(totalSize=2, filledQuantity=0)
        response = {"orders": [row]}
    elif venue.startswith("tradier"):
        ex = TradierClient()
        response = {} if venue == "tradier_missing" else {
            "orders": {"order": dict(id="ext", symbol="SPY", status="filled", quantity=1, exec_quantity=1)}
        }
    else:
        ex = AlpacaClient()
        response = [dict(id="ext", symbol="SPY", status="filled", qty=1, filled_qty=1)]
    monkeypatch.setattr(ex, "_request", lambda *a, **kw: response)
    monkeypatch.setattr(ex, "account_snapshot", lambda *a: ("demo", 100, {}))
    broker = LiveBroker(ex, tmp_path / "book.json", clock=lambda: NOW)
    monkeypatch.setattr(ex, "place_limit", lambda *a, **kw: pytest.fail("风险低估后仍可发单"))
    with pytest.raises(BrokerError):
        if venue in {"ibkr", "ibkr_conflict"}:
            broker.submit_limit("QQQ", "BUY", 1, 40, gross_cap_usd=100)
        else:
            broker.sync()


@pytest.mark.parametrize("category", ["rejected", "auth"])
def test_rejected_protective_exit_survives_restart(tmp_path, monkeypatch, category):
    ex = Exchange()
    ex.held = 2
    path = tmp_path / "book.json"
    broker = LiveBroker(ex, path, clock=lambda: NOW)

    def reject(*args, **kw):
        raise BrokerError(category, "模拟保护单被拒")

    with monkeypatch.context() as local:
        local.setattr(ex, "place_limit", reject)
        with pytest.raises(BrokerError):
            broker.submit_limit("SPY", "SELL", 1, 10, protective_exit=True)
    restarted = LiveBroker(ex, path, clock=lambda: NOW)
    with pytest.raises(BrokerError):
        restarted.submit_limit("SPY", "BUY", 1, 10)
    assert not ex.posted
    assert restarted.submit_limit("SPY", "SELL", 1, 10, client_intent_id="exit") == "1"


@pytest.mark.parametrize("bad", ["REJECTED", "CANCELED", "EXPIRED", "FILLED", "UNKNOWN", None])
def test_dynamic_stop_refusal_never_cancels_last_protection(bad):
    canceled = []
    ex = SimpleNamespace(place_stop_market_order=lambda **kw: {"orderId": "next", "status": bad},
                         cancel_order=lambda s, oid: canceled.append(oid))
    pos = {"side": "LONG", "quantity": 1, "stop_order_id": "prior", "server_stop_price": 10}
    errors, actions = [], []
    ok = crypto_runner.sync_live_fsm_events(
        ex, [{"event": "BREAKEVEN_ARMED", "symbol": "BTCUSDT", "new_stop": 10}],
        positions={"BTCUSDT": pos}, live_armed=True, live_errors=errors, live_executions=actions,
        stop_sync_mgr=PrivateExecutionSyncManager("binance"),
    )
    assert not canceled and pos["stop_order_id"] == "prior"
    assert not ok and errors and not actions
    assert pos["pending_reconcile"] and pos["unprotected_warning"]


@pytest.mark.parametrize("rows", [None, [{"quantity": 1}], [{"symbol": "BTCUSDT", "quantity": True, "side": "LONG"}]])
def test_missing_position_proof_cannot_clear_pending(rows):
    with pytest.raises(ValueError):
        crypto_runner._crypto_position_sides({"status": "ready", "positions": rows}, "BTCUSDT")


@pytest.mark.parametrize("rows", [None, [{"symbol": "BTCUSDT"}], [{"symbol": "BTCUSDT", "positionAmt": False}],
                                  [{"symbol": "BTCUSDT", "positionAmt": "nan"}]])
def test_real_adapter_does_not_turn_bad_positions_into_flat(rows, monkeypatch):
    ex = BinanceFuturesClient()
    monkeypatch.setattr(ex, "has_credentials", lambda: True)
    monkeypatch.setattr(ex, "_signed_request", lambda *a, **kw: {"positions": rows})
    assert ex.account_summary()["status"] == "error"


def test_conflicting_direction_is_not_a_position_baseline():
    bad = dict(symbol="BTCUSDT", side="SHORT", signed_qty=1, quantity=1)
    with pytest.raises(ValueError):
        crypto_runner._crypto_position_sides({"positions": [bad]}, "BTCUSDT")


def test_flat_with_pending_entry_cannot_release_stop_failure():
    sym = "BTCUSDT"
    orders = [dict(symbol=sym, orderId="entry", status="NEW", side="BUY", type="LIMIT")]
    ex = SimpleNamespace(list_open_orders=lambda: orders,
                         account_summary=lambda: {"status": "ready", "positions": []})
    pos = dict(symbol=sym, side="LONG", quantity=1, live_order_synced=True, stop_order_id="old",
               client_order_id="pending", server_stop_price=10)
    fsm = SimpleNamespace(state={"positions": {sym: pos}}, save=lambda: None)
    errors = []
    crypto_runner._check_active_stops(ex, fsm, errors)
    assert errors and pos["pending_reconcile"] and pos["unprotected_warning"]
    crypto_runner._recover_failed_live_sync_positions(
        fsm, venue_id="binance", step_events=[], pre_positions_snap={sym: pos}, pre_cooldowns_snap={},
        live_executions=[], live_errors=errors, ref_ts=NOW.isoformat(),
    )
    pending = fsm.state["pending_live_intents"]
    assert not crypto_runner._reconcile_crypto_pending_intent(
        ex, fsm, sym, pending[sym], rt_cfg=None, live_executions=[], live_errors=errors, step_events=[],
    )
    assert sym in pending and sym in fsm.state["positions"]
    with pytest.raises(ValueError):
        crypto_runner._empty_entry_baseline(ex, sym, "binance")
    orders.clear()
    assert not any(crypto_runner._empty_entry_baseline(ex, sym, "binance").values())


@pytest.mark.parametrize("delta", [{"origQty": "0.2"}, {"side": "BUY"}, {"status": "EXPIRED"},
                                    {"reduceOnly": False}, {"type": "TAKE_PROFIT"}, {"orderId": "-2"},
                                    {"stopPrice": "1"}])
def test_stop_coverage_verified_before_cancel(delta):
    ack = dict(orderId="active", symbol="BTCUSDT", side="SELL", origQty="1",
               status="NEW", reduceOnly=True, type="STOP_MARKET", stopPrice="10")
    canceled = []
    ex = SimpleNamespace(place_stop_market_order=lambda **kw: ack,
                         cancel_order=lambda s, oid: canceled.append(oid) or {"orderId": oid, "status": "CANCELED"})
    mgr = PrivateExecutionSyncManager("binance")
    mgr.active_stop_orders["BTCUSDT"] = {"order_id": "old"}
    args = dict(symbol="BTCUSDT", position_side="LONG", quantity=1, new_stop_price=10)
    good = ack.copy()
    ack.update(delta)
    assert not mgr.sync_dynamic_stop_order(ex, **args)["ok"] and not canceled
    ack.update(good)
    assert mgr.sync_dynamic_stop_order(ex, **args)["ok"] and canceled == ["old"]


def test_empty_stop_cancel_reply_does_not_count_as_canceled(monkeypatch):
    ex = BinanceFuturesClient()
    monkeypatch.setattr(ex, "_signed_request", lambda *a, **kw: {})
    assert ex.cancel_order("BTCUSDT", "1")["status"] not in {"CANCELED", "CANCELLED"}


@pytest.mark.parametrize("kind", ["missing", "malformed", "rejected", "working", "partial"])
def test_flatten_never_revokes_protection_before_full_execution(monkeypatch, kind):
    ex = BinanceFuturesClient()
    deleted = []

    def send(method, path, params):
        if method == "GET":
            return {"missing": None, "malformed": [{}]}.get(kind, [{"symbol": "BTCUSDT", "positionAmt": "1"}])
        if method == "POST":
            return {"orderId": 2, "status": {"working": "NEW", "partial": "FILLED"}.get(kind, "REJECTED"),
                    "executedQty": "0.2" if kind == "partial" else "0"}
        deleted.append(path)
        return {"code": 200}

    monkeypatch.setattr(ex, "_signed_request", send)
    with pytest.raises(BrokerError):
        ex.flatten_position("BTCUSDT")
    assert not deleted


@pytest.mark.parametrize("outstanding", [
    [{"symbol": "BTCUSDT", "orderId": 3, "type": "LIMIT", "reduceOnly": False}],
    [{"symbol": "BTCUSDT", "orderId": 3, "reduceOnly": "false"}], [None], None,
])
def test_flat_snapshots_do_not_authorize_cancel_with_possible_entry(monkeypatch, outstanding):
    ex = BinanceFuturesClient()
    deleted = []
    def send(method, path, params):
        if method == "DELETE":
            deleted.append(path)
            return {"code": 200}
        if path.endswith("/openOrders"):
            return outstanding
        return [{"symbol": "BTCUSDT", "positionAmt": "0"}]
    monkeypatch.setattr(ex, "_signed_request", send)
    with pytest.raises(BrokerError):
        ex.flatten_position("BTCUSDT")
    assert not deleted


def test_tick_rounding_and_real_normalized_stop_price(monkeypatch):
    ex = BinanceFuturesClient()
    ex._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    stop = dict(orderId="12", symbol="BTCUSDT", side="SELL", origQty="1",
                status="NEW", reduceOnly=True, type="STOP_MARKET", stopPrice="10.0")
    monkeypatch.setattr(ex, "_signed_request", lambda method, *a: [stop] if method == "GET" else stop)
    mgr = PrivateExecutionSyncManager("binance")
    assert mgr.sync_dynamic_stop_order(ex, symbol="BTCUSDT", position_side="LONG", quantity=1, new_stop_price=10.04)["ok"]
    pos = dict(symbol="BTCUSDT", side="LONG", quantity=1, live_order_synced=True,
               stop_order_id="12", server_stop_price=10.0)
    fsm = SimpleNamespace(state={"positions": {"BTCUSDT": pos}})
    errors = []
    crypto_runner._check_active_stops(ex, fsm, errors)
    assert not errors
    stop["stopPrice"] = "1"
    crypto_runner._check_active_stops(ex, fsm, errors)
    assert errors and pos["pending_reconcile"]


@pytest.mark.parametrize("report", [
    {"status": "NEW", "executedQty": 0}, {"status": "REJECTED"}, {"executedQty": 0.2},
    {"executedQty": None}, {"orderId": None}, {"side": "BUY"}, {"symbol": None},
    {"clientOrderId": "other"}, {"reduceOnly": False},
])
def test_unfilled_reduction_must_not_replace_full_stop(report):
    row = dict(orderId=12, status="FILLED", side="SELL", symbol="BTCUSDT", executedQty=0.4,
               clientOrderId="cut", reduceOnly=True)
    ex = SimpleNamespace(reduce_position=lambda *args: {"client_order_id": "cut", "order": row | report})
    actions, errors, replacements = [], [], []
    mgr = SimpleNamespace(active_stop_orders={}, sync_dynamic_stop_order=lambda *a, **kw: replacements.append(kw) or {"ok": True})
    old = dict(side="LONG", quantity=1, server_stop_price=10, stop_order_id="original")
    current = dict(old, quantity=0.6, server_stop_price=11)
    step = [dict(event="PARTIAL_TP_40PCT", symbol="BTCUSDT", closed_quantity=0.4)]
    assert not crypto_runner.sync_live_fsm_events(
        ex, step, stop_sync_mgr=mgr, positions={"BTCUSDT": current}, pre_positions={"BTCUSDT": old},
        live_armed=True, live_errors=errors, live_executions=actions,
    )
    assert not replacements and not actions and errors


def test_stop_updates_wait_for_confirmed_reduction_even_when_emitted_first():
    calls = []
    def replace(*args, **kwargs):
        calls.append(("stop", kwargs["quantity"]))
        return {"ok": True}
    def reduce(*args):
        calls.append(("reduce", args[-1]))
        return {"status": "REJECTED"}
    mgr = SimpleNamespace(active_stop_orders={}, sync_dynamic_stop_order=replace)
    events = [dict(event=name, symbol="BTCUSDT", closed_quantity=0.4)
              for name in ("HALF_RISK_ARMED", "PARTIAL_TP_40PCT", "BREAKEVEN_ARMED")]
    assert not crypto_runner.sync_live_fsm_events(
        SimpleNamespace(reduce_position=reduce), events, live_armed=True, stop_sync_mgr=mgr,
        positions={"BTCUSDT": dict(side="LONG", quantity=0.6, server_stop_price=11, stop_order_id="original")},
    )
    assert calls == [("reduce", 0.4)]


@pytest.mark.parametrize("action", ["CLOSED", "PARTIAL_TP"])
def test_explicit_failed_exit_cannot_be_booked_as_success(action):
    ex = SimpleNamespace(flatten_position=lambda *a: {"ok": False},
                         reduce_position=lambda *a: {"status": "REJECTED"})
    errors, done = [], []
    ok = crypto_runner.sync_live_fsm_events(
        ex, [dict(event=action, symbol="BTCUSDT", closed_quantity=1)],
        live_armed=True, live_errors=errors, live_executions=done,
    )
    assert not ok and errors and not done


@pytest.mark.parametrize("fallback", [True, False])
def test_initial_stop_refused_with_id_rolls_back(fallback, monkeypatch):
    ex = BinanceFuturesClient()
    ex._meta_cache["BTCUSDT"] = {"step_size": 0.001, "tick_size": 0.1}
    canceled = []

    def send(method, path, params):
        if method == "GET" and path.endswith("positionRisk"):
            return [{"symbol": "BTCUSDT", "positionAmt": "0"}]
        if method == "DELETE":
            canceled.append(params["orderId"])
            return {"orderId": 1, "status": "CANCELED", "executedQty": "0"}
        if params.get("type") == "LIMIT":
            return {"orderId": 1, "status": "NEW"}
        if params.get("type") == "STOP_MARKET":
            if fallback and not params.get("closePosition"):
                raise BrokerError("rejected", "-2022")
            return {"orderId": 2, "status": "REJECTED"}
        return {"code": 200}

    monkeypatch.setattr(ex, "_signed_request", send)
    with pytest.raises(BrokerError):
        ex.place_protected_entry(symbol="BTCUSDT", side="BUY", quantity=0.1, leverage=5,
                                 stop_price=58000, limit_price=60000, order_type="LIMIT")
    assert len(canceled) == 1
