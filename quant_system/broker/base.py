"""券商统一协议与标准化行情/持仓/订单数据结构。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol


class BrokerError(RuntimeError):
    """券商调用或账本校验异常。"""

    def __init__(self, category: str, message: str):
        self.category = category
        super().__init__(message)


@dataclass(frozen=True)
class Quote:
    """实时盘口报价。"""

    symbol: str
    bid: float
    ask: float
    last: float
    timestamp: datetime

    @property
    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2.0
        if self.last > 0:
            return self.last
        return max(self.bid, self.ask, 0.0)

    @property
    def spread_bps(self) -> float:
        if self.bid <= 0 or self.ask <= 0 or self.ask < self.bid:
            return float("inf")
        mid = (self.bid + self.ask) / 2.0
        if mid <= 0:
            return float("inf")
        return (self.ask - self.bid) / mid * 10_000.0

    def age_seconds(self, now: datetime) -> float:
        ts = self.timestamp if self.timestamp.tzinfo else self.timestamp.replace(tzinfo=timezone.utc)
        ref = now if now.tzinfo else now.replace(tzinfo=timezone.utc)
        return (ref - ts).total_seconds()


@dataclass(frozen=True)
class Position:
    """账户当前持仓。"""

    symbol: str
    quantity: float
    avg_price: float
    market_value: float = 0.0


@dataclass(frozen=True)
class OpenOrder:
    """未完结委托单。"""

    order_id: str
    symbol: str
    side: str
    quantity: float
    filled_quantity: float
    limit_price: float
    status: str
    created_at: datetime


class Broker(Protocol):
    """模拟盘与实盘共同遵守的最小交易接口。"""

    def cash(self) -> float: ...

    def positions(self) -> dict[str, Position]: ...

    def open_orders(self) -> list[OpenOrder]: ...

    def submit_limit(self, symbol: str, side: str, qty: float, limit_price: float) -> str: ...

    def cancel(self, order_id: str) -> None: ...

    def sync(self, quotes: dict[str, Quote] | None = None) -> None: ...
