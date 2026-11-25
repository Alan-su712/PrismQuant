from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from quant_system.data.bars import Bar
from quant_system.strategy.ml_etf_allocator import (
    ETF_FEATURE_NAMES,
    ML_ETF_UNIVERSE,
    EtfMlParams,
    build_etf_panel,
    compute_etf_features,
    compute_ml_etf_weights_from_bars,
    fit_etf_models,
    predict_etf_models,
    select_etf_ml_weights,
)


def _adj(t=520, n=len(ML_ETF_UNIVERSE), seed=31):
    rng = np.random.default_rng(seed)
    return 100.0 * np.cumprod(1.0 + rng.normal(0.0004, 0.012, size=(t, n)), axis=0)


def test_etf_features_and_panel_have_zero_lookahead():
    a = _adj()
    cols1, v1, x1 = compute_etf_features(a, ML_ETF_UNIVERSE, 350)
    assert x1.shape == (len(ML_ETF_UNIVERSE), len(ETF_FEATURE_NAMES))
    a2 = a.copy()
    a2[351:] *= 5.0
    cols2, v2, x2 = compute_etf_features(a2, ML_ETF_UNIVERSE, 350)
    assert cols1 == cols2 and np.allclose(v1, v2) and np.allclose(x1, x2)

    ret = np.vstack([np.zeros((1, a.shape[1])), a[1:] / a[:-1] - 1.0])
    rebal = list(range(260, 500, 21))
    panel = build_etf_panel(a, ret, ML_ETF_UNIVERSE, rebal)
    cur_t = rebal[-2]
    assert all(m["label_end_idx"] <= cur_t for m in panel if m["t"] <= rebal[-4] and m["label_end_idx"] is not None)
    # 紧邻 cur_t 的上一个月末，其标签止于 cur_t+1，不得被当成 <= cur_t 的训练集
    assert panel[-3]["label_end_idx"] == cur_t + 1 > cur_t


def test_inverse_vol_weights_and_hysteresis():
    cols = [0, 1, 2, 3, 4]
    vols = np.array([0.40, 0.10, 0.20, 0.20, 0.20])
    scores = np.array([0.9, 0.8, 0.7, 0.6, 0.5])
    w = select_etf_ml_weights(ML_ETF_UNIVERSE, cols, vols, scores, [ML_ETF_UNIVERSE[4]], EtfMlParams(top_k=3, keep_rank=5))
    assert set(w) == {ML_ETF_UNIVERSE[4], ML_ETF_UNIVERSE[0], ML_ETF_UNIVERSE[1]}
    assert abs(sum(w.values()) - 1.0) < 1e-9
    # 低波动标的权重高于高波动标的
    assert w[ML_ETF_UNIVERSE[1]] > w[ML_ETF_UNIVERSE[0]]


def _bars(sym, n, drift, end_day):
    out, px = [], 100.0
    rng = np.random.default_rng(abs(hash(sym)) % 1000)
    for i in range(n):
        d = end_day - timedelta(days=n - i)
        px *= 1.0 + drift + rng.normal(0, 0.005)
        ts = datetime(d.year, d.month, d.day, 5, tzinfo=timezone.utc)
        out.append(Bar(sym, ts, px, px, px, px, 1.0))
    return out


def test_online_from_bars_short_and_long_history():
    end = datetime(2026, 1, 15, tzinfo=timezone.utc).date()
    bars_short = {s: _bars(s, 300, 0.0002 * (i + 1), end) for i, s in enumerate(ML_ETF_UNIVERSE)}
    w, ranked = compute_ml_etf_weights_from_bars(bars_short, [])
    assert len(w) == 3 and abs(sum(w.values()) - 1.0) < 1e-9 and len(ranked) == len(ML_ETF_UNIVERSE)

    # 长历史走真实 Ridge + HGBDT 拟合预测分支
    bars_long = {s: _bars(s, 620, 0.0002 * (i + 1), end) for i, s in enumerate(ML_ETF_UNIVERSE)}
    w2, _ = compute_ml_etf_weights_from_bars(bars_long, [])
    assert len(w2) == 3 and abs(sum(w2.values()) - 1.0) < 1e-9

    # Fit determinism
    X = np.random.default_rng(1).normal(size=(120, len(ETF_FEATURE_NAMES)))
    y = np.random.default_rng(2).normal(size=120)
    assert np.allclose(predict_etf_models(fit_etf_models(X, y), X), predict_etf_models(fit_etf_models(X, y), X))


def test_audit_uses_guard_and_no_holdout():
    src = Path("research/archive_audits/ml_etf_allocator_audit.py").read_text(encoding="utf-8")
    assert "ensure_parquet_max" in src
    code = "\n".join(l for l in src.splitlines() if not l.strip().startswith("#"))
    assert "holdout/" not in code.replace("绝不读取 holdout/", "").replace("没有打开 `holdout/`", "")


def test_params_are_registered_values():
    p = EtfMlParams()
    assert len(ML_ETF_UNIVERSE) == 23 and len(set(ML_ETF_UNIVERSE)) == 23
    assert (p.top_k, p.keep_rank, p.ridge_alpha, p.max_depth, p.min_samples_leaf, p.seed) == (
        3, 5, 500.0, 2, 50, 20261204
    )
