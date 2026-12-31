"""Alpha-X 每日 Paper-vs-Backtest 偏差对账审计器（Phase 0 · G5 · 对接 EDFS PAPER_DRIFT P0 触发器）。"""

from __future__ import annotations

import hashlib
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import ALPHA_X_PAPER_DRIFT_PATH, crypto_alpha_state_path
from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType

DEFAULT_MODEL_MAKER_BPS = 2.0
DEFAULT_MODEL_TAKER_BPS = 5.0
DEFAULT_MODEL_SLIPPAGE_BPS = 3.0
DEFAULT_COST_DRIFT_TOLERANCE_PCT = 20.0
DEFAULT_SLIPPAGE_MULT_THRESHOLD = 1.5


def _parse_utc(raw: str | None, *, require_offset: bool = False) -> datetime | None:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            if require_offset:
                return None
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _finite_amount(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def audit_alpha_x_paper_drift(
    state: Mapping[str, Any] | None = None,
    *,
    venue: str = "binance",
    state_path: Path | None = None,
    backtest_replay: Mapping[str, Any] | None = None,
    lookback_days: int = 7,
    model_maker_bps: float = DEFAULT_MODEL_MAKER_BPS,
    model_taker_bps: float = DEFAULT_MODEL_TAKER_BPS,
    model_slippage_bps: float = DEFAULT_MODEL_SLIPPAGE_BPS,
    cost_drift_tolerance_pct: float = DEFAULT_COST_DRIFT_TOLERANCE_PCT,
    slippage_multiplier_threshold: float = DEFAULT_SLIPPAGE_MULT_THRESHOLD,
    save_path: Path | None = ALPHA_X_PAPER_DRIFT_PATH,
    persist: bool = True,
    edfs_scheduler: Any | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """对账 Alpha-X 模拟盘实际摩擦/资金费/信号与同期回测重放，超容忍带时生成 EDFS PAPER_DRIFT 事件。"""
    ref_now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    src_state = dict(state) if isinstance(state, Mapping) else (
        safe_read_json(state_path or crypto_alpha_state_path(venue), default={}) or {}
    )

    cutoff = ref_now - timedelta(days=max(1, int(lookback_days)))
    meta_paper = src_state.get("strategy_mode") == "meta_carry_4h" and src_state.get("execution_mode") == "paper"
    closed_all = [t for t in (src_state.get("closed_trades") or []) if isinstance(t, Mapping)]
    window_trades: list[Mapping[str, Any]] = []
    total_closed_trades = 0
    times_complete = True
    paper_dates = set()
    scope = src_state.get("paper_scope")
    for tr in closed_all:
        dt = _parse_utc(tr.get("closed_utc") or tr.get("closed_at"), require_offset=meta_paper)
        if meta_paper:
            if dt is not None and dt > ref_now:
                continue
            opened = _parse_utc(tr.get("opened_utc"), require_offset=True) if "opened_utc" in tr else dt
            if dt is None or opened is None or opened > dt:
                times_complete = False
                continue
            if "funding_received_utc" in tr:
                received = _parse_utc(tr["funding_received_utc"], require_offset=True)
                if received is None or not dt <= received <= ref_now:
                    tr = dict(tr, funding_complete=False, funding_net_usd=None)
            if (scope and tr.get("paper_scope") == scope and tr.get("funding_complete") is True
                    and _finite_amount(tr.get("funding_net_usd")) and tr.get("opened_utc")):
                paper_dates.add(dt.date())
        total_closed_trades += 1
        if dt is None or dt >= cutoff:
            window_trades.append(tr)

    # 1) 汇总窗口内实际手续费与理论模型手续费（严禁用 actual_fee 反推 notional 制造 0% 恒等假象）
    actual_fee_usd = 0.0
    verified_actual_fee_usd = 0.0
    verified_expected_fee_usd = 0.0
    est_turnover_usd = 0.0
    verified_trades = 0
    unverified_trades = 0
    actual_slip_samples_bps: list[float] = []
    leverage_vals: list[int] = []
    fees_complete = True
    for tr in window_trades:
        has_fee = not meta_paper or (_finite_amount(tr.get("fee_usd")) and tr["fee_usd"] >= 0)
        fees_complete = fees_complete and has_fee
        fee = max(0.0, float(tr.get("fee_usd") or 0.0)) if has_fee else 0.0
        actual_fee_usd += fee
        lev = int(tr.get("leverage") or 2)
        leverage_vals.append(lev)
        slip = tr.get("realized_slippage_bps")
        if slip is not None and (not meta_paper or _finite_amount(slip)):
            actual_slip_samples_bps.append(abs(float(slip)))

        # 独立名义额来源：优先 notional_usd，其次 abs(qty * entry_price)；缺失时计为 unverified_trades
        entry_notional = float(tr.get("notional_usd") or 0.0)
        qty_raw = tr.get("quantity") if tr.get("quantity") is not None else tr.get("qty")
        entry_px_raw = tr.get("entry_price")
        exit_px_raw = tr.get("exit_price")
        qty_val = abs(float(qty_raw)) if qty_raw is not None else 0.0
        entry_px_val = abs(float(entry_px_raw)) if entry_px_raw is not None else 0.0
        exit_px_val = abs(float(exit_px_raw)) if exit_px_raw is not None else 0.0

        if entry_notional <= 0.0 and qty_val > 0.0 and entry_px_val > 0.0:
            entry_notional = abs(qty_val * entry_px_val)

        # 旧分批记录只有尾仓成交额，不能据此认定整笔手续费漂移。
        missing_partial = (src_state.get("strategy_mode") == "meta_carry_4h"
                           and tr.get("partial_pnl_usd") and "partial_exit_notional_usd" not in tr)
        exit_notional = tr.get("exit_notional_usd")
        if meta_paper:
            partial = tr.get("partial_exit_notional_usd", 0)
            if exit_notional is None and qty_val > 0 and exit_px_val > 0 and _finite_amount(partial):
                exit_notional = qty_val * exit_px_val + partial
            if (not has_fee or str(tr.get("entry_fee_mode")).upper() not in ("MAKER", "TAKER")
                    or not math.isfinite(entry_notional) or not _finite_amount(exit_notional) or exit_notional <= 0
                    or not _finite_amount(partial) or (tr.get("partial_pnl_usd") and partial <= 0)):
                unverified_trades += 1
                continue
        if entry_notional > 0.0 and not missing_partial:
            exit_notional = float(exit_notional or 0.0)
            if exit_notional <= 0.0 and qty_val > 0.0 and exit_px_val > 0.0:
                exit_notional = abs(qty_val * exit_px_val)
            if exit_notional <= 0.0:
                exit_notional = entry_notional

            verified_trades += 1
            verified_actual_fee_usd += fee
            est_turnover_usd += entry_notional + exit_notional

            # 根据实际入场模式判断理论费率：出场按 Taker 5bp，入场默认 Maker 2bp
            in_bps = model_maker_bps if str(tr.get("entry_fee_mode") or "MAKER").upper() == "MAKER" else model_taker_bps
            verified_expected_fee_usd += (
                entry_notional * float(in_bps) * 1e-4 + exit_notional * float(model_taker_bps) * 1e-4
            )
        else:
            unverified_trades += 1

    # 若外部传入同期回测重放结果，直接使用其权威理论费用/资金费/信号对齐率
    replay = dict(backtest_replay) if isinstance(backtest_replay, Mapping) else {}
    has_replay_fee = replay.get("expected_fee_usd") is not None
    expected_fee_usd: float | None
    fee_drift_pct: float | None
    if not fees_complete or (meta_paper and not window_trades):
        expected_fee_usd = None
        fee_verified = False
        fee_drift_pct = None
    elif has_replay_fee:
        expected_fee_usd = max(0.0, float(replay["expected_fee_usd"]))
        fee_verified = True
        fee_drift_pct = (
            abs(actual_fee_usd - expected_fee_usd) / max(0.50, expected_fee_usd) * 100.0
            if (actual_fee_usd > 0.0 or expected_fee_usd > 0.0)
            else 0.0
        )
    elif not window_trades:
        expected_fee_usd = 0.0
        fee_verified = True
        fee_drift_pct = 0.0
    elif verified_trades > 0:
        expected_fee_usd = verified_expected_fee_usd
        fee_verified = unverified_trades == 0
        fee_drift_pct = (
            abs(verified_actual_fee_usd - verified_expected_fee_usd) / max(0.50, verified_expected_fee_usd) * 100.0
            if (verified_actual_fee_usd > 0.0 or verified_expected_fee_usd > 0.0)
            else 0.0
        )
    else:
        # 全部旧账本记录均缺少名义额且无 backtest_replay：严禁伪造 expected_fee_usd == actual_fee_usd
        expected_fee_usd = None
        fee_verified = False
        fee_drift_pct = None

    # 四小时模拟盘按窗口内整笔已平仓交易归集，账户累计值还包含未平仓及窗口外的资金费。
    actual_funding_usd: float | None
    if meta_paper:
        amounts = [tr["funding_net_usd"] for tr in window_trades
                   if tr.get("funding_complete") is True and _finite_amount(tr.get("funding_net_usd"))]
        actual_funding_usd = math.fsum(amounts) if len(amounts) == len(window_trades) else None
        zero_funding = actual_funding_usd is not None and not any(amounts)
    else:
        actual_funding_usd = float(src_state.get("funding_net_usd") or 0.0)
        zero_funding = abs(actual_funding_usd) < 1e-9
    expected_funding_usd: float | None
    funding_drift_pct: float | None
    invalid_replay = (meta_paper and replay.get("expected_funding_usd") is not None
                      and not _finite_amount(replay["expected_funding_usd"]))
    if actual_funding_usd is None or (meta_paper and not window_trades) or invalid_replay:
        expected_funding_usd = None
        funding_verified = False
        funding_drift_pct = None
    elif replay.get("expected_funding_usd") is not None:
        expected_funding_usd = float(replay["expected_funding_usd"])
        funding_verified = True
        funding_drift_pct = (
            abs(actual_funding_usd - expected_funding_usd) / max(0.50, abs(expected_funding_usd)) * 100.0
            if (abs(expected_funding_usd) >= 0.50 or abs(actual_funding_usd) >= 0.50)
            else 0.0
        )
    else:
        funding_verified = False
        if zero_funding:
            expected_funding_usd = 0.0
            funding_drift_pct = 0.0
        else:
            expected_funding_usd = None
            funding_drift_pct = None

    avg_slip_bps: float | None
    slippage_multiplier: float | None
    if meta_paper and (not window_trades or len(actual_slip_samples_bps) != len(window_trades)):
        avg_slip_bps = None
        slippage_verified = False
        slippage_multiplier = None
    elif actual_slip_samples_bps:
        avg_slip_bps = sum(actual_slip_samples_bps) / len(actual_slip_samples_bps)
        slippage_verified = True
        slippage_multiplier = avg_slip_bps / max(0.5, float(model_slippage_bps))
    elif replay.get("actual_slippage_bps") is not None:
        avg_slip_bps = abs(float(replay["actual_slippage_bps"]))
        slippage_verified = True
        slippage_multiplier = avg_slip_bps / max(0.5, float(model_slippage_bps))
    else:
        avg_slip_bps = None
        slippage_verified = False
        slippage_multiplier = None

    signal_mismatch_ratio = float(replay.get("signal_mismatch_ratio") or 0.0)

    # 2) 判定偏差门禁
    drift_reasons: list[str] = []
    if fee_drift_pct is not None and fee_drift_pct > float(cost_drift_tolerance_pct):
        drift_reasons.append(f"FEE_DRIFT:{fee_drift_pct:.1f}%>{cost_drift_tolerance_pct:.0f}%")
    if funding_drift_pct is not None and funding_drift_pct > float(cost_drift_tolerance_pct):
        drift_reasons.append(f"FUNDING_DRIFT:{funding_drift_pct:.1f}%>{cost_drift_tolerance_pct:.0f}%")
    if slippage_multiplier is not None and slippage_multiplier > float(slippage_multiplier_threshold):
        drift_reasons.append(f"SLIPPAGE_MULT:{slippage_multiplier:.2f}x>{slippage_multiplier_threshold:.2f}x")
    if signal_mismatch_ratio > 0.25:
        drift_reasons.append(f"SIGNAL_MISMATCH:{signal_mismatch_ratio*100:.1f}%>25%")

    drift_detected = bool(drift_reasons)
    telemetry_complete = bool(
        (not meta_paper or (times_complete and window_trades and not unverified_trades))
        and fee_verified
        and (slippage_verified or not window_trades)
        and (funding_verified or (zero_funding and not invalid_replay))
    )
    audit_status = (
        "DRIFT_DETECTED"
        if drift_detected
        else ("ALIGNED" if telemetry_complete else "INSUFFICIENT_TELEMETRY")
    )
    edfs_event_dict: dict[str, Any] | None = None
    edfs_enqueued = False
    edfs_note = ""

    if drift_detected:
        ev_id = "pdrift_" + hashlib.sha256(
            f"{venue}:{ref_now.strftime('%Y-%m-%dT%H')}:{','.join(drift_reasons)}".encode("utf-8")
        ).hexdigest()[:12]
        ev = TriggerEvent(
            event_id=ev_id,
            event_type=TriggerEventType.PAPER_DRIFT,
            priority=0,
            timestamp_utc=ref_now,
            payload={
                "venue": venue,
                "reasons": drift_reasons,
                "fee_drift_pct": round(fee_drift_pct, 2) if fee_drift_pct is not None else None,
                "funding_drift_pct": round(funding_drift_pct, 2) if funding_drift_pct is not None else None,
                "slippage_multiplier": round(slippage_multiplier, 3) if slippage_multiplier is not None else None,
                "signal_mismatch_ratio": round(signal_mismatch_ratio, 4),
            },
        )
        edfs_event_dict = {
            "event_id": ev.event_id,
            "event_type": ev.event_type.value,
            "priority": ev.priority,
            "timestamp_utc": ref_now.isoformat(timespec="seconds"),
            "payload": ev.payload,
        }
        if edfs_scheduler is not None and hasattr(edfs_scheduler, "enqueue_event"):
            ok_q, note_q = edfs_scheduler.enqueue_event(ev)
            edfs_enqueued = bool(ok_q)
            edfs_note = str(note_q or "")

    cta_meta = src_state.get("cta_meta") if isinstance(src_state.get("cta_meta"), Mapping) else {}
    modes = [str(row.get("entry_fee_mode") or "").upper() for row in window_trades]
    known_modes = modes and all(mode in {"MAKER", "TAKER"} for mode in modes)
    report: dict[str, Any] = {
        "ok": True,
        "generated_utc": ref_now.isoformat(timespec="seconds"),
        "venue": str(venue),
        "lookback_days": int(lookback_days),
        "frozen_strategy_version": "meta_carry_4h" if meta_paper else str(cta_meta.get("frozen_strategy_version") or "alpha_x_cta_v3_frozen_202612"),
        "frozen_param_hash": "" if meta_paper else str(cta_meta.get("frozen_param_hash") or ""),
        "maker_entry_ratio": round(modes.count("MAKER") / len(modes), 4) if known_modes else None,
        "verified_close_days": len(paper_dates) if meta_paper else None,
        "window_closed_trades": len(window_trades),
        "total_closed_trades": total_closed_trades,
        "verified_trades": verified_trades,
        "unverified_trades": unverified_trades,
        "fee_verified": fee_verified,
        "funding_verified": funding_verified,
        "slippage_verified": slippage_verified,
        "telemetry_complete": telemetry_complete,
        "audit_status": audit_status,
        "actual_avg_leverage": round(sum(leverage_vals) / len(leverage_vals), 2) if leverage_vals else 2.0,
        "est_turnover_usd": round(est_turnover_usd, 2),
        "actual_fee_usd": round(actual_fee_usd, 4) if fees_complete else None,
        "expected_fee_usd": round(expected_fee_usd, 4) if expected_fee_usd is not None else None,
        "fee_drift_pct": round(fee_drift_pct, 2) if fee_drift_pct is not None else None,
        "actual_funding_usd": round(actual_funding_usd, 4) if actual_funding_usd is not None else None,
        "expected_funding_usd": round(expected_funding_usd, 4) if expected_funding_usd is not None else None,
        "funding_drift_pct": round(funding_drift_pct, 2) if funding_drift_pct is not None else None,
        "avg_slippage_bps": round(avg_slip_bps, 2) if avg_slip_bps is not None else None,
        "slippage_multiplier": round(slippage_multiplier, 3) if slippage_multiplier is not None else None,
        "signal_mismatch_ratio": round(signal_mismatch_ratio, 4),
        "tolerances": {
            "cost_drift_tolerance_pct": float(cost_drift_tolerance_pct),
            "slippage_multiplier_threshold": float(slippage_multiplier_threshold),
            "signal_mismatch_max_ratio": 0.25,
        },
        "drift_detected": drift_detected,
        "drift_reasons": drift_reasons,
        "edfs_event": edfs_event_dict,
        "edfs_enqueued": edfs_enqueued,
        "edfs_note": edfs_note,
    }
    if persist and save_path is not None:
        atomic_write_json(Path(save_path), report)
    return report


def load_alpha_x_paper_drift(path: Path | None = None) -> dict[str, Any]:
    """只读加载最新 Alpha-X Paper-vs-Backtest 偏差对账报告。"""
    doc = safe_read_json(path or ALPHA_X_PAPER_DRIFT_PATH, default={})
    return doc if isinstance(doc, dict) else {}
