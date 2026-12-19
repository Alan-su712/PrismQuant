"""独立下单系统（Trading Terminal）HTTP 路由处理器。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.trading_terminal.service import TradingTerminalService

_SERVICE_CACHE_LOCK = threading.Lock()

TRADING_TERMINAL_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/terminal/order",
        "/api/terminal/order-preview",
        "/api/terminal/cancel",
        "/api/terminal/flatten",
        "/api/terminal/reset-paper",
    }
)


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

    if path == "/api/terminal/klines":
        try:
            svc = _service_for(srv)
            market = _qs_first(qs, "market", "crypto")
            symbol = _qs_first(qs, "symbol", "NVDA" if market == "tradfi" else "BTCUSDT")
            interval = _qs_first(qs, "interval", "1h")
            limit_raw = _qs_first(qs, "limit", "1000")
            force = _qs_first(qs, "force", "0").lower() in {"1", "true", "yes"}
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = 1000
            klines_payload = svc.get_klines(
                market=market,
                symbol=symbol,
                interval=interval,
                limit=limit,
                force=force,
            )
            handler._send_json({"ok": bool(klines_payload.get("ok", True)), "klines": klines_payload}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"加载 K 线失败: {err}")}, 500)
        return True

    if path == "/api/terminal/snapshot":
        try:
            svc = _service_for(srv)
            market = _qs_first(qs, "market", "crypto")
            symbol = _qs_first(qs, "symbol", "NVDA" if market == "tradfi" else "BTCUSDT")
            interval = _qs_first(qs, "interval", "1m")
            mode = _qs_first(qs, "mode", "paper")
            limit_raw = _qs_first(qs, "limit", "800")
            try:
                limit = int(limit_raw)
            except ValueError:
                limit = 800
            payload = svc.get_snapshot(market=market, symbol=symbol, interval=interval, mode=mode, limit=limit)
            handler._send_json(payload, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"加载交易终端快照失败: {err}")}, 500)
        return True

    if path == "/api/terminal/book-trades":
        try:
            import time as _time

            svc = _service_for(srv)
            market = _qs_first(qs, "market", "crypto")
            symbol = _qs_first(qs, "symbol", "NVDA" if market == "tradfi" else "BTCUSDT")
            interval = _qs_first(qs, "interval", "")
            force_raw = _qs_first(qs, "force", "0").lower()
            force = force_raw in {"1", "true", "yes"}
            book = svc.get_book_and_trades(market, symbol, force=force)
            mark_px = float(book.get("mid_price", 0.0))
            acct = svc._crypto_paper.snapshot(book["symbol"], mark_px) if book["market"] == "crypto" else svc._tradfi_paper_snapshot(book["symbol"], mark_px)
            tail_candles = svc.get_tail_candles(book["market"], book["symbol"], interval, limit=4) if interval else []
            handler._send_json(
                {
                    "ok": True,
                    "book": book,
                    "account": acct,
                    "live_safety": svc.check_live_safety(market=book["market"]),
                    "tail_candles": tail_candles,
                    "server_ts_ms": int(_time.time() * 1000),
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"刷新盘口与逐笔失败: {err}")}, 500)
        return True

    return False


def handle_trading_terminal_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path not in TRADING_TERMINAL_POST_PATHS:
        return False

    svc = _service_for(srv)
    try:
        if path == "/api/terminal/order-preview":
            st, res = svc.preview_order(
                market=str(body.get("market", "crypto")),
                symbol=str(body.get("symbol", "")),
                side=str(body.get("side", "BUY")),
                order_type=str(body.get("order_type", "LIMIT")),
                size_mode=str(body.get("size_mode", "usd")),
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
                live_confirmed=bool(body.get("live_confirmed", False)),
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
