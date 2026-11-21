"""预检只用传入的假状态，不停用真实任务。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.preflight import PreflightRefused, evaluate


class PreflightTest(unittest.TestCase):
    def test_disabled_and_idle_passes(self):
        evaluate(
            {"AIQuant-V47-Forward": "Disabled", "AIQuant-Console": "Disabled"},
            ["python other.py"],
        )

    def test_ready_running_or_live_process_refuses(self):
        with self.assertRaises(PreflightRefused):
            evaluate({"AIQuant-V47-Forward": "Ready", "AIQuant-Console": "Disabled"}, [])
        with self.assertRaises(PreflightRefused):
            evaluate({"AIQuant-V47-Forward": "Disabled", "AIQuant-Console": "Running"}, [])
        with self.assertRaises(PreflightRefused):
            evaluate(
                {"AIQuant-V47-Forward": "Disabled", "AIQuant-Console": "Disabled"},
                [r"python F:\AI Quant\console\serve_console.py"],
            )
        with self.assertRaises(PreflightRefused):
            evaluate(
                {"AIQuant-V47-Forward": "Disabled", "AIQuant-Console": "Disabled"},
                [r"pythonw F:\AI Quant\research\v47_forward_paper.py"],
            )


if __name__ == "__main__":
    unittest.main()
