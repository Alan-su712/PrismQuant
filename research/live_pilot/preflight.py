"""对账前的只读预检。本模块不停用任务，也不结束进程。"""

from __future__ import annotations

BLOCKED_TASKS = ("AIQuant-V47-Forward", "AIQuant-Console")
BLOCKED_MARKERS = ("serve_console.py", "v47_forward_paper.py")
BLOCKING_STATES = {"Ready", "Running"}


class PreflightRefused(RuntimeError):
    pass


def evaluate(task_states: dict[str, str], command_lines: list[str]) -> None:
    reasons = []
    for name in BLOCKED_TASKS:
        state = str(task_states.get(name) or "")
        if state in BLOCKING_STATES:
            reasons.append(f"计划任务 {name} 状态为 {state}")
    for command in command_lines:
        for marker in BLOCKED_MARKERS:
            if marker in str(command):
                reasons.append(f"有进程的命令行含 {marker}")
                break
    if reasons:
        detail = "；".join(reasons)
        raise PreflightRefused("拒绝运行。请先停用。本工具不停用。 " + detail)


def live_snapshot() -> tuple[dict[str, str], list[str]]:
    """只读当前任务状态和进程命令行。失败时当作未知，由调用方拒绝。"""
    import subprocess
    states = {name: "" for name in BLOCKED_TASKS}
    commands: list[str] = []
    try:
        script = (
            "Get-ScheduledTask -TaskName 'AIQuant-V47-Forward','AIQuant-Console' "
            "| ForEach-Object { $_.TaskName + '|' + $_.State }"
        )
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        for line in (completed.stdout or "").splitlines():
            if "|" not in line:
                continue
            name, state = line.split("|", 1)
            states[name.strip()] = state.strip()
    except (OSError, subprocess.SubprocessError):
        states = {name: "Unknown" for name in BLOCKED_TASKS}
    try:
        import subprocess
        completed = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-CimInstance Win32_Process | ForEach-Object { $_.CommandLine }"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        for line in (completed.stdout or "").splitlines():
            if any(marker in line for marker in BLOCKED_MARKERS):
                commands.append(line)
    except (OSError, subprocess.SubprocessError):
        commands = []
    return states, commands
