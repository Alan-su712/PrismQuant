"""模拟盘主循环在下载历史数据时也应处理已穿越的保护价。"""
import json
import threading
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from quant_system.engine import runner as supervisor
from quant_system.prism_core.alpha_x import crypto_runner as runner
from quant_system.prism_core.realtime import ws_stream as ws
from tests.quant_system.test_meta_carry_paper_orders import SYM, T
from tests.quant_system import test_meta_carry_paper_orders as orders

market = orders.market
from tests.quant_system.test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter


@pytest.mark.parametrize("px,offset,expected", [(90., 10, True), (100., 10, False), (90., 11, False)])
def test_daemon_watches_during_slow_read(market, monkeypatch, px, offset, expected):  # noqa: F811
    market.maker = False
    assert market.run(0)["opened"]
    when = T + timedelta(seconds=10)
    parent = market.state.parent
    ready = threading.Event()
    checked = threading.Event()
    result = {}

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return when.astimezone(tz)

    def quotes():
        if not ready.is_set():
            return {}
        stamp = int((T + timedelta(seconds=offset)).timestamp() * 1000)
        return {SYM: dict(mark_price=px, mark_update_ms=stamp, last_update_ms=int(when.timestamp() * 1000))}

    def history(*args):
        ready.set()
        result["checked"] = checked.wait(3)
        ready.clear()
        return [0.]

    fast, slow = runner.step_ws_fast_positions, runner.run_alpha_x_cycle

    def step(*args, **kwargs):
        assert kwargs.get("allow_live_execution") is False
        res = fast(*args, **kwargs)
        if ready.is_set():
            result["fast"] = res
            checked.set()
        return res

    def cycle(**kwargs):
        if kwargs.get("now") is not None:
            return slow(**kwargs)
        result["cycle"] = market.run(5)
        raise KeyboardInterrupt

    feed = SimpleNamespace(all_snapshots=quotes)
    monkeypatch.setattr(runner, "datetime", Clock)
    monkeypatch.setattr(runner, "crypto_alpha_state_path", lambda *a, **kw: market.state)
    monkeypatch.setattr(runner, "crypto_attribution_path", lambda *a: parent / "audit.json")
    monkeypatch.setattr(runner, "crypto_paper_lock_path", lambda *a: parent / "run.lock")
    monkeypatch.setattr(runner, "get_realtime_feed", lambda *a, **kw: feed)
    monkeypatch.setattr(runner, "get_vault_for_secrets_path", lambda *a: SimpleNamespace(status=lambda: {}))
    monkeypatch.setattr(supervisor, "_acquire_single_instance_lock", lambda *a: True)
    monkeypatch.setattr(supervisor, "_release_single_instance_lock", lambda *a: None)
    monkeypatch.setattr(_FakeMetaCarry4hAdapter, "settled_funding_4h", history, raising=False)
    monkeypatch.setattr(runner, "run_alpha_x_cycle", cycle)
    monkeypatch.setattr(runner, "step_ws_fast_positions", step)
    assert runner.run_crypto_paper_daemon(venue_id="binance", runtime_config_path=parent / "test.json",
                                           kill_switch_path=market.stop) == 0
    assert result["checked"]
    assert not result["fast"]["live_armed"] and not result["fast"]["live_executions"]
    state = json.loads(market.state.read_bytes())
    if expected:
        assert result["cycle"]["error"] == "PAPER_STATE_CHANGED"
        assert not state["positions"] and len(state["closed_trades"]) == 1
        assert state["closed_trades"][0]["reason"] == "SERVER_STOP_MARKET"
    else:
        assert result["cycle"]["ok"] and state["positions"] and not state["closed_trades"]
    assert not any(t.name == "binance-paper-exits" for t in threading.enumerate())


@pytest.mark.parametrize("venue,mode,strategy,enabled,allowed", [
    ("binance", "paper", "meta_carry_4h", True, False),
    ("binance", "paper", "meta_carry_4h", True, True),
    ("binance", "live", "meta_carry_4h", True, False),
    ("binance", "paper", "alpha_x", True, False),
    ("binance", "paper", "meta_carry_4h", False, False),
    ("okx", "paper", "meta_carry_4h", True, False),
])
def test_paper_watch_never_opens_vault_or_follows_switched_scope(
    tmp_path, monkeypatch, venue, mode, strategy, enabled, allowed,
):
    from quant_system.runtime_config import UserRuntimeConfig

    cfg = UserRuntimeConfig(venue=venue, execution_mode=mode, crypto_strategy_mode=strategy, crypto_ws_fast_mode=enabled)
    monkeypatch.setattr(runner, "load_runtime_config", lambda _: cfg)
    monkeypatch.setattr(runner, "get_vault_for_secrets_path", lambda *a: pytest.fail("模拟盘不应打开金库"))
    monkeypatch.setattr(runner, "get_omni_adapter", lambda *a: pytest.fail("模拟盘保护检查不连接交易接口"))
    seen = []

    def snapshots():
        seen.append(1)
        return {}

    res = runner.step_ws_fast_positions(
        "binance", runner._PaperExitQuotes(SimpleNamespace(all_snapshots=snapshots)),
        state_path=tmp_path / "state.json", attribution_path=tmp_path / "audit.json",
        kill_switch_path=tmp_path / "stop", allow_live_execution=allowed,
    )
    assert not res["events"] and not res["live_armed"] and not res["live_executions"]
    assert bool(seen) == (venue == "binance" and mode == "paper" and strategy == "meta_carry_4h" and enabled and not allowed)
    assert not (tmp_path / "state.json").exists()


@pytest.mark.parametrize("first,received,direction,expect", [
    (10, 11, 1, True), (10, 11, -1, True), (-1, 1, 1, False), (10, 12, 1, False),
])
def test_price_rebound_does_not_erase_an_earlier_stop(market, first, received, direction, expect):  # noqa: F811
    market.maker = False
    market.target = .1 * direction
    assert market.run(0)["opened"]
    feed = ws.CryptoRealtimeFeed("binance", [SYM])
    for second, at, price in ((first, received, 100 - direction * 10), (11, 11, 100)):
        event = dict(e="markPriceUpdate", s=SYM, p=price, E=int((T.timestamp()+second)*1000))
        assert ws.ingest_exchange_message("binance", event, feed._ticks, {}, now_ms=int((T.timestamp()+at)*1000)) == SYM
    assert feed.snapshot(SYM).mark_price == 100
    assert "_marks" not in feed.all_snapshots()[SYM]
    for _ in range(2):
        result = runner.step_ws_fast_positions(
            "binance", feed, state_path=market.state, attribution_path=market.state.parent / "audit.json",
            runtime_config_path=market.state.parent / "test.json", kill_switch_path=market.stop, now=T+timedelta(seconds=11),
        )
        assert not result["live_executions"]
    account = json.loads(market.state.read_bytes())
    assert len(account["closed_trades"]) == int(expect)
    if expect:
        assert account["closed_trades"][0]["reason"] == "SERVER_STOP_MARKET"
    else:
        assert account["positions"][SYM]["mark_price"] == 100


def test_past_stop_prices_are_not_reapplied():
    pos = dict(side="LONG", server_stop_price=97, take_profit_price=105, liquidation_price=70,
               opened_utc="1970-01-01T00:00:00+00:00")
    tick = dict(mark_price=100, _marks=[(1, 2, 90), (19_000, 19_000, 96), (19_200, 19_200, 95)])
    pick = runner._first_exit_tick
    assert pick(tick, pos, 0, 20_000)["mark_price"] == 96
    pos["last_priced_ms"] = 19_000
    assert pick(tick, pos, 19_000, 20_000)["mark_price"] == 95
    pos["last_priced_ms"] = 19_200
    assert pick(tick, pos, 19_200, 20_000)["mark_price"] == 100
    assert pick(tick, pos, 0, 40_000)["mark_price"] == 100


def test_midnight_is_not_a_previous_trade():
    pos = dict(side="LONG", server_stop_price=97, take_profit_price=105, liquidation_price=70,
               opened_utc="1970-01-01T23:59:56+00:00")
    t = 86_400_000
    tick = dict(mark_price=100, _marks=[(t, t, 90), (t+1000, t+1000, 100)])
    assert runner._first_exit_tick(tick, pos, t, t+1000)["mark_price"] == 90
    pos["opened_utc"] = "1970-01-02T00:00:00+00:00"
    assert runner._first_exit_tick(tick, pos, t, t+1000)["mark_price"] == 100


def test_ws_mark_at_entry_without_trade_ordering_is_not_a_later_update(market):  # noqa: F811
    from tests.quant_system.test_meta_carry_data_clock import _fast
    market.maker = False
    market.run(0)
    assert not _fast(market, 1, 0)["closed_trades"]
    assert _fast(market, 2, 1)["closed_trades"]
