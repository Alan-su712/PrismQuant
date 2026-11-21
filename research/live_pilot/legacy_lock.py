"""旧实盘下单的默认锁。解锁值不写入报告、日志或测试输出。"""

from __future__ import annotations

import os
import sys

ENV_NAME = "AIQ_LEGACY_LIVE_UNLOCK"
FLAG = "--aiq-legacy-live-unlock"
_VALUE = "k7-legacy-live-door-4e91c0"


class LegacyLiveLocked(RuntimeError):
    """默认拒绝。不是券商返回的拒单。"""


def unlocked(argv: list[str] | None = None) -> bool:
    args = sys.argv if argv is None else argv
    if os.environ.get(ENV_NAME) != _VALUE:
        return False
    return FLAG in args


def refuse_legacy_live(action: str, argv: list[str] | None = None) -> None:
    if unlocked(argv):
        return
    raise LegacyLiveLocked(
        f"默认拒绝：{action}。需要环境变量 {ENV_NAME} 与命令行参数 {FLAG} 同时具备。"
        "当前未解除，不会发送、修改或撤销订单。"
    )
