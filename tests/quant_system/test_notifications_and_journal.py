"""通知系统与交易日志读取回归测试（隔离 MCP 审计污染 + 防 loop 冲刷交易通知）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.dashboard.status_builder import build_status_payload
from quant_system.engine.journal import Journal


def test_journal_ignores_non_daily_audit_files_and_preserves_trade_events(tmp_path: Path):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    # 写入 80 条字母序排在 '2026-' 之后的 MCP 审计日志（曾导致 recent_events 被完全截胡）
    mcp_file = logs_dir / "agent_mcp_audit.jsonl"
    mcp_lines = [
        json.dumps({"event": "AGENT_MCP_TOOL_CALL", "tool": f"tool_{i}"})
        for i in range(80)
    ]
    mcp_file.write_text("\n".join(mcp_lines) + "\n", encoding="utf-8")

    j = Journal(logs_dir)
    t0 = datetime(2026, 12, 7, 12, 7, 0, tzinfo=timezone.utc)
    j.record("order", {"symbol": "SHY", "side": "BUY", "quantity": 92.2168, "limit_price": 81.33}, now=t0)
    j.record("fill", {"symbol": "SHY", "side": "BUY", "quantity": 92.2168, "price": 81.33, "notional": 7500.0}, now=t0 + timedelta(seconds=60))

    # 再写入 80 条高频 loop 心跳，验证 recent_trade_events 与 build_status_payload 仍保留交易事件
    for i in range(80):
        j.record("loop", {"mode": "paper", "tick": i}, now=t0 + timedelta(minutes=2 + i))

    recent = j.recent_events(limit=50)
    assert len(recent) == 50
    assert all(ev.get("event") != "AGENT_MCP_TOOL_CALL" for ev in recent)

    trades = j.recent_trade_events(limit=25)
    assert [e["event"] for e in trades] == ["order", "fill"]
    assert trades[0]["data"]["symbol"] == "SHY"
    assert trades[1]["data"]["price"] == 81.33

    payload = build_status_payload(
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        live_ledger_path=tmp_path / "live_ledger.json",
        logs_dir=logs_dir,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        validation_path=tmp_path / "validation.json",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.json",
    )
    ev_types = [e.get("event") for e in payload["events"]]
    assert "AGENT_MCP_TOOL_CALL" not in ev_types
    assert "order" in ev_types
    assert "fill" in ev_types
