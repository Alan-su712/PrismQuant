"""私有全链路 WebSocket 事件解析、POST_ONLY 真实成交追踪与服务端动态 STOP_MARKET 自动改单闭环。

覆盖 Binance Futures (`ORDER_TRADE_UPDATE` / `ACCOUNT_UPDATE`)、Bybit V5 (`execution` / `position`)
与 OKX V5 (`orders` / `positions`)，彻底消除本地假定成交幽灵仓位与止损仅改本地内存的实盘隐患。
"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import asdict, dataclass
from typing import Any

from quant_system.venues.perps.base import confirmed_stop_id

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
    transaction_ts_ms: int | None = None
    requested_qty: float | None = None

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
    transaction_ts_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _f(val: Any, default: float = 0.0) -> float:
    if isinstance(val, bool):
        return default
    try:
        return float(val)
    except (TypeError, ValueError, OverflowError):
        return default


TERMINAL_FILLS = frozenset({"FILLED", "CANCELED", "CANCELLED", "EXPIRED", "EXPIRED_IN_MATCH", "REJECTED"})


def _event_ms(value: Any) -> int:
    if type(value) is int:
        return value
    return int(value) if isinstance(value, str) and 0 < len(value) <= 16 and value.isdecimal() else 0


def _finite(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(_f(value, math.nan))


def _valid_clock(ev: OrderFillEvent | PositionSyncEvent) -> bool:
    trans = ev.transaction_ts_ms
    return (type(ev.event_ts_ms) is int and 0 < ev.event_ts_ms <= int(time.time() * 1000)
            and (trans is None or type(trans) is int and 0 < trans <= ev.event_ts_ms))


def valid_fill_update(ev: OrderFillEvent, venue: str, prior: dict | None) -> bool:
    """只接收同一笔委托的有效累计回报，终态和已成交量不能倒退。"""
    if (ev.venue != venue or not ev.symbol or not ev.order_id or ev.side not in {"BUY", "SELL"}
            or not _valid_clock(ev)
            or ev.status not in TERMINAL_FILLS and ev.status not in {"NEW", "PARTIALLY_FILLED"}
            or not _finite(ev.filled_qty) or ev.filled_qty < 0 or not _finite(ev.avg_price) or ev.avg_price < 0
            or ev.filled_qty > 0 and (ev.avg_price <= 0 or ev.status in {"NEW", "REJECTED"})
            or ev.filled_qty == 0 and ev.status in {"FILLED", "PARTIALLY_FILLED"}):
        return False
    qty = ev.requested_qty
    if prior:
        known = prior.get("requested_qty", prior.get("quantity"))
        if known is not None:
            if qty is not None and (not _finite(qty) or known != qty):
                return False
            qty = known
        last = prior.get("filled_qty", 0.)
        stamp = prior.get("updated_ts_ms", 0)
        trade = prior.get("transaction_ts_ms") or 0
        if (prior.get("symbol") != ev.symbol or prior.get("side") != ev.side
                or prior.get("client_order_id") and prior["client_order_id"] != ev.client_order_id
                or prior.get("status") in TERMINAL_FILLS or stamp > ev.event_ts_ms
                or trade > (ev.transaction_ts_ms or 0) or last > ev.filled_qty):
            return False
        # 同毫秒可继续成交。累计量不变时不能改写均价，成交增加时累计金额必须增加。
        if last == ev.filled_qty:
            if last and prior["avg_price"] != ev.avg_price:
                return False
            if stamp == ev.event_ts_ms and (ev.transaction_ts_ms or 0) == trade:
                return False
        elif last and ev.filled_qty * ev.avg_price <= last * prior["avg_price"]:
            return False
    return qty is None or (_finite(qty) and 0 < qty
                           and (ev.filled_qty == qty if ev.status == "FILLED" else ev.filled_qty < qty))


def valid_position_update(ev: PositionSyncEvent, venue: str) -> bool:
    if (ev.venue != venue or not ev.symbol or not _valid_clock(ev)
            or ev.position_side not in {"BOTH", "LONG", "SHORT"}
            or not all(_finite(n) for n in (ev.quantity, ev.entry_price, ev.unrealized_pnl))):
        return False
    if ev.side == "FLAT":
        return ev.quantity == 0
    return (ev.side in {"LONG", "SHORT"} and ev.position_side in {"BOTH", ev.side}
            and ev.quantity > 0 and ev.entry_price > 0)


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
        ts = _event_ms(msg.get("E"))
        trade_ms = _event_ms(msg["T"]) if "T" in msg else None
        if ts <= 0 or (trade_ms is not None and not 0 < trade_ms <= ts):
            return out
        if ev == "ORDER_TRADE_UPDATE" and isinstance(msg.get("o"), dict):
            o = msg["o"]
            if type(o.get("i")) not in (str, int) or isinstance(o.get("ap"), bool):
                return out
            qty = _f(o.get("z"), math.nan)
            status = str(o.get("X") or "").upper()
            if "T" in o:
                trade_ms = _event_ms(o["T"])
                if not 0 < trade_ms <= ts:
                    return out
            out.append(
                OrderFillEvent(
                    venue="binance",
                    symbol=str(o.get("s") or "").upper(),
                    order_id=str(o.get("i") or ""),
                    client_order_id=str(o.get("c") or ""),
                    side=str(o.get("S") or "").upper(),
                    status=status,
                    filled_qty=qty,
                    avg_price=_f(o.get("ap")),
                    is_maker=bool(o.get("m", False)),
                    event_ts_ms=ts,
                    transaction_ts_ms=trade_ms,
                    requested_qty=_f(o["q"], math.nan) if "q" in o else None,
                )
            )
        elif ev == "ACCOUNT_UPDATE" and isinstance(msg.get("a"), dict):
            for p in msg["a"].get("P") or []:
                if not isinstance(p, dict) or isinstance(p.get("pa"), bool):
                    continue
                pa = _f(p.get("pa"), math.nan)
                if not math.isfinite(pa):
                    continue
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
                        transaction_ts_ms=trade_ms,
                    )
                )
        return out

    if vid == "bybit":
        topic = str(msg.get("topic") or "").lower()
        data = msg.get("data") if isinstance(msg.get("data"), list) else []
        ts = _event_ms(msg.get("creationTime"))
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
                        filled_qty=_f(item.get("cumExecQty"), math.nan),
                        avg_price=_f(item.get("avgPrice")),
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
        if ch == "orders":
            for item in data:
                ts = _event_ms(item.get("uTime"))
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
                        filled_qty=_f(item.get("accFillSz"), math.nan),
                        avg_price=_f(item.get("avgPx")),
                        is_maker=str(item.get("execType") or "").upper() == "M",
                        event_ts_ms=ts,
                    )
                )
        elif ch == "positions":
            for item in data:
                ts = _event_ms(item.get("uTime"))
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


def _same_stop(report: Any, venue: str, symbol: str, side: str, oid: str) -> bool:
    """撤单封装可能只带请求标的，原始回执公开的各项也须相符。"""
    if not isinstance(report, dict) or not oid or not any(k in report for k in ("orderId", "order_id")):
        return False
    for row in (report, report.get("raw", {})):
        if (not isinstance(row, dict) or row.get("ok", True) is not True
                or str(row.get("symbol", symbol)).upper() != symbol or str(row.get("side", side)).upper() != side
                or any(str(row[k]).lower() != venue for k in ("venue", "venue_id") if k in row)
                or any(type(row[k]) not in (str, int) or str(row[k]) != oid for k in ("orderId", "order_id") if k in row)
                or str(row.get("status", report["status"])).upper() != str(report["status"]).upper()):
            return False
    return True


class PrivateExecutionSyncManager:
    """管理待确认 POST_ONLY 订单回执，以及 Alpha-X 动态止损变更时的交易所服务端 STOP_MARKET 撤单重挂。"""

    def __init__(self, venue_id: str) -> None:
        self.venue_id = str(venue_id or "binance").strip().lower()
        self.pending_orders: dict[str, dict[str, Any]] = {}
        self.confirmed_fills: dict[str, OrderFillEvent] = {}
        self.active_stop_orders: dict[str, dict[str, Any]] = {}

    def register_pending_order(self, order_id: str, *, symbol: str, side: str, qty: float) -> None:
        oid = str(order_id)
        if oid in self.pending_orders or oid in self.confirmed_fills:
            return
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
            stop = self.active_stop_orders.get(ev.symbol)
            is_stop = stop is not None and stop.get("order_id") == oid
            prior = stop if is_stop else self.pending_orders.get(oid)
            if not prior or not valid_fill_update(ev, self.venue_id, prior):
                return {"kind": "unverified", "pending_reconcile": True}
            # 先成交后登记也可能发生。只凭登记前的零成交终态不能解除新委托的占用。
            if (prior.get("status") == "PENDING_ACK" and ev.status in TERMINAL_FILLS
                    and ev.filled_qty == 0 and ev.event_ts_ms < int(prior["created_ts"] * 1000)):
                return {"kind": "unverified", "pending_reconcile": True}
            prior.update(status=ev.status, filled_qty=ev.filled_qty, avg_price=ev.avg_price,
                         client_order_id=ev.client_order_id, updated_ts_ms=ev.event_ts_ms,
                         transaction_ts_ms=ev.transaction_ts_ms)
            if ev.filled_qty > 0:
                self.confirmed_fills[oid] = ev
            if ev.status in TERMINAL_FILLS:
                if is_stop:
                    self.active_stop_orders.pop(ev.symbol)
                    return {"kind": "stop_inactive", "event": ev.to_dict(), "pending_reconcile": True}
                self.pending_orders.pop(oid)
            return {"kind": "order_fill", "event": ev.to_dict()}
        if not valid_position_update(ev, self.venue_id):
            return {"kind": "unverified", "pending_reconcile": True}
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
        close_side = "SELL" if p_side in {"LONG", "BUY"} else "BUY"
        qty = _f(quantity, math.nan)
        stop_px = round(_f(new_stop_price, math.nan), 6)
        venue = getattr(adapter, "venue_id", getattr(getattr(adapter, "profile", None), "venue_id", self.venue_id))
        if (not sym or str(venue).lower() != self.venue_id
                or p_side not in {"LONG", "SHORT", "BUY", "SELL"} or not math.isfinite(qty)
                or not math.isfinite(stop_px) or qty <= 0.0 or stop_px <= 0.0):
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
            normalize = getattr(getattr(adapter, "futures", adapter), "stop_price_text", None)
            if callable(normalize):
                stop_px = _f(normalize(sym, stop_px), math.nan)
        except Exception as err:  # noqa: BLE001
            return {
                "ok": False,
                "symbol": sym,
                "canceled_old": False,
                "error": type(err).__name__,
            }

        new_oid = confirmed_stop_id(resp, sym, close_side, quantity=qty, stop_price=stop_px)
        if (not new_oid or old_oid == new_oid or not math.isfinite(stop_px) or stop_px <= 0
                or not _same_stop(resp, self.venue_id, sym, close_side, new_oid)
                or _f(resp.get("submitted_stop_price", stop_px), math.nan) != stop_px):
            return {
                "ok": False,
                "symbol": sym,
                "canceled_old": False,
                "error": "stop_order_not_confirmed",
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
                    ack = cancel_fn(sym, old_oid)
                elif callable(cancel_entry_fn):
                    ack = cancel_entry_fn(sym, order_id=old_oid)
                else:
                    ack = None
                canceled_old = (isinstance(ack, dict)
                                and str(ack.get("status") or "").upper() in {"CANCELED", "CANCELLED"}
                                and _same_stop(ack, self.venue_id, sym, close_side, old_oid))
                if not canceled_old:
                    cancel_old_error = "旧止损撤单未确认"
            except Exception as err:  # noqa: BLE001
                cancel_old_error = type(err).__name__
                logger.warning("新止损已提交，旧止损撤销待核实 %s", cancel_old_error)

        res: dict[str, Any] = {
            "ok": True,
            "symbol": sym,
            "canceled_old": canceled_old,
            "new_order_id": new_oid,
            "new_stop_price": stop_px,
        }
        if cancel_old_error:
            res["cancel_old_error"] = cancel_old_error
            res["uncertain_old_stop_id"] = old_oid
        return res
