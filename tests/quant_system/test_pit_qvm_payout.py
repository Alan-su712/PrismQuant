from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.strategy.pit_qvm_payout import (
    PILLAR_GROWTH,
    PILLAR_MOM,
    PILLAR_PAYOUT,
    PILLAR_QUALITY,
    PILLAR_VALUE,
    QvmPayoutParams,
    compute_5_pillar_matrix,
    score_qvm_payout,
)


def test_qvm_payout_pillar_scoring():
    X = np.zeros((2, 31))
    for i in PILLAR_QUALITY + PILLAR_VALUE + PILLAR_PAYOUT + PILLAR_MOM + PILLAR_GROWTH:
        X[0, i] = 0.5
        X[1, i] = -0.5
    P = compute_5_pillar_matrix(X)
    assert P.shape == (2, 5) and np.allclose(P[0], 0.5) and np.allclose(P[1], -0.5)
    assert np.allclose(score_qvm_payout(X, include_growth=False), [0.5, -0.5])
    assert np.allclose(score_qvm_payout(X, include_growth=True), [0.5, -0.5])


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_qvm_payout_audit.py").read_text(encoding="utf-8")
    assert "load_qvm_market" in src and "build_qvm_31_panel" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    p = QvmPayoutParams()
    assert (p.top_k, p.keep_rank, p.dvol_power, p.weight_cap) == (20, 35, 0.75, 0.10)
