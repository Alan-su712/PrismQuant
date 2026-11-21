"""预期状态对账。确认栏为否，只用回放，不连接。"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.reconcile import ReconcileRefused, load_expected, main, reconcile_expected


def _expected(**overrides):
    body = {
        "date": "2010-01-04",
        "account_last4": "1234",
        "symbol": "PLACEHOLDER",
        "side": "BUY",
        "quantity": 1,
        "limit_price": "10.00",
        "expected_positions": [{"symbol": "PLACEHOLDER", "quantity": 1}],
        "expected_open_orders": [],
    }
    body.update(overrides)
    return body


class ExpectedStateTest(unittest.TestCase):
    def test_match_records_time_and_unverified_token(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            expected = folder / "expected_state.json"
            expected.write_text(json.dumps(_expected()), encoding="utf-8")
            log = folder / "log.jsonl"
            view = reconcile_expected(
                expected,
                {
                    "account_last4": "1234",
                    "positions": [{"symbol": "PLACEHOLDER", "quantity": 1}],
                    "open_orders": [],
                },
                log,
                now="2010-01-04T16:00:00",
            )
            self.assertEqual(view["diffs"], [])
            self.assertTrue(view["consistent_with_expected"])
            self.assertEqual(view["token_remaining"], "未验证")
            self.assertEqual(view["time"], "2010-01-04T16:00:00")
            self.assertEqual(view["account"], "****1234")
            self.assertFalse(view["connected"])
            saved = log.read_text(encoding="utf-8")
            self.assertNotIn("10.00", saved)
            self.assertNotIn("limit_price", saved)

    def test_position_mismatch_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            expected = folder / "expected_state.json"
            expected.write_text(json.dumps(_expected()), encoding="utf-8")
            view = reconcile_expected(
                expected,
                {
                    "account_last4": "1234",
                    "positions": [{"symbol": "PLACEHOLDER", "quantity": 0}],
                    "open_orders": [],
                },
                folder / "log.jsonl",
                now="2010-01-04T16:01:00",
            )
            self.assertFalse(view["consistent_with_expected"])
            self.assertTrue(any("持仓不符" in item for item in view["diffs"]))

    def test_extra_order_alerts(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            expected = folder / "expected_state.json"
            expected.write_text(json.dumps(_expected()), encoding="utf-8")
            view = reconcile_expected(
                expected,
                {
                    "account_last4": "1234",
                    "positions": [{"symbol": "PLACEHOLDER", "quantity": 1}],
                    "open_orders": [{"symbol": "PLACEHOLDER", "side": "SELL", "quantity": 1}],
                },
                folder / "log.jsonl",
                now="2010-01-04T16:02:00",
            )
            self.assertFalse(view["consistent_with_expected"])
            self.assertTrue(any(item.startswith("多出订单") for item in view["diffs"]))

    def test_missing_file_refuses(self):
        with tempfile.TemporaryDirectory() as folder:
            missing = Path(folder) / "expected_state.json"
            with self.assertRaises(ReconcileRefused) as caught:
                load_expected(missing)
            self.assertIn("请先手写", str(caught.exception))
            previous = os.getcwd()
            os.chdir(folder)
            try:
                self.assertEqual(main(["--replay"]), 2)
            finally:
                os.chdir(previous)


if __name__ == "__main__":
    unittest.main()
