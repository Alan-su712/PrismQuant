"""因果龙头 80/20（SPY/QQQ + SHY）策略纯函数测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from quant_system.data.bars import Bar
from quant_system.strategy.causal_leader_80_20 import (
    CAUSAL_LEADER_UNIVERSE,
    compute_causal_leader_weights_from_bars,
)


def _make_bars(symbol: str, n: int, drift: float, noise: float = 0.0) -> list[Bar]:
    px = 100.0
    out: list[Bar] = []
    start = datetime(2025, 1, 2, 5, tzinfo=timezone.utc)
    for i in range(n):
        step_ret = drift + (noise if i % 2 == 0 else -noise)
        px *= 1.0 + step_ret
        ts = start + timedelta(days=i)
        out.append(Bar(symbol=symbol, timestamp=ts, open=px, high=px, low=px, close=px, volume=1000.0))
    return out


def test_insufficient_bars_returns_empty():
    bars = {"SPY": _make_bars("SPY", 100, 0.001), "QQQ": _make_bars("QQQ", 200, 0.001), "SHY": _make_bars("SHY", 200, 0.0)}
    weights, info = compute_causal_leader_weights_from_bars(bars)
    assert weights == {}
    assert info["state"] == "insufficient"


def test_picks_higher_risk_adjusted_momentum_leader_80_20():
    bars = {
        "SPY": _make_bars("SPY", 200, 0.0005, noise=0.002),
        "QQQ": _make_bars("QQQ", 200, 0.0018, noise=0.002),
        "SHY": _make_bars("SHY", 200, 0.0001),
    }
    weights, info = compute_causal_leader_weights_from_bars(bars, held=[])
    assert weights == {"QQQ": 0.80, "SHY": 0.20}
    assert info["leader"] == "QQQ"
    assert CAUSAL_LEADER_UNIVERSE == ("SPY", "QQQ", "SHY")


def test_switch_hysteresis_prevents_small_flip():
    # QQQ slightly ahead of SPY (gap < 0.15), but SPY is currently held -> must stay SPY
    bars = {
        "SPY": _make_bars("SPY", 200, 0.00100, noise=0.005),
        "QQQ": _make_bars("QQQ", 200, 0.00105, noise=0.005),
        "SHY": _make_bars("SHY", 200, 0.0001),
    }
    w_hold_spy, info_spy = compute_causal_leader_weights_from_bars(bars, held=["SPY", "SHY"])
    assert abs(info_spy["scores"]["QQQ"] - info_spy["scores"]["SPY"]) < 0.15
    assert w_hold_spy == {"SPY": 0.80, "SHY": 0.20}

    # Same bars, cold start -> picks slightly higher QQQ
    w_cold, _ = compute_causal_leader_weights_from_bars(bars, held=[])
    assert w_cold == {"QQQ": 0.80, "SHY": 0.20}


def test_large_lead_triggers_switch_past_hysteresis():
    bars = {
        "SPY": _make_bars("SPY", 200, 0.0025, noise=0.003),
        "QQQ": _make_bars("QQQ", 200, 0.0002, noise=0.003),
        "SHY": _make_bars("SHY", 200, 0.0001),
    }
    weights, info = compute_causal_leader_weights_from_bars(bars, held=["QQQ", "SHY"])
    assert info["scores"]["SPY"] - info["scores"]["QQQ"] >= 0.15
    assert weights == {"SPY": 0.80, "SHY": 0.20}
