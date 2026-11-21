"""占位账户演练入口。没有实盘开关。"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from live_pilot.gate import PilotRefused, replay_drill, require_identity


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if any(arg.startswith("--live") for arg in args):
        print("拒绝运行：本入口没有实盘开关。")
        return 2
    if "--replay" in args:
        print(json.dumps(replay_drill(), ensure_ascii=False, indent=2))
        return 0
    account_hash = os.environ.get("AIQ_PILOT_ACCOUNT_HASH", "")
    symbol = os.environ.get("AIQ_PILOT_SYMBOL", "")
    try:
        require_identity(account_hash, symbol)
    except PilotRefused as error:
        print(str(error))
        return 2
    print("拒绝运行：只读连接尚未确认。不读取账户，不取行情，不发送订单。")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
