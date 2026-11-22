"""H33 在线因果 GMM 双向凸性期权引擎单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.backtest.options_gmm_convexity_audit import (
    apply_persistence_filter,
    simulate_gmm_bidirectional,
)
from tests.quant_system.test_options_leaps_regime import _bull_vol_market


def test_persistence_filter_blocks_short_flickers_and_confirms_sustained_shift() -> None:
    raw = np.array([0, 0, 1, 1, 0, 0, 2, 2, 2, 2, 2, 2])
    conf = apply_persistence_filter(raw, confirm_days=5)
    # 2-day flicker to 1 must be ignored
    assert list(conf[:6]) == [0, 0, 0, 0, 0, 0]
    # 5 consecutive days of 2 switches on index 10 (5th day of 2)
    assert conf[9] == 0
    assert conf[10] == 2 and conf[11] == 2


def test_bidirectional_convexity_monetizes_crash_with_long_puts() -> None:
    vm = _bull_vol_market(n=200)
    # Inject a 35% market crash starting at day 100
    vm.spy_close[100:] *= np.linspace(1.0, 0.65, 100)
    vm.spy_adj[100:] = vm.spy_close[100:]
    vm.vix[100:] = 45.0
    vm.vix3m[100:] = 36.0
    reg = np.full(200, 2, dtype=int)  # crisis regime throughout
    nav_put, _ = simulate_gmm_bidirectional(vm, reg, lag=1, cost_mult=1.0, crisis_put_budget=0.06)
    nav_shy, _ = simulate_gmm_bidirectional(vm, reg, lag=1, cost_mult=1.0, crisis_put_budget=0.0)
    # Long puts must make money during a 35% crash + VIX spike above plain SHY
    assert nav_put[-1] > nav_shy[-1]
