"""H31 三柱 QGM + SEC Form 4 零拟合融合单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.backtest.pit_qgm_form4_fusion_audit import fuse_qgm_form4_score
from quant_system.backtest.pit_qvm_credit_overlay_audit import QGM_GROWTH, QGM_MOM, QGM_QUALITY


def test_fuse_qgm_form4_score_combines_all_four_pillars() -> None:
    X = np.zeros((3, 31), dtype=float)
    for idx in QGM_QUALITY + QGM_GROWTH + QGM_MOM:
        X[0, idx] = -0.4
        X[1, idx] = 0.2
        X[2, idx] = 0.2
    f4 = np.array([0.1, 0.2, 0.95])
    sc = fuse_qgm_form4_score(X, f4, weights=(0.30, 0.25, 0.30, 0.15))
    assert sc.shape == (3,)
    # Row 2 equals row 1 on QGM but has much stronger Form 4 buying -> must strictly rank higher
    assert sc[2] > sc[1] > sc[0]
