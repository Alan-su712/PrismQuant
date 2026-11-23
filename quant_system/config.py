"""AI Quant 2.0 全局策略与硬风控参数配置。"""

from __future__ import annotations

from dataclasses import dataclass

from quant_system.strategy.registry import CORE_INDEX_UNIVERSE, DEFAULT_UNIVERSE, STRATEGY_REGISTRY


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
    strategy_mode: str = "intraday"
    defensive_symbol: str = "SHY"
    intraday_stop_loss_pct: float = 0.08


# H1–H15 均未通过严格登记验收（见 docs/research/STRATEGY_LIBRARY.md），
# 因此默认立场是持有指数（RESEARCH_STATUS.md）：SPY 与 QQQ 各 50%。
DEFAULT_STRATEGY_MODE = "core_index"
DEFAULT_STRATEGY_VALIDATED = False
PAPER_DEFAULT_CAPITAL_USD: float = 10_000.0


def settings_for_strategy(strategy_mode: str, *, capital_usd: float | None = None) -> Settings:
    """按统一策略库生成对应的 Settings；未知模式直接报错。

    当显式传入 capital_usd（例如模拟盘默认 $10,000）时，按同比例缩放单笔上限与 5% 当日亏损停机线；
    实盘入口仍由 check_live_gate 独立锁死 <= $100。
    """
    spec = STRATEGY_REGISTRY.get(strategy_mode)
    if spec is None:
        raise ValueError(f"未知策略模式：{strategy_mode}")
    extra: dict = {}
    if capital_usd is not None:
        cap = float(capital_usd)
        if cap < 10.0:
            raise ValueError(f"本金配置过小：{cap}")
        extra = {
            "capital_usd": cap,
            "max_order_notional_usd": cap,
            "daily_loss_limit_usd": round(cap * 0.05, 2),
        }
    if strategy_mode == "alpha_stock_swing":
        extra["max_orders_per_day"] = 20
        extra["max_spread_bps"] = 45.0
        extra["max_quote_age_s"] = 45
        if "daily_loss_limit_usd" in extra:
            extra["daily_loss_limit_usd"] = round(float(extra["capital_usd"]) * 0.08, 2)
    return Settings(
        strategy_mode=spec.name,
        universe=spec.universe,
        max_positions=spec.max_positions,
        max_position_pct=spec.max_position_pct,
        defensive_symbol=spec.defensive_symbol,
        intraday_stop_loss_pct=spec.intraday_stop_loss_pct,
        **extra,
    )
