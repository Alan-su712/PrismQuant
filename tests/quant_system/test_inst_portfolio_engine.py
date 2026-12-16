"""PrismQuant 多机构组合回测引擎（institutional_portfolio_engine）全面离线确定性测试套件。

覆盖：
1. 零前视泄漏黄金测试（未来篡改 & 面板截断，3 套策略预设 `max abs diff == 0.0`）；
2. 2× 滑点压力单调性与独立调用一致性；
3. `aqr_man_hrp_vol_trend` 纯多头无负权重、总敞口 <= 1.0 且熊市自动减仓；
4. `twosigma_ortho_multi_alpha` 逐期截面正交化去共线性（TradFi 纯多头 & Crypto 多空）；
5. `lopez_meta_crypto_carry_trend` 因果 Meta-Labeling 与加密方向敏感真实资金费率；
6. 三重防过拟合门禁字段（`dsr`, `cscv_pbo`, `stress_2x`, `hrp_avg_effective_n`）与 JSON 契约；
7. PIT 面板对齐边界（晚上市不 bfill 不交易、零价/负价过滤、破产即停防线）。
"""

from __future__ import annotations

import copy
import json
import math
from typing import Any

import numpy as np
import pytest

from quant_system.research_os.institutional_portfolio_engine import (
    INSTITUTIONAL_STRATEGY_PRESETS,
    run_institutional_portfolio_backtest,
)


def _make_synthetic_panel(
    *,
    n_syms: int = 8,
    n_bars: int = 360,
    seed: int = 2026,
    interval_sec: int = 86400,
    drift_schedule: np.ndarray | None = None,
    with_crypto_fields: bool = False,
    late_listing_map: dict[int, int] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """生成 100% 确定性离线多资产合成面板（支持 TradFi / Crypto 衍生品字段与晚上市场景）。"""
    rng = np.random.default_rng(seed)
    base_ts = 1_700_000_000
    panel: dict[str, list[dict[str, Any]]] = {}

    # 构造共同市场因子 + 特质噪声，模拟真实相关性结构
    mkt_shock = rng.normal(0.0, 0.010, size=n_bars)
    if drift_schedule is None:
        drift_schedule = np.full(n_bars, 0.0007, dtype=np.float64)

    for j in range(n_syms):
        sym = f"SYM{j:02d}"
        beta = 0.85 if j < max(2, n_syms // 2) else 0.25
        idio_vol = 0.008 + 0.003 * (j % 4)
        idio_drift = 0.00025 * ((j % 5) - 2)
        shocks = rng.normal(0.0, idio_vol, size=n_bars)

        px = 100.0 + 10.0 * j
        oi_usd = 5e7 * (1.0 + 0.2 * j)
        start_bar = (late_listing_map or {}).get(j, 0)
        bars: list[dict[str, Any]] = []

        for t in range(n_bars):
            r_t = float(drift_schedule[t] * (1.0 if beta > 0.5 else 0.4) + idio_drift + beta * mkt_shock[t] + shocks[t])
            r_t = max(-0.25, min(0.25, r_t))
            px = max(1.0, px * math.exp(r_t))

            if t < start_bar:
                continue

            bar: dict[str, Any] = {
                "t": base_ts + t * interval_sec,
                "o": round(px * 0.999, 6),
                "h": round(px * 1.005, 6),
                "l": round(px * 0.995, 6),
                "c": round(px, 6),
                "v": round(float(1e5 * (1.0 + abs(r_t) * 20.0)), 2),
            }
            if with_crypto_fields:
                # 周期性多空资金费率拥挤度与 OI 波动，给 Carry/OI 因子提供真实信号区分度
                phase = 2.0 * math.pi * (t / 96.0) + 0.7 * j
                fr = 0.00015 * math.sin(phase) + 0.00005 * ((j % 3) - 1)
                oi_usd = max(1e6, oi_usd * math.exp(0.35 * r_t + float(rng.normal(0.0, 0.015))))
                bar["funding_rate"] = round(fr, 7)
                bar["oi_usd"] = round(oi_usd, 2)
            bars.append(bar)
        panel[sym] = bars
    return panel


def _tamper_panel_after_cut(
    panel: dict[str, list[dict[str, Any]]],
    cut_ts: int,
) -> dict[str, list[dict[str, Any]]]:
    """恶意篡改 `t >= cut_ts` 的全部未来价格、成交量、资金费率与 OI。"""
    tampered = copy.deepcopy(panel)
    for j, sym in enumerate(sorted(tampered.keys())):
        for k, bar in enumerate(tampered[sym]):
            if int(bar["t"]) >= cut_ts:
                # 极端反向剧震篡改（同时保持 c > 0 维持时间戳对齐）
                mult = 3.7 if ((k + j) % 2 == 0) else 0.19
                bar["c"] = round(max(0.5, float(bar["c"]) * mult), 6)
                bar["v"] = float(bar.get("v", 0.0)) * 12.0 + 999.0
                if "funding_rate" in bar:
                    bar["funding_rate"] = -0.004 if (j % 2 == 0) else 0.005
                if "oi_usd" in bar:
                    bar["oi_usd"] = float(bar["oi_usd"]) * (4.5 if (k % 2 == 0) else 0.2)
    return tampered


@pytest.mark.parametrize(
    ("preset", "market", "interval", "with_crypto"),
    [
        ("aqr_man_hrp_vol_trend", "tradfi_50", "1d", False),
        ("twosigma_ortho_multi_alpha", "tradfi_50", "1d", False),
        ("twosigma_ortho_multi_alpha", "crypto_broad", "1h", True),
        ("lopez_meta_crypto_carry_trend", "crypto_broad", "1h", True),
    ],
)
def test_zero_lookahead_gold_standard_all_presets(
    preset: str,
    market: str,
    interval: str,
    with_crypto: bool,
) -> None:
    """黄金零前视测试：篡改 `t >= cut` 未来价格/费率/OI，全部策略 `t < cut` 权重与收益 `max abs diff == 0.0`。"""
    iv_sec = 86400 if interval == "1d" else 3600
    panel = _make_synthetic_panel(
        n_syms=8,
        n_bars=340,
        seed=4201,
        interval_sec=iv_sec,
        with_crypto_fields=with_crypto,
    )
    cut = 240
    all_ts = sorted({int(b["t"]) for bars in panel.values() for b in bars})
    cut_ts = all_ts[cut]
    panel_tampered = _tamper_panel_after_cut(panel, cut_ts)

    # 额外构造截断面板（直接裁掉 t >= cut），验证绝不依赖全样本长度 T 或 oos_split_idx
    panel_truncated = {
        sym: [copy.deepcopy(b) for b in bars if int(b["t"]) < cut_ts]
        for sym, bars in panel.items()
    }

    res_orig = run_institutional_portfolio_backtest(
        panel,
        strategy_preset=preset,
        market=market,
        interval=interval,
        rebalance_bars=5,
        vol_target_ann=0.12,
        use_hrp=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_tamp = run_institutional_portfolio_backtest(
        panel_tampered,
        strategy_preset=preset,
        market=market,
        interval=interval,
        rebalance_bars=5,
        vol_target_ann=0.12,
        use_hrp=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_trunc = run_institutional_portfolio_backtest(
        panel_truncated,
        strategy_preset=preset,
        market=market,
        interval=interval,
        rebalance_bars=5,
        vol_target_ann=0.12,
        use_hrp=True,
        run_pbo_audit=False,
        run_stress_2x=False,
    )

    assert res_orig["ok"] and res_tamp["ok"] and res_trunc["ok"]

    w_orig = np.asarray(res_orig["target_weights_history"], dtype=np.float64)
    w_tamp = np.asarray(res_tamp["target_weights_history"], dtype=np.float64)
    w_trunc = np.asarray(res_trunc["target_weights_history"], dtype=np.float64)

    r_orig = np.asarray(res_orig["net_returns"], dtype=np.float64)
    r_tamp = np.asarray(res_tamp["net_returns"], dtype=np.float64)
    r_trunc = np.asarray(res_trunc["net_returns"], dtype=np.float64)

    eq_orig = np.asarray(res_orig["equity_curve"], dtype=np.float64)
    eq_tamp = np.asarray(res_tamp["equity_curve"], dtype=np.float64)

    # 验证确实产生了非平凡持仓，而非全零空仓蒙混过关
    assert float(np.sum(np.abs(w_orig[:cut]))) > 1.0
    # 篡改后 t >= cut 必须确实发生变化
    assert float(np.max(np.abs(r_orig[cut:] - r_tamp[cut:]))) > 1e-4

    # 黄金断言：t < cut 逐位完全一致，max abs diff == 0.0
    assert float(np.max(np.abs(w_orig[:cut] - w_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(r_orig[:cut] - r_tamp[:cut]))) == 0.0
    assert float(np.max(np.abs(eq_orig[:cut] - eq_tamp[:cut]))) == 0.0

    # 截断面板同样逐位完全一致（零全样本长度/切分点泄漏）
    assert float(np.max(np.abs(w_orig[:cut] - w_trunc))) == 0.0
    assert float(np.max(np.abs(r_orig[:cut] - r_trunc))) == 0.0


@pytest.mark.parametrize(
    ("preset", "market", "interval", "with_crypto"),
    [
        ("aqr_man_hrp_vol_trend", "tradfi_50", "1d", False),
        ("twosigma_ortho_multi_alpha", "tradfi_50", "1d", False),
        ("lopez_meta_crypto_carry_trend", "crypto_broad", "1h", True),
    ],
)
def test_stress_2x_slippage_monotonicity(
    preset: str,
    market: str,
    interval: str,
    with_crypto: bool,
) -> None:
    """2× 滑点压力单调性测试：摩擦翻倍后净收益严格单调非增，且与独立 slippage_mult=2.0 完全吻合。"""
    iv_sec = 86400 if interval == "1d" else 3600
    panel = _make_synthetic_panel(
        n_syms=8,
        n_bars=320,
        seed=7711,
        interval_sec=iv_sec,
        with_crypto_fields=with_crypto,
    )

    res_1x = run_institutional_portfolio_backtest(
        panel,
        strategy_preset=preset,
        market=market,
        interval=interval,
        rebalance_bars=5,
        vol_target_ann=0.14,
        fee_bps_one_way=8.0,
        slippage_mult=1.0,
        run_pbo_audit=False,
        run_stress_2x=True,
    )
    res_2x_direct = run_institutional_portfolio_backtest(
        panel,
        strategy_preset=preset,
        market=market,
        interval=interval,
        rebalance_bars=5,
        vol_target_ann=0.14,
        fee_bps_one_way=8.0,
        slippage_mult=2.0,
        run_pbo_audit=False,
        run_stress_2x=False,
    )

    assert res_1x["ok"] and res_2x_direct["ok"]
    assert res_1x["summary"]["total_turnover"] > 0.5

    s2 = res_1x["stress_2x"]
    assert s2["slippage_mult"] == pytest.approx(2.0)
    # 严格单调下降（存在非零正换手）
    assert s2["full_net_return_pct"] < res_1x["summary"]["full_net_return_pct"]
    assert s2["oos_net_return_pct"] <= res_1x["summary"]["oos_net_return_pct"]
    # 内置 stress_2x 与显式 slippage_mult=2.0 复跑完全一致
    assert s2["full_net_return_pct"] == pytest.approx(res_2x_direct["summary"]["full_net_return_pct"], abs=1e-6)
    assert s2["oos_net_return_pct"] == pytest.approx(res_2x_direct["summary"]["oos_net_return_pct"], abs=1e-6)
    assert s2["oos_sharpe"] == pytest.approx(res_2x_direct["summary"]["oos_sharpe"], abs=1e-6)


def test_aqr_man_hrp_long_only_cap_and_bear_deleveraging() -> None:
    """验证 `aqr_man_hrp_vol_trend` 纯多头无负权重、总敞口 <= 1.0 且在熊市显著自动减仓。"""
    n_bars = 420
    # 前 220 根强牛市，后 200 根持续深度熊市
    drift = np.concatenate([
        np.full(220, 0.0045, dtype=np.float64),
        np.full(200, -0.0065, dtype=np.float64),
    ])
    panel = _make_synthetic_panel(
        n_syms=10,
        n_bars=n_bars,
        seed=1357,
        drift_schedule=drift,
        with_crypto_fields=False,
    )

    res = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="aqr_man_hrp_vol_trend",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        vol_target_ann=0.14,
        use_hrp=True,
        run_pbo_audit=True,
        run_stress_2x=True,
    )

    assert res["ok"] is True
    w = np.asarray(res["target_weights_history"], dtype=np.float64)
    assert w.shape == (n_bars, 10)

    # 1) 严格纯多头，零负权重
    assert float(np.min(w)) >= 0.0
    assert res["summary"]["min_weight_actual"] >= 0.0

    # 2) 总敞口严格 <= 1.0
    gross = np.sum(np.abs(w), axis=1)
    assert float(np.max(gross)) <= 1.0 + 1e-12
    assert res["summary"]["max_gross_exposure"] <= 1.0 + 1e-12

    # 3) 牛市充分参与、熊市显著自动降仓退守现金
    bull_exposure = float(np.mean(gross[90:210]))
    bear_exposure = float(np.mean(gross[290:410]))
    assert bull_exposure > 0.35, f"牛市敞口过低: {bull_exposure}"
    assert bear_exposure < bull_exposure * 0.45, (
        f"熊市未有效减仓: bull={bull_exposure:.3f}, bear={bear_exposure:.3f}"
    )

    # 4) HRP 有效分散度 > 1
    assert res["summary"]["hrp_avg_effective_n"] > 2.0


def test_triple_gate_fields_and_json_contract_all_presets() -> None:
    """完整校验三大策略预设的三重防过拟合门禁字段（dsr / cscv_pbo / stress_2x / hrp_avg_effective_n）与 JSON 契约。"""
    assert INSTITUTIONAL_STRATEGY_PRESETS == (
        "aqr_man_hrp_vol_trend",
        "twosigma_ortho_multi_alpha",
        "lopez_meta_crypto_carry_trend",
        "bridgewater_antonacci_allweather",
    )

    panel_tradfi = _make_synthetic_panel(n_syms=8, n_bars=360, seed=9001, interval_sec=86400, with_crypto_fields=False)
    panel_crypto = _make_synthetic_panel(n_syms=8, n_bars=420, seed=9002, interval_sec=3600, with_crypto_fields=True)

    cases = [
        ("aqr_man_hrp_vol_trend", panel_tradfi, "tradfi_50", "1d", 1.5, 252.0),
        ("twosigma_ortho_multi_alpha", panel_tradfi, "tradfi_50", "1d", 1.5, 252.0),
        ("lopez_meta_crypto_carry_trend", panel_crypto, "crypto_broad", "1h", 5.0, 8760.0),
    ]

    required_top_keys = {
        "ok",
        "strategy_preset",
        "market",
        "db_market",
        "interval",
        "universe_size",
        "aligned_bars",
        "oos_split_idx",
        "oos_bars",
        "fee_bps_one_way",
        "slippage_mult",
        "summary",
        "dsr",
        "cscv_pbo",
        "stress_2x",
        "target_weights_history",
    }

    for preset, panel, market, interval, exp_fee, exp_ppy in cases:
        res = run_institutional_portfolio_backtest(
            panel,
            strategy_preset=preset,
            market=market,
            interval=interval,
            oos_ratio=0.20,
            rebalance_bars=5,
            vol_target_ann=0.12,
            use_hrp=True,
            run_pbo_audit=True,
            run_stress_2x=True,
            n_trials_audit=12,
        )
        assert res["ok"] is True
        assert required_top_keys.issubset(res.keys())
        assert res["strategy_preset"] == preset
        assert res["fee_bps_one_way"] == pytest.approx(exp_fee)
        assert res["periods_per_year"] == pytest.approx(exp_ppy)
        assert res["oos_split_idx"] + res["oos_bars"] == res["aligned_bars"]

        # Summary 核心指标 + HRP 分散度
        summ = res["summary"]
        for k in (
            "is_sharpe",
            "oos_sharpe",
            "full_sharpe",
            "oos_net_return_pct",
            "oos_max_dd_pct",
            "oos_calmar",
            "oos_annual_turnover",
            "hrp_avg_effective_n",
            "gp_alpha",
            "bankrupt",
        ):
            assert k in summ
        assert summ["hrp_avg_effective_n"] > 1.0

        # DSR 门禁字段
        dsr = res["dsr"]
        assert 0.0 <= float(dsr["dsr_prob"]) <= 1.0
        assert 0.0 <= float(dsr["dsr_pct"]) <= 100.0
        assert int(dsr["n_trials"]) >= 12
        assert int(dsr["n_obs"]) == res["oos_bars"]
        assert isinstance(dsr["verdict"], str)

        # CSCV / PBO 门禁字段
        pbo = res["cscv_pbo"]
        assert pbo["ok"] is True
        assert 0.0 <= float(pbo["pbo"]) <= 1.0
        assert 0.0 <= float(pbo["pbo_pct"]) <= 100.0
        assert int(pbo["n_combinations"]) > 0
        assert int(pbo["n_variants"]) == 9
        assert pbo["verdict"] in {"ROBUST_LOW_PBO", "MODERATE_PBO", "HIGH_OVERFIT_RISK"}

        # 2x 摩擦压力测试字段
        s2 = res["stress_2x"]
        for k in ("oos_net_return_pct", "oos_sharpe", "oos_max_dd_pct", "full_net_return_pct", "passed"):
            assert k in s2
        assert isinstance(s2["passed"], bool)

        # 策略专属审计指标检查
        if preset == "twosigma_ortho_multi_alpha":
            assert summ["ortho_corr_before"] is not None
            assert summ["ortho_corr_after"] is not None
            assert float(summ["ortho_corr_after"]) <= float(summ["ortho_corr_before"]) + 1e-6
            assert float(summ["ortho_corr_after"]) < 0.05
            # TradFi 版严格纯多头
            assert float(np.min(res["target_weights_history"])) >= 0.0

        if preset == "lopez_meta_crypto_carry_trend":
            assert res["use_meta_labeling"] is True
            assert summ["meta_avg_bet_size"] is not None
            assert 0.15 <= float(summ["meta_avg_bet_size"]) <= 1.0
            assert int(summ["meta_n_refits"]) >= 1

        # 剥离 target_weights_history 后必须完全 JSON 可序列化（无 numpy 标量泄漏）
        json_payload = {k: v for k, v in res.items() if k != "target_weights_history"}
        encoded = json.dumps(json_payload)
        assert len(encoded) > 100


def test_pit_alignment_late_listing_invalid_bars_and_bankruptcy_guard() -> None:
    """校验 PIT 严禁上市前 bfill 交易、非法零价/负价过滤，以及破产即停防线（nav <= 0.05）。"""
    late_start = 150
    panel = _make_synthetic_panel(
        n_syms=6,
        n_bars=260,
        seed=5512,
        late_listing_map={5: late_start},
    )
    # 注入非法零价与负价 K 线，验证安全过滤不崩溃
    panel["SYM00"].insert(10, {"t": panel["SYM00"][10]["t"] - 10, "c": 0.0, "v": 100.0})
    panel["SYM01"].insert(20, {"t": panel["SYM01"][20]["t"] - 10, "c": -5.0, "v": 100.0})

    res = run_institutional_portfolio_backtest(
        panel,
        strategy_preset="aqr_man_hrp_vol_trend",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=5,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res["ok"] is True
    sym_idx = res["symbols"].index("SYM05")
    w = np.asarray(res["target_weights_history"], dtype=np.float64)
    # SYM05 上市前（t < late_start）必须严格 0 权重，绝不回填提前交易
    assert float(np.max(np.abs(w[:late_start, sym_idx]))) == 0.0
    assert np.all(np.isfinite(w))

    # 极端暴跌破产防线测试：温和上涨满仓后在非调仓窗口内连续闪崩，触发 nav <= 0.05 停机
    crash_panel = _make_synthetic_panel(
        n_syms=4,
        n_bars=180,
        seed=6611,
        drift_schedule=np.full(180, 0.0025, dtype=np.float64),
    )
    # 调仓日 100 满仓后，101~110 连续暴跌至几乎归零（期间 rebalance_bars=20 无法调仓，必然击穿 0.05 防线）
    for sym, bars in crash_panel.items():
        for idx in range(101, len(bars)):
            bars[idx]["c"] = max(1e-4, float(bars[idx - 1]["c"]) * 0.20)

    res_bk = run_institutional_portfolio_backtest(
        crash_panel,
        strategy_preset="aqr_man_hrp_vol_trend",
        market="tradfi_50",
        interval="1d",
        rebalance_bars=20,
        vol_target_ann=0.50,
        fee_bps_one_way=0.0,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_bk["ok"] is True
    assert res_bk["bankrupt"] is True
    assert res_bk["summary"]["bankrupt"] is True
    assert float(res_bk["equity_curve"][-1]) <= 0.05
    w_bk = np.asarray(res_bk["target_weights_history"], dtype=np.float64)
    # 破产停机后末尾仓位必须全部归零锁定
    assert float(np.max(np.abs(w_bk[-10:]))) == 0.0


def test_crypto_funding_rate_directional_impact_and_invalid_preset() -> None:
    """验证加密持仓计入方向敏感资金费率（正费率对多头为成本、负费率对多头为顺风收益）与非法预设校验。"""
    panel_pos_fr = _make_synthetic_panel(
        n_syms=6,
        n_bars=260,
        seed=8821,
        interval_sec=3600,
        drift_schedule=np.full(260, 0.0025, dtype=np.float64),
        with_crypto_fields=True,
    )
    panel_neg_fr = copy.deepcopy(panel_pos_fr)
    for bars in panel_pos_fr.values():
        for b in bars:
            b["funding_rate"] = 0.0020  # 持续高正费率：纯多头持续付费
    for bars in panel_neg_fr.values():
        for b in bars:
            b["funding_rate"] = -0.0020  # 持续负费率：纯多头持续收 Carry

    r_pos = run_institutional_portfolio_backtest(
        panel_pos_fr,
        strategy_preset="aqr_man_hrp_vol_trend",
        market="crypto_broad",
        interval="1h",
        rebalance_bars=6,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    r_neg = run_institutional_portfolio_backtest(
        panel_neg_fr,
        strategy_preset="aqr_man_hrp_vol_trend",
        market="crypto_broad",
        interval="1h",
        rebalance_bars=6,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert r_pos["ok"] and r_neg["ok"]
    # 纯多头在高正费率下支付资金费（funding_pnl < 0），负费率下收取资金费（funding_pnl > 0）
    assert r_pos["summary"]["total_funding_pnl_pct"] < -0.5
    assert r_neg["summary"]["total_funding_pnl_pct"] > 0.5
    assert r_neg["summary"]["full_net_return_pct"] > r_pos["summary"]["full_net_return_pct"]

    with pytest.raises(ValueError, match="未知机构策略预设"):
        run_institutional_portfolio_backtest(panel_pos_fr, strategy_preset="non_existent_preset")
