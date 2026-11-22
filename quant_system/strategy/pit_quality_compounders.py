"""H4 点时现金流质量 + 成长复利股：纯函数打分、排名与流动性加权（零未来函数）。

会计数据只使用 filed < as_of 且 end <= as_of 的观测；价量数据显式只取 [:t+1]。
对应研究登记：docs/research/H4_pit_quality_compounders_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

import math
import sys
from dataclasses import dataclass
from datetime import date

import numpy as np

from quant_system.paths import ROOT


@dataclass(frozen=True)
class QualityParams:
    top_k: int = 20
    keep_rank: int = 35
    weight_cap: float = 0.10
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 60
    max_filing_age_days: int = 457
    equal_weight: bool = False


@dataclass(frozen=True)
class QualityCandidate:
    col: int
    score: float
    cfo_to_assets: float
    roa: float
    rev_growth: float
    dvol: float
    rank: int


def _fm():
    """惰性导入研究目录里的 TTM 计算函数（避免在导入包时产生副作用）。"""
    research = str(ROOT / "research")
    if research not in sys.path:
        sys.path.insert(0, research)
    import fundamental_momentum_backtest as fm

    return fm


def extract_pit_quality_metrics(
    series: dict[str, list[dict]],
    as_of: date,
    max_filing_age_days: int = 457,
) -> dict[str, float] | None:
    """三个指标：CFO/总资产、ROA、TTM 收入同比。任一缺失/非有限/≤0、或申报过旧则返回 None。"""
    fm = _fm()
    cfo, _cfo_end, cfo_rows = fm._ttm(series.get("operating_cash_flow") or [], as_of)
    income, _inc_end, inc_rows = fm._ttm(series.get("net_income") or [], as_of)
    revenue, _rev_end, rev_rows = fm._ttm(series.get("revenue") or [], as_of)
    assets_row = fm._latest_instant_row(series.get("assets") or [], as_of)
    growth = fm._ttm_growth(series.get("revenue") or [], as_of)
    if cfo is None or income is None or revenue is None or assets_row is None or growth is None:
        return None
    used = list(cfo_rows) + list(inc_rows) + list(rev_rows) + [assets_row]
    if not used:
        return None
    if any(not (row["filed"] < as_of and row["end"] <= as_of) for row in used):
        return None  # 防御：任何不满足点时规则的观测都不允许
    latest_filed = max(row["filed"] for row in used)
    if (as_of - latest_filed).days > max_filing_age_days:
        return None
    assets = float(assets_row["value"])
    if not math.isfinite(assets) or assets <= 0:
        return None
    cfo_to_assets = float(cfo) / assets
    roa = float(income) / assets
    values = (cfo_to_assets, roa, float(growth))
    if not all(math.isfinite(v) and v > 0 for v in values):
        return None
    return {"cfo_to_assets": cfo_to_assets, "roa": roa, "rev_growth": float(growth)}


def rank_quality_candidates(
    metrics_by_col: dict[int, dict[str, float]],
    dollar_volume: np.ndarray,
    adj: np.ndarray,
    member: np.ndarray,
    t: int,
    params: QualityParams | None = None,
) -> tuple[list[QualityCandidate], list[tuple[int, float]]]:
    """按等权百分位综合得分排名；显式只取 adj[:t+1] 与 dollar_volume[:t+1]。"""
    from scipy.stats import rankdata

    p = params or QualityParams()
    if t < p.dollar_volume_window - 1:
        return [], []
    a = np.asarray(adj, dtype=float)[: t + 1]
    dv = np.asarray(dollar_volume, dtype=float)[: t + 1]
    with np.errstate(invalid="ignore"):
        dvol = np.median(dv[t - p.dollar_volume_window + 1 : t + 1], axis=0)
    pool: list[int] = []
    for col, m in metrics_by_col.items():
        if not bool(member[col]):
            continue
        px = a[t, col]
        if not (np.isfinite(px) and px > 0):
            continue
        if not (np.isfinite(dvol[col]) and dvol[col] >= p.min_dollar_volume):
            continue
        if not all(np.isfinite(m.get(k, np.nan)) and m[k] > 0 for k in ("cfo_to_assets", "roa", "rev_growth")):
            continue
        pool.append(int(col))
    pool.sort()
    if not pool:
        return [], []
    n = len(pool)
    score = np.zeros(n)
    for key in ("cfo_to_assets", "roa", "rev_growth"):
        vals = np.array([metrics_by_col[c][key] for c in pool], dtype=float)
        score += rankdata(vals, method="average") / n
    score /= 3.0
    order = sorted(range(n), key=lambda i: (-float(score[i]), pool[i]))
    cands = [
        QualityCandidate(
            col=pool[i], score=float(score[i]),
            cfo_to_assets=float(metrics_by_col[pool[i]]["cfo_to_assets"]),
            roa=float(metrics_by_col[pool[i]]["roa"]),
            rev_growth=float(metrics_by_col[pool[i]]["rev_growth"]),
            dvol=float(dvol[pool[i]]), rank=rank + 1,
        )
        for rank, i in enumerate(order)
    ]
    return cands, [(c.col, c.dvol) for c in cands]


def select_quality_holdings(
    candidates: list[QualityCandidate],
    current_cols: list[int] | tuple[int, ...],
    params: QualityParams | None = None,
) -> list[int]:
    p = params or QualityParams()
    rank_of = {c.col: c.rank for c in candidates}
    kept = [c for c in current_cols if c in rank_of and rank_of[c] <= p.keep_rank]
    kept.sort(key=lambda c: (rank_of[c], c))
    kept = kept[: p.top_k]
    kept_set = set(kept)
    fill = [c.col for c in candidates if c.col not in kept_set][: max(0, p.top_k - len(kept))]
    return kept + fill


def liquidity_weights(dvols: list[float] | np.ndarray, params: QualityParams | None = None) -> np.ndarray:
    """sqrt(成交额) 加权并迭代封顶；无法分配的部分留现金。equal_weight 时为 1/n（同样不超过上限）。"""
    p = params or QualityParams()
    v = np.asarray(dvols, dtype=float)
    n = len(v)
    if n == 0:
        return np.zeros(0)
    raw = np.ones(n) if p.equal_weight else np.sqrt(np.maximum(v, 1.0))
    w = raw / raw.sum()
    capped = np.zeros(n, dtype=bool)
    for _ in range(n):
        over = (w > p.weight_cap + 1e-12) & ~capped
        if not over.any():
            break
        capped |= over
        w[capped] = p.weight_cap
        free = ~capped
        remaining = 1.0 - w[capped].sum()
        if free.any() and remaining > 0:
            w[free] = raw[free] / raw[free].sum() * remaining
        else:
            break
    return w
