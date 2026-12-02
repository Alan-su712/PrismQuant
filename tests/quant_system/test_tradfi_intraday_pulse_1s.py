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
    """验证 intraday_pulse 配置参数（2s 循环 / 默认不限每日下单次数）及四大短线秒级出手形态识别。"""
    cfg = settings_for_strategy("intraday_pulse", capital_usd=10_000.0, mode="paper")
    assert cfg.loop_seconds == 2
    assert cfg.max_positions == 4
    assert cfg.max_orders_per_day == 0
    assert cfg.llm_required is False

    buf = TickRingBuffer()
    t0 = datetime(2026, 11, 30, 10, 0, 0, tzinfo=ET)
    day_et = "2026-11-30"

    # 1. ORB_BREAKOUT：新鲜突破早盘高点 + 跑赢 QQQ + 45s 正向脉冲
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
    assert snap_orb.score >= 72.0

    # 2. MICRO_REVERSAL：在 VWAP(~99.8) 上方盘整后急跌偏离 VWAP > 1%，自低点右侧 V 反确认
    buf_rev = TickRingBuffer()
    rev_path = (100.2, 100.1, 100.0, 100.0, 100.0, 99.9, 99.2, 98.4, 97.8, 98.15, 98.45)
    for step, px in enumerate(rev_path):
        ts = t0 + timedelta(seconds=step * 10)
        buf_rev.ingest_quotes({"TSLA": _mk_quote("TSLA", px, ts)}, ts.timestamp(), day_et)
    t_rev = t0 + timedelta(seconds=(len(rev_path) - 1) * 10)
    snap_rev = compute_pulse_snapshot(
        "TSLA",
        _mk_quote("TSLA", 98.45, t_rev),
        session_minute_bars=[],
        prev_daily_close=100.0,
        tick_buf=buf_rev,
        bench_intraday_ret=-0.002,
        bench_vel_45s=-0.001,
        now_ts=t_rev.timestamp(),
    )
    assert snap_rev is not None
    assert snap_rev.entry_mode == "MICRO_REVERSAL"
    assert snap_rev.score >= 72.0


def test_intraday_pulse_zero_delay_entry_and_five_exit_gates(tmp_path: Path) -> None:
    """验证双轮防抖确认后建仓（每轮最多 1 笔防单秒满仓）、秒级移动止盈与硬止损冷静保护。"""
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

    # 第 16 秒：APP 与 NVDA 第 1 次触发脉冲（进入防抖确认 1/2，不盲买单 tick 毛刺）
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["APP"] = 402.0   # +0.50%
    market.prices["NVDA"] = 148.75 # +0.51%
    st_wait = runner.run_cycle()
    assert broker.positions() == {}, "单 tick 首次脉冲必须经过防抖确认，不可一闪而过就盲买"
    assert "防抖确认" in st_wait["signals"]["APP"]["reason"]

    # 第 20 秒：连续第 2 轮确认达标 -> 精选建仓最高分 APP（每轮最多开 1 笔防单秒同向满仓）
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.0   # +0.75% 持续走强
    market.prices["NVDA"] = 149.10 # +0.74% 持续走强
    st_buy1 = runner.run_cycle()
    assert "APP" in broker.positions()
    assert "NVDA" not in broker.positions(), "每轮最多开 1 笔新仓，防单秒瞬间打满全部槽位"
    assert st_buy1["signals"]["APP"]["action"] == "BUY"

    # 第 24 秒：NVDA 持续确认 -> 分批建仓第 2 只 NVDA
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["NVDA"] = 149.30
    runner.run_cycle()
    assert "NVDA" in broker.positions()

    # 测试秒级高水位移动止盈：APP 冲高 +1.8% ($410.5) 后回撤 ($408.8) -> 立即触发 PULSE_TRAILING_TP 锁利，且写入平仓冷却
    sim_clock[0] = sim_clock[0] + timedelta(seconds=10)
    market.now = sim_clock[0]
    market.prices["APP"] = 410.5
    runner.run_cycle()
    assert "APP" in broker.positions()

    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 408.8
    st_tp = runner.run_cycle()
    assert "APP" not in broker.positions(), "APP 冲高回撤后应当秒触发移动止盈卖出成交！"
    assert st_tp["signals"]["APP"]["action"] == "SELL"

    # 测试硬止损与冷却机制：NVDA 突跌 -1.5% -> 立即砍仓止损并写入冷却
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["NVDA"] = 146.8
    runner.run_cycle()
    assert "NVDA" not in broker.positions(), "NVDA 跌破紧硬止损应当秒果断砍仓！"
    assert "NVDA" not in broker.stopped_out_symbols(), "短线脉冲由自主冷却与同日次数封禁管理"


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


def test_intraday_pulse_open_warmup_buy_only_quota_and_reject_surface(tmp_path: Path) -> None:
    """验证开盘前 15 分钟冷静观察期禁追高、SELL 平仓不占开仓配额、止损冷却持久化及风控拦截透出 status.json。"""
    import json
    from dataclasses import replace

    # 1) 美东 09:31 与 09:40（开盘前 15 分钟 ORB 构建期）即使出现拉升也绝不盲追开新仓
    t_open = datetime(2026, 11, 30, 9, 31, 0, tzinfo=ET)
    sim_clock = [t_open.astimezone(timezone.utc)]
    market = _PulseSimMarket(t_open)
    cfg = replace(
        settings_for_strategy("intraday_pulse", capital_usd=10_000.0, mode="paper"),
        universe=("APP", "NVDA"),
        max_orders_per_day=2,
    )
    broker = PaperBroker(tmp_path / "ledger.json", initial_capital=10_000.0, clock=lambda: sim_clock[0])
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=market,
        risk_filter=LLMRiskFilter(settings=cfg, enabled=False),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        alpha_state_path=tmp_path / "alpha_state.json",
        clock=lambda: sim_clock[0],
    )
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.0  # 开盘 09:31 毛刺
    st_warm = runner.run_cycle()
    assert broker.positions() == {}, "美东 09:30–09:45 开盘前 15 分钟观察期必须禁止盲追开新仓"
    assert "冷静观察" in st_warm["signals"]["APP"]["reason"]

    # 2) 过了 09:45 后双轮确认正常买入（1 单 BUY），紧接着跌破止损卖出（SELL 不增加 orders_today，且写入 stop_cooldowns）
    t_after = datetime(2026, 11, 30, 9, 46, 0, tzinfo=ET)
    sim_clock[0] = t_after.astimezone(timezone.utc)
    market.now = sim_clock[0]
    market.prices["APP"] = 402.0
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.2
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.6
    runner.run_cycle()
    if "APP" not in broker.positions():
        sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
        market.now = sim_clock[0]
        market.prices["APP"] = 404.0
        runner.run_cycle()
    assert "APP" in broker.positions()
    assert broker.orders_today() == 1

    # 跌破紧止损平仓：SELL 不得增加 orders_today，且 20 分钟冷却与止损计数持久化到 alpha_state.json
    sim_clock[0] = sim_clock[0] + timedelta(seconds=5)
    market.now = sim_clock[0]
    market.prices["APP"] = 396.0
    runner.run_cycle()
    assert "APP" not in broker.positions()
    assert broker.orders_today() == 1, "SELL 平仓单不得占用每日 BUY 开仓配额"
    alpha_doc = json.loads((tmp_path / "alpha_state.json").read_text(encoding="utf-8"))
    assert "APP" in (alpha_doc.get("stop_cooldowns") or {})
    assert int((alpha_doc.get("stopout_counts") or {}).get("APP", 0)) >= 1

    # 3) 当达到 max_orders_per_day 后，status.json 必须透出 last_risk_reject 与 orders_today/max_orders_per_day
    broker._ledger.setdefault("orders_by_day", {})["2026-11-30"] = 2
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["NVDA"] = 149.0
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["NVDA"] = 149.4
    st_rej = runner.run_cycle()
    assert st_rej["orders_today"] == 2
    assert st_rej["max_orders_per_day"] == 2
    assert st_rej["last_risk_reject"] is not None
    assert "每日最大下单次数上限" in st_rej["last_risk_reject"]["reason"]


def test_intraday_pulse_eod_cutoff_blocks_3s_churn_loop(tmp_path: Path) -> None:
    """回归锁死尾盘 3 秒买进-强平死循环：15:40 ET 起禁止开新仓，15:55 强平后连续跑 8 轮零新买单。"""
    from dataclasses import replace

    t_mid = datetime(2026, 11, 30, 15, 30, 0, tzinfo=ET)
    sim_clock = [t_mid.astimezone(timezone.utc)]
    market = _PulseSimMarket(t_mid)
    cfg = replace(
        settings_for_strategy("intraday_pulse", capital_usd=10_000.0, mode="paper"),
        universe=("APP", "NVDA"),
        max_orders_per_day=0,  # 即使不限单，也绝不允许死循环刷单！
    )
    broker = PaperBroker(tmp_path / "ledger.json", initial_capital=10_000.0, clock=lambda: sim_clock[0])
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=market,
        risk_filter=LLMRiskFilter(settings=cfg, enabled=False),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        alpha_state_path=tmp_path / "alpha_state.json",
        clock=lambda: sim_clock[0],
    )

    # 先在 15:30 正常双轮确认建仓 APP
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["APP"] = 402.5
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.0
    runner.run_cycle()
    assert "APP" in broker.positions()
    fills_before_eod = len(broker.fills())

    # 推进到美东 15:55:00：触发 EOD_FLATTEN 清仓，随后连续跑 8 轮（每 3 秒推高 NVDA 诱惑信号）
    t_eod = datetime(2026, 11, 30, 15, 55, 0, tzinfo=ET)
    sim_clock[0] = t_eod.astimezone(timezone.utc)
    market.now = sim_clock[0]
    for step in range(8):
        market.prices["NVDA"] = 148.8 + step * 0.25
        runner.run_cycle()
        sim_clock[0] = sim_clock[0] + timedelta(seconds=3)
        market.now = sim_clock[0]

    assert broker.positions() == {}, "15:55 EOD 强平后必须保持空仓，严禁同一轮或后续轮次重开新仓！"
    new_fills = broker.fills()[fills_before_eod:]
    assert len(new_fills) == 1 and new_fills[0]["side"] == "SELL", f"尾盘应只有 1 笔清仓卖出，实际: {new_fills}"


def test_micro_reversal_rejects_above_vwap_and_orb_rejects_chasing() -> None:
    """回归锁死两类历史假信号：VWAP 上方绝不报 MICRO_REVERSAL；涨离箱体 >1.2% 绝不常亮 ORB_BREAKOUT。"""
    t0 = datetime(2026, 11, 30, 11, 0, 0, tzinfo=ET)
    day_et = "2026-11-30"

    # 1) 价格在 VWAP 上方（+0.25%），但短期急回落使 RSI6 偏低 -> 绝不可报 MICRO_REVERSAL
    mbars_above = []
    for i in range(15):
        px = 100.0 + i * 0.15 if i < 11 else 101.65 - (i - 10) * 0.25
        mbars_above.append(
            Bar("AVGO", (t0 + timedelta(minutes=i)).astimezone(timezone.utc), px, px + 0.1, px - 0.1, px, 100_000.0)
        )
    buf1 = TickRingBuffer()
    for s_idx, px in enumerate((100.85, 100.95, 101.05)):
        ts = t0 + timedelta(minutes=15, seconds=s_idx * 15)
        buf1.ingest_quotes({"AVGO": _mk_quote("AVGO", px, ts)}, ts.timestamp(), day_et)
    t_eval1 = t0 + timedelta(minutes=15, seconds=30)
    snap1 = compute_pulse_snapshot(
        "AVGO",
        _mk_quote("AVGO", 101.05, t_eval1),
        session_minute_bars=mbars_above,
        prev_daily_close=100.0,
        tick_buf=buf1,
        bench_intraday_ret=0.0,
        bench_vel_45s=0.0,
        now_ts=t_eval1.timestamp(),
    )
    assert snap1 is not None
    assert snap1.dist_vwap > 0
    assert snap1.entry_mode != "MICRO_REVERSAL", "价格在 VWAP 上方时绝不能误报超跌反转 MICRO_REVERSAL"

    # 2) 价格已经涨离 15m 箱体高点 +2.0% -> 绝不再常亮 ORB_BREAKOUT 追高
    mbars_chase = [
        Bar("TSM", (t0 + timedelta(minutes=i)).astimezone(timezone.utc), 100.0, 100.5, 99.8, 100.2, 100_000.0)
        for i in range(15)
    ]
    buf2 = TickRingBuffer()
    for s_idx, px in enumerate((102.2, 102.35, 102.50)):
        ts = t0 + timedelta(minutes=15, seconds=s_idx * 15)
        buf2.ingest_quotes({"TSM": _mk_quote("TSM", px, ts)}, ts.timestamp(), day_et)
    t_eval2 = t0 + timedelta(minutes=15, seconds=30)
    snap2 = compute_pulse_snapshot(
        "TSM",
        _mk_quote("TSM", 102.50, t_eval2),
        session_minute_bars=mbars_chase,
        prev_daily_close=100.0,
        tick_buf=buf2,
        bench_intraday_ret=0.0,
        bench_vel_45s=0.0,
        now_ts=t_eval2.timestamp(),
    )
    assert snap2 is not None
    assert snap2.entry_mode != "ORB_BREAKOUT", "涨离箱体高点 +2% 已严重追高，不得继续报 ORB_BREAKOUT"


def test_exit_cooldown_and_two_stopouts_ban_same_day(tmp_path: Path) -> None:
    """验证普通止盈平仓也强制 10 分钟再入场冷却，且同日硬止损达 2 次的标的当日封禁。"""
    import json
    from dataclasses import replace

    t_mid = datetime(2026, 11, 30, 11, 0, 0, tzinfo=ET)
    sim_clock = [t_mid.astimezone(timezone.utc)]
    market = _PulseSimMarket(t_mid)
    cfg = replace(
        settings_for_strategy("intraday_pulse", capital_usd=10_000.0, mode="paper"),
        universe=("APP",),
        max_orders_per_day=0,
    )
    broker = PaperBroker(tmp_path / "ledger.json", initial_capital=10_000.0, clock=lambda: sim_clock[0])
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=market,
        risk_filter=LLMRiskFilter(settings=cfg, enabled=False),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        alpha_state_path=tmp_path / "alpha_state.json",
        clock=lambda: sim_clock[0],
    )

    # 双轮确认买进 APP -> 移动止盈卖出 -> 紧接着 20 秒内再脉冲也不允许立即买回（处于 600s 平仓冷却）
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=16)
    market.now = sim_clock[0]
    market.prices["APP"] = 402.5
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 403.0
    runner.run_cycle()
    assert "APP" in broker.positions()

    sim_clock[0] = sim_clock[0] + timedelta(seconds=10)
    market.now = sim_clock[0]
    market.prices["APP"] = 410.5
    runner.run_cycle()
    sim_clock[0] = sim_clock[0] + timedelta(seconds=4)
    market.now = sim_clock[0]
    market.prices["APP"] = 408.8
    runner.run_cycle()
    assert "APP" not in broker.positions()

    alpha_doc = json.loads((tmp_path / "alpha_state.json").read_text(encoding="utf-8"))
    assert "APP" in (alpha_doc.get("reentry_cooldowns") or {}), "非止损平仓必须写入 10 分钟再入场冷却"

    # 30 秒内再次冲高也必须被冷却拦截
    for step in range(3):
        sim_clock[0] = sim_clock[0] + timedelta(seconds=6)
        market.now = sim_clock[0]
        market.prices["APP"] = 410.0 + step * 0.4
        runner.run_cycle()
    assert broker.positions() == {}, "平仓冷却期内绝不允许 3 秒原地买回"

    # 模拟 APP 同日已触发 2 次硬止损 -> 即便冷却过期也当日封禁
    runner._pulse_exit_cooldown.clear()
    runner._pulse_stop_cooldown.clear()
    runner._pulse_stopout_counts["APP"] = 2
    for step in range(3):
        sim_clock[0] = sim_clock[0] + timedelta(seconds=6)
        market.now = sim_clock[0]
        market.prices["APP"] = 411.5 + step * 0.4
        st_ban = runner.run_cycle()
    assert broker.positions() == {}, "同日硬止损达 2 次必须当日封禁该标的"
    assert "已封禁" in st_ban["signals"]["APP"]["reason"]
