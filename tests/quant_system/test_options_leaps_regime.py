"""H32 SPY LEAPS 看涨期权替代 + 波动率曲面体制风控单元测试。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quant_system.backtest.options_leaps_regime_audit import simulate_leaps_regime
from quant_system.options.vol_regime import VolOptionsMarket


def _bull_vol_market(n: int = 320) -> VolOptionsMarket:
    dates = pd.bdate_range("2020-01-02", periods=n)
    spot = 300.0 * np.exp(np.linspace(0.0, 0.25, n))
    shy = 100.0 * np.exp(np.linspace(0.0, 0.03, n))
    r_spy = np.zeros(n)
    r_spy[1:] = spot[1:] / spot[:-1] - 1.0
    r_shy = np.zeros(n)
    r_shy[1:] = shy[1:] / shy[:-1] - 1.0
    return VolOptionsMarket(
        dates=dates, spy_close=spot, qqq_close=spot, spy_adj=spot, qqq_adj=spot,
        shy_adj=shy, hyg_adj=shy, ief_adj=shy,
        r_spy=r_spy, r_qqq=r_spy, r_shy=r_shy,
        vix=np.full(n, 16.0), vix3m=np.full(n, 19.0), vvix=np.full(n, 85.0),
        rf_daily_ann=np.full(n, 0.025), qqq_iv_mult=np.full(n, 1.20),
        s0=60, end_idx=n - 1,
    )


def test_leaps_zero_margin_and_cost_monotonicity() -> None:
    vm = _bull_vol_market()
    td = np.full(len(vm.dates), 1.35)
    nav0, m0 = simulate_leaps_regime(vm, td, lag=1, cost_mult=0.0)
    nav1, m1 = simulate_leaps_regime(vm, td, lag=1, cost_mult=1.0)
    nav3, _ = simulate_leaps_regime(vm, td, lag=1, cost_mult=3.0)
    assert nav0[-1] > nav1[-1] > nav3[-1] > 1.0
    assert m1["max_option_nav_frac"] <= 0.60
    assert m1["n_trades"] >= 2
    assert m0["avg_eff_delta"] > 1.0
