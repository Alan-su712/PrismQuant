"""插件沙箱的宿主侧管理器（M2）。

把单个插件放进独立子进程执行，父进程通过行分隔 JSON 控制：``call`` 方法、
按权限清单把 ``host_call``（如 ``secrets.get``）路由到宿主实现；超时/崩溃时
杀掉 worker 并返回明确错误，不让插件拖垮 Dashboard/MCP 主进程。

边界：这是“进程隔离 + 能力门禁”，不是操作系统沙箱；见 ``docs/SANDBOX.md``。
"""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping

from quant_system.harness.loader import KNOWN_PLUGIN_PERMISSIONS

PROTOCOL_VERSION = 1
HOST_METHOD_PERMISSIONS: dict[str, str | None] = {
    "clock.now": None,
    "audit.log": None,
    "secrets.get": "secrets:read",
    "fs.read_text": "fs:read",
}
SUPPORTED_METHODS = ("health", "evaluate_risk", "compute_signal")
DEFAULT_READ_ROOTS = (".runtime", "docs", "research")


class SandboxError(RuntimeError):
    """worker 启动失败、崩溃或返回错误。"""


class SandboxTimeout(SandboxError):
    """单次调用超过截止时间（worker 已被强制结束）。"""


class SandboxPermissionError(PermissionError):
    """请求了未声明/未授予的权限。"""


@dataclass(frozen=True)
class SandboxLimits:
    invoke_timeout_s: float = 5.0
    startup_timeout_s: float = 12.0
    shutdown_timeout_s: float = 3.0
    memory_limit_mb: int = 0


def load_plugin_manifest(plugin_dir: str | Path) -> dict[str, Any]:
    path = Path(plugin_dir) / "plugin.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SandboxError(f"cannot read plugin manifest: {path} ({exc})") from exc
    if not isinstance(raw, dict):
        raise SandboxError(f"plugin manifest must be a JSON object: {path}")
    if "plugin_id" not in raw and "id" in raw:
        raw["plugin_id"] = raw["id"]
    return raw


def declared_permissions(manifest: Mapping[str, Any]) -> tuple[str, ...]:
    raw = manifest.get("permissions") or ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(sorted({str(item).strip() for item in raw if str(item).strip()}))


def validate_permissions(
    requested: Mapping[str, Any] | tuple[str, ...] | list[str],
    declared: tuple[str, ...],
) -> tuple[str, ...]:
    items = tuple(sorted({str(p).strip() for p in requested if str(p).strip()}))
    unknown = sorted(set(items) - set(KNOWN_PLUGIN_PERMISSIONS))
    if unknown:
        raise SandboxPermissionError(f"unknown permissions: {', '.join(unknown)}")
    missing = sorted(set(items) - set(declared))
    if missing:
        raise SandboxPermissionError(
            "permissions not declared by plugin.json: "
            f"{', '.join(missing)} (declared: {', '.join(declared) or '-'})"
        )
    return items


def parse_permissions(raw: str | None) -> tuple[str, ...]:
    return tuple(sorted({part.strip() for part in str(raw or "").split(",") if part.strip()}))


def sandbox_log_dir(app_dir: str | Path | None = None) -> Path:
    root = Path(app_dir) if app_dir else Path(__file__).resolve().parents[2]
    return root / ".runtime" / "quant_system" / "sandbox_logs"


class PluginSandbox:
    """一个插件 = 一个 worker 子进程；调用串行，非线程安全。"""

    def __init__(
        self,
        plugin_dir: str | Path,
        *,
        permissions: tuple[str, ...] | list[str] = (),
        app_dir: str | Path | None = None,
        python: str | None = None,
        limits: SandboxLimits | None = None,
        host_handlers: Mapping[str, Callable[[dict[str, Any]], Any]] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self.plugin_dir = Path(plugin_dir).resolve()
        self.app_dir = Path(app_dir).resolve() if app_dir else Path(__file__).resolve().parents[2]
        self.python = python or sys.executable
        self.limits = limits or SandboxLimits()
        self.host_handlers = dict(host_handlers or {})
        self.env_overrides = dict(env or {})
        self.manifest = load_plugin_manifest(self.plugin_dir)
        self.declared = declared_permissions(self.manifest)
        self.permissions = validate_permissions(permissions, self.declared)
        self.plugin_id = str(self.manifest.get("plugin_id") or self.plugin_dir.name)
        self.kind = ""
        self.ready = False
        self._ready_frame: dict[str, Any] = {}
        self._proc: subprocess.Popen[str] | None = None
        self._frames: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self._log_handle = None
        self._log_path = sandbox_log_dir(self.app_dir) / f"{self._safe_id}.log"
        self._seq = 0

    @property
    def _safe_id(self) -> str:
        return "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in self.plugin_id)

    @property
    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    @property
    def log_path(self) -> Path:
        return self._log_path

    # ---- 生命周期 -------------------------------------------------
    def start(self) -> dict[str, Any]:
        if self.alive:
            return self._ready_frame
        self._log_path.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env.update(
            {
                "PYTHONIOENCODING": "utf-8",
                "PYTHONNOUSERSITE": "1",
                "PYTHONDONTWRITEBYTECODE": "1",
                "PRISMQUANT_SANDBOX_PLUGIN": self.plugin_id,
            }
        )
        env.update({str(k): str(v) for k, v in self.env_overrides.items()})
        cmd = [
            self.python,
            "-m",
            "quant_system.harness.sandbox_worker",
            "--plugin-dir",
            str(self.plugin_dir),
            "--permissions",
            ",".join(self.permissions),
            "--app-dir",
            str(self.app_dir),
            "--deadline-s",
            str(float(self.limits.invoke_timeout_s)),
        ]
        if int(self.limits.memory_limit_mb) > 0:
            cmd.extend(["--memory-mb", str(int(self.limits.memory_limit_mb))])
        self._proc = subprocess.Popen(  # noqa: S603 - 子进程命令由本模块构造
            cmd,
            cwd=str(self.app_dir),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        self._frames = queue.Queue()
        self._log_handle = open(self._log_path, "a", encoding="utf-8")  # noqa: SIM115 - 随 worker 生命周期
        threading.Thread(target=self._pump_stdout, name=f"sandbox-{self.plugin_id}", daemon=True).start()
        threading.Thread(target=self._pump_stderr, name=f"sandbox-log-{self.plugin_id}", daemon=True).start()
        frame = self._wait_frame(self.limits.startup_timeout_s, action="startup")
        if frame is None or frame.get("type") != "ready":
            self.close()
            raise SandboxError(f"sandbox worker did not become ready: {frame}")
        if int(frame.get("protocol") or 0) != PROTOCOL_VERSION:
            self.close()
            raise SandboxError(f"protocol mismatch: {frame.get('protocol')}")
        self.ready = True
        self.kind = str(frame.get("kind") or "")
        self._ready_frame = frame
        return frame

    @staticmethod
    def _close_pipes(proc: subprocess.Popen[str]) -> None:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                try:
                    stream.close()
                except (OSError, ValueError):
                    pass

    def close(self) -> None:
        proc = self._proc
        self.ready = False
        self._proc = None
        if proc is not None:
            try:
                if proc.poll() is None and proc.stdin is not None:
                    proc.stdin.write(json.dumps({"type": "shutdown"}) + "\n")
                    proc.stdin.flush()
            except (OSError, ValueError):
                pass
            try:
                proc.wait(timeout=float(self.limits.shutdown_timeout_s))
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            self._close_pipes(proc)
        log = self._log_handle
        if log is not None:
            try:
                log.close()
            except OSError:
                pass
        self._log_handle = None

    def restart(self) -> dict[str, Any]:
        self.close()
        return self.start()

    def __enter__(self) -> "PluginSandbox":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:  # noqa: ANN001 - contextmanager 签名
        self.close()

    # ---- 调用 -----------------------------------------------------
    def call(self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = None) -> Any:
        name = str(method or "").strip()
        if name not in SUPPORTED_METHODS:
            raise ValueError(f"unsupported sandbox method: {name!r} (supported: {', '.join(SUPPORTED_METHODS)})")
        if not self.alive:
            raise SandboxError(f"sandbox worker for {self.plugin_id} is not running (call start() first)")
        deadline_s = float(timeout if timeout is not None else self.limits.invoke_timeout_s)
        self._seq += 1
        call_id = self._seq
        self._send({"type": "call", "id": call_id, "method": name, "params": dict(params or {})})
        frame = self._wait_frame(deadline_s, action=name)
        if frame is None:
            return None
        if frame.get("type") == "error":
            raise SandboxError(str(frame.get("error") or "sandbox call failed"))
        if frame.get("type") != "result" or int(frame.get("id") or -1) != call_id:
            raise SandboxError(f"unexpected sandbox frame: {frame}")
        return frame.get("result")

    def _send(self, frame: dict[str, Any]) -> None:
        proc = self._proc
        if proc is None or proc.stdin is None:
            raise SandboxError("sandbox worker stdin is closed")
        proc.stdin.write(json.dumps(frame, ensure_ascii=False) + "\n")
        proc.stdin.flush()

    def _wait_frame(self, timeout_s: float, *, action: str) -> dict[str, Any] | None:
        deadline = time.monotonic() + max(0.1, float(timeout_s))
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                self._kill_worker()
                raise SandboxTimeout(f"sandbox {action} exceeded {timeout_s:.1f}s for {self.plugin_id}")
            try:
                frame = self._frames.get(timeout=remaining)
            except queue.Empty:
                self._kill_worker()
                raise SandboxTimeout(f"sandbox {action} exceeded {timeout_s:.1f}s for {self.plugin_id}") from None
            if frame is None:
                code = self._proc.poll() if self._proc is not None else None
                raise SandboxError(f"sandbox worker for {self.plugin_id} exited (code={code})")
            kind = str(frame.get("type") or "")
            if kind == "host_call":
                self._answer_host_call(frame)
                continue
            if kind == "fatal":
                raise SandboxError(f"sandbox startup failed: {frame.get('error')}")
            return frame

    def _kill_worker(self) -> None:
        self.ready = False
        proc = self._proc
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    pass
            self._close_pipes(proc)

    def _answer_host_call(self, frame: dict[str, Any]) -> None:
        method = str(frame.get("method") or "")
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        reply: dict[str, Any] = {"type": "host_result", "id": frame.get("id")}
        try:
            if method not in HOST_METHOD_PERMISSIONS:
                raise SandboxPermissionError(f"host method not exposed: {method!r}")
            required = HOST_METHOD_PERMISSIONS[method]
            if required is not None and required not in self.permissions:
                raise SandboxPermissionError(f"permission {required} not granted for {method}")
            handler = self.host_handlers.get(method)
            reply["result"] = handler(params) if handler is not None else self._default_host_result(method, params)
        except Exception as exc:  # noqa: BLE001 - 权限/参数错误逐调用回传
            reply["error"] = f"{type(exc).__name__}: {exc}"
        self._send(reply)

    def _default_host_result(self, method: str, params: dict[str, Any]) -> Any:
        if method == "clock.now":
            return {"utc": time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())}
        if method == "audit.log":
            self._write_log(f"[audit] {json.dumps(params, ensure_ascii=False)}")
            return {"ok": True}
        if method == "secrets.get":
            raise SandboxError("no secrets provider configured on host")
        if method == "fs.read_text":
            raw_path = str(params.get("path") or "").strip()
            if not raw_path:
                raise SandboxPermissionError("fs.read_text requires non-empty path")
            candidate = Path(raw_path)
            path = (candidate if candidate.is_absolute() else (self.app_dir / candidate)).resolve()
            allowed = any(
                path.is_relative_to((self.app_dir / root).resolve()) for root in DEFAULT_READ_ROOTS
            )
            if not allowed:
                raise SandboxPermissionError(f"fs.read_text path outside read roots: {path}")
            return {"path": str(path), "text": path.read_text(encoding="utf-8")}
        raise SandboxPermissionError(f"host method not implemented: {method}")

    # ---- 管道泵 ---------------------------------------------------
    def _pump_stdout(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        for line in proc.stdout:
            text = line.strip()
            if not text:
                continue
            try:
                frame = json.loads(text)
            except ValueError:
                self._write_log(f"[non-json] {text[:500]}")
                continue
            if isinstance(frame, dict):
                self._frames.put(frame)
        self._frames.put(None)

    def _pump_stderr(self) -> None:
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        for line in proc.stderr:
            self._write_log(line.rstrip())

    def _write_log(self, line: str) -> None:
        handle = self._log_handle
        if handle is None:
            return
        try:
            handle.write(line + "\n")
            handle.flush()
        except (OSError, ValueError):
            pass


def run_sandbox_cli(args: Any) -> int:
    """`pquant plugin sandbox` 的实现。"""
    plugin_dir = str(getattr(args, "path", "") or "").strip()
    if not plugin_dir:
        print("用法：pquant plugin sandbox --path <plugin_dir> [--permissions a,b] [--method health] [--payload '{}']")
        return 2
    permissions = parse_permissions(getattr(args, "permissions", ""))
    payload_raw = str(getattr(args, "payload", "") or "{}")
    try:
        payload = json.loads(payload_raw)
    except ValueError as exc:
        print(f"payload 不是合法 JSON：{exc}")
        return 2
    if not isinstance(payload, dict):
        print("payload 必须是 JSON 对象")
        return 2
    method = str(getattr(args, "method", "") or "health").strip()
    timeout = float(getattr(args, "timeout", 5.0) or 5.0)
    try:
        with PluginSandbox(
            plugin_dir,
            permissions=permissions,
            limits=SandboxLimits(invoke_timeout_s=timeout, startup_timeout_s=max(5.0, timeout * 2)),
        ) as sandbox:
            result = sandbox.call(method, payload, timeout=timeout)
            out = {
                "plugin_id": sandbox.plugin_id,
                "kind": sandbox.kind,
                "permissions": list(sandbox.permissions),
                "method": method,
                "result": result,
                "log": str(sandbox.log_path),
            }
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0
    except SandboxPermissionError as exc:
        print(f"权限拒绝：{exc}")
        return 3
    except (SandboxError, SandboxTimeout) as exc:
        print(f"沙箱执行失败：{exc}")
        return 1
