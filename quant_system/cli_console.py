"""PrismQuant (棱镜量化) V0.9.0 Preview · 专业开发者量化终端操作台 (REPL + Live TUI + 新手双模)。

对标 Hummingbot CLI / OpenBB / LEAN CLI 架构：
  - 专业开发者模式 (mode dev，默认)：交互式命令行 REPL，支持 Tab 自动补全、持久化历史、
    底部实时状态栏、--json 管道输出、rich.live 全屏 watch 监控、后台引擎启停托管、
    盘口/持仓/信号/V4.5 流形基因检视、策略库切换与 21 项开发者参数热调。
  - 新手引导模式 (mode beginner / --simple)：面向非专业用户的清晰分步菜单与保姆级券商/AI 接入向导。
"""

from __future__ import annotations

import getpass
import json
import shlex
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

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
    KILL_SWITCH_PATH,
    LOGS_DIR,
    PAPER_LEDGER_PATH,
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
    from rich.console import Console as _RichConsole
    from rich.live import Live as _RichLive
    from rich.panel import Panel as _RichPanel
    from rich.table import Table as _RichTable
    from rich.text import Text as _RichText

    _HAS_RICH = True
except Exception:  # noqa: BLE001
    _HAS_RICH = False

try:
    from prompt_toolkit import PromptSession as _PromptSession
    from prompt_toolkit.completion import NestedCompleter as _NestedCompleter
    from prompt_toolkit.history import FileHistory as _FileHistory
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
    return {
        "version": VERSION_DISPLAY,
        "config": cfg.to_dict(),
        "resolved_llm_base_url": cfg.resolved_llm_base_url(),
        "resolved_llm_model": cfg.resolved_llm_model(),
        "llm_presets": llm_presets_out,
        "venue_presets": venue_presets_out,
        "webhook_status": webhook_status,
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
        "strategy_overrides",
        "risk_overrides",
        "webhook_enabled",
        "webhook_events",
        "log_level",
        "journal_retention_days",
        "ibkr_gateway_url",
        "ibkr_verify_ssl",
        "venue_base_url",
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

    # 若用户切换了 venue，自动联动 market_track 并清理跨渠道残留自定义网关地址
    if "venue" in cfg_patch:
        v_id = str(cfg_patch["venue"] or "").strip().lower()
        if v_id in VENUE_PRESETS:
            merged["market_track"] = VENUE_PRESETS[v_id]["market_track"]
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


class QuantDeveloperConsole:
    """PrismQuant 专业开发者量化终端（支持 REPL、Rich TUI、后台引擎托管与新手双模）。"""

    def __init__(
        self,
        *,
        config_path: Path | None = None,
        secrets_path: Path | None = None,
        kill_switch_path: Path | None = None,
        status_path: Path | None = None,
        paper_ledger_path: Path | None = None,
        logs_dir: Path | None = None,
        input_fn: Callable[[str], str] | None = None,
        print_fn: Callable[[str], None] | None = None,
        use_rich: bool | None = None,
        initial_mode: str | None = None,
    ) -> None:
        self.config_path = Path(config_path or DEFAULT_RUNTIME_CONFIG_PATH)
        self.secrets_path = secrets_path
        self.kill_switch_path = Path(kill_switch_path or KILL_SWITCH_PATH)
        self._explicit_status_path = Path(status_path) if status_path is not None else None
        self._explicit_ledger_path = Path(paper_ledger_path) if paper_ledger_path is not None else None
        self._explicit_logs_dir = Path(logs_dir) if logs_dir is not None else None
        self._custom_io = (input_fn is not None) or (print_fn is not None)
        self.input_fn = input_fn or input
        self.print_fn = print_fn or print
        self.use_rich = (
            bool(use_rich)
            if use_rich is not None
            else (_HAS_RICH and not self._custom_io and sys.stdout.isatty())
        )
        self.console = _RichConsole() if (self.use_rich and _HAS_RICH) else None
        self._managed_procs: dict[str, subprocess.Popen] = {}
        self._should_exit = False

        cfg = load_runtime_config(self.config_path)
        self.ui_mode = initial_mode if initial_mode in {"dev", "beginner"} else cfg.ui_mode

    # ---------------- 路径解析（自动感知美股轨 vs 7×24 加密轨） ----------------
    def _runtime_paths(self, cfg: UserRuntimeConfig) -> tuple[Path, Path, Path, Path]:
        is_crypto = cfg.market_track == "crypto_spot"
        c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{cfg.venue}"
        st_p = self._explicit_status_path or ((c_root / "status.json") if is_crypto else STATUS_PATH)
        lg_p = self._explicit_ledger_path or ((c_root / "paper" / "ledger.json") if is_crypto else PAPER_LEDGER_PATH)
        ld_p = self._explicit_logs_dir or ((c_root / "logs") if is_crypto else LOGS_DIR)
        gen_p = (c_root / "evolved_genome.json") if is_crypto else (PAPER_LEDGER_PATH.parents[1] / "evolved_genome.json")
        return st_p, lg_p, ld_p, gen_p

    # ---------------- 输出渲染封装（Rich TUI + 纯文本双模） ----------------
    def out(self, text: str = "", *, style: str = "") -> None:
        if self.console is not None:
            self.console.print(text, style=style or None)
        else:
            self.print_fn(text)

    def out_panel(self, title: str, lines: list[str], *, border: str = "bright_black") -> None:
        if self.console is not None and _HAS_RICH:
            self.console.print(_RichPanel("\n".join(lines), title=title, border_style=border, expand=False))
        else:
            self.print_fn(f"=== {title} ===")
            for ln in lines:
                self.print_fn(ln)

    def out_table(self, title: str, columns: list[str], rows: list[list[str]]) -> None:
        if self.console is not None and _HAS_RICH:
            tbl = _RichTable(title=title, header_style="bold white", border_style="bright_black", show_lines=False)
            for col in columns:
                justify = "right" if any(k in col for k in ("价", "额", "数", "盈", "仓", "值", "bps", "USD", "%", "限")) else "left"
                tbl.add_column(col, justify=justify)
            for r in rows:
                tbl.add_row(*[str(c) for c in r])
            self.console.print(tbl)
            return

        self.print_fn(f"\n[{title}]")
        if not rows:
            self.print_fn("  (暂无数据)")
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

    # ---------------- 单行命令解析与分发 ----------------
    def execute_line(self, line: str) -> int:
        raw = str(line or "").strip()
        if not raw or raw.startswith("#"):
            return 0
        if raw.startswith("/"):
            raw = raw[1:].strip()
        try:
            tokens = shlex.split(raw)
        except ValueError as err:
            self.out(f"命令语法解析失败：{err}", style="red")
            return 1
        if not tokens:
            return 0

        cmd = tokens[0].lower()
        args = tokens[1:]
        as_json = "--json" in args
        clean_args = [a for a in args if a != "--json"]

        handlers: dict[str, Callable[[list[str], bool], int]] = {
            "help": self._cmd_help,
            "?": self._cmd_help,
            "mode": self._cmd_mode,
            "status": self._cmd_status,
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
            "risk": self._cmd_risk,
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
            "kill": self._cmd_kill,
            "resume": self._cmd_resume,
            "backtest": self._cmd_backtest,
            "validate": self._cmd_validate,
            "evolve": self._cmd_evolve,
            "health": self._cmd_health,
            "config": self._cmd_config,
            "clear": self._cmd_clear,
            "cls": self._cmd_clear,
            "exit": self._cmd_exit,
            "quit": self._cmd_exit,
        }
        fn = handlers.get(cmd)
        if fn is None:
            self.out(f"未知命令 `{cmd}`。输入 `help` 查看全部专业开发者命令，或输入 `mode beginner` 切换新手模式。", style="yellow")
            return 1
        try:
            return fn(clean_args, as_json)
        except Exception as err:  # noqa: BLE001
            self.out(f"命令执行异常 [{type(err).__name__}]：{err}", style="red")
            return 1

    # ---------------- 核心开发者命令实现 ----------------
    def _cmd_exit(self, _args: list[str], _as_json: bool) -> int:
        self._should_exit = True
        self.out("已退出 PrismQuant 开发者量化操作台。", style="bright_black")
        return 0

    def _cmd_clear(self, _args: list[str], _as_json: bool) -> int:
        if self.console is not None:
            self.console.clear()
        return 0

    def _cmd_help(self, args: list[str], _as_json: bool) -> int:
        rows = [
            ["监控与进程", "status [--json] | watch [sec] | ps | start paper|dashboard | stop [name] | logs [N] [--type T]"],
            ["盘口与账本", "quote <SYM...> | positions | orders | fills [N] | signals | manifold | risk"],
            ["策略与调参", "strategy list|info <id>|use <id> | params show [group]|set <k> <v>|reset | universe list|add|rm|reset"],
            ["回测与诊断", "backtest [h35|..] | validate | evolve | health | kill [reason] | resume"],
            ["渠道与模型", "venue list|use <id>|test [id]|guide <id> | llm list|use|model|temp|on|off|test|guide <id>"],
            ["密钥与配置", "secret list|set <key>|del <key> | guide <id> | wizard [venue|llm] | config show|reset"],
            ["模式与会话", "mode dev|beginner | clear | exit"],
        ]
        self.out_table(f"PrismQuant {VERSION_DISPLAY} · Developer Quant CLI 命令速查（支持 / 前缀与 Tab 补全）", ["功能域", "命令语法"], rows)
        if args:
            self.out(f"提示：查看具体券商或模型配置教程请输入 `guide schwab|ibkr|binance|bybit|okx|deepseek|openai|ollama`。")
        return 0

    def _cmd_mode(self, args: list[str], _as_json: bool) -> int:
        if not args:
            self.out(f"当前交互模式：{self.ui_mode}（可选：`mode dev` 专业开发者台 | `mode beginner` 新手引导模式）")
            return 0
        target = args[0].strip().lower()
        if target in {"simple", "novice", "beginner", "新手"}:
            target = "beginner"
        elif target in {"dev", "pro", "developer", "开发者"}:
            target = "dev"
        else:
            self.out("无效模式，请输入 `mode dev` 或 `mode beginner`。", style="yellow")
            return 1
        self.ui_mode = target
        apply_settings_update({"config": {"ui_mode": target}}, config_path=self.config_path, secrets_path=self.secrets_path)
        self.out(f"已切换为：{'专业开发者量化控制台 (dev)' if target == 'dev' else '新手引导模式 (beginner)'}", style="green")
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
        track_lbl = "7×24 加密现货轨" if cfg["market_track"] == "crypto_spot" else "美股常规证券轨"
        lines = [
            f"版本/模式 : PrismQuant {VERSION_DISPLAY} · 模式={self.ui_mode} · 急停={'[已激活]' if data['kill_switch'] else '正常放行'}",
            f"渠道/轨道 : {cfg['venue'].upper()} ({track_lbl}) · 策略={cfg['strategy_mode']}",
            f"账户权益  : Equity=${float(eq):,.2f} · Cash=${float(cash):,.2f} · 持仓={pos_cnt} · 挂单={ord_cnt}",
            f"AI 网关   : {'启用' if cfg['llm_enabled'] else '已关闭'} · {cfg['llm_provider']} ({cfg['llm_model'] or 'default'}) · T={cfg['llm_temperature']} · MaxTok={cfg['llm_max_tokens']}",
            f"3个月验收 : 日历 {prog['calendar_days']}/{prog['min_calendar_days']} 天 · 交易日 {prog['trading_days']}/{prog['min_trading_days']} 天",
            f"开发者覆盖: strategy_overrides={len(cfg.get('strategy_overrides') or {})} 项 · risk_overrides={len(cfg.get('risk_overrides') or {})} 项",
        ]
        if data["managed_processes"]:
            ps_str = ", ".join(f"{k}(PID {v['pid']} {'UP' if v['alive'] else 'EXIT'})" for k, v in data["managed_processes"].items())
            lines.append(f"托管进程  : {ps_str}")
        self.out_panel("PrismQuant 实时运行全景", lines)
        return 0

    def _cmd_watch(self, args: list[str], _as_json: bool) -> int:
        interval = 2.0
        if args:
            try:
                interval = max(0.5, min(30.0, float(args[0])))
            except ValueError:
                pass
        if not (self.use_rich and _HAS_RICH):
            self.out("当前终端不支持全屏动态刷新，已输出一次实时状态快照：")
            return self._cmd_status([], False)

        def _render_live():
            d = self._collect_status_data()
            cfg = d["config"]
            st = d["status"]
            lg = d["ledger"]
            eq = float(st.get("equity", lg.get("cash", cfg["paper_capital_usd"])))
            cash = float(st.get("cash", lg.get("cash", cfg["paper_capital_usd"])))
            tbl = _RichTable(
                title=f"PrismQuant {VERSION_DISPLAY} · LIVE MONITOR ({cfg['venue'].upper()} / {cfg['strategy_mode']})  [Ctrl+C 返回命令台]",
                border_style="bright_black",
                expand=True,
            )
            tbl.add_column("代码", style="bold")
            tbl.add_column("名称")
            tbl.add_column("持仓数量", justify="right")
            tbl.add_column("均价", justify="right")
            tbl.add_column("市值 USD", justify="right")
            tbl.add_column("浮盈 USD", justify="right")
            positions = st.get("positions") or lg.get("positions") or {}
            if isinstance(positions, dict) and positions:
                for sym, info in sorted(positions.items()):
                    if not isinstance(info, dict):
                        continue
                    qty = float(info.get("quantity", 0.0))
                    avg = float(info.get("avg_price", 0.0))
                    mv = float(info.get("market_value", qty * avg))
                    pnl = mv - qty * avg
                    p_str = f"[green]+${pnl:,.2f}[/green]" if pnl >= 0 else f"[red]-${abs(pnl):,.2f}[/red]"
                    tbl.add_row(sym, cn_name(sym), f"{qty:.4f}", f"${avg:,.2f}", f"${mv:,.2f}", p_str)
            else:
                tbl.add_row("-", "当前空仓", "0", "-", "$0.00", "$0.00")
            ts = datetime.now().strftime("%H:%M:%S")
            kill_tag = "[bold red]KILL ACTIVE[/bold red]" if d["kill_switch"] else "[green]ARMED/OK[/green]"
            subtitle = f"同步 {ts} | 权益 ${eq:,.2f} | 现金 ${cash:,.2f} | 急停 {kill_tag} | 每 {interval:.1f}s 刷新"
            return _RichPanel(tbl, subtitle=subtitle, border_style="bright_black")

        try:
            with _RichLive(_render_live(), refresh_per_second=2, console=self.console) as live:
                while True:
                    time.sleep(interval)
                    live.update(_render_live())
        except KeyboardInterrupt:
            self.out("已退出实时监控视图。", style="bright_black")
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
            rows.append([sym, cn_name(sym) or "-", f"{qty:.4f}", f"${avg:,.4f}", f"${mv:,.2f}", f"{pnl:+,.2f} ({pct:+.2f}%)"])
        self.out_table("当前持仓明细", ["代码", "中文名", "持仓数", "成本均价", "市值 USD", "浮盈"], rows)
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
        self.out_table("未成交挂单", ["订单号", "标的", "方向", "数量", "限价", "状态"], rows)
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
        self.out_table(f"最近 {len(rows)} 笔成交记录", ["时间", "标的", "方向", "数量", "成交价", "成交额 USD"], rows)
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
                rows.append([sym, cn_name(sym) or "-", "-", "-", "-", "无报价"])
                continue
            mid = (q.bid + q.ask) / 2.0 if (q.bid > 0 and q.ask > 0) else q.last
            spread_bps = ((q.ask - q.bid) / mid * 10_000.0) if (mid > 0 and q.ask >= q.bid > 0) else 0.0
            rows.append([sym, cn_name(sym) or "-", f"${q.bid:,.4f}", f"${q.ask:,.4f}", f"${q.last:,.4f}", f"{spread_bps:.1f} bps"])
        self.out_table(f"实时盘口查询 ({cfg.venue.upper()})", ["标的", "名称", "买一 Bid", "卖一 Ask", "最新价", "点差 bps"], rows)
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
        self.out_table("最新策略信号矩阵", ["标的", "大盘状态", "动作/信号", "综合分", "AI灯", "判定摘要"], rows)
        return 0

    def _cmd_manifold(self, _args: list[str], as_json: bool) -> int:
        d = self._collect_status_data()
        exp = d["status"].get("experimental_v45") or (d["genome"].get("telemetry") if isinstance(d["genome"], dict) else None) or {}
        if as_json:
            self.out(json.dumps(exp, ensure_ascii=False, indent=2))
            return 0
        if not exp:
            self.out("当前尚未生成 V4.5 实验数学流形遥测（运行 alpha_stock_swing 模拟盘至少一个交易周期后生成）。", style="yellow")
            return 0
        met = exp.get("manifold") or exp.get("metrics") or exp
        csevo = exp.get("csevo") or {}
        sym_evo = exp.get("sym_evo") or {}
        lines = [
            f"Hawkes 传染分支比 : {met.get('hawkes_branching', '-')}",
            f"Sliced-Wasserstein: {met.get('sw2_distance', '-')}",
            f"TDA H1 环流熵     : {met.get('tda_h1_entropy', '-')} · Koopman 谱半径: {met.get('koopman_spectral_radius', '-')}",
            f"ACI 保形覆盖率    : {met.get('aci_coverage', '-')} · Ledoit-Wolf 收缩: {met.get('lw_shrinkage', '-')}",
            f"CSEvo 三宇宙权重  : {json.dumps(csevo.get('weights') or {}, ensure_ascii=False)}",
            f"SE-SymEvo 基因舱  : Gen={sym_evo.get('generation', 0)} · 活跃={len(sym_evo.get('active_genes') or [])} · 育苗={len(sym_evo.get('nursery_genes') or [])}",
        ]
        self.out_panel("V4.5 十维实验数学流形 & 自进化基因舱检视", lines)
        active = sym_evo.get("active_genes") or []
        if active:
            g_rows = [
                [str(g.get("id", "-"))[:12], f"{float(g.get('t_stat', 0)):.2f}", f"{float(g.get('weight', 0)):.3f}", str(g.get("expr", ""))[:54]]
                for g in active[:8]
                if isinstance(g, dict)
            ]
            self.out_table("活跃实战符号基因 (t >= 1.6)", ["基因 ID", "t-stat", "权重", "符号表达式"], g_rows)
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
            self.out("当前模拟盘净值序列样本不足，尚未计算出 VaR95 / Sortino / Calmar 风险指标。", style="yellow")
            return 0
        rows = [[k, str(v)] for k, v in metrics.items()]
        self.out_table("机构级组合尾部风险指标", ["指标名称", "当前值"], rows)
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
        self.out_table(f"最近运行事件日志 (条数={len(rows)})", ["UTC 时间", "类型", "详情载荷"], rows)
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
                    "仅模拟盘" if s["paper_only"] else "允许实盘",
                    str(s["max_positions"]),
                    f"{s['intraday_stop_loss_pct']*100:.1f}%",
                    str(s["universe_size"]),
                    s["label_cn"][:34],
                ]
                for s in catalog
            ]
            self.out_table("PrismQuant 策略注册库 (11 套策略)", ["策略 ID", "研究编号", "门禁", "槽位", "止损", "标的数", "说明"], rows)
            return 0

        if sub == "info" and len(args) >= 2:
            name = args[1].strip()
            spec = STRATEGY_REGISTRY.get(name)
            if spec is None:
                self.out(f"未找到策略 `{name}`，输入 `strategy list` 查看全部策略。", style="yellow")
                return 1
            info = next(s for s in catalog if s["name"] == name)
            if as_json:
                self.out(json.dumps(info, ensure_ascii=False, indent=2))
                return 0
            self.out_panel(
                f"策略详情 · {spec.name}",
                [
                    f"名称描述 : {spec.label_cn}",
                    f"研究编号 : {spec.research_id} · 实盘门禁={'仅模拟盘 (paper_only)' if spec.paper_only else '允许实盘 (需通过90天验收)'}",
                    f"默认参数 : max_positions={spec.max_positions} · max_position_pct={spec.max_position_pct:.0%} · stop_loss={spec.intraday_stop_loss_pct:.1%} · history_days={spec.history_days}",
                    f"默认标的 : {', '.join(spec.universe)}",
                ],
            )
            return 0

        if sub == "use" and len(args) >= 2:
            name = args[1].strip()
            if name not in STRATEGY_REGISTRY:
                self.out(f"未知策略 `{name}`，可选：{', '.join(strategy_choices())}", style="yellow")
                return 1
            apply_settings_update({"config": {"strategy_mode": name}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ 默认策略已切换为 `{name}`（重启模拟盘进程即刻生效）。", style="green")
            return 0

        self.out("用法：`strategy list` | `strategy info <name>` | `strategy use <name>`")
        return 1

    def _cmd_params(self, args: list[str], as_json: bool) -> int:
        sub = args[0].lower() if args else "show"
        cfg = load_runtime_config(self.config_path)

        if sub == "show":
            group_filter = args[1].lower() if len(args) >= 2 else ""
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
                entries.append({
                    "key": key,
                    "group": spec["group"],
                    "value": cur_val,
                    "default": spec["default"],
                    "overridden": overridden,
                    "bounds": f"[{spec['min']}, {spec['max']}]" if spec["type"] != "choice" else "/".join(spec["choices"]),
                    "label": spec["label"],
                })
            if as_json:
                self.out(json.dumps(entries, ensure_ascii=False, indent=2))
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
            self.out_table("开发者可调参数矩阵 (* 表示已覆盖默认；实盘硬红线不可突破)", ["参数键", "分组", "当前值", "默认", "安全范围", "说明"], rows)
            return 0

        if sub == "set" and len(args) >= 3:
            key = args[1].strip()
            raw_val = args[2].strip()
            ok, parsed, err = _parse_typed_param(key, raw_val)
            if not ok:
                self.out(f"参数校验失败：{err}", style="red")
                return 1
            spec = DEVELOPER_PARAM_SPECS[key]
            if spec["group"] == "llm":
                patch = {"config": {key: parsed}}
            elif spec["group"] == "strategy":
                patch = {"config": {"strategy_overrides": {key: parsed}}}
            else:
                patch = {"config": {"risk_overrides": {key: parsed}}}
            apply_settings_update(patch, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ 已设置 `{key} = {parsed}`（已持久化，重启引擎或下轮读取生效）。", style="green")
            return 0

        if sub == "reset":
            if len(args) >= 2:
                key = args[1].strip()
                spec = DEVELOPER_PARAM_SPECS.get(key)
                if spec is None:
                    self.out(f"未知参数 `{key}`。", style="yellow")
                    return 1
                if spec["group"] == "llm":
                    patch = {"config": {key: spec["default"]}}
                elif spec["group"] == "strategy":
                    patch = {"config": {"strategy_overrides": {key: ""}}}
                else:
                    patch = {"config": {"risk_overrides": {key: ""}}}
                apply_settings_update(patch, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(f"✓ 参数 `{key}` 已恢复默认值 `{spec['default']}`。", style="green")
                return 0
            apply_settings_update({"reset_overrides": True}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out("✓ 全部开发者覆盖参数与自定义标的池已恢复出厂默认。", style="green")
            return 0

        self.out("用法：`params show [llm|strategy|risk]` | `params set <key> <val>` | `params reset [key]`")
        return 1

    def _cmd_universe(self, args: list[str], as_json: bool) -> int:
        cfg = load_runtime_config(self.config_path)
        is_crypto = cfg.market_track == "crypto_spot"
        sub = args[0].lower() if args else "list"
        cur_list = list(cfg.crypto_universe) if is_crypto else (list(cfg.us_custom_universe) or list(ALPHA_STOCK_UNIVERSE))

        if sub == "list":
            if as_json:
                self.out(json.dumps({"track": cfg.market_track, "symbols": cur_list}, ensure_ascii=False, indent=2))
                return 0
            rows = [[sym, cn_name(sym) or "-"] for sym in cur_list]
            self.out_table(f"当前激活轨道标的池 ({cfg.market_track}, 共 {len(rows)} 只)", ["代码", "中文名"], rows)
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
            self.out(f"✓ 已更新 {field_name}（共 {len(new_list)} 只）：{', '.join(new_list[:10])}{'...' if len(new_list) > 10 else ''}", style="green")
            return 0

        if sub == "reset":
            patch = {"crypto_universe": list(DEFAULT_CRYPTO_UNIVERSE)} if is_crypto else {"us_custom_universe": []}
            apply_settings_update({"config": patch}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out("✓ 标的池已恢复默认配置。", style="green")
            return 0

        self.out("用法：`universe list` | `universe add <SYM...>` | `universe rm <SYM...>` | `universe reset`")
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
                st = "已配凭据" if vm["credentials_configured"] else ("免密公开行情" if vm["supports_public_quotes_without_key"] else "待配置")
                rows.append([mark + vid, vm["market_track"], st, vm["label"]])
            self.out_table("五大证券与加密现货渠道", ["渠道 ID", "轨道", "状态", "名称"], rows)
            return 0

        if sub == "use" and len(args) >= 2:
            vid = args[1].strip().lower()
            if vid not in VENUE_PRESETS:
                self.out(f"未知渠道 `{vid}`，可选：{', '.join(VENUE_PRESETS)}", style="yellow")
                return 1
            apply_settings_update({"config": {"venue": vid}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ 活跃渠道已切换为 `{vid}` ({VENUE_PRESETS[vid]['label']})。输入 `guide {vid}` 查看接入教程。", style="green")
            return 0

        if sub == "test":
            vid = args[1].strip().lower() if len(args) >= 2 else cfg["venue"]
            cur_cfg = load_runtime_config(self.config_path)
            res = test_venue_connection(vid, cur_cfg, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            self.out(f"[{'通过' if res.get('ok') else '失败'}] {vid.upper()}：{res.get('message')}", style="green" if res.get("ok") else "red")
            return 0 if res.get("ok") else 1

        if sub == "guide":
            vid = args[1].strip().lower() if len(args) >= 2 else cfg["venue"]
            return self._cmd_guide([vid], as_json)

        self.out("用法：`venue list` | `venue use <schwab|ibkr|binance|bybit|okx>` | `venue test [id]` | `venue guide [id]`")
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
                st = (pm.get("key_status") or {}).get("masked") or "未配置"
                rows.append([mark + pid, pm["default_model"] or "自定义", st, pm["label"]])
            self.out_table("八大 AI 模型网关预设", ["厂商 ID", "默认模型", "密钥状态", "名称"], rows)
            return 0

        if sub == "use" and len(args) >= 2:
            pid = args[1].strip().lower()
            if pid not in LLM_PROVIDER_PRESETS:
                self.out(f"未知厂商 `{pid}`，可选：{', '.join(LLM_PROVIDER_PRESETS)}", style="yellow")
                return 1
            apply_settings_update({"config": {"llm_provider": pid}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ AI 模型网关已切换为 `{pid}`。输入 `guide {pid}` 查看 API Key 获取指南。", style="green")
            return 0

        if sub == "model" and len(args) >= 2:
            apply_settings_update({"config": {"llm_model": args[1].strip()}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ 模型 ID 已更新为 `{args[1].strip()}`。", style="green")
            return 0

        if sub == "temp" and len(args) >= 2:
            return self._cmd_params(["set", "llm_temperature", args[1]], as_json)

        if sub in {"on", "off"}:
            apply_settings_update({"config": {"llm_enabled": sub == "on"}}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ AI 风险灯已{'启用' if sub == 'on' else '关闭（纯量化规则零费用运行）'}。", style="green")
            return 0

        if sub == "test":
            cur_cfg = load_runtime_config(self.config_path)
            res = test_llm_connection(cur_cfg, secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            self.out(f"[{'通过' if res.get('ok') else '失败'}] {res.get('message')}", style="green" if res.get("ok") else "red")
            return 0 if res.get("ok") else 1

        if sub == "guide":
            pid = args[1].strip().lower() if len(args) >= 2 else cfg["llm_provider"]
            return self._cmd_guide([pid], as_json)

        self.out("用法：`llm list|use <id>|model <m>|temp <0-1>|on|off|test|guide [id]`")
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
            rows = [[it["key"], "已加密" if it["configured"] else "未配置", it["masked"] or "-", it["source"] or "-"] for it in items]
            self.out_table("Windows DPAPI 本机加密密钥库（永不输出明文）", ["密钥键名", "状态", "脱敏掩码", "来源"], rows)
            return 0

        if sub == "set" and len(args) >= 2:
            key = args[1].strip()
            if key not in allowed:
                self.out(f"不允许的密钥键名 `{key}`，输入 `secret list` 查看白名单。", style="red")
                return 1
            if len(args) >= 3:
                val = args[2].strip()
            else:
                val = (
                    self.input_fn(f"请输入 {key}（将加密存入本机 DPAPI）：").strip()
                    if self._custom_io
                    else getpass.getpass(f"请输入 {key}（无回显，DPAPI 加密）：").strip()
                )
            if not val:
                self.out("输入为空，未修改。", style="yellow")
                return 1
            apply_settings_update({"secrets": {key: val}}, config_path=self.config_path, secrets_path=self.secrets_path)
            st = get_secret_masked(key, path=self.secrets_path)
            self.out(f"✓ 密钥 `{key}` 已加密落盘（掩码：{st['masked']}）。", style="green")
            return 0

        if sub in {"del", "rm", "delete"} and len(args) >= 2:
            key = args[1].strip()
            if key not in allowed:
                self.out(f"未知密钥键名 `{key}`。", style="yellow")
                return 1
            apply_settings_update({"clear_secrets": [key]}, config_path=self.config_path, secrets_path=self.secrets_path)
            self.out(f"✓ 已从本机 DPAPI 密钥库移除 `{key}`。", style="green")
            return 0

        self.out("用法：`secret list` | `secret set <key>` | `secret del <key>`")
        return 1

    def _cmd_guide(self, args: list[str], as_json: bool) -> int:
        target = args[0].strip().lower() if args else load_runtime_config(self.config_path).venue
        if target in VENUE_ONBOARDING_GUIDES:
            g = get_venue_guide(target)
            if as_json:
                self.out(json.dumps(g, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"官方入口  : {g['portal_label']}  ({g['portal_url']})",
                f"说明      : {g['summary']}",
                "",
                "【操作步骤】",
                *[f"  {i}. {step}" for i, step in enumerate(g["steps"], 1)],
                "",
                "【✅ 推荐勾选权限】",
                *[f"  + {p}" for p in g["permissions_allow"]],
                "",
                "【❌ 严禁勾选的危险权限】",
                *[f"  ! {p}" for p in g["permissions_deny"]],
                "",
                f"【注意事项】{g['tips']}",
            ]
            self.out_panel(g["title"], lines, border="blue")
            return 0

        if target in LLM_ONBOARDING_GUIDES:
            g = get_llm_guide(target)
            if as_json:
                self.out(json.dumps(g, ensure_ascii=False, indent=2))
                return 0
            lines = [
                f"官方入口 : {g['portal_label']}  ({g['portal_url'] or '自定义地址'})",
                f"费率参考 : {g['cost_hint']}",
                "",
                "【配置步骤】",
                *[f"  {i}. {step}" for i, step in enumerate(g["steps"], 1)],
            ]
            self.out_panel(f"AI 模型接入教程 · {target.upper()}", lines, border="cyan")
            return 0

        self.out(f"未找到 `{target}` 的引导教程。可选渠道：{', '.join(VENUE_ONBOARDING_GUIDES)}；可选模型：{', '.join(LLM_ONBOARDING_GUIDES)}")
        return 1

    def _cmd_start(self, args: list[str], _as_json: bool) -> int:
        if not args:
            self.out("用法：`start paper [--venue V] [--strategy S]` 或 `start dashboard [--port 8770]`")
            return 1
        target = args[0].lower()
        if target not in {"paper", "dashboard"}:
            self.out("仅支持在操作台托管启动 `paper`（模拟盘）或 `dashboard`（本机看板）；实盘必须经独立交互终端人工确认。", style="yellow")
            return 1
        old = self._managed_procs.get(target)
        if old is not None and old.poll() is None:
            self.out(f"{target} 已在运行中（PID {old.pid}），无需重复启动。", style="yellow")
            return 0
        cmd = [sys.executable, "-m", "prismquant", target, *args[1:]]
        proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._managed_procs[target] = proc
        self.out(f"✓ 已在后台拉起 `{target}`（PID {proc.pid}）。使用 `ps` 查看状态，`stop {target}` 停止。", style="green")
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
            self.out(f"✓ 已停止托管进程：{', '.join(stopped)}", style="green")
        else:
            self.out("当前没有需要停止的托管进程。", style="bright_black")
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
        self.out_table("操作台托管后台进程", ["服务名", "PID", "运行状态"], rows)
        return 0

    def _cmd_kill(self, args: list[str], _as_json: bool) -> int:
        reason = " ".join(args).strip() or "开发者 CLI 操作台手动触发紧急停止"
        p = enable_kill_switch(reason, path=self.kill_switch_path)
        self.out(f"! 已激活紧急停止开关 KILL_SWITCH ({p})，禁止一切新开仓。", style="bold red")
        return 0

    def _cmd_resume(self, _args: list[str], _as_json: bool) -> int:
        disable_kill_switch(self.kill_switch_path)
        self.out("✓ 已解除紧急停止开关（KILL_SWITCH）。", style="green")
        return 0

    def _cmd_backtest(self, args: list[str], _as_json: bool) -> int:
        mode = args[0].strip().lower() if args else "h35"
        if mode not in AUDIT_REGISTRY:
            self.out(f"未知回测编号 `{mode}`，支持示例：h35, h19, h20, h21, h15, h9, h7, h5（共 {len(AUDIT_REGISTRY)} 项）。", style="yellow")
            return 1
        self.out(f"正在只读重算登记回测 `{mode}`（不写试验台账、不触碰 holdout/）...", style="bright_black")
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
            "3 个月模拟盘验收结论",
            [
                f"是否通过 : {'【通过】' if res.get('pass') else '【未达标】'}",
                f"运行进度 : 日历 {res.get('calendar_days', 0)}/{res.get('min_calendar_days', 90)} 天 · 交易日 {res.get('trading_days', 0)}/{res.get('min_trading_days', 60)} 天",
                f"原因详情 : {'；'.join(res.get('reasons') or ['全部指标合格'])}",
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
            self.out("✓ 运行期配置已重置为出厂默认（DPAPI 密钥库保持不动）。", style="green")
            return 0
        cfg = load_runtime_config(self.config_path)
        self.out(json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2))
        return 0

    def _cmd_wizard(self, args: list[str], _as_json: bool) -> int:
        target = args[0].lower() if args else "all"
        if target in {"all", "venue"}:
            venues = list(VENUE_PRESETS.keys())
            self.out("\n--- 向导 1/2：配置证券或加密渠道 ---")
            for idx, vid in enumerate(venues, 1):
                self.out(f"  [{idx}] {vid} — {VENUE_PRESETS[vid]['label']}")
            raw_v = self.input_fn(f"选择渠道编号 [1-{len(venues)}，回车跳过]：").strip()
            if raw_v.isdigit() and 1 <= int(raw_v) <= len(venues):
                vid = venues[int(raw_v) - 1]
                self._cmd_guide([vid], False)
                patch_cfg: dict[str, Any] = {"venue": vid}
                sec_dict: dict[str, str] = {}
                if vid == "ibkr":
                    gw = self.input_fn("IBKR Client Portal 网关地址 [回车默认 https://127.0.0.1:5000/v1/api]：").strip()
                    if gw:
                        patch_cfg["ibkr_gateway_url"] = gw
                for sf in VENUE_PRESETS[vid].get("secret_fields") or []:
                    val = self.input_fn(f"输入 {sf['label']}（模拟盘加密现货可直接回车跳过）：").strip()
                    if val:
                        sec_dict[str(sf["key"])] = val
                apply_settings_update({"config": patch_cfg, "secrets": sec_dict}, config_path=self.config_path, secrets_path=self.secrets_path)
                self.out(f"✓ 渠道已保存为 {vid.upper()}。", style="green")

        if target in {"all", "llm"}:
            providers = list(LLM_PROVIDER_PRESETS.keys())
            self.out("\n--- 向导 2/2：配置 AI 模型网关 ---")
            for idx, pid in enumerate(providers, 1):
                self.out(f"  [{idx}] {pid} — {LLM_PROVIDER_PRESETS[pid]['label']}")
            raw_p = self.input_fn(f"选择 AI 厂商编号 [1-{len(providers)}，回车跳过]：").strip()
            if raw_p.isdigit() and 1 <= int(raw_p) <= len(providers):
                pid = providers[int(raw_p) - 1]
                self._cmd_guide([pid], False)
                preset = LLM_PROVIDER_PRESETS[pid]
                model = self.input_fn(f"模型名称 [回车默认 {preset['default_model'] or '自定义'}]：").strip() or preset["default_model"]
                sec_dict = {}
                if preset.get("secret_name"):
                    key_val = self.input_fn("输入 API Key（直接回车保持现有密钥不变）：").strip()
                    if key_val:
                        sec_dict[str(preset["secret_name"])] = key_val
                apply_settings_update(
                    {"config": {"llm_provider": pid, "llm_model": model}, "secrets": sec_dict},
                    config_path=self.config_path,
                    secrets_path=self.secrets_path,
                )
                self.out(f"✓ AI 网关已保存为 {pid} ({model})。", style="green")
        return 0

    # ---------------- 新手引导模式循环 ----------------
    def _beginner_step(self) -> bool:
        cfg = load_runtime_config(self.config_path)
        kill_on = is_kill_switch_active(self.kill_switch_path)
        self.out_panel(
            f"PrismQuant {VERSION_DISPLAY} · 新手引导模式（输入 dev 切回专业开发者终端）",
            [
                f"当前激活渠道 : {VENUE_PRESETS[cfg.venue]['label']}",
                f"当前 AI 网关 : {LLM_PROVIDER_PRESETS[cfg.llm_provider]['label']} ({cfg.resolved_llm_model()})",
                f"当前运行策略 : {cfg.strategy_mode} · 急停开关={'已激活' if kill_on else '正常'}",
                "------------------------------------------------------",
                "  [1] 券商 / 加密交易所接入引导与配置（含保姆级教程）",
                "  [2] AI 模型网关配置（DeepSeek / OpenAI / Ollama 等）",
                "  [3] 查看实时账户与持仓状态",
                "  [4] 测试当前渠道与 AI 连通性（$0 只读）",
                "  [5] 切换紧急停止开关（KILL_SWITCH）",
                "  [dev] 切换到【专业开发者量化命令台】",
                "  [0] 退出",
            ],
        )
        try:
            ans = self.input_fn("新手向导选择 [0-5 / dev]：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            return False
        if ans in {"0", "q", "exit", "quit"}:
            return False
        if ans in {"dev", "mode dev"}:
            self._cmd_mode(["dev"], False)
            return True
        if ans == "1":
            self._cmd_wizard(["venue"], False)
        elif ans == "2":
            self._cmd_wizard(["llm"], False)
        elif ans == "3":
            self._cmd_status([], False)
            self._cmd_positions([], False)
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

    # ---------------- Prompt-Toolkit 自动补全构建 ----------------
    def _build_completer(self):
        if not _HAS_PT:
            return None
        param_map = {k: None for k in DEVELOPER_PARAM_SPECS}
        strat_map = {s: None for s in strategy_choices()}
        venue_map = {v: None for v in VENUE_PRESETS}
        llm_map = {p: None for p in LLM_PROVIDER_PRESETS}
        sec_map = {k: None for k in _allowed_secret_keys()}
        return _NestedCompleter.from_nested_dict({
            "help": None,
            "mode": {"dev": None, "beginner": None},
            "status": {"--json": None},
            "watch": None,
            "positions": {"--json": None},
            "orders": {"--json": None},
            "fills": None,
            "quote": None,
            "signals": {"--json": None},
            "manifold": {"--json": None},
            "risk": {"--json": None},
            "logs": {"--type": {"loop": None, "order": None, "fill": None, "llm": None, "signal": None, "error": None}},
            "strategy": {"list": None, "info": strat_map, "use": strat_map},
            "params": {"show": {"llm": None, "strategy": None, "risk": None}, "set": param_map, "reset": param_map},
            "universe": {"list": None, "add": None, "rm": None, "reset": None},
            "venue": {"list": None, "use": venue_map, "test": venue_map, "guide": venue_map},
            "llm": {"list": None, "use": llm_map, "model": None, "temp": None, "on": None, "off": None, "test": None, "guide": llm_map},
            "secret": {"list": None, "set": sec_map, "del": sec_map},
            "guide": {**venue_map, **llm_map},
            "wizard": {"venue": None, "llm": None},
            "start": {"paper": None, "dashboard": None},
            "stop": {"paper": None, "dashboard": None, "all": None},
            "ps": None,
            "backtest": {k: None for k in list(AUDIT_REGISTRY.keys())[:15]},
            "validate": None,
            "evolve": None,
            "health": None,
            "kill": None,
            "resume": None,
            "config": {"show": None, "reset": None},
            "clear": None,
            "exit": None,
        })

    # ---------------- 主交互事件循环 ----------------
    def run_interactive(self) -> int:
        self.out_panel(
            f"PrismQuant (棱镜量化) {VERSION_DISPLAY} · Developer Quant Terminal",
            [
                "专业开发者量化交互终端（支持 Tab 补全 / 历史记录 / watch 实时监控 / 策略库与 21 项参数热调）",
                "常用指令：`help` 查全部命令 · `status` 查全局 · `watch` 实时大屏 · `params show` 调参 · `guide binance` 看券商教程",
                "提示：输入 `mode beginner` 可随时切换至新手引导模式，输入 `exit` 退出。",
            ],
        )

        session = None
        if _HAS_PT and not self._custom_io and sys.stdin.isatty():
            hist_path = RUNTIME / "cli_history.txt"
            hist_path.parent.mkdir(parents=True, exist_ok=True)
            pt_style = _PTStyle.from_dict({
                "prompt.brand": "bold #e2e8f0",
                "prompt.ctx": "#94a3b8",
                "prompt.arrow": "bold #3b82f6",
                "bottom-toolbar": "bg:#111827 #94a3b8",
            })
            session = _PromptSession(
                history=_FileHistory(str(hist_path)),
                completer=self._build_completer(),
                style=pt_style,
            )

        while not self._should_exit:
            if self.ui_mode == "beginner":
                if not self._beginner_step():
                    break
                continue

            cfg = load_runtime_config(self.config_path)
            kill_flag = " KILL!" if is_kill_switch_active(self.kill_switch_path) else ""
            plain_prompt = f"prismquant [{cfg.venue}·{cfg.strategy_mode}{kill_flag}]> "
            try:
                if session is not None:
                    def _toolbar():
                        c = load_runtime_config(self.config_path)
                        k = "KILL ACTIVE" if is_kill_switch_active(self.kill_switch_path) else "ARMED"
                        return f" PrismQuant {VERSION_DISPLAY} | Track: {c.market_track} | Venue: {c.venue.upper()} | Strategy: {c.strategy_mode} | LLM: {c.llm_provider} | {k} | Tab 补全 | Ctrl+D 退出 "

                    line = session.prompt(
                        [
                            ("class:prompt.brand", "prismquant "),
                            ("class:prompt.ctx", f"[{cfg.venue}·{cfg.strategy_mode}{kill_flag}]"),
                            ("class:prompt.arrow", "> "),
                        ],
                        bottom_toolbar=_toolbar,
                    )
                else:
                    line = self.input_fn(plain_prompt)
            except KeyboardInterrupt:
                self.out("^C（输入 `exit` 退出操作台）", style="bright_black")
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
) -> int:
    """运行 PrismQuant 专业开发者量化终端（支持单次命令执行与新手/开发者双模）。"""
    console = QuantDeveloperConsole(
        config_path=config_path,
        secrets_path=secrets_path,
        kill_switch_path=kill_switch_path,
        input_fn=input_fn,
        print_fn=print_fn,
        initial_mode="beginner" if simple_mode else None,
    )
    if exec_command is not None and str(exec_command).strip():
        return console.execute_line(exec_command)
    return console.run_interactive()
