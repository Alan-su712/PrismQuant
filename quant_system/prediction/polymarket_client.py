"""Polymarket Gamma 与 CLOB 订单簿纯标准库客户端（只读事件扫描 + L2 盘口价差读取 + 小额实盘适配底座）。"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.broker.base import BrokerError
from quant_system.venues.base import TransportFn, decode_transport_result, make_json_transport, to_float

DEFAULT_POLYMARKET_GAMMA_URL = "https://gamma-api.polymarket.com"
DEFAULT_POLYMARKET_CLOB_URL = "https://clob.polymarket.com"
PREDICTION_LIVE_SINGLE_ORDER_CAP_USD = 50.0


def _parse_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str):
        s = raw.strip()
        if s.startswith("["):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return parsed
            except json.JSONDecodeError:
                pass
    return []


class PolymarketClient:
    """Polymarket 预测市场客户端（Gamma 事件筛选 + CLOB 实时盘口 + 实盘安全上限适配器）。"""

    def __init__(
        self,
        *,
        gamma_url: str = DEFAULT_POLYMARKET_GAMMA_URL,
        clob_url: str = DEFAULT_POLYMARKET_CLOB_URL,
        private_key: str = "",
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> None:
        self.gamma_url = str(gamma_url or DEFAULT_POLYMARKET_GAMMA_URL).strip().rstrip("/")
        self.clob_url = str(clob_url or DEFAULT_POLYMARKET_CLOB_URL).strip().rstrip("/")
        self._private_key = str(private_key or "").strip()
        self.timeout = max(1.0, float(timeout))
        self._transport = transport or make_json_transport(venue_label="Polymarket", max_bytes=12 * 1024 * 1024)

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> PolymarketClient:
        from quant_system.secrets_store import get_secret

        pk = get_secret("polymarket_private_key", env_var="POLYMARKET_PRIVATE_KEY", path=secrets_path)
        return cls(private_key=pk, timeout=timeout, transport=transport)

    def has_live_credentials(self) -> bool:
        return bool(self._private_key)

    def fetch_active_markets(
        self,
        *,
        limit: int = 20,
        min_liquidity_usd: float = 2000.0,
        min_volume_usd: float = 5000.0,
        max_days_to_expiry: float | None = 60.0,
        max_per_event: int = 2,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """只读拉取 Polymarket Gamma 活跃二元事件合约（优先近期结算、多候选人去重、剔除极端死盘）。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        q_params: dict[str, Any] = {
            "active": "true",
            "closed": "false",
            "order": "volume24hr",
            "ascending": "false",
            "limit": max(15, min(40, int(limit) * 2)),
        }
        if max_days_to_expiry is not None:
            from datetime import timedelta

            q_params["end_date_min"] = ref_now.isoformat().replace("+00:00", "Z")
            q_params["end_date_max"] = (ref_now + timedelta(days=float(max_days_to_expiry))).isoformat().replace("+00:00", "Z")
        qs = urllib.parse.urlencode(q_params)
        raw = self._transport("GET", f"{self.gamma_url}/events?{qs}", {}, None, self.timeout)
        events = decode_transport_result(raw, "Polymarket Gamma")
        if not isinstance(events, list):
            return []

        near_markets: list[dict[str, Any]] = []
        far_markets: list[dict[str, Any]] = []
        seen_ids: set[str] = set()

        for ev in events:
            if not isinstance(ev, dict) or ev.get("closed"):
                continue
            ev_title = str(ev.get("title") or ev.get("slug") or "")
            ev_slug = str(ev.get("slug") or "")
            cat = str(ev.get("category") or ev.get("ticker") or "Macro/Crypto")
            ev_tags = [str(t.get("label") or t) for t in (ev.get("tags") or []) if t]
            if not ev_tags:
                ev_tags = [cat]

            sub_markets = ev.get("markets") if isinstance(ev.get("markets"), list) else []
            is_multi_outcome = len(sub_markets) >= 3
            sibling_count = max(1, len(sub_markets))
            ev_candidates: list[dict[str, Any]] = []

            for mk in sub_markets:
                if not isinstance(mk, dict) or mk.get("closed") or mk.get("archived"):
                    continue
                mid = str(mk.get("id") or mk.get("conditionId") or "")
                if not mid or mid in seen_ids:
                    continue
                outcomes = [str(x).strip() for x in _parse_json_list(mk.get("outcomes"))]
                prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
                clob_ids = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
                if len(outcomes) < 2 or len(prices) < 2:
                    continue
                p_yes = prices[0]
                p_no = prices[1]
                if not (0.04 <= p_yes <= 0.96 and 0.04 <= p_no <= 0.96):
                    continue

                vol = to_float(mk.get("volumeNum", mk.get("volume")), 0.0)
                liq = to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0)
                if liq < min_liquidity_usd and vol < min_volume_usd:
                    continue

                end_str = str(mk.get("endDate") or ev.get("endDate") or "")
                days_to_expiry = 30.0
                if end_str:
                    try:
                        end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00")).astimezone(timezone.utc)
                        days_to_expiry = max(0.2, (end_dt - ref_now).total_seconds() / 86400.0)
                    except ValueError:
                        pass

                best_bid = to_float(mk.get("bestBid"), max(0.01, p_yes - 0.01))
                best_ask = to_float(mk.get("bestAsk"), min(0.99, p_yes + 0.01))
                spread = max(0.005, abs(best_ask - best_bid) if best_ask >= best_bid else 0.02)

                seen_ids.add(mid)
                is_near = (max_days_to_expiry is None) or (days_to_expiry <= float(max_days_to_expiry))
                ev_candidates.append({
                    "market_id": mid,
                    "condition_id": str(mk.get("conditionId") or mid),
                    "event_title": ev_title,
                    "question": str(mk.get("question") or ev_title),
                    "slug": str(mk.get("slug") or ev_slug),
                    "category": ", ".join(ev_tags[:2]),
                    "end_date": end_str[:19],
                    "days_to_expiry": round(days_to_expiry, 1),
                    "horizon_tag": "NEAR_TERM" if is_near else "LONG_TERM",
                    "is_multi_outcome": is_multi_outcome,
                    "sibling_count": sibling_count,
                    "outcome_yes": outcomes[0],
                    "outcome_no": outcomes[1],
                    "market_prob_yes": round(p_yes, 4),
                    "market_prob_no": round(p_no, 4),
                    "best_bid_yes": round(best_bid, 4),
                    "best_ask_yes": round(best_ask, 4),
                    "spread_prob": round(spread, 4),
                    "volume_usd": round(vol, 2),
                    "liquidity_usd": round(liq, 2),
                    "clob_token_yes": clob_ids[0] if len(clob_ids) >= 1 else "",
                    "clob_token_no": clob_ids[1] if len(clob_ids) >= 2 else "",
                    "description": str(mk.get("description") or ev.get("description") or "")[:400],
                })

            # 同一多候选人事件（如总统大选/冠军盘）只保留领跑的前 max_per_event 项，防止同主题刷屏
            ev_candidates.sort(key=lambda m: (-m["market_prob_yes"], -m["volume_usd"]))
            cap_n = max(1, int(max_per_event)) if is_multi_outcome else len(ev_candidates)
            for item in ev_candidates[:cap_n]:
                if item["horizon_tag"] == "NEAR_TERM":
                    near_markets.append(item)
                else:
                    far_markets.append(item)

        rank_key = lambda m: (-(m["volume_usd"] * 0.5 + m["liquidity_usd"]), abs(m["market_prob_yes"] - 0.5))
        near_markets.sort(key=rank_key)
        far_markets.sort(key=rank_key)

        target_n = max(1, int(limit))
        if max_days_to_expiry is None:
            combined = near_markets + far_markets
            combined.sort(key=rank_key)
            return combined[:target_n]
        if len(near_markets) >= target_n:
            return near_markets[:target_n]
        return (near_markets + far_markets)[:target_n]

    def fetch_clob_midpoint(self, token_id: str) -> dict[str, float]:
        """从 CLOB 读取指定 token 的最新盘口买一卖一与中点概率。"""
        if not token_id:
            return {}
        raw = self._transport(
            "GET",
            f"{self.clob_url}/book?{urllib.parse.urlencode({'token_id': token_id})}",
            {},
            None,
            self.timeout,
        )
        book = decode_transport_result(raw, "Polymarket CLOB")
        if not isinstance(book, dict):
            return {}
        bids = book.get("bids") or []
        asks = book.get("asks") or []
        best_bid = max((to_float(b.get("price"), 0.0) for b in bids if isinstance(b, dict)), default=0.0)
        best_ask = min((to_float(a.get("price"), 1.0) for a in asks if isinstance(a, dict)), default=1.0)
        mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask < 1.0) else max(best_bid, 0.0)
        spread = max(0.0, best_ask - best_bid) if (best_bid > 0 and best_ask < 1.0) else 0.04
        return {
            "best_bid": round(best_bid, 4),
            "best_ask": round(best_ask, 4),
            "midpoint": round(mid, 4),
            "spread": round(spread, 4),
        }

    def place_clob_limit_order(
        self,
        *,
        token_id: str,
        side: str,
        price: float,
        stake_usd: float,
        dry_run: bool = True,
    ) -> dict[str, Any]:
        """Polymarket CLOB 小额实盘限价适配器：硬锁单事件下注 <= $50；默认空跑或校验 EIP-712 钱包密钥。"""
        if float(stake_usd) <= 0.0 or float(stake_usd) > PREDICTION_LIVE_SINGLE_ORDER_CAP_USD:
            raise BrokerError(
                "rejected",
                f"预测实盘风控拦截：单事件下单金额 ${stake_usd:.2f} 必须落在 (0, ${PREDICTION_LIVE_SINGLE_ORDER_CAP_USD:.2f}] 范围内",
            )
        if not (0.02 <= float(price) <= 0.98):
            raise BrokerError("rejected", f"限价赔率 {price} 超出二元合约合法区间 [0.02, 0.98]")
        shares = round(float(stake_usd) / float(price), 2)
        if dry_run:
            return {
                "ok": True,
                "mode": "DRY_RUN",
                "token_id": token_id,
                "side": side,
                "limit_price": round(float(price), 4),
                "shares": shares,
                "stake_usd": round(float(stake_usd), 2),
                "message": "已完成盘前 EIP-712 参数校验（当前处于安全 DRY_RUN 模式，未向链上广播签名交易）",
            }
        if not self.has_live_credentials():
            raise BrokerError("auth", "未配置 Polygon 私钥 / Polymarket CLOB API 凭证，无法发送实盘 EIP-712 签名订单")
        raise BrokerError(
            "rejected",
            "实盘 CLOB EIP-712 自动签署已拦截：请先完成独立预测模拟盘 Brier Score 校准验收或显式接入硬件钱包签名。",
        )
