"""命令行风险提示只认同一份状态快照，缺资料不推断绿灯。"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from io import StringIO

import pytest

from quant_system.cli import telemetry_cmds
from quant_system.cli.console import QuantDeveloperConsole


def _sample(tmp_path, state, **config):
    lines = []
    app = QuantDeveloperConsole(config_path=tmp_path / "settings.json", logs_dir=tmp_path / "logs",
                                use_rich=False, print_fn=lines.append, initial_lang="zh-CN")
    instant = datetime.now(timezone.utc) - timedelta(seconds=2)
    state.setdefault("updated_at", instant.isoformat())
    if isinstance(state.get("llm"), dict):
        state["llm"].setdefault("last_refresh_at", instant.isoformat())
    cfg = {"llm_enabled": True, "llm_max_age_minutes": 60, "paper_capital_usd": 10000., "venue": "schwab", "strategy_mode": "allweather_hrp_dual_mom",
           "llm_model": "本地", **config}
    app._collect_status_data = lambda: {
        "config": cfg, "status": state, "ledger": {}, "perp_paper": None, "kill_switch": False,
        "paper_progress": {"calendar_days": 1, "min_calendar_days": 90},
    }
    return app, lines


def test_watch_uses_the_snapshot_and_keeps_zero(tmp_path, monkeypatch):
    console = pytest.importorskip("rich.console")
    state = {
        "signals": {"_swing": {"reason": "暂不评分"}, "AAA": {"score": 7.}, "BBB": {},
                    "CCC": {"score": 0.}, "DDD": {"score": None}},
        "llm": {"fresh": True, "lights": {"AAA": {"light": "red"}, "CCC": {"light": "yellow"}}},
    }
    app, _ = _sample(tmp_path, state)
    app.use_rich = True
    app.console = console.Console(file=StringIO(), width=152, record=True)

    def one_frame(panel, **kw):
        kw["console"].print(panel)
        raise KeyboardInterrupt

    monkeypatch.setattr(telemetry_cmds, "_RichLive", one_frame)
    assert app._cmd_watch([], False) == 0
    text = app.console.export_text()
    assert "AAA 7.0 红" in text and "CCC 0.0 黄" in text
    assert "BBB — —" in text and "DDD — —" in text
    assert text.index("CCC") < text.index("BBB") and "_swing" not in text
    assert "暂不评分" in text and "绿灯" not in text


@pytest.mark.parametrize("evidence,expected", [
    ({"fresh": True, "lights": {"AAA": {"light": "green"}}}, "绿灯"),
    ({"fresh": True, "lights": {"AAA": {"light": "red"}}}, "红灯"),
    ({"fresh": True, "lights": {"AAA": {"light": "yellow"}}}, "黄灯"),
    ({"fresh": False, "lights": {"AAA": {"light": "green"}}}, "—"),
    ({"fresh": "false", "lights": {"AAA": {"light": "green"}}}, "—"),
    ({"fresh": True, "lights": {"BBB": {"light": "green"}}}, "—"),
    ({"fresh": True, "lights": {"AAA": {"light": "unknown"}}}, "—"),
    ({"fresh": True, "lights": []}, "—"),
    (None, "—"),
])
def test_signal_rows_and_unchanged_json(tmp_path, evidence, expected):
    signals = {"_swing": {"reason": "报价不足"}, "AAA": {"score": 0., "llm_light": "green"}}
    app, lines = _sample(tmp_path, {"signals": signals, "llm": evidence})
    assert app._cmd_signals([], True) == 0
    assert json.loads(lines.pop()) == signals and not lines
    rows = []
    app.out_table = lambda title, columns, data: rows.extend(data)
    assert app._cmd_signals([], False) == 0
    assert len(rows) == 1 and rows[0][0] == "AAA" and rows[0][3:5] == ["0.00", expected]
    assert "报价不足" in "".join(lines)


@pytest.mark.parametrize("case", ["partial", "late", "future", "missing", "invalid", "disabled", "old", "conflict"])
def test_status_cannot_certify_the_light(tmp_path, case):
    instant = datetime.now(timezone.utc) - timedelta(seconds=2)
    light = "green" if case == "conflict" else "red"
    report = {"fresh": True, "lights": {"AAA": {"light": light}}}
    state = {"signals": {"AAA": {}}, "llm": report, "updated_at": instant.isoformat()}
    if case == "partial":
        report["last_error"] = "部分失败"
    elif case == "late":
        report["last_refresh_at"] = (instant + timedelta(microseconds=1)).isoformat()
    elif case == "future":
        state["updated_at"] = (instant + timedelta(days=1)).isoformat()
    elif case == "missing":
        report["last_refresh_at"] = ""
    elif case == "invalid":
        state["updated_at"] = instant.replace(tzinfo=None).isoformat()
    elif case == "old":
        report["last_refresh_at"] = (instant - timedelta(hours=2)).isoformat()
    elif case == "conflict":
        state["signals"]["AAA"]["llm_light"] = "red"
    app, _ = _sample(tmp_path, state, llm_enabled=case != "disabled")
    rows = []
    app.out_table = lambda title, columns, data: rows.extend(data)
    assert app._cmd_signals([], False) == 0
    assert rows[0][4] == "—"
