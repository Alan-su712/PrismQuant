"""全美股（5,367 只 NYSE+NASDAQ+AMEX）高速 DuckDB 加载器单元测试。"""

from __future__ import annotations

from datetime import date

import numpy as np
import pytest

from quant_system.strategy.all_us_stocks_loader import (
    _assert_ceiling,
    apply_survivorship_haircut,
    load_all_us_stocks_market,
)


def test_assert_ceiling_rejects_post_2024() -> None:
    _assert_ceiling(date(2024, 12, 31), "ok")
    with pytest.raises(RuntimeError):
        _assert_ceiling(date(2025, 1, 2), "bad")


def test_survivorship_haircut_exact_annual_drag() -> None:
    nav = np.ones(253, dtype=float)
    dragged = apply_survivorship_haircut(nav, annual_haircut=0.02)
    assert np.isclose(dragged[0], 1.0)
    assert np.isclose(dragged[-1], 0.98, atol=1e-6)


def test_load_all_us_stocks_market_smoke() -> None:
    mkt = load_all_us_stocks_market()
    assert mkt.dates[-1].date() <= date(2024, 12, 31)
    assert len(mkt.stock_cols) >= 4000
    assert int(mkt.nasdaq_mask.sum()) >= 2000
    assert mkt.s0 >= 252
    assert np.isfinite(mkt.close[mkt.s0, mkt.spy_col])
    assert np.isfinite(mkt.close[mkt.end_idx, mkt.qqq_col])
