from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.data.bars import Bar
from quant_system.strategy.baa_canary import (
    BAAParams,
    canary_scores_13612w,
    compute_baa_weights,
    compute_baa_weights_from_bars,
    sma13_rel_momentum,
)

SYMS = ["SPY", "QQQ", "EFA", "EEM", "AGG", "TIP", "TLT", "IEF", "LQD", "SHY"]
ROWS = 320


def _adj(drifts: dict[str, float], seed=4):
    rng = np.random.default_rng(seed)
    cols = []
    for s in SYMS:
        d = drifts.get(s, 0.0003)
        cols.append(100.0 * np.cumprod(1.0 + d + rng.normal(0, 0.001, ROWS)))
    return np.column_stack(cols)


def test_no_lookahead_invariance():
    adj = _adj({"QQQ": 0.002})
    t = 300
    base = compute_baa_weights(adj, SYMS, t)
    mutated = adj.copy()
    mutated[t + 1:] = np.random.default_rng(1).uniform(1e-3, 1e6, mutated[t + 1:].shape)
    assert compute_baa_weights(mutated, SYMS, t) == base
    assert np.array_equal(sma13_rel_momentum(mutated, t), sma13_rel_momentum(adj, t), equal_nan=True)


def test_offensive_picks_best_sma13_offensive_etf():
    adj = _adj({"QQQ": 0.003, "EFA": 0.0005, "EEM": 0.0005})
    w, regime, canary = compute_baa_weights(adj, SYMS, 300)
    assert regime == "offensive" and all(v > 0 for v in canary.values())
    assert w == {"QQQ": 1.0}


def test_negative_canary_triggers_defensive_top3_with_cash_redirect():
    # AGG 为负 → 防御；TLT、IEF 强势，TIP 为负（低于 SHY）→ 该 1/3 转入 SHY
    adj = _adj({"AGG": -0.001, "TLT": 0.002, "IEF": 0.0015, "TIP": -0.001, "LQD": -0.002, "SHY": 0.0001})
    w, regime, canary = compute_baa_weights(adj, SYMS, 300)
    assert regime == "defensive" and canary["AGG"] < 0
    assert abs(sum(w.values()) - 1.0) < 1e-9
    assert set(w) <= {"TLT", "IEF", "SHY"}
    assert w["TLT"] > 0 and w["IEF"] > 0 and w.get("SHY", 0) > 0


def test_cash_defensive_observation_and_insufficient():
    adj = _adj({"AGG": -0.001})
    w, regime, _ = compute_baa_weights(adj, SYMS, 300, BAAParams(cash_defensive=True))
    assert regime == "defensive" and w == {}
    w, regime, _ = compute_baa_weights(adj, SYMS, 100)
    assert regime == "insufficient" and w == {}


def test_13612w_formula():
    adj = _adj({})
    t = 300
    s = canary_scores_13612w(adj, SYMS, t)
    c = SYMS.index("SPY")
    exp = 12 * (adj[t, c] / adj[t - 21, c] - 1) + 4 * (adj[t, c] / adj[t - 63, c] - 1) + 2 * (adj[t, c] / adj[t - 126, c] - 1) + (adj[t, c] / adj[t - 252, c] - 1)
    assert abs(s["SPY"] - exp) < 1e-12


def _bars(sym, n, drift, end_day):
    out, px = [], 100.0
    for i in range(n):
        d = end_day - timedelta(days=n - i)
        px *= 1.0 + drift
        ts = datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc)
        out.append(Bar(sym, ts, px, px, px, px, 1.0))
    return out


def test_online_helper_and_insufficient_bars():
    end = datetime(2026, 1, 15, tzinfo=timezone.utc).date()
    bars = {s: _bars(s, 320, 0.0003, end) for s in SYMS}
    bars["QQQ"] = _bars("QQQ", 320, 0.003, end)
    w, regime, canary = compute_baa_weights_from_bars(bars)
    assert regime == "offensive" and w == {"QQQ": 1.0} and set(canary) == {"SPY", "EFA", "EEM", "AGG"}
    short = dict(bars)
    short["AGG"] = bars["AGG"][:100]
    assert compute_baa_weights_from_bars(short) == ({}, "insufficient", {})


def test_audit_uses_guard_and_never_touches_holdout():
    src = Path("research/archive_audits/baa_canary_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_paper_values():
    p = BAAParams()
    assert (p.offensive_top_k, p.defensive_top_k, p.cash_proxy, p.cash_defensive) == (1, 3, "SHY", False)
    assert p.offensive_universe == ("QQQ", "EFA", "EEM", "AGG")
    assert p.defensive_universe == ("TIP", "TLT", "IEF", "LQD", "AGG", "SHY")
