from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import Market
from quant_system.backtest.pit_short_term_reversal_audit import member_matrix, run_reversal
from quant_system.strategy.pit_short_term_reversal import (
    ReversalParams,
    compute_indicators,
    rank_reversal_entries,
    should_exit_position,
    wilder_rsi_matrix,
)

P = ReversalParams()


def _market(t=700, n=25, seed=3):
    rng = np.random.default_rng(seed)
    adj = 100.0 * np.cumprod(1.0 + rng.normal(0.0004, 0.015, size=(t, n)), axis=0)
    dv = np.full((t, n), 1e9)
    dates = pd.bdate_range("2015-01-01", periods=t)
    spans = [(c, dates[0], pd.Timestamp("2100-01-01")) for c in range(n)]
    mkt = Market(
        dates=dates, tickers=[f"T{i}" for i in range(n)], adj=adj, dollar_volume=dv, member_spans=spans,
        spy_col=0, shy_col=1, s0=260, end_idx=t - 1,
    )
    return mkt, adj, dv


def test_rsi_monotone_and_causal():
    up = np.cumsum(np.ones((30, 1)), axis=0) + 100
    assert wilder_rsi_matrix(up, 2)[-1, 0] == 100.0
    down = 200 - np.cumsum(np.ones((30, 1)), axis=0)
    assert wilder_rsi_matrix(down, 2)[-1, 0] == 0.0
    rng = np.random.default_rng(1)
    adj = 100 * np.cumprod(1 + rng.normal(0, 0.02, (120, 4)), axis=0)
    full = wilder_rsi_matrix(adj, 2)
    for t in (10, 60, 119):
        part = wilder_rsi_matrix(adj[: t + 1], 2)
        assert np.allclose(full[: t + 1], part, equal_nan=True)


def test_rsi_resets_on_missing_price():
    rng = np.random.default_rng(2)
    adj = 100 * np.cumprod(1 + rng.normal(0, 0.02, (40, 1)), axis=0)
    adj[20, 0] = np.nan
    r = wilder_rsi_matrix(adj, 2)
    assert np.isnan(r[20, 0]) and np.isnan(r[21, 0]) and np.isnan(r[22, 0]) and np.isfinite(r[23, 0])


def test_indicators_have_zero_lookahead():
    _, adj, dv = _market()
    full = compute_indicators(adj, dv, P)
    t = 400
    part = compute_indicators(adj[: t + 1], dv[: t + 1], P)
    for k in full:
        a, b = full[k][: t + 1], part[k]
        assert np.array_equal(a, b, equal_nan=True) if a.dtype == bool else np.allclose(a, b, equal_nan=True), k
    adj2 = adj.copy()
    adj2[t + 1 :] *= 7.0
    other = compute_indicators(adj2, dv, P)
    for k in full:
        a, b = full[k][: t + 1], other[k][: t + 1]
        assert np.array_equal(a, b, equal_nan=True) if a.dtype == bool else np.allclose(a, b, equal_nan=True), k


def _crafted():
    t = 260
    adj = np.tile((100.0 + 0.2 * np.arange(t))[:, None], (1, 4))
    adj[-3:, 0] = adj[-4, 0] * np.array([0.97, 0.94, 0.90])  # 上升趋势里连跌：RSI(2) 很低
    adj[-3:, 1] = adj[-4, 1] * np.array([0.97, 0.94, 0.91])
    adj[:, 2] = 200.0 - 0.3 * np.arange(t)  # 长期下跌，在 SMA200 之下
    adj[-3:, 2] = adj[-4, 2] * np.array([0.97, 0.94, 0.90])
    adj[:, 3] += 0.0
    dv = np.full((t, 4), 1e9)
    dv[:, 1] = 1e9
    return adj, dv


def test_entry_rules_and_ranking():
    adj, dv = _crafted()
    ind = compute_indicators(adj, dv, P)
    member = np.ones(4, dtype=bool)
    t = adj.shape[0] - 1
    ranked, elig = rank_reversal_entries(adj, ind, member, t, set(), P)
    assert 2 not in ranked and 2 not in elig.tolist()  # 低于 SMA200 被排除
    assert 3 not in ranked  # 没有超跌
    assert ranked[0] == 0 and 1 in ranked or ranked == [0]  # 0 的 RSI 不高于 1
    # 已持有的不再入场
    again, _ = rank_reversal_entries(adj, ind, member, t, {0}, P)
    assert 0 not in again
    # 流动性不足被排除
    dv2 = dv.copy()
    dv2[:, 0] = 1e6
    ind2 = compute_indicators(adj, dv2, P)
    r2, _ = rank_reversal_entries(adj, ind2, member, t, set(), P)
    assert 0 not in r2
    # 非成分股被排除
    r3, _ = rank_reversal_entries(adj, ind, np.array([False, True, True, True]), t, set(), P)
    assert 0 not in r3


def test_exit_rules():
    px = np.array([10, 10, 10, 10, 8, 7, 7.5, 9.5, 12.0, 12.0, 12.0, 12.0])
    assert should_exit_position(px, 8, 5, P)  # 12 > SMA5
    assert not should_exit_position(np.array([10, 10, 10, 10, 9, 8, 7.5, 7, 6.9]), 8, 5, P)
    # 满 10 个交易日强制出场（entry=0, t=9）
    flat = np.array([5.0, 4.9, 4.8, 4.7, 4.6, 4.5, 4.4, 4.3, 4.2, 4.1, 4.0])
    assert not should_exit_position(flat, 8, 0, P)
    assert should_exit_position(flat, 9, 0, P)


def test_exit_matrix_matches_function():
    _, adj, dv = _market()
    ind = compute_indicators(adj, dv, P)
    for t in (50, 300, 500):
        for c in (0, 7, 20):
            f = should_exit_position(adj[:, c], t, t, P)  # 持有 0 天，只看 SMA5
            assert f == bool(ind["above_exit"][t, c])


def test_engine_basics_and_costs():
    mkt, adj, dv = _market()
    ind = compute_indicators(adj, dv, P)
    mem = member_matrix(mkt)
    ret = pd.DataFrame(adj).pct_change().fillna(0.0).to_numpy()
    r0 = run_reversal(mkt, ret, ind, mem, P, 0.0)
    r20 = run_reversal(mkt, ret, ind, mem, P, 20.0)
    assert r0["n_trades"] > 20 and 0 < r0["avg_invested"] <= 1.0
    assert r0["nav"][-1] > r20["nav"][-1] > 0
    assert np.all(np.isfinite(r0["nav"]))
    assert max(len(v) for v in [list(r0["schedule"].values())]) > 0
    assert all(v <= P.max_positions for v in r0["schedule"].values())


def test_engine_has_zero_lookahead():
    mkt, adj, dv = _market()
    ind = compute_indicators(adj, dv, P)
    mem = member_matrix(mkt)
    ret = pd.DataFrame(adj).pct_change().fillna(0.0).to_numpy()
    full = run_reversal(mkt, ret, ind, mem, P, 5.0)
    cut = 500
    adj2 = adj.copy()
    adj2[cut + 1 :] = adj2[cut + 1 :] * np.random.default_rng(9).uniform(0.3, 3.0, adj2[cut + 1 :].shape)
    ind2 = compute_indicators(adj2, dv, P)
    ret2 = pd.DataFrame(adj2).pct_change().fillna(0.0).to_numpy()
    mkt2 = replace(mkt, adj=adj2, end_idx=cut)
    part = run_reversal(mkt2, ret2, ind2, mem, P, 5.0)
    n = cut - mkt.s0 + 1
    assert np.allclose(full["nav"][:n], part["nav"][:n])


def test_random_mode_respects_schedule_and_slots():
    mkt, adj, dv = _market()
    ind = compute_indicators(adj, dv, P)
    mem = member_matrix(mkt)
    ret = pd.DataFrame(adj).pct_change().fillna(0.0).to_numpy()
    real = run_reversal(mkt, ret, ind, mem, P, 5.0)
    from quant_system.strategy.pit_short_term_reversal import uptrend_eligible_cols

    elig = {t: uptrend_eligible_cols(adj, ind, mem[t], t, P) for t in range(mkt.s0, mkt.end_idx + 1)}
    sim = run_reversal(mkt, ret, ind, mem, P, 5.0, rng=np.random.default_rng(1), schedule=real["schedule"], elig_by_t=elig)
    assert all(v <= P.max_positions for v in sim["schedule"].values())
    assert sim["n_trades"] > 0


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/pit_short_term_reversal_audit.py").read_text(encoding="utf-8")
    base = Path("research/archive_audits/pit_momentum_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in base and "load_market_with_qqq" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = ReversalParams()
    assert (p.max_positions, p.rsi_period, p.rsi_entry, p.sma_trend, p.sma_exit, p.max_hold_days) == (10, 2, 10.0, 200, 5, 10)
    assert (p.min_dollar_volume, p.dollar_volume_window, p.idle_in_spy, p.slot_pct) == (20e6, 20, False, 0.10)
