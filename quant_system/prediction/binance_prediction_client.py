"""币安官方预测市场（Binance Prediction Trading API）只读行情与检索适配器。

接口文档对应币安 Web3 Prediction 命名空间：
- Base URL: https://api.binance.com
- 市场列表: GET /sapi/v1/w3w/wallet/prediction/market/list
- 关键词搜索: GET /sapi/v1/w3w/wallet/prediction/market/search

安全与降级保证：
- 仅使用安全金库中已解封的币安 API Key 执行标准 HMAC-SHA256 签名；
- 若用户尚未解封金库、未配置密钥、或未在币安 App 开通 Prediction Account / Prediction Trading 权限，
  返回结构化 `status` 与中文开通指引，绝不抛未捕获异常阻断预测市场面板运行。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.broker.base import BrokerError
from quant_system.secrets_store import get_secret
from quant_system.venues.base import (
    TransportFn,
    get_cached_time_offset_ms,
    make_json_transport,
    to_float,
)
from quant_system.venues.crypto_protocol import (
    BINANCE_SPOT_FALLBACK_BASES,
    DEFAULT_BINANCE_BASE_URL as DEFAULT_BINANCE_PREDICTION_BASE,
    datetime_to_epoch_ms,
    execute_binance_signed_request,
    sign_binance_hmac_sha256 as binance_hmac_sha256,
    sync_binance_server_time,
    unwrap_binance_payload,
)


def _extract_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("data", "markets", "list", "rows", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                for sub_k in ("list", "markets", "rows", "items", "records"):
                    sub_v = val.get(sub_k)
                    if isinstance(sub_v, list):
                        return [x for x in sub_v if isinstance(x, dict)]
    return []


def _normalize_binance_prediction_market(raw: dict[str, Any], ref_now: datetime) -> dict[str, Any] | None:
    mid = str(raw.get("marketId") or raw.get("id") or raw.get("symbol") or raw.get("slug") or "").strip()
    title = str(raw.get("title") or raw.get("question") or raw.get("name") or raw.get("marketName") or "").strip()
    if not mid or not title:
        return None

    # 解析隐含概率（支持 yesPrice / upPrice / impliedProbability / outcomes 数组等多种字段）
    p_yes = to_float(
        raw.get("yesPrice")
        or raw.get("upPrice")
        or raw.get("impliedProbability")
        or raw.get("yesProb")
        or raw.get("lastPrice"),
        -1.0,
    )
    p_no = to_float(raw.get("noPrice") or raw.get("downPrice") or raw.get("noProb"), -1.0)
    outcome_yes = "Up" if any(k in title.lower() for k in ("up or down", "up/down", "higher")) else "Yes"
    outcome_no = "Down" if outcome_yes == "Up" else "No"

    outcomes = raw.get("outcomes") or raw.get("options")
    if isinstance(outcomes, list) and len(outcomes) >= 2:
        o0, o1 = outcomes[0], outcomes[1]
        if isinstance(o0, dict) and isinstance(o1, dict):
            outcome_yes = str(o0.get("name") or o0.get("label") or outcome_yes)
            outcome_no = str(o1.get("name") or o1.get("label") or outcome_no)
            if p_yes < 0:
                p_yes = to_float(o0.get("price") or o0.get("probability"), -1.0)
            if p_no < 0:
                p_no = to_float(o1.get("price") or o1.get("probability"), -1.0)

    if p_yes > 1.0 and p_yes <= 100.0:
        p_yes /= 100.0
    if p_no > 1.0 and p_no <= 100.0:
        p_no /= 100.0
    if not (0.01 <= p_yes <= 0.99):
        p_yes = 0.50
    if not (0.01 <= p_no <= 0.99):
        p_no = round(1.0 - p_yes, 4)

    end_raw = raw.get("endTime") or raw.get("endDate") or raw.get("settleTime") or raw.get("expireTime") or ""
    end_str = ""
    sec_left = 86_400.0
    if isinstance(end_raw, (int, float)) and float(end_raw) > 1e9:
        ts_sec = float(end_raw) / 1000.0 if float(end_raw) > 1e12 else float(end_raw)
        end_dt = datetime.fromtimestamp(ts_sec, tz=timezone.utc)
        end_str = end_dt.isoformat(timespec="seconds")
        sec_left = max(1.0, (end_dt - ref_now).total_seconds())
    elif isinstance(end_raw, str) and end_raw.strip():
        end_str = end_raw.strip()[:19]
        try:
            end_dt = datetime.fromisoformat(end_raw.strip().replace("Z", "+00:00")).astimezone(timezone.utc)
            sec_left = max(1.0, (end_dt - ref_now).total_seconds())
        except ValueError:
            pass

    vol = to_float(raw.get("volume24h") or raw.get("volume") or raw.get("totalVolume"), 0.0)
    liq = to_float(raw.get("liquidity") or raw.get("poolSize") or raw.get("openInterest"), 0.0)
    slug = str(raw.get("slug") or mid)
    low_t = f"{title} {slug}".lower()

    is_short = any(k in low_t for k in ("5m", "5 min", "5-min", "15m", "15 min", "15-min", "up or down", "up-or-down"))
    interval_sec = 300 if ("5m" in low_t or "5 min" in low_t or "5-min" in low_t) else (900 if ("15m" in low_t or "15 min" in low_t) else 3600)
    underlying = ""
    for coin, sym in (("btc", "BTCUSDT"), ("bitcoin", "BTCUSDT"), ("eth", "ETHUSDT"), ("ethereum", "ETHUSDT"), ("sol", "SOLUSDT"), ("solana", "SOLUSDT"), ("xrp", "XRPUSDT")):
        if coin in low_t:
            underlying = sym
            break

    return {
        "market_id": f"bn_{mid}",
        "condition_id": mid,
        "venue": "binance_prediction",
        "event_title": title,
        "question": title,
        "slug": slug,
        "category": str(raw.get("category") or "Binance Prediction"),
        "end_date": end_str,
        "event_start_utc": str(raw.get("startTime") or raw.get("startDate") or ""),
        "days_to_expiry": round(max(0.001, sec_left / 86_400.0), 3),
        "seconds_to_expiry": int(round(sec_left)),
        "horizon_tag": "CRYPTO_SHORT" if is_short else "NEAR_TERM",
        "is_crypto_short": bool(is_short and underlying),
        "short_interval_sec": interval_sec if is_short else 0,
        "underlying_symbol": underlying,
        "is_multi_outcome": False,
        "sibling_count": 1,
        "outcome_yes": outcome_yes,
        "outcome_no": outcome_no,
        "market_prob_yes": round(p_yes, 4),
        "market_prob_no": round(p_no, 4),
        "best_bid_yes": round(max(0.01, p_yes - 0.005), 4),
        "best_ask_yes": round(min(0.99, p_yes + 0.005), 4),
        "spread_prob": 0.01,
        "volume_usd": round(vol, 2),
        "liquidity_usd": round(liq, 2),
        "clob_token_yes": "",
        "clob_token_no": "",
        "description": str(raw.get("description") or "币安官方预测市场合约")[:400],
    }


class BinancePredictionClient:
    """币安官方 Prediction Trading REST 客户端（只读列表与关键词搜索）。"""

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = DEFAULT_BINANCE_PREDICTION_BASE,
        timeout: float = 8.0,
        transport: TransportFn | None = None,
    ) -> None:
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.base_url = str(base_url or DEFAULT_BINANCE_PREDICTION_BASE).strip().rstrip("/")
        self.timeout = max(2.0, float(timeout))
        self._has_custom_transport = transport is not None
        cached_off = get_cached_time_offset_ms("binance_spot") if not self._has_custom_transport else None
        self._time_offset_ms: int = cached_off if cached_off is not None else 0
        self._time_synced: bool = cached_off is not None
        self._transport = transport or make_json_transport(venue_label="Binance Prediction")

    def _set_base_url(self, base: str) -> None:
        self.base_url = base

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 8.0,
        transport: TransportFn | None = None,
    ) -> BinancePredictionClient:
        key = get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path)
        sec = get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path)
        return cls(api_key=key, api_secret=sec, timeout=timeout, transport=transport)

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def sync_server_time(self, *, now: datetime | None = None) -> int:
        """委托统一协议层向 /api/v3/time 校准服务器时钟偏移，根治 -1021 拒签。"""
        clock_fn = (lambda: now) if now is not None else None
        self._time_offset_ms = sync_binance_server_time(
            self._transport,
            self.base_url,
            "/api/v3/time",
            timeout=min(4.0, self.timeout),
            cache_key="binance_spot",
            clock=clock_fn,
            persist_cache=not self._has_custom_transport,
            fallback_bases=BINANCE_SPOT_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
            default_offset_ms=self._time_offset_ms,
        )
        self._time_synced = True
        return self._time_offset_ms

    def _signed_get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
    ) -> Any:
        ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        clock_fn = (lambda: ref) if now is not None else (lambda: datetime.now(timezone.utc))
        sync_cb = lambda: self.sync_server_time(now=ref if now is not None else None)
        return execute_binance_signed_request(
            self._transport,
            "GET",
            self.base_url,
            path,
            api_key=self._api_key,
            api_secret=self._api_secret,
            timestamp_ms_fn=lambda: datetime_to_epoch_ms(clock_fn()) + self._time_offset_ms,
            recv_window=10000,
            params=params,
            timeout=self.timeout,
            venue_label="Binance Prediction",
            fallback_bases=BINANCE_SPOT_FALLBACK_BASES,
            resync_fn=sync_cb,
            pre_sync_fn=sync_cb if not self._time_synced else None,
            cache_key="binance_spot",
            clear_cache_on_drift=not self._has_custom_transport,
            on_base_switch=self._set_base_url,
            unwrap_fn=lambda p: unwrap_binance_payload(p, venue_label="Binance Prediction"),
        )

    def fetch_markets(
        self,
        *,
        query: str = "",
        limit: int = 30,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """拉取或搜索币安官方预测市场，返回 `{ok, status, message, markets}`。"""
        ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if not self.has_credentials():
            return {
                "ok": False,
                "status": "NO_CREDENTIALS",
                "message": "币安官方 Prediction Trading 接口需已解封金库中的币安 API Key（并在币安开通 Web3 Prediction Trading 权限）；当前已自动无缝展示免密钥 5m/15m 加密涨跌盘。",
                "markets": [],
            }

        clean_q = str(query or "").strip()
        endpoint = (
            "/sapi/v1/w3w/wallet/prediction/market/search"
            if clean_q
            else "/sapi/v1/w3w/wallet/prediction/market/list"
        )
        req_params: dict[str, Any] = (
            {"query": clean_q, "limit": max(5, min(60, int(limit)))}
            if clean_q
            else {"limit": max(5, min(60, int(limit)))}
        )
        try:
            payload = self._signed_get(endpoint, req_params, now=ref_now)
            raw_rows = _extract_rows(payload)
            norm: list[dict[str, Any]] = []
            for row in raw_rows:
                item = _normalize_binance_prediction_market(row, ref_now)
                if item is not None:
                    norm.append(item)
            return {
                "ok": True,
                "status": "CONNECTED",
                "message": f"币安官方预测市场已连通，拉取 {len(norm)} 个事件合约",
                "markets": norm[: max(1, int(limit))],
            }
        except BrokerError as err:
            if err.category in {"auth", "rejected"}:
                return {
                    "ok": False,
                    "status": "PERMISSION_OR_REGION_BLOCKED",
                    "message": f"币安预测接口返回：{err}（请确认币安 API Key 已勾选 Prediction Trading 并开通 Web3 Prediction 账户）",
                    "markets": [],
                }
            return {
                "ok": False,
                "status": "API_UNAVAILABLE",
                "message": f"币安官方预测接口暂不可用（{err}）；已无缝保留免密钥 5m/15m 实时加密涨跌盘口。",
                "markets": [],
            }
        except Exception as err:  # noqa: BLE001
            return {
                "ok": False,
                "status": "API_ERROR",
                "message": f"币安官方预测接口请求异常 ({type(err).__name__})；已无缝保留免密钥 5m/15m 实时加密涨跌盘口。",
                "markets": [],
            }
