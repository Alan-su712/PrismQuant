"""只使用合成日线、合成盘口和内存委托，验证全天候调仓的时间边界。"""

import math
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.broker.base import Position, Quote
from quant_system.calendar import is_trading_day
from quant_system.config import settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.engine.runner import TradingRunner
from quant_system.research_os import institutional_portfolio_engine as engine
from quant_system.strategy.registry import STRATEGY_REGISTRY, _allweather_hrp_dual_mom_target

# 周二开盘，前一交易日是上周五，覆盖周末和周一休市。
NOW = datetime(2024, 5, 28, 15, tzinfo=timezone.utc)
CFG = settings_for_strategy("allweather_hrp_dual_mom", capital_usd=10_000.)


@pytest.fixture(scope="module")
def panel():
    days = [NOW - timedelta(days=i) for i in range(299, 0, -1)]
    sessions = [t for t in days if is_trading_day(t.date())]
    rows = {}
    for j, sym in enumerate(CFG.universe):
        rows[sym] = []
        for i, t in enumerate(sessions):
            drift = .0002 if sym == "SHY" else -.002
            px = 100 * math.exp(drift * i + .001 * math.sin((j + 1) * i * .2))
            rows[sym].append(Bar(sym, t, px, px, px, px, 1000.))
    return rows


@pytest.fixture
def local(tmp_path, monkeypatch, panel):
    monkeypatch.setattr("quant_system.strategy.lab_risk_overlay.apply_tradfi_lab_risk_overlay",
                        lambda weights, _: (weights, {}))
    ctx = SimpleNamespace(rows={s: list(seq) for s, seq in panel.items()}, sent=[], age=0,
                          held={"AAPL": Position("AAPL", 100, 100)})
    broker = SimpleNamespace(
        positions=lambda: ctx.held, open_orders=lambda: [], cash=lambda: 0 if ctx.held else 10_000.,
        sync=lambda _: None, mark_stopped_out=lambda _: None,
        submit_limit=lambda sym, side, *_a, **_kw: ctx.sent.append((sym, side)) or "synthetic",
    )
    feed = SimpleNamespace(
        quotes=lambda syms: {s: Quote(s, 99.99, 100.01, 100., NOW - timedelta(seconds=ctx.age)) for s in syms},
        daily_bars=lambda s, *_: ctx.rows[s],
    )
    ctx.runner = TradingRunner(
        mode="paper", settings=CFG, clock=lambda: NOW, market_client=feed, broker=broker,
        risk_filter=SimpleNamespace(needs_refresh=lambda _: False, is_fresh=lambda _: True, light_for=lambda *_: "green"),
        journal=SimpleNamespace(record=lambda *a, **kw: None), velocity_breaker=SimpleNamespace(),
        status_path=tmp_path / "status", kill_switch_path=tmp_path / "stop",
        swing_state_path=tmp_path / "swing", alpha_state_path=tmp_path / "alpha",
    )
    return ctx


@pytest.mark.parametrize("which", ["all", "AAPL", "SHY"])
@pytest.mark.parametrize("change", ["missing", "no_price", "zero_volume", "halted"])
def test_unavailable_last_session_does_not_rotate(local, which, change):
    for sym, seq in local.rows.items():
        if which in ("all", sym):
            if change == "missing":
                seq.pop()
            elif change == "no_price":
                seq[-1] = replace(seq[-1], close=math.nan)
            elif change == "zero_volume":
                seq[-1] = replace(seq[-1], volume=0.)
            else:
                seq[-1] = SimpleNamespace(**vars(seq[-1]), halted=True)
    local.runner.run_cycle()
    assert not local.runner._last_error
    assert not local.sent and not local.runner._target_cache
    assert not local.runner.swing_state_path.exists()


@pytest.mark.parametrize("which", ["all", "SHY"])
def test_valid_defense_and_same_day_data_recovery(local, which):
    latest = {s: seq.pop() for s, seq in local.rows.items() if which in ("all", s)}
    local.runner.run_cycle()
    assert not local.sent
    for sym, bar in latest.items():
        local.rows[sym].append(bar)
    local.runner.run_cycle()
    assert local.sent == [("AAPL", "SELL")]
    local.held.clear()
    local.runner.run_cycle()
    assert local.sent == [("AAPL", "SELL"), ("SHY", "BUY")]


def test_stale_quote_never_rotates(local):
    local.age = CFG.max_quote_age_s + 1
    local.runner.run_cycle()
    assert local.runner._last_risk_reject and not local.sent


def test_unknown_holding_is_not_a_rotation_sell(local):
    local.held = {"OUTSIDE": Position("OUTSIDE", 100, 100)}
    local.runner.run_cycle()
    assert not local.runner._last_error and not local.sent and not local.runner._target_cache


def test_foreign_last_bar_never_authorizes_rotation(local):
    local.rows["AAPL"][-1] = local.rows["SHY"][-1]
    local.runner.run_cycle()
    assert not local.runner._last_error and not local.sent and not local.runner._target_cache


@pytest.mark.parametrize("which", ["all", "AAPL", "SHY"])
def test_missing_history_never_rotates(local, which):
    for sym in local.rows:
        if which in ("all", sym):
            local.rows[sym] = []
    local.runner.run_cycle()
    assert not local.runner._last_error and not local.sent and not local.runner._target_cache


@pytest.mark.parametrize("which", ["all", "SHY"])
def test_partial_history_can_be_repaired_without_restart(local, which):
    original = dict(local.rows)
    for sym in original:
        if which in ("all", sym):
            local.rows[sym] = original[sym][-12:]
    local.runner.run_cycle()
    assert not local.runner._last_error and not local.sent and not local.runner._target_cache
    local.rows.update(original)
    local.runner.run_cycle()
    assert not local.runner._last_error and local.sent == [("AAPL", "SELL")]


@pytest.mark.parametrize("name,minimum", [("pure_math_cta", 140), ("allweather_hrp_dual_mom", 60)])
def test_retry_only_the_truncated_history(local, name, minimum, monkeypatch):
    runner, requested = local.runner, []
    runner.settings = replace(CFG, strategy_mode=name, universe=("AAPL", "SHY"))
    spec = STRATEGY_REGISTRY[name]
    monkeypatch.setitem(STRATEGY_REGISTRY, name, replace(spec, target_fn=lambda *_: {"SHY": 1.}))

    def get(sym, *_):
        requested.append(sym)
        size = minimum - 1 if sym == "AAPL" and requested.count(sym) == 1 else minimum
        return local.rows[sym][-size:]

    runner.market.daily_bars = get
    assert runner._swing_targets(NOW, "2024-05-28", {}) == {}
    assert runner._swing_targets(NOW, "2024-05-28", {}) == {"SHY": 1.}
    assert requested == ["AAPL", "SHY", "AAPL"]


def test_hard_stop_still_works_without_last_session(local):
    local.held["AAPL"] = Position("AAPL", 100, 120)
    local.rows["AAPL"].pop()
    local.runner.run_cycle()
    assert not local.runner._last_error and local.sent == [("AAPL", "SELL")]
    assert "止损" in local.runner._last_signals["AAPL"]["reason"]


@pytest.mark.parametrize("failure", ["empty", "error"])
@pytest.mark.parametrize("source", ["engine", "overlay"])
def test_missing_engine_target_never_means_shy(monkeypatch, panel, failure, source):
    def unavailable(*args, **kwargs):
        if failure == "error":
            raise ValueError("合成缺失")
        return {} if source == "engine" else ({}, {})
    if source == "engine":
        monkeypatch.setattr(engine, "compute_live_allweather_hrp_target_weights", unavailable)
    else:
        monkeypatch.setattr("quant_system.strategy.lab_risk_overlay.apply_tradfi_lab_risk_overlay", unavailable)
    assert _allweather_hrp_dual_mom_target(panel, ["AAPL"]) == {}
