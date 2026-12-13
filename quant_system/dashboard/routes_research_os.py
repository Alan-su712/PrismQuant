"""PrismQuant Research OS 2.0 HTTP 路由模块（/api/research/*）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.research_os.ai_central_dispatcher import get_research_dispatcher
from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH, get_warehouse_status, maintain_warehouse
from quant_system.research_os.shadow_paper_bridge import get_shadow_paper_bridge
from quant_system.research_os.factor_lab import (
    SAVED_RUNS_LOCK,
    SAVED_RUNS_PATH,
    delete_saved_factor_run,
    list_saved_factor_runs,
    save_factor_run,
)
from quant_system.research_os.service import (
    get_research_overview,
    run_cross_market_blind_service,
    run_cross_sectional_service,
    run_factor_correlation_service,
    run_factor_lab_service,
    run_factor_library_tree_service,
    run_features_research_service,
    run_footprint_service,
    run_llm_diagnose_service,
    run_pure_math_cta_service,
    run_regime_analysis_service,
    run_two_stage_simulation_service,
    run_warehouse_sync_service,
)

RESEARCH_OS_POST_PATHS: frozenset[str] = frozenset({
    "/api/research/dispatcher/run-now",
    "/api/research/dispatcher/config",
    "/api/research/dispatcher/factor-action",
    "/api/research/shadow/deploy",
    "/api/research/shadow/deploy-factor",
    "/api/research/shadow/promote-candidate",
    "/api/research/shadow/parity-audit",
    "/api/research/shadow/step",
    "/api/research/shadow/toggle",
    "/api/research/shadow/reset",
    "/api/research/warehouse/sync",
    "/api/research/warehouse/maintain",
    "/api/research/cross-sectional",
    "/api/research/cta/run",
    "/api/research/cta/cross-market",
    "/api/research/llm/diagnose",
    "/api/research/footprint",
    "/api/research/features",
    "/api/research/factor/evaluate",
    "/api/research/factor/tree-eval",
    "/api/research/factor/correlation",
    "/api/research/factor/save",
    "/api/research/factor/delete",
    "/api/research/regime",
    "/api/research/simulate",
})


def _research_paths(srv: Any) -> tuple[Path, Path, Path]:
    rt = getattr(srv, "runtime_config_path", None)
    if isinstance(rt, Path):
        base = rt.parent / "research_os"
        return base / "saved_factor_runs.json", base / "saved_factor_runs.lock", base / "market_warehouse.duckdb"
    return SAVED_RUNS_PATH, SAVED_RUNS_LOCK, DEFAULT_WAREHOUSE_PATH


def _clean_symbol(raw: Any, market: str) -> str:
    clean = "".join(ch for ch in str(raw or "").strip().upper() if ch.isalnum() or ch in {"_", "-", "."})
    if clean:
        return clean
    return "BTCUSDT" if market == "crypto" else "SPY"


def _clean_market(raw: Any) -> str:
    m = str(raw or "crypto").strip().lower()
    if m in {"tradfi_50", "us_equity_50", "broad_50"}:
        return "tradfi_50"
    if m in {"crypto_broad", "crypto_36", "crypto_50"}:
        return "crypto_broad"
    return "tradfi" if m in {"tradfi", "us_equity", "equity", "stock"} else "crypto"


def _clean_interval(raw: Any) -> str:
    iv = str(raw or "15m").strip().lower()
    return iv if iv in {"1m", "5m", "15m", "1h", "4h", "1d", "1w"} else "15m"


def _dispatcher_for(srv: Any) -> Any:
    runs_path, lock_path, wh_path = _research_paths(srv)
    return get_research_dispatcher(
        base_dir=wh_path.parent,
        warehouse_path=wh_path,
        saved_runs_path=runs_path,
        saved_runs_lock=lock_path,
        runtime_config_path=getattr(srv, "runtime_config_path", None),
        secrets_path=getattr(srv, "secrets_path", None),
    )


def _shadow_for(srv: Any) -> Any:
    _, _, wh_path = _research_paths(srv)
    return get_shadow_paper_bridge(base_dir=wh_path.parent, warehouse_path=wh_path)


def handle_research_os_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    runs_path, _, wh_path = _research_paths(srv)
    if path == "/api/research/overview":
        handler._send_json(get_research_overview(saved_runs_path=runs_path, warehouse_path=wh_path))
        return True
    if path == "/api/research/dispatcher/status":
        handler._send_json(_dispatcher_for(srv).get_status())
        return True
    if path == "/api/research/dispatcher/asymmetric":
        handler._send_json(_dispatcher_for(srv).get_asymmetric_snapshot())
        return True
    if path == "/api/research/shadow/status":
        handler._send_json(_shadow_for(srv).get_status())
        return True
    if path == "/api/research/shadow/live-candidates":
        handler._send_json({"ok": True, "live_candidates": _shadow_for(srv).list_live_candidates()})
        return True
    if path == "/api/research/saved-runs":
        handler._send_json({"ok": True, "runs": list_saved_factor_runs(runs_path)})
        return True
    if path == "/api/research/warehouse/status":
        mkt = (qs.get("market") or [None])[0]
        iv = (qs.get("interval") or [None])[0]
        handler._send_json(get_warehouse_status(market=mkt, interval=iv, db_path=wh_path))
        return True
    return False


def handle_research_os_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path not in RESEARCH_OS_POST_PATHS:
        return False

    runs_path, lock_path, wh_path = _research_paths(srv)
    rt_cfg_path = getattr(srv, "runtime_config_path", None)
    sec_path = getattr(srv, "secrets_path", None)

    try:
        if path == "/api/research/dispatcher/run-now":
            disp = _dispatcher_for(srv)
            raw_mkt = str(body.get("market") or body.get("market_mode") or "").strip().lower()
            mkt_arg = raw_mkt if raw_mkt in {"tradfi", "tradfi_50", "crypto", "crypto_broad", "both"} else None
            iv_arg = _clean_interval(body.get("interval")) if body.get("interval") else None
            res = disp.run_now_async(
                market=mkt_arg,
                interval=iv_arg,
                force_sync=bool(body.get("force_sync", False)),
                use_llm=body.get("use_llm") if "use_llm" in body else None,
                trigger="manual_one_click",
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/dispatcher/config":
            disp = _dispatcher_for(srv)
            cfg = disp.update_config(body)
            handler._send_json({"ok": True, "config": cfg, "status": disp.get_status()}, 200)
            return True

        if path == "/api/research/dispatcher/factor-action":
            disp = _dispatcher_for(srv)
            fid = str(body.get("factor_id") or "").strip()
            act = str(body.get("action") or "").strip().lower()
            code, res = disp.apply_asymmetric_factor_action(fid, act)
            handler._send_json(res, code)
            return True

        if path == "/api/research/shadow/deploy":
            res = _shadow_for(srv).deploy_recipe(body)
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/deploy-factor":
            res = _shadow_for(srv).deploy_factor_strategy(body)
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/promote-candidate":
            res = _shadow_for(srv).promote_to_live_candidate(
                note=str(body.get("note") or ""),
                force=bool(body.get("force", False)),
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/parity-audit":
            res = _shadow_for(srv).audit_paper_backtest_parity()
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/step":
            res = _shadow_for(srv).step_forward_paper()
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/toggle":
            res = _shadow_for(srv).toggle_active(bool(body.get("active", True)))
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/reset":
            res = _shadow_for(srv).reset_ledger()
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/warehouse/maintain":
            res = maintain_warehouse(
                db_path=wh_path,
                max_agg_age_days=int(body.get("max_agg_age_days") or 7),
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/warehouse/sync":
            market = _clean_market(body.get("market"))
            interval = _clean_interval(body.get("interval"))
            symbols = body.get("symbols") if isinstance(body.get("symbols"), list) else None
            target_bars = int(body.get("target_bars") or 3000)
            include_derivs = bool(body.get("include_derivatives", True))
            res = run_warehouse_sync_service(
                market=market,
                symbols=symbols,
                interval=interval,
                target_bars=target_bars,
                include_derivatives=include_derivs,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/cross-sectional":
            market = _clean_market(body.get("market"))
            interval = _clean_interval(body.get("interval"))
            symbols = body.get("symbols") if isinstance(body.get("symbols"), list) else None
            res = run_cross_sectional_service(
                market=market,
                symbols=symbols,
                interval=interval,
                limit=int(body.get("limit") or 2000),
                factor_id=str(body.get("factor_id") or "csmom_vol_adj"),
                forward_horizon=max(4, min(48, int(body.get("forward_horizon") or 8))),
                oos_ratio=float(body.get("oos_ratio") or 0.20),
                fee_bps_one_way=float(body.get("fee_bps_one_way") or 4.0),
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/cta/run":
            market = _clean_market(body.get("market"))
            interval = _clean_interval(body.get("interval"))
            symbols = body.get("symbols") if isinstance(body.get("symbols"), list) else None
            res = run_pure_math_cta_service(
                market=market,
                symbols=symbols,
                interval=interval,
                limit=int(body.get("limit") or 2000),
                top_k=int(body.get("top_k") or 3),
                allow_short=bool(body.get("allow_short", True)),
                w_csmom=float(body.get("w_csmom") if body.get("w_csmom") is not None else 0.35),
                w_tsmom=float(body.get("w_tsmom") if body.get("w_tsmom") is not None else 0.35),
                w_orderflow=float(body.get("w_orderflow") if body.get("w_orderflow") is not None else 0.20),
                w_oi_fr=float(body.get("w_oi_fr") if body.get("w_oi_fr") is not None else 0.10),
                w_carry=float(body.get("w_carry") if body.get("w_carry") is not None else 0.15),
                corr_cluster_threshold=float(body.get("corr_cluster_threshold") if body.get("corr_cluster_threshold") is not None else 0.70),
                rebalance_bars=int(body.get("rebalance_bars") or 6),
                no_trade_band=float(body.get("no_trade_band") or 0.0),
                mtf_trend_filter=bool(body.get("mtf_trend_filter", False)),
                target_vol_ann=float(body.get("target_vol_ann") or 0.22),
                high_vol_scale=float(body.get("high_vol_scale") or 0.35),
                taker_fee_bps=float(body.get("taker_fee_bps") or 5.0),
                slippage_bps=float(body.get("slippage_bps") or 3.0),
                funding_annual_bps=float(body.get("funding_annual_bps") or 900.0),
                max_dd_halt_pct=float(body.get("max_dd_halt_pct") or 15.0),
                oos_ratio=float(body.get("oos_ratio") or 0.20),
                rebalance_mode=str(body.get("rebalance_mode") or "qp_static"),
                trend_response_mode=str(body.get("trend_response_mode") or "tanh"),
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/cta/cross-market":
            src_mkt = _clean_market(body.get("source_market") or body.get("market"))
            tgt_raw = body.get("target_market")
            tgt_mkt = _clean_market(tgt_raw) if tgt_raw else None
            interval = _clean_interval(body.get("interval"))
            recipe = body.get("recipe") if isinstance(body.get("recipe"), dict) else None
            res = run_cross_market_blind_service(
                source_market=src_mkt,
                target_market=tgt_mkt,
                interval=interval,
                limit=int(body.get("limit") or 1500),
                recipe=recipe,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/llm/diagnose":
            use_llm = bool(body.get("use_llm", True))
            res = run_llm_diagnose_service(
                body,
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                use_llm=use_llm,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/footprint":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            res = run_footprint_service(
                symbol=symbol,
                limit=int(body.get("limit") or 3000),
                num_bars=int(body.get("num_bars") or 16),
                force_fetch=bool(body.get("force_fetch", False)),
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/factor/tree-eval":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            formulas = body.get("formulas") if isinstance(body.get("formulas"), list) else None
            res = run_factor_library_tree_service(
                formulas=formulas,
                market=market,
                symbol=symbol,
                interval=interval,
                limit=int(body.get("limit") or 1500),
                forward_horizon=int(body.get("forward_horizon") or 4),
                embargo_bars=int(body["embargo_bars"]) if body.get("embargo_bars") is not None else None,
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/features":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            venue = str(body.get("venue") or "").strip() or None
            limit = int(body.get("limit") or 1500)
            num_bins = int(body.get("num_bins") or 28)
            forward_horizon = int(body.get("forward_horizon") or 4)
            embargo_raw = body.get("embargo_bars")
            embargo_bars = int(embargo_raw) if embargo_raw is not None else None
            res = run_features_research_service(
                market=market,
                symbol=symbol,
                interval=interval,
                venue=venue,
                limit=limit,
                num_bins=num_bins,
                forward_horizon=forward_horizon,
                embargo_bars=embargo_bars,
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/factor/evaluate":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            venue = str(body.get("venue") or "").strip() or None
            formula = str(body.get("formula") or "").strip()
            limit = int(body.get("limit") or 1500)
            forward_horizon = int(body.get("forward_horizon") or 4)
            rolling_window = int(body.get("rolling_window") or 40)
            quantiles = int(body.get("quantiles") or 5)
            res = run_factor_lab_service(
                formula=formula,
                market=market,
                symbol=symbol,
                interval=interval,
                venue=venue,
                limit=limit,
                forward_horizon=forward_horizon,
                rolling_window=rolling_window,
                quantiles=quantiles,
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/factor/correlation":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            venue = str(body.get("venue") or "").strip() or None
            formulas = body.get("formulas")
            if not isinstance(formulas, list):
                handler._send_json({"ok": False, "error": "formulas 必须为数组"}, 400)
                return True
            limit = int(body.get("limit") or 1500)
            threshold = float(body.get("redundancy_threshold") or 0.70)
            res = run_factor_correlation_service(
                formulas=formulas,
                market=market,
                symbol=symbol,
                interval=interval,
                venue=venue,
                limit=limit,
                redundancy_threshold=threshold,
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/factor/save":
            entry = save_factor_run(body, path=runs_path, lock_path=lock_path)
            handler._send_json({"ok": True, "entry": entry, "runs": list_saved_factor_runs(runs_path)})
            return True

        if path == "/api/research/factor/delete":
            run_id = str(body.get("run_id") or "").strip()
            deleted = delete_saved_factor_run(run_id, path=runs_path, lock_path=lock_path)
            handler._send_json({"ok": True, "deleted": deleted, "runs": list_saved_factor_runs(runs_path)})
            return True

        if path == "/api/research/regime":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            venue = str(body.get("venue") or "").strip() or None
            limit = int(body.get("limit") or 1500)
            formula = str(body.get("formula") or "").strip() or None
            res = run_regime_analysis_service(
                market=market,
                symbol=symbol,
                interval=interval,
                venue=venue,
                limit=limit,
                formula=formula,
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/simulate":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            venue = str(body.get("venue") or "").strip() or None
            formula = str(body.get("formula") or "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)").strip()
            start_date = body.get("start_date")
            end_date = body.get("end_date")
            res = run_two_stage_simulation_service(
                formula=formula,
                market=market,
                symbol=symbol,
                interval=interval,
                venue=venue,
                limit=int(body.get("limit") or 1500),
                start_date=start_date if start_date not in ("", None) else None,
                end_date=end_date if end_date not in ("", None) else None,
                entry_z=float(body.get("entry_z") or 0.85),
                exit_z=float(body.get("exit_z") or 0.15),
                allow_short=bool(body.get("allow_short", True)),
                signal_direction=int(body.get("signal_direction") or 1),
                taker_fee_bps=float(body.get("taker_fee_bps") or 5.0),
                maker_fee_bps=float(body.get("maker_fee_bps") or 2.0),
                base_spread_bps=float(body.get("base_spread_bps") or 2.0),
                impact_coeff=float(body.get("impact_coeff") or 1.6),
                queue_fill_prob=float(body.get("queue_fill_prob") or 0.72),
                funding_annual_bps=float(body.get("funding_annual_bps") or 900.0),
                target_vol_ann=float(body.get("target_vol_ann") or 0.25),
                high_vol_scale=float(body.get("high_vol_scale") or 0.35),
                max_dd_halt_pct=float(body.get("max_dd_halt_pct") or 12.0),
                n_trials_audit=int(body.get("n_trials_audit") or 15),
                runtime_config_path=rt_cfg_path,
                secrets_path=sec_path,
                warehouse_path=wh_path,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

    except Exception as err:  # noqa: BLE001
        handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 400)
        return True

    return False
