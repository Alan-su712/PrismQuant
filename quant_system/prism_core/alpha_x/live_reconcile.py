"""Alpha-X 实盘周期对账接线（只读比对，绝不下单）。

把本地执行状态机（``ConvexityExecutionFSM``）的持仓与交易所 ``account_summary``
返回的真实持仓做周期性比对；漂移只记录/告警，严重漂移可按配置触发 KILL_SWITCH
熔断（Fail-Closed），不会反向开仓或自动平仓。

该模块刻意保持纯函数式、无网络副作用：交易所查询由调用方传入，便于单测。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Mapping

from quant_system.prism_core.realtime.binance_user_stream import BinanceUserDataStream
from quant_system.prism_core.realtime.reconciler import ExchangePositionReconciler

# 每个交易所最近一次对账时间（进程内节流；进程重启后立即重新对账一次）。
_LAST_RUN: dict[str, float] = {}

# 实盘私有 User-Data 流缓存（默认不创建；仅在显式启用 private_ws 时懒加载）。
_PRIVATE_STREAMS: dict[str, BinanceUserDataStream] = {}
_PRIVATE_LOCK = threading.Lock()


def reset_reconcile_throttle() -> None:
    """清空节流状态（仅供测试/手工重置）。"""
    _LAST_RUN.clear()


def reset_private_streams() -> None:
    """停止并清空私有 User-Data 流缓存（仅供测试/手工重置）。"""
    with _PRIVATE_LOCK:
        streams = list(_PRIVATE_STREAMS.values())
        _PRIVATE_STREAMS.clear()
    for stream in streams:
        try:
            stream.stop(timeout=2.0)
        except Exception:  # noqa: BLE001 - 清理失败不影响主流程
            pass


def _get_private_stream(
    venue_key: str, api_key: str, api_secret: str
) -> BinanceUserDataStream | None:
    """按交易所懒加载并复用私有 User-Data 流；任何失败都降级为 None。"""
    if venue_key != "BINANCE" or not str(api_key or "").strip():
        return None
    with _PRIVATE_LOCK:
        existing = _PRIVATE_STREAMS.get(venue_key)
    if existing is not None:
        return existing
    try:
        stream = BinanceUserDataStream(api_key=api_key, api_secret=api_secret)
        stream.start()
    except Exception:  # noqa: BLE001 - 流不可用时回退 REST
        return None
    with _PRIVATE_LOCK:
        current = _PRIVATE_STREAMS.setdefault(venue_key, stream)
    if current is not stream:
        try:
            stream.stop(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
    return current


def _normalize_snapshot(snapshot: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """把私有流仓位快照规范化为 symbol -> {side, quantity}，忽略空仓。"""
    out: dict[str, dict[str, Any]] = {}
    for symbol, pos in (snapshot or {}).items():
        if not isinstance(pos, Mapping):
            continue
        sym = str(symbol or "").strip().upper()
        qty = abs(_as_float(pos.get("quantity")))
        if not sym or qty <= 1e-12:
            continue
        out[sym] = {"side": str(pos.get("side") or "").strip().upper(), "quantity": qty}
    return out


def _as_float(value: Any) -> float:
    try:
        return float(value or 0.0)
    except (TypeError, ValueError):
        return 0.0


def local_positions_map(fsm_state: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """从 FSM 状态（含 ``positions`` 键）或 positions 映射中提取本地未平仓持仓。"""
    out: dict[str, dict[str, Any]] = {}
    data = fsm_state or {}
    if not isinstance(data, Mapping):
        return out
    # 兼容两种入参：完整 FSM state（{"positions": {...}}）或直接 symbol -> pos 映射。
    if "positions" in data and isinstance(data.get("positions"), Mapping):
        data = data["positions"] or {}
    for symbol, pos in data.items():
        if not isinstance(pos, Mapping):
            continue
        sym = str(symbol or "").strip().upper()
        qty = abs(_as_float(pos.get("quantity")))
        if not sym or qty <= 1e-12:
            continue
        out[sym] = {"side": str(pos.get("side") or "").strip().upper(), "quantity": qty}
    return out


def exchange_positions_map(account_summary: Mapping[str, Any] | None) -> dict[str, dict[str, Any]]:
    """把交易所 account_summary 的 positions 列表规范化为 symbol -> {side, quantity}。"""
    out: dict[str, dict[str, Any]] = {}
    account = account_summary or {}
    rows = account.get("positions") if isinstance(account, Mapping) else None
    if not isinstance(rows, (list, tuple)):
        return out
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        sym = str(row.get("symbol") or "").strip().upper()
        raw_qty: Any = None
        for key in ("quantity", "qty", "size", "positionAmt"):
            if row.get(key) is not None:
                raw_qty = row.get(key)
                break
        qty = abs(_as_float(raw_qty))
        if not sym or qty <= 1e-12:
            continue
        side = str(row.get("side") or "").strip().upper()
        amt = row.get("positionAmt")
        if not side and amt is not None:
            side = "LONG" if _as_float(amt) > 0 else "SHORT"
        out[sym] = {"side": side, "quantity": qty}
    return out


def maybe_reconcile_live_positions(
    *,
    venue: str,
    account_summary: Mapping[str, Any] | None,
    local_positions: Mapping[str, Any] | None,
    kill_switch_path: Path | str | None = None,
    enabled: bool = False,
    interval_seconds: float = 30.0,
    kill_on_critical: bool = False,
    private_ws: bool = False,
    api_key: str = "",
    api_secret: str = "",
    private_ws_stale_seconds: float = 60.0,
    now: float | None = None,
) -> dict[str, Any] | None:
    """按配置与节流周期执行一次实盘持仓对账；不满足条件返回 None。

    返回结构：``{"in_sync", "critical_drifts", "total_drifts",
    "kill_switch_triggered", "drifts", "venue", "checked_at_utc"}``。
    """
    if not enabled:
        return None
    now_ts = float(now) if now is not None else time.time()
    venue_key = str(venue or "").strip().upper()
    last = _LAST_RUN.get(venue_key)
    interval = max(5.0, float(interval_seconds or 30.0))
    if last is not None and (now_ts - last) < interval:
        return None
    _LAST_RUN[venue_key] = now_ts

    local = local_positions_map(local_positions)
    rest_status_ok = (
        isinstance(account_summary, Mapping)
        and str(account_summary.get("status") or "ready").strip().lower() in {"ready", "ok"}
    )
    rest_positions_valid = rest_status_ok and isinstance(
        account_summary.get("positions"), (list, tuple)
    )
    exchange = exchange_positions_map(account_summary) if rest_positions_valid else {}
    exchange_source = "rest" if rest_positions_valid else "degraded"
    private_ws_fresh = False
    # 显式启用私有 WS 时：未同步基线则先用有效 REST 快照 seed_positions；
    # 即使私有 WS 新鲜，也只做按 symbol 的增量合并，绝不整表覆盖成空 {}。
    if private_ws and _as_float(private_ws_stale_seconds) > 0:
        stream = _get_private_stream(venue_key, api_key, api_secret)
        if stream is not None:
            synced_attr = getattr(stream, "positions_synced", None)
            if synced_attr is False and rest_positions_valid and callable(getattr(stream, "seed_positions", None)):
                try:
                    stream.seed_positions(exchange)
                    synced_attr = getattr(stream, "positions_synced", True)
                except Exception:  # noqa: BLE001
                    synced_attr = False
            synced_ok = True if synced_attr is None else bool(synced_attr)
            if synced_ok:
                try:
                    private_ws_fresh = bool(stream.is_fresh(float(private_ws_stale_seconds)))
                except Exception:  # noqa: BLE001 - 快照不可读时回退 REST
                    private_ws_fresh = False
            if private_ws_fresh:
                try:
                    ws_positions = _normalize_snapshot(stream.positions_snapshot())
                    dirty_fn = getattr(stream, "updated_position_symbols", None)
                    if callable(dirty_fn):
                        dirty_syms = {str(s).strip().upper() for s in (dirty_fn() or set()) if str(s).strip()}
                        if rest_positions_valid:
                            for sym in dirty_syms:
                                if sym in ws_positions:
                                    exchange[sym] = ws_positions[sym]
                                else:
                                    exchange.pop(sym, None)
                        else:
                            exchange = dict(ws_positions)
                        if dirty_syms or not rest_positions_valid:
                            exchange_source = "private_ws"
                    else:
                        # 兼容仅实现 is_fresh / positions_snapshot 的测试桩：按 symbol 增量合并，不整表清空 REST
                        if ws_positions:
                            for sym, pos in ws_positions.items():
                                exchange[sym] = pos
                            exchange_source = "private_ws"
                        elif not rest_positions_valid:
                            exchange = {}
                            exchange_source = "private_ws"
                        elif not exchange:
                            exchange_source = "private_ws"
                except Exception:  # noqa: BLE001
                    private_ws_fresh = False

    # REST account_summary 异常降级（非 ready/ok 状态或缺失 "positions" 键）且无有效私有 WS 基线时，
    # 显式返回降级跳过结果，绝不误判空仓触发 KILL_SWITCH。
    if not rest_positions_valid and not private_ws_fresh:
        skip_reason = (
            "rest_account_summary_unhealthy_status"
            if (isinstance(account_summary, Mapping) and not rest_status_ok)
            else "rest_account_summary_missing_positions"
        )
        return {
            "in_sync": True,
            "critical_drifts": 0,
            "total_drifts": 0,
            "kill_switch_triggered": False,
            "drifts": [],
            "venue": venue_key,
            "checked_at_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts)),
            "exchange_source": "degraded",
            "private_ws_fresh": False,
            "degraded": True,
            "skipped": True,
            "skip_reason": skip_reason,
        }

    # 只有调用方显式给出 KILL_SWITCH 路径时才允许落盘熔断，避免单元测试/误用污染
    # 仓库级 .runtime 状态（生产链路 crypto_runner 总是传入显式路径）。
    reconciler = ExchangePositionReconciler(
        engage_kill_on_critical=bool(kill_on_critical) and kill_switch_path is not None,
        kill_switch_path=Path(kill_switch_path) if kill_switch_path else None,
    )
    report = reconciler.reconcile(local, exchange)
    report["venue"] = venue_key
    report["checked_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
    report["exchange_source"] = exchange_source
    report["private_ws_fresh"] = private_ws_fresh
    return report


__all__ = [
    "exchange_positions_map",
    "local_positions_map",
    "maybe_reconcile_live_positions",
    "reset_private_streams",
    "reset_reconcile_throttle",
]
