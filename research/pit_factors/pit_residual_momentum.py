"""H10 PIT 标普500 三因子残差动量（Blitz, Huij & Martens 2011）：纯函数（零未来函数）。

所有函数在索引 `t` 的输出只依赖 `[:t+1]` 的数据，传入更晚的行不会改变结果。
对应研究登记：docs/research/H10_pit_residual_momentum_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.strategy.pit_quality_compounders import liquidity_weights


@dataclass(frozen=True)
class ResidualMomParams:
    lookback: int = 252
    skip_days: int = 21
    top_k: int = 25
    keep_rank: int = 40
    weight_cap: float = 0.10
    min_dollar_volume: float = 20_000_000.0
    dollar_volume_window: int = 60
    equal_weight: bool = False


@dataclass(frozen=True)
class ResidualCandidate:
    col: int
    score: float
    alpha: float
    sigma: float
    dvol: float
    rank: int


def rank_residual_candidates(
    adj: np.ndarray,
    dollar_volume: np.ndarray,
    member: np.ndarray,
    t: int,
    factor_cols: dict[str, int],
    params: ResidualMomParams | None = None,
) -> tuple[list[ResidualCandidate], list[tuple[int, float]]]:
    """用 [t-lookback+1 .. t-skip_days] 日收益做三因子 OLS，按 α/σ 降序排名。"""
    p = params or ResidualMomParams()
    need = max(p.lookback, p.dollar_volume_window - 1)
    if t < need or p.lookback - p.skip_days <= 5:
        return [], []
    a = np.asarray(adj, dtype=float)[: t + 1]
    dv = np.asarray(dollar_volume, dtype=float)[: t + 1]
    lo = t - p.lookback
    hi = t - p.skip_days

    f_names = ("SPY", "SHY", "IWM", "IWD", "IWF")
    f_idx = [factor_cols[k] for k in f_names]
    f_slice = a[lo : hi + 1, f_idx]
    if not np.all(np.isfinite(f_slice) & (f_slice > 0)):
        return [], []

    win_all = a[lo : t + 1]
    valid_px = np.all(np.isfinite(win_all) & (win_all > 0), axis=0)
    with np.errstate(invalid="ignore"):
        dvol_all = np.median(dv[t - p.dollar_volume_window + 1 : t + 1], axis=0)
    eligible_cols = np.flatnonzero(
        np.asarray(member, dtype=bool)
        & valid_px
        & np.isfinite(dvol_all)
        & (dvol_all >= p.min_dollar_volume)
    )
    if len(eligible_cols) == 0:
        return [], []

    f_ret = f_slice[1:] / f_slice[:-1] - 1.0
    r_spy, r_shy, r_iwm, r_iwd, r_iwf = f_ret[:, 0], f_ret[:, 1], f_ret[:, 2], f_ret[:, 3], f_ret[:, 4]
    X = np.column_stack([np.ones(len(r_spy)), r_spy - r_shy, r_iwm - r_spy, r_iwd - r_iwf])

    s_slice = a[lo : hi + 1, eligible_cols]
    Y = (s_slice[1:] / s_slice[:-1] - 1.0) - r_shy[:, None]
    coef, _, _, _ = np.linalg.lstsq(X, Y, rcond=None)
    resid = Y - X @ coef
    sigma = resid.std(axis=0, ddof=4)
    alpha = coef[0]

    rows: list[tuple[int, float, float, float, float]] = []
    for i, col in enumerate(eligible_cols):
        al, sg = float(alpha[i]), float(sigma[i])
        if np.isfinite(al) and np.isfinite(sg) and sg > 1e-8:
            rows.append((int(col), al / sg, al, sg, float(dvol_all[col])))
    rows.sort(key=lambda r: (-r[1], r[0]))
    cands = [
        ResidualCandidate(col=c, score=sc, alpha=al, sigma=sg, dvol=dvl, rank=idx + 1)
        for idx, (c, sc, al, sg, dvl) in enumerate(rows)
    ]
    return cands, [(c.col, c.dvol) for c in cands]


def select_residual_holdings(
    candidates: list[ResidualCandidate],
    current_cols: list[int] | tuple[int, ...],
    params: ResidualMomParams | None = None,
) -> dict[int, float]:
    """缓冲选股（已持仓且排名 <= keep_rank 保留），并按 √(成交额) 封顶赋权。"""
    p = params or ResidualMomParams()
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
    w = liquidity_weights([cand_of[c].dvol for c in chosen], p)  # type: ignore[arg-type]
    return {c: float(wi) for c, wi in zip(chosen, w)}
