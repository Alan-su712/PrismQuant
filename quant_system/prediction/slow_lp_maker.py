"""Route A 支柱二：慢速高流动性事件盘官方 Liquidity Rewards 双边做市引擎（0% Maker 费率 + 严格因果 lag>=1 撮合）。

核心设计哲学（彻底远离 5m/15m HFT 毒流绞肉机）：
1. 低毒流慢盘严选：剔除 5m/15m Up/Down 加密快盘与体育滚球盘（vs. / O/U / Rebounds 等毫秒进球跳空盘），
   专注到期 >= 2 天、盘口流动性 >= $20,000、价格位于 15c~85c 稳态区且激活 Polymarket 官方 `clobRewards`
   每日奖励池的宏观/政策/科技慢速事件盘；
2. 官方二次方 LP 积分与 Logit 库存偏斜双边报价：
   - 严格 Post-Only Maker（买单 < 卖一，卖单 > 买一，0% Taker 费）；
   - 按 Polymarket 官方二次方公式 S = ((v - s) / v)^2 贴近中位价双边挂单，并在库存累积时在 Logit 空间平滑偏斜去库存；
3. 严格零未来函数滞后撮合账本 (`slow_lp_state.json`)：
   - 仅当同场新盘口严格穿透上轮挂价且穿透档位足量时才模拟被动成交，不把触价当成交；
   - 透明分项核算「纯双边点差盈亏（含盯市库存）」与「保守折算官方 LP 流动性奖励」，绝不混淆或虚增收益。
"""

from __future__ import annotations

import math
import re
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable, ContextManager

from quant_system.engine.paper_validation import evidence_time
from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import PREDICTION_SLOW_LP_STATE_PATH
from quant_system.prediction.logit_market_maker import _logit, _round_to_tick, _sigmoid
from quant_system.prediction.polymarket_client import PolymarketClient, _parse_json_list, snapshot_book, visible_book
from quant_system.venues.base import decode_transport_result, to_float

# re-exports restored after lint autofix

_SPORTS_LIVE_RE = re.compile(
    r"\b(?:vs\.?|o/u|over/under|spread:|moneyline|rebounds|assists|points|touchdowns|goals|corners|innings|"
    r"nba|nfl|nhl|mlb|ufc|ncaa|premier\s+league|champions\s+league|tennis|match\s+winner)\b",
    flags=re.IGNORECASE,
)


def _parse_iso_utc(raw: str | None) -> datetime | None:
    try:
        return evidence_time(raw).astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _extract_daily_lp_reward_usd(mk: dict[str, Any], now: datetime) -> float:
    """仅按有效分配的日费率估计，奖励总额不能替代日费率。"""
    rewards = _parse_json_list(mk["clobRewards"]) if "clobRewards" in mk else [mk]
    total = 0.0
    for item in rewards:
        if not isinstance(item, dict):
            continue
        for key in ("startDate", "endDate"):
            raw = item.get(key)
            if raw is None:
                continue
            # 奖励可仅声明日历日期，按协调世界时零点取保守截止。
            if isinstance(raw, str) and len(raw) == 10:
                raw += "T00:00:00Z"
            boundary = _parse_iso_utc(raw)
            if boundary is None or (key == "startDate" and boundary > now) or (key == "endDate" and boundary <= now):
                break
        else:
            rate = item.get("rewardsDailyRate", item.get("rewards_daily_rate"))
            if type(rate) in (str, int, float) and 0 < (daily := to_float(rate, 0.0)) < math.inf:
                total += daily
    return round(total, 2) if math.isfinite(total) else 0.0


def _extract_tick_size(mk: dict[str, Any] | None, bk: dict[str, Any] | None = None) -> float:
    """动态提取市场最小变动价位 tick_size（优先 CLOB 实时盘口，其次 Gamma 市场字段，默认兜底 0.01）。"""
    for src, keys in (
        (bk, ("tick_size", "minimum_tick_size", "min_tick_size")),
        (mk, ("orderPriceMinTickSize", "minimum_tick_size", "tick_size", "minTickSize")),
    ):
        if not isinstance(src, dict):
            continue
        for k in keys:
            val = to_float(src.get(k), 0.0)
            if 0.0001 <= val <= 0.05:
                return round(val, 6)
    return 0.01


def _visible_lp_book(
    raw: dict | None, token: str, condition: str, now: datetime, *, offline: bool,
) -> dict | None:
    """实盘来源须通过客户端核验。离线原始样本须同时提供标的、原始时间和接收时间。"""
    seen = visible_book(raw, token, condition, now)
    if not seen or seen.get("market", condition) != condition:
        return None
    if "timestamp" in seen:
        stamp = str(seen["timestamp"])
        if (not stamp.isascii() or not stamp.isdecimal() or len(stamp) not in (10, 13)
                or int(stamp) / (1000 if len(stamp) == 13 else 1) != seen.get("book_ts")):
            return None
    if not seen["book_verified"] and not (
        offline and "book_verified" not in raw and seen.get("asset_id") == token
        and "timestamp" in seen and seen.get("book_received_ts") is not None
        and (not condition or seen.get("market") == condition)
    ):
        return None
    book = snapshot_book(seen)
    if not book or not (0.01 <= book["best_bid"] < book["best_ask"] <= 0.99):
        return None
    return book


def _crossed_depth(levels: list[dict], limit: float, *, buy: bool) -> Decimal:
    """同价档的排队次序未知，只累计严格穿透限价的可见份额。"""
    return sum((Decimal(str(row["size"])) for row in levels
                if (row["price"] < limit if buy else row["price"] > limit)), Decimal(0))


def is_slow_low_toxicity_market(
    mk: dict[str, Any],
    *,
    now: datetime,
    min_days_to_expiry: float = 2.0,
    max_days_to_expiry: float = 180.0,
    min_liquidity_usd: float = 20_000.0,
) -> tuple[bool, float, float]:
    """判定市场是否为低毒流慢盘，返回 (qualified, rem_days, daily_reward_usd)。"""
    if (not isinstance(mk, dict) or mk.get("closed") or mk.get("archived")
            or any(mk.get(k, True) is not True for k in ("active", "enableOrderBook", "acceptingOrders"))):
        return False, 0.0, 0.0
    for key in ("startDate", "createdAt", "updatedAt", "acceptingOrdersTimestamp"):
        if key in mk:
            stamp = _parse_iso_utc(mk[key])
            if stamp is None or stamp > now:
                return False, 0.0, 0.0
    q = str(mk.get("question") or "").strip()
    ql = q.lower()
    if not q or "up or down" in ql or _SPORTS_LIVE_RE.search(q):
        return False, 0.0, 0.0

    end_dt = _parse_iso_utc(str(mk.get("endDate") or ""))
    if end_dt is None:
        return False, 0.0, 0.0
    rem_days = (end_dt - now).total_seconds() / 86400.0
    if not (float(min_days_to_expiry) <= rem_days <= float(max_days_to_expiry)):
        return False, rem_days, 0.0

    liq = to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0)
    if liq < float(min_liquidity_usd):
        return False, rem_days, 0.0

    prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
    if len(prices) < 2 or not (0.15 <= prices[0] <= 0.85):
        return False, rem_days, 0.0

    max_sp_cents = to_float(mk.get("rewardsMaxSpread"), 0.0)
    min_sz = to_float(mk.get("rewardsMinSize"), 0.0)
    if not 0.5 < max_sp_cents < math.inf or not 0 < min_sz < math.inf:
        return False, rem_days, 0.0
    return True, rem_days, _extract_daily_lp_reward_usd(mk, now)


def compute_slow_lp_quote(
    *,
    market_bid: float,
    market_ask: float,
    rewards_max_spread_cents: float = 3.5,
    inventory_shares: float = 0.0,
    max_inventory_shares: float = 100.0,
    tick_size: float = 0.01,
) -> dict[str, Any]:
    """计算慢速事件盘双边 Post-Only 0 费率挂单与官方二次方 LP 积分率。"""
    mb = float(market_bid)
    ma = float(market_ask)
    tk = max(0.0001, min(0.05, float(tick_size)))
    if not (0.05 <= mb < ma <= 0.95):
        return {
            "bid_active": False,
            "ask_active": False,
            "bid_price": None,
            "ask_price": None,
            "mid_price": round(0.5 * (mb + ma), 4) if (mb > 0 and ma > 0) else 0.5,
            "lp_score_norm": 0.0,
            "reason": "INVALID_SPREAD",
        }

    mid = 0.5 * (mb + ma)
    v_prob = max(0.01, min(0.08, float(rewards_max_spread_cents) / 100.0))
    # Logit 空间强化库存偏斜（0.16）：单边吃货后更快压低/抬高报价主动去库存，杜绝逆势死接飞刀
    q_norm = max(-1.0, min(1.0, float(inventory_shares) / max(1.0, float(max_inventory_shares))))
    r_prob = _sigmoid(_logit(mid) - q_norm * 0.16)

    # 防毒流退档半价差：退后至 0.65*v 与 (mkt_half + tick) 的较大值并严格保底在 v 带宽内，
    # 既保住官方二次方 LP 得分，又大幅拉开与知情扫单的逆向选择距离
    mkt_half = 0.5 * (ma - mb)
    safe_band_cap = max(tk, v_prob - tk) if v_prob > tk else v_prob * 0.5
    target_half = min(safe_band_cap, max(mkt_half + tk, v_prob * 0.65))
    if target_half < mkt_half:
        target_half = mkt_half
    raw_bid = min(r_prob - target_half, ma - tk)
    raw_ask = max(r_prob + target_half, mb + tk)

    bid_px = _round_to_tick(raw_bid, tk, mode="down")
    ask_px = _round_to_tick(raw_ask, tk, mode="up")
    if bid_px >= ask_px:
        bid_px = _round_to_tick(max(tk, ma - tk), tk, mode="down")
        ask_px = _round_to_tick(min(1.0 - tk, mb + tk), tk, mode="up")

    bid_active = bool(0.05 <= bid_px < ma and inventory_shares < max_inventory_shares)
    ask_active = bool(mb < ask_px <= 0.95 and inventory_shares > -max_inventory_shares)

    # 计算 Polymarket 官方二次方得分率 S_norm = ((v - s) / v)^2
    s_bid = max(0.0, mid - bid_px)
    s_ask = max(0.0, ask_px - mid)
    score_bid = ((v_prob - s_bid) / v_prob) ** 2 if (bid_active and s_bid < v_prob) else 0.0
    score_ask = ((v_prob - s_ask) / v_prob) ** 2 if (ask_active and s_ask < v_prob) else 0.0
    # 双边同时在榜才享全额二次方得分（单边按官方规则降权为 1/3）
    if bid_active and ask_active and score_bid > 0 and score_ask > 0:
        lp_score_norm = 0.5 * (score_bid + score_ask)
    else:
        lp_score_norm = max(score_bid, score_ask) / 3.0

    return {
        "bid_active": bid_active,
        "ask_active": ask_active,
        "bid_price": bid_px if bid_active else None,
        "ask_price": ask_px if ask_active else None,
        "mid_price": round(mid, 4),
        "tick_size": tk,
        "spread_cents": round((ask_px - bid_px) * 100.0, 2) if (bid_active and ask_active) else None,
        "lp_score_norm": round(lp_score_norm, 4),
        "reason": "TWO_SIDED_LP_ACTIVE" if (bid_active and ask_active) else "SINGLE_SIDED_REDUCE",
    }


def _default_slow_lp_state(now_iso: str = "") -> dict[str, Any]:
    return {
        "schema_version": 1,
        "venue": "polymarket",
        "execution_mode": "paper",
        "shadow_estimate_only": True,
        "updated_utc": now_iso,
        "cycles": 0,
        "total_fills": 0,
        "buy_fills": 0,
        "sell_fills": 0,
        "total_volume_usd": 0.0,
        "pure_spread_pnl_usd": 0.0,
        "lp_rewards_accrued_usd": 0.0,
        "total_pnl_usd": 0.0,
        "active_quotes": [],
        "positions": {},  # market_id -> {question, shares, cash_usd, last_mid, last_quote, ...}
        "recent_fills": [],
    }


def load_slow_lp_state(state_path: Path | None = None) -> dict[str, Any]:
    p = state_path or PREDICTION_SLOW_LP_STATE_PATH
    data = safe_read_json(p)
    if isinstance(data, dict) and data.get("schema_version") == 1:
        return data
    return _default_slow_lp_state()


def reset_slow_lp_state(state_path: Path | None = None, *, now: datetime | None = None) -> dict[str, Any]:
    p = state_path or PREDICTION_SLOW_LP_STATE_PATH
    ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
    fresh = _default_slow_lp_state(ts)
    p.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(p.with_suffix(".lock")):
        atomic_write_json(p, fresh)
    return fresh


def _lp_summary(state: dict, fills: int, *, ok: bool = True) -> dict:
    active_quotes = state["active_quotes"]
    return {
        "ok": ok,
        "venue": state["venue"],
        "execution_mode": state["execution_mode"],
        "offline": state.get("offline"),
        "shadow_estimate_only": True,
        "updated_utc": state["updated_utc"],
        "cycles": state["cycles"],
        "active_markets_count": len(active_quotes),
        "two_sided_count": sum(1 for q in active_quotes if q.get("bid_active") and q.get("ask_active")),
        "fills_this_cycle": fills,
        "inventory_count": sum(bool(float(p.get("shares") or 0)) for p in state["positions"].values()),
        "inventory_notional_usd": state.get("inventory_notional_usd", 0.0),
        "total_fills": state["total_fills"],
        "total_volume_usd": state["total_volume_usd"],
        "pure_spread_pnl_usd": state["pure_spread_pnl_usd"],
        "lp_rewards_accrued_usd": state["lp_rewards_accrued_usd"],
        "total_pnl_usd": state["total_pnl_usd"],
        "markout_summary": state.get("markout_summary") or {},
        "active_quotes": active_quotes,
        "recent_fills": state.get("recent_fills") or [],
    }


def step_slow_lp_paper_engine(
    *,
    max_markets: int = 6,
    quote_notional_usd: float = 25.0,
    max_inventory_usd: float = 75.0,
    client: PolymarketClient | None = None,
    raw_markets_override: list[dict[str, Any]] | None = None,
    clob_books_override: dict[str, dict[str, Any]] | None = None,
    state_path: Path | None = None,
    persist: bool = True,
    write_guard: Callable[[], ContextManager[Callable[[], None] | None]] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一轮慢速事件盘 LP 双边做市模拟闭环（严格 lag>=1 因果被动撮合 + 官方 LP 奖励分项核算）。"""
    if now is not None and now.utcoffset() is None:
        raise ValueError("决策时间缺少时区")
    if (any(type(v) not in (int, float) or not math.isfinite(v) for v in (quote_notional_usd, max_inventory_usd))
            or quote_notional_usd <= 0 or max_inventory_usd < 0):
        raise ValueError("模拟报价与库存额度无效")
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    offline = raw_markets_override is not None and clob_books_override is not None
    pclient = client or PolymarketClient(timeout=10.0)
    sp = state_path or PREDICTION_SLOW_LP_STATE_PATH

    # 1) 拉取高活跃市场并严选低毒流慢盘
    raw_markets: list[dict[str, Any]] = []
    if raw_markets_override is not None:
        raw_markets = list(raw_markets_override)
    else:
        qs = urllib.parse.urlencode({
            "active": "true",
            "closed": "false",
            "order": "volume24hr",
            "ascending": "false",
            "limit": 100,
        })
        try:
            raw_res = pclient._transport("GET", f"{pclient.gamma_url}/markets?{qs}", {}, None, min(pclient.timeout, 10.0))
            decoded = decode_transport_result(raw_res, "Polymarket Slow LP Markets")
            if isinstance(decoded, list):
                raw_markets = decoded
        except Exception:  # noqa: BLE001
            raw_markets = []

    candidates: list[dict[str, Any]] = []
    for mk in raw_markets:
        ok, rem_days, daily_rew = is_slow_low_toxicity_market(mk, now=ref_now)
        if not ok:
            continue
        mid_id = str(mk.get("id") or mk.get("conditionId") or "").strip()
        condition = mk.get("conditionId", "")
        tokens = _parse_json_list(mk.get("clobTokenIds"))
        outcomes = _parse_json_list(mk.get("outcomes"))
        if (not mid_id or not isinstance(condition, str) or condition != condition.strip()
                or not (condition or offline) or len(tokens) != 2
                or any(type(t) not in (str, int) or not str(t).strip() for t in tokens)
                or not offline and (mk.get("active") is not True or mk.get("acceptingOrders") is not True)
                or ((not offline or "outcomes" in mk) and outcomes != ["Yes", "No"])):
            continue
        toks = [str(t).strip() for t in tokens]
        if toks[0] == toks[1]:
            continue
        liq = to_float(mk.get("liquidityNum", mk.get("liquidity")), 20_000.0)
        max_sp_c = to_float(mk.get("rewardsMaxSpread"), 3.5)
        min_sz = to_float(mk.get("rewardsMinSize"), 50.0)
        mk_tick = _extract_tick_size(mk, None)
        yield_density = (daily_rew if daily_rew > 0 else 10.0) / max(15_000.0, liq)
        candidates.append({
            "market_id": mid_id,
            "question": str(mk.get("question") or "").strip(),
            "end_date": mk["endDate"],
            "expiry_days": round(rem_days, 1),
            "liquidity_usd": round(liq, 2),
            "volume24hr": round(to_float(mk.get("volume24hr"), 0.0), 2),
            "rewards_daily_usd": daily_rew,
            "rewards_max_spread_cents": round(max_sp_c, 2),
            "rewards_min_size": round(min_sz, 1),
            "tick_size": mk_tick,
            "raw_market": mk,
            "condition_id": condition,
            "clob_token_yes": toks[0],
            "clob_token_no": toks[1],
            "yield_density": yield_density,
        })

    # 同一场或同一份深度不得被重复计入。
    ids = Counter(c["market_id"] for c in candidates)
    conditions = Counter(c["condition_id"] for c in candidates if c["condition_id"])
    assets = Counter(t for c in candidates for t in (c["clob_token_yes"], c["clob_token_no"]))
    candidates = [c for c in candidates if ids[c["market_id"]] == 1 and conditions[c["condition_id"]] <= 1
                  and assets[c["clob_token_yes"]] == assets[c["clob_token_no"]] == 1]
    candidates.sort(key=lambda x: (-float(x["yield_density"]), -float(x["liquidity_usd"])))

    sp.parent.mkdir(parents=True, exist_ok=True)
    lock_ctx = FileLock(sp.with_suffix(".lock")) if persist else None
    if lock_ctx is not None:
        lock_ctx.__enter__()
    try:
        state = load_slow_lp_state(sp)
        prev_ts = _parse_iso_utc(state.get("updated_utc"))
        if (state.get("cycles") and (prev_ts is None or state.get("offline") is not offline)
                or state.get("venue") != "polymarket" or state.get("execution_mode") != "paper"
                or state.get("shadow_estimate_only") is not True
                or prev_ts is not None and now is not None and ref_now <= prev_ts):
            return _lp_summary(_default_slow_lp_state(), 0, ok=False)
        state["offline"] = offline
        positions: dict[str, dict[str, Any]] = dict(state.get("positions") or {})
        cap_n = max(1, int(max_markets))
        healthy_cands = [
            c for c in candidates
            if not bool((positions.get(c["market_id"]) or {}).get("toxic_blacklisted"))
        ]
        blacklisted_cands = [
            c for c in candidates
            if bool((positions.get(c["market_id"]) or {}).get("toxic_blacklisted"))
        ]
        selected = healthy_cands[:cap_n]

        # 当期仍可确认场次的持仓才能盯市。保留失去来源的历史记录，停止使用其挂单。
        watched = {c["market_id"]: c for c in candidates if c["market_id"] in positions}
        watched.update({c["market_id"]: c for c in selected + blacklisted_cands[:cap_n]})

        clob_books: dict[str, dict[str, Any]] = dict(clob_books_override or {})
        if clob_books_override is None and watched:
            try:
                tokens = [c["clob_token_yes"] for c in watched.values()]
                clob_books = pclient.fetch_clob_books_batch(tokens, max_workers=6, per_req_timeout=2.5)
            except Exception:  # noqa: BLE001
                clob_books = {}

        # 正常运行在接收盘口后才作决策。回放时固定调用方指定的时刻。
        if now is None:
            ref_now = datetime.now(timezone.utc)
        ts_iso = ref_now.isoformat()
        if prev_ts is not None and ref_now <= prev_ts:
            return _lp_summary(_default_slow_lp_state(), 0, ok=False)
        dt_sec = min(600.0, (ref_now - prev_ts).total_seconds()) if prev_ts is not None else 0.0
        visible = {}
        for mid, c in watched.items():
            pos = positions.get(mid, {})
            if any(pos.get(key, c[key]) != c[key] for key in ("market_id", "condition_id", "clob_token_yes", "clob_token_no")):
                continue
            token = c["clob_token_yes"]
            book = _visible_lp_book(clob_books.get(token), token, c["condition_id"], ref_now, offline=offline)
            if book and (prev_ts is None or book["book_ts"] > prev_ts.timestamp()):
                visible[mid] = book

        # 各市场共用库存额度。暂时失去报价的持仓按每份一美元占用，不能释放可用额度。
        occupied = {}
        for mid, pos in positions.items():
            bk = visible.get(mid)
            mark = (bk["best_bid"] + bk["best_ask"]) / 2 if bk else 1.0
            occupied[mid] = abs(float(pos.get("shares") or 0)) * mark

        def _share_limit(market_id: str, price: float) -> float:
            other = math.fsum(usd for key, usd in occupied.items() if key != market_id)
            return math.floor(max(0.0, max_inventory_usd - other) / price * 100) / 100

        fills_now: list[dict[str, Any]] = []
        rewards_delta = 0.0
        markout_1m_all: list[float] = []
        markout_5m_all: list[float] = []
        markout_1h_all: list[float] = []

        # 2) 严格因果撮合 (lag >= 1)：仅检查上一轮静置挂单是否被本轮真实 CLOB 盘口穿透
        def _collect_existing_markouts(mk_list: list[Any]) -> None:
            for mo in mk_list:
                if not isinstance(mo, dict):
                    continue
                if mo.get("markout_1m_cents") is not None:
                    markout_1m_all.append(float(mo["markout_1m_cents"]))
                if mo.get("markout_5m_cents") is not None:
                    markout_5m_all.append(float(mo["markout_5m_cents"]))
                if mo.get("markout_1h_cents") is not None:
                    markout_1h_all.append(float(mo["markout_1h_cents"]))

        for mid_k, p_rec in positions.items():
            bk = visible.get(mid_k)
            prev_q = p_rec.get("resting_quote")
            p_rec["resting_quote"] = None
            pending_mk = list(p_rec.get("pending_markouts") or [])
            if bk is None:
                _collect_existing_markouts(pending_mk)
                continue
            cur_bid, cur_ask = bk["best_bid"], bk["best_ask"]
            cur_mid = 0.5 * (cur_bid + cur_ask)

            # 2a) 回填已有成交的 1m / 5m / 1h 方向性 Markout（单位 cents，负值代表被知情毒流逆向收割）
            for mo in pending_mk:
                if not isinstance(mo, dict):
                    continue
                fdt = _parse_iso_utc(mo.get("fill_utc"))
                if fdt is None:
                    continue
                age_s = bk["book_ts"] - fdt.timestamp()
                sgn = 1.0 if "BUY" in str(mo.get("side") or "").upper() else -1.0
                fpx = float(mo.get("fill_price") or cur_mid)
                diff_c = round(sgn * (cur_mid - fpx) * 100.0, 2)
                # 只接受目标时点后一个常规轮询周期内的首个盘口，错过窗口则保留缺测。
                for label, horizon in (("1m", 60), ("5m", 300), ("1h", 3600)):
                    if not mo.get(f"done_{label}") and age_s >= horizon:
                        if age_s <= horizon + 60:
                            mo[f"markout_{label}_cents"] = diff_c
                        mo[f"done_{label}"] = True
            _collect_existing_markouts(pending_mk)
            m5_vals = [float(x["markout_5m_cents"]) for x in pending_mk if isinstance(x, dict) and x.get("markout_5m_cents") is not None]
            p_rec["markout_5m_samples"] = len(m5_vals)
            p_rec["avg_markout_5m_cents"] = round(sum(m5_vals) / len(m5_vals), 2) if m5_vals else None
            if len(m5_vals) >= 3 and (sum(m5_vals) / len(m5_vals)) <= -1.5:
                p_rec["toxic_blacklisted"] = True
            p_rec["pending_markouts"] = pending_mk[-60:]

            prev_mid = to_float(p_rec.get("last_mid"), cur_mid)
            if (not bool(p_rec.get("toxic_blacklisted"))) and abs(cur_mid - prev_mid) >= 0.025:
                # 突发信息流跳价熔断（>=2.5¢）：进入冷静期暂停新挂单，避免被连续逆向扫盘
                cd_sec = max(120.0, dt_sec * 1.5)
                p_rec["toxic_cooldown_until"] = (ref_now + timedelta(seconds=cd_sec)).isoformat(timespec="seconds")
            p_rec["last_mid"] = round(cur_mid, 4)

            # 上轮须有同源挂单凭据。历史无凭据订单到此失效，不回填成交或奖励。
            if (not isinstance(prev_q, dict) or prev_ts is None
                    or prev_q.get("posted_utc") != state["updated_utc"]
                    or prev_q.get("offline") is not offline
                    or prev_q.get("token_id") != p_rec.get("clob_token_yes")
                    or prev_q.get("market") != p_rec.get("condition_id")
                    or any(type(prev_q.get(k)) not in (int, float) for k in ("book_ts", "book_received_ts"))
                    or not 0 < prev_q["book_ts"] <= prev_q["book_received_ts"] <= prev_ts.timestamp()):
                continue
            q_shares = float(prev_q.get("quote_shares") or 0.0)
            max_inv_sh = min(float(prev_q.get("max_inv_shares") or 0), _share_limit(mid_k, cur_mid))
            inv = float(p_rec.get("shares") or 0.0)
            cash = float(p_rec.get("cash_usd") or 0.0)

            # 未穿透或穿透深度不足时不假定整笔成交。
            if (
                prev_q.get("bid_active")
                and prev_q.get("bid_price") is not None
                and q_shares > 0.0
                and _crossed_depth(bk["asks"], float(prev_q["bid_price"]), buy=True) >= Decimal(str(q_shares))
                and (abs(inv + q_shares) <= max_inv_sh or -inv >= q_shares)
            ):
                fill_px = float(prev_q["bid_price"])
                inv += q_shares
                cash -= q_shares * fill_px
                vol = round(q_shares * fill_px, 2)
                state["total_fills"] = int(state.get("total_fills") or 0) + 1
                state["buy_fills"] = int(state.get("buy_fills") or 0) + 1
                state["total_volume_usd"] = round(float(state.get("total_volume_usd") or 0.0) + vol, 2)
                fills_now.append({
                    "ts_utc": ts_iso,
                    "market_id": mid_k,
                    "question": str(p_rec.get("question") or mid_k)[:80],
                    "side": "BUY_MAKER",
                    "price": fill_px,
                    "shares": round(q_shares, 2),
                    "notional_usd": vol,
                })
                pending_mk.append({
                    "fill_utc": ts_iso,
                    "side": "BUY_MAKER",
                    "fill_price": fill_px,
                    "shares": round(q_shares, 2),
                    "done_1m": False,
                    "done_5m": False,
                    "done_1h": False,
                })

            if (
                prev_q.get("ask_active")
                and prev_q.get("ask_price") is not None
                and q_shares > 0.0
                and _crossed_depth(bk["bids"], float(prev_q["ask_price"]), buy=False) >= Decimal(str(q_shares))
                and (abs(inv - q_shares) <= max_inv_sh or inv >= q_shares)
            ):
                fill_px = float(prev_q["ask_price"])
                inv -= q_shares
                cash += q_shares * fill_px
                vol = round(q_shares * fill_px, 2)
                state["total_fills"] = int(state.get("total_fills") or 0) + 1
                state["sell_fills"] = int(state.get("sell_fills") or 0) + 1
                state["total_volume_usd"] = round(float(state.get("total_volume_usd") or 0.0) + vol, 2)
                fills_now.append({
                    "ts_utc": ts_iso,
                    "market_id": mid_k,
                    "question": str(p_rec.get("question") or mid_k)[:80],
                    "side": "SELL_MAKER",
                    "price": fill_px,
                    "shares": round(q_shares, 2),
                    "notional_usd": vol,
                })
                pending_mk.append({
                    "fill_utc": ts_iso,
                    "side": "SELL_MAKER",
                    "fill_price": fill_px,
                    "shares": round(q_shares, 2),
                    "done_1m": False,
                    "done_5m": False,
                    "done_1h": False,
                })

            p_rec["pending_markouts"] = pending_mk[-60:]
            p_rec["shares"] = round(inv, 4)
            p_rec["cash_usd"] = round(cash, 4)
            occupied[mid_k] = abs(inv) * cur_mid

            # 官方二次方 LP 奖励保守核算（强制校验 rewards_min_size：quote_shares < rewards_min_size 时模拟奖励恒为 0.0）
            daily_pool = min(float(p_rec.get("rewards_daily_usd") or 0.0), watched[mid_k]["rewards_daily_usd"])
            v_prob = max(0.01, float(p_rec.get("rewards_max_spread_cents") or 3.5) / 100.0)
            min_rew_size = float(prev_q.get("rewards_min_size") or p_rec.get("rewards_min_size") or 0.0)
            meets_min_size = bool(q_shares >= min_rew_size - 1e-9) if min_rew_size > 0.0 else True
            if daily_pool > 0.0 and meets_min_size and (prev_q.get("bid_active") or prev_q.get("ask_active")):
                s_b = max(0.0, cur_mid - float(prev_q["bid_price"])) if (prev_q.get("bid_active") and prev_q.get("bid_price") is not None) else 9.0
                s_a = max(0.0, float(prev_q["ask_price"]) - cur_mid) if (prev_q.get("ask_active") and prev_q.get("ask_price") is not None) else 9.0
                sc_b = ((v_prob - s_b) / v_prob) ** 2 if s_b < v_prob else 0.0
                sc_a = ((v_prob - s_a) / v_prob) ** 2 if s_a < v_prob else 0.0
                sc_norm = (0.5 * (sc_b + sc_a)) if (sc_b > 0.0 and sc_a > 0.0) else (max(sc_b, sc_a) / 3.0)
                if sc_norm > 0.0:
                    our_depth = max(10.0, 2.0 * q_shares * cur_mid)
                    liq_pool = max(15_000.0, float(p_rec.get("liquidity_usd") or 50_000.0))
                    pool_share = min(0.05, our_depth / liq_pool)
                    rewards_delta += daily_pool * (dt_sec / 86400.0) * pool_share * sc_norm

        # 3) 为本轮严选慢盘生成最新双边 Post-Only 挂单（仅用于下一轮滞后撮合）
        active_quotes: list[dict[str, Any]] = []
        selected_ids = {c["market_id"] for c in selected}

        for c in selected + blacklisted_cands[:cap_n]:
            mid_id = c["market_id"]
            bk = visible.get(mid_id)
            if bk is None:
                continue
            m_bid, m_ask = bk["best_bid"], bk["best_ask"]
            if not (0.05 <= m_bid < m_ask <= 0.95):
                continue
            mid_px = 0.5 * (m_bid + m_ask)
            eff_tick = _extract_tick_size(c.get("raw_market"), clob_books[c["clob_token_yes"]])
            inv = float(positions.get(mid_id, {}).get("shares") or 0)
            max_inv_sh = _share_limit(mid_id, mid_px)
            q_shares = min(round(quote_notional_usd / max(0.15, mid_px), 2), max(max_inv_sh, abs(inv)))
            if q_shares <= 0:
                continue
            rewards_eligible = bool(q_shares >= float(c["rewards_min_size"]) - 1e-9)

            p_rec = positions.setdefault(
                mid_id,
                {
                    "market_id": mid_id,
                    "question": c["question"],
                    "clob_token_yes": c["clob_token_yes"],
                    "end_date": c["end_date"],
                    "shares": 0.0,
                    "cash_usd": 0.0,
                    "last_mid": round(mid_px, 4),
                    "rewards_daily_usd": c["rewards_daily_usd"],
                    "rewards_max_spread_cents": c["rewards_max_spread_cents"],
                    "rewards_min_size": c["rewards_min_size"],
                    "tick_size": eff_tick,
                    "liquidity_usd": c["liquidity_usd"],
                    "resting_quote": None,
                },
            )
            p_rec["last_mid"] = round(mid_px, 4)
            p_rec["clob_token_no"] = c["clob_token_no"]
            p_rec["condition_id"] = c["condition_id"]
            p_rec["rewards_daily_usd"] = c["rewards_daily_usd"]
            p_rec["rewards_max_spread_cents"] = c["rewards_max_spread_cents"]
            p_rec["rewards_min_size"] = c["rewards_min_size"]
            p_rec["tick_size"] = eff_tick
            p_rec["liquidity_usd"] = c["liquidity_usd"]

            cd_until = _parse_iso_utc(p_rec.get("toxic_cooldown_until"))
            if cd_until is not None and ref_now >= cd_until:
                p_rec.pop("toxic_cooldown_until", None)
                cd_until = None
            if bool(p_rec.get("toxic_blacklisted")) or (cd_until is not None and ref_now < cd_until):
                p_rec["resting_quote"] = None
                active_quotes.append({
                    "market_id": mid_id,
                    "question": c["question"][:90],
                    "expiry_days": c["expiry_days"],
                    "liquidity_usd": c["liquidity_usd"],
                    "rewards_daily_usd": c["rewards_daily_usd"],
                    "rewards_max_spread_cents": c["rewards_max_spread_cents"],
                    "rewards_min_size": c["rewards_min_size"],
                    "rewards_eligible": False,
                    "tick_size": eff_tick,
                    "shadow_estimate_only": True,
                    "market_bid": round(m_bid, 4),
                    "market_ask": round(m_ask, 4),
                    "inventory_shares": round(float(p_rec.get("shares") or 0.0), 2),
                    "bid_active": False,
                    "ask_active": False,
                    "bid_price": None,
                    "ask_price": None,
                    "mid_price": round(mid_px, 4),
                    "lp_score_norm": 0.0,
                    "reason": "TOXIC_MARKOUT_BLACKLIST" if bool(p_rec.get("toxic_blacklisted")) else "TOXIC_JUMP_COOLDOWN",
                })
                continue

            q = compute_slow_lp_quote(
                market_bid=m_bid,
                market_ask=m_ask,
                rewards_max_spread_cents=c["rewards_max_spread_cents"],
                inventory_shares=float(p_rec.get("shares") or 0.0),
                max_inventory_shares=max_inv_sh,
                tick_size=eff_tick,
            )
            # 预留本轮每个市场较重的一侧，成交前仍按最新额度和价格复核。
            reserved = abs(inv)
            for side, target in (("bid", inv + q_shares), ("ask", inv - q_shares)):
                if not q[f"{side}_active"]:
                    continue
                if abs(target) > max_inv_sh and abs(target) >= abs(inv):
                    q[f"{side}_active"] = False
                    q[f"{side}_price"] = None
                    q["reason"] = "SINGLE_SIDED_REDUCE"
                else:
                    reserved = max(reserved, abs(target))
            occupied[mid_id] = reserved * mid_px
            resting = {
                **q,
                "quote_shares": q_shares,
                "max_inv_shares": max_inv_sh,
                "rewards_min_size": c["rewards_min_size"],
                "rewards_eligible": rewards_eligible,
                "tick_size": eff_tick,
                "posted_utc": ts_iso,
                "offline": offline,
                "market": c["condition_id"],
                "token_id": c["clob_token_yes"],
                "book_ts": bk["book_ts"],
                "book_received_ts": bk["book_received_ts"],
            }
            p_rec["resting_quote"] = resting
            active_quotes.append({
                "market_id": mid_id,
                "question": c["question"][:90],
                "expiry_days": c["expiry_days"],
                "liquidity_usd": c["liquidity_usd"],
                "rewards_daily_usd": c["rewards_daily_usd"],
                "rewards_max_spread_cents": c["rewards_max_spread_cents"],
                "rewards_min_size": c["rewards_min_size"],
                "rewards_eligible": rewards_eligible,
                "shadow_estimate_only": True,
                "market_bid": round(m_bid, 4),
                "market_ask": round(m_ask, 4),
                "inventory_shares": round(float(p_rec.get("shares") or 0.0), 2),
                "quote_shares": q_shares,
                **q,
            })

        # 4) 清理已过期且空仓非黑名单的僵尸记录，并汇总全盘纯点差盈亏与保守 LP 奖励
        stale_keys: list[str] = []
        for mid_k, p_rec in positions.items():
            if mid_k in selected_ids or bool(p_rec.get("toxic_blacklisted")):
                continue
            if abs(float(p_rec.get("shares") or 0.0)) >= 1e-6:
                continue
            has_open_mk = any(
                isinstance(mo, dict) and not (mo.get("done_5m") and mo.get("done_1h"))
                for mo in (p_rec.get("pending_markouts") or [])
            )
            ed = _parse_iso_utc(p_rec.get("end_date"))
            if (ed is not None and ref_now > ed) and (not has_open_mk):
                stale_keys.append(mid_k)
        # 清理的是空仓记录，已平仓的模拟现金损益跨轮累计且只结转一次。
        pure_pnl = float(state.get("retired_cash_usd") or 0)
        for sk in stale_keys:
            pure_pnl += float(positions.pop(sk).get("cash_usd") or 0)
        state["retired_cash_usd"] = round(pure_pnl, 4)
        for p_rec in positions.values():
            pure_pnl += float(p_rec.get("cash_usd") or 0.0) + float(p_rec.get("shares") or 0.0) * float(p_rec.get("last_mid") or 0.5)

        state["shadow_estimate_only"] = True
        state["cycles"] = int(state.get("cycles") or 0) + 1
        state["updated_utc"] = ts_iso
        state["pure_spread_pnl_usd"] = round(pure_pnl, 4)
        state["lp_rewards_accrued_usd"] = round(float(state.get("lp_rewards_accrued_usd") or 0.0) + rewards_delta, 6)
        blacklisted_cnt = sum(1 for pr in positions.values() if isinstance(pr, dict) and bool(pr.get("toxic_blacklisted")))
        markout_summary = {
            "samples_1m": len(markout_1m_all),
            "avg_1m_cents": round(sum(markout_1m_all) / len(markout_1m_all), 2) if markout_1m_all else None,
            "samples_5m": len(markout_5m_all),
            "avg_5m_cents": round(sum(markout_5m_all) / len(markout_5m_all), 2) if markout_5m_all else None,
            "samples_1h": len(markout_1h_all),
            "avg_1h_cents": round(sum(markout_1h_all) / len(markout_1h_all), 2) if markout_1h_all else None,
            "blacklisted_count": blacklisted_cnt,
        }
        state["markout_summary"] = markout_summary
        state["inventory_notional_usd"] = round(
            sum(abs(float(pr.get("shares") or 0.0)) * float(pr.get("last_mid") or 0.5) for pr in positions.values()),
            2,
        )
        state["total_pnl_usd"] = round(state["pure_spread_pnl_usd"] + state["lp_rewards_accrued_usd"], 4)
        state["active_quotes"] = active_quotes
        state["positions"] = positions
        if fills_now:
            rec_fills = list(state.get("recent_fills") or [])
            rec_fills = (fills_now + rec_fills)[:40]
            state["recent_fills"] = rec_fills

        if persist:
            if write_guard is None:
                atomic_write_json(sp, state)
            else:
                with write_guard() as check:
                    atomic_write_json(sp, state, before_replace=check)

        return _lp_summary(state, len(fills_now))
    finally:
        if lock_ctx is not None:
            lock_ctx.__exit__(None, None, None)
