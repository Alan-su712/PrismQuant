"""11 大交易渠道全栈扩展回归测试（注册表、美股 Alpaca/Tradier、加密 Bitget/Gate/KuCoin/Hyperliquid、签名与安全白名单）。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.onboarding_guides import VENUE_ONBOARDING_GUIDES
from quant_system.prism_core.exchanges.bitget_adapter import BitgetOmniAdapter
from quant_system.prism_core.exchanges.gateio_adapter import GateIOOmniAdapter
from quant_system.prism_core.exchanges.hyperliquid_adapter import HyperliquidOmniAdapter
from quant_system.prism_core.exchanges.kucoin_adapter import KuCoinOmniAdapter, from_kucoin_futures_symbol, to_kucoin_futures_symbol
from quant_system.prism_core.exchanges.registry import EXCHANGE_PROFILES, get_exchange_profile, get_omni_adapter
from quant_system.runtime_config import (
    CRYPTO_VENUE_IDS,
    TRADFI_VENUE_IDS,
    VALID_CRYPTO_KLINE_SOURCES,
    VALID_TRADFI_KLINE_SOURCES,
    VENUE_PRESETS,
    UserRuntimeConfig,
    is_crypto_venue,
    is_tradfi_venue,
)
from quant_system.settings_service import OFFICIAL_VENUE_HOSTS, apply_settings_update, build_settings_snapshot
from quant_system.venues.alpaca_client import AlpacaClient
from quant_system.venues.base import MarketVenue, from_venue_symbol, to_venue_symbol
from quant_system.venues.bitget_client import BitgetSpotClient, bitget_sign
from quant_system.venues.factory import create_venue_client
from quant_system.venues.gateio_client import GateIOSpotClient, gateio_sign
from quant_system.venues.hyperliquid_client import HyperliquidClient
from quant_system.venues.kucoin_client import KuCoinSpotClient, kucoin_sign
from quant_system.venues.tradier_client import TradierClient


def test_registry_11_venues_complete_and_consistent():
    expected_tradfi = {"schwab", "ibkr", "alpaca", "tradier"}
    expected_crypto = {"binance", "bybit", "okx", "bitget", "gateio", "kucoin", "hyperliquid"}
    expected_all = expected_tradfi | expected_crypto

    assert set(VENUE_PRESETS.keys()) == expected_all
    assert TRADFI_VENUE_IDS == expected_tradfi
    assert CRYPTO_VENUE_IDS == expected_crypto
    assert set(EXCHANGE_PROFILES.keys()) == expected_all
    assert set(OFFICIAL_VENUE_HOSTS.keys()) == expected_all
    assert set(VENUE_ONBOARDING_GUIDES.keys()) == expected_all

    for v in expected_tradfi:
        assert is_tradfi_venue(v) is True
        assert is_crypto_venue(v) is False
        assert v in VALID_TRADFI_KLINE_SOURCES
        assert get_exchange_profile(v).domain == "tradfi"

    for v in expected_crypto:
        assert is_crypto_venue(v) is True
        assert is_tradfi_venue(v) is False
        assert get_exchange_profile(v).domain == "crypto"
        assert get_exchange_profile(v).supports_perpetuals is True
        if v != "binance":
            assert v in VALID_CRYPTO_KLINE_SOURCES


def test_symbol_conversion_all_new_venues():
    assert to_venue_symbol("BTCUSDT", "okx") == "BTC-USDT"
    assert to_venue_symbol("BTCUSDT", "kucoin") == "BTC-USDT"
    assert to_venue_symbol("BTCUSDT", "gateio") == "BTC_USDT"
    assert to_venue_symbol("BTCUSDT", "bitget") == "BTCUSDT"
    assert to_venue_symbol("BTCUSDT", "hyperliquid") == "BTC"

    assert from_venue_symbol("BTC_USDT", "gateio") == "BTCUSDT"
    assert from_venue_symbol("BTC-USDT", "kucoin") == "BTCUSDT"
    assert from_venue_symbol("XBTUSDTM", "kucoin") == "BTCUSDT"
    assert from_venue_symbol("BTC", "hyperliquid") == "BTCUSDT"
    assert to_kucoin_futures_symbol("BTCUSDT") == "XBTUSDTM"
    assert from_kucoin_futures_symbol("XBTUSDTM") == "BTCUSDT"


def test_alpaca_client_full_protocol():
    calls: list[tuple[str, str]] = []

    def mock_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        del timeout
        assert headers.get("APCA-API-KEY-ID") == "PKTEST123"
        assert headers.get("APCA-API-SECRET-KEY") == "SKTEST456"
        calls.append((method, url))
        if "/v2/stocks/quotes/latest" in url:
            return {"quotes": {"SPY": {"bp": 580.1, "ap": 580.2, "t": "2026-12-01T15:00:00Z"}}}
        if "/v2/stocks/trades/latest" in url:
            return {"trades": {"SPY": {"p": 580.15, "t": "2026-12-01T15:00:01Z"}}}
        if "/v2/stocks/SPY/bars" in url:
            return {"bars": [{"t": "2026-12-01T05:00:00Z", "o": 578, "h": 582, "l": 577, "c": 580.5, "v": 120000}]}
        if url.endswith("/v2/account"):
            return {"account_number": "PA12345", "cash": "25000.50"}
        if url.endswith("/v2/positions"):
            return [{"symbol": "SPY", "qty": "10", "side": "long", "avg_entry_price": "570.0", "current_price": "580.15"}]
        if method == "POST" and url.endswith("/v2/orders"):
            payload = json.loads((body or b"{}").decode("utf-8"))
            assert payload["type"] == "limit"
            return {"id": "alp-ord-99"}
        if method == "GET" and "/v2/orders/alp-ord-99" in url:
            return {"id": "alp-ord-99", "status": "filled", "filled_qty": "2"}
        if method == "DELETE" and "/v2/orders/alp-ord-99" in url:
            return {}
        return []

    cli = AlpacaClient(api_key="PKTEST123", api_secret="SKTEST456", transport=mock_tx)
    assert isinstance(cli, MarketVenue)
    q = cli.quotes(["SPY"])
    assert q["SPY"].last == pytest.approx(580.15)
    bars = cli.daily_bars("SPY", days=30)
    assert len(bars) == 1 and bars[0].symbol == "SPY" and bars[0].close == pytest.approx(580.5)
    acct_id, cash, pos = cli.account_snapshot()
    assert acct_id == "PA12345" and cash == pytest.approx(25000.5) and "SPY" in pos
    oid = cli.place_limit("SPY", "buy", 2, 579.0)
    assert oid == "alp-ord-99"
    assert cli.get_order_status(oid) == ("FILLED", 2.0)
    cli.cancel(oid)
    conn = cli.test_connection()
    assert conn["ok"] is True and conn["mode"] == "paper_sandbox"


def test_tradier_client_full_protocol():
    def mock_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        del body, timeout
        assert headers.get("Authorization") == "Bearer tok-xyz"
        if "/v1/user/profile" in url:
            return {"profile": {"account": {"account_number": "VA8888"}}}
        if "/v1/markets/quotes" in url:
            return {"quotes": {"quote": {"symbol": "QQQ", "bid": 510.1, "ask": 510.3, "last": 510.2}}}
        if "/v1/markets/history" in url:
            return {"history": {"day": [{"date": "2026-12-01", "open": 505, "high": 512, "low": 504, "close": 510.2, "volume": 50000}]}}
        if "/balances" in url:
            return {"balances": {"total_cash": 15000.0}}
        if "/positions" in url:
            return {"positions": {"position": {"symbol": "QQQ", "quantity": 5, "cost_basis": 2500.0}}}
        if method == "POST" and "/orders" in url:
            return {"order": {"id": 7711}}
        if method == "GET" and "/orders/7711" in url:
            return {"order": {"id": 7711, "status": "open", "exec_quantity": 0}}
        if method == "DELETE" and "/orders/7711" in url:
            return {"order": {"id": 7711, "status": "ok"}}
        return {}

    cli = TradierClient(access_token="tok-xyz", transport=mock_tx)
    assert isinstance(cli, MarketVenue)
    assert cli.quotes(["QQQ"])["QQQ"].last == pytest.approx(510.2)
    bars = cli.daily_bars("QQQ", days=20)
    assert len(bars) == 1 and bars[0].symbol == "QQQ"
    aid, cash, pos = cli.account_snapshot()
    assert aid == "VA8888" and cash == pytest.approx(15000.0) and pos["QQQ"].avg_price == pytest.approx(500.0)
    oid = cli.place_limit("QQQ", "buy", 3, 509.0)
    assert oid == "7711"
    assert cli.get_order_status(oid) == ("OPEN", 0.0)
    cli.cancel(oid)
    assert cli.test_connection()["ok"] is True


def test_crypto_signatures_and_adapters():
    # 1. Bitget signature & adapter
    sig_bg = bitget_sign("1700000000000", "GET", "/api/v2/spot/account/assets", "", "", "sec-bg")
    assert len(sig_bg) > 20
    # 2. Gate.io HMAC-SHA512 signature (128 hex chars)
    sig_gt = gateio_sign("GET", "/api/v4/spot/accounts", "", "", "1700000000", "sec-gt")
    assert len(sig_gt) == 128
    # 3. KuCoin API v2 signature + encrypted passphrase
    sig_kc, enc_p = kucoin_sign("1700000000000", "GET", "/api/v1/accounts", "", "sec-kc", "pass-kc")
    assert len(sig_kc) > 20 and len(enc_p) > 20

    fixed_now = lambda: datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)

    # Bitget Omni mock
    def bg_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        del method, headers, body, timeout
        if "/mix/market/tickers" in url:
            return {"code": "00000", "data": [{"symbol": "BTCUSDT", "lastPr": "95000", "markPrice": "95010", "indexPrice": "95000", "fundingRate": "0.0001", "change24h": "0.025", "usdtVolume": "12345678"}]}
        if "/mix/market/candles" in url:
            return {"code": "00000", "data": [["1764759600000", "94000", "95200", "93900", "95000", "123.4"]]}
        return {"code": "00000", "data": []}

    bg = BitgetOmniAdapter(transport=bg_tx, clock=fixed_now)
    assert bg.premium_index()["BTCUSDT"]["mark_price"] == pytest.approx(95010.0)
    assert bg.klines("BTCUSDT", interval="1h", closed_only=False)[0].close == pytest.approx(95000.0)

    # Gate.io Omni mock
    def gt_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        del method, headers, body, timeout
        if "/futures/usdt/tickers" in url:
            return [{"contract": "BTC_USDT", "last": "95100", "mark_price": "95105", "index_price": "95100", "funding_rate": "0.0002", "change_percentage": "1.8", "volume_24h_quote": "9876543"}]
        if "/futures/usdt/candlesticks" in url:
            return [{"t": 1764759600, "o": "94500", "h": "95300", "l": "94400", "c": "95100", "v": 888}]
        return []

    gt = GateIOOmniAdapter(transport=gt_tx, clock=fixed_now)
    assert gt.premium_index()["BTCUSDT"]["mark_price"] == pytest.approx(95105.0)
    assert gt.klines("BTCUSDT", interval="1h", closed_only=False)[0].close == pytest.approx(95100.0)

    # KuCoin Omni mock (XBTUSDTM -> BTCUSDT)
    def kc_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        del method, headers, body, timeout
        if "/contracts/active" in url:
            return {"code": "200000", "data": [{"symbol": "XBTUSDTM", "markPrice": 95200, "indexPrice": 95190, "lastTradePrice": 95205, "fundingFeeRate": 0.0001, "turnoverOf24h": 5000000, "priceChgPct": 0.015}]}
        if "/kline/query" in url:
            return {"code": "200000", "data": [[1764759600000, 94800, 95400, 94700, 95200, 456]]}
        return {"code": "200000", "data": []}

    kc = KuCoinOmniAdapter(transport=kc_tx, clock=fixed_now)
    assert kc.premium_index()["BTCUSDT"]["mark_price"] == pytest.approx(95200.0)
    assert kc.klines("BTCUSDT", interval="1h", closed_only=False)[0].symbol == "BTCUSDT"

    # Hyperliquid DEX mock (/info JSON-RPC + read-only 0x clearinghouseState)
    def hl_tx(method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> Any:
        del method, url, headers, timeout
        req = json.loads((body or b"{}").decode("utf-8"))
        rtype = req.get("type")
        if rtype == "metaAndAssetCtxs":
            return [
                {"universe": [{"name": "BTC", "szDecimals": 5, "maxLeverage": 50}]},
                [{"markPx": "95300", "oraclePx": "95290", "midPx": "95300", "funding": "0.0000125", "openInterest": "1234.5", "dayNtlVlm": "550000000", "prevDayPx": "94000"}],
            ]
        if rtype == "candleSnapshot":
            return [{"t": 1764759600000, "o": "95000", "h": "95500", "l": "94900", "c": "95300", "v": "77.5"}]
        if rtype == "l2Book":
            return {"levels": [[{"px": "95299", "sz": "2.0"}], [{"px": "95301", "sz": "1.0"}]]}
        if rtype == "clearinghouseState":
            return {
                "withdrawable": "4200.5",
                "marginSummary": {"accountValue": "5000.0", "totalMarginUsed": "800.0"},
                "assetPositions": [{"position": {"coin": "BTC", "szi": "0.05", "entryPx": "94000", "positionValue": "4765", "unrealizedPnl": "65.0", "leverage": {"value": 5}}}],
            }
        if rtype == "openOrders":
            return []
        return {}

    addr = "0x" + "a" * 40
    hl = HyperliquidOmniAdapter(wallet_address=addr, transport=hl_tx, clock=fixed_now)
    assert hl.premium_index()["BTCUSDT"]["mark_price"] == pytest.approx(95300.0)
    assert hl.klines("BTCUSDT", interval="1h", closed_only=False)[0].close == pytest.approx(95300.0)
    assert hl.orderbook_imbalance("BTCUSDT").best_bid == pytest.approx(95299.0)
    acct = hl.account_summary()
    assert acct["status"] == "ok" and acct["margin_balance_usd"] == pytest.approx(5000.0)
    assert len(acct["positions"]) == 1 and acct["positions"][0]["symbol"] == "BTCUSDT"


def test_factories_and_security_exfiltration_guard(tmp_path: Path):
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.enc"
    cfg = UserRuntimeConfig()

    # 工厂支持全部 11 家渠道构建
    assert isinstance(create_venue_client("alpaca", cfg, secrets_path=sec_p), AlpacaClient)
    assert isinstance(create_venue_client("tradier", cfg, secrets_path=sec_p), TradierClient)
    assert isinstance(create_venue_client("bitget", cfg, secrets_path=sec_p), BitgetSpotClient)
    assert isinstance(create_venue_client("gateio", cfg, secrets_path=sec_p), GateIOSpotClient)
    assert isinstance(create_venue_client("kucoin", cfg, secrets_path=sec_p), KuCoinSpotClient)
    assert isinstance(create_venue_client("hyperliquid", cfg, secrets_path=sec_p), HyperliquidClient)

    for cv in ("bitget", "gateio", "kucoin", "hyperliquid"):
        ad = get_omni_adapter(cv, secrets_path=sec_p)
        assert ad.profile.venue_id == cv

    # Alpaca 从 Paper 官方域切换至 Live 官方域放行（白名单命中）
    snap = apply_settings_update(
        {
            "config": {"venue": "alpaca", "venue_base_url": "https://api.alpaca.markets"},
            "secrets": {"alpaca_api_key": "PK1", "alpaca_api_secret": "SK1"},
        },
        config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert snap["config"]["venue"] == "alpaca"
    assert UserRuntimeConfig.from_dict(snap["config"]).active_domain == "tradfi"
    assert len(snap["venue_presets"]) == 11

    # 两步式密钥外带阻断：切至非官方恶意域名但不重传密钥 -> 必须抛 ValueError
    with pytest.raises(ValueError, match="安全限制"):
        apply_settings_update(
            {"config": {"venue": "alpaca", "venue_base_url": "https://evil.attacker.example"}},
            config_path=cfg_p,
            secrets_path=sec_p,
        )

    # 切换至 Hyperliquid 自动落入 crypto_omni 分区
    snap2 = apply_settings_update(
        {"config": {"venue": "hyperliquid"}},
        config_path=cfg_p,
        secrets_path=sec_p,
    )
    assert snap2["config"]["venue"] == "hyperliquid"
    assert UserRuntimeConfig.from_dict(snap2["config"]).active_domain == "crypto"
    assert snap2["config"]["workspace_partition"] == "crypto_omni"
    full = build_settings_snapshot(config_path=cfg_p, secrets_path=sec_p)
    assert "hyperliquid" in full["venue_presets"] and "alpaca" in full["venue_presets"]
