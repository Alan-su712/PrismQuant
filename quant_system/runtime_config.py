"""用户运行期配置中心：多模型 LLM 预设、5 大券商/交易所通道预设与原子持久化。"""

from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.io_utils import FileLock, atomic_write_json, finite_float, safe_read_json

from quant_system.config_defaults import (
    ALLOWED_WEBHOOK_EVENTS as ALLOWED_WEBHOOK_EVENTS,
    CRYPTO_VENUE_IDS as CRYPTO_VENUE_IDS,
    DEFAULT_CRYPTO_UNIVERSE as DEFAULT_CRYPTO_UNIVERSE,
    DEFAULT_RUNTIME_CONFIG_PATH as DEFAULT_RUNTIME_CONFIG_PATH,
    DEFAULT_TRADFI_PERP_UNIVERSE as DEFAULT_TRADFI_PERP_UNIVERSE,
    DEVELOPER_PARAM_SPECS as DEVELOPER_PARAM_SPECS,
    LLM_PROVIDER_PRESETS as LLM_PROVIDER_PRESETS,
    MICRO_CHALLENGE_UNIVERSE as MICRO_CHALLENGE_UNIVERSE,
    SUPPORTED_LANGUAGES as SUPPORTED_LANGUAGES,
    TRADFI_VENUE_IDS as TRADFI_VENUE_IDS,
    VALID_CRYPTO_EXEC_MODES as VALID_CRYPTO_EXEC_MODES,
    VALID_CRYPTO_KLINE_SOURCES as VALID_CRYPTO_KLINE_SOURCES,
    VALID_CRYPTO_LEVERAGE_MODES as VALID_CRYPTO_LEVERAGE_MODES,
    VALID_CRYPTO_RISK_PROFILES as VALID_CRYPTO_RISK_PROFILES,
    VALID_CRYPTO_SCAN_POOLS as VALID_CRYPTO_SCAN_POOLS,
    VALID_CRYPTO_SUB_TABS as VALID_CRYPTO_SUB_TABS,
    VALID_CRYPTO_TRADE_SCOPES as VALID_CRYPTO_TRADE_SCOPES,
    VALID_CUSTOM_KLINE_FORMATS as VALID_CUSTOM_KLINE_FORMATS,
    VALID_TRADFI_KLINE_SOURCES as VALID_TRADFI_KLINE_SOURCES,
    VALID_WORKSPACE_PARTITIONS as VALID_WORKSPACE_PARTITIONS,
    VENUE_PRESETS as VENUE_PRESETS,
)

VALID_CRYPTO_STRATEGY_MODES: tuple[str, ...] = (
    "pure_math_cta",
    "alpha_x",
    "alpha_x_regime",
    "meta_carry_4h",
)


def is_tradfi_venue(venue_id: str | None) -> bool:
    """判断给定渠道 ID 是否属于传统金融（美股）渠道。"""
    return str(venue_id or "").strip().lower() in TRADFI_VENUE_IDS


def is_crypto_venue(venue_id: str | None) -> bool:
    """判断给定渠道 ID 是否属于加密货币 CEX/DEX 渠道。"""
    return str(venue_id or "").strip().lower() in CRYPTO_VENUE_IDS


_SYMBOL_RE = re.compile(r"^[A-Z0-9._-]{2,20}$")


def _clean_url(raw: Any, *, default: str = "") -> str:
    text = str(raw or "").strip()
    if not text:
        return default
    if any(ch in text for ch in ("\r", "\n", "\x00", " ")):
        return default
    if not (text.startswith("http://") or text.startswith("https://")):
        return default
    return text.rstrip("/") if not text.endswith("/chat/completions") else text


def _clean_proxy_url(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if any(ch in text for ch in ("\r", "\n", "\x00", " ")):
        return ""
    if not text.startswith(("http://", "https://", "socks5://", "socks5h://")):
        return ""
    return text.rstrip("/")[:256]


def _clean_universe(
    raw: Any,
    *,
    fallback: tuple[str, ...] = DEFAULT_CRYPTO_UNIVERSE,
    strip_dash: bool = True,
) -> tuple[str, ...]:
    if not isinstance(raw, (list, tuple)):
        return fallback
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw:
        sym = str(item or "").strip().upper().replace("/", "")
        if strip_dash:
            sym = sym.replace("-", "")
        if sym and _SYMBOL_RE.match(sym) and sym not in seen:
            seen.add(sym)
            cleaned.append(sym)
    return tuple(cleaned) if cleaned else fallback


def _sanitize_override_dict(raw: Any, group: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in raw.items():
        spec = DEVELOPER_PARAM_SPECS.get(str(k))
        if spec is None or spec["group"] != group or v is None or v == "":
            continue
        ptype = spec["type"]
        if ptype == "choice":
            s = str(v).strip().lower()
            if s in spec["choices"]:
                out[k] = s
        elif ptype == "int":
            f = finite_float(v)
            if f is not None:
                out[k] = int(round(min(spec["max"], max(spec["min"], f))))
        elif ptype == "float":
            f = finite_float(v)
            if f is not None:
                out[k] = round(min(float(spec["max"]), max(float(spec["min"]), f)), 4)
    return out


def resolve_param_group(rt_cfg: UserRuntimeConfig | None, group: str) -> dict[str, Any]:
    """按声明式 Schema 合并默认值与用户显式覆盖（零硬编码教条）。"""
    resolved: dict[str, Any] = {}
    for key, spec in DEVELOPER_PARAM_SPECS.items():
        if spec["group"] == group:
            resolved[key] = spec["default"]
    if rt_cfg is None:
        return resolved
    # 兼容老字段同步到 alpha_x 默认基线
    if group == "alpha_x":
        if getattr(rt_cfg, "crypto_breakeven_r", None) is not None:
            resolved["breakeven_r"] = float(rt_cfg.crypto_breakeven_r)
        if getattr(rt_cfg, "crypto_trailing_atr_mult", None) is not None:
            resolved["trailing_atr_mult"] = float(rt_cfg.crypto_trailing_atr_mult)
    attr_map = {
        "strategy": "strategy_overrides",
        "risk": "risk_overrides",
        "alpha_x": "alpha_x_overrides",
        "hardware": "hardware_overrides",
        "network": "network_overrides",
    }
    raw_ov = getattr(rt_cfg, attr_map.get(group, ""), None)
    if isinstance(raw_ov, dict):
        resolved.update(_sanitize_override_dict(raw_ov, group))
    return resolved


def collect_param_soft_warnings(rt_cfg: UserRuntimeConfig | None) -> list[dict[str, Any]]:
    """检查用户自主覆盖的参数是否超出推荐安全区间（仅提醒、不教条阻断）。"""
    if rt_cfg is None:
        return []
    warnings_out: list[dict[str, Any]] = []
    for group in ("strategy", "risk", "alpha_x", "hardware", "network"):
        eff = resolve_param_group(rt_cfg, group)
        for key, val in eff.items():
            spec = DEVELOPER_PARAM_SPECS.get(key)
            if not spec or not isinstance(val, (int, float)):
                continue
            smin = spec.get("soft_min")
            smax = spec.get("soft_max")
            if (smin is not None and val < float(smin)) or (smax is not None and val > float(smax)):
                warnings_out.append(
                    {
                        "group": group,
                        "key": key,
                        "value": val,
                        "soft_min": smin,
                        "soft_max": smax,
                        "label": spec.get("label", key),
                    }
                )
    return warnings_out


def _clean_kline_template_url(raw: object) -> str:
    txt = str(raw or "").strip()
    if not txt:
        return ""
    if not (txt.startswith("https://") or txt.startswith("http://")):
        return ""
    return txt[:512]


def _clean_auth_header_name(raw: object, default: str = "Authorization") -> str:
    txt = str(raw or "").strip()
    if not txt:
        return default
    # 允许 "query:apikey" 或常见 HTTP 请求头字符
    cleaned = "".join(ch for ch in txt if ch.isalnum() or ch in "-_:")
    return cleaned[:48] or default


@dataclass
class UserRuntimeConfig:
    """用户可视化与开发者命令行共用的运行期配置。"""

    ui_mode: str = "dev"  # "dev" | "beginner"
    language: str = "en"  # Web UI default English: en | zh-CN | zh-TW | ja | ko | de | fr | es
    cli_language: str = "en"  # Developer CLI default English: en | zh-CN | zh-TW | ja | ko | de | fr | es
    theme_pref: str = "light"  # "light" | "dark" | "system"
    chart_engine: str = "lightweight"  # "lightweight" | "tv_advanced_byol" | "canvas"
    dashboard_poll_seconds: int = 5
    display_timezone: str = "Asia/Shanghai"  # "Asia/Shanghai" | "America/New_York" | "UTC"
    compact_tables: bool = False

    llm_provider: str = "deepseek"
    llm_model: str = ""
    llm_base_url: str = ""
    llm_enabled: bool = True
    llm_cost_cap_usd: float = 10.0
    llm_temperature: float = 0.1
    llm_max_tokens: int = 1024
    llm_refresh_minutes: int = 30
    llm_max_age_minutes: int = 60
    llm_timeout_seconds: int = 30
    llm_news_lookback_hours: int = 48
    llm_json_fallback: bool = True

    market_track: str = "us_equity"
    venue: str = ""
    us_session_mode: str = "23h"  # "23h" | "extended" | "regular"
    strategy_mode: str = "core_index"
    crypto_strategy_mode: str = "pure_math_cta"
    benchmark_symbol: str = "QQQ"
    paper_capital_usd: float = 10_000.0
    crypto_universe: tuple[str, ...] = field(default_factory=lambda: DEFAULT_CRYPTO_UNIVERSE)
    us_custom_universe: tuple[str, ...] = ()
    dynamic_universe_enabled: bool = True
    strategy_overrides: dict[str, Any] = field(default_factory=dict)
    risk_overrides: dict[str, Any] = field(default_factory=dict)
    alpha_x_overrides: dict[str, Any] = field(default_factory=dict)
    hardware_overrides: dict[str, Any] = field(default_factory=dict)
    network_overrides: dict[str, Any] = field(default_factory=dict)
    plugin_overrides: dict[str, Any] = field(default_factory=dict)
    allow_expert_override: bool = False

    webhook_enabled: bool = False
    webhook_events: tuple[str, ...] = ("fill", "stop_loss", "crash")
    log_level: str = "INFO"
    journal_retention_days: int = 180

    # 独立开发者底层设置（本地服务、网络代理、空跑调试与追踪）
    dashboard_port: int = 8770
    http_proxy_url: str = ""
    api_timeout_seconds: int = 15
    api_max_retries: int = 3
    dry_run_orders: bool = False
    debug_trace_payloads: bool = False

    # V5 实验功能实验室独立开关（只读遥测/模拟盘可选联动，绝不削弱实盘硬门禁）
    exp_black_swan_enabled: bool = True
    exp_gex_rnd_enabled: bool = True
    exp_ic_debate_enabled: bool = False
    exp_rmt_fisher_rao_enabled: bool = True

    ibkr_gateway_url: str = "https://127.0.0.1:5000/v1/api"
    ibkr_verify_ssl: bool = False
    ibkr_account_id: str = ""
    moomoo_host: str = "127.0.0.1"
    moomoo_port: int = 11111
    moomoo_trade_env: str = "SIMULATE"
    moomoo_account_id: str = ""
    venue_base_url: str = ""

    # 双市场 K 线数据源选择与自定义 HTTP JSON 端点接入
    tradfi_kline_source: str = "auto"  # "auto" | "schwab" | "ibkr" | "yahoo" | "twelvedata" | "polygon" | "custom"
    crypto_kline_source: str = "auto"  # "auto" | "binance_futures" | "binance_vision" | "bybit" | "okx" | "custom"
    kline_fallback_enabled: bool = True
    tradfi_kline_custom_url: str = ""
    tradfi_kline_custom_format: str = "auto"  # "auto" | "ohlcv_json" | "binance_array" | "tv_udf"
    tradfi_kline_custom_auth_header: str = "Authorization"
    crypto_kline_custom_url: str = ""
    crypto_kline_custom_format: str = "auto"
    crypto_kline_custom_auth_header: str = "Authorization"

    # 三大顶层业务分区 & 币安综合衍生品 / 预测市场风控参数
    workspace_partition: str = ""  # "us_equity" | "crypto_omni" | "prediction"
    crypto_exec_mode: str = "usdm_futures"  # "spot" | "usdm_futures" | "carry_arb"
    crypto_scan_pool: str = "crypto_major"  # "crypto_major" | "tradfi_perps" | "binance_alpha"
    crypto_trade_scope: str = "crypto_major"  # "crypto_major" | "tradfi_perps" | "both"
    crypto_leverage_mode: str = "auto"  # "auto" | "fixed"
    tradfi_perp_universe: tuple[str, ...] = field(default_factory=lambda: DEFAULT_TRADFI_PERP_UNIVERSE)
    futures_leverage: int = 3
    futures_allow_high_leverage_sandbox: bool = False
    futures_margin_mode: str = "ISOLATED"
    futures_max_risk_per_trade_pct: float = 1.5
    futures_live_capital_cap_usd: float = 100.0
    crypto_sub_tab: str = "derivatives"  # "derivatives" | "tradfi_perps" | "prediction"
    crypto_risk_profile: str = "standard"  # "standard" | "micro_challenge"
    crypto_paper_capital_usd: float = 10_000.0
    crypto_maker_only_entry: bool = True
    crypto_breakeven_r: float = 1.65
    crypto_trailing_atr_mult: float = 1.8
    crypto_live_max_dd_stop_pct: float = 20.0
    crypto_ws_fast_mode: bool = True
    crypto_reconcile_enabled: bool = False
    crypto_reconcile_interval_seconds: float = 30.0
    crypto_reconcile_kill_on_critical: bool = True
    crypto_private_ws_enabled: bool = False
    crypto_private_ws_stale_seconds: float = 60.0
    # 双保险实盘自动下单控制与全策略库实盘解锁
    execution_mode: str = "paper"  # "paper" | "live"
    live_auto_trade_enabled: bool = False
    live_unlock_all_strategies: bool = False
    live_tradfi_capital_cap_usd: float = 100.0
    prediction_paper_capital_usd: float = 1000.0
    prediction_min_edge_pct: float = 6.0
    prediction_kelly_fraction: float = 0.25
    prediction_horizon: str = "near_60d"  # "crypto_5m15m" | "binance" | "near_60d" | "all"
    prediction_auto_enabled: bool = False
    prediction_auto_interval_sec: int = 1
    prediction_auto_min_edge_pct: float = 5.0
    prediction_auto_max_open: int = 4
    prediction_early_tp_prob: float = 0.95
    prediction_daily_loss_cap_pct: float = 15.0
    prediction_max_stake_usd: float = 50.0
    prediction_require_clob_l2: bool = True
    prediction_strategy_profile: str = "sniper_85"  # "sniper_85" | "balanced"
    prediction_alpha_mode: str = "route_a_multi_alpha"  # "route_a_multi_alpha" | "legacy_5m_twap"
    prediction_allow_mid_sl: bool = False
    prediction_risk_free_rate_pct: float = 4.5
    prediction_short_shadow_only: bool = True
    prediction_live_provider: str = "polymarket"  # "polymarket" | "binance_prediction"
    prediction_live_enabled: bool = False
    live_manual_acknowledged_at: str = ""
    observation_started_utc: str = ""
    observation_window_days: int = 14
    observation_note: str = ""

    # GitHub 项目实时更新检查与可选 Webhook 推送（完全由用户自主开关）
    github_update_enabled: bool = False
    github_update_notify: bool = True
    github_update_channel: str = "releases"  # "releases" | "commits"

    # 本地大脑 <-> 云端同机房 <5ms 执行节点配置（共享 HMAC 密钥存加密金库，绝不写进本文件）
    cloud_executor_enabled: bool = False
    cloud_executor_url: str = ""
    cloud_executor_region: str = "aws-tokyo"  # aws-tokyo | aws-singapore | aws-us-east | aws-frankfurt | custom
    github_update_repo: str = ""  # "owner/repo"；留空时尝试从本机 git origin 推断
    github_update_branch: str = "master"
    github_update_poll_minutes: int = 30
    github_webhook_enabled: bool = False

    updated_at: str = ""

    def __post_init__(self) -> None:
        mode = str(self.ui_mode or "dev").strip().lower()
        if mode == "pro":
            mode = "dev"
        self.ui_mode = mode if mode in {"dev", "beginner"} else "dev"

        lang = str(self.language or "en").strip()
        self.language = lang if lang in SUPPORTED_LANGUAGES else "en"

        cli_lang = str(self.cli_language or "en").strip()
        self.cli_language = cli_lang if cli_lang in SUPPORTED_LANGUAGES else "en"

        tpref = str(self.theme_pref or "light").strip().lower()
        self.theme_pref = tpref if tpref in {"light", "dark", "system"} else "light"

        ceng = str(self.chart_engine or "lightweight").strip().lower()
        self.chart_engine = ceng if ceng in {"lightweight", "tv_advanced_byol", "canvas"} else "lightweight"

        poll = finite_float(self.dashboard_poll_seconds, default=5)
        self.dashboard_poll_seconds = int(round(min(60, max(2, poll if poll is not None else 5))))

        tz = str(self.display_timezone or "Asia/Shanghai").strip()
        self.display_timezone = tz if tz in {"Asia/Shanghai", "America/New_York", "UTC"} else "Asia/Shanghai"
        self.compact_tables = bool(self.compact_tables)

        provider = str(self.llm_provider or "deepseek").strip().lower()
        if provider not in LLM_PROVIDER_PRESETS:
            provider = "deepseek"
        self.llm_provider = provider
        preset = LLM_PROVIDER_PRESETS[provider]

        model = str(self.llm_model or "").strip()
        if not model and preset["default_model"]:
            model = str(preset["default_model"])
        self.llm_model = model[:128]
        self.llm_base_url = _clean_url(self.llm_base_url, default="")
        self.llm_enabled = bool(self.llm_enabled)

        cap = finite_float(self.llm_cost_cap_usd, default=10.0)
        self.llm_cost_cap_usd = round(min(1000.0, max(0.0, cap if cap is not None else 10.0)), 4)

        temp = finite_float(self.llm_temperature, default=0.1)
        self.llm_temperature = round(min(1.0, max(0.0, temp if temp is not None else 0.1)), 3)

        mtok = finite_float(self.llm_max_tokens, default=1024)
        self.llm_max_tokens = int(round(min(4096, max(128, mtok if mtok is not None else 1024))))

        ref_m = finite_float(self.llm_refresh_minutes, default=30)
        self.llm_refresh_minutes = int(round(min(180, max(5, ref_m if ref_m is not None else 30))))

        age_m = finite_float(self.llm_max_age_minutes, default=60)
        self.llm_max_age_minutes = int(round(min(360, max(max(15, self.llm_refresh_minutes), age_m if age_m is not None else 60))))

        to_s = finite_float(self.llm_timeout_seconds, default=30)
        self.llm_timeout_seconds = int(round(min(90, max(5, to_s if to_s is not None else 30))))

        nl_h = finite_float(self.llm_news_lookback_hours, default=48)
        self.llm_news_lookback_hours = int(round(min(168, max(6, nl_h if nl_h is not None else 48))))
        self.llm_json_fallback = bool(self.llm_json_fallback)

        raw_track = str(self.market_track or "").strip().lower()
        raw_venue = str(self.venue or "").strip().lower()
        if raw_venue in VENUE_PRESETS:
            self.venue = raw_venue
            self.market_track = str(VENUE_PRESETS[raw_venue]["market_track"])
        else:
            if raw_track == "crypto_spot":
                self.market_track = "crypto_spot"
                self.venue = "binance"
            else:
                self.market_track = "us_equity"
                self.venue = "schwab"

        strat = str(self.strategy_mode or "core_index").strip()
        if strat == "prismflow_ast_rmt":
            strat = "pure_math_cta"
        self.strategy_mode = strat[:64] if strat else "core_index"

        cstrat = str(self.crypto_strategy_mode or "pure_math_cta").strip().lower()
        self.crypto_strategy_mode = cstrat if cstrat in VALID_CRYPTO_STRATEGY_MODES else "pure_math_cta"

        from quant_system.calendar import normalize_us_session_mode

        self.us_session_mode = normalize_us_session_mode(self.us_session_mode, default="23h")

        bench = str(self.benchmark_symbol or "QQQ").strip().upper()
        self.benchmark_symbol = bench if bench in {"QQQ", "SPY", "BTCUSDT"} else "QQQ"

        paper_cap = finite_float(self.paper_capital_usd, default=10_000.0)
        self.paper_capital_usd = round(max(10.0, paper_cap if paper_cap is not None else 10_000.0), 2)

        self.crypto_universe = _clean_universe(self.crypto_universe, fallback=DEFAULT_CRYPTO_UNIVERSE, strip_dash=True)
        self.us_custom_universe = _clean_universe(self.us_custom_universe, fallback=(), strip_dash=False)
        self.dynamic_universe_enabled = bool(self.dynamic_universe_enabled)
        self.strategy_overrides = _sanitize_override_dict(self.strategy_overrides, "strategy")
        if (
            "hard_stop_min_pct" in self.strategy_overrides
            and "hard_stop_max_pct" in self.strategy_overrides
            and self.strategy_overrides["hard_stop_min_pct"] > self.strategy_overrides["hard_stop_max_pct"]
        ):
            self.strategy_overrides["hard_stop_max_pct"] = self.strategy_overrides["hard_stop_min_pct"]
        self.risk_overrides = _sanitize_override_dict(self.risk_overrides, "risk")
        self.alpha_x_overrides = _sanitize_override_dict(self.alpha_x_overrides, "alpha_x")
        self.hardware_overrides = _sanitize_override_dict(self.hardware_overrides, "hardware")
        self.network_overrides = _sanitize_override_dict(self.network_overrides, "network")
        self.plugin_overrides = dict(self.plugin_overrides) if isinstance(self.plugin_overrides, dict) else {}
        self.allow_expert_override = bool(self.allow_expert_override)

        self.webhook_enabled = bool(self.webhook_enabled)
        if isinstance(self.webhook_events, (list, tuple)):
            ev_clean = tuple(dict.fromkeys(str(e).strip().lower() for e in self.webhook_events if str(e).strip().lower() in ALLOWED_WEBHOOK_EVENTS))
            self.webhook_events = ev_clean
        else:
            self.webhook_events = ("fill", "stop_loss", "crash")

        llvl = str(self.log_level or "INFO").strip().upper()
        self.log_level = llvl if llvl in {"DEBUG", "INFO", "WARNING"} else "INFO"

        ret_d = finite_float(self.journal_retention_days, default=180)
        self.journal_retention_days = int(round(min(365, max(30, ret_d if ret_d is not None else 180))))

        dport = finite_float(self.dashboard_port, default=8770)
        self.dashboard_port = int(round(min(65535, max(1024, dport if dport is not None else 8770))))
        self.http_proxy_url = _clean_proxy_url(self.http_proxy_url)
        api_to = finite_float(self.api_timeout_seconds, default=15)
        self.api_timeout_seconds = int(round(min(120, max(5, api_to if api_to is not None else 15))))
        api_ret = finite_float(self.api_max_retries, default=3)
        self.api_max_retries = int(round(min(8, max(0, api_ret if api_ret is not None else 3))))
        self.dry_run_orders = bool(self.dry_run_orders)
        self.debug_trace_payloads = bool(self.debug_trace_payloads)
        self.exp_black_swan_enabled = bool(self.exp_black_swan_enabled)
        self.exp_gex_rnd_enabled = bool(self.exp_gex_rnd_enabled)
        self.exp_ic_debate_enabled = bool(self.exp_ic_debate_enabled)
        self.exp_rmt_fisher_rao_enabled = bool(self.exp_rmt_fisher_rao_enabled)

        self.ibkr_gateway_url = _clean_url(
            self.ibkr_gateway_url,
            default="https://127.0.0.1:5000/v1/api",
        )
        self.ibkr_verify_ssl = bool(self.ibkr_verify_ssl)
        self.ibkr_account_id = str(self.ibkr_account_id or "").strip()[:32]
        self.moomoo_host = str(self.moomoo_host or "127.0.0.1").strip()[:64] or "127.0.0.1"
        try:
            self.moomoo_port = max(1, min(65535, int(self.moomoo_port)))
        except (TypeError, ValueError):
            self.moomoo_port = 11111
        mm_env = str(self.moomoo_trade_env or "SIMULATE").strip().upper()
        self.moomoo_trade_env = mm_env if mm_env in {"SIMULATE", "REAL"} else "SIMULATE"
        self.moomoo_account_id = str(self.moomoo_account_id or "").strip()[:32]
        self.venue_base_url = _clean_url(self.venue_base_url, default="")

        tk_src = str(self.tradfi_kline_source or "auto").strip().lower()
        self.tradfi_kline_source = tk_src if tk_src in VALID_TRADFI_KLINE_SOURCES else "auto"
        ck_src = str(self.crypto_kline_source or "auto").strip().lower()
        self.crypto_kline_source = ck_src if ck_src in VALID_CRYPTO_KLINE_SOURCES else "auto"
        self.kline_fallback_enabled = bool(self.kline_fallback_enabled)
        self.tradfi_kline_custom_url = _clean_kline_template_url(self.tradfi_kline_custom_url)
        tfmt = str(self.tradfi_kline_custom_format or "auto").strip().lower()
        self.tradfi_kline_custom_format = tfmt if tfmt in VALID_CUSTOM_KLINE_FORMATS else "auto"
        self.tradfi_kline_custom_auth_header = _clean_auth_header_name(self.tradfi_kline_custom_auth_header)
        self.crypto_kline_custom_url = _clean_kline_template_url(self.crypto_kline_custom_url)
        cfmt = str(self.crypto_kline_custom_format or "auto").strip().lower()
        self.crypto_kline_custom_format = cfmt if cfmt in VALID_CUSTOM_KLINE_FORMATS else "auto"
        self.crypto_kline_custom_auth_header = _clean_auth_header_name(self.crypto_kline_custom_auth_header)

        part = str(self.workspace_partition or "").strip().lower()
        if part not in VALID_WORKSPACE_PARTITIONS:
            part = "crypto_omni" if is_crypto_venue(self.venue) else "us_equity"
        self.workspace_partition = part

        cmode = str(self.crypto_exec_mode or "usdm_futures").strip().lower()
        self.crypto_exec_mode = cmode if cmode in VALID_CRYPTO_EXEC_MODES else "usdm_futures"

        spool = str(self.crypto_scan_pool or "crypto_major").strip().lower()
        self.crypto_scan_pool = spool if spool in VALID_CRYPTO_SCAN_POOLS else "crypto_major"

        tscope = str(self.crypto_trade_scope or "crypto_major").strip().lower()
        self.crypto_trade_scope = tscope if tscope in VALID_CRYPTO_TRADE_SCOPES else "crypto_major"

        lmode = str(self.crypto_leverage_mode or "auto").strip().lower()
        self.crypto_leverage_mode = lmode if lmode in VALID_CRYPTO_LEVERAGE_MODES else "auto"

        self.tradfi_perp_universe = _clean_universe(
            self.tradfi_perp_universe,
            fallback=DEFAULT_TRADFI_PERP_UNIVERSE,
            strip_dash=True,
        )

        self.futures_allow_high_leverage_sandbox = bool(self.futures_allow_high_leverage_sandbox)
        # 默认逐仓保证金，避免全仓交叉传染
        self.futures_margin_mode = "ISOLATED"
        f_lev = finite_float(self.futures_leverage, default=3)
        # 砍除 40x+ 极危杠杆（强平距 <=2.05%，本地链路物理上来不及风控）：硬上限统一封在 30x
        max_lev = 30 if self.futures_allow_high_leverage_sandbox else 20
        self.futures_leverage = int(round(min(max_lev, max(1, f_lev if f_lev is not None else 3))))

        f_risk = finite_float(self.futures_max_risk_per_trade_pct, default=1.5)
        rprof = str(self.crypto_risk_profile or "standard").strip().lower()
        self.crypto_risk_profile = rprof if rprof in VALID_CRYPTO_RISK_PROFILES else "standard"
        self.futures_max_risk_per_trade_pct = round(min(100.0, max(0.1, f_risk if f_risk is not None else 1.5)), 2)

        f_cap = finite_float(self.futures_live_capital_cap_usd, default=100.0)
        self.futures_live_capital_cap_usd = round(max(1.0, f_cap if f_cap is not None else 100.0), 2)

        sub_tab = str(self.crypto_sub_tab or "derivatives").strip().lower()
        self.crypto_sub_tab = sub_tab if sub_tab in VALID_CRYPTO_SUB_TABS else "derivatives"

        cp_cap = finite_float(self.crypto_paper_capital_usd, default=10_000.0)
        self.crypto_paper_capital_usd = round(max(1.0, cp_cap if cp_cap is not None else 10_000.0), 2)
        self.crypto_maker_only_entry = bool(self.crypto_maker_only_entry)

        be_r = finite_float(self.crypto_breakeven_r, default=1.65)
        self.crypto_breakeven_r = round(min(10.0, max(0.3, be_r if be_r is not None else 1.65)), 2)

        tr_m = finite_float(self.crypto_trailing_atr_mult, default=1.8)
        self.crypto_trailing_atr_mult = round(min(10.0, max(0.5, tr_m if tr_m is not None else 1.8)), 2)

        dd_s = finite_float(self.crypto_live_max_dd_stop_pct, default=20.0)
        self.crypto_live_max_dd_stop_pct = round(min(100.0, max(1.0, dd_s if dd_s is not None else 20.0)), 1)
        self.crypto_ws_fast_mode = bool(self.crypto_ws_fast_mode)
        self.crypto_reconcile_enabled = bool(self.crypto_reconcile_enabled)
        rec_iv = finite_float(self.crypto_reconcile_interval_seconds, default=30.0)
        self.crypto_reconcile_interval_seconds = round(min(3600.0, max(5.0, rec_iv if rec_iv is not None else 30.0)), 1)
        self.crypto_reconcile_kill_on_critical = bool(self.crypto_reconcile_kill_on_critical)
        self.crypto_private_ws_enabled = bool(self.crypto_private_ws_enabled)
        pw_iv = finite_float(self.crypto_private_ws_stale_seconds, default=60.0)
        self.crypto_private_ws_stale_seconds = round(min(600.0, max(10.0, pw_iv if pw_iv is not None else 60.0)), 1)

        exec_m = str(self.execution_mode or "paper").strip().lower()
        self.execution_mode = exec_m if exec_m in {"paper", "live"} else "paper"
        self.live_auto_trade_enabled = bool(self.live_auto_trade_enabled) and (self.execution_mode == "live")
        self.live_unlock_all_strategies = bool(self.live_unlock_all_strategies)
        lt_cap = finite_float(self.live_tradfi_capital_cap_usd, default=100.0)
        self.live_tradfi_capital_cap_usd = round(max(1.0, lt_cap if lt_cap is not None else 100.0), 2)

        p_cap = finite_float(self.prediction_paper_capital_usd, default=1000.0)
        self.prediction_paper_capital_usd = round(max(1.0, p_cap if p_cap is not None else 1000.0), 2)

        p_edge = finite_float(self.prediction_min_edge_pct, default=6.0)
        self.prediction_min_edge_pct = round(min(50.0, max(0.5, p_edge if p_edge is not None else 6.0)), 2)

        p_kelly = finite_float(self.prediction_kelly_fraction, default=0.25)
        self.prediction_kelly_fraction = round(min(1.0, max(0.01, p_kelly if p_kelly is not None else 0.25)), 2)

        p_hor = str(self.prediction_horizon or "near_60d").strip().lower()
        self.prediction_horizon = p_hor if p_hor in {"crypto_5m15m", "binance", "near_60d", "all"} else "near_60d"

        self.prediction_auto_enabled = bool(self.prediction_auto_enabled)
        try:
            self.prediction_auto_interval_sec = max(1, min(300, int(self.prediction_auto_interval_sec)))
        except (TypeError, ValueError):
            self.prediction_auto_interval_sec = 1

        pa_edge = finite_float(self.prediction_auto_min_edge_pct, default=5.0)
        self.prediction_auto_min_edge_pct = round(min(50.0, max(0.5, pa_edge if pa_edge is not None else 5.0)), 2)

        try:
            self.prediction_auto_max_open = max(1, min(50, int(self.prediction_auto_max_open)))
        except (TypeError, ValueError):
            self.prediction_auto_max_open = 4

        pa_tp = finite_float(self.prediction_early_tp_prob, default=0.95)
        self.prediction_early_tp_prob = round(min(0.99, max(0.55, pa_tp if pa_tp is not None else 0.95)), 3)

        pa_loss = finite_float(self.prediction_daily_loss_cap_pct, default=15.0)
        self.prediction_daily_loss_cap_pct = round(min(100.0, max(1.0, pa_loss if pa_loss is not None else 15.0)), 2)
        pa_stake = finite_float(self.prediction_max_stake_usd, default=50.0)
        self.prediction_max_stake_usd = round(max(1.0, pa_stake if pa_stake is not None else 50.0), 2)
        self.prediction_require_clob_l2 = bool(self.prediction_require_clob_l2)
        p_prof = str(self.prediction_strategy_profile or "sniper_85").strip().lower()
        self.prediction_strategy_profile = p_prof if p_prof in {"sniper_85", "balanced"} else "sniper_85"
        p_alpha = str(self.prediction_alpha_mode or "route_a_multi_alpha").strip().lower()
        self.prediction_alpha_mode = p_alpha if p_alpha in {"route_a_multi_alpha", "legacy_5m_twap"} else "route_a_multi_alpha"
        self.prediction_allow_mid_sl = bool(self.prediction_allow_mid_sl)
        p_rf = finite_float(self.prediction_risk_free_rate_pct, default=4.5)
        self.prediction_risk_free_rate_pct = round(min(20.0, max(0.0, p_rf if p_rf is not None else 4.5)), 2)
        self.prediction_short_shadow_only = bool(self.prediction_short_shadow_only)
        p_prov = str(self.prediction_live_provider or "polymarket").strip().lower()
        self.prediction_live_provider = p_prov if p_prov in {"polymarket", "binance_prediction"} else "polymarket"
        self.prediction_live_enabled = bool(self.prediction_live_enabled)
        self.live_manual_acknowledged_at = str(self.live_manual_acknowledged_at or "").strip()[:64]
        self.observation_started_utc = str(self.observation_started_utc or "").strip()[:64]
        try:
            self.observation_window_days = max(1, min(90, int(self.observation_window_days)))
        except (TypeError, ValueError):
            self.observation_window_days = 14
        self.observation_note = str(self.observation_note or "").strip()[:160]

        self.github_update_enabled = bool(self.github_update_enabled)
        self.github_update_notify = bool(self.github_update_notify)
        gh_ch = str(self.github_update_channel or "releases").strip().lower()
        self.github_update_channel = gh_ch if gh_ch in {"releases", "commits"} else "releases"
        gh_repo_raw = str(self.github_update_repo or "").strip()
        if gh_repo_raw:
            gh_repo_raw = re.sub(r"^https?://(?:www\.)?github\.com/", "", gh_repo_raw, flags=re.IGNORECASE)
            gh_repo_raw = re.sub(r"^git@github\.com:", "", gh_repo_raw, flags=re.IGNORECASE)
            gh_repo_raw = gh_repo_raw.removesuffix(".git").strip("/")
            m_repo = re.match(r"^([A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,100})$", gh_repo_raw)
            self.github_update_repo = m_repo.group(1) if m_repo else ""
        else:
            self.github_update_repo = ""
        gh_br = re.sub(r"[^A-Za-z0-9_./-]", "", str(self.github_update_branch or "master").strip())[:64]
        self.github_update_branch = gh_br or "master"
        try:
            self.github_update_poll_minutes = max(5, min(1440, int(self.github_update_poll_minutes)))
        except (TypeError, ValueError):
            self.github_update_poll_minutes = 30
        self.github_webhook_enabled = bool(self.github_webhook_enabled)

        self.updated_at = str(self.updated_at or "").strip()[:64]

    def resolved_llm_base_url(self) -> str:
        if self.llm_base_url:
            return self.llm_base_url
        return str(LLM_PROVIDER_PRESETS[self.llm_provider]["base_url"])

    def resolved_llm_model(self) -> str:
        if self.llm_model:
            return self.llm_model
        return str(LLM_PROVIDER_PRESETS[self.llm_provider]["default_model"])

    def llm_preset(self) -> dict[str, Any]:
        return deepcopy(LLM_PROVIDER_PRESETS[self.llm_provider])

    def venue_preset(self) -> dict[str, Any]:
        return deepcopy(VENUE_PRESETS[self.venue])

    @property
    def active_domain(self) -> str:
        """顶级业务域唯一事实来源：加密综合平台返回 'crypto'，传统美股券商返回 'tradfi'。"""
        return "crypto" if is_crypto_venue(self.venue) else "tradfi"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ui_mode": self.ui_mode,
            "language": self.language,
            "cli_language": self.cli_language,
            "theme_pref": self.theme_pref,
            "chart_engine": self.chart_engine,
            "dashboard_poll_seconds": self.dashboard_poll_seconds,
            "display_timezone": self.display_timezone,
            "compact_tables": self.compact_tables,
            "llm_provider": self.llm_provider,
            "llm_model": self.llm_model,
            "llm_base_url": self.llm_base_url,
            "llm_enabled": self.llm_enabled,
            "llm_cost_cap_usd": self.llm_cost_cap_usd,
            "llm_temperature": self.llm_temperature,
            "llm_max_tokens": self.llm_max_tokens,
            "llm_refresh_minutes": self.llm_refresh_minutes,
            "llm_max_age_minutes": self.llm_max_age_minutes,
            "llm_timeout_seconds": self.llm_timeout_seconds,
            "llm_news_lookback_hours": self.llm_news_lookback_hours,
            "llm_json_fallback": self.llm_json_fallback,
            "market_track": self.market_track,
            "venue": self.venue,
            "us_session_mode": self.us_session_mode,
            "strategy_mode": self.strategy_mode,
            "crypto_strategy_mode": self.crypto_strategy_mode,
            "benchmark_symbol": self.benchmark_symbol,
            "paper_capital_usd": self.paper_capital_usd,
            "crypto_universe": list(self.crypto_universe),
            "us_custom_universe": list(self.us_custom_universe),
            "dynamic_universe_enabled": self.dynamic_universe_enabled,
            "strategy_overrides": dict(self.strategy_overrides),
            "risk_overrides": dict(self.risk_overrides),
            "alpha_x_overrides": dict(self.alpha_x_overrides),
            "hardware_overrides": dict(self.hardware_overrides),
            "network_overrides": dict(self.network_overrides),
            "plugin_overrides": dict(self.plugin_overrides),
            "allow_expert_override": self.allow_expert_override,
            "webhook_enabled": self.webhook_enabled,
            "webhook_events": list(self.webhook_events),
            "log_level": self.log_level,
            "journal_retention_days": self.journal_retention_days,
            "dashboard_port": self.dashboard_port,
            "http_proxy_url": self.http_proxy_url,
            "api_timeout_seconds": self.api_timeout_seconds,
            "api_max_retries": self.api_max_retries,
            "dry_run_orders": self.dry_run_orders,
            "debug_trace_payloads": self.debug_trace_payloads,
            "exp_black_swan_enabled": self.exp_black_swan_enabled,
            "exp_gex_rnd_enabled": self.exp_gex_rnd_enabled,
            "exp_ic_debate_enabled": self.exp_ic_debate_enabled,
            "exp_rmt_fisher_rao_enabled": self.exp_rmt_fisher_rao_enabled,
            "ibkr_gateway_url": self.ibkr_gateway_url,
            "ibkr_verify_ssl": self.ibkr_verify_ssl,
            "ibkr_account_id": "",
            "moomoo_host": self.moomoo_host,
            "moomoo_port": self.moomoo_port,
            "moomoo_trade_env": self.moomoo_trade_env,
            "moomoo_account_id": "",
            "venue_base_url": self.venue_base_url,
            "tradfi_kline_source": self.tradfi_kline_source,
            "crypto_kline_source": self.crypto_kline_source,
            "kline_fallback_enabled": self.kline_fallback_enabled,
            "tradfi_kline_custom_url": self.tradfi_kline_custom_url,
            "tradfi_kline_custom_format": self.tradfi_kline_custom_format,
            "tradfi_kline_custom_auth_header": self.tradfi_kline_custom_auth_header,
            "crypto_kline_custom_url": self.crypto_kline_custom_url,
            "crypto_kline_custom_format": self.crypto_kline_custom_format,
            "crypto_kline_custom_auth_header": self.crypto_kline_custom_auth_header,
            "workspace_partition": self.workspace_partition,
            "crypto_exec_mode": self.crypto_exec_mode,
            "crypto_scan_pool": self.crypto_scan_pool,
            "crypto_trade_scope": self.crypto_trade_scope,
            "crypto_leverage_mode": self.crypto_leverage_mode,
            "tradfi_perp_universe": list(self.tradfi_perp_universe),
            "futures_leverage": self.futures_leverage,
            "futures_allow_high_leverage_sandbox": self.futures_allow_high_leverage_sandbox,
            "futures_margin_mode": self.futures_margin_mode,
            "futures_max_risk_per_trade_pct": self.futures_max_risk_per_trade_pct,
            "futures_live_capital_cap_usd": self.futures_live_capital_cap_usd,
            "crypto_sub_tab": self.crypto_sub_tab,
            "crypto_risk_profile": self.crypto_risk_profile,
            "crypto_paper_capital_usd": self.crypto_paper_capital_usd,
            "crypto_maker_only_entry": self.crypto_maker_only_entry,
            "crypto_breakeven_r": self.crypto_breakeven_r,
            "crypto_trailing_atr_mult": self.crypto_trailing_atr_mult,
            "crypto_live_max_dd_stop_pct": self.crypto_live_max_dd_stop_pct,
            "crypto_ws_fast_mode": self.crypto_ws_fast_mode,
            "crypto_reconcile_enabled": self.crypto_reconcile_enabled,
            "crypto_reconcile_interval_seconds": self.crypto_reconcile_interval_seconds,
            "crypto_reconcile_kill_on_critical": self.crypto_reconcile_kill_on_critical,
            "crypto_private_ws_enabled": self.crypto_private_ws_enabled,
            "crypto_private_ws_stale_seconds": self.crypto_private_ws_stale_seconds,
            "execution_mode": self.execution_mode,
            "live_auto_trade_enabled": self.live_auto_trade_enabled,
            "live_unlock_all_strategies": self.live_unlock_all_strategies,
            "live_tradfi_capital_cap_usd": self.live_tradfi_capital_cap_usd,
            "prediction_paper_capital_usd": self.prediction_paper_capital_usd,
            "prediction_min_edge_pct": self.prediction_min_edge_pct,
            "prediction_kelly_fraction": self.prediction_kelly_fraction,
            "prediction_horizon": self.prediction_horizon,
            "prediction_auto_enabled": self.prediction_auto_enabled,
            "prediction_auto_interval_sec": self.prediction_auto_interval_sec,
            "prediction_auto_min_edge_pct": self.prediction_auto_min_edge_pct,
            "prediction_auto_max_open": self.prediction_auto_max_open,
            "prediction_early_tp_prob": self.prediction_early_tp_prob,
            "prediction_daily_loss_cap_pct": self.prediction_daily_loss_cap_pct,
            "prediction_max_stake_usd": self.prediction_max_stake_usd,
            "prediction_require_clob_l2": self.prediction_require_clob_l2,
            "prediction_strategy_profile": self.prediction_strategy_profile,
            "prediction_alpha_mode": self.prediction_alpha_mode,
            "prediction_allow_mid_sl": self.prediction_allow_mid_sl,
            "prediction_risk_free_rate_pct": self.prediction_risk_free_rate_pct,
            "prediction_short_shadow_only": self.prediction_short_shadow_only,
            "prediction_live_provider": self.prediction_live_provider,
            "prediction_live_enabled": self.prediction_live_enabled,
            "live_manual_acknowledged_at": self.live_manual_acknowledged_at,
            "observation_started_utc": self.observation_started_utc,
            "observation_window_days": self.observation_window_days,
            "observation_note": self.observation_note,
            "github_update_enabled": self.github_update_enabled,
            "cloud_executor_enabled": bool(self.cloud_executor_enabled),
            "cloud_executor_url": str(self.cloud_executor_url or "").strip(),
            "cloud_executor_region": str(self.cloud_executor_region or "aws-tokyo").strip(),
            "github_update_notify": self.github_update_notify,
            "github_update_channel": self.github_update_channel,
            "github_update_repo": self.github_update_repo,
            "github_update_branch": self.github_update_branch,
            "github_update_poll_minutes": self.github_update_poll_minutes,
            "github_webhook_enabled": self.github_webhook_enabled,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> UserRuntimeConfig:
        if not isinstance(raw, dict):
            return cls()
        provider = str(raw.get("llm_provider", "deepseek") or "deepseek").strip().lower()
        if provider not in LLM_PROVIDER_PRESETS:
            provider = "deepseek"
        venue_raw = str(raw.get("venue", "") or "").strip().lower()
        track_raw = str(raw.get("market_track", "us_equity") or "us_equity").strip().lower()

        def _b(val: object, default: bool = False) -> bool:
            if isinstance(val, bool):
                return val
            if val is None:
                return default
            if isinstance(val, (int, float)):
                return bool(val != 0)
            s = str(val).strip().lower()
            if s in {"false", "0", "no", "off", "none", ""}:
                return False
            if s in {"true", "1", "yes", "on"}:
                return True
            return default

        return cls(
            ui_mode=str(raw.get("ui_mode", "dev") or "dev"),
            language=str(raw.get("language", "en") or "en"),
            cli_language=str(raw.get("cli_language", "en") or "en"),
            theme_pref=str(raw.get("theme_pref", "light") or "light"),
            chart_engine=str(raw.get("chart_engine", "lightweight") or "lightweight"),
            dashboard_poll_seconds=raw.get("dashboard_poll_seconds", 5),
            display_timezone=str(raw.get("display_timezone", "Asia/Shanghai") or "Asia/Shanghai"),
            compact_tables=_b(raw.get("compact_tables"), False),
            llm_provider=provider,
            llm_model=str(raw.get("llm_model", "") or ""),
            llm_base_url=str(raw.get("llm_base_url", "") or ""),
            llm_enabled=_b(raw.get("llm_enabled"), True),
            llm_cost_cap_usd=raw.get("llm_cost_cap_usd", 10.0),
            llm_temperature=raw.get("llm_temperature", 0.1),
            llm_max_tokens=raw.get("llm_max_tokens", 1024),
            llm_refresh_minutes=raw.get("llm_refresh_minutes", 30),
            llm_max_age_minutes=raw.get("llm_max_age_minutes", 60),
            llm_timeout_seconds=raw.get("llm_timeout_seconds", 30),
            llm_news_lookback_hours=raw.get("llm_news_lookback_hours", 48),
            llm_json_fallback=_b(raw.get("llm_json_fallback"), True),
            market_track=track_raw,
            venue=venue_raw,
            us_session_mode=str(raw.get("us_session_mode", "23h") or "23h"),
            strategy_mode=str(raw.get("strategy_mode", "core_index") or "core_index"),
            crypto_strategy_mode=str(raw.get("crypto_strategy_mode", "pure_math_cta") or "pure_math_cta").strip().lower(),
            benchmark_symbol=str(raw.get("benchmark_symbol", "QQQ") or "QQQ"),
            paper_capital_usd=raw.get("paper_capital_usd", 10_000.0),
            crypto_universe=raw.get("crypto_universe", DEFAULT_CRYPTO_UNIVERSE),
            us_custom_universe=raw.get("us_custom_universe", ()),
            dynamic_universe_enabled=_b(raw.get("dynamic_universe_enabled"), True),
            strategy_overrides=raw.get("strategy_overrides", {}),
            risk_overrides=raw.get("risk_overrides", {}),
            alpha_x_overrides=raw.get("alpha_x_overrides", {}),
            hardware_overrides=raw.get("hardware_overrides", {}),
            network_overrides=raw.get("network_overrides", {}),
            plugin_overrides=raw.get("plugin_overrides", {}),
            allow_expert_override=_b(raw.get("allow_expert_override"), False),
            webhook_enabled=_b(raw.get("webhook_enabled"), False),
            webhook_events=raw.get("webhook_events", ("fill", "stop_loss", "crash")),
            log_level=str(raw.get("log_level", "INFO") or "INFO"),
            journal_retention_days=raw.get("journal_retention_days", 180),
            dashboard_port=raw.get("dashboard_port", 8770),
            http_proxy_url=str(raw.get("http_proxy_url", "") or ""),
            api_timeout_seconds=raw.get("api_timeout_seconds", 15),
            api_max_retries=raw.get("api_max_retries", 3),
            dry_run_orders=_b(raw.get("dry_run_orders"), False),
            debug_trace_payloads=_b(raw.get("debug_trace_payloads"), False),
            exp_black_swan_enabled=_b(raw.get("exp_black_swan_enabled"), True),
            exp_gex_rnd_enabled=_b(raw.get("exp_gex_rnd_enabled"), True),
            exp_ic_debate_enabled=_b(raw.get("exp_ic_debate_enabled"), False),
            exp_rmt_fisher_rao_enabled=_b(raw.get("exp_rmt_fisher_rao_enabled"), True),
            ibkr_gateway_url=str(raw.get("ibkr_gateway_url", "https://127.0.0.1:5000/v1/api") or ""),
            ibkr_verify_ssl=_b(raw.get("ibkr_verify_ssl"), False),
            ibkr_account_id=str(raw.get("ibkr_account_id", "") or ""),
            moomoo_host=str(raw.get("moomoo_host", "127.0.0.1") or "127.0.0.1"),
            moomoo_port=raw.get("moomoo_port", 11111),
            moomoo_trade_env=str(raw.get("moomoo_trade_env", "SIMULATE") or "SIMULATE"),
            moomoo_account_id=str(raw.get("moomoo_account_id", "") or ""),
            venue_base_url=str(raw.get("venue_base_url", "") or ""),
            tradfi_kline_source=str(raw.get("tradfi_kline_source", "auto") or "auto"),
            crypto_kline_source=str(raw.get("crypto_kline_source", "auto") or "auto"),
            kline_fallback_enabled=_b(raw.get("kline_fallback_enabled"), True),
            tradfi_kline_custom_url=str(raw.get("tradfi_kline_custom_url", "") or ""),
            tradfi_kline_custom_format=str(raw.get("tradfi_kline_custom_format", "auto") or "auto"),
            tradfi_kline_custom_auth_header=str(raw.get("tradfi_kline_custom_auth_header", "Authorization") or "Authorization"),
            crypto_kline_custom_url=str(raw.get("crypto_kline_custom_url", "") or ""),
            crypto_kline_custom_format=str(raw.get("crypto_kline_custom_format", "auto") or "auto"),
            crypto_kline_custom_auth_header=str(raw.get("crypto_kline_custom_auth_header", "Authorization") or "Authorization"),
            workspace_partition=str(raw.get("workspace_partition", "") or ""),
            crypto_exec_mode=str(raw.get("crypto_exec_mode", "usdm_futures") or "usdm_futures"),
            crypto_scan_pool=str(raw.get("crypto_scan_pool", "crypto_major") or "crypto_major"),
            crypto_trade_scope=str(raw.get("crypto_trade_scope", "crypto_major") or "crypto_major"),
            crypto_leverage_mode=str(raw.get("crypto_leverage_mode", "auto") or "auto"),
            tradfi_perp_universe=raw.get("tradfi_perp_universe", DEFAULT_TRADFI_PERP_UNIVERSE),
            futures_leverage=raw.get("futures_leverage", 3),
            futures_allow_high_leverage_sandbox=_b(raw.get("futures_allow_high_leverage_sandbox"), False),
            futures_margin_mode="ISOLATED",
            futures_max_risk_per_trade_pct=raw.get("futures_max_risk_per_trade_pct", 1.5),
            futures_live_capital_cap_usd=raw.get("futures_live_capital_cap_usd", 100.0),
            crypto_sub_tab=str(raw.get("crypto_sub_tab", "derivatives") or "derivatives"),
            crypto_risk_profile=str(raw.get("crypto_risk_profile", "standard") or "standard"),
            crypto_paper_capital_usd=raw.get("crypto_paper_capital_usd", 10_000.0),
            crypto_maker_only_entry=_b(raw.get("crypto_maker_only_entry"), True),
            crypto_breakeven_r=raw.get("crypto_breakeven_r", 1.65),
            crypto_trailing_atr_mult=raw.get("crypto_trailing_atr_mult", 1.8),
            crypto_live_max_dd_stop_pct=raw.get("crypto_live_max_dd_stop_pct", 20.0),
            crypto_ws_fast_mode=_b(raw.get("crypto_ws_fast_mode"), True),
            crypto_reconcile_enabled=_b(raw.get("crypto_reconcile_enabled"), False),
            crypto_reconcile_interval_seconds=raw.get("crypto_reconcile_interval_seconds", 30.0),
            crypto_reconcile_kill_on_critical=_b(raw.get("crypto_reconcile_kill_on_critical"), True),
            crypto_private_ws_enabled=_b(raw.get("crypto_private_ws_enabled"), False),
            crypto_private_ws_stale_seconds=raw.get("crypto_private_ws_stale_seconds", 60.0),
            execution_mode=str(raw.get("execution_mode", "paper") or "paper"),
            live_auto_trade_enabled=_b(raw.get("live_auto_trade_enabled"), False),
            live_unlock_all_strategies=_b(raw.get("live_unlock_all_strategies"), False),
            live_tradfi_capital_cap_usd=raw.get("live_tradfi_capital_cap_usd", 100.0),
            prediction_paper_capital_usd=raw.get("prediction_paper_capital_usd", 1000.0),
            prediction_min_edge_pct=raw.get("prediction_min_edge_pct", 6.0),
            prediction_kelly_fraction=raw.get("prediction_kelly_fraction", 0.25),
            prediction_horizon=str(raw.get("prediction_horizon", "near_60d") or "near_60d"),
            prediction_auto_enabled=_b(raw.get("prediction_auto_enabled"), False),
            prediction_auto_interval_sec=raw.get("prediction_auto_interval_sec", 1),
            prediction_auto_min_edge_pct=raw.get("prediction_auto_min_edge_pct", 5.0),
            prediction_auto_max_open=raw.get("prediction_auto_max_open", 4),
            prediction_early_tp_prob=raw.get("prediction_early_tp_prob", 0.95),
            prediction_daily_loss_cap_pct=raw.get("prediction_daily_loss_cap_pct", 15.0),
            prediction_max_stake_usd=raw.get("prediction_max_stake_usd", 50.0),
            prediction_require_clob_l2=_b(raw.get("prediction_require_clob_l2"), True),
            prediction_strategy_profile=str(raw.get("prediction_strategy_profile", "sniper_85") or "sniper_85"),
            prediction_alpha_mode=str(raw.get("prediction_alpha_mode", "route_a_multi_alpha") or "route_a_multi_alpha"),
            prediction_allow_mid_sl=_b(raw.get("prediction_allow_mid_sl"), False),
            prediction_risk_free_rate_pct=raw.get("prediction_risk_free_rate_pct", 4.5),
            prediction_short_shadow_only=_b(raw.get("prediction_short_shadow_only"), True),
            prediction_live_provider=str(raw.get("prediction_live_provider", "polymarket") or "polymarket"),
            prediction_live_enabled=_b(raw.get("prediction_live_enabled"), False),
            live_manual_acknowledged_at=str(raw.get("live_manual_acknowledged_at", "") or ""),
            observation_started_utc=str(raw.get("observation_started_utc", "") or ""),
            observation_window_days=raw.get("observation_window_days", 14),
            observation_note=str(raw.get("observation_note", "") or ""),
            github_update_enabled=_b(raw.get("github_update_enabled"), False),
            github_update_notify=_b(raw.get("github_update_notify"), True),
            cloud_executor_enabled=_b(raw.get("cloud_executor_enabled"), False),
            cloud_executor_url=str(raw.get("cloud_executor_url", "") or "").strip(),
            cloud_executor_region=str(raw.get("cloud_executor_region", "aws-tokyo") or "aws-tokyo").strip(),
            github_update_channel=str(raw.get("github_update_channel", "releases") or "releases"),
            github_update_repo=str(raw.get("github_update_repo", "") or ""),
            github_update_branch=str(raw.get("github_update_branch", "master") or "master"),
            github_update_poll_minutes=raw.get("github_update_poll_minutes", 30),
            github_webhook_enabled=_b(raw.get("github_webhook_enabled"), False),
            updated_at=str(raw.get("updated_at", "") or ""),
        )


def _runtime_config_lock_path(cfg_path: Path) -> Path:
    return cfg_path.with_suffix(".lock")


def _load_runtime_config_unlocked(cfg_path: Path) -> UserRuntimeConfig:
    if not cfg_path.is_file():
        return UserRuntimeConfig()
    raw = safe_read_json(cfg_path, default=None, backup_corrupt=True)
    return UserRuntimeConfig.from_dict(raw if isinstance(raw, dict) else None)


def _is_broad_universe_risk_override(ro: dict[str, Any] | None) -> bool:
    """识别历史宽基策略（如 broad_quant_50）残留的极小单仓上限与超大持仓数覆写。"""
    if not isinstance(ro, dict) or not ro:
        return False
    mp_pct = finite_float(ro.get("max_position_pct"))
    mp_cnt = finite_float(ro.get("max_positions"))
    return (mp_pct is not None and mp_pct <= 0.05 + 1e-9) and (mp_cnt is not None and mp_cnt >= 30.0)


def _strip_mismatched_risk_overrides(cfg: UserRuntimeConfig, *, prev_strategy_mode: str | None = None) -> None:
    """策略切换或切至 pure_math_cta 时清理不匹配的宽基残留 risk_overrides，避免仓位被锁死在 3%。"""
    ro = cfg.risk_overrides
    if not isinstance(ro, dict) or not ro:
        return
    switched = prev_strategy_mode is not None and str(prev_strategy_mode).strip() != str(cfg.strategy_mode).strip()
    if (cfg.strategy_mode == "pure_math_cta" and _is_broad_universe_risk_override(ro)) or (
        switched and _is_broad_universe_risk_override(ro) and cfg.strategy_mode != "broad_quant_50"
    ):
        cleaned = dict(ro)
        cleaned.pop("max_position_pct", None)
        cleaned.pop("max_positions", None)
        cfg.risk_overrides = cleaned


def _save_runtime_config_unlocked(
    cfg: UserRuntimeConfig,
    cfg_path: Path,
    *,
    prev_strategy_mode: str | None = None,
    commit_guard: Callable[[], None] | None = None,
) -> UserRuntimeConfig:
    clean_cfg = UserRuntimeConfig.from_dict(cfg.to_dict())
    _strip_mismatched_risk_overrides(clean_cfg, prev_strategy_mode=prev_strategy_mode)
    if clean_cfg.execution_mode == "live" and clean_cfg.live_auto_trade_enabled and cfg_path.is_file():
        # 主题、预测降级等无关写入可能补齐旧配置，不能由此恢复原本无效的实盘授权。
        try:
            raw = read_strict_settings_json(cfg_path)
            valid = isinstance(raw, dict) and verified_execution_fields(raw, UserRuntimeConfig.from_dict(raw))
        except (OSError, TypeError, ValueError, OverflowError, RecursionError):
            valid = False
        if not valid:
            if commit_guard is not None:
                raise RuntimeConfigConflict()
            clean_cfg.execution_mode = "paper"
            clean_cfg.live_auto_trade_enabled = False
            clean_cfg.live_unlock_all_strategies = False
    clean_cfg.updated_at = datetime.now(timezone.utc).isoformat()
    atomic_write_json(cfg_path, clean_cfg.to_dict(), indent=2, **({"before_replace": commit_guard} if commit_guard else {}))
    return clean_cfg


def load_runtime_config(
    path: Path | str | None = None, *, strict_prediction: bool = False, expected: dict[str, Any] | None = None,
    strict_live: bool = False,
) -> UserRuntimeConfig:
    """安全加载用户运行期配置；瞬态文件锁冲突自动重试，损坏文件自动备份并回退至安全默认值。"""
    cfg_path = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    if strict_prediction or strict_live or expected is not None:
        with FileLock(_runtime_config_lock_path(cfg_path)):
            return _load_checked_config_unlocked(cfg_path, expected, strict_live=strict_live)
    if not cfg_path.exists():
        return UserRuntimeConfig()
    lock_path = _runtime_config_lock_path(cfg_path)
    try:
        with FileLock(lock_path):
            return _load_runtime_config_unlocked(cfg_path)
    except TimeoutError:
        return _load_runtime_config_unlocked(cfg_path)


def save_runtime_config(cfg: UserRuntimeConfig, path: Path | str | None = None) -> Path:
    """校验并原子写入用户运行期配置（受统一 .lock 文件锁保护）。"""
    cfg_path = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _runtime_config_lock_path(cfg_path)
    with FileLock(lock_path):
        current = _load_runtime_config_unlocked(cfg_path) if cfg_path.is_file() else None
        # 插件、界面偏好等整份保存不能把别的窗口已撤回的权限和额度写回去。
        if cfg.updated_at and (current is None or current.updated_at != cfg.updated_at):
            raise RuntimeConfigConflict()
        prev_mode = current.strategy_mode if current is not None else None
        _save_runtime_config_unlocked(cfg, cfg_path, prev_strategy_mode=prev_mode)
    return cfg_path


class RuntimeConfigConflict(ValueError):
    """旧值与当前配置不符，或文件损坏而无法确认旧值。"""


def parse_strict_json(raw: bytes) -> Any:
    """配置和请求统一按严格 UTF-8 解码，拒绝重复字段与非有限数字。"""
    def unique_fields(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        fields = dict(pairs)
        if len(fields) != len(pairs):
            raise RuntimeConfigConflict()
        return fields

    def finite_number(value: str) -> float:
        number = finite_float(float(value))
        if number is None:
            raise RuntimeConfigConflict()
        return number

    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique_fields, parse_float=finite_number, parse_constant=finite_number)


def read_strict_settings_json(path: Path) -> Any:
    return parse_strict_json(path.read_bytes())


def stable_execution_config(check: Callable[[], bool], path: Path | None = None) -> bool:
    """本地核验前后比对整份配置。金库和验收读取期间允许别的线程随时降级。"""
    source = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    try:
        before = source.read_bytes()
        return check() and source.read_bytes() == before
    except OSError:
        return False


def verified_execution_fields(raw: dict[str, Any], cfg: UserRuntimeConfig) -> bool:
    """开启实盘和实际递交共用原始证据，禁止以兼容默认值补齐授权范围。"""
    required = (
        "venue", "market_track", "execution_mode", "strategy_mode", "crypto_strategy_mode",
        "live_auto_trade_enabled", "live_unlock_all_strategies", "prediction_live_enabled", "dry_run_orders",
        "crypto_exec_mode", "crypto_trade_scope", "crypto_leverage_mode", "futures_leverage",
        "futures_margin_mode", "futures_allow_high_leverage_sandbox", "live_tradfi_capital_cap_usd",
        "futures_live_capital_cap_usd", "updated_at", "crypto_risk_profile", "crypto_maker_only_entry",
        "futures_max_risk_per_trade_pct", "crypto_live_max_dd_stop_pct", "crypto_ws_fast_mode",
    )
    for key in required:
        value = getattr(cfg, key)
        if raw.get(key) != value or isinstance(raw[key], bool) != isinstance(value, bool):
            return False
    try:
        updated = datetime.fromisoformat(cfg.updated_at)
        return (updated.utcoffset() is not None and updated.isoformat() == cfg.updated_at
                and updated <= datetime.now(timezone.utc))
    except (ValueError, OverflowError):
        return False


def _load_checked_config_unlocked(
    cfg_path: Path, expected: dict[str, Any] | None = None, *, strict_live: bool = False,
) -> UserRuntimeConfig:
    # 条件写入不能把解析失败或模式缺失当成首次启动的模拟盘默认值。
    try:
        raw = read_strict_settings_json(cfg_path)
    except FileNotFoundError:
        raw = UserRuntimeConfig().to_dict()
    except (OSError, ValueError, RecursionError):
        raise RuntimeConfigConflict() from None
    if not isinstance(raw, dict):
        raise RuntimeConfigConflict()
    current = UserRuntimeConfig.from_dict(raw)
    if strict_live and not verified_execution_fields(raw, current):
        raise RuntimeConfigConflict()
    if expected is None:
        # 两个预测开关必须是明确的布尔值。允许旧的双开状态通过关闭其中一项修复。
        if not all(isinstance(raw.get(key), bool) for key in ("prediction_auto_enabled", "prediction_live_enabled")):
            raise RuntimeConfigConflict()
        for key, value in current.to_dict().items():
            if key.startswith("prediction_") and key in raw:
                if isinstance(value, bool) != isinstance(raw[key], bool) or raw[key] != value:
                    raise RuntimeConfigConflict()
        return current
    if raw.get("market_track", current.market_track) != current.market_track or any(
        raw.get(key) != value or isinstance(raw.get(key), bool) != isinstance(value, bool)
        for key, value in expected.items()
    ):
        raise RuntimeConfigConflict()
    if raw.get("live_auto_trade_enabled", False) is not False or raw.get("prediction_live_enabled", False) is not False:
        raise RuntimeConfigConflict()
    if any(getattr(current, key, None) != value for key, value in expected.items()):
        raise RuntimeConfigConflict()
    return current


def update_runtime_config_atomic(
    mutator: Callable[[UserRuntimeConfig], Any],
    path: Path | str | None = None,
    *,
    expected: dict[str, Any] | None = None,
    strict_prediction: bool = False,
    strict_live: bool = False,
    commit_guard: Callable[[], None] | None = None,
) -> UserRuntimeConfig:
    """在统一文件锁保护下原子执行“读取 -> mutator 修改 -> 校验落盘”，防止并发写丢失更新。"""
    cfg_path = Path(path or DEFAULT_RUNTIME_CONFIG_PATH)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _runtime_config_lock_path(cfg_path)
    with FileLock(lock_path):
        original = cfg_path.read_bytes() if commit_guard and cfg_path.is_file() else None
        if expected is not None or strict_prediction or strict_live:
            current = _load_checked_config_unlocked(cfg_path, expected, strict_live=strict_live)
        else:
            current = _load_runtime_config_unlocked(cfg_path)
        prev_mode = current.strategy_mode
        previous = current.to_dict() if commit_guard else None
        mutated = mutator(current)
        if isinstance(mutated, UserRuntimeConfig):
            candidate = mutated
        elif isinstance(mutated, dict):
            merged = current.to_dict()
            merged.update(mutated)
            candidate = UserRuntimeConfig.from_dict(merged)
        else:
            candidate = current
        def confirm():
            commit_guard()
            if (cfg_path.read_bytes() if cfg_path.is_file() else None) != original:
                raise RuntimeConfigConflict()

        saved = _save_runtime_config_unlocked(
            candidate, cfg_path, prev_strategy_mode=prev_mode, commit_guard=confirm if commit_guard else None,
        )
        if commit_guard and previous is not None:
            # 急停文件独立于配置锁。写入期间状态变化时，在释放配置锁前撤回本次授权。
            try:
                commit_guard()
            except Exception:
                _save_runtime_config_unlocked(UserRuntimeConfig.from_dict(previous), cfg_path)
                raise
        return saved


def build_alpha_params(
    max_positions: int,
    overrides: dict[str, Any] | None = None,
    *,
    mode: str = "paper",
):
    """结合开发者参数覆盖构造 AlphaParams（非模拟盘一律锁死 calm_bull_leverage=1.0）。"""
    from quant_system.strategy.alpha_stock_swing import AlphaParams

    clean = _sanitize_override_dict(overrides or {}, "strategy") if mode == "paper" else {}
    kwargs: dict[str, Any] = {"max_positions": max(1, int(max_positions))}
    allowed_fields = {
        "calm_bull_leverage",
        "calm_bull_vix_max",
        "vix_backwardation_th",
        "vix_backwardation_mult",
        "hard_stop_min_pct",
        "hard_stop_max_pct",
        "trail_activate_gain",
        "score_power",
    }
    for k in allowed_fields:
        if k in clean:
            kwargs[k] = clean[k]
    if mode != "paper":
        kwargs["calm_bull_leverage"] = 1.0
    if "hard_stop_min_pct" in kwargs and "hard_stop_max_pct" in kwargs:
        if kwargs["hard_stop_min_pct"] > kwargs["hard_stop_max_pct"]:
            kwargs["hard_stop_max_pct"] = kwargs["hard_stop_min_pct"]
    return AlphaParams(**kwargs)


def apply_developer_overrides_to_settings(cfg, rt_cfg: UserRuntimeConfig):
    """将开发者调参安全透传至 Settings；实盘 mode=='live' 严禁放宽任何风控与资金硬红线。"""
    from dataclasses import replace

    updates: dict[str, Any] = {
        # 纯数学 CTA 不强依赖 LLM（本地 Ollama 离线或超时绝不可阻断纯数学买入信号）
        "llm_required": False if cfg.strategy_mode == "pure_math_cta" else bool(rt_cfg.llm_enabled),
        "llm_cost_cap_usd": float(rt_cfg.llm_cost_cap_usd),
        "llm_refresh_minutes": int(rt_cfg.llm_refresh_minutes),
        "llm_max_age_minutes": int(rt_cfg.llm_max_age_minutes),
        "us_session_mode": str(getattr(rt_cfg, "us_session_mode", "23h") or "23h"),
    }
    if cfg.mode != "paper":
        return replace(cfg, **updates)

    ro = dict(rt_cfg.risk_overrides or {})
    if cfg.strategy_mode == "pure_math_cta" and _is_broad_universe_risk_override(ro):
        ro.pop("max_position_pct", None)
        ro.pop("max_positions", None)
    # 宽分散全天候 HRP 原生设计为 max_positions=12；若 risk_overrides 仅残留旧默认 <=3 槽则不覆盖，避免卡死个股组合
    if cfg.strategy_mode == "allweather_hrp_dual_mom" and int(cfg.max_positions) >= 8:
        mp_ro = finite_float(ro.get("max_positions"))
        if mp_ro is not None and mp_ro <= 3.0 + 1e-9:
            ro.pop("max_positions", None)
    for k in (
        "max_positions",
        "max_position_pct",
        "intraday_stop_loss_pct",
        "max_orders_per_day",
        "max_spread_bps",
        "limit_offset_bps",
        "max_limit_deviation_pct",
        "max_quote_age_s",
        "loop_seconds",
        "extended_max_spread_bps",
        "overnight_max_spread_bps",
        "extended_position_scale",
        "overnight_position_scale",
        "extended_limit_offset_bps",
        "extended_auction_buffer_enabled",
        "extended_paper_extra_slip_bps",
        "overnight_paper_extra_slip_bps",
    ):
        if k in ro:
            updates[k] = ro[k]
    if "daily_loss_limit_pct" in ro:
        updates["daily_loss_limit_usd"] = round(float(cfg.capital_usd) * float(ro["daily_loss_limit_pct"]), 2)

    so = rt_cfg.strategy_overrides or {}
    if "calm_bull_leverage" in so and cfg.strategy_mode == "alpha_stock_swing":
        lev = round(min(1.35, max(1.0, float(so["calm_bull_leverage"]))), 2)
        if rt_cfg.market_track != "crypto_spot":
            updates["paper_max_gross_leverage"] = lev
            updates["paper_calm_bull_margin_enabled"] = lev > 1.0 + 1e-6

    if rt_cfg.market_track == "us_equity" and cfg.strategy_mode in {
        "alpha_stock_swing",
        "intraday_pulse",
        "core_index",
        "intraday",
    }:
        if rt_cfg.us_custom_universe:
            updates["universe"] = tuple(rt_cfg.us_custom_universe)
        elif cfg.strategy_mode in {"alpha_stock_swing", "intraday_pulse"} and getattr(rt_cfg, "dynamic_universe_enabled", True):
            try:
                from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

                dyn = resolve_active_dynamic_universe()
                eff_uni = tuple(dyn.get("effective_universe") or ())
                if eff_uni:
                    updates["universe"] = eff_uni
            except Exception:  # noqa: BLE001
                pass

    return replace(cfg, **updates)
