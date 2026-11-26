"""Black-Swan Counterfactual Crisis & Merton Jump-Diffusion Sandbox (V5 Lab).

Runs 1,000+ vectorized counterfactual Monte Carlo paths over current holdings
(or a shadow swing target basket when paper account is 100% cash), combining:
  1. Merton (1976) Poisson Jump-Diffusion shocks;
  2. Politis-Romano (1994) Stationary Block Bootstrap empirical residuals;
  3. Crisis correlation compression + illiquidity bid-ask spread gap-through;
  4. Side-by-side comparison of Unhedged Buy-and-Hold vs PrismQuant's
     per-position hard stop (-8.5%) and daily circuit breaker (-8.0%).

Strictly offline ($0 API cost), zero lookahead bias, deterministic under ``seed``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(frozen=True)
class CrisisScenarioSpec:
    scenario_id: str
    title_en: str
    title_zh: str
    daily_drift: float
    vol_mult: float
    jump_intensity: float
    jump_mean: float
    jump_std: float
    corr_floor: float
    spread_bps: float
    beta_tilt: float = 1.0


BLACK_SWAN_SCENARIOS: dict[str, CrisisScenarioSpec] = {
    "merton_jump_crash": CrisisScenarioSpec(
        scenario_id="merton_jump_crash",
        title_en="Merton Jump-Diffusion Tail Shock",
        title_zh="默顿跳扩散突发性黑天鹅",
        daily_drift=-0.0040,
        vol_mult=2.20,
        jump_intensity=0.18,
        jump_mean=-0.055,
        jump_std=0.035,
        corr_floor=0.80,
        spread_bps=30.0,
        beta_tilt=1.10,
    ),
    "lehman_2008": CrisisScenarioSpec(
        scenario_id="lehman_2008",
        title_en="2008 Lehman Systemic Liquidity Freeze",
        title_zh="2008 雷曼系统性流动性冰封",
        daily_drift=-0.0135,
        vol_mult=3.05,
        jump_intensity=0.22,
        jump_mean=-0.062,
        jump_std=0.044,
        corr_floor=0.95,
        spread_bps=85.0,
        beta_tilt=1.20,
    ),
    "covid_2020": CrisisScenarioSpec(
        scenario_id="covid_2020",
        title_en="2020 Circuit-Breaker 4-Sigma Crash",
        title_zh="2020 熔断级 4-Sigma 连环跳空",
        daily_drift=-0.0155,
        vol_mult=3.50,
        jump_intensity=0.28,
        jump_mean=-0.072,
        jump_std=0.050,
        corr_floor=0.92,
        spread_bps=65.0,
        beta_tilt=1.18,
    ),
    "dotcom_2000": CrisisScenarioSpec(
        scenario_id="dotcom_2000",
        title_en="2000 Dot-Com High-Beta Meltdown",
        title_zh="2000 科网高估值泡沫坍塌",
        daily_drift=-0.0115,
        vol_mult=2.45,
        jump_intensity=0.12,
        jump_mean=-0.045,
        jump_std=0.032,
        corr_floor=0.78,
        spread_bps=38.0,
        beta_tilt=1.32,
    ),
    "rate_shock_2022": CrisisScenarioSpec(
        scenario_id="rate_shock_2022",
        title_en="2022 Aggressive Rate-Hike Drawdown",
        title_zh="2022 激进加息长周期回撤",
        daily_drift=-0.0075,
        vol_mult=1.85,
        jump_intensity=0.08,
        jump_mean=-0.032,
        jump_std=0.022,
        corr_floor=0.75,
        spread_bps=22.0,
        beta_tilt=1.15,
    ),
    "flash_crash_spread": CrisisScenarioSpec(
        scenario_id="flash_crash_spread",
        title_en="Intraday Flash Crash & 10x Spread Vacuum",
        title_zh="闪电崩盘与盘口枯竭 10× 滑点",
        daily_drift=-0.0055,
        vol_mult=2.65,
        jump_intensity=0.25,
        jump_mean=-0.068,
        jump_std=0.048,
        corr_floor=0.88,
        spread_bps=120.0,
        beta_tilt=1.15,
    ),
}

DEFAULT_SHADOW_BASKET: dict[str, float] = {
    "NVDA": 0.22,
    "AVGO": 0.20,
    "MSFT": 0.20,
    "META": 0.18,
    "QQQ": 0.20,
}

# Realistic baseline annualized volatilities for common US equity / ETF symbols
_SYMBOL_BASE_ANNUAL_VOL: dict[str, float] = {
    "SPY": 0.16,
    "QQQ": 0.21,
    "AAPL": 0.25,
    "MSFT": 0.24,
    "GOOGL": 0.28,
    "AMZN": 0.30,
    "META": 0.34,
    "NVDA": 0.46,
    "AVGO": 0.40,
    "AMD": 0.48,
    "MU": 0.50,
    "ORCL": 0.34,
    "INTC": 0.44,
    "TSLA": 0.54,
}


def list_crisis_scenarios() -> list[dict[str, Any]]:
    return [
        {
            "id": spec.scenario_id,
            "title_en": spec.title_en,
            "title_zh": spec.title_zh,
            "vol_mult": spec.vol_mult,
            "corr_floor": spec.corr_floor,
            "spread_bps": spec.spread_bps,
        }
        for spec in BLACK_SWAN_SCENARIOS.values()
    ]


def _stationary_bootstrap_indices(
    rng: np.random.Generator,
    t_obs: int,
    n_paths: int,
    horizon: int,
    restart_prob: float = 0.25,
) -> np.ndarray:
    """Politis & Romano (1994) Stationary Block Bootstrap index matrix (n_paths, horizon)."""
    idx = np.empty((n_paths, horizon), dtype=np.int64)
    idx[:, 0] = rng.integers(0, t_obs, size=n_paths)
    restarts = rng.random((n_paths, max(0, horizon - 1))) < restart_prob
    random_starts = rng.integers(0, t_obs, size=(n_paths, max(0, horizon - 1)))
    for step in range(1, horizon):
        prev_next = (idx[:, step - 1] + 1) % t_obs
        idx[:, step] = np.where(restarts[:, step - 1], random_starts[:, step - 1], prev_next)
    return idx


def run_black_swan_sandbox(
    *,
    scenario: str = "lehman_2008",
    portfolio_weights: dict[str, float] | None = None,
    initial_equity: float = 10_000.0,
    historical_returns: np.ndarray | None = None,
    hard_stop_pct: float = 0.085,
    daily_circuit_breaker_pct: float = 0.080,
    n_paths: int = 1000,
    horizon_days: int = 20,
    seed: int = 42,
) -> dict[str, Any]:
    """Run vectorized Merton Jump-Diffusion + Stationary Bootstrap stress simulation."""
    spec = BLACK_SWAN_SCENARIOS.get(str(scenario).strip().lower(), BLACK_SWAN_SCENARIOS["lehman_2008"])
    n_paths = int(min(5000, max(100, int(n_paths))))
    horizon_days = int(min(90, max(5, int(horizon_days))))
    eq0 = max(100.0, float(initial_equity))
    stop_lim = min(0.50, max(0.02, abs(float(hard_stop_pct))))
    cb_lim = min(0.50, max(0.02, abs(float(daily_circuit_breaker_pct))))

    clean_weights: dict[str, float] = {}
    if portfolio_weights:
        for sym, w in portfolio_weights.items():
            wf = float(w)
            if np.isfinite(wf) and wf > 1e-4:
                clean_weights[str(sym).strip().upper()] = wf

    if clean_weights:
        portfolio_source = "active_holdings"
    else:
        clean_weights = dict(DEFAULT_SHADOW_BASKET)
        portfolio_source = "shadow_target_basket"

    total_risk_w = sum(clean_weights.values())
    if total_risk_w > 1.0:
        clean_weights = {k: v / total_risk_w for k, v in clean_weights.items()}
        total_risk_w = 1.0
    cash_weight = max(0.0, 1.0 - total_risk_w)

    symbols = list(clean_weights.keys())
    n_assets = len(symbols)
    w_vec = np.array([clean_weights[s] for s in symbols], dtype=np.float64)

    base_daily_vols = np.array(
        [_SYMBOL_BASE_ANNUAL_VOL.get(s, 0.32) / np.sqrt(252.0) for s in symbols],
        dtype=np.float64,
    )
    high_beta_mask = np.array([1.0 if _SYMBOL_BASE_ANNUAL_VOL.get(s, 0.32) >= 0.30 else 0.82 for s in symbols])
    stressed_vols = base_daily_vols * spec.vol_mult * np.power(spec.beta_tilt, high_beta_mask)

    corr = np.full((n_assets, n_assets), spec.corr_floor, dtype=np.float64)
    np.fill_diagonal(corr, 1.0)
    chol = np.linalg.cholesky(corr + np.eye(n_assets) * 1e-8)

    rng = np.random.default_rng(int(seed))
    z_indep = rng.standard_normal((n_paths, horizon_days, n_assets))
    z_corr = z_indep @ chol.T
    diff_ret = (spec.daily_drift * high_beta_mask)[None, None, :] + z_corr * stressed_vols[None, None, :]

    # Blend Stationary Block Bootstrap empirical shocks if historical matrix supplied
    if (
        historical_returns is not None
        and isinstance(historical_returns, np.ndarray)
        and historical_returns.ndim == 2
        and historical_returns.shape[0] >= 10
        and historical_returns.shape[1] == n_assets
    ):
        clean_hist = np.nan_to_num(historical_returns, nan=0.0, posinf=0.0, neginf=0.0)
        centered = clean_hist - np.mean(clean_hist, axis=0, keepdims=True)
        boot_idx = _stationary_bootstrap_indices(rng, clean_hist.shape[0], n_paths, horizon_days)
        boot_shocks = centered[boot_idx] * spec.vol_mult
        diff_ret = 0.55 * diff_ret + 0.45 * boot_shocks

    # Merton Jump-Diffusion compound Poisson negative tail jumps (systemic + idiosyncratic)
    jump_counts = rng.poisson(spec.jump_intensity, size=(n_paths, horizon_days, 1))
    jump_sizes = rng.normal(spec.jump_mean, spec.jump_std, size=(n_paths, horizon_days, n_assets))
    jump_log = jump_counts * jump_sizes

    log_ret = np.clip(diff_ret + jump_log, -0.55, 0.35)
    simple_ret = np.expm1(log_ret)  # (n_paths, horizon_days, n_assets)

    spread_cost = (spec.spread_bps * 1e-4)

    # 1) Unhedged Buy-and-Hold Equity Evolution
    cum_price_rel = np.ones((n_paths, horizon_days + 1, n_assets), dtype=np.float64)
    for t in range(horizon_days):
        cum_price_rel[:, t + 1, :] = cum_price_rel[:, t, :] * (1.0 + simple_ret[:, t, :])
    unhedged_eq = eq0 * (cash_weight + np.tensordot(cum_price_rel, w_vec, axes=([2], [0])))

    # 2) PrismQuant Hard-Stop (-8.5%) & Daily Circuit-Breaker (-8.0%) Protected Evolution
    gated_eq = np.empty((n_paths, horizon_days + 1), dtype=np.float64)
    gated_eq[:, 0] = eq0
    pos_dollars = np.broadcast_to(eq0 * w_vec[None, :], (n_paths, n_assets)).copy()
    entry_dollars = pos_dollars.copy()
    cash_dollars = np.full(n_paths, eq0 * cash_weight, dtype=np.float64)
    alive_mask = np.ones((n_paths, n_assets), dtype=bool)
    first_stop_day = np.full(n_paths, -1, dtype=np.int32)

    for t in range(horizon_days):
        prev_eq = cash_dollars + np.sum(pos_dollars, axis=1)
        r_t = simple_ret[:, t, :]
        next_pos = np.where(alive_mask, pos_dollars * (1.0 + r_t), 0.0)

        # Per-position hard stop check (realistic gap-through + spread slippage)
        dd_from_entry = np.where(entry_dollars > 0, (next_pos - entry_dollars) / entry_dollars, 0.0)
        hit_stop = alive_mask & (dd_from_entry <= -stop_lim)
        if np.any(hit_stop):
            # If mild breach, stop out at -stop_lim - spread; if gap-through deeper than -stop_lim, exit at gapped price - spread!
            stop_floor_val = entry_dollars * (1.0 - stop_lim)
            realized_exit = np.minimum(next_pos, stop_floor_val) * (1.0 - spread_cost)
            cash_dollars += np.sum(np.where(hit_stop, realized_exit, 0.0), axis=1)
            next_pos = np.where(hit_stop, 0.0, next_pos)
            alive_mask = alive_mask & (~hit_stop)
            newly_stopped_paths = np.any(hit_stop, axis=1) & (first_stop_day < 0)
            first_stop_day[newly_stopped_paths] = t + 1

        provisional_eq = cash_dollars + np.sum(next_pos, axis=1)
        day_pnl_pct = np.where(prev_eq > 0, (provisional_eq - prev_eq) / prev_eq, 0.0)

        # Daily -8.0% circuit breaker liquidates remaining active risk into cash
        hit_cb = (day_pnl_pct <= -cb_lim) & np.any(alive_mask, axis=1)
        if np.any(hit_cb):
            cb_proceeds = np.sum(next_pos[hit_cb], axis=1) * (1.0 - spread_cost)
            cash_dollars[hit_cb] += cb_proceeds
            next_pos[hit_cb] = 0.0
            alive_mask[hit_cb] = False
            cb_first = hit_cb & (first_stop_day < 0)
            first_stop_day[cb_first] = t + 1

        pos_dollars = next_pos
        gated_eq[:, t + 1] = cash_dollars + np.sum(pos_dollars, axis=1)

    term_gated_ret = (gated_eq[:, -1] - eq0) / eq0
    term_unhedged_ret = (unhedged_eq[:, -1] - eq0) / eq0

    var99_gated = float(np.percentile(term_gated_ret, 1.0))
    tail_mask_g = term_gated_ret <= var99_gated
    cvar99_gated = float(np.mean(term_gated_ret[tail_mask_g])) if np.any(tail_mask_g) else var99_gated

    var99_unhedged = float(np.percentile(term_unhedged_ret, 1.0))
    tail_mask_u = term_unhedged_ret <= var99_unhedged
    cvar99_unhedged = float(np.mean(term_unhedged_ret[tail_mask_u])) if np.any(tail_mask_u) else var99_unhedged

    stop_saved_pct = max(0.0, float((cvar99_gated - cvar99_unhedged) * 100.0))
    triggered = first_stop_day > 0

    days_axis = list(range(horizon_days + 1))
    fan_chart = {
        "days": days_axis,
        "p5": [round(float(v), 2) for v in np.percentile(gated_eq, 5.0, axis=0)],
        "p25": [round(float(v), 2) for v in np.percentile(gated_eq, 25.0, axis=0)],
        "p50": [round(float(v), 2) for v in np.percentile(gated_eq, 50.0, axis=0)],
        "p75": [round(float(v), 2) for v in np.percentile(gated_eq, 75.0, axis=0)],
        "p95": [round(float(v), 2) for v in np.percentile(gated_eq, 95.0, axis=0)],
        "unhedged_p5": [round(float(v), 2) for v in np.percentile(unhedged_eq, 5.0, axis=0)],
        "unhedged_p50": [round(float(v), 2) for v in np.percentile(unhedged_eq, 50.0, axis=0)],
    }

    return {
        "scenario": spec.scenario_id,
        "scenario_title_en": spec.title_en,
        "scenario_title_zh": spec.title_zh,
        "portfolio_source": portfolio_source,
        "weights": {k: round(v, 4) for k, v in clean_weights.items()},
        "cash_weight": round(cash_weight, 4),
        "initial_equity": round(eq0, 2),
        "n_paths": n_paths,
        "horizon_days": horizon_days,
        "hard_stop_pct": round(stop_lim * 100.0, 2),
        "daily_circuit_breaker_pct": round(cb_lim * 100.0, 2),
        "var_99_pct": round(var99_gated * 100.0, 2),
        "cvar_99_pct": round(cvar99_gated * 100.0, 2),
        "unhedged_cvar_99_pct": round(cvar99_unhedged * 100.0, 2),
        "stop_saved_tail_pct": round(stop_saved_pct, 2),
        "median_terminal_return_pct": round(float(np.median(term_gated_ret)) * 100.0, 2),
        "unhedged_median_return_pct": round(float(np.median(term_unhedged_ret)) * 100.0, 2),
        "survival_above_85pct_prob": round(float(np.mean(term_gated_ret >= -0.15)) * 100.0, 1),
        "stop_trigger_rate_pct": round(float(np.mean(triggered)) * 100.0, 1),
        "median_first_stop_day": int(np.median(first_stop_day[triggered])) if np.any(triggered) else None,
        "fan_chart": fan_chart,
    }
