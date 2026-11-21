"""v2 通过标准。不改 v1 原文。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.gate import (
    FROZEN_PROMOTION,
    FROZEN_PROMOTION_V2,
    FROZEN_PROMOTION_V2_EFFECTIVE_AT,
    FROZEN_PROMOTION_V2_REASON,
)

V1_ORIGINAL = (
    "进入下一阶段需同时满足，连续 4 周：订单与预期逐笔一致；对账零差异；"
    "熔断在实盘环境下至少演练 1 次且有效；至少完成 1 次 7 天重登；"
    "无任何未预期的订单或持仓。",
    "金额不因盈亏提高。提高金额的唯一条件是存在一个已通过登记与自查的策略，"
    "并在 RUNBOOK 写明新的金额上限。没有这样的策略，金额保持不变。",
    "占位仓位不是策略。自买入成交日起满 7 个日历日后的下一交易日，"
    "用限价单卖出这 1 股。未满 7 日继续持有，不因盈亏卖出，也不加仓。"
    "卖出后若仍无已通过登记与自查的策略，不再买入。",
)


class PromotionV2Test(unittest.TestCase):
    def test_v1_text_is_unchanged(self):
        self.assertEqual(FROZEN_PROMOTION, V1_ORIGINAL)

    def test_v2_is_separate_and_written_down(self):
        text = (ROOT / "research" / "live_pilot" / "PROMOTION_V2.md").read_text(encoding="utf-8")
        self.assertIn(FROZEN_PROMOTION_V2_REASON, text.replace("\n", ""))
        self.assertIn(FROZEN_PROMOTION_V2_EFFECTIVE_AT, text)
        for line in FROZEN_PROMOTION_V2:
            self.assertIn(line, text.replace("\n", ""))
        self.assertIn("4 周", FROZEN_PROMOTION_V2[1])
        self.assertIn("不在第 7 天卖出", FROZEN_PROMOTION_V2[1])
        self.assertIn("发送口存在后适用", FROZEN_PROMOTION_V2[4])
        self.assertNotEqual(FROZEN_PROMOTION_V2, FROZEN_PROMOTION)


if __name__ == "__main__":
    unittest.main()
