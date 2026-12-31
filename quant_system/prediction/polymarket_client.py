"""Polymarket Gamma 与 CLOB 订单簿纯标准库客户端（只读事件扫描 + L2 盘口价差读取 + 小额实盘适配底座）。"""

from __future__ import annotations

import concurrent.futures
import json
import math
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from quant_system.broker.base import BrokerError
from quant_system.venues.base import TransportFn, decode_transport_result, make_json_transport, to_float

_PAGE_POOL = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix="prediction-page")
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


def _market_identity(market: dict, event: dict | None = None) -> dict[str, str] | None:
    """保留真实父事件和条件编号。歧义不猜测，缺失不以市场号填充。"""
    nested = market.get("events") or []
    if not isinstance(nested, list) or any(not isinstance(e, dict) for e in nested):
        return None
    ids = [(event or {}).get("id"), market.get("eventId"), market.get("event_id"), *(e.get("id") for e in nested)]
    condition = market.get("conditionId")
    if any(x is not None and type(x) not in (int, str) for x in [*ids, condition]):
        return None
    parents = {str(x).strip() for x in ids if x and str(x).strip()}
    if len(parents) > 1:
        return None
    return {"event_id": next(iter(parents), ""), "condition_id": str(condition or "").strip()}


def _resolution_identity(data: dict, received: datetime) -> dict[str, str] | None:
    """保留官方回包中的双边代币和时点。显式字段有误时不能降级成缺省。"""
    from quant_system.engine.paper_validation import evidence_time

    identity = _market_identity(data)
    if identity is None:
        return None
    if "condition_id" in data and (
        type(data["condition_id"]) not in (int, str) or str(data["condition_id"]).strip() != identity["condition_id"]
    ):
        return None
    if "clobTokenIds" in data:
        tokens = _parse_json_list(data["clobTokenIds"])
        if len(tokens) != 2 or any(type(t) not in (str, int) or not str(t).strip() for t in tokens):
            return None
        yes, no = (str(t).strip() for t in tokens)
        if yes == no:
            return None
        identity.update(clob_token_yes=yes, clob_token_no=no)
    for key, field in (("eventStartTime", "event_start_utc"), ("endDate", "end_date"), ("closedTime", "closed_utc")):
        if key not in data:
            continue
        # 关盘时间还会采用空格分隔的带时区格式，如 2024-03-02 02:15:30+00。
        raw = str(data[key]).strip().replace(" ", "T", 1)
        if raw[-3:-2] in ("+", "-") and raw[-2:].isdigit():
            raw += ":00"
        stamp = evidence_time(raw).astimezone(timezone.utc)
        if stamp > received:
            return None
        identity[field] = stamp.isoformat()
    return identity


def visible_book(book: dict | None, token: str, condition: str, now: datetime) -> dict | None:
    if now.utcoffset() is None:
        return None
    return _visible_at(book, token, condition, now.timestamp())


def visible_book_now(book: dict | None, token: str, condition: str) -> dict | None:
    # 实时预览与收包使用同一精度，避免转换为微秒后把刚收到的帧判为未来。
    return _visible_at(book, token, condition, time.time())


def _visible_at(book: dict | None, token: str, condition: str, cutoff: float) -> dict | None:
    """无法归属、未来或过期的盘口不能参与决策。缺证明的旧样本只供诊断。"""
    from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

    if not isinstance(book, dict) or not token:
        return None
    if (book.get("token_id", token) != token or book.get("asset_id", token) != token
            or (book.get("market") and condition and book["market"] != condition)):
        return None
    stamp, received = book.get("book_ts"), book.get("book_received_ts")
    if "timestamp" in book:
        raw = str(book["timestamp"])
        if (not raw.isascii() or not raw.isdecimal() or len(raw) not in (10, 13)
                or stamp != int(raw) / (1000 if len(raw) == 13 else 1)):
            return None
    fetched = book.get("fetched_at_ts", received)
    if (received is not None and fetched != received
            or any(t is not None and (type(t) not in (int, float) or not 0 <= cutoff-t <= DEFAULT_MAX_BOOK_AGE_SEC)
                   for t in (stamp, received, fetched))
            or stamp is not None and received is not None and stamp > received):
        return None
    verified = (book.get("book_verified") is True and book.get("token_id") == token
                and bool(condition) and book.get("market") == condition
                and stamp is not None and received is not None and 0 < stamp <= received)
    return {**book, "book_verified": verified}


def book_evidence(book: dict | None) -> dict:
    if not book or book.get("book_verified") is not True:
        return {"book_verified": False, "book_received_ts": None, "book_ts": None}
    return {k: book[k] for k in ("book_verified", "book_received_ts", "book_ts")}


def _book_levels(levels: Any, *, reverse: bool) -> list[tuple[float, float]]:
    """按原始精度校验档位。相同价格只能出现一次，禁止靠四舍五入补齐深度。"""
    if not isinstance(levels, (list, tuple)):
        raise ValueError("盘口档位格式错误")
    out = {}
    for level in levels:
        if isinstance(level, dict):
            raw = level.get("price"), level.get("size")
        elif isinstance(level, (list, tuple)) and len(level) == 2:
            raw = level
        else:
            raise ValueError("盘口档位缺失")
        try:
            price, size = (float(v) for v in raw)
            if (not 0.001 <= price <= 0.999 or not 0 < size < math.inf or price in out
                    or any(Decimal(str(v)) != Decimal(str(float(v))) for v in raw)):
                raise ValueError("盘口价格或数量无效")
        except (TypeError, OverflowError, InvalidOperation) as exc:
            raise ValueError("盘口数值无效") from exc
        out[price] = size
    return sorted(out.items(), reverse=reverse)


def snapshot_book(book: dict | None) -> dict | None:
    """只保留定价、复核所需的原始档位与来源，不从另一方向或显示值补盘口。"""
    if not book or book.get("book_source", "CLOB_L2") != "CLOB_L2":
        return None
    try:
        bids = _book_levels(book.get("bids", []), reverse=True)
        asks = _book_levels(book.get("asks", []), reverse=False)
    except ValueError:
        return None
    bid = bids[0][0] if bids else 0.0
    ask = asks[0][0] if asks else 1.0
    if (not (bids or asks) or bid >= ask or book.get("best_bid", bid) != bid
            or book.get("best_ask", ask) != ask):
        return None
    return {
        **{k: book[k] for k in ("token_id", "market", "book_received_ts", "book_ts", "book_source") if k in book},
        "book_verified": book.get("book_verified") is True,
        "best_bid": bid, "best_ask": ask,
        "bids": [{"price": p, "size": s} for p, s in bids[:10]],
        "asks": [{"price": p, "size": s} for p, s in asks[:10]],
        "bid_depth_usd": sum(p * s for p, s in bids[:5]),
        "ask_depth_usd": sum(p * s for p, s in asks[:5]),
    }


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
    side_u = str(side).strip().upper()
    if not isinstance(book, dict) or side_u not in ("BUY", "SELL"):
        return {"ok": False, "book_source": "NONE", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}

    try:
        stake_f = float(stake_usd if stake_usd is not None else 25.0)
        shares_f = float(shares if shares is not None else 0.0)
    except (TypeError, ValueError):
        return {"ok": False, "book_source": "NON_FINITE_INPUT", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}
    if (not (math.isfinite(stake_f) and math.isfinite(shares_f)) or stake_f < 0.0 or shares_f < 0.0
            or isinstance(stake_usd, bool) or isinstance(shares, bool)
            or (stake_f if side_u == "BUY" else shares_f) <= 0):
        return {"ok": False, "book_source": "NON_FINITE_INPUT", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}

    try:
        bids = _book_levels(book.get("bids", []), reverse=True)
        asks = _book_levels(book.get("asks", []), reverse=False)
    except ValueError:
        return {"ok": False, "book_source": "INVALID_LEVELS", "depth_ok": False, "depth_usd": 0.0, "slippage_bps": 0.0}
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
        target_usd = Decimal(str(stake_f))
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
        for px, sz in asks:
            lv_usd = Decimal(str(px)) * Decimal(str(sz))
            take_usd = min(rem_usd, lv_usd)
            got_shares += float(take_usd) / px
            rem_usd -= take_usd
            if not rem_usd:
                break
        spent_usd = float(target_usd - rem_usd)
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
            "depth_ok": not rem_usd,
            "book_source": "CLOB_L2",
        }

    # SELL（盘中提前平仓砸 bids）
    target_sh = Decimal(str(shares_f))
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
    proceeds = 0.0
    for px, sz in bids:
        take_sh = min(rem_sh, Decimal(str(sz)))
        proceeds += float(take_sh) * px
        rem_sh -= take_sh
        if not rem_sh:
            break
    sold_sh = float(target_sh - rem_sh)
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
        "depth_ok": not rem_sh,
        "book_source": "CLOB_L2",
    }


class _GammaReceipt(dict[str, Any]):
    """仅在默认数据通道收包时创建。普通字典、序列化副本和被改写的回执均不可结算。"""

    def __init__(self, data: dict[str, Any]) -> None:
        super().__init__(data)
        self._received = json.dumps(data, sort_keys=True)

    def unchanged(self) -> bool:
        return self._received == json.dumps(self, sort_keys=True)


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
        self.book_rejection = ""
        self.wait_for_depth = None
        self._instance_short_cache: dict[str, tuple[int, dict[str, Any]]] = {}
        self._transport = transport or make_json_transport(venue_label="Polymarket", max_bytes=12 * 1024 * 1024)
        self._default_transport = None if self._has_custom_transport else self._transport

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

        if now is not None and now.utcoffset() is None:
            return []
        official = self.gamma_url == DEFAULT_POLYMARKET_GAMMA_URL and self._transport is self._default_transport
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
            if not official:
                ent = self._instance_short_cache.get(slug_k)
                if ent is not None and ent[0] > now_sec and ent[1]["observed_ts"] <= ref_now.timestamp():
                    return dict(ent[1])
                return None
            with _SHORT_WIN_CACHE_LOCK:
                ent = _SHORT_WIN_CACHE.get((self.gamma_url, slug_k))
                if ent is not None and ent[0] > now_sec and ent[1]["observed_ts"] <= ref_now.timestamp():
                    return dict(ent[1])
                # 顺手清理过期的旧窗口条目
                if len(_SHORT_WIN_CACHE) > 96:
                    for ck in [k for k, v in _SHORT_WIN_CACHE.items() if v[0] <= now_sec]:
                        _SHORT_WIN_CACHE.pop(ck, None)
            return None

        def _cache_put(slug_k: str, expire_ts: int, item: dict[str, Any]) -> None:
            if not official or self._transport is not self._default_transport:
                self._instance_short_cache[slug_k] = (expire_ts, dict(item))
                return
            with _SHORT_WIN_CACHE_LOCK:
                _SHORT_WIN_CACHE[(self.gamma_url, slug_k)] = (expire_ts, dict(item))

        def _fetch_one(spec: tuple[str, int, int, str]) -> dict[str, Any] | None:
            coin_c, step_s, win_ts, slug = spec
            cached = _cache_get(slug)
            if cached is not None:
                sec_left = win_ts + step_s - ref_now.timestamp()
                if sec_left <= 3:
                    return None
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
                observed = ref_now if now is not None and self._has_custom_transport else datetime.now(timezone.utc)
                if now is not None and observed > ref_now:
                    return None
            except Exception:  # noqa: BLE001
                return None
            if not isinstance(evs, list) or not evs:
                return None
            ev = evs[0] if isinstance(evs[0], dict) else None
            if len(evs) != 1 or not ev or ev.get("closed") or ev.get("slug") != slug:
                return None
            sub = ev.get("markets") if isinstance(ev.get("markets"), list) else []
            if len(sub) != 1 or not isinstance(sub[0], dict):
                return None
            mk = sub[0]
            identity = _market_identity(mk, ev)
            if identity is None or mk.get("closed") or mk.get("archived"):
                return None
            outcomes = [str(x).strip() for x in _parse_json_list(mk.get("outcomes"))]
            prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
            clob_ids = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
            if [x.lower() for x in outcomes] != ["up", "down"] or len(prices) != 2:
                return None
            p_yes = prices[0]
            p_no = prices[1]
            if not (0.01 <= p_yes <= 0.99 and 0.01 <= p_no <= 0.99):
                return None

            start_str = str(mk.get("eventStartTime") or datetime.fromtimestamp(win_ts, tz=timezone.utc).isoformat(timespec="seconds"))
            end_str = str(mk.get("endDate") or ev.get("endDate") or datetime.fromtimestamp(win_ts + step_s, tz=timezone.utc).isoformat(timespec="seconds"))
            try:
                start_dt = datetime.fromisoformat(start_str.replace("Z", "+00:00"))
                end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                if (not start_dt.tzinfo or not end_dt.tzinfo
                        or start_dt.timestamp() != win_ts or end_dt.timestamp() != win_ts + step_s):
                    return None
                sec_left = (end_dt - observed).total_seconds()
            except (ValueError, OverflowError, OSError):
                return None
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
                **identity,
                "observed_ts": observed.timestamp(),
                "event_verified": bool(official and self._transport is self._default_transport
                                       and mk.get("eventStartTime") and (mk.get("endDate") or ev.get("endDate"))),
                "venue": "polymarket",
                "event_title": str(ev.get("title") or title),
                "question": title,
                "slug": slug,
                "category": f"Crypto {tf_lbl} Up/Down",
                "end_date": end_dt.astimezone(timezone.utc).isoformat(),
                "event_start_utc": start_dt.astimezone(timezone.utc).isoformat(),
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

        def page(start: int, count: int):
            params = dict(base_params, limit=count)
            if start:
                params["offset"] = start
            qs = urllib.parse.urlencode(params)
            raw = self._transport("GET", f"{self.gamma_url}/events?{qs}", {}, None, self.timeout)
            return decode_transport_result(raw, "Polymarket Gamma")

        # 前两页并行读取，首屏缩页后按实际偏移重取，禁止跳页。
        second = _PAGE_POOL.submit(page, page_size, page_size) if self._transport is self._default_transport else None
        events: list[dict[str, Any]] = []
        offset = 0
        for page_idx in range(max_pages):
            cur_limit = page_size
            page_events: list[Any] | None = None
            for attempt in range(2):
                try:
                    if second is not None and page_idx == 1 and offset == page_size and cur_limit == page_size:
                        decoded = second.result()
                    else:
                        decoded = page(offset, cur_limit)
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
                identity = _market_identity(mk, ev)
                if identity is None or not mid or mid in seen_ids:
                    continue
                outcomes = [str(x).strip() for x in _parse_json_list(mk.get("outcomes"))]
                prices = [to_float(x, -1.0) for x in _parse_json_list(mk.get("outcomePrices"))]
                clob_ids = [str(x) for x in _parse_json_list(mk.get("clobTokenIds"))]
                if len(outcomes) != 2 or len(prices) != 2 or outcomes[0].lower() == outcomes[1].lower():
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
                        end_dt = datetime.fromisoformat(end_str.replace("Z", "+00:00"))
                        if not end_dt.tzinfo or end_dt <= ref_now:
                            continue
                        end_str = end_dt.astimezone(timezone.utc).isoformat()
                        days_to_expiry = max(0.2, (end_dt - ref_now).total_seconds() / 86400.0)
                    except ValueError:
                        continue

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
                    **identity,
                    "venue": "polymarket",
                    "event_title": ev_title,
                    "question": q_text,
                    "slug": str(mk.get("slug") or ev_slug),
                    "category": ", ".join(ev_tags[:2]),
                    "end_date": end_str,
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

    def _normalize_clob_book(self, tid: str, book: Any) -> dict[str, Any]:
        if not isinstance(book, dict):
            return {}
        if any(str(book[key]).strip() != tid for key in ("asset_id", "token_id") if key in book):
            return {}
        received = time.time()
        stamp = None
        if "timestamp" in book:
            raw = str(book["timestamp"])
            if not raw.isascii() or not raw.isdecimal() or len(raw) not in (10, 13):
                return {}
            stamp = int(raw) / (1000 if len(raw) == 13 else 1)
            from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

            if not 0 <= received-stamp <= DEFAULT_MAX_BOOK_AGE_SEC:
                return {}
        try:
            bids = [{"price": p, "size": s} for p, s in _book_levels(book.get("bids", []), reverse=True)]
            asks = [{"price": p, "size": s} for p, s in _book_levels(book.get("asks", []), reverse=False)]
        except ValueError:
            return {}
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
            "best_bid": best_bid,
            "best_ask": best_ask,
            "midpoint": mid,
            "spread": spread,
            "tick_size": tick_size,
            "fetched_at_ts": received,
            "book_received_ts": received,
            "book_ts": stamp,
            "market": str(book.get("market") or "").strip(),
            "book_verified": (
                self.clob_url == DEFAULT_POLYMARKET_CLOB_URL and not self._has_custom_transport
                and self._transport is self._default_transport
                and stamp is not None and book.get("asset_id") == tid and bool(book.get("market"))
            ),
            "bid_depth_usd": sum(x["price"] * x["size"] for x in bids[:5]),
            "ask_depth_usd": sum(x["price"] * x["size"] for x in asks[:5]),
            "book_source": "CLOB_L2",
        }

    def fetch_clob_book(self, token_id: str, *, timeout: float | None = None) -> dict[str, Any]:
        """读取指定 token 的 CLOB L2 实时多档订单簿（bids/asks、最优价与前 5 档美元深度）。"""
        tid = str(token_id or "").strip()
        if not tid:
            return {}
        self.book_rejection = ""
        budget = float(timeout if timeout is not None else min(4.0, self.timeout))
        deadline = time.monotonic() + budget
        raw = self._transport(
            "GET",
            f"{self.clob_url}/book?{urllib.parse.urlencode({'token_id': tid})}",
            {},
            None,
            budget,
        )
        book = decode_transport_result(raw, "Polymarket CLOB")
        # 手动取价只重读同一合约。交易所时间略超前时错开复查，不改写时间戳。
        if budget >= 6 and time.monotonic() > deadline:
            return {}
        if budget >= 6 and isinstance(book, dict) and book.get("asset_id") == tid and book.get("market"):
            from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC

            condition = book["market"]
            for attempt in range(3):
                if book.get("token_id", tid) != tid:
                    return {}
                stamp = str(book.get("timestamp"))
                if not (len(stamp) in (10, 13) and stamp.isascii() and stamp.isdecimal()):
                    break
                age = time.time() - int(stamp) / (1000 if len(stamp) == 13 else 1)
                if 0 <= age <= DEFAULT_MAX_BOOK_AGE_SEC:
                    break
                self.book_rejection = "BOOK_FUTURE" if age < 0 else "BOOK_STALE"
                # 仅对同一合约的交易所快照作有界复查。
                if attempt and (not book.get("hash") or age < -1.5):
                    return {}
                delay = min(-age + .05, 1.5) if -1.5 <= age < 0 else (0, 0.6, 1.2)[attempt]
                if self.wait_for_depth and age > DEFAULT_MAX_BOOK_AGE_SEC:
                    # 仅预览注册回调。返回空值让路由在取用时再次核实时效、渠道和方向。
                    # 留出一次完整取价的时间。推送的增量只触发复查，不给快照续期。
                    wait = max(0, (deadline - time.monotonic() - 1.25) / (3 - attempt)) if attempt else 0
                    if self.wait_for_depth(tid, condition, wait):
                        return {}
                elif deadline - time.monotonic() < delay + 1:
                    return {}
                elif delay:
                    time.sleep(delay)
                remaining = deadline - time.monotonic()
                if remaining < 1:
                    return {}
                raw = self._transport("POST", f"{self.clob_url}/books", {"Content-Type": "application/json"},
                                      json.dumps([{"token_id": tid}]).encode("utf-8"), remaining)
                rows = decode_transport_result(raw, "Polymarket CLOB")
                if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                        or rows[0].get("asset_id") != tid or rows[0].get("market") != condition
                        or "timestamp" not in rows[0]):
                    return {}
                book = rows[0]
                if time.monotonic() > deadline:
                    return {}
        result = self._normalize_clob_book(tid, book)
        if result:
            self.book_rejection = ""
        elif isinstance(book, dict):
            last = str(book.get("timestamp", ""))
            if last.isascii() and last.isdecimal() and len(last) in (10, 13):
                age = time.time() - int(last) / (1000 if len(last) == 13 else 1)
                from quant_system.prediction.calibration_engine import DEFAULT_MAX_BOOK_AGE_SEC
                self.book_rejection = "BOOK_FUTURE" if age < 0 else "BOOK_STALE" if age > DEFAULT_MAX_BOOK_AGE_SEC else ""
        return result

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
                    seen = set()
                    for bk in books_list:
                        if not isinstance(bk, dict):
                            continue
                        tid = str(bk.get("asset_id") or bk.get("token_id") or "").strip()
                        if tid not in uniq:
                            continue
                        if tid in seen:
                            out.pop(tid, None)
                            continue
                        seen.add(tid)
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
            # 终局只能由精确的端点或各半价格证明。原始正文和内嵌数组均避免先转浮点。
            data = json.loads(raw, parse_float=Decimal) if isinstance(raw, (str, bytes, bytearray)) else raw
            received = datetime.now(timezone.utc)
            if (not isinstance(data, dict) or type(data.get("id")) not in (str, int)
                    or str(data.get("id") or "").strip() != mid):
                return None
            identity = _resolution_identity(data, received)
            outcomes = [str(x).strip() for x in _parse_json_list(data.get("outcomes"))]
            amounts = data.get("outcomePrices")
            if isinstance(amounts, str):
                amounts = json.loads(amounts, parse_float=Decimal)
            # 上游若已解码成浮点数，无法区分原值与舍入后的 0、0.5、1。
            if not isinstance(amounts, list) or len(amounts) != 2 or any(type(x) not in (str, int, Decimal) for x in amounts):
                return None
            prices = [Decimal(x) for x in amounts]
            if (identity is None or [x.lower() for x in outcomes] not in (["yes", "no"], ["up", "down"])
                    or any(not p.is_finite() or not 0 <= p <= 1 for p in prices)):
                return None
            # 关盘和接近端点的价格均不能代替终局裁决。状态冲突时保留待决。
            states = [str(data[k]).strip().lower() for k in ("umaResolutionStatus", "resolutionStatus") if data.get(k)]
            closed = data.get("closed") is True
            resolved = (closed and bool(states) and all(state == "resolved" for state in states)
                        and data.get("resolved", True) is True and data.get("acceptingOrders", False) is False
                        and prices in ([1, 0], [0, 1], [Decimal("0.5"), Decimal("0.5")]))
            payout = float(prices[0]) if resolved else None
            result = {
                "market_id": mid, **identity,
                "received_utc": received.isoformat(timespec="microseconds"),
                "closed": closed,
                "resolved": resolved,
                "is_void": payout == 0.5,
                "payout_yes": payout,
                "outcome_yes_won": payout == 1.0 if payout in (0.0, 1.0) else None,
                "outcome_prices": [float(p) for p in prices],
                "outcome_yes": outcomes[0],
                "outcome_no": outcomes[1],
                "resolution_source": str(data.get("resolutionSource") or ""),
                "question": str(data.get("question") or ""),
            }
            if (resolved and identity["event_id"] and identity["condition_id"]
                    and self.gamma_url == DEFAULT_POLYMARKET_GAMMA_URL
                    and self._transport is self._default_transport):
                return _GammaReceipt(result)
            return result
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
