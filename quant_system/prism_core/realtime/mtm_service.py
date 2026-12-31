"""PrismQuant 双域 1 秒级实时盯市引擎（Crypto 1s WS + TradFi Schwab/IBKR/美股实时报价）。

核心职责：
1. 加密域（Binance / Bybit / OKX）：将 1s WebSocket 实时标记价/盘口价按与 ConvexityExecutionFSM
   100% 数学一致的逐仓永续公式实时叠加到持仓、账户净值、收益率与行情评分矩阵上；
2. 传统金融域（Schwab / IBKR / 美股）：后台独立高频拉取当前持仓与关注池实时成交价（优先复用
   券商实时接口，未授权时无缝降级至免密钥公开美股实时源），按秒级重算持仓市值、浮动盈亏与总净值；
3. 严守只读估值边界：绝不抢写交易引擎账本锁，同时为 /api/realtime/mtm、/api/crypto/omni 与
   /api/status 提供毫秒级统一实时盯市快照，杜绝全量轮询与 1s 增量刷新的价格回跳。
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
from datetime import datetime, timezone
from typing import Any, Callable, Sequence

from quant_system.security.host_sentinel import HostSecuritySentinel

_logger = logging.getLogger(__name__)
_LAST_MARKET_SESSION_DIAG: dict[str, Any] = {"ok": True, "error": "", "updated_utc": ""}

# re-exports restored after lint autofix

DEFAULT_TRADFI_WATCH_SYMBOLS: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "DIA",
    "$COMPX",
    "$SPX",
    "$DJI",
    "XLK",
    "SMH",
    "XLF",
    "XLV",
    "XLY",
    "XLC",
    "XLI",
    "XLE",
    "XLP",
    "XLU",
    "XLB",
    "XLRE",
    "GLD",
    "TLT",
    "NVDA",
    "AAPL",
    "MSFT",
    "TSLA",
    "AMZN",
    "META",
    "GOOGL",
    "AMD",
    "AVGO",
    "MU",
    "PLTR",
    "COIN",
    "ORCL",
    "NFLX",
    "JPM",
    "V",
    "LLY",
    "BRK-B",
)

_YAHOO_SYMBOL_ALIAS: dict[str, str] = {
    "$COMPX": "^IXIC",
    "$SPX": "^GSPC",
    "$DJI": "^DJI",
}

_US_INDEX_SPECS: tuple[tuple[str, str, str, str, str, str], ...] = (
    ("nasdaq", "纳斯达克综合指数", "NASDAQ Composite", "$COMPX", "^IXIC", "QQQ"),
    ("sp500", "标普 500 指数", "S&P 500 Index", "$SPX", "^GSPC", "SPY"),
    ("dow", "道琼斯工业指数", "Dow Jones Industrial", "$DJI", "^DJI", "DIA"),
)

_US_SECTOR_SPECS: tuple[tuple[str, str, str, str], ...] = (
    ("XLK", "科技", "Technology", "sec_xlk"),
    ("SMH", "半导体", "Semiconductors", "sec_smh"),
    ("XLF", "金融", "Financials", "sec_xlf"),
    ("XLV", "医疗保健", "Health Care", "sec_xlv"),
    ("XLY", "可选消费", "Cons. Discret.", "sec_xly"),
    ("XLC", "通信服务", "Comm. Services", "sec_xlc"),
    ("XLI", "工业", "Industrials", "sec_xli"),
    ("XLE", "能源", "Energy", "sec_xle"),
    ("XLP", "必选消费", "Cons. Staples", "sec_xlp"),
    ("XLU", "公用事业", "Utilities", "sec_xlu"),
    ("XLB", "原材料", "Materials", "sec_xlb"),
    ("XLRE", "房地产", "Real Estate", "sec_xlre"),
)


def _safe_pos_float(val: Any) -> float:
    try:
        f = float(val)
    except (TypeError, ValueError):
        return 0.0
    return f if (math.isfinite(f) and f > 0.0) else 0.0


def extract_live_crypto_marks(
    ws_ticks: dict[str, Any] | None,
    *,
    max_age_ms: float = 30_000.0,
    now_ms: float | None = None,
) -> dict[str, dict[str, float]]:
    """从 WS 快照提取每个合约的最新有效价格、基差与毫秒时间戳（自动剔除断流过期的僵尸报价）。"""
    out: dict[str, dict[str, float]] = {}
    if not isinstance(ws_ticks, dict):
        return out
    ref_ms = float(now_ms) if now_ms is not None else (time.time() * 1000.0)
    for raw_sym, tick in ws_ticks.items():
        if not isinstance(tick, dict):
            continue
        sym = str(raw_sym or tick.get("symbol") or "").strip().upper()
        if not sym:
            continue
        upd_ms = float(tick.get("last_update_ms") or 0.0)
        if upd_ms > 0.0 and (ref_ms - upd_ms) > max_age_ms:
            continue
        mark = _safe_pos_float(tick.get("mark_price"))
        mid = _safe_pos_float(tick.get("mid"))
        last = _safe_pos_float(tick.get("last_price"))
        bid = _safe_pos_float(tick.get("bid"))
        ask = _safe_pos_float(tick.get("ask"))
        if mid <= 0.0 and bid > 0.0 and ask > 0.0:
            mid = 0.5 * (bid + ask)
        # 优先取 500ms 实时盘口中间价 mid（真正亚秒级跳动）；无盘口时回退 mark_price / last_price
        eff_mark = mid if mid > 0.0 else (mark if mark > 0.0 else last)
        if eff_mark <= 0.0:
            continue
        eff_last = last if last > 0.0 else (mid if mid > 0.0 else eff_mark)
        index_px = _safe_pos_float(tick.get("index_price"))
        basis_bps = ((eff_mark - index_px) / index_px * 10000.0) if index_px > 0.0 else 0.0
        out[sym] = {
            "mark_price": eff_mark,
            "last_price": eff_last,
            "mid": mid if mid > 0.0 else eff_mark,
            "index_price": index_px,
            "basis_bps": round(basis_bps, 2),
            "last_update_ms": float(tick.get("last_update_ms") or 0.0),
        }
    return out


def overlay_crypto_realtime_mtm(
    ax_state: dict[str, Any] | None,
    f_ledger: dict[str, Any] | None,
    scan_data: dict[str, Any] | None,
    ws_ticks: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None, dict[str, Any]]:
    """将 1s WS 实时价格叠加重算到 Alpha-X 持仓、账本净值与衍生品评分矩阵上。"""
    live_marks = extract_live_crypto_marks(ws_ticks)
    ax_out = deepcopy(ax_state) if isinstance(ax_state, dict) else None
    lg_out = deepcopy(f_ledger) if isinstance(f_ledger, dict) else None
    sc_out = deepcopy(scan_data) if isinstance(scan_data, dict) else None

    updated_symbols: list[str] = []
    pos_mtm_map: dict[str, dict[str, Any]] = {}

    if ax_out is not None:
        positions = ax_out.get("positions")
        if isinstance(positions, dict):
            total_upnl = 0.0
            used_margin = 0.0
            for sym, pos in positions.items():
                if not isinstance(pos, dict):
                    continue
                sym_u = str(sym).strip().upper()
                tick_info = live_marks.get(sym_u)
                entry = _safe_pos_float(pos.get("entry_price"))
                qty = _safe_pos_float(pos.get("quantity"))
                iso_m = max(1e-6, float(pos.get("isolated_margin_usd") or 0.0))
                side = str(pos.get("side") or "LONG").strip().upper()

                if tick_info is not None and entry > 0.0 and qty > 0.0:
                    px = tick_info["mark_price"]
                    raw_upnl = ((px - entry) * qty) if side == "LONG" else ((entry - px) * qty)
                    # 逐仓单仓最大浮亏不超过其独立保证金，防止极端跳空污染全局账户回撤
                    upnl = max(-iso_m, raw_upnl)
                    roe = upnl / iso_m * 100.0
                    pos["mark_price"] = round(px, 6)
                    pos["notional_usd"] = round(qty * px, 2)
                    pos["unrealized_pnl_usd"] = round(upnl, 4)
                    pos["roe_pct"] = round(roe, 2)
                    r_unit = _safe_pos_float(pos.get("r_unit_price"))
                    if r_unit > 0.0:
                        cur_r = ((px - entry) / r_unit) if side == "LONG" else ((entry - px) / r_unit)
                        pos["mfe_r"] = round(max(float(pos.get("mfe_r") or 0.0), max(0.0, cur_r)), 2)
                        pos["mae_r"] = round(max(float(pos.get("mae_r") or 0.0), max(0.0, -cur_r)), 2)
                    updated_symbols.append(sym_u)

                cur_upnl = float(pos.get("unrealized_pnl_usd") or 0.0)
                total_upnl += cur_upnl
                used_margin += float(pos.get("isolated_margin_usd") or 0.0)
                pos_mtm_map[sym_u] = {
                    "symbol": sym_u,
                    "side": side,
                    "entry_price": float(pos.get("entry_price") or 0.0),
                    "mark_price": float(pos.get("mark_price") or 0.0),
                    "notional_usd": float(pos.get("notional_usd") or 0.0),
                    "isolated_margin_usd": float(pos.get("isolated_margin_usd") or 0.0),
                    "unrealized_pnl_usd": round(cur_upnl, 4),
                    "roe_pct": float(pos.get("roe_pct") or 0.0),
                    "mfe_r": pos.get("mfe_r"),
                    "mae_r": pos.get("mae_r"),
                }

            wallet = float(ax_out.get("wallet_balance_usd") or 0.0)
            eq = max(0.0, wallet + total_upnl)
            peak = max(float(ax_out.get("peak_equity_usd") or eq), eq)
            ax_out["unrealized_pnl_usd"] = round(total_upnl, 4)
            ax_out["equity_usd"] = round(eq, 4)
            ax_out["peak_equity_usd"] = round(peak, 4)
            ax_out["available_balance_usd"] = round(max(0.0, wallet - used_margin), 4)
            if updated_symbols:
                ax_out["mtm_live_utc"] = datetime.now(timezone.utc).isoformat()

    if lg_out is not None and isinstance(lg_out.get("positions"), dict):
        lg_upnl = 0.0
        for sym, pos in lg_out["positions"].items():
            if not isinstance(pos, dict):
                continue
            sym_u = str(sym).strip().upper()
            tick_info = live_marks.get(sym_u)
            entry = _safe_pos_float(pos.get("entry_price"))
            qty = _safe_pos_float(pos.get("quantity"))
            side = str(pos.get("side") or "LONG").strip().upper()
            if tick_info is not None and entry > 0.0 and qty > 0.0:
                px = tick_info["mark_price"]
                upnl = ((px - entry) * qty) if side == "LONG" else ((entry - px) * qty)
                pos["mark_price"] = round(px, 6)
                pos["unrealized_pnl_usd"] = round(upnl, 4)
                iso_m = max(1e-6, float(pos.get("isolated_margin_usd") or 0.0))
                pos["roe_pct"] = round(upnl / iso_m * 100.0, 2)
            lg_upnl += float(pos.get("unrealized_pnl_usd") or 0.0)
        if "wallet_balance_usd" in lg_out:
            lg_out["unrealized_pnl_usd"] = round(lg_upnl, 4)
            lg_out["equity_usd"] = round(max(0.0, float(lg_out.get("wallet_balance_usd") or 0.0) + lg_upnl), 4)

    matrix_marks: dict[str, dict[str, float]] = {}
    if sc_out is not None and isinstance(sc_out.get("rows"), list):
        for row in sc_out["rows"]:
            if not isinstance(row, dict):
                continue
            sym_u = str(row.get("symbol") or "").strip().upper()
            tick_info = live_marks.get(sym_u)
            if tick_info is not None:
                row["mark_price"] = round(tick_info["mark_price"], 6)
                if tick_info.get("index_price", 0.0) > 0.0:
                    row["basis_bps"] = tick_info["basis_bps"]
                matrix_marks[sym_u] = {
                    "mark_price": row["mark_price"],
                    "basis_bps": float(row.get("basis_bps") or 0.0),
                }
    for sym_u, tick_info in live_marks.items():
        if sym_u not in matrix_marks:
            matrix_marks[sym_u] = {
                "mark_price": round(tick_info["mark_price"], 6),
                "basis_bps": tick_info["basis_bps"],
            }

    init_cap = float((ax_out or {}).get("initial_capital_usd") or (lg_out or {}).get("initial_capital_usd") or 10000.0)
    eq_usd = float((ax_out or {}).get("equity_usd") if ax_out and "equity_usd" in ax_out else (lg_out or {}).get("equity_usd") or init_cap)
    upnl_usd = float((ax_out or {}).get("unrealized_pnl_usd") if ax_out and "unrealized_pnl_usd" in ax_out else (lg_out or {}).get("unrealized_pnl_usd") or 0.0)
    avail_usd = float((ax_out or {}).get("available_balance_usd") if ax_out and "available_balance_usd" in ax_out else (lg_out or {}).get("available_balance_usd") or 0.0)
    ret_pct = ((eq_usd / init_cap) - 1.0) * 100.0 if init_cap > 1e-9 else 0.0

    summary = {
        "equity_usd": round(eq_usd, 4),
        "initial_capital_usd": round(init_cap, 2),
        "available_balance_usd": round(avail_usd, 4),
        "unrealized_pnl_usd": round(upnl_usd, 4),
        "return_pct": round(ret_pct, 2),
        "updated_positions": updated_symbols,
        "positions": pos_mtm_map,
        "marks": matrix_marks,
    }
    return ax_out, lg_out, sc_out, summary


def _fetch_yahoo_chart_price(symbol: str, *, timeout: float = 2.5) -> dict[str, Any] | None:
    """零密钥轻量抓取单只美股 Yahoo Finance 实时最新价（支持盘前/盘中/盘后及三大指数）。"""
    sym = str(symbol or "").strip().upper()
    if not sym:
        return None
    req_sym = _YAHOO_SYMBOL_ALIAS.get(sym, sym)
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(req_sym)}?interval=1m&range=1d&includePrePost=true"
    )
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismQuant/1.0",
            "Accept": "application/json",
        },
        method="GET",
    )
    ssl_ctx = HostSecuritySentinel.create_hardened_ssl_context(verify_cert=True)
    t0 = time.monotonic()
    try:
        from quant_system.venues.base import open_url_live
        with open_url_live(req, timeout=timeout, ssl_context=ssl_ctx) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001
        return None
    lat_ms = round((time.monotonic() - t0) * 1000.0, 1)
    try:
        result = (data.get("chart") or {}).get("result") or []
        if not result:
            return None
        meta = result[0].get("meta") or {}
        # 优先取盘中最新价；盘外若有最新 1m K 线收盘则取最鲜价
        px = _safe_pos_float(meta.get("regularMarketPrice"))
        price_time = meta.get("regularMarketTime")
        indicators = (result[0].get("indicators") or {}).get("quote") or []
        if indicators and isinstance(indicators[0], dict):
            closes = indicators[0].get("close") or []
            timestamps = result[0].get("timestamp") or []
            for index in range(len(closes) - 1, -1, -1):
                cv = _safe_pos_float(closes[index])
                if cv > 0.0:
                    px = cv
                    price_time = timestamps[index] if index < len(timestamps) else None
                    break
        if px <= 0.0:
            px = _safe_pos_float(meta.get("previousClose"))
            price_time = None
        if px <= 0.0:
            return None
        prev_close = _safe_pos_float(meta.get("chartPreviousClose") or meta.get("previousClose"))
        net_chg = (px - prev_close) if prev_close > 0.0 else 0.0
        chg_pct = ((px / prev_close) - 1.0) * 100.0 if prev_close > 0.0 else 0.0
        return {
            "symbol": sym,
            "price": round(px, 4),
            "bid": round(px, 4),
            "ask": round(px, 4),
            "prev_close": round(prev_close, 4),
            "net_change": round(net_chg, 4),
            "change_pct": round(chg_pct, 2),
            "latency_ms": lat_ms,
            "source": "public_us_live",
            "quote_time_ms": int(_safe_pos_float(price_time) * 1000),
            "updated_ms": int(time.time() * 1000),
        }
    except Exception:  # noqa: BLE001
        return None


def _quote_fresh(tick: dict, now_ms: int, allowed_ms: int = 30_000) -> bool:
    """取回时间和行情本身的时间都不能越界。"""
    received = _safe_pos_float(tick.get("updated_ms"))
    price_at = _safe_pos_float(tick.get("quote_time_ms", received))
    return 0 < price_at <= received <= now_ms and now_ms - price_at <= allowed_ms


class TradFiRealtimeFeed:
    """传统金融（Schwab / IBKR / 美股公开行情）独立后台秒级实时报价缓存引擎。"""

    def __init__(
        self,
        venue_id: str = "schwab",
        symbols: Sequence[str] = DEFAULT_TRADFI_WATCH_SYMBOLS,
        *,
        poll_interval_sec: float = 1.5,
        idle_sleep_sec: float = 120.0,
        quote_fetcher: Callable[[Sequence[str]], tuple[str, dict[str, dict[str, Any]]]] | None = None,
    ) -> None:
        self.venue_id = str(venue_id or "schwab").strip().lower()
        self.poll_interval_sec = max(1.0, float(poll_interval_sec))
        self.idle_sleep_sec = max(15.0, float(idle_sleep_sec))
        self._custom_fetcher = quote_fetcher
        self._lock = threading.Lock()
        self._symbols: list[str] = list(dict.fromkeys(str(s).strip().upper() for s in symbols if str(s).strip()))[:200]
        self._ticks: dict[str, dict[str, Any]] = {}
        self._connected = False
        self._source = "idle"
        self._avg_latency_ms: float | None = None
        self._last_error = ""
        self._last_access_ts = time.time()
        self._poll_count = 0
        self._yahoo_cursor = 0
        self._schwab_auth_fail_until = 0.0
        self._schwab_client: Any = None
        self._stop_ev = threading.Event()
        self._thread: threading.Thread | None = None

    def touch(self, symbols: Sequence[str] | None = None) -> None:
        with self._lock:
            self._last_access_ts = time.time()
            if symbols:
                merged = list(dict.fromkeys([
                    *(str(s).strip().upper() for s in symbols if str(s).strip()),
                    *self._symbols,
                ]))[:200]
                self._symbols = merged

    def start(self) -> None:
        with self._lock:
            self._last_access_ts = time.time()
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name=f"prism-tradfi-rt-{self.venue_id}",
                daemon=True,
            )
            self._thread.start()

    def stop(self) -> None:
        self._stop_ev.set()
        self._connected = False

    def all_snapshots(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._last_access_ts = time.time()
            return deepcopy(self._ticks)

    def status(self) -> dict[str, Any]:
        with self._lock:
            now_ms = int(time.time() * 1000)
            fresh = sum(1 for t in self._ticks.values() if t.get("source") == self._source and _quote_fresh(t, now_ms))
            return {
                "venue": self.venue_id,
                "connected": bool(self._connected and fresh > 0),
                "source": self._source,
                "fresh_symbols": fresh,
                "symbols_subscribed": list(self._symbols),
                "avg_latency_ms": self._avg_latency_ms,
                "polls": self._poll_count,
                "last_error": self._last_error,
            }

    def _fetch_once(self, symbols: list[str]) -> tuple[str, dict[str, dict[str, Any]]]:
        if self._custom_fetcher is not None:
            return self._custom_fetcher(symbols)

        # 1. 若配置为嘉信或盈透，优先尝试本机官方券商通道（毫秒级单次批量请求，兼容 .env / schwab_oauth / secrets.json）
        t0 = time.monotonic()
        if self.venue_id == "schwab" and time.monotonic() >= self._schwab_auth_fail_until:
            try:
                from quant_system.broker.base import BrokerError
                from quant_system.broker.schwab_client import SchwabClient

                if self._schwab_client is None:
                    self._schwab_client = SchwabClient()
                qmap = self._schwab_client.quotes(symbols, display_only=True)
                if qmap:
                    lat = round((time.monotonic() - t0) * 1000.0, 1)
                    now_ms = int(time.time() * 1000)
                    out: dict[str, dict[str, Any]] = {}
                    for sym, q in qmap.items():
                        px = _safe_pos_float(getattr(q, "last", 0.0))
                        bid = _safe_pos_float(getattr(q, "bid", 0.0))
                        ask = _safe_pos_float(getattr(q, "ask", 0.0))
                        if px <= 0.0 and bid > 0.0 and ask > 0.0:
                            px = 0.5 * (bid + ask)
                        if px > 0.0:
                            prev_c = _safe_pos_float(getattr(q, "prev_close", 0.0))
                            net_c = float(getattr(q, "net_change", 0.0) or 0.0)
                            chg_p = float(getattr(q, "change_pct", 0.0) or 0.0)
                            stamp = getattr(q, "timestamp", None)
                            out[str(sym).upper()] = {
                                "symbol": str(sym).upper(),
                                "price": round(px, 4),
                                "bid": round(bid if bid > 0 else px, 4),
                                "ask": round(ask if ask > 0 else px, 4),
                                "prev_close": round(prev_c, 4),
                                "net_change": round(net_c, 4),
                                "change_pct": round(chg_p, 2),
                                "latency_ms": lat,
                                "source": "schwab_live",
                                "quote_time_ms": int(stamp.timestamp() * 1000) if isinstance(stamp, datetime) and stamp.tzinfo else 0,
                                "updated_ms": now_ms,
                            }
                    if out:
                        return "schwab_live", out
            except BrokerError as b_err:
                if getattr(b_err, "kind", "") == "auth":
                    self._schwab_auth_fail_until = time.monotonic() + 60.0
            except Exception:  # noqa: BLE001
                pass
        elif self.venue_id in {"ibkr", "alpaca", "tradier"}:
            try:
                from quant_system.runtime_config import load_runtime_config
                from quant_system.venues.factory import create_venue_client

                rt = load_runtime_config()
                vcli = create_venue_client(self.venue_id, rt)
                qmap = vcli.quotes(symbols)
                if qmap:
                    lat = round((time.monotonic() - t0) * 1000.0, 1)
                    now_ms = int(time.time() * 1000)
                    out = {}
                    src_tag = f"{self.venue_id}_live"
                    for sym, q in qmap.items():
                        px = _safe_pos_float(getattr(q, "last", 0.0))
                        if px > 0.0:
                            prev_c = _safe_pos_float(getattr(q, "prev_close", 0.0))
                            net_c = float(getattr(q, "net_change", 0.0) or 0.0)
                            chg_p = float(getattr(q, "change_pct", 0.0) or 0.0)
                            out[str(sym).upper()] = {
                                "symbol": str(sym).upper(),
                                "price": round(px, 4),
                                "bid": round(_safe_pos_float(getattr(q, "bid", 0.0)) or px, 4),
                                "ask": round(_safe_pos_float(getattr(q, "ask", 0.0)) or px, 4),
                                "prev_close": round(prev_c, 4),
                                "net_change": round(net_c, 4),
                                "change_pct": round(chg_p, 2),
                                "latency_ms": lat,
                                "source": src_tag,
                                "quote_time_ms": int(q.timestamp.timestamp() * 1000)
                                if isinstance(getattr(q, "timestamp", None), datetime) and q.timestamp.tzinfo else 0,
                                "updated_ms": now_ms,
                            }
                    if out:
                        return src_tag, out
            except Exception:  # noqa: BLE001
                pass

        # 2. 免密钥公开美股实时源回退（滚动分片并发拉取，自动覆盖全部 48~200 只持仓永不饿死）
        n_syms = len(symbols)
        if n_syms <= 16:
            batch = list(symbols)
        else:
            start_i = self._yahoo_cursor % n_syms
            batch = [symbols[(start_i + k) % n_syms] for k in range(16)]
            self._yahoo_cursor = (start_i + 16) % n_syms
        out_pub: dict[str, dict[str, Any]] = {}
        pool = ThreadPoolExecutor(max_workers=min(6, max(1, len(batch))))
        try:
            futs = {pool.submit(_fetch_yahoo_chart_price, s, timeout=2.2): s for s in batch}
            try:
                for fut in as_completed(futs, timeout=3.8):
                    try:
                        item = fut.result()
                        if item and item.get("price", 0.0) > 0.0:
                            out_pub[item["symbol"]] = item
                    except Exception:  # noqa: BLE001
                        continue
            except TimeoutError:
                pass
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        if out_pub:
            return "public_us_live", out_pub
        return "unavailable", {}

    def _run_loop(self) -> None:
        while not self._stop_ev.is_set():
            with self._lock:
                idle_sec = time.time() - self._last_access_ts
                syms = list(self._symbols)
            if idle_sec > self.idle_sleep_sec:
                if self._stop_ev.wait(2.0):
                    break
                continue
            if syms:
                try:
                    src, fetched = self._fetch_once(syms)
                    with self._lock:
                        self._poll_count += 1
                        if fetched:
                            if self._source != src:
                                self._ticks.clear()
                            self._ticks.update(fetched)
                            self._connected = True
                            self._source = src
                            lats = [float(v.get("latency_ms") or 0.0) for v in fetched.values() if float(v.get("latency_ms") or 0.0) > 0.0]
                            self._avg_latency_ms = round(sum(lats) / len(lats), 1) if lats else None
                            self._last_error = ""
                        else:
                            self._last_error = "no_quotes_returned"
                except Exception as err:  # noqa: BLE001
                    with self._lock:
                        self._last_error = f"{type(err).__name__}: {err}"
            if self._stop_ev.wait(self.poll_interval_sec):
                break


_TRADFI_FEED_LOCK = threading.Lock()
_TRADFI_FEEDS: dict[str, TradFiRealtimeFeed] = {}


def peek_tradfi_tick(venue_id: str, symbol: str) -> dict[str, Any] | None:
    """只读现有连接的单条缓存，不建连接、延长活动时间或增订标的。"""
    with _TRADFI_FEED_LOCK:
        feed = _TRADFI_FEEDS.get(venue_id)
        if feed is None:
            return None
        with feed._lock:
            if not feed._connected or feed._source != f"{venue_id}_live":
                return None
            tick = feed._ticks.get(symbol)
            if not tick or tick.get("source") != feed._source or tick.get("symbol") != symbol:
                return None
            return dict(tick)


def get_tradfi_realtime_feed(
    venue_id: str = "schwab",
    symbols: Sequence[str] | None = None,
    *,
    auto_start: bool = True,
) -> TradFiRealtimeFeed:
    """获取并按需懒启动传统金融（Schwab / IBKR / Alpaca / Tradier）常驻秒级实时报价单例。"""
    from quant_system.runtime_config import is_tradfi_venue

    vid = str(venue_id or "schwab").strip().lower()
    if not is_tradfi_venue(vid):
        vid = "schwab"
    with _TRADFI_FEED_LOCK:
        feed = _TRADFI_FEEDS.get(vid)
        if feed is None:
            init_syms = list(symbols) if symbols else list(DEFAULT_TRADFI_WATCH_SYMBOLS)
            feed = TradFiRealtimeFeed(vid, init_syms)
            _TRADFI_FEEDS[vid] = feed
        elif symbols:
            feed.touch(symbols)
        if auto_start:
            feed.start()
        return feed


def build_us_market_indices(tradfi_ticks: dict[str, Any] | None) -> list[dict[str, Any]]:
    """构造纳斯达克、标普500、道琼斯工业三大美股实时大盘指数快照（附 23h ETF 联动报价）。"""
    ticks = tradfi_ticks if isinstance(tradfi_ticks, dict) else {}
    out: list[dict[str, Any]] = []
    for key, name_cn, name_en, primary_sym, alt_sym, etf_sym in _US_INDEX_SPECS:
        idx_tick = ticks.get(primary_sym) or ticks.get(alt_sym) or {}
        etf_tick = ticks.get(etf_sym) or {}
        idx_px = _safe_pos_float((idx_tick or {}).get("price"))
        etf_px = _safe_pos_float((etf_tick or {}).get("price"))
        px = idx_px if idx_px > 0.0 else etf_px
        use_tick = idx_tick if idx_px > 0.0 else etf_tick
        prev_c = _safe_pos_float((use_tick or {}).get("prev_close"))
        net_chg = float((use_tick or {}).get("net_change") or 0.0)
        if abs(net_chg) <= 1e-12 and px > 0.0 and prev_c > 0.0:
            net_chg = px - prev_c
        chg_pct = float((use_tick or {}).get("change_pct") or 0.0)
        if abs(chg_pct) <= 1e-12 and px > 0.0 and prev_c > 0.0:
            chg_pct = (px / prev_c - 1.0) * 100.0
        etf_chg_pct = float((etf_tick or {}).get("change_pct") or 0.0)
        if abs(etf_chg_pct) <= 1e-12 and etf_px > 0.0:
            etf_prev = _safe_pos_float((etf_tick or {}).get("prev_close"))
            if etf_prev > 0.0:
                etf_chg_pct = (etf_px / etf_prev - 1.0) * 100.0
        # 美股盘前/盘后期间常规指数点位静止（change_pct≈0），自动以 23h ETF 涨跌幅作透明盘前/盘后代理展示
        is_etf_proxy_change = bool(idx_px > 0.0 and abs(chg_pct) < 1e-4 and abs(etf_chg_pct) >= 0.01)
        display_chg_pct = etf_chg_pct if is_etf_proxy_change else chg_pct
        implied_net = (idx_px * (etf_chg_pct / 100.0)) if is_etf_proxy_change else net_chg
        out.append(
            {
                "id": key,
                "name_cn": name_cn,
                "name_en": name_en,
                "index_symbol": primary_sym,
                "etf_symbol": etf_sym,
                "price": round(px, 2) if px > 0.0 else 0.0,
                "net_change": round(net_chg, 2),
                "change_pct": round(chg_pct, 2),
                "display_change_pct": round(display_chg_pct, 2),
                "implied_net_change": round(implied_net, 2),
                "is_etf_proxy_change": is_etf_proxy_change,
                "etf_price": round(etf_px, 2) if etf_px > 0.0 else 0.0,
                "etf_change_pct": round(etf_chg_pct, 2),
                "is_etf_fallback": bool(idx_px <= 0.0 and etf_px > 0.0),
                "source": str((use_tick or {}).get("source") or ""),
                "updated_ms": int((use_tick or {}).get("updated_ms") or 0),
                "quote_time_ms": int((use_tick or {}).get("quote_time_ms") or 0),
            }
        )
    return out


def build_us_sector_heatmap(tradfi_ticks: dict[str, Any] | None) -> list[dict[str, Any]]:
    """构造美股 11 大 GICS 行业 + 半导体 ETF 的实时板块涨跌矩阵快照。"""
    ticks = tradfi_ticks if isinstance(tradfi_ticks, dict) else {}
    out: list[dict[str, Any]] = []
    for sym, name_cn, name_en, i18n_key in _US_SECTOR_SPECS:
        tick = ticks.get(sym) or {}
        px = _safe_pos_float(tick.get("price"))
        prev_c = _safe_pos_float(tick.get("prev_close"))
        net_chg = float(tick.get("net_change") or 0.0)
        if abs(net_chg) <= 1e-12 and px > 0.0 and prev_c > 0.0:
            net_chg = px - prev_c
        chg_pct = float(tick.get("change_pct") or 0.0)
        if abs(chg_pct) <= 1e-12 and px > 0.0 and prev_c > 0.0:
            chg_pct = (px / prev_c - 1.0) * 100.0
        out.append(
            {
                "symbol": sym,
                "name_cn": name_cn,
                "name_en": name_en,
                "i18n_key": i18n_key,
                "price": round(px, 2) if px > 0.0 else 0.0,
                "net_change": round(net_chg, 2),
                "change_pct": round(chg_pct, 2),
                "source": str(tick.get("source") or ""),
                "updated_ms": int(tick.get("updated_ms") or 0),
                "quote_time_ms": int(tick.get("quote_time_ms") or 0),
            }
        )
    return out


def overlay_tradfi_realtime_mtm(
    status_data: dict[str, Any] | None,
    paper_ledger: dict[str, Any] | None,
    tradfi_ticks: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """将美股/传统金融实时价格叠加重算到模拟盘持仓、市值、浮盈亏与账户总净值上。"""
    st_out = deepcopy(status_data) if isinstance(status_data, dict) else {}
    ticks = tradfi_ticks if isinstance(tradfi_ticks, dict) else {}

    now_ms = int(time.time() * 1000)
    venue = st_out.get("venue")

    def eligible(tick, symbol):
        if not isinstance(tick, dict) or tick.get("symbol", symbol) != symbol:
            return False
        if venue and (tick.get("venue", venue) != venue or tick.get("source") != f"{venue}_live"
                      or "quote_time_ms" not in tick):
            return False
        if not venue and not any(k in tick for k in ("source", "updated_ms", "quote_time_ms")):
            return True
        return _quote_fresh(tick, now_ms, 45_000)

    # 明确的空仓不能被旧账本覆盖。
    pos_map = st_out.get("positions")
    if not isinstance(pos_map, dict):
        ledger_pos = (paper_ledger or {}).get("positions") if isinstance(paper_ledger, dict) else None
        if isinstance(ledger_pos, dict) and ledger_pos:
            pos_map = deepcopy(ledger_pos)
            st_out["positions"] = pos_map
        else:
            pos_map = {}

    def amount(value):
        return float(value) if type(value) in (int, float) and math.isfinite(value) else None

    cash = amount(st_out.get("cash"))
    if cash is None and not st_out.get("venue") and isinstance(paper_ledger, dict):
        cash = amount(paper_ledger.get("cash"))
    old_mv_total = 0.0
    old_marks_known = True
    new_marks_known = True
    costs_known = True
    new_mv_total = 0.0
    total_cost = 0.0
    updated_positions: list[str] = []
    pos_mtm_out: dict[str, dict[str, Any]] = {}

    for sym, pos in pos_map.items():
        if not isinstance(pos, dict):
            old_marks_known = new_marks_known = costs_known = False
            continue
        sym_u = str(sym).strip().upper()
        qty = amount(pos.get("quantity")) or 0.0
        avg_px = amount(pos.get("avg_price")) or 0.0
        old_mv = amount(pos.get("market_value")) or 0.0
        old_marks_known &= old_mv > 0 and qty > 0
        costs_known &= avg_px > 0 and qty > 0
        old_mv_total += old_mv

        tick = ticks.get(sym_u)
        live_px = _safe_pos_float(tick.get("price")) if eligible(tick, sym_u) else 0.0
        if live_px > 0.0 and qty > 0.0:
            mv = round(qty * live_px, 2)
            pos["last_price"] = round(live_px, 4)
            pos["market_value"] = mv
            updated_positions.append(sym_u)
        else:
            mv = old_mv
            if qty > 0.0 and mv > 0.0 and "last_price" not in pos:
                pos["last_price"] = round(mv / qty, 4)

        cost = qty * avg_px
        new_marks_known &= mv > 0 and qty > 0
        diff = round(mv - cost, 2) if (cost > 0.0 and mv > 0.0) else None
        pct = round((mv / cost - 1.0) * 100.0, 2) if (cost > 0.0 and mv > 0.0) else None
        pos["open_pnl_usd"] = diff
        pos["open_pnl_pct"] = pct
        new_mv_total += mv
        if cost > 0.0 and mv > 0.0:
            total_cost += cost
        pos_mtm_out[sym_u] = {
            "symbol": sym_u,
            "quantity": qty,
            "avg_price": avg_px,
            "last_price": float(pos.get("last_price") or 0.0),
            "market_value": round(mv, 2),
            "open_pnl_usd": diff,
            "open_pnl_pct": pct,
        }

    # 同步刷新信号池里的最新价格
    signals = st_out.get("signals")
    quotes_out: dict[str, dict[str, Any]] = {}
    if isinstance(signals, dict):
        for sym, sg in signals.items():
            sym_u = str(sym).strip().upper()
            tick = ticks.get(sym_u)
            live_px = _safe_pos_float(tick.get("price")) if eligible(tick, sym_u) else 0.0
            if live_px > 0.0 and isinstance(sg, dict):
                sg["price"] = round(live_px, 4)
                quotes_out[sym_u] = {"price": round(live_px, 4), "change_pct": float(tick.get("change_pct") or 0.0)}
    for sym_u, tick in ticks.items():
        if sym_u not in quotes_out and isinstance(tick, dict):
            px = _safe_pos_float(tick.get("price"))
            if px > 0.0:
                quotes_out[sym_u] = {"price": round(px, 4), "change_pct": float(tick.get("change_pct") or 0.0)}

    # 缺现金时只加可验证的市值差额。缺少依据的金额保留为空。
    old_eq = amount(st_out.get("equity"))
    if old_eq is None and cash is not None and old_marks_known:
        old_eq = cash + old_mv_total
    new_eq = old_eq
    if updated_positions and new_marks_known:
        if cash is not None:
            new_eq = round(cash + new_mv_total, 2)
        elif old_eq is not None and old_marks_known:
            new_eq = round(old_eq + new_mv_total - old_mv_total, 2)
        if new_eq is not None:
            st_out["equity"] = new_eq
            day_pnl = amount(st_out.get("daily_pnl"))
            start = amount(st_out.get("day_start_equity"))
            if day_pnl is not None and old_eq is not None:
                st_out["daily_pnl"] = round(day_pnl + new_eq - old_eq, 2)
            elif start is not None and start > 0:
                st_out["daily_pnl"] = round(new_eq - start, 2)
            st_out["mtm_live_utc"] = datetime.now(timezone.utc).isoformat()

    pnl = amount(st_out.get("daily_pnl"))
    open_pnl_total = round(new_mv_total - total_cost, 2) if costs_known and new_marks_known else None
    open_pnl_pct = round(open_pnl_total / total_cost * 100, 2) if open_pnl_total is not None and total_cost > 0 else None

    market_session_error = ""
    try:
        from quant_system.calendar import us_session_phase

        market_session = str(us_session_phase(datetime.now(timezone.utc)) or "closed")
        _LAST_MARKET_SESSION_DIAG["ok"] = True
        _LAST_MARKET_SESSION_DIAG["error"] = ""
        _LAST_MARKET_SESSION_DIAG["updated_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    except Exception as err:  # noqa: BLE001
        market_session = "closed"
        market_session_error = f"{type(err).__name__}: {err}"[:160]
        _LAST_MARKET_SESSION_DIAG["ok"] = False
        _LAST_MARKET_SESSION_DIAG["error"] = market_session_error
        _LAST_MARKET_SESSION_DIAG["updated_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _logger.warning("overlay_tradfi_realtime_mtm failed to resolve us_session_phase: %s", market_session_error)

    summary = {
        "market_session": market_session,
        "equity_usd": round(new_eq, 2) if new_eq is not None else None,
        "cash_usd": round(cash, 2) if cash is not None else None,
        "daily_pnl_usd": round(pnl, 2) if pnl is not None else None,
        "open_pnl_usd": open_pnl_total,
        "open_pnl_pct": open_pnl_pct,
        "total_cost_usd": round(total_cost, 2) if costs_known and new_marks_known else None,
        "total_mv_usd": round(new_mv_total, 2) if new_marks_known else None,
        "updated_positions": updated_positions,
        "positions": pos_mtm_out,
        "quotes": quotes_out,
        "indices": build_us_market_indices(ticks),
        "sectors": build_us_sector_heatmap(ticks),
    }
    if market_session_error:
        summary["market_session_error"] = market_session_error
    return (st_out if status_data is not None else None), summary


__all__ = [
    "DEFAULT_TRADFI_WATCH_SYMBOLS",
    "TradFiRealtimeFeed",
    "build_us_market_indices",
    "build_us_sector_heatmap",
    "extract_live_crypto_marks",
    "get_tradfi_realtime_feed",
    "overlay_crypto_realtime_mtm",
    "overlay_tradfi_realtime_mtm",
]
