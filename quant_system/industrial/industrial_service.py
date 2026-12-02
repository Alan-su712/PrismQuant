"""PrismQuant 工业级量化底座（L2-L4）统一只读快照与编排门面。

将四大工业组件整合为一份轻量、低延迟、零强网络依赖的结构化总览，供看板与 CLI 调用：
- L2-Data：优先加载 `.runtime/quant_system/cache/cross_asset_daily/` 跨大类真实日线（按真实交易日历交集严格对齐）；
- L2-A：延迟敏感度压测（0ms / 50ms / 200ms / 500ms / 2000ms）；
- L2-B：跨股/债/金/大宗/加密海龟 CTA + 4 组经典同业/加密市场中性配对扫描 + 4 种正交 Ensemble（含 Black-Litterman 与 IS/OOS Walk-Forward）；
- L3：本地知识库离线研究流水线（自动过四重绞肉机）；
- L4：低频 Regime 防接飞刀守门人（并将体制观点反馈给 Black-Litterman 权重层）。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.industrial.cross_asset_data import (
    CLASSIC_PAIRS_UNIVERSE,
    CTA_CROSS_ASSET_UNIVERSE,
    align_series_by_date,
    list_cached_cross_asset_summary,
    load_cached_daily_bars,
    sync_cross_asset_daily_history,
)
from quant_system.industrial.knowledge_research import (
    ingest_note_and_research,
    list_knowledge_notes,
    run_vault_batch_audit,
)
from quant_system.industrial.latency_gate import run_latency_sensitivity_gate
from quant_system.industrial.orthogonal_ensemble import (
    optimize_orthogonal_ensemble,
    run_pairs_stat_arb_engine,
    run_turtle_cta_engine,
)
from quant_system.industrial.regime_gate import (
    evaluate_regime_gate,
    load_recent_regime_history,
)
from quant_system.prism_mind.market_data_adapter import load_domain_market_spec


def _derive_companion_bars(base_bars: list[dict[str, float]], *, beta: float = 0.92, phase: float = 0.4) -> list[dict[str, float]]:
    """当本地仅缓存单支基准指数时，派生低噪声结构化对照序列用于协整引擎离线自检（明确标注来源）。"""
    out: list[dict[str, float]] = []
    if not base_bars:
        return out
    p0 = max(1e-6, float(base_bars[0].get("close") or 100.0))
    spread = 0.0
    for i, b in enumerate(base_bars):
        c = max(1e-6, float(b.get("close") or p0))
        spread = 0.78 * spread + 0.012 * math.sin(i * 0.42 + phase)
        rel = math.exp(beta * math.log(c / p0) + spread)
        px = round(100.0 * rel, 4)
        row: dict[str, Any] = {"high": round(px * 1.006, 4), "low": round(px * 0.994, 4), "close": px}
        if b.get("date"):
            row["date"] = b["date"]
        out.append(row)
    return out


def _load_real_symbol_bars(
    symbol: str,
    *,
    cross_asset_cache_dir: Path | None = None,
    max_bars: int = 750,
) -> tuple[list[dict[str, Any]] | None, str]:
    """优先读取零密钥跨资产真实缓存，其次回退 data_clean 真实匹配 CSV（绝不拿回退 SPY 冒充他股）。"""
    sym = str(symbol).strip().upper()
    cached = load_cached_daily_bars(sym, cache_dir=cross_asset_cache_dir, max_bars=max_bars)
    if len(cached) >= 80:
        return cached, f"cross_asset_daily:{sym}"

    if not sym.endswith("USDT"):
        spec = load_domain_market_spec("tradfi", symbol=sym, allow_network=False)
        src = str(spec.bar_source or "")
        if (
            spec.bars
            and len(spec.bars) >= 80
            and "synthetic" not in src.lower()
            and src.upper().endswith(f":{sym}")
        ):
            return spec.bars[-min(max_bars, 420) :], src
    return None, "unavailable_offline"


def _bars_have_dates(series_map: dict[str, list[dict[str, Any]]]) -> bool:
    return all(bool(bs) and all(bool(b.get("date")) for b in bs[:3]) for bs in series_map.values())


def build_industrial_overview(
    *,
    vault_dir: Path | None = None,
    audit_log_path: Path | None = None,
    cross_asset_cache_dir: Path | None = None,
    narrative_arena_path: Path | None = None,
    local_infra_latency_ms: int = 500,
    record_regime_audit: bool = False,
) -> dict[str, Any]:
    """构建 L2-L4 工业量化底座完整只读快照（严格零外部网络阻塞、跨资产日历交集对齐）。"""
    # 1) 加载基准 SPY 与全部可用跨大类真实日线
    spy_bars, spy_src = _load_real_symbol_bars("SPY", cross_asset_cache_dir=cross_asset_cache_dir)
    if spy_bars is None:
        spy_spec = load_domain_market_spec("tradfi", symbol="SPY", allow_network=False)
        spy_bars = spy_spec.bars[-260:]
        spy_src = str(spy_spec.bar_source)

    loaded_bars: dict[str, list[dict[str, Any]]] = {"SPY": spy_bars}
    data_sources: dict[str, str] = {"SPY": spy_src}

    all_wanted = list(CTA_CROSS_ASSET_UNIVERSE)
    for a, b in CLASSIC_PAIRS_UNIVERSE:
        if a not in all_wanted:
            all_wanted.append(a)
        if b not in all_wanted:
            all_wanted.append(b)

    for sym in all_wanted:
        if sym == "SPY":
            continue
        bars, src = _load_real_symbol_bars(sym, cross_asset_cache_dir=cross_asset_cache_dir)
        if bars is not None:
            loaded_bars[sym] = bars
            data_sources[sym] = src

    if "QQQ" not in loaded_bars:
        loaded_bars["QQQ"] = _derive_companion_bars(spy_bars, beta=0.90, phase=0.5)
        data_sources["QQQ"] = "derived_offline:QQQ"

    # 2) 构建严格日期对齐的跨大类海龟 CTA 资产池
    cta_raw: dict[str, list[dict[str, Any]]] = {}
    for sym in CTA_CROSS_ASSET_UNIVERSE:
        if sym in loaded_bars:
            cta_raw[sym] = loaded_bars[sym]

    cta_dates: list[str] = []
    if len(cta_raw) >= 2 and _bars_have_dates(cta_raw):
        # 逐个验证加入后共同交易日交集仍 >= 100 天，避免短历史品种拖垮整体窗口
        kept: dict[str, list[dict[str, Any]]] = {"SPY": cta_raw["SPY"]}
        for sym, bs in cta_raw.items():
            if sym == "SPY":
                continue
            cand = {**kept, sym: bs}
            ds, _ = align_series_by_date(cand)
            if len(ds) >= 100:
                kept[sym] = bs
        cta_dates, cta_universe = align_series_by_date(kept)
    else:
        n_common = min(len(v) for v in cta_raw.values())
        cta_universe = {sym: bs[-n_common:] for sym, bs in cta_raw.items()}

    # 3) L4 低频体制守门人（评估 SPY 宏观体制，输出防接飞刀权限与 Black-Litterman 观点）
    regime_bars = cta_universe.get("SPY") or spy_bars
    regime = evaluate_regime_gate(
        regime_bars,
        symbol="SPY",
        vault_dir=vault_dir,
        audit_log_path=audit_log_path,
        record_audit=record_regime_audit,
    )

    # 4) L2-B1 跨大类海龟 CTA 趋势引擎
    n_cta_syms = max(1, len(cta_universe))
    max_w_per_sym = min(0.35, max(0.18, round(1.35 / float(n_cta_syms), 2)))
    turtle = run_turtle_cta_engine(
        cta_universe,
        entry_window=20,
        exit_window=10,
        atr_window=20,
        risk_per_unit=0.01,
        stop_atr_mult=2.0,
        allow_short=False,
        max_weight_per_symbol=max_w_per_sym,
        max_gross_leverage=1.0,
    )

    # 5) L2-B2 多组经典市场中性协整配对诚实扫描（KO/PEP, XOM/CVX, BTC/ETH, SPY/QQQ）
    pairs_candidates: list[dict[str, Any]] = []
    best_pair_full: dict[str, Any] | None = None
    best_pair_dates: list[str] = []

    for sym_a, sym_b in CLASSIC_PAIRS_UNIVERSE:
        if sym_a not in loaded_bars or sym_b not in loaded_bars:
            continue
        ba_raw = loaded_bars[sym_a]
        bb_raw = loaded_bars[sym_b]
        p_dates: list[str] = []
        if _bars_have_dates({sym_a: ba_raw, sym_b: bb_raw}):
            p_dates, p_aligned = align_series_by_date({sym_a: ba_raw, sym_b: bb_raw})
            if len(p_dates) < 80:
                continue
            ba, bb = p_aligned[sym_a], p_aligned[sym_b]
        else:
            m_len = min(len(ba_raw), len(bb_raw))
            if m_len < 80:
                continue
            ba, bb = ba_raw[-m_len:], bb_raw[-m_len:]

        p_res = run_pairs_stat_arb_engine(
            ba,
            bb,
            sym_a=sym_a,
            sym_b=sym_b,
            lookback=55,
            entry_z=1.9,
            exit_z=0.45,
            stop_z=3.4,
        )
        if not p_res.get("ok"):
            continue
        m = p_res.get("metrics") or {}
        pairs_candidates.append(
            {
                "pair": p_res["pair"],
                "n_bars": len(ba),
                "date_range": [p_dates[0], p_dates[-1]] if p_dates else None,
                "sharpe": m.get("sharpe", 0.0),
                "total_return_pct": m.get("total_return_pct", 0.0),
                "max_drawdown_pct": m.get("max_drawdown_pct", 0.0),
                "beta_to_primary": p_res.get("beta_to_primary", 0.0),
                "median_half_life_bars": p_res.get("median_half_life_bars"),
                "stop_triggers": p_res.get("stop_triggers", 0),
                "latest": p_res.get("latest"),
            }
        )
        if best_pair_full is None or float(m.get("sharpe") or -99.0) > float(
            (best_pair_full.get("metrics") or {}).get("sharpe") or -99.0
        ):
            best_pair_full = p_res
            best_pair_dates = p_dates

    pairs_candidates.sort(key=lambda item: float(item.get("sharpe") or -99.0), reverse=True)
    if best_pair_full is None:
        best_pair_full = run_pairs_stat_arb_engine(
            cta_universe["SPY"],
            cta_universe["QQQ"],
            sym_a="SPY",
            sym_b="QQQ",
            lookback=55,
            entry_z=1.9,
            exit_z=0.45,
            stop_z=3.4,
        )

    # 6) L2-B3 严格对齐三条正交柱收益并喂给 Ensemble 组合优化器
    turtle_rets = list(turtle.get("returns") or [])
    pairs_rets = list(best_pair_full.get("returns") or [])
    spy_seq = cta_universe.get("SPY") or spy_bars
    core_rets: list[float] = []
    for i in range(max(0, len(spy_seq) - 1)):
        p0 = float(spy_seq[i].get("close") or 1.0)
        p1 = float(spy_seq[i + 1].get("close") or 1.0)
        r = ((p1 / p0) - 1.0) if (p0 > 0 and p1 > 0) else 0.0
        core_rets.append(round(0.5 * r, 6))

    # 若两端均带真实交易日标签，按收益对应日期精确对齐，杜绝美股 252 日与加密 365 日错位配权
    if cta_dates and best_pair_dates and len(cta_dates) - 1 == len(turtle_rets) and len(best_pair_dates) - 1 == len(pairs_rets):
        t_map = {cta_dates[i + 1]: turtle_rets[i] for i in range(len(turtle_rets))}
        c_map = {cta_dates[i + 1]: core_rets[i] for i in range(len(core_rets))}
        p_map = {best_pair_dates[i + 1]: pairs_rets[i] for i in range(len(pairs_rets))}
        shared_d = sorted(set(t_map.keys()) & set(c_map.keys()) & set(p_map.keys()))
        ens_turtle = [t_map[d] for d in shared_d]
        ens_pairs = [p_map[d] for d in shared_d]
        ens_core = [c_map[d] for d in shared_d]
    else:
        n_min = min(len(turtle_rets), len(pairs_rets), len(core_rets))
        ens_turtle = turtle_rets[-n_min:]
        ens_pairs = pairs_rets[-n_min:]
        ens_core = core_rets[-n_min:]

    ensemble = optimize_orthogonal_ensemble(
        {
            "turtle_cta": ens_turtle,
            "pairs_stat_arb": ens_pairs,
            "core_defensive_50": ens_core,
        },
        views=regime.get("bl_views") or None,
        is_fraction=0.60,
        purge_gap=5,
    )

    # 7) L2-A 延迟敏感度压测（评估低频海龟日线信号在 0ms-2000ms 下的衰减曲线）
    spy_cta_sigs: list[int] = []
    closes_spy = [float(b.get("close") or 0.0) for b in regime_bars]
    for i in range(len(closes_spy)):
        if i < 20:
            spy_cta_sigs.append(0)
        else:
            hi20 = max(closes_spy[i - 20 : i])
            lo10 = min(closes_spy[i - 10 : i])
            prev = spy_cta_sigs[-1]
            if prev == 0 and closes_spy[i] > hi20:
                spy_cta_sigs.append(1)
            elif prev == 1 and closes_spy[i] < lo10:
                spy_cta_sigs.append(0)
            else:
                spy_cta_sigs.append(prev)
    latency_demo = run_latency_sensitivity_gate(
        regime_bars,
        spy_cta_sigs,
        bar_seconds=86400.0,
        local_infra_latency_ms=local_infra_latency_ms,
    )

    # 8) L3 本地知识库状态与批量体检
    kb_summary = run_vault_batch_audit(
        vault_dir=vault_dir,
        limit=4,
        local_infra_latency_ms=local_infra_latency_ms,
    )

    cache_summary = list_cached_cross_asset_summary(cache_dir=cross_asset_cache_dir)

    # 9) L4+ 人性狂热与宏观叙事侦探最新缓存快照（纯本地 JSON 读取，零网络阻塞）
    try:
        from quant_system.prism_mind.narrative_arena import MarketNarrativeArena

        narrative_summary = MarketNarrativeArena(path=narrative_arena_path).summary(domain="all")
    except Exception:  # noqa: BLE001
        narrative_summary = {"ok": False, "by_domain": {}, "latest_reports": {}}

    return {
        "ok": True,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_sources": data_sources,
        "cross_asset_cache": {
            "cached_symbol_count": len(cache_summary),
            "symbols": sorted(cache_summary.keys()),
            "cta_aligned_symbols": list(cta_universe.keys()),
            "cta_aligned_bars": len(next(iter(cta_universe.values()))),
            "cta_date_range": [cta_dates[0], cta_dates[-1]] if cta_dates else None,
        },
        "l2_latency_gate": latency_demo,
        "l2_turtle_cta": {
            "ok": turtle.get("ok"),
            "metrics": turtle.get("metrics"),
            "stop_triggers": turtle.get("stop_triggers"),
            "total_entries": turtle.get("total_entries"),
            "symbols": turtle.get("symbols"),
        },
        "l2_pairs_stat_arb": {
            "ok": best_pair_full.get("ok"),
            "pair": best_pair_full.get("pair"),
            "metrics": best_pair_full.get("metrics"),
            "beta_to_primary": best_pair_full.get("beta_to_primary"),
            "median_half_life_bars": best_pair_full.get("median_half_life_bars"),
            "stop_triggers": best_pair_full.get("stop_triggers"),
            "latest": best_pair_full.get("latest"),
            "candidates": pairs_candidates,
        },
        "l2_ensemble": ensemble,
        "l3_knowledge_research": kb_summary,
        "l4_regime_gate": regime,
        "l4_regime_history": load_recent_regime_history(audit_log_path, limit=6),
        "l4_narrative_detective": narrative_summary,
    }


__all__ = [
    "build_industrial_overview",
    "ingest_note_and_research",
    "list_knowledge_notes",
    "sync_cross_asset_daily_history",
]
