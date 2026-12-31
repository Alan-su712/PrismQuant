"""融资和准入的离线回归。所有订单仅使用合成行情和临时账本。"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.engine import paper_validation as validation
from quant_system import __main__ as cli


NOW = datetime(2024, 3, 5, 15, tzinfo=timezone.utc)


def margin(tmp_path, **kwargs):
    return PaperBroker(tmp_path / "paper.json", clock=lambda: NOW, max_gross_leverage=1.5, **kwargs)


def test_margin_reservation_cannot_round_up_to_one_more_unit(tmp_path):
    broker = margin(tmp_path)
    broker.submit_limit("SPY", "BUY", 0.000001, 1)
    assert broker.available_buying_power() == 149.999999
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "BUY", 150, 1)
    broker.submit_limit("SPY", "BUY", 149.999999, 1)
    broker.sync({"SPY": Quote("SPY", 1, 1, 1, NOW)})
    assert len(broker.fills()) == 2 and broker.cash() == -50


def test_margin_charges_reduce_equity_before_leverage(tmp_path):
    broker = margin(tmp_path, fee_bps=100)
    broker.submit_limit("SPY", "BUY", 100, 1)
    assert broker.available_buying_power() == 48.5
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "BUY", 48.5, 1)
    broker.sync({"SPY": Quote("SPY", 1, 1, 1, NOW)})
    assert broker.available_buying_power() == 48.5


@pytest.mark.parametrize("loss", [0.000001, 0.5])
def test_margin_restart_rechecks_exact_limit(tmp_path, loss):
    broker = margin(tmp_path)
    broker.submit_limit("SPY", "BUY", 150, 1)
    broker._ledger["cash"] -= loss
    broker._save()
    resumed = margin(tmp_path)
    resumed.sync({"SPY": Quote("SPY", 1, 1, 1, NOW)})
    assert not resumed.fills()


def test_spread_loss_cannot_overrun_margin_at_execution(tmp_path):
    broker = margin(tmp_path)
    broker.submit_limit("SPY", "BUY", 150, 1)
    broker.sync({"SPY": Quote("SPY", 0.98, 1, 1, NOW)})
    assert not broker.fills()
    broker.sync({"SPY": Quote("SPY", 1, 1, 1, NOW)})
    assert len(broker.fills()) == 1


def test_future_quote_neither_executes_nor_increases_buying_power(tmp_path):
    broker = margin(tmp_path)
    broker.submit_limit("SPY", "BUY", 50, 1)
    broker.sync({"SPY": Quote("SPY", 1, 1, 1, NOW + timedelta(seconds=1))})
    assert not broker.fills()
    broker.sync({"SPY": Quote("SPY", 1, 1, 1, NOW)})
    assert broker.available_buying_power({"SPY": Quote("SPY", 5, 5, 5, NOW + timedelta(seconds=1))}) <= 100


def test_cannot_fill_order_created_after_clock(tmp_path):
    path = tmp_path / "later.json"
    PaperBroker(path, clock=lambda: NOW + timedelta(seconds=1)).submit_limit("SPY", "BUY", 1, 99)
    broker = PaperBroker(path, clock=lambda: NOW)
    broker.sync({"SPY": Quote("SPY", 99, 99, 99, NOW)})
    assert not broker.fills() and len(broker.open_orders()) == 1


@pytest.mark.parametrize("price,qty", [(0.125, 1200), (1.00006, 150)])
def test_auto_sizing_uses_the_final_order_price(tmp_path, price, qty):
    broker = margin(tmp_path)
    broker.sync({"SPY": Quote("SPY", price, price, price, NOW)})
    sized = broker.fit_margin_buy("SPY", qty, price, 6)
    if price == 0.125:
        assert sized == 1200
    assert broker.submit_limit("SPY", "BUY", sized, price)


def test_clock_rollback_cannot_borrow_a_later_spread(tmp_path):
    broker = margin(tmp_path)
    broker.sync({"SPY": Quote("SPY", 0.98, 1, 1, NOW)})
    broker._clock = lambda: NOW - timedelta(seconds=1)
    assert broker.fit_margin_buy("SPY", 150, 1, 6) == 150
    assert broker.submit_limit("SPY", "BUY", 150, 1)


@pytest.mark.parametrize("offset", [0, 1])
def test_future_bid_not_used_for_risk_or_cancelling_sell(tmp_path, offset):
    from quant_system.engine.journal import Journal
    from quant_system.engine.runner import TradingRunner

    broker = margin(tmp_path)
    broker.submit_limit("SPY", "BUY", 1, 100)
    broker.sync({"SPY": Quote("SPY", 100, 100, 100, NOW)})
    broker.submit_limit("SPY", "SELL", 1, 100)
    prices = {"SPY": Quote("SPY", 90, 90, 90, NOW + timedelta(seconds=offset))}
    runner = TradingRunner(mode="paper", broker=broker, market_client=SimpleNamespace(quotes=lambda _: prices),
                           journal=Journal(tmp_path / "logs"), status_path=tmp_path / "status.json",
                           kill_switch_path=tmp_path / "stop", clock=lambda: NOW)
    expected = 100 if offset else 90
    _, visible = runner._fetch_quotes(["SPY"])
    assert ("SPY" in visible) == ("SPY" in runner._last_quotes) == (offset == 0)
    assert broker.mark_equity(prices) == expected
    assert runner._refresh_risk_state(NOW, False, False, {}, prices).equity == expected
    runner._reconcile_stale_open_orders(NOW, prices)
    assert len(broker.open_orders()) == offset


SCOPE = dict(market="us_equity", venue="schwab", strategy_mode="core_index", paper_id="a" * 32)


def history(root, scope, *, other=None, ledger_name="ledger.json"):
    logs = root / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    ledger = root / ledger_name
    ledger.write_text(json.dumps(dict(initial_capital=100, cash=100, positions={}, fills=[], paper_scope=scope,
                                      updated_at="2024-04-30T00:00:00Z")),
                      encoding="utf8")
    rows = []
    for i in range(96):
        when = datetime(2024, 1, 2, 15, tzinfo=timezone.utc) + timedelta(days=i)
        record = scope if other is None or i < 48 else other
        rows.append(json.dumps(dict(event="loop", time=when.isoformat(), data={"mode": "paper", **record})))
    (logs / "cycles.jsonl").write_text("\n".join(rows) + "\n", encoding="utf8")
    return logs, ledger, root / "paper_validation.json"


@pytest.fixture
def automatic(tmp_path, monkeypatch):
    logs, ledger, report = history(tmp_path, SCOPE)
    monkeypatch.setattr(validation, "PAPER_LEDGER_PATH", ledger)
    monkeypatch.setattr(validation, "PAPER_VALIDATION_PATH", report)
    monkeypatch.setattr(validation, "LOGS_DIR", logs)
    monkeypatch.setattr(cli, "PAPER_VALIDATION_PATH", report)
    return tmp_path


def admit():
    return cli.check_live_gate(isatty_fn=lambda: True, read_line_fn=lambda _: cli.LIVE_CONFIRM_PHRASE)[0]


@pytest.mark.parametrize("other", [
    {}, SCOPE | {"strategy_mode": "intraday"}, SCOPE | {"market": "crypto_spot"},
    SCOPE | {"venue": "ibkr"}, SCOPE | {"paper_id": "b" * 32}, SCOPE | {"dry_run_orders": True},
])
def test_disjoint_evidence_cannot_be_pooled(automatic, other):
    history(automatic, SCOPE, other=other)
    assert not validation.validate_paper()["pass"]
    assert not admit()


@pytest.mark.parametrize("field,value", [
    ("strategy_mode", "intraday"), ("market", "crypto_spot"), ("venue", "ibkr"),
    ("paper_id", "b" * 32), ("checked_at", "2024-02-01T00:00:00+00:00"),
])
def test_report_cannot_borrow_another_scope_or_later_evidence(automatic, field, value):
    report = validation.validate_paper()
    assert report["pass"] and admit()
    report[field] = value
    validation.PAPER_VALIDATION_PATH.write_text(json.dumps(report), encoding="utf8")
    assert not admit()


def test_replacing_ledger_invalidates_old_report(automatic):
    assert validation.validate_paper()["pass"] and admit()
    history(automatic, SCOPE | {"paper_id": "b" * 32})
    assert not admit()


@pytest.mark.parametrize("scope", [{}, SCOPE | {"strategy_mode": "intraday"}, SCOPE | {"venue": "ibkr"}])
def test_ledger_must_belong_to_the_logged_strategy(automatic, scope):
    ledger = validation.PAPER_LEDGER_PATH
    body = json.loads(ledger.read_text(encoding="utf8"))
    body["paper_scope"] = scope
    ledger.write_text(json.dumps(body), encoding="utf8")
    assert not validation.validate_paper()["pass"]


@pytest.mark.parametrize("confirmed", [True, "false", 1])
def test_manual_terminal_cannot_use_automated_approval(automatic, monkeypatch, confirmed):
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
    from quant_system.trading_terminal import service

    assert validation.validate_paper()["pass"]
    save_runtime_config(UserRuntimeConfig(venue="schwab"), automatic / "cfg.json")
    calls = []
    terminal = service.TradingTerminalService(
        runtime_dir=automatic / "terminal", runtime_config_path=automatic / "cfg.json",
        security_vault=SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}),
        kill_switch_path=automatic / "stop", live_ledger_path=automatic / "demo.json",
    )
    monkeypatch.setattr(service, "_utc_now", lambda: NOW)
    monkeypatch.setattr(terminal, "get_book_and_trades", lambda *a, **kw: dict(
        symbol="SPY", market="tradfi", venue="schwab", product_type="equity", feed_source="schwab_l1_live",
        healthy=True, realtime=True, quote_executable=True, bid=50, ask=50, quote_time_ms=int(NOW.timestamp() * 1000),
    ))
    monkeypatch.setattr(terminal, "_dispatch_live_order", lambda **kw: calls.append(kw) or {"order_id": "demo"})
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    status, _ = terminal.submit_order(market="tradfi", symbol="SPY", side="BUY", order_type="LIMIT",
                                     size_mode="asset", amount=1, limit_price=50, mode="live",
                                     live_confirmed=confirmed, confirm_symbol="SPY", session_check=lambda: True)
    assert not calls and status == 403


@pytest.mark.parametrize("flag", ["kill_switch", "safe_paused", "cycle_exit_error"])
def test_stopped_cycles_are_not_qualified(automatic, flag):
    history(automatic, SCOPE, other=SCOPE | {flag: True})
    assert not validation.validate_paper()["pass"] and not admit()


def test_live_entry_cannot_use_runtime_unlock(monkeypatch):
    from quant_system.engine import runner
    from quant_system import runtime_config

    calls = []
    monkeypatch.setattr(runtime_config, "load_runtime_config", lambda: runtime_config.UserRuntimeConfig(
        venue="schwab", live_unlock_all_strategies=True,
    ))
    monkeypatch.setattr(runner, "_acquire_lock_with_handoff", lambda *a, **kw: calls.append(1))
    with pytest.raises(ValueError):
        runner.run("live", strategy="core_index")
    assert not calls


@pytest.mark.parametrize("case", ["future_fill", "future_update", "future_order", "rollback"])
def test_account_clock_and_fill_prefix(automatic, case):
    path = validation.PAPER_LEDGER_PATH
    empty = json.loads(path.read_text(encoding="utf8"))
    body = dict(empty, cash=99, positions={"SPY": {"quantity": 1}},
                fills=[dict(symbol="SPY", side="BUY", price=1, quantity=1, timestamp=NOW.isoformat())])
    path.write_text(json.dumps(body), encoding="utf8")
    assert validation.validate_paper()["pass"] and admit()
    future = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    if case == "future_fill":
        body["fills"][0]["timestamp"] = future
    elif case == "future_update":
        body["updated_at"] = future
    elif case == "future_order":
        body["open_orders"] = [dict(created_at=future)]
    else:
        body = empty
    path.write_text(json.dumps(body), encoding="utf8")
    assert not admit()


def test_old_writer_cannot_restore_old_scope_or_position(tmp_path):
    path = tmp_path / "ledger.json"
    scope = validation.paper_scope("schwab", "core_index")
    first = PaperBroker(path, paper_scope=scope)
    old = PaperBroker(path, paper_scope=scope)
    first.submit_limit("SPY", "BUY", 1, 10)
    with pytest.raises(BrokerError):
        old.submit_limit("QQQ", "BUY", 1, 10)
    assert PaperBroker(path, paper_scope=scope).open_orders()[0].symbol == "SPY"


@pytest.fixture
def manual(tmp_path, monkeypatch, manual_history):
    from quant_system.trading_terminal import service

    calls = []
    terminal = service.TradingTerminalService(
        runtime_dir=tmp_path / "terminal", runtime_config_path=tmp_path / "cfg.json",
        security_vault=SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}),
        kill_switch_path=tmp_path / "stop", live_ledger_path=tmp_path / "demo.json",
    )
    manual_history(terminal)
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    monkeypatch.setattr(service, "_utc_now", lambda: NOW)
    monkeypatch.setattr(service, "fetch_market_klines", lambda **kw: {"ok": True, "candles": []})
    raw = dict(quote=dict(bidPrice=50, askPrice=50, lastPrice=50, quoteTime=int(NOW.timestamp() * 1000)),
               realtime=True)
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    monkeypatch.setattr(terminal, "_dispatch_live_order", lambda **kw: calls.append(kw) or {"order_id": "demo"})
    return terminal, calls, raw


def submit(terminal, **kwargs):
    request = dict(market="tradfi", symbol="SPY", side="BUY", order_type="LIMIT", size_mode="asset",
                   session_check=lambda: True,
                   amount=1, limit_price=50, mode="live", live_confirmed=True, confirm_symbol="SPY")
    return terminal.submit_order(**(request | kwargs))[0]


@pytest.mark.parametrize("case", ["future", "no_clock", "last_only", "delayed", "extended", "valid"])
def test_quote_provenance_for_manual_live_and_paper(manual, case):
    terminal, calls, raw = manual
    if case == "future":
        raw["quote"]["quoteTime"] += 1000
    elif case == "last_only":
        del raw["quote"]["askPrice"]
    elif case == "no_clock":
        del raw["quote"]["quoteTime"]
    elif case == "delayed":
        raw["realtime"] = False
    elif case == "extended":
        raw["extended"] = dict(raw["quote"], quoteTime=raw["quote"]["quoteTime"] + 1000)
    ok = case == "valid"
    assert (submit(terminal) == 200) == ok
    assert len(calls) == int(ok)
    assert (submit(terminal, mode="paper") == 200) == ok
    assert len(terminal._tradfi_paper.fills()) == int(ok)


@pytest.mark.parametrize("bad", [
    {"live_confirmed": "false"}, {"live_confirmed": 1}, {"size_mode": "usx"},
    {"limit_price": None}, {"amount": 2.0001}, {"amount": 2.0001, "limit_price": 49.997},
])
def test_manual_invalid_request_cannot_reach_dispatch(manual, bad):
    terminal, calls, _ = manual
    assert submit(terminal, **bad) >= 400 and not calls


@pytest.mark.parametrize("case", ["kill", "sealed", "report", "position", "working", "valid"])
def test_submission_rechecks_after_account_sync(manual, monkeypatch, case):
    from quant_system.broker.base import OpenOrder, Position
    from quant_system.broker.live_broker import LiveBroker
    from quant_system.broker.schwab_client import SchwabClient

    terminal, calls, _ = manual
    monkeypatch.delattr(terminal, "_dispatch_live_order")
    state = {"enrolled": True, "sealed": False}
    terminal._security_vault = SimpleNamespace(status=lambda: state)
    positions = {"QQQ": Position("QQQ", 1, 80, 80)} if case == "position" else {}
    orders = ([OpenOrder("work", "QQQ", "BUY", 1, 0, 80, "WORKING", NOW)] if case == "working" else [])

    def snapshot(account):
        if case == "kill":
            terminal._kill_switch_path.touch()
        elif case == "sealed":
            state["sealed"] = True
        elif case == "report":
            (terminal._runtime_dir / "paper_validation.json").write_text("{}", encoding="utf8")
        return "demo", 100, positions

    def place(*args, **kwargs):
        calls.append(1)
        orders.append(OpenOrder("demo", "SPY", "BUY", 1, 0, 50, "WORKING", NOW))
        return "demo"

    venue = SchwabClient(client_factory=lambda: None)
    venue.account_snapshot = snapshot
    venue.open_orders = lambda *a, **k: list(orders)
    venue.place_limit = place
    terminal._live_broker_factory = lambda path: LiveBroker(venue, ledger_path=path, clock=lambda: NOW)
    assert (submit(terminal) == 200) == (case == "valid")
    assert len(calls) == int(case == "valid")
    body = json.loads(terminal._live_ledger_path.read_text(encoding="utf8"))
    assert not body.get("pending_intents")


def test_strategy_switch_requires_a_new_ledger(tmp_path):
    path = tmp_path / "account.json"
    original = validation.paper_scope("schwab", "core_index")
    first = PaperBroker(path, paper_scope=original)
    assert first.paper_scope()["paper_id"]
    assert PaperBroker(path, paper_scope=original).paper_scope() == first.paper_scope()
    other = PaperBroker(path, paper_scope=validation.paper_scope("ibkr", "core_index"))
    assert not other.paper_scope()
    other.submit_limit("SPY", "BUY", 1, 1)
    assert not PaperBroker(path, paper_scope=original).paper_scope()


def test_valid_new_fill_does_not_rewrite_accepted_history(automatic):
    assert validation.validate_paper()["pass"] and admit()
    account = PaperBroker(validation.PAPER_LEDGER_PATH, paper_scope=validation.paper_scope("schwab", "core_index"))
    account.submit_limit("SPY", "BUY", 1, 10)
    account.sync({"SPY": Quote("SPY", 10, 10, 10, datetime.now(timezone.utc))})
    assert account.fills() and admit()


@pytest.mark.parametrize("case", ["unbound", "venue", "mode", "strategy", "id", "duplicate",
                                  "future", "earlier", "too_few", "valid"])
def test_futures_proof_is_distinct_and_as_of(tmp_path, futures_history, case):
    from quant_system.crypto_derivs.futures_risk_guard import CryptoLiveGate

    path = futures_history()
    data = json.loads(path.read_text(encoding="utf8"))
    rows = data["closed_trades"]
    if case == "unbound":
        data = {"fills": [{}] * 5}
    elif case == "venue":
        data["venue"] = "okx"
    elif case == "mode":
        data["execution_mode"] = "live"
    elif case == "strategy":
        data["strategy_mode"] = "meta_carry_4h"
    elif case == "id":
        rows[-1]["paper_scope"]["paper_id"] = "d" * 32
    elif case == "duplicate":
        rows[-1] = rows[0]
    elif case == "future":
        rows[-1]["closed_utc"] = (NOW + timedelta(seconds=1)).isoformat()
    elif case == "earlier":
        rows[-1]["closed_utc"] = "2024-01-01T15:00:00+00:00"
    elif case == "too_few":
        rows.pop()
    path.write_text(json.dumps(data), encoding="utf8")
    result = CryptoLiveGate.check(
        venue_id="binance", strategy_mode="alpha_x", now=NOW,
        futures_paper_ledger_path=path, kill_switch_path=tmp_path / "stop", min_paper_trades=0,
    )
    assert result["passed"] == (case == "valid")


def test_carry_only_sees_closed_bars_and_past_ticks():
    from quant_system.prism_core.alpha_x.crypto_runner import _collect_meta_carry_4h_panel

    sec = int(NOW.timestamp())
    bars = [dict(t=sec + offset, o=px, h=px, l=px, c=px, v=1)
            for offset, px in [(-14400, 10), (-14399, 20), (14400, 30)]]
    source = SimpleNamespace(klines=lambda *a, **k: bars)
    tick = dict(mark_price=100, last_update_ms=sec * 1000 + 1)
    kwargs = dict(ref_now=NOW, symbols=["BTCUSDT"], meta_cache={}, prem_cache={}, tik_cache={},
                  ws_ticks={"BTCUSDT": tick}, use_warehouse_backfill=False)
    bars.append(dict(t=(sec - 14400) * 1000 + 1, o=60, h=60, l=60, c=60, v=1))
    panel, marks, *_ = _collect_meta_carry_4h_panel(source, **kwargs)
    assert [bar["c"] for bar in panel["BTCUSDT"]] == [10] and marks["BTCUSDT"] == 10
    kwargs["prem_cache"]["BTCUSDT"] = {"mark_price": 97, "observed_at_ms": sec * 1000 + 1}
    kwargs["tik_cache"]["BTCUSDT"] = {"last_price": 98}
    assert _collect_meta_carry_4h_panel(source, **kwargs)[1]["BTCUSDT"] == 10
    kwargs["prem_cache"]["BTCUSDT"]["observed_at_ms"] -= 1
    assert _collect_meta_carry_4h_panel(source, **kwargs)[1]["BTCUSDT"] == 97
    tick["last_update_ms"] -= 1
    assert _collect_meta_carry_4h_panel(source, **kwargs)[1]["BTCUSDT"] == 100


@pytest.mark.parametrize("count", [0, 4])
def test_denied_futures_run_does_not_simulate_live_position(tmp_path, futures_history, count):
    from quant_system.prism_core.alpha_x import crypto_runner

    futures_history(count=count)
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(dict(venue="binance", execution_mode="live", live_auto_trade_enabled=True,
                                   dry_run_orders=False, crypto_strategy_mode="alpha_x")), encoding="utf8")
    path = tmp_path / "live.json"
    raw = json.dumps({"execution_mode": "live", "positions": {"BTCUSDT": {"entry_price": 100}}})
    path.write_text(raw, encoding="utf8")
    adapter = SimpleNamespace(has_credentials=lambda: True)
    result = crypto_runner.run_alpha_x_cycle(
        venue_id="binance", allow_live_execution=True, runtime_config_path=cfg,
        state_path=path, adapter=adapter, now=NOW, kill_switch_path=tmp_path / "stop",
    )
    assert not result["ok"] and not result["opened"] and not result["live_executions"]
    assert path.read_text(encoding="utf8") == raw


def test_simplified_manual_feed_is_display_only(manual, monkeypatch):
    from quant_system.broker import schwab_client

    terminal, calls, _ = manual
    monkeypatch.delattr(terminal, "_fetch_schwab_raw_quote")
    client = SimpleNamespace(_call_client=lambda *a, **k: {}, _json=lambda *args: {},
                             quotes=lambda _: {"SPY": Quote("SPY", 50, 50, 50, NOW)})
    monkeypatch.setattr(schwab_client, "SchwabClient", lambda: client)
    assert submit(terminal) == submit(terminal, mode="paper") == 409
    assert not calls and not terminal._tradfi_paper.fills()


@pytest.mark.parametrize("foreign", ["ibkr", None])
def test_automatic_runner_emits_only_usable_evidence(tmp_path, monkeypatch, foreign):
    from quant_system.config import Settings
    from quant_system.engine.journal import Journal
    from quant_system.engine.runner import TradingRunner

    logs = tmp_path / "logs"
    ledger = tmp_path / "paper.json"
    now = NOW
    offset = 0
    broker = PaperBroker(ledger, clock=lambda: now, paper_scope=validation.paper_scope("schwab", "core_index"))
    market = SimpleNamespace(venue_id="schwab", quotes=lambda _: {
        "SPY": Quote("SPY", 100, 100, 100, now + timedelta(milliseconds=offset)),
    })
    runner = TradingRunner(
        mode="paper", broker=broker, market_client=market, clock=lambda: now,
        settings=Settings(mode="paper", universe=("SPY",), strategy_mode="core_index"),
        journal=Journal(logs), status_path=tmp_path / "status.json", kill_switch_path=tmp_path / "stop",
        alpha_state_path=tmp_path / "alpha.json", swing_state_path=tmp_path / "swing.json",
    )
    monkeypatch.setattr(runner, "_swing_intents", lambda *a: ([], [], {}))
    monkeypatch.setattr(runner.risk_filter, "needs_refresh", lambda _: False)
    for i in range(6):
        now = datetime(2024, 3, 4 + i, 15, tzinfo=timezone.utc)
        offset = int(i == 1)
        runner.dry_run_orders = i == 2
        market.venue_id = foreign if i == 3 else "schwab"
        if market.venue_id is None:
            del market.venue_id
        runner.run_cycle(force_active=(i == 4))
        assert runner.consecutive_errors == 0
        status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
        assert status.get("paper_scope", {}) == runner._paper_evidence()
        assert status["dry_run"] is (i == 2)
        assert status["venue"] == getattr(market, "venue_id", None)
        assert status["domain"] == ("tradfi" if status["venue"] else None)
        assert datetime.fromisoformat(status["heartbeat_utc"]) == now
    progress = validation.paper_progress(logs_dir=logs, ledger_path=ledger, refresh=True)
    assert (progress["calendar_days"], progress["trading_days"]) == (2, 1)


def test_cli_live_authorization_is_local_to_one_call(automatic, monkeypatch):
    from quant_system import runtime_config as config, secrets_store
    from quant_system.engine import runner

    assert validation.validate_paper()["pass"]
    calls = []
    vault = SimpleNamespace(is_enrolled=lambda: True, status=lambda: {"enrolled": True, "sealed": False})
    monkeypatch.setattr(secrets_store, "get_vault_for_secrets_path", lambda _: vault)
    monkeypatch.setattr(runner, "get_vault_for_secrets_path", lambda _: vault)
    monkeypatch.setattr(cli.sys, "stdin", SimpleNamespace(isatty=lambda: True))
    monkeypatch.setattr("builtins.input", lambda _: cli.LIVE_CONFIRM_PHRASE)
    monkeypatch.setattr(runner, "_acquire_lock_with_handoff", lambda *a, **kw: calls.append(1))
    # 在实例锁边界使用替身，既不构造交易客户端，也不读取账户。
    monkeypatch.setattr(config, "DEFAULT_RUNTIME_CONFIG_PATH", automatic / "authorized.json")
    assert cli.main(["live", "--venue", "schwab"]) == 2 and not calls
    config.save_runtime_config(config.UserRuntimeConfig(execution_mode="live", live_auto_trade_enabled=True))
    assert cli.main(["live", "--venue", "ibkr"]) == 2 and not calls
    assert cli.main(["live", "--venue", "schwab"]) == 2 and len(calls) == 1
    assert runner._live_admission.get() is None
    with pytest.raises(ValueError):
        runner.run("live", strategy="core_index", venue="schwab")
    assert len(calls) == 1
