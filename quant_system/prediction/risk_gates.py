"""预测市场通用三道风险门：规则/预言机风险审计、无风险利率门槛校验、多腿全成或全弃原子模拟。

完全离线确定性计算，零网络请求与零 LLM 依赖。
"""

from __future__ import annotations

import math
import re
from typing import Any

_DISPUTED_STATUSES: frozenset[str] = frozenset({"disputed", "challenged", "flagged"})

_HIGH_RISK_PHRASES: tuple[str, ...] = (
    "sole discretion",
    "sole and absolute discretion",
    "at its discretion",
    "at our discretion",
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


def _parse_finite_float(raw: Any) -> float | None:
    """严格解析有限浮点数（Fail-Closed：拒绝 bool / None / NaN / Inf / 非法字符串）。"""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return val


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

    # 霸王/主观裁量条款零洗白：只要命中高危主观/裁量短语，即便同段文本包含 binance/chainlink 等客观词也一律 HIGH/False
    if high_hits:
        return {
            "tier": "HIGH",
            "passed": False,
            "dispute_haircut_prob": 0.05,
            "objective_oracle": objective_oracle,
            "reasons": [f"AMBIGUOUS_CLAUSE:{high_hits[0]}"],
            "matched_high_risk": high_hits[:3],
            "matched_objective": obj_hits[:3],
        }

    if objective_oracle:
        return {
            "tier": "LOW",
            "passed": True,
            "dispute_haircut_prob": 0.004,
            "objective_oracle": True,
            "reasons": [],
            "matched_high_risk": [],
            "matched_objective": obj_hits[:3],
        }

    return {
        "tier": "MEDIUM",
        "passed": True,
        "dispute_haircut_prob": 0.015,
        "objective_oracle": False,
        "reasons": ["NON_MACHINE_ORACLE"],
        "matched_high_risk": [],
        "matched_objective": [],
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
    """校验扣费扣争议后净年化是否严格跑赢无风险底息 + 安全垫（全入参 Fail-Closed 有限校验）。"""
    cap = _parse_finite_float(capital_locked_usd)
    profit = _parse_finite_float(net_profit_usd)
    h_days = _parse_finite_float(holding_days)
    rf_raw = _parse_finite_float(risk_free_apy_pct)
    margin_raw = _parse_finite_float(safety_margin_pct)

    if cap is None or profit is None or h_days is None or rf_raw is None or margin_raw is None:
        return {
            "passed": False,
            "net_roi_pct": 0.0,
            "net_apy_pct": 0.0,
            "hurdle_apy_pct": 0.0,
            "excess_apy_pct": 0.0,
            "effective_days": 0.0,
            "reason": "NON_FINITE_INPUT",
        }

    if rf_raw < 0.0 or margin_raw < 0.0:
        return {
            "passed": False,
            "net_roi_pct": 0.0,
            "net_apy_pct": 0.0,
            "hurdle_apy_pct": 0.0,
            "excess_apy_pct": 0.0,
            "effective_days": round(max(0.0, h_days), 2),
            "reason": "INVALID_HURDLE_PARAMS",
        }

    rf = rf_raw
    margin = margin_raw
    hurdle = round(rf + margin, 2)

    if h_days <= 0.0:
        return {
            "passed": False,
            "net_roi_pct": 0.0,
            "net_apy_pct": 0.0,
            "hurdle_apy_pct": hurdle,
            "excess_apy_pct": round(-rf, 2),
            "effective_days": 0.0,
            "reason": "INVALID_HOLDING_DAYS",
        }

    eff_days = max(1.0, h_days)
    if cap <= 0.0 or profit <= 0.0:
        return {
            "passed": False,
            "net_roi_pct": 0.0,
            "net_apy_pct": 0.0,
            "hurdle_apy_pct": hurdle,
            "excess_apy_pct": round(-rf, 2),
            "effective_days": round(eff_days, 2),
            "reason": "NON_POSITIVE_PROFIT" if cap > 0.0 else "INVALID_CAPITAL",
        }

    net_roi_pct = (profit / cap) * 100.0
    net_apy_pct = net_roi_pct * (365.0 / eff_days)
    excess_apy_pct = net_apy_pct - rf
    if not (math.isfinite(net_roi_pct) and math.isfinite(net_apy_pct) and math.isfinite(excess_apy_pct)):
        return {
            "passed": False,
            "net_roi_pct": 0.0,
            "net_apy_pct": 0.0,
            "hurdle_apy_pct": hurdle,
            "excess_apy_pct": 0.0,
            "effective_days": round(eff_days, 2),
            "reason": "NON_FINITE_OUTPUT",
        }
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


def _parse_ask_levels_strict(raw_levels: list[Any]) -> tuple[bool, list[tuple[float, float]]]:
    """严格校验卖盘档位价格与数量有限性（任一档出现 NaN/Inf/非正值即 Fail-Closed）。"""
    parsed: list[tuple[float, float]] = []
    for lv in raw_levels:
        if isinstance(lv, dict):
            px = _parse_finite_float(lv.get("price"))
            sz = _parse_finite_float(lv.get("size"))
        elif isinstance(lv, (list, tuple)) and len(lv) >= 2:
            px = _parse_finite_float(lv[0])
            sz = _parse_finite_float(lv[1])
        else:
            return False, []
        if px is None or sz is None or not (0.005 <= px <= 0.995) or sz <= 0.0:
            return False, []
        parsed.append((px, sz))
    parsed.sort(key=lambda x: x[0])
    return True, parsed


def simulate_atomic_basket_fill(
    legs: list[dict[str, Any]],
    *,
    bundle_units: float,
    max_leg_slippage_bps: float = 80.0,
    require_clob_l2: bool = True,
) -> dict[str, Any]:
    """模拟多腿篮子 All-or-None 原子成交：全参数有限校验，按实际吃档后成本校验卖盘深度。"""
    units = _parse_finite_float(bundle_units)
    max_slip_limit = _parse_finite_float(max_leg_slippage_bps)
    if units is None or max_slip_limit is None or max_slip_limit < 0.0:
        return {
            "passed": False,
            "failed_reason": "NON_FINITE_INPUT",
            "atomic_total_cost_usd": 0.0,
            "max_observed_slippage_bps": 0.0,
            "leg_fills": [],
        }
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

        raw_ask = leg.get("ask_price")
        if raw_ask is None:
            ask_px: float | None = 0.5
        else:
            ask_px = _parse_finite_float(raw_ask)
        if ask_px is None or not (0.005 <= ask_px <= 0.995):
            return {
                "passed": False,
                "failed_reason": "NON_FINITE_LEG_PRICE",
                "failed_leg_index": idx,
                "atomic_total_cost_usd": 0.0,
                "max_observed_slippage_bps": round(max_slip, 2),
                "leg_fills": leg_fills,
            }

        asks_levels = leg.get("asks")
        if isinstance(asks_levels, list) and asks_levels:
            levels_ok, asks_sorted = _parse_ask_levels_strict(asks_levels)
            if not levels_ok or not asks_sorted:
                return {
                    "passed": False,
                    "failed_reason": "NON_FINITE_BOOK_LEVEL",
                    "failed_leg_index": idx,
                    "atomic_total_cost_usd": 0.0,
                    "max_observed_slippage_bps": round(max_slip, 2),
                    "leg_fills": leg_fills,
                }
            # 严格按目标份额 units 逐档吃卖盘，以实际吃档后总成本与可用卖盘深度校验（不再用卖一价低估）
            best_ask = asks_sorted[0][0]
            rem_units = units
            bought_units = 0.0
            actual_cost = 0.0
            total_avail_usd = sum(px * sz for px, sz in asks_sorted)
            for px, sz in asks_sorted:
                take_u = min(rem_units, sz)
                bought_units += take_u
                actual_cost += take_u * px
                rem_units -= take_u
                if rem_units <= 1e-9:
                    break

            if (
                not math.isfinite(actual_cost)
                or not math.isfinite(total_avail_usd)
                or bought_units < units * (1.0 - 1e-6)
                or total_avail_usd + 1e-9 < actual_cost
            ):
                return {
                    "passed": False,
                    "failed_reason": "INSUFFICIENT_LEVEL_DEPTH",
                    "failed_leg_index": idx,
                    "atomic_total_cost_usd": 0.0,
                    "max_observed_slippage_bps": round(max_slip, 2),
                    "leg_fills": leg_fills,
                }

            eff_px = actual_cost / bought_units
            slip_bps = max(0.0, (eff_px - best_ask) / max(0.01, best_ask) * 10_000.0)
            leg_cost = actual_cost
        else:
            raw_depth = leg.get("depth_usd")
            raw_slip = leg.get("slippage_bps")
            depth_usd = _parse_finite_float(0.0 if raw_depth is None else raw_depth)
            slip_bps_opt = _parse_finite_float(0.0 if raw_slip is None else raw_slip)
            if depth_usd is None or slip_bps_opt is None or depth_usd < 0.0 or slip_bps_opt < 0.0:
                return {
                    "passed": False,
                    "failed_reason": "NON_FINITE_LEG_INPUT",
                    "failed_leg_index": idx,
                    "atomic_total_cost_usd": 0.0,
                    "max_observed_slippage_bps": round(max_slip, 2),
                    "leg_fills": leg_fills,
                }
            slip_bps = slip_bps_opt
            eff_px = ask_px * (1.0 + slip_bps / 10_000.0)
            leg_cost = units * eff_px
            # 按实际吃档滑点后成本校验卖盘深度，而非按未滑点卖一价低估
            req_depth = leg_cost * 1.10
            if not math.isfinite(req_depth) or depth_usd < req_depth:
                return {
                    "passed": False,
                    "failed_reason": "INSUFFICIENT_LEG_DEPTH",
                    "failed_leg_index": idx,
                    "atomic_total_cost_usd": 0.0,
                    "max_observed_slippage_bps": round(max_slip, 2),
                    "leg_fills": leg_fills,
                }

        if not (math.isfinite(eff_px) and math.isfinite(slip_bps) and math.isfinite(leg_cost)):
            return {
                "passed": False,
                "failed_reason": "NON_FINITE_LEG_OUTPUT",
                "failed_leg_index": idx,
                "atomic_total_cost_usd": 0.0,
                "max_observed_slippage_bps": round(max_slip, 2),
                "leg_fills": leg_fills,
            }

        if slip_bps > max_slip_limit:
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

    if not (math.isfinite(total_cost) and math.isfinite(max_slip)):
        return {
            "passed": False,
            "failed_reason": "NON_FINITE_TOTAL_OUTPUT",
            "atomic_total_cost_usd": 0.0,
            "max_observed_slippage_bps": 0.0,
            "leg_fills": [],
        }

    return {
        "passed": True,
        "failed_reason": "",
        "atomic_total_cost_usd": round(total_cost, 4),
        "max_observed_slippage_bps": round(max_slip, 2),
        "leg_fills": leg_fills,
    }


__all__ = [
    "audit_basket_rule_and_oracle_risk",
    "audit_rule_and_oracle_risk",
    "evaluate_risk_free_hurdle",
    "simulate_atomic_basket_fill",
]
