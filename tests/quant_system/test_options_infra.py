"""期权定价/偏度曲面、嘉信期权链解析与零融资限定风险模拟盘单元测试。"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from quant_system.options.paper_options import OptionsPaperBroker
from quant_system.options.pricing import (
    bs_call_price,
    bs_put_delta,
    bs_put_price,
    find_put_strike_by_delta,
    mark_put_credit_spread_close,
    quote_put_credit_spread,
    skew_iv,
)
from quant_system.options.schwab_chain import (
    parse_schwab_chain,
    scan_put_credit_spreads,
    summarize_surface,
)


def test_bs_put_call_parity_and_skew_monotonicity() -> None:
    s, k, t, r, sig = 500.0, 500.0, 30.0 / 365.0, 0.04, 0.20
    c = bs_call_price(s, k, t, r, sig)
    p = bs_put_price(s, k, t, r, sig)
    assert abs((c - p) - (s - k * (2.718281828459045 ** (-r * t)))) < 1e-4

    # OTM put must carry strictly higher IV than ATM under equity put skew
    iv_atm = skew_iv(0.20, 500.0, 500.0, 30 / 365)
    iv_otm = skew_iv(0.20, 500.0, 460.0, 30 / 365)
    assert iv_otm > iv_atm

    # Delta strike solver targets ~0.20 delta accurately
    k20 = find_put_strike_by_delta(500.0, 0.20, 35 / 365, r=0.02, target_abs_delta=0.20, strike_step=1.0)
    assert 450.0 <= k20 < 495.0
    iv_k20 = skew_iv(0.20, 500.0, k20, 35 / 365)
    d20 = abs(bs_put_delta(500.0, k20, 35 / 365, 0.02, iv_k20))
    assert 0.14 <= d20 <= 0.26


def test_put_credit_spread_quote_and_zero_margin_paper_broker(tmp_path: Path) -> None:
    q = quote_put_credit_spread(500.0, 475.0, 470.0, atm_iv=0.22, t_years=35 / 365)
    assert q.width == 5.0
    assert q.net_credit_mid > q.net_credit_exec
    assert q.max_loss_per_share < q.width

    mid_exp, exec_exp = mark_put_credit_spread_close(480.0, 475.0, 470.0, 0.22, 0.0, at_expiry=True)
    assert mid_exp == 0.0 and exec_exp == 0.0
    mid_itm, _ = mark_put_credit_spread_close(465.0, 475.0, 470.0, 0.22, 0.0, at_expiry=True)
    assert mid_itm == 5.0

    ledger = tmp_path / "opt_ledger.json"
    broker = OptionsPaperBroker(ledger, initial_cash_usd=500.0)
    # Rejects naked / inverted strikes
    with pytest.raises(ValueError):
        broker.open_put_credit_spread(symbol="SPY", expiration="2026-12-18", short_strike=470, long_strike=475, qty=1, net_credit_per_share=0.8)
    # Rejects margin borrowing when required collateral exceeds free cash
    with pytest.raises(ValueError):
        broker.open_put_credit_spread(symbol="SPY", expiration="2026-12-18", short_strike=475, long_strike=470, qty=2, net_credit_per_share=0.8)

    sp = broker.open_put_credit_spread(symbol="SPY", expiration="2026-12-18", short_strike=475, long_strike=470, qty=1, net_credit_per_share=1.0)
    assert sp.collateral_usd == 400.0
    assert broker.free_cash_usd == pytest.approx(500.0 - 400.0 - 1.30)
    assert broker.evaluate_exit_rule(sp, current_debit_per_share=0.45, dte=25) == "profit_take_50pct"
    assert broker.evaluate_exit_rule(sp, current_debit_per_share=3.10, dte=25) == "stop_loss_2x"
    assert broker.evaluate_exit_rule(sp, current_debit_per_share=0.80, dte=14) == "dte_14_close"

    closed = broker.close_spread(sp.spread_id, exit_debit_per_share=0.40, reason="profit_take_50pct")
    assert closed.realized_pnl_usd == pytest.approx(60.0 - 2.60)
    assert broker.locked_collateral_usd == 0.0
    assert broker.free_cash_usd == pytest.approx(500.0 + 60.0 - 2.60)
    broker.save()

    reloaded = OptionsPaperBroker(ledger)
    assert len(reloaded.closed_spreads) == 1
    assert reloaded.free_cash_usd == pytest.approx(557.40)


def test_parse_schwab_chain_and_spread_scanner() -> None:
    payload = {
        "symbol": "SPY",
        "underlyingPrice": 500.0,
        "callExpDateMap": {
            "2026-12-18:35": {
                "515.0": [{"symbol": "SPY_C515", "bid": 3.0, "ask": 3.2, "volatility": 18.0, "delta": 0.25, "totalVolume": 1000, "openInterest": 5000, "daysToExpiration": 35, "inTheMoney": False}],
                "500.0": [{"symbol": "SPY_C500", "bid": 9.8, "ask": 10.2, "volatility": 19.5, "delta": 0.52, "totalVolume": 2000, "openInterest": 8000, "daysToExpiration": 35, "inTheMoney": True}],
            },
            "2027-02-19:95": {
                "500.0": [{"symbol": "SPY_C500_95", "bid": 16.0, "ask": 16.4, "volatility": 20.5, "delta": 0.54, "totalVolume": 500, "openInterest": 3000, "daysToExpiration": 95, "inTheMoney": True}],
            },
        },
        "putExpDateMap": {
            "2026-12-18:35": {
                "480.0": [{"symbol": "SPY_P480", "bid": 3.4, "ask": 3.6, "volatility": 23.0, "delta": -0.22, "totalVolume": 1500, "openInterest": 6000, "daysToExpiration": 35, "inTheMoney": False}],
                "475.0": [{"symbol": "SPY_P475", "bid": 2.3, "ask": 2.5, "volatility": 24.5, "delta": -0.17, "totalVolume": 1200, "openInterest": 4000, "daysToExpiration": 35, "inTheMoney": False}],
            },
        },
    }
    df = parse_schwab_chain(payload)
    assert len(df) == 5
    surf = summarize_surface(df)
    assert surf.iv_30d is not None and 0.18 <= surf.iv_30d <= 0.25
    assert surf.iv_90d is not None and surf.term_ratio_30_90 is not None
    assert surf.skew_25d is not None and surf.skew_25d > 0  # put IV > call IV

    cands = scan_put_credit_spreads(df, target_width=5.0, max_collateral_usd=600.0)
    assert len(cands) == 1
    assert cands[0].short_strike == 480.0 and cands[0].long_strike == 475.0
    assert cands[0].net_credit_nat == pytest.approx(3.4 - 2.5)
    assert cands[0].max_loss_usd == pytest.approx((5.0 - 0.9) * 100.0)


def test_cli_exposes_options_and_8k_subcommands() -> None:
    src = Path("quant_system/__main__.py").read_text(encoding="utf-8")
    for cmd in ("collect-options", "scan-leaps", "scan-8k", "paper-options"):
        assert f'"{cmd}"' in src
