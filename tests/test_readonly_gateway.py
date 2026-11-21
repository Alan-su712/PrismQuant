"""只读封装不得带上下单方法，也不得调用非 GET。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.readonly_api import ReadOnlyError, ReadOnlyGateway
from live_pilot.reconcile import ReconcileRefused, pull_readonly


class ReadOnlyGatewayTest(unittest.TestCase):
    def test_public_names_have_no_order_verbs(self):
        public = [name for name in dir(ReadOnlyGateway) if not name.startswith("_")]
        self.assertIn("get_account", public)
        self.assertIn("get_orders", public)
        for name in public:
            lowered = name.lower()
            self.assertNotIn("place", lowered)
            self.assertNotIn("replace", lowered)
            self.assertNotIn("cancel", lowered)

    def test_source_is_get_only_and_imports_no_order_module(self):
        source = (ROOT / "research" / "live_pilot" / "readonly_api.py").read_text(encoding="utf-8")
        reconcile = (ROOT / "research" / "live_pilot" / "reconcile.py").read_text(encoding="utf-8")
        for text in (source, reconcile):
            for banned in (
                "import schwab",
                "import live_trading",
                "import requests",
                "import httpx",
                "place_order",
                "replace_order",
                "cancel_order",
                ".post(",
                ".put(",
                ".delete(",
                ".patch(",
                'method="POST"',
                "method='POST'",
            ):
                self.assertNotIn(banned, text)
        self.assertIn('"GET"', source)
        self.assertNotIn("POST", source)

    def test_gateway_calls_only_get_and_rejects_a_full_client(self):
        seen = []

        def getter(method, path, params):
            seen.append((method, path.endswith("/orders"), params))
            return {"method": method}

        gateway = ReadOnlyGateway(getter)
        gateway.get_account("REPLAY")
        gateway.get_orders("REPLAY")
        self.assertEqual([row[0] for row in seen], ["GET", "GET"])
        self.assertEqual(seen[0][2], {"fields": "positions"})
        self.assertTrue(seen[1][1])
        with self.assertRaises(ReadOnlyError):
            ReadOnlyGateway(None).get_account("REPLAY")

        class FullClient:
            def place_order(self):
                raise AssertionError("must not be called")

        with self.assertRaises(ReconcileRefused):
            pull_readonly(FullClient(), "REPLAY")


if __name__ == "__main__":
    unittest.main()
