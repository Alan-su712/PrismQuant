"""H34 跨指数因果动量龙头 × 低换手 270-DTE LEAPS 单元测试。"""

from __future__ import annotations

import numpy as np

from quant_system.backtest.options_cross_index_leaps_audit import (
    build_monthly_leader_schedule,
    simulate_cross_index_leaps,
)
from tests.quant_system.test_options_leaps_regime import _bull_vol_market


def test_cross_index_leaps_selects_stronger_leader_and_low_churn() -> None:
    vm = _bull_vol_market(n=360)
    # Make QQQ outperform SPY cleanly
    vm.qqq_close = 300.0 * np.exp(np.linspace(0.0, 0.45, 360))
    vm.qqq_adj = vm.qqq_close.copy()
    vm.r_qqq[1:] = vm.qqq_adj[1:] / vm.qqq_adj[:-1] - 1.0
    vm.s0 = 150

    sched = build_monthly_leader_schedule(vm, vol_target=0.22, max_delta=1.50)
    assert len(sched) >= 6
    assert all(leader == "QQQ" for _, leader, _ in sched)

    nav, meta = simulate_cross_index_leaps(vm, sched, lag=1, cost_mult=1.0)
    assert nav[-1] > 1.05
    assert meta["n_trades"] <= 8  # ultra-low churn on 270-DTE LEAPS
