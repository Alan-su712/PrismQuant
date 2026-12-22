"""PrismQuant 运行时设置快照、策略注册目录与安全更新领域服务（供 Web 看板与 CLI 共用，零 UI 依赖）。"""

from __future__ import annotations

import json
import platform
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import quant_system.runtime_config as _rt_cfg
from quant_system.onboarding_guides import (
    LLM_ONBOARDING_GUIDES,
    VENUE_ONBOARDING_GUIDES,
    get_llm_guide,
    get_venue_guide,
)
from quant_system.paths import LOGS_DIR
from quant_system.runtime_config import (
    DEVELOPER_PARAM_SPECS,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
    collect_param_soft_warnings,
    is_crypto_venue,
    resolve_param_group,
)
from quant_system.secrets_store import delete_secret, get_secret_masked, set_secret
from quant_system.strategy.registry import STRATEGY_REGISTRY, strategy_choices

VERSION_DISPLAY = "v0.41.0"

OFFICIAL_LLM_HOSTS: dict[str, frozenset[str]] = {
    "deepseek": frozenset({"api.deepseek.com"}),
    "openai": frozenset({"api.openai.com"}),
    "openrouter": frozenset({"openrouter.ai"}),
    "gemini": frozenset({"generativelanguage.googleapis.com"}),
    "qwen": frozenset({"dashscope.aliyuncs.com", "dashscope-intl.aliyuncs.com"}),
    "siliconflow": frozenset({"api.siliconflow.cn", "api.siliconflow.com"}),
    "ollama": frozenset({"127.0.0.1", "localhost", "::1"}),
    "custom": frozenset(),
}

OFFICIAL_VENUE_HOSTS: dict[str, frozenset[str]] = {
    "binance": frozenset(
        {
            "api.binance.com",
            "api1.binance.com",
            "api2.binance.com",
            "api3.binance.com",
            "api4.binance.com",
            "fapi.binance.com",
            "testnet.binance.vision",
            "testnet.binancefuture.com",
            "127.0.0.1",
            "localhost",
        }
    ),
    "bybit": frozenset(
        {
            "api.bybit.com",
            "api.bytick.com",
            "api-testnet.bybit.com",
            "127.0.0.1",
            "localhost",
        }
    ),
    "okx": frozenset(
        {
            "www.okx.com",
            "aws.okx.com",
            "my.okx.com",
            "127.0.0.1",
            "localhost",
        }
    ),
    "bitget": frozenset(
        {
            "api.bitget.com",
            "127.0.0.1",
            "localhost",
        }
    ),
    "gateio": frozenset(
        {
            "api.gateio.ws",
            "fx-api-testnet.gateio.ws",
            "127.0.0.1",
            "localhost",
        }
    ),
    "kucoin": frozenset(
        {
            "api.kucoin.com",
            "api-futures.kucoin.com",
            "openapi-sandbox.kucoin.com",
            "127.0.0.1",
            "localhost",
        }
    ),
    "hyperliquid": frozenset(
        {
            "api.hyperliquid.xyz",
            "api.hyperliquid-testnet.xyz",
            "127.0.0.1",
            "localhost",
        }
    ),
    "alpaca": frozenset(
        {
            "api.alpaca.markets",
            "paper-api.alpaca.markets",
            "data.alpaca.markets",
            "127.0.0.1",
            "localhost",
        }
    ),
    "tradier": frozenset(
        {
            "api.tradier.com",
            "sandbox.tradier.com",
            "127.0.0.1",
            "localhost",
        }
    ),
    "ibkr": frozenset({"127.0.0.1", "localhost", "::1"}),
    "moomoo": frozenset({"127.0.0.1", "localhost", "::1"}),
    "schwab": frozenset({"api.schwabapi.com"}),
}


def build_strategy_catalog() -> list[dict[str, Any]]:
    """返回完整策略库元数据，供 CLI `strategy list` 与 Web 开发者策略库面板共用。"""
    out: list[dict[str, Any]] = []
    for name in strategy_choices():
        spec = STRATEGY_REGISTRY[name]
        out.append(
            {
                "name": spec.name,
                "label_cn": spec.label_cn,
                "research_id": spec.research_id,
                "validated": bool(spec.validated),
                "paper_only": bool(spec.paper_only),
                "max_positions": int(spec.max_positions),
                "max_position_pct": float(spec.max_position_pct),
                "intraday_stop_loss_pct": float(spec.intraday_stop_loss_pct),
                "history_days": int(spec.history_days),
                "defensive_symbol": spec.defensive_symbol,
                "universe": list(spec.universe),
                "universe_size": len(spec.universe),
                "asset_kind": str(getattr(spec, "asset_kind", "etf_basket")),
                "is_custom": bool(getattr(spec, "is_custom", False)),
                "source_file": str(getattr(spec, "source_file", "")),
                "summary": str(getattr(spec, "summary", "")),
                "ast_status": "passed" if bool(getattr(spec, "is_custom", False)) else "builtin",
            }
        )
    return out


def build_settings_snapshot(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any]:
    """构建供 CLI 操作台与 Web 设置抽屉共用的安全配置快照（永不暴露任何密钥明文）。"""
    cfg = _rt_cfg.load_runtime_config(config_path)

    llm_presets_out: dict[str, dict[str, Any]] = {}
    for pid, meta in LLM_PROVIDER_PRESETS.items():
        sec_name = str(meta.get("secret_name") or "")
        env_var = str(meta.get("env_var") or "") or None
        key_info = get_secret_masked(sec_name, env_var=env_var, path=secrets_path) if sec_name else {"configured": True, "masked": "免密钥", "source": "local"}
        llm_presets_out[pid] = {
            "id": pid,
            "label": meta["label"],
            "base_url": meta["base_url"],
            "default_model": meta["default_model"],
            "recommended_models": list(meta.get("recommended_models") or []),
            "requires_key": bool(meta.get("requires_key", True)),
            "secret_name": sec_name,
            "env_var": env_var or "",
            "input_usd_per_m": meta.get("input_usd_per_m", 0.0),
            "output_usd_per_m": meta.get("output_usd_per_m", 0.0),
            "key_status": key_info,
            "guide": get_llm_guide(pid),
        }

    schwab_oauth_ready = False
    try:
        from quant_system.broker import schwab_oauth

        schwab_oauth_ready = bool(schwab_oauth.ready())
    except Exception:  # noqa: BLE001
        schwab_oauth_ready = False

    venue_presets_out: dict[str, dict[str, Any]] = {}
    for vid, vmeta in VENUE_PRESETS.items():
        fields_out: list[dict[str, Any]] = []
        all_configured = True
        for sf in vmeta.get("secret_fields") or []:
            st = get_secret_masked(sf["key"], env_var=sf.get("env") or None, path=secrets_path)
            fields_out.append(
                {
                    "key": sf["key"],
                    "env": sf.get("env") or "",
                    "label": sf["label"],
                    "status": st,
                }
            )
            if not st["configured"] and "可选" not in str(sf["label"]):
                all_configured = False
        if vid == "schwab":
            ready_flag = schwab_oauth_ready or all_configured
        elif vid == "ibkr":
            ready_flag = True
        else:
            ready_flag = all_configured
        venue_presets_out[vid] = {
            "id": vid,
            "label": vmeta["label"],
            "market_track": vmeta["market_track"],
            "default_base_url": vmeta.get("default_base_url") or "",
            "supports_public_quotes_without_key": bool(vmeta.get("supports_public_quotes_without_key", False)),
            "session_24_7": bool(vmeta.get("session_24_7", False)),
            "spot_only": bool(vmeta.get("spot_only", True)),
            "credentials_configured": ready_flag,
            "schwab_oauth_ready": schwab_oauth_ready if vid == "schwab" else None,
            "secret_fields": fields_out,
            "guide": get_venue_guide(vid),
        }

    webhook_status = get_secret_masked("alert_webhook_url", env_var="PRISMQUANT_WEBHOOK_URL", path=secrets_path)
    from quant_system.secrets_store import default_secrets_path

    eff_cfg_path = Path(config_path or _rt_cfg.DEFAULT_RUNTIME_CONFIG_PATH)
    eff_sec_path = Path(secrets_path) if secrets_path is not None else default_secrets_path()
    configured_secret_cnt = sum(1 for k in _allowed_secret_keys() if get_secret_masked(k, path=secrets_path).get("configured"))
    runtime_env = {
        "python_version": platform.python_version(),
        "os_platform": f"{platform.system()} {platform.release()}".strip(),
        "config_path": str(eff_cfg_path),
        "secrets_path": str(eff_sec_path),
        "logs_dir": str(LOGS_DIR),
        "configured_secrets_count": configured_secret_cnt,
        "loopback_only": True,
        "csrf_protected": True,
    }
    from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

    dyn_snap = resolve_active_dynamic_universe()
    prediction_credentials = {
        "provider": str(getattr(cfg, "prediction_live_provider", "polymarket") or "polymarket"),
        "polymarket_private_key": get_secret_masked("polymarket_private_key", path=secrets_path),
        "polymarket_funder_address": get_secret_masked("polymarket_funder_address", path=secrets_path),
        "binance_api_key": get_secret_masked("binance_api_key", path=secrets_path),
        "binance_api_secret": get_secret_masked("binance_api_secret", path=secrets_path),
    }
    kline_sources = {
        "tradfi_api_key": get_secret_masked("kline_tradfi_api_key", env_var="PRISMQUANT_TRADFI_KLINE_KEY", path=secrets_path),
        "crypto_api_key": get_secret_masked("kline_crypto_api_key", env_var="PRISMQUANT_CRYPTO_KLINE_KEY", path=secrets_path),
    }
    cloud_executor = {
        "enabled": bool(getattr(cfg, "cloud_executor_enabled", False)),
        "url": str(getattr(cfg, "cloud_executor_url", "") or ""),
        "region": str(getattr(cfg, "cloud_executor_region", "aws-tokyo") or "aws-tokyo"),
        "secret_status": get_secret_masked(
            "cloud_executor_secret",
            env_var="PRISMQUANT_CLOUD_CONTROL_SECRET",
            path=secrets_path,
        ),
    }
    github_update_credentials = {
        "token": get_secret_masked("github_update_token", env_var="GITHUB_TOKEN", path=secrets_path),
        "webhook_secret": get_secret_masked("github_webhook_secret", env_var="PRISMQUANT_GITHUB_WEBHOOK_SECRET", path=secrets_path),
    }
    resolved_param_groups = {
        "strategy": resolve_param_group(cfg, "strategy"),
        "risk": resolve_param_group(cfg, "risk"),
        "alpha_x": resolve_param_group(cfg, "alpha_x"),
        "hardware": resolve_param_group(cfg, "hardware"),
        "network": resolve_param_group(cfg, "network"),
        "llm": {
            "llm_temperature": cfg.llm_temperature,
            "llm_max_tokens": cfg.llm_max_tokens,
            "llm_refresh_minutes": cfg.llm_refresh_minutes,
            "llm_max_age_minutes": cfg.llm_max_age_minutes,
            "llm_timeout_seconds": cfg.llm_timeout_seconds,
        },
    }
    return {
        "version": VERSION_DISPLAY,
        "config": cfg.to_dict(),
        "dynamic_universe": {
            "enabled": bool(getattr(cfg, "dynamic_universe_enabled", True)),
            "month_key": dyn_snap.get("month_key", ""),
            "selected_symbols": list(dyn_snap.get("selected_symbols") or []),
            "sector_counts": dict(dyn_snap.get("sector_counts") or {}),
            "source": dyn_snap.get("source", ""),
        },
        "resolved_llm_base_url": cfg.resolved_llm_base_url(),
        "resolved_llm_model": cfg.resolved_llm_model(),
        "llm_presets": llm_presets_out,
        "venue_presets": venue_presets_out,
        "prediction_credentials": prediction_credentials,
        "kline_sources": kline_sources,
        "cloud_executor": cloud_executor,
        "github_update_credentials": github_update_credentials,
        "webhook_status": webhook_status,
        "runtime_env": runtime_env,
        "strategies": list(strategy_choices()),
        "strategy_catalog": build_strategy_catalog(),
        "param_specs": DEVELOPER_PARAM_SPECS,
        "resolved_param_groups": resolved_param_groups,
        "param_soft_warnings": collect_param_soft_warnings(cfg),
        "venue_guides": VENUE_ONBOARDING_GUIDES,
        "llm_guides": LLM_ONBOARDING_GUIDES,
    }


def _extract_url_hostname(raw_url: str) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        return str(urlparse(text).hostname or "").strip().lower()
    except Exception:  # noqa: BLE001
        return ""


def validate_custom_kline_url(raw_url: str) -> tuple[bool, str]:
    """校验自定义 K 线数据源 URL：放行 https:// 与本机回环 http://，拦截 SSRF 云元数据与非法协议。"""
    import ipaddress

    txt = str(raw_url or "").strip()
    if not txt:
        return True, ""
    parsed = urlparse(txt)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in {"http", "https"} or not host:
        return False, "自定义数据源 URL 必须为合法的 https://（或本机 http://127.0.0.1 / localhost）地址"
    is_loopback = host in {"localhost", "127.0.0.1", "::1"}
    try:
        ip_obj = ipaddress.ip_address(host)
        if ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified:
            return False, f"安全拦截：禁止访问链路本地/元数据地址 ({host})"
        if ip_obj.is_loopback:
            is_loopback = True
    except ValueError:
        if host in {"metadata.google.internal", "metadata.azure.com"}:
            return False, f"安全拦截：禁止访问云元数据地址 ({host})"
    if scheme == "http" and not is_loopback:
        return False, "安全拦截：外网自定义数据源必须使用 HTTPS，仅本机回环地址允许 HTTP"
    return True, ""


def _validate_endpoint_exfiltration_guard(
    prev_cfg: UserRuntimeConfig,
    new_cfg: UserRuntimeConfig,
    cfg_patch: dict[str, Any],
    *,
    secrets_in: dict[str, Any] | None,
    clear_list: list[Any] | None,
) -> None:
    """阻断两步式密钥外带：变更为非官方且不同于原域名的自定义地址时，必须同时重新提交对应 API Key。"""
    sec_map = secrets_in if isinstance(secrets_in, dict) else {}
    cleared = {str(x) for x in (clear_list or [])}

    if "llm_base_url" in cfg_patch and str(new_cfg.llm_base_url or "").strip():
        new_host = _extract_url_hostname(new_cfg.llm_base_url)
        prev_host = _extract_url_hostname(prev_cfg.resolved_llm_base_url()) if prev_cfg.llm_provider == new_cfg.llm_provider else ""
        trusted_hosts = OFFICIAL_LLM_HOSTS.get(new_cfg.llm_provider, frozenset())
        p_meta = LLM_PROVIDER_PRESETS.get(new_cfg.llm_provider, {})
        sec_name = str(p_meta.get("secret_name") or "")
        requires_key = bool(p_meta.get("requires_key", True))
        provided_new_key = bool(sec_name and str(sec_map.get(sec_name) or "").strip())
        clearing_key = bool(sec_name and sec_name in cleared)
        if requires_key and new_host and new_host != prev_host and new_host not in trusted_hosts and not provided_new_key and not clearing_key:
            raise ValueError(
                f"安全限制：将模型接口地址变更为自定义域名 ({new_host}) 时，必须同时重新输入对应的 API Key（禁止直接复用本机已保存的官方密钥，防止两步式密钥外带泄露）。"
            )

    if "venue_base_url" in cfg_patch and str(new_cfg.venue_base_url or "").strip():
        new_vhost = _extract_url_hostname(new_cfg.venue_base_url)
        prev_default_vurl = str(VENUE_PRESETS.get(prev_cfg.venue, {}).get("default_base_url") or "")
        prev_vhost = _extract_url_hostname(prev_cfg.venue_base_url or prev_default_vurl) if prev_cfg.venue == new_cfg.venue else ""
        trusted_vhosts = OFFICIAL_VENUE_HOSTS.get(new_cfg.venue, frozenset())
        v_sec_fields = [str(sf.get("key") or "") for sf in (VENUE_PRESETS.get(new_cfg.venue, {}).get("secret_fields") or []) if sf.get("key")]
        provided_new_vkey = any(bool(str(sec_map.get(k) or "").strip()) for k in v_sec_fields)
        clearing_vkey = any(k in cleared for k in v_sec_fields)
        if (
            new_cfg.venue not in {"schwab", "ibkr"}
            and new_cfg.venue in VENUE_PRESETS
            and new_vhost
            and new_vhost != prev_vhost
            and new_vhost not in trusted_vhosts
            and not provided_new_vkey
            and not clearing_vkey
        ):
            raise ValueError(
                f"安全限制：将交易渠道网关变更为自定义域名 ({new_vhost}) 时，必须同时重新输入对应的 API Key（禁止直接复用金库内已保存的官方密钥，防止两步式密钥外带泄露）。"
            )


def apply_settings_update(
    payload: dict[str, Any],
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any]:
    """安全应用来自 Web 设置抽屉或 CLI 操作台的配置与密钥更新（空字符串密钥自动跳过不覆盖）。"""
    cfg_patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    secrets_in = payload.get("secrets") if isinstance(payload.get("secrets"), dict) else None
    clear_list = payload.get("clear_secrets") if isinstance(payload.get("clear_secrets"), list) else None

    allowed_cfg_keys = {
        "ui_mode",
        "language",
        "cli_language",
        "theme_pref",
        "chart_engine",
        "dashboard_poll_seconds",
        "display_timezone",
        "compact_tables",
        "llm_provider",
        "llm_model",
        "llm_base_url",
        "llm_enabled",
        "llm_cost_cap_usd",
        "llm_temperature",
        "llm_max_tokens",
        "llm_refresh_minutes",
        "llm_max_age_minutes",
        "llm_timeout_seconds",
        "llm_news_lookback_hours",
        "llm_json_fallback",
        "market_track",
        "venue",
        "us_session_mode",
        "strategy_mode",
        "benchmark_symbol",
        "paper_capital_usd",
        "crypto_universe",
        "us_custom_universe",
        "dynamic_universe_enabled",
        "strategy_overrides",
        "risk_overrides",
        "alpha_x_overrides",
        "hardware_overrides",
        "network_overrides",
        "plugin_overrides",
        "webhook_enabled",
        "webhook_events",
        "log_level",
        "journal_retention_days",
        "dashboard_port",
        "http_proxy_url",
        "api_timeout_seconds",
        "api_max_retries",
        "dry_run_orders",
        "debug_trace_payloads",
        "exp_black_swan_enabled",
        "exp_gex_rnd_enabled",
        "exp_ic_debate_enabled",
        "exp_rmt_fisher_rao_enabled",
        "ibkr_gateway_url",
        "ibkr_verify_ssl",
        "venue_base_url",
        "tradfi_kline_source",
        "crypto_kline_source",
        "kline_fallback_enabled",
        "tradfi_kline_custom_url",
        "tradfi_kline_custom_format",
        "tradfi_kline_custom_auth_header",
        "crypto_kline_custom_url",
        "crypto_kline_custom_format",
        "crypto_kline_custom_auth_header",
        "workspace_partition",
        "crypto_exec_mode",
        "crypto_scan_pool",
        "crypto_trade_scope",
        "crypto_leverage_mode",
        "tradfi_perp_universe",
        "futures_leverage",
        "futures_allow_high_leverage_sandbox",
        "futures_max_risk_per_trade_pct",
        "futures_live_capital_cap_usd",
        "crypto_sub_tab",
        "crypto_risk_profile",
        "crypto_paper_capital_usd",
        "crypto_maker_only_entry",
        "crypto_breakeven_r",
        "crypto_trailing_atr_mult",
        "crypto_live_max_dd_stop_pct",
        "crypto_ws_fast_mode",
        "crypto_reconcile_enabled",
        "crypto_reconcile_interval_seconds",
        "crypto_reconcile_kill_on_critical",
        "crypto_private_ws_enabled",
        "crypto_private_ws_stale_seconds",
        "live_unlock_all_strategies",
        "live_tradfi_capital_cap_usd",
        "prediction_paper_capital_usd",
        "prediction_min_edge_pct",
        "prediction_kelly_fraction",
        "prediction_horizon",
        "prediction_strategy_profile",
        "prediction_require_clob_l2",
        "prediction_max_stake_usd",
        "prediction_early_tp_prob",
        "prediction_daily_loss_cap_pct",
        "prediction_risk_free_rate_pct",
        "prediction_short_shadow_only",
        "prediction_live_provider",
        "github_update_enabled",
        "github_update_notify",
        "github_update_channel",
        "github_update_repo",
        "github_update_branch",
        "github_update_poll_minutes",
        "github_webhook_enabled",
        "cloud_executor_enabled",
        "cloud_executor_url",
        "cloud_executor_region",
    }

    def _build_candidate_config(prev_cfg_obj: UserRuntimeConfig) -> UserRuntimeConfig:
        current = prev_cfg_obj.to_dict()
        if payload.get("reset_overrides"):
            current["strategy_overrides"] = {}
            current["risk_overrides"] = {}
            current["alpha_x_overrides"] = {}
            current["hardware_overrides"] = {}
            current["network_overrides"] = {}
            current["us_custom_universe"] = []
            current["llm_temperature"] = 0.1
            current["llm_max_tokens"] = 1024
            current["llm_refresh_minutes"] = 30
            current["llm_max_age_minutes"] = 60
            current["llm_timeout_seconds"] = 30
            current["llm_news_lookback_hours"] = 48
            current["llm_json_fallback"] = True

        reset_grp = str(payload.get("reset_param_group") or "").strip().lower()
        if reset_grp:
            grp_override_map = {
                "strategy": "strategy_overrides",
                "risk": "risk_overrides",
                "alpha_x": "alpha_x_overrides",
                "hardware": "hardware_overrides",
                "network": "network_overrides",
            }
            if reset_grp in grp_override_map:
                current[grp_override_map[reset_grp]] = {}
            elif reset_grp == "llm":
                current["llm_temperature"] = 0.1
                current["llm_max_tokens"] = 1024
                current["llm_refresh_minutes"] = 30
                current["llm_max_age_minutes"] = 60
                current["llm_timeout_seconds"] = 30
            elif reset_grp == "all":
                for fld in grp_override_map.values():
                    current[fld] = {}
                current["llm_temperature"] = 0.1
                current["llm_max_tokens"] = 1024
                current["llm_refresh_minutes"] = 30
                current["llm_max_age_minutes"] = 60
                current["llm_timeout_seconds"] = 30

        override_fields = {
            "strategy_overrides",
            "risk_overrides",
            "alpha_x_overrides",
            "hardware_overrides",
            "network_overrides",
            "plugin_overrides",
        }
        merged = dict(current)
        for k in allowed_cfg_keys:
            if k in cfg_patch:
                if k in override_fields and isinstance(cfg_patch[k], dict):
                    if payload.get("replace_overrides"):
                        merged[k] = dict(cfg_patch[k])
                    else:
                        base_d = dict(merged.get(k) or {})
                        for ok, ov in cfg_patch[k].items():
                            if ov is None or ov == "":
                                base_d.pop(ok, None)
                            else:
                                base_d[ok] = ov
                        merged[k] = base_d
                else:
                    merged[k] = cfg_patch[k]

        if "llm_provider" in cfg_patch and str(cfg_patch["llm_provider"]).strip().lower() != current["llm_provider"]:
            if not str(cfg_patch.get("llm_model") or "").strip():
                merged["llm_model"] = ""
            if "llm_base_url" not in cfg_patch:
                merged["llm_base_url"] = ""

        if "venue" in cfg_patch:
            v_id = str(cfg_patch["venue"] or "").strip().lower()
            if v_id not in VENUE_PRESETS:
                raise ValueError(f"不支持的交易渠道: {cfg_patch['venue']}")
            merged["market_track"] = VENUE_PRESETS[v_id]["market_track"]
            if "workspace_partition" not in cfg_patch:
                merged["workspace_partition"] = "crypto_omni" if is_crypto_venue(v_id) else "us_equity"
            if v_id != current["venue"] and not str(cfg_patch.get("venue_base_url") or "").strip():
                merged["venue_base_url"] = ""
            if v_id in {"schwab", "ibkr"}:
                merged["venue_base_url"] = ""
            if v_id != current["venue"] and (current.get("execution_mode") == "live" or current.get("live_auto_trade_enabled")):
                merged["execution_mode"] = "paper"
                merged["live_auto_trade_enabled"] = False

        if merged.get("execution_mode") == "live" or merged.get("live_auto_trade_enabled"):
            if "futures_live_capital_cap_usd" in cfg_patch:
                if float(cfg_patch["futures_live_capital_cap_usd"]) > float(current.get("futures_live_capital_cap_usd") or 100.0):
                    raise ValueError("实盘运行期间禁止免 MFA 上调实盘资金硬上限，请先切回模拟盘或经实盘二次授权修改")
            if "live_tradfi_capital_cap_usd" in cfg_patch:
                if float(cfg_patch["live_tradfi_capital_cap_usd"]) > float(current.get("live_tradfi_capital_cap_usd") or 100.0):
                    raise ValueError("实盘运行期间禁止免 MFA 上调实盘资金硬上限，请先切回模拟盘或经实盘二次授权修改")

        if clear_list:
            # 若仅清理 K 线或 GitHub 更新密钥，不应误触发实盘降级
            non_trade_clears = {
                "kline_tradfi_api_key",
                "kline_crypto_api_key",
                "github_update_token",
                "github_webhook_secret",
            }
            non_kline_clears = [k for k in clear_list if str(k) not in non_trade_clears]
            if non_kline_clears:
                merged["execution_mode"] = "paper"
                merged["live_auto_trade_enabled"] = False

        for url_field in ("tradfi_kline_custom_url", "crypto_kline_custom_url"):
            if url_field in cfg_patch:
                raw_u = str(cfg_patch.get(url_field) or "").strip()
                ok_u, err_u = validate_custom_kline_url(raw_u)
                if not ok_u:
                    raise ValueError(err_u)

        cand = UserRuntimeConfig.from_dict(merged)
        _validate_endpoint_exfiltration_guard(
            prev_cfg_obj,
            cand,
            cfg_patch,
            secrets_in=secrets_in,
            clear_list=clear_list,
        )
        return cand

    # 1. 先预校验配置与防两步外带不变量（若抛 ValueError 则拒绝任何密钥或配置变更）
    _build_candidate_config(_rt_cfg.load_runtime_config(config_path))

    # 2. 先提交密钥写入/清除（若金库封存抛 SecretStoreError，不会半途污染 user_config.json 自定义域名）
    allowed_secret_keys = _allowed_secret_keys()
    if secrets_in is not None:
        for skey, sval in secrets_in.items():
            if skey not in allowed_secret_keys:
                continue
            txt = str(sval or "").strip()
            if txt:
                set_secret(skey, txt, path=secrets_path)
                if skey in {"schwab_client_id", "schwab_client_secret"}:
                    try:
                        from quant_system.broker import schwab_oauth
                        from quant_system.secrets_store import get_secret

                        cid = get_secret("schwab_client_id", env_var="SCHWAB_CLIENT_ID", path=secrets_path)
                        csec = get_secret("schwab_client_secret", env_var="SCHWAB_CLIENT_SECRET", path=secrets_path)
                        if cid and csec:
                            schwab_oauth.save_app_credentials(cid, csec)
                    except Exception:  # noqa: BLE001
                        pass

    if clear_list is not None:
        for skey in clear_list:
            if str(skey) in allowed_secret_keys:
                delete_secret(str(skey), path=secrets_path)

    # 3. 在文件锁下原子重算并持久化配置
    _rt_cfg.update_runtime_config_atomic(_build_candidate_config, config_path)

    return build_settings_snapshot(config_path=config_path, secrets_path=secrets_path)


def downgrade_to_paper_atomic(config_path: Path | None = None) -> tuple[bool, str]:
    """在文件锁保护下原子将运行模式降级回 paper 并关闭实盘自动交易。"""
    reverted = [False]

    def _mut(cfg: UserRuntimeConfig) -> None:
        if cfg.execution_mode != "paper" or cfg.live_auto_trade_enabled or cfg.prediction_live_enabled:
            reverted[0] = True
        cfg.execution_mode = "paper"
        cfg.live_auto_trade_enabled = False
        cfg.prediction_live_enabled = False

    updated = _rt_cfg.update_runtime_config_atomic(_mut, config_path)
    return reverted[0], updated.execution_mode


def _allowed_secret_keys() -> set[str]:
    allowed: set[str] = {
        "alert_webhook_url",
        "polymarket_private_key",
        "polymarket_funder_address",
        "kline_tradfi_api_key",
        "kline_crypto_api_key",
        "github_update_token",
        "github_webhook_secret",
        "cloud_executor_secret",
    }
    for m in LLM_PROVIDER_PRESETS.values():
        if m.get("secret_name"):
            allowed.add(str(m["secret_name"]))
    for v in VENUE_PRESETS.values():
        for sf in v.get("secret_fields") or []:
            allowed.add(str(sf["key"]))
    return allowed


def _parse_typed_param(key: str, raw_val: str) -> tuple[bool, Any, str]:
    spec = DEVELOPER_PARAM_SPECS.get(key)
    if spec is None:
        return False, None, f"未知参数名 `{key}`，输入 `params show` 查看全部 21 项可调参数。"
    ptype = spec["type"]
    txt = str(raw_val).strip()
    if ptype == "choice":
        val = txt.lower()
        if val not in spec["choices"]:
            return False, None, f"{key} 仅支持：{', '.join(spec['choices'])}"
        return True, val, ""
    try:
        num = float(txt)
    except ValueError:
        return False, None, f"{key} 需要数值类型，收到 `{raw_val}`"
    lo, hi = float(spec["min"]), float(spec["max"])
    if num < lo or num > hi:
        return False, None, f"{key} 超出安全范围 [{lo}, {hi}]"
    if ptype == "int":
        return True, int(round(num)), ""
    return True, round(num, 4), ""


def _read_json_safe(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _is_port_listening(host: str, port: int, timeout: float = 0.25) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


__all__ = [
    "OFFICIAL_LLM_HOSTS",
    "OFFICIAL_VENUE_HOSTS",
    "VERSION_DISPLAY",
    "_allowed_secret_keys",
    "_extract_url_hostname",
    "_is_port_listening",
    "_parse_typed_param",
    "_read_json_safe",
    "_validate_endpoint_exfiltration_guard",
    "apply_settings_update",
    "build_settings_snapshot",
    "build_strategy_catalog",
    "downgrade_to_paper_atomic",
]
