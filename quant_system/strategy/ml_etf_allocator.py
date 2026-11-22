"""H15 23 只美股 ETF 严格因果 ML 元配置器（Ridge + HGBDT + 逆波动率加权）。

所有函数只读取行索引 `t` 及之前的数据，重训严格清洗 `label_end_idx <= refit_t`。
对应研究登记：docs/research/H15_ml_etf_allocator_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from quant_system.calendar import ET
from quant_system.data.bars import Bar
from quant_system.strategy.pit_ml_features import rank_normalize_1d, rank_normalize_cs
from quant_system.strategy.us_industry_momentum import INDUSTRY_UNIVERSE

ML_ETF_UNIVERSE: tuple[str, ...] = INDUSTRY_UNIVERSE + ("SPY", "QQQ", "IWM")
ETF_FEATURE_NAMES: tuple[str, ...] = (
    "ret_1m", "ret_3m", "ret_6m_1m", "ret_12m_1m", "high_52w",
    "vol_21d", "vol_63d", "vol_ratio", "beta_252d_vs_SPY", "fip_12m",
)
MIN_DAILY_BARS = 253


@dataclass(frozen=True)
class EtfMlParams:
    top_k: int = 3
    keep_rank: int = 5
    ridge_alpha: float = 500.0
    max_depth: int = 2
    max_leaf_nodes: int = 5
    min_samples_leaf: int = 50
    learning_rate: float = 0.03
    max_iter: int = 80
    l2_reg: float = 10.0
    seed: int = 20261204
    equal_weight: bool = False
    linear_only: bool = False


def compute_etf_features(
    adj: np.ndarray,
    symbols: tuple[str, ...] | list[str],
    t: int,
) -> tuple[list[int], np.ndarray, np.ndarray]:
    """在索引 t 只读取 adj[:t+1]，返回 (合格列索引, 63日波动率, 截面秩标准化特征)。"""
    if t < 252 or "SPY" not in symbols:
        return [], np.zeros(0), np.zeros((0, len(ETF_FEATURE_NAMES)))
    spy_col = list(symbols).index("SPY")
    a_full = np.asarray(adj, dtype=float)[: t + 1]
    spy_a = a_full[t - 252 : t + 1, spy_col]
    if not np.all(np.isfinite(spy_a) & (spy_a > 0)):
        return [], np.zeros(0), np.zeros((0, len(ETF_FEATURE_NAMES)))

    win = a_full[t - 252 : t + 1]
    elig_cols = [c for c in range(len(symbols)) if np.all(np.isfinite(win[:, c]) & (win[:, c] > 0))]
    if len(elig_cols) < 3:
        return [], np.zeros(0), np.zeros((0, len(ETF_FEATURE_NAMES)))

    a = win[:, elig_cols]  # (253, M)
    r = a[1:] / a[:-1] - 1.0  # (252, M)
    r_spy = spy_a[1:] / spy_a[:-1] - 1.0

    ret_1m = a[252] / a[231] - 1.0
    ret_3m = a[252] / a[189] - 1.0
    ret_6m_1m = a[231] / a[126] - 1.0
    ret_12m_1m = a[231] / a[0] - 1.0
    high_52w = a[252] / a[1:].max(axis=0)
    vol_21d = r[231:].std(axis=0, ddof=1)
    vol_63d = r[189:].std(axis=0, ddof=1)
    vol_252d = r.std(axis=0, ddof=1)
    vol_ratio = vol_21d / np.maximum(vol_252d, 1e-8)

    X_capm = np.column_stack([np.ones(len(r_spy)), r_spy])
    beta_252d = np.linalg.lstsq(X_capm, r, rcond=None)[0][1]
    r_skip = r[:231]
    fip_12m = -np.sign(ret_12m_1m) * ((r_skip < 0).mean(axis=0) - (r_skip > 0).mean(axis=0))

    raw = np.column_stack([
        ret_1m, ret_3m, ret_6m_1m, ret_12m_1m, high_52w,
        vol_21d, vol_63d, vol_ratio, beta_252d, fip_12m,
    ])
    return elig_cols, vol_63d, rank_normalize_cs(raw)


def build_etf_panel(adj: np.ndarray, ret: np.ndarray, symbols: tuple[str, ...], rebal_indices: list[int]) -> list[dict]:
    """为一组月末索引构造特征与 1 月前瞻标签（包含 label_end_idx 用于严格清洗）。"""
    panel: list[dict] = []
    for k, t in enumerate(rebal_indices):
        cols, vols, X = compute_etf_features(adj, symbols, t)
        y_rank: np.ndarray | None = None
        y_raw: np.ndarray | None = None
        label_end: int | None = None
        exec_start = t + 1
        if k + 1 < len(rebal_indices) and exec_start < ret.shape[0] and cols:
            end_i = rebal_indices[k + 1] + 1
            if end_i < ret.shape[0]:
                seg = ret[exec_start + 1 : end_i + 1][:, cols]
                y_raw = np.prod(1.0 + seg, axis=0) - 1.0
                y_rank = rank_normalize_1d(y_raw)
                label_end = end_i
        panel.append({
            "t": t, "exec": exec_start, "cols": cols, "vols": vols, "X": X,
            "y": y_rank, "y_raw": y_raw, "label_end_idx": label_end,
        })
    return panel


def fit_etf_models(X_train: np.ndarray, y_train: np.ndarray, params: EtfMlParams | None = None) -> tuple:
    p = params or EtfMlParams()
    ridge = Ridge(alpha=p.ridge_alpha)
    ridge.fit(X_train, y_train)
    if p.linear_only:
        return (ridge,)
    hgb = HistGradientBoostingRegressor(
        max_depth=p.max_depth,
        max_leaf_nodes=p.max_leaf_nodes,
        min_samples_leaf=p.min_samples_leaf,
        learning_rate=p.learning_rate,
        max_iter=p.max_iter,
        l2_regularization=p.l2_reg,
        random_state=p.seed,
    )
    hgb.fit(X_train, y_train)
    return (ridge, hgb)


def predict_etf_models(models: tuple, X_test: np.ndarray) -> np.ndarray:
    preds = [rank_normalize_1d(m.predict(X_test)) for m in models]
    return np.mean(preds, axis=0)


def select_etf_ml_weights(
    symbols: tuple[str, ...],
    cols: list[int],
    vols: np.ndarray,
    scores: np.ndarray,
    current_symbols: list[str] | tuple[str, ...],
    params: EtfMlParams | None = None,
) -> dict[str, float]:
    p = params or EtfMlParams()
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


def compute_ml_etf_weights_from_bars(
    bars_by_symbol: dict[str, list[Bar]],
    current_symbols: list[str] | tuple[str, ...],
    params: EtfMlParams | None = None,
) -> tuple[dict[str, float], list[tuple[str, float]]]:
    """在线运行辅助函数：对齐收盘价，数据足够时严格因果训练预测，不足时等权因子排序兜底。"""
    p = params or EtfMlParams()
    closes: dict[str, dict] = {}
    for sym in ML_ETF_UNIVERSE:
        by_date: dict = {}
        for b in sorted(bars_by_symbol.get(sym, []), key=lambda x: x.timestamp):
            if b.close > 0:
                by_date[b.timestamp.astimezone(ET).date()] = b.close
        if len(by_date) < MIN_DAILY_BARS:
            return {}, []
        closes[sym] = by_date
    common = set(closes[ML_ETF_UNIVERSE[0]])
    for s in ML_ETF_UNIVERSE[1:]:
        common &= set(closes[s])
    dates = sorted(common)
    if len(dates) < MIN_DAILY_BARS:
        return {}, []

    adj = np.array([[closes[s][d] for s in ML_ETF_UNIVERSE] for d in dates], dtype=float)
    ret = np.vstack([np.zeros((1, len(ML_ETF_UNIVERSE))), adj[1:] / adj[:-1] - 1.0])
    rebal = [i for i in range(252, len(dates) - 1) if (dates[i + 1].year, dates[i + 1].month) != (dates[i].year, dates[i].month)]
    cur_t = len(dates) - 1
    if not rebal or rebal[-1] != cur_t:
        rebal.append(cur_t)
    panel = build_etf_panel(adj, ret, ML_ETF_UNIVERSE, rebal)
    cur_m = panel[-1]
    cols, vols, X_cur = cur_m["cols"], cur_m["vols"], cur_m["X"]
    if not cols:
        return {}, []

    train = [
        m for m in panel[:-1]
        if m["y"] is not None and m["label_end_idx"] is not None and m["label_end_idx"] <= cur_t and len(m["cols"]) > 0
    ]
    if sum(len(m["y"]) for m in train) >= 100:
        Xtr = np.vstack([m["X"] for m in train])
        ytr = np.concatenate([m["y"] for m in train])
        models = fit_etf_models(Xtr, ytr, p)
        scores = predict_etf_models(models, X_cur)
    else:
        # 历史短于约 2 年（例如假行情演练仅 300 日）时的因果动量特征均分兜底
        scores = X_cur[:, :5].mean(axis=1)

    weights = select_etf_ml_weights(ML_ETF_UNIVERSE, cols, vols, scores, current_symbols, p)
    ranked = sorted([(ML_ETF_UNIVERSE[cols[i]], float(scores[i])) for i in range(len(cols))], key=lambda x: (-x[1], x[0]))
    return weights, ranked
