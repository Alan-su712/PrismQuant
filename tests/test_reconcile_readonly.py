"""只读对账工具：确认栏为否，只用回放。"""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.reconcile import connect_readonly, main, replay_drill, ReconcileRefused


class ReconcileReadonlyTest(unittest.TestCase):
    def test_source_has_no_send_and_imports_no_order_module(self):
        source = (ROOT / "research" / "live_pilot" / "reconcile.py").read_text(encoding="utf-8")
        for name in (
            "place_order",
            "preview_order",
            "cancel_order",
            "import live_trading",
            "import schwab",
            "import requests",
            "import httpx",
            "import urllib",
        ):
            self.assertNotIn(name, source)
        self.assertNotIn("def send", source)
        self.assertNotIn("def transmit", source)

    def test_connect_refuses_and_cli_does_not_connect(self):
        with self.assertRaisesRegex(ReconcileRefused, "未连接"):
            connect_readonly()
        self.assertEqual(main(["--readonly-confirmed"]), 2)
        self.assertEqual(main(["--live"]), 2)
        self.assertEqual(main([]), 2)

    def test_replay_appends_redacted_log_and_highlights_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "replay.jsonl"
            views = replay_drill(path)
            first_text = path.read_text(encoding="utf-8")
            self.assertTrue(first_text.endswith("\n"))
            replay_drill(path)
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.startswith(first_text))
            lines = [json.loads(line) for line in first_text.splitlines()]
            self.assertEqual(len(lines), 2)
            self.assertEqual(lines[0]["account"], "****1234")
            self.assertEqual(lines[0]["positions"], [])
            self.assertEqual(lines[1]["positions"], [{"symbol": "PLACEHOLDER", "quantity": 1}])
            self.assertEqual(lines[0]["token_remaining"], "未验证")
            self.assertNotIn("10.00", text)
            self.assertNotIn("share_of_funds", text)
            self.assertNotIn("REPLAY00001234", text)
            self.assertEqual(views[0]["highlight"], "无上一条")
            self.assertEqual(views[1]["highlight"], "持仓或未成交订单与上一条不同")
            self.assertEqual(views[0]["share_of_funds"], "0.1")
            self.assertFalse(views[0]["connected"])
            self.assertNotIn("latest", views[0])


if __name__ == "__main__":
    unittest.main()
