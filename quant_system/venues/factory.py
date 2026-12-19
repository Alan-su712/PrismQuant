"""五通道交易客户端工厂与零成本只读连通性测试入口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.runtime_config import VENUE_PRESETS, UserRuntimeConfig, load_runtime_config
from quant_system.secrets_store import get_secret
from quant_system.venues.alpaca_client import DEFAULT_ALPACA_PAPER_URL, AlpacaClient
from quant_system.venues.base import MarketVenue
from quant_system.venues.binance_client import DEFAULT_BINANCE_BASE_URL, BinanceSpotClient
from quant_system.venues.bitget_client import DEFAULT_BITGET_BASE_URL, BitgetSpotClient
from quant_system.venues.bybit_client import (
    DEFAULT_BYBIT_BASE_URL,
    BybitSpotClient,
    load_bybit_oauth_credentials,
)
from quant_system.venues.gateio_client import DEFAULT_GATEIO_BASE_URL, GateIOSpotClient
from quant_system.venues.hyperliquid_client import DEFAULT_HYPERLIQUID_BASE_URL, HyperliquidClient
from quant_system.venues.ibkr_client import DEFAULT_IBKR_GATEWAY_URL, IBKRClient
from quant_system.venues.kucoin_client import DEFAULT_KUCOIN_BASE_URL, KuCoinSpotClient
from quant_system.venues.moomoo_client import DEFAULT_MOOMOO_HOST, DEFAULT_MOOMOO_PORT, MoomooClient
from quant_system.venues.okx_client import DEFAULT_OKX_BASE_URL, OKXSpotClient
from quant_system.venues.schwab_venue import SchwabVenue
from quant_system.venues.tradier_client import DEFAULT_TRADIER_SANDBOX_URL, TradierClient


def create_venue_client(
    venue_id: str | None = None,
    cfg: UserRuntimeConfig | None = None,
    *,
    secrets_path: Path | None = None,
    **kwargs: Any,
) -> MarketVenue:
    """按配置与加密密钥库构建对应 MarketVenue 实例。"""
    runtime_cfg = cfg or load_runtime_config()
    vid = str(venue_id or runtime_cfg.venue or "schwab").strip().lower()
    if vid not in VENUE_PRESETS:
        raise ValueError(f"不支持的交易通道：{venue_id}")

    custom_base = runtime_cfg.venue_base_url if vid == runtime_cfg.venue and runtime_cfg.venue_base_url else ""

    if vid == "schwab":
        return SchwabVenue(**kwargs)

    if vid == "ibkr":
        gw_url = kwargs.pop("gateway_url", runtime_cfg.ibkr_gateway_url or DEFAULT_IBKR_GATEWAY_URL)
        acct_id = kwargs.pop(
            "account_id",
            runtime_cfg.ibkr_account_id or get_secret("ibkr_account_id", env_var="IBKR_ACCOUNT_ID", path=secrets_path),
        )
        verify_ssl = kwargs.pop("verify_ssl", runtime_cfg.ibkr_verify_ssl)
        return IBKRClient(gateway_url=gw_url, account_id=acct_id, verify_ssl=verify_ssl, **kwargs)

    if vid == "binance":
        api_key = kwargs.pop(
            "api_key",
            get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path),
        )
        api_secret = kwargs.pop(
            "api_secret",
            get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path),
        )
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_BINANCE_BASE_URL)
        return BinanceSpotClient(api_key=api_key, api_secret=api_secret, base_url=base_url, **kwargs)

    if vid == "bybit":
        oauth_token_path = kwargs.pop("oauth_token_path", None)
        api_key = kwargs.pop(
            "api_key",
            get_secret("bybit_api_key", env_var="BYBIT_API_KEY", path=secrets_path),
        )
        api_secret = kwargs.pop(
            "api_secret",
            get_secret("bybit_api_secret", env_var="BYBIT_API_SECRET", path=secrets_path),
        )
        if not (api_key and api_secret) and (secrets_path is None or oauth_token_path is not None):
            oauth_creds = load_bybit_oauth_credentials(oauth_token_path)
            if oauth_creds:
                api_key = api_key or str(oauth_creds.get("api_key") or "")
                api_secret = api_secret or str(oauth_creds.get("api_secret") or "")
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_BYBIT_BASE_URL)
        return BybitSpotClient(api_key=api_key, api_secret=api_secret, base_url=base_url, **kwargs)

    if vid == "okx":
        api_key = kwargs.pop(
            "api_key",
            get_secret("okx_api_key", env_var="OKX_API_KEY", path=secrets_path),
        )
        api_secret = kwargs.pop(
            "api_secret",
            get_secret("okx_api_secret", env_var="OKX_API_SECRET", path=secrets_path),
        )
        passphrase = kwargs.pop(
            "passphrase",
            get_secret("okx_api_passphrase", env_var="OKX_API_PASSPHRASE", path=secrets_path),
        )
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_OKX_BASE_URL)
        return OKXSpotClient(
            api_key=api_key,
            api_secret=api_secret,
            passphrase=passphrase,
            base_url=base_url,
            **kwargs,
        )

    if vid == "alpaca":
        api_key = kwargs.pop("api_key", get_secret("alpaca_api_key", env_var="ALPACA_API_KEY", path=secrets_path))
        api_secret = kwargs.pop("api_secret", get_secret("alpaca_api_secret", env_var="ALPACA_API_SECRET", path=secrets_path))
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_ALPACA_PAPER_URL)
        return AlpacaClient(api_key=api_key, api_secret=api_secret, base_url=base_url, **kwargs)

    if vid == "tradier":
        token = kwargs.pop("access_token", get_secret("tradier_access_token", env_var="TRADIER_ACCESS_TOKEN", path=secrets_path))
        acct_id = kwargs.pop("account_id", get_secret("tradier_account_id", env_var="TRADIER_ACCOUNT_ID", path=secrets_path))
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_TRADIER_SANDBOX_URL)
        return TradierClient(access_token=token, account_id=acct_id, base_url=base_url, **kwargs)

    if vid == "moomoo":
        mm_host = kwargs.pop("host", getattr(runtime_cfg, "moomoo_host", DEFAULT_MOOMOO_HOST) or DEFAULT_MOOMOO_HOST)
        mm_port = kwargs.pop("port", getattr(runtime_cfg, "moomoo_port", DEFAULT_MOOMOO_PORT) or DEFAULT_MOOMOO_PORT)
        mm_env = kwargs.pop("trade_env", getattr(runtime_cfg, "moomoo_trade_env", "SIMULATE") or "SIMULATE")
        mm_acct = kwargs.pop(
            "account_id",
            getattr(runtime_cfg, "moomoo_account_id", "") or get_secret("moomoo_account_id", env_var="MOOMOO_ACCOUNT_ID", path=secrets_path),
        )
        mm_pwd = kwargs.pop("unlock_pwd", get_secret("moomoo_unlock_pwd", env_var="MOOMOO_UNLOCK_PWD", path=secrets_path))
        return MoomooClient(host=mm_host, port=mm_port, trade_env=mm_env, account_id=mm_acct, unlock_pwd=mm_pwd, **kwargs)

    if vid == "bitget":
        api_key = kwargs.pop("api_key", get_secret("bitget_api_key", env_var="BITGET_API_KEY", path=secrets_path))
        api_secret = kwargs.pop("api_secret", get_secret("bitget_api_secret", env_var="BITGET_API_SECRET", path=secrets_path))
        passphrase = kwargs.pop("passphrase", get_secret("bitget_api_passphrase", env_var="BITGET_API_PASSPHRASE", path=secrets_path))
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_BITGET_BASE_URL)
        return BitgetSpotClient(api_key=api_key, api_secret=api_secret, passphrase=passphrase, base_url=base_url, **kwargs)

    if vid == "gateio":
        api_key = kwargs.pop("api_key", get_secret("gateio_api_key", env_var="GATEIO_API_KEY", path=secrets_path))
        api_secret = kwargs.pop("api_secret", get_secret("gateio_api_secret", env_var="GATEIO_API_SECRET", path=secrets_path))
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_GATEIO_BASE_URL)
        return GateIOSpotClient(api_key=api_key, api_secret=api_secret, base_url=base_url, **kwargs)

    if vid == "kucoin":
        api_key = kwargs.pop("api_key", get_secret("kucoin_api_key", env_var="KUCOIN_API_KEY", path=secrets_path))
        api_secret = kwargs.pop("api_secret", get_secret("kucoin_api_secret", env_var="KUCOIN_API_SECRET", path=secrets_path))
        passphrase = kwargs.pop("passphrase", get_secret("kucoin_api_passphrase", env_var="KUCOIN_API_PASSPHRASE", path=secrets_path))
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_KUCOIN_BASE_URL)
        return KuCoinSpotClient(api_key=api_key, api_secret=api_secret, passphrase=passphrase, base_url=base_url, **kwargs)

    if vid == "hyperliquid":
        wallet = kwargs.pop("wallet_address", get_secret("hyperliquid_wallet_address", env_var="HYPERLIQUID_WALLET_ADDRESS", path=secrets_path))
        priv = kwargs.pop("private_key", get_secret("hyperliquid_private_key", env_var="HYPERLIQUID_PRIVATE_KEY", path=secrets_path))
        base_url = kwargs.pop("base_url", custom_base or DEFAULT_HYPERLIQUID_BASE_URL)
        return HyperliquidClient(wallet_address=wallet, private_key=priv, base_url=base_url, **kwargs)

    raise ValueError(f"不支持的交易通道：{vid}")


def test_venue_connection(
    venue_id: str,
    cfg: UserRuntimeConfig | None = None,
    *,
    secrets_path: Path | None = None,
    **kwargs: Any,
) -> dict[str, Any]:
    """测试目标通道公开行情延迟与（已填密钥时的）只读账户鉴权，全程 $0 零下单。"""
    vid = str(venue_id or "").strip().lower()
    if vid not in VENUE_PRESETS:
        return {
            "ok": False,
            "venue": vid,
            "market_track": "unknown",
            "public_quotes_ok": False,
            "auth_configured": False,
            "auth_ok": False,
            "latency_ms": 0.0,
            "message": f"未知交易通道：{venue_id}",
        }
    try:
        client = create_venue_client(vid, cfg=cfg, secrets_path=secrets_path, **kwargs)
        return client.test_connection()
    except Exception as err:  # noqa: BLE001
        return {
            "ok": False,
            "venue": vid,
            "market_track": str(VENUE_PRESETS[vid]["market_track"]),
            "public_quotes_ok": False,
            "auth_configured": False,
            "auth_ok": False,
            "latency_ms": 0.0,
            "message": f"初始化通道失败：{sanitize_text(str(err))}",
        }


test_venue_connection.__test__ = False  # type: ignore[attr-defined]
