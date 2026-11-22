"""H24 受经济符号约束的非负收缩五柱元 ML 单元测试（含严格清洗防泄露校验）。"""

from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from quant_system.strategy.pit_constrained_pillar_ml import (
    ConstrainedPillarMlParams,
    fit_simplex_pillar_weights,
    walk_forward_pillar_ml,
)


def test_fit_simplex_weights_nonnegative_and_recovers_signal() -> None:
    rng = np.random.default_rng(42)
    P = rng.uniform(-0.5, 0.5, size=(500, 5))
    # True target driven purely by pillar 3 (momentum) + noise
    y = 0.8 * P[:, 3] + rng.normal(0.0, 0.1, size=500)
    w = np.ones(500)
    shrunk, raw = fit_simplex_pillar_weights(P, y, w, l2_prior=0.01, prior_shrinkage=0.50)
    assert np.all(raw >= -1e-9) and np.isclose(raw.sum(), 1.0)
    assert np.all(shrunk >= 0.10 - 1e-9) and np.isclose(shrunk.sum(), 1.0)
    assert int(np.argmax(raw)) == 3
    assert int(np.argmax(shrunk)) == 3


def test_walk_forward_purges_overlapping_labels() -> None:
    rng = np.random.default_rng(7)
    n_days = 400
    base = date(2015, 1, 1)
    dates = [base + timedelta(days=i) for i in range(n_days)]

    def make_panel(corrupt_future: bool) -> list[dict]:
        panel = []
        for m_idx in range(18):
            t = 10 + m_idx * 20
            X = rng.uniform(-0.5, 0.5, size=(30, 31))
            y = rng.uniform(-0.5, 0.5, size=30)
            label_end = t + 60  # 3 months forward
            if corrupt_future and label_end > 290:
                y = np.full(30, 100.0)
            panel.append({
                "t": t, "exec": t + 1, "cols": list(range(30)),
                "dvols": np.full(30, 1e8), "X": X, "y": y, "label_end_idx": label_end,
            })
        return panel

    p1 = make_panel(False)
    p2 = make_panel(True)
    # Use same X/y before corruption by fixing seed per call
    for a, b in zip(p1, p2):
        b["X"] = a["X"].copy()
        if b["label_end_idx"] <= 290:
            b["y"] = a["y"].copy()

    params = ConstrainedPillarMlParams(min_train_months=3)
    s1, _, _, l1 = walk_forward_pillar_ml(p1, dates, eval_start_t=290, params=params)
    s2, _, _, l2 = walk_forward_pillar_ml(p2, dates, eval_start_t=290, params=params)
    assert np.allclose(s1[290], s2[290])
    assert l1[0]["weights"] == l2[0]["weights"]
