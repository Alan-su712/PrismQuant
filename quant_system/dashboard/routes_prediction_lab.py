"""预测市场 (Polymarket / Binance Short) 与全自动调度器状态路由处理器。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from quant_system.dashboard.status_builder import _read_json, _safe_float
from quant_system.engine.journal import sanitize_text
from quant_system.paths import (
    PAPER_LEDGER_PATH,
    PREDICTION_PAPER_LEDGER_PATH as _ORIG_PRED_LEDGER_PATH,
    PREDICTION_SCAN_PATH as _ORIG_PRED_SCAN_PATH,
)
from quant_system.runtime_config import (
    UserRuntimeConfig,
    load_runtime_config,
    update_runtime_config_atomic,
)

PREDICTION_LAB_GET_PATHS: frozenset[str] = frozenset({
    "/api/prediction/overview",
    "/api/prediction/route-a/status",
    "/api/autopilot/status",
    "/api/autopilot/center",
})

PREDICTION_LAB_POST_PATHS: frozenset[str] = frozenset({
    "/api/prediction/scan",
    "/api/prediction/paper-bet",
    "/api/prediction/auto-toggle",
    "/api/prediction/backtest",
    "/api/prediction/arb-scan",
    "/api/prediction/arb-execute",
    "/api/prediction/clob-preview",
    "/api/prediction/binance/probe",
    "/api/prediction/reset",
    "/api/prediction/close-early",
    "/api/autopilot/control",
    "/api/autopilot/run",
})


def _resolved_pred_scan_path() -> Path:
    srv_mod = sys.modules.get("quant_system.dashboard.server")
    if srv_mod is not None:
        return Path(getattr(srv_mod, "PREDICTION_SCAN_PATH", _ORIG_PRED_SCAN_PATH))
    return _ORIG_PRED_SCAN_PATH


def _resolved_pred_ledger_override() -> Path | None:
    srv_mod = sys.modules.get("quant_system.dashboard.server")
    if srv_mod is not None:
        cand = getattr(srv_mod, "PREDICTION_PAPER_LEDGER_PATH", _ORIG_PRED_LEDGER_PATH)
        if cand != _ORIG_PRED_LEDGER_PATH:
            return Path(cand)
    return None


def _get_autopilot_orch(srv: Any) -> Any:
    from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator

    return get_autopilot_orchestrator(
        runtime_config_path=srv.runtime_config_path,
        secrets_path=srv.secrets_path,
        kill_switch_path=srv.kill_switch_path,
        risk_radar_path=srv.resolved_risk_radar_path(),
        options_snapshots_dir=srv.options_snapshots_dir,
        paper_ledger_path=srv.paper_ledger_path or PAPER_LEDGER_PATH,
        h19_watchlist_path=srv.h19_watchlist_path,
    )


def _build_autopilot_center_payload(orch: Any, *, domain: str | None) -> dict[str, Any]:
    payload = orch.get_status(domain=domain)
    dual_ws: dict[str, Any] = {}
    try:
        from quant_system.prediction.dual_ws_feed import get_global_dual_ws

        dual_ws = dict(get_global_dual_ws(auto_start=False).snapshot() or {})
    except Exception:  # noqa: BLE001
        dual_ws = {}
    payload["dual_ws"] = dual_ws
    return payload


def handle_prediction_lab_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path in {"/api/autopilot/status", "/api/autopilot/center"}:
        try:
            dom = str((qs.get("domain") or [""])[0] or "").strip().lower() or None
            orch = _get_autopilot_orch(srv)
            data = _build_autopilot_center_payload(orch, domain=dom) if path == "/api/autopilot/center" else orch.get_status(domain=dom)
            handler._send_json(data, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取全自动调度器状态异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/overview":
        try:
            from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator
            from quant_system.prediction.auto_runner import get_prediction_auto_runner
            from quant_system.prediction.calibration_engine import (
                compute_online_brier_guard,
                load_prediction_calibration_report,
            )
            from quant_system.prediction.clob_live_executor import evaluate_prediction_live_gate
            from quant_system.prediction.combinatorial_arb import load_combinatorial_arb_scan
            from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger
            from quant_system.prediction.slow_lp_maker import load_slow_lp_state
            from quant_system.prediction.superforecaster import refresh_scan_rows_zh
            from quant_system.prediction.tail_carry import load_tail_carry_scan
            from quant_system.secrets_store import get_secret_masked

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            p_scan = refresh_scan_rows_zh(_read_json(_resolved_pred_scan_path()))
            p_ledger = load_prediction_paper_ledger(
                _resolved_pred_ledger_override(),
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            auto_runner = get_prediction_auto_runner(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            auto_st = auto_runner.get_status(rt_cfg)
            brier_guard = compute_online_brier_guard(p_ledger)
            cal_report = load_prediction_calibration_report()
            arb_scan = load_combinatorial_arb_scan()
            live_gate_polymarket = evaluate_prediction_live_gate(
                ledger_state=p_ledger,
                auto_status=auto_st,
                cfg=rt_cfg,
                secrets_path=srv.secrets_path,
                provider="polymarket",
            )
            live_gate_binance = evaluate_prediction_live_gate(
                ledger_state=p_ledger,
                auto_status=auto_st,
                cfg=rt_cfg,
                secrets_path=srv.secrets_path,
                provider="binance_prediction",
            )
            active_pred_prov = str(getattr(rt_cfg, "prediction_live_provider", "polymarket") or "polymarket").strip().lower()
            if active_pred_prov not in {"polymarket", "binance_prediction"}:
                active_pred_prov = "polymarket"
            live_gate = live_gate_binance if active_pred_prov == "binance_prediction" else live_gate_polymarket
            pred_creds = {
                "provider": active_pred_prov,
                "polymarket_private_key": get_secret_masked(
                    "polymarket_private_key",
                    env_var="POLYMARKET_PRIVATE_KEY",
                    path=srv.secrets_path,
                ),
                "polymarket_funder_address": get_secret_masked(
                    "polymarket_funder_address",
                    env_var="POLYMARKET_FUNDER_ADDRESS",
                    path=srv.secrets_path,
                ),
                "binance_api_key": get_secret_masked(
                    "binance_api_key",
                    env_var="BINANCE_API_KEY",
                    path=srv.secrets_path,
                ),
                "binance_api_secret": get_secret_masked(
                    "binance_api_secret",
                    env_var="BINANCE_API_SECRET",
                    path=srv.secrets_path,
                ),
            }
            orch = get_autopilot_orchestrator(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                kill_switch_path=srv.kill_switch_path,
            )
            cached_preview = orch.get_cached_payload("pred_clob_preview")
            tail_carry_doc = orch.get_cached_payload("pred_tail_carry") or load_tail_carry_scan()
            slow_lp_doc = orch.get_cached_payload("pred_slow_lp_maker") or load_slow_lp_state()
            autopilot_st = orch.get_status()
            handler._send_json(
                {
                    "ok": True,
                    "config": {
                        "prediction_paper_capital_usd": rt_cfg.prediction_paper_capital_usd,
                        "prediction_min_edge_pct": rt_cfg.prediction_min_edge_pct,
                        "prediction_kelly_fraction": rt_cfg.prediction_kelly_fraction,
                        "prediction_horizon": rt_cfg.prediction_horizon,
                        "prediction_auto_enabled": rt_cfg.prediction_auto_enabled,
                        "prediction_auto_interval_sec": rt_cfg.prediction_auto_interval_sec,
                        "prediction_auto_min_edge_pct": rt_cfg.prediction_auto_min_edge_pct,
                        "prediction_auto_max_open": rt_cfg.prediction_auto_max_open,
                        "prediction_early_tp_prob": rt_cfg.prediction_early_tp_prob,
                        "prediction_daily_loss_cap_pct": rt_cfg.prediction_daily_loss_cap_pct,
                        "prediction_max_stake_usd": rt_cfg.prediction_max_stake_usd,
                        "prediction_require_clob_l2": rt_cfg.prediction_require_clob_l2,
                        "prediction_strategy_profile": rt_cfg.prediction_strategy_profile,
                        "prediction_alpha_mode": rt_cfg.prediction_alpha_mode,
                        "prediction_allow_mid_sl": rt_cfg.prediction_allow_mid_sl,
                        "prediction_risk_free_rate_pct": rt_cfg.prediction_risk_free_rate_pct,
                        "prediction_short_shadow_only": rt_cfg.prediction_short_shadow_only,
                        "prediction_live_enabled": rt_cfg.prediction_live_enabled,
                        "prediction_live_provider": active_pred_prov,
                        "live_manual_acknowledged_at": rt_cfg.live_manual_acknowledged_at,
                    },
                    "scan": p_scan,
                    "ledger": p_ledger,
                    "auto_status": auto_st,
                    "brier_guard": brier_guard,
                    "calibration_report": cal_report,
                    "arb_scan": arb_scan,
                    "tail_carry_scan": tail_carry_doc,
                    "slow_lp_state": slow_lp_doc,
                    "pillar_breakdown": live_gate.get("pillar_breakdown") or {},
                    "live_gate": live_gate,
                    "live_gates": {
                        "polymarket": live_gate_polymarket,
                        "binance_prediction": live_gate_binance,
                    },
                    "prediction_credentials": pred_creds,
                    "clob_preview": cached_preview,
                    "autopilot_status": autopilot_st,
                },
                200,
                enable_etag=True,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取预测交易状态异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/route-a/status":
        try:
            from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator
            from quant_system.paths import (
                PREDICTION_ARB_SCAN_PATH,
                PREDICTION_DERIBIT_SCAN_PATH,
                PREDICTION_SLOW_LP_STATE_PATH,
                PREDICTION_TAIL_CARRY_SCAN_PATH,
            )
            from quant_system.prediction.prediction_ledger import (
                load_prediction_paper_ledger,
                summarize_ledger_by_pillar,
            )
            from quant_system.prediction.slow_lp_maker import load_slow_lp_state
            from quant_system.prediction.tail_carry import load_tail_carry_scan

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            orch = get_autopilot_orchestrator(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                kill_switch_path=srv.kill_switch_path,
            )
            deribit_doc = orch.get_cached_payload("pred_deribit_surface") or _read_json(PREDICTION_DERIBIT_SCAN_PATH) or {}
            slow_lp_doc = orch.get_cached_payload("pred_slow_lp_maker") or load_slow_lp_state(PREDICTION_SLOW_LP_STATE_PATH)
            tail_carry_doc = orch.get_cached_payload("pred_tail_carry") or load_tail_carry_scan(PREDICTION_TAIL_CARRY_SCAN_PATH)
            mind_doc: dict[str, Any] = {}
            arb_doc = orch.get_cached_payload("pred_arb_radar") or _read_json(PREDICTION_ARB_SCAN_PATH) or {}
            ledger_st = load_prediction_paper_ledger(
                _resolved_pred_ledger_override(),
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            rf_apy = float(getattr(rt_cfg, "prediction_risk_free_rate_pct", 4.5) or 4.5)
            pillar_breakdown = summarize_ledger_by_pillar(
                ledger_st,
                risk_free_apy_pct=rf_apy,
                slow_lp_state=slow_lp_doc,
            )

            pillar_counts: dict[str, dict[str, Any]] = {
                "DERIBIT_SURFACE": {"open": 0, "stake_usd": 0.0},
                "TAIL_CARRY": {"open": 0, "stake_usd": 0.0},
                "PRISM_MIND_AUTO": {"open": 0, "stake_usd": 0.0},
                "LEGACY_5M": {"open": 0, "stake_usd": 0.0},
                "MANUAL": {"open": 0, "stake_usd": 0.0},
            }
            for pos in ledger_st.get("positions") or []:
                if not isinstance(pos, dict):
                    continue
                pl = str(pos.get("strategy_pillar") or "").strip().upper()
                if not pl:
                    em = str(pos.get("entry_mode") or "").strip().upper()
                    if em == "MANUAL":
                        pl = "MANUAL"
                    elif pos.get("is_crypto_short"):
                        pl = "LEGACY_5M"
                    else:
                        pl = "MANUAL"
                bucket = pillar_counts.setdefault(pl, {"open": 0, "stake_usd": 0.0})
                bucket["open"] += 1
                bucket["stake_usd"] = round(float(bucket["stake_usd"]) + float(pos.get("stake_usd") or 0.0), 2)

            open_arbs = [b for b in (ledger_st.get("arb_baskets") or []) if str(b.get("status") or "OPEN") == "OPEN"]
            pillar_counts["ARB_COMPLETE_SET"] = {
                "open": len(open_arbs),
                "stake_usd": round(sum(float(b.get("cost_usd") or 0.0) for b in open_arbs), 2),
            }

            handler._send_json(
                {
                    "ok": True,
                    "alpha_mode": rt_cfg.prediction_alpha_mode,
                    "allow_mid_sl": rt_cfg.prediction_allow_mid_sl,
                    "prediction_risk_free_rate_pct": rf_apy,
                    "prediction_short_shadow_only": bool(getattr(rt_cfg, "prediction_short_shadow_only", True)),
                    "auto_enabled": rt_cfg.prediction_auto_enabled,
                    "deribit_surface": deribit_doc,
                    "tail_carry": tail_carry_doc,
                    "slow_lp": slow_lp_doc,
                    "prism_mind": mind_doc,
                    "combinatorial_arb": {
                        "events_scanned": int(arb_doc.get("events_scanned") or 0),
                        "clob_books_loaded": int(arb_doc.get("clob_books_loaded") or 0),
                        "executable_count": sum(
                            1 for o in (arb_doc.get("opportunities") or [])
                            if isinstance(o, dict) and o.get("executable") and o.get("complete_event_verified", True)
                            and (o.get("max_days_to_expiry") is None or float(o["max_days_to_expiry"]) <= 14.0)
                        ),
                        "opportunities": list(arb_doc.get("opportunities") or [])[:10],
                    },
                    "pillar_positions": pillar_counts,
                    "pillar_breakdown": pillar_breakdown,
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取 Route A 多支柱状态失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    return False


def handle_prediction_lab_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/prediction/scan":
        try:
            from quant_system.prediction.superforecaster import scan_prediction_opportunities

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            use_llm = bool(body.get("use_llm", False))
            limit = max(1, min(60, int(_safe_float(body.get("limit"), 24.0) or 24)))
            horizon = str(body.get("horizon") or rt_cfg.prediction_horizon or "near_60d").strip().lower()
            if horizon == "route_a_events":
                horizon = "near_60d"
            if horizon not in {"crypto_5m15m", "binance", "near_60d", "all"}:
                horizon = "near_60d"
            query = str(body.get("query") or "").strip()[:80]
            if horizon != rt_cfg.prediction_horizon:
                def _pred_horizon_mut(cfg: UserRuntimeConfig) -> None:
                    cfg.prediction_horizon = horizon

                update_runtime_config_atomic(_pred_horizon_mut, srv.runtime_config_path)
            res = scan_prediction_opportunities(
                limit=limit,
                use_llm=use_llm,
                horizon=horizon,
                query=query,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            handler._send_json({"ok": True, "scan": res}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"预测市场扫描失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/paper-bet":
        try:
            from quant_system.prediction.prediction_ledger import PredictionPaperLedger

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            ledger = PredictionPaperLedger(
                _resolved_pred_ledger_override(),
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            scan_doc = _read_json(_resolved_pred_scan_path()) or {}
            rows_scan = list(scan_doc.get("rows") or [])
            deribit_rows: list[dict[str, Any]] = []
            try:
                from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator
                from quant_system.paths import PREDICTION_DERIBIT_SCAN_PATH

                orch = get_autopilot_orchestrator(
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                    kill_switch_path=srv.kill_switch_path,
                )
                der_doc = orch.get_cached_payload("pred_deribit_surface") or _read_json(PREDICTION_DERIBIT_SCAN_PATH) or {}
                for dr in list(der_doc.get("rows") or []):
                    item = dict(dr)
                    item.setdefault("strategy_pillar", "DERIBIT_SURFACE")
                    item.setdefault("is_crypto_short", False)
                    deribit_rows.append(item)
            except Exception:  # noqa: BLE001
                deribit_rows = []
            alpha_mode = str(getattr(rt_cfg, "prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha").lower()
            rows_all = (deribit_rows + rows_scan) if alpha_mode == "route_a_multi_alpha" else (rows_scan + deribit_rows)
            target_id = str(body.get("market_id") or "").strip()
            req_side = str(body.get("side") or "").strip().upper()
            row = None
            for r in rows_all:
                if target_id and str(r.get("market_id")) == target_id:
                    row = r
                    break
            if row is None and not target_id:
                for r in rows_all:
                    if r.get("action") in {"BET_YES", "BET_NO"} and float(r.get("suggested_stake_usd") or 0) > 0.5:
                        row = r
                        break
            if row is None:
                if not rows_all:
                    msg = "当前暂无事件盘口扫描数据，请先点击「刷新扫描」等待 1–2 秒后再试。"
                else:
                    min_edge_req = float(scan_doc.get("min_edge_pct") or rt_cfg.prediction_auto_min_edge_pct or 3.5)
                    best_r = max(rows_all, key=lambda x: float(x.get("net_edge_pct") or -999.0))
                    best_sym = str(best_r.get("underlying_symbol") or best_r.get("question_zh") or best_r.get("question") or best_r.get("market_id") or "").replace("USDT", "")[:48]
                    best_edge = float(best_r.get("net_edge_pct") or 0.0)
                    msg = (
                        f"已扫描 {len(rows_all)} 场实时事件盘口，当前最高扣费净优势为 {best_sym} {best_edge:+.2f}%"
                        f"（未达到自动开仓门槛 ≥{min_edge_req:.1f}% 或赔率走廊条件），系统暂观望；"
                        "如需手动测试下单，可直接点击下方任意事件卡片上的「买 YES」或「买 NO」。"
                    )
                handler._send_json(
                    {"ok": False, "code": "NO_QUALIFYING_EDGE", "error": msg},
                    400,
                )
                return True
            if req_side in {"YES", "BET_YES", "UP"}:
                side = "BET_YES"
            elif req_side in {"NO", "BET_NO", "DOWN"}:
                side = "BET_NO"
            else:
                side = str(row.get("action") or "BET_YES")
                if side == "PASS":
                    side = (
                        "BET_YES"
                        if float(row.get("calibrated_prob_yes") or 0.5) >= float(row.get("market_prob_yes") or 0.5)
                        else "BET_NO"
                    )
            mkt_yes = float(row.get("market_prob_yes") or 0.5)
            mkt_no = float(row.get("market_prob_no") if row.get("market_prob_no") is not None else max(0.01, min(0.99, 1.0 - mkt_yes)))
            cal_yes = float(row.get("calibrated_prob_yes") or mkt_yes)
            cal_no = float(row.get("calibrated_prob_no") if row.get("calibrated_prob_no") is not None else max(0.01, min(0.99, 1.0 - cal_yes)))
            cal_side = cal_yes if side == "BET_YES" else cal_no
            stake = float(body.get("stake_usd") or row.get("suggested_stake_usd") or 20.0)
            row_act = str(row.get("action") or "")
            if side == "BET_YES":
                entry_p = float(
                    row.get("clob_best_ask_yes")
                    or (row.get("entry_price_prob") if row_act == "BET_YES" else None)
                    or mkt_yes
                    or 0.5
                )
            else:
                entry_p = float(
                    row.get("clob_best_ask_no")
                    or (row.get("entry_price_prob") if row_act == "BET_NO" else None)
                    or mkt_no
                    or 0.5
                )
            out = ledger.place_paper_bet(
                market_id=str(row.get("market_id")),
                question=str(row.get("question_zh") or row.get("question") or ""),
                side=side,
                entry_prob=entry_p,
                calibrated_prob_side=cal_side,
                stake_usd=stake,
                extra_meta={
                    "is_crypto_short": bool(row.get("is_crypto_short")),
                    "strategy_pillar": str(row.get("strategy_pillar") or ("DERIBIT_SURFACE" if row.get("payoff_type") else "MANUAL_EVENT")),
                    "entry_mode": "MANUAL_EVENT_CARD",
                    "payoff_type": row.get("payoff_type"),
                    "event_start_utc": row.get("event_start_utc"),
                    "end_date": row.get("end_date"),
                    "underlying_symbol": row.get("underlying_symbol") or row.get("asset"),
                    "short_interval_sec": row.get("short_interval_sec"),
                    "outcome_yes": row.get("outcome_yes"),
                    "outcome_no": row.get("outcome_no"),
                    "venue": row.get("venue") or "polymarket",
                    "clob_token_yes": row.get("clob_token_yes"),
                    "clob_token_no": row.get("clob_token_no"),
                    "clob_token_id": row.get("clob_token_yes" if side == "BET_YES" else "clob_token_no"),
                    "book_source": row.get("book_source"),
                    "entry_slippage_bps": row.get("entry_slippage_bps"),
                },
            )
            handler._send_json(out, 200 if out.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"预测模拟建仓失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/auto-toggle":
        try:
            from quant_system.prediction.auto_runner import get_prediction_auto_runner

            def _auto_toggle_mut(cfg: UserRuntimeConfig) -> None:
                if "enabled" in body:
                    cfg.prediction_auto_enabled = bool(body.get("enabled"))
                elif "alpha_mode" not in body and "allow_mid_sl" not in body:
                    cfg.prediction_auto_enabled = not bool(cfg.prediction_auto_enabled)
                if "alpha_mode" in body and body.get("alpha_mode") is not None:
                    cfg.prediction_alpha_mode = str(body.get("alpha_mode")).strip().lower()
                if "allow_mid_sl" in body and body.get("allow_mid_sl") is not None:
                    cfg.prediction_allow_mid_sl = bool(body.get("allow_mid_sl"))
                if "interval_sec" in body and body.get("interval_sec") is not None:
                    cfg.prediction_auto_interval_sec = int(_safe_float(body.get("interval_sec"), 1.0) or 1)
                if "min_edge_pct" in body and body.get("min_edge_pct") is not None:
                    cfg.prediction_auto_min_edge_pct = float(_safe_float(body.get("min_edge_pct"), 5.0) or 5.0)
                if "max_open_positions" in body and body.get("max_open_positions") is not None:
                    cfg.prediction_auto_max_open = int(_safe_float(body.get("max_open_positions"), 4.0) or 4)
                if "early_tp_prob" in body and body.get("early_tp_prob") is not None:
                    cfg.prediction_early_tp_prob = float(_safe_float(body.get("early_tp_prob"), 0.86) or 0.86)
                if "daily_loss_cap_pct" in body and body.get("daily_loss_cap_pct") is not None:
                    cfg.prediction_daily_loss_cap_pct = float(_safe_float(body.get("daily_loss_cap_pct"), 15.0) or 15.0)
                if "require_clob_l2" in body and body.get("require_clob_l2") is not None:
                    cfg.prediction_require_clob_l2 = bool(body.get("require_clob_l2"))
                cfg.__post_init__()

            updated_cfg = update_runtime_config_atomic(_auto_toggle_mut, srv.runtime_config_path)
            runner = get_prediction_auto_runner(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            auto_st = runner.sync_with_config(updated_cfg)
            handler._send_json({"ok": True, "auto_status": auto_st}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"切换预测自治引擎失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/backtest":
        try:
            from quant_system.prediction.calibration_engine import run_crypto_5m_walkforward_backtest

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            sym = str(body.get("symbol") or "BTCUSDT").strip().upper()
            if sym not in {"BTCUSDT", "ETHUSDT", "SOLUSDT", "XRPUSDT", "BNBUSDT", "DOGEUSDT"}:
                sym = "BTCUSDT"
            windows = max(40, min(600, int(_safe_float(body.get("windows"), 240.0) or 240)))
            min_edge = max(
                1.0,
                min(20.0, float(_safe_float(body.get("min_edge_pct"), float(rt_cfg.prediction_auto_min_edge_pct)) or 5.0)),
            )
            slip_bps = max(0.0, min(500.0, float(_safe_float(body.get("slippage_bps"), 120.0) or 120.0)))
            report = run_crypto_5m_walkforward_backtest(
                symbol=sym,
                windows=windows,
                min_edge_pct=min_edge,
                slippage_bps=slip_bps,
                kelly_fraction=rt_cfg.prediction_kelly_fraction,
                initial_capital_usd=rt_cfg.prediction_paper_capital_usd,
            )
            handler._send_json(report, 200 if report.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"5m 历史回测执行失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/arb-scan":
        try:
            from quant_system.prediction.combinatorial_arb import scan_combinatorial_arbitrage

            max_ev = max(10, min(60, int(_safe_float(body.get("max_events"), 40.0) or 40)))
            target_usd = max(10.0, min(1000.0, float(_safe_float(body.get("target_stake_usd"), 100.0) or 100.0)))
            fee_bps = max(0.0, min(200.0, float(_safe_float(body.get("fee_bps"), 40.0) or 40.0)))
            res = scan_combinatorial_arbitrage(
                max_events=max_ev,
                target_stake_usd=target_usd,
                fee_bps=fee_bps,
                secrets_path=srv.secrets_path,
            )
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"组合结构性套利扫描失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/arb-execute":
        try:
            from quant_system.prediction.combinatorial_arb import load_combinatorial_arb_scan
            from quant_system.prediction.prediction_ledger import PredictionPaperLedger

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            arb_id = str(body.get("arb_id") or "").strip()
            stake_usd = max(5.0, min(200.0, float(_safe_float(body.get("stake_usd"), 50.0) or 50.0)))
            scan_doc = load_combinatorial_arb_scan() or {}
            target = next((o for o in (scan_doc.get("opportunities") or []) if str(o.get("arb_id")) == arb_id), None)
            if target is None:
                handler._send_json({"ok": False, "error": "未找到对应的组合套利机会，请先刷新组合套利雷达"}, 404)
                return True
            cost_u = float(target.get("cost_per_unit") or 1.0)
            units = round(stake_usd / max(0.05, cost_u), 4)
            ledger = PredictionPaperLedger(
                _resolved_pred_ledger_override(),
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            out = ledger.place_paper_arb_basket(
                arb_id=arb_id,
                arb_type=str(target.get("arb_type") or "COMPLETE_SET_YES"),
                title=str(target.get("title") or arb_id),
                legs=list(target.get("legs") or []),
                bundle_units=units,
                guaranteed_payout_per_unit=float(target.get("guaranteed_payout_per_unit") or 1.0),
            )
            handler._send_json(out, 200 if out.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"成套模拟建仓失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/clob-preview":
        try:
            from quant_system.prediction.clob_live_executor import preview_or_submit_clob_maker_order

            scan_doc = _read_json(_resolved_pred_scan_path()) or {}
            target_id = str(body.get("market_id") or "").strip()
            side = str(body.get("side") or "BUY").strip().upper()
            user_stake_cap = max(1.0, float(load_runtime_config().prediction_max_stake_usd))
            stake_usd = max(1.0, min(user_stake_cap, float(_safe_float(body.get("stake_usd"), 10.0) or 10.0)))
            row = None
            for r in scan_doc.get("rows") or []:
                if target_id and str(r.get("market_id")) == target_id:
                    row = r
                    break
            if row is None and (scan_doc.get("rows") or []):
                row = (scan_doc.get("rows") or [])[0]
            token_id = str(body.get("token_id") or (row.get("clob_token_yes") if isinstance(row, dict) else "") or "0")
            best_bid = float(
                _safe_float(body.get("best_bid"), (row.get("clob_best_bid_yes") if isinstance(row, dict) else 0.49))
                or 0.49
            )
            best_ask = float(
                _safe_float(body.get("best_ask"), (row.get("clob_best_ask_yes") if isinstance(row, dict) else 0.51))
                or 0.51
            )
            out = preview_or_submit_clob_maker_order(
                token_id=token_id,
                side=side,
                best_bid=best_bid,
                best_ask=best_ask,
                stake_usd=stake_usd,
                post_only=True,
                dry_run=True,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"EIP-712 预检生成失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/reset":
        try:
            from quant_system.prediction.auto_runner import get_prediction_auto_runner
            from quant_system.prediction.prediction_ledger import PredictionPaperLedger

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            raw_cap = body.get("capital_usd")
            cap = (
                round(min(1_000_000.0, max(20.0, float(raw_cap))), 2)
                if (raw_cap is not None and str(raw_cap).strip() != "")
                else float(rt_cfg.prediction_paper_capital_usd)
            )
            if raw_cap is not None and str(raw_cap).strip() != "":
                def _pred_reset_mut(cfg: UserRuntimeConfig) -> None:
                    cfg.prediction_paper_capital_usd = cap

                update_runtime_config_atomic(_pred_reset_mut, srv.runtime_config_path)
            ledger = PredictionPaperLedger(_resolved_pred_ledger_override(), initial_capital=cap)
            st = ledger.reset(initial_capital=cap)
            runner = get_prediction_auto_runner(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            with runner._lock:
                runner._status["auto_entries"] = 0
                runner._status["early_exits"] = 0
                runner._status["auto_settlements"] = 0
                runner._status["daily_loss_halted"] = False
                runner._status["recent_logs"] = []
                runner._save_status()
            archived_mem = ""
            try:
                from quant_system.prediction.slow_lp_maker import reset_slow_lp_state

                reset_slow_lp_state()
            except Exception:  # noqa: BLE001
                pass
            handler._send_json(
                {"ok": True, "ledger": st, "capital_usd": cap, "archived_memory_path": archived_mem},
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"重置预测模拟账本失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/close-early":
        try:
            from quant_system.prediction.polymarket_client import PolymarketClient, simulate_clob_fill
            from quant_system.prediction.prediction_ledger import PredictionPaperLedger

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            ledger = PredictionPaperLedger(
                _resolved_pred_ledger_override(),
                initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            target_id = str(body.get("market_id") or "").strip()
            reason = str(body.get("reason") or "MANUAL_EARLY_EXIT").strip()[:120]
            if not target_id:
                handler._send_json({"ok": False, "error": "缺少目标合约 market_id"}, 400)
                return True
            pos = next((p for p in (ledger.state.get("positions") or []) if str(p.get("market_id")) == target_id), None)
            if pos is None:
                handler._send_json({"ok": False, "error": "未找到对应的活跃预测持仓"}, 404)
                return True

            side = str(pos.get("side") or "YES").upper()
            exit_prob = float(pos.get("current_prob") or pos.get("entry_prob") or 0.5)
            exit_slip_bps = 0.0
            bk_src = str(pos.get("mtm_book_source") or "MTM_FALLBACK")

            tok_id = str(
                pos.get("clob_token_id")
                or (pos.get("clob_token_yes") if side == "YES" else pos.get("clob_token_no"))
                or ""
            ).strip()
            if tok_id and not body.get("exit_prob"):
                try:
                    pclient = PolymarketClient.from_runtime(secrets_path=srv.secrets_path, timeout=3.0)
                    bk = pclient.fetch_clob_book(tok_id, timeout=2.5)
                    if bk:
                        fill = simulate_clob_fill(bk, side="SELL", shares=float(pos.get("shares") or 1.0))
                        if (
                            fill.get("ok")
                            and float(fill.get("vwap_price") or 0.0) >= 0.01
                            and float(fill.get("depth_usd") or 0.0) >= 5.0
                        ):
                            exit_prob = float(fill["vwap_price"])
                            exit_slip_bps = float(fill.get("slippage_bps") or 0.0)
                            bk_src = "CLOB_L2"
                        else:
                            handler._send_json(
                                {"ok": False, "error": "当前 CLOB 买盘无有效承接深度（无法盘中提前卖出），请等待到期结算"},
                                400,
                            )
                            return True
                except Exception:  # noqa: BLE001
                    pass
            if body.get("exit_prob") is not None:
                forced_p = _safe_float(body.get("exit_prob"), None)
                if forced_p is not None and 0.01 <= forced_p <= 0.99:
                    exit_prob = forced_p
                    bk_src = "USER_QUOTE"

            out = ledger.close_position_early(
                market_id=target_id,
                exit_prob=exit_prob,
                reason=reason,
                exit_slippage_bps=exit_slip_bps,
                book_source=bk_src,
            )
            handler._send_json(out, 200 if out.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"盘中提前平仓失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/autopilot/control":
        try:
            orch = _get_autopilot_orch(srv)
            action = str(body.get("action") or "").strip().lower()
            job_id = str(body.get("job_id") or "").strip()
            dom = str(body.get("domain") or "").strip().lower() or None

            if action in {"pause_job", "resume_job", "run_now"} and not job_id:
                handler._send_json({"ok": False, "error": "缺少必填参数 job_id"}, 400)
                return True
            if action in {"pause_domain", "resume_domain", "run_domain_now"} and not dom:
                handler._send_json({"ok": False, "error": "缺少必填参数 domain"}, 400)
                return True

            if action == "pause_job":
                out = orch.pause_job(job_id)
            elif action == "resume_job":
                out = orch.resume_job(job_id)
            elif action == "run_now":
                out = orch.run_job_now(job_id)
            elif action == "pause_domain":
                out = orch.pause_domain(dom or "")
            elif action == "resume_domain":
                out = orch.resume_domain(dom or "")
            elif action == "run_domain_now":
                out = orch.run_domain_now(dom or "")
            elif action == "pause_all":
                out = orch.pause_all()
            elif action == "resume_all":
                out = orch.resume_all()
            elif action == "set_mind_auto_llm":
                out = orch.set_mind_auto_llm(bool(body.get("enabled")))
            elif action == "set_mind_debate_llm":
                out = orch.set_mind_debate_llm(bool(body.get("enabled")))
            else:
                handler._send_json({"ok": False, "error": f"不支持的调度指令: {action or '--'}"}, 400)
                return True

            if not out.get("ok"):
                handler._send_json(out, 400)
                return True
            out["center"] = _build_autopilot_center_payload(orch, domain=dom)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"调度控制执行异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/autopilot/run":
        try:
            orch = _get_autopilot_orch(srv)
            job_id = str(body.get("job_id") or "").strip()
            dom = str(body.get("domain") or "").strip().lower() or None
            if not job_id:
                handler._send_json({"ok": False, "error": "缺少必填参数 job_id"}, 400)
                return True
            out = orch.run_job_now(job_id)
            if not out.get("ok"):
                handler._send_json(out, 400)
                return True
            out["center"] = _build_autopilot_center_payload(orch, domain=dom)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"单任务手动触发异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/binance/probe":
        try:
            from quant_system.prediction.binance_prediction_client import BinancePredictionClient

            client = BinancePredictionClient.from_runtime(secrets_path=srv.secrets_path, timeout=10.0)
            probe = client.probe_account_readiness()
            handler._send_json(probe, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"币安预测交易接口探测异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    return False


__all__ = [
    "PREDICTION_LAB_GET_PATHS",
    "PREDICTION_LAB_POST_PATHS",
    "handle_prediction_lab_get",
    "handle_prediction_lab_post",
]
