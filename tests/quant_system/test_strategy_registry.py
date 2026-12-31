from __future__ import annotations

import importlib

import pytest

from quant_system.__main__ import STRATEGY_CHOICES
from quant_system.config import DEFAULT_STRATEGY_MODE, DEFAULT_STRATEGY_VALIDATED, settings_for_strategy
from quant_system.strategy.registry import AUDIT_REGISTRY, STRATEGY_REGISTRY, strategy_choices


def test_default_strategy_is_conservative_index():
    from quant_system.config import PAPER_DEFAULT_CAPITAL_USD

    assert DEFAULT_STRATEGY_MODE == "core_index"
    assert DEFAULT_STRATEGY_VALIDATED is False
    assert PAPER_DEFAULT_CAPITAL_USD == 10_000.0
    cfg10k = settings_for_strategy("core_index", capital_usd=10_000.0)
    assert cfg10k.capital_usd == 10_000.0
    assert cfg10k.max_order_notional_usd == 10_000.0
    assert cfg10k.daily_loss_limit_usd == 500.0


def test_registry_covers_all_modes_and_matches_settings():
    expected = {
        "pure_math_cta",
        "allweather_hrp_dual_mom",
        "broad_quant_50",
        "core_index",
        "alpha_stock_swing",
        "causal_leader_80_20",
        "ml_etf_allocator",
        "core_satellite_etf",
        "prior_ml_etf",
        "us_industry_momentum",
        "baa_canary",
        "us_vol_managed_core",
        "etf_dual_momentum",
        "intraday_pulse",
        "intraday",
    }
    assert set(STRATEGY_REGISTRY) == expected
    assert set(STRATEGY_CHOICES) == expected
    assert strategy_choices() == STRATEGY_CHOICES
    for name, spec in STRATEGY_REGISTRY.items():
        cfg = settings_for_strategy(name)
        assert cfg.strategy_mode == spec.name
        assert cfg.universe == spec.universe
        assert cfg.max_positions == spec.max_positions
        assert cfg.max_position_pct == spec.max_position_pct
        assert cfg.defensive_symbol == spec.defensive_symbol


def test_audit_registry_covers_h1_to_h35_and_imports_cleanly():
    assert set(AUDIT_REGISTRY) == {f"h{i}" for i in range(1, 36)}
    for key, mod_path in AUDIT_REGISTRY.items():
        mod = importlib.import_module(mod_path)
        fn = getattr(mod, "run_archived_audit", None) or getattr(mod, "run_audit", None)
        assert callable(fn), f"{key} missing audit loader"
        rec = fn(key) if getattr(mod, "run_archived_audit", None) else fn()
        assert rec["id"] == key.upper()
        assert rec["verdict"] == "REJECTED"


def test_legacy_prismflow_strategy_mode_migrates_silently_to_pure_math_cta():
    from quant_system.runtime_config import UserRuntimeConfig

    cfg = UserRuntimeConfig(strategy_mode="prismflow_ast_rmt")
    assert cfg.strategy_mode == "pure_math_cta"
    assert "prismflow_ast_rmt" not in STRATEGY_REGISTRY


@pytest.mark.parametrize("days", [120, 140])
def test_pure_math_cta_target_synthetic_daily_bars(days):
    from datetime import datetime, timedelta, timezone

    import numpy as np

    from quant_system.data.bars import Bar
    from quant_system.strategy.registry import PURE_MATH_CTA_UNIVERSE, _pure_math_cta_target

    assert _pure_math_cta_target({}, []) == {}

    rng = np.random.default_rng(123)
    base_ts = datetime(2024, 1, 2, 14, 30, tzinfo=timezone.utc)
    bars_by_sym: dict[str, list[Bar]] = {}
    for idx, sym in enumerate(PURE_MATH_CTA_UNIVERSE):
        drift = 0.0004 * (idx - 5)
        rets = drift + 0.012 * rng.standard_normal(days)
        prices = 100.0 * np.cumprod(1.0 + rets)
        sym_bars: list[Bar] = []
        for t in range(days):
            close = float(prices[t])
            open_p = float(prices[t - 1]) if t > 0 else close * 0.998
            spread = abs(float(rng.normal(0.0, 0.005))) * close + 0.05
            sym_bars.append(
                Bar(
                    symbol=sym,
                    timestamp=base_ts + timedelta(days=t),
                    open=open_p,
                    high=max(open_p, close) + spread,
                    low=max(0.01, min(open_p, close) - spread),
                    close=close,
                    volume=float(100_000.0 * (1.0 + 0.1 * idx + abs(rng.normal()))),
                )
            )
        bars_by_sym[sym] = sym_bars

    weights = _pure_math_cta_target(bars_by_sym, ["SPY", "QQQ"])
    if days < 140:
        # 引擎要求至少 140 根对齐日线，计算失败不能变成全仓短债信号。
        assert weights == {}
        return
    assert weights
    assert all(sym in PURE_MATH_CTA_UNIVERSE for sym in weights)
    assert all(w >= 0.0 for w in weights.values())
    assert 0.0 < sum(weights.values()) <= 1.0001
