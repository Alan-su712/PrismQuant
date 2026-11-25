from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.data.bars import Bar
from quant_system.strategy.us_vol_managed_core import (
    H7_UNIVERSE,
    VolCoreParams,
    compute_vol_core_weights,
    compute_vol_core_weights_from_bars,
)

SYMS = list(H7_UNIVERSE)
ROWS = 320


def _adj(drifts=None, vols=None, seed=8):
    rng = np.random.default_rng(seed)
    drifts, vols = drifts or {}, vols or {}
    cols = []
    for s in SYMS:
        cols.append(100.0 * np.cumprod(1.0 + drifts.get(s, 0.0003) + rng.normal(0, vols.get(s, 0.002), ROWS)))
    return np.column_stack(cols)


def test_no_lookahead_invariance():
    adj = _adj({"QQQ": 0.002})
    t = 300
    base = compute_vol_core_weights(adj, SYMS, t)
    mutated = adj.copy()
    mutated[t + 1:] = np.random.default_rng(1).uniform(1e-3, 1e9, mutated[t + 1:].shape)
    assert compute_vol_core_weights(mutated, SYMS, t) == base


def test_leader_and_calm_market_fully_invested():
    adj = _adj({"QQQ": 0.003}, {s: 0.002 for s in SYMS})
    w, info = compute_vol_core_weights(adj, SYMS, 300)
    assert info["leader"] == "QQQ" and info["w_eq"] == 1.0
    assert w == {"QQQ": 1.0}


def test_vol_scaling_math():
    adj = _adj({"QQQ": 0.002}, {"QQQ": 0.03})  # 日波动 3% → 年化约 48%，必须被缩放
    t = 300
    w, info = compute_vol_core_weights(adj, SYMS, t)
    col = SYMS.index("QQQ")
    w21 = adj[t - 21 : t + 1, col]  # 22 个价格 → 21 个日收益
    rets = w21[1:] / w21[:-1] - 1.0 ; assert len(rets) == 21
    expected_vol = rets.std(ddof=1) * math.sqrt(252)
    assert abs(info["vol_21"] - expected_vol) < 1e-12
    assert abs(info["w_eq"] - min(1.0, 0.20 / max(expected_vol, 0.05))) < 1e-12
    assert info["w_eq"] < 1.0
    assert abs(sum(w.values()) - 1.0) < 1e-9
    assert w["QQQ"] == info["w_eq"] and info["defensive"] in {"GLD", "IEF", "SHY"}


def test_negative_excess_momentum_goes_fully_defensive():
    adj = _adj({"SPY": -0.001, "QQQ": -0.001, "IWM": -0.001, "GLD": 0.002, "IEF": 0.0005, "SHY": 0.0001})
    w, info = compute_vol_core_weights(adj, SYMS, 300)
    assert info["w_eq"] == 0.0 and w == {"GLD": 1.0}


def test_observation_toggles():
    adj = _adj({"QQQ": 0.002}, {"QQQ": 0.03})
    w_noscale, info = compute_vol_core_weights(adj, SYMS, 300, VolCoreParams(use_vol_scaling=False))
    assert info["w_eq"] == 1.0 and w_noscale == {"QQQ": 1.0}
    w_top2, info2 = compute_vol_core_weights(adj, SYMS, 300, VolCoreParams(top_equity=2))
    eq = [s for s in w_top2 if s in ("SPY", "QQQ", "IWM")]
    assert len(eq) == 2 and all(abs(w_top2[s] - info2["w_eq"] / 2) < 1e-12 for s in eq)


def test_insufficient_history():
    assert compute_vol_core_weights(_adj(), SYMS, 100) == ({}, {"status": "insufficient"})


def _bars(sym, n, drift, end_day):
    out, px = [], 100.0
    rng = np.random.default_rng(abs(hash(sym)) % 1000)
    for i in range(n):
        d = end_day - timedelta(days=n - i)
        px *= 1.0 + drift + rng.normal(0, 0.002)
        ts = datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc)
        out.append(Bar(sym, ts, px, px, px, px, 1.0))
    return out


def test_online_helper():
    end = datetime(2026, 1, 15, tzinfo=timezone.utc).date()
    bars = {s: _bars(s, 320, 0.0003, end) for s in SYMS}
    bars["QQQ"] = _bars("QQQ", 320, 0.003, end)
    w, info = compute_vol_core_weights_from_bars(bars)
    assert info["status"] == "ok" and info["leader"] == "QQQ" and abs(sum(w.values()) - 1.0) < 1e-9
    short = dict(bars)
    short["SHY"] = bars["SHY"][:50]
    assert compute_vol_core_weights_from_bars(short) == ({}, {"status": "insufficient"})


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/us_vol_managed_core_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = VolCoreParams()
    assert (p.target_vol, p.vol_floor, p.vol_window, p.top_equity, p.use_vol_scaling) == (0.20, 0.05, 21, 1, True)
