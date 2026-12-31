"""嘉信 API 薄封装：限流、统一错误处理、显式订单时间范围。"""

from __future__ import annotations

import json
import math
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR
from typing import Any, Callable, ClassVar

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar

TERMINAL_ORDER_STATUSES = {
    "FILLED",
    "CANCELED",
    "CANCELLED",
    "REJECTED",
    "EXPIRED",
    "REPLACED",
}


def schwab_quote_fields(*nodes: dict) -> tuple[float, float, int]:
    """同一时段的同义字段须一致，秒级时间先换算为毫秒，不能截断未来时点。"""
    for node in nodes:
        if (any(str(node.get(key, "schwab")).strip().lower() != "schwab" for key in ("venue", "broker"))
                or any(str(node.get(key, "equity")).strip().lower() != "equity"
                       for key in ("assetMainType", "assetType", "product_type"))
                or node.get("feed_source", "schwab") not in {"schwab", "schwab_l1_live"}):
            raise ValueError("嘉信股票报价渠道或品种不符")

    def number(primary: str, alias: str) -> Decimal:
        values = set()
        for node in nodes:
            for key in (primary, alias):
                raw = node.get(key)
                if raw is None or raw == "":
                    continue
                if isinstance(raw, bool):
                    raise ValueError("报价字段不能为布尔值")
                value = Decimal(str(raw))
                if not value.is_finite() or value < 0:
                    raise ValueError("报价字段无效")
                if primary == "quoteTime":
                    if value <= 10_000_000_000:
                        value *= 1000
                    if value != value.to_integral_value() or value >= 10**14:
                        raise ValueError("报价时间不是有效的整数毫秒")
                values.add(value)
        if len(values) > 1:
            raise ValueError("报价同义字段互相矛盾")
        return values.pop() if values else Decimal(0)

    return float(number("bidPrice", "bid")), float(number("askPrice", "ask")), int(number("quoteTime", "quoteTimeInLong"))


@dataclass(frozen=True)
class EquityOrder(OpenOrder):
    duration: str
    outside_rth: bool | None


def extended_session(phase: str | None, venue: str) -> bool:
    name = str(phase or "").strip().lower()
    return name in {"pre_market", "after_hours", "overnight", "extended"} or (venue == "schwab" and name == "seamless")


def remaining_matches(row: dict, qty: float, filled: float) -> bool:
    if "remainingQuantity" not in row:
        return True
    raw = row["remainingQuantity"]
    remaining = _to_float(raw, -1.)
    return not isinstance(raw, bool) and 0 <= remaining <= qty and remaining + max(filled, 0.) <= qty + 1e-10


def equity_limit_terms(side: str, qty: float, price: float) -> tuple[float, float]:
    """委托和风控共用同一股数及限价，不得放大股数、抬高买价或压低卖价。"""
    step = Decimal("0.0001")
    try:
        shares = Decimal(str(qty)).quantize(step, rounding=ROUND_FLOOR)
        limit = Decimal(str(price)).quantize(
            step if price < 1 else Decimal("0.01"), rounding=ROUND_FLOOR if side == "BUY" else ROUND_CEILING,
        )
    except InvalidOperation as exc:
        raise BrokerError("rejected", "嘉信委托数量或限价无效") from exc
    return float(shares), float(limit)


def _to_float(value, default: float = 0.0) -> float:
    if isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (TypeError, ValueError):
        return default
    return num if math.isfinite(num) else default


def schwab_trade_time_ms(node: dict, now_ms: int) -> int:
    raw = str(node.get("tradeTime") or node.get("tradeTimeInLong") or "")
    if not re.fullmatch(r"[0-9]{10}([0-9]{3})?", raw):
        return 0
    stamp = int(raw) * (1000 if len(raw) == 10 else 1)
    return stamp if 0 < stamp <= now_ms else 0


def schwab_display_trade(
    symbol: str, observed: dict, other: dict, quote_ms: int, now_ms: int,
) -> tuple[dict, float | None, int]:
    """买卖盘与成交各自更新，只读展示选同标的最新一笔真实成交。"""
    price = _to_float(observed.get("lastPrice"))
    trade_ms = schwab_trade_time_ms(observed, now_ms) if price > 0 else 0
    other_ms = schwab_trade_time_ms(other, now_ms)
    time_floor = (trade_ms or quote_ms) if price > 0 else 0
    if (other_ms > time_floor and not other.get("adapted") and other.get("realtime", True) is True
            and str(other.get("symbol", symbol)).upper() == symbol):
        other_price = _to_float(other.get("lastPrice"))
        if other_price > 0:
            return other, other_price, other_ms
    return observed, price if price > 0 else None, trade_ms


def _to_utc_datetime(raw, fallback: datetime | None = None) -> datetime:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo else raw.replace(tzinfo=timezone.utc)
    if isinstance(raw, (int, float)):
        stamp = float(raw)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        if stamp > 0:
            return datetime.fromtimestamp(stamp, timezone.utc)
    if isinstance(raw, str) and raw.strip():
        text = raw.strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        try:
            parsed = datetime.fromisoformat(text)
            return parsed.astimezone(timezone.utc) if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return fallback if fallback is not None else datetime.now(timezone.utc)


def _report_available(row: dict, now: datetime) -> bool:
    latest = datetime.max.replace(tzinfo=timezone.utc)
    previous = datetime.min.replace(tzinfo=timezone.utc)
    for key in ("enteredTime", "closeTime"):
        raw = row.get(key)
        if raw is None:
            continue
        if (isinstance(raw, bool) or (isinstance(raw, datetime) and raw.utcoffset() is None)
                or (isinstance(raw, str) and not re.search(r"(?:Z|[+-](?:[01]\d|2[0-3]):?[0-5]\d)$", raw))):
            return False
        stamp = _to_utc_datetime(raw, fallback=latest)
        if not previous <= stamp <= now:
            return False
        previous = stamp
    return True


class RateLimiter:
    """线程安全的平滑令牌桶限流（严格遵守嘉信 120 req/min 持续速率，同时允许短突发 0ms 睡眠）。"""

    def __init__(self, max_per_second: float = 2.0, *, burst: int | None = None) -> None:
        self._rate = max(0.1, float(max_per_second))
        self._limit = max(1, int(round(self._rate)))
        self._capacity = float(burst) if burst is not None else max(1.0, min(4.0, self._rate * 2.0))
        self._tokens = self._capacity
        self._last_refill = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = max(0.0, now - self._last_refill)
                self._last_refill = now
                self._tokens = min(self._capacity, self._tokens + elapsed * self._rate)
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait = max(0.01, (1.0 - self._tokens) / self._rate)
            time.sleep(wait)


class SchwabClient:
    """对 schwab-py 的受控只读/交易适配层。"""

    venue_id = "schwab"

    def __init__(
        self,
        client_factory: Callable[[], object] | None = None,
        *,
        rate_limiter: RateLimiter | None = None,
        clock: Callable[[], datetime] | None = None,
        sleep_fn: Callable[[float], None] | None = None,
    ) -> None:
        self._sleep = sleep_fn or time.sleep
        self._client_factory = client_factory
        self._account_numbers: dict[str, str] = {}
        self._limiter = rate_limiter or RateLimiter(max_per_second=2.0)
        self._clock = clock or (lambda: datetime.now(timezone.utc))

    def _client(self):
        if self._client_factory is not None:
            return self._client_factory()
        from quant_system.broker import schwab_oauth

        try:
            return schwab_oauth.client()
        except Exception as error:
            raise BrokerError("auth", f"嘉信客户端未就绪：{error}") from None

    def _reset_client(self) -> None:
        """网络/连接池异常后主动重建底层 httpx 会话（避免代理或网卡切换后永久 ConnectError）。"""
        if self._client_factory is not None:
            return
        from quant_system.broker import schwab_oauth

        schwab_oauth.reset_client()

    def _call(self, action: str, fn, *args, idempotent: bool = False, **kwargs):
        """只有只读（idempotent）调用才会在网络类错误时重试；下单/撤单绝不重试。"""
        attempts = 3 if idempotent else 1
        delays = (0.5, 1.5)
        for attempt in range(attempts):
            try:
                return self._call_once(action, fn, *args, **kwargs)
            except BrokerError as error:
                if error.category in {"network", "auth"}:
                    self._reset_client()
                if error.category != "network" or attempt >= attempts - 1:
                    raise
                self._sleep(delays[attempt])
        raise BrokerError("network", f"嘉信{action}重试耗尽")  # pragma: no cover

    def _call_client(self, action: str, method_name: str, *args, idempotent: bool = False, **kwargs):
        """每次尝试重新获取客户端引用，确保 _reset_client() 重建后的新会话在重试时立刻生效。"""
        attempts = 3 if idempotent else 1
        delays = (0.5, 1.5)
        for attempt in range(attempts):
            client = self._client()
            fn = getattr(client, method_name)
            try:
                return self._call_once(action, fn, *args, **kwargs)
            except BrokerError as error:
                if error.category in {"network", "auth"}:
                    self._reset_client()
                if error.category != "network" or attempt >= attempts - 1:
                    raise
                self._sleep(delays[attempt])
        raise BrokerError("network", f"嘉信{action}重试耗尽")  # pragma: no cover

    def _call_once(self, action: str, fn, *args, **kwargs):
        self._limiter.acquire()
        try:
            response = fn(*args, **kwargs)
        except BrokerError:
            raise
        except Exception as error:
            msg = str(error)
            if "invalid_grant" in msg or "token" in msg.lower() and "expire" in msg.lower():
                raise BrokerError("auth", "嘉信刷新令牌已失效，请重新授权") from None
            raise BrokerError("network", f"嘉信{action}网络异常：{type(error).__name__}") from None
        return self._unwrap(response, action)

    def _unwrap(self, response, action: str):
        code = int(getattr(response, "status_code", 200))
        if code == 401:
            raise BrokerError("auth", f"嘉信{action}未授权 (401)，需要重新授权")
        if code == 403:
            raise BrokerError("auth", f"嘉信{action}权限不足 (403)")
        if code == 429:
            raise BrokerError("rate_limit", f"嘉信{action}触发限流 (429)")
        if code == 408 or code >= 500:
            raise BrokerError("network", f"嘉信服务端异常 (HTTP {code})")
        if code >= 400:
            raise BrokerError("rejected", f"嘉信{action}被拒绝 (HTTP {code})")
        return response

    @staticmethod
    def _json(response, action: str):
        try:
            return response.json()
        except (ValueError, json.JSONDecodeError) as error:
            raise BrokerError("other", f"嘉信{action}返回无效 JSON：{type(error).__name__}") from None

    def quotes(
        self, symbols: list[str] | tuple[str, ...], *, require_realtime: bool = False, display_only: bool = False,
    ) -> dict[str, Quote]:
        if display_only and require_realtime:
            raise ValueError("展示行情不能用于交易核验")
        wanted = [str(s).strip().upper() for s in symbols if str(s).strip()]
        if not wanted:
            return {}
        resp = self._call_client("读取实时报价", "get_quotes", wanted, idempotent=True)
        payload = self._json(resp, "读取实时报价")
        if not isinstance(payload, dict):
            raise BrokerError("other", "嘉信报价返回结构无效")
        now = self._clock()
        from quant_system.calendar import us_session_phase

        phase = us_session_phase(now)
        is_ext_phase = phase in {"pre_market", "after_hours", "overnight"}
        out: dict[str, Quote] = {}
        for sym in wanted:
            node = payload.get(sym)
            if not isinstance(node, dict):
                continue
            q = node.get("quote") if isinstance(node.get("quote"), dict) else node
            ext = node.get("extended") if isinstance(node.get("extended"), dict) else {}
            if any(str(part.get("symbol", sym)).upper() != sym for part in (node, q)):
                continue
            if require_realtime:
                parts = (node, q, ext) if is_ext_phase else (node, q)
                if (node.get("realtime") is not True and q.get("realtime") is not True
                        or phase in {"closed", "maintenance"}
                        or any(part.get("adapted") or str(part.get("symbol", sym)).upper() != sym
                               or str(part.get("securityStatus", "normal")).lower() not in {"normal", "open", "trading"}
                               for part in parts)):
                    continue
                try:
                    schwab_quote_fields(node, q)
                    if is_ext_phase:
                        schwab_quote_fields(ext)
                except (InvalidOperation, ValueError, OverflowError):
                    continue
            bid = _to_float(q.get("bidPrice", q.get("bid")))
            ask = _to_float(q.get("askPrice", q.get("ask")))
            last = _to_float(q.get("lastPrice", q.get("mark", q.get("closePrice"))))
            prev_close = _to_float(q.get("closePrice", q.get("regularMarketLastPrice")))
            if node.get("realtime", True) is not True or q.get("realtime", True) is not True:
                continue
            missing = datetime.min.replace(tzinfo=timezone.utc)
            ts = _to_utc_datetime(q.get("quoteTime", q.get("quoteTimeInLong")), fallback=missing)
            # 非常规盘时段优先合并 Schwab extended 盘前/盘后/夜盘实时盘口（若时间戳更新或主节点无有效买卖盘）
            use_ext = False
            if (is_ext_phase or display_only) and ext:
                ext_bid = _to_float(ext.get("bidPrice", ext.get("bid")))
                ext_ask = _to_float(ext.get("askPrice", ext.get("ask")))
                ext_last = _to_float(ext.get("lastPrice", ext.get("mark")))
                ext_raw_ts = ext.get("quoteTime", ext.get("quoteTimeInLong"))
                ext_ts = _to_utc_datetime(ext_raw_ts, fallback=missing)
                use_ext = (ext.get("realtime", True) is True and str(ext.get("symbol", sym)).upper() == sym
                           and missing < ext_ts <= now
                           and ext_bid > 0 and ext_ask >= ext_bid) and (
                    bid <= 0 or ask <= 0 or ext_ts > ts or (not display_only and ext_ts == ts)
                )
                if use_ext:
                    bid = ext_bid
                    ask = ext_ask
                    if ext_last > 0:
                        last = ext_last
                    ts = ext_ts
            if not missing < ts <= now or not 0 < bid <= ask or not math.isfinite(ask):
                continue
            if display_only:
                if node.get("adapted") or q.get("adapted") or (use_ext and ext.get("adapted")):
                    continue
                prev_close = _to_float(q.get("closePrice"))
                q, last, trade_ms = schwab_display_trade(
                    sym, ext if use_ext else q, q if use_ext else ext,
                    int(ts.timestamp() * 1000), int(now.timestamp() * 1000),
                )
                if last is None:
                    continue
                if trade_ms:
                    ts = datetime.fromtimestamp(trade_ms / 1000, timezone.utc)
            eff_px = last if last > 0 else (0.5 * (bid + ask) if bid > 0 and ask > 0 else 0.0)
            if eff_px > 0 and prev_close > 0:
                net_change = round(eff_px - prev_close, 4)
                change_pct = round((eff_px / prev_close - 1.0) * 100.0, 2)
            else:
                net_change = _to_float(q.get("netChange"))
                change_pct = _to_float(q.get("netPercentChange", q.get("netPercentChangeInDouble")))
            out[sym] = Quote(
                symbol=sym,
                bid=bid,
                ask=ask,
                last=last,
                timestamp=ts,
                prev_close=prev_close,
                change_pct=change_pct,
                net_change=net_change,
            )
        return out

    _INTRADAY_FREQ_METHODS: ClassVar[dict[int, str]] = {
        1: "get_price_history_every_minute",
        5: "get_price_history_every_five_minutes",
        10: "get_price_history_every_ten_minutes",
        15: "get_price_history_every_fifteen_minutes",
        30: "get_price_history_every_thirty_minutes",
    }

    def intraday_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        frequency_minutes: int = 5,
        need_extended_hours: bool = False,
    ) -> list[Bar]:
        """读取嘉信官方指定分钟周期（1/5/10/15/30m）历史 K 线。"""
        sym = symbol.strip().upper()
        freq = int(frequency_minutes)
        method = self._INTRADAY_FREQ_METHODS.get(freq)
        if not method:
            raise BrokerError("invalid_interval", f"不支持的嘉信分钟周期: {freq}m（仅支持 1/5/10/15/30）")
        resp = self._call_client(
            f"读取 {sym} {freq}m 线",
            method,
            sym,
            start_datetime=start,
            end_datetime=end,
            need_extended_hours_data=bool(need_extended_hours),
            idempotent=True,
        )
        payload = self._json(resp, f"读取 {sym} {freq}m 线")
        if not isinstance(payload, dict):
            return []
        candles = payload.get("candles") or []
        bars: list[Bar] = []
        for item in candles:
            if not isinstance(item, dict):
                continue
            ts = _to_utc_datetime(item.get("datetime"))
            o = _to_float(item.get("open"))
            h = _to_float(item.get("high"))
            l = _to_float(item.get("low"))
            c = _to_float(item.get("close"))
            v = _to_float(item.get("volume"))
            if c <= 0 or h <= 0 or l <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def minute_bars(
        self,
        symbol: str,
        start: datetime,
        end: datetime,
        *,
        need_extended_hours: bool = False,
    ) -> list[Bar]:
        return self.intraday_bars(
            symbol,
            start,
            end,
            frequency_minutes=1,
            need_extended_hours=need_extended_hours,
        )

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]:
        """读取已提供区间的日线（不含盘前盘后）；未给区间时回看 days 天。"""
        sym = symbol.strip().upper()
        if end is None:
            end = self._clock()
        if start is None:
            start = end - timedelta(days=max(30, int(days)))
        resp = self._call_client(
            f"读取 {sym} 日线",
            "get_price_history_every_day",
            sym,
            start_datetime=start,
            end_datetime=end,
            need_extended_hours_data=False,
            idempotent=True,
        )
        payload = self._json(resp, f"读取 {sym} 日线")
        if not isinstance(payload, dict):
            return []
        bars: list[Bar] = []
        for item in payload.get("candles") or []:
            if not isinstance(item, dict):
                continue
            ts = _to_utc_datetime(item.get("datetime"))
            o = _to_float(item.get("open"))
            h = _to_float(item.get("high"))
            l = _to_float(item.get("low"))
            c = _to_float(item.get("close"))
            v = _to_float(item.get("volume"))
            if c <= 0 or h <= 0 or l <= 0:
                continue
            bars.append(Bar(symbol=sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def single_account_hash(self) -> str:
        if self._client_factory is None:
            from quant_system.broker import schwab_oauth

            cached = schwab_oauth.get_cached_account_hash()
            if cached and cached in self._account_numbers:
                return cached
        resp = self._call_client("读取账户列表", "get_account_numbers", idempotent=True)
        rows = self._json(resp, "读取账户列表")
        if not isinstance(rows, list) or len(rows) != 1:
            count = len(rows) if isinstance(rows, list) else 0
            raise BrokerError("rejected", f"期望恰好 1 个授权账户，实际看到 {count} 个，已拒绝连接")
        if not isinstance(rows[0], dict):
            raise BrokerError("blocked", "嘉信授权账户记录无效")
        account_hash = rows[0].get("hashValue")
        if not isinstance(account_hash, str) or not account_hash.strip():
            raise BrokerError("rejected", "嘉信账户哈希为空")
        account_hash = account_hash.strip()
        if rows[0].get("accountHash", account_hash) != account_hash:
            raise BrokerError("blocked", "嘉信授权账户哈希冲突")
        self._account_numbers[account_hash] = str(rows[0].get("accountNumber") or "").strip()
        if self._client_factory is None:
            from quant_system.broker import schwab_oauth

            schwab_oauth.set_cached_account_hash(account_hash)
        return account_hash

    def account_snapshot(self, account_hash: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct_hash = account_hash or self.single_account_hash()
        resp = self._call_client("读取账户资金与持仓", "get_account", acct_hash, fields=["positions"], idempotent=True)
        payload = self._json(resp, "读取账户资金与持仓")
        sec = payload.get("securitiesAccount") if isinstance(payload, dict) else None
        if not isinstance(sec, dict):
            raise BrokerError("other", "嘉信账户资料结构无效")
        for record in (payload, sec):
            if any(record.get(key, acct_hash) != acct_hash for key in ("accountHash", "hashValue")):
                raise BrokerError("blocked", "嘉信资金账户哈希与授权账户不符")
            if "accountNumber" in record:
                number = str(record["accountNumber"] or "").strip()
                if not number or number != self._account_numbers.get(acct_hash):
                    raise BrokerError("blocked", "嘉信资金账户与授权账户不符")
        balances = sec.get("currentBalances")
        raw_cash = balances.get("cashAvailableForTrading") if isinstance(balances, dict) else None
        cash = _to_float(raw_cash, default=-1.0)
        if cash < 0:
            raise BrokerError("other", "嘉信账户缺少有效可用资金字段")
        if Decimal(str(cash)) > Decimal(str(raw_cash)):
            cash = math.nextafter(cash, 0.0)
        positions: dict[str, Position] = {}
        rows = sec.get("positions")
        if not isinstance(rows, list):
            raise BrokerError("blocked", "嘉信持仓列表无法核实")
        for row in rows:
            if not isinstance(row, dict):
                raise BrokerError("blocked", "嘉信持仓行无效")
            instrument = row.get("instrument") or {}
            if not isinstance(instrument, dict) or instrument.get("assetType", "EQUITY") != "EQUITY":
                raise BrokerError("blocked", "嘉信持仓品种不符")
            sym = str(instrument.get("symbol") or row.get("symbol") or "").strip().upper()
            if not sym or sym in positions or str(row.get("symbol", sym)).strip().upper() != sym:
                raise BrokerError("blocked", "嘉信持仓标的缺失、重复或冲突")
            short_qty = _to_float(row.get("shortQuantity", 0), -1.0)
            long_qty = _to_float(row.get("longQuantity", row.get("quantity")), -1.0)
            if min(short_qty, long_qty) < 0 or ("quantity" in row and _to_float(row["quantity"], -1.0) != long_qty):
                raise BrokerError("blocked", "嘉信持仓数量无法核实")
            if short_qty > 0:
                raise BrokerError("blocked", f"检测到 {sym} 空头持仓 ({short_qty})，系统仅支持纯多头")
            if long_qty == 0:
                if _to_float(row.get("marketValue", 0), -1.0) != 0:
                    raise BrokerError("blocked", "嘉信零持仓与市值冲突")
                continue
            avg_price = _to_float(row.get("averagePrice"))
            mkt_val = _to_float(row.get("marketValue"))
            positions[sym] = Position(symbol=sym, quantity=long_qty, avg_price=avg_price, market_value=mkt_val)
        return acct_hash, cash, positions

    def _stock_order_identity(self, row: dict, account_hash: str) -> bool:
        """账户专属查询仍需核对回报自带的身份，不能只截取多腿订单的第一腿。"""
        legs = row.get("orderLegCollection")
        if not isinstance(legs, list) or len(legs) != 1 or not isinstance(legs[0], dict):
            return False
        leg = legs[0]
        inst = leg.get("instrument")
        qty = _to_float(row.get("quantity", leg.get("quantity")))
        return (
            isinstance(inst, dict) and inst.get("assetType", "EQUITY") == "EQUITY"
            and type(row.get("orderId")) in (str, int) and bool(str(row.get("orderId") or "").strip())
            and row.get("orderType", "LIMIT") == "LIMIT" and row.get("orderStrategyType", "SINGLE") == "SINGLE"
            and not row.get("childOrderStrategies") and qty > 0 and _to_float(leg.get("quantity", qty)) == qty
            and all(row.get(key, account_hash) == account_hash for key in ("accountHash", "hashValue"))
            and remaining_matches(row, qty, _to_float(row.get("filledQuantity")))
            and ("accountNumber" not in row or (
                bool(self._account_numbers.get(account_hash))
                and str(row["accountNumber"]).strip() == self._account_numbers[account_hash]))
        )

    def open_orders(self, account_hash: str, now: datetime | None = None, *, include_terminal: bool = False) -> list[OpenOrder]:
        ref = (now or self._clock()).astimezone(timezone.utc)
        start = ref - timedelta(days=60)
        end = ref + timedelta(minutes=5)
        # 嘉信 GET /orders 接口要求显式提供 from_entered_datetime 与 to_entered_datetime
        resp = self._call_client(
            "查询未完成订单",
            "get_orders_for_account",
            account_hash,
            from_entered_datetime=start,
            to_entered_datetime=end,
            idempotent=True,
        )
        rows = self._json(resp, "查询未完成订单")
        if not isinstance(rows, list):
            raise BrokerError("blocked", "无法核实券商订单列表")
        orders: list[OpenOrder] = []
        for row in rows:
            if not isinstance(row, dict):
                raise BrokerError("blocked", "无法核实券商订单行")
            status = str(row.get("status") or "").upper()
            if not include_terminal and status in TERMINAL_ORDER_STATUSES:
                continue
            if not self._stock_order_identity(row, account_hash) or row.get("session", "NORMAL") not in ("NORMAL", "SEAMLESS"):
                raise BrokerError("blocked", "嘉信订单账户、品种或委托身份不符")
            legs = row.get("orderLegCollection") or []
            leg = legs[0] if legs and isinstance(legs[0], dict) else {}
            inst = leg.get("instrument") or {}
            sym = str(inst.get("symbol") or "").strip().upper()
            side = str(leg.get("instruction") or "").strip().upper()
            qty = _to_float(row.get("quantity", leg.get("quantity")))
            filled = _to_float(row.get("filledQuantity"), -1.0)
            price = _to_float(row.get("price"))
            oid = str(row.get("orderId") or "").strip()
            if "price" in row and price <= 0:
                raise BrokerError("blocked", "嘉信委托限价无效")
            created = _to_utc_datetime(row.get("enteredTime"), fallback=datetime.min.replace(tzinfo=timezone.utc))
            if not _report_available(row, ref):
                raise BrokerError("blocked", "委托回报时间无效或晚于查询时点")
            orders.append(
                EquityOrder(
                    duration=row.get("duration", "DAY"),
                    outside_rth=row["session"] == "SEAMLESS" if "session" in row else None,
                    order_id=oid,
                    symbol=sym,
                    side=side,
                    quantity=qty,
                    filled_quantity=filled,
                    limit_price=price,
                    status=status,
                    created_at=created,
                )
            )
        return orders

    def find_recent_matching_order(
        self,
        account_hash: str,
        *,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        since: datetime | None = None,
        now: datetime | None = None,
        exclude_order_ids: set[str] | tuple[str, ...] | list[str] | None = None,
        session_phase: str | None = None,
    ) -> dict[str, Any] | None:
        """只读回查嘉信近期订单（含活跃与已成交终态），用于无原生 clientOrderId 时的超时/重启对账补偿。"""
        now_ref = (now or self._clock()).astimezone(timezone.utc)
        norm_sym = str(symbol or "").strip().upper()
        norm_side = str(side or "").strip().upper()
        clean_qty = round(float(qty), 4)
        clean_price = round(float(limit_price), 4) if float(limit_price) < 1.0 else round(float(limit_price), 2)
        excluded = {str(x).strip() for x in (exclude_order_ids or ()) if str(x).strip()}
        if since is not None:
            since = since.astimezone(timezone.utc)
        window_start = since - timedelta(seconds=60) if since is not None else now_ref - timedelta(minutes=15)
        r_list = self._call_client(
            "回查近期订单",
            "get_orders_for_account",
            account_hash,
            from_entered_datetime=window_start,
            to_entered_datetime=now_ref + timedelta(minutes=5),
            idempotent=True,
        )
        raw_rows = self._json(r_list, "回查近期订单")
        if not isinstance(raw_rows, list):
            return None
        epoch_min = datetime.min.replace(tzinfo=timezone.utc)
        matches: dict[str, dict[str, Any]] = {}
        for row in raw_rows:
            if not isinstance(row, dict):
                continue
            oid = str(row.get("orderId") or "").strip()
            if not oid or oid in excluded:
                continue
            legs = row.get("orderLegCollection") or []
            leg = legs[0] if isinstance(legs, list) and legs and isinstance(legs[0], dict) else {}
            inst = leg.get("instrument") if isinstance(leg.get("instrument"), dict) else {}
            sym_r = str((inst or {}).get("symbol") or "").strip().upper()
            side_r = str(leg.get("instruction") or "").strip().upper()
            qty_r = _to_float(row.get("quantity", leg.get("quantity")))
            px_r = _to_float(row.get("price"))
            # 缺少或无效 enteredTime 绝不赋 now_ref（否则会排在真实新单之前或绕过 since 过滤）
            created = _to_utc_datetime(row.get("enteredTime"), fallback=epoch_min)
            if created == epoch_min:
                continue
            if not _report_available(row, now_ref):
                return None
            if (
                sym_r == norm_sym
                and side_r == norm_side
                and qty_r == clean_qty
                and px_r == clean_price
            ):
                if since is not None and created <= since:
                    # 秒级时间与本次发送重合时无法证明先后，不能转而认领另一条较晚的匹配记录。
                    if created == since or created == since.replace(microsecond=0):
                        return None
                    continue
                filled = _to_float(row.get("filledQuantity"), -1.0)
                status = str(row.get("status") or "").strip().upper()
                # 无原生客户单号，只有同账户、同一股票单腿且数量相符的回报才可认领。
                session = "SEAMLESS" if extended_session(session_phase, "schwab") else "NORMAL"
                if (not self._stock_order_identity(row, account_hash)
                        or row.get("duration", "DAY") != "DAY"
                        or row.get("session", session) != session
                        or not 0 <= filled <= qty_r or not status or status in {"UNKNOWN", "REPLACED"}
                        or (status == "FILLED" and filled != qty_r)
                        or (status in {"PARTIALLY_FILLED", "PARTIALLYFILLED"} and not 0 < filled < qty_r)
                        or oid in matches):
                    return None
                matches[oid] = {
                    "order_id": oid,
                    "symbol": sym_r,
                    "side": side_r,
                    "quantity": qty_r,
                    "filled_quantity": filled,
                    "limit_price": px_r,
                    "status": status,
                    "created_at": created.isoformat(),
                }
        return next(iter(matches.values())) if len(matches) == 1 else None

    supports_native_client_order_id = False

    def place_limit(
        self,
        account_hash: str,
        symbol: str,
        side: str,
        qty: float,
        limit_price: float,
        *,
        session_phase: str | None = None,
        client_order_id: str | None = None,
        pre_submit_check: Callable[[], bool] | None = None,
    ) -> str:
        # 注：Charles Schwab Equity API 不支持原生 clientOrderId；不向 order_spec 注入伪造字段，
        # 幂等保护由 LiveBroker 预写意图 + find_recent_matching_order 只读查单对账实现。
        _ = client_order_id
        norm_side = side.strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"不支持的委托方向：{side}")
        raw_qty = float(qty)
        raw_px = float(limit_price)
        if not (math.isfinite(raw_qty) and math.isfinite(raw_px)):
            raise BrokerError("rejected", "下单数量与限价必须为有限实数")
        clean_qty, clean_price = equity_limit_terms(norm_side, raw_qty, raw_px)
        if clean_qty <= 0 or clean_price <= 0:
            raise BrokerError("rejected", "下单数量或限价必须大于 0")
        norm_sym = symbol.strip().upper()
        price_str = f"{clean_price:.4f}" if clean_price < 1.0 else f"{clean_price:.2f}"
        schwab_session = "SEAMLESS" if extended_session(session_phase, "schwab") else "NORMAL"
        order_spec = {
            "orderType": "LIMIT",
            "session": schwab_session,
            "duration": "DAY",
            "price": price_str,
            "orderStrategyType": "SINGLE",
            "orderLegCollection": [
                {
                    "instruction": norm_side,
                    "quantity": int(clean_qty) if abs(clean_qty - round(clean_qty)) < 1e-6 else clean_qty,
                    "instrument": {"symbol": norm_sym, "assetType": "EQUITY"},
                }
            ],
        }
        client = self._client()
        sent_at: datetime

        def send():
            nonlocal sent_at
            # 客户端就绪和令牌桶等待均已完成，此刻才是实际发送前的最后核验点。
            if pre_submit_check is not None:
                try:
                    permitted = pre_submit_check() is True
                except Exception:
                    permitted = False
                if not permitted:
                    raise BrokerError("rejected", "提交前实盘授权失效")
            sent_at = self._clock()
            return client.place_order(account_hash, order_spec)

        resp = self._call(f"提交 {norm_sym} 限价单", send)
        headers = getattr(resp, "headers", {}) or {}
        location = str(headers.get("Location") or headers.get("location") or "")
        match = re.search(r"/orders/([0-9]+)/?$", location)
        account = re.search(r"/accounts/([^/]+)/orders/", location)
        if account and account.group(1) != account_hash:
            raise BrokerError("unknown", "嘉信委托回执账户不符")
        if match:
            return match.group(1)
        # 已受理但缺少单号。查单失败不能被当成下单被拒，必须保留未决意图。
        try:
            hit = self.find_recent_matching_order(
                account_hash, symbol=norm_sym, side=norm_side, qty=clean_qty, limit_price=clean_price,
                since=sent_at, session_phase=session_phase,
            )
            if hit and hit["status"] not in (TERMINAL_ORDER_STATUSES - {"FILLED"}):
                return hit["order_id"]
        except BrokerError:
            pass
        raise BrokerError("other", "未能获取嘉信真实委托单号")

    def cancel(self, account_hash: str, order_id: str) -> None:
        client = self._client()
        self._call(f"撤销订单 {order_id}", client.cancel_order, order_id, account_hash)

    def get_order_status(self, account_hash: str, order_id: str, *, expected_order: dict | None = None) -> tuple[str, float]:
        """查询单笔订单终态与已成交数量，用于消除下单后的最终一致性延迟误判。"""
        resp = self._call_client(f"查询订单 {order_id}", "get_order", order_id, account_hash, idempotent=True)
        payload = self._json(resp, f"查询订单 {order_id}")
        if not isinstance(payload, dict):
            raise BrokerError("other", "嘉信订单详情结构无效")
        now = self._clock().astimezone(timezone.utc)
        if (str(payload.get("orderId", order_id)) != str(order_id)
                or any(payload.get(key, account_hash) != account_hash for key in ("accountHash", "hashValue"))
                or not _report_available(payload, min(now, (expected_order or {}).get("checked_at", now)))):
            return "UNKNOWN", 0.0
        if expected_order is not None:
            session = "SEAMLESS" if extended_session(expected_order.get("session_phase"), "schwab") else "NORMAL"
            if (not self._stock_order_identity(payload, account_hash)
                    or payload.get("duration", "DAY") != "DAY" or payload.get("session", session) != session):
                return "UNKNOWN", 0.0
            leg = payload["orderLegCollection"][0]
            entered = _to_utc_datetime(payload.get("enteredTime"), datetime.min.replace(tzinfo=timezone.utc))
            if (str(leg["instrument"].get("symbol", "")).strip().upper() != expected_order["symbol"]
                    or str(leg.get("instruction", "")).strip().upper() != expected_order["side"]
                    or _to_float(payload.get("quantity", leg.get("quantity"))) != expected_order["quantity"]
                    or (expected_order.get("limit_price") and _to_float(payload.get("price")) != expected_order["limit_price"])
                    or (expected_order.get("submitted_at") and entered < datetime.fromisoformat(expected_order["submitted_at"]))):
                return "UNKNOWN", 0.0
        status = str(payload.get("status") or "").upper()
        filled = _to_float(payload.get("filledQuantity"), -1.0)
        if filled < 0 and status not in {"FILLED", "PARTIALLY_FILLED", "REPLACED"}:
            return "UNKNOWN", 0.0
        return status, filled
