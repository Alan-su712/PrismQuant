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


def _normalize_as_of_date(as_of_date: str | None) -> str | None:
    """规范化 PIT 截断日期为 YYYY-MM-DD（空值返回 None 表示不截断）。"""
    if as_of_date is None:
        return None
    s = str(as_of_date).strip()
    if not s:
        return None
    return s[:10]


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
                    f_date = _normalize_as_of_date(
                        f.get("filing_date") or f.get("filed_at") or f.get("date")
                    )
                    if f_date is not None and f_date <= cutoff:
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

        if avail_cols is not None:
            sym_col = next((c for c in ("symbol", "ticker") if c in avail_cols), None)
            code_col = next((c for c in ("trans_code", "transaction_code") if c in avail_cols), None)
            val_col = next((c for c in ("notional_usd", "dollar_value") if c in avail_cols), None)
            date_col = next((c for c in ("filing_date", "filed_date", "acceptance_date", "trans_date") if c in avail_cols), None)
            if not (sym_col and code_col and val_col):
                return {}
            cols_to_read = [sym_col, code_col, val_col]
            if date_col is not None:
                cols_to_read.append(date_col)
            df = pd.read_parquet(pq_path, columns=cols_to_read)
        else:
            df = pd.read_parquet(pq_path)
            sym_col = next((c for c in ("symbol", "ticker") if c in df.columns), None)
            code_col = next((c for c in ("trans_code", "transaction_code") if c in df.columns), None)
            val_col = next((c for c in ("notional_usd", "dollar_value") if c in df.columns), None)
            date_col = next((c for c in ("filing_date", "filed_date", "acceptance_date", "trans_date") if c in df.columns), None)
            if not (sym_col and code_col and val_col):
                return {}

        df = df.copy()
        df[sym_col] = df[sym_col].astype(str).str.strip().str.upper()
        df = df[df[sym_col].isin(sym_set)]
        if cutoff is not None and date_col is not None:
            d_str = df[date_col].astype(str).str.strip().str.slice(0, 10)
            df = df[d_str.notna() & (d_str != "") & (d_str != "NaT") & (d_str != "None") & (d_str <= cutoff)]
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
    for day_dir in sorted(snap_root.iterdir(), reverse=True):
        if not day_dir.is_dir():
            continue
        if cutoff is not None and day_dir.name[:10] > cutoff:
            continue
        sj = day_dir / "summary.json"
        if sj.is_file():
            raw = safe_read_json(sj, default={})
            if isinstance(raw, dict) and isinstance(raw.get(sym), dict):
                return {**raw[sym], "snapshot_date": day_dir.name}
        pq = day_dir / f"{sym}.parquet"
        if pq.is_file():
            try:
                from dataclasses import asdict
                import pandas as pd
                from quant_system.options.schwab_chain import compute_chain_gex_and_tail, summarize_surface

                df = pd.read_parquet(pq)
                if not df.empty:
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


def compute_tradfi_alt_overlay(
    symbols: Sequence[str],
    *,
    options_snapshots_dir: Path | None = None,
    max_gex_symbols: int = 8,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """汇总美股 OPRA 期权做市商 GEX + 曲面偏度/期限结构 + SEC Form 4/8-K 另类信号，输出标准化截面增强分 alt_score ∈ [-1, 1]。"""
    clean_syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    if not clean_syms:
        return {"ok": False, "error": "empty_symbols", "items": []}

    cutoff = _normalize_as_of_date(as_of_date)
    sec_8k = _load_sec_8k_cache_flags(clean_syms, as_of_date=cutoff)
    sec_f4 = _load_sec_form4_local_summary(clean_syms, as_of_date=cutoff)

    items: list[dict[str, Any]] = []
    real_opra_cnt = 0
    for idx, sym in enumerate(clean_syms[: max(1, int(max_gex_symbols))]):
        gex = _load_local_opra_gex(sym, options_snapshots_dir, as_of_date=cutoff)
        spot = float(gex.get("spot") or gex.get("underlying_price") or 0.0)
        net_gex_m = float(gex.get("total_net_gex_m") or 0.0)
        flip = float(gex.get("zero_gamma_flip") or spot)
        gamma_regime = str(gex.get("gamma_regime") or "TRANSITION_ZONE")
        gex_src = str(gex.get("data_source") or "unavailable")
        if "opra" in gex_src.lower() or "schwab" in gex_src.lower():
            real_opra_cnt += 1
        rnd = gex.get("rnd") or {}
        left_tail = float(rnd.get("crash_prob_10pct") or rnd.get("left_tail_prob") or 0.0)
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
            "snapshot_date": gex.get("snapshot_date"),
            "insider_net_ratio": f4_info.get("insider_net_ratio"),
            "has_material_8k": bool(e8k_info.get("has_material_8k", False)),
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
    }
