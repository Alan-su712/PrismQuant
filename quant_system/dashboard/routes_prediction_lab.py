"""预测市场 (Polymarket / Binance Short) 与全自动调度器状态路由处理器。"""

from __future__ import annotations

import math
import sys
from datetime import datetime, timezone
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

PREDICTION_LAB_GET_PATHS: frozenset[str] = frozenset(
    {
        "/api/prediction/overview",
        "/api/prediction/book",
        "/api/prediction/binance/depth",
        "/api/prediction/route-a/status",
        "/api/prediction/ledger/archives",
        "/api/prediction/ledger/archive",
        "/api/autopilot/status",
        "/api/autopilot/center",
    }
)

PREDICTION_LAB_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/prediction/scan",
        "/api/prediction/paper-bet",
        "/api/prediction/auto-toggle",
        "/api/prediction/backtest",
        "/api/prediction/arb-scan",
        "/api/prediction/arb-execute",
        "/api/prediction/clob-preview",
        "/api/prediction/binance/probe",
        "/api/prediction/reset",
        "/api/prediction/ledger/archive-v2",
        "/api/prediction/close-early",
        "/api/autopilot/control",
        "/api/autopilot/run",
    }
)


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


def _prediction_archive_dir() -> Path:
    ledger_path = _resolved_pred_ledger_override() or _ORIG_PRED_LEDGER_PATH
    return Path(ledger_path).parent / "archive"


def _summarize_archived_ledger_doc(path: Path, doc: dict[str, Any]) -> dict[str, Any]:
    settled = doc.get("settled") if isinstance(doc.get("settled"), list) else []
    positions = doc.get("positions") if isinstance(doc.get("positions"), list) else []
    arbs = doc.get("arb_baskets") if isinstance(doc.get("arb_baskets"), list) else []
    wins = sum(1 for r in settled if isinstance(r, dict) and bool(r.get("outcome_won") or r.get("pnl_usd", 0) > 0))
    stat = path.stat()
    return {
        "filename": path.name,
        "schema_version": int(doc.get("schema_version") or 1),
        "cohort": str(doc.get("cohort") or "legacy_v1"),
        "initial_capital_usd": round(_safe_float(doc.get("initial_capital_usd", 1000.0)), 2),
        "cash_usd": round(_safe_float(doc.get("cash_usd", 0.0)), 2),
        "realized_pnl_usd": round(_safe_float(doc.get("realized_pnl_usd", 0.0)), 2),
        "open_count": len(positions),
        "settled_count": len(settled),
        "win_count": wins,
        "arb_count": len(arbs),
        "updated_utc": str(doc.get("updated_utc") or ""),
        "size_bytes": int(stat.st_size),
        "mtime_ts": round(float(stat.st_mtime), 3),
        "read_only": True,
    }


def _list_archived_prediction_ledgers(archive_dir: Path | None = None) -> list[dict[str, Any]]:
    adir = Path(archive_dir) if archive_dir is not None else _prediction_archive_dir()
    if not adir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for fpath in adir.glob("*.json"):
        if not fpath.is_file():
            continue
        doc = _read_json(fpath)
        if not isinstance(doc, dict):
            continue
        try:
            entries.append(_summarize_archived_ledger_doc(fpath, doc))
        except OSError:
            continue
    entries.sort(key=lambda x: (float(x.get("mtime_ts") or 0.0), str(x.get("filename") or "")), reverse=True)
    return entries


def _load_archived_prediction_ledger(filename: str, archive_dir: Path | None = None) -> tuple[int, dict[str, Any]]:
    name = str(filename or "").strip()
    if (not name) or (Path(name).name != name) or ("/" in name) or ("\\" in name) or (".." in name) or (not name.lower().endswith(".json")):
        return 400, {"ok": False, "code": "INVALID_ARCHIVE_FILENAME", "error": "归档文件名非法（仅允许 archive 目录下的 .json 文件名）"}
    adir = (Path(archive_dir) if archive_dir is not None else _prediction_archive_dir()).resolve()
    if not adir.is_dir():
        return 404, {"ok": False, "code": "ARCHIVE_NOT_FOUND", "error": "历史归档目录不存在"}
    target = (adir / name).resolve()
    try:
        target.relative_to(adir)
    except ValueError:
        return 400, {"ok": False, "code": "INVALID_ARCHIVE_FILENAME", "error": "禁止越界路径访问"}
    if not target.is_file():
        return 404, {"ok": False, "code": "ARCHIVE_NOT_FOUND", "error": f"未找到历史归档文件：{name}"}
    doc = _read_json(target)
    if not isinstance(doc, dict):
        return 500, {"ok": False, "code": "ARCHIVE_CORRUPT", "error": f"历史归档文件解析失败：{name}"}
    summary = _summarize_archived_ledger_doc(target, doc)
    settled = doc.get("settled") if isinstance(doc.get("settled"), list) else []
    positions = doc.get("positions") if isinstance(doc.get("positions"), list) else []
    arbs = doc.get("arb_baskets") if isinstance(doc.get("arb_baskets"), list) else []
    return 200, {
        "ok": True,
        "read_only": True,
        "excluded_from_v2_calibration": True,
        "summary": summary,
        "positions": list(positions[:50]),
        "settled": list(reversed(settled))[:150],
        "arb_baskets": list(arbs[:30]),
    }


def _autopilot_guard(srv: Any, action: str, domain: str | None, expected: dict | None):
    from quant_system.engine.runner import is_kill_switch_active
    from quant_system.runtime_config import (
        DEFAULT_RUNTIME_CONFIG_PATH, VENUE_PRESETS, RuntimeConfigConflict, is_crypto_venue, read_strict_settings_json,
    )

    pause = action in {"pause_domain", "pause_job"}
    source_venue = expected["venue"] if expected is not None else None

    def check(actual: str, running: bool) -> str | None:
        if actual and domain and domain != actual:
            raise RuntimeConfigConflict("AUTOPILOT_DOMAIN_CONFLICT")
        if pause and expected is None:
            return
        if not pause and is_kill_switch_active(srv.kill_switch_path):
            raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")
        try:
            cfg = read_strict_settings_json(Path(srv.runtime_config_path or DEFAULT_RUNTIME_CONFIG_PATH))
        except FileNotFoundError:
            if expected is not None:
                raise RuntimeConfigConflict() from None
            cfg = UserRuntimeConfig().to_dict()
        except (OSError, ValueError, RecursionError):
            raise RuntimeConfigConflict() from None
        venue = cfg.get("venue") if isinstance(cfg, dict) else None
        if (not isinstance(venue, str) or venue not in VENUE_PRESETS or cfg.get("execution_mode") != "paper"
                or cfg.get("market_track", VENUE_PRESETS[venue]["market_track"]) != VENUE_PRESETS[venue]["market_track"]
                or not pause and any(cfg.get(key, False) is not False for key in ("live_auto_trade_enabled", "prediction_live_enabled"))):
            raise RuntimeConfigConflict()
        if source_venue is not None and venue != source_venue:
            raise RuntimeConfigConflict()
        if expected is not None and ((not pause and not running)
                                     or domain != ("crypto" if is_crypto_venue(venue) else "tradfi")):
            raise RuntimeConfigConflict()
        return venue

    # 解析账户路径前先检查一次，避免旧设置读取器把损坏文件回退成模拟配置。
    source_venue = check("", True)
    return check


def _get_autopilot_orch(srv: Any) -> Any:
    from quant_system.dashboard.autopilot_orchestrator import get_autopilot_orchestrator

    return get_autopilot_orchestrator(
        runtime_config_path=srv.runtime_config_path,
        secrets_path=srv.secrets_path,
        kill_switch_path=srv.kill_switch_path,
        risk_radar_path=getattr(srv, "risk_radar_path", None),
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
    if path == "/api/prediction/binance/depth":
        from quant_system.prediction.binance_depth import read_depth
        from quant_system.prediction.binance_prediction_client import BinancePredictionClient

        try:
            result = read_depth(BinancePredictionClient.from_runtime(secrets_path=srv.secrets_path, timeout=4.0), qs)
        except Exception:
            result = {"ok": False, "code": "BINANCE_UNAVAILABLE"}
        handler._send_json(result, 200)
        return True

    if path == "/api/prediction/book":
        _handle_prediction_book(handler, qs)
        return True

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

    if path == "/api/prediction/ledger/archives":
        try:
            items = _list_archived_prediction_ledgers()
            handler._send_json(
                {
                    "ok": True,
                    "read_only": True,
                    "excluded_from_v2_calibration": True,
                    "archives": items,
                },
                200,
            )
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取历史归档列表失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/ledger/archive":
        try:
            fname = str((qs.get("file") or [""])[0] or "").strip()
            code, payload = _load_archived_prediction_ledger(fname)
            handler._send_json(payload, code)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"读取历史归档明细失败：{type(err).__name__}: {err}")},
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
                    env_var=None,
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
            ledger_meta = {
                "schema_version": int(p_ledger.get("schema_version") or 1),
                "cohort": str(p_ledger.get("cohort") or "legacy_v1"),
                "created_utc": str(p_ledger.get("created_utc") or ""),
                "archived_from_path": str(p_ledger.get("archived_from_path") or ""),
                "archive_reason": str(p_ledger.get("archive_reason") or ""),
            }
            barrier_l2_stats: dict[str, Any] = {}
            try:
                import quant_system.prediction.l2_tick_recorder as _l2_rec

                stats_fn = getattr(_l2_rec, "get_barrier_l2_recorder_stats", None)
                if callable(stats_fn):
                    barrier_l2_stats = dict(stats_fn() or {})
            except Exception:  # noqa: BLE001
                barrier_l2_stats = {"files_count": 0, "total_bytes": 0, "error": "unavailable"}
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
                    "schema_version": ledger_meta["schema_version"],
                    "cohort": ledger_meta["cohort"],
                    "ledger_meta": ledger_meta,
                    "archived_ledgers": _list_archived_prediction_ledgers(),
                    "barrier_l2_stats": barrier_l2_stats,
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
                            1
                            for o in (arb_doc.get("opportunities") or [])
                            if isinstance(o, dict)
                            and o.get("executable")
                            and o.get("complete_event_verified", True)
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


def _selected_market(rows, target: str):
    found = [r for r in rows if isinstance(r, dict) and str(r.get("market_id") or "") == target]
    return found[0] if len(found) == 1 else None


def _stored_contract(target: str, side: str, *, include_position: bool) -> tuple | None:
    """只读本机正式扫描和指定纸盘，不能把缓存、用户给出的标识或估值当作实时盘口。"""
    from quant_system.paths import PREDICTION_DERIBIT_SCAN_PATH
    from quant_system.prediction.prediction_ledger import _can_trade
    from quant_system.runtime_config import RuntimeConfigConflict, read_strict_settings_json

    def matches(path: Path, key: str, venue: str) -> list[dict]:
        try:
            doc = read_strict_settings_json(path)
        except FileNotFoundError:
            return []
        except (OSError, ValueError, RecursionError):
            raise RuntimeConfigConflict() from None
        if not isinstance(doc, dict) or not isinstance(doc.get(key), list):
            raise RuntimeConfigConflict()
        rows = []
        for row in doc[key]:
            if not isinstance(row, dict):
                raise RuntimeConfigConflict()
            if str(row.get("market_id")) == target:
                if (type(row.get("market_id")) not in (str, int)
                        or doc.get("venue", venue if key == "rows" else None) != venue):
                    raise RuntimeConfigConflict()
                rows.append(row)
        return rows

    scan = matches(_resolved_pred_scan_path(), "rows", "polymarket")
    scan += matches(PREDICTION_DERIBIT_SCAN_PATH, "rows", "polymarket")
    held = matches(_resolved_pred_ledger_override() or _ORIG_PRED_LEDGER_PATH, "positions", "polymarket_paper") if include_position else []
    if len(scan) > 1 or len(held) > 1:
        raise RuntimeConfigConflict()
    if not scan and not held:
        return None
    now = datetime.now(timezone.utc)
    label = side.lower()
    identity = None
    for row in scan + held:
        token = row.get("clob_token_" + label)
        opposite = row.get("clob_token_no" if label == "yes" else "clob_token_yes")
        condition = row.get("condition_id")
        # 扫描缺少盘口时只用其合约标识取价，持仓仍须有原始成交依据。
        source = row.get("book_source", "CLOB_L2")
        fallback = source == "GAMMA_FALLBACK" and scan and row is scan[0] and row.get("book_verified") is False
        if (row.get("venue") != "polymarket" or row.get("research_only") or row.get("has_real_orderbook") is False
                or (source != "CLOB_L2" and not fallback) or row.get("clob_token_id", token) != token
                or row.get("market_baseline_source") == "KLINE_PROXY" or not _can_trade(row, now)
                or any(row.get(k, False) is not False for k in ("closed", "resolved", "archived"))
                or any(row.get(k, True) is not True for k in ("active", "acceptingOrders", "accepting_orders", "enableOrderBook", "enable_order_book"))
                or not all(isinstance(v, str) and v and v == v.strip() for v in (token, opposite, condition, row.get("end_date")))
                or token == opposite or row.get("conditionId", condition) != condition):
            raise RuntimeConfigConflict()
        if held and row is held[0] and (
            row.get("side") != side or row.get("clob_token_id") != token or not row.get("opened_utc")
            or type(row.get("shares")) not in (int, float) or not 0 < row["shares"] < math.inf
        ):
            raise RuntimeConfigConflict()
        current = (condition, token, opposite, row["end_date"], row.get("event_id"))
        if identity is not None and current != identity:
            raise RuntimeConfigConflict()
        identity = current
    return identity


def _handle_prediction_book(handler, qs) -> None:
    import time
    from quant_system.prediction.polymarket_client import PolymarketClient, snapshot_book, visible_book_now
    from quant_system.runtime_config import RuntimeConfigConflict

    if (set(qs) != {"market_id", "side"} or qs["side"] not in (["YES"], ["NO"])
            or not isinstance(qs["market_id"], list) or len(qs["market_id"]) != 1
            or not isinstance(qs["market_id"][0], str) or not qs["market_id"][0].strip()):
        handler._send_json({"ok": False, "error": "请指定唯一市场编号和 YES 或 NO 方向"}, 400)
        return
    target, side = qs["market_id"][0], qs["side"][0]
    try:
        selected = _stored_contract(target, side, include_position=True)
        if selected is None:
            handler._send_json({"ok": False, "error": "未找到该市场的正式持仓或扫描记录"}, 404)
            return
        condition, token, opposite = selected[:3]
        from quant_system.prediction.dual_ws_feed import get_global_dual_ws
        pair = (token, opposite) if side == "YES" else (opposite, token)
        feed = get_global_dual_ws()
        feed.prioritize_pair(*pair)
        client = None
        failed = False
        try:
            # 公开订阅只用于预览，确认时仍独立获取同侧交易所盘口。
            if all(x and x.isascii() and x.isdecimal() for x in pair):
                feed.start()
            client = PolymarketClient()
            client.wait_for_depth = feed.wait_for_depth
            raw = feed.selected_depth(token, condition)
            if not raw:
                started = time.monotonic()
                raw = client.fetch_clob_book(token, timeout=8.5)
                # 接口在途也可能已推进序号。只用同一方向较新的完整盘口，静默时用完剩余预览预算。
                if not raw and getattr(client, "book_rejection", "") == "BOOK_STALE" and all(x.isdecimal() for x in pair):
                    # 先计算已用时间，避免截止时间跨精度边界时剩余额度超过原预算。
                    while (remaining := 8.5 - (time.monotonic() - started)) > 0:
                        if feed.wait_for_depth(token, condition, remaining):
                            break
                if raw and (latest := feed.selected_depth(token, condition)) and latest["book_ts"] > (raw.get("book_ts") or 0):
                    raw = latest
        except Exception as exc:
            status = getattr(exc, "_http_status", None)
            if status in (404, 410):
                handler._send_json({"ok": False, "code": "BOOK_UNAVAILABLE", "error": "交易所已无该盘口，请重新扫描事件"}, 410)
                return
            if status == 429:
                handler._send_json({"ok": False, "code": "BOOK_RATE_LIMIT", "error": "交易所取价限流"}, 429)
                return
            failed = True
            raw = None
        if not raw:
            # 请求在途时可能已收到完整新帧，仍须经过下游合约与时间复核。
            try:
                raw = feed.selected_depth(token, condition)
            except Exception:
                failed = True
            if not raw and failed:
                handler._send_json({"ok": False, "code": "BOOK_NETWORK", "error": "预测市场盘口请求失败，请检查网络后重试"}, 502)
                return
        if selected != _stored_contract(target, side, include_position=True):
            raise RuntimeConfigConflict()
        book = snapshot_book(visible_book_now(raw, token, condition))
        if not book or not book["book_verified"] or book.get("book_source") != "CLOB_L2":
            reason = getattr(client, "book_rejection", "") if not raw else ""
            handler._send_json({"ok": False, "code": reason or "BOOK_UNVERIFIED", "error": "实时盘口缺失、过期或来源不符"}, 409)
            return
    except (RuntimeConfigConflict, ValueError, OverflowError):
        handler._send_json({"ok": False, "code": "CONTRACT_CHANGED", "error": "合约记录不唯一、已变更或已截止"}, 409)
        return
    handler._send_json({"ok": True, "market_id": target, "side": side, "condition_id": condition, "book": book}, 200)


def _valid_order_condition(expected, *, closing: bool) -> bool:
    fields = {"opened_utc", "side", "clob_token_id"} if closing else {"condition_id", "clob_token_id"}
    if not isinstance(expected, dict) or set(expected) != (fields | {"shares"} if closing else fields):
        return False
    if not all(isinstance(expected[k], str) and expected[k].strip() for k in fields):
        return False
    return not closing or (type(expected["shares"]) in (int, float) and 0 < expected["shares"] < math.inf)


def _prepare_manual_paper(srv):
    """取报价前绑定模拟授权，不持锁等行情。记账前和原子替换前必须再核对。"""
    from quant_system.io_utils import FileLock
    from quant_system.runtime_config import (
        DEFAULT_RUNTIME_CONFIG_PATH, RuntimeConfigConflict, _load_checked_config_unlocked, _runtime_config_lock_path,
    )

    path = Path(srv.runtime_config_path or DEFAULT_RUNTIME_CONFIG_PATH)
    with FileLock(_runtime_config_lock_path(path)):
        guard = _autopilot_guard(srv, "run_job", None, None)
        cfg = _load_checked_config_unlocked(path)
        configured = path.is_file()

    def write(method, *, contract_guard=None, **kwargs):
        def verify():
            if contract_guard is not None:
                contract_guard()
            current = _load_checked_config_unlocked(path)
            guard("", True)
            if (configured != path.is_file() or cfg.updated_at != current.updated_at
                    or cfg.venue != current.venue or cfg.execution_mode != current.execution_mode
                    or cfg.prediction_live_enabled or current.prediction_live_enabled
                    or cfg.prediction_auto_enabled != current.prediction_auto_enabled
                    or cfg.prediction_paper_capital_usd != current.prediction_paper_capital_usd):
                raise RuntimeConfigConflict()

        with FileLock(_runtime_config_lock_path(path)):
            verify()
            return method(commit_guard=verify, **kwargs)

    return cfg, write


def handle_prediction_lab_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    expected = body.get("expected")
    if "expected" in body and path in {"/api/prediction/paper-bet", "/api/prediction/close-early"}:
        if "market_id" not in body or not _valid_order_condition(expected, closing=path.endswith("close-early")):
            handler._send_json({"ok": False, "error": "确认条件不完整或格式无效"}, 400)
            return True

    if path in ("/api/prediction/paper-bet", "/api/prediction/clob-preview"):
        key = body.get("market_id")
        stake = _safe_float(body.get("stake_usd"))
        allowed = {"YES", "NO", "BET_YES", "BET_NO", "UP", "DOWN"} if path.endswith("paper-bet") else {"BUY", "SELL"}
        if (("market_id" in body and (type(key) not in (str, int) or not str(key or "").strip()))
                or ("stake_usd" in body and (stake is None or stake <= 0))
                or ("side" in body and str(body["side"]).strip().upper() not in allowed)):
            handler._send_json({"ok": False, "error": "明确指定的合约、方向或金额无效"}, 400)
            return True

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
        from quant_system.prediction.polymarket_client import PolymarketClient, book_evidence, snapshot_book, visible_book
        from quant_system.prediction.prediction_ledger import PredictionLedgerError, PredictionPaperLedger, _can_trade
        from quant_system.runtime_config import RuntimeConfigConflict

        try:
            rt_cfg, write = _prepare_manual_paper(srv)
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
            row = _selected_market(rows_all, target_id) if target_id else None
            if target_id and row is None:
                handler._send_json({"ok": False, "error": "指定合约不存在或存在多条扫描记录，请刷新"}, 409)
                return True
            if expected is not None and expected["condition_id"] != row.get("condition_id"):
                raise RuntimeConfigConflict()
            if not target_id:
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
            mkt_yes = _safe_float(row.get("market_prob_yes"))
            cal_yes = _safe_float(row.get("calibrated_prob_yes", mkt_yes))
            mkt_no = _safe_float(row.get("market_prob_no", 1.0 - mkt_yes if mkt_yes is not None else None))
            cal_no = _safe_float(row.get("calibrated_prob_no", 1.0 - cal_yes if cal_yes is not None else None))
            if any(p is None or not 0 < p < 1 for p in (mkt_yes, cal_yes, mkt_no, cal_no)):
                handler._send_json({"ok": False, "error": "合约概率无效，不能生成模拟交易"}, 400)
                return True
            if req_side in {"YES", "BET_YES", "UP"}:
                side = "BET_YES"
            elif req_side in {"NO", "BET_NO", "DOWN"}:
                side = "BET_NO"
            else:
                side = str(row.get("action") or "BET_YES")
                if side == "PASS":
                    side = "BET_YES" if cal_yes >= mkt_yes else "BET_NO"
            cal_side = cal_yes if side == "BET_YES" else cal_no
            stake = _safe_float(body.get("stake_usd", row.get("suggested_stake_usd", 20.0)))
            label = "yes" if side == "BET_YES" else "no"
            token, condition = row.get("clob_token_" + label), row.get("condition_id")

            def check_contract():
                current = _stored_contract(target_id, label.upper(), include_position=False)
                opposite = row.get("clob_token_no" if label == "yes" else "clob_token_yes")
                if (current is None or current[:2] != (expected["condition_id"], expected["clob_token_id"])
                        or current != (condition, token, opposite, row.get("end_date"), row.get("event_id"))):
                    raise RuntimeConfigConflict()

            if expected is not None:
                check_contract()
            ask_key = "clob_best_ask_" + label
            missing_ask = expected is not None and req_side in ("YES", "NO") and row.get(ask_key) is None
            if (stake is None or stake <= .50 or side not in ("BET_YES", "BET_NO")
                    or row.get("venue") != "polymarket" or row.get("research_only")
                    or not all(isinstance(v, str) and v.strip() for v in (token, condition, row.get("end_date")))
                    or row.get("clob_token_yes") == row.get("clob_token_no")
                    or ask_key in row and not missing_ask and not .02 <= (_safe_float(row[ask_key]) or 0.) <= .98):
                handler._send_json({"ok": False, "error": "没有可用的同侧合约、价格、方向或金额"}, 400)
                return True
            try:
                raw_book = PolymarketClient().fetch_clob_book(token, timeout=6.0)
            except Exception:  # noqa: BLE001
                raw_book = None
            now = datetime.now(timezone.utc)
            book = snapshot_book(visible_book(raw_book, token, condition, now))
            if (not book or not book["book_verified"] or not .02 <= book["best_ask"] <= .98
                    or not _can_trade(row, now)):
                handler._send_json({"ok": False, "error": "同侧盘口无效、过期或合约已截止，未建仓"}, 409)
                return True
            out = write(
                ledger.place_paper_bet,
                contract_guard=check_contract if expected is not None else None,
                expected_ledger=ledger.state if expected is not None else None,
                market_id=str(row.get("market_id")),
                question=str(row.get("question_zh") or row.get("question") or ""),
                side=side,
                entry_prob=book["best_ask"],
                execution_book=book,
                calibrated_prob_side=cal_side,
                stake_usd=stake,
                extra_meta={
                    "is_crypto_short": bool(row.get("is_crypto_short")),
                    "strategy_pillar": "MANUAL_EVENT",
                    "analysis_pillar": str(row.get("strategy_pillar") or ("DERIBIT_SURFACE" if row.get("payoff_type") else "MANUAL_EVENT")),
                    "entry_mode": "MANUAL_EVENT_CARD",
                    "event_id": row.get("event_id"),
                    "condition_id": row.get("condition_id"),
                    "payoff_type": row.get("payoff_type"),
                    "event_start_utc": row.get("event_start_utc"),
                    "end_date": row.get("end_date"),
                    "underlying_symbol": row.get("underlying_symbol") or row.get("asset"),
                    "short_interval_sec": row.get("short_interval_sec"),
                    "outcome_yes": row.get("outcome_yes"),
                    "outcome_no": row.get("outcome_no"),
                    "venue": "polymarket",
                    "clob_token_yes": row.get("clob_token_yes"),
                    "clob_token_no": row.get("clob_token_no"),
                    "clob_token_id": token,
                    "book_source": "CLOB_L2",
                    **book_evidence(book),
                },
            )
            handler._send_json(out, 200 if out.get("ok") else 409 if out.get("ledger_changed") else 400)
        except (RuntimeConfigConflict, PredictionLedgerError):
            handler._send_json({"ok": False, "error": "模拟配置或账本无法确认，请刷新后重试"}, 409)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"预测模拟建仓失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/auto-toggle":
        from quant_system.engine.runner import is_kill_switch_active
        from quant_system.runtime_config import RuntimeConfigConflict

        try:
            from quant_system.prediction.auto_runner import get_prediction_auto_runner

            # 只接受显式开关或已知的模拟盘参数。仅改参数绝不能反转运行状态。
            flags = {"enabled": "prediction_auto_enabled", "allow_mid_sl": "prediction_allow_mid_sl",
                     "require_clob_l2": "prediction_require_clob_l2"}
            ranges = {
                "interval_sec": ("prediction_auto_interval_sec", 1, 300),
                "min_edge_pct": ("prediction_auto_min_edge_pct", 0.5, 50),
                "max_open_positions": ("prediction_auto_max_open", 1, 50),
                "early_tp_prob": ("prediction_early_tp_prob", 0.55, 0.99),
                "daily_loss_cap_pct": ("prediction_daily_loss_cap_pct", 1, 100),
            }
            patch = {}
            for key, value in body.items():
                if key in flags and isinstance(value, bool):
                    patch[flags[key]] = value
                elif key == "alpha_mode" and value in ("route_a_multi_alpha", "legacy_5m_twap"):
                    patch["prediction_alpha_mode"] = value
                elif key in ranges and isinstance(value, (int, float)) and not isinstance(value, bool):
                    attr, low, high = ranges[key]
                    if low <= value <= high and (key not in {"interval_sec", "max_open_positions"} or isinstance(value, int)):
                        patch[attr] = value
            if not patch or len(patch) != len(body):
                handler._send_json({"ok": False, "code": "INVALID_SETTINGS", "error": "请明确指定开关或有效的预测参数"}, 400)
                return True

            def _auto_toggle_mut(cfg: UserRuntimeConfig) -> None:
                for attr, value in patch.items():
                    setattr(cfg, attr, value)
                if cfg.prediction_auto_enabled:
                    if cfg.prediction_live_enabled:
                        raise RuntimeConfigConflict()
                    if is_kill_switch_active(srv.kill_switch_path):
                        raise RuntimeConfigConflict("KILL_SWITCH_ACTIVE")

            updated_cfg = update_runtime_config_atomic(_auto_toggle_mut, srv.runtime_config_path, strict_prediction=True)
            runner = get_prediction_auto_runner(
                runtime_config_path=srv.runtime_config_path,
                kill_switch_path=srv.kill_switch_path,
                secrets_path=srv.secrets_path,
            )
            if updated_cfg != load_runtime_config(srv.runtime_config_path, strict_prediction=True):
                raise RuntimeConfigConflict()
            auto_st = runner.sync_with_config(updated_cfg)
            handler._send_json({"ok": True, "auto_status": auto_st}, 200)
        except RuntimeConfigConflict as err:
            if str(err) == "KILL_SWITCH_ACTIVE":
                handler._send_json({"ok": False, "code": "KILL_SWITCH_ACTIVE", "error": "急停期间不能启动预测自治引擎"}, 403)
            else:
                handler._send_json({"ok": False, "code": "PREDICTION_MODE_CONFLICT", "error": "预测配置冲突，请刷新并确认实盘已关闭"}, 409)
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
        from quant_system.prediction.prediction_ledger import PredictionLedgerError
        from quant_system.runtime_config import RuntimeConfigConflict

        try:
            from quant_system.io_utils import FileLock
            from quant_system.prediction.combinatorial_arb import load_combinatorial_arb_scan, recheck_paper_arb
            from quant_system.prediction.prediction_ledger import PredictionPaperLedger
            from quant_system.runtime_config import DEFAULT_RUNTIME_CONFIG_PATH, _load_checked_config_unlocked, _runtime_config_lock_path

            arb_id = body.get("arb_id")
            stake_usd = _safe_float(body.get("stake_usd", 50.0))
            if not isinstance(arb_id, str) or not arb_id.strip() or stake_usd is None or not 5 <= stake_usd <= 200:
                handler._send_json({"ok": False, "error": "组合编号无效或总预算不在 5 至 200 美元内"}, 400)
                return True
            scan_doc = load_combinatorial_arb_scan() or {}
            target = recheck_paper_arb(scan_doc, arb_id, stake_usd, datetime.now(timezone.utc))
            if target is None:
                handler._send_json({"ok": False, "error": "组合仅供观察或缺少唯一、有效的模拟成交证据"}, 409)
                return True
            cfg_path = Path(srv.runtime_config_path or DEFAULT_RUNTIME_CONFIG_PATH)
            with FileLock(_runtime_config_lock_path(cfg_path)):
                # 只允许手工模拟。与已有配置写入共用锁，防切入实盘后沿用旧状态。
                guard = _autopilot_guard(srv, "run_job", None, None)
                rt_cfg = _load_checked_config_unlocked(cfg_path)
                ledger = PredictionPaperLedger(
                    _resolved_pred_ledger_override(), initial_capital=rt_cfg.prediction_paper_capital_usd,
                )
                guard("", True)
                out = ledger.place_paper_arb_basket(
                    arb_id=arb_id, arb_type=target["arb_type"], title=target.get("title") or arb_id,
                    legs=target["legs"], bundle_units=min(leg["asks"][0]["size"] for leg in target["legs"]),
                    budget_usd=stake_usd, source_scan=scan_doc,
                    commit_guard=lambda: guard("", True),
                    guaranteed_payout_per_unit=target["guaranteed_payout_per_unit"],
                )
            handler._send_json(out, 200 if out.get("ok") else 400)
        except PredictionLedgerError:
            handler._send_json({"ok": False, "error": "模拟账本来源或余额不可核验，未更改原文件"}, 409)
        except RuntimeConfigConflict:
            handler._send_json({"ok": False, "error": "当前模式、停机状态或配置不允许组合模拟建仓"}, 409)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"成套模拟建仓失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/clob-preview":
        try:
            from quant_system.prediction.clob_live_executor import (
                HARD_SINGLE_ORDER_CAP_USD,
                preview_or_submit_clob_maker_order,
            )

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            scan_doc = _read_json(_resolved_pred_scan_path()) or {}
            target_id = str(body.get("market_id") or "").strip()
            side = str(body.get("side") or "BUY").strip().upper()
            user_stake_cap = min(
                HARD_SINGLE_ORDER_CAP_USD,
                max(1.0, float(getattr(rt_cfg, "prediction_max_stake_usd", HARD_SINGLE_ORDER_CAP_USD) or HARD_SINGLE_ORDER_CAP_USD)),
            )
            raw_stake = _safe_float(body.get("stake_usd"), 10.0)
            stake_usd = max(1.0, min(user_stake_cap, float(raw_stake if raw_stake is not None else 10.0)))
            rows = scan_doc.get("rows") or []
            row = _selected_market(rows, target_id) if target_id else None
            if target_id and row is None:
                handler._send_json({"ok": False, "error": "预演合约不存在或扫描记录不唯一，请刷新"}, 409)
                return True
            # 手工指定合约代币时只能使用自带报价。未指定任何目标才允许网页预演首行。
            if not target_id and "token_id" not in body and rows:
                row = rows[0]
            token_id = str(body.get("token_id") or "").strip()
            if row is not None:
                yes = str(row.get("clob_token_yes") or "").strip()
                best_bid = _safe_float(row.get("clob_best_bid_yes"))
                best_ask = _safe_float(row.get("clob_best_ask_yes"))
                if (not yes or row.get("venue") != "polymarket" or yes == str(row.get("clob_token_no"))
                        or ("token_id" in body and token_id != yes)
                        or "order_book" in body or "book_fetched_at_ts" in body or "book_depth_usd" in body
                        or ("best_bid" in body and _safe_float(body["best_bid"]) != best_bid)
                        or ("best_ask" in body and _safe_float(body["best_ask"]) != best_ask)):
                    handler._send_json({"ok": False, "error": "合约标识与肯定方向盘口不一致"}, 400)
                    return True
                token_id = yes
            else:
                book = body.get("order_book") if isinstance(body.get("order_book"), dict) else {}
                best_bid = _safe_float(body.get("best_bid", book.get("best_bid")))
                best_ask = _safe_float(body.get("best_ask", book.get("best_ask")))
                if any(str(book[k]) != token_id for k in ("asset_id", "token_id") if k in book):
                    handler._send_json({"ok": False, "error": "自带盘口不属于指定合约"}, 400)
                    return True
            if not token_id or best_bid is None or best_ask is None or not 0 < best_bid < best_ask < 1:
                handler._send_json({"ok": False, "error": "预演需要同一合约的有效双边价格"}, 400)
                return True
            raw_sig_type = body.get("signature_type")
            sig_type = int(raw_sig_type) if isinstance(raw_sig_type, int) and not isinstance(raw_sig_type, bool) else 0
            raw_tick = _safe_float(body.get("tick_size"), None) if body.get("tick_size") is not None else None
            raw_fee = body.get("fee_rate_bps")
            fee_bps = int(raw_fee) if isinstance(raw_fee, int) and not isinstance(raw_fee, bool) else None
            out = preview_or_submit_clob_maker_order(
                token_id=token_id,
                side=side,
                best_bid=best_bid,
                best_ask=best_ask,
                order_book=body.get("order_book") if isinstance(body.get("order_book"), dict) else None,
                book_fetched_at_ts=_safe_float(body.get("book_fetched_at_ts"), None) if body.get("book_fetched_at_ts") is not None else None,
                book_depth_usd=_safe_float(body.get("book_depth_usd"), None) if body.get("book_depth_usd") is not None else None,
                stake_usd=stake_usd,
                post_only=True,
                signature_type=sig_type,
                maker_address=str(body.get("maker_address")).strip() if body.get("maker_address") else None,
                tick_size=raw_tick,
                fee_rate_bps=fee_bps,
                dry_run=True,
                runtime_config_path=srv.runtime_config_path,
                secrets_path=srv.secrets_path,
            )
            handler._send_json(out, 200 if out.get("ok") else 400)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"EIP-712 预检生成失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/ledger/archive-v2":
        try:
            from quant_system.prediction.auto_runner import get_prediction_auto_runner
            from quant_system.prediction.prediction_ledger import (
                archive_and_start_v2_clean_ledger,
                load_prediction_paper_ledger,
            )

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            raw_cap = body.get("initial_capital_usd") if body.get("initial_capital_usd") is not None else body.get("capital_usd")
            if raw_cap is not None and str(raw_cap).strip() != "":
                try:
                    cap_f = float(raw_cap)
                except (TypeError, ValueError):
                    handler._send_json({"ok": False, "error": "初始资金必须为有效数字"}, 400)
                    return True
                if not math.isfinite(cap_f) or cap_f < 50.0 or cap_f > 1_000_000.0:
                    handler._send_json({"ok": False, "error": "初始资金必须落在 [$50, $1,000,000] 之间"}, 400)
                    return True
                cap = round(cap_f, 2)

                def _pred_arch_cap_mut(cfg: UserRuntimeConfig) -> None:
                    cfg.prediction_paper_capital_usd = cap

                update_runtime_config_atomic(_pred_arch_cap_mut, srv.runtime_config_path)
            else:
                cap = float(rt_cfg.prediction_paper_capital_usd)

            reason = str(body.get("reason") or "v2_deribit_clean").strip()[:80] or "v2_deribit_clean"
            arch_out = archive_and_start_v2_clean_ledger(
                ledger_path=_resolved_pred_ledger_override(),
                initial_capital_usd=cap,
                reason=reason,
            )
            fresh_ledger = load_prediction_paper_ledger(
                _resolved_pred_ledger_override(),
                initial_capital=cap,
            )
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
            try:
                from quant_system.prediction.slow_lp_maker import reset_slow_lp_state

                reset_slow_lp_state()
            except Exception:  # noqa: BLE001
                pass
            try:
                if getattr(srv, "security_audit", None) is not None:
                    srv.security_audit.record(
                        "PREDICTION_LEDGER_ARCHIVED_V2",
                        "INFO",
                        {
                            "source": "/api/prediction/ledger/archive-v2",
                            "archive_path": arch_out.get("archive_path"),
                            "cohort": arch_out.get("cohort"),
                            "initial_capital_usd": cap,
                        },
                    )
            except Exception:  # noqa: BLE001
                pass
            resp_payload = dict(arch_out)
            resp_payload["ledger"] = fresh_ledger
            handler._send_json(resp_payload, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"归档并启动纯净 V2 账本失败：{type(err).__name__}: {err}")},
                500,
            )
        return True

    if path == "/api/prediction/reset":
        try:
            from quant_system.prediction.auto_runner import get_prediction_auto_runner
            from quant_system.prediction.prediction_ledger import PredictionPaperLedger

            rt_cfg = load_runtime_config(srv.runtime_config_path)
            raw_cap = body.get("capital_usd")
            cap = round(min(1_000_000.0, max(20.0, float(raw_cap))), 2) if (raw_cap is not None and str(raw_cap).strip() != "") else float(rt_cfg.prediction_paper_capital_usd)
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
        from quant_system.prediction.auto_runner import _exit_fill
        from quant_system.prediction.polymarket_client import PolymarketClient
        from quant_system.prediction.prediction_ledger import PredictionLedgerError, PredictionPaperLedger
        from quant_system.runtime_config import RuntimeConfigConflict

        target_id = body.get("market_id")
        if type(target_id) not in (str, int) or not str(target_id or "").strip() or "exit_prob" in body:
            handler._send_json({"ok": False, "error": "请指定合约，由服务端根据实时买盘核算平仓价格"}, 400)
            return True
        target_id = str(target_id).strip()
        try:
            rt_cfg, write = _prepare_manual_paper(srv)
            ledger = PredictionPaperLedger(
                _resolved_pred_ledger_override(), initial_capital=rt_cfg.prediction_paper_capital_usd,
            )
            pos = _selected_market(ledger.state.get("positions") or [], target_id)
            if expected is not None and (pos is None or type(pos.get("shares")) not in (int, float)
                                         or any(pos.get(k) != v for k, v in expected.items())):
                raise RuntimeConfigConflict()
            if pos is None:
                handler._send_json({"ok": False, "error": "未找到唯一对应的活跃预测持仓"}, 404)
                return True
            result = _exit_fill(pos, None, PolymarketClient(), None)
            if not result:
                handler._send_json({"ok": False, "error": "缺少本合约同侧、新鲜且足量的买盘，保留原持仓"}, 409)
                return True
            fill, _ = result
            out = write(
                ledger.close_position_early,
                market_id=target_id, exit_prob=fill["best_bid"], reason="MANUAL_EARLY_EXIT",
                exit_slippage_bps=fill["slippage_bps"], book_source="CLOB_L2",
                expected_position=pos, execution_fill=fill,
            )
            handler._send_json(out, 200 if out.get("ok") else 409 if out.get("position_changed") else 400)
        except (RuntimeConfigConflict, PredictionLedgerError):
            handler._send_json({"ok": False, "error": "模拟配置或账本无法确认，请刷新后重试"}, 409)
        except Exception:  # noqa: BLE001
            handler._send_json({"ok": False, "error": "盘中提前平仓失败，请核对账本"}, 500)
        return True

    if path in {"/api/autopilot/control", "/api/autopilot/run"}:
        from quant_system.runtime_config import RuntimeConfigConflict

        try:
            action = "run_now" if path.endswith("/run") else str(body.get("action") or "").strip().lower()
            job_id = str(body.get("job_id") or "").strip()
            dom = str(body.get("domain") or "").strip().lower() or None
            expected = body.get("expected")
            if "expected" in body and (
                set(body) - {"action", "domain", "job_id", "expected"}
                or path.endswith("/run") and "action" in body
                or not isinstance(expected, dict) or set(expected) != {"venue", "execution_mode"}
                or not isinstance(expected["venue"], str) or not expected["venue"].strip()
                or expected["execution_mode"] != "paper" or dom not in {"tradfi", "crypto"}
                or action not in {"pause_domain", "resume_domain", "run_now"}
            ):
                handler._send_json({"ok": False, "error": "调度账户条件无效"}, 400)
                return True

            if action in {"pause_job", "resume_job", "run_now"} and not job_id:
                handler._send_json({"ok": False, "error": "缺少必填参数 job_id"}, 400)
                return True
            if action in {"pause_domain", "resume_domain", "run_domain_now"} and not dom:
                handler._send_json({"ok": False, "error": "缺少必填参数 domain"}, 400)
                return True

            guarded = {"pause_job", "resume_job", "run_now", "pause_domain", "resume_domain", "run_domain_now", "resume_all"}
            guard = _autopilot_guard(srv, action, dom, expected) if action in guarded else None
            if action in {"set_mind_auto_llm", "set_mind_debate_llm"} and type(body.get("enabled")) is not bool:
                handler._send_json({"ok": False, "error": "模型开关必须传入布尔值"}, 400)
                return True
            orch = _get_autopilot_orch(srv)
            if action == "pause_job":
                out = orch.pause_job(job_id, guard=guard)
            elif action == "resume_job":
                out = orch.resume_job(job_id, guard=guard)
            elif action == "run_now":
                out = orch.run_job_now(job_id, guard=guard)
            elif action == "pause_domain":
                out = orch.pause_domain(dom or "", guard=guard)
            elif action == "resume_domain":
                out = orch.resume_domain(dom or "", guard=guard)
            elif action == "run_domain_now":
                out = orch.run_domain_now(dom or "", guard=guard)
            elif action == "pause_all":
                out = orch.pause_all()
            elif action == "resume_all":
                out = orch.resume_all(guard=guard)
            elif action == "set_mind_auto_llm":
                out = orch.set_mind_auto_llm(body["enabled"])
            elif action == "set_mind_debate_llm":
                out = orch.set_mind_debate_llm(body["enabled"])
            else:
                handler._send_json({"ok": False, "error": f"不支持的调度指令: {action or '--'}"}, 400)
                return True

            if not out.get("ok"):
                handler._send_json(out, 400)
                return True
            out["center"] = _build_autopilot_center_payload(orch, domain=dom)
            handler._send_json(out, 200)
        except RuntimeConfigConflict as err:
            code = err.args[0] if err.args else "SETTINGS_CONFLICT"
            handler._send_json({"ok": False, "code": code, "error": "账户、急停或调度状态不允许本次操作"},
                               403 if code == "KILL_SWITCH_ACTIVE" else 409)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {"ok": False, "error": sanitize_text(f"调度控制执行异常：{type(err).__name__}: {err}")},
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
