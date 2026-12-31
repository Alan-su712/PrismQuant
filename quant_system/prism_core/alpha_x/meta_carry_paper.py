"""四小时模拟挂单只认下单后出现的新成交。没有成交深度，保留模拟标记。"""
from __future__ import annotations

import math
import uuid
from datetime import datetime
from typing import Any

from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal


def apply_settlements(source, panel: dict, intervals: dict, now: datetime) -> bool:
    """历史资金费未核齐时不求权，不影响本轮已经检查过的保护性退出。"""
    for symbol, bars in panel.items():
        closes = [(bar["t"] + 14_400) * 1000 for bar in bars]
        rates = source(symbol, closes, int(now.timestamp() * 1000), intervals.get(symbol))
        if (not isinstance(rates, (list, tuple)) or not rates or len(rates) != len(bars)
                or not all(type(r) in (int, float) and math.isfinite(r) for r in rates)):
            return False
        for bar, rate in zip(bars, rates):
            bar["funding_rate"] = rate
    return bool(panel)


def exit_crossed(pos: dict, price: float) -> bool:
    """只筛出需立即复核的保护价。退出原因、成交价和费用仍由状态机决定。"""
    stop, liquidation, target = (float(pos[k]) for k in (
        "server_stop_price", "liquidation_price", "take_profit_price",
    ))
    if pos["side"] == "LONG":
        return price <= max(stop, liquidation) or price >= target
    return price >= min(stop, liquidation) or price <= target


def tradable(row: dict) -> bool:
    return row.get("tradable", True) is True and not row.get("halted") and not row.get("suspended")


def price_floor(state: dict, now: datetime) -> dict[str, float]:
    midnight = int(now.timestamp()) // 86400 * 86_400_000
    return {sym: max(midnight, pos.get("last_priced_ms", 0), datetime.fromisoformat(pos["opened_utc"]).timestamp() * 1000)
            for sym, pos in state["positions"].items()}


def mark_current(tick: dict, since: float, now_ms: float, age_ms: int = 15_000) -> bool:
    mark_ms = tick.get("mark_update_ms", tick.get("last_update_ms"))
    return type(mark_ms) in (int, float) and mark_ms >= since and 0 <= now_ms - mark_ms <= age_ms


def recent_trade(tick: dict, now: datetime) -> tuple[float, int, int] | None:
    """标记价、先前成交、未来记录都不能代替当前成交证据。"""
    stamp = tick.get("observed_at_ms")
    index = tick.get("last_trade_id")
    price = tick.get("last_price")
    if (type(stamp) is int and 0 <= now.timestamp() * 1000 - stamp < 60_000
            and type(index) is int and index >= 0
            and type(price) in (float, int) and price > 0 and math.isfinite(price)):
        return price, index, stamp
    return None


def post(signal: AlphaXSignal, tick: dict, now: datetime, weight: float, budget: float) -> dict | None:
    trade = recent_trade(tick, now)
    if not trade or budget <= 0:
        return None
    price, index, _ = trade
    direction = 1 if signal.action == "LONG" else -1
    if direction * (price - signal.maker_limit_price) <= 0:
        return None
    return dict(signal=signal.to_dict(), seen_ms=int(now.timestamp() * 1000), trade_id=index,
                weight=weight, budget=budget)


def order_scope(state: dict, venue: str) -> dict:
    # 旧账仍可模拟新挂单，独立编号只绑定挂单，不能补发历史绩效凭证。
    if state.get("paper_scope"):
        return state["paper_scope"]
    if not state.get("meta_carry_order_id"):
        state["meta_carry_order_id"] = uuid.uuid4().hex
    return dict(venue=venue, order_id=state["meta_carry_order_id"])


def stop_wait_over(state: dict, symbol: str, decided: datetime | None,
                   legacy_wait: float = 0, ticket: dict | None = None) -> bool:
    deadlines = state.get("symbol_stop_cooldowns", {})
    if decided is None or not isinstance(deadlines, dict):
        return False
    stamp = decided.timestamp()
    end = deadlines.get(symbol, 0)
    if type(end) not in (int, float) or not 0 <= end <= stamp:
        return False
    if isinstance(ticket, dict) and "stop_until" in ticket:
        saved = ticket["stop_until"]
        return type(saved) in (int, float) and 0 <= saved <= stamp
    if symbol in deadlines or not legacy_wait:
        return True
    # 旧版会在其他币成交时清掉到期记录。不能拿最新报价时间当作旧单的申报时间。
    for row in reversed(state.get("closed_trades", [])):
        if (row.get("symbol") != symbol or row.get("regime") != "META_CARRY_4H"
                or row.get("reason") not in {"SERVER_STOP_MARKET", "ISOLATED_LIQUIDATION"}):
            continue
        try:
            closed = datetime.fromisoformat(row["closed_utc"])
        except (KeyError, TypeError, ValueError):
            return False
        if not closed.tzinfo or (closed <= decided and round(closed.timestamp() + legacy_wait, 6) > stamp):
            return False
    return True


def valid_ticket(ticket: dict, scope: dict, symbol: str, now: datetime) -> bool:
    if not isinstance(ticket, dict) or ticket.get("paper_scope") != scope:
        return False
    try:
        sig = AlphaXSignal(**ticket["signal"])
        minute = ticket["seen_ms"]
        return (sig.symbol == symbol and sig.venue_id == scope["venue"] and sig.regime == "META_CARRY_4H"
                and type(minute) is int and minute // 14_400_000 == int(now.timestamp()) // 14_400
                and minute <= now.timestamp() * 1000 and type(ticket["trade_id"]) is int and ticket["trade_id"] >= 0
                and type(sig.recommended_leverage) is int and sig.recommended_leverage > 0
                and all(type(n) in (int, float) and math.isfinite(n) and n > 0 for n in
                        (ticket["budget"], sig.entry_price, sig.maker_limit_price, sig.stop_price, sig.take_profit_price))
                and type(ticket["weight"]) in (int, float) and math.isfinite(ticket["weight"])
                and (sig.action == "LONG" and ticket["weight"] > 0 or sig.action == "SHORT" and ticket["weight"] < 0))
    except (KeyError, TypeError, OverflowError):
        return False


def crossed(ticket: dict[str, Any], tick: dict, now: datetime) -> bool:
    trade = recent_trade(tick, now)
    if not trade:
        index, stamp = tick.get("last_trade_id"), tick.get("observed_at_ms")
        if type(index) is int and type(stamp) is int and stamp <= now.timestamp() * 1000:
            ticket["trade_id"] = max(ticket["trade_id"], index)
        return False
    price, index, stamp = trade
    signal = ticket["signal"]
    direction = 1 if signal["action"] == "LONG" else -1
    # 未越价、迟到的记录同样消耗序号，避免把重复推送当作下单后的新成交。
    newer = stamp > ticket["seen_ms"] and index > ticket["trade_id"]
    ticket["seen_ms"] = max(ticket["seen_ms"], stamp)
    ticket["trade_id"] = max(ticket["trade_id"], index)
    return newer and direction * (price - signal["maker_limit_price"]) < 0


def scope_error(state: dict, venue: str, now: datetime) -> str | None:
    """旧策略有未平仓位时，不得跨账户接管。未带验证凭据的旧仓不能补授实盘资格。"""
    positions = state.get("positions") or {}
    if not positions:
        return None
    if (state.get("execution_mode") != "paper" or state.get("venue") != venue
            or state.get("strategy_mode") != "meta_carry_4h"):
        return "PAPER_STRATEGY_MISMATCH"
    for pos in positions.values():
        if pos.get("regime") != "META_CARRY_4H" or pos.get("paper_scope") != state.get("paper_scope"):
            return "PAPER_POSITION_MISMATCH"
        try:
            if datetime.fromisoformat(pos["opened_utc"]) > now:
                return "STALE_PAPER_CYCLE"
        except (KeyError, TypeError, ValueError):
            return "PAPER_POSITION_TIME_UNKNOWN"
    return None


def settle(state: dict, row: dict, now: datetime, source, events: list, *, rate=None) -> None:
    """未收齐的每一期独立追补，先退出的仓位也保留当时数量。只在收到后记账。"""
    due = row.get("pending_funding")
    if not due:
        return
    if isinstance(due, dict):
        due = [due]
    closed = "closed_utc" in row
    amount = row.get("funding_recorded_usd" if closed else "funding_net_usd")
    remaining = []
    now_ms = int(now.timestamp() * 1000)
    for item in due:
        ts = item["ts"]
        # 缺口不可用末期费率相乘。模拟适配器的当期费率只属于当期。
        pct, notional = None, item["notional"]
        if source is not None and ts * 1000 <= now_ms and "quantity" in item:
            try:
                settled = source(row["symbol"], ts * 1000, now_ms)
            except Exception:
                settled = None
            if settled:
                pct, price = settled
                notional = item["quantity"] * price
        elif source is None and not closed and ts == row["last_funding_ts"]:
            pct = rate
        if type(pct) not in (float, int) or not math.isfinite(pct) or not math.isfinite(notional) or notional <= 0:
            remaining.append(item)
            continue
        cash = round(notional * (pct / 100.) * (-1 if row["side"] == "LONG" else 1), 4)
        if amount is not None:
            amount = round(amount + cash, 4)
        if cash:
            state["wallet_balance_usd"] = max(0., round(state["wallet_balance_usd"] + cash, 4))
            for key in ("funding_net_usd", "realized_pnl_usd"):
                state[key] = round(state.get(key, 0.) + cash, 4)
            if closed:
                row["pnl_usd"] = round(row["pnl_usd"] + cash, 4)
            events.append(dict(event="FUNDING_SETTLED", symbol=row["symbol"], funding_usd=cash, slots=1,
                               funding_interval_sec=item.get("interval"), settlement_ts=ts))
    if remaining:
        row["pending_funding"] = remaining
    else:
        row.pop("pending_funding", None)
    if closed:
        row["funding_recorded_usd"] = amount
        if not remaining:
            row["funding_received_utc"] = now.isoformat()
            if not row.get("funding_incomplete") and amount is not None:
                row.update(funding_complete=True, funding_net_usd=amount)
            del row["funding_recorded_usd"]
    elif amount is not None:
        row["funding_net_usd"] = amount


def exited_this_bar(trades: list[dict], now: datetime) -> set[str]:
    """刚按保护规则退出的仓位，至少等到下一根已收盘行情再评估开仓。"""
    start = int(now.timestamp()) // 14_400 * 14_400
    blocked = set()
    for row in reversed(trades):
        if row.get("regime") != "META_CARRY_4H" or row.get("reason") == "META_CARRY_DIRECTION_FLIP":
            continue
        try:
            closed = datetime.fromisoformat(row["closed_utc"])
        except (KeyError, TypeError, ValueError):
            continue
        if closed.tzinfo and start <= closed.timestamp() <= now.timestamp():
            blocked.add(row["symbol"])
    return blocked
