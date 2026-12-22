"""PrismCore Alpha-X 7×24 独立高频加密模拟/受控执行守护进程（彻底脱离美股日线 TradingRunner）。"""

from __future__ import annotations

import copy
import hashlib
import inspect
import json
import logging
import math
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from quant_system.crypto_derivs.futures_risk_guard import HARD_MAX_LEVERAGE, CryptoLiveGate
from quant_system.paths import (
    FUTURES_PAPER_LEDGER_PATH,
    KILL_SWITCH_PATH,
    PAPER_LOCK_PATH,
    RUNTIME,
    crypto_alpha_state_path,
    crypto_attribution_path,
)
from quant_system.prism_core.alpha_x.execution_fsm import (
    MAKER_FEE_RATE,
    TAKER_FEE_RATE,
    ConvexityExecutionFSM,
    alpha_x_state_lock,
    build_attribution_report,
)
from quant_system.prism_core.alpha_x.feature_bus import fetch_symbol_features
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal, route_regime_signal
from quant_system.venues.perps.base import (
    PERP_TERMINAL_ORDER_STATUSES,
    OmniExchangeAdapter,
    adapter_supports_live_entry_cancel,
    is_order_not_found_error,
    is_protective_order_record,
    normalize_perp_client_order_id,
)
from quant_system.venues.perps.registry import get_omni_adapter
from quant_system.prism_core.realtime.ws_stream import get_realtime_feed, is_tick_fresh
from quant_system.runtime_config import (
    DEFAULT_RUNTIME_CONFIG_PATH,
    MICRO_CHALLENGE_UNIVERSE,
    load_runtime_config,
    resolve_param_group,
)
from quant_system.secrets_store import get_secret, get_vault_for_secrets_path
from quant_system.security.api_scope_auditor import OrderVelocityBreaker
from quant_system.security.audit_chain import TamperEvidentAuditChain


@dataclass(frozen=True)
class _LocalBookSnap:
    symbol: str
    timestamp_ms: int
    bid_px: float
    bid_sz: float
    ask_px: float
    ask_sz: float
    mark_px: float = 0.0

    @property
    def spread_bps(self) -> float:
        mid = 0.5 * (self.bid_px + self.ask_px) if (self.bid_px > 0 and self.ask_px > 0) else self.mark_px
        return ((self.ask_px - self.bid_px) / mid * 10_000.0) if (mid > 0 and self.ask_px >= self.bid_px) else 0.0


@dataclass(frozen=True)
class _LocalPulseDiag:
    symbol: str
    ofi_zscore: float
    vpin_toxicity: float
    hawkes_intensity: float
    spread_bps: float
    shield_active: bool
    recommended_maker_offset_bps: float
    regime_hint: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class _LocalPulsePlan:
    symbol: str
    directional_budget_pct: float
    funding_carry_budget_pct: float
    cash_reserve_pct: float
    execution_tactic: str
    maker_offset_bps: float
    rationale: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class _LocalPulseShield:
    """轻量纯数学微结构护盾（VPIN 毒流 + Hawkes 级联 + 点差展宽保护）。"""

    vpin_bucket_notional_usd: float = 50_000.0

    def __init__(self) -> None:
        self._sym: dict[str, dict[str, Any]] = {}

    def _st(self, symbol: str) -> dict[str, Any]:
        k = str(symbol or "").strip().upper()
        if k not in self._sym:
            self._sym[k] = {
                "prev": None,
                "ofi": deque(maxlen=30),
                "ofi_z": 0.0,
                "vpin": 0.0,
                "buy_v": 0.0,
                "sell_v": 0.0,
                "hawkes": 0.25,
                "spread_bps": 0.0,
                "ts_ms": 0,
            }
        return self._sym[k]

    def _decay(self, st: dict[str, Any], ts_ms: int) -> None:
        if ts_ms > st["ts_ms"] > 0:
            dt_s = min(600.0, (ts_ms - st["ts_ms"]) / 1000.0)
            st["hawkes"] = 0.25 + (st["hawkes"] - 0.25) * math.exp(-0.35 * dt_s)
        st["ts_ms"] = max(int(st["ts_ms"]), int(ts_ms))

    def on_book_snapshot(self, snap: _LocalBookSnap) -> _LocalPulseDiag:
        st = self._st(snap.symbol)
        self._decay(st, snap.timestamp_ms)
        prev = st["prev"]
        if prev is not None:
            db = snap.bid_sz if snap.bid_px > prev.bid_px else (-prev.bid_sz if snap.bid_px < prev.bid_px else snap.bid_sz - prev.bid_sz)
            da = -prev.ask_sz if snap.ask_px > prev.ask_px else (snap.ask_sz if snap.ask_px < prev.ask_px else snap.ask_sz - prev.ask_sz)
            ofi = db - da
            st["ofi"].append(ofi)
            if len(st["ofi"]) >= 3:
                arr = list(st["ofi"])
                mu = sum(arr) / len(arr)
                var = sum((x - mu) ** 2 for x in arr) / len(arr)
                st["ofi_z"] = max(-6.0, min(6.0, (ofi - mu) / max(1e-9, math.sqrt(var))))
        prev_sp = float(st["spread_bps"])
        cur_sp = snap.spread_bps
        if cur_sp >= 15.0 and cur_sp > prev_sp * 1.25:
            st["hawkes"] += min(2.0, max(0.25, cur_sp / 15.0)) * 0.95
        st["spread_bps"] = cur_sp
        st["prev"] = snap
        return self.evaluate(snap.symbol)

    def on_trade(self, symbol: str, ts_ms: int, price: float, size: float, *, side: str | None = None) -> _LocalPulseDiag:
        st = self._st(symbol)
        self._decay(st, ts_ms)
        notional = max(0.0, float(price) * float(size))
        if notional > 0.0:
            if str(side or "").upper() == "SELL":
                st["sell_v"] += notional
            else:
                st["buy_v"] += notional
            tot = st["buy_v"] + st["sell_v"]
            if tot >= self.vpin_bucket_notional_usd * 0.5:
                st["vpin"] = max(st["vpin"] * 0.85, abs(st["buy_v"] - st["sell_v"]) / tot)
            if tot >= self.vpin_bucket_notional_usd:
                st["buy_v"] *= 0.25
                st["sell_v"] *= 0.25
            st["hawkes"] += max(0.05, min(3.0, notional / self.vpin_bucket_notional_usd)) * 0.95
        return self.evaluate(symbol)

    def on_window_flow(self, symbol: str, ts_ms: int, buy_usd: float, sell_usd: float) -> _LocalPulseDiag:
        """在同一窗口内联合注入买卖成交流，避免拆分单边导致首笔 VPIN 虚高。"""
        st = self._st(symbol)
        self._decay(st, ts_ms)
        b_u = max(0.0, float(buy_usd))
        s_u = max(0.0, float(sell_usd))
        notional = b_u + s_u
        if notional > 0.0:
            st["buy_v"] += b_u
            st["sell_v"] += s_u
            tot = st["buy_v"] + st["sell_v"]
            if tot > 0.0:
                st["vpin"] = max(st["vpin"] * 0.85, abs(st["buy_v"] - st["sell_v"]) / tot)
            if tot >= self.vpin_bucket_notional_usd:
                st["buy_v"] *= 0.25
                st["sell_v"] *= 0.25
            st["hawkes"] += max(0.05, min(3.0, notional / self.vpin_bucket_notional_usd)) * 0.95
        return self.evaluate(symbol)

    def evaluate(self, symbol: str, timestamp_ms: int | None = None) -> _LocalPulseDiag:
        sym = str(symbol or "").strip().upper()
        st = self._st(sym)
        if timestamp_ms is not None:
            self._decay(st, int(timestamp_ms))
        vpin, hawkes, sp = float(st["vpin"]), float(st["hawkes"]), float(st["spread_bps"])
        active = vpin >= 0.72 or hawkes >= 4.5 or sp >= 15.0
        off = 1.5 + min(2.0, abs(float(st["ofi_z"])) * 0.35)
        if active:
            boost = 4.0 + 10.0 * max(0.0, vpin - 0.72) / 0.28 + 6.0 * max(0.0, hawkes - 4.5) / 4.5 + 5.0 * max(0.0, sp - 15.0) / 15.0
            off = max(off, 1.5 + boost)
        hint = "TOXIC_FLOW" if (vpin >= 0.72 or hawkes >= 4.5) else ("WIDE_SPREAD" if sp >= 15.0 else "NORMAL")
        return _LocalPulseDiag(sym, round(float(st["ofi_z"]), 6), round(vpin, 6), round(hawkes, 6), round(sp, 4), active, round(min(25.0, off), 4), hint)


class _LocalPulseOrchestrator:
    def __init__(self, drawdown_throttle_pct: float = 6.0, max_drawdown_halt_pct: float = 12.0) -> None:
        self.throttle_dd = float(drawdown_throttle_pct)
        self.halt_dd = float(max_drawdown_halt_pct)
        self.default_maker_offset_bps = 1.5

    def allocate(self, diag: _LocalPulseDiag, *, ker_15m: float, annualized_funding_pct: float, current_dd_pct: float = 0.0) -> _LocalPulsePlan:
        dd = max(0.0, float(current_dd_pct))
        off = round(max(self.default_maker_offset_bps, float(diag.recommended_maker_offset_bps)), 4)
        if dd >= self.halt_dd:
            return _LocalPulsePlan(diag.symbol, 0.0, 0.0, 100.0, "WIDEN_QUOTES_SHIELD" if diag.shield_active else "DEFENSIVE_FLAT", off)
        scale = 1.0 if dd <= self.throttle_dd else max(0.25, min(1.0, 1.0 - 0.6 * (dd - self.throttle_dd) / max(1e-6, self.halt_dd - self.throttle_dd)))
        avail = 90.0 * scale
        ker = max(0.0, min(1.0, float(ker_15m)))
        f_abs = abs(float(annualized_funding_pct))
        if diag.shield_active:
            d_pct = min(10.0 * scale * (0.0 if diag.vpin_toxicity >= 0.85 else 0.5), avail * 0.25)
            c_pct = min(15.0 * scale, max(0.0, avail - d_pct))
            tactic = "WIDEN_QUOTES_SHIELD"
        elif ker < 0.24 and f_abs >= 18.0:
            d_pct, c_pct, tactic = 0.0, min(min(75.0, 60.0 + min(15.0, (f_abs - 18.0) * 0.5)) * scale, avail), "CARRY_HARVEST"
        elif ker >= 0.30 and diag.vpin_toxicity <= 0.55:
            d_pct = min(80.0 * scale, (55.0 + 25.0 * (ker - 0.30) / 0.70) * scale, avail)
            c_pct = min(10.0 * scale, max(0.0, avail - d_pct)) if f_abs >= 18.0 else 0.0
            tactic = "MAKER_POST_ONLY"
        else:
            d_pct = min(10.0 * scale if ker < 0.24 else 40.0 * scale * (0.6 if diag.vpin_toxicity > 0.55 else 1.0), avail)
            c_pct = min(25.0 * scale, max(0.0, avail - d_pct)) if f_abs >= (10.0 if ker < 0.24 else 18.0) else 0.0
            tactic = "MAKER_POST_ONLY"
        d_pct = round(max(0.0, d_pct), 4)
        c_pct = round(max(0.0, min(100.0 - d_pct, c_pct)), 4)
        return _LocalPulsePlan(diag.symbol, d_pct, c_pct, round(max(0.0, 100.0 - d_pct - c_pct), 4), tactic, off)


_PULSE_SHIELDS: dict[str, _LocalPulseShield] = {}
_PULSE_ORCHESTRATOR = _LocalPulseOrchestrator()
_ORDER_VELOCITY_BREAKER = OrderVelocityBreaker(audit_chain=TamperEvidentAuditChain())
_ORDER_VELOCITY_BREAKERS_LOCK = threading.Lock()
_ORDER_VELOCITY_BREAKERS: dict[tuple[str, str], OrderVelocityBreaker] = {}
logger = logging.getLogger(__name__)


def _get_order_velocity_breaker(venue: str, kill_switch_path: Path) -> OrderVelocityBreaker:
    """按 (venue, kill_switch_path) 缓存独立熔断器实例，消除多场馆并发原地改写共享属性的竞态。"""
    norm_venue = str(venue or "default").strip().lower() or "default"
    ks_path = Path(kill_switch_path)
    try:
        ks_key = str(ks_path.resolve())
    except OSError:
        ks_key = str(ks_path)
    cache_key = (norm_venue, ks_key)
    with _ORDER_VELOCITY_BREAKERS_LOCK:
        breaker = _ORDER_VELOCITY_BREAKERS.get(cache_key)
        if breaker is None:
            breaker = OrderVelocityBreaker(
                venue=norm_venue,
                kill_switch_path=ks_path,
                audit_chain=TamperEvidentAuditChain(ks_path.parent / "security_audit_chain.jsonl"),
            )
            _ORDER_VELOCITY_BREAKERS[cache_key] = breaker
        return breaker


def _resolve_crypto_live_gate_paper_paths(
    venue_id: str,
    *,
    runtime_config_path: Path | None = None,
    futures_paper_ledger_path: Path | None = None,
    paper_state_path: Path | None = None,
) -> tuple[Path, Path | None]:
    """解析 CryptoLiveGate 校验用的合约模拟账本与 Alpha-X 模拟状态路径（严格隔离沙盒与本机 .runtime）。"""
    if futures_paper_ledger_path is not None:
        return Path(futures_paper_ledger_path), Path(paper_state_path) if paper_state_path is not None else None
    if runtime_config_path is not None:
        try:
            rt_dir = Path(runtime_config_path).resolve().parent
            is_sandbox = True
            try:
                rt_dir.relative_to(RUNTIME.resolve())
                is_sandbox = False
            except ValueError:
                is_sandbox = True
            if is_sandbox:
                sandbox_ledger = rt_dir / "futures_paper_ledger.json"
                sandbox_state = (
                    Path(paper_state_path)
                    if paper_state_path is not None
                    else (rt_dir / f"{str(venue_id or 'binance').strip().lower()}_paper_state.json")
                )
                return sandbox_ledger, sandbox_state
        except OSError:
            pass
    eff_paper_state = Path(paper_state_path) if paper_state_path is not None else crypto_alpha_state_path(venue_id, mode="paper")
    return FUTURES_PAPER_LEDGER_PATH, eff_paper_state


def crypto_paper_lock_path(venue_id: str, *, base_lock_path: Path | None = None) -> Path:
    """统一 runner.run(paper) 与 run_crypto_paper_daemon 的加密模拟盘单实例锁路径。"""
    vid = str(venue_id or "binance").strip().lower()
    anchor = Path(base_lock_path or PAPER_LOCK_PATH)
    return anchor.parent / f"paper_{vid}.lock"


_STOP_SYNC_MANAGERS: dict[str, Any] = {}


def sync_live_fsm_events(
    ex: OmniExchangeAdapter,
    step_events: Sequence[dict[str, Any]],
    *,
    live_armed: bool,
    vault: Any = None,
    live_executions: list[dict[str, Any]] | None = None,
    live_errors: list[str] | None = None,
    positions: dict[str, dict[str, Any]] | None = None,
    pre_positions: dict[str, dict[str, Any]] | None = None,
    venue_id: str | None = None,
    stop_sync_mgr: Any = None,
) -> bool:
    """将 FSM 盯市事件（平仓/分批止盈/HALF_RISK/BREAKEVEN/追踪止损更新）同步下发至实盘交易所。"""
    if not live_armed:
        return False
    exec_out = live_executions if live_executions is not None else []
    err_out = live_errors if live_errors is not None else []
    vid_key = str(venue_id or getattr(getattr(ex, "profile", None), "venue_id", "") or "binance").strip().lower()
    if stop_sync_mgr is None:
        from quant_system.prism_core.realtime.ws_private_exec import PrivateExecutionSyncManager

        mgr = _STOP_SYNC_MANAGERS.setdefault(vid_key, PrivateExecutionSyncManager(vid_key))
    else:
        mgr = stop_sync_mgr

    closed_syms: set[str] = set()
    stop_synced_syms: set[str] = set()

    def _sync_stop(sym: str, ev_tag: str, *, pos_side: str, qty: float, new_stop: float, pos_ref: dict[str, Any] | None) -> None:
        if qty <= 0.0 or new_stop <= 0.0:
            return
        if isinstance(pos_ref, dict):
            old_oid = str(pos_ref.get("stop_order_id") or "").strip()
            if old_oid and sym not in mgr.active_stop_orders:
                mgr.active_stop_orders[sym] = {"symbol": sym, "order_id": old_oid}
        res = mgr.sync_dynamic_stop_order(
            ex,
            symbol=sym,
            position_side=pos_side,
            quantity=qty,
            new_stop_price=new_stop,
        )
        stop_synced_syms.add(sym)
        if res.get("ok"):
            if isinstance(pos_ref, dict) and res.get("new_order_id"):
                pos_ref["stop_order_id"] = str(res["new_order_id"])
            exec_out.append({"action": "UPDATE_STOP_ORDER", "symbol": sym, "event": ev_tag, **res})
        elif res.get("error") == "adapter_missing_stop_order_method":
            # 场馆适配器暂未实现原生止损改单 API：留痕告警，不误回滚已成交的 PARTIAL_TP/CLOSED。
            logger.warning("stop_sync skipped on %s/%s: adapter_missing_stop_order_method", vid_key, sym)
            exec_out.append({"action": "UPDATE_STOP_SKIPPED", "symbol": sym, "event": ev_tag, "reason": "adapter_missing_stop_order_method"})
        else:
            err_msg = f"stop_sync {sym} ({ev_tag}): {res.get('error')}"
            err_out.append(err_msg)
            if isinstance(pos_ref, dict):
                pos_ref["last_stop_sync_error"] = err_msg

    for ev in step_events:
        if not isinstance(ev, dict):
            continue
        ev_type = str(ev.get("event") or "").upper()
        ev_status = str(ev.get("status") or "").upper()
        sym = str(ev.get("symbol") or "").strip().upper()
        if not sym:
            continue
        if vault is not None:
            cur_vst = vault.status()
            if cur_vst.get("enrolled") and cur_vst.get("sealed"):
                err_out.append("安全金库已封存，停止实盘平仓/减仓同步")
                return False
        pos_ref = positions.get(sym) if isinstance(positions, dict) and isinstance(positions.get(sym), dict) else None
        if ev_type == "CLOSED" or ev_status == "CLOSED":
            closed_syms.add(sym)
            try:
                flat_ack = ex.flatten_position(sym)
                exec_out.append({"action": "FLATTEN", "symbol": sym, "ack": flat_ack})
            except Exception as l_err:  # noqa: BLE001
                err_out.append(f"flatten {sym}: {type(l_err).__name__}: {l_err}")
        elif ev_type.startswith("PARTIAL_TP"):
            trim_qty = float(ev.get("closed_quantity") or ev.get("quantity") or 0.0)
            if trim_qty <= 0.0:
                continue
            pos_side = str(ev.get("side") or (pos_ref or {}).get("side") or "LONG").strip().upper()
            close_side = "SELL" if pos_side in {"LONG", "BUY"} else "BUY"
            if hasattr(ex, "reduce_position"):
                try:
                    red_ack = ex.reduce_position(sym, close_side, trim_qty)
                    exec_out.append(
                        {"action": "PARTIAL_TP", "symbol": sym, "side": close_side, "quantity": trim_qty, "ack": red_ack}
                    )
                    rem_qty = float(ev.get("remaining_quantity") or (pos_ref or {}).get("quantity") or 0.0)
                    rem_stop = float((pos_ref or {}).get("server_stop_price") or 0.0)
                    if rem_qty > 0.0 and rem_stop > 0.0:
                        _sync_stop(sym, ev_type, pos_side=pos_side, qty=rem_qty, new_stop=rem_stop, pos_ref=pos_ref)
                except Exception as r_err:  # noqa: BLE001
                    err_out.append(f"partial_tp {sym}: {type(r_err).__name__}: {r_err}")
            else:
                err_out.append(f"partial_tp {sym}: adapter missing reduce_position")
        elif ev_type in {"HALF_RISK_ARMED", "BREAKEVEN_ARMED", "TRAILING_STOP_UPDATE"}:
            if sym in closed_syms:
                continue
            pos_side = str(ev.get("side") or (pos_ref or {}).get("side") or "LONG").strip().upper()
            qty_cur = float(ev.get("quantity") or (pos_ref or {}).get("quantity") or 0.0)
            new_stop = float(ev.get("new_stop") or ev.get("stop_price") or (pos_ref or {}).get("server_stop_price") or 0.0)
            _sync_stop(sym, ev_type, pos_side=pos_side, qty=qty_cur, new_stop=new_stop, pos_ref=pos_ref)
        elif ev_type.startswith("PYRAMID_ADD"):
            err_out.append(f"pyramid_add {sym}: live pyramid execution sync unsupported")

    # 追踪止损静默推进（execution_fsm 更新 server_stop_price 但未单独 emit 事件）：比对 pre_positions 与 positions。
    if isinstance(pre_positions, dict) and isinstance(positions, dict):
        for sym, pos_ref in positions.items():
            sym_u = str(sym).strip().upper()
            if (not isinstance(pos_ref, dict)) or sym_u in closed_syms or sym_u in stop_synced_syms:
                continue
            pre_ref = pre_positions.get(sym) if sym in pre_positions else pre_positions.get(sym_u)
            if not isinstance(pre_ref, dict):
                continue
            if vault is not None:
                cur_vst = vault.status()
                if cur_vst.get("enrolled") and cur_vst.get("sealed"):
                    err_out.append("安全金库已封存，停止实盘动态止损同步")
                    return False
            old_stop = float(pre_ref.get("server_stop_price") or 0.0)
            cur_stop = float(pos_ref.get("server_stop_price") or 0.0)
            pos_side = str(pos_ref.get("side") or "LONG").strip().upper()
            qty_cur = float(pos_ref.get("quantity") or 0.0)
            improved = (
                (pos_side in {"LONG", "BUY"} and cur_stop > old_stop + 1e-9)
                or (pos_side in {"SHORT", "SELL"} and old_stop > 0.0 and 0.0 < cur_stop < old_stop - 1e-9)
            )
            if improved and qty_cur > 0.0:
                _sync_stop(sym_u, "TRAILING_STOP_PROFIT", pos_side=pos_side, qty=qty_cur, new_stop=cur_stop, pos_ref=pos_ref)
    return True


def _recover_failed_live_sync_positions(
    fsm: ConvexityExecutionFSM,
    *,
    venue_id: str,
    step_events: Sequence[dict[str, Any]],
    pre_positions_snap: dict[str, dict[str, Any]],
    pre_cooldowns_snap: dict[str, Any],
    live_executions: Sequence[dict[str, Any]],
    live_errors: Sequence[str],
    ref_ts: str,
) -> list[str]:
    """当实盘平仓/减仓/加仓同步出错时，在锁内按标的恢复原持仓快照并标 pending_reconcile=True，防止状态脱节裸奔。"""
    succeeded_flattens = {
        str(it.get("symbol") or "").strip().upper()
        for it in live_executions
        if isinstance(it, dict) and str(it.get("action") or "").upper() == "FLATTEN"
    }
    succeeded_partials = {
        str(it.get("symbol") or "").strip().upper()
        for it in live_executions
        if isinstance(it, dict) and str(it.get("action") or "").upper() == "PARTIAL_TP"
    }

    action_events_by_sym: dict[str, list[dict[str, Any]]] = {}
    failed_events_by_sym: dict[str, list[dict[str, Any]]] = {}
    for ev in step_events:
        if not isinstance(ev, dict):
            continue
        sym = str(ev.get("symbol") or "").strip().upper()
        if not sym:
            continue
        ev_type = str(ev.get("event") or "").upper()
        ev_status = str(ev.get("status") or "").upper()
        if ev_type == "CLOSED" or ev_status == "CLOSED":
            action_events_by_sym.setdefault(sym, []).append(ev)
            if sym not in succeeded_flattens:
                failed_events_by_sym.setdefault(sym, []).append(ev)
        elif ev_type.startswith("PARTIAL_TP"):
            action_events_by_sym.setdefault(sym, []).append(ev)
            if sym not in succeeded_partials:
                failed_events_by_sym.setdefault(sym, []).append(ev)
        elif ev_type.startswith("PYRAMID_ADD"):
            action_events_by_sym.setdefault(sym, []).append(ev)
            failed_events_by_sym.setdefault(sym, []).append(ev)

    non_stop_errors = [e for e in live_errors if not str(e).startswith("stop_sync ")]
    if non_stop_errors and not failed_events_by_sym:
        failed_events_by_sym = dict(action_events_by_sym)

    if not failed_events_by_sym:
        return []

    err_summary = "; ".join(str(e) for e in live_errors)[:400] or "live_sync_failed"
    positions = fsm.state.setdefault("positions", {})
    closed_trades = fsm.state.setdefault("closed_trades", [])
    pending_map = fsm.state.setdefault("pending_live_intents", {})
    cd_map = fsm.state.get("symbol_stop_cooldowns")
    recovered_syms: list[str] = []

    for sym, f_evs in failed_events_by_sym.items():
        pre_pos = pre_positions_snap.get(sym)
        if isinstance(pre_pos, dict):
            restored = copy.deepcopy(pre_pos)
            restored["pending_reconcile"] = True
            restored["unprotected_warning"] = True
            restored["last_live_sync_error"] = err_summary
            restored["live_sync_failed_utc"] = ref_ts
            positions[sym] = restored
        elif isinstance(positions.get(sym), dict):
            positions[sym]["pending_reconcile"] = True
            positions[sym]["unprotected_warning"] = True
            positions[sym]["last_live_sync_error"] = err_summary
            positions[sym]["live_sync_failed_utc"] = ref_ts

        # 精确逆转本轮失败标的在 FSM 本地提前写入的平仓/减仓/加仓账本变动
        for ev in f_evs:
            ev_type = str(ev.get("event") or "").upper()
            ev_status = str(ev.get("status") or "").upper()
            if ev_type == "CLOSED" or ev_status == "CLOSED":
                ev_ts = str(ev.get("closed_utc") or "")
                for idx in range(len(closed_trades) - 1, -1, -1):
                    rec = closed_trades[idx]
                    if (
                        isinstance(rec, dict)
                        and str(rec.get("symbol") or "").upper() == sym
                        and (not ev_ts or str(rec.get("closed_utc") or "") == ev_ts)
                    ):
                        closed_trades.pop(idx)
                        break
                final_net = float(ev.get("final_leg_pnl_usd") or 0.0)
                pre_entry_fee = float((pre_pos or {}).get("entry_fee_usd") or 0.0)
                pre_partial_fee = float((pre_pos or {}).get("partial_fees_usd") or 0.0)
                final_fee = max(0.0, float(ev.get("fee_usd") or 0.0) - pre_entry_fee - pre_partial_fee)
                fsm.state["wallet_balance_usd"] = round(
                    max(0.0, float(fsm.state.get("wallet_balance_usd") or 0.0) - final_net), 4
                )
                fsm.state["realized_pnl_usd"] = round(
                    float(fsm.state.get("realized_pnl_usd") or 0.0) - final_net, 4
                )
                fsm.state["fees_paid_usd"] = round(
                    max(0.0, float(fsm.state.get("fees_paid_usd") or 0.0) - final_fee), 4
                )
                if isinstance(cd_map, dict) and sym not in pre_cooldowns_snap:
                    cd_map.pop(sym, None)
            elif ev_type.startswith("PARTIAL_TP"):
                p_net = float(ev.get("realized_usd") or 0.0)
                p_fee = float(ev.get("fee_usd") or 0.0)
                fsm.state["wallet_balance_usd"] = round(
                    max(0.0, float(fsm.state.get("wallet_balance_usd") or 0.0) - p_net), 4
                )
                fsm.state["realized_pnl_usd"] = round(
                    float(fsm.state.get("realized_pnl_usd") or 0.0) - p_net, 4
                )
                fsm.state["fees_paid_usd"] = round(
                    max(0.0, float(fsm.state.get("fees_paid_usd") or 0.0) - p_fee), 4
                )
            elif ev_type.startswith("PYRAMID_ADD"):
                a_fee = float(ev.get("fee_usd") or 0.0)
                fsm.state["wallet_balance_usd"] = round(
                    max(0.0, float(fsm.state.get("wallet_balance_usd") or 0.0) + a_fee), 4
                )
                fsm.state["realized_pnl_usd"] = round(
                    float(fsm.state.get("realized_pnl_usd") or 0.0) + a_fee, 4
                )
                fsm.state["fees_paid_usd"] = round(
                    max(0.0, float(fsm.state.get("fees_paid_usd") or 0.0) - a_fee), 4
                )

        if sym not in pending_map:
            pending_map[sym] = {
                "intent_type": "EXIT_SYNC_FAILED",
                "venue": str(venue_id or "").strip().lower(),
                "symbol": sym,
                "side": str((pre_pos or {}).get("side") or "").upper(),
                "quantity": float((pre_pos or {}).get("quantity") or 0.0),
                "failed_events": [str(fe.get("event") or fe.get("status") or "") for fe in f_evs],
                "status": "PENDING_RECONCILE",
                "last_error": err_summary,
                "created_utc": ref_ts,
                "updated_utc": ref_ts,
            }
        recovered_syms.append(sym)

    fsm.save()
    return sorted(recovered_syms)


def step_ws_fast_positions(
    venue_id: str,
    ws_feed: Any,
    *,
    allow_live_execution: bool = False,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    kill_switch_path: Path | None = None,
    adapter: OmniExchangeAdapter | None = None,
    state_path: Path | None = None,
    attribution_path: Path | None = None,
    futures_paper_ledger_path: Path | None = None,
    min_paper_trades: int | None = None,
    max_tick_age_ms: int = 15_000,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行 1s WebSocket 快通道盯市演进，并在实盘激活态下自动同步 CLOSED 全平与 PARTIAL_TP 减仓。"""
    cur_rt = load_runtime_config(runtime_config_path)
    vid = str(venue_id or "binance").strip().lower()
    eff_kill_path = Path(kill_switch_path or KILL_SWITCH_PATH)
    kill_active = eff_kill_path.exists()
    vault = get_vault_for_secrets_path(secrets_path)
    vault_st = vault.status()
    vault_sealed = bool(vault_st.get("enrolled") and vault_st.get("sealed"))

    ex: OmniExchangeAdapter | None = adapter
    fast_live_requested = (
        bool(allow_live_execution)
        and str(cur_rt.execution_mode).lower() == "live"
        and bool(cur_rt.live_auto_trade_enabled)
        and (not bool(cur_rt.dry_run_orders))
    )
    fast_live_armed = False
    if fast_live_requested and (not kill_active) and (not vault_sealed):
        ex = ex or get_omni_adapter(vid, secrets_path=secrets_path, timeout=float(cur_rt.api_timeout_seconds))
        if ex.has_credentials():
            gate_ledger_p, gate_paper_state_p = _resolve_crypto_live_gate_paper_paths(
                vid,
                runtime_config_path=runtime_config_path,
                futures_paper_ledger_path=futures_paper_ledger_path,
            )
            gate_kwargs: dict[str, Any] = {
                "futures_paper_ledger_path": gate_ledger_p,
                "paper_state_path": gate_paper_state_p,
                "kill_switch_path": eff_kill_path,
                "requested_capital_usd": (
                    min(
                        float(capital_usd if capital_usd is not None else cur_rt.futures_live_capital_cap_usd),
                        float(cur_rt.futures_live_capital_cap_usd),
                    )
                    if float(cur_rt.futures_live_capital_cap_usd) > 0
                    else 1.0
                ),
                "live_capital_cap_usd": float(cur_rt.futures_live_capital_cap_usd),
                "requested_leverage": int(cur_rt.futures_leverage),
                "allow_high_leverage_sandbox": bool(cur_rt.futures_allow_high_leverage_sandbox),
                "margin_mode": str(getattr(cur_rt, "futures_margin_mode", "ISOLATED")),
            }
            if min_paper_trades is not None:
                gate_kwargs["min_paper_trades"] = int(min_paper_trades)
            gate = CryptoLiveGate.check(**gate_kwargs)
            fast_live_armed = bool(gate["passed"])

    eff_cap = float(
        capital_usd
        if capital_usd is not None
        else (cur_rt.futures_live_capital_cap_usd if fast_live_armed else cur_rt.crypto_paper_capital_usd)
    )
    eff_prof = str(risk_profile or cur_rt.crypto_risk_profile or "standard")
    ax_p = resolve_param_group(cur_rt, "alpha_x")
    eff_state_path = state_path or crypto_alpha_state_path(
        vid, mode="live" if (fast_live_armed or fast_live_requested) else "paper"
    )
    is_cta_mode = str(getattr(cur_rt, "crypto_strategy_mode", "") or "").strip().lower() == "pure_math_cta"

    if fast_live_requested and not fast_live_armed:
        return {"events": [], "live_executions": [], "live_errors": [], "live_armed": False}
    if ws_feed is None:
        return {"events": [], "live_executions": [], "live_errors": [], "live_armed": fast_live_armed}
    snaps = ws_feed.all_snapshots()

    def _build_fast_fsm() -> ConvexityExecutionFSM:
        if is_cta_mode:
            from quant_system.prism_core.alpha_x.pure_math_cta_crypto import resolve_cta_fsm_params

            cta_p = resolve_cta_fsm_params(cur_rt)
            return ConvexityExecutionFSM(
                vid,
                state_path=eff_state_path,
                attribution_path=attribution_path or crypto_attribution_path(vid),
                initial_capital_usd=eff_cap,
                capital_cap_usd=float(cur_rt.futures_live_capital_cap_usd) if fast_live_armed else None,
                risk_profile=eff_prof,
                breakeven_r=cta_p["breakeven_r"],
                trailing_atr_mult=cta_p["trailing_atr_mult"],
                maker_only_entry=True,
                max_dd_stop_pct=cta_p["max_dd_stop_pct"],
                half_risk_r=None,
                stale_crypto_hours=0.0,
                enable_pyramiding=(not fast_live_armed),
                pyramid_trigger_r=1.80,
                pyramid_add_ratio=0.25,
            )
        return ConvexityExecutionFSM(
            vid,
            state_path=eff_state_path,
            attribution_path=attribution_path or crypto_attribution_path(vid),
            initial_capital_usd=eff_cap,
            capital_cap_usd=float(cur_rt.futures_live_capital_cap_usd) if fast_live_armed else None,
            risk_profile=eff_prof,
            breakeven_r=float(ax_p["breakeven_r"]),
            trailing_atr_mult=float(ax_p["trailing_atr_mult"]),
            maker_only_entry=cur_rt.crypto_maker_only_entry,
            max_dd_stop_pct=cur_rt.crypto_live_max_dd_stop_pct,
            stop_cooldown_seconds=float(ax_p["stop_cooldown_seconds"]),
            half_risk_r=float(ax_p["half_risk_r"]),
            breakeven_lock_r=float(ax_p["breakeven_lock_r"]),
            partial_tp_r=float(ax_p["partial_tp_r"]),
            stale_tradfi_hours=float(ax_p["tradfi_stale_hours"]),
            stale_crypto_hours=float(ax_p["crypto_stale_hours"]),
        )

    pre_positions_snap: dict[str, dict[str, Any]] = {}
    pre_cooldowns_snap: dict[str, Any] = {}
    with alpha_x_state_lock(eff_state_path):
        fsm_fast = _build_fast_fsm()
        open_pos = fsm_fast.state.get("positions") or {}
        if not open_pos:
            return {"events": [], "live_executions": [], "live_errors": [], "live_armed": fast_live_armed}
        live_marks = {
            s: float(snaps[s]["mark_price"])
            for s in open_pos
            if s in snaps and is_tick_fresh(snaps[s], max_age_ms=max_tick_age_ms)
        }
        if not live_marks:
            return {"events": [], "live_executions": [], "live_errors": [], "live_armed": fast_live_armed}
        if fast_live_armed:
            pre_positions_snap = copy.deepcopy(open_pos)
            pre_cooldowns_snap = dict(fsm_fast.state.get("symbol_stop_cooldowns") or {})
        cached_atrs = fsm_fast.state.get("last_atr_pcts") or {}
        cta_meta = fsm_fast.state.get("cta_meta") if isinstance(fsm_fast.state.get("cta_meta"), dict) else {}
        live_funding_rates_pct = (
            cta_meta.get("live_funding_rates_pct")
            if isinstance(cta_meta.get("live_funding_rates_pct"), dict)
            else None
        )
        raw_iv_map = cta_meta.get("live_funding_intervals_sec")
        live_funding_intervals_sec: dict[str, int] = {}
        if isinstance(raw_iv_map, dict):
            for k_iv, v_iv in raw_iv_map.items():
                try:
                    iv_int = int(v_iv or 0)
                except (TypeError, ValueError):
                    continue
                if iv_int in {3600, 7200, 14400, 28800}:
                    live_funding_intervals_sec[str(k_iv).upper()] = iv_int
        evs = fsm_fast.update_positions(
            live_marks,
            cached_atrs,
            funding_rates_pct=live_funding_rates_pct or None,
            funding_intervals_sec=live_funding_intervals_sec or None,
            now=now,
        )
    live_execs: list[dict[str, Any]] = []
    live_errs: list[str] = []
    reconcile_pending_syms: list[str] = []
    if evs and fast_live_armed and ex is not None:
        sync_ok = sync_live_fsm_events(
            ex,
            evs,
            live_armed=True,
            vault=vault,
            live_executions=live_execs,
            live_errors=live_errs,
            positions=fsm_fast.state.get("positions"),
            pre_positions=pre_positions_snap,
            venue_id=vid,
        )
        if (not sync_ok) or live_errs:
            ref_ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(timespec="seconds")
            with alpha_x_state_lock(eff_state_path):
                fsm_rec = _build_fast_fsm()
                reconcile_pending_syms = _recover_failed_live_sync_positions(
                    fsm_rec,
                    venue_id=vid,
                    step_events=evs,
                    pre_positions_snap=pre_positions_snap,
                    pre_cooldowns_snap=pre_cooldowns_snap,
                    live_executions=live_execs,
                    live_errors=live_errs,
                    ref_ts=ref_ts,
                )
    return {
        "events": evs,
        "live_executions": live_execs,
        "live_errors": live_errs,
        "live_armed": fast_live_armed,
        "reconcile_pending_symbols": reconcile_pending_syms,
    }


def _rollback_opened_position(
    fsm: ConvexityExecutionFSM,
    symbol: str,
    pos: dict[str, Any],
    rt_cfg: Any,
) -> None:
    """实盘委托被风控拦截或拒单时回滚本地虚拟仓位，保持账本一致。"""
    fsm.state.get("positions", {}).pop(symbol, None)
    fee_rate_in = MAKER_FEE_RATE if rt_cfg.crypto_maker_only_entry else TAKER_FEE_RATE
    raw_fee = pos.get("entry_fee_usd")
    refund_fee = float(raw_fee) if raw_fee is not None else float(pos.get("notional_usd") or 0.0) * fee_rate_in
    fsm.state["wallet_balance_usd"] = round(float(fsm.state.get("wallet_balance_usd") or 0.0) + refund_fee, 4)
    fsm.state["realized_pnl_usd"] = round(float(fsm.state.get("realized_pnl_usd") or 0.0) + refund_fee, 4)
    fsm.state["fees_paid_usd"] = round(max(0.0, float(fsm.state.get("fees_paid_usd") or 0.0) - refund_fee), 4)
    fsm.save()


def _callable_accepts_kwarg(fn: Any, name: str) -> bool:
    try:
        sig = inspect.signature(fn)
    except (TypeError, ValueError):
        return False
    for p in sig.parameters.values():
        if p.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if p.name == name and p.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
            return True
    return False


def _deterministic_crypto_client_order_id(
    *,
    venue: str,
    symbol: str,
    side: str,
    ref_now: datetime,
    quantity: float,
    limit_price: float,
) -> str:
    """生成跨全部 7 个永续场馆均合法（纯字母数字 <=28 字符）的确定性客户端订单号。"""
    v_tag = "".join(ch for ch in str(venue or "bn").upper() if ch.isalnum())[:2] or "BN"
    raw = (
        f"{venue.lower()}|{symbol.upper()}|{side.upper()}|"
        f"{int(ref_now.timestamp())}|{round(float(quantity), 8)}|{round(float(limit_price), 8)}"
    )
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:10].upper()
    ts_part = str(int(ref_now.timestamp()))[-8:]
    return normalize_perp_client_order_id(
        f"AX{v_tag}{ts_part}{digest}",
        prefix="AX",
        max_len=28,
        alnum_only=True,
    )


def _extract_order_fields(ord_item: Any) -> dict[str, Any]:
    if isinstance(ord_item, dict):
        sym = str(ord_item.get("symbol") or ord_item.get("instId") or ord_item.get("contract") or "").strip().upper()
        oid = str(ord_item.get("order_id") or ord_item.get("orderId") or ord_item.get("ordId") or ord_item.get("id") or "").strip()
        cid = str(
            ord_item.get("client_order_id")
            or ord_item.get("clientOrderId")
            or ord_item.get("orderLinkId")
            or ord_item.get("clOrdId")
            or ord_item.get("clientOid")
            or ord_item.get("text")
            or ""
        ).strip()
        status = str(ord_item.get("status") or ord_item.get("state") or "NEW").strip().upper()
    else:
        sym = str(getattr(ord_item, "symbol", "") or "").strip().upper()
        oid = str(
            getattr(ord_item, "order_id", None)
            or getattr(ord_item, "orderId", None)
            or getattr(ord_item, "id", "")
            or ""
        ).strip()
        cid = str(
            getattr(ord_item, "client_order_id", None)
            or getattr(ord_item, "clientOrderId", None)
            or getattr(ord_item, "orderLinkId", None)
            or getattr(ord_item, "clOrdId", None)
            or getattr(ord_item, "clientOid", "")
            or ""
        ).strip()
        status = str(getattr(ord_item, "status", "NEW") or "NEW").strip().upper()
    return {
        "symbol": sym,
        "order_id": oid,
        "client_order_id": cid,
        "status": status,
        "protective": is_protective_order_record(ord_item),
        "raw": ord_item,
    }


def _norm_order_symbol(symbol: str) -> str:
    """将各永续场馆合约符号规范化为统一大写标识，用于精确等值匹配（避免 PEPEUSDT 误匹配 1000PEPEUSDT）。"""
    s = str(symbol or "").strip().upper()
    if not s:
        return ""
    for suffix in ("_UMCBL", "-SWAP", "_SWAP", "-PERP", "_PERP"):
        if s.endswith(suffix):
            s = s[: -len(suffix)]
            break
    s = s.replace("/", "").replace("-", "").replace("_", "")
    if s.endswith("USDTM"):
        s = s[:-1]
    if s.startswith("XBT") and s[3:] in {"USDT", "USD", "USDC"}:
        s = "BTC" + s[3:]
    return s


def _fetch_live_open_orders(ex: Any, symbol: str | None = None) -> tuple[bool, list[dict[str, Any]], str]:
    """实时拉取交易所当前开放挂单（绝不依赖过期缓存，不支持或异常时显式 fail-closed）。"""
    list_fn = getattr(ex, "list_open_orders", None)
    open_fn = getattr(ex, "open_orders", None)
    fn = list_fn if callable(list_fn) else (open_fn if callable(open_fn) else None)
    if fn is None:
        return False, [], "adapter_missing_list_open_orders"
    try:
        if symbol is not None and _callable_accepts_kwarg(fn, "symbol"):
            raw_list = fn(symbol=symbol)
        elif symbol is not None:
            try:
                raw_list = fn(symbol)
            except TypeError:
                raw_list = fn()
        else:
            raw_list = fn()
        if raw_list is None:
            return False, [], "open_orders_returned_none"
        items = [_extract_order_fields(x) for x in list(raw_list)]
        if symbol:
            target_norm = _norm_order_symbol(symbol)
            items = [
                x
                for x in items
                if (not x["symbol"]) or _norm_order_symbol(x["symbol"]) == target_norm
            ]
        return True, items, ""
    except Exception as err:  # noqa: BLE001
        return False, [], f"{type(err).__name__}: {err}"


def _cancel_single_crypto_entry_order(
    ex: Any,
    *,
    symbol: str,
    order_id: str | None = None,
    client_order_id: str | None = None,
) -> tuple[bool, str, dict[str, Any] | None]:
    """精确单笔撤销非保护性开仓单（绝不调用全撤接口，保护 reduceOnly 止损/止盈单）。"""
    oid = str(order_id or "").strip() or None
    cid = str(client_order_id or "").strip() or None
    if not oid and not cid:
        return False, "missing_order_id_and_client_order_id", None

    cancel_entry_fn = getattr(ex, "cancel_open_entry_order", None)
    cancel_venue_fn = getattr(ex, "cancel_order", None)
    cancel_simple_fn = getattr(ex, "cancel", None)
    try:
        if callable(cancel_entry_fn):
            res = cancel_entry_fn(symbol, order_id=oid, client_order_id=cid)
            return True, "", res if isinstance(res, dict) else {"raw": res}
        if callable(cancel_venue_fn) and symbol and oid:
            res = cancel_venue_fn(symbol, oid)
            return True, "", res if isinstance(res, dict) else {"raw": res}
        if callable(cancel_simple_fn) and oid:
            res = cancel_simple_fn(oid)
            return True, "", res if isinstance(res, dict) else {"raw": res}
        return False, "adapter_missing_cancel_open_entry_order", None
    except Exception as err:  # noqa: BLE001
        if is_order_not_found_error(err):
            return True, "", {"status": "NOT_FOUND", "already_gone": True}
        return False, f"{type(err).__name__}: {err}", None


def cancel_crypto_open_entries_on_kill(
    ex: Any,
    *,
    venue: str = "binance",
    max_verify_attempts: int = 3,
) -> dict[str, Any]:
    """KILL Switch 激活时实时查询并撤销全部未成交开仓挂单，撤后复查确认消失；严格保留 reduceOnly 保护单且绝不静默成功。"""
    supported, unsup_reason = adapter_supports_live_entry_cancel(ex)
    if not supported:
        return {
            "venue": venue,
            "ok": False,
            "completed": False,
            "unsupported": True,
            "cancelled_count": 0,
            "cancelled_orders": [],
            "preserved_reduce_only": 0,
            "remaining_entry_orders": [],
            "errors": [unsup_reason],
        }

    cancelled: list[dict[str, str]] = []
    cancelled_keys: set[tuple[str, str, str]] = set()
    errors: list[str] = []
    preserved = 0
    remaining_entries: list[dict[str, str]] = []
    completed = False
    attempts = max(1, int(max_verify_attempts))

    for _attempt in range(attempts):
        ok_list, open_items, list_err = _fetch_live_open_orders(ex)
        if not ok_list:
            errors.append(f"list_open_orders: {list_err}")
            completed = False
            continue

        preserved = 0
        entry_targets: list[dict[str, Any]] = []
        for item in open_items:
            if item["protective"]:
                preserved += 1
                continue
            if item["status"] in PERP_TERMINAL_ORDER_STATUSES:
                continue
            entry_targets.append(item)

        if not entry_targets:
            remaining_entries = []
            completed = True
            break

        attempt_had_error = False
        attempted_new_cancel = False
        for target in entry_targets:
            sym = target["symbol"]
            oid = target["order_id"]
            cid = target["client_order_id"]
            if not oid and not cid:
                attempt_had_error = True
                errors.append(f"open_entry_missing_id:{sym or 'UNKNOWN'}")
                continue
            key = (sym, oid, cid)
            if key in cancelled_keys:
                continue
            attempted_new_cancel = True
            ok_c, c_err, _c_res = _cancel_single_crypto_entry_order(
                ex,
                symbol=sym,
                order_id=oid or None,
                client_order_id=cid or None,
            )
            if ok_c:
                cancelled_keys.add(key)
                cancelled.append({"symbol": sym, "order_id": oid, "client_order_id": cid})
            else:
                attempt_had_error = True
                errors.append(f"cancel {sym}/{oid or cid}: {c_err}")

        # 撤单后必须立即重新实时查询确认开仓单已全部消失（绝不盲信单次撤单返回）
        ok_verify, verify_items, verify_err = _fetch_live_open_orders(ex)
        if not ok_verify:
            errors.append(f"verify_open_orders: {verify_err}")
            completed = False
            continue
        preserved = sum(1 for item in verify_items if item["protective"])
        remaining_entries = [
            {
                "symbol": item["symbol"],
                "order_id": item["order_id"],
                "client_order_id": item["client_order_id"],
            }
            for item in verify_items
            if (not item["protective"]) and item["status"] not in PERP_TERMINAL_ORDER_STATUSES
        ]
        if not remaining_entries and not attempt_had_error:
            completed = True
            break
        completed = False
        # 若本轮所有待撤单均已收到撤单响应但复查列表仍未立即清空（如撮合延迟），结束本次调用并标记 completed=False 由外层持续重试
        if (not attempt_had_error) and (not attempted_new_cancel or all((r["symbol"], r["order_id"], r["client_order_id"]) in cancelled_keys for r in remaining_entries)):
            break

    return {
        "venue": venue,
        "ok": bool(completed and not remaining_entries),
        "completed": bool(completed and not remaining_entries),
        "unsupported": False,
        "cancelled_count": len(cancelled),
        "cancelled_orders": cancelled,
        "preserved_reduce_only": preserved,
        "remaining_entry_orders": remaining_entries,
        "errors": errors,
    }


def _crypto_position_sides(account: dict[str, Any], symbol: str) -> dict[str, float]:
    """按方向汇总指定标的真实仓位（OKX 单位为张/合约，其余为币）。异常行必须报错而非当空仓。"""
    out: dict[str, float] = {"LONG": 0.0, "SHORT": 0.0}
    target = str(symbol or "").strip().upper()
    rows = account.get("positions")
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ValueError("account positions 不是列表")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("account positions 包含非对象记录")
        if str(row.get("symbol") or "").strip().upper() != target:
            continue
        raw_qty: Any = None
        used_signed_amt = False
        for key in ("quantity", "qty", "size", "positionAmt"):
            if row.get(key) is not None:
                raw_qty = row[key]
                used_signed_amt = key == "positionAmt"
                break
        if raw_qty is None:
            raise ValueError("同标的仓位缺 quantity/qty/size/positionAmt")
        qty = float(raw_qty)
        if not math.isfinite(qty) or ((not used_signed_amt) and qty < -1e-9):
            raise ValueError("同标的仓位数量非法")
        amt_signed = qty if used_signed_amt else None
        qty = abs(qty)
        side = str(row.get("side") or "").strip().upper()
        if side in {"LONG", "BUY"}:
            bucket = "LONG"
        elif side in {"SHORT", "SELL"}:
            bucket = "SHORT"
        else:
            signed = row.get("signed_qty") if row.get("signed_qty") is not None else amt_signed
            if signed is None:
                raise ValueError("同标的仓位缺可判定的方向")
            sv = float(signed)
            if not math.isfinite(sv):
                raise ValueError("同标的仓位 signed_qty 非法")
            if sv > 0:
                bucket = "LONG"
            elif sv < 0:
                bucket = "SHORT"
            else:
                continue
        out[bucket] += qty
    return out


def _crypto_record_filled_qty(record: Any, *, status: str = "", fallback_qty: float = 0.0) -> float:
    """提取正成交量证据；FILLED 且交易所未单列成交量时用订单数量作全成交回退。"""
    if not isinstance(record, dict):
        return 0.0
    for key in ("filled_quantity", "executed_qty", "executedQty", "executed_quantity", "cumExecQty", "accFillSz", "fill_qty", "qty_executed"):
        raw = record.get(key)
        if raw is None:
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            continue
        if math.isfinite(val) and val > 0.0:
            return val
    if str(status or "").strip().upper() == "FILLED":
        for key in ("quantity", "origQty", "qty", "size"):
            raw = record.get(key)
            try:
                val = float(raw) if raw is not None else 0.0
            except (TypeError, ValueError):
                val = 0.0
            if math.isfinite(val) and val > 0.0:
                return val
        try:
            val = float(fallback_qty or 0.0)
        except (TypeError, ValueError):
            return 0.0
        return val if math.isfinite(val) and val > 0.0 else 0.0
    return 0.0


def _reconcile_crypto_pending_intent(
    ex: Any,
    fsm: ConvexityExecutionFSM,
    symbol: str,
    intent: dict[str, Any],
    *,
    rt_cfg: Any,
    live_executions: list[dict[str, Any]],
    live_errors: list[str],
    step_events: list[dict[str, Any]],
    source_error: str = "",
) -> bool:
    """按确定性 client_order_id 严格对账未决开仓意图。

    缺失/查无此单不是终态证明；只撤本意图的挂单，绝不全局全撤或整标的清仓。
    有可归因增仓时只减本次成交量，复核仓位已回到发单前基线后才允许清理意图。
    """
    sym_check = str(symbol or intent.get("symbol") or "").strip().upper()
    cid = str(intent.get("client_order_id") or "").strip()
    pos_map = fsm.state.setdefault("positions", {})
    pending_map = fsm.state.setdefault("pending_live_intents", {})
    pos = pos_map.get(sym_check)
    tol = 1e-7

    def _keep_pending(reason_msg: str) -> bool:
        intent["status"] = "UNKNOWN"
        intent["last_reconcile_error"] = reason_msg
        intent["updated_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        pending_map[sym_check] = intent
        if isinstance(pos, dict):
            pos["unprotected_warning"] = True
            pos["pending_reconcile"] = True
        live_errors.append(f"reconcile_blocked {sym_check}: {reason_msg}")
        step_events.append({
            "event": "PENDING_ENTRY_INTENT_BLOCKED",
            "level": "WARNING",
            "symbol": sym_check,
            "client_order_id": cid,
            "reason": reason_msg,
        })
        fsm.save()
        return False

    def _clear_pending() -> bool:
        pending_map.pop(sym_check, None)
        if isinstance(pos, dict):
            _rollback_opened_position(fsm, sym_check, pos, rt_cfg)
        else:
            fsm.save()
        return True

    if str(intent.get("intent_type") or "").upper() == "EXIT_SYNC_FAILED":
        try:
            chk_acct = ex.account_summary()
            if not isinstance(chk_acct, dict):
                return _keep_pending("平仓/减仓失败待对账：account_summary 返回格式异常")
            acct_st = str(chk_acct.get("status") or "ready").lower()
            if acct_st not in {"ready", "ok"}:
                return _keep_pending(f"平仓/减仓失败待对账：account_summary 状态异常 ({acct_st})")
            cur_sides = _crypto_position_sides(chk_acct, sym_check)
        except Exception as chk_err:  # noqa: BLE001
            return _keep_pending(f"平仓/减仓失败待对账核查异常: {type(chk_err).__name__}: {chk_err}")
        if cur_sides["LONG"] <= tol and cur_sides["SHORT"] <= tol:
            pending_map.pop(sym_check, None)
            pos_map.pop(sym_check, None)
            step_events.append({
                "event": "PENDING_EXIT_RECONCILED_FLAT",
                "level": "INFO",
                "symbol": sym_check,
                "reason": "exchange_confirmed_flat",
            })
            fsm.save()
            return True
        return _keep_pending(
            f"交易所仍持有 {sym_check} 真实仓位 (LONG={cur_sides['LONG']:.6g}, SHORT={cur_sides['SHORT']:.6g})，禁止清除本地持仓"
        )

    if not cid:
        return _keep_pending("未决意图缺 client_order_id，无法证明原单终态")
    status_fn = getattr(ex, "get_entry_order_status", None)
    if not callable(status_fn):
        return _keep_pending("适配器无 get_entry_order_status，缺订单终态正证据，禁止回滚")

    # 1) 只采信 found=True 且状态为已知终态的正证据；查无此单/NOT_FOUND 必须保持未决。
    #    同时覆盖 Binance -5022 post-only 重试派生的确定性 _R1 cid。
    retry_cid = f"{cid[:33]}_R1"
    active_cid = str(intent.get("retry_client_order_id") or cid).strip() or cid
    found_order_id = str(intent.get("order_id") or "").strip()
    try:
        st_res = status_fn(sym_check, order_id=found_order_id or None, client_order_id=active_cid)
    except Exception as st_err:  # noqa: BLE001
        return _keep_pending(f"按 client_order_id={active_cid} 查单失败: {type(st_err).__name__}: {st_err}")
    if not isinstance(st_res, dict):
        return _keep_pending(f"get_entry_order_status 返回格式异常: {type(st_res).__name__}")
    if st_res.get("found") is not True and (not found_order_id) and retry_cid != active_cid:
        try:
            retry_st = status_fn(sym_check, order_id=None, client_order_id=retry_cid)
        except Exception:  # noqa: BLE001
            retry_st = None
        if isinstance(retry_st, dict) and retry_st.get("found") is True:
            st_res = retry_st
            active_cid = retry_cid
            intent["retry_client_order_id"] = retry_cid
    actual_oid = str(st_res.get("order_id") or "").strip()
    if actual_oid:
        found_order_id = actual_oid
        intent["order_id"] = found_order_id
    st_found = st_res.get("found") is True
    st_upper = str(st_res.get("status") or "UNKNOWN").strip().upper()
    st_terminal = bool(st_found and st_upper in PERP_TERMINAL_ORDER_STATUSES)
    order_found_open = bool(st_found and not st_terminal)
    try:
        filled_evidence = max(0.0, float(intent.get("confirmed_filled_qty") or 0.0))
    except (TypeError, ValueError):
        filled_evidence = 0.0
    if st_found:
        filled_evidence = max(filled_evidence, _crypto_record_filled_qty(
            st_res, status=st_upper, fallback_qty=float(intent.get("quantity") or 0.0),
        ))
    intent["confirmed_filled_qty"] = filled_evidence

    # 2) 实时开放挂单只用于定位本意图订单：确定性 cid 及其 Binance post-only 重试派生 cid。
    ok_open, open_items, open_err = _fetch_live_open_orders(ex, symbol=sym_check)
    if not ok_open:
        return _keep_pending(f"实时查询 {sym_check} 开放挂单失败: {open_err}")
    owned_cids = {cid.upper(), retry_cid.upper(), f"{cid}_R1".upper()}

    def _is_owned(item: dict[str, Any]) -> bool:
        icid = str(item.get("client_order_id") or "").strip().upper()
        if icid and icid in owned_cids:
            return True
        return bool(found_order_id and str(item.get("order_id") or "").strip() == found_order_id)

    owned_open = [
        item for item in open_items
        if _is_owned(item) and item["status"] not in PERP_TERMINAL_ORDER_STATUSES
    ]
    if any(item["protective"] for item in owned_open):
        return _keep_pending("本意图订单带 reduceOnly 保护标志，无法确认是否为开仓单，保留未决")

    # 3) 仅精确单撤本意图挂单并逐笔复核；无关手工单/其它策略单不触碰。
    targets: list[tuple[str, str]] = []
    for item in owned_open:
        oid_t = str(item.get("order_id") or "").strip()
        cid_t = str(item.get("client_order_id") or "").strip()
        if not oid_t and not cid_t:
            return _keep_pending("本意图开放挂单缺 order_id/client_order_id，无法精确撤单")
        if not any((oid_t and oid_t == a) or (cid_t and cid_t == b) for a, b in targets):
            targets.append((oid_t, cid_t))
    if order_found_open and not any(
        (found_order_id and found_order_id == a) or (active_cid and active_cid == b) for a, b in targets
    ):
        targets.append((found_order_id, active_cid))

    terminal_proven = st_terminal
    for t_oid, t_cid in targets:
        if not t_oid and not t_cid:
            return _keep_pending("待撤本意图订单缺标识")
        ok_c, c_err, c_res = _cancel_single_crypto_entry_order(
            ex, symbol=sym_check, order_id=t_oid or None, client_order_id=t_cid or None,
        )
        if not ok_c:
            return _keep_pending(f"撤销本意图挂单 {t_oid or t_cid} 失败: {c_err}")
        ack = c_res if isinstance(c_res, dict) else {}
        ack_status = str(ack.get("status") or "").strip().upper()
        ack_terminal = ack_status in PERP_TERMINAL_ORDER_STATUSES
        if ack_status:
            filled_evidence = max(filled_evidence, _crypto_record_filled_qty(
                ack, status=ack_status, fallback_qty=float(intent.get("quantity") or 0.0),
            ))
        live_executions.append({
            "action": "CANCEL_ORPHAN_ENTRY",
            "symbol": sym_check,
            "order_id": t_oid,
            "client_order_id": t_cid or cid,
            "ack": c_res,
        })
        # 撤后必须再查实际受撤订单（含 _R1 重试 cid），不以开放列表为空替代终态证明。
        try:
            v_st = status_fn(sym_check, order_id=t_oid or None, client_order_id=t_cid or None)
        except Exception as vst_err:  # noqa: BLE001
            if not ack_terminal:
                return _keep_pending(f"撤单后复核订单终态失败: {type(vst_err).__name__}: {vst_err}")
            live_errors.append(f"撤单终态回执已确认，但复查查单异常 {sym_check}/{t_oid or t_cid}: {type(vst_err).__name__}: {vst_err}")
        else:
            if not isinstance(v_st, dict):
                if not ack_terminal:
                    return _keep_pending("撤单后查单返回格式异常")
            else:
                v_found = v_st.get("found") is True
                v_upper = str(v_st.get("status") or "UNKNOWN").strip().upper()
                v_terminal = bool(v_found and v_upper in PERP_TERMINAL_ORDER_STATUSES)
                if v_found:
                    filled_evidence = max(filled_evidence, _crypto_record_filled_qty(
                        v_st, status=v_upper, fallback_qty=float(intent.get("quantity") or 0.0),
                    ))
                    if not v_terminal:
                        return _keep_pending(f"撤单后本意图订单 {t_oid or t_cid} 仍非终态 {v_upper}")
                elif not ack_terminal:
                    return _keep_pending(f"撤单回执未证明终态且复查查无此单 {t_oid or t_cid}")

    if targets:
        ok_open2, open_items2, open_err2 = _fetch_live_open_orders(ex, symbol=sym_check)
        if not ok_open2:
            return _keep_pending(f"撤单后复核开放挂单失败: {open_err2}")
        owned_lingering = [
            x for x in open_items2
            if _is_owned(x) and x["status"] not in PERP_TERMINAL_ORDER_STATUSES
        ]
        if owned_lingering:
            return _keep_pending(f"撤单后本意图仍有 {len(owned_lingering)} 笔未终态挂单")
        terminal_proven = True
    intent["confirmed_filled_qty"] = filled_evidence
    if not terminal_proven:
        return _keep_pending(f"订单 {cid} 尚无正终态证据 (found={st_found}, status={st_upper})，禁止回滚")

    # 4) 仓位按发单前基线做增量归因。绝不 flatten_position（会全撤保护单/误平无关仓位）。
    try:
        chk_acct = ex.account_summary()
        if not isinstance(chk_acct, dict):
            return _keep_pending("account_summary 返回格式异常，无法核对真实持仓")
        acct_st = str(chk_acct.get("status") or "ready").lower()
        if acct_st not in {"ready", "ok"}:
            return _keep_pending(f"account_summary 状态异常 ({acct_st})，无法确认持仓")
        cur_sides = _crypto_position_sides(chk_acct, sym_check)
    except Exception as chk_err:  # noqa: BLE001
        return _keep_pending(f"account_summary 持仓核查异常: {type(chk_err).__name__}: {chk_err}")

    baseline_known = intent.get("baseline_position_known") is True
    if not baseline_known:
        # 兼容旧意图：无法区分新增仓与原有仓，有仓即保持未决交人工；无仓且已证终态才清理。
        if cur_sides["LONG"] > tol or cur_sides["SHORT"] > tol:
            return _keep_pending("旧未决意图无发单前仓位基线，同标的已有持仓无法归因，禁止整平")
        return _clear_pending()
    try:
        base_long = float(intent.get("baseline_position_long") or 0.0)
        base_short = float(intent.get("baseline_position_short") or 0.0)
    except (TypeError, ValueError):
        return _keep_pending("未决意图的仓位基线损坏，无法归因")
    if not (math.isfinite(base_long) and math.isfinite(base_short)) or base_long < 0.0 or base_short < 0.0:
        return _keep_pending("未决意图的仓位基线非法，无法归因")

    def _same_as_baseline(sides: dict[str, float]) -> bool:
        return abs(sides["LONG"] - base_long) <= tol and abs(sides["SHORT"] - base_short) <= tol

    if _same_as_baseline(cur_sides):
        return _clear_pending()

    side_u = str(intent.get("side") or "").strip().upper()
    if side_u in {"BUY", "LONG"}:
        intent_dir, opposite_dir = "LONG", "SHORT"
    elif side_u in {"SELL", "SHORT"}:
        intent_dir, opposite_dir = "SHORT", "LONG"
    else:
        return _keep_pending(f"未决意图方向非法 ({side_u})，无法归因仓位变化")
    delta_dir = cur_sides[intent_dir] - (base_long if intent_dir == "LONG" else base_short)
    delta_opp = cur_sides[opposite_dir] - (base_short if intent_dir == "LONG" else base_long)
    if delta_opp > tol or delta_dir < -tol:
        return _keep_pending(
            f"同标的仓位相对发单前基线的变化不可归因为本意图 (dir_delta={delta_dir:.10g}, opp_delta={delta_opp:.10g})"
        )
    if delta_dir <= tol:
        return _keep_pending("同标的仓位相对基线有偏差但非本意图方向的增量，禁止清理或平仓")
    if filled_evidence <= tol:
        return _keep_pending(f"检测到疑似本意图增仓 {delta_dir:.10g} 但无成交数量正证据，保留未决")
    # 适配器出口（查单/挂单/持仓）已统一为基础币数量，此处不得再乘 ct_val 或假设张数。
    close_qty = min(delta_dir, filled_evidence)
    reduce_fn = getattr(ex, "reduce_position", None)
    if not callable(reduce_fn):
        return _keep_pending("适配器无 reduce_position，无法只减本意图归因增量，保留未决禁止整平")
    reduce_attempt = int(intent.get("reduce_attempt") or 0) + 1
    intent["reduce_attempt"] = reduce_attempt
    ts_nonce = int(time.time() * 1000) % 100_000
    close_cid = normalize_perp_client_order_id(
        f"AXR{cid[:12]}A{reduce_attempt}T{ts_nonce}",
        prefix="AXR",
        max_len=28,
        alnum_only=True,
    )
    try:
        reduce_ack = reduce_fn(sym_check, intent_dir, close_qty, client_order_id=close_cid)
    except Exception as red_err:  # noqa: BLE001
        return _keep_pending(f"归因减仓 reduce_position({close_qty}) 失败: {type(red_err).__name__}: {red_err}")
    live_executions.append({
        "action": "REDUCE_ATTRIBUTABLE_ORPHAN",
        "symbol": sym_check,
        "side": intent_dir,
        "quantity": close_qty,
        "client_order_id": close_cid,
        "source_error": source_error,
        "ack": reduce_ack,
    })
    step_events.append({
        "event": "ATTRIBUTABLE_ORPHAN_REDUCE_SUBMITTED",
        "level": "WARNING",
        "symbol": sym_check,
        "reason": source_error or "pending_intent_reconcile",
        "quantity": close_qty,
    })
    # 5) 减仓回执不是完成证明：重读真实仓位回到基线才清理意图并回滚本地虚拟仓。
    try:
        chk2 = ex.account_summary()
        if not isinstance(chk2, dict):
            return _keep_pending("归因减仓后 account_summary 返回格式异常，保留未决待复核")
        st2 = str(chk2.get("status") or "ready").lower()
        if st2 not in {"ready", "ok"}:
            return _keep_pending(f"归因减仓后 account_summary 状态异常 ({st2})，保留未决待复核")
        cur2 = _crypto_position_sides(chk2, sym_check)
    except Exception as post_err:  # noqa: BLE001
        return _keep_pending(f"归因减仓后复核仓位异常: {type(post_err).__name__}: {post_err}")
    if not _same_as_baseline(cur2):
        return _keep_pending("归因减仓已提交但重读仓位尚未回到发单前基线，保留未决直至复核")
    return _clear_pending()



def _get_pulse_shield(venue_id: str) -> _LocalPulseShield:
    """获取按交易所隔离的常驻微结构反射护盾单例。"""
    vid = str(venue_id or "binance").strip().lower()
    if vid not in _PULSE_SHIELDS:
        _PULSE_SHIELDS[vid] = _LocalPulseShield()
    return _PULSE_SHIELDS[vid]


def compute_adaptive_isolated_leverage(
    *,
    base_recommended: int,
    atr_15m_pct: float,
    conviction: float,
    risk_profile: str = "standard",
    allow_high_leverage_sandbox: bool = False,
    is_tradfi_perp: bool = False,
) -> int:
    """全自动波动率与置信度自适应逐仓杠杆引擎（自适应上限 30x · 全局硬顶 30x，并由 FSM 2.2x 强平安全垫兜底）。"""
    prof = str(risk_profile or "standard").strip().lower()
    is_agg = prof in {"micro_challenge", "aggressive"}
    cap = (30 if allow_high_leverage_sandbox else 10) if is_agg else (10 if allow_high_leverage_sandbox else 5)
    cap = min(30, max(2, cap))

    raw = float(max(1, int(base_recommended or 3)))
    atr = max(0.05, float(atr_15m_pct or 0.6))
    conv = float(conviction or 60.0)

    # 1) 实时 ATR 波动率倒数保护：高波大幅降杠杆防插针，极低波动微结构紧挤压高确信度上探 22x~30x
    if atr >= 1.8:
        vol_mult = 0.55
    elif atr >= 1.1:
        vol_mult = 0.78
    elif allow_high_leverage_sandbox and atr <= 0.35 and conv >= 84.0:
        vol_mult = 1.65
    elif atr <= 0.35 and conv >= 74.0:
        vol_mult = 1.35
    else:
        vol_mult = 1.0

    # 2) 信号确信度加权
    if allow_high_leverage_sandbox and conv >= 86.0:
        conv_mult = 1.38
    elif conv >= 82.0:
        conv_mult = 1.25
    elif conv >= 72.0:
        conv_mult = 1.05
    elif conv < 62.0:
        conv_mult = 0.75
    else:
        conv_mult = 0.92

    eff = int(round(raw * vol_mult * conv_mult))
    # 传统映射美股/ETF 严格限高，防范非美股交易时段与财报跳空缺口风险
    if is_tradfi_perp:
        cap = min(cap, 5 if atr >= 0.8 else 10)
    return max(2, min(cap, eff))


def _resolve_alpha_x_target_universe(
    rt_cfg: Any,
    *,
    prof: str,
    meta_cache: dict[str, Any],
    supports_tradfi_perps: bool,
    symbols: Sequence[str] | None = None,
    trade_scope: str | None = None,
) -> tuple[list[str], str, set[str]]:
    """按 crypto_trade_scope 明确解析 Alpha-X 执行池（仅加密主流 / 仅传统映射 / 联合多空）。"""
    tradfi_pool_cfg = [str(s).strip().upper() for s in getattr(rt_cfg, "tradfi_perp_universe", ()) if str(s).strip()]
    tradfi_set: set[str] = set(tradfi_pool_cfg)
    for sym_k, meta_v in (meta_cache or {}).items():
        if isinstance(meta_v, dict) and str(meta_v.get("underlying_type") or "").upper() in {"EQUITY", "TRADFI", "COMMODITY", "INDEX"}:
            tradfi_set.add(str(sym_k).upper())

    req_scope = str(trade_scope or getattr(rt_cfg, "crypto_trade_scope", "crypto_major") or "crypto_major").strip().lower()
    if req_scope not in {"crypto_major", "tradfi_perps", "both"}:
        req_scope = "crypto_major"
    if not supports_tradfi_perps and req_scope in {"tradfi_perps", "both"}:
        req_scope = "crypto_major"

    if symbols:
        return [str(s).upper() for s in symbols], req_scope, tradfi_set

    crypto_base = list(MICRO_CHALLENGE_UNIVERSE) if prof == "micro_challenge" else list(rt_cfg.crypto_universe)[:8]
    tradfi_base = [s for s in tradfi_pool_cfg if (not meta_cache or s in meta_cache)]
    if not tradfi_base and meta_cache:
        tradfi_base = sorted(s for s in tradfi_set if s in meta_cache)[:10]

    if req_scope == "tradfi_perps":
        chosen = tradfi_base[:10] if tradfi_base else crypto_base[:8]
    elif req_scope == "both":
        chosen = list(dict.fromkeys([*crypto_base[:6], *tradfi_base[:6]]))
    else:
        chosen = crypto_base[:8]
    return chosen, req_scope, tradfi_set


def run_alpha_x_cycle(
    *,
    venue_id: str | None = None,
    symbols: Sequence[str] | None = None,
    trade_scope: str | None = None,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    leverage_override: int | None = None,
    leverage_mode: str | None = None,
    allow_live_execution: bool = False,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    kill_switch_path: Path | None = None,
    adapter: OmniExchangeAdapter | None = None,
    state_path: Path | None = None,
    attribution_path: Path | None = None,
    futures_paper_ledger_path: Path | None = None,
    min_paper_trades: int | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一轮完整的 Alpha-X 多周期特征抓取 -> 四体制路由 -> 状态机盯市与开平仓闭环。"""
    from quant_system.runtime_config import is_crypto_venue

    rt_cfg = load_runtime_config(runtime_config_path)
    crypto_strat = str(getattr(rt_cfg, "crypto_strategy_mode", "pure_math_cta") or "pure_math_cta").strip().lower()
    explicit_cta_mode = False
    _cfg_raw_path = Path(runtime_config_path or DEFAULT_RUNTIME_CONFIG_PATH)
    if _cfg_raw_path.is_file():
        try:
            _raw_cfg = json.loads(_cfg_raw_path.read_text(encoding="utf-8"))
            if isinstance(_raw_cfg, dict) and "crypto_strategy_mode" in _raw_cfg:
                explicit_cta_mode = str(_raw_cfg.get("crypto_strategy_mode") or "").strip().lower() == "pure_math_cta"
        except Exception:  # noqa: BLE001
            explicit_cta_mode = False
    if crypto_strat == "pure_math_cta":
        if explicit_cta_mode and allow_live_execution:
            vid_blk = str(venue_id or (rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance")).strip().lower()
            if not is_crypto_venue(vid_blk):
                vid_blk = "binance"
            return {
                "ok": False,
                "venue": vid_blk,
                "strategy_mode": "pure_math_cta",
                "execution_mode": "live" if str(rt_cfg.execution_mode).lower() == "live" else "paper",
                "live_armed": False,
                "error": "pure_math_cta_live_unsupported",
                "live_executions": [],
                "live_errors": ["pure_math_cta 暂不支持实盘下单，已 Fail-Closed 拦截（严禁静默回退五体制策略）"],
                "state": {},
                "step_events": [],
                "opened": [],
            }
        if not allow_live_execution and adapter is None:
            from quant_system.prism_core.alpha_x.pure_math_cta_crypto import run_crypto_pure_math_cta_cycle

            return run_crypto_pure_math_cta_cycle(
                venue_id=venue_id,
                symbols=symbols,
                capital_usd=capital_usd,
                risk_profile=risk_profile,
                leverage_override=leverage_override,
                runtime_config_path=runtime_config_path,
                kill_switch_path=kill_switch_path,
                state_path=state_path,
                attribution_path=attribution_path,
                now=now,
            )

    vid = str(venue_id or (rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance")).strip().lower()
    if not is_crypto_venue(vid):
        vid = "binance"
    prof = str(risk_profile or rt_cfg.crypto_risk_profile or "standard").strip().lower()
    cap = float(capital_usd if capital_usd is not None else rt_cfg.crypto_paper_capital_usd)
    ex = adapter or get_omni_adapter(vid, secrets_path=secrets_path, timeout=float(rt_cfg.api_timeout_seconds))
    ref_now = now or datetime.now(timezone.utc)
    eff_kill_path = Path(kill_switch_path or KILL_SWITCH_PATH)
    kill_active = eff_kill_path.exists()
    vault = get_vault_for_secrets_path(secrets_path)
    vault_st = vault.status()
    vault_sealed_blocked = bool(vault_st.get("enrolled") and vault_st.get("sealed"))

    live_executions: list[dict[str, Any]] = []
    live_errors: list[str] = []
    kill_cancel_incomplete = False
    kill_cancel_res: dict[str, Any] | None = None
    if kill_active and allow_live_execution and ex.has_credentials():
        kill_cancel_res = cancel_crypto_open_entries_on_kill(ex, venue=vid)
        if kill_cancel_res["cancelled_count"] > 0:
            live_executions.append({"action": "KILL_CANCEL_OPEN_ENTRIES", **kill_cancel_res})
        if not kill_cancel_res.get("completed"):
            kill_cancel_incomplete = True
            err_detail = "; ".join(str(e) for e in (kill_cancel_res.get("errors") or [])) or "remaining_open_entries"
            live_errors.append(f"KILL_SWITCH 撤开仓单未确认完成 ({vid}): {err_detail}")
    if vault_sealed_blocked and str(rt_cfg.execution_mode).lower() == "live" and bool(rt_cfg.live_auto_trade_enabled):
        live_errors.append("安全金库处于加密封存态，已阻断实盘自动下单")

    live_requested = (
        bool(allow_live_execution)
        and str(rt_cfg.execution_mode).lower() == "live"
        and bool(rt_cfg.live_auto_trade_enabled)
        and (not bool(rt_cfg.dry_run_orders))
    )
    live_armed = (
        live_requested
        and (not kill_active)
        and (not vault_sealed_blocked)
        and ex.has_credentials()
    )

    effective_live_cap: float | None = None
    if live_armed:
        live_cap_limit = float(rt_cfg.futures_live_capital_cap_usd)
        req_lev_check = int(leverage_override if leverage_override is not None else rt_cfg.futures_leverage)
        req_cap_check = min(cap, live_cap_limit) if live_cap_limit > 0.0 else max(1.0, cap)
        gate_ledger_p, gate_paper_state_p = _resolve_crypto_live_gate_paper_paths(
            vid,
            runtime_config_path=runtime_config_path,
            futures_paper_ledger_path=futures_paper_ledger_path,
        )
        gate_kwargs_cycle: dict[str, Any] = {
            "futures_paper_ledger_path": gate_ledger_p,
            "paper_state_path": gate_paper_state_p,
            "kill_switch_path": eff_kill_path,
            "requested_capital_usd": req_cap_check,
            "live_capital_cap_usd": live_cap_limit,
            "requested_leverage": req_lev_check,
            "allow_high_leverage_sandbox": bool(rt_cfg.futures_allow_high_leverage_sandbox),
            "margin_mode": str(getattr(rt_cfg, "futures_margin_mode", "ISOLATED")),
        }
        if min_paper_trades is not None:
            gate_kwargs_cycle["min_paper_trades"] = int(min_paper_trades)
        gate_res = CryptoLiveGate.check(**gate_kwargs_cycle)
        if not gate_res["passed"]:
            live_armed = False
            gate_msg = f"CryptoLiveGate 拦截实盘激活: {'; '.join(gate_res['reasons'])}"
            logger.warning(gate_msg)
            live_errors.append(gate_msg)

    if live_armed:
        can_cancel_entries, cancel_unsup_reason = adapter_supports_live_entry_cancel(ex)
        if not can_cancel_entries:
            live_armed = False
            unsup_msg = f"场馆 {vid} 禁止实盘开仓（无法可靠查询/撤销普通开仓单）: {cancel_unsup_reason}"
            logger.warning(unsup_msg)
            live_errors.append(unsup_msg)

    if live_armed:
        try:
            acct = ex.account_summary()
            acct_status = str(acct.get("status") or "ready").lower() if isinstance(acct, dict) else "invalid"
            if not isinstance(acct, dict) or acct_status not in {"ready", "ok"}:
                detail = acct.get("message") if isinstance(acct, dict) else "invalid account_summary response"
                raise RuntimeError(f"status={acct_status} ({detail})")
            raw_eq = acct.get("margin_balance_usd")
            if raw_eq is None or float(raw_eq or 0.0) <= 0.0:
                raw_eq = acct.get("wallet_balance_usd", acct.get("equity_usd", 0.0))
            real_equity = max(0.0, float(raw_eq or 0.0))
            effective_live_cap = min(real_equity, float(rt_cfg.futures_live_capital_cap_usd))
            cap = min(float(capital_usd), effective_live_cap) if capital_usd is not None else effective_live_cap
        except Exception as acct_err:  # noqa: BLE001
            live_armed = False
            effective_live_cap = None
            fail_msg = f"account_summary 实盘权益核查失败，已 Fail-Closed 停止实盘发单: {type(acct_err).__name__}: {acct_err}"
            logger.warning(fail_msg)
            live_errors.append(fail_msg)

    ax_p = resolve_param_group(rt_cfg, "alpha_x")
    eff_state_path = state_path or crypto_alpha_state_path(
        vid, mode="live" if (live_armed or live_requested) else "paper"
    )
    with alpha_x_state_lock(eff_state_path):
        return _run_alpha_x_cycle_locked(
            rt_cfg=rt_cfg,
            ax_p=ax_p,
            vid=vid,
            prof=prof,
            cap=cap,
            ex=ex,
            ref_now=ref_now,
            eff_kill_path=eff_kill_path,
            kill_active=kill_active,
            vault=vault,
            live_requested=live_requested,
            live_armed=live_armed,
            effective_live_cap=effective_live_cap,
            live_executions=live_executions,
            live_errors=live_errors,
            kill_cancel_incomplete=kill_cancel_incomplete,
            kill_cancel_res=kill_cancel_res,
            eff_state_path=eff_state_path,
            attribution_path=attribution_path,
            symbols=symbols,
            trade_scope=trade_scope,
            leverage_override=leverage_override,
            leverage_mode=leverage_mode,
            adapter=adapter,
            secrets_path=secrets_path,
            explicit_cta_mode=explicit_cta_mode,
        )


def _coerce_4h_bar_dict(bar: Any) -> dict[str, Any] | None:
    """将 Bar 对象或 dict 标准化为 4h 闭盘 K 线字典（秒级时间戳，透传衍生品字段）。"""
    if isinstance(bar, dict):
        raw_t = bar.get("t", bar.get("ts", bar.get("timestamp")))
        raw_o = bar.get("o", bar.get("open"))
        raw_h = bar.get("h", bar.get("high"))
        raw_l = bar.get("l", bar.get("low"))
        raw_c = bar.get("c", bar.get("close"))
        raw_v = bar.get("v", bar.get("volume", 0.0))
        extras = {
            k: bar[k]
            for k in ("qv", "trades", "tbv", "tbqv", "oi", "oi_usd", "funding_rate", "taker_ls_ratio", "source")
            if k in bar and bar[k] is not None
        }
    else:
        raw_t = getattr(bar, "timestamp", getattr(bar, "ts", getattr(bar, "t", None)))
        raw_o = getattr(bar, "open", getattr(bar, "o", None))
        raw_h = getattr(bar, "high", getattr(bar, "h", None))
        raw_l = getattr(bar, "low", getattr(bar, "l", None))
        raw_c = getattr(bar, "close", getattr(bar, "c", None))
        raw_v = getattr(bar, "volume", getattr(bar, "v", 0.0))
        extras = {}
        for k in ("qv", "trades", "tbv", "tbqv", "oi", "oi_usd", "funding_rate", "taker_ls_ratio", "source"):
            val = getattr(bar, k, None)
            if val is not None:
                extras[k] = val

    t_sec: int | None = None
    if isinstance(raw_t, datetime):
        dt_val = raw_t if raw_t.tzinfo is not None else raw_t.replace(tzinfo=timezone.utc)
        t_sec = int(dt_val.timestamp())
    elif isinstance(raw_t, (int, float)) and math.isfinite(float(raw_t)):
        tv = float(raw_t)
        t_sec = int(tv / 1000.0) if tv > 1e11 else int(tv)
    elif isinstance(raw_t, str) and raw_t.strip():
        s_t = raw_t.strip()
        try:
            tv = float(s_t)
            if math.isfinite(tv):
                t_sec = int(tv / 1000.0) if tv > 1e11 else int(tv)
        except ValueError:
            try:
                dt_val = datetime.fromisoformat(s_t.replace("Z", "+00:00"))
                if dt_val.tzinfo is None:
                    dt_val = dt_val.replace(tzinfo=timezone.utc)
                t_sec = int(dt_val.timestamp())
            except ValueError:
                t_sec = None

    if t_sec is None or t_sec <= 0:
        return None
    try:
        c_val = float(raw_c)
        o_val = float(raw_o if raw_o is not None else c_val)
        h_val = float(raw_h if raw_h is not None else max(o_val, c_val))
        l_val = float(raw_l if raw_l is not None else min(o_val, c_val))
        v_val = max(0.0, float(raw_v if raw_v is not None else 0.0))
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(c_val) and c_val > 0.0 and math.isfinite(o_val) and math.isfinite(h_val) and math.isfinite(l_val)):
        return None

    out: dict[str, Any] = {
        "t": int(t_sec),
        "o": float(o_val),
        "h": float(max(h_val, o_val, c_val)),
        "l": float(min(l_val, o_val, c_val)),
        "c": float(c_val),
        "v": float(v_val),
    }
    for k, val in extras.items():
        if k == "source":
            out[k] = str(val)
        else:
            try:
                fv = float(val)
                if math.isfinite(fv):
                    out[k] = fv
            except (TypeError, ValueError):
                continue
    return out


def _calc_4h_atr_pct(bars: Sequence[dict[str, Any]], period: int = 14) -> float:
    """基于 4h 闭盘 K 线计算近 N 根真实波幅百分比（返回百分数，如 2.5 代表 2.5%）。"""
    if len(bars) < 3:
        return 2.0
    use = bars[-max(3, period + 1) :]
    trs: list[float] = []
    for i in range(1, len(use)):
        cur = use[i]
        pc = float(use[i - 1]["c"])
        tr = max(float(cur["h"]) - float(cur["l"]), abs(float(cur["h"]) - pc), abs(float(cur["l"]) - pc))
        if math.isfinite(tr) and tr >= 0.0:
            trs.append(tr)
    last_c = float(use[-1]["c"])
    if not trs or last_c <= 1e-12:
        return 2.0
    return round(max(0.6, min(12.0, (sum(trs) / len(trs)) / last_c * 100.0)), 4)


def _collect_meta_carry_4h_panel(
    ex: Any,
    *,
    symbols: Sequence[str],
    meta_cache: dict[str, Any],
    prem_cache: dict[str, Any],
    tik_cache: dict[str, Any],
    ws_ticks: dict[str, dict[str, Any]],
    use_warehouse_backfill: bool,
) -> tuple[
    dict[str, list[dict[str, Any]]],
    dict[str, float],
    dict[str, float],
    dict[str, float],
    dict[str, float],
]:
    """收集 4h 闭盘 K 线面板并附加实时资金费率/持仓量，支持离线 fake adapter 确定性运行。"""
    bars_map_4h: dict[str, list[dict[str, Any]]] = {}
    marks: dict[str, float] = {}
    atr_pcts: dict[str, float] = {}
    funding_rates_pct: dict[str, float] = {}
    min_notionals: dict[str, float] = {}

    accepts_closed_only = _callable_accepts_kwarg(getattr(ex, "klines", None), "closed_only")
    default_min_not = float(getattr(getattr(ex, "profile", None), "default_min_notional_usd", 5.0) or 5.0)

    wh_loader = None
    if use_warehouse_backfill:
        try:
            from quant_system.research_os.data_warehouse import load_rich_bars_from_warehouse

            wh_loader = load_rich_bars_from_warehouse
        except Exception:  # noqa: BLE001
            wh_loader = None

    for raw_sym in symbols:
        sym = str(raw_sym or "").strip().upper()
        if not sym:
            continue
        if meta_cache and sym not in meta_cache:
            continue

        raw_klines: Sequence[Any] = ()
        try:
            if accepts_closed_only:
                raw_klines = ex.klines(sym, interval="4h", limit=180, closed_only=True) or ()
            else:
                raw_klines = ex.klines(sym, interval="4h", limit=180) or ()
        except Exception:  # noqa: BLE001
            raw_klines = ()

        ex_bars_by_ts: dict[int, dict[str, Any]] = {}
        for item in raw_klines:
            norm = _coerce_4h_bar_dict(item)
            if norm is not None:
                ex_bars_by_ts[int(norm["t"])] = norm

        merged_by_ts: dict[int, dict[str, Any]] = {}
        if wh_loader is not None:
            try:
                wh_rows = wh_loader("crypto", sym, interval="4h", limit=360) or []
            except Exception:  # noqa: BLE001
                wh_rows = []
            max_ex_ts = max(ex_bars_by_ts.keys()) if ex_bars_by_ts else None
            for wbar in wh_rows:
                norm_w = _coerce_4h_bar_dict(wbar)
                if norm_w is None:
                    continue
                if max_ex_ts is not None and int(norm_w["t"]) > max_ex_ts:
                    continue
                merged_by_ts[int(norm_w["t"])] = norm_w

        for ts_k, ex_b in ex_bars_by_ts.items():
            prev_w = merged_by_ts.get(ts_k)
            if prev_w is not None:
                combined = dict(prev_w)
                combined.update(ex_b)
                merged_by_ts[ts_k] = combined
            else:
                merged_by_ts[ts_k] = dict(ex_b)

        ordered_bars = [merged_by_ts[t_k] for t_k in sorted(merged_by_ts.keys())][-360:]
        if not ordered_bars:
            continue

        prem = (prem_cache or {}).get(sym) if isinstance(prem_cache, dict) else None
        prem = prem if isinstance(prem, dict) else {}
        tik = (tik_cache or {}).get(sym) if isinstance(tik_cache, dict) else None
        tik = tik if isinstance(tik, dict) else {}
        meta = (meta_cache or {}).get(sym) if isinstance(meta_cache, dict) else None
        meta = meta if isinstance(meta, dict) else {}

        wt = ws_ticks.get(sym)
        fresh_wt = wt if (isinstance(wt, dict) and is_tick_fresh(wt, max_age_ms=15_000)) else None

        mark_px = 0.0
        for cand_px in (
            fresh_wt.get("mark_price") if fresh_wt else None,
            prem.get("mark_price"),
            tik.get("last_price"),
            ordered_bars[-1]["c"],
        ):
            try:
                fv = float(cand_px or 0.0)
                if math.isfinite(fv) and fv > 0.0:
                    mark_px = fv
                    break
            except (TypeError, ValueError):
                continue
        if mark_px <= 0.0:
            continue

        fr_pct = 0.0
        has_prem_fr = False
        if prem.get("last_funding_pct") is not None:
            try:
                fv = float(prem["last_funding_pct"])
                if math.isfinite(fv):
                    fr_pct = fv
                    has_prem_fr = True
            except (TypeError, ValueError):
                pass
        elif prem.get("funding_rate") is not None:
            try:
                fv = float(prem["funding_rate"])
                if math.isfinite(fv):
                    fr_pct = fv * 100.0
                    has_prem_fr = True
            except (TypeError, ValueError):
                pass
        elif ordered_bars[-1].get("funding_rate") is not None:
            try:
                fv = float(ordered_bars[-1]["funding_rate"])
                if math.isfinite(fv):
                    fr_pct = fv * 100.0
            except (TypeError, ValueError):
                pass

        # 将实时资金费率与持仓量信息因果附加到末根闭盘 bar（不伪造缺失 OI）
        last_bar = dict(ordered_bars[-1])
        if has_prem_fr or "funding_rate" not in last_bar:
            last_bar["funding_rate"] = float(fr_pct) / 100.0

        oi_usd_val: float | None = None
        oi_val: float | None = None
        for k_oi_usd in ("oi_usd", "open_interest_usd"):
            if prem.get(k_oi_usd) is not None:
                try:
                    fv = float(prem[k_oi_usd])
                    if math.isfinite(fv) and fv > 0.0:
                        oi_usd_val = fv
                        break
                except (TypeError, ValueError):
                    pass
        for k_oi in ("oi", "open_interest"):
            if prem.get(k_oi) is not None:
                try:
                    fv = float(prem[k_oi])
                    if math.isfinite(fv) and fv > 0.0:
                        oi_val = fv
                        break
                except (TypeError, ValueError):
                    pass

        if oi_val is None and oi_usd_val is None and "oi" not in last_bar and "oi_usd" not in last_bar:
            if hasattr(ex, "open_interest_change"):
                try:
                    oi_snap = ex.open_interest_change(sym, period="4h", limit=4) or {}
                    if isinstance(oi_snap, dict):
                        for k_oi_usd in ("oi_usd", "open_interest_usd"):
                            if oi_snap.get(k_oi_usd) is not None:
                                fv = float(oi_snap[k_oi_usd])
                                if math.isfinite(fv) and fv > 0.0:
                                    oi_usd_val = fv
                                    break
                        for k_oi in ("oi", "open_interest"):
                            if oi_snap.get(k_oi) is not None:
                                fv = float(oi_snap[k_oi])
                                if math.isfinite(fv) and fv > 0.0:
                                    oi_val = fv
                                    break
                except Exception:  # noqa: BLE001
                    pass

        if oi_val is not None:
            last_bar["oi"] = oi_val
        if oi_usd_val is not None:
            last_bar["oi_usd"] = oi_usd_val
        elif oi_val is not None and mark_px > 0.0 and "oi_usd" not in last_bar:
            last_bar["oi_usd"] = round(oi_val * mark_px, 2)

        ordered_bars[-1] = last_bar
        bars_map_4h[sym] = ordered_bars
        marks[sym] = mark_px
        atr_pcts[sym] = _calc_4h_atr_pct(ordered_bars, period=14)
        funding_rates_pct[sym] = round(fr_pct, 5)
        try:
            mn = float(meta.get("min_notional") or default_min_not)
            min_notionals[sym] = max(5.0, mn) if math.isfinite(mn) else max(5.0, default_min_not)
        except (TypeError, ValueError):
            min_notionals[sym] = max(5.0, default_min_not)

    return bars_map_4h, marks, atr_pcts, funding_rates_pct, min_notionals


def _run_meta_carry_4h_cycle_locked(
    *,
    fsm: ConvexityExecutionFSM,
    rt_cfg: Any,
    vid: str,
    prof: str,
    cap: float,
    ex: Any,
    ref_now: datetime,
    eff_kill_path: Path,
    kill_active: bool,
    vault: Any,
    live_requested: bool,
    live_armed: bool,
    effective_live_cap: float | None,
    live_executions: list[dict[str, Any]],
    live_errors: list[str],
    kill_cancel_incomplete: bool,
    kill_cancel_res: dict[str, Any] | None,
    symbols: Sequence[str] | None,
    target_syms: list[str],
    eff_scope: str,
    tradfi_set: set[str],
    meta_cache: dict[str, Any],
    prem_cache: dict[str, Any],
    tik_cache: dict[str, Any],
    ws_ticks: dict[str, dict[str, Any]],
    eff_lev_mode: str,
    leverage_override: int | None,
    adapter: OmniExchangeAdapter | None,
    secrets_path: Path | None,
    ax_p: dict[str, Any],
) -> dict[str, Any]:
    """执行 crypto_strategy_mode='meta_carry_4h' 的 4h 同源多空 Carry+Trend 纸面/受控周期。"""
    # 跨市场正交池隔离：未显式传 symbols 时严格排除美股永续（tradfi_set），仅使用纯加密永续宽池，
    # 防止加密右侧买入 SPY/QQQ/NVDA 等美股永续破坏与美股左侧模拟盘的零相关性（rho ~ 0.01）。
    tradfi_upper = {str(s).strip().upper() for s in (tradfi_set or set()) if str(s).strip()}
    try:
        from quant_system.research_os.data_warehouse import CRYPTO_BROAD_UNIVERSE as _CRYPTO_BROAD
    except Exception:  # noqa: BLE001
        _CRYPTO_BROAD = ()

    signal_syms: list[str] = []
    if symbols:
        for s_raw in target_syms:
            s_up = str(s_raw).strip().upper()
            if s_up and s_up not in signal_syms:
                signal_syms.append(s_up)
    else:
        for s_raw in target_syms:
            s_up = str(s_raw).strip().upper()
            if s_up and s_up not in tradfi_upper and s_up not in signal_syms:
                signal_syms.append(s_up)
        for u_sym in list(getattr(rt_cfg, "crypto_universe", ()) or ()) + list(_CRYPTO_BROAD):
            u_up = str(u_sym).strip().upper()
            if (
                u_up
                and u_up not in tradfi_upper
                and u_up not in signal_syms
                and (not meta_cache or u_up in meta_cache)
            ):
                signal_syms.append(u_up)
            if len(signal_syms) >= 36:
                break

    panel_syms: list[str] = list(signal_syms)
    for held_s in list((fsm.state.get("positions") or {}).keys()):
        h_up = str(held_s).strip().upper()
        if h_up and h_up not in panel_syms:
            panel_syms.append(h_up)

    bars_map_4h, marks, atr_pcts, funding_rates_pct, min_notionals = _collect_meta_carry_4h_panel(
        ex,
        symbols=panel_syms,
        meta_cache=meta_cache,
        prem_cache=prem_cache,
        tik_cache=tik_cache,
        ws_ticks=ws_ticks,
        use_warehouse_backfill=(adapter is None),
    )
    signal_sym_set = set(signal_syms)
    signal_bars_map_4h = {k: v for k, v in bars_map_4h.items() if k in signal_sym_set}

    step_events: list[dict[str, Any]] = []
    pending_at_start = fsm.state.setdefault("pending_live_intents", {})
    if live_armed:
        for p_sym in list(pending_at_start.keys()):
            p_intent = pending_at_start.get(p_sym)
            if isinstance(p_intent, dict):
                _reconcile_crypto_pending_intent(
                    ex,
                    fsm,
                    p_sym,
                    p_intent,
                    rt_cfg=rt_cfg,
                    live_executions=live_executions,
                    live_errors=live_errors,
                    step_events=step_events,
                    source_error="cycle_start_pending_reconcile",
                )
    else:
        pos_map_start = fsm.state.get("positions") or {}
        for p_sym in pending_at_start.keys():
            p_pos = pos_map_start.get(p_sym)
            if isinstance(p_pos, dict):
                p_pos["pending_reconcile"] = True

    pre_positions_snap: dict[str, dict[str, Any]] = {}
    pre_cooldowns_snap: dict[str, Any] = {}
    if live_armed:
        pre_positions_snap = copy.deepcopy(fsm.state.get("positions") or {})
        pre_cooldowns_snap = dict(fsm.state.get("symbol_stop_cooldowns") or {})

    update_events = fsm.update_positions(marks, atr_pcts, funding_rates_pct=funding_rates_pct, now=ref_now)
    step_events.extend(update_events)
    if kill_cancel_incomplete and isinstance(kill_cancel_res, dict):
        step_events.append({
            "event": "KILL_CANCEL_INCOMPLETE",
            "level": "WARNING",
            "venue": vid,
            "errors": kill_cancel_res.get("errors") or [],
            "remaining_entry_orders": kill_cancel_res.get("remaining_entry_orders") or [],
        })
    fsm.state["last_atr_pcts"] = {k: round(v, 4) for k, v in atr_pcts.items()}

    recovered_sync_failed_syms: set[str] = set()
    if live_armed and update_events:
        errs_before = len(live_errors)
        execs_before = len(live_executions)
        sync_ok = sync_live_fsm_events(
            ex,
            update_events,
            live_armed=live_armed,
            vault=vault,
            live_executions=live_executions,
            live_errors=live_errors,
            positions=fsm.state.get("positions"),
            pre_positions=pre_positions_snap,
            venue_id=vid,
        )
        if (not sync_ok) or (len(live_errors) > errs_before):
            rec_syms = _recover_failed_live_sync_positions(
                fsm,
                venue_id=vid,
                step_events=update_events,
                pre_positions_snap=pre_positions_snap,
                pre_cooldowns_snap=pre_cooldowns_snap,
                live_executions=live_executions[execs_before:],
                live_errors=live_errors[errs_before:],
                ref_ts=ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            )
            recovered_sync_failed_syms.update(s.upper() for s in rec_syms)
        live_armed = sync_ok

    # 函数内 lazy import 同源 4h Meta-Carry 权重求解器（严格 0 架构倒流）
    mc_res: dict[str, Any]
    try:
        from quant_system.research_os.institutional_portfolio_engine import (
            compute_live_crypto_meta_carry_weights,
        )

        raw_mc = compute_live_crypto_meta_carry_weights(
            signal_bars_map_4h,
            interval="4h",
            rebalance_bars=4,
            vol_target_ann=0.15,
            max_gross=1.0,
            gp_alpha=0.35,
            use_meta_sizer=True,
        )
        mc_res = dict(raw_mc) if isinstance(raw_mc, dict) else {"ok": False, "error": "invalid_weights_response"}
    except Exception as mc_err:  # noqa: BLE001
        mc_res = {"ok": False, "error": f"{type(mc_err).__name__}: {mc_err}"}

    raw_tw = mc_res.get("target_weights") if isinstance(mc_res.get("target_weights"), dict) else {}
    target_weights: dict[str, float] = {}
    for s_k, w_v in raw_tw.items():
        try:
            fw = float(w_v)
            if math.isfinite(fw):
                target_weights[str(s_k).strip().upper()] = fw
        except (TypeError, ValueError):
            continue

    weights_ok = bool(mc_res.get("ok")) and bool(target_weights)
    mc_error = str(mc_res.get("error") or "") if not weights_ok else None
    if not weights_ok and not mc_error:
        mc_error = "empty_target_weights"

    as_of_ts_raw = mc_res.get("as_of_ts")
    latest_bar_ts = 0
    if as_of_ts_raw is not None:
        try:
            latest_bar_ts = int(as_of_ts_raw)
        except (TypeError, ValueError):
            latest_bar_ts = 0
    if latest_bar_ts <= 0:
        latest_bar_ts = max((int(b[-1]["t"]) for b in bars_map_4h.values() if b), default=0)

    prev_mc_meta = fsm.state.get("meta_carry_meta") if isinstance(fsm.state.get("meta_carry_meta"), dict) else {}
    last_rebal_bar_ts = int(prev_mc_meta.get("last_rebalance_bar_ts") or 0)

    has_direction_flip = False
    if weights_ok:
        for held_sym, held_pos in (fsm.state.get("positions") or {}).items():
            if not isinstance(held_pos, dict) or held_pos.get("pending_reconcile"):
                continue
            cur_side = str(held_pos.get("side") or "").upper()
            tw_h = float(target_weights.get(str(held_sym).upper(), 0.0) or 0.0)
            if (cur_side == "LONG" and tw_h <= -0.02) or (cur_side == "SHORT" and tw_h >= 0.02):
                has_direction_flip = True
                break

    same_bar_window = bool(last_rebal_bar_ts > 0 and latest_bar_ts > 0 and latest_bar_ts <= last_rebal_bar_ts)
    should_rebalance = bool(weights_ok and ((not same_bar_window) or has_direction_flip))
    rebalance_skipped_same_bar = bool(weights_ok and same_bar_window and not has_direction_flip)

    signals_out: list[dict[str, Any]] = []
    rebalance_actions: list[dict[str, Any]] = []
    opened: list[dict[str, Any]] = []
    guard_rejects: list[str] = []
    guard_checks_count = 0
    guard_approved_count = 0
    guard_rejected_count = 0

    allow_new_opens = (not kill_active) and ((not live_requested) or live_armed)
    cfg_max_tf_slots = int(ax_p.get("max_tradfi_slots", 1))
    eff_max_tradfi_slots: int | None = (cfg_max_tf_slots if cfg_max_tf_slots > 0 else None) if eff_scope == "both" else None

    if weights_ok:
        now_iso = ref_now.isoformat(timespec="seconds")
        # 1) 已有持仓若与目标方向相反或目标权重归零 (abs(w) < 0.015)，在允许调仓时安全平仓（不破坏保护单安全规则）
        if should_rebalance and allow_new_opens:
            for sym_held, pos_held in list((fsm.state.get("positions") or {}).items()):
                if not isinstance(pos_held, dict) or pos_held.get("pending_reconcile"):
                    continue
                sym_up = str(sym_held).strip().upper()
                cur_side = str(pos_held.get("side") or "").upper()
                tw = float(target_weights.get(sym_up, 0.0) or 0.0)
                is_opposite = (cur_side == "LONG" and tw < 0.0) or (cur_side == "SHORT" and tw > 0.0)
                is_zeroed = abs(tw) < 0.015
                if not (is_opposite or is_zeroed):
                    continue
                mark_px = float(marks.get(sym_up) or pos_held.get("mark_price") or 0.0)
                if mark_px <= 0.0:
                    continue
                close_reason = "META_CARRY_DIRECTION_FLIP" if is_opposite else "META_CARRY_ZERO_TARGET"
                if live_armed:
                    try:
                        flat_ack = ex.flatten_position(sym_up)
                        live_executions.append(
                            {"action": "META_CARRY_FLATTEN", "symbol": sym_up, "reason": close_reason, "ack": flat_ack}
                        )
                    except Exception as fl_err:  # noqa: BLE001
                        live_errors.append(f"meta_carry flatten {sym_up}: {type(fl_err).__name__}: {fl_err}")
                        continue
                closed_ev = fsm._close_full(
                    sym_up,
                    exit_price=mark_px,
                    reason=close_reason,
                    liquidated=False,
                    ts=now_iso,
                )
                act_rec = {
                    "event": "META_CARRY_REBALANCE_CLOSE",
                    "action": "CLOSE",
                    "symbol": sym_up,
                    "side": cur_side,
                    "target_weight": round(tw, 6),
                    "price": round(mark_px, 6),
                    "reason": close_reason,
                    "pnl_usd": closed_ev.get("pnl_usd", 0.0) if isinstance(closed_ev, dict) else 0.0,
                }
                step_events.append(act_rec)
                rebalance_actions.append(act_rec)

        # 2) 对 abs(w) >= 0.02 的多空目标标的构造标准 AlphaXSignal
        ranked_targets = sorted(
            ((s, w) for s, w in target_weights.items() if abs(w) >= 0.02 and float(marks.get(s) or 0.0) > 0.0),
            key=lambda kv: (-abs(kv[1]), kv[0]),
        )
        mc_candidates: list[tuple[AlphaXSignal, float, float]] = []
        for sym_t, w_t in ranked_targets:
            mark_px = float(marks[sym_t])
            side_t = "LONG" if w_t > 0.0 else "SHORT"
            conviction = round(min(92.0, max(60.0, 60.0 + min(abs(w_t), 0.40) / 0.40 * 32.0)), 1)
            rec_lev = 3 if abs(w_t) >= 0.20 else 2
            atr_frac = max(0.012, min(0.045, float(atr_pcts.get(sym_t, 2.0)) / 100.0))
            stop_dist = max(0.015, min(0.050, atr_frac * 2.0))
            expected_rr = 2.5
            maker_off = 0.0002
            if side_t == "LONG":
                maker_px = round(mark_px * (1.0 - maker_off), 6)
                stop_px = round(mark_px * (1.0 - stop_dist), 6)
                tp_px = round(mark_px * (1.0 + stop_dist * expected_rr), 6)
            else:
                maker_px = round(mark_px * (1.0 + maker_off), 6)
                stop_px = round(mark_px * (1.0 + stop_dist), 6)
                tp_px = round(mark_px * (1.0 - stop_dist * expected_rr), 6)
            sig = AlphaXSignal(
                symbol=sym_t,
                venue_id=vid,
                regime="META_CARRY_4H",
                action=side_t,
                conviction=conviction,
                expected_rr=expected_rr,
                entry_price=round(mark_px, 6),
                maker_limit_price=maker_px,
                stop_price=stop_px,
                take_profit_price=tp_px,
                stop_dist_pct=round(stop_dist * 100.0, 3),
                recommended_leverage=rec_lev,
                rationale=(
                    f"Meta-Carry 4h 同源目标权重 {w_t * 100.0:+.2f}% "
                    f"(eff_n={float(mc_res.get('effective_n') or 0.0):.2f}, "
                    f"gross={float(mc_res.get('gross_exposure') or 0.0):.2f}, "
                    f"oi_cov={float(mc_res.get('oi_coverage_pct') or 0.0):.1f}%)"
                ),
            )
            signals_out.append({
                **sig.to_dict(),
                "signal": side_t,
                "target_weight": round(float(w_t), 6),
                "min_notional_usd": float(min_notionals.get(sym_t, 5.0)),
            })
            mc_candidates.append((sig, float(w_t), float(min_notionals.get(sym_t, 5.0))))

        # 3) 100% 经过 FuturesRiskGuard.evaluate_entry + ConvexityExecutionFSM + STOP_MARKET + KILL_SWITCH 执行开仓
        if should_rebalance and allow_new_opens:
            raw_eq_risk = fsm.state.get("equity_usd")
            cur_eq_for_risk = max(0.0, float(raw_eq_risk)) if raw_eq_risk is not None else float(cap or 10_000.0)
            if effective_live_cap is not None:
                cur_eq_for_risk = min(cur_eq_for_risk, float(effective_live_cap))
            if prof == "micro_challenge":
                max_risk = 4.5 if cur_eq_for_risk < 500.0 else (3.0 if cur_eq_for_risk < 1000.0 else 2.2)
            else:
                max_risk = min(2.5, max(0.5, float(rt_cfg.futures_max_risk_per_trade_pct or 1.5)))

            for sig, w_t, min_not in mc_candidates:
                if kill_active or eff_kill_path.exists() or (live_requested and not live_armed):
                    if eff_kill_path.exists():
                        kill_active = True
                    break
                if str(sig.symbol).upper() in recovered_sync_failed_syms:
                    continue
                if sig.symbol in (fsm.state.get("positions") or {}):
                    continue

                is_tf_sym = str(sig.symbol).upper() in tradfi_set
                asset_cls = "TRADFI_PERP" if is_tf_sym else "CRYPTO_PERP"
                if leverage_override is not None:
                    eff_req_lev = int(leverage_override)
                else:
                    eff_req_lev = min(3, max(1, int(sig.recommended_leverage)))

                pending_intents = fsm.state.setdefault("pending_live_intents", {})
                if live_armed and sig.symbol in pending_intents:
                    resolved_prev = _reconcile_crypto_pending_intent(
                        ex,
                        fsm,
                        sig.symbol,
                        pending_intents[sig.symbol],
                        rt_cfg=rt_cfg,
                        live_executions=live_executions,
                        live_errors=live_errors,
                        step_events=step_events,
                        source_error="pre_open_reconcile",
                    )
                    if not resolved_prev:
                        continue

                # 无论纸面或实盘，100% 先过 FuturesRiskGuard.evaluate_entry 闸门（唯一最终风控权威）
                fsm._recompute()
                raw_eq_val = fsm.state.get("equity_usd")
                raw_cur_eq = max(0.0, float(raw_eq_val)) if raw_eq_val is not None else max(0.0, float(cap))
                raw_init_val = fsm.state.get("initial_capital_usd")
                raw_peak_val = fsm.state.get("peak_equity_usd")
                peak_candidates = [raw_cur_eq]
                if raw_init_val is not None and float(raw_init_val) > 0.0:
                    peak_candidates.append(float(raw_init_val))
                if raw_peak_val is not None and float(raw_peak_val) > 0.0:
                    peak_candidates.append(float(raw_peak_val))
                raw_peak_eq = max(peak_candidates)
                raw_dd_frac = max(0.0, (raw_peak_eq - raw_cur_eq) / raw_peak_eq) if raw_peak_eq > 1e-9 else 0.0

                cur_eq = raw_cur_eq
                cur_avail = max(0.0, float(fsm.state.get("available_balance_usd") or 0.0))
                if effective_live_cap is not None:
                    other_used = sum(
                        float(p.get("isolated_margin_usd") or 0.0)
                        for p in (fsm.state.get("positions") or {}).values()
                        if isinstance(p, dict)
                    )
                    cur_eq = min(cur_eq, float(effective_live_cap))
                    cur_avail = min(cur_avail, max(0.0, float(effective_live_cap) - other_used))
                guard_daily_pnl_usd = -cur_eq * raw_dd_frac
                guard_entry_px = float(sig.maker_limit_price if fsm.maker_only_entry else sig.entry_price)

                guard_checks_count += 1
                guard_chk = fsm.guard.evaluate_entry(
                    symbol=str(sig.symbol),
                    side=str(sig.action),
                    entry_price=guard_entry_px,
                    stop_price=float(sig.stop_price),
                    requested_leverage=int(eff_req_lev),
                    margin_mode="ISOLATED",
                    equity_usd=cur_eq,
                    available_balance_usd=cur_avail,
                    daily_pnl_usd=guard_daily_pnl_usd,
                    funding_rate_pct=float(funding_rates_pct.get(str(sig.symbol), 0.0)),
                    max_risk_per_trade_pct=max_risk,
                    allow_high_leverage_sandbox=bool(rt_cfg.futures_allow_high_leverage_sandbox),
                    is_tradfi_perp=is_tf_sym,
                    conviction=float(sig.conviction),
                    kill_switch_path=eff_kill_path,
                    now=ref_now,
                )
                if (
                    not guard_chk.approved
                    or int(guard_chk.effective_leverage) < 1
                    or int(guard_chk.effective_leverage) > HARD_MAX_LEVERAGE
                ):
                    guard_rejected_count += 1
                    rej_msg = f"risk_guard {sig.symbol}: {guard_chk.reason}"
                    guard_rejects.append(rej_msg)
                    if live_armed:
                        live_errors.append(rej_msg)
                    continue
                guard_approved_count += 1

                capped_lev = min(int(eff_req_lev), int(guard_chk.effective_leverage), HARD_MAX_LEVERAGE)
                desired_notional = cur_eq * abs(float(w_t))
                bounded_notional = min(desired_notional, float(guard_chk.notional_usd))
                res = fsm.try_open_from_signal(
                    sig,
                    leverage_override=capped_lev,
                    max_risk_pct=max_risk,
                    min_notional_usd=min_not,
                    target_notional_usd=bounded_notional if bounded_notional > 0.0 else None,
                    allow_high_leverage_sandbox=bool(rt_cfg.futures_allow_high_leverage_sandbox),
                    asset_class=asset_cls,
                    max_tradfi_slots=eff_max_tradfi_slots,
                    max_slots_override=6,
                    now=ref_now,
                )
                if not res.get("ok"):
                    continue
                pos = res["position"]
                if (
                    int(pos["leverage"]) > int(guard_chk.effective_leverage)
                    or float(pos["quantity"]) > float(guard_chk.quantity) + 1e-6
                ):
                    target_lev = min(int(pos["leverage"]), int(guard_chk.effective_leverage))
                    rec_guard = fsm.reconcile_position_to_guard(
                        sig.symbol,
                        effective_leverage=target_lev,
                        guard_quantity=float(guard_chk.quantity),
                        guard_liquidation_price=(
                            float(guard_chk.liquidation_price)
                            if target_lev == int(guard_chk.effective_leverage)
                            else None
                        ),
                        min_notional_usd=min_not,
                    )
                    if not rec_guard.get("ok"):
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        rej_msg = f"risk_guard_reconcile {sig.symbol}: {rec_guard.get('reason')}"
                        guard_rejects.append(rej_msg)
                        if live_armed:
                            live_errors.append(rej_msg)
                        continue
                    pos = rec_guard["position"]
                if (
                    int(pos["leverage"]) > int(guard_chk.effective_leverage)
                    or int(pos["leverage"]) > HARD_MAX_LEVERAGE
                    or float(pos["quantity"]) > float(guard_chk.quantity) + 1e-5
                ):
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    rej_msg = (
                        f"risk_guard_invariant {sig.symbol}: FSM ({pos['leverage']}x, qty={pos['quantity']}) "
                        f"超出 guard ({guard_chk.effective_leverage}x, qty={guard_chk.quantity})"
                    )
                    guard_rejects.append(rej_msg)
                    if live_armed:
                        live_errors.append(rej_msg)
                    continue

                pos["asset_class"] = asset_cls
                pos["strategy_mode"] = "meta_carry_4h"
                pos["target_weight"] = round(float(w_t), 6)
                pos["guard_effective_leverage"] = int(guard_chk.effective_leverage)
                pos["guard_approved"] = True
                pos["leverage_mode"] = "fixed" if leverage_override is not None else "meta_carry_capped"

                if live_armed:
                    if eff_kill_path.exists():
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        kill_active = True
                        live_armed = False
                        live_errors.append(f"open {sig.symbol}: 检测到 KILL_SWITCH 激活，已阻断实盘开仓")
                        continue
                    cur_vst = vault.status()
                    if cur_vst.get("enrolled") and cur_vst.get("sealed"):
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        live_errors.append(f"open {sig.symbol}: 安全金库处于加密封存态，禁止实盘下单")
                        live_armed = False
                        continue
                    vel_breaker = _get_order_velocity_breaker(vid, eff_kill_path)
                    ref_mid = float(marks.get(str(pos["symbol"])) or pos["entry_price"])
                    ok_vel, vel_reason = vel_breaker.check_and_record_order(
                        str(pos["symbol"]),
                        float(pos["entry_price"]),
                        ref_mid,
                        now=ref_now.timestamp(),
                        venue=vid,
                    )
                    if not ok_vel:
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        live_errors.append(f"breaker {sig.symbol}: {vel_reason}")
                        if vel_reason == "RUNAWAY_ORDER_LOOP" or eff_kill_path.exists():
                            if not eff_kill_path.exists():
                                eff_kill_path.parent.mkdir(parents=True, exist_ok=True)
                                eff_kill_path.write_text(f"{ref_now.isoformat()} {vel_reason}\n", encoding="utf-8")
                            vault.seal_and_zeroize(emergency=True, reason="order_velocity_breaker")
                            kill_active = True
                            live_armed = False
                        continue
                    if eff_kill_path.exists():
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        kill_active = True
                        live_armed = False
                        live_errors.append(f"open {sig.symbol}: 下单前复查 KILL_SWITCH 已激活，已阻断发单")
                        continue
                    try:
                        base_acct = ex.account_summary()
                        base_st = str(base_acct.get("status") or "ready").lower() if isinstance(base_acct, dict) else "invalid"
                        if not isinstance(base_acct, dict) or base_st not in {"ready", "ok"}:
                            raise RuntimeError(f"account_summary status={base_st}")
                        base_sides = _crypto_position_sides(base_acct, str(pos["symbol"]))
                    except Exception as base_err:  # noqa: BLE001
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        live_errors.append(
                            f"open {sig.symbol}: 发单前真实仓位基线获取失败，禁止实盘下单: {type(base_err).__name__}: {base_err}"
                        )
                        continue
                    if eff_kill_path.exists():
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        kill_active = True
                        live_armed = False
                        live_errors.append(f"open {sig.symbol}: 获取仓位基线后检测到 KILL_SWITCH 激活，已阻断发单")
                        continue
                    client_intent_id = _deterministic_crypto_client_order_id(
                        venue=vid,
                        symbol=str(pos["symbol"]),
                        side=str(pos["side"]),
                        ref_now=ref_now,
                        quantity=float(pos["quantity"]),
                        limit_price=float(pos["entry_price"]),
                    )
                    intent_rec: dict[str, Any] = {
                        "client_order_id": client_intent_id,
                        "venue": vid,
                        "symbol": str(pos["symbol"]),
                        "side": str(pos["side"]),
                        "quantity": float(pos["quantity"]),
                        "entry_price": float(pos["entry_price"]),
                        "stop_price": float(pos["initial_stop_price"]),
                        "leverage": int(pos["leverage"]),
                        "baseline_position_known": True,
                        "baseline_position_long": float(base_sides["LONG"]),
                        "baseline_position_short": float(base_sides["SHORT"]),
                        "status": "SUBMITTING",
                        "created_utc": ref_now.isoformat(timespec="seconds"),
                    }
                    pending_intents[str(pos["symbol"]).upper()] = intent_rec
                    pos["client_order_id"] = client_intent_id
                    pos["pending_reconcile"] = True
                    fsm.save()
                    try:
                        place_kwargs: dict[str, Any] = {
                            "symbol": str(pos["symbol"]),
                            "side": str(pos["side"]),
                            "quantity": float(pos["quantity"]),
                            "leverage": int(pos["leverage"]),
                            "limit_price": float(pos["entry_price"]),
                            "stop_price": float(pos["initial_stop_price"]),
                            "take_profit_price": float(pos["take_profit_price"]) if float(pos.get("take_profit_price") or 0) > 0 else None,
                        }
                        if _callable_accepts_kwarg(ex.place_maker_protected_entry, "client_order_id"):
                            place_kwargs["client_order_id"] = client_intent_id
                        ord_ack = ex.place_maker_protected_entry(**place_kwargs)
                        pending_intents.pop(str(pos["symbol"]).upper(), None)
                        pos.pop("pending_reconcile", None)
                        pos.pop("unprotected_warning", None)
                        pos["live_order_synced"] = True
                        if isinstance(ord_ack, dict) and ord_ack.get("client_order_id"):
                            pos["client_order_id"] = str(ord_ack["client_order_id"])
                        fsm.save()
                        live_executions.append({
                            "action": "OPEN_PROTECTED",
                            "client_intent_id": client_intent_id,
                            "symbol": pos["symbol"],
                            "ack": ord_ack,
                        })
                    except Exception as l_err:  # noqa: BLE001
                        sym_check = str(pos["symbol"]).strip().upper()
                        err_txt = f"{type(l_err).__name__}: {l_err}"
                        intent_rec["status"] = "UNKNOWN"
                        intent_rec["last_error"] = err_txt
                        pending_intents[sym_check] = intent_rec
                        fsm.save()
                        resolved_safe = _reconcile_crypto_pending_intent(
                            ex,
                            fsm,
                            sym_check,
                            intent_rec,
                            rt_cfg=rt_cfg,
                            live_executions=live_executions,
                            live_errors=live_errors,
                            step_events=step_events,
                            source_error=err_txt,
                        )
                        live_errors.append(f"open {sig.symbol}: {err_txt}")
                        if not resolved_safe and sym_check in (fsm.state.get("positions") or {}):
                            opened.append(fsm.state["positions"][sym_check])
                        continue

                opened.append(pos)

    if live_armed and bool(getattr(rt_cfg, "crypto_reconcile_enabled", False)):
        try:
            from quant_system.prism_core.alpha_x.live_reconcile import maybe_reconcile_live_positions

            pw_enabled = bool(getattr(rt_cfg, "crypto_private_ws_enabled", False))
            pw_key = get_secret("binance_api_key", path=secrets_path) if pw_enabled else ""
            pw_secret = get_secret("binance_api_secret", path=secrets_path) if pw_enabled else ""
            rec_report = maybe_reconcile_live_positions(
                venue=vid,
                account_summary=ex.account_summary(),
                local_positions=fsm.state.get("positions") or {},
                kill_switch_path=eff_kill_path,
                enabled=True,
                interval_seconds=float(getattr(rt_cfg, "crypto_reconcile_interval_seconds", 30.0)),
                kill_on_critical=bool(getattr(rt_cfg, "crypto_reconcile_kill_on_critical", True)),
                private_ws=pw_enabled,
                api_key=pw_key,
                api_secret=pw_secret,
                private_ws_stale_seconds=float(
                    getattr(rt_cfg, "crypto_private_ws_stale_seconds", 60.0)
                ),
                now=ref_now.timestamp(),
            )
            if rec_report is not None:
                step_events.append({
                    "event": "LIVE_POSITION_RECONCILIATION",
                    "level": "INFO" if rec_report.get("in_sync") else "WARNING",
                    "venue": vid,
                    "in_sync": bool(rec_report.get("in_sync")),
                    "critical_drifts": int(rec_report.get("critical_drifts") or 0),
                    "total_drifts": int(rec_report.get("total_drifts") or 0),
                    "kill_switch_triggered": bool(rec_report.get("kill_switch_triggered")),
                    "drifts": rec_report.get("drifts") or [],
                })
                if rec_report.get("kill_switch_triggered"):
                    kill_active = True
                    live_armed = False
                    live_errors.append("周期性持仓对账检测到严重漂移，已触发 KILL_SWITCH 熔断")
        except Exception as rec_err:  # noqa: BLE001
            live_errors.append(f"periodic reconcile: {type(rec_err).__name__}: {rec_err}")

    rebalanced_this_cycle = bool(should_rebalance and allow_new_opens and weights_ok)
    recorded_rebal_ts = latest_bar_ts if (rebalanced_this_cycle and latest_bar_ts > 0) else last_rebal_bar_ts
    active_target_count = sum(1 for w in target_weights.values() if abs(w) >= 0.02)

    meta_carry_summary: dict[str, Any] = {
        "ok": weights_ok,
        "preset": str(mc_res.get("preset") or "lopez_meta_crypto_carry_trend"),
        "interval": "4h",
        "effective_n": round(float(mc_res.get("effective_n") or 0.0), 4),
        "gross_exposure": round(float(mc_res.get("gross_exposure") or 0.0), 4),
        "net_exposure": round(float(mc_res.get("net_exposure") or 0.0), 4),
        "target_count": int(active_target_count),
        "oi_coverage_pct": round(float(mc_res.get("oi_coverage_pct") or 0.0), 2),
        "meta_active": bool(mc_res.get("meta_active", False)),
        "bars_used": int(mc_res.get("bars_used") or 0),
        "symbols_evaluated": int(mc_res.get("symbols_evaluated") or len(bars_map_4h)),
        "as_of_ts": int(latest_bar_ts) if latest_bar_ts > 0 else None,
        "rebalanced": rebalanced_this_cycle,
        "rebalance_skipped_same_bar": rebalance_skipped_same_bar,
        "guard_checks_count": guard_checks_count,
        "guard_approved_count": guard_approved_count,
        "guard_rejected_count": guard_rejected_count,
        "error": mc_error,
    }

    fsm.state["engine"] = "meta_carry_4h_alphax"
    fsm.state["strategy_mode"] = "meta_carry_4h"
    fsm.state["cycles_run"] = int(fsm.state.get("cycles_run") or 0) + 1
    fsm.state["execution_mode"] = "live" if live_armed else "paper"
    fsm.state["kill_switch"] = kill_active
    fsm.state["trade_scope"] = eff_scope
    fsm.state["leverage_mode"] = eff_lev_mode
    fsm.state["active_universe"] = list(bars_map_4h.keys())
    fsm.state["last_signals"] = signals_out[:12]
    fsm.state["meta_carry_summary"] = meta_carry_summary
    fsm.state["meta_carry_meta"] = {
        "preset": meta_carry_summary["preset"],
        "interval": "4h",
        "last_rebalance_bar_ts": int(recorded_rebal_ts),
        "last_rebalance_utc": (
            ref_now.isoformat(timespec="seconds")
            if rebalanced_this_cycle
            else str(prev_mc_meta.get("last_rebalance_utc") or "")
        ),
        "rebalance_skipped_same_bar": rebalance_skipped_same_bar,
        "target_weights": {k: round(v, 6) for k, v in target_weights.items()},
        "rebalance_actions": rebalance_actions,
        "guard_rejects": guard_rejects,
        "error": mc_error,
        "updated_utc": ref_now.isoformat(timespec="seconds"),
    }
    fsm.save()
    report = build_attribution_report(fsm.state)
    return {
        "ok": True,
        "venue": vid,
        "strategy_mode": "meta_carry_4h",
        "execution_mode": "live" if live_armed else "paper",
        "kill_switch": kill_active,
        "meta_carry_summary": meta_carry_summary,
        "exchange_profile": ex.profile.to_dict(),
        "state": fsm.state,
        "attribution": report,
        "step_events": step_events,
        "opened": opened,
        "live_executions": live_executions,
        "live_errors": live_errors,
    }


def _run_alpha_x_cycle_locked(
    *,
    rt_cfg: Any,
    ax_p: dict[str, Any],
    vid: str,
    prof: str,
    cap: float,
    ex: Any,
    ref_now: datetime,
    eff_kill_path: Path,
    kill_active: bool,
    vault: Any,
    live_requested: bool,
    live_armed: bool,
    effective_live_cap: float | None,
    live_executions: list[dict[str, Any]],
    live_errors: list[str],
    kill_cancel_incomplete: bool,
    kill_cancel_res: dict[str, Any] | None,
    eff_state_path: Path,
    attribution_path: Path | None,
    symbols: Sequence[str] | None,
    trade_scope: str | None,
    leverage_override: int | None,
    leverage_mode: str | None,
    adapter: OmniExchangeAdapter | None,
    secrets_path: Path | None,
    explicit_cta_mode: bool = False,
) -> dict[str, Any]:
    fsm = ConvexityExecutionFSM(
        vid,
        state_path=eff_state_path,
        attribution_path=attribution_path or crypto_attribution_path(vid),
        initial_capital_usd=cap,
        capital_cap_usd=effective_live_cap,
        risk_profile=prof,
        breakeven_r=float(ax_p["breakeven_r"]),
        trailing_atr_mult=float(ax_p["trailing_atr_mult"]),
        maker_only_entry=rt_cfg.crypto_maker_only_entry,
        max_dd_stop_pct=rt_cfg.crypto_live_max_dd_stop_pct,
        stop_cooldown_seconds=float(ax_p["stop_cooldown_seconds"]),
        half_risk_r=float(ax_p["half_risk_r"]),
        breakeven_lock_r=float(ax_p["breakeven_lock_r"]),
        partial_tp_r=float(ax_p["partial_tp_r"]),
        stale_tradfi_hours=float(ax_p["tradfi_stale_hours"]),
        stale_crypto_hours=float(ax_p["crypto_stale_hours"]),
    )

    # 批量一次拉取元数据与行情缓存减少 API 次数
    ex_info = ex.exchange_info()
    prem_cache = ex.premium_index()
    tik_cache = ex.ticker_24hr()
    meta_cache = ex_info.get("symbols") or {}

    eff_lev_mode = str(leverage_mode or getattr(rt_cfg, "crypto_leverage_mode", "auto") or "auto").strip().lower()
    if eff_lev_mode not in {"auto", "fixed"}:
        eff_lev_mode = "auto"

    target_syms, eff_scope, tradfi_set = _resolve_alpha_x_target_universe(
        rt_cfg,
        prof=prof,
        meta_cache=meta_cache,
        supports_tradfi_perps=bool(ex.profile.supports_tradfi_perps),
        symbols=symbols,
        trade_scope=trade_scope,
    )

    # 确保活跃持仓也在盯市列表中（同时补标资产类别，便于看板清晰展示持仓归属）
    for held, hpos in list((fsm.state.get("positions") or {}).items()):
        if isinstance(hpos, dict) and not hpos.get("asset_class"):
            hpos["asset_class"] = "TRADFI_PERP" if str(held).upper() in tradfi_set else "CRYPTO_PERP"
        if held not in target_syms:
            target_syms.append(held)

    marks: dict[str, float] = {}
    atr_pcts: dict[str, float] = {}
    funding_rates_pct: dict[str, float] = {}
    signals_out: list[dict[str, Any]] = []
    candidates = []
    shield = _get_pulse_shield(vid)
    shield_active_symbols: list[str] = []
    max_vpin_toxicity = 0.0
    max_hawkes_intensity = 0.0
    pulse_records: list[tuple[int, float, float, dict[str, Any]]] = []
    per_symbol_pulse: dict[str, dict[str, Any]] = {}

    ws_ticks: dict[str, dict[str, Any]] = {}
    if rt_cfg.crypto_ws_fast_mode and adapter is None:
        try:
            feed = get_realtime_feed(vid, target_syms, auto_start=True)
            if feed is not None:
                ws_ticks = feed.all_snapshots()
        except Exception:  # noqa: BLE001
            ws_ticks = {}

    # 周期伊始先基于现有净值重算实时回撤 current_drawdown_pct，确保旧版状态文件也能立即解冻
    fsm._recompute()
    crypto_strat_mode = str(getattr(rt_cfg, "crypto_strategy_mode", "pure_math_cta") or "pure_math_cta").strip().lower()
    if explicit_cta_mode and live_requested:
        return {
            "ok": False,
            "venue": vid,
            "strategy_mode": "pure_math_cta",
            "execution_mode": "live" if live_requested else "paper",
            "live_armed": False,
            "error": "pure_math_cta_live_unsupported",
            "live_executions": live_executions,
            "live_errors": [*live_errors, "pure_math_cta 严禁经五体制通道执行，已 Fail-Closed 拦截"],
            "state": fsm.state,
            "step_events": [],
            "opened": [],
        }
    if crypto_strat_mode == "meta_carry_4h":
        return _run_meta_carry_4h_cycle_locked(
            fsm=fsm,
            rt_cfg=rt_cfg,
            vid=vid,
            prof=prof,
            cap=cap,
            ex=ex,
            ref_now=ref_now,
            eff_kill_path=eff_kill_path,
            kill_active=kill_active,
            vault=vault,
            live_requested=live_requested,
            live_armed=live_armed,
            effective_live_cap=effective_live_cap,
            live_executions=live_executions,
            live_errors=live_errors,
            kill_cancel_incomplete=kill_cancel_incomplete,
            kill_cancel_res=kill_cancel_res,
            symbols=symbols,
            target_syms=target_syms,
            eff_scope=eff_scope,
            tradfi_set=tradfi_set,
            meta_cache=meta_cache,
            prem_cache=prem_cache,
            tik_cache=tik_cache,
            ws_ticks=ws_ticks,
            eff_lev_mode=eff_lev_mode,
            leverage_override=leverage_override,
            adapter=adapter,
            secrets_path=secrets_path,
            ax_p=ax_p,
        )
    cur_dd_pct = float(fsm.state.get("current_drawdown_pct") or 0.0)
    eff_dd_stop = max(12.0, float(getattr(fsm, "max_dd_stop_pct", 20.0) or 20.0))
    # 若处于空仓回撤爬坑期（且净值仍健康），向 Pulse 编排器传受限预算回撤，避免 0% 现金永久锁死
    is_recovery_probe = (
        cur_dd_pct >= eff_dd_stop
        and len(fsm.state.get("positions") or {}) == 0
        and float(fsm.state.get("equity_usd") or 0.0) >= float(fsm.state.get("initial_capital_usd") or 10_000.0) * 0.50
    )
    pulse_dd_pct = round(eff_dd_stop * 0.85, 2) if is_recovery_probe else cur_dd_pct
    pulse_orch = _LocalPulseOrchestrator(
        drawdown_throttle_pct=round(min(8.0, eff_dd_stop * 0.40), 2),
        max_drawdown_halt_pct=eff_dd_stop,
    )

    for sym in target_syms:
        if meta_cache and sym not in meta_cache:
            continue
        try:
            feat = fetch_symbol_features(
                ex,
                sym,
                prem_cache=prem_cache,
                tik_cache=tik_cache,
                meta_cache=meta_cache,
            )
            # 仅当秒级 WebSocket 盘口流在 <=15s 新鲜窗口内时覆盖慢 REST，防止断流僵尸价污染
            wt = ws_ticks.get(sym)
            fresh_wt = wt if (isinstance(wt, dict) and is_tick_fresh(wt, max_age_ms=15_000)) else None
            if fresh_wt is not None:
                feat = replace(
                    feat,
                    mark_price=float(fresh_wt["mark_price"]),
                    l2_spread_bps=(
                        float(fresh_wt["spread_bps"])
                        if float(fresh_wt.get("spread_bps") or 0) > 0
                        else feat.l2_spread_bps
                    ),
                    taker_cvd_ratio=(
                        float(fresh_wt["cvd_ratio_15s"])
                        if int(fresh_wt.get("trades_15s") or 0) >= 3
                        else feat.taker_cvd_ratio
                    ),
                )
            marks[sym] = feat.mark_price
            atr_pcts[sym] = feat.atr_15m_pct
            funding_rates_pct[sym] = feat.funding_rate_pct

            # 注入真实盘口与 15s 主动成交至 PrismPulse-Crypto 微结构反射护盾与预算编排器（盘口缺失时不伪造深度）
            ts_ms = int(ref_now.timestamp() * 1000)
            mark_px = max(1e-9, float(feat.mark_price))
            try:
                l2_book = ex.orderbook_imbalance(sym, depth=20)
            except Exception:  # noqa: BLE001
                l2_book = None

            bid_usd = max(0.0, float(getattr(l2_book, "bid_notional_top10", 0.0) or 0.0)) if l2_book is not None else 0.0
            ask_usd = max(0.0, float(getattr(l2_book, "ask_notional_top10", 0.0) or 0.0)) if l2_book is not None else 0.0
            bid_px = max(0.0, float(getattr(l2_book, "best_bid", 0.0) or 0.0)) if l2_book is not None else 0.0
            ask_px = max(0.0, float(getattr(l2_book, "best_ask", 0.0) or 0.0)) if l2_book is not None else 0.0
            if fresh_wt is not None:
                w_bid = float(fresh_wt.get("bid") or 0.0)
                w_ask = float(fresh_wt.get("ask") or 0.0)
                if w_bid > 0.0 and w_ask > 0.0 and w_ask >= w_bid:
                    bid_px, ask_px = w_bid, w_ask

            has_real_book = bid_px > 0.0 and ask_px > 0.0 and ask_px >= bid_px
            if has_real_book:
                bid_sz = round(bid_usd / bid_px, 6) if bid_usd > 0.0 else 0.0
                ask_sz = round(ask_usd / ask_px, 6) if ask_usd > 0.0 else 0.0
                diag = shield.on_book_snapshot(
                    _LocalBookSnap(
                        symbol=sym,
                        timestamp_ms=ts_ms,
                        bid_px=bid_px,
                        bid_sz=bid_sz,
                        ask_px=ask_px,
                        ask_sz=ask_sz,
                        mark_px=mark_px,
                    )
                )
            else:
                diag = shield.evaluate(sym, timestamp_ms=ts_ms)

            buy_usd = 0.0
            sell_usd = 0.0
            if fresh_wt is not None:
                buy_usd = max(0.0, float(fresh_wt.get("buy_vol_15s") or 0.0))
                sell_usd = max(0.0, float(fresh_wt.get("sell_vol_15s") or 0.0))
            if buy_usd <= 0.0 and sell_usd <= 0.0 and float(feat.volume_24h_usd or 0.0) > 0.0 and mark_px > 0.0:
                bucket_cap = max(5_000.0, float(getattr(shield, "vpin_bucket_notional_usd", 50_000.0)) * 0.95)
                est_15s_usd = min(bucket_cap, max(2_500.0, float(feat.volume_24h_usd) / 5760.0))
                cvd_r = max(0.15, min(6.0, float(feat.taker_cvd_ratio or 1.0)))
                buy_share = cvd_r / (1.0 + cvd_r)
                buy_usd = est_15s_usd * buy_share
                sell_usd = est_15s_usd * (1.0 - buy_share)
            if buy_usd > 0.0 or sell_usd > 0.0:
                diag = shield.on_window_flow(sym, ts_ms + 1, buy_usd, sell_usd)

            plan = pulse_orch.allocate(
                diag,
                ker_15m=feat.ker_15m,
                annualized_funding_pct=feat.annualized_funding_pct,
                current_dd_pct=pulse_dd_pct,
            )
            if diag.shield_active:
                shield_active_symbols.append(sym)
            max_vpin_toxicity = max(max_vpin_toxicity, float(diag.vpin_toxicity))
            max_hawkes_intensity = max(max_hawkes_intensity, float(diag.hawkes_intensity))

            sig = route_regime_signal(feat, risk_profile=prof)
            micro_offset_mult = 1.0
            micro_anchor_applied = False
            micro_toxic_flow = False
            if sig.action in {"LONG", "SHORT"}:
                from quant_system.research_os.cta_execution import plan_cta_execution_slices

                micro_ctx = {
                    "vpin_toxicity": float(diag.vpin_toxicity),
                    "ofi_z": float(diag.ofi_zscore),
                    "sweep_detected": bool(diag.shield_active and float(diag.hawkes_intensity) >= 1.8),
                }
                exec_plan = plan_cta_execution_slices(
                    symbol=sym,
                    side="BUY" if sig.action == "LONG" else "SELL",
                    order_notional_usd=max(100.0, float(cap) * 0.10),
                    ref_price=float(sig.entry_price),
                    bid=bid_px if has_real_book else None,
                    ask=ask_px if has_real_book else None,
                    bar_dollar_volume=max(0.0, float(feat.volume_24h_usd or 0.0) / 96.0),
                    market="crypto",
                    is_protective_exit=False,
                    base_maker_offset_bps=max(1.8, float(plan.maker_offset_bps)),
                    ts=ref_now,
                    microstructure_context=micro_ctx,
                )
                micro_adj = exec_plan.get("microstructure_adjustment") or {}
                micro_offset_mult = float(micro_adj.get("micro_offset_mult") or 1.0)
                micro_anchor_applied = bool(micro_adj.get("micro_anchor_applied", False))
                micro_toxic_flow = bool(micro_adj.get("toxic_flow_detected", False))
                if plan.maker_offset_bps > 3.0 or micro_offset_mult > 1.0 or micro_anchor_applied:
                    widened_px = float(exec_plan["limit_price"])
                    if sig.action == "LONG":
                        if widened_px <= sig.stop_price < sig.entry_price:
                            widened_px = round(sig.stop_price + (sig.entry_price - sig.stop_price) * 0.25, 6)
                        if widened_px > sig.stop_price:
                            sig = replace(sig, maker_limit_price=widened_px)
                    else:
                        if widened_px >= sig.stop_price > sig.entry_price:
                            widened_px = round(sig.stop_price - (sig.stop_price - sig.entry_price) * 0.25, 6)
                        if widened_px < sig.stop_price:
                            sig = replace(sig, maker_limit_price=widened_px)

            plan_dict = plan.to_dict()
            per_symbol_pulse[sym] = {
                **diag.to_dict(),
                "plan": plan_dict,
                "micro_offset_mult": round(micro_offset_mult, 4),
                "micro_anchor_applied": micro_anchor_applied,
                "micro_toxic_flow": micro_toxic_flow,
            }
            pulse_records.append((
                1 if sig.action in {"LONG", "SHORT"} else 0,
                float(sig.conviction),
                float(plan.directional_budget_pct + plan.funding_carry_budget_pct),
                plan_dict,
            ))
            signals_out.append({
                **sig.to_dict(),
                "ker_15m": feat.ker_15m,
                "squeeze_ratio": feat.squeeze_ratio,
                "l2_imbalance": feat.l2_imbalance,
                "min_notional_usd": feat.min_notional_usd,
                "pulse_tactic": plan.execution_tactic,
                "pulse_maker_offset_bps": plan.maker_offset_bps,
                "micro_offset_mult": round(micro_offset_mult, 4),
                "micro_anchor_applied": micro_anchor_applied,
                "micro_toxic_flow": micro_toxic_flow,
            })
            if sig.action in {"LONG", "SHORT"}:
                candidates.append((sig, feat.min_notional_usd))
        except Exception:  # noqa: BLE001
            continue

    # 先对所有遗留的未决开仓意图做对账（必须在 fsm.update_positions 之前，避免占位仓位误触发 CLOSED/PARTIAL_TP）。
    step_events: list[dict[str, Any]] = []
    pending_at_start = fsm.state.setdefault("pending_live_intents", {})
    if live_armed:
        for p_sym in list(pending_at_start.keys()):
            p_intent = pending_at_start.get(p_sym)
            if isinstance(p_intent, dict):
                _reconcile_crypto_pending_intent(
                    ex,
                    fsm,
                    p_sym,
                    p_intent,
                    rt_cfg=rt_cfg,
                    live_executions=live_executions,
                    live_errors=live_errors,
                    step_events=step_events,
                    source_error="cycle_start_pending_reconcile",
                )
    else:
        pos_map_start = fsm.state.get("positions") or {}
        for p_sym in pending_at_start.keys():
            p_pos = pos_map_start.get(p_sym)
            if isinstance(p_pos, dict):
                p_pos["pending_reconcile"] = True

    # 再执行已有持仓的 8h 资金费结算/强平/止损/1.2R保本/2.2R追踪更新（pending_reconcile 占位仓位会被 FSM 自动跳过）
    pre_positions_snap: dict[str, dict[str, Any]] = {}
    pre_cooldowns_snap: dict[str, Any] = {}
    if live_armed:
        pre_positions_snap = copy.deepcopy(fsm.state.get("positions") or {})
        pre_cooldowns_snap = dict(fsm.state.get("symbol_stop_cooldowns") or {})

    update_events = fsm.update_positions(marks, atr_pcts, funding_rates_pct=funding_rates_pct, now=ref_now)
    step_events.extend(update_events)
    if kill_cancel_incomplete and isinstance(kill_cancel_res, dict):
        step_events.append({
            "event": "KILL_CANCEL_INCOMPLETE",
            "level": "WARNING",
            "venue": vid,
            "errors": kill_cancel_res.get("errors") or [],
            "remaining_entry_orders": kill_cancel_res.get("remaining_entry_orders") or [],
        })
    fsm.state["last_atr_pcts"] = {k: round(v, 4) for k, v in atr_pcts.items()}

    recovered_sync_failed_syms: set[str] = set()
    if live_armed and update_events:
        errs_before = len(live_errors)
        execs_before = len(live_executions)
        sync_ok = sync_live_fsm_events(
            ex,
            update_events,
            live_armed=live_armed,
            vault=vault,
            live_executions=live_executions,
            live_errors=live_errors,
            positions=fsm.state.get("positions"),
            pre_positions=pre_positions_snap,
            venue_id=vid,
        )
        if (not sync_ok) or (len(live_errors) > errs_before):
            rec_syms = _recover_failed_live_sync_positions(
                fsm,
                venue_id=vid,
                step_events=update_events,
                pre_positions_snap=pre_positions_snap,
                pre_cooldowns_snap=pre_cooldowns_snap,
                live_executions=live_executions[execs_before:],
                live_errors=live_errors[errs_before:],
                ref_ts=ref_now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            )
            recovered_sync_failed_syms.update(s.upper() for s in rec_syms)
        live_armed = sync_ok

    # 按确信度排序尝试开新仓（KILL_SWITCH 激活时强制冻结新开仓）
    # 宏观/微观震荡软门禁：若本轮加密池中位效率比偏低（震荡市），自动抬高 SQUEEZE_BREAKOUT 确信度门槛至 >=72
    crypto_kers = sorted(
        float(s.get("ker_15m") or 0.0)
        for s in signals_out
        if str(s.get("symbol") or "").upper() not in tradfi_set and s.get("ker_15m") is not None
    )
    median_crypto_ker = crypto_kers[len(crypto_kers) // 2] if crypto_kers else 0.35
    chop_ker_thr = float(ax_p.get("chop_ker_threshold", 0.28))
    chop_min_conv = float(ax_p.get("chop_min_conviction", 72.0))
    choppy_market_guard = chop_ker_thr > 0.0 and median_crypto_ker < chop_ker_thr
    cfg_max_tf_slots = int(ax_p.get("max_tradfi_slots", 1))
    eff_max_tradfi_slots: int | None = (cfg_max_tf_slots if cfg_max_tf_slots > 0 else None) if eff_scope == "both" else None

    candidates.sort(key=lambda x: (-x[0].conviction, -x[0].expected_rr))
    opened: list[dict[str, Any]] = []
    allow_new_opens = (not kill_active) and ((not live_requested) or live_armed)
    if allow_new_opens:
        raw_eq_risk = fsm.state.get("equity_usd")
        cur_eq_for_risk = max(0.0, float(raw_eq_risk)) if raw_eq_risk is not None else float(cap or 10_000.0)
        if effective_live_cap is not None:
            cur_eq_for_risk = min(cur_eq_for_risk, float(effective_live_cap))
        if prof == "micro_challenge":
            # 仅 <$500 极小本金保留 4.5% 单笔冲刺风险；大本金自动阶梯收敛防单笔止损失血过大
            max_risk = 4.5 if cur_eq_for_risk < 500.0 else (3.0 if cur_eq_for_risk < 1000.0 else 2.2)
        else:
            max_risk = min(2.5, max(0.5, float(rt_cfg.futures_max_risk_per_trade_pct or 1.5)))
        for sig, min_not in candidates:
            if kill_active or (live_requested and not live_armed):
                break
            if str(sig.symbol).upper() in recovered_sync_failed_syms:
                continue
            if choppy_market_guard and sig.regime == "SQUEEZE_BREAKOUT" and float(sig.conviction) < chop_min_conv:
                continue
            is_tf_sym = str(sig.symbol).upper() in tradfi_set
            asset_cls = "TRADFI_PERP" if is_tf_sym else "CRYPTO_PERP"
            if leverage_override is not None:
                eff_req_lev = int(leverage_override)
            elif eff_lev_mode == "auto":
                eff_req_lev = compute_adaptive_isolated_leverage(
                    base_recommended=int(sig.recommended_leverage),
                    atr_15m_pct=float(atr_pcts.get(sig.symbol, 0.6)),
                    conviction=float(sig.conviction),
                    risk_profile=prof,
                    allow_high_leverage_sandbox=rt_cfg.futures_allow_high_leverage_sandbox,
                    is_tradfi_perp=is_tf_sym,
                )
            else:
                eff_req_lev = int(rt_cfg.futures_leverage)

            # 实盘开仓前先对账该标的可能残留的未决意图（超时/断连/崩溃恢复）：未确认终态前绝对禁止重复开仓！
            pending_intents = fsm.state.setdefault("pending_live_intents", {})
            if live_armed and sig.symbol in pending_intents:
                resolved_prev = _reconcile_crypto_pending_intent(
                    ex,
                    fsm,
                    sig.symbol,
                    pending_intents[sig.symbol],
                    rt_cfg=rt_cfg,
                    live_executions=live_executions,
                    live_errors=live_errors,
                    step_events=step_events,
                    source_error="pre_open_reconcile",
                )
                if not resolved_prev:
                    continue

            res = fsm.try_open_from_signal(
                sig,
                leverage_override=eff_req_lev,
                max_risk_pct=max_risk,
                min_notional_usd=min_not,
                allow_high_leverage_sandbox=rt_cfg.futures_allow_high_leverage_sandbox,
                asset_class=asset_cls,
                max_tradfi_slots=eff_max_tradfi_slots,
                now=ref_now,
            )
            if not res.get("ok"):
                continue
            pos = res["position"]
            pos["asset_class"] = asset_cls
            pos["leverage_mode"] = "fixed" if (leverage_override is not None or eff_lev_mode == "fixed") else "auto"
            if live_armed:
                if eff_kill_path.exists():
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    kill_active = True
                    live_armed = False
                    live_errors.append(f"open {sig.symbol}: 检测到 KILL_SWITCH 激活，已阻断实盘开仓")
                    continue

                cur_vst = vault.status()
                if cur_vst.get("enrolled") and cur_vst.get("sealed"):
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(f"open {sig.symbol}: 安全金库处于加密封存态，禁止实盘下单")
                    live_armed = False
                    continue

                # 接入七道合约风控锁（FuturesRiskGuard）：作为下单杠杆与数量的唯一最终权威
                raw_eq_val = fsm.state.get("equity_usd")
                raw_cur_eq = max(0.0, float(raw_eq_val)) if raw_eq_val is not None else max(0.0, float(cap))
                raw_init_val = fsm.state.get("initial_capital_usd")
                raw_peak_val = fsm.state.get("peak_equity_usd")
                peak_candidates = [raw_cur_eq]
                if raw_init_val is not None and float(raw_init_val) > 0.0:
                    peak_candidates.append(float(raw_init_val))
                if raw_peak_val is not None and float(raw_peak_val) > 0.0:
                    peak_candidates.append(float(raw_peak_val))
                raw_peak_eq = max(peak_candidates)
                raw_dd_frac = max(0.0, (raw_peak_eq - raw_cur_eq) / raw_peak_eq) if raw_peak_eq > 1e-9 else 0.0

                cur_eq = raw_cur_eq
                cur_avail = max(
                    0.0,
                    float(fsm.state.get("available_balance_usd") or 0.0)
                    + float(pos.get("isolated_margin_usd") or 0.0),
                )
                if effective_live_cap is not None:
                    other_used = sum(
                        float(p.get("isolated_margin_usd") or 0.0)
                        for s, p in (fsm.state.get("positions") or {}).items()
                        if s != str(pos["symbol"]) and isinstance(p, dict)
                    )
                    cur_eq = min(cur_eq, float(effective_live_cap))
                    cur_avail = min(cur_avail, max(0.0, float(effective_live_cap) - other_used))
                guard_daily_pnl_usd = -cur_eq * raw_dd_frac

                # 若原始请求杠杆本身突破硬红线 (<1 或 >30x)，原样传给 guard 显式拦截；否则按 FSM 经回撤保护后的拟执行杠杆评估
                guard_req_lev = (
                    int(eff_req_lev)
                    if (int(eff_req_lev) < 1 or int(eff_req_lev) > HARD_MAX_LEVERAGE)
                    else int(pos["leverage"])
                )
                guard_chk = fsm.guard.evaluate_entry(
                    symbol=str(pos["symbol"]),
                    side=str(pos["side"]),
                    entry_price=float(pos["entry_price"]),
                    stop_price=float(pos["initial_stop_price"]),
                    requested_leverage=guard_req_lev,
                    margin_mode="ISOLATED",
                    equity_usd=cur_eq,
                    available_balance_usd=cur_avail,
                    daily_pnl_usd=guard_daily_pnl_usd,
                    funding_rate_pct=float(funding_rates_pct.get(str(pos["symbol"]), 0.0)),
                    max_risk_per_trade_pct=max_risk,
                    allow_high_leverage_sandbox=bool(rt_cfg.futures_allow_high_leverage_sandbox),
                    is_tradfi_perp=is_tf_sym,
                    conviction=float(sig.conviction),
                    kill_switch_path=eff_kill_path,
                    now=ref_now,
                )
                if not guard_chk.approved:
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(f"risk_guard {sig.symbol}: {guard_chk.reason}")
                    continue

                # FIX-6: guard 批准结果是唯一权威；若 FSM 杠杆超过 guard 有效杠杆，或数量超过 guard 核准数量，
                # 必须按不高于 guard 的有效杠杆与数量重算对齐 FSM 仓位与保证金，失败则拒绝回滚
                if int(guard_chk.effective_leverage) > HARD_MAX_LEVERAGE or int(guard_chk.effective_leverage) < 1:
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(
                        f"risk_guard {sig.symbol}: 非法 effective_leverage={guard_chk.effective_leverage}x"
                    )
                    continue
                if (
                    int(pos["leverage"]) > int(guard_chk.effective_leverage)
                    or float(pos["quantity"]) > float(guard_chk.quantity) + 1e-6
                ):
                    target_lev = min(int(pos["leverage"]), int(guard_chk.effective_leverage))
                    rec_guard = fsm.reconcile_position_to_guard(
                        sig.symbol,
                        effective_leverage=target_lev,
                        guard_quantity=float(guard_chk.quantity),
                        guard_liquidation_price=(
                            float(guard_chk.liquidation_price)
                            if target_lev == int(guard_chk.effective_leverage)
                            else None
                        ),
                        min_notional_usd=min_not,
                    )
                    if not rec_guard.get("ok"):
                        _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        live_errors.append(
                            f"risk_guard_reconcile {sig.symbol}: {rec_guard.get('reason')}"
                        )
                        continue
                    pos = rec_guard["position"]
                if (
                    int(pos["leverage"]) > int(guard_chk.effective_leverage)
                    or int(pos["leverage"]) > HARD_MAX_LEVERAGE
                    or float(pos["quantity"]) > float(guard_chk.quantity) + 1e-5
                ):
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(
                        f"risk_guard_invariant {sig.symbol}: FSM ({pos['leverage']}x, qty={pos['quantity']}) 超出 guard ({guard_chk.effective_leverage}x, qty={guard_chk.quantity})"
                    )
                    continue

                vel_breaker = _get_order_velocity_breaker(vid, eff_kill_path)
                ref_mid = float(marks.get(str(pos["symbol"])) or pos["entry_price"])
                ok_vel, vel_reason = vel_breaker.check_and_record_order(
                    str(pos["symbol"]),
                    float(pos["entry_price"]),
                    ref_mid,
                    now=ref_now.timestamp(),
                    venue=vid,
                )
                if not ok_vel:
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(f"breaker {sig.symbol}: {vel_reason}")
                    if vel_reason == "RUNAWAY_ORDER_LOOP" or eff_kill_path.exists():
                        if not eff_kill_path.exists():
                            eff_kill_path.parent.mkdir(parents=True, exist_ok=True)
                            eff_kill_path.write_text(f"{ref_now.isoformat()} {vel_reason}\n", encoding="utf-8")
                        vault.seal_and_zeroize(emergency=True, reason="order_velocity_breaker")
                        kill_active = True
                        live_armed = False
                    continue

                if eff_kill_path.exists():
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    kill_active = True
                    live_armed = False
                    live_errors.append(f"open {sig.symbol}: 下单前复查 KILL_SWITCH 已激活，已阻断发单")
                    continue

                # 发单瞬间取真仓基线用于超时归因：只可减本次归因增量，不碰既有仓。
                try:
                    base_acct = ex.account_summary()
                    base_st = str(base_acct.get("status") or "ready").lower() if isinstance(base_acct, dict) else "invalid"
                    if not isinstance(base_acct, dict) or base_st not in {"ready", "ok"}:
                        raise RuntimeError(f"account_summary status={base_st}")
                    base_sides = _crypto_position_sides(base_acct, str(pos["symbol"]))
                except Exception as base_err:  # noqa: BLE001
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(f"open {sig.symbol}: 发单前真实仓位基线获取失败，禁止实盘下单: {type(base_err).__name__}: {base_err}")
                    continue
                if eff_kill_path.exists():
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    kill_active = True
                    live_armed = False
                    live_errors.append(f"open {sig.symbol}: 获取仓位基线后检测到 KILL_SWITCH 激活，已阻断发单")
                    continue
                client_intent_id = _deterministic_crypto_client_order_id(
                    venue=vid,
                    symbol=str(pos["symbol"]),
                    side=str(pos["side"]),
                    ref_now=ref_now,
                    quantity=float(pos["quantity"]),
                    limit_price=float(pos["entry_price"]),
                )
                # FIX-2: 下单前 fsync 持久化订单意图，再将确定性 client_order_id 传入适配器
                intent_rec: dict[str, Any] = {
                    "client_order_id": client_intent_id,
                    "venue": vid,
                    "symbol": str(pos["symbol"]),
                    "side": str(pos["side"]),
                    "quantity": float(pos["quantity"]),
                    "entry_price": float(pos["entry_price"]),
                    "stop_price": float(pos["initial_stop_price"]),
                    "leverage": int(pos["leverage"]),
                    "baseline_position_known": True,
                    "baseline_position_long": float(base_sides["LONG"]),
                    "baseline_position_short": float(base_sides["SHORT"]),
                    "status": "SUBMITTING",
                    "created_utc": ref_now.isoformat(timespec="seconds"),
                }
                pending_intents[str(pos["symbol"]).upper()] = intent_rec
                pos["client_order_id"] = client_intent_id
                pos["pending_reconcile"] = True
                fsm.save()

                if vel_breaker.audit_chain is not None:
                    vel_breaker.audit_chain.record(
                        "CRYPTO_LIVE_ORDER_INTENT",
                        "INFO",
                        {
                            "client_intent_id": client_intent_id,
                            "venue": vid,
                            "symbol": str(pos["symbol"]),
                            "side": str(pos["side"]),
                            "quantity": float(pos["quantity"]),
                            "entry_price": float(pos["entry_price"]),
                            "leverage": int(pos["leverage"]),
                        },
                    )
                try:
                    place_kwargs: dict[str, Any] = {
                        "symbol": str(pos["symbol"]),
                        "side": str(pos["side"]),
                        "quantity": float(pos["quantity"]),
                        "leverage": int(pos["leverage"]),
                        "limit_price": float(pos["entry_price"]),
                        "stop_price": float(pos["initial_stop_price"]),
                        "take_profit_price": float(pos["take_profit_price"]) if float(pos.get("take_profit_price") or 0) > 0 else None,
                    }
                    if _callable_accepts_kwarg(ex.place_maker_protected_entry, "client_order_id"):
                        place_kwargs["client_order_id"] = client_intent_id
                    ord_ack = ex.place_maker_protected_entry(**place_kwargs)
                    pending_intents.pop(str(pos["symbol"]).upper(), None)
                    pos.pop("pending_reconcile", None)
                    pos.pop("unprotected_warning", None)
                    pos["live_order_synced"] = True
                    if isinstance(ord_ack, dict) and ord_ack.get("client_order_id"):
                        pos["client_order_id"] = str(ord_ack["client_order_id"])
                    fsm.save()
                    live_executions.append({
                        "action": "OPEN_PROTECTED",
                        "client_intent_id": client_intent_id,
                        "symbol": pos["symbol"],
                        "ack": ord_ack,
                    })
                except Exception as l_err:  # noqa: BLE001
                    # FIX-2: 超时/断连/异常回滚前，必须按 client_order_id 查单 + 实时查开放挂单 + 精准撤非保护单确认终态 + 核查持仓；
                    # 若任何环节不确定，保持本地未决意图阻断该标的继续开仓，绝不盲目回滚！
                    sym_check = str(pos["symbol"]).strip().upper()
                    err_txt = f"{type(l_err).__name__}: {l_err}"
                    intent_rec["status"] = "UNKNOWN"
                    intent_rec["last_error"] = err_txt
                    pending_intents[sym_check] = intent_rec
                    fsm.save()

                    resolved_safe = _reconcile_crypto_pending_intent(
                        ex,
                        fsm,
                        sym_check,
                        intent_rec,
                        rt_cfg=rt_cfg,
                        live_executions=live_executions,
                        live_errors=live_errors,
                        step_events=step_events,
                        source_error=err_txt,
                    )
                    live_errors.append(f"open {sig.symbol}: {err_txt}")
                    if not resolved_safe:
                        # 保持本地持仓与未决意图以持续追踪并阻断下一轮重复开仓
                        if sym_check in (fsm.state.get("positions") or {}):
                            opened.append(fsm.state["positions"][sym_check])
                    continue
            opened.append(pos)

    # 实盘周期对账：只读比对本地账本与交易所真实持仓；漂移只告警，严重漂移按配置触发 KILL_SWITCH。
    if live_armed and bool(getattr(rt_cfg, "crypto_reconcile_enabled", False)):
        try:
            from quant_system.prism_core.alpha_x.live_reconcile import maybe_reconcile_live_positions

            pw_enabled = bool(getattr(rt_cfg, "crypto_private_ws_enabled", False))
            pw_key = get_secret("binance_api_key", path=secrets_path) if pw_enabled else ""
            pw_secret = get_secret("binance_api_secret", path=secrets_path) if pw_enabled else ""
            rec_report = maybe_reconcile_live_positions(
                venue=vid,
                account_summary=ex.account_summary(),
                local_positions=fsm.state.get("positions") or {},
                kill_switch_path=eff_kill_path,
                enabled=True,
                interval_seconds=float(getattr(rt_cfg, "crypto_reconcile_interval_seconds", 30.0)),
                kill_on_critical=bool(getattr(rt_cfg, "crypto_reconcile_kill_on_critical", True)),
                private_ws=pw_enabled,
                api_key=pw_key,
                api_secret=pw_secret,
                private_ws_stale_seconds=float(
                    getattr(rt_cfg, "crypto_private_ws_stale_seconds", 60.0)
                ),
                now=ref_now.timestamp(),
            )
            if rec_report is not None:
                step_events.append(
                    {
                        "event": "LIVE_POSITION_RECONCILIATION",
                        "level": "INFO" if rec_report.get("in_sync") else "WARNING",
                        "venue": vid,
                        "in_sync": bool(rec_report.get("in_sync")),
                        "critical_drifts": int(rec_report.get("critical_drifts") or 0),
                        "total_drifts": int(rec_report.get("total_drifts") or 0),
                        "kill_switch_triggered": bool(rec_report.get("kill_switch_triggered")),
                        "drifts": rec_report.get("drifts") or [],
                    }
                )
                if rec_report.get("kill_switch_triggered"):
                    kill_active = True
                    live_armed = False
                    live_errors.append("周期性持仓对账检测到严重漂移，已触发 KILL_SWITCH 熔断")
        except Exception as rec_err:  # noqa: BLE001
            live_errors.append(f"periodic reconcile: {type(rec_err).__name__}: {rec_err}")

    if pulse_records:
        pulse_records.sort(key=lambda item: (-item[0], -item[1], -item[2]))
        lead_plan_dict = pulse_records[0][3]
    else:
        lead_plan_dict = {
            "symbol": "",
            "directional_budget_pct": 0.0,
            "funding_carry_budget_pct": 0.0,
            "cash_reserve_pct": 100.0,
            "execution_tactic": "DEFENSIVE_FLAT",
            "maker_offset_bps": pulse_orch.default_maker_offset_bps,
            "rationale": "",
        }

    fsm.state["cycles_run"] = int(fsm.state.get("cycles_run") or 0) + 1
    fsm.state["execution_mode"] = "live" if live_armed else "paper"
    fsm.state["kill_switch"] = kill_active
    fsm.state["trade_scope"] = eff_scope
    fsm.state["leverage_mode"] = eff_lev_mode
    fsm.state["active_universe"] = list(target_syms)
    fsm.state["last_signals"] = signals_out[:12]
    fsm.state["pulse_kernel"] = {
        "shield_active_symbols": shield_active_symbols,
        "max_vpin_toxicity": round(max_vpin_toxicity, 6),
        "max_hawkes_intensity": round(max_hawkes_intensity, 6),
        "lead_plan": lead_plan_dict,
        "symbols": per_symbol_pulse,
    }
    fsm.save()
    report = build_attribution_report(fsm.state)
    return {
        "ok": True,
        "venue": vid,
        "execution_mode": "live" if live_armed else "paper",
        "kill_switch": kill_active,
        "exchange_profile": ex.profile.to_dict(),
        "state": fsm.state,
        "attribution": report,
        "step_events": step_events,
        "opened": opened,
        "live_executions": live_executions,
        "live_errors": live_errors,
    }


class _CryptoKillMonitor:
    """独立于交易周期轮询 KILL_SWITCH，在周期阻塞/等待期间也持续撤销未成交的开仓挂单（清空后优雅退避防 429/418）。"""

    def __init__(
        self,
        exchange: Any,
        *,
        venue: str,
        kill_switch_path: Path,
        allow_live_execution: bool,
        poll_seconds: float = 0.1,
        rescan_seconds: float = 0.25,
        clean_rescan_seconds: float = 4.0,
        rate_limit_max_backoff_seconds: float = 30.0,
    ) -> None:
        self._exchange = exchange
        self._venue = str(venue)
        self._kill_switch_path = Path(kill_switch_path)
        self._allow_live_execution = bool(allow_live_execution)
        self._poll_seconds = max(0.02, float(poll_seconds))
        self._rescan_seconds = max(0.0, float(rescan_seconds))
        self._clean_rescan_seconds = max(3.0, min(5.0, float(clean_rescan_seconds)))
        self._rate_limit_max_backoff_seconds = max(self._clean_rescan_seconds, float(rate_limit_max_backoff_seconds))
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_warn_at = 0.0
        self._current_interval_seconds: float = self._rescan_seconds

    @staticmethod
    def _is_rate_limited(errors_or_msg: Any) -> bool:
        text = str(errors_or_msg or "").lower()
        return any(tok in text for tok in ("429", "418", "rate_limit", "rate limit", "too many requests", "-1003"))

    def start(self) -> bool:
        if not self._allow_live_execution or self._exchange is None:
            return False
        try:
            if not self._exchange.has_credentials():
                return False
        except Exception:  # noqa: BLE001
            return False
        if self._thread is not None and self._thread.is_alive():
            return True
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name=f"alpha-x-kill-monitor-{self._venue}",
            daemon=True,
        )
        self._thread.start()
        return True

    def stop(self, timeout: float = 2.0) -> None:
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=max(0.0, float(timeout)))
        self._thread = None

    def _run(self) -> None:
        last_scan = 0.0
        next_rescan_interval = self._rescan_seconds
        rate_backoff = 0.0
        while not self._stop_event.is_set():
            try:
                kill_active = self._kill_switch_path.exists()
            except OSError as err:  # noqa: BLE001
                logger.warning("[Alpha-X KILL_SWITCH] 无法读取急停文件 (%s): %s", self._venue, err)
                self._stop_event.wait(self._poll_seconds)
                continue
            if not kill_active:
                last_scan = 0.0
                next_rescan_interval = self._rescan_seconds
                rate_backoff = 0.0
                self._current_interval_seconds = self._rescan_seconds
                self._stop_event.wait(self._poll_seconds)
                continue
            now = time.monotonic()
            if last_scan and (now - last_scan) < next_rescan_interval:
                self._stop_event.wait(self._poll_seconds)
                continue
            last_scan = now
            try:
                res = cancel_crypto_open_entries_on_kill(
                    self._exchange,
                    venue=self._venue,
                    max_verify_attempts=4,
                )
            except Exception as err:  # noqa: BLE001
                if self._is_rate_limited(err):
                    rate_backoff = min(
                        self._rate_limit_max_backoff_seconds,
                        max(self._clean_rescan_seconds * 1.5, (rate_backoff * 2.0) if rate_backoff > 0 else 6.0),
                    )
                    next_rescan_interval = rate_backoff
                else:
                    next_rescan_interval = max(self._rescan_seconds, 1.0)
                self._current_interval_seconds = next_rescan_interval
                logger.warning("[Alpha-X KILL_SWITCH] 后台急停撤单异常 (%s): %s", self._venue, err)
                self._stop_event.wait(self._poll_seconds)
                continue
            clean = (
                bool(res.get("ok"))
                and bool(res.get("completed"))
                and not res.get("remaining_entry_orders")
                and not res.get("errors")
                and not res.get("unsupported")
            )
            if clean:
                rate_backoff = 0.0
                next_rescan_interval = self._clean_rescan_seconds
            else:
                if self._is_rate_limited(res.get("errors")):
                    rate_backoff = min(
                        self._rate_limit_max_backoff_seconds,
                        max(self._clean_rescan_seconds * 1.5, (rate_backoff * 2.0) if rate_backoff > 0 else 6.0),
                    )
                    next_rescan_interval = rate_backoff
                else:
                    rate_backoff = 0.0
                    next_rescan_interval = self._rescan_seconds
                now = time.monotonic()
                if (now - self._last_warn_at) >= 5.0:
                    self._last_warn_at = now
                    logger.warning(
                        "[Alpha-X KILL_SWITCH] 后台撤开仓单未完成，将继续重试 (%s): %s",
                        self._venue,
                        res.get("errors") or res.get("remaining_entry_orders"),
                    )
            self._current_interval_seconds = next_rescan_interval
            # 即使本轮确认已清空也继续按退避周期扫描：防 KILL 前在途 POST 延迟挂单，同时绝不刷爆 429/418。
            self._stop_event.wait(self._poll_seconds)


def run_crypto_paper_daemon(
    *,
    venue_id: str | None = None,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    interval_seconds: int = 30,
    once: bool = False,
    allow_live_execution: bool = False,
    kill_switch_path: Path | None = None,
    runtime_config_path: Path | None = None,
    adapter: OmniExchangeAdapter | None = None,
) -> int:
    """7×24 独立运行加密 Alpha-X 连续模拟进化引擎（支持网页切换交易所自动热重载与 1s WS 快通道）。"""
    from quant_system.engine.runner import _acquire_single_instance_lock, _release_single_instance_lock

    eff_kill_path = Path(kill_switch_path or KILL_SWITCH_PATH)
    pinned_venue = str(venue_id).strip().lower() if venue_id else None
    pinned_capital = float(capital_usd) if capital_usd is not None else None
    pinned_profile = str(risk_profile).strip().lower() if risk_profile else None
    while True:
        from quant_system.runtime_config import is_crypto_venue

        rt_cfg = load_runtime_config(runtime_config_path)
        vid = pinned_venue or str(rt_cfg.venue if rt_cfg.active_domain == "crypto" else "binance").strip().lower()
        if not is_crypto_venue(vid):
            vid = "binance"
        eff_cap = pinned_capital if pinned_capital is not None else float(rt_cfg.crypto_paper_capital_usd or 10_000.0)
        eff_prof = pinned_profile if pinned_profile is not None else str(rt_cfg.crypto_risk_profile or "standard")

        lock_fh = None
        if not once:
            lock_fh = _acquire_single_instance_lock(crypto_paper_lock_path(vid))
            if lock_fh is None:
                print(f"检测到已有 Alpha-X [{vid.upper()}] 守护进程正在运行，已拒绝重复启动。", flush=True)
                return 2

        print(
            f"PrismCore Alpha-X [{vid.upper()}] 7×24 双速秒级加密引擎启动 | "
            f"本金=${eff_cap:.2f} | 画像={eff_prof} | 特征周期={interval_seconds}s | 秒级WS盯市=开启",
            flush=True,
        )
        ws_feed = None
        if not once and rt_cfg.crypto_ws_fast_mode:
            try:
                ws_feed = get_realtime_feed(vid, MICRO_CHALLENGE_UNIVERSE, auto_start=True)
            except Exception:  # noqa: BLE001
                ws_feed = None

        reload_venue = False
        # 独立后台急停监视线程覆盖“周期执行中 + 等待期”，不再等同步周期返回后才检查 KILL。
        kill_monitor = None
        if allow_live_execution:
            try:
                monitor_ex = adapter or get_omni_adapter(vid, timeout=float(rt_cfg.api_timeout_seconds))
                candidate = _CryptoKillMonitor(
                    monitor_ex,
                    venue=vid,
                    kill_switch_path=eff_kill_path,
                    allow_live_execution=allow_live_execution,
                )
                if candidate.start():
                    kill_monitor = candidate
            except Exception as merr:  # noqa: BLE001
                logger.warning("[Alpha-X KILL_SWITCH] 后台急停监听启动失败 (%s): %s", vid, merr)
        try:
            while True:
                try:
                    res = run_alpha_x_cycle(
                        venue_id=vid,
                        capital_usd=eff_cap,
                        risk_profile=eff_prof,
                        allow_live_execution=allow_live_execution,
                        runtime_config_path=runtime_config_path,
                        kill_switch_path=eff_kill_path,
                        adapter=adapter,
                    )
                    st = res["state"]
                    att = res["attribution"]
                    ws_lat = ws_feed.status().get("avg_latency_ms") if ws_feed else None
                    lat_txt = f"WS={ws_lat:.0f}ms" if isinstance(ws_lat, (int, float)) else "REST"
                    print(
                        f"[{st.get('updated_utc')}] {vid.upper()} ({lat_txt}) 净值=${st.get('equity_usd'):.2f} "
                        f"({att.get('total_return_pct'):+.2f}%) | 持仓={len(st.get('positions') or {})} | "
                        f"闭环={att.get('closed_trades_count')}笔 胜率={att.get('win_rate_pct')}% | "
                        f"费率=${att.get('fees_paid_usd'):.4f}",
                        flush=True,
                    )
                except KeyboardInterrupt:
                    print("Alpha-X 加密模拟引擎已安全停止。", flush=True)
                    return 0
                except Exception as err:  # noqa: BLE001
                    print(f"[Alpha-X 周期异常] {type(err).__name__}: {err}", flush=True)
                if once:
                    return 0
                for sec_i in range(max(10, int(interval_seconds))):
                    time.sleep(1.0)
                    if pinned_venue is None and (sec_i + 1) % 3 == 0:
                        try:
                            latest_cfg = load_runtime_config(runtime_config_path)
                            latest_v = str(latest_cfg.venue if latest_cfg.active_domain == "crypto" else vid).strip().lower()
                            if is_crypto_venue(latest_v) and latest_v != vid:
                                print(f"[Alpha-X 热切换] 检测到交易所切换 ({vid} -> {latest_v})，正在切换秒级流与账本…", flush=True)
                                reload_venue = True
                                break
                        except Exception:  # noqa: BLE001
                            pass
                    if ws_feed is None:
                        continue
                    try:
                        fast_res = step_ws_fast_positions(
                            vid,
                            ws_feed,
                            allow_live_execution=allow_live_execution,
                            capital_usd=eff_cap,
                            risk_profile=eff_prof,
                            runtime_config_path=runtime_config_path,
                            kill_switch_path=eff_kill_path,
                            adapter=adapter,
                        )
                        if fast_res["events"]:
                            print(f"[WS 1s 快通道触发] {fast_res['events']}", flush=True)
                    except Exception:  # noqa: BLE001
                        pass
                if reload_venue:
                    break
        except KeyboardInterrupt:
            print("Alpha-X 加密模拟引擎已安全停止。", flush=True)
            return 0
        finally:
            if kill_monitor is not None:
                kill_monitor.stop()
            # 热切换保留单例健康长连接供后台伴生/再次切回复用，避免断连竞态
            _release_single_instance_lock(lock_fh)
        if not reload_venue:
            return 0
