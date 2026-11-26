"""五通道交易客户端工厂与零成本只读连通性测试入口。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.runtime_config import VENUE_PRESETS, UserRuntimeConfig, load_runtime_config
from quant_system.secrets_store import get_secret
from quant_system.venues.base import MarketVenue
from quant_system.venues.binance_client import DEFAULT_BINANCE_BASE_URL, BinanceSpotClient
from quant_system.venues.bybit_client import (
    DEFAULT_BYBIT_BASE_URL,
    BybitSpotClient,
    load_bybit_oauth_credentials,
)
from quant_system.venues.ibkr_client import DEFAULT_IBKR_GATEWAY_URL, IBKRClient
from quant_system.venues.okx_client import DEFAULT_OKX_BASE_URL, OKXSpotClient
from quant_system.venues.schwab_venue import SchwabVenue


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
            runtime_cfg.ibkr_account_id
            or get_secret("ibkr_account_id", env_var="IBKR_ACCOUNT_ID", path=secrets_path),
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

