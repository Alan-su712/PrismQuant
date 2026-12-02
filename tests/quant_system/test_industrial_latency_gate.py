"""L2 工业基石 A：延迟敏感度与执行衰减压测闸门专项测试。"""

from __future__ import annotations

import math

from quant_system.industrial.latency_gate import run_latency_sensitivity_gate
from quant_system.prism_mind.strategy_forge import forge_and_audit_strategy


def test_low_freq_trend_is_latency_immune() -> None:
    """日线低频趋势策略在 500ms 甚至 2000ms 本地延迟下应几乎无衰减（LATENCY_IMMUNE）。"""
    bars = []
    px = 100.0
    for i in range(180):
        # 温和趋势上涨 + 少量波动
        px *= 1.0 + 0.0022 + 0.004 * math.sin(i / 7.0)
        bars.append({"close": round(px, 4)})
    # 低频持有信号：仅在第 10 天建仓一次并长持
    signals = [0] * 10 + [1] * 170

    rep = run_latency_sensitivity_gate(
        bars,
        signals,
        bar_seconds=86400.0,
        local_infra_latency_ms=500,
    )
    assert rep["ok"] is True
    assert rep["passed"] is True
    assert rep["verdict"] == "LATENCY_IMMUNE"
    assert rep["sharpe_retention_at_local_pct"] >= 95.0
    assert rep["alpha_half_life_ms"] == ">2000"


def test_high_turnover_short_bar_strategy_gets_latency_killed() -> None:
    """极短周期（5s bar）高频翻仓的薄利策略，在 500ms 本地延迟下必须被 LATENCY_KILLED 一票否决。"""
    # 真实高频薄利特征：每根 bar 波动较大，0ms 理想零延迟胜率略高于 50% 有微薄正夏普，
    # 但频繁翻仓（delta=2）导致 500ms 逆向选择滑点直接吞没全部薄利
    bars = []
    signals = []
    px = 100.0
    for i in range(220):
        # 每 5 步中 3 步顺信号小赚 +0.0030，2 步逆信号亏 -0.0030 => 0ms 平均每步 +0.0006
        sig = 1 if (i % 2 == 0) else -1
        win = (i % 5) in (0, 1, 2)
        step_ret = (0.0030 if win else -0.0030) * sig
        bars.append({"close": round(px, 6)})
        signals.append(sig)
        px *= 1.0 + step_ret

    rep = run_latency_sensitivity_gate(
        bars,
        signals,
        bar_seconds=5.0,
        fee_bps_roundtrip=0.0,
        base_slippage_bps=0.0,
        adverse_selection_coeff=0.65,
        local_infra_latency_ms=500,
    )
    assert rep["ok"] is True
    assert rep["baseline_sharpe"] > 0.0
    assert rep["local_sharpe"] <= 0.0
    assert rep["passed"] is False
    assert rep["verdict"] == "LATENCY_KILLED"
    assert rep["alpha_half_life_ms"] is not None


def test_cross_bar_lag_causes_signal_staleness() -> None:
    """当延迟 >= 1 根 bar 时，应严格因果右移信号（lag_bars >= 1）而不偷看未来。"""
    bars = []
    signals = []
    px = 100.0
    for i in range(120):
        sig = 1 if (i % 2 == 0) else -1
        bars.append({"close": round(px, 6)})
        signals.append(sig)
        px *= 1.0 + 0.002 * sig

    rep = run_latency_sensitivity_gate(
        bars,
        signals,
        bar_seconds=1.0,
        latencies_ms=(0, 500, 1000),
        fee_bps_roundtrip=0.0,
        base_slippage_bps=0.0,
        local_infra_latency_ms=1000,
    )
    pt_1000 = next(p for p in rep["profile"] if p["latency_ms"] == 1000)
    assert pt_1000["lag_bars"] == 1
    assert rep["verdict"] == "LATENCY_KILLED"


def test_strategy_forge_attaches_latency_audit_without_breaking_legacy_contract() -> None:
    """forge_and_audit_strategy 应无缝输出 latency_audit，且不破坏既有合约字段。"""
    res = forge_and_audit_strategy("经典双均线趋势跟踪", domain="tradfi")
    assert res["ok"] is True
    assert "latency_audit" in res
    la = res["latency_audit"]
    assert la["ok"] is True
    assert len(la["profile"]) >= 5
    assert la["local_infra_latency_ms"] == 500
