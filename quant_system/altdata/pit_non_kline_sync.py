"""非 K 线 PIT（Point-in-Time）另类与宏观数据同步管线。

严格遵循零未来函数、零架构倒流（函数内 lazy import data_warehouse / venues.perps）与优雅降级原则：
1. FRED 免费公开宏观 CSV（DGS2 / DGS10 / BAMLH0A0HYM2 / VIXCLS），强制 T+1 available_date 防美东盘中前视；
2. SEC EDGAR 官方 submissions JSON（重大 8-K 与 Form 4），按精确法定 filingDate 入库；
3. 币安 / OKX 12 只美股 7x24 加密影子永续 L2 Top-20 失衡（OFI）、盘口深度、基差与费率探针，
   按真实美东夏令时/冬令时准确标注 session_phase（WEEKEND / PRE_MARKET / RTH / AFTER_HOURS）。
"""

from __future__ import annotations

import csv
import inspect
import io
import json
import math
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except Exception:  # pragma: no cover
    ZoneInfo = None  # type: ignore[assignment]
    ZoneInfoNotFoundError = Exception  # type: ignore[assignment,misc]

DEFAULT_FRED_SERIES_IDS: tuple[str, ...] = ("DGS2", "DGS10", "BAMLH0A0HYM2", "VIXCLS")

DEFAULT_SEC_PIT_SYMBOLS: tuple[str, ...] = (
    "NVDA",
    "AAPL",
    "MSFT",
    "AMZN",
    "META",
    "TSLA",
    "AMD",
    "AVGO",
    "COIN",
    "MSTR",
)

DEFAULT_TRADFI_SHADOW_PERPS: tuple[tuple[str, str], ...] = (
    ("SPY", "SPYUSDT"),
    ("QQQ", "QQQUSDT"),
    ("NVDA", "NVDAUSDT"),
    ("TSLA", "TSLAUSDT"),
    ("AAPL", "AAPLUSDT"),
    ("COIN", "COINUSDT"),
    ("MSTR", "MSTRUSDT"),
    ("SOXL", "SOXLUSDT"),
    ("SOXS", "SOXSUSDT"),
    ("GLD", "XAUUSDT"),
    ("SNDK", "SNDKUSDT"),
    ("ANT", "ANTUSDT"),
)

FRED_CSV_URL_TEMPLATE = "https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"

_NY_TZ: Any = None
if ZoneInfo is not None:
    try:
        _NY_TZ = ZoneInfo("America/New_York")
    except ZoneInfoNotFoundError:
        _NY_TZ = None


def _nth_sunday_of_month(year: int, month: int, n: int) -> date:
    first = date(year, month, 1)
    days_to_sun = (6 - first.weekday()) % 7
    return first + timedelta(days=days_to_sun + (n - 1) * 7)


def _to_us_eastern_naive(dt_utc: datetime) -> datetime:
    """将 UTC 时间精准转换为美东本地时间（优先使用 IANA America/New_York，缺 tzdata 时精确按美国 DST 法令计算）。"""
    if _NY_TZ is not None:
        return dt_utc.astimezone(_NY_TZ).replace(tzinfo=None)
    # 美国 2007+ 夏令时法令：3 月第 2 个周日 02:00 EST (07:00 UTC) 开始，11 月第 1 个周日 02:00 EDT (06:00 UTC) 结束
    year = dt_utc.year
    dst_start_sun = _nth_sunday_of_month(year, 3, 2)
    dst_end_sun = _nth_sunday_of_month(year, 11, 1)
    dst_start_utc = datetime(dst_start_sun.year, dst_start_sun.month, dst_start_sun.day, 7, 0, tzinfo=timezone.utc)
    dst_end_utc = datetime(dst_end_sun.year, dst_end_sun.month, dst_end_sun.day, 6, 0, tzinfo=timezone.utc)
    offset_hours = -4 if (dst_start_utc <= dt_utc < dst_end_utc) else -5
    return (dt_utc + timedelta(hours=offset_hours)).replace(tzinfo=None)


def classify_us_equity_session_phase(dt_utc: datetime | None = None) -> str:
    """按真实美东夏令时/冬令时判定美股交易相位：WEEKEND | PRE_MARKET | RTH | AFTER_HOURS。

    - 周六 / 周日（美东本地日期）：WEEKEND
    - 工作日 09:30–16:00 ET：RTH
    - 工作日 04:00–09:30 ET：PRE_MARKET
    - 工作日 16:00–24:00 ET 及 00:00–04:00 ET（盘后与隔夜）：AFTER_HOURS
    """
    if dt_utc is None:
        utc_dt = datetime.now(timezone.utc)
    elif dt_utc.tzinfo is None:
        utc_dt = dt_utc.replace(tzinfo=timezone.utc)
    else:
        utc_dt = dt_utc.astimezone(timezone.utc)

    et = _to_us_eastern_naive(utc_dt)
    if et.weekday() >= 5:
        return "WEEKEND"
    mins = et.hour * 60 + et.minute
    if 9 * 60 + 30 <= mins < 16 * 60:
        return "RTH"
    if 4 * 60 <= mins < 9 * 60 + 30:
        return "PRE_MARKET"
    return "AFTER_HOURS"


def _call_http_getter(getter: Callable[..., Any], url: str, timeout: float) -> Any:
    """兼容单参 getter(url) 与双参 getter(url, timeout) 两种注入回调签名。"""
    try:
        sig = inspect.signature(getter)
        pos_params = [
            p
            for p in sig.parameters.values()
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        ]
        has_varargs = any(p.kind == inspect.Parameter.VAR_POSITIONAL for p in sig.parameters.values())
        if not has_varargs and len(pos_params) == 1:
            return getter(url)
    except (TypeError, ValueError):
        pass
    return getter(url, timeout)


def _default_http_get_text(url: str, timeout: float = 10.0) -> str:
    from quant_system.venues.base import open_url_live

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "PrismQuant-ResearchOS/2.0",
            "Accept": "text/csv,text/plain,*/*",
        },
    )
    with open_url_live(req, timeout=timeout) as resp:
        return resp.read(16 * 1024 * 1024).decode("utf-8", errors="replace")


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        x = float(val)
        return x if math.isfinite(x) else default
    except (TypeError, ValueError):
        return default


def _opt_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def sync_fred_macro_pit_to_warehouse(
    *,
    series_ids: Sequence[str] = DEFAULT_FRED_SERIES_IDS,
    db_path: Path | None = None,
    http_get_text: Callable[..., str] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """从 FRED 免费公开 CSV 同步宏观收益率/信用利差/波动率序列至 DuckDB macro_pit_series（严格 T+1 available_date）。"""
    from quant_system.research_os.data_warehouse import (
        DEFAULT_WAREHOUSE_PATH,
        upsert_macro_pit_series,
    )

    eff_db = Path(db_path) if db_path is not None else DEFAULT_WAREHOUSE_PATH
    clean_ids = [str(s).strip().upper() for s in series_ids if str(s).strip()]
    getter = http_get_text or _default_http_get_text

    all_records: list[dict[str, Any]] = []
    per_series_counts: dict[str, int] = {}
    errors: dict[str, str] = {}

    for sid in clean_ids:
        url = FRED_CSV_URL_TEMPLATE.format(series_id=urllib.parse.quote(sid))
        try:
            csv_text = str(_call_http_getter(getter, url, float(timeout)) or "")
        except Exception as err:  # noqa: BLE001
            errors[sid] = str(err)
            per_series_counts[sid] = 0
            continue

        cnt = 0
        reader = csv.reader(io.StringIO(csv_text))
        for idx, row in enumerate(reader):
            if len(row) < 2:
                continue
            raw_date = str(row[0] or "").strip()
            raw_val = str(row[1] or "").strip()
            if idx == 0 and raw_date.lower() in {"date", "observation_date"}:
                continue
            if not raw_date or not raw_val or raw_val == ".":
                continue
            try:
                obs_d = date.fromisoformat(raw_date[:10])
                val = float(raw_val)
            except ValueError:
                continue
            if not math.isfinite(val):
                continue
            avail_d = obs_d + timedelta(days=1)
            all_records.append(
                {
                    "series_id": sid,
                    "obs_date": obs_d.isoformat(),
                    "available_date": avail_d.isoformat(),
                    "value": val,
                    "source": "fred_csv",
                }
            )
            cnt += 1
        per_series_counts[sid] = cnt

    upsert_res = upsert_macro_pit_series(all_records, db_path=eff_db)
    ok = (len(all_records) > 0) or (len(errors) == 0)
    return {
        "ok": ok,
        "series_requested": clean_ids,
        "series_counts": per_series_counts,
        "upserted": int(upsert_res.get("upserted", 0)),
        "errors": errors,
        "db_path": str(eff_db),
    }


def sync_sec_edgar_pit_to_warehouse(
    symbols: Sequence[str] | None = None,
    *,
    db_path: Path | None = None,
    http_get_json: Callable[..., Any] | None = None,
    max_per_symbol: int = 8,
) -> dict[str, Any]:
    """同步 SEC EDGAR submissions JSON 中的重大 8-K 与 Form 4 公告至 DuckDB sec_pit_filings（精确法定 filingDate）。"""
    from quant_system.altdata import sec_8k_reader
    from quant_system.research_os.data_warehouse import (
        DEFAULT_WAREHOUSE_PATH,
        upsert_sec_pit_filings,
    )

    eff_db = Path(db_path) if db_path is not None else DEFAULT_WAREHOUSE_PATH
    raw_syms = list(symbols) if symbols is not None else list(DEFAULT_SEC_PIT_SYMBOLS)
    clean_syms = [str(s).strip().upper() for s in raw_syms if str(s).strip()]
    cap_per_sym = max(1, int(max_per_symbol))

    user_agent = sec_8k_reader.resolve_sec_user_agent()

    def _live_get_json(url: str, timeout: float = 12.0) -> Any:
        import gzip

        from quant_system.venues.base import open_url_live

        sec_8k_reader.throttle_sec_request()
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": "application/json",
                "Accept-Encoding": "gzip, deflate",
            },
        )
        with open_url_live(req, timeout=timeout) as resp:
            raw_bytes = resp.read(16 * 1024 * 1024)
            if str(resp.headers.get("Content-Encoding") or "").lower() == "gzip" or raw_bytes[:2] == b"\x1f\x8b":
                raw_bytes = gzip.decompress(raw_bytes)
            return json.loads(raw_bytes.decode("utf-8", errors="replace"))

    getter = http_get_json or _live_get_json

    # 当外部注入离线 http_get_json 时，避免在无本地缓存时意外触发真实外网请求 SEC company_tickers.json
    resolve_fn = sec_8k_reader.resolve_ticker_cik
    resolve_is_patched = getattr(resolve_fn, "__module__", "") != "quant_system.altdata.sec_8k_reader"
    inline_ticker_map: dict[str, str] | None = None

    def _resolve_cik_safe(sym: str) -> str | None:
        nonlocal inline_ticker_map
        if http_get_json is None or resolve_is_patched:
            return resolve_fn(sym)
        # 优先尝试离线 http_get_json 提供的 company_tickers.json
        if inline_ticker_map is None:
            inline_ticker_map = {}
            try:
                raw_tickers = _call_http_getter(http_get_json, sec_8k_reader.SEC_TICKERS_URL, 10.0)
                if isinstance(raw_tickers, Mapping):
                    for entry in raw_tickers.values():
                        if not isinstance(entry, Mapping):
                            continue
                        t = str(entry.get("ticker") or "").strip().upper()
                        c = str(entry.get("cik_str") or "").strip()
                        if t and c.isdigit():
                            inline_ticker_map[t] = c.zfill(10)
            except Exception:  # noqa: BLE001
                inline_ticker_map = {}
        norm_sym = sym.strip().upper().replace(".", "-")
        if norm_sym in inline_ticker_map:
            return inline_ticker_map[norm_sym]
        if sec_8k_reader.SEC_TICKERS_CACHE.is_file():
            return resolve_fn(sym)
        return None

    all_records: list[dict[str, Any]] = []
    per_symbol_counts: dict[str, int] = {}
    errors: dict[str, str] = {}

    for sym in clean_syms:
        try:
            cik = _resolve_cik_safe(sym)
        except Exception as err:  # noqa: BLE001
            errors[sym] = f"cik_resolve_failed: {err}"
            per_symbol_counts[sym] = 0
            continue
        if not cik:
            per_symbol_counts[sym] = 0
            continue

        url = sec_8k_reader.SEC_SUBMISSIONS_URL.format(cik=cik)
        try:
            if http_get_json is not None:
                sec_8k_reader.throttle_sec_request()
            payload = _call_http_getter(getter, url, 12.0)
        except Exception as err:  # noqa: BLE001
            errors[sym] = str(err)
            per_symbol_counts[sym] = 0
            continue

        if not isinstance(payload, Mapping):
            per_symbol_counts[sym] = 0
            continue

        recent = (payload.get("filings") or {}).get("recent") or {}
        forms = recent.get("form") or []
        dates = recent.get("filingDate") or []
        accs = recent.get("accessionNumber") or []
        items_list = recent.get("items") or []
        descs = recent.get("primaryDocDescription") or []
        net_usd_list = recent.get("netInsiderUsd") or []

        sym_records: list[dict[str, Any]] = []
        for i, raw_form in enumerate(forms):
            form_u = str(raw_form or "").strip().upper()
            if form_u not in ("8-K", "8-K/A", "4", "4/A"):
                continue
            filed_str = str(dates[i] if i < len(dates) else "").strip()[:10]
            acc_no = str(accs[i] if i < len(accs) else "").strip()
            if not filed_str or not acc_no:
                continue
            try:
                filed_day = date.fromisoformat(filed_str).isoformat()
            except ValueError:
                continue

            if form_u in ("8-K", "8-K/A"):
                raw_items = items_list[i] if i < len(items_list) else []
                if isinstance(raw_items, str):
                    items_clean = [x.strip() for x in raw_items.split(",") if x.strip()]
                elif isinstance(raw_items, (list, tuple)):
                    items_clean = [str(x).strip() for x in raw_items if str(x).strip()]
                else:
                    items_clean = []
                if items_clean and not sec_8k_reader.is_material_8k_items(items_clean):
                    continue
                items_str = ",".join(items_clean)
                risk_codes = {"4.02", "2.06", "1.03"}
                sentiment_tag = (
                    "material_8k_risk"
                    if any(code in items_str for code in risk_codes)
                    else "material_8k"
                )
                net_insider = None
            else:
                desc_str = str(descs[i] if i < len(descs) else "").strip()
                items_str = desc_str
                net_insider = _opt_float(net_usd_list[i]) if i < len(net_usd_list) else None
                if net_insider is not None and net_insider > 0:
                    sentiment_tag = "insider_buy"
                elif net_insider is not None and net_insider < 0:
                    sentiment_tag = "insider_sell"
                else:
                    sentiment_tag = "form4_filing"

            sym_records.append(
                {
                    "symbol": sym,
                    "form_type": form_u,
                    "filed_date": filed_day,
                    "accession_no": acc_no,
                    "items": items_str,
                    "net_insider_usd": net_insider,
                    "sentiment_tag": sentiment_tag,
                    "source": "sec_edgar_submissions",
                }
            )
            if len(sym_records) >= cap_per_sym:
                break

        all_records.extend(sym_records)
        per_symbol_counts[sym] = len(sym_records)

    upsert_res = upsert_sec_pit_filings(all_records, db_path=eff_db)
    ok = (len(all_records) > 0) or (len(errors) == 0)
    return {
        "ok": ok,
        "symbols_requested": clean_syms,
        "symbols_synced": [s for s, c in per_symbol_counts.items() if c > 0],
        "per_symbol_counts": per_symbol_counts,
        "upserted": int(upsert_res.get("upserted", 0)),
        "errors": errors,
        "db_path": str(eff_db),
    }


def _extract_ob_metrics(ob: Any) -> dict[str, float]:
    """兼容 OrderBookImbalance dataclass 与字典两种结构提取 L2 失衡、深度与价差。"""
    if isinstance(ob, Mapping):
        l2_ofi = _safe_float(ob.get("imbalance_ratio", ob.get("l2_ofi_top20", 0.0)), 0.0)
        bid_depth = _safe_float(ob.get("bid_notional_top10", ob.get("bid_depth_usd", 0.0)), 0.0)
        ask_depth = _safe_float(ob.get("ask_notional_top10", ob.get("ask_depth_usd", 0.0)), 0.0)
        spread_bps = _safe_float(ob.get("spread_bps", 0.0), 0.0)
        best_bid = _safe_float(ob.get("best_bid", 0.0), 0.0)
        best_ask = _safe_float(ob.get("best_ask", 0.0), 0.0)
    else:
        l2_ofi = _safe_float(getattr(ob, "imbalance_ratio", getattr(ob, "l2_ofi_top20", 0.0)), 0.0)
        bid_depth = _safe_float(getattr(ob, "bid_notional_top10", getattr(ob, "bid_depth_usd", 0.0)), 0.0)
        ask_depth = _safe_float(getattr(ob, "ask_notional_top10", getattr(ob, "ask_depth_usd", 0.0)), 0.0)
        spread_bps = _safe_float(getattr(ob, "spread_bps", 0.0), 0.0)
        best_bid = _safe_float(getattr(ob, "best_bid", 0.0), 0.0)
        best_ask = _safe_float(getattr(ob, "best_ask", 0.0), 0.0)
    return {
        "l2_ofi_top20": round(max(-1.0, min(1.0, l2_ofi)), 4),
        "bid_depth_usd": round(max(0.0, bid_depth), 2),
        "ask_depth_usd": round(max(0.0, ask_depth), 2),
        "spread_bps": round(max(0.0, spread_bps), 2),
        "best_bid": max(0.0, best_bid),
        "best_ask": max(0.0, best_ask),
    }


def capture_tradfi_shadow_perp_l2_snapshot(
    *,
    venue: str = "binance",
    adapter: Any | None = None,
    pairs: Sequence[tuple[str, str]] = DEFAULT_TRADFI_SHADOW_PERPS,
    db_path: Path | None = None,
    now_utc: datetime | None = None,
    depth: int = 20,
) -> dict[str, Any]:
    """抓取 12 只美股 7x24 加密影子永续 L2 Top-20 失衡、盘口深度、基差与费率并落盘 DuckDB。"""
    from quant_system.research_os.data_warehouse import (
        DEFAULT_WAREHOUSE_PATH,
        upsert_tradfi_shadow_perp_snapshots,
    )

    eff_db = Path(db_path) if db_path is not None else DEFAULT_WAREHOUSE_PATH
    venue_clean = str(venue or "binance").strip().lower()
    if now_utc is None:
        dt_utc = datetime.now(timezone.utc)
    elif now_utc.tzinfo is None:
        dt_utc = now_utc.replace(tzinfo=timezone.utc)
    else:
        dt_utc = now_utc.astimezone(timezone.utc)

    captured_utc = dt_utc.isoformat(timespec="seconds")
    as_of_date = dt_utc.strftime("%Y-%m-%d")
    session_phase = classify_us_equity_session_phase(dt_utc)

    eff_adapter = adapter
    if eff_adapter is None:
        from quant_system.venues.perps.registry import get_omni_adapter

        eff_adapter = get_omni_adapter(venue_clean)

    errors: dict[str, str] = {}
    prem_map: dict[str, dict[str, Any]] = {}
    ticker_map: dict[str, dict[str, Any]] = {}

    try:
        raw_prem = eff_adapter.premium_index()
        if isinstance(raw_prem, Mapping):
            prem_map = {str(k).strip().upper(): dict(v) for k, v in raw_prem.items() if isinstance(v, Mapping)}
    except Exception as err:  # noqa: BLE001
        errors["premium_index"] = str(err)

    try:
        raw_tkr = eff_adapter.ticker_24hr()
        if isinstance(raw_tkr, Mapping):
            ticker_map = {str(k).strip().upper(): dict(v) for k, v in raw_tkr.items() if isinstance(v, Mapping)}
    except Exception as err:  # noqa: BLE001
        errors["ticker_24hr"] = str(err)

    records: list[dict[str, Any]] = []
    skipped: list[str] = []
    oi_fn = getattr(eff_adapter, "open_interest_change", None)
    depth_val = max(5, min(50, int(depth)))

    for us_sym_raw, perp_sym_raw in pairs:
        us_sym = str(us_sym_raw or "").strip().upper()
        perp_sym = str(perp_sym_raw or "").strip().upper()
        if not us_sym or not perp_sym:
            continue
        try:
            prem = prem_map.get(perp_sym) or {}
            tkr = ticker_map.get(perp_sym) or {}
            ob_raw = eff_adapter.orderbook_imbalance(perp_sym, depth=depth_val)
            ob = _extract_ob_metrics(ob_raw)

            mark_price = _safe_float(prem.get("mark_price"), 0.0)
            if mark_price <= 0.0:
                mark_price = _safe_float(tkr.get("last_price"), 0.0)
            if mark_price <= 0.0 and ob["best_bid"] > 0.0 and ob["best_ask"] > 0.0:
                mark_price = (ob["best_bid"] + ob["best_ask"]) / 2.0

            if mark_price <= 0.0 and ob["bid_depth_usd"] <= 0.0 and ob["ask_depth_usd"] <= 0.0:
                skipped.append(f"{us_sym}:{perp_sym}")
                continue

            basis_bps = _safe_float(prem.get("basis_bps"), 0.0)
            if "last_funding_pct" in prem and prem.get("last_funding_pct") is not None:
                funding_rate_pct = _safe_float(prem.get("last_funding_pct"), 0.0)
            elif "last_funding_rate" in prem and prem.get("last_funding_rate") is not None:
                funding_rate_pct = _safe_float(prem.get("last_funding_rate"), 0.0) * 100.0
            else:
                funding_rate_pct = 0.0

            oi_usd = 0.0
            if callable(oi_fn):
                try:
                    oi_info = oi_fn(perp_sym)
                    if isinstance(oi_info, Mapping):
                        oi_usd = _safe_float(oi_info.get("open_interest_usd"), 0.0)
                        if oi_usd <= 0.0 and mark_price > 0.0:
                            oi_qty = _safe_float(oi_info.get("open_interest"), 0.0)
                            if oi_qty > 0.0:
                                oi_usd = oi_qty * mark_price
                except Exception:  # noqa: BLE001
                    oi_usd = 0.0

            records.append(
                {
                    "captured_utc": captured_utc,
                    "as_of_date": as_of_date,
                    "us_symbol": us_sym,
                    "perp_symbol": perp_sym,
                    "venue": venue_clean,
                    "session_phase": session_phase,
                    "mark_price": round(mark_price, 6),
                    "basis_bps": round(basis_bps, 2),
                    "funding_rate_pct": round(funding_rate_pct, 4),
                    "oi_usd": round(max(0.0, oi_usd), 2),
                    "l2_ofi_top20": ob["l2_ofi_top20"],
                    "bid_depth_usd": ob["bid_depth_usd"],
                    "ask_depth_usd": ob["ask_depth_usd"],
                    "spread_bps": ob["spread_bps"],
                }
            )
        except Exception as err:  # noqa: BLE001
            errors[perp_sym] = str(err)
            skipped.append(f"{us_sym}:{perp_sym}")
            continue

    upsert_res = upsert_tradfi_shadow_perp_snapshots(records, db_path=eff_db)
    total_pairs = len(list(pairs))
    ok = (len(records) > 0) or (len(errors) == 0) or (len(errors) < max(1, total_pairs))
    return {
        "ok": ok,
        "venue": venue_clean,
        "captured_utc": captured_utc,
        "as_of_date": as_of_date,
        "session_phase": session_phase,
        "captured_count": len(records),
        "upserted": int(upsert_res.get("upserted", 0)),
        "symbols": [r["us_symbol"] for r in records],
        "skipped": skipped,
        "errors": errors,
        "db_path": str(eff_db),
    }
