"""沙箱 worker：在子进程中加载单个插件，按权限清单限制 fs/network/process。

设计（M2）：

* 父进程通过 stdin/stdout 行分隔 JSON 控制本 worker（``call`` / ``shutdown``）；
* worker 先预加载受信任的协议模块并注入 registry 垫片，再安装 ``sys.addaudithook``
  门禁，最后从 ``<plugin_dir>/plugin.py`` 加载插件；
* 插件访问文件、网络、子进程会被审计钩子拦截（未授权时抛 ``PermissionError``）；
* 插件需要宿主能力时调用 ``sandbox_api.host_call()``，由父进程按权限校验并执行。

诚实的边界：审计钩子是**合作式**进程内门禁（防止插件“顺手”越权），不是
操作系统级沙箱；``ctypes`` 等底层绕过路径在 worker 中被显式封禁，但真正的
内核隔离仍属于 v1.0.0 容器/虚拟化路线。
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import traceback
from dataclasses import asdict, is_dataclass
from enum import Enum
from pathlib import Path
from types import ModuleType
from typing import Any, Callable

PROTOCOL_VERSION = 1
CALLABLE_METHODS = ("health", "evaluate_risk", "compute_signal")
_ALLOWED_QUANT_MODULES = (
    "quant_system.harness.protocols",
    "quant_system.harness.registry",
    "quant_system.harness.sandbox_api",
)
_DENIED_IMPORTS = ("ctypes", "cffi", "_ctypes", "multiprocessing")


class SandboxPermissionError(PermissionError):
    """插件请求了未被授予的能力。"""


class _State:
    permissions: frozenset[str] = frozenset()
    plugin_dir: Path = Path(".")
    app_dir: Path = Path(".")
    stdlib_roots: tuple[Path, ...] = ()
    deadline_s: float = 0.0
    host_call: Callable[[str, dict[str, Any] | None], Any] | None = None


_STATE = _State()
_PROTOCOL_OUT: Any = None


def _send(frame: dict[str, Any]) -> None:
    _PROTOCOL_OUT.write(json.dumps(frame, ensure_ascii=False) + "\n")
    _PROTOCOL_OUT.flush()


def _read_frame() -> dict[str, Any] | None:
    line = sys.stdin.readline()
    if not line:
        return None
    try:
        frame = json.loads(line)
    except ValueError:
        return None
    return frame if isinstance(frame, dict) else None


_HOST_SEQ = 0


def host_call(method: str, params: dict[str, Any] | None = None) -> Any:
    """调用父进程受控能力（父进程会按清单再校验一次权限与参数）。"""
    if _STATE.host_call is None:
        raise SandboxPermissionError("sandbox host channel not ready")
    return _STATE.host_call(str(method), dict(params or {}))


def _blocking_host_call(method: str, params: dict[str, Any]) -> Any:
    """在 worker 主循环内同步请求父进程执行受控能力。"""
    global _HOST_SEQ
    _HOST_SEQ += 1
    call_id = _HOST_SEQ
    _send({"type": "host_call", "id": call_id, "method": method, "params": dict(params)})
    while True:
        frame = _read_frame()
        if frame is None:
            raise SandboxPermissionError("sandbox host channel closed")
        if frame.get("type") != "host_result" or frame.get("id") != call_id:
            continue
        if frame.get("error"):
            raise SandboxPermissionError(str(frame["error"]))
        return frame.get("result")


# ---- 权限门禁 ---------------------------------------------------------
def _within(path: Path, root: Path) -> bool:
    try:
        return path.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _fs_roots() -> tuple[Path, Path]:
    return _STATE.plugin_dir, _STATE.app_dir


def _discover_stdlib_roots(plugin_dir: Path, app_dir: Path) -> tuple[Path, ...]:
    """收集 Python 标准库只读根目录（用于允许 importlib 扫描 sys.path，不放行插件/用户目录）。"""
    candidates: list[Path] = []
    for base in {sys.prefix, sys.base_prefix}:
        if not base:
            continue
        base_path = Path(base)
        for sub in ("Lib", "DLLs", "lib"):
            p = base_path / sub
            try:
                resolved = p.resolve()
            except OSError:
                continue
            if not resolved.is_dir():
                continue
            # 绝不把 app_dir/plugin_dir 或其祖先当作 stdlib 放行
            if _within(app_dir, resolved) or _within(plugin_dir, resolved):
                continue
            if resolved not in candidates:
                candidates.append(resolved)
    return tuple(candidates)


_WRITE_OPEN_FLAGS = (
    getattr(os, "O_WRONLY", 0)
    | getattr(os, "O_RDWR", 0)
    | getattr(os, "O_CREAT", 0)
    | getattr(os, "O_TRUNC", 0)
    | getattr(os, "O_APPEND", 0)
)
_NETWORK_AUDIT_EVENTS = frozenset({"socket.connect", "socket.getaddrinfo", "socket.bind", "socket.sendto"})
_FS_MUTATION_AUDIT_EVENTS = frozenset(
    {
        "os.remove",
        "os.unlink",
        "os.rmdir",
        "os.rename",
        "os.replace",
        "os.mkdir",
        "os.makedirs",
        "os.truncate",
        "os.link",
        "os.symlink",
        "os.chmod",
    }
)


def _audit(event: str, args: tuple[Any, ...]) -> None:
    perms = _STATE.permissions
    plugin_dir, app_dir = _fs_roots()
    if event == "open":
        raw = args[0] if args else None
        if not isinstance(raw, (str, bytes, os.PathLike)):
            return
        text = os.fsdecode(raw) if isinstance(raw, bytes) else str(raw)
        if not text or text in {"-", "/dev/null"}:
            return
        path = Path(text)
        mode_raw = args[1] if len(args) > 1 else None
        mode = mode_raw if isinstance(mode_raw, str) else ""
        flags = args[2] if len(args) > 2 and isinstance(args[2], int) else 0
        writing = any(ch in mode for ch in "wax+") or bool(flags & _WRITE_OPEN_FLAGS)
        if _within(path, plugin_dir):
            if writing:
                raise PermissionError(f"sandbox: writing inside plugin_dir is forbidden ({text})")
            return  # 插件只读读取自身代码/资源始终允许
        if not writing and any(_within(path, root) for root in _STATE.stdlib_roots):
            return  # 允许标准库只读导入
        if writing:
            if "fs:write" not in perms or not _within(path, app_dir):
                raise PermissionError(f"sandbox: fs:write denied for {text}")
        elif "fs:read" not in perms or not _within(path, app_dir):
            raise PermissionError(f"sandbox: fs:read denied for {text}")
    elif event in {"os.listdir", "os.scandir"}:
        raw = args[0] if args else None
        if raw is None:
            target = Path.cwd()
        elif isinstance(raw, (str, bytes, os.PathLike)):
            text = os.fsdecode(raw) if isinstance(raw, bytes) else str(raw)
            target = Path(text) if text else Path.cwd()
        else:
            raise PermissionError(f"sandbox: directory listing by fd denied ({event})")
        if _within(target, plugin_dir):
            return
        if any(_within(target, root) for root in _STATE.stdlib_roots):
            return
        if "fs:read" in perms and _within(target, app_dir):
            return
        raise PermissionError(f"sandbox: fs:read denied ({event}: {target})")
    elif event in _NETWORK_AUDIT_EVENTS:
        if "network" not in perms:
            raise PermissionError(f"sandbox: network denied ({event})")
    elif event == "subprocess.Popen" or event.startswith(("os.system", "os.exec", "os.spawn")):
        if "process" not in perms:
            raise PermissionError("sandbox: process execution denied")
    elif event in _FS_MUTATION_AUDIT_EVENTS:
        if "fs:write" not in perms:
            raise PermissionError(f"sandbox: filesystem mutation denied ({event})")
        # 逐个校验所有路径参数必须严格位于 app_dir 内，且不得篡改 plugin_dir
        path_args = [a for a in args[:2] if isinstance(a, (str, bytes, os.PathLike))]
        if not path_args:
            raise PermissionError(f"sandbox: filesystem mutation requires explicit path ({event})")
        for raw in path_args:
            text = os.fsdecode(raw) if isinstance(raw, bytes) else str(raw)
            target = Path(text)
            if _within(target, plugin_dir) or not _within(target, app_dir):
                raise PermissionError(f"sandbox: filesystem mutation outside app_dir denied ({event}: {text})")


class _ImportGuard:
    """阻止插件 import 内核内部模块与已知逃逸库；允许协议/SDK 白名单。"""

    def find_spec(self, fullname: str, path=None, target=None):  # noqa: ANN001 - import hook 协议
        root = fullname.split(".")[0]
        if root in _DENIED_IMPORTS:
            raise ImportError(f"sandbox: import of {fullname!r} is not permitted")
        if fullname == "quant_system" or fullname.startswith("quant_system."):
            if not any(fullname == allowed or fullname.startswith(allowed + ".") for allowed in _ALLOWED_QUANT_MODULES):
                raise ImportError(f"sandbox: kernel module {fullname!r} is not exposed")
        return None


def _install_registry_shim() -> None:
    if "quant_system.harness.registry" not in sys.modules:
        shim = ModuleType("quant_system.harness.registry")

        class HarnessRegistry:  # noqa: D401 - 与内核同名垫片
            def __init__(self) -> None:
                self.plugins: list[Any] = []

            def register(self, plugin: Any) -> None:
                self.plugins.append(plugin)

            def get(self, plugin_id: str):
                for plugin in self.plugins:
                    manifest = getattr(plugin, "manifest", None)
                    if manifest is not None and getattr(manifest, "plugin_id", None) == plugin_id:
                        return plugin
                return None

        shim.HarnessRegistry = HarnessRegistry  # type: ignore[attr-defined]
        sys.modules["quant_system.harness.registry"] = shim
    sandbox_api = ModuleType("quant_system.harness.sandbox_api")
    sandbox_api.host_call = host_call  # type: ignore[attr-defined]
    sandbox_api.SandboxPermissionError = SandboxPermissionError  # type: ignore[attr-defined]
    sys.modules["quant_system.harness.sandbox_api"] = sandbox_api


def _apply_memory_limit(memory_mb: int) -> None:
    """POSIX 上用 RLIMIT_AS 硬限内存；Windows 无等价原语，由超时/崩溃隔离兜底。"""
    if int(memory_mb) <= 0:
        return
    try:
        import resource
    except ImportError:
        return
    limit = int(memory_mb) * 1024 * 1024
    try:
        _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        if hard != resource.RLIM_INFINITY:
            limit = min(limit, hard)
        resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    except (ValueError, OSError):
        pass


def _load_plugin_module(plugin_dir: Path) -> Any:
    entry = plugin_dir / "plugin.py"
    if not entry.is_file():
        raise FileNotFoundError(f"plugin.py not found in {plugin_dir}")
    spec = importlib.util.spec_from_file_location("pq_sandbox_plugin", entry)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load plugin entry: {entry}")
    module = importlib.util.module_from_spec(spec)
    sys.modules["pq_sandbox_plugin"] = module
    spec.loader.exec_module(module)
    return module


class _ShimRegistry:
    """只给插件提供 register/get 的最小注册表，避免触发真实 registry 的校验。"""

    def __init__(self) -> None:
        self.plugins: list[Any] = []

    def register(self, plugin: Any) -> None:
        self.plugins.append(plugin)

    def get(self, plugin_id: str) -> Any:
        for plugin in self.plugins:
            manifest = getattr(plugin, "manifest", None)
            if manifest is not None and getattr(manifest, "plugin_id", None) == plugin_id:
                return plugin
        return None


def _pick_plugin(module: Any) -> Any:
    registry = _ShimRegistry()
    register = getattr(module, "register_plugins", None)
    if callable(register):
        register(registry)
    candidates = list(registry.plugins)
    if not candidates:
        for value in vars(module).values():
            if hasattr(value, "manifest") and hasattr(value, "health"):
                candidates.append(value)
    if not candidates:
        raise RuntimeError("plugin module registered no plugin instance")
    return candidates[0]


# ---- 协议主循环 -------------------------------------------------------
def _jsonable(value: Any) -> Any:
    """把插件返回值转成可 JSON 编码的结构（dataclass/Enum/dict/list/标量）。"""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    if is_dataclass(value) and not isinstance(value, type):
        return {str(k): _jsonable(v) for k, v in asdict(value).items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_jsonable(item) for item in value]
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    for attr in ("model_dump", "to_dict", "as_dict"):
        fn = getattr(value, attr, None)
        if callable(fn):
            try:
                return _jsonable(fn())
            except Exception:  # noqa: BLE001 - 回退 str
                break
    return str(value)


def _dispatch(plugin: Any, method: str, params: dict[str, Any]) -> Any:
    name = str(method or "").strip()
    if name not in CALLABLE_METHODS:
        raise SandboxPermissionError(f"sandbox: method {name!r} is not exposed")
    fn = getattr(plugin, name, None)
    if not callable(fn):
        raise AttributeError(f"plugin has no method {name!r}")
    if name == "health":
        return fn()
    return fn(params)


def main(argv: list[str] | None = None) -> int:
    global _PROTOCOL_OUT
    parser = argparse.ArgumentParser(description="PrismQuant plugin sandbox worker")
    parser.add_argument("--plugin-dir", required=True)
    parser.add_argument("--permissions", default="")
    parser.add_argument("--app-dir", default=".")
    parser.add_argument("--deadline-s", type=float, default=0.0)
    parser.add_argument("--memory-mb", type=int, default=0)
    args = parser.parse_args(argv)

    plugin_dir = Path(args.plugin_dir).resolve()
    app_dir = Path(args.app_dir).resolve()
    perms = frozenset(p.strip() for p in str(args.permissions or "").split(",") if p.strip())
    _STATE.permissions = perms
    _STATE.plugin_dir = plugin_dir
    _STATE.app_dir = app_dir
    _STATE.stdlib_roots = _discover_stdlib_roots(plugin_dir, app_dir)
    _STATE.deadline_s = float(args.deadline_s or 0.0)
    _apply_memory_limit(int(args.memory_mb or 0))
    _PROTOCOL_OUT = sys.stdout
    sys.dont_write_bytecode = True

    # 协议通道：stdout 只留 JSON；插件 print 统一重定向到 stderr。
    sys.stdout = sys.stderr

    # 1) 预加载受信任模块 + registry/sandbox_api 垫片（之后再上审计钩子）。
    import quant_system.harness.protocols  # noqa: F401 - 预加载白名单模块
    _install_registry_shim()

    # 2) 审计钩子：fs / network / process 能力门禁。
    sys.addaudithook(_audit)
    _STATE.host_call = _blocking_host_call

    # 3) import 护栏（仍可 import 已预加载模块）。
    sys.meta_path.insert(0, _ImportGuard())

    plugin = None
    try:
        module = _load_plugin_module(plugin_dir)
        plugin = _pick_plugin(module)
        on_load = getattr(plugin, "on_load", None)
        if callable(on_load):
            from quant_system.harness.protocols import PluginContext

            on_load(PluginContext(runtime_config=None, plugin_config={}))
        manifest = getattr(plugin, "manifest", None)
        _send(
            {
                "type": "ready",
                "protocol": PROTOCOL_VERSION,
                "plugin_id": getattr(manifest, "plugin_id", ""),
                "kind": getattr(getattr(manifest, "kind", ""), "value", str(getattr(manifest, "kind", ""))),
                "permissions": sorted(perms),
            }
        )
    except Exception as exc:  # noqa: BLE001 - 启动失败要显式回传
        _send({"type": "fatal", "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc(limit=4)})
        return 2

    while True:
        frame = _read_frame()
        if frame is None:
            break
        kind = str(frame.get("type") or "").strip()
        if kind == "shutdown":
            break
        if kind != "call":
            continue
        call_id = frame.get("id")
        method = str(frame.get("method") or "")
        params = frame.get("params") if isinstance(frame.get("params"), dict) else {}
        try:
            result = _dispatch(plugin, method, params)
            _send({"type": "result", "id": call_id, "result": _jsonable(result)})
        except Exception as exc:  # noqa: BLE001 - 逐调用错误边界
            _send(
                {
                    "type": "error",
                    "id": call_id,
                    "error": f"{type(exc).__name__}: {exc}",
                    "traceback": traceback.format_exc(limit=4),
                }
            )
    try:
        on_unload = getattr(plugin, "on_unload", None)
        if callable(on_unload):
            on_unload()
    except Exception:  # noqa: BLE001 - 退出清理失败不掩盖主流程
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
