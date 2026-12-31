"""只用本地虚构行情，验证四小时模拟委托是否有成交依据。"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.prism_core.alpha_x import crypto_runner as runner
from quant_system.research_os import institutional_portfolio_engine as engine
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from tests.quant_system.test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter

T = datetime(2024, 8, 1, 4, 0, 1, tzinfo=timezone.utc)
SYM = "BTCUSDT"


@pytest.fixture
def market(tmp_path, monkeypatch):
    ex = _FakeMetaCarry4hAdapter()
    now = SimpleNamespace(target=.10, price=100., mark=100., rate=.01, interval=3600, order=10, lag=0,
                          halted=False, maker=True, approved=True, quote=True)
    state = tmp_path / "state.json"
    cfg = tmp_path / "test.json"
    def bars(*args, **kwargs):
        t = (int(ex.observed_at.timestamp()) // 14400 - 1) * 14400
        return [dict(t=t, c=100., v=12., halted=now.halted)]
    def premium():
        m = dict(mark_price=now.mark, funding_interval_sec=now.interval)
        if now.rate is not None:
            m["last_funding_pct"] = now.rate
        return {SYM: m}
    def ticker():
        if not now.quote:
            return {}
        return {SYM: dict(last_price=now.price, last_trade_id=now.order,
                          observed_at_ms=int(ex.observed_at.timestamp()*1000)+now.lag)}
    def solve(panel, **kwargs):
        return {"ok": now.approved, "target_weights": {SYM: now.target},
                "as_of_ts": (int(ex.observed_at.timestamp()) // 14400 - 1) * 14400}
    monkeypatch.setattr(ex, "klines", bars)
    monkeypatch.setattr(ex, "premium_index", premium)
    monkeypatch.setattr(ex, "ticker_24hr", ticker)
    monkeypatch.setattr(engine, "compute_live_crypto_meta_carry_weights", solve)

    def run(seconds, *, realtime=False):
        ex.observed_at = T + timedelta(seconds=seconds)
        save_runtime_config(UserRuntimeConfig(
            venue="binance", execution_mode="paper", crypto_strategy_mode="meta_carry_4h",
            crypto_maker_only_entry=now.maker,
        ), cfg)
        return runner.run_alpha_x_cycle(
            venue_id="binance", symbols=[SYM], capital_usd=10_000, allow_live_execution=False, adapter=ex,
            state_path=state, attribution_path=tmp_path / "audit.json", runtime_config_path=cfg,
            kill_switch_path=tmp_path / "stop", now=None if realtime else ex.observed_at,
        )
    now.run = run
    now.state = state
    now.stop = tmp_path / "stop"
    return now


@pytest.mark.parametrize("start,lag", [(0, -59_000), (100, -50_000), (100, -1_000)])
def test_stop_price_follows_open_and_previous_update(market, start, lag):
    market.maker = False
    market.run(0)
    if start:
        market.run(start)
    market.mark, market.price, market.lag = None, 90., lag
    market.order += 1
    result = market.run(start + 10)
    assert bool(result["state"]["closed_trades"]) == (lag == -1_000)


def test_refreshing_a_stale_trade_number_cannot_fill_an_order(market):
    market.run(0)
    market.price = market.mark = 99.95
    market.lag = -120_000
    market.order += 1
    assert not market.run(30)["opened"]
    market.lag = 0
    assert not market.run(40)["opened"]


def test_future_trade_id_must_not_change_next_eligible_fill(market):
    market.run(0)
    market.price = market.mark = 99.95
    market.order += 50
    market.lag = 300_000
    assert not market.run(10)["opened"]
    market.order -= 49
    market.lag = 0
    assert market.run(11)["opened"]


def test_fetch_and_computation_are_not_part_of_the_pending_order(market, monkeypatch):
    class Clock(datetime):
        seconds = 0

        @classmethod
        def now(cls, tz=None):
            return T+timedelta(seconds=cls.seconds)

    solve = engine.compute_live_crypto_meta_carry_weights

    def delayed(*args, **kwargs):
        Clock.seconds = 15
        return solve(*args, **kwargs)

    with monkeypatch.context() as ctx:
        ctx.setattr(runner, "datetime", Clock)
        ctx.setattr(engine, "compute_live_crypto_meta_carry_weights", delayed)
        assert market.run(0, realtime=True)["state"]["meta_carry_pending"]
    market.price = market.mark = 99.95
    market.order += 1
    market.lag = -8_000
    assert not market.run(20)["opened"]
    market.order += 1
    market.lag = 0
    assert market.run(22)["opened"]


@pytest.mark.parametrize("missing", ["seen_ms", "paper_scope", "trade_id", "signal", "budget"])
def test_incomplete_pending_order_expires_on_reload(market, missing):
    market.run(0)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    if missing == "paper_scope":
        del book["paper_scope"]
    del book["meta_carry_pending"][SYM][missing]
    market.state.write_text(json.dumps(book), encoding="utf-8")
    market.price = market.mark = 99.95
    market.order += 1
    out = market.run(15)
    assert not out["opened"] and not out["state"]["meta_carry_pending"]


def test_legacy_account_can_post_new_orders_without_recertifying_its_history(market):
    market.run(0)
    book = json.loads(market.state.read_text(encoding="utf-8"))
    del book["paper_scope"]
    book.pop("meta_carry_pending")
    market.state.write_text(json.dumps(book), encoding="utf-8")
    assert market.run(14400)["state"]["meta_carry_pending"]
    market.price = market.mark = 99.95
    market.order += 1
    out = market.run(14415)
    assert out["opened"]
    assert not out["state"].get("paper_scope")
    assert not out["state"]["positions"][SYM].get("paper_scope")


def _equity(market, amount):
    book = json.loads(market.state.read_text(encoding="utf-8"))
    assert not book["positions"]
    book.update(wallet_balance_usd=amount, realized_pnl_usd=amount-10_000.)
    market.state.write_text(json.dumps(book), encoding="utf-8")


@pytest.mark.parametrize("amount,recover,next_day", [
    (9500., False, True), (9400., True, True), (7900., False, False),
])
def test_daily_halt_resets_at_midnight_without_relaxing_total_limit(market, amount, recover, next_day):
    market.maker, market.target = False, 0.
    market.run(0)
    _equity(market, amount)
    market.target = .1
    day = market.run(14400)
    assert not day["opened"]
    if recover:
        _equity(market, 9900.)
        assert not market.run(28800)["opened"]
    result = market.run(72000)
    assert bool(result["opened"]) == next_day
    assert result["state"]["peak_equity_usd"] >= 10_000
    assert result["state"]["max_drawdown_pct"] >= 5


def test_overnight_gap_counts_toward_new_daily_limit(market):
    market.maker, market.target = False, 0.
    market.run(0)
    _equity(market, 9490.)
    market.target = .1
    assert not market.run(72000)["opened"]
    assert market.run(72000 + 86400)["opened"]


@pytest.mark.parametrize("age,valid", [(200, True), (11500, False), (25000, False)])
def test_fast_stop_needs_a_mark_observed_after_open(market, age, valid):
    market.maker = False
    market.run(0)
    when = T+timedelta(seconds=10)
    ms = int(when.timestamp()*1000)
    snap = dict(mark_price=90., last_update_ms=ms, mark_update_ms=ms-age)
    feed = SimpleNamespace(all_snapshots=lambda: {SYM:snap})
    root = market.state.parent
    runner.step_ws_fast_positions(
        "binance", feed, state_path=market.state, attribution_path=root/"audit.json",
        runtime_config_path=root/"test.json", kill_switch_path=market.stop, now=when,
    )
    state = json.loads(market.state.read_text(encoding="utf-8"))
    assert bool(state["closed_trades"]) == valid



@pytest.mark.parametrize("source", ["premium", "push"])
def test_missing_or_old_mark_time_cannot_be_replaced_by_arrival_time(market, monkeypatch, source):
    market.maker = False
    market.run(0)
    collect = runner._collect_meta_carry_4h_panel

    def feed(ex, **kwargs):
        if source == "premium":
            kwargs["prem_cache"] = {SYM: dict(mark_price=90., observed_at_ms=None)}
        else:
            stamp = int(T.timestamp() * 1000)
            kwargs["ws_ticks"] = {SYM: dict(mark_price=90., mark_update_ms=stamp-100, last_update_ms=stamp+9000)}
        return collect(ex, **kwargs)

    monkeypatch.setattr(runner, "_collect_meta_carry_4h_panel", feed)
    assert not market.run(10)["state"]["closed_trades"]


@pytest.mark.parametrize("sign", [1, -1])
def test_order_waits_for_strict_cross_and_uses_the_original_limit(market, sign):
    market.target *= sign
    first = market.run(0)
    assert not first["opened"] and not first["state"]["positions"]
    assert first["state"]["fees_paid_usd"] == 0
    assert first["meta_carry_summary"]["pending_count"] == 1
    boundary = 100 - sign * .02
    market.price = boundary
    market.order += 1
    assert not market.run(30)["opened"]
    market.price = market.mark = 100 - sign * .04
    market.order += 1
    second = market.run(60)
    assert len(second["opened"]) == 1
    held = second["state"]["positions"][SYM]
    assert held["entry_price"] == pytest.approx(boundary)
    assert held["mark_price"] == market.mark
    assert held["funding_interval_sec"] == 3600
    assert second["meta_carry_summary"]["pending_count"] == 0
    assert not market.run(60)["opened"]


@pytest.mark.parametrize("case", ["future", "repeat", "past", "mark_only", "missing", "halt", "kill",
                                  "expired", "direction", "no_signal", "through_before_placement"])
def test_no_proof_or_invalidated_order_never_trades(market, case):
    if case == "through_before_placement":
        market.price = 99.8
    first = market.run(0)
    market.price = 99.5
    market.order += 1
    elapsed = 30
    if case == "future":
        market.lag = 1
    elif case == "repeat":
        elapsed = 0
    elif case == "past":
        market.order -= 1
    elif case == "mark_only":
        market.mark, market.price = 99., 100.
    elif case == "missing":
        market.quote = False
    elif case == "halt":
        market.halted = True
    elif case == "kill":
        market.stop.touch()
    elif case == "expired":
        elapsed = 14400
    elif case == "direction":
        market.target = -.10
    elif case == "no_signal":
        market.approved = False
    second = market.run(elapsed)
    assert not first["opened"] and not second["opened"]
    assert not second["state"]["positions"] and second["state"]["fees_paid_usd"] == 0
    if case in ("kill", "halt", "no_signal", "direction"):
        assert not second["state"].get("meta_carry_pending")
        market.halted = False
        market.approved = True
        market.stop.unlink(missing_ok=True)
        market.target = .10
        assert not market.run(60)["opened"]


def test_cross_through_stop_does_not_hide_an_immediate_loss(market):
    assert not market.run(0)["opened"]
    market.order += 1
    market.price = market.mark = 90.
    result = market.run(10)
    assert not result["state"]["positions"]
    closed, = result["state"]["closed_trades"]
    assert closed["reason"] == "SERVER_STOP_MARKET" and closed["exit_price"] == 90.
    assert result["state"]["equity_usd"] < 10000


def test_funding_interval_and_missing_rate(market):
    market.maker = False
    first = market.run(0)
    assert first["state"]["positions"][SYM]["funding_interval_sec"] == 3600
    market.rate = None
    assert market.run(3599)["state"]["funding_net_usd"] == 0
    market.rate = .01
    assert market.run(3600)["state"]["funding_net_usd"] == pytest.approx(-.10, abs=.001)
    assert market.run(3601)["state"]["funding_net_usd"] == pytest.approx(-.10, abs=.001)


def test_stale_exit_cannot_immediately_reopen_an_unchanged_target(market, monkeypatch):
    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "funding_settlement",
                        lambda self, symbol, start, end: (.01, 100.), raising=False)
    market.maker = False
    assert len(market.run(0)["opened"]) == 1
    same = market.run(16 * 3600)
    assert any(e.get("reason") == "TIME_STOP_STALE" for e in same["step_events"])
    assert not same["opened"] and not same["state"]["positions"]
    assert not market.run(16 * 3600+5)["opened"]
    assert len(market.run(20 * 3600)["opened"]) == 1


def test_missing_cost_blocks_new_risk_but_not_stale_exit(market):
    market.maker = False
    market.run(0)
    assert market.run(16 * 3600)["state"]["closed_funding_pending"]
    result = market.run(20 * 3600)
    assert not result["state"]["positions"] and not result["opened"]
    assert "资金费待核" in result["state"]["meta_carry_meta"]["guard_rejects"][0]


def test_out_of_sequence_signal_never_reverses_the_position(market):
    market.maker = False
    assert len(market.run(14400)["opened"]) == 1
    data = market.state.read_bytes()
    market.target = -.1
    result = market.run(0)
    assert not result["ok"] and market.state.read_bytes() == data


@pytest.mark.parametrize("row", [
    {"t": int(T.timestamp()) - 14401, "c": 500., "v": 1., "suspended": True},
    {"t": int(T.timestamp()) - 28801, "c": 500., "v": 1.},
])
def test_bad_close_is_not_a_mark(row):
    src = SimpleNamespace(klines=lambda *a, **kw: [row])
    args = dict(ref_now=T, received_at=T, symbols=[SYM], meta_cache={}, tik_cache={}, ws_ticks={},
                use_warehouse_backfill=False)
    assert SYM not in runner._collect_meta_carry_4h_panel(src, prem_cache={}, **args)[1]
    assert runner._collect_meta_carry_4h_panel(src, prem_cache={SYM: {"mark_price": 101}}, **args)[1][SYM] == 101
