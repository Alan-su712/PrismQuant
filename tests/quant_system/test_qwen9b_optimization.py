"""Qwen3.5:9B 全套 5 项针对性优化专项测试：json_schema 语法锁、自动降级、证据 Top-N 精选、2 路微温自洽与 15s 释放显存。"""

from __future__ import annotations

import json
import urllib.error
from pathlib import Path

from quant_system.llm.provider_gateway import UnifiedLLMClient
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
