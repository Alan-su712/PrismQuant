from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.strategy.pit_megacap_trend import (
    MegaCapParams,
    power_dvol_weights,
    rank_megacap_candidates,
    select_megacap_weights,
)


def test_megacap_zero_lookahead_and_pool_truncation():
    rng = np.random.default_rng(7)
    t, n = 320, 20
    adj = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.012, size=(t, n)), axis=0)
    dv = np.tile((np.arange(1, n + 1) * 1e8)[None, :], (t, 1))
    mem = np.ones(n, dtype=bool)
    p = MegaCapParams(pool_top=8, top_k=4, keep_rank=6, weight_cap=0.40)

    r1, pool1 = rank_megacap_candidates(adj, dv, mem, 0, 270, p)
    assert len(pool1) == 8
    assert {c for c, _ in pool1} == set(range(n - 8, n))  # 只保留成交额最大的前 8 只

    adj2 = adj.copy()
    adj2[271:] *= 9.0
    r2, pool2 = rank_megacap_candidates(adj2, dv, mem, 0, 270, p)
    assert r1 == r2 and pool1 == pool2

    w = select_megacap_weights(r1, [], p)
    assert len(w) == 4 and abs(sum(w.values()) - 1.0) < 1e-9 and all(v <= 0.40 + 1e-9 for v in w.values())
    w_cap = power_dvol_weights([1e12, 1e8, 1e8], power=0.75, cap=0.50)
    assert abs(w_cap[0] - 0.50) < 1e-9 and abs(w_cap.sum() - 1.0) < 1e-9


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_megacap_trend_audit.py").read_text(encoding="utf-8")
    assert "load_market_with_qqq" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
