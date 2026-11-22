"""H23 Broad-800 PIT US 三柱评分与严格因果 CIK 解析单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np

from quant_system.backtest.us_broad800_qvm_audit import (
    _is_in_sp500,
    _resolve_cik_asof,
    score_broad_3pillar,
)


def test_score_broad_3pillar_ranking_and_nan_handling() -> None:
    # 3 stocks x 8 features: [cfo/a, roa, opm, rev_g, sue, res_alpha, high_52w, fip]
    X = np.array([
        [0.05, 0.02, 0.05, -0.05, -0.02, -0.10, 0.70, -0.20],  # weak across all 3 pillars
        [np.nan, np.nan, np.nan, np.nan, np.nan, 0.05, 0.85, 0.05],  # missing SEC, mid momentum
        [0.25, 0.18, 0.30, 0.25, 0.05, 0.35, 0.99, 0.30],  # strong across all 3 pillars
    ])
    sc = score_broad_3pillar(X)
    assert sc.shape == (3,)
    assert np.all(np.isfinite(sc))
    assert sc[2] > sc[1] > sc[0]


def test_resolve_cik_asof_strictly_causal() -> None:
    tl = ([date(2012, 1, 3), date(2018, 6, 1)], ["0000001111", "0000002222"])
    assert _resolve_cik_asof(tl, date(2011, 12, 31)) is None
    assert _resolve_cik_asof(tl, date(2012, 1, 3)) == "0000001111"
    assert _resolve_cik_asof(tl, date(2018, 5, 31)) == "0000001111"
    assert _resolve_cik_asof(tl, date(2018, 6, 1)) == "0000002222"


def test_is_in_sp500_bounds() -> None:
    spans = {"AAA": [(date(2015, 1, 1), date(2020, 12, 31))]}
    assert not _is_in_sp500(spans, "AAA", date(2014, 12, 31))
    assert _is_in_sp500(spans, "AAA", date(2015, 1, 1))
    assert _is_in_sp500(spans, "AAA", date(2020, 12, 31))
    assert not _is_in_sp500(spans, "AAA", date(2021, 1, 1))
    assert not _is_in_sp500(spans, "BBB", date(2018, 6, 1))
