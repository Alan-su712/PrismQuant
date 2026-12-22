"""AlphaForge 科学严谨性铁血证伪测试套件（100% 离线、纯合成、临时目录隔离，绝不触碰 .runtime/）。

覆盖 6 大科学防线（21 个独立证伪用例）：
1. TestStrictCausalityPrefixInvariance：
   - cs_rank/cs_zscore/cs_demean/cs_winsorize/cs_neutralize 与跨模态特征 resid_ret_20/funding_carry_ir/oi_price_div/amihud_shock 前缀不变性（atol=1e-12）；
   - evaluate_panel_orthogonality_and_ic、diagnose_factor_autopsy、causal_vol_target_returns 严格前缀零前视；
   - 停牌 ~tradable_mask 零假排名、零假前向收益与美股域硬拒加密专属字段。
2. TestPureWhiteNoiseTypeIErrorBlock：
   - 多组纯 GBM 白噪声（真期望收益=0）送入完整 CADS + Autopsy + PurgedValidation -> False Discovery == 0；
   - 噪声公式写入 ast_graveyard，下轮 0 算力拦截同构换窗变体；账本持久化与 LLM 负面清单打通。
3. TestAntiDegeneracyFakeSharpeHunter：
   - 精确复刻 4 类本机假冠军（+0.13%/SR 3.23、+0.40%/SR 5.43、-13.1、8.0 截断上限），验证精准拦截码；
   - 模拟第 843 代脏 ai_evolution_ledger.json 副本自动退位并完整保留历史备份，Stage 6 硬拦截退化候选。
4. TestPlantedAlphaAutopsyAndOrthogonality：
   - 植入实验 A（摩擦致死救活）：6 bps 扣费净夏普为负 -> FRICTION_KILLED -> GP-2013 闭式 tau_gp（零网格）修复 -> 独立盲测 OOS 净夏普 > 0.8 且 additional_trials_cost >= 1.0 1:1 实计；
   - 植入实验 B（小截面 N=8 克隆拦截 & 正交真因子晋级）：0.94 相关克隆被拦截；独立正交真因子（|r| < 0.10, 残差 HAC |t| > 2.5）顺利晋级 elite。
5. TestPurgedCPCVAndPairedDM：
   - h=8 Purged+Embargo 切分训练与测试重叠标签交集严格为 set() + 2x 滑点压测；
   - 单候选 M=1 强制拼基准执行 M>=4 CPCV PBO 并拦截过拟合参数网格（PBO > 0.40）；
   - diebold_mariano_paired_test 拒绝随机扰动、放行真实校准优势；DSR + HLZ 多重检验单调性。
6. TestMultiSlotShadowArenaParity：
   - 3 槽位挑战者 + 基准槽同源报价步进、物理隔离、最弱槽淘汰、Ledoit-Wolf 稳健夏普差排行榜、人工审批硬锁；
   - 旧版 get_status() 字段 100% 向后兼容 + ResearchCentralDispatcher auto_shadow_sync 自动入驻影子竞技场。
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.research_os import ai_central_dispatcher, shadow_paper_bridge
from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
from quant_system.research_os.asymmetric_scheduler import (
    AsymmetricFactorScheduler,
    _compute_panel_forward_returns,
)
from quant_system.research_os.autopsy_synthesizer import (
    AutopsyGraveyard,
    canonical_ast_hash,
    derive_gp2013_closed_form_tau,
    diagnose_factor_autopsy,
)
from quant_system.research_os.data_warehouse import upsert_rich_bars
from quant_system.research_os.factor_lab import compile_and_eval_panel_factor
from quant_system.research_os.llm_analyst import propose_llm_factor_blueprints
from quant_system.research_os.panel_alpha_algebra import (
    CRYPTO_ONLY_PANEL_FIELDS,
    build_aligned_feature_panel,
    cs_demean_masked,
    cs_neutralize_masked,
    cs_rank_masked,
    cs_winsorize_masked,
    cs_zscore_masked,
    evaluate_panel_orthogonality_and_ic,
    verify_formula_prefix_invariance,
)
from quant_system.research_os.purged_validation import (
    causal_vol_target_returns,
    check_anti_degeneracy,
    diebold_mariano_paired_test,
    evaluate_cpcv_pbo_with_benchmarks,
    evaluate_multiple_testing_gate,
    evaluate_purged_walk_forward,
)
from quant_system.research_os.shadow_paper_bridge import ShadowPaperBridge

# ---------------------------------------------------------------------------
# 纯离线确定性合成面板构造器
# ---------------------------------------------------------------------------


def _make_gbm_panel(
    symbols: list[str],
    *,
    n_bars: int = 240,
    step_sec: int = 3600,
    seed: int = 202601,
    vol_per_bar: float = 0.012,
    include_derivatives: bool = True,
    suspension_slices: dict[str, list[tuple[int, int]]] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """构造纯零漂移 GBM 白噪声多标的面板（严格真期望收益 = 0）。"""
    rng = np.random.default_rng(seed)
    t0 = 1_730_000_000
    panel: dict[str, list[dict[str, Any]]] = {}
    susp = suspension_slices or {}

    for idx, sym in enumerate(symbols):
        px = 100.0 + idx * 17.0
        oi_val = 10_000.0 + idx * 1500.0
        rows: list[dict[str, Any]] = []
        sym_susp = susp.get(sym, [])
        for t in range(n_bars):
            is_halted = any(lo <= t < hi for lo, hi in sym_susp)
            if is_halted:
                # 偶数停牌窗口直接缺失 bar，奇数停牌窗口保留零成交量 bar，双重检验停牌隔离
                if t % 2 == 0:
                    continue
                rows.append({
                    "t": t0 + t * step_sec,
                    "o": px,
                    "h": px,
                    "l": px,
                    "c": px,
                    "v": 0.0,
                    "qv": 0.0,
                    "n": 0,
                    "tbv": 0.0,
                    "tbqv": 0.0,
                    "oi": oi_val if include_derivatives else 0.0,
                    "funding_rate": 0.0,
                })
                continue

            # 精确零均值对数收益率补偿 -0.5 * sigma^2，保证 E[S_{t+1}/S_t] == 1
            log_r = float(rng.normal(-0.5 * (vol_per_bar ** 2), vol_per_bar))
            o_px = px
            c_px = max(1.0, o_px * math.exp(log_r))
            span = abs(float(rng.normal(0.0, vol_per_bar * 0.4)))
            h_px = max(o_px, c_px) * (1.0 + span)
            l_px = min(o_px, c_px) * max(0.5, 1.0 - span)
            vol = float(rng.uniform(800.0, 4500.0))
            buy_p = float(np.clip(rng.normal(0.5, 0.09), 0.15, 0.85))
            oi_val = max(500.0, oi_val * math.exp(float(rng.normal(0.0, 0.015))))
            fr = float(rng.normal(0.0, 0.00025)) if include_derivatives else 0.0
            rows.append({
                "t": t0 + t * step_sec,
                "o": round(o_px, 6),
                "h": round(h_px, 6),
                "l": round(l_px, 6),
                "c": round(c_px, 6),
                "v": round(vol, 4),
                "qv": round(vol * c_px, 4),
                "n": int(rng.integers(40, 350)),
                "tbv": round(vol * buy_p, 4),
                "tbqv": round(vol * c_px * buy_p, 4),
                "oi": round(oi_val, 4) if include_derivatives else 0.0,
                "funding_rate": round(fr, 8),
            })
            px = c_px
        panel[sym] = rows
    return panel


def _simulate_dollar_neutral_ls_net_sharpe(
    factor_mat: np.ndarray,
    next_ret_mat: np.ndarray,
    tradable_mask: np.ndarray,
    *,
    fee_bps: float = 6.0,
    periods_per_year: float = 252.0,
) -> float:
    """对 2D 因子矩阵做严格因果美元中性多空组合净夏普回测（t 时刻信号交易 [t, t+1] 收益，扣双边换手费）。"""
    t_len, n_assets = factor_mat.shape
    fee_rate = float(fee_bps) * 1e-4
    prev_w = np.zeros(n_assets, dtype=np.float64)
    net_rets: list[float] = []

    for t in range(t_len):
        m = tradable_mask[t] & np.isfinite(factor_mat[t]) & np.isfinite(next_ret_mat[t])
        if int(np.sum(m)) < 4:
            if float(np.sum(np.abs(prev_w))) > 0.0:
                prev_w = np.zeros(n_assets, dtype=np.float64)
            continue
        vals = factor_mat[t, m]
        centered = vals - float(np.mean(vals))
        l1 = float(np.sum(np.abs(centered)))
        if l1 <= 1e-12:
            continue
        w = np.zeros(n_assets, dtype=np.float64)
        w[m] = centered / l1
        gross = float(np.dot(w[m], next_ret_mat[t, m]))
        turn = float(np.sum(np.abs(w - prev_w)))
        net_rets.append(gross - turn * fee_rate)
        prev_w = w

    arr = np.asarray(net_rets, dtype=np.float64)
    if arr.size < 10:
        return 0.0
    sd = float(np.std(arr, ddof=1))
    if sd <= 1e-12:
        return 0.0
    return float((float(np.mean(arr)) / sd) * math.sqrt(periods_per_year))


def _make_planted_friction_killed_panel(
    *,
    n_assets: int = 8,
    n_bars: int = 440,
    seed: int = 202611,
) -> tuple[dict[str, list[dict[str, Any]]], np.ndarray]:
    """构造植入实验 A 面板：潜在慢 Alpha 驱动收益，但观测信号叠加高频换手噪声致 6 bps 扣费净夏普为负。"""
    rng = np.random.default_rng(seed)
    syms = [f"A{i}USDT" for i in range(n_assets)]
    t0 = 1_735_000_000
    step_sec = 3600

    # 潜在慢速真实信号 s[t, i] ~ AR(1) (rho=0.93)，截面去均值
    s = np.zeros((n_bars, n_assets), dtype=np.float64)
    for t in range(1, n_bars):
        s[t] = 0.93 * s[t - 1] + rng.normal(0.0, 0.42, size=n_assets)
        s[t] -= np.mean(s[t])

    # 高频白噪声叠加使观测信号 AR(1) 降到 ~0.29 (< 0.70)，直接交易换手极高但在 6 bps 下亏钱
    hf_noise = rng.normal(0.0, 1.55, size=(n_bars, n_assets))
    obs_sig = s + hf_noise
    obs_sig -= np.mean(obs_sig, axis=1, keepdims=True)
    # 映射到合法 buy_ratio ∈ [0.11, 0.89]，使 orderflow_imbalance = 2*buy_ratio - 1 严格等于缩放后的 obs_sig
    ofi_target = np.clip(obs_sig / 4.5, -0.78, 0.78)

    # 下期收益由慢速真信号 s[t] 驱动（严格因果：close[t+1]/close[t]-1 依赖 s[t]，绝不前视）
    close = np.full((n_bars, n_assets), 100.0, dtype=np.float64)
    for t in range(n_bars - 1):
        ret_next = 0.00065 * s[t] + rng.normal(0.0, 0.0040, size=n_assets)
        ret_next = np.clip(ret_next, -0.08, 0.08)
        close[t + 1] = np.maximum(5.0, close[t] * (1.0 + ret_next))

    panel: dict[str, list[dict[str, Any]]] = {}
    for j, sym in enumerate(syms):
        rows: list[dict[str, Any]] = []
        for t in range(n_bars):
            c_px = float(close[t, j])
            o_px = float(close[t - 1, j]) if t > 0 else c_px
            h_px = max(o_px, c_px) * 1.003
            l_px = min(o_px, c_px) * 0.997
            vol = 2000.0 + float(rng.uniform(0.0, 600.0))
            buy_p = float(np.clip(0.5 * (1.0 + ofi_target[t, j]), 0.05, 0.95))
            rows.append({
                "t": t0 + t * step_sec,
                "o": round(o_px, 6),
                "h": round(h_px, 6),
                "l": round(l_px, 6),
                "c": round(c_px, 6),
                "v": round(vol, 4),
                "qv": round(vol * c_px, 4),
                "n": 180,
                "tbv": round(vol * buy_p, 4),
                "tbqv": round(vol * c_px * buy_p, 4),
                "oi": 15_000.0,
                "funding_rate": 0.0001,
            })
        panel[sym] = rows
    return panel, s


def _make_planted_orthogonal_n8_panel(
    *,
    n_bars: int = 260,
    seed: int = 202622,
) -> dict[str, list[dict[str, Any]]]:
    """构造植入实验 B（N=8 小截面）：真 Alpha1 + 0.94 相关克隆 + 独立正交真 Alpha2。"""
    rng = np.random.default_rng(seed)
    n_assets = 8
    syms = [f"EQ{i}" for i in range(n_assets)]
    t0 = 1_736_000_000
    step_sec = 3600

    # 构造逐期严格正交的两组截面向量的持久序列 alpha1, alpha2
    a1 = np.zeros((n_bars, n_assets), dtype=np.float64)
    a2 = np.zeros((n_bars, n_assets), dtype=np.float64)
    for t in range(1, n_bars):
        z1 = 0.85 * a1[t - 1] + rng.normal(0.0, 0.55, size=n_assets)
        z1 -= np.mean(z1)
        sd1 = float(np.std(z1)) or 1.0
        a1[t] = z1 / sd1

        z2 = 0.85 * a2[t - 1] + rng.normal(0.0, 0.55, size=n_assets)
        z2 -= np.mean(z2)
        # 严格正交化剥离 a1[t]，保证每期 corr(a1[t], a2[t]) == 0
        proj = float(np.dot(z2, a1[t]) / max(float(np.dot(a1[t], a1[t])), 1e-12))
        z2 = z2 - proj * a1[t]
        z2 -= np.mean(z2)
        sd2 = float(np.std(z2)) or 1.0
        a2[t] = z2 / sd2

    # 0.94 相关克隆信号（注入 trade_count 对数维度）
    clone_noise = rng.normal(0.0, 1.0, size=(n_bars, n_assets))
    clone_noise -= np.mean(clone_noise, axis=1, keepdims=True)
    for t in range(n_bars):
        proj = float(np.dot(clone_noise[t], a1[t]) / max(float(np.dot(a1[t], a1[t])), 1e-12))
        clone_noise[t] -= proj * a1[t]
        sd_n = float(np.std(clone_noise[t])) or 1.0
        clone_noise[t] /= sd_n
    clone_sig = 0.94 * a1 + math.sqrt(1.0 - 0.94 ** 2) * clone_noise

    # 前向收益同时由 alpha1 和 alpha2 独立正向驱动（1-bar 与 4-bar 均具备强正交残差显著性）
    close = np.full((n_bars, n_assets), 100.0, dtype=np.float64)
    for t in range(n_bars - 1):
        ret_next = 0.0042 * a1[t] + 0.0038 * a2[t] + rng.normal(0.0, 0.006, size=n_assets)
        ret_next = np.clip(ret_next, -0.07, 0.07)
        close[t + 1] = np.maximum(5.0, close[t] * (1.0 + ret_next))

    panel: dict[str, list[dict[str, Any]]] = {}
    for j, sym in enumerate(syms):
        rows: list[dict[str, Any]] = []
        for t in range(n_bars):
            c_px = float(close[t, j])
            o_px = float(close[t - 1, j]) if t > 0 else c_px
            h_px = max(o_px, c_px) * 1.003
            l_px = min(o_px, c_px) * 0.997
            # alpha1 -> buy_ratio/orderflow_imbalance；clone -> trade_count；alpha2 -> volume（横截面独立）
            buy_p = float(np.clip(0.5 + 0.16 * a1[t, j], 0.08, 0.92))
            vol = float(np.exp(8.0 + 0.45 * np.clip(a2[t, j], -2.5, 2.5)))
            tc = int(max(10, round(math.exp(5.2 + 0.50 * float(np.clip(clone_sig[t, j], -2.5, 2.5))))))
            rows.append({
                "t": t0 + t * step_sec,
                "o": round(o_px, 6),
                "h": round(h_px, 6),
                "l": round(l_px, 6),
                "c": round(c_px, 6),
                "v": round(vol, 4),
                "qv": round(vol * c_px, 4),
                "n": tc,
                "tbv": round(vol * buy_p, 4),
                "tbqv": round(vol * c_px * buy_p, 4),
            })
        panel[sym] = rows
    return panel


# ===========================================================================
# 1. TestStrictCausalityPrefixInvariance
# ===========================================================================


class TestStrictCausalityPrefixInvariance:
    """铁血前缀因果不变性、停牌零假值与美股/加密字段硬隔离检验。"""

    def test_cs_operators_and_cross_modal_fields_prefix_invariance(self) -> None:
        syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "AVAXUSDT", "LINKUSDT", "DOGEUSDT"]
        raw_panel = _make_gbm_panel(syms, n_bars=180, seed=101, include_derivatives=True)
        bundle = build_aligned_feature_panel(raw_panel, market="crypto", interval="1h")

        # 1) 验证 5 大横截面算子与 4 大跨模态特征表达式在 verify_formula_prefix_invariance 下 atol=1e-12 绝对不变
        formulas = [
            "cs_rank(resid_ret_20)",
            "cs_zscore(funding_carry_ir)",
            "cs_demean(oi_price_div)",
            "cs_winsorize(amihud_shock, 2.5)",
            "cs_neutralize(cs_zscore(resid_ret_20), cs_zscore(rv_14))",
        ]
        for fml in formulas:
            res = verify_formula_prefix_invariance(fml, bundle, check_points=(60, 120), atol=1e-12)
            assert res["passed"] is True, f"formula failed prefix invariance: {fml} -> {res}"
            assert res["max_abs_diff"] <= 1e-12

        # 2) 从最底层原始 K 线篡改 t > t0 为 1e7 / 1e-7 / NaN，重跑 build_aligned_feature_panel 校验跨模态字段前缀绝对不变
        t0 = 90
        t0_ts = bundle.timestamps[t0]
        for extreme_val in (1e7, 1e-7, float("nan")):
            mut_panel: dict[str, list[dict[str, Any]]] = {}
            for sym, rows in raw_panel.items():
                copied: list[dict[str, Any]] = []
                for r in rows:
                    rc = dict(r)
                    if int(rc["t"]) > t0_ts:
                        if math.isnan(extreme_val):
                            rc["c"] = float("nan")
                            rc["v"] = float("nan")
                            rc["oi"] = float("nan")
                            rc["funding_rate"] = float("nan")
                        else:
                            rc["c"] = extreme_val
                            rc["o"] = extreme_val
                            rc["h"] = extreme_val * 1.1
                            rc["l"] = extreme_val * 0.9
                            rc["v"] = extreme_val
                            rc["qv"] = extreme_val
                            rc["oi"] = extreme_val
                            rc["funding_rate"] = extreme_val * 1e-4
                    copied.append(rc)
                mut_panel[sym] = copied

            mut_bundle = build_aligned_feature_panel(mut_panel, market="crypto", interval="1h")
            for fn in ("resid_ret_20", "funding_carry_ir", "oi_price_div", "amihud_shock"):
                a = bundle.fields[fn][: t0 + 1]
                b = mut_bundle.fields[fn][: t0 + 1]
                assert np.allclose(a, b, rtol=0.0, atol=1e-12, equal_nan=True), (
                    f"cross-modal field {fn} leaked future perturbation {extreme_val}"
                )

    def test_evaluate_panel_orthogonality_and_ic_prefix_invariance(self) -> None:
        rng = np.random.default_rng(102)
        t_len, n_assets, h, t0 = 160, 8, 4, 90
        cand = rng.normal(0.0, 1.0, size=(t_len, n_assets))
        e1 = rng.normal(0.0, 1.0, size=(t_len, n_assets))
        e2 = rng.normal(0.0, 1.0, size=(t_len, n_assets))
        fwd = rng.normal(0.0, 0.015, size=(t_len, n_assets))
        tmask = np.ones((t_len, n_assets), dtype=bool)
        tmask[30:35, 2] = False

        base = evaluate_panel_orthogonality_and_ic(
            cand, [e1, e2], fwd, tradable_mask=tmask, horizon=h, rolling_window=40
        )

        for fill_val in (1e7, 1e-7, float("nan")):
            c_m = cand.copy()
            e1_m = e1.copy()
            e2_m = e2.copy()
            f_m = fwd.copy()
            c_m[t0 + 1 :, :] = fill_val
            e1_m[t0 + 1 :, :] = fill_val
            e2_m[t0 + 1 :, :] = fill_val
            f_m[t0 + 1 :, :] = fill_val

            mut = evaluate_panel_orthogonality_and_ic(
                c_m, [e1_m, e2_m], f_m, tradable_mask=tmask, horizon=h, rolling_window=40
            )
            assert np.allclose(
                base["resid_matrix"][: t0 + 1],
                mut["resid_matrix"][: t0 + 1],
                rtol=0.0,
                atol=1e-12,
                equal_nan=True,
            )
            assert np.allclose(
                base["ic_series"][: t0 + 1 - h],
                mut["ic_series"][: t0 + 1 - h],
                rtol=0.0,
                atol=1e-12,
                equal_nan=True,
            )
            assert np.allclose(
                base["resid_ic_series"][: t0 + 1 - h],
                mut["resid_ic_series"][: t0 + 1 - h],
                rtol=0.0,
                atol=1e-12,
                equal_nan=True,
            )

    def test_diagnose_factor_autopsy_and_causal_vol_target_prefix_invariance(self) -> None:
        rng = np.random.default_rng(103)
        t_len, n_assets, h = 150, 8, 6
        f_mat = rng.normal(0.0, 1.0, size=(t_len, n_assets))
        fwd = 0.002 * f_mat + rng.normal(0.0, 0.012, size=(t_len, n_assets))
        ret1 = rng.normal(0.0, 0.01, size=(t_len, n_assets))
        tmask = np.ones((t_len, n_assets), dtype=bool)
        reg_seq = np.array(["trend_up" if i < 75 else "range" for i in range(t_len)], dtype=object)

        base_aut = diagnose_factor_autopsy(
            "cs_zscore(ret_5)",
            f_mat,
            fwd,
            raw_1bar_ret_is=ret1,
            regime_seq_is=reg_seq,
            tradable_mask_is=tmask,
            fee_bps=5.0,
            horizon=h,
        )
        # 篡改严格截断边界 [T_IS - horizon :] 内的尾部观测 -> 所有尸检指标必须绝对一致
        for fill_val in (1e7, 1e-7, float("nan")):
            f_m = f_mat.copy()
            r_m = fwd.copy()
            r1_m = ret1.copy()
            f_m[t_len - h :, :] = fill_val
            r_m[t_len - h :, :] = fill_val
            r1_m[t_len - h :, :] = fill_val
            mut_aut = diagnose_factor_autopsy(
                "cs_zscore(ret_5)",
                f_m,
                r_m,
                raw_1bar_ret_is=r1_m,
                regime_seq_is=reg_seq,
                tradable_mask_is=tmask,
                fee_bps=5.0,
                horizon=h,
            )
            for k in ("cause", "gross_ic_mean", "gross_hac_t", "net_sharpe_is", "ar1", "cvar_5_std_ratio", "repair_formula"):
                assert mut_aut[k] == base_aut[k], f"autopsy leaked tail beyond T-h on key {k}"

        # causal_vol_target_returns 严格前缀不变性（篡改 t > t0 为 1e7 / 1e-7 / NaN）
        rets = rng.normal(0.0005, 0.011, size=180)
        t0 = 90
        base_vt = causal_vol_target_returns(rets, target_vol_ann=0.15, lookback=40, periods_per_year=252.0)
        for fill_val in (1e7, 1e-7, float("nan")):
            mut_rets = rets.copy()
            mut_rets[t0 + 1 :] = fill_val
            mut_vt = causal_vol_target_returns(mut_rets, target_vol_ann=0.15, lookback=40, periods_per_year=252.0)
            assert np.allclose(base_vt["scales"][: t0 + 1], mut_vt["scales"][: t0 + 1], rtol=0.0, atol=1e-12)
            assert np.allclose(
                base_vt["scaled_returns"][: t0 + 1],
                mut_vt["scaled_returns"][: t0 + 1],
                rtol=0.0,
                atol=1e-12,
            )

    def test_suspension_zero_fake_rank_zero_fake_fwd_ret_and_tradfi_hard_rejects_crypto(self, tmp_path: Path) -> None:
        syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN", "META", "GOOGL"]
        raw_panel = _make_gbm_panel(
            syms,
            n_bars=120,
            seed=104,
            include_derivatives=False,
            suspension_slices={"NVDA": [(20, 32)], "META": [(55, 67)]},
        )
        bundle = build_aligned_feature_panel(raw_panel, market="tradfi", interval="1h")
        tmask = bundle.tradable_mask
        assert int(np.sum(~tmask)) >= 12  # 真实存在停牌缺口

        # 1) 停牌位置在全部 5 个掩码横截面算子与面板表达式求值中必须为 NaN（零假排名）
        close = bundle.fields["close"]
        rv = bundle.fields["rv_14"]
        for out_mat in (
            cs_rank_masked(close, tmask),
            cs_zscore_masked(close, tmask),
            cs_demean_masked(close, tmask),
            cs_winsorize_masked(close, 3.0, tmask),
            cs_neutralize_masked(close, rv, tmask),
            compile_and_eval_panel_factor("cs_rank(ret_5)", bundle),
        ):
            assert bool(np.all(np.isnan(out_mat[~tmask]))), "suspended bars must produce NaN (zero fake rank)"

        # 2) 停牌位置零假前向收益（起止任一停牌均严格为 NaN）
        fwd_h, raw_1 = _compute_panel_forward_returns(bundle, horizon=4)
        assert bool(np.all(np.isnan(fwd_h[~tmask])))
        assert bool(np.all(np.isnan(raw_1[~tmask])))
        assert bool(np.all(np.isnan(fwd_h[-4:, :])))
        assert bool(np.all(np.isnan(raw_1[-1:, :])))

        # 3) 美股域硬拒绝全部加密专属字段（bundle.get_field 与 compile_and_eval_panel_factor 均显式 ValueError）
        for crypto_field in sorted(CRYPTO_ONLY_PANEL_FIELDS):
            assert crypto_field not in bundle.fields
            with pytest.raises(ValueError):
                bundle.get_field(crypto_field)
            with pytest.raises(ValueError):
                compile_and_eval_panel_factor(f"cs_zscore({crypto_field})", bundle)

        # LLM 美股因子提案同样硬拦截加密衍生品公式（即使上游 LLM 试图返回加密字段亦 100% 拒收）
        def _evil_crypto_http_post(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "choices": [
                    {
                        "message": {
                            "content": json.dumps({
                                "candidates": [
                                    {
                                        "id": "bad_crypto_leak",
                                        "name_cn": "违规加密字段",
                                        "name_en": "Bad Crypto Leak",
                                        "formula": "cs_zscore(funding_carry_ir) + cs_rank(oi_price_div)",
                                        "rationale_cn": "测试美股域硬拦截",
                                        "rationale_en": "Should be rejected in TradFi",
                                    },
                                    {
                                        "id": "ok_tradfi_alpha",
                                        "name_cn": "合法美股残差动量",
                                        "name_en": "Valid TradFi Residual",
                                        "formula": "cs_rank(resid_ret_20)",
                                        "rationale_cn": "美股特质收益",
                                        "rationale_en": "TradFi idiosyncratic return",
                                    },
                                ]
                            })
                        }
                    }
                ]
            }

        cfg_p = tmp_path / "tradfi_llm_cfg.json"
        cfg_p.write_text(
            json.dumps({"llm_enabled": True, "llm_provider": "ollama", "llm_model": "qwen2.5:7b"}),
            encoding="utf-8",
        )
        llm_res = propose_llm_factor_blueprints(
            market="tradfi",
            interval="1d",
            current_regime="range",
            runtime_config_path=cfg_p,
            use_llm=True,
            http_post=_evil_crypto_http_post,
        )
        assert llm_res["ok"] is True
        assert int(llm_res["rejected"]) >= 1
        out_fmls = [str(bp.get("formula") or "").lower() for bp in llm_res["blueprints"]]
        assert "cs_rank(resid_ret_20)" in out_fmls
        for low_f in out_fmls:
            for cf in CRYPTO_ONLY_PANEL_FIELDS:
                assert cf not in low_f


# ===========================================================================
# 2. TestPureWhiteNoiseTypeIErrorBlock
# ===========================================================================


class TestPureWhiteNoiseTypeIErrorBlock:
    """多组纯 GBM 白噪声（真期望收益=0）送入完整 CADS + Autopsy + PurgedValidation，严防 I 类假阳性。"""

    def test_multi_seed_pure_gbm_white_noise_zero_false_discovery(self, tmp_path: Path) -> None:
        syms = ["N0", "N1", "N2", "N3", "N4", "N5", "N6", "N7"]
        false_discoveries = 0
        total_noise_trials = 0

        for seed in (3001, 3007, 3019):
            panel = _make_gbm_panel(syms, n_bars=260, seed=seed, include_derivatives=False)
            sched = AsymmetricFactorScheduler(ledger_path=tmp_path / f"noise_{seed}.json")
            out = sched.run_asymmetric_cycle(
                panel["N0"],
                panel=panel,
                market="tradfi",
                forward_horizon=4,
                interval="1h",
                allow_incubation=False,
                current_regime="range",
                fee_bps=5.0,
            )
            assert out["ok"] is True
            assert out["dynamic_telemetry"]["panel_2d_active"] is True
            total_noise_trials += int(out["cumulative_trials"])

            # 对任何进入非 pruned 的候选，叠加完整 PurgedValidation 四门硬裁判做 OOS 验证
            bundle_full = build_aligned_feature_panel(panel, market="tradfi", interval="1h")
            _, ret1_full = _compute_panel_forward_returns(bundle_full, horizon=1)
            t_len = bundle_full.fields["close"].shape[0]
            split = int(t_len * 0.70)

            for rec in out["factors"]:
                if rec.get("tier") != "elite":
                    continue
                try:
                    f_mat = compile_and_eval_panel_factor(rec["formula"], bundle_full)
                except Exception:
                    continue
                # 构建逐期净收益序列并走四重科学硬门禁
                tmask = bundle_full.tradable_mask
                n_a = f_mat.shape[1]
                prev_w = np.zeros(n_a, dtype=np.float64)
                strat_rets = np.zeros(t_len - 1, dtype=np.float64)
                for t in range(t_len - 1):
                    m = tmask[t] & np.isfinite(f_mat[t]) & np.isfinite(ret1_full[t])
                    if int(np.sum(m)) < 4:
                        prev_w[:] = 0.0
                        continue
                    v = f_mat[t, m] - float(np.mean(f_mat[t, m]))
                    l1 = float(np.sum(np.abs(v)))
                    if l1 <= 1e-12:
                        continue
                    w = np.zeros(n_a, dtype=np.float64)
                    w[m] = v / l1
                    turn = float(np.sum(np.abs(w - prev_w)))
                    strat_rets[t] = float(np.dot(w[m], ret1_full[t, m])) - turn * 5e-4
                    prev_w = w

                oos_r = strat_rets[split:]
                anti = check_anti_degeneracy(oos_r, periods_per_year=1638.0)
                wf = evaluate_purged_walk_forward(strat_rets, n_folds=5, purge_bars=4, embargo_bars=4, periods_per_year=1638.0)
                cpcv = evaluate_cpcv_pbo_with_benchmarks(strat_rets, n_blocks=8, purge_bars=4, embargo_bars=4, periods_per_year=1638.0, max_pbo=0.25)
                sr_oos = float((anti.get("metrics") or {}).get("oos_vol_targeted_sharpe") or 0.0)
                mt = evaluate_multiple_testing_gate(
                    sr_oos,
                    n_obs=int(oos_r.size),
                    effective_trials=max(12.0, float(total_noise_trials)),
                    periods_per_year=1638.0,
                    min_dsr_prob=0.50,
                )
                if anti["passed"] and wf.get("passed") and cpcv.get("passed") and mt.get("passed"):
                    false_discoveries += 1

        assert false_discoveries == 0

    def test_white_noise_buried_in_graveyard_and_zero_compute_blocks_isomorphic_variant(self, tmp_path: Path) -> None:
        syms = ["W0", "W1", "W2", "W3", "W4", "W5", "W6", "W7"]
        panel = _make_gbm_panel(syms, n_bars=240, seed=4101, include_derivatives=False)
        ledger = tmp_path / "graveyard_ledger.json"
        sched = AsymmetricFactorScheduler(ledger_path=ledger)

        noise_fml = "ts_zscore(ts_ret(close, 14), 20)"
        iso_variant_fml = "ts_zscore(ts_ret(close, 18), 22)"
        assert canonical_ast_hash(noise_fml) == canonical_ast_hash(iso_variant_fml)

        r1 = sched.run_asymmetric_cycle(
            panel["W0"],
            saved_factors=[{"id": "noise_probe_1", "name": "NoiseProbe", "formula": noise_fml}],
            panel=panel,
            market="tradfi",
            forward_horizon=4,
            interval="1h",
            allow_incubation=False,
        )
        assert r1["ok"] is True
        # 噪声公式必须被法医尸检判为 TRUE_NULL_NOISE 并永久写入 ast_graveyard
        probe_rec = next(f for f in r1["factors"] if f["formula"] == noise_fml)
        assert probe_rec["tier"] != "elite"
        assert probe_rec.get("autopsy", {}).get("cause") == "TRUE_NULL_NOISE"
        assert canonical_ast_hash(noise_fml) in set(r1["graveyard_hashes"])

        # 第二轮送入仅微调窗口的同构变体 -> 必须被 ast_graveyard 0 算力拦截！
        r2 = sched.run_asymmetric_cycle(
            panel["W0"],
            saved_factors=[{"id": "noise_clone_win", "name": "NoiseWinTweak", "formula": iso_variant_fml}],
            panel=panel,
            market="tradfi",
            forward_horizon=4,
            interval="1h",
            allow_incubation=False,
            force_step=True,
        )
        assert r2["ok"] is True
        assert r2["graveyard_blocked_count"] >= 1
        clone_rec = next(f for f in r2["factors"] if f["formula"] == iso_variant_fml)
        assert clone_rec["tier"] == "pruned"
        assert clone_rec["graveyard_blocked"] is True
        assert clone_rec["skipped_saved_compute"] is True

    def test_graveyard_ledger_persistence_legacy_compat_and_llm_negative_list(self, tmp_path: Path) -> None:
        # 1) 旧版无 ast_graveyard 字段账本 100% 向后兼容加载
        legacy_path = tmp_path / "legacy_asym.json"
        legacy_path.write_text(
            json.dumps({"version": 2, "generation": 5, "pool": {}, "manual_overrides": {}}),
            encoding="utf-8",
        )
        sched_legacy = AsymmetricFactorScheduler(ledger_path=legacy_path)
        snap0 = sched_legacy.get_snapshot()
        assert snap0["ok"] is True
        assert snap0["graveyard_hashes"] == []

        # 2) 墓地持久化 + 注入 propose_llm_factor_blueprints 拦截同构噪声候选
        gy = AutopsyGraveyard()
        buried_fml = "cs_zscore(ts_ret(close, 12))"
        gy.bury(buried_fml, reason="TRUE_NULL_NOISE")
        iso_llm_fml = "cs_zscore(ts_ret(close, 18))"
        novel_llm_fml = "cs_rank(resid_ret_20) / (1.0 + clip(cs_zscore(rv_14), 0.0, 3.0))"

        def _fake_http_post(*args: Any, **kwargs: Any) -> dict[str, Any]:
            content = json.dumps({
                "candidates": [
                    {
                        "id": "llm_iso_noise",
                        "name_cn": "同构换窗噪声",
                        "name_en": "Isomorphic Window Noise",
                        "formula": iso_llm_fml,
                        "rationale_cn": "换窗试探",
                        "rationale_en": "Window tweak",
                    },
                    {
                        "id": "llm_novel_ortho",
                        "name_cn": "残差收益波控秩",
                        "name_en": "Vol-Damped Residual Rank",
                        "formula": novel_llm_fml,
                        "rationale_cn": "特质收益叠加高波阻尼",
                        "rationale_en": "Idiosyncratic return damped by vol",
                    },
                ]
            })
            return {"choices": [{"message": {"content": content}}]}

        cfg_p = tmp_path / "runtime_cfg.json"
        cfg_p.write_text(
            json.dumps({"llm_enabled": True, "llm_provider": "ollama", "llm_model": "qwen2.5:7b"}),
            encoding="utf-8",
        )
        llm_out = propose_llm_factor_blueprints(
            market="tradfi",
            interval="1d",
            current_regime="range",
            runtime_config_path=cfg_p,
            use_llm=True,
            http_post=_fake_http_post,
            autopsy_reports=[{"formula": buried_fml, "cause": "TRUE_NULL_NOISE", "canonical_hash": canonical_ast_hash(buried_fml)}],
            elite_formulas=["cs_rank(amihud_shock)"],
            graveyard_hashes=gy.hashes(),
        )
        out_fmls = [bp["formula"] for bp in llm_out["blueprints"]]
        assert iso_llm_fml not in out_fmls
        assert novel_llm_fml in out_fmls


# ===========================================================================
# 3. TestAntiDegeneracyFakeSharpeHunter
# ===========================================================================


class TestAntiDegeneracyFakeSharpeHunter:
    """精确复刻 4 类本机假冠军并验证 check_anti_degeneracy 与调度台第 843 代脏账本自动退位。"""

    def test_four_real_world_degenerate_fake_champions_blocked_precisely(self) -> None:
        # 复刻 1: +0.13% / Sharpe 3.23（近空仓极低波动微薄收益）
        r_case1 = np.zeros(120, dtype=np.float64)
        active_idx1 = np.arange(10, 20)
        r_case1[active_idx1] = np.array([0.00025, 0.00018, -0.00005, 0.00020, 0.00015, 0.00012, 0.00016, -0.00003, 0.00018, 0.00014])
        res1 = check_anti_degeneracy(r_case1, periods_per_year=252.0)
        assert res1["passed"] is False
        assert res1["anti_degeneracy_verified"] is False
        assert "INSUFFICIENT_NET_RETURN" in res1["reason_codes"]
        assert "DEGENERATE_LOW_VOL" in res1["reason_codes"]
        assert "DEGENERATE_LOW_EXPOSURE" in res1["reason_codes"]

        # 复刻 2: +0.40% / Sharpe 5.43（微薄收益 + 极低波动）
        r_case2 = np.full(100, 0.00004, dtype=np.float64)
        r_case2[::2] += 0.00006
        r_case2[1::2] -= 0.00006
        # 累计净收益约 +0.40%（<= 0.50%），波动率极小且年化夏普偏高
        res2 = check_anti_degeneracy(r_case2, periods_per_year=252.0)
        assert res2["passed"] is False
        assert "INSUFFICIENT_NET_RETURN" in res2["reason_codes"]
        assert "DEGENERATE_LOW_VOL" in res2["reason_codes"]

        # 复刻 3: -13.1 负夏普假冠军
        rng = np.random.default_rng(77)
        r_case3 = rng.normal(-0.0045, 0.0054, size=100)
        res3 = check_anti_degeneracy(r_case3, periods_per_year=252.0)
        assert res3["passed"] is False
        assert "DEGENERATE_NONPOSITIVE_OR_CAPPED_SHARPE" in res3["reason_codes"]
        assert "INSUFFICIENT_NET_RETURN" in res3["reason_codes"]

        # 复刻 4: 8.0 截断上限假夏普（几乎无回撤的异常高夏普 >= 7.95）
        r_case4 = np.full(100, 0.006, dtype=np.float64)
        r_case4[::2] += 0.0025
        r_case4[1::2] -= 0.0025
        res4 = check_anti_degeneracy(r_case4, periods_per_year=252.0)
        assert res4["passed"] is False
        assert "DEGENERATE_NONPOSITIVE_OR_CAPPED_SHARPE" in res4["reason_codes"]

    def test_healthy_non_degenerate_strategy_passes_anti_degeneracy(self) -> None:
        rng = np.random.default_rng(808)
        # 健康策略：120 期、全暴露、年化波动 ~12%、净收益 ~10%、合理夏普 ~2.1，含真实定期换仓持仓序列
        healthy = rng.normal(0.0010, 0.0075, size=120)
        pos_healthy = np.array([1.0 if (i // 5) % 2 == 0 else -1.0 for i in range(120)], dtype=np.float64)
        res = check_anti_degeneracy(healthy, position_series=pos_healthy, periods_per_year=252.0)
        assert res["passed"] is True
        assert res["anti_degeneracy_verified"] is True
        assert res["reason_codes"] == []
        assert res["metrics"]["oos_net_return_pct"] > 0.50
        assert 0.0 < float(res["metrics"]["oos_vol_targeted_sharpe"]) < 7.95

    def test_dispatcher_auto_dethrones_gen843_dirty_ledger_and_preserves_history(self, tmp_path: Path) -> None:
        base = tmp_path / "ros_gen843"
        base.mkdir(parents=True, exist_ok=True)
        dirty_ledger = {
            "generation": 843,
            "cumulative_trials": 4215,
            "champions": {
                "tradfi:15m": {
                    "market": "tradfi",
                    "interval": "15m",
                    "generation": 810,
                    "fingerprint": "legacy_fp_013",
                    "promoted_utc": "2026-12-10T01:00:00+00:00",
                    "recipe": {"id": "balanced"},
                    "oos_sharpe": 3.23,
                    "oos_return_pct": 0.13,
                    "full_dsr_prob": 0.12,
                },
                "tradfi_50:1d": {
                    "market": "tradfi_50",
                    "interval": "1d",
                    "generation": 825,
                    "fingerprint": "legacy_fp_040",
                    "promoted_utc": "2026-12-12T01:00:00+00:00",
                    "recipe": {"id": "tradfi_slow_vol_managed_gp"},
                    "oos_sharpe": 5.43,
                    "oos_return_pct": 0.40,
                    "full_dsr_prob": 0.61,
                },
                "crypto:1h": {
                    "market": "crypto",
                    "interval": "1h",
                    "generation": 830,
                    "fingerprint": "legacy_fp_neg13",
                    "promoted_utc": "2026-12-14T01:00:00+00:00",
                    "recipe": {"id": "momentum_lead"},
                    "oos_sharpe": -13.1,
                    "oos_return_pct": -18.5,
                    "full_dsr_prob": 0.01,
                },
                "crypto_broad:1h": {
                    "market": "crypto_broad",
                    "interval": "1h",
                    "generation": 842,
                    "fingerprint": "legacy_fp_cap8",
                    "promoted_utc": "2026-12-18T01:00:00+00:00",
                    "recipe": {"id": "crypto_slow_carry_gp"},
                    "oos_sharpe": 8.0,
                    "oos_return_pct": 12.4,
                    "full_dsr_prob": 0.88,
                },
                "tradfi:1h": {
                    "market": "tradfi",
                    "interval": "1h",
                    "generation": 843,
                    "fingerprint": "verified_good_fp",
                    "promoted_utc": "2026-12-19T01:00:00+00:00",
                    "recipe": {"id": "gp2013_dynamic_cta"},
                    "oos_sharpe": 1.85,
                    "oos_return_pct": 6.4,
                    "full_dsr_prob": 0.78,
                    "anti_degeneracy_verified": True,
                    "promotion_tier": "BACKTEST_SURVIVOR",
                },
            },
            "failed_fingerprints": [],
            "promotions": [],
        }
        evo_path = base / "ai_evolution_ledger.json"
        evo_path.write_text(json.dumps(dirty_ledger, ensure_ascii=False, indent=2), encoding="utf-8")

        disp = ResearchCentralDispatcher(
            base_dir=base,
            warehouse_path=base / "wh.duckdb",
            proposals_path=tmp_path / "prop.json",
        )
        evo_state = disp.get_status()["evolution"]

        # 4 个退化假冠军全部清退，仅保留带 anti_degeneracy_verified=True 的合法冠军
        assert set(evo_state["champions"].keys()) == {"tradfi:1h"}
        assert evo_state["dethroned_degenerate_incumbent"] is True
        dethroned = evo_state["dethroned_legacy_champions"]
        assert len(dethroned) == 4
        dethroned_by_key = {r["key"]: r for r in dethroned}
        assert set(dethroned_by_key.keys()) == {"tradfi:15m", "tradfi_50:1d", "crypto:1h", "crypto_broad:1h"}
        # 完整保留历史原始记录，零删除
        assert dethroned_by_key["tradfi:15m"]["original_record"]["oos_return_pct"] == 0.13
        assert dethroned_by_key["tradfi_50:1d"]["original_record"]["oos_sharpe"] == 5.43
        assert dethroned_by_key["crypto:1h"]["original_record"]["oos_sharpe"] == -13.1
        assert dethroned_by_key["crypto_broad:1h"]["original_record"]["oos_sharpe"] == 8.0
        # 验证自动写回磁盘持久化
        persisted = json.loads(evo_path.read_text(encoding="utf-8"))
        assert persisted["dethroned_degenerate_incumbent"] is True
        assert len(persisted["dethroned_legacy_champions"]) == 4
        assert set(persisted["champions"].keys()) == {"tradfi:1h"}

    def test_dispatcher_stage6_rejects_degenerate_candidate_and_keeps_throne_empty(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        base = tmp_path / "ros_deg_block"
        db_path = base / "wh.duckdb"
        prop_path = tmp_path / "p_deg.json"
        syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"]
        # 构造 >= 900 根 L2 富数据（原本旧规则审稿在 L2 + 900 bars + passed_oos_gate=True 下可能给出 PASS）
        n_bars = 900
        pnl = _make_gbm_panel(syms, n_bars=n_bars, seed=555, include_derivatives=False)
        for s, bs in pnl.items():
            upsert_rich_bars("tradfi", s, "1h", bs, db_path=db_path, source="schwab_1m_yahoo_5m_bvc")

        real_bridge = ShadowPaperBridge(base_dir=base, warehouse_path=db_path, initial_capital=10_000.0)

        # 伪造一个报出 Sharpe=3.23、passed_oos_gate=True 但收益仅 +0.13% 且近空仓的退化假冠军
        deg_oos = [0.0] * 173 + [0.00018, 0.00021, 0.00015, 0.00022, 0.00019, 0.00016, 0.00019]

        def _fake_deg_cta(*args: Any, **kwargs: Any) -> dict[str, Any]:
            return {
                "ok": True,
                "bars_per_year": 1638.0,
                "total_bars": n_bars,
                "oos_bar_returns": deg_oos,
                "curves": [
                    {
                        "t": 1_730_000_000 + i * 3600,
                        "is_oos": i >= 220,
                        "hifi_ret": 0.00001,
                        "hifi_eq": 1.0 + i * 1e-5,
                        "hifi_turn": 0.05,
                    }
                    for i in range(280)
                ],
                "stage_b_in_sample_80": {"sharpe": 2.4, "max_drawdown_pct": 0.2, "total_return_pct": 0.4},
                "stage_b_oos_20": {
                    "sharpe": 3.23,
                    "max_drawdown_pct": 0.05,
                    "total_return_pct": 0.13,
                    "dsr_prob": 0.72,
                    "n_obs": len(deg_oos),
                },
                "stage_b_hifi_full": {"sharpe": 2.8, "max_drawdown_pct": 0.2, "total_return_pct": 0.5, "dsr_prob": 0.75},
                "oos_audit": {"passed_oos_gate": True, "wf_passed": True, "verdict_cn": "fake_pass"},
                "three_tier_bridge": {},
                "latest_sim_allocation": [{"symbol": "SPY", "side": "LONG", "weight_pct": 20.0}],
            }

        monkeypatch.setattr(ai_central_dispatcher, "run_pure_math_cta_pipeline", _fake_deg_cta)
        monkeypatch.setattr(shadow_paper_bridge, "get_shadow_paper_bridge", lambda **kw: real_bridge)

        disp = ResearchCentralDispatcher(base_dir=base, warehouse_path=db_path, proposals_path=prop_path)
        disp.update_config({
            "market_mode": "tradfi",
            "interval": "1h",
            "auto_sync_if_stale": False,
            "use_llm": False,
            "auto_propose_if_pass": True,
            "auto_shadow_sync": True,
        })
        rep = disp.run_cycle_sync(market="tradfi", interval="1h", use_llm=False, trigger="deg_block_test")
        assert rep["ok"] is True
        # Stage 6 硬拦截：绝不晋级
        assert rep["evolution"]["promoted"] is False
        assert rep["evolution"]["champion"] is None
        assert rep["evolution"]["promotion_tier"] == "REJECTED"
        assert rep["evolution"]["anti_degeneracy_verified"] is False
        assert "INSUFFICIENT_NET_RETURN" in rep["evolution"]["scientific_gate_reasons"]
        assert rep["cta_optimization"]["passed_oos_gate"] is False
        # Stage 7 零旁路：强制 REJECT、禁止创建交易提案、禁止入驻影子竞技场与激活主影子盘
        assert rep["ai_audit"]["grade"] == "REJECT"
        assert rep["ai_audit"]["proposal"] is None
        assert rep["evolution"]["arena_enrolled"] is None
        assert real_bridge.get_status()["active"] is False
        assert not real_bridge.arena_state_path.exists()
        assert not prop_path.exists()


# ===========================================================================
# 4. TestPlantedAlphaAutopsyAndOrthogonality
# ===========================================================================


class TestPlantedAlphaAutopsyAndOrthogonality:
    """植入实验 A（摩擦致死 GP-2013 闭式救活）与植入实验 B（N=8 克隆拦截 & 正交真因子晋级）。"""

    def test_planted_experiment_a_friction_killed_repaired_by_gp2013_and_oos_sharpe_gt_0_8(self) -> None:
        panel, _ = _make_planted_friction_killed_panel(n_assets=8, n_bars=440, seed=202611)
        bundle = build_aligned_feature_panel(panel, market="crypto", interval="1h")
        fwd_1, raw_1 = _compute_panel_forward_returns(bundle, horizon=1)
        t_len = bundle.fields["close"].shape[0]
        is_end = int(t_len * 0.60)  # 前 60% 纯样本内诊断，后 40% 独立盲测 OOS

        raw_fml = "orderflow_imbalance"
        f_full = compile_and_eval_panel_factor(raw_fml, bundle)

        # 1) 纯样本内法医尸检：精准判 FRICTION_KILLED 并按 GP-2013 闭式唯一导出 tau_gp（零网格搜参）
        aut = diagnose_factor_autopsy(
            raw_fml,
            f_full[:is_end],
            fwd_1[:is_end],
            raw_1bar_ret_is=raw_1[:is_end],
            tradable_mask_is=bundle.tradable_mask[:is_end],
            fee_bps=6.0,
            horizon=1,
        )
        assert aut["cause"] == "FRICTION_KILLED", f"unexpected autopsy result: {aut}"
        assert aut["bury_in_graveyard"] is False
        assert aut["additional_trials_cost"] >= 1.0
        assert aut["gp_tau"] is not None and 3 <= int(aut["gp_tau"]) <= 48

        gp_ref = derive_gp2013_closed_form_tau(f_full[: is_end - 1], fee_bps=6.0)
        assert int(aut["gp_tau"]) == int(gp_ref["tau_gp"])
        repair_fml = str(aut["repair_formula"])
        assert repair_fml == f"cs_zscore(ts_ema({raw_fml}, {aut['gp_tau']}))"

        # 2) 验证修复公式严格因果无前视
        inv = verify_formula_prefix_invariance(repair_fml, bundle, check_points=(80, 200), atol=1e-12)
        assert inv["passed"] is True

        # 3) 独立盲测 OOS（6 bps 扣费）：原始因子净夏普亏损，修复后净夏普显著转正且 > 0.8
        f_rep_full = compile_and_eval_panel_factor(repair_fml, bundle)
        oos_raw_sr = _simulate_dollar_neutral_ls_net_sharpe(
            f_full[is_end:-1],
            raw_1[is_end:-1],
            bundle.tradable_mask[is_end:-1],
            fee_bps=6.0,
            periods_per_year=252.0,
        )
        oos_rep_sr = _simulate_dollar_neutral_ls_net_sharpe(
            f_rep_full[is_end:-1],
            raw_1[is_end:-1],
            bundle.tradable_mask[is_end:-1],
            fee_bps=6.0,
            periods_per_year=252.0,
        )
        assert oos_raw_sr < 0.0, f"expected raw high-turnover factor to lose after 6bps fees, got {oos_raw_sr}"
        assert oos_rep_sr > 0.8, f"expected GP-2013 repaired factor OOS net Sharpe > 0.8, got {oos_rep_sr}"
        assert oos_rep_sr > oos_raw_sr + 1.5

    def test_planted_experiment_a_scheduler_honest_1to1_trial_accounting(self, tmp_path: Path) -> None:
        panel, _ = _make_planted_friction_killed_panel(n_assets=8, n_bars=440, seed=202611)
        sched = AsymmetricFactorScheduler(ledger_path=tmp_path / "autopsy_acct.json")

        # 传入原始高频 orderflow_imbalance 作为自定义待检因子，检验 FRICTION_KILLED 自动拦截+修复与 1:1 实计试验账
        out = sched.run_asymmetric_cycle(
            panel["A0USDT"],
            saved_factors=[{"id": "raw_ofi_hf", "name": "RawOFI", "formula": "orderflow_imbalance"}],
            panel=panel,
            market="crypto",
            forward_horizon=1,
            interval="1h",
            allow_incubation=False,
            fee_bps=6.0,
            max_autopsy_repairs=2,
        )
        assert out["ok"] is True
        # 验证 FRICTION_KILLED 被真实诊断且修复因子 1:1 实计入 cumulative_trials / effective_trials
        evaluated_non_skip = sum(
            1
            for f in out["factors"]
            if (not f.get("skipped_saved_compute")) and f.get("origin") != "autopsy_repaired"
        )
        repaired_cnt = len(out["autopsy_repaired"])
        assert any(r["cause"] == "FRICTION_KILLED" for r in out["autopsy_reports"])
        assert 1 <= repaired_cnt <= 2
        assert out["autopsy_additional_trials_cost"] == pytest.approx(float(repaired_cnt), abs=1e-6)
        assert out["autopsy_additional_trials_cost"] >= 1.0
        assert out["round_trials_evaluated"] == pytest.approx(float(evaluated_non_skip + repaired_cnt), abs=1e-6)
        assert out["effective_trials"] == pytest.approx(float(out["round_trials_evaluated"]), abs=1e-6)
        assert out["cumulative_trials"] == int(round(out["round_trials_evaluated"]))

    def test_planted_experiment_b_n8_clone_blocked_and_orthogonal_alpha_promoted(self, tmp_path: Path) -> None:
        panel = _make_planted_orthogonal_n8_panel(n_bars=260, seed=202622)
        bundle = build_aligned_feature_panel(panel, market="tradfi", interval="1h")
        fwd_1, _ = _compute_panel_forward_returns(bundle, horizon=1)

        fml_alpha1 = "cs_zscore(orderflow_imbalance)"
        fml_clone = "cs_zscore(s_log1p(trade_count))"
        fml_ortho = "cs_zscore(s_log1p(volume))"

        m_a1 = compile_and_eval_panel_factor(fml_alpha1, bundle)
        m_clone = compile_and_eval_panel_factor(fml_clone, bundle)
        m_ortho = compile_and_eval_panel_factor(fml_ortho, bundle)

        # 1) 直接校验 2D 池化岭正交残差门：0.94 克隆因子被拦截，独立正交真因子 (<0.10 相关, |t| > 2.5) 通过
        o_a1 = evaluate_panel_orthogonality_and_ic(
            m_a1, [], fwd_1, tradable_mask=bundle.tradable_mask, horizon=1, max_abs_corr=0.35, min_resid_hac_t=1.8
        )
        assert o_a1["orthogonal_passed"] is True
        assert abs(o_a1["gross_hac_t"]) > 2.5

        o_clone = evaluate_panel_orthogonality_and_ic(
            m_clone, [m_a1], fwd_1, tradable_mask=bundle.tradable_mask, horizon=1, max_abs_corr=0.35, min_resid_hac_t=1.8
        )
        assert o_clone["max_abs_corr"] >= 0.85
        assert o_clone["orthogonal_passed"] is False

        o_ortho = evaluate_panel_orthogonality_and_ic(
            m_ortho, [m_a1], fwd_1, tradable_mask=bundle.tradable_mask, horizon=1, max_abs_corr=0.35, min_resid_hac_t=1.8
        )
        assert o_ortho["max_abs_corr"] < 0.10
        assert abs(o_ortho["resid_hac_t"]) > 2.5
        assert o_ortho["orthogonal_passed"] is True

        # 2) 端到端送入 AsymmetricFactorScheduler：克隆被正交残差门拦截，正交真因子晋升 elite
        sched = AsymmetricFactorScheduler(ledger_path=tmp_path / "n8_ortho.json")
        # 置顶 alpha1 为第一位 elite，确保后续克隆与正交因子都以 alpha1 为精英基竞争
        r_sched = sched.run_asymmetric_cycle(
            panel["EQ0"],
            saved_factors=[
                {"id": "alpha1_base", "name": "Alpha1", "formula": fml_alpha1},
                {"id": "clone_94", "name": "Clone94", "formula": fml_clone},
                {"id": "ortho_true", "name": "OrthoTrue", "formula": fml_ortho},
            ],
            panel=panel,
            market="tradfi",
            forward_horizon=1,
            interval="1h",
            allow_incubation=False,
        )
        assert r_sched["ok"] is True
        assert r_sched["dynamic_telemetry"]["panel_assets_checked"] == 8
        by_fml = {f["formula"]: f for f in r_sched["factors"]}
        rec_a1 = by_fml[fml_alpha1]
        rec_clone = by_fml[fml_clone]
        rec_ortho = by_fml[fml_ortho]

        # alpha1 与 clone 高度共线（~0.94）：二者绝不可同时晋升 elite，且后评估者必被 2D 正交残差门拦截
        assert not (rec_a1["tier"] == "elite" and rec_clone["tier"] == "elite")
        blocked_one = rec_clone if rec_a1["tier"] == "elite" else rec_a1
        assert blocked_one["tier"] != "elite"
        assert blocked_one["panel_orthogonality"]["max_abs_corr"] >= 0.35
        assert blocked_one["panel_orthogonality"]["orthogonal_passed"] is False

        # 独立正交真因子（相关性 < 0.10 且残差 HAC |t| > 2.5）顺利晋升 elite！
        assert rec_ortho["tier"] == "elite"
        assert rec_ortho["panel_orthogonality"]["max_abs_corr"] < 0.10
        assert abs(rec_ortho["panel_orthogonality"]["resid_hac_t"]) > 2.5
        assert rec_ortho["panel_orthogonality"]["orthogonal_passed"] is True


# ===========================================================================
# 5. TestPurgedCPCVAndPairedDM
# ===========================================================================


class TestPurgedCPCVAndPairedDM:
    """Purged+Embargo 零标签交集、M>=4 强制 CPCV/PBO 拦截过拟合网格与 Diebold-Mariano 配对检验。"""

    def test_purged_walk_forward_h8_strict_zero_label_overlap_and_2x_slippage(self) -> None:
        rng = np.random.default_rng(501)
        h = 8
        embargo = 5
        t_len = 360
        # 1) 强低换手策略：验证 h=8 时每折训练标签区间 [i, i+h] 与测试标签区间 [j, j+h] 严格零交集
        good_rets = rng.normal(0.0022, 0.0085, size=t_len)
        low_turn = np.full(t_len, 0.05, dtype=np.float64)
        wf_ok = evaluate_purged_walk_forward(
            good_rets,
            turnover_series=low_turn,
            n_folds=5,
            purge_bars=h,
            embargo_bars=embargo,
            periods_per_year=252.0,
            base_slippage_bps=5.0,
        )
        assert wf_ok["ok"] is True
        assert wf_ok["passed"] is True
        assert wf_ok["n_folds"] == 5
        assert wf_ok["gap_bars"] == h + embargo

        for fold in wf_ok["folds"]:
            train_idx = fold["train_idx"]
            test_idx = fold["test_idx"]
            assert fold["gap_bars"] >= h + embargo
            # 展开 h=8 标签跨度 [i, i+h] 与 [j, j+h]，检查严格零交集
            train_label_bars = {bar for i in train_idx for bar in range(i, i + h + 1)}
            test_label_bars = {bar for j in test_idx for bar in range(j, j + h + 1)}
            assert (train_label_bars & test_label_bars) == set()

        # 2) 高换手脆弱策略：1x 滑点勉强微正，2x 滑点压测直接崩溃被拦截
        fragile_rets = rng.normal(0.00055, 0.0055, size=t_len)
        high_turn = np.full(t_len, 1.8, dtype=np.float64)  # 额外 1x 5bps 扣减 = 0.0009/bar -> 净转负
        wf_fail = evaluate_purged_walk_forward(
            fragile_rets,
            turnover_series=high_turn,
            n_folds=5,
            purge_bars=h,
            embargo_bars=embargo,
            periods_per_year=252.0,
            base_slippage_bps=5.0,
        )
        assert wf_fail["ok"] is True
        assert wf_fail["passed"] is False
        assert "FAILED_STRESS_2X_SLIPPAGE" in wf_fail["reason_codes"]

    def test_single_candidate_m1_forces_m_ge_4_and_overfit_grid_exceeds_pbo_0_40(self) -> None:
        rng = np.random.default_rng(502)
        t_len = 320

        # 1) 单候选 M=1 严禁靠伪造对照列橡皮图章放行：缺真实基准时 Fail-Closed；补齐 3 条真实独立基准后方可通过 CPCV-PBO
        strong_alpha = rng.normal(0.0020, 0.008, size=t_len)
        res_m1 = evaluate_cpcv_pbo_with_benchmarks(
            strong_alpha,
            peer_returns_list=None,
            benchmark_returns_list=None,
            n_blocks=8,
            purge_bars=8,
            embargo_bars=5,
            periods_per_year=252.0,
            max_pbo=0.25,
        )
        assert res_m1["ok"] is False
        assert res_m1["passed"] is False
        assert res_m1["synthetic_controls_added"] == []
        assert "INSUFFICIENT_REAL_BENCHMARKS_FOR_CPCV" in res_m1["reason_codes"]

        real_bms_rng = np.random.default_rng(5021)
        real_bms = [real_bms_rng.normal(0.0, 0.009, size=t_len) for _ in range(3)]
        res_m4 = evaluate_cpcv_pbo_with_benchmarks(
            strong_alpha,
            peer_returns_list=None,
            benchmark_returns_list=real_bms,
            n_blocks=8,
            purge_bars=8,
            embargo_bars=5,
            periods_per_year=252.0,
            max_pbo=0.25,
        )
        assert res_m4["ok"] is True
        assert res_m4["n_strategies"] == 4
        assert res_m4["synthetic_controls_added"] == []
        assert res_m4["pbo"] <= 0.25
        assert res_m4["passed"] is True

        # 2) 过拟合参数网格（12 条零期望随机策略）：PBO 必须 > 0.40 并被门禁硬拦截
        grid = [rng.normal(0.0, 0.01, size=t_len) for _ in range(12)]
        res_overfit = evaluate_cpcv_pbo_with_benchmarks(
            grid[0],
            peer_returns_list=grid[1:],
            n_blocks=8,
            purge_bars=8,
            embargo_bars=5,
            periods_per_year=252.0,
            max_pbo=0.25,
        )
        assert res_overfit["ok"] is True
        assert res_overfit["n_strategies"] == 12
        assert res_overfit["pbo"] > 0.40
        assert res_overfit["passed"] is False
        assert "PBO_EXCEEDS_THRESHOLD" in res_overfit["reason_codes"]

    def test_diebold_mariano_paired_test_rejects_random_noise_and_passes_real_edge(self) -> None:
        rng = np.random.default_rng(503)
        n = 300
        base_loss = rng.uniform(0.18, 0.30, size=n)

        # 1) 随机零均值自相关扰动（无真实优势）-> 拒绝显著优于基准
        eps = rng.normal(0.0, 0.03, size=n)
        ar_pert = np.zeros(n, dtype=np.float64)
        for i in range(1, n):
            ar_pert[i] = 0.55 * ar_pert[i - 1] + eps[i]
        ar_pert -= float(np.mean(ar_pert))
        dm_noise = diebold_mariano_paired_test(base_loss, base_loss + ar_pert)
        assert dm_noise["ok"] is True
        assert dm_noise["model_outperforms_at_5pct"] is False
        assert dm_noise["p_value"] >= 0.05

        # 2) 真实校准优势（模型损失系统性更低）-> 显著放行
        improved_loss = np.maximum(0.01, base_loss - 0.025 + rng.normal(0.0, 0.012, size=n))
        dm_good = diebold_mariano_paired_test(base_loss, improved_loss)
        assert dm_good["ok"] is True
        assert dm_good["t_stat"] > 2.5
        assert dm_good["p_value"] < 0.01
        assert dm_good["model_outperforms_at_5pct"] is True

        # 3) 反向劣化模型 -> 严拒
        worse_loss = base_loss + 0.02 + rng.normal(0.0, 0.01, size=n)
        dm_bad = diebold_mariano_paired_test(base_loss, worse_loss)
        assert dm_bad["ok"] is True
        assert dm_bad["t_stat"] < -2.0
        assert dm_bad["model_outperforms_at_5pct"] is False

    def test_multiple_testing_gate_dsr_and_hlz_strictness(self) -> None:
        # 相同夏普下，随着真实 effective_trials 增长，HLZ 阈值严格递增且 DSR 严格递减
        g_low = evaluate_multiple_testing_gate(1.8, n_obs=500, effective_trials=5.0, periods_per_year=252.0)
        g_high = evaluate_multiple_testing_gate(1.8, n_obs=500, effective_trials=500.0, periods_per_year=252.0)
        assert g_low["ok"] is True and g_high["ok"] is True
        assert g_high["hlz_t_threshold"] > g_low["hlz_t_threshold"]
        assert g_high["dsr_prob"] < g_low["dsr_prob"]

        # 高试验次数下平庸夏普被 DSR + HLZ 双杀，高显著性真 Alpha 放行
        g_weak = evaluate_multiple_testing_gate(0.65, n_obs=250, effective_trials=300.0, periods_per_year=252.0)
        assert g_weak["passed"] is False
        assert "DSR_BELOW_THRESHOLD" in g_weak["reason_codes"]
        assert "HLZ_T_STAT_BELOW_THRESHOLD" in g_weak["reason_codes"]

        g_strong = evaluate_multiple_testing_gate(2.6, n_obs=600, effective_trials=50.0, periods_per_year=252.0)
        assert g_strong["passed"] is True
        assert g_strong["dsr_passed"] is True
        assert g_strong["hlz_passed"] is True


# ===========================================================================
# 6. TestMultiSlotShadowArenaParity
# ===========================================================================


class TestMultiSlotShadowArenaParity:
    """多槽位平行影子竞技场（3 挑战者 + 基准槽）：物理隔离、最弱淘汰、Ledoit-Wolf 排行榜与旧状态 100% 兼容。"""

    def test_three_slots_plus_benchmark_physical_isolation_and_weakest_eviction(self, tmp_path: Path) -> None:
        bridge = ShadowPaperBridge(base_dir=tmp_path / "arena_iso", warehouse_path=tmp_path / "wh.duckdb", initial_capital=10_000.0)

        # 同时入驻 3 个不同配置挑战者（分别偏向强涨标的 WIN、稳健标的 MID、持续下跌标的 LOSE）
        e1 = bridge.enroll_arena_challenger({
            "recipe_id": "challenger_win",
            "label_cn": "强势冠军挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.02,
            "target_weights": {"WIN": 0.90},
        })
        e2 = bridge.enroll_arena_challenger({
            "recipe_id": "challenger_mid",
            "label_cn": "中性均衡挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.02,
            "target_weights": {"WIN": 0.35, "MID": 0.55},
        })
        e3 = bridge.enroll_arena_challenger({
            "recipe_id": "challenger_lose",
            "label_cn": "亏损弱势挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.02,
            "target_weights": {"LOSE": 0.90},
        })
        assert e1["ok"] and e1["action"] == "enrolled" and e1["slot_id"] == "slot_1"
        assert e2["ok"] and e2["action"] == "enrolled" and e2["slot_id"] == "slot_2"
        assert e3["ok"] and e3["action"] == "enrolled" and e3["slot_id"] == "slot_3"

        # 同指纹重复入驻必须去重
        e1_dup = bridge.enroll_arena_challenger({
            "recipe_id": "challenger_win",
            "label_cn": "强势冠军挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.02,
            "target_weights": {"WIN": 0.90},
        })
        assert e1_dup["ok"] and e1_dup["action"] == "deduplicated" and e1_dup["slot_id"] == "slot_1"

        # 同源报价连续步进 14 拍：WIN 稳健走高、MID 微幅震荡、LOSE 持续走弱
        px_win, px_mid, px_lose = 100.0, 100.0, 100.0
        for step in range(14):
            px_win *= 1.012 if step % 3 != 2 else 1.004
            px_mid *= 1.001 if step % 2 == 0 else 0.9995
            px_lose *= 0.988 if step % 3 != 2 else 0.996
            st_res = bridge.step_arena_forward(
                quotes_override={"WIN": px_win, "MID": px_mid, "LOSE": px_lose},
                fee_bps=4.0,
            )
            assert st_res["ok"] is True
            assert st_res["global_step_id"] == step + 1
            assert set(st_res["slots"].keys()) == {"slot_1", "slot_2", "slot_3"}

        # 物理隔离验证：主模拟盘账本完全未受竞技场污染
        main_status = bridge.get_status()
        assert main_status["step_count"] == 0
        assert main_status["equity_usd"] == 10_000.0
        assert main_status["fill_count"] == 0

        # 3 槽位独立净值分化清晰
        arena_disk = json.loads(bridge.arena_state_path.read_text(encoding="utf-8"))
        eq1 = arena_disk["slots"]["slot_1"]["last_equity"]
        eq2 = arena_disk["slots"]["slot_2"]["last_equity"]
        eq3 = arena_disk["slots"]["slot_3"]["last_equity"]
        assert eq1 > eq2 > eq3
        assert eq3 < 10_000.0

        # 入驻第 4 个新挑战者 -> 必须精准淘汰最弱槽 slot_3 并记入 evicted_history
        e4 = bridge.enroll_arena_challenger({
            "recipe_id": "challenger_new_4",
            "label_cn": "第四号新挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.02,
            "target_weights": {"WIN": 0.60, "MID": 0.30},
        })
        assert e4["ok"] is True
        assert e4["action"] == "evicted_and_enrolled"
        assert e4["slot_id"] == "slot_3"
        assert e4["evicted"]["slot_id"] == "slot_3"
        assert e4["evicted"]["forward_return_pct"] < 0.0

    def test_arena_ledoit_wolf_leaderboard_and_human_approval_gate(self, tmp_path: Path) -> None:
        bridge = ShadowPaperBridge(base_dir=tmp_path / "arena_lw", warehouse_path=tmp_path / "wh.duckdb", initial_capital=10_000.0)
        bridge.enroll_arena_challenger({
            "recipe_id": "alpha_star",
            "label_cn": "显著超额挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.01,
            "target_weights": {"STAR": 0.92},
        })
        bridge.enroll_arena_challenger({
            "recipe_id": "alpha_drag",
            "label_cn": "拖油瓶挑战者",
            "market": "tradfi",
            "interval": "1h",
            "no_trade_band": 0.01,
            "target_weights": {"DRAG": 0.92},
        })

        px_star, px_drag = 100.0, 100.0
        for step in range(15):
            # STAR 稳定正漂移且波动适中，DRAG 持续回撤，使 STAR 相对等权基准具备显著正 Ledoit-Wolf z_score
            px_star *= 1.016 if step % 2 == 0 else 1.008
            px_drag *= 0.992 if step % 2 == 0 else 0.996
            step_out = bridge.step_arena_forward(quotes_override={"STAR": px_star, "DRAG": px_drag}, fee_bps=4.0)
            assert step_out["ok"] is True

        lb = bridge.evaluate_arena_leaderboard(
            min_steps=10,
            max_slippage_budget_bps=25.0,
            min_lw_z=1.65,
            auto_promote=True,
        )
        assert lb["ok"] is True
        assert lb["live_execution_enabled"] is False
        assert len(lb["leaderboard"]) == 2
        top_slot = lb["leaderboard"][0]
        bot_slot = lb["leaderboard"][1]
        assert top_slot["slot_id"] == "slot_1"
        assert top_slot["rank"] == 1
        assert top_slot["z_score"] >= 1.65
        assert top_slot["eligible_for_live_candidate"] is True
        assert top_slot["live_execution_enabled"] is False
        assert bot_slot["eligible_for_live_candidate"] is False
        assert "NONPOSITIVE_FORWARD_RETURN" in bot_slot["block_reasons"]

        # auto_promote=True 仅写入人工待审候选队列，严禁绕过人工审批自动开实盘
        assert len(lb["promoted_candidates"]) == 1
        cand = lb["promoted_candidates"][0]
        assert cand["status"] == "pending_human_approval"
        assert cand["requires_human_unlock"] is True
        assert cand["live_execution_enabled"] is False

    def test_legacy_get_status_100pct_backward_compat_and_dispatcher_arena_wiring(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        base = tmp_path / "ros_arena_wire"
        db_path = base / "wh.duckdb"
        syms = ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"]
        pnl = _make_gbm_panel(syms, n_bars=220, seed=606, include_derivatives=False)
        for s, bs in pnl.items():
            upsert_rich_bars("tradfi", s, "1h", bs, db_path=db_path, source="yahoo_1h_bvc")
        # 额外写入 6 个 TRADFI_BROAD_50_UNIVERSE 中不在 TRADFI_RICH_UNIVERSE 主池内的同域扩展盲测标的（真实温和趋势）
        ext_syms = ["ORCL", "CRM", "ADBE", "CSCO", "QCOM", "TXN"]
        ext_pnl = _make_gbm_panel(ext_syms, n_bars=220, seed=612, include_derivatives=False)
        for idx_e, (s_e, bs_e) in enumerate(ext_pnl.items()):
            px_e = 100.0 + idx_e * 8.0
            drift_e = 0.0018 + idx_e * 0.0002
            adj_bars = []
            for k_e, b_e in enumerate(bs_e):
                r_e = drift_e + 0.0015 * math.sin(k_e * 0.15 + idx_e)
                o_e = px_e
                c_e = max(1.0, o_e * (1.0 + r_e))
                adj_bars.append({
                    **b_e,
                    "o": o_e,
                    "h": max(o_e, c_e) * 1.002,
                    "l": min(o_e, c_e) * 0.998,
                    "c": c_e,
                })
                px_e = c_e
            upsert_rich_bars("tradfi", s_e, "1h", adj_bars, db_path=db_path, source="yahoo_1h_bvc")

        # 1) 验证旧版 ShadowPaperBridge.get_status() 全部既有字段 100% 保持兼容
        real_bridge = ShadowPaperBridge(base_dir=base, warehouse_path=db_path, initial_capital=10_000.0)
        st = real_bridge.get_status()
        expected_legacy_keys = {
            "ok",
            "active",
            "deployment_id",
            "deployed_utc",
            "last_step_utc",
            "last_quote_source",
            "step_count",
            "recipe",
            "equity_usd",
            "cash_usd",
            "fees_paid_usd",
            "forward_return_pct",
            "fill_count",
            "positions",
            "reality_gap",
            "execution_stats",
            "last_parity_audit",
            "equity_curve",
            "recent_trades",
            "last_signal_z",
            "live_promotion",
            "live_candidates",
        }
        assert expected_legacy_keys.issubset(set(st.keys()))

        # 2) 构造一个能全过 4 大科学硬门禁的健康主推配方 + 噪声对照候选，验证 Stage 6 仅授 BACKTEST_SURVIVOR 并自动入驻影子竞技场
        rng = np.random.default_rng(609)
        t_full = 260
        good_full = rng.normal(0.0022, 0.0072, size=t_full)
        good_oos = good_full[-180:]
        eq_good = np.cumprod(1.0 + good_full)
        call_idx = {"n": 0}

        def _fake_healthy_cta(*args: Any, **kwargs: Any) -> dict[str, Any]:
            idx_now = call_idx["n"]
            call_idx["n"] += 1
            if idx_now == 0:
                rets_use = good_full
                oos_use = good_oos
                eq_use = eq_good
                is_sr, oos_sr = 2.8, 3.6
                oos_passed = True
            else:
                peer_rng = np.random.default_rng(700 + idx_now)
                rets_use = peer_rng.normal(-0.0001, 0.009, size=t_full)
                oos_use = rets_use[-180:]
                eq_use = np.cumprod(1.0 + rets_use)
                is_sr, oos_sr = 0.2, -0.1
                oos_passed = False
            return {
                "ok": True,
                "bars_per_year": 252.0,
                "total_bars": t_full,
                "oos_bar_returns": oos_use.tolist(),
                "curves": [
                    {
                        "t": 1_730_000_000 + i * 86400,
                        "is_oos": i >= (t_full - 180),
                        "hifi_ret": float(rets_use[i]),
                        "hifi_eq": float(eq_use[i]),
                        "hifi_turn": 0.03,
                    }
                    for i in range(t_full)
                ],
                "stage_b_in_sample_80": {"sharpe": is_sr, "max_drawdown_pct": 3.5, "total_return_pct": 22.0 if idx_now == 0 else 1.0},
                "stage_b_oos_20": {
                    "sharpe": oos_sr,
                    "max_drawdown_pct": 2.8,
                    "total_return_pct": float((np.prod(1.0 + oos_use) - 1.0) * 100.0),
                    "dsr_prob": 0.94 if idx_now == 0 else 0.10,
                    "n_obs": int(oos_use.size),
                },
                "stage_b_hifi_full": {"sharpe": oos_sr, "max_drawdown_pct": 3.8, "total_return_pct": 42.0 if idx_now == 0 else -2.0, "dsr_prob": 0.95 if idx_now == 0 else 0.10},
                "oos_audit": {"passed_oos_gate": oos_passed, "verdict_cn": "pass" if oos_passed else "fail"},
                "three_tier_bridge": {},
                "latest_sim_allocation": [{"symbol": "SPY", "side": "LONG", "weight_pct": 30.0}],
            }

        monkeypatch.setattr(ai_central_dispatcher, "run_pure_math_cta_pipeline", _fake_healthy_cta)
        # 此用例只测竞技场接线，短面板不足五折。先验证无法重训时必须阻断，再模拟通过。
        def _invalid_fold(*args, **kwargs):
            raise ValueError("训练样本不足")

        monkeypatch.setattr(ai_central_dispatcher, "evaluate_nested_walk_forward", _invalid_fold)
        monkeypatch.setattr(
            shadow_paper_bridge,
            "get_shadow_paper_bridge",
            lambda **kw: real_bridge,
        )

        disp = ResearchCentralDispatcher(base_dir=base, warehouse_path=db_path, proposals_path=tmp_path / "prop.json")
        disp.update_config({
            "market_mode": "tradfi",
            "interval": "1d",
            "auto_sync_if_stale": False,
            "use_llm": False,
            "auto_shadow_sync": True,
            "auto_propose_if_pass": False,
        })
        blocked = disp.run_cycle_sync(market="tradfi", interval="1h", use_llm=False, trigger="arena_sync_check")
        assert "NESTED_WF_UNAVAILABLE" in blocked["evolution"]["scientific_gate_reasons"]
        assert not blocked["evolution"]["promoted"]
        assert not real_bridge.arena_state_path.exists()
        monkeypatch.setattr(ai_central_dispatcher, "evaluate_nested_walk_forward",
                            lambda *a: {"ok": True, "passed": True, "n_folds": 5})
        call_idx["n"] = 0
        disp = ResearchCentralDispatcher(base_dir=tmp_path / "second", warehouse_path=db_path,
                                         proposals_path=tmp_path / "second.json")
        disp.update_config({"auto_sync_if_stale": False, "auto_shadow_sync": True, "auto_propose_if_pass": False})
        rep = disp.run_cycle_sync(market="tradfi", interval="1h", use_llm=False, trigger="arena_sync_check")
        assert rep["ok"] is True
        evo = rep["evolution"]
        assert evo["promoted"] is True
        assert evo["promotion_tier"] == "BACKTEST_SURVIVOR"
        assert evo["anti_degeneracy_verified"] is True
        assert evo["live_execution_enabled"] is False
        assert evo["champion"]["promotion_tier"] == "BACKTEST_SURVIVOR"
        assert evo["champion"]["anti_degeneracy_verified"] is True
        assert evo["champion"]["live_execution_enabled"] is False
        # 自动送入平行影子竞技场 slot_1，且不触碰实盘
        assert evo["arena_enrolled"] is not None
        assert evo["arena_enrolled"]["ok"] is True
        assert evo["arena_enrolled"]["slot_id"] == "slot_1"
        assert real_bridge.arena_state_path.exists()
