"""Binance Spot (币安现货) 纯标准库适配器：零密钥免费实时行情/K线 + HMAC-SHA256 现货交易（严禁合约/杠杆）。"""

from __future__ import annotations

import json
import math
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
    verified_spot_open_orders,
    verified_spot_order,
    verified_spot_submission,
    verify_order_terms,
    unpack_place_limit_args,
)
from quant_system.venues.crypto_protocol import (
    guarded_spot_submission,
    BINANCE_SPOT_FALLBACK_BASES,
    DEFAULT_BINANCE_BASE_URL,
    datetime_to_epoch_ms,
    sha256_hex,
    execute_binance_signed_request,
    execute_public_request,
    sync_binance_server_time,
    unwrap_binance_payload,
)

# re-exports restored after lint autofix
from quant_system.venues.crypto_protocol import sign_binance_hmac_sha256 as binance_hmac_sha256  # noqa: F401  # re-export (restored after lint autofix)

_CASH_ASSETS = {"USDT", "USD"}
_FORBIDDEN_SUBSTRINGS = ("/fapi", "/dapi", "fapi.", "dapi.", "futures", "/sapi/v1/margin")
_DEFAULT_BINANCE_COST_BASIS_PATH = spot_cost_basis_path("binance")


def _assert_spot_only_url(url_or_path: str) -> None:
    lower = url_or_path.lower()
    for token in _FORBIDDEN_SUBSTRINGS:
        if token in lower:
            raise BrokerError("blocked", f"Binance 通道严禁访问合约或杠杆接口: {token}")


class BinanceSpotClient:
    """币安纯现货 REST 客户端（/api/v3，严禁 /fapi 与 /dapi）。"""

    venue_id = "binance"
    market_track = "crypto_spot"
    capabilities = VenueCapabilities(
        venue_id="binance",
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
        base_url: str = DEFAULT_BINANCE_BASE_URL,
        recv_window: int = 5000,
        timeout: float = 10.0,
        transport: TransportFn | None = None,
        clock: Callable[[], datetime] | None = None,
        cost_basis_path: Path | str | None = None,
        manual_spot: bool = False,
    ) -> None:
        clean_base = str(base_url or DEFAULT_BINANCE_BASE_URL).strip().rstrip("/")
        _assert_spot_only_url(clean_base)
        self.base_url = clean_base
        self._manual_spot = manual_spot
        self._manual_owner = ""
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self.recv_window = max(1000, int(recv_window))
        self.timeout = max(1.0, float(timeout))
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._has_custom_transport = transport is not None
        self._auto_sync_time = clock is None and transport is None
        cached_off = get_cached_time_offset_ms("binance_spot") if self._auto_sync_time else None
        self._time_offset_ms = cached_off if cached_off is not None else 0
        self._time_synced = cached_off is not None
        if manual_spot and transport is None:
            from quant_system.net.market_proxy import read_pin, tunnel_port

            transport = make_json_transport(venue_label="Binance Spot", required_tunnel=tunnel_port(read_pin()))
        self._transport = transport or make_json_transport(venue_label="Binance Spot")
        self._order_symbols: dict[str, str] = {}
        self._cid_symbols: dict[str, str] = {}
        self._order_meta: dict[str, dict[str, Any]] = {}
        self._last_prices: dict[str, float] = {}
        self._symbol_filters: dict[str, dict[str, Any]] = {}
        self._explicit_cost_basis_path = Path(cost_basis_path) if cost_basis_path is not None else None
        self._mem_cost_basis: dict[str, dict[str, Any]] = {}

    def _set_base_url(self, base: str) -> None:
        self.base_url = base

    def sync_server_time(self) -> int:
        """调用币安免费公共授时接口 /api/v3/time 校准本机时钟偏移，彻底根治 -1021 时间超前拒签。"""
        self._time_offset_ms = sync_binance_server_time(
            self._transport,
            self.base_url,
            "/api/v3/time",
            timeout=self.timeout,
            cache_key="binance_spot",
            clock=self._clock,
            persist_cache=self._auto_sync_time,
            fallback_bases=BINANCE_SPOT_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
            default_offset_ms=self._time_offset_ms,
        )
        self._time_synced = True
        return self._time_offset_ms

    def has_credentials(self) -> bool:
        return bool(self._api_key and self._api_secret)

    def _candidate_bases(self) -> list[str]:
        return build_failover_bases(self.base_url, BINANCE_SPOT_FALLBACK_BASES)

    def _public_request(self, path: str, params: list[tuple[str, Any]] | dict[str, Any] | None = None) -> Any:
        _assert_spot_only_url(path)
        return execute_public_request(
            self._transport,
            self.base_url,
            path,
            params,
            timeout=self.timeout,
            venue_label="Binance Spot",
            unwrap_fn=lambda p: unwrap_binance_payload(p, venue_label="Binance"),
            fallback_bases=BINANCE_SPOT_FALLBACK_BASES,
            on_base_switch=self._set_base_url,
        )

    def _signed_request(
        self,
        method: str,
        path: str,
        params: list[tuple[str, Any]] | dict[str, Any] | None = None,
    ) -> Any:
        _assert_spot_only_url(path)
        if not self.has_credentials():
            raise BrokerError("auth", "未配置 Binance Spot API Key / Secret")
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
            venue_label="Binance Spot",
            fallback_bases=BINANCE_SPOT_FALLBACK_BASES,
            resync_fn=None if self._manual_spot and method == "POST" else self.sync_server_time,
            pre_sync_fn=self.sync_server_time if (self._auto_sync_time and not self._time_synced) else None,
            cache_key="binance_spot",
            clear_cache_on_drift=self._auto_sync_time,
            on_base_switch=self._set_base_url,
            unwrap_fn=lambda p: unwrap_binance_payload(p, venue_label="Binance"),
        )

    def quotes(self, symbols: Sequence[str]) -> dict[str, Quote]:
        wanted = [to_venue_symbol(s, self.venue_id) for s in symbols if str(s).strip()]
        if not wanted:
            return {}
        if len(wanted) == 1:
            payload = self._public_request("/api/v3/ticker/bookTicker", {"symbol": wanted[0]})
            rows = [payload] if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        else:
            symbols_json = json.dumps(wanted, separators=(",", ":"))
            payload = self._public_request("/api/v3/ticker/bookTicker", {"symbols": symbols_json})
            rows = payload if isinstance(payload, list) else ([payload] if isinstance(payload, dict) else [])

        wanted_set = set(wanted)
        now = ensure_utc(self._clock())
        out: dict[str, Quote] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
            if not sym or sym not in wanted_set:
                continue
            bid = to_float(row.get("bidPrice"))
            ask = to_float(row.get("askPrice"))
            last = to_float(row.get("lastPrice"))
            if last <= 0 and bid > 0 and ask > 0:
                last = round((bid + ask) / 2.0, 8)
            if last > 0:
                self._last_prices[sym] = last
            ts = ms_to_utc(row.get("time"), fallback=now)
            out[sym] = Quote(symbol=sym, bid=bid, ask=ask, last=last, timestamp=ts)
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
        params: dict[str, Any] = {
            "symbol": venue_sym,
            "interval": interval,
            "limit": min(1000, max(1, int(limit))),
        }
        if start is not None:
            params["startTime"] = int(ensure_utc(start).timestamp() * 1000)
        if end is not None:
            params["endTime"] = int(ensure_utc(end).timestamp() * 1000)

        rows = self._public_request("/api/v3/klines", params)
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
        return self._klines(symbol, interval="1d", start=start, end=end, limit=max(30, int(days)))

    def minute_bars(
        self,
        symbol: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> list[Bar]:
        return self._klines(symbol, interval="1m", start=start, end=end, limit=1000)

    def _resolve_cost_basis_path(self) -> Path | None:
        if self._explicit_cost_basis_path is not None:
            if self._manual_spot:
                if not self._manual_owner:
                    return None
                return self._explicit_cost_basis_path.with_name(f"spot_cost_{self._manual_owner}.json")
            return self._explicit_cost_basis_path
        cur = spot_cost_basis_path(self.venue_id)
        if self._has_custom_transport and cur == _DEFAULT_BINANCE_COST_BASIS_PATH:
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

    def _reconcile_cost_from_my_trades(self, symbol: str, held_qty: float) -> float:
        """调用 /api/v3/myTrades 回溯现货历史成交计算真实持仓均价（接口不可用时优雅返回 0.0）。"""
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        try:
            rows = self._signed_request("GET", "/api/v3/myTrades", [("symbol", venue_sym), ("limit", 50)])
        except Exception:  # noqa: BLE001
            return 0.0
        if not isinstance(rows, list) or not rows:
            return 0.0
        running_qty = 0.0
        running_avg = 0.0
        ordered = sorted(
            (r for r in rows if isinstance(r, dict)),
            key=lambda item: int(to_float(item.get("time"), 0.0)),
        )
        for tr in ordered:
            t_qty = to_float(tr.get("qty"), 0.0)
            t_px = to_float(tr.get("price"), 0.0)
            if t_qty <= 1e-12 or t_px <= 0.0:
                continue
            is_buyer = bool(tr.get("isBuyer", True))
            if is_buyer:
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

    def get_symbol_filters(self, symbol: str) -> dict[str, Any]:
        """缓存获取 /api/v3/exchangeInfo 中的 LOT_SIZE 与 PRICE_FILTER 步进约束（缺失时优雅降级）。"""
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        if venue_sym in self._symbol_filters:
            return self._symbol_filters[venue_sym]
        try:
            info = self._public_request("/api/v3/exchangeInfo", [("symbol", venue_sym)])
            if isinstance(info, dict) and isinstance(info.get("symbols"), list):
                for item in info["symbols"]:
                    if not isinstance(item, dict):
                        continue
                    s_name = str(item.get("symbol") or "").strip().upper()
                    if not s_name:
                        continue
                    step_sz: str | None = None
                    min_qty: float = 0.0
                    tick_sz: str | None = None
                    for flt in item.get("filters") or []:
                        if not isinstance(flt, dict):
                            continue
                        ftype = str(flt.get("filterType") or "").upper()
                        if ftype == "LOT_SIZE":
                            step_sz = str(flt.get("stepSize") or "") or None
                            min_qty = to_float(flt.get("minQty"), 0.0)
                        elif ftype == "PRICE_FILTER":
                            tick_sz = str(flt.get("tickSize") or "") or None
                    if self._manual_spot:
                        if (len(info["symbols"]) != 1 or s_name != venue_sym or item.get("status") != "TRADING"
                                or item.get("isSpotTradingAllowed") is not True
                                or item.get("quoteAsset") != "USDT" or "LIMIT" not in item.get("orderTypes", [])):
                            raise BrokerError("blocked", "无法核实币安现货交易权限")
                        rules = {r["filterType"]: r for r in item["filters"]}
                        if len(rules) != len(item["filters"]):
                            raise BrokerError("blocked", "现货交易规则重复")
                        lots, prices = rules["LOT_SIZE"], rules["PRICE_FILTER"]
                        value = rules.get("NOTIONAL") or rules["MIN_NOTIONAL"]
                        self._symbol_filters[s_name] = {
                            "step_size": step_sz, "tick_size": tick_sz, "min_qty": lots["minQty"],
                            "max_qty": lots["maxQty"], "min_price": prices["minPrice"],
                            "max_price": prices["maxPrice"], "min_notional": value["minNotional"],
                            "max_notional": value["maxNotional"] if "NOTIONAL" in rules else None,
                        }
                        return self._symbol_filters[s_name]
                    self._symbol_filters[s_name] = {
                        "step_size": step_sz,
                        "min_qty": min_qty,
                        "tick_size": tick_sz,
                    }
        except Exception:  # noqa: BLE001
            pass
        if self._manual_spot:
            raise BrokerError("blocked", "币安现货交易规则不可用")
        return self._symbol_filters.setdefault(venue_sym, {})

    def account_snapshot(self, account_id: str | None = None) -> tuple[str, float, dict[str, Position]]:
        acct = str(account_id or "binance-spot").strip() or "binance-spot"
        payload = self._signed_request("GET", "/api/v3/account")
        if not isinstance(payload, dict) or payload.get("accountType", "SPOT") != "SPOT":
            raise BrokerError("other", "Binance 账户信息结构无效")
        if self._manual_spot and (payload.get("canTrade") is not True or payload.get("accountType") != "SPOT"):
            raise BrokerError("blocked", "无法确认现货账户交易权限")
        if self._manual_spot:
            uid = payload.get("uid")
            if type(uid) is not int or uid <= 0:
                raise BrokerError("blocked", "币安现货账户归属无法确认")
            acct = str(uid)
            owner = sha256_hex(acct)
            if self._manual_owner and owner != self._manual_owner:
                raise BrokerError("blocked", "手工实盘账户已变更")
            self._manual_owner = owner
        balances = payload.get("balances")
        if not isinstance(balances, list):
            raise BrokerError("other", "Binance 账户缺少 balances 列表")

        cmap = self._load_cost_basis_map()
        cmap_dirty = False
        cash = 0.0
        positions: dict[str, Position] = {}
        seen: set[str] = set()
        for row in balances:
            if not isinstance(row, dict) or not isinstance(row.get("asset"), str):
                raise BrokerError("blocked", "Binance 现货资产明细无效")
            asset = row["asset"].strip().upper()
            if not asset or asset in seen:
                raise BrokerError("blocked", "Binance 资产币种缺失或重复")
            seen.add(asset)
            free = to_float(row.get("free"), -1.0)
            locked = to_float(row.get("locked", 0), -1.0)
            total = free + locked
            if free < 0 or locked < 0 or not math.isfinite(total):
                raise BrokerError("blocked", "Binance 可用或冻结数量无效")
            free = spot_available(row["free"])
            if asset == "USDT":
                cash = free
                continue
            if asset in _CASH_ASSETS:
                continue
            sym = f"{asset}USDT"
            if total == 0:
                if sym in cmap:
                    cmap.pop(sym, None)
                    cmap_dirty = True
                continue

            rec = cmap.get(sym) or {}
            cb_avg = to_float(rec.get("avg_price"), 0.0)
            cb_qty = to_float(rec.get("quantity"), 0.0)

            # 若本地尚无成本或持仓数量变动，优先尝试从 /api/v3/myTrades 对账真实成交成本
            if cb_avg <= 0.0 or abs(total - cb_qty) > 1e-6:
                reconciled = self._reconcile_cost_from_my_trades(sym, total)
                if reconciled > 0.0:
                    cb_avg = reconciled
                    cmap = self._load_cost_basis_map()
                elif cb_avg <= 0.0:
                    # 若 myTrades 不可用，检查本实例近期已挂买单价格结转
                    for meta in self._order_meta.values():
                        if meta.get("symbol") == sym and meta.get("side") == "BUY" and float(meta.get("price") or 0.0) > 0.0:
                            cb_avg = float(meta["price"])
                            meta["recorded_qty"] = float(meta.get("qty") or total)
                            cmap[sym] = {
                                "avg_price": round(cb_avg, 8),
                                "quantity": round(total, 8),
                                "updated_at": ensure_utc(self._clock()).isoformat(),
                            }
                            cmap_dirty = True
                            break

            px = self._last_prices.get(sym, 0.0)
            avg_px = cb_avg if cb_avg > 0.0 else px
            val_px = px if px > 0.0 else avg_px
            mkt_val = round(total * val_px, 4) if val_px > 0.0 else 0.0
            positions[sym] = SpotPosition(symbol=sym, quantity=total, available_quantity=free, avg_price=avg_px, market_value=mkt_val)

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
        params: dict[str, Any] = {}
        if symbol:
            params["symbol"] = to_venue_symbol(symbol, self.venue_id)
        rows = self._signed_request("GET", "/api/v3/openOrders", params)
        orders: list[OpenOrder] = []
        for row in verified_spot_open_orders(rows, "origQty"):
            oid = str(row["orderId"]).strip()
            sym = from_venue_symbol(row["symbol"], self.venue_id)
            self._order_symbols[oid] = sym
            orders.append(
                OpenOrder(
                    order_id=oid,
                    symbol=sym,
                    side=str(row.get("side") or "").strip().upper(),
                    quantity=to_float(row.get("origQty")),
                    filled_quantity=to_float(row.get("executedQty")),
                    limit_price=to_float(row.get("price")),
                    status=str(row.get("status") or "NEW").strip().upper(),
                    created_at=ms_to_utc(row.get("time"), fallback=ref),
                )
            )
        return orders

    def _resolve_order_symbol_and_id(self, order_id: str, explicit_symbol: str | None) -> tuple[str, str]:
        raw = str(order_id or "").strip()
        if ":" in raw:
            prefix, oid = raw.split(":", 1)
            sym = to_venue_symbol(explicit_symbol or prefix, self.venue_id)
            return sym, oid.strip()
        if explicit_symbol:
            return to_venue_symbol(explicit_symbol, self.venue_id), raw
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        self.open_orders()
        cached = self._order_symbols.get(raw)
        if cached:
            return to_venue_symbol(cached, self.venue_id), raw
        raise BrokerError("rejected", f"Binance Spot 订单 {raw} 缺少对应交易对 symbol")

    def place_limit(self, *args: Any, report_submission: Any = None, pre_submit_check: Callable[[], bool] | None = None, **kwargs: Any) -> str:
        kw = dict(kwargs)
        explicit_cid = kw.pop("client_order_id", None) or kw.pop("newClientOrderId", None)
        _acct_id, symbol, side, qty, limit_price = unpack_place_limit_args(*args, **kw)
        venue_sym = to_venue_symbol(symbol, self.venue_id)
        internal_sym = from_venue_symbol(venue_sym, self.venue_id)
        norm_side = str(side or "").strip().upper()
        if norm_side not in {"BUY", "SELL"}:
            raise BrokerError("rejected", f"Binance 不支持的委托方向：{side}")
        if not (math.isfinite(float(qty)) and math.isfinite(float(limit_price))) or qty <= 0 or limit_price <= 0:
            raise BrokerError("rejected", "Binance 下单数量与限价必须为有限正数 (> 0)")

        qty_str, px_str = spot_limit_terms(self, venue_sym, norm_side, qty, limit_price, report_submission)
        qty_val, px_val = float(qty_str), float(px_str)

        cid = str(explicit_cid or generate_client_order_id("PQBS"))
        self._cid_symbols[cid] = internal_sym
        params = [
            ("symbol", venue_sym),
            ("side", norm_side),
            ("type", "LIMIT"),
            ("timeInForce", "GTC"),
            ("quantity", qty_str),
            ("price", px_str),
            ("newClientOrderId", cid),
        ]
        with guarded_spot_submission(pre_submit_check):
            resp = self._signed_request("POST", "/api/v3/order", params)
        oid = verified_spot_submission(
            resp, venue_sym, norm_side, qty_val, cid, quantity_key="origQty", price=px_val,
            client_key="clientOrderId", fill_key="executedQty", report=report_submission,
        )
        self._order_symbols[oid] = internal_sym

        exec_qty = to_float(resp.get("executedQty"), 0.0)
        status_u = str(resp.get("status") or "").strip().upper()
        if exec_qty <= 0.0 and status_u == "FILLED":
            exec_qty = qty_val
        if exec_qty > 0.0:
            quote_qty = to_float(resp.get("cummulativeQuoteQty"), 0.0)
            fill_px = (quote_qty / exec_qty) if quote_qty > 0.0 else (to_float(resp.get("price"), px_val) or px_val)
            self._record_spot_fill(internal_sym, norm_side, exec_qty, fill_px)
        self._order_meta[oid] = {
            "symbol": internal_sym,
            "side": norm_side,
            "qty": qty_val,
            "price": px_val,
            "recorded_qty": exec_qty,
        }
        return oid

    def cancel(self, *args: Any, **kwargs: Any) -> None:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        self._signed_request(
            "DELETE",
            "/api/v3/order",
            [("symbol", venue_sym), ("orderId", raw_oid)],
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
        resolved_sym = symbol or self._cid_symbols.get(cid)
        if not resolved_sym:
            rows = self._signed_request("GET", "/api/v3/openOrders", {})
            for row in (rows if isinstance(rows, list) else []):
                if isinstance(row, dict) and str(row.get("clientOrderId") or "").strip() == cid:
                    oid = str(row.get("orderId") or "").strip()
                    sym = from_venue_symbol(str(row.get("symbol") or ""), self.venue_id)
                    row = verified_spot_order(row, to_venue_symbol(sym, self.venue_id), client_ref=("clientOrderId", cid))
                    if oid:
                        self._order_symbols[oid] = sym
                    return {
                        "order_id": oid,
                        "client_order_id": cid,
                        "symbol": sym,
                        "side": str(row.get("side") or "").strip().upper(),
                        "quantity": to_float(row.get("origQty")),
                        "filled_quantity": confirmed_fill(row.get("executedQty"), row.get("status")),
                        "limit_price": to_float(row.get("price")),
                        "status": str(row.get("status") or "NEW").strip().upper(),
                    }
            return None
        venue_sym = to_venue_symbol(resolved_sym, self.venue_id)
        try:
            resp = self._signed_request(
                "GET",
                "/api/v3/order",
                [("symbol", venue_sym), ("origClientOrderId", cid)],
            )
        except BrokerError as err:
            from quant_system.venues.perps.base import is_order_not_found_error

            if is_order_not_found_error(err):
                return None
            raise
        if not isinstance(resp, dict) or resp.get("orderId") is None:
            return None
        resp = verified_spot_order(resp, venue_sym, client_ref=("clientOrderId", cid))
        oid = str(resp["orderId"]).strip()
        sym = from_venue_symbol(resp["symbol"], self.venue_id)
        if oid:
            self._order_symbols[oid] = sym
        return {
            "order_id": oid,
            "client_order_id": resp["clientOrderId"],
            "symbol": sym,
            "side": str(resp.get("side") or "").strip().upper(),
            "quantity": to_float(resp.get("origQty")),
            "filled_quantity": confirmed_fill(resp.get("executedQty"), resp.get("status")),
            "limit_price": to_float(resp.get("price")),
            "status": str(resp.get("status") or "UNKNOWN").strip().upper(),
        }

    def base_commission(self, symbol: str, order_id: str, side: str, filled: float) -> float:
        """只以同一委托的完整成交明细核算基础币扣费。"""
        from decimal import Decimal

        pair, oid = self._resolve_order_symbol_and_id(order_id, symbol)
        if not pair.endswith("USDT") or side not in ("BUY", "SELL") or not oid.isdigit():
            raise ValueError("无法确认委托身份")
        rows = self._signed_request("GET", "/api/v3/myTrades",
                                    [("symbol", pair), ("orderId", oid), ("limit", 1000)])
        total = fee = Decimal(0)
        seen = set()
        for row in rows:
            trade = row["id"]
            qty, cost = Decimal(str(row["qty"])), Decimal(str(row["commission"]))
            asset = row["commissionAsset"]
            if (type(trade) is not int or trade < 0 or trade in seen or str(row["orderId"]) != oid
                    or row["symbol"] != pair or row["isBuyer"] is not (side == "BUY")
                    or not qty.is_finite() or qty <= 0 or not cost.is_finite() or cost < 0
                    or not isinstance(asset, str) or not asset.isalnum() or not asset.isupper()):
                raise ValueError("成交明细无法核实")
            seen.add(trade)
            total += qty
            if asset == pair[:-4]:
                fee += cost
        if total != Decimal(str(filled)) or fee >= total:
            raise ValueError("成交明细未齐")
        return float(fee)

    def get_order_status(self, *args: Any, expected_order: dict | None = None, **kwargs: Any) -> tuple[str, float]:
        _acct_id, order_id, explicit_sym = unpack_order_ref_args(*args, **kwargs)
        venue_sym, raw_oid = self._resolve_order_symbol_and_id(order_id, explicit_sym)
        resp = self._signed_request(
            "GET",
            "/api/v3/order",
            [("symbol", venue_sym), ("orderId", raw_oid)],
        )
        if not isinstance(resp, dict):
            raise BrokerError("other", "Binance 订单状态返回无效")
        verified_spot_order(resp, venue_sym, raw_oid)
        verify_order_terms(resp, expected_order, "origQty", "clientOrderId")
        status = str(resp.get("status") or "").strip().upper()
        if status == "CANCELED":
            status = "CANCELED"
        filled = confirmed_fill(resp.get("executedQty"), status)
        meta = self._order_meta.get(raw_oid)
        if meta and filled > float(meta.get("recorded_qty") or 0.0) + 1e-12:
            delta = filled - float(meta.get("recorded_qty") or 0.0)
            quote_qty = to_float(resp.get("cummulativeQuoteQty"), 0.0)
            fill_px = (quote_qty / filled) if (quote_qty > 0.0 and filled > 0.0) else float(meta.get("price") or 0.0)
            self._record_spot_fill(str(meta["symbol"]), str(meta["side"]), delta, fill_px)
            meta["recorded_qty"] = filled
        return status, filled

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
                    "message": "Binance Spot 公开行情未返回有效 BTCUSDT 报价",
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
                    "message": f"Binance 公开实时行情正常 ({latency_ms:.0f}ms，免密钥可运行加密模拟盘)",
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
                "message": f"Binance Spot 行情与账户鉴权正常 · 长连接热延迟 {auth_ms:.0f}ms（总耗时 {total_ms:.0f}ms）",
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
                "message": f"Binance Spot 连通测试失败：{err}",
            }
