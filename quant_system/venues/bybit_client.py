"""Bybit Spot V5 纯标准库适配器：零密钥免费行情/K线 + V5 HMAC-SHA256 现货交易（硬锁 category=spot, isLeverage=0）。"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Sequence

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.data.bars import Bar
from quant_system.io_utils import (
    atomic_write_json,
    ensure_utc,
    generate_client_order_id,
    safe_read_json,
)
from quant_system.paths import spot_cost_basis_path
from quant_system.venues.base import (
    confirmed_fill,
    SpotPosition,
    TransportFn,
    VenueCapabilities,
    build_failover_bases,
    from_venue_symbol,
    get_cached_time_offset_ms,
    make_json_transport,
    ms_to_utc,
    to_float,
    to_venue_symbol,
    unpack_order_ref_args,
    spot_limit_terms,
    spot_available,
    verified_spot_order,
    verified_spot_submission,
    verify_order_terms,
    unpack_place_limit_args,
)
from quant_system.venues.crypto_protocol import (
    guarded_spot_submission,
    BYBIT_FALLBACK_BASES,
    DEFAULT_BYBIT_BASE_URL,
    IDEMPOTENT_HTTP_METHODS,
    datetime_to_epoch_ms,
    execute_bybit_v5_signed_request,
    execute_public_request,
    filter_query_items,
    sync_bybit_server_time,
    unwrap_bybit_v5_payload,
)

# re-exports restored after lint autofix
from quant_system.venues.crypto_protocol import sign_bybit_v5_hmac_sha256 as bybit_v5_hmac_sha256  # noqa: F401  # re-export (restored after lint autofix)

_CASH_COINS = {"USDT", "USD"}
_DEFAULT_BYBIT_COST_BASIS_PATH = spot_cost_basis_path("bybit")


def default_bybit_oauth_token_path() -> Path:
    """返回本机 Bybit 官方 OAuth 凭据默认路径（优先 Windows %APPDATA%\\bybit\\oauth_token.json）。"""
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / "bybit" / "oauth_token.json"
    return Path.home() / "AppData" / "Roaming" / "bybit" / "oauth_token.json"


def load_bybit_oauth_credentials(path: Path | str | None = None) -> dict[str, Any]:
    """只读解析本机 Bybit OAuth AI 子账户凭据（oauth_token.json -> ai-account），绝不回显明文。"""
    target = Path(path) if path is not None else default_bybit_oauth_token_path()
    if not target.is_file():
        return {}
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(raw, dict):
        return {}
    ai_acct = raw.get("ai-account") if isinstance(raw.get("ai-account"), dict) else raw
    api_key = str(ai_acct.get("api_key") or "").strip()
    api_secret = str(ai_acct.get("api_secret") or "").strip()
    if not (api_key and api_secret):
        return {}
    env_tag = str(raw.get("env") or "mainnet").strip().lower()
    return {
        "api_key": api_key,
        "api_secret": api_secret,
        "sub_member_id": ai_acct.get("sub_member_id"),
        "env": env_tag,
        "path": str(target),
    }


def _assert_bybit_spot_params(filtered: list[tuple[str, Any]]) -> None:
    for k, v in filtered:
        if k == "category" and str(v).lower() != "spot":
            raise BrokerError("blocked", f"Bybit 通道严禁访问非现货 category: {v}")


def _normalize_bybit_status(raw_status: Any) -> str:
    s = str(raw_status or "").strip().upper()
    if s in {"CANCELLED", "CANCELED", "DEACTIVATED"}:
        return "CANCELED"
    if s == "FILLED":
        return "FILLED"
    if s == "PARTIALLYFILLED":
        return "PARTIALLY_FILLED"
    if s in {"PARTIALLYFILLED_CANCELED", "PARTIALLYFILLEDCANCELED"}:
        return "CANCELED"
    if s == "REJECTED":
        return "REJECTED"
    if s in {"NEW", "CREATED", "UNTRIGGERED"}:
        return "NEW"
    return s or "UNKNOWN"


def _order_fill(item: dict[str, Any]) -> tuple[str, float]:
    raw = str(item.get("orderStatus") or "").strip().upper()
    if raw in {"PARTIALLYFILLED_CANCELED", "PARTIALLYFILLEDCANCELED"} and to_float(item.get("cumExecQty")) <= 0:
        return "PARTIALLY_FILLED", -1.0
    status = _normalize_bybit_status(raw)
    return status, confirmed_fill(item.get("cumExecQty"), status)


class BybitSpotClient:
    """Bybit V5 纯现货客户端（硬锁 category='spot' 且 isLeverage=0，严禁衍生品与杠杆）。"""

    venue_id = "bybit"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="bybit",
        market_track="crypto_spot",
        supports_public_quotes_without_key=True,
        supports_fractional_qty=True,
        session_24_7=True,
        spot_only=True,
        qty_decimals=6,
        price_decimals=6,
    )

    def __init__(
        self,
        *,
        api_key: str = "",
        api_secret: str = "",
        base_url: str = DEFAULT_BYBIT_BASE_URL,
        recv_window: int = 5000,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
        cost_basis_path: Path | str | None = None,
    ) -> None:
        self.base_url = str(base_url or DEFAULT_BYBIT_BASE_URL).strip().rstrip("/")
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.recv_window = max(1000, int(recv_window))
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._has_custom_transport = transport is not None
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("bybit") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        self._transport = transport or make_json_transport(venue_label="Bybit Spot")
        self._order_symbols: dict[str, str] = {}
        self._order_meta: dict[str, dict[str, Any]] = {}
        self._last_prices: dict[str, float] = {}
        self._explicit_cost_basis_path = Path(cost_basis_path) if cost_basis_path is not None else None
        self._mem_cost_basis: dict[str, dict[str, Any]] = {}

    def _set_base_url(self, base: str) -> None:
        self.base_url = base

    def sync_server_time(self) -> int:
        """调用 Bybit 免费公共授时接口 /v5/market/time 校准本机时钟偏移，根治 Windows 时钟漂移导致的 10002 拒签。"""
        self._time_offset_ms = sync_bybit_server_time(
            self._transport,
            self.base_url,
            timeout=self.timeout,
            cache_key="bybit",
            clock=self._clock,
            persist_cache=self._auto_sync_time,
            fallback_bases=BYBIT_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
            default_offset_ms=self._time_offset_ms,
        )
        self._time_synced = True
        return self._time_offset_ms

    def _signed_timestamp_ms(self) -> int:
        return datetime_to_epoch_ms(self._clock()) + self._time_offset_ms

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, BYBIT_FALLBACK_BASES)

    def _public_request(self, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None) -> dict[str, Any]:
        filtered = filter_query_items(params)
        _assert_bybit_spot_params(filtered)
        return execute_public_request(
            self._transport,
            self.base_url,
            path,
            filtered,
            timeout=self.timeout,
            venue_label="Bybit Spot",
            unwrap_fn=lambda p: unwrap_bybit_v5_payload(p, venue_label="Bybit", preserve_top_time=True),
            fallback_bases=BYBIT_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
        )

    def _signed_request(
        self,
        method: str,
        path: str,
        *,
        params: list[tuple[str, Any]] | dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Bybit Spot API Key / Secret")
        verb = method.upper()
        filtered = filter_query_items(params) if verb in IDEMPOTENT_HTTP_METHODS else []
        if verb in IDEMPOTENT_HTTP_METHODS:
            _assert_bybit_spot_params(filtered)
            body_obj = None
        else:
            body_obj = dict(json_body or {})
            if "category" in body_obj and str(body_obj["category"]).lower() != "spot":
                raise BrokerError("blocked", f"Bybit 通道严禁访问非现货 category: {body_obj['category']}")
            if "isLeverage" in body_obj and int(body_obj["isLeverage"]) != 0:
                raise BrokerError("blocked", "Bybit 通道严禁开启现货杠杆 (isLeverage 必须为 0)")

        return execute_bybit_v5_signed_request(
            self._transport,
            verb,
            self.base_url,
            path,
            api_key=self._api_key,
            api_secret=self._api_secret,
            timestamp_ms_fn=self._signed_timestamp_ms,
            recv_window=self.recv_window,
            params=filtered,
            json_body=body_obj,
            timeout=self.timeout,
            venue_label="Bybit",
            fallback_bases=BYBIT_FALLBACK_BASES,
            resync_fn=self.sync_server_time,
            pre_sync_fn=self.sync_server_time if (self._auto_sync_time and not self._time_synced) else None,
            cache_key="bybit",
            clear_cache_on_drift=self._auto_sync_time,
            on_base_switch=self._set_base_url,
        )

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        wanted = [to_venue_symbol(s, self.venue_id) for s in symbols if str(s).strip()]
        if not wanted:
            return {}
        params: list[tuple[str, Any]] = [("category", "spot")]
        if len(wanted) == 1:
            params.append(("symbol", wanted[0]))
        res = self._public_request("/v5/market/tickers", params)
        rows = res.get("list") or []
        if not isinstance(rows, list):
            return {}

        wanted_set = set(wanted)
        now = ensure_utc(self._clock())
        ts_default = ms_to_utc(res.get("time", res.get("_top_time")), fallback=now)
        out: dict[str, Quote] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
            if not sym or sym not in wanted_set:
                continue
            bid = to_float(row.get("bid1Price", row.get("bidPrice")))
            ask = to_float(row.get("ask1Price", row.get("askPrice")))
            last = to_float(row.get("lastPrice"))
            if last <= 0 and bid > 0 and ask > 0:
                last = round((bid + ask) / 2.0, 8)
            if last > 0:
                self._last_prices[sym] = last
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts_default)
        return out

    def _klines(
        self,
        symbol: str,
        *,
        interval: str,
        start: datetime | None,
        end: datetime | None,
        limit: int,
    ) -> list[Bar]:
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(venue_sym, self.venue_id)
        params: list[tuple[str, Any]] = [
            ("category", "spot"),
            ("symbol", venue_sym),
            ("interval", interval),
            ("limit", min(1000, max(1, int(limit)))),
        ]
        if start is not None:
            params.append(("start", int(ensure_utc(start).timestamp() * 1000)))
        if end is not None:
            params.append(("end", int(ensure_utc(end).timestamp() * 1000)))

        res = self._public_request("/v5/market/kline", params)
        rows = res.get("list") or []
        if not isinstance(rows, list):
            return []
        bars: list[Bar] = []
        for item in rows:
            if not isinstance(item, (list, tuple)) or len(item) < 6:
                continue
            ts = ms_to_utc(item[0])
            o = to_float(item[1])
            h = to_float(item[2])
            l = to_float(item[3])
            c = to_float(item[4])
            v = to_float(item[5])
            if c <= 0 or h <= 0 or l <= 0:
                continue
            bars.append(Bar(symbol=internal_sym, timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
        bars.sort(key=lambda b: b.timestamp)
        return bars

    def daily_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
        *,
        days: int = 400,
    ) -> list[Bar]:
        return self._klines(symbol, interval="D", start=start, end=end, limit=max(30, int(days)))

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        return self._klines(symbol, interval="1", start=start, end=end, limit=1000)

    def _resolve_cost_basis_path(self) -> Path | None:
        if self._explicit_cost_basis_path is not None:
            return self._explicit_cost_basis_path
        cur = spot_cost_basis_path(self.venue_id)
        if self._has_custom_transport and cur == _DEFAULT_BYBIT_COST_BASIS_PATH:
            return None
        return cur

    def _load_cost_basis_map(self) -> dict[str, dict[str, Any]]:
        path = self._resolve_cost_basis_path()
        if path is not None and path.is_file():
            raw = safe_read_json(path, default={})
            if isinstance(raw, dict):
                self._mem_cost_basis = {str(k).upper(): dict(v) for k, v in raw.items() if isinstance(v, dict)}
        return dict(self._mem_cost_basis)

    def _save_cost_basis_map(self, cmap: dict[str, dict[str, Any]]) -> None:
        self._mem_cost_basis = dict(cmap)
        path = self._resolve_cost_basis_path()
        if path is not None:
            atomic_write_json(path, cmap)

    def _record_spot_fill(self, symbol: str, side: str, qty: float, price: float) -> None:
        if qty <= 1e-12 or price <= 0.0:
            return
        sym = str(symbol or "").strip().upper()
        norm_side = str(side or "").strip().upper()
        cmap = self._load_cost_basis_map()
        rec = cmap.get(sym) or {}
        old_qty = max(0.0, to_float(rec.get("quantity"), 0.0))
        old_avg = max(0.0, to_float(rec.get("avg_price"), 0.0))
        ts = ensure_utc(self._clock()).isoformat()
        if norm_side == "BUY":
            new_qty = old_qty + qty
            new_avg = ((old_qty * old_avg) + (qty * price)) / new_qty if (old_qty > 1e-12 and old_avg > 0.0) else price
            cmap[sym] = {"avg_price": round(new_avg, 8), "quantity": round(new_qty, 8), "updated_at": ts}
        elif norm_side == "SELL":
            rem_qty = max(0.0, old_qty - qty)
            if rem_qty < 1e-8:
                cmap.pop(sym, None)
            elif old_avg > 0.0:
                cmap[sym] = {"avg_price": round(old_avg, 8), "quantity": round(rem_qty, 8), "updated_at": ts}
        self._save_cost_basis_map(cmap)

    def _reconcile_cost_from_executions(self, symbol: str, held_qty: float) -> float:
        """当 Bybit 钱包未返回有效 avgPrice 时，尝试通过 /v5/execution/list 计算现货成交均价。"""
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        try:
            res = self._signed_request(
                "GET",
                "/v5/execution/list",
                params=[("category", "spot"), ("symbol", venue_sym), ("limit", 50)],
            )
            rows = res.get("list") or []
        except Exception:  # noqa: BLE001
            return 0.0
        if not isinstance(rows, list) or not rows:
            return 0.0
        running_qty = 0.0
        running_avg = 0.0
        ordered = sorted(
            (r for r in rows if isinstance(r, dict)),
            key=lambda item: int(to_float(item.get("execTime"), 0.0)),
        )
        for tr in ordered:
            t_qty = to_float(tr.get("execQty"), 0.0)
            t_px = to_float(tr.get("execPrice"), 0.0)
            if t_qty <= 1e-12 or t_px <= 0.0:
                continue
            is_buy = str(tr.get("side") or "").strip().lower() == "buy"
            if is_buy:
                tot_q = running_qty + t_qty
                running_avg = ((running_qty * running_avg) + (t_qty * t_px)) / tot_q if running_qty > 1e-12 else t_px
                running_qty = tot_q
            else:
                running_qty = max(0.0, running_qty - t_qty)
                if running_qty <= 1e-12:
                    running_avg = 0.0
        if running_avg > 0.0:
            cmap = self._load_cost_basis_map()
            cmap[symbol] = {
                "avg_price": round(running_avg, 8),
                "quantity": round(held_qty, 8),
                "updated_at": ensure_utc(self._clock()).isoformat(),
            }
            self._save_cost_basis_map(cmap)
            return round(running_avg, 8)
        return 0.0

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct = str(account_id or "bybit-spot").strip() or "bybit-spot"
        res = self._signed_request("GET", "/v5/account/wallet-balance", params=[("accountType", "UNIFIED")])
        acct_list = res.get("list") if isinstance(res, dict) else None
        if (not isinstance(acct_list, list) or len(acct_list) != 1 or not isinstance(acct_list[0], dict)
                or acct_list[0].get("accountType", "UNIFIED") != "UNIFIED"):
            raise BrokerError("other", "Bybit 钱包余额返回结构无效")
        coins = acct_list[0].get("coin")
        if not isinstance(coins, list):
            raise BrokerError("blocked", "Bybit 缺少统一账户资产明细")

        cmap = self._load_cost_basis_map()
        cmap_dirty = False
        cash = 0.0
        positions: dict[str, Position] = {}
        seen: set[str] = set()
        for row in coins:
            if not isinstance(row, dict) or not isinstance(row.get("coin"), str):
                raise BrokerError("blocked", "Bybit 资产明细无效")
            coin = row["coin"].strip().upper()
            if not coin or coin in seen:
                raise BrokerError("blocked", "Bybit 资产币种缺失或重复")
            seen.add(coin)
            if any(to_float(row.get(key, 0), -1.0) != 0 for key in ("borrowAmount", "spotBorrow")):
                raise BrokerError("blocked", "Bybit 借币负债未知或非零，仅支持无杠杆现货")
            wallet_bal = to_float(row.get("walletBalance"), -1.0)
            locked = to_float(row.get("locked", 0), -1.0)
            if not 0 <= locked <= wallet_bal:
                raise BrokerError("blocked", "Bybit 余额或冻结数量无效")
            spendable = spot_available(row["walletBalance"], row.get("locked", 0))
            if "free" in row:
                spendable = min(spendable, spot_available(row["free"]))
            if "locked" not in row and "free" not in row:
                if coin == "USDT":
                    raise BrokerError("blocked", "Bybit 可用余额无法核实")
                spendable = 0.0
            if coin == "USDT":
                # 统一账户权益包含衍生品盈亏，已弃用的可提现字段也不能代替现货余额。
                cash = spendable
                continue
            if coin in _CASH_COINS:
                continue
            sym = f"{coin}USDT"
            if wallet_bal == 0:
                if sym in cmap:
                    cmap.pop(sym, None)
                    cmap_dirty = True
                continue

            api_avg = to_float(row.get("avgPrice"), default=0.0)
            if api_avg > 0.0:
                avg_px = api_avg
            else:
                rec = cmap.get(sym) or {}
                cb_avg = to_float(rec.get("avg_price"), 0.0)
                if cb_avg <= 0.0:
                    cb_avg = self._reconcile_cost_from_executions(sym, wallet_bal)
                    if cb_avg > 0.0:
                        cmap = self._load_cost_basis_map()
                if cb_avg <= 0.0:
                    for meta in self._order_meta.values():
                        if meta.get("symbol") == sym and meta.get("side") == "BUY" and float(meta.get("price") or 0.0) > 0.0:
                            cb_avg = float(meta["price"])
                            meta["recorded_qty"] = float(meta.get("qty") or wallet_bal)
                            cmap[sym] = {
                                "avg_price": round(cb_avg, 8),
                                "quantity": round(wallet_bal, 8),
                                "updated_at": ensure_utc(self._clock()).isoformat(),
                            }
                            cmap_dirty = True
                            break
                avg_px = cb_avg if cb_avg > 0.0 else self._last_prices.get(sym, 0.0)

            last_px = self._last_prices.get(sym, 0.0)
            val_px = last_px if last_px > 0.0 else avg_px
            mkt_val = to_float(row.get("usdValue"), default=round(wallet_bal * val_px, 4))
            positions[sym] = SpotPosition(symbol=sym, quantity=wallet_bal, available_quantity=spendable, avg_price=avg_px, market_value=mkt_val)
        if cmap_dirty:
            self._save_cost_basis_map(cmap)
        return acct, cash, positions

    def open_orders(
        self,
        account_id: str | None = None,
        *,
        symbol: str | None = None,
        now: datetime | None = None,
    ) -> list[OpenOrder]:
        del account_id
        ref = ensure_utc(now) if now is not None else ensure_utc(self._clock())
        params: list[tuple[str, Any]] = [("category", "spot")]
        if symbol:
            params.append(("symbol", to_venue_symbol(symbol, self.venue_id)))
        res = self._signed_request("GET", "/v5/order/realtime", params=params)
        # 未读完的挂单页不能证明当前没有挂单。
        rows = res.get("list") if isinstance(res, dict) else None
        if not isinstance(rows, list) or res.get("category") != "spot" or res.get("nextPageCursor") != "":
            raise BrokerError("blocked", "Bybit 现货挂单快照不完整或渠道不符")
        orders: list[OpenOrder] = []
        for row in rows:
            if not isinstance(row, dict) or row.get("category", "spot") != "spot":
                raise BrokerError("blocked", "Bybit 现货挂单记录异常")
            oid = str(row.get("orderId") or "").strip()
            sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
            if not oid or not sym or str(row.get("side")).strip().upper() not in {"BUY", "SELL"} or to_float(row.get("qty")) <= 0:
                raise BrokerError("blocked", "Bybit 现货挂单缺少有效的编号、标的、方向或数量")
            status = _normalize_bybit_status(row.get("orderStatus"))
            if status in {"FILLED", "CANCELED", "REJECTED"}:
                continue
            self._order_symbols[oid] = sym
            orders.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=str(row.get("side") or "").strip().upper(),
                    quantity=to_float(row.get("qty")),
                    filled_quantity=to_float(row.get("cumExecQty")),
                    limit_price=to_float(row.get("price")),
                    status=status,
                    created_at=ms_to_utc(row.get("createdTime"), fallback=ref),
                )
            )
        return orders

    def _resolve_order_symbol_and_id(self, order_id: str, explicit_symbol: str | None) -> tuple[str, str]:
        raw = str(order_id or "").strip()
        if ":" in raw:
            prefix, oid = raw.split(":", 1)
            return to_venue_symbol(explicit_symbol or prefix, self.venue_id), oid.strip()
        if explicit_symbol:
            return to_venue_symbol(explicit_symbol, self.venue_id), raw
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        self.open_orders()
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        raise BrokerError("rejected", f"Bybit Spot 订单 {raw} 缺少对应交易对 symbol")

    def place_limit(self, *args: Any, report_submission: Any = None, pre_submit_check: Callable[[], bool] | None = None, **kwargs: Any) -> str:
        kw = dict(kwargs)
        explicit_cid = kw.pop("client_order_id", None) or kw.pop("orderLinkId", None)
        _acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kw)
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(venue_sym, self.venue_id)
        norm_side = str(side or "").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"Bybit 不支持的委托方向：{side}")
        if not (math.isfinite(float(qty)) and math.isfinite(float(limit_price))) or qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "Bybit 下单数量与限价必须为有限正数 (> 0)")
        qty_str, px_str = spot_limit_terms(self, venue_sym, norm_side, qty, limit_price, report_submission)
        qty_val, px_val = float(qty_str), float(px_str)

        order_link_id = str(explicit_cid or generate_client_order_id("PQBYS"))
        # 硬锁纯现货与零杠杆：category="spot", isLeverage=0
        body = {
            "category": "spot",
            "symbol": venue_sym,
            "side": "Buy" if norm_side == "BUY" else "Sell",
            "orderType": "Limit",
            "qty": qty_str,
            "price": px_str,
            "timeInForce": "GTC",
            "isLeverage": 0,
            "orderLinkId": order_link_id,
        }
        with guarded_spot_submission(pre_submit_check):
            res = self._signed_request("POST", "/v5/order/create", json_body=body)
        oid = verified_spot_submission(
            res, venue_sym, norm_side, qty_val, order_link_id, quantity_key="qty", price=px_val,
            client_key="orderLinkId", fill_key="cumExecQty", status_key="orderStatus", report=report_submission,
        )
        self._order_symbols[oid] = internal_sym
        self._order_meta[oid] = {
            "symbol": internal_sym,
            "side": norm_side,
            "qty": qty_val,
            "price": px_val,
            "recorded_qty": 0.0,
        }
        return oid

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        self._signed_request(
            "POST",
            "/v5/order/cancel",
            json_body={"category": "spot", "symbol": venue_sym, "orderId": raw_oid},
        )

    def get_order_by_client_id(
        self,
        client_order_id: str,
        *,
        symbol: str | None = None,
    ) -> dict[str, Any] | None:
        cid = str(client_order_id or "").strip()
        if not cid:
            return None
        params: list[tuple[str, Any]] = [("category", "spot"), ("orderLinkId", cid)]
        if symbol:
            params.append(("symbol", to_venue_symbol(symbol, self.venue_id)))
        try:
            res = self._signed_request("GET", "/v5/order/realtime", params=params)
            rows = res.get("list") or []
            if not rows:
                res = self._signed_request("GET", "/v5/order/history", params=params)
                rows = res.get("list") or []
        except BrokerError as err:
            from quant_system.venues.perps.base import is_order_not_found_error

            if is_order_not_found_error(err):
                return None
            raise
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return None
        item = verified_spot_order(rows, to_venue_symbol(symbol or "", self.venue_id), client_ref=("orderLinkId", cid))
        status, filled = _order_fill(item)
        oid = str(item["orderId"]).strip()
        sym = from_venue_symbol(item["symbol"], self.venue_id)
        if oid:
            self._order_symbols[oid] = sym
        return {
            "order_id": oid,
            "client_order_id": item["orderLinkId"],
            "symbol": sym,
            "side": str(item.get("side") or "").strip().upper(),
            "quantity": to_float(item.get("qty")),
            "filled_quantity": filled,
            "limit_price": to_float(item.get("price")),
            "status": status,
        }

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        params: list[tuple[str, Any]] = [("category", "spot"), ("orderId", raw_oid), ("symbol", venue_sym)]
        res = self._signed_request("GET", "/v5/order/realtime", params=params)
        rows = res.get("list") or []
        if not rows:
            res = self._signed_request("GET", "/v5/order/history", params=params)
            rows = res.get("list") or []
        if isinstance(rows, list) and rows and isinstance(rows[0], dict):
            item = verified_spot_order(rows, venue_sym, raw_oid)
            verify_order_terms(item, expected_order, "qty", "orderLinkId")
            status, filled = _order_fill(item)
            meta = self._order_meta.get(raw_oid)
            if meta and filled > float(meta.get("recorded_qty") or 0.0) + 1e-12:
                delta = filled - float(meta.get("recorded_qty") or 0.0)
                avg_exec_px = to_float(item.get("avgPrice"), default=float(meta.get("price") or 0.0))
                if avg_exec_px <= 0.0:
                    avg_exec_px = float(meta.get("price") or 0.0)
                self._record_spot_fill(str(meta["symbol"]), str(meta["side"]), delta, avg_exec_px)
                meta["recorded_qty"] = filled
            return status, filled
        raise BrokerError("other", f"Bybit 未找到订单状态: {raw_oid}")

    def test_connection(self) -> dict[str, Any]:
        t0 = time.perf_counter()
        try:
            q = self.quotes(["BTCUSDT"])
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            pub_ok = "BTCUSDT" in q and q["BTCUSDT"].mid > 0
            if not pub_ok:
                return {
                    "ok": False,
                    "venue": self.venue_id,
                    "market_track": self.market_track,
                    "public_quotes_ok": False,
                    "auth_configured": self.has_credentials(),
                    "auth_ok": None,
                    "latency_ms": latency_ms,
                    "message": "Bybit Spot 公开行情未返回有效 BTCUSDT 报价",
                }
            if not self.has_credentials():
                return {
                    "ok": True,
                    "venue": self.venue_id,
                    "market_track": self.market_track,
                    "public_quotes_ok": True,
                    "auth_configured": False,
                    "auth_ok": None,
                    "latency_ms": latency_ms,
                    "message": f"Bybit 公开实时行情正常 ({latency_ms:.0f}ms，免密钥可运行加密模拟盘)",
                }
            if self._auto_sync_time and not self._time_synced:
                try:
                    self.sync_server_time()
                except Exception:  # noqa: BLE001
                    pass
            t_auth = time.perf_counter()
            self.account_snapshot()
            auth_ms = round((time.perf_counter() - t_auth) * 1000.0, 2)
            total_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": True,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": True,
                "auth_configured": True,
                "auth_ok": True,
                "latency_ms": auth_ms,
                "auth_latency_ms": auth_ms,
                "total_latency_ms": total_ms,
                "message": f"Bybit Spot 行情与账户鉴权正常 · 长连接热延迟 {auth_ms:.0f}ms（总耗时 {total_ms:.0f}ms）",
            }
        except BrokerError as err:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "venue": self.venue_id,
                "market_track": self.market_track,
                "public_quotes_ok": err.category == "auth",
                "auth_configured": self.has_credentials(),
                "auth_ok": False if self.has_credentials() else None,
                "latency_ms": latency_ms,
                "message": f"Bybit Spot 连通测试失败：{err}",
            }
