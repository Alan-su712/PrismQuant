"""嘉信实盘执行器：与模拟盘同接口，执行下单前后持仓核对与异常阻断。"""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import (
    BrokerError,
    LedgerBookkeepingMixin,
    OpenOrder,
    Position,
    Quote,
)
from quant_system.broker.schwab_client import TERMINAL_ORDER_STATUSES, SchwabClient
from quant_system.calendar import ET
from quant_system.io_utils import FileLock, atomic_write_json, ensure_utc
from quant_system.paths import LIVE_LEDGER_PATH

PROVEN_TERMINAL_ORDER_STATUSES: frozenset[str] = frozenset(TERMINAL_ORDER_STATUSES) | {"CANCELLED"}
_UNRESOLVED_INTENT_STATUSES: frozenset[str] = frozenset({"PREPARED", "SUBMITTING", "UNKNOWN"})


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD:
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

    def _save(self, data: dict | None = None) -> None:
        with self._lock:
            payload = data if data is not None else self._ledger
            payload["updated_at"] = self._clock().isoformat()
            try:
                with FileLock(self.ledger_path.with_suffix(".lock")):
                    atomic_write_json(self.ledger_path, payload)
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
                    with FileLock(self.ledger_path.with_suffix(".lock")):
                        atomic_write_json(self.ledger_path, target_payload)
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
            out: set[str] = set()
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
            reserved = 0.0
            for o in self.open_orders():
                if str(o.side).upper() != "BUY":
                    continue
                rem_qty = max(0.0, float(o.quantity) - float(o.filled_quantity))
                px = float(o.limit_price)
                if math.isfinite(rem_qty) and math.isfinite(px) and rem_qty > 0.0 and px > 0.0:
                    reserved += rem_qty * px
            base_cash = float(self._cash)
            if not math.isfinite(base_cash):
                return 0.0
            return round(max(0.0, base_cash - reserved), 4)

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
        orders = list(self._client.open_orders(acct_hash, now=self._clock()))
        with self._lock:
            self._open_orders = orders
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
            created_dt = ensure_utc(datetime.fromisoformat(str(intent.get("created_at"))))
        except (TypeError, ValueError):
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
                )
                if isinstance(found, dict) and str(found.get("order_id") or "").strip():
                    return "found", found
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
                o_filled = float(item.get("filled_quantity") or 0.0)
                o_px = float(item.get("limit_price") or 0.0)
                o_status = str(item.get("status") or "WORKING").strip().upper()
            else:
                oid = str(getattr(item, "order_id", "") or "").strip()
                item_cid = str(getattr(item, "client_order_id", "") or "").strip()
                o_sym = str(getattr(item, "symbol", "") or "").strip().upper()
                o_side = str(getattr(item, "side", "") or "").strip().upper()
                o_qty = float(getattr(item, "quantity", 0.0) or 0.0)
                o_filled = float(getattr(item, "filled_quantity", 0.0) or 0.0)
                o_px = float(getattr(item, "limit_price", 0.0) or 0.0)
                o_status = str(getattr(item, "status", "WORKING") or "WORKING").strip().upper()
            if not oid or oid in known_ids:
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

        for item in candidates:
            hit = _row_to_match(item)
            if hit is not None:
                return "found", hit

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

        outcomes: dict[str, tuple[str, dict[str, Any] | None]] = {}
        claimed_ids: set[str] = set()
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
                    m_filled = float(match.get("filled_quantity") or 0.0)
                    if m_status in (PROVEN_TERMINAL_ORDER_STATUSES - {"FILLED"}) and m_filled <= 1e-6:
                        # 明确证明已撤单/拒单/过期且零成交 -> 安全解除意图
                        intents.pop(cid, None)
                        mutated = True
                    else:
                        if oid not in pending:
                            pending[oid] = {
                                "symbol": str(rec.get("symbol") or "").strip().upper(),
                                "side": str(rec.get("side") or "").strip().upper(),
                                "quantity": float(match.get("quantity") or rec.get("quantity") or 0.0),
                                "limit_price": float(rec.get("limit_price") or 0.0),
                                "submitted_at": str(rec.get("created_at") or now_dt.isoformat()),
                                "client_intent_id": cid,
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
                start_seq = self._mutation_seq

            # 所有券商网络 I/O 均在 self._lock 之外：否则慢查询/重试会阻塞急停撤单与保护性 SELL。
            acct_hash, cash_val, broker_positions = self._client.account_snapshot(account_hash_before)
            orders = self._client.open_orders(acct_hash, now=self._clock())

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
            order_status_results: dict[str, tuple[bool, str, float]] = {}
            for oid, meta in status_targets.items():
                try:
                    raw_status, raw_filled = self._client.get_order_status(acct_hash, oid)
                    status = str(raw_status or "").strip().upper()
                    filled = float(raw_filled or 0.0)
                    status_known = status in PROVEN_TERMINAL_ORDER_STATUSES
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

                if unresolved_restart and not allow_unresolved_intents:
                    self._startup_unresolved_intents = True
                    self._save()
                    raise BrokerError(
                        "blocked",
                        f"启动恢复检测到未决下单意图尚未证实去向 ({','.join(unresolved_restart)})，已 fail-closed 阻断交易",
                    )

                broker_qty_map = {sym: round(pos.quantity, 4) for sym, pos in broker_positions.items()}
                if not self._ledger.get("initialized"):
                    self._ledger["positions"] = broker_qty_map
                    self._ledger["initialized"] = True
                    self._update_daily_equity(cash_val, broker_positions)
                    self._save()
                    return

                expected_map = {str(k): round(float(v), 4) for k, v in (self._ledger.get("positions") or {}).items()}
                pending = dict(self._ledger.get("pending_orders") or {})
                active_ids = {o.order_id for o in orders}

                # FIX-3: 只有明确终态（FILLED/CANCELED/CANCELLED/REJECTED/EXPIRED/REPLACED）才能结算并删除 pending。
                # WORKING、其他非终态、查询异常必须保留 pending 并阻断该标的，绝不能按等待时长升级为终态！
                settled_by_sym: dict[str, list[dict]] = {}
                candidate_ids: set[str] = set()
                now_ts = ensure_utc(self._clock())
                for oid, meta in pending.items():
                    if oid in active_ids:
                        meta["status_uncertain"] = False
                        meta["last_status"] = "WORKING"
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
                    if not status_known:
                        meta["status_uncertain"] = True
                        meta["last_status"] = status or "UNKNOWN"
                        meta["last_filled"] = float(filled)
                        meta["last_checked_at"] = now_ts.isoformat()
                        continue
                    meta["status_uncertain"] = False
                    meta["last_status"] = status
                    meta["last_filled"] = float(filled)

                    # 精确确认成交量：仅当终态为 FILLED 且券商缺字段报 filled==0 时回退委托 qty，
                    # CANCELED/CANCELLED/REJECTED/EXPIRED/REPLACED 且 filled==0 严格计为 0，杜绝洗白外部幽灵持仓。
                    filled_val = max(0.0, float(filled))
                    if filled_val > 1e-6:
                        confirmed_filled = filled_val
                    elif status == "FILLED":
                        confirmed_filled = max(0.0, qty)
                    else:
                        confirmed_filled = 0.0

                    # 首次观测到终态成交时记录 fill_detected_at，30s /accounts 延迟宽限窗从此时起算而非 submitted_at。
                    fill_age_s = age_s
                    if confirmed_filled > 1e-6:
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
                    delta = round(actual_qty - prev_qty, 4)

                    filled_orders = [o for o in sym_orders if o["confirmed_filled"] > 1e-6]
                    any_filled = bool(filled_orders)
                    net_confirmed = sum(
                        (o["confirmed_filled"] if o["side"] == "BUY" else -o["confirmed_filled"])
                        for o in filled_orders
                    )
                    min_fill_age_s = min((o["fill_age_s"] for o in filled_orders), default=999.0)
                    # 券商已确认成交，但 /accounts 持仓快照尚在延迟追赶：自首次观测到成交起宽限 30s 内继续等待
                    if any_filled and min_fill_age_s < 30.0:
                        if (net_confirmed > 1e-6 and delta < net_confirmed - 1e-4) or (
                            net_confirmed < -1e-6 and delta > net_confirmed + 1e-4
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

                    min_allowed_delta = -(settled_sell + active_sell) - 1e-4
                    max_allowed_delta = (settled_buy + active_buy) + 1e-4
                    if min_allowed_delta <= delta <= max_allowed_delta:
                        if not still_active:
                            new_exp = actual_qty
                        else:
                            clamped_delta = max(-settled_sell, min(settled_buy, delta))
                            new_exp = round(prev_qty + clamped_delta, 4)
                        if new_exp <= 1e-6:
                            expected_map.pop(sym, None)
                        else:
                            expected_map[sym] = new_exp
                        resolved_ids.extend(o["oid"] for o in sym_orders)
                    else:
                        oids_str = ",".join(o["oid"] for o in sym_orders)
                        self._block(f"订单 {oids_str} ({sym}) 结束后持仓变化异常：预期基线 {prev_qty}，实际 {actual_qty}")

                for oid in resolved_ids:
                    pending.pop(oid, None)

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
                    if abs(act_q - exp_q) <= 1e-4:
                        continue
                    sym_pending = active_by_sym.get(sym, [])
                    if not sym_pending:
                        self._block(f"持仓与本地实盘账本不一致（{sym}：账本 {exp_q} vs 嘉信 {act_q}），已停止交易")
                    max_buy = sum(float(m["quantity"]) for m in sym_pending if m["side"] == "BUY")
                    max_sell = sum(float(m["quantity"]) for m in sym_pending if m["side"] == "SELL")
                    if not (exp_q - max_sell - 1e-4 <= act_q <= exp_q + max_buy + 1e-4):
                        self._block(f"持仓与挂单区间不符（{sym}：账本 {exp_q} vs 嘉信 {act_q}），已停止交易")

                self._ledger["positions"] = expected_map
                self._ledger["pending_orders"] = pending
                self._update_daily_equity(cash_val, broker_positions)
                self._save()
                return

    def submit_limit(
        self,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        *,
        session_phase: str | None = None,
        client_intent_id: str | None = None,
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
        with self._lock:
            if self._account_hash is None:
                raise BrokerError("blocked", "缺少有效嘉信账户哈希")
            acct_hash = self._account_hash
            norm_sym = symbol.strip().upper()
            norm_side = side.strip().upper()
            if norm_side not in {"BUY", "SELL"}:
                raise BrokerError("rejected", f"非法委托方向：{side}")

            # FIX-3 & FIX-5: 若该标的存在未决意图 (UNKNOWN/SUBMITTING) 或未确认终态挂单，严格阻断新单；
            # 保护性 SELL 仅在存在同标的未决/不确定 SELL 时才阻断，绝不因未决 BUY 阻塞止损/止盈平仓。
            if norm_sym in self.blocked_symbols(side=norm_side):
                raise BrokerError(
                    "blocked",
                    f"{norm_sym} 存在未决下单意图或未确认终态挂单，已阻断重复下单",
                )

            raw_lp = float(limit_price)
            if getattr(self._client, "market_track", "") == "crypto_spot":
                clean_qty = round(float(qty), 6)
                clean_price = round(raw_lp, 2 if raw_lp >= 1.0 else (4 if raw_lp >= 0.01 else 8))
            else:
                clean_qty = round(float(qty), 4)
                clean_price = round(raw_lp, 4) if raw_lp < 1.0 else round(raw_lp, 2)
                if clean_price >= 1.0:
                    clean_price = round(clean_price, 2)
            if clean_qty <= 0.0 or clean_price <= 0.0:
                raise BrokerError("rejected", f"规整后委托数量 ({clean_qty}) 或限价 ({clean_price}) 必须严格 > 0")

            now = self._clock()
            explicit_cid = str(client_intent_id or "").strip()
            if explicit_cid:
                existing_pending = self._ledger.get("pending_orders") or {}
                existing_intents = self._ledger.get("pending_intents") or {}
                if explicit_cid in existing_intents or any(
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
                "symbol": norm_sym,
                "side": norm_side,
                "quantity": clean_qty,
                "limit_price": clean_price,
                "session_phase": session_phase,
                "status": "SUBMITTING",
                "created_at": now.isoformat(),
                "known_order_ids": known_ids,
            }
            # FIX-5: 提交前先 fsync 持久化确定性订单意图与 SUBMITTING 状态；写入在锁内原子完成。
            self._ledger.setdefault("pending_intents", {})[cid] = intent_rec
            self._inflight_intent_ids.add(cid)
            self._mutation_seq += 1
            try:
                self._save()
            except Exception:
                self._inflight_intent_ids.discard(cid)
                raise

        place_kwargs: dict[str, Any] = {}
        if (
            session_phase
            and getattr(self._client, "market_track", "") != "crypto_spot"
            and _accepts_kwarg(self._client.place_limit, "session_phase")
        ):
            place_kwargs["session_phase"] = session_phase
        if _accepts_kwarg(self._client.place_limit, "client_order_id"):
            place_kwargs["client_order_id"] = cid

        # 真正网络下单不在全局锁内：否则慢 POST/超时会让 KILL 与保护性 SELL 一起排队。
        try:
            order_id = self._client.place_limit(
                acct_hash,
                norm_sym,
                norm_side,
                clean_qty,
                clean_price,
                **place_kwargs,
            )
        except Exception as err:  # noqa: BLE001
            # 确定性被拒 (rejected/auth)：未受理，清理意图并原样抛出
            if isinstance(err, BrokerError) and err.category in {"rejected", "auth"}:
                with self._lock:
                    self._inflight_intent_ids.discard(cid)
                    self._ledger.setdefault("pending_intents", {}).pop(cid, None)
                    self._mutation_seq += 1
                    self._save()
                raise
            # 超时/断连/5xx/未知异常：绝不自动重放 POST，绝不立刻删意图！标记 UNKNOWN 落盘并尝试只读查单补偿
            with self._lock:
                self._inflight_intent_ids.discard(cid)
                intent_rec["status"] = "UNKNOWN"
                intent_rec["last_error"] = f"{type(err).__name__}: {err}"
                intent_rec["updated_at"] = self._clock().isoformat()
                self._ledger.setdefault("pending_intents", {})[cid] = intent_rec
                self._mutation_seq += 1
                self._save()
            try:
                fresh_open = list(self._client.open_orders(acct_hash, now=self._clock()))
                with self._lock:
                    self._open_orders = fresh_open
                self._reconcile_pending_intents(acct_hash, fresh_open)
                with self._lock:
                    self._save()
            except Exception:  # noqa: BLE001
                pass
            raise

        with self._lock:
            day_key = now.astimezone(ET).date().isoformat()
            self._inflight_intent_ids.discard(cid)
            self._ledger.setdefault("pending_intents", {}).pop(cid, None)
            pending_orders = self._ledger.setdefault("pending_orders", {})
            already_tracked = order_id in pending_orders
            pending_orders[order_id] = {
                "symbol": norm_sym,
                "side": norm_side,
                "quantity": clean_qty,
                "limit_price": clean_price,
                "submitted_at": now.isoformat(),
                "client_intent_id": cid,
            }
            if norm_side == "BUY" and not already_tracked:
                orders_map = self._ledger.setdefault("orders_by_day", {})
                orders_map[day_key] = int(orders_map.get(day_key, 0)) + 1
            self._mutation_seq += 1
            self._save()
        # 下单后立即复核一次持仓与挂单
        self.sync(allow_unresolved_intents=(norm_side_pre == "SELL"))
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
            self._mutation_seq += 1
        self._client.cancel(acct_hash, order_id)
        with self._lock:
            self._mutation_seq += 1
            blocked = self.is_blocked()
        if not blocked:
            self.sync()
        else:
            self.refresh_open_orders()
