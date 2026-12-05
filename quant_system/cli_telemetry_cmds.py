"""PrismQuant CLI 开发者操作台：只读遥测、实时大屏、实验室、风控雷达与多市场扫盘命令 Mixin。"""

from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

import quant_system.engine.paper_validation as _paper_val
import quant_system.engine.runner as _runner
import quant_system.runtime_config as _rt_cfg
import quant_system.venues.factory as _venue_factory
from quant_system.engine.journal import Journal
from quant_system.paths import H19_WATCHLIST_PATH, RISK_RADAR_PATH, RUNTIME
from quant_system.settings_service import (
    VERSION_DISPLAY,
    _is_port_listening,
    _read_json_safe,
    apply_settings_update,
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


class TelemetryCommandsMixin:
    """只读状态快照、TUI 实时监控、盘口账本、V4.5/V5 实验室、风控雷达与衍生品/预测市场遥测指令。"""

    def _collect_status_data(self) -> dict[str, Any]:
        cfg = _rt_cfg.load_runtime_config(self.config_path)
        st_p, lg_p, ld_p, gen_p = self._runtime_paths(cfg)
        st = _read_json_safe(st_p)
        lg = _read_json_safe(lg_p)
        gen = _read_json_safe(gen_p)
        prog = _paper_val.paper_progress(logs_dir=ld_p, ledger_path=lg_p)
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

        cfg = _rt_cfg.load_runtime_config(self.config_path)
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
