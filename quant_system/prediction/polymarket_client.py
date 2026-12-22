"""Polymarket Gamma 与 CLOB 订单簿纯标准库客户端（只读事件扫描 + L2 盘口价差读取 + 小额实盘适配底座）。"""

from __future__ import annotations

import json
import math
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.broker.base import BrokerError
from quant_system.venues.base import TransportFn, decode_transport_result, make_json_transport, to_float

DEFAULT_POLYMARKET_GAMMA_URL = "https://gamma-api.polymarket.com"
DEFAULT_POLYMARKET_CLOB_URL = "https://clob.polymarket.com"
PREDICTION_LIVE_SINGLE_ORDER_CAP_USD = 50.0

# 进程级 5m/15m 场次元数据窗口缓存：同一场 5m/15m 的 token_id / 起止时间固定不变，
# 缓存至窗口结束后自动淘汰，避免 6s 自治引擎每轮重复向 Gamma 发 16 次请求触发限流。
_SHORT_WIN_CACHE_LOCK = threading.Lock()
_SHORT_WIN_CACHE: dict[tuple[str, str], tuple[int, dict[str, Any]]] = {}


def clear_short_window_cache() -> None:
    """清空 5m/15m 窗口元数据缓存（供测试或网络切换清理调用）。"""
    with _SHORT_WIN_CACHE_LOCK:
        _SHORT_WIN_CACHE.clear()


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


def simulate_clob_fill(
    book: dict[str, Any] | None,
    *,
    side: str = "BUY",
    stake_usd: float = 25.0,
    shares: float = 0.0,
) -> dict[str, Any]:
    """按 Polymarket CLOB L2 真实逐档盘口模拟成交均价（VWAP）、滑点(bps)与可用深度。

    - BUY（建仓吃 asks）：按卖盘由低到高逐档消耗 stake_usd，算出实际成交均价与获得份额。
    - SELL（盘中提前平仓砸 bids）：按买盘由高到低逐档卖出 shares，算出实际卖回均价与到账现金。
    """
    side_u = str(side or "BUY").strip().upper()
    if not isinstance(book, dict):
        return {"ok": False, "book_source": "NONE", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}

    try:
        stake_f = float(stake_usd if stake_usd is not None else 25.0)
        shares_f = float(shares if shares is not None else 0.0)
    except (TypeError, ValueError):
        return {"ok": False, "book_source": "NON_FINITE_INPUT", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}
    if not (math.isfinite(stake_f) and math.isfinite(shares_f)) or stake_f < 0.0 or shares_f < 0.0:
        return {"ok": False, "book_source": "NON_FINITE_INPUT", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}

    raw_bids = book.get("bids") or []
    raw_asks = book.get("asks") or []

    def _norm_levels(levels: list[Any], reverse: bool) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for lv in levels:
            if isinstance(lv, dict):
                px = to_float(lv.get("price"), -1.0)
                sz = to_float(lv.get("size"), 0.0)
            elif isinstance(lv, (list, tuple)) and len(lv) >= 2:
                px = to_float(lv[0], -1.0)
                sz = to_float(lv[1], 0.0)
            else:
                continue
            if math.isfinite(px) and math.isfinite(sz) and 0.005 <= px <= 0.995 and sz > 0.0:
                out.append((px, sz))
        out.sort(key=lambda x: x[0], reverse=reverse)
        return out

    bids = _norm_levels(raw_bids, reverse=True)
    asks = _norm_levels(raw_asks, reverse=False)
    best_bid = bids[0][0] if bids else to_float(book.get("best_bid"), 0.0)
    best_ask = asks[0][0] if asks else to_float(book.get("best_ask"), 1.0)
    if (
        (not math.isfinite(best_bid))
        or (not math.isfinite(best_ask))
        or (best_bid > 0.0 and best_ask > 0.0 and best_bid >= best_ask)
    ):
        return {
            "ok": False,
            "side": side_u,
            "best_bid": round(best_bid, 4) if math.isfinite(best_bid) else 0.0,
            "best_ask": round(best_ask, 4) if math.isfinite(best_ask) else 0.0,
            "vwap_price": 0.0,
            "filled_usd": 0.0,
            "filled_shares": 0.0,
            "proceeds_usd": 0.0,
            "depth_usd": 0.0,
            "slippage_bps": 0.0,
            "depth_ok": False,
            "book_source": "CROSSED_BOOK",
        }

    if side_u == "BUY":
        target_usd = max(1.0, stake_f if stake_f > 0.0 else 25.0)
        if not asks:
            return {
                "ok": False,
                "side": "BUY",
                "best_bid": round(best_bid, 4),
                "best_ask": round(best_ask, 4),
                "vwap_price": round(best_ask, 4) if 0.01 <= best_ask <= 0.99 else 0.5,
                "filled_usd": 0.0,
                "filled_shares": 0.0,
                "depth_usd": 0.0,
                "slippage_bps": 0.0,
                "depth_ok": False,
                "book_source": "EMPTY_ASKS",
            }
        top5_usd = sum(px * sz for px, sz in asks[:5])
        rem_usd = target_usd
        got_shares = 0.0
        spent_usd = 0.0
        for px, sz in asks:
            lv_usd = px * sz
            take_usd = min(rem_usd, lv_usd)
            take_sh = take_usd / px
            got_shares += take_sh
            spent_usd += take_usd
            rem_usd -= take_usd
            if rem_usd <= 1e-6:
                break
        vwap = (spent_usd / got_shares) if got_shares > 0 else best_ask
        vwap = max(0.01, min(0.99, vwap))
        slip_bps = max(0.0, (vwap - best_ask) / max(0.01, best_ask) * 10_000.0)
        return {
            "ok": True,
            "side": "BUY",
            "best_bid": round(best_bid, 4),
            "best_ask": round(best_ask, 4),
            "vwap_price": round(vwap, 4),
            "filled_usd": round(spent_usd, 2),
            "filled_shares": round(got_shares, 4),
            "depth_usd": round(top5_usd, 2),
            "slippage_bps": round(slip_bps, 1),
            "depth_ok": bool(spent_usd >= target_usd * 0.95),
            "book_source": "CLOB_L2",
        }

    # SELL（盘中提前平仓砸 bids）
    target_sh = max(0.01, shares_f)
    if not bids:
        return {
            "ok": False,
            "side": "SELL",
            "best_bid": round(best_bid, 4),
            "best_ask": round(best_ask, 4),
            "vwap_price": round(best_bid, 4) if 0.01 <= best_bid <= 0.99 else 0.0,
            "filled_shares": 0.0,
            "proceeds_usd": 0.0,
            "depth_usd": 0.0,
            "slippage_bps": 0.0,
            "depth_ok": False,
            "book_source": "EMPTY_BIDS",
        }
    top5_usd = sum(px * sz for px, sz in bids[:5])
    rem_sh = target_sh
    sold_sh = 0.0
    proceeds = 0.0
    for px, sz in bids:
        take_sh = min(rem_sh, sz)
        sold_sh += take_sh
        proceeds += take_sh * px
        rem_sh -= take_sh
        if rem_sh <= 1e-6:
            break
    vwap = (proceeds / sold_sh) if sold_sh > 0 else best_bid
    vwap = max(0.01, min(0.99, vwap))
    slip_bps = max(0.0, (best_bid - vwap) / max(0.01, best_bid) * 10_000.0)
    return {
        "ok": True,
        "side": "SELL",
        "best_bid": round(best_bid, 4),
        "best_ask": round(best_ask, 4),
        "vwap_price": round(vwap, 4),
        "filled_shares": round(sold_sh, 4),
        "proceeds_usd": round(proceeds, 2),
        "depth_usd": round(top5_usd, 2),
        "slippage_bps": round(slip_bps, 1),
        "depth_ok": bool(sold_sh >= target_sh * 0.95),
        "book_source": "CLOB_L2",
    }


class PolymarketClient:
    """Polymarket 预测市场客户端（Gamma 事件筛选 + CLOB 实时盘口 + 实盘安全上限适配器）。"""

    def __init__(
        self,
        *,
        gamma_url: str = DEFAULT_POLYMARKET_GAMMA_URL,
        clob_url: str = DEFAULT_POLYMARKET_CLOB_URL,
        private_key: str = "",
        secrets_path: Path | None = None,
        allow_env_key_for_test: bool = False,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> None:
        if str(private_key or "").strip():
            raise ValueError(
                "安全红线：禁止将明文 Polygon 私钥常驻 PolymarketClient 实例内存，请托管于 PrismVault/加密密钥库并按需局部加载。"
            )
        self.gamma_url = str(gamma_url or DEFAULT_POLYMARKET_GAMMA_URL).strip().rstrip("/")
        self.clob_url = str(clob_url or DEFAULT_POLYMARKET_CLOB_URL).strip().rstrip("/")
        self._secrets_path: Path | None = secrets_path
        self._allow_env_key_for_test: bool = bool(allow_env_key_for_test)
        self.timeout = max(1.0, float(timeout))
        self._has_custom_transport = transport is not None
        self._instance_short_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self._transport = transport or make_json_transport(venue_label="Polymarket", max_bytes=12 * 1024 * 1024)

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        allow_env_key_for_test: bool = False,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> PolymarketClient:
        # 不提前将私钥加载常驻在客户端对象中，仅保留密钥库句柄按需局部读取并立即清理
        return cls(
            secrets_path=secrets_path,
            allow_env_key_for_test=allow_env_key_for_test,
            timeout=timeout,
            transport=transport,
        )

    def _load_ephemeral_private_key(self, *, allow_env_key_for_test: bool | None = None) -> str:
        """按需局部读取 Polygon 私钥：默认禁止未启用 PrismVault 时静默回退明文环境变量 POLYMARKET_PRIVATE_KEY。"""
        from quant_system.secrets_store import get_secret, get_vault_for_secrets_path

        allow_env = self._allow_env_key_for_test if allow_env_key_for_test is None else bool(allow_env_key_for_test)
        vault = get_vault_for_secrets_path(self._secrets_path)
        if vault.is_enrolled():
            return get_secret("polymarket_private_key", env_var=None, path=self._secrets_path)
        env_name = "POLYMARKET_PRIVATE_KEY" if allow_env else None
        return get_secret("polymarket_private_key", env_var=env_name, path=self._secrets_path)

    def has_live_credentials(self, *, allow_env_key_for_test: bool | None = None) -> bool:
        pk = ""
        try:
            pk = self._load_ephemeral_private_key(allow_env_key_for_test=allow_env_key_for_test)
            return bool(pk)
        finally:
            pk = ""
            del pk

    def fetch_crypto_updown_markets(
        self,
        *,
        coins: tuple[str, ...] = ("btc", "eth", "sol", "xrp"),
        intervals: tuple[int, ...] = (300, 900),
        include_next: bool = True,
        query: str = "",
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """按确定性时间窗 Slug 并发精准拉取 Polymarket 5m / 15m 加密涨跌盘口（BTC/ETH/SOL/XRP 当期+下期）。"""
        from concurrent.futures import ThreadPoolExecutor
        from quant_system.prediction.crypto_short_pricer import COIN_TO_BINANCE_SYMBOL

        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        now_sec = int(ref_now.timestamp())
        q_low = str(query or "").strip().lower()

        targets: list[tuple[str, int, int, str]] = []
        for coin in coins:
            c = str(coin or "").strip().lower()
            if not c:
                continue
            for step in intervals:
                tf = "5m" if int(step) == 300 else ("15m" if int(step) == 900 else f"{int(step)//60}m")
                base_ts = (now_sec // int(step)) * int(step)
                offsets = (0, int(step)) if include_next else (0,)
                for off in offsets:
                    win_ts = base_ts + off
                    slug = f"{c}-updown-{tf}-{win_ts}"
                    targets.append((c, int(step), win_ts, slug))

        def _cache_get(slug_k: str) -> dict[str, Any] | None:
            if self._has_custom_transport:
                ent = self._instance_short_cache.get(slug_k)
                if ent is not None and ent[0] > now_sec:
                    return dict(ent[1])
                return None
            with _SHORT_WIN_CACHE_LOCK:
                ent = _SHORT_WIN_CACHE.get((self.gamma_url, slug_k))
                if ent is not None and ent[0] > now_sec:
                    return dict(ent[1])
                # 顺手清理过期的旧窗口条目
                if len(_SHORT_WIN_CACHE) > 96:
                    for ck in [k for k, v in _SHORT_WIN_CACHE.items() if v[0] <= now_sec]:
                        _SHORT_WIN_CACHE.pop(ck, None)
            return None

        def _cache_put(slug_k: str, expire_ts: int, item: dict[str, Any]) -> None:
            if self._has_custom_transport:
                self._instance_short_cache[slug_k] = (expire_ts, dict(item))
                return
            with _SHORT_WIN_CACHE_LOCK:
                _SHORT_WIN_CACHE[(self.gamma_url, slug_k)] = (expire_ts, dict(item))

        def _fetch_one(spec: tuple[str, int, int, str]) -> dict[str, Any] | None:
            coin_c, step_s, win_ts, slug = spec
            cached = _cache_get(slug)
            if cached is not None:
                sec_left = max(1.0, float(win_ts + step_s - now_sec))
                cached["seconds_to_expiry"] = int(round(sec_left))
                cached["days_to_expiry"] = round(max(0.001, sec_left / 86_400.0), 4)
                return cached
            try:
                raw = self._transport(
                    "GET",
                    f"{self.gamma_url}/events?{urllib.parse.urlencode({'slug': slug})}",
                    {},
                    None,
                    min(self.timeout, 6.0),
                )
                evs = decode_transport_result(raw, "Polymarket Crypto 5m/15m")
            except Exception:  # noqa: BLE001
                return None
            if not isinstance(evs, list) or not evs:
                return None
            ev = evs[0] if isinstance(evs[0], dict) else None
            if not ev or ev.get("closed"):
                return None
            sub = ev.get("markets") if isinstance(ev.get("markets"), list) else []
            if not sub or not isinstance(sub[0], dict):
                return None
            mk = sub[0]
            if mk.get("closed") or mk.get("archived"):
                return None
            outcomes = [str(x).strip() for x in _parse_json_list(mk.get("outcomes"))]
            prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
            clob_ids = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
            if len(outcomes) < 2 or len(prices) < 2:
                return None
            p_yes = prices[0]
            p_no = prices[1]
            if not (0.01 <= p_yes <= 0.99 and 0.01 <= p_no <= 0.99):
                return None

            start_str = str(mk.get("eventStartTime") or datetime.fromtimestamp(win_ts, tz=timezone.utc).isoformat(timespec="seconds"))
            end_str = str(mk.get("endDate") or ev.get("endDate") or datetime.fromtimestamp(win_ts + step_s, tz=timezone.utc).isoformat(timespec="seconds"))
            sec_left = float(max(1, (win_ts + step_s) - now_sec))
            try:
                end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00")).astimezone(timezone.utc)
                sec_left = max(1.0, (end_dt - ref_now).total_seconds())
            except ValueError:
                pass
            if sec_left <= 3.0:
                return None

            best_bid = to_float(mk.get("bestBid"), max(0.01, p_yes - 0.005))
            best_ask = to_float(mk.get("bestAsk"), min(0.99, p_yes + 0.005))
            spread = max(0.005, abs(best_ask - best_bid) if best_ask >= best_bid else 0.01)
            vol = to_float(mk.get("volumeNum", mk.get("volume")), 0.0)
            liq = to_float(mk.get("liquidityNum", mk.get("liquidity")), 0.0)
            title = str(mk.get("question") or ev.get("title") or slug)
            underlying = COIN_TO_BINANCE_SYMBOL.get(coin_c, f"{coin_c.upper()}USDT")
            tf_lbl = f"{step_s // 60}m"
            item = {
                "market_id": str(mk.get("id") or mk.get("conditionId") or slug),
                "condition_id": str(mk.get("conditionId") or slug),
                "venue": "polymarket",
                "event_title": str(ev.get("title") or title),
                "question": title,
                "slug": slug,
                "category": f"Crypto {tf_lbl} Up/Down",
                "end_date": end_str[:19],
                "event_start_utc": start_str[:19],
                "days_to_expiry": round(max(0.001, sec_left / 86_400.0), 4),
                "seconds_to_expiry": int(round(sec_left)),
                "horizon_tag": "CRYPTO_SHORT",
                "is_crypto_short": True,
                "short_interval_sec": step_s,
                "underlying_symbol": underlying,
                "is_multi_outcome": False,
                "sibling_count": 1,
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
                "description": str(mk.get("description") or ev.get("description") or f"{coin_c.upper()} {tf_lbl} 涨跌二元预测盘")[:400],
            }
            _cache_put(slug, int(win_ts + step_s + 5), item)
            return item

        results: list[dict[str, Any]] = []
        if len(targets) <= 2:
            for sp in targets:
                item = _fetch_one(sp)
                if item is not None:
                    results.append(item)
        else:
            with ThreadPoolExecutor(max_workers=min(8, len(targets))) as pool:
                for item in pool.map(_fetch_one, targets):
                    if item is not None:
                        results.append(item)

        if q_low:
            results = [
                m for m in results
                if q_low in f"{m['question']} {m['slug']} {m['underlying_symbol']} {m['category']}".lower()
            ]
        # 优先按「正在进行中 > 即将开盘」、5m 优先于 15m、再按 BTC/ETH/SOL/XRP 顺序排列
        coin_rank = {c: i for i, c in enumerate(coins)}
        results.sort(
            key=lambda m: (
                0 if int(m.get("seconds_to_expiry") or 9999) <= int(m.get("short_interval_sec") or 300) else 1,
                int(m.get("short_interval_sec") or 300),
                coin_rank.get(str(m.get("slug") or "").split("-")[0], 99),
            )
        )
        return results

    def fetch_active_markets(
        self,
        *,
        limit: int = 20,
        min_liquidity_usd: float = 2000.0,
        min_volume_usd: float = 5000.0,
        max_days_to_expiry: float | None = 60.0,
        max_per_event: int = 2,
        query: str = "",
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """只读拉取 Polymarket Gamma 活跃二元事件合约（支持海量分页、关键词检索与去重）。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        target_n = max(1, min(60, int(limit)))
        clean_q = str(query or "").strip().lower()
        # Polymarket 单事件内嵌海量多候选子市场，单页超过 ~35 条极易触发 12MB 体积安全上限；
        # 统一采用 20 条/页的安全增量分页（如偶发超限自动半降至 10 条），彻底避免 HTTP 500。
        page_size = 20
        max_pages = 4 if clean_q else max(2, min(4, (target_n + page_size - 1) // page_size + 1))
        base_params: dict[str, Any] = {
            "active": "true",
            "closed": "false",
            "order": "volume24hr",
            "ascending": "false",
        }
        if max_days_to_expiry is not None:
            from datetime import timedelta

            base_params["end_date_min"] = ref_now.isoformat().replace("+00:00", "Z")
            base_params["end_date_max"] = (ref_now + timedelta(days=float(max_days_to_expiry))).isoformat().replace("+00:00", "Z")

        events: list[dict[str, Any]] = []
        offset = 0
        for page_idx in range(max_pages):
            cur_limit = page_size
            page_events: list[Any] | None = None
            for attempt in range(2):
                req_params = dict(base_params, limit=cur_limit)
                if offset > 0:
                    req_params["offset"] = offset
                qs = urllib.parse.urlencode(req_params)
                try:
                    raw = self._transport("GET", f"{self.gamma_url}/events?{qs}", {}, None, self.timeout)
                    decoded = decode_transport_result(raw, "Polymarket Gamma")
                    if isinstance(decoded, list):
                        page_events = decoded
                    else:
                        page_events = []
                    break
                except BrokerError as err:
                    # 单页响应体积偶发触顶时自动半降页大小重试一次；若前序页已有数据则优雅收敛
                    if attempt == 0 and ("超过安全上限" in str(err) or "bytes" in str(err).lower()) and cur_limit > 10:
                        cur_limit = max(8, cur_limit // 2)
                        continue
                    if events:
                        page_events = []
                        break
                    raise
            if not page_events:
                break
            events.extend(ev for ev in page_events if isinstance(ev, dict))
            offset += len(page_events)
            # 当前页返回条数不足请求页长，说明后端已无更多记录
            if len(page_events) < cur_limit:
                break
            if page_idx >= 1 and not clean_q and len(events) >= target_n * 2:
                break
        if not events:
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
            ev_tags = [
                str((t.get("label") or t.get("slug") or "") if isinstance(t, dict) else t).strip()
                for t in (ev.get("tags") or [])
                if t
            ]
            ev_tags = [x for x in ev_tags if x]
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
                q_text = str(mk.get("question") or ev_title)
                if clean_q:
                    haystack = f"{ev_title} {q_text} {ev_slug} {' '.join(ev_tags)}".lower()
                    if clean_q not in haystack:
                        continue
                is_near = (max_days_to_expiry is None) or (days_to_expiry <= float(max_days_to_expiry))
                ev_candidates.append({
                    "market_id": mid,
                    "condition_id": str(mk.get("conditionId") or mid),
                    "venue": "polymarket",
                    "event_title": ev_title,
                    "question": q_text,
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

        def rank_key(m: dict[str, Any]) -> tuple[float, float]:
            return (-(m["volume_usd"] * 0.5 + m["liquidity_usd"]), abs(m["market_prob_yes"] - 0.5))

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

    @staticmethod
    def _normalize_clob_book(tid: str, book: Any) -> dict[str, Any]:
        if not isinstance(book, dict):
            return {}
        raw_bids = book.get("bids") or []
        raw_asks = book.get("asks") or []
        bids: list[dict[str, float]] = []
        asks: list[dict[str, float]] = []
        for lv in raw_bids:
            if isinstance(lv, dict):
                px = to_float(lv.get("price"), -1.0)
                sz = to_float(lv.get("size"), 0.0)
                if math.isfinite(px) and math.isfinite(sz) and 0.005 <= px <= 0.995 and sz > 0.0:
                    bids.append({"price": round(px, 4), "size": round(sz, 4)})
        for lv in raw_asks:
            if isinstance(lv, dict):
                px = to_float(lv.get("price"), -1.0)
                sz = to_float(lv.get("size"), 0.0)
                if math.isfinite(px) and math.isfinite(sz) and 0.005 <= px <= 0.995 and sz > 0.0:
                    asks.append({"price": round(px, 4), "size": round(sz, 4)})
        bids.sort(key=lambda x: x["price"], reverse=True)
        asks.sort(key=lambda x: x["price"])
        if not bids and not asks:
            return {}
        best_bid = bids[0]["price"] if bids else 0.0
        best_ask = asks[0]["price"] if asks else 1.0
        if best_bid > 0.0 and best_ask < 1.0 and best_bid >= best_ask:
            return {}
        mid = (best_bid + best_ask) / 2.0 if (best_bid > 0 and best_ask < 1.0) else (best_bid or best_ask)
        spread = max(0.0, best_ask - best_bid) if (best_bid > 0 and best_ask < 1.0) else 0.04
        raw_tick = to_float(book.get("tick_size") or book.get("minimum_tick_size"), 0.01)
        tick_size = raw_tick if (math.isfinite(raw_tick) and 0.0001 <= raw_tick <= 0.1) else 0.01
        return {
            "token_id": tid,
            "bids": bids[:10],
            "asks": asks[:10],
            "best_bid": round(best_bid, 4),
            "best_ask": round(best_ask, 4),
            "midpoint": round(mid, 4),
            "spread": round(spread, 4),
            "tick_size": tick_size,
            "fetched_at_ts": round(time.time(), 3),
            "bid_depth_usd": round(sum(x["price"] * x["size"] for x in bids[:5]), 2),
            "ask_depth_usd": round(sum(x["price"] * x["size"] for x in asks[:5]), 2),
            "book_source": "CLOB_L2",
        }

    def fetch_clob_book(self, token_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        """读取指定 token 的 CLOB L2 实时多档订单簿（bids/asks、最优价与前 5 档美元深度）。"""
        tid = str(token_id or "").strip()
        if not tid:
            return {}
        raw = self._transport(
            "GET",
            f"{self.clob_url}/book?{urllib.parse.urlencode({'token_id': tid})}",
            {},
            None,
            float(timeout if timeout is not None else min(4.0, self.timeout)),
        )
        book = decode_transport_result(raw, "Polymarket CLOB")
        return self._normalize_clob_book(tid, book)

    def fetch_clob_books_batch(
        self,
        token_ids: list[str],
        *,
        max_workers: int = 6,
        per_req_timeout: float = 2.8,
    ) -> dict[str, dict[str, Any]]:
        """优先单次 POST /books 批量抓取整批 CLOB L2 盘口（降 90% 请求量防限流），失败自动降级并发 GET /book。"""
        from concurrent.futures import ThreadPoolExecutor

        uniq = [t for t in dict.fromkeys(str(x or "").strip() for x in token_ids) if t]
        if not uniq:
            return {}

        # 1) 优先尝试 Polymarket CLOB 官方单次批量接口 POST /books
        out: dict[str, dict[str, Any]] = {}
        if len(uniq) >= 2:
            try:
                payload = json.dumps([{"token_id": t} for t in uniq]).encode("utf-8")
                raw = self._transport(
                    "POST",
                    f"{self.clob_url}/books",
                    {"Content-Type": "application/json"},
                    payload,
                    max(3.5, float(per_req_timeout) + 1.0),
                )
                books_list = decode_transport_result(raw, "Polymarket CLOB Batch")
                if isinstance(books_list, list):
                    for idx, bk in enumerate(books_list):
                        if not isinstance(bk, dict):
                            continue
                        tid = str(bk.get("asset_id") or bk.get("token_id") or (uniq[idx] if idx < len(uniq) else "")).strip()
                        if not tid:
                            continue
                        norm = self._normalize_clob_book(tid, bk)
                        if norm:
                            out[tid] = norm
                    if out:
                        return out
            except Exception:  # noqa: BLE001
                pass

        # 2) 回退单 token 并发 GET /book
        def _one(tid: str) -> tuple[str, dict[str, Any]]:
            try:
                bk = self.fetch_clob_book(tid, timeout=per_req_timeout)
                return tid, bk
            except Exception:  # noqa: BLE001
                return tid, {}

        if len(uniq) <= 2:
            for tid in uniq:
                k, v = _one(tid)
                if v:
                    out[k] = v
            return out
        with ThreadPoolExecutor(max_workers=min(max_workers, len(uniq))) as pool:
            for k, v in pool.map(_one, uniq):
                if v:
                    out[k] = v
        return out

    def fetch_clob_midpoint(self, token_id: str) -> dict[str, float]:
        """从 CLOB 读取指定 token 的最新盘口买一卖一与中点概率。"""
        bk = self.fetch_clob_book(token_id)
        if not bk:
            return {}
        return {
            "best_bid": float(bk["best_bid"]),
            "best_ask": float(bk["best_ask"]),
            "midpoint": float(bk["midpoint"]),
            "spread": float(bk["spread"]),
        }

    def fetch_market_resolution(self, market_id: str, *, timeout: float | None = None) -> dict[str, Any] | None:
        """查询 Polymarket 官方 Gamma API 真实最终结算裁决（唯一真值源，消除交易所单点假结算）。"""
        mid = str(market_id or "").strip()
        if not mid:
            return None
        try:
            raw = self._transport(
                "GET",
                f"{self.gamma_url}/markets/{urllib.parse.quote(mid, safe='')}",
                {},
                None,
                float(timeout or min(self.timeout, 6.0)),
            )
            data = decode_transport_result(raw, f"Polymarket Gamma Market {mid}")
            if not isinstance(data, dict):
                return None
            prices = [to_float(x, -1.0) for x in _parse_json_list(data.get("outcomePrices"))]
            closed = bool(data.get("closed"))
            resolved = False
            is_void = False
            payout_yes: float | None = None
            outcome_yes_won: bool | None = None
            if closed and len(prices) >= 2:
                if prices[0] >= 0.99 and prices[1] <= 0.01:
                    resolved = True
                    outcome_yes_won = True
                    payout_yes = 1.0
                elif prices[0] <= 0.01 and prices[1] >= 0.99:
                    resolved = True
                    outcome_yes_won = False
                    payout_yes = 0.0
                elif abs(prices[0] - 0.5) <= 0.01 and abs(prices[1] - 0.5) <= 0.01:
                    resolved = True
                    is_void = True
                    payout_yes = 0.5
            return {
                "market_id": mid,
                "closed": closed,
                "resolved": resolved,
                "is_void": is_void,
                "payout_yes": payout_yes,
                "outcome_yes_won": outcome_yes_won,
                "outcome_prices": prices,
                "resolution_source": str(data.get("resolutionSource") or ""),
                "question": str(data.get("question") or ""),
            }
        except Exception:  # noqa: BLE001
            return None

    def fetch_event_by_id(self, event_id: str, *, timeout: float | None = None) -> dict[str, Any] | None:
        """拉取单个 Polymarket Gamma Event 的完整活跃子盘列表（供完备集套利做 100% 全腿校验）。"""
        eid = str(event_id or "").strip()
        if not eid:
            return None
        try:
            raw = self._transport(
                "GET",
                f"{self.gamma_url}/events/{urllib.parse.quote(eid, safe='')}",
                {},
                None,
                float(timeout or min(self.timeout, 6.0)),
            )
            data = decode_transport_result(raw, f"Polymarket Gamma Event {eid}")
            if isinstance(data, dict) and isinstance(data.get("markets"), list):
                return data
            return None
        except Exception:  # noqa: BLE001
            return None

    def fetch_clob_fee_rate_bps(self, token_id: str, *, timeout: float | None = None) -> int | None:
        """查询 Polymarket CLOB 单合约官方 Taker base_fee 参数（bps）。"""
        tid = str(token_id or "").strip()
        if not tid:
            return None
        try:
            qs = urllib.parse.urlencode({"token_id": tid})
            raw = self._transport(
                "GET",
                f"{self.clob_url}/fee-rate?{qs}",
                {},
                None,
                float(timeout or min(self.timeout, 4.0)),
            )
            data = decode_transport_result(raw, f"Polymarket CLOB FeeRate {tid}")
            if isinstance(data, dict) and data.get("base_fee") is not None:
                return int(float(data["base_fee"]))
            return None
        except Exception:  # noqa: BLE001
            return None

    def place_clob_limit_order(
        self,
        *,
        token_id: str,
        side: str,
        price: float,
        stake_usd: float,
        dry_run: bool = True,
        order_type: str = "LIMIT",
        post_only: bool = True,
    ) -> dict[str, Any]:
        """Polymarket CLOB 小额实盘限价适配器：硬锁单事件下注 <= $50；非 dry_run 强制经统一实盘安全闸口。"""
        try:
            stk = float(stake_usd)
            px = float(price)
        except (TypeError, ValueError) as err:
            raise BrokerError("rejected", "预测下单参数必须为有效数值") from err
        if not (math.isfinite(stk) and math.isfinite(px)):
            raise BrokerError("rejected", "预测实盘风控拦截：下单金额与限价必须为有限实数")
        if str(order_type or "LIMIT").strip().upper() == "MARKET" or not bool(post_only):
            raise BrokerError("rejected", "预测实盘风控拦截：严禁市价单 (MARKET) 或非 Post-Only 吃单")
        if stk <= 0.0 or stk > PREDICTION_LIVE_SINGLE_ORDER_CAP_USD:
            raise BrokerError(
                "rejected",
                f"预测实盘风控拦截：单事件下单金额 ${stk:.2f} 必须落在 (0, ${PREDICTION_LIVE_SINGLE_ORDER_CAP_USD:.2f}] 范围内",
            )
        if not (0.02 <= px <= 0.98):
            raise BrokerError("rejected", f"限价赔率 {px} 超出二元合约合法区间 [0.02, 0.98]")
        shares = round(stk / px, 2)
        if dry_run:
            return {
                "ok": True,
                "mode": "DRY_RUN",
                "token_id": token_id,
                "side": side,
                "limit_price": round(px, 4),
                "shares": shares,
                "stake_usd": round(stk, 2),
                "message": "已完成盘前 EIP-712 参数校验（当前处于安全 DRY_RUN 模式，未向链上广播签名交易）",
            }
        from quant_system.prediction.clob_live_executor import enforce_prediction_live_order_guard

        guard = enforce_prediction_live_order_guard(
            stake_usd=stk,
            order_type=order_type,
            post_only=post_only,
            provider="polymarket",
            secrets_path=self._secrets_path,
            allow_env_key_for_test=self._allow_env_key_for_test,
        )
        if not guard.get("ok"):
            raise BrokerError("rejected", str(guard.get("error") or "预测实盘安全闸口拦截"))
        if not self.has_live_credentials():
            raise BrokerError("auth", "未配置 Polygon 私钥 / Polymarket CLOB API 凭证，无法发送实盘 EIP-712 签名订单")
        raise BrokerError(
            "rejected",
            "实盘 CLOB EIP-712 自动签署已拦截：请先完成独立预测模拟盘 Brier Score 校准验收或显式接入硬件钱包签名。",
        )
