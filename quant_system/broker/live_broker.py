"""嘉信实盘执行器：与模拟盘同接口，执行下单前后持仓核对与异常阻断。"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import threading
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import (
    BrokerError,
    LedgerBookkeepingMixin,
    OpenOrder,
    Position,
    Quote,
)
from quant_system.broker.schwab_client import TERMINAL_ORDER_STATUSES, SchwabClient, equity_limit_terms, extended_session
from quant_system.calendar import ET
from quant_system.io_utils import FileLock, atomic_write_json, ensure_utc
from quant_system.paths import LIVE_LEDGER_PATH

PROVEN_TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(TERMINAL_ORDER_STATUSES) - {"REPLACED"} | {"CANCELLED"}
_FILL_STATUSES = {"PARTIALLY_FILLED", "PARTIALLYFILLED", "FILLED"}
_UNRESOLVED_INTENT_STATUSES: frozenset[str] = frozenset({"PREPARED", "SUBMITTING", "UNKNOWN"})


def _reported_fill(raw: Any) -> float:
    """缺少有效数量时仍保留回报状态，不把未知数量当成零成交。"""
    try:
        return float(raw) if not isinstance(raw, bool) else -1.0
    except (TypeError, ValueError, OverflowError):
        return -1.0


def _observe_external(seen: dict, status: str, filled: float) -> None:
    """尚未认领的订单只记成交下限。改单或数量冲突时不能自动认领。"""
    if status == "REPLACED" or filled > (seen.get("quantity") or 0):
        seen["manual"] = True
        seen["conflict"] = True
    elif status in _FILL_STATUSES or filled > 0:
        seen["manual"] = True
        if filled > 0:
            seen["last_filled"] = max(seen.get("last_filled", 0.0), filled)


def _accepts_kwarg(fn: Any, name: str, *, explicit: bool = False) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.name == name or (not explicit and p.kind == inspect.Parameter.VAR_KEYWORD):
            return True
    return False


def _deterministic_equity_intent_id(
    *,
    symbol: str,
    side: str,
    qty: float,
    limit_price: float,
    now: datetime,
) -> str:
    raw = f"{symbol.upper()}|{side.upper()}|{qty:.6f}|{limit_price:.4f}|{now.isoformat()}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12].upper()
    return f"PQEQ{int(now.timestamp())}{digest}"


class LiveBroker(LedgerBookkeepingMixin):
    """嘉信实盘券商适配器；任何持仓不一致、落盘失败或未决意图立即 fail-closed 阻断。"""

    def __init__(
        self,
        client: SchwabClient,
        ledger_path: Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._client = client
        self.ledger_path = Path(ledger_path or LIVE_LEDGER_PATH)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._account_hash: str | None = None
        self._cash: float = 0.0
        self._positions: dict[str, Position] = {}
        self._open_orders: list[OpenOrder] = []
        self._startup_unresolved_intents: bool = False
        self._mutation_seq: int = 0
        self._inflight_intent_ids: set[str] = set()
        self._disk_revision: int | None = None
        self._ledger = self._load_or_init()

    def _load_or_init(self) -> dict:
        if not self.ledger_path.exists():
            data = {
                "initialized": False,
                "blocked": False,
                "blocked_reason": "",
                "positions": {},
                "pending_orders": {},
                "pending_intents": {},
                "orders_by_day": {},
                "daily_equity": {},
                "stopped_out_by_day": {},
                "updated_at": self._clock().isoformat(),
            }
            self._save(data)
            return data
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise BrokerError("blocked", f"实盘账本无法读取，已禁止交易：{error}") from None
        if not isinstance(raw, dict):
            raise BrokerError("blocked", "实盘账本格式无效，已禁止交易")
        self._disk_revision = raw.get("revision", 0)
        if type(self._disk_revision) is not int or self._disk_revision < 0:
            raise BrokerError("blocked", "实盘账本版本无效，已禁止交易")
        raw.setdefault("pending_orders", {})
        intents = raw.setdefault("pending_intents", {})
        if isinstance(intents, dict):
            has_unresolved = False
            for _cid, rec in intents.items():
                if not isinstance(rec, dict):
                    continue
                st = str(rec.get("status") or "").strip().upper()
                if st in _UNRESOLVED_INTENT_STATUSES:
                    rec["status"] = "UNKNOWN"
                    rec["recovered_on_restart"] = True
                    has_unresolved = True
            if has_unresolved:
                # FIX-5: 启动时遇到 SUBMITTING/UNKNOWN 未决意图必须立即 fail-closed，
                # 在只读查单对账证明其去向前禁止任何新下单。
                self._startup_unresolved_intents = True
        return raw

    def _write_current(self, payload: dict) -> None:
        # 自动交易与手动终端可能共用账本，旧实例不得覆盖其他实例刚写入的未决意图。
        with FileLock(self.ledger_path.with_suffix(".lock")):
            if self.ledger_path.exists():
                disk = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                if not isinstance(disk, dict) or self._disk_revision is None or disk.get("revision", 0) != self._disk_revision:
                    raise ValueError("实盘账本已被其他实例更新或损坏，须重新加载并对账")
            elif self._disk_revision is not None:
                raise ValueError("实盘账本已丢失，须重新对账")
            payload["revision"] = (self._disk_revision or 0) + 1
            atomic_write_json(self.ledger_path, payload)
            self._disk_revision = payload["revision"]

    def _save(self, data: dict | None = None) -> None:
        with self._lock:
            payload = data if data is not None else self._ledger
            payload["updated_at"] = self._clock().isoformat()
            try:
                self._write_current(payload)
            except (OSError, TypeError, ValueError) as error:
                reason = f"无法写入实盘账本（已立即封停交易）：{type(error).__name__}: {error}"
                # FIX-5: _save 失败（含 I/O 与非有限/不可序列化异常）必须立即在内存置 blocked 并停止所有交易
                if hasattr(self, "_ledger") and isinstance(self._ledger, dict):
                    self._ledger["blocked"] = True
                    self._ledger["blocked_reason"] = reason
                if isinstance(payload, dict):
                    payload["blocked"] = True
                    payload["blocked_reason"] = reason
                try:
                    target_payload = (
                        self._ledger
                        if hasattr(self, "_ledger") and isinstance(self._ledger, dict)
                        else payload
                    )
                    self._write_current(target_payload)
                except (OSError, TypeError, ValueError):
                    pass
                raise BrokerError("blocked", reason) from None

    def is_blocked(self) -> bool:
        with self._lock:
            return bool(self._ledger.get("blocked", False)) or bool(self._startup_unresolved_intents)

    def blocked_reason(self) -> str:
        with self._lock:
            if self._ledger.get("blocked", False):
                return str(self._ledger.get("blocked_reason") or "")
            if self._startup_unresolved_intents:
                return "启动检测到未决实盘下单意图 (SUBMITTING/UNKNOWN)，需只读查单对账确认后才可恢复"
            return ""

    def has_unresolved_intents(self) -> bool:
        with self._lock:
            intents = self._ledger.get("pending_intents") or {}
            return any(
                isinstance(rec, dict) and str(rec.get("status") or "").upper() in _UNRESOLVED_INTENT_STATUSES
                for rec in intents.values()
            )

    def blocked_symbols(self, side: str | None = None) -> set[str]:
        """返回当前存在未决意图或未确认终态挂单而被阻断的标的集合。

        当 side == "SELL" 时，仅受同标的未决 SELL 意图或未确认终态 SELL 挂单阻断，
        绝不让未决/不确定的 BUY 挂单阻挡保护性止损/止盈卖出；
        当 side 为 None 或 "BUY" 时，任何方向的未决意图/不确定挂单均阻断新单。
        """
        side_filter = str(side or "").strip().upper()
        sell_only = side_filter == "SELL"
        with self._lock:
            out = {m["symbol"] for m in self._ledger.get("observed_sells", {}).values()}
            for rec in (self._ledger.get("pending_intents") or {}).values():
                if isinstance(rec, dict) and str(rec.get("status") or "").upper() in _UNRESOLVED_INTENT_STATUSES:
                    if sell_only and str(rec.get("side") or "").strip().upper() != "SELL":
                        continue
                    sym = str(rec.get("symbol") or "").strip().upper()
                    if sym:
                        out.add(sym)
            active_ids = {o.order_id for o in self._open_orders}
            for oid, meta in (self._ledger.get("pending_orders") or {}).items():
                if not isinstance(meta, dict):
                    continue
                if bool(meta.get("status_uncertain")) or (oid not in active_ids):
                    if sell_only and str(meta.get("side") or "").strip().upper() != "SELL":
                        continue
                    sym = str(meta.get("symbol") or "").strip().upper()
                    if sym:
                        out.add(sym)
            return out

    def _block(self, reason: str) -> None:
        with self._lock:
            self._mutation_seq += 1
            self._ledger["blocked"] = True
            self._ledger["blocked_reason"] = reason
            self._save()
            raise BrokerError("blocked", reason)

    def cash(self) -> float:
        with self._lock:
            return round(self._cash, 4)

    def available_cash(self) -> float:
        """扣减全部在途 BUY 挂单与未决 BUY 意图冻结额后的真实可用现金。"""
        with self._lock:
            # 场内可交易余额已扣除挂单冻结额，仅补扣尚未在场内确认的本地占款。
            if self._uses_spot_balance() or isinstance(self._client, SchwabClient):
                from quant_system.venues.base import spot_available

                if not math.isfinite(self._cash) or self._cash < 0:
                    return 0.0
                free = Decimal(str(self._cash))
                active = {order.order_id for order in self._open_orders}
                for order in self.open_orders():
                    if order.side.strip().upper() != "BUY" or order.order_id in active:
                        continue
                    if not all(math.isfinite(x) and x > 0 for x in (order.quantity, order.limit_price)):
                        return 0.0
                    free -= Decimal(str(order.quantity)) * Decimal(str(order.limit_price))
                return spot_available(max(0, free))
            reserved = 0.0
            for o in self.open_orders():
                if str(o.side).strip().upper() != "BUY":
                    continue
                rem_qty = max(0.0, float(o.quantity) - float(o.filled_quantity))
                px = float(o.limit_price)
                if math.isfinite(rem_qty) and math.isfinite(px) and rem_qty > 0.0 and px > 0.0:
                    reserved += rem_qty * px
            base_cash = float(self._cash)
            if not math.isfinite(base_cash):
                return 0.0
            return round(max(0.0, base_cash - reserved), 4)

    def _uses_spot_balance(self) -> bool:
        return (getattr(self._client, "market_track", "") == "crypto_spot"
                and getattr(getattr(self._client, "capabilities", None), "spot_only", False) is True)

    def supports_live_venue(self, venue: str) -> bool:
        """实盘提交前核对交易渠道与查撤能力，行情端的名称不能代替执行端证据。"""
        from quant_system.config_defaults import VENUE_PRESETS

        client = self._client
        if not venue or venue != getattr(client, "venue_id", None) or venue not in VENUE_PRESETS:
            return False
        if not all(callable(getattr(client, name, None)) for name in (
            "quotes", "account_snapshot", "open_orders", "place_limit", "get_order_status", "cancel",
        )):
            return False
        if venue == "schwab":
            return isinstance(client, SchwabClient)
        caps = getattr(client, "capabilities", None)
        track = VENUE_PRESETS[venue]["market_track"]
        return (getattr(caps, "venue_id", None) == venue
                and getattr(caps, "market_track", None) == track == getattr(client, "market_track", None)
                and getattr(caps, "spot_only", None) is True)

    def positions(self) -> dict[str, Position]:
        with self._lock:
            return dict(self._positions)

    def open_orders(self) -> list[OpenOrder]:
        """返回券商开放挂单 + 尚未确认终态的本地 pending 挂单与未决意图（防止漏单导致风控误放行重复开仓）。"""
        with self._lock:
            result = list(self._open_orders)
            active_ids = {o.order_id for o in result}
            fallback_ts = ensure_utc(self._clock())
            for oid, meta in (self._ledger.get("pending_orders") or {}).items():
                if oid in active_ids or not isinstance(meta, dict):
                    continue
                try:
                    created = ensure_utc(datetime.fromisoformat(str(meta.get("submitted_at"))))
                except (TypeError, ValueError):
                    created = fallback_ts
                result.append(
                    OpenOrder(
                        order_id=str(oid),
                        symbol=str(meta.get("symbol") or "").strip().upper(),
                        side=str(meta.get("side") or "BUY").strip().upper(),
                        quantity=float(meta.get("quantity") or 0.0),
                        filled_quantity=float(meta.get("last_filled") or 0.0),
                        limit_price=float(meta.get("limit_price") or 0.0),
                        status=str(meta.get("last_status") or "WORKING").strip().upper(),
                        created_at=created,
                    )
                )
            for cid, rec in (self._ledger.get("pending_intents") or {}).items():
                if not isinstance(rec, dict):
                    continue
                if str(rec.get("status") or "").strip().upper() not in _UNRESOLVED_INTENT_STATUSES:
                    continue
                try:
                    created = ensure_utc(datetime.fromisoformat(str(rec.get("created_at"))))
                except (TypeError, ValueError):
                    created = fallback_ts
                result.append(
                    OpenOrder(
                        order_id=f"INTENT:{cid}",
                        symbol=str(rec.get("symbol") or "").strip().upper(),
                        side=str(rec.get("side") or "BUY").strip().upper(),
                        quantity=float(rec.get("quantity") or 0.0),
                        filled_quantity=0.0,
                        limit_price=float(rec.get("limit_price") or 0.0),
                        status="UNKNOWN",
                        created_at=created,
                    )
                )
            return result

    def _check_account(self, account: str) -> None:
        """只保存券商账户摘要。无归属证据的旧账不能被当前登录者认领。"""
        venue = getattr(self._client, "venue_id", "")
        bound = self._ledger.get("account_scope")
        if (venue not in {"schwab", "ibkr"} and bound is None
                and not (venue == "binance" and getattr(self._client, "_manual_spot", False))):
            return
        if not isinstance(account, str) or not account.strip():
            raise BrokerError("blocked", "无法核实实盘账户")
        if venue == "ibkr" and getattr(self._client, "account_id", account) != account:
            raise BrokerError("blocked", "盈透账户已切换")
        number = getattr(self._client, "_account_numbers", {}).get(account, "")
        scope = hashlib.sha256(f"{venue}\0{account}\0{number}".encode()).hexdigest()
        if bound is None:
            if any(self._ledger.get(k) for k in (
                "positions", "orders_by_day", "pending_intents", "pending_orders", "settled_orders", "settled_intents",
                "observed_buys", "observed_sells", "unreconciled_buys", "failed_exits", "anonymous_fills",
            )):
                raise BrokerError("blocked", "旧账本缺少账户归属，须人工核对")
            self._ledger["account_scope"] = scope
        elif bound != scope:
            raise BrokerError("blocked", "实盘账户与账本不符，须切回原账户核对")

    def _read_orders(self, account: str) -> tuple[list[OpenOrder], list[OpenOrder]]:
        """一次查询区分在途和终态。终态不能出现在急停撤单队列。"""
        with self._lock:
            self._check_account(account)
        read = self._client.open_orders
        now = ensure_utc(self._clock())
        kwargs = {"include_terminal": True} if _accepts_kwarg(read, "include_terminal") else {}
        active, terminal = [], []
        seen = set()
        for order in read(account, now=now, **kwargs):
            if getattr(self._client, "venue_id", "") in {"schwab", "ibkr"}:
                if order.order_id in seen:
                    raise BrokerError("blocked", "券商返回重复单号，无法唯一核对")
                seen.add(order.order_id)
            if ensure_utc(order.created_at) > now:
                raise BrokerError("blocked", "委托时间晚于核对时点")
            status = order.status.strip().upper()
            if status in PROVEN_TERMINAL_ORDER_STATUSES or status == "REPLACED":
                terminal.append(order)
            else:
                active.append(order)
        return active, terminal

    def _remember_terminal(self, reports: list[OpenOrder]) -> bool:
        """两次轮询之间已结束的外单也可能尚未入账。零成交必须有明确回报。"""
        changed = False
        settled = self._ledger.get("settled_orders", {})
        for report in reports:
            oid = report.order_id.strip()
            status = report.status.strip().upper()
            filled = _reported_fill(report.filled_quantity)
            sym, side = report.symbol.strip().upper(), report.side.strip().upper()
            if not oid or not sym or side not in {"BUY", "SELL"}:
                raise BrokerError("blocked", "终态回报缺少可核实的订单身份")
            local = self._ledger["pending_orders"].get(oid)
            if local is not None:
                self._check_equity_report(report, local)
                if (local["symbol"], local["side"], local["quantity"]) != (sym, side, report.quantity):
                    self._block("终态回报与本地订单身份冲突")
                before = local.copy()
                if status == "REPLACED":
                    local["replaced"] = True
                if status == "FILLED" and filled != report.quantity:
                    self._block("全成回报数量冲突")
                if not 0 <= filled <= report.quantity:
                    local["status_uncertain"] = True
                    local["invalid_terminal"] = True
                if filled > 0:
                    local["last_filled"] = max(local.get("last_filled", 0.0), filled)
                changed |= local != before
                continue
            if oid in settled:
                prior = settled[oid]
                if (prior["symbol"], prior["side"], prior["quantity"]) != (sym, side, report.quantity):
                    self._block("已结算订单身份冲突")
                if status != "REPLACED" and filled == prior["filled"] and (status != "FILLED" or filled == report.quantity):
                    continue
            elif filled == 0 and status not in {"FILLED", "REPLACED"}:
                continue
            if side == "SELL":
                watched = self._ledger.setdefault("observed_sells", {})
                before = watched.get(oid)
                seen = dict(before or {"symbol": sym, "quantity": report.quantity})
                if seen["symbol"] != sym or seen["quantity"] != report.quantity:
                    self._block("外部委托身份冲突")
                seen["manual"] = True
                _observe_external(seen, status, filled)
                watched[oid] = seen
                changed |= seen != before
            else:
                purchases = self._ledger.setdefault("unreconciled_buys", {})
                seen = {"symbol": sym, "quantity": report.quantity, "filled": filled, "status": status}
                if oid not in purchases:
                    purchases[oid] = seen
                    changed = True
                elif purchases[oid] != seen and purchases[oid] != "conflict":
                    purchases[oid] = "conflict"
                    changed = True
        return changed

    def _record_settlement(self, oid: str, meta: dict, filled: float) -> None:
        """用成交数量和订单身份核对迟到的回报，不能仅凭编号忽略新的成交。"""
        sym, side, quantity = meta["symbol"], meta["side"], meta["quantity"]
        self._ledger.setdefault("settled_orders", {})[oid] = {
            "symbol": sym, "side": side, "quantity": quantity, "filled": filled,
        }
        if meta.get("client_intent_id"):
            self._ledger.setdefault("settled_intents", {})[meta["client_intent_id"]] = oid
        if meta.get("anonymous") and filled > 0:
            self._ledger.setdefault("anonymous_fills", {})[f"{side}:{sym}"] = oid
        if meta.get("protective_exit") and filled < quantity:
            self._ledger.setdefault("failed_exits", {})[sym] = oid
        purchases = self._ledger.get("unreconciled_buys", {})
        seen = purchases.get(oid)
        if (side == "BUY" and isinstance(seen, dict) and seen["status"] != "REPLACED"
                and (seen["symbol"], seen["quantity"], seen["filled"]) == (sym, quantity, filled)):
            del purchases[oid]

    def _same_session(self, report: OpenOrder, meta: dict) -> bool:
        outside = getattr(report, "outside_rth", None)
        return (getattr(report, "duration", "DAY") == "DAY"
                and (outside is None or outside is extended_session(meta.get("session_phase"), self._client.venue_id)))

    def _check_equity_report(self, report: OpenOrder, meta: dict) -> bool:
        if getattr(self._client, "venue_id", "") not in {"schwab", "ibkr"}:
            return True
        submitted = datetime.fromisoformat(meta["submitted_at"])
        # 早到全成列表可缺少原限价，只保留成交下限，结算仍须另查详情并核对持仓。
        missing_price = report.status == "FILLED" and not report.limit_price
        if ((report.symbol, report.side, report.quantity) != (meta["symbol"], meta["side"], meta["quantity"])
                or not self._same_session(report, meta)
                or (not missing_price and report.limit_price != meta.get("limit_price"))
                or (getattr(report, "client_order_id", "") and report.client_order_id != meta["client_intent_id"][:48])
                or (meta.get("contract_id") and getattr(report, "contract_id", None) != meta["contract_id"])):
            self._block("券商回报与本地委托不符")
        if report.created_at < submitted:
            # 已有单号的同秒开放单只冻结原额度，不能证明发单先后，不能用于认领或结算。
            if (report.status == "WORKING" and report.filled_quantity == 0 and not meta.get("recovered")
                    and report.created_at == submitted.replace(microsecond=0)):
                return False
            self._block("券商回报时间早于本地委托")
        return True

    def _remember_open_orders(self, orders: list[OpenOrder]) -> bool:
        """完整同步、快速刷新和丢回执补查都必须保存已经看到的成交证据。调用者持有状态锁。"""
        sells = self._ledger.setdefault("observed_sells", {})
        buys = self._ledger.setdefault("observed_buys", {})
        pending = self._ledger["pending_orders"]
        changed = False
        for order in orders:
            symbol = order.symbol.strip().upper()
            side = order.side.strip().upper()
            status = order.status.strip().upper()
            filled = _reported_fill(order.filled_quantity)
            meta = pending.get(order.order_id)
            if meta is not None:
                before = meta.copy()
                if not self._check_equity_report(order, meta):
                    meta["status_uncertain"] = True
                    changed |= before != meta
                    continue
                prior = float(meta.get("last_filled") or 0.0)
                if symbol != meta["symbol"] or side != meta["side"] or order.quantity != meta["quantity"]:
                    meta["status_uncertain"] = True
                    # 不同交易对可能复用同一编号，本地撤单不能证明另一笔买单已撤。
                    if side == "BUY" or meta["side"] == "BUY":
                        purchases = self._ledger.setdefault("unreconciled_buys", {})
                        changed |= purchases.get(order.order_id) != "conflict"
                        purchases[order.order_id] = "conflict"
                    if side == "SELL" and symbol:
                        # 一笔本地买单不能吞掉另一标的的同号卖单，冲突期间保留可卖量冻结。
                        key = f"NO_ID:{symbol}:{order.order_id}"
                        if key not in sells:
                            sells[key] = {"symbol": symbol, "quantity": order.quantity, "manual": True, "conflict": True}
                            changed = True
                else:
                    if status in _FILL_STATUSES:
                        meta["fill_reported"] = True
                    if status == "REPLACED":
                        meta["replaced"] = True
                    valid = 0 <= filled <= meta["quantity"]
                    if filled > meta["quantity"]:
                        meta["invalid_terminal"] = True
                    meta["last_filled"] = max(prior, filled) if valid else prior
                    meta["status_uncertain"] = bool(
                        not valid or meta.get("invalid_terminal") or meta.get("recovered") or meta.get("fill_detected_at") or filled < prior
                        or meta.get("replaced") or (meta.get("fill_reported") and not meta["last_filled"])
                    )
                    meta["last_status"] = "WORKING"
                changed |= meta != before
                continue
            if not symbol or side not in {"BUY", "SELL"}:
                raise BrokerError("blocked", "外部委托标的或方向无法核实")
            watched, opposite = (sells, buys) if side == "SELL" else (buys, sells)
            oid = order.order_id or f"NO_ID:{symbol}"
            previous = watched.get(oid)
            if previous and previous["symbol"] != symbol:
                # 跨交易对复用编号时两笔都要保留，任一单独的撤单回执不能同时释放它们。
                if not previous.get("conflict"):
                    previous.update(manual=True, conflict=True)
                    changed = True
                oid = f"NO_ID:{symbol}:{oid}"
                previous = watched.get(oid)
            seen = dict(previous or {"symbol": symbol, "quantity": order.quantity, "manual": False})
            if getattr(self._client, "venue_id", "") in {"schwab", "ibkr"} and not previous:
                seen.update(limit_price=order.limit_price, submitted_at=order.created_at.isoformat(),
                            contract_id=getattr(order, "contract_id", None))
            if oid in opposite and not opposite[oid].get("conflict"):
                opposite[oid].update(manual=True, conflict=True)
                changed = True
            if oid in opposite or oid.startswith("NO_ID:") or seen.get("quantity") != order.quantity:
                seen["manual"] = True
                seen["conflict"] = True
            if not 0 <= filled <= order.quantity:
                seen["manual"] = True
            _observe_external(seen, status, filled)
            if previous != seen:
                watched[oid] = seen
                changed = True
        return changed

    def _reconcile_observed(self, results: dict[str, tuple[bool, str, float]]) -> None:
        """持锁合并先于正式回执到达的外单，消失且明确零成交的外单才释放额度或持仓。"""
        for side, key in (("SELL", "observed_sells"), ("BUY", "observed_buys")):
            watched = self._ledger[key]
            for oid, seen in list(watched.items()):
                local = self._ledger["pending_orders"].get(oid)
                if local is not None:
                    if (seen.get("conflict") or local["side"] != side or local["symbol"] != seen["symbol"]
                            or local["quantity"] != seen.get("quantity")):
                        seen["manual"] = seen["conflict"] = True
                        continue
                    if seen["manual"]:
                        if not seen.get("last_filled"):
                            continue
                        local["last_filled"] = max(local.get("last_filled", 0.0), seen["last_filled"])
                    del watched[oid]
                elif oid in results:
                    known, status, filled = results[oid]
                    _observe_external(seen, status, filled)
                    if known and not seen["manual"] and filled == 0:
                        del watched[oid]

    def refresh_open_orders(self) -> list[OpenOrder]:
        """从券商实时刷新开放挂单；网络调用期间释放交易所状态锁，避免保护性 SELL/KILL 互相饿死。"""
        with self._lock:
            acct_hash = self._account_hash
        if acct_hash is None:
            acct_hash, cash_val, broker_positions = self._client.account_snapshot(None)
            with self._lock:
                self._account_hash = acct_hash
                self._cash = cash_val
                self._positions = broker_positions
        orders, terminal = self._read_orders(acct_hash)
        with self._lock:
            self._open_orders = orders
            changed = self._remember_terminal(terminal)
            if self._remember_open_orders(orders) or changed:
                self._save()
        return list(orders)

    def _lookup_intent_on_broker(
        self,
        acct_hash: str,
        intent: dict[str, Any],
        current_open_orders: list[OpenOrder],
        *,
        exclude_order_ids: set[str] | None = None,
    ) -> tuple[str, dict[str, Any] | None]:
        """只读查单补偿（绝不重放 POST）：按 client_order_id 或近期订单特征查询交易所是否已受理该意图。"""
        cid = str(intent.get("client_intent_id") or "").strip()
        sym = str(intent.get("symbol") or "").strip().upper()
        side = str(intent.get("side") or "").strip().upper()
        qty = float(intent.get("quantity") or 0.0)
        px = float(intent.get("limit_price") or 0.0)
        known_ids = {str(x) for x in (intent.get("known_order_ids") or []) if str(x)}
        if exclude_order_ids:
            known_ids |= {str(x) for x in exclude_order_ids if str(x)}
        try:
            lower_bound = intent.get("dispatch_after", intent.get("created_at"))
            created_dt = ensure_utc(datetime.fromisoformat(str(lower_bound)))
        except (TypeError, ValueError):
            if "dispatch_after" in intent:
                return "error", None
            created_dt = None
        now_dt = ensure_utc(self._clock())

        # 1) 优先原生按 client_order_id 查询；支持原生查询且干净返回 None 时直接判 not_found，
        # 绝不跌落到模糊匹配而误认盘面上无关的手动订单。
        by_cid_fn = getattr(self._client, "get_order_by_client_id", None)
        if callable(by_cid_fn) and cid:
            try:
                if _accepts_kwarg(by_cid_fn, "symbol"):
                    found = by_cid_fn(cid, symbol=sym)
                else:
                    found = by_cid_fn(cid)
                if isinstance(found, dict) and str(found.get("order_id") or "").strip():
                    if (
                        str(found["order_id"]).strip() in known_ids
                        or str(found.get("client_order_id") or cid).strip() != cid
                        or str(found.get("symbol") or sym).strip().upper() != sym
                        or str(found.get("side", side)).strip().upper() != side
                        or (getattr(self._client, "market_track", "") == "crypto_spot"
                            and (found.get("quantity", qty) != qty or found.get("limit_price") not in (None, 0., px)))
                    ):
                        return "error", None
                    return "found", found
                return "not_found", None
            except BrokerError:
                return "error", None
            except Exception:  # noqa: BLE001
                return "error", None

        # 2) 无原生 clientOrderId 场馆（如 Schwab）使用只读近期订单匹配查询
        find_fn = getattr(self._client, "find_recent_matching_order", None)
        if callable(find_fn):
            try:
                found = find_fn(
                    acct_hash,
                    symbol=sym,
                    side=side,
                    qty=qty,
                    limit_price=px,
                    since=created_dt,
                    now=now_dt,
                    exclude_order_ids=known_ids,
                    **({"session_phase": intent.get("session_phase")} if _accepts_kwarg(find_fn, "session_phase", explicit=True) else {}),
                )
                if isinstance(found, dict) and str(found.get("order_id") or "").strip():
                    return "found", found
                # 专用接口已按时间、已知单号和唯一性过滤，禁止再用宽松条件认领。
                return "not_found", None
            except BrokerError:
                return "error", None
            except Exception:  # noqa: BLE001
                return "error", None

        # 3) 核查当前开放挂单及可选 recent_orders 列表（优先 client_order_id 精确匹配；兼容 crypto step_size 向下截断）
        px_tol = 1e-4 if px < 1.0 else 1e-2
        is_crypto = getattr(self._client, "market_track", "") == "crypto_spot"
        candidates: list[Any] = list(current_open_orders)
        recent_fn = getattr(self._client, "recent_orders", None)
        if callable(recent_fn):
            try:
                extra = recent_fn(acct_hash, symbol=sym) if _accepts_kwarg(recent_fn, "symbol") else recent_fn(acct_hash)
                if isinstance(extra, list):
                    candidates.extend(extra)
            except Exception:  # noqa: BLE001
                return "error", None

        def _row_to_match(item: Any) -> dict[str, Any] | None:
            if isinstance(item, dict):
                oid = str(item.get("order_id") or "").strip()
                item_cid = str(item.get("client_order_id") or "").strip()
                o_sym = str(item.get("symbol") or "").strip().upper()
                o_side = str(item.get("side") or "").strip().upper()
                o_qty = float(item.get("quantity") or 0.0)
                o_filled = item.get("filled_quantity")
                o_px = float(item.get("limit_price") or 0.0)
                o_status = str(item.get("status") or "WORKING").strip().upper()
            else:
                oid = str(getattr(item, "order_id", "") or "").strip()
                item_cid = str(getattr(item, "client_order_id", "") or "").strip()
                o_sym = str(getattr(item, "symbol", "") or "").strip().upper()
                o_side = str(getattr(item, "side", "") or "").strip().upper()
                o_qty = float(getattr(item, "quantity", 0.0) or 0.0)
                o_filled = getattr(item, "filled_quantity", None)
                o_px = float(getattr(item, "limit_price", 0.0) or 0.0)
                o_status = str(getattr(item, "status", "WORKING") or "WORKING").strip().upper()
            if not oid or oid in known_ids:
                return None
            if getattr(self._client, "venue_id", "") == "ibkr":
                if (not cid or item_cid != cid[:48] or (o_sym, o_side, o_qty, o_px) != (sym, side, qty, px)
                        or not self._same_session(item, intent)
                        or not intent.get("contract_id") or getattr(item, "contract_id", None) != intent["contract_id"]
                        or created_dt is None or not created_dt <= item.created_at <= now_dt):
                    return None
                item_cid = cid
            if getattr(self._client, "supports_native_client_order_id", False) and (
                not cid or item_cid != cid or (o_sym, o_side, o_qty) != (sym, side, qty)
            ):
                return None
            if (item_cid and item_cid != cid) or (o_sym and o_sym != sym) or (o_side and o_side != side):
                return None
            if cid and item_cid and item_cid == cid:
                return {
                    "order_id": oid,
                    "symbol": o_sym or sym,
                    "side": o_side or side,
                    "quantity": o_qty or qty,
                    "filled_quantity": o_filled,
                    "limit_price": o_px or px,
                    "status": o_status,
                }
            stamp = item.get("created_at") if isinstance(item, dict) else getattr(item, "created_at", None)
            try:
                if created_dt is None or not created_dt <= ensure_utc(datetime.fromisoformat(str(stamp))) <= now_dt:
                    return None
            except ValueError:
                return None
            qty_diff = qty - o_qty
            qty_ok = abs(qty_diff) <= 1e-4 or (
                is_crypto and o_qty > 0.0 and 0.0 < qty_diff <= max(1e-4, qty * 0.05)
            )
            if o_sym == sym and o_side == side and qty_ok and abs(o_px - px) <= px_tol:
                return {
                    "order_id": oid,
                    "symbol": sym,
                    "side": side,
                    "quantity": o_qty,
                    "filled_quantity": o_filled,
                    "limit_price": o_px,
                    "status": o_status,
                }
            return None

        matches = {}
        for item in candidates:
            hit = _row_to_match(item)
            if hit is not None:
                matches[hit["order_id"]] = hit
        if len(matches) == 1:
            return "found", next(iter(matches.values()))

        return "not_found", None

    def _reconcile_pending_intents(
        self,
        acct_hash: str,
        current_open_orders: list[OpenOrder],
    ) -> list[str]:
        """只读对账未决意图：网络查单不持全局锁；查到真实订单纳管 pending，查不到保持 UNKNOWN 阻断。"""
        with self._lock:
            intents = self._ledger.setdefault("pending_intents", {})
            snapshot: list[tuple[str, dict[str, Any]]] = []
            mutated = False
            for cid, rec in list(intents.items()):
                if cid in self._inflight_intent_ids:
                    continue
                if not isinstance(rec, dict):
                    intents.pop(cid, None)
                    mutated = True
                    continue
                if str(rec.get("status") or "").strip().upper() not in _UNRESOLVED_INTENT_STATUSES:
                    intents.pop(cid, None)
                    mutated = True
                    continue
                snapshot.append((cid, dict(rec)))

            claimed_ids = set(self._ledger.get("pending_orders") or {})
            claimed_ids.update(self._ledger.get("settled_intents", {}).values())
        outcomes: dict[str, tuple[str, dict[str, Any] | None]] = {}
        for cid, rec_copy in snapshot:
            outcome, match = self._lookup_intent_on_broker(
                acct_hash,
                rec_copy,
                current_open_orders,
                exclude_order_ids=claimed_ids,
            )
            if outcome == "found" and isinstance(match, dict) and str(match.get("order_id") or "").strip():
                claimed_ids.add(str(match["order_id"]).strip())
            outcomes[cid] = (outcome, match)

        unresolved_restart_cids: list[str] = []
        working = {o.order_id for o in current_open_orders}
        now_dt = self._clock()
        day_key = now_dt.astimezone(ET).date().isoformat()
        with self._lock:
            intents = self._ledger.setdefault("pending_intents", {})
            pending = self._ledger.setdefault("pending_orders", {})
            for cid, _rec_copy in snapshot:
                if cid in self._inflight_intent_ids:
                    continue
                rec = intents.get(cid)
                if not isinstance(rec, dict):
                    continue
                st = str(rec.get("status") or "").strip().upper()
                if st not in _UNRESOLVED_INTENT_STATUSES:
                    intents.pop(cid, None)
                    mutated = True
                    continue
                outcome, match = outcomes.get(cid, ("not_found", None))
                if outcome == "found" and isinstance(match, dict):
                    oid = str(match["order_id"]).strip()
                    m_status = str(match.get("status") or "WORKING").strip().upper()
                    m_filled = _reported_fill(match.get("filled_quantity"))
                    matched_qty = float(match.get("quantity") or rec.get("quantity") or 0.0)
                    if m_status == "FILLED" and m_filled != matched_qty:
                        rec["invalid_terminal"] = True
                    observed = self._ledger.get("observed_sells", {}).get(oid, {}) or self._ledger.get(
                        "observed_buys", {}
                    ).get(oid, {})
                    if (m_status in (PROVEN_TERMINAL_ORDER_STATUSES - {"FILLED"}) and m_filled == 0
                            and oid not in working and not observed.get("manual")
                            and not rec.get("invalid_terminal")
                            and not rec.get("fill_reported") and not rec.get("last_filled") and not rec.get("replaced")):
                        # 明确证明已撤单/拒单/过期且零成交 -> 安全解除意图
                        self._record_settlement(oid, {**rec, "client_intent_id": cid}, 0.0)
                        intents.pop(cid, None)
                        mutated = True
                    else:
                        if oid not in pending:
                            pending[oid] = {
                                "symbol": str(rec.get("symbol") or "").strip().upper(),
                                "side": str(rec.get("side") or "").strip().upper(),
                                "quantity": matched_qty,
                                "limit_price": float(rec.get("limit_price") or 0.0),
                                "submitted_at": str(rec.get("dispatch_after") or rec.get("created_at") or now_dt.isoformat()),
                                "client_intent_id": cid,
                                "contract_id": rec.get("contract_id"),
                                "session_phase": rec.get("session_phase"),
                                "anonymous": bool(rec.get("anonymous")),
                                "protective_exit": bool(rec.get("protective_exit")),
                                "last_filled": max(rec.get("last_filled", 0.0), m_filled),
                                "fill_reported": bool(rec.get("fill_reported")) or m_status in _FILL_STATUSES,
                                "invalid_terminal": bool(rec.get("invalid_terminal")) or m_filled > matched_qty,
                                "replaced": bool(rec.get("replaced")) or m_status == "REPLACED",
                                "recovered": True,
                                "status_uncertain": True,
                            }
                            if str(rec.get("side") or "").strip().upper() == "BUY":
                                orders_map = self._ledger.setdefault("orders_by_day", {})
                                orders_map[day_key] = int(orders_map.get(day_key, 0)) + 1
                        intents.pop(cid, None)
                        mutated = True
                else:
                    # 短时看不到或查单出错：严格保持 UNKNOWN 阻断，绝不删除意图或重放 POST
                    rec["status"] = "UNKNOWN"
                    rec["last_checked_at"] = now_dt.isoformat()
                    rec["last_lookup_outcome"] = outcome
                    mutated = True
                    if rec.get("recovered_on_restart"):
                        unresolved_restart_cids.append(cid)

            if not unresolved_restart_cids:
                self._startup_unresolved_intents = False
            if mutated:
                self._remember_open_orders(current_open_orders)
                self._save()
        return unresolved_restart_cids

    def _update_daily_equity(self, cash_val: float, broker_positions: dict[str, Position]) -> None:
        key = self._clock().astimezone(ET).date().isoformat()
        pos_val = sum(
            (p.market_value if p.market_value > 0 else p.quantity * p.avg_price)
            for p in broker_positions.values()
        )
        equity = round(float(cash_val) + pos_val, 4)
        self._record_daily_equity(equity, key)

    def sync(self, quotes: dict[str, Quote] | None = None, *, allow_unresolved_intents: bool = False) -> None:
        del quotes
        max_attempts = 3
        for attempt in range(max_attempts):
            with self._lock:
                if self._ledger.get("blocked", False):
                    raise BrokerError("blocked", f"实盘处于阻断状态：{self.blocked_reason()}")
                account_hash_before = self._account_hash
                if account_hash_before is not None:
                    self._check_account(account_hash_before)
                start_seq = self._mutation_seq

            # 所有券商网络 I/O 均在 self._lock 之外：否则慢查询/重试会阻塞急停撤单与保护性 SELL。
            acct_hash, cash_val, broker_positions = self._client.account_snapshot(account_hash_before)
            orders, terminal = self._read_orders(acct_hash)

            with self._lock:
                if self._ledger.get("blocked", False):
                    raise BrokerError("blocked", f"实盘处于阻断状态：{self.blocked_reason()}")
                if self._mutation_seq != start_seq:
                    if attempt + 1 < max_attempts:
                        continue
                    return

            unresolved_restart = self._reconcile_pending_intents(acct_hash, orders)

            with self._lock:
                if self._ledger.get("blocked", False):
                    raise BrokerError("blocked", f"实盘处于阻断状态：{self.blocked_reason()}")
                if self._mutation_seq != start_seq:
                    if attempt + 1 < max_attempts:
                        continue
                    return
                pending_view = self._ledger.get("pending_orders") or {}
                active_ids_view = {o.order_id for o in orders}
                status_targets = {
                    str(oid): dict(meta)
                    for oid, meta in pending_view.items()
                    if isinstance(meta, dict) and oid not in active_ids_view
                }
                for key, side in (("observed_sells", "SELL"), ("observed_buys", "BUY")):
                    for oid, meta in self._ledger.get(key, {}).items():
                        if (oid not in active_ids_view and oid not in pending_view
                                and not meta["manual"] and not oid.startswith("NO_ID:")):
                            status_targets[oid] = dict(meta, side=side)
            base_fees: dict[str, float] = {}
            order_status_results: dict[str, tuple[bool, str, float]] = {}
            for oid, meta in status_targets.items():
                try:
                    lookup = self._client.get_order_status
                    kwargs = {"symbol": meta["symbol"]} if _accepts_kwarg(lookup, "symbol") else {}
                    if _accepts_kwarg(lookup, "expected_order", explicit=True):
                        kwargs["expected_order"] = {k: meta.get(k) for k in (
                            "symbol", "side", "quantity", "client_intent_id", "limit_price", "submitted_at", "contract_id", "recovered",
                            "session_phase",
                        )}
                        kwargs["expected_order"]["checked_at"] = ensure_utc(self._clock())
                    raw_status, raw_filled = lookup(acct_hash, oid, **kwargs)
                    status = str(raw_status or "").strip().upper()
                    filled = _reported_fill(raw_filled)
                    status_known = status in PROVEN_TERMINAL_ORDER_STATUSES
                    if status_known and filled > 0 and oid in pending_view and getattr(self._client, "_manual_spot", False):
                        base_fees[oid] = self._client.base_commission(meta["symbol"], oid, meta["side"], filled)
                    order_status_results[oid] = (status_known, status, filled)
                except Exception:  # noqa: BLE001
                    order_status_results[oid] = (False, "UNKNOWN", float(meta.get("last_filled") or 0.0))

            with self._lock:
                if self._ledger.get("blocked", False):
                    raise BrokerError("blocked", f"实盘处于阻断状态：{self.blocked_reason()}")
                if self._mutation_seq != start_seq:
                    # 并发 submit_limit / cancel / _block 发生，本次网络快照已过期：
                    # 绝不覆写较新内存快照、不误标新挂单 status_uncertain、不误触 _block。
                    if attempt + 1 < max_attempts:
                        continue
                    return

                self._account_hash = acct_hash
                self._cash = cash_val
                self._positions = broker_positions
                self._open_orders = orders
                self._remember_open_orders(orders)
                self._remember_terminal(terminal)
                self._reconcile_observed(order_status_results)

                if unresolved_restart and not allow_unresolved_intents:
                    self._startup_unresolved_intents = True
                    self._save()
                    raise BrokerError(
                        "blocked",
                        f"启动恢复检测到未决下单意图尚未证实去向 ({','.join(unresolved_restart)})，已 fail-closed 阻断交易",
                    )

                # 保留最小交易单位，容差必须严格小于一档委托量。
                spot = getattr(self._client, "market_track", "") == "crypto_spot"
                digits, tolerance = (8, 1e-10) if spot else (4, 1e-8)
                broker_qty_map = {sym: round(pos.quantity, digits) for sym, pos in broker_positions.items()}
                if not self._ledger.get("initialized"):
                    self._ledger["positions"] = broker_qty_map
                    self._ledger["initialized"] = True
                    self._update_daily_equity(cash_val, broker_positions)
                    self._save()
                    return

                expected_map = {str(k): round(float(v), digits) for k, v in (self._ledger.get("positions") or {}).items()}
                pending = dict(self._ledger.get("pending_orders") or {})

                # 改单只证明原单被替换，不能证明替代单已经失效。
                # WORKING、其他非终态、查询异常必须保留 pending 并阻断该标的，绝不能按等待时长升级为终态！
                settled_by_sym: dict[str, list[dict]] = {}
                candidate_ids: set[str] = set()
                now_ts = ensure_utc(self._clock())
                for oid, meta in pending.items():
                    if oid in active_ids_view:
                        continue
                    sym = str(meta["symbol"])
                    side = str(meta["side"]).upper()
                    qty = float(meta["quantity"])
                    try:
                        submitted = ensure_utc(datetime.fromisoformat(str(meta.get("submitted_at"))))
                        age_s = (now_ts - submitted).total_seconds()
                    except (TypeError, ValueError):
                        age_s = 999.0
                    status_known = False
                    status = "UNKNOWN"
                    filled = float(meta.get("last_filled") or 0.0)
                    result = order_status_results.get(oid)
                    if result is not None:
                        status_known, status, filled = result
                    if status in _FILL_STATUSES:
                        meta["fill_reported"] = True
                    if status == "REPLACED":
                        meta["replaced"] = True
                    overfilled = filled > (qty if spot else qty + tolerance)
                    if overfilled or (status == "FILLED" and filled != qty) or (spot and filled > 0 and round(filled, digits) != filled):
                        meta["invalid_terminal"] = True
                    if (meta.get("replaced") or meta.get("invalid_terminal")
                            or (meta.get("fill_reported") and filled == 0 and status != "FILLED")):
                        status_known = False
                    # 累计成交不可倒退，撤单或重启后收到的旧回报不能冲销已知成交。
                    prior = float(meta.get("last_filled") or 0.0)
                    if not math.isfinite(filled) or filled < prior or overfilled:
                        status_known, status, filled = False, "UNKNOWN", prior
                    if not status_known:
                        meta["status_uncertain"] = True
                        meta["last_status"] = status or "UNKNOWN"
                        meta["last_filled"] = float(filled)
                        meta["last_checked_at"] = now_ts.isoformat()
                        continue
                    meta["status_uncertain"] = False
                    meta["last_status"] = status
                    meta["last_filled"] = float(filled)

                    # 仅累计成交量可以入账，不得用委托量替代失证的全成回报。
                    confirmed_filled = filled if filled > tolerance else 0.0

                    # 首次观测到终态成交时记录 fill_detected_at，30s /accounts 延迟宽限窗从此时起算而非 submitted_at。
                    fill_age_s = age_s
                    if confirmed_filled > tolerance:
                        if not meta.get("fill_detected_at"):
                            meta["fill_detected_at"] = now_ts.isoformat()
                        try:
                            detected_dt = ensure_utc(datetime.fromisoformat(str(meta["fill_detected_at"])))
                            fill_age_s = max(0.0, (now_ts - detected_dt).total_seconds())
                        except (TypeError, ValueError):
                            fill_age_s = 0.0

                    settled_by_sym.setdefault(sym, []).append(
                        {
                            "oid": oid,
                            "side": side,
                            "qty": qty,
                            "age_s": age_s,
                            "fill_age_s": fill_age_s,
                            "status": status,
                            "filled": float(filled),
                            "confirmed_filled": confirmed_filled,
                        }
                    )
                    candidate_ids.add(oid)

                resolved_ids: list[str] = []
                for sym, sym_orders in settled_by_sym.items():
                    prev_qty = expected_map.get(sym, 0.0)
                    actual_qty = broker_qty_map.get(sym, 0.0)
                    delta = round(actual_qty - prev_qty, digits)

                    filled_orders = [o for o in sym_orders if o["confirmed_filled"] > tolerance]
                    any_filled = bool(filled_orders)
                    net_confirmed = sum(
                        (o["confirmed_filled"] if o["side"] == "BUY" else -o["confirmed_filled"])
                        - base_fees.get(o["oid"], 0.0) for o in filled_orders
                    )
                    min_fill_age_s = min((o["fill_age_s"] for o in filled_orders), default=999.0)
                    # 券商已确认成交，但 /accounts 持仓快照尚在延迟追赶：自首次观测到成交起宽限 30s 内继续等待
                    if any_filled and min_fill_age_s < 30.0:
                        if (net_confirmed > tolerance and delta < net_confirmed - tolerance) or (
                            net_confirmed < -tolerance and delta > net_confirmed + tolerance
                        ):
                            continue

                    still_active = [
                        m
                        for id_, m in pending.items()
                        if id_ not in candidate_ids and str(m["symbol"]) == sym
                    ]
                    settled_buy = sum(o["confirmed_filled"] for o in sym_orders if o["side"] == "BUY")
                    settled_sell = sum(o["confirmed_filled"] for o in sym_orders if o["side"] == "SELL")
                    active_buy = sum(float(m["quantity"]) for m in still_active if m["side"] == "BUY")
                    active_sell = sum(float(m["quantity"]) for m in still_active if m["side"] == "SELL")

                    # 已确认成交必须全额进入基线。超过宽限期也不能把延迟的持仓当成零成交。
                    # 在途委托的总量只用于判断异常，不能当作已经成交的数量冲抵结算。
                    confirmed_active = sum(
                        (1 if m["side"] == "BUY" else -1) * float(m.get("last_filled") or 0.0)
                        for m in still_active
                    )
                    new_exp = round(prev_qty + net_confirmed, digits)
                    # 减仓来自尚未结算的部分买入时，保留两笔待一起对账，不能把负基线截成零。
                    if new_exp >= 0 and abs(delta - net_confirmed - confirmed_active) <= tolerance:
                        if new_exp <= tolerance:
                            expected_map.pop(sym, None)
                        else:
                            expected_map[sym] = new_exp
                        resolved_ids.extend(o["oid"] for o in sym_orders)
                    elif -(settled_sell + active_sell) - tolerance <= delta <= settled_buy + active_buy + tolerance:
                        for order in sym_orders:
                            pending[order["oid"]]["status_uncertain"] = True
                    else:
                        oids_str = ",".join(o["oid"] for o in sym_orders)
                        self._block(f"订单 {oids_str} ({sym}) 结束后持仓变化异常：预期基线 {prev_qty}，实际 {actual_qty}")

                for oid in resolved_ids:
                    settled = pending.pop(oid)
                    self._record_settlement(oid, settled, settled["last_filled"])
                for sym in list(self._ledger.get("failed_exits", {})):
                    if not expected_map.get(sym) and not broker_qty_map.get(sym):
                        del self._ledger["failed_exits"][sym]

                # 检查仍处于 active 的挂单（含本进程在途 SUBMITTING 意图）与无挂单标的的持仓是否一致
                active_by_sym: dict[str, list[dict]] = {}
                for oid, meta in pending.items():
                    active_by_sym.setdefault(str(meta["symbol"]), []).append(meta)
                intents_view = self._ledger.get("pending_intents") or {}
                for cid in self._inflight_intent_ids:
                    rec = intents_view.get(cid)
                    if isinstance(rec, dict):
                        sym_i = str(rec.get("symbol") or "").strip().upper()
                        if sym_i:
                            active_by_sym.setdefault(sym_i, []).append(
                                {
                                    "symbol": sym_i,
                                    "side": str(rec.get("side") or "").strip().upper(),
                                    "quantity": float(rec.get("quantity") or 0.0),
                                }
                            )

                all_syms = set(expected_map) | set(broker_qty_map)
                for sym in sorted(all_syms):
                    exp_q = expected_map.get(sym, 0.0)
                    act_q = broker_qty_map.get(sym, 0.0)
                    if abs(act_q - exp_q) <= tolerance:
                        continue
                    sym_pending = active_by_sym.get(sym, [])
                    if not sym_pending:
                        self._block(f"持仓与本地实盘账本不一致（{sym}：账本 {exp_q} vs 嘉信 {act_q}），已停止交易")
                    max_buy = sum(float(m["quantity"]) for m in sym_pending if m["side"] == "BUY")
                    max_sell = sum(float(m["quantity"]) for m in sym_pending if m["side"] == "SELL")
                    if not (exp_q - max_sell - tolerance <= act_q <= exp_q + max_buy + tolerance):
                        self._block(f"持仓与挂单区间不符（{sym}：账本 {exp_q} vs 嘉信 {act_q}），已停止交易")

                self._ledger["positions"] = expected_map
                self._ledger["pending_orders"] = pending
                self._update_daily_equity(cash_val, broker_positions)
                self._save()
                return

    def settled_order_id(self, intent_id: str, symbol: str, side: str) -> str | None:
        """仅对已完成仓位对账的同标的同方向委托确认旧编号，不创建新委托。"""
        with self._lock:
            if intent_id not in self._ledger.get("settled_intents", {}):
                return None
            needs_account = self._ledger.get("account_scope") or getattr(self._client, "venue_id", "") in {"schwab", "ibkr"}
        if needs_account:
            account, _, _ = self._client.account_snapshot(None)
            with self._lock:
                self._check_account(account)
        with self._lock:
            oid = self._ledger.get("settled_intents", {}).get(intent_id)
            record = self._ledger.get("settled_orders", {}).get(oid)
            if (record and (record["symbol"], record["side"]) == (symbol, side)
                    and oid not in self._ledger.get("unreconciled_buys", {})
                    and oid not in self._ledger.get("observed_buys", {})
                    and oid not in self._ledger.get("observed_sells", {}) and not self.is_blocked()):
                return oid
            return None

    def submit_limit(
        self,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        *,
        session_phase: str | None = None,
        client_intent_id: str | None = None,
        protective_exit: bool = False,
        require_no_same_side: bool = False,
        gross_cap_usd: float | None = None,
        pre_submit_check: Callable[[], bool] | None = None,
        final_check: Callable[[], bool] | None = None,
    ) -> str:
        # 入口严格校验 qty / limit_price 为有限正数，杜绝 NaN/Inf/<=0 污染 WAL 或进入券商
        if (
            isinstance(qty, bool)
            or isinstance(limit_price, bool)
            or not isinstance(qty, (int, float))
            or not isinstance(limit_price, (int, float))
            or not math.isfinite(float(qty))
            or not math.isfinite(float(limit_price))
            or float(qty) <= 0.0
            or float(limit_price) <= 0.0
        ):
            raise BrokerError("rejected", f"委托数量 ({qty}) 与限价 ({limit_price}) 必须为有限正数 (> 0)")

        norm_side_pre = str(side or "").strip().upper()
        # 初始只读同步在锁外执行；保护性 SELL 仅受同标的未决 SELL 阻断，不被无关未决 BUY 拦截。
        self.sync(allow_unresolved_intents=(norm_side_pre == "SELL"))
        # 在锁外获取现货步长，风险额度、持仓、意图和最终发单必须使用同一数量和限价。
        spot_terms = None
        reports_submission = _accepts_kwarg(self._client.place_limit, "report_submission", explicit=True)
        guarded_dispatch = (
            isinstance(self._client, SchwabClient) or getattr(self._client, "venue_id", None) == "ibkr"
            or getattr(self._client, "market_track", "") == "crypto_spot"
        ) and _accepts_kwarg(self._client.place_limit, "pre_submit_check", explicit=True)
        contract_id = None
        if getattr(self._client, "venue_id", "") == "ibkr" and guarded_dispatch:
            contract_id = self._client.resolve_conid(symbol.strip().upper())
        if getattr(self._client, "market_track", "") == "crypto_spot" and reports_submission:
            from quant_system.venues.base import spot_limit_terms

            spot_terms = spot_limit_terms(self._client, symbol, norm_side_pre, float(qty), float(limit_price))
        with self._lock:
            if self._account_hash is None:
                raise BrokerError("blocked", "缺少有效嘉信账户哈希")
            acct_hash = self._account_hash
            norm_sym = symbol.strip().upper()
            norm_side = side.strip().upper()
            if norm_side not in {"BUY", "SELL"}:
                raise BrokerError("rejected", f"非法委托方向：{side}")
            active_buys = {o.order_id for o in self._open_orders if o.side.strip().upper() == "BUY"}
            if norm_side == "BUY" and (
                self._ledger.get("unreconciled_buys") or self._ledger.get("failed_exits")
                or any(oid not in active_buys or seen.get("conflict")
                       for oid, seen in self._ledger.get("observed_buys", {}).items())
                or any(m.get("protective_exit") and m.get("status_uncertain")
                       for m in self._ledger["pending_orders"].values())
                or any(m.get("protective_exit") for m in self._ledger.get("pending_intents", {}).values())
            ):
                raise BrokerError("blocked", "存在未核实的外部买入或未完成的保护性减仓，禁止增加敞口")

            # FIX-3 & FIX-5: 若该标的存在未决意图 (UNKNOWN/SUBMITTING) 或未确认终态挂单，严格阻断新单；
            # 保护性 SELL 仅在存在同标的未决/不确定 SELL 时才阻断，绝不因未决 BUY 阻塞止损/止盈平仓。
            if norm_sym in self.blocked_symbols(side=norm_side):
                raise BrokerError(
                    "blocked",
                    f"{norm_sym} 存在未决下单意图或未确认终态挂单，已阻断重复下单",
                )

            raw_lp = float(limit_price)
            caps = getattr(self._client, "capabilities", None)
            if getattr(caps, "qty_decimals", None) == 0 and not float(qty).is_integer():
                raise BrokerError("rejected", "该通道仅支持整股，禁止对委托数量取整")
            if spot_terms is not None:
                clean_qty, clean_price = map(float, spot_terms)
                if require_no_same_side and (clean_qty != qty or clean_price != raw_lp):
                    raise BrokerError("rejected", "交易所步长已变化，请重新核对价量")
            elif isinstance(self._client, SchwabClient) or getattr(self._client, "venue_id", None) == "ibkr":
                clean_qty, clean_price = equity_limit_terms(norm_side, float(qty), raw_lp)
            elif getattr(self._client, "market_track", "") == "crypto_spot":
                clean_qty = round(float(qty), 6)
                clean_price = round(raw_lp, 2 if raw_lp >= 1.0 else (4 if raw_lp >= 0.01 else 8))
            else:
                clean_qty = round(float(qty), 4)
                clean_price = round(raw_lp, 4) if raw_lp < 1.0 else round(raw_lp, 2)
                if clean_price >= 1.0:
                    clean_price = round(clean_price, 2)
            if clean_qty <= 0.0 or clean_price <= 0.0:
                raise BrokerError("rejected", f"规整后委托数量 ({clean_qty}) 或限价 ({clean_price}) 必须严格 > 0")
            if norm_side == "BUY" and self._uses_spot_balance():
                if not norm_sym.endswith("USDT") or Decimal(str(clean_qty)) * Decimal(str(clean_price)) > Decimal(str(self.available_cash())):
                    raise BrokerError("rejected", "现货委托超过已核实的可用 USDT 余额或计价币不符")
            if (norm_side == "BUY" and isinstance(self._client, SchwabClient)
                    and Decimal(str(clean_qty)) * Decimal(str(clean_price)) > Decimal(str(self.available_cash()))):
                raise BrokerError("rejected", "嘉信委托超过已核实的当前可交易余额")
            if norm_side == "BUY" and gross_cap_usd is not None:
                # 只按本次对账后的实际敞口裁决，未成交卖单不能提前释放额度。
                costs = [Decimal(str(clean_qty)) * Decimal(str(clean_price))]
                marks = None
                if getattr(self._client, "_manual_spot", False) and self._positions:
                    marks = self._client.quotes(list(self._positions))
                for pos in self._positions.values():
                    cost = Decimal(str(abs(pos.quantity))) * Decimal(str(pos.avg_price))
                    mark = Decimal(str(abs(pos.market_value)))
                    if marks is not None:
                        q = marks.get(pos.symbol)
                        if (not q or q.symbol != pos.symbol or not 0 < q.bid <= q.ask or not math.isfinite(q.ask)
                                or not 0 <= (ensure_utc(self._clock()) - q.timestamp).total_seconds() <= 15):
                            raise BrokerError("rejected", "现货持仓缺少同源实时估值")
                        mark = Decimal(str(abs(pos.quantity))) * Decimal(str(q.ask))
                    if not cost.is_finite() or not mark.is_finite() or max(cost, mark) <= 0:
                        raise BrokerError("rejected", "持仓敞口无法核实")
                    costs.append(max(cost, mark))
                # 开放单、未决意图及账本在途单按单号合并。部分成交可能尚未反映在持仓，
                # 终态对账前保守冻结原单全额。
                for order in self.open_orders():
                    if order.side.strip().upper() != "BUY":
                        continue
                    quantity = Decimal(str(order.quantity))
                    price = Decimal(str(order.limit_price))
                    if not quantity.is_finite() or not price.is_finite() or quantity <= 0 or price <= 0:
                        raise BrokerError("rejected", "挂单敞口无法核实")
                    costs.append(quantity * price)
                if not math.isfinite(gross_cap_usd) or sum(costs) > Decimal(str(gross_cap_usd)):
                    raise BrokerError("rejected", "持仓、在途买单与本单合计超出实盘上限")
            # 手动终端按金额下单时重试数量可能变化。常规分批买入则保留不同数量的独立委托。
            if any(
                o.symbol.strip().upper() == norm_sym and o.side.strip().upper() == norm_side
                and (require_no_same_side or norm_side == "SELL" or o.quantity == clean_qty)
                for o in self._open_orders
            ):
                raise BrokerError("blocked", f"{norm_sym} 已有同向挂单，已阻断重复下单")
            if norm_side == "SELL":
                held = self._positions.get(norm_sym)
                confirmed = float(self._ledger["positions"].get(norm_sym, 0.0)) + sum(
                    float(m.get("last_filled") or 0.0) for m in self._ledger["pending_orders"].values()
                    if m["symbol"] == norm_sym and m["side"] == "BUY" and not m.get("invalid_terminal")
                )
                if (held is None or not math.isfinite(held.quantity) or clean_qty > held.quantity
                        or not math.isfinite(confirmed) or clean_qty > confirmed + (1e-10 if spot_terms else 1e-8)):
                    raise BrokerError("rejected", f"{norm_sym} 规整后的卖出数量超过已核实持仓")
                if self._uses_spot_balance():
                    available = getattr(held, "available_quantity", held.quantity)
                    if not math.isfinite(available) or not clean_qty <= available <= held.quantity:
                        raise BrokerError("rejected", "现货卖出数量超过已核实可用持仓")

            now = self._clock()
            explicit_cid = str(client_intent_id or "").strip()
            if not explicit_cid and f"{norm_side}:{norm_sym}" in self._ledger.get("anonymous_fills", {}):
                raise BrokerError("blocked", "已有无编号委托成交，不能区分重试与新单，请核对后使用新的委托编号")
            if explicit_cid:
                existing_pending = self._ledger.get("pending_orders") or {}
                existing_intents = self._ledger.get("pending_intents") or {}
                if explicit_cid in self._ledger.get("settled_intents", {}) or explicit_cid in existing_intents or any(
                    isinstance(m, dict) and str(m.get("client_intent_id") or "") == explicit_cid
                    for m in existing_pending.values()
                ):
                    raise BrokerError("blocked", f"重复的 client_intent_id ({explicit_cid})，已阻断重放下单")
            cid = explicit_cid or _deterministic_equity_intent_id(
                symbol=norm_sym,
                side=norm_side,
                qty=clean_qty,
                limit_price=clean_price,
                now=now,
            )
            known_ids = sorted(
                {o.order_id for o in self._open_orders}
                | set((self._ledger.get("pending_orders") or {}).keys())
            )
            intent_rec: dict[str, Any] = {
                "client_intent_id": cid,
                "anonymous": not explicit_cid,
                "protective_exit": protective_exit and norm_side == "SELL",
                "symbol": norm_sym,
                "side": norm_side,
                "quantity": clean_qty,
                "limit_price": clean_price,
                "session_phase": session_phase,
                "status": "SUBMITTING",
                "created_at": now.isoformat(),
                "known_order_ids": known_ids,
            }
            if guarded_dispatch:
                # 限流等待中退出时不能按预写时间认领其他客户端的同特征订单。
                intent_rec["dispatch_after"] = None
            if contract_id is not None:
                intent_rec["contract_id"] = contract_id
            # FIX-5: 提交前先 fsync 持久化确定性订单意图与 SUBMITTING 状态；写入在锁内原子完成。
            self._ledger.setdefault("pending_intents", {})[cid] = intent_rec
            self._inflight_intent_ids.add(cid)
            self._mutation_seq += 1
            try:
                self._save()
                dispatch_revision = self._disk_revision
                dispatch_seq = self._mutation_seq
                dispatch_client = self._client
            except Exception:
                self._inflight_intent_ids.discard(cid)
                raise

        place_kwargs: dict[str, Any] = {}
        if contract_id is not None:
            place_kwargs["expected_contract"] = contract_id
        if (
            session_phase
            and getattr(self._client, "market_track", "") != "crypto_spot"
            and _accepts_kwarg(self._client.place_limit, "session_phase")
        ):
            place_kwargs["session_phase"] = session_phase
        if _accepts_kwarg(self._client.place_limit, "client_order_id"):
            place_kwargs["client_order_id"] = cid
        if reports_submission:
            def report_submission(sent_qty: float, status: str | None = None, filled: float = 0.0,
                                  *, sent_price: float | None = None) -> None:
                if status is None and (sent_qty != clean_qty or sent_price != clean_price):
                    raise BrokerError("rejected", "交易所价量规则变化，禁止发送与风控不一致的委托")
                with self._lock:
                    if status is None and any(
                        o.order_id != f"INTENT:{cid}" and o.symbol.strip().upper() == norm_sym
                        and o.side.strip().upper() == norm_side and o.quantity == sent_qty
                        for o in self.open_orders()
                    ):
                        raise BrokerError("rejected", "按交易所步长规整后与同向在途委托数量相同")
                    previous = dict(intent_rec)
                    intent_rec["quantity"] = sent_qty
                    if status in _FILL_STATUSES or filled > 0:
                        intent_rec["fill_reported"] = True
                    if 0 < filled <= sent_qty:
                        intent_rec["last_filled"] = max(intent_rec.get("last_filled", 0.0), filled)
                    if status == "REPLACED":
                        intent_rec["replaced"] = True
                    if status == "CONFLICT" or filled > sent_qty:
                        intent_rec["invalid_terminal"] = True
                    if previous != intent_rec:
                        self._mutation_seq += 1
                        self._save()

            place_kwargs["report_submission"] = report_submission

        dispatch_after: datetime | None = None
        disk_changed = False
        # 真正网络下单不在全局锁内：否则慢 POST/超时会让 KILL 与保护性 SELL 一起排队。
        try:
            if guarded_dispatch:
                def ready_to_send() -> bool:
                    nonlocal dispatch_after, disk_changed
                    with self._lock:
                        if self._ledger.get("blocked"):
                            return False
                    if pre_submit_check is not None and pre_submit_check() is not True:
                        return False
                    # 等待、授权及再次确认期间，另一实例可能封停或改写账本。
                    disk_changed = True
                    with self._lock, FileLock(self.ledger_path.with_suffix(".lock")):
                        if json.loads(self.ledger_path.read_text(encoding="utf-8")) != self._ledger:
                            return False
                        snapshot = self.ledger_path.stat()
                        disk_changed = False
                    # 等锁期间可能急停。授权回调可访问外部服务，必须在两把锁外复核。
                    if pre_submit_check is not None and pre_submit_check() is not True:
                        return False
                    # 文件查询也可能等待。核对版本后再复核本机撤权信号，之后只查内存。
                    disk_changed = True
                    latest = self.ledger_path.stat()
                    if (latest.st_ino != snapshot.st_ino or latest.st_mtime_ns != snapshot.st_mtime_ns
                            or latest.st_size != snapshot.st_size):
                        return False
                    disk_changed = False
                    if final_check is not None and final_check() is not True:
                        return False
                    if not self._lock.acquire(blocking=False):
                        return False
                    try:
                        if (self._ledger.get("blocked") or self._disk_revision != dispatch_revision
                                or self._mutation_seq != dispatch_seq or self._client is not dispatch_client
                                or self._account_hash != acct_hash or cid not in self._inflight_intent_ids
                                or self._ledger["pending_intents"].get(cid) is not intent_rec
                                or intent_rec["status"] != "SUBMITTING"):
                            return False
                        self._check_account(acct_hash)
                        stamp = ensure_utc(self._clock())
                        if stamp < (dispatch_after or ensure_utc(now)):
                            return False
                        dispatch_after = dispatch_after or stamp
                        return True
                    finally:
                        self._lock.release()

                place_kwargs["pre_submit_check"] = ready_to_send
            elif pre_submit_check is not None or final_check is not None:
                try:
                    valid = all(check() is True for check in (pre_submit_check, final_check) if check is not None)
                except Exception:
                    valid = False
                if not valid:
                    raise BrokerError("rejected", "提交前实盘授权失效")
            order_id = self._client.place_limit(
                acct_hash,
                norm_sym,
                norm_side,
                clean_qty,
                clean_price,
                **place_kwargs,
            )
            if not isinstance(order_id, str) or not order_id.strip():
                raise BrokerError("unknown", "缺少有效订单回执，须重新对账")
        except Exception as err:  # noqa: BLE001
            if disk_changed:
                with self._lock:
                    self._inflight_intent_ids.discard(cid)
                    self._ledger["blocked"] = True
                    self._ledger["blocked_reason"] = "提交前实盘账本已变化，须重新加载并对账"
                    raise BrokerError("blocked", self._ledger["blocked_reason"]) from None
            # 确定性被拒 (rejected/auth)：未受理，清理意图并原样抛出
            if isinstance(err, BrokerError) and err.category in {"rejected", "auth"}:
                with self._lock:
                    self._inflight_intent_ids.discard(cid)
                    self._ledger.setdefault("pending_intents", {}).pop(cid, None)
                    if intent_rec["protective_exit"]:
                        self._ledger.setdefault("failed_exits", {})[norm_sym] = cid
                    self._mutation_seq += 1
                    self._save()
                raise
            # 超时/断连/5xx/未知异常：绝不自动重放 POST，绝不立刻删意图！标记 UNKNOWN 落盘并尝试只读查单补偿
            with self._lock:
                self._inflight_intent_ids.discard(cid)
                intent_rec["status"] = "UNKNOWN"
                if dispatch_after is not None:
                    intent_rec["dispatch_after"] = dispatch_after.isoformat()
                intent_rec["last_error"] = type(err).__name__
                intent_rec["updated_at"] = self._clock().isoformat()
                self._ledger.setdefault("pending_intents", {})[cid] = intent_rec
                self._mutation_seq += 1
                self._save()
            try:
                fresh_open, terminal = self._read_orders(acct_hash)
                with self._lock:
                    self._open_orders = fresh_open
                    self._remember_open_orders(fresh_open)
                self._reconcile_pending_intents(acct_hash, fresh_open)
                with self._lock:
                    self._remember_terminal(terminal)
                    self._save()
            except Exception:  # noqa: BLE001
                pass
            raise

        with self._lock:
            day_key = now.astimezone(ET).date().isoformat()
            self._inflight_intent_ids.discard(cid)
            order_id = order_id.strip()
            if (order_id in self._ledger["pending_orders"] or order_id in known_ids
                    or order_id in self._ledger.get("settled_intents", {}).values()):
                intent_rec["status"] = "UNKNOWN"
                self._block("券商返回重复订单编号，禁止覆盖原记录")
            self._ledger.setdefault("pending_intents", {}).pop(cid, None)
            pending_orders = self._ledger.setdefault("pending_orders", {})
            pending_orders[order_id] = {
                "symbol": norm_sym,
                "side": norm_side,
                "quantity": intent_rec["quantity"],
                **{key: intent_rec[key] for key in ("last_filled", "fill_reported", "replaced", "invalid_terminal", "contract_id", "session_phase") if key in intent_rec},
                "limit_price": clean_price,
                "submitted_at": (dispatch_after or now).isoformat(),
                "client_intent_id": cid,
                "anonymous": intent_rec["anonymous"],
                "protective_exit": intent_rec["protective_exit"],
            }
            if norm_side == "BUY":
                orders_map = self._ledger.setdefault("orders_by_day", {})
                orders_map[day_key] = int(orders_map.get(day_key, 0)) + 1
            self._mutation_seq += 1
            self._save()
        # 下单后立即复核一次持仓与挂单
        self.sync(allow_unresolved_intents=(norm_side_pre == "SELL"))
        if self._ledger.get("failed_exits", {}).get(norm_sym) == order_id:
            raise BrokerError("blocked", "保护性减仓未全部成交，已禁止增加敞口")
        if require_no_same_side and self._ledger.get("settled_orders", {}).get(order_id, {}).get("filled") == 0:
            raise BrokerError("rejected", "委托已终止且零成交")
        return order_id

    def cancel(self, order_id: str) -> None:
        # 整个撤销调用（账户补查、撤销、复核）都不持有状态锁；急停监控与保护性 SELL 可并行进入。
        with self._lock:
            acct_hash = self._account_hash
            blocked = self.is_blocked()
        if acct_hash is None:
            if not blocked:
                self.sync()
            else:
                acct_hash, cash_val, broker_positions = self._client.account_snapshot(None)
                with self._lock:
                    self._account_hash = acct_hash
                    self._cash = cash_val
                    self._positions = broker_positions
        with self._lock:
            acct_hash = self._account_hash
            blocked = self.is_blocked()
            if acct_hash is None:
                raise BrokerError("blocked", "缺少有效嘉信账户哈希")
            self._check_account(acct_hash)
            self._mutation_seq += 1
            symbol = (self._ledger.get("pending_orders", {}).get(order_id) or {}).get("symbol")
            if not symbol:
                symbol = next((o.symbol for o in self._open_orders if o.order_id == order_id), None)
        kwargs = {"symbol": symbol} if symbol and _accepts_kwarg(self._client.cancel, "symbol") else {}
        self._client.cancel(acct_hash, order_id, **kwargs)
        with self._lock:
            self._mutation_seq += 1
            blocked = self.is_blocked()
        if not blocked:
            self.sync()
        else:
            self.refresh_open_orders()
