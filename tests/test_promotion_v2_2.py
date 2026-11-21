"""v2.2 补充。不改 v1、v2、v2.1 的测试文件。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.gate import FROZEN_PROMOTION, FROZEN_PROMOTION_V2, FROZEN_PROMOTION_V2_1


class PromotionV22Test(unittest.TestCase):
    def test_v2_2_premises_are_written(self):
        text = (ROOT / "research" / "live_pilot" / "PROMOTION_V2_2.md").read_text(encoding="utf-8")
        self.assertIn("LLM 输出不得成为下单输入，除非有写死的上下限与人工确认。", text)
        self.assertIn("7 天重登的成败只由对账工具记录，后台任务的令牌使用不计入。", text)

    def test_earlier_frozen_text_remains(self):
        self.assertIn("满 7 个日历日", FROZEN_PROMOTION[2])
        self.assertIn("不在第 7 天卖出", FROZEN_PROMOTION_V2[1])
        self.assertIn("买入成交日", FROZEN_PROMOTION_V2_1[0])
        self.assertTrue((ROOT / "research" / "live_pilot" / "PROMOTION_V2.md").is_file())
        self.assertTrue((ROOT / "research" / "live_pilot" / "PROMOTION_V2_1.md").is_file())


if __name__ == "__main__":
    unittest.main()
