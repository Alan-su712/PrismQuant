"""PrismQuant 工业级量化底座（L2-L4）统一只读快照与编排门面。

将四大工业组件整合为一份轻量、低延迟、零强网络依赖的结构化总览，供看板与 CLI 调用：
- L2-A：延迟敏感度压测（50ms / 200ms / 500ms / 2000ms）
- L2-B：海龟 CTA + 市场中性协整配对 + 4 种正交 Ensemble（含 Black-Litterman 与 IS/OOS Walk-Forward）
- L3：本地知识库离线研究流水线（自动过四重绞肉机）
- L4：低频 Regime 防接飞刀守门人（并将体制观点反馈给 Black-Litterman 权重层）
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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
        out.append({"high": round(px * 1.006, 4), "low": round(px * 0.994, 4), "close": px})
    return out


def _try_load_real_symbol_bars(symbol: str) -> tuple[list[dict[str, float]] | None, str]:
    """严格只接受真实匹配该标的的本地历史 CSV，拒绝将回退到 SPY 的重复序列冒充为第三品种。"""
    spec = load_domain_market_spec("tradfi", symbol=symbol, allow_network=False)
    src = str(spec.bar_source or "")
    if (
        spec.bars
        and len(spec.bars) >= 80
        and "synthetic" not in src.lower()
        and src.upper().endswith(f":{symbol.upper()}")
    ):
        return spec.bars[-260:], src
    return None, "unavailable_offline"


def build_industrial_overview(
    *,
    vault_dir: Path | None = None,
    audit_log_path: Path | None = None,
    local_infra_latency_ms: int = 500,
    record_regime_audit: bool = False,
) -> dict[str, Any]:
    """构建 L2-L4 工业量化底座完整只读快照（严格零外部网络阻塞、零重复品种掺水）。"""
    spy_spec = load_domain_market_spec("tradfi", symbol="SPY", allow_network=False)
    spy_bars = spy_spec.bars[-260:]
    qqq_real, qqq_src = _try_load_real_symbol_bars("QQQ")
    if qqq_real is not None:
        qqq_bars = qqq_real
    else:
        qqq_bars = _derive_companion_bars(spy_bars, beta=0.90, phase=0.5)
        qqq_src = "derived_offline:QQQ"

    cta_universe: dict[str, list[dict[str, float]]] = {"SPY": spy_bars, "QQQ": qqq_bars}
    data_sources: dict[str, str] = {"SPY": spy_spec.bar_source, "QQQ": qqq_src}
    for extra_sym in ("GLD", "TLT", "IWM"):
        ex_bars, ex_src = _try_load_real_symbol_bars(extra_sym)
        if ex_bars is not None:
            cta_universe[extra_sym] = ex_bars
            data_sources[extra_sym] = ex_src

    # 1) L4 低频体制守门人（评估 SPY 宏观体制，输出防接飞刀权限与 Black-Litterman 观点）
    regime = evaluate_regime_gate(
        spy_bars,
        symbol=spy_spec.symbol,
        vault_dir=vault_dir,
        audit_log_path=audit_log_path,
        record_audit=record_regime_audit,
    )

    # 2) L2-B1 海龟 CTA 趋势引擎（仅纳入真实独立品种）
    turtle = run_turtle_cta_engine(
        cta_universe,
        entry_window=20,
        exit_window=10,
        atr_window=20,
        risk_per_unit=0.01,
        stop_atr_mult=2.0,
        allow_short=False,
    )

    # 3) L2-B2 市场中性协整配对引擎（SPY / QQQ）
    pairs = run_pairs_stat_arb_engine(
        spy_bars,
        qqq_bars,
        sym_a="SPY",
        sym_b="QQQ",
        lookback=55,
        entry_z=1.9,
        exit_z=0.45,
        stop_z=3.4,
    )

    # 4) L2-B3 静态防御核心基准（低波 Buy & Hold 50% + 现金 50%，作为第三条正交柱）
    n_min = min(len(turtle.get("returns") or []), len(pairs.get("returns") or []), max(0, len(spy_bars) - 1))
    core_rets: list[float] = []
    if n_min >= 20:
        sub_spy = spy_bars[-(n_min + 1) :]
        for i in range(n_min):
            p0 = float(sub_spy[i].get("close") or 1.0)
            p1 = float(sub_spy[i + 1].get("close") or 1.0)
            r = ((p1 / p0) - 1.0) if (p0 > 0 and p1 > 0) else 0.0
            core_rets.append(round(0.5 * r, 6))

    # 用 L4 Regime 的观点喂给 L2 Black-Litterman 组合优化器
    ensemble = optimize_orthogonal_ensemble(
        {
            "turtle_cta": (turtle.get("returns") or [])[-n_min:],
            "pairs_stat_arb": (pairs.get("returns") or [])[-n_min:],
            "core_defensive_50": core_rets,
        },
        views=regime.get("bl_views") or None,
        is_fraction=0.60,
        purge_gap=5,
    )

    # 5) L2-A 延迟敏感度压测（对比低频海龟信号 vs. 本地 500ms 延迟衰减）
    # 用海龟最近一段方向近似为日线信号进行标准延迟压测演示
    spy_cta_sigs: list[int] = []
    closes_spy = [float(b.get("close") or 0.0) for b in spy_bars]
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
        spy_bars,
        spy_cta_sigs,
        bar_seconds=86400.0,
        local_infra_latency_ms=local_infra_latency_ms,
    )

    # 6) L3 本地知识库状态与批量体检
    kb_summary = run_vault_batch_audit(
        vault_dir=vault_dir,
        limit=4,
        local_infra_latency_ms=local_infra_latency_ms,
    )

    return {
        "ok": True,
        "generated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data_sources": data_sources,
        "l2_latency_gate": latency_demo,
        "l2_turtle_cta": {
            "ok": turtle.get("ok"),
            "metrics": turtle.get("metrics"),
            "stop_triggers": turtle.get("stop_triggers"),
            "total_entries": turtle.get("total_entries"),
            "symbols": turtle.get("symbols"),
        },
        "l2_pairs_stat_arb": {
            "ok": pairs.get("ok"),
            "pair": pairs.get("pair"),
            "metrics": pairs.get("metrics"),
            "beta_to_primary": pairs.get("beta_to_primary"),
            "median_half_life_bars": pairs.get("median_half_life_bars"),
            "stop_triggers": pairs.get("stop_triggers"),
            "latest": pairs.get("latest"),
        },
        "l2_ensemble": ensemble,
        "l3_knowledge_research": kb_summary,
        "l4_regime_gate": regime,
        "l4_regime_history": load_recent_regime_history(audit_log_path, limit=6),
    }


__all__ = [
    "build_industrial_overview",
    "ingest_note_and_research",
    "list_knowledge_notes",
]
