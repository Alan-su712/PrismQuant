"""多市场专业 K 线聚合与交易叠层服务（美股 Schwab/IBKR + Yahoo 回退 · 加密 Binance/Bybit/OKX 永续 + 1s WS 融合）。"""

from __future__ import annotations

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from quant_system.calendar import is_extended_23h_session
from quant_system.data.bars import Bar
from quant_system.io_utils import safe_read_json
from quant_system.paths import (
    ALPHA_STATE_PATH,
    PAPER_LEDGER_PATH,
    crypto_alpha_state_path,
)
from quant_system.runtime_config import CRYPTO_VENUE_IDS, TRADFI_VENUE_IDS, load_runtime_config

_VALID_SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{1,24}$")
_CRYPTO_VENUES = CRYPTO_VENUE_IDS
_TRADFI_VENUES = TRADFI_VENUE_IDS

_CRYPTO_INTERVALS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
    "1mo": 2592000,
}

_TRADFI_INTERVALS: dict[str, int] = {
    "1m": 60,
    "5m": 300,
    "15m": 900,
    "30m": 1800,
    "1h": 3600,
    "4h": 14400,
    "1d": 86400,
    "1w": 604800,
    "1mo": 2592000,
}

_YAHOO_RANGE_BY_INTERVAL: dict[str, tuple[str, str]] = {
    "1m": ("1m", "7d"),
    "5m": ("5m", "1mo"),
    "15m": ("15m", "1mo"),
    "30m": ("30m", "1mo"),
    "1h": ("60m", "2y"),
    "4h": ("60m", "2y"),
    "1d": ("1d", "5y"),
    "1w": ("1wk", "10y"),
    "1mo": ("1mo", "max"),
}

_TRADFI_PERP_YAHOO_ALIAS: dict[str, str] = {
    "XAUUSDT": "GC=F",
    "XAGUSDT": "SI=F",
}


def _http_get_bytes(
    url: str,
    *,
    timeout: float = 6.0,
    max_bytes: int = 2 * 1024 * 1024,
    extra_headers: dict[str, str] | None = None,
) -> bytes:
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismQuant/0.10",
        "Accept": "application/json,text/csv,*/*",
    }
    if extra_headers:
        for hk, hv in extra_headers.items():
            if hk and hv is not None:
                headers[str(hk)] = str(hv)
    from quant_system.net.market_proxy import public_bytes
    return public_bytes(url, timeout, headers, max_bytes)


def _parse_custom_kline_payload(
    payload: Any,
    *,
    fmt: str = "auto",
    limit: int = 180,
) -> list[dict[str, Any]]:
    """通用自定义 JSON K 线解析器，自动兼容标准对象数组、Binance/OKX 二维数组、TradingView UDF 列式及常见嵌套包裹。"""
    data = payload
    if isinstance(data, dict):
        for wrap_key in ("candles", "klines", "bars", "values", "results", "data"):
            cand = data.get(wrap_key)
            if isinstance(cand, (list, dict)):
                data = cand
                break

    out: list[dict[str, Any]] = []
    mode = str(fmt or "auto").strip().lower()

    # 1) TradingView UDF 列式: {"t": [...], "o": [...], "h": [...], "l": [...], "c": [...], "v": [...]}
    if isinstance(data, dict) and (mode in {"auto", "tv_udf"}) and isinstance(data.get("t"), list) and isinstance(data.get("c"), list):
        ts_arr = data.get("t") or []
        o_arr = data.get("o") or data.get("open") or data.get("c") or []
        h_arr = data.get("h") or data.get("high") or data.get("c") or []
        l_arr = data.get("l") or data.get("low") or data.get("c") or []
        c_arr = data.get("c") or data.get("close") or []
        v_arr = data.get("v") or data.get("volume") or []
        n = min(len(ts_arr), len(c_arr))
        for i in range(n):
            t_sec = _iso_to_epoch(ts_arr[i])
            if t_sec is None:
                continue
            try:
                c = float(c_arr[i])
                o = float(o_arr[i]) if i < len(o_arr) and o_arr[i] is not None else c
                h = float(h_arr[i]) if i < len(h_arr) and h_arr[i] is not None else max(o, c)
                l = float(l_arr[i]) if i < len(l_arr) and l_arr[i] is not None else min(o, c)
                v = float(v_arr[i]) if i < len(v_arr) and v_arr[i] is not None else 0.0
            except (TypeError, ValueError):
                continue
            if c <= 0.0 or h <= 0.0 or l <= 0.0:
                continue
            out.append({"t": t_sec, "o": round(o, 6), "h": round(max(h, o, c), 6), "l": round(min(l, o, c), 6), "c": round(c, 6), "v": round(max(0.0, v), 4)})
    elif isinstance(data, list):
        for row in data:
            # 2) Binance / OKX / Bybit 二维数组: [ts_ms, open, high, low, close, volume, ...]
            if isinstance(row, list) and len(row) >= 5 and mode in {"auto", "binance_array"}:
                t_sec = _iso_to_epoch(row[0])
                if t_sec is None:
                    continue
                try:
                    o = float(row[1])
                    h = float(row[2])
                    l = float(row[3])
                    c = float(row[4])
                    v = float(row[5]) if len(row) > 5 and row[5] is not None else 0.0
                except (TypeError, ValueError):
                    continue
                if c <= 0.0 or h <= 0.0 or l <= 0.0:
                    continue
                out.append({"t": t_sec, "o": round(o, 6), "h": round(max(h, o, c), 6), "l": round(min(l, o, c), 6), "c": round(c, 6), "v": round(max(0.0, v), 4)})
            # 3) 标准对象数组: {"t"|"time"|"timestamp"|"datetime"|"date", "o"|"open", ...}
            elif isinstance(row, dict) and mode in {"auto", "ohlcv_json"}:
                raw_t = (
                    row.get("t")
                    if row.get("t") is not None
                    else (
                        row.get("time")
                        if row.get("time") is not None
                        else (
                            row.get("timestamp")
                            if row.get("timestamp") is not None
                            else (row.get("datetime") if row.get("datetime") is not None else row.get("date"))
                        )
                    )
                )
                t_sec = _iso_to_epoch(raw_t)
                if t_sec is None:
                    continue
                try:
                    c_raw = row.get("c") if row.get("c") is not None else row.get("close")
                    if c_raw is None:
                        continue
                    c = float(c_raw)
                    o_raw = row.get("o") if row.get("o") is not None else row.get("open")
                    h_raw = row.get("h") if row.get("h") is not None else row.get("high")
                    l_raw = row.get("l") if row.get("l") is not None else row.get("low")
                    v_raw = row.get("v") if row.get("v") is not None else row.get("volume")
                    o = float(o_raw) if o_raw is not None else c
                    h = float(h_raw) if h_raw is not None else max(o, c)
                    l = float(l_raw) if l_raw is not None else min(o, c)
                    v = float(v_raw) if v_raw is not None else 0.0
                except (TypeError, ValueError):
                    continue
                if c <= 0.0 or h <= 0.0 or l <= 0.0:
                    continue
                out.append({"t": t_sec, "o": round(o, 6), "h": round(max(h, o, c), 6), "l": round(min(l, o, c), 6), "c": round(c, 6), "v": round(max(0.0, v), 4)})

    # 按时间戳升序去重，兼容倒序接口（如 Twelve Data / OKX）
    dedup: dict[int, dict[str, Any]] = {}
    for bar in out:
        dedup[bar["t"]] = bar
    ordered = [dedup[k] for k in sorted(dedup.keys())]
    return ordered[-limit:]


def _fetch_twelvedata_candles(
    symbol: str,
    interval: str,
    limit: int,
    *,
    api_key: str,
    http_get: Callable[[str, float], bytes] | None = None,
    timeout: float = 6.0,
) -> list[dict[str, Any]]:
    """Twelve Data 官方 /time_series K 线适配器。"""
    if not api_key:
        raise ValueError("Twelve Data 需要配置 API Key（可在设置页安全录入）")
    iv_map = {"1m": "1min", "5m": "5min", "15m": "15min", "30m": "30min", "1h": "1h", "4h": "4h", "1d": "1day", "1w": "1week", "1mo": "1month"}
    td_iv = iv_map.get(interval, "15min")
    qs = urllib.parse.urlencode({"symbol": symbol.upper(), "interval": td_iv, "outputsize": limit, "apikey": api_key})
    url = f"https://api.twelvedata.com/time_series?{qs}"
    raw_bytes = http_get(url, timeout) if http_get is not None else _http_get_bytes(url, timeout=timeout)
    doc = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    if isinstance(doc, dict) and doc.get("status") == "error":
        raise RuntimeError(str(doc.get("message") or "Twelve Data API error"))
    return _parse_custom_kline_payload(doc, fmt="ohlcv_json", limit=limit)


def _fetch_polygon_candles(
    symbol: str,
    interval: str,
    limit: int,
    *,
    api_key: str,
    http_get: Callable[[str, float], bytes] | None = None,
    timeout: float = 6.0,
) -> list[dict[str, Any]]:
    """Polygon.io / Massive 官方 /v2/aggs 聚合 K 线适配器。"""
    if not api_key:
        raise ValueError("Polygon.io 需要配置 API Key（可在设置页安全录入）")
    span_map = {
        "1m": (1, "minute", 7),
        "5m": (5, "minute", 30),
        "15m": (15, "minute", 60),
        "30m": (30, "minute", 120),
        "1h": (1, "hour", 365),
        "4h": (4, "hour", 730),
        "1d": (1, "day", 1825),
        "1w": (1, "week", 3650),
        "1mo": (1, "month", 7300),
    }
    mult, span, days_back = span_map.get(interval, (15, "minute", 30))
    now_d = datetime.now(timezone.utc).date()
    from_d = (now_d - timedelta(days=days_back)).isoformat()
    to_d = now_d.isoformat()
    sym_q = urllib.parse.quote(symbol.upper(), safe=".-")
    qs = urllib.parse.urlencode({"adjusted": "true", "sort": "asc", "limit": max(limit, 240), "apiKey": api_key})
    url = f"https://api.polygon.io/v2/aggs/ticker/{sym_q}/range/{mult}/{span}/{from_d}/{to_d}?{qs}"
    raw_bytes = http_get(url, timeout) if http_get is not None else _http_get_bytes(url, timeout=timeout)
    doc = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    if isinstance(doc, dict) and doc.get("status") == "ERROR":
        raise RuntimeError(str(doc.get("error") or "Polygon API error"))
    return _parse_custom_kline_payload(doc, fmt="ohlcv_json", limit=limit)


def _fetch_custom_kline_candles(
    url_template: str,
    symbol: str,
    interval: str,
    limit: int,
    *,
    fmt: str = "auto",
    auth_header: str = "Authorization",
    api_key: str = "",
    http_get: Callable[[str, float], bytes] | None = None,
    timeout: float = 6.0,
) -> list[dict[str, Any]]:
    """接入用户自定义 HTTP JSON K 线端点（带 SSRF 安全护栏与多格式自动识别）。"""
    from quant_system.settings_service import validate_custom_kline_url

    tpl = str(url_template or "").strip()
    if not tpl:
        raise ValueError("请先在设置中填写自定义 K 线数据源 URL")
    ok_u, err_u = validate_custom_kline_url(tpl)
    if not ok_u:
        raise ValueError(err_u)

    sym_q = urllib.parse.quote(symbol.upper(), safe=".-^=")
    iv_q = urllib.parse.quote(interval, safe="")
    has_placeholder = any(p in tpl for p in ("{symbol}", "{SYMBOL}", "{interval}", "{INTERVAL}", "{limit}", "{LIMIT}"))
    url = (
        tpl.replace("{symbol}", sym_q)
        .replace("{SYMBOL}", sym_q)
        .replace("{interval}", iv_q)
        .replace("{INTERVAL}", iv_q)
        .replace("{limit}", str(limit))
        .replace("{LIMIT}", str(limit))
    )
    if not has_placeholder:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}{urllib.parse.urlencode({'symbol': symbol.upper(), 'interval': interval, 'limit': limit})}"

    extra_headers: dict[str, str] = {}
    ah = str(auth_header or "Authorization").strip()
    if api_key:
        if ah.lower().startswith("query:"):
            qname = ah.split(":", 1)[1].strip() or "apikey"
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}{urllib.parse.urlencode({qname: api_key})}"
        elif ah.lower() == "authorization":
            low = api_key.lower()
            extra_headers["Authorization"] = api_key if low.startswith(("bearer ", "basic ", "apikey ")) else f"Bearer {api_key}"
        else:
            extra_headers[ah] = api_key

    raw_bytes = (
        http_get(url, timeout)
        if http_get is not None
        else _http_get_bytes(url, timeout=timeout, extra_headers=extra_headers)
    )
    doc = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    return _parse_custom_kline_payload(doc, fmt=fmt, limit=limit)


def _fetch_binance_vision_klines(
    symbol: str,
    interval: str,
    limit: int,
    *,
    http_get: Callable[[str, float], bytes] | None = None,
    timeout: float = 6.0,
) -> list[dict[str, Any]]:
    """币安官方免地域限制公共行情镜像（data-api.binance.vision），绕开 fapi HTTP 451 拦截。"""
    bn_iv = "1M" if interval == "1mo" else interval
    qs = urllib.parse.urlencode({"symbol": symbol.upper(), "interval": bn_iv, "limit": min(1000, max(30, limit))})
    url = f"https://data-api.binance.vision/api/v3/klines?{qs}"
    if http_get is not None:
        raw_bytes = http_get(url, timeout)
    else:
        last_err: Exception | None = None
        raw_bytes = b""
        for attempt in range(2):
            try:
                raw_bytes = _http_get_bytes(url, timeout=timeout)
                last_err = None
                break
            except Exception as err:  # noqa: BLE001
                last_err = err
                if attempt == 0:
                    time.sleep(0.25)
        if last_err is not None:
            raise last_err
    rows = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) < 6:
            continue
        try:
            t_sec = int(float(row[0]) / 1000.0)
            o, h, l, c, v = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
            qv = float(row[7]) if len(row) > 7 and row[7] is not None else 0.0
            n_trades = int(float(row[8])) if len(row) > 8 and row[8] is not None else 0
            tbv = float(row[9]) if len(row) > 9 and row[9] is not None else 0.0
            tbqv = float(row[10]) if len(row) > 10 and row[10] is not None else 0.0
        except (TypeError, ValueError):
            continue
        if c <= 0.0 or h <= 0.0 or l <= 0.0 or t_sec <= 0:
            continue
        item: dict[str, Any] = {
            "t": t_sec,
            "o": round(o, 6),
            "h": round(max(h, o, c), 6),
            "l": round(min(l, o, c), 6),
            "c": round(c, 6),
            "v": round(max(0.0, v), 4),
        }
        if qv > 0.0:
            item["qv"] = round(qv, 4)
        if n_trades > 0:
            item["n"] = n_trades
        if tbv > 0.0 or (v > 0.0 and len(row) > 9):
            item["tbv"] = round(max(0.0, min(v, tbv)), 4)
        if tbqv > 0.0:
            item["tbqv"] = round(max(0.0, tbqv), 4)
        out.append(item)
    return out[-limit:]

_CACHE_LOCK = threading.Lock()
_SCHWAB_INTRADAY = OrderedDict()
_HISTORY_LOCKS = [threading.Lock() for _ in range(32)]


def _schwab_intraday(client, symbol, now, extended, path, frequency, days):
    # 小时和四小时共用半小时原始柱。按源、时段和代理隔离，不推测休市日缺口。
    from quant_system.net.market_proxy import market_proxy
    key = (symbol, extended, str(path), market_proxy(), type(client), frequency, days)
    start = now - timedelta(days=days)

    def fetch(since):
        return client.intraday_bars(symbol, since, now, frequency_minutes=frequency,
                                    need_extended_hours=extended)

    with _HISTORY_LOCKS[hash(key) % len(_HISTORY_LOCKS)]:
        with _CACHE_LOCK:
            hit = _SCHWAB_INTRADAY.get(key)
        tick = time.monotonic()
        if hit and tick - hit[0] < 8:
            return hit[2]
        rows = None
        # 仅在两个已收盘柱完全一致、上一末柱仍在时拼接。最多九十秒重新核对全量。
        if hit and tick - hit[1] < 90 and len(hit[2]) >= 4:
            _, full_at, old = hit
            tail = fetch(old[-3].timestamp)
            if (tail and len(tail) >= 3 and tail[:2] == old[-3:-1]
                    and tail[2].timestamp == old[-1].timestamp
                    and all(b.symbol == symbol and a.timestamp < b.timestamp <= now
                            for a, b in zip(tail, tail[1:]))):
                rows = [r for r in old[:-3] if r.timestamp >= start] + tail
        if rows is None:
            rows = fetch(start)
            full_at = time.monotonic()
        if rows and all(r.symbol == symbol for r in rows):
            with _CACHE_LOCK:
                _SCHWAB_INTRADAY[key] = (time.monotonic(), full_at, rows)
                _SCHWAB_INTRADAY.move_to_end(key)
                if len(_SCHWAB_INTRADAY) > 48:
                    _SCHWAB_INTRADAY.popitem(last=False)
        return rows


_KLINE_CACHE: OrderedDict[tuple[str, str, str, str, int], tuple[float, dict[str, Any]]] = OrderedDict()
_MAX_CACHE_ENTRIES = 128


def _cache_ttl_sec(interval: str) -> float:
    if interval in {"1m", "5m"}:
        return 8.0
    if interval in {"15m", "30m", "1h"}:
        return 20.0
    return 60.0


def _iso_to_epoch(raw: Any) -> int | None:
    if isinstance(raw, (int, float)):
        val = float(raw)
        if val > 1e12:
            val /= 1000.0
        return int(val) if val > 0 else None
    text = str(raw or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return int(dt.timestamp())
    except ValueError:
        return None


def _bar_to_candle(b: Bar) -> dict[str, Any] | None:
    ts = b.timestamp
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    t_sec = int(ts.timestamp())
    o = float(b.open)
    h = float(b.high)
    l = float(b.low)
    c = float(b.close)
    v = max(0.0, float(b.volume))
    if c <= 0.0 or h <= 0.0 or l <= 0.0:
        return None
    if o <= 0.0:
        o = c
    return {
        "t": t_sec,
        "o": round(o, 6),
        "h": round(max(h, o, c), 6),
        "l": round(min(l, o, c), 6),
        "c": round(c, 6),
        "v": round(v, 4),
    }


def resample_bars(bars: Sequence[Bar], interval: str) -> list[dict[str, Any]]:
    """将细粒度 Bar 序列严格按因果时间桶聚合成目标周期 OHLCV 蜡烛列表。"""
    step = _TRADFI_INTERVALS.get(interval) or _CRYPTO_INTERVALS.get(interval) or 900
    ordered = sorted(bars, key=lambda x: x.timestamp)
    buckets: dict[int, dict[str, Any]] = {}
    for b in ordered:
        c = _bar_to_candle(b)
        if c is None:
            continue
        if interval == "1mo":
            dt = datetime.fromtimestamp(c["t"], tz=timezone.utc).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            b_ts = int(dt.timestamp())
        elif interval == "1w":
            dt = datetime.fromtimestamp(c["t"], tz=timezone.utc)
            monday = (dt - timedelta(days=dt.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
            b_ts = int(monday.timestamp())
        elif interval == "1d":
            dt = datetime.fromtimestamp(c["t"], tz=timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            b_ts = int(dt.timestamp())
        else:
            b_ts = (c["t"] // step) * step

        cur = buckets.get(b_ts)
        if cur is None:
            buckets[b_ts] = {
                "t": b_ts,
                "o": c["o"],
                "h": c["h"],
                "l": c["l"],
                "c": c["c"],
                "v": c["v"],
            }
        else:
            cur["h"] = round(max(cur["h"], c["h"]), 6)
            cur["l"] = round(min(cur["l"], c["l"]), 6)
            cur["c"] = c["c"]
            cur["v"] = round(cur["v"] + c["v"], 4)

    return [buckets[k] for k in sorted(buckets.keys())]


def _fetch_yahoo_chart_candles(
    symbol: str,
    interval: str,
    limit: int,
    *,
    http_get: Callable[[str, float], bytes] | None = None,
    timeout: float = 6.0,
    include_pre_post: bool = False,
) -> list[dict[str, Any]]:
    """无密钥公共只读美股 K 线回退源（Yahoo query1/query2 双主机轮询重试 + httpx TLS 容错）。"""
    y_iv, y_rng = _YAHOO_RANGE_BY_INTERVAL.get(interval, ("15m", "1mo"))
    sym_q = urllib.parse.quote(symbol.upper(), safe=".-^=")
    pre_post_flag = "true" if include_pre_post else "false"
    hosts = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")
    raw_bytes = b""
    last_err: Exception | None = None
    for idx, host in enumerate(hosts):
        url = (
            f"https://{host}/v8/finance/chart/{sym_q}"
            f"?interval={y_iv}&range={y_rng}&includePrePost={pre_post_flag}"
        )
        try:
            if http_get is not None:
                raw_bytes = http_get(url, timeout)
            else:
                raw_bytes = _http_get_bytes(url, timeout=timeout)
            last_err = None
            break
        except Exception as err:  # noqa: BLE001
            last_err = err
            if http_get is not None:
                break
            if idx == 0:
                time.sleep(0.2)
    if last_err is not None:
        raise last_err

    doc = json.loads(raw_bytes.decode("utf-8", errors="replace"))
    results = ((doc.get("chart") or {}).get("result") or []) if isinstance(doc, dict) else []
    if not results or not isinstance(results[0], dict):
        return []
    r0 = results[0]
    timestamps = r0.get("timestamp") or []
    quotes = ((r0.get("indicators") or {}).get("quote") or [{}])[0] or {}
    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    vols = quotes.get("volume") or []

    out: list[dict[str, Any]] = []
    n = min(len(timestamps), len(closes))
    for i in range(n):
        c_val = closes[i]
        if c_val is None:
            continue
        try:
            c = float(c_val)
            o = float(opens[i]) if i < len(opens) and opens[i] is not None else c
            h = float(highs[i]) if i < len(highs) and highs[i] is not None else max(o, c)
            l = float(lows[i]) if i < len(lows) and lows[i] is not None else min(o, c)
            v = float(vols[i]) if i < len(vols) and vols[i] is not None else 0.0
            t_sec = int(timestamps[i])
        except (TypeError, ValueError):
            continue
        if c <= 0.0 or h <= 0.0 or l <= 0.0 or t_sec <= 0:
            continue
        out.append({
            "t": t_sec,
            "o": round(o, 6),
            "h": round(max(h, o, c), 6),
            "l": round(min(l, o, c), 6),
            "c": round(c, 6),
            "v": round(max(0.0, v), 4),
        })
    if interval == "4h" and out:
        y_bars = [
            Bar(
                symbol=symbol.upper(),
                timestamp=datetime.fromtimestamp(x["t"], tz=timezone.utc),
                open=x["o"],
                high=x["h"],
                low=x["l"],
                close=x["c"],
                volume=x["v"],
            )
            for x in out
        ]
        return resample_bars(y_bars, "4h")[-limit:]
    return out[-limit:]


def _build_crypto_overlays(
    venue: str,
    symbol: str,
    *,
    alpha_state_path: Path | None = None,
) -> dict[str, Any]:
    """从 Alpha-X 状态账本提取当前合约的活跃持仓价位线与历史平仓买卖点标记。"""
    st_path = alpha_state_path or crypto_alpha_state_path(venue)
    st = safe_read_json(st_path, default={})
    if not isinstance(st, dict):
        return {"position": None, "markers": []}

    sym_u = symbol.upper()
    pos_raw = (st.get("positions") or {}).get(sym_u)
    pos_overlay = None
    markers: list[dict[str, Any]] = []

    if isinstance(pos_raw, dict) and float(pos_raw.get("quantity") or 0.0) > 0.0:
        side = str(pos_raw.get("side") or "LONG").upper()
        stop_lbl = (
            "TRAIL"
            if pos_raw.get("partial_tp_taken")
            else ("BE" if pos_raw.get("breakeven_armed") else "SL")
        )
        pos_overlay = {
            "side": side,
            "leverage": int(pos_raw.get("leverage") or 1),
            "quantity": float(pos_raw.get("quantity") or 0.0),
            "entry": float(pos_raw.get("entry_price") or 0.0),
            "stop": float(pos_raw.get("server_stop_price") or 0.0),
            "stop_label": stop_lbl,
            "tp": float(pos_raw.get("take_profit_price") or 0.0),
            "liq": float(pos_raw.get("liquidation_price") or 0.0),
            "unrealized_pnl_usd": round(float(pos_raw.get("unrealized_pnl_usd") or 0.0), 2),
            "roe_pct": round(float(pos_raw.get("roe_pct") or 0.0), 2),
        }
        open_t = _iso_to_epoch(pos_raw.get("opened_utc"))
        if open_t and pos_overlay["entry"] > 0:
            markers.append({
                "t": open_t,
                "price": pos_overlay["entry"],
                "side": "BUY" if side == "LONG" else "SELL",
                "text": f"{side} {pos_overlay['leverage']}x",
            })

    for tr in (st.get("closed_trades") or [])[-80:]:
        if not isinstance(tr, dict) or str(tr.get("symbol") or "").upper() != sym_u:
            continue
        ct = _iso_to_epoch(tr.get("closed_utc"))
        exit_px = float(tr.get("exit_price") or 0.0)
        pnl = float(tr.get("pnl_usd") or 0.0)
        side = str(tr.get("side") or "LONG").upper()
        if ct and exit_px > 0:
            markers.append({
                "t": ct,
                "price": exit_px,
                "side": "SELL" if side == "LONG" else "BUY",
                "text": f"CLOSE {pnl:+.1f}$",
                "pnl_usd": round(pnl, 2),
            })

    markers.sort(key=lambda m: m["t"])
    return {"position": pos_overlay, "markers": markers[-30:]}


def _resolve_tradfi_default_stop_pct(
    runtime_config_path: Path | None = None,
    default_stop_loss_pct: float | None = None,
) -> float:
    """解析美股模拟盘默认追踪止损比例（兼容 risk_overrides / strategy_overrides，兜底 8.5%）。"""
    raw = default_stop_loss_pct
    if raw is None:
        try:
            rt_cfg = load_runtime_config(runtime_config_path)
            ro = rt_cfg.risk_overrides if isinstance(rt_cfg.risk_overrides, dict) else {}
            so = rt_cfg.strategy_overrides if isinstance(rt_cfg.strategy_overrides, dict) else {}
            raw = ro.get("intraday_stop_loss_pct")
            if raw is None:
                raw = so.get("hard_stop_max_pct")
        except Exception:  # noqa: BLE001
            raw = None
    try:
        pct = float(raw) if raw is not None else 0.085
    except (TypeError, ValueError):
        pct = 0.085
    if pct > 1.0:
        pct = pct / 100.0
    if pct <= 0.0:
        pct = 0.085
    return min(0.50, max(0.005, pct))


def _build_tradfi_overlays(
    symbol: str,
    *,
    paper_ledger_path: Path | None = None,
    alpha_state_path: Path | None = None,
    runtime_config_path: Path | None = None,
    default_stop_loss_pct: float | None = None,
) -> dict[str, Any]:
    """从传统美股模拟盘账本与策略状态提取持仓均价/止损线与历史买卖成交箭头。"""
    led = safe_read_json(paper_ledger_path or PAPER_LEDGER_PATH, default={})
    ast = safe_read_json(alpha_state_path or ALPHA_STATE_PATH, default={})
    sym_u = symbol.upper()
    pos_overlay = None
    markers: list[dict[str, Any]] = []

    if isinstance(led, dict):
        pos_raw = (led.get("positions") or {}).get(sym_u)
        qty_val = (
            float(pos_raw.get("quantity") if pos_raw.get("quantity") is not None else (pos_raw.get("qty") or 0.0))
            if isinstance(pos_raw, dict)
            else 0.0
        )
        if isinstance(pos_raw, dict) and qty_val > 0.0:
            entry = float(
                pos_raw.get("avg_price")
                or pos_raw.get("avg_cost")
                or pos_raw.get("entry_price")
                or 0.0
            )
            stop_px = 0.0
            stop_label = "SL"
            tp_px = 0.0
            apos = (ast.get("positions") or {}).get(sym_u) if isinstance(ast, dict) else None
            if isinstance(apos, dict):
                explicit_sl = float(apos.get("stop_price") or 0.0)
                explicit_trail = float(apos.get("trailing_stop") or 0.0)
                if explicit_sl > 0.0:
                    stop_px = explicit_sl
                    stop_label = "SL"
                elif explicit_trail > 0.0:
                    stop_px = explicit_trail
                    stop_label = "TRAIL"
                tp_px = float(apos.get("target_price") or apos.get("take_profit") or 0.0)
            if stop_px <= 0.0:
                explicit_sl = float(pos_raw.get("stop_price") or 0.0)
                explicit_trail = float(pos_raw.get("trailing_stop") or 0.0)
                if explicit_sl > 0.0:
                    stop_px = explicit_sl
                    stop_label = "SL"
                elif explicit_trail > 0.0:
                    stop_px = explicit_trail
                    stop_label = "TRAIL"
            if stop_px <= 0.0:
                hwm_raw = (
                    (apos.get("high_water_mark") if isinstance(apos, dict) else None)
                    or pos_raw.get("high_water_mark")
                    or 0.0
                )
                hwm = float(hwm_raw or 0.0)
                if hwm > 0.0:
                    stop_pct = _resolve_tradfi_default_stop_pct(
                        runtime_config_path=runtime_config_path,
                        default_stop_loss_pct=default_stop_loss_pct,
                    )
                    anchor = max(hwm, entry) if entry > 0.0 else hwm
                    stop_px = max(0.01, anchor * (1.0 - stop_pct))
                    stop_label = "TRAIL"
            pos_overlay = {
                "side": "LONG",
                "leverage": 1,
                "quantity": qty_val,
                "entry": round(entry, 4),
                "stop": round(stop_px, 4) if stop_px > 0 else 0.0,
                "stop_label": stop_label,
                "tp": round(tp_px, 4) if tp_px > 0 else 0.0,
                "liq": 0.0,
                "unrealized_pnl_usd": 0.0,
                "roe_pct": 0.0,
            }

        for fl in (led.get("fills") or [])[-120:]:
            if not isinstance(fl, dict) or str(fl.get("symbol") or "").upper() != sym_u:
                continue
            ft = _iso_to_epoch(fl.get("timestamp"))
            px = float(fl.get("price") or 0.0)
            sd = str(fl.get("side") or "BUY").upper()
            qty = float(fl.get("quantity") or 0.0)
            if ft and px > 0:
                markers.append({
                    "t": ft,
                    "price": round(px, 4),
                    "side": "BUY" if sd == "BUY" else "SELL",
                    "text": f"{sd} {qty:.2f}",
                })

    markers.sort(key=lambda m: m["t"])
    return {"position": pos_overlay, "markers": markers[-40:]}


def _merge_live_ws_tick(candles: list[dict[str, Any]], venue: str, symbol: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """将 15s 内新鲜的 1s WebSocket 标记价平滑融入最后一根蜡烛，确保图价与盘口完全一致。"""
    ws_meta: dict[str, Any] = {"ws_connected": False, "ws_latency_ms": None}
    try:
        from quant_system.prism_core.realtime.ws_stream import get_realtime_feed, is_tick_fresh

        feed = get_realtime_feed(venue, auto_start=False)
        if feed is None:
            return candles, ws_meta
        st = feed.status()
        ws_meta["ws_connected"] = bool(st.get("connected"))
        ws_meta["ws_latency_ms"] = st.get("avg_latency_ms")
        snap = feed.snapshot(symbol)
        if snap is not None and candles:
            tick_d = snap.to_dict()
            if is_tick_fresh(tick_d, max_age_ms=15_000):
                px = float(tick_d.get("mark_price") or 0.0)
                if px > 0.0:
                    last = dict(candles[-1])
                    last["c"] = round(px, 6)
                    last["h"] = round(max(float(last["h"]), px), 6)
                    last["l"] = round(min(float(last["l"]), px), 6)
                    candles = list(candles[:-1]) + [last]
    except Exception:  # noqa: BLE001
        pass
    return candles, ws_meta


def fetch_market_klines(
    *,
    market: str = "crypto",
    symbol: str = "BTCUSDT",
    interval: str = "15m",
    venue: str | None = None,
    limit: int = 180,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    paper_ledger_path: Path | None = None,
    alpha_state_path: Path | None = None,
    crypto_state_path: Path | None = None,
    adapter_override: Any | None = None,
    equity_client_override: Any | None = None,
    yahoo_http_get: Callable[[str, float], bytes] | None = None,
    custom_http_get: Callable[[str, float], bytes] | None = None,
    source_override: str | None = None,
    custom_url_override: str | None = None,
    custom_format_override: str | None = None,
    custom_auth_header_override: str | None = None,
    api_key_override: str | None = None,
    fallback_override: bool | None = None,
    bypass_cache: bool = False,
    include_extended_hours: bool | None = None,
    include_overlays: bool = True,
) -> dict[str, Any]:
    """统一拉取传统美股或加密衍生品多周期 OHLCV K 线与 PrismQuant 交易叠层（支持自由选源与自定义 HTTP JSON 端点）。"""
    from quant_system.secrets_store import get_secret

    mkt = str(market or "crypto").strip().lower()
    if mkt not in {"crypto", "tradfi"}:
        mkt = "crypto"

    sym = str(symbol or ("BTCUSDT" if mkt == "crypto" else "SPY")).strip().upper()
    if not _VALID_SYMBOL_RE.match(sym):
        return {"ok": False, "error": f"非法的标的代码：{symbol!r}", "candles": []}

    iv = str(interval or "15m").strip().lower()
    if iv in {"1month", "month", "monthly"}:
        iv = "1mo"
    valid_ivs = _CRYPTO_INTERVALS if mkt == "crypto" else _TRADFI_INTERVALS
    if iv not in valid_ivs:
        iv = "15m" if mkt == "crypto" else "1d"

    lim = max(30, min(4096 if mkt == "tradfi" and iv == "1d" else 1000, int(limit or 500)))
    rt_cfg = load_runtime_config(runtime_config_path)

    allow_fallback = bool(rt_cfg.kline_fallback_enabled) if fallback_override is None else bool(fallback_override)

    if mkt == "crypto":
        pref_source = str(source_override or rt_cfg.crypto_kline_source or "auto").strip().lower()
        eff_venue = str(venue or (rt_cfg.venue if rt_cfg.venue in _CRYPTO_VENUES else "binance")).strip().lower()
        if eff_venue not in _CRYPTO_VENUES:
            eff_venue = "binance"
        if pref_source == "binance_futures":
            eff_venue = "binance"
        elif pref_source in _CRYPTO_VENUES:
            eff_venue = pref_source
        eff_custom_url = str(custom_url_override if custom_url_override is not None else rt_cfg.crypto_kline_custom_url).strip()
        eff_custom_fmt = str(custom_format_override or rt_cfg.crypto_kline_custom_format or "auto").strip().lower()
        eff_custom_ah = str(custom_auth_header_override or rt_cfg.crypto_kline_custom_auth_header or "Authorization").strip()
        eff_api_key = (
            str(api_key_override).strip()
            if api_key_override is not None
            else str(get_secret("kline_crypto_api_key", env_var="PRISMQUANT_CRYPTO_KLINE_KEY", path=secrets_path) or "").strip()
        )
    else:
        pref_source = str(source_override or rt_cfg.tradfi_kline_source or "auto").strip().lower()
        eff_venue = str(venue or (rt_cfg.venue if rt_cfg.venue in _TRADFI_VENUES else "schwab")).strip().lower()
        if eff_venue not in _TRADFI_VENUES:
            eff_venue = "schwab"
        if pref_source in _TRADFI_VENUES:
            eff_venue = pref_source
        eff_custom_url = str(custom_url_override if custom_url_override is not None else rt_cfg.tradfi_kline_custom_url).strip()
        eff_custom_fmt = str(custom_format_override or rt_cfg.tradfi_kline_custom_format or "auto").strip().lower()
        eff_custom_ah = str(custom_auth_header_override or rt_cfg.tradfi_kline_custom_auth_header or "Authorization").strip()
        eff_api_key = (
            str(api_key_override).strip()
            if api_key_override is not None
            else str(get_secret("kline_tradfi_api_key", env_var="PRISMQUANT_TRADFI_KLINE_KEY", path=secrets_path) or "").strip()
        )

    use_ext_hours = (
        bool(include_extended_hours)
        if include_extended_hours is not None
        else (
            mkt == "tradfi"
            and iv not in {"1d", "1w", "1mo"}
            and str(getattr(rt_cfg, "us_session_mode", "23h") or "23h").strip().lower() != "regular"
        )
    )
    cache_key = (mkt, f"{eff_venue}:{pref_source}:{eff_custom_url[:48]}:ext={int(use_ext_hours)}:fallback={int(allow_fallback)}",
                 sym, iv, lim)
    now_mono = time.monotonic()
    cached_base: dict[str, Any] | None = None
    no_overrides = (
        adapter_override is None
        and equity_client_override is None
        and yahoo_http_get is None
        and custom_http_get is None
        and source_override is None
        and custom_url_override is None
        and api_key_override is None
    )
    if not bypass_cache and no_overrides:
        with _CACHE_LOCK:
            hit = _KLINE_CACHE.get(cache_key)
            if hit is not None and (now_mono - hit[0]) < _cache_ttl_sec(iv):
                _KLINE_CACHE.move_to_end(cache_key)
                cached_base = hit[1]

    candles: list[dict[str, Any]] = []
    source = ""
    fetch_error = ""

    if cached_base is not None:
        candles = list(cached_base["candles"])
        source = str(cached_base["source"])
    elif mkt == "crypto":
        # 1) 优先处理显式自定义端点或 Binance Vision 镜像
        if pref_source == "custom":
            try:
                candles = _fetch_custom_kline_candles(
                    eff_custom_url,
                    sym,
                    iv,
                    lim,
                    fmt=eff_custom_fmt,
                    auth_header=eff_custom_ah,
                    api_key=eff_api_key,
                    http_get=custom_http_get,
                )
                if candles:
                    source = "custom_kline_live"
                else:
                    fetch_error = "custom: 返回 K 线数据为空"
            except Exception as c_err:  # noqa: BLE001
                fetch_error = f"custom: {type(c_err).__name__}: {c_err}"
        elif pref_source == "binance_vision":
            try:
                candles = _fetch_binance_vision_klines(sym, iv, lim, http_get=custom_http_get)
                if candles:
                    source = "binance_vision_live"
                else:
                    fetch_error = "binance_vision: 返回 K 线数据为空"
            except Exception as v_err:  # noqa: BLE001
                fetch_error = f"binance_vision: {type(v_err).__name__}: {v_err}"

        # 2) 原所永续适配器（auto 或任意已接入加密交易所，或 custom/vision 失败且允许回退）
        if not candles and (pref_source == "auto" or pref_source == "binance_futures" or pref_source in _CRYPTO_VENUES or allow_fallback):
            try:
                if adapter_override is not None:
                    ex = adapter_override
                else:
                    from quant_system.venues.perps.registry import get_omni_adapter

                    ex = get_omni_adapter(eff_venue, secrets_path=secrets_path)
                ex_iv = "1M" if (iv == "1mo" and eff_venue in {"binance", "bybit", "okx", "hyperliquid"}) else iv
                bars = ex.klines(sym, interval=ex_iv, limit=lim, closed_only=False)
                for b in bars or []:
                    c = _bar_to_candle(b)
                    if c is not None:
                        candles.append(c)
                candles = candles[-lim:]
                if candles:
                    source = f"{eff_venue}_futures_live"
                    fetch_error = ""
            except Exception as err:  # noqa: BLE001
                fetch_error = (f"{fetch_error} | " if fetch_error else "") + f"{type(err).__name__}: {err}"

        # 3) 容错回退 1：币安官方全球免 451 公共镜像 data-api.binance.vision
        if not candles and adapter_override is None and allow_fallback and pref_source != "binance_vision":
            try:
                candles = _fetch_binance_vision_klines(sym, iv, lim)
                if candles:
                    source = "binance_vision_live"
                    fetch_error = ""
            except Exception as v_err:  # noqa: BLE001
                fetch_error = (f"{fetch_error} | " if fetch_error else "") + f"vision: {type(v_err).__name__}"

        # 4) 容错回退 2：传统资产映射永续合约（如 AAPLUSDT / NVDAUSDT / XAUUSDT）映射回真实标的源
        if not candles and adapter_override is None and allow_fallback and sym.endswith("USDT"):
            mapped_sym = _TRADFI_PERP_YAHOO_ALIAS.get(sym, sym[:-4])
            if mapped_sym and _VALID_SYMBOL_RE.match(mapped_sym.replace("=", "")):
                try:
                    candles = _fetch_yahoo_chart_candles(mapped_sym, iv, lim, http_get=yahoo_http_get)
                    if candles:
                        source = "tradfi_perp_mirror"
                        fetch_error = ""
                except Exception:  # noqa: BLE001
                    pass
    else:
        # 传统美股：按用户所选数据源优先路由（custom / twelvedata / polygon / yahoo / schwab / ibkr / auto）
        now_utc = datetime.now(timezone.utc)
        if pref_source == "custom":
            try:
                candles = _fetch_custom_kline_candles(
                    eff_custom_url,
                    sym,
                    iv,
                    lim,
                    fmt=eff_custom_fmt,
                    auth_header=eff_custom_ah,
                    api_key=eff_api_key,
                    http_get=custom_http_get,
                )
                if candles:
                    source = "custom_kline_live"
                else:
                    fetch_error = "custom: 返回 K 线数据为空"
            except Exception as c_err:  # noqa: BLE001
                fetch_error = f"custom: {type(c_err).__name__}: {c_err}"
        elif pref_source == "twelvedata":
            try:
                candles = _fetch_twelvedata_candles(sym, iv, lim, api_key=eff_api_key, http_get=custom_http_get)
                if candles:
                    source = "twelvedata_live"
                else:
                    fetch_error = "twelvedata: 返回 K 线数据为空"
            except Exception as td_err:  # noqa: BLE001
                fetch_error = f"twelvedata: {type(td_err).__name__}: {td_err}"
        elif pref_source == "polygon":
            try:
                candles = _fetch_polygon_candles(sym, iv, lim, api_key=eff_api_key, http_get=custom_http_get)
                if candles:
                    source = "polygon_live"
                else:
                    fetch_error = "polygon: 返回 K 线数据为空"
            except Exception as pg_err:  # noqa: BLE001
                fetch_error = f"polygon: {type(pg_err).__name__}: {pg_err}"
        elif pref_source == "yahoo":
            try:
                candles = _fetch_yahoo_chart_candles(sym, iv, lim, http_get=yahoo_http_get, include_pre_post=use_ext_hours)
                if candles:
                    source = "yahoo_chart_fallback"
                else:
                    fetch_error = "yahoo: 返回 K 线数据为空"
            except Exception as y_err:  # noqa: BLE001
                fetch_error = f"yahoo: {type(y_err).__name__}: {y_err}"

        # 券商实时通道（auto 或任意已接入传统美股券商，或非券商源失败且允许回退）
        if not candles and (pref_source == "auto" or pref_source in _TRADFI_VENUES or allow_fallback):
            bars_eq: list[Bar] = []
            try:
                eq_cli = equity_client_override
                if eq_cli is None:
                    if eff_venue == "schwab":
                        from quant_system.broker.schwab_client import SchwabClient

                        eq_cli = SchwabClient()
                    else:
                        from quant_system.venues.factory import create_venue_client

                        eq_cli = create_venue_client(eff_venue, rt_cfg)
                if iv in {"1d", "1w", "1mo"}:
                    if iv == "1mo":
                        lookback = 7300
                    elif iv == "1w":
                        lookback = 3650
                    else:
                        lookback = max(760, int(lim * 1.6))
                        if lim > 1000:
                            lookback = min(lookback, (now_utc.date() - datetime(2022, 1, 1).date()).days + 1)
                    bars_eq = eq_cli.daily_bars(sym, days=lookback)
                else:
                    if iv in {"5m", "15m", "30m", "1h", "4h"} and hasattr(eq_cli, "intraday_bars"):
                        freq_min = 5 if iv == "5m" else (15 if iv == "15m" else 30)
                        lookback_days = 45 if iv == "5m" else (90 if iv == "15m" else 240)
                        try:
                            if eff_venue == "schwab" and equity_client_override is None and not bypass_cache:
                                bars_eq = _schwab_intraday(eq_cli, sym, now_utc, use_ext_hours,
                                                           runtime_config_path, freq_min, lookback_days)
                            else:
                                bars_eq = eq_cli.intraday_bars(
                                    sym,
                                    now_utc - timedelta(days=lookback_days),
                                    now_utc,
                                    frequency_minutes=freq_min,
                                    need_extended_hours=use_ext_hours,
                                )
                        except TypeError:
                            bars_eq = eq_cli.intraday_bars(
                                sym,
                                now_utc - timedelta(days=lookback_days),
                                now_utc,
                                frequency_minutes=freq_min,
                            )
                        except Exception:
                            bars_eq = []
                    if not bars_eq:
                        # 三天连休后的夜盘仍需拿到上一个正常交易日。
                        lookback_days = 6 if iv in {"1m", "5m"} else 10
                        if iv == "1m" and eff_venue != "schwab":
                            lookback_days = 3
                        try:
                            bars_eq = eq_cli.minute_bars(
                                sym,
                                now_utc - timedelta(days=lookback_days),
                                now_utc,
                                need_extended_hours=use_ext_hours,
                            )
                        except TypeError:
                            bars_eq = eq_cli.minute_bars(sym, now_utc - timedelta(days=lookback_days), now_utc)
                    # 先校验底层分钟柱。聚合后的整点可能早于夜盘开市，不能按桶起点判断。
                    if eff_venue == "schwab" and bars_eq:
                        bars_eq = [bar for bar in bars_eq if is_extended_23h_session(bar.timestamp)]
                if bars_eq:
                    if any(str(getattr(bar, "symbol", "")).upper() != sym for bar in bars_eq):
                        raise ValueError("券商行情柱与请求标的不一致")
                    candles = resample_bars(bars_eq, iv)[-lim:]
                    source = f"{eff_venue}_broker_live"
                    fetch_error = ""
                    # 当分钟/小时周期回看深度受券商 10 日接口窗口限制时，在 auto+允许回退模式下用 Yahoo 更早历史前拼接补长
                    if (
                        iv in {"5m", "15m", "30m", "1h"}
                        and allow_fallback
                        and pref_source == "auto"
                        and equity_client_override is None
                        and len(candles) < min(lim, 240)
                    ):
                        try:
                            older_y = _fetch_yahoo_chart_candles(sym, iv, lim, http_get=yahoo_http_get, include_pre_post=use_ext_hours)
                            if older_y and candles:
                                cut_ts = candles[0]["t"]
                                prefix = [x for x in older_y if x["t"] < cut_ts]
                                if prefix:
                                    candles = (prefix + candles)[-lim:]
                                    source = f"mixed_{eff_venue}_yahoo"
                        except Exception:  # noqa: BLE001
                            pass
            except Exception as err:  # noqa: BLE001
                fetch_error = (f"{fetch_error} | " if fetch_error else "") + f"{eff_venue}: {type(err).__name__}: {err}"

        # Yahoo 无密钥热回退
        if not candles and allow_fallback and pref_source != "yahoo":
            try:
                candles = _fetch_yahoo_chart_candles(sym, iv, lim, http_get=yahoo_http_get, include_pre_post=use_ext_hours)
                if candles:
                    source = "yahoo_chart_fallback"
                    fetch_error = ""
            except Exception as y_err:  # noqa: BLE001
                fetch_error = (f"{fetch_error} | " if fetch_error else "") + f"yahoo: {type(y_err).__name__}: {y_err}"

    if candles and cached_base is None and no_overrides:
        with _CACHE_LOCK:
            _KLINE_CACHE[cache_key] = (now_mono, {"candles": list(candles), "source": source})
            _KLINE_CACHE.move_to_end(cache_key)
            while len(_KLINE_CACHE) > _MAX_CACHE_ENTRIES:
                _KLINE_CACHE.popitem(last=False)

    ws_meta: dict[str, Any] = {"ws_connected": False, "ws_latency_ms": None}
    if mkt == "crypto" and candles and adapter_override is None:
        candles, ws_meta = _merge_live_ws_tick(candles, eff_venue, sym)

    # 基础行情缓存只含柱和来源。账户叠层在取出缓存后按本次请求生成。
    overlays = {} if not include_overlays else (
        _build_crypto_overlays(eff_venue, sym, alpha_state_path=crypto_state_path)
        if mkt == "crypto"
        else _build_tradfi_overlays(
            sym,
            paper_ledger_path=paper_ledger_path,
            alpha_state_path=alpha_state_path,
            runtime_config_path=runtime_config_path,
        )
    )

    last_px = float(candles[-1]["c"]) if candles else 0.0
    first_open = float(candles[0]["o"]) if candles else 0.0
    change_pct = round(((last_px - first_open) / first_open * 100.0), 2) if first_open > 0 else 0.0

    # 美股活跃持仓的实时浮盈回填
    pos_ov = overlays.get("position")
    if mkt == "tradfi" and isinstance(pos_ov, dict) and last_px > 0 and pos_ov["entry"] > 0:
        qty = float(pos_ov.get("quantity") or 0.0)
        upnl = (last_px - pos_ov["entry"]) * qty
        pos_ov["unrealized_pnl_usd"] = round(upnl, 2)
        pos_ov["roe_pct"] = round((last_px - pos_ov["entry"]) / pos_ov["entry"] * 100.0, 2)

    # 附加轻量 4-State Gaussian HMM 体制背景带，供主 K 线图一键叠绘
    if include_overlays and len(candles) >= 28:
        try:
            from quant_system.research_os.service import compute_kline_regime_overlay

            overlays["hmm_regime"] = compute_kline_regime_overlay(candles, interval=iv, market=mkt)
        except Exception:  # noqa: BLE001
            overlays["hmm_regime"] = {"ok": False, "segments": [], "regimes": []}

    return {
        "ok": len(candles) > 0,
        "market": mkt,
        "venue": eff_venue,
        "symbol": sym,
        "interval": iv,
        "source": source or ("unavailable" if not candles else eff_venue),
        "error": fetch_error if not candles else "",
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "count": len(candles),
        "last_price": last_px,
        "change_pct": change_pct,
        "ws_connected": ws_meta["ws_connected"],
        "ws_latency_ms": ws_meta["ws_latency_ms"],
        "candles": candles,
        "overlays": overlays,
    }
