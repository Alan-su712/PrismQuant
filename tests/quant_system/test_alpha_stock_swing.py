"""高弹性美股 20 股波段择时引擎（alpha_stock_swing）单元测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.data.bars import Bar
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_STOCK_UNIVERSE,
    AlphaParams,
    compute_stock_snapshot,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)
from quant_system.symbol_names import cn_name


def _bars_from_closes(symbol: str, closes: list[float], vol: float = 2_000_000.0) -> list[Bar]:
    start = datetime(2025, 1, 2, 21, 0, tzinfo=timezone.utc)
    out: list[Bar] = []
    for i, c in enumerate(closes):
        o = c * 0.995
        h = c * 1.012
        l = c * 0.988
        out.append(Bar(symbol, start + timedelta(days=i), o, h, l, c, vol))
    return out


def test_universe_has_20_unique_stocks_all_with_chinese_names():
    assert len(ALPHA_STOCK_UNIVERSE) == 20
    assert len(set(ALPHA_STOCK_UNIVERSE)) == 20
    assert "SPY" not in ALPHA_STOCK_UNIVERSE and "QQQ" not in ALPHA_STOCK_UNIVERSE
    missing = [s for s in ALPHA_STOCK_UNIVERSE if not cn_name(s)]
    assert missing == [], f"Missing CN names: {missing}"


def test_market_regime_detects_bull_and_bear_crash():
    bull_closes = [100.0 * (1.003 ** i) for i in range(80)]
    bear_closes = [100.0 * (0.994 ** i) for i in range(80)]
    r_bull = evaluate_market_regime(_bars_from_closes("QQQ", bull_closes))
    r_bear = evaluate_market_regime(_bars_from_closes("QQQ", bear_closes))
    assert r_bull.state == "BULL_OFFENSE" and r_bull.max_positions == 3
    assert r_bear.state == "BEAR_CRASH" and r_bear.max_positions == 2


def test_dip_reversal_buys_oversold_bounce_not_falling_knife():
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    # Uptrend followed by sharp 4-day flush (-12%)
    closes = [100.0 * (1.004 ** i) for i in range(74)]
    peak = closes[-1]
    closes.extend([peak * 0.97, peak * 0.94, peak * 0.91, peak * 0.89])
    bars = _bars_from_closes("NVDA", closes)

    # Falling knife: live price still below prev_close & prev_low -> WATCH
    snap_fall = compute_stock_snapshot("NVDA", bars, bull_qqq, live_price=closes[-1] * 0.985)
    assert snap_fall is not None and snap_fall.entry_mode == "WATCH"

    # Right-side bounce above prev_close -> DIP_REVERSAL
    snap_bounce = compute_stock_snapshot("NVDA", bars, bull_qqq, live_price=closes[-1] * 1.015)
    assert snap_bounce is not None and snap_bounce.entry_mode == "DIP_REVERSAL"
    assert snap_bounce.score >= 64.0


def test_trend_leader_ranks_strong_outperformer():
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    # Steady strong uptrend beating QQQ with moderate RSI5 (slight pullback near EMA10)
    closes = [100.0 * (1.0055 ** i) for i in range(76)]
    closes.extend([closes[-1] * 0.995, closes[-1] * 0.992, closes[-1] * 0.996, closes[-1] * 1.002])
    snap = compute_stock_snapshot("PLTR", _bars_from_closes("PLTR", closes), bull_qqq)
    assert snap is not None
    assert snap.entry_mode == "TREND_LEADER"
    assert snap.score >= 60.0

    cands = rank_alpha_candidates({"PLTR": snap}, held_symbols=set(), stopped_out=set(), llm_lights={"PLTR": "green"})
    assert [c.symbol for c in cands] == ["PLTR"]
    blocked = rank_alpha_candidates({"PLTR": snap}, held_symbols=set(), stopped_out=set(), llm_lights={"PLTR": "red"})
    assert blocked == []


def test_exits_hard_stop_trailing_stop_exhaustion_and_ai_red():
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    closes = [100.0 * (1.004 ** i) for i in range(80)]
    snap = compute_stock_snapshot("NVDA", _bars_from_closes("NVDA", closes), bull_qqq)
    assert snap is not None

    # 1. Hard stop hit
    d_hard = evaluate_position_exit(
        entry_price=100.0, high_water_mark=101.0, intraday_high=101.0, bid_price=93.0,
        snap=snap, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="green",
    )
    assert d_hard.should_exit and d_hard.exit_type == "HARD_STOP" and d_hard.stopped_out is True

    # 2. Trailing stop activates after +12% peak and locks profit on drawdown
    d_trail = evaluate_position_exit(
        entry_price=100.0, high_water_mark=115.0, intraday_high=115.0, bid_price=104.0,
        snap=snap, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="green",
    )
    assert d_trail.should_exit and d_trail.exit_type == "TRAILING_STOP" and d_trail.trailing_stop_price is not None

    # 3. Exhaustion top exit on huge gain + RSI5 >= 84 + intraday pullback
    parabolic = [100.0 * (1.002 ** i) for i in range(70)] + [115.0 * (1.028 ** k) for k in range(10)]
    snap_hot = compute_stock_snapshot("APP", _bars_from_closes("APP", parabolic), bull_qqq)
    assert snap_hot is not None and snap_hot.rsi5 >= 84.0
    d_top = evaluate_position_exit(
        entry_price=100.0, high_water_mark=130.0, intraday_high=130.0, bid_price=125.0,
        snap=snap_hot, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="green",
    )
    assert d_top.should_exit and d_top.exit_type == "EXHAUSTION_TOP"

    # 4. DeepSeek AI red light protective exit when price weakens
    d_ai = evaluate_position_exit(
        entry_price=100.0, high_water_mark=102.0, intraday_high=102.0, bid_price=98.0,
        snap=snap, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="red",
    )
    assert d_ai.should_exit and d_ai.exit_type == "AI_RED_EXIT"
