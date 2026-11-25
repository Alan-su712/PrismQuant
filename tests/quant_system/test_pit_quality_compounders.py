from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np

from quant_system.strategy.pit_quality_compounders import (
    QualityParams,
    extract_pit_quality_metrics,
    liquidity_weights,
    rank_quality_candidates,
    select_quality_holdings,
)


def _row(start, end, filed, value, form="10-K"):
    days = (end - start).days if start else 0
    return {"start": start, "end": end, "filed": filed, "days": days, "form": form, "value": value}


def _series(extra=None):
    def annual(vals):
        rows = []
        for year, v, filed in vals:
            rows.append(_row(date(year, 1, 1), date(year, 12, 31), filed, v))
        return rows

    s = {
        "revenue": annual([(2021, 1000.0, date(2022, 2, 15)), (2022, 1200.0, date(2023, 2, 15))]),
        "net_income": annual([(2021, 90.0, date(2022, 2, 15)), (2022, 110.0, date(2023, 2, 15))]),
        "operating_cash_flow": annual([(2021, 120.0, date(2022, 2, 15)), (2022, 150.0, date(2023, 2, 15))]),
        "assets": [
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


def test_metrics_basic_values():
    m = extract_pit_quality_metrics(_series(), AS_OF)
    assert m is not None
    assert abs(m["cfo_to_assets"] - 150.0 / 1600.0) < 1e-9
    assert abs(m["roa"] - 110.0 / 1600.0) < 1e-9
    assert abs(m["rev_growth"] - 0.2) < 1e-9


def test_future_filings_cannot_change_metrics():
    base = extract_pit_quality_metrics(_series(), AS_OF)
    huge = {
        # filed 恰好等于 as_of、晚于 as_of、end 晚于 as_of：都必须被忽略
        "revenue": [_row(date(2023, 1, 1), date(2023, 12, 31), AS_OF, 9e9)],
        "net_income": [_row(date(2023, 1, 1), date(2023, 12, 31), date(2024, 2, 1), 9e9)],
        "operating_cash_flow": [_row(date(2023, 1, 1), date(2023, 6, 30), AS_OF, 9e9)],
        "assets": [_row(None, date(2023, 6, 30), AS_OF, 9e9), _row(None, date(2024, 3, 31), date(2024, 5, 1), 9e9)],
    }
    assert extract_pit_quality_metrics(_series(huge), AS_OF) == base


def test_stale_filings_rejected():
    assert extract_pit_quality_metrics(_series(), date(2023, 2, 16) + (date(2024, 6, 1) - date(2023, 2, 16))) is None
    assert extract_pit_quality_metrics(_series(), date(2024, 5, 20)) is None  # 最近申报 2023-02-15，超过 457 天


def test_nonpositive_metric_rejected():
    s = _series()
    s["net_income"] = [_row(date(2021, 1, 1), date(2021, 12, 31), date(2022, 2, 15), -5.0),
                       _row(date(2022, 1, 1), date(2022, 12, 31), date(2023, 2, 15), -10.0)]
    assert extract_pit_quality_metrics(s, AS_OF) is None


def _universe(rows=100, cols=30, seed=2):
    rng = np.random.default_rng(seed)
    adj = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.01, (rows, cols)), axis=0)
    dv = rng.uniform(3e7, 3e8, (rows, cols))
    member = np.ones(cols, dtype=bool)
    metrics = {
        c: {"cfo_to_assets": 0.01 + 0.01 * c, "roa": 0.02 + 0.005 * ((c * 7) % 30), "rev_growth": 0.05 + 0.01 * ((c * 11) % 30)}
        for c in range(cols)
    }
    return adj, dv, member, metrics


def test_ranking_has_no_lookahead():
    adj, dv, member, metrics = _universe()
    t = 80
    base = rank_quality_candidates(metrics, dv, adj, member, t)
    adj2, dv2 = adj.copy(), dv.copy()
    adj2[t + 1:] = -5.0
    dv2[t + 1:] = 0.0
    assert rank_quality_candidates(metrics, dv2, adj2, member, t) == base


def test_ranking_orders_by_composite_and_filters_liquidity():
    adj, dv, member, metrics = _universe()
    dv[:, 0] = 1e6  # 流动性不足的股票被剔除
    cands, pool = rank_quality_candidates(metrics, dv, adj, member, 80)
    assert 0 not in {c.col for c in cands}
    scores = [c.score for c in cands]
    assert scores == sorted(scores, reverse=True)
    assert [r.rank for r in cands] == list(range(1, len(cands) + 1))
    assert {c for c, _ in pool} == {c.col for c in cands}


def test_liquidity_weights_cap_and_sum():
    rng = np.random.default_rng(0)
    dv = np.concatenate([[5e10], rng.uniform(3e7, 3e8, 19)])
    w = liquidity_weights(dv, QualityParams())
    assert abs(w.sum() - 1.0) < 1e-9
    assert w.max() <= 0.10 + 1e-9
    assert abs(liquidity_weights(np.ones(20) * 1e8, QualityParams(equal_weight=True)).sum() - 1.0) < 1e-9
    few = liquidity_weights([1e8] * 5, QualityParams())  # 持仓太少：每只封顶 10%，其余留现金
    assert abs(few.sum() - 0.5) < 1e-9


def test_hysteresis_keep_rank():
    adj, dv, member, metrics = _universe(cols=60)
    p = QualityParams(top_k=5, keep_rank=8, min_dollar_volume=1.0)
    metrics = {c: {"cfo_to_assets": 0.01 + 0.01 * c, "roa": 0.01 + 0.01 * c, "rev_growth": 0.01 + 0.01 * c} for c in range(60)}
    cands, _ = rank_quality_candidates(metrics, dv, adj, member, 80, p)
    assert cands[7].col in select_quality_holdings(cands, [cands[7].col], p)
    assert cands[8].col not in select_quality_holdings(cands, [cands[8].col], p)
    assert len(select_quality_holdings(cands, [cands[8].col], p)) == 5


def test_audit_never_touches_holdout_and_uses_guards():
    src = Path("research/archive_audits/pit_quality_compounders_audit.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    assert "load_market_with_qqq" in src and 'Store("v1")' in src
