"""不同渠道、产品和账户之间的离线行情隔离。"""

import json
import sys
import threading
import urllib.error
import urllib.request
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from quant_system.dashboard import routes_institutional as options
from quant_system.dashboard import routes_trading_terminal as routes
from quant_system.dashboard.server import create_server
from quant_system.prism_core.realtime import mtm_service
from quant_system.trading_terminal import service


def read(svc, endpoint, **params):
    response = []
    handler = SimpleNamespace(_send_json=lambda payload, code: response.append((code, payload)))
    router = options.handle_institutional_get if endpoint == "options/chain" else routes.handle_trading_terminal_get
    server = SimpleNamespace(_trading_terminal_service=svc)
    assert router(handler, server, "/api/" + endpoint, {k: [v] for k, v in params.items()})
    return response[0]


@pytest.fixture
def terminal(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "moomoo", None)
    monkeypatch.setitem(sys.modules, "futu", None)
    svc = service.TradingTerminalService(runtime_dir=tmp_path, http_get=lambda *_: b'{}')
    monkeypatch.setattr(svc, "check_live_safety", lambda **_: {"allowed": False})
    monkeypatch.setattr(svc, "_fetch_schwab_raw_quote", lambda _: None)
    monkeypatch.setattr(service, "fetch_market_klines", lambda **_: {
        "ok": True, "candles": [{"t": 10, "c": 100}], "source": "binance_futures_live",
    })
    return svc


@pytest.mark.parametrize("endpoint", ["book-trades", "snapshot", "klines"])
def test_unavailable_venue_never_reuses_binance_or_its_account(terminal, endpoint):
    calls = []

    def only_binance(url, timeout):
        calls.append(urlparse(url).hostname)
        if "/api/v3/depth" in url:
            return json.dumps({"bids": [["1", "5"]], "asks": [["2", "6"]]}).encode()
        return b"{}"

    terminal._http_get = only_binance
    code, result = read(terminal, "terminal/" + endpoint, venue="okx", market="crypto",
                        product_type="perpetual", symbol="BTCUSDT", interval="1m")
    assert code == 200
    assert not any("binance" in host for host in calls)
    assert result["venue"] == "okx" and result["product_type"] == "perpetual"
    assert result.get("account") is None
    if endpoint != "klines":
        book = result["book"]
        assert not book["healthy"] and book["feed_source"] == "unavailable"
        assert not book["asks"] and not book["bids"] and not book["recent_trades"]
        assert not result.get("tail_candles")
    if endpoint != "book-trades":
        assert not result["klines"]["candles"]


def test_unavailable_option_channel_must_not_query_other_broker(terminal, monkeypatch):
    calls = []
    monkeypatch.setattr(options, "build_options_chain_payload", lambda *a, **kw: calls.append(1) or {})
    code, result = read(terminal, "options/chain", symbol="SPY", broker="ibkr")
    assert not calls
    assert code == 200 and not result["available"] and not result["chain"]
    assert result["venue"] == "ibkr" and result["source"] == "unavailable"


def test_us_quote_cannot_fall_back_to_other_channels(terminal, monkeypatch):
    attempts = []
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: attempts.append(1))
    code, result = read(terminal, "terminal/book-trades", broker="futu", market="tradfi",
                        product_type="equity", symbol="NVDA")
    assert not attempts
    assert code == 200 and result["venue"] == "moomoo"
    assert not result["book"]["healthy"] and not result["book"]["bids"]


def test_read_only_snapshot_never_reads_account_or_advances_orders(terminal, monkeypatch):
    advances = []
    def book(market, symbol, **params):
        advances.append(params.get("advance_paper"))
        return {"market": market, "symbol": symbol, "venue": "schwab", "product_type": "equity"}
    monkeypatch.setattr(terminal, "get_book_and_trades", book)
    monkeypatch.setattr(terminal, "get_klines", lambda **_: {})
    monkeypatch.setattr(terminal, "account_for_book", lambda *_args, **_kwargs: pytest.fail("只读快照读取了账户"))
    code, result = read(terminal, "terminal/snapshot", market="tradfi", venue="schwab",
                        product_type="equity", symbol="QQQ", mode="paper", quotes_only="1")
    assert code == 200 and "account" not in result and "live_safety" not in result
    assert advances == [False]


STAMP = 1704153600000


@pytest.mark.parametrize("strict", [True, False])
def test_schwab_extended_change_matches_displayed_trade(terminal, monkeypatch, strict):
    raw = {
        "realtime": False,
        "symbol": "QQQ",
        "quote": {"bidPrice": 679.72, "askPrice": 679.74, "quoteTime": STAMP - 3000,
                  "lastPrice": 679.73, "closePrice": 680.82, "netChange": -1.09, "netPercentChange": -0.16},
        "extended": {"bidPrice": 675.30, "askPrice": 675.33, "lastPrice": 675.37, "quoteTime": STAMP},
    }
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    book = terminal._fetch_tradfi_book_and_trades("QQQ", strict=strict)
    assert not book["quote_executable"]
    assert book["last_price"] == 675.37
    assert book["day_stats"]["prev_close"] == 680.82
    assert book["day_stats"]["net_change"] == pytest.approx(-5.45)
    assert round(book["day_stats"]["net_pct"], 2) == -0.80

    del raw["quote"]["closePrice"]
    raw["quote"]["mark"] = 679.74
    stats = terminal._fetch_tradfi_book_and_trades("QQQ", strict=strict)["day_stats"]
    assert not stats["prev_close"]
    assert "net_pct" not in stats
    assert "net_change" not in stats


@pytest.mark.parametrize("newer", ["regular", "extended"])
def test_schwab_display_tracks_trade_independently_of_bid_ask(terminal, monkeypatch, newer):
    regular = {"bidPrice": 679.72, "askPrice": 679.74, "lastPrice": 679.73, "closePrice": 680.82}
    extended = {"bidPrice": 675.30, "askPrice": 675.33, "lastPrice": 675.37}
    latest, other = (regular, extended) if newer == "regular" else (extended, regular)
    latest.update(quoteTime=STAMP - 2000, tradeTime=STAMP, lastSize=75)
    other.update(quoteTime=STAMP - 1000, tradeTime=STAMP - 3500, lastSize=12)
    raw = {"symbol": "QQQ", "quote": regular, "extended": extended}
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    status, body = read(terminal, "terminal/book-trades", market="tradfi", venue="schwab",
                        symbol="QQQ", quotes_only="1")
    assert status == 200
    book = body["book"]
    assert book["quote_time_ms"] == STAMP - 1000
    assert book["bid"] == other["bidPrice"]
    assert book["last_price"] == latest["lastPrice"]
    assert book["last_size"] == 75
    assert book["trade_time_ms"] == STAMP
    assert book["day_stats"]["net_change"] == pytest.approx(latest["lastPrice"] - 680.82)
    purchase = terminal.get_book_and_trades("tradfi", "QQQ", venue="schwab", product_type="equity")
    assert purchase["last_price"] == other["lastPrice"]
    assert purchase["last_size"] == 12
    assert purchase["trade_time_ms"] == STAMP - 3500


@pytest.mark.parametrize("endpoint", ["terminal/snapshot", "terminal/book-trades"])
@pytest.mark.parametrize("explicit", [False, True])
def test_schwab_display_trade_never_falls_back_to_mid_or_mark(terminal, monkeypatch, endpoint, explicit):
    raw = {"symbol": "QQQ",
           "quote": {"bidPrice": 679.72, "askPrice": 679.74, "mark": 679.73, "closePrice": 680.82,
                     "quoteTime": STAMP - 1000},
           "extended": {"bidPrice": 675.30, "askPrice": 675.33, "quoteTime": STAMP - 2000,
                        "tradeTime": STAMP, "lastPrice": 675.37}}
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    monkeypatch.setattr(terminal, "account_for_book", lambda *a, **kw: {})
    selection = {"venue": "schwab", "product_type": "equity"} if explicit else {}
    status, frame = read(terminal, endpoint, market="tradfi", symbol="QQQ", **selection)
    assert status == 200
    assert frame["book"]["display_last_price"] == 675.37
    assert frame["book"]["display_trade_time_ms"] == STAMP
    assert frame["book"]["day_stats"]["net_change"] == pytest.approx(-5.45)
    if not explicit:
        assert frame["book"]["recent_trades"][0]["price"] == 675.37
        assert frame["book"]["recent_trades"][0]["ts_ms"] == STAMP
    del raw["extended"]["lastPrice"]
    raw["extended"]["quoteTime"] = STAMP
    book = terminal.get_book_and_trades("tradfi", "QQQ", force=True, **selection)
    assert book["display_last_price"] is None
    assert book["display_trade_time_ms"] is None
    assert "net_pct" not in book["day_stats"]
    assert all(row["ts_ms"] < STAMP for row in book["recent_trades"])


@pytest.mark.parametrize("stamp", [None, 0, "bad", 9999999999999])
def test_schwab_missing_trade_time_is_not_replaced_by_quote_time(terminal, monkeypatch, stamp):
    raw = {"quote": {"bidPrice": 675.30, "askPrice": 675.33, "lastPrice": 675.37,
                     "quoteTime": STAMP, "tradeTime": stamp}}
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    book = terminal._fetch_tradfi_book_and_trades("QQQ", strict=True)
    assert book["last_price"] == 675.37
    assert "trade_time_ms" not in book
CHANNELS = [
    ("binance", "spot", "data-api.binance.vision", "/api/v3/", "1d"),
    ("binance", "perpetual", "fapi.binance.com", "/fapi/v1/", "1d"),
    ("bybit", "perpetual", "api.bybit.com", "/v5/market/", "D"),
    ("okx", "perpetual", "www.okx.com", "/api/v5/market/", "1Dutc"),
    ("bitget", "perpetual", "api.bitget.com", "/api/v2/mix/market/", "1Dutc"),
]


def fixture_payload(venue, endpoint, *, quote=98):
    depth = {"bids": [[str(quote), "2"], ["97", "1"]], "asks": [["101", "3"], ["103", "2"]]}
    trades = [{"symbol": "BTCUSDT", "price": "100", "size": "0.2", "side": "Sell", "ts": str(STAMP)}]
    bars = [[str(STAMP), "95", "107", "94", "98", "13"], [str(STAMP - 86400000), "98", "102", "91", "97", "10"]]
    if venue == "binance":
        return {
            "depth": {**depth, "E": STAMP},
            "trades": [{"price": "100", "qty": "0.2", "time": STAMP, "isBuyerMaker": True}],
            "klines": list(reversed(bars)),
        }[endpoint]
    if venue == "bybit":
        payload = {
            "orderbook": {"s": "BTCUSDT", "b": depth["bids"], "a": depth["asks"], "ts": STAMP},
            "recent-trade": {"list": [{**trades[0], "time": str(STAMP)}]},
            "kline": {"symbol": "BTCUSDT", "list": bars},
        }[endpoint]
        return {"retCode": 0, "result": {"category": "linear", **payload}}
    if venue == "okx":
        payload = {
            "instruments": [{"instId": "BTC-USDT-SWAP", "instType": "SWAP", "ctVal": "0.01", "ctValCcy": "BTC"}],
            "books": [{**depth, "ts": str(STAMP)}],
            "trades": [{"instId": "BTC-USDT-SWAP", "px": "100", "sz": "0.2", "side": "sell", "ts": str(STAMP)}],
            "candles": bars,
        }[endpoint]
        return {"code": "0", "data": payload}
    return {"code": "00000", "data": {
        "merge-depth": {**depth, "ts": str(STAMP)}, "fills": trades, "candles": bars,
    }[endpoint]}


@pytest.mark.parametrize("venue,product,host,prefix,interval", CHANNELS)
def test_selected_source_snapshot_refresh_and_klines(terminal, monkeypatch, venue, product, host, prefix, interval):
    calls = []

    def http(url, timeout):
        req = urlparse(url)
        calls.append(req)
        return json.dumps(fixture_payload(venue, req.path.split("/")[-1])).encode()

    terminal._http_get = http
    monkeypatch.setattr(terminal._crypto_paper, "sync_quote", lambda *_: pytest.fail("只读快照驱动模拟撮合"))
    params = {"venue": venue, "product_type": product, "symbol": "BTCUSDT", "interval": "1d", "mode": "live"}
    code, frame = read(terminal, "terminal/snapshot", **params)
    assert code == 200 and frame["account"] is None and not frame["live_safety"].get("can_trade_live")
    book = frame["book"]
    assert book["healthy"] and book["depth_mode"] == "l2_book" and book["tape_mode"] == "tick_live"
    assert book["size_unit"] == ("contracts" if venue == "okx" else "base")
    assert book["base_currency"] == "BTC"
    assert [x["price"] for x in book["asks"]] == [103, 101]
    assert [x["price"] for x in book["bids"]] == [98, 97]
    assert book["ask_size"] == 3 and book["bid_size"] == 2
    assert book["ask"] == 101 and book["bid"] == 98
    if venue == "okx":
        assert book["contract_value"] == 0.01 and book["contract_value_currency"] == "BTC"
        assert book["bids"][0]["total"] == 1.96
    assert book["recent_trades"][0]["side"] == "sell"
    assert book["recent_trades"][0]["ts_ms"] == STAMP
    assert book["last_price"] == 100
    assert [c["c"] for c in frame["klines"]["candles"]] == [97, 98]
    assert frame["klines"]["candles"][-1]["t"] == STAMP // 1000
    _, tick = read(terminal, "terminal/book-trades", **params)
    _, chart = read(terminal, "terminal/klines", **params)
    assert tick["tail_candles"] == chart["klines"]["candles"] == frame["klines"]["candles"]
    for node in (frame, tick, book, frame["klines"], chart, chart["klines"]):
        assert node["venue"] == venue and node["product_type"] == product
        assert node["feed_source"].startswith(f"{venue}_{product}_")
    for req in calls:
        assert req.hostname == host
        assert req.path.startswith(prefix) or req.path == "/api/v5/public/instruments"
        query = parse_qs(req.query)
        if venue == "bybit":
            assert query["category"] == ["linear"]
        if venue == "bitget":
            assert query["productType"] == ["USDT-FUTURES"]
        if venue == "okx":
            assert query["instId"] == ["BTC-USDT-SWAP"]
        else:
            assert query["symbol"] == ["BTCUSDT"]
        if req.path.endswith(("kline", "klines", "candles")):
            assert query.get("interval", query.get("bar", query.get("granularity"))) == [interval]


@pytest.mark.parametrize("params", [
    {"venue": "bybit", "broker": "binance"},
    {"venue": "bitget", "product_type": "unrecognized"},
    {"venue": "schwab", "market": "unknown"},
    {"venue": "binance", "product_type": " "},
    {"market": "bybit"},
    {"market": "crypto", "venue": "binance", "venueId": "okx"},
    {"market": "crypto", "venue": "binance", "product_type": "spot", "productType": "perpetual"},
])
def test_conflicting_or_ambiguous_source_is_rejected_without_io(terminal, params):
    terminal._http_get = lambda *_: pytest.fail("无效请求不应触及行情")
    code, result = read(terminal, "terminal/book-trades", **params)
    assert code == 400 and not result["ok"]


@pytest.mark.parametrize("venue,market,product,symbol", [
    ("bybit", "crypto", "spot", "BTCUSDT"),
    ("bitget", "crypto", "perpetual", "BTCUSDC"),
    ("okx", "crypto", "perpetual", "BTCUSDT&x=1"),
    ("schwab", "crypto", "perpetual", "BTCUSDT"),
    ("binance", "tradfi", "equity", "SPY"),
    ("other", "tradfi", "equity", "SPY"),
])
def test_unsupported_market_combinations_fail_closed(terminal, monkeypatch, venue, market, product, symbol):
    terminal._http_get = lambda *_: pytest.fail("不支持的产品不应取数")
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda *_: pytest.fail("未授权默认回退"))
    code, result = read(terminal, "terminal/snapshot", market=market, symbol=symbol, venue=venue, product_type=product)
    assert code == 200 and not result["book"]["healthy"]
    assert not result["klines"]["candles"] and result["account"] is None
    assert not result["live_safety"]["can_trade_live"]


@pytest.mark.parametrize("fields", [
    {"s": "ETHUSDT"}, {"category": "spot"}, {"b": []}, {"a": [["90", "1"]]},
    {"b": [["nan", "1"]]}, {"a": [["102", "inf"]]}, {"a": [["105", "-1"]]},
    {"ts": -1}, {"ts": "bad-time"}, {"b": ["91"]}, {"b": [["99", "1"], ["100", "1"]]},
])
def test_damaged_depth_is_not_live(terminal, fields):
    payload = fixture_payload("bybit", "orderbook")
    payload["result"].update(fields)
    terminal._http_get = lambda *_: json.dumps(payload).encode()
    _, frame = read(terminal, "terminal/book-trades", venue="bybit", product_type="perpetual", symbol="BTCUSDT")
    assert not frame["book"]["healthy"] and not frame["book"]["bids"]
    assert frame["account"] is None


@pytest.mark.parametrize("broken", ["metadata", "trades", "candles"])
def test_independent_missing_component_never_fabricates_units_or_trades(terminal, broken):
    def http(url, timeout):
        endpoint = urlparse(url).path.split("/")[-1]
        data = fixture_payload("okx", endpoint)
        if broken == "metadata" and endpoint == "instruments":
            data["data"][0]["ctValCcy"] = "ETH"
        elif endpoint == broken == "trades":
            data["data"][0]["instId"] = "ETH-USDT-SWAP"
        elif endpoint == broken == "candles":
            data["data"][0][4] = "inf"
        return json.dumps(data).encode()

    terminal._http_get = http
    code, frame = read(terminal, "terminal/snapshot", venue="okx", symbol="BTCUSDT")
    assert code == 200 and frame["book"]["healthy"]
    book = frame["book"]
    if broken == "metadata":
        assert book["contract_value"] is None and book["bids"][0]["total"] is None
        assert book["size_unit"] == "contracts"
    if broken == "trades":
        assert not book["recent_trades"] and book["tape_mode"] == "unavailable"
        assert book["last_price"] is None
    if broken == "candles":
        assert not frame["klines"]["ok"] and not frame["klines"]["candles"]


def test_query_cache_is_partitioned_by_market_product_and_venue(terminal):
    calls = []

    def http(url, timeout):
        req = urlparse(url)
        venue, price = {
            "data-api.binance.vision": ("binance", 98),
            "fapi.binance.com": ("binance", 99),
            "api.bybit.com": ("bybit", 100),
        }[req.hostname]
        resource = req.path.split("/")[-1]
        calls.append((req.hostname, resource))
        data = fixture_payload(venue, resource, quote=price)
        if resource == "kline":
            data["result"]["list"][0][4] = str(price)
        if resource == "klines":
            data[-1][4] = str(price)
        return json.dumps(data).encode()

    terminal._http_get = http
    for venue, product, expected in [
        ("binance", "spot", 98), ("binance", "perpetual", 99), ("bybit", "perpetual", 100),
        ("binance", "spot", 98),
    ]:
        _, frame = read(terminal, "terminal/snapshot", venue=venue, product_type=product, symbol="BTCUSDT")
        assert frame["book"]["bid"] == frame["klines"]["last_price"] == expected
    assert len(calls) == 9


@pytest.mark.parametrize("venue", ["schwab", "ibkr"])
def test_equity_has_real_bid_ask_only_no_fake_tape(terminal, monkeypatch, venue):
    seen = []
    quote = {"symbol": "NVDA", "realtime": True, "quote": {
        "bidPrice": 121, "bidSize": 10, "askPrice": 122, "askSize": 12, "lastPrice": 121.2, "quoteTime": STAMP,
    }}
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: quote)
    feed = mock_ibkr_tick(monkeypatch)
    before = feed._last_access_ts
    monkeypatch.setattr(terminal, "_ibkr_quotes_client", lambda: SimpleNamespace(
        quotes=lambda _: pytest.fail("不允许为了读取盘口而在网关启动订阅"),
    ))

    def bars(**kw):
        seen.append(kw)
        return {"ok": True, "venue": venue, "symbol": "NVDA", "source": venue + "_broker_live", "interval": "1m",
                "candles": [{"t": STAMP // 1000, "o": 121, "h": 122, "l": 121, "c": 121.2, "v": 10}]}

    monkeypatch.setattr(service, "fetch_market_klines", bars)
    code, frame = read(terminal, "terminal/snapshot", broker=venue, market="tradfi", symbol="NVDA")
    assert code == 200 and frame["venue"] == venue
    assert frame["product_type"] == "equity" and frame["klines"]["last_price"] == 121.2
    assert len(seen) == 1 and seen[0]["source_override"] == venue and not seen[0]["fallback_override"]
    assert seen[0]["include_overlays"] is False
    book = frame["book"]
    assert book["depth_mode"] == ("l1_book" if venue == "ibkr" else "l1_nbbo")
    assert book["healthy"] and book["size_unit"] == "shares"
    assert len(book["bids"]) == len(book["asks"]) == 1
    assert book["bid"] == 121 and book["ask"] == 122
    assert book["bid_size"] == (10 if venue == "schwab" else None)
    assert book["tape_mode"] == "unavailable" and not book["recent_trades"]
    assert not book["quote_executable"]
    if venue == "ibkr":
        assert not frame["live_safety"]["can_trade_live"] and frame["account"] is None
        assert not book["quote_time_ms"] and book["last_price"] is None
        assert feed._last_access_ts == before


@pytest.mark.parametrize("extra", [
    {"symbol": "SPY"}, {"askPrice": 0}, {"bidPrice": 125}, {"quoteTime": -1}, {"bidPrice": "nan"},
])
def test_invalid_schwab_never_synthesizes_bids_or_yahoo_candles(terminal, monkeypatch, extra):
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: {
        "quote": {"askPrice": 122, "bidPrice": 121, "lastPrice": 121, "quoteTime": STAMP, **extra},
    })
    _, result = read(terminal, "terminal/snapshot", market="tradfi", venue="schwab", symbol="NVDA")
    assert not result["book"]["healthy"] and not result["book"]["bids"]
    assert not result["klines"]["candles"]


def test_real_http_switch_leaves_no_other_source_data(terminal, tmp_path):
    def get_data(url, timeout):
        req = urlparse(url)
        if req.hostname != "api.bybit.com":
            return b"{}"
        return json.dumps(fixture_payload("bybit", req.path.split("/")[-1])).encode()

    terminal._http_get = get_data
    server = create_server(
        "127.0.0.1", 0, status_path=tmp_path / "status.json", paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json", runtime_config_path=tmp_path / "settings.json",
    )
    server._trading_terminal_service = terminal
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for name in ("snapshot", "book-trades", "klines"):
            for venue in ("bybit", "okx"):
                url = (f"http://127.0.0.1:{server.server_port}/api/terminal/{name}"
                       f"?venue={venue}&product_type=perpetual&market=crypto&symbol=BTCUSDT&interval=1m")
                with urllib.request.urlopen(url, timeout=4) as resp:
                    result = json.load(resp)
                assert result["venue"] == venue and result["product_type"] == "perpetual"
                assert result.get("account") is None
                if name != "klines":
                    assert result["book"]["healthy"] == (venue == "bybit")
                if name != "book-trades":
                    assert bool(result["klines"]["candles"]) == (venue == "bybit")
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=4)


def test_fresh_status_reads_the_source_again_and_forbids_ambiguous_flags(tmp_path, monkeypatch):
    from quant_system.dashboard import routes_trading_settings as rt

    config = tmp_path / "config.json"
    server = create_server("127.0.0.1", 0, runtime_config_path=config, enable_background_feeds=True)
    replies, calls = [], []
    handler = SimpleNamespace(_send_json=lambda data, status, **kw: replies.append((status, data, kw)))

    def build(**kwargs):
        calls.append(1)
        return {"read": len(calls)}

    monkeypatch.setattr(rt, "build_status_payload", build)
    monkeypatch.setattr(rt, "_STATUS_SWR_CACHE", rt.OrderedDict())
    try:
        for query in ({}, {}, {"fresh": ["1"]}, {"fresh": ["1", "0"]}, {"fresh": [""]}):
            rt.handle_trading_get(handler, server, "/api/status", query)
        assert [row[0] for row in replies] == [200, 200, 200, 400, 400]
        assert [row[1]["read"] for row in replies[:3]] == [1, 1, 2]
        assert not replies[2][2].get("enable_etag")
    finally:
        server.server_close()


@pytest.mark.parametrize("market,symbol", [("tradfi", "SPY"), ("crypto", "BTCUSDT")])
def test_legacy_reference_has_no_synthetic_depth_or_trades(terminal, market, symbol):
    book = terminal.get_book_and_trades(market, symbol)
    assert not book["healthy"] and book["depth_mode"] == "unavailable"
    assert not book["bids"] and not book["asks"] and not book["recent_trades"]
    assert book["tape_mode"] == "unavailable" and book["quote_executable"] is False


def test_spot_without_executions_must_not_claim_live_tape(terminal):
    terminal._http_get = lambda url, timeout: json.dumps(
        {"bids": [["101", "1"]], "asks": [["102", "2"]]} if "/depth" in url else [],
    ).encode()
    book = terminal.get_book_and_trades("crypto", "BTCUSDT")
    assert book["healthy"] and book["tape_mode"] == "unavailable" and not book["recent_trades"]


@pytest.mark.parametrize("extra", [
    {"t": 9999999999}, {"t": 0}, {"v": -1}, {"c": 120}, {"h": "nan"}, {"o": True},
])
def test_selected_equity_candles_reject_corrupt_or_future_bars(extra, terminal, monkeypatch):
    monkeypatch.setattr(service, "fetch_market_klines", lambda **kw: {
        "venue": "schwab", "symbol": "SPY", "interval": "1m", "source": "schwab_broker_live", "ok": True,
        "candles": [{"t": STAMP // 1000, "o": 100, "h": 101, "l": 99, "c": 100, "v": 4, **extra}],
    })
    frame = terminal.get_klines(market="tradfi", venue="schwab", product_type="equity", symbol="SPY")
    assert not frame["ok"] and frame["feed_source"] == "unavailable" and not frame["candles"]


@pytest.mark.parametrize("route", ["snapshot", "book-trades", "klines"])
def test_blank_venue_never_falls_back_to_default_http_channel(route, monkeypatch):
    monkeypatch.setattr(routes, "_service_for", lambda *_: pytest.fail("参数不明时不应读取默认通道"))
    status = []
    path = "/api/terminal/" + route
    handler = SimpleNamespace(path=path + "?market=crypto&venue=", _send_json=lambda _, code: status.append(code))
    assert routes.handle_trading_terminal_get(handler, SimpleNamespace(), path, {"market": ["crypto"]})
    assert status == [400]


def test_unverified_adapted_schwab_quotes_do_not_claim_last_trade(terminal, monkeypatch):
    from quant_system.broker import schwab_client

    quote = service.Quote("SPY", 121, 122, 121.5, service._utc_now())
    monkeypatch.setattr(schwab_client, "SchwabClient", lambda: SimpleNamespace(quotes=lambda _: {"SPY": quote}))
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", service.TradingTerminalService._fetch_schwab_raw_quote.__get__(terminal))
    book = terminal.get_book_and_trades("tradfi", "SPY", venue="schwab", product_type="equity")
    assert not book["healthy"] and not book["asks"] and not book["bids"]


def test_schwab_missing_raw_quote_does_not_repeat_request(terminal, monkeypatch):
    from quant_system.broker import schwab_client

    calls = []
    client = SimpleNamespace(_call_client=lambda *a, **kw: calls.append(1), _json=lambda *_: {},
                             quotes=lambda _: calls.append(2))
    monkeypatch.setattr(schwab_client, "SchwabClient", lambda: client)
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", service.TradingTerminalService._fetch_schwab_raw_quote.__get__(terminal))
    book = terminal.get_book_and_trades("tradfi", "QQQ", venue="schwab", product_type="equity")
    assert not book["healthy"]
    assert calls == [1]


@pytest.mark.parametrize("first", [True, False])
def test_candle_cache_never_reuses_other_requests_account(first, monkeypatch):
    from quant_system import secrets_store
    from quant_system.dashboard import kline_service as charts
    from quant_system.runtime_config import UserRuntimeConfig

    hits, overlays = [], []
    config = UserRuntimeConfig(venue="schwab", tradfi_kline_source="yahoo")
    monkeypatch.setattr(charts, "load_runtime_config", lambda *_: config)
    monkeypatch.setattr(secrets_store, "get_secret", lambda *a, **kw: "")
    monkeypatch.setattr(charts, "_KLINE_CACHE", charts.OrderedDict())
    monkeypatch.setattr(charts, "_fetch_yahoo_chart_candles", lambda *a, **kw: hits.append(1) or [
        {"t": STAMP // 1000, "o": 99.0, "h": 101.0, "l": 98.0, "c": 100.0, "v": 10},
    ])
    monkeypatch.setattr(charts, "_build_tradfi_overlays", lambda *a, **kw: overlays.append(1) or {"private": 42})
    for include in (first, not first):
        result = charts.fetch_market_klines(market="tradfi", symbol="SPY", interval="1d", include_overlays=include)
        assert result["ok"] and result["overlays"] == ({"private": 42} if include else {})
    assert len(hits) == 1 and len(overlays) == 1


def mock_ibkr_tick(monkeypatch, **edits):
    feed = mtm_service.TradFiRealtimeFeed("ibkr", symbols=["NVDA"])
    feed._source = "ibkr_live"
    feed._connected = True
    feed._last_access_ts = 0
    feed._ticks["NVDA"] = {
        "source": "ibkr_live", "symbol": "NVDA", "price": 121.5, "bid": 121, "ask": 122,
        "updated_ms": int(service.time.time() * 1000), **edits,
    }
    monkeypatch.setattr(mtm_service, "_TRADFI_FEEDS", {"ibkr": feed})
    return feed


@pytest.mark.parametrize("kind", ["missing", "stale", "mismatch", "filled_bid", "filled_ask", "proxy", "closed"])
def test_ibkr_only_peeks_verified_cached_bids(terminal, monkeypatch, kind):
    feed = mock_ibkr_tick(monkeypatch, **{
        "stale": {"updated_ms": STAMP}, "mismatch": {"symbol": "SPY"}, "filled_bid": {"bid": 121.5},
        "filled_ask": {"ask": 121.5}, "proxy": {"source": "public_us_live"},
    }.get(kind, {}))
    if kind == "closed":
        feed._connected = False
    if kind == "missing":
        monkeypatch.setattr(mtm_service, "_TRADFI_FEEDS", {})
    monkeypatch.setattr(terminal, "_ibkr_quotes_client", lambda: pytest.fail("读取缓存不应启动网关"))
    data = terminal.get_book_and_trades("tradfi", "NVDA", venue="ibkr", product_type="equity")
    assert not data["healthy"] and not data["asks"] and not data["bids"]
    assert feed._last_access_ts == 0
    if kind == "missing":
        assert not mtm_service._TRADFI_FEEDS


def test_equity_candles_do_not_read_account_overlay(terminal, monkeypatch, tmp_path):
    from quant_system.dashboard import kline_service as charts

    def no_access(*args, **kwargs):
        pytest.fail("只读行情不应读取持仓和账户叠层")

    monkeypatch.setattr(charts, "_build_tradfi_overlays", no_access)
    monkeypatch.setattr(charts, "safe_read_json", no_access)
    monkeypatch.setattr(terminal, "_runtime_config_path", tmp_path / "runtime.json")
    monkeypatch.setattr(service, "fetch_market_klines", charts.fetch_market_klines)
    bars = [SimpleNamespace(symbol="NVDA", timestamp=service._utc_now(), open=100, high=101, low=99, close=100, volume=10)]
    monkeypatch.setattr(terminal, "_ibkr_quotes_client", lambda: SimpleNamespace(daily_bars=lambda *a, **kw: bars))
    result = terminal.get_klines(market="tradfi", venue="ibkr", product_type="equity", symbol="NVDA", interval="1d")
    assert result["ok"] and not result["overlays"]
    assert result["candles"][0]["c"] == 100


def test_schwab_mark_is_not_a_last_price_or_verified_for_live(terminal, monkeypatch):
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: {
        "realtime": False, "quote": {"bidPrice": 121, "askPrice": 122, "mark": 121.5, "quoteTime": STAMP},
    })
    monkeypatch.setattr(terminal, "check_live_safety", lambda **_: {"can_trade_live": True})
    _, response = read(terminal, "terminal/book-trades", market="tradfi", venue="schwab", symbol="NVDA")
    book = response["book"]
    assert book["healthy"] and book["last_price"] is None
    assert book["bid_size"] is None and book["ask_size"] is None
    assert not response["live_safety"]["can_trade_live"]


def test_http_quote_batch_exact_limit_and_duplicate_fields(tmp_path, monkeypatch):
    requested = [f"A{i}USDT" for i in range(40)]
    calls = []

    def public_only(url, timeout):
        pairs = json.loads(parse_qs(urlparse(url).query)["symbols"][0])
        calls.append(pairs)
        return json.dumps([{"symbol": s, "lastPrice": "1"} for s in pairs]).encode()

    monkeypatch.setattr(service, "_http_get_bytes", public_only)
    monkeypatch.setattr(routes, "_service_for", lambda *_: pytest.fail("意外初始化账户"))
    srv = create_server("127.0.0.1", 0, runtime_config_path=tmp_path / "config.json")
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        url = (f"http://127.0.0.1:{srv.server_port}/api/terminal/quotes"
               "?market=crypto&venue=binance&product_type=spot&symbols=" + "%2C".join(requested))
        with urllib.request.urlopen(url, timeout=4) as response:
            assert set(json.load(response)["quotes"]) == set(requested)
        for suffix in ("&venue=", "&product_type=perpetual", "&market=tradfi", "&symbols=BTCUSDT", "%2CA40USDT"):
            with pytest.raises(urllib.error.HTTPError) as rejected:
                urllib.request.urlopen(url + suffix, timeout=4)
            with rejected.value as response:
                assert response.code == 400 and not json.load(response)["quotes"]
        assert calls == [requested]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=4)


def test_batch_failure_cannot_leak_exception_or_switch_source(monkeypatch):
    calls = []

    def busy(url, timeout):
        calls.append(urlparse(url).hostname)
        raise TimeoutError("PRIVATE_FIXTURE")

    monkeypatch.setattr(service, "_http_get_bytes", busy)
    status, data = read(None, "terminal/quotes", **{**BATCH, "venue": "okx", "product_type": "perpetual"})
    assert calls == ["www.okx.com"] and status == 200
    assert not data["quotes"] and data["feed_source"] == "unavailable"
    assert "PRIVATE_FIXTURE" not in json.dumps(data)


BATCH = {"market": "crypto", "venue": "binance", "product_type": "spot", "symbols": "BTCUSDT,ETHUSDT"}


@pytest.fixture
def quote_batch(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("批量只读行情不应初始化账户、读取密钥或调用未指定来源")

    monkeypatch.setattr(routes, "_service_for", forbidden)
    monkeypatch.setattr(service, "load_runtime_config", forbidden)
    monkeypatch.setattr(service, "_http_get_bytes", forbidden)

    def batch(payload=None, **params):
        calls = []

        def http(url, timeout):
            calls.append(urlparse(url))
            return json.dumps(payload).encode()

        if payload is not None:
            monkeypatch.setattr(service, "_http_get_bytes", http)
        status, body = read(None, "terminal/quotes", **params)
        return calls, status, body

    return batch


@pytest.mark.parametrize("venue,product,host,prefix,interval", CHANNELS)
def test_batch_quotes_only_requested_last_prices(quote_batch, venue, product, host, prefix, interval):
    rows = [{"symbol": "BTCUSDT", "lastPrice": "102", "priceChangePercent": "2", "closeTime": STAMP},
            {"symbol": "ETHUSDT", "lastPrice": "123"}, {"symbol": "SOLUSDT", "lastPrice": "321"}]
    payload = rows
    path = "ticker/24hr"
    query = {"symbols": ['["BTCUSDT","ETHUSDT"]']} if product == "spot" else {}
    if venue == "bybit":
        path, query = "tickers", {"category": ["linear"]}
        payload = {"retCode": 0, "result": {"category": "linear", "list": [
            {"symbol": "BTCUSDT", "lastPrice": "102", "price24hPcnt": "0.02", "markPrice": "99"},
            {"symbol": "ETHUSDT", "lastPrice": "123"},
        ]}}
    if venue == "okx":
        path, query = "tickers", {"instType": ["SWAP"]}
        payload = {"code": "0", "data": [
            {"instId": "BTC-USDT-SWAP", "last": "102", "open24h": "100", "ts": str(STAMP)},
            {"instId": "ETH-USDT-SWAP", "last": "123"}, {"instId": "BTC-USDT", "last": "555"},
        ]}
    if venue == "bitget":
        path, query = "tickers", {"productType": ["USDT-FUTURES"]}
        payload = {"code": "00000", "data": [
            {"symbol": "BTCUSDT", "lastPr": "102", "change24h": "0.02", "ts": str(STAMP)},
            {"symbol": "ETHUSDT", "lastPr": "123"},
        ]}
    calls, status, data = quote_batch(payload, **{**BATCH, "venue": venue, "product_type": product})
    assert len(calls) == 1 and calls[0].hostname == host and calls[0].path == prefix + path
    assert parse_qs(calls[0].query) == query
    assert status == 200 and data["ok"] and data["venue"] == venue and data["market"] == "crypto"
    assert data["product_type"] == product and data["feed_source"].startswith(f"{venue}_{product}_")
    one = {"price": 102, "change_pct": 2}
    if venue != "bybit":
        one["ts_ms"] = STAMP
    assert data["quotes"] == {"BTCUSDT": one, "ETHUSDT": {"price": 123}}


@pytest.mark.parametrize("overrides", [
    {"symbols": ""}, {"symbols": "BTCUSDT,,ETHUSDT"}, {"symbols": "BTCUSDT,BTCUSDT"},
    {"symbols": "BTCUSDT,../"}, {"symbols": ",".join(f"A{i}USDT" for i in range(41))},
    {"venue": "bybit", "broker": "binance"}, {"market": "bybit"}, {"venue": " "},
    {"product_type": "equity"}, {"product_type": "spot", "productType": "perpetual"},
    {"market": None}, {"venue": None}, {"symbols": None}, {"product_type": None},
])
def test_batch_quotes_invalid_selection_does_not_query(quote_batch, overrides):
    args = {k: v for k, v in {**BATCH, **overrides}.items() if v is not None}
    calls, status, data = quote_batch(**args)
    assert status == 400 and not calls and not data["ok"] and not data["quotes"]


@pytest.mark.parametrize("venue", ["moomoo", "futu", "ibkr", "schwab", "other"])
def test_batch_quotes_no_credential_or_subscription(quote_batch, venue):
    calls, status, data = quote_batch(market="tradfi", venue=venue, product_type="equity", symbols="SPY")
    assert not calls and status == 200 and not data["quotes"] and not data["ok"]
    assert data["venue"] == ("moomoo" if venue == "futu" else venue)
    assert data["feed_source"] == "unavailable"


@pytest.mark.parametrize("item", [
    {"markPrice": "991"}, {"lastPrice": "inf"}, {"lastPrice": "0"}, {"lastPrice": True},
    {"lastPrice": 1, "closeTime": 9999999999999}, {"lastPrice": 1, "productType": "USDT-FUTURES"},
])
def test_batch_quotes_partial_never_uses_mark_price(quote_batch, item):
    calls, status, result = quote_batch([
        {"symbol": "BTCUSDT", **item}, {"symbol": "ETHUSDT", "lastPrice": 123, "priceChangePercent": "nan"},
    ], **BATCH)
    assert status == 200 and len(calls) == 1 and result["ok"]
    assert result["quotes"] == {"ETHUSDT": {"price": 123}}


@pytest.mark.parametrize("payload", [
    {}, {"code": -1}, [], [{"symbol": "BTCUSDT", "price": "1"}],
    [{"symbol": "BTCUSDT", "lastPrice": "1"}, {"symbol": "BTCUSDT", "lastPrice": "2"}],
])
def test_batch_quotes_unavailable_no_fallback(quote_batch, payload):
    calls, status, result = quote_batch(payload, **BATCH)
    assert status == 200 and len(calls) == 1 and not result["ok"]
    assert result["feed_source"] == "unavailable" and not result["quotes"]


@pytest.mark.parametrize("requested,configured,owner,expected", [
    (None, "bybit", "schwab", 33), ("bybit", "schwab", "schwab", 33),
    (None, "schwab", "ibkr", None),
    ("ibkr", "ibkr", None, None), ("ibkr", "ibkr", "schwab", None), ("ibkr", "ibkr", "ibkr", 11),
])
def test_configured_channel_and_injected_paths_must_agree(tmp_path, monkeypatch, requested, configured, owner, expected):
    from quant_system.dashboard import status_builder as sb

    config = tmp_path / "config.json"
    config.write_text(json.dumps({"venue": configured}), encoding="utf-8")
    monkeypatch.setattr(sb, "_system_info", lambda **kw: {"venue": requested or configured})
    for folder, cash, venue in ((tmp_path, 11, owner), (tmp_path / "crypto_bybit", 33, "bybit")):
        folder.mkdir(exist_ok=True)
        (folder / "status.json").write_text(json.dumps({"cash": cash, "venue": venue}), encoding="utf-8")
        (folder / "paper").mkdir()
        (folder / "paper" / "ledger.json").write_text(json.dumps({"cash": cash, "paper_scope": {"venue": venue}}), encoding="utf-8")
    result = sb.build_status_payload(
        status_path=tmp_path / "status.json", paper_ledger_path=tmp_path / "paper" / "ledger.json",
        live_ledger_path=tmp_path / "live" / "ledger.json", logs_dir=tmp_path / "logs",
        runtime_config_path=config, venue_override=requested,
    )
    assert (result["status"] or {}).get("cash") == expected
    assert (result["paper_ledger"] or {}).get("cash") == expected


@pytest.mark.parametrize("query", [{}, {"venue": ["schwab"]}])
def test_status_cache_cannot_follow_previous_channel(tmp_path, monkeypatch, query):
    from quant_system.dashboard import routes_trading_settings as rt

    config = tmp_path / "config.json"
    srv = create_server("127.0.0.1", 0, runtime_config_path=config, enable_background_feeds=True)
    seen = []
    handler = SimpleNamespace(_send_json=lambda payload, code, **kw: seen.append(payload.get("configured")))
    monkeypatch.setattr(rt, "build_status_payload", lambda **kw: {"configured": rt.load_runtime_config(config).venue})
    monkeypatch.setattr(rt, "_STATUS_SWR_CACHE", rt.OrderedDict())
    try:
        for venue in ("schwab", "ibkr"):
            config.write_text(json.dumps({"venue": venue}), encoding="utf-8")
            rt.handle_trading_get(handler, srv, "/api/status", query)
        assert seen == ["schwab", "ibkr"]
    finally:
        srv.server_close()


@pytest.mark.parametrize("past_days,expected", [(20, None), (21, 0.0)])
def test_option_rv_requires_twenty_completed_returns_only(terminal, monkeypatch, past_days, expected):
    today = int(service.time.time()) // 86400 * 86400
    bars = [{"t": today - i * 86400, "c": 100} for i in range(past_days, 0, -1)]
    bars += [{"t": today, "c": 1000}, {"t": today + 86400, "c": 5000}]
    monkeypatch.setattr(terminal, "get_klines", lambda **kw: {
        "ok": True, "venue": "schwab", "symbol": "SPY", "interval": "1d", "source": "schwab_broker_live",
        "candles": bars,
    })
    srv = SimpleNamespace(_trading_terminal_service=terminal)
    assert options._compute_rv20_from_klines(srv, "SPY", service._utc_now().isoformat()) == expected


def test_small_clock_skew_is_display_only(terminal, monkeypatch):
    opened = service.datetime(2026, 12, 28, 15, 30, tzinfo=service.timezone.utc)
    monkeypatch.setattr(service, "_utc_now", lambda: opened)
    monkeypatch.setattr(service.time, "time", opened.timestamp)
    stamp = int(opened.timestamp() * 1000) + 800
    raw = {"realtime": True, "quote": {"bidPrice": 99, "askPrice": 101, "lastPrice": 100,
            "tradeTime": stamp, "quoteTime": stamp, "closePrice": 105}}
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: raw)
    book = terminal.get_book_and_trades("tradfi", "QQQ", venue="schwab", product_type="equity")
    assert book["feed_source"] == "schwab_l1_reference"
    assert book["display_trade_time_ms"] == book["quote_time_ms"] == stamp
    assert not book["quote_executable"] and "trade_time_ms" not in book
    assert book["display_trade_session"] == "regular"
    raw["quote"]["tradeTime"] = 1798368120000
    closed = terminal.get_book_and_trades("tradfi", "QQQ", venue="schwab", product_type="equity", force=True)
    assert closed["display_trade_session"] == "closed"
    raw["quote"]["quoteTime"] += 30000
    assert not terminal.get_book_and_trades("tradfi", "QQQ", venue="schwab", product_type="equity", force=True)["healthy"]

    ticker = [{"symbol": "BTCUSDT", "closeTime": stamp, "lastPrice": "101", "priceChangePercent": "1"}]
    feed = service.PublicCryptoFeed(lambda *_: json.dumps(ticker).encode(), "binance", "spot", "")
    assert feed.tickers(["BTCUSDT"])["BTCUSDT"]["ts_ms"] == stamp
    ticker[0]["closeTime"] += 30000
    assert not feed.tickers(["BTCUSDT"])


@pytest.mark.parametrize("field", ["ts", "T"])
def test_future_depth_cannot_mark_book_healthy(terminal, field):
    data = {"bids": [[1, 4]], "asks": [[2, 5]], field: int(service.time.time() * 1000) + 30_000}
    terminal._http_get = lambda *a: json.dumps(data).encode()
    book = terminal.get_book_and_trades("crypto", "BTCUSDT", venue="binance", product_type="spot")
    assert not book["healthy"] and not book["bids"] and not book["asks"]


@pytest.mark.parametrize("venue,source", [("yahoo", "yahoo_chart_fallback"), ("polygon", "polygon_live")])
def test_default_equity_reports_actual_candle_provider(terminal, monkeypatch, venue, source):
    monkeypatch.setattr(service, "fetch_market_klines", lambda **kw: {
        "venue": "schwab", "source": source, "ok": True, "candles": [{"t": STAMP // 1000, "c": 100}],
    })
    data = terminal.get_snapshot(market="tradfi", symbol="SPY")
    assert data["klines"]["venue"] == data["venue"] == venue
    assert data["book"]["feed_source"] == venue + "_l1_proxy"
    assert data["book"]["tape_source"] == source
    assert not data["book"]["quote_executable"]


@pytest.mark.parametrize("fields,available", [
    ({}, True),
    ({"underlying": "TLT"}, False),
    ({"data_source": "other_broker"}, False),
    ({"data_source": "schwab_opra_unverified"}, False),
    ({"captured_utc": "2999-01-01T00:00:00Z"}, False),
    ({"expiration": ""}, False),
])
def test_option_snapshot_symbol_and_source_must_match(tmp_path, terminal, monkeypatch, fields, available):
    import pandas as pd

    from quant_system.broker import schwab_oauth

    monkeypatch.setattr(schwab_oauth, "ready", lambda: False)
    snapshot = tmp_path / "options" / "2024-01-02"
    snapshot.mkdir(parents=True)
    option = {
        "underlying": "SPY", "underlying_price": 100, "strike": 100, "put_call": "CALL", "dte": 30,
        "expiration": "2024-02-01", "captured_utc": "2024-01-02T20:00:00Z", "iv": 0.25, **fields,
    }
    pd.DataFrame([option]).to_parquet(snapshot / "SPY.parquet")
    calls = []
    monkeypatch.setattr(terminal, "get_klines", lambda **kw: calls.append(kw) or {
        "candles": [{"t": STAMP // 1000 + i * 86400, "c": 100 + i} for i in range(22)],
    })
    srv = SimpleNamespace(_trading_terminal_service=terminal, options_snapshots_dir=snapshot.parent)
    value = options.build_options_chain_payload(srv, "SPY", 30)
    assert bool(value["available"]) == available
    assert bool(value["chain"]) == available
    assert value["source"] == ("schwab_opra_snapshot" if available else "unavailable")
    if not available:
        assert value["spot"] is None
    else:
        assert value["rv20_pct"] is None and value["vrp_pts"] is None and not calls


def test_option_chain_cannot_show_a_proxy_spot_as_broker_price(terminal, tmp_path, monkeypatch):
    from quant_system.broker import schwab_oauth

    monkeypatch.setattr(schwab_oauth, "ready", lambda: False)
    monkeypatch.setattr(terminal, "get_book_and_trades", lambda *a, **kw: {"last_price": 333, "feed_source": "yahoo_l1_proxy"})
    srv = SimpleNamespace(_trading_terminal_service=terminal, options_snapshots_dir=tmp_path)
    result = options.build_options_chain_payload(srv, "SPY", 30)
    assert not result["available"] and result["spot"] is None


def test_default_crypto_chart_tail_and_reference_are_spot_only(terminal, monkeypatch):
    calls = []

    def http(url, timeout):
        calls.append(urlparse(url))
        return json.dumps(fixture_payload("binance", "klines")).encode()

    terminal._http_get = http
    monkeypatch.setattr(service, "fetch_market_klines", lambda **_: pytest.fail("通用行情源可能返回永续合约"))
    _, frame = read(terminal, "terminal/klines", market="crypto", symbol="BTCUSDT", interval="1h")
    assert frame["venue"] == "binance" and frame["product_type"] == "spot"
    assert frame["klines"]["last_price"] == 98
    assert terminal.get_tail_candles("crypto", "BTCUSDT", "5m")[-1]["c"] == 98
    assert terminal._fallback_last_price("crypto", "BTCUSDT") == 98
    assert all(r.path == "/api/v3/klines" and r.hostname == "data-api.binance.vision" for r in calls)


def test_offline_reference_cannot_fill_pending_spot_order(terminal):
    ledger = terminal._crypto_paper
    quote = service.Quote("BTCUSDT", 110, 111, 111, service._utc_now())
    ledger.submit_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT", quantity=1, limit_price=108, quote=quote)
    terminal._http_get = lambda url, timeout: json.dumps(fixture_payload("binance", "klines") if "klines" in url else {}).encode()
    book = terminal.get_book_and_trades("crypto", "BTCUSDT", advance_paper=True)
    assert not book["healthy"] and book["feed_source"] == "offline_reference"
    assert len(ledger.snapshot("BTCUSDT", 100)["open_orders"]) == 1


def test_only_matching_spot_depth_can_fill_a_real_simulated_order(terminal):
    quote = service.Quote("BTCUSDT", 103, 104, 104, service._utc_now())
    ledger = terminal._crypto_paper
    order = ledger.submit_order(symbol="BTCUSDT", side="BUY", order_type="LIMIT", quantity=1, limit_price=102, quote=quote)
    assert order["status"] == "OPEN"

    def http(url, timeout):
        data = fixture_payload("binance", urlparse(url).path.split("/")[-1])
        if isinstance(data, dict):
            data.pop("E", None)
            if "/fapi/" in url:
                data["E"] = int(service.time.time() * 1000)
        return json.dumps(data).encode()

    terminal._http_get = http
    terminal.get_book_and_trades("crypto", "BTCUSDT", venue="binance", product_type="perpetual", advance_paper=True)
    assert len(ledger.snapshot("BTCUSDT", 100)["open_orders"]) == 1
    terminal.get_book_and_trades("crypto", "BTCUSDT", venue="binance", product_type="spot", advance_paper=True)
    state = ledger.snapshot("BTCUSDT", 100)
    assert not state["open_orders"] and state["position_qty"] == 1


def test_only_matching_confirmed_equity_can_advance_paper_orders(terminal, monkeypatch):
    now = service.datetime(2024, 1, 3, 15, 30, tzinfo=service.timezone.utc)
    monkeypatch.setattr(service, "_utc_now", lambda: now)
    calls = []
    monkeypatch.setattr(terminal._tradfi_paper, "sync", lambda quotes: calls.append(quotes))
    quote = {"realtime": False, "quote": {
        "bidPrice": 121, "askPrice": 122, "lastPrice": 121, "quoteTime": int(now.timestamp() * 1000),
    }}
    monkeypatch.setattr(terminal, "_fetch_schwab_raw_quote", lambda _: quote)
    terminal.get_book_and_trades("tradfi", "NVDA", venue="schwab", product_type="equity", advance_paper=True)
    assert not calls
    quote["realtime"] = True
    terminal.get_book_and_trades("tradfi", "NVDA", venue="schwab", product_type="equity", force=True, advance_paper=True)
    assert len(calls) == 1 and calls[0]["NVDA"].bid == 121


@pytest.mark.parametrize("route", ["status", "state"])
@pytest.mark.parametrize("venue", ["binance", "bybit", "ibkr", "schwab", "unknown"])
def test_http_status_switch_uses_only_matching_ledger_and_state(tmp_path, route, venue):
    root = tmp_path / "runtime"
    for broker, cash in (("schwab", 11), ("binance", 22), ("bybit", 33)):
        target = root if broker == "schwab" else root / ("crypto_" + broker)
        for name, details in {
            "status.json": {"cash": cash, "positions": {}, "mode": "paper"},
            "paper/ledger.json": {"cash": cash + 1, "paper_scope": {"venue": broker}},
            "live/ledger.json": {"cash": cash + 2},
        }.items():
            p = target / name
            p.parent.mkdir(exist_ok=True, parents=True)
            p.write_text(json.dumps(details), encoding="utf-8")
    server = create_server("127.0.0.1", 0, status_path=root / "status.json",
                           paper_ledger_path=root / "paper/ledger.json", live_ledger_path=root / "live/ledger.json",
                           runtime_config_path=root / "settings.json", logs_dir=root / "logs")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_port}/api/{route}?venue={venue}"
        if venue == "unknown":
            with pytest.raises(urllib.error.HTTPError) as rejected:
                urllib.request.urlopen(url, timeout=5)
            with rejected.value as response:
                assert response.code == 400
            return
        with urllib.request.urlopen(url, timeout=5) as response:
            data = json.load(response)
        assert data["system"]["venue"] == venue
        if venue == "ibkr":
            assert not data["paper_ledger"] and not data["live_ledger"] and not data["status"]
            return
        expected = {"schwab": 11, "binance": 22, "bybit": 33}[venue]
        assert data["status"]["cash"] == expected
        assert data["paper_ledger"]["cash"] == expected + 1
        assert data["live_ledger"]["cash"] == expected + 2
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=4)


@pytest.mark.parametrize("name", ["order-preview", "order", "flatten", "cancel", "reset-paper"])
@pytest.mark.parametrize("market,extra,query", [
    ("tradfi", {"venue": "ibkr"}, ""),
    ("tradfi", {"broker": "futu", "venue": "schwab"}, ""),
    ("tradfi", {"productType": "perpetual"}, ""),
    ("crypto", {"venue": "bybit"}, ""),
    ("crypto", {"venue": "binance", "product_type": "perpetual"}, ""),
    ("crypto", {"broker": None}, ""),
    ("crypto", {}, "?venue=okx"),
    ("bybit", {}, ""),
])
def test_explicit_foreign_order_target_never_reaches_default_executor(name, market, extra, query):
    calls = []
    payloads = []

    def record(**kw):
        calls.append(True)
        return 200, {"ok": True}

    svc = SimpleNamespace(preview_order=record, submit_order=record, flatten_position=record, cancel_order=record, reset_paper=record)
    path = "/api/terminal/" + name
    handler = SimpleNamespace(_send_json=lambda data, code: payloads.append((code, data)), path=path + query)
    routes.handle_trading_terminal_post(handler, SimpleNamespace(_trading_terminal_service=svc), path,
                                        {"market": market, "symbol": "SPY", "mode": "live", **extra})
    assert not calls
    status, result = payloads[0]
    assert status == 400 and not result["ok"] and result["code"] == "UNSUPPORTED_ORDER_ROUTE"


@pytest.mark.parametrize("channel", [
    {"market": "tradfi", "venue": "schwab", "product_type": "equity"},
    {"market": "crypto", "broker": "binance", "product_type": "spot"},
    {"market": "tradfi"},
])
def test_matching_default_route_preserves_confirmation_gate(channel):
    calls = []

    def record(**kw):
        calls.append(kw)
        return 403, {"ok": False}

    server = SimpleNamespace(_trading_terminal_service=SimpleNamespace(submit_order=record))
    handler = SimpleNamespace(_send_json=lambda *_: None)
    routes.handle_trading_terminal_post(handler, server, "/api/terminal/order", {**channel, "mode": "live"})
    assert len(calls) == 1 and not calls[0]["live_confirmed"]


@pytest.mark.parametrize("state", ["full", "one", "not_subscribed", "missing", "wrong_symbol"])
def test_open_d_only_reads_subscribed_books_and_closes(terminal, monkeypatch, state):
    calls = []

    class Context:
        def __init__(self, host, port, is_async_connect):
            calls.append((host, port, is_async_connect))

        def set_sync_query_connect_timeout(self, seconds):
            calls.append(seconds)

        def query_subscription(self, is_all_conn):
            calls.append("query" if is_all_conn else "bad")
            return 0, {"sub_list": {"ORDER_BOOK": [] if state == "not_subscribed" else ["US.SPY"]}}

        def get_order_book(self, code, num):
            calls.append(code)
            if state == "missing":
                return -1, ""
            record = {
                "code": code if state != "wrong_symbol" else "US.TLT",
                "Bid": [(51, 18, 2, {}), (50, 21, 1, {})],
                "Ask": [(52, 20, 2, {}), (54, 7, 1, {})],
            }
            if state == "one":
                record["Bid"].pop()
                record["Ask"].pop()
            return 0, record

        def subscribe(self, *args, **kwargs):
            pytest.fail("禁止自动改变行情订阅")

        unsubscribe = subscribe

        def close(self):
            calls.append("close")

    monkeypatch.setattr(service, "load_runtime_config", lambda *_: SimpleNamespace(moomoo_host="127.0.0.1", moomoo_port=11111))
    monkeypatch.setitem(sys.modules, "moomoo", SimpleNamespace(OpenQuoteContext=Context, RET_OK=0))
    _, frame = read(terminal, "terminal/snapshot", market="tradfi", venue="futu", product_type="equity", symbol="SPY")
    assert calls[0] == ("127.0.0.1", 11111, True)
    assert 0 < calls[1] <= 3 and calls[2] == "query" and calls[-1] == "close"
    assert ("US.SPY" in calls) == (state != "not_subscribed")
    assert frame["venue"] == "moomoo" and frame["account"] is None
    assert not frame["klines"]["candles"]
    book = frame["book"]
    if state in {"one", "full"}:
        assert book["healthy"] and book["size_unit"] == "shares"
        assert book["depth_mode"] == ("l2_book" if state == "full" else "l1_book")
        assert book["bid"] == 51 and book["bid_size"] == 18 and book["ask_size"] == 20
        assert not book["recent_trades"]
    else:
        assert not book["healthy"] and not book["bids"]


def test_real_http_mismatched_post_rejected_before_execution(terminal, tmp_path, monkeypatch):
    calls = []

    def record(**kw):
        calls.append(1)
        return 200, {"ok": True}

    monkeypatch.setattr(terminal, "submit_order", record)
    server = create_server("127.0.0.1", 0, status_path=tmp_path / "status.json",
                           paper_ledger_path=tmp_path / "paper.json", live_ledger_path=tmp_path / "live.json",
                           runtime_config_path=tmp_path / "settings.json")
    server._trading_terminal_service = terminal
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        for channel, query in [({"broker": "ibkr"}, ""), ({"venue": "schwab"}, "?broker=moomoo")]:
            request = urllib.request.Request(
                base + "/api/terminal/order" + query, method="POST",
                headers={"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": server.csrf_token},
                data=json.dumps({"market": "tradfi", "mode": "paper", "symbol": "NVDA", **channel}).encode(),
            )
            with pytest.raises(urllib.error.HTTPError) as raised:
                urllib.request.urlopen(request, timeout=4)
            with raised.value as response:
                assert response.code == 400 and json.load(response)["code"] == "UNSUPPORTED_ORDER_ROUTE"
        assert not calls
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=4)


def test_history_exclusive_cutoff(terminal):
    stamp = 1640995200
    def get(url, timeout):
        params = parse_qs(urlparse(url).query)
        assert params["endTime"] == [str((stamp + 60)*1000 - 1)]
        return json.dumps([[(stamp + d)*1000, 10, 11, 9, 10, 2] for d in (-60,0,60)]).encode()

    terminal._http_get = get
    code, data = read(terminal, "terminal/klines", market="crypto", symbol="BTCUSDT", interval="1m",
                      venue="binance", product_type="spot", before=str(stamp + 60))
    assert code == 200
    assert data["klines"]["before"] == stamp + 60
    assert [b["t"] for b in data["klines"]["candles"]] == [stamp]
    with pytest.raises(ValueError):
        terminal.get_klines(before=stamp-1)
