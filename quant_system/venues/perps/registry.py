"""全渠道交易所画像注册表与永续合约统一适配器工厂。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from quant_system.venues.perps.alt_perps import (
    BITGET_PROFILE,
    GATEIO_PROFILE,
    HYPERLIQUID_PROFILE,
    KUCOIN_PROFILE,
    BitgetOmniAdapter,
    GateIOOmniAdapter,
    HyperliquidOmniAdapter,
    KuCoinOmniAdapter,
)
from quant_system.venues.perps.base import ExchangeProfile, OmniExchangeAdapter
from quant_system.venues.perps.binance_perp import BINANCE_PROFILE, BinanceOmniAdapter
from quant_system.venues.perps.bybit_perp import BYBIT_PROFILE, BybitOmniAdapter
from quant_system.venues.perps.okx_perp import OKX_PROFILE, OKXOmniAdapter

SCHWAB_PROFILE = ExchangeProfile(
    venue_id="schwab", display_name="Charles Schwab", display_name_zh="嘉信理财",
    domain="tradfi", perp_api_label="US Cash Equity / OPRA",
    supports_perpetuals=False, supports_tradfi_perps=False, supports_options=True,
    supports_alpha_pool=False, supports_funding_arb=False, maker_fee_bps=0.0, taker_fee_bps=0.0, default_min_notional_usd=1.0,
)
IBKR_PROFILE = ExchangeProfile(
    venue_id="ibkr", display_name="Interactive Brokers", display_name_zh="盈透证券",
    domain="tradfi", perp_api_label="US Equity Client Portal",
    supports_perpetuals=False, supports_tradfi_perps=False, supports_options=True,
    supports_alpha_pool=False, supports_funding_arb=False, maker_fee_bps=0.5, taker_fee_bps=0.5, default_min_notional_usd=1.0,
)
ALPACA_PROFILE = ExchangeProfile(
    venue_id="alpaca", display_name="Alpaca Markets", display_name_zh="Alpaca 美股",
    domain="tradfi", perp_api_label="US Equity REST v2 (Paper/Live)",
    supports_perpetuals=False, supports_tradfi_perps=False, supports_options=False,
    supports_alpha_pool=False, supports_funding_arb=False, maker_fee_bps=0.0, taker_fee_bps=0.0, default_min_notional_usd=1.0,
)
TRADIER_PROFILE = ExchangeProfile(
    venue_id="tradier", display_name="Tradier Brokerage", display_name_zh="Tradier 美股",
    domain="tradfi", perp_api_label="US Equity & Options REST v1",
    supports_perpetuals=False, supports_tradfi_perps=False, supports_options=True,
    supports_alpha_pool=False, supports_funding_arb=False, maker_fee_bps=0.0, taker_fee_bps=0.0, default_min_notional_usd=1.0,
)
MOOMOO_PROFILE = ExchangeProfile(
    venue_id="moomoo", display_name="Moomoo / Futu OpenD", display_name_zh="富途 / Moomoo",
    domain="tradfi", perp_api_label="US Equity & Options OpenD",
    supports_perpetuals=False, supports_tradfi_perps=False, supports_options=True,
    supports_alpha_pool=False, supports_funding_arb=False, maker_fee_bps=0.0, taker_fee_bps=0.0, default_min_notional_usd=1.0,
)

EXCHANGE_PROFILES: dict[str, ExchangeProfile] = {
    "schwab": SCHWAB_PROFILE, "ibkr": IBKR_PROFILE, "alpaca": ALPACA_PROFILE, "tradier": TRADIER_PROFILE, "moomoo": MOOMOO_PROFILE,
    "binance": BINANCE_PROFILE, "bybit": BYBIT_PROFILE, "okx": OKX_PROFILE,
    "bitget": BITGET_PROFILE, "gateio": GATEIO_PROFILE, "kucoin": KUCOIN_PROFILE, "hyperliquid": HYPERLIQUID_PROFILE,
}

_ADAPTER_CLS: dict[str, type] = {
    "binance": BinanceOmniAdapter,
    "bybit": BybitOmniAdapter,
    "okx": OKXOmniAdapter,
    "bitget": BitgetOmniAdapter,
    "gateio": GateIOOmniAdapter,
    "kucoin": KuCoinOmniAdapter,
    "hyperliquid": HyperliquidOmniAdapter,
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
    """按当前激活渠道返回对应的加密衍生品统一适配器（支持全 7 大加密平台）。"""
    vid = str(venue_id or "binance").strip().lower()
    cls = _ADAPTER_CLS.get(vid)
    if cls is None:
        raise ValueError(
            f"未知的加密交易所渠道 {venue_id!r}：统一衍生品适配器仅支持 "
            "binance/bybit/okx/bitget/gateio/kucoin/hyperliquid"
        )
    return cls.from_runtime(secrets_path=secrets_path, timeout=timeout, transport=transport)
