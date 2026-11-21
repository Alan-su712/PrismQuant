"""占位账户门禁的触发测试。不连接券商。"""

from __future__ import annotations

import sys
import unittest
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))

from live_pilot.drill import main
from live_pilot.gate import (
    FROZEN_PROMOTION,
    Book,
    PilotRefused,
    attempt_send,
    check_token,
    check_whitelist,
    limit,
    mask_account,
    reconcile,
    replay_drill,
    screen_order,
)


DAY = "2010-01-04"


def _order(book, **overrides):
    fields = {
        "account_hash": "REPLAY00001234",
        "symbol": "PLACEHOLDER",
        "instruction": "BUY",
        "quantity": 1,
        "order_type": "LIMIT",
        "limit_price": "10.00",
        "latest": "10.00",
        "account_funds": "100",
        "available_cash": "100",
        "day": DAY,
    }
    fields.update(overrides)
    return screen_order(book, **fields)


class IdentityTest(unittest.TestCase):
    def test_blank_hash_refuses(self):
        with self.assertRaisesRegex(PilotRefused, "账户白名单为空"):
            _order(Book(), account_hash="  ")

    def test_blank_symbol_refuses(self):
        with self.assertRaisesRegex(PilotRefused, "占位标的为空"):
            _order(Book(), symbol="")

    def test_entrypoint_refuses_without_identity(self):
        self.assertEqual(main([]), 2)

    def test_entrypoint_has_no_live_switch(self):
        self.assertEqual(main(["--live"]), 2)

    def test_mask_keeps_last_four(self):
        self.assertEqual(mask_account("REPLAY00001234"), "****1234")
        self.assertEqual(mask_account("ab"), "****")

    def test_other_account_is_not_echoed(self):
        with self.assertRaises(PilotRefused) as caught:
            check_whitelist("REPLAY00001234", "OTHERACCOUNT9999", [])
        self.assertNotIn("OTHERACCOUNT9999", str(caught.exception))
        self.assertNotIn("9999", str(caught.exception))

    def test_open_position_refuses(self):
        with self.assertRaisesRegex(PilotRefused, "持仓不为空"):
            check_whitelist("REPLAY00001234", "REPLAY00001234", [{"symbol": "X"}])


class RiskTriggerTest(unittest.TestCase):
    def test_notional_over_funds_refuses(self):
        with self.assertRaisesRegex(PilotRefused, "单笔金额"):
            _order(Book(), limit_price="80", latest="80", available_cash="40")

    def test_stage_cap_refuses_when_funds_are_larger(self):
        with self.assertRaisesRegex(PilotRefused, "单笔金额"):
            _order(Book(), limit_price="101", latest="101", account_funds="500", available_cash="500")

    def test_second_symbol_refuses(self):
        book = Book(symbol="PLACEHOLDER", shares=1, cash=Decimal("90"))
        with self.assertRaisesRegex(PilotRefused, "只能有一个标的"):
            _order(book, symbol="OTHER", instruction="SELL")

    def test_third_order_same_day_refuses(self):
        book = Book(symbol="PLACEHOLDER", shares=0, order_days=[DAY, DAY])
        with self.assertRaisesRegex(PilotRefused, "当日订单数已达 2"):
            _order(book)

    def test_limit_deviation_over_one_percent_refuses(self):
        with self.assertRaisesRegex(PilotRefused, "偏离最新价超过 1%"):
            _order(Book(), limit_price="10.11", latest="10.00")

    def test_limit_deviation_of_one_percent_is_allowed(self):
        preview = _order(Book(), limit_price="10.10", latest="10.00")
        self.assertEqual(preview["order"]["price"], "10.10")

    def test_exposure_over_funds_refuses(self):
        with self.assertRaisesRegex(PilotRefused, "总敞口"):
            _order(Book(), limit_price="100", latest="101", account_funds="100", available_cash="100")

    def test_fractional_and_non_limit_refuse(self):
        with self.assertRaisesRegex(PilotRefused, "整数 1"):
            _order(Book(), quantity=1.5)
        with self.assertRaisesRegex(PilotRefused, "整数 1"):
            _order(Book(), quantity=True)
        with self.assertRaisesRegex(PilotRefused, "限价单"):
            _order(Book(), order_type="MARKET")
        with self.assertRaisesRegex(PilotRefused, "整数 1"):
            _order(Book(), quantity=2)

    def test_breaker_default_rejects_every_send(self):
        book = Book()
        preview = _order(book)
        self.assertEqual(book.breaker, "停止")
        self.assertFalse(limit("live_send_enabled"))
        for _ in range(2):
            with self.assertRaisesRegex(PilotRefused, "熔断状态为停止"):
                attempt_send(book, preview)
        self.assertEqual(len(book.log), 2)
        self.assertTrue(all("未离开本机" in line for line in book.log))

    def test_running_breaker_still_cannot_send(self):
        book = Book(breaker="运行")
        preview = _order(book)
        with self.assertRaisesRegex(PilotRefused, "不发送订单"):
            attempt_send(book, preview)
        self.assertIn("LIVE_SEND_ENABLED", book.log[-1])


class TokenAndReplayTest(unittest.TestCase):
    def test_expired_refresh_refuses_with_reauth_guide(self):
        now = datetime(2024, 12, 31, 12, 0, 0)
        with self.assertRaises(PilotRefused) as caught:
            check_token(now, now + timedelta(minutes=20), now - timedelta(seconds=1))
        text = str(caught.exception)
        self.assertIn("connect_schwab.py", text)
        self.assertNotIn("access_token", text)
        self.assertNotIn("secret", text.lower())

    def test_refresh_inside_one_day_reminds_and_refuses(self):
        now = datetime(2024, 12, 31, 12, 0, 0)
        with self.assertRaisesRegex(PilotRefused, "24 小时"):
            check_token(now, now + timedelta(minutes=20), now + timedelta(hours=23))

    def test_replay_roundtrip_and_frozen_rules(self):
        result = replay_drill()
        self.assertEqual(result["account"], "****1234")
        self.assertEqual(result["reconcile_after_buy"], [])
        self.assertEqual(result["reconcile_after_sell"], [])
        self.assertEqual(result["shadow_shares"], 0)
        self.assertEqual(result["buy_preview"]["order"]["orderLegCollection"][0]["quantity"], 1)
        self.assertEqual(result["sell_preview"]["order"]["orderLegCollection"][0]["instruction"], "SELL")
        self.assertEqual(len(result["send_attempts"]), 2)
        self.assertIn("重新授权", result["token_drill"])
        self.assertEqual(len(FROZEN_PROMOTION), 3)
        self.assertIn("连续 4 周", FROZEN_PROMOTION[0])
        self.assertIn("金额不因盈亏提高", FROZEN_PROMOTION[1])
        self.assertIn("满 7 个日历日", FROZEN_PROMOTION[2])
        self.assertEqual(reconcile(1, 0, 1, 1), ["持仓差异 预期 1 实际 0"])

    def test_module_has_no_broker_client(self):
        source = (ROOT / "research" / "live_pilot" / "gate.py").read_text(encoding="utf-8")
        drill = (ROOT / "research" / "live_pilot" / "drill.py").read_text(encoding="utf-8")
        for name in ("place_order", "import schwab", "import httpx", "import requests", "import urllib"):
            self.assertNotIn(name, source)
            self.assertNotIn(name, drill)


if __name__ == "__main__":
    unittest.main()
