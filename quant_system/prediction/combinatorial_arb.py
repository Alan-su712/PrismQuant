"""预测市场 Phase 3：零预测方向风险的组合结构性套利引擎（Complete-Set Dutch Book + 逻辑包含单调性倒挂）。

核心数学套利原理：
1. 完备集套利（Complete-Set / Dutch Book Arbitrage）：
   - 对互斥穷尽的多候选事件（N >= 3，优先 Polymarket 官方 negRisk 盘）：
     - 全包买 YES：若 sum_i VWAP_Ask(Yes_i) < 1.00 - fee，到期必有且仅有 1 项兑付 $1.00，锁定无风险利润；
     - 全包买 NO：若 sum_i VWAP_Ask(No_i) < (N - 1) - fee，到期必有 N-1 项 NO 兑付 $1.00，锁定无风险利润。
2. 跨行权价 / 跨期限单调性倒挂套利（Dominated Monotonicity Violation）：
   - 若事件 A 逻辑上严格蕴含事件 B（A => B，如“BTC 3月前破 $120k” => “BTC 3月前破 $100k” 或 “3月前破 $100k” => “6月前破 $100k”）：
   - 买 NO(A) + 买 YES(B) 在 A=1,B=1 时赔付 $1；A=0,B=0 时赔付 $1；A=0,B=1 时赔付 $2（A=1,B=0 逻辑不可能！）；
   - 因此只要 Ask(No_A) + Ask(Yes_B) < 1.00 - fee，即可构建零下行风险 + 上行双倍彩蛋的确定性套利篮子！
"""

from __future__ import annotations

import json
import math
import re
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.io_utils import atomic_write_json
from quant_system.paths import PREDICTION_ARB_SCAN_PATH
from quant_system.prediction.polymarket_client import (
    PolymarketClient,
    _parse_json_list,
    simulate_clob_fill,
)
from quant_system.prediction.risk_gates import (
    audit_basket_rule_and_oracle_risk,
    evaluate_risk_free_hurdle,
    simulate_atomic_basket_fill,
)
from quant_system.prediction.superforecaster import compute_polymarket_taker_fee_rate
from quant_system.venues.base import decode_transport_result, to_float

_STRIKE_ABOVE_RE = re.compile(
    r"(?:will\s+)?(?P<asset>bitcoin|btc|ethereum|eth|solana|sol|xrp|gold|nvidia|nvda|tesla|tsla|s&p\s*500|sp500|spy)\b"
    r".*?\b(?P<dir>reach|hit|exceed|above|over|surpass|close above|trade above|dip to|drop below|fall below|under)\b"
    r".*?\$(?P<num>\d[\d,]*(?:\.\d+)?)\s*(?P<unit>[kmb])?\b",
    flags=re.IGNORECASE,
)

_ASSET_CANON = {
    "bitcoin": "BTC",
    "btc": "BTC",
    "ethereum": "ETH",
    "eth": "ETH",
    "solana": "SOL",
    "sol": "SOL",
    "xrp": "XRP",
    "gold": "GOLD",
    "nvidia": "NVDA",
    "nvda": "NVDA",
    "tesla": "TSLA",
    "tsla": "TSLA",
    "s&p 500": "SP500",
    "sp500": "SP500",
    "spy": "SP500",
}


_BARRIER_TOUCH_RE = re.compile(
    r"\b(?:reach|hit|touch|dip\s+to|drop\s+to|fall\s+to)\b",
    flags=re.IGNORECASE,
)
_EUROPEAN_POINT_RE = re.compile(
    r"\b(?:close\s+(?:above|below|over|under)|be\s+(?:above|below|over|under)|finish\s+(?:above|below)|"
    r"settle\s+(?:above|below)|on\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}\b)",
    flags=re.IGNORECASE,
)


def _parse_strike_semantics(question: str, end_date: str) -> dict[str, Any] | None:
    """从英文预测标题解析 `(asset, direction, strike_usd, deadline_day, is_barrier_touch)` 用于逻辑包含单调性校验。"""
    q_str = str(question or "")
    m = _STRIKE_ABOVE_RE.search(q_str)
    if not m:
        return None
    raw_asset = re.sub(r"\s+", " ", m.group("asset").strip().lower())
    asset = _ASSET_CANON.get(raw_asset)
    if not asset:
        return None
    raw_dir = m.group("dir").strip().lower()
    direction = "BELOW" if any(k in raw_dir for k in ("dip", "drop", "fall", "under")) else "ABOVE"
    try:
        val = float(m.group("num").replace(",", ""))
    except ValueError:
        return None
    unit = (m.group("unit") or "").lower()
    if unit == "k":
        val *= 1_000.0
    elif unit == "m":
        val *= 1_000_000.0
    elif unit == "b":
        val *= 1_000_000_000.0
    if val <= 0:
        return None
    end_day = str(end_date or "")[:10]
    if len(end_day) < 10:
        return None
    # 严格区分美式单触及（reach/hit before date）与欧式时点收盘（close above / above on date）
    is_barrier_touch = bool(_BARRIER_TOUCH_RE.search(q_str) and not _EUROPEAN_POINT_RE.search(q_str))
    return {
        "asset": asset,
        "direction": direction,
        "strike_usd": round(val, 2),
        "end_day": end_day,
        "is_barrier_touch": is_barrier_touch,
    }


_DISJOINT_MONTH_RE = re.compile(
    r"\bin\s+(?:january|february|march|april|may|june|july|august|september|october|november|december|jan|feb|mar|apr|jun|jul|aug|sep|oct|nov|dec)\b",
    flags=re.IGNORECASE,
)


def _parse_iso_dt(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        return raw.astimezone(timezone.utc) if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
    s = str(raw or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _leg_effective_ask(
    mk: dict[str, Any],
    *,
    side: str,
    clob_books: dict[str, dict[str, Any]],
    probe_stake_usd: float,
) -> dict[str, Any]:
    """返回单条腿在目标名义额下的真实可成交卖一均价（优先 CLOB L2 吃单 VWAP，回退 Gamma bestAsk）。"""
    side_u = side.upper()
    tok = str(mk.get("clob_token_yes" if side_u == "YES" else "clob_token_no") or "").strip()
    bk = clob_books.get(tok) if tok else None
    if bk:
        fill = simulate_clob_fill(bk, side="BUY", stake_usd=probe_stake_usd)
        if fill.get("ok") and float(fill.get("vwap_price") or 0.0) >= 0.0001:
            return {
                "ask_price": float(fill["vwap_price"]),
                "best_ask": float(fill["best_ask"]),
                "slippage_bps": float(fill["slippage_bps"]),
                "depth_usd": float(fill["depth_usd"]),
                "depth_ok": bool(fill["depth_ok"]),
                "book_source": "CLOB_L2",
                "token_id": tok,
            }
    # 回退 Gamma 快照（保留 <0.5c 冷门腿真实价格，不静默丢弃或截断）
    if side_u == "YES":
        px = float(mk.get("best_ask_yes") if mk.get("best_ask_yes") is not None else (mk.get("market_prob_yes") or 0.5))
    else:
        bid_y = float(mk.get("best_bid_yes") if mk.get("best_bid_yes") is not None else (mk.get("market_prob_yes") or 0.5))
        px = max(0.0001, min(0.9999, round(1.0 - bid_y, 6)))
    return {
        "ask_price": round(max(0.0001, min(0.9999, px)), 6),
        "best_ask": round(max(0.0001, min(0.9999, px)), 6),
        "slippage_bps": 0.0,
        "depth_usd": float(mk.get("liquidity_usd") or 0.0),
        "depth_ok": float(mk.get("liquidity_usd") or 0.0) >= probe_stake_usd,
        "book_source": "GAMMA_FALLBACK",
        "token_id": tok,
    }


def _inspect_raw_event_submarkets(ev: dict[str, Any]) -> dict[str, Any]:
    """完整解析 Event 子盘并追踪丢弃腿、已提前结算腿与 negRiskAugmented 动态增腿状态。

    核心红线：
    - 绝不静默丢弃 <0.5c 冷门腿（保留所有 0 < p < 1 的可交易腿）；
    - 任何缺失/非法/已关闭/已提前结算子盘全部计入 dropped_submarkets_count / settled_submarkets_count。
    """
    out: list[dict[str, Any]] = []
    ev_title = str(ev.get("title") or ev.get("slug") or "")
    raw_markets = list(ev.get("markets") or [])
    dropped_count = 0
    settled_count = 0
    micro_prob_count = 0
    neg_risk_augmented = bool(ev.get("negRiskAugmented") or ev.get("neg_risk_augmented"))

    for mk in raw_markets:
        if not isinstance(mk, dict):
            dropped_count += 1
            continue
        if mk.get("negRiskAugmented") or mk.get("neg_risk_augmented"):
            neg_risk_augmented = True

        uma_st = str(
            mk.get("umaResolutionStatus")
            or mk.get("uma_resolution_status")
            or ev.get("umaResolutionStatus")
            or ev.get("uma_resolution_status")
            or ""
        ).strip()
        is_closed_or_settled = bool(
            mk.get("closed")
            or mk.get("archived")
            or mk.get("resolved")
            or uma_st.lower() in {"resolved", "settled"}
        )
        if is_closed_or_settled:
            settled_count += 1
            dropped_count += 1
            continue

        mid = str(mk.get("id") or mk.get("conditionId") or "").strip()
        if not mid:
            dropped_count += 1
            continue
        prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
        clob_ids = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
        if len(prices) < 2 or (not math.isfinite(prices[0])):
            dropped_count += 1
            continue
        p_yes = float(prices[0])
        # 已确定 0/1 价格视为已提前结算腿
        if p_yes <= 0.0 or p_yes >= 1.0:
            settled_count += 1
            dropped_count += 1
            continue
        if p_yes < 0.005:
            micro_prob_count += 1

        p_no = float(prices[1]) if (math.isfinite(prices[1]) and 0.0 < prices[1] < 1.0) else round(1.0 - p_yes, 6)
        raw_bid = mk.get("bestBid")
        raw_ask = mk.get("bestAsk")
        best_bid = to_float(raw_bid, max(0.0001, p_yes - min(0.005, p_yes * 0.5))) if raw_bid is not None else max(0.0001, p_yes - min(0.005, p_yes * 0.5))
        best_ask = to_float(raw_ask, min(0.9999, p_yes + min(0.005, (1.0 - p_yes) * 0.5))) if raw_ask is not None else min(0.9999, p_yes + min(0.005, (1.0 - p_yes) * 0.5))
        q_text = str(mk.get("groupItemTitle") or mk.get("question") or ev_title).strip()
        obs_start = str(
            mk.get("observation_start_utc")
            or mk.get("eventStartTime")
            or mk.get("startDate")
            or mk.get("start_date")
            or ev.get("observation_start_utc")
            or ev.get("eventStartTime")
            or ev.get("startDate")
            or ev.get("start_date")
            or ""
        ).strip()
        out.append({
            "market_id": mid,
            "question": str(mk.get("question") or ev_title).strip(),
            "label": q_text,
            "end_date": str(mk.get("endDate") or ev.get("endDate") or "")[:19],
            "observation_start_utc": obs_start,
            "market_prob_yes": round(p_yes, 6),
            "market_prob_no": round(p_no, 6),
            "best_bid_yes": round(max(0.0001, min(0.9999, best_bid)), 6),
            "best_ask_yes": round(max(0.0001, min(0.9999, best_ask)), 6),
            "liquidity_usd": round(to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0), 2),
            "volume_usd": round(to_float(mk.get("volumeNum", mk.get("volume")), 0.0), 2),
            "clob_token_yes": clob_ids[0] if len(clob_ids) >= 1 else "",
            "clob_token_no": clob_ids[1] if len(clob_ids) >= 2 else "",
            "fees_enabled": bool(mk.get("feesEnabled", ev.get("feesEnabled", True))),
            "resolution_source": str(
                mk.get("resolutionSource")
                or mk.get("resolution_source")
                or ev.get("resolutionSource")
                or ev.get("resolution_source")
                or ""
            ).strip(),
            "rules": str(
                mk.get("description")
                or mk.get("rules")
                or ev.get("description")
                or ev.get("rules")
                or ""
            ).strip(),
            "disputed": bool(mk.get("disputed") or ev.get("disputed")),
            "umaResolutionStatus": uma_st,
        })

    return {
        "submarkets": out,
        "raw_count": len(raw_markets),
        "dropped_submarkets_count": dropped_count,
        "settled_submarkets_count": settled_count,
        "micro_prob_legs_count": micro_prob_count,
        "neg_risk_augmented": neg_risk_augmented,
    }


def _normalize_raw_event_submarkets(ev: dict[str, Any]) -> list[dict[str, Any]]:
    """将 Polymarket Gamma 原始 Event 的 sub-markets 统一规整为轻量可计算结构（保留 <0.5c 冷门腿）。"""
    return list(_inspect_raw_event_submarkets(ev)["submarkets"])


def fetch_raw_gamma_events(
    client: PolymarketClient,
    *,
    max_events: int = 40,
    errors_out: list[str] | None = None,
) -> list[dict[str, Any]]:
    """通过轻量 Gamma /markets 分页拉取高活跃子盘并本地按 event_id 聚合（绕开 /events 单页 >12MB 体积炸弹）。"""
    page_size = 80
    pages = 2 if int(max_events) > 20 else 1
    grouped: dict[str, dict[str, Any]] = {}
    seen_market_ids: set[str] = set()
    offset = 0

    for _ in range(pages):
        qs = urllib.parse.urlencode({
            "active": "true",
            "closed": "false",
            "order": "volume24hr",
            "ascending": "false",
            "limit": page_size,
            "offset": offset,
        })
        try:
            raw = client._transport("GET", f"{client.gamma_url}/markets?{qs}", {}, None, min(client.timeout, 10.0))
            mks = decode_transport_result(raw, "Polymarket Arb Gamma Markets")
            if not isinstance(mks, list) or not mks:
                break
            for mk in mks:
                if not isinstance(mk, dict) or mk.get("closed") or mk.get("archived"):
                    continue
                mid = str(mk.get("id") or mk.get("conditionId") or "").strip()
                if not mid or mid in seen_market_ids:
                    continue
                seen_market_ids.add(mid)
                evs = mk.get("events")
                ev0 = evs[0] if (isinstance(evs, list) and evs and isinstance(evs[0], dict)) else {}
                eid = str(ev0.get("id") or mk.get("negRiskMarketID") or mid).strip()
                is_neg = bool(
                    ev0.get("negRisk")
                    or ev0.get("enableNegRisk")
                    or mk.get("negRisk")
                    or mk.get("enableNegRisk")
                )
                grp = grouped.get(eid)
                if grp is None:
                    grp = {
                        "id": eid,
                        "title": str(ev0.get("title") or mk.get("question") or "").strip(),
                        "slug": str(ev0.get("slug") or mk.get("slug") or "").strip(),
                        "endDate": str(ev0.get("endDate") or mk.get("endDate") or ""),
                        "negRisk": is_neg,
                        "enableNegRisk": is_neg,
                        "closed": False,
                        "complete_event_verified": False,
                        "markets": [],
                    }
                    grouped[eid] = grp
                elif is_neg:
                    grp["negRisk"] = True
                    grp["enableNegRisk"] = True
                grp["markets"].append(mk)
            offset += len(mks)
            if len(mks) < page_size:
                break
        except Exception as exc:  # noqa: BLE001
            if errors_out is not None:
                errors_out.append(f"{type(exc).__name__}: {exc}")
            break

    events_list = list(grouped.values())
    events_list.sort(
        key=lambda ev: (
            1 if (ev.get("negRisk") and len(ev.get("markets") or []) >= 3) else 0,
            len(ev.get("markets") or []),
        ),
        reverse=True,
    )
    selected = events_list[: max(1, int(max_events))]

    # 对候选多腿 NegRisk 事件并发拉取单个 /events/{id} 做 100% 全腿完备性核验，彻底根治漏腿假套利
    neg_candidates = [
        ev for ev in selected
        if (ev.get("negRisk") or ev.get("enableNegRisk"))
        and len(ev.get("markets") or []) >= 2
        and str(ev.get("id") or "").isdigit()
    ][:12]
    if neg_candidates and hasattr(client, "fetch_event_by_id"):
        from concurrent.futures import ThreadPoolExecutor

        def _verify_one(ev_item: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any] | None]:
            return ev_item, client.fetch_event_by_id(str(ev_item.get("id") or ""), timeout=min(client.timeout, 5.0))

        with ThreadPoolExecutor(max_workers=min(4, len(neg_candidates))) as pool:
            for ev_item, full_ev in pool.map(_verify_one, neg_candidates):
                if isinstance(full_ev, dict) and isinstance(full_ev.get("markets"), list):
                    raw_subs = [m for m in full_ev["markets"] if isinstance(m, dict)]
                    if raw_subs:
                        ev_item["markets"] = raw_subs
                        ev_item["complete_event_verified"] = True
                        if full_ev.get("negRiskAugmented") or full_ev.get("neg_risk_augmented"):
                            ev_item["negRiskAugmented"] = True
                        if full_ev.get("endDate"):
                            ev_item["endDate"] = str(full_ev["endDate"])
                        if full_ev.get("title"):
                            ev_item["title"] = str(full_ev["title"])

    return selected


def scan_complete_set_arbs(
    events: list[dict[str, Any]],
    *,
    clob_books: dict[str, dict[str, Any]] | None = None,
    target_stake_usd: float = 100.0,
    fee_bps: float = 40.0,
    require_clob_all_legs: bool = False,
    risk_free_apy_pct: float = 4.5,
    observe_only: bool = True,
) -> list[dict[str, Any]]:
    """扫描多候选互斥完备集（Complete-Set / Dutch Book）的 Long YES 与 Short NO 组合套利（默认只读观察）。"""
    del fee_bps  # 统一采用权威 Polymarket 动态 Taker 费率公式 compute_polymarket_taker_fee_rate
    books = clob_books or {}
    results: list[dict[str, Any]] = []

    for ev in events:
        if not isinstance(ev, dict) or ev.get("closed"):
            continue
        insp = _inspect_raw_event_submarkets(ev)
        subs: list[dict[str, Any]] = insp["submarkets"]
        dropped_cnt = int(insp["dropped_submarkets_count"])
        settled_cnt = int(insp["settled_submarkets_count"])
        neg_risk_augmented = bool(insp["neg_risk_augmented"])
        # 至少 3 个互斥候选、且不超过 18 个候选（过高腿数实盘扫单滑点与不完整风险太大）
        if not (3 <= len(subs) <= 18):
            continue
        is_neg_risk = bool(ev.get("negRisk") or ev.get("enableNegRisk"))
        # 未显式标注 complete_event_verified 时默认 True（兼容完整事件对象/单测）；
        # 若来自 /markets 局部聚合且未能通过 /events/{id} 补齐全部子盘，则明确标为 False，严禁误判漏腿假套利！
        complete_verified = bool(ev.get("complete_event_verified", True))
        sum_gamma_mid = sum(float(m.get("market_prob_yes") or 0.0) for m in subs)
        if not complete_verified:
            continue
        has_integrity_defect = bool(dropped_cnt > 0 or settled_cnt > 0 or neg_risk_augmented)
        if is_neg_risk and sum_gamma_mid < 0.88 and not has_integrity_defect:
            continue
        complete_set_valid = bool(complete_verified and not has_integrity_defect and (not is_neg_risk or sum_gamma_mid >= 0.88))
        ev_id = str(ev.get("id") or ev.get("slug") or "")
        ev_title = str(ev.get("title") or ev.get("slug") or ev_id)
        has_other = any("other" in str(m["label"]).lower() for m in subs)
        n_legs = len(subs)
        per_leg_probe = max(8.0, float(target_stake_usd) / n_legs)

        # 计算最长到期天数（供自动执行引擎过滤长达一年的资金黑洞）
        now_utc = datetime.now(timezone.utc)
        max_days_exp: float | None = None
        for m in subs:
            ed_s = str(m.get("end_date") or "").strip()
            if ed_s:
                try:
                    dt_e = datetime.fromisoformat(ed_s.replace("Z", "+00:00"))
                    if dt_e.tzinfo is None:
                        dt_e = dt_e.replace(tzinfo=timezone.utc)
                    d_rem = max(0.0, (dt_e - now_utc).total_seconds() / 86400.0)
                    max_days_exp = d_rem if max_days_exp is None else max(max_days_exp, d_rem)
                except ValueError:
                    pass

        # 1) 检查 Long Complete-Set：全包买 YES，到期必有且仅有 1 项兑付 $1.00
        yes_legs: list[dict[str, Any]] = []
        sum_yes_ask = 0.0
        total_fee_yes = 0.0
        min_yes_cap = 1e12
        clob_legs_yes = 0
        for m in subs:
            q = _leg_effective_ask(m, side="YES", clob_books=books, probe_stake_usd=per_leg_probe)
            sum_yes_ask += q["ask_price"]
            leg_fee = compute_polymarket_taker_fee_rate(q["ask_price"]) if m.get("fees_enabled", True) else 0.0
            total_fee_yes += leg_fee
            if q["book_source"] == "CLOB_L2":
                clob_legs_yes += 1
            # 单份组合需要投入 ask_price，故此腿支持的组合份数上限 = depth_usd / ask_price
            cap_units = q["depth_usd"] / max(0.01, q["ask_price"])
            min_yes_cap = min(min_yes_cap, cap_units)
            yes_legs.append({
                "market_id": m["market_id"],
                "label": m["label"],
                "side": "YES",
                "end_date": m["end_date"],
                "taker_fee_unit": round(leg_fee, 6),
                **q,
            })

        ev_rule_meta = {
            "question": ev_title,
            "rules": str(ev.get("description") or ev.get("rules") or ""),
            "resolution_source": str(ev.get("resolutionSource") or ev.get("resolution_source") or ""),
            "disputed": bool(ev.get("disputed")),
            "umaResolutionStatus": str(ev.get("umaResolutionStatus") or ev.get("uma_resolution_status") or ""),
        }

        # 仅当是官方 negRisk 互斥盘，或价格和落在合理完备集邻域内（或存在缺腿风控缺陷需明确暴露）才纳入完备集监控
        if is_neg_risk or (0.78 <= sum_yes_ask <= 1.14) or has_integrity_defect:
            gross_edge_yes = 1.0 - sum_yes_ask
            net_profit_unit_yes = 1.0 - sum_yes_ask - total_fee_yes
            roi_yes_pct = (net_profit_unit_yes / max(0.05, sum_yes_ask)) * 100.0
            cap_usd_yes = round(max(0.0, min_yes_cap * sum_yes_ask), 2) if min_yes_cap < 1e11 else 0.0
            if not complete_set_valid:
                defect_tags: list[str] = []
                if dropped_cnt > 0:
                    defect_tags.append(f"存在 {dropped_cnt} 条被剔除子盘")
                if settled_cnt > 0:
                    defect_tags.append(f"存在 {settled_cnt} 条已提前结算/关闭腿")
                if neg_risk_augmented:
                    defect_tags.append("negRiskAugmented 动态增腿风险")
                risk_note = f"伪完备集拦截（{'；'.join(defect_tags) or '完备性未验证'}），强制不可执行"
            elif is_neg_risk:
                risk_note = "官方 NegRisk 互斥完备集（规则确保严格互斥）"
            else:
                risk_note = "含 Other 兜底选项，请核对结算互斥条款" if has_other else "非 NegRisk 标记多候选盘，执行前需核对选项是否严格互斥穷尽"
            all_clob_yes = clob_legs_yes == n_legs
            rule_audit_yes = audit_basket_rule_and_oracle_risk(subs, event_meta=ev_rule_meta)
            est_units_yes = min(max(10.0, float(target_stake_usd) / max(0.05, sum_yes_ask)), max(1.0, cap_usd_yes / max(0.05, sum_yes_ask)))
            atomic_yes = simulate_atomic_basket_fill(
                yes_legs,
                bundle_units=est_units_yes,
                require_clob_l2=bool(require_clob_all_legs),
            )
            hold_days_yes = max(1.0, float(max_days_exp)) if max_days_exp is not None else 7.0
            hurdle_yes = evaluate_risk_free_hurdle(
                net_profit_usd=net_profit_unit_yes,
                capital_locked_usd=sum_yes_ask,
                holding_days=hold_days_yes,
                risk_free_apy_pct=risk_free_apy_pct,
                safety_margin_pct=1.5,
            )
            exec_yes = bool(
                complete_set_valid
                and net_profit_unit_yes > 0.003
                and is_neg_risk
                and cap_usd_yes >= 20.0
                and ((not require_clob_all_legs) or all_clob_yes)
                and rule_audit_yes.get("passed", False)
                and atomic_yes.get("passed", True)
                and hurdle_yes.get("passed", True)
            )
            results.append({
                "arb_id": f"cs_yes_{ev_id}",
                "arb_type": "COMPLETE_SET_YES",
                "arb_type_cn": "完备集全包买 YES",
                "event_id": ev_id,
                "title": ev_title,
                "is_neg_risk": is_neg_risk,
                "neg_risk_augmented": neg_risk_augmented,
                "complete_event_verified": complete_verified,
                "complete_set_valid": complete_set_valid,
                "dropped_submarkets_count": dropped_cnt,
                "settled_submarkets_count": settled_cnt,
                "observe_only": bool(observe_only),
                "max_days_to_expiry": round(max_days_exp, 2) if max_days_exp is not None else None,
                "leg_count": n_legs,
                "clob_leg_count": clob_legs_yes,
                "all_legs_clob_verified": all_clob_yes,
                "cost_per_unit": round(sum_yes_ask, 4),
                "taker_fee_per_unit": round(total_fee_yes, 6),
                "guaranteed_payout_per_unit": 1.0,
                "gross_gap_pct": round(gross_edge_yes * 100.0, 2),
                "guaranteed_roi_pct": round(roi_yes_pct, 2),
                "net_apy_pct": hurdle_yes["net_apy_pct"],
                "excess_apy_pct": hurdle_yes["excess_apy_pct"],
                "rule_risk_tier": rule_audit_yes["tier"],
                "rule_risk_ok": bool(rule_audit_yes.get("passed", False)),
                "atomic_fill_ok": bool(atomic_yes["passed"]),
                "executable": exec_yes,
                "capacity_usd": cap_usd_yes,
                "risk_note": risk_note if all_clob_yes else f"{risk_note}（缺全腿 CLOB 实盘深度，仅 Gamma 参考）",
                "legs": yes_legs,
            })

        # 2) 检查 Short Complete-Set（全包买 NO，到期必有 N-1 项兑付 $1.00，仅对官方 NegRisk 盘有效）
        if is_neg_risk:
            no_legs: list[dict[str, Any]] = []
            sum_no_ask = 0.0
            total_fee_no = 0.0
            min_no_cap = 1e12
            clob_legs_no = 0
            for m in subs:
                q = _leg_effective_ask(m, side="NO", clob_books=books, probe_stake_usd=per_leg_probe)
                sum_no_ask += q["ask_price"]
                leg_fee_n = compute_polymarket_taker_fee_rate(q["ask_price"]) if m.get("fees_enabled", True) else 0.0
                total_fee_no += leg_fee_n
                if q["book_source"] == "CLOB_L2":
                    clob_legs_no += 1
                cap_units = q["depth_usd"] / max(0.01, q["ask_price"])
                min_no_cap = min(min_no_cap, cap_units)
                no_legs.append({
                    "market_id": m["market_id"],
                    "label": m["label"],
                    "side": "NO",
                    "end_date": m["end_date"],
                    "taker_fee_unit": round(leg_fee_n, 6),
                    **q,
                })
            payout_no = float(n_legs - 1)
            net_profit_unit_no = payout_no - sum_no_ask - total_fee_no
            roi_no_pct = (net_profit_unit_no / max(0.1, sum_no_ask)) * 100.0
            if net_profit_unit_no > 0.002:
                cap_usd_no = round(max(0.0, min_no_cap * sum_no_ask), 2) if min_no_cap < 1e11 else 0.0
                all_clob_no = clob_legs_no == n_legs
                rule_audit_no = audit_basket_rule_and_oracle_risk(subs, event_meta=ev_rule_meta)
                est_units_no = min(max(10.0, float(target_stake_usd) / max(0.1, sum_no_ask)), max(1.0, cap_usd_no / max(0.1, sum_no_ask)))
                atomic_no = simulate_atomic_basket_fill(
                    no_legs,
                    bundle_units=est_units_no,
                    require_clob_l2=bool(require_clob_all_legs),
                )
                hold_days_no = max(1.0, float(max_days_exp)) if max_days_exp is not None else 7.0
                hurdle_no = evaluate_risk_free_hurdle(
                    net_profit_usd=net_profit_unit_no,
                    capital_locked_usd=sum_no_ask,
                    holding_days=hold_days_no,
                    risk_free_apy_pct=risk_free_apy_pct,
                    safety_margin_pct=1.5,
                )
                exec_no = bool(
                    complete_set_valid
                    and net_profit_unit_no > 0.003
                    and cap_usd_no >= 20.0
                    and ((not require_clob_all_legs) or all_clob_no)
                    and rule_audit_no.get("passed", False)
                    and atomic_no.get("passed", True)
                    and hurdle_no.get("passed", True)
                )
                results.append({
                    "arb_id": f"cs_no_{ev_id}",
                    "arb_type": "COMPLETE_SET_NO",
                    "arb_type_cn": "完备集全包买 NO",
                    "event_id": ev_id,
                    "title": ev_title,
                    "is_neg_risk": True,
                    "neg_risk_augmented": neg_risk_augmented,
                    "complete_event_verified": complete_verified,
                    "complete_set_valid": complete_set_valid,
                    "dropped_submarkets_count": dropped_cnt,
                    "settled_submarkets_count": settled_cnt,
                    "observe_only": bool(observe_only),
                    "max_days_to_expiry": round(max_days_exp, 2) if max_days_exp is not None else None,
                    "leg_count": n_legs,
                    "clob_leg_count": clob_legs_no,
                    "all_legs_clob_verified": all_clob_no,
                    "cost_per_unit": round(sum_no_ask, 4),
                    "taker_fee_per_unit": round(total_fee_no, 6),
                    "guaranteed_payout_per_unit": payout_no,
                    "gross_gap_pct": round(((payout_no - sum_no_ask) / max(0.1, sum_no_ask)) * 100.0, 2),
                    "guaranteed_roi_pct": round(roi_no_pct, 2),
                    "net_apy_pct": hurdle_no["net_apy_pct"],
                    "excess_apy_pct": hurdle_no["excess_apy_pct"],
                    "rule_risk_tier": rule_audit_no["tier"],
                    "rule_risk_ok": bool(rule_audit_no.get("passed", False)),
                    "atomic_fill_ok": bool(atomic_no["passed"]),
                    "executable": exec_no,
                    "capacity_usd": cap_usd_no,
                    "risk_note": (
                        "伪完备集拦截（存在被剔除/已结算腿或 negRiskAugmented），强制不可执行"
                        if not complete_set_valid
                        else (
                            f"官方 NegRisk 互斥盘：全包 {n_legs} 腿 NO 到期必有 {n_legs-1} 腿兑付 $1"
                            if all_clob_no
                            else "官方 NegRisk 互斥盘（缺全腿 CLOB 实盘深度，仅 Gamma 参考）"
                        )
                    ),
                    "legs": no_legs,
                })

    results.sort(key=lambda x: (0 if x["executable"] else 1, -float(x["guaranteed_roi_pct"]), -int(x["clob_leg_count"])))
    return results


def _check_calendar_window_nesting(
    m_a: dict[str, Any],
    m_b: dict[str, Any],
    rule_mono: dict[str, Any],
) -> tuple[bool, str]:
    """校验跨期限单调性 A(早截止) => B(晚截止) 是否满足观察起始窗口与结算口径严格嵌套。

    必须同时满足：
    1. 两腿均具备可解析观察起始时间且 start_B <= start_A（确保 [start_A, end_A] ⊂ [start_B, end_B]）；
    2. 题干不含非嵌套独立月度窗口限定词（如 "in March" vs "in June"）；
    3. 两腿结算源/结算口径一致（无 source_mismatch）。
    """
    if bool(rule_mono.get("source_mismatch")):
        return False, "SETTLEMENT_SOURCE_MISMATCH"
    src_a = str(m_a.get("resolution_source") or "").strip().lower()
    src_b = str(m_b.get("resolution_source") or "").strip().lower()
    if (src_a and src_b) and (src_a != src_b):
        return False, "SETTLEMENT_SOURCE_MISMATCH"
    q_a = str(m_a.get("question") or "")
    q_b = str(m_b.get("question") or "")
    if _DISJOINT_MONTH_RE.search(q_a) or _DISJOINT_MONTH_RE.search(q_b):
        return False, "DISJOINT_MONTH_WINDOW"
    start_a = _parse_iso_dt(m_a.get("observation_start_utc"))
    start_b = _parse_iso_dt(m_b.get("observation_start_utc"))
    if start_a is None or start_b is None:
        return False, "MISSING_OBSERVATION_START"
    if start_b > start_a:
        return False, "NON_NESTED_START_WINDOW"
    return True, "NESTED_WINDOW_VERIFIED"


def scan_monotonicity_arbs(
    events: list[dict[str, Any]],
    *,
    clob_books: dict[str, dict[str, Any]] | None = None,
    target_stake_usd: float = 100.0,
    fee_bps: float = 40.0,
    require_clob_all_legs: bool = False,
    risk_free_apy_pct: float = 4.5,
    observe_only: bool = True,
) -> list[dict[str, Any]]:
    """扫描跨行权价（Strike）与跨期限（Calendar）单调性逻辑包含倒挂（默认只读观察）。"""
    del fee_bps  # 统一采用权威 Polymarket 动态 Taker 费率公式 compute_polymarket_taker_fee_rate
    books = clob_books or {}
    parsed_items: list[tuple[dict[str, Any], dict[str, Any]]] = []

    for ev in events:
        if not isinstance(ev, dict) or ev.get("closed"):
            continue
        for m in _normalize_raw_event_submarkets(ev):
            sem = _parse_strike_semantics(m["question"], m["end_date"])
            if sem is not None:
                parsed_items.append((m, sem))

    arbs: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()
    probe = max(15.0, float(target_stake_usd) * 0.5)

    for i in range(len(parsed_items)):
        m_a, s_a = parsed_items[i]
        for j in range(len(parsed_items)):
            if i == j:
                continue
            m_b, s_b = parsed_items[j]
            if m_a["market_id"] == m_b["market_id"]:
                continue
            if s_a["asset"] != s_b["asset"] or s_a["direction"] != s_b["direction"]:
                continue

            # 判断是否存在严格逻辑蕴含 A => B：
            # 1) 同截止日且同合约类型（同为盘中触及或同为到期收盘）：
            #    ABOVE 方向：高行权价 A > 低行权价 B (破 $120k => 破 $100k)
            #    BELOW 方向：低行权价 A < 高行权价 B (跌破 $60k => 跌破 $70k)
            # 2) 同行权价，较早截止日 A < 较晚截止日 B (同为盘中触及：需进一步证明观察起始日嵌套)
            arb_type = ""
            arb_cn = ""
            same_barrier_kind = bool(s_a.get("is_barrier_touch")) == bool(s_b.get("is_barrier_touch"))
            if s_a["end_day"] == s_b["end_day"] and same_barrier_kind:
                if s_a["direction"] == "ABOVE" and s_a["strike_usd"] > s_b["strike_usd"]:
                    arb_type = "STRIKE_MONOTONICITY"
                    arb_cn = "行权价单调倒挂"
                elif s_a["direction"] == "BELOW" and s_a["strike_usd"] < s_b["strike_usd"]:
                    arb_type = "STRIKE_MONOTONICITY"
                    arb_cn = "行权价单调倒挂"
            elif (
                abs(s_a["strike_usd"] - s_b["strike_usd"]) < 1e-6
                and s_a["end_day"] < s_b["end_day"]
                and bool(s_a.get("is_barrier_touch"))
                and bool(s_b.get("is_barrier_touch"))
            ):
                arb_type = "CALENDAR_MONOTONICITY"
                arb_cn = "跨期限单调倒挂"

            if not arb_type:
                continue
            pair_key = (m_a["market_id"], m_b["market_id"])
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)

            # A => B 意味着组合「买 NO(A) + 买 YES(B)」最低保底兑付 $1.00（且若 B 发生而 A 未发生时双赢兑付 $2.00！）
            q_no_a = _leg_effective_ask(m_a, side="NO", clob_books=books, probe_stake_usd=probe)
            q_yes_b = _leg_effective_ask(m_b, side="YES", clob_books=books, probe_stake_usd=probe)
            fee_a = compute_polymarket_taker_fee_rate(q_no_a["ask_price"]) if m_a.get("fees_enabled", True) else 0.0
            fee_b = compute_polymarket_taker_fee_rate(q_yes_b["ask_price"]) if m_b.get("fees_enabled", True) else 0.0
            total_fee_mono = fee_a + fee_b
            cost_unit = q_no_a["ask_price"] + q_yes_b["ask_price"]
            net_profit_unit = 1.0 - cost_unit - total_fee_mono
            roi_pct = (net_profit_unit / max(0.05, cost_unit)) * 100.0
            # 只保留明显倒挂（正收益或接近倒挂 cost_unit <= 1.03）的观察项
            if cost_unit > 1.03:
                continue
            cap_units = min(
                q_no_a["depth_usd"] / max(0.01, q_no_a["ask_price"]),
                q_yes_b["depth_usd"] / max(0.01, q_yes_b["ask_price"]),
            )
            clob_cnt = int(q_no_a["book_source"] == "CLOB_L2") + int(q_yes_b["book_source"] == "CLOB_L2")
            cap_usd_mono = round(max(0.0, cap_units * cost_unit), 2)
            all_clob_mono = clob_cnt == 2
            legs_mono = [
                {"market_id": m_a["market_id"], "label": f"NO · {m_a['question'][:75]}", "side": "NO", "end_date": m_a["end_date"], "taker_fee_unit": round(fee_a, 6), **q_no_a},
                {"market_id": m_b["market_id"], "label": f"YES · {m_b['question'][:75]}", "side": "YES", "end_date": m_b["end_date"], "taker_fee_unit": round(fee_b, 6), **q_yes_b},
            ]
            rule_mono = audit_basket_rule_and_oracle_risk([m_a, m_b])
            src_mismatch = bool(rule_mono.get("source_mismatch"))
            rule_ok_mono = bool(rule_mono.get("passed", False))

            if arb_type == "CALENDAR_MONOTONICITY":
                window_nested_verified, nesting_reason = _check_calendar_window_nesting(m_a, m_b, rule_mono)
            else:
                window_nested_verified, nesting_reason = (not src_mismatch), ("SAME_EXPIRY_STRIKE" if not src_mismatch else "SETTLEMENT_SOURCE_MISMATCH")

            est_units_mono = min(max(10.0, float(target_stake_usd) / max(0.05, cost_unit)), max(1.0, cap_usd_mono / max(0.05, cost_unit)))
            atomic_mono = simulate_atomic_basket_fill(
                legs_mono,
                bundle_units=est_units_mono,
                require_clob_l2=bool(require_clob_all_legs),
            )
            now_utc = datetime.now(timezone.utc)
            hold_days_mono = 7.0
            for ed_cand in (m_b.get("end_date"), m_a.get("end_date")):
                ed_txt = str(ed_cand or "").strip()
                if ed_txt:
                    try:
                        dt_e = datetime.fromisoformat(ed_txt.replace("Z", "+00:00"))
                        if dt_e.tzinfo is None:
                            dt_e = dt_e.replace(tzinfo=timezone.utc)
                        hold_days_mono = max(hold_days_mono, max(1.0, (dt_e - now_utc).total_seconds() / 86400.0))
                    except ValueError:
                        pass
            hurdle_mono = evaluate_risk_free_hurdle(
                net_profit_usd=net_profit_unit,
                capital_locked_usd=cost_unit,
                holding_days=hold_days_mono,
                risk_free_apy_pct=risk_free_apy_pct,
                safety_margin_pct=1.5,
            )
            exec_mono = bool(
                net_profit_unit > 0.003
                and cap_usd_mono >= 20.0
                and ((not require_clob_all_legs) or all_clob_mono)
                and rule_ok_mono
                and window_nested_verified
                and atomic_mono.get("passed", True)
                and hurdle_mono.get("passed", True)
            )
            if src_mismatch or nesting_reason == "SETTLEMENT_SOURCE_MISMATCH":
                risk_note_mono = "两盘结算源不一致，禁止单调套利"
            elif arb_type == "CALENDAR_MONOTONICITY" and not window_nested_verified:
                risk_note_mono = f"跨期限观察起始窗口未证明严格嵌套 ({nesting_reason})，禁止执行"
            elif all_clob_mono:
                risk_note_mono = "逻辑蕴含 A ⇒ B：最低保底兑付 $1.00，落入中间区间双赢兑付 $2.00（需核对两盘结算源一致）"
            else:
                risk_note_mono = "逻辑蕴含 A ⇒ B（缺双腿 CLOB 实盘深度，仅 Gamma 参考）"

            arbs.append({
                "arb_id": f"mono_{m_a['market_id']}_{m_b['market_id']}",
                "arb_type": arb_type,
                "arb_type_cn": arb_cn,
                "event_id": f"{s_a['asset']}_{s_a['direction']}",
                "title": f"{s_a['asset']} {arb_cn}：买 NO({s_a['strike_usd']:,.0f} @ {s_a['end_day']}) + 买 YES({s_b['strike_usd']:,.0f} @ {s_b['end_day']})",
                "is_neg_risk": True,
                "observe_only": bool(observe_only),
                "window_nested_verified": bool(window_nested_verified),
                "window_nesting_reason": nesting_reason,
                "leg_count": 2,
                "clob_leg_count": clob_cnt,
                "all_legs_clob_verified": all_clob_mono,
                "cost_per_unit": round(cost_unit, 4),
                "taker_fee_per_unit": round(total_fee_mono, 6),
                "guaranteed_payout_per_unit": 1.0,
                "bonus_payout_per_unit": 2.0,
                "gross_gap_pct": round((1.0 - cost_unit) * 100.0, 2),
                "guaranteed_roi_pct": round(roi_pct, 2),
                "net_apy_pct": hurdle_mono["net_apy_pct"],
                "excess_apy_pct": hurdle_mono["excess_apy_pct"],
                "rule_risk_tier": rule_mono["tier"],
                "rule_risk_ok": rule_ok_mono,
                "atomic_fill_ok": bool(atomic_mono["passed"]),
                "executable": exec_mono,
                "capacity_usd": cap_usd_mono,
                "risk_note": risk_note_mono,
                "legs": legs_mono,
            })

    arbs.sort(key=lambda x: (0 if x["executable"] else 1, -float(x["guaranteed_roi_pct"])))
    return arbs


def scan_combinatorial_arbitrage(
    *,
    max_events: int = 40,
    target_stake_usd: float = 100.0,
    fee_bps: float = 40.0,
    fetch_clob_depth: bool = True,
    require_clob_all_legs: bool = True,
    observe_only: bool = True,
    client: PolymarketClient | None = None,
    raw_events: list[dict[str, Any]] | None = None,
    clob_books_override: dict[str, dict[str, Any]] | None = None,
    save_path: Path | None = None,
    persist: bool = True,
    secrets_path: Path | None = None,
    risk_free_apy_pct: float = 4.5,
    now: datetime | None = None,
) -> dict[str, Any]:
    """一站式扫描 Polymarket 全站完备集 Dutch Book 与逻辑包含倒挂套利机会（默认只读观察）。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    pclient = client or PolymarketClient.from_runtime(secrets_path=secrets_path, timeout=10.0)
    fetch_errors: list[str] = []
    if raw_events is not None:
        events = list(raw_events)
    else:
        try:
            events = fetch_raw_gamma_events(pclient, max_events=max_events, errors_out=fetch_errors)
        except TypeError:
            events = fetch_raw_gamma_events(pclient, max_events=max_events)

    clob_books: dict[str, dict[str, Any]] = dict(clob_books_override or {})
    if fetch_clob_depth and clob_books_override is None and events:
        # 收集重点多候选 NegRisk 盘（YES/NO 双侧）与价格门槛盘的 token，单次批量 POST /books 抓取
        toks: list[str] = []
        seen_toks: set[str] = set()

        def _add_tok(tid: str) -> None:
            if tid and tid not in seen_toks and len(toks) < 80:
                seen_toks.add(tid)
                toks.append(tid)

        for ev in events:
            subs = _normalize_raw_event_submarkets(ev)
            if 3 <= len(subs) <= 14 and (ev.get("negRisk") or ev.get("enableNegRisk")):
                for m in subs:
                    _add_tok(m["clob_token_yes"])
                    _add_tok(m["clob_token_no"])
            else:
                for m in subs:
                    if _parse_strike_semantics(m["question"], m["end_date"]) is not None:
                        _add_tok(m["clob_token_yes"])
                        _add_tok(m["clob_token_no"])
            if len(toks) >= 80:
                break
        if toks:
            try:
                clob_books = pclient.fetch_clob_books_batch(toks[:80], max_workers=6, per_req_timeout=2.8)
            except Exception:  # noqa: BLE001
                clob_books = {}

    eff_req_clob = bool(require_clob_all_legs and fetch_clob_depth)
    cs_arbs = scan_complete_set_arbs(
        events,
        clob_books=clob_books,
        target_stake_usd=target_stake_usd,
        fee_bps=fee_bps,
        require_clob_all_legs=eff_req_clob,
        risk_free_apy_pct=risk_free_apy_pct,
        observe_only=observe_only,
    )
    mono_arbs = scan_monotonicity_arbs(
        events,
        clob_books=clob_books,
        target_stake_usd=target_stake_usd,
        fee_bps=fee_bps,
        require_clob_all_legs=eff_req_clob,
        risk_free_apy_pct=risk_free_apy_pct,
        observe_only=observe_only,
    )
    combined = mono_arbs + cs_arbs
    combined.sort(key=lambda x: (0 if x["executable"] else 1, -float(x["guaranteed_roi_pct"]), -int(x["clob_leg_count"])))
    executable = [x for x in combined if x["executable"]]

    out = {
        "ok": True,
        "generated_utc": ref_now.isoformat(timespec="seconds"),
        "observe_only": bool(observe_only),
        "events_scanned": len(events),
        "clob_books_loaded": len(clob_books),
        "complete_set_count": len(cs_arbs),
        "monotonicity_count": len(mono_arbs),
        "executable_count": len(executable),
        "fee_bps": float(fee_bps),
        "target_stake_usd": float(target_stake_usd),
        "fetch_errors": fetch_errors,
        "opportunities": combined[:24],
    }
    if persist:
        out_path = Path(save_path) if save_path is not None else PREDICTION_ARB_SCAN_PATH
        atomic_write_json(out_path, out)
    return out


def load_combinatorial_arb_scan(path: Path | None = None) -> dict[str, Any] | None:
    target = Path(path or PREDICTION_ARB_SCAN_PATH)
    if not target.is_file():
        return None
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and raw.get("ok"):
            return raw
    except Exception:  # noqa: BLE001
        pass
    return None
