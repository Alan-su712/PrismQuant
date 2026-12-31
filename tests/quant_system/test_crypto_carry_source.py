"""资金费率只读接口必须保留渠道、期次和零值的真实含义。"""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system import paths
from quant_system.crypto_derivs.omni_scanner import _score_futures_row
from quant_system.dashboard.routes_institutional import build_crypto_carry_payload, handle_institutional_get
from quant_system.venues.perps.alt_perps import (
    BitgetOmniAdapter, GateIOOmniAdapter, HyperliquidOmniAdapter, KuCoinOmniAdapter,
)
from quant_system.venues.perps.binance_perp import BinanceFuturesClient
from quant_system.venues.perps.bybit_perp import BybitOmniAdapter
from quant_system.venues.perps.okx_perp import OKXOmniAdapter


def _scan_row(premium):
    return _score_futures_row(
        symbol="BTCUSDT", underlying_type="COIN", prem=premium, tik={}, oi={}, taker={},
        tech={"ret_12_pct": 0, "ret_48_pct": 0, "rsi14": 50}, opt_iv=None,
    )


def _premium(venue, value):
    if venue == "binance":
        client = BinanceFuturesClient.__new__(BinanceFuturesClient)
        client._public_request = lambda *a: [{"symbol": "BTCUSDT", "lastFundingRate": value}]
        client._get_funding_intervals_map = lambda: {"BTCUSDT": 14400}
    elif venue == "okx":
        client = OKXOmniAdapter.__new__(OKXOmniAdapter)
        client.ticker_24hr = lambda *a: {"BTCUSDT": {"last_price": 100}}
        client._public_get = lambda *a: [{"instId": "BTC-USDT-SWAP", "fundingRate": value,
                                         "fundingTime": 1704067200000, "nextFundingTime": 1704074400000}]
    elif venue == "bybit":
        client = BybitOmniAdapter.__new__(BybitOmniAdapter)
        client._public_get = lambda *a: {"category": "linear", "list": [
            {"symbol": "BTCUSDT", "fundingRate": value, "fundingIntervalHour": "4"}
        ]}
    elif venue == "kucoin":
        client = KuCoinOmniAdapter.__new__(KuCoinOmniAdapter)
        client._active_contracts = lambda: [{"symbol": "XBTUSDTM", "fundingFeeRate": value}]
    elif venue == "hyperliquid":
        client = HyperliquidOmniAdapter.__new__(HyperliquidOmniAdapter)
        client._client = SimpleNamespace(meta_and_asset_ctxs=lambda: ([{"name": "BTC"}], [{"funding": value}]))
    else:
        cls = {"bitget": BitgetOmniAdapter, "gateio": GateIOOmniAdapter}[venue]
        client = cls.__new__(cls)
        client._fetch_tickers = lambda *a: [{"symbol": "BTCUSDT", "contract": "BTC_USDT",
                                             "fundingRate": value, "funding_rate": value,
                                             "fundingIntervalHour": "4"}]
    return client.premium_index()["BTCUSDT"]


@pytest.fixture
def scan(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "CRYPTO_ROOT_DIR", tmp_path / "crypto")
    monkeypatch.setattr(paths, "CRYPTO_OMNI_SCAN_PATH", tmp_path / "global.json")
    srv = SimpleNamespace(runtime_config_path=tmp_path / "config.json")
    srv.runtime_config_path.write_text(json.dumps({"venue": "bybit", "crypto_scan_pool": "crypto_major"}))
    paths.CRYPTO_OMNI_SCAN_PATH.write_text(json.dumps({"rows": [
        {"symbol": "WRONG", "venue": "binance", "funding_rate_8h_pct": 0.5}
    ]}))

    def write(rows, channel="bybit", **override):
        path = paths.crypto_scan_path(channel, "crypto_major")
        path.parent.mkdir(parents=True, exist_ok=True)
        data = dict(venue=channel, pool_mode="crypto_major", effective_feed_venue=channel,
                    generated_utc="2024-01-01T01:00:00+00:00", supported=True, rows=rows)
        data.update(override)
        path.write_text(json.dumps(data))

    return srv, write


def _request(srv, **kwargs):
    sent = []
    handler = SimpleNamespace(_send_json=lambda payload, code: sent.append((code, payload)))
    assert handle_institutional_get(handler, srv, "/api/crypto/carry-overview", kwargs)
    return sent[0]


@pytest.mark.parametrize("venue,seconds", [
    ("binance", 14400), ("bybit", 14400), ("okx", 7200), ("bitget", None),
    ("gateio", None), ("kucoin", None), ("hyperliquid", 3600),
])
def test_source_period_and_observed_zero_survive_scanner(scan, venue, seconds):
    srv, write = scan
    for value in (None, True, "NaN", "", "0", "0.00012345"):
        premium = _premium(venue, value)
        row = _scan_row(premium)
        write([row], venue)
        code, data = _request(srv, venue=[venue], pool=["crypto_major"])
        assert code == 200
        if value not in ("0", "0.00012345"):
            assert not data["available"] and not data["rows"]
            continue
        assert data["available"] and data["venue"] == data["effective_feed_venue"] == venue
        assert data["pool_mode"] == "crypto_major" and data["updated_at"] == "2024-01-01T01:00:00+00:00"
        out, = data["rows"]
        assert out["symbol"] == "BTCUSDT" and out["venue"] == venue.upper()
        assert out["funding_rate_pct"] == pytest.approx(float(value) * 100)
        assert out["funding_interval_sec"] == seconds and out["funding_8h_pct"] is None
        if seconds is None:
            assert out["funding_apr_pct"] is out["net_carry_apr_pct"] is data["avg_funding_apr_pct"] is None
            assert out["carry_signal"] == "UNAVAILABLE" and data["actionable_count"] == 0
        else:
            expected = round(float(value) * 100 * 86400 / seconds * 365, 2)
            assert out["annualized_funding_pct"] == out["funding_apr_pct"] == expected


@pytest.mark.parametrize("wrong", [
    {"venue": "okx"}, {"venue": ""}, {"pool_mode": "tradfi_perps"}, {"supported": False},
    {"effective_feed_venue": "binance_vision"}, {"effective_feed_venue": "okx"},
    {"effective_feed_venue": ""}, {"product_type": "spot"},
])
def test_wrong_cache_cannot_be_relabelled_as_requested_feed(scan, wrong):
    srv, write = scan
    write([{"symbol": "BTCUSDT", "funding_rate_8h_pct": 0.02}], **wrong)
    result = build_crypto_carry_payload(srv)
    assert not result["available"] and result["rows"] == []
    assert result["actionable_count"] == 0 and result["avg_funding_apr_pct"] is None


@pytest.mark.parametrize("wrong", [
    {"venue": "okx"}, {"effective_feed_venue": "binance_vision"}, {"asset_class": "SPOT"},
    {"product_type": "spot"}, {"funding_rate_pct": True}, {"funding_rate_pct": None},
    {"funding_rate_pct": 0}, {"funding_rate_pct": float("inf")}, {"funding_rate_verified": False},
])
def test_reject_wrong_product_missing_rate_and_unproven_zero(scan, wrong):
    srv, write = scan
    row = {"symbol": "BTCUSDT", "funding_rate_pct": 0.04, "annualized_funding_pct": 43.8}
    write([{**row, **wrong}, {"symbol": "ETHUSDT", "funding_apr_pct": 55}])
    assert not build_crypto_carry_payload(srv)["rows"]


def test_explicit_selection_and_legacy_single_source(scan):
    srv, write = scan
    rows = [{"symbol": "BTCUSDT", "funding_rate_pct": 0.02, "annualized_funding_pct": 21.9},
            {"symbol": "ETHUSDT", "funding_rate_8h_pct": -0.01, "open_interest_usd": 0.0}]
    write(rows)
    result = build_crypto_carry_payload(srv)
    assert result["top_symbol"] == "ETHUSDT" and result["avg_funding_apr_pct"] == -10.95
    assert result["rows"][0]["funding_interval_sec"] == 28800
    assert result["rows"][0]["open_interest_m"] == 0
    assert result["rows"][1]["funding_apr_pct"] is None and result["rows"][1]["open_interest_m"] is None
    code, data = _request(srv, venue=["okx"], pool=["crypto_major"])
    assert code == 200 and not data["available"]
    for params in ({"venue": ["bybit", "binance"]}, {"pool": ["crypto_major", "tradfi_perps"]},
                   {"venue": [""]}, {"product_type": ["spot"]}):
        assert _request(srv, **params)[0] == 400


@pytest.mark.parametrize("case", ["exact", "other", "duplicate", "seconds", "spot", "future", "alias", "bad_offset"])
def test_carry_evidence_requires_matching_contract_time_and_period(scan, case):
    srv, write = scan
    client = OKXOmniAdapter.__new__(OKXOmniAdapter)
    client.ticker_24hr = lambda *a: {"BTCUSDT": {"last_price": 100, "mark_price": 100}}
    items = [{"instId": "BTC-USDT-SWAP", "fundingRate": "0.0002",
              "fundingTime": 1704067200000, "nextFundingTime": 1704096000000}]
    if case == "other":
        items[0]["instId"] = "ETH-USDT-SWAP"
    elif case == "duplicate":
        items.append(dict(items[0], fundingRate="0.01"))
    elif case == "seconds":
        items[0].update(fundingTime=1704067200, nextFundingTime=1704096000)
    client._public_get = lambda *a: items
    venue = "okx"
    if case == "spot":
        venue = "bybit"
        client = BybitOmniAdapter.__new__(BybitOmniAdapter)
        client._public_get = lambda *a: {"category": "spot", "list": [
            {"symbol": "BTCUSDT", "fundingRate": "0.0002", "fundingIntervalHour": "4"}
        ]}
    row = _scan_row(client.premium_index()["BTCUSDT"])
    if case == "alias":
        row = {"symbol": "BTCUSDT", "funding_rate_8h_pct": 0.02, "funding_8h_pct": -0.03}
    when = {"future": "2099-01-01T00:00:00+00:00", "bad_offset": "2024-01-01T00:00:00+00:60"}
    write([row], venue, generated_utc=when.get(case, datetime.now(timezone.utc).isoformat()))
    code, data = _request(srv, venue=[venue], pool=["crypto_major"])
    assert code == 200
    if case == "exact":
        assert data["actionable_count"] == 1 and data["top_apr_pct"] == 21.9
    else:
        assert data["actionable_count"] == 0 and data["top_apr_pct"] is None


@pytest.mark.parametrize("case", ["ok", "duplicate", "missing_price", "tiny", "spot", "no_index"])
def test_only_observed_perpetual_prices_and_intervals_are_displayed(scan, case):
    srv, write = scan
    bybit = BybitOmniAdapter.__new__(BybitOmniAdapter)
    row = {"symbol": "BTCUSDT", "fundingRate": "0.0002", "fundingIntervalHour": "4",
           "markPrice": "100", "indexPrice": "98"}
    items = [row]
    if case == "duplicate":
        items.append(dict(row, fundingRate="-0.0002"))
    if case == "tiny":
        row["fundingIntervalHour"] = "0.0002777778"
    if case == "spot":
        row["contractType"] = "Spot"
    if case == "missing_price":
        row.pop("markPrice")
        row["lastPrice"] = "90"
    if case == "no_index":
        row.pop("indexPrice")
    bybit._public_get = lambda *a: {"category": "linear", "list": items}
    write([_scan_row(bybit.premium_index()["BTCUSDT"])], generated_utc=datetime.now(timezone.utc).isoformat())
    data = build_crypto_carry_payload(srv)
    if case == "ok":
        assert data["top_apr_pct"] == 43.8 and data["actionable_count"] == 1
    elif case == "no_index":
        assert data["rows"][0]["basis_bps"] is None
    elif case == "missing_price":
        row, = data["rows"]
        assert row["mark_price"] is row["basis_bps"] is row["open_interest_m"] is None
        assert data["actionable_count"] == 0
    else:
        assert data["actionable_count"] == 0


@pytest.mark.parametrize("change", [
    {"contract_type": "SPOT"}, {"market_track": "crypto_spot"}, {"source": "okx"},
    {"feed_source": "binance"}, {"base_currency": "ETH"}, {"pool_mode": "tradfi_perps"},
    {"symbol": "BTC-USDT-SPOT"}, {"mark_price": None}, {"symbol": None},
])
def test_invalid_symbol_or_source_never_borrows_other_rows_evidence(scan, change):
    srv, write = scan
    row = dict(symbol="BTCUSDT", funding_rate_8h_pct=0.02, mark_price=123)
    valid = dict(row, symbol="ETHUSDT")
    write([{**row, **change}, valid], generated_utc=datetime.now(timezone.utc).isoformat())
    result = build_crypto_carry_payload(srv)
    assert [r["symbol"] for r in result["rows"] if r["carry_signal"] == "LONG_SPOT_SHORT_PERP"] == ["ETHUSDT"]


@pytest.mark.parametrize("case", ["conflict", "expired", "duplicate", "missing_mark", "valid"])
def test_old_and_new_references_share_one_evidence_rule(scan, case):
    srv, write = scan
    now = datetime.now(timezone.utc)
    when = now - timedelta(hours=9) if case == "expired" else now
    metadata = {"updated_at": (now + timedelta(days=1)).isoformat()} if case == "conflict" else {}
    rows = [{"symbol": "BTCUSDT", "funding_rate_verified": True, "observed_funding_pct": 0.02,
             "funding_interval_sec": 28800}, {"symbol": "ETHUSDT", "funding_8h_pct": 0.02}]
    if case != "missing_mark":
        for row in rows:
            row["mark_price"] = 100
    if case == "duplicate":
        rows.append(dict(rows[0], observed_funding_pct=-0.02))
    write(rows, generated_utc=when.isoformat(), **metadata)
    res = build_crypto_carry_payload(srv)
    assert res["actionable_count"] == {"valid": 2, "duplicate": 1}.get(case, 0)
    assert res["reference_only"] and not res["execution_enabled"]
