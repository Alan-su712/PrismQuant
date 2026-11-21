"""v2.1 口径。不改 v1 与 v2 的测试文件。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.gate import (
    FROZEN_PROMOTION,
    FROZEN_PROMOTION_V2,
    FROZEN_PROMOTION_V2_1,
    FROZEN_PROMOTION_V2_1_REASON,
)

V2_ORIGINAL = (
    "生效时间：2026-11-09 17:15:23 +08:00。此前没有本试点的任何订单。",
    "a. 占位仓位：买入 1 股后持有至少 4 周，不在第 7 天卖出，期间不加仓；4 周后是否卖出另行决定，不因盈亏。",
    "b. 每周一次只读对账，连续 4 周逐笔一致、零差异。",
    "c. 4 周内至少一次 7 天重登，由只读工具触发并记录成败。",
    "d. 实盘熔断演练：当前没有发送口，标为“发送口存在后适用”，不计入本阶段通过标准。",
    "e. 无未预期订单或持仓。",
    "f. 金额规则与 v1 相同：不因盈亏提高；提高的唯一条件是存在已通过登记与自查的策略。",
)


class PromotionV21Test(unittest.TestCase):
    def test_v1_and_v2_constants_stay(self):
        self.assertEqual(len(FROZEN_PROMOTION), 3)
        self.assertIn("满 7 个日历日", FROZEN_PROMOTION[2])
        self.assertEqual(FROZEN_PROMOTION_V2, V2_ORIGINAL)

    def test_v2_1_text_is_written(self):
        text = (ROOT / "research" / "live_pilot" / "PROMOTION_V2_1.md").read_text(encoding="utf-8")
        self.assertIn(FROZEN_PROMOTION_V2_1_REASON, text)
        for line in FROZEN_PROMOTION_V2_1:
            self.assertIn(line, text)
        self.assertIn("买入成交日", FROZEN_PROMOTION_V2_1[0])
        self.assertIn("连续计数归零", FROZEN_PROMOTION_V2_1[1])
        self.assertIn("下单前预期状态", FROZEN_PROMOTION_V2_1[2])
        self.assertIn("不构成策略验证", FROZEN_PROMOTION_V2_1[3])
        self.assertIn("仍不计入本阶段", FROZEN_PROMOTION_V2_1[4])


if __name__ == "__main__":
    unittest.main()
