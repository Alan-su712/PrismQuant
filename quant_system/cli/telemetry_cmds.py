"""PrismQuant CLI 开发者操作台：只读遥测、实时大屏、实验室、风控雷达与多市场扫盘命令 Mixin。"""

from __future__ import annotations

import json
import math
import time
from datetime import datetime, timezone
from typing import Any

import quant_system.engine.paper_validation as _paper_val
import quant_system.engine.runner as _runner
import quant_system.runtime_config as _rt_cfg
import quant_system.venues.factory as _venue_factory
from quant_system.engine.journal import Journal
from quant_system.paths import H19_WATCHLIST_PATH, RUNTIME
from quant_system.settings_service import (
    VERSION_DISPLAY,
    _is_port_listening,
    _read_json_safe,
    build_settings_snapshot,
)
from quant_system.symbol_names import cn_name

try:
    from rich.console import Group as _RichGroup
    from rich.live import Live as _RichLive
    from rich.panel import Panel as _RichPanel
    from rich.rule import Rule as _RichRule
    from rich.table import Table as _RichTable

    _HAS_RICH = True
except Exception:  # noqa: BLE001
    _HAS_RICH = False


def _perp_paper(cfg, stopped: bool) -> dict[str, Any]:
    """只读合约模拟账本。缺少归属证明时不展示配置本金。"""
    from quant_system.paths import crypto_alpha_state_path

    result = {"venue": cfg.venue, "available": False}
    if cfg.execution_mode != "paper" or not _rt_cfg.is_crypto_venue(cfg.venue):
        return result
    state = _read_json_safe(crypto_alpha_state_path(cfg.venue))

    def number(v):
        return type(v) in (float, int) and math.isfinite(v)

    if (state.get("venue") != cfg.venue or state.get("execution_mode") != "paper"
            or not number(state.get("equity_usd"))):
        return result
    positions = state.get("positions")
    trades = state.get("closed_trades")
    if not isinstance(positions, (dict, list)) or not isinstance(trades, list):
        return result
    carry = state.get("strategy_mode") == "meta_carry_4h"
    verified = [r["pnl_usd"] for r in trades if isinstance(r, dict) and number(r.get("pnl_usd"))
                and (not carry or r.get("funding_complete") is True)]
    meta = state.get("meta_carry_meta") or {}
    summary = state.get("meta_carry_summary") or {}
    if carry and isinstance(summary, dict) and summary.get("paper_policy") == "meta_carry_4h_v4":
        result["paper_policy"] = summary["paper_policy"]
        result["auto_leverage_cap"] = summary.get("auto_leverage_cap")
        result["sizing_mode"] = summary.get("sizing_mode")
    health = "unknown"
    if stopped or state.get("kill_switch") is True:
        health = "stopped"
    elif carry and isinstance(meta, dict) and isinstance(summary, dict):
        try:
            scan = _paper_val.evidence_time(meta.get("updated_utc"))
            written = _paper_val.evidence_time(state.get("updated_utc"))
            now = datetime.now(timezone.utc)
            if meta.get("interval") != "4h" or not scan <= written <= now:
                health = "invalid_time"
            elif summary.get("ok") is False or summary.get("error") or meta.get("error"):
                health = "failed"
            elif summary.get("ok") is True:
                health = "stale" if (now - scan).total_seconds() > 300 else "ok"
                result["calculated_utc"] = scan.isoformat()
        except (TypeError, ValueError, OverflowError):
            health = "invalid_time"
    count = summary.get("symbols_evaluated") if isinstance(summary, dict) else None
    empty = (health == "ok" and not positions and type(count) is int and count > 0
             and all(type(summary.get(k)) is int and summary[k] == 0 for k in ("target_count", "pending_count")))
    last = trades[-1] if trades and isinstance(trades[-1], dict) else {}
    amount, partial = last.get("exit_notional_usd"), last.get("partial_exit_notional_usd", 0)
    if number(amount) and number(partial) and amount > partial >= 0:
        result["last_exit"] = {k: last.get(k) for k in ("symbol", "side", "closed_utc", "exit_price")}
        result["last_exit"]["amount_usd"] = round(amount - partial, 4)
    cash = state.get("available_balance_usd")
    return dict(result, available=True, health=health, equity_usd=state["equity_usd"],
                available_balance_usd=cash if number(cash) else None, updated_utc=state.get("updated_utc"),
                positions=len(positions), closed=len(trades), verified=len(verified),
                win_rate_pct=round(100 * sum(v > 0 for v in verified) / len(verified), 1) if verified else None,
                empty_reason="no_target" if empty else None, evaluated=count if empty else None)


class TelemetryCommandsMixin:
    """只读状态快照、TUI 实时监控、盘口账本、V4.5/V5 实验室、风控雷达与衍生品/预测市场遥测指令。"""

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

    def _perp_lines(self, snap):
        if not snap["available"]:
            return [self._t("No matching paper ledger", "暂无匹配的合约模拟账本")]
        state = {"ok": "最近计算", "failed": "计算失败", "stale": "计算滞后", "invalid_time": "时间待核",
                 "stopped": "已紧急停止", "unknown": "计算待核"}[snap["health"]]
        rate = snap["win_rate_pct"]
        rate_text = f"{rate:.1f}%" if rate is not None else "—"
        cash = snap["available_balance_usd"]
        balance = f"${cash:,.2f}" if cash is not None else "—"
        equity = f"${snap['equity_usd']:,.2f}"
        lines = [
            f"{snap['venue'].upper()} " + self._t(
                f"Perpetual paper  Equity {equity}  Available {balance}  Positions {snap['positions']}",
                f"永续模拟  净值 {equity}  可用 {balance}  持仓 {snap['positions']}"),
            self._t(snap["health"], state) + " " + snap.get("calculated_utc", ""),
            self._t("Ledger update", "账本更新") + " " + (snap["updated_utc"] or "—"),
            self._t(f"Closed {snap['closed']}  Verified {snap['verified']}  Win rate {rate_text}",
                    f"已平 {snap['closed']} 笔  已核 {snap['verified']} 笔  胜率 {rate_text}"),
        ]
        if snap.get("paper_policy"):
            cap = snap["auto_leverage_cap"]
            mode = self._t(f"Auto ≤{cap}×", f"自适应 ≤{cap}×") if cap else self._t("Fixed", "固定倍数")
            sizing = (self._t("Risk sizing", "按风险定仓") if snap["sizing_mode"] == "risk_budget"
                      else self._t("Target weights", "按目标权重定仓"))
            lines.append(self._t("4h paper v4", "四小时模拟第四版") + f"  {mode}  {sizing}")
        if snap["empty_reason"]:
            lines.append(self._t(f"None of {snap['evaluated']} qualified for entry",
                                 f"本轮检查 {snap['evaluated']} 个标的，均未达到开仓门槛"))
        if last := snap.get("last_exit"):
            side = {"LONG": "平多", "SHORT": "平空"}.get(last["side"], "平仓")
            lines.append(self._t(f"Last exit {last['side']}", f"最近{side}") +
                         f"  {last['symbol']}  ${last['amount_usd']:,.2f}  {last['closed_utc'] or '—'}")
        return lines

    def _collect_status_data(self) -> dict[str, Any]:
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        st_p, lg_p, ld_p, gen_p = self._runtime_paths(cfg)
        st = _read_json_safe(st_p)
        lg = _read_json_safe(lg_p)
        gen = _read_json_safe(gen_p)
        prog = _paper_val.paper_progress(logs_dir=ld_p, ledger_path=lg_p, venue=cfg.venue, strategy_mode=cfg.strategy_mode)
        kill_on = _runner.is_kill_switch_active(self.kill_switch_path)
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
            "perp_paper": _perp_paper(cfg, kill_on) if cfg.market_track == "crypto_spot" else None,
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
            self._t("No spot ledger", "现货暂无账本") if data["perp_paper"] and not st and not lg else self._t(
                f"Account Equity : Equity=${float(eq):,.2f} · Cash=${float(cash):,.2f} · Positions={pos_cnt} · Orders={ord_cnt}",
                f"账户权益    : Equity=${float(eq):,.2f} · Cash=${float(cash):,.2f} · 持仓={pos_cnt} · 挂单={ord_cnt}",
            ),
            self._t(
                f"LLM Gateway    : {llm_state} · {cfg['llm_provider']} ({cfg['llm_model'] or 'default'}) · T={cfg['llm_temperature']} · MaxTok={cfg['llm_max_tokens']}",
                f"LLM大模型网关 : {llm_state} · {cfg['llm_provider']} ({cfg['llm_model'] or 'default'}) · T={cfg['llm_temperature']} · MaxTok={cfg['llm_max_tokens']}",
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
        if data["perp_paper"] is not None:
            lines.extend(self._perp_lines(data["perp_paper"]))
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
        st_p, lg_p, _ld_p, _gen_p = self._runtime_paths(_rt_cfg.load_runtime_config(self.config_path))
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

    def _signal_rows(self, status: dict, config: dict):
        """只展示这次快照中有证据的风险灯。交易用的默认放行值不能当成评估结果。"""
        signals = status.get("signals") or {}
        report = status.get("llm")
        lights = {}
        # 部分批次可能混入上次的灯，旧快照没有每只股票单独的时间。
        if (isinstance(report, dict) and report.get("fresh") is True and not report.get("last_error")
                and config.get("llm_enabled") is True and isinstance(report.get("lights"), dict)):
            try:
                start = datetime.fromisoformat(report["last_refresh_at"])
                end = datetime.fromisoformat(status["updated_at"])
                now = datetime.now(timezone.utc)
                minutes = config["llm_max_age_minutes"]
                if (type(minutes) is int and start <= end <= now
                        and (now - start).total_seconds() <= 60 * minutes):
                    lights = report["lights"]
            except (KeyError, ValueError, TypeError):
                pass
        labels = {"red": self._t("Red", "红灯"), "yellow": self._t("Yellow", "黄灯"), "green": self._t("Green", "绿灯")}
        rows = []
        for sym, info in signals.items():
            if sym.startswith("_") or not isinstance(info, dict):
                continue
            score = info.get("score")
            if type(score) not in (int, float) or not math.isfinite(score):
                score = None
            item = lights.get(sym)
            light = str(item.get("light", "")).lower() if isinstance(item, dict) else ""
            if light == "green" and "llm_light" in info and info["llm_light"] != "green":
                light = ""
            rows.append((sym, info, score, labels.get(light, "—"), light if light in labels else ""))
        pause = signals.get("_swing")
        return rows, str(pause.get("reason") or "") if isinstance(pause, dict) else ""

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

            # 风险灯取自状态快照。暂停原因单列，缺分排在真实零分后面。
            sig_items, pause = self._signal_rows(st, cfg)
            sig_items.sort(key=lambda row: row[2] if row[2] is not None else -math.inf, reverse=True)
            from rich.columns import Columns
            from rich.markup import escape
            sig_chips = []
            for sym, _, score, label, color in sig_items[:6]:
                value = f"{score:.1f}" if score is not None else "—"
                dot = f"[{color}]●[/]" if color else ""
                sig_chips.append(f"[bold]{escape(sym)}[/] {value} {label}{dot}")
            sig_line = _RichGroup(
                self._t("Snapshot scores & lights", "快照评分与风险灯"),
                Columns(sig_chips) if sig_chips else self._t("Waiting for scan", "等待行情扫描"),
                *([escape(pause)] if pause else []),
            )

            # 4) Latest events tail
            _st_p, _lg_p, ld_p, _gen_p = self._runtime_paths(_rt_cfg.load_runtime_config(self.config_path))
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
            if d["perp_paper"] is not None:
                title += self._t(" · Spot", " · 现货")
                spot = kpi_tbl if st or lg else self._t("No spot ledger", "现货暂无账本")
                kpi_tbl = _RichGroup(spot, *self._perp_lines(d["perp_paper"]))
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
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        syms = [s.strip().upper() for s in args if s.strip()]
        if not syms:
            syms = ["BTCUSDT", "ETHUSDT"] if cfg.market_track == "crypto_spot" else ["SPY", "QQQ"]
        client = _venue_factory.create_venue_client(cfg.venue, cfg, secrets_path=self.secrets_path)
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
        items, pause = self._signal_rows(d["status"], d["config"])
        if pause:
            if self.console is not None:
                self.console.print(pause, markup=False)
            else:
                self.out(pause)
        rows: list[list[str]] = []
        for sym, info, score, light, _ in sorted(items):
            rows.append([
                sym,
                str(info.get("regime") or "-"),
                str(info.get("action") or info.get("signal") or "-"),
                f"{score:.2f}" if score is not None else "—",
                light,
                str(info.get("reason") or "")[:44],
            ])
        self.out_table(
            self._t("Latest Strategy Signals", "最新策略信号矩阵"),
            [self._t("Symbol", "标的"), self._t("Regime", "大盘状态"), self._t("Action", "动作/信号"), self._t("Score", "综合分"), self._t("AI Light", "AI灯"), self._t("Rationale", "判定摘要")],
            rows,
        )
        return 0

    def _cmd_risk(self, args: list[str], as_json: bool) -> int:
        sub = args[0].strip().lower() if args else "all"
        if sub == "tail":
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

        from quant_system.dashboard.risk_overview import build_risk_center_payload

        cfg = _rt_cfg.load_runtime_config(self.config_path)
        st_p, lg_p, ld_p, _gen = self._runtime_paths(cfg)
        scope = sub if sub in {"all", "tradfi", "crypto"} else "all"
        venue_override = "binance" if scope == "crypto" else ("schwab" if scope == "tradfi" else None)
        payload = build_risk_center_payload(
            status_path=st_p,
            paper_ledger_path=lg_p,
            kill_switch_path=self.kill_switch_path,
            logs_dir=ld_p,
            runtime_config_path=self.config_path,
            secrets_path=self.secrets_path,
            venue_override=venue_override,
        )
        if as_json:
            self.out(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0

        layers = payload.get("layers") or {}
        l1 = layers.get("l1_gate") or {}
        l2 = layers.get("l2_futures") or {}
        l3 = layers.get("l3_regime") or {}
        l4 = layers.get("l4_radar") or {}
        l5 = layers.get("l5_llm") or {}
        l6 = layers.get("l6_security") or {}
        l5_counts = l5.get("counts") or {}
        quotas = payload.get("quotas") or {}
        slots = quotas.get("slots") or {}
        conc = quotas.get("concentration") or {}
        dd = quotas.get("daily_drawdown") or {}
        score = payload.get("safety_score", l4.get("survival_score", 85))
        vault_st = (
            "EMERGENCY" if l6.get("emergency_locked")
            else ("UNSEALED" if (l6.get("vault_enrolled") and not l6.get("vault_sealed"))
                  else ("SEALED" if l6.get("vault_enrolled") else "UNSET"))
        )

        rows = [
            [
                "L1 · " + self._t("Pre-Trade Hard Gate", "事前硬风控闸门"),
                "KILL" if l1.get("kill_switch") else "ARMED",
                f"Stop {l1.get('stop_loss_pct', 8.5)}% | Daily {l1.get('daily_loss_limit_pct', 8.0)}% | Spread <= {l1.get('max_spread_bps', 45)} bps | {l1.get('us_session_mode', '23h')}",
            ],
            [
                "L2 · " + (self._t("US 23H Extended Guard", "美股 23H 扩展保护锁") if scope == "tradfi" else self._t("Crypto Perps 7-Lock", "加密合约 7 道保命锁")),
                str(l2.get("crypto_risk_profile") or "standard").upper(),
                f"Lev {l2.get('current_leverage', 3)}x (Rec {l2.get('recommended_leverage', 3)}x) | LiqBuf >= {l2.get('min_liq_stop_buffer_ratio', 2.2)}x | Funding <= {l2.get('extreme_funding_8h_pct', 0.15)}%",
            ],
            [
                "L3 · " + self._t("Vol Term & Regime Gate", "波动率与体制守门"),
                str(l3.get("panic_level") or "CALM"),
                f"Scale {float(l3.get('size_multiplier') or 1.0):.2f}x | Regime {l3.get('regime_label') or 'NORMAL'} | Strategy {l3.get('strategy_mode') or '--'}",
            ],
            [
                "L4 · " + self._t("Live Radar & Survival", "实盘雷达与生存纪律"),
                f"{l4.get('survival_score', score)}/100",
                f"Alerts {l4.get('radar_alert_count', 0)} | Top {conc.get('max_symbol') or '--'} ({conc.get('max_weight_pct', 0)}% / {conc.get('limit_pct', 58)}%)",
            ],
            [
                "L5 · " + self._t("AI News Risk Lights", "AI 新闻风险红绿灯"),
                f"{l5.get('provider') or 'off'} ({'ON' if l5.get('enabled') else 'OFF'})",
                f"G={l5_counts.get('green', 0)} Y={l5_counts.get('yellow', 0)} R={l5_counts.get('red', 0)} | Budget ${float(l5.get('spent_usd') or 0.0):.2f}/${float(l5.get('cap_usd') or 15.0):.0f}",
            ],
            [
                "L6 · " + self._t("Zero-Trust Vault & Redlines", "金库与不可变实盘红线"),
                vault_st,
                f"Slots {slots.get('used', 0)}/{slots.get('limit', 3)} | DailyDD {dd.get('current_pct', 0)}%/{dd.get('limit_pct', 8)}% | Live Cap <= $100",
            ],
        ]
        self.out_table(
            self._t(
                f"6-Layer Risk Command Center [{scope.upper()}] · Safety Score {score}/100",
                f"六层纵深风控中心 [{scope.upper()}] · 安全总评 {score}/100",
            ),
            [self._t("Defense Layer", "防御层"), self._t("State", "状态"), self._t("Live Telemetry", "核心参数与实时指标")],
            rows,
        )
        self.out(
            self._t(
                "Tip: `risk tradfi` | `risk crypto` | `risk tail` (VaR95 / Sortino / Calmar) | `risk --json`",
                "提示：`risk tradfi` | `risk crypto` | `risk tail`（净值尾部风险）| `risk --json`",
            ),
            style="bright_black",
        )
        return 0

    def _cmd_radar(self, args: list[str], as_json: bool) -> int:
        """Inspect or $0-refresh Live Portfolio Risk Radar directly inside CLI (venue-aware)."""
        from quant_system.risk_radar import build_risk_radar_report, radar_path_for_venue

        cfg = _rt_cfg.load_runtime_config(self.config_path)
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
                else f"{self._t('Concentration', '集中度')} : Top1={float(acc.get('top1_weight_pct', 0) or 0):.1f}% · Top3={float(acc.get('top3_weight_pct', 0) or 0):.1f}% · 5D RoundTrips={acc.get('round_trips', 0)}"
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
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        if not args:
            if as_json:
                self.out(json.dumps({"workspace_partition": cfg.workspace_partition, "valid": list(_rt_cfg.VALID_WORKSPACE_PARTITIONS)}, ensure_ascii=False))
                return 0
            self.out(
                self._t(
                    f"Active partition: `{cfg.workspace_partition}` (choices: us_equity | crypto_omni | prediction)",
                    f"当前顶层业务分区：`{cfg.workspace_partition}`（可选：us_equity | crypto_omni | prediction）",
                )
            )
            return 0
        target = args[0].strip().lower()
        if target not in _rt_cfg.VALID_WORKSPACE_PARTITIONS:
            self.out(
                self._t(f"Invalid partition `{target}`. Use us_equity | crypto_omni | prediction.", f"无效分区 `{target}`，可选：us_equity | crypto_omni | prediction"),
                style="red",
            )
            return 1
        cfg.workspace_partition = target
        _rt_cfg.save_runtime_config(cfg, self.config_path)
        self.out(self._t(f"Switched workspace partition to `{target}`.", f"已切换至业务分区：`{target}`"), style="green")
        return 0

    def _cmd_perp(self, args: list[str], as_json: bool) -> int:
        """Multi-exchange derivatives 6D scanner, Alpha-X paper cycle, and leverage stress audit."""
        sub = args[0].strip().lower() if args else "scan"
        from quant_system.runtime_config import is_crypto_venue

        cfg = _rt_cfg.load_runtime_config(self.config_path)
        active_venue = cfg.venue if is_crypto_venue(cfg.venue) else "binance"
        if sub == "status":
            snap = _perp_paper(cfg, _runner.is_kill_switch_active(self.kill_switch_path))
            if as_json:
                self.out(json.dumps(snap, ensure_ascii=False, indent=2))
            else:
                self.out_panel(self._t("Perpetual paper", "合约模拟盘 · 只读"), self._perp_lines(snap))
            return 0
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
            from quant_system.prism_core.alpha_x.pure_math_cta_crypto import CTA_FROZEN_VERSION

            res = run_alpha_x_cycle(
                venue_id=active_venue,
                capital_usd=cfg.crypto_paper_capital_usd,
                leverage_override=(
                    None if active_venue == "binance" and cfg.execution_mode == "paper"
                    and cfg.crypto_exec_mode == "usdm_futures" and not cfg.dry_run_orders
                    and cfg.crypto_strategy_mode == "meta_carry_4h" and cfg.crypto_leverage_mode == "auto"
                    else cfg.futures_leverage
                ),
                risk_profile=cfg.crypto_risk_profile,
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
            )
            if as_json:
                self.out(json.dumps(res, ensure_ascii=False, indent=2))
                return 0
            st = res.get("state") or {}
            attr = res.get("attribution") or {}
            cta_meta = st.get("cta_meta") if isinstance(st.get("cta_meta"), dict) else {}
            ver = str(cta_meta.get("frozen_strategy_version") or CTA_FROZEN_VERSION)
            summary = st.get("meta_carry_summary") or {}
            limit = self._t("LevCap<=30x (CTA<=3x)", "杠杆硬顶<=30x（CTA<=3x）")
            if st.get("strategy_mode") == "meta_carry_4h" and summary.get("paper_policy"):
                ver = summary["paper_policy"]
                cap = summary.get("auto_leverage_cap")
                limit = self._t(f"Auto ≤{cap}×", f"自适应 ≤{cap}×") if cap else self._t(
                    f"Fixed {cfg.futures_leverage}×", f"固定 {cfg.futures_leverage}×"
                )
            fund_net = float(st.get("total_funding_pnl_usd") or 0.0)
            self.out(
                self._t(
                    f"[{active_venue.upper()}] Alpha-X ({ver}) Equity: ${float(st.get('equity_usd') or 0):,.2f} | Open: {len(st.get('positions') or {})} | Closed: {attr.get('closed_trades_count', 0)} | WinRate: {attr.get('win_rate_pct', 0)}% | Funding: ${fund_net:+.2f} | {limit}",
                    f"[{active_venue.upper()}] Alpha-X ({ver}) 净值：${float(st.get('equity_usd') or 0):,.2f} ｜ 持仓：{len(st.get('positions') or {})} ｜ 闭环：{attr.get('closed_trades_count', 0)} ｜ 胜率：{attr.get('win_rate_pct', 0)}% ｜ 累计资金费：${fund_net:+.2f} ｜ {limit}",
                ),
                style="cyan",
            )
            return 0
        if sub == "drift":
            from quant_system.prism_core.alpha_x.paper_drift_audit import (
                audit_alpha_x_paper_drift,
                load_alpha_x_paper_drift,
            )

            refresh = "--refresh" in args
            days = 7
            if "--days" in args:
                idx = args.index("--days")
                if idx + 1 < len(args) and args[idx + 1].isdigit():
                    days = max(1, min(90, int(args[idx + 1])))
            rep = {} if refresh else load_alpha_x_paper_drift()
            if (not rep or not rep.get("ok") or rep.get("venue") != active_venue
                    or rep.get("lookback_days") != days or not rep.get("audit_status")
                    or cfg.crypto_strategy_mode == "meta_carry_4h"):
                rep = audit_alpha_x_paper_drift(venue=active_venue, lookback_days=days, persist=False)
            if as_json:
                self.out(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
                return 0
            def amount(key, fmt=".4f", unit="$", suffix=""):
                value = rep.get(key)
                return f"{unit}{value:{fmt}}{suffix}" if type(value) in (int, float) else "—"

            def costs(kind):
                paid = amount(f"actual_{kind}_usd")
                expected = amount(f"expected_{kind}_usd")
                delta = amount(f"{kind}_drift_pct", "+.2f", "", "%")
                return f"{paid} / {expected} ({delta})"

            status = str(rep.get("audit_status") or "证据不足")
            slippage = amount("slippage_multiplier", ".3f", "", "x")
            mismatch = amount("signal_mismatch_ratio", ".1%", "")
            rows = [
                [self._t("Frozen Strategy", "冻结策略版本"), str(rep.get("frozen_strategy_version") or "alpha_x_cta_v3_frozen_202612")],
                [self._t("Closed Trades (Win / Total)", "闭环笔数（窗口 / 总计）"), f"{int(rep.get('window_closed_trades') or 0)} / {int(rep.get('total_closed_trades') or 0)}"],
                [self._t("Fee Actual / Expected", "手续费（实测 / 理论）"), costs("fee")],
                [self._t("Funding Actual / Expected", "资金费（实测 / 理论）"), costs("funding")],
                [self._t("Slippage Mult / Mismatch", "滑点倍率 / 信号错位率"), f"{slippage} · {mismatch}"],
                [self._t("Drift Verdict / EDFS P0", "漂移判定 / EDFS P0"), status + (f" ({', '.join(rep.get('drift_reasons') or [])})" if rep.get("drift_reasons") else "")],
            ]
            self.out_table(
                self._t(f"Alpha-X Paper-vs-Backtest Drift Audit ({active_venue.upper()})", f"Alpha-X 模拟盘 vs 回测漂移审计 ({active_venue.upper()})"),
                [self._t("Item", "审计项"), self._t("Status", "实测结果")],
                rows,
            )
            return 0
        if sub == "carry":
            from quant_system.prism_core.alpha_x.carry_shadow_ledger import load_carry_shadow_state

            st = load_carry_shadow_state(initial_capital_usd=cfg.crypto_paper_capital_usd)
            if as_json:
                self.out(json.dumps(st, ensure_ascii=False, indent=2, default=str))
                return 0
            positions = st.get("positions") if isinstance(st.get("positions"), dict) else {}
            rows = [
                [self._t("Mode", "运行模式"), self._t("Zero-Order Shadow Ledger (Read-Only)", "零下单现期套息影子账本")],
                [self._t("Shadow Cash / Equity", "影子现金 / 权益"), f"${float(st.get('cash_usd') or 0):,.2f} / ${float(st.get('equity_usd') or st.get('cash_usd') or 0):,.2f}"],
                [self._t("Active / Closed Legs", "活跃套息腿 / 已平仓"), f"{len(positions)} / {len(st.get('closed_positions') or [])}"],
                [self._t("Net Funding Earned", "累计资金费率净息"), f"${float(st.get('total_funding_earned_usd') or 0):+.4f}"],
                [self._t("Total Fees / Max Basis DD", "累计摩擦 / 最大基差回撤"), f"${float(st.get('total_fee_usd') or 0):.4f} · ${float(st.get('max_basis_drawdown_usd') or 0):.4f}"],
            ]
            self.out_table(
                self._t("Spot-Perp Carry Shadow Ledger", "现期资金费率套息影子账本（零实盘下单）"),
                [self._t("Metric", "指标"), self._t("Value", "当前值")],
                rows,
            )
            return 0
        if sub == "pit":
            from quant_system.research_os.crypto_pit_universe import (
                CRYPTO_CONTRACT_MULTIPLIER_TABLE,
                CRYPTO_DELISTED_ARCHIVE_REGISTRY,
                build_pit_active_windows,
                load_pit_contract_snapshots,
            )

            snaps = load_pit_contract_snapshots()
            windows = build_pit_active_windows(snaps, include_delisted_registry=True)
            delisted_cnt = sum(1 for _s, (_ob, dl) in windows.items() if dl is not None)
            payload = {
                "ok": True,
                "snapshot_records": len(snaps),
                "pit_symbols_total": len(windows),
                "delisted_tracked_count": delisted_cnt,
                "delisted_registry_symbols": sorted(CRYPTO_DELISTED_ARCHIVE_REGISTRY.keys()),
                "contract_multipliers": dict(CRYPTO_CONTRACT_MULTIPLIER_TABLE),
            }
            if as_json:
                self.out(json.dumps(payload, ensure_ascii=False, indent=2))
                return 0
            rows = [
                [self._t("PIT Snapshot Records", "时点快照记录数"), str(payload["snapshot_records"])],
                [self._t("PIT Universe Symbols", "PIT 活跃窗口覆盖标的"), str(payload["pit_symbols_total"])],
                [self._t("Delisted Contracts Tracked", "已退市合约归档跟踪"), f"{delisted_cnt} ({', '.join(payload['delisted_registry_symbols'][:6])})"],
                [
                    self._t("Split/Multiplier Rules", "拆合/计价乘数校正"),
                    ", ".join(
                        f"{k}:{float(v['multiplier'] if isinstance(v, dict) else v):g}x"
                        for k, v in list(CRYPTO_CONTRACT_MULTIPLIER_TABLE.items())[:6]
                    ),
                ],
            ]
            self.out_table(
                self._t("Crypto PIT Universe & Delisted Archive", "加密永续 PIT 退市合约归档与乘数校正直视"),
                [self._t("Item", "项目"), self._t("Detail", "状态")],
                rows,
            )
            return 0
        if sub == "audit":
            from quant_system.crypto_derivs.futures_risk_guard import run_leverage_ruin_audit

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
        self.out(self._t("Usage: perp status | perp scan [crypto_major|tradfi_perps|binance_alpha] | perp alpha-x | perp drift [--refresh] | perp carry | perp pit | perp paper | perp audit", "用法：perp status | perp scan | perp alpha-x | perp drift [--refresh] | perp carry | perp pit | perp paper | perp audit"), style="yellow")
        return 1

    def _cmd_predict(self, args: list[str], as_json: bool) -> int:
        """Polymarket prediction market 3-pillar scanner (arb / deribit / gates / scan / ledger)."""
        sub = args[0].strip().lower() if args else "scan"
        cfg = _rt_cfg.load_runtime_config(self.config_path)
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
        if sub == "arb":
            from quant_system.prediction.combinatorial_arb import (
                load_combinatorial_arb_scan,
                scan_combinatorial_arbitrage,
            )

            refresh = "--refresh" in args
            doc = None if refresh else load_combinatorial_arb_scan()
            if doc is None:
                doc = scan_combinatorial_arbitrage(secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
                return 0
            opps = list(doc.get("opportunities") or [])
            rows = [
                [
                    str(o.get("arb_type") or o.get("kind") or "-"),
                    str(o.get("title") or o.get("question") or "-")[:42],
                    f"{float(o.get('guaranteed_roi_pct') or 0):+.2f}%",
                    f"{float(o.get('net_apy_pct') or 0):+.1f}%",
                    "EXEC" if o.get("executable") else "WATCH",
                ]
                for o in opps[:10]
            ] or [["-", self._t("No combinatorial arb violation detected", "当前暂无可执行组合/逻辑倒挂套利"), "-", "-", "-"]]
            self.out_table(
                self._t(
                    f"Prediction Pillar 1 · Combinatorial Arb (events={doc.get('events_scanned', 0)} · exec={doc.get('executable_count', 0)})",
                    f"预测市场支柱 1 · 组合与逻辑约束套利（扫描={doc.get('events_scanned', 0)} · 可执行={doc.get('executable_count', 0)}）",
                ),
                ["Type", "Event", "ROI%", "NetAPY%", "Status"],
                rows,
            )
            return 0
        if sub == "deribit":
            from quant_system.paths import PREDICTION_DERIBIT_SCAN_PATH
            from quant_system.prediction.deribit_options_pricer import scan_deribit_crypto_strike_opportunities

            refresh = "--refresh" in args
            doc = None
            if not refresh and PREDICTION_DERIBIT_SCAN_PATH.is_file():
                try:
                    doc = json.loads(PREDICTION_DERIBIT_SCAN_PATH.read_text(encoding="utf-8"))
                except Exception:  # noqa: BLE001
                    doc = None
            if not isinstance(doc, dict) or not doc.get("ok"):
                doc = scan_deribit_crypto_strike_opportunities(secrets_path=self.secrets_path)
            if as_json:
                self.out(json.dumps(doc, ensure_ascii=False, indent=2, default=str))
                return 0
            rows = [
                [
                    str(r.get("question") or "-")[:40],
                    f"{float(r.get('market_prob_yes') or 0)*100:.1f}%",
                    f"{float(r.get('calibrated_prob_yes') or 0)*100:.1f}%",
                    f"{float(r.get('net_edge_pct') or 0):+.1f}%",
                    f"{float(r.get('net_apy_pct') or 0):+.1f}%",
                    str(r.get("action") or "PASS"),
                ]
                for r in (doc.get("rows") or [])[:10]
            ] or [["-", "-", "-", "-", "-", self._t("No matched contracts", "暂无匹配期权合约")]]
            self.out_table(
                self._t(
                    f"Prediction Pillar 2 · Deribit Surface Alignment (matched={doc.get('matched_count', 0)} · actionable={doc.get('actionable_count', 0)})",
                    f"预测市场支柱 2 · Deribit 期权隐含概率对齐（匹配={doc.get('matched_count', 0)} · 可操作={doc.get('actionable_count', 0)}）",
                ),
                ["Contract", "Mkt%", "Opt%", "Edge%", "NetAPY%", "Action"],
                rows,
            )
            return 0
        if sub in ("gates", "gate"):
            from quant_system.prediction.clob_live_executor import evaluate_prediction_live_gate

            gate = evaluate_prediction_live_gate(
                cfg=cfg,
                runtime_config_path=self.config_path,
                secrets_path=self.secrets_path,
            )
            if as_json:
                self.out(json.dumps(gate, ensure_ascii=False, indent=2, default=str))
                return 0
            rows = [
                [
                    str(c.get("title") or c.get("id") or "-"),
                    "PASS" if c.get("passed") else "BLOCK",
                    str(c.get("current") or "-"),
                    str(c.get("required") or "-"),
                ]
                for c in (gate.get("checks") or [])
            ]
            self.out_table(
                self._t(
                    f"CLOB 5-Layer Live Gate ({gate.get('passed_count', 0)}/{gate.get('total_checks', 5)} · provider={gate.get('provider')})",
                    f"CLOB 实盘 5 重安全门禁（已通过 {gate.get('passed_count', 0)}/{gate.get('total_checks', 5)} · 渠道={gate.get('provider')}）",
                ),
                [self._t("Gate", "门禁项"), self._t("State", "状态"), self._t("Current", "当前值"), self._t("Required", "达标要求")],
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
        self.out(self._t("Usage: predict scan [--llm] | predict arb [--refresh] | predict deribit [--refresh] | predict gates | predict ledger", "用法：predict scan [--llm] | predict arb [--refresh] | predict deribit [--refresh] | predict gates | predict ledger"), style="yellow")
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
        cfg = _rt_cfg.load_runtime_config(self.config_path)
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

    def _cmd_book(self, args: list[str], as_json: bool) -> int:
        """Fetch live L1 NBBO (including Schwab 23H overnight) or Crypto L2 Order Book."""
        from quant_system.trading_terminal.service import TradingTerminalService

        cfg = _rt_cfg.load_runtime_config(self.config_path)
        default_mkt = "crypto" if cfg.market_track == "crypto_spot" else "tradfi"
        sym = args[0].strip().upper() if args else ("BTCUSDT" if default_mkt == "crypto" else "NVDA")
        if len(args) >= 2 and args[1].strip().lower() in {"tradfi", "us", "crypto"}:
            mkt = "crypto" if args[1].strip().lower() == "crypto" else "tradfi"
        else:
            mkt = "crypto" if sym.endswith(("USDT", "USDC", "FDUSD", "BUSD")) else default_mkt

        svc = TradingTerminalService()
        book = svc.get_book_and_trades(mkt, sym, force=True)
        if as_json:
            self.out(json.dumps(book, ensure_ascii=False, indent=2))
            return 0

        dec = int(book.get("price_decimals") or 2)
        rows = [
            [self._t("Symbol / Market", "标的 / 市场"), f"{book.get('display_symbol') or sym} ({mkt.upper()})"],
            [self._t("Feed Source", "数据源通道"), f"{book.get('feed_source') or '--'} · {book.get('market_session') or '--'}"],
            [self._t("Ask (Sell 1)", "卖一 Ask"), f"{float(book.get('ask') or 0.0):.{dec}f}  (sz {book.get('ask_size', 0)})"],
            [self._t("Bid (Buy 1)", "买一 Bid"), f"{float(book.get('bid') or 0.0):.{dec}f}  (sz {book.get('bid_size', 0)})"],
            [self._t("Last / Mid", "最新价 / 中间价"), f"{float(book.get('last_price') or 0.0):.{dec}f} / {float(book.get('mid_price') or 0.0):.{dec}f}"],
            [self._t("Spread", "买卖点差"), f"{float(book.get('spread_bps') or 0.0):.2f} bps"],
            [self._t("Quote Time", "报价时间"), str(book.get("quote_time_str") or "--")],
        ]
        self.out_table(
            self._t(f"Live Order Book · {sym}", f"实时盘口与夜盘直连 · {sym}"),
            [self._t("Field", "字段"), self._t("Value", "实时值")],
            rows,
        )
        trades = (book.get("recent_trades") or [])[:5]
        if trades:
            t_rows = [
                [str(t.get("time") or "--"), str(t.get("side") or "--").upper(), f"{float(t.get('price') or 0.0):.{dec}f}", str(t.get("amount") or 0)]
                for t in trades
            ]
            self.out_table(
                self._t("Latest Tape / Prints", "最新成交节拍"),
                [self._t("Time", "时间"), self._t("Side", "方向"), self._t("Price", "价格"), self._t("Size", "数量")],
                t_rows,
            )
        return 0

    def _cmd_fast_backtest(self, args: list[str], as_json: bool) -> int:
        """Run Stage A (vectorized) vs Stage B (high-fidelity) fast backtest in CLI."""
        from quant_system.research_os.service import run_two_stage_simulation_service

        cfg = _rt_cfg.load_runtime_config(self.config_path)
        default_mkt = "crypto" if cfg.market_track == "crypto_spot" else "tradfi"
        sym = args[0].strip().upper() if args else ("BTCUSDT" if default_mkt == "crypto" else "SPY")
        mkt = "crypto" if sym.endswith(("USDT", "USDC", "FDUSD", "BUSD")) else "tradfi"
        formula = " ".join(args[1:]).strip() if len(args) > 1 else "ts_zscore(ts_ema(orderflow_imbalance, 6), 20)"

        if not as_json:
            self.out(
                self._t(
                    f"Running 2-stage fast backtest on {sym} ({mkt}) · formula={formula} ...",
                    f"正在运行两阶段快速回测：{sym} ({mkt}) · 公式={formula} ...",
                ),
                style="cyan",
            )
        res = run_two_stage_simulation_service(
            formula=formula,
            market=mkt,
            symbol=sym,
            interval="15m",
            limit=1200,
            runtime_config_path=self.config_path,
            secrets_path=self.secrets_path,
        )
        if as_json:
            self.out(json.dumps(res, ensure_ascii=False, indent=2, default=str))
            return 0 if res.get("ok") else 1
        if not res.get("ok"):
            self.out(self._t(f"Fast backtest failed: {res.get('error')}", f"快速回测失败：{res.get('error')}"), style="red")
            return 1

        fa = (res.get("stage_a_fast") or {}).get("metrics") or {}
        sb_obj = res.get("stage_b_sim") or {}
        sb = sb_obj.get("metrics") or {}
        gap = res.get("reality_gap") or {}
        perf = res.get("perf") or {}
        passed = bool(sb_obj.get("passed_gate"))

        rows = [
            [self._t("Stage A Fast Return", "Stage A 无摩擦快速收益"), f"{float(fa.get('total_return_pct') or 0.0):+.2f}%"],
            [self._t("Stage B Hi-Fi Return", "Stage B 高保真净收益"), f"{float(sb.get('total_return_pct') or 0.0):+.2f}%"],
            [self._t("Reality Gap", "现实落差 (Gap)"), f"{float(gap.get('return_gap_pct') or 0.0):+.2f}%"],
            [self._t("Stage B Sharpe / MaxDD", "Stage B 夏普 / 最大回撤"), f"SR {float(sb.get('sharpe') or 0.0):.2f} | MaxDD -{float(sb.get('max_drawdown_pct') or 0.0):.2f}%"],
            [self._t("DSR Confidence / Trades", "DSR 置信度 / 笔数"), f"{round(float(sb.get('dsr_prob') or 0.0) * 100)}% | {int(sb.get('trade_count') or 0)} trades"],
            [self._t("Compute Latency", "引擎耗时"), f"{float(perf.get('total_ms') or res.get('compute_ms') or 0.0):.1f} ms"],
            [self._t("Gate Verdict", "仿真准入门禁"), "PASS" if passed else "BLOCK"],
        ]
        self.out_table(
            self._t(f"Two-Stage Fast Backtest · {sym}", f"两阶段快速回测对比 · {sym}"),
            [self._t("Metric", "评估项"), self._t("Result", "结果")],
            rows,
        )
        return 0

    def _cmd_scheduler(self, args: list[str], as_json: bool) -> int:
        """Inspect or drive the EDFS (Event-Driven Falsification Scheduler) directly inside CLI."""
        from quant_system.research_os.edfs import create_default_edfs_scheduler

        action = args[0].strip().lower() if args else "status"
        sched = create_default_edfs_scheduler()
        if action == "status":
            st = sched.get_status()
            if as_json:
                self.out(json.dumps(st, ensure_ascii=False, indent=2, default=str))
                return 0
            rows = [
                [self._t("State / Mode", "门神状态 / 模式"), f"{st['state']} · {st['mode']} (idle_polling={st['allow_idle_polling']})"],
                [self._t("Daily L1+ Quota", "今日 L1+ 试验配额"), f"{st['daily_l1_trials']} / {st['max_daily_l1_trials']}"],
                [self._t("Daily Token Budget", "今日 Token 硬预算"), f"{st['daily_tokens']:,} / {st['max_daily_tokens']:,}"],
                [self._t("Cumulative Effective N", "累计多重检验分母 N"), f"{float(st['cumulative_effective_n']):.2f}"],
            ]
            self.out_table(
                self._t("EDFS Event-Driven Falsification Scheduler", "EDFS 事件驱动漏斗证伪调度器"),
                [self._t("Item", "项目"), self._t("Value", "当前状态")],
                rows,
            )
            return 0
        if action == "tick":
            dry_run = ("--dry-run" in args) or ("--live" not in args)
            out = sched.tick(dry_run=dry_run)
            if as_json:
                self.out(json.dumps(out, ensure_ascii=False, indent=2, default=str))
                return 0 if out.get("ok") else 1
            self.out(
                self._t(
                    f"EDFS tick -> action={out.get('action')} · state={out.get('state')} · records={len(out.get('records') or [])} (dry_run={dry_run})",
                    f"EDFS 单步执行 -> action={out.get('action')} · state={out.get('state')} · 写入记录={len(out.get('records') or [])}（dry_run={dry_run}）",
                ),
                style="cyan",
            )
            return 0 if out.get("ok") else 1
        if action == "reset":
            note = " ".join(a for a in args[1:] if a != "--note").strip()
            if not note:
                self.out(self._t("Usage: scheduler reset <operator_note>", "用法：scheduler reset <人工审计备注>"), style="yellow")
                return 1
            sched.reset_breaker(operator_note=note)
            if as_json:
                self.out(json.dumps({"ok": True, "state": sched.state.value, "note": note}, ensure_ascii=False))
                return 0
            self.out(self._t(f"✓ EDFS breaker reset -> state={sched.state.value}", f"✓ EDFS 熔断已人工复位 -> state={sched.state.value}"), style="green")
            return 0
        self.out(self._t("Usage: scheduler status | scheduler tick [--dry-run] | scheduler reset <note>", "用法：scheduler status | scheduler tick [--dry-run] | scheduler reset <备注>"), style="yellow")
        return 1

    def _cmd_survival(self, args: list[str], as_json: bool) -> int:
        """Inspect Survival-First margin of safety or manage forward observation window."""
        from datetime import datetime, timezone

        from quant_system.runtime_config import update_runtime_config_atomic
        from quant_system.survival_discipline import compute_survival_discipline_report

        sub = args[0].strip().lower() if args else "status"
        if sub in ("observe", "start"):
            days = 14
            if len(args) >= 2 and args[1].isdigit():
                days = max(1, min(90, int(args[1])))
            now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")

            def _start_obs(c):
                c.observation_started_utc = now_iso
                c.observation_window_days = days
                c.observation_note = f"前向静默观察 {days} 天 · 管住手让样本外时间验证"
                c.__post_init__()

            cfg = update_runtime_config_atomic(_start_obs, self.config_path)
        elif sub in ("clear", "stop"):
            def _clear_obs(c):
                c.observation_started_utc = ""
                c.observation_note = ""
                c.__post_init__()

            cfg = update_runtime_config_atomic(_clear_obs, self.config_path)
        else:
            cfg = _rt_cfg.load_runtime_config(self.config_path)

        _st_p, lg_p, _ld_p, _gen = self._runtime_paths(cfg)
        tradfi_lg: dict[str, Any] = {}
        if lg_p.is_file():
            try:
                raw_lg = json.loads(lg_p.read_text(encoding="utf-8"))
                if isinstance(raw_lg, dict):
                    tradfi_lg = raw_lg
            except Exception:  # noqa: BLE001
                tradfi_lg = {}
        rep = compute_survival_discipline_report(cfg=cfg, tradfi_ledger=tradfi_lg)
        if as_json:
            self.out(json.dumps({"ok": True, "survival_discipline": rep}, ensure_ascii=False, indent=2, default=str))
            return 0
        bb = rep.get("barbell") or {}
        obs = rep.get("observation_window") or {}
        rows = [
            [self._t("Room-for-Error Score", "生存容错评分"), f"{rep.get('room_for_error_score', 0)} / 100 · {rep.get('survival_grade', 'BALANCED')}"],
            [self._t("Core / Satellite Barbell", "压舱石 / 卫星杠铃"), f"Core {bb.get('core_share_pct', 100)}% · Satellite {bb.get('satellite_share_pct', 0)}%"],
            [self._t("Observation Window", "前向静默观察期"), str(obs.get("status_cn") or obs.get("status") or ("ACTIVE" if obs.get("active") else "OFF"))],
            [self._t("Discipline Headline", "纪律诊断结论"), self._t(str(rep.get("headline_en") or ""), str(rep.get("headline_cn") or ""))],
        ]
        self.out_table(
            self._t("Survival-First Margin of Safety & Discipline", "生存优先 · 容错边际与反手痒纪律"),
            [self._t("Item", "维度"), self._t("Status", "当前状态")],
            rows,
        )
        return 0
