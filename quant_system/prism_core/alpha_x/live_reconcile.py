"""Alpha-X 实盘周期对账接线（只读比对，绝不下单）。

把本地执行状态机（``ConvexityExecutionFSM``）的持仓与交易所 ``account_summary``
返回的真实持仓做周期性比对；漂移只记录/告警，严重漂移可按配置触发 KILL_SWITCH
熔断（Fail-Closed），不会反向开仓或自动平仓。

该模块刻意保持纯函数式、无网络副作用：交易所查询由调用方传入，便于单测。
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Mapping

from quant_system.prism_core.realtime.reconciler import ExchangePositionReconciler

# 每个交易所最近一次对账时间（进程内节流；进程重启后立即重新对账一次）。
_LAST_RUN: dict[str, float] = {}


def reset_reconcile_throttle() -> None:
    """清空节流状态（仅供测试/手工重置）。"""
    _LAST_RUN.clear()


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
        qty = abs(
            _as_float(
                row.get("quantity")
                if row.get("quantity") is not None
                else row.get("size")
                if row.get("size") is not None
                else row.get("positionAmt")
            )
        )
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
    exchange = exchange_positions_map(account_summary)
    # 只有调用方显式给出 KILL_SWITCH 路径时才允许落盘熔断，避免单元测试/误用污染
    # 仓库级 .runtime 状态（生产链路 crypto_runner 总是传入显式路径）。
    reconciler = ExchangePositionReconciler(
        engage_kill_on_critical=bool(kill_on_critical) and kill_switch_path is not None,
        kill_switch_path=Path(kill_switch_path) if kill_switch_path else None,
    )
    report = reconciler.reconcile(local, exchange)
    report["venue"] = venue_key
    report["checked_at_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
    return report


__all__ = [
    "exchange_positions_map",
    "local_positions_map",
    "maybe_reconcile_live_positions",
    "reset_reconcile_throttle",
]
