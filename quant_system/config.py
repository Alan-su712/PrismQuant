"""PrismQuant 全局策略与硬风控参数配置。"""

from __future__ import annotations

from dataclasses import dataclass

from quant_system.strategy.registry import DEFAULT_UNIVERSE, STRATEGY_REGISTRY


@dataclass(frozen=True)
class Settings:
    """不可在运行期悄悄改写的硬风控与策略参数。"""

    capital_usd: float = 100.0
    max_order_notional_usd: float = 100.0
    max_positions: int = 2
    max_position_pct: float = 0.60
    max_orders_per_day: int = 0
    daily_loss_limit_usd: float = 5.0
    max_quote_age_s: int = 15
    max_spread_bps: float = 15.0
    max_quote_last_mid_conflict_pct: float = 5.0
    max_price_jump_pct: float = 20.0
    limit_offset_bps: float = 5.0
    max_limit_deviation_pct: float = 0.5
    allow_fractional: bool = True
    min_order_notional_usd: float = 1.0
    qty_decimals: int = 4
    allow_extended_hours_orders: bool = False
    us_session_mode: str = "regular"  # "regular" | "extended" | "23h"
    extended_max_spread_bps: float = 35.0
    overnight_max_spread_bps: float = 50.0
    extended_position_scale: float = 0.75
    overnight_position_scale: float = 0.50
    extended_limit_offset_bps: float = 2.0
    extended_auction_buffer_enabled: bool = True
    extended_paper_extra_slip_bps: float = 3.0
    overnight_paper_extra_slip_bps: float = 6.0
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
    mode: str = "paper"
    paper_calm_bull_margin_enabled: bool = False
    paper_max_gross_leverage: float = 1.0
    paper_margin_rate_annual: float = 0.065


# H1–H15 均未通过严格登记验收（见 docs/research/STRATEGY_LIBRARY.md），
# 因此默认立场是持有指数（RESEARCH_STATUS.md）：SPY 与 QQQ 各 50%。
DEFAULT_STRATEGY_MODE = "core_index"
DEFAULT_STRATEGY_VALIDATED = False
PAPER_DEFAULT_CAPITAL_USD: float = 10_000.0


def settings_for_strategy(
    strategy_mode: str,
    *,
    capital_usd: float | None = None,
    mode: str = "paper",
) -> Settings:
    """按统一策略库生成对应的 Settings；未知模式直接报错。

    当显式传入 capital_usd（例如模拟盘默认 $10,000）时，按同比例缩放单笔上限与 5% 当日亏损停机线；
    实盘入口仍由 check_live_gate 独立锁死 <= $100，且非 paper 模式一律强制关闭模拟融资杠杆。
    """
    spec = STRATEGY_REGISTRY.get(strategy_mode)
    if spec is None:
        raise ValueError(f"未知策略模式：{strategy_mode}")
    norm_mode = str(mode or "paper").strip().lower()
    if norm_mode not in {"paper", "live"}:
        raise ValueError(f"未知运行模式：{mode}")
    extra: dict = {
        "mode": norm_mode,
        "paper_calm_bull_margin_enabled": False,
        "paper_max_gross_leverage": 1.0,
    }
    if norm_mode == "live":
        extra["allow_fractional"] = False
        extra["qty_decimals"] = 0
    if capital_usd is not None:
        cap = float(capital_usd)
        if cap < 10.0:
            raise ValueError(f"本金配置过小：{cap}")
        extra.update({
            "capital_usd": cap,
            "max_order_notional_usd": cap,
            "daily_loss_limit_usd": round(cap * 0.05, 2),
        })
    if strategy_mode == "intraday_pulse":
        extra["loop_seconds"] = 2
        extra["max_orders_per_day"] = 0
        extra["max_spread_bps"] = 45.0
        extra["max_quote_age_s"] = 60
        extra["limit_offset_bps"] = 8.0
        extra["llm_required"] = False
        if "daily_loss_limit_usd" in extra:
            extra["daily_loss_limit_usd"] = round(float(extra["capital_usd"]) * 0.05, 2)
        if norm_mode == "paper":
            cap_base = float(extra.get("capital_usd", 10_000.0))
            extra["max_order_notional_usd"] = round(cap_base * 0.50, 2)
    if strategy_mode == "alpha_stock_swing":
        extra["max_orders_per_day"] = 0
        extra["max_spread_bps"] = 45.0
        extra["max_quote_age_s"] = 45
        if "daily_loss_limit_usd" in extra:
            extra["daily_loss_limit_usd"] = round(float(extra["capital_usd"]) * 0.08, 2)
        if norm_mode == "paper":
            cap_base = float(extra.get("capital_usd", 100.0))
            extra["max_order_notional_usd"] = round(cap_base * 0.85, 2)
            extra["paper_calm_bull_margin_enabled"] = True
            extra["paper_max_gross_leverage"] = 1.35
        else:
            extra["paper_calm_bull_margin_enabled"] = False
            extra["paper_max_gross_leverage"] = 1.0
    return Settings(
        strategy_mode=spec.name,
        universe=spec.universe,
        max_positions=spec.max_positions,
        max_position_pct=spec.max_position_pct,
        defensive_symbol=spec.defensive_symbol,
        intraday_stop_loss_pct=spec.intraday_stop_loss_pct,
        **extra,
    )
