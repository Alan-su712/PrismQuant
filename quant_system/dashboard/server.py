"""PrismQuant V0.9.0 Preview 本机看板与安全操作台 HTTP 服务（仅监听 127.0.0.1）。"""

from __future__ import annotations

import json
import math
import os
import secrets
import threading
import webbrowser
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from quant_system.calendar import next_session_info
from quant_system.cli_console import apply_settings_update, build_settings_snapshot, build_strategy_catalog
from quant_system.experimental.lab_service import (
    build_lab_overview,
    run_lab_debate_request,
    run_lab_gex_request,
    run_lab_overfit_request,
    run_lab_stress_request,
)
from quant_system.engine.evolution_report import compute_portfolio_risk_metrics
from quant_system.engine.journal import Journal, sanitize_text
from quant_system.engine.paper_validation import paper_progress
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, is_kill_switch_active
from quant_system.llm.provider_gateway import test_llm_connection
from quant_system.paths import (
    CRYPTO_OMNI_SCAN_PATH,
    EVOLUTION_REPORT_PATH,
    FUTURES_PAPER_LEDGER_PATH,
    H19_WATCHLIST_PATH,
    KILL_SWITCH_PATH,
    LEVERAGE_AUDIT_PATH,
    LIVE_LEDGER_PATH,
    LOGS_DIR,
    OPTIONS_SNAPSHOTS_DIR,
    PAPER_LEDGER_PATH,
    PAPER_VALIDATION_PATH,
    PREDICTION_PAPER_LEDGER_PATH,
    PREDICTION_SCAN_PATH,
    RISK_RADAR_PATH,
    STATUS_PATH,
)
from quant_system.runtime_config import (
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
    load_runtime_config,
)
from quant_system.symbol_names import SYMBOL_NAMES_CN
from quant_system.venues.factory import test_venue_connection

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8770
HTML_PATH = Path(__file__).resolve().with_name("index.html")
LOGO_PATH = Path(__file__).resolve().with_name("logo.svg")
_CACHE_LOCK = threading.RLock()
_OPTIONS_SUMMARY_CACHE: dict[tuple, dict] = {}
_SPY_SPOTS_CACHE: dict[tuple, dict[str, float]] = {}
_JSON_FILE_CACHE: dict[Path, tuple[int, int, dict]] = {}


def _safe_float(value: object, default: float | None = None) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    f = float(value)
    return f if math.isfinite(f) else default


def _sanitize_json_value(obj: object) -> object:
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {k: _sanitize_json_value(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_sanitize_json_value(v) for v in obj]
    if isinstance(obj, tuple):
        return [_sanitize_json_value(v) for v in obj]
    return obj


def _read_json_cached(path: Path) -> dict | None:
    """按 (mtime_ns, size) 线程安全缓存大 JSON 文件读取，避免 5 秒轮询重复解析与 Windows 写锁竞争。"""
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    with _CACHE_LOCK:
        cached = _JSON_FILE_CACHE.get(path)
        if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return deepcopy(cached[2])
    data = _read_json(path)
    if data is not None:
        with _CACHE_LOCK:
            if len(_JSON_FILE_CACHE) > 32:
                _JSON_FILE_CACHE.clear()
            _JSON_FILE_CACHE[path] = (st.st_mtime_ns, st.st_size, deepcopy(data))
    return data


def _latest_options_summary(options_dir: Path) -> dict | None:
    """纯本地读取期权链快照目录摘要（按文件时间戳线程安全缓存，不联网、不拖慢 5 秒轮询）。"""
    if not options_dir.is_dir():
        return None
    day_dirs = sorted(
        d for d in options_dir.iterdir()
        if d.is_dir() and len(d.name) == 10 and d.name[4] == "-" and d.name[7] == "-"
    )
    if not day_dirs:
        return None
    latest_dir = day_dirs[-1]
    parquets = sorted(latest_dir.glob("*.parquet"))
    sig = (str(options_dir), len(day_dirs), latest_dir.name, tuple((p.name, p.stat().st_mtime_ns) for p in parquets))
    with _CACHE_LOCK:
        cached = _OPTIONS_SUMMARY_CACHE.get(sig)
        if cached is not None:
            return deepcopy(cached)

    import math
    import pandas as pd
    from quant_system.options.schwab_chain import summarize_surface

    rows: list[dict] = []
    total_contracts = 0
    for pq in parquets:
        try:
            df = pd.read_parquet(pq)
            surf = summarize_surface(df)
            total_contracts += int(surf.n_contracts)
            spot = surf.underlying_price
            rows.append({
                "symbol": surf.symbol or pq.stem.upper(),
                "spot": round(float(spot), 2) if (spot is not None and math.isfinite(float(spot))) else None,
                "iv_30d": round(float(surf.iv_30d), 4) if surf.iv_30d is not None else None,
                "iv_90d": round(float(surf.iv_90d), 4) if surf.iv_90d is not None else None,
                "term_ratio_30_90": round(float(surf.term_ratio_30_90), 4) if surf.term_ratio_30_90 is not None else None,
                "skew_25d": round(float(surf.skew_25d), 4) if surf.skew_25d is not None else None,
                "n_contracts": int(surf.n_contracts),
            })
        except Exception:  # noqa: BLE001
            continue
    summary = {
        "days_collected": len(day_dirs),
        "latest_date": latest_dir.name,
        "symbol_count": len(rows),
        "total_contracts": total_contracts,
        "symbols": rows,
    }
    with _CACHE_LOCK:
        _OPTIONS_SUMMARY_CACHE.clear()
        _OPTIONS_SUMMARY_CACHE[sig] = deepcopy(summary)
    return summary


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _system_info(
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict:
    """纯本机检查，不联网、不花钱。"""
    try:
        from quant_system.broker import schwab_oauth

        schwab_ready = bool(schwab_oauth.ready())
    except Exception:  # noqa: BLE001
        schwab_ready = False
    try:
        from quant_system.secrets_store import get_secret_masked, has_secret

        deepseek = bool(has_secret("deepseek_api_key", env_var="DEEPSEEK_API_KEY", path=secrets_path))
    except Exception:  # noqa: BLE001
        deepseek = False
        get_secret_masked = None  # type: ignore[assignment]

    rt_cfg = load_runtime_config(runtime_config_path)
    p_meta = LLM_PROVIDER_PRESETS.get(rt_cfg.llm_provider, LLM_PROVIDER_PRESETS["deepseek"])
    v_meta = VENUE_PRESETS.get(rt_cfg.venue, VENUE_PRESETS["schwab"])

    if not p_meta.get("requires_key", True):
        llm_configured = True
    elif get_secret_masked is not None:
        st = get_secret_masked(
            str(p_meta.get("secret_name") or ""),
            env_var=str(p_meta.get("env_var") or "") or None,
            path=secrets_path,
        )
        llm_configured = bool(st.get("configured"))
    else:
        llm_configured = deepseek

    if rt_cfg.venue == "schwab":
        venue_ready = schwab_ready
        live_credentials_ready = schwab_ready
    elif rt_cfg.venue == "ibkr":
        venue_ready = True
        live_credentials_ready = True
    elif rt_cfg.venue == "binance":
        venue_ready = True
        try:
            from quant_system.secrets_store import has_secret as _hs

            live_credentials_ready = bool(
                _hs("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path)
                and _hs("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path)
            )
        except Exception:  # noqa: BLE001
            live_credentials_ready = False
    elif rt_cfg.venue == "bybit":
        venue_ready = True
        try:
            from quant_system.secrets_store import has_secret as _hs
            from quant_system.venues.bybit_client import load_bybit_oauth_credentials

            oauth = load_bybit_oauth_credentials()
            live_credentials_ready = bool(
                (_hs("bybit_api_key", env_var="BYBIT_API_KEY", path=secrets_path) and _hs("bybit_api_secret", env_var="BYBIT_API_SECRET", path=secrets_path))
                or (oauth.get("api_key") and oauth.get("api_secret"))
            )
        except Exception:  # noqa: BLE001
            live_credentials_ready = False
    elif rt_cfg.venue == "okx":
        venue_ready = True
        try:
            from quant_system.secrets_store import has_secret as _hs

            live_credentials_ready = bool(
                _hs("okx_api_key", env_var="OKX_API_KEY", path=secrets_path)
                and _hs("okx_api_secret", env_var="OKX_API_SECRET", path=secrets_path)
                and _hs("okx_api_passphrase", env_var="OKX_API_PASSPHRASE", path=secrets_path)
            )
        except Exception:  # noqa: BLE001
            live_credentials_ready = False
    elif v_meta.get("supports_public_quotes_without_key"):
        venue_ready = True
        live_credentials_ready = False
    else:
        venue_ready = False
        live_credentials_ready = False

    from quant_system.prism_core.exchanges.registry import get_exchange_profile, list_exchange_profiles

    ex_prof = get_exchange_profile(rt_cfg.venue)
    sess_info = dict(next_session_info())
    if rt_cfg.active_domain == "crypto":
        # 加密域绝不透出美股休市/半日市提醒，避免跨市场穿帮
        sess_info["upcoming_alerts"] = []

    return {
        "brand_name": "PrismQuant",
        "version": "0.9.0-preview",
        "version_display": "V0.9.0 Preview",
        "ui_mode": rt_cfg.ui_mode,
        "language": rt_cfg.language,
        "dashboard_poll_seconds": rt_cfg.dashboard_poll_seconds,
        "schwab_ready": schwab_ready,
        "deepseek_configured": deepseek,
        "llm_enabled": rt_cfg.llm_enabled,
        "llm_provider": rt_cfg.llm_provider,
        "llm_provider_label": p_meta["label"],
        "llm_model": rt_cfg.resolved_llm_model(),
        "llm_configured": llm_configured,
        "venue": rt_cfg.venue,
        "venue_label": v_meta["label"],
        "market_track": rt_cfg.market_track,
        "active_domain": rt_cfg.active_domain,
        "exchange_profile": ex_prof.to_dict(),
        "exchange_profiles": list_exchange_profiles(),
        "workspace_partition": rt_cfg.workspace_partition,
        "crypto_sub_tab": rt_cfg.crypto_sub_tab,
        "crypto_exec_mode": rt_cfg.crypto_exec_mode,
        "crypto_scan_pool": rt_cfg.crypto_scan_pool,
        "crypto_risk_profile": rt_cfg.crypto_risk_profile,
        "crypto_paper_capital_usd": rt_cfg.crypto_paper_capital_usd,
        "crypto_maker_only_entry": rt_cfg.crypto_maker_only_entry,
        "crypto_breakeven_r": rt_cfg.crypto_breakeven_r,
        "crypto_trailing_atr_mult": rt_cfg.crypto_trailing_atr_mult,
        "crypto_live_max_dd_stop_pct": rt_cfg.crypto_live_max_dd_stop_pct,
        "crypto_ws_fast_mode": rt_cfg.crypto_ws_fast_mode,
        "execution_mode": rt_cfg.execution_mode,
        "live_auto_trade_enabled": rt_cfg.live_auto_trade_enabled,
        "live_unlock_all_strategies": rt_cfg.live_unlock_all_strategies,
        "live_tradfi_capital_cap_usd": rt_cfg.live_tradfi_capital_cap_usd,
        "live_credentials_ready": live_credentials_ready,
        "futures_leverage": rt_cfg.futures_leverage,
        "futures_allow_high_leverage_sandbox": rt_cfg.futures_allow_high_leverage_sandbox,
        "futures_margin_mode": rt_cfg.futures_margin_mode,
        "futures_max_risk_per_trade_pct": rt_cfg.futures_max_risk_per_trade_pct,
        "futures_live_capital_cap_usd": rt_cfg.futures_live_capital_cap_usd,
        "prediction_paper_capital_usd": rt_cfg.prediction_paper_capital_usd,
        "prediction_min_edge_pct": rt_cfg.prediction_min_edge_pct,
        "prediction_kelly_fraction": rt_cfg.prediction_kelly_fraction,
        "prediction_horizon": rt_cfg.prediction_horizon,
        "venue_ready": venue_ready,
        "session_info": sess_info,
    }


def _genome_to_experimental_v45(raw: dict) -> dict | None:
    """将磁盘 evolved_genome.json 规范化为看板只读 experimental_v45 遥测结构。"""
    if not isinstance(raw, dict):
        return None
    tel = raw.get("telemetry")
    if isinstance(tel, dict) and tel:
        return dict(tel)
    sym_raw = raw.get("sym_evo") if isinstance(raw.get("sym_evo"), dict) else {}
    csevo_raw = raw.get("csevo") if isinstance(raw.get("csevo"), dict) else {}
    faci_raw = raw.get("faci") if isinstance(raw.get("faci"), dict) else {}
    if not (sym_raw or csevo_raw or faci_raw or "generation" in raw):
        return None

    orgs = sym_raw.get("organisms") if isinstance(sym_raw.get("organisms"), list) else []
    nursery_count = (
        sum(1 for o in orgs if isinstance(o, dict) and not bool(o.get("is_graduated", False)))
        if orgs
        else int(raw.get("nursery_count", 0) or 0)
    )
    top_forms = raw.get("top_formulas") if isinstance(raw.get("top_formulas"), list) else []
    if not top_forms and sym_raw and orgs:
        try:
            from quant_system.experimental.self_evolving_sym import SelfEvolvingSymbolicEngine

            top_forms = SelfEvolvingSymbolicEngine.from_dict(sym_raw).top_formulas(k=3)
        except Exception:  # noqa: BLE001
            top_forms = []
    top_formula = str(raw.get("top_formula") or (top_forms[0].get("formula") if top_forms and isinstance(top_forms[0], dict) else "") or "")
    top_ic = float(
        raw.get("top_formula_ic", top_forms[0].get("ema_ic", 0.0) if top_forms and isinstance(top_forms[0], dict) else 0.0)
        or 0.0
    )
    csevo_w = (
        csevo_raw.get("posterior")
        if isinstance(csevo_raw.get("posterior"), dict)
        else (raw.get("csevo_weights") if isinstance(raw.get("csevo_weights"), dict) else {})
    )
    ada_w = raw.get("adahedge_weights") if isinstance(raw.get("adahedge_weights"), dict) else {}
    if not ada_w and isinstance(faci_raw.get("expert_names"), list) and isinstance(faci_raw.get("weights"), list):
        ada_w = {
            str(k): round(float(v), 6)
            for k, v in zip(faci_raw["expert_names"], faci_raw["weights"])
            if isinstance(v, (int, float))
        }
    return {
        "experimental_mode": str(raw.get("experimental_mode") or "csevo"),
        "as_of_date": raw.get("last_processed_date") or raw.get("as_of_date"),
        "generation": int(sym_raw.get("generation", raw.get("generation", 0)) or 0),
        "total_culled": int(sym_raw.get("total_culled", raw.get("total_culled", 0)) or 0),
        "total_graduated": int(sym_raw.get("total_graduated", raw.get("total_graduated", 0)) or 0),
        "nursery_count": nursery_count,
        "population_size": len(orgs) if orgs else int(raw.get("population_size", 0) or 0),
        "top_formula": top_formula,
        "top_formula_ic": round(top_ic, 6),
        "top_formulas": top_forms[:3],
        "csevo_weights": {str(k): round(float(v), 6) for k, v in csevo_w.items() if isinstance(v, (int, float))},
        "adahedge_weights": ada_w,
        "conformal_alpha": float(faci_raw.get("alpha_t", raw.get("conformal_alpha", 0.15)) or 0.15),
        "conformal_quantile": float(raw.get("conformal_quantile", 0.0) or 0.0),
        "hawkes_eta": float(raw.get("hawkes_eta", 0.0) or 0.0),
        "wasserstein_sw2": float(raw.get("wasserstein_sw2", 0.0) or 0.0),
        "wasserstein_fragility": float(raw.get("wasserstein_fragility", 0.0) or 0.0),
        "tda_h1_loop": float(raw.get("tda_h1_loop", 0.0) or 0.0),
        "tda_instability_ratio": float(raw.get("tda_instability_ratio", 1.0) or 1.0),
        "koopman_radius": float(raw.get("koopman_radius", 0.0) or 0.0),
        "lw_shrinkage_delta": float(raw.get("last_lw_delta", raw.get("lw_shrinkage_delta", 0.25)) or 0.25),
        "top_lead_lag_pair": raw.get("top_lead_lag_pair"),
    }


def _resolve_experimental_v45(
    status_data: dict | None,
    *,
    status_path: Path,
    paper_ledger_path: Path,
    alpha_state_path: Path | None = None,
    genome_path: Path | None = None,
) -> dict | None:
    """按 status.json -> alpha_state.json -> evolved_genome.json 顺序只读回退加载 V4.5 遥测。"""
    if isinstance(status_data, dict):
        from_status = status_data.get("experimental_v45")
        if isinstance(from_status, dict) and from_status:
            return dict(from_status)

    a_path = Path(alpha_state_path) if alpha_state_path is not None else (status_path.parent / "alpha_state.json")
    alpha_data = _read_json(a_path)
    if isinstance(alpha_data, dict):
        from_alpha = alpha_data.get("experimental_v45")
        if isinstance(from_alpha, dict) and from_alpha:
            return dict(from_alpha)

    genome_candidates: list[Path] = []
    if genome_path is not None:
        genome_candidates.append(Path(genome_path))
    else:
        genome_candidates.append(status_path.parent / "evolved_genome.json")
        if paper_ledger_path.parent != status_path.parent:
            genome_candidates.append(paper_ledger_path.parent / "evolved_genome.json")

    for gp in genome_candidates:
        g_raw = _read_json_cached(gp)
        if g_raw is not None:
            parsed = _genome_to_experimental_v45(g_raw)
            if parsed is not None:
                return parsed
    return None


def _spy_spots_from_options(options_dir: Path) -> dict[str, float]:
    """从本地期权链沉淀目录提取 SPY 每日现价（优先 SPY.parquet，回退 summary.json，带时间戳缓存）。"""
    if not options_dir.is_dir():
        return {}
    day_entries: list[tuple[str, Path, int]] = []
    for day_dir in sorted(options_dir.iterdir()):
        if not (day_dir.is_dir() and len(day_dir.name) == 10 and day_dir.name[4] == "-" and day_dir.name[7] == "-"):
            continue
        pq = day_dir / "SPY.parquet"
        sj = day_dir / "summary.json"
        if pq.is_file():
            try:
                day_entries.append((day_dir.name, pq, pq.stat().st_mtime_ns))
                continue
            except OSError:
                pass
        if sj.is_file():
            try:
                day_entries.append((day_dir.name, sj, sj.stat().st_mtime_ns))
            except OSError:
                pass
    if not day_entries:
        return {}

    sig = (str(options_dir), tuple((d, p.name, mt) for d, p, mt in day_entries))
    with _CACHE_LOCK:
        cached = _SPY_SPOTS_CACHE.get(sig)
        if cached is not None:
            return dict(cached)

    out: dict[str, float] = {}
    pd_mod = None
    for day_name, target, _mt in day_entries:
        if target.suffix == ".parquet":
            try:
                if pd_mod is None:
                    import pandas as pd

                    pd_mod = pd
                df = pd_mod.read_parquet(target, columns=["underlying_price"])
                if not df.empty and "underlying_price" in df.columns:
                    col = df["underlying_price"].dropna()
                    if not col.empty:
                        spot = _safe_float(float(col.iloc[0]))
                        if spot is not None and spot > 0.0:
                            out[day_name] = spot
            except Exception:  # noqa: BLE001
                continue
        else:
            summary = _read_json(target)
            if isinstance(summary, dict):
                spy_row = summary.get("SPY")
                if isinstance(spy_row, dict):
                    spot = _safe_float(spy_row.get("spot"))
                    if spot is not None and spot > 0.0:
                        out[day_name] = spot

    with _CACHE_LOCK:
        _SPY_SPOTS_CACHE.clear()
        _SPY_SPOTS_CACHE[sig] = dict(out)
    return out


def _build_curves_payload(
    *,
    paper_ledger: dict | None,
    status_data: dict | None,
    status_path: Path,
    paper_ledger_path: Path,
    options_dir: Path,
    genome_path: Path | None = None,
) -> dict:
    """组装看板零依赖走势图数据：模拟盘权益 vs SPY 基准、CSEvo 三宇宙赛马与实时风控指标。"""
    ledger = paper_ledger if isinstance(paper_ledger, dict) else {}
    status = status_data if isinstance(status_data, dict) else {}
    init_cap = _safe_float(ledger.get("initial_capital"), 10_000.0) or 10_000.0
    if init_cap <= 0.0:
        init_cap = 10_000.0

    daily_eq = ledger.get("daily_equity") if isinstance(ledger.get("daily_equity"), dict) else {}
    spy_spots = _spy_spots_from_options(options_dir)

    merged_daily_eq: dict[str, dict] = {}
    raw_points: list[tuple[str, float]] = []
    for day_key in sorted(daily_eq.keys()):
        row = daily_eq.get(day_key)
        if not isinstance(row, dict):
            continue
        raw_val = row["last_equity"] if row.get("last_equity") is not None else row.get("start_equity")
        val = _safe_float(raw_val)
        if val is not None and val > 0.0:
            d_str = str(day_key)
            raw_points.append((d_str, val))
            merged_daily_eq[d_str] = dict(row)

    # 若 status.json 有更新的当日实时权益，合并至最新点（同时同步给 live_risk_metrics）
    live_eq = _safe_float(status.get("equity"))
    updated_et = str(status.get("updated_et") or "")
    live_day = updated_et[:10] if len(updated_et) >= 10 and updated_et[4] == "-" else ""
    if live_eq is not None and live_eq > 0.0 and live_day:
        if raw_points and raw_points[-1][0] == live_day:
            raw_points[-1] = (live_day, live_eq)
            prev_row = dict(merged_daily_eq.get(live_day) or {})
            prev_row.setdefault("start_equity", live_eq)
            prev_row["last_equity"] = live_eq
            merged_daily_eq[live_day] = prev_row
        elif not raw_points or live_day > raw_points[-1][0]:
            start_ref = raw_points[-1][1] if raw_points else init_cap
            raw_points.append((live_day, live_eq))
            merged_daily_eq[live_day] = {"start_equity": start_ref, "last_equity": live_eq}

    # 先截取近 180 交易日窗口，再在窗口内对齐 SPY 基准与峰值回撤
    window_points = raw_points[-180:]
    spy_base: float | None = None
    for d, _ in window_points:
        if d in spy_spots and spy_spots[d] > 0.0:
            spy_base = spy_spots[d]
            break

    paper_series: list[dict] = []
    peak = 0.0
    for d, eq in window_points:
        peak = max(peak, eq)
        dd_pct = (eq / peak - 1.0) * 100.0 if peak > 0.0 else 0.0
        pt: dict = {
            "date": d,
            "equity": round(eq, 2),
            "return_pct": round((eq / init_cap - 1.0) * 100.0, 2),
            "drawdown_pct": round(dd_pct, 2),
        }
        if spy_base is not None and d in spy_spots and spy_spots[d] > 0.0:
            spy_rel = spy_spots[d] / spy_base
            pt["spy_equity"] = round(init_cap * spy_rel, 2)
            pt["spy_return_pct"] = round((spy_rel - 1.0) * 100.0, 2)
        paper_series.append(pt)

    # 读取 CSEvo 反事实平行影子账本实时净值、最大回撤、换手率与历史轨迹（命中共享缓存）
    csevo_race: dict | None = None
    genome_candidates: list[Path] = []
    if genome_path is not None:
        genome_candidates.append(Path(genome_path))
    else:
        genome_candidates.append(status_path.parent / "evolved_genome.json")
        if paper_ledger_path.parent != status_path.parent:
            genome_candidates.append(paper_ledger_path.parent / "evolved_genome.json")

    for gp in genome_candidates:
        g_raw = _read_json_cached(gp)
        if isinstance(g_raw, dict) and isinstance(g_raw.get("csevo"), dict):
            cs = g_raw["csevo"]
            raw_pols = cs.get("policies")
            policies = (
                [str(p) for p in raw_pols]
                if isinstance(raw_pols, (list, tuple)) and raw_pols
                else ["v3_anchor", "v4_wdro", "v45_sym_evo"]
            )
            nav_map = cs.get("nav") if isinstance(cs.get("nav"), dict) else {}
            dd_map = cs.get("max_drawdown") if isinstance(cs.get("max_drawdown"), dict) else {}
            turn_map = cs.get("cum_turnover") if isinstance(cs.get("cum_turnover"), dict) else {}
            int_map = cs.get("cum_margin_interest") if isinstance(cs.get("cum_margin_interest"), dict) else {}
            post_map = cs.get("posterior") if isinstance(cs.get("posterior"), dict) else {}
            clean_hist: list[dict] = []
            raw_hist = cs.get("nav_history")
            if isinstance(raw_hist, list):
                for row in raw_hist[-180:]:
                    if not isinstance(row, dict):
                        continue
                    step_val = _safe_float(row.get("step"))
                    item: dict[str, float | int] = {
                        "step": int(step_val) if step_val is not None else (len(clean_hist) + 1)
                    }
                    has_any = False
                    for p in policies:
                        pv = _safe_float(row.get(p))
                        if pv is not None and pv > 0.0:
                            item[p] = round(pv, 6)
                            has_any = True
                    if has_any:
                        clean_hist.append(item)
            n_steps_val = _safe_float(cs.get("n_steps"), 0.0) or 0.0
            csevo_race = {
                "policies": policies,
                "n_steps": int(n_steps_val),
                "nav": {p: round(_safe_float(nav_map.get(p), 1.0) or 1.0, 6) for p in policies},
                "max_drawdown": {p: round(_safe_float(dd_map.get(p), 0.0) or 0.0, 6) for p in policies},
                "cum_turnover": {p: round(_safe_float(turn_map.get(p), 0.0) or 0.0, 4) for p in policies},
                "cum_margin_interest": {p: round(_safe_float(int_map.get(p), 0.0) or 0.0, 6) for p in policies},
                "posterior": {p: round(_safe_float(post_map.get(p), 0.0) or 0.0, 6) for p in policies},
                "nav_history": clean_hist,
            }
            break

    eff_positions = status.get("positions") if isinstance(status.get("positions"), dict) else ledger.get("positions")
    eff_cash = _safe_float(status.get("cash"))
    if eff_cash is None:
        eff_cash = _safe_float(ledger.get("cash"))
    live_risk_metrics = compute_portfolio_risk_metrics(
        merged_daily_eq,
        positions=eff_positions if isinstance(eff_positions, dict) else None,
        cash=eff_cash,
        initial_capital=init_cap,
    )

    return {
        "initial_capital": round(init_cap, 2),
        "paper_equity": paper_series,
        "csevo_race": csevo_race,
        "live_risk_metrics": live_risk_metrics,
    }


def build_status_payload(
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
) -> dict:
    rt_cfg = load_runtime_config(runtime_config_path)
    is_crypto_default = rt_cfg.market_track == "crypto_spot"
    c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{rt_cfg.venue}"

    eff_logs_dir = Path(logs_dir) if logs_dir is not None else ((c_root / "logs") if is_crypto_default else LOGS_DIR)
    eff_status_path = Path(status_path) if status_path is not None else ((c_root / "status.json") if is_crypto_default else STATUS_PATH)
    eff_paper_ledger_path = (
        Path(paper_ledger_path)
        if paper_ledger_path is not None
        else ((c_root / "paper" / "ledger.json") if is_crypto_default else PAPER_LEDGER_PATH)
    )
    eff_live_ledger_path = (
        Path(live_ledger_path)
        if live_ledger_path is not None
        else ((c_root / "live" / "ledger.json") if is_crypto_default else LIVE_LEDGER_PATH)
    )
    eff_alpha_state_path = (
        Path(alpha_state_path)
        if alpha_state_path is not None
        else ((c_root / "alpha_state.json") if (is_crypto_default and status_path is None) else None)
    )
    eff_genome_path = (
        Path(genome_path)
        if genome_path is not None
        else ((c_root / "evolved_genome.json") if (is_crypto_default and status_path is None) else None)
    )

    journal = Journal(eff_logs_dir)
    status_data = _read_json(eff_status_path)
    paper_ledger = _read_json(eff_paper_ledger_path)

    # 严格域防污过滤：传统金融域 (schwab/ibkr) 绝不向前端透出任何加密交易对 (USDT/USDC/BUSD)
    if rt_cfg.active_domain == "tradfi" and isinstance(status_data, dict):
        from quant_system.calendar import is_crypto_symbol

        cleaned_status = deepcopy(status_data)
        if isinstance(cleaned_status.get("signals"), dict):
            cleaned_status["signals"] = {
                k: v for k, v in cleaned_status["signals"].items() if not is_crypto_symbol(str(k))
            }
        if isinstance(cleaned_status.get("positions"), dict):
            cleaned_status["positions"] = {
                k: v for k, v in cleaned_status["positions"].items() if not is_crypto_symbol(str(k))
            }
        llm_blk = cleaned_status.get("llm")
        if isinstance(llm_blk, dict) and isinstance(llm_blk.get("lights"), dict):
            llm_blk["lights"] = {
                k: v for k, v in llm_blk["lights"].items() if not is_crypto_symbol(str(k))
            }
        status_data = cleaned_status

    raw_cash = 0.0
    if isinstance(status_data, dict) and isinstance(status_data.get("cash"), (int, float)):
        raw_cash = float(status_data["cash"])
    elif isinstance(paper_ledger, dict) and isinstance(paper_ledger.get("cash"), (int, float)):
        raw_cash = float(paper_ledger["cash"])
    margin_borrowed_usd = round(max(0.0, -raw_cash), 2)

    raw_turbo = status_data.get("calm_bull_turbo") if isinstance(status_data, dict) else None
    ledger_interest = (
        float(paper_ledger["margin_interest_paid"])
        if (isinstance(paper_ledger, dict) and isinstance(paper_ledger.get("margin_interest_paid"), (int, float)))
        else None
    )
    turbo_interest = (
        float(raw_turbo["margin_interest_paid"])
        if (isinstance(raw_turbo, dict) and isinstance(raw_turbo.get("margin_interest_paid"), (int, float)))
        else None
    )
    margin_interest_paid = round(
        ledger_interest if ledger_interest is not None else (turbo_interest if turbo_interest is not None else 0.0),
        2,
    )

    calm_bull_turbo: dict | None = None
    if isinstance(raw_turbo, dict):
        calm_bull_turbo = dict(raw_turbo)
        calm_bull_turbo["margin_borrowed_usd"] = round(
            float(calm_bull_turbo.get("margin_borrowed_usd", margin_borrowed_usd)), 2
        )
        calm_bull_turbo["margin_interest_paid"] = round(
            float(calm_bull_turbo.get("margin_interest_paid", margin_interest_paid)), 2
        )

    experimental_v45 = _resolve_experimental_v45(
        status_data,
        status_path=eff_status_path,
        paper_ledger_path=eff_paper_ledger_path,
        alpha_state_path=eff_alpha_state_path,
        genome_path=eff_genome_path,
    )

    eff_options_dir = Path(options_snapshots_dir or OPTIONS_SNAPSHOTS_DIR)
    curves = _build_curves_payload(
        paper_ledger=paper_ledger,
        status_data=status_data,
        status_path=eff_status_path,
        paper_ledger_path=eff_paper_ledger_path,
        options_dir=eff_options_dir,
        genome_path=eff_genome_path,
    )

    from quant_system.risk_radar import radar_path_for_venue

    eff_radar_path = (
        Path(risk_radar_path)
        if risk_radar_path is not None
        else radar_path_for_venue(rt_cfg.venue)
    )
    raw_radar = _read_json(eff_radar_path)
    if risk_radar_path is None and isinstance(raw_radar, dict):
        r_venue = str(raw_radar.get("venue") or "schwab").strip().lower()
        if r_venue != rt_cfg.venue:
            raw_radar = None

    return {
        "paper_progress": paper_progress(
            logs_dir=eff_logs_dir,
            ledger_path=eff_paper_ledger_path,
        ),
        "system": _system_info(runtime_config_path=runtime_config_path, secrets_path=secrets_path),
        "status": status_data,
        "paper_ledger": paper_ledger,
        "live_ledger": _read_json(eff_live_ledger_path),
        "paper_validation": _read_json(Path(validation_path or PAPER_VALIDATION_PATH)),
        "kill_switch": is_kill_switch_active(kill_switch_path or KILL_SWITCH_PATH),
        "events": journal.recent_events(limit=50),
        "risk_radar": raw_radar,
        "h19_watchlist": _read_json(Path(h19_watchlist_path or H19_WATCHLIST_PATH)),
        "options_snapshots": _latest_options_summary(eff_options_dir),
        "evolution_report": _read_json(Path(evolution_report_path or EVOLUTION_REPORT_PATH)),
        "calm_bull_turbo": calm_bull_turbo,
        "experimental_v45": experimental_v45,
        "curves": curves,
        "margin_borrowed_usd": margin_borrowed_usd,
        "margin_interest_paid": margin_interest_paid,
        "symbol_names": SYMBOL_NAMES_CN,
    }


def is_valid_origin(origin_header: str, expected_port: int) -> bool:
    if not origin_header:
        return False
    parsed = urlparse(origin_header.strip())
    return (
        parsed.scheme == "http"
        and parsed.hostname in {"127.0.0.1", "localhost"}
        and parsed.port == expected_port
    )


def is_valid_host(host_header: str, expected_port: int) -> bool:
    """严格校验 Host 请求头仅允许本机回环地址，彻底阻断 DNS Rebinding 攻击。"""
    raw = str(host_header or "").strip().lower()
    if not raw:
        return False
    allowed = {
        "127.0.0.1",
        "localhost",
        f"127.0.0.1:{expected_port}",
        f"localhost:{expected_port}",
    }
    return raw in allowed


class DashboardServer(ThreadingHTTPServer):
    """带独立 CSRF Token、Host 校验与路径配置的可测试看板与设置服务器。"""

    # Windows 下 SO_REUSEADDR 允许多个进程同时绑定 127.0.0.1:8770 抢答请求，仅在非 Windows 启用
    allow_reuse_address = os.name != "nt"

    def __init__(
        self,
        server_address: tuple[str, int],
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
        radar_refresher=None,
        llm_tester=None,
        venue_tester=None,
        webhook_tester=None,
    ) -> None:
        self.csrf_token = secrets.token_urlsafe(24)
        self.status_path = Path(status_path) if status_path is not None else None
        self.paper_ledger_path = Path(paper_ledger_path) if paper_ledger_path is not None else None
        self.live_ledger_path = Path(live_ledger_path) if live_ledger_path is not None else None
        self.validation_path = Path(validation_path or PAPER_VALIDATION_PATH)
        self.kill_switch_path = Path(kill_switch_path or KILL_SWITCH_PATH)
        self.logs_dir = Path(logs_dir) if logs_dir is not None else None
        # 保留 None 以便按当前激活渠道动态路由到 risk_radar_{venue}.json（仅在显式覆盖路径时固定）
        self.risk_radar_path = Path(risk_radar_path) if risk_radar_path is not None else None
        self.h19_watchlist_path = Path(h19_watchlist_path or H19_WATCHLIST_PATH)
        self.options_snapshots_dir = Path(options_snapshots_dir or OPTIONS_SNAPSHOTS_DIR)
        self.evolution_report_path = Path(evolution_report_path or EVOLUTION_REPORT_PATH)
        self.alpha_state_path = Path(alpha_state_path) if alpha_state_path is not None else None
        self.genome_path = Path(genome_path) if genome_path is not None else None
        self.runtime_config_path = Path(runtime_config_path) if runtime_config_path is not None else None
        self.secrets_path = Path(secrets_path) if secrets_path is not None else None
        self.radar_refresher = radar_refresher
        self.llm_tester = llm_tester
        self.venue_tester = venue_tester
        self.webhook_tester = webhook_tester
        super().__init__(server_address, _Handler)

    def resolved_risk_radar_path(self) -> Path:
        """解析当前激活渠道对应的风控雷达文件路径；若构造时显式指定则优先使用。"""
        if self.risk_radar_path is not None:
            return self.risk_radar_path
        from quant_system.risk_radar import radar_path_for_venue

        cur_cfg = load_runtime_config(self.runtime_config_path)
        return radar_path_for_venue(cur_cfg.venue)


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return

    def _send_json(self, payload: dict, status: int = 200) -> None:
        safe_payload = _sanitize_json_value(payload)
        body = json.dumps(safe_payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _send_html(self, html: str) -> None:
        body = html.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)
        self.close_connection = True

    def _send_svg(self, svg_bytes: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(svg_bytes)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(svg_bytes)
        self.close_connection = True

    def _read_json_body(self, max_bytes: int = 32768) -> tuple[dict | None, str | None]:
        """受限读取并解析 POST JSON 请求体，同时排空残留字节保护 HTTP/1.1 连接。"""
        raw_len = self.headers.get("Content-Length")
        if not raw_len:
            return {}, None
        try:
            length = int(raw_len)
        except ValueError:
            return None, "无效的 Content-Length"
        if length < 0:
            return None, "无效的 Content-Length"
        if length == 0:
            return {}, None
        if length > max_bytes:
            return None, f"请求体超过上限 ({max_bytes} bytes)"
        raw = self.rfile.read(length)
        text = raw.decode("utf-8", errors="replace").strip()
        if not text:
            return {}, None
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return None, "请求体不是合法的 JSON 对象"
        if not isinstance(parsed, dict):
            return None, "请求体必须是 JSON 对象"
        return parsed, None

    def do_GET(self) -> None:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        if not is_valid_host(self.headers.get("Host", ""), srv.server_port):
            self._send_json({"error": "Host 校验失败：仅允许本机 127.0.0.1 / localhost 访问"}, 403)
            return

        path = urlparse(self.path).path
        if path in {"/", "/index.html"}:
            html = HTML_PATH.read_text(encoding="utf-8").replace("__AIQ_CSRF_TOKEN__", srv.csrf_token)
            self._send_html(html)
            return
        if path in {"/logo.svg", "/favicon.ico"}:
            if LOGO_PATH.is_file():
                self._send_svg(LOGO_PATH.read_bytes())
            else:
                self._send_json({"error": "未找到图标资源"}, 404)
            return
        if path in {"/api/status", "/api/state"}:
            try:
                payload = build_status_payload(
                    status_path=srv.status_path,
                    paper_ledger_path=srv.paper_ledger_path,
                    live_ledger_path=srv.live_ledger_path,
                    validation_path=srv.validation_path,
                    kill_switch_path=srv.kill_switch_path,
                    logs_dir=srv.logs_dir,
                    risk_radar_path=srv.risk_radar_path,
                    h19_watchlist_path=srv.h19_watchlist_path,
                    options_snapshots_dir=srv.options_snapshots_dir,
                    evolution_report_path=srv.evolution_report_path,
                    alpha_state_path=srv.alpha_state_path,
                    genome_path=srv.genome_path,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json(payload, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"error": sanitize_text(f"读取状态异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/settings":
            try:
                snap = build_settings_snapshot(
                    config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json(snap, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"error": sanitize_text(f"读取设置异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/strategies":
            self._send_json({"strategies": build_strategy_catalog()}, 200)
            return
        if path == "/api/lab/overview":
            try:
                qs = parse_qs(urlparse(self.path).query)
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
                self._send_json(overview, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"实验舱读取异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/lab/gex":
            try:
                qs = parse_qs(urlparse(self.path).query)
                sym = (qs.get("symbol") or ["SPY"])[0]
                gex_data = run_lab_gex_request(sym, options_snapshots_dir=srv.options_snapshots_dir)
                self._send_json({"ok": True, "gex": gex_data}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"GEX 计算异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/lab/overfit":
            try:
                qs = parse_qs(urlparse(self.path).query)
                force_flag = str((qs.get("refresh") or ["0"])[0]).strip().lower() in {"1", "true", "yes"}
                overfit_data = run_lab_overfit_request(
                    force_run=force_flag,
                    runtime_config_path=srv.runtime_config_path,
                    h19_watchlist_path=srv.h19_watchlist_path,
                )
                self._send_json({"ok": True, "overfit": overfit_data}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"抗过拟合审计读取异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/crypto/omni":
            try:
                from quant_system.crypto_derivs.futures_paper_broker import load_futures_paper_ledger
                from quant_system.paths import (
                    crypto_alpha_state_path,
                    crypto_attribution_path,
                    crypto_futures_paper_path,
                    crypto_leverage_audit_path,
                    crypto_scan_path,
                )
                from quant_system.prism_core.alpha_x.execution_fsm import (
                    build_attribution_report,
                    load_alpha_x_state,
                )
                from quant_system.prism_core.exchanges.registry import get_exchange_profile

                qs = parse_qs(urlparse(self.path).query)
                rt_cfg = load_runtime_config(srv.runtime_config_path)
                req_venue = str((qs.get("venue") or [""])[0] or rt_cfg.venue or "binance").strip().lower()
                if req_venue not in {"binance", "bybit", "okx"}:
                    req_venue = "binance"
                ex_prof = get_exchange_profile(req_venue)
                req_pool = str((qs.get("pool") or [""])[0] or rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
                if req_pool == "tradfi_perps" and not ex_prof.supports_tradfi_perps:
                    req_pool = "crypto_major"
                if req_pool == "binance_alpha" and not ex_prof.supports_alpha_pool:
                    req_pool = "crypto_major"

                scan_p = crypto_scan_path(req_venue, req_pool)
                scan_data = _read_json(scan_p)
                if scan_data is None and req_venue == "binance" and req_pool == "crypto_major":
                    # 仅对 binance 温和兼容老路径且校验 venue 一致
                    legacy_scan = _read_json(CRYPTO_OMNI_SCAN_PATH)
                    if isinstance(legacy_scan, dict) and str(legacy_scan.get("venue") or "").lower() == "binance":
                        scan_data = legacy_scan

                audit_data = _read_json(crypto_leverage_audit_path(req_venue)) or _read_json(LEVERAGE_AUDIT_PATH)
                f_ledger = load_futures_paper_ledger(
                    path=crypto_futures_paper_path(req_venue),
                    initial_capital=rt_cfg.crypto_paper_capital_usd,
                )
                ax_state = load_alpha_x_state(
                    req_venue,
                    state_path=crypto_alpha_state_path(req_venue),
                    initial_capital_usd=rt_cfg.crypto_paper_capital_usd,
                    risk_profile=rt_cfg.crypto_risk_profile,
                )
                ax_attr = _read_json(crypto_attribution_path(req_venue)) or build_attribution_report(ax_state)
                ws_status: dict[str, Any] = {"venue": req_venue, "connected": False, "fresh_symbols": 0, "avg_latency_ms": None}
                ws_ticks: dict[str, Any] = {}
                if rt_cfg.crypto_ws_fast_mode:
                    try:
                        from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

                        in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
                        feed = get_realtime_feed(req_venue, auto_start=(not in_pytest))
                        if feed is not None:
                            ws_status = feed.status()
                            ws_ticks = feed.all_snapshots()
                    except Exception:  # noqa: BLE001
                        pass

                self._send_json({
                    "ok": True,
                    "venue": req_venue,
                    "exchange_profile": ex_prof.to_dict(),
                    "config": {
                        "active_domain": rt_cfg.active_domain,
                        "workspace_partition": rt_cfg.workspace_partition,
                        "venue": req_venue,
                        "execution_mode": rt_cfg.execution_mode,
                        "live_auto_trade_enabled": rt_cfg.live_auto_trade_enabled,
                        "crypto_ws_fast_mode": rt_cfg.crypto_ws_fast_mode,
                        "crypto_sub_tab": rt_cfg.crypto_sub_tab,
                        "crypto_exec_mode": rt_cfg.crypto_exec_mode,
                        "crypto_scan_pool": req_pool,
                        "crypto_risk_profile": rt_cfg.crypto_risk_profile,
                        "crypto_paper_capital_usd": rt_cfg.crypto_paper_capital_usd,
                        "crypto_maker_only_entry": rt_cfg.crypto_maker_only_entry,
                        "crypto_breakeven_r": rt_cfg.crypto_breakeven_r,
                        "crypto_trailing_atr_mult": rt_cfg.crypto_trailing_atr_mult,
                        "crypto_live_max_dd_stop_pct": rt_cfg.crypto_live_max_dd_stop_pct,
                        "futures_leverage": rt_cfg.futures_leverage,
                        "futures_allow_high_leverage_sandbox": rt_cfg.futures_allow_high_leverage_sandbox,
                        "futures_margin_mode": rt_cfg.futures_margin_mode,
                        "futures_max_risk_per_trade_pct": rt_cfg.futures_max_risk_per_trade_pct,
                        "futures_live_capital_cap_usd": rt_cfg.futures_live_capital_cap_usd,
                    },
                    "scan": scan_data,
                    "futures_ledger": f_ledger,
                    "alpha_x": ax_state,
                    "attribution": ax_attr,
                    "leverage_audit": audit_data,
                    "ws_realtime": {"status": ws_status, "ticks": ws_ticks},
                }, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"读取加密衍生品状态异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/crypto/attribution":
            try:
                from quant_system.paths import crypto_alpha_state_path, crypto_attribution_path
                from quant_system.prism_core.alpha_x.execution_fsm import build_attribution_report, load_alpha_x_state

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                vid = rt_cfg.venue if rt_cfg.venue in {"binance", "bybit", "okx"} else "binance"
                st = load_alpha_x_state(
                    vid,
                    state_path=crypto_alpha_state_path(vid),
                    initial_capital_usd=rt_cfg.crypto_paper_capital_usd,
                    risk_profile=rt_cfg.crypto_risk_profile,
                )
                att = _read_json(crypto_attribution_path(vid)) or build_attribution_report(st)
                self._send_json({"ok": True, "venue": vid, "alpha_x": st, "attribution": att}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"读取归因诊断异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/crypto/ws-status":
            try:
                from quant_system.prism_core.realtime.ws_stream import get_realtime_feed

                qs = parse_qs(urlparse(self.path).query)
                rt_cfg = load_runtime_config(srv.runtime_config_path)
                vid = str((qs.get("venue") or [""])[0] or rt_cfg.venue or "binance").strip().lower()
                if vid not in {"binance", "bybit", "okx"}:
                    vid = "binance"
                in_pytest = bool(os.environ.get("PYTEST_CURRENT_TEST"))
                feed = get_realtime_feed(vid, auto_start=(rt_cfg.crypto_ws_fast_mode and not in_pytest))
                self._send_json({
                    "ok": True,
                    "venue": vid,
                    "status": feed.status() if feed is not None else {"connected": False},
                    "ticks": feed.all_snapshots() if feed is not None else {},
                }, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"读取实时流异常：{type(err).__name__}: {err}")}, 500)
            return
        if path == "/api/prediction/overview":
            try:
                from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                p_scan = _read_json(PREDICTION_SCAN_PATH)
                p_ledger = load_prediction_paper_ledger(initial_capital=rt_cfg.prediction_paper_capital_usd)
                self._send_json({
                    "ok": True,
                    "config": {
                        "prediction_paper_capital_usd": rt_cfg.prediction_paper_capital_usd,
                        "prediction_min_edge_pct": rt_cfg.prediction_min_edge_pct,
                        "prediction_kelly_fraction": rt_cfg.prediction_kelly_fraction,
                        "prediction_horizon": rt_cfg.prediction_horizon,
                    },
                    "scan": p_scan,
                    "ledger": p_ledger,
                }, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"读取预测交易状态异常：{type(err).__name__}: {err}")}, 500)
            return
        self._send_json({"error": "未找到接口"}, 404)

    def do_POST(self) -> None:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        body, body_err = self._read_json_body()

        if not is_valid_host(self.headers.get("Host", ""), srv.server_port):
            self._send_json({"error": "Host 校验失败：仅允许本机 127.0.0.1 / localhost 访问"}, 403)
            return

        path = urlparse(self.path).path
        allowed_post_paths = {
            "/api/kill",
            "/api/resume",
            "/api/refresh-radar",
            "/api/settings",
            "/api/execution-mode",
            "/api/test-llm",
            "/api/test-venue",
            "/api/test-webhook",
            "/api/lab/stress",
            "/api/lab/debate",
            "/api/lab/overfit",
            "/api/crypto/scan",
            "/api/crypto/paper-step",
            "/api/crypto/alpha-x/step",
            "/api/crypto/leverage-audit",
            "/api/prediction/scan",
            "/api/prediction/paper-bet",
        }
        if path not in allowed_post_paths:
            self._send_json({"error": "未找到接口"}, 404)
            return

        origin = self.headers.get("Origin", "")
        if not is_valid_origin(origin, srv.server_port):
            self._send_json({"error": "Origin 校验失败：仅允许本机看板同端口请求"}, 403)
            return

        token = self.headers.get("X-AIQ-Token", "")
        if not token or not secrets.compare_digest(token, srv.csrf_token):
            self._send_json({"error": "安全令牌缺失或无效"}, 403)
            return

        if body_err is not None or body is None:
            self._send_json({"ok": False, "error": body_err or "请求体无效"}, 400)
            return

        if path == "/api/kill":
            enable_kill_switch("网页看板手动触发紧急停止", path=srv.kill_switch_path)
            try:
                from quant_system.runtime_config import save_runtime_config

                cur_k = load_runtime_config(srv.runtime_config_path)
                if cur_k.execution_mode == "live" or cur_k.live_auto_trade_enabled:
                    cur_k.execution_mode = "paper"
                    cur_k.live_auto_trade_enabled = False
                    save_runtime_config(cur_k, srv.runtime_config_path)
            except Exception:  # noqa: BLE001
                pass
            self._send_json({"ok": True, "kill_switch": True, "execution_mode": "paper"}, 200)
            return
        if path == "/api/resume":
            disable_kill_switch(path=srv.kill_switch_path)
            self._send_json({"ok": True, "kill_switch": False}, 200)
            return

        if path == "/api/execution-mode":
            try:
                from quant_system.runtime_config import save_runtime_config

                req_mode = str(body.get("mode") or "paper").strip().lower()
                cur_cfg = load_runtime_config(srv.runtime_config_path)
                if req_mode == "paper":
                    cur_cfg.execution_mode = "paper"
                    cur_cfg.live_auto_trade_enabled = False
                    save_runtime_config(cur_cfg, srv.runtime_config_path)
                    self._send_json({
                        "ok": True,
                        "execution_mode": "paper",
                        "live_auto_trade_enabled": False,
                        "message": "已安全切换回模拟盘模式（虚拟资金，绝不触碰真实账户）。",
                    }, 200)
                    return
                if req_mode != "live":
                    self._send_json({"ok": False, "error": "仅支持切换至 paper 或 live 模式"}, 400)
                    return

                # 双保险校验 1：急停处于激活态时拒绝开启实盘
                if is_kill_switch_active(srv.kill_switch_path):
                    self._send_json({"ok": False, "error": "紧急停止开关 (KILL) 处于激活状态，请先点击「恢复」再开启实盘。"}, 400)
                    return
                # 双保险校验 2：必须勾选风险声明并手动输入确认短语
                if not bool(body.get("acknowledge_risk")):
                    self._send_json({"ok": False, "error": "请先勾选实盘资金风险确认声明。"}, 400)
                    return
                phrase = str(body.get("confirm_phrase") or "").strip()
                if phrase not in {"确认实盘", "確認實盤"} and phrase.upper() != "CONFIRM LIVE":
                    self._send_json({"ok": False, "error": "确认短语不匹配：请输入「确认实盘」或「CONFIRM LIVE」以解锁实盘自动下单。"}, 400)
                    return
                # 双保险校验 3：当前激活渠道必须已具备真实 API 凭据
                sys_snap = _system_info(runtime_config_path=srv.runtime_config_path, secrets_path=srv.secrets_path)
                if not sys_snap.get("live_credentials_ready"):
                    self._send_json(
                        {"ok": False, "error": f"当前渠道 ({cur_cfg.venue.upper()}) 尚未配置可用的实盘 API 密钥/授权，请先前往「操作台设置 → 交易渠道与向导」完成授权。"},
                        400,
                    )
                    return

                # 写入实盘安全上限与授权开关
                if body.get("live_capital_cap_usd") is not None:
                    cap_v = float(body.get("live_capital_cap_usd"))
                    if cur_cfg.active_domain == "crypto":
                        cur_cfg.futures_live_capital_cap_usd = round(min(50_000.0, max(20.0, cap_v)), 2)
                    else:
                        cur_cfg.live_tradfi_capital_cap_usd = round(min(100_000.0, max(50.0, cap_v)), 2)
                if "unlock_all_strategies" in body:
                    cur_cfg.live_unlock_all_strategies = bool(body.get("unlock_all_strategies"))
                cur_cfg.execution_mode = "live"
                cur_cfg.live_auto_trade_enabled = True
                save_runtime_config(cur_cfg, srv.runtime_config_path)
                eff_cap = cur_cfg.futures_live_capital_cap_usd if cur_cfg.active_domain == "crypto" else cur_cfg.live_tradfi_capital_cap_usd
                self._send_json({
                    "ok": True,
                    "execution_mode": "live",
                    "live_auto_trade_enabled": True,
                    "live_capital_cap_usd": eff_cap,
                    "live_unlock_all_strategies": cur_cfg.live_unlock_all_strategies,
                    "message": f"实盘自动下单已解锁（渠道 {cur_cfg.venue.upper()} · 资金硬上限 ${eff_cap:,.2f} · 随时可点 KILL 熔断）。",
                }, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"切换执行模式失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/settings":
            try:
                snap = apply_settings_update(
                    body,
                    config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json({"ok": True, "settings": snap}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"保存配置失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/test-llm":
            try:
                merged = load_runtime_config(srv.runtime_config_path).to_dict()
                cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
                for k in ("llm_provider", "llm_model", "llm_base_url", "llm_enabled", "llm_cost_cap_usd"):
                    if k in cfg_in:
                        merged[k] = cfg_in[k]
                if "llm_provider" in cfg_in and not str(cfg_in.get("llm_model") or "").strip():
                    merged["llm_model"] = ""
                tmp_cfg = UserRuntimeConfig.from_dict(merged)
                key_override = str(body.get("api_key") or "").strip() or None
                if srv.llm_tester is not None:
                    res = srv.llm_tester(tmp_cfg, api_key_override=key_override)
                else:
                    res = test_llm_connection(
                        tmp_cfg,
                        api_key_override=key_override,
                        secrets_path=srv.secrets_path,
                    )
                self._send_json(res, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "message": sanitize_text(f"测试模型连接异常：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/test-venue":
            try:
                merged = load_runtime_config(srv.runtime_config_path).to_dict()
                cfg_in = body.get("config") if isinstance(body.get("config"), dict) else body
                for k in ("venue", "ibkr_gateway_url", "ibkr_verify_ssl", "venue_base_url"):
                    if k in cfg_in:
                        merged[k] = cfg_in[k]
                venue_id = str(body.get("venue") or cfg_in.get("venue") or merged.get("venue") or "schwab").strip().lower()
                merged["venue"] = venue_id
                tmp_cfg = UserRuntimeConfig.from_dict(merged)

                extra_kwargs: dict[str, str] = {}
                sec_in = body.get("secrets")
                if isinstance(sec_in, dict):
                    prefix = f"{venue_id}_"
                    if sec_in.get(f"{prefix}api_key"):
                        extra_kwargs["api_key"] = str(sec_in[f"{prefix}api_key"]).strip()
                    if sec_in.get(f"{prefix}api_secret"):
                        extra_kwargs["api_secret"] = str(sec_in[f"{prefix}api_secret"]).strip()
                    if sec_in.get(f"{prefix}api_passphrase"):
                        extra_kwargs["passphrase"] = str(sec_in[f"{prefix}api_passphrase"]).strip()
                    if venue_id == "ibkr" and sec_in.get("ibkr_account_id"):
                        extra_kwargs["account_id"] = str(sec_in["ibkr_account_id"]).strip()

                if srv.venue_tester is not None:
                    res = srv.venue_tester(venue_id, tmp_cfg, **extra_kwargs)
                else:
                    res = test_venue_connection(
                        venue_id,
                        tmp_cfg,
                        secrets_path=srv.secrets_path,
                        **extra_kwargs,
                    )
                self._send_json(res, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "message": sanitize_text(f"测试渠道连接异常：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/test-webhook":
            try:
                from quant_system.secrets_store import get_secret
                import urllib.request

                raw_url = str(body.get("webhook_url") or "").strip()
                if not raw_url:
                    raw_url = get_secret("alert_webhook_url", env_var="PRISMQUANT_WEBHOOK_URL", path=srv.secrets_path)
                if not raw_url or not (raw_url.startswith("https://") or raw_url.startswith("http://")):
                    self._send_json({"ok": False, "message": "未配置合法的 Webhook URL（需以 https:// 或 http:// 开头）"}, 200)
                    return
                if srv.webhook_tester is not None:
                    res = srv.webhook_tester(raw_url)
                else:
                    msg_payload = json.dumps({
                        "text": "PrismQuant V0.9.0 Preview · Webhook 告警通道连通性测试成功",
                        "content": "PrismQuant V0.9.0 Preview · Webhook 告警通道连通性测试成功",
                        "msg_type": "text",
                    }).encode("utf-8")
                    from quant_system.venues.base import open_url_live

                    req = urllib.request.Request(
                        raw_url,
                        data=msg_payload,
                        headers={"Content-Type": "application/json", "User-Agent": "PrismQuant/0.9.0-preview"},
                        method="POST",
                    )
                    with open_url_live(req, timeout=8.0) as resp:
                        code = getattr(resp, "status", 200)
                    res = {"ok": 200 <= int(code) < 300, "message": f"Webhook 推送测试成功 (HTTP {code})"}
                self._send_json(res, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "message": sanitize_text(f"Webhook 测试失败：{type(err).__name__}: {err}")}, 200)
            return

        if path == "/api/lab/stress":
            try:
                stress_res = run_lab_stress_request(
                    body,
                    runtime_config_path=srv.runtime_config_path,
                    paper_ledger_path=srv.paper_ledger_path or PAPER_LEDGER_PATH,
                    risk_radar_path=srv.resolved_risk_radar_path(),
                )
                self._send_json({"ok": True, "stress": stress_res}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"压力沙盒计算失败：{type(err).__name__}: {err}")}, 500)
            return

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
                self._send_json({"ok": True, "debate": debate_res}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"红蓝投委会运行失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/lab/overfit":
            try:
                force_flag = bool(body.get("force_run", False))
                overfit_res = run_lab_overfit_request(
                    force_run=force_flag,
                    runtime_config_path=srv.runtime_config_path,
                    h19_watchlist_path=srv.h19_watchlist_path,
                )
                self._send_json({"ok": True, "overfit": overfit_res}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"抗过拟合审计计算失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/crypto/scan":
            try:
                from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                vid = str(body.get("venue") or rt_cfg.venue or "binance").strip().lower()
                if vid not in {"binance", "bybit", "okx"}:
                    vid = "binance"
                pool_mode = str(body.get("pool_mode") or rt_cfg.crypto_scan_pool or "crypto_major").strip().lower()
                use_llm = bool(body.get("use_llm", False))
                limit = int(body.get("limit") or 12)
                res = scan_crypto_omni_matrix(
                    venue=vid,
                    pool_mode=pool_mode,
                    use_llm=use_llm,
                    limit=limit,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json({"ok": True, "scan": res}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"衍生品扫描失败：{type(err).__name__}: {err}")}, 500)
            return

        if path in {"/api/crypto/paper-step", "/api/crypto/alpha-x/step"}:
            try:
                from quant_system.paths import crypto_alpha_state_path, crypto_attribution_path
                from quant_system.prism_core.alpha_x.crypto_runner import run_alpha_x_cycle
                from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM, build_attribution_report

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                vid = str(body.get("venue") or rt_cfg.venue or "binance").strip().lower()
                if vid not in {"binance", "bybit", "okx"}:
                    vid = "binance"
                action = str(body.get("action") or "step").strip().lower()
                raw_cap = body.get("capital_usd")
                cap = round(min(1_000_000.0, max(20.0, float(raw_cap))), 2) if raw_cap is not None and str(raw_cap).strip() != "" else float(rt_cfg.crypto_paper_capital_usd)
                prof = str(body.get("risk_profile") or rt_cfg.crypto_risk_profile).strip().lower()
                if prof not in {"standard", "micro_challenge"}:
                    prof = rt_cfg.crypto_risk_profile
                if action == "reset":
                    if raw_cap is not None and str(raw_cap).strip() != "":
                        from quant_system.runtime_config import save_runtime_config

                        rt_cfg.crypto_paper_capital_usd = cap
                        if body.get("risk_profile") in {"standard", "micro_challenge"}:
                            rt_cfg.crypto_risk_profile = prof
                        save_runtime_config(rt_cfg, srv.runtime_config_path)
                    fsm = ConvexityExecutionFSM(
                        vid,
                        state_path=crypto_alpha_state_path(vid),
                        attribution_path=crypto_attribution_path(vid),
                        initial_capital_usd=cap,
                        risk_profile=prof,
                    )
                    st = fsm.reset(initial_capital_usd=cap, risk_profile=prof)
                    self._send_json({
                        "ok": True,
                        "venue": vid,
                        "capital_usd": cap,
                        "state": st,
                        "attribution": build_attribution_report(st),
                        "opened": [],
                        "step_events": [],
                    }, 200)
                    return
                res = run_alpha_x_cycle(
                    venue_id=vid,
                    capital_usd=cap,
                    risk_profile=prof,
                    leverage_override=int(body.get("leverage") or rt_cfg.futures_leverage),
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json(res, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"Alpha-X 执行周期失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/crypto/leverage-audit":
            try:
                from quant_system.experimental.leverage_ruin_audit import run_leverage_ruin_audit
                from quant_system.paths import crypto_leverage_audit_path

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                vid = rt_cfg.venue if rt_cfg.venue in {"binance", "bybit", "okx"} else "binance"
                sym = str(body.get("symbol") or "BTCUSDT").strip().upper()
                res = run_leverage_ruin_audit(symbol=sym, save_path=crypto_leverage_audit_path(vid))
                self._send_json({"ok": True, "audit": res}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"杠杆压力测试失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/prediction/scan":
            try:
                from quant_system.prediction.superforecaster import scan_prediction_opportunities
                from quant_system.runtime_config import save_runtime_config

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                use_llm = bool(body.get("use_llm", False))
                limit = int(body.get("limit") or 12)
                horizon = str(body.get("horizon") or rt_cfg.prediction_horizon or "near_60d").strip().lower()
                if horizon not in {"near_60d", "all"}:
                    horizon = "near_60d"
                if horizon != rt_cfg.prediction_horizon:
                    rt_cfg.prediction_horizon = horizon
                    save_runtime_config(rt_cfg, srv.runtime_config_path)
                res = scan_prediction_opportunities(
                    limit=limit,
                    use_llm=use_llm,
                    horizon=horizon,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
                self._send_json({"ok": True, "scan": res}, 200)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"预测市场扫描失败：{type(err).__name__}: {err}")}, 500)
            return

        if path == "/api/prediction/paper-bet":
            try:
                from quant_system.prediction.prediction_ledger import PredictionPaperLedger

                rt_cfg = load_runtime_config(srv.runtime_config_path)
                ledger = PredictionPaperLedger(initial_capital=rt_cfg.prediction_paper_capital_usd)
                scan_doc = _read_json(PREDICTION_SCAN_PATH) or {}
                target_id = str(body.get("market_id") or "").strip()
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
                    self._send_json({"ok": False, "error": "未找到满足 Edge 阈值的预测机会（请先扫描 Polymarket 盘口）"}, 400)
                    return
                side = str(row.get("action") or "BET_YES")
                if side == "PASS":
                    side = "BET_YES" if float(row.get("calibrated_prob_yes") or 0.5) >= float(row.get("market_prob_yes") or 0.5) else "BET_NO"
                cal_side = float(row.get("calibrated_prob_yes") or 0.5) if side == "BET_YES" else float(row.get("calibrated_prob_no") or 0.5)
                stake = float(body.get("stake_usd") or row.get("suggested_stake_usd") or 25.0)
                entry_p = float(row.get("market_prob_yes") or 0.5) if side == "BET_YES" else float(row.get("market_prob_no") or 0.5)
                out = ledger.place_paper_bet(
                    market_id=str(row.get("market_id")),
                    question=str(row.get("question") or ""),
                    side=side,
                    entry_prob=entry_p,
                    calibrated_prob_side=cal_side,
                    stake_usd=stake,
                )
                self._send_json(out, 200 if out.get("ok") else 400)
            except Exception as err:  # noqa: BLE001
                self._send_json({"ok": False, "error": sanitize_text(f"预测模拟建仓失败：{type(err).__name__}: {err}")}, 500)
            return

        # /api/refresh-radar: 100% 只读刷新当前激活渠道的实盘持仓风控雷达（零下单、零 DeepSeek 费用）
        try:
            if srv.radar_refresher is not None:
                report = srv.radar_refresher()
            else:
                from quant_system.risk_radar import build_risk_radar_report

                cur_cfg = load_runtime_config(srv.runtime_config_path)
                target_radar_p = srv.resolved_risk_radar_path()
                report = build_risk_radar_report(
                    include_8k=True,
                    use_deepseek=False,
                    save_path=target_radar_p,
                    venue=cur_cfg.venue,
                    runtime_config_path=srv.runtime_config_path,
                    secrets_path=srv.secrets_path,
                )
            self._send_json({"ok": True, "risk_radar": report}, 200)
        except Exception as err:  # noqa: BLE001
            self._send_json({"ok": False, "error": sanitize_text(f"刷新风控雷达失败：{type(err).__name__}: {err}")}, 500)


def create_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, **kwargs) -> DashboardServer:
    if host not in {"127.0.0.1", "localhost"}:
        raise ValueError("安全限制：看板只允许绑定本机回环地址 127.0.0.1")
    return DashboardServer((host, port), **kwargs)


def serve(port: int = DEFAULT_PORT, *, open_browser: bool = False) -> int:
    try:
        server = create_server(DEFAULT_HOST, port)
    except OSError as err:
        print(
            f"启动失败：本机端口 {port} 已被另一个 PrismQuant 看板进程占用（{err}）。"
            "请先关闭旧的看板终端窗口后再重新启动。",
            flush=True,
        )
        return 1
    url = f"http://{DEFAULT_HOST}:{server.server_port}/"
    print(f"PrismQuant V0.9.0 Preview 看板与操作台已启动：{url}", flush=True)
    # 若本机已授权嘉信理财，后台静默预热 OAuth 客户端与跨太平洋 TLS 长连接，消除首次测试/交易冷启动
    try:
        from quant_system.broker import schwab_oauth

        schwab_oauth.warmup_client_async()
    except Exception:  # noqa: BLE001
        pass
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("看板已停止。", flush=True)
    finally:
        server.server_close()
    return 0
