"""币安官方预测市场（Binance Web3 Prediction Trading API）双轨查询、只读体检与下单适配客户端。

接口文档对应币安 Web3 Prediction 命名空间（Base URL: https://api.binance.com）：
- 钱包列表: GET /sapi/v1/w3w/wallet/prediction/wallet/list
- 支付余额: GET /sapi/v1/w3w/wallet/prediction/balance/payment-options
- 限额状态: GET /sapi/v1/w3w/wallet/prediction/quota/limit/status
- 市场列表: GET /sapi/v1/w3w/wallet/prediction/market/list
- 关键词搜索: GET /sapi/v1/w3w/wallet/prediction/market/search
- 订单簿: GET /sapi/v1/w3w/wallet/prediction/order-book
- 获取报价: POST /sapi/v1/w3w/wallet/prediction/trade/get-quote
- 提交订单束: POST /sapi/v1/w3w/wallet/prediction/trade/place-order-bundle（默认 dry_run=True）

安全与降级保证：
- 复用本地安全金库中已解封的 `binance_api_key` / `binance_api_secret` 执行统一协议层 HMAC-SHA256 签名；
- 所有只读探针接口 100% 零下单；若未开通 PREDICTION_TRADE 权限或遭遇地区限制，返回结构化诊断提示，绝不抛未捕获异常。
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.broker.base import BrokerError
from quant_system.engine.journal import sanitize_text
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


def _mask_address(addr: str) -> str:
    s = str(addr or "").strip()
    if len(s) <= 12:
        return s
    return f"{s[:6]}…{s[-4:]}"


def _extract_rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if isinstance(payload, dict):
        for key in ("data", "markets", "wallets", "options", "list", "rows", "items"):
            val = payload.get(key)
            if isinstance(val, list):
                return [x for x in val if isinstance(x, dict)]
            if isinstance(val, dict):
                for sub_k in ("list", "markets", "wallets", "options", "rows", "items", "records"):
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


def _classify_binance_pred_error(err_text: str) -> str:
    low = str(err_text or "").lower()
    if "451" in low or "restricted" in low or "region" in low:
        return "地区/网络出口受限 (HTTP 451)：当前节点无法访问币安预测接口，请切换合规地区代理后重试。"
    if "401" in low or "-2015" in low or "permission" in low or "api-key" in low or "auth" in low:
        return "权限或签名校验未通过：请确认币安 API Key 已勾选「预测交易 (PREDICTION_TRADE)」权限，且本机出口 IP 在白名单内。"
    if "404" in low:
        return "接口返回 404：请确认币安账号已在 App 开通 Web3 Prediction 账户。"
    return f"币安预测接口请求异常：{sanitize_text(err_text)}"


class BinancePredictionClient:
    """币安官方 Prediction Trading REST 客户端（钱包/余额/市场只读探针与报价/下单封装）。"""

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

    def _signed_request(
        self,
        method: str,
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
            method.upper(),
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

    def _signed_get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        now: datetime | None = None,
    ) -> Any:
        return self._signed_request("GET", path, params, now=now)

    # ---------- 只读查询接口 ----------

    def list_wallets(self, *, now: datetime | None = None) -> dict[str, Any]:
        """查询当前账号下已开通的币安 Web3 预测钱包列表。"""
        if not self.has_credentials():
            return {"ok": False, "code": "MISSING_BINANCE_CREDENTIALS", "wallets": [], "error": "未配置币安 API Key / Secret"}
        try:
            payload = self._signed_get("/sapi/v1/w3w/wallet/prediction/wallet/list", now=now)
            rows = _extract_rows(payload)
            wallets = []
            for r in rows:
                addr = str(r.get("address") or r.get("walletAddress") or r.get("evmAddress") or "").strip()
                wallets.append({
                    "address_masked": _mask_address(addr),
                    "chain": str(r.get("chain") or r.get("network") or r.get("chainId") or "BSC"),
                    "status": str(r.get("status") or "ACTIVE"),
                })
            return {"ok": True, "wallets": wallets, "raw_count": len(rows)}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "wallets": [], "error": sanitize_text(str(err)), "diagnostic": _classify_binance_pred_error(str(err))}

    def get_payment_options(self, *, now: datetime | None = None) -> dict[str, Any]:
        """查询币安 Web3 预测交易可用支付资产与余额选项。"""
        if not self.has_credentials():
            return {"ok": False, "code": "MISSING_BINANCE_CREDENTIALS", "payment_options": [], "error": "未配置币安 API Key / Secret"}
        try:
            payload = self._signed_get("/sapi/v1/w3w/wallet/prediction/balance/payment-options", now=now)
            rows = _extract_rows(payload)
            opts = [
                {
                    "asset": str(r.get("asset") or r.get("symbol") or r.get("currency") or "USDT"),
                    "available": str(r.get("available") or r.get("availableBalance") or r.get("balance") or "0"),
                }
                for r in rows
            ]
            return {"ok": True, "payment_options": opts}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "payment_options": [], "error": sanitize_text(str(err)), "diagnostic": _classify_binance_pred_error(str(err))}

    def get_quota_status(self, *, now: datetime | None = None) -> dict[str, Any]:
        """查询币安 Web3 预测账户风控限额状态。"""
        if not self.has_credentials():
            return {"ok": False, "code": "MISSING_BINANCE_CREDENTIALS", "error": "未配置币安 API Key / Secret"}
        try:
            payload = self._signed_get("/sapi/v1/w3w/wallet/prediction/quota/limit/status", now=now)
            return {"ok": True, "quota": payload}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "error": sanitize_text(str(err)), "diagnostic": _classify_binance_pred_error(str(err))}

    def get_order_book(self, market_id: str, *, outcome_id: str | None = None, now: datetime | None = None) -> dict[str, Any]:
        """查询指定币安预测市场的 L2 盘口深度。"""
        if not self.has_credentials():
            return {"ok": False, "code": "MISSING_BINANCE_CREDENTIALS", "error": "未配置币安 API Key / Secret"}
        params: dict[str, Any] = {"marketId": str(market_id).strip()}
        if outcome_id:
            params["outcomeId"] = str(outcome_id).strip()
        try:
            payload = self._signed_get("/sapi/v1/w3w/wallet/prediction/order-book", params, now=now)
            return {"ok": True, "order_book": payload}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "error": sanitize_text(str(err)), "diagnostic": _classify_binance_pred_error(str(err))}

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

    # ---------- 报价与下单接口（严守默认 dry_run=True） ----------

    def get_quote(
        self,
        *,
        market_id: str,
        outcome_id: str,
        side: str = "BUY",
        amount_usd: float = 5.0,
        order_type: str = "LIMIT",
        limit_price: float | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """向币安 Web3 预测交易请求实时报价（返回 quoteId，不会扣款）。"""
        if not self.has_credentials():
            return {"ok": False, "code": "MISSING_BINANCE_CREDENTIALS", "error": "未配置币安 API Key / Secret"}
        norm_type = "MARKET" if str(order_type or "").strip().upper() == "MARKET" else "LIMIT"
        body: dict[str, Any] = {
            "marketId": str(market_id).strip(),
            "outcomeId": str(outcome_id).strip(),
            "side": str(side or "BUY").strip().upper(),
            "orderType": norm_type,
            "amount": str(round(max(1.0, float(amount_usd)), 4)),
        }
        if norm_type == "LIMIT" and limit_price is not None:
            body["price"] = str(round(max(0.01, min(0.99, float(limit_price))), 4))
        try:
            payload = self._signed_request("POST", "/sapi/v1/w3w/wallet/prediction/trade/get-quote", params=body, now=now)
            return {"ok": True, "quote": payload}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "error": sanitize_text(str(err)), "diagnostic": _classify_binance_pred_error(str(err))}

    def place_order_bundle(
        self,
        *,
        quote_id: str,
        wallet_address: str,
        order_type: str = "LIMIT",
        dry_run: bool = True,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """提交币安 Web3 预测订单束；默认 `dry_run=True` 仅演练结构、严禁静默广播实盘委托。"""
        norm_type = "MARKET" if str(order_type or "").strip().upper() == "MARKET" else "LIMIT"
        body = {
            "quoteId": str(quote_id or "").strip(),
            "walletAddress": str(wallet_address or "").strip(),
            "orderType": norm_type,
        }
        if dry_run:
            return {
                "ok": True,
                "dry_run": True,
                "endpoint": "/sapi/v1/w3w/wallet/prediction/trade/place-order-bundle",
                "order_type": norm_type,
                "wallet_masked": _mask_address(body["walletAddress"]),
                "quote_id": body["quoteId"],
                "message": "DRY_RUN 演练通过，未广播真实订单。",
            }
        if not self.has_credentials():
            return {"ok": False, "code": "MISSING_BINANCE_CREDENTIALS", "error": "未配置币安 API Key / Secret"}
        if not body["quoteId"] or not body["walletAddress"]:
            return {"ok": False, "code": "INVALID_ORDER_ARGS", "error": "缺少 quoteId 或 walletAddress"}
        try:
            payload = self._signed_request(
                "POST",
                "/sapi/v1/w3w/wallet/prediction/trade/place-order-bundle",
                params=body,
                now=now,
            )
            return {"ok": True, "dry_run": False, "result": payload}
        except Exception as err:  # noqa: BLE001
            return {"ok": False, "dry_run": False, "error": sanitize_text(str(err)), "diagnostic": _classify_binance_pred_error(str(err))}

    # ---------- 只读账号就绪度体检 ----------

    def probe_account_readiness(self, *, limit: int = 10, now: datetime | None = None) -> dict[str, Any]:
        """100% 只读实测币安预测钱包、支付余额选项与活跃盘口，绝不下单、绝不泄露密钥明文。"""
        if not self.has_credentials():
            return {
                "ok": False,
                "code": "MISSING_BINANCE_CREDENTIALS",
                "wallet_count": 0,
                "wallets": [],
                "payment_options": [],
                "market_count": 0,
                "sample_markets": [],
                "diagnostic": "尚未配置币安 API Key / Secret（请先解封安全金库并在上方 Binance 渠道保存凭据）。",
            }

        w_res = self.list_wallets(now=now)
        p_res = self.get_payment_options(now=now)
        m_res = self.fetch_markets(limit=limit, now=now)

        wallets = list(w_res.get("wallets") or [])
        pays = list(p_res.get("payment_options") or [])
        markets = list(m_res.get("markets") or [])
        sample_markets = [
            {
                "market_id": m.get("market_id"),
                "title": m.get("event_title") or m.get("question"),
                "category": m.get("category"),
                "status": m.get("horizon_tag") or "LIVE",
                "market_prob_yes": m.get("market_prob_yes"),
            }
            for m in markets[: max(1, int(limit))]
        ]

        any_ok = bool(w_res.get("ok") or m_res.get("ok"))
        if any_ok:
            diag = (
                f"币安 Web3 预测只读连通成功：发现 {len(wallets)} 个预测钱包、"
                f"{len(pays)} 项支付资产、{len(markets)} 个活跃盘口。"
            )
        else:
            diag = str(
                w_res.get("diagnostic")
                or m_res.get("message")
                or p_res.get("diagnostic")
                or "无法连通币安 Web3 预测接口，请检查 PREDICTION_TRADE 权限与网络区域。"
            )

        return {
            "ok": any_ok,
            "wallet_count": len(wallets),
            "wallets": wallets,
            "payment_options": pays,
            "market_count": len(markets),
            "sample_markets": sample_markets,
            "diagnostic": diag,
            "checks": {
                "wallets_ok": bool(w_res.get("ok")),
                "payment_options_ok": bool(p_res.get("ok")),
                "markets_ok": bool(m_res.get("ok")),
            },
        }


__all__ = [
    "DEFAULT_BINANCE_PREDICTION_BASE",
    "BinancePredictionClient",
    "binance_hmac_sha256",
]
