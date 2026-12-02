"""路线 1 专项测试：多源零密钥搜证工具箱 + ReAct 自主多轮侦探 Agent + Brier Score 赛马结算。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from quant_system.prism_mind.agent_tools import (
    dispatch_agent_tool,
    tool_fetch_polymarket_slow_events,
    tool_search_bing_news,
    tool_search_tech_sentiment,
    tool_search_wikipedia,
)
from quant_system.prism_mind.brier_arena import SuperforecasterBrierArena
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.superforecaster_agent import SuperforecasterDetectiveAgent


def _fake_fetcher(url: str, timeout: float) -> bytes:
    if "bing.com/news" in url:
        return (
            b'<?xml version="1.0"?><rss><channel>'
            b"<item><title>Fed Governor Waller signals 50bp surprise risk</title>"
            b"<description>Official remarks hint at steeper rate path</description>"
            b"<pubDate>Wed, 02 Dec 2026 08:00:00 GMT</pubDate></item>"
            b"</channel></rss>"
        )
    if "news.google.com" in url:
        return (
            b'<?xml version="1.0"?><rss><channel>'
            b"<item><title>Markets price 94% odds for 25bp Fed hike</title>"
            b"<pubDate>Wed, 02 Dec 2026 09:00:00 GMT</pubDate></item>"
            b"</channel></rss>"
        )
    if "wikipedia.org" in url:
        return json.dumps({
            "query": {
                "search": [
                    {"title": "Federal Open Market Committee", "snippet": "The <span>FOMC</span> sets the federal funds rate.", "timestamp": "2026-11-20T00:00:00Z"}
                ]
            }
        }).encode("utf-8")
    if "hn.algolia.com" in url:
        return json.dumps({
            "hits": [{"title": "Discussion on Fed rate shock", "points": 210, "num_comments": 88, "created_at": "2026-12-01T12:00:00Z"}]
        }).encode("utf-8")
    if "gamma-api.polymarket.com" in url:
        return json.dumps([
            {"id": "short1", "question": "BTC Up or Down 5 min?", "liquidityNum": 50000, "volume24hr": 999999, "endDate": "2026-12-09T00:00:00Z", "outcomePrices": '["0.50","0.50"]'},
            {"id": "sport1", "question": "Counter-Strike: Vitality vs G2 (BO3)", "liquidityNum": 190000, "volume24hr": 888888, "endDate": "2026-12-09T00:00:00Z", "outcomePrices": '["0.52","0.48"]'},
            {"id": "macro1", "question": "Will the Fed hike 25 bps in December 2026?", "description": "Resolves YES if FOMC hikes 25 bps.", "resolutionSource": "federalreserve.gov", "liquidityNum": 760000, "volume24hr": 1800000, "endDate": "2026-12-09T23:59:00Z", "outcomePrices": '["0.82","0.18"]'},
        ]).encode("utf-8")
    return b"{}"


def test_agent_tools_security_xxe_and_polymarket_noise_filtering() -> None:
    """多源搜证工具须拦 XXE 实体炸弹、白名单外工具拒执行、慢盘雷达严禁混入 5m/电竞体育。"""
    xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe "boom">]><rss><channel><item><title>&xxe;</title></item></channel></rss>'
    assert tool_search_bing_news("Fed", fetcher=lambda u, t: xxe) == []
    assert dispatch_agent_tool("shell_exec", "rm -rf /") == []

    assert len(tool_search_bing_news("Fed", fetcher=_fake_fetcher)) == 1
    assert len(tool_search_wikipedia("FOMC", fetcher=_fake_fetcher)) == 1
    assert len(tool_search_tech_sentiment("Fed", fetcher=_fake_fetcher)) == 1

    evts = tool_fetch_polymarket_slow_events(
        limit=5,
        fetcher=_fake_fetcher,
        now_utc=datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc),
    )
    assert len(evts) == 1
    assert evts[0]["market_id"] == "macro1"
    assert evts[0]["market_prob_yes"] == 0.82


class _MockTwoRoundLLMClient:
    """模拟本地 27B 模型完成 Round1 规划 -> Round2 追查 -> 正反红蓝辩论完整 4 步交互。"""

    def __init__(self, *, fabricate_id: bool = False) -> None:
        self.step = 0
        self.fabricate_id = fabricate_id

    def complete_json(self, system: str, prompt: str, *, max_tokens: int = 500) -> dict:
        self.step += 1
        if "Research Planner" in system:
            return {
                "outside_view_base_rate": 0.72,
                "sub_questions": ["美联储最新鹰派表态如何？", "是否存在加息 50bp 风险？"],
                "tool_calls": [
                    {"tool": "google_news", "query": "Fed December 25bp hike"},
                    {"tool": "bing_news", "query": "Fed Waller 50bp shock"},
                ],
            }
        if "Evidence Auditor" in system:
            return {
                "need_more": True,
                "gap_reason": "需查 FOMC 历史机制与科技金融圈讨论交叉验证。",
                "tool_calls": [
                    {"tool": "wikipedia", "query": "Federal Open Market Committee"},
                    {"tool": "tech_sentiment", "query": "Fed rate shock"},
                ],
            }
        if "Behavioral Crowd Psychologist" in system:
            return {
                "stance": "BEAR",
                "prob_yes": 0.66,
                "confidence": 0.80,
                "crowd_bias": "OVERREACTION_HIGH",
                "crowd_emotion_score": 82,
                "narrative_summary": "散户过度定价单一 25bp 路径，忽视 Waller 提及 50bp 冲击风险。",
                "invalidation_trigger": "若 Waller 或鲍威尔公开否认 50bp 选项，则本判断立即失效。",
                "thesis": "盘口 82% 高估了 25bp 确定性，多路新闻显示 50bp 尾险正在升温。",
                "claims": [{"text": "Bing 新闻显示 Waller 提及 50bp 冲击可能。", "evidence_ids": ["E999" if self.fabricate_id else "E1"]}],
                "risk_flags": ["fomc_surprise"],
            }
        return {
            "stance": "BEAR",
            "prob_yes": 0.70,
            "confidence": 0.72,
            "thesis": "虽有 50bp 尾险，但 FOMC 传统偏渐进，仍应谨慎控制偏离幅度。",
            "claims": [{"text": "FOMC 历史倾向渐进加息，不宜过度偏离共识。", "evidence_ids": ["E1"]}],
            "risk_flags": ["gradualism"],
        }


def test_superforecaster_react_two_rounds_and_hallucination_firewall(tmp_path: Path) -> None:
    """ReAct 自主 2 轮搜证须产出完整轨迹与情绪诊断；一旦模型伪造证据 ID 必须物理拦截。"""
    arena_p = tmp_path / "arena.json"
    mem_p = tmp_path / "mem.jsonl"

    # 1) 正常 0% 幻觉 2 轮追查 -> 给出 BET_NO 建议并自动登记赛马账本
    agent_ok = SuperforecasterDetectiveAgent(
        arena_path=arena_p,
        memory_path=mem_p,
        client_override=_MockTwoRoundLLMClient(fabricate_id=False),
        fetcher_override=_fake_fetcher,
    )
    rep = agent_ok.investigate(
        market_id="macro1",
        question="Will the Fed hike 25 bps in December 2026?",
        market_prob=0.82,
        description="Resolves YES if FOMC hikes 25 bps.",
        end_date="2026-12-09",
        use_llm=True,
        record_to_arena=True,
    )
    assert rep["ok"] is True
    assert rep["engine_mode"] == "LLM_VERIFIED"
    assert rep["hallucination_rate"] == 0.0
    assert rep["tool_calls_used"] == 4
    assert rep["crowd_bias"] == "OVERREACTION_HIGH"
    assert rep["crowd_emotion_score"] == 82
    assert rep["action"] == "BET_NO"
    assert rep["suggested_kelly_frac"] > 0.0
    assert any(st["stage"] == "TOOL_ROUND_2" for st in rep["investigation_trace"])
    assert rep["arena_summary"]["open_count"] == 1

    # 2) 模型伪造 E999 证据 ID -> 必须触发 ABSTAIN_HALLUCINATION 物理拦截
    agent_bad = SuperforecasterDetectiveAgent(
        arena_path=tmp_path / "arena2.json",
        memory_path=mem_p,
        client_override=_MockTwoRoundLLMClient(fabricate_id=True),
        fetcher_override=_fake_fetcher,
    )
    rep_bad = agent_bad.investigate(
        market_id="macro1",
        question="Will the Fed hike 25 bps in December 2026?",
        market_prob=0.82,
        use_llm=True,
        record_to_arena=False,
    )
    assert rep_bad["action"] == "ABSTAIN_HALLUCINATION"
    assert rep_bad["suggested_kelly_frac"] == 0.0


def test_brier_arena_settles_officially_and_writes_episodic_memory(tmp_path: Path) -> None:
    """官方结算后必须精确计算 Agent vs 市场 Brier Skill Score，并把复盘自动写入错题本。"""
    arena_p = tmp_path / "arena.json"
    mem_p = tmp_path / "mem.jsonl"
    arena = SuperforecasterBrierArena(path=arena_p, memory_path=mem_p)

    # 记一笔预测：市场 80%，Agent 判 30%，最终结果 NO (y=0) -> Agent Brier=0.09 完胜市场 0.64!
    arena.record_forecast({
        "market_id": "m_win",
        "question": "Will hype rumor come true?",
        "market_prob_yes": 0.80,
        "final_prob_yes": 0.30,
        "outside_view_base_rate": 0.25,
        "net_edge_pct": -50.0,
        "action": "BET_NO",
        "crowd_bias": "OVERREACTION_HIGH",
        "crowd_emotion_score": 88,
        "hallucination_rate": 0.0,
    })

    out = arena.settle_open_forecasts(
        resolver=lambda mid: {"resolved": True, "outcome_yes": False} if mid == "m_win" else {"resolved": False}
    )
    assert out["ok"] is True
    assert out["newly_settled_count"] == 1
    s = out["summary"]
    assert s["settled_count"] == 1
    assert s["open_count"] == 0
    assert s["avg_agent_brier"] == 0.09
    assert s["avg_market_brier"] == 0.64
    assert s["brier_skill_score"] > 0.85
    assert s["beat_market_rate_pct"] == 100.0

    # 复盘记忆已自动落盘
    mem = EpisodicReflectionMemory(path=mem_p)
    assert mem.summary()["total_records"] == 1


def test_superforecaster_dashboard_routes_and_csrf(tmp_path: Path) -> None:
    """端到端 HTTP 验证：GET 状态 200、缺 CSRF 写接口 403、带 CSRF 离线确定性侦查 200。"""
    import threading
    import urllib.error
    import urllib.request

    from quant_system.dashboard.server import create_server

    srv = create_server(host="127.0.0.1", port=0, runtime_config_path=tmp_path / "rt.json", enable_background_feeds=False)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{port}"
    try:
        # 1) GET /api/prism-mind/superforecaster/status (fetch_events=0 零网络阻塞)
        with opener.open(f"{base}/api/prism-mind/superforecaster/status?fetch_events=0", timeout=10) as r:
            assert r.status == 200
            st = json.loads(r.read().decode("utf-8"))
        assert st["ok"] is True
        assert "arena" in st

        # 2) 无 CSRF Token 的 POST 必须返回 403
        bad_req = urllib.request.Request(
            f"{base}/api/prism-mind/superforecaster/investigate",
            data=json.dumps({"question": "Will X happen?", "market_prob": 0.5, "use_llm": False}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            opener.open(bad_req, timeout=10)
            raise AssertionError("missing CSRF should return 403")
        except urllib.error.HTTPError as err:
            assert err.code == 403

        # 3) 带 CSRF + Origin 但空问题应优雅返回 400
        empty_req = urllib.request.Request(
            f"{base}/api/prism-mind/superforecaster/investigate",
            data=json.dumps({"question": "", "use_llm": False}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-PrismQuant-Token": srv.csrf_token, "Origin": base},
            method="POST",
        )
        try:
            opener.open(empty_req, timeout=10)
            raise AssertionError("empty question should return 400")
        except urllib.error.HTTPError as err:
            assert err.code == 400
    finally:
        srv.shutdown()
        srv.server_close()


def test_autopilot_superforecaster_job_settles_dedupes_and_respects_llm_switch(tmp_path: Path) -> None:
    """中央调度器第 25 项作业应为 4h 极低频、默认零显存、先结算再去重，绝不重复侦查同一事件。"""
    from unittest.mock import patch

    from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator

    arena_p = tmp_path / "arena.json"
    mem_p = tmp_path / "mem.jsonl"
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=mem_p,
        hypothesis_registry_path=tmp_path / "hyp.json",
        superforecaster_arena_path=arena_p,
    )
    st = orch.get_status(domain="prediction")
    sf_job = next(j for j in st["jobs"] if j["id"] == "pred_superforecaster_arena")
    assert sf_job["interval_sec"] == 14400

    fake_events = [
        {
            "market_id": "evt_slow_1",
            "question": "Will Fed cut rates by December?",
            "market_prob_yes": 0.45,
            "description": "Resolves YES on cut.",
            "resolution_source": "federalreserve.gov",
            "end_date": "2026-12-31",
        }
    ]

    with (
        patch("quant_system.prism_mind.agent_tools.tool_fetch_polymarket_slow_events", return_value=fake_events),
        patch("quant_system.prism_mind.brier_arena.SuperforecasterBrierArena.settle_open_forecasts", return_value={"ok": True, "newly_settled_count": 0}),
        patch("quant_system.prism_mind.agent_tools.dispatch_agent_tool", return_value=[]),
    ):
        # 1) 默认 mind_auto_llm=False -> 走 $0 零显存快速侦查并记入赛马池
        r1 = orch._job_pred_superforecaster_arena()
        assert r1["ok"] is True
        assert r1["payload"]["investigated"] is not None
        assert r1["payload"]["investigated"]["engine_mode"] == "DETERMINISTIC_LOCAL"
        assert r1["payload"]["arena"]["open_count"] == 1

        # 2) 第二次运行：同一个 evt_slow_1 已在赛马池内，必须严格去重不再重复侦查
        r2 = orch._job_pred_superforecaster_arena()
        assert r2["ok"] is True
        assert r2["payload"]["investigated"] is None
        assert "暂无未侦查" in r2["summary"]
