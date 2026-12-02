"""Qwen3.5:9B 全套 5 项针对性优化专项测试：json_schema 语法锁、自动降级、证据 Top-N 精选、2 路微温自洽与 15s 释放显存。"""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

from quant_system.llm.provider_gateway import UnifiedLLMClient
from quant_system.prism_mind.market_narrative_agent import MarketNarrativeRegimeAgent
from quant_system.prism_mind.schemas import EvidencePacket
from quant_system.runtime_config import UserRuntimeConfig


def test_unified_llm_ollama_json_schema_and_graceful_fallback(tmp_path: Path) -> None:
    """验证 Ollama 自动发送 strict json_schema，遇到不支持的网关（400）自动降级为 json_object 且不中断。"""
    seen_payloads: list[dict] = []

    def _mock_post(url: str, headers: dict, body: bytes, timeout: float) -> dict:
        doc = json.loads(body.decode("utf-8"))
        seen_payloads.append(doc)
        if len(seen_payloads) == 1:
            raise urllib.error.HTTPError(url, 400, "json_schema unsupported", {}, None)
        return {
            "choices": [{"finish_reason": "stop", "message": {"content": '{"light":"YELLOW","ok":true}'}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 8},
        }

    cfg = UserRuntimeConfig(llm_provider="ollama", llm_model="qwen3.5:9b", llm_enabled=True)
    cli = UnifiedLLMClient(
        cfg=cfg,
        usage_path=tmp_path / "usage.json",
        lock_path=tmp_path / "usage.lock",
        http_post=_mock_post,
    )
    assert cli.is_compact_local_model() is True

    schema = {"type": "object", "properties": {"light": {"type": "string"}}, "required": ["light"]}
    out = cli.complete_json("sys", "usr", json_schema=schema, schema_name="risk_light", temperature_override=0.25)
    assert out["light"] == "YELLOW"
    assert len(seen_payloads) == 2
    assert seen_payloads[0]["response_format"]["type"] == "json_schema"
    assert seen_payloads[0]["temperature"] == 0.25
    assert seen_payloads[1]["response_format"] == {"type": "json_object"}


def test_release_ollama_vram_sends_keep_alive_to_generate_endpoint(tmp_path: Path) -> None:
    """验证后台任务结束时向 Ollama /api/generate 下发 keep_alive='15s'，且非 Ollama 网关直接跳过。"""
    calls: list[tuple[str, dict]] = []

    def _mock_post(url: str, headers: dict, body: bytes, timeout: float) -> dict:
        calls.append((url, json.loads(body.decode("utf-8"))))
        return {"done": True}

    cfg_local = UserRuntimeConfig(llm_provider="ollama", llm_model="qwen3.5:9b", llm_enabled=True)
    cli_local = UnifiedLLMClient(
        cfg=cfg_local,
        usage_path=tmp_path / "u1.json",
        lock_path=tmp_path / "u1.lock",
        http_post=_mock_post,
    )
    assert cli_local.release_ollama_vram("15s") is True
    assert len(calls) == 1
    assert calls[0][0].endswith("/api/generate")
    assert calls[0][1]["keep_alive"] == "15s"
    assert calls[0][1]["model"] == "qwen3.5:9b"

    cfg_cloud = UserRuntimeConfig(llm_provider="deepseek", llm_model="deepseek-chat", llm_enabled=True)
    cli_cloud = UnifiedLLMClient(
        cfg=cfg_cloud,
        usage_path=tmp_path / "u2.json",
        lock_path=tmp_path / "u2.lock",
        key_provider=lambda: "sk-test",
        http_post=_mock_post,
    )
    assert cli_cloud.is_compact_local_model() is False
    assert cli_cloud.release_ollama_vram("15s") is False
    assert len(calls) == 1


def test_evidence_packet_prunes_to_top_relevant_while_pinning_anchors() -> None:
    """验证 9B 小模型证据精选永久保留客观锚点与错题本，同时按主题相关度剔除低噪声新闻。"""
    pkt = EvidencePacket(subject="BTCUSDT (CRYPTO) liquidation and ETF flows", domain="crypto", as_of_utc="2026-12-02T00:00:00Z")
    pkt.add(source="TOOL_CRYPTO_PRICE", timestamp_utc="2026-12-02T00:00:00Z", summary="BTCUSDT close 59696")
    pkt.add(source="TOOL_CRYPTO_CROWD_PULSE", timestamp_utc="2026-12-02T00:00:00Z", summary="Fear&Greed=12 L/S=2.51")
    pkt.add(source="TOOL_PAST_MISTAKES", timestamp_utc="2026-12-01T00:00:00Z", summary="Past mistake on crowded longs")
    for i in range(15):
        pkt.add(source="TOOL_GOOGLE_NEWS", timestamp_utc=f"2026-12-02T00:{i:02d}:00Z", summary=f"Unrelated sports headline #{i}")
    pkt.add(source="TOOL_BING_NEWS", timestamp_utc="2026-12-02T12:00:00Z", summary="BTCUSDT crypto ETF flows see record liquidation spike")

    rendered = pkt.render_prompt_block(max_items=6)
    assert "[E1]" in rendered and "[E2]" in rendered and "[E3]" in rendered
    assert "[E19]" in rendered
    assert "Compact-model focus mode" in rendered


def test_compact_local_model_triggers_two_sample_self_consistency(tmp_path: Path) -> None:
    """验证识别到 9B 小模型时自动启用 2 路微温自洽采样并融合概率均值。"""

    class _MockCompact9B:
        def __init__(self) -> None:
            self.temps: list[float | None] = []
            self.schemas: list[str] = []
            self.bull_calls = 0

        def is_compact_local_model(self) -> bool:
            return True

        def complete_json(
            self,
            system_prompt: str,
            user_prompt: str,
            *,
            max_tokens: int = 500,
            json_schema: dict | None = None,
            schema_name: str = "",
            temperature_override: float | None = None,
        ) -> dict:
            self.temps.append(temperature_override)
            self.schemas.append(schema_name)
            if "Behavioral Finance & Macro Narrative Detective" in system_prompt:
                return {"sub_questions": ["Q1"], "tool_calls": []}
            if "Evidence Auditor" in system_prompt:
                return {"need_more": False, "gap_reason": "", "tool_calls": []}
            if "NarrativeBull" in system_prompt:
                self.bull_calls += 1
                prob = 0.40 if self.bull_calls == 1 else 0.60
                return {
                    "reasoning_steps": ["step 1", "step 2"],
                    "narrative_regime": "RATIONAL_RANGE",
                    "crowd_mania_score": 40 if self.bull_calls == 1 else 50,
                    "downside_risk_prob": prob,
                    "confidence": 0.72,
                    "headline_zh": "市场处于理性区间",
                    "invalidation_trigger": "若跌破关键均线",
                    "rationale": "依据 E1 客观锚点评估。",
                    "cited_evidence_ids": ["E1"],
                }
            return {
                "reasoning_steps": ["red step 1"],
                "crowd_mania_score": 44,
                "downside_risk_prob": 0.52,
                "confidence": 0.70,
                "rationale": "红队依据 E1 提示波动风险。",
                "cited_evidence_ids": ["E1"],
            }

    mock_9b = _MockCompact9B()
    agent = MarketNarrativeRegimeAgent(
        arena_path=tmp_path / "arena.json",
        memory_path=tmp_path / "mem.jsonl",
        cache_dir=tmp_path,
        llm_client=mock_9b,
        fetcher=lambda u, t: b"{}",
    )
    rep = agent.investigate(domain="tradfi", symbol="SPY", use_llm=True, record_arena=False)
    assert rep["ok"] is True
    assert rep["compact_local_optimized"] is True
    assert rep["self_consistency_samples"] == 2
    assert rep["bull_opinion"]["prob_yes"] == 0.5  # (0.40 + 0.60) / 2
    assert 0.10 in mock_9b.temps and 0.30 in mock_9b.temps
    assert "narrative_bull" in mock_9b.schemas and "narrative_bull_sc2" in mock_9b.schemas


def test_should_hot_reload_paper_triggers_on_llm_model_change() -> None:
    """验证模拟盘在网页切换 AI 模型（如 27b -> 9b 或 ollama -> deepseek）时触发无缝热重载，实盘严禁热重载。"""
    from quant_system.engine.runner import should_hot_reload_paper

    assert should_hot_reload_paper(
        mode="paper",
        fake_data=False,
        once=False,
        pinned_venue=None,
        pinned_strategy=None,
        custom_settings=None,
        current_venue="schwab",
        current_strategy="intraday_pulse",
        latest_venue="schwab",
        latest_strategy="intraday_pulse",
        current_llm_sig=("ollama", "qwen3.8:27b", "", True, 15.0, 90),
        latest_llm_sig=("ollama", "qwen3.5:9b", "", True, 15.0, 60),
    ) is True

    # 实盘严禁热重载
    assert should_hot_reload_paper(
        mode="live",
        fake_data=False,
        once=False,
        pinned_venue=None,
        pinned_strategy=None,
        custom_settings=None,
        current_venue="schwab",
        current_strategy="intraday_pulse",
        latest_venue="schwab",
        latest_strategy="intraday_pulse",
        current_llm_sig=("ollama", "qwen3.8:27b", "", True, 15.0, 90),
        latest_llm_sig=("ollama", "qwen3.5:9b", "", True, 15.0, 60),
    ) is False
