"""实验室硬核纯数学风控叠加层（将全仓前沿数学成果以严格因果、零过拟合方式嫁接回 Pure-Math CTA 主引擎）。

设计红线：
1. 只做「只读风控降仓 / 防踩踏拦截 / 个股黑天鹅折扣」，绝不篡改 CTA 的核心多空选股方向；
2. 全链路严格因果、零外网阻塞、容错降级（任何依赖数据缺失或过期均安全回退为 1.0x 放行）；
3. 四大护城河阀门：
   - Valve 1（美股 + 加密共享）：RMT 随机矩阵 Marchenko-Pastur 去噪 × SPD Fisher-Rao 测地距离体制漂移阀；
   - Valve 2（美股专属）：十维数学流形危机预警阀（直连 evolved_genome.json 的 Hawkes η / Wasserstein / TDA H1 / Koopman 遥测）；
   - Valve 3（美股专属）：OPRA 期权做市商 Gamma Exposure (GEX) 负伽马防御 + SEC 8-K 重大公告个股折扣；
   - Valve 4（加密专属）：PrismChronos 贝叶斯强平级联势能场「超临界雪崩反挡车拦截」。
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from quant_system.paths import RUNTIME


def _extract_returns_matrix(
    panel: dict[str, list[dict[str, float | int]]],
    *,
    max_bars: int = 120,
) -> tuple[list[str], np.ndarray | None]:
    """从标准 OHLCV panel 提取对齐的对数收益率矩阵 (T, N)，严格无未来函数。"""
    syms = [s for s, rows in (panel or {}).items() if isinstance(rows, list) and len(rows) >= 16]
    if len(syms) < 2:
        return [], None
    min_len = min(min(len(panel[s]), int(max_bars)) for s in syms)
    if min_len < 15:
        return [], None
    cols: list[np.ndarray] = []
    valid_syms: list[str] = []
    for s in syms:
        closes = np.array([float(r.get("c") or r.get("close") or 0.0) for r in panel[s][-min_len:]], dtype=np.float64)
        if np.all(closes > 0.0):
            rets = np.diff(np.log(closes))
            if np.all(np.isfinite(rets)) and float(np.std(rets)) > 1e-10:
                cols.append(rets)
                valid_syms.append(s)
    if len(cols) < 2:
        return [], None
    return valid_syms, np.column_stack(cols)


def evaluate_rmt_regime_valve(
    panel: dict[str, list[dict[str, float | int]]],
    *,
    recent_window: int = 20,
    baseline_window: int = 60,
) -> dict[str, Any]:
    """Valve 1：RMT 随机矩阵去噪 + SPD Fisher-Rao 测地距离体制漂移降仓阀（美股 & 加密共享）。"""
    default_out = {
        "active": False,
        "regime": "CALM",
        "de_risk_multiplier": 1.0,
        "normalized_geodesic": 0.0,
        "absorption_ratio": 0.0,
    }
    try:
        from quant_system.experimental.rmt_fisher_rao import analyze_rmt_fisher_rao_regime

        syms, mat = _extract_returns_matrix(panel, max_bars=max(80, baseline_window + 10))
        if mat is None or mat.shape[0] < 14 or mat.shape[1] < 2:
            return default_out
        res = analyze_rmt_fisher_rao_regime(
            mat,
            symbols=syms,
            recent_window=recent_window,
            baseline_window=baseline_window,
        )
        mult = max(0.55, min(1.0, float(res.get("de_risk_multiplier") or 1.0)))
        return {
            "active": True,
            "regime": str(res.get("regime") or "CALM"),
            "de_risk_multiplier": round(mult, 4),
            "normalized_geodesic": float(res.get("normalized_geodesic") or 0.0),
            "absorption_ratio": float(res.get("absorption_ratio") or 0.0),
            "n_assets": int(res.get("n_assets") or len(syms)),
        }
    except Exception:  # noqa: BLE001
        return default_out


def evaluate_manifold_crisis_valve(
    *,
    genome_path: Path | None = None,
    max_age_days: int = 10,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Valve 2（美股专属）：读取十维数学流形每日收盘演进遥测（Hawkes / Wasserstein / TDA / Koopman）。"""
    default_out = {
        "active": False,
        "de_risk_multiplier": 1.0,
        "alerts": [],
        "as_of_date": "",
    }
    gpath = Path(genome_path) if genome_path is not None else (RUNTIME / "evolved_genome.json")
    if not gpath.is_file():
        return default_out
    try:
        raw = json.loads(gpath.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return default_out
        telem = raw.get("telemetry") if isinstance(raw.get("telemetry"), dict) else {}
        as_of = str(telem.get("as_of_date") or raw.get("last_processed_date") or "").strip()
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if as_of:
            try:
                dt_as = datetime.fromisoformat(as_of[:10]).replace(tzinfo=timezone.utc)
                age_days = (ref_now - dt_as).total_seconds() / 86400.0
                if age_days > float(max_age_days):
                    return {**default_out, "as_of_date": as_of, "stale": True}
            except ValueError:
                pass

        hawkes_eta = float(telem.get("hawkes_eta") or 0.0)
        wass_frag = float(telem.get("wasserstein_fragility") or 0.0)
        tda_ratio = float(telem.get("tda_instability_ratio") or 0.0)
        koop_rad = float(telem.get("koopman_radius") or 0.0)

        mult = 1.0
        alerts: list[str] = []
        if hawkes_eta >= 0.90:
            mult *= 0.72
            alerts.append(f"HAWKES_SUPERCRITICAL({hawkes_eta:.2f})")
        elif hawkes_eta >= 0.78:
            mult *= 0.88
            alerts.append(f"HAWKES_ELEVATED({hawkes_eta:.2f})")

        if wass_frag >= 0.75:
            mult *= 0.85
            alerts.append(f"WASSERSTEIN_FRAGILE({wass_frag:.2f})")

        if tda_ratio >= 1.80:
            mult *= 0.86
            alerts.append(f"TDA_H1_INSTABILITY({tda_ratio:.2f})")

        if koop_rad >= 1.15:
            mult *= 0.88
            alerts.append(f"KOOPMAN_DIVERGENCE({koop_rad:.2f})")

        mult = round(max(0.60, min(1.0, mult)), 4)
        return {
            "active": True,
            "de_risk_multiplier": mult,
            "alerts": alerts,
            "as_of_date": as_of,
            "hawkes_eta": round(hawkes_eta, 4),
            "wasserstein_fragility": round(wass_frag, 4),
            "tda_instability_ratio": round(tda_ratio, 4),
            "koopman_radius": round(koop_rad, 4),
        }
    except Exception:  # noqa: BLE001
        return default_out


def evaluate_tradfi_gex_and_8k_valve(
    symbols: Sequence[str],
    *,
    options_snapshots_dir: Path | None = None,
) -> dict[str, Any]:
    """Valve 3（美股专属）：OPRA 真实做市商负 Gamma 防御 + SEC 8-K 重大公告个股避险折扣。"""
    default_out: dict[str, Any] = {
        "active": False,
        "macro_de_risk_multiplier": 1.0,
        "symbol_penalties": {},
        "anchor_gamma_regime": "UNAVAILABLE",
        "real_opra_count": 0,
    }
    clean_syms = [str(s).strip().upper() for s in (symbols or []) if str(s).strip()]
    if not clean_syms:
        return default_out
    try:
        from quant_system.research_os.tradfi_alt_factors import compute_tradfi_alt_overlay

        ordered = (["SPY"] if "SPY" not in clean_syms else []) + clean_syms
        ov = compute_tradfi_alt_overlay(
            ordered,
            options_snapshots_dir=options_snapshots_dir,
            max_gex_symbols=min(10, len(ordered)),
        )
        if not ov.get("ok"):
            return default_out

        real_opra = int(ov.get("real_opra_count") or 0)
        items = list(ov.get("items") or [])
        macro_mult = 1.0
        anchor_regime = str(ov.get("anchor_gamma_regime") or "TRANSITION_ZONE")
        if real_opra > 0 and items:
            anchor = items[0]
            left_tail = float(anchor.get("left_tail_prob") or 0.0)
            if anchor_regime == "NEGATIVE_GAMMA" and left_tail >= 0.08:
                macro_mult = 0.82
            elif anchor_regime == "NEGATIVE_GAMMA":
                macro_mult = 0.90

        sym_penalties: dict[str, float] = {}
        for it in items:
            sym = str(it.get("symbol") or "").upper()
            if sym and bool(it.get("has_material_8k", False)):
                sym_penalties[sym] = 0.70

        return {
            "active": bool(real_opra > 0 or sym_penalties),
            "macro_de_risk_multiplier": round(macro_mult, 4),
            "symbol_penalties": sym_penalties,
            "anchor_gamma_regime": anchor_regime,
            "real_opra_count": real_opra,
        }
    except Exception:  # noqa: BLE001
        return default_out


def apply_tradfi_lab_risk_overlay(
    raw_weights: dict[str, float],
    panel: dict[str, list[dict[str, float | int]]],
    *,
    genome_path: Path | None = None,
    options_snapshots_dir: Path | None = None,
    now: datetime | None = None,
) -> tuple[dict[str, float], dict[str, Any]]:
    """合成美股三大纯数学风控阀（RMT × 十维流形 × OPRA GEX/8-K），并将减仓敞口转入 SHY 防御。"""
    if not raw_weights:
        return {"SHY": 1.0}, {"combined_multiplier": 0.0}

    rmt = evaluate_rmt_regime_valve(panel)
    manifold = evaluate_manifold_crisis_valve(genome_path=genome_path, now=now)
    gex_8k = evaluate_tradfi_gex_and_8k_valve(list(raw_weights.keys()), options_snapshots_dir=options_snapshots_dir)

    # 1) 个股级 SEC 8-K 重大公告折扣
    sym_penalties = gex_8k.get("symbol_penalties") or {}
    adjusted: dict[str, float] = {}
    for sym, wt in raw_weights.items():
        w = max(0.0, float(wt))
        if sym in sym_penalties:
            w *= float(sym_penalties[sym])
        if w > 1e-4:
            adjusted[sym] = w

    # 2) 组合级防御乘子（下限 0.45，避免极端多重重叠把美股完全打空到 0）
    comb_mult = round(
        max(
            0.45,
            min(
                1.0,
                float(rmt["de_risk_multiplier"])
                * float(manifold["de_risk_multiplier"])
                * float(gex_8k["macro_de_risk_multiplier"]),
            ),
        ),
        4,
    )

    out_weights: dict[str, float] = {}
    for sym, w in adjusted.items():
        nw = round(w * comb_mult, 6)
        if nw > 1e-4:
            out_weights[sym] = nw

    orig_tot = min(0.95, sum(max(0.0, float(v)) for v in raw_weights.values()))
    new_tot = sum(out_weights.values())
    defensive_shy = round(max(0.0, orig_tot - new_tot), 6)
    if defensive_shy >= 0.05:
        out_weights["SHY"] = round(out_weights.get("SHY", 0.0) + defensive_shy, 6)

    diag = {
        "combined_multiplier": comb_mult,
        "defensive_shy_weight": defensive_shy,
        "rmt": rmt,
        "manifold": manifold,
        "gex_8k": gex_8k,
    }
    return (out_weights if out_weights else {"SHY": 1.0}), diag


def evaluate_chronos_cascade_guard(
    symbol: str,
    bars: list[dict[str, float | int]],
    proposed_side: str,
    *,
    funding_8h_pct: float = 0.01,
    open_interest_usd: float = 0.0,
    lob_depth_usd: float = 150_000.0,
) -> dict[str, Any]:
    """Valve 4（加密专属）：PrismChronos 贝叶斯强平级联势能场「超临界雪崩反挡车拦截」。

    只做确定性防踩踏拦截：
    - 当 `phase_regime == "SUPERCRITICAL_DOWN"`（下方多头连环爆仓踩踏爆发）时，拦截逆势开 `LONG`；
    - 当 `phase_regime == "SUPERCRITICAL_UP"`（上方空头逼空轧空踩踏爆发）时，拦截逆势开 `SHORT`。
    """
    side_u = str(proposed_side or "").strip().upper()
    default_out = {
        "allow_open": True,
        "phase_regime": "SUBCRITICAL_NEUTRAL",
        "dominant_criticality": 0.0,
        "reason": "PASS",
    }
    if not bars or len(bars) < 8 or side_u not in {"LONG", "SHORT"}:
        return default_out
    try:
        from quant_system.prism_core.chronos_kernel.liquidation_cascade_field import LiquidationCascadeField

        tail = bars[-36:]
        closes = [float(b.get("c") or b.get("close") or 0.0) for b in tail]
        if any(c <= 0.0 for c in closes):
            return default_out

        # 计算粗略 ATR% 与末段动量 (bps)
        trs = [
            abs(float(b.get("h") or c) - float(b.get("l") or c)) / max(c, 1e-9)
            for b, c in zip(tail[-14:], closes[-14:])
        ]
        atr_pct = max(0.3, min(8.0, (sum(trs) / max(1, len(trs))) * 100.0))
        prev_c = closes[-2]
        cur_c = closes[-1]
        mom_bps = ((cur_c - prev_c) / max(prev_c, 1e-9)) * 10_000.0

        # 若未传入真实 OI，按成交量均值保守推算合理 OI 尺度，确保势能场稳健工作
        oi_usd = float(open_interest_usd or 0.0)
        if oi_usd <= 0.0:
            avg_vol_usd = sum(float(b.get("v") or 0.0) * c for b, c in zip(tail[-12:], closes[-12:])) / max(1, min(12, len(tail)))
            oi_usd = max(5_000_000.0, min(500_000_000.0, avg_vol_usd * 8.0))

        field = LiquidationCascadeField(symbol=str(symbol).upper())
        field.seed_equilibrium_open_interest(
            mark_price=closes[0],
            open_interest_usd=oi_usd,
            funding_8h_pct=float(funding_8h_pct or 0.01),
            atr_pct=atr_pct,
        )
        for idx in range(1, len(tail)):
            b = tail[idx]
            c = closes[idx]
            hi = float(b.get("h") or c)
            lo = float(b.get("l") or c)
            bar_oi = float(b.get("oi") or b.get("open_interest_usd") or oi_usd)
            bar_fr = float(b.get("fr") or b.get("funding_rate") or funding_8h_pct or 0.01)
            field.step_bar_or_tick(
                mark_price=c,
                high_price=max(hi, c),
                low_price=min(lo, c) if lo > 0 else c,
                open_interest_usd=bar_oi if bar_oi > 0 else oi_usd,
                funding_8h_pct=bar_fr,
                atr_pct=atr_pct,
            )

        diag = field.diagnose(
            mark_price=cur_c,
            lob_bid_depth_usd=float(lob_depth_usd),
            lob_ask_depth_usd=float(lob_depth_usd),
            horizon_pct=max(1.5, min(3.5, atr_pct * 1.4)),
            price_momentum_bps=mom_bps,
        )
        regime = str(diag.phase_regime)
        blocked = (regime == "SUPERCRITICAL_DOWN" and side_u == "LONG") or (
            regime == "SUPERCRITICAL_UP" and side_u == "SHORT"
        )
        return {
            "allow_open": not blocked,
            "phase_regime": regime,
            "dominant_criticality": float(diag.dominant_criticality),
            "criticality_up": float(diag.criticality_up),
            "criticality_down": float(diag.criticality_down),
            "reason": f"CHRONOS_ANTI_KNIFE:{regime}" if blocked else "PASS",
        }
    except Exception:  # noqa: BLE001
        return default_out
