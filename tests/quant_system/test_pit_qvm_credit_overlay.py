"""H27 PIT 三柱高质量成长动量 + HYG/IEF 宏观信用利差风控单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.backtest.pit_qvm_credit_overlay_audit import (
    QGM_GROWTH,
    QGM_MOM,
    QGM_QUALITY,
    is_credit_stress,
    pick_defensive_etf,
    score_3pillar_qgm,
)


def test_score_3pillar_qgm_excludes_value_and_ranks_correctly() -> None:
    X = np.zeros((3, 31), dtype=float)
    # Row 0 weak on QGM, strong on everything else (value/payout)
    X[0, :] = 0.5
    for idx in QGM_QUALITY + QGM_GROWTH + QGM_MOM:
        X[0, idx] = -0.4
    # Row 1 neutral
    X[1, :] = 0.0
    # Row 2 strong on QGM, weak on value/payout
    X[2, :] = -0.5
    for idx in QGM_QUALITY + QGM_GROWTH + QGM_MOM:
        X[2, idx] = 0.4
    sc = score_3pillar_qgm(X)
    assert sc[2] > sc[1] > sc[0]


def test_credit_stress_dual_trigger_and_defensive_picker() -> None:
    # 220 days x 4 cols: HYG=0, IEF=1, GLD=2, SPY=3, SHY=4
    adj = np.ones((220, 5), dtype=float) * 100.0
    etf_cols = {"HYG": 0, "IEF": 1, "GLD": 2, "SPY": 3, "SHY": 4}
    t = 210
    # Case 1: HYG/IEF drops, SPY below 200d SMA -> stress = True
    adj[t, 0] = 90.0   # HYG down
    adj[t, 1] = 105.0  # IEF up
    adj[t, 2] = 112.0  # GLD strongest 6m return
    adj[t, 3] = 95.0   # SPY below 200d mean (~100)
    adj[t, 4] = 101.0  # SHY flat
    assert is_credit_stress(adj, etf_cols, t) is True
    assert pick_defensive_etf(adj, etf_cols, t) == 2  # GLD

    # Case 2: HYG/IEF drops, but SPY above 200d SMA -> stress = False
    adj[t, 3] = 110.0
    assert is_credit_stress(adj, etf_cols, t) is False
