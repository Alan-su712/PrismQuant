"""H21 先验锚定贝叶斯残差 ML（31 只美股 ETF，逆波动率加权）：纯函数（零未来函数）。

先用经济先验 prior = 0.5*rank(ret_6m_1m) + 0.5*rank(high_52w) 锚定方向，
再用严格清洗 + 36 月半衰期 Ridge(alpha=1000) 只拟合残差 (y_rank - prior)，收缩混合。
对应研究登记：docs/research/H21_prior_anchored_ml_etf_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.linear_model import Ridge

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.strategy.ml_etf_allocator import (
    ETF_FEATURE_NAMES,
    MIN_DAILY_BARS,
    ML_ETF_UNIVERSE,
    build_etf_panel,
)
from quant_system.strategy.pit_ml_features import rank_normalize_1d

STYLE_BOX_UNIVERSE: tuple[str, ...] = ("IWF", "IWD", "IJK", "IJJ", "IJT", "IJS", "RSP", "DVY")
PRIOR_ETF_UNIVERSE: tuple[str, ...] = ML_ETF_UNIVERSE + STYLE_BOX_UNIVERSE
_IDX_RET6 = ETF_FEATURE_NAMES.index("ret_6m_1m")
_IDX_H52 = ETF_FEATURE_NAMES.index("high_52w")


@dataclass(frozen=True)
class PriorMlEtfParams:
    top_k: int = 4
    keep_rank: int = 7
    ridge_alpha: float = 1000.0
    half_life_months: float = 36.0
    ml_weight: float = 0.35
    equal_weight: bool = False


def economic_prior(X_etf: np.ndarray) -> np.ndarray:
    """0.5 * rank(ret_6m_1m) + 0.5 * rank(high_52w)（特征矩阵已截面标准化到 [-0.5, +0.5]）。"""
    return 0.5 * X_etf[:, _IDX_RET6] + 0.5 * X_etf[:, _IDX_H52]


def fit_residual_ridge(
    panel: list[dict],
    decision_t: int,
    params: PriorMlEtfParams | None = None,
) -> Ridge | None:
    """在 label_end_idx <= decision_t 的清洗样本上用指数衰减权重拟合 (y_rank - prior)。"""
    p = params or PriorMlEtfParams()
    tr = [
        m for m in panel
        if m["y"] is not None
        and m["label_end_idx"] is not None
        and m["label_end_idx"] <= decision_t
        and len(m["cols"]) > 0
    ]
    if not tr:
        return None
    Xs, y_res, ws = [], [], []
    for m in tr:
        prior = economic_prior(m["X"])
        age_m = max(0.0, (decision_t - int(m["label_end_idx"])) / 21.0)
        wv = 0.5 ** (age_m / p.half_life_months)
        Xs.append(m["X"])
        y_res.append(m["y"] - prior)
        ws.append(np.full(len(m["y"]), wv, dtype=float))
    Xtr = np.vstack(Xs)
    ytr = np.concatenate(y_res)
    wtr = np.concatenate(ws)
    if len(ytr) < 100:
        return None
    model = Ridge(alpha=p.ridge_alpha)
    model.fit(Xtr, ytr, sample_weight=wtr)
    return model


def blend_prior_ml_scores(X_etf: np.ndarray, model: Ridge | None, ml_weight: float = 0.35) -> np.ndarray:
    prior = economic_prior(X_etf)
    if model is None or ml_weight <= 1e-12:
        return prior
    resid_pred = rank_normalize_1d(model.predict(X_etf))
    return (1.0 - ml_weight) * prior + ml_weight * resid_pred


def select_prior_etf_weights(
    symbols: tuple[str, ...],
    cols: list[int],
    vols: np.ndarray,
    scores: np.ndarray,
    current_symbols: list[str] | tuple[str, ...],
    params: PriorMlEtfParams | None = None,
) -> dict[str, float]:
    p = params or PriorMlEtfParams()
    if not cols:
        return {}
    order = sorted(range(len(cols)), key=lambda i: (-float(scores[i]), symbols[cols[i]]))
    rank_of = {symbols[cols[i]]: r + 1 for r, i in enumerate(order)}
    vol_of = {symbols[cols[i]]: max(float(vols[i]), 1e-4) for i in range(len(cols))}

    kept = [s for s in current_symbols if s in rank_of and rank_of[s] <= p.keep_rank]
    kept.sort(key=lambda s: (rank_of[s], s))
    chosen = kept[: p.top_k]
    for i in order:
        if len(chosen) >= p.top_k:
            break
        sym = symbols[cols[i]]
        if sym not in chosen:
            chosen.append(sym)
    if not chosen:
        return {}
    if p.equal_weight:
        w = np.ones(len(chosen)) / len(chosen)
    else:
        inv_v = np.array([1.0 / vol_of[s] for s in chosen], dtype=float)
        w = inv_v / inv_v.sum()
    return {s: float(wi) for s, wi in zip(chosen, w)}


def compute_prior_ml_etf_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    current_symbols: list[str] | tuple[str, ...] = (),
    params: PriorMlEtfParams | None = None,
) -> tuple[dict[str, float], list[tuple[str, float]]]:
    """在线运行辅助函数：31 只 ETF 对齐收盘价，长历史走残差 ML 收缩混合，短历史平滑退回经济先验。"""
    p = params or PriorMlEtfParams()
    closes: dict[str, dict] = {}
    for sym in PRIOR_ETF_UNIVERSE:
        by_date: dict = {}
        for b in sorted(bars_by_symbol.get(sym, []), key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) < MIN_DAILY_BARS:
            return {}, []
        closes[sym] = by_date
    common = set(closes[PRIOR_ETF_UNIVERSE[0]])
    for s in PRIOR_ETF_UNIVERSE[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, []

    adj = np.array([[closes[s][d] for s in PRIOR_ETF_UNIVERSE] for d in dates], dtype=float)
    ret = np.vstack([np.zeros((1, len(PRIOR_ETF_UNIVERSE))), adj[1:] / adj[:-1] - 1.0])
    rebal = [i for i in range(252, len(dates) - 1) if (dates[i + 1].year, dates[i + 1].month) != (dates[i].year, dates[i].month)]
    cur_t = len(dates) - 1
    if not rebal or rebal[-1] != cur_t:
        rebal.append(cur_t)
    panel = build_etf_panel(adj, ret, PRIOR_ETF_UNIVERSE, rebal)
    cur_m = panel[-1]
    cols, vols, X_cur = cur_m["cols"], cur_m["vols"], cur_m["X"]
    if not cols:
        return {}, []

    model = fit_residual_ridge(panel[:-1], cur_t, p)
    scores = blend_prior_ml_scores(X_cur, model, ml_weight=p.ml_weight)
    weights = select_prior_etf_weights(PRIOR_ETF_UNIVERSE, cols, vols, scores, current_symbols, p)
    ranked = sorted([(PRIOR_ETF_UNIVERSE[cols[i]], float(scores[i])) for i in range(len(cols))], key=lambda x: (-x[1], x[0]))
    return weights, ranked
