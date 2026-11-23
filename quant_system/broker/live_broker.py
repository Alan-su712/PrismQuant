"""嘉信实盘执行器：与模拟盘同接口，执行下单前后持仓核对与异常阻断。"""

from __future__ import annotations

import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.schwab_client import TERMINAL_ORDER_STATUSES, SchwabClient
from quant_system.calendar import ET
from quant_system.paths import LIVE_LEDGER_PATH


class LiveBroker:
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
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.ledger_path.parent,
                prefix="live-",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(json.dumps(payload, ensure_ascii=False, indent=2))
            os.replace(tmp_path, self.ledger_path)
        except OSError as error:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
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

    def orders_today(self, day_str: str | None = None) -> int:
        key = day_str or self._clock().astimezone(ET).date().isoformat()
        return int((self._ledger.get("orders_by_day") or {}).get(key, 0))

    def daily_pnl(self, day_str: str | None = None) -> float:
        key = day_str or self._clock().astimezone(ET).date().isoformat()
        day_rec = (self._ledger.get("daily_equity") or {}).get(key)
        if not isinstance(day_rec, dict):
            return 0.0
        start_eq = float(day_rec.get("start_equity", 0.0))
        last_eq = float(day_rec.get("last_equity", start_eq))
        return round(last_eq - start_eq, 4)

    def mark_stopped_out(self, symbol: str, day_str: str | None = None) -> None:
        key = day_str or self._clock().astimezone(ET).date().isoformat()
        bucket = self._ledger.setdefault("stopped_out_by_day", {}).setdefault(key, [])
        norm = symbol.strip().upper()
        if norm not in bucket:
            bucket.append(norm)
            self._save()

    def stopped_out_symbols(self, day_str: str | None = None) -> set[str]:
        key = day_str or self._clock().astimezone(ET).date().isoformat()
        return set((self._ledger.get("stopped_out_by_day") or {}).get(key, []))

    def _update_daily_equity(self, cash_val: float, broker_positions: dict[str, Position]) -> None:
        key = self._clock().astimezone(ET).date().isoformat()
        pos_val = sum(
            (p.market_value if p.market_value > 0 else p.quantity * p.avg_price)
            for p in broker_positions.values()
        )
        equity = round(float(cash_val) + pos_val, 4)
        daily = self._ledger.setdefault("daily_equity", {})
        if key not in daily:
            prev_eq = equity
            if daily:
                last_day = sorted(daily.keys())[-1]
                prev_eq = float(daily[last_day].get("last_equity", equity))
            daily[key] = {"start_equity": prev_eq, "last_equity": equity}
        else:
            daily[key]["last_equity"] = equity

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

        # 如果本地记录有挂单但远端已不在未完成列表中，或已部分/全部成交，则对受影响标的做强对账前先更新预期
        # 严格规则：只有存在未完成/刚完结的本系统委托才允许持仓按委托方向和数量变化；
        # 若远端持仓与账本不一致且无对应挂单能解释，直接阻断！
        resolved_ids = []
        now_ts = self._clock()
        for oid, meta in pending.items():
            sym = str(meta["symbol"])
            side = str(meta["side"])
            qty = float(meta["quantity"])
            if oid in active_ids:
                continue
            # 订单已从 open_orders 消失：可能成交，也可能被撤单/拒绝，也可能只是券商最终一致性延迟。
            # 先给 15 秒宽限，并优先向券商查询该订单的终态，避免误判导致永久阻断。
            try:
                submitted = datetime.fromisoformat(str(meta.get("submitted_at")))
                if submitted.tzinfo is None:
                    submitted = submitted.replace(tzinfo=timezone.utc)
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
            prev_qty = expected_map.get(sym, 0.0)
            actual_qty = broker_qty_map.get(sym, 0.0)
            delta = round(actual_qty - prev_qty, 4)
            # 券商说订单已成交，但 /accounts 持仓快照还没更新：再等一轮，不要误判为持仓异常而锁死
            if (status == "FILLED" or filled > 1e-6) and abs(delta) < filled - 1e-4 and age_s < 30.0:
                continue
            max_delta = qty if side == "BUY" else -qty
            if side == "BUY" and -1e-4 <= delta <= max_delta + 1e-4:
                expected_map[sym] = actual_qty
                if expected_map[sym] <= 1e-6:
                    expected_map.pop(sym, None)
                resolved_ids.append(oid)
            elif side == "SELL" and max_delta - 1e-4 <= delta <= 1e-4:
                expected_map[sym] = actual_qty
                if expected_map[sym] <= 1e-6:
                    expected_map.pop(sym, None)
                resolved_ids.append(oid)
            else:
                self._block(f"订单 {oid} ({sym}) 结束后持仓变化异常：预期基线 {prev_qty}，实际 {actual_qty}")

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

    def submit_limit(self, symbol: str, side: str, qty: float, limit_price: float) -> str:
        self.sync()
        if self._account_hash is None:
            raise BrokerError("blocked", "缺少有效嘉信账户哈希")
        norm_sym = symbol.strip().upper()
        norm_side = side.strip().upper()
        clean_qty = round(float(qty), 4)
        clean_price = round(float(limit_price), 2)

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
