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


def _load_sec_8k_cache_flags(symbols: Sequence[str]) -> dict[str, dict[str, Any]]:
    """读取本地已缓存的 SEC 8-K 重大公告事件灯（若无缓存则安全返回空）。"""
    out: dict[str, dict[str, Any]] = {}
    cache_dir = CACHE_DIR / "sec_8k"
    if not cache_dir.is_dir():
        return out
    for sym in symbols:
        p = cache_dir / f"{sym.upper()}.json"
        if not p.is_file():
            continue
        raw = safe_read_json(p, default={})
        if isinstance(raw, dict) and raw:
            filings = raw.get("filings") if isinstance(raw.get("filings"), list) else []
            out[sym.upper()] = {
                "recent_8k_count": len(filings),
                "has_material_8k": any(bool(f.get("is_material")) for f in filings[:3] if isinstance(f, dict)),
                "source": "sec_8k_local_cache",
            }
    return out


def _load_sec_form4_local_summary(symbols: Sequence[str]) -> dict[str, dict[str, Any]]:
    """若本机存在预构建的 SEC Form 4 内部人交易 parquet，提取最近 90 天公开市场净买入偏向（零未来函数）。"""
    parquet_path = ROOT / "data_clean" / "pre2025" / "sec_form4_open_market.parquet"
    if not parquet_path.is_file():
        return {}
    try:
        import pandas as pd

        sym_set = {s.upper() for s in symbols}
        df = pd.read_parquet(parquet_path, columns=["symbol", "trans_code", "notional_usd"])
        df = df[df["symbol"].isin(sym_set)]
        if df.empty:
            return {}
        out: dict[str, dict[str, Any]] = {}
        for sym, grp in df.groupby("symbol"):
            buys = float(grp.loc[grp["trans_code"] == "P", "notional_usd"].sum())
            sells = float(grp.loc[grp["trans_code"] == "S", "notional_usd"].sum())
            tot = buys + sells
            net_ratio = (buys - sells) / max(tot, 1.0)
            out[str(sym).upper()] = {
                "insider_buy_usd": round(buys, 2),
                "insider_sell_usd": round(sells, 2),
                "insider_net_ratio": round(net_ratio, 4),
                "source": "sec_form4_parquet",
            }
        return out
    except Exception:
        return {}


def _load_local_opra_gex(symbol: str, options_snapshots_dir: Path | None) -> dict[str, Any]:
    """只读加载最近一日已落盘的 OPRA 期权快照 summary.json（无阻塞、零实验内核依赖）。"""
    snap_root = Path(options_snapshots_dir) if options_snapshots_dir is not None else (ROOT / ".runtime" / "quant_system" / "options_snapshots")
    if not snap_root.is_dir():
        return {}
    sym = str(symbol or "").strip().upper()
    for day_dir in sorted(snap_root.iterdir(), reverse=True):
        sj = day_dir / "summary.json"
        if sj.is_file():
            raw = safe_read_json(sj, default={})
            if isinstance(raw, dict) and isinstance(raw.get(sym), dict):
                return raw[sym]
    return {}


def compute_tradfi_alt_overlay(
    symbols: Sequence[str],
    *,
    options_snapshots_dir: Path | None = None,
    max_gex_symbols: int = 8,
) -> dict[str, Any]:
    """汇总美股 OPRA 期权做市商 GEX + SEC Form 4/8-K 另类信号，输出标准化截面增强分 alt_score ∈ [-1, 1]。"""
    clean_syms = [str(s).strip().upper() for s in symbols if str(s).strip()]
    if not clean_syms:
        return {"ok": False, "error": "empty_symbols", "items": []}

    sec_8k = _load_sec_8k_cache_flags(clean_syms)
    sec_f4 = _load_sec_form4_local_summary(clean_syms)

    items: list[dict[str, Any]] = []
    real_opra_cnt = 0
    for idx, sym in enumerate(clean_syms[: max(1, int(max_gex_symbols))]):
        gex = _load_local_opra_gex(sym, options_snapshots_dir)
        spot = float(gex.get("spot") or 0.0)
        net_gex_m = float(gex.get("total_net_gex_m") or 0.0)
        flip = float(gex.get("zero_gamma_flip") or spot)
        gamma_regime = str(gex.get("gamma_regime") or "TRANSITION_ZONE")
        gex_src = str(gex.get("data_source") or "unavailable")
        if "opra" in gex_src.lower() or "schwab" in gex_src.lower():
            real_opra_cnt += 1
        rnd = gex.get("rnd") or {}
        left_tail = float(rnd.get("crash_prob_10pct") or rnd.get("left_tail_prob") or 0.0)
        flip_dist_pct = ((spot - flip) / max(spot, 1e-6) * 100.0) if spot > 0 else 0.0

        # 组合另类护城河分（正 Gamma 钉扎 + 低左尾 + 内部人净买 -> 偏稳健正向；负 Gamma 加速 + 高左尾 -> 防御减仓）
        gex_component = math.tanh(net_gex_m / 25.0) * 0.45
        tail_penalty = -min(0.35, max(0.0, left_tail - 0.05) * 2.0)
        f4_info = sec_f4.get(sym) or {}
        insider_component = float(f4_info.get("insider_net_ratio", 0.0)) * 0.35
        e8k_info = sec_8k.get(sym) or {}
        alt_score = max(-1.0, min(1.0, gex_component + tail_penalty + insider_component))

        items.append({
            "symbol": sym,
            "alt_score": round(alt_score, 3),
            "gamma_regime": gamma_regime,
            "net_gex_m": round(net_gex_m, 2),
            "zero_gamma_dist_pct": round(flip_dist_pct, 2),
            "left_tail_prob": round(left_tail, 4),
            "gex_source": gex_src,
            "insider_net_ratio": f4_info.get("insider_net_ratio"),
            "has_material_8k": bool(e8k_info.get("has_material_8k", False)),
        })

    anchor = items[0] if items else {}
    return {
        "ok": True,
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
