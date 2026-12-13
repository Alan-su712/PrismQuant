"""PrismCore Alpha-X 7×24 独立高频加密模拟/受控执行守护进程（彻底脱离美股日线 TradingRunner）。"""

from __future__ import annotations

import logging
import math
import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from quant_system.crypto_derivs.futures_risk_guard import CryptoLiveGate
from quant_system.paths import (
    KILL_SWITCH_PATH,
    PAPER_LOCK_PATH,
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
from quant_system.prism_core.alpha_x.regime_router import route_regime_signal
from quant_system.venues.perps.base import OmniExchangeAdapter
from quant_system.venues.perps.registry import get_omni_adapter
from quant_system.prism_core.realtime.ws_stream import get_realtime_feed, is_tick_fresh
from quant_system.runtime_config import MICRO_CHALLENGE_UNIVERSE, load_runtime_config, resolve_param_group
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
logger = logging.getLogger(__name__)


def crypto_paper_lock_path(venue_id: str, *, base_lock_path: Path | None = None) -> Path:
    """统一 runner.run(paper) 与 run_crypto_paper_daemon 的加密模拟盘单实例锁路径。"""
    vid = str(venue_id or "binance").strip().lower()
    anchor = Path(base_lock_path or PAPER_LOCK_PATH)
    return anchor.parent / f"paper_{vid}.lock"


def sync_live_fsm_events(
    ex: OmniExchangeAdapter,
    step_events: Sequence[dict[str, Any]],
    *,
    live_armed: bool,
    vault: Any = None,
    live_executions: list[dict[str, Any]] | None = None,
    live_errors: list[str] | None = None,
) -> bool:
    """将 FSM 盯市产生的平仓(CLOSED)与分批止盈(PARTIAL_TP)事件同步下发至实盘交易所。"""
    if not live_armed:
        return False
    exec_out = live_executions if live_executions is not None else []
    err_out = live_errors if live_errors is not None else []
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
        if ev_type == "CLOSED" or ev_status == "CLOSED":
            try:
                flat_ack = ex.flatten_position(sym)
                exec_out.append({"action": "FLATTEN", "symbol": sym, "ack": flat_ack})
            except Exception as l_err:  # noqa: BLE001
                err_out.append(f"flatten {sym}: {type(l_err).__name__}: {l_err}")
        elif ev_type.startswith("PARTIAL_TP"):
            trim_qty = float(ev.get("closed_quantity") or ev.get("quantity") or 0.0)
            if trim_qty <= 0.0:
                continue
            pos_side = str(ev.get("side") or "LONG").strip().upper()
            close_side = "SELL" if pos_side in {"LONG", "BUY"} else "BUY"
            if hasattr(ex, "reduce_position"):
                try:
                    red_ack = ex.reduce_position(sym, close_side, trim_qty)
                    exec_out.append(
                        {"action": "PARTIAL_TP", "symbol": sym, "side": close_side, "quantity": trim_qty, "ack": red_ack}
                    )
                except Exception as r_err:  # noqa: BLE001
                    err_out.append(f"partial_tp {sym}: {type(r_err).__name__}: {r_err}")
            else:
                err_out.append(f"partial_tp {sym}: adapter missing reduce_position")
    return True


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
    fast_live_armed = False
    if (
        bool(allow_live_execution)
        and (not kill_active)
        and (not vault_sealed)
        and str(cur_rt.execution_mode).lower() == "live"
        and bool(cur_rt.live_auto_trade_enabled)
        and (not bool(cur_rt.dry_run_orders))
    ):
        ex = ex or get_omni_adapter(vid, secrets_path=secrets_path, timeout=float(cur_rt.api_timeout_seconds))
        if ex.has_credentials():
            gate = CryptoLiveGate.check(
                kill_switch_path=eff_kill_path,
                requested_capital_usd=min(
                    float(capital_usd if capital_usd is not None else cur_rt.futures_live_capital_cap_usd),
                    float(cur_rt.futures_live_capital_cap_usd),
                )
                if float(cur_rt.futures_live_capital_cap_usd) > 0
                else 1.0,
                live_capital_cap_usd=float(cur_rt.futures_live_capital_cap_usd),
                requested_leverage=int(cur_rt.futures_leverage),
                allow_high_leverage_sandbox=bool(cur_rt.futures_allow_high_leverage_sandbox),
                margin_mode=str(getattr(cur_rt, "futures_margin_mode", "ISOLATED")),
                min_paper_trades=0,
            )
            fast_live_armed = bool(gate["passed"])

    eff_cap = float(
        capital_usd
        if capital_usd is not None
        else (cur_rt.futures_live_capital_cap_usd if fast_live_armed else cur_rt.crypto_paper_capital_usd)
    )
    eff_prof = str(risk_profile or cur_rt.crypto_risk_profile or "standard")
    ax_p = resolve_param_group(cur_rt, "alpha_x")
    eff_state_path = state_path or crypto_alpha_state_path(vid, mode="live" if fast_live_armed else "paper")
    is_cta_mode = str(getattr(cur_rt, "crypto_strategy_mode", "") or "").strip().lower() == "pure_math_cta"

    if ws_feed is None:
        return {"events": [], "live_executions": [], "live_errors": [], "live_armed": fast_live_armed}
    snaps = ws_feed.all_snapshots()

    with alpha_x_state_lock(eff_state_path):
        if is_cta_mode:
            from quant_system.prism_core.alpha_x.pure_math_cta_crypto import resolve_cta_fsm_params

            cta_p = resolve_cta_fsm_params(cur_rt)
            fsm_fast = ConvexityExecutionFSM(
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
        else:
            fsm_fast = ConvexityExecutionFSM(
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
        cached_atrs = fsm_fast.state.get("last_atr_pcts") or {}
        cta_meta = fsm_fast.state.get("cta_meta") if isinstance(fsm_fast.state.get("cta_meta"), dict) else {}
        live_funding_rates_pct = (
            cta_meta.get("live_funding_rates_pct")
            if isinstance(cta_meta.get("live_funding_rates_pct"), dict)
            else None
        )
        evs = fsm_fast.update_positions(
            live_marks,
            cached_atrs,
            funding_rates_pct=live_funding_rates_pct or None,
            now=now,
        )
    live_execs: list[dict[str, Any]] = []
    live_errs: list[str] = []
    if evs and fast_live_armed and ex is not None:
        sync_live_fsm_events(
            ex,
            evs,
            live_armed=True,
            vault=vault,
            live_executions=live_execs,
            live_errors=live_errs,
        )
    return {"events": evs, "live_executions": live_execs, "live_errors": live_errs, "live_armed": fast_live_armed}


def _rollback_opened_position(
    fsm: ConvexityExecutionFSM,
    symbol: str,
    pos: dict[str, Any],
    rt_cfg: Any,
) -> None:
    """实盘委托被风控拦截或拒单时回滚本地虚拟仓位，保持账本一致。"""
    fsm.state.get("positions", {}).pop(symbol, None)
    fee_rate_in = MAKER_FEE_RATE if rt_cfg.crypto_maker_only_entry else TAKER_FEE_RATE
    refund_fee = float(pos.get("notional_usd") or 0.0) * fee_rate_in
    fsm.state["wallet_balance_usd"] = round(float(fsm.state.get("wallet_balance_usd") or 0.0) + refund_fee, 4)
    fsm.state["fees_paid_usd"] = round(max(0.0, float(fsm.state.get("fees_paid_usd") or 0.0) - refund_fee), 4)
    fsm.save()


def cancel_crypto_open_entries_on_kill(ex: Any, *, venue: str = "binance") -> dict[str, Any]:
    """KILL Switch 激活时立即撤销全部未成交开仓挂单（严格保留 reduceOnly 保护性止损/止盈单）。"""
    open_list: list[Any] = []
    try:
        if hasattr(ex, "open_orders"):
            open_list = list(ex.open_orders() or [])
        elif hasattr(ex, "list_open_orders"):
            open_list = list(ex.list_open_orders() or [])
    except Exception:  # noqa: BLE001
        return {"venue": venue, "cancelled_count": 0, "cancelled_orders": [], "preserved_reduce_only": 0}

    cancelled: list[dict[str, str]] = []
    preserved = 0
    for ord_item in open_list:
        if isinstance(ord_item, dict):
            reduce_only = bool(ord_item.get("reduceOnly") or ord_item.get("reduce_only"))
            sym = str(ord_item.get("symbol") or "").strip().upper()
            oid = str(ord_item.get("orderId") or ord_item.get("order_id") or ord_item.get("id") or "").strip()
        else:
            reduce_only = bool(getattr(ord_item, "reduceOnly", False) or getattr(ord_item, "reduce_only", False))
            sym = str(getattr(ord_item, "symbol", "") or "").strip().upper()
            oid = str(getattr(ord_item, "orderId", None) or getattr(ord_item, "order_id", None) or getattr(ord_item, "id", "") or "").strip()
        if reduce_only:
            preserved += 1
            continue
        if not oid:
            continue
        try:
            cancel_venue_fn = getattr(ex, "cancel_order", None)
            cancel_simple_fn = getattr(ex, "cancel", None)
            if callable(cancel_venue_fn) and sym:
                cancel_venue_fn(sym, oid)
            elif callable(cancel_simple_fn):
                cancel_simple_fn(oid)
            else:
                continue
            cancelled.append({"symbol": sym, "order_id": oid})
        except Exception:  # noqa: BLE001
            continue
    return {
        "venue": venue,
        "cancelled_count": len(cancelled),
        "cancelled_orders": cancelled,
        "preserved_reduce_only": preserved,
    }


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
    """全自动波动率与置信度自适应逐仓杠杆引擎（自适应上限 30x · 全局硬顶 40x，并由 FSM 2.2x 强平安全垫兜底）。"""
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
    now: datetime | None = None,
) -> dict[str, Any]:
    """执行一轮完整的 Alpha-X 多周期特征抓取 -> 四体制路由 -> 状态机盯市与开平仓闭环。"""
    from quant_system.runtime_config import is_crypto_venue

    rt_cfg = load_runtime_config(runtime_config_path)
    crypto_strat = str(getattr(rt_cfg, "crypto_strategy_mode", "pure_math_cta") or "pure_math_cta").strip().lower()
    if (
        crypto_strat == "pure_math_cta"
        and not allow_live_execution
        and adapter is None
    ):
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
    if kill_active and allow_live_execution and ex.has_credentials():
        kill_cancel_res = cancel_crypto_open_entries_on_kill(ex, venue=vid)
        if kill_cancel_res["cancelled_count"] > 0:
            live_executions.append({"action": "KILL_CANCEL_OPEN_ENTRIES", **kill_cancel_res})
    if vault_sealed_blocked and str(rt_cfg.execution_mode).lower() == "live" and bool(rt_cfg.live_auto_trade_enabled):
        live_errors.append("安全金库处于加密封存态，已阻断实盘自动下单")

    live_armed = (
        bool(allow_live_execution)
        and (not kill_active)
        and (not vault_sealed_blocked)
        and str(rt_cfg.execution_mode).lower() == "live"
        and bool(rt_cfg.live_auto_trade_enabled)
        and (not bool(rt_cfg.dry_run_orders))
        and ex.has_credentials()
    )

    effective_live_cap: float | None = None
    if live_armed:
        live_cap_limit = float(rt_cfg.futures_live_capital_cap_usd)
        req_lev_check = int(leverage_override if leverage_override is not None else rt_cfg.futures_leverage)
        req_cap_check = min(cap, live_cap_limit) if live_cap_limit > 0.0 else max(1.0, cap)
        gate_res = CryptoLiveGate.check(
            kill_switch_path=eff_kill_path,
            requested_capital_usd=req_cap_check,
            live_capital_cap_usd=live_cap_limit,
            requested_leverage=req_lev_check,
            allow_high_leverage_sandbox=bool(rt_cfg.futures_allow_high_leverage_sandbox),
            margin_mode=str(getattr(rt_cfg, "futures_margin_mode", "ISOLATED")),
            min_paper_trades=0,
        )
        if not gate_res["passed"]:
            live_armed = False
            gate_msg = f"CryptoLiveGate 拦截实盘激活: {'; '.join(gate_res['reasons'])}"
            logger.warning(gate_msg)
            live_errors.append(gate_msg)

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
    eff_state_path = state_path or crypto_alpha_state_path(vid, mode="live" if live_armed else "paper")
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
            if sig.action in {"LONG", "SHORT"} and plan.maker_offset_bps > 3.0:
                if sig.action == "LONG":
                    widened_px = round(sig.entry_price * (1.0 - plan.maker_offset_bps / 10_000.0), 6)
                    if widened_px <= sig.stop_price < sig.entry_price:
                        widened_px = round(sig.stop_price + (sig.entry_price - sig.stop_price) * 0.25, 6)
                    if widened_px > sig.stop_price:
                        sig = replace(sig, maker_limit_price=widened_px)
                else:
                    widened_px = round(sig.entry_price * (1.0 + plan.maker_offset_bps / 10_000.0), 6)
                    if widened_px >= sig.stop_price > sig.entry_price:
                        widened_px = round(sig.stop_price - (sig.stop_price - sig.entry_price) * 0.25, 6)
                    if widened_px < sig.stop_price:
                        sig = replace(sig, maker_limit_price=widened_px)

            plan_dict = plan.to_dict()
            per_symbol_pulse[sym] = {**diag.to_dict(), "plan": plan_dict}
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
            })
            if sig.action in {"LONG", "SHORT"}:
                candidates.append((sig, feat.min_notional_usd))
        except Exception:  # noqa: BLE001
            continue

    # 先执行已有持仓的 8h 资金费结算/强平/止损/1.2R保本/2.2R追踪更新
    step_events = fsm.update_positions(marks, atr_pcts, funding_rates_pct=funding_rates_pct, now=ref_now)
    fsm.state["last_atr_pcts"] = {k: round(v, 4) for k, v in atr_pcts.items()}

    if live_armed:
        live_armed = sync_live_fsm_events(
            ex,
            step_events,
            live_armed=live_armed,
            vault=vault,
            live_executions=live_executions,
            live_errors=live_errors,
        )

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
    if not kill_active:
        cur_eq_for_risk = float(fsm.state.get("equity_usd") or cap or 10_000.0)
        if prof == "micro_challenge":
            # 仅 <$500 极小本金保留 4.5% 单笔冲刺风险；大本金自动阶梯收敛防单笔止损失血过大
            max_risk = 4.5 if cur_eq_for_risk < 500.0 else (3.0 if cur_eq_for_risk < 1000.0 else 2.2)
        else:
            max_risk = min(2.5, max(0.5, float(rt_cfg.futures_max_risk_per_trade_pct or 1.5)))
        for sig, min_not in candidates:
            if kill_active:
                break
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
                cur_vst = vault.status()
                if cur_vst.get("enrolled") and cur_vst.get("sealed"):
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(f"open {sig.symbol}: 安全金库处于加密封存态，禁止实盘下单")
                    live_armed = False
                    continue

                # 接入七道合约风控锁（FuturesRiskGuard）：强平缓冲 >=2.2x、5% 单日回撤熔断、极端资金费率拦截
                init_eq = max(1.0, float(fsm.state.get("initial_capital_usd") or 100.0))
                peak_eq = max(init_eq, float(fsm.state.get("peak_equity_usd") or init_eq))
                cur_eq = float(fsm.state.get("equity_usd") or init_eq)
                cur_avail = max(
                    0.0,
                    float(fsm.state.get("available_balance_usd") or 0.0)
                    + float(pos.get("isolated_margin_usd") or 0.0),
                )
                guard_chk = fsm.guard.evaluate_entry(
                    symbol=str(pos["symbol"]),
                    side=str(pos["side"]),
                    entry_price=float(pos["entry_price"]),
                    stop_price=float(pos["initial_stop_price"]),
                    requested_leverage=int(pos["leverage"]),
                    margin_mode="ISOLATED",
                    equity_usd=cur_eq,
                    available_balance_usd=cur_avail,
                    daily_pnl_usd=min(0.0, cur_eq - peak_eq),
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

                _ORDER_VELOCITY_BREAKER.kill_switch_path = eff_kill_path
                _ORDER_VELOCITY_BREAKER.audit_chain = TamperEvidentAuditChain(
                    eff_kill_path.parent / "security_audit_chain.jsonl"
                )
                ref_mid = float(marks.get(str(pos["symbol"])) or pos["entry_price"])
                ok_vel, vel_reason = _ORDER_VELOCITY_BREAKER.check_and_record_order(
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

                client_intent_id = f"ax-{vid}-{int(ref_now.timestamp() * 1000)}-{pos['symbol']}-{pos['side']}-{uuid.uuid4().hex[:6]}"
                _ORDER_VELOCITY_BREAKER.audit_chain.record(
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
                    ord_ack = ex.place_maker_protected_entry(
                        symbol=str(pos["symbol"]),
                        side=str(pos["side"]),
                        quantity=float(pos["quantity"]),
                        leverage=int(pos["leverage"]),
                        limit_price=float(pos["entry_price"]),
                        stop_price=float(pos["initial_stop_price"]),
                        take_profit_price=float(pos["take_profit_price"]) if float(pos.get("take_profit_price") or 0) > 0 else None,
                    )
                    pos["live_order_synced"] = True
                    live_executions.append({
                        "action": "OPEN_PROTECTED",
                        "client_intent_id": client_intent_id,
                        "symbol": pos["symbol"],
                        "ack": ord_ack,
                    })
                except Exception as l_err:  # noqa: BLE001
                    # 超时/异常安全对账：回滚本地状态前先核查交易所是否已实际成交裸仓，若有则立即紧急全平！
                    sym_check = str(pos["symbol"]).strip().upper()
                    orphan_opened = False
                    try:
                        chk_acct = ex.account_summary()
                        if isinstance(chk_acct, dict):
                            for rpos in chk_acct.get("positions") or []:
                                if not isinstance(rpos, dict):
                                    continue
                                r_sym = str(rpos.get("symbol") or "").strip().upper()
                                r_qty = abs(float(rpos.get("quantity") or rpos.get("size") or 0.0))
                                if r_sym == sym_check and r_qty > 1e-9:
                                    orphan_opened = True
                                    break
                    except Exception as chk_err:  # noqa: BLE001
                        live_errors.append(f"reconcile {sym_check}: {type(chk_err).__name__}: {chk_err}")

                    if orphan_opened:
                        warn_txt = (
                            f"open {sym_check} 报异常但检测到交易所已产生真实持仓，立即触发紧急全平保护: "
                            f"{type(l_err).__name__}: {l_err}"
                        )
                        logger.warning(warn_txt)
                        live_errors.append(warn_txt)
                        try:
                            emg_ack = ex.flatten_position(sym_check)
                            live_executions.append({"action": "EMERGENCY_FLATTEN", "symbol": sym_check, "ack": emg_ack})
                            step_events.append({
                                "event": "EMERGENCY_FLATTEN_ON_TIMEOUT",
                                "level": "WARNING",
                                "symbol": sym_check,
                                "reason": f"{type(l_err).__name__}: {l_err}",
                            })
                            _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                        except Exception as emg_err:  # noqa: BLE001
                            crit_txt = f"emergency_flatten {sym_check} 失败，保留本地持仓以便持续追踪: {type(emg_err).__name__}: {emg_err}"
                            logger.error(crit_txt)
                            live_errors.append(crit_txt)
                            step_events.append({
                                "event": "ORPHAN_POSITION_WARNING",
                                "level": "WARNING",
                                "symbol": sym_check,
                                "reason": crit_txt,
                            })
                            pos["unprotected_warning"] = True
                            fsm.save()
                            opened.append(pos)
                        continue

                    # 确认交易所无残留成交仓位后安全回滚本地虚拟仓位
                    _rollback_opened_position(fsm, sig.symbol, pos, rt_cfg)
                    live_errors.append(f"open {sig.symbol}: {type(l_err).__name__}: {l_err}")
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


def run_crypto_paper_daemon(
    *,
    venue_id: str | None = None,
    capital_usd: float | None = None,
    risk_profile: str | None = None,
    interval_seconds: int = 30,
    once: bool = False,
    allow_live_execution: bool = False,
) -> int:
    """7×24 独立运行加密 Alpha-X 连续模拟进化引擎（支持网页切换交易所自动热重载与 1s WS 快通道）。"""
    from quant_system.engine.runner import _acquire_single_instance_lock, _release_single_instance_lock

    pinned_venue = str(venue_id).strip().lower() if venue_id else None
    pinned_capital = float(capital_usd) if capital_usd is not None else None
    pinned_profile = str(risk_profile).strip().lower() if risk_profile else None
    while True:
        from quant_system.runtime_config import is_crypto_venue

        rt_cfg = load_runtime_config()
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
        try:
            while True:
                try:
                    res = run_alpha_x_cycle(
                        venue_id=vid,
                        capital_usd=eff_cap,
                        risk_profile=eff_prof,
                        allow_live_execution=allow_live_execution,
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
                kill_cancelled_this_wait = False
                for sec_i in range(max(10, int(interval_seconds))):
                    time.sleep(1.0)
                    if allow_live_execution and (not kill_cancelled_this_wait) and KILL_SWITCH_PATH.exists():
                        try:
                            ex_k = get_omni_adapter(vid, timeout=float(rt_cfg.api_timeout_seconds))
                            if ex_k.has_credentials():
                                cancel_crypto_open_entries_on_kill(ex_k, venue=vid)
                        except Exception:  # noqa: BLE001
                            pass
                        kill_cancelled_this_wait = True
                    if pinned_venue is None and (sec_i + 1) % 3 == 0:
                        try:
                            latest_cfg = load_runtime_config()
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
                        )
                        if fast_res["events"]:
                            print(f"[WS 1s 快通道触发] {fast_res['events']}", flush=True)
                    except Exception:  # noqa: BLE001
                        pass
                if reload_venue:
                    break
        finally:
            # 热切换保留单例健康长连接供后台伴生/再次切回复用，避免断连竞态
            _release_single_instance_lock(lock_fh)
        if not reload_venue:
            return 0
