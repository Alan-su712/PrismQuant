"""v2 plausibility checks. v1 assertions are left as they were."""

from __future__ import annotations

import os
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))

from data_layer.evaluate import evaluate
from data_layer.plausibility import (
    MCAP_MIN_DOLLARS,
    cap_and_price_diverge,
    class_partner,
    share_ratio_jumps,
)
from data_layer.status import MULTICLASS_PRICE_MISSING, OK
from data_layer.store import Store
from data_layer.version import DEFAULT_VERSION, resolve


class PlausibilityRuleTest(unittest.TestCase):
    def test_thresholds_are_the_written_ones(self):
        self.assertEqual(MCAP_MIN_DOLLARS, 1_000_000_000)
        self.assertTrue(share_ratio_jumps(100, 301))
        self.assertTrue(share_ratio_jumps(300, 99))
        self.assertFalse(share_ratio_jumps(100, 300))
        self.assertFalse(share_ratio_jumps(300, 100))
        self.assertTrue(cap_and_price_diverge(4, 1))
        self.assertFalse(cap_and_price_diverge(2, 1))
        self.assertEqual(class_partner("BRK-B"), "BRK-A")
        self.assertEqual(class_partner("BRK-A"), "BRK-B")
        self.assertIsNone(class_partner("GOOGL"))

    def test_default_stays_legacy(self):
        self.assertEqual(DEFAULT_VERSION, "legacy")
        old = os.environ.pop("AIQ_DATA_LAYER_VERSION", None)
        try:
            self.assertEqual(resolve(None), "legacy")
            self.assertEqual(resolve("v1"), "v1")
            self.assertEqual(resolve("v2"), "v2")
        finally:
            if old is not None:
                os.environ["AIQ_DATA_LAYER_VERSION"] = old


class BerkshireClassTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store("v2")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def test_v1_2011_09_30_stays_ok(self):
        result = evaluate("BRK-B", date(2011, 9, 30), "v1", store=self.store, is_member=True)
        self.assertEqual(result.status, OK)
        self.assertIsNotNone(result.market_cap)

    def test_v2_2011_09_30_refuses_the_single_class_cap(self):
        result = evaluate("BRK-B", date(2011, 9, 30), "v2", store=self.store, is_member=True)
        self.assertEqual(result.status, MULTICLASS_PRICE_MISSING)
        self.assertIsNone(result.market_cap)
        self.assertTrue(result.multiclass)

    def test_v2_2020_12_31_uses_the_same_missing_partner_rule(self):
        result = evaluate("BRK-B", date(2020, 12, 31), "v2", store=self.store, is_member=True)
        self.assertEqual(result.status, MULTICLASS_PRICE_MISSING)
        self.assertIsNone(result.market_cap)


if __name__ == "__main__":
    unittest.main()
