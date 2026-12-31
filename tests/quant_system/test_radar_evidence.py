"""隔离回执和内存页面验证渠道、时钟、估值与成本缺失，不访问账户或真实行情。"""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system import risk_radar as radar
from quant_system.broker.base import Position, Quote
from quant_system.config import Settings
from quant_system.venues.ibkr_client import IBKRClient

NOW = datetime(2024, 5, 9, 15, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    from quant_system.venues.perps import registry

    monkeypatch.setattr(registry, "get_omni_adapter", lambda *a, **kw: SimpleNamespace(account_summary=lambda: {}))


def _build(tmp_path, venue, client):
    report = radar.build_risk_radar_report(
        venue=venue, runtime_config_path=tmp_path / "config.json", venue_client=client, now=NOW, save_path=None,
    )
    json.dumps(report, allow_nan=False)
    assert report["venue"] == venue
    assert "总权益" in radar.format_risk_radar_summary(report)
    return report


def _client(venue, positions, quotes=None):
    return SimpleNamespace(
        venue_id=venue, account_snapshot=lambda: ("demo", 100, positions),
        quotes=lambda _: quotes or {}, open_orders=lambda: [],
    )


def _schwab(**values):
    pos = {"symbol": "SPY", "longQuantity": 2, "marketValue": 500, **values}
    return {"securitiesAccount": {"currentBalances": {"liquidationValue": 600}, "positions": [pos]}}


@pytest.mark.parametrize("venue", ["moomoo", "futu", "alpaca", "tradier", "unknown", "", "hyperliquid"])
def test_missing_radar_adapter_cannot_access_another_account(tmp_path, monkeypatch, venue):
    def forbidden(*a, **kw):
        pytest.fail("禁止回退到其他渠道或产品")

    from quant_system.venues import factory

    monkeypatch.setattr(factory, "create_venue_client", forbidden)
    monkeypatch.setattr(radar, "_fetch_schwab_account_live", forbidden)
    with pytest.raises(ValueError):
        radar.build_risk_radar_report(venue=venue, save_path=tmp_path / "never.json")
    assert not (tmp_path / "never.json").exists()


@pytest.mark.parametrize("venue", ["ibkr", "binance", "okx"])
@pytest.mark.parametrize("bad", ["wrong_venue", "wrong_symbol", "wrong_market"])
def test_mixed_channels_are_rejected(tmp_path, venue, bad):
    name = "SPY" if venue == "ibkr" else "BTCUSDT"
    client = _client(venue, {name: Position("WRONG" if bad == "wrong_symbol" else name, 2, 1, 2)})
    if bad == "wrong_venue":
        client.venue_id = "other"
    if bad == "wrong_market":
        client.market_track = "crypto_perp"
    with pytest.raises(ValueError):
        _build(tmp_path, venue, client)


@pytest.mark.parametrize("bad", [None, 0, -10, True, float("inf"), float("nan")])
def test_equity_missing_cost_is_not_zero_profit(tmp_path, bad):
    reports = [
        radar.build_risk_radar_report(account_fetcher=lambda: _schwab(averagePrice=bad), include_8k=False,
                                      chain_fetcher=lambda _: None, now=NOW, save_path=None),
        _build(tmp_path, "ibkr", _client("ibkr", {"SPY": Position("SPY", 2, bad, 500)})),
    ]
    for report in reports:
        pos, acc = report["positions"][0], report["account"]
        assert pos["avg_price"] is pos["cost_basis_usd"] is pos["open_pnl_usd"] is pos["open_pnl_pct"] is None
        assert acc["total_cost_basis_usd"] is acc["total_open_pnl_usd"] is acc["total_open_pnl_pct"] is None
        assert acc["liquidation_value_usd"] == 600 and pos["market_value_usd"] == 500
        assert any(a["code"] == "SINGLE_STOCK_EXTREME" for a in report["alerts"])
        assert "总浮动盈亏：未知" in radar.format_risk_radar_summary(report)


def test_broker_pnl_is_independent_of_missing_cost():
    acc, positions = radar.sanitize_account_payload(_schwab(longOpenProfitLoss=-12))
    assert positions[0]["open_pnl_usd"] == acc["total_open_pnl_usd"] == -12
    assert positions[0]["open_pnl_pct"] is acc["total_open_pnl_pct"] is None


def test_equity_missing_value_keeps_position_and_skips_scenario(tmp_path):
    reports = [
        radar.build_risk_radar_report(account_fetcher=lambda: _schwab(averagePrice=35, marketValue=None),
                                      chain_fetcher=lambda _: None, include_8k=False, now=NOW, save_path=None),
        _build(tmp_path, "ibkr", _client("ibkr", {"SPY": Position("SPY", 2, 35, 0)})),
    ]
    for report in reports:
        pos, acc = report["positions"][0], report["account"]
        assert pos["cost_basis_usd"] == 70
        assert pos["market_value_usd"] is pos["weight_pct"] is pos["open_pnl_usd"] is None
        assert acc["total_market_value_usd"] is acc["total_open_pnl_usd"] is acc["effective_holdings_n"] is None
        assert report["deconcentration_scenarios"] == []
        assert "未知" in radar.format_risk_radar_summary(report)


@pytest.mark.parametrize("bad", ["missing", "symbol", "future", "old", "naive", "crossed", "invalid"])
def test_spot_no_verified_quote_keeps_quantity_without_false_value(tmp_path, bad):
    symbol = "BTCUSDT"
    ts = {"future": NOW + timedelta(microseconds=1), "old": NOW - timedelta(seconds=Settings.max_quote_age_s+1),
          "naive": NOW.replace(tzinfo=None)}.get(bad, NOW)
    q = Quote("ETHUSDT" if bad == "symbol" else symbol, 901 if bad == "crossed" else 899,
              900, float("nan") if bad == "invalid" else 900, ts)
    positions = {symbol: Position(symbol, 2, 17, 34), "SOLUSDT": Position("SOLUSDT", 1, 0, 0)}
    quotes = {"SOLUSDT": Quote("SOLUSDT", 99, 101, 100, NOW)}
    if bad != "missing":
        quotes[symbol] = q
    report = _build(tmp_path, "binance", _client("binance", positions, quotes))
    pos = {p["symbol"]: p for p in report["positions"]}
    assert pos[symbol]["quantity"] == 2 and pos[symbol]["last_price"] is pos[symbol]["market_value_usd"] is None
    assert pos["SOLUSDT"]["market_value_usd"] == 100 and pos["SOLUSDT"]["weight_pct"] is None
    acc = report["account"]
    assert acc["total_market_value_usd"] is acc["liquidation_value_usd"] is acc["top1_weight_pct"] is None
    assert "总权益：未知" in radar.format_risk_radar_summary(report)
    assert not report["deconcentration_scenarios"]


@pytest.mark.parametrize("venue", ["binance", "okx", "bybit", "bitget", "kucoin", "gateio"])
def test_verified_spot_full_value_without_cost(tmp_path, venue):
    symbol = "BTCUSDT"
    client = _client(venue, {symbol: Position(symbol, 2, 17, 34)},
                     {symbol: Quote(symbol, 99, 101, 100, NOW)})
    report = _build(tmp_path, venue, client)
    assert report["account"]["liquidation_value_usd"] == 300
    assert report["positions"][0]["avg_price"] is None


def test_ibkr_missing_market_value_is_not_a_cost_mark(tmp_path, monkeypatch):
    client = IBKRClient(account_id="demo", transport=lambda *a: pytest.fail("禁止使用网络"))
    monkeypatch.setattr(client, "_ensure_authenticated", lambda: None)
    summary = {"availablefunds": {"amount": 900}, "totalcashvalue": {"amount": 100}}
    pos = [{"ticker": "SPY", "avgCost": 35, "position": 2, "conid": 123}]

    def response(_, path, **kwargs):
        if path == "/trsrv/stocks":
            return {"SPY": [{"contracts": [{"conid": 123, "isUS": True}]}]}
        return summary if path.endswith("summary") else pos

    monkeypatch.setattr(client, "_request", response)
    assert client.account_snapshot()[1] == 900
    report = _build(tmp_path, "ibkr", client)
    assert report["account"]["cash_balance_usd"] == 100
    assert report["positions"][0]["market_value_usd"] is report["account"]["liquidation_value_usd"] is None
    pos[0]["mktValue"] = 500
    assert _build(tmp_path, "ibkr", client)["account"]["liquidation_value_usd"] == 600


def test_radar_page_keeps_unknown_values_separate_from_zero():
    script = r"""
const fs=require("node:fs"), vm=require("node:vm"), assert=require("node:assert/strict");
const js=fs.readFileSync("quant_system/dashboard/app_core.js","utf8");
const slice=(a,b)=>js.slice(js.indexOf("function "+a),js.indexOf("function "+b));
const box={}, ctx={document:{getElementById:k=>k==="radarBox"?box:k==="radarTime"?{}:null},
  loc:s=>s, symHtml:s=>s, symText:s=>s, localizeBackendText:s=>s, RING_PALETTE:["blue"],
  pqSetHtml:(el,text)=>{el.innerHTML=text;}};
vm.runInNewContext(slice("escapeHtml","lightBadge")+slice("buildRingChart","scoreBarHtml"),ctx);
const pos={symbol:'SPY',quantity:2,open_pnl_usd:null,cost_basis_usd:null,weight_pct:null,open_pnl_pct:null};
const acc={total_open_pnl_usd:null,total_open_pnl_pct:null,total_cost_basis_usd:null,effective_holdings_n:null};
const rep={account:acc,positions:[pos],venue:'schwab',market_track:'us_equity'};
const sys={venue:'schwab',market_track:'us_equity'};
ctx.renderRiskRadar(rep,sys);
assert(!box.innerHTML.includes('$0.00') && !box.innerHTML.includes('0.0%'));
assert(!box.innerHTML.includes('stroke-dasharray') && !box.innerHTML.includes('NaN'));
Object.assign(acc,{total_open_pnl_usd:0,total_open_pnl_pct:0,total_cost_basis_usd:10});
Object.assign(pos,{open_pnl_usd:0,open_pnl_pct:0,cost_basis_usd:10,weight_pct:50});
ctx.renderRiskRadar(rep,sys);
assert(box.innerHTML.includes('$0.00') && box.innerHTML.includes('0.0%'));
delete rep.venue;
ctx.renderRiskRadar(rep,sys);
assert(!box.innerHTML.includes('SPY'));
Object.assign(rep,{venue:'schwab',market_track:'crypto_spot'});
ctx.renderRiskRadar(rep,sys);
assert(!box.innerHTML.includes('SPY'));
Object.assign(rep,{venue:'binance',account:{},market_track:'crypto_spot',
  futures_account:{status:'unconfigured',margin_balance_usd:8765,unrealized_pnl_usd:8765},
  positions:[{symbol:'BTCUSDT',avg_price:7654,last_price:null,quantity:0.00000001}]});
Object.assign(sys,{venue:'binance',market_track:'crypto_spot'});
ctx.renderRiskRadar(rep,sys);
assert(box.innerHTML.includes('BTCUSDT') && !box.innerHTML.includes('7654'));
assert(!box.innerHTML.includes('8,765.00') && !box.innerHTML.includes('stroke-dasharray'));
assert(!box.innerHTML.includes('>0.000000<'));
assert(box.innerHTML.includes('现货参考价'));
"""
    result = subprocess.run(["node", "-"], input=script, text=True, encoding="utf-8", capture_output=True, timeout=15)
    assert result.returncode == 0, result.stderr[:320]


@pytest.mark.parametrize("venue", ["schwab", "ibkr"])
def test_independent_radar_without_trading_ledger(tmp_path, monkeypatch, venue):
    from quant_system.dashboard.routes_trading_settings import handle_trading_get
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    keys = ("status_path", "paper_ledger_path", "live_ledger_path", "validation_path", "kill_switch_path",
            "logs_dir", "h19_watchlist_path", "options_snapshots_dir", "evolution_report_path", "alpha_state_path",
            "genome_path", "runtime_config_path", "secrets_path")
    srv = SimpleNamespace(**{k: tmp_path / k for k in keys}, security_vault=None, risk_radar_path=None,
                          enable_background_feeds=False)
    save_runtime_config(UserRuntimeConfig(venue="binance"), srv.runtime_config_path)
    for path in (srv.status_path, srv.paper_ledger_path, srv.live_ledger_path):
        path.write_text(json.dumps({"venue": "binance", "equity": 1234}), encoding="utf-8")
    monkeypatch.setattr(radar, "RISK_RADAR_PATH", tmp_path / "risk_radar.json")
    path = radar.radar_path_for_venue(venue)
    snapshot = {"venue": venue, "market_track": "us_equity", "read_only": True,
                "generated_utc": "2026-01-01T12:00:00+00:00", "account": {"liquidation_value_usd": 7},
                "positions": [{"symbol": "SPY", "quantity": 1}]}
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code, **kw: replies.append((data, code)))

    def read(doc):
        path.write_text(json.dumps(doc), encoding="utf-8")
        assert handle_trading_get(handler, srv, "/api/status", {"venue": [venue], "fresh": ["1"]})
        payload, code = replies.pop()
        assert code == 200 and payload["account_source"] == "unavailable"
        assert payload["system"]["venue"] == venue
        assert payload["paper_ledger"] is payload["live_ledger"] is payload["status"] is None
        assert not payload["events"] and not payload["curves"]
        return payload.get("risk_radar")

    assert read(snapshot) == snapshot
    for isolated in (srv.status_path, srv.paper_ledger_path, srv.live_ledger_path):
        isolated.write_text("{}", encoding="utf-8")
    assert read(snapshot) == snapshot
    assert read({k: v for k, v in snapshot.items() if k != "generated_utc"}) is None
    for bad in ({"venue": "binance"}, {"read_only": "true"}, {"market_track": "crypto_spot"},
                {"account": {"mode": "paper"}}, {"positions": [{"broker": "binance"}]},
                {"positions": [{"product_type": "perpetual"}]}, {"generated_utc": "2999-01-01T00:00:00Z"}):
        assert read({**snapshot, **bad}) is None
    assert read({**snapshot, "positions": []})["positions"] == []


@pytest.mark.parametrize("path_override", [False, True])
@pytest.mark.parametrize("venue, track, accepted", [
    ("schwab", "us_equity", True), ("schwab", "crypto_spot", False),
    ("schwab", None, False), (None, "us_equity", False), ("ibkr", "us_equity", False),
])
def test_status_rechecks_radar_owner_and_track(tmp_path, monkeypatch, path_override, venue, track, accepted):
    from quant_system.dashboard.status_builder import build_status_payload
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    config_path = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), config_path)
    snapshot = {"read_only": True, "account": {"liquidation_value_usd": 7}}
    if venue:
        snapshot["venue"] = venue
    if track:
        snapshot["market_track"] = track
    path = tmp_path / "radar.json"
    path.write_text(json.dumps(snapshot), encoding="utf-8")
    monkeypatch.setattr(radar, "RISK_RADAR_PATH", path)
    payload = build_status_payload(
        status_path=tmp_path / "status.json", paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json", runtime_config_path=config_path,
        logs_dir=tmp_path / "logs", risk_radar_path=path if path_override else None,
    )
    assert payload["risk_radar"] == (snapshot if accepted else None)


@pytest.mark.parametrize("kind", ["wrong", "missing", "duplicate", "qty", "unsupported", "foreign"])
def test_ibkr_incomplete_positions_cannot_become_a_complete_stock_report(tmp_path, monkeypatch, kind):
    from quant_system.broker.base import BrokerError

    client = IBKRClient(account_id="demo", transport=lambda *a: pytest.fail("禁止使用网络"))
    monkeypatch.setattr(client, "_ensure_authenticated", lambda: None)
    row = {"ticker": "SPY", "position": 2, "avgCost": 35, "mktValue": 500, "conid": 1}
    if kind == "wrong":
        row["acctId"] = "other"
    if kind == "missing":
        row.pop("ticker")
    if kind == "qty":
        row["position"] = None
    if kind == "unsupported":
        row["assetClass"] = "OPT"
    if kind == "foreign":
        row["currency"] = "EUR"
    rows = [row, dict(row)] if kind == "duplicate" else [row]
    monkeypatch.setattr(client, "_request", lambda _, path: {"totalcashvalue": 100} if path.endswith("summary") else rows)
    if kind == "foreign":
        report = _build(tmp_path, "ibkr", client)
        assert report["account"]["liquidation_value_usd"] is None
    else:
        with pytest.raises(BrokerError):
            _build(tmp_path, "ibkr", client)
    assert not client._conid_cache


@pytest.mark.parametrize("bad", ["venue", "product", "source"])
def test_spot_quote_conflicts_do_not_infer_price(tmp_path, bad):
    symbol = "BTCUSDT"
    q = SimpleNamespace(symbol=symbol, timestamp=NOW, last=100, bid=99, ask=101)
    if bad == "product":
        q.product_type = "perpetual"
    else:
        setattr(q, bad, "okx")
    client = _client("binance", {symbol: Position(symbol, 2, 17)}, {symbol: q})
    assert _build(tmp_path, "binance", client)["account"]["liquidation_value_usd"] is None


@pytest.mark.parametrize("bad", ["wrong", "unconfigured", "unknown"])
def test_perp_summary_does_not_substitute_zeros_for_absent_evidence(tmp_path, monkeypatch, bad):
    from quant_system.venues import factory
    from quant_system.venues.perps import registry
    from quant_system.venues.perps.base import unconfigured_account_summary

    client = _client("binance", {})
    monkeypatch.setattr(factory, "create_venue_client", lambda *a, **kw: client)
    summary = {"status": "ready", "positions": [{"symbol": "BTCUSDT"}]}
    if bad == "unconfigured":
        summary = unconfigured_account_summary("未配置")
    profile = SimpleNamespace(venue_id="okx" if bad == "wrong" else "binance", display_name="示例")
    adapter = SimpleNamespace(profile=profile, account_summary=lambda: summary)
    monkeypatch.setattr(registry, "get_omni_adapter", lambda *a, **kw: adapter)
    report = _build(tmp_path, "binance", None)
    fut = report["futures_account"]
    if bad == "wrong":
        assert fut is None
    elif bad == "unconfigured":
        assert fut["status"] == "unconfigured" and fut.get("unrealized_pnl_usd") is None
    else:
        alerts = [a for a in report["alerts"] if a["code"] == "BINANCE_FUTURES_STATUS"]
        assert len(alerts) == 1 and "未知" in alerts[0]["detail"] and "$0.00" not in alerts[0]["title"]


@pytest.mark.parametrize("body, target", [
    ({}, "schwab"),
    ({"venue": "ibkr", "market_track": "us_equity", "product_type": "equity"}, "ibkr"),
    ({"venue": "binance", "market_track": "crypto_spot", "product_type": "spot"}, "binance"),
    ({"venue": ""}, None), ({"venue": None}, None), ({"venue": "invalid"}, None),
    ({"venue": "hyperliquid"}, None), ({"venue": "moomoo"}, None),
    ({"venue": "ibkr", "broker": "schwab"}, None), ({"broker": "ibkr"}, None),
    ({"venue": "binance", "market_track": "us_equity"}, None),
    ({"venue": "ibkr", "product_type": "spot"}, None),
    ({"product_type": "perpetual"}, None),
])
def test_refresh_radar_refuses_explicit_mismatch_before_read(tmp_path, monkeypatch, body, target):
    from quant_system.dashboard.routes_trading_settings import handle_trading_post
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    config_path = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), config_path)
    calls, replies = [], []

    def fetch(venue, **kwargs):
        calls.append(venue)
        return {"venue": venue, "market_track": "crypto_spot" if venue == "binance" else "us_equity"}

    srv = SimpleNamespace(runtime_config_path=config_path, risk_radar_path=tmp_path / "radar.json",
                          secrets_path=tmp_path / "empty.json", radar_refresher=lambda: fetch("schwab"))
    handler = SimpleNamespace(_send_json=lambda obj, code: replies.append((obj, code)))
    monkeypatch.setattr(radar, "build_risk_radar_report", fetch)
    assert handle_trading_post(handler, srv, "/api/refresh-radar", body)
    assert calls == ([target] if target else [])
    assert replies[0][1] == (200 if target else 400)
    assert replies[0][0]["ok"] is bool(target)


@pytest.mark.parametrize("reply", [
    {"venue": "ibkr", "market_track": "us_equity"}, {"venue": "schwab"},
    {"venue": "schwab", "market_track": "crypto_spot"}, None,
])
def test_refresh_radar_refuses_unverified_reply(tmp_path, reply):
    from quant_system.dashboard.routes_trading_settings import handle_trading_post
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    config_path = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), config_path)
    replies = []
    srv = SimpleNamespace(runtime_config_path=config_path, radar_refresher=lambda: reply)
    handler = SimpleNamespace(_send_json=lambda obj, code: replies.append((obj, code)))
    assert handle_trading_post(handler, srv, "/api/refresh-radar", {})
    assert replies[0][1] >= 400 and "risk_radar" not in replies[0][0]


@pytest.mark.parametrize("case", ["summary", "balance", "symbol", "quantity", "market_value", "empty", "type"])
def test_ibkr_position_cannot_merge_conflicting_evidence(tmp_path, monkeypatch, case):
    from quant_system.broker.base import BrokerError

    client = IBKRClient(account_id="demo", transport=lambda *a: pytest.fail("禁止联网"))
    monkeypatch.setattr(client, "_ensure_authenticated", lambda: None)
    summary = {"accountId": "demo", "totalcashvalue": {"acctId": "demo", "amount": 100, "currency": "USD"}}
    row = {"acctId": "demo", "ticker": "SPY", "assetClass": "STK", "symbol": "SPY",
           "position": 2, "quantity": "2", "avgCost": 35, "mktValue": 500, "marketValue": "500.0"}
    monkeypatch.setattr(client, "_request", lambda _, path: summary if path.endswith("summary") else [row])
    assert _build(tmp_path, "ibkr", client)["account"]["liquidation_value_usd"] == 600
    if case == "summary":
        summary["accountId"] = "other"
    elif case == "balance":
        summary["totalcashvalue"]["acctId"] = "other"
    else:
        row.update({
            "symbol": {"symbol": "QQQ"}, "quantity": {"quantity": 20}, "market_value": {"marketValue": 5000},
            "empty": {"position": 0, "quantity": 0}, "type": {"secType": "OPT"},
        }[case])
    with pytest.raises(BrokerError):
        _build(tmp_path, "ibkr", client)


@pytest.mark.parametrize("case", ["missing", "symbol", "quantity", "duplicate", "empty"])
def test_schwab_position_cannot_hide_or_duplicate_exposure(case):
    data = _schwab(instrument={"symbol": "spy", "assetType": "EQUITY"})
    rows = data["securitiesAccount"]["positions"]
    assert radar.sanitize_account_payload(data)[0]["total_market_value_usd"] == 500
    if case == "missing":
        rows[0].pop("longQuantity")
    elif case == "symbol":
        rows[0]["symbol"] = "QQQ"
    elif case == "duplicate":
        rows.append(dict(rows[0]))
    elif case == "quantity":
        rows[0]["quantity"] = 5
    else:
        rows[0]["longQuantity"] = 0
    with pytest.raises(ValueError):
        radar.sanitize_account_payload(data)


def test_full_ibkr_first_page_is_not_proof_of_complete_portfolio(tmp_path, monkeypatch):
    from quant_system.broker.base import BrokerError

    client = IBKRClient(account_id="demo", transport=lambda *a: pytest.fail("禁止使用网络"))
    monkeypatch.setattr(client, "_ensure_authenticated", lambda: None)
    rows = [{"ticker": f"STK{i}", "position": 1, "avgCost": 10, "mktValue": 11} for i in range(100)]
    monkeypatch.setattr(client, "_request", lambda _, path: {"totalcashvalue": 1} if path.endswith("summary") else rows)
    with pytest.raises(BrokerError):
        _build(tmp_path, "ibkr", client)
    rows.pop()
    assert _build(tmp_path, "ibkr", client)["account"]["liquidation_value_usd"] == 1090


def test_no_quote_smearing_when_source_time_is_on_the_exact_limit(tmp_path):
    symbol = "BTCUSDT"
    quotes = {symbol: Quote(symbol, 99, 100, 100, NOW - timedelta(seconds=Settings.max_quote_age_s))}
    client = _client("binance", {symbol: Position(symbol, 2, 17)}, quotes)
    assert _build(tmp_path, "binance", client)["account"]["liquidation_value_usd"] == 300
    quotes[symbol] = Quote(symbol, 99, 100, 100, quotes[symbol].timestamp - timedelta(microseconds=1))
    assert _build(tmp_path, "binance", client)["account"]["liquidation_value_usd"] is None


def test_missing_balance_and_unknown_orders_are_not_zero_cash(tmp_path, monkeypatch):
    client = IBKRClient(account_id="demo", transport=lambda *a: pytest.fail("禁止使用网络"))
    monkeypatch.setattr(client, "_ensure_authenticated", lambda: None)
    summary = {"availablefunds": 900, "totalcashvalue": {"amount": 100, "currency": "EUR"}}
    monkeypatch.setattr(client, "_request", lambda _, path: summary if path.endswith("summary") else [])
    report = _build(tmp_path, "ibkr", client)
    assert report["account"]["cash_balance_usd"] is report["account"]["liquidation_value_usd"] is None
    summary["totalcashvalue"] = 0
    assert _build(tmp_path, "ibkr", client)["account"]["liquidation_value_usd"] == 0
    spot = _client("bybit", {})
    spot.account_snapshot = lambda: ("demo", None, {})
    spot.open_orders = lambda: None
    report = _build(tmp_path, "bybit", spot)
    assert report["account"]["cash_balance_usd"] is report["account"]["open_orders_count"] is None
    assert not any(a["code"] == "CRYPTO_SPOT_EMPTY" for a in report["alerts"])


def test_partial_cost_does_not_obscure_a_known_price_and_pnl():
    raw = _schwab(averagePrice=250)
    raw["securitiesAccount"]["positions"].append({"symbol": "QQQ", "longQuantity": 1, "marketValue": 25})
    account, positions = radar.sanitize_account_payload(raw)
    assert account["total_market_value_usd"] == 525 and account["top1_weight_pct"] == 83.33
    assert account["total_cost_basis_usd"] is account["total_open_pnl_usd"] is None
    assert positions[0]["open_pnl_usd"] == positions[0]["open_pnl_pct"] == 0
    assert positions[1]["open_pnl_usd"] is positions[1]["open_pnl_pct"] is None


def test_dashboard_uses_a_market_track_consistent_with_venue(tmp_path):
    from quant_system.dashboard.routes_trading_settings import handle_trading_post
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    config_path = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), config_path)
    replies = []
    srv = SimpleNamespace(runtime_config_path=config_path, radar_refresher=lambda: {
        "venue": "binance", "market_track": "crypto_spot", "broker": "okx",
    })
    handler = SimpleNamespace(_send_json=lambda obj, code: replies.append((obj, code)))
    assert handle_trading_post(handler, srv, "/api/refresh-radar", {})
    assert replies[0][1] >= 400 and "risk_radar" not in replies[0][0]


def test_account_only_skips_chains_and_full_report(tmp_path, monkeypatch):
    from quant_system.dashboard.routes_trading_settings import handle_trading_post
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    config = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), config)
    replies = []
    srv = SimpleNamespace(runtime_config_path=config, risk_radar_path=None, secrets_path=None, radar_refresher=None)
    handler = SimpleNamespace(_send_json=lambda obj, code: replies.append((obj, code)))
    monkeypatch.setattr(radar, "_fetch_schwab_account_live", _schwab)
    monkeypatch.setattr(radar, "_fetch_schwab_chain_live", lambda *a, **kw: pytest.fail("快照不应请求期权链"))
    monkeypatch.setattr(radar, "radar_path_for_venue", lambda *a: tmp_path / "full.json")
    assert handle_trading_post(handler, srv, "/api/refresh-radar",
                               {"venue": "schwab", "account_only": True, "include_8k": False})
    response, status = replies[0]
    assert status == 200 and response["risk_radar"]["account"]["liquidation_value_usd"] == 600
    assert response["risk_radar"]["read_only"] and not (tmp_path / "full.json").exists()
