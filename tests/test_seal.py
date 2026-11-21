"""Default loaders stay inside the pre-2025 extract and cannot open holdout."""

from __future__ import annotations

import re
import sys
import unittest
import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))
sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))

from data_layer.guard import (
    SAMPLE_END,
    OutOfRange,
    ensure_csv_dates,
    ensure_glob_max,
    ensure_parquet_max,
    ensure_price_dataset,
    reject_holdout,
)
from data_layer.paths import DATA_DIR, FINSABER_GLOB, companyfacts_path
from data_layer.prices import load_split_suffix

DATE_TOKEN = re.compile(rb'"(?:end|filed)"\s*:\s*"(\d{4}-\d{2}-\d{2})"')


def _csv_max(path: Path) -> date | None:
    latest = None
    with path.open(encoding="utf-8", newline="") as handle:
        header = handle.readline()
        if not header:
            return None
        for line in handle:
            text = line.split(",", 1)[0][:10]
            if len(text) != 10 or text[4] != "-" or text[7] != "-":
                continue
            try:
                day = date.fromisoformat(text)
            except ValueError:
                continue
            if latest is None or day > latest:
                latest = day
    return latest


class SealTest(unittest.TestCase):
    def test_default_price_loaders_end_by_2024(self):
        ensure_price_dataset(DATA_DIR)
        intervals = DATA_DIR / "membership_intervals.parquet"
        ensure_parquet_max(intervals, "start")
        ensure_parquet_max(intervals, "end")
        ensure_parquet_max(DATA_DIR / "members.parquet", "date")
        ensure_glob_max(FINSABER_GLOB, "date")
        suffix = load_split_suffix()
        self.assertIsInstance(suffix, dict)

    def test_default_companyfacts_end_by_2024(self):
        path = companyfacts_path("v2")
        reject_holdout(path)
        self.assertEqual(path, DATA_DIR / "companyfacts.zip")
        latest = None
        with zipfile.ZipFile(path) as archive:
            for name in archive.namelist():
                if name.endswith("/"):
                    continue
                blob = archive.read(name)
                for token in DATE_TOKEN.findall(blob):
                    day = date.fromisoformat(token.decode())
                    if latest is None or day > latest:
                        latest = day
                    if day > SAMPLE_END:
                        raise AssertionError(f"{name} has {day.isoformat()}")
        self.assertIsNotNone(latest)
        self.assertLessEqual(latest, SAMPLE_END)

    def test_default_schwab_extract_ends_by_2024(self):
        roots = (
            DATA_DIR / "schwab" / "daily",
            DATA_DIR / "schwab" / "minute",
            DATA_DIR / "schwab_all_stocks" / "daily",
        )
        seen = 0
        for root in roots:
            self.assertTrue(root.is_dir(), root)
            for path in root.glob("*.csv"):
                seen += 1
                latest = _csv_max(path)
                if latest is not None and latest > SAMPLE_END:
                    raise AssertionError(f"{path.name} max {latest.isoformat()}")
        self.assertGreater(seen, 0)

    def test_holdout_paths_cannot_be_opened(self):
        holdout = ROOT / "holdout"
        with self.assertRaises(OutOfRange):
            reject_holdout(holdout / "companyfacts_original.zip")
        with self.assertRaises(OutOfRange):
            ensure_parquet_max(holdout / "prices_from_2025.parquet", "date")
        with self.assertRaises(OutOfRange):
            ensure_csv_dates(holdout / "no_trade_days_from_2025.csv", ("date",))
        with self.assertRaises(OutOfRange):
            load_split_suffix(holdout / "prices_from_2025.parquet")


if __name__ == "__main__":
    unittest.main()
