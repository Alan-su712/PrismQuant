"""终端只读行情。显式渠道只访问该渠道的公开行情，不尝试别家或其他产品。"""

from __future__ import annotations

import json
import math
import re
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import parse_qs, urlencode, urlsplit


def request_parameters(handler: Any, qs: dict[str, list[str]]) -> dict[str, list[str]]:
    """路由默认会丢弃空值，显式空渠道与未选渠道必须区分。"""
    raw = urlsplit(getattr(handler, "path", "")).query
    return parse_qs(raw, keep_blank_values=True) if raw else qs


def query_venue(qs: dict[str, list[str]]) -> str:
    """禁止互相冲突的渠道标记在不同服务中取到不同的值。"""
    keys = {"broker", "brokerid", "venue", "venueid", "exchange"}
    values = {str(v).strip().lower() for k, vs in qs.items()
              if k.lower().replace("_", "").replace("-", "") in keys for v in vs}
    names = {"moomoo" if v == "futu" else v for v in values}
    if not names:
        return ""
    if len(names) != 1 or not re.fullmatch("[a-z0-9_]{1,24}", next(iter(names))):
        raise ValueError("渠道标记无效或冲突")
    return names.pop()


def read_source(qs: dict[str, list[str]], market: str) -> dict[str, str]:
    stock = market.strip().lower() in {"tradfi", "us", "stock", "equity", "equities", "schwab"}
    if not stock and market.strip().lower() != "crypto":
        raise ValueError("不支持的市场")
    if any(len(qs.get(key, [""])) != 1 for key in ("market", "symbol", "interval")):
        raise ValueError("市场、标的或周期重复")
    venue = query_venue(qs)
    products = {str(v).strip().lower() for k, vs in qs.items()
                if k.lower().replace("_", "").replace("-", "") in {"producttype", "product"} for v in vs}
    if not venue and not products:
        return {}
    if len(products) > 1 or "" in products:
        raise ValueError("交易产品标记无效或冲突")
    venue = venue or ("schwab" if stock else "binance")
    default = "equity" if stock else ("spot" if venue == "binance" else "perpetual")
    product = products.pop() if products else default
    if product not in {"equity", "spot", "perpetual"}:
        raise ValueError("不支持的交易产品")
    return {"venue": venue, "product_type": product}


def supported(market: str, venue: str, product: str, symbol: str) -> bool:
    if market == "tradfi":
        return (product == "equity" and venue in {"schwab", "ibkr", "moomoo"}
                and re.fullmatch(r"[A-Z][A-Z0-9.\-]{0,15}", symbol) is not None)
    if product == "spot" and venue == "binance":
        return re.fullmatch(r"[A-Z0-9]{1,20}(?:USDT|USDC|FDUSD|BUSD)", symbol) is not None
    return (product == "perpetual" and venue in {"binance", "bybit", "okx", "bitget"}
            and re.fullmatch(r"[A-Z0-9]{1,20}USDT", symbol) is not None)


def positive(raw: Any) -> float:
    val = float(raw)
    if isinstance(raw, bool) or not math.isfinite(val) or val <= 0:
        raise ValueError("价格或数量无效")
    return val


def _levels(rows: list, *, bids: bool, multiplier: float | None) -> list[dict]:
    if not isinstance(rows, list):
        raise ValueError("盘口不是档位列表")
    levels = []
    cumulative = 0.0
    for raw in rows[:6]:
        if not isinstance(raw, (tuple, list)) or len(raw) < 2:
            raise ValueError("盘口档位缺少价格或数量")
        px, qty = positive(raw[0]), positive(raw[1])
        if levels and (px >= levels[-1]["price"] if bids else px <= levels[-1]["price"]):
            raise ValueError("盘口档位异常")
        if multiplier is not None:
            cumulative = positive(cumulative + px * qty * multiplier)
        levels.append({"price": px, "amount": qty, "total": round(cumulative, 2) if multiplier is not None else None})
    if not levels:
        raise ValueError("缺少盘口档位")
    return levels


# 交易所时钟可能略快。仅展示成交与涨跌时使用，深度和交易校验保持严格。
DISPLAY_SKEW_MS = 1500


def _ms(value: Any, *, display: bool = False) -> int:
    stamp = int(value)
    if not 10**12 <= stamp <= int(time.time() * 1000) + (DISPLAY_SKEW_MS if display else 0):
        raise ValueError("交易所毫秒时间异常")
    return stamp


def subscribed_us_book(host: str, port: int, symbol: str) -> dict[str, Any]:
    """只读本机已有订阅。不开通或变更订阅，退出时只关闭本次创建的行情连接。"""
    if host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("仅接入本机行情网关")
    try:
        import moomoo as sdk
    except ImportError:
        import futu as sdk

    code = "US." + symbol
    ctx = sdk.OpenQuoteContext(host=host, port=port, is_async_connect=True)
    try:
        ctx.set_sync_query_connect_timeout(2)
        status, subscriptions = ctx.query_subscription(is_all_conn=True)
        if status != sdk.RET_OK or code not in subscriptions["sub_list"].get("ORDER_BOOK", []):
            raise ValueError("未订阅该标的盘口")
        status, data = ctx.get_order_book(code, num=6)
        if status != sdk.RET_OK or data["code"] != code:
            raise ValueError("缺少该标的盘口")
    finally:
        ctx.close()
    bids = _levels(data["Bid"], bids=True, multiplier=1.0)
    asks = _levels(data["Ask"], bids=False, multiplier=1.0)
    bid, ask = bids[0]["price"], asks[0]["price"]
    if bid > ask:
        raise ValueError("盘口倒挂")
    multi = max(len(bids), len(asks)) > 1
    return {
        "feed_source": "moomoo_opend", "depth_mode": "l2_book" if multi else "l1_book",
        "tape_mode": "unavailable", "recent_trades": [], "healthy": True,
        "bids": bids, "asks": list(reversed(asks)), "bid": bid, "ask": ask,
        "bid_size": bids[0]["amount"], "ask_size": asks[0]["amount"],
        "mid_price": positive((bid + ask) / 2), "last_price": None, "quote_time_ms": 0,
    }


class PublicCryptoFeed:
    """合约、现货的请求参数和响应校验共用同一个交易所与交易对。"""

    def __init__(self, get: Callable[[str, float], bytes], venue: str, product: str, symbol: str = ""):
        self.get = get
        self.venue = venue
        self.symbol = symbol
        self.product = product
        self.params = {"symbol": symbol} if symbol else {}
        if venue == "binance":
            self.root = ("https://data-api.binance.vision/api/v3/" if product == "spot"
                         else "https://fapi.binance.com/fapi/v1/")
        elif venue == "bybit":
            self.root = "https://api.bybit.com/v5/market/"
            self.params["category"] = "linear"
        elif venue == "bitget":
            self.root = "https://api.bitget.com/api/v2/mix/market/"
            self.params["productType"] = "USDT-FUTURES"
        elif venue == "okx":
            self.root = "https://www.okx.com/api/v5/market/"
            self.params = {"instId": symbol[:-4] + "-USDT-SWAP"} if symbol else {"instType": "SWAP"}
        else:
            raise ValueError("不支持的行情渠道")

    def _read(self, resource: str, **kwargs: Any) -> Any:
        params = urlencode({**self.params, **kwargs})
        url = self.root + resource + ("?" + params if params else "")
        data = json.loads(self.get(url, 2.5).decode("utf-8"))
        if self.venue == "binance":
            return data
        if self.venue == "bybit":
            if str(data["retCode"]) != "0":
                raise ValueError("行情请求失败")
            result = data["result"]
            if result.get("category", "linear") != "linear" or result.get("s", result.get("symbol")) not in (None, self.symbol):
                raise ValueError("产品或标的不一致")
            return result if resource == "orderbook" else result["list"]
        if data["code"] != ("0" if self.venue == "okx" else "00000"):
            raise ValueError("行情请求失败")
        return data["data"]

    def tickers(self, symbols: list[str]) -> dict[str, dict[str, Any]]:
        """每批只读一次公开成交统计，既不请求持仓，也不以标记价填空。"""
        if self.venue == "binance":
            params = {"symbols": json.dumps(symbols, separators=(",", ":"))} if self.product == "spot" else {}
            rows = self._read("ticker/24hr", **params)
        else:
            rows = self._read("tickers")
        if not isinstance(rows, list):
            raise ValueError("批量行情格式异常")
        wanted = {(s[:-4] + "-USDT-SWAP" if self.venue == "okx" else s): s for s in symbols}
        px_key, change_key, clock = {
            "binance": ("lastPrice", "priceChangePercent", "closeTime"),
            "bybit": ("lastPrice", "price24hPcnt", ""),
            "okx": ("last", "open24h", "ts"),
            "bitget": ("lastPr", "change24h", "ts"),
        }[self.venue]
        quotes = {}
        seen = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            symbol = wanted.get(str(row.get("instId" if self.venue == "okx" else "symbol")))
            if not symbol:
                continue
            if symbol in seen:
                quotes.pop(symbol, None)
                continue
            seen.add(symbol)
            if (row.get("productType", self.params.get("productType")) != self.params.get("productType")
                    or row.get("instType", self.params.get("instType")) != self.params.get("instType")
                    or row.get("category", self.params.get("category")) != self.params.get("category")):
                continue
            try:
                price = positive(row[px_key])
                quote = {"price": price}
                if clock and row.get(clock) not in (None, ""):
                    quote["ts_ms"] = _ms(row[clock], display=True)
            except (ValueError, KeyError, TypeError, OverflowError):
                continue
            try:
                value = float(row[change_key])
                if self.venue == "okx":
                    value = (price / positive(value) - 1) * 100
                elif self.venue != "binance":
                    value *= 100
                if math.isfinite(value) and not isinstance(row[change_key], bool):
                    quote["change_pct"] = round(value, 8)
            except (ValueError, KeyError, TypeError, OverflowError):
                pass
            quotes[symbol] = quote
        return quotes

    def depth(self, multiplier: float | None) -> tuple[list, list, int]:
        if self.venue == "bybit":
            data = self._read("orderbook", limit=20)
        elif self.venue == "okx":
            data = self._read("books", sz=20)[0]
        elif self.venue == "bitget":
            data = self._read("merge-depth", limit=15, precision="scale0")
        else:
            data = self._read("depth", limit=10)
        return self.parse_depth(data, multiplier)

    def parse_depth(self, data: dict, multiplier: float | None) -> tuple[list, list, int]:
        if (data.get("s", self.symbol) != self.symbol or data.get("symbol", self.symbol) != self.symbol
                or ("instId" in data and data["instId"] != self.params.get("instId"))):
            raise ValueError("深度标的不一致")
        for key, expected in (("productType", self.params.get("productType", self.product)),
                              ("instType", "SWAP" if self.venue == "okx" else self.product),
                              ("category", self.params.get("category", self.product))):
            if key in data and str(data[key]).lower() != expected.lower():
                raise ValueError("深度产品不一致")
        bids = _levels(data.get("b", data.get("bids")), bids=True, multiplier=multiplier)
        asks = _levels(data.get("a", data.get("asks")), bids=False, multiplier=multiplier)
        if bids[0]["price"] > asks[0]["price"]:
            raise ValueError("盘口倒挂")
        times = [_ms(data[k]) for k in ("ts", "E", "T") if k in data]
        if not times and self.product != "spot":
            raise ValueError("深度缺少时间")
        return bids, asks, min(times, default=0)

    def okx_contract_value(self) -> float:
        """仅在同一永续合约明确以基础币计值时折算名义金额。"""
        url = "https://www.okx.com/api/v5/public/instruments?" + urlencode({"instType": "SWAP", **self.params})
        payload = json.loads(self.get(url, 2.5).decode("utf-8"))
        row = payload["data"][0]
        if (payload["code"] != "0" or row["instId"] != self.params["instId"]
                or row["ctValCcy"] != self.symbol[:-4] or row["instType"] != "SWAP"):
            raise ValueError("无法核实合约面值")
        return positive(row["ctVal"])

    def trades(self) -> list[dict[str, Any]]:
        endpoint = {"bybit": "recent-trade", "bitget": "fills"}.get(self.venue, "trades")
        rows = self._read(endpoint, limit=20)
        result = []
        for row in rows:
            if row.get("symbol", self.symbol) != self.symbol or row.get("instId") != self.params.get("instId"):
                raise ValueError("成交标的不一致")
            if self.venue == "binance":
                if not isinstance(row.get("isBuyerMaker"), bool):
                    raise ValueError("缺少主动方向")
                side = "sell" if row["isBuyerMaker"] else "buy"
            else:
                side = row["side"].lower()
            ts = _ms(row.get("ts") or row["time"], display=True)
            if side not in {"buy", "sell"}:
                raise ValueError("成交方向或时间无效")
            result.append({"price": positive(row.get("px", row.get("price"))),
                           "amount": positive(row.get("sz", row.get("size", row.get("qty")))),
                           "side": side, "ts_ms": ts})
        return sorted(result, key=lambda row: row["ts_ms"], reverse=True)[:16]

    def candles(self, interval: str, limit: int) -> list[dict[str, Any]]:
        self.history_exhausted = False
        if interval == "1d" and limit > 1000:
            return self._daily_history(limit)
        return self._page(interval, limit)

    def _daily_history(self, limit: int) -> list[dict[str, Any]]:
        # 保留最近页，较早页不可用时既不推算缺口，也不改用其他交易所。
        start = int(datetime(2022, 1, 1, tzinfo=timezone.utc).timestamp())
        bars = self._page("1d", min(limit, 1000))
        while bars and bars[0]["t"] > start and len(bars) < limit:
            before = bars[0]["t"]
            try:
                page = self._page("1d", min(limit - len(bars), 1000), before * 1000)
            except Exception:
                break
            if not page:
                self.history_exhausted = True
                break
            if page[-1]["t"] + 86400 != before:
                break
            bars = page + bars
        return [bar for bar in bars if bar["t"] >= start]

    def history_page(self, interval: str, before: int) -> list[dict[str, Any]]:
        rows = self._page(interval, 1000, before * 1000)
        return [bar for bar in rows if 1640995200 <= bar["t"] < before]

    def _page(self, interval: str, limit: int, before: int = 0) -> list[dict[str, Any]]:
        if self.venue == "binance":
            rows = self._read("klines", interval=interval, limit=limit, **({"endTime": before - 1} if before else {}))
        elif self.venue == "bybit":
            iv = {"1h": "60", "4h": "240", "1d": "D"}.get(interval, interval.rstrip("m"))
            rows = self._read("kline", interval=iv, limit=limit, **({"end": before - 1} if before else {}))
        else:
            iv = {"1h": "1H", "4h": "4H", "1d": "1Dutc"}.get(interval, interval)
            if self.venue == "okx":
                rows = (self._read("history-candles", bar=iv, limit=min(limit, 100), after=before) if before
                        else self._read("candles", bar=iv, limit=min(limit, 300)))
            else:
                rows = (self._read("history-candles", granularity=iv, limit=min(limit, 90), endTime=before) if before
                        else self._read("candles", granularity=iv, limit=limit))
        candles = {}
        for row in rows:
            if not isinstance(row, list):
                raise ValueError("行情柱结构异常")
            ts = _ms(row[0]) // 1000
            o, h, low, c = map(positive, row[1:5])
            volume = float(row[5])
            if (ts in candles or low > min(o, c) or h < max(o, c)
                    or not math.isfinite(volume) or volume < 0):
                raise ValueError("行情柱异常")
            candles[ts] = {"t": ts, "o": o, "h": h, "l": low, "c": c, "v": volume}
        return [candles[t] for t in sorted(candles)[-limit:]]


def batch_quotes(qs: dict[str, list[str]], get: Callable[[str, float], bytes]) -> dict[str, Any]:
    """批量查询要求显式指定渠道、产品和标的。暂未接入无凭据的美股批量行情。"""
    required = {"market", "product_type", "symbols"}
    if (not required.issubset(qs) or set(qs) - required - {"venue", "broker"}
            or any(len(values) != 1 for values in qs.values())):
        raise ValueError("批量参数不完整或重复")
    market = qs["market"][0].strip().lower()
    venue = query_venue(qs)
    product = qs["product_type"][0].strip().lower()
    symbols = [s.strip().upper() for s in qs["symbols"][0].split(",")]
    if (not venue or product not in {"crypto": {"spot", "perpetual"}, "tradfi": {"equity"}}.get(market, set())
            or not 1 <= len(symbols) <= 40 or len(symbols) != len(set(symbols))
            or not all(re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]{0,23}", s) for s in symbols)):
        raise ValueError("批量行情需要明确的渠道、产品和一至四十个不同标的")
    quotes = {}
    if market == "crypto" and all(supported(market, venue, product, s) for s in symbols):
        try:
            quotes = PublicCryptoFeed(get, venue, product).tickers(symbols)
        except Exception:
            pass
    return {
        "ok": bool(quotes), "market": market, "venue": venue, "product_type": product,
        "feed_source": f"{venue}_{product}_ticker_24h" if quotes else "unavailable", "quotes": quotes,
    }
