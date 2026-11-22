"""H30 PIT SEC Form 4 内部人集群增持打分与因果 CIK 映射单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np

from quant_system.backtest.pit_sec_form4_insider_audit import (
    compute_insider_score,
    resolve_cik_from_spans,
)


def test_compute_insider_score_prefers_csuite_cluster_buying_over_selling() -> None:
    n_buyers = np.array([0, 1, 3])
    buy_dol = np.array([0.0, 200_000.0, 1_500_000.0])
    net_ratio = np.array([-1.0, 0.5, 1.0])
    csuite = np.array([False, False, True])
    sc = compute_insider_score(n_buyers, buy_dol, net_ratio, csuite)
    assert sc[2] > sc[1] > sc[0]


def test_resolve_cik_from_spans_never_uses_future_span() -> None:
    spans = {"AAA": [("0000001111", date(2015, 1, 1), date(2024, 12, 31))]}
    assert resolve_cik_from_spans(spans, "AAA", date(2014, 12, 31)) is None
    assert resolve_cik_from_spans(spans, "AAA", date(2015, 1, 1)) == "0000001111"
