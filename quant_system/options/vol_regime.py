"""波动率曲面多因子特征提取与在线因果无监督 GMM 隐状态体制识别器。

特征完全严格因果（仅用 <= d 数据）：
1. log(VIX) — 隐含波动率水平
2. VIX / VIX3M — 波动率期限结构（正挂 < 1 vs 倒挂 > 1）
3. VVIX / 100 — 波动率的波动率（恐慌加速度）
4. VIX/100 - RV_20d — 隐含 vs 实际波动率风险溢价（VRP 缺口）
5. SPY 63 日收益率 — 中期权益趋势
6. HYG/IEF 63 日比值收益率 — 高收益债信用利差脉冲

所有数据严格通过 data_layer.guard 封死在 2024-12-31，绝不读取 holdout/。
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from datetime import date

import duckdb
import numpy as np
import pandas as pd
from sklearn.mixture import GaussianMixture

from quant_system.backtest.pit_momentum_audit import PRICES, SAMPLE_END
from quant_system.options.cboe_vol import load_cboe_vol_pre2025
from quant_system.paths import ROOT

sys.path.insert(0, str(ROOT / "research"))

VOL_LOAD_FROM = date(2007, 6, 1)
EVAL_BASE_DATE = date(2009, 12, 31)

REGIME_CALM_BULL = 0
REGIME_CAUTION = 1
REGIME_CRISIS = 2


@dataclass
class VolOptionsMarket:
    dates: pd.DatetimeIndex
    spy_close: np.ndarray
    qqq_close: np.ndarray
    spy_adj: np.ndarray
    qqq_adj: np.ndarray
    shy_adj: np.ndarray
    hyg_adj: np.ndarray
    ief_adj: np.ndarray
    r_spy: np.ndarray
    r_qqq: np.ndarray
    r_shy: np.ndarray
    vix: np.ndarray
    vix3m: np.ndarray
    vvix: np.ndarray
    rf_daily_ann: np.ndarray  # 严格因果的年化无风险利率估计（来自 SHY 过去 63 日年化）
    qqq_iv_mult: np.ndarray   # 严格因果的 QQQ/SPY 波动率比率（来自过去 63 日实际波动率比）
    s0: int
    end_idx: int


def load_vol_options_market() -> VolOptionsMarket:
    """加载 2007-06 至 2024-12-31 对齐的 SPY/QQQ/SHY/HYG/IEF 与 CBOE VIX/VIX3M/VVIX。"""
    from data_layer.guard import ensure_parquet_max

    ensure_parquet_max(PRICES, "date", SAMPLE_END)
    cboe = load_cboe_vol_pre2025()

    con = duckdb.connect()
    df = con.execute(
        """
        SELECT CAST(date AS DATE) AS d, ticker, median(adj_close) AS adj, median(close) AS close
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) >= CAST(? AS DATE) AND CAST(date AS DATE) <= CAST(? AS DATE)
          AND ticker IN ('SPY', 'QQQ', 'SHY', 'HYG', 'IEF')
        GROUP BY 1, 2
        """,
        [str(PRICES), VOL_LOAD_FROM.isoformat(), SAMPLE_END.isoformat()],
    ).df()
    con.close()

    df["d"] = pd.to_datetime(df["d"])
    dates = pd.DatetimeIndex(df.loc[df["ticker"] == "SPY", "d"].sort_values().unique())
    etfs = ["SPY", "QQQ", "SHY", "HYG", "IEF"]
    adj_p = df.pivot(index="d", columns="ticker", values="adj").reindex(index=dates, columns=etfs).ffill()
    cls_p = df.pivot(index="d", columns="ticker", values="close").reindex(index=dates, columns=["SPY", "QQQ"]).ffill()

    vix = cboe["vix"].reindex(dates).ffill().to_numpy(float)
    vix3m = cboe["vix3m"].reindex(dates).ffill().to_numpy(float)
    vvix = cboe["vvix"].reindex(dates).ffill().fillna(90.0).to_numpy(float)
    # Fallback where VIX3M early rows are missing
    vix3m = np.where(np.isfinite(vix3m) & (vix3m > 0), vix3m, vix)
    vvix = np.where(np.isfinite(vvix) & (vvix > 0), vvix, 90.0)

    def _rets(arr: np.ndarray) -> np.ndarray:
        r = np.zeros(len(arr), dtype=float)
        r[1:] = arr[1:] / arr[:-1] - 1.0
        return np.where(np.isfinite(r), r, 0.0)

    spy_adj = adj_p["SPY"].to_numpy(float)
    qqq_adj = adj_p["QQQ"].to_numpy(float)
    shy_adj = adj_p["SHY"].to_numpy(float)
    hyg_adj = adj_p["HYG"].to_numpy(float)
    ief_adj = adj_p["IEF"].to_numpy(float)
    r_spy = _rets(spy_adj)
    r_qqq = _rets(qqq_adj)
    r_shy = _rets(shy_adj)

    # Strictly causal risk-free rate from trailing 63d SHY annualized return, clipped [0.2%, 6.0%]
    shy_s = pd.Series(shy_adj)
    rf_raw = ((shy_s / shy_s.shift(63)) ** (252.0 / 63.0) - 1.0).fillna(0.015).to_numpy(float)
    rf_ann = np.clip(rf_raw, 0.002, 0.060)

    # Strictly causal QQQ vs SPY realized vol multiplier (trailing 63d), clipped [1.05, 1.45]
    rv_spy = pd.Series(r_spy).rolling(63, min_periods=20).std().to_numpy(float)
    rv_qqq = pd.Series(r_qqq).rolling(63, min_periods=20).std().to_numpy(float)
    with np.errstate(divide="ignore", invalid="ignore"):
        ratio = np.where(rv_spy > 1e-6, rv_qqq / rv_spy, 1.20)
    qqq_mult = np.clip(np.where(np.isfinite(ratio), ratio, 1.20), 1.05, 1.45)

    s0 = int(np.searchsorted(dates.values, np.datetime64(EVAL_BASE_DATE), side="right") - 1)
    end_idx = int(np.searchsorted(dates.values, np.datetime64(SAMPLE_END), side="right") - 1)
    return VolOptionsMarket(
        dates=dates,
        spy_close=cls_p["SPY"].to_numpy(float),
        qqq_close=cls_p["QQQ"].to_numpy(float),
        spy_adj=spy_adj, qqq_adj=qqq_adj, shy_adj=shy_adj,
        hyg_adj=hyg_adj, ief_adj=ief_adj,
        r_spy=r_spy, r_qqq=r_qqq, r_shy=r_shy,
        vix=vix, vix3m=vix3m, vvix=vvix,
        rf_daily_ann=rf_ann, qqq_iv_mult=qqq_mult,
        s0=s0, end_idx=end_idx,
    )


def compute_vol_surface_features(vm: VolOptionsMarket) -> np.ndarray:
    """构建 (N, 6) 严格因果波动率曲面 + 跨资产信用特征矩阵。"""
    n = len(vm.dates)
    log_vix = np.log(np.maximum(vm.vix, 5.0))
    term_ratio = np.clip(vm.vix / np.maximum(vm.vix3m, 5.0), 0.5, 2.0)
    vvix_scaled = np.clip(vm.vvix / 100.0, 0.5, 2.5)
    rv20 = pd.Series(vm.r_spy).rolling(20, min_periods=10).std().fillna(0.15 / np.sqrt(252.0)).to_numpy(float) * np.sqrt(252.0)
    vrp_spread = (vm.vix / 100.0) - rv20

    spy_s = pd.Series(vm.spy_adj)
    spy_ret_63 = (spy_s / spy_s.shift(63) - 1.0).fillna(0.0).to_numpy(float)

    cred_ratio = pd.Series(vm.hyg_adj / np.maximum(vm.ief_adj, 1e-6))
    cred_ret_63 = (cred_ratio / cred_ratio.shift(63) - 1.0).fillna(0.0).to_numpy(float)

    X = np.column_stack([log_vix, term_ratio, vvix_scaled, vrp_spread, spy_ret_63, cred_ret_63])
    return np.where(np.isfinite(X), X, 0.0)


def fit_predict_causal_gmm_regimes(
    vm: VolOptionsMarket,
    seed: int = 20261233,
    ema_alpha: float = 0.50,
) -> tuple[np.ndarray, np.ndarray, list[dict]]:
    """在线扩展窗口严格因果 3 状态高斯混合体制分类器（每半年重训，严格仅用 <= refit_t 数据）。

    返回 (regime_labels[N], regime_probs[N, 3], refit_logs)。
    """
    X = compute_vol_surface_features(vm)
    n = len(vm.dates)
    probs = np.zeros((n, 3), dtype=float)
    probs[:, REGIME_CAUTION] = 1.0
    labels = np.full(n, REGIME_CAUTION, dtype=int)
    refit_logs: list[dict] = []

    model: GaussianMixture | None = None
    mu: np.ndarray | None = None
    sd: np.ndarray | None = None
    order_map: np.ndarray = np.array([0, 1, 2], dtype=int)
    prev_prob = np.array([0.0, 1.0, 0.0], dtype=float)
    last_refit_ym: tuple[int, int] | None = None

    for d in range(vm.s0, vm.end_idx + 1):
        day = vm.dates[d]
        ym = (day.year, day.month)
        is_semiannual = (day.month in (6, 12)) and (d + 1 >= n or vm.dates[d + 1].month != day.month)
        if model is None or (is_semiannual and ym != last_refit_ym):
            # Train strictly on [63..d] (only past realized features!)
            X_tr = X[63: d + 1]
            mu = X_tr.mean(axis=0)
            sd = np.maximum(X_tr.std(axis=0), 1e-6)
            Z_tr = (X_tr - mu) / sd
            gmm = GaussianMixture(
                n_components=3, covariance_type="full",
                reg_covar=1e-3, n_init=5, max_iter=200, random_state=seed,
            )
            gmm.fit(Z_tr)
            # Strictly causal semantic ordering of the 3 clusters by stress score:
            # stress = mean(z_term_ratio) + 0.5 * mean(z_log_vix) - mean(z_spy_ret_63)
            centers = gmm.means_
            stress = centers[:, 1] + 0.5 * centers[:, 0] - centers[:, 4]
            sorted_idx = np.argsort(stress)  # 0=calm_bull, 1=caution, 2=crisis
            order_map = sorted_idx
            model = gmm
            last_refit_ym = ym
            refit_logs.append({
                "date": day.date().isoformat(),
                "n_train_days": int(len(X_tr)),
                "stress_scores": [float(stress[i]) for i in sorted_idx],
            })

        z_d = ((X[d] - mu) / sd).reshape(1, -1)
        raw_p = model.predict_proba(z_d)[0]
        ordered_p = np.array([raw_p[order_map[0]], raw_p[order_map[1]], raw_p[order_map[2]]], dtype=float)
        smooth_p = ema_alpha * ordered_p + (1.0 - ema_alpha) * prev_prob
        prev_prob = smooth_p
        probs[d] = smooth_p
        labels[d] = int(np.argmax(smooth_p))

    return labels, probs, refit_logs


def rule_based_vol_regime(vm: VolOptionsMarket) -> np.ndarray:
    """确定性零拟合波动率曲面三态体制：0=平静牛市, 1=谨慎震荡, 2=危机倒挂（严格 <= d）。"""
    n = len(vm.dates)
    sma200 = pd.Series(vm.spy_adj).rolling(200, min_periods=100).mean().to_numpy(float)
    reg = np.full(n, REGIME_CAUTION, dtype=int)
    for d in range(100, n):
        tr = vm.vix[d] / max(vm.vix3m[d], 5.0)
        above = vm.spy_adj[d] >= sma200[d]
        if tr >= 1.05 and (not above):
            reg[d] = REGIME_CRISIS
        elif tr < 1.00 and above and vm.vvix[d] < 110.0:
            reg[d] = REGIME_CALM_BULL
        else:
            reg[d] = REGIME_CAUTION
    return reg
