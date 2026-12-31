"""多交易所统一衍生品适配器抽象协议、公共基类与共享微结构统计辅助工具。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP, ROUND_UP
import math
import re
from typing import Any, Callable, Protocol, Sequence

from quant_system.data.bars import Bar
from quant_system.security.host_sentinel import HostSecuritySentinel
from quant_system.venues.base import TransportFn, make_json_transport, to_float


def observed_funding_pct(raw: Any) -> float | None:
    """保留公开接口的原始单期百分数，缺报与真实零费率分开。"""
    if isinstance(raw, bool):
        return None
    try:
        value = float(raw) * 100.0
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def observed_perp_prices(mark: Any, index: Any) -> dict[str, float | None]:
    """现货成交价不能代替永续标记价，指数缺失时基差未知。"""
    mark, index = to_float(mark), to_float(index)
    basis = (mark - index) / index * 10000 if mark > 0 and index > 0 else None
    return {
        "observed_mark_price": mark if mark > 0 else None,
        "observed_basis_bps": round(basis, 2) if basis is not None and math.isfinite(basis) else None,
    }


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
    """Binance / Bybit / OKX / Bitget / Gate.io / KuCoin / Hyperliquid 统一衍生品协议。"""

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
        client_order_id: str | None = None,
    ) -> dict[str, Any]: ...

    def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]: ...

    def cancel_open_entry_order(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]: ...

    def get_entry_order_status(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]: ...

    def flatten_position(self, symbol: str) -> dict[str, Any]: ...


PERP_TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset({
    "FILLED",
    "CANCELED",
    "CANCELLED",
    "PARTIALLYFILLEDCANCELED",
    "MMP_CANCELED",
    "REJECTED",
    "EXPIRED",
    "EXPIRED_IN_MATCH",
    "DEACTIVATED",
    "CLOSED",
    "FINISHED",
    "DONE",
})

_PROTECTIVE_ORDER_TYPES: frozenset[str] = frozenset({
    "STOP",
    "STOP_MARKET",
    "STOP_LOSS",
    "STOP_LOSS_LIMIT",
    "TAKE_PROFIT",
    "TAKE_PROFIT_MARKET",
    "TAKE_PROFIT_LIMIT",
    "TRAILING_STOP_MARKET",
    "TRAILING_STOP",
    "TRIGGER",
    "TP_SL",
    "TPSL",
    "CONDITIONAL",
})


def parse_bool_flag(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val or "").strip().lower() in {"true", "1", "yes", "y", "on"}


def normalize_perp_client_order_id(
    raw: str | None,
    *,
    max_len: int = 32,
    alnum_only: bool = False,
    prefix: str = "",
    required_prefix: str = "",
) -> str:
    """将客户端意图 ID 确定性规整为满足交易所字符集与长度限制的 client_order_id（绝不擅自篡改非空调用方单号，除非协议强制 required_prefix）。"""
    import hashlib
    import re

    from quant_system.io_utils import generate_client_order_id

    src = str(raw or "").strip()
    if not src:
        src = generate_client_order_id(prefix or "PQ")
    if alnum_only:
        cleaned = re.sub(r"[^A-Za-z0-9]", "", src)
    else:
        cleaned = re.sub(r"[^A-Za-z0-9_-]", "", src)
    if required_prefix and not cleaned.startswith(required_prefix):
        cleaned = f"{required_prefix}{cleaned}"
    lim = max(8, int(max_len))
    if len(cleaned) > lim:
        digest = hashlib.sha256(src.encode("utf-8")).hexdigest()[:8]
        keep = max(4, lim - len(digest))
        cleaned = f"{cleaned[:keep]}{digest}"
    if not cleaned:
        digest = hashlib.sha256(src.encode("utf-8")).hexdigest()[:12]
        cleaned = f"{required_prefix or prefix or 'PQ'}{digest}"[:lim]
    return cleaned


def confirmed_stop_id(report: Any, symbol: str, side: str, *, quantity: float | None = None,
                      stop_price: float | None = None) -> str:
    """编号与有效状态缺一不可，显式回报的标的、方向和只减仓属性必须相符。"""
    if not isinstance(report, dict) or report.get("ok") is False:
        return ""
    oid = report.get("orderId") or report.get("order_id")
    if type(oid) not in (int, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", str(oid)) or not str(oid).strip("0"):
        return ""
    if str(report.get("status", "")).strip().upper() not in {"NEW", "OPEN", "WORKING", "UNTRIGGERED"}:
        return ""
    if str(report.get("symbol", symbol)).upper() != symbol or str(report.get("side", side)).upper() != side:
        return ""
    if str(report.get("type", report.get("order_type", "STOP_MARKET"))).upper() not in {"STOP_MARKET", "STOP", "STOP_LOSS"}:
        return ""
    if any(k in report for k in ("reduceOnly", "reduce_only", "closePosition", "close_position")) and not is_protective_order_record(report):
        return ""
    if quantity is not None and not parse_bool_flag(report.get("closePosition", report.get("close_position"))):
        for key in ("origQty", "quantity", "qty"):
            if key in report and to_float(report[key], -1) != quantity:
                return ""
    if stop_price is not None:
        for key in ("stopPrice", "stop_price", "triggerPrice"):
            if key in report and to_float(report[key], -1) != stop_price:
                return ""
    return str(oid).strip()


def is_protective_order_record(ord_item: Any) -> bool:
    """只有权威的只减仓/全平仓标志才证明是保护单。

    STOP/TAKE_PROFIT/trigger 类型本身也可以是开仓条件单（例如 Bybit 的
    stopOrderType=Stop、Binance 双向持仓的 STOP_MARKET），不能据此免撤。
    """
    if isinstance(ord_item, dict):
        if any(
            parse_bool_flag(ord_item.get(k))
            for k in (
                "reduceOnly",
                "reduce_only",
                "is_reduce_only",
                "closePosition",
                "close_position",
                "closeOrder",
                "is_close",
            )
        ):
            return True
        trade_side = str(ord_item.get("tradeSide") or ord_item.get("trade_side") or "").strip().lower()
        if "close" in trade_side:
            return True
        return False

    for attr in ("reduceOnly", "reduce_only", "closePosition", "close_position", "closeOrder", "is_close"):
        if parse_bool_flag(getattr(ord_item, attr, False)):
            return True
    return False


_ORDER_NOT_FOUND_TEXT_MARKERS: tuple[str, ...] = (
    "unknown order",
    "order does not exist",
    "order not found",
    "order not exists or too late",
    "order_not_found",
    "not_found",
    "order already cancelled",
    "order already canceled",
    "already filled",
)
_ORDER_NOT_FOUND_NEG_CODE_RE = re.compile(r"(?<![0-9a-z_])-(?:2011|2013)(?![0-9a-z_.])")
_ORDER_NOT_FOUND_POS_CODE_RE = re.compile(
    r"(?:^|(?:code|retcode|scode|errcode|error|错误|拒单)\s*['\"]?\s*[:=\(\[]?\s*['\"]?|\(|\[)"
    r"(?:110001|51400|51401|51603|43001|40768)"
    r"(?=['\"\)\]\s:,;]|$)"
)


def is_order_not_found_error(err: Exception | str) -> bool:
    """判断异常是否明确表示订单已不存在/已成交/已撤（可安全视作终态或已消失）。"""
    msg = str(err or "").lower()
    if any(m in msg for m in _ORDER_NOT_FOUND_TEXT_MARKERS):
        return True
    if _ORDER_NOT_FOUND_NEG_CODE_RE.search(msg):
        return True
    return bool(_ORDER_NOT_FOUND_POS_CODE_RE.search(msg))


def normalize_open_order_record(
    *,
    venue: str,
    symbol: str,
    order_id: Any,
    client_order_id: Any = "",
    side: Any = "",
    order_type: Any = "LIMIT",
    status: Any = "OPEN",
    reduce_only: bool = False,
    close_position: bool = False,
    quantity: Any = 0.0,
    filled_quantity: Any = 0.0,
    price: Any = 0.0,
    reduce_only_unknown: bool = False,
    raw: Any = None,
) -> dict[str, Any]:
    """标准化各交易所实时开放挂单记录，供 KILL Switch 与开仓对账统一消费。"""
    st_up = str(status or "OPEN").strip().upper()
    ot_up = str(order_type or "LIMIT").strip().upper()
    # 不可把触发类型/未知标记写成 reduceOnly：那会让开仓条件单在急停与
    # 超时对账时被永久当成“保护单”而免撤。这里只透传明确的只减仓证据。
    prot = bool(reduce_only or close_position)
    return {
        "venue": str(venue or "").strip().lower(),
        "symbol": str(symbol or "").strip().upper(),
        "order_id": str(order_id or "").strip(),
        "client_order_id": str(client_order_id or "").strip(),
        "side": str(side or "").strip().upper(),
        "order_type": ot_up,
        "status": st_up,
        "reduce_only": prot,
        "reduceOnly": prot,
        "close_position": bool(close_position),
        "reduce_only_unknown": bool(reduce_only_unknown),
        "quantity": abs(to_float(quantity, 0.0)),
        "filled_quantity": abs(to_float(filled_quantity, 0.0)),
        "price": to_float(price, 0.0),
        "raw": raw,
    }


def adapter_supports_live_entry_cancel(ex: Any) -> tuple[bool, str]:
    """检查适配器是否具备真实实时查开放单与单笔撤开仓单能力（不可靠则 fail-closed 禁止实盘）。"""
    if getattr(ex, "supports_live_entry_cancel", True) is False:
        reason = str(
            getattr(ex, "live_entry_cancel_unsupported_reason", "")
            or f"场馆 {getattr(getattr(ex, 'profile', None), 'venue_id', type(ex).__name__)} 暂不支持可靠单笔查单/撤开仓单"
        )
        return False, reason
    has_list = callable(getattr(ex, "list_open_orders", None)) or callable(getattr(ex, "open_orders", None))
    has_cancel = (
        callable(getattr(ex, "cancel_open_entry_order", None))
        or callable(getattr(ex, "cancel", None))
        or callable(getattr(ex, "cancel_order", None))
    )
    if not has_list or not has_cancel:
        return False, "适配器缺少实时查询挂单或单笔撤开仓单接口（fail-closed）"
    return True, ""


def build_hardened_transport(venue_label: str, transport: TransportFn | None = None) -> tuple[Any, TransportFn]:
    """统一构造经 HostSecuritySentinel 加固的 TLS 上下文与 JSON 传输器。"""
    ssl_ctx = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
    tx = transport or make_json_transport(
        venue_label=venue_label,
        ssl_context=ssl_ctx,
        max_bytes=16 * 1024 * 1024,
    )
    return ssl_ctx, tx


def compute_orderbook_imbalance(
    symbol: str,
    bids: Sequence[Any],
    asks: Sequence[Any],
    *,
    dict_price_key: str | None = None,
    dict_size_key: str | None = None,
) -> OrderBookImbalance:
    """统一计算前 10 档 L2 盘口价差与买卖失衡比。"""

    def _pair(entry: Any) -> tuple[float, float]:
        if dict_price_key and dict_size_key and isinstance(entry, dict):
            return to_float(entry.get(dict_price_key), 0.0), abs(to_float(entry.get(dict_size_key), 0.0))
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            return to_float(entry[0], 0.0), abs(to_float(entry[1], 0.0))
        return 0.0, 0.0

    best_bid = _pair(bids[0])[0] if bids else 0.0
    best_ask = _pair(asks[0])[0] if asks else 0.0
    mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask > 0) else 0.0
    spread_bps = ((best_ask - best_bid) / mid * 10000.0) if mid > 1e-12 else 0.0
    bid_val = sum(p * q for p, q in (_pair(x) for x in bids[:10]))
    ask_val = sum(p * q for p, q in (_pair(x) for x in asks[:10]))
    tot = bid_val + ask_val
    imb = ((bid_val - ask_val) / tot) if tot > 1e-12 else 0.0
    return OrderBookImbalance(
        symbol=symbol,
        best_bid=best_bid,
        best_ask=best_ask,
        spread_bps=round(spread_bps, 2),
        bid_notional_top10=round(bid_val, 2),
        ask_notional_top10=round(ask_val, 2),
        imbalance_ratio=round(imb, 4),
    )


def unconfigured_account_summary(message: str) -> dict[str, Any]:
    return {
        "status": "unconfigured",
        "configured": False,
        "wallet_balance_usd": 0.0,
        "unrealized_pnl_usd": 0.0,
        "margin_balance_usd": 0.0,
        "available_balance_usd": 0.0,
        "maint_margin_usd": 0.0,
        "margin_ratio_pct": 0.0,
        "open_orders_count": 0,
        "positions": [],
        "message": message,
    }


class BaseOmniPerpAdapter:
    """共享基础设施：默认选项空能力、标准化未平仓/主动买盘兜底返回。"""

    def _init_common(
        self,
        *,
        base_url: str,
        default_url: str,
        venue_label: str,
        timeout: float,
        transport: TransportFn | None,
        clock: Callable[[], datetime] | None,
    ) -> None:
        self.base_url = str(base_url or default_url).strip().rstrip("/")
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._meta_cache: dict[str, dict[str, Any]] = {}
        self._has_custom_transport = transport is not None
        self._ssl_context, self._transport = build_hardened_transport(venue_label, transport)

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        del underlying
        return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        del limit
        return []

    @staticmethod
    def _empty_oi(symbol: str, period: str) -> dict[str, Any]:
        return {"symbol": symbol, "open_interest": 0.0, "open_interest_usd": 0.0, "oi_change_pct": 0.0, "period": period}

    @staticmethod
    def _empty_taker(symbol: str, period: str) -> dict[str, Any]:
        return {"symbol": symbol, "latest_ratio": 1.0, "window_ratio": 1.0, "buy_vol": 0.0, "sell_vol": 0.0, "period": period}
