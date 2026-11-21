"""Strategy configs must set mcap_mode. This does not run a strategy."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "research"))

from data_layer.mcap_mode import McapModeError, V47_REPRODUCTION_ID, require_mcap_mode


class McapModeTest(unittest.TestCase):
    def test_missing_mode_fails(self):
        with self.assertRaises(McapModeError):
            require_mcap_mode({}, "v50")

    def test_v2_is_explicit(self):
        self.assertEqual(require_mcap_mode({"mcap_mode": "v2"}, "v50"), "v2")

    def test_other_modes_fail(self):
        for mode in ("v1", "legacy", ""):
            with self.assertRaises(McapModeError):
                require_mcap_mode({"mcap_mode": mode}, "v50")

    def test_legacy_only_for_v47_reproduction(self):
        config = {"mcap_mode": "legacy"}
        self.assertEqual(require_mcap_mode(config, V47_REPRODUCTION_ID), "legacy")
        with self.assertRaises(McapModeError):
            require_mcap_mode(config, "v47_fcf_yield_momentum_tuned")
        with self.assertRaises(McapModeError):
            require_mcap_mode({}, V47_REPRODUCTION_ID)

    def test_saved_protocols_are_explicit_v2(self):
        exp_dir = ROOT / "research" / "experiments"
        if not exp_dir.exists():
            self.skipTest("research/experiments 已归档到 archive/research_legacy/experiments")
        files = [
            path for path in exp_dir.glob("*/protocol.json")
            if "snapshot_v47_original" not in path.parts
        ]
        self.assertGreaterEqual(len(files), 1)
        for path in files:
            config = json.loads(path.read_text(encoding="utf-8"))
            strategy_id = path.parent.name
            self.assertEqual(require_mcap_mode(config, strategy_id), "v2")


if __name__ == "__main__":
    unittest.main()
