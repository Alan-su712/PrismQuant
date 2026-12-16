"""顶级私募核心数学核（CSCV/PBO + HRP + 因果截面正交化 + 因果 Meta-Labeling）对抗与因果测试。"""

from __future__ import annotations

import math

import numpy as np
import pytest

from quant_system.research_os.institutional_math import (
    causal_cross_sectional_orthogonalize,
    compute_cscv_pbo_and_cpcv,
    compute_hrp_weights,
    fit_predict_causal_meta_sizer,
)


# ---------------------------------------------------------------------------
# 1. CSCV / PBO + CPCV (Purge & Embargo)
# ---------------------------------------------------------------------------


def test_cscv_pbo_pure_noise_vs_strong_drift() -> None:
    """随机零均值噪声策略池应高 PBO，真强正漂移策略应显著低 PBO。"""
    rng = np.random.default_rng(20260401)
    t_len, n_strats = 640, 16

    # 纯 i.i.d. 零均值高斯噪声策略矩阵（无真实 alpha，样本内选优纯属过拟合）
    noise_mat = rng.normal(loc=0.0, scale=0.01, size=(t_len, n_strats))
    res_noise = compute_cscv_pbo_and_cpcv(
        noise_mat,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
        periods_per_year=252.0,
    )
    assert res_noise["ok"] is True
    assert res_noise["n_blocks"] == 8
    assert res_noise["n_combinations"] == math.comb(8, 4) == 70
    assert res_noise["purge_bars"] == 5
    assert res_noise["embargo_bars"] == 5
    assert res_noise["pbo_pct"] == round(res_noise["pbo"] * 100.0, 2)
    assert res_noise["oos_sharpe_p05"] <= res_noise["oos_sharpe_median"]
    assert 0.0 <= res_noise["oos_positive_path_ratio"] <= 1.0
    assert math.isfinite(res_noise["is_vs_oos_degradation_slope"])
    # 零均值纯噪声下，IS 冠军在 OOS 落于中位以下的概率约 0.5（触发 HIGH_OVERFIT_RISK）
    assert res_noise["pbo"] > 0.45
    assert res_noise["verdict"] == "HIGH_OVERFIT_RISK"

    # 强正漂移真信号策略（第 0 列显著正均值，其余列为纯噪声）
    drift_mat = noise_mat.copy()
    drift_mat[:, 0] = rng.normal(loc=0.0028, scale=0.008, size=t_len)
    res_drift = compute_cscv_pbo_and_cpcv(
        drift_mat,
        n_blocks=8,
        purge_bars=5,
        embargo_bars=5,
        periods_per_year=252.0,
    )
    assert res_drift["ok"] is True
    assert res_drift["pbo"] <= 0.15
    assert res_drift["pbo"] < res_noise["pbo"] - 0.25
    assert res_drift["verdict"] == "ROBUST_LOW_PBO"
    assert res_drift["logit_median"] > 0.0
    assert res_drift["oos_sharpe_median"] > 1.5
    assert res_drift["oos_positive_path_ratio"] >= 0.95


def test_cscv_pbo_purge_and_embargo_boundary_isolation() -> None:
    """验证训练/测试交界处的 purge_bars 与 embargo_bars 精确剔除与防泄漏效果。"""
    rng = np.random.default_rng(77)
    t_len, n_strats = 400, 6
    n_blocks = 8  # 每块精确 50 根: [0,50), [50,100), ..., [350,400)
    purge_bars = 6
    embargo_bars = 5

    # 策略 1 为温和稳健正收益，其余策略为零均值噪声
    base = rng.normal(0.0, 0.01, size=(t_len, n_strats))
    base[:, 1] = rng.normal(0.0012, 0.008, size=t_len)

    # 验证理论解析恒等式：S 块中所有 C(S, S/2) 划分的平均被剔除训练 bar 数精确等于 (S / 4) * (purge + embargo)
    res_clean = compute_cscv_pbo_and_cpcv(
        base,
        n_blocks=n_blocks,
        purge_bars=purge_bars,
        embargo_bars=embargo_bars,
    )
    assert res_clean["ok"] is True
    expected_avg_excluded = (n_blocks / 4.0) * (purge_bars + embargo_bars)
    assert res_clean["avg_excluded_train_bars"] == pytest.approx(expected_avg_excluded, abs=1e-6)

    # 独立检验仅 purge 与仅 embargo 的剔除计数解析公式
    res_purge_only = compute_cscv_pbo_and_cpcv(base, n_blocks=n_blocks, purge_bars=purge_bars, embargo_bars=0)
    res_embargo_only = compute_cscv_pbo_and_cpcv(base, n_blocks=n_blocks, purge_bars=0, embargo_bars=embargo_bars)
    assert res_purge_only["avg_excluded_train_bars"] == pytest.approx((n_blocks / 4.0) * purge_bars, abs=1e-6)
    assert res_embargo_only["avg_excluded_train_bars"] == pytest.approx((n_blocks / 4.0) * embargo_bars, abs=1e-6)

    # 构造仅针对交界处泄漏的对抗测试：
    # 用 S=4（4 块 [0,100), [100,200), [200,300), [300,400)），在相邻块交界内部仅把策略 0 涂上极大尖刺
    # 而在非边界处策略 0 显著为负收益；当某块与测试块相邻时，purge/embargo 将彻底剥离这些边界尖刺。
    s4_mat = rng.normal(0.0, 0.01, size=(400, 4))
    s4_mat[:, 0] = rng.normal(-0.0015, 0.008, size=400)  # 真实表现最差
    s4_mat[:, 1] = rng.normal(0.0015, 0.008, size=400)  # 真实最优
    # 在所有相邻块交界点 (100, 200, 300) 的左 5 根（尾部 purge 区）与右 5 根（头部 embargo 区）注入泄漏尖刺
    for boundary in (100, 200, 300):
        s4_mat[boundary - 5 : boundary, 0] = 0.09
        s4_mat[boundary : boundary + 5, 0] = 0.09

    res_no_guard = compute_cscv_pbo_and_cpcv(s4_mat, n_blocks=4, purge_bars=0, embargo_bars=0)
    res_guarded = compute_cscv_pbo_and_cpcv(s4_mat, n_blocks=4, purge_bars=5, embargo_bars=5)
    assert res_no_guard["ok"] is True and res_guarded["ok"] is True
    assert res_no_guard["avg_excluded_train_bars"] == 0.0
    assert res_guarded["avg_excluded_train_bars"] == pytest.approx(10.0, abs=1e-6)
    # 启用 purge=5 & embargo=5 后，交界处虚假尖刺被隔离，结果必然与无防护口径明显分离
    assert (
        res_guarded["oos_sharpe_median"] != res_no_guard["oos_sharpe_median"]
        or res_guarded["is_vs_oos_degradation_slope"] != res_no_guard["is_vs_oos_degradation_slope"]
    )


def test_cscv_pbo_auto_downgrade_and_invalid_inputs() -> None:
    """测试块数自动降级（8 -> 6 -> 4）、边界无效输入、全平局与 NaN 安全处理。"""
    rng = np.random.default_rng(123)

    # M == 1 必须安全返回 ok=False
    bad_m = compute_cscv_pbo_and_cpcv(rng.normal(0.0, 0.01, size=(200, 1)))
    assert bad_m["ok"] is False
    assert "error" in bad_m

    # T 太短无法切分 4 块
    bad_t = compute_cscv_pbo_and_cpcv(rng.normal(0.0, 0.01, size=(50, 4)))
    assert bad_t["ok"] is False

    # T=140, purge=5, embargo=5 -> min_block_len=20 -> 140//8=17 < 20, 140//6=23 >= 20 -> 降至 6
    res_6 = compute_cscv_pbo_and_cpcv(rng.normal(0.0, 0.01, size=(140, 5)), n_blocks=8, purge_bars=5, embargo_bars=5)
    assert res_6["ok"] is True
    assert res_6["n_blocks"] == 6
    assert res_6["n_combinations"] == math.comb(6, 3) == 20

    # T=90 -> 90//6=15 < 20, 90//4=22 >= 20 -> 降至 4
    res_4 = compute_cscv_pbo_and_cpcv(rng.normal(0.0, 0.01, size=(90, 5)), n_blocks=8, purge_bars=5, embargo_bars=5)
    assert res_4["ok"] is True
    assert res_4["n_blocks"] == 4
    assert res_4["n_combinations"] == math.comb(4, 2) == 6

    # 全平局矩阵：平局中位相对秩严格为 0.5 -> logit == 0.0 -> 无 NaN/Inf
    identical_col = rng.normal(0.0005, 0.01, size=(200, 1))
    tied_mat = np.repeat(identical_col, 4, axis=1)
    tied_mat[10, 0] = np.nan
    tied_mat[10, 1] = np.nan
    tied_mat[10, 2] = np.nan
    tied_mat[10, 3] = np.nan
    res_tied = compute_cscv_pbo_and_cpcv(tied_mat, n_blocks=8, purge_bars=5, embargo_bars=5)
    assert res_tied["ok"] is True
    assert res_tied["logit_median"] == pytest.approx(0.0, abs=1e-12)
    assert res_tied["pbo"] == 0.0


# ---------------------------------------------------------------------------
# 2. HRP (Hierarchical Risk Parity, Zero Matrix Inversion)
# ---------------------------------------------------------------------------


def test_hrp_correlated_cluster_vs_low_corr_asset() -> None:
    """3 个高度相关同波动资产 + 1 个低相关同波动资产：HRP 应压缩高相关簇权重、提升独立资产权重。"""
    rng = np.random.default_rng(2026)
    t_len = 300
    common_factor = rng.normal(0.0, 0.015, size=t_len)
    # 资产 0, 1, 2 相关性约 0.96，资产 3 完全独立且与前三者同波动率
    a0 = 0.98 * common_factor + rng.normal(0.0, 0.003, size=t_len)
    a1 = 0.98 * common_factor + rng.normal(0.0, 0.003, size=t_len)
    a2 = 0.98 * common_factor + rng.normal(0.0, 0.003, size=t_len)
    a3 = rng.normal(0.0, 0.015, size=t_len)
    rets = np.column_stack([a0, a1, a2, a3])

    # 宽松上限下验证 HRP 原生风险平衡属性
    res_free = compute_hrp_weights(rets, linkage_method="ward", min_weight=0.0, max_weight=0.60)
    w = res_free["weights"]
    assert isinstance(w, np.ndarray)
    assert w.shape == (4,)
    assert np.all(np.isfinite(w))
    assert np.all(w >= 0.0)
    assert float(np.sum(w)) == pytest.approx(1.0, abs=1e-12)
    # 独立资产 3 必须被聚类在边缘（首或尾），且其权重显著高于 3 个高相关资产均值
    order = res_free["cluster_order"]
    assert sorted(order) == [0, 1, 2, 3]
    assert order[0] == 3 or order[-1] == 3
    assert w[3] > float(np.mean(w[:3])) + 0.05
    assert float(np.sum(w[:3])) < 0.72  # 相比等权 0.75 明显压降相关簇风险集中
    assert res_free["effective_n"] == pytest.approx(1.0 / float(np.sum(w * w)), abs=1e-12)
    assert res_free["max_weight_actual"] == pytest.approx(float(np.max(w)), abs=1e-12)
    assert 0.0 < res_free["max_cluster_concentration"] < 0.75

    # 默认 max_weight=0.35 约束下验证严格封顶与归一
    res_capped = compute_hrp_weights(rets, linkage_method="ward", min_weight=0.0, max_weight=0.35)
    wc = res_capped["weights"]
    assert float(np.sum(wc)) == pytest.approx(1.0, abs=1e-12)
    assert float(np.max(wc)) <= 0.35 + 1e-12
    assert res_capped["max_weight_actual"] <= 0.35 + 1e-12


def test_hrp_edge_cases_zero_var_nan_high_dim_and_infeasible_cap() -> None:
    """测试 N==0/N==1、NaN/常量列防除零、小样本高维正定收缩及不可行上限自动放宽。"""
    rng = np.random.default_rng(99)

    with pytest.raises(ValueError):
        compute_hrp_weights(np.empty((50, 0)))

    res_one = compute_hrp_weights(rng.normal(0.0, 0.01, size=(60, 1)))
    assert np.allclose(res_one["weights"], [1.0])
    assert res_one["effective_n"] == pytest.approx(1.0)
    assert res_one["cluster_order"] == [0]
    assert res_one["max_cluster_concentration"] == pytest.approx(1.0)

    # 含常量列、偶发 NaN 与 Inf：零 NaN 输出且常量列绝不霸占 100% 权重
    dirty = rng.normal(0.0, 0.015, size=(60, 5))
    dirty[:, 2] = 0.0  # 停牌零方差列
    dirty[5, 0] = np.nan
    dirty[12, 1] = np.inf
    res_dirty = compute_hrp_weights(dirty, max_weight=0.35)
    wd = res_dirty["weights"]
    assert np.all(np.isfinite(wd))
    assert float(np.sum(wd)) == pytest.approx(1.0, abs=1e-12)
    assert np.all(wd >= 0.0)
    assert wd[2] <= 0.35 + 1e-12

    # 高维小样本 (T=18 < N=25)：Ledoit-Wolf 风格对角收缩保障无奇异崩溃
    high_dim = rng.normal(0.0, 0.02, size=(18, 25))
    res_hd = compute_hrp_weights(high_dim, min_weight=0.01, max_weight=0.15)
    wh = res_hd["weights"]
    assert np.all(np.isfinite(wh))
    assert float(np.sum(wh)) == pytest.approx(1.0, abs=1e-12)
    assert float(np.min(wh)) >= 0.01 - 1e-12
    assert float(np.max(wh)) <= 0.15 + 1e-12

    # max_weight * N < 1.0 (N=2, max_weight=0.35) -> 自动放宽至 0.5 保证可行
    res_relax = compute_hrp_weights(rng.normal(0.0, 0.01, size=(60, 2)), max_weight=0.35)
    wr = res_relax["weights"]
    assert float(np.sum(wr)) == pytest.approx(1.0, abs=1e-12)
    assert np.allclose(wr, [0.5, 0.5], atol=1e-12)


# ---------------------------------------------------------------------------
# 3. 逐期因果截面正交化
# ---------------------------------------------------------------------------


def test_orthogonalize_decorrelates_and_handles_collinearity_and_nans() -> None:
    """验证高相关因子经逐期截面正交化后截面相关性归零、零均值单位方差且共线退化为 0。"""
    rng = np.random.default_rng(202605)
    t_len, n_assets = 60, 25
    f0 = rng.normal(0.0, 1.0, size=(t_len, n_assets))
    f1 = 0.85 * f0 + rng.normal(0.0, 0.4, size=(t_len, n_assets))
    f2 = 0.50 * f0 + 0.60 * f1 + rng.normal(0.0, 0.35, size=(t_len, n_assets))

    # 模拟未上市资产 NaN
    for mat in (f0, f1, f2):
        mat[:15, :3] = np.nan

    res = causal_cross_sectional_orthogonalize([f0, f1, f2], standardize=True)
    out = res["factors"]
    assert len(out) == 3
    assert res["mean_abs_corr_before"] > 0.65
    assert res["mean_abs_corr_after"] < 1e-10

    for k in range(3):
        assert out[k].shape == (t_len, n_assets)
        assert np.all(np.isnan(out[k][:15, :3]))
        for t in range(t_len):
            valid = np.isfinite(out[k][t])
            vals = out[k][t, valid]
            assert float(np.mean(vals)) == pytest.approx(0.0, abs=1e-10)
            assert float(np.std(vals, ddof=0)) == pytest.approx(1.0, abs=1e-10)

    # 完全共线因子必须安全退化为全 0.0，绝不把 1e-16 浮点误差放大成随机噪声
    f_exact_collinear = 2.5 * f0 - 1.3
    res_col = causal_cross_sectional_orthogonalize([f0, f_exact_collinear], standardize=True)
    q1 = res_col["factors"][1]
    assert np.allclose(q1[np.isfinite(q1)], 0.0, atol=1e-12)
    assert res_col["mean_abs_corr_after"] < 1e-12


def test_orthogonalize_causal_future_tamper_bit_exact() -> None:
    """未来篡改测试：剧烈篡改 t >= cut 的因子矩阵后，t < cut 的输出必须逐位完全不变。"""
    rng = np.random.default_rng(314159)
    t_len, n_assets, cut = 80, 20, 45
    f0 = rng.normal(0.0, 1.0, size=(t_len, n_assets))
    f1 = 0.7 * f0 + rng.normal(0.0, 0.5, size=(t_len, n_assets))
    f2 = -0.4 * f0 + 0.6 * f1 + rng.normal(0.0, 0.5, size=(t_len, n_assets))

    base_out = causal_cross_sectional_orthogonalize([f0, f1, f2], standardize=True)["factors"]

    f0_t, f1_t, f2_t = f0.copy(), f1.copy(), f2.copy()
    f0_t[cut:] = -999.0 * f0_t[cut:] + rng.normal(50.0, 25.0, size=(t_len - cut, n_assets))
    f1_t[cut:] = np.nan
    f2_t[cut:] = 12345.0

    tampered_out = causal_cross_sectional_orthogonalize([f0_t, f1_t, f2_t], standardize=True)["factors"]
    for k in range(3):
        assert np.array_equal(base_out[k][:cut], tampered_out[k][:cut], equal_nan=True)


# ---------------------------------------------------------------------------
# 4. 因果 Meta-Labeling（元标签下注缩放）
# ---------------------------------------------------------------------------


def test_meta_sizer_causal_future_tamper_and_embargo_boundary() -> None:
    """未来篡改测试：不仅 t >= cut 篡改逐位不变，连 embargo 禁区内的 forward_returns 篡改也不得影响 t <= cut。"""
    rng = np.random.default_rng(202606)
    t_len = 360
    horizon = 2
    embargo = 5
    lag = horizon + embargo  # 7
    cut = 250

    primary = rng.choice([-1.0, 0.0, 1.0], size=t_len, p=[0.4, 0.15, 0.45])
    feats = rng.normal(0.0, 1.0, size=(t_len, 3))
    # 当 feats[:, 0] > 0 时主信号高胜率，否则低胜率
    win_prob = 1.0 / (1.0 + np.exp(-2.2 * feats[:, 0]))
    wins = rng.uniform(0.0, 1.0, size=t_len) < win_prob
    fwd = np.where(primary != 0.0, np.where(wins, np.sign(primary) * 0.015, -np.sign(primary) * 0.015), 0.0)

    base_res = fit_predict_causal_meta_sizer(
        primary,
        feats,
        fwd,
        horizon_bars=horizon,
        embargo_bars=embargo,
        min_train_obs=80,
        refit_step=15,
        c_reg=0.5,
        min_bet_size=0.15,
    )
    assert base_res["n_refits"] >= 5

    # (A) 篡改 t >= cut 的全部未来信号、特征与收益 -> t < cut 必须 bit-for-bit 逐位不变
    primary_a = primary.copy()
    feats_a = feats.copy()
    fwd_a = fwd.copy()
    primary_a[cut:] = -primary_a[cut:]
    feats_a[cut:] = feats_a[cut:] * -50.0 + 100.0
    fwd_a[cut:] = -fwd_a[cut:] * 20.0

    res_a = fit_predict_causal_meta_sizer(
        primary_a,
        feats_a,
        fwd_a,
        horizon_bars=horizon,
        embargo_bars=embargo,
        min_train_obs=80,
        refit_step=15,
        c_reg=0.5,
        min_bet_size=0.15,
    )
    assert np.array_equal(base_res["bet_sizes"][:cut], res_a["bet_sizes"][:cut])
    assert np.array_equal(base_res["probs"][:cut], res_a["probs"][:cut])

    # (B) 严格检验 embargo 边界：在 s >= cut - lag + 1 处篡改 forward_returns（未越过 t=cut，但处于禁区）
    # 对任意 t <= cut，s_max = t - lag <= cut - lag，故 t <= cut 的全部输出仍必须逐位不变！
    fwd_b = fwd.copy()
    fwd_b[cut - lag + 1 :] = -fwd_b[cut - lag + 1 :] * 50.0
    res_b = fit_predict_causal_meta_sizer(
        primary,
        feats,
        fwd_b,
        horizon_bars=horizon,
        embargo_bars=embargo,
        min_train_obs=80,
        refit_step=15,
        c_reg=0.5,
        min_bet_size=0.15,
    )
    assert np.array_equal(base_res["bet_sizes"][: cut + 1], res_b["bet_sizes"][: cut + 1])
    assert np.array_equal(base_res["probs"][: cut + 1], res_b["probs"][: cut + 1])


def test_meta_sizer_no_sign_flip_regime_sizing_and_edges() -> None:
    """验证零翻转一阶方向、顺风/逆风缩放区分度、暖身中性值及单一类别/NaN 安全退化。"""
    rng = np.random.default_rng(42)
    t_len = 420
    min_bet = 0.15

    primary = rng.choice([-1.0, 0.0, 1.0], size=t_len, p=[0.42, 0.16, 0.42])
    feats = rng.normal(0.0, 1.0, size=(t_len, 2))
    win_prob = 1.0 / (1.0 + np.exp(-3.0 * feats[:, 0]))
    wins = rng.uniform(0.0, 1.0, size=t_len) < win_prob
    fwd = np.where(primary != 0.0, np.where(wins, np.sign(primary) * 0.01, -np.sign(primary) * 0.01), 0.0)

    res = fit_predict_causal_meta_sizer(
        primary,
        feats,
        fwd,
        horizon_bars=1,
        embargo_bars=5,
        min_train_obs=100,
        refit_step=20,
        c_reg=0.5,
        min_bet_size=min_bet,
    )
    bets = res["bet_sizes"]
    probs = res["probs"]

    assert bets.shape == (t_len,)
    assert probs.shape == (t_len,)
    assert np.all(np.isfinite(bets))
    assert np.all(np.isfinite(probs))
    assert np.all((probs >= 0.0) & (probs <= 1.0))

    # 永不翻转为负且绝不篡改一阶信号方向
    zero_mask = primary == 0.0
    active_mask = primary != 0.0
    assert np.all(bets[zero_mask] == 0.0)
    assert np.all((bets[active_mask] >= min_bet - 1e-12) & (bets[active_mask] <= 1.0 + 1e-12))
    sized_signal = primary * bets
    assert np.array_equal(np.sign(sized_signal), np.sign(primary))

    # 暖身期（前 80 根肯定 < min_train_obs=100）活跃信号保持中性 1.0
    early_active = active_mask[:80]
    assert np.all(bets[:80][early_active] == 1.0)
    assert np.all(probs[:80][early_active] == 1.0)

    # 训练成熟后，顺风状态下注尺度显著大于逆风状态
    post = np.arange(t_len) >= 200
    favorable = post & active_mask & (feats[:, 0] > 0.7)
    adverse = post & active_mask & (feats[:, 0] < -0.7)
    assert int(np.sum(favorable)) >= 15 and int(np.sum(adverse)) >= 15
    assert float(np.mean(bets[favorable])) > float(np.mean(bets[adverse])) + 0.30
    assert res["n_refits"] >= 5
    assert 0.0 < res["active_ratio"] < 1.0
    assert min_bet <= res["avg_bet_size"] <= 1.0

    # 单一类别（全胜）与特征含 NaN：不崩溃、保持中性、零 NaN
    all_win_fwd = np.sign(primary) * 0.01
    feats_nan = feats.copy()
    feats_nan[210, 0] = np.nan
    res_single = fit_predict_causal_meta_sizer(
        primary,
        feats_nan,
        all_win_fwd,
        min_train_obs=50,
        refit_step=10,
    )
    assert res_single["n_refits"] == 0
    assert np.all(res_single["bet_sizes"][active_mask] == 1.0)
    assert np.all(res_single["probs"][active_mask] == 1.0)
    assert np.all(res_single["bet_sizes"][zero_mask] == 0.0)
