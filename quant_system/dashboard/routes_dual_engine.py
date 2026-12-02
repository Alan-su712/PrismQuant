"""双核心自研引擎与全自动调度中心路由：Autopilot Command Center + PrismMake + PrismMind。"""

from __future__ import annotations

from typing import Any

from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator
from quant_system.dashboard.status_builder import _read_json, _safe_float
from quant_system.engine.journal import sanitize_text
from quant_system.paths import PREDICTION_SCAN_PATH
from quant_system.prediction.dual_ws_feed import get_global_dual_ws
from quant_system.prediction.logit_market_maker import (
    compute_logit_as_quotes,
    detect_cross_duration_arbitrage,
    run_causal_maker_backtest,
)
from quant_system.industrial.industrial_service import (
    build_industrial_overview,
    ingest_note_and_research,
    sync_cross_asset_daily_history,
)
from quant_system.prism_mind.agent_tools import tool_fetch_polymarket_slow_events
from quant_system.prism_mind.agents import run_prism_mind_debate
from quant_system.prism_mind.brier_arena import SuperforecasterBrierArena
from quant_system.prism_mind.hypothesis_registry import HypothesisRegistry
from quant_system.prism_mind.market_narrative_agent import run_market_narrative_investigation
from quant_system.prism_mind.memory import EpisodicReflectionMemory
from quant_system.prism_mind.narrative_arena import MarketNarrativeArena
from quant_system.prism_mind.strategy_forge import forge_and_audit_strategy
from quant_system.prism_mind.superforecaster_agent import run_superforecaster_investigation

DUAL_ENGINE_POST_PATHS: frozenset[str] = frozenset({
    "/api/autopilot/control",
    "/api/prism-make/backtest",
    "/api/prism-make/ws-start",
    "/api/prism-mind/debate",
    "/api/prism-mind/forge",
    "/api/prism-mind/hypotheses/propose",
    "/api/prism-mind/hypotheses/evolve",
    "/api/prism-mind/superforecaster/investigate",
    "/api/prism-mind/superforecaster/settle",
    "/api/prism-mind/market-narrative/investigate",
    "/api/prism-mind/market-narrative/settle",
    "/api/industrial/run-audit",
    "/api/industrial/ingest-note",
    "/api/industrial/sync-data",
})


def _resolve_orchestrator(srv: Any) -> Any:
    radar_p = srv.resolved_risk_radar_path() if hasattr(srv, "resolved_risk_radar_path") else None
    return get_autopilot_orchestrator(
        runtime_config_path=getattr(srv, "runtime_config_path", None),
        secrets_path=getattr(srv, "secrets_path", None),
        kill_switch_path=getattr(srv, "kill_switch_path", None),
        risk_radar_path=radar_p,
        options_snapshots_dir=getattr(srv, "options_snapshots_dir", None),
        paper_ledger_path=getattr(srv, "paper_ledger_path", None),
        h19_watchlist_path=getattr(srv, "h19_watchlist_path", None),
        auto_start=bool(getattr(srv, "enable_background_feeds", False)),
    )


def handle_dual_engine_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path == "/api/autopilot/center":
        try:
            orch = _resolve_orchestrator(srv)
            dom = str((qs.get("domain") or [""])[0] or "").strip().lower() or None
            st = orch.get_status(domain=dom)
            ws_snap = get_global_dual_ws(auto_start=False).snapshot()
            st["dual_ws"] = {
                "running": ws_snap.get("running"),
                "binance_connected": ws_snap.get("binance_connected"),
                "clob_connected": ws_snap.get("clob_connected"),
                "binance_avg_latency_ms": ws_snap.get("binance_avg_latency_ms"),
                "clob_msg_count": ws_snap.get("clob_msg_count"),
            }
            handler._send_json(st, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"调度中心状态读取失败：{err}")}, 500)
        return True

    if path == "/api/prism-make/status":
        try:
            orch = _resolve_orchestrator(srv)
            cached_q = orch.get_cached_payload("prism_make_quotes_and_arb") or {}
            cached_bt = orch.get_cached_payload("prism_make_causal_backtest")
            ws_feed = get_global_dual_ws(auto_start=False)
            ws_snap = ws_feed.snapshot()

            quotes = list(cached_q.get("quotes") or [])
            arbs = list(cached_q.get("cross_duration_arbs") or [])
            if not quotes:
                scan_doc = _read_json(PREDICTION_SCAN_PATH) or {}
                rows = list(scan_doc.get("rows") or [])
                spots_ws = ws_snap.get("spots") or {}
                books_ws = ws_snap.get("books") or {}
                for r in rows[:16]:
                    if not isinstance(r, dict) or not r.get("is_crypto_short"):
                        continue
                    sym = str(r.get("underlying_symbol") or "").upper()
                    tok_yes = str(r.get("clob_token_yes") or "")
                    ws_b = books_ws.get(tok_yes) or {}
                    ws_s = spots_ws.get(sym) or {}
                    m_bid = float(ws_b.get("best_bid") or r.get("clob_best_bid_yes") or 0.0)
                    m_ask = float(ws_b.get("best_ask") or r.get("clob_best_ask_yes") or 0.0)
                    fair_p = float(r.get("calibrated_prob_yes") or r.get("market_prob_yes") or 0.5)
                    sec_rem = float(r.get("seconds_to_expiry") or 0.0)
                    iv = float(r.get("short_interval_sec") or 300.0)
                    sigma_1m = float(r.get("sigma_1m_pct") or 0.15)
                    q = compute_logit_as_quotes(
                        fair_prob=fair_p,
                        market_bid=m_bid,
                        market_ask=m_ask,
                        seconds_remaining=sec_rem,
                        interval_sec=iv,
                        belief_vol_logit_per_sqrt_min=max(0.25, min(1.20, sigma_1m * 2.4)),
                        tick_size=float(ws_b.get("tick_size") or 0.01),
                        spot_pulse_bps=float(ws_s.get("pulse_250ms_bps") or 0.0),
                        ofi_imbalance=float(ws_s.get("ofi_imbalance") or 0.0),
                    )
                    quotes.append({
                        "market_id": str(r.get("market_id") or ""),
                        "symbol": sym.replace("USDT", ""),
                        "interval_min": max(1, int(iv) // 60),
                        "seconds_to_expiry": int(sec_rem),
                        "market_bid": round(m_bid, 4),
                        "market_ask": round(m_ask, 4),
                        **q.to_dict(),
                    })
                arbs = detect_cross_duration_arbitrage(rows)

            handler._send_json({
                "ok": True,
                "ws": {
                    "running": ws_snap.get("running"),
                    "binance_connected": ws_snap.get("binance_connected"),
                    "clob_connected": ws_snap.get("clob_connected"),
                    "binance_avg_latency_ms": ws_snap.get("binance_avg_latency_ms"),
                    "clob_min_age_ms": ws_snap.get("clob_min_age_ms"),
                    "binance_msg_count": ws_snap.get("binance_msg_count"),
                    "clob_msg_count": ws_snap.get("clob_msg_count"),
                    "subscribed_assets": ws_snap.get("subscribed_assets"),
                },
                "quotes": quotes,
                "cross_duration_arbs": arbs,
                "auto_backtest": cached_bt,
                "autopilot_status": orch.get_status(),
            })
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"PrismMake 状态读取失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/status":
        try:
            orch = _resolve_orchestrator(srv)
            deb_cache = orch.get_cached_payload("prism_mind_auto_debate") or {}
            cf_cache = orch.get_cached_payload("prism_mind_critic_and_forge") or {}
            mem_sum = cf_cache.get("memory_summary") or EpisodicReflectionMemory().summary(limit=15)
            st_ap = orch.get_status()
            handler._send_json({
                "ok": True,
                "auto_debates": deb_cache.get("verdicts") or [],
                "latest_debate": deb_cache.get("latest"),
                "auto_forge": cf_cache.get("forge_audit"),
                "memory": mem_sum,
                "mind_auto_llm": bool(st_ap.get("mind_auto_llm")),
                "mind_debate_use_llm": bool(st_ap.get("mind_debate_use_llm")),
                "autopilot_status": st_ap,
            })
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"PrismMind 状态读取失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/memory":
        try:
            mem = EpisodicReflectionMemory().summary(limit=20)
            handler._send_json({"ok": True, **mem})
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"读取情景记忆失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/hypotheses":
        try:
            dom = str((qs.get("domain") or ["all"])[0] or "all").strip().lower()
            orch = _resolve_orchestrator(srv)
            reg = HypothesisRegistry(
                path=getattr(orch, "hypothesis_registry_path", None),
                memory_path=getattr(orch, "memory_path", None),
            )
            handler._send_json(reg.snapshot(domain=dom), 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"读取跨市场假设台账失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/superforecaster/status":
        try:
            orch = _resolve_orchestrator(srv)
            arena = SuperforecasterBrierArena(memory_path=getattr(orch, "memory_path", None))
            fetch_evts = str((qs.get("fetch_events") or ["0"])[0] or "0").strip().lower() in {"1", "true", "yes"}
            lim = max(1, min(15, int(_safe_float((qs.get("limit") or ["8"])[0], 8) or 8)))
            events = tool_fetch_polymarket_slow_events(limit=lim) if fetch_evts else []
            handler._send_json({
                "ok": True,
                "arena": arena.summary(),
                "slow_events": events,
            }, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"读取 Superforecaster 状态失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/market-narrative/status":
        try:
            orch = _resolve_orchestrator(srv)
            dom = str((qs.get("domain") or ["all"])[0] or "all").strip().lower()
            if dom not in {"tradfi", "crypto", "all"}:
                dom = "all"
            arena = MarketNarrativeArena(
                path=getattr(orch, "market_narrative_arena_path", None),
                memory_path=getattr(orch, "memory_path", None),
            )
            handler._send_json({"ok": True, "arena": arena.summary(domain=dom)}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"读取美股/加密叙事侦探状态失败：{err}")}, 500)
        return True

    if path == "/api/industrial/overview":
        try:
            lat_ms = int(_safe_float((qs.get("latency_ms") or ["500"])[0], 500) or 500)
            lat_ms = max(0, min(10000, lat_ms))
            ov = build_industrial_overview(
                local_infra_latency_ms=lat_ms,
                record_regime_audit=False,
            )
            handler._send_json(ov, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"读取工业量化底座总览失败：{err}")}, 500)
        return True

    return False


def handle_dual_engine_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path == "/api/autopilot/control":
        try:
            orch = _resolve_orchestrator(srv)
            action = str(body.get("action") or "").strip().lower()
            job_id = str(body.get("job_id") or "").strip()
            dom = str(body.get("domain") or "").strip().lower() or None
            if action == "run_now":
                if not job_id:
                    handler._send_json({"ok": False, "error": "缺少 job_id"}, 400)
                    return True
                res = orch.run_job_now(job_id)
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200 if res.get("ok") else 400)
                return True
            if action == "pause_job":
                res = orch.pause_job(job_id)
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200 if res.get("ok") else 400)
                return True
            if action == "resume_job":
                res = orch.resume_job(job_id)
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200 if res.get("ok") else 400)
                return True
            if action == "pause_domain":
                if not dom:
                    handler._send_json({"ok": False, "error": "缺少目标分区 domain"}, 400)
                    return True
                res = orch.pause_domain(dom)
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200 if res.get("ok") else 400)
                return True
            if action == "resume_domain":
                if not dom:
                    handler._send_json({"ok": False, "error": "缺少目标分区 domain"}, 400)
                    return True
                res = orch.resume_domain(dom)
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200 if res.get("ok") else 400)
                return True
            if action == "run_domain_now":
                if not dom:
                    handler._send_json({"ok": False, "error": "缺少目标分区 domain"}, 400)
                    return True
                res = orch.run_domain_now(dom)
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200 if res.get("ok") else 400)
                return True
            if action == "pause_all":
                res = orch.pause_all()
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200)
                return True
            if action == "resume_all":
                res = orch.resume_all()
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200)
                return True
            if action == "set_mind_auto_llm":
                res = orch.set_mind_auto_llm(bool(body.get("enabled")))
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200)
                return True
            if action == "set_mind_debate_llm":
                res = orch.set_mind_debate_llm(bool(body.get("enabled")))
                handler._send_json({**res, "center": orch.get_status(domain=dom)}, 200)
                return True
            handler._send_json({"ok": False, "error": f"未知调度指令：{action}"}, 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"调度控制失败：{err}")}, 500)
        return True

    if path == "/api/prism-make/ws-start":
        try:
            orch = _resolve_orchestrator(srv)
            res = orch.run_job_now("prism_make_ws_sync")
            ws_snap = get_global_dual_ws(auto_start=True).snapshot()
            handler._send_json({"ok": True, "summary": res.get("summary", ""), "ws": ws_snap})
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"启动双路 WS 失败：{err}")}, 500)
        return True

    if path == "/api/prism-make/backtest":
        try:
            size = max(1.0, min(500.0, float(_safe_float(body.get("order_size_shares"), 10.0) or 10.0)))
            max_inv = max(size, min(5000.0, float(_safe_float(body.get("max_inventory_shares"), 30.0) or 30.0)))
            res = run_causal_maker_backtest(order_size_shares=size, max_inventory_shares=max_inv)
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"因果做市回测失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/debate":
        try:
            subject = str(body.get("subject") or "").strip()
            if not subject:
                handler._send_json({"ok": False, "error": "请输入要研投的事件问题或资产代码"}, 400)
                return True
            domain = str(body.get("domain") or "prediction").strip().lower()
            if domain not in {"prediction", "equity", "crypto"}:
                domain = "prediction"
            m_prob = float(_safe_float(body.get("market_prob"), 0.50) or 0.50)
            q_raw = body.get("quant_prior_prob")
            q_prob = float(_safe_float(q_raw, None)) if q_raw not in (None, "") else None
            use_llm = bool(body.get("use_llm", False))
            fetch_news = bool(body.get("fetch_news", False))
            deep_thinking = bool(body.get("deep_thinking", False))
            verdict = run_prism_mind_debate(
                subject=subject,
                domain=domain,
                market_prob=m_prob,
                quant_prior_prob=q_prob,
                use_llm=use_llm,
                fetch_news=fetch_news,
                deep_thinking=deep_thinking,
                runtime_config_path=srv.runtime_config_path,
            )
            handler._send_json({"ok": True, **verdict}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"PrismMind 研投失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/forge":
        try:
            prompt = str(body.get("prompt") or "").strip()
            custom_code = body.get("custom_code")
            res = forge_and_audit_strategy(
                prompt=prompt or "双均线动量突破 + 低波动率过滤",
                custom_code=str(custom_code) if custom_code else None,
                use_subprocess_sandbox=True,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"策略工坊审计失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/hypotheses/propose":
        try:
            dom = str(body.get("domain") or "tradfi").strip().lower()
            title = str(body.get("title") or "").strip()
            prompt = str(body.get("prompt") or title).strip()
            custom_code = body.get("custom_code")
            symbol = str(body.get("symbol") or "").strip() or None
            if not prompt and not custom_code:
                handler._send_json({"ok": False, "error": "请输入假设思路或策略代码"}, 400)
                return True
            orch = _resolve_orchestrator(srv)
            reg = HypothesisRegistry(
                path=getattr(orch, "hypothesis_registry_path", None),
                memory_path=getattr(orch, "memory_path", None),
            )
            res = reg.propose(
                domain=dom,
                title=title,
                prompt=prompt,
                custom_code=str(custom_code) if custom_code else None,
                symbol=symbol,
                evaluate_now=True,
                allow_network=bool(getattr(srv, "enable_background_feeds", False)),
                use_subprocess_sandbox=True,
            )
            handler._send_json({**res, "snapshot": reg.snapshot(domain=dom)}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"提交假设失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/hypotheses/evolve":
        try:
            dom = str(body.get("domain") or "all").strip().lower()
            orch = _resolve_orchestrator(srv)
            reg = HypothesisRegistry(
                path=getattr(orch, "hypothesis_registry_path", None),
                memory_path=getattr(orch, "memory_path", None),
            )
            res = reg.evolve_domain(
                domain=dom,
                allow_network=bool(getattr(srv, "enable_background_feeds", False)),
                use_subprocess_sandbox=True,
                include_retired=bool(body.get("include_retired", False)),
            )
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"执行假设演化失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/superforecaster/investigate":
        try:
            q = str(body.get("question") or body.get("subject") or "").strip()
            if not q:
                handler._send_json({"ok": False, "error": "请输入或选择一个预测市场慢速事件问题"}, 400)
                return True
            m_prob = float(_safe_float(body.get("market_prob"), 0.50) or 0.50)
            mid = str(body.get("market_id") or "").strip()
            desc = str(body.get("description") or "").strip()
            res_src = str(body.get("resolution_source") or "").strip()
            end_d = str(body.get("end_date") or "").strip()
            use_llm = bool(body.get("use_llm", True))
            rec_arena = bool(body.get("record_to_arena", True))
            orch = _resolve_orchestrator(srv)
            rep = run_superforecaster_investigation(
                question=q,
                market_prob=m_prob,
                market_id=mid,
                description=desc,
                resolution_source=res_src,
                end_date=end_d,
                use_llm=use_llm,
                record_to_arena=rec_arena,
                runtime_config_path=srv.runtime_config_path,
                memory_path=getattr(orch, "memory_path", None),
            )
            handler._send_json(rep, 200 if rep.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"Superforecaster 多轮侦查失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/superforecaster/settle":
        try:
            orch = _resolve_orchestrator(srv)
            arena = SuperforecasterBrierArena(memory_path=getattr(orch, "memory_path", None))
            res = arena.settle_open_forecasts()
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"Brier 赛马官方结算失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/market-narrative/investigate":
        try:
            dom = str(body.get("domain") or "tradfi").strip().lower()
            if dom not in {"tradfi", "crypto"}:
                handler._send_json({"ok": False, "error": "domain 必须为 tradfi 或 crypto"}, 400)
                return True
            sym = str(body.get("symbol") or ("SPY" if dom == "tradfi" else "BTCUSDT")).strip().upper()[:16]
            h_days = max(1, min(30, int(_safe_float(body.get("horizon_days"), 5) or 5)))
            use_llm = bool(body.get("use_llm", True))
            record_arena = bool(body.get("record_arena", True))
            orch = _resolve_orchestrator(srv)
            rep = run_market_narrative_investigation(
                domain=dom,
                symbol=sym,
                horizon_days=h_days,
                use_llm=use_llm,
                record_arena=record_arena,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
                arena_path=getattr(orch, "market_narrative_arena_path", None),
                memory_path=getattr(orch, "memory_path", None),
            )
            handler._send_json(rep, 200 if rep.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"美股/加密叙事多轮侦查失败：{err}")}, 500)
        return True

    if path == "/api/prism-mind/market-narrative/settle":
        try:
            dom = str(body.get("domain") or "all").strip().lower()
            if dom not in {"tradfi", "crypto", "all"}:
                dom = "all"
            orch = _resolve_orchestrator(srv)
            arena = MarketNarrativeArena(
                path=getattr(orch, "market_narrative_arena_path", None),
                memory_path=getattr(orch, "memory_path", None),
            )
            res = arena.settle_due_assessments(domain=dom)
            handler._send_json(res, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"美股/加密真实行情结算失败：{err}")}, 500)
        return True

    if path == "/api/industrial/run-audit":
        try:
            lat_ms = int(_safe_float(body.get("latency_ms"), 500) or 500)
            lat_ms = max(0, min(10000, lat_ms))
            ov = build_industrial_overview(
                local_infra_latency_ms=lat_ms,
                record_regime_audit=True,
            )
            handler._send_json(ov, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"执行工业级底座审计失败：{err}")}, 500)
        return True

    if path == "/api/industrial/ingest-note":
        try:
            title = str(body.get("title") or "").strip()
            content = str(body.get("content") or "").strip()
            domain = str(body.get("domain") or "").strip().lower() or None
            lat_ms = int(_safe_float(body.get("latency_ms"), 500) or 500)
            lat_ms = max(0, min(10000, lat_ms))
            if not content:
                handler._send_json({"ok": False, "error": "请先输入研报笔记或交易思路正文"}, 400)
                return True
            orch = _resolve_orchestrator(srv)
            res = ingest_note_and_research(
                title=title or "看板录入研究笔记",
                content=content,
                domain=domain,
                registry_path=getattr(orch, "hypothesis_registry_path", None),
                memory_path=getattr(orch, "memory_path", None),
                allow_network=False,
                use_subprocess_sandbox=False,
                local_infra_latency_ms=lat_ms,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"知识库入库与四重绞肉机验证失败：{err}")}, 500)
        return True

    if path == "/api/industrial/sync-data":
        try:
            force = bool(body.get("force", True))
            max_age = 0.0 if force else 12.0
            sync_res = sync_cross_asset_daily_history(max_age_hours=max_age)
            ov = build_industrial_overview(local_infra_latency_ms=500, record_regime_audit=False)
            handler._send_json({"ok": bool(sync_res.get("ok")), "sync": sync_res, "overview": ov}, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"跨资产真数据同步失败：{err}")}, 500)
        return True

    return False
