"""高级衍生品定价（含股息与期限结构插值）、因果 GMM 隐状态识别与 LEAPS 扫描器单元测试。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quant_system.options.pricing import (
    bs_call_delta,
    bs_call_price,
    bs_put_price,
    find_call_strike_by_delta,
    term_structure_iv,
)
from quant_system.options.schwab_chain import parse_schwab_chain, scan_leaps_calls
from quant_system.options.vol_regime import (
    VolOptionsMarket,
    fit_predict_causal_gmm_regimes,
)


def test_dividend_bs_parity_and_call_delta_solver() -> None:
    s, k, t, r, q, sig = 500.0, 440.0, 180.0 / 365.0, 0.04, 0.016, 0.20
    c = bs_call_price(s, k, t, r, sig, q=q)
    p = bs_put_price(s, k, t, r, sig, q=q)
    rhs = s * np.exp(-q * t) - k * np.exp(-r * t)
    assert abs((c - p) - rhs) < 1e-4

    k80 = find_call_strike_by_delta(500.0, 0.20, 180.0 / 365.0, r=0.04, q=0.016, target_delta=0.80)
    assert 380.0 <= k80 <= 470.0
    d80 = bs_call_delta(500.0, k80, 180.0 / 365.0, 0.04, 0.20, q=0.016)
    assert 0.72 <= d80 <= 0.88

    # Term structure IV interpolates cleanly between VIX and VIX3M
    assert term_structure_iv(0.30, 0.22, 30 / 365) == 0.30
    iv60 = term_structure_iv(0.30, 0.22, 60 / 365)
    assert 0.22 < iv60 < 0.30
    iv180 = term_structure_iv(0.30, 0.22, 180 / 365)
    assert 0.19 <= iv180 <= 0.22


def test_causal_gmm_regime_has_zero_future_leakage() -> None:
    rng = np.random.default_rng(123)
    n = 420
    dates = pd.bdate_range("2018-01-02", periods=n)

    def make_vm(corrupt_after: int | None = None) -> VolOptionsMarket:
        r_spy = rng.normal(0.0004, 0.01, size=n)
        spy = 300.0 * np.cumprod(1.0 + r_spy)
        vix = np.clip(18.0 + rng.normal(0, 4, size=n), 10.0, 50.0)
        vix3m = vix + rng.normal(2.0, 1.5, size=n)
        vvix = np.clip(95.0 + rng.normal(0, 10, size=n), 70.0, 140.0)
        if corrupt_after is not None:
            vix[corrupt_after:] = 85.0
            vix3m[corrupt_after:] = 45.0
            spy[corrupt_after:] *= 0.30
        shy = 100.0 * np.exp(np.linspace(0, 0.02, n))
        return VolOptionsMarket(
            dates=dates, spy_close=spy, qqq_close=spy, spy_adj=spy, qqq_adj=spy,
            shy_adj=shy, hyg_adj=shy, ief_adj=shy,
            r_spy=r_spy, r_qqq=r_spy, r_shy=np.zeros(n),
            vix=vix, vix3m=vix3m, vvix=vvix,
            rf_daily_ann=np.full(n, 0.02), qqq_iv_mult=np.full(n, 1.20),
            s0=250, end_idx=n - 1,
        )

    vm1 = make_vm(corrupt_after=None)
    vm2 = make_vm(corrupt_after=350)
    # Ensure identical prefix up to 350
    vm2.spy_adj[:350] = vm1.spy_adj[:350]
    vm2.r_spy[:350] = vm1.r_spy[:350]
    vm2.vix[:350] = vm1.vix[:350]
    vm2.vix3m[:350] = vm1.vix3m[:350]
    vm2.vvix[:350] = vm1.vvix[:350]

    l1, p1, _ = fit_predict_causal_gmm_regimes(vm1, seed=42)
    l2, p2, _ = fit_predict_causal_gmm_regimes(vm2, seed=42)
    assert np.array_equal(l1[250:350], l2[250:350])
    assert np.allclose(p1[250:350], p2[250:350])


def test_scan_leaps_calls_extracts_valid_80delta_candidate() -> None:
    payload = {
        "symbol": "SPY",
        "underlyingPrice": 500.0,
        "callExpDateMap": {
            "2027-05-21:180": {
                "440.0": [{"symbol": "SPY_C440", "bid": 74.0, "ask": 75.0, "volatility": 19.0, "delta": 0.81, "totalVolume": 300, "openInterest": 2500, "daysToExpiration": 180, "inTheMoney": True}],
                "500.0": [{"symbol": "SPY_C500", "bid": 28.0, "ask": 29.0, "volatility": 18.0, "delta": 0.54, "totalVolume": 1000, "openInterest": 5000, "daysToExpiration": 180, "inTheMoney": True}],
            },
        },
        "putExpDateMap": {},
    }
    df = parse_schwab_chain(payload)
    cands = scan_leaps_calls(df, min_dte=120, max_dte=365, target_delta=0.80)
    assert len(cands) == 1
    assert cands[0].strike == 440.0
    assert cands[0].effective_leverage > 4.0
    assert cands[0].max_loss_usd == 7500.0
