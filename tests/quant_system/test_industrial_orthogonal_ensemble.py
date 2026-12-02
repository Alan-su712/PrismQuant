"""L2 工业基石 B：海龟 CTA + 市场中性协整配对 + 正交组合优化 Ensemble 专项测试。"""

from __future__ import annotations

import math

import numpy as np

from quant_system.industrial.orthogonal_ensemble import (
    optimize_orthogonal_ensemble,
    run_pairs_stat_arb_engine,
    run_turtle_cta_engine,
)


def _make_trend_bars(n: int = 220, drift: float = 0.0025, vol: float = 0.008, seed: int = 42) -> list[dict[str, float]]:
    rng = np.random.default_rng(seed)
    px = 100.0
    out = []
    for _ in range(n):
        r = drift + vol * float(rng.normal())
        px = max(1.0, px * (1.0 + r))
        hi = px * (1.0 + abs(vol) * 0.6)
        lo = px * (1.0 - abs(vol) * 0.6)
        out.append({"high": round(hi, 4), "low": round(lo, 4), "close": round(px, 4)})
    return out


def test_turtle_cta_captures_trend_and_scales_by_atr() -> None:
    """海龟 CTA 应在强趋势中捕获正向收益，并对高波动品种自动分配更小权重（ATR 归一化）。"""
    low_vol_trend = _make_trend_bars(220, drift=0.003, vol=0.005, seed=1)
    high_vol_trend = _make_trend_bars(220, drift=0.003, vol=0.025, seed=2)

    res = run_turtle_cta_engine(
        {"LOW_VOL": low_vol_trend, "HIGH_VOL": high_vol_trend},
        entry_window=20,
        exit_window=10,
        atr_window=20,
        risk_per_unit=0.01,
    )
    assert res["ok"] is True
    assert res["total_entries"] >= 2
    assert res["metrics"]["total_return_pct"] > 0.0
    assert res["symbols"]["HIGH_VOL"]["atr_pct"] > res["symbols"]["LOW_VOL"]["atr_pct"]
    # 若两者均持多头，低波动品种目标权重应不小于高波动品种
    if res["symbols"]["LOW_VOL"]["target_weight"] > 0 and res["symbols"]["HIGH_VOL"]["target_weight"] > 0:
        assert res["symbols"]["LOW_VOL"]["target_weight"] >= res["symbols"]["HIGH_VOL"]["target_weight"]


def test_pairs_stat_arb_mean_reverts_and_stops_on_structural_break() -> None:
    """市场中性协整配对在均值回归期应盈利且近零 Beta；遇到单边脱轨必须触发防接飞刀硬止损。"""
    rng = np.random.default_rng(7)
    n = 240
    # 构造带均值回归价差的协整资产对
    x = np.cumsum(0.012 * rng.normal(size=n))
    spread = np.zeros(n)
    for t in range(1, n):
        spread[t] = 0.72 * spread[t - 1] + 0.018 * float(rng.normal())
    # 在尾部 30 步注入一次单边脱轨（模拟暴跌/基本面破裂），验证防接飞刀熔断
    spread[-30:] += np.linspace(0.0, 0.25, 30)

    pa = 100.0 * np.exp(1.1 * x + spread)
    pb = 100.0 * np.exp(x)
    bars_a = [{"close": float(v)} for v in pa]
    bars_b = [{"close": float(v)} for v in pb]

    res = run_pairs_stat_arb_engine(
        bars_a,
        bars_b,
        sym_a="A",
        sym_b="B",
        lookback=50,
        entry_z=1.8,
        exit_z=0.4,
        stop_z=3.2,
    )
    assert res["ok"] is True
    assert abs(res["beta_to_primary"]) < 0.35
    assert res["median_half_life_bars"] is not None
    assert res["stop_triggers"] >= 1  # 验证单边脱轨熔断真实触发，绝不一路接飞刀


def test_orthogonal_ensemble_walk_forward_and_black_litterman() -> None:
    """正交 Ensemble 应输出 4 种合法归一权重、有效独立策略数，并在 Black-Litterman 观点倾斜下生效。"""
    rng = np.random.default_rng(101)
    n = 200
    r_cta = 0.0007 + 0.008 * rng.normal(size=n)
    r_pairs = 0.0005 + 0.004 * rng.normal(size=n)
    r_lp = 0.0004 + 0.003 * rng.normal(size=n)

    res = optimize_orthogonal_ensemble(
        {"turtle_cta": r_cta.tolist(), "pairs_arb": r_pairs.tolist(), "slow_lp": r_lp.tolist()},
        views={"turtle_cta": (0.28, 0.80)},  # 强看多 CTA 观点
        is_fraction=0.60,
        purge_gap=5,
    )
    assert res["ok"] is True
    assert res["effective_independent_strategies"] > 2.2
    assert abs(res["avg_pairwise_correlation"]) < 0.35
    for method_name, alloc in res["allocations"].items():
        w = alloc["weights"]
        assert abs(sum(w.values()) - 1.0) < 1e-3, method_name
        assert all(val >= -1e-6 for val in w.values()), method_name
        assert alloc["oos_metrics"]["n_obs"] == res["oos_bars"]

    # Black-Litterman 看多 CTA 观点应使 CTA 权重高于纯最小方差权重
    assert (
        res["allocations"]["black_litterman"]["weights"]["turtle_cta"]
        > res["allocations"]["min_variance_shrunk"]["weights"]["turtle_cta"]
    )
