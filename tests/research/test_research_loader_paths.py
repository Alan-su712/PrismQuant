"""默认研究数据加载器不指向 Lean/Data。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research"))

from data_layer.paths import (
    COMPANYFACTS_DERIVED,
    DATA_DIR,
    DERIVED_READY,
    FINSABER_GLOB,
    companyfacts_path,
)


class ResearchLoaderPathTest(unittest.TestCase):
    def test_default_loaders_do_not_read_lean_data(self):
        loader_files = [
            ROOT / "research" / "data_layer" / "paths.py",
            ROOT / "research" / "data_layer" / "prices.py",
            ROOT / "research" / "data_layer" / "store.py",
            ROOT / "research" / "data_layer" / "build_panel.py",
            ROOT / "research" / "data_layer" / "guard.py",
        ]
        for path in loader_files:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("Lean", text)
            self.assertNotIn("lean/data", text.lower())
        self.assertEqual(DATA_DIR, ROOT / "data_clean" / "pre2025")
        self.assertNotIn("Lean", str(DATA_DIR))
        self.assertNotIn("Lean", FINSABER_GLOB)
        self.assertNotIn("Lean", str(COMPANYFACTS_DERIVED))
        if DERIVED_READY.exists() and COMPANYFACTS_DERIVED.exists():
            facts = companyfacts_path("v2")
            self.assertNotIn("Lean", str(facts))
        else:
            with self.assertRaises(FileNotFoundError):
                companyfacts_path("v2")


if __name__ == "__main__":
    unittest.main()
