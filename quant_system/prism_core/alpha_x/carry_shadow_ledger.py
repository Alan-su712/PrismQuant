"""期现对冲 Carry（现货多头 + 永续空头）零下单影子账本（Phase 2 · 物理隔离于 Alpha-X 冠军账本）。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Mapping

from quant_system.io_utils import FileLock, atomic_write_json, safe_read_json
from quant_system.paths import ALPHA_X_CARRY_SHADOW_PATH

# 资金效率系数：现货 1.0x 现金 + 永续 2x 逐仓保证金 0.5x = 1.5x 总资本占用
DEFAULT_CAPITAL_MULTIPLIER = 1.5
# VIP0 双边 Maker 默认成本：现货 10bps + 永续 2bps，开平共 24bps
DEFAULT_ROUNDTRIP_COST_BPS = 24.0


def _default_carry_state(initial_capital_usd: float = 10_000.0, now_iso: str = "") -> dict[str, Any]:
    cap = round(max(100.0, float(initial_capital_usd)), 2)
    return {
        "schema_version": 1,
        "shadow_only": True,
        "initial_capital_usd": cap,
        "cash_usd": cap,
        "equity_usd": cap,
        "funding_earned_usd": 0.0,
        "fees_paid_usd": 0.0,
        "basis_pnl_usd": 0.0,
        "realized_pnl_usd": 0.0,
        "max_basis_drawdown_usd": 0.0,
        "positions": {},
        "closed_positions": [],
        "cycles": 0,
        "started_utc": now_iso,
        "updated_utc": now_iso,
    }


def load_carry_shadow_state(
    path: Path | None = None,
    *,
    initial_capital_usd: float = 10_000.0,
) -> dict[str, Any]:
    target = Path(path or ALPHA_X_CARRY_SHADOW_PATH)
    raw = safe_read_json(target, default=None)
    if isinstance(raw, dict) and "cash_usd" in raw:
        raw.setdefault("shadow_only", True)
        raw.setdefault("positions", {})
        raw.setdefault("closed_positions", [])
        return raw
    return _default_carry_state(initial_capital_usd=initial_capital_usd)


def compute_carry_net_apy_pct(
    *,
    funding_rate_dec: float,
    funding_interval_sec: int = 28_800,
    holding_days: float = 14.0,
    roundtrip_cost_bps: float = DEFAULT_ROUNDTRIP_COST_BPS,
    capital_multiplier: float = DEFAULT_CAPITAL_MULTIPLIER,
) -> dict[str, float]:
    """考虑真实资金费周期、双边 VIP0 摩擦与 1.5x 资本占用后的期现套息净年化收益率。"""
    iv = int(funding_interval_sec) if int(funding_interval_sec or 0) in {3600, 7200, 14400, 28800} else 28_800
    slots_per_day = 86_400.0 / float(iv)
    gross_apy_notional_pct = float(funding_rate_dec) * slots_per_day * 365.0 * 100.0
    amortized_fee_apy_pct = (float(roundtrip_cost_bps) / 100.0) * (365.0 / max(1.0, float(holding_days)))
    cap_mult = max(1.0, float(capital_multiplier))
    net_apy_on_capital_pct = (gross_apy_notional_pct - amortized_fee_apy_pct) / cap_mult
    return {
        "funding_interval_sec": float(iv),
        "gross_apy_notional_pct": round(gross_apy_notional_pct, 2),
        "amortized_fee_apy_pct": round(amortized_fee_apy_pct, 2),
        "net_apy_on_capital_pct": round(net_apy_on_capital_pct, 2),
    }


def step_carry_shadow_ledger(
    market_snapshots: Mapping[str, Mapping[str, Any]],
    *,
    state_path: Path | None = ALPHA_X_CARRY_SHADOW_PATH,
    initial_capital_usd: float = 10_000.0,
    risk_free_apy_pct: float = 4.5,
    safety_margin_pct: float = 2.5,
    max_open_pairs: int = 3,
    per_pair_capital_pct: float = 0.20,
    roundtrip_cost_bps: float = DEFAULT_ROUNDTRIP_COST_BPS,
    capital_multiplier: float = DEFAULT_CAPITAL_MULTIPLIER,
    persist: bool = True,
    now: datetime | None = None,
    commit_guard: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """推进一轮期现 Carry 影子账本（只记账、不发任何交易所订单）。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    ts_iso = ref_now.isoformat(timespec="seconds")
    now_epoch = int(ref_now.timestamp())
    target = Path(state_path or ALPHA_X_CARRY_SHADOW_PATH)
    target.parent.mkdir(parents=True, exist_ok=True)
    hurdle_apy = float(risk_free_apy_pct) + float(safety_margin_pct)

    lock_ctx = FileLock(target.with_suffix(".lock")) if persist else None
    if lock_ctx is not None:
        lock_ctx.__enter__()
    try:
        state = load_carry_shadow_state(target, initial_capital_usd=initial_capital_usd)
        if not state.get("started_utc"):
            state["started_utc"] = ts_iso
        positions: dict[str, dict[str, Any]] = dict(state.get("positions") or {})
        events: list[dict[str, Any]] = []

        # 1) 演进在手期现影子仓位：按真实周期收付资金费 + 实时盯市基差 + 负费率自动退场
        for sym in list(positions.keys()):
            pos = positions[sym]
            snap = market_snapshots.get(sym)
            if not isinstance(snap, Mapping):
                continue
            spot_px = float(snap.get("spot_price") or snap.get("mark_price") or 0.0)
            perp_px = float(snap.get("perp_price") or snap.get("mark_price") or spot_px)
            if spot_px <= 0.0 or perp_px <= 0.0:
                continue
            fr_dec = float(snap.get("funding_rate") or 0.0)
            raw_iv = int(snap.get("funding_interval_sec") or pos.get("funding_interval_sec") or 28_800)
            iv_sec = raw_iv if raw_iv in {3600, 7200, 14400, 28800} else 28_800
            old_iv = int(pos.get("funding_interval_sec") or 28_800)
            cur_slot = now_epoch // iv_sec
            prev_slot = int(pos.get("last_funding_slot") or cur_slot)
            if iv_sec != old_iv:
                anchor = int(pos.get("last_funding_ts") or (prev_slot * old_iv))
                prev_slot = anchor // iv_sec
                pos["funding_interval_sec"] = iv_sec
                pos["last_funding_slot"] = prev_slot

            qty = float(pos["qty"])
            if cur_slot > prev_slot:
                max_slots = max(3, min(12, int(28_800 // iv_sec) * 3))
                slots = min(max_slots, cur_slot - prev_slot)
                f_cash = qty * perp_px * fr_dec * slots  # 空永续：正费率收钱，负费率付钱
                pos["funding_earned_usd"] = round(float(pos.get("funding_earned_usd") or 0.0) + f_cash, 4)
                pos["last_funding_slot"] = cur_slot
                pos["last_funding_ts"] = cur_slot * iv_sec
                state["cash_usd"] = round(float(state["cash_usd"]) + f_cash, 4)
                state["funding_earned_usd"] = round(float(state.get("funding_earned_usd") or 0.0) + f_cash, 4)
                state["realized_pnl_usd"] = round(float(state.get("realized_pnl_usd") or 0.0) + f_cash, 4)
                events.append({"event": "CARRY_FUNDING", "symbol": sym, "funding_usd": round(f_cash, 4), "slots": slots})

            # 盯市基差损益：现货多头(spot - entry_spot) + 永续空头(entry_perp - perp)
            basis_pnl = qty * ((spot_px - float(pos["entry_spot"])) + (float(pos["entry_perp"]) - perp_px))
            cur_basis_bps = ((perp_px - spot_px) / spot_px) * 10_000.0
            pos["spot_price"] = round(spot_px, 6)
            pos["perp_price"] = round(perp_px, 6)
            pos["basis_bps"] = round(cur_basis_bps, 2)
            pos["basis_pnl_usd"] = round(basis_pnl, 4)
            if basis_pnl < float(state.get("max_basis_drawdown_usd") or 0.0):
                state["max_basis_drawdown_usd"] = round(basis_pnl, 4)

            # 连续负费率保护退场（连 2 轮负费率且当前年化 < 0）
            neg_streak = int(pos.get("neg_funding_streak") or 0)
            neg_streak = (neg_streak + 1) if fr_dec < 0.0 else 0
            pos["neg_funding_streak"] = neg_streak
            if neg_streak >= 2:
                exit_fee = (qty * perp_px) * (float(roundtrip_cost_bps) * 0.5 * 1e-4)
                net_close = basis_pnl - exit_fee
                locked_cap = float(pos["capital_locked_usd"])
                state["cash_usd"] = round(float(state["cash_usd"]) + locked_cap + net_close, 4)
                state["fees_paid_usd"] = round(float(state.get("fees_paid_usd") or 0.0) + exit_fee, 4)
                state["realized_pnl_usd"] = round(float(state.get("realized_pnl_usd") or 0.0) + net_close, 4)
                closed_rec = {
                    **pos,
                    "closed_utc": ts_iso,
                    "exit_fee_usd": round(exit_fee, 4),
                    "total_pnl_usd": round(float(pos.get("funding_earned_usd") or 0.0) + net_close - float(pos.get("entry_fee_usd") or 0.0), 4),
                    "reason": "NEGATIVE_FUNDING_EXIT",
                }
                closed_list = list(state.get("closed_positions") or [])
                closed_list.append(closed_rec)
                state["closed_positions"] = closed_list[-120:]
                del positions[sym]
                events.append({"event": "CARRY_SHADOW_CLOSE", "symbol": sym, "reason": "NEGATIVE_FUNDING_EXIT"})

        # 2) 扫描新机会：仅对净年化严格跑赢 RF + 安全垫的标的建立 1:1 影子期现仓位
        init_cap = max(100.0, float(state.get("initial_capital_usd") or initial_capital_usd))
        per_cap = round(init_cap * max(0.05, min(0.35, float(per_pair_capital_pct))), 2)
        cands: list[tuple[float, str, Mapping[str, Any], dict[str, float]]] = []
        for sym, snap in market_snapshots.items():
            su = str(sym).strip().upper()
            if not su or su in positions or not isinstance(snap, Mapping):
                continue
            spot_px = float(snap.get("spot_price") or snap.get("mark_price") or 0.0)
            perp_px = float(snap.get("perp_price") or snap.get("mark_price") or spot_px)
            fr_dec = float(snap.get("funding_rate") or 0.0)
            if spot_px <= 0.0 or perp_px <= 0.0 or fr_dec <= 0.0:
                continue
            iv_sec = int(snap.get("funding_interval_sec") or 28_800)
            apy = compute_carry_net_apy_pct(
                funding_rate_dec=fr_dec,
                funding_interval_sec=iv_sec,
                roundtrip_cost_bps=roundtrip_cost_bps,
                capital_multiplier=capital_multiplier,
            )
            if apy["net_apy_on_capital_pct"] >= hurdle_apy:
                cands.append((apy["net_apy_on_capital_pct"], su, snap, apy))
        cands.sort(key=lambda x: -x[0])

        for net_apy, su, snap, apy in cands:
            if len(positions) >= int(max_open_pairs):
                break
            cash_now = float(state.get("cash_usd") or 0.0)
            alloc_cap = min(per_cap, cash_now * 0.95)
            if alloc_cap < 50.0:
                break
            spot_px = float(snap.get("spot_price") or snap.get("mark_price"))
            perp_px = float(snap.get("perp_price") or snap.get("mark_price") or spot_px)
            notional = alloc_cap / max(1.0, float(capital_multiplier))
            qty = notional / spot_px
            entry_fee = notional * (float(roundtrip_cost_bps) * 0.5 * 1e-4)
            iv_sec = int(apy["funding_interval_sec"])
            state["cash_usd"] = round(cash_now - alloc_cap - entry_fee, 4)
            state["fees_paid_usd"] = round(float(state.get("fees_paid_usd") or 0.0) + entry_fee, 4)
            state["realized_pnl_usd"] = round(float(state.get("realized_pnl_usd") or 0.0) - entry_fee, 4)
            positions[su] = {
                "symbol": su,
                "qty": round(qty, 8),
                "notional_usd": round(notional, 2),
                "capital_locked_usd": round(alloc_cap, 2),
                "entry_spot": round(spot_px, 6),
                "entry_perp": round(perp_px, 6),
                "spot_price": round(spot_px, 6),
                "perp_price": round(perp_px, 6),
                "basis_bps": round(((perp_px - spot_px) / spot_px) * 10_000.0, 2),
                "basis_pnl_usd": 0.0,
                "entry_fee_usd": round(entry_fee, 4),
                "funding_earned_usd": 0.0,
                "funding_interval_sec": iv_sec,
                "last_funding_slot": now_epoch // iv_sec,
                "last_funding_ts": now_epoch,
                "expected_net_apy_pct": net_apy,
                "neg_funding_streak": 0,
                "opened_utc": ts_iso,
            }
            events.append({"event": "CARRY_SHADOW_OPEN", "symbol": su, "net_apy_pct": net_apy, "capital_locked_usd": round(alloc_cap, 2)})

        locked_total = sum(float(p["capital_locked_usd"]) for p in positions.values())
        basis_total = sum(float(p.get("basis_pnl_usd") or 0.0) for p in positions.values())
        state["positions"] = positions
        state["basis_pnl_usd"] = round(basis_total, 4)
        state["equity_usd"] = round(float(state["cash_usd"]) + locked_total + basis_total, 4)
        state["cycles"] = int(state.get("cycles") or 0) + 1
        state["updated_utc"] = ts_iso
        state["risk_free_hurdle_apy_pct"] = round(hurdle_apy, 2)

        if persist:
            atomic_write_json(target, state, before_replace=commit_guard)

        return {
            "ok": True,
            "shadow_only": True,
            "open_pairs_count": len(positions),
            "equity_usd": state["equity_usd"],
            "funding_earned_usd": state["funding_earned_usd"],
            "fees_paid_usd": state["fees_paid_usd"],
            "basis_pnl_usd": state["basis_pnl_usd"],
            "max_basis_drawdown_usd": state["max_basis_drawdown_usd"],
            "events": events,
            "state": state,
        }
    finally:
        if lock_ctx is not None:
            lock_ctx.__exit__(None, None, None)


def score_carry_opportunities(
    market_snapshots: Mapping[str, Mapping[str, Any]],
    *,
    holding_days: float = 14.0,
    roundtrip_cost_bps: float = DEFAULT_ROUNDTRIP_COST_BPS,
    capital_multiplier: float = DEFAULT_CAPITAL_MULTIPLIER,
    risk_free_apy_pct: float = 4.5,
    safety_margin_pct: float = 2.5,
) -> list[dict[str, Any]]:
    """按真实资金费率周期、VIP0 双边成本与 1.5x 资本占用对期现 Carry 标的做净年化与回本天数排序。"""
    hurdle_apy = float(risk_free_apy_pct) + float(safety_margin_pct)
    rt_bps = max(0.0, float(roundtrip_cost_bps))
    rows: list[dict[str, Any]] = []
    for sym, snap in market_snapshots.items():
        su = str(sym or "").strip().upper()
        if not su or not isinstance(snap, Mapping):
            continue
        spot_px = float(snap.get("spot_price") or snap.get("mark_price") or 0.0)
        perp_px = float(snap.get("perp_price") or snap.get("mark_price") or spot_px)
        if spot_px <= 0.0 or perp_px <= 0.0:
            continue
        fr_dec = float(snap.get("funding_rate") or 0.0)
        raw_iv = int(snap.get("funding_interval_sec") or 28_800)
        iv_sec = raw_iv if raw_iv in {3600, 7200, 14400, 28800} else 28_800
        apy = compute_carry_net_apy_pct(
            funding_rate_dec=fr_dec,
            funding_interval_sec=iv_sec,
            holding_days=holding_days,
            roundtrip_cost_bps=rt_bps,
            capital_multiplier=capital_multiplier,
        )
        slots_per_day = 86_400.0 / float(iv_sec)
        daily_funding_bps = fr_dec * slots_per_day * 10_000.0
        breakeven_days: float | None = (
            round(rt_bps / daily_funding_bps, 2) if daily_funding_bps > 1e-9 else None
        )
        basis_bps = ((perp_px - spot_px) / spot_px) * 10_000.0
        eligible = fr_dec > 0.0 and apy["net_apy_on_capital_pct"] >= hurdle_apy
        rows.append(
            {
                "symbol": su,
                "spot_price": round(spot_px, 6),
                "perp_price": round(perp_px, 6),
                "basis_bps": round(basis_bps, 2),
                "funding_rate_dec": round(fr_dec, 8),
                "funding_interval_sec": iv_sec,
                "daily_funding_bps": round(daily_funding_bps, 3),
                "gross_apy_notional_pct": apy["gross_apy_notional_pct"],
                "amortized_fee_apy_pct": apy["amortized_fee_apy_pct"],
                "net_apy_on_capital_pct": apy["net_apy_on_capital_pct"],
                "breakeven_days": breakeven_days,
                "hurdle_apy_pct": round(hurdle_apy, 2),
                "eligible": eligible,
            }
        )
    rows.sort(
        key=lambda r: (
            -float(r["net_apy_on_capital_pct"]),
            float(r["breakeven_days"]) if r["breakeven_days"] is not None else float("inf"),
            str(r["symbol"]),
        )
    )
    return rows


def build_carry_health_report(state: Mapping[str, Any]) -> dict[str, Any]:
    """输出期现 Carry 影子账本健康诊断报告（净资金费、基差回撤、资本利用率与单仓状态）。"""
    init_cap = max(100.0, float(state.get("initial_capital_usd") or 10_000.0))
    equity = float(state.get("equity_usd") or init_cap)
    cash = float(state.get("cash_usd") or equity)
    funding_earned = float(state.get("funding_earned_usd") or 0.0)
    fees_paid = float(state.get("fees_paid_usd") or 0.0)
    net_funding = funding_earned - fees_paid
    basis_pnl = float(state.get("basis_pnl_usd") or 0.0)
    realized_pnl = float(state.get("realized_pnl_usd") or 0.0)
    max_basis_dd = float(state.get("max_basis_drawdown_usd") or 0.0)
    positions = state.get("positions") if isinstance(state.get("positions"), Mapping) else {}
    closed = state.get("closed_positions") if isinstance(state.get("closed_positions"), list) else []

    locked_total = 0.0
    pos_health: list[dict[str, Any]] = []
    any_warning = False
    for sym, pos in positions.items():
        if not isinstance(pos, Mapping):
            continue
        locked = max(0.0, float(pos.get("capital_locked_usd") or 0.0))
        locked_total += locked
        neg_streak = int(pos.get("neg_funding_streak") or 0)
        b_bps = float(pos.get("basis_bps") or 0.0)
        b_pnl = float(pos.get("basis_pnl_usd") or 0.0)
        if neg_streak >= 1:
            p_status = "WATCH_NEG_FUNDING"
            any_warning = True
        elif abs(b_bps) >= 60.0 or b_pnl < -locked * 0.015:
            p_status = "WATCH_BASIS_DRIFT"
            any_warning = True
        else:
            p_status = "HEALTHY"
        pos_health.append(
            {
                "symbol": str(sym).upper(),
                "capital_locked_usd": round(locked, 2),
                "funding_earned_usd": round(float(pos.get("funding_earned_usd") or 0.0), 4),
                "basis_bps": round(b_bps, 2),
                "basis_pnl_usd": round(b_pnl, 4),
                "expected_net_apy_pct": round(float(pos.get("expected_net_apy_pct") or 0.0), 2),
                "neg_funding_streak": neg_streak,
                "status": p_status,
            }
        )

    util_pct = (locked_total / max(equity, 1.0)) * 100.0
    total_ret_pct = ((equity - init_cap) / init_cap) * 100.0
    if not pos_health and not closed:
        health_grade = "IDLE"
    elif any_warning or max_basis_dd < -init_cap * 0.02:
        health_grade = "DEGRADED"
    else:
        health_grade = "HEALTHY"

    return {
        "shadow_only": bool(state.get("shadow_only", True)),
        "health_grade": health_grade,
        "cycles": int(state.get("cycles") or 0),
        "initial_capital_usd": round(init_cap, 2),
        "equity_usd": round(equity, 4),
        "cash_usd": round(cash, 4),
        "capital_locked_usd": round(locked_total, 2),
        "capital_utilization_pct": round(util_pct, 2),
        "funding_earned_usd": round(funding_earned, 4),
        "fees_paid_usd": round(fees_paid, 4),
        "net_funding_usd": round(net_funding, 4),
        "basis_pnl_usd": round(basis_pnl, 4),
        "realized_pnl_usd": round(realized_pnl, 4),
        "total_return_pct": round(total_ret_pct, 4),
        "max_basis_drawdown_usd": round(max_basis_dd, 4),
        "open_pairs_count": len(pos_health),
        "closed_pairs_count": len(closed),
        "active_positions_health": pos_health,
        "updated_utc": str(state.get("updated_utc") or ""),
    }
