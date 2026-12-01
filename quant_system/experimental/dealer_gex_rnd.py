"""OPRA Dealer Gamma Exposure (GEX) & Breeden-Litzenberger Risk-Neutral Density (V5 Lab).

Extracts two forward-looking microstructural / tail-risk surfaces from free Schwab
OPRA option chain snapshots ($0 marginal API cost):
  1. Net Dealer Gamma Exposure (GEX) profile across strikes:
       GEX(K) = (OI_call * Gamma_call - OI_put * Gamma_put) * 100 * S^2 * 0.01
     Locates Call Gamma Wall, Put Gamma Support Wall, and Zero-Gamma Flip Level.
  2. Breeden & Litzenberger (1978) model-free Risk-Neutral Density (RND):
       q(K) = exp(r * T) * d^2 C(K) / dK^2
     Computes implied skewness, excess kurtosis, and 30D left-tail crash probability
     P_Q(S_T <= 0.90 * S_0).
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd


_DEFAULT_SPOTS: dict[str, float] = {
    "SPY": 595.0,
    "QQQ": 515.0,
    "NVDA": 142.0,
    "AVGO": 172.0,
    "MU": 102.0,
    "MSFT": 428.0,
    "META": 590.0,
    "AAPL": 232.0,
    "AMD": 140.0,
    "ORCL": 182.0,
}


def _norm_cdf(x: np.ndarray) -> np.ndarray:
    from scipy.special import erf  # scipy is standard in scientific stack; fallback below if absent

    return 0.5 * (1.0 + erf(x / math.sqrt(2.0)))


def _norm_cdf_safe(x: np.ndarray) -> np.ndarray:
    try:
        return _norm_cdf(x)
    except Exception:  # noqa: BLE001
        return np.vectorize(lambda v: 0.5 * (1.0 + math.erf(float(v) / math.sqrt(2.0))))(x)


def _norm_pdf(x: np.ndarray) -> np.ndarray:
    return np.exp(-0.5 * np.square(x)) / math.sqrt(2.0 * math.pi)


def _bs_call_price_and_gamma(
    spot: float,
    strikes: np.ndarray,
    tte: float | np.ndarray,
    rate: float,
    ivs: np.ndarray,
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorized Black-Scholes European Call price and Gamma (supports scalar or array tte)."""
    s = max(1e-4, float(spot))
    t = np.maximum(1.0 / 365.0, np.asarray(tte, dtype=np.float64))
    k = np.maximum(1e-4, np.asarray(strikes, dtype=np.float64))
    sig = np.clip(np.asarray(ivs, dtype=np.float64), 0.03, 3.0)
    sqrt_t = np.sqrt(t)
    d1 = (np.log(s / k) + (rate + 0.5 * np.square(sig)) * t) / (sig * sqrt_t)
    d2 = d1 - sig * sqrt_t
    call = s * _norm_cdf_safe(d1) - k * np.exp(-rate * t) * _norm_cdf_safe(d2)
    gamma = _norm_pdf(d1) / (s * sig * sqrt_t)
    return np.maximum(0.0, call), np.maximum(0.0, gamma)


def build_parametric_fallback_chain(
    symbol: str = "SPY",
    *,
    spot: float | None = None,
    base_iv: float = 0.24,
    put_skew: float = -0.18,
    smile_curv: float = 0.28,
) -> pd.DataFrame:
    """Deterministic skewed volatility smile option chain when offline / no snapshot."""
    sym = str(symbol or "SPY").strip().upper()
    s0 = float(spot) if (spot is not None and math.isfinite(float(spot)) and float(spot) > 0) else _DEFAULT_SPOTS.get(sym, 200.0)
    if sym in {"NVDA", "AMD", "MU", "AVGO"} and base_iv == 0.24:
        base_iv = 0.44
        put_skew = -0.22

    strikes = np.linspace(0.78 * s0, 1.22 * s0, 29)
    rows: list[dict[str, Any]] = []
    for dte in (14, 30, 45):
        tte = dte / 365.0
        log_m = np.log(strikes / s0)
        ivs = np.clip(base_iv + put_skew * log_m + smile_curv * np.square(log_m), 0.08, 1.80)
        calls, gammas = _bs_call_price_and_gamma(s0, strikes, tte, 0.042, ivs)
        puts = np.maximum(0.01, calls - s0 + strikes * math.exp(-0.042 * tte))

        for k_val, iv_val, c_px, p_px, gam in zip(strikes, ivs, calls, puts, gammas):
            rel = (k_val - s0) / s0
            # Realistic OI clustering: Call OI peaks ~ +4% above spot; Put OI peaks ~ -4% below spot
            call_oi = int(round(4800 * math.exp(-((rel - 0.035) / 0.065) ** 2) + 450))
            put_oi = int(round(5200 * math.exp(-((rel + 0.040) / 0.070) ** 2) + 500))
            rows.append({
                "underlying": sym,
                "underlying_price": s0,
                "put_call": "CALL",
                "dte": dte,
                "strike": round(float(k_val), 2),
                "mid": round(float(c_px), 4),
                "iv": round(float(iv_val), 4),
                "gamma": float(gam),
                "open_interest": call_oi,
                "volume": int(call_oi * 0.18),
            })
            rows.append({
                "underlying": sym,
                "underlying_price": s0,
                "put_call": "PUT",
                "dte": dte,
                "strike": round(float(k_val), 2),
                "mid": round(float(p_px), 4),
                "iv": round(float(iv_val * 1.015), 4),
                "gamma": float(gam),
                "open_interest": put_oi,
                "volume": int(put_oi * 0.20),
            })
    return pd.DataFrame(rows)


def load_symbol_chain_or_synthetic(
    symbol: str,
    options_dir: Path | None = None,
    *,
    spot_hint: float | None = None,
) -> tuple[pd.DataFrame, str, str | None]:
    """Load latest OPRA parquet snapshot for ``symbol`` or fall back cleanly."""
    import re

    raw_sym = str(symbol or "SPY").strip().upper()
    # 严防 `../../` 路径穿越读取 options_dir 外部任意文件
    sym = re.sub(r"[^A-Z0-9._-]", "", raw_sym).replace("..", "")[:16] or "SPY"
    if options_dir is not None and Path(options_dir).is_dir():
        day_dirs = sorted(
            (
                d for d in Path(options_dir).iterdir()
                if d.is_dir() and len(d.name) == 10 and d.name[4] == "-" and d.name[7] == "-"
            ),
            reverse=True,
        )
        for d in day_dirs:
            pq = d / f"{sym}.parquet"
            if pq.is_file():
                try:
                    df = pd.read_parquet(pq)
                    if not df.empty:
                        return df, "opra_parquet", d.name
                except Exception:  # noqa: BLE001
                    continue
    return build_parametric_fallback_chain(sym, spot=spot_hint), "parametric_fallback", None


def compute_breeden_litzenberger_rnd(
    df: pd.DataFrame,
    *,
    spot: float,
    rate: float = 0.042,
    grid_points: int = 121,
) -> dict[str, Any]:
    """Compute model-free Risk-Neutral Density q(K) = exp(rT) d^2C/dK^2 around 30 DTE."""
    s0 = max(1e-2, float(spot))
    work = df.copy()
    work["dte"] = pd.to_numeric(work.get("dte"), errors="coerce")
    work["strike"] = pd.to_numeric(work.get("strike"), errors="coerce")
    work["iv"] = pd.to_numeric(work.get("iv"), errors="coerce")
    work = work.dropna(subset=["dte", "strike", "iv"])
    work = work[(work["dte"] >= 7) & (work["dte"] <= 75) & (work["iv"] > 0.02) & (work["iv"] < 3.5)]

    if work.empty:
        target_dte = 30.0
        smile_k = np.array([0.85 * s0, s0, 1.15 * s0])
        smile_iv = np.array([0.32, 0.25, 0.23])
    else:
        # Pick the expiration closest to 30 DTE with >= 5 strikes
        dte_counts = work.groupby("dte")["strike"].nunique()
        valid_dtes = dte_counts[dte_counts >= 5].index.to_numpy(dtype=np.float64)
        if len(valid_dtes) == 0:
            valid_dtes = work["dte"].unique().astype(np.float64)
        target_dte = float(valid_dtes[np.argmin(np.abs(valid_dtes - 30.0))])
        slice_df = work[np.isclose(work["dte"], target_dte)].copy()

        # OTM option smile: Puts for K < spot, Calls for K >= spot
        pc_upper = slice_df["put_call"].astype(str).str.upper()
        otm = slice_df[((pc_upper == "PUT") & (slice_df["strike"] < s0)) | ((pc_upper == "CALL") & (slice_df["strike"] >= s0))]
        if len(otm) < 5:
            otm = slice_df
        grp = otm.groupby("strike", as_index=False)["iv"].median().sort_values("strike")
        smile_k = grp["strike"].to_numpy(dtype=np.float64)
        smile_iv = grp["iv"].to_numpy(dtype=np.float64)

    tte = max(7.0, target_dte) / 365.0
    log_m_obs = np.log(np.clip(smile_k / s0, 0.55, 1.65))
    if len(log_m_obs) >= 4:
        # Smooth quadratic smile in log-moneyness (damped in wings to prevent butterfly arbitrage)
        coeffs = np.polyfit(log_m_obs, smile_iv, deg=2)
        coeffs[0] = float(np.clip(coeffs[0], 0.0, 1.5))  # convex smile
        coeffs[1] = float(np.clip(coeffs[1], -1.2, 0.6))
    elif len(log_m_obs) >= 2:
        lin = np.polyfit(log_m_obs, smile_iv, deg=1)
        coeffs = np.array([0.15, float(np.clip(lin[0], -1.0, 0.5)), float(lin[1])])
    else:
        coeffs = np.array([0.15, -0.15, float(smile_iv[0]) if len(smile_iv) else 0.25])

    k_grid = np.linspace(0.62 * s0, 1.38 * s0, max(41, int(grid_points)))
    dk = float(k_grid[1] - k_grid[0])
    log_m_grid = np.log(k_grid / s0)
    log_m_clamped = np.clip(log_m_grid, -0.35, 0.35)
    iv_grid = np.clip(np.polyval(coeffs, log_m_clamped), 0.05, 2.50)

    calls, _ = _bs_call_price_and_gamma(s0, k_grid, tte, rate, iv_grid)
    d2c = (calls[2:] - 2.0 * calls[1:-1] + calls[:-2]) / (dk * dk)
    k_inner = k_grid[1:-1]
    q_raw = np.maximum(0.0, math.exp(rate * tte) * d2c)

    area = float(np.sum(q_raw) * dk)
    if area <= 1e-8 or not math.isfinite(area):
        # Analytical lognormal fallback if input chain was degenerate
        atm_iv = float(np.clip(coeffs[-1], 0.10, 1.20))
        sig_t = atm_iv * math.sqrt(tte)
        lr = np.log(k_inner / s0)
        q_raw = np.exp(-0.5 * np.square((lr + 0.5 * sig_t * sig_t) / sig_t)) / (k_inner * sig_t * math.sqrt(2.0 * math.pi))
        area = float(np.sum(q_raw) * dk)

    q_pdf = q_raw / max(area, 1e-12)
    weights = q_pdf * dk  # discrete probabilities summing to 1.0

    log_ret = np.log(k_inner / s0)
    mean_lr = float(np.sum(weights * log_ret))
    var_lr = max(1e-10, float(np.sum(weights * np.square(log_ret - mean_lr))))
    std_lr = math.sqrt(var_lr)
    skew_rnd = float(np.sum(weights * np.power((log_ret - mean_lr) / std_lr, 3)))
    kurt_excess_rnd = float(np.sum(weights * np.power((log_ret - mean_lr) / std_lr, 4)) - 3.0)

    crash_10_prob = float(np.sum(weights[k_inner <= 0.90 * s0]))
    crash_15_prob = float(np.sum(weights[k_inner <= 0.85 * s0]))
    meltup_10_prob = float(np.sum(weights[k_inner >= 1.10 * s0]))

    return {
        "horizon_dte": int(round(target_dte)),
        "density_integral": round(float(np.sum(weights)), 4),
        "atm_iv_pct": round(float(np.interp(0.0, log_m_grid, iv_grid)) * 100.0, 2),
        "rnd_skewness": round(skew_rnd, 3),
        "rnd_excess_kurtosis": round(kurt_excess_rnd, 3),
        "left_tail_10pct_prob": round(min(1.0, max(0.0, crash_10_prob)) * 100.0, 2),
        "left_tail_15pct_prob": round(min(1.0, max(0.0, crash_15_prob)) * 100.0, 2),
        "right_tail_10pct_prob": round(min(1.0, max(0.0, meltup_10_prob)) * 100.0, 2),
    }


def analyze_dealer_gex_and_rnd(
    df: pd.DataFrame,
    *,
    symbol: str | None = None,
    data_source: str = "opra_parquet",
    snapshot_date: str | None = None,
    max_bars: int = 20,
) -> dict[str, Any]:
    """Compute full Net Dealer GEX strike walls, Zero-Gamma Flip, and Breeden-Litzenberger RND."""
    if df is None or df.empty:
        sym_fallback = str(symbol or "SPY").strip().upper()
        df = build_parametric_fallback_chain(sym_fallback)
        data_source = "parametric_fallback"

    sym = str(symbol or df["underlying"].dropna().iloc[0] if "underlying" in df.columns and not df["underlying"].dropna().empty else "SPY").strip().upper()
    spots = pd.to_numeric(df.get("underlying_price"), errors="coerce").dropna()
    spot = float(spots.iloc[0]) if not spots.empty and float(spots.iloc[0]) > 0 else _DEFAULT_SPOTS.get(sym, 200.0)

    work = df.copy()
    work["dte"] = pd.to_numeric(work.get("dte"), errors="coerce").fillna(30.0)
    work["strike"] = pd.to_numeric(work.get("strike"), errors="coerce")
    work["gamma"] = pd.to_numeric(work.get("gamma"), errors="coerce").fillna(0.0)
    work["open_interest"] = pd.to_numeric(work.get("open_interest"), errors="coerce").fillna(0.0)
    work["iv"] = pd.to_numeric(work.get("iv"), errors="coerce").fillna(0.25)
    work = work.dropna(subset=["strike"])
    work = work[(work["dte"] >= 0) & (work["dte"] <= 75) & (work["strike"] >= 0.78 * spot) & (work["strike"] <= 1.22 * spot)]

    # Backfill missing Black-Scholes gamma if brokerage snapshot reported 0 gamma off-hours
    zero_gamma_mask = work["gamma"] <= 1e-9
    if bool(zero_gamma_mask.any()):
        _, est_gam = _bs_call_price_and_gamma(
            spot,
            work.loc[zero_gamma_mask, "strike"].to_numpy(dtype=np.float64),
            np.maximum(1.0, work.loc[zero_gamma_mask, "dte"].to_numpy(dtype=np.float64)) / 365.0,
            0.042,
            np.clip(work.loc[zero_gamma_mask, "iv"].to_numpy(dtype=np.float64), 0.08, 2.0),
        )
        work.loc[zero_gamma_mask, "gamma"] = est_gam

    # $ Millions of dealer hedging per 1% spot move: OI * Gamma * 100 * S^2 * 0.01 / 1e6
    dollar_scale_m = (100.0 * spot * spot * 0.01) / 1_000_000.0
    pc = work["put_call"].astype(str).str.upper()
    work["call_gex_m"] = np.where(pc == "CALL", work["open_interest"] * work["gamma"] * dollar_scale_m, 0.0)
    work["put_gex_m"] = np.where(pc == "PUT", -work["open_interest"] * work["gamma"] * dollar_scale_m, 0.0)
    work["net_gex_m"] = work["call_gex_m"] + work["put_gex_m"]

    by_strike = (
        work.groupby("strike", as_index=False)[["call_gex_m", "put_gex_m", "net_gex_m"]]
        .sum()
        .sort_values("strike")
    )

    if by_strike.empty:
        return analyze_dealer_gex_and_rnd(
            build_parametric_fallback_chain(sym, spot=spot),
            symbol=sym,
            data_source="parametric_fallback",
            snapshot_date=snapshot_date,
            max_bars=max_bars,
        )

    total_net_gex_m = float(by_strike["net_gex_m"].sum())
    total_call_gex_m = float(by_strike["call_gex_m"].sum())
    total_put_gex_m = float(by_strike["put_gex_m"].sum())

    upper_candidates = by_strike[by_strike["strike"] >= 0.97 * spot]
    if upper_candidates.empty:
        upper_candidates = by_strike
    call_wall_strike = float(upper_candidates.loc[upper_candidates["call_gex_m"].idxmax(), "strike"])

    lower_candidates = by_strike[by_strike["strike"] <= 1.03 * spot]
    if lower_candidates.empty:
        lower_candidates = by_strike
    put_wall_strike = float(lower_candidates.loc[lower_candidates["put_gex_m"].idxmin(), "strike"])

    # Zero-Gamma Flip Level via smoothed strike GEX zero-crossing closest to spot
    strikes_arr = by_strike["strike"].to_numpy(dtype=np.float64)
    net_arr = by_strike["net_gex_m"].to_numpy(dtype=np.float64)
    if len(net_arr) >= 3:
        kernel = np.array([0.25, 0.50, 0.25])
        smooth_net = np.convolve(net_arr, kernel, mode="same")
    else:
        smooth_net = net_arr

    crossings: list[float] = []
    for idx in range(len(strikes_arr) - 1):
        y0, y1 = float(smooth_net[idx]), float(smooth_net[idx + 1])
        if y0 == 0.0:
            crossings.append(float(strikes_arr[idx]))
        elif (y0 < 0.0 < y1) or (y0 > 0.0 > y1):
            frac = abs(y0) / max(1e-12, abs(y0) + abs(y1))
            crossings.append(float(strikes_arr[idx] + frac * (strikes_arr[idx + 1] - strikes_arr[idx])))

    if crossings:
        zero_gamma_flip = min(crossings, key=lambda x: abs(x - spot))
    else:
        zero_gamma_flip = float(0.5 * (call_wall_strike + put_wall_strike))

    if total_net_gex_m > 0.05 and spot >= zero_gamma_flip * 0.995:
        gamma_regime = "POSITIVE_PINNING"
    elif total_net_gex_m < -0.05 or spot < zero_gamma_flip * 0.99:
        gamma_regime = "NEGATIVE_ACCELERATION"
    else:
        gamma_regime = "TRANSITION_ZONE"

    # Downsample / window around spot to <= max_bars strikes for crisp chart display
    window_df = by_strike[(by_strike["strike"] >= 0.88 * spot) & (by_strike["strike"] <= 1.12 * spot)].copy()
    if window_df.empty:
        window_df = by_strike.copy()
    if len(window_df) > max_bars:
        # Bucket strikes evenly while preserving exact sum
        bins = np.linspace(float(window_df["strike"].min()), float(window_df["strike"].max()) + 1e-6, max_bars + 1)
        window_df["bucket"] = np.digitize(window_df["strike"], bins) - 1
        bucketed = (
            window_df.groupby("bucket", as_index=False)
            .agg(
                strike=("strike", "mean"),
                call_gex_m=("call_gex_m", "sum"),
                put_gex_m=("put_gex_m", "sum"),
                net_gex_m=("net_gex_m", "sum"),
            )
            .sort_values("strike")
        )
        window_df = bucketed

    strike_profile = [
        {
            "strike": round(float(r.strike), 2),
            "call_gex_m": round(float(r.call_gex_m), 3),
            "put_gex_m": round(float(r.put_gex_m), 3),
            "net_gex_m": round(float(r.net_gex_m), 3),
        }
        for r in window_df.itertuples(index=False)
    ]

    rnd = compute_breeden_litzenberger_rnd(df, spot=spot)

    return {
        "symbol": sym,
        "spot": round(spot, 2),
        "data_source": data_source,
        "snapshot_date": snapshot_date,
        "total_net_gex_m": round(total_net_gex_m, 2),
        "total_call_gex_m": round(total_call_gex_m, 2),
        "total_put_gex_m": round(total_put_gex_m, 2),
        "call_wall_strike": round(call_wall_strike, 2),
        "put_wall_strike": round(put_wall_strike, 2),
        "zero_gamma_flip": round(float(zero_gamma_flip), 2),
        "gamma_regime": gamma_regime,
        "rnd": rnd,
        "strike_profile": strike_profile,
    }
