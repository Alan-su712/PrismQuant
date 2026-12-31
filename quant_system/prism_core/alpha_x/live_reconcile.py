"""Alpha-X 实盘周期对账接线（只读比对，绝不下单）。

把本地执行状态机（``ConvexityExecutionFSM``）的持仓与交易所 ``account_summary``
返回的真实持仓做周期性比对；漂移只记录/告警，严重漂移可按配置触发 KILL_SWITCH
熔断（Fail-Closed），不会反向开仓或自动平仓。

该模块刻意保持纯函数式、无网络副作用：交易所查询由调用方传入，便于单测。
"""

from __future__ import annotations

import hashlib
import math
import threading
import time
from pathlib import Path
from typing import Any, Mapping

from quant_system.prism_core.realtime.binance_user_stream import BinanceUserDataStream
from quant_system.prism_core.realtime.reconciler import ExchangePositionReconciler

# 每个交易所最近一次对账时间（进程内节流；进程重启后立即重新对账一次）。
_LAST_RUN: dict[str, tuple[bytes, float]] = {}

# 实盘私有 User-Data 流缓存（默认不创建；仅在显式启用 private_ws 时懒加载）。
_PRIVATE_STREAMS: dict[tuple[str, bytes], BinanceUserDataStream] = {}
_PRIVATE_LOCK = threading.Lock()


def _stream_scope(api_key: str, api_secret: str) -> bytes:
    """仅进程内区分连接，节流表不保存原凭据。"""
    return hashlib.sha256(f"{api_key}\0{api_secret}".encode()).digest()


def reset_reconcile_throttle() -> None:
    """清空节流状态（仅供测试/手工重置）。"""
    with _PRIVATE_LOCK:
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
    scope = (venue_key, _stream_scope(api_key, api_secret))
    with _PRIVATE_LOCK:
        if scope in _PRIVATE_STREAMS:
            return _PRIVATE_STREAMS[scope]
        previous = list(_PRIVATE_STREAMS.values())
        _PRIVATE_STREAMS.clear()
        try:
            stream = BinanceUserDataStream(api_key=api_key, api_secret=api_secret)
            stream.start()
            _PRIVATE_STREAMS[scope] = stream
        except Exception:  # noqa: BLE001 - 流不可用时回退查询快照
            stream = None
    for old in previous:
        try:
            old.stop(timeout=2.0)
        except Exception:  # noqa: BLE001
            pass
    return stream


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
    return _normalize_snapshot(_checked_positions(account_summary))


def _checked_positions(
    account_summary: Mapping[str, Any] | None, as_of_ms: int | None = None,
) -> dict[str, dict[str, Any]] | None:
    """不完整的单向持仓表不能当作已确认空仓。"""
    out: dict[str, dict[str, Any]] = {}
    account = account_summary or {}
    rows = account.get("positions") if isinstance(account, Mapping) else None
    if not isinstance(rows, (list, tuple)):
        return None
    for row in rows:
        if not isinstance(row, Mapping):
            return None
        sym = str(row.get("symbol") or "").strip().upper()
        raw_qty = next((row[k] for k in ("quantity", "qty", "size", "positionAmt") if row.get(k) is not None), None)
        stamp = row.get("updateTime", 0)
        if isinstance(stamp, str) and stamp.isdecimal() and len(stamp) <= 16:
            stamp = int(stamp)
        if type(stamp) is not int or stamp < 0 or (as_of_ms is not None and stamp > as_of_ms):
            return None
        side = str(row.get("side") or "").strip().upper()
        try:
            qty = abs(float(raw_qty))
            for key in ("positionAmt", "signed_qty"):
                if key not in row:
                    continue
                signed = float(row[key])
                if isinstance(row[key], bool) or abs(signed) != qty:
                    return None
                if qty:
                    implied = "LONG" if signed > 0 else "SHORT"
                    if side and side != implied:
                        return None
                    side = implied
        except (TypeError, ValueError, OverflowError):
            return None
        if not sym or isinstance(raw_qty, bool) or not math.isfinite(qty):
            return None
        if qty == 0:
            continue
        leg = str(row.get("position_side", row.get("positionSide", "BOTH"))).strip().upper()
        if side not in {"LONG", "SHORT"} or leg not in {"BOTH", side} or sym in out:
            return None
        out[sym] = {"side": side, "quantity": qty, "position_side": leg, "updateTime": stamp}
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
    scope = _stream_scope(api_key, api_secret)
    interval = max(5.0, float(interval_seconds or 30.0))
    with _PRIVATE_LOCK:
        last = _LAST_RUN.get(venue_key)
        if last is not None and last[0] == scope and 0 <= now_ts - last[1] < interval:
            return None
        _LAST_RUN[venue_key] = (scope, now_ts)

    local = local_positions_map(local_positions)
    rest_status_ok = (
        isinstance(account_summary, Mapping)
        and str(account_summary.get("status", "ready")).strip().lower() in {"ready", "ok"}
    )
    now_ms = int(now_ts * 1000)
    checked = _checked_positions(account_summary, now_ms) if rest_status_ok else None
    rest_positions_valid = checked is not None
    exchange = checked or {}
    exchange_source = "rest" if rest_positions_valid else "degraded"
    private_ws_fresh = False
    # 显式启用私有 WS 时：未同步基线则先用有效 REST 快照 seed_positions；
    # 即使私有 WS 新鲜，也只做按 symbol 的增量合并，绝不整表覆盖成空 {}。
    if private_ws and _as_float(private_ws_stale_seconds) > 0:
        stream = _get_private_stream(venue_key, api_key, api_secret)
        if stream is not None:
            try:
                max_age = float(private_ws_stale_seconds)
                snapshot = None
                if callable(getattr(stream, "positions_as_of", None)):
                    snapshot = stream.positions_as_of(now_ms, max_age, baseline=checked)
                elif rest_positions_valid and stream.is_fresh(max_age):
                    # 旧接口无法证明仓位完整性，只允许补充有效查询中的已知增量。
                    legacy = stream.positions_snapshot()
                    snapshot = legacy, set(legacy)
                if snapshot is not None:
                    positions, dirty = snapshot
                    ws_positions = _normalize_snapshot(positions)
                    if not rest_positions_valid:
                        exchange = ws_positions
                    else:
                        for sym in dirty:
                            if sym in ws_positions:
                                exchange[sym] = ws_positions[sym]
                            else:
                                exchange.pop(sym, None)
                    private_ws_fresh = True
                    if dirty or not rest_positions_valid:
                        exchange_source = "private_ws"
            except Exception:  # noqa: BLE001 - 快照不可读时保留原始查询结果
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
            "in_sync": False,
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
