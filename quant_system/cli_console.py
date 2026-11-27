"""PrismQuant V0.9.0 Preview · Developer Quant Terminal (REPL + Live TUI + Trilingual en/zh-CN/zh-TW).

Inspired by modern developer CLIs (Antigravity CLI / Hummingbot / OpenBB / LEAN):
  - Developer Mode (default): Interactive REPL with TrueColor half-block Prism logo, dynamic Tab completion,
    persistent history, fuzzy command suggestions, --json piping, multi-pane rich.live `watch` cockpit,
    `doctor` $0 diagnostics, `radar` / `watchlist`, background engine management & live parameter tuning.
  - Beginner Mode (`mode beginner` / `--simple`): Guided step-by-step menu & venue/AI setup tutorials.
  - Trilingual (`en` default / `zh-CN` / `zh-TW`): switch anytime via `lang en|zh-CN|zh-TW` or `--lang`.
"""

from __future__ import annotations

import difflib
import getpass
import json
import shlex
import shutil
import socket
import subprocess
import sys
import time
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.cli_i18n import (
    SUPPORTED_CLI_LANGS,
    llm_label,
    localize_llm_guide,
    localize_venue_guide,
    normalize_cli_lang,
    param_label,
    render_prism_logo_ascii,
    render_prism_logo_markup,
    strategy_label,
    tr,
    venue_label,
)
from quant_system.engine.journal import Journal
from quant_system.engine.paper_validation import paper_progress, validate_paper
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, is_kill_switch_active
from quant_system.llm.provider_gateway import test_llm_connection
from quant_system.onboarding_guides import (
    LLM_ONBOARDING_GUIDES,
    VENUE_ONBOARDING_GUIDES,
    get_llm_guide,
    get_venue_guide,
)
from quant_system.paths import (
    H19_WATCHLIST_PATH,
    KILL_SWITCH_PATH,
    LOGS_DIR,
    PAPER_LEDGER_PATH,
    RISK_RADAR_PATH,
    RUNTIME,
    STATUS_PATH,
)
from quant_system.runtime_config import (
    DEFAULT_CRYPTO_UNIVERSE,
    DEFAULT_RUNTIME_CONFIG_PATH,
    DEVELOPER_PARAM_SPECS,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
    load_runtime_config,
    save_runtime_config,
)
from quant_system.secrets_store import delete_secret, get_secret_masked, set_secret
from quant_system.strategy.alpha_stock_swing import ALPHA_STOCK_UNIVERSE
from quant_system.strategy.registry import AUDIT_REGISTRY, STRATEGY_REGISTRY, strategy_choices
from quant_system.symbol_names import cn_name
from quant_system.venues.factory import create_venue_client, test_venue_connection

VERSION_DISPLAY = "V0.9.0 Preview"

try:
    from rich.console import Console as _RichConsole, Group as _RichGroup
    from rich.live import Live as _RichLive
    from rich.panel import Panel as _RichPanel
    from rich.rule import Rule as _RichRule
    from rich.table import Table as _RichTable
    from rich.text import Text as _RichText

    _HAS_RICH = True
except Exception:  # noqa: BLE001
    _HAS_RICH = False

try:
    from prompt_toolkit import PromptSession as _PromptSession
    from prompt_toolkit.completion import DynamicCompleter as _DynamicCompleter, NestedCompleter as _NestedCompleter
    from prompt_toolkit.history import FileHistory as _FileHistory
    from prompt_toolkit.key_binding import KeyBindings as _KeyBindings
    from prompt_toolkit.styles import Style as _PTStyle

    _HAS_PT = True
except Exception:  # noqa: BLE001
    _HAS_PT = False


def build_strategy_catalog() -> list[dict[str, Any]]:
    """返回完整策略库元数据，供 CLI `strategy list` 与 Web 开发者策略库面板共用。"""
    out: list[dict[str, Any]] = []
    for name in strategy_choices():
        spec = STRATEGY_REGISTRY[name]
        out.append({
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
        })
    return out


def build_settings_snapshot(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any]:
    """构建供 CLI 操作台与 Web 设置抽屉共用的安全配置快照（永不暴露任何密钥明文）。"""
    cfg = load_runtime_config(config_path)

    llm_presets_out: dict[str, dict[str, Any]] = {}
    for pid, meta in LLM_PROVIDER_PRESETS.items():
        sec_name = str(meta.get("secret_name") or "")
        env_var = str(meta.get("env_var") or "") or None
        key_info = (
            get_secret_masked(sec_name, env_var=env_var, path=secrets_path)
            if sec_name
            else {"configured": True, "masked": "免密钥", "source": "local"}
        )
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
            fields_out.append({
                "key": sf["key"],
                "env": sf.get("env") or "",
                "label": sf["label"],
                "status": st,
            })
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
    import platform
    from quant_system.secrets_store import default_secrets_path

    eff_cfg_path = Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH)
    eff_sec_path = Path(secrets_path) if secrets_path is not None else default_secrets_path()
    configured_secret_cnt = sum(
        1 for k in _allowed_secret_keys()
        if get_secret_masked(k, path=secrets_path).get("configured")
    )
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
        "webhook_status": webhook_status,
        "runtime_env": runtime_env,
        "strategies": list(strategy_choices()),
        "strategy_catalog": build_strategy_catalog(),
        "param_specs": DEVELOPER_PARAM_SPECS,
        "venue_guides": VENUE_ONBOARDING_GUIDES,
        "llm_guides": LLM_ONBOARDING_GUIDES,
    }


def apply_settings_update(
    payload: dict[str, Any],
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> dict[str, Any]:
    """安全应用来自 Web 设置抽屉或 CLI 操作台的配置与密钥更新（空字符串密钥自动跳过不覆盖）。"""
    current = load_runtime_config(config_path).to_dict()

    if payload.get("reset_overrides"):
        current["strategy_overrides"] = {}
        current["risk_overrides"] = {}
        current["us_custom_universe"] = []
        current["llm_temperature"] = 0.1
        current["llm_max_tokens"] = 1024
        current["llm_refresh_minutes"] = 30
        current["llm_max_age_minutes"] = 60
        current["llm_timeout_seconds"] = 30
        current["llm_news_lookback_hours"] = 48
        current["llm_json_fallback"] = True

    cfg_patch = payload.get("config") if isinstance(payload.get("config"), dict) else payload
    merged = dict(current)
    allowed_cfg_keys = {
        "ui_mode",
        "language",
        "cli_language",
        "theme_pref",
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
        "strategy_mode",
        "benchmark_symbol",
        "paper_capital_usd",
        "crypto_universe",
        "us_custom_universe",
        "dynamic_universe_enabled",
        "strategy_overrides",
        "risk_overrides",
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
        "workspace_partition",
        "crypto_exec_mode",
        "crypto_scan_pool",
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
        "live_unlock_all_strategies",
        "live_tradfi_capital_cap_usd",
        "prediction_paper_capital_usd",
        "prediction_min_edge_pct",
        "prediction_kelly_fraction",
        "prediction_horizon",
    }
    for k in allowed_cfg_keys:
        if k in cfg_patch:
            if k in {"strategy_overrides", "risk_overrides"} and isinstance(cfg_patch[k], dict):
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

    # 若用户切换了厂商且未显式指定模型，自动填入新厂商默认模型
    if "llm_provider" in cfg_patch and str(cfg_patch["llm_provider"]).strip().lower() != current["llm_provider"]:
        if not str(cfg_patch.get("llm_model") or "").strip():
            merged["llm_model"] = ""
        if "llm_base_url" not in cfg_patch:
            merged["llm_base_url"] = ""

    # 若用户切换了 venue，自动联动 market_track、workspace_partition 并清理跨渠道残留自定义网关地址
    if "venue" in cfg_patch:
        v_id = str(cfg_patch["venue"] or "").strip().lower()
        if v_id in VENUE_PRESETS:
            merged["market_track"] = VENUE_PRESETS[v_id]["market_track"]
            if "workspace_partition" not in cfg_patch:
                merged["workspace_partition"] = "crypto_omni" if v_id in {"binance", "bybit", "okx"} else "us_equity"
            if v_id != current["venue"] and not str(cfg_patch.get("venue_base_url") or "").strip():
                merged["venue_base_url"] = ""
            if v_id in {"schwab", "ibkr"}:
                merged["venue_base_url"] = ""

    new_cfg = UserRuntimeConfig.from_dict(merged)
    save_runtime_config(new_cfg, config_path)

    # 白名单校验写入非空密钥至 Windows DPAPI
    allowed_secret_keys = _allowed_secret_keys()
    secrets_in = payload.get("secrets")
    if isinstance(secrets_in, dict):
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

    clear_list = payload.get("clear_secrets")
    if isinstance(clear_list, list):
        for skey in clear_list:
            if str(skey) in allowed_secret_keys:
                delete_secret(str(skey), path=secrets_path)

    return build_settings_snapshot(config_path=config_path, secrets_path=secrets_path)


def _allowed_secret_keys() -> set[str]:
    allowed: set[str] = {"alert_webhook_url"}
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


class QuantDeveloperConsole:
    """PrismQuant Developer Quant Terminal (Trilingual en/zh-CN/zh-TW, Rich TUI, Dynamic Completion & Dual Mode)."""

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        secrets_path: Path | None = None,
        kill_switch_path: Path | None = None,
        status_path: Path | None = None,
        paper_ledger_path: Path | None = None,
        logs_dir: Path | None = None,
        risk_radar_path: Path | None = None,
        h19_watchlist_path: Path | None = None,
        input_fn: Callable[[str], str] | None = None,
        print_fn: Callable[[str], None] | None = None,
        use_rich: bool | None = None,
        initial_mode: str | None = None,
        initial_lang: str | None = None,
    ) -> None:
        self.config_path = Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH)
        self.secrets_path = secrets_path
        self.kill_switch_path = Path(kill_switch_path or KILL_SWITCH_PATH)
        self._explicit_status_path = Path(status_path) if status_path is not None else None
        self._explicit_ledger_path = Path(paper_ledger_path) if paper_ledger_path is not None else None
        self._explicit_logs_dir = Path(logs_dir) if logs_dir is not None else None
        self._explicit_radar_path = Path(risk_radar_path) if risk_radar_path is not None else None
        self._explicit_h19_path = Path(h19_watchlist_path) if h19_watchlist_path is not None else None
        self._custom_io = (input_fn is not None) or (print_fn is not None)
        self.input_fn = input_fn or input
        self.print_fn = print_fn or print
        self.use_rich = (
            bool(use_rich)
            if use_rich is not None
            else (_HAS_RICH and not self._custom_io and sys.stdout.isatty())
        )
        if not self._custom_io:
            for stream in (sys.stdout, sys.stderr):
                if hasattr(stream, "reconfigure"):
                    try:
                        stream.reconfigure(encoding="utf-8", errors="replace")
                    except Exception:  # noqa: BLE001
                        pass
        self.console = _RichConsole() if (self.use_rich and _HAS_RICH) else None
        self._managed_procs: dict[str, subprocess.Popen] = {}
        self._should_exit = False

        cfg = load_runtime_config(self.config_path)
        self.ui_mode = initial_mode if initial_mode in {"dev", "beginner"} else cfg.ui_mode
        self.lang = normalize_cli_lang(initial_lang, default=cfg.cli_language)

    def _t(self, en_text: str, zh_cn_text: str) -> str:
        return tr(self.lang, en_text, zh_cn_text)

    # ---------------- Path resolution (US Equities vs 24/7 Spot Crypto) ----------------
    def _runtime_paths(self, cfg: UserRuntimeConfig) -> tuple[Path, Path, Path, Path]:
        is_crypto = cfg.market_track == "crypto_spot"
        c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{cfg.venue}"
        st_p = self._explicit_status_path or ((c_root / "status.json") if is_crypto else STATUS_PATH)
        lg_p = self._explicit_ledger_path or ((c_root / "paper" / "ledger.json") if is_crypto else PAPER_LEDGER_PATH)
        ld_p = self._explicit_logs_dir or ((c_root / "logs") if is_crypto else LOGS_DIR)
        gen_p = (c_root / "evolved_genome.json") if is_crypto else (PAPER_LEDGER_PATH.parents[1] / "evolved_genome.json")
        return st_p, lg_p, ld_p, gen_p

    # ---------------- Output primitives (Rich TUI + plain-text dual mode) ----------------
    def out(self, text: str = "", *, style: str = "") -> None:
        if self.console is not None:
            self.console.print(text, style=style or None)
        else:
            self.print_fn(text)

    def _console_supports_unicode(self) -> bool:
        if self.console is None:
            return False
        enc = str(getattr(self.console, "encoding", "") or "").lower()
        try:
            "▀▄█┃❯".encode(enc or "utf-8")
            return True
        except Exception:  # noqa: BLE001
            return False

    def out_callout(self, title: str, lines: list[str], *, accent: str = "#60a5fa") -> None:
        """Antigravity-style clean left-accent vertical bar callout (no heavy outer box)."""
        if self.console is not None and _HAS_RICH:
            bar = "┃" if self._console_supports_unicode() else "|"
            self.console.print()
            if title:
                self.console.print(f"[{accent}]{bar}[/] [bold]{title}[/]")
            for ln in lines:
                self.console.print(f"[{accent}]{bar}[/] {ln}")
            self.console.print()
        else:
            if title:
                self.print_fn(f"| {title}")
            for ln in lines:
                self.print_fn(f"| {ln}")

    def out_panel(self, title: str, lines: list[str], *, border: str = "#334155") -> None:
        if self.console is not None and _HAS_RICH:
            self.console.print(
                _RichPanel(
                    "\n".join(lines),
                    title=f"[bold #e2e8f0]{title}[/]",
                    title_align="left",
                    border_style=border,
                    padding=(0, 2),
                    expand=False,
                )
            )
        else:
            self.print_fn(f"=== {title} ===")
            for ln in lines:
                self.print_fn(ln)

    def out_table(self, title: str, columns: list[str], rows: list[list[str]]) -> None:
        if self.console is not None and _HAS_RICH:
            tbl = _RichTable(
                title=f"[bold #e2e8f0]{title}[/]",
                title_justify="left",
                header_style="bold #94a3b8",
                border_style="#334155",
                show_lines=False,
                pad_edge=False,
            )
            num_hints = ("Price", "Avg", "Value", "PnL", "Qty", "Score", "Spread", "Slots", "Stop", "Size", "USD", "%", "bps", "Wt", "Weight", "Notional", "t-stat", "价", "额", "数", "盈", "仓", "值", "限", "槽", "权", "分")
            for col in columns:
                justify = "right" if any(k in col for k in num_hints) else "left"
                tbl.add_column(col, justify=justify)
            for r in rows:
                tbl.add_row(*[str(c) for c in r])
            self.console.print(tbl)
            return

        self.print_fn(f"\n[{title}]")
        if not rows:
            self.print_fn("  " + self._t("(no data)", "(暂无数据)"))
            return
        widths = [len(c) for c in columns]
        for r in rows:
            for i, val in enumerate(r):
                if i < len(widths):
                    widths[i] = max(widths[i], len(str(val)))
        header = " | ".join(str(c).ljust(widths[i]) for i, c in enumerate(columns))
        self.print_fn("  " + header)
        self.print_fn("  " + "-" * min(110, len(header)))
        for r in rows:
            self.print_fn("  " + " | ".join(str(v).ljust(widths[i]) for i, v in enumerate(r)))

    # ---------------- Antigravity-Inspired Logo & Telemetry Header ----------------
    def render_startup_header(self) -> None:
        data = self._collect_status_data()
        cfg = data["config"]
        st = data["status"]
        lg = data["ledger"]
        prog = data["paper_progress"]
        eq = float(st.get("equity", lg.get("cash", cfg["paper_capital_usd"])))
        init_cap = float(lg.get("initial_capital", cfg["paper_capital_usd"]) or cfg["paper_capital_usd"] or 10000.0)
        ret_pct = ((eq / init_cap) - 1.0) * 100.0 if init_cap > 0 else 0.0
        track_lbl = self._t("24/7 Spot Crypto", "7×24 加密现货") if cfg["market_track"] == "crypto_spot" else self._t("US Equities", "美股常规证券")
        resolved_model = cfg["llm_model"] or LLM_PROVIDER_PRESETS.get(cfg["llm_provider"], {}).get("default_model", "") or "custom"
        llm_line = (
            f"{cfg['llm_provider']} · {resolved_model} · T={cfg['llm_temperature']}"
            if cfg["llm_enabled"]
            else self._t("AI Filter OFF (Rules Only)", "AI 过滤已关闭（纯规则）")
        )
        ws_path = str(Path.cwd()).replace("\\", "/")
        kill_on = bool(data["kill_switch"])
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        llm_meta = (snap.get("llm_presets") or {}).get(cfg["llm_provider"], {})
        llm_key_ok = (not llm_meta.get("requires_key", True)) or bool((llm_meta.get("key_status") or {}).get("configured"))

        if self.console is not None and _HAS_RICH:
            logo_rows = (
                render_prism_logo_markup()
                if self._console_supports_unicode()
                else [f"[bold #60a5fa]{ln}[/]" for ln in render_prism_logo_ascii()]
            )
            eq_color = "#10b981" if ret_pct >= 0 else "#f43f5e"
            arm_badge = "[bold #f43f5e]KILL ACTIVE[/]" if kill_on else "[#10b981]ARMED[/]"
            info_rows = [
                f"[bold #60a5fa]PrismQuant CLI[/]  [bold #cbd5e1]{VERSION_DISPLAY}[/]  [dim]· {self.lang}[/]",
                f"[#e2e8f0]{cfg['venue'].upper()}[/] [dim]({track_lbl}) ·[/] [#cbd5e1]{cfg['strategy_mode']}[/]",
                f"[#cbd5e1]{llm_line}[/]",
                f"[dim]{ws_path}[/]",
                f"[{eq_color}]${eq:,.2f}[/] [dim]({ret_pct:+.2f}%) · Paper {prog['calendar_days']}/{prog['min_calendar_days']}d ·[/] {arm_badge}",
                f"[dim]{self._t('Mode', '模式')}: {self.ui_mode} · {self._t('Overrides', '覆盖')}: {len(cfg.get('strategy_overrides') or {}) + len(cfg.get('risk_overrides') or {})}[/]",
                "",
            ]
            grid = _RichTable.grid(padding=(0, 3))
            grid.add_column(no_wrap=True)
            grid.add_column(overflow="fold")
            for idx in range(max(len(logo_rows), len(info_rows))):
                l_col = logo_rows[idx] if idx < len(logo_rows) else ""
                r_col = info_rows[idx] if idx < len(info_rows) else ""
                grid.add_row(l_col, r_col)
            self.console.print()
            self.console.print(grid)
        else:
            for ln in render_prism_logo_ascii():
                self.print_fn(ln)
            self.print_fn(f"PrismQuant CLI {VERSION_DISPLAY} [{self.lang}]")
            self.print_fn(f"Venue: {cfg['venue'].upper()} ({track_lbl}) | Strategy: {cfg['strategy_mode']}")
            self.print_fn(f"AI: {llm_line} | Equity: ${eq:,.2f} ({ret_pct:+.2f}%)")
            self.print_fn(f"Workspace: {ws_path}")

        # Contextual vertical-bar callout
        if kill_on:
            self.out_callout(
                self._t("KILL_SWITCH ACTIVE", "紧急停止开关已激活"),
                [
                    self._t(
                        "All new entries & automated orders are halted. Type `resume` to restore trading.",
                        "已拦截所有新开仓与自动委托。输入 `resume` 解除急停状态。",
                    ),
                ],
                accent="#f43f5e",
            )
        elif cfg["llm_enabled"] and not llm_key_ok:
            sec_k = llm_meta.get("secret_name") or f"{cfg['llm_provider']}_api_key"
            self.out_callout(
                self._t("API Key Not Configured", "AI 模型密钥未配置"),
                [
                    self._t(
                        f"Active provider `{cfg['llm_provider']}` has no stored key. Run `guide {cfg['llm_provider']}` or `secret set {sec_k}`.",
                        f"当前厂商 `{cfg['llm_provider']}` 尚未录入密钥，请输入 `guide {cfg['llm_provider']}` 或 `secret set {sec_k}`。",
                    ),
                ],
                accent="#f59e0b",
            )
        else:
            self.out_callout(
                self._t("Developer Quant Cockpit Ready", "开发者量化终端已就绪"),
                [
                    self._t(
                        "Type `help` or `?` for shortcuts · `doctor` for $0 preflight · `watch` for live TUI · `lang zh-CN|zh-TW|en` to switch language.",
                        "输入 `help` 或 `?` 查指令 · `doctor` 零费用自检 · `watch` 实时大屏 · `lang en|zh-CN|zh-TW` 随时切语言。",
                    ),
                ],
                accent="#60a5fa",
            )

    # ---------------- Single-line command parser & dispatcher ----------------
    def _command_handlers(self) -> dict[str, Callable[[list[str], bool], int]]:
        return {
            "help": self._cmd_help,
            "?": self._cmd_shortcuts,
            "shortcuts": self._cmd_shortcuts,
            "lang": self._cmd_lang,
            "language": self._cmd_lang,
            "mode": self._cmd_mode,
            "status": self._cmd_status,
            "doctor": self._cmd_doctor,
            "watch": self._cmd_watch,
            "positions": self._cmd_positions,
            "pos": self._cmd_positions,
            "orders": self._cmd_orders,
            "fills": self._cmd_fills,
            "quote": self._cmd_quote,
            "q": self._cmd_quote,
            "signals": self._cmd_signals,
            "sig": self._cmd_signals,
            "manifold": self._cmd_manifold,
            "lab": self._cmd_lab,
            "risk": self._cmd_risk,
            "radar": self._cmd_radar,
            "partition": self._cmd_partition,
            "perp": self._cmd_perp,
            "predict": self._cmd_predict,
            "watchlist": self._cmd_watchlist,
            "h19": self._cmd_watchlist,
            "logs": self._cmd_logs,
            "strategy": self._cmd_strategy,
            "strat": self._cmd_strategy,
            "params": self._cmd_params,
            "param": self._cmd_params,
            "universe": self._cmd_universe,
            "venue": self._cmd_venue,
            "llm": self._cmd_llm,
            "secret": self._cmd_secret,
            "guide": self._cmd_guide,
            "wizard": self._cmd_wizard,
            "start": self._cmd_start,
            "stop": self._cmd_stop,
            "ps": self._cmd_ps,
            "open": self._cmd_open,
            "kill": self._cmd_kill,
            "resume": self._cmd_resume,
            "backtest": self._cmd_backtest,
            "validate": self._cmd_validate,
            "evolve": self._cmd_evolve,
            "health": self._cmd_health,
            "config": self._cmd_config,
            "banner": self._cmd_banner,
            "clear": self._cmd_clear,
            "cls": self._cmd_clear,
            "exit": self._cmd_exit,
            "quit": self._cmd_exit,
        }

    def execute_line(self, line: str) -> int:
        raw = str(line or "").strip()
        if not raw or raw.startswith("#"):
            return 0
        if raw.startswith("/"):
            raw = raw[1:].strip()
        try:
            tokens = shlex.split(raw)
        except ValueError as err:
            self.out(self._t(f"Command parse error: {err}", f"命令语法解析失败：{err}"), style="red")
            return 1
        if not tokens:
            return 0

        cmd = tokens[0].lower()
        args = tokens[1:]
        as_json = "--json" in args
        clean_args = [a for a in args if a != "--json"]

        handlers = self._command_handlers()
        fn = handlers.get(cmd)
        if fn is None:
            close = difflib.get_close_matches(cmd, sorted(handlers.keys()), n=2, cutoff=0.55)
            if close:
                sug = ", ".join(f"`{c}`" for c in close)
                self.out(
                    self._t(
                        f"Unknown command `{cmd}`. Did you mean {sug}? (Type `help` or `?`)",
                        f"未知命令 `{cmd}`。你是否想输入 {sug}？（输入 `help` 或 `?` 查看全部指令）",
                    ),
                    style="yellow",
                )
            else:
                self.out(
                    self._t(
                        f"Unknown command `{cmd}`. Type `help` for all commands, or `mode beginner` for guided mode.",
                        f"未知命令 `{cmd}`。输入 `help` 查看全部专业开发者命令，或输入 `mode beginner` 切换新手模式。",
                    ),
                    style="yellow",
                )
            return 1
        try:
            return fn(clean_args, as_json)
        except Exception as err:  # noqa: BLE001
            self.out(
                self._t(f"Command error [{type(err).__name__}]: {err}", f"命令执行异常 [{type(err).__name__}]：{err}"),
                style="red",
            )
            return 1

    # ---------------- Core developer commands ----------------
    def _cmd_exit(self, _args: list[str], _as_json: bool) -> int:
        self._should_exit = True
        self.out(self._t("Exited PrismQuant CLI.", "已退出 PrismQuant 开发者量化操作台。"), style="bright_black")
        return 0

    def _cmd_clear(self, _args: list[str], _as_json: bool) -> int:
        if self.console is not None:
            self.console.clear()
        return 0

    def _cmd_banner(self, _args: list[str], _as_json: bool) -> int:
        self.render_startup_header()
        return 0

    def _cmd_shortcuts(self, _args: list[str], _as_json: bool) -> int:
        lines = [
            f"Tab           {self._t('Dynamic command / 2026 model / param / venue autocomplete', '动态命令 / 2026 模型 / 参数 / 渠道 Tab 补全')}",
            f"Up / Down     {self._t('Navigate persistent CLI command history', '翻阅持久化历史命令记录')}",
            f"Ctrl+L        {self._t('Clear terminal screen and redraw PrismQuant logo header', '清屏并重绘 PrismQuant Logo 启动头')}",
            f"Ctrl+C        {self._t('Abort current input or exit `watch` live cockpit', '中断当前输入或退出 `watch` 实时监控')}",
            f"Ctrl+D        {self._t('Exit PrismQuant CLI', '退出 PrismQuant CLI')}",
            "",
            f"{self._t('Power commands', '高频开发者指令')}:",
            "  status · doctor · watch · radar · watchlist · params diff · llm model · open · lang en|zh-CN|zh-TW",
        ]
        self.out_callout(self._t("Keyboard Shortcuts & Quick Actions", "快捷键与高频指令速查"), lines, accent="#60a5fa")
        return 0

    def _cmd_help(self, args: list[str], _as_json: bool) -> int:
        rows = [
            [
                self._t("Monitor & Control", "监控与进程"),
                "status [--json] | doctor [--json] | watch [sec] | ps | start paper|dashboard | stop [name] | open | logs [N] [--type T]",
            ],
            [
                self._t("Market & Ledger", "盘口与账本"),
                "quote <SYM...> | positions | orders | fills [N] | signals | manifold | risk | radar [--refresh] | watchlist [N]",
            ],
            [
                self._t("Omni Partitions", "三域分区分控"),
                "partition [us_equity|crypto_omni|prediction] | perp scan|paper|audit | predict scan|bet",
            ],
            [
                self._t("Strategy & Tuning", "策略与调参"),
                "strategy list|info <id>|use <id> | params show [group]|diff|set <k> <v>|reset | universe list|add|rm|reset",
            ],
            [
                self._t("Research & Safety", "回测与安全"),
                "lab status|stress|gex|debate|rmt|overfit [--run] | universe dynamic on|off|status | backtest | validate | evolve | kill | resume",
            ],
            [
                self._t("Venues & AI 2026", "渠道与模型"),
                "venue list|use <id>|test [id]|guide <id> | llm list|use <id>|model [id]|temp|on|off|test|guide <id>",
            ],
            [
                self._t("Vault & Config", "密钥与配置"),
                "secret list|set <key>|del <key> | guide <id> | wizard [venue|llm] | config show|reset",
            ],
            [
                self._t("Session & i18n", "会话与多语言"),
                "lang en|zh-CN|zh-TW | mode dev|beginner | ? (shortcuts) | banner | clear | exit",
            ],
        ]
        self.out_table(
            self._t(
                f"PrismQuant {VERSION_DISPLAY} · Developer Quant CLI Reference (/ prefix & Tab supported)",
                f"PrismQuant {VERSION_DISPLAY} · 开发者量化命令速查（支持 / 前缀与 Tab 补全）",
            ),
            [self._t("Domain", "功能域"), self._t("Command Syntax", "命令语法")],
            rows,
        )
        if args:
            self.out(
                self._t(
                    "Tip: run `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama` for step-by-step setup.",
                    "提示：查看具体券商或模型配置教程请输入 `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|openrouter|gemini|ollama`。",
                )
            )
        return 0

    def _cmd_lang(self, args: list[str], as_json: bool) -> int:
        if not args:
            if as_json:
                self.out(json.dumps({"cli_language": self.lang, "supported": list(SUPPORTED_CLI_LANGS)}, ensure_ascii=False))
                return 0
            self.out(
                self._t(
                    f"Current CLI language: `{self.lang}` (options: `lang en` | `lang zh-CN` | `lang zh-TW`)",
                    f"当前 CLI 语言：`{self.lang}`（可选：`lang en` 英文 | `lang zh-CN` 简体中文 | `lang zh-TW` 繁體中文）",
                )
            )
            return 0
        raw_target = args[0].strip()
        target = normalize_cli_lang(raw_target, default="")
        if target not in SUPPORTED_CLI_LANGS:
            self.out(
                self._t(
                    f"Unsupported language `{raw_target}`. Use `lang en`, `lang zh-CN`, or `lang zh-TW`.",
                    f"不支持的语言 `{raw_target}`，请输入 `lang en`、`lang zh-CN` 或 `lang zh-TW`。",
                ),
                style="yellow",
            )
            return 1
        self.lang = target
        apply_settings_update({"config": {"cli_language": target}}, config_path=self.config_path, secrets_path=self.secrets_path)
        self.out(
            self._t(
                f"✓ CLI language switched to `{target}` (persisted).",
                f"✓ CLI 语言已切换为 `{target}`（已持久化保存）。",
            ),
            style="green",
        )
        return 0

    def _cmd_mode(self, args: list[str], _as_json: bool) -> int:
        if not args:
            disp_mode = "pro" if self.ui_mode == "dev" else self.ui_mode
            self.out(
                self._t(
                    f"Current UI mode: `{disp_mode}` (use `mode pro` or `mode beginner`)",
                    f"当前视图模式：{disp_mode}（可选：`mode pro` 专业模式 | `mode beginner` 新手模式）",
                )
            )
            return 0
        target = args[0].strip().lower()
        if target in {"simple", "novice", "beginner", "新手"}:
            target = "beginner"
        elif target in {"dev", "pro", "developer", "professional", "专业", "專業", "开发者"}:
            target = "dev"
        else:
            self.out(self._t("Invalid mode. Use `mode pro` or `mode beginner`.", "无效模式，请输入 `mode pro` 或 `mode beginner`。"), style="yellow")
            return 1
        self.ui_mode = target
        apply_settings_update({"config": {"ui_mode": target}}, config_path=self.config_path, secrets_path=self.secrets_path)
        self.out(
            self._t(
                f"✓ Switched to {'Pro Mode (pro)' if target == 'dev' else 'Beginner Mode (beginner)'}.",
                f"✓ 已切换为：{'专业模式 (pro)' if target == 'dev' else '新手模式 (beginner)'}",
            ),
            style="green",
        )
        return 0

    def _collect_status_data(self) -> dict[str, Any]:
        cfg = load_runtime_config(self.config_path)
        st_p, lg_p, ld_p, gen_p = self._runtime_paths(cfg)
        st = _read_json_safe(st_p)
        lg = _read_json_safe(lg_p)
        gen = _read_json_safe(gen_p)
        prog = paper_progress(logs_dir=ld_p, ledger_path=lg_p)
        kill_on = is_kill_switch_active(self.kill_switch_path)
        procs = {
            name: {"pid": p.pid, "alive": p.poll() is None}
            for name, p in self._managed_procs.items()
        }
        return {
            "version": VERSION_DISPLAY,
            "ui_mode": self.ui_mode,
            "cli_language": self.lang,
            "config": cfg.to_dict(),
            "status": st,
            "ledger": lg,
            "genome": gen,
            "paper_progress": prog,
            "kill_switch": kill_on,
            "managed_processes": procs,
        }

    def _cmd_status(self, _args: list[str], as_json: bool) -> int:
        data = self._collect_status_data()
        if as_json:
            self.out(json.dumps(data, ensure_ascii=False, indent=2))
            return 0
        cfg = data["config"]
        st = data["status"]
        lg = data["ledger"]
        prog = data["paper_progress"]
        eq = st.get("equity", lg.get("cash", cfg["paper_capital_usd"]))
        cash = st.get("cash", lg.get("cash", cfg["paper_capital_usd"]))
        pos_cnt = len(st.get("positions") or lg.get("positions") or {})
        ord_cnt = len(st.get("open_orders") or [])
        track_lbl = self._t("24/7 Spot Crypto", "7×24 加密现货轨") if cfg["market_track"] == "crypto_spot" else self._t("US Equities", "美股常规证券轨")
        kill_txt = self._t("[ACTIVE]", "[已激活]") if data["kill_switch"] else self._t("ARMED/OK", "正常放行")
        llm_state = self._t("ON", "启用") if cfg["llm_enabled"] else self._t("OFF", "已关闭")
        lines = [
            self._t(
                f"Version / Mode : PrismQuant {VERSION_DISPLAY} · mode={self.ui_mode} · lang={self.lang} · kill={kill_txt}",
                f"版本 / 模式 : PrismQuant {VERSION_DISPLAY} · 模式={self.ui_mode} · 语言={self.lang} · 急停={kill_txt}",
            ),
            self._t(
                f"Venue / Track  : {cfg['venue'].upper()} ({track_lbl}) · strategy={cfg['strategy_mode']}",
                f"渠道 / 轨道 : {cfg['venue'].upper()} ({track_lbl}) · 策略={cfg['strategy_mode']}",
            ),
            self._t(
                f"Account Equity : Equity=${float(eq):,.2f} · Cash=${float(cash):,.2f} · Positions={pos_cnt} · Orders={ord_cnt}",
                f"账户权益    : Equity=${float(eq):,.2f} · Cash=${float(cash):,.2f} · 持仓={pos_cnt} · 挂单={ord_cnt}",
            ),
            self._t(
                f"AI Gateway     : {llm_state} · {cfg['llm_provider']} ({cfg['llm_model'] or 'default'}) · T={cfg['llm_temperature']} · MaxTok={cfg['llm_max_tokens']}",
                f"AI 网关     : {llm_state} · {cfg['llm_provider']} ({cfg['llm_model'] or 'default'}) · T={cfg['llm_temperature']} · MaxTok={cfg['llm_max_tokens']}",
            ),
            self._t(
                f"3M Validation  : Cal {prog['calendar_days']}/{prog['min_calendar_days']}d · Trad {prog['trading_days']}/{prog['min_trading_days']}d",
                f"3 个月验收  : 日历 {prog['calendar_days']}/{prog['min_calendar_days']} 天 · 交易日 {prog['trading_days']}/{prog['min_trading_days']} 天",
            ),
            self._t(
                f"Dev Overrides  : strategy_overrides={len(cfg.get('strategy_overrides') or {})} · risk_overrides={len(cfg.get('risk_overrides') or {})}",
                f"开发者覆盖  : strategy_overrides={len(cfg.get('strategy_overrides') or {})} 项 · risk_overrides={len(cfg.get('risk_overrides') or {})} 项",
            ),
        ]
        if data["managed_processes"]:
            ps_str = ", ".join(f"{k}(PID {v['pid']} {'UP' if v['alive'] else 'EXIT'})" for k, v in data["managed_processes"].items())
            lines.append(self._t(f"Managed Procs  : {ps_str}", f"托管进程    : {ps_str}"))
        self.out_panel(self._t("PrismQuant Runtime Overview", "PrismQuant 实时运行全景"), lines)
        return 0

    def _cmd_doctor(self, _args: list[str], as_json: bool) -> int:
        """Instant $0 local preflight diagnostics tree (zero orders, zero LLM tokens)."""
        data = self._collect_status_data()
        cfg = data["config"]
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        v_meta = (snap.get("venue_presets") or {}).get(cfg["venue"], {})
        l_meta = (snap.get("llm_presets") or {}).get(cfg["llm_provider"], {})
        st_p, lg_p, _ld_p, _gen_p = self._runtime_paths(load_runtime_config(self.config_path))
        prog = data["paper_progress"]
        dash_up = _is_port_listening("127.0.0.1", 8770)
        usage_p = RUNTIME / "llm" / "usage.json"
        usage_d = _read_json_safe(usage_p)
        spent = float(usage_d.get("spent_usd", 0.0) or 0.0)
        cap = float(cfg.get("llm_cost_cap_usd", 10.0) or 10.0)

        llm_model_disp = cfg["llm_model"] or "default"
        llm_en_txt = f"{cfg['llm_provider']} / {llm_model_disp} · budget ${spent:.3f}/${cap:.2f}"
        llm_zh_txt = f"{cfg['llm_provider']} / {llm_model_disp} · 预算 ${spent:.3f}/${cap:.2f}"
        checks: list[dict[str, Any]] = [
            {
                "name": "config",
                "level": "ok",
                "detail": self._t(
                    f"Config ready ({self.config_path.name}) · mode={self.ui_mode} · cli_lang={self.lang}",
                    f"运行配置就绪 ({self.config_path.name}) · 模式={self.ui_mode} · CLI语言={self.lang}",
                ),
            },
            {
                "name": "venue",
                "level": "ok" if (v_meta.get("credentials_configured") or v_meta.get("supports_public_quotes_without_key")) else "warn",
                "detail": self._t(
                    f"Venue {cfg['venue'].upper()} ({cfg['market_track']}) · {'credentials ready' if v_meta.get('credentials_configured') else ('zero-key public paper quotes' if v_meta.get('supports_public_quotes_without_key') else 'credentials missing')}",
                    f"渠道 {cfg['venue'].upper()} ({cfg['market_track']}) · {'凭据已就绪' if v_meta.get('credentials_configured') else ('免密钥公开模拟行情' if v_meta.get('supports_public_quotes_without_key') else '尚未配置凭据')}",
                ),
            },
            {
                "name": "llm",
                "level": "ok" if ((not cfg["llm_enabled"]) or (not l_meta.get("requires_key", True)) or (l_meta.get("key_status") or {}).get("configured")) else "warn",
                "detail": self._t(
                    f"AI Gateway {'OFF (rules only)' if not cfg['llm_enabled'] else llm_en_txt}",
                    f"AI 网关 {'已关闭（纯规则）' if not cfg['llm_enabled'] else llm_zh_txt}",
                ),
            },
            {
                "name": "kill_switch",
                "level": "fail" if data["kill_switch"] else "ok",
                "detail": self._t(
                    "KILL_SWITCH ACTIVE (entries halted)" if data["kill_switch"] else "KILL_SWITCH clear · Live hard gate locked (<= $100, 1.0x)",
                    "紧急停止已激活（已禁止开仓）" if data["kill_switch"] else "急停正常放行 · 实盘硬门禁锁死 (≤$100 · 1.0×)",
                ),
            },
            {
                "name": "paper_ledger",
                "level": "ok" if lg_p.is_file() else "warn",
                "detail": self._t(
                    f"Ledger {'found' if lg_p.is_file() else 'not initialized yet'} · Validation Cal {prog['calendar_days']}/{prog['min_calendar_days']}d · Trad {prog['trading_days']}/{prog['min_trading_days']}d",
                    f"模拟账本{'已存在' if lg_p.is_file() else '尚未初始化'} · 验收进度 日历 {prog['calendar_days']}/{prog['min_calendar_days']}天 · 交易日 {prog['trading_days']}/{prog['min_trading_days']}天",
                ),
            },
            {
                "name": "services",
                "level": "ok" if dash_up else "info",
                "detail": self._t(
                    f"Dashboard 127.0.0.1:8770 {'UP' if dash_up else 'OFFLINE (run `start dashboard`)'} · Status snapshot {'present' if st_p.is_file() else 'pending'}",
                    f"本地看板 127.0.0.1:8770 {'运行中' if dash_up else '未启动（可输入 `start dashboard`）'} · 状态快照{'已同步' if st_p.is_file() else '待生成'}",
                ),
            },
        ]

        if as_json:
            self.out(json.dumps({"ok": all(c["level"] != "fail" for c in checks), "checks": checks}, ensure_ascii=False, indent=2))
            return 0 if all(c["level"] != "fail" for c in checks) else 1

        rendered: list[str] = []
        for c in checks:
            if self.console is not None and _HAS_RICH:
                ico = {"ok": "[#10b981]✓[/]", "warn": "[#f59e0b]![/]", "fail": "[bold #f43f5e]✗[/]", "info": "[#60a5fa]•[/]"}[c["level"]]
            else:
                ico = {"ok": "[OK]", "warn": "[WARN]", "fail": "[FAIL]", "info": "[INFO]"}[c["level"]]
            rendered.append(f"{ico} {c['detail']}")
        self.out_callout(
            self._t("PrismQuant Preflight Doctor ($0 Read-Only)", "PrismQuant 零费用快速体检 ($0 只读)"),
            rendered,
            accent="#10b981" if all(c["level"] not in {"fail", "warn"} for c in checks) else "#f59e0b",
        )
        return 0 if all(c["level"] != "fail" for c in checks) else 1

    def _cmd_watch(self, args: list[str], _as_json: bool) -> int:
        interval = 2.0
        if args:
            try:
                interval = max(0.5, min(30.0, float(args[0])))
            except ValueError:
                pass
        if not (self.use_rich and _HAS_RICH):
            self.out(self._t("Live TUI unavailable on non-TTY stream; printing snapshot:", "当前终端不支持全屏动态刷新，已输出一次实时状态快照："))
            return self._cmd_status([], False)

        def _render_live():
            d = self._collect_status_data()
            cfg = d["config"]
            st = d["status"]
            lg = d["ledger"]
            prog = d["paper_progress"]
            eq = float(st.get("equity", lg.get("cash", cfg["paper_capital_usd"])))
            cash = float(st.get("cash", lg.get("cash", cfg["paper_capital_usd"])))
            daily_pnl = float(st.get("daily_pnl", 0.0) or 0.0)
            positions = st.get("positions") or lg.get("positions") or {}
            open_pnl = 0.0
            for info in (positions.values() if isinstance(positions, dict) else []):
                if isinstance(info, dict):
                    qty = float(info.get("quantity", 0.0))
                    avg = float(info.get("avg_price", 0.0))
                    mv = float(info.get("market_value", qty * avg))
                    open_pnl += mv - qty * avg

            # 1) Top KPI strip
            kpi_tbl = _RichTable.grid(expand=True)
            for _ in range(5):
                kpi_tbl.add_column(ratio=1)
            dp_col = "green" if daily_pnl >= 0 else "red"
            op_col = "green" if open_pnl >= 0 else "red"
            kill_tag = "[bold red]KILL ACTIVE[/]" if d["kill_switch"] else "[green]ARMED[/]"
            kpi_tbl.add_row(
                f"[dim]{self._t('Equity', '总权益')}[/]\n[bold #f8fafc]${eq:,.2f}[/]",
                f"[dim]{self._t('Cash', '可用现金')}[/]\n[bold #cbd5e1]${cash:,.2f}[/]",
                f"[dim]{self._t('Open PnL', '浮动盈亏')}[/]\n[{op_col}]{open_pnl:+,.2f}[/]",
                f"[dim]{self._t('Daily PnL', '当日盈亏')}[/]\n[{dp_col}]{daily_pnl:+,.2f}[/]",
                f"[dim]{self._t('Validation', '3月验收')}[/]\n[#60a5fa]{prog['calendar_days']}/{prog['min_calendar_days']}d[/] · {kill_tag}",
            )

            # 2) Positions table
            pos_tbl = _RichTable(
                title=f"[bold #cbd5e1]{self._t('Positions', '当前持仓')}[/]",
                title_justify="left",
                border_style="#334155",
                header_style="bold #94a3b8",
                expand=True,
            )
            pos_tbl.add_column(self._t("Symbol", "代码"), style="bold")
            if self.lang != "en":
                pos_tbl.add_column(self._t("Name", "名称"))
            pos_tbl.add_column(self._t("Qty", "数量"), justify="right")
            pos_tbl.add_column(self._t("Avg Px", "均价"), justify="right")
            pos_tbl.add_column(self._t("Mkt Val", "市值 USD"), justify="right")
            pos_tbl.add_column(self._t("Open PnL", "浮盈 USD"), justify="right")
            if isinstance(positions, dict) and positions:
                for sym, info in sorted(positions.items()):
                    if not isinstance(info, dict):
                        continue
                    qty = float(info.get("quantity", 0.0))
                    avg = float(info.get("avg_price", 0.0))
                    mv = float(info.get("market_value", qty * avg))
                    pnl = mv - qty * avg
                    p_str = f"[green]+${pnl:,.2f}[/green]" if pnl >= 0 else f"[red]-${abs(pnl):,.2f}[/red]"
                    row = [sym]
                    if self.lang != "en":
                        row.append(cn_name(sym) or "-")
                    row.extend([f"{qty:.4f}", f"${avg:,.2f}", f"${mv:,.2f}", p_str])
                    pos_tbl.add_row(*row)
            else:
                empty_row = ["-", self._t("Flat (No Open Positions)", "当前空仓"), "0", "-", "$0.00"]
                if self.lang != "en":
                    empty_row.append("$0.00")
                pos_tbl.add_row(*empty_row)

            # 3) Top signals & AI lights strip
            sigs = st.get("signals") or {}
            sig_items = [
                (sym, info) for sym, info in sigs.items() if isinstance(info, dict)
            ]
            sig_items.sort(key=lambda kv: float(kv[1].get("score", -999.0) or -999.0), reverse=True)
            sig_chips: list[str] = []
            for sym, info in sig_items[:6]:
                sc = info.get("score")
                sc_txt = f"{float(sc):.1f}" if isinstance(sc, (int, float)) else "-"
                light = str(info.get("llm_light") or "green").lower()
                l_col = {"green": "green", "yellow": "yellow", "red": "red"}.get(light, "dim")
                sig_chips.append(f"[bold]{sym}[/] {sc_txt} [{l_col}]●[/]")
            sig_line = (
                f"[dim]{self._t('Top Signals', '头部信号')}:[/] " + ("  ".join(sig_chips) if sig_chips else self._t("waiting for market scan", "等待行情扫描"))
            )

            # 4) Latest events tail
            _st_p, _lg_p, ld_p, _gen_p = self._runtime_paths(load_runtime_config(self.config_path))
            rec_evs = Journal(ld_p).recent_events(limit=3)
            ev_lines = [
                f"[dim]{str(e.get('ts') or '')[:19]}[/] [#60a5fa]{e.get('event', '-')}[/] {json.dumps(e.get('data') or {}, ensure_ascii=False)[:64]}"
                for e in reversed(rec_evs)
            ] or [f"[dim]{self._t('No recent runtime events.', '暂无最新运行事件。')}[/]"]

            ts = datetime.now().strftime("%H:%M:%S")
            title = f"[bold #60a5fa]PrismQuant {VERSION_DISPLAY}[/] · LIVE COCKPIT ({cfg['venue'].upper()} / {cfg['strategy_mode']} / {cfg['llm_model'] or cfg['llm_provider']})"
            subtitle = self._t(
                f"Sync {ts} · Refresh {interval:.1f}s · Press Ctrl+C to return",
                f"同步 {ts} · 每 {interval:.1f}s 刷新 · 按 Ctrl+C 返回命令台",
            )
            body = _RichGroup(kpi_tbl, _RichRule(style="#1e293b"), pos_tbl, sig_line, _RichRule(style="#1e293b"), "\n".join(ev_lines))
            return _RichPanel(body, title=title, subtitle=subtitle, border_style="#334155", padding=(0, 1))

        try:
            with _RichLive(_render_live(), refresh_per_second=2, console=self.console) as live:
                while True:
                    time.sleep(interval)
                    live.update(_render_live())
        except KeyboardInterrupt:
            self.out(self._t("Exited live cockpit.", "已退出实时监控视图。"), style="bright_black")
        return 0

    def _cmd_positions(self, _args: list[str], as_json: bool) -> int:
        d = self._collect_status_data()
        pos = d["status"].get("positions") or d["ledger"].get("positions") or {}
        if as_json:
            self.out(json.dumps(pos, ensure_ascii=False, indent=2))
            return 0
        rows: list[list[str]] = []
        for sym, info in sorted(pos.items()):
            if not isinstance(info, dict):
                continue
            qty = float(info.get("quantity", 0.0))
            avg = float(info.get("avg_price", 0.0))
            mv = float(info.get("market_value", qty * avg))
            pnl = mv - qty * avg
            pct = (pnl / (qty * avg) * 100.0) if (qty * avg) > 0 else 0.0
            if self.lang == "en":
                rows.append([sym, f"{qty:.4f}", f"${avg:,.4f}", f"${mv:,.2f}", f"{pnl:+,.2f} ({pct:+.2f}%)"])
            else:
                rows.append([sym, cn_name(sym) or "-", f"{qty:.4f}", f"${avg:,.4f}", f"${mv:,.2f}", f"{pnl:+,.2f} ({pct:+.2f}%)"])
        cols = (
            ["Symbol", "Qty", "Avg Cost", "Mkt Value", "Open PnL"]
            if self.lang == "en"
            else [self._t("Symbol", "代码"), self._t("Name", "中文名"), self._t("Qty", "持仓数"), self._t("Avg Cost", "成本均价"), self._t("Mkt Value", "市值 USD"), self._t("Open PnL", "浮盈")]
        )
        self.out_table(self._t("Open Positions", "当前持仓明细"), cols, rows)
        return 0

    def _cmd_orders(self, _args: list[str], as_json: bool) -> int:
        d = self._collect_status_data()
        orders = d["status"].get("open_orders") or d["ledger"].get("open_orders") or []
        if as_json:
            self.out(json.dumps(orders, ensure_ascii=False, indent=2))
            return 0
        rows = [
            [
                str(o.get("order_id", "-"))[:14],
                str(o.get("symbol", "-")),
                str(o.get("side", "-")),
                f"{float(o.get('quantity', 0)):.4f}",
                f"${float(o.get('limit_price', 0)):,.4f}",
                str(o.get("status", "-")),
            ]
            for o in (orders if isinstance(orders, list) else [])
        ]
        self.out_table(
            self._t("Open Limit Orders", "未成交挂单"),
            [self._t("Order ID", "订单号"), self._t("Symbol", "标的"), self._t("Side", "方向"), self._t("Qty", "数量"), self._t("Limit Px", "限价"), self._t("Status", "状态")],
            rows,
        )
        return 0

    def _cmd_fills(self, args: list[str], as_json: bool) -> int:
        limit = 15
        if args and args[0].isdigit():
            limit = max(1, min(200, int(args[0])))
        d = self._collect_status_data()
        fills = list(d["ledger"].get("fills") or [])[-limit:]
        if as_json:
            self.out(json.dumps(fills, ensure_ascii=False, indent=2))
            return 0
        rows = [
            [
                str(f.get("filled_at") or f.get("at") or "-")[:19],
                str(f.get("symbol", "-")),
                str(f.get("side", "-")),
                f"{float(f.get('quantity', 0)):.4f}",
                f"${float(f.get('price', 0)):,.4f}",
                f"${float(f.get('notional', 0)):,.2f}",
            ]
            for f in reversed(fills)
        ]
        self.out_table(
            self._t(f"Recent {len(rows)} Fills", f"最近 {len(rows)} 笔成交记录"),
            [self._t("Time", "时间"), self._t("Symbol", "标的"), self._t("Side", "方向"), self._t("Qty", "数量"), self._t("Fill Px", "成交价"), self._t("Notional USD", "成交额 USD")],
            rows,
        )
        return 0

    def _cmd_quote(self, args: list[str], as_json: bool) -> int:
        cfg = load_runtime_config(self.config_path)
        syms = [s.strip().upper() for s in args if s.strip()]
        if not syms:
            syms = ["BTCUSDT", "ETHUSDT"] if cfg.market_track == "crypto_spot" else ["SPY", "QQQ"]
        client = create_venue_client(cfg.venue, cfg, secrets_path=self.secrets_path)
        quotes = client.quotes(syms)
        if as_json:
            payload = {
                k: {"bid": q.bid, "ask": q.ask, "last": q.last, "ts": q.timestamp.isoformat()}
                for k, q in quotes.items()
            }
            self.out(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        rows: list[list[str]] = []
        for sym in syms:
            q = quotes.get(sym)
            if q is None:
                row = [sym, "-", "-", "-", self._t("No Quote", "无报价")]
                if self.lang != "en":
                    row.insert(1, cn_name(sym) or "-")
                rows.append(row)
                continue
            mid = (q.bid + q.ask) / 2.0 if (q.bid > 0 and q.ask > 0) else q.last
            spread_bps = ((q.ask - q.bid) / mid * 10_000.0) if (mid > 0 and q.ask >= q.bid > 0) else 0.0
            row = [sym, f"${q.bid:,.4f}", f"${q.ask:,.4f}", f"${q.last:,.4f}", f"{spread_bps:.1f} bps"]
            if self.lang != "en":
                row.insert(1, cn_name(sym) or "-")
            rows.append(row)
        cols = (
            ["Symbol", "Bid", "Ask", "Last", "Spread bps"]
            if self.lang == "en"
            else [self._t("Symbol", "标的"), self._t("Name", "名称"), self._t("Bid", "买一 Bid"), self._t("Ask", "卖一 Ask"), self._t("Last", "最新价"), self._t("Spread bps", "点差 bps")]
        )
        self.out_table(self._t(f"Live Quotes ({cfg.venue.upper()})", f"实时盘口查询 ({cfg.venue.upper()})"), cols, rows)
        return 0

    def _cmd_signals(self, _args: list[str], as_json: bool) -> int:
        d = self._collect_status_data()
        sigs = d["status"].get("signals") or {}
        if as_json:
            self.out(json.dumps(sigs, ensure_ascii=False, indent=2))
            return 0
        rows: list[list[str]] = []
        for sym, info in sorted(sigs.items()):
            if not isinstance(info, dict):
                continue
            rows.append([
                sym,
                str(info.get("regime") or "-"),
                str(info.get("action") or info.get("signal") or "-"),
                f"{float(info.get('score', 0.0)):.2f}" if isinstance(info.get("score"), (int, float)) else "-",
                str(info.get("llm_light") or "-"),
                str(info.get("reason") or "")[:44],
            ])
        self.out_table(
            self._t("Latest Strategy Signals", "最新策略信号矩阵"),
            [self._t("Symbol", "标的"), self._t("Regime", "大盘状态"), self._t("Action", "动作/信号"), self._t("Score", "综合分"), self._t("AI Light", "AI灯"), self._t("Rationale", "判定摘要")],
            rows,
        )
        return 0

    def _cmd_manifold(self, _args: list[str], as_json: bool) -> int:
        d = self._collect_status_data()
        exp = d["status"].get("experimental_v45") or (d["genome"].get("telemetry") if isinstance(d["genome"], dict) else None) or {}
        if as_json:
            self.out(json.dumps(exp, ensure_ascii=False, indent=2))
            return 0
        if not exp:
            self.out(
                self._t(
                    "No V4.5 experimental manifold telemetry yet (run at least one paper cycle with alpha_stock_swing).",
                    "当前尚未生成 V4.5 实验数学流形遥测（运行 alpha_stock_swing 模拟盘至少一个交易周期后生成）。",
                ),
                style="yellow",
            )
            return 0
        met = exp.get("manifold") or exp.get("metrics") or exp
        csevo = exp.get("csevo") or {}
        sym_evo = exp.get("sym_evo") or {}
        lines = [
            f"{self._t('Hawkes Branching', 'Hawkes 传染分支比')} : {met.get('hawkes_branching', '-')}",
            f"Sliced-Wasserstein: {met.get('sw2_distance', '-')}",
            f"{self._t('TDA H1 Entropy', 'TDA H1 环流熵')}     : {met.get('tda_h1_entropy', '-')} · Koopman: {met.get('koopman_spectral_radius', '-')}",
            f"{self._t('ACI Coverage', 'ACI 保形覆盖率')}     : {met.get('aci_coverage', '-')} · Ledoit-Wolf: {met.get('lw_shrinkage', '-')}",
            f"{self._t('CSEvo Weights', 'CSEvo 三宇宙权重')}   : {json.dumps(csevo.get('weights') or {}, ensure_ascii=False)}",
            f"{self._t('SE-SymEvo Genome', 'SE-SymEvo 基因舱')}  : Gen={sym_evo.get('generation', 0)} · {self._t('Active', '活跃')}={len(sym_evo.get('active_genes') or [])} · {self._t('Nursery', '育苗')}={len(sym_evo.get('nursery_genes') or [])}",
        ]
        self.out_panel(self._t("V4.5 10D Experimental Manifold & SE-SymEvo Telemetry", "V4.5 十维实验数学流形 & 自进化基因舱检视"), lines)
        active = sym_evo.get("active_genes") or []
        if active:
            g_rows = [
                [str(g.get("id", "-"))[:12], f"{float(g.get('t_stat', 0)):.2f}", f"{float(g.get('weight', 0)):.3f}", str(g.get("expr", ""))[:54]]
                for g in active[:8]
                if isinstance(g, dict)
            ]
            self.out_table(
                self._t("Graduated Active Genes (t >= 1.6)", "活跃实战符号基因 (t >= 1.6)"),
                [self._t("Gene ID", "基因 ID"), "t-stat", self._t("Weight", "权重"), self._t("Expression", "符号表达式")],
                g_rows,
            )
        return 0

    def _cmd_lab(self, args: list[str], as_json: bool) -> int:
        from quant_system.experimental.lab_service import (
            build_lab_overview,
            compute_lab_rmt_snapshot,
            run_lab_debate_request,
            run_lab_gex_request,
            run_lab_stress_request,
        )
        from quant_system.paths import OPTIONS_SNAPSHOTS_DIR

        cfg = load_runtime_config(self.config_path)
        _, lg_p, _, _ = self._runtime_paths(cfg)
        radar_p = self._explicit_radar_path or RISK_RADAR_PATH
        h19_p = self._explicit_h19_path or H19_WATCHLIST_PATH

        sub = (args[0].lower() if args else "status").strip()
        rest = args[1:] if len(args) > 1 else []

        if sub in {"enable", "disable", "on", "off"}:
            turn_on = sub in {"enable", "on"}
            target = (rest[0].lower() if rest else "all").strip()
            key_map = {
                "black_swan": ["exp_black_swan_enabled"],
                "stress": ["exp_black_swan_enabled"],
                "gex": ["exp_gex_rnd_enabled"],
                "rnd": ["exp_gex_rnd_enabled"],
                "debate": ["exp_ic_debate_enabled"],
                "ic": ["exp_ic_debate_enabled"],
                "rmt": ["exp_rmt_fisher_rao_enabled"],
                "all": [
                    "exp_black_swan_enabled",
                    "exp_gex_rnd_enabled",
                    "exp_ic_debate_enabled",
                    "exp_rmt_fisher_rao_enabled",
                ],
            }
            if target not in key_map:
                self.out(
                    self._t(
                        "Usage: `lab enable|disable <black_swan|gex|debate|rmt|all>`",
                        "用法：`lab enable|disable <black_swan|gex|debate|rmt|all>`",
                    ),
                    style="yellow",
                )
                return 1
            patch = {k: turn_on for k in key_map[target]}
            snap = apply_settings_update({"config": patch}, config_path=self.config_path, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps({"ok": True, "updated": patch, "config": snap["config"]}, ensure_ascii=False, indent=2))
                return 0
            state_txt = self._t("ENABLED", "已开启") if turn_on else self._t("DISABLED", "已关闭")
            self.out(f"Lab (Beta) [{target}] -> {state_txt}", style="green" if turn_on else "yellow")
            return 0

        if sub == "stress":
            scen = (rest[0] if rest else "lehman_2008").strip().lower()
            res = run_lab_stress_request(
                {"scenario": scen, "n_paths": 1000, "horizon_days": 20},
                runtime_config_path=self.config_path,
                paper_ledger_path=lg_p,
                risk_radar_path=radar_p,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            title_s = res["scenario_title_en"] if self.lang == "en" else res["scenario_title_zh"]
            lines = [
                f"{self._t('Scenario', '危机剧本')}      : {res['scenario']} ({title_s})",
                f"{self._t('Portfolio', '持仓来源')}     : {res['portfolio_source']} · Equity=${res['initial_equity']:,.2f} · Paths={res['n_paths']}",
                f"VaR 99% / CVaR 99% : {res['var_99_pct']:+.2f}% / {res['cvar_99_pct']:+.2f}% ({self._t('Unhedged CVaR99', '无止损裸仓 CVaR99')}: {res['unhedged_cvar_99_pct']:+.2f}%)",
                f"{self._t('Stop Cushion', '硬止损挽回亏损')}: +{res['stop_saved_tail_pct']:.2f}% · {self._t('Survival >=85%', '净值>=85%存活率')}: {res['survival_above_85pct_prob']:.1f}%",
            ]
            self.out_panel(self._t("V5 Black-Swan Counterfactual Sandbox ($0)", "V5 黑天鹅反事实压力沙盒 ($0)"), lines)
            fc = res["fan_chart"]
            step_rows = []
            for d_idx in (0, 5, 10, 15, min(20, len(fc["days"]) - 1)):
                step_rows.append([
                    f"Day {fc['days'][d_idx]}",
                    f"${fc['p5'][d_idx]:,.0f}",
                    f"${fc['p50'][d_idx]:,.0f}",
                    f"${fc['p95'][d_idx]:,.0f}",
                    f"${fc['unhedged_p5'][d_idx]:,.0f}",
                ])
            self.out_table(
                self._t("Monte Carlo Equity Fan Chart", "蒙特卡洛扇形净值分位"),
                [self._t("Horizon", "交易日"), "P5 (Gated)", "P50 (Median)", "P95", self._t("Unhedged P5", "无保护 P5")],
                step_rows,
            )
            return 0

        if sub == "gex":
            sym = (rest[0] if rest else "SPY").strip().upper()
            res = run_lab_gex_request(sym, options_snapshots_dir=OPTIONS_SNAPSHOTS_DIR)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            rnd = res["rnd"]
            lines = [
                f"{self._t('Symbol / Spot', '标的 / 现价')}   : {res['symbol']} @ ${res['spot']:.2f} ({res['data_source']})",
                f"{self._t('Net Dealer GEX', '做市商净 GEX')} : ${res['total_net_gex_m']:+.2f}M · Regime={res['gamma_regime']}",
                f"{self._t('Gamma Walls', 'Gamma 磁吸墙')}  : Put Wall ${res['put_wall_strike']:.2f}  <-- Flip ${res['zero_gamma_flip']:.2f} -->  Call Wall ${res['call_wall_strike']:.2f}",
                f"Breeden-Litzenberger RND ({rnd['horizon_dte']}D): ATM IV={rnd['atm_iv_pct']:.1f}% · Skew={rnd['rnd_skewness']:+.2f} · Kurt={rnd['rnd_excess_kurtosis']:+.2f}",
                f"{self._t('30D Tail Probs', '30天尾部概率')} : P(Crash <= -10%) = {rnd['left_tail_10pct_prob']:.2f}% · P(Rally >= +10%) = {rnd['right_tail_10pct_prob']:.2f}%",
            ]
            self.out_panel(self._t("OPRA Dealer GEX & Breeden-Litzenberger RND", "OPRA 期权 GEX 磁吸墙与左尾密度"), lines)
            return 0

        if sub == "debate":
            use_llm = "--llm" in rest
            clean_r = [x for x in rest if x != "--llm"]
            sym = (clean_r[0] if clean_r else "NVDA").strip().upper()
            res = run_lab_debate_request(
                {"symbol": sym, "mode": "llm" if use_llm else "heuristic", "lang": self.lang},
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
                options_snapshots_dir=OPTIONS_SNAPSHOTS_DIR,
                risk_radar_path=radar_p,
                h19_watchlist_path=h19_p,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Symbol / Engine', '标的 / 引擎')} : {res['symbol']} ({res['engine_mode']})",
                f"{self._t('Bull vs Bear', '多头 vs 空头')}   : Bull={res['bull_prob'] * 100:.1f}%  vs  Bear Risk={res['bear_risk_prob'] * 100:.1f}%",
                f"{self._t('Bayesian & Entropy', '后验与分歧熵')}: WinProb={res['calibrated_prob'] * 100:.1f}% · Entropy={res['disagreement_entropy']:.3f} · Verdict={res['verdict']} ({res['position_scale']:.2f}x)",
                f"[Bull] {' '.join(res.get('bull_thesis') or [])}",
                f"[Bear] {' '.join(res.get('bear_thesis') or [])}",
                f"[CRO ] {res.get('cro_ruling', '')}",
            ]
            self.out_panel(self._t("Adversarial Bull/Bear/CRO Investment Committee", "红蓝对抗投委会终审裁决"), lines)
            return 0

        if sub == "rmt":
            res = compute_lab_rmt_snapshot(risk_radar_path=radar_p, options_dir=OPTIONS_SNAPSHOTS_DIR)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Universe', '截面资产池')}        : {', '.join(res['symbols'])} (T={res['t_obs']}, N={res['n_assets']})",
                f"SPD Fisher-Rao d_FR : {res['fisher_rao_distance']:.4f} (norm={res['normalized_geodesic']:.3f}) -> {res['regime']}",
                f"Marchenko-Pastur    : lambda_+={res['lambda_plus']:.3f} · Signals={res['n_signal_factors']} · NoiseShare={res['rmt_noise_ratio'] * 100:.1f}%",
                f"{self._t('Absorption / Scale', '市场吸收率/系数')} : AR={res['absorption_ratio'] * 100:.1f}% · Paper Scale={res['de_risk_multiplier']:.2f}x",
            ]
            self.out_panel(self._t("RMT Eigenvalue Denoising & SPD Fisher-Rao Changepoint", "RMT 随机矩阵去噪与黎曼 Fisher-Rao 测地突变"), lines)
            return 0

        if sub == "overfit":
            from quant_system.experimental.lab_service import run_lab_overfit_request

            force_run = "--run" in rest
            res = run_lab_overfit_request(
                force_run=force_run,
                runtime_config_path=self.config_path,
                h19_watchlist_path=h19_p,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            comp = res["comparison"]
            fx = comp["hindsight_fixed_20"]
            dy = comp["causal_dynamic_top20"]
            qqq = comp["qqq_benchmark"]
            dsr = res["deflated_sharpe"]
            sm = res["summary"]
            hc = res["haircut"]
            du = res.get("dynamic_universe") or {}
            lines = [
                f"{self._t('Audit Window', '审计样本区间')} : {res['window']} ({res['data_source']})",
                f"{self._t('Fixed-20 (Hindsight)', '后视镜固定 20 股')}: CAGR={fx['cagr_pct']:+.2f}% · Sharpe={fx['sharpe']:.3f} · MDD={fx['mdd_pct']:.2f}%",
                f"{self._t('Dynamic-20 (Causal)', '无后视镜动态 20 股')} : CAGR={dy['cagr_pct']:+.2f}% · Sharpe={dy['sharpe']:.3f} · MDD={dy['mdd_pct']:.2f}%",
                f"{self._t('QQQ Benchmark', 'QQQ 同期基准')}       : CAGR={qqq['cagr_pct']:+.2f}% · Sharpe={qqq['sharpe']:.3f} · MDD={qqq['mdd_pct']:.2f}%",
                f"{self._t('Survivorship Haircut', '幸存者水分差')} : CAGR {hc['cagr_haircut_pct']:+.2f}% · Sharpe {hc['sharpe_haircut']:+.3f} (Retained {hc['sharpe_retention_pct']:.1f}%)",
                f"{self._t('Deflated Sharpe DSR', 'DSR 去水分显著率')}  : {dsr['dsr_pct']:.1f}% (z={dsr['z_score']:+.2f}, SR0={dsr['expected_max_null_sharpe']:.2f}, N={dsr['n_trials']}, {dsr['verdict']})",
                f"{self._t('Occam / Dynamic Pool', '奥卡姆自由度/动态池')}: {sm['occam_active_dof']}/{sm['occam_total_fields']} DOF · Avg Plateau={sm['avg_plateau_score']:.1f}% · Dynamic={du.get('month_key', '-')} ({'ON' if du.get('enabled') else 'OFF'})",
            ]
            self.out_panel(self._t("Anti-Overfitting Audit (Zero-Hindsight Dynamic Pool + ±20% Plateau + DSR)", "抗过拟合统计审计（无后视镜动态选池 + ±20% 参数高原 + DSR）"), lines)
            plat_rows = []
            for p in res.get("parameter_plateaus") or []:
                lbl = p["label_en"] if self.lang == "en" else p["label_zh"]
                sh_str = " / ".join(f"{pt['sharpe']:.2f}" for pt in (p.get("points") or []))
                plat_rows.append([
                    p["param"],
                    lbl,
                    str(p["base_value"]),
                    f"{p['plateau_score']:.1f}%",
                    p["status"],
                    sh_str,
                ])
            self.out_table(
                self._t("±20% Parameter Plateau Perturbation Matrix (-20% / -10% / 0% / +10% / +20%)", "核心参数 ±20% 邻域高原扰动矩阵 (-20% / -10% / 0% / +10% / +20%)"),
                [self._t("Param", "参数键"), self._t("Label", "中文说明"), self._t("Base", "基准值"), self._t("Plateau", "高原分"), self._t("Status", "评级"), self._t("Sharpe (-20%..+20%)", "各档夏普 (-20%..+20%)")],
                plat_rows,
            )
            return 0

        overview = build_lab_overview(
            runtime_config_path=self.config_path,
            secrets_path=self.secrets_path,
            options_snapshots_dir=OPTIONS_SNAPSHOTS_DIR,
            paper_ledger_path=lg_p,
            risk_radar_path=radar_p,
            h19_watchlist_path=h19_p,
        )
        if as_json:
            self.out(json.dumps(overview, ensure_ascii=False, indent=2))
            return 0
        fl = overview["flags"]
        st_r = overview["stress"]
        gx_r = overview["gex"]
        rm_r = overview["rmt"]
        db_r = overview["debate"]
        ov_r = overview["overfit"]
        ov_dsr = ov_r["deflated_sharpe"]
        ov_sm = ov_r["summary"]
        rows = [
            ["black_swan", "ON" if fl["exp_black_swan_enabled"] else "OFF", f"Lehman CVaR99 {st_r['cvar_99_pct']:+.2f}% (Stop saves +{st_r['stop_saved_tail_pct']:.2f}%)"],
            ["gex_rnd", "ON" if fl["exp_gex_rnd_enabled"] else "OFF", f"{gx_r['symbol']} NetGEX ${gx_r['total_net_gex_m']:+.1f}M · Flip ${gx_r['zero_gamma_flip']:.1f} · Tail10% {gx_r['rnd']['left_tail_10pct_prob']:.1f}%"],
            ["ic_debate", "ON" if fl["exp_ic_debate_enabled"] else "OFF", f"{db_r['symbol']} {db_r['verdict']} ({db_r['position_scale']:.2f}x) · Entropy {db_r['disagreement_entropy']:.2f}"],
            ["rmt_fisher_rao", "ON" if fl["exp_rmt_fisher_rao_enabled"] else "OFF", f"d_FR={rm_r['fisher_rao_distance']:.3f} ({rm_r['regime']}) · AR={rm_r['absorption_ratio'] * 100:.1f}%"],
            ["overfit_audit", "ON" if fl.get("dynamic_universe_enabled", True) else "OFF", f"Dyn20 Sharpe {ov_r['comparison']['causal_dynamic_top20']['sharpe']:.2f} · DSR {ov_dsr['dsr_pct']:.1f}% · Plateau {ov_sm['avg_plateau_score']:.1f}%"],
        ]
        self.out_table(
            self._t("Lab Overview (Beta — Use With Caution · `lab stress|gex|debate|rmt|overfit|enable|disable`)", "实验室全景（Beta 测试阶段，请谨慎使用 · `lab stress|gex|debate|rmt|overfit|enable|disable`）"),
            [self._t("Module", "实验引擎"), self._t("Switch", "开关"), self._t("Live Telemetry Snapshot", "实时快照摘要")],
            rows,
        )
        return 0

    def _cmd_risk(self, _args: list[str], as_json: bool) -> int:
        from quant_system.engine.evolution_report import compute_portfolio_risk_metrics

        d = self._collect_status_data()
        daily = d["ledger"].get("daily_equity") or []
        metrics = compute_portfolio_risk_metrics(daily) if isinstance(daily, list) and daily else {}
        if as_json:
            self.out(json.dumps(metrics, ensure_ascii=False, indent=2))
            return 0
        if not metrics:
            self.out(
                self._t(
                    "Insufficient paper equity history to compute VaR95 / Sortino / Calmar.",
                    "当前模拟盘净值序列样本不足，尚未计算出 VaR95 / Sortino / Calmar 风险指标。",
                ),
                style="yellow",
            )
            return 0
        rows = [[k, str(v)] for k, v in metrics.items()]
        self.out_table(self._t("Institutional Portfolio Tail Risk Metrics", "机构级组合尾部风险指标"), [self._t("Metric", "指标名称"), self._t("Value", "当前值")], rows)
        return 0

    def _cmd_radar(self, args: list[str], as_json: bool) -> int:
        """Inspect or $0-refresh Live Portfolio Risk Radar directly inside CLI (venue-aware)."""
        from quant_system.risk_radar import build_risk_radar_report, radar_path_for_venue

        cfg = load_runtime_config(self.config_path)
        radar_path = self._explicit_radar_path or radar_path_for_venue(cfg.venue)
        if "--refresh" in args or "refresh" in args:
            self.out(
                self._t(
                    f"Refreshing {cfg.venue.upper()} Live Portfolio Risk Radar ($0, read-only)...",
                    f"正在刷新 {cfg.venue.upper()} 实盘持仓风控雷达 ($0 只读)...",
                ),
                style="bright_black",
            )
            report = build_risk_radar_report(
                include_8k=True,
                use_deepseek=False,
                save_path=radar_path,
                venue=cfg.venue,
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
            )
        else:
            report = _read_json_safe(radar_path)
        if not report:
            self.out(
                self._t(
                    f"No {cfg.venue.upper()} risk radar snapshot yet. Run `radar --refresh` to scan live holdings ($0, zero orders).",
                    f"尚未生成 {cfg.venue.upper()} 实盘风控雷达快照。可输入 `radar --refresh` 执行零费用只读扫描。",
                ),
                style="yellow",
            )
            return 0
        if as_json:
            self.out(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        acc = report.get("account") or {}
        alerts = report.get("alerts") or []
        pos = report.get("positions") or []
        v_tag = str(report.get("venue") or cfg.venue).upper()
        is_crypto = str(report.get("market_track") or "") == "crypto_spot"
        lines = [
            f"{self._t('Venue / Updated', '渠道 / 更新')} : {v_tag} · {report.get('generated_utc', '-')}",
            f"{self._t('Net Liq', '净资产')}     : ${float(acc.get('liquidation_value_usd', 0) or 0):,.2f} · {self._t('Cash', '可用现金')}: ${float(acc.get('cash_balance_usd', 0) or 0):,.2f} · {self._t('Margin', '融资')}: ${float(acc.get('margin_balance_usd', 0) or 0):,.2f}",
            (
                f"{self._t('Concentration', '集中度')} : Top1={float(acc.get('top1_weight_pct', 0) or 0):.1f}% · Top3={float(acc.get('top3_weight_pct', 0) or 0):.1f}% · OpenOrders={acc.get('open_orders_count', 0)}"
                if is_crypto
                else f"{self._t('Concentration', '集中度')} : Top1={float(acc.get('top1_weight_pct', 0) or 0):.1f}% · Top3={float(acc.get('top3_weight_pct', 0) or 0):.1f}% · PDT RoundTrips={acc.get('round_trips', 0)}"
            ),
            f"{self._t('Alerts', '风控警报')}   : {len(alerts)}",
        ]
        self.out_panel(self._t(f"Live Portfolio Risk Radar · {v_tag} (100% Read-Only)", f"实盘持仓风控雷达 · {v_tag}（100% 只读）"), lines)
        if pos:
            rows = [
                [
                    str(p.get("symbol", "-")),
                    f"{float(p.get('weight_pct', 0) or 0):.1f}%",
                    f"{float(p.get('quantity', 0) or 0):.2f}",
                    f"${float(p.get('market_value_usd', 0) or 0):,.2f}",
                    f"{float(p.get('open_pnl_usd', 0) or 0):+,.2f} ({float(p.get('open_pnl_pct', 0) or 0):+.1f}%)",
                ]
                for p in pos[:10]
            ]
            self.out_table(
                self._t("Live Holdings Breakdown", "实盘持仓明细"),
                [self._t("Symbol", "标的"), self._t("Weight", "权重"), self._t("Qty", "股数"), self._t("Mkt Val", "市值"), self._t("Open PnL", "浮盈亏")],
                rows,
            )
        return 0

    def _cmd_partition(self, args: list[str], as_json: bool) -> int:
        """Inspect or switch top-level workspace partition (us_equity | crypto_omni | prediction)."""
        from quant_system.runtime_config import VALID_WORKSPACE_PARTITIONS, save_runtime_config

        cfg = load_runtime_config(self.config_path)
        if not args:
            if as_json:
                self.out(json.dumps({"workspace_partition": cfg.workspace_partition, "valid": list(VALID_WORKSPACE_PARTITIONS)}, ensure_ascii=False))
                return 0
            self.out(
                self._t(
                    f"Active partition: `{cfg.workspace_partition}` (choices: us_equity | crypto_omni | prediction)",
                    f"当前顶层业务分区：`{cfg.workspace_partition}`（可选：us_equity | crypto_omni | prediction）",
                )
            )
            return 0
        target = args[0].strip().lower()
        if target not in VALID_WORKSPACE_PARTITIONS:
            self.out(
                self._t(f"Invalid partition `{target}`. Use us_equity | crypto_omni | prediction.", f"无效分区 `{target}`，可选：us_equity | crypto_omni | prediction"),
                style="red",
            )
            return 1
        cfg.workspace_partition = target
        save_runtime_config(cfg, self.config_path)
        self.out(self._t(f"Switched workspace partition to `{target}`.", f"已切换至业务分区：`{target}`"), style="green")
        return 0

    def _cmd_perp(self, args: list[str], as_json: bool) -> int:
        """Multi-exchange derivatives 6D scanner, Alpha-X paper cycle, and leverage stress audit."""
        sub = args[0].strip().lower() if args else "scan"
        cfg = load_runtime_config(self.config_path)
        active_venue = cfg.venue if cfg.venue in ("binance", "bybit", "okx") else "binance"
        if sub == "scan":
            from quant_system.crypto_derivs.omni_scanner import scan_crypto_omni_matrix

            pool = args[1].strip().lower() if len(args) > 1 else cfg.crypto_scan_pool
            res = scan_crypto_omni_matrix(
                pool_mode=pool,
                venue=active_venue,
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            ex_name = str(res.get("venue_display_name") or active_venue.upper())
            if res.get("supported") is False:
                self.out(str(res.get("notice") or f"{ex_name} does not support pool `{pool}`."), style="yellow")
                return 0
            rows = [
                [
                    str(r.get("symbol", "-")),
                    str(r.get("asset_class", "-")),
                    f"${float(r.get('mark_price') or 0):,.4f}",
                    f"{float(r.get('annualized_funding_pct') or 0):+.1f}%",
                    str(r.get("oi_quadrant", "-")),
                    f"{float(r.get('direction_score') or 0):+.1f}",
                    str(r.get("signal", "HOLD")),
                ]
                for r in (res.get("rows") or [])[:12]
            ]
            self.out_table(
                self._t(f"{ex_name} Derivatives Matrix ({res.get('pool_mode')})", f"{ex_name} 衍生品微观结构矩阵 ({res.get('pool_mode')})"),
                ["Symbol", "Class", "Mark", "AnnFund", "OI Regime", "Score", "Signal"],
                rows,
            )
            return 0
        if sub in ("alpha-x", "alphax"):
            from quant_system.prism_core.alpha_x.crypto_runner import run_alpha_x_cycle

            res = run_alpha_x_cycle(
                venue_id=active_venue,
                capital_usd=cfg.crypto_paper_capital_usd,
                leverage_override=cfg.futures_leverage,
                risk_profile=cfg.crypto_risk_profile,
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            st = res.get("state") or {}
            attr = res.get("attribution") or {}
            self.out(
                self._t(
                    f"[{active_venue.upper()}] Alpha-X Equity: ${float(st.get('equity_usd') or 0):,.2f} | Open: {len(st.get('positions') or {})} | Closed: {attr.get('closed_trades_count', 0)} | WinRate: {attr.get('win_rate_pct', 0)}%",
                    f"[{active_venue.upper()}] Alpha-X 净值：${float(st.get('equity_usd') or 0):,.2f} ｜ 持仓：{len(st.get('positions') or {})} ｜ 闭环：{attr.get('closed_trades_count', 0)} ｜ 胜率：{attr.get('win_rate_pct', 0)}%",
                ),
                style="cyan",
            )
            return 0
        if sub == "audit":
            from quant_system.experimental.leverage_ruin_audit import run_leverage_ruin_audit

            sym = args[1].strip().upper() if len(args) > 1 else "BTCUSDT"
            rep = run_leverage_ruin_audit(symbol=sym)
            if as_json:
                self.out(json.dumps(rep, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [
                    f"{t['leverage']}x",
                    f"{t['isolated_liq_dist_pct']:.2f}%",
                    f"{t['full_margin_roundtrip_fee_pct']:.2f}%",
                    f"{t['ruin_probability_pct']:.1f}%",
                    f"{t['median_return_pct']:+.1f}%",
                    "OK" if t["allowed_in_prismquant"] else "RESTRICTED",
                ]
                for t in rep.get("tiers") or []
            ]
            self.out_table(
                self._t(f"Leverage Stress & Fee-Drag Matrix ({sym})", f"杠杆压力测试与费率磨损矩阵 ({sym})"),
                ["Lev", "LiqDist", "RT Fee", "Ruin%", "MedRet%", "Gate"],
                rows,
            )
            return 0
        if sub == "paper":
            from quant_system.crypto_derivs.futures_paper_broker import run_futures_paper_cycle

            res = run_futures_paper_cycle(
                leverage=cfg.futures_leverage,
                max_risk_per_trade_pct=cfg.futures_max_risk_per_trade_pct,
                allow_high_leverage_sandbox=cfg.futures_allow_high_leverage_sandbox,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            lg = res.get("ledger") or {}
            self.out(
                self._t(
                    f"Futures Paper Equity: ${float(lg.get('equity_usd') or 0):,.2f} | Opened: {len(res.get('opened') or [])} | Active: {len(lg.get('positions') or {})}",
                    f"合约模拟盘权益：${float(lg.get('equity_usd') or 0):,.2f} ｜ 本轮开仓：{len(res.get('opened') or [])} ｜ 活跃持仓：{len(lg.get('positions') or {})}",
                ),
                style="cyan",
            )
            return 0
        self.out(self._t("Usage: perp scan [crypto_major|tradfi_perps|binance_alpha] | perp alpha-x | perp paper | perp audit", "用法：perp scan | perp alpha-x | perp paper | perp audit"), style="yellow")
        return 1

    def _cmd_predict(self, args: list[str], as_json: bool) -> int:
        """Polymarket prediction market blind-prior superforecaster scanner & ledger."""
        sub = args[0].strip().lower() if args else "scan"
        cfg = load_runtime_config(self.config_path)
        if sub == "scan":
            from quant_system.prediction.superforecaster import scan_prediction_opportunities

            rep = scan_prediction_opportunities(
                use_llm=("--llm" in args),
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
            )
            if as_json:
                self.out(json.dumps(rep, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [
                    str(r.get("question", "-"))[:44],
                    f"{float(r.get('market_prob_yes') or 0)*100:.1f}%",
                    f"{float(r.get('calibrated_prob_yes') or 0)*100:.1f}%",
                    f"{float(r.get('net_edge_pct') or 0):+.1f}%",
                    str(r.get("action", "PASS")),
                    f"${float(r.get('suggested_stake_usd') or 0):,.1f}",
                ]
                for r in (rep.get("rows") or [])[:10]
            ]
            self.out_table(
                self._t("Polymarket Superforecaster Edge Scanner", "Polymarket 盲测概率校准与 Edge 扫盘"),
                ["Event", "MktProb", "CalProb", "Edge", "Action", "1/4 Kelly"],
                rows,
            )
            return 0
        if sub == "ledger":
            from quant_system.prediction.prediction_ledger import load_prediction_paper_ledger

            lg = load_prediction_paper_ledger(initial_capital=cfg.prediction_paper_capital_usd)
            self.out(json.dumps(lg, ensure_ascii=False, indent=2) if as_json else self._t(
                f"Prediction Paper Equity: ${float(lg.get('equity_usd') or 0):,.2f} | Brier: {lg.get('brier_score')} | Positions: {len(lg.get('positions') or [])}",
                f"预测模拟盘净值：${float(lg.get('equity_usd') or 0):,.2f} ｜ Brier 校准分：{lg.get('brier_score')} ｜ 活跃押注：{len(lg.get('positions') or [])}",
            ))
            return 0
        self.out(self._t("Usage: predict scan [--llm] | predict ledger", "用法：predict scan [--llm] | predict ledger"), style="yellow")
        return 1

    def _cmd_watchlist(self, args: list[str], as_json: bool) -> int:
        """Inspect H19 4-Pillar Monthly Selection Watchlist directly inside CLI."""
        top_n = 10
        for a in args:
            if a.isdigit():
                top_n = max(1, min(50, int(a)))
        wl_path = self._explicit_h19_path or H19_WATCHLIST_PATH
        wl = _read_json_safe(wl_path)
        if not wl or not (wl.get("holdings") or []):
            self.out(
                self._t(
                    "No H19 watchlist snapshot found. Run `python -m prismquant h19-watchlist` to generate one.",
                    "尚未生成 H19 月度观察清单。可运行 `python -m prismquant h19-watchlist` 生成。",
                ),
                style="yellow",
            )
            return 0
        if as_json:
            self.out(json.dumps(wl, ensure_ascii=False, indent=2))
            return 0
        holdings = list(wl.get("holdings") or [])[:top_n]
        rows = [
            [
                f"#{h.get('rank', i)}",
                str(h.get("symbol", "-")),
                f"{float(h.get('weight_pct', 0) or 0):.1f}%",
                f"{float(h.get('score', 0) or 0):+.3f}",
                f"{float(h.get('quality', 0) or 0):+.2f}",
                f"{float(h.get('growth', 0) or 0):+.2f}",
                f"{float(h.get('momentum', 0) or 0):+.2f}",
                f"{float(h.get('safety', 0) or 0):+.2f}",
            ]
            for i, h in enumerate(holdings, 1)
        ]
        self.out_table(
            self._t(
                f"H19 4-Pillar Watchlist Top {len(rows)} (as of {wl.get('as_of', '-')})",
                f"H19 四柱学术因子观察清单 Top {len(rows)} ({wl.get('as_of', '-')})",
            ),
            [self._t("Rank", "排名"), self._t("Symbol", "标的"), self._t("Wt", "权重"), self._t("Score", "综合分"), self._t("Qual", "质量"), self._t("Grow", "成长"), self._t("Mom", "动量"), self._t("Safe", "安全")],
            rows,
        )
        return 0

    def _cmd_logs(self, args: list[str], as_json: bool) -> int:
        limit = 20
        ev_type = ""
        i = 0
        while i < len(args):
            if args[i] == "--type" and i + 1 < len(args):
                ev_type = args[i + 1].strip().lower()
                i += 2
            elif args[i].isdigit():
                limit = max(1, min(200, int(args[i])))
                i += 1
            else:
                i += 1
        cfg = load_runtime_config(self.config_path)
        _st, _lg, ld_p, _gen = self._runtime_paths(cfg)
        events = Journal(ld_p).recent_events(limit=limit * 3 if ev_type else limit)
        if ev_type:
            events = [e for e in events if str(e.get("event", "")).lower() == ev_type][-limit:]
        if as_json:
            self.out(json.dumps(events, ensure_ascii=False, indent=2))
            return 0
        rows = [
            [
                str(e.get("ts") or "-")[:19],
                str(e.get("event") or "-"),
                json.dumps(e.get("data") or {}, ensure_ascii=False)[:72],
            ]
            for e in reversed(events)
        ]
        self.out_table(
            self._t(f"Recent Engine Logs (n={len(rows)})", f"最近运行事件日志 (条数={len(rows)})"),
            [self._t("UTC Time", "UTC 时间"), self._t("Type", "类型"), self._t("Payload", "详情载荷")],
            rows,
        )
        return 0

    def _cmd_strategy(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        cfg = load_runtime_config(self.config_path)
        catalog = build_strategy_catalog()

        if sub == "list":
            if as_json:
                self.out(json.dumps({"active": cfg.strategy_mode, "strategies": catalog}, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [
                    ("*" if s["name"] == cfg.strategy_mode else " ") + s["name"],
                    s["research_id"],
                    self._t("Paper Only", "仅模拟盘") if s["paper_only"] else self._t("Live Eligible", "允许实盘"),
                    str(s["max_positions"]),
                    f"{s['intraday_stop_loss_pct']*100:.1f}%",
                    str(s["universe_size"]),
                    strategy_label(s["name"], s["label_cn"], self.lang)[:46],
                ]
                for s in catalog
            ]
            self.out_table(
                self._t("PrismQuant Strategy Registry (11 Strategies)", "PrismQuant 策略注册库 (11 套策略)"),
                [self._t("Strategy ID", "策略 ID"), self._t("Ref", "研究编号"), self._t("Gate", "门禁"), self._t("Slots", "槽位"), self._t("Stop", "止损"), self._t("Size", "标的数"), self._t("Description", "说明")],
                rows,
            )
            return 0

        if sub == "info" and len(args) >= 2:
            name = args[1].strip()
            spec = STRATEGY_REGISTRY.get(name)
            if spec is None:
                self.out(self._t(f"Strategy `{name}` not found. Run `strategy list`.", f"未找到策略 `{name}`，输入 `strategy list` 查看全部策略。"), style="yellow")
                return 1
            info = next(s for s in catalog if s["name"] == name)
            if as_json:
                self.out(json.dumps(info, ensure_ascii=False, indent=2))
                return 0
            self.out_panel(
                self._t(f"Strategy Detail · {spec.name}", f"策略详情 · {spec.name}"),
                [
                    f"{self._t('Description', '名称描述')} : {strategy_label(spec.name, spec.label_cn, self.lang)}",
                    f"{self._t('Research ID', '研究编号')} : {spec.research_id} · {self._t('Live Gate', '实盘门禁')}={self._t('paper_only', '仅模拟盘 (paper_only)') if spec.paper_only else self._t('live_eligible (90d validation)', '允许实盘 (需通过90天验收)')}",
                    f"{self._t('Defaults', '默认参数')}    : max_positions={spec.max_positions} · max_position_pct={spec.max_position_pct:.0%} · stop_loss={spec.intraday_stop_loss_pct:.1%} · history_days={spec.history_days}",
                    f"{self._t('Universe', '默认标的')}    : {', '.join(spec.universe)}",
                ],
            )
            return 0

        if sub == "use" and len(args) >= 2:
            name = args[1].strip()
            if name not in STRATEGY_REGISTRY:
                self.out(self._t(f"Unknown strategy `{name}`. Available: {', '.join(strategy_choices())}", f"未知策略 `{name}`，可选：{', '.join(strategy_choices())}"), style="yellow")
                return 1
            apply_settings_update({"config": {"strategy_mode": name}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ Default strategy switched to `{name}` (takes effect on next engine start).",
                    f"✓ 默认策略已切换为 `{name}`（重启模拟盘进程即刻生效）。",
                ),
                style="green",
            )
            return 0

        self.out(self._t("Usage: `strategy list` | `strategy info <name>` | `strategy use <name>`", "用法：`strategy list` | `strategy info <name>` | `strategy use <name>`"))
        return 1

    def _cmd_params(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "show"
        cfg = load_runtime_config(self.config_path)

        if sub in {"show", "diff"}:
            group_filter = args[1].lower() if (sub == "show" and len(args) >= 2) else ""
            entries: list[dict[str, Any]] = []
            for key, spec in DEVELOPER_PARAM_SPECS.items():
                if group_filter and spec["group"] != group_filter:
                    continue
                if spec["group"] == "llm":
                    cur_val = getattr(cfg, key)
                    overridden = cur_val != spec["default"]
                elif spec["group"] == "strategy":
                    overridden = key in cfg.strategy_overrides
                    cur_val = cfg.strategy_overrides.get(key, spec["default"])
                else:
                    overridden = key in cfg.risk_overrides
                    cur_val = cfg.risk_overrides.get(key, spec["default"])
                if sub == "diff" and not overridden:
                    continue
                entries.append({
                    "key": key,
                    "group": spec["group"],
                    "value": cur_val,
                    "default": spec["default"],
                    "overridden": overridden,
                    "bounds": f"[{spec['min']}, {spec['max']}]" if spec["type"] != "choice" else "/".join(spec["choices"]),
                    "label": param_label(key, spec["label"], self.lang),
                })
            if as_json:
                self.out(json.dumps(entries, ensure_ascii=False, indent=2))
                return 0
            if sub == "diff" and not entries:
                self.out(self._t("All developer parameters are currently at factory defaults (0 overrides).", "当前所有开发者参数均为出厂默认值（0 项覆盖）。"), style="bright_black")
                return 0
            rows = [
                [
                    ("*" if e["overridden"] else " ") + e["key"],
                    e["group"],
                    str(e["value"]),
                    str(e["default"]),
                    e["bounds"],
                    e["label"],
                ]
                for e in entries
            ]
            tbl_title = (
                self._t("Overridden Developer Parameters (diff vs factory defaults)", "已覆盖开发者参数差异 (对比出厂默认)")
                if sub == "diff"
                else self._t("Developer Tunable Parameter Matrix (* = overridden; live hard gates locked)", "开发者可调参数矩阵 (* 表示已覆盖默认；实盘硬红线不可突破)")
            )
            self.out_table(
                tbl_title,
                [self._t("Param Key", "参数键"), self._t("Group", "分组"), self._t("Current", "当前值"), self._t("Default", "默认"), self._t("Bounds", "安全范围"), self._t("Description", "说明")],
                rows,
            )
            return 0

        if sub == "set" and len(args) >= 3:
            key = args[1].strip()
            raw_val = args[2].strip()
            ok, parsed, err = _parse_typed_param(key, raw_val)
            if not ok:
                self.out(self._t(f"Validation failed: {err}", f"参数校验失败：{err}"), style="red")
                return 1
            spec = DEVELOPER_PARAM_SPECS[key]
            if spec["group"] == "llm":
                patch = {"config": {key: parsed}}
            elif spec["group"] == "strategy":
                patch = {"config": {"strategy_overrides": {key: parsed}}}
            else:
                patch = {"config": {"risk_overrides": {key: parsed}}}
            apply_settings_update(patch, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t(f"✓ Set `{key} = {parsed}` (persisted).", f"✓ 已设置 `{key} = {parsed}`（已持久化，重启引擎或下轮读取生效）。"), style="green")
            return 0

        if sub == "reset":
            if len(args) >= 2:
                key = args[1].strip()
                spec = DEVELOPER_PARAM_SPECS.get(key)
                if spec is None:
                    self.out(self._t(f"Unknown parameter `{key}`.", f"未知参数 `{key}`。"), style="yellow")
                    return 1
                if spec["group"] == "llm":
                    patch = {"config": {key: spec["default"]}}
                elif spec["group"] == "strategy":
                    patch = {"config": {"strategy_overrides": {key: ""}}}
                else:
                    patch = {"config": {"risk_overrides": {key: ""}}}
                apply_settings_update(patch, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(self._t(f"✓ Reset `{key}` to factory default `{spec['default']}`.", f"✓ 参数 `{key}` 已恢复默认值 `{spec['default']}`。"), style="green")
                return 0
            apply_settings_update({"reset_overrides": True}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t("✓ All developer overrides & custom universe reset to factory defaults.", "✓ 全部开发者覆盖参数与自定义标的池已恢复出厂默认。"), style="green")
            return 0

        self.out(self._t("Usage: `params show [llm|strategy|risk]` | `params diff` | `params set <key> <val>` | `params reset [key]`", "用法：`params show [llm|strategy|risk]` | `params diff` | `params set <key> <val>` | `params reset [key]`"))
        return 1

    def _cmd_universe(self, args: list[str], as_json: bool) -> int:
        from quant_system.strategy.dynamic_universe import resolve_active_dynamic_universe

        cfg = load_runtime_config(self.config_path)
        is_crypto = cfg.market_track == "crypto_spot"
        sub = args[0].lower() if args else "list"
        h19_p = self._explicit_h19_path or H19_WATCHLIST_PATH
        dyn_enabled = bool(getattr(cfg, "dynamic_universe_enabled", True))

        if sub == "dynamic":
            action = args[1].lower() if len(args) >= 2 else "status"
            if action in {"on", "off"}:
                turn_on = action == "on"
                snap = apply_settings_update({"config": {"dynamic_universe_enabled": turn_on}}, config_path=self.config_path, secrets_path=self.secrets_path)
                dyn_info = resolve_active_dynamic_universe(h19_watchlist_path=h19_p)
                if as_json:
                    self.out(json.dumps({"ok": True, "dynamic_universe_enabled": turn_on, "dynamic": dyn_info, "config": snap["config"]}, ensure_ascii=False, indent=2))
                    return 0
                st_s = self._t("ENABLED (Zero-Hindsight Rolling Top-20)", "已开启（无后视镜月度滚动 Top-20）") if turn_on else self._t("DISABLED (Fixed 20-Stock Pool)", "已关闭（回退固定 20 股池）")
                self.out(f"✓ Dynamic Universe -> {st_s}", style="green" if turn_on else "yellow")
                return 0
            dyn_info = resolve_active_dynamic_universe(h19_watchlist_path=h19_p, force_refresh=(action == "refresh"))
            if as_json:
                self.out(json.dumps({"enabled": dyn_enabled, **dyn_info}, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Status / Month', '开关状态/月份')}: {'ON' if dyn_enabled else 'OFF'} · {dyn_info.get('month_key')} ({dyn_info.get('source')})",
                f"{self._t('Selection Rule', '因果选池公式')}: {dyn_info.get('selection_rule')}",
                f"{self._t('Active Top-20', '当月滚动 Top-20')}: {', '.join(dyn_info.get('selected_symbols') or [])}",
            ]
            self.out_panel(self._t("Zero-Hindsight Monthly Dynamic Rolling Universe", "无后视镜月度动态滚动选池状态"), lines)
            return 0

        if is_crypto:
            cur_list = list(cfg.crypto_universe)
            pool_tag = cfg.market_track
        elif cfg.us_custom_universe:
            cur_list = list(cfg.us_custom_universe)
            pool_tag = "us_custom"
        elif dyn_enabled and cfg.strategy_mode == "alpha_stock_swing":
            dyn_info = resolve_active_dynamic_universe(h19_watchlist_path=h19_p)
            cur_list = list(dyn_info.get("selected_symbols") or ALPHA_STOCK_UNIVERSE)
            pool_tag = f"dynamic_rolling/{dyn_info.get('month_key', '')}"
        else:
            cur_list = list(ALPHA_STOCK_UNIVERSE)
            pool_tag = cfg.market_track

        if sub == "list":
            if as_json:
                self.out(json.dumps({"track": cfg.market_track, "pool_mode": pool_tag, "dynamic_universe_enabled": dyn_enabled, "symbols": cur_list}, ensure_ascii=False, indent=2))
                return 0
            rows = [[str(i), sym] if self.lang == "en" else [sym, cn_name(sym) or "-"] for i, sym in enumerate(cur_list, 1)]
            cols = ["#", "Symbol"] if self.lang == "en" else [self._t("Symbol", "代码"), self._t("Name", "中文名")]
            self.out_table(self._t(f"Active Track Universe ({pool_tag}, n={len(rows)})", f"当前激活轨道标的池 ({pool_tag}, 共 {len(rows)} 只)"), cols, rows)
            return 0

        if sub in {"add", "rm", "remove"} and len(args) >= 2:
            targets = [s.strip().upper().replace("/", "") for s in args[1:] if s.strip()]
            new_list = list(cur_list)
            if sub == "add":
                for t in targets:
                    if t not in new_list:
                        new_list.append(t)
            else:
                new_list = [s for s in new_list if s not in set(targets)]
            field_name = "crypto_universe" if is_crypto else "us_custom_universe"
            apply_settings_update({"config": {field_name: new_list}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ Updated {field_name} ({len(new_list)} symbols): {', '.join(new_list[:10])}{'...' if len(new_list) > 10 else ''}",
                    f"✓ 已更新 {field_name}（共 {len(new_list)} 只）：{', '.join(new_list[:10])}{'...' if len(new_list) > 10 else ''}",
                ),
                style="green",
            )
            return 0

        if sub == "reset":
            patch = {"crypto_universe": list(DEFAULT_CRYPTO_UNIVERSE)} if is_crypto else {"us_custom_universe": []}
            apply_settings_update({"config": patch}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t("✓ Universe restored to strategy defaults.", "✓ 标的池已恢复默认配置。"), style="green")
            return 0

        self.out(self._t("Usage: `universe list` | `universe dynamic on|off|status|refresh` | `universe add <SYM...>` | `universe rm <SYM...>` | `universe reset`", "用法：`universe list` | `universe dynamic on|off|status|refresh` | `universe add <SYM...>` | `universe rm <SYM...>` | `universe reset`"))
        return 1

    def _cmd_venue(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        cfg = snap["config"]

        if sub == "list":
            if as_json:
                self.out(json.dumps({"active": cfg["venue"], "venues": snap["venue_presets"]}, ensure_ascii=False, indent=2))
                return 0
            rows = []
            for vid, vm in snap["venue_presets"].items():
                mark = "*" if vid == cfg["venue"] else " "
                st = (
                    self._t("Configured", "已配凭据")
                    if vm["credentials_configured"]
                    else (self._t("Zero-Key Quotes", "免密公开行情") if vm["supports_public_quotes_without_key"] else self._t("Setup Needed", "待配置"))
                )
                rows.append([mark + vid, vm["market_track"], st, venue_label(vid, vm["label"], self.lang)])
            self.out_table(
                self._t("5 Brokerage & 24/7 Spot Crypto Venues", "五大证券与加密现货渠道"),
                [self._t("Venue ID", "渠道 ID"), self._t("Track", "轨道"), self._t("Status", "状态"), self._t("Name", "名称")],
                rows,
            )
            return 0

        if sub == "use" and len(args) >= 2:
            vid = args[1].strip().lower()
            if vid not in VENUE_PRESETS:
                self.out(self._t(f"Unknown venue `{vid}`. Options: {', '.join(VENUE_PRESETS)}", f"未知渠道 `{vid}`，可选：{', '.join(VENUE_PRESETS)}"), style="yellow")
                return 1
            apply_settings_update({"config": {"venue": vid}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ Active venue switched to `{vid}` ({venue_label(vid, VENUE_PRESETS[vid]['label'], self.lang)}). Run `guide {vid}` for setup steps.",
                    f"✓ 活跃渠道已切换为 `{vid}` ({venue_label(vid, VENUE_PRESETS[vid]['label'], self.lang)})。输入 `guide {vid}` 查看接入教程。",
                ),
                style="green",
            )
            return 0

        if sub == "test":
            vid = args[1].strip().lower() if len(args) >= 2 else cfg["venue"]
            cur_cfg = load_runtime_config(self.config_path)
            res = test_venue_connection(vid, cur_cfg, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            tag = self._t("PASS", "通过") if res.get("ok") else self._t("FAIL", "失败")
            self.out(f"[{tag}] {vid.upper()}: {res.get('message')}", style="green" if res.get("ok") else "red")
            return 0 if res.get("ok") else 1

        if sub == "guide":
            vid = args[1].strip().lower() if len(args) >= 2 else cfg["venue"]
            return self._cmd_guide([vid], as_json)

        self.out(self._t("Usage: `venue list` | `venue use <schwab|ibkr|binance|bybit|okx>` | `venue test [id]` | `venue guide [id]`", "用法：`venue list` | `venue use <schwab|ibkr|binance|bybit|okx>` | `venue test [id]` | `venue guide [id]`"))
        return 1

    def _cmd_llm(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        cfg = snap["config"]

        if sub == "list":
            if as_json:
                self.out(json.dumps({"active": cfg["llm_provider"], "providers": snap["llm_presets"]}, ensure_ascii=False, indent=2))
                return 0
            rows = []
            for pid, pm in snap["llm_presets"].items():
                mark = "*" if pid == cfg["llm_provider"] else " "
                ks = pm.get("key_status") or {}
                if not pm.get("requires_key", True):
                    st = self._t("No Key ($0)", "免密钥 ($0)")
                else:
                    st = ks.get("masked") or self._t("Missing", "未配置")
                rows.append([mark + pid, pm["default_model"] or self._t("Custom", "自定义"), st, llm_label(pid, pm["label"], self.lang)])
            self.out_table(
                self._t("8 AI Model Gateway Presets (2026-11 Official Models)", "八大 AI 模型网关预设（2026-11 官方模型）"),
                [self._t("Provider", "厂商 ID"), self._t("Default Model", "默认模型"), self._t("Key Status", "密钥状态"), self._t("Name", "名称")],
                rows,
            )
            return 0

        if sub == "use" and len(args) >= 2:
            pid = args[1].strip().lower()
            if pid not in LLM_PROVIDER_PRESETS:
                self.out(self._t(f"Unknown provider `{pid}`. Options: {', '.join(LLM_PROVIDER_PRESETS)}", f"未知厂商 `{pid}`，可选：{', '.join(LLM_PROVIDER_PRESETS)}"), style="yellow")
                return 1
            apply_settings_update({"config": {"llm_provider": pid}}, config_path=self.config_path, secrets_path=self.secrets_path)
            rec = LLM_PROVIDER_PRESETS[pid].get("recommended_models") or []
            rec_hint = f" · 2026: {', '.join(rec[:3])}" if rec else ""
            self.out(
                self._t(
                    f"✓ AI gateway switched to `{pid}`{rec_hint}. Run `guide {pid}` or `llm model` to pick a model.",
                    f"✓ AI 模型网关已切换为 `{pid}`{rec_hint}。输入 `guide {pid}` 看教程或 `llm model` 选模型。",
                ),
                style="green",
            )
            return 0

        if sub in {"model", "models"}:
            if len(args) >= 2:
                new_m = args[1].strip()
                apply_settings_update({"config": {"llm_model": new_m}}, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(self._t(f"✓ Model ID updated to `{new_m}`.", f"✓ 模型 ID 已更新为 `{new_m}`。"), style="green")
                return 0
            pid = cfg["llm_provider"]
            pm = snap["llm_presets"].get(pid, {})
            recs = list(pm.get("recommended_models") or [])
            cur_m = cfg["llm_model"] or pm.get("default_model") or ""
            if as_json:
                self.out(json.dumps({"provider": pid, "active_model": cur_m, "recommended_models": recs}, ensure_ascii=False, indent=2))
                return 0
            rows = [[("*" if m == cur_m else " ") + m, self._t("Active", "当前生效") if m == cur_m else self._t("2026 Recommended", "2026 官方推荐")] for m in recs]
            self.out_table(
                self._t(f"Recommended 2026 Models · {pid.upper()} (run `llm model <id>` or Tab)", f"2026 官方推荐模型 · {pid.upper()}（输入 `llm model <id>` 或按 Tab 补全）"),
                [self._t("Model ID", "模型 ID"), self._t("Status", "状态")],
                rows,
            )
            return 0

        if sub == "temp" and len(args) >= 2:
            return self._cmd_params(["set", "llm_temperature", args[1]], as_json)

        if sub in {"on", "off"}:
            apply_settings_update({"config": {"llm_enabled": sub == "on"}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(
                self._t(
                    f"✓ AI risk-light filter {'ENABLED' if sub == 'on' else 'DISABLED (pure quant rules, $0 token spend)'}.",
                    f"✓ AI 风险灯已{'启用' if sub == 'on' else '关闭（纯量化规则零费用运行）'}。",
                ),
                style="green",
            )
            return 0

        if sub == "test":
            cur_cfg = load_runtime_config(self.config_path)
            res = test_llm_connection(cur_cfg, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            tag = self._t("PASS", "通过") if res.get("ok") else self._t("FAIL", "失败")
            self.out(f"[{tag}] {res.get('message')}", style="green" if res.get("ok") else "red")
            return 0 if res.get("ok") else 1

        if sub == "guide":
            pid = args[1].strip().lower() if len(args) >= 2 else cfg["llm_provider"]
            return self._cmd_guide([pid], as_json)

        self.out(self._t("Usage: `llm list|use <id>|model [id]|temp <0-1>|on|off|test|guide [id]`", "用法：`llm list|use <id>|model [id]|temp <0-1>|on|off|test|guide [id]`"))
        return 1

    def _cmd_secret(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "list"
        allowed = sorted(_allowed_secret_keys())

        if sub == "list":
            items = [
                {"key": k, **get_secret_masked(k, path=self.secrets_path)}
                for k in allowed
            ]
            if as_json:
                self.out(json.dumps(items, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [it["key"], self._t("Encrypted", "已加密") if it["configured"] else self._t("Empty", "未配置"), it["masked"] or "-", it["source"] or "-"]
                for it in items
            ]
            self.out_table(
                self._t("Windows DPAPI Local Encrypted Vault (Never Echoes Plaintext)", "Windows DPAPI 本机加密密钥库（永不输出明文）"),
                [self._t("Secret Key", "密钥键名"), self._t("Status", "状态"), self._t("Masked", "脱敏掩码"), self._t("Source", "来源")],
                rows,
            )
            return 0

        if sub == "set" and len(args) >= 2:
            key = args[1].strip()
            if key not in allowed:
                self.out(self._t(f"Secret key `{key}` is not allowed. Run `secret list` for valid keys.", f"不允许的密钥键名 `{key}`，输入 `secret list` 查看白名单。"), style="red")
                return 1
            if len(args) >= 3:
                val = args[2].strip()
            else:
                prompt_txt = self._t(f"Enter {key} (encrypted via Windows DPAPI): ", f"请输入 {key}（将加密存入本机 DPAPI）：")
                val = (
                    self.input_fn(prompt_txt).strip()
                    if self._custom_io
                    else getpass.getpass(prompt_txt).strip()
                )
            if not val:
                self.out(self._t("Empty input; unchanged.", "输入为空，未修改。"), style="yellow")
                return 1
            apply_settings_update({"secrets": {key: val}}, config_path=self.config_path, secrets_path=self.secrets_path)
            st = get_secret_masked(key, path=self.secrets_path)
            self.out(self._t(f"✓ Secret `{key}` saved encrypted (masked: {st['masked']}).", f"✓ 密钥 `{key}` 已加密落盘（掩码：{st['masked']}）。"), style="green")
            return 0

        if sub in {"del", "rm", "delete"} and len(args) >= 2:
            key = args[1].strip()
            if key not in allowed:
                self.out(self._t(f"Unknown secret key `{key}`.", f"未知密钥键名 `{key}`。"), style="yellow")
                return 1
            apply_settings_update({"clear_secrets": [key]}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(self._t(f"✓ Removed `{key}` from local DPAPI vault.", f"✓ 已从本机 DPAPI 密钥库移除 `{key}`。"), style="green")
            return 0

        self.out(self._t("Usage: `secret list` | `secret set <key>` | `secret del <key>`", "用法：`secret list` | `secret set <key>` | `secret del <key>`"))
        return 1

    def _cmd_guide(self, args: list[str], as_json: bool) -> int:
        target = args[0].strip().lower() if args else load_runtime_config(self.config_path).venue
        if target in VENUE_ONBOARDING_GUIDES:
            g = localize_venue_guide(target, get_venue_guide(target), self.lang)
            if as_json:
                self.out(json.dumps(g, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Portal', '官方入口')}  : {g['portal_label']}  ({g['portal_url']})",
                f"{self._t('Summary', '说明')}     : {g['summary']}",
                "",
                self._t("[Setup Steps]", "【操作步骤】"),
                *[f"  {i}. {step}" for i, step in enumerate(g["steps"], 1)],
                "",
                self._t("[Required Permissions]", "【建议勾选权限】"),
                *[f"  + {p}" for p in g["permissions_allow"]],
                "",
                self._t("[Strictly Forbidden]", "【严禁勾选权限】"),
                *[f"  ! {p}" for p in g["permissions_deny"]],
                "",
                f"{self._t('Note', '注意事项')}: {g['tips']}",
            ]
            self.out_panel(g["title"], lines, border="#3b82f6")
            return 0

        if target in LLM_ONBOARDING_GUIDES:
            g = localize_llm_guide(target, get_llm_guide(target), self.lang)
            if as_json:
                self.out(json.dumps(g, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"{self._t('Portal', '官方入口')}   : {g['portal_label']}  ({g['portal_url'] or self._t('Custom URL', '自定义地址')})",
                f"{self._t('Pricing', '费率参考')}  : {g['cost_hint']}",
                "",
                self._t("[Setup Steps]", "【配置步骤】"),
                *[f"  {i}. {step}" for i, step in enumerate(g["steps"], 1)],
            ]
            self.out_panel(self._t(f"AI Gateway Setup Guide · {target.upper()}", f"AI 模型接入教程 · {target.upper()}"), lines, border="#06b6d4")
            return 0

        self.out(
            self._t(
                f"No guide found for `{target}`. Venues: {', '.join(VENUE_ONBOARDING_GUIDES)} | LLMs: {', '.join(LLM_ONBOARDING_GUIDES)}",
                f"未找到 `{target}` 的引导教程。可选渠道：{', '.join(VENUE_ONBOARDING_GUIDES)}；可选模型：{', '.join(LLM_ONBOARDING_GUIDES)}",
            )
        )
        return 1

    def _cmd_start(self, args: list[str], _as_json: bool) -> int:
        if not args:
            self.out(self._t("Usage: `start paper [--venue V] [--strategy S]` or `start dashboard [--port 8770]`", "用法：`start paper [--venue V] [--strategy S]` 或 `start dashboard [--port 8770]`"))
            return 1
        target = args[0].lower()
        if target not in {"paper", "dashboard"}:
            self.out(
                self._t(
                    "Only `paper` or `dashboard` can be launched in background here; `live` requires dedicated interactive confirmation.",
                    "仅支持在操作台托管启动 `paper`（模拟盘）或 `dashboard`（本机看板）；实盘必须经独立交互终端人工确认。",
                ),
                style="yellow",
            )
            return 1
        old = self._managed_procs.get(target)
        if old is not None and old.poll() is None:
            self.out(self._t(f"`{target}` is already running (PID {old.pid}).", f"{target} 已在运行中（PID {old.pid}），无需重复启动。"), style="yellow")
            return 0
        cmd = [sys.executable, "-m", "prismquant", target, *args[1:]]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._managed_procs[target] = proc
        self.out(
            self._t(
                f"✓ Launched `{target}` in background (PID {proc.pid}). Use `ps` to inspect, `stop {target}` to stop.",
                f"✓ 已在后台拉起 `{target}`（PID {proc.pid}）。使用 `ps` 查看状态，`stop {target}` 停止。",
            ),
            style="green",
        )
        return 0

    def _cmd_stop(self, args: list[str], _as_json: bool) -> int:
        target = args[0].lower() if args else "all"
        names = list(self._managed_procs.keys()) if target == "all" else [target]
        stopped = []
        for name in names:
            proc = self._managed_procs.get(name)
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
                stopped.append(f"{name}(PID {proc.pid})")
            self._managed_procs.pop(name, None)
        if stopped:
            self.out(self._t(f"✓ Stopped managed processes: {', '.join(stopped)}", f"✓ 已停止托管进程：{', '.join(stopped)}"), style="green")
        else:
            self.out(self._t("No running managed processes to stop.", "当前没有需要停止的托管进程。"), style="bright_black")
        return 0

    def _cmd_ps(self, _args: list[str], as_json: bool) -> int:
        items = [
            {"name": n, "pid": p.pid, "status": "RUNNING" if p.poll() is None else f"EXITED({p.returncode})"}
            for n, p in self._managed_procs.items()
        ]
        if as_json:
            self.out(json.dumps(items, ensure_ascii=False, indent=2))
            return 0
        rows = [[it["name"], str(it["pid"]), it["status"]] for it in items]
        self.out_table(self._t("Managed Background Processes", "操作台托管后台进程"), [self._t("Service", "服务名"), "PID", self._t("Status", "运行状态")], rows)
        return 0

    def _cmd_open(self, args: list[str], _as_json: bool) -> int:
        port = 8770
        if args and args[0].isdigit():
            port = max(1024, min(65535, int(args[0])))
        url = f"http://127.0.0.1:{port}/"
        if not _is_port_listening("127.0.0.1", port):
            self.out(
                self._t(
                    f"Dashboard port {port} is not listening yet. Run `start dashboard` first, then `open`.",
                    f"看板端口 {port} 尚未监听。请先输入 `start dashboard` 启动看板后再执行 `open`。",
                ),
                style="yellow",
            )
            return 1
        if not self._custom_io:
            webbrowser.open(url)
        self.out(self._t(f"✓ Opened PrismQuant Dashboard: {url}", f"✓ 已打开 PrismQuant 监控看板：{url}"), style="green")
        return 0

    def _cmd_kill(self, args: list[str], _as_json: bool) -> int:
        reason = " ".join(args).strip() or "Manual kill-switch triggered via PrismQuant CLI"
        p = enable_kill_switch(reason, path=self.kill_switch_path)
        self.out(self._t(f"! KILL_SWITCH activated ({p}). All new entries halted.", f"! 已激活紧急停止开关 KILL_SWITCH ({p})，禁止一切新开仓。"), style="bold red")
        return 0

    def _cmd_resume(self, _args: list[str], _as_json: bool) -> int:
        disable_kill_switch(self.kill_switch_path)
        self.out(self._t("✓ KILL_SWITCH cleared.", "✓ 已解除紧急停止开关（KILL_SWITCH）。"), style="green")
        return 0

    def _cmd_backtest(self, args: list[str], _as_json: bool) -> int:
        mode = args[0].strip().lower() if args else "h35"
        if mode not in AUDIT_REGISTRY:
            self.out(
                self._t(
                    f"Unknown backtest id `{mode}`. Examples: h35, h19, h20, h21, h15, h9, h7, h5 ({len(AUDIT_REGISTRY)} registered).",
                    f"未知回测编号 `{mode}`，支持示例：h35, h19, h20, h21, h15, h9, h7, h5（共 {len(AUDIT_REGISTRY)} 项）。",
                ),
                style="yellow",
            )
            return 1
        self.out(
            self._t(
                f"Running read-only audit backtest `{mode}` (zero writes, never touches holdout/)...",
                f"正在只读重算登记回测 `{mode}`（不写试验台账、不触碰 holdout/）...",
            ),
            style="bright_black",
        )
        from quant_system.__main__ import main as cli_main

        return cli_main(["backtest", "--mode", mode])

    def _cmd_validate(self, _args: list[str], as_json: bool) -> int:
        cfg = load_runtime_config(self.config_path)
        _st, lg_p, ld_p, _gen = self._runtime_paths(cfg)
        res = validate_paper(logs_dir=ld_p, ledger_path=lg_p)
        if as_json:
            self.out(json.dumps(res, ensure_ascii=False, indent=2))
            return 0
        self.out_panel(
            self._t("3-Month Paper Validation Gate", "3 个月模拟盘验收结论"),
            [
                f"{self._t('Result', '是否通过')}   : {self._t('[PASS]', '【通过】') if res.get('pass') else self._t('[PENDING]', '【未达标】')}",
                f"{self._t('Progress', '运行进度')} : Cal {res.get('calendar_days', 0)}/{res.get('min_calendar_days', 90)}d · Trad {res.get('trading_days', 0)}/{res.get('min_trading_days', 60)}d",
                f"{self._t('Details', '原因详情')}  : {'; '.join(res.get('reasons') or [self._t('All checks passed', '全部指标合格')])}",
            ],
        )
        return 0 if res.get("pass") else 1

    def _cmd_evolve(self, _args: list[str], as_json: bool) -> int:
        from quant_system.__main__ import main as cli_main

        return cli_main(["evolve-report", "--json"] if as_json else ["evolve-report"])

    def _cmd_health(self, _args: list[str], _as_json: bool) -> int:
        from quant_system.__main__ import cmd_health

        return cmd_health()

    def _cmd_config(self, args: list[str], _as_json: bool) -> int:
        sub = args[0].lower() if args else "show"
        if sub == "reset":
            save_runtime_config(UserRuntimeConfig(), self.config_path)
            self.out(self._t("✓ Runtime config reset to factory defaults (DPAPI secrets preserved).", "✓ 运行期配置已重置为出厂默认（DPAPI 密钥库保持不动）。"), style="green")
            return 0
        cfg = load_runtime_config(self.config_path)
        self.out(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2))
        return 0

    def _cmd_wizard(self, args: list[str], _as_json: bool) -> int:
        target = args[0].lower() if args else "all"
        if target in {"all", "venue"}:
            venues = list(VENUE_PRESETS.keys())
            self.out(self._t("\n--- Setup Wizard 1/2: Brokerage / Crypto Venue ---", "\n--- 向导 1/2：配置证券或加密渠道 ---"))
            for idx, vid in enumerate(venues, 1):
                self.out(f"  [{idx}] {vid} — {venue_label(vid, VENUE_PRESETS[vid]['label'], self.lang)}")
            raw_v = self.input_fn(self._t(f"Select venue [1-{len(venues)}, Enter to skip]: ", f"选择渠道编号 [1-{len(venues)}，回车跳过]：")).strip()
            if raw_v.isdigit() and 1 <= int(raw_v) <= len(venues):
                vid = venues[int(raw_v) - 1]
                self._cmd_guide([vid], False)
                patch_cfg: dict[str, Any] = {"venue": vid}
                sec_dict: dict[str, str] = {}
                if vid == "ibkr":
                    gw = self.input_fn(self._t("IBKR Gateway URL [Enter for https://127.0.0.1:5000/v1/api]: ", "IBKR Client Portal 网关地址 [回车默认 https://127.0.0.1:5000/v1/api]：")).strip()
                    if gw:
                        patch_cfg["ibkr_gateway_url"] = gw
                for sf in VENUE_PRESETS[vid].get("secret_fields") or []:
                    val = self.input_fn(
                        self._t(f"Enter {sf['key']} (Enter to skip for zero-key crypto paper): ", f"输入 {sf['label']}（模拟盘加密现货可直接回车跳过）：")
                    ).strip()
                    if val:
                        sec_dict[str(sf["key"])] = val
                apply_settings_update({"config": patch_cfg, "secrets": sec_dict}, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(self._t(f"✓ Venue saved as {vid.upper()}.", f"✓ 渠道已保存为 {vid.upper()}。"), style="green")

        if target in {"all", "llm"}:
            providers = list(LLM_PROVIDER_PRESETS.keys())
            self.out(self._t("\n--- Setup Wizard 2/2: AI Model Gateway (2026-11) ---", "\n--- 向导 2/2：配置 AI 模型网关（2026-11 最新）---"))
            for idx, pid in enumerate(providers, 1):
                self.out(f"  [{idx}] {pid} — {llm_label(pid, LLM_PROVIDER_PRESETS[pid]['label'], self.lang)}")
            raw_p = self.input_fn(self._t(f"Select AI provider [1-{len(providers)}, Enter to skip]: ", f"选择 AI 厂商编号 [1-{len(providers)}，回车跳过]：")).strip()
            if raw_p.isdigit() and 1 <= int(raw_p) <= len(providers):
                pid = providers[int(raw_p) - 1]
                self._cmd_guide([pid], False)
                preset = LLM_PROVIDER_PRESETS[pid]
                model = self.input_fn(
                    self._t(f"Model ID [Enter for {preset['default_model'] or 'custom'}]: ", f"模型名称 [回车默认 {preset['default_model'] or '自定义'}]：")
                ).strip() or preset["default_model"]
                sec_dict = {}
                if preset.get("secret_name"):
                    key_val = self.input_fn(self._t("Enter API Key (Enter to keep existing): ", "输入 API Key（直接回车保持现有密钥不变）：")).strip()
                    if key_val:
                        sec_dict[str(preset["secret_name"])] = key_val
                apply_settings_update(
                    {"config": {"llm_provider": pid, "llm_model": model}, "secrets": sec_dict},
                    config_path=self.config_path,
                    secrets_path=self.secrets_path,
                )
                self.out(self._t(f"✓ AI gateway saved as {pid} ({model}).", f"✓ AI 网关已保存为 {pid} ({model})。"), style="green")
        return 0

    # ---------------- Beginner guided mode loop ----------------
    def _beginner_step(self) -> bool:
        cfg = load_runtime_config(self.config_path)
        kill_on = is_kill_switch_active(self.kill_switch_path)
        self.out_panel(
            self._t(
                f"PrismQuant {VERSION_DISPLAY} · Beginner Mode (type `pro` for Pro Mode)",
                f"PrismQuant {VERSION_DISPLAY} · 新手模式（输入 pro 切回专业模式）",
            ),
            [
                f"{self._t('Active Venue', '当前激活渠道')} : {venue_label(cfg.venue, VENUE_PRESETS[cfg.venue]['label'], self.lang)}",
                f"{self._t('AI Gateway', '当前 AI 网关')} : {llm_label(cfg.llm_provider, LLM_PROVIDER_PRESETS[cfg.llm_provider]['label'], self.lang)} ({cfg.resolved_llm_model()})",
                f"{self._t('Strategy', '当前运行策略')}     : {cfg.strategy_mode} · {self._t('Kill', '急停')}={self._t('ACTIVE', '已激活') if kill_on else self._t('OK', '正常')}",
                "------------------------------------------------------",
                self._t("  [1] Broker / Spot Crypto Setup Wizard & Guide", "  [1] 券商 / 加密交易所接入引导与配置（含教程）"),
                self._t("  [2] AI Model Gateway Setup (DeepSeek V4.1 / GPT-6 / Claude 5.5 / Ollama)", "  [2] AI 模型网关配置（DeepSeek V4.1 / GPT-6 / Claude 5.5 / Ollama）"),
                self._t("  [3] Inspect Live Account, Positions & Preflight Doctor", "  [3] 查看实时账户、持仓与零费用自检"),
                self._t("  [4] Test Venue & AI Connectivity ($0 Read-Only)", "  [4] 测试当前渠道与 AI 连通性（$0 只读）"),
                self._t("  [5] Toggle Emergency Kill-Switch (KILL_SWITCH)", "  [5] 切换紧急停止开关（KILL_SWITCH）"),
                self._t("  [lang] Switch Language (en / zh-CN / zh-TW)", "  [lang] 切换界面语言（en / zh-CN / zh-TW）"),
                self._t("  [pro] Switch to Pro Mode", "  [pro] 切换到【专业模式】"),
                self._t("  [0] Exit", "  [0] 退出"),
            ],
        )
        try:
            ans = self.input_fn(self._t("Choose [0-5 / lang / pro]: ", "新手向导选择 [0-5 / lang / pro]：")).strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        if ans in {"0", "q", "exit", "quit"}:
            return False
        if ans in {"pro", "mode pro", "dev", "mode dev"}:
            self._cmd_mode(["pro"], False)
            return True
        if ans == "lang":
            nxt = {"en": "zh-CN", "zh-CN": "zh-TW", "zh-TW": "en"}.get(self.lang, "en")
            self._cmd_lang([nxt], False)
            return True
        if ans == "1":
            self._cmd_wizard(["venue"], False)
        elif ans == "2":
            self._cmd_wizard(["llm"], False)
        elif ans == "3":
            self._cmd_status([], False)
            self._cmd_positions([], False)
            self._cmd_doctor([], False)
        elif ans == "4":
            self._cmd_llm(["test"], False)
            self._cmd_venue(["test"], False)
        elif ans == "5":
            if kill_on:
                self._cmd_resume([], False)
            else:
                self._cmd_kill([], False)
        else:
            self.execute_line(ans)
        return True

    # ---------------- Dynamic Prompt-Toolkit Autocomplete ----------------
    def _build_completer(self):
        if not _HAS_PT:
            return None
        cfg = load_runtime_config(self.config_path)
        active_models = list((LLM_PROVIDER_PRESETS.get(cfg.llm_provider) or {}).get("recommended_models") or [])
        model_map = {m: None for m in active_models} if active_models else None
        param_map = {k: None for k in DEVELOPER_PARAM_SPECS}
        strat_map = {s: None for s in strategy_choices()}
        venue_map = {v: None for v in VENUE_PRESETS}
        llm_map = {p: None for p in LLM_PROVIDER_PRESETS}
        sec_map = {k: None for k in _allowed_secret_keys()}
        return _NestedCompleter.from_nested_dict({
            "help": None,
            "?": None,
            "shortcuts": None,
            "lang": {"en": None, "zh-CN": None, "zh-TW": None},
            "mode": {"pro": None, "beginner": None, "dev": None},
            "status": {"--json": None},
            "doctor": {"--json": None},
            "watch": None,
            "positions": {"--json": None},
            "orders": {"--json": None},
            "fills": None,
            "quote": None,
            "signals": {"--json": None},
            "manifold": {"--json": None},
            "lab": {
                "status": {"--json": None},
                "stress": {
                    "lehman_2008": None,
                    "covid_2020": None,
                    "dotcom_2000": None,
                    "merton_jump_crash": None,
                    "rate_shock_2022": None,
                    "flash_crash_spread": None,
                    "--json": None,
                },
                "gex": {"SPY": None, "QQQ": None, "NVDA": None, "AVGO": None, "MU": None, "--json": None},
                "debate": {"NVDA": None, "SPY": None, "QQQ": None, "MU": None, "--llm": None, "--json": None},
                "rmt": {"--json": None},
                "overfit": {"--run": None, "--json": None},
                "enable": {"black_swan": None, "gex": None, "debate": None, "rmt": None, "all": None},
                "disable": {"black_swan": None, "gex": None, "debate": None, "rmt": None, "all": None},
            },
            "risk": {"--json": None},
            "radar": {"--refresh": None, "--json": None},
            "watchlist": {"--json": None},
            "logs": {"--type": {"loop": None, "order": None, "fill": None, "llm": None, "signal": None, "error": None}},
            "strategy": {"list": None, "info": strat_map, "use": strat_map},
            "params": {"show": {"llm": None, "strategy": None, "risk": None}, "diff": {"--json": None}, "set": param_map, "reset": param_map},
            "universe": {"list": None, "add": None, "rm": None, "reset": None, "dynamic": {"on": None, "off": None, "status": None, "refresh": None}},
            "venue": {"list": None, "use": venue_map, "test": venue_map, "guide": venue_map},
            "llm": {"list": None, "use": llm_map, "model": model_map, "models": None, "temp": None, "on": None, "off": None, "test": None, "guide": llm_map},
            "secret": {"list": None, "set": sec_map, "del": sec_map},
            "guide": {**venue_map, **llm_map},
            "wizard": {"venue": None, "llm": None},
            "start": {"paper": None, "dashboard": None},
            "stop": {"paper": None, "dashboard": None, "all": None},
            "ps": None,
            "open": None,
            "backtest": {k: None for k in list(AUDIT_REGISTRY.keys())[:15]},
            "validate": {"--json": None},
            "evolve": {"--json": None},
            "health": None,
            "kill": None,
            "resume": None,
            "config": {"show": None, "reset": None},
            "banner": None,
            "clear": None,
            "exit": None,
        })

    # ---------------- Main Interactive REPL Loop ----------------
    def run_interactive(self) -> int:
        self.render_startup_header()

        session = None
        if _HAS_PT and not self._custom_io and sys.stdin.isatty():
            hist_path = RUNTIME / "cli_history.txt"
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            pt_style = _PTStyle.from_dict({
                "prompt.brand": "bold #f8fafc",
                "prompt.ctx": "#64748b",
                "prompt.kill": "bold #f43f5e",
                "prompt.arrow": "bold #60a5fa",
                "bottom-toolbar": "bg:#0f172a #94a3b8",
            })
            kb = _KeyBindings()

            @kb.add("c-l")
            def _clear_and_redraw(event) -> None:
                event.app.renderer.clear()
                self.render_startup_header()

            session = _PromptSession(
                history=_FileHistory(str(hist_path)),
                completer=_DynamicCompleter(self._build_completer),
                style=pt_style,
                key_bindings=kb,
            )

        while not self._should_exit:
            if self.ui_mode == "beginner":
                if not self._beginner_step():
                    break
                continue

            cfg = load_runtime_config(self.config_path)
            kill_on = is_kill_switch_active(self.kill_switch_path)
            kill_flag = " KILL!" if kill_on else ""
            plain_prompt = f"prismquant [{cfg.venue}·{cfg.strategy_mode}{kill_flag}]> "
            try:
                if session is not None:
                    if self.console is not None and _HAS_RICH:
                        self.console.print(_RichRule(style="#1e293b"))

                    def _toolbar():
                        c = load_runtime_config(self.config_path)
                        k = "KILL" if is_kill_switch_active(self.kill_switch_path) else "ARMED"
                        model_s = (c.resolved_llm_model() or c.llm_provider)[:24]
                        cols = shutil.get_terminal_size((100, 24)).columns
                        left = self._t(" ? shortcuts · Tab complete · lang · Ctrl+L clear", " ? 快捷键 · Tab 补全 · lang 切语言 · Ctrl+L 清屏")
                        right = f"{c.venue.upper()} · {model_s} · {k} · {self.lang} "
                        if len(left) + len(right) + 2 <= cols:
                            return left + (" " * (cols - len(left) - len(right))) + right
                        compact = f" ? help · Tab  |  {c.venue.upper()} · {model_s} · {k} "
                        return compact[: max(20, cols - 1)]

                    prompt_frags: list[tuple[str, str]] = [
                        ("class:prompt.brand", "prismquant "),
                        ("class:prompt.ctx", f"[{cfg.venue}·{cfg.strategy_mode}]"),
                    ]
                    if kill_on:
                        prompt_frags.append(("class:prompt.kill", " [KILL]"))
                    prompt_frags.append(("class:prompt.arrow", " ❯ "))

                    line = session.prompt(prompt_frags, bottom_toolbar=_toolbar)
                else:
                    line = self.input_fn(plain_prompt)
            except KeyboardInterrupt:
                self.out(self._t("^C (type `exit` or press Ctrl+D to quit)", "^C（输入 `exit` 或按 Ctrl+D 退出操作台）"), style="bright_black")
                continue
            except EOFError:
                break

            self.execute_line(line)

        return 0


def run_cli_console(
    *,
    config_path: Path | None = None,
    secrets_path: Path | None = None,
    kill_switch_path: Path | None = None,
    input_fn: Callable[[str], str] | None = None,
    print_fn: Callable[[str], None] | None = None,
    simple_mode: bool = False,
    exec_command: str | None = None,
    initial_lang: str | None = None,
) -> int:
    """Run PrismQuant Developer Quant Terminal (single-command, REPL, or Beginner Guided Mode)."""
    console = QuantDeveloperConsole(
        config_path=config_path,
        secrets_path=secrets_path,
        kill_switch_path=kill_switch_path,
        input_fn=input_fn,
        print_fn=print_fn,
        initial_mode="beginner" if simple_mode else None,
        initial_lang=initial_lang,
    )
    if exec_command is not None and str(exec_command).strip():
        return console.execute_line(exec_command)
    return console.run_interactive()
