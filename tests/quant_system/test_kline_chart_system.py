"""传统金融美股 & 加密货币衍生品专业 K 线图系统全栈专项测试。"""

from __future__ import annotations

import json
import subprocess
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard.kline_service import fetch_market_klines, resample_bars
from quant_system.dashboard.server import create_server
from quant_system.data.bars import Bar
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def _make_bars(symbol: str, count: int = 60, step_minutes: int = 1, base_px: float = 100.0) -> list[Bar]:
    t0 = datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc)
    out: list[Bar] = []
    px = base_px
    for i in range(count):
        px += 0.25 if (i % 3 != 0) else -0.15
        out.append(
            Bar(
                symbol=symbol,
                timestamp=t0 + timedelta(minutes=step_minutes * i),
                open=round(px - 0.1, 4),
                high=round(px + 0.4, 4),
                low=round(px - 0.3, 4),
                close=round(px, 4),
                volume=1000.0 + i * 10.0,
            )
        )
    return out


def test_resample_bars_aggregates_1m_to_5m_15m_and_daily_to_1w() -> None:
    """美股 1m 原始分钟线须严格按因果时间桶聚合为 5m / 15m，日线可聚合为 1w。"""
    bars_1m = _make_bars("NVDA", count=30, step_minutes=1, base_px=140.0)
    c_5m = resample_bars(bars_1m, "5m")
    c_15m = resample_bars(bars_1m, "15m")
    assert len(c_5m) == 6
    assert len(c_15m) == 2
    assert c_5m[0]["o"] == pytest.approx(bars_1m[0].open, abs=1e-4)
    assert c_5m[0]["c"] == pytest.approx(bars_1m[4].close, abs=1e-4)
    assert c_5m[0]["v"] == pytest.approx(sum(b.volume for b in bars_1m[:5]), abs=1e-2)

    bars_1d = _make_bars("SPY", count=70, step_minutes=1440, base_px=600.0)
    c_1w = resample_bars(bars_1d, "1w")
    c_1mo = resample_bars(bars_1d, "1mo")
    assert len(c_1w) >= 10
    assert len(c_1mo) >= 3


def test_fetch_crypto_klines_with_alpha_x_position_and_trade_overlays(tmp_path: Path) -> None:
    """加密 K 线接口须返回多周期 OHLCV，并叠画 Alpha-X 活跃持仓 Entry/BE/TP/LIQ 线与历史平仓箭头。"""
    cfg_p = tmp_path / "user_config.json"
    st_p = tmp_path / "alpha_x_state.json"
    save_runtime_config(UserRuntimeConfig(venue="binance", crypto_exec_mode="usdm_futures"), cfg_p)

    fsm = ConvexityExecutionFSM(venue_id="binance", state_path=st_p, initial_capital_usd=10_000.0)
    fsm.state["positions"]["ETHUSDT"] = {
        "symbol": "ETHUSDT",
        "side": "LONG",
        "leverage": 6,
        "quantity": 2.0,
        "entry_price": 2450.0,
        "server_stop_price": 2454.5,
        "take_profit_price": 2580.0,
        "liquidation_price": 2080.0,
        "breakeven_armed": True,
        "partial_tp_taken": False,
        "unrealized_pnl_usd": 45.2,
        "roe_pct": 5.5,
        "opened_utc": "2026-12-01T15:00:00+00:00",
    }
    fsm.state["closed_trades"].append(
        {
            "symbol": "ETHUSDT",
            "side": "SHORT",
            "exit_price": 2410.0,
            "pnl_usd": 82.5,
            "closed_utc": "2026-12-01T14:45:00+00:00",
        }
    )
    fsm.save()

    class _FakeAdapter:
        def klines(self, symbol: str, *, interval: str = "15m", limit: int = 180, closed_only: bool = False) -> list[Bar]:
            assert closed_only is False
            return _make_bars(symbol, count=40, step_minutes=15, base_px=2440.0)

    out = fetch_market_klines(
        market="crypto",
        symbol="ETHUSDT",
        interval="15m",
        venue="binance",
        limit=40,
        runtime_config_path=cfg_p,
        crypto_state_path=st_p,
        adapter_override=_FakeAdapter(),
        bypass_cache=True,
    )
    assert out["ok"] is True
    assert out["source"] == "binance_futures_live"
    assert len(out["candles"]) == 40
    pos = out["overlays"]["position"]
    assert pos is not None
    assert pos["side"] == "LONG"
    assert pos["leverage"] == 6
    assert pos["stop_label"] == "BE"
    assert pos["entry"] == 2450.0
    assert pos["liq"] == 2080.0
    assert len(out["overlays"]["markers"]) == 2


def test_fetch_tradfi_klines_falls_back_to_yahoo_and_overlays_fills(tmp_path: Path) -> None:
    """无嘉信密钥或券商异常时，美股 K 线须平滑回退至 Yahoo Chart 并叠画美股持仓与买卖点。"""
    cfg_p = tmp_path / "user_config.json"
    led_p = tmp_path / "paper_ledger.json"
    ast_p = tmp_path / "alpha_state.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    led_p.write_text(
        json.dumps(
            {
                "positions": {"NVDA": {"quantity": 10.0, "avg_cost": 138.0}},
                "fills": [
                    {
                        "symbol": "NVDA",
                        "side": "BUY",
                        "quantity": 10.0,
                        "price": 138.0,
                        "timestamp": "2026-12-01T15:00:00+00:00",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    ast_p.write_text(
        json.dumps({"positions": {"NVDA": {"stop_price": 132.5, "target_price": 152.0}}}),
        encoding="utf-8",
    )

    class _BrokenEquityClient:
        def minute_bars(self, *args: Any, **kwargs: Any) -> list[Bar]:
            raise RuntimeError("no schwab token")

    yahoo_payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [1764600000 + i * 900 for i in range(35)],
                    "indicators": {
                        "quote": [
                            {
                                "open": [138.0 + i * 0.1 for i in range(35)],
                                "high": [138.8 + i * 0.1 for i in range(35)],
                                "low": [137.5 + i * 0.1 for i in range(35)],
                                "close": [138.4 + i * 0.1 for i in range(35)],
                                "volume": [50000 + i * 500 for i in range(35)],
                            }
                        ]
                    },
                }
            ]
        }
    }

    out = fetch_market_klines(
        market="tradfi",
        symbol="NVDA",
        interval="15m",
        venue="schwab",
        limit=35,
        runtime_config_path=cfg_p,
        paper_ledger_path=led_p,
        alpha_state_path=ast_p,
        equity_client_override=_BrokenEquityClient(),
        yahoo_http_get=lambda url, timeout: json.dumps(yahoo_payload).encode("utf-8"),
        bypass_cache=True,
    )
    assert out["ok"] is True
    assert out["source"] == "yahoo_chart_fallback"
    assert len(out["candles"]) == 35
    pos = out["overlays"]["position"]
    assert pos is not None
    assert pos["entry"] == 138.0
    assert pos["stop"] == 132.5
    assert pos["tp"] == 152.0
    assert pos["unrealized_pnl_usd"] > 0
    assert len(out["overlays"]["markers"]) == 1


def test_http_market_klines_route_static_asset_and_symbol_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 /api/market/klines 路由、非法 symbol 返回 400 以及 /static/kline_chart.js 可访问。"""
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_p)

    monkeypatch.setattr(
        "quant_system.dashboard.kline_service.fetch_market_klines",
        lambda **kwargs: (
            {"ok": False, "error": "非法的标的代码", "candles": []}
            if "BAD!" in str(kwargs.get("symbol") or "")
            else {
                "ok": True,
                "market": kwargs.get("market"),
                "symbol": kwargs.get("symbol"),
                "interval": kwargs.get("interval"),
                "candles": [{"t": 1764600000, "o": 100, "h": 102, "l": 99, "c": 101, "v": 10}],
                "overlays": {"position": None, "markers": []},
            }
        ),
    )

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        enable_background_feeds=False,
    )
    try:
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        port = srv.server_address[1]
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        # 1) 静态脚本 /static/kline_chart.js 正常加载
        with opener.open(f"http://127.0.0.1:{port}/static/kline_chart.js", timeout=5) as r_js:
            assert r_js.status == 200
            assert "PrismKlineChart" in r_js.read().decode("utf-8")

        # 2) 合法 K 线请求返回 200
        with opener.open(f"http://127.0.0.1:{port}/api/market/klines?market=crypto&symbol=BTCUSDT&interval=15m", timeout=5) as r_ok:
            data = json.loads(r_ok.read().decode("utf-8"))
            assert data["ok"] is True
            assert data["symbol"] == "BTCUSDT"

        # 3) 非法注入 symbol 返回 400
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            opener.open(f"http://127.0.0.1:{port}/api/market/klines?market=crypto&symbol=BAD!SYM&interval=15m", timeout=5)
        assert exc_info.value.code == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_kline_chart_js_syntax_and_indicator_math_in_node() -> None:
    """使用 Node 实测 kline_chart.js 零语法错误且 EMA/BOLL/VWAP/MACD/RSI 计算正确。"""
    js_path = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard" / "kline_chart.js"
    chk = subprocess.run(["node", "--check", str(js_path)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, f"kline_chart.js syntax error: {chk.stderr}"

    probe = (
        "global.window = {};\n"
        "global.document = { addEventListener: () => {}, documentElement: { getAttribute: () => 'dark' } };\n"
        + js_path.read_text(encoding="utf-8")
        + r"""
const ind = global.window.PrismKlineIndicators;
const closes = Array.from({length: 60}, (_, i) => 100 + i * 0.5);
const candles = closes.map((c, i) => ({ t: 1764600000 + i * 900, o: c - 0.2, h: c + 0.4, l: c - 0.4, c, v: 1000 }));
const ema = ind.calcEMA(closes, 9);
const boll = ind.calcBOLL(closes, 20, 2);
const vwap = ind.calcVWAP(candles);
const macd = ind.calcMACD(closes, 12, 26, 9);
const rsi = ind.calcRSI(closes, 14);
if (!(ema[59] > ema[0])) process.exit(2);
if (!(boll.upper[59] > boll.mid[59] && boll.mid[59] > boll.lower[59])) process.exit(3);
if (!(vwap[59] > 100 && vwap[59] < closes[59])) process.exit(4);
if (!(macd.dif[59] > 0)) process.exit(5);
if (!(rsi[59] >= 95)) process.exit(6);
console.log('KLINE_INDICATORS_OK');
"""
    )
    res = subprocess.run(["node", "-"], input=probe, capture_output=True, text=True, encoding="utf-8", check=False)
    assert res.returncode == 0, f"Node indicator check failed: {res.stdout} {res.stderr}"
    assert "KLINE_INDICATORS_OK" in res.stdout


def test_crypto_klines_fallback_on_http_451_to_binance_vision_and_tradfi_mirror(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """原所遭遇 HTTP 451 地域拦截时，加密主力币须回退 binance_vision_live，映射美股永续须回退 tradfi_perp_mirror。"""
    cfg_p = tmp_path / "user_config.json"
    st_p = tmp_path / "alpha_x_state.json"
    save_runtime_config(UserRuntimeConfig(venue="binance", crypto_exec_mode="usdm_futures"), cfg_p)

    class _GeoBlockedAdapter:
        def klines(self, *args: Any, **kwargs: Any) -> list[Bar]:
            raise RuntimeError("HTTP Error 451: Unavailable For Legal Reasons")

    monkeypatch.setattr(
        "quant_system.venues.perps.registry.get_omni_adapter",
        lambda venue, secrets_path=None: _GeoBlockedAdapter(),
    )

    def _fake_vision(symbol: str, interval: str, limit: int, **kwargs: Any) -> list[dict[str, Any]]:
        if symbol == "BTCUSDT":
            return [
                {"t": 1764600000 + i * 900, "o": 90000.0 + i, "h": 90100.0 + i, "l": 89900.0 + i, "c": 90050.0 + i, "v": 120.0}
                for i in range(40)
            ]
        raise RuntimeError("Invalid symbol on spot mirror")

    monkeypatch.setattr("quant_system.dashboard.kline_service._fetch_binance_vision_klines", _fake_vision)

    # 1) BTCUSDT 回退到 binance_vision_live
    out_btc = fetch_market_klines(
        market="crypto",
        symbol="BTCUSDT",
        interval="15m",
        venue="binance",
        limit=40,
        runtime_config_path=cfg_p,
        crypto_state_path=st_p,
        bypass_cache=True,
    )
    assert out_btc["ok"] is True
    assert out_btc["source"] == "binance_vision_live"
    assert len(out_btc["candles"]) == 40

    # 2) AAPLUSDT 映射永续在 binance_vision 无现货币对时，回退到 tradfi_perp_mirror（Yahoo AAPL 标的）
    yahoo_aapl = {
        "chart": {
            "result": [
                {
                    "timestamp": [1764600000 + i * 900 for i in range(32)],
                    "indicators": {
                        "quote": [
                            {
                                "open": [240.0 + i * 0.1 for i in range(32)],
                                "high": [240.5 + i * 0.1 for i in range(32)],
                                "low": [239.5 + i * 0.1 for i in range(32)],
                                "close": [240.2 + i * 0.1 for i in range(32)],
                                "volume": [10000 + i * 100 for i in range(32)],
                            }
                        ]
                    },
                }
            ]
        }
    }
    out_aapl = fetch_market_klines(
        market="crypto",
        symbol="AAPLUSDT",
        interval="15m",
        venue="binance",
        limit=32,
        runtime_config_path=cfg_p,
        crypto_state_path=st_p,
        yahoo_http_get=lambda url, timeout: json.dumps(yahoo_aapl).encode("utf-8"),
        bypass_cache=True,
    )
    assert out_aapl["ok"] is True
    assert out_aapl["source"] == "tradfi_perp_mirror"
    assert len(out_aapl["candles"]) == 32


def test_tradfi_klines_calls_schwab_client_without_invalid_kwargs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """严防回归：调用 SchwabClient() 须无非法 secrets_path 传参，成功时直接走 schwab_broker_live。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    class _StrictSchwabClient:
        def __init__(self) -> None:
            pass

        def minute_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
            assert (end - start).days <= 10
            return _make_bars(symbol, count=45, step_minutes=1, base_px=730.0)

    monkeypatch.setattr("quant_system.broker.schwab_client.SchwabClient", _StrictSchwabClient)
    out = fetch_market_klines(
        market="tradfi",
        symbol="SPY",
        interval="15m",
        venue="schwab",
        limit=40,
        runtime_config_path=cfg_p,
        bypass_cache=True,
    )
    assert out["ok"] is True
    assert out["source"] == "schwab_broker_live"
    assert len(out["candles"]) == 3


def test_custom_kline_parser_supports_4_json_formats_and_ssrf_guard(tmp_path: Path) -> None:
    """自定义 K 线解析器须自动兼容 4 种主流 JSON 格式，并严格拦截 SSRF 与明文外网 HTTP。"""
    from quant_system.dashboard.kline_service import _parse_custom_kline_payload
    from quant_system.settings_service import validate_custom_kline_url

    # 1) 标准对象数组 + candles 包裹
    c1 = _parse_custom_kline_payload(
        {"candles": [{"time": 1764600000, "open": 10, "high": 12, "low": 9, "close": 11, "volume": 500}]},
        fmt="auto",
    )
    assert len(c1) == 1 and c1[0]["c"] == 11.0

    # 2) Binance 二维数组
    c2 = _parse_custom_kline_payload(
        [[1764600000000, "100.0", "105.0", "98.0", "103.5", "42.1"]],
        fmt="auto",
    )
    assert len(c2) == 1 and c2[0]["c"] == 103.5 and c2[0]["t"] == 1764600000

    # 3) TradingView UDF 列式
    c3 = _parse_custom_kline_payload(
        {"s": "ok", "t": [1764600000, 1764600900], "o": [50, 51], "h": [52, 53], "l": [49, 50], "c": [51, 52.5], "v": [100, 200]},
        fmt="auto",
    )
    assert len(c3) == 2 and c3[-1]["c"] == 52.5

    # 4) Twelve Data 倒序 values 自动升序重排
    c4 = _parse_custom_kline_payload(
        {
            "values": [
                {"datetime": "2026-12-01T15:15:00+00:00", "open": "201", "high": "204", "low": "200", "close": "203", "volume": "90"},
                {"datetime": "2026-12-01T15:00:00+00:00", "open": "199", "high": "202", "low": "198", "close": "201", "volume": "80"},
            ]
        },
        fmt="auto",
    )
    assert len(c4) == 2 and c4[0]["c"] == 201.0 and c4[1]["c"] == 203.0

    # 5) SSRF & 协议护栏
    assert validate_custom_kline_url("https://api.example.com/klines?symbol={symbol}")[0] is True
    assert validate_custom_kline_url("http://127.0.0.1:9000/klines")[0] is True
    assert validate_custom_kline_url("http://169.254.169.254/latest/meta-data")[0] is False
    assert validate_custom_kline_url("http://public.example.com/klines")[0] is False
    assert validate_custom_kline_url("file:///etc/passwd")[0] is False


def test_kline_source_settings_persistence_and_test_endpoint(tmp_path: Path) -> None:
    """验证设置持久化、自定义源密钥加密托管及 POST /api/test-kline-source 实机端到端拉取。"""
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from quant_system.settings_service import apply_settings_update, build_settings_snapshot

    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    # 1) 启动一个本地回环自定义行情源（检验自定义 Header 鉴权 + URL 模板占位符）
    seen_auth: list[str] = []

    class _MockCustomFeed(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            seen_auth.append(self.headers.get("X-API-Key", ""))
            payload = {
                "candles": [
                    {
                        "t": 1764600000 + i * 900,
                        "o": 500.0 + i,
                        "h": 502.0 + i,
                        "l": 499.0 + i,
                        "c": 501.5 + i,
                        "v": 1000.0 + i * 5,
                    }
                    for i in range(35)
                ]
            }
            raw = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

    feed_srv = HTTPServer(("127.0.0.1", 0), _MockCustomFeed)
    feed_port = feed_srv.server_address[1]
    threading.Thread(target=feed_srv.serve_forever, daemon=True).start()

    custom_tpl = f"http://127.0.0.1:{feed_port}/v1/bars?sym={{symbol}}&tf={{interval}}&n={{limit}}"
    try:
        # 2) 保存设置 + 加密托管 API Key
        snap = apply_settings_update(
            {
                "config": {
                    "tradfi_kline_source": "custom",
                    "kline_fallback_enabled": False,
                    "tradfi_kline_custom_url": custom_tpl,
                    "tradfi_kline_custom_format": "ohlcv_json",
                    "tradfi_kline_custom_auth_header": "X-API-Key",
                },
                "secrets": {"kline_tradfi_api_key": "demo_kline_secret_987654"},
            },
            config_path=cfg_p,
            secrets_path=sec_p,
        )
        assert snap["config"]["tradfi_kline_source"] == "custom"
        assert snap["config"]["kline_fallback_enabled"] is False
        assert snap["kline_sources"]["tradfi_api_key"]["configured"] is True
        assert "demo_kline_secret_987654" not in cfg_p.read_text(encoding="utf-8")

        # 3) 通过看板 HTTP 端点验证 /api/market/klines 与 POST /api/test-kline-source
        dash_srv = create_server(
            host="127.0.0.1",
            port=0,
            runtime_config_path=cfg_p,
            secrets_path=sec_p,
            enable_background_feeds=False,
        )
        try:
            threading.Thread(target=dash_srv.serve_forever, daemon=True).start()
            dport = dash_srv.server_address[1]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            with opener.open(f"http://127.0.0.1:{dport}/api/market/klines?market=tradfi&symbol=NVDA&interval=15m", timeout=5) as r1:
                d1 = json.loads(r1.read().decode("utf-8"))
                assert d1["ok"] is True
                assert d1["source"] == "custom_kline_live"
                assert len(d1["candles"]) == 35
                assert seen_auth and seen_auth[-1] == "demo_kline_secret_987654"

            # POST /api/test-kline-source（携带同源 Origin + X-PrismQuant-Token）
            csrf = dash_srv.csrf_token
            post_hdrs = {
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{dport}",
                "X-PrismQuant-Token": csrf,
            }
            req_ok = urllib.request.Request(
                f"http://127.0.0.1:{dport}/api/test-kline-source",
                data=json.dumps({
                    "market": "tradfi",
                    "source": "custom",
                    "custom_url": custom_tpl,
                    "custom_format": "auto",
                    "custom_auth_header": "X-API-Key",
                    "symbol": "SPY",
                    "interval": "15m",
                }).encode("utf-8"),
                headers=post_hdrs,
                method="POST",
            )
            with opener.open(req_ok, timeout=5) as r2:
                d2 = json.loads(r2.read().decode("utf-8"))
                assert d2["ok"] is True
                assert d2["source"] == "custom_kline_live"
                assert d2["count"] == 35

            # 非法外网明文 http 须返回 400 SSRF/安全拦截
            req_bad = urllib.request.Request(
                f"http://127.0.0.1:{dport}/api/test-kline-source",
                data=json.dumps({
                    "market": "tradfi",
                    "source": "custom",
                    "custom_url": "http://169.254.169.254/latest",
                }).encode("utf-8"),
                headers=post_hdrs,
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as exc_bad:
                opener.open(req_bad, timeout=5)
            assert exc_bad.value.code == 400
        finally:
            dash_srv.shutdown()
            dash_srv.server_close()

        # 4) 清理密钥回读验证
        snap2 = apply_settings_update({"clear_secrets": ["kline_tradfi_api_key"]}, config_path=cfg_p, secrets_path=sec_p)
        assert snap2["kline_sources"]["tradfi_api_key"]["configured"] is False
        assert build_settings_snapshot(config_path=cfg_p, secrets_path=sec_p)["kline_sources"]["tradfi_api_key"]["configured"] is False
    finally:
        feed_srv.shutdown()
        feed_srv.server_close()


def test_schwab_intraday_filters_closed_prints_before_resampling(tmp_path: Path) -> None:
    cfg = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab", us_session_mode="23h"), cfg)
    # 圣诞前半日市尾盘、周日异常记录、维护窗、周一交易日的夜盘首笔。
    times = ["12-24 21:59", "12-27 10:42", "12-28 01:59", "12-28 02:00"]
    rows = [
        Bar(symbol="QQQ", timestamp=datetime.fromisoformat(f"2026-{stamp}+00:00"),
            open=px, high=px, low=px, close=px, volume=3)
        for stamp, px in zip(times, [679.74, 678.48, 690.0, 675.37])
    ]
    days = []

    class Client:
        def minute_bars(self, symbol, start, end, **kwargs):
            days.append((end - start).days)
            return rows

    for interval in ("1m", "4h"):
        result = fetch_market_klines(market="tradfi", symbol="QQQ", interval=interval, limit=1000,
                                      runtime_config_path=cfg, equity_client_override=Client(),
                                      source_override="schwab", fallback_override=False, bypass_cache=True)
        assert [(c["h"], c["l"], c["v"]) for c in result["candles"]] == [
            (679.74, 679.74, 3), (675.37, 675.37, 3),
        ]
    assert 5 <= days[0] <= 10


def test_tradfi_intraday_klines_enable_extended_hours_by_session_mode(tmp_path: Path) -> None:
    """美股分钟级 K 线在 23h/extended 模式下自动透传 extended_hours=True，regular 模式保持 False。"""
    cfg_23h = tmp_path / "cfg_23h.json"
    cfg_reg = tmp_path / "cfg_reg.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab", us_session_mode="23h"), cfg_23h)
    save_runtime_config(UserRuntimeConfig(venue="schwab", us_session_mode="regular"), cfg_reg)

    recorded_flags: list[bool] = []
    base_ts = datetime(2026, 12, 8, 9, 30, tzinfo=timezone.utc)

    class _FakeEqClient:
        def minute_bars(self, symbol: str, start: datetime, end: datetime, *, need_extended_hours: bool = False) -> list[Bar]:
            recorded_flags.append(bool(need_extended_hours))
            return [
                Bar(
                    symbol=symbol,
                    timestamp=base_ts + timedelta(minutes=i),
                    open=133.0 + i * 0.1,
                    high=133.2 + i * 0.1,
                    low=132.9 + i * 0.1,
                    close=133.1 + i * 0.1,
                    volume=1000.0,
                )
                for i in range(10)
            ]

    out_23h = fetch_market_klines(
        market="tradfi",
        symbol="NVDA",
        interval="1m",
        limit=30,
        runtime_config_path=cfg_23h,
        equity_client_override=_FakeEqClient(),
        bypass_cache=True,
    )
    assert out_23h["ok"] is True
    assert recorded_flags == [True]

    out_reg = fetch_market_klines(
        market="tradfi",
        symbol="NVDA",
        interval="1m",
        limit=30,
        runtime_config_path=cfg_reg,
        equity_client_override=_FakeEqClient(),
        bypass_cache=True,
    )
    assert out_reg["ok"] is True
    assert recorded_flags == [True, False]

    yahoo_urls: list[str] = []

    def _fake_yahoo(url: str, timeout: float) -> bytes:
        yahoo_urls.append(url)
        return json.dumps({
            "chart": {
                "result": [{
                    "timestamp": [1796720000 + i * 60 for i in range(5)],
                    "indicators": {
                        "quote": [{
                            "open": [133.0] * 5,
                            "high": [133.5] * 5,
                            "low": [132.8] * 5,
                            "close": [133.4] * 5,
                            "volume": [500] * 5,
                        }]
                    },
                }]
            }
        }).encode("utf-8")

    out_y = fetch_market_klines(
        market="tradfi",
        symbol="NVDA",
        interval="1m",
        limit=30,
        runtime_config_path=cfg_23h,
        source_override="yahoo",
        yahoo_http_get=_fake_yahoo,
        bypass_cache=True,
    )
    assert out_y["ok"] is True
    assert yahoo_urls and "includePrePost=true" in yahoo_urls[0]


def test_tradfi_4h_yahoo_primary_and_fallback_resample_to_4h_spacing(tmp_path: Path) -> None:
    """美股 4h 走 Yahoo（无论主选 yahoo 还是券商异常回退 yahoo）均须将 60m 聚合为真实 14400s 4h K 线。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    # 2026-12-01 00:00:00 UTC 对齐 14400s 边界，共 48 根 1h -> 精确聚合为 12 根 4h
    base_ts = int(datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc).timestamp())
    yahoo_60m = {
        "chart": {
            "result": [
                {
                    "timestamp": [base_ts + i * 3600 for i in range(48)],
                    "indicators": {
                        "quote": [
                            {
                                "open": [200.0 + i * 0.5 for i in range(48)],
                                "high": [201.0 + i * 0.5 for i in range(48)],
                                "low": [199.5 + i * 0.5 for i in range(48)],
                                "close": [200.4 + i * 0.5 for i in range(48)],
                                "volume": [1000.0] * 48,
                            }
                        ]
                    },
                }
            ]
        }
    }
    raw_bytes = json.dumps(yahoo_60m).encode("utf-8")

    # 1) 主源直选 yahoo
    out_primary = fetch_market_klines(
        market="tradfi",
        symbol="AAPL",
        interval="4h",
        limit=30,
        runtime_config_path=cfg_p,
        source_override="yahoo",
        yahoo_http_get=lambda url, timeout: raw_bytes,
        bypass_cache=True,
    )
    assert out_primary["ok"] is True
    assert out_primary["interval"] == "4h"
    assert out_primary["source"] == "yahoo_chart_fallback"
    c1 = out_primary["candles"]
    assert len(c1) == 12
    assert all(c1[i + 1]["t"] - c1[i]["t"] == 14400 for i in range(len(c1) - 1))
    assert c1[0]["v"] == pytest.approx(4000.0, abs=1e-2)

    # 2) 券商异常触发 Yahoo 热回退
    class _BrokenEquityClient:
        def intraday_bars(self, *args: Any, **kwargs: Any) -> list[Bar]:
            raise RuntimeError("schwab unavailable")

        def minute_bars(self, *args: Any, **kwargs: Any) -> list[Bar]:
            raise RuntimeError("schwab unavailable")

    out_fallback = fetch_market_klines(
        market="tradfi",
        symbol="AAPL",
        interval="4h",
        limit=30,
        runtime_config_path=cfg_p,
        source_override="auto",
        equity_client_override=_BrokenEquityClient(),
        yahoo_http_get=lambda url, timeout: raw_bytes,
        bypass_cache=True,
    )
    assert out_fallback["ok"] is True
    assert out_fallback["interval"] == "4h"
    assert out_fallback["source"] == "yahoo_chart_fallback"
    c2 = out_fallback["candles"]
    assert len(c2) == 12
    assert all(c2[i + 1]["t"] - c2[i]["t"] == 14400 for i in range(len(c2) - 1))


def test_30m_interval_supported_without_silent_downgrade(tmp_path: Path) -> None:
    """加密与美股的 30m 周期均须原生保留 interval='30m'，不得静默降级为 15m 或 1d。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_p)

    seen_crypto_iv: list[str] = []

    class _FakeCryptoAdapter:
        def klines(self, symbol: str, *, interval: str = "15m", limit: int = 180, closed_only: bool = False) -> list[Bar]:
            seen_crypto_iv.append(interval)
            return _make_bars(symbol, count=36, step_minutes=30, base_px=65000.0)

    out_c = fetch_market_klines(
        market="crypto",
        symbol="BTCUSDT",
        interval="30m",
        limit=36,
        runtime_config_path=cfg_p,
        adapter_override=_FakeCryptoAdapter(),
        bypass_cache=True,
    )
    assert out_c["ok"] is True
    assert out_c["interval"] == "30m"
    assert seen_crypto_iv == ["30m"]

    seen_yahoo_urls: list[str] = []
    base_ts = int(datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc).timestamp())

    def _fake_yahoo_30m(url: str, timeout: float) -> bytes:
        seen_yahoo_urls.append(url)
        return json.dumps({
            "chart": {
                "result": [{
                    "timestamp": [base_ts + i * 1800 for i in range(32)],
                    "indicators": {
                        "quote": [{
                            "open": [500.0 + i * 0.2 for i in range(32)],
                            "high": [501.0 + i * 0.2 for i in range(32)],
                            "low": [499.0 + i * 0.2 for i in range(32)],
                            "close": [500.5 + i * 0.2 for i in range(32)],
                            "volume": [2000.0] * 32,
                        }]
                    },
                }]
            }
        }).encode("utf-8")

    out_t = fetch_market_klines(
        market="tradfi",
        symbol="SPY",
        interval="30m",
        limit=32,
        runtime_config_path=cfg_p,
        source_override="yahoo",
        yahoo_http_get=_fake_yahoo_30m,
        bypass_cache=True,
    )
    assert out_t["ok"] is True
    assert out_t["interval"] == "30m"
    assert seen_yahoo_urls and "interval=30m" in seen_yahoo_urls[0]

    bars_15m = _make_bars("SPY", count=20, step_minutes=15, base_px=500.0)
    c_30m = resample_bars(bars_15m, "30m")
    assert len(c_30m) == 10
    assert all(c_30m[i + 1]["t"] - c_30m[i]["t"] == 1800 for i in range(len(c_30m) - 1))


def test_kline_hmm_overlay_passes_real_market_calendar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """fetch_market_klines 与 compute_kline_regime_overlay 须将真实 market ('tradfi'/'crypto') 透传给 HMM 拟合引擎。"""
    import quant_system.research_os.service as ros_service

    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    recorded_markets: list[tuple[str, str]] = []
    orig_fit = ros_service.fit_hmm_regimes

    def _spy_fit(candles: Any, *, interval: str = "15m", market: str = "crypto", **kwargs: Any) -> dict[str, Any]:
        recorded_markets.append((interval, market))
        return orig_fit(candles, interval=interval, market=market, **kwargs)

    monkeypatch.setattr(ros_service, "fit_hmm_regimes", _spy_fit)

    base_ts = int(datetime(2026, 12, 1, 14, 30, tzinfo=timezone.utc).timestamp())
    yahoo_35 = json.dumps({
        "chart": {
            "result": [{
                "timestamp": [base_ts + i * 900 for i in range(36)],
                "indicators": {
                    "quote": [{
                        "open": [120.0 + (i % 5) * 0.4 + i * 0.1 for i in range(36)],
                        "high": [121.0 + (i % 5) * 0.4 + i * 0.1 for i in range(36)],
                        "low": [119.0 + (i % 5) * 0.4 + i * 0.1 for i in range(36)],
                        "close": [120.5 + (i % 5) * 0.4 + i * 0.1 for i in range(36)],
                        "volume": [10000.0 + i * 50 for i in range(36)],
                    }]
                },
            }]
        }
    }).encode("utf-8")

    out_tradfi = fetch_market_klines(
        market="tradfi",
        symbol="NVDA",
        interval="15m",
        limit=36,
        runtime_config_path=cfg_p,
        source_override="yahoo",
        yahoo_http_get=lambda url, timeout: yahoo_35,
        bypass_cache=True,
    )
    assert out_tradfi["ok"] is True
    assert out_tradfi["overlays"]["hmm_regime"]["ok"] is True
    assert ("15m", "tradfi") in recorded_markets

    # 同一批蜡烛以 crypto 市场调用时，须独立使用 crypto 365 日历拟合而非命中 tradfi 缓存
    ov_crypto = ros_service.compute_kline_regime_overlay(out_tradfi["candles"], interval="15m", market="crypto")
    assert ov_crypto["ok"] is True
    assert ("15m", "crypto") in recorded_markets


