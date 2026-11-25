from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.strategy.pit_residual_momentum import (
    ResidualMomParams,
    rank_residual_candidates,
    select_residual_holdings,
)

FCOLS = {"SPY": 0, "SHY": 1, "IWM": 2, "IWD": 3, "IWF": 4}
P = ResidualMomParams()


def _synth(t=320, seed=7):
    rng = np.random.default_rng(seed)
    n = 9  # 0..4 = factors, 5=pure_beta_high_ret, 6=true_alpha, 7=loser, 8=noise
    rets = np.zeros((t, n))
    rets[:, 0] = rng.normal(0.0005, 0.01, t)  # SPY
    rets[:, 1] = 0.0001  # SHY
    rets[:, 2] = rets[:, 0] + rng.normal(0.0, 0.006, t)  # IWM
    rets[:, 3] = rets[:, 0] + rng.normal(0.0, 0.004, t)  # IWD
    rets[:, 4] = rets[:, 0] + rng.normal(0.0, 0.004, t)  # IWF
    # 股票 5：高杠杆纯贝塔，无特质 alpha
    rets[:, 5] = rets[:, 1] + 2.2 * (rets[:, 0] - rets[:, 1]) + rng.normal(0.0, 0.002, t)
    # 股票 6：低贝塔但稳定正向特质 alpha
    rets[:, 6] = rets[:, 1] + 0.5 * (rets[:, 0] - rets[:, 1]) + 0.0018 + rng.normal(0.0, 0.002, t)
    rets[:, 7] = rets[:, 1] + (rets[:, 0] - rets[:, 1]) - 0.0015 + rng.normal(0.0, 0.002, t)
    rets[:, 8] = rets[:, 1] + (rets[:, 0] - rets[:, 1]) + rng.normal(0.0, 0.004, t)
    adj = 100.0 * np.cumprod(1.0 + rets, axis=0)
    dv = np.full((t, n), 1e9)
    return adj, dv


def test_residual_momentum_zero_lookahead():
    adj, dv = _synth()
    mem = np.array([False] * 5 + [True] * 4)
    c1, _ = rank_residual_candidates(adj, dv, mem, 270, FCOLS, P)
    adj2 = adj.copy()
    adj2[271:] *= 9.0
    c2, _ = rank_residual_candidates(adj2, dv, mem, 270, FCOLS, P)
    c3, _ = rank_residual_candidates(adj[:271], dv[:271], mem, 270, FCOLS, P)
    assert c1 == c2 == c3 and len(c1) == 4


def test_alpha_separates_idiosyncratic_winner_from_pure_beta():
    adj, dv = _synth()
    mem = np.array([False] * 5 + [True] * 4)
    cands, _ = rank_residual_candidates(adj, dv, mem, 270, FCOLS, P)
    by_col = {c.col: c for c in cands}
    assert cands[0].col == 6
    assert abs(by_col[5].alpha) < 0.0005  # 纯贝塔股票 alpha 接近 0
    assert by_col[6].alpha > 0.0012 and by_col[7].alpha < -0.0010


def test_eligibility_hysteresis_and_weight_cap():
    adj, dv = _synth()
    dv[:, 6] = 1e6  # 低于 20M 排除
    mem = np.array([False] * 5 + [True] * 4)
    cands, _ = rank_residual_candidates(adj, dv, mem, 270, FCOLS, P)
    assert 6 not in {c.col for c in cands}

    # 缓冲与封顶
    dv_big = np.full((320, 9), 1e8)
    dv_big[:, 6] = 1e12  # 极高成交额，触发 10% 封顶
    cands2, _ = rank_residual_candidates(adj, dv_big, np.array([False] * 5 + [True] * 4), 270, FCOLS, P)
    p2 = ResidualMomParams(top_k=2, keep_rank=3, weight_cap=0.60)
    w = select_residual_holdings(cands2, [8], p2)  # 8 若在前3保留
    assert len(w) == 2 and all(v <= 0.60 + 1e-9 for v in w.values())


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_residual_momentum_audit.py").read_text(encoding="utf-8")
    base = Path("research/archive_audits/pit_momentum_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src and "ensure_parquet_max" in base
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = ResidualMomParams()
    assert (p.lookback, p.skip_days, p.top_k, p.keep_rank, p.weight_cap, p.min_dollar_volume, p.equal_weight) == (
        252, 21, 25, 40, 0.10, 20_000_000.0, False
    )
