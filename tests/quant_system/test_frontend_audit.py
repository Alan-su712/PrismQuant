"""前端可维护性审计脚本的契约测试（只读，不修改运行时资源）。"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "frontend_audit.py"
EXPECTED_ORDER = [
    "i18n.js",
    "kline_chart.js",
    "research_os.js",
    "trading_terminal.js",
    "risk_center.js",
    "app_core.js",
    "frontier_lab.js",
    "settings_extras.js",
    "app_panels.js",
]


def _report() -> dict:
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(ROOT), "--json"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=180,
    )
    assert proc.returncode == 0, f"frontend_audit 失败: {proc.stderr}"
    return json.loads(proc.stdout)


def test_audit_lists_all_dashboard_scripts_and_load_order():
    report = _report()
    files = {f["file"] for f in report["files"]}
    assert files == set(EXPECTED_ORDER)
    assert report["load_order"] == EXPECTED_ORDER
    for f in report["files"]:
        assert f["bytes"] > 0
        assert f["lines"] > 0
        assert f["top_level_functions"] >= 0


def test_all_dom_i18n_keys_are_defined_in_zh_cn_dictionary():
    report = _report()
    i18n = report["i18n"]
    assert i18n.get("error") is None, i18n
    # 看板 DOM 键数量级保护：目前约 881 个
    assert len(i18n["dom_keys"]) >= 120
    assert i18n["missing_keys"] == [], i18n["missing_keys"][:20]


def test_frontend_budget_passes():
    report = _report()
    budget = report["budget"]
    assert budget["ok"] is True, budget["fails"]
    assert report["ok"] is True


def test_frontend_docs_exist_and_cover_all_modules():
    doc = (ROOT / "docs" / "FRONTEND.md").read_text(encoding="utf-8")
    for name in EXPECTED_ORDER:
        assert name in doc
    assert "frontend_audit.py" in doc
