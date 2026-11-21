"""Explicit market-cap mode for a strategy config.

Missing means fail. v2 is the only mode for a new strategy.
legacy is allowed only when the caller is reproducing V47.
This module does not select stocks and does not read a price.
"""

from __future__ import annotations

from collections.abc import Mapping

V47_REPRODUCTION_ID = "v47_fcf_yield_momentum"


class McapModeError(ValueError):
    """The strategy config did not explicitly set an allowed mcap_mode."""


def require_mcap_mode(config: Mapping, strategy_id: str) -> str:
    """Return v2, or legacy for an explicit V47 reproduction."""
    if not isinstance(config, Mapping) or "mcap_mode" not in config:
        raise McapModeError("策略配置未显式指定 mcap_mode")
    mode = config["mcap_mode"]
    if mode == "v2":
        return "v2"
    if mode == "legacy" and strategy_id == V47_REPRODUCTION_ID:
        return "legacy"
    raise McapModeError(
        f"mcap_mode={mode!r} 不允许用于 {strategy_id}; legacy 仅允许用于复现 V47"
    )
