"""PrismFlow-TradFi 底层内核单元测试（AST 引擎、RMT 分配器、因果性与契约一致性）。"""

from __future__ import annotations

import warnings
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from quant_system.data.bars import Bar
from quant_system.tradfi_kernel import (
    PRESET_MANIFESTS,
    PanelTensorContext,
    PrismFlowKernel,
    SpectralManifoldAllocator,
    TradFiStrategyManifest,
    bars_dict_to_panel,
    compile_expression,
)


def _make_synthetic_bars(
    *,
    n_bars: int = 90,
    symbols: tuple[str, ...] = ("AAPL", "MSFT", "NVDA", "GOOG", "AMZN", "META"),
    seed: int = 42,
) -> dict[str, list[Bar]]:
    rng = np.random.default_rng(seed)
    base_ts = datetime(2024, 1, 2, 14, 30, tzinfo=timezone.utc)
    bars_by_sym: dict[str, list[Bar]] = {}
    for idx, sym in enumerate(symbols):
        drift = 0.0005 * (idx - 2)
        rets = drift + 0.015 * rng.standard_normal(n_bars)
        prices = 100.0 * np.cumprod(1.0 + rets)
        sym_bars: list[Bar] = []
        for t in range(n_bars):
            close = float(prices[t])
            open_p = float(prices[t - 1]) if t > 0 else close * 0.998
            spread = abs(float(rng.normal(0.0, 0.006))) * close + 0.05
            high = max(open_p, close) + spread
            low = max(0.01, min(open_p, close) - spread)
            vol = float(100_000.0 * (1.0 + 0.2 * idx + abs(rng.normal())))
            sym_bars.append(
                Bar(
                    symbol=sym,
                    timestamp=base_ts + timedelta(days=t),
                    open=open_p,
                    high=high,
                    low=low,
                    close=close,
                    volume=vol,
                )
            )
        bars_by_sym[sym] = sym_bars
    return bars_by_sym


def test_ast_compile_valid_and_security_rejection() -> None:
    node = compile_expression(
        "PitGate(CSZScore(($close - $open) / ($high - $low) + 0.5 * $vwap), lag_bars=1)"
    )
    assert node.required_lookback == 2

    # 安全除法测试：分母为 0 时绝不产生 Inf
    ctx = PanelTensorContext(
        fields={
            "open": np.array([[10.0, 20.0], [10.0, 20.0]]),
            "high": np.array([[10.0, 22.0], [11.0, 20.0]]),
            "low": np.array([[10.0, 20.0], [10.0, 20.0]]),
            "close": np.array([[10.0, 21.0], [10.5, 20.0]]),
            "volume": np.array([[100.0, 200.0], [120.0, 210.0]]),
            "vwap": np.array([[10.0, 21.0], [10.4, 20.0]]),
        },
        timestamps=[0, 1],
        symbols=["A", "B"],
    )
    div_node = compile_expression("($close - $open) / ($high - $low)")
    res = div_node.evaluate(ctx)
    assert not np.any(np.isinf(res))
    assert np.isnan(res[0, 0])
    assert np.isclose(res[0, 1], 0.5)

    malicious_formulas = [
        "",
        "   ",
        "__import__('os').system('echo pwn')",
        "eval('1+1')",
        "$close.mean()",
        "$close[0]",
        "$unknown_field + 1",
        "UnknownOp($close, 5)",
        "Mean($close, 0)",
        "Slope($close, 1)",
        "True + $close",
        "Mean(*[$close], 5)",
        "PitGate($close, **{'lag_bars': 1})",
        "[x for x in $close]",
        "$close ** 2",
    ]
    for bad in malicious_formulas:
        with pytest.raises(ValueError):
            compile_expression(bad)


def test_all_vectorized_operators_and_zero_warnings() -> None:
    t_len, n_assets = 40, 5
    rng = np.random.default_rng(7)
    close = 100.0 + np.cumsum(rng.normal(0.1, 1.2, size=(t_len, n_assets)), axis=0)
    # 注入全 NaN 行、单点 NaN 与常量区间以压测零 RuntimeWarning
    close[15, :] = np.nan
    close[18, 2] = np.nan
    volume = np.abs(rng.normal(1e5, 2e4, size=(t_len, n_assets))) + 10.0
    volume[15, :] = np.nan

    ctx = PanelTensorContext(
        fields={
            "open": close * 0.995,
            "high": close * 1.01,
            "low": close * 0.99,
            "close": close,
            "volume": volume,
            "vwap": close * 1.001,
        },
        timestamps=list(range(t_len)),
        symbols=[f"S{i}" for i in range(n_assets)],
    )

    formulas = [
        "Ref($close, 3)",
        "Delta($close, 3)",
        "Ret($close, 5)",
        "Mean($close, 6)",
        "Std($close, 6)",
        "EMA($close, 8)",
        "WilderRSI($close, 14)",
        "TsMax($high, 5)",
        "TsMin($low, 5)",
        "Slope($close, 7)",
        "RollingCorr($close, $volume, 10)",
        "KaufmanER($close, 8)",
        "CSRank($close)",
        "CSZScore($close)",
        "CSDemean($close)",
        "Winsorize($close, limit=2.5)",
        "PitGate($close, lag_bars=1)",
    ]

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        results = {f: compile_expression(f).evaluate(ctx) for f in formulas}

    for f, mat in results.items():
        assert mat.shape == (t_len, n_assets), f
        assert mat.dtype == np.float64, f
        assert not np.any(np.isinf(mat)), f

    # 横截面约束检查
    cs_rank = results["CSRank($close)"]
    assert np.all(np.isnan(cs_rank[15]))
    valid_rank = cs_rank[0]
    assert np.isclose(np.min(valid_rank), 0.0)
    assert np.isclose(np.max(valid_rank), 1.0)

    cs_z = results["CSZScore($close)"]
    assert np.all(np.isnan(cs_z[15]))
    assert np.all(np.abs(cs_z[np.isfinite(cs_z)]) <= 4.0 + 1e-12)

    cs_dm = results["CSDemean($close)"]
    assert np.isclose(np.sum(cs_dm[0]), 0.0, atol=1e-10)

    rsi = results["WilderRSI($close, 14)"]
    fin_rsi = rsi[np.isfinite(rsi)]
    assert fin_rsi.size > 0
    assert np.all((fin_rsi >= 0.0) & (fin_rsi <= 100.0))

    er = results["KaufmanER($close, 8)"]
    fin_er = er[np.isfinite(er)]
    assert fin_er.size > 0
    assert np.all((fin_er >= 0.0) & (fin_er <= 1.0))


def test_dag_cache_hits_and_lookback_deduction() -> None:
    expr1 = compile_expression("(Mean($close, 10) - Mean($close, 10)) + PitGate(Std($close, 10), lag_bars=2)")
    expr2 = compile_expression("CSZScore(Mean($close, 10)) + PitGate(Std($close, 10), 2)")
    assert expr1.required_lookback == 12
    assert expr2.required_lookback == 12

    corr_expr = compile_expression("RollingCorr(Ret($close, 3), $volume, 10)")
    assert corr_expr.required_lookback == (1 + 3) + 10 - 1

    bars = _make_synthetic_bars(n_bars=40, symbols=("A", "B", "C"))
    ctx = bars_dict_to_panel(bars)
    assert ctx.cache_hits == 0

    out1 = expr1.evaluate(ctx)
    hits_after_first = ctx.cache_hits
    assert hits_after_first >= 1  # Mean($close, 10) 在 expr1 内复用

    _ = expr2.evaluate(ctx)
    assert ctx.cache_hits > hits_after_first
    # expr1 里 Mean($close, 10) - Mean($close, 10) 有效位置恒为 0
    pit_std = compile_expression("PitGate(Std($close, 10), 2)").evaluate(ctx)
    mask = np.isfinite(out1) & np.isfinite(pit_std)
    assert np.allclose(out1[mask], pit_std[mask])


def test_strict_causality_zero_lookahead() -> None:
    bars_orig = _make_synthetic_bars(n_bars=80, symbols=("A", "B", "C", "D", "E"))
    cutoff = 45

    bars_tampered: dict[str, list[Bar]] = {}
    for sym, seq in bars_orig.items():
        mutated: list[Bar] = []
        for idx, bar in enumerate(seq):
            if idx >= cutoff:
                # 极端篡改未来 K 线价格与成交量
                factor = 10.0 if sym in ("A", "C") else 0.1
                mutated.append(
                    Bar(
                        symbol=bar.symbol,
                        timestamp=bar.timestamp,
                        open=bar.open * factor,
                        high=bar.high * factor,
                        low=bar.low * factor,
                        close=bar.close * factor,
                        volume=bar.volume * 50.0,
                    )
                )
            else:
                mutated.append(bar)
        bars_tampered[sym] = mutated

    # 1. 验证 AST 因子层在 t < cutoff 逐元素绝对无泄漏
    ctx_orig = bars_dict_to_panel(bars_orig)
    ctx_tamp = bars_dict_to_panel(bars_tampered)
    formula = (
        "PitGate(CSZScore(Slope($close, 10) + EMA($close, 8) + KaufmanER($close, 6)), lag_bars=2)"
    )
    node = compile_expression(formula)
    val_orig = node.evaluate(ctx_orig)
    val_tamp = node.evaluate(ctx_tamp)
    np.testing.assert_allclose(
        val_orig[:cutoff], val_tamp[:cutoff], rtol=0.0, atol=0.0, equal_nan=True
    )

    # 2. 验证 PitGate(x, lag_bars=2) 严格等于将信号滞后 2 步
    raw_sig = compile_expression("CSRank($close)").evaluate(ctx_orig)
    gated_sig = compile_expression("PitGate(CSRank($close), lag_bars=2)").evaluate(ctx_orig)
    assert np.all(np.isnan(gated_sig[:2]))
    np.testing.assert_allclose(gated_sig[2:], raw_sig[:-2], rtol=0.0, atol=0.0, equal_nan=True)

    # 3. 验证 Kernel 回测截断到 cutoff 与完整面板在历史阶段权益及目标权重一致
    bars_prefix = {sym: seq[:cutoff] for sym, seq in bars_orig.items()}
    kernel = PrismFlowKernel()
    manifest = PRESET_MANIFESTS["prismflow_qvm_momentum"]
    bt_full = kernel.run_vectorized_backtest(bars_orig, manifest=manifest)
    bt_tampered = kernel.run_vectorized_backtest(bars_tampered, manifest=manifest)
    bt_prefix = kernel.run_vectorized_backtest(bars_prefix, manifest=manifest)

    np.testing.assert_allclose(
        bt_full["equity_curve"][:cutoff],
        bt_tampered["equity_curve"][:cutoff],
        rtol=0.0,
        atol=1e-12,
    )
    np.testing.assert_allclose(
        bt_full["equity_curve"][:cutoff],
        bt_prefix["equity_curve"][:cutoff],
        rtol=0.0,
        atol=1e-12,
    )


def test_rmt_denoising_trace_conservation_and_psd() -> None:
    rng = np.random.default_rng(123)
    w_len, n_assets = 45, 8
    # 构造 1 个强市场因子 + 高斯随机噪声（N/W 显著存在噪声特征值）
    market = rng.normal(0.0, 0.015, size=(w_len, 1))
    noise = rng.normal(0.0, 0.01, size=(w_len, n_assets))
    returns = market * np.linspace(0.6, 1.4, n_assets)[None, :] + noise

    sample_cov = np.cov(returns, rowvar=False, ddof=1)
    allocator = SpectralManifoldAllocator()
    denoised_cov = allocator.denoise_covariance_rmt(returns)

    assert denoised_cov.shape == (n_assets, n_assets)
    np.testing.assert_allclose(denoised_cov, denoised_cov.T, atol=1e-12)
    # 迹守恒检验
    assert np.isclose(np.trace(denoised_cov), np.trace(sample_cov), rtol=1e-10)
    # 严格正定检验
    evals = np.linalg.eigvalsh(denoised_cov)
    assert np.all(evals > 0.0)

    # 优雅降级：单资产与样本极少时返回正定对角阵
    single_cov = allocator.denoise_covariance_rmt(returns[:, :1])
    assert single_cov.shape == (1, 1) and single_cov[0, 0] > 0.0
    tiny_cov = allocator.denoise_covariance_rmt(returns[:2, :5])
    assert tiny_cov.shape == (5, 5)
    assert np.all(np.linalg.eigvalsh(tiny_cov) > 0.0)


def test_spectral_allocator_constraints_and_turnover_smoothing() -> None:
    rng = np.random.default_rng(99)
    ret_win = rng.normal(0.0, 0.012, size=(50, 6))
    scores = np.array([2.5, 1.8, 0.9, 0.4, -0.5, -1.2])
    alloc = SpectralManifoldAllocator()

    w_fresh = alloc.allocate_weights(
        scores,
        ret_win,
        current_weights=None,
        top_k=3,
        max_weight=0.40,
        gross_exposure=0.90,
        turnover_penalty=0.20,
        use_rmt=True,
    )
    assert np.all(w_fresh >= 0.0)
    assert np.all(w_fresh <= 0.40 + 1e-12)
    assert np.isclose(np.sum(w_fresh), 0.90, atol=1e-10)
    assert np.all(w_fresh[3:] == 0.0)

    # 当仅有 2 个正分标的且 max_weight=0.30 时，总权重应被上限自然约束为 0.60 <= gross_exposure
    sparse_scores = np.array([1.5, 0.8, -0.2, -0.4, -0.9, -1.1])
    w_sparse = alloc.allocate_weights(
        sparse_scores,
        ret_win,
        top_k=5,
        max_weight=0.30,
        gross_exposure=1.0,
    )
    assert np.all(w_sparse <= 0.30 + 1e-12)
    assert np.isclose(np.sum(w_sparse), 0.60, atol=1e-10)

    # 验证换手率平滑确实朝 current_weights 收缩
    prev_w = np.array([0.0, 0.0, 0.0, 0.3, 0.3, 0.3])
    w_smooth = alloc.allocate_weights(
        scores,
        ret_win,
        current_weights=prev_w,
        top_k=3,
        max_weight=0.40,
        gross_exposure=0.90,
        turnover_penalty=0.50,
    )
    assert float(np.sum(np.abs(w_smooth - prev_w))) < float(np.sum(np.abs(w_fresh - prev_w)))


def test_manifest_backtest_and_live_target_consistency() -> None:
    bars = _make_synthetic_bars(n_bars=75)
    kernel = PrismFlowKernel()

    for preset_id in ("prismflow_qvm_momentum", "prismflow_lowvol_efficiency"):
        bt = kernel.run_vectorized_backtest(bars, manifest=preset_id)
        for key in (
            "cagr_pct",
            "sharpe",
            "max_drawdown_pct",
            "calmar",
            "mean_rank_ic",
            "ic_ir",
            "annualized_turnover",
            "final_equity",
            "latest_weights",
        ):
            assert key in bt
            if key != "latest_weights":
                assert np.isfinite(bt[key])

    # 验证相同截至时点与相同前驱持仓权重下，回测 latest_weights 与 evaluate_live_targets 完全一致
    custom = TradFiStrategyManifest(
        manifest_id="consistency_check",
        name="Consistency Check",
        description="每日调仓一致性验证契约",
        alpha_expressions=(
            ("PitGate(CSZScore(Ret($close, 5)), lag_bars=1)", 0.6),
            ("PitGate(CSRank(KaufmanER($close, 8)), lag_bars=1)", 0.4),
        ),
        rebalance_every_n_bars=1,
        top_k=4,
        max_weight=0.35,
        gross_exposure=1.0,
        cost_bps=5.0,
        use_rmt_denoising=True,
    )
    bt_full = kernel.run_vectorized_backtest(bars, manifest=custom)
    # 构造截至 T-2 持仓作为 T-1 前置持仓权重：
    # 先对前 T-1 根 K 线运行回测并按 T-2->T-1 收益自然漂移到 T-1 开盘前权重
    bars_prev = {sym: seq[:-1] for sym, seq in bars.items()}
    bt_prev = kernel.run_vectorized_backtest(bars_prev, manifest=custom)
    symbols = tuple(sorted(bars.keys()))
    prev_w = np.array([bt_prev["latest_weights"][s] for s in symbols], dtype=np.float64)
    step_ret = np.array(
        [(bars[s][-1].close - bars[s][-2].close) / bars[s][-2].close for s in symbols],
        dtype=np.float64,
    )
    drifted = prev_w * (1.0 + step_ret)
    drifted /= float(np.sum(drifted))
    drifted_map = {s: float(drifted[i]) for i, s in enumerate(symbols)}

    live = kernel.evaluate_live_targets(
        bars,
        manifest=custom,
        current_weights=drifted_map,
    )
    assert live["dag_cache_hits"] >= 0
    assert live["required_lookback"] == 10
    for s in symbols:
        assert np.isclose(
            live["target_weights"][s],
            bt_full["latest_weights"][s],
            rtol=0.0,
            atol=1e-12,
        )

    # 验证交易成本扣减效果（更高成本 bps 应导致严格更低或相等的期末净值）
    high_cost = TradFiStrategyManifest(
        manifest_id="high_cost",
        name="High Cost",
        description="High Cost Check",
        alpha_expressions=custom.alpha_expressions,
        rebalance_every_n_bars=1,
        top_k=4,
        max_weight=0.35,
        gross_exposure=1.0,
        cost_bps=25.0,
    )
    bt_high = kernel.run_vectorized_backtest(bars, manifest=high_cost)
    assert bt_high["final_equity"] < bt_full["final_equity"]


def test_bars_dict_to_panel_alignment_and_vwap() -> None:
    t0 = datetime(2024, 5, 1, 14, 30, tzinfo=timezone.utc)
    t1 = t0 + timedelta(days=1)
    t2 = t0 + timedelta(days=2)
    bars = {
        "B_SYM": [
            Bar("B_SYM", t0, 10.0, 12.0, 9.0, 11.0, 100.0),
            Bar("B_SYM", t2, 11.0, 13.0, 10.0, 12.0, 150.0),
        ],
        "A_SYM": [
            Bar("A_SYM", t0, 20.0, 22.0, 19.0, 21.0, 200.0),
            Bar("A_SYM", t1, 21.0, 24.0, 20.0, 23.0, 250.0),
        ],
    }
    ctx = bars_dict_to_panel(bars)
    assert ctx.symbols == ("A_SYM", "B_SYM")
    assert ctx.timestamps == (t0, t1, t2)
    assert ctx.shape == (3, 2)
    assert np.isnan(ctx.fields["close"][2, 0])
    assert np.isnan(ctx.fields["close"][1, 1])
    assert np.isclose(ctx.fields["vwap"][0, 1], (12.0 + 9.0 + 11.0) / 3.0)
