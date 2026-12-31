"""因子方向只用切点前已结算标签，后段只验证，不得反向挑选。"""
from __future__ import annotations

import numpy as np
import pytest

from quant_system.research_os import factor_lab


def _bars(*, reverse_at=200, side=1, random=False):
    signals = np.sin(np.arange(200) * 0.5)
    if random:
        signals = np.random.default_rng(28).normal(size=200)
    bars = []
    c = 100.0
    for i, signal in enumerate(signals):
        o = c
        if i:
            c *= 1 + side * (0.003 if i < reverse_at else -0.003) * signals[i - 1]
        bars.append(dict(t=1680000000 + 3600 * i, c=c, o=o, h=max(o, c), l=min(o, c),
                         v=1000.0, qv=1000 * c, tbv=500.0, tbqv=500 * c, n=100,
                         funding_rate=signal * 0.0001))
    return bars


def _evaluate(bars, horizon=1, peers=False):
    return factor_lab.evaluate_factor_expression(
        bars, "funding_pressure", forward_horizon=horizon,
        include_hmm=False, include_correlation_profile=peers,
    )


@pytest.mark.parametrize("side", [1, -1])
def test_late_reversal_does_not_reorient_early_signal(side):
    result = _evaluate(_bars(reverse_at=65, side=side))
    life, rec = result["lifecycle"], result["recommendation"]
    assert side * life["early_rank_ic"] == pytest.approx(0.2573)
    assert side * life["recent_rank_ic"] == -1
    assert rec["is_oos_retention_pct"] == 0
    assert not life["gates"]["decay_pass"]
    assert life["positive_rolling_pct"] == 0
    assert life["stage"] == "retired"
    assert rec["action_code"] != "deploy_candidate"
    assert life["reference_direction"] == ("positive" if side > 0 else "negative")
    assert result["direction"] != life["reference_direction"]
    assert result["direction_scope"] == "full_sample_diagnostic"


def test_boundary_labels_and_rolling_windows_become_visible_only_on_maturity():
    a, b = [_evaluate(_bars(reverse_at=i), horizon=4) for i in (200, 100)]
    ca, cb = a["lifecycle"], b["lifecycle"]
    assert ca["early_rank_ic"] == cb["early_rank_ic"]
    assert ca["early_count"] == cb["early_count"] == 96
    assert ca["recent_count"] == cb["recent_count"] == 96
    assert ca["recent_rank_ic"] > 0 > cb["recent_rank_ic"]
    assert [r for r in a["rolling_ic"] if r["idx"] < 100] == [r for r in b["rolling_ic"] if r["idx"] < 100]
    assert a["rolling_ic"][0]["idx"] == 43
    assert a["rolling_ic"][-1]["t"] == 1680000000 + 199 * 3600
    assert a["diagnostic_series"][96]["fwd_ret_available_t"] == 1680000000 + 100 * 3600
    assert a["diagnostic_series"][-1]["fwd_ret_available_t"] is None


@pytest.mark.parametrize("missing", [slice(0, 88), slice(111, 200), slice(120, 200)])
def test_missing_observations_do_not_move_split_or_allow_short_halves(monkeypatch, missing):
    bars = _bars(random=True)
    full = _evaluate(bars)
    original = factor_lab.compile_and_eval_factor

    def sparse(formula, fields):
        values = original(formula, fields).copy()
        if formula == "funding_pressure":
            values[missing] = np.nan
        return values

    monkeypatch.setattr(factor_lab, "compile_and_eval_factor", sparse)
    result = _evaluate(bars, peers=True)
    life = result["lifecycle"]
    assert life["early_count"] == (11 if missing.start == 0 else 99)
    if missing.start:
        assert life["early_rank_ic"] == full["lifecycle"]["early_rank_ic"]
    if missing.start == 120:
        assert life["recent_count"] == 20
        return
    assert not life["gates"]["decay_pass"]
    assert result["recommendation"]["is_oos_retention_pct"] == 0
    assert result["recommendation"]["action_code"] != "deploy_candidate"


@pytest.mark.parametrize("side", [1, -1])
def test_stable_direction_can_reach_paper_candidate_only_with_evidence(side):
    bars = _bars(random=True, side=side)
    positive = _evaluate(bars, peers=True)
    assert positive["lifecycle"]["gates"]["decay_pass"]
    assert positive["recommendation"]["action_code"] == "deploy_candidate"
    assert _evaluate(bars)["recommendation"]["action_code"] != "deploy_candidate"
    for row in bars[:100]:
        row["funding_rate"] = 0
    unproven = _evaluate(bars, peers=True)
    assert not unproven["lifecycle"]["gates"]["decay_pass"]
    assert unproven["recommendation"]["is_oos_retention_pct"] == 0
    assert unproven["recommendation"]["action_code"] != "deploy_candidate"


def test_unordered_observation_cannot_supply_validation_evidence():
    bars = _bars(random=True)
    bars[100]["t"] = bars[99]["t"]
    result = _evaluate(bars, peers=True)
    assert not result["lifecycle"]["gates"]["decay_pass"]
    assert result["recommendation"]["action_code"] != "deploy_candidate"


def test_pooled_direction_cannot_overrule_consistent_within_period_signs():
    bars = _bars(random=True)
    for i, bar in enumerate(bars):
        bar["funding_rate"] += -0.001 if i < 100 else 0.001
        if i:
            bar["c"] *= np.exp(0.02 * min(i, 99) - 0.02 * max(i - 99, 0))
            bar["o"] = bars[i - 1]["c"]
            bar["h"], bar["l"] = max(bar["o"], bar["c"]), min(bar["o"], bar["c"])
    result = _evaluate(bars, peers=True)
    life = result["lifecycle"]
    assert life["early_rank_ic"] == life["recent_rank_ic"] == 1
    assert result["direction"] == "negative"
    assert life["reference_direction"] == "positive"
    assert result["recommendation"]["is_oos_retention_pct"] == 100
    assert result["recommendation"]["action_code"] != "deploy_candidate"


def test_rounding_does_not_open_decay_gate(monkeypatch):
    original = factor_lab._spearman
    halves = iter((1.0, 0.596))

    def near_threshold(a, b):
        return next(halves) if len(a) in (99, 100) else original(a, b)

    monkeypatch.setattr(factor_lab, "_spearman", near_threshold)
    result = _evaluate(_bars(random=True), peers=True)
    assert result["lifecycle"]["decay_ratio"] == 0.60
    assert not result["lifecycle"]["gates"]["decay_pass"]
    assert result["recommendation"]["is_oos_retention_pct"] == 59.6
    assert result["recommendation"]["action_code"] != "deploy_candidate"


def test_raw_quantile_spread_keeps_original_sign_for_display():
    result = _evaluate(_bars(reverse_at=65))
    metrics = result["metrics"]
    q = result["quantiles"]
    assert metrics["top_bottom_spread_bps"] > 0
    assert metrics["raw_top_bottom_spread_bps"] == pytest.approx(
        q[-1]["mean_ret_bps"] - q[0]["mean_ret_bps"], abs=0.01,
    )
    assert metrics["raw_top_bottom_spread_bps"] < 0
    assert metrics["direction_scope"] == "full_sample_diagnostic"


def test_full_sample_significance_cannot_replace_recent_evidence(monkeypatch):
    original = factor_lab._spearman_newey_west_hac

    def weak_recent(a, b, horizon):
        return (99, 1.599) if len(a) == 99 else original(a, b, horizon)

    monkeypatch.setattr(factor_lab, "_spearman_newey_west_hac", weak_recent)
    result = _evaluate(_bars(random=True), peers=True)
    assert result["metrics"]["neff_t_stat"] > 1.6
    assert result["lifecycle"]["gates"]["decay_pass"]
    assert not result["lifecycle"]["gates"]["neff_t_pass"]
    assert result["recommendation"]["action_code"] != "deploy_candidate"
