"""Binance USDⓈ-M 永续合约、欧式期权 (eapi) 与 Alpha 池统一协议与适配器。"""

from __future__ import annotations

import math
import time
from bisect import bisect_right
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from quant_system.broker.base import BrokerError
from quant_system.data.bars import Bar
from quant_system.io_utils import ensure_utc, generate_client_order_id
from quant_system.venues.base import (
    TransportFn,
    decode_transport_result,
    get_cached_time_offset_ms,
    ms_to_utc,
    to_float,
)
from quant_system.venues.crypto_protocol import (
    DEFAULT_BINANCE_FAPI_URL,
    datetime_to_epoch_ms,
    execute_binance_signed_request,
    execute_public_request,
    format_decimal as _fmt_decimal,
    sign_binance_hmac_sha256 as binance_hmac_sha256,  # noqa: F401
    sync_binance_server_time,
    unwrap_binance_payload,
)
from quant_system.venues.perps.base import (
    PERP_TERMINAL_ORDER_STATUSES,
    BaseOmniPerpAdapter,
    ExchangeProfile,
    OrderBookImbalance,
    compute_orderbook_imbalance,
    confirmed_stop_id,
    format_step_value,
    is_order_not_found_error,
    normalize_open_order_record,
    normalize_perp_client_order_id,
    observed_funding_pct,
    observed_perp_prices,
    parse_bool_flag,
    unconfigured_account_summary,
)

DEFAULT_BINANCE_EAPI_URL = "https://eapi.binance.com"
DEFAULT_BINANCE_ALPHA_URL = (
    "https://www.binance.com/bapi/defi/v1/public/wallet-direct/buw/wallet/cex/alpha/all/token/list"
)
MAX_HARD_LEVERAGE = 30
HARD_MAX_LEVERAGE = MAX_HARD_LEVERAGE
_ANNUALIZED_FUNDING_MULT = 3.0 * 365.0 * 100.0
_FUNDING_INFO_TTL_SEC = 900.0
_CLOSED_FUNDING: dict[str, tuple[tuple[int, int, int], int, tuple[float, ...]]] = {}

BINANCE_PROFILE = ExchangeProfile(
    venue_id="binance",
    display_name="Binance",
    display_name_zh="币安",
    domain="crypto",
    perp_api_label="USD-M Perpetual (fapi)",
    supports_perpetuals=True,
    supports_tradfi_perps=True,
    supports_options=True,
    supports_alpha_pool=True,
    supports_funding_arb=True,
    maker_fee_bps=2.0,
    taker_fee_bps=5.0,
    default_min_notional_usd=5.0,
)


def _safe_float(v: Any, default: float = 0.0) -> float:
    return to_float(v, default)


def _norm_fapi_symbol(symbol: str) -> str:
    clean = str(symbol or "").strip().upper().replace("/", "").replace("-", "")
    if clean and not clean.endswith(("USDT", "USDC", "BUSD")):
        clean = f"{clean}USDT"
    return clean


class BinanceFuturesClient(BaseOmniPerpAdapter):
    """币安 USDⓈ-M 永续合约客户端（仅限逐仓 ISOLATED + 原子绑定服务端 STOP_MARKET）。"""

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = DEFAULT_BINANCE_FAPI_URL,
        recv_window: int = 5000,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._init_common(
            base_url=base_url,
            default_url=DEFAULT_BINANCE_FAPI_URL,
            venue_label="Binance USD-M Futures",
            timeout=timeout,
            transport=transport,
            clock=clock,
        )
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.recv_window = max(1000, int(recv_window))
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("binance_futures") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._funding_interval_cache: dict[str, int] = {}
        self._funding_interval_cache_ts: float = 0.0

    def sync_server_time(self) -> int:
        self._time_offset_ms = sync_binance_server_time(
            self._transport,
            self.base_url,
            "/fapi/v1/time",
            timeout=self.timeout,
            cache_key="binance_futures",
            clock=self._clock,
            persist_cache=self._auto_sync_time,
            default_offset_ms=self._time_offset_ms,
        )
        self._time_synced = True
        return self._time_offset_ms

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> BinanceFuturesClient:
        from quant_system.secrets_store import get_secret

        return cls(
            api_key=get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path),
            api_secret=get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path),
            timeout=timeout,
            transport=transport,
        )

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _public_request(self, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None) -> Any:
        return execute_public_request(
            self._transport,
            self.base_url,
            path,
            params,
            timeout=self.timeout,
            venue_label="Binance USD-M Futures",
            unwrap_fn=lambda p: unwrap_binance_payload(p, venue_label="Binance Futures"),
        )

    def _signed_request(self, method: str, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None,
                        *, pre_submit_check: Callable[[], bool] | None = None) -> Any:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Binance API Key / Secret（无法访问合约账户接口）")
        return execute_binance_signed_request(
            self._transport,
            method,
            self.base_url,
            path,
            api_key=self._api_key,
            api_secret=self._api_secret,
            timestamp_ms_fn=lambda: datetime_to_epoch_ms(self._clock()) + self._time_offset_ms,
            recv_window=self.recv_window,
            params=params,
            timeout=self.timeout,
            venue_label="Binance USD-M Futures",
            resync_fn=self.sync_server_time,
            pre_submit_check=pre_submit_check,
            pre_sync_fn=self.sync_server_time if (self._auto_sync_time and not self._time_synced) else None,
            cache_key="binance_futures",
            clear_cache_on_drift=self._auto_sync_time,
            unwrap_fn=lambda p: unwrap_binance_payload(p, venue_label="Binance Futures"),
        )

    def exchange_info(self) -> dict[str, Any]:
        payload = self._public_request("/fapi/v1/exchangeInfo")
        symbols_meta: dict[str, dict[str, Any]] = {}
        by_type: dict[str, list[str]] = {}
        for row in payload.get("symbols") or []:
            if not isinstance(row, dict) or row.get("status") != "TRADING":
                continue
            sym = str(row.get("symbol") or "").upper()
            if not sym:
                continue
            utype = str(row.get("underlyingType") or "COIN").upper()
            tick_size, step_size, min_notional = 0.01, 0.001, 5.0
            for f in row.get("filters") or []:
                ftype = str(f.get("filterType") or "")
                if ftype == "PRICE_FILTER":
                    tick_size = max(1e-9, _safe_float(f.get("tickSize"), 0.01))
                elif ftype == "LOT_SIZE":
                    step_size = max(1e-9, _safe_float(f.get("stepSize"), 0.001))
                elif ftype == "MIN_NOTIONAL":
                    min_notional = max(1.0, _safe_float(f.get("notional"), 5.0))
            symbols_meta[sym] = {
                "symbol": sym,
                "underlying_type": utype,
                "contract_type": str(row.get("contractType") or "PERPETUAL").upper(),
                "base_asset": str(row.get("baseAsset") or ""),
                "quote_asset": str(row.get("quoteAsset") or "USDT"),
                "price_precision": int(row.get("pricePrecision") or 2),
                "quantity_precision": int(row.get("quantityPrecision") or 3),
                "tick_size": tick_size,
                "step_size": step_size,
                "min_notional": min_notional,
                "maint_margin_pct": _safe_float(row.get("maintMarginPercent"), 2.5),
            }
            by_type.setdefault(utype, []).append(sym)
        self._meta_cache = dict(symbols_meta)
        return {
            "total_active": len(symbols_meta),
            "counts_by_type": {k: len(v) for k, v in sorted(by_type.items())},
            "by_type": by_type,
            "symbols": symbols_meta,
        }

    def _get_funding_intervals_map(self) -> dict[str, int]:
        """拉取并轻量缓存 Binance /fapi/v1/fundingInfo 的单标的资金费周期（秒）；失败降级不崩溃且绝不伪造。"""
        now_m = time.monotonic()
        if self._funding_interval_cache and (now_m - self._funding_interval_cache_ts) < _FUNDING_INFO_TTL_SEC:
            return dict(self._funding_interval_cache)
        try:
            rows = self._public_request("/fapi/v1/fundingInfo")
            if isinstance(rows, list):
                parsed: dict[str, int] = {}
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    sym = str(row.get("symbol") or "").strip().upper()
                    raw_h = row.get("fundingIntervalHours")
                    if not sym or raw_h is None or raw_h == "":
                        continue
                    iv_h = _safe_float(raw_h, 0.0)
                    if math.isfinite(iv_h) and iv_h > 0.0:
                        iv_sec = int(round(iv_h * 3600.0))
                        if iv_sec > 0:
                            parsed[sym] = iv_sec
                if parsed:
                    self._funding_interval_cache = parsed
                    self._funding_interval_cache_ts = now_m
                    return dict(parsed)
        except Exception:  # noqa: BLE001
            pass
        return dict(self._funding_interval_cache)

    def settled_funding_4h(
        self, symbol: str, closes_ms: list[int], as_of_ms: int, interval_sec: int | None,
    ) -> list[float] | None:
        """每根收盘只取截至那时的结算费率。末根使用决策时已公布的最后一笔。"""
        if (interval_sec not in (3600, 7200, 14400, 28800) or len(closes_ms) != 360
                or closes_ms[-1] != as_of_ms // 14_400_000 * 14_400_000
                or any(b - a != 14_400_000 for a, b in zip(closes_ms, closes_ms[1:]))):
            return None
        sym = _norm_fapi_symbol(symbol)
        period_ms = interval_sec * 1000
        expected = as_of_ms // period_ms * period_ms
        # 只复用默认公开源的已结算数据。切换数据源、周期或向过去回放时不借用缓存。
        cacheable = self._auto_sync_time and self.base_url == DEFAULT_BINANCE_FAPI_URL
        key = (closes_ms[-1], expected, interval_sec)
        cached = _CLOSED_FUNDING.get(sym) if cacheable else None
        if cached and cached[0] == key and cached[1] <= as_of_ms:
            return list(cached[2])

        cursor = closes_ms[0] - 28_800_000
        times, rates = [], []
        while cursor <= as_of_ms:
            batch = self._public_request("/fapi/v1/fundingRate", {
                "symbol": sym, "startTime": cursor, "endTime": as_of_ms, "limit": 200,
            })
            if not isinstance(batch, list) or len(batch) > 200:
                return None
            for row in batch:
                if (not isinstance(row, dict) or row.get("symbol") != sym
                        or row.get("rateType", "Regular") != "Regular"):
                    return None
                stamp = row.get("fundingTime")
                rate = row.get("fundingRate")
                if (type(stamp) is not int or not cursor <= stamp <= as_of_ms
                        or stamp % 3_600_000 >= 60_000 or observed_funding_pct(rate) is None):
                    return None
                if times:
                    hour = stamp // 3_600_000
                    step = hour - times[-1] // 3_600_000
                    if step not in (1, 2, 4, 8) or hour % step:
                        return None
                times.append(stamp)
                rates.append(float(rate))
                cursor = stamp + 1
            if len(batch) < 200:
                break
        if not times or times[0] > closes_ms[0] or times[-1] // 3_600_000 != expected // 3_600_000:
            return None
        # 一档孤立的长间隔可能是漏报。没有连续结算证据时，不能据此推定周期变长。
        gaps = [b // 3_600_000 - a // 3_600_000 for a, b in zip(times, times[1:])]
        if any(gap > max(before, after) for before, gap, after in zip([0] + gaps, gaps, gaps[1:] + [0])):
            return None
        result = [rates[bisect_right(times, end) - 1] for end in closes_ms[:-1]] + [rates[-1]]
        if cacheable:
            _CLOSED_FUNDING[sym] = (key, as_of_ms, tuple(result))
        return result

    def funding_settlement(self, symbol: str, start_ms: int, end_ms: int) -> tuple[float, float] | None:
        """只取本期已发布的单次资金费百分数与结算标记价。"""
        sym = _norm_fapi_symbol(symbol)
        end_ms = min(end_ms, start_ms + 59_999)
        if end_ms < start_ms:
            return None
        rows = self._public_request("/fapi/v1/fundingRate", {
            "symbol": sym, "startTime": start_ms, "endTime": end_ms, "limit": 2,
        })
        if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
            return None
        row = rows[0]
        stamp, mark = row.get("fundingTime"), row.get("markPrice")
        if (row.get("symbol") != sym or row.get("rateType", "Regular") != "Regular"
                or type(stamp) is not int or not start_ms <= stamp <= end_ms or isinstance(mark, bool)):
            return None
        rate = observed_funding_pct(row.get("fundingRate"))
        price = _safe_float(mark, 0.)
        return (rate, price) if rate is not None and math.isfinite(price) and price > 0 else None

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        params = {"symbol": _norm_fapi_symbol(symbol)} if symbol else None
        payload = self._public_request("/fapi/v1/premiumIndex", params)
        rows = [payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        iv_map = self._get_funding_intervals_map()
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or "").upper()
            if not sym:
                continue
            mark = _safe_float(row.get("markPrice"), 0.0)
            index = _safe_float(row.get("indexPrice"), mark)
            fr = _safe_float(row.get("lastFundingRate"), 0.0)
            basis_bps = ((mark - index) / index * 10000.0) if index > 1e-12 else 0.0
            iv_sec = iv_map.get(sym)
            ann_mult = (86400.0 / float(iv_sec) * 365.0 * 100.0) if (iv_sec and iv_sec > 0) else _ANNUALIZED_FUNDING_MULT
            out[sym] = {
                "symbol": sym,
                "mark_price": mark,
                "index_price": index,
                "basis_bps": round(basis_bps, 2),
                "last_funding_rate": fr,
                "observed_funding_pct": observed_funding_pct(row.get("lastFundingRate")),
                "observed_at_ms": row.get("time"),
                **observed_perp_prices(row.get("markPrice"), row.get("indexPrice")),
                "last_funding_pct": round(fr * 100.0, 4),
                "annualized_funding_pct": round(fr * ann_mult, 2),
                "next_funding_ms": int(_safe_float(row.get("nextFundingTime"), 0.0)),
                "funding_interval_sec": iv_sec,
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        params = {"symbol": _norm_fapi_symbol(symbol)} if symbol else None
        payload = self._public_request("/fapi/v1/ticker/24hr", params)
        rows = [payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        out: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or "").upper()
            if sym:
                out[sym] = {
                    "symbol": sym,
                    "last_price": _safe_float(row.get("lastPrice"), 0.0),
                    "last_trade_id": row.get("lastId"),
                    "observed_at_ms": row.get("closeTime"),
                    "price_change_pct": _safe_float(row.get("priceChangePercent"), 0.0),
                    "quote_volume_usd": _safe_float(row.get("quoteVolume"), 0.0),
                    "high_price": _safe_float(row.get("highPrice"), 0.0),
                    "low_price": _safe_float(row.get("lowPrice"), 0.0),
                }
        return out

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        sym = _norm_fapi_symbol(symbol)
        oi_now, oi_change_pct, oi_usd = 0.0, 0.0, 0.0
        reported_usd = None
        observed_at_ms = None
        try:
            hist = self._public_request(
                "/futures/data/openInterestHist",
                {"symbol": sym, "period": period, "limit": max(2, min(30, int(limit)))},
            )
            if isinstance(hist, list) and len(hist) >= 2:
                first = _safe_float(hist[0].get("sumOpenInterest"), 0.0)
                last = _safe_float(hist[-1].get("sumOpenInterest"), 0.0)
                oi_now = last
                observed_at_ms = hist[-1].get("timestamp")
                oi_usd = _safe_float(hist[-1].get("sumOpenInterestValue"), 0.0)
                if _safe_float(hist[-1].get("sumOpenInterestValue"), -1.0) >= 0.0:
                    reported_usd = oi_usd
                if first > 1e-12:
                    oi_change_pct = (last - first) / first * 100.0
        except Exception:  # noqa: BLE001
            pass
        if oi_now <= 0.0:
            try:
                cur = self._public_request("/fapi/v1/openInterest", {"symbol": sym})
                if isinstance(cur, dict):
                    oi_now = _safe_float(cur.get("openInterest"), 0.0)
                    observed_at_ms = cur.get("time")
                    oi_usd, reported_usd = 0.0, None
            except Exception:  # noqa: BLE001
                pass
        return {
            "symbol": sym,
            "open_interest": round(oi_now, 4),
            "open_interest_usd": round(oi_usd, 2),
            "observed_open_interest_usd": reported_usd,
            "observed_at_ms": observed_at_ms,
            "oi_change_pct": round(oi_change_pct, 3),
            "period": period,
        }

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        sym = _norm_fapi_symbol(symbol)
        try:
            rows = self._public_request(
                "/futures/data/takerlongshortRatio",
                {"symbol": sym, "period": period, "limit": max(1, min(12, int(limit)))},
            )
            if isinstance(rows, list) and rows:
                ratios = [_safe_float(r.get("buySellRatio"), 1.0) for r in rows if isinstance(r, dict)]
                latest = rows[-1] if isinstance(rows[-1], dict) else {}
                buy_vol = sum(_safe_float(r.get("buyVol"), 0.0) for r in rows if isinstance(r, dict))
                sell_vol = sum(_safe_float(r.get("sellVol"), 0.0) for r in rows if isinstance(r, dict))
                agg_ratio = (buy_vol / sell_vol) if sell_vol > 1e-12 else (ratios[-1] if ratios else 1.0)
                return {
                    "symbol": sym,
                    "latest_ratio": round(_safe_float(latest.get("buySellRatio"), 1.0), 4),
                    "window_ratio": round(agg_ratio, 4),
                    "buy_vol": round(buy_vol, 4),
                    "sell_vol": round(sell_vol, 4),
                    "period": period,
                }
        except Exception:  # noqa: BLE001
            pass
        return self._empty_taker(sym, period)

    def klines(
        self,
        symbol: str,
        *,
        interval: str = "1h",
        limit: int = 120,
        closed_only: bool = True,
    ) -> list[Bar]:
        sym = _norm_fapi_symbol(symbol)
        rows = self._public_request(
            "/fapi/v1/klines",
            {"symbol": sym, "interval": interval, "limit": max(5, min(500, int(limit)))},
        )
        now_ms = int(ensure_utc(self._clock()).timestamp() * 1000)
        bars: list[Bar] = []
        for row in rows or []:
            if not isinstance(row, (list, tuple)) or len(row) < 7:
                continue
            close_ms = int(_safe_float(row[6], 0.0))
            if closed_only and close_ms > now_ms:
                continue
            o = _safe_float(row[1], 0.0)
            c = _safe_float(row[4], o)
            if o <= 0.0 or c <= 0.0:
                continue
            bars.append(Bar(
                symbol=sym,
                timestamp=ms_to_utc(row[0], ensure_utc(self._clock())),
                open=o,
                high=_safe_float(row[2], o),
                low=_safe_float(row[3], o),
                close=c,
                volume=_safe_float(row[5], 0.0),
            ))
        return bars

    def account_summary(self) -> dict[str, Any]:
        if not self.has_credentials():
            return unconfigured_account_summary("未配置 Binance API Key / Secret")
        try:
            acct = self._signed_request("GET", "/fapi/v2/account")
        except BrokerError as err:
            msg = str(err)
            is_perm = err.category == "auth" or "-2015" in msg
            out = unconfigured_account_summary(
                "API Key 尚未勾选「允许合约交易/读取」权限或尚未开通币安合约账户（当前为安全隔离状态）。" if is_perm else msg
            )
            out["status"] = "permission_denied" if is_perm else "error"
            out["configured"] = True
            return out
        except Exception as err:  # noqa: BLE001
            out = unconfigured_account_summary(str(err))
            out["status"] = "error"
            out["configured"] = True
            return out

        rows = acct.get("positions") if isinstance(acct, dict) else None
        if not isinstance(rows, list) or any(
            not isinstance(p, dict) or not str(p.get("symbol") or "").strip()
            or not math.isfinite(to_float(p.get("positionAmt"), math.nan)) for p in rows
        ):
            return {**unconfigured_account_summary("合约持仓回报不完整"), "status": "error", "configured": True}
        wallet = _safe_float(acct.get("totalWalletBalance"), 0.0)
        unr = _safe_float(acct.get("totalUnrealizedProfit"), 0.0)
        margin_bal = _safe_float(acct.get("totalMarginBalance"), wallet + unr)
        avail = _safe_float(acct.get("availableBalance"), 0.0)
        maint = _safe_float(acct.get("totalMaintMargin"), 0.0)
        margin_ratio = (maint / margin_bal * 100.0) if margin_bal > 1e-9 else 0.0

        active_pos: list[dict[str, Any]] = []
        for p in rows:
            amt = float(p["positionAmt"])
            if amt == 0:
                continue
            entry = _safe_float(p.get("entryPrice"), 0.0)
            active_pos.append({
                "symbol": str(p.get("symbol") or "").upper(),
                "side": "LONG" if amt > 0 else "SHORT",
                "quantity": abs(amt),
                "signed_qty": amt,
                "entry_price": entry,
                "unrealized_pnl_usd": round(_safe_float(p.get("unRealizedProfit"), 0.0), 4),
                "notional_usd": round(abs(_safe_float(p.get("notional"), amt * entry)), 2),
                "initial_margin_usd": round(_safe_float(p.get("initialMargin"), 0.0), 2),
                "leverage": int(_safe_float(p.get("leverage"), 1.0)),
                "margin_mode": "ISOLATED" if bool(p.get("isolated", False)) else "CROSS",
                "position_side": str(p.get("positionSide") or "BOTH"),
                **({"updateTime": p["updateTime"]} if "updateTime" in p else {}),
            })

        if active_pos:
            try:
                risks = self._signed_request("GET", "/fapi/v2/positionRisk")
                by_sym = {
                    str(r.get("symbol") or "").upper(): r
                    for r in (risks or [])
                    if isinstance(r, dict) and abs(_safe_float(r.get("positionAmt"), 0.0)) > 1e-9
                }
                for p in active_pos:
                    r = by_sym.get(p["symbol"])
                    if r:
                        mark = _safe_float(r.get("markPrice"), p["entry_price"])
                        liq = _safe_float(r.get("liquidationPrice"), 0.0)
                        buf_pct = (abs(mark - liq) / mark * 100.0) if (mark > 0 and liq > 0) else 100.0
                        p["mark_price"] = round(mark, 6)
                        p["liquidation_price"] = round(liq, 6)
                        p["liq_buffer_pct"] = round(buf_pct, 2)
            except Exception:  # noqa: BLE001
                pass

        open_orders_cnt = 0
        try:
            oo = self._signed_request("GET", "/fapi/v1/openOrders")
            if isinstance(oo, list):
                open_orders_cnt = len(oo)
        except Exception:  # noqa: BLE001
            open_orders_cnt = 0

        return {
            "status": "ready",
            "configured": True,
            "wallet_balance_usd": round(wallet, 2),
            "unrealized_pnl_usd": round(unr, 2),
            "margin_balance_usd": round(margin_bal, 2),
            "available_balance_usd": round(avail, 2),
            "maint_margin_usd": round(maint, 2),
            "margin_ratio_pct": round(margin_ratio, 2),
            "open_orders_count": open_orders_cnt,
            "positions": active_pos,
            "message": "USDⓈ-M 合约账户只读同步正常",
        }

    def ensure_isolated_and_leverage(self, symbol: str, leverage: int, *, pre_submit_check: Callable[[], bool] | None = None) -> dict[str, Any]:
        sym = _norm_fapi_symbol(symbol)
        lev = int(leverage)
        if lev < 1 or lev > MAX_HARD_LEVERAGE:
            raise BrokerError(
                "rejected",
                f"风控硬锁拦截：请求杠杆 {lev}x 超出 Binance 合约允许范围 [1x, {MAX_HARD_LEVERAGE}x]。",
            )
        guard = {"pre_submit_check": pre_submit_check} if pre_submit_check is not None else {}
        try:
            self._signed_request("POST", "/fapi/v1/marginType", {"symbol": sym, "marginType": "ISOLATED"}, **guard)
        except BrokerError as err:
            if err.category != "rejected" or ("-4046" not in str(err) and "no need to change" not in str(err).lower()):
                raise
        lev_res = self._signed_request("POST", "/fapi/v1/leverage", {"symbol": sym, "leverage": lev}, **guard)
        return {"symbol": sym, "marginType": "ISOLATED", "leverage": lev, "exchange_ack": lev_res}

    def place_protected_entry(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        leverage: int,
        stop_price: float,
        limit_price: float | None = None,
        order_type: str = "MARKET",
        take_profit_price: float | None = None,
        post_only: bool = False,
        client_order_id: str | None = None,
        pre_submit_check: Callable[[], bool] | None = None,
        report_submission: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        """先锁逐仓与杠杆 -> 下主开仓单 -> 强制挂载服务端 STOP_MARKET 硬止损（失败则立即回滚）。"""
        sym = _norm_fapi_symbol(symbol)
        raw_side = str(side or "").strip().upper()
        s_upper = {"LONG": "BUY", "BUY": "BUY", "SHORT": "SELL", "SELL": "SELL"}.get(raw_side, raw_side)
        if s_upper not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"非法合约方向: {side}")
        qty_f = _safe_float(quantity, -1.0)
        stop_f = _safe_float(stop_price, -1.0)
        if qty_f <= 0.0 or stop_f <= 0.0:
            raise BrokerError("rejected", "开仓数量与服务端硬止损价必须为有限正数 (> 0)")

        def position_baseline() -> float | None:
            try:
                rows = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": sym})
                if not isinstance(rows, list) or not rows:
                    return None
                exposure = 0.0
                for row in rows:
                    if not isinstance(row, dict) or row.get("symbol") != sym:
                        return None
                    amount = float(str(row.get("positionAmt")))
                    if not math.isfinite(amount):
                        return None
                    if amount and exposure:
                        return None  # 双向持仓不能净额抵消成空仓。
                    exposure += amount
                return exposure
            except Exception:
                return None

        guard = {"pre_submit_check": pre_submit_check} if pre_submit_check is not None else {}
        if guard and position_baseline() != 0.0:
            raise BrokerError("rejected", "无法确认同标的空仓，禁止更改杠杆或开仓")
        self.ensure_isolated_and_leverage(sym, leverage, **guard)
        if sym not in self._meta_cache and not self._has_custom_transport:
            try:
                self.exchange_info()
            except Exception:  # noqa: BLE001
                pass
        meta = self._meta_cache.get(sym)
        if meta:
            step_sz = float(meta.get("step_size") or 0.001)
            tick_sz = float(meta.get("tick_size") or 0.0001)
            qty_str = format_step_value(qty_f, step_sz, rounding="down")
            stop_str = format_step_value(stop_f, tick_sz, rounding="nearest")
        else:
            step_sz = 0.0
            tick_sz = 0.0
            qty_str = _fmt_decimal(qty_f, 6)
            stop_str = _fmt_decimal(stop_f, 6)
        if to_float(qty_str, 0.0) <= 0.0:
            raise BrokerError("rejected", f"{sym} 规整后下单数量为 0（低于最小合约步进 stepSize）")

        entry_cid = normalize_perp_client_order_id(
            client_order_id, prefix="PQBF", max_len=36, alnum_only=False
        )
        baseline_signed_amt = position_baseline()
        if guard and baseline_signed_amt != 0.0:
            raise BrokerError("rejected", "开仓前仓位变化或无法核实")

        entry_params: dict[str, Any] = {
            "symbol": sym,
            "side": s_upper,
            "quantity": qty_str,
            "newClientOrderId": entry_cid,
        }
        otype = str(order_type or "MARKET").upper()
        px_round = "down" if s_upper == "BUY" else "up"
        if otype == "LIMIT":
            lim_f = _safe_float(limit_price, -1.0)
            if lim_f <= 0.0:
                raise BrokerError("rejected", "LIMIT 挂单必须提供有效的有限正数 limit_price")
            entry_params["type"] = "LIMIT"
            entry_params["timeInForce"] = "GTX" if post_only else "GTC"
            entry_params["price"] = format_step_value(lim_f, tick_sz, rounding=px_round) if tick_sz > 0 else _fmt_decimal(lim_f, 6)
        else:
            entry_params["type"] = "MARKET"

        def send_entry() -> Any:
            if report_submission is not None:
                report_submission({
                    "symbol": sym, "side": s_upper, "client_order_id": entry_cid,
                    "requested_price": limit_price, "requested_quantity": qty_f,
                    "sent_cid": entry_params["newClientOrderId"], "quantity": float(qty_str),
                    "price": float(entry_params["price"]) if otype == "LIMIT" else None,
                })
            return self._signed_request("POST", "/fapi/v1/order", entry_params, **guard)

        if pre_submit_check is not None:
            guard["pre_submit_check"] = lambda: position_baseline() == 0.0 and pre_submit_check() is True
        try:
            entry_res = send_entry()
        except BrokerError as err:
            if err.category == "rejected" and post_only and otype == "LIMIT" and "-5022" in str(err):
                nudge_tick = tick_sz if tick_sz > 0 else max(1e-6, float(limit_price) * 0.0002)
                adj_px = float(limit_price) - 2.0 * nudge_tick if s_upper == "BUY" else float(limit_price) + 2.0 * nudge_tick
                entry_params["price"] = format_step_value(adj_px, tick_sz, rounding=px_round) if tick_sz > 0 else _fmt_decimal(adj_px, 6)
                entry_params["newClientOrderId"] = f"{entry_cid[:33]}_R1"
                entry_res = send_entry()
            else:
                raise
        active_cid = str(entry_params["newClientOrderId"])
        if isinstance(entry_res, dict) and str(entry_res.get("status", "")).upper() == "REJECTED":
            raise BrokerError("rejected", "交易所拒绝开仓")
        close_side = "SELL" if s_upper == "BUY" else "BUY"
        entry_sign = 1.0 if s_upper == "BUY" else -1.0

        stop_params: dict[str, Any] = {
            "symbol": sym,
            "side": close_side,
            "type": "STOP_MARKET",
            "stopPrice": stop_str,
            "quantity": qty_str,
            "workingType": "MARK_PRICE",
            "reduceOnly": "true",
            "newClientOrderId": generate_client_order_id("PQSL"),
        }
        try:
            try:
                stop_res = self._signed_request("POST", "/fapi/v1/order", stop_params)
            except BrokerError as s_err:
                # 仅在确认下单前空仓且 PostOnly LIMIT 遇 -2022（无持仓拒 reduceOnly）时改挂 closePosition 条件单；
                # 基线未知或已有持仓时绝不发 closePosition=true，防止误平既有仓位或触发反向 -2022。
                if not (
                    otype == "LIMIT"
                    and s_err.category == "rejected"
                    and "-2022" in str(s_err)
                    and baseline_signed_amt == 0.0
                    and position_baseline() == 0.0
                ):
                    raise
                cp_params = {k: v for k, v in stop_params.items() if k not in {"quantity", "reduceOnly"}}
                cp_params.update(closePosition="true", newClientOrderId=generate_client_order_id("PQSL"))
                stop_res = self._signed_request("POST", "/fapi/v1/order", cp_params, **guard)
            if not confirmed_stop_id(stop_res, sym, close_side, quantity=float(qty_str), stop_price=float(stop_str)):
                raise BrokerError("rejected", "未确认有效的服务端止损")
        except Exception as stop_err:  # noqa: BLE001
            if pre_submit_check is not None:
                # 自动执行由持久化意图统一撤单和减仓，不能在适配器内先发一次无记录的回滚。
                raise BrokerError("unknown", "止损结果未核实，须按原开仓意图对账") from stop_err
            rollback_res: Any = None
            try:
                if otype == "LIMIT":
                    oid = (entry_res or {}).get("orderId") if isinstance(entry_res, dict) else None
                    cancel_res: dict[str, Any] = {}
                    cancel_confirmed = False
                    try:
                        cancel_res = self.cancel_open_entry_order(
                            sym,
                            order_id=str(oid) if oid is not None else None,
                            client_order_id=active_cid,
                        )
                        cancel_confirmed = True
                    except Exception as c_err:  # noqa: BLE001
                        # 绝不调用 /fapi/v1/allOpenOrders 兜底（会误撤该标的已有保护性 reduceOnly 止损/止盈单）。
                        # 改为按本次单号精确查询终态；仅当 found=True 且明确终态时才认定撤单完成（NOT_FOUND 必须 fail-closed）。
                        st_chk = self.get_entry_order_status(
                            sym,
                            order_id=str(oid) if oid is not None else None,
                            client_order_id=active_cid,
                        )
                        if st_chk.get("found") is True and bool(st_chk.get("terminal")):
                            cancel_res = st_chk
                            cancel_confirmed = True
                        else:
                            raise BrokerError(
                                "fatal",
                                f"单笔撤销开仓单失败且订单仍未终态（已禁止 allOpenOrders 以保护 reduceOnly 止损单）: {c_err}",
                            ) from c_err
                    if not cancel_confirmed:
                        raise BrokerError("fatal", f"无法确认开仓单 {active_cid} 已撤销")

                    filled_qty = max(
                        _safe_float((entry_res or {}).get("executedQty") if isinstance(entry_res, dict) else 0.0, 0.0),
                        _safe_float((entry_res or {}).get("filled_quantity") if isinstance(entry_res, dict) else 0.0, 0.0),
                        _safe_float((cancel_res or {}).get("filled_quantity") if isinstance(cancel_res, dict) else 0.0, 0.0),
                        _safe_float((cancel_res or {}).get("executed_qty") if isinstance(cancel_res, dict) else 0.0, 0.0),
                        _safe_float((cancel_res or {}).get("executedQty") if isinstance(cancel_res, dict) else 0.0, 0.0),
                    )
                    cancel_st_up = str((cancel_res or {}).get("status") or "").strip().upper()
                    pos_checked = False
                    cur_signed_amt = 0.0
                    same_side_avail = 0.0
                    try:
                        risks = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": sym})
                        if isinstance(risks, list):
                            pos_checked = True
                            for r in risks:
                                if isinstance(r, dict):
                                    r_sym = str(r.get("symbol") or sym).strip().upper()
                                    if r_sym == sym:
                                        cur_signed_amt += _safe_float(r.get("positionAmt"), 0.0)
                            same_side_avail = max(0.0, cur_signed_amt * entry_sign)
                            if baseline_signed_amt is not None:
                                same_side_delta = max(0.0, (cur_signed_amt - baseline_signed_amt) * entry_sign)
                                if same_side_delta > 1e-9:
                                    filled_qty = max(filled_qty, same_side_delta)
                            elif same_side_avail > 1e-9:
                                # 基线未知时不得盲信撤单回执（竞态部分成交可能未体现在回执中）：以真实同向仓位 fail-closed 回滚。
                                filled_qty = max(filled_qty, min(qty_f, same_side_avail))
                    except Exception:  # noqa: BLE001
                        pos_checked = False

                    rollback_qty = min(qty_f, filled_qty)
                    if pos_checked:
                        rollback_qty = min(rollback_qty, same_side_avail)

                    if rollback_qty > 1e-9:
                        rb_qty = format_step_value(rollback_qty, step_sz, rounding="down") if step_sz > 0 else _fmt_decimal(rollback_qty, 6)
                        if to_float(rb_qty, 0.0) > 0.0:
                            rollback_res = self._signed_request(
                                "POST",
                                "/fapi/v1/order",
                                {
                                    "symbol": sym, "side": close_side, "type": "MARKET",
                                    "quantity": rb_qty, "reduceOnly": "true",
                                    "newClientOrderId": generate_client_order_id("PQRB"),
                                },
                            )
                        else:
                            rollback_res = {"status": "CANCELED_UNFILLED_ENTRY", "cancel": cancel_res}
                    elif (not pos_checked) and cancel_st_up not in {"CANCELED", "CANCELLED", "EXPIRED", "REJECTED"}:
                        raise BrokerError(
                            "fatal",
                            f"止损失败回滚期间无法确认 {sym} 是否存在已成交仓位，禁止假定无成交",
                        )
                    else:
                        rollback_res = {"status": "CANCELED_UNFILLED_ENTRY", "cancel": cancel_res}
                else:
                    market_rb_qty = qty_f
                    if baseline_signed_amt is not None:
                        try:
                            risks = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": sym})
                            if isinstance(risks, list):
                                cur_signed_amt = sum(
                                    _safe_float(r.get("positionAmt"), 0.0)
                                    for r in risks
                                    if isinstance(r, dict) and str(r.get("symbol") or sym).strip().upper() == sym
                                )
                                same_side_avail = max(0.0, cur_signed_amt * entry_sign)
                                same_side_delta = max(0.0, (cur_signed_amt - baseline_signed_amt) * entry_sign)
                                market_rb_qty = min(qty_f, same_side_avail)
                                if same_side_delta > 1e-9:
                                    market_rb_qty = min(market_rb_qty, same_side_delta)
                        except Exception:  # noqa: BLE001
                            market_rb_qty = qty_f
                    if market_rb_qty > 1e-9:
                        m_rb_str = format_step_value(market_rb_qty, step_sz, rounding="down") if step_sz > 0 else _fmt_decimal(market_rb_qty, 6)
                        rollback_res = self._signed_request(
                            "POST",
                            "/fapi/v1/order",
                            {
                                "symbol": sym, "side": close_side, "type": "MARKET",
                                "quantity": m_rb_str if to_float(m_rb_str, 0.0) > 0.0 else qty_str,
                                "reduceOnly": "true",
                                "newClientOrderId": generate_client_order_id("PQRB"),
                            },
                        )
                    else:
                        rollback_res = {"status": "NO_SAME_SIDE_POSITION_TO_ROLLBACK"}
            except Exception as rb_err:  # noqa: BLE001
                raise BrokerError(
                    "fatal",
                    f"服务端止损挂单失败且紧急回滚失败！请立即人工接管 {sym}: stop={stop_err}; rollback={rb_err}",
                ) from rb_err
            raise BrokerError(
                "rejected",
                f"服务端 STOP_MARKET 止损单挂载失败（已自动撤单/市价回滚平仓保护本金）: {stop_err} | rollback={rollback_res}",
            ) from stop_err

        tp_res = None
        tp_f = _safe_float(take_profit_price, 0.0)
        if tp_f > 0.0:
            tp_str = format_step_value(tp_f, tick_sz, rounding="nearest") if tick_sz > 0 else _fmt_decimal(tp_f, 6)
            try:
                tp_res = self._signed_request(
                    "POST",
                    "/fapi/v1/order",
                    {
                        "symbol": sym, "side": close_side, "type": "TAKE_PROFIT_MARKET",
                        "stopPrice": tp_str, "quantity": qty_str, "workingType": "MARK_PRICE",
                        "reduceOnly": "true", "newClientOrderId": generate_client_order_id("PQTP"),
                    },
                )
            except Exception:  # noqa: BLE001
                tp_res = None

        return {
            "symbol": sym,
            "side": s_upper,
            "margin_mode": "ISOLATED",
            "leverage": int(leverage),
            "client_order_id": entry_params["newClientOrderId"],
            "submitted_entry_price": float(entry_params["price"]) if otype == "LIMIT" else None,
            "price_tick": tick_sz or 0.000001,
            "entry_order": entry_res,
            "stop_order": stop_res,
            "submitted_stop_price": float(stop_str),
            "take_profit_order": tp_res,
        }

    def reduce_position(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        sym = _norm_fapi_symbol(symbol)
        close_side = {"LONG": "SELL", "SELL": "SELL", "SHORT": "BUY", "BUY": "BUY"}.get(str(side or "").strip().upper(), "")
        if not close_side:
            raise BrokerError("rejected", f"非法减仓方向: {side}")
        qty_f = _safe_float(quantity, -1.0)
        if qty_f <= 0.0:
            raise BrokerError("rejected", "减仓数量必须大于 0")
        if sym not in self._meta_cache and not self._has_custom_transport:
            try:
                self.exchange_info()
            except Exception:  # noqa: BLE001
                pass
        step_sz = float((self._meta_cache.get(sym) or {}).get("step_size") or 0.0)
        qty_str = format_step_value(qty_f, step_sz, rounding="down") if step_sz > 0 else _fmt_decimal(qty_f, 6)
        if to_float(qty_str, 0.0) <= 0.0:
            raise BrokerError("rejected", f"{sym} 规整后减仓数量为 0")
        cid = (
            normalize_perp_client_order_id(str(client_order_id), prefix="PQR", max_len=36, alnum_only=False)
            if client_order_id
            else generate_client_order_id("PQR")
        )
        res = self._signed_request(
            "POST",
            "/fapi/v1/order",
            {"symbol": sym, "side": close_side, "type": "MARKET", "quantity": qty_str, "reduceOnly": "true", "newClientOrderId": cid, "newOrderRespType": "RESULT"},
        )
        return {"symbol": sym, "side": close_side, "quantity": qty_str, "client_order_id": cid, "order": res}

    def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        """实时查询 Binance USD-M 当前活跃挂单（绝不使用缓存），保留 reduceOnly 标记。"""
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = _norm_fapi_symbol(symbol)
        raw = self._signed_request("GET", "/fapi/v1/openOrders", params)
        if not isinstance(raw, list):
            raise BrokerError("transient", f"Binance openOrders 返回格式异常: {type(raw).__name__}")
        out: list[dict[str, Any]] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            out.append(
                normalize_open_order_record(
                    venue="binance",
                    raw=item,
                    order_id=item.get("orderId"),
                    client_order_id=item.get("clientOrderId"),
                    symbol=_norm_fapi_symbol(str(item.get("symbol") or symbol or "")),
                    side=item.get("side"),
                    order_type=item.get("type") or item.get("origType"),
                    status=item.get("status") or "UNKNOWN",
                    reduce_only=parse_bool_flag(item.get("reduceOnly")),
                    close_position=parse_bool_flag(item.get("closePosition")),
                    price=_safe_float(item.get("price"), 0.0),
                    quantity=_safe_float(item.get("origQty"), 0.0),
                    filled_quantity=_safe_float(item.get("executedQty"), 0.0),
                )
            )
            out[-1]["stop_price"] = to_float(item.get("stopPrice"), -1.0)
        return out

    def cancel_open_entry_order(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """仅按单笔 orderId/origClientOrderId 撤销开仓挂单，绝不调用 allOpenOrders。"""
        sym = _norm_fapi_symbol(symbol)
        params: dict[str, Any] = {"symbol": sym}
        norm_cid = ""
        if order_id is not None and str(order_id).strip():
            params["orderId"] = str(order_id).strip()
        elif client_order_id is not None and str(client_order_id).strip():
            norm_cid = normalize_perp_client_order_id(
                str(client_order_id), prefix="PQBF", max_len=36, alnum_only=False
            )
            params["origClientOrderId"] = norm_cid
        else:
            raise BrokerError("rejected", "Binance 精确撤单必须提供 order_id 或 client_order_id")
        try:
            res = self._signed_request("DELETE", "/fapi/v1/order", params)
        except BrokerError as err:
            if is_order_not_found_error(err):
                return {
                    "symbol": sym,
                    "order_id": str(order_id or ""),
                    "client_order_id": norm_cid or str(client_order_id or ""),
                    "status": "NOT_FOUND",
                    "already_gone": True,
                }
            raise
        return {
            "symbol": sym,
            "order_id": str(res.get("orderId") or "") if isinstance(res, dict) else "",
            "client_order_id": str((res or {}).get("clientOrderId") or norm_cid or client_order_id or "") if isinstance(res, dict) else (norm_cid or str(client_order_id or "")),
            "status": str(res.get("status") or "UNKNOWN").upper() if isinstance(res, dict) else "UNKNOWN",
            "executed_qty": _safe_float((res or {}).get("executedQty") if isinstance(res, dict) else 0.0, 0.0),
            "raw": res,
        }

    def stop_price_text(self, symbol: str, price: float) -> str:
        """发送和核对止损共用本地价格档位，不从回执倒推请求价格。"""
        tick = float(self._meta_cache.get(_norm_fapi_symbol(symbol), {}).get("tick_size") or 0.)
        return format_step_value(price, tick, rounding="nearest") if tick > 0 else _fmt_decimal(price, 6)

    def place_stop_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        reduce_only: bool = True,
        order_type: str = "STOP_MARKET",
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """挂载服务端 reduceOnly 条件止损单（供动态保本/追踪止损先挂新再撤旧）。"""
        sym = _norm_fapi_symbol(symbol)
        raw_side = str(side or "").strip().upper()
        s_upper = {"BUY": "BUY", "LONG": "BUY", "SELL": "SELL", "SHORT": "SELL"}.get(raw_side, raw_side)
        if s_upper not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"非法止损单方向: {side}")
        qty_f = _safe_float(quantity, -1.0)
        stop_f = _safe_float(stop_price, -1.0)
        if qty_f <= 0.0 or stop_f <= 0.0:
            raise BrokerError("rejected", "止损单数量与触发价必须为有限正数 (> 0)")
        if sym not in self._meta_cache and not self._has_custom_transport:
            try:
                self.exchange_info()
            except Exception:  # noqa: BLE001
                pass
        meta = self._meta_cache.get(sym)
        step_sz = float(meta.get("step_size") or 0.0) if meta else 0.0
        qty_str = format_step_value(qty_f, step_sz, rounding="down") if step_sz > 0 else _fmt_decimal(qty_f, 6)
        stop_str = self.stop_price_text(sym, stop_f)
        if to_float(qty_str, 0.0) != qty_f or to_float(stop_str, 0.0) <= 0.0:
            raise BrokerError("rejected", f"{sym} 取整后止损数量不能完整覆盖持仓或价格无效")
        cid = normalize_perp_client_order_id(client_order_id, prefix="PQSL", max_len=36, alnum_only=False)
        report = self._signed_request(
            "POST",
            "/fapi/v1/order",
            {
                "symbol": sym,
                "side": s_upper,
                "type": str(order_type or "STOP_MARKET").upper(),
                "stopPrice": stop_str,
                "quantity": qty_str,
                "workingType": "MARK_PRICE",
                "reduceOnly": "true" if reduce_only else "false",
                "newClientOrderId": cid,
            },
        )
        if not isinstance(report, dict):
            raise BrokerError("unknown", "止损回报异常")
        return {**report, "submitted_stop_price": float(stop_str)}

    def cancel_order(self, symbol: str, order_id: str) -> dict[str, Any]:
        """按 orderId 精确撤销单笔订单（兼容 PrivateExecutionSyncManager）。"""
        return self.cancel_open_entry_order(symbol, order_id=str(order_id))

    def get_entry_order_status(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        """按 orderId 或 origClientOrderId 精确查询 Binance 订单状态（用于超时/断连孤儿单对账）。"""
        sym = _norm_fapi_symbol(symbol)
        params: dict[str, Any] = {"symbol": sym}
        norm_cid = ""
        if order_id is not None and str(order_id).strip():
            params["orderId"] = str(order_id).strip()
        elif client_order_id is not None and str(client_order_id).strip():
            norm_cid = normalize_perp_client_order_id(
                str(client_order_id), prefix="PQBF", max_len=36, alnum_only=False
            )
            params["origClientOrderId"] = norm_cid
        else:
            raise BrokerError("rejected", "Binance 查单必须提供 order_id 或 client_order_id")
        try:
            item = self._signed_request("GET", "/fapi/v1/order", params)
        except BrokerError as err:
            if is_order_not_found_error(err):
                return {
                    "found": False,
                    # -2013 / Unknown order 也可能只是 order 索引尚未可见。
                    # 缺失不是撤单/终结的正证据，必须保持未决，禁止回滚意图。
                    "terminal": False,
                    "symbol": sym,
                    "order_id": str(order_id or ""),
                    "client_order_id": norm_cid or str(client_order_id or ""),
                    "status": "NOT_FOUND",
                    "executed_qty": 0.0,
                }
            raise
        if not isinstance(item, dict):
            raise BrokerError("transient", f"Binance 查单返回格式异常: {type(item).__name__}")
        rec = normalize_open_order_record(
            venue="binance",
            raw=item,
            order_id=item.get("orderId"),
            client_order_id=item.get("clientOrderId"),
            symbol=_norm_fapi_symbol(str(item.get("symbol") or sym)),
            side=item.get("side"),
            order_type=item.get("type") or item.get("origType"),
            status=item.get("status") or "UNKNOWN",
            reduce_only=parse_bool_flag(item.get("reduceOnly")),
            close_position=parse_bool_flag(item.get("closePosition")),
            price=_safe_float(item.get("price"), 0.0),
            quantity=_safe_float(item.get("origQty"), 0.0),
            filled_quantity=_safe_float(item.get("executedQty"), 0.0),
        )
        rec["found"] = True
        rec["terminal"] = str(rec.get("status") or "").upper() in PERP_TERMINAL_ORDER_STATUSES
        return rec

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        """先查仓并提交 reduceOnly 市价平仓单，全部平仓成功后才撤销残留保护单（严防平仓失败致止损被撤光裸奔）。"""
        sym = _norm_fapi_symbol(symbol)
        def amounts() -> list[float]:
            risks = self._signed_request("GET", "/fapi/v2/positionRisk", {"symbol": sym})
            if not isinstance(risks, list) or not risks or any(
                not isinstance(row, dict) or row.get("symbol") != sym
                or isinstance(row.get("positionAmt"), bool)
                or not math.isfinite(to_float(row.get("positionAmt"), math.nan)) for row in risks
            ):
                raise BrokerError("unknown", "平仓数量无法核实，保留保护单")
            return [float(row["positionAmt"]) for row in risks]

        step_sz = float((self._meta_cache.get(sym) or {}).get("step_size") or 0.0)
        closed = []
        for amt in amounts():
            if amt == 0:
                continue
            close_side = "SELL" if amt > 0 else "BUY"
            qty_str = format_step_value(abs(amt), step_sz, rounding="down") if step_sz > 0 else _fmt_decimal(abs(amt), 8)
            if to_float(qty_str, 0.0) != abs(amt):
                raise BrokerError("unknown", "无法按最小单位完整平仓，保留保护单")
            res = self._signed_request(
                "POST",
                "/fapi/v1/order",
                {"symbol": sym, "side": close_side, "type": "MARKET", "quantity": qty_str, "reduceOnly": "true", "newClientOrderId": generate_client_order_id("PQFL"), "newOrderRespType": "RESULT"},
            )
            if (not isinstance(res, dict) or res.get("status") != "FILLED" or not res.get("orderId")
                    or res.get("symbol") != sym or res.get("side") != close_side
                    or isinstance(res.get("executedQty"), bool)
                    or to_float(res.get("executedQty"), -1) != abs(amt)):
                raise BrokerError("unknown", "平仓未全成，保留保护单")
            closed.append(res)
        # 未结入场单可能在末次查仓与撤单之间成交。先核对挂单，再复查仓位。
        pending = self._signed_request("GET", "/fapi/v1/openOrders", {"symbol": sym})
        if not isinstance(pending, list) or any(
            not isinstance(row, dict) or row.get("symbol") != sym
            or not any(str(row.get(k)).lower() == "true" for k in ("reduceOnly", "closePosition"))
            for row in pending
        ):
            raise BrokerError("unknown", "入场挂单未排除，保留保护单")
        if any(amounts()):
            raise BrokerError("unknown", "仍有仓位，保留保护单")
        cancel = self._signed_request("DELETE", "/fapi/v1/allOpenOrders", {"symbol": sym})
        if not isinstance(cancel, dict) or str(cancel.get("code")) != "200":
            raise BrokerError("unknown", "平仓后挂单清理未确认")
        if any(amounts()):
            raise BrokerError("unknown", "清理后发现仓位，必须立即对账")
        return {"symbol": sym, "closed_orders": closed, "flat_confirmed": True}


class BinanceOptionsAndAlphaClient(BaseOmniPerpAdapter):
    """币安欧式期权 (eapi) 与 Alpha 链上观察池只读客户端。"""

    def __init__(
        self,
        *,
        eapi_base_url: str = DEFAULT_BINANCE_EAPI_URL,
        alpha_url: str = DEFAULT_BINANCE_ALPHA_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> None:
        self._init_common(
            base_url=eapi_base_url,
            default_url=DEFAULT_BINANCE_EAPI_URL,
            venue_label="Binance Options & Alpha",
            timeout=timeout,
            transport=transport,
            clock=None,
        )
        self.eapi_base_url = self.base_url
        self.alpha_url = str(alpha_url or DEFAULT_BINANCE_ALPHA_URL).strip()

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any]:
        u_clean = _norm_fapi_symbol(underlying)
        idx_data = execute_public_request(self._transport, self.eapi_base_url, "/eapi/v1/index", {"underlying": u_clean}, timeout=self.timeout, venue_label="Binance eapi")
        spot_idx = _safe_float(idx_data.get("indexPrice") if isinstance(idx_data, dict) else 0.0, 0.0)
        marks = execute_public_request(self._transport, self.eapi_base_url, "/eapi/v1/mark", timeout=self.timeout, venue_label="Binance eapi")
        prefix = u_clean.replace("USDT", "") + "-"
        calls: list[dict[str, float]] = []
        puts: list[dict[str, float]] = []
        all_ivs: list[float] = []
        for r in marks if isinstance(marks, list) else []:
            if not isinstance(r, dict):
                continue
            sym = str(r.get("symbol") or "").upper()
            if not sym.startswith(prefix):
                continue
            iv = _safe_float(r.get("markIV"), 0.0)
            if iv <= 0.0 or not math.isfinite(iv):
                continue
            parts = sym.split("-")
            rec = {"iv": iv, "delta": _safe_float(r.get("delta"), 0.0), "gamma": _safe_float(r.get("gamma"), 0.0), "strike": _safe_float(parts[2], 0.0) if len(parts) >= 4 else 0.0}
            all_ivs.append(iv)
            if parts[-1] == "C":
                calls.append(rec)
            elif parts[-1] == "P":
                puts.append(rec)
        if not all_ivs:
            return {"underlying": u_clean, "spot_index": spot_idx, "n_contracts": 0, "atm_iv_pct": None, "skew_25d_pct": None, "regime": "NO_OPTIONS"}
        atm_candidates = sorted(calls + puts, key=lambda x: abs(abs(x["delta"]) - 0.50))[:4]
        atm_iv = sum(x["iv"] for x in atm_candidates) / max(1, len(atm_candidates))
        call_25 = sorted(calls, key=lambda x: abs(x["delta"] - 0.25))[:2]
        put_25 = sorted(puts, key=lambda x: abs(abs(x["delta"]) - 0.25))[:2]
        skew_25d = None
        if call_25 and put_25:
            skew_25d = ((sum(x["iv"] for x in put_25) / len(put_25)) - (sum(x["iv"] for x in call_25) / len(call_25))) * 100.0
        regime = "NEUTRAL"
        if skew_25d is not None and skew_25d >= 6.0:
            regime = "FEAR_PUT_SKEW"
        elif skew_25d is not None and skew_25d <= -4.0:
            regime = "GREED_CALL_SKEW"
        elif atm_iv * 100.0 >= 75.0:
            regime = "HIGH_VOL"
        return {
            "underlying": u_clean,
            "spot_index": round(spot_idx, 4),
            "n_contracts": len(all_ivs),
            "atm_iv_pct": round(atm_iv * 100.0, 2),
            "skew_25d_pct": round(skew_25d, 2) if skew_25d is not None else None,
            "regime": regime,
        }

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        raw = self._transport("GET", self.alpha_url, {}, None, self.timeout)
        payload = decode_transport_result(raw, "Binance Alpha")
        items = payload.get("data") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        parsed: list[dict[str, Any]] = []
        for row in items or []:
            if not isinstance(row, dict):
                continue
            sym = str(row.get("symbol") or "").strip().upper()
            if not sym:
                continue
            vol24 = _safe_float(row.get("volume24h"), 0.0)
            liq = _safe_float(row.get("liquidity"), 0.0)
            if vol24 < 50_000.0 and liq < 50_000.0:
                continue
            turnover = (vol24 / max(1.0, liq)) if liq > 0 else 0.0
            parsed.append({
                "symbol": sym,
                "name": str(row.get("name") or sym),
                "chain_name": str(row.get("chainName") or row.get("chainId") or "ONCHAIN"),
                "price_usd": _safe_float(row.get("price"), 0.0),
                "change_24h_pct": round(_safe_float(row.get("percentChange24h"), 0.0), 2),
                "volume_24h_usd": round(vol24, 2),
                "liquidity_usd": round(liq, 2),
                "market_cap_usd": round(_safe_float(row.get("marketCap"), 0.0), 2),
                "turnover_to_liq": round(turnover, 2),
                "holders": int(_safe_float(row.get("holders"), 0.0)),
                "asset_class": "ALPHA_ONCHAIN",
                "signal": "SPOT_WATCH_ONLY" if turnover < 2.0 else "ALPHA_HOT_FLOW",
                "max_leverage": 1,
                "leverage_allowed": False,
            })
        parsed.sort(key=lambda x: (-x["volume_24h_usd"], -x["turnover_to_liq"]))
        return parsed[: max(1, int(limit))]


class BinanceOmniAdapter:
    """实现 OmniExchangeAdapter 协议的币安综合市场适配器。"""

    profile = BINANCE_PROFILE

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        fapi_url: str = DEFAULT_BINANCE_FAPI_URL,
        eapi_url: str = DEFAULT_BINANCE_EAPI_URL,
        alpha_url: str = DEFAULT_BINANCE_ALPHA_URL,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        options_transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.futures = BinanceFuturesClient(
            api_key=api_key,
            api_secret=api_secret,
            base_url=fapi_url,
            timeout=timeout,
            transport=transport,
            clock=clock,
        )
        self.opt_alpha = BinanceOptionsAndAlphaClient(
            eapi_base_url=eapi_url,
            alpha_url=alpha_url,
            timeout=timeout,
            transport=options_transport or transport,
        )

    @classmethod
    def from_runtime(
        cls,
        *,
        secrets_path: Path | None = None,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
    ) -> BinanceOmniAdapter:
        from quant_system.secrets_store import get_secret

        return cls(
            api_key=get_secret("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path),
            api_secret=get_secret("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path),
            timeout=timeout,
            transport=transport,
        )

    def has_credentials(self) -> bool:
        return self.futures.has_credentials()

    def exchange_info(self) -> dict[str, Any]:
        return self.futures.exchange_info()

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return self.futures.premium_index(symbol)

    def settled_funding_4h(
        self, symbol: str, closes_ms: list[int], as_of_ms: int, interval_sec: int | None,
    ) -> list[float] | None:
        return self.futures.settled_funding_4h(symbol, closes_ms, as_of_ms, interval_sec)

    def funding_settlement(self, symbol: str, start_ms: int, end_ms: int) -> tuple[float, float] | None:
        return self.futures.funding_settlement(symbol, start_ms, end_ms)

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        return self.futures.ticker_24hr(symbol)

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        return self.futures.open_interest_change(symbol, period=period, limit=limit)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        return self.futures.taker_long_short_ratio(symbol, period=period, limit=limit)

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        sym = _norm_fapi_symbol(symbol)
        try:
            book = self.futures._public_request("/fapi/v1/depth", {"symbol": sym, "limit": max(5, min(50, int(depth)))})
            return compute_orderbook_imbalance(sym, book.get("bids") or [], book.get("asks") or [])
        except Exception:  # noqa: BLE001
            return OrderBookImbalance(sym, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        return self.futures.klines(symbol, interval=interval, limit=limit, closed_only=closed_only)

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> dict[str, Any] | None:
        return self.opt_alpha.options_iv_summary(underlying)

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        return self.opt_alpha.alpha_hot_tokens(limit=limit)

    def account_summary(self) -> dict[str, Any]:
        return self.futures.account_summary()

    def place_maker_protected_entry(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        leverage: int,
        limit_price: float,
        stop_price: float,
        take_profit_price: float | None = None,
        client_order_id: str | None = None,
        pre_submit_check: Callable[[], bool] | None = None,
        report_submission: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        new_cid = str(client_order_id or generate_client_order_id("PQBF"))

        def remember(terms: dict[str, Any]) -> None:
            if report_submission is not None:
                report_submission(terms)
            self.last_entry_submission = terms

        return self.futures.place_protected_entry(
            symbol=symbol,
            side=side,
            quantity=quantity,
            leverage=leverage,
            stop_price=stop_price,
            limit_price=limit_price,
            order_type="LIMIT",
            take_profit_price=take_profit_price,
            post_only=True,
            client_order_id=new_cid,
            pre_submit_check=pre_submit_check,
            report_submission=remember,
        )

    def reduce_position(
        self,
        symbol: str,
        side: str,
        quantity: float,
        *,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        return self.futures.reduce_position(
            symbol, side, quantity, client_order_id=client_order_id or generate_client_order_id("PQR")
        )

    def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return self.futures.list_open_orders(symbol)

    def cancel_open_entry_order(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        return self.futures.cancel_open_entry_order(
            symbol, order_id=order_id, client_order_id=client_order_id
        )

    def place_stop_market_order(
        self,
        *,
        symbol: str,
        side: str,
        quantity: float,
        stop_price: float,
        reduce_only: bool = True,
        order_type: str = "STOP_MARKET",
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        return self.futures.place_stop_market_order(
            symbol=symbol,
            side=side,
            quantity=quantity,
            stop_price=stop_price,
            reduce_only=reduce_only,
            order_type=order_type,
            client_order_id=client_order_id,
        )

    def cancel_order(self, symbol: str, order_id: str) -> dict[str, Any]:
        return self.futures.cancel_open_entry_order(symbol, order_id=str(order_id))

    def get_entry_order_status(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        return self.futures.get_entry_order_status(
            symbol, order_id=order_id, client_order_id=client_order_id
        )

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        return self.futures.flatten_position(symbol)
