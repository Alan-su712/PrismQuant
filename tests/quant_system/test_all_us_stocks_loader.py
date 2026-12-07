"""全美股（5,367 只 NYSE+NASDAQ+AMEX）高速 DuckDB 加载器单元测试。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from quant_system.strategy import all_us_stocks_loader as loader_mod
from quant_system.strategy.all_us_stocks_loader import (
    _assert_ceiling,
    apply_survivorship_haircut,
    load_all_us_stocks_market,
)


def _write_synthetic_schwab_dir(root: Path, *, include_post_2024: bool = False) -> tuple[Path, Path, Path]:
    daily_dir = root / "daily"
    daily_dir.mkdir(parents=True, exist_ok=True)
    dates = pd.bdate_range("2016-11-01", "2024-12-31", freq="B")
    # Subsample weekly + ensure dense enough history across eval_base_date (2017-11-30)
    dates = dates[::5]
    if include_post_2024:
        dates = dates.append(pd.DatetimeIndex([pd.Timestamp("2025-01-03")]))
    n = len(dates)
    date_strs = [d.strftime("%Y-%m-%d") for d in dates]

    def _mk_ohlcv(seed: int, base: float) -> pd.DataFrame:
        rng = np.random.default_rng(seed)
        rets = rng.normal(0.0008, 0.015, size=n)
        close = base * np.cumprod(1.0 + rets)
        return pd.DataFrame(
            {
                "date": date_strs,
                "open": close * 0.998,
                "high": close * 1.012,
                "low": close * 0.988,
                "close": close,
                "volume": np.full(n, 250_000.0),
            }
        )

    _mk_ohlcv(1, 220.0).to_csv(daily_dir / "spy.csv", index=False)
    _mk_ohlcv(2, 120.0).to_csv(daily_dir / "qqq.csv", index=False)

    specs = [
        ("t_aaa", "AAA", "Q"),
        ("t_bbb", "BBB", "G"),
        ("t_ccc", "CCC", "S"),
        ("t_ddd", "DDD", "N"),
        ("t_eee", "EEE", "N"),
    ]
    for idx, (ck, _sym, _mkt) in enumerate(specs, start=10):
        _mk_ohlcv(idx, 40.0 + idx).to_csv(daily_dir / f"{ck}.csv", index=False)

    uni_csv = root / "current_stock_universe.csv"
    pd.DataFrame(specs, columns=["cache_key", "symbol", "listing_market"]).to_csv(uni_csv, index=False)
    return root, daily_dir, uni_csv


def test_assert_ceiling_rejects_post_2024() -> None:
    _assert_ceiling(date(2024, 12, 31), "ok")
    with pytest.raises(RuntimeError):
        _assert_ceiling(date(2025, 1, 2), "bad")


def test_survivorship_haircut_exact_annual_drag() -> None:
    nav = np.ones(253, dtype=float)
    dragged = apply_survivorship_haircut(nav, annual_haircut=0.02)
    assert np.isclose(dragged[0], 1.0)
    assert np.isclose(dragged[-1], 0.98, atol=1e-6)


def test_load_all_us_stocks_market_synthetic_hermetic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    schwab_dir, daily_dir, uni_csv = _write_synthetic_schwab_dir(tmp_path / "clean")
    monkeypatch.setattr(loader_mod, "SCHWAB_ALL_DIR", schwab_dir)
    monkeypatch.setattr(loader_mod, "SCHWAB_DAILY_DIR", daily_dir)
    monkeypatch.setattr(loader_mod, "SCHWAB_UNIVERSE_CSV", uni_csv)

    mkt = load_all_us_stocks_market()
    assert mkt.dates[-1].date() <= date(2024, 12, 31)
    assert len(mkt.stock_cols) == 5
    assert int(mkt.nasdaq_mask.sum()) == 3
    assert np.isfinite(mkt.close[mkt.s0, mkt.spy_col])
    assert np.isfinite(mkt.close[mkt.end_idx, mkt.qqq_col])

    # Confirm post-2024 leakage is strictly blocked
    bad_dir, bad_daily, bad_uni = _write_synthetic_schwab_dir(tmp_path / "leaked", include_post_2024=True)
    monkeypatch.setattr(loader_mod, "SCHWAB_ALL_DIR", bad_dir)
    monkeypatch.setattr(loader_mod, "SCHWAB_DAILY_DIR", bad_daily)
    monkeypatch.setattr(loader_mod, "SCHWAB_UNIVERSE_CSV", bad_uni)
    with pytest.raises(RuntimeError, match="sealed ceiling"):
        load_all_us_stocks_market()


def test_load_all_us_stocks_market_smoke(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    if loader_mod.SCHWAB_DAILY_DIR.exists() and loader_mod.SCHWAB_UNIVERSE_CSV.exists():
        mkt = load_all_us_stocks_market()
        assert mkt.dates[-1].date() <= date(2024, 12, 31)
        assert len(mkt.stock_cols) >= 4000
        assert int(mkt.nasdaq_mask.sum()) >= 2000
        assert mkt.s0 >= 252
        assert np.isfinite(mkt.close[mkt.s0, mkt.spy_col])
        assert np.isfinite(mkt.close[mkt.end_idx, mkt.qqq_col])
    else:
        schwab_dir, daily_dir, uni_csv = _write_synthetic_schwab_dir(tmp_path / "fallback")
        monkeypatch.setattr(loader_mod, "SCHWAB_ALL_DIR", schwab_dir)
        monkeypatch.setattr(loader_mod, "SCHWAB_DAILY_DIR", daily_dir)
        monkeypatch.setattr(loader_mod, "SCHWAB_UNIVERSE_CSV", uni_csv)
        mkt = load_all_us_stocks_market()
        assert mkt.dates[-1].date() <= date(2024, 12, 31)
        assert len(mkt.stock_cols) == 5
        assert int(mkt.nasdaq_mask.sum()) == 3
        assert np.isfinite(mkt.close[mkt.s0, mkt.spy_col])
        assert np.isfinite(mkt.close[mkt.end_idx, mkt.qqq_col])
