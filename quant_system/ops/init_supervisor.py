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
import re
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Sequence

from quant_system.io_utils import FileLock
from quant_system.ops.supervisor import MAX_RESTARTS, probe_http, restart_delay, should_restart

STATE_SCHEMA = 1
STATE_FILE = "services.json"
LOG_DIR = "logs"


def _atomic_write_json(path: Path, payload: Mapping[str, Any], *, retries: int = 5) -> Path:
    """同目录临时文件原子写入 JSON，并在 Windows 瞬时文件锁下短暂重试。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
        last_err: OSError | None = None
        for attempt in range(max(1, int(retries))):
            try:
                os.replace(tmp_name, path)
                return path
            except PermissionError as exc:
                last_err = exc
                time.sleep(0.02 * (attempt + 1))
            except OSError as exc:
                last_err = exc
                time.sleep(0.02 * (attempt + 1))
        if last_err is not None:
            raise last_err
        return path
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def default_app_dir() -> Path:
    """仓库根目录（从源码运行时）或当前工作目录。"""
    return Path(__file__).resolve().parents[2]


def runtime_dir(app_dir: str | Path | None = None) -> Path:
    default_root = default_app_dir()
    if app_dir is None or Path(app_dir).resolve() == default_root.resolve():
        from quant_system.paths import resolve_runtime_root

        return resolve_runtime_root(default_root)
    return Path(app_dir) / ".runtime" / "quant_system"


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
    status: str = "pending"  # pending / running / stopped / exited / failed / stop_failed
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

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.restype = wintypes.HANDLE
            kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel32.OpenProcess(0x1000, False, value)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                # 只有无效进程号可视为已退出，权限不足不能据此清除跟踪记录。
                return ctypes.get_last_error() != 87
            try:
                exit_code = wintypes.DWORD()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
                # 259 = STILL_ACTIVE；已退出但对象尚未回收的进程不能被当作存活。
                return not ok or int(exit_code.value) == 259
            finally:
                kernel32.CloseHandle(handle)
        except OSError:
            return True
    try:
        os.kill(value, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _process_cmdline(pid: int) -> str:
    """读取目标进程完整命令行（小写）；任何失败返回空串，由调用方 Fail-Closed 处理。"""
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class _UnicodeString(ctypes.Structure):
                _fields_ = [
                    ("Length", wintypes.USHORT),
                    ("MaximumLength", wintypes.USHORT),
                    ("Buffer", ctypes.c_void_p),
                ]

            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            ntdll = ctypes.windll.ntdll  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return ""
            try:
                # 60 = ProcessCommandLineInformation（仅需 PROCESS_QUERY_LIMITED_INFORMATION）
                need = wintypes.ULONG(0)
                ntdll.NtQueryInformationProcess(handle, 60, None, 0, ctypes.byref(need))
                if need.value <= 0:
                    return ""
                buf = ctypes.create_string_buffer(need.value)
                if ntdll.NtQueryInformationProcess(handle, 60, buf, need, ctypes.byref(need)) != 0:
                    return ""
                us = _UnicodeString.from_buffer(buf)
                if not us.Buffer or not us.Length:
                    return ""
                return ctypes.wstring_at(us.Buffer, us.Length // 2).lower()
            finally:
                kernel32.CloseHandle(handle)
        except Exception:  # noqa: BLE001
            return ""
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
    except (OSError, ValueError):
        return ""
    return raw.replace(b"\x00", b" ").decode("utf-8", errors="ignore").strip().lower()


_PQ_MODULE_RE = re.compile(r"(?:^|\s)-m\s+\"?(?:prismquant|quant_system)\"?(?:\s|$)")


def _is_prismquant_process_pid(pid: int | None) -> bool:
    """防 OS PID 复用误认/误杀：仅当命令行确为 `-m prismquant|quant_system` 启动时返回 True；读不到一律 Fail-Closed。"""
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    return bool(_PQ_MODULE_RE.search(_process_cmdline(value)))


def _process_matches_role(pid: int | None, role: str) -> bool:
    """核验命令行中的服务角色子命令与目标角色一致（crypto 单市场模式下 `paper` 角色实际运行 `crypto-paper`）。"""
    try:
        value = int(pid or 0)
    except (TypeError, ValueError):
        return False
    return value > 0 and _cmdline_matches_role(_process_cmdline(value), role)


def _cmdline_matches_role(command: str, role: str) -> bool:
    token = re.escape(str(role or "").strip().lower().replace("_", "-"))
    if not token:
        return False
    pattern = rf"(?:^|\s)-m\s+\"?(?:prismquant|quant_system)\"?\s+\"?(?:crypto-)?{token}\"?(?:\s|$)"
    return bool(re.search(pattern, command))


def _read_pid(path: Path) -> int | None:
    try:
        return int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _write_pid(path: Path, pid: int) -> None:
    with FileLock(path.parent / "services.lock"):
        path.write_text(str(int(pid)), encoding="utf-8")


def _clear_pid(path: Path, pid: int | None) -> None:
    if pid:
        with FileLock(path.parent / "services.lock"):
            if _read_pid(path) == pid:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass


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


def _save_state(app_dir: str | Path | None, snapshot: dict[str, Any]) -> Path:
    path = state_path(app_dir)
    with FileLock(path.parent / "services.lock"):
        # 旧监督器退出时不能覆盖其他监督器已登记的新进程。
        services = dict(snapshot.get("services") or {})
        for name, previous in (read_state(app_dir).get("services") or {}).items():
            if not isinstance(previous, dict) or not previous.get("pid"):
                continue
            if services.get(name, {}).get("pid") == previous["pid"]:
                continue
            current = _read_pid(role_pid_path(app_dir, name))
            if current == previous["pid"] and pid_alive(current):
                services[name] = previous
        return _atomic_write_json(path, {**snapshot, "services": services})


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
        self._adopted: dict[str, Any] = {}
        self._states: dict[str, ServiceState] = {}
        self._specs: dict[str, ServiceSpec] = {}
        self._next_restart_at: dict[str, float] = {}
        log_dir(self.app_dir).mkdir(parents=True, exist_ok=True)

    # ---- 生命周期 -------------------------------------------------
    def adopt(self, spec: ServiceSpec, pid: int) -> None:
        """交接时只接管已核实的实例。保留原进程句柄以区分退出码和复用的进程号。"""
        import _winapi

        handle = subprocess.Handle(_winapi.OpenProcess(0x101000, False, pid))
        expected = subprocess.list2cmdline(spec.argv[1:]).lower()
        previous = self._adopted.get(spec.name)
        if ((spec.name in self._states and previous is None)
                or (previous is not None and self._states[spec.name].pid != pid
                    and _winapi.WaitForSingleObject(previous, 0) != _winapi.WAIT_OBJECT_0)
                or _read_pid(role_pid_path(self.app_dir, spec.name)) != pid
                or not _process_matches_role(pid, spec.name)
                or not _process_cmdline(pid).endswith(" " + expected)
                or _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_TIMEOUT):
            handle.Close()
            raise RuntimeError("服务身份不匹配，取消交接")
        if previous is not None:
            previous.Close()
        self._adopted[spec.name] = handle
        self._specs[spec.name] = spec
        self._states[spec.name] = ServiceState(
            name=spec.name, pid=pid, status="running", attached=True,
            started_at=self._clock(), log_path=str(self._log_path(spec.name)),
        )

    def start(self, spec: ServiceSpec, *, attach: bool = True) -> ServiceState:
        # 同一角色从检查到登记只允许一个启动者，其他角色仍可并行。
        with FileLock(role_pid_path(self.app_dir, spec.name).with_suffix(".start.lock")):
            return self._start_locked(spec, attach=attach)

    def _start_locked(self, spec: ServiceSpec, *, attach: bool) -> ServiceState:
        self._specs[spec.name] = spec
        if spec.name in self._procs and self._procs[spec.name].poll() is None:
            return self._states[spec.name]
        existing = _read_pid(role_pid_path(self.app_dir, spec.name))
        svc_info = (read_state(self.app_dir).get("services") or {}).get(spec.name)
        saved = svc_info.get("pid") if isinstance(svc_info, dict) else None
        for candidate in (existing, saved):
            try:
                existing = int(candidate or 0)
            except (TypeError, ValueError):
                continue
            if existing <= 0 or not pid_alive(existing):
                continue
            command = _process_cmdline(existing)
            if not command:
                raise RuntimeError("进程仍存活但身份无法核实，禁止重复启动")
            if _cmdline_matches_role(command, spec.name):
                if not attach:
                    raise RuntimeError("该角色已有运行实例，不能重复启动")
                self._procs.pop(spec.name, None)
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
            # 服务只用自己的日志，关闭前台控制台时不接收它的窗口关闭事件。
            proc = self._popen(
                list(spec.argv), env=env, stdin=subprocess.DEVNULL, stdout=log_handle, stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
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
        for name, state in self._states.items():
            if name in self._adopted:
                import _winapi

                handle = self._adopted[name]
                if _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0:
                    state.exit_code = _winapi.GetExitCodeProcess(handle)
                    self._adopted.pop(name).Close()
                    _clear_pid(role_pid_path(self.app_dir, name), state.pid)
                    state.pid = None
                    state.status = "exited" if state.exit_code else "stopped"
                continue
            if state.attached and state.pid and not pid_alive(state.pid):
                _clear_pid(role_pid_path(self.app_dir, name), state.pid)
                state.pid = None
                state.status = "stopped"
            proc = self._procs.get(name)
            if proc is None or proc.poll() is None:
                continue
            state.exit_code = int(proc.returncode or 0)
            _clear_pid(role_pid_path(self.app_dir, name), state.pid)
            state.pid = None
            if state.status == "stop_failed":
                state.status = "stopped"
            elif state.status == "running":
                state.status = "exited" if state.exit_code else "stopped"
        try:
            self.persist()
        except OSError:
            pass
        return list(self._states.values())

    def schedule_restart(self, name: str, *, now: float | None = None) -> tuple[float, float] | None:
        """为异常退出的服务登记非阻塞退避重启时间点（返回 ``(delay, next_restart_at)``）。"""
        state = self._states.get(name)
        if state is None:
            return None
        existing = self._next_restart_at.get(name)
        cur = float(now if now is not None else time.monotonic())
        if existing is not None:
            return max(0.0, existing - cur), existing
        delay = restart_delay(state.restarts)
        target = cur + delay
        self._next_restart_at[name] = target
        return delay, target

    def next_restart_at(self, name: str) -> float | None:
        return self._next_restart_at.get(name)

    def clear_scheduled_restart(self, name: str) -> None:
        self._next_restart_at.pop(name, None)

    def due_restarts(self, *, now: float | None = None) -> list[str]:
        """返回已到达退避截止时间、可以立即重启的服务名列表（非阻塞）。"""
        cur = float(now if now is not None else time.monotonic())
        return [name for name, deadline in list(self._next_restart_at.items()) if cur >= deadline]

    def restart(self, spec: ServiceSpec, *, timestamp: float | None = None) -> tuple[ServiceState, float]:
        """按退避策略重启（非阻塞：调用方通过 next_restart_at 调度，保持本类可测）。"""
        state = self._states.get(spec.name) or ServiceState(name=spec.name)
        delay = restart_delay(state.restarts)
        next_restarts = state.restarts + 1
        started_ts = float(timestamp if timestamp is not None else self._clock())
        self._next_restart_at.pop(spec.name, None)
        state.restarts = next_restarts
        state.status = "pending"
        state.exit_code = None
        state.attached = False
        state.started_at = started_ts
        new_state = self.start(spec, attach=False)
        new_state.restarts = next_restarts
        new_state.started_at = started_ts
        self._states[spec.name] = new_state
        try:
            self.persist()
        except OSError:
            pass
        return new_state, delay

    def stop(self, name: str, *, timeout: float = 5.0) -> ServiceState:
        state = self._states.get(name) or ServiceState(name=name)
        proc = self._procs.get(name)
        if proc is not None:
            for request in (proc.terminate, proc.kill):
                if proc.poll() is not None:
                    break
                try:
                    request()
                    proc.wait(timeout=max(0.1, float(timeout)))
                except (OSError, subprocess.TimeoutExpired):
                    pass
            state.exit_code = proc.poll()
            if state.exit_code is None:
                state.status = "stop_failed"
                self.persist()
                return state
            self._procs.pop(name)
        elif state.pid and pid_alive(state.pid):
            # 附着的服务由原启动方管理；缺少子进程句柄时也不能凭进程号结束它。
            if not state.attached:
                state.status = "stop_failed"
            self.persist()
            return state
        _clear_pid(role_pid_path(self.app_dir, name), state.pid)
        state.status = "stopped"
        state.pid = None
        self._states[name] = state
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
        return _save_state(self.app_dir, self.status())

    def log_path(self, name: str) -> Path:
        return self._log_path(name)

    def _log_path(self, name: str) -> Path:
        return log_dir(self.app_dir) / f"{name}.log"

    # ---- 供 CLI 循环使用 ------------------------------------------
    def healthy(self, name: str) -> bool:
        state = self._states.get(name)
        if state is None or state.status != "running":
            return False
        if name == "dashboard":
            return probe_http(f"http://127.0.0.1:{self._port_of(name)}/api/status", timeout=1.0)
        proc = self._procs.get(name)
        if proc is not None:
            return proc.poll() is None
        return bool(state.pid and pid_alive(state.pid))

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
            subprocess.run(cmd, capture_output=True, check=False, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return not pid_alive(value)
    else:
        try:
            os.kill(value, signal.SIGTERM)
        except OSError:
            return not pid_alive(value)
    # 命令返回成功只说明请求已送达。等待实际退出，保留父进程回收子进程的权利。
    for _ in range(40):
        if not pid_alive(value):
            return True
        if hasattr(os, "waitid") and hasattr(os, "WNOWAIT"):
            try:
                if os.waitid(os.P_PID, value, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                    return True
            except OSError:
                pass
        time.sleep(0.05)
    return not pid_alive(value)


def stop_from_state(app_dir: str | Path | None = None, *, force: bool = False) -> dict[str, Any]:
    """读取落盘状态并停止其中仍存活的角色（供 `pquant service stop` 使用）。"""
    snapshot = read_state(app_dir)
    services = snapshot.get("services") or {}
    stopped: list[str] = []
    failed: list[str] = []
    alive: list[str] = []
    for name, info in services.items():
        if not isinstance(info, dict):
            continue
        pid = info.get("pid")
        if pid and pid_alive(int(pid)):
            if not (_is_prismquant_process_pid(int(pid)) and _process_matches_role(int(pid), str(name))):
                failed.append(str(name))
                info["status"] = "stop_failed"
                continue
            alive.append(str(name))
            if terminate_pid(int(pid), force=force):
                stopped.append(str(name))
            else:
                # 未确认停止时保留原进程号，允许下一次核实后重试。
                failed.append(str(name))
                info["status"] = "stop_failed"
                continue
        _clear_pid(role_pid_path(app_dir, str(name)), int(pid) if pid else None)
        info["status"] = "stopped"
        info["pid"] = None
    snapshot["updated_utc"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())
    try:
        _save_state(app_dir, snapshot)
    except OSError:
        pass
    return {"alive": alive, "stopped": stopped, "failed": failed, "services": services}


def _resolve_all_markets_us_venue(app_dir: Path | None = None) -> str:
    """`--all-markets` 模式下为美股模拟盘选定传统美股券商，避免主渠道为加密所时与 `crypto_paper` 抢同一把锁。"""
    rt_cfg = runtime_dir(app_dir) / "user_config.json"
    legacy_cfg = (Path(app_dir) if app_dir is not None else default_app_dir()) / "user_config.json"
    cfg_path = rt_cfg if rt_cfg.is_file() else legacy_cfg
    if cfg_path.is_file():
        try:
            raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                v = str(raw.get("venue") or "").strip().lower()
                if v in {"schwab", "ibkr"}:
                    return v
        except (OSError, json.JSONDecodeError):
            pass
    return "schwab"


def build_default_specs(
    *,
    port: int = 8770,
    crypto: bool = False,
    all_markets: bool = False,
    strategy: str | None = None,
    capital: float | None = None,
    open_browser: bool = False,
    python: str | None = None,
    app_dir: Path | None = None,
) -> list[ServiceSpec]:
    """`pquant up` 的默认角色集合（看板 + 模拟盘；all_markets=True 时同时守护美股与 7×24 加密模拟盘）。"""
    exe = python or sys.executable
    dash_argv = [exe, "-m", "prismquant", "dashboard", "--port", str(port)]
    if open_browser:
        dash_argv.append("--open")
    us_paper_argv = [exe, "-m", "prismquant", "paper"]
    if all_markets:
        us_paper_argv.extend(["--venue", _resolve_all_markets_us_venue(app_dir)])
    if strategy:
        us_paper_argv.extend(["--strategy", str(strategy)])
    if capital is not None:
        us_paper_argv.extend(["--capital", str(capital)])
    crypto_paper_argv = [exe, "-m", "prismquant", "crypto-paper", "--interval", "30"]

    specs = [
        ServiceSpec(
            name="dashboard",
            argv=dash_argv,
            env=(("PRISMQUANT_PORT", str(port)),),
            restartable=True,
            description="本地看板",
        ),
    ]
    if all_markets:
        specs.append(ServiceSpec(name="paper", argv=us_paper_argv, restartable=True, description="美股模拟盘引擎"))
        specs.append(
            ServiceSpec(name="crypto_paper", argv=crypto_paper_argv, restartable=True, description="7×24 加密模拟盘引擎")
        )
    elif crypto:
        specs.append(ServiceSpec(name="paper", argv=crypto_paper_argv, description="7×24 加密模拟盘引擎"))
    else:
        specs.append(ServiceSpec(name="paper", argv=us_paper_argv, description="模拟盘引擎"))
    return specs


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
            if result["failed"]:
                print(f"未能停止 {', '.join(result['failed'])}，已保留进程号供复查。")
            elif not result["alive"]:
                print("没有仍存活的本地服务（状态已标记为 stopped）。")
            else:
                print(f"已停止：{', '.join(result['stopped']) or '（无）'}（存活：{', '.join(result['alive'])}）")
        return 1 if result["failed"] else 0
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


def _notify(message: str, *, flush: bool = False) -> None:
    # 关闭桌面后匿名管道可能失效，通知失败不能触发整组服务的退出清理。
    try:
        print(message, flush=flush)
    except (OSError, ValueError):
        pass


def prepare_handover(previous: int, port: int) -> InitSupervisor:
    """提前绑定现有进程，等原监管退出后再竞争单实例锁。此处不停止任何服务。"""
    if os.name != "nt" or previous <= 0 or previous == os.getpid():
        raise RuntimeError("请指定正在运行的 Windows 监管进程")
    import _winapi

    owner = subprocess.Handle(_winapi.OpenProcess(0x101000, False, previous))
    try:
        if not _process_matches_role(previous, "up"):
            raise RuntimeError("未找到原监管")
        supervisor = InitSupervisor()
        services = read_state().get("services", {})
        for spec in build_default_specs(port=port, all_markets=True):
            supervisor.adopt(spec, int(services[spec.name]["pid"]))
        _notify("交接就绪，等待原监管退出。", flush=True)
        if _winapi.WaitForSingleObject(owner, 120000) != _winapi.WAIT_OBJECT_0:
            raise RuntimeError("原监管仍在运行，放弃接管")
        return supervisor
    finally:
        owner.Close()


def run_up(
    *,
    port: int = 8770,
    no_open: bool = False,
    strategy: str | None = None,
    capital: float | None = None,
    crypto: bool = False,
    all_markets: bool = False,
    no_restart: bool = False,
    handover: InitSupervisor | None = None,
) -> int:
    """`pquant up` 的 init 循环：看板 + 模拟盘（支持 --all-markets 双市场并行守护），崩溃退避重启、健康探测、体面退出。"""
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
            all_markets=all_markets,
            strategy=strategy,
            capital=capital,
            open_browser=not no_open,
        )
    }
    supervisor = handover or InitSupervisor()
    if handover:
        if not all_markets or set(specs) != set(handover._adopted):
            raise RuntimeError("交接服务与当前启动参数不符")
        # 等待原监管退出期间它可能已恢复某一服务。取得单实例锁后重新核对。
        for name, spec in specs.items():
            pid = _read_pid(role_pid_path(handover.app_dir, name))
            if pid and pid_alive(pid):
                handover.adopt(spec, pid)
    owns_dashboard = False
    owns_crypto = False
    return_code = 0
    health_misses = 0
    next_health_check = time.monotonic() + 15.0
    try:
        if handover:
            owns_dashboard = owns_crypto = True
        elif _port_ready(0.5):
            _notify(f"[1/2] 检测到 PrismQuant 看板已在 {url} 运行。")
            if not no_open:
                webbrowser.open(url)
        else:
            _notify(f"[1/2] 正在后台启动 PrismQuant 网页看板 ({url})...")
            supervisor.start(specs["dashboard"])
            owns_dashboard = True
            if not _port_ready(6.0):
                _notify(f"[看板] 端口 {port} 在 6s 内未就绪；继续运行模拟盘，稍后请手动检查 {url}")
        if handover:
            _notify("已接管看板与两路模拟盘。", flush=True)
        elif all_markets:
            _notify("[2/3] 正在启动美股模拟盘主引擎...")
            p_state = supervisor.start(specs["paper"])
            if p_state.attached:
                _notify(f"[2/3] 已附着运行中的美股模拟盘进程 (PID={p_state.pid})，跳过重复拉起。")
            _notify("[3/3] 正在启动 7×24 加密 Pure-Math CTA × Alpha-X 模拟盘引擎（按 Ctrl+C 退出）...")
            c_state = supervisor.start(specs["crypto_paper"])
            if c_state.attached:
                _notify(f"[3/3] 已附着运行中的加密模拟盘进程 (PID={c_state.pid})，跳过重复拉起。")
            else:
                owns_crypto = True
        elif crypto:
            _notify("[2/2] 正在启动 PrismCore Alpha-X 7×24 加密合约模拟盘引擎（按 Ctrl+C 退出）...")
            p_state = supervisor.start(specs["paper"])
            if p_state.attached:
                _notify(f"[2/2] 已附着运行中的加密模拟盘进程 (PID={p_state.pid})，跳过重复拉起。")
        else:
            _notify("[2/2] 正在启动 PrismQuant 模拟盘主引擎（按 Ctrl+C 退出）...")
            p_state = supervisor.start(specs["paper"])
            if p_state.attached:
                _notify(f"[2/2] 已附着运行中的模拟盘进程 (PID={p_state.pid})，跳过重复拉起。")
        while True:
            time.sleep(0.4)
            supervisor.poll()
            now_mono = time.monotonic()

            dashboard = supervisor.state("dashboard")
            if owns_dashboard and dashboard is not None and dashboard.status == "exited":
                if supervisor.next_restart_at("dashboard") is None:
                    if not no_restart and should_restart(dashboard.exit_code, attempts=dashboard.restarts):
                        scheduled = supervisor.schedule_restart("dashboard", now=now_mono)
                        if scheduled is not None:
                            delay, _deadline = scheduled
                            attempt = dashboard.restarts + 1
                            _notify(
                                f"[看板] 异常退出 (code={dashboard.exit_code})，{delay:.0f}s 后自动重启"
                                f"（第 {attempt}/{MAX_RESTARTS} 次）...",
                                flush=True,
                            )
                    else:
                        owns_dashboard = False
                        _notify(
                            f"[看板] 已退出 (code={dashboard.exit_code})，停止自动重启；模拟盘继续运行。",
                            flush=True,
                        )
                elif now_mono >= (supervisor.next_restart_at("dashboard") or 0.0):
                    try:
                        supervisor.restart(specs["dashboard"])
                    except (OSError, RuntimeError) as exc:
                        # 退避期间看板可能已被接管，不让看板的拉起失败触发全局清理。
                        owns_dashboard = False
                        dashboard.status = "exited"
                        _notify(f"[看板] 无法重启（{type(exc).__name__}），模拟盘继续运行。", flush=True)
                    else:
                        health_misses = 0
                        if not _port_ready(6.0):
                            _notify(f"[看板] 重启后端口未就绪：{url}", flush=True)

            if owns_crypto:
                c_state = supervisor.state("crypto_paper")
                if c_state is not None and c_state.status == "exited":
                    if supervisor.next_restart_at("crypto_paper") is None:
                        if not no_restart and should_restart(c_state.exit_code, attempts=c_state.restarts):
                            scheduled = supervisor.schedule_restart("crypto_paper", now=now_mono)
                            if scheduled is not None:
                                delay, _deadline = scheduled
                                attempt = c_state.restarts + 1
                                _notify(
                                    f"[加密模拟盘] 异常退出 (code={c_state.exit_code})，{delay:.0f}s 后自动重启"
                                    f"（第 {attempt}/{MAX_RESTARTS} 次）...",
                                    flush=True,
                                )
                        else:
                            owns_crypto = False
                            _notify(
                                f"[加密模拟盘] 已退出 (code={c_state.exit_code})，停止自动重启。",
                                flush=True,
                            )
                    elif now_mono >= (supervisor.next_restart_at("crypto_paper") or 0.0):
                        supervisor.restart(specs["crypto_paper"])

            if owns_dashboard and now_mono >= next_health_check:
                next_health_check = now_mono + 15.0
                dashboard = supervisor.state("dashboard")
                if dashboard is not None and dashboard.status == "running":
                    if probe_http(f"{url}api/status", timeout=1.0):
                        health_misses = 0
                    else:
                        health_misses += 1
                        if health_misses == 3:
                            _notify(f"[看板] 连续 3 次健康检查失败：{url}api/status", flush=True)
                            health_misses = 0

            paper = supervisor.state("paper")
            if paper is not None and paper.status in ("exited", "stopped"):
                if all_markets and not no_restart and should_restart(paper.exit_code, attempts=paper.restarts):
                    if supervisor.next_restart_at("paper") is None:
                        scheduled = supervisor.schedule_restart("paper", now=now_mono)
                        if scheduled is not None:
                            delay, _deadline = scheduled
                            attempt = paper.restarts + 1
                            _notify(
                                f"[美股模拟盘] 异常退出 (code={paper.exit_code})，{delay:.0f}s 后自动重启"
                                f"（第 {attempt}/{MAX_RESTARTS} 次）...",
                                flush=True,
                            )
                    elif now_mono >= (supervisor.next_restart_at("paper") or 0.0):
                        supervisor.restart(specs["paper"])
                else:
                    return_code = int(paper.exit_code or 0)
                    break
    except KeyboardInterrupt:
        _notify("\n正在停止模拟盘引擎。")
    finally:
        if any(state.status == "stop_failed" for state in supervisor.stop_all()):
            _notify("部分服务未能确认退出，已保留进程号供复查。", flush=True)
            return_code = return_code or 1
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
