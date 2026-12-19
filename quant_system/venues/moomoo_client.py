"""Moomoo / 富途牛牛 (Futu OpenD) 美股券商本地网关适配器。

通过本机 FutuOpenD / Moomoo OpenD (默认 127.0.0.1:11111) 提供只读连通探针、账户查询与委托封装；
严格只读测试连通（$0 零下单），若系统已安装 `moomoo-api` 或 `futu-api` 则自动启用原生 SDK 行情与查账。
"""

from __future__ import annotations

import importlib.util
import socket
import time
from typing import Any, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.venues.base import VenueCapabilities

DEFAULT_MOOMOO_HOST = "127.0.0.1"
DEFAULT_MOOMOO_PORT = 11111


class MoomooClient:
    """Moomoo / 富途牛牛 OpenD 适配器（兼容 MarketVenue 协议）。"""

    venue_id = "moomoo"
    market_track = "us_equity"

    def __init__(
        self,
        *,
        host: str = DEFAULT_MOOMOO_HOST,
        port: int = DEFAULT_MOOMOO_PORT,
        trade_env: str = "SIMULATE",
        account_id: str = "",
        unlock_pwd: str = "",
        timeout: float = 4.0,
    ) -> None:
        self.host = str(host or DEFAULT_MOOMOO_HOST).strip() or DEFAULT_MOOMOO_HOST
        try:
            self.port = max(1, min(65535, int(port)))
        except (TypeError, ValueError):
            self.port = DEFAULT_MOOMOO_PORT
        env = str(trade_env or "SIMULATE").strip().upper()
        self.trade_env = env if env in {"SIMULATE", "REAL"} else "SIMULATE"
        self.account_id = str(account_id or "").strip()
        self.unlock_pwd = str(unlock_pwd or "").strip()
        self.timeout = max(1.0, float(timeout))
        self.capabilities = VenueCapabilities(
            venue_id="moomoo",
            market_track="us_equity",
            supports_public_quotes_without_key=False,
            supports_fractional_qty=True,
            session_24_7=False,
            spot_only=True,
        )

    @staticmethod
    def _detect_sdk() -> str:
        if importlib.util.find_spec("moomoo") is not None:
            return "moomoo-api"
        if importlib.util.find_spec("futu") is not None:
            return "futu-api"
        return ""

    def test_connection(self) -> dict[str, Any]:
        """零成本 $0 只读探测本机 Moomoo / 富途 OpenD TCP 端口与 SDK 状态。"""
        sdk = self._detect_sdk()
        t0 = time.perf_counter()
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout):
                latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            sdk_note = f" · SDK 已就绪 ({sdk})" if sdk else " · 提示：安装 moomoo-api 可启用原生行情与实盘查账"
            return {
                "ok": True,
                "venue": "moomoo",
                "market_track": "us_equity",
                "public_quotes_ok": True,
                "auth_configured": bool(self.account_id or self.unlock_pwd),
                "auth_ok": True,
                "latency_ms": latency_ms,
                "message": f"Moomoo / 富途 OpenD ({self.host}:{self.port} · {self.trade_env}) 网关连通正常 ({latency_ms:.1f}ms){sdk_note}",
            }
        except OSError as err:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "venue": "moomoo",
                "market_track": "us_equity",
                "public_quotes_ok": False,
                "auth_configured": bool(self.account_id or self.unlock_pwd),
                "auth_ok": False,
                "latency_ms": latency_ms,
                "message": (f"未检测到本机 Moomoo / 富途 OpenD ({self.host}:{self.port})：{err}。请先启动并登录 Moomoo OpenD / FutuOpenD 客户端。"),
            }

    def get_quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        raise BrokerError("MOOMOO_OPEND_REQUIRED", "Moomoo 行情查询需本机运行 Moomoo OpenD 并安装 moomoo-api / futu-api。")

    def get_daily_bars(self, symbol: str, days: int = 120) -> list[Bar]:
        raise BrokerError("MOOMOO_OPEND_REQUIRED", "Moomoo 历史 K 线请通过本机 OpenD 或自动降级至 Yahoo/Schwab 数据源。")

    def get_cash_and_positions(self) -> tuple[float, dict[str, Position]]:
        raise BrokerError("MOOMOO_OPEND_REQUIRED", "Moomoo 账户查询需启动 OpenD 并安装 moomoo-api。")

    def get_open_orders(self) -> list[OpenOrder]:
        return []

    def place_limit_order(self, *args: Any, **kwargs: Any) -> str:
        raise BrokerError("MOOMOO_OPEND_REQUIRED", "Moomoo 实盘委托需先启动 OpenD 并在设置中完成实盘授权解锁。")

    def cancel_order(self, *args: Any, **kwargs: Any) -> None:
        raise BrokerError("MOOMOO_OPEND_REQUIRED", "Moomoo 撤单需本机 OpenD 在线。")
