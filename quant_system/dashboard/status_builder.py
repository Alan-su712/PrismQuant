"""看板状态快照、权益走势曲线与本地遥测组装器（零外网副作用、线程安全缓存）。"""

from __future__ import annotations

import json
import math
import socket
import threading
import time
import urllib.parse
from collections import OrderedDict
from copy import deepcopy
from pathlib import Path
from typing import Any

from quant_system.calendar import next_session_info
from quant_system.engine.evolution_report import compute_portfolio_risk_metrics
from quant_system.engine.journal import Journal
from quant_system.engine.paper_validation import paper_progress
from quant_system.engine.runner import is_kill_switch_active
from quant_system.paths import (
    EVOLUTION_REPORT_PATH,
    H19_WATCHLIST_PATH,
    KILL_SWITCH_PATH,
    LIVE_LEDGER_PATH,
    LLM_USAGE_PATH,
    LOGS_DIR,
    OPTIONS_SNAPSHOTS_DIR,
    PAPER_LEDGER_PATH,
    PAPER_VALIDATION_PATH,
    STATUS_PATH,
)
from quant_system.runtime_config import (
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    load_runtime_config,
)
from quant_system.secrets_store import (
    get_secret_masked,
    get_vault_for_secrets_path,
    has_secret,
)
from quant_system.symbol_names import SYMBOL_NAMES_CN

_CACHE_LOCK = threading.RLock()
_OPTIONS_SUMMARY_CACHE: OrderedDict[tuple, dict] = OrderedDict()
_SPY_SPOTS_CACHE: OrderedDict[tuple, dict[str, float]] = OrderedDict()
_JSON_FILE_CACHE: OrderedDict[Path, tuple[int, int, dict, int]] = OrderedDict()
_OLLAMA_PROBE_CACHE: OrderedDict[str, tuple[float, bool]] = OrderedDict()
_OLLAMA_PROBE_TTL_SEC = 3.0
_MAX_OPTIONS_SUMMARY_CACHE_ENTRIES = 64
_MAX_SPY_SPOTS_CACHE_ENTRIES = 64
_MAX_JSON_FILE_CACHE_ENTRIES = 64
_MAX_OLLAMA_PROBE_CACHE_ENTRIES = 64


def _lru_get_locked(cache: OrderedDict, key: Any) -> Any:
    val = cache.get(key)
    if val is not None:
        cache.move_to_end(key)
    return val


def _lru_set_locked(cache: OrderedDict, key: Any, value: Any, max_entries: int) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > max_entries:
        cache.popitem(last=False)


def _check_local_ollama_reachable(
    base_url: str,
    *,
    timeout: float = 0.06,
    use_cache: bool = True,
) -> bool | None:
    """纯本机 loopback TCP 端口探测（带短 TTL 缓存，绝不发外网请求、绝不阻塞 /api/status）。"""
    parsed = urllib.parse.urlparse(str(base_url or "http://127.0.0.1:11434/v1/chat/completions"))
    host = (parsed.hostname or "127.0.0.1").strip()
    if host.lower() not in {"127.0.0.1", "localhost", "::1"}:
        return None
    port = parsed.port or (443 if parsed.scheme == "https" else 11434)
    cache_key = f"{host.lower()}:{port}"
    now_mono = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            cached = _lru_get_locked(_OLLAMA_PROBE_CACHE, cache_key)
            if cached is not None and (now_mono - cached[0]) < _OLLAMA_PROBE_TTL_SEC:
                return cached[1]
    reachable = False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            reachable = True
    except OSError:
        reachable = False
    with _CACHE_LOCK:
        _lru_set_locked(_OLLAMA_PROBE_CACHE, cache_key, (now_mono, reachable), _MAX_OLLAMA_PROBE_CACHE_ENTRIES)
    return reachable


def _clean_llm_last_error(
    raw_error: object,
    *,
    llm_enabled: bool,
    llm_provider: str,
    llm_reachable: bool | None,
) -> str:
    """清洗并去重透给看板顶栏的 llm.last_error：关闭/切换 provider/本机恢复在线时自动屏蔽陈旧告警。"""
    if not llm_enabled:
        return ""
    text = str(raw_error or "").strip()
    if not text:
        return ""
    prov = str(llm_provider or "").strip().lower()
    known_providers = tuple(str(k).lower() for k in LLM_PROVIDER_PRESETS.keys())
    kept: list[str] = []
    seen: set[str] = set()
    for part in text.replace(";", "；").split("；"):
        clean = part.strip()
        if not clean:
            continue
        low = clean.lower()
        belongs_other = False
        for kp in known_providers:
            if kp != prov and (low.startswith(kp + " ") or low.startswith("部分批次失败：" + kp + " ")):
                belongs_other = True
                break
        if belongs_other:
            continue
        if prov == "ollama" and llm_reachable is True and (
            "网络连接失败" in clean or "本地服务未启动" in clean
        ):
            continue
        if clean not in seen:
            seen.add(clean)
            kept.append(clean)
    return "；".join(kept)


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


def _read_json(path: Path) -> dict | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _read_json_cached_ro(path: Path, *, fresh: bool = False) -> dict | None:
    """只读零拷贝 JSON 缓存（按 mtime_ns + size 失效），免除状态聚合路径上的重复 deepcopy 开销。"""
    started = time.perf_counter_ns()
    try:
        st = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    with _CACHE_LOCK:
        cached = _lru_get_locked(_JSON_FILE_CACHE, path)
        if not fresh and cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
            return cached[2]
    data = _read_json(path)
    with _CACHE_LOCK:
        current = _JSON_FILE_CACHE.get(path)
        if current is None or current[3] <= started:
            if data is not None:
                entry = (st.st_mtime_ns, st.st_size, data, started)
                _lru_set_locked(_JSON_FILE_CACHE, path, entry, _MAX_JSON_FILE_CACHE_ENTRIES)
            elif fresh:
                _JSON_FILE_CACHE.pop(path, None)
    return data


def _read_json_cached(path: Path) -> dict | None:
    """按 (mtime_ns, size) 线程安全缓存大 JSON 文件读取，避免 5 秒轮询重复解析与 Windows 写锁竞争。"""
    ro = _read_json_cached_ro(path)
    return deepcopy(ro) if ro is not None else None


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
        cached = _lru_get_locked(_OPTIONS_SUMMARY_CACHE, sig)
        if cached is not None:
            return {**cached, "symbols": [dict(r) for r in (cached.get("symbols") or [])]}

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
        _lru_set_locked(_OPTIONS_SUMMARY_CACHE, sig, deepcopy(summary), _MAX_OPTIONS_SUMMARY_CACHE_ENTRIES)
    return summary


def _with_venue_override(rt_cfg: Any, venue_override: str | None) -> Any:
    raw = str(venue_override or "").strip().lower()
    if not raw or raw not in VENUE_PRESETS:
        return rt_cfg
    if raw == str(getattr(rt_cfg, "venue", "") or "").strip().lower():
        return rt_cfg
    from dataclasses import replace as _dc_replace

    target_track = str(VENUE_PRESETS[raw].get("market_track") or "us_equity")
    return _dc_replace(rt_cfg, venue=raw, market_track=target_track)


def _system_info(
    *,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
    security_vault: Any = None,
    venue_override: str | None = None,
) -> dict:
    """纯本机检查，不联网、不花钱。"""
    try:
        from quant_system.broker import schwab_oauth

        schwab_ready = bool(schwab_oauth.ready())
        schwab_token_health = schwab_oauth.get_token_health()
    except Exception:  # noqa: BLE001
        schwab_ready = False
        schwab_token_health = {
            "configured": False,
            "status": "unconfigured",
            "hours_remaining": None,
            "expires_utc": "",
            "needs_reauth": False,
            "ttl_days": 7,
        }
    try:
        deepseek = bool(has_secret("deepseek_api_key", env_var="DEEPSEEK_API_KEY", path=secrets_path))
    except Exception:  # noqa: BLE001
        deepseek = False

    rt_cfg = _with_venue_override(load_runtime_config(runtime_config_path), venue_override)
    p_meta = LLM_PROVIDER_PRESETS.get(rt_cfg.llm_provider, LLM_PROVIDER_PRESETS["deepseek"])
    v_meta = VENUE_PRESETS.get(rt_cfg.venue, VENUE_PRESETS["schwab"])

    if not p_meta.get("requires_key", True):
        llm_configured = True
    else:
        try:
            st = get_secret_masked(
                str(p_meta.get("secret_name") or ""),
                env_var=str(p_meta.get("env_var") or "") or None,
                path=secrets_path,
            )
            llm_configured = bool(st.get("configured"))
        except Exception:  # noqa: BLE001
            llm_configured = deepseek

    llm_reachable: bool | None = None
    if rt_cfg.llm_enabled and rt_cfg.llm_provider == "ollama":
        llm_reachable = _check_local_ollama_reachable(rt_cfg.resolved_llm_base_url())

    vault = security_vault if security_vault is not None else get_vault_for_secrets_path(secrets_path)
    try:
        vault_status = vault.status()
    except Exception:  # noqa: BLE001
        vault_status = {
            "enrolled": False,
            "sealed": True,
            "emergency_locked": False,
            "failed_attempts": 0,
            "lockout_until": 0.0,
            "unsealed_until": 0.0,
            "recovery_key_hint": "",
            "security_questions": [],
            "masked_keys": {},
        }
    masked_idx = vault_status.get("masked_keys") or {}

    if rt_cfg.venue == "schwab":
        venue_ready = schwab_ready
        venue_secret_keys: tuple[str, ...] = ("schwab_client_id", "schwab_client_secret")
        live_credentials_ready = schwab_ready
    elif rt_cfg.venue == "ibkr":
        venue_ready = True
        venue_secret_keys = ("ibkr_account_id",)
        live_credentials_ready = True
    elif rt_cfg.venue == "binance":
        venue_ready = True
        venue_secret_keys = ("binance_api_key", "binance_api_secret")
        try:
            live_credentials_ready = bool(
                get_secret_masked("binance_api_key", env_var="BINANCE_API_KEY", path=secrets_path).get("configured")
                and get_secret_masked("binance_api_secret", env_var="BINANCE_API_SECRET", path=secrets_path).get("configured")
            )
        except Exception:  # noqa: BLE001
            live_credentials_ready = False
    elif rt_cfg.venue == "bybit":
        venue_ready = True
        venue_secret_keys = ("bybit_api_key", "bybit_api_secret")
        try:
            from quant_system.venues.bybit_client import load_bybit_oauth_credentials

            oauth = load_bybit_oauth_credentials()
            live_credentials_ready = bool(
                (
                    get_secret_masked("bybit_api_key", env_var="BYBIT_API_KEY", path=secrets_path).get("configured")
                    and get_secret_masked("bybit_api_secret", env_var="BYBIT_API_SECRET", path=secrets_path).get("configured")
                )
                or (oauth.get("api_key") and oauth.get("api_secret"))
            )
        except Exception:  # noqa: BLE001
            live_credentials_ready = False
    elif rt_cfg.venue == "okx":
        venue_ready = True
        venue_secret_keys = ("okx_api_key", "okx_api_secret", "okx_api_passphrase")
        try:
            live_credentials_ready = bool(
                get_secret_masked("okx_api_key", env_var="OKX_API_KEY", path=secrets_path).get("configured")
                and get_secret_masked("okx_api_secret", env_var="OKX_API_SECRET", path=secrets_path).get("configured")
                and get_secret_masked("okx_api_passphrase", env_var="OKX_API_PASSPHRASE", path=secrets_path).get("configured")
            )
        except Exception:  # noqa: BLE001
            live_credentials_ready = False
    elif v_meta.get("supports_public_quotes_without_key"):
        venue_ready = True
        venue_secret_keys = ()
        live_credentials_ready = False
    else:
        venue_ready = False
        venue_secret_keys = ()
        live_credentials_ready = False

    live_credentials_sealed = bool(
        vault_status.get("enrolled")
        and vault_status.get("sealed")
        and any(k in masked_idx for k in venue_secret_keys)
    )

    from quant_system.venues.perps.registry import get_exchange_profile, list_exchange_profiles

    ex_prof = get_exchange_profile(rt_cfg.venue)
    sess_info = dict(next_session_info(session_mode=getattr(rt_cfg, "us_session_mode", "23h")))
    if rt_cfg.active_domain == "crypto":
        # 加密域绝不透出美股休市/半日市提醒，避免跨市场穿帮
        sess_info["upcoming_alerts"] = []

    return {
        "brand_name": "PrismQuant",
        "version": "0.42.0",
        "version_display": "v0.42.0",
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
        "llm_reachable": llm_reachable,
        "llm_cost_cap_usd": round(float(rt_cfg.llm_cost_cap_usd), 4),
        "llm_spent_usd": round(
            float(((_read_json(LLM_USAGE_PATH) or {}).get("spent_usd")) or 0.0),
            6,
        ),
        "venue": rt_cfg.venue,
        "venue_label": v_meta["label"],
        "market_track": rt_cfg.market_track,
        "us_session_mode": str(getattr(rt_cfg, "us_session_mode", "23h") or "23h"),
        "active_domain": rt_cfg.active_domain,
        "exchange_profile": ex_prof.to_dict(),
        "exchange_profiles": list_exchange_profiles(),
        "workspace_partition": rt_cfg.workspace_partition,
        "crypto_sub_tab": rt_cfg.crypto_sub_tab,
        "crypto_exec_mode": rt_cfg.crypto_exec_mode,
        "crypto_scan_pool": rt_cfg.crypto_scan_pool,
        "crypto_trade_scope": rt_cfg.crypto_trade_scope,
        "crypto_leverage_mode": rt_cfg.crypto_leverage_mode,
        "crypto_risk_profile": rt_cfg.crypto_risk_profile,
        "crypto_paper_capital_usd": rt_cfg.crypto_paper_capital_usd,
        "crypto_maker_only_entry": rt_cfg.crypto_maker_only_entry,
        "crypto_breakeven_r": rt_cfg.crypto_breakeven_r,
        "crypto_trailing_atr_mult": rt_cfg.crypto_trailing_atr_mult,
        "crypto_live_max_dd_stop_pct": rt_cfg.crypto_live_max_dd_stop_pct,
        "crypto_ws_fast_mode": rt_cfg.crypto_ws_fast_mode,
        "execution_mode": rt_cfg.execution_mode,
        "config_updated_at": rt_cfg.updated_at,
        "dry_run_orders": rt_cfg.dry_run_orders,
        "strategy_mode": rt_cfg.strategy_mode,
        "crypto_strategy_mode": rt_cfg.crypto_strategy_mode,
        "live_auto_trade_enabled": rt_cfg.live_auto_trade_enabled,
        "live_unlock_all_strategies": rt_cfg.live_unlock_all_strategies,
        "live_tradfi_capital_cap_usd": rt_cfg.live_tradfi_capital_cap_usd,
        "live_credentials_ready": live_credentials_ready,
        "live_credentials_sealed": live_credentials_sealed,
        "security_vault": vault_status,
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
        "schwab_token_health": schwab_token_health,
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
        top_forms = sorted(
            [o for o in orgs if isinstance(o, dict)],
            key=lambda o: float(o.get("ema_ic") or o.get("fitness") or 0.0),
            reverse=True,
        )[:3]
    top_formula = str(
        raw.get("top_formula")
        or (top_forms[0].get("formula") if top_forms and isinstance(top_forms[0], dict) else "")
        or ""
    )
    top_ic = float(
        raw.get(
            "top_formula_ic",
            top_forms[0].get("ema_ic", 0.0) if top_forms and isinstance(top_forms[0], dict) else 0.0,
        )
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
        cached = _lru_get_locked(_SPY_SPOTS_CACHE, sig)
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
        _lru_set_locked(_SPY_SPOTS_CACHE, sig, dict(out), _MAX_SPY_SPOTS_CACHE_ENTRIES)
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


def _tradfi_paper_snapshot(row: Any, venue: str) -> dict | None:
    """只读引擎自身写明来源的快照。它不能证明另一份账本的归属。"""
    from quant_system.dashboard.routes_institutional import _account_source_matches
    from quant_system.engine.paper_validation import evidence_time

    if (not isinstance(row, dict) or row.get("venue") != venue or row.get("domain") != "tradfi"
            or row.get("mode") != "paper" or not isinstance(row.get("positions"), dict)
            or not _account_source_matches(row, "tradfi", paper_venue=venue)):
        return None
    scope = row.get("paper_scope", {})
    if (not isinstance(scope, dict) or scope.get("venue", venue) != venue
            or scope.get("market", "us_equity") != "us_equity"
            or scope.get("strategy_mode", row.get("strategy_mode")) != row.get("strategy_mode")):
        return None
    try:
        if not 0 < evidence_time(row["heartbeat_utc"]).timestamp() <= evidence_time(row["updated_at"]).timestamp():
            return None
    except (ValueError, TypeError, KeyError, OverflowError):
        return None
    return row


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
    security_vault: Any = None,
    auto_start_feeds: bool = False,
    venue_override: str | None = None,
    fresh: bool = False,
) -> dict:
    configured = load_runtime_config(runtime_config_path)
    rt_cfg = _with_venue_override(configured, venue_override)
    is_crypto_default = rt_cfg.market_track == "crypto_spot"
    c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{rt_cfg.venue}"

    if venue_override or is_crypto_default:
        # 与执行端一致，独立运行目录里的美股与各加密渠道不能复用同一份账户文件。
        ledger = Path(paper_ledger_path or live_ledger_path or PAPER_LEDGER_PATH)
        root = ledger.parent.parent if ledger.parent.name in {"paper", "live"} else ledger.parent
        if status_path is not None:
            root = Path(status_path).parent
        from_crypto = root.name.startswith("crypto_") and root.name[7:] in VENUE_PRESETS
        if from_crypto:
            root = root.parent
        if is_crypto_default or from_crypto:
            c_root = root / f"crypto_{rt_cfg.venue}" if is_crypto_default else root
            status_path = c_root / "status.json"
            paper_ledger_path = c_root / "paper" / "ledger.json"
            live_ledger_path = c_root / "live" / "ledger.json"
            validation_path = c_root / "paper_validation.json"
            logs_dir = c_root / "logs"
            alpha_state_path = c_root / "alpha_state.json"
            genome_path = c_root / "evolved_genome.json"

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
    _raw_st = _read_json_cached_ro(eff_status_path, fresh=fresh)
    status_data = dict(_raw_st) if isinstance(_raw_st, dict) else None
    paper_ledger = _read_json_cached_ro(eff_paper_ledger_path, fresh=fresh)
    live_ledger = _read_json_cached_ro(eff_live_ledger_path, fresh=fresh)
    identities = [(row or {}).get("venue") for row in (status_data, paper_ledger, live_ledger)]
    scope = (paper_ledger or {}).get("paper_scope")
    if isinstance(scope, dict):
        identities.append(scope.get("venue"))
    conflict = any(v and str(v).strip().lower() != rt_cfg.venue for v in identities)
    # 兼容旧嘉信目录，其他美股券商使用共享目录时还必须能核实归属。
    # 共享目录中只有嘉信兼容无标记的旧文件。单个已标记的状态不能为其他文件证明归属。
    anonymous = (
        (status_data and not status_data.get("venue"))
        or (paper_ledger and not paper_ledger.get("venue") and not (isinstance(scope, dict) and scope.get("venue")))
        or (live_ledger and not live_ledger.get("venue"))
    )
    wrong_owner = rt_cfg.venue != configured.venue or (rt_cfg.venue != "schwab" and (anonymous or not any(identities)))
    from quant_system.risk_radar import radar_path_for_venue, radar_source_matches

    raw_radar = _read_json_cached_ro(radar_path_for_venue(rt_cfg.venue, risk_radar_path), fresh=fresh)
    if not radar_source_matches(raw_radar, rt_cfg.venue, rt_cfg.market_track):
        raw_radar = None

    isolated = conflict or (not is_crypto_default and wrong_owner)
    if isolated:
        status_data = None if is_crypto_default else _tradfi_paper_snapshot(status_data, rt_cfg.venue)
        paper_ledger = live_ledger = None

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

    tradfi_realtime_payload: dict[str, Any] = {"status": {"connected": False, "source": "idle"}, "mtm": None}
    if rt_cfg.active_domain == "tradfi":
        try:
            from quant_system.prism_core.realtime.mtm_service import (
                DEFAULT_TRADFI_WATCH_SYMBOLS,
                get_tradfi_realtime_feed,
                overlay_tradfi_realtime_mtm,
                peek_tradfi_tick,
            )

            pos_syms: list[str] = []
            if isinstance(status_data, dict) and isinstance(status_data.get("positions"), dict):
                pos_syms.extend(str(k).upper() for k in status_data["positions"].keys())
            if isinstance(paper_ledger, dict) and isinstance(paper_ledger.get("positions"), dict):
                pos_syms.extend(str(k).upper() for k in paper_ledger["positions"].keys())
            sig_syms: list[str] = []
            if isinstance(status_data, dict) and isinstance(status_data.get("signals"), dict):
                sig_syms.extend(str(k).upper() for k in list(status_data["signals"])[:12] if not str(k).startswith("_"))
            watch_syms = list(dict.fromkeys([*DEFAULT_TRADFI_WATCH_SYMBOLS, *pos_syms, *sig_syms]))[:200]
            if auto_start_feeds:
                t_feed = get_tradfi_realtime_feed(rt_cfg.venue, symbols=watch_syms, auto_start=True)
                t_ticks = t_feed.all_snapshots()
                feed_status = t_feed.status()
            else:
                now_ms = time.time() * 1000
                t_ticks = {
                    sym: tick for sym in watch_syms if (tick := peek_tradfi_tick(rt_cfg.venue, sym))
                    and type(tick.get("updated_ms")) in (float, int) and 0 <= now_ms - tick["updated_ms"] < 30_000
                }
                feed_status = {"venue": rt_cfg.venue, "connected": bool(t_ticks),
                               "source": f"{rt_cfg.venue}_live" if t_ticks else "idle"}
            t_ticks = {sym: row for sym, row in t_ticks.items()
                       if isinstance(row, dict) and row.get("venue", rt_cfg.venue) == rt_cfg.venue
                       and row.get("symbol", sym) == sym}
            live = (status_data or {}).get("mode") == "live"
            overlay, t_mtm = overlay_tradfi_realtime_mtm(
                None if live else status_data, None if live else paper_ledger, t_ticks
            )
            if status_data is not None and not live:
                status_data = overlay
            if live or (isolated and status_data is None):
                t_mtm = {k: t_mtm[k] for k in ("indices", "sectors", "quotes", "market_session")}
            tradfi_realtime_payload = {
                "status": feed_status,
                "mtm": t_mtm,
            }
        except Exception:  # noqa: BLE001
            pass

    sys_info = _system_info(
        runtime_config_path=runtime_config_path,
        secrets_path=secrets_path,
        security_vault=security_vault,
        venue_override=venue_override,
    )

    if isinstance(status_data, dict) and isinstance(status_data.get("llm"), dict):
        raw_llm = status_data["llm"]
        if "last_error" in raw_llm:
            cleaned_err = _clean_llm_last_error(
                raw_llm.get("last_error"),
                llm_enabled=bool(sys_info.get("llm_enabled", True)),
                llm_provider=str(sys_info.get("llm_provider") or rt_cfg.llm_provider),
                llm_reachable=sys_info.get("llm_reachable"),
            )
            if cleaned_err != raw_llm.get("last_error"):
                status_data = dict(status_data)
                llm_copy = dict(raw_llm)
                llm_copy["last_error"] = cleaned_err
                status_data["llm"] = llm_copy

    if isolated or rt_cfg.venue != configured.venue:
        sys_info.update(view_only=True, configured_venue=configured.venue)
        if rt_cfg.venue != configured.venue:
            # 浏览其他渠道不继承主渠道的实盘授权。
            sys_info.update(live_auto_trade_enabled=False, execution_mode="paper"
                            if (status_data or {}).get("mode") == "paper" else None)

    if isolated:
        from quant_system.dashboard.routes_institutional import _account_source_matches

        independent = (not is_crypto_default and raw_radar is not None
                       and raw_radar.get("read_only") is True and "generated_utc" in raw_radar
                       and _account_source_matches(raw_radar, "tradfi"))
        return {
            "system": sys_info, "status": status_data, "paper_ledger": None, "live_ledger": None,
            "paper_progress": {}, "paper_validation": {}, "events": [], "curves": {},
            "kill_switch": is_kill_switch_active(kill_switch_path or KILL_SWITCH_PATH),
            "account_source": "paper_snapshot" if status_data else "unavailable",
            "reason": "仅显示模拟引擎快照，历史账本归属未核实" if status_data else "缺少与所选交易渠道匹配的独立账户记录",
            "risk_radar": raw_radar if independent else None, "tradfi_realtime": tradfi_realtime_payload,
            "symbol_names": SYMBOL_NAMES_CN,
        }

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

    from quant_system.survival_discipline import compute_survival_discipline_report

    survival_discipline = compute_survival_discipline_report(
        cfg=rt_cfg,
        tradfi_ledger=paper_ledger if isinstance(paper_ledger, dict) else None,
        curves=curves if isinstance(curves, dict) else None,
    )

    recent_all = journal.recent_events(limit=50)
    recent_key = journal.recent_trade_events(limit=25)
    merged_events: list[dict] = []
    seen_ev_sigs: set[tuple[str, str, str]] = set()
    for ev in [*recent_key, *recent_all]:
        if not isinstance(ev, dict):
            continue
        sig = (
            str(ev.get("time") or ev.get("ts") or ""),
            str(ev.get("event") or ""),
            json.dumps(ev.get("data") or {}, sort_keys=True, ensure_ascii=False)[:160],
        )
        if sig in seen_ev_sigs:
            continue
        seen_ev_sigs.add(sig)
        merged_events.append(ev)
    merged_events.sort(key=lambda x: str(x.get("time") or x.get("ts") or ""))

    progress = paper_progress(
        logs_dir=eff_logs_dir, ledger_path=eff_paper_ledger_path,
        venue=rt_cfg.venue, strategy_mode=rt_cfg.strategy_mode,
    )
    report_path = Path(validation_path or PAPER_VALIDATION_PATH)
    if is_crypto_default and report_path == PAPER_VALIDATION_PATH:
        report_path = c_root / "paper_validation.json"
    report = _read_json_cached_ro(report_path, fresh=fresh)
    if (not progress["paper_id"] or not isinstance(report, dict)
            or any(progress[k] != report.get(k) for k in ("market", "venue", "strategy_mode", "paper_id"))
            or (report.get("pass") and not progress["ready"])):
        report = {}
    return {
        "paper_progress": progress,
        "system": sys_info,
        "status": status_data,
        "paper_ledger": paper_ledger,
        "live_ledger": live_ledger,
        "paper_validation": report,
        "kill_switch": is_kill_switch_active(kill_switch_path or KILL_SWITCH_PATH),
        "events": merged_events,
        "risk_radar": raw_radar,
        "h19_watchlist": _read_json_cached_ro(Path(h19_watchlist_path or H19_WATCHLIST_PATH), fresh=fresh),
        "options_snapshots": _latest_options_summary(eff_options_dir),
        "evolution_report": _read_json_cached_ro(Path(evolution_report_path or EVOLUTION_REPORT_PATH), fresh=fresh),
        "calm_bull_turbo": calm_bull_turbo,
        "experimental_v45": experimental_v45,
        "curves": curves,
        "margin_borrowed_usd": margin_borrowed_usd,
        "margin_interest_paid": margin_interest_paid,
        "tradfi_realtime": tradfi_realtime_payload,
        "survival_discipline": survival_discipline,
        "symbol_names": SYMBOL_NAMES_CN,
    }


__all__ = [
    "_CACHE_LOCK",
    "_JSON_FILE_CACHE",
    "_OLLAMA_PROBE_CACHE",
    "_OPTIONS_SUMMARY_CACHE",
    "_SPY_SPOTS_CACHE",
    "_build_curves_payload",
    "_check_local_ollama_reachable",
    "_clean_llm_last_error",
    "_genome_to_experimental_v45",
    "_latest_options_summary",
    "_read_json",
    "_read_json_cached",
    "_resolve_experimental_v45",
    "_safe_float",
    "_sanitize_json_value",
    "_spy_spots_from_options",
    "_system_info",
    "build_status_payload",
]
