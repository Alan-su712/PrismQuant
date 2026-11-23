from __future__ import annotations

import importlib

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
        assert callable(getattr(mod, "run_audit", None)), f"{key} missing run_audit"
