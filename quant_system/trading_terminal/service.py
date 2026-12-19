"""独立下单系统核心引擎：多市场实时盘口/逐笔聚合 + 独立模拟盘撮合 + 4 重实盘安全门禁。"""

from __future__ import annotations

import concurrent.futures
import json
import math
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.data.market_data import fetch_market_klines
from quant_system.engine.journal import sanitize_text
from quant_system.paths import KILL_SWITCH_PATH, LIVE_LEDGER_PATH, RUNTIME
from quant_system.runtime_config import load_runtime_config
from quant_system.secrets_store import default_vault_path, get_vault_for_path
from quant_system.security import TamperEvidentAuditChain

CRYPTO_TERMINAL_SYMBOLS: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "LINKUSDT",
)

TRADFI_TERMINAL_SYMBOLS: tuple[str, ...] = (
    "NVDA",
    "SPY",
    "QQQ",
    "AAPL",
    "MSFT",
    "TSLA",
    "AMZN",
    "META",
    "AVGO",
    "TLT",
    "GLD",
)

_DEFAULT_INITIAL_CASH = 10_000.0
_CRYPTO_FEE_BPS = 4.0
_TRADFI_FEE_BPS = 1.0
_BOOK_CACHE_TTL_SEC = 0.6

HttpGetFn = Callable[[str, float], bytes]


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _http_get_bytes(url: str, timeout: float = 2.8) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "PrismQuant-Terminal/1.0",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read(2 * 1024 * 1024)


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _norm_market(raw: Any) -> str:
    val = str(raw or "crypto").strip().lower()
    if val in {"tradfi", "us", "stock", "equity", "equities", "schwab"}:
        return "tradfi"
    return "crypto"


def _norm_symbol(raw: Any, market: str) -> str:
    clean = str(raw or "").strip().upper().replace("/", "").replace("-", "")
    if not clean:
        return "NVDA" if market == "tradfi" else "BTCUSDT"
    if market == "crypto" and not clean.endswith(("USDT", "USDC", "FDUSD", "BUSD")):
        clean = clean + "USDT"
    return clean


def _display_pair(symbol: str, market: str) -> str:
    if market == "tradfi":
        return symbol
    for q in ("USDT", "USDC", "FDUSD", "BUSD"):
        if symbol.endswith(q) and len(symbol) > len(q):
            return f"{symbol[: -len(q)]}/{q}"
    return symbol


def _base_asset(symbol: str, market: str) -> str:
    if market == "tradfi":
        return symbol
    for q in ("USDT", "USDC", "FDUSD", "BUSD"):
        if symbol.endswith(q) and len(symbol) > len(q):
            return symbol[: -len(q)]
    return symbol


def _price_decimals(price: float, market: str) -> int:
    if market == "tradfi":
        return 2 if price >= 1.0 else 4
    if price >= 1000.0:
        return 2
    if price >= 1.0:
        return 3
    if price >= 0.01:
        return 5
    return 6


def _qty_decimals(price: float, market: str) -> int:
    if market == "tradfi":
        return 4
    if price >= 1000.0:
        return 5
    if price >= 10.0:
        return 4
    return 2


def _fmt_hhmmss(ts_ms: int | float) -> str:
    dt = datetime.fromtimestamp(float(ts_ms) / 1000.0, tz=timezone.utc).astimezone()
    return dt.strftime("%H:%M:%S")


class _CryptoPaperLedger:
    """支持高精度小数、挂单资金/持仓锁定的独立加密模拟盘账本。"""

    def __init__(self, path: Path, initial_capital: float = _DEFAULT_INITIAL_CASH) -> None:
        self._path = path
        self._initial_capital = float(initial_capital)
        self._lock = threading.RLock()
        self._data = self._load_or_init()

    def _default_state(self) -> dict[str, Any]:
        return {
            "initial_capital": self._initial_capital,
            "cash": self._initial_capital,
            "fees_paid": 0.0,
            "positions": {},
            "open_orders": [],
            "fills": [],
            "updated_at": _utc_now().isoformat(),
        }

    def _load_or_init(self) -> dict[str, Any]:
        if self._path.is_file():
            try:
                loaded = json.loads(self._path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict) and "cash" in loaded:
                    loaded.setdefault("positions", {})
                    loaded.setdefault("open_orders", [])
                    loaded.setdefault("fills", [])
                    loaded.setdefault("fees_paid", 0.0)
                    loaded.setdefault("initial_capital", self._initial_capital)
                    return loaded
            except Exception:
                pass
        data = self._default_state()
        _atomic_write_json(self._path, data)
        return data

    def _save(self) -> None:
        self._data["updated_at"] = _utc_now().isoformat()
        _atomic_write_json(self._path, self._data)

    def reset(self) -> dict[str, Any]:
        with self._lock:
            self._data = self._default_state()
            self._save()
            return dict(self._data)

    def locked_cash(self) -> float:
        with self._lock:
            total = 0.0
            for o in self._data.get("open_orders", []):
                if o.get("side") == "BUY":
                    total += float(o.get("quantity", 0.0)) * float(o.get("limit_price", 0.0))
            return round(total, 6)

    def available_cash(self) -> float:
        with self._lock:
            return round(max(0.0, float(self._data.get("cash", 0.0)) - self.locked_cash()), 6)

    def locked_qty(self, symbol: str) -> float:
        with self._lock:
            return round(
                sum(float(o.get("quantity", 0.0)) for o in self._data.get("open_orders", []) if o.get("side") == "SELL" and o.get("symbol") == symbol),
                8,
            )

    def submit_order(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        quantity: float,
        limit_price: float,
        quote: Quote,
    ) -> dict[str, Any]:
        norm_sym = symbol.upper()
        norm_side = side.upper()
        norm_type = order_type.upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"不支持的交易方向: {side}")
        if norm_type not in {"LIMIT", "MARKET"}:
            raise BrokerError("rejected", f"不支持的订单类型: {order_type}")
        if isinstance(quantity, bool):
            raise BrokerError("rejected", "下单数量格式无效")
        try:
            raw_qty = float(quantity)
        except (TypeError, ValueError):
            raise BrokerError("rejected", "下单数量格式无效") from None
        if not math.isfinite(raw_qty) or raw_qty <= 0:
            raise BrokerError("rejected", "下单数量必须大于 0")
        qty = round(raw_qty, 6)
        if qty <= 0:
            raise BrokerError("rejected", "下单数量必须大于 0")

        with self._lock:
            if norm_type == "MARKET":
                exec_px = quote.ask if norm_side == "BUY" else quote.bid
                if exec_px <= 0:
                    exec_px = quote.mid
                if exec_px <= 0:
                    raise BrokerError("rejected", "当前缺少有效实时报价，无法市价成交")
                return self._execute_fill_locked(
                    symbol=norm_sym,
                    side=norm_side,
                    order_type="MARKET",
                    qty=qty,
                    fill_price=exec_px,
                    order_id=f"TP-{uuid.uuid4().hex[:10].upper()}",
                )

            if isinstance(limit_price, bool):
                raise BrokerError("rejected", "限价价格格式无效")
            try:
                raw_lpx = float(limit_price)
            except (TypeError, ValueError):
                raise BrokerError("rejected", "限价价格格式无效") from None
            if not math.isfinite(raw_lpx) or raw_lpx <= 0:
                raise BrokerError("rejected", "限价价格必须大于 0")
            lpx = round(raw_lpx, _price_decimals(max(raw_lpx, quote.mid), "crypto"))
            if lpx <= 0:
                raise BrokerError("rejected", "限价价格必须大于 0")

            # 检查是否可立即吃单成交（cross spread）
            if norm_side == "BUY" and quote.ask > 0 and lpx >= quote.ask - 1e-12:
                return self._execute_fill_locked(
                    symbol=norm_sym,
                    side="BUY",
                    order_type="LIMIT",
                    qty=qty,
                    fill_price=quote.ask,
                    order_id=f"TP-{uuid.uuid4().hex[:10].upper()}",
                )
            if norm_side == "SELL" and quote.bid > 0 and lpx <= quote.bid + 1e-12:
                return self._execute_fill_locked(
                    symbol=norm_sym,
                    side="SELL",
                    order_type="LIMIT",
                    qty=qty,
                    fill_price=quote.bid,
                    order_id=f"TP-{uuid.uuid4().hex[:10].upper()}",
                )

            # 否则挂入限价单队列并锁定对应资产
            if norm_side == "BUY":
                need_cash = qty * lpx * (1.0 + _CRYPTO_FEE_BPS / 10_000.0)
                if need_cash > self.available_cash() + 1e-6:
                    raise BrokerError("rejected", f"模拟盘可用资金不足（需 ${need_cash:,.2f}，可用 ${self.available_cash():,.2f}）")
            else:
                held = float((self._data.get("positions", {}).get(norm_sym) or {}).get("quantity", 0.0))
                avail = max(0.0, held - self.locked_qty(norm_sym))
                if qty > avail + 1e-8:
                    raise BrokerError("rejected", f"模拟盘 {norm_sym} 可卖持仓不足（可卖 {avail:.6f}）")

            oid = f"TP-{uuid.uuid4().hex[:10].upper()}"
            order_row = {
                "order_id": oid,
                "symbol": norm_sym,
                "side": norm_side,
                "order_type": "LIMIT",
                "quantity": qty,
                "filled_quantity": 0.0,
                "limit_price": lpx,
                "status": "OPEN",
                "created_at": _utc_now().isoformat(),
            }
            self._data.setdefault("open_orders", []).append(order_row)
            self._save()
            return {"status": "OPEN", "order": order_row, "fill": None}

    def _execute_fill_locked(
        self,
        *,
        symbol: str,
        side: str,
        order_type: str,
        qty: float,
        fill_price: float,
        order_id: str,
    ) -> dict[str, Any]:
        notional = round(qty * fill_price, 6)
        fee = round(notional * (_CRYPTO_FEE_BPS / 10_000.0), 6)
        positions = self._data.setdefault("positions", {})
        if side == "BUY":
            total_outflow = round(notional + fee, 6)
            if total_outflow > self.available_cash() + 1e-6:
                raise BrokerError(
                    "rejected",
                    f"模拟盘可用现金不足（需 ${total_outflow:,.2f}，可用 ${self.available_cash():,.2f}）",
                )
            self._data["cash"] = round(max(0.0, float(self._data["cash"]) - total_outflow), 6)
            prev = positions.get(symbol, {"quantity": 0.0, "avg_price": 0.0})
            old_q = float(prev.get("quantity", 0.0))
            old_avg = float(prev.get("avg_price", 0.0))
            new_q = round(old_q + qty, 6)
            new_avg = ((old_q * old_avg) + (qty * fill_price)) / new_q if new_q > 0 else fill_price
            positions[symbol] = {
                "quantity": new_q,
                "avg_price": round(new_avg, 6),
                "updated_at": _utc_now().isoformat(),
            }
        else:
            prev = positions.get(symbol)
            held = float(prev.get("quantity", 0.0)) if isinstance(prev, dict) else 0.0
            avail = max(0.0, held - self.locked_qty(symbol))
            if qty > avail + 1e-8:
                raise BrokerError("rejected", f"模拟盘 {symbol} 可卖持仓不足（可卖 {avail:.6f}）")
            sell_q = min(qty, held)
            notional = round(sell_q * fill_price, 6)
            fee = round(notional * (_CRYPTO_FEE_BPS / 10_000.0), 6)
            self._data["cash"] = round(float(self._data["cash"]) + notional - fee, 6)
            left = round(held - sell_q, 6)
            if left <= 1e-8:
                positions.pop(symbol, None)
            else:
                positions[symbol]["quantity"] = left
                positions[symbol]["updated_at"] = _utc_now().isoformat()
            qty = sell_q

        self._data["fees_paid"] = round(float(self._data.get("fees_paid", 0.0)) + fee, 6)
        fill_row = {
            "order_id": order_id,
            "symbol": symbol,
            "side": side,
            "order_type": order_type,
            "quantity": qty,
            "price": round(fill_price, 6),
            "notional": round(notional, 4),
            "fee": round(fee, 6),
            "timestamp": _utc_now().isoformat(),
        }
        fills = self._data.setdefault("fills", [])
        fills.append(fill_row)
        if len(fills) > 200:
            del fills[:-200]
        self._save()
        return {"status": "FILLED", "order": None, "fill": fill_row}

    def sync_quote(self, symbol: str, quote: Quote) -> int:
        filled_count = 0
        with self._lock:
            remaining: list[dict[str, Any]] = []
            for order in list(self._data.get("open_orders", [])):
                if order.get("symbol") != symbol:
                    remaining.append(order)
                    continue
                side = str(order.get("side", "BUY")).upper()
                lpx = float(order.get("limit_price", 0.0))
                qty = float(order.get("quantity", 0.0))
                trigger_px: float | None = None
                if side == "BUY" and quote.ask > 0 and quote.ask <= lpx + 1e-12:
                    trigger_px = quote.ask
                elif side == "SELL" and quote.bid > 0 and quote.bid >= lpx - 1e-12:
                    trigger_px = quote.bid
                if trigger_px is None:
                    remaining.append(order)
                    continue
                # 临时从挂单队列剔除后再执行成交扣款，防止锁定额重复计算
                self._data["open_orders"] = [o for o in self._data.get("open_orders", []) if o.get("order_id") != order.get("order_id")]
                try:
                    self._execute_fill_locked(
                        symbol=symbol,
                        side=side,
                        order_type="LIMIT",
                        qty=qty,
                        fill_price=trigger_px,
                        order_id=str(order.get("order_id", "")),
                    )
                    filled_count += 1
                except BrokerError:
                    remaining.append(order)
            if filled_count == 0:
                return 0
            self._data["open_orders"] = remaining
            self._save()
            return filled_count

    def cancel(self, order_id: str) -> bool:
        with self._lock:
            cur = self._data.get("open_orders", [])
            rem = [o for o in cur if o.get("order_id") != order_id]
            if len(rem) == len(cur):
                return False
            self._data["open_orders"] = rem
            self._save()
            return True

    def snapshot(self, symbol: str, mark_price: float) -> dict[str, Any]:
        with self._lock:
            cash_total = float(self._data.get("cash", 0.0))
            locked_c = self.locked_cash()
            avail_c = max(0.0, cash_total - locked_c)
            pos_map = self._data.get("positions", {})
            cur_pos = pos_map.get(symbol, {})
            cur_qty = float(cur_pos.get("quantity", 0.0))
            cur_avg = float(cur_pos.get("avg_price", 0.0))
            locked_q = self.locked_qty(symbol)
            avail_q = max(0.0, cur_qty - locked_q)

            positions_list: list[dict[str, Any]] = []
            total_pos_value = 0.0
            for sym, row in pos_map.items():
                q = float(row.get("quantity", 0.0))
                avg = float(row.get("avg_price", 0.0))
                px = mark_price if sym == symbol and mark_price > 0 else avg
                mv = round(q * px, 4)
                upnl = round((px - avg) * q, 4)
                upnl_pct = round(((px - avg) / avg) * 100.0, 2) if avg > 0 else 0.0
                total_pos_value += mv
                positions_list.append(
                    {
                        "symbol": sym,
                        "display_symbol": _display_pair(sym, "crypto"),
                        "quantity": round(q, 6),
                        "avg_price": round(avg, 6),
                        "mark_price": round(px, 6),
                        "market_value": mv,
                        "unrealized_pnl": upnl,
                        "unrealized_pnl_pct": upnl_pct,
                    }
                )

            equity = round(cash_total + total_pos_value, 4)
            init_cap = float(self._data.get("initial_capital", _DEFAULT_INITIAL_CASH))
            return {
                "mode": "paper",
                "market": "crypto",
                "quote_currency": "USDT",
                "base_asset": _base_asset(symbol, "crypto"),
                "initial_capital": init_cap,
                "equity": equity,
                "total_pnl": round(equity - init_cap, 4),
                "total_pnl_pct": round(((equity - init_cap) / init_cap) * 100.0, 2) if init_cap > 0 else 0.0,
                "cash_total": round(cash_total, 4),
                "cash_available": round(avail_c, 4),
                "cash_locked": round(locked_c, 4),
                "position_qty": round(cur_qty, 6),
                "position_available": round(avail_q, 6),
                "position_locked": round(locked_q, 6),
                "position_avg_price": round(cur_avg, 6),
                "position_value": round(cur_qty * (mark_price if mark_price > 0 else cur_avg), 4),
                "fees_paid": round(float(self._data.get("fees_paid", 0.0)), 4),
                "open_orders": list(reversed(self._data.get("open_orders", []))),
                "positions": positions_list,
                "fills": list(reversed(self._data.get("fills", [])[-40:])),
            }


class TradingTerminalService:
    """跨市场独立下单终端聚合与执行服务。"""

    def __init__(
        self,
        *,
        runtime_dir: Path | None = None,
        kill_switch_path: Path | None = None,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
        security_vault: Any = None,
        http_get: HttpGetFn | None = None,
        live_ledger_path: Path | None = None,
        live_broker_factory: Callable[[Path], Any] | None = None,
    ) -> None:
        self._runtime_dir = runtime_dir or (RUNTIME / "trading_terminal")
        self._kill_switch_path = kill_switch_path or KILL_SWITCH_PATH
        self._runtime_config_path = runtime_config_path
        self._secrets_path = secrets_path
        self._security_vault = security_vault
        self._http_get = http_get or _http_get_bytes
        self._live_ledger_path = Path(live_ledger_path) if live_ledger_path is not None else LIVE_LEDGER_PATH
        self._live_broker_factory = live_broker_factory
        self._lock = threading.RLock()
        self._book_cache: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
        self._kline_cache: dict[tuple[str, str, str, int], tuple[float, dict[str, Any]]] = {}
        self._crypto_universe_cache: tuple[float, list[str]] | None = None
        self._tradfi_search_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}

        self._tradfi_ledger_path = self._runtime_dir / "tradfi_paper_ledger.json"
        self._crypto_ledger_path = self._runtime_dir / "crypto_paper_ledger.json"
        self._tradfi_paper = PaperBroker(
            self._tradfi_ledger_path,
            initial_capital=_DEFAULT_INITIAL_CASH,
            fee_bps=_TRADFI_FEE_BPS,
        )
        self._crypto_paper = _CryptoPaperLedger(
            self._crypto_ledger_path,
            initial_capital=_DEFAULT_INITIAL_CASH,
        )

    # ---------- 实时盘口与逐笔拉取 ----------

    def _fetch_crypto_book_and_trades(self, symbol: str) -> dict[str, Any]:
        endpoints = ("https://data-api.binance.vision", "https://api.binance.com")
        asks_raw: list[list[Any]] = []
        bids_raw: list[list[Any]] = []
        trades_raw: list[dict[str, Any]] = []
        feed_source = "offline_reference"

        for base in endpoints:
            try:
                depth_url = f"{base}/api/v3/depth?symbol={urllib.parse.quote(symbol)}&limit=10"
                depth_data = json.loads(self._http_get(depth_url, 2.5).decode("utf-8"))
                if isinstance(depth_data, dict) and depth_data.get("asks") and depth_data.get("bids"):
                    asks_raw = depth_data["asks"][:6]
                    bids_raw = depth_data["bids"][:6]
                    feed_source = "binance_l2_live"
                    try:
                        tr_url = f"{base}/api/v3/aggTrades?symbol={urllib.parse.quote(symbol)}&limit=20"
                        tr_data = json.loads(self._http_get(tr_url, 2.5).decode("utf-8"))
                        if isinstance(tr_data, list):
                            trades_raw = tr_data
                    except Exception:
                        trades_raw = []
                    break
            except Exception:
                continue

        if asks_raw and bids_raw:
            asks_parsed: list[dict[str, Any]] = []
            cum_ask = 0.0
            for px_s, qty_s in asks_raw:
                px, qty = float(px_s), float(qty_s)
                cum_ask += px * qty
                asks_parsed.append({"price": px, "amount": qty, "total": round(cum_ask, 2)})
            # 卖盘按价格由高到低排列（最接近盘口的卖一在底部紧贴 Mid Price）
            asks_sorted = list(reversed(asks_parsed))

            bids_parsed: list[dict[str, Any]] = []
            cum_bid = 0.0
            for px_s, qty_s in bids_raw:
                px, qty = float(px_s), float(qty_s)
                cum_bid += px * qty
                bids_parsed.append({"price": px, "amount": qty, "total": round(cum_bid, 2)})

            best_ask = asks_parsed[0]["price"]
            best_bid = bids_parsed[0]["price"]
            mid = round((best_ask + best_bid) / 2.0, _price_decimals((best_ask + best_bid) / 2.0, "crypto"))
            spread_bps = round(((best_ask - best_bid) / mid) * 10_000.0, 2) if mid > 0 else 0.0

            recent_trades: list[dict[str, Any]] = []
            for tr in reversed(trades_raw[-16:]):
                px = float(tr.get("p", 0.0))
                qty = float(tr.get("q", 0.0))
                ts_ms = int(tr.get("T", int(time.time() * 1000)))
                # Binance aggTrades: m=True 表示买方为 maker（即主动卖出）
                side = "sell" if bool(tr.get("m", False)) else "buy"
                recent_trades.append(
                    {
                        "price": px,
                        "amount": qty,
                        "side": side,
                        "time": _fmt_hhmmss(ts_ms),
                        "ts_ms": ts_ms,
                    }
                )

            return {
                "symbol": symbol,
                "display_symbol": _display_pair(symbol, "crypto"),
                "market": "crypto",
                "feed_source": feed_source,
                "depth_mode": "l2_book",
                "tape_mode": "tick_live",
                "market_session": "open_24_7",
                "security_status": "Open",
                "exchange": "BINANCE",
                "healthy": True,
                "bid": best_bid,
                "ask": best_ask,
                "bid_size": bids_parsed[0]["amount"],
                "ask_size": asks_parsed[0]["amount"],
                "mid_price": mid,
                "last_price": recent_trades[0]["price"] if recent_trades else mid,
                "spread_bps": spread_bps,
                "price_decimals": _price_decimals(mid, "crypto"),
                "qty_decimals": _qty_decimals(mid, "crypto"),
                "asks": asks_sorted,
                "bids": bids_parsed,
                "recent_trades": recent_trades,
                "quote_time_ms": recent_trades[0]["ts_ms"] if recent_trades else int(time.time() * 1000),
                "updated_at": _utc_now().isoformat(),
            }

        # 网络完全不可达时基于本地 K 线兜底构造 L1 参考报价（诚实标注 offline_reference，绝不伪造多档深度）
        ref_px = self._fallback_last_price("crypto", symbol)
        dec = _price_decimals(ref_px, "crypto")
        return self._build_l1_nbbo_book(
            symbol=symbol,
            market="crypto",
            bid=round(ref_px * 0.9999, dec),
            ask=round(ref_px * 1.0001, dec),
            last=ref_px,
            bid_size=0.0,
            ask_size=0.0,
            feed_source="offline_reference",
            market_session="offline",
            security_status="Offline",
            exchange="OFFLINE",
            quote_time_ms=int(time.time() * 1000),
            candles=[],
        )

    def _fetch_schwab_raw_quote(self, symbol: str) -> dict[str, Any] | None:
        from quant_system.broker.schwab_client import SchwabClient

        sc = SchwabClient()
        try:
            resp = sc._call_client("读取实时报价", "get_quotes", [symbol], idempotent=True)
            payload = sc._json(resp, "读取实时报价")
            if isinstance(payload, dict) and isinstance(payload.get(symbol), dict):
                return payload[symbol]
        except Exception:
            pass
        # 兜底：若底层为自定义简化 mock，则回退标准 quotes() 接口
        qmap = sc.quotes([symbol])
        q = qmap.get(symbol)
        if q is not None and q.mid > 0:
            return {
                "quote": {
                    "bidPrice": float(q.bid),
                    "askPrice": float(q.ask),
                    "lastPrice": float(q.last),
                    "quoteTime": int(q.timestamp.timestamp() * 1000),
                    "securityStatus": "Normal",
                },
                "realtime": True,
            }
        return None

    def _fetch_tradfi_book_and_trades(self, symbol: str) -> dict[str, Any]:
        bid = 0.0
        ask = 0.0
        last = 0.0
        bid_size = 0.0
        ask_size = 0.0
        last_size = 0.0
        regular_close = 0.0
        regular_pct = 0.0
        net_change = 0.0
        net_pct = 0.0
        day_stats: dict[str, Any] = {}
        security_status = ""
        market_session = "offline"
        exchange = "US"
        quote_time_ms = int(time.time() * 1000)
        feed_source = "offline_reference"

        # 1. 优先读取嘉信 Schwab 完整真实 L1 NBBO 报价（含买一量/卖一量/常规收盘/盘后价/休市状态）
        try:
            node = self._fetch_schwab_raw_quote(symbol)
            if isinstance(node, dict):
                q = node.get("quote") if isinstance(node.get("quote"), dict) else node
                reg = node.get("regular") if isinstance(node.get("regular"), dict) else {}
                ref = node.get("reference") if isinstance(node.get("reference"), dict) else {}

                bid = float(q.get("bidPrice") or q.get("bid") or 0.0)
                ask = float(q.get("askPrice") or q.get("ask") or 0.0)
                last = float(q.get("lastPrice") or q.get("mark") or q.get("closePrice") or 0.0)
                bid_size = float(q.get("bidSize") or 0.0)
                ask_size = float(q.get("askSize") or 0.0)
                last_size = float(q.get("lastSize") or 0.0)
                regular_close = float(reg.get("regularMarketLastPrice") or q.get("closePrice") or q.get("mark") or 0.0)
                regular_pct = float(reg.get("regularMarketPercentChange") or 0.0)
                net_change = float(q.get("netChange") or 0.0)
                net_pct = float(q.get("netPercentChange") or 0.0)
                security_status = str(q.get("securityStatus") or "").strip()
                exchange = str(ref.get("exchangeName") or "NASDAQ/NYSE").strip()
                raw_qt = q.get("quoteTime") or q.get("tradeTime") or reg.get("regularMarketTradeTime")
                if raw_qt is not None:
                    try:
                        q_num = int(float(raw_qt))
                        quote_time_ms = q_num if q_num > 10_000_000_000 else q_num * 1000
                    except Exception:
                        pass

                # 优先合并 Schwab extended 23H 盘前/盘后/夜盘实时盘口（修复夜盘时段 quote 停留在盘后 19:59 ET 冻结价的问题）
                ext_node = node.get("extended") if isinstance(node.get("extended"), dict) else {}
                has_ext_live = False
                if ext_node:
                    ext_bid = float(ext_node.get("bidPrice") or ext_node.get("bid") or 0.0)
                    ext_ask = float(ext_node.get("askPrice") or ext_node.get("ask") or 0.0)
                    ext_last = float(ext_node.get("lastPrice") or ext_node.get("mark") or 0.0)
                    ext_qt_ms = 0
                    raw_ext_qt = ext_node.get("quoteTime") or ext_node.get("tradeTime")
                    if raw_ext_qt is not None:
                        try:
                            eq_num = int(float(raw_ext_qt))
                            ext_qt_ms = eq_num if eq_num > 10_000_000_000 else eq_num * 1000
                        except Exception:
                            ext_qt_ms = 0
                    has_ext_live = bool(ext_bid > 0 and ext_ask > 0) or ext_last > 0
                    use_ext = has_ext_live and ((ext_qt_ms > 0 and ext_qt_ms > quote_time_ms) or (bid <= 0 or ask <= 0))
                    if use_ext:
                        if ext_bid > 0:
                            bid = ext_bid
                        if ext_ask > 0:
                            ask = ext_ask
                        if ext_last > 0:
                            last = ext_last
                        elif bid > 0 and ask > 0:
                            last = (bid + ask) * 0.5
                        if float(ext_node.get("bidSize") or 0.0) > 0:
                            bid_size = float(ext_node.get("bidSize") or 0.0)
                        if float(ext_node.get("askSize") or 0.0) > 0:
                            ask_size = float(ext_node.get("askSize") or 0.0)
                        if float(ext_node.get("lastSize") or 0.0) > 0:
                            last_size = float(ext_node.get("lastSize") or 0.0)
                        if ext_qt_ms > 0:
                            quote_time_ms = ext_qt_ms

                day_stats = {
                    "open": float(q.get("openPrice") or 0.0),
                    "high": float(q.get("highPrice") or 0.0),
                    "low": float(q.get("lowPrice") or 0.0),
                    "prev_close": float(q.get("closePrice") or regular_close or 0.0),
                    "volume": float(q.get("totalVolume") or 0.0),
                    "net_change": net_change,
                    "net_pct": net_pct,
                }
                if bid > 0 or ask > 0 or last > 0:
                    feed_source = "schwab_l1_live"
                    st_low = security_status.lower()
                    if "halt" in st_low or ("closed" in st_low and not has_ext_live):
                        market_session = "closed"
                    else:
                        from quant_system.calendar import us_session_phase

                        phase = us_session_phase(_utc_now())
                        if phase == "regular":
                            market_session = "open"
                        elif phase in {"pre_market", "after_hours", "overnight", "maintenance"}:
                            market_session = phase
                        else:
                            market_session = "closed"
        except Exception:
            pass

        # 2. 获取近期 1m 柱以提供分钟成交节拍（诚实标注 1m Bar Tape，不冒充逐笔 Tick）
        candles: list[dict[str, Any]] = []
        try:
            k_res = fetch_market_klines(market="tradfi", symbol=symbol, interval="1m", limit=24)
            candles = list(k_res.get("candles") or [])
            if last <= 0 and candles:
                last = float(candles[-1].get("close") or candles[-1].get("c") or 0.0)
                if last > 0:
                    half = max(0.01, round(last * 0.00015, 2))
                    bid = round(last - half, 2)
                    ask = round(last + half, 2)
                    regular_close = last
                    feed_source = "yahoo_l1_proxy"
                    from quant_system.calendar import us_session_phase

                    phase_fb = us_session_phase(_utc_now())
                    market_session = "open" if phase_fb == "regular" else phase_fb
        except Exception:
            pass

        if last <= 0:
            last = self._fallback_last_price("tradfi", symbol)
            bid = round(last - 0.01, 2)
            ask = round(last + 0.01, 2)
            regular_close = last
            feed_source = "offline_reference"
            market_session = "offline"

        return self._build_l1_nbbo_book(
            symbol=symbol,
            market="tradfi",
            bid=bid,
            ask=ask,
            last=last,
            bid_size=bid_size,
            ask_size=ask_size,
            last_size=last_size,
            regular_close=regular_close,
            regular_pct=regular_pct,
            day_stats=day_stats,
            feed_source=feed_source,
            market_session=market_session,
            security_status=security_status or ("Closed" if market_session == "closed" else "Open"),
            exchange=exchange,
            quote_time_ms=quote_time_ms,
            candles=candles,
        )

    def _fallback_last_price(self, market: str, symbol: str) -> float:
        defaults = {
            "BTCUSDT": 76500.0,
            "ETHUSDT": 2480.0,
            "SOLUSDT": 148.0,
            "BNBUSDT": 610.0,
            "NVDA": 135.0,
            "SPY": 590.0,
            "QQQ": 510.0,
            "AAPL": 228.0,
            "MSFT": 425.0,
            "TSLA": 265.0,
        }
        try:
            k = fetch_market_klines(market=market, symbol=symbol, interval="5m", limit=5)
            cs = k.get("candles") or []
            if cs:
                last_c = float(cs[-1].get("close") or cs[-1].get("c") or 0.0)
                if last_c > 0:
                    return last_c
        except Exception:
            pass
        return float(defaults.get(symbol, 100.0))

    def _build_l1_nbbo_book(
        self,
        *,
        symbol: str,
        market: str,
        bid: float,
        ask: float,
        last: float,
        bid_size: float = 0.0,
        ask_size: float = 0.0,
        last_size: float = 0.0,
        regular_close: float = 0.0,
        regular_pct: float = 0.0,
        day_stats: dict[str, Any] | None = None,
        feed_source: str,
        market_session: str = "open",
        security_status: str = "Open",
        exchange: str = "US",
        quote_time_ms: int | None = None,
        candles: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        dec = _price_decimals(max(last, bid, ask, 1.0), market)
        if bid <= 0:
            bid = round(last * 0.9998, dec)
        if ask <= 0 or ask < bid:
            ask = round(max(last, bid) * 1.0002, dec)
        mid = round((bid + ask) / 2.0, dec)
        spread_bps = round(((ask - bid) / mid) * 10_000.0, 2) if mid > 0 else 0.0

        # 严格诚实输出 L1 最优一档买卖报价，绝不伪造第 2~6 档虚假挂单
        ask_row = {"price": round(ask, dec), "amount": round(max(0.0, ask_size), 4), "total": round(ask * max(0.0, ask_size), 2)}
        bid_row = {"price": round(bid, dec), "amount": round(max(0.0, bid_size), 4), "total": round(bid * max(0.0, bid_size), 2)}

        recent_trades: list[dict[str, Any]] = []
        for c in reversed((candles or [])[-16:]):
            c_close = float(c.get("close") or c.get("c") or last)
            c_open = float(c.get("open") or c.get("o") or c_close)
            c_vol = float(c.get("volume") or c.get("v") or 0.0)
            t_sec = int(c.get("time") or c.get("t") or int(time.time()))
            recent_trades.append(
                {
                    "price": round(c_close, dec),
                    "amount": round(c_vol, 2),
                    "side": "buy" if c_close >= c_open else "sell",
                    "time": _fmt_hhmmss(t_sec * 1000),
                    "ts_ms": t_sec * 1000,
                }
            )

        q_ms = int(quote_time_ms if quote_time_ms is not None else int(time.time() * 1000))
        if feed_source != "offline_reference" and last > 0 and (not recent_trades or q_ms > int(recent_trades[0].get("ts_ms") or 0) + 1000):
            ref_prev = float(recent_trades[0]["price"]) if recent_trades else regular_close
            recent_trades.insert(
                0,
                {
                    "price": round(last, dec),
                    "amount": round(max(0.0, last_size), 2),
                    "side": "buy" if last >= (ref_prev or last) else "sell",
                    "time": _fmt_hhmmss(q_ms),
                    "ts_ms": q_ms,
                },
            )
            recent_trades = recent_trades[:16]
        reg_px = round(regular_close, dec) if regular_close > 0 else round(last, dec)
        return {
            "symbol": symbol,
            "display_symbol": _display_pair(symbol, market),
            "market": market,
            "feed_source": feed_source,
            "depth_mode": "l1_nbbo",
            "tape_mode": "bar_tape_1m" if recent_trades else "offline",
            "market_session": market_session,
            "security_status": security_status,
            "exchange": exchange,
            "healthy": feed_source != "offline_reference",
            "bid": round(bid, dec),
            "ask": round(ask, dec),
            "bid_size": round(max(0.0, bid_size), 4),
            "ask_size": round(max(0.0, ask_size), 4),
            "last_size": round(max(0.0, last_size), 4),
            "mid_price": mid,
            "last_price": round(last, dec),
            "regular_close": reg_px,
            "regular_pct": round(regular_pct, 2),
            "day_stats": dict(day_stats or {}),
            "spread_bps": spread_bps,
            "price_decimals": dec,
            "qty_decimals": 0 if market == "tradfi" else _qty_decimals(mid, market),
            "asks": [ask_row],
            "bids": [bid_row],
            "recent_trades": recent_trades,
            "quote_time_ms": q_ms,
            "quote_time_str": _fmt_hhmmss(q_ms),
            "updated_at": _utc_now().isoformat(),
        }

    def get_tail_candles(
        self,
        market: str,
        symbol: str,
        interval: str = "1m",
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        clean_iv = str(interval or "1m").strip().lower()
        if clean_iv not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
            clean_iv = "1m"
        try:
            k_res = fetch_market_klines(
                market=m,
                symbol=sym,
                interval=clean_iv,
                limit=max(2, min(int(limit), 12)),
            )
            return list(k_res.get("candles") or [])
        except Exception:
            return []

    # ---------- 全市场标的搜索（美股任意个股/ETF + 加密全站币对） ----------

    def _get_crypto_spot_universe(self) -> list[str]:
        now_m = time.monotonic()
        with self._lock:
            if self._crypto_universe_cache and (now_m - self._crypto_universe_cache[0]) < 1800.0:
                return list(self._crypto_universe_cache[1])
        syms: list[str] = []
        for base in ("https://data-api.binance.vision", "https://api.binance.com"):
            try:
                url = f"{base}/api/v3/exchangeInfo?permissions=SPOT"
                raw = json.loads(self._http_get(url, 3.0).decode("utf-8"))
                for s in raw.get("symbols") or []:
                    if s.get("status") == "TRADING" and s.get("quoteAsset") == "USDT":
                        code = str(s.get("symbol") or "").upper()
                        if code and code.isalnum():
                            syms.append(code)
                if syms:
                    break
            except Exception:
                continue
        if not syms:
            syms = list(
                dict.fromkeys(
                    list(CRYPTO_TERMINAL_SYMBOLS)
                    + [
                        "PEPEUSDT",
                        "WIFUSDT",
                        "TONUSDT",
                        "SUIUSDT",
                        "ADAUSDT",
                        "DOTUSDT",
                        "LTCUSDT",
                        "BCHUSDT",
                        "UNIUSDT",
                        "ATOMUSDT",
                        "NEARUSDT",
                        "APTUSDT",
                        "ARBUSDT",
                        "OPUSDT",
                        "INJUSDT",
                        "AAVEUSDT",
                        "MKRUSDT",
                        "RENDERUSDT",
                        "FETUSDT",
                        "FILUSDT",
                        "TRXUSDT",
                        "SHIBUSDT",
                        "BONKUSDT",
                        "FLOKIUSDT",
                        "TAOUSDT",
                        "ENAUSDT",
                        "ONDOUSDT",
                        "PENDLEUSDT",
                        "JUPUSDT",
                        "WLDUSDT",
                        "SEIUSDT",
                        "TIAUSDT",
                        "STXUSDT",
                        "ICPUSDT",
                        "ETCUSDT",
                        "XLMUSDT",
                        "HBARUSDT",
                        "ALGOUSDT",
                        "VETUSDT",
                        "SANDUSDT",
                        "MANAUSDT",
                        "GRTUSDT",
                    ]
                )
            )
        else:
            # 将主流龙头排在最前面
            head = [s for s in CRYPTO_TERMINAL_SYMBOLS if s in set(syms)]
            rest = [s for s in syms if s not in set(head)]
            syms = head + rest
        with self._lock:
            self._crypto_universe_cache = (time.monotonic(), syms)
        return list(syms)

    def _search_tradfi_remote(self, q: str) -> list[dict[str, Any]]:
        key = q.strip().lower()
        if len(key) < 1:
            return []
        now_m = time.monotonic()
        with self._lock:
            cached = self._tradfi_search_cache.get(key)
            if cached and (now_m - cached[0]) < 300.0:
                return list(cached[1])
        out: list[dict[str, Any]] = []
        try:
            url = f"https://query1.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(q)}&quotesCount=12&newsCount=0&enableFuzzyQuery=false"
            data = json.loads(self._http_get(url, 1.8).decode("utf-8"))
            for item in data.get("quotes") or []:
                qtype = str(item.get("quoteType") or "").upper()
                if qtype not in {"EQUITY", "ETF", "MUTUALFUND", "INDEX"}:
                    continue
                sym = str(item.get("symbol") or "").strip().upper()
                if not sym or len(sym) > 10 or ":" in sym or "=" in sym:
                    continue
                # 仅保留美股主市场代码（排除带国际市场后缀的 .HK/.T/.L 等）
                if "." in sym and not sym.endswith((".A", ".B")):
                    continue
                name = str(item.get("shortname") or item.get("longname") or "").strip()
                exch = str(item.get("exchDisp") or item.get("exchange") or "US").strip()
                out.append({"symbol": sym, "name": name, "exchange": exch, "type": qtype})
        except Exception:
            out = []
        with self._lock:
            self._tradfi_search_cache[key] = (time.monotonic(), out)
        return list(out)

    def search_symbols(self, *, market: str = "tradfi", query: str = "", limit: int = 18) -> list[dict[str, Any]]:
        m = _norm_market(market)
        q_raw = str(query or "").strip()
        q_up = q_raw.upper()
        q_low = q_raw.lower()
        cap = max(4, min(int(limit), 40))

        if m == "crypto":
            cn_map = {
                "BTCUSDT": "比特币 Bitcoin",
                "ETHUSDT": "以太坊 Ethereum",
                "SOLUSDT": "Solana 索拉纳",
                "BNBUSDT": "币安币 BNB",
                "XRPUSDT": "瑞波币 XRP",
                "DOGEUSDT": "狗狗币 Dogecoin",
                "AVAXUSDT": "雪崩协议 Avalanche",
                "LINKUSDT": "Chainlink 预言机",
                "SUIUSDT": "Sui",
                "ADAUSDT": "艾达币 Cardano",
                "PEPEUSDT": "佩佩蛙 Pepe",
                "WIFUSDT": "dogwifhat",
                "TONUSDT": "Toncoin",
                "ARBUSDT": "Arbitrum",
                "OPUSDT": "Optimism",
                "AAVEUSDT": "Aave",
                "UNIUSDT": "Uniswap",
                "SHIBUSDT": "柴犬币 Shiba",
                "TRXUSDT": "波场 TRON",
                "LTCUSDT": "莱特币 Litecoin",
                "NEARUSDT": "NEAR Protocol",
            }
            uni = self._get_crypto_spot_universe()
            scored: list[tuple[int, dict[str, Any]]] = []
            seen: set[str] = set()
            for sym in uni:
                base = _base_asset(sym, "crypto")
                name = cn_map.get(sym, f"{base} / USDT")
                if not q_raw:
                    score = 1
                else:
                    if sym == q_up or base == q_up:
                        score = 100
                    elif base.startswith(q_up) or sym.startswith(q_up):
                        score = 80
                    elif q_up in sym or q_low in name.lower():
                        score = 50
                    else:
                        continue
                seen.add(sym)
                scored.append((score, {"symbol": sym, "display": f"{base}/USDT", "name": name, "exchange": "BINANCE", "type": "SPOT"}))
            scored.sort(key=lambda x: (-x[0], len(x[1]["symbol"])))
            items = [x[1] for x in scored[:cap]]
            # 支持输入任意合法币种直接回车加载
            if q_raw and q_up.replace("/", "").replace("-", "").isalnum():
                cand = _norm_symbol(q_up.replace("/", "").replace("-", ""), "crypto")
                if cand and cand not in seen and len(cand) >= 4:
                    base_c = _base_asset(cand, "crypto")
                    items.append({"symbol": cand, "display": f"{base_c}/USDT", "name": "直接加载该币对", "exchange": "CUSTOM", "type": "SPOT", "custom": True})
            return items[:cap]

        # 美股全市场搜索：本地 170+ 中英文词典 + Yahoo 实时联想 + 任意美股代码直达
        try:
            from quant_system.dashboard.status_builder import SYMBOL_NAMES_CN as _CN_DICT
        except Exception:
            _CN_DICT = {}
        extra_tradfi = {
            "BABA": "阿里巴巴 Alibaba",
            "PDD": "拼多多 PDD Holdings",
            "JD": "京东 JD.com",
            "BIDU": "百度 Baidu",
            "NIO": "蔚来 NIO",
            "XPEV": "小鹏汽车 XPeng",
            "LI": "理想汽车 Li Auto",
            "MSTR": "微策略 Strategy (MicroStrategy)",
            "SMCI": "超微电脑 Super Micro",
            "SOXL": "3倍做多半导体 ETF",
            "SOXS": "3倍做空半导体 ETF",
            "TQQQ": "3倍做多纳指100 ETF",
            "SQQQ": "3倍做空纳指100 ETF",
            "UPRO": "3倍做多标普500 ETF",
            "VOO": "先锋标普500 ETF",
            "VTI": "先锋全美股市 ETF",
            "SCHD": "嘉信红利 ETF",
            "JEPI": "摩根收益 ETF",
            "HOOD": "Robinhood 券商",
            "SOFI": "SoFi 金融科技",
            "RKLB": "Rocket Lab 航天",
            "IONQ": "IonQ 量子计算",
            "HIMS": "Hims & Hers 医疗",
            "RIVN": "Rivian 电动车",
            "SNOW": "Snowflake 云数据",
            "DDOG": "Datadog 可观测性",
            "NET": "Cloudflare 边缘云",
            "SHOP": "Shopify 电商",
            "SQ": "Block 支付",
            "XYZ": "Block (XYZ)",
            "SPOT": "Spotify 音乐",
            "DKNG": "DraftKings",
            "U": "Unity Software",
            "RBLX": "Roblox",
            "ARM": "Arm Holdings",
            "TSM": "台积电 TSMC",
            "ASML": "阿斯麦 ASML",
            "PLTR": "帕兰提尔 Palantir",
            "COIN": "Coinbase 加密交易所",
            "NVDA": "英伟达 NVIDIA",
            "AAPL": "苹果 Apple",
            "MSFT": "微软 Microsoft",
            "TSLA": "特斯拉 Tesla",
            "AMZN": "亚马逊 Amazon",
            "META": "Meta Platforms",
            "GOOGL": "谷歌 Alphabet",
            "AVGO": "博通 Broadcom",
        }
        local_map: dict[str, str] = {}
        for k, v in _CN_DICT.items():
            ku = str(k).upper()
            if not ku.endswith(("USDT", "USDC", "BUSD")):
                local_map[ku] = str(v)
        local_map.update(extra_tradfi)

        scored_us: list[tuple[int, dict[str, Any]]] = []
        seen_us: set[str] = set()

        def _add_us(sym: str, name: str, exch: str, qtype: str, base_score: int) -> None:
            su = sym.upper()
            if su in seen_us:
                return
            seen_us.add(su)
            scored_us.append(
                (
                    base_score,
                    {
                        "symbol": su,
                        "display": f"{su} · US",
                        "name": name or local_map.get(su, "US Equity"),
                        "exchange": exch or "US",
                        "type": qtype or "EQUITY",
                    },
                )
            )

        if not q_raw:
            for idx, sym in enumerate(TRADFI_TERMINAL_SYMBOLS):
                _add_us(sym, local_map.get(sym, ""), "US", "EQUITY", 100 - idx)
            for sym in ("PLTR", "AMD", "GOOGL", "COIN", "MSTR", "TSM", "BABA"):
                _add_us(sym, local_map.get(sym, ""), "US", "EQUITY", 70)
            return [x[1] for x in scored_us[:cap]]

        for sym, cname in local_map.items():
            if sym == q_up:
                sc = 120
            elif sym.startswith(q_up):
                sc = 95
            elif q_up in sym:
                sc = 75
            elif q_low in cname.lower():
                sc = 85
            else:
                continue
            _add_us(sym, cname, "US", "EQUITY", sc)

        # 远端 Yahoo 全美股实时联想补全（涵盖数千只任意美股/ETF）
        for r_item in self._search_tradfi_remote(q_raw):
            rsym = r_item["symbol"]
            sc = 115 if rsym == q_up else (90 if rsym.startswith(q_up) else 65)
            _add_us(rsym, r_item.get("name", ""), r_item.get("exchange", "US"), r_item.get("type", "EQUITY"), sc)

        scored_us.sort(key=lambda x: (-x[0], len(x[1]["symbol"])))
        items_us = [x[1] for x in scored_us[:cap]]

        # 无论是否联网，支持任意合法 ASCII 美股代码（如 BRK-B / VRT / CEG）直接敲回车加载
        clean_ticker = q_up.replace(" ", "")
        if (
            clean_ticker
            and clean_ticker not in seen_us
            and 1 <= len(clean_ticker) <= 7
            and all((ch.isascii() and (ch.isalnum() or ch in ".-")) for ch in clean_ticker)
            and any(ch.isascii() and ch.isalpha() for ch in clean_ticker)
        ):
            items_us.append(
                {
                    "symbol": clean_ticker,
                    "display": f"{clean_ticker} · US",
                    "name": "直达查询该美股代码",
                    "exchange": "US",
                    "type": "EQUITY",
                    "custom": True,
                }
            )
        return items_us[:cap]

    def get_book_and_trades(self, market: str, symbol: str, *, force: bool = False) -> dict[str, Any]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        key = (m, sym)
        now_mono = time.monotonic()
        book: dict[str, Any] | None = None
        with self._lock:
            cached = self._book_cache.get(key)
            if not force and cached and (now_mono - cached[0]) < _BOOK_CACHE_TTL_SEC:
                book = dict(cached[1])
        if book is None:
            fetched = self._fetch_crypto_book_and_trades(sym) if m == "crypto" else self._fetch_tradfi_book_and_trades(sym)
            with self._lock:
                self._book_cache[key] = (time.monotonic(), dict(fetched))
            book = fetched

        # 每次盘口刷新自动驱动对应模拟盘限价单撮合检查
        quote = self._quote_from_book(book)
        if m == "crypto":
            self._crypto_paper.sync_quote(sym, quote)
        else:
            with self._lock:
                self._tradfi_paper.sync({sym: quote})
        return book

    def _quote_from_book(self, book: dict[str, Any]) -> Quote:
        return Quote(
            symbol=str(book["symbol"]),
            bid=float(book.get("bid", 0.0)),
            ask=float(book.get("ask", 0.0)),
            last=float(book.get("last_price", book.get("mid_price", 0.0))),
            timestamp=_utc_now(),
        )

    # ---------- 账户与安全门禁 ----------

    def _tradfi_paper_snapshot(self, symbol: str, mark_price: float) -> dict[str, Any]:
        with self._lock:
            cash_total = float(self._tradfi_paper.cash())
            avail_c = float(self._tradfi_paper.available_cash())
            locked_c = max(0.0, cash_total - avail_c)
            open_orders = self._tradfi_paper.open_orders()
            pos_map = self._tradfi_paper.positions()
            cur_pos = pos_map.get(symbol)
            cur_qty = float(cur_pos.quantity) if cur_pos else 0.0
            cur_avg = float(cur_pos.avg_price) if cur_pos else 0.0
            locked_q = sum(float(o.quantity) for o in open_orders if o.side == "SELL" and o.symbol == symbol)
            avail_q = max(0.0, cur_qty - locked_q)

            positions_list: list[dict[str, Any]] = []
            total_mv = 0.0
            for sym, p in pos_map.items():
                px = mark_price if sym == symbol and mark_price > 0 else float(p.avg_price)
                mv = round(float(p.quantity) * px, 4)
                upnl = round((px - float(p.avg_price)) * float(p.quantity), 4)
                upnl_pct = round(((px - float(p.avg_price)) / float(p.avg_price)) * 100.0, 2) if p.avg_price > 0 else 0.0
                total_mv += mv
                positions_list.append(
                    {
                        "symbol": sym,
                        "display_symbol": sym,
                        "quantity": round(float(p.quantity), 4),
                        "avg_price": round(float(p.avg_price), 4),
                        "mark_price": round(px, 4),
                        "market_value": mv,
                        "unrealized_pnl": upnl,
                        "unrealized_pnl_pct": upnl_pct,
                    }
                )

            equity = round(cash_total + total_mv, 4)
            init_cap = _DEFAULT_INITIAL_CASH
            orders_list = [
                {
                    "order_id": o.order_id,
                    "symbol": o.symbol,
                    "side": o.side,
                    "order_type": "LIMIT",
                    "quantity": round(float(o.quantity), 4),
                    "filled_quantity": round(float(o.filled_quantity), 4),
                    "limit_price": round(float(o.limit_price), 4),
                    "status": o.status,
                    "created_at": o.created_at.isoformat(),
                }
                for o in reversed(open_orders)
            ]
            fills_list = list(reversed(self._tradfi_paper.fills()[-40:]))
            return {
                "mode": "paper",
                "market": "tradfi",
                "quote_currency": "USD",
                "base_asset": symbol,
                "initial_capital": init_cap,
                "equity": equity,
                "total_pnl": round(equity - init_cap, 4),
                "total_pnl_pct": round(((equity - init_cap) / init_cap) * 100.0, 2) if init_cap > 0 else 0.0,
                "cash_total": round(cash_total, 4),
                "cash_available": round(avail_c, 4),
                "cash_locked": round(locked_c, 4),
                "position_qty": round(cur_qty, 4),
                "position_available": round(avail_q, 4),
                "position_locked": round(locked_q, 4),
                "position_avg_price": round(cur_avg, 4),
                "position_value": round(cur_qty * (mark_price if mark_price > 0 else cur_avg), 4),
                "fees_paid": round(float(self._tradfi_paper.fees_paid()), 4),
                "open_orders": orders_list,
                "positions": positions_list,
                "fills": fills_list,
            }

    def check_live_safety(
        self,
        *,
        market: str,
        notional_usd: float = 0.0,
        live_confirmed: bool = False,
        confirm_symbol: str = "",
        symbol: str = "",
    ) -> dict[str, Any]:
        """4 重实盘安全门禁检查（用于 UI 状态展示与下单前硬阻断）。"""
        cfg = load_runtime_config(self._runtime_config_path) if self._runtime_config_path else load_runtime_config()
        kill_active = self._kill_switch_path.exists()

        vault = self._security_vault
        if vault is None:
            vpath = default_vault_path(self._secrets_path) if self._secrets_path is not None else default_vault_path()
            vault = get_vault_for_path(vpath)
        v_st = vault.status() if vault is not None else {}
        if "unsealed" in v_st:
            vault_unsealed = bool(v_st.get("unsealed", False))
        else:
            vault_unsealed = bool(v_st.get("enrolled", False)) and (not bool(v_st.get("sealed", True)))

        norm_mkt = _norm_market(market)
        primary_cap_key = "futures_live_capital_cap_usd" if norm_mkt == "crypto" else "live_tradfi_capital_cap_usd"
        if isinstance(cfg, dict):
            raw_cap = cfg.get("live_max_order_usd") or cfg.get("max_single_order_usd") or cfg.get(primary_cap_key) or cfg.get("live_capital_usd")
        else:
            raw_cap = (
                getattr(cfg, "live_max_order_usd", None)
                or getattr(cfg, "max_single_order_usd", None)
                or getattr(cfg, primary_cap_key, None)
                or getattr(cfg, "live_capital_usd", None)
            )
        try:
            max_order_usd = float(raw_cap) if raw_cap is not None else 250.0
        except (TypeError, ValueError):
            max_order_usd = 250.0
        if max_order_usd <= 0:
            max_order_usd = 250.0

        reasons: list[str] = []
        reasons_en: list[str] = []
        gate_code = "OK"
        if kill_active:
            gate_code = "KILL_SWITCH_ACTIVE"
            reasons.append("紧急停止开关 (KILL SWITCH) 已激活，禁止一切实盘委托")
            reasons_en.append("KILL SWITCH is active. All live orders are blocked.")
        if not vault_unsealed:
            if gate_code == "OK":
                gate_code = "VAULT_SEALED"
            reasons.append("安全金库 (PrismVault) 尚未解封，请先前往「设置 → 安全金库」解封凭据")
            reasons_en.append("PrismVault is sealed. Please unseal credentials in Settings -> Security Vault.")
        if notional_usd > 0 and notional_usd > max_order_usd + 1e-6:
            if gate_code == "OK":
                gate_code = "MAX_ORDER_CAP_EXCEEDED"
            reasons.append(f"单笔金额 ${notional_usd:,.2f} 超出风控硬上限 ${max_order_usd:,.2f}")
            reasons_en.append(f"Order size ${notional_usd:,.2f} exceeds hard cap ${max_order_usd:,.2f}.")
        if symbol and (not live_confirmed or confirm_symbol.strip().upper() != symbol.strip().upper()):
            if gate_code == "OK":
                gate_code = "LIVE_CONFIRMATION_REQUIRED"
            reasons.append("实盘委托必须完成弹窗二次确认并核对标的代码")
            reasons_en.append("Live order requires 2-step confirmation with exact ticker match.")

        return {
            "can_trade_live": len(reasons) == 0,
            "gate_code": gate_code,
            "kill_switch_active": kill_active,
            "vault_unsealed": vault_unsealed,
            "vault_permanent": bool(v_st.get("never_expire", False) and not v_st.get("sealed", True)),
            "max_order_usd": max_order_usd,
            "reasons": reasons,
            "reasons_en": reasons_en,
            "market": market,
        }

    # ---------- 对外统一快照与指令 ----------

    def get_klines(
        self,
        *,
        market: str = "crypto",
        symbol: str = "BTCUSDT",
        interval: str = "1m",
        limit: int = 800,
        force: bool = False,
    ) -> dict[str, Any]:
        """独立高速 K 线接口（带 8 秒内存缓存，切周期时无需重拉盘口/逐笔/账户）。"""
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        clean_iv = str(interval or "1m").strip().lower()
        if clean_iv not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
            clean_iv = "1m"
        clean_limit = max(60, min(int(limit), 1000))
        cache_key = (m, sym, clean_iv, clean_limit)
        now = time.monotonic()
        if not force:
            with self._lock:
                hit = self._kline_cache.get(cache_key)
                if hit is not None and (now - hit[0]) < 8.0:
                    return dict(hit[1])
        try:
            payload = fetch_market_klines(
                market=m,
                symbol=sym,
                interval=clean_iv,
                limit=clean_limit,
                runtime_config_path=self._runtime_config_path,
                secrets_path=self._secrets_path,
                bypass_cache=force,
            )
        except Exception as err:  # noqa: BLE001
            payload = {"ok": False, "error": sanitize_text(str(err)), "candles": []}
        if payload.get("ok") and payload.get("candles"):
            with self._lock:
                if len(self._kline_cache) > 96:
                    self._kline_cache.clear()
                self._kline_cache[cache_key] = (time.monotonic(), dict(payload))
        return payload

    def get_snapshot(
        self,
        *,
        market: str = "crypto",
        symbol: str = "BTCUSDT",
        interval: str = "1m",
        mode: str = "paper",
        limit: int = 800,
    ) -> dict[str, Any]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        clean_mode = "live" if str(mode or "paper").strip().lower() == "live" else "paper"
        clean_iv = str(interval or "1m").strip().lower()
        if clean_iv not in {"1m", "5m", "15m", "30m", "1h", "4h", "1d"}:
            clean_iv = "1m"

        # 并行拉取实时盘口与 K 线，避免串行等待叠加延迟
        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f_book = pool.submit(self.get_book_and_trades, m, sym)
            f_klines = pool.submit(
                self.get_klines,
                market=m,
                symbol=sym,
                interval=clean_iv,
                limit=limit,
            )
            book = f_book.result()
            klines_payload = f_klines.result()
        mark_px = float(book.get("mid_price", 0.0))

        account = self._crypto_paper.snapshot(sym, mark_px) if m == "crypto" else self._tradfi_paper_snapshot(sym, mark_px)
        safety = self.check_live_safety(market=m)

        return {
            "ok": True,
            "market": m,
            "symbol": sym,
            "display_symbol": _display_pair(sym, m),
            "base_asset": _base_asset(sym, m),
            "quote_currency": "USDT" if m == "crypto" else "USD",
            "mode": clean_mode,
            "interval": clean_iv,
            "symbols": list(CRYPTO_TERMINAL_SYMBOLS if m == "crypto" else TRADFI_TERMINAL_SYMBOLS),
            "book": book,
            "klines": klines_payload,
            "account": account,
            "live_safety": safety,
            "updated_at": _utc_now().isoformat(),
        }

    @staticmethod
    def _parse_optional_positive_float(val: Any, label: str) -> tuple[float | None, str | None]:
        if val is None or (isinstance(val, str) and not val.strip()):
            return None, None
        if isinstance(val, bool):
            return None, f"{label}格式无效"
        try:
            f = float(val)
        except (TypeError, ValueError):
            return None, f"{label}格式无效"
        if not math.isfinite(f) or f <= 0:
            return None, f"{label}必须为大于 0 的有限数值"
        return f, None

    @staticmethod
    def _unsupported_execution_features(
        *,
        raw_type: str,
        norm_tif: str,
        post_only: bool,
        reduce_only: bool,
        stop_price: float | None,
        stop_loss_price: float | None,
        take_profit_price: float | None,
    ) -> list[str]:
        unsupported: list[str] = []
        if raw_type not in {"LIMIT", "MARKET"}:
            unsupported.append(f"order_type={raw_type}")
        if norm_tif != "GTC":
            unsupported.append(f"tif={norm_tif}")
        if post_only or raw_type == "POST_ONLY":
            unsupported.append("post_only")
        if reduce_only:
            unsupported.append("reduce_only")
        if stop_price is not None:
            unsupported.append("stop_price")
        if stop_loss_price is not None or take_profit_price is not None:
            unsupported.append("bracket_sl_tp")
        return unsupported

    def preview_order(
        self,
        *,
        market: str,
        symbol: str,
        side: str,
        order_type: str = "LIMIT",
        size_mode: str = "usd",
        amount: float = 0.0,
        limit_price: float | None = None,
        stop_price: float | None = None,
        tif: str = "GTC",
        post_only: bool = False,
        reduce_only: bool = False,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        mode: str = "paper",
    ) -> tuple[int, dict[str, Any]]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        clean_mode = "live" if str(mode or "paper").strip().lower() == "live" else "paper"
        norm_side = str(side or "BUY").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            return 400, {"ok": False, "code": "INVALID_SIDE", "error": f"无效的交易方向: {side}"}
        norm_type = str(order_type or "LIMIT").strip().upper()
        if norm_type not in {"LIMIT", "MARKET", "POST_ONLY", "STOP_LIMIT", "TWAP", "VWAP"}:
            return 400, {"ok": False, "code": "INVALID_ORDER_TYPE", "error": f"无效的订单类型: {order_type}"}
        norm_size_mode = str(size_mode or "usd").strip().lower()
        norm_tif = str(tif or "GTC").strip().upper()
        if norm_tif not in {"GTC", "IOC", "FOK", "DAY"}:
            norm_tif = "GTC"

        if isinstance(amount, bool):
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "下单金额/数量格式无效"}
        try:
            raw_amt = float(amount)
        except (TypeError, ValueError):
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "下单金额/数量格式无效"}
        if not math.isfinite(raw_amt) or raw_amt <= 0:
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "下单金额/数量必须大于 0"}

        parsed_limit, err = self._parse_optional_positive_float(limit_price, "限价价格")
        if err:
            return 400, {"ok": False, "code": "INVALID_LIMIT_PRICE", "error": err}
        parsed_stop, err = self._parse_optional_positive_float(stop_price, "触发止损价")
        if err:
            return 400, {"ok": False, "code": "INVALID_STOP_PRICE", "error": err}
        parsed_sl, err = self._parse_optional_positive_float(stop_loss_price, "止损价")
        if err:
            return 400, {"ok": False, "code": "INVALID_STOP_LOSS", "error": err}
        parsed_tp, err = self._parse_optional_positive_float(take_profit_price, "止盈价")
        if err:
            return 400, {"ok": False, "code": "INVALID_TAKE_PROFIT", "error": err}

        if clean_mode == "live" and norm_size_mode in {"nav_pct", "pct_nav", "risk_r", "risk_pct"}:
            return 400, {
                "ok": False,
                "code": "LIVE_EQUITY_SIZING_UNSUPPORTED",
                "error": "实盘模式禁止按模拟盘净值估算仓位占比/1R风险，请直接使用固定数量(asset)或名义金额(usd)。",
            }

        book = self.get_book_and_trades(m, sym, force=False)
        quote = self._quote_from_book(book)
        ref_px = parsed_limit if (parsed_limit is not None and norm_type in {"LIMIT", "POST_ONLY", "STOP_LIMIT"}) else (quote.ask if norm_side == "BUY" else quote.bid)
        if not math.isfinite(ref_px) or ref_px <= 0:
            ref_px = quote.mid
        if not math.isfinite(ref_px) or ref_px <= 0:
            return 400, {"ok": False, "code": "INVALID_REFERENCE_PRICE", "error": "无法获取有效市场参考价"}

        acct = self._crypto_paper.snapshot(sym, float(book.get("mid_price", ref_px))) if m == "crypto" else self._tradfi_paper_snapshot(sym, float(book.get("mid_price", ref_px)))
        equity = max(1.0, float(acct.get("equity", 10000.0) or 10000.0))

        if norm_size_mode in {"usd", "usdt", "notional"}:
            notional_usd = raw_amt
            qty = notional_usd / ref_px
        elif norm_size_mode in {"nav_pct", "pct_nav"}:
            notional_usd = equity * (min(100.0, raw_amt) / 100.0)
            qty = notional_usd / ref_px
        elif norm_size_mode in {"risk_r", "risk_pct"}:
            stop_dist_pct = 0.02
            if parsed_sl is not None:
                stop_dist_pct = max(0.0025, abs(ref_px - parsed_sl) / ref_px)
            risk_usd = equity * (min(10.0, raw_amt) / 100.0)
            notional_usd = min(equity, risk_usd / stop_dist_pct)
            qty = notional_usd / ref_px
        else:
            qty = raw_amt
            notional_usd = qty * ref_px

        qty = round(qty, 6 if m == "crypto" else 4)
        spread_bps = float(book.get("spread_bps") or 0.0)
        if spread_bps <= 0 and quote.mid > 0 and quote.ask > quote.bid:
            spread_bps = ((quote.ask - quote.bid) / quote.mid) * 10000.0

        unsupported = self._unsupported_execution_features(
            raw_type=norm_type,
            norm_tif=norm_tif,
            post_only=bool(post_only),
            reduce_only=bool(reduce_only),
            stop_price=parsed_stop,
            stop_loss_price=parsed_sl,
            take_profit_price=parsed_tp,
        )

        is_maker = norm_type == "LIMIT" and not post_only
        impact_bps = 0.0 if is_maker else round(min(45.0, (spread_bps * 0.5) + math.sqrt(max(1.0, notional_usd) / 50000.0) * 1.8), 2)
        fee_bps = (2.0 if is_maker else 5.0) if m == "crypto" else 0.3
        est_fee_usd = round(notional_usd * fee_bps / 10000.0, 4)
        eff_px = ref_px * (1.0 + (impact_bps / 10000.0) * (1.0 if norm_side == "BUY" else -1.0))
        conc_pct = round((notional_usd / equity) * 100.0, 2)

        warnings: list[str] = []
        fat_finger = False
        if unsupported:
            warnings.append(f"当前交易引擎尚未实装以下执行特性，提交将被 Fail-Closed 拦截: {', '.join(unsupported)}")
        if conc_pct >= 35.0:
            warnings.append(f"单笔集中度偏高 ({conc_pct:.1f}% NAV)")
        if conc_pct >= 65.0:
            fat_finger = True
            warnings.append("触发 Fat-Finger 集中度警戒 (>65% NAV)")
        if spread_bps >= 25.0:
            warnings.append(f"当前点差偏宽 ({spread_bps:.1f} bps)，建议改用限价单 (LIMIT)")

        return 200, {
            "ok": True,
            "mode": clean_mode,
            "executable": len(unsupported) == 0,
            "unsupported_features": unsupported,
            "market": m,
            "symbol": sym,
            "side": norm_side,
            "order_type": norm_type,
            "tif": norm_tif,
            "post_only": bool(post_only or norm_type == "POST_ONLY"),
            "reduce_only": bool(reduce_only),
            "size_mode": norm_size_mode,
            "qty": qty,
            "ref_price": round(ref_px, 6),
            "effective_price": round(eff_px, 6),
            "notional_usd": round(notional_usd, 2),
            "spread_bps": round(spread_bps, 2),
            "est_impact_bps": impact_bps,
            "est_fee_usd": est_fee_usd,
            "post_trade_concentration_pct": conc_pct,
            "fat_finger_blocked": fat_finger,
            "warnings": warnings,
        }

    def submit_order(
        self,
        *,
        market: str,
        symbol: str,
        side: str,
        order_type: str = "LIMIT",
        size_mode: str = "asset",
        amount: float = 0.0,
        limit_price: float | None = None,
        stop_price: float | None = None,
        tif: str = "GTC",
        post_only: bool = False,
        reduce_only: bool = False,
        stop_loss_price: float | None = None,
        take_profit_price: float | None = None,
        mode: str = "paper",
        live_confirmed: bool = False,
        confirm_symbol: str = "",
        fast_order: bool = False,
    ) -> tuple[int, dict[str, Any]]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        clean_mode = "live" if str(mode or "paper").strip().lower() == "live" else "paper"
        norm_side = str(side or "BUY").strip().upper()
        raw_type = str(order_type or "LIMIT").strip().upper()
        norm_size_mode = str(size_mode or "asset").strip().lower()
        norm_tif = str(tif or "GTC").strip().upper()
        if norm_tif not in {"GTC", "IOC", "FOK", "DAY"}:
            return 400, {"ok": False, "code": "INVALID_TIF", "error": f"无效的有效期指令 (TIF): {tif}"}

        if norm_side not in {"BUY", "SELL"}:
            return 400, {"ok": False, "code": "INVALID_SIDE", "error": f"无效的交易方向: {side}"}
        if raw_type not in {"LIMIT", "MARKET", "POST_ONLY", "STOP_LIMIT", "TWAP", "VWAP"}:
            return 400, {"ok": False, "code": "INVALID_ORDER_TYPE", "error": f"无效的订单类型: {order_type}"}

        parsed_stop, err = self._parse_optional_positive_float(stop_price, "触发止损价")
        if err:
            return 400, {"ok": False, "code": "INVALID_STOP_PRICE", "error": err}
        parsed_sl, err = self._parse_optional_positive_float(stop_loss_price, "止损价")
        if err:
            return 400, {"ok": False, "code": "INVALID_STOP_LOSS", "error": err}
        parsed_tp, err = self._parse_optional_positive_float(take_profit_price, "止盈价")
        if err:
            return 400, {"ok": False, "code": "INVALID_TAKE_PROFIT", "error": err}

        unsupported = self._unsupported_execution_features(
            raw_type=raw_type,
            norm_tif=norm_tif,
            post_only=bool(post_only),
            reduce_only=bool(reduce_only),
            stop_price=parsed_stop,
            stop_loss_price=parsed_sl,
            take_profit_price=parsed_tp,
        )
        if unsupported:
            return 400, {
                "ok": False,
                "code": "UNSUPPORTED_EXECUTION_FEATURE",
                "unsupported_features": unsupported,
                "error": (
                    "下单已拒绝（Fail-Closed）：当前终端撮合与券商通道仅真实支持普通 LIMIT / MARKET（GTC），"
                    f"禁止把 {', '.join(unsupported)} 静默降级为普通限价/市价裸单或伪造回填保护单。"
                ),
            }
        norm_type = raw_type
        if isinstance(amount, bool):
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "下单数量/金额格式无效"}
        try:
            raw_amt = float(amount)
        except (TypeError, ValueError):
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "下单数量/金额格式无效"}
        if not math.isfinite(raw_amt) or raw_amt <= 0:
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "下单数量/金额必须大于 0"}

        parsed_limit_price, err = self._parse_optional_positive_float(limit_price, "限价价格")
        if err:
            return 400, {"ok": False, "code": "INVALID_LIMIT_PRICE", "error": err}

        if clean_mode == "live" and norm_size_mode in {"nav_pct", "pct_nav", "risk_r", "risk_pct"}:
            return 400, {
                "ok": False,
                "code": "LIVE_EQUITY_SIZING_UNSUPPORTED",
                "error": "实盘模式禁止按模拟盘净值估算仓位占比/1R风险，请使用固定数量(asset)或名义金额(usd)。",
            }

        book = self.get_book_and_trades(m, sym, force=True)
        quote = self._quote_from_book(book)
        ref_px = parsed_limit_price if (norm_type == "LIMIT" and parsed_limit_price is not None) else (quote.ask if norm_side == "BUY" else quote.bid)
        if not math.isfinite(ref_px) or ref_px <= 0:
            ref_px = quote.mid
        if not math.isfinite(ref_px) or ref_px <= 0:
            return 400, {"ok": False, "code": "INVALID_REFERENCE_PRICE", "error": "无法获取有效参考价格"}

        if norm_size_mode in {"usd", "usdt", "notional"}:
            qty = raw_amt / ref_px
            notional_usd = raw_amt
        elif norm_size_mode in {"nav_pct", "pct_nav"}:
            acct0 = (
                self._crypto_paper.snapshot(sym, float(book.get("mid_price", ref_px))) if m == "crypto" else self._tradfi_paper_snapshot(sym, float(book.get("mid_price", ref_px)))
            )
            eq0 = max(1.0, float(acct0.get("equity", 10000.0) or 10000.0))
            notional_usd = eq0 * (min(100.0, raw_amt) / 100.0)
            qty = notional_usd / ref_px
        elif norm_size_mode in {"risk_r", "risk_pct"}:
            acct0 = (
                self._crypto_paper.snapshot(sym, float(book.get("mid_price", ref_px))) if m == "crypto" else self._tradfi_paper_snapshot(sym, float(book.get("mid_price", ref_px)))
            )
            eq0 = max(1.0, float(acct0.get("equity", 10000.0) or 10000.0))
            stop_dist = 0.02
            notional_usd = min(eq0, (eq0 * (min(10.0, raw_amt) / 100.0)) / stop_dist)
            qty = notional_usd / ref_px
        else:
            qty = raw_amt
            notional_usd = qty * ref_px

        qty = round(qty, 6 if m == "crypto" else 4)
        if not math.isfinite(qty) or qty <= 0:
            return 400, {"ok": False, "code": "INVALID_QUANTITY", "error": "换算后的委托数量过小"}

        if clean_mode == "live":
            # 行情来源硬门禁：实盘委托绝不能以离线参考价/降级兜底/第三方代理报价定价。
            # （feed_source 为 offline_reference / *_fallback / yahoo_l1_proxy 时均不可用于实盘定价）
            feed_src = str(book.get("feed_source") or "").strip().lower()
            untrusted_feed = (
                (not feed_src) or ("offline" in feed_src) or ("fallback" in feed_src) or ("proxy" in feed_src) or (m == "tradfi" and not feed_src.startswith(("schwab", "ibkr")))
            )
            if untrusted_feed:
                return 409, {
                    "ok": False,
                    "code": "QUOTE_SOURCE_UNTRUSTED",
                    "error": (f"实盘下单已拒绝：当前行情来自离线参考/降级兜底/第三方代理源（feed_source={feed_src or 'unknown'}），实盘定价必须使用券商实时行情。"),
                }
            safety = self.check_live_safety(
                market=m,
                notional_usd=notional_usd,
                live_confirmed=live_confirmed,
                confirm_symbol=confirm_symbol,
                symbol=sym,
            )
            if not safety["can_trade_live"]:
                return 403, {
                    "ok": False,
                    "code": safety["gate_code"],
                    "error": "；".join(safety["reasons"]),
                    "live_safety": safety,
                }
            # 实盘安全桥接：仅在全部 4 道门禁通过后才路由至真实券商
            try:
                live_res = self._dispatch_live_order(
                    market=m,
                    symbol=sym,
                    side=norm_side,
                    order_type=norm_type,
                    qty=qty,
                    limit_price=ref_px,
                )
                try:
                    TamperEvidentAuditChain().append(
                        "TERMINAL_LIVE_ORDER",
                        {
                            "market": m,
                            "symbol": sym,
                            "side": norm_side,
                            "order_type": norm_type,
                            "qty": qty,
                            "price": ref_px,
                            "feed_source": feed_src,
                            "fast_order": bool(fast_order),
                            "order_id": live_res.get("order_id", ""),
                        },
                    )
                except Exception:
                    pass
                return 200, {"ok": True, "mode": "live", "result": live_res, "book": book}
            except Exception as err:  # noqa: BLE001
                return 502, {"ok": False, "error": sanitize_text(f"实盘下单通道拒绝: {err}")}

        # 模拟盘执行
        try:
            if m == "crypto":
                res = self._crypto_paper.submit_order(
                    symbol=sym,
                    side=norm_side,
                    order_type=norm_type,
                    quantity=qty,
                    limit_price=ref_px,
                    quote=quote,
                )
                acct = self._crypto_paper.snapshot(sym, float(book.get("mid_price", ref_px)))
            else:
                with self._lock:
                    exec_limit = (
                        round(quote.ask * 1.005, 2)
                        if (norm_type == "MARKET" and norm_side == "BUY")
                        else (round(max(0.01, quote.bid * 0.995), 2) if (norm_type == "MARKET" and norm_side == "SELL") else round(ref_px, 2))
                    )
                    oid = self._tradfi_paper.submit_limit(sym, norm_side, qty, exec_limit)
                    self._tradfi_paper.sync({sym: quote})
                    still_open = any(o.order_id == oid for o in self._tradfi_paper.open_orders())
                    res = {
                        "status": "OPEN" if still_open else "FILLED",
                        "order_id": oid,
                        "limit_price": exec_limit,
                    }
                acct = self._tradfi_paper_snapshot(sym, float(book.get("mid_price", ref_px)))
            if isinstance(res, dict):
                res.setdefault("requested_order_type", norm_type)
                res.setdefault("tif", norm_tif)
            return 200, {
                "ok": True,
                "mode": "paper",
                "market": m,
                "symbol": sym,
                "result": res,
                "account": acct,
                "book": book,
            }
        except BrokerError as err:
            return 400, {"ok": False, "error": str(err)}

    def _dispatch_live_order(
        self,
        *,
        market: str,
        symbol: str,
        side: str,
        order_type: str,
        qty: float,
        limit_price: float,
    ) -> dict[str, Any]:
        if market == "tradfi":
            from quant_system.broker.live_broker import LiveBroker
            from quant_system.broker.schwab_client import SchwabClient

            ledger_path = self._live_ledger_path
            if self._live_broker_factory is not None:
                broker = self._live_broker_factory(ledger_path)
            else:
                broker = LiveBroker(SchwabClient(), ledger_path=ledger_path)
            exec_price = round(limit_price, 4) if limit_price < 1.0 else round(limit_price, 2)
            oid = broker.submit_limit(symbol, side, qty, exec_price)
            return {
                "order_id": oid,
                "venue": "schwab",
                "status": "SUBMITTED",
                "ledger_path": str(ledger_path),
            }
        raise RuntimeError("加密现货实盘终端通道尚未绑定独立实盘密钥，请使用模拟盘或前往加密合约面板执行")

    def cancel_order(self, *, market: str, symbol: str, order_id: str, mode: str = "paper") -> tuple[int, dict[str, Any]]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        oid = str(order_id or "").strip()
        if not oid:
            return 400, {"ok": False, "error": "缺少 order_id"}
        if str(mode or "paper").lower() == "live":
            return 403, {"ok": False, "error": "实盘撤单请通过券商门禁接口执行"}

        book = self.get_book_and_trades(m, sym)
        mark_px = float(book.get("mid_price", 0.0))
        if m == "crypto":
            ok = self._crypto_paper.cancel(oid)
            if not ok:
                return 404, {"ok": False, "error": f"未找到未成交挂单 {oid}"}
            acct = self._crypto_paper.snapshot(sym, mark_px)
        else:
            with self._lock:
                before = len(self._tradfi_paper.open_orders())
                self._tradfi_paper.cancel(oid)
                after = len(self._tradfi_paper.open_orders())
                if before == after:
                    return 404, {"ok": False, "error": f"未找到未成交挂单 {oid}"}
            acct = self._tradfi_paper_snapshot(sym, mark_px)
        return 200, {"ok": True, "order_id": oid, "account": acct}

    def flatten_position(self, *, market: str, symbol: str, mode: str = "paper") -> tuple[int, dict[str, Any]]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        if str(mode or "paper").lower() == "live":
            return 403, {"ok": False, "error": "实盘一键平仓需显式走实盘二次确认下单"}

        book = self.get_book_and_trades(m, sym, force=True)
        mark_px = float(book.get("mid_price", 0.0))
        acct = self._crypto_paper.snapshot(sym, mark_px) if m == "crypto" else self._tradfi_paper_snapshot(sym, mark_px)

        # 先撤销该标的未成交卖单以释放可平数量
        for o in list(acct.get("open_orders") or []):
            if o.get("symbol") == sym and o.get("side") == "SELL":
                self.cancel_order(market=m, symbol=sym, order_id=str(o.get("order_id", "")), mode="paper")

        acct = self._crypto_paper.snapshot(sym, mark_px) if m == "crypto" else self._tradfi_paper_snapshot(sym, mark_px)
        qty = float(acct.get("position_available", 0.0))
        if qty <= 1e-8:
            return 400, {"ok": False, "error": f"当前没有可平仓的 {sym} 持仓"}
        return self.submit_order(
            market=m,
            symbol=sym,
            side="SELL",
            order_type="MARKET",
            size_mode="asset",
            amount=qty,
            mode="paper",
        )

    def reset_paper(self, *, market: str, symbol: str) -> tuple[int, dict[str, Any]]:
        m = _norm_market(market)
        sym = _norm_symbol(symbol, m)
        book = self.get_book_and_trades(m, sym)
        mark_px = float(book.get("mid_price", 0.0))
        if m == "crypto":
            self._crypto_paper.reset()
            acct = self._crypto_paper.snapshot(sym, mark_px)
        else:
            with self._lock:
                if self._tradfi_ledger_path.is_file():
                    self._tradfi_ledger_path.unlink(missing_ok=True)
                self._tradfi_paper = PaperBroker(
                    self._tradfi_ledger_path,
                    initial_capital=_DEFAULT_INITIAL_CASH,
                    fee_bps=_TRADFI_FEE_BPS,
                )
            acct = self._tradfi_paper_snapshot(sym, mark_px)
        return 200, {"ok": True, "market": m, "account": acct}


_DEFAULT_SERVICE: TradingTerminalService | None = None
_SERVICE_LOCK = threading.Lock()


def default_terminal_service(
    *,
    runtime_dir: Path | None = None,
    kill_switch_path: Path | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    live_ledger_path: Path | None = None,
) -> TradingTerminalService:
    if any(p is not None for p in (runtime_dir, kill_switch_path, runtime_config_path, secrets_path, live_ledger_path)):
        return TradingTerminalService(
            runtime_dir=runtime_dir,
            kill_switch_path=kill_switch_path,
            runtime_config_path=runtime_config_path,
            secrets_path=secrets_path,
            live_ledger_path=live_ledger_path,
        )
    global _DEFAULT_SERVICE
    with _SERVICE_LOCK:
        if _DEFAULT_SERVICE is None:
            _DEFAULT_SERVICE = TradingTerminalService()
        return _DEFAULT_SERVICE
