"""H11 PIT 标普500 季度盈利惊喜（PEAD/SUE）+ 6月动量，点时市值加权：纯函数（零未来函数）。

会计数据严格只使用 filed < as_of 且 end <= as_of 的观测；价量数据显式只取 [:t+1]。
对应研究登记：docs/research/H11_pit_pead_mcap_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import numpy as np

from quant_system.strategy.pit_quality_compounders import _fm


@dataclass(frozen=True)
class PeadParams:
    top_k: int = 25
    keep_rank: int = 40
    weight_cap: float = 0.10
    mom_lookback: int = 126
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 60
    max_q_filing_age_days: int = 135
    max_filing_age_days: int = 457
    use_momentum: bool = True
    equal_weight: bool = False


@dataclass(frozen=True)
class PeadCandidate:
    col: int
    score: float
    sue_q: float
    roa: float
    mom6: float
    mcap: float
    rank: int


def extract_pit_pead_metrics(
    series: dict[str, list[dict]],
    as_of: date,
    params: PeadParams | None = None,
) -> dict[str, float] | None:
    """提取点时 SUE_q 与 ROA（严格 filed < as_of 且 end <= as_of）；缺失或异常返回 None。"""
    p = params or PeadParams()
    q_all = [
        r for r in (series.get("net_income") or [])
        if r.get("start") is not None
        and r["filed"] < as_of
        and r["end"] <= as_of
        and 70 <= (r["end"] - r["start"]).days <= 115
    ]
    if len(q_all) < 2:
        return None
    by_end: dict[date, dict] = {}
    for r in q_all:
        cur = by_end.get(r["end"])
        if cur is None or r["filed"] > cur["filed"]:
            by_end[r["end"]] = r
    quarters = sorted(by_end.values(), key=lambda r: r["end"], reverse=True)
    q0 = quarters[0]
    if (as_of - q0["filed"]).days > p.max_q_filing_age_days:
        return None
    prior_cands = [r for r in quarters[1:] if 320 <= (q0["end"] - r["end"]).days <= 410]
    if not prior_cands:
        return None
    q4 = min(prior_cands, key=lambda r: abs((q0["end"] - r["end"]).days - 365))

    fm = _fm()
    assets_row = fm._latest_instant_row(series.get("assets") or [], as_of)
    income, _inc_end, inc_rows = fm._ttm(series.get("net_income") or [], as_of)
    if assets_row is None or income is None or not inc_rows:
        return None
    if any(not (r["filed"] < as_of and r["end"] <= as_of) for r in inc_rows + [assets_row]):
        return None
    if (as_of - assets_row["filed"]).days > p.max_filing_age_days:
        return None
    assets = float(assets_row["value"])
    if not math.isfinite(assets) or assets <= 0:
        return None
    roa = float(income) / assets
    sue_q = (float(q0["value"]) - float(q4["value"])) / assets
    if not (math.isfinite(roa) and roa > 0 and math.isfinite(sue_q)):
        return None
    return {"sue_q": sue_q, "roa": roa}


def mcap_weights(mcaps: list[float] | np.ndarray, params: PeadParams | None = None) -> np.ndarray:
    """点时市值加权并迭代封顶；equal_weight 时为 1/n（同样不超过上限）。"""
    p = params or PeadParams()
    v = np.asarray(mcaps, dtype=float)
    n = len(v)
    if n == 0:
        return np.zeros(0)
    raw = np.ones(n) if p.equal_weight else np.maximum(v, 1.0)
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


def rank_pead_candidates(
    metrics_by_col: dict[int, dict[str, float]],
    dollar_volume: np.ndarray,
    adj: np.ndarray,
    member: np.ndarray,
    t: int,
    params: PeadParams | None = None,
) -> tuple[list[PeadCandidate], list[tuple[int, float]]]:
    """按 SUE_q + ROA (+ 6M 动量) 截面百分位均分排名；只读取 [:t+1]。"""
    from scipy.stats import rankdata

    p = params or PeadParams()
    need = max(p.mom_lookback, p.dollar_volume_window - 1)
    if t < need:
        return [], []
    a = np.asarray(adj, dtype=float)[: t + 1]
    dv = np.asarray(dollar_volume, dtype=float)[: t + 1]
    with np.errstate(invalid="ignore"):
        dvol = np.median(dv[t - p.dollar_volume_window + 1 : t + 1], axis=0)
    rows: list[tuple[int, float, float, float, float]] = []
    for col, m in metrics_by_col.items():
        if not bool(member[col]):
            continue
        px, prev = float(a[t, col]), float(a[t - p.mom_lookback, col])
        if not (math.isfinite(px) and px > 0 and math.isfinite(prev) and prev > 0):
            continue
        if not (math.isfinite(float(dvol[col])) and float(dvol[col]) >= p.min_dollar_volume):
            continue
        mcap = float(m.get("mcap", np.nan))
        sue_q, roa = float(m.get("sue_q", np.nan)), float(m.get("roa", np.nan))
        if not (math.isfinite(mcap) and mcap > 0 and math.isfinite(sue_q) and math.isfinite(roa) and roa > 0):
            continue
        rows.append((int(col), sue_q, roa, px / prev - 1.0, mcap))
    rows.sort(key=lambda r: r[0])
    if not rows:
        return [], []
    n = len(rows)
    sue_r = rankdata([r[1] for r in rows], method="average") / n
    roa_r = rankdata([r[2] for r in rows], method="average") / n
    if p.use_momentum:
        mom_r = rankdata([r[3] for r in rows], method="average") / n
        score = (sue_r + roa_r + mom_r) / 3.0
    else:
        score = (sue_r + roa_r) / 2.0
    order = sorted(range(n), key=lambda i: (-float(score[i]), rows[i][0]))
    cands = [
        PeadCandidate(
            col=rows[i][0], score=float(score[i]), sue_q=rows[i][1], roa=rows[i][2],
            mom6=rows[i][3], mcap=rows[i][4], rank=rank + 1,
        )
        for rank, i in enumerate(order)
    ]
    return cands, [(c.col, c.mcap) for c in cands]


def select_pead_holdings(
    candidates: list[PeadCandidate],
    current_cols: list[int] | tuple[int, ...],
    params: PeadParams | None = None,
) -> dict[int, float]:
    """缓冲选股（keep_rank 保留），按点时总市值迭代封顶赋权。"""
    p = params or PeadParams()
    if not candidates:
        return {}
    cand_of = {c.col: c for c in candidates}
    kept = [c for c in current_cols if c in cand_of and cand_of[c].rank <= p.keep_rank]
    kept.sort(key=lambda c: (cand_of[c].rank, c))
    chosen = kept[: p.top_k]
    chosen_set = set(chosen)
    for c in candidates:
        if len(chosen) >= p.top_k:
            break
        if c.col not in chosen_set:
            chosen.append(c.col)
            chosen_set.add(c.col)
    if not chosen:
        return {}
    w = mcap_weights([cand_of[c].mcap for c in chosen], p)
    return {c: float(wi) for c, wi in zip(chosen, w)}
