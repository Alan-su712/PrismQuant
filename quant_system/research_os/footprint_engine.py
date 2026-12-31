"""PrismQuant Research OS — 真实逐笔成交（aggTrades）Footprint 订单流足迹与价值区偏移（Value Area Migration）引擎。

微结构逐笔订单流建模核心架构：
1. 采集交易所真实逐笔成交 aggTrades（每笔含真实 price, qty, quote_qty, is_buyer_maker 主动买/主动卖方向），
   不再仅靠 OHLCV 估算；
2. 将逐笔聚合为类似 ATAS 的 Footprint（每根时间柱内部各价格档的主动买额、主动卖额、Delta、笔数、单边失衡、
   底部/顶部扫止损区）；
3. 构造完整扩展 Profile（成交额 + 逐笔笔数 Count + 每价位真实停留秒数 Duration）并计算前后两半时段的
   「价值区偏移（Value Area Migration: VAH / POC / VAL shift & overlap）」。
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import duckdb
import numpy as np

from quant_system.research_os.data_warehouse import (
    DEFAULT_WAREHOUSE_PATH,
    _CRYPTO_PLATFORM_VENUES,
    _TRADFI_PLATFORM_VENUES,
    _bars_to_warehouse_dicts,
    _bvc_classify_subbars,
    _fetch_yahoo_raw_bars,
    _get_cached_tradfi_broker_client,
    _resolve_active_crypto_venue,
    _resolve_active_tradfi_venue,
    _to_okx_swap_inst_id,
    warehouse_connection,
)

# 旧表以标的和编号为主键，既不能证明产品，也可能已覆盖其他平台的同号成交。保留原表不迁移。
_CREATE_AGG_SQL = """
CREATE TABLE IF NOT EXISTS footprint_trades_v2 (
    symbol VARCHAR NOT NULL,
    agg_id BIGINT NOT NULL,
    ts_ms BIGINT NOT NULL,
    price DOUBLE NOT NULL,
    qty DOUBLE NOT NULL,
    quote_qty DOUBLE NOT NULL,
    is_buyer_maker BOOLEAN NOT NULL,
    source VARCHAR NOT NULL,
    observed_ms BIGINT NOT NULL,
    PRIMARY KEY (symbol, source, agg_id)
);
"""

_SOURCES = {
    "binance_fapi_aggTrades": ("binance", "perpetual", "aggregate_trade"),
    "binance_vision_aggTrades": ("binance", "spot", "aggregate_trade"),
    "bybit_v5_trades": ("bybit", "perpetual", "trade"),
    "okx_v5_trades": ("okx", "perpetual", "trade"),
    **{f"{v}_1m_bvc": (v, "equity", "minute_estimate") for v in (*_TRADFI_PLATFORM_VENUES, "yahoo")},
}
_CACHE_MS = 180_000


def footprint_scope(symbol, venue=None, product_type=None, runtime_config_path=None):
    """按请求时的渠道与产品分区。未配置对应市场时沿用原默认渠道。"""
    from quant_system.runtime_config import load_runtime_config

    crypto = symbol.upper().endswith("USDT")
    allowed = _CRYPTO_PLATFORM_VENUES if crypto else (*_TRADFI_PLATFORM_VENUES, "yahoo")
    if venue is None or product_type is None:
        cfg = load_runtime_config(runtime_config_path)
        if venue is None:
            venue = cfg.venue if cfg.venue in allowed else ("binance" if crypto else "schwab")
        if product_type is None:
            product_type = ("spot" if cfg.crypto_exec_mode == "spot" else "perpetual") if crypto else "equity"
    if venue not in allowed or product_type not in (("spot", "perpetual") if crypto else ("equity",)):
        return None
    return venue, product_type


def _source_info(source):
    return _SOURCES.get(source, (None, None, "offline_benchmark" if source == "offline_tick_benchmark" else "unverified"))


def _matches_rows(rows, source, symbol=None):
    venue, product, kind = _source_info(source)
    if rows:
        for field in ("source", "symbol", "venue", "product_type", "observed_ms"):
            present = field in rows[0]
            if any((field in row) != present for row in rows):
                return False
    symbols = {str(row["symbol"]).strip().upper() for row in rows if "symbol" in row}
    if symbol:
        symbols.add(symbol)
    if venue:
        now_ms = int(time.time()*1000)
        if any(sym.endswith("USDT") != (product != "equity") for sym in symbols):
            return False
        if any(type(r.get("agg_id")) is not int or type(r.get("is_buyer_maker")) is not bool
               or type(r.get("ts_ms")) is not int or not 0 < r["ts_ms"] <= now_ms
               or any(type(r.get(k)) not in (int, float) or not 0 < r[k] < math.inf for k in ("price", "qty"))
               or ("quote_qty" in r and (type(r["quote_qty"]) not in (int, float) or not 0 < r["quote_qty"] < math.inf))
               for r in rows):
            return False
        if len({r["agg_id"] for r in rows}) != len(rows):
            return False
    return len(symbols) <= 1 and all(
        row.get("source", source) == source and row.get("venue", venue) == venue
        and row.get("product_type", product) == product and row.get("data_kind", kind) == kind
        for row in rows
    )


def current_footprint(result, symbol, scope):
    """即使内存或磁盘命中，也要核对来源与首次读取时刻，不能因转存延长有效期。"""
    source = result.get("source")
    offline = source == "offline_tick_benchmark"
    stamp = result.get("generated_ms" if offline else "observed_ms")
    if (not isinstance(source, str) or type(stamp) is not int
            or result.get("available_ms") != stamp or result.get("retrospective_only") is not True):
        return False
    bars = result.get("footprint_bars")
    if not isinstance(bars, list) or not bars:
        return False
    for bar in bars:
        if not isinstance(bar, dict):
            return False
        end_ms = bar.get("end_ms")
        if (type(end_ms) is not int or not 0 < end_ms <= stamp or bar.get("t_end") != end_ms // 1000
                or bar.get("available_ms") != stamp
                or type(bar.get("t_start")) is not int or not 0 < bar["t_start"] <= bar["t_end"]):
            return False
    sweeps = result.get("stop_sweeps", [])
    if not isinstance(sweeps, list) or any(
        not isinstance(s, dict) or s.get("available_ms") != stamp or type(s.get("ts_sec")) not in (int, float)
        or not 0 < s["ts_sec"] <= stamp/1000 for s in sweeps
    ):
        return False
    venue, product, kind = _source_info(source)
    return (
        0 <= int(time.time()*1000) - stamp <= _CACHE_MS and result.get("symbol") == symbol
        and (offline or (venue, product) == scope)
        and (venue, product) == (result.get("venue"), result.get("product_type"))
        and result.get("data_kind") == kind and result.get("is_real_ticks") is (kind == "trade")
    )


@contextlib.contextmanager
def _connect_agg(db_path: Path = DEFAULT_WAREHOUSE_PATH) -> Iterator[duckdb.DuckDBPyConnection]:
    """重定向至带跨进程文件锁的 warehouse_connection，杜绝 Windows DuckDB 并发文件锁崩溃。"""
    with warehouse_connection(db_path) as con:
        con.execute(_CREATE_AGG_SQL)
        yield con


def _http_get_json(url: str, timeout: float = 8.0) -> Any:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrismQuant-Footprint/2.1", "Accept": "application/json"},
    )
    with open_url_live(req, timeout=timeout) as resp:
        return json.loads(resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace"))


def _broker_minutes(symbol, venue, client):
    """在通用分钟线转换丢弃标的、渠道和亚秒之前检查原始回执。"""
    client = client if client is not None else _get_cached_tradfi_broker_client(venue)
    if client is None or any(getattr(client, key, venue) != venue for key in ("venue", "venue_id")):
        return []
    end = datetime.fromtimestamp(time.time(), tz=timezone.utc)
    rows = []
    try:
        for raw in client.minute_bars(symbol, end - timedelta(days=7), end):
            if (getattr(raw, "symbol", symbol) != symbol or getattr(raw, "frequency_minutes", 1) != 1
                    or any(getattr(raw, key, venue) != venue for key in ("venue", "venue_id"))):
                return []
            ts = getattr(raw, "timestamp", None)
            if ts is None:
                ts = getattr(raw, "ts", None)
            if isinstance(ts, datetime):
                if ts.utcoffset() is None:
                    return []
                ts = ts.timestamp()
            if type(ts) not in (int, float) or not 0 < ts < math.inf:
                return []
            for item in _bars_to_warehouse_dicts([raw]):
                rows.append(dict(item, t=ts))
    except Exception:
        return []
    return rows


def fetch_tradfi_intraday_bvc_ticks(
    symbol: str = "SPY",
    *,
    limit: int = 3000,
    preferred_venue: str | None = None,
    broker_client: Any | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """拉取美股高频 1m 实盘流（按活跃美股券商 Schwab/IBKR/Alpaca/Tradier 优先，回退 Yahoo 1m），按 BVC 构造美股 Footprint。"""
    sym = str(symbol or "SPY").strip().upper()
    allow_broker = (http_get_json is None) or (broker_client is not None)
    bars_1m, src = [], ""
    if allow_broker and (preferred_venue is None or preferred_venue in _TRADFI_PLATFORM_VENUES):
        venue = _resolve_active_tradfi_venue(preferred_venue)
        bars_1m = _broker_minutes(sym, venue, broker_client)
        src = f"{venue}_1m_bvc"
    if len(bars_1m) < 40 and preferred_venue in (None, "yahoo"):
        def checked_yahoo(url, timeout):
            payload = (http_get_json or _http_get_json)(url, timeout)
            node, = payload["chart"]["result"]
            meta = node["meta"]
            if (meta.get("symbol") != sym or meta.get("dataGranularity") != "1m"
                    or any(type(t) is not int for t in node["timestamp"])):
                return {}
            return payload

        bars_1m = _fetch_yahoo_raw_bars(sym, "1m", "7d", http_get_json=checked_yahoo)
        src = "yahoo_1m_bvc"
    now_ms = int(time.time()*1000)
    bars_1m = sorted((b for b in bars_1m if 0 < math.ceil(b["t"] * 1000) <= now_ms - 60_000), key=lambda b: b["t"])
    if len(bars_1m) < 40:
        return [], "unavailable"

    # 取最近一段覆盖完整多交易时段的高频 1m（每根拆为买/卖 2 笔微结构切片）
    max_mins = max(80, min(len(bars_1m), int(limit // 2)))
    classified = _bvc_classify_subbars(bars_1m[-max_mins:])
    ticks: list[dict[str, Any]] = []
    for b in classified:
        # 两侧都用到了整分钟的收盘和高低价，不能回填到分钟内部。
        ts_ms = math.ceil(b["t"] * 1000) + 60_000
        h, l, c = float(b["h"]), float(b["l"]), float(b["c"])
        buy_v = float(b.get("tbv") or 0.0)
        sell_v = float(b.get("sell_v") or 0.0)
        buy_px = round((c + h) * 0.5, 4)
        sell_px = round((c + l) * 0.5, 4)
        base_id = ts_ms * 2
        if buy_v > 0:
            ticks.append({
                "agg_id": base_id + 1,
                "ts_ms": ts_ms,
                "price": buy_px,
                "qty": round(buy_v, 4),
                "quote_qty": round(buy_v * buy_px, 2),
                "is_buyer_maker": False,
            })
        if sell_v > 0:
            ticks.append({
                "agg_id": base_id + 2,
                "ts_ms": ts_ms,
                "price": sell_px,
                "qty": round(sell_v, 4),
                "quote_qty": round(sell_v * sell_px, 2),
                "is_buyer_maker": True,
            })
    return ticks[-max(120, int(limit)):], src


def _trade_number(raw_id: str) -> int:
    # 交易所可返回非数字成交编号。负值区间用于稳定映射，不用结果行号制造新成交。
    if raw_id.isdecimal() and len(raw_id) < 20 and int(raw_id) < 2**63:
        return int(raw_id)
    return -1 - (int.from_bytes(hashlib.blake2b(raw_id.encode(), digest_size=8).digest(), "big") % 2**63)


def _fetch_bybit_recent_trades(
    symbol: str,
    *,
    limit: int = 1000,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """拉取 Bybit V5 永续官方逐笔成交（category=linear）。"""
    getter = http_get_json or _http_get_json
    lim = max(100, min(1000, int(limit)))
    url = f"https://api.bybit.com/v5/market/recent-trade?{urllib.parse.urlencode({'category': 'linear', 'symbol': symbol.upper(), 'limit': lim})}"
    try:
        payload = getter(url, 5.0)
    except Exception:
        return [], "unavailable"
    if not isinstance(payload, dict) or int(payload.get("retCode", -1)) != 0:
        return [], "unavailable"
    result = payload.get("result") or {}
    if result.get("category", "linear") != "linear":
        return [], "unavailable"
    rows = result.get("list") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            px = float(r.get("price") or 0.0)
            qty = float(r.get("size") or 0.0)
            ts_ms = int(str(r.get("time") or 0))
            side = str(r.get("side") or "").strip().lower()
            is_bm = side == "sell"
            exec_id = str(r.get("execId") or "")
            if not exec_id or r.get("symbol", symbol) != symbol or side not in ("buy", "sell"):
                continue
            aid = _trade_number(exec_id)
        except (TypeError, ValueError):
            continue
        if px <= 0 or qty <= 0 or ts_ms <= 0:
            continue
        out.append({
            "agg_id": aid,
            "ts_ms": ts_ms,
            "price": px,
            "qty": qty,
            "quote_qty": px * qty,
            "is_buyer_maker": is_bm,
        })
    out.sort(key=lambda x: (x["ts_ms"], x["agg_id"]))
    return (out, "bybit_v5_trades") if out else ([], "unavailable")


def _fetch_okx_recent_trades(
    symbol: str,
    *,
    limit: int = 500,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """拉取 OKX V5 永续官方逐笔成交（BTC-USDT-SWAP）。"""
    getter = http_get_json or _http_get_json
    inst_id = _to_okx_swap_inst_id(symbol)
    lim = max(100, min(500, int(limit)))
    url = f"https://www.okx.com/api/v5/market/trades?{urllib.parse.urlencode({'instId': inst_id, 'limit': lim})}"
    try:
        payload = getter(url, 5.0)
    except Exception:
        return [], "unavailable"
    if not isinstance(payload, dict) or str(payload.get("code", "")) != "0":
        return [], "unavailable"
    rows = payload.get("data") or []
    out: list[dict[str, Any]] = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            px = float(r.get("px") or 0.0)
            qty = float(r.get("sz") or 0.0)
            ts_ms = int(str(r.get("ts") or 0))
            side = str(r.get("side") or "").strip().lower()
            is_bm = side == "sell"
            tid = str(r.get("tradeId") or "")
            if not tid or r.get("instId", inst_id) != inst_id or side not in ("buy", "sell"):
                continue
            aid = _trade_number(tid)
        except (TypeError, ValueError):
            continue
        if px <= 0 or qty <= 0 or ts_ms <= 0:
            continue
        out.append({
            "agg_id": aid,
            "ts_ms": ts_ms,
            "price": px,
            "qty": qty,
            "quote_qty": px * qty,
            "is_buyer_maker": is_bm,
        })
    out.sort(key=lambda x: (x["ts_ms"], x["agg_id"]))
    return (out, "okx_v5_trades") if out else ([], "unavailable")


def fetch_real_agg_trades(
    symbol: str = "BTCUSDT",
    *,
    limit: int = 3000,
    preferred_venue: str | None = None,
    product_type: str | None = None,
    broker_client: Any | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """拉取真实逐笔/高频微结构流：Crypto 按活跃平台优先（Binance fapi / Bybit V5 / OKX V5）；美股按活跃券商 1m 优先。"""
    getter = http_get_json or _http_get_json
    sym = str(symbol or "BTCUSDT").strip().upper()
    if not sym.endswith("USDT"):
        return fetch_tradfi_intraday_bvc_ticks(
            sym,
            limit=limit,
            preferred_venue=preferred_venue,
            broker_client=broker_client,
            http_get_json=http_get_json,
        )

    target = max(500, min(8000, int(limit)))
    venue = _resolve_active_crypto_venue(preferred_venue)
    if product_type is not None:
        channels = {("binance", "spot"): "binance_vision", ("binance", "perpetual"): "binance_fapi",
                    ("bybit", "perpetual"): "bybit", ("okx", "perpetual"): "okx"}
        channel = channels.get((venue, product_type))
        platform_order = (channel,) if channel else ()
    elif venue == "bybit":
        platform_order = ("bybit", "binance_fapi", "okx", "binance_vision")
    elif venue == "okx":
        platform_order = ("okx", "bybit", "binance_fapi", "binance_vision")
    else:
        platform_order = ("binance_fapi", "bybit", "okx", "binance_vision")

    binance_urls = {
        "binance_fapi": ("binance_fapi_aggTrades", "https://fapi.binance.com/fapi/v1/aggTrades"),
        "binance_vision": ("binance_vision_aggTrades", "https://data-api.binance.vision/api/v3/aggTrades"),
    }

    for channel in platform_order:
        if channel == "bybit":
            trades, src = _fetch_bybit_recent_trades(sym, limit=min(1000, target), http_get_json=getter)
            if trades:
                return trades, src
            continue
        if channel == "okx":
            trades, src = _fetch_okx_recent_trades(sym, limit=min(500, target), http_get_json=getter)
            if trades:
                return trades, src
            continue

        src_name, base_url = binance_urls[channel]
        by_id: dict[int, dict[str, Any]] = {}
        try:
            first_rows = getter(f"{base_url}?{urllib.parse.urlencode({'symbol': sym, 'limit': 1000})}", 4.0)
        except Exception:
            continue
        if not isinstance(first_rows, list) or not first_rows:
            continue

        def _ingest(rows: list[Any], target_map: dict[int, dict[str, Any]]) -> int | None:
            min_id: int | None = None
            for r in rows:
                if not isinstance(r, dict):
                    continue
                try:
                    aid = int(r["a"])
                    px = float(r["p"])
                    qty = float(r["q"])
                    ts_ms = int(str(r["T"]))
                    is_bm = r["m"]
                    if type(is_bm) is not bool or r.get("symbol", sym) != sym or r.get("s", sym) != sym:
                        continue
                except (KeyError, TypeError, ValueError):
                    continue
                if px <= 0 or qty <= 0:
                    continue
                if min_id is None or aid < min_id:
                    min_id = aid
                target_map[aid] = {
                    "agg_id": aid,
                    "ts_ms": ts_ms,
                    "price": px,
                    "qty": qty,
                    "quote_qty": px * qty,
                    "is_buyer_maker": is_bm,
                }
            return min_id

        cur_min_id = _ingest(first_rows, by_id)
        pages = int(math.ceil(target / 1000.0)) - 1
        for _ in range(max(0, min(pages, 7))):
            if cur_min_id is None or cur_min_id <= 1000 or len(by_id) >= target:
                break
            from_id = max(1, cur_min_id - 1000)
            try:
                rows = getter(
                    f"{base_url}?{urllib.parse.urlencode({'symbol': sym, 'fromId': from_id, 'limit': 1000})}",
                    8.0,
                )
            except Exception:
                break
            if not isinstance(rows, list) or not rows:
                break
            next_min = _ingest(rows, by_id)
            if next_min is None or next_min >= cur_min_id:
                break
            cur_min_id = next_min
            time.sleep(0.03)

        if by_id:
            ordered = [by_id[k] for k in sorted(by_id.keys())][-target:]
            return ordered, src_name

    return [], "unavailable"


def upsert_agg_trades_to_warehouse(
    symbol: str,
    trades: Sequence[dict[str, Any]],
    *,
    source: str = "",
    observed_ms: int | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> int:
    stamp = _store_observed_batch(symbol, trades, source=source, observed_ms=observed_ms, db_path=db_path)
    return len(trades) if stamp else 0


def _store_observed_batch(symbol, trades, *, source, observed_ms, db_path) -> int:
    """返回整批首次可见时刻。重复获取完全相同的成交不能延长缓存有效期。"""
    if not trades or not _matches_rows(trades, source, symbol.upper()):
        return 0
    sym = symbol.upper()
    now_ms = int(time.time()*1000)
    if "observed_ms" in trades[0]:
        if observed_ms is None:
            observed_ms = trades[0]["observed_ms"]
        if any(r["observed_ms"] != observed_ms for r in trades):
            return 0
    observed_ms = now_ms if observed_ms is None else observed_ms
    if (type(observed_ms) is not int or not 0 <= now_ms - observed_ms <= _CACHE_MS
            or any(not 0 < t["ts_ms"] <= observed_ms for t in trades)):
        return 0
    rows = [
        (
            sym,
            int(t["agg_id"]),
            int(t["ts_ms"]),
            float(t["price"]),
            float(t["qty"]),
            float(t.get("quote_qty") or (float(t["price"]) * float(t["qty"]))),
            bool(t["is_buyer_maker"]),
            source,
            observed_ms,
        )
        for t in trades
    ]
    with _connect_agg(db_path) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            latest = con.execute(
                """SELECT * FROM footprint_trades_v2 WHERE symbol = ? AND source = ?
                   QUALIFY observed_ms = max(observed_ms) OVER ()""", [sym, source],
            ).fetchall()
            if len(rows) == len(latest) and {r[:-1] for r in rows} == {r[:-1] for r in latest}:
                first = latest[0][-1]
                con.execute("COMMIT")
                return first if 0 <= now_ms - first <= _CACHE_MS else 0
            try:
                import pandas as pd

                df = pd.DataFrame(
                    rows,
                    columns=["symbol", "agg_id", "ts_ms", "price", "qty", "quote_qty", "is_buyer_maker", "source", "observed_ms"],
                )
                con.register("_pq_agg_in", df)
                try:
                    con.execute("INSERT OR REPLACE INTO footprint_trades_v2 SELECT * FROM _pq_agg_in")
                finally:
                    try:
                        con.unregister("_pq_agg_in")
                    except Exception:
                        pass
            except Exception:
                con.executemany(
                    "INSERT OR REPLACE INTO footprint_trades_v2 VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return observed_ms


def load_agg_trades_from_warehouse(
    symbol: str,
    *,
    limit: int = 4000,
    source: str | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    with _connect_agg(db_path) as con:
        if source is None:
            sources = con.execute("SELECT DISTINCT source FROM footprint_trades_v2 WHERE symbol = ?", [symbol.upper()]).fetchall()
            if len(sources) != 1:
                return []
            source = sources[0][0]
        rows = con.execute(
            """
            SELECT agg_id, ts_ms, price, qty, quote_qty, is_buyer_maker, source, observed_ms
            FROM (
                SELECT * FROM footprint_trades_v2 WHERE symbol = ? AND source = ?
                QUALIFY observed_ms = max(observed_ms) OVER ()
                ORDER BY ts_ms DESC, agg_id DESC LIMIT ?
            ) sub
            ORDER BY ts_ms ASC, agg_id ASC
            """,
            [symbol.upper(), source, max(200, int(limit))],
        ).fetchall()
    if not rows or not 0 <= int(time.time()*1000) - rows[0][7] <= _CACHE_MS:
        return []
    if any(not 0 < row[1] <= row[7] for row in rows):
        return []
    venue, product, kind = _source_info(source)
    return [
        {
            "agg_id": int(r[0]),
            "ts_ms": int(r[1]),
            "price": float(r[2]),
            "qty": float(r[3]),
            "quote_qty": float(r[4]),
            "is_buyer_maker": bool(r[5]),
            "source": str(r[6] or ""),
            "symbol": symbol.upper(),
            "observed_ms": int(r[7]),
            "venue": venue,
            "product_type": product,
            "data_kind": kind,
        }
        for r in rows
    ]


def generate_deterministic_tick_benchmark(symbol: str = "BTCUSDT", count: int = 2400) -> list[dict[str, Any]]:
    """无外网或离线测试时生成带真实整数位止损聚集与价值区上移/下移结构的确定性逐笔基准流（严禁伪装成实盘）。"""
    sym = symbol.upper()
    seed = int(hashlib.sha256(f"{sym}|pq-footprint-ticks".encode("utf-8")).hexdigest()[:8], 16)
    rng = np.random.default_rng(seed)

    base = 68650.0 if "BTC" in sym else (3250.0 if "ETH" in sym else (150.0 if "SOL" in sym else 520.0))
    step_px = 10.0 if base > 10000 else (0.5 if base > 500 else 0.05)
    now_ms = int(time.time()*1000)
    start_ms = now_ms - count * 1800

    trades: list[dict[str, Any]] = []
    px = base
    for i in range(count):
        # 前半段震荡吸筹，中段底部扫止损尖峰，后半段价值区上移
        if i < count * 0.45:
            drift = 0.0
            buy_p = 0.49
        elif i < count * 0.55:
            drift = -0.35 * step_px
            buy_p = 0.34  # 底部扫止损主动卖单激增
        else:
            drift = 0.25 * step_px
            buy_p = 0.60  # 价值区向上迁移，主动买单占优

        px = max(step_px * 10, px + drift + float(rng.normal(0.0, step_px * 0.85)))
        # 在整数位附近制造真实的主观止损放量簇
        round_lvl = round(px / (step_px * 5.0)) * (step_px * 5.0)
        near_round = abs(px - round_lvl) <= step_px * 0.8
        qty_base = (0.18 if base > 10000 else 2.5) * math.exp(float(rng.normal(0.0, 0.7)))
        if near_round:
            qty_base *= 2.4
        is_sell = bool(rng.random() > buy_p)  # is_buyer_maker=True 表示主动卖单砸盘
        trades.append({
            "agg_id": 10_000_000 + i,
            "ts_ms": start_ms + i * 1800 + int(rng.integers(0, 1800)),
            "price": round(px, 4),
            "qty": round(qty_base, 5),
            "quote_qty": round(px * qty_base, 2),
            "is_buyer_maker": is_sell,
            "source": "offline_tick_benchmark",
        })
    return trades


def _auto_price_step(p_min: float, p_max: float, target_levels: int = 18) -> float:
    span = max(p_max - p_min, max(p_max, 1.0) * 1e-4)
    raw = span / max(8, target_levels)
    mag = 10.0 ** math.floor(math.log10(max(raw, 1e-9)))
    norm = raw / mag
    for nice in (1.0, 2.0, 2.5, 5.0, 10.0):
        if norm <= nice:
            return nice * mag
    return 10.0 * mag


def _compute_profile_segment(trades: Sequence[dict[str, Any]], price_step: float) -> dict[str, Any]:
    """计算单个时间段的扩展 Profile（主动买额、主动卖额、笔数、停留时长秒数、POC / VAH / VAL）。"""
    if not trades:
        return {"poc": 0.0, "vah": 0.0, "val": 0.0, "bins": [], "buy_notional": 0.0, "sell_notional": 0.0}

    buckets: dict[int, dict[str, Any]] = {}
    prev_key: int | None = None
    prev_ts: int | None = None
    tot_buy = 0.0
    tot_sell = 0.0

    for tr in trades:
        px = float(tr["price"])
        q_not = float(tr.get("quote_qty") or (px * float(tr["qty"])))
        is_sell = bool(tr["is_buyer_maker"])
        ts_ms = int(tr["ts_ms"])
        key = int(math.floor(px / price_step))
        b = buckets.get(key)
        if b is None:
            b = {
                "price_low": round(key * price_step, 4),
                "price_mid": round((key + 0.5) * price_step, 4),
                "buy_notional": 0.0,
                "sell_notional": 0.0,
                "buy_count": 0,
                "sell_count": 0,
                "duration_sec": 0.0,
            }
            buckets[key] = b
        if is_sell:
            b["sell_notional"] += q_not
            b["sell_count"] += 1
            tot_sell += q_not
        else:
            b["buy_notional"] += q_not
            b["buy_count"] += 1
            tot_buy += q_not
        if prev_key is not None and prev_ts is not None and ts_ms >= prev_ts:
            dt_sec = min(15.0, (ts_ms - prev_ts) / 1000.0)
            buckets[prev_key]["duration_sec"] += dt_sec
        prev_key = key
        prev_ts = ts_ms

    keys_sorted = sorted(buckets.keys())
    totals = [buckets[k]["buy_notional"] + buckets[k]["sell_notional"] for k in keys_sorted]
    grand = max(sum(totals), 1e-9)
    poc_pos = int(np.argmax(totals))
    poc_price = buckets[keys_sorted[poc_pos]]["price_mid"]

    # 70% 价值区扩展
    va_indices = {poc_pos}
    va_acc = totals[poc_pos]
    lo_p, hi_p = poc_pos - 1, poc_pos + 1
    while va_acc < grand * 0.70 and (lo_p >= 0 or hi_p < len(keys_sorted)):
        lv = totals[lo_p] if lo_p >= 0 else -1.0
        rv = totals[hi_p] if hi_p < len(keys_sorted) else -1.0
        if rv >= lv and hi_p < len(keys_sorted):
            va_indices.add(hi_p)
            va_acc += rv
            hi_p += 1
        elif lo_p >= 0:
            va_indices.add(lo_p)
            va_acc += lv
            lo_p -= 1
        else:
            break

    val_px = buckets[keys_sorted[min(va_indices)]]["price_low"]
    vah_px = round(buckets[keys_sorted[max(va_indices)]]["price_low"] + price_step, 4)

    bins_out = []
    for pos, k in enumerate(keys_sorted):
        b = buckets[k]
        tn = b["buy_notional"] + b["sell_notional"]
        bins_out.append({
            "price_mid": b["price_mid"],
            "buy_notional": round(b["buy_notional"], 2),
            "sell_notional": round(b["sell_notional"], 2),
            "delta_notional": round(b["buy_notional"] - b["sell_notional"], 2),
            "buy_count": b["buy_count"],
            "sell_count": b["sell_count"],
            "duration_sec": round(b["duration_sec"], 1),
            "pct": round(tn / grand * 100.0, 2),
            "is_poc": pos == poc_pos,
            "in_va": pos in va_indices,
        })

    return {
        "poc": round(poc_price, 4),
        "vah": round(vah_px, 4),
        "val": round(val_px, 4),
        "buy_notional": round(tot_buy, 2),
        "sell_notional": round(tot_sell, 2),
        "net_delta": round(tot_buy - tot_sell, 2),
        "bins": list(reversed(bins_out)),
    }


def build_footprint_and_va_migration(
    trades: Sequence[dict[str, Any]],
    *,
    num_bars: int = 16,
    price_levels: int = 16,
    source: str = "real_agg_trades",
    observed_ms: int | None = None,
) -> dict[str, Any]:
    """将真实逐笔成交构建为 ATAS 风格 Footprint 足迹矩阵 + 前后时段价值区偏移诊断。"""
    venue, product, kind = _source_info(source)
    if not _matches_rows(trades, source):
        return {"ok": False, "source": "mixed", "data_kind": "mixed", "is_real_ticks": False,
                "venue": None, "product_type": None, "error": "来源、标的或产品不一致，拒绝合并足迹"}
    n = len(trades)
    if n < 60:
        return {"ok": False, "error": f"逐笔成交数量不足（仅 {n} 笔），无法构造 Footprint 足迹图"}

    ordered = sorted(trades, key=lambda x: (int(x["ts_ms"]), int(x.get("agg_id") or 0)))
    prices = [float(t["price"]) for t in ordered]
    p_min, p_max = min(prices), max(prices)
    step = _auto_price_step(p_min, p_max, target_levels=price_levels)

    # 1) 按等时间切分构造 Footprint 柱列（每根柱内含逐价位档主动买卖额、失衡、扫止损检测）
    t_start = int(ordered[0]["ts_ms"])
    t_end = int(ordered[-1]["ts_ms"])
    # 价格步长与分柱方式使用全窗口。扫单定位在柱末，判定不得早于整批到达。
    available_ms = observed_ms if observed_ms is not None else int(time.time()*1000)
    if type(available_ms) is not int or not t_end <= available_ms <= int(time.time()*1000):
        return {"ok": False, "error": "整批可见时刻与成交记录不一致"}
    span_ms = max(1000, t_end - t_start)
    k_bars = max(6, min(24, int(num_bars)))
    bar_ms = span_ms / float(k_bars)

    bar_buckets: list[list[dict[str, Any]]] = [[] for _ in range(k_bars)]
    for tr in ordered:
        idx = min(k_bars - 1, max(0, int((int(tr["ts_ms"]) - t_start) / bar_ms)))
        bar_buckets[idx].append(tr)

    # 高频脉冲/极短窗口兜底：当 600+ 笔逐笔集中在极短 1~2 秒脉冲导致等时间桶大量空洞（非空桶过少）时，
    # 自动切换为等笔数 Trade Bars，保证足迹柱列完整连续且不丢失高频微结构信息。
    non_empty_time_buckets = sum(1 for b in bar_buckets if b)
    if non_empty_time_buckets < max(6, k_bars // 2) and n >= k_bars:
        bar_buckets = [[] for _ in range(k_bars)]
        for pos, tr in enumerate(ordered):
            idx = min(k_bars - 1, (pos * k_bars) // n)
            bar_buckets[idx].append(tr)

    footprint_bars: list[dict[str, Any]] = []
    stop_sweeps: list[dict[str, Any]] = []
    cum_delta = 0.0

    for b_idx, trs in enumerate(bar_buckets):
        if not trs:
            continue
        o_px = float(trs[0]["price"])
        c_px = float(trs[-1]["price"])
        h_px = max(float(t["price"]) for t in trs)
        l_px = min(float(t["price"]) for t in trs)

        lvl_map: dict[int, dict[str, Any]] = {}
        b_buy, b_sell = 0.0, 0.0
        for t in trs:
            px = float(t["price"])
            qn = float(t.get("quote_qty") or (px * float(t["qty"])))
            is_sell = bool(t["is_buyer_maker"])
            lk = int(math.floor(px / step))
            lv = lvl_map.get(lk)
            if lv is None:
                lv = {
                    "price_mid": round((lk + 0.5) * step, 4),
                    "buy_notional": 0.0,
                    "sell_notional": 0.0,
                    "buy_count": 0,
                    "sell_count": 0,
                }
                lvl_map[lk] = lv
            if is_sell:
                lv["sell_notional"] += qn
                lv["sell_count"] += 1
                b_sell += qn
            else:
                lv["buy_notional"] += qn
                lv["buy_count"] += 1
                b_buy += qn

        bar_delta = b_buy - b_sell
        cum_delta += bar_delta
        sorted_lk = sorted(lvl_map.keys())
        tot_bar = max(b_buy + b_sell, 1e-9)
        poc_lk = max(sorted_lk, key=lambda k: lvl_map[k]["buy_notional"] + lvl_map[k]["sell_notional"])

        cells = []
        for lk in reversed(sorted_lk):
            lv = lvl_map[lk]
            bn, sn = lv["buy_notional"], lv["sell_notional"]
            tot_lv = bn + sn
            ratio = bn / max(sn, 1.0)
            imb = "buy_imb" if (ratio >= 2.4 and bn >= tot_bar * 0.08) else ("sell_imb" if (sn / max(bn, 1.0) >= 2.4 and sn >= tot_bar * 0.08) else "balanced")
            # 识别底部主动卖单扫止损区或顶部主动买单追高止损区
            is_low_edge = lk == sorted_lk[0] and imb == "sell_imb" and c_px > (l_px + (h_px - l_px) * 0.35)
            is_high_edge = lk == sorted_lk[-1] and imb == "buy_imb" and c_px < (h_px - (h_px - l_px) * 0.35)
            sweep_tag = "bottom_stop_sweep" if is_low_edge else ("top_stop_sweep" if is_high_edge else "")
            if sweep_tag:
                stop_sweeps.append({
                    "bar_idx": b_idx,
                    "ts_sec": int(trs[-1]["ts_ms"]) / 1000,
                    "available_ms": available_ms,
                    "price": lv["price_mid"],
                    "type": sweep_tag,
                    "label_cn": "底部止损扫单吸收" if sweep_tag == "bottom_stop_sweep" else "顶部追高止损派发",
                    "notional": round(tot_lv, 2),
                })
            cells.append({
                "price_mid": lv["price_mid"],
                "buy_notional": round(bn, 1),
                "sell_notional": round(sn, 1),
                "delta": round(bn - sn, 1),
                "buy_count": lv["buy_count"],
                "sell_count": lv["sell_count"],
                "imbalance": imb,
                "is_poc": lk == poc_lk,
                "sweep": sweep_tag,
            })

        footprint_bars.append({
            "bar_idx": b_idx,
            "t_start": int(trs[0]["ts_ms"] // 1000),
            "t_end": int(trs[-1]["ts_ms"] // 1000),
            "end_ms": int(trs[-1]["ts_ms"]),
            "available_ms": available_ms,
            "o": round(o_px, 4),
            "h": round(h_px, 4),
            "l": round(l_px, 4),
            "c": round(c_px, 4),
            "trade_count": len(trs),
            "buy_notional": round(b_buy, 2),
            "sell_notional": round(b_sell, 2),
            "delta": round(bar_delta, 2),
            "cum_delta": round(cum_delta, 2),
            "poc": lvl_map[poc_lk]["price_mid"],
            "cells": cells,
        })

    # 2) 前后两半时段扩展 Profile 与「价值区偏移（Value Area Migration）」定量检测
    mid = n // 2
    early_prof = _compute_profile_segment(ordered[:mid], step)
    late_prof = _compute_profile_segment(ordered[mid:], step)
    full_prof = _compute_profile_segment(ordered, step)

    poc_shift_bps = ((late_prof["poc"] - early_prof["poc"]) / max(early_prof["poc"], 1e-9)) * 1e4
    ov_lo = max(early_prof["val"], late_prof["val"])
    ov_hi = min(early_prof["vah"], late_prof["vah"])
    union_span = max(1e-9, max(early_prof["vah"], late_prof["vah"]) - min(early_prof["val"], late_prof["val"]))
    overlap_pct = max(0.0, (ov_hi - ov_lo) / union_span * 100.0)

    if late_prof["poc"] > early_prof["poc"] and late_prof["val"] >= early_prof["val"] and poc_shift_bps >= 4.0:
        mig_dir = "up_shift"
        mig_cn = "价值区向上迁移（主动买盘推升重心）"
    elif late_prof["poc"] < early_prof["poc"] and late_prof["vah"] <= early_prof["vah"] and poc_shift_bps <= -4.0:
        mig_dir = "down_shift"
        mig_cn = "价值区向下迁移（主动卖压压低重心）"
    else:
        mig_dir = "overlap"
        mig_cn = "价值区重叠拉锯（多空均衡震荡）"

    return {
        "ok": True,
        "source": source,
        "venue": venue,
        "product_type": product,
        "data_kind": kind,
        "is_real_ticks": kind == "trade",
        "retrospective_only": True,
        "available_ms": available_ms,
        "tick_count": n,
        "span_minutes": round(span_ms / 60000.0, 1),
        "price_step": round(step, 5),
        "price_min": round(p_min, 4),
        "price_max": round(p_max, 4),
        "footprint_bars": footprint_bars,
        "stop_sweeps": stop_sweeps[:8],
        "full_profile": full_prof,
        "va_migration": {
            "direction": mig_dir,
            "label_cn": mig_cn,
            "poc_shift_bps": round(poc_shift_bps, 2),
            "overlap_pct": round(overlap_pct, 1),
            "early": {"val": early_prof["val"], "poc": early_prof["poc"], "vah": early_prof["vah"], "net_delta": early_prof["net_delta"]},
            "late": {"val": late_prof["val"], "poc": late_prof["poc"], "vah": late_prof["vah"], "net_delta": late_prof["net_delta"]},
        },
    }


def run_footprint_analysis_service(
    *,
    symbol: str = "BTCUSDT",
    limit: int = 3000,
    num_bars: int = 16,
    force_fetch: bool = False,
    preferred_venue: str | None = None,
    product_type: str | None = None,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
    trades_override: Sequence[dict[str, Any]] | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> dict[str, Any]:
    """按场所与产品读取同一批次，缺少对应数据时明确标注离线基准。"""
    sym = str(symbol or "BTCUSDT").strip().upper()
    if trades_override is not None and len(trades_override) >= 60:
        return build_footprint_and_va_migration(trades_override, num_bars=num_bars, source="caller_supplied_ticks")

    scope = footprint_scope(sym, preferred_venue, product_type)
    if scope is None:
        return {"ok": False, "error": "渠道或产品与标的不符"}
    src = next((k for k, spec in _SOURCES.items() if spec[:2] == scope), "")
    trades: list[dict[str, Any]] = []
    observed_ms = None
    if src and not force_fetch:
        cached = load_agg_trades_from_warehouse(sym, limit=limit, db_path=db_path, source=src)
        if len(cached) >= 400:
            trades = cached
            observed_ms = cached[0]["observed_ms"]

    if src and not trades:
        fetched, fsrc = fetch_real_agg_trades(
            sym, limit=limit, http_get_json=http_get_json, preferred_venue=scope[0], product_type=scope[1],
        )
        if fetched:
            if fsrc == src:
                observed_ms = _store_observed_batch(
                    sym, fetched, source=fsrc, db_path=db_path, observed_ms=int(time.time()*1000),
                )
            if not observed_ms:
                return {"ok": False, "source": "mixed", "data_kind": "mixed", "is_real_ticks": False,
                        "venue": None, "product_type": None, "error": "成交来源、时间或标的不符"}
            trades = fetched

    if not trades:
        trades = generate_deterministic_tick_benchmark(sym, count=min(max(1200, int(limit)), 3000))
        src = "offline_tick_benchmark"

    collected = observed_ms if observed_ms is not None else int(time.time()*1000)
    res = build_footprint_and_va_migration(trades, num_bars=num_bars, source=src, observed_ms=collected)
    res["symbol"] = sym
    res["observed_ms"] = observed_ms
    if src == "offline_tick_benchmark":
        res["generated_ms"] = collected
    return res
