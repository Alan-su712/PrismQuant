"""Adversarial Investment Committee (Bull vs Bear vs CRO Bayesian Debate Gate — V5 Lab).

Implements a structured 3-agent deliberation protocol for high-conviction swing
entries or concentrated holdings:
  1. Bull Researcher: Synthesizes momentum, relative strength, and positive catalysts.
  2. Bear Short-Seller: Audits IV term-structure inversion, left-tail crash density,
     concentration risk, and 8-K / drawdown hazards.
  3. Chief Risk Officer (CRO): Fuses Bull & Bear convictions in log-odds space with
     asymmetric downside risk aversion, quantifies Shannon Disagreement Entropy
     H in [0, 1], and issues position sizing scale in [0.0, 1.0].

Supports two execution modes:
  - ``mode="heuristic"`` ($0 instant quantitative multi-factor deliberation, default)
  - ``mode="llm"`` (live 2026 AI Gateway JSON structured debate with automatic
    $0 heuristic fallback if API key is unset or daily USD cap is reached).
"""

from __future__ import annotations

import math
from typing import Any, Callable


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, float(v)))


def fuse_adversarial_probabilities(
    bull_prob: float,
    bear_risk_prob: float,
    *,
    downside_aversion: float = 1.15,
) -> dict[str, Any]:
    """Bayesian log-odds fusion + Shannon disagreement entropy & CRO position scale."""
    p_bull = _clamp(bull_prob, 0.05, 0.95)
    p_bear = _clamp(bear_risk_prob, 0.05, 0.95)

    logit_bull = math.log(p_bull / (1.0 - p_bull))
    logit_bear = math.log(p_bear / (1.0 - p_bear))
    post_logit = 1.00 * logit_bull - float(downside_aversion) * logit_bear
    calibrated_prob = 1.0 / (1.0 + math.exp(-_clamp(post_logit, -8.0, 8.0)))

    # Tug-of-war balance q in (0, 1) and Shannon entropy H(q) in [0, 1]
    q = p_bull / max(1e-9, p_bull + p_bear)
    q = _clamp(q, 1e-6, 1.0 - 1e-6)
    shannon_h = -(q * math.log2(q) + (1.0 - q) * math.log2(1.0 - q))
    shannon_h = _clamp(shannon_h, 0.0, 1.0)

    # Effective conflict requires BOTH Shannon balance H(q) AND mutual co-activation min(p_bull, p_bear)
    co_activation = _clamp(2.0 * min(p_bull, p_bear) / 1.10, 0.15, 1.0)
    disagreement_entropy = _clamp(shannon_h * co_activation, 0.0, 1.0)

    if p_bear >= 0.78 or calibrated_prob < 0.38:
        verdict = "VETO"
        position_scale = 0.0
        direction = "SHORT" if p_bear >= 0.58 else "HOLD"
    elif disagreement_entropy >= 0.68 or calibrated_prob < 0.56:
        verdict = "SCALE_HALF"
        position_scale = round(_clamp(0.75 * (1.0 - 0.42 * disagreement_entropy), 0.35, 0.65), 2)
        if p_bull >= p_bear + 0.08:
            direction = "CAUTIOUS_LONG"
        elif p_bear >= p_bull + 0.08:
            direction = "CAUTIOUS_SHORT"
        else:
            direction = "HOLD"
    else:
        verdict = "APPROVE"
        position_scale = round(_clamp(0.72 + 0.45 * (calibrated_prob - 0.50) - 0.15 * disagreement_entropy, 0.65, 1.0), 2)
        direction = "LONG"

    return {
        "bull_prob": round(p_bull, 3),
        "bear_risk_prob": round(p_bear, 3),
        "calibrated_prob": round(calibrated_prob, 3),
        "shannon_entropy": round(shannon_h, 3),
        "disagreement_entropy": round(disagreement_entropy, 3),
        "verdict": verdict,
        "direction": direction,
        "position_scale": position_scale,
    }


def _heuristic_debate(symbol: str, context: dict[str, Any], lang: str = "zh-CN") -> dict[str, Any]:
    sym = str(symbol or "NVDA").strip().upper()
    ret_20d = float(context.get("return_20d", 0.045) or 0.0)
    ret_60d = float(context.get("return_60d", 0.11) or 0.0)
    composite = float(context.get("composite_score", 0.18) or 0.0)
    iv_30d = float(context.get("iv_30d", 0.34) or 0.34)
    term_ratio = float(context.get("term_ratio_30_90", 0.98) or 0.98)
    left_tail_pct = float(context.get("left_tail_10pct_prob", 12.5) or 12.5)
    weight_pct = float(context.get("weight_pct", 0.0) or 0.0)
    gamma_regime = str(context.get("gamma_regime", "POSITIVE_PINNING") or "POSITIVE_PINNING")
    has_8k = bool(context.get("has_recent_8k", False))

    # Quantitative Bull conviction
    bull_raw = (
        0.52
        + 1.60 * _clamp(ret_20d, -0.20, 0.25)
        + 0.75 * _clamp(ret_60d, -0.30, 0.40)
        + 0.55 * _clamp(composite, -0.40, 0.50)
        + (0.05 if gamma_regime == "POSITIVE_PINNING" else -0.03)
    )
    bull_prob = _clamp(bull_raw, 0.12, 0.90)

    # Quantitative Bear risk audit
    bear_raw = (
        0.34
        + 0.42 * max(0.0, iv_30d - 0.35)
        + 0.55 * max(0.0, term_ratio - 1.00)
        + 0.009 * max(0.0, left_tail_pct - 10.0)
        + 0.005 * max(0.0, weight_pct - 25.0)
        + (0.10 if gamma_regime == "NEGATIVE_ACCELERATION" else 0.0)
        + (0.09 if has_8k else 0.0)
        + (0.12 if ret_20d < -0.06 else 0.0)
    )
    bear_prob = _clamp(bear_raw, 0.12, 0.92)

    fused = fuse_adversarial_probabilities(bull_prob, bear_prob)
    is_en = str(lang or "").lower().startswith("en")

    if is_en:
        bull_points = [
            f"{sym} 20D/60D momentum sits at {ret_20d * 100:+.1f}% / {ret_60d * 100:+.1f}% with factor score {composite:+.2f}.",
            (
                "Dealer net GEX is positive (pinning regime), cushioning intraday pullbacks."
                if gamma_regime == "POSITIVE_PINNING"
                else "Volatility expansion offers convex breakout follow-through if resistance clears."
            ),
        ]
        bear_points = [
            f"30D implied vol is {iv_30d * 100:.1f}% (30D/90D term ratio {term_ratio:.2f}x); RND 30D >=10% crash density is {left_tail_pct:.1f}%.",
            (
                f"Portfolio concentration alert: {sym} already accounts for {weight_pct:.1f}% of equity."
                if weight_pct >= 25.0
                else (
                    "Negative dealer gamma accelerates downside air-pockets below Zero-Gamma flip."
                    if gamma_regime == "NEGATIVE_ACCELERATION"
                    else "Crowded momentum factor exposure remains vulnerable to macro rate or SEC 8-K shocks."
                )
            ),
        ]
        dir_code = fused["direction"]
        pct_scale = int(round(fused["position_scale"] * 100))
        if dir_code == "LONG":
            cro_ruling = (
                f"Direction: LONG (Buy). Bull conviction ({fused['bull_prob'] * 100:.1f}%) clearly outweighs Bear risk ({fused['bear_risk_prob'] * 100:.1f}%), "
                f"net win prob {fused['calibrated_prob'] * 100:.1f}%. Suggested size: {pct_scale}% ({fused['position_scale']:.2f}x) of standard position with stop-loss."
            )
        elif dir_code == "SHORT":
            cro_ruling = (
                f"Direction: BEARISH / DO NOT BUY LONG. Bear downside risk ({fused['bear_risk_prob'] * 100:.1f}%) dominates (net long win prob {fused['calibrated_prob'] * 100:.1f}%). "
                "Cash/equity accounts should stay flat or trim exposure; perpetual futures desks may monitor short setups."
            )
        elif dir_code == "CAUTIOUS_LONG":
            cro_ruling = (
                f"Direction: CAUTIOUS LONG (Small Probe). Bull ({fused['bull_prob'] * 100:.1f}%) slightly leads Bear ({fused['bear_risk_prob'] * 100:.1f}%), "
                f"but disagreement is elevated ({fused['disagreement_entropy']:.2f}). Cap size at {pct_scale}% ({fused['position_scale']:.2f}x) until trend confirms."
            )
        elif dir_code == "CAUTIOUS_SHORT":
            cro_ruling = (
                f"Direction: CAUTIOUS BEARISH (Defensive). Bear risk ({fused['bear_risk_prob'] * 100:.1f}%) slightly outweighs Bull ({fused['bull_prob'] * 100:.1f}%). "
                f"Avoid chasing longs; existing holders should trim toward {pct_scale}% ({fused['position_scale']:.2f}x) defensive exposure."
            )
        else:
            cro_ruling = (
                f"Direction: WAIT / NEUTRAL (High Conflict). Bull ({fused['bull_prob'] * 100:.1f}%) and Bear ({fused['bear_risk_prob'] * 100:.1f}%) are deadlocked "
                f"(disagreement {fused['disagreement_entropy']:.2f}, net long prob {fused['calibrated_prob'] * 100:.1f}%). Do not bet heavy either way; keep at most {pct_scale}% ({fused['position_scale']:.2f}x) defensive size."
            )
    else:
        bull_points = [
            f"{sym} 20日/60日动量分别为 {ret_20d * 100:+.1f}% / {ret_60d * 100:+.1f}%，多因子综合得分 {composite:+.2f}。",
            (
                "做市商处于正 Gamma 钉死区间，回调买盘承接力较强，顺势盈亏比占优。"
                if gamma_regime == "POSITIVE_PINNING"
                else "隐波扩张伴随趋势突破潜能，若站稳翻转线具备高弹性右侧空间。"
            ),
        ]
        bear_points = [
            f"30D 隐含波动率 {iv_30d * 100:.1f}%（近远月期限比 {term_ratio:.2f}x），期权反推 30天跌超 10% 左尾概率达 {left_tail_pct:.1f}%。",
            (
                f"单票集中度预警：当前 {sym} 持仓权重已达 {weight_pct:.1f}%，严禁继续加仓放大尾部敞口。"
                if weight_pct >= 25.0
                else (
                    "当前处于负 Gamma 助跌区间，一旦跌破翻转线将触发做市商顺势砸盘。"
                    if gamma_regime == "NEGATIVE_ACCELERATION"
                    else "高拥挤度动量暴露仍需提防突发财报指引或 SEC 8-K 事件跳空。"
                )
            ),
        ]
        dir_code = fused["direction"]
        pct_scale = int(round(fused["position_scale"] * 100))
        if dir_code == "LONG":
            cro_ruling = (
                f"建议方向：偏多做多。红方看多信心（{fused['bull_prob'] * 100:.1f}%）明显压过蓝方风险（{fused['bear_risk_prob'] * 100:.1f}%），"
                f"综合看多胜率 {fused['calibrated_prob'] * 100:.1f}%。可按标准仓位的 {pct_scale}%（{fused['position_scale']:.2f}×）顺势建多并设好止损。"
            )
        elif dir_code == "SHORT":
            cro_ruling = (
                f"建议方向：偏空 / 严禁做多。蓝方风险警戒度高达 {fused['bear_risk_prob'] * 100:.1f}%（综合看多胜率仅 {fused['calibrated_prob'] * 100:.1f}%），下行压力明显占优。"
                "美股纯现金账户请保持空仓或减仓避险；合约账户可结合形态关注反弹做空机会。"
            )
        elif dir_code == "CAUTIOUS_LONG":
            cro_ruling = (
                f"建议方向：谨慎偏多（轻仓试探）。红方（{fused['bull_prob'] * 100:.1f}%）略占上风但红蓝分歧偏高（{fused['disagreement_entropy']:.2f}）。"
                f"不建议满仓追高，最多以标准仓位的 {pct_scale}%（{fused['position_scale']:.2f}×）轻仓参与，等趋势明朗后再加仓。"
            )
        elif dir_code == "CAUTIOUS_SHORT":
            cro_ruling = (
                f"建议方向：谨慎偏空（防守减仓）。蓝方风险（{fused['bear_risk_prob'] * 100:.1f}%）略高于红方（{fused['bull_prob'] * 100:.1f}%），"
                f"短线回调风险偏大。暂不建议新开多单，已有持仓建议降至标准仓位的 {pct_scale}%（{fused['position_scale']:.2f}×）防守。"
            )
        else:
            cro_ruling = (
                f"建议方向：多空势均力敌 · 建议观望。红方看多（{fused['bull_prob'] * 100:.1f}%）与蓝方看空（{fused['bear_risk_prob'] * 100:.1f}%）旗鼓相当，"
                f"分歧度 {fused['disagreement_entropy']:.2f}、综合看多胜率 {fused['calibrated_prob'] * 100:.1f}% 未占优势。此时严禁重仓单边押注；若已持仓可压缩至 {pct_scale}%（{fused['position_scale']:.2f}×）轻仓防守。"
            )

    return {
        "symbol": sym,
        "engine_mode": "heuristic_zero_cost",
        "cost_usd": 0.0,
        **fused,
        "bull_thesis": bull_points,
        "bear_thesis": bear_points,
        "cro_ruling": cro_ruling,
    }


def run_adversarial_ic_debate(
    symbol: str,
    *,
    context: dict[str, Any] | None = None,
    mode: str = "heuristic",
    lang: str = "zh-CN",
    llm_complete_fn: Callable[[str, str], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Execute Bull vs Bear vs CRO debate in $0 heuristic or live LLM mode."""
    sym = str(symbol or "NVDA").strip().upper()[:16]
    ctx = dict(context or {})
    base = _heuristic_debate(sym, ctx, lang=lang)

    if str(mode or "heuristic").strip().lower() != "llm" or llm_complete_fn is None:
        return base

    is_en = str(lang or "").lower().startswith("en")
    lang_hint = "English" if is_en else "Simplified Chinese"
    system_prompt = (
        "You are PrismQuant's Adversarial Investment Committee (Bull Researcher, Bear Short-Seller, and CRO). "
        f"Respond strictly in valid compact JSON ({lang_hint} text strings) with keys: "
        '{"bull_prob": float 0.05..0.95, "bear_risk_prob": float 0.05..0.95, '
        '"bull_thesis": [str, str], "bear_thesis": [str, str], "cro_note": str}. '
        "Keep each thesis bullet concise (<= 55 Chinese chars or <= 30 English words) "
        "and cro_note concise (<= 70 Chinese chars or <= 40 English words) so the JSON fits cleanly."
    )
    user_prompt = (
        f"Target Symbol: {sym}\n"
        f"Quantitative Telemetry: {ctx}\n"
        "Conduct an uncompromising Bull vs Bear debate. Bear must aggressively audit tail, IV skew, and concentration risk."
    )

    try:
        resp = llm_complete_fn(system_prompt, user_prompt)
        p_bull = float(resp.get("bull_prob", base["bull_prob"]))
        p_bear = float(resp.get("bear_risk_prob", base["bear_risk_prob"]))
        fused = fuse_adversarial_probabilities(p_bull, p_bear)
        bull_list = [str(x).strip() for x in (resp.get("bull_thesis") or []) if str(x).strip()][:3] or base["bull_thesis"]
        bear_list = [str(x).strip() for x in (resp.get("bear_thesis") or []) if str(x).strip()][:3] or base["bear_thesis"]
        cro_note = str(resp.get("cro_note") or "").strip()
        if not cro_note:
            cro_note = base["cro_ruling"]
        return {
            "symbol": sym,
            "engine_mode": "llm_live_debate",
            "provider_model": str(resp.get("_provider_model", "") or ""),
            **fused,
            "bull_thesis": bull_list,
            "bear_thesis": bear_list,
            "cro_ruling": cro_note,
        }
    except Exception as exc:  # noqa: BLE001
        fallback = dict(base)
        fallback["engine_mode"] = "heuristic_fallback"
        fallback["fallback_reason"] = str(exc)[:180]
        return fallback
