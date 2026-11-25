from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.backtest.pit_momentum_audit import Market, build_returns
from quant_system.strategy.pit_ml_features import build_ml_panel, collect_purged_training
from quant_system.strategy.pit_ml_models import fit_ensemble_3, predict_ensemble_3, walk_forward_predict
from tests.quant_system.test_pit_ml_ridge import _synth_market


def test_ensemble_3m_purge_and_zero_lookahead():
    mkt, hl = _synth_market(t_days=900)
    ret = build_returns(mkt, 0.0)
    panel1 = build_ml_panel(mkt, ret, hl, horizon_months=3)
    sc1, _ = walk_forward_predict(
        mkt, panel1,
        lambda X, y: fit_ensemble_3(X, y, alpha=1000.0, seed=20261203),
        predict_ensemble_3,
        "annual",
    )
    target_t = sorted(sc1)[2]
    # 确保 3 月清洗窗里没有任何样本的 label_end_idx > target_t
    _, ytr = collect_purged_training(panel1, target_t)
    assert len(ytr) > 0
    assert all(m["label_end_idx"] <= target_t for m in panel1 if m["label_end_idx"] is not None and m["t"] < target_t - 70)

    adj2 = mkt.adj.copy()
    adj2[target_t + 1 :] *= 4.0
    mkt2 = Market(
        dates=mkt.dates, tickers=mkt.tickers, adj=adj2, dollar_volume=mkt.dollar_volume,
        member_spans=mkt.member_spans, spy_col=0, shy_col=1, s0=mkt.s0, end_idx=target_t,
    )
    ret2 = build_returns(mkt2, 0.0)
    panel2 = build_ml_panel(mkt2, ret2, hl, horizon_months=3)
    sc2, _ = walk_forward_predict(
        mkt2, panel2,
        lambda X, y: fit_ensemble_3(X, y, alpha=1000.0, seed=20261203),
        predict_ensemble_3,
        "annual",
    )
    assert np.allclose(sc1[target_t], sc2[target_t])


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_ml_ensemble_3m_audit.py").read_text(encoding="utf-8")
    assert "load_ml_market" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
