"""私有全链路 WebSocket 事件解析、POST_ONLY 真实成交追踪与服务端动态 STOP_MARKET 自动改单闭环。

覆盖 Binance Futures (`ORDER_TRADE_UPDATE` / `ACCOUNT_UPDATE`)、Bybit V5 (`execution` / `position`)
与 OKX V5 (`orders` / `positions`)，彻底消除本地假定成交幽灵仓位与止损仅改本地内存的实盘隐患。
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class OrderFillEvent:
    venue: str
    symbol: str
    order_id: str
    client_order_id: str
    side: str  # "BUY" | "SELL"
    status: str  # "NEW" | "PARTIALLY_FILLED" | "FILLED" | "CANCELED" | "EXPIRED" | "REJECTED"
    filled_qty: float
    avg_price: float
    is_maker: bool
    event_ts_ms: int

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PositionSyncEvent:
    venue: str
    symbol: str
    side: str  # "LONG" | "SHORT" | "FLAT"
    quantity: float
    entry_price: float
    unrealized_pnl: float
    event_ts_ms: int
    position_side: str = "BOTH"  # "BOTH" | "LONG" | "SHORT" (Hedge Mode)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _f(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def parse_private_ws_event(
    venue_id: str, msg: dict[str, Any], *, ct_vals: dict[str, float] | None = None
) -> list[OrderFillEvent | PositionSyncEvent]:
    """将三大交易所私有 User-Data WS 原始推送标准化为成交回执或持仓同步事件。

    ct_vals: OKX 合约面值映射（如 {"DOGEUSDT": 1000.0}），用于把 positions 张数换算为基础币数量。
    """
    vid = str(venue_id or "binance").strip().lower()
    out: list[OrderFillEvent | PositionSyncEvent] = []
    if not isinstance(msg, dict):
        return out

    if vid == "binance":
        ev = str(msg.get("e") or "")
        ts = int(msg.get("E") or int(time.time() * 1000))
        if ev == "ORDER_TRADE_UPDATE" and isinstance(msg.get("o"), dict):
            o = msg["o"]
            out.append(
                OrderFillEvent(
                    venue="binance",
                    symbol=str(o.get("s") or "").upper(),
                    order_id=str(o.get("i") or ""),
                    client_order_id=str(o.get("c") or ""),
                    side=str(o.get("S") or "").upper(),
                    status=str(o.get("X") or "").upper(),
                    filled_qty=_f(o.get("z")),
                    avg_price=_f(o.get("ap") or o.get("L") or o.get("p")),
                    is_maker=bool(o.get("m", False)),
                    event_ts_ms=ts,
                )
            )
        elif ev == "ACCOUNT_UPDATE" and isinstance(msg.get("a"), dict):
            for p in msg["a"].get("P") or []:
                pa = _f(p.get("pa"))
                side = "LONG" if pa > 0 else ("SHORT" if pa < 0 else "FLAT")
                ps = str(p.get("ps") or "BOTH").strip().upper() or "BOTH"
                out.append(
                    PositionSyncEvent(
                        venue="binance",
                        symbol=str(p.get("s") or "").upper(),
                        side=side,
                        quantity=abs(pa),
                        entry_price=_f(p.get("ep")),
                        unrealized_pnl=_f(p.get("up")),
                        event_ts_ms=ts,
                        position_side=ps,
                    )
                )
        return out

    if vid == "bybit":
        topic = str(msg.get("topic") or "").lower()
        data = msg.get("data") if isinstance(msg.get("data"), list) else []
        ts = int(msg.get("creationTime") or int(time.time() * 1000))
        if "order" in topic or "execution" in topic:
            for item in data:
                # 缺失 orderStatus 时绝不可默认 FILLED（会把未成交单误记为成交）；按 UNKNOWN 处理即不进入成交流程
                raw_st = str(item.get("orderStatus") or "UNKNOWN").upper()
                st_map = {
                    "FILLED": "FILLED",
                    "PARTIALLYFILLED": "PARTIALLY_FILLED",
                    "CANCELLED": "CANCELED",
                    "NEW": "NEW",
                    "REJECTED": "REJECTED",
                }
                out.append(
                    OrderFillEvent(
                        venue="bybit",
                        symbol=str(item.get("symbol") or "").upper(),
                        order_id=str(item.get("orderId") or ""),
                        client_order_id=str(item.get("orderLinkId") or ""),
                        side=str(item.get("side") or "").upper(),
                        status=st_map.get(raw_st, raw_st),
                        filled_qty=_f(item.get("cumExecQty") or item.get("execQty")),
                        avg_price=_f(item.get("avgPrice") or item.get("execPrice")),
                        is_maker=bool(item.get("isMaker", False)),
                        event_ts_ms=ts,
                    )
                )
        elif "position" in topic:
            for item in data:
                qty = abs(_f(item.get("size")))
                raw_s = str(item.get("side") or "").upper()
                side = "FLAT" if qty <= 0 else ("LONG" if raw_s == "BUY" else "SHORT")
                out.append(
                    PositionSyncEvent(
                        venue="bybit",
                        symbol=str(item.get("symbol") or "").upper(),
                        side=side,
                        quantity=qty,
                        entry_price=_f(item.get("entryPrice")),
                        unrealized_pnl=_f(item.get("unrealisedPnl")),
                        event_ts_ms=ts,
                    )
                )
        return out

    if vid == "okx":
        arg = msg.get("arg") if isinstance(msg.get("arg"), dict) else {}
        ch = str(arg.get("channel") or "").lower()
        data = msg.get("data") if isinstance(msg.get("data"), list) else []
        ts = int(time.time() * 1000)
        if ch == "orders":
            for item in data:
                inst = str(item.get("instId") or "").upper().replace("-USDT-SWAP", "USDT").replace("-", "")
                st_raw = str(item.get("state") or "").lower()
                st_map = {
                    "filled": "FILLED",
                    "partially_filled": "PARTIALLY_FILLED",
                    "canceled": "CANCELED",
                    "live": "NEW",
                }
                out.append(
                    OrderFillEvent(
                        venue="okx",
                        symbol=inst,
                        order_id=str(item.get("ordId") or ""),
                        client_order_id=str(item.get("clOrdId") or ""),
                        side=str(item.get("side") or "").upper(),
                        status=st_map.get(st_raw, st_raw.upper()),
                        filled_qty=_f(item.get("accFillSz")),
                        avg_price=_f(item.get("avgPx") or item.get("px")),
                        is_maker=str(item.get("execType") or "").upper() == "M",
                        event_ts_ms=ts,
                    )
                )
        elif ch == "positions":
            for item in data:
                inst = str(item.get("instId") or "").upper().replace("-USDT-SWAP", "USDT").replace("-", "")
                pos_n = _f(item.get("pos"))
                ct_val = _f((ct_vals or {}).get(inst), 0.0) or _f(item.get("ctVal"), 0.0)
                if ct_val <= 0.0:
                    # Fail-Closed：缺合约面值时不得把张数当基础币下发持仓同步事件。
                    logger.warning("OKX positions %s missing ct_val, drop position event (contracts=%s)", inst, pos_n)
                    continue
                side = "LONG" if pos_n > 0 else ("SHORT" if pos_n < 0 else "FLAT")
                out.append(
                    PositionSyncEvent(
                        venue="okx",
                        symbol=inst,
                        side=side,
                        quantity=abs(pos_n) * ct_val,
                        entry_price=_f(item.get("avgPx")),
                        unrealized_pnl=_f(item.get("upl")),
                        event_ts_ms=ts,
                    )
                )
        return out

    return out


class PrivateExecutionSyncManager:
    """管理待确认 POST_ONLY 订单回执，以及 Alpha-X 动态止损变更时的交易所服务端 STOP_MARKET 撤单重挂。"""

    def __init__(self, venue_id: str) -> None:
        self.venue_id = str(venue_id or "binance").strip().lower()
        self.pending_orders: dict[str, dict[str, Any]] = {}
        self.confirmed_fills: dict[str, OrderFillEvent] = {}
        self.active_stop_orders: dict[str, dict[str, Any]] = {}

    def register_pending_order(self, order_id: str, *, symbol: str, side: str, qty: float) -> None:
        oid = str(order_id)
        self.pending_orders[oid] = {
            "order_id": oid,
            "symbol": str(symbol).upper(),
            "side": str(side).upper(),
            "requested_qty": float(qty),
            "status": "PENDING_ACK",
            "created_ts": time.time(),
        }

    def ingest_event(self, ev: OrderFillEvent | PositionSyncEvent) -> dict[str, Any]:
        if isinstance(ev, OrderFillEvent):
            oid = ev.order_id
            if oid in self.pending_orders:
                self.pending_orders[oid]["status"] = ev.status
                self.pending_orders[oid]["filled_qty"] = ev.filled_qty
                self.pending_orders[oid]["avg_price"] = ev.avg_price
                if ev.status in {"FILLED", "CANCELED", "EXPIRED", "REJECTED"}:
                    self.pending_orders.pop(oid, None)
            if ev.status in {"FILLED", "PARTIALLY_FILLED"}:
                self.confirmed_fills[oid] = ev
            return {"kind": "order_fill", "event": ev.to_dict()}
        return {"kind": "position_sync", "event": ev.to_dict()}

    def sync_dynamic_stop_order(
        self,
        adapter: Any,
        *,
        symbol: str,
        position_side: str,
        quantity: float,
        new_stop_price: float,
    ) -> dict[str, Any]:
        """当本地 FSM 触发 +1.10R/+1.65R/追踪止损上移时，先挂新 reduceOnly 止损确认成功，再撤旧止损单。"""
        sym = str(symbol).upper()
        p_side = str(position_side).upper()
        close_side = "SELL" if p_side == "LONG" else "BUY"
        qty = float(quantity)
        stop_px = round(float(new_stop_price), 6)
        if qty <= 0.0 or stop_px <= 0.0:
            return {"ok": False, "error": "invalid_stop_params", "canceled_old": False}

        place_stop_fn = getattr(adapter, "place_stop_market_order", None) or getattr(adapter, "place_order", None)
        if not callable(place_stop_fn):
            return {"ok": False, "error": "adapter_missing_stop_order_method", "canceled_old": False}

        old_rec = self.active_stop_orders.get(sym)
        old_oid = str(old_rec.get("order_id") or "").strip() if isinstance(old_rec, dict) else ""

        # 必须先挂新止损并确认拿到有效 order_id，失败时绝不撤销旧止损（避免裸仓）。
        try:
            resp = place_stop_fn(
                symbol=sym,
                side=close_side,
                quantity=qty,
                stop_price=stop_px,
                reduce_only=True,
                order_type="STOP_MARKET",
            )
        except Exception as err:  # noqa: BLE001
            return {
                "ok": False,
                "symbol": sym,
                "canceled_old": False,
                "error": f"{type(err).__name__}: {err}",
            }

        new_oid = str((resp or {}).get("orderId") or (resp or {}).get("order_id") or "").strip()
        if not new_oid:
            return {
                "ok": False,
                "symbol": sym,
                "canceled_old": False,
                "error": "stop_order_missing_order_id",
            }

        self.active_stop_orders[sym] = {
            "symbol": sym,
            "order_id": new_oid,
            "side": close_side,
            "quantity": qty,
            "stop_price": stop_px,
            "updated_ts": time.time(),
        }

        canceled_old = False
        cancel_old_error = ""
        if old_oid and old_oid != new_oid:
            cancel_fn = getattr(adapter, "cancel_order", None)
            cancel_entry_fn = getattr(adapter, "cancel_open_entry_order", None)
            try:
                if callable(cancel_fn):
                    cancel_fn(sym, old_oid)
                    canceled_old = True
                elif callable(cancel_entry_fn):
                    cancel_entry_fn(sym, order_id=old_oid)
                    canceled_old = True
            except Exception as err:  # noqa: BLE001
                cancel_old_error = f"{type(err).__name__}: {err}"
                logger.warning("Failed canceling old stop order %s on %s after new stop %s placed: %s", old_oid, sym, new_oid, err)

        res: dict[str, Any] = {
            "ok": True,
            "symbol": sym,
            "canceled_old": canceled_old,
            "new_order_id": new_oid,
            "new_stop_price": stop_px,
        }
        if cancel_old_error:
            res["cancel_old_error"] = cancel_old_error
        return res
