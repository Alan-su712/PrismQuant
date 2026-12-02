"""L2 数据基石：免费零密钥跨大类资产真实日线同步与严格日期交集对齐（Infra > Data > Model）。

严守三条数据铁律：
1. 物理隔离：仅读写 `.runtime/quant_system/cache/cross_asset_daily/`，绝不触碰封存的 `data_clean/` 与 `holdout/`；
2. 零前视（Zero Look-Ahead）：强制剔除今日未收盘日线（Yahoo 过滤 date >= today_utc，Binance 过滤 close_time_ms >= now_ms）；
3. 严禁错位拼接：所有跨大类海龟 CTA 与双资产配对必须通过 `align_series_by_date` 按真实交易日交集严格对齐。
"""

from __future__ import annotations

import csv
import json
import os
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from quant_system.paths import CROSS_ASSET_DAILY_DIR

TRADFI_CROSS_ASSET_SYMBOLS: tuple[str, ...] = (
    "SPY",  # 美股标普 500
    "QQQ",  # 美股纳指 100
    "GLD",  # 黄金 ETF
    "TLT",  # 20 年美债 ETF
    "IWM",  # 罗素 2000 小盘股
    "DBC",  # 大宗商品 ETF
    "KO",   # 可口可乐（经典消费配对）
    "PEP",  # 百事可乐（经典消费配对）
    "XOM",  # 埃克森美孚（经典能源配对）
    "CVX",  # 雪佛龙（经典能源配对）
)

CRYPTO_CROSS_ASSET_SYMBOLS: tuple[str, ...] = (
    "BTCUSDT",
    "ETHUSDT",
)

CTA_CROSS_ASSET_UNIVERSE: tuple[str, ...] = (
    "SPY",
    "QQQ",
    "GLD",
    "TLT",
    "IWM",
    "DBC",
    "BTCUSDT",
)

CLASSIC_PAIRS_UNIVERSE: tuple[tuple[str, str], ...] = (
    ("KO", "PEP"),
    ("XOM", "CVX"),
    ("BTCUSDT", "ETHUSDT"),
    ("SPY", "QQQ"),
)

_HTTP_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) PrismQuant/0.10",
    "Accept": "application/json",
}


def _default_fetch_json(url: str, timeout: float = 12.0) -> Any:
    req = urllib.request.Request(url, headers=_HTTP_HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def parse_yahoo_chart_payload(
    payload: Mapping[str, Any],
    *,
    today_utc: str | None = None,
) -> list[dict[str, Any]]:
    """解析 Yahoo Finance v8 chart JSON，应用 adjclose 复权比例并严格剔除今日未收盘日线。"""
    cutoff = today_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    results = ((payload.get("chart") or {}).get("result")) or []
    if not results or not isinstance(results[0], dict):
        return []

    res0 = results[0]
    timestamps = res0.get("timestamp") or []
    indicators = res0.get("indicators") or {}
    quotes = (indicators.get("quote") or [{}])[0] or {}
    adj_list = ((indicators.get("adjclose") or [{}])[0] or {}).get("adjclose") or []

    opens = quotes.get("open") or []
    highs = quotes.get("high") or []
    lows = quotes.get("low") or []
    closes = quotes.get("close") or []
    volumes = quotes.get("volume") or []

    by_date: dict[str, dict[str, Any]] = {}
    n = min(len(timestamps), len(closes))
    for i in range(n):
        ts = timestamps[i]
        cl_raw = closes[i]
        if ts is None or cl_raw is None:
            continue
        try:
            cl = float(cl_raw)
        except (TypeError, ValueError):
            continue
        if cl <= 0.0:
            continue
        d_str = datetime.fromtimestamp(int(ts), tz=timezone.utc).strftime("%Y-%m-%d")
        if d_str >= cutoff:
            continue

        op = float(opens[i]) if (i < len(opens) and opens[i] is not None and float(opens[i]) > 0.0) else cl
        hi = float(highs[i]) if (i < len(highs) and highs[i] is not None and float(highs[i]) > 0.0) else max(op, cl)
        lo = float(lows[i]) if (i < len(lows) and lows[i] is not None and float(lows[i]) > 0.0) else min(op, cl)
        vol = float(volumes[i]) if (i < len(volumes) and volumes[i] is not None and float(volumes[i]) >= 0.0) else 0.0

        # 复权调整：按 adjclose / close 等比例规整 OHLC，消除拆股/分红假跳空
        if i < len(adj_list) and adj_list[i] is not None:
            try:
                adj_c = float(adj_list[i])
                ratio = adj_c / cl
                if 0.01 <= ratio <= 100.0:
                    op *= ratio
                    hi *= ratio
                    lo *= ratio
                    cl = adj_c
            except (TypeError, ValueError):
                pass

        hi = max(hi, op, cl)
        lo = min(lo, op, cl)
        by_date[d_str] = {
            "date": d_str,
            "open": round(op, 6),
            "high": round(hi, 6),
            "low": round(lo, 6),
            "close": round(cl, 6),
            "volume": round(vol, 2),
        }

    return [by_date[k] for k in sorted(by_date.keys())]


def parse_binance_daily_klines(
    raw_rows: Sequence[Sequence[Any]],
    *,
    now_ms: int | None = None,
    today_utc: str | None = None,
) -> list[dict[str, Any]]:
    """解析 Binance Spot 1d Klines，严格仅保留已完整收盘日线（close_time_ms < now_ms 且 date < today_utc）。"""
    cur_ms = int(now_ms if now_ms is not None else time.time() * 1000)
    cutoff = today_utc or datetime.fromtimestamp(cur_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")

    by_date: dict[str, dict[str, Any]] = {}
    for row in raw_rows:
        if not isinstance(row, (list, tuple)) or len(row) < 7:
            continue
        try:
            open_ms = int(row[0])
            op = float(row[1])
            hi = float(row[2])
            lo = float(row[3])
            cl = float(row[4])
            vol = float(row[5])
            close_ms = int(row[6])
        except (TypeError, ValueError):
            continue
        if cl <= 0.0 or op <= 0.0 or close_ms >= cur_ms:
            continue
        d_str = datetime.fromtimestamp(open_ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
        if d_str >= cutoff:
            continue
        hi = max(hi, op, cl)
        lo = min(lo, op, cl)
        by_date[d_str] = {
            "date": d_str,
            "open": round(op, 6),
            "high": round(hi, 6),
            "low": round(lo, 6),
            "close": round(cl, 6),
            "volume": round(max(0.0, vol), 4),
        }
    return [by_date[k] for k in sorted(by_date.keys())]


def save_daily_bars_csv(symbol: str, bars: Sequence[Mapping[str, Any]], *, cache_dir: Path | None = None) -> Path:
    """原子落盘标准化日线 CSV（date,open,high,low,close,volume）。"""
    root = Path(cache_dir) if cache_dir is not None else CROSS_ASSET_DAILY_DIR
    root.mkdir(parents=True, exist_ok=True)
    sym = str(symbol).strip().upper()
    target = root / f"{sym}.csv"
    tmp = root / f".{sym}.csv.tmp"
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["date", "open", "high", "low", "close", "volume"])
        writer.writeheader()
        for b in bars:
            writer.writerow(
                {
                    "date": str(b["date"])[:10],
                    "open": float(b["open"]),
                    "high": float(b["high"]),
                    "low": float(b["low"]),
                    "close": float(b["close"]),
                    "volume": float(b.get("volume") or 0.0),
                }
            )
    os.replace(tmp, target)
    return target


def load_cached_daily_bars(
    symbol: str,
    *,
    cache_dir: Path | None = None,
    max_bars: int = 750,
    today_utc: str | None = None,
) -> list[dict[str, Any]]:
    """只读加载本地跨资产日线缓存（严格过滤今日未收盘日期）。"""
    root = Path(cache_dir) if cache_dir is not None else CROSS_ASSET_DAILY_DIR
    sym = str(symbol).strip().upper()
    fp = root / f"{sym}.csv"
    if not fp.is_file():
        return []
    cutoff = today_utc or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out: list[dict[str, Any]] = []
    try:
        with fp.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for r in reader:
                d_str = str(r.get("date") or "").strip()[:10]
                if not d_str or d_str >= cutoff:
                    continue
                cl = float(r.get("close") or 0.0)
                if cl <= 0.0:
                    continue
                op = float(r.get("open") or cl)
                hi = max(float(r.get("high") or max(op, cl)), op, cl)
                lo = min(float(r.get("low") or min(op, cl)), op, cl)
                vol = float(r.get("volume") or 0.0)
                out.append(
                    {
                        "date": d_str,
                        "open": op,
                        "high": hi,
                        "low": lo,
                        "close": cl,
                        "volume": vol,
                    }
                )
    except (OSError, ValueError):
        return []
    return out[-max(1, int(max_bars)) :]


def align_series_by_date(
    series_by_symbol: Mapping[str, Sequence[Mapping[str, Any]]],
) -> tuple[list[str], dict[str, list[dict[str, Any]]]]:
    """按所有品种共有真实交易日历交集严格对齐序列，杜绝不同市场日历错位拼接。"""
    valid = {sym: list(bs) for sym, bs in series_by_symbol.items() if bs}
    if not valid:
        return [], {}

    date_maps: dict[str, dict[str, dict[str, Any]]] = {}
    common_dates: set[str] | None = None
    for sym, bs in valid.items():
        dmap: dict[str, dict[str, Any]] = {}
        for b in bs:
            d = str(b.get("date") or "").strip()[:10]
            if d:
                dmap[d] = dict(b)
        if not dmap:
            return [], {}
        date_maps[sym] = dmap
        keys = set(dmap.keys())
        common_dates = keys if common_dates is None else (common_dates & keys)

    if not common_dates:
        return [], {}
    sorted_dates = sorted(common_dates)
    aligned = {
        sym: [date_maps[sym][d] for d in sorted_dates]
        for sym in valid.keys()
    }
    return sorted_dates, aligned


def _is_cache_fresh(path: Path, max_age_hours: float) -> bool:
    if max_age_hours <= 0.0 or not path.is_file():
        return False
    age_sec = time.time() - path.stat().st_mtime
    return age_sec <= max_age_hours * 3600.0


def sync_cross_asset_daily_history(
    *,
    tradfi_symbols: Sequence[str] = TRADFI_CROSS_ASSET_SYMBOLS,
    crypto_symbols: Sequence[str] = CRYPTO_CROSS_ASSET_SYMBOLS,
    cache_dir: Path | None = None,
    yahoo_range: str = "3y",
    binance_limit: int = 1000,
    max_age_hours: float = 0.0,
    fetch_json: Callable[[str, float], Any] | None = None,
    timeout: float = 12.0,
) -> dict[str, Any]:
    """一键免费零密钥同步全套跨大类资产真实日线至 `.runtime/quant_system/cache/cross_asset_daily/`。"""
    root = Path(cache_dir) if cache_dir is not None else CROSS_ASSET_DAILY_DIR
    root.mkdir(parents=True, exist_ok=True)
    fetcher = fetch_json or _default_fetch_json

    synced: dict[str, dict[str, Any]] = {}
    errors: dict[str, str] = {}

    for sym_raw in tradfi_symbols:
        sym = str(sym_raw).strip().upper()
        fp = root / f"{sym}.csv"
        if _is_cache_fresh(fp, max_age_hours):
            cached = load_cached_daily_bars(sym, cache_dir=root, max_bars=1200)
            synced[sym] = {
                "source": "cache_fresh",
                "bars": len(cached),
                "start": cached[0]["date"] if cached else None,
                "end": cached[-1]["date"] if cached else None,
            }
            continue
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?range={yahoo_range}&interval=1d"
        try:
            payload = fetcher(url, timeout)
            bars = parse_yahoo_chart_payload(payload)
            if len(bars) < 60:
                errors[sym] = f"Yahoo 返回有效日线过少 ({len(bars)})"
                continue
            save_daily_bars_csv(sym, bars, cache_dir=root)
            synced[sym] = {
                "source": "yahoo_v8_adj",
                "bars": len(bars),
                "start": bars[0]["date"],
                "end": bars[-1]["date"],
            }
        except Exception as err:  # noqa: BLE001
            errors[sym] = f"{type(err).__name__}: {err}"

    for sym_raw in crypto_symbols:
        sym = str(sym_raw).strip().upper()
        fp = root / f"{sym}.csv"
        if _is_cache_fresh(fp, max_age_hours):
            cached = load_cached_daily_bars(sym, cache_dir=root, max_bars=1200)
            synced[sym] = {
                "source": "cache_fresh",
                "bars": len(cached),
                "start": cached[0]["date"] if cached else None,
                "end": cached[-1]["date"] if cached else None,
            }
            continue
        lim = max(100, min(1000, int(binance_limit)))
        url = f"https://api.binance.com/api/v3/klines?symbol={sym}&interval=1d&limit={lim}"
        try:
            raw_rows = fetcher(url, timeout)
            bars = parse_binance_daily_klines(raw_rows)
            if len(bars) < 60:
                errors[sym] = f"Binance 返回有效日线过少 ({len(bars)})"
                continue
            save_daily_bars_csv(sym, bars, cache_dir=root)
            synced[sym] = {
                "source": "binance_spot_1d_closed",
                "bars": len(bars),
                "start": bars[0]["date"],
                "end": bars[-1]["date"],
            }
        except Exception as err:  # noqa: BLE001
            errors[sym] = f"{type(err).__name__}: {err}"

    return {
        "ok": len(synced) > 0,
        "synced_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cache_dir": str(root),
        "synced_count": len(synced),
        "error_count": len(errors),
        "synced": synced,
        "errors": errors,
    }


def list_cached_cross_asset_summary(*, cache_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """快速汇总本地已缓存的跨资产真实日线清单。"""
    root = Path(cache_dir) if cache_dir is not None else CROSS_ASSET_DAILY_DIR
    if not root.exists():
        return {}
    out: dict[str, dict[str, Any]] = {}
    for fp in sorted(root.glob("*.csv")):
        sym = fp.stem.upper()
        bars = load_cached_daily_bars(sym, cache_dir=root, max_bars=1200)
        if bars:
            out[sym] = {
                "bars": len(bars),
                "start": bars[0]["date"],
                "end": bars[-1]["date"],
            }
    return out
