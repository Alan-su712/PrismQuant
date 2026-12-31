"""美股 + 加密双域模拟盘 Paper-vs-Backtest 漂移监控审计器（Phase V · L2 Research OS）。

设计铁律：
1. L2 纯研究审计层：仅模块级导入标准库、根级 paths/io_utils 与同层 research_os 模块；
   复用 Alpha-X 费用漂移审计器时严格采用函数内 lazy import，确保 0 架构倒流；
2. 零伪造诚实原则：冷启动无成交或持仓为 0 时诚实标注 `WARMING_UP`，绝不伪造 0% 完美对齐；
3. 轻量化只读载荷：`paper_only=True`，严禁在返回字典中携带 `equity_curve` / `trades` / `closed_trades`
   或任何重型时间序列数组。
"""

from __future__ import annotations

import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import RUNTIME
from quant_system.research_os.data_warehouse import (
    DEFAULT_WAREHOUSE_PATH,
    load_rich_bars_many,
    warehouse_connection,
)
from quant_system.research_os.institutional_portfolio_engine import (
    SAFE_HAVEN_SYMBOLS,
    compute_live_allweather_hrp_target_weights,
)

LIVE_GATE_TARGET_DAYS: int = 90
TRADFI_MIN_WAREHOUSE_BARS: int = 65
_SAFE_HAVEN_SET: frozenset[str] = frozenset(str(s).upper() for s in SAFE_HAVEN_SYMBOLS)
_STATUS_SEVERITY: dict[str, int] = {
    "WARMING_UP": 0,
    "ALIGNED": 1,
    "WATCH": 2,
    "DRIFT_ALERT": 3,
}


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return default
    return fv if math.isfinite(fv) else default


def _parse_utc(raw: Any) -> datetime | None:
    if isinstance(raw, datetime):
        dt_v = raw if raw.tzinfo is not None else raw.replace(tzinfo=timezone.utc)
        return dt_v.astimezone(timezone.utc)
    if isinstance(raw, (int, float)) and math.isfinite(float(raw)):
        tv = float(raw)
        sec = tv / 1000.0 if tv > 1e11 else tv
        if sec > 0:
            try:
                return datetime.fromtimestamp(sec, tz=timezone.utc)
            except (OverflowError, OSError, ValueError):
                return None
        return None
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt_v = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt_v.tzinfo is None:
            dt_v = dt_v.replace(tzinfo=timezone.utc)
        return dt_v.astimezone(timezone.utc)
    except ValueError:
        if len(text) >= 10:
            try:
                dt_v = datetime.fromisoformat(text[:10]).replace(tzinfo=timezone.utc)
                return dt_v
            except ValueError:
                return None
        return None


def _extract_date_key(raw: Any) -> str | None:
    dt_v = _parse_utc(raw)
    if dt_v is not None:
        return dt_v.strftime("%Y-%m-%d")
    text = str(raw or "").strip()
    if len(text) >= 10 and text[4:5] == "-" and text[7:8] == "-":
        return text[:10]
    return None


def _has_tradfi_ledger_activity(doc: Any) -> bool:
    if not isinstance(doc, Mapping) or not doc:
        return False
    pos = doc.get("positions")
    if isinstance(pos, Mapping) and any(
        abs(_safe_float(v.get("quantity", v.get("qty", v.get("shares", 0.0))))) > 1e-9
        or abs(_safe_float(v.get("market_value", v.get("weight", 0.0)))) > 1e-9
        for v in pos.values()
        if isinstance(v, Mapping)
    ):
        return True
    if isinstance(pos, list) and len(pos) > 0:
        return True
    for k in ("trades", "fills", "equity_curve"):
        val = doc.get(k)
        if isinstance(val, list) and len(val) > 0:
            return True
    daily_eq = doc.get("daily_equity")
    if isinstance(daily_eq, Mapping) and len(daily_eq) > 0:
        return True
    return False


def _load_tradfi_1d_panel(
    db_path: Path,
    *,
    extra_symbols: set[str] | None = None,
    min_bars: int = TRADFI_MIN_WAREHOUSE_BARS,
    limit: int = 360,
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, float]]:
    """从本地 DuckDB 只读加载具备 >= min_bars 根日线的美股面板及最新收盘价映射。"""
    if not db_path.is_file():
        return {}, {}
    eligible_syms: list[str] = []
    try:
        with warehouse_connection(db_path) as con:
            rows = con.execute(
                """
                SELECT symbol, COUNT(*) AS n_bars
                FROM rich_bars
                WHERE market = 'tradfi' AND interval = '1d'
                GROUP BY symbol
                HAVING COUNT(*) >= ?
                ORDER BY n_bars DESC, symbol ASC
                LIMIT 60
                """,
                [int(min_bars)],
            ).fetchall()
            eligible_syms = [str(r[0]).strip().upper() for r in rows if r and str(r[0]).strip()]
    except Exception:  # noqa: BLE001
        return {}, {}

    if extra_symbols:
        for s in sorted(extra_symbols):
            su = str(s).strip().upper()
            if su and su not in eligible_syms:
                eligible_syms.append(su)

    if len(eligible_syms) < 2:
        return {}, {}

    try:
        raw_panel = load_rich_bars_many("tradfi", eligible_syms, interval="1d", limit=limit, db_path=db_path)
    except Exception:  # noqa: BLE001
        return {}, {}

    panel: dict[str, list[dict[str, Any]]] = {}
    latest_closes: dict[str, float] = {}
    for sym, bars in raw_panel.items():
        if not isinstance(bars, list):
            continue
        if bars:
            last_c = _safe_float(bars[-1].get("c", bars[-1].get("close")), 0.0)
            if last_c > 0.0:
                latest_closes[sym] = last_c
        if len(bars) >= int(min_bars):
            panel[sym] = bars
    return panel, latest_closes


def _estimate_tradfi_paper_days(
    ledger: Mapping[str, Any],
    status_doc: Mapping[str, Any],
    ref_now: datetime,
) -> int:
    date_keys: set[str] = set()
    earliest_dt: datetime | None = None

    daily_eq = ledger.get("daily_equity")
    if isinstance(daily_eq, Mapping):
        for k in daily_eq.keys():
            dk = _extract_date_key(k)
            if dk:
                date_keys.add(dk)
            dt_v = _parse_utc(k)
            if dt_v is not None and (earliest_dt is None or dt_v < earliest_dt):
                earliest_dt = dt_v

    eq_curve = ledger.get("equity_curve")
    if isinstance(eq_curve, list):
        for pt in eq_curve:
            if isinstance(pt, Mapping):
                raw_t = pt.get("t", pt.get("ts", pt.get("date", pt.get("timestamp", pt.get("time")))))
            else:
                raw_t = pt
            dk = _extract_date_key(raw_t)
            if dk:
                date_keys.add(dk)
            dt_v = _parse_utc(raw_t)
            if dt_v is not None and (earliest_dt is None or dt_v < earliest_dt):
                earliest_dt = dt_v

    for tr_key in ("trades", "fills"):
        tr_list = ledger.get(tr_key)
        if isinstance(tr_list, list):
            for tr in tr_list:
                if not isinstance(tr, Mapping):
                    continue
                raw_t = tr.get("timestamp", tr.get("time", tr.get("filled_at", tr.get("date", tr.get("ts")))))
                dk = _extract_date_key(raw_t)
                if dk:
                    date_keys.add(dk)
                dt_v = _parse_utc(raw_t)
                if dt_v is not None and (earliest_dt is None or dt_v < earliest_dt):
                    earliest_dt = dt_v

    pos_raw = ledger.get("positions")
    if isinstance(pos_raw, Mapping):
        for p in pos_raw.values():
            if isinstance(p, Mapping):
                dt_v = _parse_utc(p.get("entry_time", p.get("opened_at", p.get("opened_utc"))))
                if dt_v is not None and (earliest_dt is None or dt_v < earliest_dt):
                    earliest_dt = dt_v
                    date_keys.add(dt_v.strftime("%Y-%m-%d"))

    span_days = 0
    if earliest_dt is not None and earliest_dt <= ref_now:
        span_days = max(1, (ref_now.date() - earliest_dt.date()).days + 1)

    explicit_days = int(_safe_float(status_doc.get("paper_days"), 0.0))
    return max(len(date_keys), span_days, explicit_days)


def _estimate_crypto_paper_days(state: Mapping[str, Any], ref_now: datetime) -> int:
    date_keys: set[str] = set()
    earliest_dt: datetime | None = None

    started_dt = _parse_utc(state.get("started_utc"))
    if started_dt is not None:
        earliest_dt = started_dt
        date_keys.add(started_dt.strftime("%Y-%m-%d"))

    eq_curve = state.get("equity_curve")
    if isinstance(eq_curve, list):
        for pt in eq_curve:
            raw_t = pt.get("t", pt.get("ts", pt.get("timestamp"))) if isinstance(pt, Mapping) else None
            dk = _extract_date_key(raw_t)
            if dk:
                date_keys.add(dk)
            dt_v = _parse_utc(raw_t)
            if dt_v is not None and (earliest_dt is None or dt_v < earliest_dt):
                earliest_dt = dt_v

    closed = state.get("closed_trades")
    if isinstance(closed, list):
        for tr in closed:
            if not isinstance(tr, Mapping):
                continue
            dt_v = _parse_utc(tr.get("closed_utc", tr.get("closed_at")))
            if dt_v is not None:
                date_keys.add(dt_v.strftime("%Y-%m-%d"))
                if earliest_dt is None or dt_v < earliest_dt:
                    earliest_dt = dt_v

    has_activity = bool(closed) or bool(state.get("positions")) or int(_safe_float(state.get("cycles_run"), 0.0)) > 0
    if not has_activity:
        return 0
    span_days = 0
    if earliest_dt is not None and earliest_dt <= ref_now:
        span_days = max(1, (ref_now.date() - earliest_dt.date()).days + 1)
    return max(len(date_keys), span_days)


def _extract_tradfi_positions(
    ledger: Mapping[str, Any],
    status_doc: Mapping[str, Any],
    latest_closes: Mapping[str, float],
) -> tuple[dict[str, float], float]:
    """提取美股模拟盘各持仓市值与总持仓市值。"""
    status_pos = status_doc.get("positions") if isinstance(status_doc.get("positions"), Mapping) else {}
    raw_pos = ledger.get("positions")
    entries: list[tuple[str, Mapping[str, Any]]] = []

    if isinstance(raw_pos, Mapping) and raw_pos:
        for k, v in raw_pos.items():
            if isinstance(v, Mapping):
                entries.append((str(k).strip().upper(), v))
            elif isinstance(v, (int, float)) and _safe_float(v) > 0.0:
                entries.append((str(k).strip().upper(), {"quantity": float(v)}))
    elif isinstance(raw_pos, list) and raw_pos:
        for item in raw_pos:
            if isinstance(item, Mapping):
                sym = str(item.get("symbol") or "").strip().upper()
                if sym:
                    entries.append((sym, item))
    elif isinstance(status_pos, Mapping) and status_pos:
        for k, v in status_pos.items():
            if isinstance(v, Mapping):
                entries.append((str(k).strip().upper(), v))

    mv_map: dict[str, float] = {}
    for sym, rec in entries:
        if not sym:
            continue
        qty = _safe_float(rec.get("quantity", rec.get("qty", rec.get("shares"))), 0.0)
        mv = _safe_float(rec.get("market_value", rec.get("notional", rec.get("value_usd"))), 0.0)
        if mv <= 0.0 and isinstance(status_pos.get(sym), Mapping):
            mv = _safe_float(status_pos[sym].get("market_value"), 0.0)
        if mv <= 0.0 and qty > 1e-9:
            px = _safe_float(
                rec.get("current_price", rec.get("last_price", rec.get("mark_price", rec.get("price")))),
                0.0,
            )
            if px <= 0.0:
                px = _safe_float(latest_closes.get(sym), 0.0)
            if px <= 0.0:
                px = _safe_float(rec.get("avg_price", rec.get("avg_cost", rec.get("entry_price"))), 0.0)
            if px > 0.0:
                mv = qty * px
        if mv > 1e-6 and (qty > 1e-9 or rec.get("quantity", rec.get("qty", rec.get("shares"))) is None):
            mv_map[sym] = mv

    return mv_map, sum(mv_map.values())


def _audit_tradfi_domain(
    *,
    eff_runtime: Path,
    eff_db_path: Path,
    user_cfg: Mapping[str, Any],
    ref_now: datetime,
) -> dict[str, Any]:
    status_doc = safe_read_json(eff_runtime / "status.json", default={})
    if not isinstance(status_doc, Mapping):
        status_doc = {}

    tradfi_ledger_path = eff_runtime / "tradfi_paper_ledger.json"
    paper_ledger_path = eff_runtime / "paper" / "ledger.json"

    ledger_primary = safe_read_json(tradfi_ledger_path, default={})
    ledger_source = "tradfi_paper_ledger.json" if tradfi_ledger_path.is_file() else "none"
    ledger: Mapping[str, Any] = ledger_primary if isinstance(ledger_primary, Mapping) else {}

    if not _has_tradfi_ledger_activity(ledger) and paper_ledger_path.is_file():
        ledger_fallback = safe_read_json(paper_ledger_path, default={})
        if _has_tradfi_ledger_activity(ledger_fallback):
            ledger = ledger_fallback
            ledger_source = "paper/ledger.json"

    strategy_mode = str(
        user_cfg.get("strategy_mode")
        or status_doc.get("strategy_mode")
        or "core_index"
    ).strip()
    mode_str = str(status_doc.get("mode") or "paper").strip().lower()
    updated_at = str(status_doc.get("updated_at") or ledger.get("updated_at") or "").strip()

    held_hint_syms: set[str] = set()
    for src_pos in (ledger.get("positions"), status_doc.get("positions")):
        if isinstance(src_pos, Mapping):
            held_hint_syms.update(str(s).strip().upper() for s in src_pos.keys() if str(s).strip())
        elif isinstance(src_pos, list):
            for item in src_pos:
                if isinstance(item, Mapping) and item.get("symbol"):
                    held_hint_syms.add(str(item["symbol"]).strip().upper())

    panel, latest_closes = _load_tradfi_1d_panel(
        eff_db_path,
        extra_symbols=held_hint_syms,
        min_bars=TRADFI_MIN_WAREHOUSE_BARS,
        limit=360,
    )

    mv_map, pos_total_mv = _extract_tradfi_positions(ledger, status_doc, latest_closes)
    cash_usd = _safe_float(
        ledger.get("cash", status_doc.get("cash", ledger.get("initial_capital", 0.0))),
        0.0,
    )
    status_eq = _safe_float(status_doc.get("equity", status_doc.get("equity_usd")), 0.0)
    ledger_eq = _safe_float(ledger.get("equity"), 0.0)
    if status_eq > 0.0 and (pos_total_mv > 0.0 or ledger_eq <= 0.0):
        equity_usd = status_eq
    elif ledger_eq > 0.0:
        equity_usd = ledger_eq
    elif cash_usd + pos_total_mv > 0.0:
        equity_usd = cash_usd + pos_total_mv
    else:
        equity_usd = _safe_float(ledger.get("initial_capital"), 0.0)

    # 若 ledger 与 status 独立，确保分母至少覆盖当前持仓总市值，防止权重和越界
    denom_eq = max(equity_usd, pos_total_mv)
    actual_weights: dict[str, float] = {}
    if denom_eq > 1e-9:
        for sym, mv in sorted(mv_map.items()):
            w = mv / denom_eq
            if w > 1e-6:
                actual_weights[sym] = round(w, 6)

    active_positions_count = len(actual_weights)
    safe_haven_actual_weight = round(
        sum(w for s, w in actual_weights.items() if s.upper() in _SAFE_HAVEN_SET),
        4,
    )

    raw_trades = ledger.get("trades") if isinstance(ledger.get("trades"), list) else ledger.get("fills")
    trades_count = len(raw_trades) if isinstance(raw_trades, list) else 0
    paper_days = _estimate_tradfi_paper_days(ledger, status_doc, ref_now)

    theoretical_weights: dict[str, float] = {}
    warehouse_bars_ready = len(panel) >= 2
    if warehouse_bars_ready:
        try:
            theo_raw = compute_live_allweather_hrp_target_weights(panel)
            if isinstance(theo_raw, Mapping):
                theoretical_weights = {
                    str(k).strip().upper(): round(float(v), 6)
                    for k, v in theo_raw.items()
                    if math.isfinite(_safe_float(v, math.nan)) and _safe_float(v, 0.0) > 1e-6
                }
        except Exception:  # noqa: BLE001
            theoretical_weights = {}

    theoretical_safe_haven_weight: float | None = (
        round(sum(w for s, w in theoretical_weights.items() if s.upper() in _SAFE_HAVEN_SET), 4)
        if theoretical_weights
        else None
    )

    reasons: list[str] = []
    weight_l1_drift: float | None = None
    if active_positions_count == 0:
        status = "WARMING_UP"
        reasons.append("NO_ACTIVE_POSITIONS_OR_TRADES")
    elif not theoretical_weights:
        status = "WARMING_UP"
        reasons.append("INSUFFICIENT_WAREHOUSE_1D_PANEL")
    else:
        all_syms = set(actual_weights.keys()) | set(theoretical_weights.keys())
        l1 = sum(abs(actual_weights.get(s, 0.0) - theoretical_weights.get(s, 0.0)) for s in all_syms)
        weight_l1_drift = round(min(2.0, max(0.0, l1)), 4)
        if weight_l1_drift <= 0.25:
            status = "ALIGNED"
        elif weight_l1_drift <= 0.50:
            status = "WATCH"
            reasons.append(f"WEIGHT_L1_DRIFT_WATCH:{weight_l1_drift:.4f}")
        else:
            status = "DRIFT_ALERT"
            reasons.append(f"WEIGHT_L1_DRIFT_ALERT:{weight_l1_drift:.4f}")

    return {
        "domain": "tradfi",
        "status": status,
        "strategy_mode": strategy_mode,
        "mode": mode_str,
        "equity_usd": round(equity_usd, 2),
        "cash_usd": round(cash_usd, 2),
        "active_positions_count": int(active_positions_count),
        "trades_count": int(trades_count),
        "weight_l1_drift": weight_l1_drift,
        "safe_haven_actual_weight": safe_haven_actual_weight,
        "theoretical_safe_haven_weight": theoretical_safe_haven_weight,
        "actual_weights": actual_weights,
        "theoretical_weights": theoretical_weights,
        "warehouse_bars_ready": bool(warehouse_bars_ready and bool(theoretical_weights)),
        "warehouse_symbols_used": int(len(panel)),
        "paper_days": int(paper_days),
        "live_gate_target_days": LIVE_GATE_TARGET_DAYS,
        "live_gate_progress_pct": round(min(100.0, float(paper_days) / float(LIVE_GATE_TARGET_DAYS) * 100.0), 2),
        "live_gate_passed": bool(paper_days >= LIVE_GATE_TARGET_DAYS),
        "updated_at": updated_at,
        "ledger_source": ledger_source,
        "reasons": reasons,
    }


def _audit_crypto_domain(
    *,
    eff_runtime: Path,
    eff_venue: str,
    lookback_days: int,
    user_cfg: Mapping[str, Any],
    ref_now: datetime,
) -> dict[str, Any]:
    state_path = eff_runtime / "crypto" / eff_venue / "alpha_x_state.json"
    raw_state = safe_read_json(state_path, default={})
    crypto_state: dict[str, Any] = dict(raw_state) if isinstance(raw_state, Mapping) else {}

    strategy_mode = str(
        user_cfg.get("crypto_strategy_mode")
        or crypto_state.get("strategy_mode")
        or "pure_math_cta"
    ).strip().lower()

    # 函数内 lazy import 复用 Alpha-X 费用/滑点漂移审计器（严格 0 架构倒流）
    from quant_system.prism_core.alpha_x.paper_drift_audit import audit_alpha_x_paper_drift

    ax_audit = audit_alpha_x_paper_drift(
        state=crypto_state,
        venue=eff_venue,
        lookback_days=max(1, int(lookback_days)),
        persist=False,
        now=ref_now,
    )

    window_closed_trades = int(ax_audit.get("window_closed_trades") or 0)
    total_closed_trades = int(ax_audit.get("total_closed_trades") or 0)
    verified_trades = int(ax_audit.get("verified_trades") or 0)
    unverified_trades = int(ax_audit.get("unverified_trades") or 0)

    # 成交占比与费用沿用同一个已校验的时间窗口。
    maker_entry_ratio = ax_audit.get("maker_entry_ratio")

    equity_usd = round(_safe_float(crypto_state.get("equity_usd"), 0.0), 2)
    current_drawdown_pct = round(_safe_float(crypto_state.get("current_drawdown_pct"), 0.0), 2)
    max_drawdown_pct = round(_safe_float(crypto_state.get("max_drawdown_pct"), 0.0), 2)
    positions_map = crypto_state.get("positions") if isinstance(crypto_state.get("positions"), Mapping) else {}
    active_positions_count = len(positions_map)
    verified_days = ax_audit.get("verified_close_days")
    paper_days = verified_days if verified_days is not None else _estimate_crypto_paper_days(crypto_state, ref_now)
    evidence_ok = ax_audit.get("telemetry_complete") is True
    source_ok = (crypto_state.get("execution_mode") == "paper"
                 and crypto_state.get("strategy_mode") == strategy_mode
                 and crypto_state.get("venue", eff_venue) == eff_venue)

    raw_fee_drift = ax_audit.get("fee_drift_pct")
    fee_drift_pct: float | None = (
        round(float(raw_fee_drift), 2)
        if (window_closed_trades > 0 and raw_fee_drift is not None)
        else None
    )
    avg_slippage_bps = ax_audit.get("avg_slippage_bps")
    slippage_multiplier = ax_audit.get("slippage_multiplier")
    fee_verified = bool(ax_audit.get("fee_verified", False))
    drift_reasons = list(ax_audit.get("drift_reasons") or [])

    if window_closed_trades == 0:
        status = "WARMING_UP"
        if not drift_reasons:
            drift_reasons = ["NO_WINDOW_CLOSED_TRADES"]
    else:
        is_alert = (
            bool(ax_audit.get("drift_detected"))
            or (fee_drift_pct is not None and fee_drift_pct > 20.0)
            or current_drawdown_pct >= 15.0
            or max_drawdown_pct >= 20.0
        )
        is_watch = (
            (fee_drift_pct is not None and fee_drift_pct > 10.0)
            or (slippage_multiplier is not None and float(slippage_multiplier) > 1.2)
            or current_drawdown_pct >= 8.0
            or max_drawdown_pct >= 12.0
            or (not fee_verified)
            or not evidence_ok or not source_ok
        )
        if not evidence_ok:
            drift_reasons.append("INSUFFICIENT_TELEMETRY")
        if not source_ok:
            drift_reasons.append("PAPER_SOURCE_MISMATCH")
        if not fee_verified:
            drift_reasons.append(f"FEE_UNVERIFIED_TRADES:{unverified_trades}")
        if current_drawdown_pct >= 15.0:
            drift_reasons.append(f"CURRENT_DD_ALERT:{current_drawdown_pct:.2f}%>=15%")
        elif current_drawdown_pct >= 8.0:
            drift_reasons.append(f"CURRENT_DD_WATCH:{current_drawdown_pct:.2f}%>=8%")
        if max_drawdown_pct >= 20.0:
            drift_reasons.append(f"MAX_DD_ALERT:{max_drawdown_pct:.2f}%>=20%")
        elif max_drawdown_pct >= 12.0:
            drift_reasons.append(f"MAX_DD_WATCH:{max_drawdown_pct:.2f}%>=12%")

        if is_alert:
            status = "DRIFT_ALERT"
        elif is_watch:
            status = "WATCH"
        else:
            status = "ALIGNED"

    return {
        "domain": "crypto",
        "venue": eff_venue,
        "status": status,
        "strategy_mode": strategy_mode,
        "execution_mode": str(crypto_state.get("execution_mode") or "paper").strip().lower(),
        "equity_usd": equity_usd,
        "current_drawdown_pct": current_drawdown_pct,
        "max_drawdown_pct": max_drawdown_pct,
        "active_positions_count": int(active_positions_count),
        "window_closed_trades": window_closed_trades,
        "total_closed_trades": total_closed_trades,
        "verified_trades": verified_trades,
        "unverified_trades": unverified_trades,
        "fee_verified": fee_verified,
        "telemetry_complete": evidence_ok,
        "funding_verified": ax_audit.get("funding_verified") is True,
        "actual_funding_usd": ax_audit.get("actual_funding_usd"),
        "expected_funding_usd": ax_audit.get("expected_funding_usd"),
        "fee_drift_pct": fee_drift_pct,
        "actual_fee_usd": ax_audit.get("actual_fee_usd"),
        "expected_fee_usd": ax_audit.get("expected_fee_usd") if window_closed_trades > 0 else None,
        "avg_slippage_bps": avg_slippage_bps,
        "slippage_multiplier": slippage_multiplier,
        "maker_entry_ratio": maker_entry_ratio,
        "maker_entry_pct": round(maker_entry_ratio * 100.0, 2) if maker_entry_ratio is not None else None,
        "paper_days": int(paper_days),
        "live_gate_target_days": LIVE_GATE_TARGET_DAYS,
        "live_gate_progress_pct": round(min(100.0, float(paper_days) / float(LIVE_GATE_TARGET_DAYS) * 100.0), 2),
        "live_gate_passed": bool(paper_days >= LIVE_GATE_TARGET_DAYS and status == "ALIGNED"
                                 and source_ok and crypto_state.get("venue") == eff_venue),
        "updated_utc": str(crypto_state.get("updated_utc") or ""),
        "state_exists": bool(state_path.is_file()),
        "reasons": drift_reasons,
    }


def compute_dual_domain_paper_drift(
    *,
    runtime_dir: Path | None = None,
    db_path: Path | None = None,
    venue: str = "binance",
    lookback_days: int = 7,
    persist_path: Path | None = None,
    persist: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """计算美股 + 加密双域模拟盘 Paper-vs-Backtest 漂移审计报告（纯只读纸面监控）。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    eff_runtime = Path(runtime_dir) if runtime_dir is not None else RUNTIME
    if db_path is not None:
        eff_db_path = Path(db_path)
    elif runtime_dir is not None:
        eff_db_path = eff_runtime / "research_os" / "market_warehouse.duckdb"
    else:
        eff_db_path = DEFAULT_WAREHOUSE_PATH

    eff_venue = "".join(
        ch for ch in str(venue or "binance").strip().lower() if ch.isalnum() or ch in {"_", "-"}
    ) or "binance"
    eff_lookback = max(1, int(lookback_days))

    raw_cfg = safe_read_json(eff_runtime / "user_config.json", default={})
    user_cfg: Mapping[str, Any] = raw_cfg if isinstance(raw_cfg, Mapping) else {}

    tradfi_block = _audit_tradfi_domain(
        eff_runtime=eff_runtime,
        eff_db_path=eff_db_path,
        user_cfg=user_cfg,
        ref_now=ref_now,
    )
    crypto_block = _audit_crypto_domain(
        eff_runtime=eff_runtime,
        eff_venue=eff_venue,
        lookback_days=eff_lookback,
        user_cfg=user_cfg,
        ref_now=ref_now,
    )

    t_status = str(tradfi_block["status"])
    c_status = str(crypto_block["status"])
    if t_status == "WARMING_UP" and c_status == "WARMING_UP":
        overall_status = "WARMING_UP"
    else:
        overall_status = (
            t_status
            if _STATUS_SEVERITY.get(t_status, 0) >= _STATUS_SEVERITY.get(c_status, 0)
            else c_status
        )

    payload: dict[str, Any] = {
        "ok": True,
        "paper_only": True,
        "generated_utc": ref_now.isoformat(timespec="seconds"),
        "venue": eff_venue,
        "lookback_days": eff_lookback,
        "overall_status": overall_status,
        "tradfi": tradfi_block,
        "crypto": crypto_block,
        "live_gate": {
            "target_days": LIVE_GATE_TARGET_DAYS,
            "tradfi_paper_days": int(tradfi_block["paper_days"]),
            "crypto_paper_days": int(crypto_block["paper_days"]),
            "min_paper_days": int(min(tradfi_block["paper_days"], crypto_block["paper_days"])),
            "max_paper_days": int(max(tradfi_block["paper_days"], crypto_block["paper_days"])),
            "progress_pct": min(tradfi_block["live_gate_progress_pct"], crypto_block["live_gate_progress_pct"]),
            "passed": bool(tradfi_block["live_gate_passed"] and crypto_block["live_gate_passed"]),
        },
    }

    if persist:
        eff_persist = (
            Path(persist_path)
            if persist_path is not None
            else (eff_runtime / "research_os" / "dual_paper_drift.json")
        )
        atomic_write_json(eff_persist, payload)

    return payload
