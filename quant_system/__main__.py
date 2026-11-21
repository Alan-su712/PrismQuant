"""AI Quant 2.0 统一命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from quant_system.config import DEFAULT_STRATEGY_MODE, Settings
from quant_system.dashboard.server import DEFAULT_PORT, build_status_payload, serve
from quant_system.engine.paper_validation import validate_paper
from quant_system.engine.runner import disable_kill_switch, enable_kill_switch, run
from quant_system.paths import PAPER_VALIDATION_PATH

LIVE_CONFIRM_PHRASE = "我确认使用真实资金交易"
STRATEGY_CHOICES = ["core_index", "etf_dual_momentum", "intraday"]


def check_live_gate(
    *,
    validation_path: Path | None = None,
    settings: Settings | None = None,
    isatty_fn=None,
    read_line_fn=None,
) -> tuple[bool, str]:
    """实盘启动闸门：7 天模拟盘必须通过 + 资金上限 ≤ $100 + 交互式人工确认。"""
    cfg = settings or Settings()
    if cfg.capital_usd > 100.0:
        return False, f"拒绝启动实盘：当前资金配置 ${cfg.capital_usd:.2f} 超过试水上限 $100.00"
    val_file = Path(validation_path or PAPER_VALIDATION_PATH)
    if not val_file.is_file():
        return False, "拒绝启动实盘：尚未运行 validate-paper，缺少模拟盘验收结论"
    try:
        val = json.loads(val_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, "拒绝启动实盘：模拟盘验收报告无法读取"
    if not val.get("pass"):
        reasons = "；".join(val.get("reasons") or ["未通过"])
        return False, f"拒绝启动实盘：7 天模拟盘尚未通过验收（{reasons}）"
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="quant_system", description="AI Quant 2.0 控制台")
    sub = parser.add_subparsers(dest="command", required=True)

    p_paper = sub.add_parser("paper", help="运行分钟级实时模拟盘")
    p_paper.add_argument("--once", action="store_true", help="仅运行一个周期后退出")
    p_paper.add_argument("--fake-data", action="store_true", help="使用离线假行情演练一轮")
    p_paper.add_argument(
        "--strategy", choices=STRATEGY_CHOICES, default=DEFAULT_STRATEGY_MODE,
        help="策略模式（默认 core_index：SPY/QQQ 各 50%；其余两种均未通过研究验收）",
    )

    p_live = sub.add_parser("live", help="运行嘉信实盘（需先通过 7 天模拟验收与人工确认）")
    p_live.add_argument("--strategy", choices=STRATEGY_CHOICES, default=DEFAULT_STRATEGY_MODE)

    p_dash = sub.add_parser("dashboard", help="启动本机网页监控看板 (127.0.0.1:8770)")
    p_dash.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_dash.add_argument("--open", action="store_true", help="端口就绪后自动打开默认浏览器")

    sub.add_parser("status", help="查看当前系统状态摘要")
    sub.add_parser("kill", help="立即激活紧急停止开关 (KILL_SWITCH)")
    sub.add_parser("resume", help="解除紧急停止开关")
    p_bt = sub.add_parser("backtest", help="只读回测（不记录试验台账）")
    p_bt.add_argument("--mode", choices=["h2", "h1", "intraday"], default="h2")
    sub.add_parser("validate-paper", help="检验是否满足 7 天模拟盘验收标准")
    sub.add_parser("connect", help="重新授权嘉信 OAuth（打开浏览器完成登录）")
    sub.add_parser("smoke", help="只读查询一次 SPY 报价检查令牌是否有效")

    args = parser.parse_args(argv)
    cmd = args.command

    if cmd == "paper":
        return run("paper", once=args.once, fake_data=args.fake_data, strategy=args.strategy)
    if cmd == "live":
        ok, msg = check_live_gate()
        print(msg)
        if not ok:
            return 2
        return run("live", once=False, fake_data=False, strategy=args.strategy)
    if cmd == "dashboard":
        return serve(port=args.port, open_browser=args.open)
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
        if args.mode == "h2":
            from quant_system.backtest.etf_dual_momentum_audit import run_audit as h2_audit

            return _print_audit("H2", h2_audit())
        if args.mode == "h1":
            from quant_system.backtest.pit_momentum_audit import run_audit as h1_audit

            return _print_audit("H1", h1_audit())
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
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
