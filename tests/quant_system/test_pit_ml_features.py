from __future__ import annotations

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import Market, build_returns
from quant_system.strategy.pit_ml_features import (
    FEATURE_NAMES,
    build_ml_panel,
    collect_purged_training,
    select_ml_weights,
)


def _synth_market(t_days=800, n=12, seed=42):
    rng = np.random.default_rng(seed)
    rets = rng.normal(0.0004, 0.015, size=(t_days, n))
    adj = 100.0 * np.cumprod(1.0 + rets, axis=0)
    dv = np.full((t_days, n), 1e9)
    hl = np.abs(rng.normal(0.015, 0.005, size=(t_days, n)))
    dates = pd.bdate_range("2015-01-01", periods=t_days)
    spans = [(c, dates[0], pd.Timestamp("2100-01-01")) for c in range(n)]
    mkt = Market(
        dates=dates, tickers=[f"T{i}" for i in range(n)], adj=adj, dollar_volume=dv, member_spans=spans,
        spy_col=0, shy_col=1, s0=300, end_idx=t_days - 1,
    )
    return mkt, hl


def test_ml_panel_and_purged_training_have_zero_lookahead():
    mkt, hl = _synth_market()
    ret = build_returns(mkt, 0.0)
    panel_full = build_ml_panel(mkt, ret, hl, horizon_months=1)

    # 选一个中后段月末，把其之后所有日期的价格、成交额、振幅彻底篡改
    cut_m = panel_full[12]
    cut_t = cut_m["t"]

    adj2 = mkt.adj.copy()
    dv2 = mkt.dollar_volume.copy()
    hl2 = hl.copy()
    adj2[cut_t + 1 :] *= 7.0
    dv2[cut_t + 1 :] *= 0.01
    hl2[cut_t + 1 :] = 0.25
    mkt2 = Market(
        dates=mkt.dates, tickers=mkt.tickers, adj=adj2, dollar_volume=dv2,
        member_spans=mkt.member_spans, spy_col=mkt.spy_col, shy_col=mkt.shy_col,
        s0=mkt.s0, end_idx=mkt.end_idx,
    )
    ret2 = build_returns(mkt2, 0.0)
    panel_mut = build_ml_panel(mkt2, ret2, hl2, horizon_months=1)

    m1 = [m for m in panel_full if m["t"] == cut_t][0]
    m2 = [m for m in panel_mut if m["t"] == cut_t][0]
    assert m1["X"].shape[1] == len(FEATURE_NAMES) == 20
    assert np.array_equal(m1["cols"], m2["cols"])
    assert np.allclose(m1["X"], m2["X"])

    # 严格清洗后的训练集也必须 100% 比特一致，不受 cut_t 之后行情任何影响
    Xtr1, ytr1 = collect_purged_training(panel_full, cut_t)
    Xtr2, ytr2 = collect_purged_training(panel_mut, cut_t)
    assert Xtr1.shape[0] > 0
    assert np.allclose(Xtr1, Xtr2) and np.allclose(ytr1, ytr2)


def test_label_purge_strict_boundary_for_1m_and_3m():
    mkt, hl = _synth_market(t_days=900)
    ret = build_returns(mkt, 0.0)
    for horizon in (1, 3):
        panel = build_ml_panel(mkt, ret, hl, horizon_months=horizon)
        cur_t = panel[15]["t"]
        used = [
            m for m in panel
            if m["y"] is not None and m["label_end_idx"] is not None and m["label_end_idx"] <= cur_t
        ]
        excluded = [m for m in panel[:15] if m not in used]
        assert len(used) >= 1
        assert len(excluded) >= horizon  # 最近 horizon 个月的标签必然横跨 > cur_t，必须被清洗剔除
        assert all(m["label_end_idx"] <= cur_t for m in used)


def test_select_ml_weights_respects_cap_and_hysteresis():
    cols = np.array([10, 11, 12, 13, 14])
    dvols = np.array([1e12, 1e8, 1e8, 1e8, 1e8])
    scores = np.array([0.9, 0.8, 0.7, 0.6, 0.1])
    w = select_ml_weights(cols, dvols, scores, current_cols=[13], top_k=3, keep_rank=4, weight_cap=0.50)
    assert set(w) == {13, 10, 11}
    assert abs(sum(w.values()) - 1.0) < 1e-9 and abs(w[10] - 0.50) < 1e-9
