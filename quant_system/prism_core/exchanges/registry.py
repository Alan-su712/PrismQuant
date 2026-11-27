"""多交易所衍生品统一注册与工厂（驱动前端动态能力矩阵与零跨所串台路由）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from quant_system.prism_core.exchanges.base import ExchangeProfile, OmniExchangeAdapter
from quant_system.prism_core.exchanges.binance_adapter import BINANCE_PROFILE, BinanceOmniAdapter
from quant_system.prism_core.exchanges.bybit_adapter import BYBIT_PROFILE, BybitOmniAdapter
from quant_system.prism_core.exchanges.okx_adapter import OKX_PROFILE, OKXOmniAdapter

SCHWAB_PROFILE = ExchangeProfile(
    venue_id="schwab",
    display_name="Charles Schwab",
    display_name_zh="嘉信理财",
    domain="tradfi",
    perp_api_label="US Cash Equity / OPRA",
    supports_perpetuals=False,
    supports_tradfi_perps=False,
    supports_options=True,
    supports_alpha_pool=False,
    supports_funding_arb=False,
    maker_fee_bps=0.0,
    taker_fee_bps=0.0,
    default_min_notional_usd=1.0,
)

IBKR_PROFILE = ExchangeProfile(
    venue_id="ibkr",
    display_name="Interactive Brokers",
    display_name_zh="盈透证券",
    domain="tradfi",
    perp_api_label="US Equity Client Portal",
    supports_perpetuals=False,
    supports_tradfi_perps=False,
    supports_options=True,
    supports_alpha_pool=False,
    supports_funding_arb=False,
    maker_fee_bps=0.5,
    taker_fee_bps=0.5,
    default_min_notional_usd=1.0,
)

EXCHANGE_PROFILES: dict[str, ExchangeProfile] = {
    "schwab": SCHWAB_PROFILE,
    "ibkr": IBKR_PROFILE,
    "binance": BINANCE_PROFILE,
    "bybit": BYBIT_PROFILE,
    "okx": OKX_PROFILE,
}


def get_exchange_profile(venue_id: str) -> ExchangeProfile:
    vid = str(venue_id or "schwab").strip().lower()
    return EXCHANGE_PROFILES.get(vid, SCHWAB_PROFILE)


def list_exchange_profiles() -> dict[str, dict[str, Any]]:
    return {k: v.to_dict() for k, v in EXCHANGE_PROFILES.items()}


def get_omni_adapter(
    venue_id: str,
    *,
    secrets_path: Path | None = None,
    timeout: float = 10.0,
    transport: Any = None,
) -> OmniExchangeAdapter:
    """按当前激活渠道返回对应的加密衍生品统一适配器（严格消除写死币安）。"""
    vid = str(venue_id or "binance").strip().lower()
    if vid == "bybit":
        return BybitOmniAdapter.from_runtime(secrets_path=secrets_path, timeout=timeout, transport=transport)
    if vid == "okx":
        return OKXOmniAdapter.from_runtime(secrets_path=secrets_path, timeout=timeout, transport=transport)
    return BinanceOmniAdapter.from_runtime(secrets_path=secrets_path, timeout=timeout, transport=transport)
