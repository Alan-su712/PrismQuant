"""本地实时模拟盘撮合器与原子 JSON 账本。"""

from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from quant_system.broker.base import (
    BrokerError,
    LedgerBookkeepingMixin,
    OpenOrder,
    Position,
    Quote,
)
from quant_system.calendar import ET
from quant_system.io_utils import FileLock, atomic_write_json
from quant_system.paths import PAPER_LEDGER_PATH


def _round_price_sig(value: float) -> float:
    """按价格量级自适应保留精度：>=1 保留 4 位（兼容半价差），<1 保留 8 位有效数字。"""
    raw = float(value)
    if not math.isfinite(raw) or raw <= 0.0:
        return 0.0
    if raw >= 1.0:
        return round(raw, 4)
    return float(f"{raw:.8g}")


class PaperBroker(LedgerBookkeepingMixin):
    """用实时报价撮合限价单的模拟券商（支持碎股、模拟盘专属顺风融资与断电恢复）。"""

    def __init__(
        self,
        ledger_path: Path | None = None,
        *,
        initial_capital: float = 100.0,
        clock: Callable[[], datetime] | None = None,
        max_gross_leverage: float = 1.0,
        margin_rate_annual: float = 0.065,
        fee_bps: float = 0.0,
        max_order_age_loops: int = 2,
        extended_extra_slip_bps: float = 0.0,
        overnight_extra_slip_bps: float = 0.0,
    ) -> None:
        self.ledger_path = Path(ledger_path or PAPER_LEDGER_PATH)
        self._initial_capital = float(initial_capital)
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        lev = float(max_gross_leverage)
        rate = float(margin_rate_annual)
        fbps = float(fee_bps)
        ext_slip = float(extended_extra_slip_bps)
        ov_slip = float(overnight_extra_slip_bps)
        self._max_gross_leverage = max(1.0, lev) if math.isfinite(lev) else 1.0
        self._margin_rate_annual = max(0.0, rate) if math.isfinite(rate) else 0.065
        self._fee_bps = max(0.0, fbps) if math.isfinite(fbps) else 0.0
        self._extended_extra_slip_bps = max(0.0, ext_slip) if math.isfinite(ext_slip) else 0.0
        self._overnight_extra_slip_bps = max(0.0, ov_slip) if math.isfinite(ov_slip) else 0.0
        self._max_order_age_loops = max(1, int(max_order_age_loops))
        self._lock = threading.RLock()
        self._last_quotes: dict[str, Quote] = {}
        self._ledger = self._load_or_init()

    def _default_ledger(self) -> dict:
        return {
            "initial_capital": self._initial_capital,
            "cash": self._initial_capital,
            "positions": {},
            "open_orders": [],
            "fills": [],
            "daily_equity": {},
            "orders_by_day": {},
            "stopped_out_by_day": {},
            "margin_interest_paid": 0.0,
            "fees_paid": 0.0,
            "updated_at": self._clock().isoformat(),
        }

    def _load_or_init(self) -> dict:
        if not self.ledger_path.exists():
            data = self._default_ledger()
            self._save(data)
            return data
        try:
            raw = json.loads(self.ledger_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as error:
            raise BrokerError("other", f"模拟账本损坏，拒绝覆盖：{error}") from None
        if not isinstance(raw, dict) or "cash" not in raw or "positions" not in raw:
            raise BrokerError("other", "模拟账本缺少必要字段")
        return raw

    def _save(self, data: dict | None = None) -> None:
        with self._lock:
            payload = data if data is not None else self._ledger
            payload["updated_at"] = self._clock().isoformat()
            try:
                with FileLock(self.ledger_path.with_suffix(".lock")):
                    atomic_write_json(self.ledger_path, payload)
            except OSError as error:
                raise BrokerError("other", f"无法写入模拟账本：{error}") from None

    def set_max_gross_leverage(self, mult: float) -> None:
        with self._lock:
            val = float(mult)
            self._max_gross_leverage = max(1.0, val) if math.isfinite(val) else 1.0

    def max_gross_leverage(self) -> float:
        with self._lock:
            return float(self._max_gross_leverage)

    def margin_interest_paid(self) -> float:
        with self._lock:
            return round(float(self._ledger.get("margin_interest_paid", 0.0)), 4)

    def fees_paid(self) -> float:
        with self._lock:
            return round(float(self._ledger.get("fees_paid", 0.0) or 0.0), 4)

    def cash(self) -> float:
        with self._lock:
            return round(float(self._ledger["cash"]), 4)

    def available_cash(self) -> float:
        with self._lock:
            fee_mult = 1.0 + self._fee_bps / 10_000.0
            reserved = sum(
                float(o["quantity"]) * float(o["limit_price"]) * fee_mult
                for o in self._ledger.get("open_orders", [])
                if o.get("side") == "BUY"
            )
            return round(max(0.0, self.cash() - reserved), 4)

    def available_buying_power(self, quotes: dict[str, Quote] | None = None) -> float:
        with self._lock:
            if self._max_gross_leverage <= 1.0 + 1e-9:
                return self.available_cash()
            q_use = quotes if quotes is not None else self._last_quotes
            eq = self.mark_equity(q_use)
            pos_val = eq - self.cash()
            fee_mult = 1.0 + self._fee_bps / 10_000.0
            reserved_buy = sum(
                float(o["quantity"]) * float(o["limit_price"]) * fee_mult
                for o in self._ledger.get("open_orders", [])
                if o.get("side") == "BUY"
            )
            return round(max(0.0, eq * self._max_gross_leverage - pos_val - reserved_buy), 4)

    def positions(self) -> dict[str, Position]:
        with self._lock:
            out: dict[str, Position] = {}
            for sym, row in (self._ledger.get("positions") or {}).items():
                qty = float(row.get("quantity", 0.0))
                avg = float(row.get("avg_price", 0.0))
                if qty > 1e-6:
                    out[sym] = Position(symbol=sym, quantity=qty, avg_price=avg, market_value=round(qty * avg, 4))
            return out

    def open_orders(self) -> list[OpenOrder]:
        with self._lock:
            out: list[OpenOrder] = []
            for row in self._ledger.get("open_orders", []):
                created = datetime.fromisoformat(row["created_at"])
                out.append(
                    OpenOrder(
                        order_id=str(row["order_id"]),
                        symbol=str(row["symbol"]),
                        side=str(row["side"]),
                        quantity=float(row["quantity"]),
                        filled_quantity=0.0,
                        limit_price=float(row["limit_price"]),
                        status="WORKING",
                        created_at=created,
                    )
                )
            return out

    def fills(self) -> list[dict]:
        with self._lock:
            return list(self._ledger.get("fills", []))

    def daily_equity(self) -> dict[str, dict]:
        with self._lock:
            return dict(self._ledger.get("daily_equity", {}))

    def submit_limit(self, symbol: str, side: str, qty: float, limit_price: float) -> str:
        norm_sym = symbol.strip().upper()
        norm_side = side.strip().upper()
        if (
            isinstance(qty, bool)
            or isinstance(limit_price, bool)
            or not isinstance(qty, (int, float))
            or not isinstance(limit_price, (int, float))
            or not math.isfinite(float(qty))
            or not math.isfinite(float(limit_price))
        ):
            raise BrokerError("rejected", "委托数量与价格必须为有限正数")
        clean_qty = round(float(qty), 6)
        clean_price = _round_price_sig(float(limit_price))
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"不支持的方向：{side}")
        if clean_qty <= 0 or clean_price <= 0:
            raise BrokerError("rejected", "委托数量与价格必须大于 0")
        with self._lock:
            fee_mult = 1.0 + self._fee_bps / 10_000.0
            if norm_side == "BUY":
                if self._max_gross_leverage > 1.0 + 1e-9:
                    if clean_qty * clean_price * fee_mult > self.available_buying_power() + 1e-6:
                        raise BrokerError("rejected", "模拟账户可用购买力不足")
                else:
                    if clean_qty * clean_price * fee_mult > self.available_cash() + 1e-6:
                        raise BrokerError("rejected", "模拟账户可用现金不足")
            else:
                held = self.positions().get(norm_sym)
                reserved_sell = sum(
                    float(o["quantity"])
                    for o in self._ledger.get("open_orders", [])
                    if o.get("side") == "SELL" and o.get("symbol") == norm_sym
                )
                avail_qty = (held.quantity - reserved_sell) if held is not None else 0.0
                if avail_qty + 1e-6 < clean_qty:
                    raise BrokerError("rejected", f"模拟账户 {norm_sym} 可卖持仓不足")
                if clean_qty > avail_qty:
                    clean_qty = round(avail_qty, 6)

            now = self._clock()
            day_key = now.astimezone(ET).date().isoformat()
            oid = f"PAPER-{uuid.uuid4().hex[:10].upper()}"
            self._ledger.setdefault("open_orders", []).append(
                {
                    "order_id": oid,
                    "symbol": norm_sym,
                    "side": norm_side,
                    "quantity": clean_qty,
                    "limit_price": clean_price,
                    "created_at": now.isoformat(),
                    "age_loops": 0,
                }
            )
            if norm_side == "BUY":
                orders_map = self._ledger.setdefault("orders_by_day", {})
                orders_map[day_key] = int(orders_map.get(day_key, 0)) + 1
            self._save()
            return oid

    def cancel(self, order_id: str) -> None:
        with self._lock:
            current = self._ledger.get("open_orders", [])
            remaining = [row for row in current if row.get("order_id") != order_id]
            if len(remaining) != len(current):
                self._ledger["open_orders"] = remaining
                self._save()

    def sync(self, quotes: dict[str, Quote] | None = None) -> None:
        with self._lock:
            quotes = quotes or {}
            self._last_quotes = dict(quotes)
            now = self._clock()
            day_key = now.astimezone(ET).date().isoformat()
            if (
                self._ledger.get("last_margin_interest_date") != day_key
                and float(self._ledger.get("cash", 0.0)) < -1e-6
            ):
                interest = round(abs(float(self._ledger["cash"])) * (self._margin_rate_annual / 252.0), 4)
                if interest > 0.0:
                    self._ledger["cash"] = round(float(self._ledger["cash"]) - interest, 6)
                    self._ledger["margin_interest_paid"] = round(
                        float(self._ledger.get("margin_interest_paid", 0.0)) + interest, 4
                    )
                self._ledger["last_margin_interest_date"] = day_key

            remaining: list[dict] = []
            positions = self._ledger.setdefault("positions", {})
            fills = self._ledger.setdefault("fills", [])

            from quant_system.calendar import is_crypto_symbol, us_session_phase

            for order in list(self._ledger.get("open_orders", [])):
                sym = str(order["symbol"])
                side = str(order["side"])
                qty = float(order["quantity"])
                limit = float(order["limit_price"])
                quote = quotes.get(sym)
                fill_price: float | None = None
                phase = "crypto_24_7" if is_crypto_symbol(sym) else us_session_phase(now)
                extra_slip_bps = 0.0
                if phase == "overnight":
                    extra_slip_bps = self._overnight_extra_slip_bps
                elif phase in {"pre_market", "after_hours"}:
                    extra_slip_bps = self._extended_extra_slip_bps

                if quote is not None:
                    if side == "BUY" and quote.ask > 0 and quote.ask <= limit + 1e-9:
                        raw_fill = quote.ask * (1.0 + extra_slip_bps / 10_000.0) if extra_slip_bps > 0.0 else quote.ask
                        fill_price = _round_price_sig(min(raw_fill, limit)) or None
                    elif side == "SELL" and quote.bid > 0 and quote.bid >= limit - 1e-9:
                        raw_fill = quote.bid * (1.0 - extra_slip_bps / 10_000.0) if extra_slip_bps > 0.0 else quote.bid
                        fill_price = _round_price_sig(max(raw_fill, limit)) or None

                if fill_price is not None:
                    if side == "BUY":
                        cost = round(qty * fill_price, 6)
                        fee = round(cost * (self._fee_bps / 10_000.0), 6) if self._fee_bps > 0.0 else 0.0
                        total_outflow = round(cost + fee, 6)
                        allow_buy = False
                        if self._max_gross_leverage <= 1.0 + 1e-9:
                            if float(self._ledger["cash"]) + 1e-6 >= total_outflow:
                                self._ledger["cash"] = round(max(0.0, float(self._ledger["cash"]) - total_outflow), 6)
                                allow_buy = True
                        else:
                            eq_now = self.mark_equity(quotes)
                            pos_val_now = eq_now - float(self._ledger["cash"])
                            if eq_now > 0.0 and pos_val_now + total_outflow <= eq_now * self._max_gross_leverage + 1.0:
                                self._ledger["cash"] = round(float(self._ledger["cash"]) - total_outflow, 6)
                                allow_buy = True
                        if allow_buy:
                            if fee > 0.0:
                                self._ledger["fees_paid"] = round(
                                    float(self._ledger.get("fees_paid", 0.0) or 0.0) + fee, 6
                                )
                            prev = positions.get(sym, {"quantity": 0.0, "avg_price": 0.0})
                            old_qty = float(prev["quantity"])
                            old_avg = float(prev["avg_price"])
                            new_qty = round(old_qty + qty, 6)
                            new_avg = ((old_qty * old_avg) + (qty * fill_price)) / new_qty if new_qty > 0 else fill_price
                            positions[sym] = {
                                "quantity": new_qty,
                                "avg_price": _round_price_sig(new_avg),
                                "entry_time": prev.get("entry_time") or now.isoformat(),
                            }
                            fill_row = {
                                "order_id": order["order_id"],
                                "symbol": sym,
                                "side": side,
                                "quantity": qty,
                                "price": fill_price,
                                "notional": round(cost, 4),
                                "timestamp": now.isoformat(),
                                "session_phase": phase,
                            }
                            if fee > 0.0:
                                fill_row["fee"] = round(fee, 6)
                            fills.append(fill_row)
                            continue
                    else:
                        prev = positions.get(sym)
                        if prev and float(prev.get("quantity", 0.0)) + 1e-6 >= qty:
                            sell_qty = min(qty, float(prev["quantity"]))
                            proceeds = round(sell_qty * fill_price, 6)
                            fee = round(proceeds * (self._fee_bps / 10_000.0), 6) if self._fee_bps > 0.0 else 0.0
                            self._ledger["cash"] = round(float(self._ledger["cash"]) + proceeds - fee, 6)
                            if fee > 0.0:
                                self._ledger["fees_paid"] = round(
                                    float(self._ledger.get("fees_paid", 0.0) or 0.0) + fee, 6
                                )
                            left = round(float(prev["quantity"]) - sell_qty, 6)
                            if left <= 1e-6:
                                positions.pop(sym, None)
                            else:
                                prev["quantity"] = left
                            fill_row = {
                                "order_id": order["order_id"],
                                "symbol": sym,
                                "side": side,
                                "quantity": sell_qty,
                                "price": fill_price,
                                "notional": round(proceeds, 4),
                                "timestamp": now.isoformat(),
                                "session_phase": phase,
                            }
                            if fee > 0.0:
                                fill_row["fee"] = round(fee, 6)
                            fills.append(fill_row)
                            continue

                age = int(order.get("age_loops", 0)) + 1
                if age < self._max_order_age_loops:
                    order["age_loops"] = age
                    remaining.append(order)

            self._ledger["open_orders"] = remaining
            self._update_daily_equity(quotes, now)
            self._save()

    def _update_daily_equity(self, quotes: dict[str, Quote], now: datetime) -> None:
        with self._lock:
            day_key = now.astimezone(ET).date().isoformat()
            pos_val = 0.0
            for sym, row in (self._ledger.get("positions") or {}).items():
                qty = float(row.get("quantity", 0.0))
                if qty <= 1e-6:
                    continue
                q = quotes.get(sym)
                mark = q.mid if (q and q.mid > 0) else float(row.get("avg_price", 0.0))
                pos_val += qty * mark
            equity = round(float(self._ledger["cash"]) + pos_val, 4)
            self._record_daily_equity(equity, day_key)

    def entry_price(self, symbol: str) -> float | None:
        with self._lock:
            row = (self._ledger.get("positions") or {}).get(symbol.upper())
            if not row:
                return None
            return float(row.get("avg_price", 0.0)) or None

    def mark_equity(self, quotes: dict[str, Quote]) -> float:
        with self._lock:
            pos_val = 0.0
            for sym, pos in self.positions().items():
                q = quotes.get(sym)
                mark = q.mid if (q and q.mid > 0) else pos.avg_price
                pos_val += pos.quantity * mark
            return round(self.cash() + pos_val, 4)
