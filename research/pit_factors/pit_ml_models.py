"""严格因果滚动训练的机器学习横截面选股器与通用验证辅件（H12–H14 共用）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

import numpy as np
from scipy.stats import spearmanr
from sklearn.ensemble import ExtraTreesRegressor, HistGradientBoostingRegressor
from sklearn.linear_model import Ridge

from quant_system.backtest.pit_momentum_audit import Market, simulate, stats
from quant_system.strategy.pit_ml_features import (
    collect_purged_training,
    rank_normalize_1d,
    select_ml_weights,
)


@dataclass(frozen=True)
class MlPortfolioParams:
    top_k: int = 25
    keep_rank: int = 40
    weight_cap: float = 0.10
    min_dollar_volume: float = 20_000_000.0
    rolling_months: int | None = None
    equal_weight: bool = False
    ridge_alpha: float = 1000.0


def fit_ridge(X_train: np.ndarray, y_train: np.ndarray, alpha: float = 1000.0) -> Ridge:
    model = Ridge(alpha=alpha)
    model.fit(X_train, y_train)
    return model


def fit_hgbdt(X_train: np.ndarray, y_train: np.ndarray, seed: int = 20261202) -> HistGradientBoostingRegressor:
    model = HistGradientBoostingRegressor(
        max_depth=3,
        max_leaf_nodes=7,
        min_samples_leaf=200,
        learning_rate=0.03,
        max_iter=100,
        l2_regularization=10.0,
        random_state=seed,
    )
    model.fit(X_train, y_train)
    return model


def fit_extratrees(X_train: np.ndarray, y_train: np.ndarray, seed: int = 20261203) -> ExtraTreesRegressor:
    model = ExtraTreesRegressor(
        n_estimators=100,
        max_depth=6,
        min_samples_leaf=150,
        max_features=0.5,
        random_state=seed,
        n_jobs=-1,
    )
    model.fit(X_train, y_train)
    return model


def fit_ensemble_3(
    X_train: np.ndarray, y_train: np.ndarray, alpha: float = 1000.0, seed: int = 20261203
) -> tuple[Ridge, HistGradientBoostingRegressor, ExtraTreesRegressor]:
    return (
        fit_ridge(X_train, y_train, alpha=alpha),
        fit_hgbdt(X_train, y_train, seed=seed),
        fit_extratrees(X_train, y_train, seed=seed),
    )


def predict_ensemble_3(models: tuple, X_test: np.ndarray) -> np.ndarray:
    preds = [rank_normalize_1d(m.predict(X_test)) for m in models]
    return np.mean(preds, axis=0)


def walk_forward_predict(
    mkt: Market,
    panel: list[dict],
    fit_fn: Callable[[np.ndarray, np.ndarray], object],
    predict_fn: Callable[[object, np.ndarray], np.ndarray],
    refit_freq: str = "monthly",
    rolling_months: int | None = None,
) -> tuple[dict[int, np.ndarray], list[float]]:
    """严格按时间前推训练并生成每个评估月末（t >= mkt.s0）的样本外预测与 Rank IC。"""
    scores_by_t: dict[int, np.ndarray] = {}
    ics: list[float] = []
    cached = None
    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        need_fit = cached is None or refit_freq == "monthly" or (refit_freq == "annual" and mkt.dates[t].month == 12)
        if need_fit:
            Xtr, ytr = collect_purged_training(panel, t, rolling_months=rolling_months)
            if len(ytr) >= 100:
                cached = fit_fn(Xtr, ytr)
        if cached is None or len(m["cols"]) == 0:
            continue
        sc = predict_fn(cached, m["X"])
        scores_by_t[t] = sc
        if m["y_raw"] is not None and len(sc) >= 5:
            sc_arr = np.asarray(sc, dtype=float)
            y_arr = np.asarray(m["y_raw"], dtype=float)
            if (
                np.isfinite(sc_arr).sum() >= 2
                and np.isfinite(y_arr).sum() >= 2
                and np.nanstd(sc_arr) > 1e-12
                and np.nanstd(y_arr) > 1e-12
            ):
                ic = float(spearmanr(sc_arr, y_arr).statistic)
                if np.isfinite(ic):
                    ics.append(ic)
    return scores_by_t, ics


def backtest_ml_scores(
    mkt: Market,
    ret: np.ndarray,
    panel: list[dict],
    scores_by_t: dict[int, np.ndarray],
    params: MlPortfolioParams,
    bps: float,
    lag: int = 1,
) -> tuple[np.ndarray, list[dict]]:
    current: list[int] = []
    targets: list[tuple[int, dict[int, float]]] = []
    infos: list[dict] = []
    for m in panel:
        t = m["t"]
        if t < mkt.s0:
            continue
        exec_idx = t + lag
        if exec_idx > mkt.end_idx:
            continue
        sc = scores_by_t.get(t)
        cols, dvols = m["cols"], m["dvols"]
        elig = [(int(cols[i]), float(dvols[i])) for i in range(len(cols))]
        weights = (
            select_ml_weights(
                cols, dvols, sc, current,
                top_k=params.top_k, keep_rank=params.keep_rank,
                weight_cap=params.weight_cap, equal_weight=params.equal_weight,
            )
            if sc is not None and len(cols) > 0
            else {}
        )
        current = list(weights)
        targets.append((exec_idx, weights))
        infos.append({"exec": exec_idx, "eligible": elig, "chosen": list(weights)})
    return simulate(ret, targets, mkt.s0, mkt.end_idx, bps), infos


def permutation_test_ml(
    mkt: Market,
    ret: np.ndarray,
    infos: list[dict],
    params: MlPortfolioParams,
    real_sharpe: float,
    seed: int,
    n_bonf: int,
    n_perm: int = 500,
    bps: float = 5.0,
) -> dict:
    rng = np.random.default_rng(seed)
    sharpes = []
    for _ in range(n_perm):
        targets = []
        for info in infos:
            pool = info["eligible"]
            k = min(len(info["chosen"]), len(pool))
            if k == 0:
                targets.append((info["exec"], {}))
                continue
            pick = rng.choice(len(pool), size=k, replace=False)
            cols = np.array([pool[i][0] for i in pick], dtype=int)
            dvols = np.array([pool[i][1] for i in pick], dtype=float)
            dummy_scores = np.arange(k, 0, -1, dtype=float)
            w = select_ml_weights(
                cols, dvols, dummy_scores, [],
                top_k=k, keep_rank=k, weight_cap=params.weight_cap, equal_weight=params.equal_weight,
            )
            targets.append((info["exec"], w))
        sharpes.append(stats(simulate(ret, targets, mkt.s0, mkt.end_idx, bps))["sharpe"])
    arr = np.array(sharpes)
    p = float(((arr >= real_sharpe).sum() + 1) / (len(arr) + 1))
    return {
        "n": len(arr), "seed": seed, "p_value": p, "p_bonferroni": float(min(1.0, p * n_bonf)),
        "random_sharpe_mean": float(arr.mean()), "random_sharpe_p95": float(np.percentile(arr, 95)),
        "random_sharpe_max": float(arr.max()),
    }


def ic_summary(ics: list[float]) -> dict[str, float]:
    if not ics:
        return {"mean_ic": 0.0, "ic_std": 0.0, "icir": 0.0, "n_months": 0, "pct_positive": 0.0}
    arr = np.asarray(ics, dtype=float)
    std = float(arr.std(ddof=1)) if len(arr) > 1 else 0.0
    mean = float(arr.mean())
    return {
        "mean_ic": mean,
        "ic_std": std,
        "icir": float(mean / std) if std > 1e-12 else 0.0,
        "n_months": int(len(arr)),
        "pct_positive": float((arr > 0).mean()),
    }
