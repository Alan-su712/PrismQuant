from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from quant_system.strategy.pit_ml_fund_features import (
    ALL_26_FEATURES,
    FUND_FEATURE_NAMES,
    collect_weighted_purged_training,
    extract_6_pit_fundamentals,
)


def _q(end: date, filed: date, val: float, days: int = 90) -> dict:
    return {"start": end - timedelta(days=days), "end": end, "filed": filed, "value": val, "days": days, "form": "10-Q"}


def _ann(end: date, filed: date, val: float) -> dict:
    return {"start": end - timedelta(days=364), "end": end, "filed": filed, "value": val, "days": 364, "form": "10-K"}


def test_extract_6_fundamentals_zero_lookahead():
    ser = {
        "operating_cash_flow": [_ann(date(2019, 12, 31), date(2020, 2, 20), 200.0)],
        "capex": [_ann(date(2019, 12, 31), date(2020, 2, 20), 50.0)],
        "net_income": [
            _ann(date(2019, 12, 31), date(2020, 2, 20), 120.0),
            _q(date(2019, 3, 31), date(2019, 5, 1), 30.0),
            _q(date(2020, 3, 31), date(2020, 5, 1), 50.0),
            _q(date(2020, 3, 31), date(2020, 7, 15), 999.0),  # 未来重述不可见
        ],
        "operating_income": [_ann(date(2019, 12, 31), date(2020, 2, 20), 150.0)],
        "revenue": [
            _ann(date(2018, 12, 31), date(2019, 2, 20), 800.0),
            _ann(date(2019, 12, 31), date(2020, 2, 20), 1000.0),
        ],
        "assets": [
            {"start": None, "end": date(2019, 12, 31), "filed": date(2020, 2, 20), "value": 1000.0, "days": 0, "form": "10-K"},
            {"start": None, "end": date(2020, 6, 30), "filed": date(2020, 8, 1), "value": 9000.0, "days": 0, "form": "10-Q"},
        ],
    }
    v = extract_6_pit_fundamentals(ser, date(2020, 6, 30))
    assert len(v) == len(FUND_FEATURE_NAMES) == 6
    assert abs(v[0] - 0.20) < 1e-9  # cfo/assets
    assert abs(v[1] - 0.14) < 1e-9  # roa = (120 + 50 - 30) / 1000
    assert abs(v[2] - 0.15) < 1e-9  # op_margin
    assert abs(v[3] - 0.25) < 1e-9  # rev_growth
    assert abs(v[4] - 0.02) < 1e-9  # sue_q = (50-30)/1000
    assert abs(v[5] - 0.15) < 1e-9  # fcf/assets = (200-50)/1000


def test_weighted_purged_training_decay_and_strict_boundary():
    assert len(ALL_26_FEATURES) == 26
    panel = [
        {"t": 100, "cols": np.array([0, 1]), "X": np.ones((2, 26)), "y": np.array([0.1, -0.1]), "label_end_idx": 163},
        {"t": 200, "cols": np.array([0, 1]), "X": np.ones((2, 26)), "y": np.array([0.2, -0.2]), "label_end_idx": 263},
        {"t": 300, "cols": np.array([0, 1]), "X": np.ones((2, 26)), "y": np.array([0.3, -0.3]), "label_end_idx": 363},
    ]
    X, y, w = collect_weighted_purged_training(panel, decision_t=300, half_life_months=36.0)
    assert X.shape == (4, 26) and len(y) == 4  # t=300 (label_end=363 > 300) 被严格剔除
    assert w[2] > w[0] > 0  # 越新的样本权重越高
