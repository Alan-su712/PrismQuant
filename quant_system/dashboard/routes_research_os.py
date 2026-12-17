"""PrismQuant Research OS 2.0 HTTP 路由模块（/api/research/*）。"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.research_os.ai_central_dispatcher import get_research_dispatcher
from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH, get_warehouse_status, maintain_warehouse
from quant_system.research_os.hypothesis_registry import (
    get_hypothesis_registry_snapshot,
    promote_survivor_to_shadow_proposal,
    run_registry_falsification_audit,
)
from quant_system.research_os.multi_pod_service import build_orthogonal_dual_pod_blueprint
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

RESEARCH_OS_GET_PATHS: frozenset[str] = frozenset({
    "/api/research/overview",
    "/api/research/dispatcher/status",
    "/api/research/dispatcher/asymmetric",
    "/api/research/shadow/status",
    "/api/research/shadow/live-candidates",
    "/api/research/saved-runs",
    "/api/research/warehouse/status",
    "/api/research/hypotheses",
    "/api/research/multi-pod/blueprint",
    "/api/research/altdata/status",
    "/api/research/paper-drift/dual",
})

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
    "/api/research/hypotheses/run",
    "/api/research/hypotheses/promote",
})

_HEAVY_RESEARCH_ARRAY_KEYS: frozenset[str] = frozenset({
    "target_weights_history",
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "equity_curve",
    "pod_weights_history",
    "aligned_timestamps",
})


def _strip_heavy_research_arrays(obj: Any) -> Any:
    """递归剥离严禁通过 HTTP JSON 暴露的大收益/时间戳/权重/全量成交数组键。"""
    if isinstance(obj, dict):
        return {
            k: _strip_heavy_research_arrays(v)
            for k, v in obj.items()
            if k not in _HEAVY_RESEARCH_ARRAY_KEYS
            and not (k in {"trades", "closed_trades"} and isinstance(v, list))
        }
    if isinstance(obj, list):
        return [_strip_heavy_research_arrays(item) for item in obj]
    return obj


def _extract_macro_float(entry: Any) -> float | None:
    raw = entry.get("value") if isinstance(entry, dict) else entry
    if raw is None:
        return None
    try:
        val = float(raw)
        return val if math.isfinite(val) else None
    except (TypeError, ValueError):
        return None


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


def _opt_float(body: dict[str, Any], key: str, default: float) -> float:
    """安全提取浮点参数：仅在缺失或空串时回退默认值，严格保留合法 0.0。"""
    val = body.get(key)
    return float(default) if val in (None, "") else float(val)


def _opt_float_or_none(body: dict[str, Any], key: str) -> float | None:
    """提取可选浮点参数：未传或传 None/空串时返回 None（交由服务层按市场解析），严格保留合法 0.0。"""
    if key not in body:
        return None
    val = body.get(key)
    return None if val in (None, "") else float(val)


def _opt_int(body: dict[str, Any], key: str, default: int) -> int:
    """安全提取整型参数：仅在缺失或空串时回退默认值，严格保留合法 0。"""
    val = body.get(key)
    return int(default) if val in (None, "") else int(val)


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
    if path not in RESEARCH_OS_GET_PATHS:
        return False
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
    if path == "/api/research/hypotheses":
        track = (qs.get("market_track") or [None])[0]
        eval_mode = (qs.get("evaluation_mode") or [None])[0]
        try:
            handler._send_json(
                get_hypothesis_registry_snapshot(
                    warehouse_path=wh_path,
                    market_track=track,
                    evaluation_mode=eval_mode,
                )
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 400)
        return True
    if path == "/api/research/multi-pod/blueprint":
        raw_mc = (qs.get("max_corr") or [None])[0]
        max_corr = 0.55
        if raw_mc not in (None, ""):
            try:
                parsed_mc = float(raw_mc)
                if math.isfinite(parsed_mc):
                    max_corr = max(0.20, min(0.95, parsed_mc))
            except (TypeError, ValueError):
                max_corr = 0.55
        try:
            raw_bp = build_orthogonal_dual_pod_blueprint(
                warehouse_path=wh_path,
                max_corr=max_corr,
            )
            payload = (
                dict(raw_bp)
                if isinstance(raw_bp, dict)
                else {"ok": False, "error": "蓝图服务返回格式异常"}
            )
            out = _strip_heavy_research_arrays(payload)
            out["paper_only"] = True
            out["live_unlock_allowed"] = False
            out.setdefault("required_paper_days", 90)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {
                    "ok": False,
                    "paper_only": True,
                    "live_unlock_allowed": False,
                    "required_paper_days": 90,
                    "error": sanitize_text(f"{type(err).__name__}: {err}"),
                },
                200,
            )
        return True
    if path == "/api/research/altdata/status":
        try:
            from quant_system.research_os.data_warehouse import get_altdata_warehouse_summary

            raw_alt = get_altdata_warehouse_summary(db_path=wh_path)
            payload = (
                dict(raw_alt)
                if isinstance(raw_alt, dict)
                else {"ok": False, "error": "另类数据仓摘要返回格式异常"}
            )
            payload.setdefault("ok", True)
            macro_latest = payload.get("macro_latest")
            if isinstance(macro_latest, dict):
                dgs2 = _extract_macro_float(macro_latest.get("DGS2"))
                dgs10 = _extract_macro_float(macro_latest.get("DGS10"))
                hy = _extract_macro_float(macro_latest.get("BAMLH0A0HYM2"))
                if dgs2 is not None and dgs10 is not None:
                    payload.setdefault("yield_curve_2s10s_bps", round((dgs10 - dgs2) * 100.0, 2))
                if hy is not None:
                    payload.setdefault("hy_oas_pct", round(hy, 3))
            by_sym = payload.get("shadow_perp_latest_by_symbol")
            if isinstance(by_sym, dict) and by_sym:
                phases: list[str] = []
                ofis: list[float] = []
                for snap in by_sym.values():
                    if isinstance(snap, dict):
                        ph = str(snap.get("session_phase") or "").strip()
                        if ph:
                            phases.append(ph)
                        ofi_v = _extract_macro_float(snap.get("l2_ofi_top20"))
                        if ofi_v is not None:
                            ofis.append(ofi_v)
                if phases:
                    payload.setdefault("shadow_perp_latest_phase", phases[0])
                if ofis:
                    avg_ofi = sum(ofis) / len(ofis)
                    payload.setdefault("shadow_perp_avg_ofi", round(avg_ofi, 4))
                    sentiment = (
                        "BULLISH_L2" if avg_ofi >= 0.15 else ("BEARISH_L2" if avg_ofi <= -0.15 else "NEUTRAL")
                    )
                    payload.setdefault("shadow_perp_overnight_sentiment", sentiment)
            out = _strip_heavy_research_arrays(payload)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {
                    "ok": False,
                    "error": sanitize_text(f"{type(err).__name__}: {err}"),
                },
                200,
            )
        return True
    if path == "/api/research/paper-drift/dual":
        raw_lb = (qs.get("lookback_days") or [None])[0]
        lookback_days = 7
        if raw_lb not in (None, ""):
            try:
                lookback_days = max(1, min(90, int(raw_lb)))
            except (TypeError, ValueError):
                lookback_days = 7
        raw_venue = str((qs.get("venue") or ["binance"])[0] or "binance").strip().lower()
        venue = raw_venue if raw_venue in {"binance", "okx", "bybit"} else "binance"
        rt_cfg = getattr(srv, "runtime_config_path", None)
        rt_dir = rt_cfg.parent if isinstance(rt_cfg, Path) else None
        try:
            from quant_system.research_os.dual_paper_drift import compute_dual_domain_paper_drift

            raw_drift = compute_dual_domain_paper_drift(
                runtime_dir=rt_dir,
                db_path=wh_path,
                venue=venue,
                lookback_days=lookback_days,
                persist=False,
            )
            payload = (
                dict(raw_drift)
                if isinstance(raw_drift, dict)
                else {"ok": False, "error": "双域模拟盘漂移审计返回格式异常"}
            )
            payload.setdefault("ok", True)
            out = _strip_heavy_research_arrays(payload)
            out["paper_only"] = True
            out["live_unlock_allowed"] = False
            out.setdefault("required_paper_days", 90)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {
                    "ok": False,
                    "paper_only": True,
                    "live_unlock_allowed": False,
                    "required_paper_days": 90,
                    "error": sanitize_text(f"{type(err).__name__}: {err}"),
                },
                200,
            )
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
                max_agg_age_days=_opt_int(body, "max_agg_age_days", 7),
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/warehouse/sync":
            market = _clean_market(body.get("market"))
            interval = _clean_interval(body.get("interval"))
            symbols = body.get("symbols") if isinstance(body.get("symbols"), list) else None
            target_bars = _opt_int(body, "target_bars", 3000)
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
                limit=_opt_int(body, "limit", 2000),
                factor_id=str(body.get("factor_id") or "csmom_vol_adj"),
                forward_horizon=max(4, min(48, _opt_int(body, "forward_horizon", 8))),
                oos_ratio=_opt_float(body, "oos_ratio", 0.20),
                fee_bps_one_way=_opt_float(body, "fee_bps_one_way", 4.0),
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
                limit=_opt_int(body, "limit", 2000),
                top_k=_opt_int(body, "top_k", 3),
                allow_short=bool(body.get("allow_short", True)),
                w_csmom=_opt_float(body, "w_csmom", 0.35),
                w_tsmom=_opt_float(body, "w_tsmom", 0.35),
                w_orderflow=_opt_float(body, "w_orderflow", 0.20),
                w_oi_fr=_opt_float(body, "w_oi_fr", 0.10),
                w_carry=_opt_float(body, "w_carry", 0.15),
                corr_cluster_threshold=_opt_float(body, "corr_cluster_threshold", 0.70),
                rebalance_bars=_opt_int(body, "rebalance_bars", 6),
                no_trade_band=_opt_float(body, "no_trade_band", 0.0),
                mtf_trend_filter=bool(body.get("mtf_trend_filter", False)),
                target_vol_ann=_opt_float(body, "target_vol_ann", 0.22),
                high_vol_scale=_opt_float(body, "high_vol_scale", 0.35),
                taker_fee_bps=_opt_float(body, "taker_fee_bps", 5.0),
                slippage_bps=_opt_float(body, "slippage_bps", 3.0),
                funding_annual_bps=_opt_float(body, "funding_annual_bps", 900.0),
                max_dd_halt_pct=_opt_float(body, "max_dd_halt_pct", 15.0),
                oos_ratio=_opt_float(body, "oos_ratio", 0.20),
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
                limit=_opt_int(body, "limit", 1500),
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
                limit=_opt_int(body, "limit", 3000),
                num_bars=_opt_int(body, "num_bars", 16),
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
                limit=_opt_int(body, "limit", 1500),
                forward_horizon=_opt_int(body, "forward_horizon", 4),
                embargo_bars=int(body["embargo_bars"]) if body.get("embargo_bars") not in (None, "") else None,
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
            limit = _opt_int(body, "limit", 1500)
            num_bins = _opt_int(body, "num_bins", 28)
            forward_horizon = _opt_int(body, "forward_horizon", 4)
            embargo_raw = body.get("embargo_bars")
            embargo_bars = int(embargo_raw) if embargo_raw not in (None, "") else None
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
            limit = _opt_int(body, "limit", 1500)
            forward_horizon = _opt_int(body, "forward_horizon", 4)
            rolling_window = _opt_int(body, "rolling_window", 40)
            quantiles = _opt_int(body, "quantiles", 5)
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
            limit = _opt_int(body, "limit", 1500)
            threshold = _opt_float(body, "redundancy_threshold", 0.70)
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
            limit = _opt_int(body, "limit", 1500)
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

        if path == "/api/research/hypotheses/run":
            raw_track = str(body.get("market_track") or "").strip().lower() or None
            raw_mode = str(body.get("evaluation_mode") or "").strip().lower() or None
            raw_hid = str(body.get("hypothesis_id") or "").strip()
            raw_hids = body.get("hypothesis_ids")
            hyp_ids: list[str] | None = None
            if isinstance(raw_hids, list):
                hyp_ids = [str(x).strip() for x in raw_hids if str(x).strip()]
            elif raw_hid:
                hyp_ids = [raw_hid]
            raw_inc_mp = body.get("include_multi_pod", True)
            include_multi_pod = True if raw_inc_mp is None else bool(raw_inc_mp)
            record_edfs_ledger = bool(body.get("record_edfs_ledger", False))
            res = _strip_heavy_research_arrays(
                run_registry_falsification_audit(
                    warehouse_path=wh_path,
                    market_track=raw_track,
                    hypothesis_ids=hyp_ids,
                    evaluation_mode=raw_mode,
                    include_multi_pod=include_multi_pod,
                    record_edfs_ledger=record_edfs_ledger,
                )
            )
            handler._send_json(res, 200 if isinstance(res, dict) and res.get("ok") else 400)
            return True

        if path == "/api/research/hypotheses/promote":
            # 零信任 Fail-Closed：严禁读取或信任请求体中的 verdict / metrics / audit_entry
            hypothesis_id = str(body.get("hypothesis_id") or "").strip()
            if not hypothesis_id:
                handler._send_json(
                    {
                        "ok": False,
                        "error": "FAIL_CLOSED_NOT_SURVIVED",
                        "reason": "缺少有效的 hypothesis_id",
                    },
                    400,
                )
                return True

            audit = run_registry_falsification_audit(
                warehouse_path=wh_path,
                hypothesis_ids=[hypothesis_id],
            )
            results = audit.get("results") if isinstance(audit, dict) else None
            entry: dict[str, Any] | None = None
            if isinstance(audit, dict) and audit.get("ok") and isinstance(results, list):
                for item in results:
                    if isinstance(item, dict) and str(item.get("hypothesis_id") or "") == hypothesis_id:
                        entry = item
                        break

            if entry is None:
                handler._send_json(
                    {
                        "ok": False,
                        "error": "FAIL_CLOSED_NOT_SURVIVED",
                        "hypothesis_id": hypothesis_id,
                        "reason": f"预注册假说不存在或服务端核验失败: {hypothesis_id}",
                    },
                    400,
                )
                return True

            promo_kwargs: dict[str, Any] = {}
            if isinstance(rt_cfg_path, Path):
                promo_kwargs["proposals_path"] = wh_path.parent / "survivor_shadow_proposals.json"
            promo = promote_survivor_to_shadow_proposal(entry, **promo_kwargs)

            if isinstance(promo, dict) and promo.get("ok") is True:
                prop = promo.get("proposal")
                if isinstance(prop, dict) and (
                    prop.get("paper_only") is not True or prop.get("live_unlock_allowed") is not False
                ):
                    handler._send_json(
                        {
                            "ok": False,
                            "error": "FAIL_CLOSED_NOT_SURVIVED",
                            "hypothesis_id": hypothesis_id,
                            "reason": "提案违反 Paper-Only 安全红线，强制拒绝",
                        },
                        400,
                    )
                    return True
                out = _strip_heavy_research_arrays(dict(promo))
                out.setdefault("hypothesis_id", hypothesis_id)
                out.setdefault("verdict", str(entry.get("verdict") or "SURVIVED"))
                out["paper_only"] = True
                out["live_unlock_allowed"] = False
                handler._send_json(out, 200)
                return True

            err_code = (
                str(promo.get("error") or "FAIL_CLOSED_NOT_SURVIVED")
                if isinstance(promo, dict)
                else "FAIL_CLOSED_NOT_SURVIVED"
            )
            err_reason = (
                str(promo.get("reason") or entry.get("reason") or "服务端重算未通过证伪门禁")
                if isinstance(promo, dict)
                else "服务端重算未通过证伪门禁"
            )
            handler._send_json(
                _strip_heavy_research_arrays(
                    {
                        "ok": False,
                        "error": err_code,
                        "hypothesis_id": hypothesis_id,
                        "verdict": str(entry.get("verdict") or "FALSIFIED"),
                        "reason": err_reason,
                        "failed_checks": list(entry.get("failed_checks") or []),
                    }
                ),
                400,
            )
            return True

        if path == "/api/research/simulate":
            market = _clean_market(body.get("market"))
            symbol = _clean_symbol(body.get("symbol"), market)
            interval = _clean_interval(body.get("interval"))
            venue = str(body.get("venue") or "").strip() or None
            formula = str(body.get("formula") or "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)").strip()
            start_date = body.get("start_date")
            end_date = body.get("end_date")
            raw_dir = body.get("signal_direction")
            sig_dir = 1 if raw_dir in (None, "", "auto") else (1 if int(raw_dir) >= 0 else -1)
            res = run_two_stage_simulation_service(
                formula=formula,
                market=market,
                symbol=symbol,
                interval=interval,
                venue=venue,
                limit=_opt_int(body, "limit", 1500),
                start_date=start_date if start_date not in ("", None) else None,
                end_date=end_date if end_date not in ("", None) else None,
                entry_z=_opt_float(body, "entry_z", 1.15),
                exit_z=_opt_float(body, "exit_z", 0.25),
                allow_short=bool(body.get("allow_short", True)),
                signal_direction=sig_dir,
                taker_fee_bps=_opt_float_or_none(body, "taker_fee_bps"),
                maker_fee_bps=_opt_float_or_none(body, "maker_fee_bps"),
                base_spread_bps=_opt_float_or_none(body, "base_spread_bps"),
                impact_coeff=_opt_float_or_none(body, "impact_coeff"),
                queue_fill_prob=_opt_float(body, "queue_fill_prob", 0.80),
                funding_annual_bps=_opt_float_or_none(body, "funding_annual_bps"),
                min_hold_bars=max(0, _opt_int(body, "min_hold_bars", 0)),
                target_vol_ann=_opt_float(body, "target_vol_ann", 0.25),
                high_vol_scale=_opt_float(body, "high_vol_scale", 0.35),
                max_dd_halt_pct=_opt_float(body, "max_dd_halt_pct", 20.0),
                n_trials_audit=_opt_int(body, "n_trials_audit", 15),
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
