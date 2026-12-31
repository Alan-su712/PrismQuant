"""行情数据稳定门面（low-level market data facade）。

内核（`prism_core`）、研究层（`research_os`）、交易终端（`trading_terminal`）都通过本模块
获取 K 线，**不直接 import `dashboard`**：终端层是最高层，内核反向依赖它会造成架构倒流，
也会让未来的 Web 重写无法解耦。

历史原因：抓取实现目前仍位于 `quant_system/dashboard/kline_service.py`（含 12 个数据源、
缓存与重采样）。本门面用函数内 lazy import 调用，既保持单一实现，又让依赖方向回到
“高层 → 低层”。后续把实现整体下沉到本模块时，调用方无需改动。
"""

from __future__ import annotations

from typing import Any

__all__ = ["fetch_market_klines", "resample_bars"]


def resample_bars(bars, interval):
    from quant_system.dashboard.kline_service import resample_bars as aggregate

    return aggregate(bars, interval)


def fetch_market_klines(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
    """按市场/标的/周期抓取 K 线（委托 dashboard.kline_service 的既有实现）。"""
    from quant_system.dashboard.kline_service import fetch_market_klines as _impl

    return _impl(*args, **kwargs)
