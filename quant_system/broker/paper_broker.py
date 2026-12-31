"""本地实时模拟盘撮合器与原子 JSON 账本。"""

from __future__ import annotations

import json
import math
import threading
import uuid
from datetime import datetime, timezone
from decimal import Decimal, ROUND_FLOOR
from pathlib import Path
from typing import Callable

from quant_system.broker.base import (
    BrokerError,
    LedgerBookkeepingMixin,
    OpenOrder,
    Position,
    Quote,
)
from quant_system.calendar import ET, effective_us_trading_date
from quant_system.io_utils import FileLock, atomic_write_json, ensure_utc
from quant_system.paths import PAPER_LEDGER_PATH
from quant_system.runtime_config import RuntimeConfigConflict


def visible_quotes(quotes: dict[str, Quote], now: datetime) -> dict[str, Quote]:
    """撮合、估值、撤单和风控只能消费当前时点同标的的报价。"""
    cutoff = ensure_utc(now)
    return {sym: q for sym, q in quotes.items() if q is not None and q.symbol == sym
            and isinstance(q.timestamp, datetime) and ensure_utc(q.timestamp) <= cutoff}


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
        paper_scope: dict[str, str] | None = None,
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
        self._scope = dict(paper_scope or {})
        self._loaded_scope = None
        self._loaded_revision = 0
        self._ledger = self._load_or_init()
        self._monthly = self._scope.get("strategy_mode") in ("pure_math_cta", "allweather_hrp_dual_mom")
        # 只标识本地账本。旧账混用后仍不得补发策略验收凭证。
        if self._monthly:
            self.rebalance_id = self._ledger.setdefault("rebalance_id", uuid.uuid4().hex)

    def paper_scope(self) -> dict[str, str]:
        scope = self._ledger.get("paper_scope") or {}
        if self._scope and all(scope.get(k) == v for k, v in self._scope.items()):
            return dict(scope)
        return {}

    def invalidate_paper_scope(self) -> None:
        """混入离线撮合后，仅保留模拟功能，禁止继续提供验收证据。"""
        with self._lock:
            if self.paper_scope():
                self._ledger["paper_scope"] = {}
                self._save()

    def _default_ledger(self) -> dict:
        return {
            "paper_scope": {**self._scope, "paper_id": uuid.uuid4().hex} if self._scope else {},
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
        # 旧账本不追认。沿用不同来源的账本仍可模拟，但写入后不能为原策略背书。
        scope = raw.get("paper_scope")
        self._loaded_scope = scope or {}
        self._loaded_revision = raw.get("revision", 0)
        if scope and (not self._scope or not isinstance(scope, dict)
                      or any(scope.get(k) != v for k, v in self._scope.items())):
            raw["paper_scope"] = {}
        return raw

    def _save(self, data: dict | None = None, *, commit_guard: Callable[[], None] | None = None) -> None:
        with self._lock:
            payload = data if data is not None else self._ledger
            payload["updated_at"] = self._clock().isoformat()
            try:
                with FileLock(self.ledger_path.with_suffix(".lock")):
                    if self.ledger_path.exists():
                        current = json.loads(self.ledger_path.read_text(encoding="utf-8"))
                        if ((current.get("paper_scope") or {}) != self._loaded_scope
                                or current.get("revision", 0) != self._loaded_revision):
                            raise BrokerError("other", "模拟账本已改变，请重新加载")
                    elif self._loaded_scope is not None:
                        raise BrokerError("other", "模拟账本已重置，请重新加载")
                    payload["revision"] = self._loaded_revision + 1
                    atomic_write_json(self.ledger_path, payload, before_replace=commit_guard)
                    self._loaded_scope = payload.get("paper_scope") or {}
                    self._loaded_revision = payload["revision"]
            except RuntimeConfigConflict:
                raise
            except (OSError, ValueError, AttributeError) as error:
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

    def _buy_amounts(self, qty: float, price: float) -> tuple[float, float, float]:
        """预留与实际扣款按同一顺序舍入，避免把显示金额当成可用余额。"""
        cost = round(qty * price, 6)
        fee = round(cost * (self._fee_bps / 10_000.0), 6) if self._fee_bps > 0.0 else 0.0
        return cost, fee, round(cost + fee, 6)

    def available_cash(self) -> float:
        with self._lock:
            reserved = math.fsum(
                self._buy_amounts(float(o["quantity"]), float(o["limit_price"]))[2]
                for o in self._ledger.get("open_orders", [])
                if o.get("side") == "BUY"
            )
            return round(max(0.0, float(self._ledger["cash"]) - reserved), 6)

    def available_buying_power(self, quotes: dict[str, Quote] | None = None) -> float:
        with self._lock:
            if self._max_gross_leverage <= 1.0 + 1e-9:
                return self.available_cash()
            q_use = visible_quotes(quotes if quotes is not None else self._last_quotes, self._clock())
            return float(self._margin_room(q_use, reserve=True).quantize(Decimal("0.000001"), rounding=ROUND_FLOOR))

    def _margin_debit(self, qty: float, price: float, quote: Quote | None) -> Decimal:
        # 买入后净值扣除手续费和成交价差。不预支尚未兑现的价差收益。
        cost, _, outflow = self._buy_amounts(qty, price)
        mark = Decimal(str(cost))
        if quote is not None and math.isfinite(quote.mid) and quote.mid > 0:
            mark = min(mark, Decimal(str(qty)) * Decimal(str(quote.mid)))
        return mark + (Decimal(str(outflow)) - mark) * Decimal(str(self._max_gross_leverage))

    def _margin_room(self, quotes: dict[str, Quote], *, reserve: bool) -> Decimal:
        """按账本现金和当时可见的持仓市值计算。撮合按队列逐笔复算，不重复扣挂单。"""
        gross = Decimal(0)
        for sym, position in self.positions().items():
            q = quotes.get(sym)
            if q is None or not math.isfinite(q.mid) or q.mid <= 0:
                return Decimal(0)
            gross += Decimal(str(position.quantity)) * Decimal(str(q.mid))
        equity = Decimal(str(self._ledger["cash"])) + gross
        room = equity * Decimal(str(self._max_gross_leverage)) - gross
        if reserve:
            for order in self._ledger.get("open_orders", []):
                if order["side"] == "BUY":
                    q = quotes.get(order["symbol"])
                    room -= self._margin_debit(order["quantity"], order["limit_price"], q)
        return max(Decimal(0), room)

    def fit_margin_buy(self, symbol: str, quantity: float, limit: float, decimals: int) -> float:
        """自动策略只向下调整已获批的融资买量，显式下单仍须按原量校验。"""
        with self._lock:
            quotes = visible_quotes(self._last_quotes, self._clock())
            room = self._margin_room(quotes, reserve=True)
            quote = quotes.get(symbol)
            limit = _round_price_sig(limit)
            scale = 10 ** min(decimals, 6)
            low, high = 0, int(Decimal(str(quantity)) * scale)
            if self._margin_debit(high / scale, limit, quote) <= room:
                return high / scale
            while low < high:
                middle = (low + high + 1) // 2
                if self._margin_debit(middle / scale, limit, quote) <= room:
                    low = middle
                else:
                    high = middle - 1
            return low / scale

    def positions(self) -> dict[str, Position]:
        with self._lock:
            out: dict[str, Position] = {}
            for sym, row in (self._ledger.get("positions") or {}).items():
                qty = float(row.get("quantity", 0.0))
                avg = float(row.get("avg_price", 0.0))
                if qty > 0:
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

    def closing_values(self, now: datetime) -> tuple[str, dict[str, float]] | None:
        """休市重启只恢复同一账本可核对的上次估值，不向撮合或风控提供价格。"""
        with self._lock:
            try:
                saved = datetime.fromisoformat(self._ledger["updated_at"])
                if saved.tzinfo is None or saved > now:
                    return None
                day = saved.astimezone(ET).date().isoformat()
                total = float(self._ledger["daily_equity"][day]["last_equity"])
                held = self.positions()
                marks = self._ledger.get("last_marks")
                if marks is None and len(held) == 1:
                    # 旧账本只有总额。仅有一个持仓时才可从总额和现金还原其市值。
                    values = {next(iter(held)): total - self.cash()}
                else:
                    values = {s: p.quantity * float(marks[s]) for s, p in held.items()}
                if (not math.isfinite(total) or abs(sum(values.values()) + self.cash() - total) > .00011
                        or any(not math.isfinite(v) or v <= 0 for v in values.values())):
                    return None
                return day, values
            except (KeyError, TypeError, ValueError, OverflowError):
                return None

    def submit_limit(
        self, symbol: str, side: str, qty: float, limit_price: float,
        *, commit_guard: Callable[[], None] | None = None,
    ) -> str:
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
            if norm_side == "BUY":
                if self._max_gross_leverage > 1.0 + 1e-9:
                    quotes = visible_quotes(self._last_quotes, self._clock())
                    debit = self._margin_debit(clean_qty, clean_price, quotes.get(norm_sym))
                    if debit > self._margin_room(quotes, reserve=True):
                        raise BrokerError("rejected", "模拟账户可用购买力不足")
                elif self._buy_amounts(clean_qty, clean_price)[2] > self.available_cash():
                    raise BrokerError("rejected", "模拟账户可用现金不足")
            else:
                held = self.positions().get(norm_sym)
                reserved_sell = sum(
                    float(o["quantity"])
                    for o in self._ledger.get("open_orders", [])
                    if o.get("side") == "SELL" and o.get("symbol") == norm_sym
                )
                avail_qty = (held.quantity - reserved_sell) if held is not None else 0.0
                if clean_qty > round(avail_qty, 6):
                    raise BrokerError("rejected", f"模拟账户 {norm_sym} 可卖持仓不足")

            now = self._clock()
            day_key = now.astimezone(ET).date().isoformat()
            oid = f"PAPER-{uuid.uuid4().hex[:10].upper()}"
            # 仅暂存本笔委托会改动的集合。拒写时后续撮合必须看不到它。
            original = self._ledger
            pending = dict(original, open_orders=list(original.get("open_orders", ())))
            pending["open_orders"].append(
                {
                    "order_id": oid,
                    "symbol": norm_sym,
                    "side": norm_side,
                    "quantity": clean_qty,
                    "limit_price": clean_price,
                    "created_at": now.isoformat(),
                    "age_loops": 0,
                    "order_scope": self._scope,
                }
            )
            if norm_side == "BUY":
                orders_map = pending["orders_by_day"] = dict(original.get("orders_by_day", {}))
                orders_map[day_key] = int(orders_map.get(day_key, 0)) + 1
            self._ledger = pending
            try:
                self._save(commit_guard=commit_guard)
            except Exception:
                self._ledger = original
                raise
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
            now = self._clock()
            quotes = visible_quotes(quotes or {}, now)
            if self._monthly:
                quotes = {s: q for s, q in quotes.items() if 0 < q.bid <= q.ask and math.isfinite(q.ask)}
            self._last_quotes = quotes
            if any(ensure_utc(datetime.fromisoformat(o["created_at"])) > ensure_utc(now)
                   for o in self._ledger.get("open_orders", [])):
                return
            day_key = now.astimezone(ET).date().isoformat()
            prior_cash = self._ledger["cash"]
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
            prior_fills = len(fills)

            from quant_system.calendar import is_crypto_symbol, us_session_phase

            for order in list(self._ledger.get("open_orders", [])):
                sym = str(order["symbol"])
                side = str(order["side"])
                qty = float(order["quantity"])
                limit = float(order["limit_price"])
                quote = quotes.get(sym)
                # 策略或渠道已切换，不能用新行情把旧委托撮合到当前模拟账户。
                source = order.get("order_scope")
                if (self._monthly or source is not None) and source != self._scope:
                    continue
                if self._monthly:
                    placed = ensure_utc(datetime.fromisoformat(order["created_at"]))
                    if effective_us_trading_date(placed) != effective_us_trading_date(now):
                        continue
                    if quote and ensure_utc(quote.timestamp) <= placed:
                        quote = None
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
                        cost, fee, total_outflow = self._buy_amounts(qty, fill_price)
                        allow_buy = False
                        if self._max_gross_leverage <= 1.0 + 1e-9:
                            if float(self._ledger["cash"]) >= total_outflow:
                                self._ledger["cash"] = round(float(self._ledger["cash"]) - total_outflow, 6)
                                allow_buy = True
                        else:
                            debit = self._margin_debit(qty, fill_price, quote)
                            if cost > 0 and debit <= self._margin_room(quotes, reserve=False):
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
                        if prev and 0 < qty <= float(prev.get("quantity", 0.0)):
                            sell_qty = qty
                            proceeds = round(sell_qty * fill_price, 6)
                            fee = round(proceeds * (self._fee_bps / 10_000.0), 6) if self._fee_bps > 0.0 else 0.0
                            self._ledger["cash"] = round(float(self._ledger["cash"]) + proceeds - fee, 6)
                            if fee > 0.0:
                                self._ledger["fees_paid"] = round(
                                    float(self._ledger.get("fees_paid", 0.0) or 0.0) + fee, 6
                                )
                            left = round(float(prev["quantity"]) - sell_qty, 6)
                            if left == 0:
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
            if len(fills) != prior_fills or self._ledger["cash"] != prior_cash:
                # 交易后如果缺少任一价格，旧组合的总额不能分给新仓位。
                self._ledger["last_marks"] = {}
            self._update_daily_equity(quotes, now)
            self._save()

    def _update_daily_equity(self, quotes: dict[str, Quote], now: datetime) -> None:
        with self._lock:
            day_key = now.astimezone(ET).date().isoformat()
            pos_val = 0.0
            marks = {}
            for sym, row in (self._ledger.get("positions") or {}).items():
                qty = float(row.get("quantity", 0.0))
                if qty <= 0:
                    continue
                q = quotes.get(sym)
                if not q or not math.isfinite(q.mid) or q.mid <= 0:
                    # 缺价时不能把成本写成市价，覆盖上一次实际估值。
                    return
                marks[sym] = q.mid
                pos_val += qty * q.mid
            equity = round(float(self._ledger["cash"]) + pos_val, 4)
            self._ledger["last_marks"] = marks
            self._record_daily_equity(equity, day_key)

    def entry_price(self, symbol: str) -> float | None:
        with self._lock:
            row = (self._ledger.get("positions") or {}).get(symbol.upper())
            if not row:
                return None
            return float(row.get("avg_price", 0.0)) or None

    def mark_equity(self, quotes: dict[str, Quote]) -> float:
        with self._lock:
            quotes = visible_quotes(quotes, self._clock())
            pos_val = 0.0
            for sym, pos in self.positions().items():
                q = quotes.get(sym)
                mark = q.mid if (q and q.mid > 0) else pos.avg_price
                pos_val += pos.quantity * mark
            return round(self.cash() + pos_val, 4)
