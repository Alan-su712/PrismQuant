"""PrismQuant Research OS 2.0 HTTP 路由模块（/api/research/*）。"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any

from quant_system.engine.journal import sanitize_text
from quant_system.runtime_config import RuntimeConfigConflict
from quant_system.research_os.ai_central_dispatcher import get_research_dispatcher
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS
from quant_system.research_os.data_warehouse import (
    CRYPTO_BROAD_36_UNIVERSE,
    CRYPTO_RICH_UNIVERSE,
    DEFAULT_WAREHOUSE_PATH,
    TRADFI_BROAD_50_UNIVERSE,
    TRADFI_RICH_UNIVERSE,
    get_warehouse_status,
    maintain_warehouse,
)
from quant_system.research_os.hmm_regime import REGIME_META
from quant_system.research_os.hypothesis_registry import (
    get_hypothesis_registry_snapshot,
    promote_survivor_to_shadow_proposal,
    run_registry_falsification_audit,
)
from quant_system.research_os.multi_pod_service import build_orthogonal_dual_pod_blueprint
from quant_system.research_os.orderflow_features import FEATURE_CATALOG
from quant_system.research_os.shadow_paper_bridge import get_shadow_paper_bridge
from quant_system.research_os.factor_lab import (
    PRESET_FACTORS,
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

RESEARCH_OS_GET_PATHS: frozenset[str] = frozenset(
    {
        "/api/research/overview",
        "/api/research/lab",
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
        "/api/research/route-a/alpha-board",
        "/api/research/route-b/execution-alpha",
        "/api/research/rigor/overview",
        "/api/research/arena/status",
    }
)

RESEARCH_OS_POST_PATHS: frozenset[str] = frozenset(
    {
        "/api/research/dispatcher/run-now",
        "/api/research/dispatcher/config",
        "/api/research/dispatcher/factor-action",
        "/api/research/shadow/deploy",
        "/api/research/shadow/deploy-factor",
        "/api/research/shadow/promote-candidate",
        "/api/research/shadow/decide-candidate",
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
        "/api/research/route-a/live-scan",
        "/api/research/route-b/execution-alpha/refresh",
        "/api/research/route-b/execution-alpha/simulate",
        "/api/research/rigor/verify-formula",
        "/api/research/rigor/autopsy",
        "/api/research/arena/enroll",
        "/api/research/arena/step",
        "/api/research/arena/evaluate",
    }
)

_HEAVY_RESEARCH_ARRAY_KEYS: frozenset[str] = frozenset(
    {
        "target_weights_history",
        "net_returns_series",
        "timestamps_series",
        "portfolio_returns",
        "equity_curve",
        "pod_weights_history",
        "aligned_timestamps",
    }
)


def _strip_heavy_research_arrays(obj: Any) -> Any:
    """递归剥离严禁通过 HTTP JSON 暴露的大收益/时间戳/权重/全量成交数组键。"""
    if isinstance(obj, dict):
        return {
            k: _strip_heavy_research_arrays(v) for k, v in obj.items() if k not in _HEAVY_RESEARCH_ARRAY_KEYS and not (k in {"trades", "closed_trades"} and isinstance(v, list))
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


def _as_path(raw: Any) -> Path | None:
    if isinstance(raw, Path):
        return raw
    if isinstance(raw, str) and raw.strip():
        return Path(raw.strip())
    return None


def _research_paths(srv: Any) -> tuple[Path, Path, Path]:
    rt = _as_path(getattr(srv, "runtime_config_path", None))
    if rt is not None:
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
    """安全提取有限浮点参数：严格保留合法 0.0，过滤 bool / NaN / Inf / 非法类型。"""
    val = body.get(key)
    if val in (None, "") or isinstance(val, bool):
        return float(default)
    try:
        num = float(val)
    except (TypeError, ValueError):
        return float(default)
    return num if math.isfinite(num) else float(default)


def _opt_float_or_none(body: dict[str, Any], key: str) -> float | None:
    """提取可选有限浮点参数：未传、空串、bool 或非有限数返回 None，严格保留合法 0.0。"""
    if key not in body:
        return None
    val = body.get(key)
    if val in (None, "") or isinstance(val, bool):
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    return num if math.isfinite(num) else None


def _opt_int(body: dict[str, Any], key: str, default: int) -> int:
    """安全提取有限整型参数：严格保留合法 0，过滤 bool / NaN / Inf / 非法类型。"""
    val = body.get(key)
    if val in (None, "") or isinstance(val, bool):
        return int(default)
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return int(default)
    if not math.isfinite(fval):
        return int(default)
    return int(round(fval))


def _dispatcher_for(srv: Any) -> Any:
    runs_path, lock_path, wh_path = _research_paths(srv)
    return get_research_dispatcher(
        base_dir=wh_path.parent,
        warehouse_path=wh_path,
        saved_runs_path=runs_path,
        saved_runs_lock=lock_path,
        runtime_config_path=getattr(srv, "runtime_config_path", None),
        secrets_path=getattr(srv, "secrets_path", None),
        kill_switch_path=getattr(srv, "kill_switch_path", None),
    )


def _shadow_for(srv: Any) -> Any:
    _, _, wh_path = _research_paths(srv)
    return get_shadow_paper_bridge(base_dir=wh_path.parent, warehouse_path=wh_path)


def _parse_iso_utc(raw: Any) -> datetime | None:
    txt = str(raw or "").strip()
    if not txt:
        return None
    if txt.endswith("Z"):
        txt = txt[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(txt)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _read_left_track_freeze_status(rt_dir: Path, *, now_utc: datetime | None = None) -> dict[str, Any]:
    """只读读取 .runtime/quant_system/paper_freeze_baseline.json，计算 90 天冻结进度。"""
    baseline_path = rt_dir / "paper_freeze_baseline.json"
    if not baseline_path.is_file():
        return {
            "frozen": False,
            "release_version": "",
            "tradfi_strategy_locked": "",
            "crypto_strategy_locked": "",
            "frozen_utc": "",
            "gate_90d_target_utc": "",
            "elapsed_days": 0,
            "remaining_days": 90,
            "gate_target_days": 90,
        }
    try:
        doc = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        return {
            "frozen": False,
            "release_version": "",
            "tradfi_strategy_locked": "",
            "crypto_strategy_locked": "",
            "frozen_utc": "",
            "gate_90d_target_utc": "",
            "elapsed_days": 0,
            "remaining_days": 90,
            "gate_target_days": 90,
            "error": sanitize_text(f"{type(err).__name__}: {err}"),
        }
    if not isinstance(doc, dict):
        return {
            "frozen": False,
            "release_version": "",
            "tradfi_strategy_locked": "",
            "crypto_strategy_locked": "",
            "frozen_utc": "",
            "gate_90d_target_utc": "",
            "elapsed_days": 0,
            "remaining_days": 90,
            "gate_target_days": 90,
        }

    now = now_utc if now_utc is not None else datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    else:
        now = now.astimezone(timezone.utc)

    frozen_utc_str = str(doc.get("frozen_utc") or "").strip()
    target_utc_str = str(doc.get("gate_90d_target_utc") or "").strip()
    frozen_dt = _parse_iso_utc(frozen_utc_str)
    target_dt = _parse_iso_utc(target_utc_str)

    if frozen_dt is not None and target_dt is not None:
        gate_days = max(1, int(round((target_dt - frozen_dt).total_seconds() / 86400.0)))
    else:
        gate_days = 90
    elapsed_days = max(0, int((now - frozen_dt).total_seconds() // 86400)) if frozen_dt is not None else 0
    remaining_days = max(0, gate_days - elapsed_days)

    return {
        "frozen": True,
        "release_version": str(doc.get("release_version") or ""),
        "tradfi_strategy_locked": str(doc.get("tradfi_strategy_locked") or ""),
        "crypto_strategy_locked": str(doc.get("crypto_strategy_locked") or ""),
        "frozen_utc": frozen_utc_str,
        "gate_90d_target_utc": target_utc_str,
        "elapsed_days": elapsed_days,
        "remaining_days": remaining_days,
        "gate_target_days": gate_days,
    }


def _normalize_cross_venue_scan(
    raw: Any,
    *,
    source: str,
    cached: bool,
    live_scan: bool,
) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {
            "ok": True,
            "shadow_only": True,
            "source": source,
            "cached": cached,
            "live_scan": live_scan,
            "scanned_utc": "",
            "cash_and_carry_top": [],
            "cross_venue_spread_top": [],
            "cash_and_carry_count": 0,
            "cross_venue_spread_count": 0,
            "eligible_cash_and_carry_count": 0,
            "eligible_cross_venue_count": 0,
            "venue_errors": {},
        }
    cc_top: list[dict[str, Any]] = []
    for row in (raw.get("cash_and_carry_top") or [])[:5]:
        if not isinstance(row, dict):
            continue
        cc_top.append(
            {
                "venue": str(row.get("venue") or ""),
                "symbol": str(row.get("symbol") or "").upper(),
                "funding_rate_dec": _extract_macro_float(row.get("funding_rate_dec")),
                "net_apy_on_capital_pct": _extract_macro_float(row.get("net_apy_on_capital_pct")),
                "breakeven_days": _extract_macro_float(row.get("breakeven_days")),
                "eligible": bool(row.get("eligible")),
            }
        )
    sp_top: list[dict[str, Any]] = []
    for row in (raw.get("cross_venue_spread_top") or [])[:5]:
        if not isinstance(row, dict):
            continue
        sp_top.append(
            {
                "symbol": str(row.get("symbol") or "").upper(),
                "long_venue": str(row.get("long_venue") or ""),
                "short_venue": str(row.get("short_venue") or ""),
                "spread_fr_dec": _extract_macro_float(row.get("spread_fr_dec")),
                "gross_spread_apy_pct": _extract_macro_float(row.get("gross_spread_apy_pct")),
                "net_spread_apy_pct": _extract_macro_float(row.get("net_spread_apy_pct")),
                "breakeven_days": _extract_macro_float(row.get("breakeven_days")),
                "eligible": bool(row.get("eligible")),
            }
        )
    cc_elig = (
        int(raw["cash_and_carry_eligible_count"])
        if raw.get("cash_and_carry_eligible_count") is not None
        else (int(raw["eligible_cash_and_carry_count"]) if raw.get("eligible_cash_and_carry_count") is not None else sum(1 for r in cc_top if r["eligible"]))
    )
    sp_elig = (
        int(raw["cross_venue_spread_eligible_count"])
        if raw.get("cross_venue_spread_eligible_count") is not None
        else (int(raw["eligible_cross_venue_count"]) if raw.get("eligible_cross_venue_count") is not None else sum(1 for r in sp_top if r["eligible"]))
    )
    out: dict[str, Any] = {
        "ok": bool(raw.get("ok", True)),
        "shadow_only": True,
        "source": source,
        "cached": cached,
        "live_scan": live_scan,
        "scanned_utc": str(raw.get("scanned_utc") or ""),
        "cash_and_carry_top": cc_top,
        "cross_venue_spread_top": sp_top,
        "cash_and_carry_count": len(cc_top),
        "cross_venue_spread_count": len(sp_top),
        "eligible_cash_and_carry_count": cc_elig,
        "eligible_cross_venue_count": sp_elig,
        "venue_errors": dict(raw.get("venue_errors") or {}) if isinstance(raw.get("venue_errors"), dict) else {},
    }
    if raw.get("error"):
        out["error"] = sanitize_text(str(raw["error"]))[:160]
    return out


def _load_cached_cross_venue_scan(srv: Any, wh_path: Path) -> dict[str, Any]:
    """只读读取最近一次跨所费率扫描缓存（绝不打外网，无缓存时返回空榜）。"""
    cache_path = wh_path.parent / "cross_venue_carry_scan_cache.json"
    if cache_path.is_file():
        try:
            raw_doc = json.loads(cache_path.read_text(encoding="utf-8"))
            if isinstance(raw_doc, dict):
                return _normalize_cross_venue_scan(raw_doc, source="cache_file", cached=True, live_scan=False)
        except (OSError, json.JSONDecodeError):
            pass

    # 若尚未落盘缓存文件，通过公开只读接口探测已存在的 Autopilot 内存缓存（不新建实例）
    try:
        from quant_system.dashboard.autopilot_orchestrator import peek_existing_orchestrator

        rt_cfg = _as_path(getattr(srv, "runtime_config_path", None))
        inst = peek_existing_orchestrator(rt_cfg)
        if inst is not None:
            cached_payload = inst.get_cached_payload("crypto_carry_shadow")
            if isinstance(cached_payload, dict) and isinstance(cached_payload.get("cross_venue_scan"), dict):
                return _normalize_cross_venue_scan(
                    cached_payload["cross_venue_scan"],
                    source="autopilot_memory",
                    cached=True,
                    live_scan=False,
                )
    except Exception:  # noqa: BLE001
        pass

    return _normalize_cross_venue_scan(None, source="empty", cached=False, live_scan=False)


_ROUTE_A_SCAN_LOCK = threading.Lock()
_ROUTE_A_SCAN_INFLIGHT: dict[str, threading.Event] = {}
_ROUTE_A_LAST_SCAN_MONO: dict[str, float] = {}
_ROUTE_A_SCAN_COOLDOWN_SEC = 20.0

_ROUTE_B_REFRESH_LOCK = threading.Lock()
_ROUTE_B_REFRESH_INFLIGHT: dict[tuple[str, float], threading.Event] = {}
_ROUTE_B_LAST_REFRESH_MONO: dict[tuple[str, str], float] = {}
_ROUTE_B_REFRESH_COOLDOWN_SEC = 20.0
_ROUTE_B_DEFAULT_NOTIONAL = 5000.0


def _persist_cross_venue_scan_cache(wh_path: Path, normalized_scan: dict[str, Any]) -> None:
    try:
        from quant_system.io_utils import atomic_write_json

        cache_path = wh_path.parent / "cross_venue_carry_scan_cache.json"
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(cache_path, normalized_scan)
    except Exception:  # noqa: BLE001
        pass


def _build_route_a_alpha_board(
    srv: Any,
    wh_path: Path,
    *,
    live_scan: bool = False,
    cross_venue_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    rt_cfg = _as_path(getattr(srv, "runtime_config_path", None))
    if rt_cfg is not None:
        rt_dir = rt_cfg.parent
        carry_path: Path | None = rt_dir / "crypto" / "carry_shadow_ledger.json"
    else:
        from quant_system.paths import RUNTIME

        rt_dir = RUNTIME
        carry_path = None

    left_track_freeze = _read_left_track_freeze_status(rt_dir)
    errors: list[str] = []

    # 1) Delta-Neutral Carry 影子账本健康度 + 跨所费率扫描摘要（默认读缓存，仅 ?live_scan=1 按需扫描）
    carry_ok = True
    health_summary: dict[str, Any] = {}
    try:
        from quant_system.prism_core.alpha_x.carry_shadow_ledger import (
            build_carry_health_report,
            load_carry_shadow_state,
        )

        raw_state = load_carry_shadow_state(carry_path) if carry_path is not None else load_carry_shadow_state()
        raw_health = build_carry_health_report(raw_state if isinstance(raw_state, dict) else {})
        if not isinstance(raw_health, dict):
            raise ValueError("invalid_carry_health_report")
        health_summary = dict(raw_health)
        if isinstance(health_summary.get("active_positions_health"), list):
            health_summary["active_positions_health"] = health_summary["active_positions_health"][:8]
        health_summary["shadow_only"] = True
    except Exception as err:  # noqa: BLE001
        carry_ok = False
        err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:160]
        errors.append(f"carry: {err_txt}")
        health_summary = {"shadow_only": True, "health_grade": "ERROR", "error": err_txt}

    if cross_venue_override is not None:
        cross_venue = dict(cross_venue_override)
    elif live_scan:
        try:
            from quant_system.prism_core.alpha_x.cross_venue_funding_arb import (
                scan_cross_venue_funding_opportunities,
            )

            raw_cv = scan_cross_venue_funding_opportunities(top_n=5)
            cross_venue = _normalize_cross_venue_scan(raw_cv, source="live_scan", cached=False, live_scan=True)
            if cross_venue.get("ok"):
                _persist_cross_venue_scan_cache(wh_path, cross_venue)
        except Exception as err:  # noqa: BLE001
            err_txt = sanitize_text(f"{type(err).__name__}: {err}")[:160]
            cross_venue = _normalize_cross_venue_scan(
                {"ok": False, "error": err_txt},
                source="live_scan",
                cached=False,
                live_scan=True,
            )
    else:
        cross_venue = _load_cached_cross_venue_scan(srv, wh_path)

    delta_neutral_carry: dict[str, Any] = {
        "ok": carry_ok,
        "shadow_only": True,
        "paper_only": True,
        "health_grade": str(health_summary.get("health_grade") or "IDLE"),
        "equity_usd": _extract_macro_float(health_summary.get("equity_usd")),
        "net_funding_usd": _extract_macro_float(health_summary.get("net_funding_usd")),
        "funding_earned_usd": _extract_macro_float(health_summary.get("funding_earned_usd")),
        "fees_paid_usd": _extract_macro_float(health_summary.get("fees_paid_usd")),
        "capital_utilization_pct": _extract_macro_float(health_summary.get("capital_utilization_pct")),
        "open_pairs_count": int(health_summary.get("open_pairs_count") or 0),
        "closed_pairs_count": int(health_summary.get("closed_pairs_count") or 0),
        "cash_and_carry_opportunities": int(cross_venue.get("eligible_cash_and_carry_count") or 0),
        "cross_venue_spread_opportunities": int(cross_venue.get("eligible_cross_venue_count") or 0),
        "health": health_summary,
        "cross_venue": cross_venue,
    }
    if not carry_ok and health_summary.get("error"):
        delta_neutral_carry["error"] = health_summary["error"]

    # 2) SEC Form 4 高管真买入 & 8-K 结构化事件流（全量统计 + 高价值事件置顶 + 截断 summary <= 160 字）
    sec_ok = True
    sec_events_all: list[dict[str, Any]] = []
    sec_error = ""
    try:
        from quant_system.research_os.data_warehouse import query_sec_structured_events

        raw_events = query_sec_structured_events(limit=500, db_path=wh_path)
        if not isinstance(raw_events, list):
            raise ValueError("invalid_sec_structured_events")
        for ev in raw_events:
            if not isinstance(ev, dict):
                continue
            raw_sum = str(ev.get("summary") or "").strip()
            if len(raw_sum) > 160:
                raw_sum = raw_sum[:157].rstrip() + "..."
            sec_events_all.append(
                {
                    "symbol": str(ev.get("symbol") or "").upper(),
                    "form_type": str(ev.get("form_type") or ""),
                    "filed_date": str(ev.get("filed_date") or ""),
                    "available_date": str(ev.get("available_date") or ""),
                    "event_type": str(ev.get("event_type") or ""),
                    "polarity": _extract_macro_float(ev.get("polarity")) or 0.0,
                    "confidence": _extract_macro_float(ev.get("confidence")) or 0.0,
                    "net_insider_usd": _extract_macro_float(ev.get("net_insider_usd")),
                    "insider_role": str(ev.get("insider_role") or "")[:48],
                    "extractor": str(ev.get("extractor") or "")[:32],
                    "summary": raw_sum,
                }
            )
    except Exception as err:  # noqa: BLE001
        sec_ok = False
        sec_error = sanitize_text(f"{type(err).__name__}: {err}")[:160]
        errors.append(f"sec: {sec_error}")

    def _sec_event_rank(e: dict[str, Any]) -> tuple[int, str]:
        et = str(e.get("event_type") or "")
        ft = str(e.get("form_type") or "").upper()
        if et == "INSIDER_OPEN_BUY":
            pri = 0
        elif ft.startswith("8-K") and et != "NEUTRAL":
            pri = 1
        elif et == "INSIDER_OPEN_SELL":
            pri = 2
        elif ft.startswith("8-K"):
            pri = 3
        else:
            pri = 4
        return (pri, str(e.get("filed_date") or ""))

    # 保持高价值信号置顶，同优先级按 filed_date 降序
    sec_events_prioritized = sorted(sec_events_all, key=lambda e: str(e.get("filed_date") or ""), reverse=True)
    sec_events_prioritized.sort(key=lambda e: _sec_event_rank(e)[0])
    sec_events = sec_events_prioritized[:12]

    sec_event_alpha: dict[str, Any] = {
        "ok": sec_ok,
        "total_count": len(sec_events_all),
        "insider_open_buy_count": sum(1 for e in sec_events_all if e["event_type"] == "INSIDER_OPEN_BUY"),
        "insider_open_sell_count": sum(1 for e in sec_events_all if e["event_type"] == "INSIDER_OPEN_SELL"),
        "form8k_count": sum(1 for e in sec_events_all if e["form_type"].upper().startswith("8-K")),
        "form4_count": sum(1 for e in sec_events_all if str(e.get("form_type") or "").upper().strip() in {"4", "4/A", "FORM 4"}),
        "positive_event_count": sum(1 for e in sec_events_all if float(e["polarity"]) > 0.0),
        "negative_event_count": sum(1 for e in sec_events_all if float(e["polarity"]) < 0.0),
        "latest_filed_date": max((str(e.get("filed_date") or "") for e in sec_events_all), default=""),
        "events": sec_events,
    }
    if not sec_ok:
        sec_event_alpha["error"] = sec_error

    payload: dict[str, Any] = {
        "ok": bool(carry_ok and sec_ok),
        "paper_only": True,
        "shadow_only": True,
        "live_unlock_allowed": False,
        "delta_neutral_carry": delta_neutral_carry,
        "sec_event_alpha": sec_event_alpha,
        "left_track_freeze": left_track_freeze,
    }
    if errors:
        payload["error"] = "; ".join(errors)
    return payload


def _clamp_finite_float(raw: Any, default: float, lo: float, hi: float) -> float:
    """安全解析并钳制有限浮点参数（忽略 bool / NaN / Inf / 非法类型）。"""
    if raw in (None, "") or isinstance(raw, bool):
        return float(default)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(val):
        return float(default)
    return max(lo, min(hi, val))


def _clamp_int(raw: Any, default: int, lo: int, hi: int) -> int:
    """安全解析并钳制整型参数（忽略 bool / NaN / Inf / 非法类型）。"""
    if raw in (None, "") or isinstance(raw, bool):
        return int(default)
    try:
        fval = float(raw)
        if not math.isfinite(fval):
            return int(default)
        val = int(round(fval))
    except (TypeError, ValueError):
        return int(default)
    return max(lo, min(hi, val))


def _execution_alpha_cache_path(wh_path: Path) -> Path:
    return wh_path.parent / "execution_alpha_report.json"


def _load_cached_execution_alpha_report(cache_path: Path) -> dict[str, Any] | None:
    """只读读取本地缓存的 Execution Alpha 报告 JSON（无文件或损坏返回 None）。"""
    if not cache_path.is_file():
        return None
    try:
        raw_doc = json.loads(cache_path.read_text(encoding="utf-8"))
        return dict(raw_doc) if isinstance(raw_doc, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _load_optional_l2_context(wh_path: Path, market: str, symbol: str) -> dict[str, Any] | None:
    """尝试从本地 DuckDB 查询最新 shadow-perp L2 深度快照（只读，缺失优雅返回 None）。"""
    if not wh_path.is_file():
        return None
    try:
        from quant_system.research_os.data_warehouse import query_tradfi_shadow_perp_snapshots

        snap = query_tradfi_shadow_perp_snapshots(us_symbols=[symbol], limit=1, db_path=wh_path)
        rows = snap.get("rows") if isinstance(snap, dict) else None
        if not isinstance(rows, list) or not rows or not isinstance(rows[0], dict):
            return None
        row = rows[0]
        ctx: dict[str, Any] = {"source": "tradfi_shadow_perp_snapshots", "market": market}
        for key in (
            "l2_ofi_top20",
            "bid_depth_usd",
            "ask_depth_usd",
            "spread_bps",
            "basis_bps",
            "mark_price",
            "session_phase",
            "captured_utc",
            "us_symbol",
            "perp_symbol",
            "venue",
        ):
            val = row.get(key)
            if val is not None:
                ctx[key] = val
        if "l2_ofi_top20" in ctx and "ofi" not in ctx:
            ctx["ofi"] = ctx["l2_ofi_top20"]
        return ctx if len(ctx) > 2 else None
    except Exception:  # noqa: BLE001
        return None


def _build_route_b_execution_alpha_report(
    wh_path: Path,
    *,
    refresh: bool = False,
    notional: float = _ROUTE_B_DEFAULT_NOTIONAL,
    notional_explicit: bool = False,
    allow_persist: bool = False,
) -> dict[str, Any]:
    """只读读取本地缓存或按需计算 Execution Alpha 报告；仅显式 allow_persist=True 且默认 notional 时允许落盘共享缓存。"""
    cache_path = _execution_alpha_cache_path(wh_path)
    is_default_notional = abs(float(notional) - _ROUTE_B_DEFAULT_NOTIONAL) <= 1e-6
    if not refresh:
        cached_doc = _load_cached_execution_alpha_report(cache_path)
        if isinstance(cached_doc, dict):
            cached_notional = cached_doc.get("order_notional_usd")
            notional_match = (not notional_explicit) or (
                isinstance(cached_notional, (int, float)) and math.isfinite(float(cached_notional)) and abs(float(cached_notional) - notional) <= 1e-6
            )
            if notional_match:
                cached_doc.setdefault("ok", True)
                cached_doc["cached"] = True
                cached_doc["cache_source"] = "file"
                cached_doc["refreshed"] = False
                cached_doc["persisted"] = False
                return cached_doc

    from quant_system.research_os.execution_alpha_bench import run_warehouse_execution_alpha_report

    # 铁律：仅允许写盘（POST 刷新路径）且使用默认 notional (5000.0) 时才写入默认共享缓存，自定义 notional 绝不污染共享缓存
    should_persist = bool(allow_persist and is_default_notional)
    raw_report = run_warehouse_execution_alpha_report(
        db_path=wh_path,
        order_notional_usd=notional,
        persist_path=cache_path if should_persist else None,
        persist=should_persist,
    )
    payload = dict(raw_report) if isinstance(raw_report, dict) else {"ok": False, "error": "invalid_execution_alpha_report"}
    payload.setdefault("ok", "error" not in payload)
    payload["cached"] = False
    payload["cache_source"] = "computed" if allow_persist else "readonly_preview"
    payload["refreshed"] = bool(refresh and allow_persist)
    payload["persisted"] = bool(should_persist and payload.get("ok"))
    payload.setdefault("order_notional_usd", round(notional, 2))
    return payload


def _run_route_a_live_scan_post(srv: Any, wh_path: Path) -> tuple[int, dict[str, Any]]:
    """受 POST Origin + CSRF 保护的 3 所实时扫盘（带 singleflight 锁与最小 20s 冷却）。"""
    wh_key = str(wh_path.resolve())
    own_ev: threading.Event | None = None
    wait_ev: threading.Event | None = None
    cooldown_rem = 0.0

    with _ROUTE_A_SCAN_LOCK:
        existing = _ROUTE_A_SCAN_INFLIGHT.get(wh_key)
        if existing is not None:
            wait_ev = existing
        else:
            last_mono = _ROUTE_A_LAST_SCAN_MONO.get(wh_key, 0.0)
            elapsed = time.monotonic() - last_mono if last_mono > 0.0 else (_ROUTE_A_SCAN_COOLDOWN_SEC + 1.0)
            if last_mono > 0.0 and elapsed < _ROUTE_A_SCAN_COOLDOWN_SEC:
                cooldown_rem = round(max(0.1, _ROUTE_A_SCAN_COOLDOWN_SEC - elapsed), 2)
            else:
                own_ev = threading.Event()
                _ROUTE_A_SCAN_INFLIGHT[wh_key] = own_ev

    if wait_ev is not None:
        wait_ev.wait(timeout=45.0)
        board = _strip_heavy_research_arrays(_build_route_a_alpha_board(srv, wh_path, live_scan=False))
        board["paper_only"] = True
        board["shadow_only"] = True
        board["live_unlock_allowed"] = False
        board["singleflight_reused"] = True
        board["cooldown_active"] = False
        board["cooldown_remaining_sec"] = 0.0
        return 200, board

    if cooldown_rem > 0.0:
        board = _strip_heavy_research_arrays(_build_route_a_alpha_board(srv, wh_path, live_scan=False))
        board["paper_only"] = True
        board["shadow_only"] = True
        board["live_unlock_allowed"] = False
        board["cooldown_active"] = True
        board["cooldown_remaining_sec"] = cooldown_rem
        return 200, board

    try:
        raw_board = _build_route_a_alpha_board(srv, wh_path, live_scan=True)
        with _ROUTE_A_SCAN_LOCK:
            _ROUTE_A_LAST_SCAN_MONO[wh_key] = time.monotonic()
        out = _strip_heavy_research_arrays(raw_board)
        out["paper_only"] = True
        out["shadow_only"] = True
        out["live_unlock_allowed"] = False
        out["cooldown_active"] = False
        out["cooldown_remaining_sec"] = 0.0
        return 200, out
    finally:
        if own_ev is not None:
            with _ROUTE_A_SCAN_LOCK:
                if _ROUTE_A_SCAN_INFLIGHT.get(wh_key) is own_ev:
                    _ROUTE_A_SCAN_INFLIGHT.pop(wh_key, None)
            own_ev.set()


def _run_route_b_refresh_post(
    wh_path: Path,
    *,
    notional: float,
    notional_explicit: bool,
) -> tuple[int, dict[str, Any]]:
    """受 POST Origin + CSRF 保护的 Execution Alpha 刷新重算（singleflight + 最小 20s 冷却 + 默认 notional 才落盘）。"""
    wh_key = str(wh_path.resolve())
    is_default_notional = abs(float(notional) - _ROUTE_B_DEFAULT_NOTIONAL) <= 1e-6
    flight_key = (wh_key, round(float(notional), 2))
    cool_key = (wh_key, "default" if is_default_notional else "custom")
    own_ev: threading.Event | None = None
    wait_ev: threading.Event | None = None
    cooldown_rem = 0.0

    with _ROUTE_B_REFRESH_LOCK:
        existing = _ROUTE_B_REFRESH_INFLIGHT.get(flight_key)
        if existing is not None:
            wait_ev = existing
        else:
            last_mono = _ROUTE_B_LAST_REFRESH_MONO.get(cool_key, 0.0)
            elapsed = time.monotonic() - last_mono if last_mono > 0.0 else (_ROUTE_B_REFRESH_COOLDOWN_SEC + 1.0)
            if last_mono > 0.0 and elapsed < _ROUTE_B_REFRESH_COOLDOWN_SEC:
                cooldown_rem = round(max(0.1, _ROUTE_B_REFRESH_COOLDOWN_SEC - elapsed), 2)
            else:
                own_ev = threading.Event()
                _ROUTE_B_REFRESH_INFLIGHT[flight_key] = own_ev

    if wait_ev is not None:
        wait_ev.wait(timeout=60.0)
        cache_path = _execution_alpha_cache_path(wh_path)
        if is_default_notional:
            cached_doc = _load_cached_execution_alpha_report(cache_path)
            if isinstance(cached_doc, dict):
                out = _strip_heavy_research_arrays(cached_doc)
                out.setdefault("ok", True)
                out["cached"] = True
                out["cache_source"] = "file"
                out["refreshed"] = False
                out["singleflight_reused"] = True
                out["cooldown_active"] = False
                out["cooldown_remaining_sec"] = 0.0
                out["paper_only"] = True
                out["shadow_only"] = True
                out["live_unlock_allowed"] = False
                out.setdefault("order_notional_usd", round(notional, 2))
                return 200, out
        return 429, {
            "ok": False,
            "error": "refresh_in_progress",
            "cooldown_active": True,
            "cooldown_remaining_sec": 1.0,
            "order_notional_usd": round(notional, 2),
            "paper_only": True,
            "shadow_only": True,
            "live_unlock_allowed": False,
        }

    if cooldown_rem > 0.0:
        if is_default_notional:
            cached_doc = _load_cached_execution_alpha_report(_execution_alpha_cache_path(wh_path))
            if isinstance(cached_doc, dict):
                out = _strip_heavy_research_arrays(cached_doc)
                out.setdefault("ok", True)
                out["cached"] = True
                out["cache_source"] = "file"
                out["refreshed"] = False
                out["cooldown_active"] = True
                out["cooldown_remaining_sec"] = cooldown_rem
                out["paper_only"] = True
                out["shadow_only"] = True
                out["live_unlock_allowed"] = False
                out.setdefault("order_notional_usd", round(notional, 2))
                return 200, out
        return 429, {
            "ok": False,
            "error": "cooldown_active",
            "message": f"刷新冷却中，请 {cooldown_rem:.1f}s 后重试",
            "cooldown_active": True,
            "cooldown_remaining_sec": cooldown_rem,
            "order_notional_usd": round(notional, 2),
            "paper_only": True,
            "shadow_only": True,
            "live_unlock_allowed": False,
        }

    try:
        raw_rep = _build_route_b_execution_alpha_report(
            wh_path,
            refresh=True,
            notional=notional,
            notional_explicit=notional_explicit,
            allow_persist=True,
        )
        with _ROUTE_B_REFRESH_LOCK:
            _ROUTE_B_LAST_REFRESH_MONO[cool_key] = time.monotonic()
        out = _strip_heavy_research_arrays(raw_rep)
        out["paper_only"] = True
        out["shadow_only"] = True
        out["live_unlock_allowed"] = False
        out["cooldown_active"] = False
        out["cooldown_remaining_sec"] = 0.0
        if notional_explicit or "order_notional_usd" not in out:
            out["order_notional_usd"] = round(notional, 2)
        return 200, out
    finally:
        if own_ev is not None:
            with _ROUTE_B_REFRESH_LOCK:
                if _ROUTE_B_REFRESH_INFLIGHT.get(flight_key) is own_ev:
                    _ROUTE_B_REFRESH_INFLIGHT.pop(flight_key, None)
            own_ev.set()


_OVERVIEW_CACHE_LOCK = threading.Lock()
_OVERVIEW_CACHE: dict[tuple[str, str], tuple[float, float, dict[str, Any]]] = {}
_OVERVIEW_CACHE_TTL_SEC = 20.0


def _invalidate_overview_cache() -> None:
    with _OVERVIEW_CACHE_LOCK:
        _OVERVIEW_CACHE.clear()


def _sanitize_json_numbers(obj: Any) -> Any:
    """递归清洗 NaN/Inf 为 None，避免标准 JSON 序列化失败。"""
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_numbers(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_numbers(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_json_numbers(v) for v in obj]
    return obj


def _load_rigor_panel_bundle(
    wh_path: Path,
    *,
    market: str = "tradfi",
    interval: str = "1h",
    symbols: list[str] | None = None,
    n_bars: int = 180,
) -> tuple[Any, str, list[str], bool]:
    """优先从本地 DuckDB 数据仓加载真实多标的面板；样本不足时显式降级为确定性基准面板。"""
    from quant_system.research_os.data_warehouse import (
        check_panel_timing,
        generate_correlated_universe_benchmark,
        load_rich_bars_many,
    )
    from quant_system.research_os.panel_alpha_algebra import build_aligned_feature_panel

    mkt = _clean_market(market)
    itv = _clean_interval(interval)
    want_bars = max(64, min(600, int(n_bars)))
    default_syms = (
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "AVAXUSDT"]
        if mkt.startswith("crypto")
        else ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AVGO", "AMZN", "META"]
    )
    req_syms = [
        _clean_symbol(s, mkt)
        for s in (symbols or default_syms)
        if str(s or "").strip()
    ]
    if len(req_syms) < 4:
        req_syms = list(default_syms)
    req_syms = list(dict.fromkeys(req_syms))[:12]

    # 所有标的共用同一个截止秒。事后补录、早于收盘的版本不可宣称通过时点核验。
    cutoff = int(time.time())
    loaded = load_rich_bars_many(mkt, req_syms, itv, limit=want_bars, as_of_ts=cutoff, db_path=wh_path)
    panel_by_sym = {sym: rows for sym, rows in loaded.items()
                    if len(rows) >= 60 and all(r.get("source") != "offline_deterministic_benchmark" for r in rows)}

    data_source = "warehouse_duckdb"
    if len(panel_by_sym) < 4:
        data_source = "deterministic_benchmark"
        raw_panel = generate_correlated_universe_benchmark(
            req_syms[:6],
            interval=itv,
            count=want_bars,
        )
        panel_by_sym = {sym: rows[-want_bars:] for sym, rows in raw_panel.items()}

    bundle = build_aligned_feature_panel(
        panel_by_sym,
        market=mkt,
        interval=itv,
    )
    timing_verified = data_source == "warehouse_duckdb" and check_panel_timing(
        panel_by_sym, mkt, itv, db_path=wh_path, as_of_ts=cutoff,
    )["verified"]
    return bundle, data_source, sorted(panel_by_sym.keys()), timing_verified


def _load_asymmetric_scheduler(wh_path: Path) -> Any:
    from quant_system.research_os.asymmetric_scheduler import (
        AsymmetricFactorScheduler,
        DEFAULT_ASYMMETRIC_LEDGER_PATH,
    )

    return AsymmetricFactorScheduler(ledger_path=wh_path.parent / DEFAULT_ASYMMETRIC_LEDGER_PATH.name)


def _build_rigor_overview_payload(srv: Any, wh_path: Path) -> dict[str, Any]:
    """聚合 AlphaForge 科学抗过拟合总览：Stage-6 门禁、AST 尸检墓地、演化账本与 3 槽位竞技场。"""
    from quant_system.research_os.autopsy_synthesizer import AutopsyGraveyard

    sched = _load_asymmetric_scheduler(wh_path)
    asym = sched.get_snapshot() if hasattr(sched, "get_snapshot") else getattr(sched, "_state", {})
    graveyard = (
        sched.get_graveyard()
        if hasattr(sched, "get_graveyard")
        else AutopsyGraveyard.from_dict(asym.get("ast_graveyard") if isinstance(asym, dict) else None)
    )
    arena = _shadow_for(srv).evaluate_arena_leaderboard(auto_promote=False)

    evo_path = wh_path.parent / "ai_evolution_ledger.json"
    evo_summary: dict[str, Any] = {"champions": {}, "total_cycles": 0, "effective_trials": 0.0}
    try:
        if evo_path.is_file():
            raw_evo = json.loads(evo_path.read_text(encoding="utf-8"))
            if isinstance(raw_evo, dict):
                evo_summary["total_cycles"] = int(
                    raw_evo.get("generation")
                    or raw_evo.get("total_cycles")
                    or (asym.get("generation") if isinstance(asym, dict) else 0)
                    or len(raw_evo.get("history") or [])
                )
                evo_summary["effective_trials"] = float(
                    raw_evo.get("effective_trials")
                    or (asym.get("effective_trials") if isinstance(asym, dict) else 0.0)
                    or 0.0
                )
                champs = raw_evo.get("champions")
                if isinstance(champs, dict):
                    compact_champs: dict[str, Any] = {}
                    for ck, cv in champs.items():
                        if isinstance(cv, dict):
                            compact_champs[str(ck)] = {
                                "formula": str(cv.get("formula") or cv.get("name") or ""),
                                "status": str(cv.get("status") or "active"),
                                "oos_sharpe": cv.get("oos_sharpe") or cv.get("sharpe"),
                                "pbo": cv.get("pbo"),
                                "dsr_prob": cv.get("dsr_prob"),
                                "updated_at_utc": str(cv.get("updated_at_utc") or ""),
                            }
                    evo_summary["champions"] = compact_champs
    except Exception:  # noqa: BLE001
        pass

    last_autopsies = list(
        (asym.get("autopsy_reports") or asym.get("last_autopsy_reports") or [])
    ) if isinstance(asym, dict) else []
    payload = {
        "ok": True,
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "paper_only": True,
        "live_unlock_allowed": False,
        "stage6_gates": {
            "prefix_invariance_atol": 1e-10,
            "purged_wf_folds": 5,
            "slippage_stress_multiplier": 2.0,
            "cpcv_pbo_max": 0.25,
            "cpcv_min_benchmarks": 4,
            "dsr_min_prob": 0.95,
            "arena_min_lw_z": 1.65,
            "arena_max_slots": 3,
        },
        "graveyard": {
            "count": len(graveyard),
            "total_blocked_hits": int(graveyard.total_hits),
            "entries": graveyard.summary(limit=30),
        },
        "recent_autopsies": last_autopsies[-12:],
        "evolution": evo_summary,
        "arena": arena,
    }
    return _sanitize_json_numbers(payload)


def _get_overview_safe(runs_path: Path, wh_path: Path) -> dict[str, Any]:
    """带短时快照与锁忙降级的 /api/research/overview 读取，避免后台 DuckDB 写锁拖死研究台与 LLM 调度台首屏。"""
    key = (str(runs_path), str(wh_path))
    now_m = time.monotonic()
    wh_mtime = wh_path.stat().st_mtime if wh_path.is_file() else -1.0
    stale_snap: dict[str, Any] | None = None
    with _OVERVIEW_CACHE_LOCK:
        hit = _OVERVIEW_CACHE.get(key)
        if hit is not None:
            ts_m, cached_mtime, cached_payload = hit
            stale_snap = cached_payload
            if (now_m - ts_m) <= _OVERVIEW_CACHE_TTL_SEC and cached_mtime == wh_mtime:
                return dict(cached_payload)
    try:
        payload = get_research_overview(saved_runs_path=runs_path, warehouse_path=wh_path)
        if isinstance(payload, dict) and payload.get("ok"):
            new_mtime = wh_path.stat().st_mtime if wh_path.is_file() else -1.0
            with _OVERVIEW_CACHE_LOCK:
                _OVERVIEW_CACHE[key] = (time.monotonic(), new_mtime, payload)
        return payload
    except Exception as err:  # noqa: BLE001
        err_msg = sanitize_text(f"{type(err).__name__}: {err}")[:160]
        if stale_snap is not None:
            out = dict(stale_snap)
            wh_obj = dict(out.get("warehouse") or {})
            wh_obj["busy"] = True
            wh_obj["busy_reason"] = err_msg
            out["warehouse"] = wh_obj
            return out
        return {
            "ok": True,
            "version": "2.0",
            "disclaimer": "Research outputs are not trading signals",
            "preset_factors": PRESET_FACTORS,
            "cs_factor_specs": CS_FACTOR_SPECS,
            "feature_catalog": FEATURE_CATALOG,
            "regime_meta": REGIME_META,
            "default_symbols": {
                "crypto": list(CRYPTO_RICH_UNIVERSE),
                "crypto_broad": list(CRYPTO_BROAD_36_UNIVERSE),
                "tradfi": list(TRADFI_RICH_UNIVERSE),
                "tradfi_50": list(TRADFI_BROAD_50_UNIVERSE),
            },
            "warehouse": {
                "ok": False,
                "busy": True,
                "db_path": str(wh_path),
                "db_size_mb": round(wh_path.stat().st_size / (1024 * 1024), 2) if wh_path.is_file() else 0.0,
                "total_rows": 0,
                "symbol_count": 0,
                "datasets": [],
                "error": err_msg,
            },
            "saved_runs": list_saved_factor_runs(runs_path),
        }


def handle_research_os_get(handler: Any, srv: Any, path: str, qs: dict[str, list[str]]) -> bool:
    if path not in RESEARCH_OS_GET_PATHS:
        return False
    if path == "/api/research/lab":
        from quant_system.research_os.lab_reports import GROUPS, load_report

        groups = qs.get("group", [])
        if handler.client_address[0] not in ("127.0.0.1", "::1"):
            handler._send_json({"ok": False, "error": "仅限本机读取"}, 403)
        elif len(groups) != 1 or groups[0] not in GROUPS:
            handler._send_json({"ok": False, "error": "请选择一个实验室"}, 400)
        else:
            try:
                report = load_report(groups[0])
            except (OSError, ValueError, ArithmeticError, RecursionError):
                handler._send_json({"ok": False, "error": "本机报告缺失或核验未通过"}, 422)
            else:
                handler._send_json({"ok": True, "report": report})
        return True
    runs_path, _, wh_path = _research_paths(srv)
    if path == "/api/research/overview":
        try:
            handler._send_json(_get_overview_safe(runs_path, wh_path))
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/dispatcher/status":
        try:
            handler._send_json(_dispatcher_for(srv).get_status())
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/dispatcher/asymmetric":
        try:
            handler._send_json(_dispatcher_for(srv).get_asymmetric_snapshot())
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/shadow/status":
        try:
            handler._send_json(_shadow_for(srv).get_status())
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/shadow/live-candidates":
        try:
            handler._send_json({"ok": True, "live_candidates": _shadow_for(srv).review_queue((qs.get("verify") or [""])[0])})
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "live_candidates": [], "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/saved-runs":
        try:
            handler._send_json({"ok": True, "runs": list_saved_factor_runs(runs_path)})
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "runs": [], "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/warehouse/status":
        mkt = (qs.get("market") or [None])[0]
        iv = (qs.get("interval") or [None])[0]
        try:
            handler._send_json(get_warehouse_status(market=mkt, interval=iv, db_path=wh_path))
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {
                    "ok": False,
                    "db_path": str(wh_path),
                    "total_rows": 0,
                    "symbol_count": 0,
                    "datasets": [],
                    "error": sanitize_text(f"{type(err).__name__}: {err}"),
                },
                200,
            )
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
        raw_cached = str((qs.get("cached") or [""])[0] or "").strip().lower()
        use_disk_cache = raw_cached in {"1", "true", "yes"}
        max_corr = 0.55
        if raw_mc not in (None, ""):
            try:
                parsed_mc = float(raw_mc)
                if math.isfinite(parsed_mc):
                    max_corr = max(0.20, min(0.95, parsed_mc))
            except (TypeError, ValueError):
                max_corr = 0.55
        try:
            cache_file = wh_path.parent / "multi_pod_blueprint_cache.json"
            wh_mtime = round(wh_path.stat().st_mtime, 3) if wh_path.is_file() else 0.0
            cached_bp: dict[str, Any] | None = None
            if use_disk_cache and wh_mtime > 0.0 and abs(max_corr - 0.55) < 1e-6 and cache_file.is_file():
                try:
                    age_sec = time.time() - cache_file.stat().st_mtime
                    if age_sec <= 1800.0:
                        cached_obj = json.loads(cache_file.read_text(encoding="utf-8"))
                        if isinstance(cached_obj, dict) and cached_obj.get("_wh_mtime") == wh_mtime and ("excluded_pods" in cached_obj or "pod_details" in cached_obj):
                            cached_obj["cached"] = True
                            cached_bp = cached_obj
                except Exception:  # noqa: BLE001
                    cached_bp = None
            if cached_bp is not None:
                handler._send_json(cached_bp, 200)
                return True
            raw_bp = build_orthogonal_dual_pod_blueprint(
                warehouse_path=wh_path,
                max_corr=max_corr,
            )
            payload = dict(raw_bp) if isinstance(raw_bp, dict) else {"ok": False, "error": "蓝图服务返回格式异常"}
            out = _strip_heavy_research_arrays(payload)
            out["paper_only"] = True
            out["live_unlock_allowed"] = False
            out.setdefault("required_paper_days", 90)
            if use_disk_cache and wh_mtime > 0.0 and abs(max_corr - 0.55) < 1e-6:
                try:
                    cache_file.parent.mkdir(parents=True, exist_ok=True)
                    to_save = dict(out)
                    to_save["_wh_mtime"] = wh_mtime
                    tmp_f = cache_file.with_suffix(".json.tmp")
                    tmp_f.write_text(json.dumps(to_save, ensure_ascii=False), encoding="utf-8")
                    tmp_f.replace(cache_file)
                except Exception:  # noqa: BLE001
                    pass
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
            payload = dict(raw_alt) if isinstance(raw_alt, dict) else {"ok": False, "error": "另类数据仓摘要返回格式异常"}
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
                    sentiment = "BULLISH_L2" if avg_ofi >= 0.15 else ("BEARISH_L2" if avg_ofi <= -0.15 else "NEUTRAL")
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
        rt_cfg = _as_path(getattr(srv, "runtime_config_path", None))
        rt_dir = rt_cfg.parent if rt_cfg is not None else None
        try:
            from quant_system.research_os.dual_paper_drift import compute_dual_domain_paper_drift

            raw_drift = compute_dual_domain_paper_drift(
                runtime_dir=rt_dir,
                db_path=wh_path,
                venue=venue,
                lookback_days=lookback_days,
                persist=False,
            )
            payload = dict(raw_drift) if isinstance(raw_drift, dict) else {"ok": False, "error": "双域模拟盘漂移审计返回格式异常"}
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
    if path == "/api/research/route-a/alpha-board":
        raw_live = str((qs.get("live_scan") or [""])[0] or "").strip().lower()
        requested_live = raw_live in {"1", "true", "yes"}
        try:
            # 严格保持 GET 只读幂等：绝不在 GET 里无保护触发 3 所外网扫盘或写磁盘缓存
            raw_board = _build_route_a_alpha_board(srv, wh_path, live_scan=False)
            out = _strip_heavy_research_arrays(raw_board)
            out["paper_only"] = True
            out["shadow_only"] = True
            out["live_unlock_allowed"] = False
            out["read_only_get"] = True
            out["live_scan_endpoint"] = "POST /api/research/route-a/live-scan"
            if requested_live:
                out["readonly_notice"] = "GET /api/research/route-a/alpha-board 仅提供只读缓存视图；实时 3 所扫盘请使用受 CSRF 保护的 POST /api/research/route-a/live-scan"
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {
                    "ok": False,
                    "paper_only": True,
                    "shadow_only": True,
                    "live_unlock_allowed": False,
                    "read_only_get": True,
                    "live_scan_endpoint": "POST /api/research/route-a/live-scan",
                    "error": sanitize_text(f"{type(err).__name__}: {err}"),
                },
                200,
            )
        return True
    if path == "/api/research/route-b/execution-alpha":
        raw_refresh = str((qs.get("refresh") or [""])[0] or "").strip().lower()
        requested_refresh = raw_refresh in {"1", "true", "yes"}
        raw_notional = (qs.get("notional") or qs.get("order_notional_usd") or [None])[0]
        notional_explicit = raw_notional not in (None, "")
        notional = _clamp_finite_float(raw_notional, _ROUTE_B_DEFAULT_NOTIONAL, 100.0, 1_000_000.0)
        try:
            # 严格保持 GET 只读幂等：绝不因 GET ?refresh=1 或自定义 notional 覆写共享磁盘缓存
            raw_rep = _build_route_b_execution_alpha_report(
                wh_path,
                refresh=False,
                notional=notional,
                notional_explicit=notional_explicit,
                allow_persist=False,
            )
            out = _strip_heavy_research_arrays(raw_rep)
            out["paper_only"] = True
            out["shadow_only"] = True
            out["live_unlock_allowed"] = False
            out["read_only_get"] = True
            out["refresh_endpoint"] = "POST /api/research/route-b/execution-alpha/refresh"
            if requested_refresh:
                out["readonly_notice"] = (
                    "GET /api/research/route-b/execution-alpha 严格只读且不覆写共享缓存；触发重算与缓存更新请使用 POST /api/research/route-b/execution-alpha/refresh"
                )
            if notional_explicit or "order_notional_usd" not in out:
                out["order_notional_usd"] = round(notional, 2)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json(
                {
                    "ok": False,
                    "paper_only": True,
                    "shadow_only": True,
                    "live_unlock_allowed": False,
                    "read_only_get": True,
                    "refresh_endpoint": "POST /api/research/route-b/execution-alpha/refresh",
                    "order_notional_usd": round(notional, 2),
                    "error": sanitize_text(f"{type(err).__name__}: {err}"),
                },
                200,
            )
        return True
    if path == "/api/research/rigor/overview":
        try:
            out = _build_rigor_overview_payload(srv, wh_path)
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    if path == "/api/research/arena/status":
        try:
            min_steps = _clamp_int((qs.get("min_steps") or ["10"])[0], 10, 2, 500)
            max_slip = _clamp_finite_float((qs.get("max_slippage_budget_bps") or ["25.0"])[0], 25.0, 1.0, 500.0)
            min_z = _clamp_finite_float((qs.get("min_lw_z") or ["1.65"])[0], 1.65, 0.0, 10.0)
            rep = _shadow_for(srv).evaluate_arena_leaderboard(
                min_steps=min_steps,
                max_slippage_budget_bps=max_slip,
                min_lw_z=min_z,
                auto_promote=False,
            )
            out = _sanitize_json_numbers(dict(rep))
            out["paper_only"] = True
            out["shadow_only"] = True
            out["live_unlock_allowed"] = False
            handler._send_json(out, 200)
        except Exception as err:  # noqa: BLE001
            handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 200)
        return True
    return False


def handle_research_os_post(handler: Any, srv: Any, path: str, body: dict[str, Any]) -> bool:
    if path not in RESEARCH_OS_POST_PATHS:
        return False

    runs_path, lock_path, wh_path = _research_paths(srv)
    rt_cfg_path = _as_path(getattr(srv, "runtime_config_path", None))
    sec_path = _as_path(getattr(srv, "secrets_path", None))

    try:
        revision = {}
        if path in ("/api/research/dispatcher/run-now", "/api/research/dispatcher/config"):
            if "expected_revision" in body:
                value = body["expected_revision"]
                if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{32}", value):
                    raise ValueError("科研调度配置版本无效")
                revision = {"expected_revision": value}
            if "expected" in body:
                raise ValueError("科研调度需要配置版本")
            # 两条入口与调度实际支持的市场、周期一致，禁止无效选择被改成默认实验。
            markets = {"tradfi", "tradfi_50", "crypto", "crypto_broad", "both"}
            intervals = {"5m", "15m", "1h", "4h", "1d"}
            params = {k: v for k, v in body.items() if k != "expected_revision"}
            for key, choices in (
                ("market", markets), ("market_mode", markets), ("interval", intervals),
                ("tradfi_market_pool", {"tradfi", "tradfi_50"}), ("tradfi_interval", intervals),
                ("crypto_market_pool", {"crypto", "crypto_broad"}), ("crypto_interval", intervals),
            ):
                if key in params:
                    value = params[key]
                    if not isinstance(value, str) or value.strip().lower() not in choices:
                        raise ValueError("科研调度市场或周期无效")
                    params[key] = value.strip().lower()
            if "market" in params and "market_mode" in params:
                if params.pop("market") != params["market_mode"]:
                    raise ValueError("科研调度市场选择不一致")
        if path == "/api/research/dispatcher/run-now":
            if params.keys() - {"market", "market_mode", "interval", "force_sync", "use_llm"}:
                raise ValueError("科研调度启动参数无效")
            if any(type(body[k]) is not bool for k in ("use_llm", "force_sync") if k in body) or (
                revision and "use_llm" not in body
            ):
                raise ValueError("请明确指定布尔类型的模型和同步开关")
            disp = _dispatcher_for(srv)
            res = disp.run_now_async(
                market=params.get("market", params.get("market_mode")),
                interval=params.get("interval"),
                force_sync=body.get("force_sync", False),
                use_llm=body.get("use_llm"),
                trigger="manual_one_click",
                **revision,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/dispatcher/config":
            if params.keys() - {
                "market_mode", "interval", "tradfi_market_pool", "tradfi_interval", "crypto_market_pool",
                "crypto_interval", "limit", "cycle_minutes", "auto_enabled", "auto_sync_if_stale",
                "use_llm", "auto_propose_if_pass", "allow_factor_incubation", "auto_shadow_sync", "auto_approve_research", "cross_asset_hard_gate",
            }:
                raise ValueError("科研调度配置字段无效")
            for key in ("cycle_minutes", "limit"):
                if key in params:
                    value = params[key]
                    try:
                        if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                            raise ValueError
                        params[key] = int(value)
                    except (TypeError, ValueError, OverflowError):
                        raise ValueError("科研调度周期分钟数和样本数量必须是整数") from None
            disp = _dispatcher_for(srv)
            cfg = disp.update_config(params, **revision)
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

        condition = {}
        if path in ("/api/research/shadow/promote-candidate", "/api/research/shadow/parity-audit",
                    "/api/research/shadow/step", "/api/research/shadow/toggle"):
            if "expected_revision" in body or ("expected" in body and not isinstance(body["expected"], dict)):
                raise ValueError("影跑部署条件无效")
            if "expected" in body:
                condition = {"expected": body["expected"]}
        if path == "/api/research/shadow/promote-candidate":
            res = _shadow_for(srv).promote_to_live_candidate(
                note=str(body.get("note") or ""),
                force=body.get("force", False),
                **condition,
            )
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/decide-candidate":
            decision = body.get("decision")
            if decision is None and type(body.get("approve")) is bool:
                decision = "approve" if body["approve"] else "reject"
            res = _shadow_for(srv).decide_live_candidate(
                candidate_id=str(body.get("candidate_id") or body.get("id") or ""),
                decision=str(decision or ""),
                note=str(body.get("note") or ""),
                confirm_approval=body.get("confirm_approval", body.get("confirmed")) is True,
            )
            status_code = 200 if res.get("ok") else (403 if res.get("code") in {"APPROVAL_CONFIRM_REQUIRED", "GATE_NOT_PASSED"} else 400)
            handler._send_json(res, status_code)
            return True

        if path == "/api/research/shadow/parity-audit":
            res = _shadow_for(srv).audit_paper_backtest_parity(**condition)
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/step":
            forbidden_keys = [k for k in ("quotes_override", "panel_override", "fee_bps") if k in body]
            if forbidden_keys:
                handler._send_json(
                    {
                        "ok": False,
                        "code": "FORBIDDEN_STEP_OVERRIDE",
                        "error": f"禁止外部请求覆盖影子盘计步参数: {', '.join(forbidden_keys)}",
                    },
                    400,
                )
                return True
            res = _shadow_for(srv).step_forward_paper(**condition)
            handler._send_json(res, 200 if res.get("ok") else 400)
            return True

        if path == "/api/research/shadow/toggle":
            res = _shadow_for(srv).toggle_active(body.get("active"), **condition)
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
            _invalidate_overview_cache()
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
            if body.get("market") and market.startswith("crypto") != symbol.endswith("USDT"):
                handler._send_json({"ok": False, "error": "足迹市场与标的不符"}, 400)
                return True
            res = run_footprint_service(
                symbol=symbol,
                venue=body.get("venue"),
                product_type=body.get("product_type"),
                runtime_config_path=rt_cfg_path,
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
            _invalidate_overview_cache()
            handler._send_json({"ok": True, "entry": entry, "runs": list_saved_factor_runs(runs_path)})
            return True

        if path == "/api/research/factor/delete":
            run_id = str(body.get("run_id") or "").strip()
            deleted = delete_saved_factor_run(run_id, path=runs_path, lock_path=lock_path)
            _invalidate_overview_cache()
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
            if rt_cfg_path is not None:
                promo_kwargs["proposals_path"] = wh_path.parent / "survivor_shadow_proposals.json"
            promo = promote_survivor_to_shadow_proposal(entry, **promo_kwargs)

            if isinstance(promo, dict) and promo.get("ok") is True:
                prop = promo.get("proposal")
                if isinstance(prop, dict) and (prop.get("paper_only") is not True or prop.get("live_unlock_allowed") is not False):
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

            err_code = str(promo.get("error") or "FAIL_CLOSED_NOT_SURVIVED") if isinstance(promo, dict) else "FAIL_CLOSED_NOT_SURVIVED"
            err_reason = str(promo.get("reason") or entry.get("reason") or "服务端重算未通过证伪门禁") if isinstance(promo, dict) else "服务端重算未通过证伪门禁"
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

        if path == "/api/research/route-a/live-scan":
            try:
                status_code, payload = _run_route_a_live_scan_post(srv, wh_path)
                handler._send_json(payload, status_code)
            except Exception as err:  # noqa: BLE001
                handler._send_json(
                    {
                        "ok": False,
                        "paper_only": True,
                        "shadow_only": True,
                        "live_unlock_allowed": False,
                        "error": sanitize_text(f"{type(err).__name__}: {err}"),
                    },
                    200,
                )
            return True

        if path == "/api/research/route-b/execution-alpha/refresh":
            req_body = body if isinstance(body, dict) else {}
            raw_notional = req_body.get("order_notional_usd", req_body.get("notional"))
            notional_explicit = raw_notional not in (None, "")
            notional = _clamp_finite_float(raw_notional, _ROUTE_B_DEFAULT_NOTIONAL, 100.0, 1_000_000.0)
            try:
                status_code, payload = _run_route_b_refresh_post(
                    wh_path,
                    notional=notional,
                    notional_explicit=notional_explicit,
                )
                handler._send_json(payload, status_code)
            except Exception as err:  # noqa: BLE001
                handler._send_json(
                    {
                        "ok": False,
                        "paper_only": True,
                        "shadow_only": True,
                        "live_unlock_allowed": False,
                        "order_notional_usd": round(notional, 2),
                        "error": sanitize_text(f"{type(err).__name__}: {err}"),
                    },
                    200,
                )
            return True

        if path == "/api/research/route-b/execution-alpha/simulate":
            req_body = body if isinstance(body, dict) else {}
            raw_mkt = _clean_market(req_body.get("market"))
            market = "tradfi" if raw_mkt.startswith("tradfi") else "crypto"
            symbol = _clean_symbol(req_body.get("symbol"), market)
            interval = _clean_interval(req_body.get("interval"))
            order_notional_usd = _clamp_finite_float(
                req_body.get("order_notional_usd", req_body.get("notional")),
                5000.0,
                100.0,
                1_000_000.0,
            )
            horizon_bars = _clamp_int(req_body.get("horizon_bars"), 6, 2, 24)
            urgency = _clamp_finite_float(req_body.get("urgency"), 0.5, 0.0, 1.0)
            try:
                from quant_system.research_os.data_warehouse import load_rich_bars_from_warehouse

                bars = load_rich_bars_from_warehouse(
                    market,
                    symbol,
                    interval,
                    limit=2000,
                    db_path=wh_path,
                )
                min_required = 20 + horizon_bars
                if len(bars) < min_required:
                    handler._send_json(
                        {
                            "ok": False,
                            "error": "insufficient_bars",
                            "reason": "insufficient_bars",
                            "message": (f"本地数据仓 {market}/{symbol}/{interval} 仅 {len(bars)} 根 K 线（至少需 {min_required} 根），暂无法运行 Execution Alpha 离线回放"),
                            "market": market,
                            "symbol": symbol,
                            "interval": interval,
                            "bars_count": len(bars),
                            "min_required_bars": min_required,
                            "order_notional_usd": round(order_notional_usd, 2),
                            "horizon_bars": horizon_bars,
                            "urgency": round(urgency, 4),
                            "paper_only": True,
                            "shadow_only": True,
                            "live_unlock_allowed": False,
                        },
                        200,
                    )
                    return True

                l2_context = _load_optional_l2_context(wh_path, market, symbol)
                from quant_system.research_os.execution_alpha_bench import run_execution_alpha_ab_benchmark

                raw_sim = run_execution_alpha_ab_benchmark(
                    bars,
                    symbol=symbol,
                    market=market,
                    interval=interval,
                    order_notional_usd=order_notional_usd,
                    horizon_bars=horizon_bars,
                    urgency=urgency,
                    l2_context=l2_context,
                )
                payload = dict(raw_sim) if isinstance(raw_sim, dict) else {"ok": False, "error": "invalid_execution_alpha_sim_result"}
                payload.setdefault("ok", "error" not in payload)
                out = _strip_heavy_research_arrays(payload)
                out["market"] = market
                out["symbol"] = symbol
                out["interval"] = interval
                out["order_notional_usd"] = round(order_notional_usd, 2)
                out["horizon_bars"] = horizon_bars
                out["urgency"] = round(urgency, 4)
                out["bars_count"] = len(bars)
                out["l2_context_used"] = bool(l2_context)
                out["paper_only"] = True
                out["shadow_only"] = True
                out["live_unlock_allowed"] = False
                handler._send_json(out, 200)
            except Exception as err:  # noqa: BLE001
                handler._send_json(
                    {
                        "ok": False,
                        "market": market,
                        "symbol": symbol,
                        "interval": interval,
                        "order_notional_usd": round(order_notional_usd, 2),
                        "horizon_bars": horizon_bars,
                        "urgency": round(urgency, 4),
                        "paper_only": True,
                        "shadow_only": True,
                        "live_unlock_allowed": False,
                        "error": sanitize_text(f"{type(err).__name__}: {err}"),
                    },
                    200,
                )
            return True
        if path == "/api/research/rigor/verify-formula":
            from quant_system.research_os.asymmetric_scheduler import _compute_panel_forward_returns
            from quant_system.research_os.hmm_regime import _bars_per_year
            from quant_system.research_os.autopsy_synthesizer import (
                _long_short_path,
                canonical_ast_hash,
                derive_gp2013_closed_form_tau,
            )
            from quant_system.research_os.factor_lab import compile_and_eval_panel_factor
            from quant_system.research_os.panel_alpha_algebra import (
                evaluate_panel_orthogonality_and_ic,
                verify_formula_prefix_invariance,
            )
            from quant_system.research_os.purged_validation import check_anti_degeneracy

            formula = str(body.get("formula") or "").strip()
            if not formula:
                handler._send_json({"ok": False, "error": "formula 不能为空"}, 400)
                return True
            market = _clean_market(body.get("market") or "tradfi")
            interval = _clean_interval(body.get("interval") or "1h")
            horizon = _clamp_int(body.get("horizon"), 1, 1, 24)
            n_bars = _clamp_int(body.get("n_bars"), 180, 64, 500)
            fee_bps = _clamp_finite_float(body.get("fee_bps"), 5.0, 0.0, 100.0)
            raw_syms = body.get("symbols")
            req_syms = [str(s) for s in raw_syms] if isinstance(raw_syms, list) else None

            bundle, data_source, used_syms, timing_verified = _load_rigor_panel_bundle(
                wh_path,
                market=market,
                interval=interval,
                symbols=req_syms,
                n_bars=n_bars,
            )
            sched = _load_asymmetric_scheduler(wh_path)
            graveyard = sched.get_graveyard() if hasattr(sched, "get_graveyard") else None
            canon_hash = canonical_ast_hash(formula)
            graveyard_hit = bool(graveyard.is_buried(formula, count_hit=False)) if graveyard is not None else False
            graveyard_entry = graveyard.get_entry(formula) if (graveyard is not None and graveyard_hit) else None

            try:
                prefix_res = verify_formula_prefix_invariance(formula, bundle, atol=1e-10)
            except Exception as err:  # noqa: BLE001
                handler._send_json(
                    {
                        "ok": False,
                        "formula": formula,
                        "canonical_hash": canon_hash,
                        "verdict": "COMPILE_ERROR",
                        "error": sanitize_text(f"{type(err).__name__}: {err}"),
                    },
                    200,
                )
                return True

            factor_mat = compile_and_eval_panel_factor(
                formula,
                bundle.fields,
                tradable_mask=bundle.tradable_mask,
                market=bundle.market,
            )
            fwd_ret, one_bar = _compute_panel_forward_returns(bundle, horizon)

            ortho_raw = evaluate_panel_orthogonality_and_ic(
                factor_mat,
                elite_mats=[],
                fwd_ret_mat=fwd_ret,
                tradable_mask=bundle.tradable_mask,
                horizon=horizon,
            )
            ls_ret, _, unpriced = _long_short_path(
                factor_mat[:-1], bundle.tradable_mask[:-1], one_bar[:-1],
            )
            periods = _bars_per_year(interval, market)
            anti_deg = check_anti_degeneracy(ls_ret, periods_per_year=periods)
            if unpriced:
                anti_deg = {**anti_deg, "passed": False, "reason": "INCOMPLETE_MARKS"}
            gp_tau = derive_gp2013_closed_form_tau(factor_mat, fee_bps=fee_bps)

            prefix_ok = bool(prefix_res.get("passed"))
            if not prefix_ok:
                verdict = "LEAKAGE_BLOCKED"
            elif graveyard_hit:
                verdict = "GRAVEYARD_HIT"
            elif not timing_verified or unpriced:
                verdict = "DIAGNOSTIC_ONLY"
            elif bool(anti_deg.get("passed")) and abs(float(ortho_raw.get("gross_hac_t") or 0.0)) >= 1.5:
                verdict = "PASS"
            else:
                verdict = "WEAK_SIGNAL"

            out = _sanitize_json_numbers(
                {
                    "ok": True,
                    "formula": formula,
                    "canonical_hash": canon_hash,
                    "market": market,
                    "interval": interval,
                    "data_source": data_source,
                    "symbols": used_syms,
                    "bars_evaluated": int(factor_mat.shape[0]),
                    "timing_verified": timing_verified,
                    "periods_per_year": periods,
                    "horizon": horizon,
                    "diagnostic_only": True,
                    "live_unlock_allowed": False,
                    "verdict": verdict,
                    "unpriced_positions": unpriced,
                    "prefix_invariance": prefix_res,
                    "graveyard_hit": graveyard_hit,
                    "graveyard_entry": graveyard_entry,
                    "orthogonality": {
                        "gross_ic_mean": ortho_raw.get("gross_ic_mean"),
                        "gross_hac_t": ortho_raw.get("gross_hac_t"),
                        "resid_ic_mean": ortho_raw.get("resid_ic_mean"),
                        "resid_hac_t": ortho_raw.get("resid_hac_t"),
                        "max_abs_corr": ortho_raw.get("max_abs_corr"),
                        "orthogonal_passed": ortho_raw.get("orthogonal_passed"),
                        "n_valid_ic_obs": ortho_raw.get("n_valid_ic_obs"),
                    },
                    "anti_degeneracy": anti_deg,
                    "gp2013_tau": gp_tau,
                }
            )
            handler._send_json(out, 200)
            return True

        if path == "/api/research/rigor/autopsy":
            from dataclasses import replace
            from quant_system.research_os.asymmetric_scheduler import _compute_panel_forward_returns
            from quant_system.research_os.hmm_regime import _bars_per_year
            from quant_system.research_os.autopsy_synthesizer import (
                derive_gp2013_closed_form_tau,
                diagnose_factor_autopsy,
            )
            from quant_system.research_os.factor_lab import compile_and_eval_panel_factor

            formula = str(body.get("formula") or "").strip()
            if not formula:
                handler._send_json({"ok": False, "error": "formula 不能为空"}, 400)
                return True
            market = _clean_market(body.get("market") or "tradfi")
            interval = _clean_interval(body.get("interval") or "1h")
            fee_bps = _clamp_finite_float(body.get("fee_bps"), 5.0, 0.0, 100.0)
            horizon = _clamp_int(body.get("horizon"), 1, 1, 24)
            n_bars = _clamp_int(body.get("n_bars"), 180, 64, 500)
            raw_syms = body.get("symbols")
            req_syms = [str(s) for s in raw_syms] if isinstance(raw_syms, list) else None

            bundle, data_source, used_syms, timing_verified = _load_rigor_panel_bundle(
                wh_path,
                market=market,
                interval=interval,
                symbols=req_syms,
                n_bars=n_bars,
            )
            # 先切断诊断样本，再计算信号和标签，最后几根没有到期的收益保持缺失。
            is_end = int(len(bundle.timestamps) * .70)
            training = replace(
                bundle, timestamps=bundle.timestamps[:is_end],
                fields={k: v[:is_end] for k, v in bundle.fields.items()},
                listed_mask=bundle.listed_mask[:is_end], tradable_mask=bundle.tradable_mask[:is_end],
                active_mask=bundle.active_mask[:is_end],
            )
            factor_mat = compile_and_eval_panel_factor(
                formula, training.fields, tradable_mask=training.tradable_mask, market=training.market,
            )
            fwd_ret, ret_1 = _compute_panel_forward_returns(training, horizon)
            periods = _bars_per_year(interval, market)
            report = diagnose_factor_autopsy(
                formula,
                factor_mat,
                fwd_ret,
                raw_1bar_ret_is=ret_1,
                tradable_mask_is=training.tradable_mask,
                fee_bps=fee_bps,
                horizon=horizon,
                periods_per_year=periods,
            )
            gp_tau = derive_gp2013_closed_form_tau(factor_mat, fee_bps=fee_bps)
            out = _sanitize_json_numbers(
                {
                    "ok": True,
                    "data_source": data_source,
                    "symbols": used_syms,
                    "is_bars_slice": is_end,
                    "timing_verified": timing_verified,
                    "periods_per_year": periods,
                    "horizon": horizon,
                    "diagnostic_only": True,
                    "live_unlock_allowed": False,
                    "report": report,
                    "gp2013_tau": gp_tau,
                }
            )
            handler._send_json(out, 200)
            return True

        if path == "/api/research/arena/enroll":
            from quant_system.research_os.panel_alpha_algebra import verify_formula_prefix_invariance

            recipe_raw = body.get("recipe") if isinstance(body.get("recipe"), dict) else dict(body)
            formula = str(recipe_raw.get("formula") or body.get("formula") or "").strip()
            market = _clean_market(recipe_raw.get("market") or body.get("market") or "tradfi")
            interval = _clean_interval(recipe_raw.get("interval") or body.get("interval") or "1h")
            max_slots = _clamp_int(body.get("max_slots"), 3, 1, 3)

            if formula:
                recipe_raw.setdefault("strategy_type", "factor_ast")
                recipe_raw["formula"] = formula
                recipe_raw["market"] = market
                recipe_raw["interval"] = interval
                bundle, _, _, _ = _load_rigor_panel_bundle(wh_path, market=market, interval=interval, n_bars=96)
                try:
                    inv = verify_formula_prefix_invariance(formula, bundle, atol=1e-10)
                except Exception as err:  # noqa: BLE001
                    handler._send_json(
                        {
                            "ok": False,
                            "code": "FORMULA_COMPILE_REJECTED",
                            "error": sanitize_text(f"因子公式语法或算子校验未通过: {err}"),
                        },
                        200,
                    )
                    return True
                if not inv.get("passed"):
                    handler._send_json(
                        _sanitize_json_numbers(
                            {
                                "ok": False,
                                "code": "LOOKAHEAD_LEAKAGE_REJECTED",
                                "error": "检测到前瞻/未来函数泄漏，严禁入驻影子盲测竞技场",
                                "prefix_invariance": inv,
                            }
                        ),
                        200,
                    )
                    return True

            res = _shadow_for(srv).enroll_arena_challenger(recipe_raw, max_slots=max_slots)
            out = _sanitize_json_numbers(dict(res))
            out["paper_only"] = True
            out["shadow_only"] = True
            out["live_unlock_allowed"] = False
            handler._send_json(out, 200)
            return True

        if path == "/api/research/arena/step":
            forbidden_keys = [k for k in ("quotes_override", "panel_override") if k in body]
            fee_override = "fee_bps" in body and (
                isinstance(body.get("fee_bps"), bool)
                or not isinstance(body.get("fee_bps"), (int, float))
                or not math.isfinite(float(body["fee_bps"]))
                or abs(float(body["fee_bps"]) - 4.0) > 1e-9
            )
            if fee_override:
                forbidden_keys.append("fee_bps")
            if forbidden_keys:
                handler._send_json(
                    {
                        "ok": False,
                        "code": "FORBIDDEN_STEP_OVERRIDE",
                        "error": f"禁止外部请求覆盖竞技场计步参数: {', '.join(forbidden_keys)}",
                    },
                    400,
                )
                return True
            res = _shadow_for(srv).step_arena_forward()
            out = _sanitize_json_numbers(dict(res))
            out["paper_only"] = True
            out["shadow_only"] = True
            out["live_unlock_allowed"] = False
            handler._send_json(out, 200 if out.get("ok") else 400)
            return True

        if path == "/api/research/arena/evaluate":
            min_steps = _clamp_int(body.get("min_steps"), 10, 2, 500)
            max_slip = _clamp_finite_float(body.get("max_slippage_budget_bps"), 25.0, 1.0, 500.0)
            min_z = _clamp_finite_float(body.get("min_lw_z"), 1.65, 0.0, 10.0)
            res = _shadow_for(srv).evaluate_arena_leaderboard(
                min_steps=min_steps,
                max_slippage_budget_bps=max_slip,
                min_lw_z=min_z,
                auto_promote=False,
            )
            out = _sanitize_json_numbers(dict(res))
            out["paper_only"] = True
            out["shadow_only"] = True
            out["live_unlock_allowed"] = False
            handler._send_json(out, 200)
            return True

    except RuntimeConfigConflict:
        code = "STALE_STATE" if path.startswith("/api/research/shadow/") else "CONFIG_CONFLICT"
        handler._send_json({"ok": False, "code": code, "error": "研究状态或授权已变化，请刷新后重新确认"}, 409)
        return True
    except Exception as err:  # noqa: BLE001
        handler._send_json({"ok": False, "error": sanitize_text(f"{type(err).__name__}: {err}")}, 400)
        return True

    return False
