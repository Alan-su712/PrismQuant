"""美股模拟盘更换策略、同月重复执行及休市重启。只操作临时账本。"""

import json
from datetime import timedelta

import pytest

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.engine.paper_validation import paper_scope
from tests.quant_system.test_dual_speed_runner import _at, _Clock, _Feed, _runner, _state

NEW = "allweather_hrp_dual_mom"
OLD = "pure_math_cta"


def account(tmp_path, strategy=NEW):
    clock = _Clock(_at(2024, 5, 28))
    feed = _Feed(clock)
    feed.venue_id = "schwab"
    runner, broker = _runner(tmp_path, strategy, clock, feed, us_session_mode="23h")
    broker._ledger["positions"] = {"SHY": {"quantity": 1.0, "avg_price": 100.}}
    broker._ledger["cash"] = 0.
    broker._save()
    return runner, broker, clock


@pytest.mark.parametrize("owner", [
    {},
    {"strategy_mode": OLD, "mode": "paper", "venue": "schwab"},
    {"strategy_mode": NEW, "mode": "paper", "venue": "ibkr"},
    {"strategy_mode": NEW, "mode": "live", "venue": "schwab"},
])
def test_previous_monthly_decision_is_not_this_strategy(tmp_path, owner):
    runner, broker, clock = account(tmp_path)
    old = {"last_rebalance_ym": "2024-05", "updated_at": _at(2024, 5, 10).isoformat(), **owner}
    runner.swing_state_path.write_text(json.dumps(old), encoding="utf-8")
    runner._swing_targets = lambda *_: {"AAPL": .4, "MSFT": .4}
    runner.run_cycle()
    assert not runner._last_error
    assert [(o.symbol, o.side) for o in broker.open_orders()] == [("SHY", "SELL")]
    assert _state(tmp_path) == old


@pytest.mark.parametrize("strategy", [OLD, NEW])
def test_monthly_completion_is_bound_and_survives_restart(tmp_path, strategy):
    runner, broker, clock = account(tmp_path, strategy)
    runner._swing_targets = lambda *_: {"SHY": 1.}
    runner.run_cycle()
    assert not runner._last_error
    flag = _state(tmp_path)
    assert flag["last_rebalance_ym"] == "2024-05"
    assert flag["strategy_mode"] == strategy and flag["mode"] == "paper" and flag["venue"] == "schwab"
    again, same = _runner(tmp_path, strategy, clock, runner.market)
    again._swing_targets = lambda *_: {"AAPL": .4, "MSFT": .4}
    again.run_cycle()
    assert not again._last_error and not same.open_orders() and not same.fills()
    assert _state(tmp_path) == flag


def test_unresolved_reduction_does_not_end_the_month(tmp_path):
    runner, broker, clock = account(tmp_path)
    runner._swing_targets = lambda *_: {"SHY": .2, "AAPL": .3}
    runner.market.quotes = lambda symbols: {"AAPL": Quote("AAPL", 99., 101., 100., clock.now)}
    runner.run_cycle()
    assert not runner._last_error and not broker.open_orders()
    assert not _state(tmp_path)


def test_disappearing_quote_does_not_finish_the_month(tmp_path):
    runner, broker, clock = account(tmp_path)
    runner._swing_targets = lambda *_: {"SHY": 1.0}
    runner.market.quotes = lambda _: {}
    runner.run_cycle()
    assert not runner._last_error and not broker.open_orders()
    assert not _state(tmp_path)


def test_paper_closure_keeps_last_valuation_after_restart(tmp_path):
    runner, broker, clock = account(tmp_path)
    broker.sync({"SHY": Quote("SHY", 97., 99., 98., clock.now)})
    clock.now += timedelta(days=4)
    restarted, same = _runner(tmp_path, NEW, clock, runner.market)
    snap = restarted.run_cycle()
    assert not snap["session_open"] and not same.open_orders()
    assert snap["equity"] == pytest.approx(98.)
    assert snap["positions"]["SHY"]["market_value"] == pytest.approx(98.)
    assert snap["equity_source"] == "paper_daily" and snap["equity_as_of"] == "2024-05-28"
    assert same.positions()["SHY"].avg_price == 100.


def test_future_book_cannot_reprice_a_closed_session(tmp_path):
    runner, broker, clock = account(tmp_path)
    asof = clock.now
    clock.now += timedelta(days=6)
    broker.sync({"SHY": Quote("SHY", 1., 3., 2., clock.now)})
    clock.now = asof + timedelta(days=4)
    restarted, _ = _runner(tmp_path, NEW, clock, runner.market)
    snap = restarted.run_cycle()
    assert snap["equity"] != 2. and snap.get("equity_source") != "paper_daily"


def test_missing_quote_does_not_rewrite_daily_loss(tmp_path):
    runner, broker, clock = account(tmp_path)
    broker.sync({"SHY": Quote("SHY", 97., 99., 98., clock.now)})
    clock.now += timedelta(seconds=30)
    broker.sync({})
    assert broker.daily_equity()["2024-05-28"]["last_equity"] == pytest.approx(98.)


@pytest.mark.parametrize("case", ["forward", "earlier", "simultaneous", "expired", "changed", "elsewhere"])
def test_only_fresh_orders_from_the_same_plan_can_fill(tmp_path, case):
    clock = _Clock(_at(2024, 5, 28))
    venue = "ibkr" if case == "elsewhere" else "schwab"
    strategy = NEW if case == "changed" else OLD
    ledger = tmp_path / "paper.json"
    source = PaperBroker(ledger, clock=clock, initial_capital=1000., paper_scope=paper_scope("schwab", OLD))
    source.submit_limit("QQQ", "BUY", 1., 100.)
    old = clock.now
    clock.now += timedelta(seconds=181 if case == "expired" else 1)
    feed = _Feed(clock)
    feed.venue_id = venue
    timestamp = {"earlier": old - timedelta(seconds=1), "simultaneous": old}.get(case, clock.now)
    feed.quotes = lambda _: {"QQQ": Quote("QQQ", 99.98, 100., 99.99, timestamp)}
    runner, _ = _runner(tmp_path, strategy, clock, feed)
    broker = PaperBroker(ledger, clock=clock, paper_scope=paper_scope(venue, strategy))
    runner.broker = broker
    runner._swing_targets = lambda *_: {}
    runner.run_cycle()
    assert not runner._last_error
    assert len(broker.fills()) == (1 if case == "forward" else 0)
    assert broker.cash() == (900. if case == "forward" else 1000.)
    if case in ("expired", "changed", "elsewhere"):
        assert not broker.open_orders()


@pytest.mark.parametrize("strategy", [OLD, NEW])
@pytest.mark.parametrize("rotate", [True, False])
def test_overnight_new_month_does_not_force_cut_or_block_a_real_change(tmp_path, strategy, rotate):
    runner, broker, clock = account(tmp_path, strategy)
    clock.now = _at(2024, 4, 30)
    runner._swing_targets = lambda *_: {"SHY": 1.}
    runner.run_cycle()
    assert _state(tmp_path)["last_rebalance_ym"] == "2024-04"
    clock.now = _at(2024, 4, 30, 21, 30)
    if rotate:
        runner._swing_targets = lambda *_: {"AAPL": .25}
    runner.run_cycle()
    assert not runner._last_error
    assert [(o.symbol, o.side) for o in broker.open_orders()] == ([("SHY", "SELL")] if rotate else [])


@pytest.mark.parametrize("strategy", [OLD, NEW])
@pytest.mark.parametrize("bad", ["crossed", "stale", "future"])
def test_bad_market_cannot_trigger_stop_or_replace_valuation(tmp_path, strategy, bad):
    runner, broker, clock = account(tmp_path, strategy)
    broker._ledger["positions"] = {"QQQ": {"quantity": 1., "avg_price": 100.}}
    runner._swing_targets = lambda *_: {}
    age = {"stale": runner.settings.max_quote_age_s + 1, "future": -1, "crossed": 0}[bad]
    stamp = clock.now - timedelta(seconds=age)
    runner.market.quotes = lambda _: {"QQQ": Quote("QQQ", 50., 49. if bad == "crossed" else 51., 50., stamp)}
    status = runner.run_cycle()
    assert not runner._last_error and not broker.open_orders() and not broker.fills()
    assert "QQQ" not in runner._last_quotes and not broker.daily_equity()
    assert status["equity"] == 100.


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_only_later_quote_may_cancel_a_sell(tmp_path, delta):
    runner, broker, clock = account(tmp_path)
    broker.submit_limit("SHY", "SELL", 1., 100.)
    runner._swing_targets = lambda *_: {}
    stamp = clock.now + timedelta(seconds=delta)
    clock.now += timedelta(seconds=2)
    runner.market.quotes = lambda _: {"SHY": Quote("SHY", 94., 96., 95., stamp)}
    runner.run_cycle()
    assert not runner._last_error and not broker.fills()
    assert bool(broker.open_orders()) == (delta <= 0)


def test_sale_with_missing_mark_cannot_transfer_old_total_to_remaining_stock(tmp_path):
    _, broker, clock = account(tmp_path)
    broker._ledger["positions"]["QQQ"] = {"quantity": 1., "avg_price": 100.}
    broker.sync({s: Quote(s, 119., 121., 120., clock.now) for s in ("QQQ", "SHY")})
    broker._ledger.pop("last_marks")
    broker.submit_limit("QQQ", "SELL", 1., 110.)
    clock.now += timedelta(seconds=1)
    broker.sync({"QQQ": Quote("QQQ", 110., 112., 111., clock.now)})
    assert set(broker.positions()) == {"SHY"} and broker.cash() == 110.
    assert broker.closing_values(clock.now) is None


def test_new_ledger_cannot_inherit_month_from_mixed_account(tmp_path):
    runner, _, clock = account(tmp_path)
    for name in ("first", "second"):
        path = tmp_path / (name + ".json")
        source = PaperBroker(path, clock=clock, paper_scope=paper_scope("schwab", OLD))
        symbol = "SHY" if name == "first" else "QQQ"
        source._ledger.update(cash=0., positions={symbol: {"quantity": 1., "avg_price": 100.}})
        source._save()
        runner.broker = PaperBroker(path, clock=clock, paper_scope=paper_scope("schwab", NEW))
        runner._swing_targets = lambda *_: {"SHY": 1.}
        runner.run_cycle()
        assert not runner._last_error and not runner._paper_evidence()
        if name == "first":
            assert _state(tmp_path)["rebalance_id"] == runner.broker.rebalance_id
    assert [(o.symbol, o.side) for o in runner.broker.open_orders()] == [("QQQ", "SELL")]
