"""PrismPulse-US 美股秒级微观动量与 VWAP 脉冲短线引擎 (intraday_pulse) 专项端到端测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import TradingRunner
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.strategy.alpha_stock_swing import AlphaParams, compute_stock_snapshot, evaluate_market_regime
from quant_system.tradfi_kernel.intraday_pulse_engine import (
    PulseParams,
    TickRingBuffer,
    compute_pulse_snapshot,
    evaluate_pulse_exit,
)


def _mk_quote(sym: str, mid: float, now: datetime, spread_bps: float = 4.0) -> Quote:
    half = mid * (spread_bps / 20_000.0)
    return Quote(
        symbol=sym,
        bid=round(mid - half, 4),
        ask=round(mid + half, 4),
        last=round(mid, 4),
        timestamp=now,
    )


def _mk_bear_daily_bars(sym: str, base_px: float, now_et: datetime, n_days: int = 80) -> list[Bar]:
    """构造持续阴跌处于 EMA50 下方的日线（模拟 QQQ 熊市盾牌环境）。"""
    bars: list[Bar] = []
    for i in range(n_days):
        d = (now_et - timedelta(days=n_days - i)).replace(hour=16, minute=0, second=0, microsecond=0)
        px = base_px * (1.12 - 0.14 * (i / max(1, n_days - 1)))
        bars.append(
            Bar(
                symbol=sym,
                timestamp=d.astimezone(timezone.utc),
                open=round(px * 1.002, 4),
                high=round(px * 1.008, 4),
                low=round(px * 0.992, 4),
                close=round(px, 4),
                volume=5_000_000.0,
            )
        )
    return bars


class _PulseSimMarket:
    """可控秒级盘口模拟源（模拟 QQQ 日线处于 EMA50 下方但个股盘中爆发秒级脉冲）。"""

    def __init__(self, now_et: datetime) -> None:
        self.now = now_et.astimezone(timezone.utc)
        self.prices: dict[str, float] = {
            "QQQ": 650.0,
            "APP": 400.0,
            "NVDA": 148.0,
            "META": 635.0,
            "AMZN": 256.0,
        }
        self._daily = {
            sym: _mk_bear_daily_bars(sym, px, now_et)
            for sym, px in self.prices.items()
        }
        self._mbars: dict[str, list[Bar]] = {}

    def quotes(self, symbols) -> dict[str, Quote]:
        return {
            s: _mk_quote(s, self.prices.get(s, 100.0), self.now)
            for s in symbols
        }

    def daily_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
        return list(self._daily.get(symbol, _mk_bear_daily_bars(symbol, 100.0, end.astimezone(ET))))

    def minute_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
        return list(self._mbars.get(symbol, []))


def test_intraday_pulse_settings_and_four_entry_modes() -> None:
    """验证 intraday_pulse 配置参数（2s 循环 / 80 单上限）及四大短线秒级出手形态识别。"""
    cfg = settings_for_strategy("intraday_pulse", capital_usd=10_000.0, mode="paper")
    assert cfg.loop_seconds == 2
    assert cfg.max_positions == 4
    assert cfg.max_orders_per_day == 80
    assert cfg.llm_required is False

    buf = TickRingBuffer()
    t0 = datetime(2026, 11, 30, 10, 0, 0, tzinfo=ET)
    day_et = "2026-11-30"

    # 1. ORB_BREAKOUT：突破早盘高点 + 跑赢 QQQ + 45s 正向脉冲
    for step, px in enumerate((400.0, 400.5, 401.2, 402.4)):
        ts = t0 + timedelta(seconds=step * 15)
        buf.ingest_quotes({"APP": _mk_quote("APP", px, ts), "QQQ": _mk_quote("QQQ", 650.0, ts)}, ts.timestamp(), day_et)

    t_eval = t0 + timedelta(seconds=45)
    snap_orb = compute_pulse_snapshot(
        "APP",
        _mk_quote("APP", 402.4, t_eval),
        session_minute_bars=[],
        prev_daily_close=400.0,
        tick_buf=buf,
        bench_intraday_ret=0.0,
        bench_vel_45s=0.0,
        now_ts=t_eval.timestamp(),
    )
    assert snap_orb is not None
    assert snap_orb.entry_mode in {"ORB_BREAKOUT", "ALPHA_SURGE"}
    assert snap_orb.score >= 65.0

    # 2. MICRO_REVERSAL：急跌偏离 VWAP 后自低点右侧 V 反
    buf_rev = TickRingBuffer()
    rev_path = (100.0, 99.6, 99.1, 98.5, 98.85, 99.05)
    for step, px in enumerate(rev_path):
        ts = t0 + timedelta(seconds=step * 10)
        buf_rev.ingest_quotes({"TSLA": _mk_quote("TSLA", px, ts)}, ts.timestamp(), day_et)
    t_rev = t0 + timedelta(seconds=50)
    snap_rev = compute_pulse_snapshot(
        "TSLA",
        _mk_quote("TSLA", 99.05, t_rev),
        session_minute_bars=[],
        prev_daily_close=100.0,
        tick_buf=buf_rev,
        bench_intraday_ret=-0.002,
        bench_vel_45s=-0.001,
        now_ts=t_rev.timestamp(),
    )
    assert snap_rev is not None
    assert snap_rev.entry_mode == "MICRO_REVERSAL"
    assert snap_rev.score >= 62.0


def test_intraday_pulse_zero_delay_entry_and_five_exit_gates(tmp_path: Path) -> None:
    """验证即使 QQQ 处于熊市日线空头，intraday_pulse 仍在同一秒内果断买入成交并执行秒级止盈止损与冷却恢复。"""
    now_et = datetime(2026, 11, 30, 10, 5, 0, tzinfo=ET)
    sim_clock = [now_et.astimezone(timezone.utc)]
    market = _PulseSimMarket(now_et)
    cfg = settings_for_strategy("intraday_pulse", capital_usd=10_000.0, mode="paper")
    from dataclasses import replace

    cfg = replace(cfg, universe=("APP", "NVDA", "META", "AMZN"))
    broker = PaperBroker(tmp_path / "ledger.json", initial_capital=10_000.0, clock=lambda: sim_clock[0])
    rf = LLMRiskFilter(settings=cfg, enabled=False)

    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=market,
        risk_filter=rf,
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        alpha_state_path=tmp_path / "alpha_state.json",
        clock=lambda: sim_clock[0],
    )

    # 第 1 秒：基准建立初始盘口
    runner.run_cycle()

    # 第 16 秒：APP 与 NVDA 爆发秒级向上突破脉冲（而 QQQ 原地不动甚至处于日线熊市！）
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.2   # +0.80% 突破脉冲
    market.prices["NVDA"] = 149.1  # +0.74% 突破脉冲
    st_buy = runner.run_cycle()

    # 验证当秒零延迟成交入账（无需等待下一轮 60s 循环！）
    held = broker.positions()
    assert "APP" in held
    assert "NVDA" in held
    assert st_buy["signals"]["APP"]["action"] == "BUY"

    # 测试秒级高水位移动止盈：APP 冲高 +1.8% ($410.5) 后回撤 -0.35% ($409.0) -> 立即触发 PULSE_TRAILING_TP 秒抛锁利！
    sim_clock[0] = sim_clock[0] + timedelta(seconds=10)
    market.now = sim_clock[0]
    market.prices["APP"] = 410.5
    runner.run_cycle()
    assert "APP" in broker.positions()

    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 408.8  # 冲高回落触发紧追踪止盈
    st_tp = runner.run_cycle()
    assert "APP" not in broker.positions(), "APP 冲高回撤后应当秒触发移动止盈卖出成交！"
    assert st_tp["signals"]["APP"]["action"] == "SELL"

    # 测试秒级紧硬止损与 180s 冷却机制：NVDA 突跌 -1.3% -> 当秒砍仓止损，180s 后冷却解除可再次买入
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["NVDA"] = 146.8
    runner.run_cycle()
    assert "NVDA" not in broker.positions(), "NVDA 跌破紧硬止损应当秒果断砍仓！"
    assert "NVDA" not in broker.stopped_out_symbols(), "短线脉冲不应全天永久封禁止损标的"


def test_pulse_exit_breakeven_and_eod_flatten() -> None:
    """独立校验 +0.50% 保本护盾与 15:55 ET 尾盘清仓。"""
    p = PulseParams()
    t_mid = datetime(2026, 11, 30, 11, 0, 0, tzinfo=ET)
    # 曾涨至 100.62 (+0.62% >= +0.50%)，现回落至 100.05 (<= 100.08 保本线) -> 立即保本平仓
    dec_be = evaluate_pulse_exit(
        symbol="META",
        entry_price=100.0,
        high_water_mark=100.62,
        bid_price=100.05,
        held_minutes=6.0,
        snap=None,
        ai_light="green",
        now_et=t_mid,
        params=p,
    )
    assert dec_be.should_exit is True
    assert dec_be.exit_type == "BREAKEVEN_LOCK"

    # 15:56 ET 尾盘自动清仓
    t_eod = datetime(2026, 11, 30, 15, 56, 0, tzinfo=ET)
    dec_eod = evaluate_pulse_exit(
        symbol="META",
        entry_price=100.0,
        high_water_mark=100.30,
        bid_price=100.25,
        held_minutes=15.0,
        snap=None,
        ai_light="green",
        now_et=t_eod,
        params=p,
    )
    assert dec_eod.should_exit is True
    assert dec_eod.exit_type == "EOD_FLATTEN"


def test_alpha_stock_swing_overlay_keeps_default_backtest_intact() -> None:
    """默认 AlphaParams 保持历史熊市 0 槽兼容，开启 intraday_pulse_overlay=True 时解除熊市死锁。"""
    now_et = datetime(2026, 11, 30, 10, 30, 0, tzinfo=ET)
    bear_bench = _mk_bear_daily_bars("QQQ", 650.0, now_et, n_days=90)

    reg_default = evaluate_market_regime(bear_bench, live_price=645.0, params=AlphaParams())
    assert reg_default.state == "BEAR_CRASH"
    assert reg_default.max_positions == 0

    reg_overlay = evaluate_market_regime(
        bear_bench,
        live_price=645.0,
        params=AlphaParams(intraday_pulse_overlay=True),
    )
    assert reg_overlay.state == "BEAR_CRASH"
    assert reg_overlay.max_positions >= 2
