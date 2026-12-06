"""Init-style multi-role process supervisor for the local Lumen OS stack.

设计目标（v0.11.0 M1）：

* 一个 ``pquant up`` 进程作为“init”，统一拉起/监督多个角色（看板、模拟盘、
  可选加密模拟盘），而不是把子进程生命周期散落在 CLI 分支里；
* 角色状态落盘到 ``.runtime/quant_system/services.json``，因此另一个终端里的
  ``pquant service status/stop/logs`` 可以查询与体面停止；
* 纯本地、无网络依赖、无第三方包；判定逻辑（退避重启）复用
  :mod:`quant_system.ops.supervisor`，便于 hermetic 单测。

诚实的边界：这是“本机进程监督”，不是容器级隔离；插件/策略沙箱属于 M2。
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from quant_system.ops.supervisor import MAX_RESTARTS, probe_http, restart_delay, should_restart

STATE_SCHEMA = 1
STATE_FILE = "services.json"
LOG_DIR = "logs"


def default_app_dir() -> Path:
    """仓库根目录（从源码运行时）或当前工作目录。"""
    return Path(__file__).resolve().parents[2]


def runtime_dir(app_dir: str | Path | None = None) -> Path:
    root = Path(app_dir) if app_dir else default_app_dir()
    return root / ".runtime" / "quant_system"


def state_path(app_dir: str | Path | None = None) -> Path:
    return runtime_dir(app_dir) / STATE_FILE


def log_dir(app_dir: str | Path | None = None) -> Path:
    return runtime_dir(app_dir) / LOG_DIR


def role_pid_path(app_dir: str | Path | None, name: str) -> Path:
    return runtime_dir(app_dir) / f"{name}.pid"


@dataclass(frozen=True)
class ServiceSpec:
    """一个可被 init 监督的角色。"""

    name: str
    argv: Sequence[str]
    env: tuple[tuple[str, str], ...] = ()
    restartable: bool = False
    description: str = ""


@dataclass
class ServiceState:
    name: str
    pid: int | None = None
    status: str = "pending"  # pending / running / stopped / exited / failed
    started_at: float | None = None
    restarts: int = 0
    exit_code: int | None = None
    log_path: str = ""
    attached: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "pid": self.pid,
            "status": self.status,
            "started_at": self.started_at,
            "restarts": self.restarts,
            "exit_code": self.exit_code,
            "log_path": self.log_path,
            "attached": self.attached,
        }


def pid_alive(pid: int | None) -> bool:
    """跨平台判断 pid 是否仍存活（不做信号级打探，避免副作用）。"""
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if os.name == "nt":  # pragma: no cover - Windows 分支由集成冒烟覆盖
        try:
            import ctypes
            from ctypes import wintypes

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                exit_code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                # 259 = STILL_ACTIVE；已退出但对象尚未回收的进程不能被当作存活。
                return bool(ok) and int(exit_code.value) == 259
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001 - 探测失败时按“不存活”处理
            return False
    try:
        os.kill(value, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_pid(path: Path, pid: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(int(pid)), encoding="utf-8")


def read_state(app_dir: str | Path | None = None) -> dict[str, Any]:
    """读取落盘的服务状态（不存在/损坏时返回空快照）。"""
    path = state_path(app_dir)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema": STATE_SCHEMA, "app_dir": str(app_dir or default_app_dir()), "services": {}}
    if not isinstance(raw, dict) or raw.get("schema") != STATE_SCHEMA:
        return {"schema": STATE_SCHEMA, "app_dir": str(app_dir or default_app_dir()), "services": {}}
    raw.setdefault("services", {})
    return raw


def render_status_text(snapshot: Mapping[str, Any]) -> str:
    lines = ["角色            状态      PID     重启  日志"]
    services = snapshot.get("services") or {}
    if not services:
        lines.append("（无服务记录：先运行 `pquant up`）")
        return "\n".join(lines)
    for name, info in sorted(services.items()):
        if not isinstance(info, dict):
            continue
        lines.append(
            f"{name:<14} {str(info.get('status', '?')):<8} {str(info.get('pid') or '-'):<7} "
            f"{str(info.get('restarts', 0)):<4} {info.get('log_path') or '-'}"
        )
    updated = snapshot.get("updated_utc")
    if updated:
        lines.append(f"（更新于 {updated} UTC）")
    return "\n".join(lines)


class InitSupervisor:
    """最小可用的 init 进程：拉起、轮询、重启、停止、落盘。"""

    def __init__(
        self,
        *,
        app_dir: str | Path | None = None,
        popen: Callable[..., subprocess.Popen] | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.app_dir = Path(app_dir) if app_dir else default_app_dir()
        self._popen = popen or subprocess.Popen
        self._clock = clock
        self._procs: dict[str, subprocess.Popen] = {}
        self._states: dict[str, ServiceState] = {}
        self._specs: dict[str, ServiceSpec] = {}
        log_dir(self.app_dir).mkdir(parents=True, exist_ok=True)

    # ---- 生命周期 -------------------------------------------------
    def start(self, spec: ServiceSpec, *, attach: bool = True) -> ServiceState:
        self._specs[spec.name] = spec
        if spec.name in self._procs and self._procs[spec.name].poll() is None:
            return self._states[spec.name]
        if attach:
            existing = _read_pid(role_pid_path(self.app_dir, spec.name))
            if existing and pid_alive(existing):
                state = ServiceState(
                    name=spec.name,
                    pid=existing,
                    status="running",
                    started_at=self._clock(),
                    log_path=str(self._log_path(spec.name)),
                    attached=True,
                )
                self._states[spec.name] = state
                return state
        target = self._log_path(spec.name)
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in spec.env})
        target.parent.mkdir(parents=True, exist_ok=True)
        log_handle = open(target, "a", encoding="utf-8", buffering=1)  # noqa: SIM115 - 子进程生命周期内持有
        try:
            proc = self._popen(list(spec.argv), env=env, stdout=log_handle, stderr=subprocess.STDOUT)
        finally:
            log_handle.close()
        self._procs[spec.name] = proc
        state = ServiceState(
            name=spec.name,
            pid=int(proc.pid),
            status="running",
            started_at=self._clock(),
            log_path=str(target),
        )
        self._states[spec.name] = state
        _write_pid(role_pid_path(self.app_dir, spec.name), int(proc.pid))
        self.persist()
        return state

    def poll(self) -> list[ServiceState]:
        for name, proc in self._procs.items():
            state = self._states.get(name)
            if state is None or proc.poll() is None:
                continue
            state.exit_code = int(proc.returncode or 0)
            if state.status == "running":
                state.status = "exited" if state.exit_code else "stopped"
            try:
                role_pid_path(self.app_dir, name).unlink(missing_ok=True)
            except OSError:
                pass
        self.persist()
        return list(self._states.values())

    def restart(self, spec: ServiceSpec, *, timestamp: float | None = None) -> tuple[ServiceState, float]:
        """按退避策略重启（调用方负责 sleep，保持本类可测）。"""
        state = self._states.get(spec.name) or ServiceState(name=spec.name)
        delay = restart_delay(state.restarts)
        state.restarts += 1
        state.status = "pending"
        state.exit_code = None
        state.attached = False
        state.started_at = float(timestamp if timestamp is not None else self._clock())
        new_state = self.start(spec, attach=False)
        new_state.restarts = state.restarts
        self._states[spec.name] = new_state
        return new_state, delay

    def stop(self, name: str, *, timeout: float = 5.0) -> ServiceState:
        state = self._states.get(name) or ServiceState(name=name)
        proc = self._procs.pop(name, None)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
            except OSError:
                pass
            try:
                proc.wait(timeout=max(0.1, float(timeout)))
            except Exception:  # noqa: BLE001 - 超时强制结束
                try:
                    proc.kill()
                except OSError:
                    pass
            state.exit_code = int(proc.returncode or 0)
        elif proc is None and state.pid:
            terminate_pid(state.pid)
        state.status = "stopped"
        state.pid = None
        self._states[name] = state
        try:
            role_pid_path(self.app_dir, name).unlink(missing_ok=True)
        except OSError:
            pass
        self.persist()
        return state

    def stop_all(self) -> list[ServiceState]:
        names = sorted(set(self._states) | set(self._procs))
        return [self.stop(name) for name in names]

    def state(self, name: str) -> ServiceState | None:
        return self._states.get(name)

    # ---- 查询/落盘 ------------------------------------------------
    def status(self) -> dict[str, Any]:
        snapshot = {
            "schema": STATE_SCHEMA,
            "updated_utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(self._clock())),
            "app_dir": str(self.app_dir),
            "services": {name: state.as_dict() for name, state in sorted(self._states.items())},
        }
        return snapshot

    def persist(self) -> Path:
        path = state_path(self.app_dir)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.status(), ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return path

    def log_path(self, name: str) -> Path:
        return self._log_path(name)

    def _log_path(self, name: str) -> Path:
        return log_dir(self.app_dir) / f"{name}.log"

    # ---- 供 CLI 循环使用 ------------------------------------------
    def healthy(self, name: str) -> bool:
        state = self._states.get(name)
        if state is None or state.status != "running":
            return False
        if state.restartable:
            return probe_http(f"http://127.0.0.1:{self._port_of(name)}/api/status", timeout=1.0)
        return True

    def _port_of(self, name: str) -> int:
        env = dict(self._specs[name].env) if name in self._specs else {}
        return int(env.get("PRISMQUANT_PORT", "8770"))


def terminate_pid(pid: int, *, force: bool = False) -> bool:
    """停止一个已脱离父进程的 pid（跨平台，失败返回 False）。"""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if not pid_alive(value):
        return True
    if os.name == "nt":  # pragma: no cover - 由集成冒烟覆盖
        # Windows 下控制台子进程无法通过 taskkill 无 /F 优雅结束（会报
        # “can only be terminated forcefully”），因此统一强制终止；状态已先落盘。
        cmd = ["taskkill", "/PID", str(value), "/T", "/F"]
        try:
            result = subprocess.run(cmd, capture_output=True, check=False)
            return result.returncode == 0 or not pid_alive(value)
        except OSError:
            return False
    try:
        os.kill(value, signal.SIGTERM)
        return True
    except OSError:
        return False


def stop_from_state(app_dir: str | Path | None = None, *, force: bool = False) -> dict[str, Any]:
    """读取落盘状态并停止其中仍存活的角色（供 `pquant service stop` 使用）。"""
    snapshot = read_state(app_dir)
    services = snapshot.get("services") or {}
    stopped: list[str] = []
    alive: list[str] = []
    for name, info in services.items():
        if not isinstance(info, dict):
            continue
        pid = info.get("pid")
        if pid and pid_alive(int(pid)):
            alive.append(str(name))
            if terminate_pid(int(pid), force=force):
                stopped.append(str(name))
        try:
            role_pid_path(app_dir, str(name)).unlink(missing_ok=True)
        except OSError:
            pass
        info["status"] = "stopped"
        info["pid"] = None
    snapshot["updated_utc"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    try:
        path = state_path(app_dir)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass
    return {"alive": alive, "stopped": stopped, "services": services}


def build_default_specs(
    *,
    port: int = 8770,
    crypto: bool = False,
    strategy: str | None = None,
    capital: float | None = None,
    open_browser: bool = False,
    python: str | None = None,
) -> list[ServiceSpec]:
    """`pquant up` 的默认角色集合（看板 + 模拟盘）。"""
    exe = python or sys.executable
    dash_argv = [exe, "-m", "prismquant", "dashboard", "--port", str(port)]
    if open_browser:
        dash_argv.append("--open")
    if crypto:
        paper_argv = [exe, "-m", "prismquant", "crypto-paper", "--interval", "30"]
    else:
        paper_argv = [exe, "-m", "prismquant", "paper"]
        if strategy:
            paper_argv.extend(["--strategy", str(strategy)])
        if capital is not None:
            paper_argv.extend(["--capital", str(capital)])
    return [
        ServiceSpec(
            name="dashboard",
            argv=dash_argv,
            env=(("PRISMQUANT_PORT", str(port)),),
            restartable=True,
            description="本地看板",
        ),
        ServiceSpec(name="paper", argv=paper_argv, description="模拟盘引擎"),
    ]


def cli_service(args: Any) -> int:
    """`pquant service status|stop|logs` 的实现（不依赖运行中的 init 进程）。"""
    app_dir = Path(getattr(args, "app_dir", None) or default_app_dir())
    action = str(getattr(args, "action", "status") or "status").strip().lower()
    if action == "status":
        snapshot = read_state(app_dir)
        if bool(getattr(args, "json", False)):
            print(json.dumps(snapshot, ensure_ascii=False, indent=2))
        else:
            print(render_status_text(snapshot))
        return 0
    if action == "stop":
        result = stop_from_state(app_dir, force=bool(getattr(args, "force", False)))
        if bool(getattr(args, "json", False)):
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            if not result["alive"]:
                print("没有仍存活的本地服务（状态已标记为 stopped）。")
            else:
                print(f"已停止：{', '.join(result['stopped']) or '（无）'}（存活：{', '.join(result['alive'])}）")
        return 0
    if action == "logs":
        name = str(getattr(args, "name", None) or "").strip()
        if not name:
            print("用法：pquant service logs --name <dashboard|paper> [--tail N]")
            return 2
        path = log_dir(app_dir) / f"{name}.log"
        if not path.exists():
            print(f"日志不存在：{path}")
            return 1
        tail = int(getattr(args, "tail", 60) or 60)
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        print("\n".join(lines[-max(1, tail) :]))
        return 0
    print(f"未知 service 动作：{action}")
    return 2


def run_up(
    *,
    port: int = 8770,
    no_open: bool = False,
    strategy: str | None = None,
    capital: float | None = None,
    crypto: bool = False,
    no_restart: bool = False,
) -> int:
    """`pquant up` 的 init 循环：看板 + 模拟盘，崩溃退避重启、健康探测、体面退出。"""
    import socket
    import webbrowser

    url = f"http://127.0.0.1:{port}/"

    def _port_ready(timeout_s: float) -> bool:
        deadline = time.monotonic() + max(0.2, float(timeout_s))
        while time.monotonic() < deadline:
            try:
                with socket.create_connection(("127.0.0.1", int(port)), timeout=0.3):
                    return True
            except OSError:
                time.sleep(0.2)
        return False

    specs = {
        spec.name: spec
        for spec in build_default_specs(
            port=port,
            crypto=crypto,
            strategy=strategy,
            capital=capital,
            open_browser=not no_open,
        )
    }
    supervisor = InitSupervisor()
    owns_dashboard = False
    return_code = 0
    health_misses = 0
    next_health_check = time.monotonic() + 15.0
    try:
        if _port_ready(0.5):
            print(f"[1/2] 检测到 PrismQuant 看板已在 {url} 运行。")
            if not no_open:
                webbrowser.open(url)
        else:
            print(f"[1/2] 正在后台启动 PrismQuant 网页看板 ({url})...")
            supervisor.start(specs["dashboard"])
            owns_dashboard = True
            if not _port_ready(6.0):
                print(f"[看板] 端口 {port} 在 6s 内未就绪；继续运行模拟盘，稍后请手动检查 {url}")
        if crypto:
            print("[2/2] 正在启动 PrismCore Alpha-X 7×24 加密合约模拟盘引擎（按 Ctrl+C 退出）...")
        else:
            print("[2/2] 正在启动 PrismQuant 模拟盘主引擎（按 Ctrl+C 退出）...")
        supervisor.start(specs["paper"])
        while True:
            time.sleep(0.4)
            supervisor.poll()
            dashboard = supervisor.state("dashboard")
            if owns_dashboard and dashboard is not None and dashboard.status == "exited":
                if not no_restart and should_restart(dashboard.exit_code, attempts=dashboard.restarts):
                    delay = restart_delay(dashboard.restarts)
                    attempt = dashboard.restarts + 1
                    print(
                        f"[看板] 异常退出 (code={dashboard.exit_code})，{delay:.0f}s 后自动重启"
                        f"（第 {attempt}/{MAX_RESTARTS} 次）...",
                        flush=True,
                    )
                    time.sleep(delay)
                    supervisor.restart(specs["dashboard"])
                    health_misses = 0
                    if not _port_ready(6.0):
                        print(f"[看板] 重启后端口未就绪：{url}", flush=True)
                else:
                    owns_dashboard = False
                    print(
                        f"[看板] 已退出 (code={dashboard.exit_code})，停止自动重启；模拟盘继续运行。",
                        flush=True,
                    )
            if owns_dashboard and time.monotonic() >= next_health_check:
                next_health_check = time.monotonic() + 15.0
                dashboard = supervisor.state("dashboard")
                if dashboard is not None and dashboard.status == "running":
                    if probe_http(f"{url}api/status", timeout=1.0):
                        health_misses = 0
                    else:
                        health_misses += 1
                        if health_misses == 3:
                            print(f"[看板] 连续 3 次健康检查失败：{url}api/status", flush=True)
                            health_misses = 0
            paper = supervisor.state("paper")
            if paper is not None and paper.status in ("exited", "stopped"):
                return_code = int(paper.exit_code or 0)
                break
    except KeyboardInterrupt:
        print("\n已安全停止模拟盘引擎。")
    finally:
        supervisor.stop_all()
    return return_code


__all__ = [
    "InitSupervisor",
    "ServiceSpec",
    "ServiceState",
    "build_default_specs",
    "cli_service",
    "default_app_dir",
    "log_dir",
    "pid_alive",
    "read_state",
    "render_status_text",
    "role_pid_path",
    "run_up",
    "state_path",
    "stop_from_state",
    "terminate_pid",
]
