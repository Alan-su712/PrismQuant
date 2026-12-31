"""预测市场 Route A 新支柱 C：尾盘客观源「债息」搬砖引擎。

严格纪律：
1. 只做价格 >= 0.95 且规则/预言机为 LOW（客观机读源）的将到期事件，绝不碰主观争议盘；
2. 期望净收益扣减争议黑天鹅折价（dispute_haircut_prob）及 CLOB Taker 摩擦；
3. 扣争议净年化（Net APY）必须严格跑赢无风险利率 + 安全垫；
4. 单事件本金严格 <= 2% 资金池，并接受跨支柱相关性封顶约束。
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_TAIL_CARRY_SCAN_PATH
from quant_system.prediction.fee_model import fee_assumption
from quant_system.prediction.polymarket_client import (
    PolymarketClient,
    decode_transport_result,
    simulate_clob_fill,
    to_float,
)
from quant_system.prediction.risk_gates import (
    audit_rule_and_oracle_risk,
    evaluate_risk_free_hurdle,
)
from quant_system.prediction.superforecaster import compute_polymarket_taker_fee_rate


def _parse_iso_utc(raw: str | None) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _parse_json_list(val: Any) -> list[Any]:
    if isinstance(val, list):
        return val
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed if isinstance(parsed, list) else []
        except Exception:  # noqa: BLE001
            return []
    return []


def scan_tail_carry_opportunities(
    *,
    bankroll_usd: float = 1000.0,
    min_prob: float = 0.95,
    max_prob: float = 0.992,
    min_days: float = 1.0,
    max_days: float = 45.0,
    risk_free_apy_pct: float = 4.5,
    safety_margin_pct: float = 2.5,
    max_markets: int = 60,
    fetch_clob_depth: bool = True,
    require_clob_l2: bool = True,
    client: PolymarketClient | None = None,
    raw_markets_override: list[dict[str, Any]] | None = None,
    clob_books_override: dict[str, dict[str, Any]] | None = None,
    save_path: Path | None = PREDICTION_TAIL_CARRY_SCAN_PATH,
    persist: bool = True,
    observe_only: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """扫描 Polymarket 尾盘客观结算源的高确定性债息搬砖机会。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pclient = client or PolymarketClient(timeout=10.0)
    errors: list[str] = []

    raw_markets: list[dict[str, Any]] = []
    if raw_markets_override is not None:
        raw_markets = list(raw_markets_override)
    else:
        qs = urllib.parse.urlencode({
            "active": "true",
            "closed": "false",
            "order": "liquidityNum",
            "ascending": "false",
            "limit": max(20, min(120, int(max_markets))),
        })
        try:
            raw_res = pclient._transport("GET", f"{pclient.gamma_url}/markets?{qs}", {}, None, min(pclient.timeout, 10.0))
            dec = decode_transport_result(raw_res, "Polymarket Tail Carry")
            if isinstance(dec, list):
                raw_markets = dec
        except Exception as err:  # noqa: BLE001
            errors.append(f"Gamma Tail 拉取异常: {type(err).__name__}: {err}")

    pre_cands: list[dict[str, Any]] = []
    rejected_rule_risk = 0
    rejected_rf_hurdle = 0

    for mk in raw_markets:
        if not isinstance(mk, dict) or mk.get("closed") or mk.get("archived"):
            continue
        mid = str(mk.get("id") or mk.get("conditionId") or "").strip()
        end_dt = _parse_iso_utc(mk.get("endDate") or mk.get("end_date"))
        if not mid or end_dt is None:
            continue
        rem_days = (end_dt - ref_now).total_seconds() / 86400.0
        if not (float(min_days) <= rem_days <= float(max_days)):
            continue

        prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
        toks = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
        if len(prices) < 2 or not (0.005 <= prices[0] <= 0.995):
            continue
        p_yes = prices[0]
        best_bid_y = to_float(mk.get("bestBid"), max(0.005, p_yes - 0.005))
        best_ask_y = to_float(mk.get("bestAsk"), min(0.995, p_yes + 0.005))
        best_ask_n = round(max(0.005, min(0.995, 1.0 - best_bid_y)), 4)

        cand_side = ""
        cand_ask = 0.0
        cand_tok = ""
        if float(min_prob) <= best_ask_y <= float(max_prob):
            cand_side = "YES"
            cand_ask = best_ask_y
            cand_tok = toks[0] if len(toks) >= 1 else ""
        elif float(min_prob) <= best_ask_n <= float(max_prob):
            cand_side = "NO"
            cand_ask = best_ask_n
            cand_tok = toks[1] if len(toks) >= 2 else ""
        if not cand_side:
            continue

        audit = audit_rule_and_oracle_risk(mk)
        # 尾盘债息最怕规则反杀：只允许客观机读结算源 (LOW) 放行
        if not audit.get("passed") or str(audit.get("tier") or "") != "LOW":
            rejected_rule_risk += 1
            continue

        liq = to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0)
        if liq < 1500.0:
            continue

        pre_cands.append({
            "market": mk,
            "market_id": mid,
            "question": str(mk.get("question") or "").strip(),
            "side": cand_side,
            "fallback_ask": round(cand_ask, 4),
            "token_id": cand_tok,
            "clob_token_yes": toks[0] if len(toks) >= 1 else "",
            "clob_token_no": toks[1] if len(toks) >= 2 else "",
            "end_date": end_dt.isoformat(timespec="seconds"),
            "expiry_days": round(rem_days, 2),
            "liquidity_usd": round(liq, 2),
            "rule_audit": audit,
            "resolution_source": str(mk.get("resolution_source") or mk.get("resolutionSource") or "").strip(),
            "market_prob_yes": round(p_yes, 4),
        })

    clob_books: dict[str, dict[str, Any]] = dict(clob_books_override or {})
    if fetch_clob_depth and clob_books_override is None and pre_cands:
        tok_list = [c["token_id"] for c in pre_cands[:30] if c["token_id"]]
        if tok_list:
            try:
                clob_books = pclient.fetch_clob_books_batch(tok_list, max_workers=6, per_req_timeout=2.5)
            except Exception as err:  # noqa: BLE001
                errors.append(f"CLOB 尾盘深度拉取失败: {type(err).__name__}: {err}")

    probe_stake = min(max(10.0, float(bankroll_usd) * 0.02), 50.0)
    rows: list[dict[str, Any]] = []
    for item in pre_cands:
        tok = item["token_id"]
        bk = clob_books.get(tok) if tok else None
        bk_src = "GAMMA_FALLBACK"
        eff_ask = float(item["fallback_ask"])
        slip_bps = 0.0
        depth_ok = True

        if isinstance(bk, dict) and ((bk.get("asks") or []) or (bk.get("bids") or [])):
            bk_src = "CLOB_L2"
            fill = simulate_clob_fill(bk, side="BUY", stake_usd=probe_stake)
            if not fill.get("ok") or not fill.get("depth_ok"):
                depth_ok = False
            else:
                eff_ask = float(fill["vwap_price"])
                slip_bps = float(fill["slippage_bps"])
                if not (float(min_prob) <= eff_ask <= float(max_prob)) or slip_bps > 60.0:
                    depth_ok = False
        elif require_clob_l2:
            depth_ok = False

        fees_enabled = item["market"].get("feesEnabled") is not False
        fee_prob = compute_polymarket_taker_fee_rate(eff_ask) if fees_enabled else 0.0
        haircut = float(item["rule_audit"]["dispute_haircut_prob"])
        exp_payout = 1.0 - haircut
        net_profit_unit = exp_payout - eff_ask - fee_prob
        hurdle = evaluate_risk_free_hurdle(
            net_profit_usd=net_profit_unit,
            capital_locked_usd=eff_ask,
            holding_days=float(item["expiry_days"]),
            risk_free_apy_pct=risk_free_apy_pct,
            safety_margin_pct=safety_margin_pct,
        )
        if not hurdle["passed"]:
            rejected_rf_hurdle += 1
            continue

        stake_usd = round(max(0.0, float(bankroll_usd)) * 0.02, 2)
        rows.append({
            "market_id": item["market_id"],
            "question": item["question"],
            "side": item["side"],
            "strategy_pillar": "TAIL_CARRY",
            "entry_price_prob": round(eff_ask, 4),
            "calibrated_prob_yes": round(1.0 - haircut if item["side"] == "YES" else haircut, 4),
            "market_prob_yes": item["market_prob_yes"],
            "dispute_haircut_prob": round(haircut, 4),
            **fee_assumption(fees_enabled),
            "fee_per_share_usd": fee_prob,
            "taker_fee_pct": round(fee_prob / eff_ask * 100, 4) if eff_ask > 0 else None,
            "net_roi_pct": hurdle["net_roi_pct"],
            "net_apy_pct": hurdle["net_apy_pct"],
            "excess_apy_pct": hurdle["excess_apy_pct"],
            "rule_risk_tier": item["rule_audit"]["tier"],
            "objective_oracle": bool(item["rule_audit"]["objective_oracle"]),
            "resolution_source": item["resolution_source"] or "OBJECTIVE_ORACLE",
            "end_date": item["end_date"],
            "expiry_days": item["expiry_days"],
            "liquidity_usd": item["liquidity_usd"],
            "suggested_stake_usd": stake_usd,
            "book_source": bk_src,
            "depth_ok": depth_ok,
            "observe_only": bool(observe_only),
            "entry_slippage_bps": round(slip_bps, 1),
            "clob_token_yes": item["clob_token_yes"],
            "clob_token_no": item["clob_token_no"],
        })

    rows.sort(key=lambda r: (0 if r["depth_ok"] else 1, -float(r["excess_apy_pct"]), float(r["expiry_days"])))
    out = {
        "ok": True,
        "generated_utc": ref_now.isoformat(timespec="seconds"),
        "scanned_count": len(raw_markets),
        "qualified_count": len(rows),
        "executable_count": sum(1 for r in rows if r["depth_ok"]),
        "rejected_rule_risk": rejected_rule_risk,
        "rejected_rf_hurdle": rejected_rf_hurdle,
        "risk_free_apy_pct": round(float(risk_free_apy_pct), 2),
        "observe_only": bool(observe_only),
        "rows": rows[:24],
        "errors": errors,
    }
    if persist and save_path is not None:
        atomic_write_json(Path(save_path), out)
    return out


def execute_tail_carry_paper_entries(
    scan_res: dict[str, Any],
    ledger: Any,
    *,
    max_tail_open: int = 3,
    max_single_stake_usd: float = 20.0,
    require_clob_l2: bool = True,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """把过三道风控门的尾盘债息候选按单事件 <= 2% 资金上限与相关性封顶记入模拟账本。"""
    from quant_system.prediction.prediction_ledger import (
        check_correlated_exposure_cap,
        infer_record_pillar,
        infer_underlying_symbol,
    )

    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    state = ledger.state or {}
    positions = list(state.get("positions") or [])
    settled = list(state.get("settled") or [])
    blocked_ids = {str(p.get("market_id") or "") for p in positions} | {str(s.get("market_id") or "") for s in settled}
    tail_open = [p for p in positions if infer_record_pillar(p) == "TAIL_CARRY"]
    if len(tail_open) >= int(max_tail_open):
        return []

    init_cap = max(50.0, float(state.get("initial_capital_usd") or 1000.0))
    cap_2pct = round(init_cap * 0.02, 2)
    tracked_positions = list(positions)
    placed: list[dict[str, Any]] = []

    for r in scan_res.get("rows") or []:
        if len(tail_open) + len(placed) >= int(max_tail_open):
            break
        mid = str(r.get("market_id") or "").strip()
        if not mid or mid in blocked_ids:
            continue
        if require_clob_l2 and str(r.get("book_source") or "") != "CLOB_L2":
            continue
        if not bool(r.get("depth_ok", False)):
            continue
        if str(r.get("rule_risk_tier") or "") != "LOW":
            continue

        side_s = str(r.get("side") or "YES").upper()
        entry_p = float(r.get("entry_price_prob") or 0.96)
        raw_stake = round(min(float(max_single_stake_usd), cap_2pct, float(r.get("suggested_stake_usd") or cap_2pct)), 2)
        if raw_stake < 2.0:
            continue

        sym = infer_underlying_symbol(str(r.get("question") or ""), "")
        if sym:
            corr = check_correlated_exposure_cap(
                tracked_positions,
                underlying_symbol=sym,
                end_date=r.get("end_date"),
                side=side_s,
                stake_usd=raw_stake,
                initial_capital=init_cap,
                max_symbol_pct=0.06,
                min_stake_usd=2.0,
            )
            if not corr.get("ok"):
                continue
            stake = float(corr["adjusted_stake_usd"])
        else:
            stake = raw_stake

        hc = float(r.get("dispute_haircut_prob") or 0.004)
        cal_side = round(max(0.90, min(0.996, 1.0 - hc)), 4)
        mkt_y = float(r.get("market_prob_yes") or 0.5)
        mkt_side = mkt_y if side_s == "YES" else (1.0 - mkt_y)
        res = ledger.place_paper_bet(
            market_id=mid,
            question=f"[尾盘债息] {r.get('question', mid)}",
            side=side_s,
            entry_prob=entry_p,
            calibrated_prob_side=cal_side,
            stake_usd=stake,
            extra_meta={
                "is_crypto_short": False,
                "strategy_pillar": "TAIL_CARRY",
                "entry_mode": "TAIL_CARRY",
                "rule_risk_tier": "LOW",
                "dispute_haircut_prob": hc,
                "net_apy_pct": r.get("net_apy_pct"),
                "excess_apy_pct": r.get("excess_apy_pct"),
                "expiry_days": r.get("expiry_days"),
                "end_date": r.get("end_date"),
                "underlying_symbol": sym,
                "mid_market_prob_side": round(max(0.01, min(0.99, mkt_side)), 4),
                "book_source": r.get("book_source"),
                "entry_slippage_bps": r.get("entry_slippage_bps"),
                "clob_token_yes": r.get("clob_token_yes"),
                "clob_token_no": r.get("clob_token_no"),
                "clob_token_id": r.get("clob_token_yes" if side_s == "YES" else "clob_token_no"),
                "resolution_source": r.get("resolution_source") or "OBJECTIVE_ORACLE",
            },
            now=ref_now,
        )
        if res.get("ok"):
            blocked_ids.add(mid)
            tracked_positions.append(dict(res["position"]))
            placed.append({
                "market_id": mid,
                "side": side_s,
                "entry_prob": entry_p,
                "stake_usd": float(res["position"]["stake_usd"]),
                "net_apy_pct": r.get("net_apy_pct"),
                "excess_apy_pct": r.get("excess_apy_pct"),
            })
    return placed


def load_tail_carry_scan(path: Path | None = None) -> dict[str, Any] | None:
    target = Path(path or PREDICTION_TAIL_CARRY_SCAN_PATH)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("ok"):
            return raw
    except Exception:  # noqa: BLE001
        pass
    return None


__all__ = [
    "execute_tail_carry_paper_entries",
    "load_tail_carry_scan",
    "scan_tail_carry_opportunities",
]
