"""路线 2 专项测试：美股 & 加密人性狂热与宏观叙事侦探 Agent + 5日真实行情验真账本 + 27项调度中心集成。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server
from quant_system.prism_mind.agent_tools import (
    dispatch_agent_tool,
    fetch_crypto_crowd_snapshot,
    fetch_tradfi_macro_snapshot,
    tool_fetch_crypto_crowd_pulse,
    tool_fetch_tradfi_macro_pulse,
)
from quant_system.prism_mind.market_narrative_agent import MarketNarrativeRegimeAgent
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.narrative_arena import MarketNarrativeArena


def _fake_market_fetcher(url: str, timeout: float) -> bytes:
    if "%5EVIX3M" in url:
        return json.dumps({"chart": {"result": [{"indicators": {"quote": [{"close": [21.5, 22.0, 22.2]}]}}]}}).encode()
    if "%5EVIX" in url:
        return json.dumps({"chart": {"result": [{"indicators": {"quote": [{"close": [18.0, 22.5, 25.6]}]}}]}}).encode()
    if "%5ETNX" in url:
        return json.dumps({"chart": {"result": [{"indicators": {"quote": [{"close": [4.35, 4.48, 4.62]}]}}]}}).encode()
    if "finance/chart/SPY" in url or "finance/chart/NVDA" in url:
        closes = [100.0 + i * 0.2 for i in range(55)] + [109.0, 107.0, 105.0, 103.5, 101.0]
        return json.dumps({"chart": {"result": [{"indicators": {"quote": [{"close": closes}]}}]}}).encode()
    if "api.alternative.me/fng" in url:
        return json.dumps({
            "data": [
                {"value": "14", "value_classification": "Extreme Fear"},
                {"value": "19", "value_classification": "Extreme Fear"},
                {"value": "24", "value_classification": "Fear"},
            ]
        }).encode()
    if "premiumIndex" in url:
        return json.dumps({
            "symbol": "BTCUSDT",
            "markPrice": "59800.0",
            "indexPrice": "59850.0",
            "lastFundingRate": "0.00015",
        }).encode()
    if "globalLongShortAccountRatio" in url:
        return json.dumps([
            {"symbol": "BTCUSDT", "longAccount": "0.755", "shortAccount": "0.245", "longShortRatio": "3.08"},
        ]).encode()
    if "api.binance.com/api/v3/klines" in url:
        rows = [[0, "70000", "71000", "69000", str(70000 - i * 350), "100", 0] for i in range(35)]
        return json.dumps(rows).encode()
    if "news.google.com" in url:
        return (
            b'<?xml version="1.0"?><rss><channel>'
            b"<item><title>US bond yields spike as sticky inflation clouds Fed rate path</title>"
            b"<pubDate>Wed, 02 Dec 2026 09:00:00 GMT</pubDate></item>"
            b"</channel></rss>"
        )
    if "bing.com/news" in url:
        return (
            b'<?xml version="1.0"?><rss><channel>'
            b"<item><title>Crypto liquidations accelerate while retail long ratio stays elevated</title>"
            b"<description>Perpetual traders continue adding leverage into weakness</description>"
            b"<pubDate>Wed, 02 Dec 2026 10:00:00 GMT</pubDate></item>"
            b"</channel></rss>"
        )
    if "hn.algolia.com" in url:
        return json.dumps({
            "hits": [{"title": "Market panic or structural tightening?", "points": 145, "num_comments": 72, "created_at": "2026-12-02T08:00:00Z"}]
        }).encode()
    return b"{}"


def test_tradfi_and_crypto_pulse_tools_and_whitelist(tmp_path: Path) -> None:
    """验证美股宏观脉搏、加密拥挤度脉搏的解析准确性与白名单拦截。"""
    t_snap = fetch_tradfi_macro_snapshot("SPY", fetcher=_fake_market_fetcher, cache_dir=tmp_path)
    assert t_snap["ok"] is True
    assert t_snap["vix_level"] == 25.6
    assert t_snap["vix_term_ratio"] == round(25.6 / 22.2, 3)
    assert t_snap["tnx_yield_pct"] == 4.62
    assert len(tool_fetch_tradfi_macro_pulse("SPY", fetcher=_fake_market_fetcher, cache_dir=tmp_path)) == 2

    c_snap = fetch_crypto_crowd_snapshot("BTC", fetcher=_fake_market_fetcher, cache_dir=tmp_path)
    assert c_snap["ok"] is True
    assert c_snap["symbol"] == "BTCUSDT"
    assert c_snap["fear_greed_index"] == 14
    assert c_snap["global_long_short_ratio"] == 3.08
    assert len(tool_fetch_crypto_crowd_pulse("BTCUSDT", fetcher=_fake_market_fetcher, cache_dir=tmp_path)) == 2

    assert dispatch_agent_tool("rm_rf_root", "SPY") == []


class _MockTwoRoundNarrativeLLM:
    def __init__(self, *, hallucinate: bool = False) -> None:
        self.calls = 0
        self.hallucinate = hallucinate

    def complete_json(self, system_prompt: str, user_prompt: str, max_tokens: int = 500) -> dict:
        self.calls += 1
        if "Behavioral Finance & Macro Narrative Detective" in system_prompt:
            return {
                "sub_questions": ["当前下跌是流动性冲击还是散户踩踏？", "多空拥挤度是否预示二次清算？"],
                "tool_calls": [
                    {"tool": "google_news", "query": "Fed yields inflation selloff"},
                    {"tool": "bing_news", "query": "crypto liquidation retail long"},
                ],
            }
        if "Evidence Auditor" in system_prompt:
            return {
                "need_more": True,
                "gap_reason": "需补充科技社区一手讨论温度以交叉验证恐慌程度。",
                "tool_calls": [{"tool": "tech_sentiment", "query": "market panic"}],
            }
        if "NarrativeBull" in system_prompt:
            cites = ["E999"] if self.hallucinate else ["E1", "E2"]
            return {
                "downside_risk_prob": 0.62,
                "confidence": 0.74,
                "crowd_mania_score": 22,
                "narrative_regime": "PANIC_CRASH",
                "headline_zh": "极度恐慌下散户仍拥挤做多，警惕多杀多踩踏。",
                "invalidation_trigger": "若散户多空比回落至 1.3 以下且连续 3 日放量收复均线。",
                "rationale": "结合 E1 价格回撤与 E2 群体拥挤指标，风险尚未出清。",
                "cited_evidence_ids": cites,
            }
        return {
            "downside_risk_prob": 0.78,
            "confidence": 0.80,
            "crowd_mania_score": 18,
            "rationale": "红队依据 E1 与 E2 警示：恐慌中死多接飞刀是爆仓高危信号。",
            "cited_evidence_ids": ["E999"] if self.hallucinate else ["E1", "E2"],
        }


def test_market_narrative_agent_react_zero_hallucination_and_l1_cap(tmp_path: Path) -> None:
    """端到端验证 2 轮 ReAct 搜证、0% 幻觉审计、L1 降风险硬上限与高幻觉保守降级。"""
    arena_p = tmp_path / "narrative_arena.json"
    mem_p = tmp_path / "mem.jsonl"

    llm_ok = _MockTwoRoundNarrativeLLM(hallucinate=False)
    agent = MarketNarrativeRegimeAgent(
        arena_path=arena_p,
        memory_path=mem_p,
        cache_dir=tmp_path,
        llm_client=llm_ok,
        fetcher=_fake_market_fetcher,
    )
    rep = agent.investigate(domain="crypto", symbol="BTCUSDT", horizon_days=5, use_llm=True, record_arena=True)
    assert rep["ok"] is True
    assert rep["engine_mode"] == "LLM_REACT_VERIFIED"
    assert rep["hallucination_rate"] == 0.0
    assert rep["tool_calls_used"] == 3
    assert 0.25 <= rep["risk_multiplier"] <= 1.0
    assert rep["narrative_regime"] == "PANIC_CRASH"
    assert rep["pairs_cap_suggestion"] <= 0.15
    assert llm_ok.calls == 4

    # 伪造 E999 幻觉引用必须被 GroundingAuditor 拦下并退回客观定量降级模式
    llm_bad = _MockTwoRoundNarrativeLLM(hallucinate=True)
    agent_bad = MarketNarrativeRegimeAgent(
        arena_path=arena_p,
        memory_path=mem_p,
        cache_dir=tmp_path,
        llm_client=llm_bad,
        fetcher=_fake_market_fetcher,
    )
    rep_bad = agent_bad.investigate(domain="tradfi", symbol="SPY", horizon_days=5, use_llm=True, record_arena=False)
    assert rep_bad["hallucination_rate"] > 0.35
    assert rep_bad["engine_mode"] == "HALLUCINATION_FALLBACK_QUANT"
    assert 0.25 <= rep_bad["risk_multiplier"] <= 0.65


def test_narrative_arena_settlement_brier_and_domain_memory_feedback(tmp_path: Path) -> None:
    """验证到期真实行情结算、Brier Skill Score 计算以及按域写入因果错题本。"""
    arena_p = tmp_path / "arena.json"
    mem_p = tmp_path / "mem.jsonl"
    arena = MarketNarrativeArena(path=arena_p, memory_path=mem_p)

    t0 = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat(timespec="seconds")
    arena.record_assessment({
        "domain": "crypto",
        "symbol": "BTCUSDT",
        "decided_utc": t0,
        "horizon_days": 5,
        "entry_price": 60000.0,
        "narrative_regime": "PANIC_CRASH",
        "crowd_mania_score": 16,
        "downside_risk_prob": 0.80,
        "risk_multiplier": 0.25,
        "pairs_cap_suggestion": 0.0,
    })

    def _mock_price_resolver(domain: str, symbol: str, decided_utc: str, horizon_days: int) -> dict:
        return {
            "resolved": True,
            "exit_price": 55200.0,
            "min_close_in_window": 54000.0,
            "source": "mock_binance",
        }

    settled = arena.settle_due_assessments(domain="crypto", price_resolver=_mock_price_resolver)
    assert settled["ok"] is True
    assert settled["newly_settled_count"] == 1
    rec = settled["newly_settled"][0]
    assert rec["risk_event_occurred"] is True
    assert rec["direction_hit"] is True
    assert rec["agent_brier"] < rec["baseline_brier"]

    summ = arena.summary(domain="crypto")
    assert summ["settled_count"] == 1
    assert summ["open_count"] == 0
    assert summ["brier_skill_vs_baseline_pct"] > 50.0
    assert summ["arena_verdict"] == "OUTPERFORMING_BASELINE"

    # 验证教训自动写进 crypto 分域记忆，不污染 tradfi 分域
    mem = EpisodicReflectionMemory(path=mem_p)
    assert len(mem.query("BTCUSDT", domain="crypto", limit=5)) == 1
    assert len(mem.query("BTCUSDT", domain="tradfi", limit=5)) == 0


def test_autopilot_narrative_jobs_dedupe_and_respect_llm_switch(tmp_path: Path, monkeypatch) -> None:
    """验证中央调度器美股/加密侦探作业：12h 去重、自动结算、严格遵守 mind_auto_llm 开关。"""
    import quant_system.prism_mind.agent_tools as at

    monkeypatch.setattr(at, "_default_fetch_bytes", _fake_market_fetcher)

    arena_p = tmp_path / "arena.json"
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
        market_narrative_arena_path=arena_p,
    )
    assert orch.get_status()["job_count"] == 27
    assert orch.get_status(domain="tradfi")["job_count"] == 11
    assert orch.get_status(domain="crypto")["job_count"] == 4

    # 默认 mind_auto_llm=False -> 走 $0 零显存规则模式，侦查 SPY 与 BTCUSDT
    r_tf1 = orch._job_tradfi_narrative_detective()
    assert r_tf1["ok"] is True
    assert "$0零显存" in r_tf1["summary"]
    assert r_tf1["payload"]["investigated"]["symbol"] == "SPY"

    # 第二次自动触发应跳过 12h 冷却内的 SPY，轮巡到 QQQ
    r_tf2 = orch._job_tradfi_narrative_detective()
    assert r_tf2["payload"]["investigated"]["symbol"] == "QQQ"

    # 第三次 SPY 和 QQQ 都在 12h 冷却内 -> 零算力跳过
    r_tf3 = orch._job_tradfi_narrative_detective()
    assert r_tf3["payload"]["investigated"] is None
    assert "冷却内" in r_tf3["summary"]

    r_cr1 = orch._job_crypto_narrative_detective()
    assert r_cr1["ok"] is True
    assert r_cr1["payload"]["investigated"]["symbol"] == "BTCUSDT"


def test_dashboard_market_narrative_http_endpoints_and_csrf(tmp_path: Path, monkeypatch) -> None:
    """验证看板 GET 状态 + POST 调查/结算路由的 CSRF 护栏与端到端连通性。"""
    import quant_system.prism_mind.agent_tools as at

    monkeypatch.setattr(at, "_default_fetch_bytes", _fake_market_fetcher)

    srv = create_server(
        host="127.0.0.1",
        port=0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        runtime_config_path=tmp_path / "rt.json",
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KILL",
        enable_background_feeds=False,
    )
    srv.autopilot_orchestrator = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
        market_narrative_arena_path=tmp_path / "arena.json",
    )
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/prism-mind/market-narrative/status?domain=all", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
        assert st["ok"] is True
        assert "by_domain" in st["arena"]

        # 无 CSRF Token 的 POST 必须返回 403
        req_no_csrf = urllib.request.Request(
            f"{base}/api/prism-mind/market-narrative/investigate",
            data=json.dumps({"domain": "tradfi", "symbol": "SPY", "use_llm": False}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        try:
            urllib.request.urlopen(req_no_csrf, timeout=5)
            raise AssertionError("Expected 403 without CSRF token")
        except urllib.error.HTTPError as e:
            assert e.code == 403

        # 带合法 CSRF Token 完成调查与结算
        csrf = srv.csrf_token

        req_ok = urllib.request.Request(
            f"{base}/api/prism-mind/market-narrative/investigate",
            data=json.dumps({"domain": "crypto", "symbol": "BTCUSDT", "use_llm": False}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": csrf},
            method="POST",
        )
        with urllib.request.urlopen(req_ok, timeout=10) as r:
            inv = json.loads(r.read().decode("utf-8"))
        assert inv["ok"] is True
        assert inv["symbol"] == "BTCUSDT"
        assert 0.25 <= inv["risk_multiplier"] <= 1.0

        req_settle = urllib.request.Request(
            f"{base}/api/prism-mind/market-narrative/settle",
            data=json.dumps({"domain": "all"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base, "X-PrismQuant-Token": csrf},
            method="POST",
        )
        with urllib.request.urlopen(req_settle, timeout=5) as r:
            stl = json.loads(r.read().decode("utf-8"))
        assert stl["ok"] is True
    finally:
        srv.shutdown()
        srv.server_close()
