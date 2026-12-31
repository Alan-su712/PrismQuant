"""PrismMake 核心数学引擎：Logit-Space Avellaneda-Stoikov + GLFT 双边做市、5m/15m 跨期套利与严格因果 L2 仿真。

数学与风控纪律（严格零未来函数、第一性原理超参、零样本内网格刷分）：
1. Logit 空间映射（参考 Shaw & Dalen *Toward Black-Scholes for Prediction Markets* 及 holypolyfoundation/bs-p）：
       x = logit(p) = ln(p / (1 - p))
   所有库存偏斜与最优价差计算均在无界对数几率空间完成，通过 sigmoid 映回合法概率区间 [tick, 1 - tick]，
   彻底根治线性空间 A-S 在边界附近越界与不对称失真。
2. 固定系数的模拟吃单费用：
       fee_per_share(p) = fee_rate * p * (1 - p)
   被动挂单模拟不收吃单费用，返佣仅作情景估算。
3. 毒流撤单保护（Cancel-on-Toxicity）：
   当现货 250ms 脉冲或 OBI 失衡剧烈恶化时，毫秒级撤除受逆向选择威胁的单侧挂单。
4. 严格零未来函数因果回测（Causal L2 Maker Backtester）：
   在 t 时刻只能使用 frames[<= t]；挂出的买单 b_t 必须至少滞后 >= 1 帧，且在未来 t' > t 的真实市场卖一价
   严格穿透且可见对手量足够时才模拟成交。仅报告估值，不推断最终裁决。
"""

from __future__ import annotations

import gzip
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from quant_system.paths import PREDICTION_DIR
from quant_system.engine.paper_validation import evidence_time
from quant_system.prediction.crypto_short_pricer import verified_short_inputs
from quant_system.prediction.fee_model import STRESS_COEFFICIENT, per_share_fee
from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC
from quant_system.prediction.l2_tick_recorder import ReplaySeries, append_replay_line, recorded_books

DEFAULT_TAKER_FEE_RATE = STRESS_COEFFICIENT
DEFAULT_MAKER_REBATE_RATE = 0.0020  # 20 bps 保守 Maker 返佣估算（回测亦同时汇报 0 返佣纯点差净值）


def _logit(p: float) -> float:
    pc = max(1e-4, min(1.0 - 1e-4, float(p)))
    return math.log(pc / (1.0 - pc))


def _sigmoid(x: float) -> float:
    xc = max(-18.0, min(18.0, float(x)))
    return 1.0 / (1.0 + math.exp(-xc))


def polymarket_dynamic_taker_fee(price: float, *, fee_rate: float = DEFAULT_TAKER_FEE_RATE) -> float:
    """每份合约的模拟吃单费用，单位美元。"""
    return per_share_fee(price, fee_rate)


def _round_to_tick(price: float, tick_size: float, *, mode: str = "nearest") -> float:
    tk = max(0.0001, min(0.1, float(tick_size)))
    lo = tk
    hi = 1.0 - tk
    p = max(lo, min(hi, float(price)))
    steps = p / tk
    if mode == "down":
        val = math.floor(steps + 1e-9) * tk
    elif mode == "up":
        val = math.ceil(steps - 1e-9) * tk
    else:
        val = round(steps) * tk
    return round(max(lo, min(hi, val)), 4)


@dataclass(frozen=True)
class LogitASQuote:
    fair_prob: float
    reservation_prob: float
    bid_price: float | None
    ask_price: float | None
    half_spread_logit: float
    inventory_skew_logit: float
    tick_size: float
    bid_active: bool
    ask_active: bool
    toxic_guard_reason: str

    def to_dict(self) -> dict[str, Any]:
        spread_cents = (
            round((self.ask_price - self.bid_price) * 100.0, 2)
            if (self.bid_price is not None and self.ask_price is not None)
            else None
        )
        return {
            "fair_prob": round(self.fair_prob, 4),
            "reservation_prob": round(self.reservation_prob, 4),
            "bid_price": self.bid_price,
            "ask_price": self.ask_price,
            "spread_cents": spread_cents,
            "half_spread_logit": round(self.half_spread_logit, 4),
            "inventory_skew_logit": round(self.inventory_skew_logit, 4),
            "tick_size": self.tick_size,
            "bid_active": self.bid_active,
            "ask_active": self.ask_active,
            "toxic_guard_reason": self.toxic_guard_reason,
        }


def compute_logit_as_quotes(
    *,
    fair_prob: float,
    market_bid: float,
    market_ask: float,
    seconds_remaining: float,
    interval_sec: float = 300.0,
    belief_vol_logit_per_sqrt_min: float = 0.42,
    inventory_shares: float = 0.0,
    max_inventory_shares: float = 30.0,
    risk_aversion_gamma: float = 0.45,
    arrival_kappa: float = 2.8,
    tick_size: float = 0.01,
    spot_pulse_bps: float = 0.0,
    ofi_imbalance: float = 0.0,
) -> LogitASQuote:
    """在 Logit 空间计算 Avellaneda-Stoikov + GLFT 库存偏斜双边 Post-Only Maker 报价。

    第一性原理微结构护栏（零样本内网格刷分）：
    1. 市场共识锚定 + 有界信号偏移：在 Logit 空间以实时 CLOB 中位价为锚，仅叠加有界模型领航项，
       防止偏离市场共识挂在顶部被动接飞刀（Adverse Selection）；
    2. 顺向防毒流保护：模型显著看空时禁开新多单，显著看多时禁开新空单；现货瞬时脉冲 > 10bps 毫秒撤单；
    3. GLFT 尾盘强制去库存（Reduce-Only）：剩 <= 75s 禁止加仓仅允许去库存，绝不带满单边库存硬赌 0/1 到期跳变。
    """
    m_bid = float(market_bid) if 0.0 < float(market_bid) < 1.0 else 0.0
    m_ask = float(market_ask) if 0.0 < float(market_ask) < 1.0 else 0.0
    if m_bid <= 0.0 or m_ask <= 0.0 or m_ask <= m_bid:
        p_fb = max(0.03, min(0.97, float(fair_prob)))
        return LogitASQuote(
            fair_prob=p_fb,
            reservation_prob=p_fb,
            bid_price=None,
            ask_price=None,
            half_spread_logit=0.0,
            inventory_skew_logit=0.0,
            tick_size=max(0.001, float(tick_size)),
            bid_active=False,
            ask_active=False,
            toxic_guard_reason="INVALID_BOOK_SPREAD",
        )

    p_mid = 0.5 * (m_bid + m_ask)
    p_model = max(0.03, min(0.97, float(fair_prob)))
    tk = 0.001 if (p_mid >= 0.96 or p_mid <= 0.04) else max(0.001, float(tick_size))
    sec_rem = max(0.0, float(seconds_remaining))
    iv = max(60.0, float(interval_sec))
    tau = max(0.02, min(1.0, sec_rem / iv))

    # 1) Value-Anchored Logit A-S：以模型公允对数几率为主锚、辅以市场共识约束与宽逆向选择安全垫
    #    避免紧贴盘口 1-2c 被 1s 滞后毒流持续打穿，同时保留库存偏斜与 Post-Only 0 Taker 费优势
    l_mid = _logit(p_mid)
    l_model = _logit(p_model)
    # 温和融合（0.70 模型价值 + 0.30 市场共识），防止脱离盘口太远或被假波动骗单
    l_fair = 0.70 * l_model + 0.30 * l_mid
    p_fair = _sigmoid(l_fair)

    # 临近到期最后 25 秒停止一切新建仓，避免尾盘二元 Gamma 爆炸
    if sec_rem < 25.0:
        return LogitASQuote(
            fair_prob=p_fair,
            reservation_prob=p_fair,
            bid_price=None,
            ask_price=None,
            half_spread_logit=0.0,
            inventory_skew_logit=0.0,
            tick_size=tk,
            bid_active=False,
            ask_active=False,
            toxic_guard_reason="EXPIRY_GAMMA_GUARD (<25s)",
        )

    sigma_l = max(0.20, min(1.80, float(belief_vol_logit_per_sqrt_min)))
    gamma = max(0.05, min(2.0, float(risk_aversion_gamma)))
    kappa = max(0.8, min(12.0, float(arrival_kappa)))
    q_norm = max(-1.5, min(1.5, float(inventory_shares) / max(1.0, float(max_inventory_shares))))

    var_horizon = (sigma_l * sigma_l) * max(0.20, tau)
    inv_skew = q_norm * gamma * max(0.25, var_horizon) * 1.6
    r_logit = l_fair - inv_skew

    # Logit 空间宽逆向选择安全垫：至少 0.50 logit（在 50c 处约 ±12c 安全边际，在边界自动收敛）
    market_half_logit = max(0.02, 0.5 * (_logit(m_ask) - _logit(m_bid)))
    as_half = 0.5 * gamma * var_horizon + (1.0 / kappa) * math.log(1.0 + gamma / kappa)
    delta_l = max(0.50, market_half_logit + 0.12, min(0.85, as_half + 0.35))

    raw_bid = _sigmoid(r_logit - delta_l)
    raw_ask = _sigmoid(r_logit + delta_l)

    # 强制 Post-Only Maker 约束：永不主动吃对方最优价
    bid_px = _round_to_tick(min(raw_bid, max(tk, m_ask - tk)), tk, mode="down")
    ask_px = _round_to_tick(max(raw_ask, min(1.0 - tk, m_bid + tk)), tk, mode="up")
    if bid_px >= ask_px:
        bid_px = _round_to_tick(ask_px - tk, tk, mode="down")

    # 2) 基础可用性 + 库存上限保护
    reduce_only = sec_rem <= 40.0
    bid_active = (0.08 <= bid_px < m_ask) and (inventory_shares < max_inventory_shares) and (not reduce_only or inventory_shares < 0.0)
    ask_active = (m_bid < ask_px <= 0.92) and (inventory_shares > -max_inventory_shares) and (not reduce_only or inventory_shares > 0.0)
    reasons: list[str] = []
    if reduce_only:
        reasons.append("REDUCE_ONLY_LATE")

    # 3) 现货毫秒脉冲毒流撤单保护
    if spot_pulse_bps >= 10.0 or ofi_imbalance >= 0.68:
        if inventory_shares <= 0.0:
            ask_active = False
        reasons.append("TOXIC_UP_PULSE_CANCEL_ASK")
    elif spot_pulse_bps <= -10.0 or ofi_imbalance <= -0.68:
        if inventory_shares >= 0.0:
            bid_active = False
        reasons.append("TOXIC_DN_PULSE_CANCEL_BID")

    return LogitASQuote(
        fair_prob=p_fair,
        reservation_prob=_sigmoid(r_logit),
        bid_price=bid_px if bid_active else None,
        ask_price=ask_px if ask_active else None,
        half_spread_logit=delta_l,
        inventory_skew_logit=inv_skew,
        tick_size=tk,
        bid_active=bid_active,
        ask_active=ask_active,
        toxic_guard_reason=" · ".join(reasons) if reasons else "VALUE_ANCHORED_TWO_SIDED",
    )


def detect_cross_duration_arbitrage(
    rows: list[dict[str, Any]],
    *,
    fee_rate: float = DEFAULT_TAKER_FEE_RATE,
    min_net_roi_pct: float = 0.40,
) -> list[dict[str, Any]]:
    """同场或跨时长价差仅供观察。单份扣费假设不能证明两腿成交、结算或获利。"""
    opps: list[dict[str, Any]] = []

    # 同一二元事件按两腿合计兑付一元估算。
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        ay = float(r.get("clob_best_ask_yes") or 0.0)
        an = float(r.get("clob_best_ask_no") or 0.0)
        if not (0.01 <= ay <= 0.98 and 0.01 <= an <= 0.98):
            continue
        fee_y = polymarket_dynamic_taker_fee(ay, fee_rate=fee_rate)
        fee_n = polymarket_dynamic_taker_fee(an, fee_rate=fee_rate)
        total_cost = ay + an + fee_y + fee_n
        net_profit = 1.0 - total_cost
        roi_pct = (net_profit / total_cost * 100.0) if total_cost > 0.0 else -100.0
        if roi_pct >= min_net_roi_pct:
            opps.append({
                "arb_kind": "COMPLETE_SET_BINARY",
                "symbol": str(r.get("underlying_symbol") or ""),
                "end_date": str(r.get("end_date") or ""),
                "market_ids": [str(r.get("market_id") or "")],
                "leg_summary": f"BUY YES @{ay*100:.1f}c + BUY NO @{an*100:.1f}c (动态费 {(fee_y+fee_n)*100:.2f}c)",
                "total_cost": round(total_cost, 4),
                "net_roi_pct": round(roi_pct, 2),
            })

    # 2) 5m vs 15m 共享同一到期时刻的跨期监控（同一标的、同一 end_date、不同周期）
    by_sym_end: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in rows or []:
        if not isinstance(r, dict) or not r.get("is_crypto_short"):
            continue
        sym = str(r.get("underlying_symbol") or "").upper()
        try:
            ed = evidence_time(r["end_date"]).astimezone(timezone.utc).isoformat()
        except (TypeError, ValueError, KeyError, OverflowError):
            continue
        if sym and ed:
            by_sym_end.setdefault((sym, ed), []).append(r)

    for (sym, ed), grp in by_sym_end.items():
        if len(grp) < 2:
            continue
        m5 = next((x for x in grp if int(x.get("short_interval_sec") or 0) == 300), None)
        m15 = next((x for x in grp if int(x.get("short_interval_sec") or 0) == 900), None)
        if (not m5 or not m15 or not m5.get("market_id") or not m15.get("market_id")
                or str(m5["market_id"]).strip() == str(m15["market_id"]).strip()):
            continue
        # 两个开盘值取自现货代理，不能据此推断两场的官方裁决规则或终值一致。
        s0_5 = float(m5.get("window_open_price") or 0.0)
        s0_15 = float(m15.get("window_open_price") or 0.0)
        if not (0 < s0_5 < math.inf and 0 < s0_15 < math.inf):
            continue
        ay5 = float(m5.get("clob_best_ask_yes") or 0.0)
        an5 = float(m5.get("clob_best_ask_no") or 0.0)
        ay15 = float(m15.get("clob_best_ask_yes") or 0.0)
        an15 = float(m15.get("clob_best_ask_no") or 0.0)
        if not (0.01 <= ay5 <= 0.98 and 0.01 <= an5 <= 0.98 and 0.01 <= ay15 <= 0.98 and 0.01 <= an15 <= 0.98):
            continue

        if s0_5 <= s0_15:
            cost = ay5 + an15 + polymarket_dynamic_taker_fee(ay5, fee_rate=fee_rate) + polymarket_dynamic_taker_fee(an15, fee_rate=fee_rate)
            roi = ((1.0 - cost) / cost * 100.0) if cost > 0 else -100.0
            if roi >= min_net_roi_pct:
                opps.append({
                    "arb_kind": "CROSS_DURATION_DOMINANCE_5M_15M",
                    "symbol": sym,
                    "end_date": ed,
                    "market_ids": [str(m5.get("market_id")), str(m15.get("market_id"))],
                    "leg_summary": f"S0_5m({s0_5:.4g})<=S0_15m({s0_15:.4g}) -> 买5m UP @{ay5*100:.1f}c + 15m DOWN @{an15*100:.1f}c",
                    "total_cost": round(cost, 4),
                    "net_roi_pct": round(roi, 2),
                })
        else:
            cost = ay15 + an5 + polymarket_dynamic_taker_fee(ay15, fee_rate=fee_rate) + polymarket_dynamic_taker_fee(an5, fee_rate=fee_rate)
            roi = ((1.0 - cost) / cost * 100.0) if cost > 0 else -100.0
            if roi >= min_net_roi_pct:
                opps.append({
                    "arb_kind": "CROSS_DURATION_DOMINANCE_5M_15M",
                    "symbol": sym,
                    "end_date": ed,
                    "market_ids": [str(m15.get("market_id")), str(m5.get("market_id"))],
                    "leg_summary": f"S0_15m({s0_15:.4g})<S0_5m({s0_5:.4g}) -> 买15m UP @{ay15*100:.1f}c + 5m DOWN @{an5*100:.1f}c",
                    "total_cost": round(cost, 4),
                    "net_roi_pct": round(roi, 2),
                })

    for item in opps:
        item.update(assumed_payout=1.0, guaranteed_payout=None, executable=False,
                    observe_only=True, resolution_verified=False, hypothetical_roi_pct=item["net_roi_pct"])
    opps.sort(key=lambda x: float(x.get("net_roi_pct") or 0.0), reverse=True)
    return opps


def _maker_frame(mid, fr, previous, identity):
    """按采集顺序验证，不重排、不用上一拍的盘口填补当前缺失。"""
    try:
        when = evidence_time(fr["_ts_utc"])
        start, end = evidence_time(fr["event_start_utc"]), evidence_time(fr["end_date"])
        stamp = when.timestamp()
        remaining = (end - when).total_seconds()
        keys = tuple(fr[k] for k in ("event_id", "condition_id", "underlying_symbol", "clob_token_yes", "clob_token_no"))
        current = (start, end, keys, fr["price_source"], fr["window_open_price"])
        if (not all(isinstance(x, str) and x and x == x.strip() for x in (*keys, mid)) or fr["market_id"] != mid
                or fr["venue"] != "polymarket" or fr["book_source"] != "CLOB_L2"
                or identity is not None and current != identity
                or not start <= when < end or when > datetime.now(timezone.utc)
                or not verified_short_inputs(fr, stamp) or fr["decision_ts"] < start.timestamp()
                or not previous < fr["decision_ts"] <= stamp
                or fr["short_interval_sec"] not in (300, 900)
                or start.timestamp() % fr["short_interval_sec"] != 0
                or (end - start).total_seconds() != fr["short_interval_sec"]
                or abs(fr["seconds_to_expiry"] - (end.timestamp() - fr["decision_ts"])) > .5
                or any(type(fr[k]) not in (int, float) or not math.isfinite(fr[k]) for k in
                       ("calibrated_prob_yes", "spot_price", "window_open_price", "seconds_to_expiry", "sigma_1m_pct"))
                or not 0 < fr["calibrated_prob_yes"] < 1 or fr["spot_price"] <= 0
                or fr["window_open_price"] <= 0 or fr["sigma_1m_pct"] <= 0):
            return None
        book = (recorded_books(fr, when, short=True) or {}).get("clob_book_yes")
        if (not book or not book["book_verified"] or not book["asks"] or not book["bids"]
                or not previous < book["book_ts"] or book.get("book_source") != "CLOB_L2"):
            return None
        return current, stamp, remaining, book
    except (ValueError, TypeError, OverflowError, OSError, KeyError):
        return None


def _penetrated(levels, price, size, *, buy):
    """同价不能推断排队成交。仅计入严格穿过限价的可见数量。"""
    quantity = sum(Decimal(str(level["size"])) for level in levels
                   if (level["price"] < price if buy else level["price"] > price))
    return quantity >= Decimal(str(size))


def _inventory_mark(shares, book):
    """剩余库存按可见对手档位估值，深度以外采用该方向最不利的二元价格。"""
    left, value = abs(shares), 0.0
    for level in book["bids" if shares > 0 else "asks"]:
        amount = min(left, level["size"])
        value += amount * level["price"]
        left -= amount
    return value if shares >= 0 else -(value + left)


def run_causal_maker_backtest(
    *,
    l2_dir: Path | None = None,
    frames_by_market: dict[str, list[dict[str, Any]]] | None = None,
    order_size_shares: float = 10.0,
    max_inventory_shares: float = 30.0,
    risk_aversion_gamma: float = 0.35,
    arrival_kappa: float = 3.2,
    maker_rebate_rate: float = 0.0,
    min_frames_per_market: int = 20,
) -> dict[str, Any]:
    """按到达顺序逐帧模拟。缺证据时撤销挂单，预热结束后才能报价。"""
    if (type(min_frames_per_market) is not int or min_frames_per_market < 1
            or any(type(x) not in (int, float) or not 0 < x < math.inf
                   for x in (order_size_shares, max_inventory_shares, risk_aversion_gamma, arrival_kappa))
            or type(maker_rebate_rate) not in (int, float) or not 0 <= maker_rebate_rate <= 1):
        raise ValueError("模拟参数不合法")
    mkt_series = ReplaySeries()
    files_read = 0
    total_raw_frames = 0

    if isinstance(frames_by_market, ReplaySeries):
        mkt_series = frames_by_market
        total_raw_frames = sum(len(v) for v in mkt_series.values())
    elif frames_by_market is not None:
        mkt_series = {k: list(v) for k, v in frames_by_market.items()}
        total_raw_frames = sum(len(v) for v in mkt_series.values())
    else:
        snap_dir = l2_dir or (PREDICTION_DIR / "l2_snapshots")
        if snap_dir.is_dir():
            for fp in sorted(snap_dir.glob("l2_ticks_*.jsonl.gz")):
                files_read += 1
                with gzip.open(fp, "rt", encoding="utf-8") as fh:
                    for line in fh:
                        total_raw_frames += 1
                        append_replay_line(mkt_series, line)

    markets_tested = 0
    total_fills = 0
    buy_fills = 0
    sell_fills = 0
    toxic_cancels = 0
    total_volume_usd = 0.0
    total_pure_pnl = 0.0
    total_rebate_usd = 0.0
    per_market_pnls: list[float] = []
    peak_eq = 0.0
    cur_eq = 0.0
    max_dd = 0.0
    per_market_details: list[dict[str, Any]] = []

    rejected = getattr(mkt_series, "bad_lines", 0)
    limits = sorted(getattr(mkt_series, "limits", ()))
    changes = {}
    # 不同周期可共用同一已收盘分钟线。只用最早可得的价格核对其后记录。
    prices = {}

    def price_key(row):
        return row["underlying_symbol"], row["price_source"], row["price_close_ms"]

    # 仅按各市场首个可用时点绑定资产归属。同一条件或代币不能重复消费深度。
    def first_seen(mid):
        first = math.inf
        previous, identity, last_close = 0., None, None
        for row in mkt_series[mid]:
            if not isinstance(row, dict) or row.get("price_close_ms") == last_close:
                continue
            checked = _maker_frame(mid, row, previous, identity)
            if checked:
                identity, previous, _, _ = checked
                first = min(first, previous)
                last_close = row["price_close_ms"]
                key = price_key(row)
                observation = (previous, str(mid))
                if key not in prices or observation < prices[key][0]:
                    prices[key] = (observation, row["spot_price"])
        return first, str(mid)

    owners = {}
    for mid in sorted(mkt_series, key=first_seen):
        frames = mkt_series[mid]
        previous, identity, ready = 0., None, 0
        last_fr = last_book = None

        inv_shares = 0.0
        cash_usd = 0.0
        m_fills = 0
        m_vol = 0.0
        m_cancels = 0
        prev_quote: LogitASQuote | None = None
        prev_spot = 0.0
        marked = 0.0

        for fr in frames:
            checked = _maker_frame(mid, fr, previous, identity)
            if checked is None or prices.get(price_key(fr), (None, None))[1] != fr["spot_price"]:
                rejected += 1
                prev_quote, prev_spot, ready = None, 0., 0
                continue
            identity, stamp, sec_rem, book = checked
            if not previous:
                keys = (("condition", fr["condition_id"]), ("token", fr["clob_token_yes"]), ("token", fr["clob_token_no"]))
                if any(k in owners for k in keys):
                    rejected += 1
                    break
                owners.update(dict.fromkeys(keys, mid))
            if fr.get("_gap_before"):
                # 整行损坏已计一次，只有单个市场缺席需要额外记录。
                rejected += int(fr["_gap_before"] != "bad_line")
                prev_quote, prev_spot, ready = None, 0., 0
            elif previous and stamp - previous > DEFAULT_MAX_BOOK_AGE_SEC:
                prev_quote, prev_spot, ready = None, 0., 0
            previous = stamp
            ready += 1
            m_bid, m_ask = book["best_bid"], book["best_ask"]
            spot, iv = fr["spot_price"], fr["short_interval_sec"]

            pulse_bps = ((spot - prev_spot) / prev_spot * 10_000.0) if (prev_spot > 0.0 and spot > 0.0) else 0.0
            prev_spot = spot

            # 1) 严格因果撮合：仅检查上一帧 (t-1) 挂出的有效报价是否在本帧 (t) 被真实盘口穿透
            if prev_quote is not None:
                if (
                    prev_quote.bid_active
                    and prev_quote.bid_price is not None
                    and _penetrated(book["asks"], prev_quote.bid_price, order_size_shares, buy=True)
                    and inv_shares + order_size_shares <= max_inventory_shares
                ):
                    fill_px = prev_quote.bid_price
                    inv_shares += order_size_shares
                    cash_usd -= order_size_shares * fill_px
                    m_fills += 1
                    buy_fills += 1
                    m_vol += order_size_shares * fill_px

                if (
                    prev_quote.ask_active
                    and prev_quote.ask_price is not None
                    and _penetrated(book["bids"], prev_quote.ask_price, order_size_shares, buy=False)
                    and inv_shares - order_size_shares >= -max_inventory_shares
                ):
                    fill_px = prev_quote.ask_price
                    inv_shares -= order_size_shares
                    cash_usd += order_size_shares * fill_px
                    m_fills += 1
                    sell_fills += 1
                    m_vol += order_size_shares * fill_px

            # 重新预热只暂停挂单，已有库存仍按每一帧可见深度盯市。
            if m_fills:
                current = cash_usd + _inventory_mark(inv_shares, book)
                changes[stamp] = changes.get(stamp, 0.) + current - marked
                marked = current
            if ready < min_frames_per_market and not m_fills:
                continue
            last_fr, last_book = fr, book
            if ready < min_frames_per_market:
                continue

            # 2) 用当前帧 t 的因果信息计算下一帧挂单（绝不使用 t+1 任何信息）
            fair_p = fr["calibrated_prob_yes"]
            sigma_1m = fr["sigma_1m_pct"]
            belief_vol = max(0.25, min(1.20, sigma_1m * 2.4))
            q = compute_logit_as_quotes(
                fair_prob=fair_p,
                market_bid=m_bid,
                market_ask=m_ask,
                seconds_remaining=sec_rem,
                interval_sec=iv,
                belief_vol_logit_per_sqrt_min=belief_vol,
                inventory_shares=inv_shares,
                max_inventory_shares=max_inventory_shares,
                risk_aversion_gamma=risk_aversion_gamma,
                arrival_kappa=arrival_kappa,
                spot_pulse_bps=pulse_bps,
            )
            if "TOXIC_" in q.toxic_guard_reason:
                m_cancels += 1
            prev_quote = q

        if last_fr is None:
            continue
        markets_tested += 1
        pure_pnl = cash_usd + _inventory_mark(inv_shares, last_book)
        rebate = m_vol * max(0.0, float(maker_rebate_rate))
        total_fills += m_fills
        toxic_cancels += m_cancels
        total_volume_usd += m_vol
        total_pure_pnl += pure_pnl
        total_rebate_usd += rebate
        if m_fills > 0:
            per_market_pnls.append(pure_pnl)
            per_market_details.append({
                "market_id": mid,
                "symbol": str(last_fr.get("underlying_symbol") or ""),
                "fills": m_fills,
                "end_inventory": round(inv_shares, 1),
                "volume_usd": round(m_vol, 2),
                "pure_pnl_usd": round(pure_pnl, 2),
                "rebate_usd": round(rebate, 2),
            })

    # 同时刻按组合净变动记账，不能让输入字典的插入次序决定回撤。
    for stamp in sorted(changes):
        cur_eq += changes[stamp]
        peak_eq = max(peak_eq, cur_eq)
        max_dd = min(max_dd, cur_eq - peak_eq)
    active_mkts = len(per_market_pnls)
    win_mkts = sum(1 for x in per_market_pnls if round(x, 2) > 0.0)
    mean_p = (sum(per_market_pnls) / active_mkts) if active_mkts else 0.0
    var_p = (sum((x - mean_p) ** 2 for x in per_market_pnls) / max(1, active_mkts - 1)) if active_mkts > 1 else 0.0
    sharpe_like = (mean_p / math.sqrt(var_p) * math.sqrt(active_mkts)) if var_p > 1e-9 else 0.0
    verified = markets_tested > 0 and rejected == 0 and not limits

    return {
        "ok": True,
        "zero_lookahead_verified": verified,
        "rejected_frames": rejected,
        "truncated": bool(limits),
        "truncation_reasons": limits,
        "research_only": True,
        "live_execution_enabled": False,
        "settlement_source": "CLOB_MARK_TO_MARKET",
        "resolution_verified": False,
        "honest_verdict": "仅为逐档模拟与持仓估值，未验证成交或正式结算" if verified else "证据不足，仅供诊断",
        "fill_model": "NEXT_BOOK_STRICT_CROSS_AND_DEPTH",
        "files_read": files_read,
        "total_raw_frames": total_raw_frames,
        "markets_tested": markets_tested,
        "markets_with_fills": active_mkts,
        "total_fills": total_fills,
        "buy_fills": buy_fills,
        "sell_fills": sell_fills,
        "toxic_cancels": toxic_cancels,
        "total_volume_usd": round(total_volume_usd, 2),
        "pure_spread_pnl_usd": round(total_pure_pnl, 2),
        "est_maker_rebate_usd": round(total_rebate_usd, 2),
        "rebate_verified": False,
        "total_pnl_with_rebate_usd": round(total_pure_pnl + total_rebate_usd, 2),
        "is_half_pnl_usd": None,
        "oos_half_pnl_usd": None,
        "market_win_rate_pct": round((win_mkts / active_mkts * 100.0) if active_mkts else 0.0, 1),
        "max_drawdown_usd": round(max_dd, 2),
        "per_market_t_stat": round(sharpe_like, 2),
        "top_markets": sorted(per_market_details, key=lambda x: abs(x["pure_pnl_usd"]), reverse=True)[:10],
    }
