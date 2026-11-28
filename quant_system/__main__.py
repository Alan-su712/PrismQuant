"""PrismQuant V0.9.0 Preview 统一命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
import warnings
from pathlib import Path

from quant_system.config import DEFAULT_STRATEGY_MODE, PAPER_DEFAULT_CAPITAL_USD, Settings
from quant_system.dashboard.server import DEFAULT_PORT, build_status_payload, serve
from quant_system.engine.paper_validation import validate_paper
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, run
from quant_system.paths import PAPER_VALIDATION_PATH
from quant_system.strategy.registry import AUDIT_REGISTRY, strategy_choices

LIVE_CONFIRM_PHRASE = "我确认使用真实资金交易"
STRATEGY_CHOICES = strategy_choices()


def check_live_gate(
    *,
    validation_path: Path | None = None,
    settings: Settings | None = None,
    isatty_fn=None,
    read_line_fn=None,
) -> tuple[bool, str]:
    """实盘启动闸门：3 个月（90 天）模拟盘必须通过 + 资金上限 ≤ $100 + 交互式人工确认。"""
    from quant_system.config import settings_for_strategy
    from quant_system.strategy.registry import STRATEGY_REGISTRY

    cfg = settings or settings_for_strategy(DEFAULT_STRATEGY_MODE, mode="live")
    if cfg.capital_usd > 100.0:
        return False, f"拒绝启动实盘：当前资金配置 ${cfg.capital_usd:.2f} 超过试水上限 $100.00"
    spec = STRATEGY_REGISTRY.get(cfg.strategy_mode)
    if spec is not None and spec.paper_only:
        return False, f"拒绝启动实盘：策略 {cfg.strategy_mode} 尚未通过研究验收（仅供模拟盘前向观察）"
    val_file = Path(validation_path or PAPER_VALIDATION_PATH)
    if not val_file.is_file():
        return False, "拒绝启动实盘：尚未运行 validate-paper，缺少模拟盘验收结论"
    try:
        val = json.loads(val_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "拒绝启动实盘：模拟盘验收报告无法读取"
    if not val.get("pass"):
        reasons = "；".join(val.get("reasons") or ["未通过"])
        return False, f"拒绝启动实盘：3 个月（90 天）模拟盘尚未通过验收（{reasons}）"
    tty_check = isatty_fn or sys.stdin.isatty
    if not tty_check():
        return False, "拒绝启动实盘：非交互式终端禁止开启实盘"
    reader = read_line_fn or input
    typed = reader(f"请输入确认句「{LIVE_CONFIRM_PHRASE}」以开启实盘：").strip()
    if typed != LIVE_CONFIRM_PHRASE:
        return False, "拒绝启动实盘：确认文字不匹配"
    return True, "实盘闸门校验通过"


def cmd_smoke() -> int:
    """只读报价冒烟：仅查询一次 SPY 报价，绝不读取账户、绝不下任何单。"""
    from quant_system.broker.base import BrokerError
    from quant_system.broker.schwab_client import SchwabClient

    client = SchwabClient()
    try:
        quotes = client.quotes(["SPY"])
    except BrokerError as error:
        print(f"嘉信只读行情冒烟失败 [{error.category}]：{error}")
        return 1
    spy = quotes.get("SPY")
    if spy is None:
        print("嘉信只读行情冒烟失败：响应中不包含 SPY")
        return 1
    print(f"嘉信只读行情冒烟成功：SPY last={spy.last:.2f} bid={spy.bid:.2f} ask={spy.ask:.2f}")
    return 0


def _print_audit(name: str, res: dict) -> int:
    """只读打印登记回测的六条判定；不写报告、不写试验台账。"""
    gates = res["gates"]
    print(f"{name} 判定：{'六条全部通过' if gates['all_pass'] else '未通过'}（只读重算，未写入任何记录）")
    for key in ("a", "b", "c", "d", "e", "f"):
        print(f"({key}) {'通过' if gates[key]['pass'] else '未通过'}  {gates[key]['value']}")
    return 0


def cmd_health() -> int:
    """上线前体检：全部只读，不下任何单，不消耗 LLM Token 额度。"""
    import urllib.request

    from quant_system.calendar import next_session_info
    from quant_system.engine.paper_validation import paper_progress
    from quant_system.engine.runner import is_kill_switch_active
    from quant_system.llm.deepseek_client import DeepSeekClient, api_key
    from quant_system.llm.news import fetch_recent_headlines
    from quant_system.runtime_config import LLM_PROVIDER_PRESETS, VENUE_PRESETS, load_runtime_config
    from quant_system.secrets_store import get_secret_masked
    from quant_system.venues.factory import test_venue_connection

    rt_cfg = load_runtime_config()
    ok_all = True

    def line(ok: bool, text: str) -> None:
        print(("【通过】" if ok else "【失败】") + text, flush=True)

    # 1. 当前激活渠道连通性（0 下单）
    v_meta = VENUE_PRESETS.get(rt_cfg.venue, VENUE_PRESETS["schwab"])
    if rt_cfg.venue == "schwab":
        from quant_system.broker.base import BrokerError
        from quant_system.broker.schwab_client import SchwabClient

        try:
            quotes = SchwabClient().quotes(["SPY"])
            spy = quotes.get("SPY")
            good = spy is not None
            line(good, f"嘉信行情：SPY 最新价 {spy.last:.2f}（买 {spy.bid:.2f} / 卖 {spy.ask:.2f}）" if good else "嘉信行情：响应中没有 SPY")
            ok_all &= good
        except BrokerError as error:
            line(False, f"嘉信行情失败 [{error.category}]：{error}" + ("（请双击 重新授权嘉信.bat 或在 pquant console 切换其他渠道）" if error.category == "auth" else ""))
            ok_all = False
    else:
        vres = test_venue_connection(rt_cfg.venue, rt_cfg)
        good = bool(vres.get("ok"))
        line(good, f"渠道 [{v_meta['label']}]：{vres.get('message')}")
        ok_all &= good

    # 2. AI 模型网关检查（0 Token 费用）
    p_meta = LLM_PROVIDER_PRESETS.get(rt_cfg.llm_provider, LLM_PROVIDER_PRESETS["deepseek"])
    if not rt_cfg.llm_enabled:
        line(True, "AI 模型网关：已在操作台中设为关闭（纯量化规则模式运行）")
    elif rt_cfg.llm_provider == "deepseek":
        key = api_key()
        if not key:
            line(False, "DeepSeek：未配置密钥（运行 pquant console 或在看板「⚙ 操作台设置」录入）")
            ok_all = False
        else:
            try:
                from quant_system.venues.base import open_url_live

                req = urllib.request.Request("https://api.deepseek.com/models", headers={"Authorization": f"Bearer {key}"})
                with open_url_live(req, timeout=15) as resp:
                    names = [m.get("id") for m in (json.load(resp).get("data") or [])]
                usage = DeepSeekClient().usage_summary()
                line(True, f"DeepSeek：可连通（模型 {', '.join(str(n) for n in names)}）；预算已用 ${usage.get('spent_usd')} / ${usage.get('cap_usd')}")
            except Exception as error:  # noqa: BLE001
                line(False, f"DeepSeek 连接失败：{type(error).__name__}")
                ok_all = False
    elif not p_meta.get("requires_key", True):
        line(True, f"AI 模型网关 [{p_meta['label']}]：免密钥本地模式（模型 {rt_cfg.resolved_llm_model()}）")
    else:
        sec_info = get_secret_masked(str(p_meta.get("secret_name") or ""), env_var=str(p_meta.get("env_var") or "") or None)
        good_llm = bool(sec_info.get("configured"))
        line(
            good_llm,
            f"AI 模型网关 [{p_meta['label']}]："
            + (f"密钥已就绪 ({sec_info.get('masked')}) · 模型 {rt_cfg.resolved_llm_model()}" if good_llm else "尚未配置 API Key"),
        )
        ok_all &= good_llm

    # 3. 新闻流
    probe_syms = ("BTCUSDT", "ETHUSDT") if rt_cfg.market_track == "crypto_spot" else ("SPY", "QQQ")
    for sym in probe_syms:
        items, err = fetch_recent_headlines(sym)
        title = items[0]["title"][:50] if items else (err or "无")
        line(bool(items), f"新闻 {sym}：{len(items)} 条；首条：{title}")

    # 4. 紧急停止与模拟盘进度
    kill = is_kill_switch_active()
    line(not kill, "紧急停止开关：" + ("已开启（需先解除）" if kill else "未开启"))
    ok_all &= not kill
    prog = paper_progress()
    print(f"      模拟盘进度：日历 {prog['calendar_days']}/{prog['min_calendar_days']} 天，交易日 {prog['trading_days']}/{prog['min_trading_days']} 天", flush=True)

    # 5. 交易时间
    info = next_session_info()
    print(f"      现在：美东 {info['now_et']} ｜ 北京 {info['now_bj']}", flush=True)
    if rt_cfg.market_track == "crypto_spot":
        print(f"      当前轨道：7×24 加密现货全天候交易（激活渠道：{v_meta['label']}）", flush=True)
    else:
        state = "交易中" if info["session_open"] else "休市"
        print(f"      美股{state}；开盘 北京时间 {info['current_or_next_open_bj']}，收盘 北京时间 {info['current_or_next_close_bj']}", flush=True)
        for alert in info["upcoming_alerts"]:
            print(f"      提醒：{alert}", flush=True)
    print("体检结论：" + ("可以启动模拟盘" if ok_all else "有失败项，请先处理"), flush=True)
    return 0 if ok_all else 1


def main(argv: list[str] | None = None) -> int:
    warnings.filterwarnings("ignore", message=r"The httpx module is deprecated.*")
    warnings.filterwarnings("ignore", message=r"schwab-py 2\.0 is coming.*")
    # authlib 导入时会自己加一条 always 过滤器，所以提前在静默状态下导入一次，之后不会再刷屏
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        warnings.showwarning = lambda *_a, **_k: None  # authlib 会强行改成 always，这里直接吞掉输出
        try:
            import schwab.auth  # noqa: F401
            import schwab.client  # noqa: F401
        except Exception:  # noqa: BLE001
            pass
    parser = argparse.ArgumentParser(prog="pquant", description="PrismQuant V0.9.0 Preview Developer Quant CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_console = sub.add_parser("console", help="Launch PrismQuant Developer Quant CLI (REPL / Live TUI / Trilingual)")
    p_console.add_argument("--simple", action="store_true", help="Launch in Beginner Guided Mode")
    p_console.add_argument("--lang", choices=["en", "zh-CN", "zh-TW"], default=None, help="CLI display language (default: en)")
    p_console.add_argument("-c", "--exec", dest="exec_cmd", default=None, help="Execute a single CLI command non-interactively (e.g. 'params show')")

    p_paper = sub.add_parser("paper", help="运行分钟级实时模拟盘（支持美股与 7×24 加密现货）")
    p_paper.add_argument("--once", action="store_true", help="仅运行一个周期后退出")
    p_paper.add_argument("--fake-data", action="store_true", help="使用离线假行情演练一轮")
    p_paper.add_argument(
        "--capital", type=float, default=None,
        help=f"模拟盘初始虚拟本金（美元，默认读取操作台设置或 {PAPER_DEFAULT_CAPITAL_USD:,.0f}；仅对新建或重置后的模拟账本生效）",
    )
    p_paper.add_argument(
        "--strategy", choices=STRATEGY_CHOICES, default=None,
        help=f"策略模式（默认读取操作台设置或 {DEFAULT_STRATEGY_MODE}）",
    )
    p_paper.add_argument(
        "--venue",
        choices=["schwab", "ibkr", "binance", "bybit", "okx"],
        default=None,
        help="交易与行情渠道（默认读取操作台设置，初始为 schwab）",
    )
    sub.add_parser("reset-paper", help="归档旧模拟盘账本与日志，以便用新本金（默认 $10,000）干净重启模拟盘")

    p_live = sub.add_parser("live", help="运行实盘交易（需先通过 3 个月模拟验收、≤$100 上限与人工确认）")
    p_live.add_argument("--strategy", choices=STRATEGY_CHOICES, default=DEFAULT_STRATEGY_MODE)
    p_live.add_argument(
        "--venue",
        choices=["schwab", "ibkr", "binance", "bybit", "okx"],
        default=None,
        help="实盘执行渠道（默认读取操作台设置，初始为 schwab）",
    )

    p_dash = sub.add_parser("dashboard", help="启动本机网页监控看板 (127.0.0.1:8770)")
    p_dash.add_argument("--port", type=int, default=None)
    p_dash.add_argument("--open", action="store_true", help="端口就绪后自动打开默认浏览器")

    sub.add_parser("status", help="查看当前系统状态摘要")
    sub.add_parser("kill", help="立即激活紧急停止开关 (KILL_SWITCH)")
    sub.add_parser("resume", help="解除紧急停止开关")
    p_bt = sub.add_parser("backtest", help="只读回测（不记录试验台账）")
    p_bt.add_argument(
        "--mode",
        choices=list(AUDIT_REGISTRY.keys()) + ["intraday"],
        default="h35",
    )
    sub.add_parser("validate-paper", help="检验是否满足 3 个月（90 日历天 / 60 交易日）模拟盘验收标准")
    sub.add_parser("connect", help="重新授权嘉信 OAuth（打开浏览器完成登录）")
    sub.add_parser("smoke", help="只读查询一次 SPY 报价检查令牌是否有效")
    sub.add_parser("health", help="上线前只读体检（嘉信、DeepSeek、新闻、交易时间）")

    p_opt = sub.add_parser("collect-options", help="只读采集嘉信实时期权链快照并计算波动率曲面与限定风险价差")
    p_opt.add_argument("--symbols", nargs="+", default=None, help="标的列表（默认 SPY/QQQ/IWM 及核心科技股）")
    p_opt.add_argument("--strikes", type=int, default=24, help="每个到期日采集行权价数量")

    p_leaps = sub.add_parser("scan-leaps", help="只读扫描嘉信实时深度实值 LEAPS 看涨替代合约（120-365 DTE, 0.80 Delta, 零融资）")
    p_leaps.add_argument("--symbols", nargs="+", default=["SPY", "QQQ", "IWM"], help="扫描标的列表")

    p_8k = sub.add_parser("scan-8k", help="只读扫描 SEC EDGAR 最新 8-K 重大公告（可选 DeepSeek 结构化解读）")
    p_8k.add_argument("--symbols", nargs="+", default=["SPY", "MU", "NVDA", "GOOGL", "AVGO"], help="美股代码列表")
    p_8k.add_argument("--deepseek", action="store_true", help="调用 DeepSeek 生成结构化风险灯与指引评估（消耗极少额度）")

    p_popt = sub.add_parser("paper-options", help="运行一次限定风险期权模拟盘检查（零融资、绝不实盘下单）")
    p_popt.add_argument("--symbol", default="SPY", help="期权标的（默认 SPY）")
    p_popt.add_argument("--capital", type=float, default=2000.0, help="模拟盘初始自有现金（美元，默认 2000）")

    p_radar = sub.add_parser("risk-radar", help="只读实盘持仓风控雷达（零下单、零账号落盘、实时波动率曲面 + 去集中度情景）")
    p_radar.add_argument("--deepseek", action="store_true", help="对前 5 大持仓最新 8-K 调用 DeepSeek 生成中文风险摘要（默认不消耗额度）")
    p_radar.add_argument("--no-8k", action="store_true", help="跳过 SEC EDGAR 8-K 抓取（仅查嘉信持仓与期权曲面）")
    p_radar.add_argument("--json", action="store_true", help="输出原始脱敏 JSON（默认输出中文诊断报告）")

    p_h19 = sub.add_parser("h19-watchlist", help="生成 H19 四柱学术因子月度选股观察清单（只读、绝不碰 holdout/、绝不下单）")
    p_h19.add_argument("--source", choices=["live", "pre2025"], default="live", help="数据源：live（嘉信最新日线+SEC实时财报）或 pre2025（2024-12-31 封口基线）")
    p_h19.add_argument("--top", type=int, default=20, help="输出前 K 只标的（默认 20）")
    p_h19.add_argument("--symbols", nargs="+", default=None, help="自定义候选美股代码列表（仅 live 模式生效）")
    p_h19.add_argument("--json", action="store_true", help="输出原始 JSON（默认输出中文表格）")

    p_evo = sub.add_parser("evolve-report", help="生成模拟盘交易实测复盘与进化归因诊断报告（只读、不改参数）")
    p_evo.add_argument("--json", action="store_true", help="输出原始 JSON（默认输出中文诊断报告）")

    p_cp = sub.add_parser("crypto-paper", help="启动 PrismCore Alpha-X 7×24 加密永续合约独立模拟进化引擎")
    p_cp.add_argument("--venue", choices=["binance", "bybit", "okx"], default=None, help="目标加密交易所（默认读取当前配置）")
    p_cp.add_argument("--capital", type=float, default=55.0, help="初始模拟本金 USDT（默认 55.0 ≈ 400 CNY 微账户）")
    p_cp.add_argument("--profile", choices=["standard", "micro_challenge"], default="micro_challenge", help="风控配置画像")
    p_cp.add_argument("--interval", type=int, default=30, help="扫描与盯市周期秒数（默认 30 秒）")
    p_cp.add_argument("--once", action="store_true", help="仅执行一个完整周期后退出")

    args = parser.parse_args(argv)
    cmd = args.command

    if cmd == "console":
        from quant_system.cli_console import run_cli_console

        return run_cli_console(
            simple_mode=bool(args.simple),
            exec_command=args.exec_cmd,
            initial_lang=args.lang,
        )
    if cmd == "paper":
        return run(
            "paper",
            once=args.once,
            fake_data=args.fake_data,
            strategy=args.strategy,
            capital_usd=args.capital,
            venue=args.venue,
        )
    if cmd == "reset-paper":
        import shutil
        from datetime import datetime
        from quant_system.paths import (
            ALPHA_STATE_PATH,
            LOGS_DIR,
            PAPER_LEDGER_PATH,
            RUNTIME,
            STATUS_PATH,
            SWING_STATE_PATH,
        )
        from quant_system.runtime_config import load_runtime_config

        rt_cfg = load_runtime_config()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        arch_dir = RUNTIME / "paper_archive" / stamp
        moved = []
        if rt_cfg.market_track == "crypto_spot":
            c_root = PAPER_LEDGER_PATH.parents[1] / f"crypto_{rt_cfg.venue}"
            targets = (
                c_root / "paper" / "ledger.json",
                c_root / "status.json",
                c_root / "swing_state.json",
                c_root / "alpha_state.json",
            )
            eff_logs = c_root / "logs"
        else:
            targets = (PAPER_LEDGER_PATH, STATUS_PATH, SWING_STATE_PATH, ALPHA_STATE_PATH, PAPER_VALIDATION_PATH)
            eff_logs = LOGS_DIR
        for src in targets:
            if src.is_file():
                arch_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(arch_dir / src.name))
                moved.append(src.name)
        if eff_logs.is_dir():
            for log_f in sorted(eff_logs.glob("*.jsonl")):
                (arch_dir / "logs").mkdir(parents=True, exist_ok=True)
                shutil.move(str(log_f), str(arch_dir / "logs" / log_f.name))
                moved.append(f"logs/{log_f.name}")
        if moved:
            print(f"已将旧模拟盘文件归档至 {arch_dir}：{', '.join(moved)}")
        else:
            print("当前没有需要清理的旧模拟盘文件。")
        print(f"下次启动模拟盘将按设定虚拟本金 ${rt_cfg.paper_capital_usd:,.0f} 重新开始。")
        return 0
    if cmd == "live":
        from quant_system.config import settings_for_strategy

        live_cfg = settings_for_strategy(args.strategy, mode="live")
        ok, msg = check_live_gate(settings=live_cfg)
        print(msg)
        if not ok:
            return 2
        return run("live", once=False, fake_data=False, strategy=args.strategy, venue=args.venue)
    if cmd == "dashboard":
        from quant_system.runtime_config import load_runtime_config

        eff_port = args.port if args.port is not None else load_runtime_config().dashboard_port
        return serve(port=eff_port, open_browser=args.open)
    if cmd == "status":
        print(json.dumps(build_status_payload(), ensure_ascii=False, indent=2))
        return 0
    if cmd == "kill":
        path = enable_kill_switch("命令行手动触发紧急停止")
        print(f"紧急停止已激活：{path}")
        return 0
    if cmd == "resume":
        removed = disable_kill_switch()
        print("已解除紧急停止开关。" if removed else "当前未处于紧急停止状态。")
        return 0
    if cmd == "backtest":
        if args.mode in AUDIT_REGISTRY:
            import importlib

            return _print_audit(args.mode.upper(), importlib.import_module(AUDIT_REGISTRY[args.mode]).run_audit())
        from quant_system.backtest.runner import run_backtest

        res = run_backtest()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "validate-paper":
        res = validate_paper()
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0 if res.get("pass") else 1
    if cmd == "connect":
        from quant_system.tools.connect_schwab import main as connect_main

        return connect_main()
    if cmd == "smoke":
        return cmd_smoke()
    if cmd == "health":
        return cmd_health()
    if cmd == "collect-options":
        from quant_system.options.schwab_chain import DEFAULT_OPTION_WATCHLIST, collect_live_option_snapshots

        syms = args.symbols or list(DEFAULT_OPTION_WATCHLIST)
        snaps = collect_live_option_snapshots(syms, strike_count=args.strikes)
        print(json.dumps(snaps, ensure_ascii=False, indent=2))
        return 0
    if cmd == "scan-leaps":
        from dataclasses import asdict
        from quant_system.broker import schwab_oauth
        from quant_system.options.schwab_chain import parse_schwab_chain, scan_leaps_calls, summarize_surface

        out = []
        for sym in args.symbols:
            s = str(sym).strip().upper()
            resp = None
            err_msg = None
            for attempt in range(2):
                try:
                    resp = schwab_oauth.client().get_option_chain(s, strike_count=30)
                    err_msg = None
                    break
                except Exception as exc:  # noqa: BLE001
                    err_msg = type(exc).__name__
                    if attempt == 0:
                        schwab_oauth.reset_client()
                        continue
            if err_msg is not None or resp is None:
                out.append({"symbol": s, "error": f"连接失败: {err_msg or 'unknown'}"})
                continue
            if int(getattr(resp, "status_code", 0)) != 200:
                out.append({"symbol": s, "error": f"HTTP {getattr(resp, 'status_code', '?')}"})
                continue
            df = parse_schwab_chain(resp.json())
            surf = summarize_surface(df)
            cands = scan_leaps_calls(df, min_dte=120, max_dte=365, target_delta=0.80)
            out.append({
                "symbol": s,
                "spot": surf.underlying_price,
                "term_ratio_30_90": surf.term_ratio_30_90,
                "leaps_candidates": [asdict(c) for c in cands[:3]],
            })
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "scan-8k":
        from quant_system.altdata.sec_8k_reader import scan_8k_events

        res = scan_8k_events(args.symbols, use_deepseek=bool(args.deepseek))
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if cmd == "paper-options":
        from quant_system.options.paper_options import OptionsPaperBroker
        from quant_system.options.schwab_chain import (
            collect_live_option_snapshots,
            scan_put_credit_spreads,
            summarize_surface,
        )
        from quant_system.paths import PAPER_DIR

        snaps = collect_live_option_snapshots([args.symbol], strike_count=24)
        s0 = snaps[0] if snaps else {}
        ledger = PAPER_DIR / "options_ledger.json"
        broker = OptionsPaperBroker(ledger, initial_cash_usd=float(args.capital))
        term = s0.get("term_ratio_30_90")
        top_sp = s0.get("top_spread")
        action = "观望（期限结构倒挂/数据不足）"
        if not broker.open_spreads and term is not None and term < 1.0 and top_sp:
            max_risk = float(broker.free_cash_usd) * 0.25
            if float(top_sp["max_loss_usd"]) <= max_risk:
                sp = broker.open_put_credit_spread(
                    symbol=top_sp["symbol"],
                    expiration=top_sp["expiration"],
                    short_strike=float(top_sp["short_strike"]),
                    long_strike=float(top_sp["long_strike"]),
                    qty=1,
                    net_credit_per_share=float(top_sp["net_credit_nat"]),
                )
                broker.save()
                action = f"模拟开仓 1 张限定风险看跌信用价差 {sp.short_strike}/{sp.long_strike} ({sp.expiration})"
            else:
                action = f"观望（单张最大亏损 ${top_sp['max_loss_usd']:.0f} 超出 25% 风险预算 ${max_risk:.0f}）"
        elif broker.open_spreads:
            action = f"已有 {len(broker.open_spreads)} 笔未平仓模拟价差，维持监控"
        out = {
            "symbol": args.symbol.upper(),
            "term_ratio_30_90": term,
            "iv_30d": s0.get("iv_30d"),
            "skew_25d": s0.get("skew_25d"),
            "action": action,
            "free_cash_usd": broker.free_cash_usd,
            "locked_collateral_usd": broker.locked_collateral_usd,
            "open_spreads": len(broker.open_spreads),
        }
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "risk-radar":
        from quant_system.risk_radar import build_risk_radar_report, format_risk_radar_summary

        report = build_risk_radar_report(include_8k=not args.no_8k, use_deepseek=bool(args.deepseek))
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_risk_radar_summary(report))
        return 0
    if cmd == "h19-watchlist":
        from quant_system.paths import RISK_RADAR_PATH
        from quant_system.strategy.h19_watchlist import (
            format_h19_watchlist_summary,
            generate_h19_watchlist_live,
            generate_h19_watchlist_pre2025,
        )

        if args.source == "pre2025":
            report = generate_h19_watchlist_pre2025(top_k=args.top)
        else:
            report = generate_h19_watchlist_live(symbols=args.symbols, top_k=args.top)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            held_syms: list[str] = []
            if RISK_RADAR_PATH.is_file():
                try:
                    rd = json.loads(RISK_RADAR_PATH.read_text(encoding="utf-8"))
                    held_syms = [str(p.get("symbol") or "") for p in (rd.get("positions") or [])]
                except (OSError, json.JSONDecodeError):
                    held_syms = []
            print(format_h19_watchlist_summary(report, highlight_symbols=held_syms))
        return 0
    if cmd == "evolve-report":
        from quant_system.engine.evolution_report import build_evolution_report, format_evolution_summary

        report = build_evolution_report()
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
        else:
            print(format_evolution_summary(report))
        return 0
    if cmd == "crypto-paper":
        from quant_system.prism_core.alpha_x.crypto_runner import run_crypto_paper_daemon

        return run_crypto_paper_daemon(
            venue_id=args.venue,
            capital_usd=args.capital,
            risk_profile=args.profile,
            interval_seconds=args.interval,
            once=bool(args.once),
        )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
