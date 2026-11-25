from __future__ import annotations

from pathlib import Path

import numpy as np

from quant_system.backtest.pit_momentum_audit import Market, build_returns
from quant_system.strategy.pit_ml_features import build_ml_panel
from quant_system.strategy.pit_ml_models import fit_hgbdt, walk_forward_predict
from tests.quant_system.test_pit_ml_ridge import _synth_market


def test_hgbdt_annual_walk_forward_zero_lookahead():
    mkt, hl = _synth_market(t_days=900)
    ret = build_returns(mkt, 0.0)
    panel1 = build_ml_panel(mkt, ret, hl, horizon_months=1)
    sc1, _ = walk_forward_predict(
        mkt, panel1, lambda X, y: fit_hgbdt(X, y, seed=20261202), lambda m, X: m.predict(X), "annual"
    )
    target_t = sorted(sc1)[2]
    adj2 = mkt.adj.copy()
    adj2[target_t + 1 :] *= 5.0
    mkt2 = Market(
        dates=mkt.dates, tickers=mkt.tickers, adj=adj2, dollar_volume=mkt.dollar_volume,
        member_spans=mkt.member_spans, spy_col=0, shy_col=1, s0=mkt.s0, end_idx=target_t,
    )
    ret2 = build_returns(mkt2, 0.0)
    panel2 = build_ml_panel(mkt2, ret2, hl, horizon_months=1)
    sc2, _ = walk_forward_predict(
        mkt2, panel2, lambda X, y: fit_hgbdt(X, y, seed=20261202), lambda m, X: m.predict(X), "annual"
    )
    assert np.allclose(sc1[target_t], sc2[target_t])


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_ml_gbdt_audit.py").read_text(encoding="utf-8")
    assert "load_ml_market" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
