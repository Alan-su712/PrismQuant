"""独立一级「风控中心 (Risk Center)」纯本机只读聚合器（零外网副作用）。

聚合系统全部 6 层纵深风控体系的真实运行态：
  L1 事前硬风控闸门 (risk/gate.py + UserRuntimeConfig)
  L2 加密合约 7 道保命锁 (crypto_derivs/futures_risk_guard.py + leverage_ruin_audit)
  L3 波动率与市场体制动态降仓 (live_vol_signal + industrial/regime_gate)
  L4 实盘持仓只读风控雷达与生存容错纪律 (risk_radar + survival_discipline)
  L5 AI 新闻风险红绿灯 (llm/risk_filter + 本机 Ollama 极速连通态)
  L6 账户金库、审计链与不可变实盘红线 (security/sovereign_vault + paper_validation)
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.crypto_derivs.futures_risk_guard import (
    DEFAULT_RECOMMENDED_LEVERAGE,
    EXTREME_FUNDING_8H_PCT,
    MAX_DAILY_DRAWDOWN_PCT,
    MIN_LIQ_STOP_BUFFER_RATIO,
    SANDBOX_DEFAULT_MAX_LEVERAGE,
)
from quant_system.dashboard.status_builder import (
    _read_json,
    _safe_float,
    build_status_payload,
)
from quant_system.engine.event_index import get_event_index
from quant_system.paths import (
    FUTURES_PAPER_LEDGER_PATH,
    LEVERAGE_AUDIT_PATH,
    LOGS_DIR,
)
from quant_system.runtime_config import load_runtime_config


def _classify_risk_event(ev: dict[str, Any]) -> str | None:
    """将 journal 事件归类为风控中心关注的 5 类事件；无关常规心跳返回 None。"""
    kind = str(ev.get("event") or ev.get("type") or "").strip().lower()
    data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
    msg = " ".join(
        str(x)
        for x in (
            kind,
            data.get("reason"),
            data.get("message"),
            data.get("detail"),
            data.get("status"),
            data.get("action"),
        )
        if x
    ).lower()

    if any(k in kind or k in msg for k in ("kill", "emergency", "halt", "急停", "紧急停止")):
        return "kill"
    if any(k in kind or k in msg for k in ("stop_loss", "circuit", "drawdown", "熔断", "止损", "强平", "liquidation")):
        return "stop"
    if any(k in kind or k in msg for k in ("reject", "risk_block", "blocked", "风控拦截", "拒绝", "禁止开新仓", "guard")):
        return "reject"
    if any(k in kind or k in msg for k in ("vault", "totp", "security", "audit", "seal", "unseal", "金库", "权限")):
        return "security"
    if any(k in kind or k in msg for k in ("warn", "alert", "red", "backwardation", "error", "异常", "告警")):
        return "alert"
    return None


def _extract_event_message(ev: dict[str, Any]) -> str:
    data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
    for key in ("reason", "message", "detail", "summary", "error"):
        val = data.get(key)
        if val:
            return str(val).strip()
    if data:
        parts: list[str] = []
        for k in ("symbol", "side", "qty", "price", "light", "mode", "status"):
            if k in data and data[k] not in (None, ""):
                parts.append(f"{k}={data[k]}")
        if parts:
            return " · ".join(parts)
    return str(ev.get("event") or "risk_event")


def _extract_pos_qty(pos: dict[str, Any]) -> float:
    """兼容 PaperBroker/Runner/FuturesPaperBroker 的 quantity 与旧字段 qty。"""
    val = _safe_float(pos.get("quantity"), None)
    if val is None:
        val = _safe_float(pos.get("qty"), 0.0)
    return float(val or 0.0)


def _extract_pos_avg_price(pos: dict[str, Any]) -> float:
    """兼容 PaperBroker/Runner 的 avg_price 与旧字段 avg_cost。"""
    val = _safe_float(pos.get("avg_price"), None)
    if val is None or val <= 0:
        fallback = _safe_float(pos.get("avg_cost"), None)
        if fallback is not None and fallback > 0:
            val = fallback
    return float(val or 0.0)


def _resolve_paper_equity(status_d: dict[str, Any], ledger_d: dict[str, Any]) -> float:
    """按 status.equity -> ledger.equity -> ledger.cash + positions_mv 顺序解析当前模拟盘权益。"""
    eq = _safe_float(status_d.get("equity"), None)
    if eq is not None and eq > 0:
        return float(eq)
    eq_led = _safe_float(ledger_d.get("equity"), None)
    if eq_led is not None and eq_led > 0:
        return float(eq_led)
    cash = float(_safe_float(ledger_d.get("cash"), 0.0) or 0.0)
    pos_mv = 0.0
    led_pos = ledger_d.get("positions")
    if isinstance(led_pos, dict):
        for p in led_pos.values():
            if not isinstance(p, dict):
                continue
            qty = _extract_pos_qty(p)
            if abs(qty) <= 1e-12:
                continue
            mv = _safe_float(p.get("market_value"), None)
            if mv is None:
                mk_p = _safe_float(p.get("mark_price"), None)
                px = float(mk_p) if (mk_p is not None and mk_p > 0) else _extract_pos_avg_price(p)
                mv = abs(qty * px)
            pos_mv += abs(float(mv))
    return max(0.0, cash + pos_mv)


def _extract_exposures(
    status_data: dict[str, Any] | None,
    paper_ledger: dict[str, Any] | None,
    risk_radar: dict[str, Any] | None,
) -> tuple[list[dict[str, Any]], str, float, int]:
    """合并纸盘持仓、实盘只读雷达与 AI 红绿灯，返回 (明细列表, 最大权重标的, 最大权重%, 持仓槽位数)。"""
    status_d = status_data if isinstance(status_data, dict) else {}
    ledger_d = paper_ledger if isinstance(paper_ledger, dict) else {}
    radar_d = risk_radar if isinstance(risk_radar, dict) else {}

    llm_lights_raw = ((status_d.get("llm") or {}).get("lights")) if isinstance(status_d.get("llm"), dict) else {}
    llm_lights = llm_lights_raw if isinstance(llm_lights_raw, dict) else {}

    rows_by_sym: dict[str, dict[str, Any]] = {}

    # 1) 纸盘持仓（或状态快照中的当前策略持仓）
    equity = _resolve_paper_equity(status_d, ledger_d)

    pos_map = status_d.get("positions") if isinstance(status_d.get("positions"), dict) else {}
    if not pos_map and isinstance(ledger_d.get("positions"), dict):
        pos_map = ledger_d["positions"]

    paper_slot_count = 0
    for sym_raw, p in pos_map.items():
        if not isinstance(p, dict):
            continue
        qty = _extract_pos_qty(p)
        if abs(qty) <= 1e-12:
            continue
        paper_slot_count += 1
        sym = str(sym_raw).strip().upper()
        avg_c = _extract_pos_avg_price(p)
        mk_p = _safe_float(p.get("mark_price"), None)
        mv = _safe_float(p.get("market_value"), None)
        if mv is None:
            px = float(mk_p) if (mk_p is not None and mk_p > 0) else avg_c
            mv = abs(qty * px)
        wt_pct = round((abs(mv) / equity * 100.0), 2) if equity > 0 else 0.0
        pnl_pct = _safe_float(p.get("unrealized_pnl_pct"), None)
        if pnl_pct is None:
            mk_val = float(mk_p or 0.0)
            if avg_c > 0 and mk_val > 0:
                pnl_pct = round((mk_val - avg_c) / avg_c * 100.0, 2)
        rows_by_sym[sym] = {
            "symbol": sym,
            "source": "paper",
            "qty": round(qty, 6),
            "market_value_usd": round(abs(mv), 2),
            "weight_pct": wt_pct,
            "unrealized_pnl_pct": pnl_pct,
            "light": "none",
            "light_reason": "",
        }

    # 2) 实盘只读持仓风控雷达（若存在，标注 live_readonly 并保留最高集中度口径）
    radar_positions = radar_d.get("positions") if isinstance(radar_d.get("positions"), list) else []
    for rp in radar_positions:
        if not isinstance(rp, dict):
            continue
        sym = str(rp.get("symbol") or "").strip().upper()
        if not sym:
            continue
        wt = _safe_float(rp.get("weight_pct"), None)
        if wt is None:
            wt = (_safe_float(rp.get("weight"), 0.0) or 0.0) * 100.0
        mv = _safe_float(rp.get("market_value"), 0.0) or 0.0
        pnl_pct = _safe_float(rp.get("unrealized_pnl_pct"), None)
        if sym in rows_by_sym:
            rows_by_sym[sym]["live_weight_pct"] = round(wt, 2)
            rows_by_sym[sym]["live_market_value_usd"] = round(abs(mv), 2)
            if wt > rows_by_sym[sym]["weight_pct"]:
                rows_by_sym[sym]["weight_pct"] = round(wt, 2)
                rows_by_sym[sym]["source"] = "paper+live"
        else:
            rows_by_sym[sym] = {
                "symbol": sym,
                "source": "live_readonly",
                "qty": round(_extract_pos_qty(rp), 6),
                "market_value_usd": round(abs(mv), 2),
                "weight_pct": round(wt, 2),
                "unrealized_pnl_pct": round(pnl_pct, 2) if pnl_pct is not None else None,
                "light": "none",
                "light_reason": "",
            }

    # 3) 融合 AI 新闻风险红绿灯
    for sym_raw, item in llm_lights.items():
        sym = str(sym_raw).strip().upper()
        if not sym:
            continue
        if isinstance(item, dict):
            light = str(item.get("light") or "none").strip().lower()
            reason = str(item.get("reason") or "").strip()
        else:
            light = str(item or "none").strip().lower()
            reason = ""
        if sym in rows_by_sym:
            rows_by_sym[sym]["light"] = light
            rows_by_sym[sym]["light_reason"] = reason
        else:
            rows_by_sym[sym] = {
                "symbol": sym,
                "source": "watchlist",
                "qty": 0.0,
                "market_value_usd": 0.0,
                "weight_pct": 0.0,
                "unrealized_pnl_pct": None,
                "light": light,
                "light_reason": reason,
            }

    light_rank = {"red": 3, "yellow": 2, "green": 1, "none": 0}
    rows = sorted(
        rows_by_sym.values(),
        key=lambda r: (-float(r.get("weight_pct") or 0.0), -light_rank.get(str(r.get("light") or "none"), 0), str(r["symbol"])),
    )

    max_sym = ""
    max_wt = 0.0
    for r in rows:
        w = float(r.get("weight_pct") or 0.0)
        if w > max_wt:
            max_wt = w
            max_sym = str(r["symbol"])
    return rows, max_sym, round(max_wt, 2), paper_slot_count


def build_risk_center_payload(
    *,
    status_path: Path | None = None,
    paper_ledger_path: Path | None = None,
    live_ledger_path: Path | None = None,
    validation_path: Path | None = None,
    kill_switch_path: Path | None = None,
    logs_dir: Path | None = None,
    risk_radar_path: Path | None = None,
    h19_watchlist_path: Path | None = None,
    options_snapshots_dir: Path | None = None,
    evolution_report_path: Path | None = None,
    alpha_state_path: Path | None = None,
    genome_path: Path | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    security_vault: Any = None,
    venue_override: str | None = None,
    futures_ledger_path: Path | None = None,
    leverage_audit_path: Path | None = None,
) -> dict[str, Any]:
    """构建独立一级「风控中心」全量只读聚合快照。"""
    status_payload = build_status_payload(
        status_path=status_path,
        paper_ledger_path=paper_ledger_path,
        live_ledger_path=live_ledger_path,
        validation_path=validation_path,
        kill_switch_path=kill_switch_path,
        logs_dir=logs_dir,
        risk_radar_path=risk_radar_path,
        h19_watchlist_path=h19_watchlist_path,
        options_snapshots_dir=options_snapshots_dir,
        evolution_report_path=evolution_report_path,
        alpha_state_path=alpha_state_path,
        genome_path=genome_path,
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        security_vault=security_vault,
        auto_start_feeds=False,
        venue_override=venue_override,
    )
    rt_cfg = load_runtime_config(runtime_config_path)
    sys_info = status_payload.get("system") if isinstance(status_payload.get("system"), dict) else {}
    status_d = status_payload.get("status") if isinstance(status_payload.get("status"), dict) else {}
    paper_ledger = status_payload.get("paper_ledger") if isinstance(status_payload.get("paper_ledger"), dict) else {}
    risk_radar = status_payload.get("risk_radar") if isinstance(status_payload.get("risk_radar"), dict) else {}
    survival = status_payload.get("survival_discipline") if isinstance(status_payload.get("survival_discipline"), dict) else {}
    paper_prog = status_payload.get("paper_progress") if isinstance(status_payload.get("paper_progress"), dict) else {}
    kill_active = bool(status_payload.get("kill_switch"))

    exposures, max_sym, max_wt_pct, paper_slots_used = _extract_exposures(status_d, paper_ledger, risk_radar)

    # 当日回撤 / 亏损进度（风控微调参数均由 rt_cfg.risk_overrides 承载并配权威默认值）
    ro = rt_cfg.risk_overrides if isinstance(rt_cfg.risk_overrides, dict) else {}
    raw_daily_limit = float(_safe_float(ro.get("daily_loss_limit_pct"), 0.08) or 0.08)
    raw_stop_loss = float(_safe_float(ro.get("intraday_stop_loss_pct"), 0.085) or 0.085)
    raw_max_single = float(_safe_float(ro.get("max_position_pct"), 0.58) or 0.58)
    max_slots = max(1, int(_safe_float(ro.get("max_positions"), 3) or 3))
    max_spread_bps = float(_safe_float(ro.get("max_spread_bps"), 45.0) or 45.0)
    max_quote_age_s = int(_safe_float(ro.get("max_quote_age_s"), 45) or 45)
    max_limit_dev_pct = float(_safe_float(ro.get("max_limit_deviation_pct"), 0.50) or 0.50)
    max_orders_day = int(_safe_float(ro.get("max_orders_per_day"), 0) or 0)
    paper_fee_bps = float(_safe_float(ro.get("paper_fee_bps"), 0.0) or 0.0)
    paper_slip_bps = float(_safe_float(ro.get("paper_slippage_bps"), 0.0) or 0.0)

    daily_limit_pct = round(raw_daily_limit * 100.0, 2)
    stop_loss_pct = round(raw_stop_loss * 100.0, 2)
    max_single_pct = round(raw_max_single * 100.0, 2)

    daily_pnl_pct = _safe_float(status_d.get("daily_return_pct"), None)
    if daily_pnl_pct is None:
        daily_pnl_pct = _safe_float(status_d.get("day_pnl_pct"), None)
    if daily_pnl_pct is None:
        daily_pnl_usd = _safe_float(status_d.get("daily_pnl"), None)
        if daily_pnl_usd is not None:
            cur_equity = _resolve_paper_equity(status_d, paper_ledger)
            if cur_equity > 0:
                start_equity = max(1.0, cur_equity - float(daily_pnl_usd))
                daily_pnl_pct = (float(daily_pnl_usd) / start_equity) * 100.0
            else:
                daily_pnl_pct = 0.0
        else:
            daily_pnl_pct = 0.0
    daily_dd_pct = round(max(0.0, -float(daily_pnl_pct)), 2)

    # L2 加密合约保命锁 + 杠杆审计快照
    fut_ledger = _read_json(Path(futures_ledger_path or FUTURES_PAPER_LEDGER_PATH)) or {}
    lev_audit = _read_json(Path(leverage_audit_path or LEVERAGE_AUDIT_PATH)) or {}
    fut_positions = fut_ledger.get("positions") if isinstance(fut_ledger.get("positions"), dict) else {}
    fut_open_cnt = sum(1 for v in fut_positions.values() if isinstance(v, dict) and abs(_extract_pos_qty(v)) > 1e-12)
    fut_equity = 0.0
    for eq_key in ("equity_usd", "equity", "wallet_balance_usd", "cash"):
        eq_val = _safe_float(fut_ledger.get(eq_key), None)
        if eq_val is not None:
            fut_equity = float(eq_val)
            break
    cur_lev = int(getattr(rt_cfg, "crypto_futures_leverage", DEFAULT_RECOMMENDED_LEVERAGE) or DEFAULT_RECOMMENDED_LEVERAGE)
    lev_mode = str(getattr(rt_cfg, "crypto_leverage_mode", "auto") or "auto")
    crypto_profile = str(getattr(rt_cfg, "crypto_risk_profile", "standard") or "standard")

    # L3 波动率与体制守门
    vol_sig = status_d.get("vol_signal") if isinstance(status_d.get("vol_signal"), dict) else {}
    panic_level = str(vol_sig.get("panic_level") or "CALM").upper()
    vol_mult = _safe_float(vol_sig.get("size_multiplier"), 1.0)
    term_ratio = _safe_float(vol_sig.get("term_ratio"), None)
    regime_info = status_d.get("regime") if isinstance(status_d.get("regime"), dict) else {}
    regime_label = str(regime_info.get("label") or status_d.get("market_regime") or "NORMAL").upper()
    regime_detail = str(regime_info.get("summary") or regime_info.get("reason") or "").strip()

    # L4 实盘持仓风控雷达 & 生存纪律
    radar_alerts = risk_radar.get("alerts") if isinstance(risk_radar.get("alerts"), list) else []
    radar_acct = risk_radar.get("account") if isinstance(risk_radar.get("account"), dict) else {}
    radar_metrics = risk_radar.get("metrics") if isinstance(risk_radar.get("metrics"), dict) else {}
    survival_score = int(round(_safe_float(survival.get("score"), 85.0) or 85.0))
    survival_grade = str(survival.get("grade") or "balanced")
    survival_headline = str(survival.get("headline") or "").strip()
    survival_checks = survival.get("checks") if isinstance(survival.get("checks"), list) else []

    # L5 AI 新闻风险红绿灯
    llm_blk = status_d.get("llm") if isinstance(status_d.get("llm"), dict) else {}
    llm_lights_map = llm_blk.get("lights") if isinstance(llm_blk.get("lights"), dict) else {}
    counts = {"green": 0, "yellow": 0, "red": 0}
    for item in llm_lights_map.values():
        lt = str((item.get("light") if isinstance(item, dict) else item) or "").strip().lower()
        if lt in counts:
            counts[lt] += 1

    # L6 安全金库与不可变红线
    vault_st = sys_info.get("security_vault") if isinstance(sys_info.get("security_vault"), dict) else {}
    vault_enrolled = bool(vault_st.get("enrolled"))
    vault_sealed = bool(vault_st.get("sealed", True))
    vault_emergency = bool(vault_st.get("emergency_locked"))
    totp_enrolled = bool(vault_st.get("totp_enrolled"))

    # 风控拦截与审计事件流水（结合 SQLite WAL 增量索引加速，毫秒级回溯深层事件）
    raw_events = list(status_payload.get("events") or []) if isinstance(status_payload.get("events"), list) else []
    event_index_stats: dict[str, Any] = {"indexed": False, "row_count": 0}
    try:
        eff_logs_dir = Path(logs_dir) if logs_dir is not None else LOGS_DIR
        if eff_logs_dir.is_dir():
            ev_idx = get_event_index(eff_logs_dir)
            idx_events = ev_idx.query_recent(limit=240, auto_sync=True)
            event_index_stats = ev_idx.stats()
            if idx_events:
                seen_keys = {
                    (str(e.get("time") or e.get("ts") or ""), str(e.get("event") or ""), _extract_event_message(e)[:120])
                    for e in raw_events
                    if isinstance(e, dict)
                }
                for ie in idx_events:
                    k = (str(ie.get("time") or ie.get("ts") or ""), str(ie.get("event") or ""), _extract_event_message(ie)[:120])
                    if k not in seen_keys:
                        seen_keys.add(k)
                        raw_events.append(ie)
                raw_events.sort(key=lambda x: str(x.get("time") or x.get("ts") or ""))
    except Exception:  # noqa: BLE001
        pass

    risk_events: list[dict[str, Any]] = []
    for ev in reversed(raw_events):
        if not isinstance(ev, dict):
            continue
        cat = _classify_risk_event(ev)
        if cat is None:
            continue
        data = ev.get("data") if isinstance(ev.get("data"), dict) else {}
        risk_events.append(
            {
                "time": str(ev.get("time") or ev.get("ts") or ""),
                "category": cat,
                "event": str(ev.get("event") or ""),
                "symbol": str(data.get("symbol") or "").upper(),
                "message": _extract_event_message(ev),
            }
        )
        if len(risk_events) >= 60:
            break

    token_health = sys_info.get("schwab_token_health") if isinstance(sys_info.get("schwab_token_health"), dict) else {}
    schwab_token_warn = (
        str(sys_info.get("venue") or rt_cfg.venue).lower() == "schwab"
        and bool(token_health.get("needs_reauth"))
    )

    # 综合风险等级判定
    red_radar = any(str((a or {}).get("level") or "").lower() in {"red", "critical", "high"} for a in radar_alerts if isinstance(a, dict))
    if kill_active or vault_emergency or (daily_limit_pct > 0 and daily_dd_pct >= daily_limit_pct):
        overall_level = "critical"
        headline_cn = "紧急停机或熔断已触发 · 严禁开新仓" if kill_active else "触发风控红线熔断 · 已冻结开新仓"
        headline_en = "Emergency KILL or circuit breaker active · New entries halted"
    elif (
        panic_level == "BACKWARDATION"
        or counts["red"] > 0
        or red_radar
        or (max_single_pct > 0 and max_wt_pct > max_single_pct)
        or (daily_limit_pct > 0 and daily_dd_pct >= daily_limit_pct * 0.65)
        or survival_score < 65
        or schwab_token_warn
    ):
        overall_level = "warn"
        if schwab_token_warn and not (panic_level == "BACKWARDATION" or counts["red"] > 0 or red_radar):
            headline_cn = "嘉信 OAuth2 令牌即将到期或已失效 · 请尽快完成一键重授权以保持行情连通"
            headline_en = "Schwab OAuth2 token expiring or expired · Re-authorize to maintain live feeds"
        else:
            headline_cn = "风控处于警戒降仓态 · 请重点核查集中度、波动率倒挂或 LLM大模型红灯"
            headline_en = "Risk defense elevated · Review concentration, volatility inversion, or LLM red lights"
    else:
        overall_level = "ok"
        headline_cn = "六层纵深风控全链路正常护航 · 所有硬红线均在安全边际内"
        headline_en = "All 6 defense layers nominal · Positions and drawdowns within hard limits"

    sess_info = sys_info.get("session_info") if isinstance(sys_info.get("session_info"), dict) else {}
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "overall": {
            "level": overall_level,
            "score": survival_score,
            "grade": survival_grade,
            "kill_switch": kill_active,
            "headline_cn": headline_cn,
            "headline_en": headline_en,
            "active_domain": str(sys_info.get("active_domain") or rt_cfg.active_domain),
            "venue": str(sys_info.get("venue") or rt_cfg.venue),
            "venue_label": str(sys_info.get("venue_label") or rt_cfg.venue),
            "schwab_token_health": token_health,
        },
        "meters": {
            "slots": {
                "used": paper_slots_used,
                "limit": max_slots,
                "pct": round(min(100.0, paper_slots_used / max_slots * 100.0), 1),
            },
            "concentration": {
                "max_symbol": max_sym,
                "max_weight_pct": max_wt_pct,
                "limit_pct": max_single_pct,
                "pct_of_limit": round(min(100.0, (max_wt_pct / max_single_pct * 100.0) if max_single_pct > 0 else 0.0), 1),
            },
            "daily_drawdown": {
                "current_pct": daily_dd_pct,
                "limit_pct": daily_limit_pct,
                "pct_of_limit": round(min(100.0, (daily_dd_pct / daily_limit_pct * 100.0) if daily_limit_pct > 0 else 0.0), 1),
            },
            "leverage": {
                "mode": lev_mode,
                "current_x": cur_lev,
                "recommended_x": DEFAULT_RECOMMENDED_LEVERAGE,
                "sandbox_cap_x": SANDBOX_DEFAULT_MAX_LEVERAGE,
                "crypto_profile": crypto_profile,
            },
        },
        "layers": {
            "l1_gate": {
                "kill_switch": kill_active,
                "stop_loss_pct": stop_loss_pct,
                "daily_loss_limit_pct": daily_limit_pct,
                "max_positions": max_slots,
                "max_single_position_pct": max_single_pct,
                "max_spread_bps": max_spread_bps,
                "max_quote_age_s": max_quote_age_s,
                "max_limit_deviation_pct": max_limit_dev_pct,
                "max_orders_per_day": max_orders_day,
                "paper_fee_bps": paper_fee_bps,
                "paper_slippage_bps": paper_slip_bps,
                "us_session_mode": str(sys_info.get("us_session_mode") or "23h"),
                "session_phase": str(sess_info.get("session_phase") or ""),
                "session_open": bool(sess_info.get("session_open")),
                "schwab_token_health": token_health,
            },
            "l2_futures": {
                "crypto_risk_profile": crypto_profile,
                "leverage_mode": lev_mode,
                "current_leverage": cur_lev,
                "recommended_leverage": DEFAULT_RECOMMENDED_LEVERAGE,
                "sandbox_max_leverage": SANDBOX_DEFAULT_MAX_LEVERAGE,
                "min_liq_stop_buffer_ratio": MIN_LIQ_STOP_BUFFER_RATIO,
                "max_daily_drawdown_pct": MAX_DAILY_DRAWDOWN_PCT,
                "extreme_funding_8h_pct": EXTREME_FUNDING_8H_PCT,
                "open_futures_positions": fut_open_cnt,
                "futures_equity_usd": round(fut_equity, 2),
                "leverage_audit_verdict": str(lev_audit.get("verdict") or ""),
                "leverage_audit_summary": str(lev_audit.get("summary") or ""),
            },
            "l3_regime": {
                "panic_level": panic_level,
                "size_multiplier": round(float(vol_mult if vol_mult is not None else 1.0), 3),
                "term_ratio": round(float(term_ratio), 3) if term_ratio is not None else None,
                "regime_label": regime_label,
                "regime_detail": regime_detail,
                "strategy_mode": str(status_d.get("strategy_mode") or rt_cfg.strategy_mode),
            },
            "l4_radar": {
                "survival_score": survival_score,
                "survival_grade": survival_grade,
                "survival_headline": survival_headline,
                "survival_checks": survival_checks[:6],
                "radar_ready": bool(risk_radar),
                "radar_alert_count": len(radar_alerts),
                "radar_alerts": radar_alerts[:8],
                "radar_equity_usd": _safe_float(radar_acct.get("equity"), None),
                "radar_cash_usd": _safe_float(radar_acct.get("cash"), None),
                "radar_margin_usd": _safe_float(radar_acct.get("margin_borrowed"), 0.0) or 0.0,
                "effective_n": _safe_float(radar_metrics.get("effective_n"), None),
                "top_symbol": max_sym,
                "top_weight_pct": max_wt_pct,
            },
            "l5_llm": {
                "enabled": bool(sys_info.get("llm_enabled", True)),
                "provider": str(sys_info.get("llm_provider") or rt_cfg.llm_provider),
                "model": str(sys_info.get("llm_model") or rt_cfg.resolved_llm_model()),
                "configured": bool(sys_info.get("llm_configured")),
                "reachable": sys_info.get("llm_reachable"),
                "last_error": str(llm_blk.get("last_error") or ""),
                "spent_usd": round(float(sys_info.get("llm_spent_usd") or 0.0), 4),
                "cap_usd": round(float(sys_info.get("llm_cost_cap_usd") or rt_cfg.llm_cost_cap_usd), 2),
                "counts": counts,
            },
            "l6_security": {
                "vault_enrolled": vault_enrolled,
                "vault_sealed": vault_sealed,
                "emergency_locked": vault_emergency,
                "totp_enrolled": totp_enrolled,
                "live_credentials_ready": bool(sys_info.get("live_credentials_ready")),
                "paper_days": int(paper_prog.get("calendar_days") or paper_prog.get("days") or 0),
                "paper_trading_days": int(paper_prog.get("trading_days") or 0),
                "immutable_live_rules": {
                    "max_live_capital_usd": 100.0,
                    "zero_margin_ratio": 1.0,
                    "whole_shares_only": True,
                    "min_paper_days": 90,
                    "min_paper_trading_days": 60,
                },
            },
        },
        "exposures": exposures[:40],
        "risk_events": risk_events,
        "event_index": event_index_stats,
        "quick_config": {
            "max_positions": max_slots,
            "max_position_pct": round(raw_max_single, 4),
            "intraday_stop_loss_pct": round(raw_stop_loss, 4),
            "daily_loss_limit_pct": round(raw_daily_limit, 4),
            "max_spread_bps": max_spread_bps,
            "max_quote_age_s": max_quote_age_s,
        },
    }


__all__ = ["build_risk_center_payload"]
