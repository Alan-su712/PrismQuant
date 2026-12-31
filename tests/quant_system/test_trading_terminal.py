"""独立下单系统（Independent Trading Terminal）前后端全链路专项单测。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.trading_terminal.service import TradingTerminalService


def _fake_binance_http(url: str, timeout: float) -> bytes:
    if "/api/v3/depth" in url:
        return json.dumps(
            {
                "lastUpdateId": 123456,
                "bids": [
                    ["76500.00", "1.20000"],
                    ["76499.00", "0.85000"],
                    ["76498.00", "2.10000"],
                    ["76497.00", "1.50000"],
                    ["76496.00", "0.90000"],
                    ["76495.00", "1.10000"],
                ],
                "asks": [
                    ["76501.00", "0.95000"],
                    ["76502.00", "1.30000"],
                    ["76503.00", "0.70000"],
                    ["76504.00", "1.60000"],
                    ["76505.00", "2.00000"],
                    ["76506.00", "1.40000"],
                ],
            }
        ).encode("utf-8")
    if "/api/v3/aggTrades" in url:
        return json.dumps(
            [
                {"p": "76500.50", "q": "0.0200", "T": 1760000001000, "m": False},
                {"p": "76500.00", "q": "0.0150", "T": 1760000002000, "m": True},
            ]
        ).encode("utf-8")
    raise urllib.error.URLError("blocked external call in test")


def test_crypto_paper_limit_cancel_market_and_flatten_cycle(tmp_path: Path) -> None:
    svc = TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        http_get=_fake_binance_http,
    )

    book = svc.get_book_and_trades("crypto", "BTCUSDT", force=True)
    assert book["feed_source"] == "binance_l2_live"
    assert book["bid"] == 76500.0
    assert book["ask"] == 76501.0
    assert len(book["asks"]) == 6 and len(book["bids"]) == 6
    assert len(book["recent_trades"]) == 2

    # 1) 低于卖一的限价买单 -> 挂入 open_orders 并锁定现金
    st, res = svc.submit_order(
        market="crypto",
        symbol="BTCUSDT",
        side="BUY",
        order_type="LIMIT",
        size_mode="asset",
        amount=0.05,
        limit_price=75000.0,
        mode="paper",
    )
    assert st == 200 and res["ok"] is True
    assert res["result"]["status"] == "OPEN"
    oid = res["result"]["order"]["order_id"]
    assert res["account"]["cash_locked"] == 3750.0
    assert len(res["account"]["open_orders"]) == 1

    # 2) 撤单 -> 释放锁定现金
    st_c, res_c = svc.cancel_order(market="crypto", symbol="BTCUSDT", order_id=oid, mode="paper")
    assert st_c == 200 and res_c["ok"] is True
    assert res_c["account"]["cash_locked"] == 0.0
    assert len(res_c["account"]["open_orders"]) == 0

    # 3) 按美元市价买入 $1,530.02 -> 立即成交建立持仓
    st_m, res_m = svc.submit_order(
        market="crypto",
        symbol="BTCUSDT",
        side="BUY",
        order_type="MARKET",
        size_mode="usd",
        amount=1530.02,
        mode="paper",
    )
    assert st_m == 200 and res_m["ok"] is True
    assert res_m["result"]["status"] == "FILLED"
    assert res_m["account"]["position_qty"] > 0.019
    assert len(res_m["account"]["fills"]) == 1

    # 4) 一键平仓 -> 清空持仓
    st_f, res_f = svc.flatten_position(market="crypto", symbol="BTCUSDT", mode="paper")
    assert st_f == 200 and res_f["ok"] is True
    assert res_f["account"]["position_qty"] == 0.0

    # 5) 重置模拟金 -> 恢复 $10,000
    st_r, res_r = svc.reset_paper(market="crypto", symbol="BTCUSDT")
    assert st_r == 200 and res_r["ok"] is True
    assert res_r["account"]["cash_total"] == 10000.0


def test_live_order_strictly_blocked_by_4_layer_safety_gate(tmp_path: Path) -> None:
    ks = tmp_path / "KILL_SWITCH"
    ks.write_text("STOP", encoding="utf-8")
    svc = TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        kill_switch_path=ks,
        secrets_path=tmp_path / "secrets.json",
        http_get=_fake_binance_http,
    )
    st, res = svc.submit_order(
        market="crypto",
        symbol="BTCUSDT",
        side="BUY",
        order_type="MARKET",
        size_mode="usd",
        amount=500.0,
        mode="live",
        live_confirmed=False,
        confirm_symbol="",
    )
    assert st == 403 and res["ok"] is False
    assert res["code"] == "KILL_SWITCH_ACTIVE"
    assert res["live_safety"]["kill_switch_active"] is True
    assert res["live_safety"]["vault_unsealed"] is False


def test_trading_terminal_http_routes_end_to_end(tmp_path: Path) -> None:
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=tmp_path / "user_config.json",
    )
    # 注入离线可控 HTTP，避免依赖外网
    svc = TradingTerminalService(
        runtime_dir=tmp_path / "trading_terminal",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        http_get=_fake_binance_http,
    )
    setattr(srv, "_trading_terminal_service", svc)

    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    headers = {
        "Content-Type": "application/json",
        "Origin": base,
        "X-PrismQuant-Token": srv.csrf_token,
    }
    try:
        with urllib.request.urlopen(f"{base}/api/terminal/book-trades?market=crypto&symbol=BTCUSDT", timeout=5) as r:
            assert r.status == 200
            d = json.loads(r.read().decode("utf-8"))
            assert d["ok"] is True
            assert d["book"]["mid_price"] == 76500.5
            assert d["account"] is not None
        for endpoint in ("book-trades", "snapshot"):
            with urllib.request.urlopen(f"{base}/api/terminal/{endpoint}?market=crypto&symbol=BTCUSDT&mode=live", timeout=5) as r:
                live = json.loads(r.read().decode("utf-8"))
                assert live["account"] is None and live["account_source"] == "unavailable"

        req_ord = urllib.request.Request(
            f"{base}/api/terminal/order",
            data=json.dumps(
                {
                    "market": "crypto",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "order_type": "MARKET",
                    "size_mode": "usd",
                    "amount": 765.01,
                    "mode": "paper",
                }
            ).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req_ord, timeout=5) as r:
            assert r.status == 200
            od = json.loads(r.read().decode("utf-8"))
            assert od["ok"] is True
            assert od["account"]["position_qty"] > 0.009
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_tradfi_schwab_true_l1_nbbo_without_synthetic_depth(tmp_path: Path, monkeypatch) -> None:
    svc = TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        http_get=_fake_binance_http,
    )
    sample_raw = {
        "quote": {
            "bidPrice": 133.6,
            "bidSize": 2000,
            "askPrice": 133.63,
            "askSize": 800,
            "lastPrice": 133.6251,
            "lastSize": 1,
            "openPrice": 140.05,
            "highPrice": 141.18,
            "lowPrice": 136.51,
            "closePrice": 138.81,
            "totalVolume": 345830899,
            "netChange": -5.1849,
            "netPercentChange": -3.7352,
            "quoteTime": 1796432399944,
            "securityStatus": "Closed",
        },
        "regular": {
            "regularMarketLastPrice": 138.81,
            "regularMarketPercentChange": -7.81,
        },
        "reference": {"exchangeName": "NASDAQ"},
    }
    monkeypatch.setattr(svc, "_fetch_schwab_raw_quote", lambda sym: sample_raw)
    monkeypatch.setattr(
        "quant_system.trading_terminal.service.fetch_market_klines",
        lambda **kwargs: {"ok": True, "candles": [{"t": 1796417940, "o": 139.0, "h": 139.1, "l": 138.6, "c": 138.63, "v": 120000}]},
    )

    book = svc.get_book_and_trades("tradfi", "NVDA", force=True)
    assert book["feed_source"] == "schwab_l1_reference"
    assert not book["realtime"] and not book["quote_executable"]
    assert book["depth_mode"] == "l1_nbbo"
    assert book["tape_mode"] == "bar_tape_1m"
    assert book["market_session"] == "closed"
    assert book["exchange"] == "NASDAQ"
    assert book["bid"] == 133.6 and book["bid_size"] == 2000.0
    assert book["ask"] == 133.63 and book["ask_size"] == 800.0
    assert book["regular_close"] == 138.81
    assert len(book["asks"]) == 1 and len(book["bids"]) == 1
    assert book["day_stats"]["high"] == 141.18
    assert book["day_stats"]["volume"] == 345830899.0


def test_terminal_full_market_search_and_multi_tab_venue_isolation(tmp_path: Path) -> None:
    svc = TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        http_get=_fake_binance_http,
    )
    # 1) 美股中英文模糊搜索 + 任意自定义代码直达
    us_tsm = svc.search_symbols(market="tradfi", query="台积电", limit=10)
    assert any(item["symbol"] == "TSM" for item in us_tsm)
    us_pltr = svc.search_symbols(market="tradfi", query="PLTR", limit=10)
    assert us_pltr and us_pltr[0]["symbol"] == "PLTR"
    us_custom = svc.search_symbols(market="tradfi", query="VRT", limit=10)
    assert any(item["symbol"] == "VRT" for item in us_custom)

    # 2) 加密全站搜索 + 任意自定义币种直达
    cr_pepe = svc.search_symbols(market="crypto", query="PEPE", limit=10)
    assert any(item["symbol"] == "PEPEUSDT" for item in cr_pepe)
    cr_custom = svc.search_symbols(market="crypto", query="MYTOKEN", limit=10)
    assert any(item["symbol"] == "MYTOKENUSDT" for item in cr_custom)

    # 3) HTTP 级多标签页独立 ?venue= 隔离验证（Tab A schwab vs Tab B binance）
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        runtime_config_path=tmp_path / "user_config.json",
    )
    setattr(srv, "_trading_terminal_service", svc)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        st_schwab = json.loads(opener.open(f"{base}/api/status?venue=schwab", timeout=5).read().decode("utf-8"))
        st_binance = json.loads(opener.open(f"{base}/api/status?venue=binance", timeout=5).read().decode("utf-8"))
        assert st_schwab["system"]["venue"] == "schwab"
        assert st_schwab["system"]["active_domain"] == "tradfi"
        assert st_binance["system"]["venue"] == "binance"
        assert st_binance["system"]["active_domain"] == "crypto"

        sr = json.loads(opener.open(f"{base}/api/terminal/search?market=tradfi&q=PLTR", timeout=5).read().decode("utf-8"))
        assert sr["ok"] is True and sr["items"][0]["symbol"] == "PLTR"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_live_safety_recognizes_permanently_unsealed_vault(tmp_path: Path, monkeypatch) -> None:
    """SovereignVault.status() 返回 enrolled=True & sealed=False（无 unsealed 键）时，必须正确识别为已永久解封。"""
    import quant_system.trading_terminal.service as tts

    class _FakePermanentVault:
        def status(self):
            return {
                "enrolled": True,
                "sealed": False,
                "never_expire": True,
                "ttl_remaining_seconds": None,
            }

    monkeypatch.setattr(tts, "KILL_SWITCH_PATH", tmp_path / "nonexistent_kill.flag")
    svc = TradingTerminalService(
        runtime_dir=tmp_path,
        runtime_config_path=tmp_path / "missing_runtime_config.json",
        http_get=_fake_binance_http,
        security_vault=_FakePermanentVault(),
    )
    sf = svc.check_live_safety(market="crypto")
    assert sf["vault_unsealed"] is True
    assert sf["vault_permanent"] is True
    assert sf["kill_switch_active"] is False
    assert sf["can_trade_live"] is False
    assert sf["gate_code"] == "LIVE_CHANNEL_UNAVAILABLE"
    assert any("通道" in reason for reason in sf["reasons"])
    assert sf["reasons_en"] == []

