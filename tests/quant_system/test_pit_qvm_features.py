from __future__ import annotations

from datetime import date, timedelta

import numpy as np

from quant_system.strategy.pit_qvm_features import (
    ALL_31_FEATURES,
    EXTRA_5_FEATURES,
    extract_pit_valuation_payout,
)


def _ann(end: date, filed: date, val: float) -> dict:
    return {"start": end - timedelta(days=364), "end": end, "filed": filed, "value": val, "days": 364, "form": "10-K"}


def test_valuation_buyback_and_asset_growth_zero_lookahead():
    assert len(ALL_31_FEATURES) == 31 and len(EXTRA_5_FEATURES) == 5
    ser = {
        "operating_cash_flow": [_ann(date(2019, 12, 31), date(2020, 2, 20), 200.0)],
        "capex": [_ann(date(2019, 12, 31), date(2020, 2, 20), 40.0)],
        "operating_income": [_ann(date(2019, 12, 31), date(2020, 2, 20), 180.0)],
        "assets": [
            {"start": None, "end": date(2018, 12, 31), "filed": date(2019, 2, 20), "value": 1000.0, "days": 0, "form": "10-K"},
            {"start": None, "end": date(2019, 12, 31), "filed": date(2020, 2, 20), "value": 1100.0, "days": 0, "form": "10-K"},
            {"start": None, "end": date(2020, 12, 31), "filed": date(2021, 2, 20), "value": 9999.0, "days": 0, "form": "10-K"},
        ],
    }
    # 模拟 1 年回购 5%（100M -> 95M 股，且包含一次 2:1 拆股在 2019-06-01，所以 2019-12-31 原始股数 190M）
    srows = [
        {"end": date(2018, 12, 31), "filed": date(2019, 2, 20), "value": 100e6, "extras": ()},
        {"end": date(2019, 12, 31), "filed": date(2020, 2, 20), "value": 190e6, "extras": ()},
        {"end": date(2020, 12, 31), "filed": date(2021, 2, 20), "value": 500e6, "extras": ()},
    ]
    suffix = {"TEST": ([date(2019, 6, 1)], [2.0, 1.0])}
    # close_t=10.0 -> mcap = 10 * 190M * 1.0 = 1.9B; adj_now = 190M, adj_prev = 100M * 2 = 200M -> buyback = +5%
    fcf_y, ebit_y, bb_y, low_ag = extract_pit_valuation_payout(
        ser, srows, date(2020, 6, 30), 10.0, "TEST", suffix
    )
    assert abs(fcf_y - 160.0 / 1.9e9) < 1e-12
    assert abs(ebit_y - 180.0 / 1.9e9) < 1e-12
    assert abs(bb_y - 0.05) < 1e-9
    assert abs(low_ag - (-0.10)) < 1e-9  # 资产增长 +10%，低资产增长因子为 -0.10
