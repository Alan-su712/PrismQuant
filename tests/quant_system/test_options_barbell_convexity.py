"""H35 机构级杠铃凸性期权引擎单元测试。"""

from __future__ import annotations

import numpy as np
import pytest

from quant_system.backtest.options_barbell_convexity_audit import (
    build_barbell_signals,
    simulate_barbell_convexity,
)
from tests.quant_system.test_options_leaps_regime import _bull_vol_market


def test_barbell_zero_margin_guard_and_tail_trigger() -> None:
    vm = _bull_vol_market(n=260)
    # Inject a VVIX early tremor at day 140 while VIX is still < 25
    vm.vvix[140] = 125.0
    vm.vix[140] = 19.0
    lq, vok, tok = build_barbell_signals(vm, fixed_spy_core=True)
    assert bool(tok[140]) is True
    assert bool(vok[130]) is True

    with pytest.raises(ValueError):
        simulate_barbell_convexity(vm, lq, vok, tok, core_weight=0.85, vrp_budget=0.16, tail_budget=0.03)

    nav, meta = simulate_barbell_convexity(vm, lq, vok, tok, lag=1, cost_mult=1.0)
    assert nav[-1] > 1.0
    assert meta["n_tail_trades"] >= 1
    assert meta["n_vrp_trades"] >= 2
