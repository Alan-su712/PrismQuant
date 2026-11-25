"""H6 点时现金流质量 + 盈利加速 + 52 周新高：纯函数打分与排名（零未来函数）。

会计数据只使用 filed < as_of 且 end <= as_of 的观测（ΔROA 的上一年值同样以 as_of−365 天为准）；
价量数据显式只取 [:t+1]。对应研究登记：docs/research/H6_pit_quality_accel_trend_registration.md。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

import numpy as np

from quant_system.strategy.pit_quality_compounders import _fm, extract_pit_quality_metrics


@dataclass(frozen=True)
class QualityAccelParams:
    top_k: int = 25
    keep_rank: int = 40
    weight_cap: float = 0.08
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 60
    high_window: int = 252
    max_filing_age_days: int = 457
    equal_weight: bool = False
    use_52w_high: bool = True


@dataclass(frozen=True)
class AccelCandidate:
    col: int
    score: float
    dvol: float
    rank: int


def extract_pit_accel_metrics(
    series: dict[str, list[dict]],
    as_of: date,
    max_filing_age_days: int = 457,
) -> dict[str, float] | None:
    """在 H4 三个指标之外增加 ΔROA = ROA(as_of) − ROA(as_of−365 天)；任一缺失则返回 None。"""
    cur = extract_pit_quality_metrics(series, as_of, max_filing_age_days)
    if cur is None:
        return None
    fm = _fm()
    prev_asof = as_of - timedelta(days=365)
    income_prev, _end, inc_rows = fm._ttm(series.get("net_income") or [], prev_asof)
    assets_row = fm._latest_instant_row(series.get("assets") or [], prev_asof)
    if income_prev is None or assets_row is None:
        return None
    used = list(inc_rows) + [assets_row]
    if any(not (row["filed"] < prev_asof and row["end"] <= prev_asof) for row in used):
        return None
    if (prev_asof - max(row["filed"] for row in used)).days > max_filing_age_days:
        return None
    assets_prev = float(assets_row["value"])
    if not math.isfinite(assets_prev) or assets_prev <= 0:
        return None
    delta = cur["roa"] - float(income_prev) / assets_prev
    if not math.isfinite(delta):
        return None
    return {**cur, "delta_roa": float(delta)}


def rank_accel_candidates(
    metrics_by_col: dict[int, dict[str, float]],
    dollar_volume: np.ndarray,
    adj: np.ndarray,
    member: np.ndarray,
    t: int,
    params: QualityAccelParams | None = None,
) -> tuple[list[AccelCandidate], list[tuple[int, float]]]:
    """等权百分位综合得分排名；显式只取 adj[:t+1] 与 dollar_volume[:t+1]。"""
    from scipy.stats import rankdata

    p = params or QualityAccelParams()
    if t < max(p.high_window, p.dollar_volume_window - 1):
        return [], []
    a = np.asarray(adj, dtype=float)[: t + 1]
    dv = np.asarray(dollar_volume, dtype=float)[: t + 1]
    window = a[t - p.high_window : t + 1]  # 253 行
    with np.errstate(invalid="ignore", divide="ignore"):
        complete = np.isfinite(window).all(axis=0) & (window > 0).all(axis=0)
        near_high = window[-1] / window.max(axis=0)
        dvol = np.median(dv[t - p.dollar_volume_window + 1 : t + 1], axis=0)
    pool: list[int] = []
    for col, m in metrics_by_col.items():
        if not (bool(member[col]) and bool(complete[col])):
            continue
        if not (np.isfinite(dvol[col]) and dvol[col] >= p.min_dollar_volume):
            continue
        if not all(np.isfinite(m.get(k, np.nan)) and m[k] > 0 for k in ("cfo_to_assets", "roa", "rev_growth")):
            continue
        if not np.isfinite(m.get("delta_roa", np.nan)):
            continue
        pool.append(int(col))
    pool.sort()
    if not pool:
        return [], []
    n = len(pool)
    keys = ["cfo_to_assets", "delta_roa", "rev_growth"]
    score = np.zeros(n)
    for key in keys:
        vals = np.array([metrics_by_col[c][key] for c in pool], dtype=float)
        score += rankdata(vals, method="average") / n
    pillars = 3
    if p.use_52w_high:
        score += rankdata(np.array([near_high[c] for c in pool], dtype=float), method="average") / n
        pillars = 4
    score /= pillars
    order = sorted(range(n), key=lambda i: (-float(score[i]), pool[i]))
    cands = [
        AccelCandidate(col=pool[i], score=float(score[i]), dvol=float(dvol[pool[i]]), rank=rank + 1)
        for rank, i in enumerate(order)
    ]
    return cands, [(c.col, c.dvol) for c in cands]
