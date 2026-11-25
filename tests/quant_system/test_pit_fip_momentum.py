from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.strategy.pit_fip_momentum import FIPParams, rank_fip_candidates, select_fip_holdings


def _market(rows=300, cols=40, seed=3):
    rng = np.random.default_rng(seed)
    adj = 100.0 * np.cumprod(1.0 + rng.normal(0.0008, 0.01, (rows, cols)), axis=0)
    dv = np.full((rows, cols), 5e7)
    member = np.ones(cols, dtype=bool)
    return adj, dv, member


def test_no_lookahead_invariance():
    adj, dv, member = _market()
    t = 280
    base_c, base_e = rank_fip_candidates(adj, dv, member, t)
    base_h = select_fip_holdings(base_c, [base_c[0].col])
    adj2, dv2 = adj.copy(), dv.copy()
    adj2[t + 1:] = np.random.default_rng(7).uniform(1e-3, 1e6, adj2[t + 1:].shape)
    dv2[t + 1:] = 0.0
    c2, e2 = rank_fip_candidates(adj2, dv2, member, t)
    assert (c2, e2) == (base_c, base_e)
    assert select_fip_holdings(c2, [base_c[0].col]) == base_h


def test_steady_winner_beats_jump_winner():
    rows = 300
    t = 280
    adj = np.full((rows, 30), 100.0)
    rng = np.random.default_rng(1)
    for c in range(2, 30):  # 噪声填充：动量接近 0 甚至为负，不进第一层
        adj[:, c] = 100.0 * np.cumprod(1.0 + rng.normal(-0.0005, 0.01, rows))
    # 股票 0：每天稳定上涨；股票 1：长期不动，只在一天暴涨；二者 12-1 总收益相同（+40%）
    steady_step = 1.4 ** (1.0 / 231)
    adj[:, 0] = 100.0
    adj[:, 1] = 100.0
    start = t - 252
    end = t - 21
    for k in range(start + 1, rows):
        adj[k, 0] = adj[k - 1, 0] * (steady_step if k <= end else 1.0)
    jump_day = start + 100
    for k in range(start + 1, rows):
        adj[k, 1] = adj[k - 1, 1] * (1.4 if k == jump_day else 1.0)
    adj[:start + 1, 0] = 100.0
    adj[:start + 1, 1] = 100.0
    dv = np.full((rows, 30), 5e7)
    cands, _ = rank_fip_candidates(adj, dv, np.ones(30, dtype=bool), t, FIPParams(top_k=2, keep_rank=3))
    by_col = {c.col: c for c in cands}
    assert 0 in by_col and 1 in by_col
    assert abs(by_col[0].mom - by_col[1].mom) < 1e-6
    assert by_col[0].id_score < by_col[1].id_score
    assert by_col[0].rank < by_col[1].rank


def test_hysteresis_keep_rank():
    adj, dv, member = _market(cols=200)
    cands, _ = rank_fip_candidates(adj, dv, member, 280, FIPParams(top_k=5, keep_rank=8))
    assert len(cands) >= 9
    held = [cands[7].col]  # 第 8 名：保留
    assert cands[7].col in select_fip_holdings(cands, held, FIPParams(top_k=5, keep_rank=8))
    held = [cands[8].col]  # 第 9 名：不保留
    assert cands[8].col not in select_fip_holdings(cands, held, FIPParams(top_k=5, keep_rank=8))
    assert len(select_fip_holdings(cands, held, FIPParams(top_k=5, keep_rank=8))) == 5


def test_raw_momentum_mode_orders_by_mom():
    adj, dv, member = _market()
    cands, _ = rank_fip_candidates(adj, dv, member, 280, FIPParams(use_fip=False))
    moms = [c.mom for c in cands]
    assert moms == sorted(moms, reverse=True)


def test_params_are_registered_values():
    p = FIPParams()
    assert (p.top_k, p.keep_rank, p.mom_lookback, p.mom_skip, p.quintile_frac) == (15, 25, 252, 21, 0.20)


def test_audit_never_touches_holdout_and_uses_guard():
    src = Path("research/archive_audits/pit_fip_momentum_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
