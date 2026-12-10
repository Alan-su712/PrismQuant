"""高级衍生品定价（含股息与期限结构插值）与 LEAPS 扫描器单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.options.pricing import (
    bs_call_delta,
    bs_call_price,
    bs_put_price,
    find_call_strike_by_delta,
    term_structure_iv,
)
from quant_system.options.schwab_chain import parse_schwab_chain, scan_leaps_calls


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
