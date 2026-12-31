"""EDFS OS 级隔离执行沙箱（Windows AppContainer + 严格 JSON IPC + 零 Pickle + 只读快照 + DuckDB C++ 锁死）。

安全边界不变量（Round 5 零 Pickle / 零后门架构）：
1. 父进程独占 guard 状态、数据气隙扫描与 HMAC 验签、AppendOnlyTrialLedger 与 CircuitBreakers 写入；
2. 不可信 L1/L2/L3 评估器必须通过不可变纯数据描述符 `SandboxEvaluatorSpec` 注入原生 `PrismQuantL*Adapter`，
   父进程彻底拒绝任意 Python 函数、lambda、闭包、自定义对象或子类，绝不调用 pickle/cloudpickle，
   也绝不接受子进程直接提交 `StageResult`/`passed` 绕过父进程门禁与 DSR；
3. 父进程与 Windows AppContainer 子进程间全部消息（init/ready/run/resp/shutdown）100% 采用长度前缀严格 JSON，
   设置帧大小硬上限、禁用 NaN/Inf、按预期 runner_kind 与 request_id 强校验 Schema，违规即销毁子进程；
4. CreateProcessW 启用 PROC_THREAD_ATTRIBUTE_HANDLE_LIST 仅继承三条标准管道句柄，子进程启动即物理隔离
   fd 0/1（os.dup2(2, 1) + EOF 管道替代 fd 0），父进程 stderr 缓存设 64 KiB 硬上限，握手与执行均受超时看门狗保护；
5. 子进程默认对磁盘上一切未授权文件（原始 holdout、secret_2025.csv/parquet、edfs_trials.csv、
   edfs_state.json、.reservations.json、tmp_path、仓库 .py 写权限）全部由 OS 内核返回 Access Denied。
"""

from __future__ import annotations

import base64
import copy
import ctypes
import ctypes.wintypes as wt
import importlib
import inspect
import io
import json
import math
import os
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
from datetime import date
from pathlib import Path
from typing import Any

_IS_WINDOWS = os.name == "nt"

from quant_system.paths import ROOT
from quant_system.research_os.edfs.adapters import (
    PrismQuantL1Adapter,
    PrismQuantL2Adapter,
    PrismQuantL3Adapter,
)
from quant_system.research_os.edfs.breakers import VerifiedDataset
from quant_system.research_os.edfs.models import (
    FunnelStage,
    HoldoutAirGapError,
    HypothesisTask,
    SandboxEvaluatorSpec,
    SandboxProtocolError,
    SandboxRuntimeError,
    StageResult,
    _install_permanent_sandbox_guard,
    _safe_type_name,
    deserialize_hypothesis_task_strict,
    serialize_hypothesis_task_strict,
    validate_strict_panel_structure,
)

_APPCONTAINER_PROFILE_NAME = "PrismQuant.EDFS.Sandbox.v1"
_APPCONTAINER_DISPLAY_NAME = "PrismQuant EDFS Evaluator Sandbox"
_APPCONTAINER_DESCRIPTION = "OS-isolated read-only evaluator execution container"
_PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x00020002
_PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x00020009
_EXTENDED_STARTUPINFO_PRESENT = 0x00080000
_STARTF_USESTDHANDLES = 0x00000100
_CREATE_NO_WINDOW = 0x08000000
_CREATE_SUSPENDED = 0x00000004
_HANDLE_FLAG_INHERIT = 0x00000001
_WAIT_TIMEOUT = 0x00000102
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS = 9
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000

_PROTOCOL_VERSION = 1
MAX_INIT_FRAME_BYTES = 64 * 1024 * 1024        # 64 MiB (用于面板快照)
MAX_READY_FRAME_BYTES = 4 * 1024               # 4 KiB
MAX_REQ_FRAME_BYTES = 4 * 1024 * 1024          # 4 MiB
MAX_RESP_FRAME_BYTES = 4 * 1024 * 1024         # 4 MiB (可容纳 50,000 条高精度收益 + 10,000 条试验夏普)
MAX_ERROR_RESP_FRAME_BYTES = 64 * 1024         # 64 KiB
MAX_STDERR_CAPTURE_BYTES = 64 * 1024           # 64 KiB
MAX_TOKEN_COST = 10**12

_WORKER_IMPORT_MODULE_RE = re.compile(r"^quant_system(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
_WORKER_QUALNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_WORKER_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")

_ALLOWED_STAGE_STRS = frozenset({"L1", "L2", "L3"})
_L1_FORBIDDEN_DECISION_KEYS = frozenset({"passed", "kill_reason_code", "stage", "result", "dsr_score"})
_L2_DICT_ALLOWED_KEYS = frozenset({"neighbor_sharpes", "token_cost"})
_L3_RAW_ALLOWED_KEYS = frozenset({
    "sharpe_after_2x_slip",
    "sharpe_raw",
    "n_obs",
    "skewness",
    "kurtosis",
    "trials_sharpe_std",
    "returns",
    "trial_sharpes",
    "cross_market_passed",
    "token_cost",
    "market",
    "periods_per_year",
})
_L1_META_ALLOWED_KEYS = frozenset({"pit_mask_applied", "funding_intervals_sec"})

_SANDBOX_INIT_LOCK = threading.Lock()
_CACHED_SID_STR: str | None = None
_GRANTED_RO_DIRS: set[str] = set()


class _SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.c_void_p),
        ("CapabilityCount", wt.DWORD),
        ("Reserved", wt.DWORD),
    ]


class _STARTUPINFOW(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("lpReserved", wt.LPWSTR),
        ("lpDesktop", wt.LPWSTR),
        ("lpTitle", wt.LPWSTR),
        ("dwX", wt.DWORD),
        ("dwY", wt.DWORD),
        ("dwXSize", wt.DWORD),
        ("dwYSize", wt.DWORD),
        ("dwXCountChars", wt.DWORD),
        ("dwYCountChars", wt.DWORD),
        ("dwFillAttribute", wt.DWORD),
        ("dwFlags", wt.DWORD),
        ("wShowWindow", wt.WORD),
        ("cbReserved2", wt.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wt.HANDLE),
        ("hStdOutput", wt.HANDLE),
        ("hStdError", wt.HANDLE),
    ]


class _STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [
        ("StartupInfo", _STARTUPINFOW),
        ("lpAttributeList", ctypes.c_void_p),
    ]


class _PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("hProcess", wt.HANDLE),
        ("hThread", wt.HANDLE),
        ("dwProcessId", wt.DWORD),
        ("dwThreadId", wt.DWORD),
    ]


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wt.DWORD),
        ("lpSecurityDescriptor", ctypes.c_void_p),
        ("bInheritHandle", wt.BOOL),
    ]


class _JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wt.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wt.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wt.DWORD),
        ("SchedulingClass", wt.DWORD),
    ]


class _IO_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JOBOBJECT_BASIC_LIMIT_INFORMATION),
        ("IoInfo", _IO_COUNTERS),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _win32_libs() -> tuple[Any, Any, Any]:
    userenv = ctypes.WinDLL("userenv", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    userenv.CreateAppContainerProfile.argtypes = [
        wt.LPCWSTR,
        wt.LPCWSTR,
        wt.LPCWSTR,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.CreateAppContainerProfile.restype = ctypes.c_long

    userenv.DeriveAppContainerSidFromAppContainerName.argtypes = [
        wt.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
    ]
    userenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long

    advapi32.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_wchar_p)]
    advapi32.ConvertSidToStringSidW.restype = wt.BOOL
    advapi32.FreeSid.argtypes = [ctypes.c_void_p]
    advapi32.FreeSid.restype = ctypes.c_void_p

    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    kernel32.CreatePipe.argtypes = [
        ctypes.POINTER(wt.HANDLE),
        ctypes.POINTER(wt.HANDLE),
        ctypes.POINTER(_SECURITY_ATTRIBUTES),
        wt.DWORD,
    ]
    kernel32.CreatePipe.restype = wt.BOOL
    kernel32.SetHandleInformation.argtypes = [wt.HANDLE, wt.DWORD, wt.DWORD]
    kernel32.SetHandleInformation.restype = wt.BOOL
    kernel32.InitializeProcThreadAttributeList.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        wt.DWORD,
        ctypes.POINTER(ctypes.c_size_t),
    ]
    kernel32.InitializeProcThreadAttributeList.restype = wt.BOOL
    kernel32.UpdateProcThreadAttribute.argtypes = [
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_size_t,
        ctypes.c_void_p,
        ctypes.c_void_p,
    ]
    kernel32.UpdateProcThreadAttribute.restype = wt.BOOL
    kernel32.DeleteProcThreadAttributeList.argtypes = [ctypes.c_void_p]
    kernel32.DeleteProcThreadAttributeList.restype = None
    kernel32.CreateProcessW.argtypes = [
        wt.LPCWSTR,
        wt.LPWSTR,
        ctypes.c_void_p,
        ctypes.c_void_p,
        wt.BOOL,
        wt.DWORD,
        ctypes.c_void_p,
        wt.LPCWSTR,
        ctypes.c_void_p,
        ctypes.POINTER(_PROCESS_INFORMATION),
    ]
    kernel32.CreateProcessW.restype = wt.BOOL
    kernel32.WriteFile.argtypes = [
        wt.HANDLE,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
        ctypes.c_void_p,
    ]
    kernel32.WriteFile.restype = wt.BOOL
    kernel32.ReadFile.argtypes = [
        wt.HANDLE,
        ctypes.c_void_p,
        wt.DWORD,
        ctypes.POINTER(wt.DWORD),
        ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wt.BOOL
    kernel32.CloseHandle.argtypes = [wt.HANDLE]
    kernel32.CloseHandle.restype = wt.BOOL
    kernel32.WaitForSingleObject.argtypes = [wt.HANDLE, wt.DWORD]
    kernel32.WaitForSingleObject.restype = wt.DWORD
    kernel32.TerminateProcess.argtypes = [wt.HANDLE, wt.UINT]
    kernel32.TerminateProcess.restype = wt.BOOL
    kernel32.GetExitCodeProcess.argtypes = [wt.HANDLE, ctypes.POINTER(wt.DWORD)]
    kernel32.GetExitCodeProcess.restype = wt.BOOL
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wt.LPCWSTR]
    kernel32.CreateJobObjectW.restype = wt.HANDLE
    kernel32.SetInformationJobObject.argtypes = [wt.HANDLE, wt.INT, ctypes.c_void_p, wt.DWORD]
    kernel32.SetInformationJobObject.restype = wt.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wt.HANDLE, wt.HANDLE]
    kernel32.AssignProcessToJobObject.restype = wt.BOOL
    kernel32.TerminateJobObject.argtypes = [wt.HANDLE, wt.UINT]
    kernel32.TerminateJobObject.restype = wt.BOOL
    kernel32.ResumeThread.argtypes = [wt.HANDLE]
    kernel32.ResumeThread.restype = wt.DWORD
    return userenv, advapi32, kernel32


def _build_appcontainer_bootstrap_cmd(
    executable: str,
    *,
    repo_root: str | Path,
    no_runtime_dir: str | Path,
) -> tuple[str, str]:
    """构造无单/双引号注入风险的 AppContainer 子进程启动脚本与 CreateProcessW 命令行。"""
    repo_b64 = base64.b64encode(str(repo_root).encode("utf-8")).decode("ascii")
    no_rt_b64 = base64.b64encode(str(no_runtime_dir).encode("utf-8")).decode("ascii")
    bootstrap = (
        "import base64, os, sys; "
        f"os.environ['PRISMQUANT_RUNTIME_DIR'] = base64.b64decode('{no_rt_b64}').decode('utf-8'); "
        "os.environ['NUMBA_DISABLE_JIT'] = '1'; "
        "os.environ['PYTHONDONTWRITEBYTECODE'] = '1'; "
        f"sys.path.insert(0, base64.b64decode('{repo_b64}').decode('utf-8')); "
        # 隔离环境可读源码，但可能不能列出仓库根目录。只从本次指定的包加载，禁止退回旧安装。
        "import importlib.util, types; "
        "any(k == 'quant_system' or k.startswith('quant_system.') for k in sys.modules) "
        "and sys.exit('隔离进程已载入其他项目副本'); "
        "spec = importlib.util.spec_from_file_location('quant_system', "
        "os.path.join(sys.path[0], 'quant_system', '__init__.py')); "
        "finder = types.SimpleNamespace(find_spec=lambda name, *_: spec if name == 'quant_system' else None); "
        "sys.meta_path.insert(0, finder); "
        "from quant_system.research_os.edfs.sandbox import _worker_main; "
        "sys.meta_path.remove(finder); _worker_main()"
    )
    cmd = f'"{executable}" -I -B -c "{bootstrap}"'
    return bootstrap, cmd


def _grant_appcontainer_readonly_dir(target_dir: Path, sid_str: str) -> None:
    """仅向指定目录授予 AppContainer SID 只读执行权 (OI)(CI)(RX)，严禁写权限。"""
    res_q = subprocess.run(
        ["icacls", str(target_dir)],
        capture_output=True,
        check=False,
    )
    # 直接按字节查找标识，避免中文路径的系统编码影响权限判断。
    if res_q.returncode == 0 and sid_str.encode("ascii") in (res_q.stdout or b""):
        return
    res_g = subprocess.run(
        ["icacls", str(target_dir), "/grant", f"*{sid_str}:(OI)(CI)(RX)", "/Q"],
        capture_output=True,
        check=False,
    )
    if res_g.returncode != 0:
        detail = (res_g.stderr or res_g.stdout or b"").decode("oem" if _IS_WINDOWS else "utf-8", errors="replace")
        raise HoldoutAirGapError(f"授予 AppContainer 只读权限失败 ({target_dir}): {detail}")


def _acquire_appcontainer_sid() -> tuple[ctypes.c_void_p, str]:
    """创建或获取持久化 Windows AppContainer SID，并确保仅只读代码目录具备 (RX) 权限。"""
    global _CACHED_SID_STR
    if sys.platform != "win32":
        raise HoldoutAirGapError("当前平台不支持 Windows AppContainer OS 隔离执行体，fail-closed 拒绝降级同进程")

    userenv, advapi32, kernel32 = _win32_libs()
    sid_ptr = ctypes.c_void_p()
    hr = userenv.CreateAppContainerProfile(
        _APPCONTAINER_PROFILE_NAME,
        _APPCONTAINER_DISPLAY_NAME,
        _APPCONTAINER_DESCRIPTION,
        None,
        0,
        ctypes.byref(sid_ptr),
    )
    if (hr & 0xFFFFFFFF) == 0x800700B7:  # ERROR_ALREADY_EXISTS
        hr = userenv.DeriveAppContainerSidFromAppContainerName(
            _APPCONTAINER_PROFILE_NAME,
            ctypes.byref(sid_ptr),
        )
    if hr != 0 or not sid_ptr.value:
        raise HoldoutAirGapError(f"初始化 Windows AppContainer 沙箱失败 (hr=0x{hr & 0xFFFFFFFF:08x})")

    with _SANDBOX_INIT_LOCK:
        if _CACHED_SID_STR is None:
            sid_str_ptr = ctypes.c_wchar_p()
            if not advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_str_ptr)):
                advapi32.FreeSid(sid_ptr)
                raise HoldoutAirGapError("无法解析 AppContainer SID 字符串")
            _CACHED_SID_STR = str(sid_str_ptr.value)
            kernel32.LocalFree(sid_str_ptr)
        sid_str = _CACHED_SID_STR

        # 严格只授 Python 运行时与 quant_system 源码目录只读 RX；绝不授仓库根目录/holdout/research/runtime/tmp_path！
        code_dirs = [
            Path(sys.base_prefix).resolve(),
            Path(sys.prefix).resolve(),
            (ROOT / "quant_system").resolve(),
        ]
        for cdir in code_dirs:
            if not cdir.exists():
                continue
            key = os.path.normcase(str(cdir))
            if key not in _GRANTED_RO_DIRS:
                _grant_appcontainer_readonly_dir(cdir, sid_str)
                _GRANTED_RO_DIRS.add(key)

    return sid_ptr, sid_str


# ------------------------------------------------------------------
# 严格 JSON 帧编解码与 Schema 校验器（100% 不可执行数据格式，零 pickle）
# ------------------------------------------------------------------
def _reject_non_finite_constant(token: str) -> Any:
    raise SandboxProtocolError(f"严格 JSON 协议拒绝非有限数值常量: {token!r}")


def _encode_strict_json_frame(obj: dict[str, Any], *, max_bytes: int) -> bytes:
    try:
        raw = json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise SandboxProtocolError(f"严格 JSON 编码失败: {exc}") from exc
    if len(raw) == 0 or len(raw) > max_bytes:
        raise SandboxProtocolError(f"严格 JSON 帧大小越界: {len(raw)} 字节 (上限 {max_bytes})")
    return raw


def decode_strict_json_frame(raw_blob: bytes, *, max_bytes: int = MAX_RESP_FRAME_BYTES) -> dict[str, Any]:
    """严格解析子进程或对端发来的 JSON 帧（拒绝空帧、超长帧、非法 UTF-8、非 JSON、NaN/Inf、非 dict 顶层）。"""
    if type(raw_blob) is not bytes or len(raw_blob) == 0:
        raise SandboxProtocolError("收到空帧或非法帧字节对象")
    if len(raw_blob) > max_bytes:
        raise SandboxProtocolError(f"IPC 帧长度超出硬上限: {len(raw_blob)} > {max_bytes}")
    try:
        text = raw_blob.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise SandboxProtocolError("IPC 帧包含非法 UTF-8 字节（疑似二进制载荷注入）") from exc
    try:
        parsed = json.loads(text, parse_constant=_reject_non_finite_constant)
    except SandboxProtocolError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise SandboxProtocolError(f"IPC 帧非合法严格 JSON: {exc}") from exc
    if type(parsed) is not dict:
        raise SandboxProtocolError(f"IPC JSON 顶层必须为 dict，拒绝 {_safe_type_name(parsed)}")
    if type(parsed.get("protocol_version")) is not int or parsed["protocol_version"] != _PROTOCOL_VERSION:
        raise SandboxProtocolError("IPC 协议版本号缺失或非法")
    return parsed


def _write_all_win32(kernel32: Any, handle: wt.HANDLE, data: bytes) -> None:
    mv = memoryview(data)
    sent = 0
    total = len(data)
    while sent < total:
        chunk = bytes(mv[sent : sent + 65536])
        written = wt.DWORD(0)
        ok = kernel32.WriteFile(handle, chunk, len(chunk), ctypes.byref(written), None)
        if not ok or written.value == 0:
            raise OSError(f"向 AppContainer 管道写入失败 (err={ctypes.get_last_error()})")
        sent += written.value


def _read_exact_win32(kernel32: Any, handle: wt.HANDLE, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        want = min(65536, n - len(buf))
        chunk = ctypes.create_string_buffer(want)
        nread = wt.DWORD(0)
        ok = kernel32.ReadFile(handle, chunk, want, ctypes.byref(nread), None)
        if not ok or nread.value == 0:
            break
        buf.extend(chunk.raw[: nread.value])
    return bytes(buf)


def _send_json_frame_win32(kernel32: Any, handle: wt.HANDLE, obj: dict[str, Any], *, max_bytes: int) -> None:
    payload = _encode_strict_json_frame(obj, max_bytes=max_bytes)
    _write_all_win32(kernel32, handle, struct.pack(">I", len(payload)))
    _write_all_win32(kernel32, handle, payload)


def _recv_json_frame_win32(kernel32: Any, handle: wt.HANDLE, *, max_bytes: int) -> tuple[dict[str, Any], int] | None:
    """读取并解码带长度上限的严格 JSON 帧；EOF 返回 None，协议违例立即抛 SandboxProtocolError。"""
    hdr = _read_exact_win32(kernel32, handle, 4)
    if len(hdr) == 0:
        return None
    if len(hdr) < 4:
        raise SandboxProtocolError(f"IPC 帧头不完整 (仅收到 {len(hdr)} 字节)")
    (length,) = struct.unpack(">I", hdr)
    if length == 0 or length > max_bytes:
        raise SandboxProtocolError(f"IPC 帧头声明长度非法: {length} 字节 (允许 1..{max_bytes})")
    body = _read_exact_win32(kernel32, handle, length)
    if len(body) < length:
        raise SandboxProtocolError(f"IPC 帧体截断 (声明 {length} 字节，实收 {len(body)} 字节)")
    return decode_strict_json_frame(body, max_bytes=max_bytes), length


def _write_all_stream(stream: Any, data: bytes) -> None:
    mv = memoryview(data)
    sent = 0
    total = len(data)
    while sent < total:
        written = stream.write(mv[sent : sent + 65536])
        if written is None or written <= 0:
            raise OSError("向隔离沙箱子进程管道写入失败 (short/zero write)")
        sent += int(written)
    stream.flush()


def _read_exact_stream(stream: Any, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        want = min(65536, n - len(buf))
        chunk = stream.read(want)
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _send_json_frame_stream(stream: Any, obj: dict[str, Any], *, max_bytes: int) -> None:
    payload = _encode_strict_json_frame(obj, max_bytes=max_bytes)
    _write_all_stream(stream, struct.pack(">I", len(payload)))
    _write_all_stream(stream, payload)


def _recv_json_frame_stream(stream: Any, *, max_bytes: int) -> tuple[dict[str, Any], int] | None:
    """POSIX/流式严格 JSON 帧读取；与 Win32 版本保持完全一致的协议边界。"""
    hdr = _read_exact_stream(stream, 4)
    if len(hdr) == 0:
        return None
    if len(hdr) < 4:
        raise SandboxProtocolError(f"IPC 帧头不完整 (仅收到 {len(hdr)} 字节)")
    (length,) = struct.unpack(">I", hdr)
    if length == 0 or length > max_bytes:
        raise SandboxProtocolError(f"IPC 帧头声明长度非法: {length} 字节 (允许 1..{max_bytes})")
    body = _read_exact_stream(stream, length)
    if len(body) < length:
        raise SandboxProtocolError(f"IPC 帧体截断 (声明 {length} 字节，实收 {len(body)} 字节)")
    return decode_strict_json_frame(body, max_bytes=max_bytes), length


def _validate_bounded_str(val: Any, *, field_name: str, max_len: int, reject_control: bool = False) -> str:
    if type(val) is not str:
        raise SandboxProtocolError(f"响应字段 {field_name} 必须为原生 str，收到 {_safe_type_name(val)}")
    if len(val) > max_len:
        raise SandboxProtocolError(f"响应字段 {field_name} 长度超过上限 ({len(val)} > {max_len})")
    if reject_control and _CONTROL_CHARS_RE.search(val):
        raise SandboxProtocolError(f"响应字段 {field_name} 包含非法控制字符")
    return val


def _validate_bounded_int(val: Any, *, field_name: str, min_v: int, max_v: int) -> int:
    if type(val) is not int:
        raise SandboxProtocolError(f"响应字段 {field_name} 必须为原生 int，收到 {_safe_type_name(val)}")
    if val < min_v or val > max_v:
        raise SandboxProtocolError(f"响应字段 {field_name} 越界 ({val} 不在 [{min_v}, {max_v}])")
    return val


def _validate_finite_num(val: Any, *, field_name: str) -> float:
    tv = type(val)
    if tv is int:
        if val.bit_length() > 256:
            raise SandboxProtocolError(f"响应数值字段 {field_name} 整数位宽超限")
        fv = float(val)
    elif tv is float:
        fv = val
    else:
        raise SandboxProtocolError(f"响应数值字段 {field_name} 必须为有限 int/float，收到 {_safe_type_name(val)}")
    if not math.isfinite(fv):
        raise SandboxProtocolError(f"响应数值字段 {field_name} 非有限")
    return fv


def _validate_scalar_value(val: Any, *, field_name: str, max_str_len: int = 128) -> Any:
    tv = type(val)
    if tv is type(None) or tv is bool:
        return val
    if tv is int:
        if val.bit_length() > 256:
            raise SandboxProtocolError(f"标量字段 {field_name} 整数位宽超限")
        return val
    if tv is float:
        if not math.isfinite(val):
            raise SandboxProtocolError(f"标量字段 {field_name} 非有限")
        return val
    if tv is str:
        if len(val) > max_str_len:
            raise SandboxProtocolError(f"标量字段 {field_name} 字符串超长 (>{max_str_len})")
        return val
    raise SandboxProtocolError(f"标量字段 {field_name} 包含非法类型 {_safe_type_name(val)}")


def _validate_ready_frame(msg: dict[str, Any]) -> None:
    if set(msg.keys()) != {"protocol_version", "status"} or msg.get("status") != "ready":
        raise SandboxProtocolError("AppContainer ready 握手帧 Schema 非法")


def _validate_l1_metadata(meta: Any) -> dict[str, Any]:
    if type(meta) is not dict:
        raise SandboxProtocolError("L1 raw_output.metadata 必须为 dict")
    unknown = set(meta.keys()) - _L1_META_ALLOWED_KEYS
    if unknown:
        raise SandboxProtocolError(f"L1 raw_output.metadata 包含未知键: {sorted(unknown)}")
    out: dict[str, Any] = {}
    if "pit_mask_applied" in meta:
        v = meta["pit_mask_applied"]
        if type(v) is not bool:
            raise SandboxProtocolError("L1 metadata.pit_mask_applied 必须为 bool")
        out["pit_mask_applied"] = v
    if "funding_intervals_sec" in meta:
        fi = meta["funding_intervals_sec"]
        if type(fi) is not dict or len(fi) > 256:
            raise SandboxProtocolError("L1 metadata.funding_intervals_sec 必须为 <=256 项的 dict")
        clean_fi: dict[str, int] = {}
        for sk, sv in fi.items():
            k_ok = _validate_bounded_str(sk, field_name="funding_intervals_sec.key", max_len=64, reject_control=True)
            v_ok = _validate_bounded_int(sv, field_name=f"funding_intervals_sec[{k_ok}]", min_v=0, max_v=604_800)
            clean_fi[k_ok] = v_ok
        out["funding_intervals_sec"] = clean_fi
    return out


def validate_run_response_payload(
    resp: Any,
    *,
    expected_request_id: str,
    expected_stage: FunnelStage,
    expected_runner_kind: str,
    frame_bytes: int = 0,
) -> dict[str, Any]:
    """严格按父进程发出的 request_id / stage / runner_kind 校验子进程 JSON 响应 Schema。"""
    if type(resp) is not dict:
        raise SandboxProtocolError("响应必须为原生 dict")
    if type(resp.get("protocol_version")) is not int or resp["protocol_version"] != _PROTOCOL_VERSION:
        raise SandboxProtocolError("响应 protocol_version 非法")
    req_id = resp.get("request_id")
    if type(req_id) is not str or req_id != expected_request_id:
        raise SandboxProtocolError("响应 request_id 缺失或与当前请求不匹配")

    status = resp.get("status")
    if type(status) is not str:
        raise SandboxProtocolError("响应 status 缺失或非 str")

    if status == "air_gap_error":
        if frame_bytes > MAX_ERROR_RESP_FRAME_BYTES:
            raise SandboxProtocolError("air_gap_error 响应帧超长")
        if set(resp.keys()) != {"protocol_version", "request_id", "status", "exc_type", "message"}:
            raise SandboxProtocolError("air_gap_error 响应包含非法或缺失键")
        return {
            "status": "air_gap_error",
            "exc_type": _validate_bounded_str(resp["exc_type"], field_name="exc_type", max_len=128, reject_control=True),
            "message": _validate_bounded_str(resp["message"], field_name="message", max_len=4096),
        }

    if status == "runtime_error":
        if frame_bytes > MAX_ERROR_RESP_FRAME_BYTES:
            raise SandboxProtocolError("runtime_error 响应帧超长")
        if set(resp.keys()) != {"protocol_version", "request_id", "status", "exc_type", "message", "token_cost"}:
            raise SandboxProtocolError("runtime_error 响应包含非法或缺失键")
        return {
            "status": "runtime_error",
            "exc_type": _validate_bounded_str(resp["exc_type"], field_name="exc_type", max_len=128, reject_control=True),
            "message": _validate_bounded_str(resp["message"], field_name="message", max_len=4096),
            "token_cost": _validate_bounded_int(resp["token_cost"], field_name="token_cost", min_v=0, max_v=MAX_TOKEN_COST),
        }

    if status != "ok":
        raise SandboxProtocolError(f"响应 status 枚举非法: {status!r}")

    if expected_runner_kind not in {"prism_l1", "prism_l2", "prism_l3"}:
        raise SandboxProtocolError(
            f"禁止使用非受控门禁 runner_kind={expected_runner_kind!r}（子进程不得提交 passed/StageResult）"
        )

    # prism_l1 / prism_l2 / prism_l3：严禁返回 result/passed 绕过父进程门禁与 DSR！
    if set(resp.keys()) != {"protocol_version", "request_id", "status", "stage", "raw_output"}:
        raise SandboxProtocolError(f"{expected_runner_kind} ok 响应键集合非法（禁止伪造 result/passed 字段）")
    st_str = _validate_bounded_str(resp["stage"], field_name="stage", max_len=16, reject_control=True)
    if st_str not in _ALLOWED_STAGE_STRS or st_str != expected_stage.value:
        raise SandboxProtocolError(f"{expected_runner_kind} stage 失配: got={st_str!r}, expected={expected_stage.value!r}")

    raw_out = resp["raw_output"]
    if expected_runner_kind == "prism_l1":
        if type(raw_out) is not dict:
            raise SandboxProtocolError("prism_l1 raw_output 必须为 dict")
        clean_out: dict[str, Any] = {}
        scalar_cnt = 0
        for k, v in raw_out.items():
            k_ok = _validate_bounded_str(k, field_name="l1.raw_output.key", max_len=128, reject_control=True)
            if k_ok in _L1_FORBIDDEN_DECISION_KEYS:
                raise SandboxProtocolError(f"prism_l1 raw_output 禁止携带门禁判定伪造键: {k_ok!r}")
            if k_ok == "metadata":
                clean_out["metadata"] = _validate_l1_metadata(v)
            else:
                scalar_cnt += 1
                if scalar_cnt > 64:
                    raise SandboxProtocolError("prism_l1 raw_output 标量键数超过上限 (64)")
                clean_out[k_ok] = _validate_scalar_value(v, field_name=f"l1.raw_output[{k_ok}]", max_str_len=128)
        return {"status": "ok", "stage": st_str, "raw_output": clean_out}

    if expected_runner_kind == "prism_l2":
        if type(raw_out) is list:
            if len(raw_out) > 256:
                raise SandboxProtocolError(f"prism_l2 raw_output 列表长度超限 ({len(raw_out)} > 256)")
            clean_list = [_validate_scalar_value(x, field_name="l2.raw_output[]", max_str_len=128) for x in raw_out]
            return {"status": "ok", "stage": st_str, "raw_output": clean_list}
        if type(raw_out) is dict:
            unknown_l2 = set(raw_out.keys()) - _L2_DICT_ALLOWED_KEYS
            if unknown_l2 or "neighbor_sharpes" not in raw_out:
                raise SandboxProtocolError(
                    f"prism_l2 dict raw_output 仅允许 neighbor_sharpes/token_cost，拒绝键: {sorted(unknown_l2)}"
                )
            n_srs = raw_out["neighbor_sharpes"]
            if type(n_srs) is not list or len(n_srs) > 256:
                raise SandboxProtocolError("prism_l2 raw_output.neighbor_sharpes 必须为 <=256 项的 list")
            clean_l2: dict[str, Any] = {
                "neighbor_sharpes": [_validate_scalar_value(x, field_name="l2.neighbor_sharpes[]", max_str_len=128) for x in n_srs],
            }
            if "token_cost" in raw_out:
                clean_l2["token_cost"] = _validate_bounded_int(
                    raw_out["token_cost"], field_name="l2.token_cost", min_v=0, max_v=MAX_TOKEN_COST
                )
            return {"status": "ok", "stage": st_str, "raw_output": clean_l2}
        return {
            "status": "ok",
            "stage": st_str,
            "raw_output": _validate_scalar_value(raw_out, field_name="l2.raw_output", max_str_len=128),
        }

    if expected_runner_kind == "prism_l3":
        if type(raw_out) is not dict:
            raise SandboxProtocolError("prism_l3 raw_output 必须为 dict")
        unknown = set(raw_out.keys()) - _L3_RAW_ALLOWED_KEYS
        if unknown:
            raise SandboxProtocolError(f"prism_l3 raw_output 包含非法未知键: {sorted(unknown)}")
        clean_l3: dict[str, Any] = {}
        for k, v in raw_out.items():
            if v is None:
                clean_l3[k] = None
                continue
            if k in ("sharpe_after_2x_slip", "sharpe_raw", "skewness", "kurtosis", "trials_sharpe_std"):
                clean_l3[k] = _validate_finite_num(v, field_name=f"l3.{k}")
            elif k == "n_obs":
                clean_l3[k] = _validate_bounded_int(v, field_name="l3.n_obs", min_v=-10**9, max_v=10**9)
            elif k == "token_cost":
                clean_l3[k] = _validate_bounded_int(v, field_name="l3.token_cost", min_v=0, max_v=MAX_TOKEN_COST)
            elif k == "cross_market_passed":
                if type(v) is not bool:
                    raise SandboxProtocolError("l3.cross_market_passed 必须为 bool 或 None")
                clean_l3[k] = v
            elif k == "returns":
                if type(v) is not list or len(v) > 50_000:
                    raise SandboxProtocolError("l3.returns 必须为 <=50000 项的数值 list")
                clean_l3[k] = [_validate_finite_num(x, field_name="l3.returns[]") for x in v]
            elif k == "trial_sharpes":
                if type(v) is not list or len(v) > 10_000:
                    raise SandboxProtocolError("l3.trial_sharpes 必须为 <=10000 项的数值 list")
                clean_l3[k] = [_validate_finite_num(x, field_name="l3.trial_sharpes[]") for x in v]
            elif k == "market":
                clean_l3[k] = _validate_bounded_str(v, field_name="l3.market", max_len=64, reject_control=True)
            elif k == "periods_per_year":
                clean_l3[k] = _validate_finite_num(v, field_name="l3.periods_per_year")
        return {"status": "ok", "stage": st_str, "raw_output": clean_l3}

    raise SandboxProtocolError(f"未知 expected_runner_kind: {expected_runner_kind!r}")


# ------------------------------------------------------------------
# AppContainer 子进程侧执行器（零 pickle、物理隔离 fd 0/1）
# ------------------------------------------------------------------
def _is_air_gap_like_exception(exc: BaseException) -> bool:
    if isinstance(exc, (HoldoutAirGapError, PermissionError)):
        return True
    name = type(exc).__name__
    msg = str(exc).lower()
    if name in {"PermissionException", "InvalidInputException"}:
        return True
    if name == "IOException" and any(k in msg for k in ("no files found", "cannot open", "permission", "access")):
        return True
    if isinstance(exc, AttributeError) and any(k in msg for k in ("_safeduckdbconnection", "_conn", "cursor")):
        return True
    return False


def _extract_exc_partial_tokens(exc: BaseException) -> int:
    raw = getattr(exc, "token_cost", 0)
    if type(raw) is int and 0 <= raw <= MAX_TOKEN_COST:
        return raw
    return 0


def _load_spec_callable_in_worker(spec_dict: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
    kind = spec_dict.get("kind")
    cfg = copy.deepcopy(spec_dict.get("config") or {})
    if kind == "import":
        mod_name = spec_dict.get("module")
        qualname = spec_dict.get("qualname")
        if type(mod_name) is not str or not _WORKER_IMPORT_MODULE_RE.match(mod_name):
            raise HoldoutAirGapError(f"沙箱拒绝非白名单模块导入: {mod_name!r}")
        if type(qualname) is not str or not _WORKER_QUALNAME_RE.match(qualname):
            raise HoldoutAirGapError(f"沙箱拒绝非法入口名称: {qualname!r}")
        obj: Any = importlib.import_module(mod_name)
        for attr in qualname.split("."):
            obj = getattr(obj, attr)
        if not callable(obj):
            raise TypeError(f"沙箱入口不可调用: {mod_name}:{qualname}")
        return obj, cfg

    if kind == "source":
        src = spec_dict.get("source")
        ep = spec_dict.get("entrypoint")
        if type(src) is not str or not src.strip() or len(src) > 65_536:
            raise HoldoutAirGapError("沙箱源码描述非法")
        if type(ep) is not str or not _WORKER_IDENTIFIER_RE.match(ep):
            raise HoldoutAirGapError(f"沙箱源码入口名非法: {ep!r}")
        ns: dict[str, Any] = {"__name__": "__edfs_sandbox_eval__"}
        exec(compile(src, "<edfs_sandbox_eval>", "exec"), ns, ns)  # noqa: S102
        fn = ns.get(ep)
        if not callable(fn):
            raise TypeError(f"沙箱源码未定义可调用入口 {ep!r}")
        return fn, cfg

    raise HoldoutAirGapError(f"未知沙箱描述符 kind: {kind!r}")


def _invoke_worker_callable(
    fn: Any,
    pos_args: tuple[Any, ...],
    *,
    dataset: VerifiedDataset,
    config: dict[str, Any],
    session_state: dict[str, Any],
    optional_kwargs: dict[str, Any] | None = None,
) -> Any:
    """在子进程内按声明签名安全注入 dataset / config / session_state 与可选关键字参数并执行。"""
    try:
        sig = inspect.signature(fn)
        params = list(sig.parameters.values())
    except (TypeError, ValueError):
        return fn(*pos_args)

    param_names = sig.parameters
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    pos_params = [
        p for p in params if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    ]

    opt_names = set(optional_kwargs.keys()) if optional_kwargs else set()
    kwargs: dict[str, Any] = {}
    extra_pos: tuple[Any, ...] = ()

    if "dataset" in param_names:
        if (
            len(pos_params) > len(pos_args)
            and pos_params[len(pos_args)].name == "dataset"
            and pos_params[len(pos_args)].kind == inspect.Parameter.POSITIONAL_ONLY
        ):
            extra_pos = (dataset,)
        else:
            kwargs["dataset"] = dataset
    elif len(pos_params) >= len(pos_args) + 1 and pos_params[len(pos_args)].name not in ({"config", "session_state"} | opt_names):
        extra_pos = (dataset,)
    elif has_var_kw:
        kwargs["dataset"] = dataset

    if "config" in param_names or has_var_kw:
        kwargs["config"] = config
    if "session_state" in param_names or has_var_kw:
        kwargs["session_state"] = session_state
    if optional_kwargs:
        for ok, ov in optional_kwargs.items():
            if ok in param_names or has_var_kw:
                kwargs[ok] = ov

    return fn(*pos_args, *extra_pos, **kwargs)


def _worker_main() -> None:
    """运行在 Windows AppContainer 隔离进程内的严格 JSON RPC 循环。"""
    # 先物理隔离 fd 0 与 fd 1：
    # - 协议流迁至私有 dup 句柄，os.write(1, ...) 全部导向 stderr；
    # - 用匿名管道 EOF 替代 fd 0（Windows AppContainer 打开 nul 会 PermissionError）。
    p_in_fd = os.dup(0)
    p_out_fd = os.dup(1)
    os.dup2(2, 1)
    r_eof, w_eof = os.pipe()
    os.close(w_eof)
    os.dup2(r_eof, 0)
    os.close(r_eof)
    sys.stdout = sys.stderr
    sys.stdin = io.StringIO("")
    proto_in = os.fdopen(p_in_fd, "rb", buffering=0)
    proto_out = os.fdopen(p_out_fd, "wb", buffering=0)

    def _read_exact(n: int) -> bytes:
        buf = bytearray()
        while len(buf) < n:
            chunk = proto_in.read(n - len(buf))
            if not chunk:
                break
            buf.extend(chunk)
        return bytes(buf)

    def _recv_json(*, max_bytes: int) -> dict[str, Any] | None:
        hdr = _read_exact(4)
        if len(hdr) < 4:
            return None
        (length,) = struct.unpack(">I", hdr)
        if length == 0 or length > max_bytes:
            raise SandboxProtocolError(f"worker 收到非法长度帧: {length}")
        body = _read_exact(length)
        if len(body) < length:
            return None
        return decode_strict_json_frame(body, max_bytes=max_bytes)

    def _send_json(obj: dict[str, Any], *, max_bytes: int = MAX_RESP_FRAME_BYTES) -> None:
        raw = _encode_strict_json_frame(obj, max_bytes=max_bytes)
        proto_out.write(struct.pack(">I", len(raw)))
        proto_out.write(raw)
        proto_out.flush()

    init_msg = _recv_json(max_bytes=MAX_INIT_FRAME_BYTES)
    if init_msg is None or init_msg.get("cmd") != "init":
        return
    ds_spec = init_msg["dataset_spec"]
    snapshot_map_raw: dict[str, str] = ds_spec.get("snapshot_map") or {}
    snapshot_map = {Path(k).resolve(): Path(v).resolve() for k, v in snapshot_map_raw.items()}
    resolved_files = tuple(Path(p).resolve() for p in (ds_spec.get("resolved_files") or ()))

    sandbox_dataset = VerifiedDataset(
        source_kind=str(ds_spec["source_kind"]),
        max_utc_date=date.fromisoformat(str(ds_spec["max_utc_date"])),
        source_fingerprint=str(ds_spec["source_fingerprint"]),
        data_path=ds_spec.get("data_path"),
        resolved_files=resolved_files,
        _signature="",
        _panel_ref=ds_spec.get("panel_snapshot"),
        _snapshot_map=snapshot_map if ds_spec["source_kind"] == "file" else None,
        _sandbox_view=True,
    )

    # 纵深防御第 2 层（叠加在 Windows AppContainer OS 内核权限之上）：永久锁死 DuckDB 与审计钩子
    _install_permanent_sandbox_guard(
        sandbox_dataset,
        allowed_files=tuple(snapshot_map.values()),
        path_remap=snapshot_map,
    )
    _send_json({"protocol_version": _PROTOCOL_VERSION, "status": "ready"}, max_bytes=MAX_READY_FRAME_BYTES)

    session_state: dict[str, Any] = {}

    while True:
        req = _recv_json(max_bytes=MAX_REQ_FRAME_BYTES)
        if req is None:
            break
        if req.get("cmd") == "shutdown":
            break
        if req.get("cmd") != "run":
            break

        req_id = str(req.get("request_id") or "")
        runner_kind = str(req.get("runner_kind") or "")
        stage_args = req.get("stage_args") or {}

        try:
            task = deserialize_hypothesis_task_strict(req["task"])
            fn, spec_cfg = _load_spec_callable_in_worker(req["spec"])

            if runner_kind == "prism_l1":
                raw_out = _invoke_worker_callable(
                    fn,
                    (task, float(stage_args["fee_multiplier"])),
                    dataset=sandbox_dataset,
                    config=spec_cfg,
                    session_state=session_state,
                )
                if type(raw_out) is not dict:
                    raise TypeError(f"L1 评估器必须返回原生 dict 指标（禁止返回 StageResult/自定义对象），收到 {type(raw_out).__name__}")
                resp: dict[str, Any] = {
                    "protocol_version": _PROTOCOL_VERSION,
                    "request_id": req_id,
                    "status": "ok",
                    "stage": "L1",
                    "raw_output": raw_out,
                }
            elif runner_kind == "prism_l2":
                raw_out = _invoke_worker_callable(
                    fn,
                    (task, float(stage_args["perturbation_pct"])),
                    dataset=sandbox_dataset,
                    config=spec_cfg,
                    session_state=session_state,
                    optional_kwargs={"max_token_budget": int(stage_args["max_token_budget"])},
                )
                if isinstance(raw_out, StageResult):
                    raise TypeError("L2 评估器禁止直接返回 StageResult，必须返回邻域夏普列表或白名单 dict")
                if type(raw_out) is tuple:
                    raw_out = list(raw_out)
                if type(raw_out) is dict and type(raw_out.get("neighbor_sharpes")) is tuple:
                    raw_out = dict(raw_out)
                    raw_out["neighbor_sharpes"] = list(raw_out["neighbor_sharpes"])
                resp = {
                    "protocol_version": _PROTOCOL_VERSION,
                    "request_id": req_id,
                    "status": "ok",
                    "stage": "L2",
                    "raw_output": raw_out,
                }
            elif runner_kind == "prism_l3":
                raw_out = _invoke_worker_callable(
                    fn,
                    (task, float(stage_args["slippage_multiplier"]), int(stage_args["max_token_budget"])),
                    dataset=sandbox_dataset,
                    config=spec_cfg,
                    session_state=session_state,
                )
                if type(raw_out) is not dict:
                    raise TypeError(f"L3 评估器必须返回原生 dict 统计量（禁止返回 StageResult/自定义对象），收到 {type(raw_out).__name__}")
                resp = {
                    "protocol_version": _PROTOCOL_VERSION,
                    "request_id": req_id,
                    "status": "ok",
                    "stage": "L3",
                    "raw_output": raw_out,
                }
            else:
                raise HoldoutAirGapError(f"未知或已禁止的 runner_kind: {runner_kind!r}")
        except BaseException as exc:  # noqa: BLE001
            if _is_air_gap_like_exception(exc):
                resp = {
                    "protocol_version": _PROTOCOL_VERSION,
                    "request_id": req_id,
                    "status": "air_gap_error",
                    "exc_type": type(exc).__name__[:128],
                    "message": str(exc)[:4096],
                }
            else:
                resp = {
                    "protocol_version": _PROTOCOL_VERSION,
                    "request_id": req_id,
                    "status": "runtime_error",
                    "exc_type": type(exc).__name__[:128],
                    "message": str(exc)[:4096],
                    "token_cost": _extract_exc_partial_tokens(exc),
                }

        try:
            _send_json(resp, max_bytes=MAX_RESP_FRAME_BYTES)
        except Exception as enc_exc:  # noqa: BLE001
            fallback = {
                "protocol_version": _PROTOCOL_VERSION,
                "request_id": req_id,
                "status": "runtime_error",
                "exc_type": type(enc_exc).__name__[:128],
                "message": f"worker 响应编码失败: {enc_exc}"[:4096],
                "token_cost": 0,
            }
            _send_json(fallback, max_bytes=MAX_ERROR_RESP_FRAME_BYTES)


def _classify_and_extract_runner(
    expected_stage: FunnelStage,
    runner: Any,
) -> tuple[str, SandboxEvaluatorSpec | None]:
    """零魔术方法精确校验 runner 类型：仅允许原生 PrismQuantL1/L2/L3Adapter，禁止任何跳过父进程门禁的 runner。"""
    tr = type(runner)
    if expected_stage == FunnelStage.L1_FAST_SCREEN and tr is PrismQuantL1Adapter:
        return "prism_l1", runner.evaluator_spec
    if expected_stage == FunnelStage.L2_ROBUSTNESS and tr is PrismQuantL2Adapter:
        return "prism_l2", runner.perturbation_spec
    if expected_stage == FunnelStage.L3_REDTEAM and tr is PrismQuantL3Adapter:
        return "prism_l3", runner.evaluator_spec

    raise HoldoutAirGapError(
        f"阶段 {expected_stage.value} 仅允许原生 PrismQuantL*Adapter（禁止绕过父进程门禁），"
        f"拒绝类型 {_safe_type_name(runner)}"
    )


def _build_stage_args_payload(
    expected_stage: FunnelStage,
    runner_kind: str,
    stage_args: tuple[Any, ...],
) -> dict[str, Any]:
    if runner_kind == "prism_l1":
        if len(stage_args) != 2:
            raise HoldoutAirGapError("L1 参数数量错误")
        return {"fee_multiplier": float(stage_args[0])}
    if runner_kind == "prism_l2":
        if len(stage_args) != 2:
            raise HoldoutAirGapError("L2 参数数量错误")
        return {
            "perturbation_pct": float(stage_args[0]),
            "max_token_budget": int(stage_args[1]),
        }
    if runner_kind == "prism_l3":
        if len(stage_args) != 3:
            raise HoldoutAirGapError("L3 参数数量错误")
        return {
            "slippage_multiplier": float(stage_args[1]),
            "max_token_budget": int(stage_args[2]),
        }
    raise HoldoutAirGapError(f"不支持的沙箱 runner_kind: {runner_kind!r} (stage={expected_stage.value})")


class AppContainerTrialSession:
    """单次试验专属的隔离执行会话（Windows 使用 AppContainer+Job Object，POSIX 使用独立进程组隔离；全链路严格 JSON，零 pickle）。"""

    def __init__(self, bound_dataset: VerifiedDataset, *, timeout_s: float = 60.0) -> None:
        self._bound_dataset = bound_dataset
        self._timeout_s = max(1.0, float(timeout_s))
        self._use_win32 = bool(_IS_WINDOWS)
        self._snap_dir: Path | None = None
        self._snapshot_map: dict[Path, Path] = {}
        self._sid_ptr: ctypes.c_void_p | None = None
        self._proc_lock = threading.Lock()
        self._h_process: wt.HANDLE | None = None
        self._h_thread: wt.HANDLE | None = None
        self._h_job: wt.HANDLE | None = None
        self._h_stdin_w: wt.HANDLE | None = None
        self._h_stdout_r: wt.HANDLE | None = None
        self._h_stderr_r: wt.HANDLE | None = None
        self._posix_proc: subprocess.Popen[bytes] | None = None
        self._stderr_buf = bytearray()
        self._stderr_truncated = False
        self._stderr_thread: threading.Thread | None = None
        self._timed_out = False
        self._closed = False
        self._start()

    @staticmethod
    def _kill_posix_tree(proc: subprocess.Popen[bytes] | None) -> None:
        if proc is None:
            return
        try:
            if hasattr(os, "killpg") and os.name != "nt":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except ProcessLookupError:
            pass
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass

    def _terminate_on_timeout(self) -> None:
        """超时看门狗：仅持锁终止 Job/进程组进程树与子进程（绝不在定时器线程 CloseHandle），OS 断管自动解除主线程阻塞。"""
        with self._proc_lock:
            self._timed_out = True
            if self._closed:
                return
            if self._use_win32:
                h_job = self._h_job
                h_proc = self._h_process
                if h_job is not None or h_proc is not None:
                    try:
                        _, _, kernel32 = _win32_libs()
                        if h_job is not None:
                            kernel32.TerminateJobObject(h_job, 1)
                        if h_proc is not None:
                            kernel32.TerminateProcess(h_proc, 1)
                    except Exception:  # noqa: BLE001
                        pass
            else:
                self._kill_posix_tree(self._posix_proc)

    def _prepare_snapshot(self, sid_str: str) -> dict[str, Any]:
        snap_dir = Path(tempfile.mkdtemp(prefix="edfs_snap_")).resolve()
        self._snap_dir = snap_dir
        ds = self._bound_dataset

        if ds.source_kind == "file":
            smap: dict[Path, Path] = {}
            for idx, orig in enumerate(ds.resolved_files):
                orig_r = Path(orig).resolve()
                dst = (snap_dir / f"{idx:03d}_{orig_r.name}").resolve()
                shutil.copyfile(orig_r, dst)
                if not self._use_win32:
                    try:
                        os.chmod(dst, 0o444)
                    except OSError:
                        pass
                smap[orig_r] = dst
            self._snapshot_map = smap
            if self._use_win32:
                _grant_appcontainer_readonly_dir(snap_dir, sid_str)
            return {
                "source_kind": "file",
                "max_utc_date": ds.max_utc_date.isoformat(),
                "source_fingerprint": ds.source_fingerprint,
                "data_path": ds.data_path,
                "resolved_files": [str(p) for p in ds.resolved_files],
                "snapshot_map": {str(k): str(v) for k, v in smap.items()},
                "panel_snapshot": None,
            }

        if ds.source_kind == "panel":
            if self._use_win32:
                _grant_appcontainer_readonly_dir(snap_dir, sid_str)
            raw_panel = ds.get_panel()
            panel_copy = validate_strict_panel_structure(raw_panel, clone_for_json=True)
            return {
                "source_kind": "panel",
                "max_utc_date": ds.max_utc_date.isoformat(),
                "source_fingerprint": ds.source_fingerprint,
                "data_path": None,
                "resolved_files": [],
                "snapshot_map": {},
                "panel_snapshot": panel_copy,
            }

        raise HoldoutAirGapError(f"不支持的数据句柄类型: {ds.source_kind!r}")

    def _start(self) -> None:
        if self._use_win32:
            self._start_win32()
        else:
            self._start_posix()

    def _start_posix(self) -> None:
        timer: threading.Timer | None = None
        try:
            ds_spec = self._prepare_snapshot("")
            assert self._snap_dir is not None
            repo_root_str = str(ROOT.resolve())
            no_rt_str = str((self._snap_dir / "_no_runtime").resolve())
            bootstrap, _ = _build_appcontainer_bootstrap_cmd(
                sys.executable,
                repo_root=repo_root_str,
                no_runtime_dir=no_rt_str,
            )
            child_env = dict(os.environ)
            child_env["PRISMQUANT_RUNTIME_DIR"] = no_rt_str
            child_env["NUMBA_DISABLE_JIT"] = "1"
            child_env["PYTHONDONTWRITEBYTECODE"] = "1"

            popen_kwargs: dict[str, Any] = {
                "stdin": subprocess.PIPE,
                "stdout": subprocess.PIPE,
                "stderr": subprocess.PIPE,
                "bufsize": 0,
                "cwd": str(self._snap_dir),
                "env": child_env,
                "close_fds": True,
            }
            if os.name != "nt":
                popen_kwargs["start_new_session"] = True
            else:
                popen_kwargs["creationflags"] = _CREATE_NO_WINDOW

            proc = subprocess.Popen(
                [sys.executable, "-I", "-B", "-c", bootstrap],
                **popen_kwargs,
            )
            with self._proc_lock:
                self._posix_proc = proc

            def _drain_stderr_posix() -> None:
                err_stream = proc.stderr
                if err_stream is None:
                    return
                while True:
                    try:
                        chunk = err_stream.read(4096)
                    except Exception:  # noqa: BLE001
                        break
                    if not chunk:
                        break
                    remaining = MAX_STDERR_CAPTURE_BYTES - len(self._stderr_buf)
                    if remaining > 0:
                        self._stderr_buf.extend(chunk[:remaining])
                        if len(chunk) > remaining:
                            self._stderr_truncated = True
                    else:
                        self._stderr_truncated = True

            self._stderr_thread = threading.Thread(target=_drain_stderr_posix, daemon=True)
            self._stderr_thread.start()

            timer = threading.Timer(self._timeout_s, self._terminate_on_timeout)
            timer.daemon = True
            timer.start()

            init_msg = {
                "protocol_version": _PROTOCOL_VERSION,
                "cmd": "init",
                "dataset_spec": ds_spec,
            }
            assert proc.stdin is not None and proc.stdout is not None
            _send_json_frame_stream(proc.stdin, init_msg, max_bytes=MAX_INIT_FRAME_BYTES)
            ready_res = _recv_json_frame_stream(proc.stdout, max_bytes=MAX_READY_FRAME_BYTES)
            timer.cancel()
            if self._timed_out:
                raise HoldoutAirGapError(f"隔离沙箱进程握手超时 ({self._timeout_s:.1f}s)")
            if ready_res is None:
                stderr_txt = self._collect_stderr()
                raise HoldoutAirGapError(f"隔离沙箱进程初始化异常中止: {stderr_txt[:1500]}")
            ready_msg, _ = ready_res
            _validate_ready_frame(ready_msg)
        except BaseException:
            if timer is not None:
                timer.cancel()
            self.close()
            raise

    def _start_win32(self) -> None:
        _, advapi32, kernel32 = _win32_libs()
        sid_ptr, sid_str = _acquire_appcontainer_sid()
        self._sid_ptr = sid_ptr
        timer: threading.Timer | None = None
        try:
            ds_spec = self._prepare_snapshot(sid_str)

            sa = _SECURITY_ATTRIBUTES(ctypes.sizeof(_SECURITY_ATTRIBUTES), None, True)
            h_in_r, h_in_w = wt.HANDLE(), wt.HANDLE()
            h_out_r, h_out_w = wt.HANDLE(), wt.HANDLE()
            h_err_r, h_err_w = wt.HANDLE(), wt.HANDLE()
            child_handles: list[wt.HANDLE] = []
            parent_handles: list[wt.HANDLE] = []
            attr_buf: Any = None
            attr_initialized = False
            parent_handles_owned = False
            h_job: wt.HANDLE | None = None
            job_owned = False
            pi = _PROCESS_INFORMATION()
            proc_created = False
            proc_owned = False

            try:
                if not kernel32.CreatePipe(ctypes.byref(h_in_r), ctypes.byref(h_in_w), ctypes.byref(sa), 0):
                    raise HoldoutAirGapError("创建 AppContainer stdin 管道失败")
                child_handles.append(h_in_r)
                parent_handles.append(h_in_w)

                if not kernel32.CreatePipe(ctypes.byref(h_out_r), ctypes.byref(h_out_w), ctypes.byref(sa), 0):
                    raise HoldoutAirGapError("创建 AppContainer stdout 管道失败")
                child_handles.append(h_out_w)
                parent_handles.append(h_out_r)

                if not kernel32.CreatePipe(ctypes.byref(h_err_r), ctypes.byref(h_err_w), ctypes.byref(sa), 0):
                    raise HoldoutAirGapError("创建 AppContainer stderr 管道失败")
                child_handles.append(h_err_w)
                parent_handles.append(h_err_r)

                kernel32.SetHandleInformation(h_in_w, _HANDLE_FLAG_INHERIT, 0)
                kernel32.SetHandleInformation(h_out_r, _HANDLE_FLAG_INHERIT, 0)
                kernel32.SetHandleInformation(h_err_r, _HANDLE_FLAG_INHERIT, 0)

                # 显式 2 项属性列表：AppContainer 安全能力 + 严格 HANDLE_LIST（仅允许继承三条管道端）
                attr_size = ctypes.c_size_t(0)
                kernel32.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(attr_size))
                if attr_size.value == 0:
                    raise HoldoutAirGapError("查询 AppContainer 进程属性列表大小失败")
                attr_buf = ctypes.create_string_buffer(attr_size.value)
                if not kernel32.InitializeProcThreadAttributeList(attr_buf, 2, 0, ctypes.byref(attr_size)):
                    raise HoldoutAirGapError("初始化 AppContainer 进程属性列表失败")
                attr_initialized = True

                sec_caps = _SECURITY_CAPABILITIES(sid_ptr, None, 0, 0)
                handle_list = (wt.HANDLE * 3)(h_in_r, h_out_w, h_err_w)
                ok_attr1 = kernel32.UpdateProcThreadAttribute(
                    attr_buf,
                    0,
                    _PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES,
                    ctypes.byref(sec_caps),
                    ctypes.sizeof(sec_caps),
                    None,
                    None,
                )
                ok_attr2 = kernel32.UpdateProcThreadAttribute(
                    attr_buf,
                    0,
                    _PROC_THREAD_ATTRIBUTE_HANDLE_LIST,
                    handle_list,
                    ctypes.sizeof(handle_list),
                    None,
                    None,
                )
                if not (ok_attr1 and ok_attr2):
                    raise HoldoutAirGapError("绑定 AppContainer 安全能力或句柄白名单失败")

                si = _STARTUPINFOEXW()
                si.StartupInfo.cb = ctypes.sizeof(_STARTUPINFOEXW)
                si.StartupInfo.dwFlags = _STARTF_USESTDHANDLES
                si.StartupInfo.hStdInput = h_in_r
                si.StartupInfo.hStdOutput = h_out_w
                si.StartupInfo.hStdError = h_err_w
                si.lpAttributeList = ctypes.addressof(attr_buf)

                repo_root_str = str(ROOT.resolve())
                no_rt_str = str((self._snap_dir / "_no_runtime").resolve())
                _, cmd = _build_appcontainer_bootstrap_cmd(
                    sys.executable,
                    repo_root=repo_root_str,
                    no_runtime_dir=no_rt_str,
                )

                # 创建 Win32 Job Object（KILL_ON_JOB_CLOSE），确保父进程关闭或崩溃时连同全部孙进程一并自动销毁
                raw_job = kernel32.CreateJobObjectW(None, None)
                if not raw_job:
                    raise HoldoutAirGapError(f"创建 AppContainer Job Object 失败 (WinError={ctypes.get_last_error()})")
                h_job = wt.HANDLE(raw_job)
                job_info = _JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
                job_info.BasicLimitInformation.LimitFlags = _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
                if not kernel32.SetInformationJobObject(
                    h_job,
                    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION_CLASS,
                    ctypes.byref(job_info),
                    ctypes.sizeof(job_info),
                ):
                    raise HoldoutAirGapError(
                        f"配置 AppContainer Job Object KILL_ON_JOB_CLOSE 失败 (WinError={ctypes.get_last_error()})"
                    )

                ok_cp = kernel32.CreateProcessW(
                    None,
                    ctypes.create_unicode_buffer(cmd),
                    None,
                    None,
                    True,
                    _EXTENDED_STARTUPINFO_PRESENT | _CREATE_NO_WINDOW | _CREATE_SUSPENDED,
                    None,
                    str(self._snap_dir),
                    ctypes.byref(si),
                    ctypes.byref(pi),
                )
                err_cp = ctypes.get_last_error()
                if not ok_cp:
                    raise HoldoutAirGapError(f"启动 Windows AppContainer 隔离进程失败 (WinError={err_cp})")
                proc_created = True

                if not kernel32.AssignProcessToJobObject(h_job, pi.hProcess):
                    assign_err = ctypes.get_last_error()
                    raise HoldoutAirGapError(f"将 AppContainer 隔离进程绑定至 Job Object 失败 (WinError={assign_err})")

                if kernel32.ResumeThread(pi.hThread) == 0xFFFFFFFF:
                    resume_err = ctypes.get_last_error()
                    raise HoldoutAirGapError(f"恢复 AppContainer 隔离进程主线程失败 (WinError={resume_err})")

                with self._proc_lock:
                    self._h_process = pi.hProcess
                    self._h_thread = pi.hThread
                    self._h_job = h_job
                    self._h_stdin_w = h_in_w
                    self._h_stdout_r = h_out_r
                    self._h_stderr_r = h_err_r
                proc_owned = True
                job_owned = True
                parent_handles_owned = True
            finally:
                if attr_initialized and attr_buf is not None:
                    kernel32.DeleteProcThreadAttributeList(attr_buf)
                for h in child_handles:
                    if h:
                        kernel32.CloseHandle(h)
                if proc_created and not proc_owned:
                    try:
                        kernel32.TerminateProcess(pi.hProcess, 1)
                    except Exception:  # noqa: BLE001
                        pass
                    if pi.hThread:
                        kernel32.CloseHandle(pi.hThread)
                    if pi.hProcess:
                        kernel32.CloseHandle(pi.hProcess)
                if h_job is not None and not job_owned:
                    kernel32.CloseHandle(h_job)
                if not parent_handles_owned:
                    for h in parent_handles:
                        if h:
                            kernel32.CloseHandle(h)

            def _drain_stderr() -> None:
                while True:
                    chunk = ctypes.create_string_buffer(4096)
                    nread = wt.DWORD(0)
                    ok = kernel32.ReadFile(h_err_r, chunk, 4096, ctypes.byref(nread), None)
                    if not ok or nread.value == 0:
                        break
                    remaining = MAX_STDERR_CAPTURE_BYTES - len(self._stderr_buf)
                    if remaining > 0:
                        self._stderr_buf.extend(chunk.raw[: min(nread.value, remaining)])
                        if nread.value > remaining:
                            self._stderr_truncated = True
                    else:
                        self._stderr_truncated = True

            self._stderr_thread = threading.Thread(target=_drain_stderr, daemon=True)
            self._stderr_thread.start()

            timer = threading.Timer(self._timeout_s, self._terminate_on_timeout)
            timer.daemon = True
            timer.start()

            init_msg = {
                "protocol_version": _PROTOCOL_VERSION,
                "cmd": "init",
                "dataset_spec": ds_spec,
            }
            _send_json_frame_win32(kernel32, self._h_stdin_w, init_msg, max_bytes=MAX_INIT_FRAME_BYTES)
            ready_res = _recv_json_frame_win32(kernel32, self._h_stdout_r, max_bytes=MAX_READY_FRAME_BYTES)
            timer.cancel()
            if self._timed_out:
                raise HoldoutAirGapError(f"AppContainer 隔离进程握手超时 ({self._timeout_s:.1f}s)")
            if ready_res is None:
                stderr_txt = self._collect_stderr()
                raise HoldoutAirGapError(f"AppContainer 隔离进程初始化异常中止: {stderr_txt[:1500]}")
            ready_msg, _ = ready_res
            _validate_ready_frame(ready_msg)
        except BaseException:
            if timer is not None:
                timer.cancel()
            self.close()
            raise

    def _collect_stderr(self) -> str:
        if self._stderr_thread is not None and self._stderr_thread.is_alive():
            self._stderr_thread.join(timeout=0.3)
        txt = bytes(self._stderr_buf).decode("utf-8", errors="replace").strip()
        if self._stderr_truncated:
            txt += " ...[stderr truncated at 64KiB]"
        return txt

    def run_stage(
        self,
        expected_stage: FunnelStage,
        runner: Any,
        task: HypothesisTask,
        *stage_args: Any,
    ) -> tuple[StageResult, dict[str, Any]]:
        """在 Windows AppContainer 隔离进程中执行单个漏斗阶段，严格 JSON 传输，门禁判定留在父进程。"""
        if type(expected_stage) is not FunnelStage or expected_stage not in {
            FunnelStage.L1_FAST_SCREEN,
            FunnelStage.L2_ROBUSTNESS,
            FunnelStage.L3_REDTEAM,
        }:
            raise HoldoutAirGapError(f"非法沙箱阶段: {_safe_type_name(expected_stage)}")

        runner_kind, spec = _classify_and_extract_runner(expected_stage, runner)

        # 未注入 spec 的 PrismQuantL*Adapter 直接在父进程 fail-closed（无需 IPC）
        if spec is None:
            if runner_kind == "prism_l1":
                return (
                    StageResult(
                        stage=FunnelStage.L1_FAST_SCREEN,
                        passed=False,
                        kill_reason_code="L1_EVALUATOR_MISSING",
                        detail="未注入可信 L1 回测评估器，fail-closed 拒绝从 task.params 自证",
                    ),
                    {},
                )
            if runner_kind == "prism_l2":
                return (
                    StageResult(
                        stage=FunnelStage.L2_ROBUSTNESS,
                        passed=False,
                        kill_reason_code="L2_PERTURBATION_FN_MISSING",
                        token_cost=0,
                        detail="未注入可信 L2 参数邻域扰动评估器，fail-closed 拒绝默认放行",
                    ),
                    {},
                )
            if runner_kind == "prism_l3":
                return (
                    StageResult(
                        stage=FunnelStage.L3_REDTEAM,
                        passed=False,
                        kill_reason_code="L3_EVALUATOR_MISSING",
                        token_cost=0,
                        detail="未注入可信 L3 红队评估器，fail-closed 拒绝从 task.params 自证",
                    ),
                    {},
                )
            raise HoldoutAirGapError("缺少有效的 SandboxEvaluatorSpec")

        if self._closed:
            raise HoldoutAirGapError("AppContainer 隔离会话已关闭")
        if self._use_win32:
            if self._h_stdin_w is None or self._h_stdout_r is None:
                raise HoldoutAirGapError("AppContainer 隔离会话已关闭")
        else:
            if self._posix_proc is None or self._posix_proc.stdin is None or self._posix_proc.stdout is None:
                raise HoldoutAirGapError("隔离沙箱会话已关闭")

        # 父进程零魔术方法纯 JSON 打包（绝不接触任何用户对象/闭包/pickle）
        task_wire = serialize_hypothesis_task_strict(task)
        spec_wire = spec.to_wire_dict()
        stage_args_wire = _build_stage_args_payload(expected_stage, runner_kind, stage_args)
        req_id = secrets.token_hex(16)
        req_msg = {
            "protocol_version": _PROTOCOL_VERSION,
            "cmd": "run",
            "request_id": req_id,
            "stage": expected_stage.value,
            "runner_kind": runner_kind,
            "spec": spec_wire,
            "task": task_wire,
            "stage_args": stage_args_wire,
        }

        kernel32 = _win32_libs()[2] if self._use_win32 else None
        timer = threading.Timer(self._timeout_s, self._terminate_on_timeout)
        timer.daemon = True
        timer.start()
        try:
            if self._use_win32:
                _send_json_frame_win32(kernel32, self._h_stdin_w, req_msg, max_bytes=MAX_REQ_FRAME_BYTES)
                recv_res = _recv_json_frame_win32(kernel32, self._h_stdout_r, max_bytes=MAX_RESP_FRAME_BYTES)
            else:
                assert self._posix_proc is not None and self._posix_proc.stdin is not None and self._posix_proc.stdout is not None
                _send_json_frame_stream(self._posix_proc.stdin, req_msg, max_bytes=MAX_REQ_FRAME_BYTES)
                recv_res = _recv_json_frame_stream(self._posix_proc.stdout, max_bytes=MAX_RESP_FRAME_BYTES)
        except SandboxProtocolError:
            timer.cancel()
            self.close()
            raise
        except OSError as exc:
            timer.cancel()
            timed_out = self._timed_out
            stderr_txt = self._collect_stderr()
            self.close()
            if timed_out:
                raise SandboxRuntimeError(
                    "SandboxTimeout",
                    f"AppContainer 阶段 {expected_stage.value} 执行超时 ({self._timeout_s:.1f}s)",
                    token_cost=0,
                ) from exc
            raise SandboxRuntimeError(
                "SandboxPipeBroken",
                f"AppContainer 隔离进程管道中断: {exc} ({stderr_txt[:200]})",
                token_cost=0,
            ) from exc
        finally:
            timer.cancel()

        if self._timed_out:
            self.close()
            raise SandboxRuntimeError(
                "SandboxTimeout",
                f"AppContainer 阶段 {expected_stage.value} 执行超时 ({self._timeout_s:.1f}s)",
                token_cost=0,
            )

        if recv_res is None:
            exit_code_val: int | None = 0
            if self._use_win32:
                exit_code = wt.DWORD(0)
                if self._h_process is not None:
                    kernel32.WaitForSingleObject(self._h_process, 2000)
                    kernel32.GetExitCodeProcess(self._h_process, ctypes.byref(exit_code))
                exit_code_val = exit_code.value
            elif self._posix_proc is not None:
                try:
                    exit_code_val = self._posix_proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    exit_code_val = self._posix_proc.poll()
            stderr_txt = self._collect_stderr()
            self.close()
            raise SandboxRuntimeError(
                "SandboxProcessCrashed",
                f"AppContainer 隔离进程异常退出 (exit_code={exit_code_val}): {stderr_txt[:240]}",
                token_cost=0,
            )

        resp_obj, resp_len = recv_res
        try:
            validated = validate_run_response_payload(
                resp_obj,
                expected_request_id=req_id,
                expected_stage=expected_stage,
                expected_runner_kind=runner_kind,
                frame_bytes=resp_len,
            )
        except SandboxProtocolError:
            # 任何协议违例立即销毁子进程，防止帧失步影响后续阶段
            self.close()
            raise

        status = validated["status"]
        if status == "air_gap_error":
            raise HoldoutAirGapError(
                f"AppContainer 隔离沙箱拦截 ({validated['exc_type']}): {validated['message']}"
            )
        if status == "runtime_error":
            raise SandboxRuntimeError(
                validated["exc_type"],
                validated["message"],
                token_cost=validated["token_cost"],
            )

        # status == "ok": 全部门禁判定与 DSR 计算无条件在可信父进程完成
        if runner_kind == "prism_l1":
            raw_out = validated["raw_output"]
            meta = dict(raw_out.get("metadata") or {})
            res_l1 = runner.evaluate_raw_output(raw_out, int(stage_args[1]))
            return res_l1, meta

        if runner_kind == "prism_l2":
            res_l2 = runner.evaluate_raw_output(
                validated["raw_output"],
                max_token_budget=int(stage_args[1]),
            )
            return res_l2, {}

        if runner_kind == "prism_l3":
            res_l3 = runner.evaluate_raw_output(
                validated["raw_output"],
                cumulative_effective_n=float(stage_args[0]),
                slippage_multiplier=float(stage_args[1]),
                max_token_budget=int(stage_args[2]),
            )
            return res_l3, {}

        raise SandboxProtocolError(f"未知 runner_kind: {runner_kind!r}")

    def close(self) -> None:
        with self._proc_lock:
            if self._closed:
                return
            self._closed = True
            timed_out = self._timed_out
            use_win32 = self._use_win32
            h_stdin_w = self._h_stdin_w
            h_process = self._h_process
            h_thread = self._h_thread
            h_job = self._h_job
            h_stdout_r = self._h_stdout_r
            h_stderr_r = self._h_stderr_r
            posix_proc = self._posix_proc
            self._h_stdin_w = None
            self._h_process = None
            self._h_thread = None
            self._h_job = None
            self._h_stdout_r = None
            self._h_stderr_r = None
            self._posix_proc = None

        if not use_win32:
            try:
                if posix_proc is not None:
                    if posix_proc.stdin is not None:
                        if not timed_out and posix_proc.poll() is None:
                            close_watchdog = threading.Timer(0.5, self._kill_posix_tree, args=(posix_proc,))
                            close_watchdog.daemon = True
                            close_watchdog.start()
                            try:
                                _send_json_frame_stream(
                                    posix_proc.stdin,
                                    {"protocol_version": _PROTOCOL_VERSION, "cmd": "shutdown"},
                                    max_bytes=MAX_READY_FRAME_BYTES,
                                )
                            except Exception:  # noqa: BLE001
                                pass
                            finally:
                                close_watchdog.cancel()
                        try:
                            posix_proc.stdin.close()
                        except Exception:  # noqa: BLE001
                            pass

                    try:
                        posix_proc.wait(timeout=1.5)
                    except subprocess.TimeoutExpired:
                        self._kill_posix_tree(posix_proc)
                        try:
                            posix_proc.wait(timeout=1.0)
                        except subprocess.TimeoutExpired:
                            pass

                    if posix_proc.stdout is not None:
                        try:
                            posix_proc.stdout.close()
                        except Exception:  # noqa: BLE001
                            pass
                    if self._stderr_thread is not None and self._stderr_thread.is_alive():
                        self._stderr_thread.join(timeout=1.5)
                    if posix_proc.stderr is not None and (
                        self._stderr_thread is None or not self._stderr_thread.is_alive()
                    ):
                        try:
                            posix_proc.stderr.close()
                        except Exception:  # noqa: BLE001
                            pass
            finally:
                if self._snap_dir is not None:
                    try:
                        for f in self._snap_dir.rglob("*"):
                            try:
                                os.chmod(f, 0o600 if f.is_file() else 0o700)
                            except OSError:
                                pass
                        os.chmod(self._snap_dir, 0o700)
                    except OSError:
                        pass
                    try:
                        shutil.rmtree(self._snap_dir, ignore_errors=True)
                    except OSError:
                        pass
                    self._snap_dir = None
            return

        _, advapi32, kernel32 = _win32_libs()
        try:
            def _force_kill_tree() -> None:
                if h_job is not None:
                    try:
                        kernel32.TerminateJobObject(h_job, 1)
                    except Exception:  # noqa: BLE001
                        pass
                if h_process is not None:
                    try:
                        kernel32.TerminateProcess(h_process, 1)
                    except Exception:  # noqa: BLE001
                        pass

            if h_stdin_w is not None:
                should_send_shutdown = (
                    not timed_out
                    and (h_process is None or kernel32.WaitForSingleObject(h_process, 0) == _WAIT_TIMEOUT)
                )
                if should_send_shutdown:
                    close_watchdog = threading.Timer(0.5, _force_kill_tree)
                    close_watchdog.daemon = True
                    close_watchdog.start()
                    try:
                        _send_json_frame_win32(
                            kernel32,
                            h_stdin_w,
                            {"protocol_version": _PROTOCOL_VERSION, "cmd": "shutdown"},
                            max_bytes=MAX_READY_FRAME_BYTES,
                        )
                    except Exception:  # noqa: BLE001
                        pass
                    finally:
                        close_watchdog.cancel()
                kernel32.CloseHandle(h_stdin_w)

            if h_process is not None:
                wait_rc = kernel32.WaitForSingleObject(h_process, 1500)
                if wait_rc == _WAIT_TIMEOUT:
                    _force_kill_tree()
                    kernel32.WaitForSingleObject(h_process, 1000)
                kernel32.CloseHandle(h_process)
            if h_job is not None:
                try:
                    kernel32.TerminateJobObject(h_job, 1)
                except Exception:  # noqa: BLE001
                    pass
                kernel32.CloseHandle(h_job)
            if h_thread is not None:
                kernel32.CloseHandle(h_thread)
            if h_stdout_r is not None:
                kernel32.CloseHandle(h_stdout_r)
            # 先等待子进程及 Job 进程树完全退出以关闭 stderr 写端，让 _drain_stderr 经正常 EOF 退出后再关闭 h_stderr_r
            if self._stderr_thread is not None and self._stderr_thread.is_alive():
                self._stderr_thread.join(timeout=1.5)
            if h_stderr_r is not None and (self._stderr_thread is None or not self._stderr_thread.is_alive()):
                kernel32.CloseHandle(h_stderr_r)
        finally:
            if self._sid_ptr is not None:
                try:
                    advapi32.FreeSid(self._sid_ptr)
                except Exception:  # noqa: BLE001
                    pass
                self._sid_ptr = None
            if self._snap_dir is not None:
                try:
                    shutil.rmtree(self._snap_dir, ignore_errors=True)
                except OSError:
                    pass
                self._snap_dir = None

    def __enter__(self) -> "AppContainerTrialSession":
        return self

    def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> None:
        self.close()


__all__ = [
    "AppContainerTrialSession",
    "MAX_ERROR_RESP_FRAME_BYTES",
    "MAX_INIT_FRAME_BYTES",
    "MAX_READY_FRAME_BYTES",
    "MAX_REQ_FRAME_BYTES",
    "MAX_RESP_FRAME_BYTES",
    "SandboxEvaluatorSpec",
    "SandboxProtocolError",
    "SandboxRuntimeError",
    "decode_strict_json_frame",
    "validate_run_response_payload",
]
