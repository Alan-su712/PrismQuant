from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np

from quant_system.strategy.pit_quality_accel_trend import (
    QualityAccelParams,
    extract_pit_accel_metrics,
    rank_accel_candidates,
)
from quant_system.strategy.pit_quality_compounders import liquidity_weights


def _row(start, end, filed, value, form="10-K"):
    days = (end - start).days if start else 0
    return {"start": start, "end": end, "filed": filed, "days": days, "form": form, "value": value}


def _series(extra=None):
    def annual(vals):
        return [_row(date(y, 1, 1), date(y, 12, 31), f, v) for y, v, f in vals]

    s = {
        "revenue": annual([(2020, 900.0, date(2021, 2, 15)), (2021, 1000.0, date(2022, 2, 15)), (2022, 1200.0, date(2023, 2, 15))]),
        "net_income": annual([(2020, 60.0, date(2021, 2, 15)), (2021, 90.0, date(2022, 2, 15)), (2022, 150.0, date(2023, 2, 15))]),
        "operating_cash_flow": annual([(2020, 100.0, date(2021, 2, 15)), (2021, 120.0, date(2022, 2, 15)), (2022, 170.0, date(2023, 2, 15))]),
        "assets": [
            _row(None, date(2020, 12, 31), date(2021, 2, 15), 1400.0),
            _row(None, date(2021, 12, 31), date(2022, 2, 15), 1500.0),
            _row(None, date(2022, 12, 31), date(2023, 2, 15), 1600.0),
        ],
        "capex": [], "gross_profit": [], "operating_income": [],
    }
    if extra:
        for k, rows in extra.items():
            s[k] = s[k] + rows
    return s


AS_OF = date(2023, 6, 30)


def test_delta_roa_value():
    m = extract_pit_accel_metrics(_series(), AS_OF)
    assert m is not None
    roa_now = 150.0 / 1600.0
    roa_prev = 90.0 / 1500.0  # as_of−365 天 = 2022-06-30：最新可用的是 FY2021
    assert abs(m["roa"] - roa_now) < 1e-9
    assert abs(m["delta_roa"] - (roa_now - roa_prev)) < 1e-9


def test_future_filings_cannot_change_accel_metrics():
    base = extract_pit_accel_metrics(_series(), AS_OF)
    huge = {
        "revenue": [_row(date(2023, 1, 1), date(2023, 12, 31), AS_OF, 9e9)],
        "net_income": [_row(date(2023, 1, 1), date(2023, 12, 31), date(2024, 2, 1), 9e9)],
        "operating_cash_flow": [_row(date(2023, 1, 1), date(2023, 6, 30), AS_OF, 9e9)],
        "assets": [_row(None, date(2023, 6, 30), AS_OF, 9e9)],
    }
    assert extract_pit_accel_metrics(_series(huge), AS_OF) == base


def test_prior_year_uses_only_filings_before_prior_asof():
    # 一份 2022-08 才申报的 FY2021 修订值：不能影响 as_of−365 天（2022-06-30）的 ROA
    revised = {"net_income": [_row(date(2021, 1, 1), date(2021, 12, 31), date(2022, 8, 1), 9000.0)]}
    assert extract_pit_accel_metrics(_series(revised), AS_OF) == extract_pit_accel_metrics(_series(), AS_OF)


def test_missing_prior_year_returns_none():
    s = _series()
    s["net_income"] = [r for r in s["net_income"] if r["end"].year == 2022]
    assert extract_pit_accel_metrics(s, AS_OF) is None


def _universe(rows=300, cols=30, seed=5):
    rng = np.random.default_rng(seed)
    adj = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.01, (rows, cols)), axis=0)
    dv = rng.uniform(3e7, 3e8, (rows, cols))
    member = np.ones(cols, dtype=bool)
    metrics = {
        c: {
            "cfo_to_assets": 0.01 + 0.01 * c, "roa": 0.02 + 0.005 * ((c * 7) % 30), "rev_growth": 0.05 + 0.01 * ((c * 11) % 30),
            "delta_roa": -0.02 + 0.003 * ((c * 13) % 30),
        }
        for c in range(cols)
    }
    return adj, dv, member, metrics


def test_ranking_no_lookahead_for_prices_and_52w_high():
    adj, dv, member, metrics = _universe()
    t = 280
    base = rank_accel_candidates(metrics, dv, adj, member, t)
    adj2, dv2 = adj.copy(), dv.copy()
    adj2[t + 1:] = np.random.default_rng(3).uniform(1e-3, 1e9, adj2[t + 1:].shape)
    dv2[t + 1:] = 0.0
    assert rank_accel_candidates(metrics, dv2, adj2, member, t) == base


def test_52w_high_toggle_changes_ranking_but_not_pool():
    adj, dv, member, metrics = _universe()
    a = rank_accel_candidates(metrics, dv, adj, member, 280, QualityAccelParams(use_52w_high=True))
    b = rank_accel_candidates(metrics, dv, adj, member, 280, QualityAccelParams(use_52w_high=False))
    assert {c.col for c in a[0]} == {c.col for c in b[0]}
    assert [c.col for c in a[0]] != [c.col for c in b[0]]


def test_weight_cap_008_and_params():
    p = QualityAccelParams()
    assert (p.top_k, p.keep_rank, p.weight_cap, p.high_window) == (25, 40, 0.08, 252)
    rng = np.random.default_rng(0)
    w = liquidity_weights(np.concatenate([[5e10], rng.uniform(3e7, 3e8, 24)]), p)
    assert abs(w.sum() - 1.0) < 1e-9 and w.max() <= 0.08 + 1e-9


def test_audit_never_touches_holdout():
    src = Path("research/archive_audits/pit_quality_accel_trend_audit.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    assert "load_market_with_qqq" in src and 'Store("v1")' in src
