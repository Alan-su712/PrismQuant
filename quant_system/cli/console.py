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
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

import quant_system.engine.runner as _runner
import quant_system.runtime_config as _rt_cfg
from quant_system.cli.config_cmds import ConfigAndControlCommandsMixin
from quant_system.cli.i18n import (
    SUPPORTED_CLI_LANGS,
    normalize_cli_lang,
    render_prism_logo_ascii,
    render_prism_logo_markup,
    tr,
)
from quant_system.cli.telemetry_cmds import TelemetryCommandsMixin
from quant_system.paths import LOGS_DIR, PAPER_LEDGER_PATH, RUNTIME, STATUS_PATH
from quant_system.runtime_config import (
    DEVELOPER_PARAM_SPECS,
    LLM_PROVIDER_PRESETS,
    VENUE_PRESETS,
    UserRuntimeConfig,
)
from quant_system.settings_service import (
    OFFICIAL_LLM_HOSTS,
    OFFICIAL_VENUE_HOSTS,
    VERSION_DISPLAY,
    _allowed_secret_keys,
    _extract_url_hostname,
    _is_port_listening,
    _parse_typed_param,
    _read_json_safe,
    _validate_endpoint_exfiltration_guard,
    apply_settings_update,
    build_settings_snapshot,
    build_strategy_catalog,
    downgrade_to_paper_atomic,
)
from quant_system.strategy.registry import AUDIT_REGISTRY, strategy_choices

try:
    from rich.console import Console as _RichConsole
    from rich.panel import Panel as _RichPanel
    from rich.rule import Rule as _RichRule
    from rich.table import Table as _RichTable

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


class QuantDeveloperConsole(TelemetryCommandsMixin, ConfigAndControlCommandsMixin):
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
        self.config_path = Path(config_path or _rt_cfg.DEFAULT_RUNTIME_CONFIG_PATH)
        self.secrets_path = secrets_path
        self.kill_switch_path = Path(kill_switch_path or _runner.KILL_SWITCH_PATH)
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

        cfg = _rt_cfg.load_runtime_config(self.config_path)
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
            else self._t("LLM Filter OFF (Rules Only)", "LLM大模型过滤已关闭（纯规则）")
        )
        ws_path = str(Path.cwd()).replace("\\", "/")
        kill_on = bool(data["kill_switch"])
        snap = build_settings_snapshot(config_path=self.config_path, secrets_path=self.secrets_path)
        llm_meta = (snap.get("llm_presets") or {}).get(cfg["llm_provider"], {})
        llm_key_ok = (not llm_meta.get("requires_key", True)) or bool((llm_meta.get("key_status") or {}).get("configured"))
        cta_prof = str((cfg.get("strategy_overrides") or {}).get("cta_profile") or "balanced")
        try:
            from quant_system.dashboard.auth import DashboardAuthManager

            rt_cfg_obj = _rt_cfg.load_runtime_config(self.config_path)
            _st_p, _lg_p, ld_p, _gen = self._runtime_paths(rt_cfg_obj)
            auth_on = DashboardAuthManager(ld_p.parent / "dashboard_auth.json").is_enabled()
        except Exception:
            auth_on = False
        auth_tag = "[#f59e0b]ADMIN-LOCKED[/]" if auth_on else "[dim]LOCAL-OPEN[/]"

        if self.console is not None and _HAS_RICH:
            logo_rows = (
                render_prism_logo_markup()
                if self._console_supports_unicode()
                else [f"[bold #60a5fa]{ln}[/]" for ln in render_prism_logo_ascii()]
            )
            eq_color = "#10b981" if ret_pct >= 0 else "#f43f5e"
            arm_badge = "[bold #f43f5e]KILL ACTIVE[/]" if kill_on else "[#10b981]ARMED[/]"
            info_rows = [
                f"[bold #60a5fa]PrismQuant · Lumen OS CLI[/]  [bold #cbd5e1]{VERSION_DISPLAY}[/]  [dim]· {self.lang}[/]",
                f"[#e2e8f0]{cfg['venue'].upper()}[/] [dim]({track_lbl}) ·[/] [#cbd5e1]{cfg['strategy_mode']}[/] [dim]· CTA:{cta_prof}[/]",
                f"[#cbd5e1]{llm_line}[/] [dim]· MCP 13 Clients[/]",
                f"[dim]{ws_path}[/]",
                f"[{eq_color}]${eq:,.2f}[/] [dim]({ret_pct:+.2f}%) · Paper {prog['calendar_days']}/{prog['min_calendar_days']}d ·[/] {arm_badge} [dim]·[/] {auth_tag}",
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
            self.print_fn(f"LLM: {llm_line} | Equity: ${eq:,.2f} ({ret_pct:+.2f}%)")
            self.print_fn(f"Workspace: {ws_path}")

        if kill_on:
            self.out_callout(
                self._t("KILL_SWITCH ACTIVE", "紧急停止开关已激活"),
                [self._t("All new entries & automated orders are halted. Type `resume` to restore trading.", "已拦截所有新开仓与自动委托。输入 `resume` 解除急停状态。")],
                accent="#f43f5e",
            )
        elif cfg["llm_enabled"] and not llm_key_ok:
            sec_k = llm_meta.get("secret_name") or f"{cfg['llm_provider']}_api_key"
            self.out_callout(
                self._t("API Key Not Configured", "LLM大模型密钥未配置"),
                [self._t(f"Active provider `{cfg['llm_provider']}` has no stored key. Run `guide {cfg['llm_provider']}` or `secret set {sec_k}`.", f"当前厂商 `{cfg['llm_provider']}` 尚未录入密钥，请输入 `guide {cfg['llm_provider']}` 或 `secret set {sec_k}`。")],
                accent="#f59e0b",
            )
        else:
            self.out_callout(
                self._t("Lumen OS Developer Quant Cockpit Ready", "Lumen OS 开发者量化终端已就绪"),
                [self._t("`risk` 6-layer guard · `cta` presets · `scheduler` EDFS · `survival` · `perp drift|carry|pit` · `predict arb|deribit|gates` · `agent` 13-MCP", "`risk` 六层风控 · `cta` 策略配方 · `scheduler` EDFS 门神 · `survival` 生存纪律 · `perp drift|carry|pit` · `predict arb|deribit|gates` · `agent` 13 端 MCP")],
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
            "book": self._cmd_book,
            "ob": self._cmd_book,
            "signals": self._cmd_signals,
            "sig": self._cmd_signals,
            "risk": self._cmd_risk,
            "rc": self._cmd_risk,
            "radar": self._cmd_radar,
            "partition": self._cmd_partition,
            "perp": self._cmd_perp,
            "predict": self._cmd_predict,
            "watchlist": self._cmd_watchlist,
            "h19": self._cmd_watchlist,
            "logs": self._cmd_logs,
            "strategy": self._cmd_strategy,
            "strat": self._cmd_strategy,
            "cta": self._cmd_cta,
            "lab": self._cmd_lab,
            "params": self._cmd_params,
            "param": self._cmd_params,
            "universe": self._cmd_universe,
            "venue": self._cmd_venue,
            "llm": self._cmd_llm,
            "agent": self._cmd_agent,
            "mcp": self._cmd_agent,
            "auth": self._cmd_auth,
            "secret": self._cmd_secret,
            "guide": self._cmd_guide,
            "commands": self._cmd_commands,
            "manual": self._cmd_commands,
            "tutorial": self._cmd_tutorial,
            "academy": self._cmd_academy,
            "quant-guide": self._cmd_academy,
            "live-manual": self._cmd_live_manual,
            "schwab": self._cmd_schwab,
            "connect": self._cmd_schwab,
            "wizard": self._cmd_wizard,
            "onboard": self._cmd_wizard,
            "start": self._cmd_start,
            "stop": self._cmd_stop,
            "ps": self._cmd_ps,
            "open": self._cmd_open,
            "kill": self._cmd_kill,
            "resume": self._cmd_resume,
            "backtest": self._cmd_backtest,
            "fast-backtest": self._cmd_fast_backtest,
            "fb": self._cmd_fast_backtest,
            "scheduler": self._cmd_scheduler,
            "edfs": self._cmd_scheduler,
            "survival": self._cmd_survival,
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

    # ---------------- Core shell commands ----------------
    def _cmd_lab(self, args: list[str], as_json: bool) -> int:
        from quant_system.research_os.lab_reports import GROUPS, STATES, load_report

        if len(args) > 3 or (args and args[0] not in GROUPS):
            self.print_fn("用法  lab [us|crypto|prediction [研究编号 [情景编号]]] [--json]")
            return 1
        result = {}
        for group in ([args[0]] if args else GROUPS):
            try:
                report = load_report(group)
                studies = report["studies"]
                for level, key in enumerate(args[1:]):
                    items = studies if level == 0 else studies[0]["cases"]
                    if not key.isascii() or not key.isdecimal() or not 1 <= int(key) <= len(items):
                        raise ValueError
                    items[:] = [items[int(key)-1]]
            except (OSError, ValueError, ArithmeticError, RecursionError):
                result[group] = None
                if not as_json:
                    self.print_fn(f"{GROUPS[group]} · 报告缺失、核验失败或编号无效")
                continue
            result[group] = report
            if as_json:
                continue
            self.print_fn(f"{GROUPS[group]} · {report['as_of_utc']} · 只读")
            for i, study in enumerate(studies, 1):
                self.print_fn(f"{args[1] if len(args)>1 else i}. {study['name']} · {STATES[study['status']]}  {study['finding']}")
                if len(args) < 2:
                    continue
                self.print_fn(study["limit"] + "  " + study["source"])
                for j, case in enumerate(study["cases"], 1):
                    self.print_fn(f"  {args[2] if len(args)>2 else j}. {case['name']} · {case['period']}")
                    if len(args) == 3:
                        self.print_fn(case["note"])
                        self.print_fn("指标 | " + " | ".join(case["columns"]))
                        for row in case["rows"]:
                            values = ["—" if x is None else f"{x:,.{row['digits']}f}" for x in row["values"]]
                            self.print_fn(f"{row['label']}（{row['unit']}） | " + " | ".join(values))
        if as_json:
            self.print_fn(json.dumps(result, ensure_ascii=False, allow_nan=False))
        return int(None in result.values())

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
            "  risk [all|tradfi|crypto] · cta preset balanced · book NVDA · fast-backtest SPY · agent list · auth status · academy 1 · wizard",
        ]
        self.out_callout(self._t("Keyboard Shortcuts & Quick Actions", "快捷键与高频指令速查"), lines, accent="#60a5fa")
        return 0

    def _cmd_help(self, args: list[str], _as_json: bool) -> int:
        rows = [
            ["三组研究报告", "lab [us|crypto|prediction [研究编号 [情景编号]]] [--json]"],
            [self._t("Monitor & Control", "监控与进程"), "status [--json] | doctor [--json] | watch [sec] | ps | start paper|dashboard | stop [name] | open | logs [N] [--type T]"],
            [self._t("Market & Risk Center", "盘口与六层风控"), "book <SYM> [tradfi|crypto] | quote <SYM...> | positions | orders | fills [N] | signals | risk [all|tradfi|crypto|tail] | radar [--refresh]"],
            [self._t("Omni Partitions", "三域分区分控"), "partition [us_equity|crypto_omni|prediction] | perp status|scan|alpha-x|drift|carry|pit|audit | predict scan|arb|deribit|gates|ledger | watchlist [N]"],
            [self._t("CTA & Strategy Tuning", "CTA 策略与调参"), "cta [show|preset conservative|balanced|aggressive|set <k> <v>] | strategy list|info|use | params show|diff|set|reset | universe"],
            [self._t("Research & EDFS Guard", "研究、EDFS 与生存纪律"), "scheduler status|tick|reset | survival [observe <d>|clear] | fast-backtest [SYM] | backtest | validate | evolve | kill | resume"],
            [self._t("Venues, LLM & 13-MCP", "渠道、LLM大模型与 13 端 Agent"), "venue list|use|test|guide | schwab auth|status | llm list|use|model|test | agent list|init <client|all>"],
            [self._t("Auth, Vault & Setup", "账户、金库与向导"), "auth status|enable|disable | secret list|set|del | wizard [mode|auth|venue|llm|cta] | config show|reset"],
            [self._t("Academy & Session", "科普手册与会话"), "academy [1-6|all] | tutorial | commands | live-manual | lang en|zh-CN|zh-TW|ja|ko|de|fr|es | mode pro|beginner | ? | banner | exit"],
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
            opts_en = " | ".join(f"`lang {lg}`" for lg in SUPPORTED_CLI_LANGS)
            self.out(
                self._t(
                    f"Current CLI language: `{self.lang}` (options: {opts_en})",
                    f"当前 CLI 语言：`{self.lang}`（可选：{' | '.join(SUPPORTED_CLI_LANGS)}）",
                )
            )
            return 0
        raw_target = args[0].strip()
        target = normalize_cli_lang(raw_target, default="")
        if target not in SUPPORTED_CLI_LANGS:
            opts_list = ", ".join(f"`lang {lg}`" for lg in SUPPORTED_CLI_LANGS)
            self.out(
                self._t(
                    f"Unsupported language `{raw_target}`. Use {opts_list}.",
                    f"不支持的语言 `{raw_target}`，可选语言：{' / '.join(SUPPORTED_CLI_LANGS)}。",
                ),
                style="yellow",
            )
            return 1
        self.lang = target
        apply_settings_update({"config": {"cli_language": target}}, config_path=self.config_path, secrets_path=self.secrets_path)
        self.out(self._t(f"✓ CLI language switched to `{target}` (persisted).", f"✓ CLI 语言已切换为 `{target}`（已持久化保存）。"), style="green")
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

    # ---------------- Dynamic Prompt-Toolkit Autocomplete ----------------
    def _build_completer(self):
        if not _HAS_PT:
            return None
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        active_models = list((LLM_PROVIDER_PRESETS.get(cfg.llm_provider) or {}).get("recommended_models") or [])
        model_map = {m: None for m in active_models} if active_models else None
        param_map = {k: None for k in DEVELOPER_PARAM_SPECS}
        strat_map = {s: None for s in strategy_choices()}
        venue_map = {v: None for v in VENUE_PRESETS}
        llm_map = {p: None for p in LLM_PROVIDER_PRESETS}
        sec_map = {k: None for k in _allowed_secret_keys()}
        return _NestedCompleter.from_nested_dict({
            "help": None, "?": None, "shortcuts": None,
            "lang": {lg: None for lg in SUPPORTED_CLI_LANGS},
            "mode": {"pro": None, "beginner": None, "dev": None},
            "status": {"--json": None}, "doctor": {"--json": None}, "watch": None,
            "positions": {"--json": None}, "orders": {"--json": None}, "fills": None, "quote": None,
            "book": {"NVDA": {"tradfi": None}, "SPY": {"tradfi": None}, "BTCUSDT": {"crypto": None}, "ETHUSDT": {"crypto": None}},
            "signals": {"--json": None},
            "risk": {"all": None, "tradfi": None, "crypto": None, "tail": None, "--json": None},
            "radar": {"--refresh": None, "--json": None}, "watchlist": {"--json": None},
            "logs": {"--type": {"loop": None, "order": None, "fill": None, "llm": None, "signal": None, "error": None}},
            "strategy": {"list": None, "info": strat_map, "use": strat_map, "import": None, "template": None, "reload": None, "remove": strat_map},
            "cta": {"show": {"--json": None}, "preset": {"conservative": None, "balanced": None, "aggressive": None}, "set": {"cta_lookback_days": None, "cta_target_vol_pct": None, "cta_rebalance_bars": None, "cta_turnover_buffer": None, "cta_corr_cluster_damping": None}},
            "params": {"show": {"llm": None, "strategy": None, "risk": None}, "diff": {"--json": None}, "set": param_map, "reset": param_map},
            "universe": {"list": None, "add": None, "rm": None, "reset": None, "dynamic": {"on": None, "off": None, "status": None, "refresh": None}},
            "venue": {"list": None, "use": venue_map, "test": venue_map, "guide": venue_map},
            "llm": {"list": None, "use": llm_map, "model": model_map, "models": None, "temp": None, "on": None, "off": None, "test": None, "guide": llm_map},
            "agent": {"list": {"--json": None}, "status": {"--json": None}, "init": {"all": None, "antigravity": None, "claude-code": None, "cursor": None, "codex": None, "opencode": None, "openclaw": None, "hermes": None, "pi": None, "deepseek-harness": None, "zcode": None, "workbuddy": None, "qoder": None, "kimi-code": None}},
            "auth": {"status": {"--json": None}, "enable": None, "disable": None, "factory-reset": None},
            "secret": {"list": None, "set": sec_map, "del": sec_map},
            "guide": {**venue_map, **llm_map},
            "commands": {"--json": None}, "manual": {"--json": None}, "tutorial": {"--json": None},
            "academy": {"1": None, "2": None, "3": None, "4": None, "5": None, "6": None, "all": None, "--json": None},
            "live-manual": {"--json": None}, "schwab": {"auth": None, "status": {"--json": None}}, "connect": None,
            "wizard": {"mode": None, "auth": None, "venue": None, "llm": None, "cta": None},
            "start": {"paper": None, "dashboard": None}, "stop": {"paper": None, "dashboard": None, "all": None},
            "ps": None, "open": None,
            "backtest": {k: None for k in list(AUDIT_REGISTRY.keys())[:15]},
            "fast-backtest": {"SPY": None, "NVDA": None, "QQQ": None, "BTCUSDT": None, "--json": None},
            "perp": {"status": {"--json": None}, "scan": {"crypto_major": None, "tradfi_perps": None, "binance_alpha": None}, "alpha-x": None, "drift": {"--refresh": None}, "carry": None, "pit": None, "audit": None, "paper": None},
            "predict": {"scan": {"--llm": None}, "arb": {"--refresh": None}, "deribit": {"--refresh": None}, "gates": None, "ledger": None},
            "scheduler": {"status": {"--json": None}, "tick": {"--dry-run": None}, "reset": None},
            "survival": {"status": {"--json": None}, "observe": {"14": None, "30": None}, "clear": None},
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

            class _RedactingFileHistory(_FileHistory):
                """禁止将包含密码、恢复密钥或 API 私钥的命令写入明文历史文件。"""

                _SENSITIVE_PREFIXES = ("resume ", "secret ", "vault ", "live ", "wizard")

                def append_string(self, string: str) -> None:
                    norm = str(string or "").strip().lower()
                    if any(norm == p.strip() or norm.startswith(p) for p in self._SENSITIVE_PREFIXES):
                        return
                    super().append_string(string)

            session = _PromptSession(
                history=_RedactingFileHistory(str(hist_path)),
                completer=_DynamicCompleter(self._build_completer),
                style=pt_style,
                key_bindings=kb,
            )

        while not self._should_exit:
            if self.ui_mode == "beginner":
                if not self._beginner_step():
                    break
                continue

            cfg = _rt_cfg.load_runtime_config(self.config_path)
            kill_on = _runner.is_kill_switch_active(self.kill_switch_path)
            kill_flag = " KILL!" if kill_on else ""
            plain_prompt = f"prismquant [{cfg.venue}·{cfg.strategy_mode}{kill_flag}]> "
            try:
                if session is not None:
                    if self.console is not None and _HAS_RICH:
                        self.console.print(_RichRule(style="#1e293b"))

                    def _toolbar():
                        c = _rt_cfg.load_runtime_config(self.config_path)
                        k = "KILL" if _runner.is_kill_switch_active(self.kill_switch_path) else "ARMED"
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


__all__ = [
    "ConfigAndControlCommandsMixin",
    "OFFICIAL_LLM_HOSTS",
    "OFFICIAL_VENUE_HOSTS",
    "QuantDeveloperConsole",
    "TelemetryCommandsMixin",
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
    "run_cli_console",
]
