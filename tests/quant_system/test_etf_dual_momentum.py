from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.strategy.etf_dual_momentum import (
    ETF_DUAL_MOMENTUM_UNIVERSE,
    DualMomentumParams,
    compute_target_weights_from_bars,
    rank_etfs,
    select_target_weights,
)

SYMS = ETF_DUAL_MOMENTUM_UNIVERSE


def _adj(drifts: dict[str, float], rows: int = 400, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    cols = []
    for s in SYMS:
        d = drifts.get(s, 0.0003)
        steps = 1.0 + d + rng.normal(0, 0.002, rows)
        cols.append(100.0 * np.cumprod(steps))
    return np.column_stack(cols)


def test_no_lookahead_invariance():
    adj = _adj({"QQQ": 0.002, "XLK": 0.0015})
    t = 300
    base_rank = rank_etfs(adj, SYMS, t)
    base_w = select_target_weights(base_rank, ["SPY"])
    mutated = adj.copy()
    mutated[t + 1:] = np.random.default_rng(9).uniform(1e-3, 1e6, mutated[t + 1:].shape)
    assert rank_etfs(mutated, SYMS, t) == base_rank
    assert select_target_weights(rank_etfs(mutated, SYMS, t), ["SPY"]) == base_w


def test_top_two_equal_weight():
    adj = _adj({"QQQ": 0.002, "XLK": 0.0015, "SHY": 0.0})
    w = select_target_weights(rank_etfs(adj, SYMS, 300), [])
    assert w == {"QQQ": 0.5, "XLK": 0.5}


def test_hysteresis_keeps_held_within_keep_rank():
    adj = _adj({"QQQ": 0.0030, "XLK": 0.0025, "XLV": 0.0020, "SHY": 0.0})
    ranked = rank_etfs(adj, SYMS, 300)
    assert [r.symbol for r in ranked[:3]] == ["QQQ", "XLK", "XLV"]
    w = select_target_weights(ranked, ["XLV"])  # XLV 排名第 3，仍在 keep_rank 内 → 保留
    assert "XLV" in w and "QQQ" in w


def test_hysteresis_drops_beyond_keep_rank():
    adj = _adj({"QQQ": 0.0030, "XLK": 0.0025, "XLV": 0.0020, "XLF": 0.0015, "SHY": 0.0})
    ranked = rank_etfs(adj, SYMS, 300)
    w = select_target_weights(ranked, ["XLF"])  # 第 4 名 → 不保留
    assert set(w) == {"QQQ", "XLK"}


def test_partial_and_full_defensive_fallback():
    drifts = {s: -0.001 for s in SYMS}
    drifts["SHY"] = 0.0
    drifts["QQQ"] = 0.002
    w = select_target_weights(rank_etfs(_adj(drifts), SYMS, 300), [])
    assert w == {"QQQ": 0.5, "SHY": 0.5}
    drifts["QQQ"] = -0.001
    w = select_target_weights(rank_etfs(_adj(drifts), SYMS, 300), [])
    assert w == {"SHY": 1.0}


def _bars(sym: str, n: int, drift: float, end_day) -> list[Bar]:
    out = []
    px = 100.0
    day = end_day - timedelta(days=n)
    for i in range(n):
        d = day + timedelta(days=i)
        px *= 1.0 + drift
        ts = datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc)
        out.append(Bar(sym, ts, px, px, px, px, 1000.0))
    return out


def test_compute_target_weights_from_bars_and_insufficient_data():
    end = datetime(2026, 1, 15, tzinfo=timezone.utc).astimezone(ET).date()
    bars = {s: _bars(s, 300, 0.0003, end) for s in SYMS}
    bars["QQQ"] = _bars("QQQ", 300, 0.002, end)
    bars["XLK"] = _bars("XLK", 300, 0.0015, end)
    weights, ranked = compute_target_weights_from_bars(bars, [])
    assert weights == {"QQQ": 0.5, "XLK": 0.5} and ranked
    short = dict(bars)
    short["SHY"] = bars["SHY"][:100]
    assert compute_target_weights_from_bars(short, []) == ({}, [])


def test_audit_never_touches_holdout():
    src = Path("research/archive_audits/etf_dual_momentum_audit.py").read_text(encoding="utf-8")
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")
    assert "ensure_parquet_max" in src


def test_params_are_registered_values():
    p = DualMomentumParams()
    assert (p.top_k, p.keep_rank, p.windows, p.skip) == (2, 3, (63, 126, 252), 0)
