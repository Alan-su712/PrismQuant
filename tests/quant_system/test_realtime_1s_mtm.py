"""双域 1 秒级实时盯市（Crypto 1s WS + TradFi 美股实时报价）数学精度与 HTTP 端到端测试。"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from pathlib import Path

from quant_system.dashboard.server import create_server
from quant_system.prism_core.realtime.mtm_service import (
    TradFiRealtimeFeed,
    build_us_sector_heatmap,
    overlay_crypto_realtime_mtm,
    overlay_tradfi_realtime_mtm,
)
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_schwab_watchlist_preserves_quote_time_and_change(monkeypatch, tmp_path):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from quant_system.broker.base import Quote
    from quant_system.dashboard import routes_trading_settings as routes
    from quant_system.prism_core.realtime import mtm_service

    stamp = datetime(2024, 1, 2, 9, 30, tzinfo=timezone.utc)
    quote = Quote("QQQ", 675.30, 675.33, 675.37, stamp, prev_close=680.82, change_pct=-0.80, net_change=-5.45)
    feed = TradFiRealtimeFeed("schwab", ("QQQ",))
    feed._schwab_client = SimpleNamespace(quotes=lambda symbols, **kw: {"QQQ": quote})
    monkeypatch.setattr(mtm_service, "_fetch_yahoo_chart_price", lambda *a, **kw: None)
    monkeypatch.setattr(mtm_service, "get_tradfi_realtime_feed", lambda *a, **kw: feed)
    monkeypatch.setattr(routes, "_read_json_cached", lambda *_: {})
    monkeypatch.setattr(routes, "load_runtime_config", lambda *_: UserRuntimeConfig(venue="schwab"))
    srv = SimpleNamespace(runtime_config_path=tmp_path, status_path=tmp_path, paper_ledger_path=tmp_path)
    responses = []
    handler = SimpleNamespace(_send_json=lambda data, status: responses.append((data, status)))
    _, feed._ticks = feed._fetch_once(["QQQ"])
    assert routes.handle_trading_get(handler, srv, "/api/realtime/mtm", {"domain": ["tradfi"]})
    data, status = responses[0]
    assert status == 200
    top = data["quotes"]["QQQ"]
    assert top["ts_ms"] == int(stamp.timestamp() * 1000)
    assert top["source"] == "schwab_live"
    assert top["price"] == 675.37
    assert top["prev_close"] == 680.82
    assert top["change_pct"] == -0.80


def test_schwab_watchlist_uses_latest_trade_without_affecting_execution(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from quant_system import calendar
    from quant_system.broker.schwab_client import SchwabClient
    from quant_system.prism_core.realtime import mtm_service

    now = datetime(2024, 1, 2, 9, 30, tzinfo=timezone.utc)
    stamp = int(now.timestamp() * 1000)
    raw = {"symbol": "QQQ", "realtime": True,
           "quote": {"bidPrice": 679.72, "askPrice": 679.74, "closePrice": 680.82,
                     "quoteTime": stamp - 1000, "tradeTime": stamp - 4000, "lastPrice": 679.73},
           "extended": {"bidPrice": 675.30, "askPrice": 675.33, "quoteTime": stamp - 2000,
                        "tradeTime": stamp, "lastPrice": 675.37}}
    monkeypatch.setattr(calendar, "us_session_phase", lambda _: "overnight")
    monkeypatch.setattr(mtm_service, "_fetch_yahoo_chart_price", lambda *a, **kw: None)
    client = SchwabClient(clock=lambda: now)
    monkeypatch.setattr(client, "_call_client", lambda *a, **kw: SimpleNamespace(json=lambda: {"QQQ": raw}))
    feed = TradFiRealtimeFeed("schwab", ("QQQ",))
    feed._schwab_client = client
    _, quotes = feed._fetch_once(["QQQ"])
    assert quotes["QQQ"]["price"] == 675.37
    assert quotes["QQQ"]["change_pct"] == -0.8
    assert quotes["QQQ"]["quote_time_ms"] == stamp
    for strict in (False, True):
        q = client.quotes(["QQQ"], require_realtime=strict)["QQQ"]
        assert q.last == 679.73
        assert int(q.timestamp.timestamp() * 1000) == stamp - 1000
    raw["extended"]["symbol"] = "SPY"
    assert feed._fetch_once(["QQQ"])[1]["QQQ"]["price"] == 679.73
    del raw["quote"]["lastPrice"]
    raw["quote"]["mark"] = 679.74
    assert not feed._fetch_once(["QQQ"])[1]


def test_public_fallback_uses_matching_bar_time(monkeypatch):
    from io import BytesIO

    from quant_system.prism_core.realtime import mtm_service
    from quant_system.venues import base

    series = {"meta": {"regularMarketPrice": 102, "regularMarketTime": 1704153600, "previousClose": 100},
              "timestamp": [1704153660, 1704153720], "indicators": {"quote": [{"close": [101, None]}]}}
    monkeypatch.setattr(base, "open_url_live", lambda *a, **kw: BytesIO(json.dumps(
        {"chart": {"result": [series]}}).encode()))
    tick = mtm_service._fetch_yahoo_chart_price("QQQ")
    assert tick["price"] == 101 and tick["change_pct"] == 1
    assert tick["quote_time_ms"] == 1704153660000
    del series["timestamp"]
    assert mtm_service._fetch_yahoo_chart_price("QQQ")["quote_time_ms"] == 0


def test_overlay_crypto_realtime_mtm_long_and_short_exact_math() -> None:
    """验证加密逐仓多空持仓、账户净值、收益率与矩阵标记价随实时 WS tick 精确重算。"""
    ax_state = {
        "initial_capital_usd": 10000.0,
        "wallet_balance_usd": 9980.0,
        "peak_equity_usd": 10000.0,
        "equity_usd": 9980.0,
        "unrealized_pnl_usd": 0.0,
        "positions": {
            "BTCUSDT": {
                "side": "SHORT",
                "entry_price": 60000.0,
                "mark_price": 60000.0,
                "quantity": 0.25,
                "isolated_margin_usd": 750.0,
                "notional_usd": 15000.0,
                "r_unit_price": 500.0,
                "mfe_r": 0.0,
                "mae_r": 0.0,
                "unrealized_pnl_usd": 0.0,
                "roe_pct": 0.0,
            },
            "ETHUSDT": {
                "side": "LONG",
                "entry_price": 2000.0,
                "mark_price": 2000.0,
                "quantity": 5.0,
                "isolated_margin_usd": 1000.0,
                "notional_usd": 10000.0,
                "r_unit_price": 40.0,
                "mfe_r": 0.0,
                "mae_r": 0.0,
                "unrealized_pnl_usd": 0.0,
                "roe_pct": 0.0,
            },
        },
    }
    scan_data = {
        "rows": [
            {"symbol": "BTCUSDT", "mark_price": 60000.0, "basis_bps": 0.0},
            {"symbol": "ETHUSDT", "mark_price": 2000.0, "basis_bps": 0.0},
        ]
    }
    ws_ticks = {
        "BTCUSDT": {"symbol": "BTCUSDT", "mark_price": 59000.0, "index_price": 59050.0, "last_update_ms": int(time.time() * 1000)},
        "ETHUSDT": {"symbol": "ETHUSDT", "mark_price": 2080.0, "index_price": 2079.0, "last_update_ms": int(time.time() * 1000)},
    }

    ax_out, _, sc_out, summary = overlay_crypto_realtime_mtm(ax_state, None, scan_data, ws_ticks)
    assert ax_out is not None and sc_out is not None

    # BTC SHORT: (60000 - 59000) * 0.25 = +250.0, ROE = 250 / 750 * 100 = +33.33%, cur_r = 2.0R
    btc_pos = ax_out["positions"]["BTCUSDT"]
    assert btc_pos["mark_price"] == 59000.0
    assert btc_pos["unrealized_pnl_usd"] == 250.0
    assert btc_pos["roe_pct"] == 33.33
    assert btc_pos["mfe_r"] == 2.0

    # ETH LONG: (2080 - 2000) * 5.0 = +400.0, ROE = 400 / 1000 * 100 = +40.0%
    eth_pos = ax_out["positions"]["ETHUSDT"]
    assert eth_pos["mark_price"] == 2080.0
    assert eth_pos["unrealized_pnl_usd"] == 400.0
    assert eth_pos["roe_pct"] == 40.0

    # 汇总账户：wallet 9980 + upnl 650 = 10630.0 (+6.30%)
    assert ax_out["unrealized_pnl_usd"] == 650.0
    assert ax_out["equity_usd"] == 10630.0
    assert summary["equity_usd"] == 10630.0
    assert summary["return_pct"] == 6.3
    assert sc_out["rows"][0]["mark_price"] == 59000.0
    assert sc_out["rows"][1]["mark_price"] == 2080.0


def test_overlay_tradfi_realtime_mtm_and_feed_loop() -> None:
    """验证传统金融美股持仓市值、现价、浮盈亏与总净值秒级动态重算及后台流缓存。"""
    status_data = {
        "cash": 4000.0,
        "equity": 10000.0,
        "daily_pnl": 50.0,
        "positions": {
            "NVDA": {"quantity": 30, "avg_price": 100.0, "market_value": 3000.0},
            "SPY": {"quantity": 6, "avg_price": 500.0, "market_value": 3000.0},
        },
        "signals": {"NVDA": {"price": 100.0}},
    }
    ticks = {
        "NVDA": {"symbol": "NVDA", "price": 112.5, "change_pct": 2.5},
        "SPY": {"symbol": "SPY", "price": 505.0, "change_pct": 1.0},
    }

    st_out, summary = overlay_tradfi_realtime_mtm(status_data, None, ticks)
    assert st_out is not None
    # NVDA mv = 30 * 112.5 = 3375 (+375), SPY mv = 6 * 505 = 3030 (+30), total mv = 6405, eq = 10405 (+405 delta)
    assert st_out["positions"]["NVDA"]["last_price"] == 112.5
    assert st_out["positions"]["NVDA"]["market_value"] == 3375.0
    assert st_out["positions"]["NVDA"]["open_pnl_usd"] == 375.0
    assert st_out["equity"] == 10405.0
    assert st_out["daily_pnl"] == 455.0
    assert st_out["signals"]["NVDA"]["price"] == 112.5
    assert summary["open_pnl_usd"] == 405.0
    assert summary["open_pnl_pct"] == 6.75

    # 验证 TradFiRealtimeFeed 后台秒级刷新可工作并优雅停止
    counter = [0]

    def _fake_fetcher(syms):
        counter[0] += 1
        px = 100.0 + counter[0]
        now_ms = int(time.time() * 1000)
        return "schwab_live", {s: {"symbol": s, "price": px, "latency_ms": 12.0, "source": "schwab_live", "updated_ms": now_ms} for s in syms}

    feed = TradFiRealtimeFeed("schwab", ("NVDA", "SPY"), poll_interval_sec=1.0, quote_fetcher=_fake_fetcher)
    feed.start()
    try:
        deadline = time.time() + 3.0
        while time.time() < deadline and not feed.all_snapshots():
            time.sleep(0.05)
        snaps = feed.all_snapshots()
        assert "NVDA" in snaps and snaps["NVDA"]["price"] >= 101.0
        st = feed.status()
        assert st["connected"] is True and st["source"] == "schwab_live"
    finally:
        feed.stop()


def test_http_realtime_mtm_endpoint_both_domains(tmp_path: Path, monkeypatch) -> None:
    """端到端验证 GET /api/realtime/mtm 对 crypto 与 tradfi 双域秒级变化响应。"""
    cfg_path = tmp_path / "user_config.json"
    status_path = tmp_path / "status.json"
    ledger_path = tmp_path / "paper_ledger.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab", execution_mode="paper"), cfg_path)
    status_path.write_text(
        json.dumps({
            "cash": 5000.0,
            "equity": 10000.0,
            "daily_pnl": 0.0,
            "positions": {"AAPL": {"quantity": 25, "avg_price": 200.0, "market_value": 5000.0}},
            "signals": {"AAPL": {"price": 200.0}},
        }),
        encoding="utf-8",
    )
    ledger_path.write_text(json.dumps({"cash": 5000.0, "positions": {}}), encoding="utf-8")

    # 注入可控模拟 TradFi & Crypto feed，验证二次拉取价格变化立刻反映在 PnL 上
    px_holder = [210.0]

    class _FakeTradFiFeed:
        def status(self):
            return {"venue": "schwab", "connected": True, "source": "schwab_live", "avg_latency_ms": 18.0}

        def all_snapshots(self):
            return {"AAPL": {"symbol": "AAPL", "price": px_holder[0], "change_pct": 1.2, "updated_ms": int(time.time() * 1000)}}

    monkeypatch.setattr(
        "quant_system.prism_core.realtime.mtm_service.get_tradfi_realtime_feed",
        lambda *a, **kw: _FakeTradFiFeed(),
    )

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        status_path=status_path,
        paper_ledger_path=ledger_path,
        secrets_path=tmp_path / "sec.dpapi",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        security_audit_path=tmp_path / "audit.jsonl",
        logs_dir=tmp_path / "logs",
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        # 第一次拉取：AAPL=210 -> mv=5250, open_pnl=+250, equity=10250
        d1 = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/realtime/mtm?domain=tradfi", timeout=5).read().decode("utf-8"))
        assert d1["ok"] is True and d1["domain"] == "tradfi"
        assert d1["mtm"]["equity_usd"] == 10250.0
        assert d1["mtm"]["open_pnl_usd"] == 250.0

        # 下一秒价格变动：AAPL=216 -> mv=5400, open_pnl=+400, equity=10400
        px_holder[0] = 216.0
        d2 = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/realtime/mtm?domain=tradfi", timeout=5).read().decode("utf-8"))
        assert d2["mtm"]["equity_usd"] == 10400.0
        assert d2["mtm"]["open_pnl_usd"] == 400.0
        assert d2["mtm"]["positions"]["AAPL"]["last_price"] == 216.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_build_us_sector_heatmap_and_tradfi_mtm_sectors() -> None:
    """Verify 12 US major sector ETFs populate price, change_pct, and appear in TradFi MTM summary."""
    ticks = {
        "XLK": {"price": 240.0, "prev_close": 235.0, "source": "schwab_live", "updated_ms": 1700000000000},
        "SMH": {"price": 260.0, "change_pct": 1.85, "net_change": 4.72, "source": "schwab_live"},
        "XLE": {"price": 88.20, "prev_close": 90.0, "source": "yahoo_live"},
    }
    sectors = build_us_sector_heatmap(ticks)
    assert len(sectors) == 12
    by_sym = {s["symbol"]: s for s in sectors}
    assert set(by_sym.keys()) == {"XLK", "SMH", "XLF", "XLV", "XLY", "XLC", "XLI", "XLE", "XLP", "XLU", "XLB", "XLRE"}
    assert by_sym["XLK"]["price"] == 240.0
    assert abs(by_sym["XLK"]["change_pct"] - 2.13) < 0.05
    assert by_sym["XLK"]["net_change"] == 5.0
    assert by_sym["SMH"]["change_pct"] == 1.85
    assert by_sym["XLE"]["change_pct"] == -2.0

    _, summary = overlay_tradfi_realtime_mtm({"positions": {}, "cash": 10000.0}, {"cash": 10000.0}, ticks)
    assert "sectors" in summary and len(summary["sectors"]) == 12
    assert "indices" in summary and len(summary["indices"]) == 3
