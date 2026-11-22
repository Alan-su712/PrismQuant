"""H29 75% SPY + 25% 低换手持有到期 VRP 叠加单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.backtest.options_core_vrp_overlay_audit import H29_SIM_KW
from quant_system.backtest.options_vrp_put_spread_audit import simulate_vrp_put_spread
from tests.quant_system.test_options_vrp_put_spread import _synth_market


def test_h29_hold_to_expiry_has_zero_early_profit_churn() -> None:
    vm = _synth_market(n=260)
    mask = np.ones(len(vm.dates), dtype=bool)
    nav, meta = simulate_vrp_put_spread(vm, mask, lag=1, cost_mult=1.0, **H29_SIM_KW)
    assert nav[-1] > 1.0
    assert "profit_take_50pct" not in meta["exit_reasons"]
    assert "dte_14_close" not in meta["exit_reasons"]
    assert meta["exit_reasons"].get("expiry", 0) >= 3
