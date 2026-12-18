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
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, Sequence

import duckdb
import numpy as np

from quant_system.research_os.data_warehouse import (
    DEFAULT_WAREHOUSE_PATH,
    _bvc_classify_subbars,
    _fetch_yahoo_raw_bars,
    _resolve_active_crypto_venue,
    _to_okx_swap_inst_id,
    _try_fetch_active_tradfi_1m_bars,
    warehouse_connection,
)

_CREATE_AGG_SQL = """
CREATE TABLE IF NOT EXISTS agg_trades (
    symbol VARCHAR NOT NULL,
    agg_id BIGINT NOT NULL,
    ts_ms BIGINT NOT NULL,
    price DOUBLE NOT NULL,
    qty DOUBLE NOT NULL,
    quote_qty DOUBLE NOT NULL,
    is_buyer_maker BOOLEAN NOT NULL,
    source VARCHAR DEFAULT '',
    PRIMARY KEY (symbol, agg_id)
);
"""


@contextlib.contextmanager
def _connect_agg(db_path: Path = DEFAULT_WAREHOUSE_PATH) -> Iterator[duckdb.DuckDBPyConnection]:
    """重定向至带跨进程文件锁的 warehouse_connection，杜绝 Windows DuckDB 并发文件锁崩溃。"""
    with warehouse_connection(db_path) as con:
        con.execute(_CREATE_AGG_SQL)
        yield con


def _http_get_json(url: str, timeout: float = 8.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "PrismQuant-Footprint/2.1", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read(8 * 1024 * 1024).decode("utf-8", errors="replace"))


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
    bars_1m, src = (
        _try_fetch_active_tradfi_1m_bars(
            sym,
            days=7,
            preferred_venue=preferred_venue,
            broker_client=broker_client,
        )
        if allow_broker
        else ([], "")
    )
    if len(bars_1m) < 40:
        bars_1m = _fetch_yahoo_raw_bars(sym, "1m", "7d", http_get_json=http_get_json)
        src = "yahoo_1m_bvc"
    if len(bars_1m) < 40:
        return [], "unavailable"

    # 取最近一段覆盖完整多交易时段的高频 1m（每根拆为买/卖 2 笔微结构切片）
    max_mins = max(80, min(len(bars_1m), int(limit // 2)))
    classified = _bvc_classify_subbars(bars_1m[-max_mins:])
    ticks: list[dict[str, Any]] = []
    for b in classified:
        ts_ms = int(b["t"]) * 1000
        h, l, c = float(b["h"]), float(b["l"]), float(b["c"])
        buy_v = float(b.get("tbv") or 0.0)
        sell_v = float(b.get("sell_v") or 0.0)
        buy_px = round((c + h) * 0.5, 4)
        sell_px = round((c + l) * 0.5, 4)
        base_id = ts_ms * 2
        if buy_v > 0:
            ticks.append({
                "agg_id": base_id + 1,
                "ts_ms": ts_ms + 15000,
                "price": buy_px,
                "qty": round(buy_v, 4),
                "quote_qty": round(buy_v * buy_px, 2),
                "is_buyer_maker": False,
            })
        if sell_v > 0:
            ticks.append({
                "agg_id": base_id + 2,
                "ts_ms": ts_ms + 45000,
                "price": sell_px,
                "qty": round(sell_v, 4),
                "quote_qty": round(sell_v * sell_px, 2),
                "is_buyer_maker": True,
            })
    return ticks[-max(120, int(limit)):], src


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
    rows = ((payload.get("result") or {}).get("list")) or []
    out: list[dict[str, Any]] = []
    for idx, r in enumerate(rows):
        if not isinstance(r, dict):
            continue
        try:
            px = float(r.get("price") or 0.0)
            qty = float(r.get("size") or 0.0)
            ts_ms = int(float(r.get("time") or 0))
            side = str(r.get("side") or "").strip().lower()
            is_bm = side == "sell"
            exec_id = str(r.get("execId") or "")
            aid = int(exec_id) if exec_id.isdigit() else (ts_ms * 1000 + (idx % 1000))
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
    for idx, r in enumerate(rows):
        if not isinstance(r, dict):
            continue
        try:
            px = float(r.get("px") or 0.0)
            qty = float(r.get("sz") or 0.0)
            ts_ms = int(float(r.get("ts") or 0))
            side = str(r.get("side") or "").strip().lower()
            is_bm = side == "sell"
            tid = str(r.get("tradeId") or "")
            aid = int(tid) if tid.isdigit() else (ts_ms * 1000 + (idx % 1000))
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
    if venue == "bybit":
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
                    ts_ms = int(r["T"])
                    is_bm = bool(r["m"])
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
    source: str = "binance_vision_aggTrades",
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> int:
    if not trades:
        return 0
    sym = symbol.upper()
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
        )
        for t in trades
    ]
    with _connect_agg(db_path) as con:
        con.execute("BEGIN TRANSACTION")
        try:
            try:
                import pandas as pd

                df = pd.DataFrame(
                    rows,
                    columns=["symbol", "agg_id", "ts_ms", "price", "qty", "quote_qty", "is_buyer_maker", "source"],
                )
                con.register("_pq_agg_in", df)
                try:
                    con.execute("INSERT OR REPLACE INTO agg_trades SELECT * FROM _pq_agg_in")
                finally:
                    try:
                        con.unregister("_pq_agg_in")
                    except Exception:
                        pass
            except Exception:
                con.executemany(
                    "INSERT OR REPLACE INTO agg_trades VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    rows,
                )
            con.execute("COMMIT")
        except Exception:
            try:
                con.execute("ROLLBACK")
            except Exception:
                pass
            raise
    return len(rows)


def load_agg_trades_from_warehouse(
    symbol: str,
    *,
    limit: int = 4000,
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> list[dict[str, Any]]:
    if not db_path.is_file():
        return []
    with _connect_agg(db_path) as con:
        rows = con.execute(
            """
            SELECT agg_id, ts_ms, price, qty, quote_qty, is_buyer_maker, source
            FROM (
                SELECT * FROM agg_trades WHERE symbol = ? ORDER BY ts_ms DESC, agg_id DESC LIMIT ?
            ) sub
            ORDER BY ts_ms ASC, agg_id ASC
            """,
            [symbol.upper(), max(200, int(limit))],
        ).fetchall()
    return [
        {
            "agg_id": int(r[0]),
            "ts_ms": int(r[1]),
            "price": float(r[2]),
            "qty": float(r[3]),
            "quote_qty": float(r[4]),
            "is_buyer_maker": bool(r[5]),
            "source": str(r[6] or ""),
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
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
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
            "ts_ms": start_ms + i * int(rng.integers(900, 2700)),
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
) -> dict[str, Any]:
    """将真实逐笔成交构建为 ATAS 风格 Footprint 足迹矩阵 + 前后时段价值区偏移诊断。"""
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
                    "ts_sec": int(trs[0]["ts_ms"] // 1000),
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
        "is_real_ticks": source != "offline_tick_benchmark",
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
    db_path: Path = DEFAULT_WAREHOUSE_PATH,
    trades_override: Sequence[dict[str, Any]] | None = None,
    http_get_json: Callable[[str, float], Any] | None = None,
) -> dict[str, Any]:
    """加载真实逐笔成交（优先实时拉取并落盘 DuckDB，失败读本地仓，无数据时透明回退离线基准）并计算 Footprint 与价值区偏移。"""
    sym = str(symbol or "BTCUSDT").strip().upper()
    if trades_override is not None and len(trades_override) >= 60:
        return build_footprint_and_va_migration(trades_override, num_bars=num_bars, source="caller_supplied_ticks")

    trades: list[dict[str, Any]] = []
    src = ""
    if not force_fetch:
        cached = load_agg_trades_from_warehouse(sym, limit=limit, db_path=db_path)
        if len(cached) >= 400:
            trades = cached
            src = f"duckdb:{cached[-1].get('source') or 'aggTrades'}"

    if not trades:
        fetched, fsrc = fetch_real_agg_trades(sym, limit=limit, http_get_json=http_get_json)
        if fetched:
            upsert_agg_trades_to_warehouse(sym, fetched, source=fsrc, db_path=db_path)
            trades = fetched
            src = fsrc

    if not trades:
        trades = generate_deterministic_tick_benchmark(sym, count=min(max(1200, int(limit)), 3000))
        src = "offline_tick_benchmark"

    res = build_footprint_and_va_migration(trades, num_bars=num_bars, source=src)
    res["symbol"] = sym
    return res
