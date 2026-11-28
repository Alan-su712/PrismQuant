"""PrismQuant v2.1 回归测试：预测市场中文化/去假Edge、全策略实盘解锁、双保险实盘总开关与零依赖秒级 WebSocket 实时流。"""

from __future__ import annotations

import json
import struct
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.dashboard.server import create_server
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.prediction.superforecaster import evaluate_prediction_market, translate_market_question_zh
from quant_system.prism_core.realtime.ws_stream import (
    LiveMicroTick,
    build_ws_client_frame,
    ingest_exchange_message,
    parse_ws_server_frame,
)
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config


def test_prediction_near_term_filter_dedup_and_no_fake_longshot_edge() -> None:
    """Polymarket 默认优先 60 天内事件、多候选人事件去重、中文摘要翻译，且不再给 4% 冷门候选人造假 BET_YES。"""
    now = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)
    near_end = (now + timedelta(days=14)).isoformat()
    far_end = (now + timedelta(days=710)).isoformat()

    mock_events = [
        {
            "slug": "2028-us-election",
            "title": "2028 US Presidential Election Winner",
            "category": "Politics",
            "endDate": far_end,
            "markets": [
                {
                    "id": f"cand-{i}",
                    "question": f"Will Candidate {i} win the 2028 US Presidential Election?",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": [str(0.045 + i * 0.01), str(0.955 - i * 0.01)],
                    "volumeNum": 15000000,
                    "liquidityNum": 300000,
                    "endDate": far_end,
                }
                for i in range(6)
            ],
        },
        {
            "slug": "btc-100k-dec",
            "title": "Will Bitcoin reach $100,000 before December 31?",
            "category": "Crypto",
            "endDate": near_end,
            "markets": [
                {
                    "id": "btc-100k",
                    "question": "Will Bitcoin reach $100,000 before December 31?",
                    "outcomes": ["Yes", "No"],
                    "outcomePrices": ["0.52", "0.48"],
                    "volumeNum": 850000,
                    "liquidityNum": 120000,
                    "endDate": near_end,
                }
            ],
        },
    ]

    pc = PolymarketClient(transport=lambda m, u, h, b, t: mock_events)
    near_rows = pc.fetch_active_markets(limit=10, max_days_to_expiry=60.0, max_per_event=2, now=now)
    # 近期事件必须排第一，且多候选人远期事件最多只保留 2 个领跑项而非 6 个刷屏
    assert near_rows[0]["market_id"] == "btc-100k"
    assert near_rows[0]["horizon_tag"] == "NEAR_TERM"
    cand_rows = [r for r in near_rows if r["market_id"].startswith("cand-")]
    assert len(cand_rows) == 2

    # 中文翻译可读
    q_zh, sum_zh = translate_market_question_zh(near_rows[0])
    assert "比特币" in q_zh
    assert "结算" in sum_zh

    # 多候选人冷门 (5%) 不再无脑生成 46% 先验和假 BET_YES
    cold_cand = {
        "market_id": "cold-1",
        "question": "Will Candidate 0 win the 2028 US Presidential Election?",
        "market_prob_yes": 0.045,
        "market_prob_no": 0.955,
        "spread_prob": 0.01,
        "days_to_expiry": 710.0,
        "liquidity_usd": 300000.0,
        "is_multi_outcome": True,
        "sibling_count": 10,
    }
    ev = evaluate_prediction_market(cold_cand, use_llm=False)
    assert ev["action"] == "PASS"
    assert ev["blind_prior_yes"] <= 0.15
    assert "美国总统大选" in ev["question_zh"]


def test_ws_frame_codec_and_three_exchange_realtime_ingest() -> None:
    """验证零依赖 RFC 6455 帧编解码与 Binance / Bybit / OKX 逐笔实时盘口 + 15 秒 CVD 聚合。"""
    # 客户端掩码帧
    cli_frame = build_ws_client_frame('{"op":"ping"}')
    assert (cli_frame[0] & 0x0F) == 0x1
    assert (cli_frame[1] & 0x80) == 0x80

    # 服务端未掩码帧解析
    body = b'{"e":"bookTicker","s":"SOLUSDT","b":"180.1","a":"180.2"}'
    srv_frame = bytearray(bytes([0x81, len(body)]) + body)
    parsed = parse_ws_server_frame(srv_frame)
    assert parsed is not None
    assert parsed[0] == 0x1
    assert parsed[1] == body
    assert len(srv_frame) == 0

    # Binance bookTicker + aggTrade -> 15s CVD
    ticks: dict[str, LiveMicroTick] = {}
    win: dict[str, Any] = {}
    t_now = 1_764_250_000_000
    ingest_exchange_message("binance", {"data": {"e": "bookTicker", "s": "SOLUSDT", "b": "180.0", "a": "180.1", "E": t_now - 120}}, ticks, win, now_ms=t_now)
    ingest_exchange_message("binance", {"data": {"e": "aggTrade", "s": "SOLUSDT", "p": "180.1", "q": "100", "m": False, "E": t_now - 100}}, ticks, win, now_ms=t_now)
    ingest_exchange_message("binance", {"data": {"e": "aggTrade", "s": "SOLUSDT", "p": "180.0", "q": "20", "m": True, "E": t_now - 90}}, ticks, win, now_ms=t_now)
    assert ticks["SOLUSDT"].mid == 180.05
    assert ticks["SOLUSDT"].cvd_ratio_15s > 4.0
    assert ticks["SOLUSDT"].latency_ms == 90.0

    # Bybit tickers & OKX tickers
    ingest_exchange_message("bybit", {"topic": "tickers.BTCUSDT", "ts": t_now - 80, "data": {"symbol": "BTCUSDT", "bid1Price": "92000", "ask1Price": "92010", "markPrice": "92005"}}, ticks, win, now_ms=t_now)
    assert ticks["BTCUSDT"].mark_price == 92005.0

    ingest_exchange_message("okx", {"arg": {"channel": "tickers", "instId": "ETH-USDT-SWAP"}, "data": [{"instId": "ETH-USDT-SWAP", "bidPx": "3400", "askPx": "3401", "last": "3400.5", "ts": str(t_now - 70)}]}, ticks, win, now_ms=t_now)
    assert ticks["ETHUSDT"].mark_price == 3400.5
    # OKX mark-price 频道应优先于 tickers 的 last 成交价
    ingest_exchange_message("okx", {"arg": {"channel": "mark-price", "instId": "ETH-USDT-SWAP"}, "data": [{"instId": "ETH-USDT-SWAP", "markPx": "3402.25", "ts": str(t_now - 50)}]}, ticks, win, now_ms=t_now)
    ingest_exchange_message("okx", {"arg": {"channel": "tickers", "instId": "ETH-USDT-SWAP"}, "data": [{"instId": "ETH-USDT-SWAP", "bidPx": "3400", "askPx": "3401", "last": "3399.0", "ts": str(t_now - 40)}]}, ticks, win, now_ms=t_now)
    assert ticks["ETHUSDT"].mark_price == 3402.25

    # 时钟偏移校准：即便本机时钟快 +2150ms，校准后延迟仍为真实毫秒级 (~40-60ms)，且 >15s 快照判为过期
    from quant_system.prism_core.realtime.ws_stream import is_tick_fresh

    clock_state = {"rtt_ms": 80.0}
    skewed_now = t_now + 2150
    ingest_exchange_message("binance", {"data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "92100", "E": t_now}}, ticks, win, now_ms=skewed_now, clock_state=clock_state)
    ingest_exchange_message("binance", {"data": {"e": "markPriceUpdate", "s": "BTCUSDT", "p": "92105", "E": t_now + 100}}, ticks, win, now_ms=skewed_now + 115, clock_state=clock_state)
    assert 35.0 <= ticks["BTCUSDT"].latency_ms <= 80.0
    assert is_tick_fresh(ticks["BTCUSDT"], max_age_ms=15_000, now_ms=skewed_now + 5_000) is True
    assert is_tick_fresh(ticks["BTCUSDT"], max_age_ms=15_000, now_ms=skewed_now + 20_000) is False


def test_live_auto_trade_two_step_guard_and_kill_reverts_to_paper(tmp_path: Path, monkeypatch) -> None:
    """验证 /api/execution-mode 双保险校验：缺短语/缺声明/缺密钥全拦截；通过后解锁，按 KILL 瞬间回退模拟盘。"""
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    ks_path = tmp_path / "KILL_SWITCH"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_path)

    # 模拟币安密钥就绪
    monkeypatch.setenv("BINANCE_API_KEY", "test_key_live_guard")
    monkeypatch.setenv("BINANCE_API_SECRET", "test_sec_live_guard")

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        logs_dir=tmp_path / "logs",
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()

    def _post(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}{path}",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-AIQ-Token": srv.csrf_token,
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as err:
            return err.code, json.loads(err.read().decode("utf-8"))

    try:
        # 1) 错误确认短语必须 400 拒绝
        c1, d1 = _post("/api/execution-mode", {"mode": "live", "acknowledge_risk": True, "confirm_phrase": "随便"})
        assert c1 == 400 and d1["ok"] is False

        # 2) 未勾选风险声明必须 400 拒绝
        c2, d2 = _post("/api/execution-mode", {"mode": "live", "acknowledge_risk": False, "confirm_phrase": "确认实盘"})
        assert c2 == 400 and d2["ok"] is False

        # 3) 双保险通过 -> 激活实盘并同步写入上限 $55 与全策略解锁
        c3, d3 = _post(
            "/api/execution-mode",
            {
                "mode": "live",
                "acknowledge_risk": True,
                "confirm_phrase": "确认实盘",
                "live_capital_cap_usd": 55.0,
                "unlock_all_strategies": True,
            },
        )
        assert c3 == 200 and d3["ok"] is True
        cfg_live = load_runtime_config(cfg_path)
        assert cfg_live.execution_mode == "live"
        assert cfg_live.live_auto_trade_enabled is True
        assert cfg_live.live_unlock_all_strategies is True
        assert cfg_live.futures_live_capital_cap_usd == 55.0

        # 4) 按 KILL 立即熔断并强制切回 paper 模式
        ck, dk = _post("/api/kill", {})
        assert ck == 200 and dk["kill_switch"] is True and dk["execution_mode"] == "paper"
        cfg_after_kill = load_runtime_config(cfg_path)
        assert cfg_after_kill.execution_mode == "paper"
        assert cfg_after_kill.live_auto_trade_enabled is False
    finally:
        srv.shutdown()
        srv.server_close()
