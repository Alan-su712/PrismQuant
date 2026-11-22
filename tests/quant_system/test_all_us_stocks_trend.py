"""H25 全美股风险调整趋势评分与通用六项判定单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.backtest.all_us_stocks_trend_audit import (
    evaluate_gates_generic,
    score_all_us_trend,
)


def test_score_all_us_trend_orders_clean_winner_above_lottery_loser() -> None:
    # [res_alpha, high_52w, fip, -ivol, -max_ret]
    X = np.array([
        [-0.20, 0.55, -0.30, -0.05, -0.25],  # weak trend, high lottery vol
        [0.10, 0.85, 0.05, -0.02, -0.06],    # mid
        [0.45, 0.99, 0.35, -0.01, -0.02],    # strong trend, low ivol
    ])
    sc = score_all_us_trend(X)
    assert sc.shape == (3,)
    assert sc[2] > sc[1] > sc[0]


def test_evaluate_gates_generic_pass_and_fail() -> None:
    res = {
        "main": {"ann": 0.18, "sharpe": 1.05},
        "spy": {"ann": 0.13, "sharpe": 0.85},
        "equal_weight": {"ann": 0.14, "sharpe": 0.80},
        "lag2": {"ann": 0.175, "sharpe": 1.02},
        "main_sub": {
            "sub_2018_2020": {"ann": 0.16, "sharpe": 0.90},
            "sub_2021_2024": {"ann": 0.19, "sharpe": 1.10},
        },
        "spy_sub": {
            "sub_2018_2020": {"ann": 0.14, "sharpe": 0.78},
            "sub_2021_2024": {"ann": 0.13, "sharpe": 0.82},
        },
        "permutation": {"p_value": 0.012, "random_sharpe_mean": 0.75, "random_sharpe_p95": 0.95},
        "cost_main": {"20": {"ann": 0.165}},
        "cost_spy": {"20": {"ann": 0.129}},
    }
    g = evaluate_gates_generic(res, (("sub_2018_2020", "2018–2020"), ("sub_2021_2024", "2021–2024")))
    assert g["all_pass"] is True

    res["permutation"]["p_value"] = 0.08
    g2 = evaluate_gates_generic(res, (("sub_2018_2020", "2018–2020"), ("sub_2021_2024", "2021–2024")))
    assert g2["e"]["pass"] is False
    assert g2["all_pass"] is False
