"""全站调度中心、两大套利雷达、AI 投研大脑 (PrismMind) 与传统美股 7 项加固专项测试。"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server
from quant_system.prediction.combinatorial_arb import (
    fetch_raw_gamma_events,
    scan_combinatorial_arbitrage,
)
from quant_system.prediction.polymarket_client import PolymarketClient
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_p0_combinatorial_arb_aggregates_lightweight_gamma_markets() -> None:
    """fetch_raw_gamma_events 须走轻量 /markets 并按 event_id 聚合成多候选事件且透传异常。"""
    seen_urls: list[str] = []

    def _fake_transport(method: str, url: str, headers: dict, body: Any, timeout: float) -> tuple[int, bytes]:
        seen_urls.append(url)
        payload = [
            {
                "id": "m1",
                "question": "Fed cuts 25bps?",
                "groupItemTitle": "25bps",
                "outcomePrices": '["0.30", "0.70"]',
                "clobTokenIds": '["tok_y1", "tok_n1"]',
                "bestAsk": 0.30,
                "bestBid": 0.29,
                "liquidityNum": 5000.0,
                "negRisk": True,
                "events": [{"id": "ev_fed", "title": "Fed Decision", "slug": "fed-dec", "negRisk": True}],
            },
            {
                "id": "m2",
                "question": "Fed cuts 50bps?",
                "groupItemTitle": "50bps",
                "outcomePrices": '["0.20", "0.80"]',
                "clobTokenIds": '["tok_y2", "tok_n2"]',
                "bestAsk": 0.20,
                "bestBid": 0.19,
                "liquidityNum": 5000.0,
                "negRisk": True,
                "events": [{"id": "ev_fed", "title": "Fed Decision", "slug": "fed-dec", "negRisk": True}],
            },
            {
                "id": "m3",
                "question": "Fed holds?",
                "groupItemTitle": "Hold",
                "outcomePrices": '["0.40", "0.60"]',
                "clobTokenIds": '["tok_y3", "tok_n3"]',
                "bestAsk": 0.40,
                "bestBid": 0.39,
                "liquidityNum": 5000.0,
                "negRisk": True,
                "events": [{"id": "ev_fed", "title": "Fed Decision", "slug": "fed-dec", "negRisk": True}],
            },
        ]
        return payload

    cli = PolymarketClient(transport=_fake_transport, timeout=5.0)
    errs: list[str] = []
    evs = fetch_raw_gamma_events(cli, max_events=10, errors_out=errs)
    assert any("/markets?" in u for u in seen_urls)
    assert not any("/events?" in u for u in seen_urls)
    assert errs == []
    assert len(evs) == 1
    assert evs[0]["id"] == "ev_fed"
    assert evs[0]["negRisk"] is True
    assert len(evs[0]["markets"]) == 3

    # 拉取报错时不得静默吞掉，必须透传至 fetch_errors
    def _broken_transport(method: str, url: str, headers: dict, body: Any, timeout: float) -> tuple[int, bytes]:
        raise RuntimeError("gamma down")

    res_err = scan_combinatorial_arbitrage(
        max_events=10,
        fetch_clob_depth=False,
        persist=False,
        client=PolymarketClient(transport=_broken_transport, timeout=2.0),
    )
    assert res_err["events_scanned"] == 0
    assert len(res_err["fetch_errors"]) == 1
    assert "gamma down" in res_err["fetch_errors"][0]


def test_p1_p2_h19_watchlist_24h_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """H19 缓存超 24h 自动重算刷新。"""
    cfg_p = tmp_path / "user_config.json"
    h19_p = tmp_path / "h19_watchlist.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    # 1) 写入 48 小时前的旧 H19 缓存 -> 必须触发重新生成
    h19_p.write_text(json.dumps({"as_of": "2026-11-20", "holdings": [{"symbol": "OLD"}]}), encoding="utf-8")
    old_ts = time.time() - 172_800.0
    os.utime(h19_p, (old_ts, old_ts))

    regen_called = {"count": 0}

    def _fake_h19(top_k: int = 20, save_path: Path | None = None) -> dict[str, Any]:
        regen_called["count"] += 1
        return {"as_of": "2026-12-01", "holdings": [{"symbol": "NVDA"}, {"symbol": "AAPL"}]}

    monkeypatch.setattr("quant_system.strategy.h19_watchlist.generate_h19_watchlist_pre2025", _fake_h19)

    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_p,
        h19_watchlist_path=h19_p,
        auto_register_defaults=False,
    )
    h19_res = orch._job_tradfi_h19_watchlist()
    assert regen_called["count"] == 1
    assert "2026-12-01" in h19_res["summary"]


def test_p2_prediction_reset_endpoint_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/prediction/reset 清理并重建预测市场模拟账本到指定本金。"""
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    led_p = tmp_path / "prediction" / "prediction_paper_ledger.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    monkeypatch.setattr("quant_system.paths.PREDICTION_PAPER_LEDGER_PATH", led_p)
    monkeypatch.setattr(
        "quant_system.dashboard.routes_prediction_lab._resolved_pred_ledger_override",
        lambda: led_p,
    )

    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        enable_background_feeds=False,
    )
    try:
        import threading as _th

        t = _th.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        port = srv.server_address[1]
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/prediction/reset",
            data=json.dumps({"capital_usd": 1000.0}).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Origin": f"http://127.0.0.1:{port}",
                "X-PrismQuant-Token": getattr(srv, "csrf_token", ""),
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=5) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        assert body["ok"] is True
        assert led_p.is_file()
    finally:
        srv.shutdown()
        srv.server_close()
