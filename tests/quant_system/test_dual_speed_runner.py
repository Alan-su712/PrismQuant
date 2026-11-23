"""双速引擎（etf_dual_momentum / core_index）的运行器测试。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import Settings, settings_for_strategy
from quant_system.data.bars import Bar, filter_closed_daily_bars
from quant_system.engine.journal import Journal
from quant_system.engine.runner import FakeMarketFeed, TradingRunner, run
from quant_system.strategy.etf_dual_momentum import ETF_DUAL_MOMENTUM_UNIVERSE


class _Clock:
    def __init__(self, now: datetime) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now


class _Filter:
    """可控的 LLM 风险过滤器替身。"""

    def __init__(self, lights: dict[str, str] | None = None, fresh: bool = True) -> None:
        self.lights = lights or {}
        self.fresh = fresh
        self._last_error = None

    def needs_refresh(self, now):
        return False

    def refresh(self, universe, now):
        return {}

    def is_fresh(self, now):
        return self.fresh

    def light_for(self, sym, now):
        return self.lights.get(sym, "green")

    def snapshot(self, now):
        return {}


class _Feed:
    def __init__(self, clock: _Clock, drifts: dict[str, float] | None = None) -> None:
        self.clock = clock
        self.prices: dict[str, float] = {}
        self.drifts = drifts or {}
        self.daily_calls: list[tuple[str, str]] = []

    def quotes(self, symbols):
        now = self.clock.now
        out = {}
        for s in symbols:
            px = self.prices.get(s, 100.0)
            out[s] = Quote(s, round(px - 0.01, 2), round(px + 0.01, 2), px, now - timedelta(seconds=1))
        return out

    def minute_bars(self, *_a):
        return []

    def daily_bars(self, symbol, start, end):
        self.daily_calls.append((symbol, end.astimezone(ET).strftime("%Y-%m-%d")))
        drift = self.drifts.get(symbol, 0.0003 if symbol != "SHY" else 0.0)
        last_day = end.astimezone(ET).date()  # 含今天：运行器必须自己剔除未收盘柱
        px, bars = 100.0, []
        for step in range(300):
            day = last_day - timedelta(days=299 - step)
            px *= 1.0 + drift
            ts = datetime(day.year, day.month, day.day, 5, tzinfo=timezone.utc)
            bars.append(Bar(symbol, ts, px, px, px, px, 1000.0))
        return bars


def _runner(tmp_path: Path, mode: str, clock: _Clock, feed: _Feed, llm: _Filter | None = None, **cfg_kw):
    cfg = settings_for_strategy(mode)
    if cfg_kw:
        from dataclasses import replace

        cfg = replace(cfg, **cfg_kw)
    broker = PaperBroker(tmp_path / "p.json", initial_capital=100.0, clock=clock)
    runner = TradingRunner(
        mode="paper", broker=broker, market_client=feed, settings=cfg, risk_filter=llm or _Filter(),
        journal=Journal(tmp_path / "logs"), status_path=tmp_path / "s.json",
        kill_switch_path=tmp_path / "K", clock=clock, swing_state_path=tmp_path / "swing.json",
    )
    return runner, broker


def _state(tmp_path: Path) -> dict:
    p = tmp_path / "swing.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def _at(y, m, d, h=10, mi=30) -> datetime:
    return datetime(y, m, d, h, mi, tzinfo=ET)


def test_filter_closed_daily_bars_excludes_today():
    now = _at(2026, 11, 19)
    bars = [
        Bar("SPY", datetime(2026, 11, d, 5, tzinfo=timezone.utc), 1, 1, 1, float(d), 1.0) for d in (17, 18, 19, 19)
    ]
    out = filter_closed_daily_bars(bars, now)
    assert [b.close for b in out] == [17.0, 18.0]


def test_core_index_enters_5050_and_holds_overnight(tmp_path):
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock)
    runner, broker = _runner(tmp_path, "core_index", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == {"SPY", "QQQ"}
    assert not _state(tmp_path)  # 买单尚未确认成交，调仓未完成
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    pos = broker.positions()
    assert set(pos) == {"SPY", "QQQ"}
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-11"
    clock.now = _at(2026, 11, 19, 15, 56)  # 超过 15:55，日内策略会强平；双速引擎不平仓
    runner.run_cycle()
    assert set(broker.positions()) == {"SPY", "QQQ"}
    assert not broker.open_orders()
    clock.now = _at(2026, 11, 20, 10, 0)
    runner.run_cycle()
    assert set(broker.positions()) == {"SPY", "QQQ"} and not broker.open_orders()


def test_etf_mode_cold_start_top2_and_daily_bar_cache(tmp_path):
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock, {"QQQ": 0.002, "XLK": 0.0015, "SHY": 0.0})
    runner, broker = _runner(tmp_path, "etf_dual_momentum", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == {"QQQ", "XLK"}
    first_calls = len(feed.daily_calls)
    assert first_calls == len(ETF_DUAL_MOMENTUM_UNIVERSE)
    for minute in (31, 32, 33):
        clock.now = _at(2026, 11, 19, 10, minute)
        runner.run_cycle()
    assert len(feed.daily_calls) == first_calls  # 同一美东日每个标的只拉一次日线
    assert set(broker.positions()) == {"QQQ", "XLK"}


def test_stop_loss_fires_even_when_llm_red_and_blocks_rebuy(tmp_path):
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock)
    runner, broker = _runner(tmp_path, "core_index", clock, feed)
    runner.run_cycle()
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert set(broker.positions()) == {"SPY", "QQQ"}
    runner.risk_filter.lights = {"SPY": "red"}
    runner.risk_filter.fresh = False
    feed.prices["SPY"] = 90.0  # 约 -10%
    clock.now = _at(2026, 11, 19, 10, 32)
    runner.run_cycle()
    sells = [o for o in broker.open_orders() if o.side == "SELL"]
    assert [o.symbol for o in sells] == ["SPY"]
    clock.now = _at(2026, 11, 19, 10, 33)
    runner.run_cycle()
    assert "SPY" not in broker.positions()
    assert "SPY" in broker.stopped_out_symbols()
    clock.now = _at(2026, 11, 19, 10, 34)
    runner.run_cycle()
    assert not any(o.side == "BUY" and o.symbol == "SPY" for o in broker.open_orders())


def test_monthly_rotation_sells_first_then_buys_then_marks_done(tmp_path):
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock, {"QQQ": 0.002, "XLK": 0.0015, "XLV": 0.0010, "SHY": 0.0})
    runner, broker = _runner(tmp_path, "etf_dual_momentum", clock, feed)
    for minute in (30, 31, 32):
        clock.now = _at(2026, 11, 19, 10, minute)
        runner.run_cycle()
    assert set(broker.positions()) == {"QQQ", "XLK"}
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-11"

    feed.drifts["XLK"] = -0.001  # 12 月：XLK 转弱，XLV 补位
    clock.now = _at(2026, 12, 1, 10, 30)
    runner.run_cycle()
    assert [o.symbol for o in broker.open_orders() if o.side == "SELL"] == ["XLK"]
    assert not [o for o in broker.open_orders() if o.side == "BUY"]
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-11"  # 尚未完成，不得提前标记
    clock.now = _at(2026, 12, 1, 10, 31)
    runner.run_cycle()
    assert [o.symbol for o in broker.open_orders() if o.side == "BUY"] == ["XLV"]
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-11"
    clock.now = _at(2026, 12, 1, 10, 32)
    runner.run_cycle()
    assert set(broker.positions()) == {"QQQ", "XLV"}
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-12"


def test_llm_red_blocks_buy_and_yellow_halves_size(tmp_path):
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock)
    runner, broker = _runner(tmp_path, "core_index", clock, feed, llm=_Filter({"SPY": "red", "QQQ": "yellow"}))
    runner.run_cycle()
    orders = broker.open_orders()
    assert [o.symbol for o in orders] == ["QQQ"]  # 红灯不买
    notional = orders[0].quantity * orders[0].limit_price
    assert notional <= 30.0 + 1e-6  # 黄灯：上限 60% × 50% = $30
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert set(broker.positions()) == {"QQQ"}
    assert not _state(tmp_path)  # SPY 还被红灯拦着，本月调仓不算完成
    runner.risk_filter.lights = {"QQQ": "yellow"}  # SPY 转绿
    clock.now = _at(2026, 11, 19, 10, 32)
    runner.run_cycle()
    assert [o.symbol for o in broker.open_orders()] == ["SPY"]
    assert not _state(tmp_path)  # 买单刚提交，还没成交
    clock.now = _at(2026, 11, 19, 10, 33)
    runner.run_cycle()
    assert set(broker.positions()) == {"QQQ", "SPY"}
    clock.now = _at(2026, 11, 19, 10, 34)
    runner.run_cycle()
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-11"


def test_fake_feed_daily_bars_and_default_fake_run(tmp_path, monkeypatch):
    feed = FakeMarketFeed(ETF_DUAL_MOMENTUM_UNIVERSE)
    bars = feed.daily_bars("QQQ", datetime(2026, 11, 19, 15, tzinfo=timezone.utc) - timedelta(days=400), datetime(2026, 11, 19, 15, tzinfo=timezone.utc))
    assert len(bars) == 300
    closed = filter_closed_daily_bars(bars, datetime(2026, 11, 19, 15, tzinfo=timezone.utc))
    assert len(closed) == 300  # 假日线止于昨天
    import quant_system.engine.runner as runner_mod

    monkeypatch.setattr(runner_mod, "PAPER_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(runner_mod, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(runner_mod, "SWING_STATE_PATH", tmp_path / "swing.json")
    monkeypatch.setattr(runner_mod, "LOGS_DIR", tmp_path / "logs")
    assert run("paper", once=True, fake_data=True) == 0
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["strategy_mode"] == "core_index"
    assert run("paper", once=True, fake_data=True, strategy="etf_dual_momentum") == 0


def test_settings_for_strategy_rejects_unknown():
    with pytest.raises(ValueError):
        settings_for_strategy("nope")
    assert settings_for_strategy("intraday").strategy_mode == "intraday"
    assert Settings().strategy_mode == "intraday"


def test_baa_canary_mode_cold_start_offensive_three_positions(tmp_path):
    from quant_system.strategy.baa_canary import BAA_G4_UNIVERSE, OFFENSIVE_G4

    s = settings_for_strategy("baa_canary")
    assert s.universe == BAA_G4_UNIVERSE and s.max_positions == 3 and s.max_position_pct == 1.0
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock, {"QQQ": 0.0020, "EFA": 0.0015, "EEM": 0.0012, "AGG": 0.0001, "SHY": 0.0})
    runner, broker = _runner(tmp_path, "baa_canary", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == {"QQQ"}  # G4 进攻态只持相对动量第 1 名
    assert {o.symbol for o in broker.open_orders()} <= set(OFFENSIVE_G4)
    first_calls = len(feed.daily_calls)
    assert first_calls == len(BAA_G4_UNIVERSE)
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert len(feed.daily_calls) == first_calls
    assert set(broker.positions()) == {"QQQ"}


def test_baa_canary_defensive_holds_short_treasury(tmp_path):
    clock = _Clock(_at(2026, 11, 19))
    # 金丝雀资产（SPY/EFA/EEM/AGG）全部下跌 -> 防御；SHY 小幅上涨
    drifts = {"SPY": -0.002, "EFA": -0.002, "EEM": -0.002, "AGG": -0.002, "QQQ": -0.002, "SHY": 0.0001,
              "TIP": -0.002, "TLT": -0.002, "IEF": -0.002, "LQD": -0.002}
    feed = _Feed(clock, drifts)
    runner, broker = _runner(tmp_path, "baa_canary", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == {"SHY"}


def test_vol_core_mode_cold_start_holds_leader(tmp_path):
    from quant_system.strategy.us_vol_managed_core import H7_UNIVERSE

    s = settings_for_strategy("us_vol_managed_core")
    assert s.universe == H7_UNIVERSE and s.max_positions == 2 and s.max_position_pct == 1.0
    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock, {"QQQ": 0.002, "SPY": 0.0005, "IWM": 0.0003, "GLD": 0.0, "IEF": 0.0, "SHY": 0.0})
    runner, broker = _runner(tmp_path, "us_vol_managed_core", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == {"QQQ"}
    assert len(feed.daily_calls) == len(H7_UNIVERSE)
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert set(broker.positions()) == {"QQQ"}
    assert len(feed.daily_calls) == len(H7_UNIVERSE)


def test_new_strategy_modes_run_with_fake_data(tmp_path, monkeypatch):
    import quant_system.engine.runner as runner_mod

    monkeypatch.setattr(runner_mod, "PAPER_LEDGER_PATH", tmp_path / "ledger.json")
    monkeypatch.setattr(runner_mod, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.setattr(runner_mod, "SWING_STATE_PATH", tmp_path / "swing.json")
    monkeypatch.setattr(runner_mod, "ALPHA_STATE_PATH", tmp_path / "alpha.json")
    monkeypatch.setattr(runner_mod, "LOGS_DIR", tmp_path / "logs")
    for mode in ("alpha_stock_swing", "causal_leader_80_20", "baa_canary", "us_vol_managed_core", "us_industry_momentum", "ml_etf_allocator", "core_satellite_etf", "prior_ml_etf"):
        assert run("paper", once=True, fake_data=True, strategy=mode) == 0
        status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
        assert status["strategy_mode"] == mode


def test_ml_etf_allocator_mode_cold_start_900d_window_and_cache(tmp_path):
    from quant_system.strategy.ml_etf_allocator import ML_ETF_UNIVERSE

    s = settings_for_strategy("ml_etf_allocator")
    assert s.universe == ML_ETF_UNIVERSE and s.max_positions == 3 and s.max_position_pct == 0.50
    clock = _Clock(_at(2026, 11, 19))
    spans_seen = []

    class _RecordingFeed(_Feed):
        def daily_bars(self, symbol, start, end):
            spans_seen.append((end - start).days)
            return super().daily_bars(symbol, start, end)

    drifts = {sym: 0.0001 * (i + 1) for i, sym in enumerate(ML_ETF_UNIVERSE)}
    feed = _RecordingFeed(clock, drifts)
    runner, broker = _runner(tmp_path, "ml_etf_allocator", clock, feed)
    runner.run_cycle()
    assert len(broker.open_orders()) == 3
    assert len(feed.daily_calls) == len(ML_ETF_UNIVERSE)
    assert all(d == 900 for d in spans_seen)
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert len(broker.positions()) == 3
    assert len(feed.daily_calls) == len(ML_ETF_UNIVERSE)


def test_industry_momentum_mode_cold_start_and_cache(tmp_path):
    from quant_system.strategy.us_industry_momentum import INDUSTRY_UNIVERSE

    s = settings_for_strategy("us_industry_momentum")
    assert s.universe == INDUSTRY_UNIVERSE and s.max_positions == 3 and s.max_position_pct == 0.45
    clock = _Clock(_at(2026, 11, 19))
    drifts = {sym: 0.0001 * (i + 1) for i, sym in enumerate(INDUSTRY_UNIVERSE)}
    top3 = set(INDUSTRY_UNIVERSE[-3:])
    feed = _Feed(clock, drifts)
    runner, broker = _runner(tmp_path, "us_industry_momentum", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == top3
    assert len(feed.daily_calls) == len(INDUSTRY_UNIVERSE)
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert set(broker.positions()) == top3
    assert len(feed.daily_calls) == len(INDUSTRY_UNIVERSE)


def test_cli_exposes_new_strategies_and_backtest_modes():
    from quant_system.__main__ import STRATEGY_CHOICES
    from quant_system.strategy.registry import AUDIT_REGISTRY

    assert {"core_index", "causal_leader_80_20", "ml_etf_allocator", "core_satellite_etf", "prior_ml_etf", "baa_canary", "us_vol_managed_core", "us_industry_momentum"} <= set(STRATEGY_CHOICES)
    assert {f"h{i}" for i in range(1, 36)} == set(AUDIT_REGISTRY)
    src = Path("quant_system/__main__.py").read_text(encoding="utf-8")
    assert "AUDIT_REGISTRY" in src and "strategy_choices" in src
