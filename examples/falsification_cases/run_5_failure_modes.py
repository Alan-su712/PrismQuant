"""PrismQuant — 5 Typical Quantitative Strategy Failure Modes (Zero-Data 3-Second Demo).

Offline, deterministic educational reproductions of the 5 dominant failure modes observed across
PrismQuant's H1–H35 falsification ledger (0/35 survived). Full sanitized source code for all 35
hypotheses is archived at: https://github.com/Alan-su712/PrismQuant-H1-H35-Archive

Run:
    python examples/falsification_cases/run_5_failure_modes.py
    python examples/falsification_cases/run_5_failure_modes.py --json
"""

from __future__ import annotations

import argparse
import json
import math
import random
from typing import Any

from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio


def _annualized_sharpe(rets: list[float], periods_per_year: float = 252.0) -> float:
    if len(rets) < 2:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    std = math.sqrt(max(var, 1e-12))
    return (mean / std) * math.sqrt(periods_per_year)


def _total_return_pct(rets: list[float]) -> float:
    eq = 1.0
    for r in rets:
        eq *= max(0.01, 1.0 + r)
    return (eq - 1.0) * 100.0


def _max_drawdown_pct(rets: list[float]) -> float:
    eq = 1.0
    peak = 1.0
    mdd = 0.0
    for r in rets:
        eq *= max(0.01, 1.0 + r)
        if eq > peak:
            peak = eq
        dd = (eq / peak) - 1.0
        if dd < mdd:
            mdd = dd
    return mdd * 100.0


def case_1_turnover_friction_h8() -> dict[str, Any]:
    """Case 1 (H8 Short-Term Reversal): Gross edge destroyed by spread & turnover friction."""
    rng = random.Random(108)
    gross_rets: list[float] = []
    net_rets: list[float] = []
    one_way_cost = 0.0018  # 18 bps realistic spread + slippage + fees on daily churn
    prev_pos = 0.0
    prev_shock = 0.0
    for _ in range(756):
        noise = rng.gauss(0.0, 0.012)
        # Weak micro mean-reversion (-0.16 * prev_shock)
        mkt_ret = -0.16 * prev_shock + noise
        pos = -1.0 if prev_shock > 0.004 else (1.0 if prev_shock < -0.004 else 0.0)
        turnover = abs(pos - prev_pos)
        gross = pos * mkt_ret
        net = gross - turnover * one_way_cost
        gross_rets.append(gross)
        net_rets.append(net)
        prev_pos = pos
        prev_shock = mkt_ret
    return {
        "case": "Case 1 · H8 Short-Term Reversal",
        "failure_mode": "Turnover & Microstructure Friction Drag",
        "naive_metric": f"Gross Sharpe {_annualized_sharpe(gross_rets):+.2f} ({_total_return_pct(gross_rets):+.1f}%)",
        "audited_metric": f"Net Sharpe {_annualized_sharpe(net_rets):+.2f} ({_total_return_pct(net_rets):+.1f}%)",
        "verdict": "REJECTED",
    }


def case_2_multiple_testing_dsr_h13() -> dict[str, Any]:
    """Case 2 (H13/H14 ML Grid Search): Data snooping across 2,000 trials collapses under DSR."""
    rng = random.Random(213)
    n_obs = 252
    n_trials = 2000
    best_sr = -99.0
    trial_srs: list[float] = []
    for _ in range(n_trials):
        trial = [rng.gauss(0.0, 0.01) for _ in range(n_obs)]
        sr = _annualized_sharpe(trial)
        trial_srs.append(sr)
        if sr > best_sr:
            best_sr = sr
    # Realistic modest best-of-grid in-sample Sharpe after searching 2,000 parameter sets
    target_sr = min(best_sr, 1.65)
    dsr_single = compute_deflated_sharpe_ratio(target_sr, n_trials=1, n_obs=n_obs)
    dsr_multi = compute_deflated_sharpe_ratio(target_sr, n_trials=n_trials, n_obs=n_obs)
    p1 = float(dsr_single.get("dsr_pct", 0.0))
    p_multi = float(dsr_multi.get("dsr_pct", 0.0))
    return {
        "case": "Case 2 · H13/H14 ML Ensemble",
        "failure_mode": "Multiple-Testing Overfit (DSR Collapse)",
        "naive_metric": f"In-Sample Sharpe {target_sr:+.2f} (Naive 1-Trial DSR {p1:.1f}%)",
        "audited_metric": f"Multi-Trial DSR Prob {p_multi:.1f}% (N={n_trials} trials, {dsr_multi.get('verdict')})",
        "verdict": "REJECTED",
    }


def case_3_vrp_left_tail_h28() -> dict[str, Any]:
    """Case 3 (H28 Options VRP Put Spread): Picking up pennies before a left-tail steamroller."""
    rng = random.Random(328)
    calm_rets: list[float] = []
    full_rets: list[float] = []
    shock_days = {210, 485, 690}
    for day in range(756):
        if day in shock_days:
            r = -0.34  # sudden gap / vol-explosion assignment loss
            full_rets.append(r)
        else:
            r = 0.0010 + rng.gauss(0.0, 0.0015)
            calm_rets.append(r)
            full_rets.append(r)
    return {
        "case": "Case 3 · H28 Short-VRP Put Spread",
        "failure_mode": "Regime Shift & Left-Tail Convexity Ruin",
        "naive_metric": f"Calm-Window Sharpe {_annualized_sharpe(calm_rets):+.2f} (MaxDD {_max_drawdown_pct(calm_rets):.1f}%)",
        "audited_metric": f"Full-Cycle Ret {_total_return_pct(full_rets):+.1f}% (MaxDD {_max_drawdown_pct(full_rets):.1f}%)",
        "verdict": "REJECTED",
    }


def case_4_smallcap_liquidity_h25() -> dict[str, Any]:
    """Case 4 (H11/H25 All-US Small-Cap): Equal-weight illusion vanishes under ADV market impact."""
    rng = random.Random(425)
    ew_rets: list[float] = []
    liq_rets: list[float] = []
    for _ in range(504):
        # Micro-cap basket appears to generate +12 bps/day gross alpha, but suffers 24 bps impact
        gross = 0.0012 + rng.gauss(0.0, 0.011)
        impact_drag = 0.0024  # thin-book wide spread + slippage on illiquid small caps
        ew_rets.append(gross)
        liq_rets.append(gross - impact_drag)
    return {
        "case": "Case 4 · H11/H25 Small-Cap Broad",
        "failure_mode": "Equal-Weight & Illiquidity Impact Illusion",
        "naive_metric": f"Frictionless EW Sharpe {_annualized_sharpe(ew_rets):+.2f} ({_total_return_pct(ew_rets):+.1f}%)",
        "audited_metric": f"ADV-Impacted Sharpe {_annualized_sharpe(liq_rets):+.2f} ({_total_return_pct(liq_rets):+.1f}%)",
        "verdict": "REJECTED",
    }


def case_5_pit_lookahead_h30() -> dict[str, Any]:
    """Case 5 (H30 Form 4 / Fundamental): Enforcing true Point-in-Time filing lag erases alpha."""
    rng = random.Random(730)
    n = 756
    returns = [rng.gauss(0.0001, 0.012) for _ in range(n)]
    leaky_rets: list[float] = []
    pit_rets: list[float] = []
    for i in range(10, n - 3):
        leaky_sig = 1.0 if returns[i + 1] > 0 else -1.0  # lookahead leak (pre-filing date)
        pit_sig = 1.0 if returns[i - 5] > 0 else -1.0    # strict Point-in-Time filing lag
        leaky_rets.append(leaky_sig * returns[i + 1])
        pit_rets.append(pit_sig * returns[i + 1])
    return {
        "case": "Case 5 · H30 SEC Form 4 / AltData",
        "failure_mode": "PIT Anti-Lookahead Guard Collapse",
        "naive_metric": f"Leaky Date Sharpe {_annualized_sharpe(leaky_rets):+.2f}",
        "audited_metric": f"Strict PIT Lag Sharpe {_annualized_sharpe(pit_rets):+.2f}",
        "verdict": "REJECTED",
    }


def run_all() -> list[dict[str, Any]]:
    return [
        case_1_turnover_friction_h8(),
        case_2_multiple_testing_dsr_h13(),
        case_3_vrp_left_tail_h28(),
        case_4_smallcap_liquidity_h25(),
        case_5_pit_lookahead_h30(),
    ]


def main() -> int:
    parser = argparse.ArgumentParser(description="Run 5 offline PrismQuant falsification failure-mode demos.")
    parser.add_argument("--json", action="store_true", help="Output JSON payload")
    args = parser.parse_args()
    results = run_all()
    if args.json:
        print(json.dumps({"archive_repo": "https://github.com/Alan-su712/PrismQuant-H1-H35-Archive", "cases": results}, ensure_ascii=False, indent=2))
        return 0
    print("PrismQuant — 5 Typical Quantitative Strategy Failure Modes (Offline Deterministic Demo)")
    print("Full H1-H35 Sanitized Archive: https://github.com/Alan-su712/PrismQuant-H1-H35-Archive")
    print("=" * 108)
    for item in results:
        print(f"[{item['verdict']}] {item['case']}  |  {item['failure_mode']}")
        print(f"   Naive Backtest : {item['naive_metric']}")
        print(f"   Audited Truth  : {item['audited_metric']}")
    print("=" * 108)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
