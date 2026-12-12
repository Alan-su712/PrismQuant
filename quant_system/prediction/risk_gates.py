"""预测市场通用三道风险门：规则/预言机风险审计、无风险利率门槛校验、多腿全成或全弃原子模拟。

完全离线确定性计算，零网络请求与零 LLM 依赖。
"""

from __future__ import annotations

import re
from typing import Any

from quant_system.prediction.polymarket_client import simulate_clob_fill

_DISPUTED_STATUSES: frozenset[str] = frozenset({"disputed", "challenged", "flagged"})

_HIGH_RISK_PHRASES: tuple[str, ...] = (
    "sole discretion",
    "at discretion",
    "at the discretion",
    "editorial discretion",
    "subjective",
    "if deemed",
    "consensus of media",
    "rumor",
    "rumour",
    "social media post",
    "tweet",
    "x post",
    "unconfirmed",
    "in our judgment",
    "may resolve",
)

_OBJECTIVE_ORACLE_KEYWORDS: tuple[str, ...] = (
    "chainlink",
    "binance",
    "coinbase",
    "deribit",
    "kraken",
    "okx",
    "bybit",
    "cme",
    "nasdaq",
    "nyse",
    "federalreserve.gov",
    "bls.gov",
    "bea.gov",
    "treasury.gov",
    "sec.gov",
    "weather.gov",
    "noaa.gov",
    "associated press",
    "ap race call",
    "official settlement",
    "official closing",
    "spot price",
    "1m close",
    "1 minute candle",
)


def audit_rule_and_oracle_risk(market: dict[str, Any]) -> dict[str, Any]:
    """审计合约条款歧义风险、预言机客观性与争议状态。"""
    if not isinstance(market, dict):
        return {
            "tier": "HIGH",
            "passed": False,
            "dispute_haircut_prob": 0.05,
            "objective_oracle": False,
            "reasons": ["INVALID_MARKET_DICT"],
        }

    disputed_flag = bool(market.get("disputed"))
    uma_status = str(market.get("umaResolutionStatus") or market.get("uma_resolution_status") or "").strip().lower()
    if disputed_flag or uma_status in _DISPUTED_STATUSES:
        return {
            "tier": "BLOCKED",
            "passed": False,
            "dispute_haircut_prob": 0.20,
            "objective_oracle": False,
            "reasons": ["UMA_DISPUTED"],
        }

    question = str(market.get("question") or "").strip()
    rules_txt = str(market.get("rules") or market.get("description") or "").strip()
    res_src = str(market.get("resolution_source") or market.get("resolutionSource") or "").strip()
    hay_all = f"{question} {rules_txt} {res_src}".lower()
    hay_src = f"{res_src} {question}".lower()

    high_hits = [kw for kw in _HIGH_RISK_PHRASES if re.search(rf"\b{re.escape(kw)}\b", hay_all)]
    obj_hits = [kw for kw in _OBJECTIVE_ORACLE_KEYWORDS if kw in hay_src or kw in rules_txt.lower()]
    objective_oracle = bool(obj_hits)

    if high_hits and not objective_oracle:
        return {
            "tier": "HIGH",
            "passed": False,
            "dispute_haircut_prob": 0.05,
            "objective_oracle": False,
            "reasons": [f"AMBIGUOUS_CLAUSE:{high_hits[0]}"],
            "matched_high_risk": high_hits[:3],
            "matched_objective": [],
        }

    if objective_oracle and not high_hits:
        return {
            "tier": "LOW",
            "passed": True,
            "dispute_haircut_prob": 0.004,
            "objective_oracle": True,
            "reasons": [],
            "matched_high_risk": [],
            "matched_objective": obj_hits[:3],
        }

    reasons = ["NON_MACHINE_ORACLE"] if not objective_oracle else [f"MIXED_CLAUSE:{high_hits[0]}"]
    return {
        "tier": "MEDIUM",
        "passed": True,
        "dispute_haircut_prob": 0.015,
        "objective_oracle": objective_oracle,
        "reasons": reasons,
        "matched_high_risk": high_hits[:3],
        "matched_objective": obj_hits[:3],
    }


def audit_basket_rule_and_oracle_risk(
    legs_markets: list[dict[str, Any]],
    *,
    event_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """逐腿聚合审计多腿篮子条款风险与预言机跨腿一致性，杜绝单条客观腿掩护另一条主观条款。"""
    tier_rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "BLOCKED": 3}
    audits: list[dict[str, Any]] = []
    if isinstance(event_meta, dict):
        audits.append(audit_rule_and_oracle_risk(event_meta))
    for mk in legs_markets:
        if isinstance(mk, dict):
            audits.append(audit_rule_and_oracle_risk(mk))

    if not audits:
        return {
            "tier": "HIGH",
            "passed": False,
            "dispute_haircut_prob": 0.05,
            "objective_oracle": False,
            "source_mismatch": False,
            "reasons": ["EMPTY_BASKET_MARKETS"],
        }

    worst_tier = max((str(a.get("tier") or "MEDIUM") for a in audits), key=lambda t: tier_rank.get(t, 1))
    all_passed = all(bool(a.get("passed", False)) for a in audits)
    max_haircut = max(float(a.get("dispute_haircut_prob") or 0.0) for a in audits)
    all_reasons = list(dict.fromkeys(r for a in audits for r in (a.get("reasons") or [])))

    sources = {
        str(m.get("resolution_source") or m.get("resolutionSource") or "").strip().lower()
        for m in legs_markets
        if isinstance(m, dict) and str(m.get("resolution_source") or m.get("resolutionSource") or "").strip()
    }
    src_mismatch = len(sources) > 1
    if src_mismatch:
        worst_tier = "BLOCKED"
        all_passed = False
        max_haircut = max(max_haircut, 0.20)
        if "RESOLUTION_SOURCE_MISMATCH" not in all_reasons:
            all_reasons.insert(0, "RESOLUTION_SOURCE_MISMATCH")

    return {
        "tier": worst_tier,
        "passed": bool(all_passed),
        "dispute_haircut_prob": round(max_haircut, 4),
        "objective_oracle": all(bool(a.get("objective_oracle")) for a in audits) and not src_mismatch,
        "source_mismatch": src_mismatch,
        "reasons": all_reasons[:6],
    }


def evaluate_risk_free_hurdle(
    *,
    net_profit_usd: float,
    capital_locked_usd: float,
    holding_days: float,
    risk_free_apy_pct: float = 4.5,
    safety_margin_pct: float = 2.0,
) -> dict[str, Any]:
    """校验扣费扣争议后净年化是否严格跑赢无风险底息 + 安全垫。"""
    cap = float(capital_locked_usd)
    profit = float(net_profit_usd)
    rf = max(0.0, float(risk_free_apy_pct))
    margin = max(0.0, float(safety_margin_pct))
    hurdle = round(rf + margin, 2)

    if cap <= 0.0 or profit <= 0.0:
        return {
            "passed": False,
            "net_roi_pct": 0.0,
            "net_apy_pct": 0.0,
            "hurdle_apy_pct": hurdle,
            "excess_apy_pct": round(-rf, 2),
            "effective_days": round(max(1.0, float(holding_days)), 2),
            "reason": "NON_POSITIVE_PROFIT" if cap > 0.0 else "INVALID_CAPITAL",
        }

    eff_days = max(1.0, float(holding_days))
    net_roi_pct = (profit / cap) * 100.0
    net_apy_pct = net_roi_pct * (365.0 / eff_days)
    excess_apy_pct = net_apy_pct - rf
    passed = bool(profit > 0.0 and net_roi_pct >= 0.30 and net_apy_pct >= hurdle)
    reason = ""
    if not passed:
        reason = "NET_ROI_BELOW_30BPS" if net_roi_pct < 0.30 else "APY_BELOW_RF_HURDLE"
    return {
        "passed": passed,
        "net_roi_pct": round(net_roi_pct, 3),
        "net_apy_pct": round(net_apy_pct, 2),
        "hurdle_apy_pct": hurdle,
        "excess_apy_pct": round(excess_apy_pct, 2),
        "effective_days": round(eff_days, 2),
        "reason": reason,
    }


def simulate_atomic_basket_fill(
    legs: list[dict[str, Any]],
    *,
    bundle_units: float,
    max_leg_slippage_bps: float = 80.0,
    require_clob_l2: bool = True,
) -> dict[str, Any]:
    """模拟多腿篮子 All-or-None 原子成交：任一腿缺 CLOB_L2、深度不足或滑点超限即整篮放弃。"""
    units = float(bundle_units)
    if not legs or units <= 0.0:
        return {
            "passed": False,
            "failed_reason": "EMPTY_LEGS_OR_UNITS",
            "atomic_total_cost_usd": 0.0,
            "max_observed_slippage_bps": 0.0,
            "leg_fills": [],
        }

    total_cost = 0.0
    max_slip = 0.0
    leg_fills: list[dict[str, Any]] = []

    for idx, leg in enumerate(legs):
        if not isinstance(leg, dict):
            return {
                "passed": False,
                "failed_reason": f"INVALID_LEG_{idx}",
                "atomic_total_cost_usd": 0.0,
                "max_observed_slippage_bps": round(max_slip, 2),
                "leg_fills": leg_fills,
            }
        bk_src = str(leg.get("book_source") or "").strip()
        if require_clob_l2 and bk_src != "CLOB_L2":
            return {
                "passed": False,
                "failed_reason": "MISSING_CLOB_L2",
                "failed_leg_index": idx,
                "atomic_total_cost_usd": 0.0,
                "max_observed_slippage_bps": round(max_slip, 2),
                "leg_fills": leg_fills,
            }

        ask_px = max(0.005, float(leg.get("ask_price") or 0.5))
        asks_levels = leg.get("asks")
        if isinstance(asks_levels, list) and asks_levels:
            est_stake = units * ask_px
            fill = simulate_clob_fill({"asks": asks_levels}, side="BUY", stake_usd=est_stake)
            if not bool(fill.get("ok")) or not bool(fill.get("depth_ok")):
                return {
                    "passed": False,
                    "failed_reason": "INSUFFICIENT_LEVEL_DEPTH",
                    "failed_leg_index": idx,
                    "atomic_total_cost_usd": 0.0,
                    "max_observed_slippage_bps": round(max_slip, 2),
                    "leg_fills": leg_fills,
                }
            eff_px = float(fill.get("vwap_price") or ask_px)
            slip_bps = float(fill.get("slippage_bps") or 0.0)
            leg_cost = units * eff_px
        else:
            depth_usd = float(leg.get("depth_usd") or 0.0)
            req_depth = units * ask_px * 1.10
            if depth_usd < req_depth:
                return {
                    "passed": False,
                    "failed_reason": "INSUFFICIENT_LEG_DEPTH",
                    "failed_leg_index": idx,
                    "atomic_total_cost_usd": 0.0,
                    "max_observed_slippage_bps": round(max_slip, 2),
                    "leg_fills": leg_fills,
                }
            slip_bps = float(leg.get("slippage_bps") or 0.0)
            eff_px = ask_px * (1.0 + max(0.0, slip_bps) / 10_000.0)
            leg_cost = units * eff_px

        if slip_bps > float(max_leg_slippage_bps):
            return {
                "passed": False,
                "failed_reason": "LEG_SLIPPAGE_EXCEEDED",
                "failed_leg_index": idx,
                "atomic_total_cost_usd": 0.0,
                "max_observed_slippage_bps": round(slip_bps, 2),
                "leg_fills": leg_fills,
            }

        max_slip = max(max_slip, slip_bps)
        total_cost += leg_cost
        leg_fills.append({
            "leg_index": idx,
            "market_id": str(leg.get("market_id") or ""),
            "side": str(leg.get("side") or ""),
            "eff_price": round(eff_px, 4),
            "leg_cost_usd": round(leg_cost, 4),
            "slippage_bps": round(slip_bps, 2),
        })

    return {
        "passed": True,
        "failed_reason": "",
        "atomic_total_cost_usd": round(total_cost, 4),
        "max_observed_slippage_bps": round(max_slip, 2),
        "leg_fills": leg_fills,
    }


__all__ = [
    "audit_rule_and_oracle_risk",
    "evaluate_risk_free_hurdle",
    "simulate_atomic_basket_fill",
]
