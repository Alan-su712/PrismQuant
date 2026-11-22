"""AI Quant 2.0 全局策略与硬风控参数配置。"""

from __future__ import annotations

from dataclasses import dataclass

from quant_system.strategy.baa_canary import BAA_G4_UNIVERSE
from quant_system.strategy.etf_dual_momentum import ETF_DUAL_MOMENTUM_UNIVERSE
from quant_system.strategy.us_industry_momentum import INDUSTRY_UNIVERSE
from quant_system.strategy.us_vol_managed_core import H7_UNIVERSE

CORE_INDEX_UNIVERSE: tuple[str, ...] = ("SPY", "QQQ")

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
    strategy_mode: str = "intraday"
    defensive_symbol: str = "SHY"
    intraday_stop_loss_pct: float = 0.08


# H1、H2 均未通过登记验收（见 docs/research/H1_report.md、H2_report.md），
# 因此默认立场是持有指数（RESEARCH_STATUS.md）：SPY 与 QQQ 各 50%。
DEFAULT_STRATEGY_MODE = "core_index"
DEFAULT_STRATEGY_VALIDATED = False


def settings_for_strategy(strategy_mode: str) -> Settings:
    """按策略模式生成对应的 Settings；未知模式直接报错。"""
    if strategy_mode == "etf_dual_momentum":
        return Settings(
            strategy_mode="etf_dual_momentum",
            universe=ETF_DUAL_MOMENTUM_UNIVERSE,
            max_positions=2,
            max_position_pct=0.60,
            defensive_symbol="SHY",
            intraday_stop_loss_pct=0.08,
        )
    if strategy_mode == "core_index":
        return Settings(
            strategy_mode="core_index",
            universe=CORE_INDEX_UNIVERSE,
            max_positions=2,
            max_position_pct=0.60,
            defensive_symbol="SHY",
            intraday_stop_loss_pct=0.08,
        )
    if strategy_mode == "baa_canary":  # H5：低回撤但未通过收益验收，仅限模拟盘观察
        return Settings(
            strategy_mode="baa_canary",
            universe=BAA_G4_UNIVERSE,
            max_positions=3,
            max_position_pct=1.0,
            defensive_symbol="SHY",
            intraday_stop_loss_pct=0.08,
        )
    if strategy_mode == "us_vol_managed_core":  # H7：未通过验收，仅限模拟盘观察
        return Settings(
            strategy_mode="us_vol_managed_core",
            universe=H7_UNIVERSE,
            max_positions=2,
            max_position_pct=1.0,
            defensive_symbol="SHY",
            intraday_stop_loss_pct=0.08,
        )
    if strategy_mode == "us_industry_momentum":  # H9：未通过验收，仅限模拟盘观察
        return Settings(
            strategy_mode="us_industry_momentum",
            universe=INDUSTRY_UNIVERSE,
            max_positions=3,
            max_position_pct=0.45,
            defensive_symbol="SHY",
            intraday_stop_loss_pct=0.08,
        )
    if strategy_mode == "intraday":
        return Settings(strategy_mode="intraday", universe=DEFAULT_UNIVERSE)
    raise ValueError(f"未知策略模式：{strategy_mode}")
