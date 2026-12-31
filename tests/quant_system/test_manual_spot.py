"""独立手工实盘只接入临时文件和假交易所。"""
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from quant_system.trading_terminal import service
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


@pytest.fixture
def spot(tmp_path, monkeypatch, paper_history, manual_history):
    cfg = tmp_path / "cfg.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg)
    terminal = service.TradingTerminalService(
        runtime_dir=tmp_path, runtime_config_path=cfg, live_ledger_path=tmp_path / "stock.json",
        kill_switch_path=tmp_path / "stop",
        security_vault=SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False}),
    )
    monkeypatch.setattr(service, "_utc_now", lambda: datetime.now(timezone.utc))
    monkeypatch.setattr(service, "TamperEvidentAuditChain", lambda: SimpleNamespace(append=lambda *a: None))
    monkeypatch.setattr(service, "_spot_tunnel", lambda: 12345)
    monkeypatch.setattr(terminal, "_spot_filters", lambda symbol: dict(
        tick_size="0.01", step_size="0.001", min_qty="0.001", max_qty="500",
        min_notional="5", max_notional="1000", min_price="0.01", max_price="10000"))
    book = dict(symbol="BTCUSDT", market="crypto", venue="binance", product_type="spot",
                feed_source="binance_spot_l2", healthy=True, bid=49.9, ask=50, mid_price=49.95,
                received_ms=int(service._utc_now().timestamp() * 1000))
    monkeypatch.setattr(terminal, "get_book_and_trades", lambda *a, **k: dict(book))
    terminal._crypto_paper.reset()
    paper_history(terminal._crypto_paper, tmp_path / "spot_logs", tmp_path / "spot_validation.json")
    manual_history(terminal)
    return terminal, book


def enable(terminal, enabled=True, session=b"one"):
    return terminal.set_manual_live(market="crypto", enabled=enabled, session_key=session,
                                    session_check=lambda: True, live_confirmed=True, confirm_venue="binance")


def order(terminal, **changes):
    return terminal.submit_order(**(dict(
        market="crypto", symbol="BTCUSDT", side="BUY", order_type="LIMIT", amount=15.04,
        size_mode="usd", limit_price=50, mode="live", session_key=b"one", session_check=lambda: True,
        live_confirmed=True, confirm_symbol="BTCUSDT", client_intent_id="test-01",
    ) | changes))


def test_session_and_venue_isolation(spot):
    terminal, _ = spot
    assert terminal.check_live_safety(market="tradfi")["can_trade_live"]
    assert not terminal.check_live_safety(market="crypto", session_key=b"one")["can_trade_live"]
    assert enable(terminal)[1]["live_safety"]["can_trade_live"]
    assert not terminal.check_live_safety(market="crypto", session_key=b"two")["can_trade_live"]
    assert enable(terminal, False)[0] == 200
    assert not terminal.check_live_safety(market="crypto", session_key=b"one")["can_trade_live"]
    assert terminal.check_live_safety(market="tradfi")["can_trade_live"]


@pytest.mark.parametrize("case", ["ok", "stale", "tun", "kill", "reopen", "changed_report", "wrong_venue"])
def test_recheck_before_spot_submission(spot, monkeypatch, case):
    terminal, book = spot
    assert enable(terminal)[0] == 200
    seen = []

    def dispatch(**kw):
        assert kw["qty"] == 0.3
        assert kw["pre_submit_check"]()
        if case == "stale":
            monkeypatch.setattr(service, "_utc_now", lambda: datetime(2099, 1, 1, tzinfo=timezone.utc))
        elif case == "tun":
            monkeypatch.setattr(service, "_spot_tunnel", lambda: 0)
        elif case == "kill":
            terminal._kill_switch_path.touch()
        elif case == "reopen":
            enable(terminal, False)
            enable(terminal)
        elif case == "changed_report":
            (terminal._runtime_dir / "spot_validation.json").write_text("{}", encoding="utf8")
        if kw["pre_submit_check"]() and kw["final_check"]():
            seen.append(True)
            return {"order_id": "demo"}
        raise RuntimeError("已拦截")

    monkeypatch.setattr(terminal, "_dispatch_live_order", dispatch)
    if case == "wrong_venue":
        book["venue"] = "okx"
    assert (order(terminal)[0] == 200) == (case == "ok")
    assert bool(seen) == (case == "ok")


@pytest.mark.parametrize("change", [
    {"order_type": "MARKET"}, {"client_intent_id": None}, {"client_intent_id": "x" * 37},
    {"amount": 0.1}, {"amount": 101}, {"amount": 1.0001, "size_mode": "asset"},
    {"limit_price": 50.001}, {"session_key": b"other"}, {"live_confirmed": 1},
])
def test_invalid_spot_requests_do_not_dispatch(spot, monkeypatch, change):
    terminal, _ = spot
    assert enable(terminal)[0] == 200
    monkeypatch.setattr(terminal, "_dispatch_live_order", lambda **kw: pytest.fail("不应发单"))
    assert order(terminal, **change)[0] >= 400

@pytest.mark.parametrize("case", ["success", "precision", "timeout", "clock", "wrong_uid", "cash", "rules", "not_spot", "over_cap", "no_mark"])
def test_exchange_transport_is_single_shot(spot, case, monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from quant_system.broker.live_broker import LiveBroker
    from quant_system.venues.binance_client import BinanceSpotClient

    terminal, _ = spot
    assert enable(terminal)[0] == 200
    posted = []
    working = []

    def transport(method, url, *_):
        path = urlsplit(url).path
        if path == "/api/v3/exchangeInfo":
            return {"symbols": [{
                "symbol": "BTCUSDT", "status": "TRADING", "isSpotTradingAllowed": case != "not_spot",
                "quoteAsset": "USDT", "orderTypes": ["LIMIT"], "filters": [
                    dict(filterType="LOT_SIZE", stepSize="0.2" if case == "precision" else "0.001",
                         minQty="0.001", maxQty="50"),
                    dict(filterType="PRICE_FILTER", tickSize="0.01", minPrice="0.01", maxPrice="1000"),
                    dict(filterType="MIN_NOTIONAL", minNotional="5"),
                ] if case != "rules" else [],
            }]}
        if path == "/api/v3/ticker/bookTicker":
            return {} if case == "no_mark" else dict(symbol="ETHUSDT", bidPrice="9999", askPrice="10000")
        if path == "/api/v3/account":
            balances = [dict(asset="USDT", free="1" if case == "cash" else "99", locked="0")]
            if case in ("over_cap", "no_mark"):
                balances.append(dict(asset="ETH", free="1", locked="0"))
            return dict(accountType="SPOT", canTrade=True, uid=0 if case == "wrong_uid" else 123, balances=balances)
        if path == "/api/v3/openOrders":
            return working
        if path == "/api/v3/order" and method == "GET" and case == "timeout":
            raise service.BrokerError("network", "暂时无法查单")
        if path == "/api/v3/order" and method == "POST":
            args = parse_qs(urlsplit(url).query)
            posted.append((args["quantity"][0], args["price"][0], args["newClientOrderId"][0]))
            if case == "timeout":
                raise service.BrokerError("network", "请求超时")
            if case == "clock":
                return {"code": -1021, "msg": "时间戳无效"}
            row = dict(orderId=1234, symbol="BTCUSDT", clientOrderId="test-01", status="NEW", side="BUY",
                       origQty="0.3", price="50", executedQty="0")
            working.append(row)
            return row
        pytest.fail("意外请求")

    def factory(path):
        assert path == terminal._runtime_dir / "spot_live_ledger.json"
        client = BinanceSpotClient(manual_spot=True, transport=transport, api_key="example", api_secret="example")
        if case in ("over_cap", "no_mark"):
            monkeypatch.setattr(client, "_load_cost_basis_map", lambda: {"ETHUSDT": {"quantity": 1, "avg_price": 1}})
        return LiveBroker(client, ledger_path=path)

    monkeypatch.setattr(terminal, "_live_broker_factory", factory)
    status, response = order(terminal)
    if case == "success":
        assert status == 200 and response["result"] == {"venue": "binance", "order_id": "1234", "status": "SUBMITTED"}
        assert order(terminal)[0] != 200
    else:
        assert status >= 400
    if case == "timeout":
        assert order(terminal)[0] >= 400
    if case in {"success", "timeout", "clock"}:
        assert len(posted) == 1 and float(posted[0][0]) == 0.3 and float(posted[0][1]) == 50 and posted[0][2] == "test-01"
    else:
        assert not posted


def test_explicit_route_checks_session_and_confirmation(spot, monkeypatch):
    from quant_system.dashboard import routes_trading_terminal as routes

    terminal, book = spot
    server = SimpleNamespace(_trading_terminal_service=terminal)
    context = {"market": "crypto", "venue": "binance", "product_type": "spot"}
    results = []

    def post(command, body, login="one"):
        handler = SimpleNamespace(headers={"Cookie": "pq_admin_session=" + login},
                                  _send_json=lambda response, code: results.append((code, response)))
        assert routes.handle_trading_terminal_post(handler, server, "/api/terminal/" + command,
                                                   body, session_check=lambda: True, session_current=lambda: True)
        return results[-1]

    enable_body = {**context, "enabled": True, "live_confirmed": True, "confirm_venue": "binance"}
    for invalid in ({"enabled": 1}, {"live_confirmed": "true"}, {"confirm_venue": "schwab"},
                    {"product_type": "futures"}, {"market": "tradfi"}):
        assert post("manual-live", enable_body | invalid)[0] >= 400
    assert post("manual-live", enable_body, login="")[0] == 403
    assert post("manual-live", enable_body)[1]["live_safety"]["manual_enabled"]
    request = dict(**context, symbol="BTCUSDT", mode="live", amount=15.04, size_mode="usdt", side="BUY",
                   order_type="LIMIT", limit_price=50, tif="GTC")
    book["quote_time_ms"] = 0
    code, data = post("order-preview", request)
    assert code == 200 and data["executable"] and data["qty"] == 0.3 and data["notional_usd"] == 15
    monkeypatch.setattr(terminal, "_dispatch_live_order", lambda **kw: {"order_id": "example"})
    request.update(live_confirmed=True, confirm_symbol="BTCUSDT", client_intent_id="test-02")
    assert post("order", request, login="two")[0] == 403
    assert post("order", request)[0] == 200
    assert post("manual-live", {**context, "enabled": False})[0] == 200
    assert post("order", request)[0] == 403


def test_manual_spot_cannot_reuse_other_reports_or_identity(spot):
    from quant_system.engine import paper_validation

    terminal, _ = spot
    path = terminal._runtime_dir / "spot_validation.json"
    original = path.read_bytes()
    path.write_bytes((terminal._runtime_dir / "paper_validation.json").read_bytes())
    assert enable(terminal)[0] == 403
    path.write_bytes(original)
    assert enable(terminal)[0] == 200
    terminal._crypto_paper.reset()
    assert paper_validation.verified_paper_report("binance", paper_validation.MANUAL_STRATEGY,
                                                  terminal_dir=terminal._runtime_dir) is None
    assert enable(terminal)[0] == 403


def test_manual_transport_never_uses_plain_proxy(monkeypatch):
    from quant_system.net import market_proxy
    from quant_system.venues import base

    monkeypatch.setattr(market_proxy, "read_pin", lambda: "http://127.0.0.1:12345")
    monkeypatch.setattr(base, "_get_httpx_pool", lambda *a: pytest.fail("禁止降级到普通代理"))
    transport = base.make_json_transport(venue_label="假现货", required_tunnel=12345)
    with pytest.raises(service.BrokerError):
        transport("POST", "https://example.invalid", {}, b"", 1)


def test_dashboard_manual_live_requires_login_and_csrf(spot):
    import io
    import json
    from quant_system.dashboard.server import _Handler

    terminal, _ = spot
    raw = json.dumps(dict(market="crypto", venue="binance", product_type="spot",
                          enabled=True, live_confirmed=True, confirm_venue="binance")).encode()
    replies = []
    handler = _Handler.__new__(_Handler)
    handler.path = "/api/terminal/manual-live"
    handler.server = SimpleNamespace(
        dashboard_token="", csrf_token="example", server_port=8123, allow_non_loopback=False,
        auth_manager=SimpleNamespace(is_enabled=lambda: True, is_authenticated=lambda session: session == "demo"),
        _trading_terminal_service=terminal,
    )
    handler._send_json = lambda data, code: replies.append((code, data))
    handler.headers = {"Host": "127.0.0.1:8123", "Origin": "http://127.0.0.1:8123", "Content-Length": str(len(raw))}
    handler.do_POST()
    assert replies[-1][0] == 403
    handler.headers["X-PrismQuant-Token"] = "example"
    handler.rfile = io.BytesIO(raw)
    handler.do_POST()
    assert replies[-1][0] == 401
    handler.headers["Cookie"] = "pq_admin_session=demo"
    handler.rfile = io.BytesIO(raw)
    handler.do_POST()
    assert replies[-1][0] == 200 and replies[-1][1]["live_safety"]["manual_enabled"]


def test_manual_units_and_small_price(spot):
    from quant_system.engine.paper_validation import _check_ledger

    terminal, _ = spot
    for unit in ("", " ", None):
        assert terminal.preview_order(market="crypto", symbol="BTCUSDT", side="BUY", mode="live",
                                      size_mode=unit, limit_price=50, amount=15)[0] == 400
        assert order(terminal, size_mode=unit)[0] == 400
    paper = terminal._crypto_paper
    paper.reset()
    paper._execute_fill_locked(symbol="PEPEUSDT", side="BUY", order_type="LIMIT", qty=1000000,
                               fill_price=0.00001234, order_id="example")
    assert _check_ledger(paper._data, service._utc_now()) == []


def test_spot_base_fee_requires_all_fills(monkeypatch):
    from quant_system.venues.binance_client import BinanceSpotClient

    client = BinanceSpotClient(manual_spot=True, transport=lambda *a: pytest.fail(), api_key="example", api_secret="example")
    row = dict(symbol="BTCUSDT", orderId=7, id=1, isBuyer=True, qty="0.1", commission="0.0001", commissionAsset="BTC")
    rows = [row, dict(row, id=2, commissionAsset="BNB")]
    monkeypatch.setattr(client, "_signed_request", lambda *a: rows)
    assert client.base_commission("BTCUSDT", "7", "BUY", .2) == .0001
    for change in (dict(id=1), dict(orderId=8), dict(isBuyer=False), dict(commission="NaN"), dict(qty="0.09")):
        rows[1] = dict(row, id=2) | change
        with pytest.raises(ValueError):
            client.base_commission("BTCUSDT", "7", "BUY", .2)


def test_revocation_during_tunnel_probe(monkeypatch):
    from quant_system.net import market_proxy
    from quant_system.venues import base
    from quant_system.venues.crypto_protocol import guarded_spot_submission

    allowed = [True]
    def revoke(port):
        allowed[0] = False
        return True
    monkeypatch.setattr(base, "_resolve_live_proxies", lambda url: {"https": "http://127.0.0.1:12345"})
    monkeypatch.setattr(market_proxy, "read_pin", lambda: "example")
    monkeypatch.setattr(market_proxy, "tunnel_port", lambda pin: 12345)
    monkeypatch.setattr(market_proxy, "tunnel_ready", revoke)
    monkeypatch.setattr(base, "_get_httpx_pool", lambda *a: pytest.fail("授权撤销后禁止外发"))
    transport = base.make_json_transport(venue_label="假现货", required_tunnel=12345)
    with guarded_spot_submission(lambda: allowed[0]), pytest.raises(service.BrokerError):
        transport("POST", "https://example.invalid", {}, b"", 1)
    assert not allowed[0]
