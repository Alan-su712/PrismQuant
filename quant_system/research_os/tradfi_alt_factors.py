"""美股传统金融另类微结构因子桥接层（OPRA 期权做市商 Gamma GEX + SEC Form 4 / 8-K 缓存信号）。

严格遵循零造假、只读透明溯源原则：
1. 期权做市商 Gamma Exposure (GEX) 与 Breeden-Litzenberger 30D 左尾偏度：复用 quant_system.experimental.lab_service.run_lab_gex_request；
2. SEC Form 4 内部人净买额与 8-K 重大公告缓存：仅读取本机已落盘的缓存文件，零高频外网阻塞，无缓存时透明标注为 unavailable。
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any, Sequence

from quant_system.io_utils import safe_read_json
from quant_system.paths import CACHE_DIR, ROOT
from quant_system.research_os.availability import FILING_DATES, day_start, filing_availability, iso_day, snapshot_available_ts

_ORIG_ROOT = ROOT


def _normalize_as_of_date(as_of_date: str | None) -> str | None:
    """只有未指定截止日期才允许查最新记录。"""
    if as_of_date is None:
        return None
    cutoff = iso_day(as_of_date)
    if cutoff is None:
        raise ValueError("无效的历史截断日期")
    return cutoff


def _filing_visible(row: dict[str, Any], stop: int) -> bool:
    times = filing_availability(row)
    return times is not None and times[0] < stop


def _load_sec_8k_cache_flags(
    symbols: Sequence[str],
    *,
    as_of_date: str | None = None,
    cache_dir: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """读取本地已缓存的 SEC 8-K 重大公告事件灯（若无缓存则安全返回空，支持 as_of_date PIT 截断）。"""
    out: dict[str, dict[str, Any]] = {}
    eff_dir = Path(cache_dir) if cache_dir is not None else (CACHE_DIR / "sec_8k")
    if not eff_dir.is_dir():
        return out
    cutoff = _normalize_as_of_date(as_of_date)
    for sym in symbols:
        p = eff_dir / f"{sym.upper()}.json"
        if not p.is_file():
            continue
        raw = safe_read_json(p, default={})
        if isinstance(raw, dict) and raw:
            filings = raw.get("filings") if isinstance(raw.get("filings"), list) else []
            if cutoff is not None:
                pit_filings = []
                for f in filings:
                    if not isinstance(f, dict):
                        continue
                    if _filing_visible(f, day_start(cutoff) + 86400):
                        pit_filings.append(f)
                filings = pit_filings
            out[sym.upper()] = {
                "recent_8k_count": len(filings),
                "has_material_8k": any(bool(f.get("is_material")) for f in filings[:3] if isinstance(f, dict)),
                "source": "sec_8k_local_cache",
            }
    return out


def _load_sec_form4_local_summary(
    symbols: Sequence[str],
    *,
    as_of_date: str | None = None,
    parquet_path: Path | None = None,
) -> dict[str, dict[str, Any]]:
    """若本机存在预构建的 SEC Form 4 内部人交易 parquet，提取公开市场净买入偏向（兼容 dollar_value/notional_usd 与 as_of_date PIT 截断）。"""
    pq_path = (
        Path(parquet_path)
        if parquet_path is not None
        else (ROOT / "data_clean" / "pre2025" / "sec_form4_open_market.parquet")
    )
    if not pq_path.is_file():
        return {}
    try:
        import pandas as pd

        sym_set = {s.upper() for s in symbols}
        cutoff = _normalize_as_of_date(as_of_date)

        avail_cols: list[str] | None = None
        try:
            import pyarrow.parquet as pq  # type: ignore[import-not-found]

            avail_cols = list(pq.ParquetFile(pq_path).schema.names)
        except Exception:
            avail_cols = None

        date_fields = (*FILING_DATES, "available_date", "available_ts", "received_ts")
        if avail_cols is not None:
            sym_col = next((c for c in ("symbol", "ticker") if c in avail_cols), None)
            code_col = next((c for c in ("trans_code", "transaction_code") if c in avail_cols), None)
            val_col = next((c for c in ("notional_usd", "dollar_value") if c in avail_cols), None)
            date_cols = [c for c in date_fields if c in avail_cols]
            if not (sym_col and code_col and val_col):
                return {}
            cols_to_read = [sym_col, code_col, val_col, *date_cols]
            df = pd.read_parquet(pq_path, columns=cols_to_read)
        else:
            df = pd.read_parquet(pq_path)
            sym_col = next((c for c in ("symbol", "ticker") if c in df.columns), None)
            code_col = next((c for c in ("trans_code", "transaction_code") if c in df.columns), None)
            val_col = next((c for c in ("notional_usd", "dollar_value") if c in df.columns), None)
            date_cols = [c for c in date_fields if c in df.columns]
            if not (sym_col and code_col and val_col):
                return {}

        df = df.copy()
        df[sym_col] = df[sym_col].astype(str).str.strip().str.upper()
        df = df[df[sym_col].isin(sym_set)]
        if cutoff is not None:
            # 交易日不能替代申报或公开日。存在多项约束时，取最晚的一项。
            if not date_cols or df.empty:
                return {}
            stop = day_start(cutoff) + 86400
            df = df[[_filing_visible(row, stop) for row in df[date_cols].to_dict("records")]]
        if df.empty:
            return {}
        df[val_col] = pd.to_numeric(df[val_col], errors="coerce").fillna(0.0)
        df[code_col] = df[code_col].astype(str).str.strip().str.upper()
        out: dict[str, dict[str, Any]] = {}
        for sym, grp in df.groupby(sym_col):
            buys = float(grp.loc[grp[code_col] == "P", val_col].sum())
            sells = float(grp.loc[grp[code_col] == "S", val_col].sum())
            tot = buys + sells
            net_ratio = (buys - sells) / max(tot, 1.0)
            out[str(sym).upper()] = {
                "insider_buy_usd": round(buys, 2),
                "insider_sell_usd": round(sells, 2),
                "insider_net_ratio": round(net_ratio, 4),
                "value_column": val_col,
                "source": "sec_form4_parquet",
            }
        return out
    except Exception:
        return {}


def _load_local_opra_gex(
    symbol: str,
    options_snapshots_dir: Path | None,
    *,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """只读加载最近一日（<= as_of_date）已落盘的 OPRA 期权快照 summary.json；若仅存在 .parquet 则离线即时回算 GEX 与曲面特征。"""
    snap_root = Path(options_snapshots_dir) if options_snapshots_dir is not None else (ROOT / ".runtime" / "quant_system" / "options_snapshots")
    if not snap_root.is_dir():
        return {}
    sym = str(symbol or "").strip().upper()
    cutoff = _normalize_as_of_date(as_of_date)
    stop = day_start(cutoff) + 86400 if cutoff else None
    for day_dir in sorted(snap_root.iterdir(), reverse=True):
        if not day_dir.is_dir():
            continue
        if cutoff is not None and (not iso_day(day_dir.name) or day_dir.name > cutoff):
            continue
        sj = day_dir / "summary.json"
        if sj.is_file():
            raw = safe_read_json(sj, default={})
            if isinstance(raw, dict) and isinstance(raw.get(sym), dict):
                available = snapshot_available_ts(raw[sym])
                if stop is None or (available is not None and available < stop):
                    return {**raw[sym], "snapshot_date": day_dir.name}
        pq = day_dir / f"{sym}.parquet"
        if pq.is_file():
            try:
                from dataclasses import asdict
                import pandas as pd
                from quant_system.options.schwab_chain import compute_chain_gex_and_tail, summarize_surface

                df = pd.read_parquet(pq)
                if not df.empty:
                    if stop is not None:
                        cols = [c for c in ("captured_utc", "as_of_date", "available_date", "available_ts", "received_ts") if c in df.columns]
                        if "captured_utc" not in cols or any(
                            (ts := snapshot_available_ts(row)) is None or ts >= stop
                            for row in df[cols].drop_duplicates().to_dict("records")
                        ):
                            continue
                    surf = summarize_surface(df)
                    gex_tail = compute_chain_gex_and_tail(df)
                    return {
                        **asdict(surf),
                        **gex_tail,
                        "symbol": sym,
                        "snapshot_date": day_dir.name,
                        "data_source": "schwab_opra_parquet",
                    }
            except Exception:
                continue
    return {}


def _safe_opt_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        x = float(val)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _resolve_warehouse_db_path(db_path: Path | None) -> Path:
    if db_path is not None:
        return Path(db_path)
    if ROOT != _ORIG_ROOT:
        return ROOT / ".runtime" / "quant_system" / "research_os" / "market_warehouse.duckdb"
    from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH

    return Path(DEFAULT_WAREHOUSE_PATH)


def _load_macro_regime_pit(
    *,
    as_of_date: str | None = None,
    db_path: Path,
) -> dict[str, Any]:
    """只读读取 DuckDB macro_pit_series（严格 available_date <= as_of_date），输出收益率曲线、HY 利差与宏观风控刻度。"""
    empty: dict[str, Any] = {
        "available": False,
        "read_only": True,
        "as_of_date": as_of_date,
        "regime": "UNAVAILABLE",
        "dgs2_pct": None,
        "dgs10_pct": None,
        "yield_curve_2s10s_bps": None,
        "hy_oas_pct": None,
        "vix_close": None,
        "macro_risk_scale": 1.0,
        "latest_available_dates": {},
        "source": "unavailable",
    }
    if not db_path.is_file():
        return empty
    try:
        from quant_system.research_os.data_warehouse import query_macro_pit_series

        series_map = query_macro_pit_series(
            ("DGS2", "DGS10", "BAMLH0A0HYM2", "VIXCLS"),
            as_of_date=as_of_date,
            limit=500,
            db_path=db_path,
        )
    except Exception:  # noqa: BLE001
        return empty
    if not series_map:
        return empty

    latest_vals: dict[str, float] = {}
    latest_avail: dict[str, str] = {}
    for sid, pts in series_map.items():
        if pts:
            last = pts[-1]
            v = _safe_opt_float(last.get("value"))
            if v is not None:
                latest_vals[sid] = v
                latest_avail[sid] = str(last.get("available_date") or "")

    if not latest_vals:
        return empty

    dgs2 = latest_vals.get("DGS2")
    dgs10 = latest_vals.get("DGS10")
    hy_oas = latest_vals.get("BAMLH0A0HYM2")
    vix_close = latest_vals.get("VIXCLS")
    curve_bps = round((dgs10 - dgs2) * 100.0, 2) if (dgs2 is not None and dgs10 is not None) else None

    scale = 1.0
    stress_flags: list[str] = []
    if curve_bps is not None and curve_bps < -25.0:
        scale *= 0.80
        stress_flags.append("curve_inverted_deep")
    elif curve_bps is not None and curve_bps < 0.0:
        scale *= 0.92
        stress_flags.append("curve_inverted_mild")
    if hy_oas is not None and hy_oas >= 5.5:
        scale *= 0.70
        stress_flags.append("hy_oas_extreme")
    elif hy_oas is not None and hy_oas >= 4.5:
        scale *= 0.78
        stress_flags.append("hy_oas_elevated")
    if vix_close is not None and vix_close >= 30.0:
        scale *= 0.85
        stress_flags.append("vix_elevated")

    scale = round(max(0.50, min(1.0, scale)), 3)
    if scale <= 0.65:
        regime = "STRESS_DEFENSIVE"
    elif scale < 0.90:
        regime = "CAUTIOUS_TIGHTENING"
    else:
        regime = "EXPANSION_NORMAL"

    return {
        "available": True,
        "read_only": True,
        "as_of_date": as_of_date,
        "regime": regime,
        "dgs2_pct": round(dgs2, 4) if dgs2 is not None else None,
        "dgs10_pct": round(dgs10, 4) if dgs10 is not None else None,
        "yield_curve_2s10s_bps": curve_bps,
        "hy_oas_pct": round(hy_oas, 4) if hy_oas is not None else None,
        "vix_close": round(vix_close, 4) if vix_close is not None else None,
        "macro_risk_scale": scale,
        "stress_flags": stress_flags,
        "latest_available_dates": latest_avail,
        "source": "fred_macro_pit_duckdb",
    }


def _load_shadow_perp_overnight_pit(
    symbols: Sequence[str],
    *,
    as_of_date: str | None = None,
    db_path: Path,
) -> dict[str, Any]:
    """只读融合美股 7x24 影子永续最新快照：RTH 盘中仅作只读跟随信息，非 RTH 极端失衡/基差输出只读隔夜风险提示。"""
    empty: dict[str, Any] = {
        "available": False,
        "read_only": True,
        "as_of_date": as_of_date,
        "distinct_dates": 0,
        "non_rth_rows": 0,
        "latest_captured_utc": None,
        "alert_count": 0,
        "alerts": [],
        "by_symbol": {},
        "source": "unavailable",
    }
    if not db_path.is_file():
        return empty
    try:
        from quant_system.research_os.data_warehouse import query_tradfi_shadow_perp_snapshots

        snap = query_tradfi_shadow_perp_snapshots(
            symbols,
            as_of_date=as_of_date,
            limit=500,
            db_path=db_path,
        )
    except Exception:  # noqa: BLE001
        return empty

    rows = snap.get("rows") if isinstance(snap, dict) else []
    if not rows:
        return empty

    by_symbol: dict[str, dict[str, Any]] = {}
    alerts: list[dict[str, Any]] = []
    for row in rows:
        us_sym = str(row.get("us_symbol") or "").strip().upper()
        if not us_sym or us_sym in by_symbol:
            continue
        phase = str(row.get("session_phase") or "").strip().upper() or "AFTER_HOURS"
        l2_ofi = float(_safe_opt_float(row.get("l2_ofi_top20")) or 0.0)
        basis_bps = float(_safe_opt_float(row.get("basis_bps")) or 0.0)
        funding_pct = float(_safe_opt_float(row.get("funding_rate_pct")) or 0.0)
        mark_price = float(_safe_opt_float(row.get("mark_price")) or 0.0)
        spread_bps = float(_safe_opt_float(row.get("spread_bps")) or 0.0)
        oi_usd = float(_safe_opt_float(row.get("oi_usd")) or 0.0)

        if phase == "RTH":
            policy = "SHADOW_RTH_FOLLOWER_INFO_ONLY"
            risk_alert = False
            alert_level = "NONE"
            direction = "INFO_ONLY"
            advisory = "美股 RTH 常规交易时段，影子永续仅为跟随定价，仅供信息展示，严禁干预盘中决策。"
        else:
            ofi_trig = abs(l2_ofi) >= 0.35
            basis_trig = abs(basis_bps) >= 25.0
            if ofi_trig or basis_trig:
                policy = "OVERNIGHT_READONLY_RISK_ALERT"
                risk_alert = True
                alert_level = "ELEVATED"
                pos_vote = (1 if l2_ofi >= 0.35 else 0) + (1 if basis_bps >= 25.0 else 0)
                neg_vote = (1 if l2_ofi <= -0.35 else 0) + (1 if basis_bps <= -25.0 else 0)
                if pos_vote > 0 and neg_vote == 0:
                    direction = "BULLISH_SKEW"
                elif neg_vote > 0 and pos_vote == 0:
                    direction = "BEARISH_SKEW"
                else:
                    direction = "MIXED_DISLOCATION"
                advisory = (
                    f"非RTH({phase})只读隔夜风险提示：L2 OFI={l2_ofi:+.2f}, "
                    f"Basis={basis_bps:+.1f}bps（只读风控提示，不自动下单）。"
                )
            else:
                policy = "OVERNIGHT_MONITOR_NORMAL"
                risk_alert = False
                alert_level = "NORMAL"
                direction = "NEUTRAL"
                advisory = f"非RTH({phase})影子永续盘口与基差平稳（只读观察）。"

        entry = {
            "us_symbol": us_sym,
            "perp_symbol": str(row.get("perp_symbol") or ""),
            "venue": str(row.get("venue") or ""),
            "captured_utc": str(row.get("captured_utc") or ""),
            "as_of_date": str(row.get("as_of_date") or ""),
            "session_phase": phase,
            "policy": policy,
            "overnight_risk_alert": risk_alert,
            "alert_level": alert_level,
            "direction": direction,
            "advisory": advisory,
            "mark_price": round(mark_price, 6),
            "basis_bps": round(basis_bps, 2),
            "funding_rate_pct": round(funding_pct, 4),
            "oi_usd": round(oi_usd, 2),
            "l2_ofi_top20": round(l2_ofi, 4),
            "spread_bps": round(spread_bps, 2),
        }
        by_symbol[us_sym] = entry
        if risk_alert:
            alerts.append(
                {
                    "us_symbol": us_sym,
                    "perp_symbol": entry["perp_symbol"],
                    "session_phase": phase,
                    "policy": policy,
                    "direction": direction,
                    "l2_ofi_top20": entry["l2_ofi_top20"],
                    "basis_bps": entry["basis_bps"],
                    "advisory": advisory,
                }
            )

    return {
        "available": len(by_symbol) > 0,
        "read_only": True,
        "as_of_date": as_of_date,
        "distinct_dates": int(snap.get("distinct_dates", 0)),
        "non_rth_rows": int(snap.get("non_rth_rows", 0)),
        "latest_captured_utc": snap.get("latest_captured_utc"),
        "alert_count": len(alerts),
        "alerts": alerts,
        "by_symbol": by_symbol,
        "source": "tradfi_shadow_perp_duckdb",
    }


def _load_sec_pit_events(
    symbols: Sequence[str],
    *,
    as_of_date: str | None = None,
    db_path: Path,
    sec_8k_cache: dict[str, dict[str, Any]],
    sec_f4_cache: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """优先查询当时可用的公告，空库时使用同样受时间约束的本地缓存。"""
    rows: list[dict[str, Any]] = []
    if db_path.is_file():
        try:
            from quant_system.research_os.data_warehouse import query_sec_pit_filings

            rows = query_sec_pit_filings(
                symbols,
                as_of_date=as_of_date,
                limit=200,
                db_path=db_path,
            )
        except Exception:  # noqa: BLE001
            rows = []

    if rows:
        by_symbol: dict[str, dict[str, Any]] = {}
        mat_8k_syms: set[str] = set()
        for r in rows:
            sym = str(r.get("symbol") or "").strip().upper()
            if not sym:
                continue
            bucket = by_symbol.setdefault(
                sym,
                {
                    "symbol": sym,
                    "filings_count": 0,
                    "has_material_8k": False,
                    "latest_filed_date": None,
                    "forms": [],
                    "net_insider_usd": None,
                    "source": "sec_pit_filings_duckdb",
                },
            )
            bucket["filings_count"] += 1
            fdate = str(r.get("filed_date") or "")
            if fdate and (bucket["latest_filed_date"] is None or fdate > bucket["latest_filed_date"]):
                bucket["latest_filed_date"] = fdate
            ftype = str(r.get("form_type") or "").upper()
            if ftype and ftype not in bucket["forms"]:
                bucket["forms"].append(ftype)
            stag = str(r.get("sentiment_tag") or "").lower()
            if ftype.startswith("8-K") and ("material" in stag or bool(str(r.get("items") or "").strip())):
                bucket["has_material_8k"] = True
                mat_8k_syms.add(sym)
            net_usd = _safe_opt_float(r.get("net_insider_usd"))
            if net_usd is not None:
                bucket["net_insider_usd"] = round(float(bucket["net_insider_usd"] or 0.0) + net_usd, 2)

        return {
            "available": True,
            "read_only": True,
            "as_of_date": as_of_date,
            "source": "sec_pit_filings_duckdb",
            "filings_count": len(rows),
            "material_8k_symbols": sorted(mat_8k_syms),
            "by_symbol": by_symbol,
            "recent_filings": rows[:20],
        }

    # DuckDB 无记录时降级展示本地缓存摘要
    by_sym_fallback: dict[str, dict[str, Any]] = {}
    mat_syms_fb: list[str] = []
    for sym in sorted(set(sec_8k_cache) | set(sec_f4_cache)):
        c8 = sec_8k_cache.get(sym) or {}
        c4 = sec_f4_cache.get(sym) or {}
        has_mat = bool(c8.get("has_material_8k", False))
        if has_mat:
            mat_syms_fb.append(sym)
        by_sym_fallback[sym] = {
            "symbol": sym,
            "filings_count": int(c8.get("recent_8k_count") or 0),
            "has_material_8k": has_mat,
            "latest_filed_date": None,
            "forms": (["8-K"] if c8 else []) + (["4"] if c4 else []),
            "net_insider_usd": (
                round(float(c4.get("insider_buy_usd", 0.0)) - float(c4.get("insider_sell_usd", 0.0)), 2)
                if c4
                else None
            ),
            "source": "local_cache_fallback",
        }
    return {
        "available": len(by_sym_fallback) > 0,
        "read_only": True,
        "as_of_date": as_of_date,
        "source": "local_cache_fallback" if by_sym_fallback else "unavailable",
        "filings_count": sum(int(v["filings_count"]) for v in by_sym_fallback.values()),
        "material_8k_symbols": sorted(mat_syms_fb),
        "by_symbol": by_sym_fallback,
        "recent_filings": [],
    }


def _verified_close(db_path: Path, cutoff: str | None) -> dict:
    """风控只取最近已收盘交易日，缺失时不能用更早的摘要或盘后预览代替。"""
    from datetime import date, datetime, timedelta, timezone

    from quant_system.calendar import session_bounds, to_et
    from quant_system.research_os.data_warehouse import warehouse_connection
    from quant_system.research_os.opra_defense import verified_sessions

    if not db_path.is_file():
        return {}
    now = datetime.now(timezone.utc)
    day = to_et(now).date()
    if cutoff:
        day = min(day, date.fromisoformat(cutoff))
    while not (bounds := session_bounds(day)) or bounds[1] > now:
        day -= timedelta(days=1)
    with warehouse_connection(db_path) as con:
        return verified_sessions(con, bounds[1], day).get(day, {})


def compute_tradfi_alt_overlay(
    symbols: Sequence[str],
    *,
    options_snapshots_dir: Path | None = None,
    max_gex_symbols: int = 8,
    verified_only: bool = False,
    as_of_date: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """汇总美股 OPRA 期权做市商 GEX + 曲面偏度/期限结构 + SEC Form 4/8-K + 只读 FRED 宏观与影子永续隔夜探针。"""
    clean_syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    if not clean_syms:
        return {"ok": False, "error": "empty_symbols", "items": []}

    cutoff = _normalize_as_of_date(as_of_date)
    eff_db = _resolve_warehouse_db_path(db_path)
    sec_8k = _load_sec_8k_cache_flags(clean_syms, as_of_date=cutoff)
    sec_f4 = _load_sec_form4_local_summary(clean_syms, as_of_date=cutoff)
    macro_regime = _load_macro_regime_pit(as_of_date=cutoff, db_path=eff_db)
    shadow_perp_overnight = _load_shadow_perp_overnight_pit(clean_syms, as_of_date=cutoff, db_path=eff_db)
    sec_pit_events = _load_sec_pit_events(
        clean_syms,
        as_of_date=cutoff,
        db_path=eff_db,
        sec_8k_cache=sec_8k,
        sec_f4_cache=sec_f4,
    )
    sec_pit_by_sym = sec_pit_events.get("by_symbol") if isinstance(sec_pit_events.get("by_symbol"), dict) else {}

    items: list[dict[str, Any]] = []
    real_opra_cnt = 0
    if verified_only:
        warehouse = eff_db
        if options_snapshots_dir is not None and db_path is None:
            warehouse = Path(options_snapshots_dir).parent / "research_os" / "market_warehouse.duckdb"
        closing = _verified_close(warehouse, cutoff)
    for sym in clean_syms[: max(1, int(max_gex_symbols))]:
        if verified_only:
            gex = closing.get(sym, {})
        else:
            gex = _load_local_opra_gex(sym, options_snapshots_dir, as_of_date=cutoff)
        spot = float(gex.get("spot") or gex.get("underlying_price") or 0.0)
        net_gex_m = float(gex.get("total_net_gex_m") or 0.0)
        flip = float(gex.get("zero_gamma_flip") or spot)
        gamma_regime = str(gex.get("gamma_regime") or "TRANSITION_ZONE")
        gex_src = str(gex.get("data_source") or "unavailable")
        if "opra" in gex_src.lower() or "schwab" in gex_src.lower():
            real_opra_cnt += 1
        rnd = gex.get("rnd") or {}
        left_tail = float(gex["left_tail_prob"] if verified_only and gex else
                          rnd.get("crash_prob_10pct") or rnd.get("left_tail_prob") or 0.0)
        flip_dist_pct = ((spot - flip) / max(spot, 1e-6) * 100.0) if spot > 0 else 0.0
        skew_25d = _safe_opt_float(gex.get("skew_25d"))
        term_ratio_30_90 = _safe_opt_float(gex.get("term_ratio_30_90"))
        put_call_oi_ratio = _safe_opt_float(gex.get("put_call_oi_ratio"))

        # 组合另类护城河分（正 Gamma 钉扎 + 低左尾 + 内部人净买 -> 偏稳健正向；负 Gamma / 极端偏度 / 期限倒挂 -> 防御减仓）
        gex_component = math.tanh(net_gex_m / 25.0) * 0.45
        tail_penalty = -min(0.35, max(0.0, left_tail - 0.05) * 2.0)
        skew_penalty = -min(0.20, max(0.0, (skew_25d - 0.06) * 2.5)) if skew_25d is not None else 0.0
        term_penalty = -min(0.20, max(0.0, (term_ratio_30_90 - 1.02) * 2.0)) if term_ratio_30_90 is not None else 0.0
        f4_info = sec_f4.get(sym) or {}
        insider_component = float(f4_info.get("insider_net_ratio", 0.0)) * 0.35
        e8k_info = sec_8k.get(sym) or {}
        db_sec_info = sec_pit_by_sym.get(sym) or {}
        has_mat_8k = bool(e8k_info.get("has_material_8k", False)) or (
            sec_pit_events.get("source") == "sec_pit_filings_duckdb" and bool(db_sec_info.get("has_material_8k", False))
        )
        alt_score = max(-1.0, min(1.0, gex_component + tail_penalty + skew_penalty + term_penalty + insider_component))

        items.append({
            "symbol": sym,
            "alt_score": round(alt_score, 3),
            "gamma_regime": gamma_regime,
            "net_gex_m": round(net_gex_m, 2),
            "zero_gamma_dist_pct": round(flip_dist_pct, 2),
            "left_tail_prob": round(left_tail, 4),
            "skew_25d": round(skew_25d, 4) if skew_25d is not None else None,
            "term_ratio_30_90": round(term_ratio_30_90, 4) if term_ratio_30_90 is not None else None,
            "put_call_oi_ratio": round(put_call_oi_ratio, 4) if put_call_oi_ratio is not None else None,
            "gex_source": gex_src,
            "snapshot_date": gex.get("snapshot_date", gex.get("as_of_date")),
            "insider_net_ratio": f4_info.get("insider_net_ratio"),
            "has_material_8k": has_mat_8k,
        })

    anchor = items[0] if items else {}
    return {
        "ok": True,
        "as_of_date": cutoff,
        "symbol_count": len(items),
        "real_opra_count": real_opra_cnt,
        "sec_form4_count": len(sec_f4),
        "sec_8k_count": len(sec_8k),
        "anchor_symbol": anchor.get("symbol", clean_syms[0]),
        "anchor_gamma_regime": anchor.get("gamma_regime", "TRANSITION_ZONE"),
        "anchor_net_gex_m": anchor.get("net_gex_m", 0.0),
        "anchor_gex_source": anchor.get("gex_source", "unavailable"),
        "items": items,
        "macro_regime": macro_regime,
        "shadow_perp_overnight": shadow_perp_overnight,
        "sec_pit_events": sec_pit_events,
    }
