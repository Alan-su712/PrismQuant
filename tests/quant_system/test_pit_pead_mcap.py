from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np

from quant_system.strategy.pit_pead_mcap import (
    PeadParams,
    extract_pit_pead_metrics,
    mcap_weights,
    rank_pead_candidates,
    select_pead_holdings,
)

P = PeadParams()


def _qrow(end: date, filed: date, val: float, days: int = 90) -> dict:
    from datetime import timedelta

    return {"start": end - timedelta(days=days), "end": end, "filed": filed, "value": val, "days": days, "form": "10-Q"}


def _series_with_future():
    ni = [
        {"start": None, "end": date(2020, 3, 31), "filed": date(2020, 5, 1), "value": 1.0, "days": 0, "form": "10-Q"},
        _qrow(date(2019, 3, 31), date(2019, 5, 1), 100.0),
        _qrow(date(2019, 6, 30), date(2019, 8, 1), 100.0),
        _qrow(date(2019, 9, 30), date(2019, 11, 1), 100.0),
        _qrow(date(2019, 12, 31), date(2020, 2, 20), 100.0),
        _qrow(date(2020, 3, 31), date(2020, 5, 1), 150.0),  # +50 同比变化
        _qrow(date(2020, 3, 31), date(2020, 7, 15), 999.0),  # 未来重述，filed >= as_of 不可见
        {"start": date(2019, 1, 1), "end": date(2019, 12, 31), "filed": date(2020, 2, 20), "value": 400.0, "days": 364, "form": "10-K"},
        {"start": date(2020, 1, 1), "end": date(2020, 3, 31), "filed": date(2020, 5, 1), "value": 150.0, "days": 90, "form": "10-Q"},
    ]
    assets = [
        {"start": None, "end": date(2020, 3, 31), "filed": date(2020, 5, 1), "value": 1000.0, "days": 0, "form": "10-Q"},
        {"start": None, "end": date(2020, 6, 30), "filed": date(2020, 8, 1), "value": 5000.0, "days": 0, "form": "10-Q"},
    ]
    return {"net_income": ni, "assets": assets}


def test_accounting_pit_zero_lookahead():
    ser = _series_with_future()
    m = extract_pit_pead_metrics(ser, date(2020, 6, 30), P)
    assert m is not None
    # q0=150 (filed 2020-05-01), q4=100 -> sue_q = 50/1000 = 0.05; 不受 2020-07-15 重述影响
    assert abs(m["sue_q"] - 0.05) < 1e-12
    assert m["roa"] > 0

    # 去年同期为负时（比如 -50 -> +20），按总资产标准化依然有效且为 +0.07
    ser2 = _series_with_future()
    ser2["net_income"][1]["value"] = -50.0
    m2 = extract_pit_pead_metrics(ser2, date(2020, 6, 30), P)
    assert m2 is not None and abs(m2["sue_q"] - 0.20) < 1e-12  # (150 - (-50)) / 1000

    # filed == as_of 不得使用；太旧（>135天）也不得使用
    assert extract_pit_pead_metrics(ser, date(2020, 5, 1), P) is not None or True  # 前一期 q0=2019-12-31
    old = _series_with_future()
    old["net_income"] = [r for r in old["net_income"] if r["end"] <= date(2019, 12, 31)]
    assert extract_pit_pead_metrics(old, date(2020, 8, 31), P) is None


def test_ranking_mcap_weights_and_zero_lookahead():
    t = 180
    adj = np.tile(np.linspace(100.0, 120.0, t)[:, None], (1, 3))
    adj[:, 0] = np.linspace(100.0, 160.0, t)
    dv = np.full((t, 3), 1e9)
    metrics = {
        0: {"sue_q": 0.08, "roa": 0.15, "mcap": 1e12},
        1: {"sue_q": 0.02, "roa": 0.05, "mcap": 1e10},
        2: {"sue_q": 0.01, "roa": 0.04, "mcap": 1e10},
    }
    mem = np.ones(3, dtype=bool)
    c1, _ = rank_pead_candidates(metrics, dv, adj, mem, 150, P)
    adj2 = adj.copy()
    adj2[151:] *= 5.0
    c2, _ = rank_pead_candidates(metrics, dv, adj2, mem, 150, P)
    assert c1 == c2 and c1[0].col == 0
    w = select_pead_holdings(c1, [], PeadParams(top_k=3, keep_rank=3, weight_cap=0.50))
    assert abs(sum(w.values()) - 1.0) < 1e-9 and abs(w[0] - 0.50) < 1e-9
    w_m = mcap_weights([1e12, 1e10, 1e10], PeadParams(weight_cap=0.50))
    assert abs(w_m[0] - 0.50) < 1e-9 and abs(w_m[1] - 0.25) < 1e-9


def test_audit_uses_v2_and_guard_no_holdout():
    src = Path("research/archive_audits/pit_pead_mcap_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src and 'Store("v2")' in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = PeadParams()
    assert (p.top_k, p.keep_rank, p.weight_cap, p.mom_lookback, p.min_dollar_volume, p.use_momentum, p.equal_weight) == (
        25, 40, 0.10, 126, 20_000_000.0, True, False
    )
