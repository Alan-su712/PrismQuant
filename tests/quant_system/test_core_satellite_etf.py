from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.data.bars import Bar
from quant_system.strategy.core_satellite_etf import (
    CORE_SATELLITE_UNIVERSE,
    CoreSatelliteParams,
    compute_core_satellite_weights,
    compute_core_satellite_weights_from_bars,
)


def _adj(t=320, bear_spy=False):
    n = len(CORE_SATELLITE_UNIVERSE)
    a = np.tile(np.linspace(100.0, 120.0, t)[:, None], (1, n))
    for i in range(n):
        a[:, i] *= np.linspace(1.0, 1.0 + 0.02 * (i + 1), t)
    if bear_spy:
        idx_spy = CORE_SATELLITE_UNIVERSE.index("SPY")
        a[:, idx_spy] = np.linspace(120.0, 80.0, t)
    return a


def test_core_satellite_zero_lookahead_and_bear_guard():
    a = _adj(bear_spy=False)
    w1, info1 = compute_core_satellite_weights(a, CORE_SATELLITE_UNIVERSE, 270)
    a2 = a.copy()
    a2[271:] *= 5.0
    w2, info2 = compute_core_satellite_weights(a2, CORE_SATELLITE_UNIVERSE, 270)
    assert w1 == w2 and info1["bear"] is False and abs(sum(w1.values()) - 1.0) < 1e-9
    assert len(info1["sats"]) == 2

    ab = _adj(bear_spy=True)
    wb, infob = compute_core_satellite_weights(ab, CORE_SATELLITE_UNIVERSE, 270)
    assert infob["bear"] is True and abs(infob["eq_scale"] - 0.50) < 1e-9
    assert infob["defensive"] in ("GLD", "IEF", "SHY") and abs(wb[infob["defensive"]] - 0.50) < 1e-9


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
    bars = {s: _bars(s, 300, 0.0001 * (i + 1), end) for i, s in enumerate(CORE_SATELLITE_UNIVERSE)}
    w, info = compute_core_satellite_weights_from_bars(bars, [])
    assert info["status"] == "ok" and abs(sum(w.values()) - 1.0) < 1e-9


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/core_satellite_etf_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    p = CoreSatelliteParams()
    assert (p.core_weight, p.sat_top_k, p.sat_keep_rank, p.bear_equity_scale) == (0.60, 2, 4, 0.50)
