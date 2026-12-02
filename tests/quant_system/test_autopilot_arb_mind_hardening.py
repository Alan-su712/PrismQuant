"""全站调度中心、两大套利雷达、AI 投研大脑 (PrismMind) 与传统美股 7 项加固专项测试。"""

from __future__ import annotations

import json
import os
import time
import urllib.request
from datetime import datetime, timezone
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
from quant_system.prism_core.pulse_kernel.cross_exchange_arb import (
    CrossExchangeOmniArbEngine,
    VenuePerpQuote,
)
from quant_system.prism_mind.agents import PrismMindOrchestrator
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.schemas import EpisodicRecord
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_p0_prism_mind_resolves_cloud_llm_via_runtime_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """云端 LLM 就绪时 _resolve_llm_client(use_llm=True) 不得因缺失 api_key 属性返回 None。"""
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    save_runtime_config(
        UserRuntimeConfig(llm_enabled=True, llm_provider="deepseek", llm_model="deepseek-flash"),
        cfg_p,
    )
    monkeypatch.setattr(
        "quant_system.llm.provider_gateway.resolve_llm_runtime",
        lambda **kwargs: {
            "ready": True,
            "provider": "deepseek",
            "model": "deepseek-flash",
            "api_url": "https://api.deepseek.com/chat/completions",
            "requires_key": True,
        },
    )
    orch = PrismMindOrchestrator(
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        memory_path=tmp_path / "mem.jsonl",
    )
    cli = orch._resolve_llm_client(use_llm=True)
    assert cli is not None
    assert cli.provider == "deepseek"
    assert orch._resolve_llm_client(use_llm=False) is None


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


def test_p1_cross_exchange_arb_does_not_hang_on_slow_venue_and_autopilot_reads_nested(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """单所慢挂起不得拖死整个扫描线程池，且 autopilot 必须读取嵌套 res['arb'] 真实机会数。"""

    class _FastSlowScanner(CrossExchangeOmniArbEngine):
        def _fetch_venue_quotes(self, venue_id: str, symbols: tuple[str, ...], timeout: float) -> dict[str, VenuePerpQuote]:
            if venue_id == "okx":
                time.sleep(5.0)
            rate = -0.015 if venue_id == "bybit" else 0.010
            return {
                "DOGEUSDT": VenuePerpQuote(
                    venue_id=venue_id,
                    symbol="DOGEUSDT",
                    mark_price=0.25,
                    funding_rate_8h_pct=rate,
                    spread_bps=1.0,
                )
            }

    t0 = time.monotonic()
    scanner = _FastSlowScanner(venues=("binance", "bybit", "okx"))
    out = scanner.scan_live_or_synthetic(symbols=("DOGEUSDT",), allow_network=True, timeout=0.4)
    elapsed = time.monotonic() - t0
    assert elapsed < 2.2, f"慢交易所拖死线程池: {elapsed:.2f}s"
    assert out["data_source"] == "live_multi_exchange"
    assert out["opportunity_count"] >= 1
    assert "okx" in out["venue_errors"]

    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance", crypto_exec_mode="usdm_futures"), cfg_p)
    monkeypatch.setattr(
        "quant_system.dashboard.kernel_handlers.evaluate_crypto_arb_scan",
        lambda body, default_allow_network=True: {
            "ok": True,
            "arb": {
                "opportunity_count": 6,
                "actionable_count": 2,
                "best_opportunity": {"symbol": "DOGEUSDT", "net_apr_pct": 8.78},
                "opportunities": [{"symbol": "DOGEUSDT"}],
            },
        },
    )
    orch = AutopilotOrchestrator(runtime_config_path=cfg_p, auto_register_defaults=False)
    job_res = orch._job_crypto_pulse_arb()
    assert job_res["ok"] is True
    assert "发现 6 组跨所基差" in job_res["summary"]
    assert "可执行 2" in job_res["summary"]
    assert "DOGEUSDT" in job_res["summary"]


def test_p1_p2_tradfi_overfit_summary_and_h19_24h_freshness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """抗过拟合审计须提取真实 DSR/夏普保留/高原分（告别 --），H19 缓存超 24h 自动重算。"""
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
    monkeypatch.setattr(
        "quant_system.experimental.lab_service.run_lab_overfit_request",
        lambda **kwargs: {
            "ok": True,
            "deflated_sharpe": {"dsr_pct": 96.4},
            "haircut": {"sharpe_retention_pct": 88.2},
            "summary": {"avg_plateau_score": 0.91},
        },
    )

    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_p,
        h19_watchlist_path=h19_p,
        auto_register_defaults=False,
    )
    h19_res = orch._job_tradfi_h19_watchlist()
    assert regen_called["count"] == 1
    assert "2026-12-01" in h19_res["summary"]

    ov_res = orch._job_tradfi_lab_overfit()
    assert "--" not in ov_res["summary"]
    assert "DSR 96.4%" in ov_res["summary"]
    assert "88.2%" in ov_res["summary"]
    assert "0.91" in ov_res["summary"]


def test_p2_prediction_reset_archives_and_clears_prism_mind_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """POST /api/prediction/reset 必须联动归档并清空 episodic_memory.jsonl，消除旧策略污点。"""
    cfg_p = tmp_path / "user_config.json"
    sec_p = tmp_path / "secrets.json"
    led_p = tmp_path / "prediction" / "prediction_paper_ledger.json"
    mem_p = tmp_path / "prism_mind" / "episodic_memory.jsonl"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)

    mem = EpisodicReflectionMemory(path=mem_p)
    mem.record_outcome(
        record_id="old-rec-1",
        domain="prediction",
        subject="Old stale market",
        decided_utc="2026-11-30T00:00:00+00:00",
        available_utc="2026-11-30T00:15:00+00:00",
        predicted_prob=0.80,
        market_prob=0.50,
        outcome_yes=False,
        lesson="old bug",
    )
    assert mem.summary()["total_records"] == 1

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
        if getattr(srv, "autopilot", None) is not None:
            srv.autopilot.memory_path = mem_p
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
        assert body.get("archived_memory_path")
        assert Path(body["archived_memory_path"]).is_file()
        assert EpisodicReflectionMemory(path=mem_p).summary()["total_records"] == 0
    finally:
        srv.shutdown()
        srv.server_close()


def test_p1_autopilot_auto_debate_honestly_reports_llm_vs_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_job_prism_mind_auto_debate 须同时认两个 LLM 开关并如实汇报是否命中 LLM_VERIFIED。"""
    cfg_p = tmp_path / "user_config.json"
    scan_p = tmp_path / "pred_scan.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab"), cfg_p)
    scan_p.write_text(
        json.dumps(
            {
                "rows": [
                    {
                        "market_id": "m_sol",
                        "question_zh": "SOL 15m 涨跌",
                        "market_prob_yes": 0.45,
                        "calibrated_prob_yes": 0.62,
                        "net_edge_pct": 12.0,
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    # 模拟未配云端 Key -> 即使开了开关也应诚实显示「回退$0本地」而非虚报「模式 LLM」
    monkeypatch.setattr(
        "quant_system.llm.provider_gateway.resolve_llm_runtime",
        lambda **kwargs: {"ready": False, "provider": "deepseek", "model": "deepseek-flash", "api_url": "", "requires_key": True},
    )
    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_p,
        pred_scan_path=scan_p,
        memory_path=tmp_path / "mem.jsonl",
        auto_register_defaults=False,
    )
    orch._mind_debate_use_llm = True
    res = orch._job_prism_mind_auto_debate()
    assert res["ok"] is True
    assert res["payload"]["use_llm"] is True
    assert res["payload"]["llm_verified_count"] == 0
    assert "回退$0本地" in res["summary"]
