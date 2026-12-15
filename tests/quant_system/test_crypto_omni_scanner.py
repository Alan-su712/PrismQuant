"""加密全市场衍生品矩阵扫描器离线单元测试（重点覆盖 Binance HTTP 451 地域限制自动降级）。"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from quant_system.crypto_derivs import omni_scanner
from quant_system.venues.perps import registry as perps_registry


class _FakeRestrictedBinanceAdapter:
    profile = SimpleNamespace(
        display_name="Binance",
        supports_alpha_pool=True,
        supports_tradfi_perps=True,
        supports_options=False,
        to_dict=lambda: {"venue": "binance", "display_name": "Binance"},
    )

    def exchange_info(self) -> dict[str, Any]:
        raise RuntimeError(
            'Binance USD-M Futures HTTP 451: {"code":0,"msg":"Service unavailable from a restricted location"}'
        )

    def premium_index(self) -> dict[str, Any]:
        return {}

    def ticker_24hr(self) -> dict[str, Any]:
        return {}


class _FakeOkxFallbackAdapter:
    profile = SimpleNamespace(
        display_name="OKX",
        supports_alpha_pool=False,
        supports_tradfi_perps=False,
        supports_options=False,
        to_dict=lambda: {"venue": "okx", "display_name": "OKX"},
    )

    def exchange_info(self) -> dict[str, Any]:
        return {
            "symbols": {
                "BTCUSDT": {"underlying_type": "COIN"},
                "ETHUSDT": {"underlying_type": "COIN"},
            },
            "counts_by_type": {"COIN": 2},
        }

    def premium_index(self) -> dict[str, Any]:
        return {
            "BTCUSDT": {
                "mark_price": 68000.0,
                "basis_bps": 4.2,
                "last_funding_pct": 0.01,
                "annualized_funding_pct": 10.95,
            },
            "ETHUSDT": {
                "mark_price": 3200.0,
                "basis_bps": 2.1,
                "last_funding_pct": 0.008,
                "annualized_funding_pct": 8.76,
            },
        }

    def ticker_24hr(self) -> dict[str, Any]:
        return {
            "BTCUSDT": {"last_price": 68010.0, "price_change_pct": 2.4, "quote_volume_usd": 1_800_000_000.0},
            "ETHUSDT": {"last_price": 3202.0, "price_change_pct": 1.6, "quote_volume_usd": 920_000_000.0},
        }

    def open_interest_change(self, symbol: str, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        return {"oi_change_pct": 1.8}

    def taker_long_short_ratio(self, symbol: str, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        return {"window_ratio": 1.15}

    def klines(self, symbol: str, interval: str = "1h", limit: int = 72, closed_only: bool = True) -> list[Any]:
        base = 67000.0 if symbol == "BTCUSDT" else 3100.0
        return [
            SimpleNamespace(
                open=base + i * 10.0,
                high=base + i * 10.0 + 25.0,
                low=base + i * 10.0 - 15.0,
                close=base + i * 10.0 + 12.0,
                volume=1200.0,
            )
            for i in range(30)
        ]


def test_binance_http_451_auto_falls_back_to_okx(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    calls: list[str] = []

    def _fake_get_adapter(venue: str, **_kwargs: Any) -> Any:
        calls.append(venue)
        if venue == "binance":
            return _FakeRestrictedBinanceAdapter()
        if venue == "okx":
            return _FakeOkxFallbackAdapter()
        raise AssertionError(f"unexpected venue call: {venue}")

    monkeypatch.setattr(perps_registry, "get_omni_adapter", _fake_get_adapter)

    result = omni_scanner.scan_crypto_omni_matrix(
        venue="binance",
        pool_mode="crypto_major",
        use_llm=False,
        limit=6,
        save_path=tmp_path / "scan.json",
    )

    assert calls == ["binance", "okx"]
    assert result["venue"] == "binance"
    assert result["effective_feed_venue"] == "okx"
    assert "451" in result["fallback_notice"]
    assert "OKX" in result["fallback_notice"]
    assert len(result["rows"]) == 2
    assert {r["symbol"] for r in result["rows"]} == {"BTCUSDT", "ETHUSDT"}


def test_non_451_binance_error_is_not_swallowed(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    class _NetworkBrokenAdapter(_FakeRestrictedBinanceAdapter):
        def exchange_info(self) -> dict[str, Any]:
            raise RuntimeError("connection reset by peer")

    monkeypatch.setattr(perps_registry, "get_omni_adapter", lambda venue, **_kw: _NetworkBrokenAdapter())

    with pytest.raises(RuntimeError, match="connection reset by peer"):
        omni_scanner.scan_crypto_omni_matrix(
            venue="binance",
            pool_mode="crypto_major",
            use_llm=False,
            save_path=tmp_path / "scan.json",
        )
