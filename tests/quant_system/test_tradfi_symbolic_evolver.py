"""PrismFlow-TradFi V2 机构级算子、符号因子进化器与 DSR 门禁单元测试。"""

from __future__ import annotations

import time
import warnings
from datetime import datetime, timedelta, timezone

import numpy as np
import pytest

from quant_system.data.bars import Bar
from quant_system.tradfi_kernel import (
    EvolvedAlphaCandidate,
    PanelTensorContext,
    PrismFlowKernel,
    SymbolicAlphaEvolver,
    TradFiStrategyManifest,
    bars_dict_to_panel,
    compile_expression,
    compute_dsr_probability,
)
from quant_system.tradfi_kernel.symbolic_evolver import SEED_FORMULAS


def _make_momentum_panel_bars(
    *,
    n_bars: int = 180,
    symbols: tuple[str, ...] = ("AAPL", "MSFT", "NVDA", "GOOG", "AMZN", "META", "TSLA", "AVGO"),
    seed: int = 123,
    planted_drift: bool = True,
) -> dict[str, list[Bar]]:
    rng = np.random.default_rng(seed)
    base_ts = datetime(2024, 1, 2, 14, 30, tzinfo=timezone.utc)
    n_assets = len(symbols)
    bars_by_sym: dict[str, list[Bar]] = {s: [] for s in symbols}

    # 构造具横截面持续动量/特征强度的合成市场，便于验证进化引擎稳定捕获真实 Alpha
    prices = np.full(n_assets, 100.0, dtype=np.float64)
    prev_rets = np.zeros(n_assets, dtype=np.float64)
    asset_biases = np.linspace(-0.0018, 0.0022, n_assets) if planted_drift else np.zeros(n_assets)

    for t in range(n_bars):
        if planted_drift:
            # 自回归动量 + 截面分化收益，确保 IS 与 OOS 均存在真实可捕获动量信号
            rets = asset_biases + 0.25 * prev_rets + 0.009 * rng.standard_normal(n_assets)
        else:
            rets = 0.012 * rng.standard_normal(n_assets)

        prices = prices * np.maximum(1.0 + rets, 0.2)
        prev_rets = rets

        for j, sym in enumerate(symbols):
            close = float(prices[j])
            open_p = float(close / (1.0 + rets[j]))
            spread = abs(float(rng.normal(0.0, 0.004))) * close + 0.02
            high = max(open_p, close) + spread
            low = max(0.01, min(open_p, close) - spread)
            vol = float(200_000.0 * (1.0 + 0.15 * j + abs(rng.normal())))
            bars_by_sym[sym].append(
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
    return bars_by_sym


def test_decay_linear_exact_weights_and_causality() -> None:
    close = np.array(
        [
            [10.0, 100.0],
            [20.0, 200.0],
            [30.0, 300.0],
            [40.0, 400.0],
            [50.0, 500.0],
        ],
        dtype=np.float64,
    )
    ctx = PanelTensorContext(
        fields={"close": close},
        timestamps=list(range(5)),
        symbols=("A", "B"),
    )

    node = compile_expression("DecayLinear($close, 3)")
    assert node.required_lookback == 3
    res = node.evaluate(ctx)

    assert np.all(np.isnan(res[:2]))
    # 权重 = [1/6, 2/6, 3/6]
    # t=2: (1*10 + 2*20 + 3*30) / 6 = 140 / 6
    # t=3: (1*20 + 2*30 + 3*40) / 6 = 200 / 6
    # t=4: (1*30 + 2*40 + 3*50) / 6 = 260 / 6
    assert np.isclose(res[2, 0], 140.0 / 6.0)
    assert np.isclose(res[3, 0], 200.0 / 6.0)
    assert np.isclose(res[4, 0], 260.0 / 6.0)
    assert np.isclose(res[2, 1], 1400.0 / 6.0)

    # 严禁未来泄漏：篡改未来 t=4 绝不影响 t=2, 3
    close_mut = close.copy()
    close_mut[4, :] = 999999.0
    ctx_mut = PanelTensorContext(
        fields={"close": close_mut},
        timestamps=list(range(5)),
        symbols=("A", "B"),
    )
    res_mut = compile_expression("DecayLinear($close, 3)").evaluate(ctx_mut)
    assert np.allclose(res[:4], res_mut[:4], equal_nan=True)

    # w=1 与含 NaN/Inf 零警告测试
    close_dirty = close.copy()
    close_dirty[1, 0] = np.nan
    close_dirty[3, 1] = np.inf
    ctx_dirty = PanelTensorContext(
        fields={"close": close_dirty},
        timestamps=list(range(5)),
        symbols=("A", "B"),
    )
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        out_w1 = compile_expression("DecayLinear($close, 1)").evaluate(ctx_dirty)
        out_w3 = compile_expression("DecayLinear($close, 3)").evaluate(ctx_dirty)
    assert np.isnan(out_w1[1, 0])
    assert np.isnan(out_w1[3, 1])
    assert np.isnan(out_w3[2, 0])
    assert np.isnan(out_w3[4, 1])


def test_cs_neutralize_orthogonality_and_degenerate_safety() -> None:
    # row 0: 5 个正常标的，x = 2 + 3 * g + 噪声
    # row 1: 有效标的仅 2 个（< 3），应安全退化为去均值
    # row 2: g 为常数（std < 1e-12），应安全退化为去均值
    # row 3: 全 NaN
    # row 4: 含 Inf
    g = np.array(
        [
            [1.0, 2.0, 3.0, 4.0, 5.0],
            [1.0, 3.0, np.nan, np.nan, np.nan],
            [2.0, 2.0, 2.0, 2.0, 2.0],
            [np.nan, np.nan, np.nan, np.nan, np.nan],
            [1.0, 2.0, 3.0, 4.0, np.inf],
        ],
        dtype=np.float64,
    )
    x = np.array(
        [
            [5.5, 7.2, 12.1, 13.4, 17.8],
            [10.0, 14.0, 99.0, np.nan, np.nan],
            [1.0, 3.0, 5.0, 7.0, 9.0],
            [1.0, 2.0, 3.0, 4.0, 5.0],
            [2.0, 5.0, 7.0, 11.0, 13.0],
        ],
        dtype=np.float64,
    )
    ctx = PanelTensorContext(
        fields={"close": x, "volume": g},
        timestamps=list(range(5)),
        symbols=("S0", "S1", "S2", "S3", "S4"),
    )
    node = compile_expression("CSNeutralize($close, $volume)")
    assert node.required_lookback == 1

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        resid = node.evaluate(ctx)

    # row 0: 残差均值接近 0，且与 g 截面相关系数严格接近 0
    assert np.isclose(np.mean(resid[0]), 0.0, atol=1e-12)
    corr0 = np.corrcoef(resid[0], g[0])[0, 1]
    assert abs(corr0) < 1e-12

    # row 1: 仅 2 个共同非 NaN 标的 -> 退化为去均值 (10-12=-2, 14-12=+2)
    assert np.allclose(resid[1, :2], [-2.0, 2.0])
    assert np.all(np.isnan(resid[1, 2:]))

    # row 2: g 标准差为 0 -> 退化为去均值 x - 5 = [-4, -2, 0, 2, 4]
    assert np.allclose(resid[2], [-4.0, -2.0, 0.0, 2.0, 4.0])

    # row 3: 全 NaN
    assert np.all(np.isnan(resid[3]))

    # row 4: Inf 被屏蔽为 NaN，其余 4 资产仍正交
    assert np.isnan(resid[4, 4])
    corr4 = np.corrcoef(resid[4, :4], g[4, :4])[0, 1]
    assert abs(corr4) < 1e-12

    # 复合表达式编译测试：CSNeutralize(Ret($close, 20), Std(Ret($close, 1), 20))
    bars = _make_momentum_panel_bars(n_bars=60, symbols=("A", "B", "C", "D", "E"))
    p_ctx = bars_dict_to_panel(bars)
    mom_neut = compile_expression("CSNeutralize(Ret($close, 20), Std(Ret($close, 1), 20))")
    assert mom_neut.required_lookback == 21
    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        out_mom = mom_neut.evaluate(p_ctx)
    assert out_mom.shape == (60, 5)
    # t=30 截面与波动率正交
    vol_mat = compile_expression("Std(Ret($close, 1), 20)").evaluate(p_ctx)
    corr_t30 = np.corrcoef(out_mom[30], vol_mat[30])[0, 1]
    assert abs(corr_t30) < 1e-12


def test_genetic_operators_produce_100pct_compilable_causal_formulas() -> None:
    evolver = SymbolicAlphaEvolver()
    rng = np.random.default_rng(99)
    bars = _make_momentum_panel_bars(n_bars=70, symbols=("A", "B", "C", "D", "E", "F"))
    ctx = bars_dict_to_panel(bars)

    mutated: list[str] = []
    for i in range(40):
        f1 = SEED_FORMULAS[i % len(SEED_FORMULAS)]
        f2 = SEED_FORMULAS[(i + 5) % len(SEED_FORMULAS)]
        mutated.append(evolver.mutate_window(f1, rng, wrap_pit_gate=True))
        mutated.append(evolver.mutate_operator(f1, rng, wrap_pit_gate=True))
        mutated.append(evolver.crossover_blend(f1, f2, rng, wrap_pit_gate=True))
        mutated.append(evolver.mutate_negate(f1, wrap_pit_gate=True))

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        for formula in mutated:
            assert "PitGate(" in formula
            node = compile_expression(formula)
            mat = node.evaluate(ctx)
            assert mat.shape == ctx.shape
            assert not np.any(np.isinf(mat))


def test_dsr_monotonic_penalty_for_multiple_trials() -> None:
    # 固定 OOS Sharpe 与样本量，随着试验次数增大，多重挖矿惩罚必须单调严格增强（概率单调下降）
    probs = [
        compute_dsr_probability(oos_sharpe=1.6, n_obs=80, total_trials=k, trials_sharpe_std=0.5)
        for k in (1, 5, 20, 100, 500, 2000)
    ]
    assert all(0.0 <= p <= 1.0 for p in probs)
    for earlier, later in zip(probs, probs[1:]):
        assert earlier > later

    # 极高 Sharpe + 充足日频样本 -> 高置信；负/低 Sharpe + 多试验 -> 低置信；观测不足 -> 0
    assert compute_dsr_probability(3.5, n_obs=252, total_trials=10) > 0.99
    assert compute_dsr_probability(0.2, n_obs=252, total_trials=200) < 0.15
    assert compute_dsr_probability(1.5, n_obs=1, total_trials=10) == 0.0
    assert compute_dsr_probability(float("nan"), n_obs=50, total_trials=10) == 0.0

    # 量纲一致性校验：必须与 overfitting_audit.compute_deflated_sharpe_ratio（均除以 sqrt(252)）数值一致
    from quant_system.experimental.overfitting_audit import compute_deflated_sharpe_ratio

    ref = compute_deflated_sharpe_ratio(1.85, n_obs=504, n_trials=45, trials_sharpe_std=0.55)
    got = compute_dsr_probability(1.85, n_obs=504, total_trials=45, trials_sharpe_std=0.55, periods_per_year=252.0)
    assert abs(got - ref["dsr_prob"]) < 1e-3


def test_symbolic_alpha_evolver_end_to_end_and_zero_leakage() -> None:
    bars = _make_momentum_panel_bars(n_bars=180, seed=77, planted_drift=True)
    evolver = SymbolicAlphaEvolver()

    t0 = time.perf_counter()
    res = evolver.evolve(
        bars,
        generations=3,
        population_size=12,
        train_ratio=0.65,
        purge_bars=2,
        top_k=5,
        seed=42,
    )
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    # 性能要求：本地通常 < 80ms，共享 CI 2-vCPU 虚拟机留足抖动余量
    assert res["elapsed_ms"] < 500.0
    assert elapsed_ms < 750.0

    candidates = res["candidates"]
    assert 1 <= len(candidates) <= 5
    assert all(isinstance(c, EvolvedAlphaCandidate) for c in candidates)
    for c in candidates:
        d = c.to_dict()
        assert d["formula"] == c.formula
        compile_expression(c.formula)
        assert 0.0 <= c.deflated_sharpe_prob <= 1.0
        assert np.isfinite(c.is_mean_ic)
        assert np.isfinite(c.oos_mean_ic)
        assert np.isfinite(c.oos_ic_tstat)

    # 在显著植入院内/院外动量信号上应有因子通过 DSR 门禁
    assert any(c.passed_gate for c in candidates)
    assert res["passed_count"] >= 1
    assert res["total_trials"] >= len(SEED_FORMULAS)

    # 融合后的 TradFiStrategyManifest 可直接被 PrismFlowKernel 回测执行
    manifest = res["manifest"]
    assert isinstance(manifest, TradFiStrategyManifest)
    rec_weights = res["recommended_weights"]
    assert set(rec_weights.keys()) == set(bars.keys())
    assert all(w >= -1e-12 for w in rec_weights.values())
    assert sum(rec_weights.values()) <= manifest.gross_exposure + 1e-6

    kernel = PrismFlowKernel()
    bt = kernel.run_vectorized_backtest(bars, manifest=manifest)
    assert bt["final_equity"] > 0.0

    # 严格零 OOS 泄漏检验：篡改 OOS 区域 [split_idx, T) 价格后，进化过程中产生的所有 IS 统计与试验数必须完全不变
    ctx_orig = bars_dict_to_panel(bars)
    split_idx = res["split_idx"]
    fields_tampered = {k: v.copy() for k, v in ctx_orig.fields.items()}
    fields_tampered["close"][split_idx:] *= 2.5
    fields_tampered["high"][split_idx:] *= 2.5
    fields_tampered["low"][split_idx:] *= 2.5
    fields_tampered["open"][split_idx:] *= 2.5
    fields_tampered["vwap"][split_idx:] *= 2.5
    ctx_tampered = PanelTensorContext(
        fields=fields_tampered,
        timestamps=ctx_orig.timestamps,
        symbols=ctx_orig.symbols,
    )
    res_tampered = evolver.evolve(
        ctx_tampered,
        generations=3,
        population_size=12,
        train_ratio=0.65,
        purge_bars=2,
        top_k=5,
        seed=42,
    )
    assert res_tampered["total_trials"] == res["total_trials"]
    assert res_tampered["trials_sharpe_std"] == pytest.approx(res["trials_sharpe_std"])
    orig_is_map = {c.formula: c.is_mean_ic for c in res["candidates"]}
    tamp_is_map = {c.formula: c.is_mean_ic for c in res_tampered["candidates"]}
    # 所有共有候选的 IS Mean IC 必须比特级一致
    for f in set(orig_is_map) & set(tamp_is_map):
        assert orig_is_map[f] == pytest.approx(tamp_is_map[f], abs=1e-12)
