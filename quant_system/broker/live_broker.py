"""嘉信实盘执行器：与模拟盘同接口，执行下单前后持仓核对与异常阻断。"""

from __future__ import annotations

import inspect
import json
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


def _accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.name == name or p.kind == inspect.Parameter.VAR_KEYWORD:
            return True
    return False


class LiveBroker(LedgerBookkeepingMixin):
    """嘉信实盘券商适配器；任何持仓不一致立即进入 blocked 状态并停机。"""

    def __init__(
        self,
        client: SchwabClient,
        ledger_path: Path | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._client = client
        self.ledger_path = Path(ledger_path or LIVE_LEDGER_PATH)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._account_hash: str | None = None
        self._cash: float = 0.0
        self._positions: dict[str, Position] = {}
        self._open_orders: list[OpenOrder] = []
        self._ledger = self._load_or_init()

    def _load_or_init(self) -> dict:
        if not self.ledger_path.exists():
            data = {
                "initialized": False,
                "blocked": False,
                "blocked_reason": "",
                "positions": {},
                "pending_orders": {},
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
        return raw

    def _save(self, data: dict | None = None) -> None:
        payload = data if data is not None else self._ledger
        payload["updated_at"] = self._clock().isoformat()
        try:
            with FileLock(self.ledger_path.with_suffix(".lock")):
                atomic_write_json(self.ledger_path, payload)
        except OSError as error:
            raise BrokerError("blocked", f"无法写入实盘账本：{error}") from None

    def is_blocked(self) -> bool:
        return bool(self._ledger.get("blocked", False))

    def blocked_reason(self) -> str:
        return str(self._ledger.get("blocked_reason") or "")

    def _block(self, reason: str) -> None:
        self._ledger["blocked"] = True
        self._ledger["blocked_reason"] = reason
        self._save()
        raise BrokerError("blocked", reason)

    def cash(self) -> float:
        return round(self._cash, 4)

    def positions(self) -> dict[str, Position]:
        return dict(self._positions)

    def open_orders(self) -> list[OpenOrder]:
        return list(self._open_orders)

    def _update_daily_equity(self, cash_val: float, broker_positions: dict[str, Position]) -> None:
        key = self._clock().astimezone(ET).date().isoformat()
        pos_val = sum(
            (p.market_value if p.market_value > 0 else p.quantity * p.avg_price)
            for p in broker_positions.values()
        )
        equity = round(float(cash_val) + pos_val, 4)
        self._record_daily_equity(equity, key)

    def sync(self, quotes: dict[str, Quote] | None = None) -> None:
        del quotes
        if self.is_blocked():
            raise BrokerError("blocked", f"实盘处于阻断状态：{self.blocked_reason()}")

        acct_hash, cash_val, broker_positions = self._client.account_snapshot(self._account_hash)
        self._account_hash = acct_hash
        self._cash = cash_val
        orders = self._client.open_orders(acct_hash, now=self._clock())
        self._positions = broker_positions
        self._open_orders = orders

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

        # 按标的聚合已离开 open_orders 的挂单做对账（防止同标的多笔委托在同周期结算时逐笔比对误触发阻断）
        settled_by_sym: dict[str, list[dict]] = {}
        candidate_ids: set[str] = set()
        now_ts = ensure_utc(self._clock())
        for oid, meta in pending.items():
            if oid in active_ids:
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
            status = ""
            filled = 0.0
            try:
                status, filled = self._client.get_order_status(acct_hash, oid)
                status_known = status in TERMINAL_ORDER_STATUSES
            except (BrokerError, AttributeError):
                status_known = False
            if not status_known and age_s < 15.0:
                continue
            settled_by_sym.setdefault(sym, []).append(
                {
                    "oid": oid,
                    "side": side,
                    "qty": qty,
                    "age_s": age_s,
                    "status": status,
                    "filled": float(filled),
                }
            )
            candidate_ids.add(oid)

        resolved_ids: list[str] = []
        for sym, sym_orders in settled_by_sym.items():
            prev_qty = expected_map.get(sym, 0.0)
            actual_qty = broker_qty_map.get(sym, 0.0)
            delta = round(actual_qty - prev_qty, 4)

            any_filled = any(o["status"] == "FILLED" or o["filled"] > 1e-6 for o in sym_orders)
            net_confirmed = sum(
                (o["filled"] if o["side"] == "BUY" else -o["filled"])
                for o in sym_orders
                if (o["status"] == "FILLED" or o["filled"] > 1e-6)
            )
            min_age_s = min(o["age_s"] for o in sym_orders)
            # 券商已确认成交，但 /accounts 持仓快照尚在延迟追赶：宽限 30s 内继续等待
            if any_filled and min_age_s < 30.0:
                if (net_confirmed > 1e-6 and delta < net_confirmed - 1e-4) or (
                    net_confirmed < -1e-6 and delta > net_confirmed + 1e-4
                ):
                    continue

            still_active = [
                m
                for id_, m in pending.items()
                if id_ not in candidate_ids and str(m["symbol"]) == sym
            ]
            settled_buy = sum(o["qty"] for o in sym_orders if o["side"] == "BUY")
            settled_sell = sum(o["qty"] for o in sym_orders if o["side"] == "SELL")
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

        # 检查仍处于 active 的挂单（可能部分成交）与无挂单标的的持仓是否一致
        active_by_sym: dict[str, list[dict]] = {}
        for oid, meta in pending.items():
            active_by_sym.setdefault(str(meta["symbol"]), []).append(meta)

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

    def submit_limit(
        self,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        *,
        session_phase: str | None = None,
    ) -> str:
        self.sync()
        if self._account_hash is None:
            raise BrokerError("blocked", "缺少有效嘉信账户哈希")
        norm_sym = symbol.strip().upper()
        norm_side = side.strip().upper()
        raw_lp = float(limit_price)
        if getattr(self._client, "market_track", "") == "crypto_spot":
            clean_qty = round(float(qty), 6)
            clean_price = round(raw_lp, 2 if raw_lp >= 1.0 else (4 if raw_lp >= 0.01 else 8))
        else:
            clean_qty = round(float(qty), 4)
            clean_price = round(raw_lp, 4) if raw_lp < 1.0 else round(raw_lp, 2)
            if clean_price >= 1.0:
                clean_price = round(clean_price, 2)

        if (
            session_phase
            and getattr(self._client, "market_track", "") != "crypto_spot"
            and _accepts_kwarg(self._client.place_limit, "session_phase")
        ):
            order_id = self._client.place_limit(
                self._account_hash,
                norm_sym,
                norm_side,
                clean_qty,
                clean_price,
                session_phase=session_phase,
            )
        else:
            order_id = self._client.place_limit(
                self._account_hash,
                norm_sym,
                norm_side,
                clean_qty,
                clean_price,
            )
        now = self._clock()
        day_key = now.astimezone(ET).date().isoformat()
        self._ledger.setdefault("pending_orders", {})[order_id] = {
            "symbol": norm_sym,
            "side": norm_side,
            "quantity": clean_qty,
            "limit_price": clean_price,
            "submitted_at": now.isoformat(),
        }
        if norm_side == "BUY":
            orders_map = self._ledger.setdefault("orders_by_day", {})
            orders_map[day_key] = int(orders_map.get(day_key, 0)) + 1
        self._save()
        # 下单后立即复核一次持仓与挂单
        self.sync()
        return order_id

    def cancel(self, order_id: str) -> None:
        if self._account_hash is None:
            self.sync()
        if self._account_hash is None:
            raise BrokerError("blocked", "缺少有效嘉信账户哈希")
        self._client.cancel(self._account_hash, order_id)
        self.sync()
