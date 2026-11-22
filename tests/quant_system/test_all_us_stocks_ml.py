"""H26 全美股高宽度前向 ML 严格清洗防泄露单元测试。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from quant_system.backtest.all_us_stocks_ml_audit import walk_forward_all_us_ml


def test_walk_forward_all_us_ml_purges_future_labels() -> None:
    rng = np.random.default_rng(99)
    n_days = 450
    base = date(2017, 1, 1)
    dates = [base + timedelta(days=i) for i in range(n_days)]

    panel_clean = []
    panel_corrupt = []
    for m_idx in range(20):
        t = 10 + m_idx * 20
        X = rng.uniform(-0.5, 0.5, size=(120, 16))
        y = rng.uniform(-0.5, 0.5, size=120)
        le = t + 60
        panel_clean.append({
            "t": t, "exec": t + 1, "cols": list(range(120)),
            "dvols": [1e8] * 120, "nasdaq": np.zeros(120, dtype=bool),
            "X": X.copy(), "y": y.copy(), "label_end_idx": le,
        })
        y_bad = np.full(120, 50.0) if le > 330 else y.copy()
        panel_corrupt.append({
            "t": t, "exec": t + 1, "cols": list(range(120)),
            "dvols": [1e8] * 120, "nasdaq": np.zeros(120, dtype=bool),
            "X": X.copy(), "y": y_bad, "label_end_idx": le,
        })

    sc1, r1, n1 = walk_forward_all_us_ml(panel_clean, dates, eval_start_t=330)
    sc2, r2, n2 = walk_forward_all_us_ml(panel_corrupt, dates, eval_start_t=330)
    assert n1 >= 1 and n1 == n2
    assert np.allclose(sc1[330], sc2[330])
    assert np.allclose(r1[330], r2[330])
