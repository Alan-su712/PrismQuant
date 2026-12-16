"""``pquant up`` 常驻监督工具（纯函数，便于单测）。

只负责“何时重启子进程 / 何时体面退出”的判定，不直接拉起进程，避免把
CLI 行为耦合进可测试的纯逻辑。
"""

from __future__ import annotations

import urllib.error
import urllib.request

RESTART_BASE_SECONDS = 2.0
RESTART_CAP_SECONDS = 60.0
MAX_RESTARTS = 6
# 正常退出码：0=用户主动停止；130=Ctrl+C 导致的终止。
GRACEFUL_EXIT_CODES = (0, 130)


def restart_delay(attempt: int) -> float:
    """指数退避：2s, 4s, 8s, 16s, 32s, 60s（封顶）。"""
    attempt = max(0, int(attempt))
    return min(RESTART_CAP_SECONDS, RESTART_BASE_SECONDS * (2**attempt))


def should_restart(exit_code: int | None, *, attempts: int = 0, max_restarts: int = MAX_RESTARTS) -> bool:
    """子进程非正常退出且仍在预算内时才重启。"""
    if exit_code is None:
        return False
    if int(attempts) >= int(max_restarts):
        return False
    return int(exit_code) not in GRACEFUL_EXIT_CODES


def probe_http(url: str, *, timeout: float = 1.5) -> bool:
    """探测本机看板是否仍能响应（任何 HTTP 响应——含本地管理员认证 401——均视为存活；强制直连绕过系统代理）。"""
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url, timeout=max(0.1, float(timeout))) as resp:  # noqa: S310 - 仅本机回环地址
            return 100 <= int(getattr(resp, "status", 200)) < 600
    except urllib.error.HTTPError as exc:
        return 100 <= int(getattr(exc, "code", 0)) < 600
    except (urllib.error.URLError, OSError, ValueError):
        return False


__all__ = [
    "GRACEFUL_EXIT_CODES",
    "MAX_RESTARTS",
    "RESTART_BASE_SECONDS",
    "RESTART_CAP_SECONDS",
    "probe_http",
    "restart_delay",
    "should_restart",
]
