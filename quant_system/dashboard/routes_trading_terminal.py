"""独立下单系统（Trading Terminal）HTTP 路由处理器。"""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qsl, urlsplit

from quant_system.dashboard.auth import extract_session_cookie
from quant_system.engine.journal import sanitize_text
from quant_system.trading_terminal.market_sources import batch_quotes, read_source, request_parameters
from quant_system.trading_terminal.service import TradingTerminalService

_SERVICE_CACHE_LOCK = threading.Lock()

TRADING_TERMINAL_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/terminal/manual-live",
        "/api/terminal/order",
        "/api/terminal/order-preview",
        "/api/terminal/cancel",
        "/api/terminal/flatten",
        "/api/terminal/reset-paper",
    }
)


def _session_key(handler: Any) -> bytes:
    token = extract_session_cookie(getattr(handler, "headers", {}).get("Cookie"))
    return hashlib.sha256(token.encode()).digest() if token else b""


def _service_for(srv: Any) -> TradingTerminalService:
    cached = getattr(srv, "_trading_terminal_service", None)
    if cached is not None:
        return cached
    with _SERVICE_CACHE_LOCK:
        cached = getattr(srv, "_trading_terminal_service", None)
        if cached is not None:
            return cached
        raw_paper = getattr(srv, "paper_ledger_path", None)
        if raw_paper is not None:
            paper_parent = Path(raw_paper).resolve().parent
            # PAPER_LEDGER_PATH 默认在 RUNTIME/paper/ledger.json，避免误落到 RUNTIME/paper/trading_terminal
            base_rt = paper_parent.parent if paper_parent.name.lower() in {"paper", "live"} else paper_parent
            rt_dir = base_rt / "trading_terminal"
        else:
            rt_dir = None
        svc = TradingTerminalService(
            runtime_dir=rt_dir,
            kill_switch_path=getattr(srv, "kill_switch_path", None),
            runtime_config_path=getattr(srv, "runtime_config_path", None),
            secrets_path=getattr(srv, "secrets_path", None),
            security_vault=getattr(srv, "security_vault", None),
        )
        srv._trading_terminal_service = svc
        return svc


def _qs_first(qs: dict[str, list[str]], key: str, default: str = "") -> str:
    vals = qs.get(key)
    if not vals:
        return default
    return str(vals[0] or default).strip()


def handle_trading_terminal_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path == "/api/terminal/quotes":
        # 不经终端账户服务，保留空参数以拒绝含糊的渠道选择。
        from quant_system.trading_terminal.service import _http_get_bytes

        try:
            payload = batch_quotes(request_parameters(handler, qs), _http_get_bytes)
        except ValueError as err:
            handler._send_json({"ok": False, "feed_source": "unavailable", "quotes": {}, "error": str(err)}, 400)
            return True
        handler._send_json(payload, 200)
        return True

    if path == "/api/terminal/search":
        try:
            svc = _service_for(srv)
            market = _qs_first(qs, "market", "tradfi")
            query = _qs_first(qs, "q", "")
            limit_raw = _qs_first(qs, "limit", "18")
            try:
                limit = max(4, min(int(limit_raw), 40))
            except ValueError:
                limit = 18
            items = svc.search_symbols(market=market, query=query, limit=limit)
            handler._send_json({"ok": True, "market": market, "query": query, "items": items}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"标的搜索失败: {err}"), "items": []}, 500)
        return True

    if path not in {"/api/terminal/klines", "/api/terminal/snapshot", "/api/terminal/book-trades"}:
        return False
    qs = request_parameters(handler, qs)
    market = _qs_first(qs, "market", "crypto")
    try:
        selection = read_source(qs, market)
        mode = _qs_first(qs, "mode").lower()
        if "mode" in qs and (len(qs["mode"]) != 1 or mode not in {"paper", "live"}):
            raise ValueError("交易模式无效或重复")
    except ValueError as err:
        handler._send_json({"ok": False, "error": str(err)}, 400)
        return True
    symbol = _qs_first(qs, "symbol", "NVDA" if market == "tradfi" else "BTCUSDT")
    if path == "/api/terminal/klines":
        try:
            svc = _service_for(srv)
            interval = _qs_first(qs, "interval", "1h")
            limit_raw = _qs_first(qs, "limit", "1000")
            force = _qs_first(qs, "force", "0").lower() in {"1", "true", "yes"}
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = 1000
            extra = {}
            if "before" in qs:
                if len(qs["before"]) != 1 or not qs["before"][0].isascii() or not qs["before"][0].isdecimal():
                    raise ValueError("历史截止时间无效")
                extra["before"] = int(qs["before"][0])
            klines_payload = svc.get_klines(
                **extra,
                market=market,
                symbol=symbol,
                interval=interval,
                limit=limit,
                force=force,
                **selection,
            )
            handler._send_json({"ok": bool(klines_payload.get("ok", True)), "klines": klines_payload,
                                "venue": klines_payload.get("venue"), "product_type": klines_payload.get("product_type"),
                                "feed_source": klines_payload.get("feed_source")}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"加载 K 线失败: {err}")}, 500)
        return True

    if path == "/api/terminal/snapshot":
        try:
            svc = _service_for(srv)
            interval = _qs_first(qs, "interval", "1m")
            limit_raw = _qs_first(qs, "limit", "800")
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = 800
            payload = svc.get_snapshot(
                market=market, symbol=symbol, interval=interval, mode=mode, limit=limit,
                quotes_only=_qs_first(qs, "quotes_only", "0") == "1", session_key=_session_key(handler), **selection,
            )
            handler._send_json(payload, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"加载交易终端快照失败: {err}")}, 500)
        return True

    if path == "/api/terminal/book-trades":
        try:
            import time as _time

            svc = _service_for(srv)
            interval = _qs_first(qs, "interval", "")
            force_raw = _qs_first(qs, "force", "0").lower()
            force = force_raw in {"1", "true", "yes"}
            quotes_only = _qs_first(qs, "quotes_only", "0") == "1"
            book = svc.get_book_and_trades(market, symbol, force=force, advance_paper=not quotes_only and mode == "paper", **selection)
            if quotes_only and "display_last_price" in book:
                book = {**book, "last_price": book["display_last_price"], "last_size": book["display_last_size"]}
                if book.get("display_trade_time_ms"):
                    book["trade_time_ms"] = book["display_trade_time_ms"]
                else:
                    book.pop("trade_time_ms", None)
            tail_candles = svc.get_tail_candles(book["market"], book["symbol"], interval, limit=4, **selection) if interval else []
            handler._send_json(
                {
                    "ok": True,
                    "book": book,
                    "venue": book.get("venue"), "product_type": book.get("product_type"),
                    "feed_source": book.get("feed_source"),
                    **({} if quotes_only else svc.account_for_book(book, mode or "paper", selected=bool(selection), session_key=_session_key(handler))),
                    "tail_candles": tail_candles,
                    "server_ts_ms": int(_time.time() * 1000),
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"刷新盘口与逐笔失败: {err}")}, 500)
        return True

    return False


def _matches_order_route(handler: Any, body: dict[str, Any]) -> bool:
    """只校验现有执行通道。读权限与行情选择不能改变委托去向。"""
    market = str(body.get("market", "crypto")).strip().lower()
    stock = market in {"tradfi", "us", "stock", "equity", "equities", "schwab"}
    if not stock and market != "crypto":
        return False
    venue, product = ("schwab", "equity") if stock else ("binance", "spot")
    query = urlsplit(getattr(handler, "path", "")).query
    for key, raw in (*body.items(), *parse_qsl(query, keep_blank_values=True)):
        name = key.lower().replace("_", "").replace("-", "")
        value = str(raw).strip().lower()
        if name in {"venue", "venueid", "broker", "brokerid", "exchange"}:
            if value != venue:
                return False
        elif name in {"product", "producttype"}:
            if value != product:
                return False
        elif name == "market" and value != market:
            return False
    return True


def handle_trading_terminal_post(
    handler: Any, srv: Any, path: str, body: dict[str, Any], *, session_check: Callable[[], bool] | None = None,
    session_current: Callable[[], bool] | None = None,
) -> bool:
    if path not in TRADING_TERMINAL_POST_PATHS:
        return False

    if not _matches_order_route(handler, body):
        handler._send_json({"ok": False, "code": "UNSUPPORTED_ORDER_ROUTE",
                            "error": "指定渠道或产品与终端交易账户不匹配，操作已阻止"}, 400)
        return True
    manual = path == "/api/terminal/manual-live"
    market = body.get("market")
    explicit_order = path == "/api/terminal/order-preview" or (
        path == "/api/terminal/order" and body.get("live_confirmed") is True)
    if (explicit_order and str(body.get("mode")).strip().lower() == "live"
            and ("size_mode" in body or market == "crypto")
            and (not isinstance(body.get("size_mode"), str) or not body["size_mode"].strip())):
        handler._send_json({"ok": False, "error": "实盘须明确委托单位"}, 400)
        return True
    if manual or (explicit_order and str(body.get("mode")).strip().lower() == "live"
                  and market not in ("tradfi", "schwab", "us", "stock", "equity", "equities")):
        if (market, body.get("venue"), body.get("product_type")) not in (
            ("crypto", "binance", "spot"), ("tradfi", "schwab", "equity"),
        ) or (not manual and (body.get("side") not in ("BUY", "SELL") or body.get("order_type") != "LIMIT"
                              or body.get("tif") != "GTC")):
            handler._send_json({"ok": False, "error": "手工实盘必须明确指定渠道、产品和委托参数"}, 400)
            return True
    svc = _service_for(srv)
    try:
        if manual:
            st, res = svc.set_manual_live(
                market=market, enabled=body.get("enabled"), session_key=_session_key(handler),
                session_check=session_check, live_confirmed=body.get("live_confirmed"), confirm_venue=body.get("confirm_venue"),
            )
            handler._send_json(res, st)
            return True
        if path == "/api/terminal/order-preview":
            st, res = svc.preview_order(
                market=str(body.get("market", "crypto")),
                symbol=str(body.get("symbol", "")),
                side=str(body.get("side", "BUY")),
                order_type=str(body.get("order_type", "LIMIT")),
                size_mode=str(body.get("size_mode", "asset" if str(body.get("mode")).strip().lower() == "live" else "usd")),
                amount=body.get("amount", 0.0),
                limit_price=body.get("limit_price"),
                stop_price=body.get("stop_price"),
                tif=str(body.get("tif", "GTC")),
                post_only=bool(body.get("post_only", False)),
                reduce_only=bool(body.get("reduce_only", False)),
                stop_loss_price=body.get("stop_loss_price"),
                take_profit_price=body.get("take_profit_price"),
                mode=str(body.get("mode", "paper")),
            )
            handler._send_json(res, st)
            return True

        if path == "/api/terminal/order":
            st, res = svc.submit_order(
                market=str(body.get("market", "crypto")),
                symbol=str(body.get("symbol", "")),
                side=str(body.get("side", "BUY")),
                order_type=str(body.get("order_type", "LIMIT")),
                size_mode=str(body.get("size_mode", "asset")),
                amount=body.get("amount", 0.0),
                limit_price=body.get("limit_price"),
                stop_price=body.get("stop_price"),
                tif=str(body.get("tif", "GTC")),
                post_only=bool(body.get("post_only", False)),
                reduce_only=bool(body.get("reduce_only", False)),
                stop_loss_price=body.get("stop_loss_price"),
                take_profit_price=body.get("take_profit_price"),
                mode=str(body.get("mode", "paper")),
                live_confirmed=body.get("live_confirmed") is True,
                session_check=session_check,
                session_current=session_current,
                session_key=_session_key(handler),
                client_intent_id=body.get("client_intent_id"),
                confirm_symbol=str(body.get("confirm_symbol", "")),
                fast_order=bool(body.get("fast_order", False)),
            )
            handler._send_json(res, st)
            return True

        if path == "/api/terminal/cancel":
            st, res = svc.cancel_order(
                market=str(body.get("market", "crypto")),
                symbol=str(body.get("symbol", "")),
                order_id=str(body.get("order_id", "")),
                mode=str(body.get("mode", "paper")),
            )
            handler._send_json(res, st)
            return True

        if path == "/api/terminal/flatten":
            st, res = svc.flatten_position(
                market=str(body.get("market", "crypto")),
                symbol=str(body.get("symbol", "")),
                mode=str(body.get("mode", "paper")),
            )
            handler._send_json(res, st)
            return True

        if path == "/api/terminal/reset-paper":
            st, res = svc.reset_paper(
                market=str(body.get("market", "crypto")),
                symbol=str(body.get("symbol", "")),
            )
            handler._send_json(res, st)
            return True
    except Exception as err:  # noqa: BLE001
        handler._send_json({"ok": False, "error": sanitize_text(f"独立下单接口异常: {err}")}, 500)
        return True

    return False
