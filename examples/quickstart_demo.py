"""PrismQuant Zero-Key Interactive Quickstart Demo (Pure NumPy Core Pillars).

Run directly with zero API keys or external datasets:
    python examples/quickstart_demo.py

Demonstrates 3 core mathematical & microstructure execution pillars of PrismQuant:
  1. Causal 4-State Gaussian HMM Regime Detection (Zero Lookahead Forward Filter)
  2. Bailey-Lopez de Prado Deflated Sharpe Ratio (DSR) & Parameter Plateau Scoring
  3. Queue-Position-Aware Perp Maker Fill Simulation vs. OHLCV Illusion
"""

from __future__ import annotations

from pathlib import Path
import sys

_REPO_ROOT = Path(__file__).resolve().parents[1]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

import numpy as np

from quant_system.prism_core.alpha_x.queue_sim import QueueAwarePerpSimulator
from quant_system.research_os.hmm_regime import fit_hmm_regimes
from quant_system.research_os.overfit_metrics import (
    compute_deflated_sharpe_ratio,
    score_parameter_plateau,
)


def run_demo() -> None:
    rng = np.random.default_rng(2026)
    print("=" * 78)
    print("PrismQuant — Zero-Key Core Operators & Microstructure Quickstart")
    print("=" * 78)

    # 1. Causal 4-State Gaussian HMM Regime Detection (strictly zero-lookahead forward filter)
    closes = 100.0 * np.cumprod(1.0 + rng.normal(0.0005, 0.008, size=120))
    candles = [
        {
            "t": 1_700_000_000 + i * 900,
            "o": float(c * 0.999),
            "h": float(c * 1.006),
            "l": float(c * 0.994),
            "c": float(c),
            "v": 1_000_000.0,
        }
        for i, c in enumerate(closes)
    ]
    hmm = fit_hmm_regimes(candles, interval="15m", causal_only=True)
    print("\n[1] Causal 4-State Gaussian HMM Regime Identification (No Lookahead)")
    print(
        f"    Bars = {hmm['count']} | causal_mode = {hmm['causal_mode']} | "
        f"Current Regime = {hmm['current_regime']} (p={hmm['current_prob']:.3f})"
    )

    # 2. Bailey-Lopez de Prado Deflated Sharpe Ratio (DSR) & Neighborhood Plateau Scoring
    dsr_1 = compute_deflated_sharpe_ratio(1.15, n_obs=1260, n_trials=1)
    dsr_7974 = compute_deflated_sharpe_ratio(1.15, n_obs=1260, n_trials=7974)
    plat = score_parameter_plateau([0.92, 0.94, 0.95, 0.93, 0.91])
    cliff = score_parameter_plateau([0.12, 0.25, 0.95, 0.18, 0.05])
    print("\n[2] Anti-Overfitting: Deflated Sharpe Ratio (DSR) & Parameter Plateau")
    print(
        f"    Observed Sharpe 1.15 (5y daily): N=1 trial DSR = {dsr_1['dsr_pct']:.1f}% -> "
        f"N=7,974 trials DSR = {dsr_7974['dsr_pct']:.1f}% ({dsr_7974['verdict']})"
    )
    print(
        f"    Plateau = {plat['plateau_score']:.1f} ({plat['status']}) | "
        f"Spike = {cliff['plateau_score']:.1f} ({cliff['status']})"
    )

    # 3. Queue-Position-Aware Maker Simulator vs. OHLCV Touch-Fill Illusion
    sim = QueueAwarePerpSimulator(default_adverse_penalty_bps=2.5)
    order = sim.submit_maker_order(
        symbol="BTCUSDT",
        side="BUY",
        limit_price=90_000.0,
        order_notional_usd=25_000.0,
        queue_ahead_usd=120_000.0,
    )
    sim.on_trade_flow(symbol="BTCUSDT", trade_price=90_000.0, trade_notional_usd=80_000.0, taker_side="SELL")
    fill_after_80k = order.fill_ratio
    sim.on_trade_flow(symbol="BTCUSDT", trade_price=90_000.0, trade_notional_usd=55_000.0, taker_side="SELL")
    print("\n[3] Queue-Aware Maker Simulator vs. OHLCV Touch-Fill Illusion")
    print(
        f"    After $80k touch at limit ($120k ahead): Naive OHLCV = 100.0% filled | "
        f"Queue-Aware = {fill_after_80k * 100:.1f}% filled"
    )
    print(
        f"    After $135k at limit ($90,000)         : Queue-Aware Real Partial Fill = "
        f"{order.fill_ratio * 100:.1f}% (${order.filled_notional_usd:,.0f} / $25,000)"
    )
    print("\n" + "=" * 78)


if __name__ == "__main__":
    run_demo()
