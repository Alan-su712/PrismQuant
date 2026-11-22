"""H28 SPY 限定风险 VRP 垂直看跌信用价差仿真单元测试。"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from quant_system.backtest.options_vrp_put_spread_audit import (
    VrpMarket,
    simulate_vrp_put_spread,
)


def _synth_market(n: int = 260) -> VrpMarket:
    dates = pd.bdate_range("2020-01-02", periods=n)
    spot = 300.0 * np.exp(np.linspace(0.0, 0.12, n))
    shy = 100.0 * np.exp(np.linspace(0.0, 0.02, n))
    r_spy = np.zeros(n)
    r_spy[1:] = spot[1:] / spot[:-1] - 1.0
    r_shy = np.zeros(n)
    r_shy[1:] = shy[1:] / shy[:-1] - 1.0
    vix = np.full(n, 22.0)
    vix3m = np.full(n, 25.0)
    return VrpMarket(
        dates=dates, spy_close=spot, spy_adj=spot, qqq_adj=spot, shy_adj=shy,
        r_spy=r_spy, r_qqq=r_spy, r_shy=r_shy, vix=vix, vix3m=vix3m, s0=100, end_idx=n - 1,
    )


def test_zero_margin_guard_and_cost_monotonicity() -> None:
    vm = _synth_market()
    mask = np.ones(len(vm.dates), dtype=bool)
    with pytest.raises(ValueError):
        simulate_vrp_put_spread(vm, mask, risk_budget=0.35, equity_core_weight=0.75)

    nav_0x, meta_0x = simulate_vrp_put_spread(vm, mask, risk_budget=0.25, cost_mult=0.0)
    nav_1x, meta_1x = simulate_vrp_put_spread(vm, mask, risk_budget=0.25, cost_mult=1.0)
    nav_3x, _ = simulate_vrp_put_spread(vm, mask, risk_budget=0.25, cost_mult=3.0)
    assert meta_0x["n_trades"] >= 3
    assert meta_1x["n_trades"] >= 3
    assert nav_0x[-1] > nav_1x[-1] > nav_3x[-1]
