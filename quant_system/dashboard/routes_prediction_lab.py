"""自研双内核、前沿实验舱 (Lab) 与预测市场 (Polymarket / Binance Short) 路由处理器。"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from quant_system.dashboard.kernel_handlers import (
    build_kernels_overview_payload,
    evaluate_crypto_arb_scan,
    evaluate_crypto_kernel_telemetry,
    evaluate_tradfi_kernel_payload,
    evolve_tradfi_kernel_payload,
)
from quant_system.dashboard.status_builder import _read_json, _safe_float
from quant_system.engine.journal import sanitize_text
from quant_system.experimental.lab_service import (
    build_lab_overview,
    run_lab_debate_request,
    run_lab_gex_request,
    run_lab_overfit_request,
    run_lab_stress_request,
)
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
    "/api/kernels/overview",
    "/api/lab/overview",
    "/api/lab/gex",
    "/api/lab/overfit",
    "/api/prediction/overview",
    "/api/autopilot/status",
})

PREDICTION_LAB_POST_PATHS: frozenset[str] = frozenset({
    "/api/tradfi/kernel/evaluate",
    "/api/tradfi/kernel/evolve",
    "/api/crypto/kernel/telemetry",
    "/api/crypto/kernel/arb-scan",
    "/api/crypto/chronos/benchmark",
    "/api/lab/stress",
    "/api/lab/debate",
    "/api/lab/overfit",
    "/api/prediction/scan",
    "/api/prediction/paper-bet",
    "/api/prediction/auto-toggle",
    "/api/prediction/backtest",
    "/api/prediction/arb-scan",
    "/api/prediction/arb-execute",
    "/api/prediction/clob-preview",
    "/api/prediction/reset",
    "/api/prediction/close-early",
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


def handle_prediction_lab_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path == "/api/kernels/overview":
        try:
            handler._send_json(build_kernels_overview_payload(), 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取内核概览异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/lab/overview":
        try:
            sym = (qs.get("symbol") or ["SPY"])[0]
            overview = build_lab_overview(
                symbol_gex=sym,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                options_snapshots_dir=srv.options_snapshots_dir,
                paper_ledger_path=srv.paper_ledger_path or PAPER_LEDGER_PATH,
                risk_radar_path=srv.resolved_risk_radar_path(),
                h19_watchlist_path=srv.h19_watchlist_path,
            )
            handler._send_json(overview, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"实验舱读取异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/lab/gex":
        try:
            sym = (qs.get("symbol") or ["SPY"])[0]
            gex_data = run_lab_gex_request(sym, options_snapshots_dir=srv.options_snapshots_dir)
            handler._send_json({"ok": True, "gex": gex_data}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"GEX 计算异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/lab/overfit":
        try:
            force_flag = str((qs.get("refresh") or ["0"])[0]).strip().lower() in {"1", "true", "yes"}
            overfit_data = run_lab_overfit_request(
                force_run=force_flag,
                runtime_config_path=srv.runtime_config_path,
                h19_watchlist_path=srv.h19_watchlist_path,
            )
            handler._send_json({"ok": True, "overfit": overfit_data}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"抗过拟合审计读取异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/autopilot/status":
        try:
            from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator

            orch = get_autopilot_orchestrator(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                kill_switch_path=srv.kill_switch_path,
            )
            handler._send_json(orch.get_status(), 200)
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

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            p_scan = _read_json(_resolved_pred_scan_path())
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
            live_gate = evaluate_prediction_live_gate(
                ledger_state=p_ledger,
                auto_status=auto_st,
                cfg=rt_cfg,
                secrets_path=srv.secrets_path,
            )
            orch = get_autopilot_orchestrator(
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                kill_switch_path=srv.kill_switch_path,
            )
            cached_preview = orch.get_cached_payload("pred_clob_preview")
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
                        "prediction_require_clob_l2": rt_cfg.prediction_require_clob_l2,
                        "prediction_strategy_profile": rt_cfg.prediction_strategy_profile,
                    },
                    "scan": p_scan,
                    "ledger": p_ledger,
                    "auto_status": auto_st,
                    "brier_guard": brier_guard,
                    "calibration_report": cal_report,
                    "arb_scan": arb_scan,
                    "live_gate": live_gate,
                    "clob_preview": cached_preview,
                    "autopilot_status": autopilot_st,
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取预测交易状态异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    return False


def handle_prediction_lab_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/tradfi/kernel/evaluate":
        try:
            res = evaluate_tradfi_kernel_payload(body)
            handler._send_json(res, 200)
        except (ValueError, TypeError, SyntaxError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(f"TradFi 内核公式或参数无效：{err}")}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"TradFi 内核评估异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/tradfi/kernel/evolve":
        try:
            res = evolve_tradfi_kernel_payload(body)
            handler._send_json(res, 200)
        except (ValueError, TypeError, SyntaxError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(f"TradFi 因子进化参数无效：{err}")}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"TradFi 因子进化异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/kernel/telemetry":
        try:
            res = evaluate_crypto_kernel_telemetry(body, runtime_config_path=srv.runtime_config_path)
            handler._send_json(res, 200)
        except (ValueError, TypeError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(f"Crypto 内核参数无效：{err}")}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"Crypto 内核遥测异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/kernel/arb-scan":
        try:
            res = evaluate_crypto_arb_scan(
                body,
                default_allow_network=bool(getattr(srv, "enable_background_feeds", False)),
            )
            handler._send_json(res, 200)
        except (ValueError, TypeError) as err:
            handler._send_json({"ok": False, "error": sanitize_text(f"Crypto 套利与拆单参数无效：{err}")}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"Crypto 套利与拆单异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/crypto/chronos/benchmark":
        try:
            from quant_system.prism_core.chronos_kernel import get_cached_or_run_chronos_benchmark

            bench = get_cached_or_run_chronos_benchmark(force_refresh=True)
            handler._send_json(bench, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"Chronos 消融验收异常：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/lab/stress":
        try:
            stress_res = run_lab_stress_request(
                body,
                runtime_config_path=srv.runtime_config_path,
                paper_ledger_path=srv.paper_ledger_path or PAPER_LEDGER_PATH,
                risk_radar_path=srv.resolved_risk_radar_path(),
            )
            handler._send_json({"ok": True, "stress": stress_res}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"压力沙盒计算失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/lab/debate":
        try:
            debate_res = run_lab_debate_request(
                body,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                options_snapshots_dir=srv.options_snapshots_dir,
                risk_radar_path=srv.resolved_risk_radar_path(),
                h19_watchlist_path=srv.h19_watchlist_path,
            )
            handler._send_json({"ok": True, "debate": debate_res}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"红蓝投委会运行失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/lab/overfit":
        try:
            force_flag = bool(body.get("force_run", False))
            overfit_res = run_lab_overfit_request(
                force_run=force_flag,
                runtime_config_path=srv.runtime_config_path,
                h19_watchlist_path=srv.h19_watchlist_path,
            )
            handler._send_json({"ok": True, "overfit": overfit_res}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"抗过拟合审计计算失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/scan":
        try:
            from quant_system.prediction.superforecaster import scan_prediction_opportunities

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            use_llm = bool(body.get("use_llm", False))
            limit = max(1, min(60, int(_safe_float(body.get("limit"), 24.0) or 24)))
            horizon = str(body.get("horizon") or rt_cfg.prediction_horizon or "crypto_5m15m").strip().lower()
            if horizon not in {"crypto_5m15m", "binance", "near_60d", "all"}:
                horizon = "crypto_5m15m"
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
            target_id = str(body.get("market_id") or "").strip()
            req_side = str(body.get("side") or "").strip().upper()
            row = None
            for r in scan_doc.get("rows") or []:
                if target_id and str(r.get("market_id")) == target_id:
                    row = r
                    break
            if row is None and not target_id:
                for r in scan_doc.get("rows") or []:
                    if r.get("action") in {"BET_YES", "BET_NO"} and float(r.get("suggested_stake_usd") or 0) > 0.5:
                        row = r
                        break
            if row is None:
                handler._send_json(
                    {"ok": False, "error": "未找到满足 Edge 阈值的预测机会（请先扫描 Polymarket 盘口）"},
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
            cal_side = (
                float(row.get("calibrated_prob_yes") or 0.5)
                if side == "BET_YES"
                else float(row.get("calibrated_prob_no") or 0.5)
            )
            stake = float(body.get("stake_usd") or row.get("suggested_stake_usd") or 25.0)
            if side == "BET_YES":
                entry_p = float(
                    row.get("clob_best_ask_yes") or row.get("entry_price_prob") or row.get("market_prob_yes") or 0.5
                )
            else:
                entry_p = float(
                    row.get("clob_best_ask_no") or row.get("entry_price_prob") or row.get("market_prob_no") or 0.5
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
                    "event_start_utc": row.get("event_start_utc"),
                    "end_date": row.get("end_date"),
                    "underlying_symbol": row.get("underlying_symbol"),
                    "short_interval_sec": row.get("short_interval_sec"),
                    "outcome_yes": row.get("outcome_yes"),
                    "outcome_no": row.get("outcome_no"),
                    "venue": row.get("venue"),
                    "clob_token_yes": row.get("clob_token_yes"),
                    "clob_token_no": row.get("clob_token_no"),
                    "clob_token_id": row.get("clob_token_yes" if side == "BET_YES" else "clob_token_no"),
                    "book_source": row.get("book_source"),
                    "entry_slippage_bps": row.get("entry_slippage_bps"),
                    "entry_mode": "MANUAL",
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
                else:
                    cfg.prediction_auto_enabled = not bool(cfg.prediction_auto_enabled)
                if "interval_sec" in body and body.get("interval_sec") is not None:
                    cfg.prediction_auto_interval_sec = int(_safe_float(body.get("interval_sec"), 6.0) or 6)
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
            stake_usd = max(1.0, min(50.0, float(_safe_float(body.get("stake_usd"), 10.0) or 10.0)))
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
            handler._send_json({"ok": True, "ledger": st, "capital_usd": cap}, 200)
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

    return False


__all__ = [
    "PREDICTION_LAB_GET_PATHS",
    "PREDICTION_LAB_POST_PATHS",
    "handle_prediction_lab_get",
    "handle_prediction_lab_post",
]
