"""隔离验证常驻行情和强制代理，禁止外网回退。"""
import concurrent.futures
import time
from types import SimpleNamespace

import pytest

from quant_system.net.market_proxy import market_proxy
from quant_system.venues import base


def test_schwab_incremental_history(tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from quant_system.dashboard import kline_service as mod
    from quant_system.data.bars import Bar

    pin = tmp_path / "market.pin"
    pin.write_text("http://127.0.0.1:32100")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    clock = [0.]
    monkeypatch.setattr(mod, "time", SimpleNamespace(monotonic=lambda: clock[0]))
    now = datetime(2026, 1, 7, 18, tzinfo=timezone.utc)
    rows = [Bar("SPY", now - timedelta(minutes=30*i), 5, 6, 4, 5, i) for i in reversed(range(80))]
    calls = []

    def fetch(symbol, start, end, **opts):
        calls.append((start, opts["frequency_minutes"]))
        return [r for r in rows if r.timestamp >= start]

    client = SimpleNamespace(intraday_bars=fetch)

    def read(ext=True, freq=30):
        return mod._schwab_intraday(client, "SPY", now, ext, tmp_path, freq, 240)

    assert read() == rows and read() == rows and len(calls) == 1
    clock[0] = 15
    rows[-1] = Bar("SPY", now, 5, 6, 4, 6, 300)
    assert read() == rows and calls[-1][0] > rows[0].timestamp
    clock[0] = 30
    rows[-2] = Bar("SPY", rows[-2].timestamp, 5, 7, 4, 6, 400)
    assert read() == rows and len(calls) == 4 and calls[-1][0] < rows[0].timestamp
    read(False)
    read(freq=15)
    pin.write_text("http://127.0.0.1:32101")
    read()
    assert len(calls) == 7
    clock[0] = 140
    assert read() == rows and len(calls) == 8 and calls[-1][0] < rows[0].timestamp


def test_same_history_once(tmp_path, monkeypatch):
    from quant_system.trading_terminal.service import TradingTerminalService
    svc = TradingTerminalService(runtime_dir=tmp_path)
    calls = []

    def read(*key):
        calls.append(key)
        time.sleep(.03)
        return {"ok": True, "candles": [{"t": 1}]}

    monkeypatch.setattr(svc, "_read_klines", read)
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: svc.get_klines(), range(20)))
    assert len(calls) == 1 and all(x["ok"] for x in results)
    svc.get_klines(interval="4h")
    svc.get_klines(venue="binance", product_type="perpetual")
    assert len(calls) == 3


def test_book_warmup_does_not_touch_accounts():
    from quant_system.dashboard import routes_trading_terminal

    def fetch(*args, **kwargs):
        assert not kwargs["advance_paper"]
        return {"market": "crypto", "symbol": "BTCUSDT"}

    svc = SimpleNamespace(get_book_and_trades=fetch)
    handler = SimpleNamespace(_send_json=lambda result, code: replies.append((result, code)))
    replies = []
    routes_trading_terminal.handle_trading_terminal_get(handler, SimpleNamespace(_trading_terminal_service=svc),
        "/api/terminal/book-trades", {"quotes_only": ["1"], "mode": ["paper"]})
    assert replies[0][1] == 200 and "account" not in replies[0][0]


def test_pin_guards_bypass_and_reconfiguration(tmp_path, monkeypatch):
    import httpx
    pin = tmp_path / "test.pin"
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    monkeypatch.setenv("NO_PROXY", "*")
    for invalid in (None, "", "http://example.invalid:123", "http://127.0.0.1:0", "http://127.0.0.1:99999"):
        if invalid is not None:
            pin.write_text(invalid)
        with pytest.raises(ConnectionError):
            market_proxy()
    seen = []

    def failed(*args, **kwargs):
        raise httpx.ProxyError("offline")

    def pool(proxy, ctx):
        seen.append(proxy)
        return SimpleNamespace(request=failed)

    monkeypatch.setattr(base, "_get_httpx_pool", pool)
    for port in (34567, 34568):
        pin.write_text(f"http://127.0.0.1:{port}")
        with pytest.raises(base.BrokerError):
            base.make_json_transport(venue_label="test", retries=0)("GET", "https://example.invalid/", {}, None, 1)
    assert seen == ["http://127.0.0.1:34567", "http://127.0.0.1:34568"]


def test_dual_ordered_pairs():
    from quant_system.prediction.dual_ws_feed import DualWebSocketFeed
    feed = DualWebSocketFeed()
    feed.update_clob_assets([str(i) for i in range(100)])
    feed.prioritize_pair("yes", "no")
    assert feed._subscriptions() == ["yes", "no"] + [str(i) for i in range(78)]


def test_tail_requires_overlap_and_continuity():
    from quant_system.trading_terminal.service import _merge_tail

    def series(*times):
        return {"ok": True, "feed_source": "sample", "candles": [{"t": t * 60} for t in times]}

    old = series(*range(800))
    valid = _merge_tail(old, series(797, 798, 799, 800), "1m", 800)
    assert valid["candles"] == series(*range(1, 801))["candles"]
    for times in [(798, 799, 801, 802), (800, 801, 802, 803), (795, 796, 797, 798)]:
        assert _merge_tail(old, series(*times), "1m", 800) is None


def test_websocket_and_doctor_fail_closed(tmp_path, monkeypatch):
    from quant_system.prism_core.realtime import ws_stream
    from quant_system.net import channel_doctor as doctor

    pin = tmp_path / "test.pin"
    pin.write_text("http://127.0.0.1:9999")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(pin))
    calls = []

    def deny(address, **kwargs):
        calls.append(address)
        raise ConnectionRefusedError()

    monkeypatch.setattr(ws_stream.socket, "create_connection", deny)
    with pytest.raises(ConnectionError):
        ws_stream.open_tls_socket("market.invalid", 443)
    assert calls == [("127.0.0.1", 9999)]
    target = doctor.ProbeTarget(name="offline", host="market.invalid", port=443, kind="tcp")
    assert not doctor.probe_direct(target).ok
    assert not doctor.probe_via_proxy(target, "http://127.0.0.1:9998").ok
    assert len(calls) == 1


def test_pinned_policy_overrides_routes_and_probes(tmp_path, monkeypatch):
    import httpx
    from quant_system.net import channel_doctor as doctor

    path = tmp_path / "strict.pin"
    local = "http://127.0.0.1:33201"
    path.write_text(local)
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(path))
    monkeypatch.setenv("PRISMQUANT_PROXY_RULES", "*.invalid=direct")
    monkeypatch.setattr(base.urllib.request, "getproxies", lambda: {})
    target = "https://market.invalid/"
    assert base._resolve_live_proxies(target) == {"http": local, "https": local}

    def timeout(*args, **kwargs):
        raise httpx.ConnectTimeout("测试入口不可用")

    attempts = []
    def pool(proxy, _):
        attempts.append(proxy)
        return SimpleNamespace(request=timeout)

    monkeypatch.setattr(base, "_get_httpx_pool", pool)
    with pytest.raises(base.BrokerError):
        base.make_json_transport(venue_label="test", retries=1)("GET", target, {}, None, 1)
    assert attempts and set(attempts) == {local}
    seen = []
    def probe(_, proxy, __):
        seen.append(proxy)
        return doctor.ProbeResult(False, 20, status=451)

    report = doctor.run_channel_doctor(
        targets=[doctor.ProbeTarget(name="test", host="market.invalid", port=443, kind="tcp")],
        proxy_url="", probe_direct_fn=lambda *_: pytest.fail("绕过了指定代理"), probe_proxy_fn=probe,
    )
    assert seen == [local] and not report["rows"][0]["direct"]["ok"]


def test_broker_rejects_unknown_transport(tmp_path, monkeypatch):
    from quant_system.broker.schwab_oauth import _install_low_latency_transport, SchwabOAuthError

    path = tmp_path / "price.pin"
    path.write_text("http://127.0.0.1:9999")
    monkeypatch.setenv("PRISMQUANT_MARKET_PROXY_FILE", str(path))
    with pytest.raises(SchwabOAuthError):
        _install_low_latency_transport(SimpleNamespace(), {})


def test_two_pages_in_parallel_and_correct_offset_after_shrink(monkeypatch):
    import threading
    from urllib.parse import parse_qs, urlsplit
    from quant_system.prediction import polymarket_client as poly

    barrier = threading.Barrier(2, timeout=3)
    starts = []

    def attempt(method, url, *args):
        qs = parse_qs(urlsplit(url).query)
        offset = int(qs.get("offset", [0])[0])
        limit = int(qs["limit"][0])
        starts.append((offset, limit))
        if limit == 20 and offset in (0, 20):
            barrier.wait()
        if (offset, limit) == (0, 20):
            raise poly.BrokerError("other", "超过安全上限")
        return [{}] * limit if offset == 0 else []

    monkeypatch.setattr(poly, "make_json_transport", lambda **kw: attempt)
    assert poly.PolymarketClient().fetch_active_markets(limit=6) == []
    assert sorted(starts) == [(0, 10), (0, 20), (10, 20), (20, 20)]
