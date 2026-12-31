"""以受控时钟、临时账本和内存回执验证手动交易的报价归属。"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from quant_system.config import Settings
from quant_system.dashboard import routes_trading_terminal as routes
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from quant_system.trading_terminal import service


NOW = datetime(2024, 5, 9, 15, tzinfo=timezone.utc)
STAMP = int(NOW.timestamp() * 1000)


@pytest.fixture
def terminal(tmp_path, monkeypatch):
    monkeypatch.setattr(service, "_utc_now", lambda: NOW)
    monkeypatch.setattr(service, "fetch_market_klines", lambda **kw: {"ok": False, "candles": []})
    save_runtime_config(UserRuntimeConfig(venue="schwab"), tmp_path / "settings.json")
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    svc = service.TradingTerminalService(
        runtime_dir=tmp_path / "terminal", runtime_config_path=tmp_path / "settings.json",
        kill_switch_path=tmp_path / "stop", live_ledger_path=tmp_path / "demo.json",
        security_vault=SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}),
        http_get=lambda *_: b"{}",
    )
    monkeypatch.setattr(service, "verified_paper_report",
                        lambda *a, **kw: {"paper_id": svc._tradfi_paper.paper_scope()["paper_id"]})
    handler = SimpleNamespace(headers={"Cookie": "pq_admin_session=example"})
    svc.set_manual_live(market="tradfi", enabled=True, session_key=routes._session_key(handler),
                        session_check=lambda: True, live_confirmed=True, confirm_venue="schwab")
    return svc


def _submit(svc, *, explicit, side="BUY", order_type="MARKET"):
    results = []
    body = dict(market="tradfi", symbol="SPY", side=side, mode="live", order_type=order_type,
                amount=1, live_confirmed=True, confirm_symbol="SPY")
    if order_type == "LIMIT":
        body["limit_price"] = 50.5
    if explicit:
        body.update(venue="schwab", product_type="equity")
    routes.handle_trading_terminal_post(
        SimpleNamespace(headers={"Cookie": "pq_admin_session=example"}, _send_json=lambda data, code: results.append(code)),
        SimpleNamespace(_trading_terminal_service=svc), "/api/terminal/order", body, session_check=lambda: True,
    )
    return results[0]


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("side,order_type", [("BUY", "MARKET"), ("BUY", "LIMIT"), ("SELL", "MARKET"), ("SELL", "LIMIT")])
@pytest.mark.parametrize("case", [
    "valid", "boundary", "stale", "delayed", "missing", "wrong_top", "wrong_quote", "wrong_extended",
    "future", "adapted", "expired_during_check", "legacy",
])
def test_manual_live_rechecks_exact_fresh_quote(terminal, monkeypatch, explicit, case, side, order_type):
    row = dict(symbol="SPY", bidPrice=49, askPrice=51, lastPrice=50, quoteTime=STAMP)
    raw = dict(symbol="SPY", realtime=True, quote=row)
    if case in {"boundary", "stale"}:
        row["quoteTime"] -= 1000 * Settings.max_quote_age_s + int(case == "stale")
    elif case == "future":
        row["quoteTime"] += 1
    elif case == "delayed":
        raw["realtime"] = False
    elif case == "missing":
        raw.pop("realtime")
    elif case == "wrong_top":
        raw["symbol"] = "QQQ"
    elif case == "wrong_quote":
        row["symbol"] = "QQQ"
    elif case == "wrong_extended":
        raw["extended"] = dict(row, symbol="QQQ", bidPrice=19, askPrice=21)
        row["quoteTime"] -= 1000
    elif case == "adapted":
        raw["adapted"] = True
    elif case == "legacy":
        monkeypatch.setattr(terminal, "get_book_and_trades", lambda *a, **kw: dict(
            symbol="SPY", feed_source="schwab", bid=49, ask=51, quote_time_ms=STAMP))
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    posted = []

    def dispatch(**kwargs):
        if case == "expired_during_check":
            monkeypatch.setattr(service, "_utc_now", lambda: NOW + timedelta(seconds=Settings.max_quote_age_s + 1))
        if not kwargs["pre_submit_check"]():
            raise RuntimeError("模拟等待期间报价已过期")
        posted.append(kwargs["limit_price"])
        return {"order_id": "simulated"}

    monkeypatch.setattr(terminal, "_dispatch_live_order", dispatch)
    status = _submit(terminal, explicit=explicit, side=side, order_type=order_type)
    allowed = case in {"valid", "boundary"}
    price = 50.5 if order_type == "LIMIT" else 51 if side == "BUY" else 49
    assert posted == ([price] if allowed else [])
    assert (status == 200) == allowed


@pytest.mark.parametrize("extended", [False, True])
@pytest.mark.parametrize("case", [
    "valid", "aliases", "seconds", "adapted", "bool_bid", "bool_ask", "bad_bid", "bad_ask",
    "two_clocks", "fractional_ms", "fractional_text",
])
def test_schwab_fields_agree_before_submission(terminal, monkeypatch, extended, case):
    selected = dict(symbol="SPY", bidPrice=49, askPrice=51, lastPrice=50, quoteTime=STAMP)
    raw = dict(symbol="SPY", realtime=True, quote=selected)
    if extended:
        raw.update(quote=dict(selected, bidPrice=46, quoteTime=STAMP-1000), extended=selected)
    if case == "seconds":
        del selected["quoteTime"]
        selected["quoteTimeInLong"] = STAMP // 1000
    selected.update({
        "aliases": dict(bid="49.00", ask=51, quoteTimeInLong=STAMP // 1000),
        "adapted": dict(adapted=True), "bool_bid": dict(bidPrice=True),
        "bool_ask": dict(askPrice=False, ask=51), "bad_bid": dict(bid=1), "bad_ask": dict(ask=52),
        "two_clocks": dict(quoteTimeInLong=STAMP+60000), "fractional_ms": dict(quoteTime=STAMP+.5),
        "fractional_text": dict(quoteTime=f"{STAMP}.000001"),
    }.get(case, {}))
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    posted = []

    def dispatch(**kwargs):
        assert kwargs["pre_submit_check"]()
        posted.append(kwargs["limit_price"])
        return {"order_id": "simulated"}

    monkeypatch.setattr(terminal, "_dispatch_live_order", dispatch)
    status = _submit(terminal, explicit=extended, side="SELL")
    allowed = case in {"valid", "aliases", "seconds"}
    assert (status == 200) == allowed
    assert posted == ([49] if allowed else [])


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("case", ["halted", "closed", "top", "extended", "weekend", "maintenance", "transition"])
def test_non_trading_quotes_cannot_dispatch(terminal, monkeypatch, explicit, case):
    clock = {
        "weekend": NOW + timedelta(days=2),
        "maintenance": datetime(2024, 5, 10, 0, 0, tzinfo=timezone.utc),
        "transition": datetime(2024, 5, 9, 23, 59, 59, tzinfo=timezone.utc),
    }.get(case, NOW)
    monkeypatch.setattr(service, "_utc_now", lambda: clock)
    quote = dict(symbol="SPY", bidPrice=49, askPrice=51, lastPrice=50,
                 quoteTime=int(clock.timestamp()*1000), securityStatus="Normal")
    raw = dict(symbol="SPY", realtime=True, quote=quote)
    if case in {"halted", "closed"}:
        quote["securityStatus"] = case.title()
    elif case == "top":
        raw["securityStatus"] = "Halted"
    elif case == "extended":
        raw["extended"] = dict(quote, securityStatus="Closed")
        quote["quoteTime"] -= 1000
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    posted = []

    def dispatch(**kwargs):
        if case == "transition":
            monkeypatch.setattr(service, "_utc_now", lambda: clock + timedelta(seconds=1))
        if not kwargs["pre_submit_check"]():
            raise RuntimeError("已进入非交易时段")
        posted.append(kwargs["limit_price"])
        return {"order_id": "simulated"}

    monkeypatch.setattr(terminal, "_dispatch_live_order", dispatch)
    assert _submit(terminal, explicit=explicit) != 200
    assert not posted


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("case", ["valid", "symbol", "product", "future", "stale", "inverted"])
def test_spot_simulation_rejects_contradictory_depth(terminal, monkeypatch, explicit, case):
    stamp = int(service.time.time() * 1000)
    row = dict(symbol="BTCUSDT", E=stamp, bids=[[99, 1]], asks=[[100, 1]])
    if case == "symbol":
        row["symbol"] = "ETHUSDT"
    elif case == "product":
        row["productType"] = "USDT-FUTURES"
    elif case == "future":
        row["E"] += 86400000
    elif case == "stale":
        row["E"] -= 86400000
    elif case == "inverted":
        row["bids"] = [[101, 1]]
    monkeypatch.setattr(service, "_utc_now", lambda: datetime.now(timezone.utc))
    terminal._http_get = lambda url, _: json.dumps(row if "depth" in url else []).encode()
    ledger = terminal._crypto_paper
    ledger.submit_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT", quantity=1, limit_price=102,
                        quote=service.Quote("BTCUSDT", 103, 104, 104, service._utc_now()))
    route = dict(venue=["binance"], product_type=["spot"]) if explicit else {}
    monkeypatch.setattr(terminal, "check_live_safety", lambda **kw: {"can_trade_live": False})
    replies = []
    routes.handle_trading_terminal_get(
        SimpleNamespace(_send_json=lambda data, code: replies.append(code)),
        SimpleNamespace(_trading_terminal_service=terminal), "/api/terminal/book-trades",
        {"market": ["crypto"], "symbol": ["BTCUSDT"], "mode": ["paper"], **route},
    )
    assert replies == [200]
    assert ledger.snapshot("BTCUSDT", 100)["position_qty"] == int(case == "valid")


@pytest.mark.parametrize("existing", [None, "truncated", "{}"])
def test_unrelated_read_cannot_create_or_reset_ledger(tmp_path, existing):
    path = tmp_path / "trading_terminal" / "crypto_paper_ledger.json"
    if existing:
        path.parent.mkdir()
        path.write_text(existing, encoding="utf-8")
    replies = []
    server = SimpleNamespace(paper_ledger_path=tmp_path / "paper" / "ledger.json")
    routes.handle_trading_terminal_get(
        SimpleNamespace(_send_json=lambda data, code: replies.append((code, data))), server,
        "/api/terminal/book-trades", {"market": ["crypto"], "symbol": ["BTCUSDT"],
                                     "venue": ["gateio"], "product_type": ["perpetual"]},
    )
    assert replies[0][0] == 200 and replies[0][1]["account"] is None
    assert not (path.parent / "tradfi_paper_ledger.json").exists()
    if existing:
        with pytest.raises(service.BrokerError):
            server._trading_terminal_service._crypto_paper.snapshot("BTCUSDT", 100)
        assert path.read_text(encoding="utf-8") == existing
    else:
        assert not path.exists()


@pytest.mark.parametrize("endpoint", ["book-trades", "snapshot"])
@pytest.mark.parametrize("mode", [None, "live", "paper"])
def test_only_explicit_simulated_refresh_advances_paper(terminal, monkeypatch, endpoint, mode):
    calls = []
    monkeypatch.setattr(terminal._crypto_paper, "sync_quote", lambda *a: calls.append(True))
    monkeypatch.setattr(terminal, "check_live_safety", lambda **kw: {"can_trade_live": False})
    terminal._http_get = lambda url, _: json.dumps({"bids": [[99, 1]], "asks": [[100, 1]]}
                                                  if "depth" in url else []).encode()
    replies = []
    route = {"market": ["crypto"], "venue": ["binance"], "product_type": ["spot"], "symbol": ["BTCUSDT"]}
    if mode:
        route["mode"] = [mode]
    routes.handle_trading_terminal_get(
        SimpleNamespace(_send_json=lambda data, code: replies.append((code, data))),
        SimpleNamespace(_trading_terminal_service=terminal), "/api/terminal/" + endpoint, route,
    )
    assert replies[0][0] == 200 and replies[0][1]["book"]["healthy"]
    assert len(calls) == int(mode == "paper")


@pytest.mark.parametrize("returned", ["NVDA", "QQQ"])
def test_equity_history_rejects_bar_from_different_symbol(terminal, monkeypatch, returned):
    from quant_system.dashboard import kline_service

    bar = SimpleNamespace(symbol=returned, timestamp=NOW, open=100, high=101, low=99, close=100, volume=1)
    monkeypatch.setattr(service, "fetch_market_klines", kline_service.fetch_market_klines)
    monkeypatch.setattr(terminal, "_ibkr_quotes_client", lambda: SimpleNamespace(daily_bars=lambda *a, **kw: [bar]))
    data = terminal.get_klines(market="tradfi", symbol="NVDA", venue="ibkr", product_type="equity", interval="1d")
    assert data["ok"] == (returned == "NVDA")
    assert data["count"] == int(returned == "NVDA")


def test_default_equity_chart_never_requests_account_overlays(terminal, monkeypatch):
    requested = []

    def get(**kw):
        requested.append(kw.get("include_overlays", True))
        return {"ok": True, "source": "yahoo_chart_fallback", "candles": [{"t": 100, "c": 50}]}

    monkeypatch.setattr(service, "fetch_market_klines", get)
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: None)
    terminal.get_snapshot(market="tradfi", symbol="SPY", mode="live")
    terminal.get_tail_candles("tradfi", "SPY")
    assert requested and not any(requested)


@pytest.mark.parametrize("symbol,fallback", [("QQQ", False), ("QQQ", True), ("SPY", True), ("SPY", False)])
def test_auto_chart_keeps_symbol_and_fallback_policy_across_caches(terminal, monkeypatch, symbol, fallback):
    from quant_system import secrets_store
    from quant_system.broker import schwab_client
    from quant_system.dashboard import kline_service as charts
    from quant_system.runtime_config import UserRuntimeConfig

    monkeypatch.setattr("quant_system.net.market_proxy.read_pin", lambda: "http://127.0.0.1:18765")
    cfg = UserRuntimeConfig(venue="schwab", tradfi_kline_source="auto", kline_fallback_enabled=fallback)
    monkeypatch.setattr(charts, "load_runtime_config", lambda *_: cfg)
    monkeypatch.setattr(secrets_store, "get_secret", lambda *a, **kw: "")
    monkeypatch.setattr(charts, "_KLINE_CACHE", charts.OrderedDict())
    monkeypatch.setattr(charts, "_build_tradfi_overlays", lambda *a, **kw: {})
    monkeypatch.setattr(charts, "_fetch_yahoo_chart_candles", lambda *a, **kw: [
        {"t": STAMP//1000-3600, "o": 98., "h": 99., "l": 97., "c": 98., "v": 10},
    ])
    bar = SimpleNamespace(symbol=symbol, timestamp=NOW, open=100, high=101, low=99, close=100, volume=1)
    monkeypatch.setattr(schwab_client, "SchwabClient", lambda: SimpleNamespace(intraday_bars=lambda *a, **kw: [bar]))
    monkeypatch.setattr(service, "fetch_market_klines", charts.fetch_market_klines)
    args = dict(market="tradfi", symbol="SPY", interval="5m", limit=120)
    initial = charts.fetch_market_klines(**args, include_overlays=True)
    repeat = terminal.get_klines(**args)
    expected = ([98] if fallback else []) + ([100] if symbol == "SPY" else [])
    for result in (initial, repeat):
        assert [c["c"] for c in result["candles"]] == expected
        if len(expected) == 2:
            assert result["source"] == "mixed_schwab_yahoo"
    cfg.kline_fallback_enabled = False
    refreshed = terminal.get_klines(**args)
    assert [c["c"] for c in refreshed["candles"]] == ([100] if symbol == "SPY" else [])


@pytest.mark.parametrize("anonymous", ["status", "paper", "live", None])
def test_shared_equity_folder_requires_owner_on_each_account(tmp_path, monkeypatch, anonymous):
    from quant_system.dashboard import status_builder as sb

    monkeypatch.setattr(sb, "_system_info", lambda **kw: {})
    config = tmp_path / "settings.json"
    config.write_text(json.dumps({"venue": "ibkr"}), encoding="utf-8")
    for owner in ("status", "paper", "live"):
        data = {"cash": 42} if owner == anonymous else {"cash": 42, "venue": "ibkr"}
        (tmp_path / f"{owner}.json").write_text(json.dumps(data), encoding="utf-8")
    result = sb.build_status_payload(
        status_path=tmp_path / "status.json", paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json", logs_dir=tmp_path / "logs", runtime_config_path=config,
    )
    if anonymous:
        assert not result["status" if anonymous == "status" else anonymous + "_ledger"]
    else:
        assert result["live_ledger"]["cash"] == result["paper_ledger"]["cash"] == result["status"]["cash"] == 42


@pytest.mark.parametrize("offset", [0, -86400000, 86400000])
def test_read_only_status_does_not_touch_existing_feed(tmp_path, monkeypatch, offset):
    from quant_system.dashboard import status_builder as sb
    from quant_system.prism_core.realtime import mtm_service as mtm

    feed = mtm.TradFiRealtimeFeed("schwab", symbols=["SPY"])
    feed._last_access_ts = 10
    feed._source, feed._connected = "schwab_live", True
    feed._ticks["SPY"] = {"source": "schwab_live", "symbol": "SPY", "price": 101,
                          "updated_ms": int(service.time.time() * 1000) + offset}
    old = list(feed._symbols)
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"positions": {"SPY": {"quantity": 1, "avg_price": 100}}}), encoding="utf-8")
    monkeypatch.setattr(mtm, "_TRADFI_FEEDS", {"schwab": feed})
    monkeypatch.setattr(sb, "_system_info", lambda **kw: {})
    result = sb.build_status_payload(status_path=status, paper_ledger_path=tmp_path / "paper.json",
                                     live_ledger_path=tmp_path / "live.json", logs_dir=tmp_path / "logs",
                                     runtime_config_path=tmp_path / "settings.json", auto_start_feeds=False)
    assert feed._last_access_ts == 10 and feed._symbols == old
    assert result["tradfi_realtime"]["status"]["connected"] == (offset == 0)


@pytest.mark.parametrize("market,symbol", [("tradfi", "SPY"), ("crypto", "BTCUSDT")])
def test_offline_reference_does_not_settle_an_immediate_order(terminal, monkeypatch, market, symbol):
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: None)
    status, payload = terminal.submit_order(market=market, symbol=symbol, side="BUY", order_type="MARKET",
                                            amount=1, mode="paper")
    assert status == 409 and payload["code"] == "QUOTE_SOURCE_UNTRUSTED"
