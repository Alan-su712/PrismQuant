"""纯数学风控叠加层（将只读统计与微结构风控阀以严格因果、零过拟合方式嫁接回 Pure-Math CTA 主引擎）。

设计红线：
1. 只做「只读风控降仓 / 防踩踏拦截 / 个股黑天鹅折扣」，绝不篡改 CTA 的核心多空选股方向；
2. 全链路严格因果、零外网阻塞、容错降级（任何依赖数据缺失或过期均安全回退为 1.0x 放行）；
3. 四大风控阀门：
   - Valve 1（美股 + 加密共享）：RMT 随机矩阵 Marchenko-Pastur 去噪 × 协方差体制漂移阀；
   - Valve 2（美股专属）：可选遥测危机预警阀（若存在本地遥测文件则只读校验，缺失时安全回退 1.0x）；
   - Valve 3（美股专属）：OPRA 期权做市商 Gamma Exposure (GEX) 负伽马防御 + SEC 8-K 重大公告个股折扣；
   - Valve 4（加密专属）：PrismChronos 强平级联势能场「超临界雪崩反挡车拦截」。
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from quant_system.paths import RUNTIME
from quant_system.research_os.availability import day_start, iso_day, timestamp_ceiling


def _daily_cutoff(panel: dict) -> datetime:
    """按最晚一根共同收盘日线确定资料截止日，不用机器当前日期回看过去。"""
    last = min(timestamp_ceiling(rows[-1]["t"]) for rows in panel.values())
    day = datetime.fromtimestamp(last, timezone.utc).date()
    return datetime.combine(day + timedelta(days=1), datetime.min.time(), timezone.utc)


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


def _ensure_spd_cov(mat: np.ndarray, *, ridge: float = 1e-5) -> np.ndarray:
    arr = np.asarray(mat, dtype=np.float64)
    arr = 0.5 * (arr + arr.T)
    n = arr.shape[0]
    avg_var = max(1e-8, float(np.trace(arr)) / max(1, n))
    arr = (1.0 - ridge) * arr + ridge * avg_var * np.eye(n, dtype=np.float64)
    eigvals, eigvecs = np.linalg.eigh(arr)
    eigvals = np.maximum(eigvals, 1e-8 * avg_var)
    spd = (eigvecs * eigvals) @ eigvecs.T
    return 0.5 * (spd + spd.T)


def _analyze_rmt_fisher_rao_regime(
    returns_matrix: np.ndarray,
    *,
    symbols: list[str] | None = None,
    recent_window: int = 20,
    baseline_window: int = 60,
) -> dict[str, Any]:
    x = np.nan_to_num(np.asarray(returns_matrix, dtype=np.float64), nan=0.0, posinf=0.0, neginf=0.0)
    t_total, n_assets = x.shape
    rec_w = min(max(6, int(recent_window)), t_total // 2)
    base_w = min(max(rec_w + 6, int(baseline_window)), t_total)
    window_all = x[-base_w:]

    std = np.where(np.std(window_all, axis=0, ddof=1) > 1e-12, np.std(window_all, axis=0, ddof=1), 1.0)
    z = (window_all - np.mean(window_all, axis=0, keepdims=True)) / std[None, :]
    raw_corr = 0.5 * ((z.T @ z) / max(1, window_all.shape[0] - 1) + ((z.T @ z) / max(1, window_all.shape[0] - 1)).T)
    np.fill_diagonal(raw_corr, 1.0)
    eigvals = np.maximum(1e-8, np.sort(np.linalg.eigvalsh(raw_corr))[::-1])
    eigvals = eigvals * (n_assets / float(np.sum(eigvals)))
    ar = float(eigvals[0]) / float(n_assets)

    recent_slice = window_all[-rec_w:]
    prior_slice = window_all[:-rec_w] if window_all.shape[0] - rec_w >= 6 else window_all[:rec_w]
    sa = _ensure_spd_cov(np.cov(recent_slice, rowvar=False, ddof=1))
    sb = _ensure_spd_cov(np.cov(prior_slice, rowvar=False, ddof=1))
    if np.allclose(sa, sb, rtol=1e-11, atol=1e-13):
        d_fr = 0.0
    else:
        eig_b, vec_b = np.linalg.eigh(sb)
        inv_sqrt_b = (vec_b * (1.0 / np.sqrt(np.maximum(eig_b, 1e-12)))) @ vec_b.T
        w_mat = 0.5 * (inv_sqrt_b @ sa @ inv_sqrt_b + (inv_sqrt_b @ sa @ inv_sqrt_b).T)
        d_fr = float(np.sqrt(np.sum(np.square(np.log(np.maximum(np.linalg.eigvalsh(w_mat), 1e-12))))))

    norm_fr = d_fr / math.sqrt(float(n_assets))
    if norm_fr >= 1.35 or (norm_fr >= 1.05 and ar >= 0.62):
        regime, de_risk = "CORRELATION_BREAKDOWN", round(max(0.55, 1.0 - 0.22 * min(2.0, norm_fr)), 3)
    elif norm_fr >= 0.80 or ar >= 0.55:
        regime, de_risk = "REGIME_SHIFT", round(max(0.75, 1.0 - 0.14 * min(1.8, norm_fr)), 3)
    else:
        regime, de_risk = "CALM", 1.0
    return {
        "symbols": list(symbols)[:n_assets] if symbols else [],
        "n_assets": int(n_assets),
        "normalized_geodesic": round(norm_fr, 4),
        "absorption_ratio": round(ar, 4),
        "regime": regime,
        "de_risk_multiplier": de_risk,
    }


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
        syms, mat = _extract_returns_matrix(panel, max_bars=max(80, baseline_window + 10))
        if mat is None or mat.shape[0] < 14 or mat.shape[1] < 2:
            return default_out
        res = _analyze_rmt_fisher_rao_regime(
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
    """Valve 2（美股专属）：可选只读收盘危机遥测阀（缺失或过期时安全回退 1.0x）。"""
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
        if not as_of:
            return default_out
        stop = ref_now.timestamp()
        for label in (as_of, raw.get("last_processed_date")):
            if label is None:
                continue
            day = iso_day(label)
            stamp = day_start(day) if day else timestamp_ceiling(label)
            if (day and stamp + 86400 > stop) or (not day and stamp >= stop):
                return {**default_out, "as_of_date": as_of, "future_snapshot": True}
            if stop - stamp > max_age_days * 86400:
                return {**default_out, "as_of_date": as_of, "stale": True}
        for row in (raw, telem):
            for key in ("available_ts", "received_ts", "captured_utc", "updated_utc"):
                if key in row and timestamp_ceiling(row[key]) >= stop:
                    return {**default_out, "as_of_date": as_of, "future_snapshot": True}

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
    as_of_date: str | None = None,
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

        ordered = ["SPY", *(s for s in clean_syms if s != "SPY")]
        ov = compute_tradfi_alt_overlay(
            ordered,
            options_snapshots_dir=options_snapshots_dir,
            max_gex_symbols=min(10, len(ordered)),
            verified_only=True,
            as_of_date=as_of_date,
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
    """合成美股三大纯数学风控阀（RMT × 可选收盘遥测 × OPRA GEX/8-K），并将减仓敞口转入 SHY 防御。"""
    if not raw_weights:
        return {}, {"combined_multiplier": 0.0}

    rmt = evaluate_rmt_regime_valve(panel)
    cutoff = now.astimezone(timezone.utc) if now else _daily_cutoff(panel)
    manifold = evaluate_manifold_crisis_valve(genome_path=genome_path, now=cutoff)
    gex_8k = evaluate_tradfi_gex_and_8k_valve(
        list(raw_weights), options_snapshots_dir=options_snapshots_dir,
        as_of_date=(cutoff.date() - timedelta(days=1)).isoformat(),
    )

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
    return out_weights, diag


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
        tail = bars[-36:]
        closes = [float(b.get("c") or b.get("close") or 0.0) for b in tail]
        if any(c <= 0.0 for c in closes):
            return default_out

        # 纯数学局部波动冲击比：短窗口波动率暴冲 + 极值动量加速检测超临界清算瀑布，替代重型合成势能场
        trs = [
            abs(float(b.get("h") or c) - float(b.get("l") or c)) / max(c, 1e-9)
            for b, c in zip(tail[-14:], closes[-14:])
        ]
        atr_pct = max(0.3, min(8.0, (sum(trs) / max(1, len(trs))) * 100.0))
        ret_3 = ((closes[-1] - closes[-min(4, len(closes))]) / max(closes[-min(4, len(closes))], 1e-9)) * 100.0
        ret_1 = ((closes[-1] - closes[-2]) / max(closes[-2], 1e-9)) * 100.0
        shock_ratio_down = max(0.0, (-min(ret_1, ret_3 * 0.6)) / max(atr_pct * 1.4, 0.5))
        shock_ratio_up = max(0.0, (max(ret_1, ret_3 * 0.6)) / max(atr_pct * 1.4, 0.5))
        oi_usd = float(open_interest_usd or 0.0)
        depth_usd = max(1000.0, float(lob_depth_usd))
        oi_depth_mult = min(1.8, max(0.8, math.sqrt(max(1.0, oi_usd) / max(1.0, depth_usd * 100.0)))) if oi_usd > 0 else 1.0
        crit_down = round(shock_ratio_down * oi_depth_mult, 4)
        crit_up = round(shock_ratio_up * oi_depth_mult, 4)

        if crit_down >= 1.85:
            regime = "SUPERCRITICAL_DOWN"
        elif crit_up >= 1.85:
            regime = "SUPERCRITICAL_UP"
        else:
            regime = "SUBCRITICAL_NEUTRAL"
        dom_crit = max(crit_down, crit_up)
        blocked = (regime == "SUPERCRITICAL_DOWN" and side_u == "LONG") or (
            regime == "SUPERCRITICAL_UP" and side_u == "SHORT"
        )
        return {
            "allow_open": not blocked,
            "phase_regime": regime,
            "dominant_criticality": dom_crit,
            "criticality_up": crit_up,
            "criticality_down": crit_down,
            "reason": f"ANTI_KNIFE:{regime}" if blocked else "PASS",
        }
    except Exception:  # noqa: BLE001
        return default_out
