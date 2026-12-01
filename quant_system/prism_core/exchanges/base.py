"""多交易所统一衍生品适配器抽象协议与能力描述符（消除单所硬编码）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, ROUND_UP
import math
from typing import Any, Protocol

from quant_system.data.bars import Bar


def quantize_step(value: float, step: float, *, rounding: str = "down") -> float:
    """按交易所 stepSize / tickSize 精确规整数值，杜绝浮点尾数导致 -1111 精度拒单。"""
    val = float(value)
    st = float(step)
    if not math.isfinite(val) or val <= 0.0:
        return 0.0
    if not math.isfinite(st) or st <= 0.0:
        return val
    d_val = Decimal(str(val))
    d_step = Decimal(str(st)).normalize()
    rmode = {
        "down": ROUND_DOWN,
        "up": ROUND_UP,
        "nearest": ROUND_HALF_UP,
    }.get(str(rounding).lower(), ROUND_DOWN)
    units = (d_val / d_step).to_integral_value(rounding=rmode)
    return float((units * d_step).normalize())


def format_step_value(value: float, step: float, *, rounding: str = "down") -> str:
    """按 stepSize / tickSize 规整并格式化为无科学计数法的十进制字符串。"""
    val = float(value)
    st = float(step)
    if not math.isfinite(val) or val <= 0.0:
        return "0"
    if not math.isfinite(st) or st <= 0.0:
        return f"{val:.8f}".rstrip("0").rstrip(".") or "0"
    d_val = Decimal(str(val))
    d_step = Decimal(str(st)).normalize()
    rmode = {
        "down": ROUND_DOWN,
        "up": ROUND_UP,
        "nearest": ROUND_HALF_UP,
    }.get(str(rounding).lower(), ROUND_DOWN)
    q = (d_val / d_step).to_integral_value(rounding=rmode) * d_step
    txt = format(q.normalize(), "f")
    if "." in txt:
        txt = txt.rstrip("0").rstrip(".")
    return txt or "0"


@dataclass(frozen=True)
class ExchangeProfile:
    """交易所真实能力画像：驱动前端顶栏子分区、资产池与执行费率模型。"""

    venue_id: str
    display_name: str
    display_name_zh: str
    domain: str  # "tradfi" | "crypto"
    perp_api_label: str
    supports_perpetuals: bool
    supports_tradfi_perps: bool
    supports_options: bool
    supports_alpha_pool: bool
    supports_funding_arb: bool
    maker_fee_bps: float
    taker_fee_bps: float
    default_min_notional_usd: float = 5.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class OrderBookImbalance:
    """L2 盘口深度失衡快照（用于微结构流动性承接与方向过滤）。"""

    symbol: str
    best_bid: float
    best_ask: float
    spread_bps: float
    bid_notional_top10: float
    ask_notional_top10: float
    imbalance_ratio: float  # [-1.0, +1.0], >0 买盘占优, <0 卖盘占优

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class OmniExchangeAdapter(Protocol):
    """Binance / Bybit / OKX 统一永续合约与微结构协议接口。"""

    profile: ExchangeProfile

    def has_credentials(self) -> bool: ...

    def exchange_info(self) -> dict[str, Any]: ...

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]: ...

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]: ...

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]: ...

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]: ...

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance: ...

    def klines(
        self,
        symbol: str,
        *,
        interval: str = "1h",
        limit: int = 120,
        closed_only: bool = True,
    ) -> list[Bar]: ...

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None: ...

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]: ...

    def account_summary(self) -> dict[str, Any]: ...

    def place_maker_protected_entry(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        leverage: int,
        limit_price: float,
        stop_price: float,
        take_profit_price: float | None = None,
    ) -> dict[str, Any]: ...

    def flatten_position(self, symbol: str) -> dict[str, Any]: ...
