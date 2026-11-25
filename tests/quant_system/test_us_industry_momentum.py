from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.data.bars import Bar
from quant_system.strategy.us_industry_momentum import (
    INDUSTRY_UNIVERSE,
    IndustryMomParams,
    compute_industry_weights_from_bars,
    rank_industries,
    select_industry_weights,
    spy_above_sma,
)

SYMS = ("A", "B", "C", "D", "E", "F")


def _adj(t=320, n=6):
    a = np.tile(np.linspace(100.0, 120.0, t)[:, None], (1, n))
    for i in range(n):
        a[:, i] *= np.linspace(1.0, 1.0 + 0.05 * (n - i), t)
    return a


def test_rank_industries_has_zero_lookahead():
    a = _adj()
    r1 = rank_industries(a, SYMS, 260)
    a2 = a.copy()
    a2[261:] *= 5.0
    assert r1 == rank_industries(a2, SYMS, 260) == rank_industries(a[:261], SYMS, 260)


def test_ranking_tiebreak_and_hysteresis():
    p = IndustryMomParams(top_k=3, keep_rank=5)
    ranked = [("X", 0.5), ("Y", 0.4), ("Z", 0.3), ("W", 0.2), ("K", 0.1), ("M", 0.05)]
    w0 = select_industry_weights(ranked, [], p)
    assert set(w0) == {"X", "Y", "Z"} and all(abs(v - 1 / 3) < 1e-12 for v in w0.values())
    # K 在 keep_rank=5 以内保留，M 在第 6 名被踢出
    w1 = select_industry_weights(ranked, ["K", "M"], p)
    assert set(w1) == {"K", "X", "Y"}


def test_spy_guard_switches_to_shy():
    p = IndustryMomParams(use_spy_guard=True, spy_sma_days=200)
    ranked = [("SOXX", 0.3), ("IGV", 0.2), ("ITA", 0.1)]
    spy_down = np.concatenate([np.full(210, 100.0), np.full(10, 80.0)])
    ok = spy_above_sma(spy_down, len(spy_down) - 1, 200)
    assert not ok
    assert select_industry_weights(ranked, ["SOXX"], p, spy_ok=ok) == {"SHY": 1.0}


def _bars(sym, n, drift, end_day):
    out, px = [], 100.0
    for i in range(n):
        d = end_day - timedelta(days=n - i)
        px *= 1.0 + drift
        ts = datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc)
        out.append(Bar(sym, ts, px, px, px, px, 1.0))
    return out


def test_online_from_bars():
    end = datetime(2026, 1, 15, tzinfo=timezone.utc).date()
    bars = {s: _bars(s, 300, 0.0002 + 0.0001 * i, end) for i, s in enumerate(INDUSTRY_UNIVERSE)}
    w, ranked = compute_industry_weights_from_bars(bars, [])
    assert len(w) == 3 and abs(sum(w.values()) - 1.0) < 1e-9
    assert set(w) == {s for s, _ in ranked[:3]}
    short = dict(bars)
    short["SOXX"] = bars["SOXX"][:40]
    assert compute_industry_weights_from_bars(short, []) == ({}, [])


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/us_industry_momentum_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = IndustryMomParams()
    assert len(INDUSTRY_UNIVERSE) == 20 and len(set(INDUSTRY_UNIVERSE)) == 20
    assert (p.top_k, p.keep_rank, p.skip_days, p.lookback_short, p.lookback_long, p.use_spy_guard) == (
        3, 5, 21, 126, 252, False
    )
