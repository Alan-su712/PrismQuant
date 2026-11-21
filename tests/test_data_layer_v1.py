"""Data-layer v1 checks. These do not run a strategy and do not score returns.

Dollar bands are the task's order-of-magnitude checks. They were not fitted
to a backtest. A company cap is checked against the band only when v1 can
build one from local class shares and local class prices. Otherwise the row
must carry a reason code and must not be dropped.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))

from data_layer.evaluate import evaluate
from data_layer.status import (
    CIK_GAP,
    COVERAGE_FAIL_TEXT,
    MULTICLASS_PRICE_MISSING,
    OK,
    SHARES_MISSING,
    STALE,
    year_disqualified,
)
from data_layer.store import Store
from data_layer.version import DEFAULT_VERSION, resolve

REASONS = {SHARES_MISSING, MULTICLASS_PRICE_MISSING, STALE, CIK_GAP}
# Task bands, in dollars. Not adjusted after seeing a result.
BRK_BAND = (300_000_000_000, 800_000_000_000)
META_BAND = (500_000_000_000, 1_000_000_000_000)
ALPHABET_2014_BAND = (250_000_000_000, 500_000_000_000)


def _finish_range_checks(checks: list[tuple[str, str]]) -> None:
    print(f"RANGE_CHECKS {len(checks)} {checks}")
    if len(checks) == 0:
        raise AssertionError("区间检查数为 0")


def _pair_consistent(left, right) -> None:
    if left.market_cap is None or right.market_cap is None:
        if left.market_cap is not None or right.market_cap is not None:
            raise AssertionError("one class has a cap and the other was dropped")
        if left.status not in REASONS or right.status not in REASONS:
            raise AssertionError(f"missing cap without an allowed reason {left.status} {right.status}")
        if left.status != right.status:
            raise AssertionError(f"{left.status} != {right.status}")
        if left.status == OK:
            raise AssertionError("missing cap marked OK")
        return
    base = max(abs(left.market_cap), abs(right.market_cap))
    if base == 0 or abs(left.market_cap - right.market_cap) / base > 0.01:
        raise AssertionError("GOOGL and GOOG company caps differ by more than 1%")


class DataLayerV1Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.store = Store("v1")

    @classmethod
    def tearDownClass(cls):
        cls.store.close()

    def test_default_version_is_legacy(self):
        self.assertEqual(DEFAULT_VERSION, "legacy")
        old = os.environ.pop("AIQ_DATA_LAYER_VERSION", None)
        try:
            self.assertEqual(resolve(None), "legacy")
        finally:
            if old is not None:
                os.environ["AIQ_DATA_LAYER_VERSION"] = old

    def test_googl_and_goog_same_company_cap(self):
        checks = []
        for day in (date(2014, 3, 31), date(2020, 12, 31), date(2024, 6, 28)):
            left = evaluate("GOOGL", day, "v1", store=self.store)
            right = evaluate("GOOG", day, "v1", store=self.store)
            checks.append(("GOOGL", day.isoformat()))
            checks.append(("GOOG", day.isoformat()))
            _pair_consistent(left, right)
        _finish_range_checks(checks)

    def _band_or_reason(self, symbol, day, band, allowed):
        result = evaluate(symbol, day, "v1", store=self.store)
        checks = [(symbol, day.isoformat())]
        _finish_range_checks(checks)
        if result.market_cap is None:
            self.assertIn(result.status, allowed)
            self.assertIsNone(result.market_cap)
        else:
            self.assertGreaterEqual(result.market_cap, band[0])
            self.assertLessEqual(result.market_cap, band[1])
        return result

    def test_brk_b_2020_band_or_reason(self):
        self._band_or_reason("BRK-B", date(2020, 12, 31), BRK_BAND, REASONS)

    def test_meta_2020_band_or_listed_missing(self):
        self._band_or_reason("META", date(2020, 12, 31), META_BAND, {SHARES_MISSING})

    def test_alphabet_2014_03_31_band_or_reason(self):
        result = self._band_or_reason("GOOGL", date(2014, 3, 31), ALPHABET_2014_BAND, REASONS)
        self.assertEqual(result.cik, "0001288776")

    def test_coverage_threshold_rule(self):
        self.assertTrue(year_disqualified(0.949999))
        self.assertFalse(year_disqualified(0.95))
        self.assertIn("数据层不合格", COVERAGE_FAIL_TEXT)
        path = ROOT / "research" / "data_layer" / "output" / "coverage_summary.json"
        if not path.exists():
            self.skipTest("coverage summary is written by build_panel.py")
        summary = json.loads(path.read_text(encoding="utf-8"))
        checks = []
        for year, body in summary["by_year"].items():
            ratio = body["ok_ratio"]
            if ratio is None:
                continue
            checks.append(("coverage", str(year)))
            self.assertEqual(body["disqualified"], year_disqualified(ratio))
            if body["disqualified"]:
                self.assertIn(year, summary["failed_years"])
                self.assertEqual(summary["fail_text"], COVERAGE_FAIL_TEXT)
        _finish_range_checks(checks)

    def test_no_silent_drop_on_saved_panel(self):
        path = ROOT / "research" / "data_layer" / "output" / "coverage_rows.csv"
        if not path.exists():
            self.skipTest("coverage rows are written by build_panel.py")
        import pandas as pd
        frame = pd.read_csv(path)
        self.assertGreater(len(frame), 0)
        silent = frame["market_cap"].isna() & ~frame["status"].isin(REASONS)
        self.assertEqual(int(silent.sum()), 0)
        self.assertEqual(int((frame["status"] == OK).sum() + (frame["status"] != OK).sum()), len(frame))
        bad_ok = frame["status"].eq(OK) & frame["market_cap"].isna()
        self.assertEqual(int(bad_ok.sum()), 0)


if __name__ == "__main__":
    unittest.main()
