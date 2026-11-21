"""本地旧策略模拟回放；研究笔记只保存在本机，不调用外部模型。"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import update_equity_data as data

ROOT = Path(r"F:\AI Quant")
CONFIGS = [
    ROOT / "Lean" / "Launcher" / "config.json",
    ROOT / "Lean" / "Launcher" / "bin" / "Debug" / "config.json",
]
LAUNCHER = ROOT / "Lean" / "Launcher" / "bin" / "Debug"
DOTNET = Path(r"C:\Program Files\dotnet\dotnet.exe")
LOG_DIR = ROOT / "console" / "daily_logs"
PRESERVE_LOG = LAUNCHER / "AdaptiveLibraryBacktest-backtest-log.txt"
MODELS = {"deepseek-flash"}
FINISHED_RE = re.compile(
    r"Local paper replay finished (\d{4}-\d{2}-\d{2})\. Equity ([0-9.]+)\. Cash ([0-9.]+)\. Holdings ([0-9.]+)\."
)
LEARN_RE = re.compile(r"Learn (\d{4}-\d{2}-\d{2}) next (.+?) sharpe (\S+) eligible (\d+)/6")


def log(message: str) -> None:
    print(message, flush=True)


def common_end() -> str:
    ends = []
    for ticker in data.TICKERS:
        _name, lines = data.read_bars(ticker)
        ends.append(data.parse_bar(lines[-1])[0])
    day = min(ends)
    return f"{day[:4]}-{day[4:6]}-{day[6:]}"


def set_paper_end(day: str) -> None:
    for path in CONFIGS:
        text = path.read_text(encoding="utf-8")
        updated, count = re.subn(
            r'("paper-replay-end"\s*:\s*")\d{4}-\d{2}-\d{2}(")',
            rf"\g<1>{day}\2",
            text,
            count=1,
        )
        if count != 1:
            raise RuntimeError(f"paper-replay-end was not found once in {path}")
        if updated != text:
            path.write_text(updated, encoding="utf-8")
            log(f"paper-replay-end -> {day} ({path.parent.name})")


def preserve_backtest_log() -> None:
    source = LAUNCHER / "AdaptiveLibraryBacktest-log.txt"
    if PRESERVE_LOG.exists() or not source.exists():
        return
    text = source.read_text(encoding="utf-8", errors="replace")
    if "Local paper replay finished" in text:
        return
    shutil.copy2(source, PRESERVE_LOG)
    log(f"preserved backtest log {PRESERVE_LOG.name}")


def run_paper(day: str) -> Path:
    preserve_backtest_log()
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    path = LOG_DIR / f"{day}-{stamp}-adaptive-paper.log"
    command = [
        str(DOTNET),
        ".\\QuantConnect.Lean.Launcher.dll",
        "--environment=live-paper-local",
        "--algorithm-type-name=AdaptiveLibraryBacktest",
        "--close-automatically=true",
    ]
    log("paper replay start")
    with path.open("w", encoding="utf-8", errors="replace") as handle:
        completed = subprocess.run(
            command,
            cwd=LAUNCHER,
            stdout=handle,
            stderr=subprocess.STDOUT,
            timeout=1800,
            check=False,
        )
    log(f"paper exit {completed.returncode}")
    if completed.returncode != 0:
        raise RuntimeError(f"paper replay failed with exit {completed.returncode}")
    return path


def parse_paper(path: Path) -> dict:
    finished = None
    learns = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        match = FINISHED_RE.search(line)
        if match:
            finished = match.groups()
        learn = LEARN_RE.search(line)
        if learn:
            learns.append(
                {
                    "date": learn.group(1),
                    "book": learn.group(2),
                    "shadowSharpe": learn.group(3),
                    "eligible": learn.group(4),
                }
            )
    if finished is None:
        raise RuntimeError("paper log has no finished equity line")
    if not learns:
        raise RuntimeError("paper log has no Learn line")
    return {
        "session": finished[0],
        "equity": finished[1],
        "cash": finished[2],
        "holdings": finished[3],
        "lastLearn": learns[-1],
        "learnCount": len(learns),
    }


def write_note(summary: dict, model: str | None = None) -> str:
    note_path = LOG_DIR / (str(summary["session"]) + "-note.md")
    note_path.write_text(
        "# " + str(summary["session"]) + " 本地模拟记录\n\n"
        "本次记录仅保存在本机。外部模型调用只用于审阅匿名研究假设，"
        "不会发送模拟账户权益、现金或持仓。\n",
        encoding="utf-8",
    )
    log("local note " + note_path.name)
    return "local-only"

def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)
    return True


def acquire_run_lock() -> bool:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    lock = LOG_DIR / "run.lock"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
    for _ in range(2):
        try:
            fd = os.open(lock, flags)
        except FileExistsError:
            try:
                pid = int(lock.read_text(encoding="utf-8").split()[0])
            except (OSError, ValueError, IndexError):
                pid = 0
            if pid_alive(pid):
                return False
            try:
                lock.unlink()
            except OSError:
                return False
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(f"{os.getpid()}\n")
        return True
    return False


def release_run_lock() -> None:
    lock = LOG_DIR / "run.lock"
    try:
        pid = int(lock.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return
    if pid == os.getpid():
        try:
            lock.unlink()
        except OSError:
            pass


def already_ran(day: str) -> bool:
    latest = LOG_DIR / "latest.json"
    if not latest.exists():
        return False
    try:
        previous = json.loads(latest.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return False
    return previous.get("session") == day and previous.get("paper") == "ok"


def main() -> int:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    if not acquire_run_lock():
        log("another run is active")
        return 0
    try:
        return run_daily()
    finally:
        release_run_lock()


def run_daily() -> int:
    log("update daily bars")
    data.main()
    day = common_end()
    log(f"common end {day}")
    if already_ran(day):
        log(f"already replayed {day}")
        return 0
    set_paper_end(day)
    paper_log = run_paper(day)
    summary = parse_paper(paper_log)
    summary["paper"] = "ok"
    summary["paperLog"] = str(paper_log)
    summary["note"] = write_note(summary)
    summary["writtenAt"] = datetime.now().isoformat(timespec="seconds")
    (LOG_DIR / "latest.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    learn = summary["lastLearn"]
    log(
        f"done {summary['session']} equity {summary['equity']} "
        f"next {learn['book']} note {summary['note']}"
    )
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        log(f"FAILED {type(error).__name__}: {error}")
        sys.exit(1)
