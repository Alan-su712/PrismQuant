"""AI Quant 2.0 全局策略与硬风控参数配置。"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_UNIVERSE: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "IWM",
    "DIA",
    "AAPL",
    "MSFT",
    "NVDA",
    "AMZN",
    "META",
    "GOOGL",
)


@dataclass(frozen=True)
class Settings:
    """不可在运行期悄悄改写的硬风控与策略参数。"""

    capital_usd: float = 100.0
    max_order_notional_usd: float = 100.0
    max_positions: int = 2
    max_position_pct: float = 0.60
    max_orders_per_day: int = 8
    daily_loss_limit_usd: float = 5.0
    max_quote_age_s: int = 15
    max_spread_bps: float = 15.0
    limit_offset_bps: float = 5.0
    max_limit_deviation_pct: float = 0.5
    allow_fractional: bool = True
    min_order_notional_usd: float = 1.0
    qty_decimals: int = 4
    allow_extended_hours_orders: bool = False
    flatten_at_et: str = "15:55"
    loop_seconds: int = 60
    llm_refresh_minutes: int = 30
    llm_max_age_minutes: int = 60
    llm_required: bool = True
    llm_cost_cap_usd: float = 10.0
    universe: tuple[str, ...] = DEFAULT_UNIVERSE
