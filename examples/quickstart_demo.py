"""PrismQuant Zero-Key Interactive Quickstart Demo (Pure NumPy + Dual Kernels).

Run directly with zero API keys or external datasets:
    python examples/quickstart_demo.py

Demonstrates 5 core mathematical & anti-overfitting pillars of PrismQuant:
  1. Exact Vietoris-Rips H_0 / H_1 Persistent Homology (Z_2 boundary column reduction)
  2. Order-3 Rough Path Signatures (Chen's Identity) & Hermitian Levy-Area Lead-Lag
  3. Log-Domain Debiased Sinkhorn Divergence & Entropic-WDRO Portfolio Allocation
  4. PrismFlow-TradFi PitGate Zero-Lookahead AST + Deflated Sharpe Ratio (DSR)
  5. PrismPulse-Crypto Queue-Position-Aware Maker Fill Simulation vs. OHLCV Illusion
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import numpy as np

from quant_system.data.bars import Bar
from quant_system.experimental.entropic_wdro import ledoit_wolf_shrinkage_corr, solve_entropic_wdro_weights
from quant_system.experimental.overfitting_audit import compute_deflated_sharpe_ratio
from quant_system.experimental.rough_signature import (
    chen_combine_sig3,
    compute_truncated_signature_3,
    hermitian_lead_lag_step,
)
from quant_system.experimental.tda_homology import vietoris_rips_h0_h1_persistence
from quant_system.experimental.wasserstein_manifold import sinkhorn_divergence_log_stabilized
from quant_system.prism_core.pulse_kernel.queue_sim_engine import QueueAwarePerpSimulator
from quant_system.tradfi_kernel.ast_engine import bars_dict_to_panel, compile_expression


def run_demo() -> None:
    rng = np.random.default_rng(2026)
    print("=" * 78)
    print("PrismQuant — Zero-Key Mathematical Operators & Anti-Overfitting Quickstart")
    print("=" * 78)

    # 1. Exact Vietoris-Rips H_0 / H_1 Persistent Homology over Z_2
    gaussian_cloud = rng.normal(0.0, 0.35, size=(28, 2))
    angles = np.linspace(0.0, 2.0 * np.pi, 28, endpoint=False)
    loop_cloud = np.column_stack([np.cos(angles), np.sin(angles)]) + rng.normal(0.0, 0.06, size=(28, 2))

    tda_noise = vietoris_rips_h0_h1_persistence(gaussian_cloud, max_edge_quantile=0.70)
    tda_loop = vietoris_rips_h0_h1_persistence(loop_cloud, max_edge_quantile=0.70)
    print("\n[1] Exact Vietoris-Rips H_0 / H_1 Persistent Homology (Z_2 Elder Rule)")
    print(f"    Gaussian Noise Cloud -> H_1 loop norm: {tda_noise['h1_l2_norm']:.4f} | Instability: {tda_noise['instability']:.4f}")
    print(f"    Cyclic Manifold Loop -> H_1 loop norm: {tda_loop['h1_l2_norm']:.4f} | Instability: {tda_loop['instability']:.4f}")

    # 2. Depth-3 Truncated Path Signature (Chen's Identity) & Hermitian Levy-Area Lead-Lag
    path_full = np.cumsum(rng.normal(0.0, 0.02, size=(25, 3)), axis=0)
    sig_full = compute_truncated_signature_3(path_full)
    sig_joined = chen_combine_sig3(
        compute_truncated_signature_3(path_full[:13]),
        compute_truncated_signature_3(path_full[12:]),
    )
    chen_max_err = max(float(np.max(np.abs(a - b))) for a, b in zip(sig_full, sig_joined))

    leader_ret = rng.normal(0.0, 0.015, size=120)
    follower_1 = np.roll(leader_ret, 1) * 0.85 + rng.normal(0.0, 0.003, size=120)
    follower_2 = np.roll(leader_ret, 1) * 0.75 + np.roll(leader_ret, 2) * 0.35 + rng.normal(0.0, 0.003, size=120)
    follower_1[0] = 0.0
    follower_2[:2] = 0.0
    ll_res = hermitian_lead_lag_step(np.column_stack([leader_ret, follower_1, follower_2]))
    names = ("LEADER_A", "FOLLOWER_B1", "FOLLOWER_B2")
    print("\n[2] Order-3 Rough Path Signature & Hermitian Levy-Area Lead-Lag")
    print(f"    Chen's Identity Tensor Concatenation Max Error : {chen_max_err:.2e}")
    print(f"    Detected Top Spectral Leader                   : {names[ll_res['top_leader_idx']]}")

    # 3. Log-Stabilized Debiased Sinkhorn & Entropic-WDRO Allocation
    s_self = sinkhorn_divergence_log_stabilized(gaussian_cloud, gaussian_cloud, reg=0.20)
    s_shift = sinkhorn_divergence_log_stabilized(gaussian_cloud, loop_cloud, reg=0.20)
    f_common = rng.normal(0.0, 0.012, size=(120, 1))
    # Assets 0 & 1 are near-duplicate crowded clones; Asset 2 is an orthogonal diversifier
    rets_3 = np.hstack([
        f_common + rng.normal(0.0, 0.003, size=(120, 1)),
        f_common + rng.normal(0.0, 0.003, size=(120, 1)),
        rng.normal(0.0, 0.012, size=(120, 1)),
    ])
    corr_lw, delta_lw = ledoit_wolf_shrinkage_corr(rets_3)
    weights = solve_entropic_wdro_weights(
        scores=np.array([80.0, 80.0, 80.0]),
        lcb_edges=np.array([0.02, 0.02, 0.02]),
        corr_mat=corr_lw,
        vols=np.array([0.22, 0.22, 0.22]),
        budget=1.0,
        min_weight=0.05,
        max_weight=0.65,
        wasserstein_ambiguity=1.2,
    )
    print("\n[3] Debiased Sinkhorn Divergence & Entropic-WDRO Crowding De-duplication")
    print(f"    Sinkhorn S_eps(X, X) = {s_self:.6f} | S_eps(Noise, Loop) = {s_shift:.4f}")
    print(f"    Ledoit-Wolf Shrinkage delta = {delta_lw:.3f}")
    print(f"    Equal-Score Weights (Clone1, Clone2, Orthogonal3) = {[round(float(w), 4) for w in weights]}")

    # 4. PrismFlow PitGate Compiler & Multiple-Testing Deflated Sharpe Ratio (DSR)
    t0 = datetime(2024, 1, 2, tzinfo=timezone.utc)
    bars_map = {}
    for sym_i, sym in enumerate(("SPY", "QQQ", "NVDA", "MSFT")):
        px = 100.0 + np.cumsum(rng.normal(0.08 * (sym_i + 1), 1.1, size=90))
        bars_map[sym] = [
            Bar(symbol=sym, timestamp=t0 + timedelta(days=d), open=float(p), high=float(p * 1.01), low=float(p * 0.99), close=float(p), volume=1e6)
            for d, p in enumerate(px)
        ]
    panel_ctx = bars_dict_to_panel(bars_map)
    ast_node = compile_expression("PitGate(CSZScore(Ret($close, 20) / Std(Ret($close, 1), 20)), 1)")
    score_tensor = ast_node.evaluate(panel_ctx)
    dsr_1 = compute_deflated_sharpe_ratio(1.15, n_obs=1260, n_trials=1)
    dsr_7974 = compute_deflated_sharpe_ratio(1.15, n_obs=1260, n_trials=7974)
    print("\n[4] PrismFlow PitGate AST & Bailey-Lopez de Prado DSR (Why 0/35 Passed)")
    print(f"    Compiled AST required_lookback = {ast_node.required_lookback} bars | Output Tensor = {score_tensor.shape}")
    print(f"    Observed Sharpe 1.15 (5y daily): N=1 trial DSR = {dsr_1['dsr_pct']:.1f}% -> N=7,974 trials DSR = {dsr_7974['dsr_pct']:.1f}% ({dsr_7974['verdict']})")

    # 5. PrismPulse Queue-Position-Aware Maker Simulator vs. OHLCV Touch-Fill Illusion
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=2.5)
    order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=90_000.0,
        order_notional_usd=25_000.0,
        queue_ahead_usd=120_000.0,
    )
    # Step A: Trade touches $90,000 with $80k sell volume (< $120k queue ahead -> 0% real fill, whereas OHLCV claims 100%!)
    sim.on_trade_flow(symbol="BTCUSDT", trade_price=90_000.0, trade_notional_usd=80_000.0, taker_side="SELL")
    fill_after_80k = order.fill_ratio
    # Step B: Another $55k at $90,000 drains remaining $40k queue and partially fills $15k of our $25k order (60.0%)
    sim.on_trade_flow(symbol="BTCUSDT", trade_price=90_000.0, trade_notional_usd=55_000.0, taker_side="SELL")
    print("\n[5] PrismPulse Queue-Aware Maker Simulator vs. OHLCV Touch-Fill Illusion")
    print(f"    After $80k touch at limit ($120k ahead): Naive OHLCV = 100.0% filled | Queue-Aware = {fill_after_80k * 100:.1f}% filled")
    print(f"    After $135k at limit ($90,000)         : Queue-Aware Real Partial Fill = {order.fill_ratio * 100:.1f}% (${order.filled_notional_usd:,.0f} / $25,000)")
    print("\n" + "=" * 78)


if __name__ == "__main__":
    run_demo()
