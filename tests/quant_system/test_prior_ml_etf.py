from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.data.bars import Bar
from quant_system.strategy.ml_etf_allocator import build_etf_panel
from quant_system.strategy.prior_ml_etf import (
    PRIOR_ETF_UNIVERSE,
    PriorMlEtfParams,
    blend_prior_ml_scores,
    compute_prior_ml_etf_weights_from_bars,
    fit_residual_ridge,
)


def _bars(sym, n, drift, end_day):
    out, px = [], 100.0
    rng = np.random.default_rng(abs(hash(sym)) % 1000)
    for i in range(n):
        d = end_day - timedelta(days=n - i)
        px *= 1.0 + drift + rng.normal(0, 0.004)
        ts = datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc)
        out.append(Bar(sym, ts, px, px, px, px, 1.0))
    return out


def test_prior_ml_zero_lookahead_and_online():
    rng = np.random.default_rng(19)
    t, n = 560, len(PRIOR_ETF_UNIVERSE)
    adj = 100.0 * np.cumprod(1.0 + rng.normal(0.0004, 0.011, size=(t, n)), axis=0)
    ret = np.vstack([np.zeros((1, n)), adj[1:] / adj[:-1] - 1.0])
    rebal = list(range(260, 540, 21))
    p1 = build_etf_panel(adj, ret, PRIOR_ETF_UNIVERSE, rebal)
    cur_t = rebal[-3]
    m1 = fit_residual_ridge(p1, cur_t)
    sc1 = blend_prior_ml_scores(p1[-3]["X"], m1)

    adj2 = adj.copy()
    adj2[cur_t + 1 :] *= 6.0
    ret2 = np.vstack([np.zeros((1, n)), adj2[1:] / adj2[:-1] - 1.0])
    p2 = build_etf_panel(adj2, ret2, PRIOR_ETF_UNIVERSE, rebal)
    m2 = fit_residual_ridge(p2, cur_t)
    sc2 = blend_prior_ml_scores(p2[-3]["X"], m2)
    assert np.allclose(sc1, sc2)

    end = datetime(2026, 1, 15, tzinfo=timezone.utc).date()
    bars = {s: _bars(s, 300, 0.0001 * (i + 1), end) for i, s in enumerate(PRIOR_ETF_UNIVERSE)}
    w, ranked = compute_prior_ml_etf_weights_from_bars(bars, [])
    assert len(w) == 4 and abs(sum(w.values()) - 1.0) < 1e-9 and len(ranked) == len(PRIOR_ETF_UNIVERSE)


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/prior_ml_etf_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    p = PriorMlEtfParams()
    assert len(PRIOR_ETF_UNIVERSE) == 31 and (p.top_k, p.keep_rank, p.ml_weight) == (4, 7, 0.35)
