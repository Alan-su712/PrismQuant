from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.strategy.pit_four_pillar import (
    GROWTH_IDX,
    MOMENTUM_IDX,
    QUALITY_IDX,
    SAFETY_NEG_IDX,
    FourPillarParams,
    score_four_pillars,
)


def test_four_pillar_signs_and_ordering():
    X = np.zeros((2, 26))
    for i in QUALITY_IDX + GROWTH_IDX + MOMENTUM_IDX:
        X[0, i] = 0.5
        X[1, i] = -0.5
    for i in SAFETY_NEG_IDX:
        X[0, i] = -0.5  # 低贝塔/低波动/低MAX
        X[1, i] = 0.5
    s4 = score_four_pillars(X, include_safety=True)
    assert abs(s4[0] - 0.5) < 1e-12 and abs(s4[1] - (-0.5)) < 1e-12
    s3 = score_four_pillars(X, include_safety=False)
    assert abs(s3[0] - 0.5) < 1e-12


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_four_pillar_audit.py").read_text(encoding="utf-8")
    assert "load_ml_market" in src and "build_combined_ml_panel" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    p = FourPillarParams()
    assert (p.top_k, p.keep_rank, p.dvol_power, p.weight_cap) == (20, 35, 0.75, 0.10)
