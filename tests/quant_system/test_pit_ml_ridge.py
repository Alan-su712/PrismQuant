from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import Market, build_returns
from quant_system.strategy.pit_ml_features import build_ml_panel
from quant_system.strategy.pit_ml_models import MlPortfolioParams, fit_ridge, walk_forward_predict


def _synth_market(t_days=900, n=12, seed=11):
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0004, 0.015, size=(t_days, n))
    adj = 100.0 * np.cumprod(1.0 + rets, axis=0)
    dv = np.full((t_days, n), 1e9)
    hl = np.abs(rng.normal(0.015, 0.005, size=(t_days, n)))
    dates = pd.bdate_range("2015-01-01", periods=t_days)
    spans = [(c, dates[0], pd.Timestamp("2100-01-01")) for c in range(n)]
    mkt = Market(
        dates=dates, tickers=[f"T{i}" for i in range(n)], adj=adj, dollar_volume=dv, member_spans=spans,
        spy_col=0, shy_col=1, s0=450, end_idx=t_days - 1,
    )
    return mkt, hl


def test_ridge_walk_forward_zero_lookahead():
    mkt, hl = _synth_market()
    ret = build_returns(mkt, 0.0)
    panel1 = build_ml_panel(mkt, ret, hl, horizon_months=1)
    sc1, _ = walk_forward_predict(mkt, panel1, lambda X, y: fit_ridge(X, y, 1000.0), lambda m, X: m.predict(X), "monthly")
    target_t = sorted(sc1)[2]

    adj2 = mkt.adj.copy()
    adj2[target_t + 1 :] *= 6.0
    mkt2 = Market(
        dates=mkt.dates, tickers=mkt.tickers, adj=adj2, dollar_volume=mkt.dollar_volume,
        member_spans=mkt.member_spans, spy_col=0, shy_col=1, s0=mkt.s0, end_idx=target_t,
    )
    ret2 = build_returns(mkt2, 0.0)
    panel2 = build_ml_panel(mkt2, ret2, hl, horizon_months=1)
    sc2, _ = walk_forward_predict(mkt2, panel2, lambda X, y: fit_ridge(X, y, 1000.0), lambda m, X: m.predict(X), "monthly")
    assert np.allclose(sc1[target_t], sc2[target_t])


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_ml_ridge_audit.py").read_text(encoding="utf-8")
    feat = Path("research/pit_factors/pit_ml_features.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in feat and "load_ml_market" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = MlPortfolioParams()
    assert (p.top_k, p.keep_rank, p.weight_cap, p.min_dollar_volume, p.ridge_alpha, p.rolling_months, p.equal_weight) == (
        25, 40, 0.10, 20_000_000.0, 1000.0, None, False
    )
