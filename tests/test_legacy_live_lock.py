"""默认配置下，旧下单入口必须拒绝。不设置解锁环境变量的正确值。"""

from __future__ import annotations

import os
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(r"F:\AI Quant")
sys.path.insert(0, str(ROOT / "research"))
sys.path.insert(0, str(ROOT / "console"))
sys.path.insert(0, str(ROOT / "schwab-api"))

# schwab-api 的登录模块在导入时拉取 pyotp 和 playwright。测试只调用已被锁住的方法，不启动浏览器。
if "pyotp" not in sys.modules:
    sys.modules["pyotp"] = types.ModuleType("pyotp")
if "vipaccess" not in sys.modules:
    vipaccess = types.ModuleType("vipaccess")
    vipaccess.provision = types.ModuleType("vipaccess.provision")
    sys.modules["vipaccess"] = vipaccess
if "playwright.async_api" not in sys.modules:
    playwright = types.ModuleType("playwright")
    async_api = types.ModuleType("playwright.async_api")
    async_api.async_playwright = lambda: None
    async_api.TimeoutError = type("TimeoutError", (Exception,), {})
    playwright.async_api = async_api
    stealth_pkg = types.ModuleType("playwright_stealth")
    stealth_mod = types.ModuleType("playwright_stealth.stealth")
    stealth_pkg.stealth_async = lambda *args, **kwargs: None
    stealth_mod.StealthConfig = object
    stealth_pkg.stealth = stealth_mod
    sys.modules["playwright"] = playwright
    sys.modules["playwright.async_api"] = async_api
    sys.modules["playwright_stealth"] = stealth_pkg
    sys.modules["playwright_stealth.stealth"] = stealth_mod

from live_pilot.legacy_lock import ENV_NAME, FLAG, LegacyLiveLocked, _VALUE, refuse_legacy_live
import live_trading
from schwab_api.schwab import Schwab


class Boom:
    def preview_order(self, *args, **kwargs):
        raise AssertionError("preview reached the broker")

    def place_order(self, *args, **kwargs):
        raise AssertionError("place reached the broker")


class LegacyLockTest(unittest.TestCase):
    def tearDown(self):
        os.environ.pop(ENV_NAME, None)

    def test_message_does_not_reveal_the_unlock_value(self):
        with self.assertRaises(LegacyLiveLocked) as caught:
            refuse_legacy_live("检查")
        text = str(caught.exception)
        self.assertNotIn(_VALUE, text)
        self.assertIn(ENV_NAME, text)
        self.assertIn(FLAG, text)
        self.assertIn("不会发送、修改或撤销订单", text)

    def test_wrong_value_plus_flag_still_refuses(self):
        os.environ[ENV_NAME] = "not-the-unlock"
        with self.assertRaises(LegacyLiveLocked):
            refuse_legacy_live("检查", argv=["python", FLAG])

    def test_console_entries_refuse_before_any_broker_call(self):
        broker = Boom()
        with self.assertRaises(live_trading.LiveTradingError) as preview:
            live_trading._broker_preview(broker, "hash", {}, "手动订单预览")
        with self.assertRaises(live_trading.LiveTradingError) as placed:
            live_trading._broker_place(broker, "hash", {}, "手动提交订单")
        with self.assertRaises(live_trading.LiveTradingError):
            live_trading.plan(100)
        with self.assertRaises(live_trading.LiveTradingError):
            live_trading.submit("plan", live_trading.CONFIRM_TEXT)
        with self.assertRaises(live_trading.LiveTradingError):
            live_trading.process_automation([], {})
        with self.assertRaises(live_trading.LiveTradingError):
            live_trading.configure_automation({
                "action": "enable",
                "confirmation": live_trading.AUTO_CONFIRM_TEXT,
            })
        for caught in (preview, placed):
            self.assertEqual(caught.exception.status_code, 403)
            self.assertIn("默认拒绝", str(caught.exception))
            self.assertNotIn(_VALUE, str(caught.exception))

    def test_schwab_api_order_methods_refuse(self):
        dummy = object()
        with self.assertRaises(LegacyLiveLocked):
            Schwab.trade(dummy, "SPY", "Buy", 1, 1)
        with self.assertRaises(LegacyLiveLocked):
            Schwab.trade_v2(dummy, "SPY", "Buy", 1, 1)
        with self.assertRaises(LegacyLiveLocked):
            Schwab.option_trade_v2(dummy, "LONG_CALL", ["SPY"], ["BUY"], [1], 1, 49)
        with self.assertRaises(LegacyLiveLocked):
            Schwab.cancel_order_v2(dummy, 1, 1)


if __name__ == "__main__":
    unittest.main()
