"""PrismQuant EDFS (Event-Driven Falsification Scheduler) 核心数据模型与异常定义。"""

from __future__ import annotations

import ast
import contextlib
import copy
import hashlib
import math
import os
import re
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import date, datetime
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Iterator, Literal, Mapping, Sequence


class SchedulerState(str, Enum):
    SLEEPING = "SLEEPING"
    TRIAGING = "TRIAGING"
    FUNNEL_RUNNING = "FUNNEL_RUNNING"
    TRIPPED = "TRIPPED"


class TriggerEventType(str, Enum):
    PAPER_DRIFT = "PAPER_DRIFT"              # P0: 模拟盘与回测偏差（最高优抢占）
    DATA_INGESTED = "DATA_INGESTED"          # P1: 新批次行情/财报/资金费率落盘
    REGIME_SHIFT = "REGIME_SHIFT"            # P1: 波动率或相关性换挡
    ALPHA_DECAY = "ALPHA_DECAY"              # P2: 观察池滚动 IC/胜率衰减
    MANUAL_HYPOTHESIS = "MANUAL_HYPOTHESIS"  # P2: 人工预注册新假设


class FunnelStage(str, Enum):
    L0_STATIC = "L0"
    L1_FAST_SCREEN = "L1"
    L2_ROBUSTNESS = "L2"
    L3_REDTEAM = "L3"


class TrialStatus(str, Enum):
    KILLED_L0 = "KILLED_L0"
    KILLED_L1 = "KILLED_L1"
    KILLED_L2 = "KILLED_L2"
    KILLED_L3 = "KILLED_L3"
    CANDIDATE_PAPER = "CANDIDATE_PAPER"
    FROZEN = "FROZEN"
    ABORTED_ERROR = "ABORTED_ERROR"


class AirGapMode(str, Enum):
    ARCHIVE = "archive"  # 历史归档模式：严格早于 holdout_seal_after_date (如 2025-01-01)
    ROLLING = "rolling"  # 实时滚动模式：严格留出尾部滚动窗口（适配 2026+ 实时行情）


class PolicyValidationError(ValueError):
    """EDFS 策略配置文件缺失关键字段或违反安全铁律时抛出。"""


class HoldoutAirGapError(PermissionError):
    """尝试在自动调度中访问封存留出集（2025+ 或滚动封存尾窗）时抛出。"""


class CircuitBreakerTrippedError(RuntimeError):
    """触发每日试验上限、Token 预算、变异深度冻结或连续报错熔断时抛出。"""


class DuplicateTrialIdError(ValueError):
    """尝试重放已入账或正在并发执行中的重复 trial_id 时抛出（不触发熔断器）。"""


class SandboxProtocolError(HoldoutAirGapError):
    """子进程违反严格 JSON IPC 协议（超长帧、非 UTF-8、非 JSON、NaN/Inf、Schema 越界、Stage/RequestId 失配）。"""


class SandboxRuntimeError(RuntimeError):
    """隔离执行体中 evaluator 抛出的非气隙普通业务异常（保留异常前已消耗的 token_cost）。"""

    def __init__(self, exc_type: str, message: str, *, token_cost: int = 0) -> None:
        super().__init__(f"{exc_type}: {message}" if message else exc_type)
        self.remote_exc_type = exc_type
        self.token_cost = max(0, int(token_cost))


_EDFS_LOCK_GUARD = threading.Lock()
_EDFS_THREAD_LOCKS: dict[str, threading.RLock] = {}
_EDFS_TLS = threading.local()

_SQL_EXT_READ_RE = re.compile(
    r"(?:read_parquet|read_csv|read_csv_auto|read_json|read_json_auto|parquet_scan|csv_scan)\s*\(\s*'([^']+)'",
    re.IGNORECASE,
)
_SQL_QUOTED_PATH_RE = re.compile(
    r"'([^']+\.(?:parquet|csv|tsv|json|jsonl|db|duckdb|sqlite|sqlite3)[^']*)'",
    re.IGNORECASE,
)
_DATA_PATH_HINTS = (".parquet", ".csv", ".json", ".jsonl", ".tsv", ".duckdb", ".sqlite", "holdout", "sealed")
_PATH_MUTATION_AUDIT_EVENTS = frozenset({
    "os.link",
    "os.symlink",
    "os.rename",
    "os.replace",
    "os.remove",
    "os.unlink",
    "os.truncate",
    "os.chmod",
    "os.mkdir",
    "os.rmdir",
    "shutil.copyfile",
    "shutil.move",
    "shutil.rmtree",
})
_WRITE_OPEN_FLAGS = (
    getattr(os, "O_WRONLY", 1)
    | getattr(os, "O_RDWR", 2)
    | getattr(os, "O_APPEND", 0)
    | getattr(os, "O_CREAT", 0)
    | getattr(os, "O_TRUNC", 0)
)
_QUANT_SYSTEM_CODE_ROOT = Path(__file__).resolve().parents[2]


def _norm_path_key(p: Path | str) -> str:
    try:
        return os.path.normcase(str(Path(p).resolve()))
    except OSError:
        return os.path.normcase(os.path.abspath(str(p)))


def _trusted_code_roots() -> tuple[str, ...]:
    """显式可信只读代码根目录集合（Python 运行时与 quant_system 源码包，严禁包含 tmp_path 或外部数据目录）。"""
    roots: list[str] = []
    for cand in (sys.prefix, sys.base_prefix, sys.exec_prefix, _QUANT_SYSTEM_CODE_ROOT):
        if cand:
            norm = _norm_path_key(cand)
            if norm and norm not in roots:
                roots.append(norm)
    return tuple(roots)


def _is_under_trusted_code_root(norm_path: str, trusted_roots: tuple[str, ...]) -> bool:
    for root in trusted_roots:
        if norm_path == root or norm_path.startswith(root + os.sep):
            return True
    return False


@dataclass(frozen=True)
class _AirGapGuardContext:
    dataset: Any
    allowed_files: frozenset[str]
    allowed_internal_ro: frozenset[str]
    path_remap: Mapping[str, str]
    trusted_code_roots: tuple[str, ...]
    verify_dataset_fn: Callable[[], None] | None = None


def _build_air_gap_runtime() -> tuple[Any, Any, Any]:
    """将全部审计状态、路径校验与 DuckDB 连接表封装在私有闭包中，避免模块全局变量被篡改或旁路。"""
    tls = threading.local()
    hook_lock = threading.Lock()
    ctx_lock = threading.Lock()
    permanent_ctx: _AirGapGuardContext | None = None
    active_guard_ctxs: list[_AirGapGuardContext] = []
    audit_installed = False
    duckdb_installed = False
    conn_lock = threading.Lock()
    conn_table: dict[int, Any] = {}
    conn_seq = 0
    orig_duckdb_connect_ref: list[Any] = []

    def _current_ctx() -> _AirGapGuardContext | None:
        if permanent_ctx is not None:
            return permanent_ctx
        stack: list[_AirGapGuardContext] | None = getattr(tls, "stack", None)
        if stack:
            return stack[-1]
        if active_guard_ctxs:
            with ctx_lock:
                if active_guard_ctxs:
                    return active_guard_ctxs[-1]
        return None

    def _get_active_dataset() -> Any | None:
        ctx = _current_ctx()
        return ctx.dataset if ctx is not None else None

    def _check_path(
        raw_path: str | bytes | os.PathLike[Any],
        *,
        is_write_mode: bool = False,
    ) -> str:
        ctx = _current_ctx()
        try:
            path_str = os.fsdecode(raw_path)
        except Exception:  # noqa: BLE001
            return ""
        if ctx is None:
            return path_str
        if not path_str or path_str.lower() in {"nul", "con", "prn", "aux", "/dev/null"}:
            return path_str

        # P0-2 / P0-3 硬规则：任何写模式判断必须永远先于一切放行（包括 allowed_internal 与可信代码目录）！
        if is_write_mode:
            raise HoldoutAirGapError(
                f"气隙执行沙箱拦截：评估期间严禁以写入模式打开任何文件: {path_str}"
            )

        norm = _norm_path_key(path_str)

        # 1) 逻辑路径命中只读快照映射 -> 放行并映射至受控快照文件
        if norm in ctx.path_remap:
            if ctx.verify_dataset_fn is not None:
                ctx.verify_dataset_fn()
            return ctx.path_remap[norm]

        # 2) 已授权只读数据文件（含快照路径本身）
        if norm in ctx.allowed_files:
            if ctx.verify_dataset_fn is not None:
                ctx.verify_dataset_fn()
            return path_str

        # 3) 只读内部控制白名单（若配置，仅限只读；写模式已在上方彻底拦截）
        if norm in ctx.allowed_internal_ro:
            return path_str

        # 4) 仅允许只读访问显式可信代码根目录（彻底移除基于 .py/.pyc 后缀的无条件放行！）
        if _is_under_trusted_code_root(norm, ctx.trusted_code_roots):
            return path_str

        raise HoldoutAirGapError(
            f"气隙执行沙箱拦截：evaluator 尝试打开未经 VerifiedDataset 授权的文件: {path_str}"
        )

    def _audit_hook(event: str, args: tuple[Any, ...]) -> None:
        if _current_ctx() is None:
            return
        if event in _PATH_MUTATION_AUDIT_EVENTS:
            raise HoldoutAirGapError(
                f"气隙执行沙箱拦截：评估期间禁止文件系统路径变更操作 ({event})"
            )
        if event not in {"open", "sqlite3.connect"}:
            return
        if not args:
            return
        raw_path = args[0]
        if not isinstance(raw_path, (str, bytes, os.PathLike)):
            return
        is_write = False
        if event == "open":
            mode = args[1] if len(args) > 1 else None
            flags = args[2] if len(args) > 2 else 0
            if isinstance(mode, str) and any(ch in mode for ch in ("w", "a", "x", "+")):
                is_write = True
            elif isinstance(flags, int) and (flags & _WRITE_OPEN_FLAGS):
                is_write = True
        elif event == "sqlite3.connect":
            try:
                s = os.fsdecode(raw_path).strip()
            except Exception:  # noqa: BLE001
                return
            if not s or s == ":memory:":
                return
        _check_path(raw_path, is_write_mode=is_write)

    def _remap_path_arg(arg: Any) -> Any:
        if _current_ctx() is None:
            return arg
        if isinstance(arg, (str, bytes, os.PathLike)):
            return _check_path(arg, is_write_mode=False)
        if isinstance(arg, list):
            return [_check_path(item, is_write_mode=False) if isinstance(item, (str, bytes, os.PathLike)) else item for item in arg]
        if isinstance(arg, tuple):
            return tuple(
                _check_path(item, is_write_mode=False) if isinstance(item, (str, bytes, os.PathLike)) else item for item in arg
            )
        return arg

    def _validate_and_remap_sql(query: Any, parameters: Any = None) -> tuple[Any, Any]:
        if _current_ctx() is None:
            return query, parameters
        new_query = query
        if isinstance(query, str):
            def _sub_path(match: re.Match[str]) -> str:
                raw_p = match.group(1)
                mapped = _check_path(raw_p, is_write_mode=False)
                return match.group(0).replace(raw_p, mapped.replace("\\", "/"), 1)

            new_query = _SQL_EXT_READ_RE.sub(_sub_path, new_query)
            new_query = _SQL_QUOTED_PATH_RE.sub(_sub_path, new_query)

        new_params = parameters
        if isinstance(parameters, list):
            remapped_list = []
            for item in parameters:
                if isinstance(item, (str, bytes, os.PathLike)):
                    s = os.fsdecode(item)
                    if any(ext in s.lower() for ext in _DATA_PATH_HINTS):
                        remapped_list.append(_check_path(s, is_write_mode=False))
                    else:
                        remapped_list.append(item)
                elif isinstance(item, (list, tuple)):
                    sub_out = []
                    for sub in item:
                        if isinstance(sub, (str, bytes, os.PathLike)):
                            s = os.fsdecode(sub)
                            if any(ext in s.lower() for ext in _DATA_PATH_HINTS):
                                sub_out.append(_check_path(s, is_write_mode=False))
                            else:
                                sub_out.append(sub)
                        else:
                            sub_out.append(sub)
                    remapped_list.append(type(item)(sub_out))
                else:
                    remapped_list.append(item)
            new_params = remapped_list
        elif isinstance(parameters, tuple):
            remapped_tup = []
            for item in parameters:
                if isinstance(item, (str, bytes, os.PathLike)):
                    s = os.fsdecode(item)
                    if any(ext in s.lower() for ext in _DATA_PATH_HINTS):
                        remapped_tup.append(_check_path(s, is_write_mode=False))
                    else:
                        remapped_tup.append(item)
                else:
                    remapped_tup.append(item)
            new_params = tuple(remapped_tup)
        elif isinstance(parameters, dict):
            remapped_dict = {}
            for k, item in parameters.items():
                if isinstance(item, (str, bytes, os.PathLike)):
                    s = os.fsdecode(item)
                    if any(ext in s.lower() for ext in _DATA_PATH_HINTS):
                        remapped_dict[k] = _check_path(s, is_write_mode=False)
                    else:
                        remapped_dict[k] = item
                else:
                    remapped_dict[k] = item
            new_params = remapped_dict
        return new_query, new_params

    def _lock_duckdb_conn(raw_conn: Any, allowed_paths: Sequence[str]) -> None:
        """在 DuckDB C++ 引擎层锁死文件访问范围：仅允许只读快照路径并锁定配置防 SQL 解锁。"""
        uniq_paths = sorted({str(Path(p).resolve()) for p in allowed_paths if str(p).strip()})
        if uniq_paths:
            raw_conn.execute("SET allowed_paths = ?", [uniq_paths])
        raw_conn.execute("SET enable_external_access = false")
        raw_conn.execute("SET lock_configuration = true")

    def _wrap_duckdb_exc(exc: BaseException) -> None:
        name = type(exc).__name__
        msg = str(exc)
        low = msg.lower()
        if name in {"PermissionException", "InvalidInputException"} or (
            name == "IOException" and ("no files found" in low or "cannot open" in low or "permission" in low)
        ):
            raise HoldoutAirGapError(f"DuckDB 气隙沙箱拦截: {msg}") from exc
        raise exc

    def _register_conn(raw_conn: Any) -> int:
        nonlocal conn_seq
        with conn_lock:
            conn_seq += 1
            tok = conn_seq
            conn_table[tok] = raw_conn
            return tok

    def _get_conn(tok: int) -> Any:
        with conn_lock:
            conn = conn_table.get(tok)
        if conn is None:
            raise HoldoutAirGapError("DuckDB 安全代理连接已关闭或无效")
        return conn

    def _pop_conn(tok: int) -> Any:
        with conn_lock:
            return conn_table.pop(tok, None)

    class _SafeDuckDBConnection:
        """不可穿透的 DuckDB 白名单代理：彻底移除 _conn、cursor() 与 __getattr__ 属性透传。"""

        __slots__ = ("_token",)

        def __init__(self, token: int) -> None:
            object.__setattr__(self, "_token", token)

        def __setattr__(self, name: str, value: Any) -> None:
            raise HoldoutAirGapError("气隙沙箱禁止修改 DuckDB 安全代理属性")

        def __delattr__(self, name: str) -> None:
            raise HoldoutAirGapError("气隙沙箱禁止删除 DuckDB 安全代理属性")

        def cursor(self, *args: Any, **kwargs: Any) -> Any:
            raise HoldoutAirGapError("气隙沙箱禁止访问 DuckDB cursor() 绕过路径校验")

        def execute(self, query: Any, parameters: Any = None, *args: Any, **kwargs: Any) -> Any:
            q2, p2 = _validate_and_remap_sql(query, parameters)
            conn = _get_conn(object.__getattribute__(self, "_token"))
            try:
                if p2 is None and not args and not kwargs:
                    return conn.execute(q2)
                return conn.execute(q2, p2, *args, **kwargs)
            except HoldoutAirGapError:
                raise
            except Exception as exc:  # noqa: BLE001
                _wrap_duckdb_exc(exc)

        def sql(self, query: Any, *args: Any, **kwargs: Any) -> Any:
            q2, _ = _validate_and_remap_sql(query)
            conn = _get_conn(object.__getattribute__(self, "_token"))
            try:
                return conn.sql(q2, *args, **kwargs)
            except HoldoutAirGapError:
                raise
            except Exception as exc:  # noqa: BLE001
                _wrap_duckdb_exc(exc)

        def read_parquet(self, file_glob: Any, *args: Any, **kwargs: Any) -> Any:
            mapped = _remap_path_arg(file_glob)
            conn = _get_conn(object.__getattribute__(self, "_token"))
            try:
                return conn.read_parquet(mapped, *args, **kwargs)
            except HoldoutAirGapError:
                raise
            except Exception as exc:  # noqa: BLE001
                _wrap_duckdb_exc(exc)

        def read_csv(self, path_or_buffer: Any, *args: Any, **kwargs: Any) -> Any:
            mapped = _remap_path_arg(path_or_buffer)
            conn = _get_conn(object.__getattribute__(self, "_token"))
            try:
                return conn.read_csv(mapped, *args, **kwargs)
            except HoldoutAirGapError:
                raise
            except Exception as exc:  # noqa: BLE001
                _wrap_duckdb_exc(exc)

        def read_json(self, path_or_buffer: Any, *args: Any, **kwargs: Any) -> Any:
            mapped = _remap_path_arg(path_or_buffer)
            conn = _get_conn(object.__getattribute__(self, "_token"))
            try:
                return conn.read_json(mapped, *args, **kwargs)
            except HoldoutAirGapError:
                raise
            except Exception as exc:  # noqa: BLE001
                _wrap_duckdb_exc(exc)

        def fetchall(self) -> Any:
            return _get_conn(object.__getattribute__(self, "_token")).fetchall()

        def fetchone(self) -> Any:
            return _get_conn(object.__getattribute__(self, "_token")).fetchone()

        def fetchmany(self, size: int = 1) -> Any:
            return _get_conn(object.__getattribute__(self, "_token")).fetchmany(size)

        def df(self) -> Any:
            return _get_conn(object.__getattribute__(self, "_token")).df()

        def fetchnumpy(self) -> Any:
            return _get_conn(object.__getattribute__(self, "_token")).fetchnumpy()

        def arrow(self) -> Any:
            return _get_conn(object.__getattribute__(self, "_token")).arrow()

        def close(self) -> None:
            conn = _pop_conn(object.__getattribute__(self, "_token"))
            if conn is not None:
                conn.close()

        def __enter__(self) -> "_SafeDuckDBConnection":
            _get_conn(object.__getattribute__(self, "_token")).__enter__()
            return self

        def __exit__(self, exc_type: Any, exc_val: Any, exc_tb: Any) -> Any:
            tok = object.__getattribute__(self, "_token")
            conn = _pop_conn(tok)
            if conn is not None:
                return conn.__exit__(exc_type, exc_val, exc_tb)
            return None

    def _ensure_hooks_installed(*, lock_default_conn_paths: Sequence[str] | None = None) -> None:
        nonlocal audit_installed, duckdb_installed
        with hook_lock:
            if not audit_installed:
                sys.addaudithook(_audit_hook)
                audit_installed = True
            if not duckdb_installed:
                duckdb_mod = sys.modules.get("duckdb")
                if duckdb_mod is None:
                    try:
                        import duckdb as duckdb_mod  # type: ignore[no-redef]
                    except Exception:  # noqa: BLE001
                        duckdb_mod = None
                if duckdb_mod is not None and hasattr(duckdb_mod, "connect"):
                    orig_connect = duckdb_mod.connect
                    orig_duckdb_connect_ref.append(orig_connect)

                    def _guarded_duckdb_connect(database: Any = ":memory:", *args: Any, **kwargs: Any) -> Any:
                        ctx = _current_ctx()
                        if ctx is not None:
                            if isinstance(database, (str, bytes, os.PathLike)):
                                db_s = os.fsdecode(database).strip()
                                if db_s and db_s != ":memory:":
                                    raise HoldoutAirGapError(
                                        f"气隙沙箱仅允许内存 DuckDB 连接 (:memory:)，拒绝打开外部数据库文件: {db_s}"
                                    )
                            raw_conn = orig_connect(":memory:")
                            allowed_real = list(ctx.path_remap.values()) or list(ctx.allowed_files)
                            _lock_duckdb_conn(raw_conn, allowed_real)
                            return _SafeDuckDBConnection(_register_conn(raw_conn))
                        return orig_connect(database, *args, **kwargs)

                    duckdb_mod.connect = _guarded_duckdb_connect  # type: ignore[assignment]
                    for fn_name in ("execute", "read_parquet", "read_csv", "read_json", "from_parquet", "from_csv_auto", "sql", "query"):
                        orig_fn = getattr(duckdb_mod, fn_name, None)
                        if callable(orig_fn):
                            if fn_name == "execute":
                                def _guarded_exec(query: Any, parameters: Any = None, *args: Any, _orig: Any = orig_fn, **kwargs: Any) -> Any:
                                    if _current_ctx() is not None:
                                        safe_c = _guarded_duckdb_connect(":memory:")
                                        return safe_c.execute(query, parameters, *args, **kwargs)
                                    if parameters is None and not args and not kwargs:
                                        return _orig(query)
                                    return _orig(query, parameters, *args, **kwargs)
                                setattr(duckdb_mod, fn_name, _guarded_exec)
                            elif fn_name in {"sql", "query"}:
                                def _guarded_sql(query: Any, *args: Any, _orig: Any = orig_fn, **kwargs: Any) -> Any:
                                    if _current_ctx() is not None:
                                        safe_c = _guarded_duckdb_connect(":memory:")
                                        return safe_c.sql(query, *args, **kwargs)
                                    return _orig(query, *args, **kwargs)
                                setattr(duckdb_mod, fn_name, _guarded_sql)
                            else:
                                def _guarded_reader(path_arg: Any, *args: Any, _orig: Any = orig_fn, _nm: str = fn_name, **kwargs: Any) -> Any:
                                    if _current_ctx() is not None:
                                        mapped = _remap_path_arg(path_arg)
                                        safe_c = _guarded_duckdb_connect(":memory:")
                                        method_nm = "read_parquet" if "parquet" in _nm else ("read_csv" if "csv" in _nm else "read_json")
                                        return getattr(safe_c, method_nm)(mapped, *args, **kwargs)
                                    return _orig(path_arg, *args, **kwargs)
                                setattr(duckdb_mod, fn_name, _guarded_reader)
                    duckdb_installed = True

            if lock_default_conn_paths is not None:
                duckdb_mod = sys.modules.get("duckdb")
                if duckdb_mod is not None:
                    # 沙箱子进程内连同 duckdb.default_connection 一并 C++ 引擎级锁死并替换为不可穿透安全代理
                    try:
                        def_conn = duckdb_mod.default_connection() if callable(getattr(duckdb_mod, "default_connection", None)) else getattr(duckdb_mod, "default_connection", None)
                        if def_conn is not None and not isinstance(def_conn, _SafeDuckDBConnection):
                            _lock_duckdb_conn(def_conn, lock_default_conn_paths)
                            safe_def = _SafeDuckDBConnection(_register_conn(def_conn))
                            if callable(getattr(duckdb_mod, "default_connection", None)):
                                duckdb_mod.default_connection = lambda _c=safe_def: _c  # type: ignore[assignment]
                            else:
                                duckdb_mod.default_connection = safe_def  # type: ignore[assignment]
                    except Exception:  # noqa: BLE001
                        pass

    @contextlib.contextmanager
    def _air_gap_execution_guard(
        dataset: Any,
        *,
        allowed_files: Sequence[Path | str] = (),
        allowed_internal_paths: Sequence[Path | str] = (),
        path_remap: Mapping[Path | str, Path | str] | None = None,
        verify_dataset_fn: Callable[[], None] | None = None,
        lock_default_duckdb: bool = False,
    ) -> Iterator[None]:
        """在当前进程评估期间激活不可关闭的纵深防御围栏（覆盖当前线程与子线程，严格只读、路径变更全拦截、DuckDB 引擎级锁死）。"""
        if permanent_ctx is not None:
            raise HoldoutAirGapError("永久沙箱围栏已锁定，禁止嵌套覆盖或降级")
        remap_norm: dict[str, str] = {}
        allowed_norm: set[str] = {_norm_path_key(p) for p in allowed_files}
        if path_remap:
            for logical_p, real_p in path_remap.items():
                l_key = _norm_path_key(logical_p)
                r_str = str(Path(real_p).resolve())
                remap_norm[l_key] = r_str
                allowed_norm.add(_norm_path_key(r_str))

        lock_paths = list(remap_norm.values()) or [str(Path(p).resolve()) for p in allowed_files]
        _ensure_hooks_installed(lock_default_conn_paths=lock_paths if lock_default_duckdb else None)
        ctx = _AirGapGuardContext(
            dataset=dataset,
            allowed_files=frozenset(allowed_norm),
            allowed_internal_ro=frozenset(_norm_path_key(p) for p in allowed_internal_paths),
            path_remap=remap_norm,
            trusted_code_roots=_trusted_code_roots(),
            verify_dataset_fn=verify_dataset_fn,
        )
        stack: list[_AirGapGuardContext] | None = getattr(tls, "stack", None)
        if stack is None:
            stack = []
            tls.stack = stack
        stack.append(ctx)
        with ctx_lock:
            active_guard_ctxs.append(ctx)
        try:
            yield
        finally:
            stack.pop()
            with ctx_lock:
                for idx in range(len(active_guard_ctxs) - 1, -1, -1):
                    if active_guard_ctxs[idx] is ctx:
                        active_guard_ctxs.pop(idx)
                        break

    def _install_permanent_sandbox_guard(
        dataset: Any,
        *,
        allowed_files: Sequence[Path | str] = (),
        path_remap: Mapping[Path | str, Path | str] | None = None,
    ) -> None:
        """仅供隔离沙箱子进程启动时调用：在全进程及所有子线程永久激活纵深防御围栏直至进程退出，无退出/挂起接口。"""
        nonlocal permanent_ctx
        with ctx_lock:
            if permanent_ctx is not None:
                raise HoldoutAirGapError("永久沙箱围栏已锁定，禁止重复安装或覆盖")
        remap_norm: dict[str, str] = {}
        allowed_norm: set[str] = {_norm_path_key(p) for p in allowed_files}
        if path_remap:
            for logical_p, real_p in path_remap.items():
                l_key = _norm_path_key(logical_p)
                r_str = str(Path(real_p).resolve())
                remap_norm[l_key] = r_str
                allowed_norm.add(_norm_path_key(r_str))
        lock_paths = list(remap_norm.values()) or [str(Path(p).resolve()) for p in allowed_files]
        _ensure_hooks_installed(lock_default_conn_paths=lock_paths)
        ctx = _AirGapGuardContext(
            dataset=dataset,
            allowed_files=frozenset(allowed_norm),
            allowed_internal_ro=frozenset(),
            path_remap=remap_norm,
            trusted_code_roots=_trusted_code_roots(),
            verify_dataset_fn=None,
        )
        with ctx_lock:
            if permanent_ctx is not None:
                raise HoldoutAirGapError("永久沙箱围栏已锁定，禁止重复安装或覆盖")
            permanent_ctx = ctx
        stack: list[_AirGapGuardContext] | None = getattr(tls, "stack", None)
        if stack is None:
            stack = []
            tls.stack = stack
        stack.append(ctx)

    return _air_gap_execution_guard, _get_active_dataset, _install_permanent_sandbox_guard


air_gap_execution_guard, get_active_verified_dataset, _install_permanent_sandbox_guard = _build_air_gap_runtime()


def _get_edfs_thread_rlock(key: str) -> threading.RLock:
    with _EDFS_LOCK_GUARD:
        lock = _EDFS_THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _EDFS_THREAD_LOCKS[key] = lock
        return lock


@contextlib.contextmanager
def reentrant_file_lock(lock_path: Path | str, *, timeout_s: float = 15.0, poll_s: float = 0.015) -> Iterator[None]:
    """跨线程 + 跨进程可重入文件锁（避免 Windows msvcrt 同线程二次加锁自死锁）。"""
    target = Path(lock_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    key = str(target).lower()
    held: dict[str, int] = getattr(_EDFS_TLS, "held", None)
    if held is None:
        held = {}
        _EDFS_TLS.held = held

    depth = held.get(key, 0)
    if depth > 0:
        held[key] = depth + 1
        try:
            yield
        finally:
            held[key] = depth
        return

    t_lock = _get_edfs_thread_rlock(key)
    with t_lock:
        fh = target.open("a+b")
        locked = False
        try:
            fh.seek(0)
            if target.stat().st_size == 0:
                fh.write(b"0")
                fh.flush()
            fh.seek(0)

            deadline = time.monotonic() + max(0.1, float(timeout_s))
            if os.name == "nt":
                import msvcrt

                while True:
                    try:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"EDFS 获取跨进程文件锁超时: {target}") from None
                        time.sleep(poll_s)
            else:
                import fcntl

                while True:
                    try:
                        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                        locked = True
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"EDFS 获取跨进程文件锁超时: {target}") from None
                        time.sleep(poll_s)

            held[key] = 1
            try:
                yield
            finally:
                held.pop(key, None)
        finally:
            if locked:
                try:
                    if os.name == "nt":
                        import msvcrt

                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                    else:
                        import fcntl

                        fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
                except OSError:
                    pass
            fh.close()


def _is_docstring_stmt(stmt: ast.stmt) -> bool:
    return (
        isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Constant)
        and isinstance(stmt.value.value, str)
    )


def _is_pure_const_expr(expr: ast.AST | None, *, const_env: Mapping[str, bool] | None = None) -> bool:
    """判断表达式是否为纯字面量常量组合（可选允许引用已知纯常量局部名，零副作用）。"""
    if expr is None:
        return True
    if isinstance(expr, ast.Constant):
        return True
    if isinstance(expr, ast.Name) and const_env and const_env.get(expr.id):
        return True
    if isinstance(expr, ast.UnaryOp):
        return _is_pure_const_expr(expr.operand, const_env=const_env)
    if isinstance(expr, ast.BinOp):
        return _is_pure_const_expr(expr.left, const_env=const_env) and _is_pure_const_expr(expr.right, const_env=const_env)
    if isinstance(expr, ast.BoolOp):
        return all(_is_pure_const_expr(v, const_env=const_env) for v in expr.values)
    if isinstance(expr, ast.Compare):
        return _is_pure_const_expr(expr.left, const_env=const_env) and all(
            _is_pure_const_expr(c, const_env=const_env) for c in expr.comparators
        )
    if isinstance(expr, ast.Subscript):
        return _is_pure_const_expr(expr.value, const_env=const_env) and _is_pure_const_expr(expr.slice, const_env=const_env)
    if isinstance(expr, ast.Slice):
        return (
            _is_pure_const_expr(expr.lower, const_env=const_env)
            and _is_pure_const_expr(expr.upper, const_env=const_env)
            and _is_pure_const_expr(expr.step, const_env=const_env)
        )
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_pure_const_expr(e, const_env=const_env) for e in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(
            _is_pure_const_expr(k, const_env=const_env) and _is_pure_const_expr(v, const_env=const_env)
            for k, v in zip(expr.keys, expr.values)
        )
    return False


def _is_side_effect_free_expr(expr: ast.AST | None) -> bool:
    """保守判断表达式无副作用（不含外部 Call/Await/Yield/NamedExpr；允许纯字面量 Lambda 与下标）。"""
    if expr is None:
        return True
    if isinstance(expr, (ast.Constant, ast.Name)):
        return True
    if isinstance(expr, ast.Lambda):
        return _is_side_effect_free_expr(expr.body)
    if isinstance(expr, ast.UnaryOp):
        return _is_side_effect_free_expr(expr.operand)
    if isinstance(expr, ast.BinOp):
        return _is_side_effect_free_expr(expr.left) and _is_side_effect_free_expr(expr.right)
    if isinstance(expr, ast.BoolOp):
        return all(_is_side_effect_free_expr(v) for v in expr.values)
    if isinstance(expr, ast.Compare):
        return _is_side_effect_free_expr(expr.left) and all(_is_side_effect_free_expr(c) for c in expr.comparators)
    if isinstance(expr, ast.IfExp):
        return (
            _is_side_effect_free_expr(expr.test)
            and _is_side_effect_free_expr(expr.body)
            and _is_side_effect_free_expr(expr.orelse)
        )
    if isinstance(expr, ast.Subscript):
        return _is_side_effect_free_expr(expr.value) and _is_side_effect_free_expr(expr.slice)
    if isinstance(expr, ast.Slice):
        return (
            _is_side_effect_free_expr(expr.lower)
            and _is_side_effect_free_expr(expr.upper)
            and _is_side_effect_free_expr(expr.step)
        )
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)):
        return all(_is_side_effect_free_expr(e) for e in expr.elts)
    if isinstance(expr, ast.Dict):
        return all(_is_side_effect_free_expr(k) and _is_side_effect_free_expr(v) for k, v in zip(expr.keys, expr.values))
    return False


def _collect_target_names_set(target: ast.AST) -> set[str] | None:
    """提取赋值目标中的纯变量名集合（支持元组/列表/星号解包；含属性或下标写入则返回 None）。"""
    if isinstance(target, ast.Name):
        return {target.id}
    if isinstance(target, (ast.Tuple, ast.List)):
        out: set[str] = set()
        for elt in target.elts:
            sub = _collect_target_names_set(elt)
            if sub is None:
                return None
            out |= sub
        return out
    if isinstance(target, ast.Starred):
        return _collect_target_names_set(target.value)
    return None


def _collect_assign_targets(stmt: ast.stmt) -> set[str] | None:
    """若语句为纯局部名称赋值（Assign/AnnAssign，支持解包），返回目标名集合，否则返回 None。"""
    if isinstance(stmt, ast.Assign):
        names: set[str] = set()
        for tgt in stmt.targets:
            sub = _collect_target_names_set(tgt)
            if sub is None:
                return None
            names |= sub
        return names
    if isinstance(stmt, ast.AnnAssign):
        return _collect_target_names_set(stmt.target)
    return None


def _collect_import_bound_names(stmt: ast.Import | ast.ImportFrom) -> set[str]:
    names: set[str] = set()
    for alias in stmt.names:
        if alias.asname:
            names.add(alias.asname)
        elif alias.name != "*":
            names.add(alias.name.split(".", 1)[0])
    return names


def _collect_block_bound_names(stmts: list[ast.stmt]) -> set[str]:
    """收集当前函数/类块内直接绑定的局部符号（不穿透嵌套函数/类体），用于作用域感知自由变量计算。"""
    bound: set[str] = set()
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound.add(s.name)
        elif isinstance(s, (ast.Import, ast.ImportFrom)):
            bound |= _collect_import_bound_names(s)
        elif isinstance(s, ast.Assign):
            for tgt in s.targets:
                sub = _collect_target_names_set(tgt)
                if sub:
                    bound |= sub
        elif isinstance(s, (ast.AugAssign, ast.AnnAssign)):
            sub = _collect_target_names_set(s.target)
            if sub:
                bound |= sub
        elif isinstance(s, (ast.For, ast.AsyncFor)):
            sub = _collect_target_names_set(s.target)
            if sub:
                bound |= sub
            bound |= _collect_block_bound_names(s.body)
            bound |= _collect_block_bound_names(s.orelse)
        elif isinstance(s, (ast.If, ast.While)):
            bound |= _collect_block_bound_names(s.body)
            bound |= _collect_block_bound_names(s.orelse)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            for item in s.items:
                if item.optional_vars is not None:
                    sub = _collect_target_names_set(item.optional_vars)
                    if sub:
                        bound |= sub
            bound |= _collect_block_bound_names(s.body)
        elif isinstance(s, ast.Try):
            bound |= _collect_block_bound_names(s.body)
            for h in s.handlers:
                if h.name:
                    bound.add(h.name)
                bound |= _collect_block_bound_names(h.body)
            bound |= _collect_block_bound_names(s.orelse)
            bound |= _collect_block_bound_names(s.finalbody)
    return bound


def _collect_free_load_names(node: ast.AST, *, bound_in_scope: frozenset[str] = frozenset()) -> set[str]:
    """作用域感知自由引用收集：排除形参、局部变量、推导式变量与嵌套绑定，杜绝同名参数欺骗调用图。"""
    if isinstance(node, ast.Name):
        if isinstance(node.ctx, ast.Load) and node.id not in bound_in_scope:
            return {node.id}
        return set()
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        free: set[str] = set()
        for dec in node.decorator_list:
            free |= _collect_free_load_names(dec, bound_in_scope=bound_in_scope)
        for d in node.args.defaults:
            free |= _collect_free_load_names(d, bound_in_scope=bound_in_scope)
        for d in node.args.kw_defaults:
            if d is not None:
                free |= _collect_free_load_names(d, bound_in_scope=bound_in_scope)
        param_names = {a.arg for a in (list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs))}
        if node.args.vararg is not None:
            param_names.add(node.args.vararg.arg)
        if node.args.kwarg is not None:
            param_names.add(node.args.kwarg.arg)
        local_bound = bound_in_scope | param_names | _collect_block_bound_names(node.body)
        for s in node.body:
            free |= _collect_free_load_names(s, bound_in_scope=local_bound)
        return free
    if isinstance(node, ast.ClassDef):
        free = set()
        for dec in node.decorator_list:
            free |= _collect_free_load_names(dec, bound_in_scope=bound_in_scope)
        for base in node.bases:
            free |= _collect_free_load_names(base, bound_in_scope=bound_in_scope)
        for kw in node.keywords:
            free |= _collect_free_load_names(kw.value, bound_in_scope=bound_in_scope)
        cls_bound = bound_in_scope | _collect_block_bound_names(node.body)
        for s in node.body:
            free |= _collect_free_load_names(s, bound_in_scope=cls_bound)
        return free
    if isinstance(node, ast.Lambda):
        free = set()
        for d in node.args.defaults:
            free |= _collect_free_load_names(d, bound_in_scope=bound_in_scope)
        for d in node.args.kw_defaults:
            if d is not None:
                free |= _collect_free_load_names(d, bound_in_scope=bound_in_scope)
        param_names = {a.arg for a in (list(node.args.posonlyargs) + list(node.args.args) + list(node.args.kwonlyargs))}
        if node.args.vararg is not None:
            param_names.add(node.args.vararg.arg)
        if node.args.kwarg is not None:
            param_names.add(node.args.kwarg.arg)
        return free | _collect_free_load_names(node.body, bound_in_scope=bound_in_scope | param_names)
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        free = set()
        cur_bound = set(bound_in_scope)
        for gen in node.generators:
            free |= _collect_free_load_names(gen.iter, bound_in_scope=frozenset(cur_bound))
            sub = _collect_target_names_set(gen.target)
            if sub:
                cur_bound |= sub
            for cond in gen.ifs:
                free |= _collect_free_load_names(cond, bound_in_scope=frozenset(cur_bound))
        if isinstance(node, ast.DictComp):
            free |= _collect_free_load_names(node.key, bound_in_scope=frozenset(cur_bound))
            free |= _collect_free_load_names(node.value, bound_in_scope=frozenset(cur_bound))
        else:
            free |= _collect_free_load_names(node.elt, bound_in_scope=frozenset(cur_bound))
        return free
    free = set()
    for child in ast.iter_child_nodes(node):
        free |= _collect_free_load_names(child, bound_in_scope=bound_in_scope)
    return free


def _collect_load_names(node: ast.AST) -> set[str]:
    names: set[str] = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Name) and isinstance(sub.ctx, ast.Load):
            names.add(sub.id)
    return names


def _simplify_stmt_list(stmts: list[ast.stmt]) -> list[ast.stmt]:
    """展平恒定分支（if False / if True）、剔除 docstring/pass/assert True/无副作用孤立表达式并剥离类型注解。"""
    out: list[ast.stmt] = []
    for s in stmts:
        if isinstance(s, ast.Pass) or _is_docstring_stmt(s):
            continue
        if isinstance(s, ast.Expr) and _is_side_effect_free_expr(s.value):
            continue
        if isinstance(s, ast.Assert) and isinstance(s.test, ast.Constant) and bool(s.test.value):
            continue
        if isinstance(s, ast.AnnAssign):
            if s.value is None:
                continue
            s = ast.Assign(targets=[s.target], value=s.value)
        if isinstance(s, ast.If) and isinstance(s.test, ast.Constant):
            branch = s.body if bool(s.test.value) else s.orelse
            out.extend(_simplify_stmt_list(branch))
            continue
        if isinstance(s, ast.If):
            s.body = _simplify_stmt_list(s.body) or [ast.Pass()]
            s.orelse = _simplify_stmt_list(s.orelse)
            if len(s.body) == 1 and isinstance(s.body[0], ast.Pass) and not s.orelse and _is_side_effect_free_expr(s.test):
                continue
        elif isinstance(s, (ast.For, ast.AsyncFor, ast.While)):
            s.body = _simplify_stmt_list(s.body) or [ast.Pass()]
            s.orelse = _simplify_stmt_list(s.orelse)
        elif isinstance(s, (ast.With, ast.AsyncWith)):
            s.body = _simplify_stmt_list(s.body) or [ast.Pass()]
        elif isinstance(s, ast.Try):
            s.body = _simplify_stmt_list(s.body) or [ast.Pass()]
            for h in s.handlers:
                h.body = _simplify_stmt_list(h.body) or [ast.Pass()]
            s.orelse = _simplify_stmt_list(s.orelse)
            s.finalbody = _simplify_stmt_list(s.finalbody)
        out.append(s)
    return out


def _prune_dead_func_body(stmts: list[ast.stmt]) -> list[ast.stmt]:
    """函数体反向依赖切片死代码消除：彻底剔除局部死赋值、自引用死环、嵌套死函数、死分支与孤立表达式。"""
    cleaned = _simplify_stmt_list(stmts)
    if not cleaned:
        return [ast.Pass()]

    # 对嵌套函数先递归剪枝
    for s in cleaned:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
            s.body = _prune_dead_func_body(s.body)

    # 识别可消除语句（纯局部无副作用赋值 / 无有副作用装饰器的局部死函数或类）与根存活语句
    eliminable: dict[int, tuple[set[str], set[str]]] = {}
    live_idx: set[int] = set()
    live_vars: set[str] = set()

    for idx, s in enumerate(cleaned):
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if all(_is_side_effect_free_expr(d) for d in s.decorator_list):
                eliminable[idx] = ({s.name}, _collect_free_load_names(s))
                continue
        else:
            tgts = _collect_assign_targets(s)
            rhs = s.value if isinstance(s, (ast.Assign, ast.AnnAssign)) else None
            if tgts is not None and rhs is not None and _is_side_effect_free_expr(rhs):
                eliminable[idx] = (tgts, _collect_load_names(rhs))
                continue
        live_idx.add(idx)
        live_vars |= _collect_load_names(s)

    # 反向切片不动点传播：只保留能流向存活根语句的局部绑定（天然剔除 a=1; a=a 自引用死环）
    changed = True
    while changed:
        changed = False
        for idx, (defs, uses) in eliminable.items():
            if idx in live_idx:
                continue
            if not defs.isdisjoint(live_vars):
                live_idx.add(idx)
                live_vars |= uses
                changed = True

    result = [s for idx, s in enumerate(cleaned) if idx in live_idx]
    return result or [ast.Pass()]


def _is_trivial_noop_func(fn: ast.FunctionDef | ast.AsyncFunctionDef, *, allowed_const_calls: set[str] | None = None) -> bool:
    """判断函数是否为确定无语义贡献的空壳/纯常量 no-op 函数（不依赖函数名，支持无副作用装饰器与局部常量传递）。"""
    if not all(_is_side_effect_free_expr(d) for d in fn.decorator_list):
        return False
    body = _prune_dead_func_body(list(fn.body))
    body = [s for s in body if not isinstance(s, ast.Pass)]
    if not body:
        return True
    allowed = allowed_const_calls or set()
    const_env: dict[str, bool] = {}
    for stmt in body:
        if isinstance(stmt, ast.Return):
            if _is_pure_const_expr(stmt.value, const_env=const_env):
                continue
            if (
                allowed
                and isinstance(stmt.value, ast.Call)
                and isinstance(stmt.value.func, ast.Name)
                and stmt.value.func.id in allowed
                and all(_is_pure_const_expr(a, const_env=const_env) for a in stmt.value.args)
                and all(_is_pure_const_expr(kw.value, const_env=const_env) for kw in stmt.value.keywords)
            ):
                continue
            return False
        tgts = _collect_assign_targets(stmt)
        if tgts is not None and isinstance(stmt, ast.Assign) and _is_pure_const_expr(stmt.value, const_env=const_env):
            for nm in tgts:
                const_env[nm] = True
            continue
        return False
    return True


def _build_top_level_in_refs(stmts: list[ast.stmt]) -> dict[str, set[str]]:
    """构建作用域感知的顶层定义入度引用图（形参/局部变量同名绝不污染顶层引用）。"""
    in_refs: dict[str, set[str]] = {}
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            in_refs[s.name] = set()
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            src_name = s.name
            for ref in _collect_free_load_names(s):
                if ref in in_refs and ref != src_name:
                    in_refs[ref].add(src_name)
    return in_refs


def _prune_dead_top_level(module: ast.Module) -> tuple[ast.Module, set[str]]:
    """通用模块级死代码剪枝，返回 (剪枝后的 Module, 应纳入 Alpha-Renaming 的顶层函数名集合)。

    核心原则：
    1. 绝不把顶层 import 或顶层常量赋值误判为“脚本根语句”而剪光策略函数；
    2. 全程使用作用域感知自由变量收集，彻底免疫与形参/局部变量同名的死函数（如 def x(): pass）；
    3. 剪除未引用死类、语义空壳/纯常量 no-op 函数、私有未引用 helper 及其互调死簇、未引用 import 与死赋值；
    4. 单入口策略函数及所有被调用顶层 helper 统一纳入 Alpha-Renaming 并按确定性拓扑顺序规范化。
    """
    body = _simplify_stmt_list(list(module.body))
    if not body:
        module.body = []
        return module, set()

    func_nodes = [s for s in body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    class_nodes = [s for s in body if isinstance(s, ast.ClassDef)]
    import_nodes = [s for s in body if isinstance(s, (ast.Import, ast.ImportFrom))]
    assign_nodes: list[ast.stmt] = []
    exec_nodes: list[ast.stmt] = []
    for s in body:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom)):
            continue
        tgts = _collect_assign_targets(s)
        rhs = s.value if isinstance(s, (ast.Assign, ast.AnnAssign)) else None
        if tgts is not None and rhs is not None and _is_side_effect_free_expr(rhs):
            assign_nodes.append(s)
        else:
            exec_nodes.append(s)

    # 情况 A：脚本/表达式策略模式（无顶层函数，或存在除 import/常量赋值 之外的真实顶层可执行语句）
    if (not func_nodes) or bool(exec_nodes):
        roots: list[ast.stmt] = list(exec_nodes)
        if not roots and assign_nodes:
            # 纯赋值脚本（如 `signal = x * 0.5` 或 `signal = x * 0.5; _pad = 1`）：
            # 剔除右值为纯常量且从未被后续语句引用的死赋值，同时至少保留 1 条核心策略赋值
            non_const_assigns = [
                s for s in assign_nodes if not _is_pure_const_expr(s.value if isinstance(s, ast.Assign) else None)
            ]
            roots = non_const_assigns if non_const_assigns else [assign_nodes[-1]]
        elif not roots and class_nodes:
            roots = list(class_nodes)

        defs_by_name: dict[str, ast.stmt] = {}
        for s in func_nodes + class_nodes:
            defs_by_name[s.name] = s
        assign_by_name: dict[str, ast.stmt] = {}
        for s in assign_nodes:
            for nm in _collect_assign_targets(s) or ():
                assign_by_name[nm] = s
        import_by_name: dict[str, ast.stmt] = {}
        for s in import_nodes:
            for nm in _collect_import_bound_names(s):
                import_by_name[nm] = s

        kept_ids: set[int] = {id(r) for r in roots}
        frontier: set[str] = set()
        for r in roots:
            frontier |= _collect_free_load_names(r)
        visited_names: set[str] = set()
        while frontier:
            nxt: set[str] = set()
            for nm in frontier:
                if nm in visited_names:
                    continue
                visited_names.add(nm)
                for table in (defs_by_name, assign_by_name, import_by_name):
                    node = table.get(nm)
                    if node is not None and id(node) not in kept_ids:
                        kept_ids.add(id(node))
                        nxt |= _collect_free_load_names(node)
            frontier = nxt - visited_names

        module.body = [s for s in body if id(s) in kept_ids]
        rename_funcs = {
            s.name for s in module.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        return module, rename_funcs

    # 情况 B：标准函数策略模块（含 >=1 个顶层函数，可伴随顶层 import / 顶层常量绑定 / 辅助类）
    for fn in func_nodes:
        fn.body = _prune_dead_func_body(list(fn.body))

    alive_defs: list[ast.stmt] = list(func_nodes) + list(class_nodes)
    changed = True
    while changed and len(alive_defs) > 1:
        changed = False
        in_refs = _build_top_level_in_refs(alive_defs)
        alive_funcs = [s for s in alive_defs if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        public_funcs = [s for s in alive_funcs if not s.name.startswith("_")]
        next_alive: list[ast.stmt] = []
        dropped_cnt = 0
        for s in alive_defs:
            callers = in_refs.get(s.name, set())
            if isinstance(s, ast.ClassDef):
                # 未被任何存活函数引用的孤立死类一律剪除（只要仍保留至少 1 个存活函数）
                if not callers and alive_funcs:
                    dropped_cnt += 1
                    changed = True
                    continue
            elif isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)):
                # 1) 入度为 0 的语义空壳/纯常量 no-op 函数（不依赖函数名）
                if not callers and _is_trivial_noop_func(s) and (len(alive_defs) - dropped_cnt) > 1:
                    dropped_cnt += 1
                    changed = True
                    continue
                # 2) 入度为 0 的 `_` 前缀私有未引用 helper（只要还存在非私有顶层函数）
                if not callers and s.name.startswith("_") and public_funcs and (len(alive_defs) - dropped_cnt) > 1:
                    dropped_cnt += 1
                    changed = True
                    continue
            next_alive.append(s)
        if next_alive and len(next_alive) < len(alive_defs):
            alive_defs = next_alive
            continue

        # 3) 剪除相互引用但整体对外不可达的死簇（私有/空壳函数或孤立类）
        if len(alive_defs) > 1:
            name_to_node = {s.name: s for s in alive_defs if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))}
            roots_names = {
                s.name
                for s in alive_defs
                if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
                and (not s.name.startswith("_"))
                and (not _is_trivial_noop_func(s, allowed_const_calls=set(name_to_node.keys())))
            }
            if roots_names:
                reach: set[str] = set(roots_names)
                q = list(roots_names)
                while q:
                    cur = q.pop()
                    nd = name_to_node.get(cur)
                    if nd is None:
                        continue
                    for ref in _collect_free_load_names(nd):
                        if ref in name_to_node and ref not in reach:
                            reach.add(ref)
                            q.append(ref)
                unreachable = set(name_to_node.keys()) - reach
                if unreachable:
                    droppable = {
                        nm
                        for nm in unreachable
                        if isinstance(name_to_node[nm], ast.ClassDef)
                        or nm.startswith("_")
                        or (
                            isinstance(name_to_node[nm], (ast.FunctionDef, ast.AsyncFunctionDef))
                            and _is_trivial_noop_func(name_to_node[nm], allowed_const_calls=unreachable)
                        )
                    }
                    if droppable and len(alive_defs) > len(droppable):
                        alive_defs = [s for s in alive_defs if s.name not in droppable]
                        changed = True

    # 依据存活顶层函数，反推必须保留的顶层常量绑定与 import（未引用的死 import/死常量全部剪除）
    assign_by_name: dict[str, ast.stmt] = {}
    for s in assign_nodes:
        for nm in _collect_assign_targets(s) or ():
            assign_by_name[nm] = s
    import_by_name: dict[str, ast.stmt] = {}
    for s in import_nodes:
        for nm in _collect_import_bound_names(s):
            import_by_name[nm] = s

    kept_support_ids: set[int] = set()
    sup_frontier: set[str] = set()
    for d in alive_defs:
        sup_frontier |= _collect_free_load_names(d)
    sup_seen: set[str] = set()
    while sup_frontier:
        nxt_sup: set[str] = set()
        for nm in sup_frontier:
            if nm in sup_seen:
                continue
            sup_seen.add(nm)
            for table in (assign_by_name, import_by_name):
                nd = table.get(nm)
                if nd is not None and id(nd) not in kept_support_ids:
                    kept_support_ids.add(id(nd))
                    nxt_sup |= _collect_free_load_names(nd)
        sup_frontier = nxt_sup - sup_seen

    kept_imports = [s for s in import_nodes if id(s) in kept_support_ids]
    kept_assigns = [s for s in assign_nodes if id(s) in kept_support_ids]

    # 对存活的顶层定义做拓扑规范排序（主入口在前，被调用 helper 按首次引用顺序紧随其后）
    final_in_refs = _build_top_level_in_refs(alive_defs)
    called_helpers = {
        s.name
        for s in alive_defs
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and bool(final_in_refs.get(s.name))
    }
    if called_helpers:
        entries = [s for s in alive_defs if not (isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name in called_helpers)]
        helper_map = {
            s.name: s
            for s in alive_defs
            if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef)) and s.name in called_helpers
        }
        ordered_helpers: list[ast.stmt] = []
        seen_h: set[str] = set()

        def _visit_order(node: ast.AST) -> None:
            for ref in sorted(_collect_free_load_names(node)):
                if ref in helper_map and ref not in seen_h:
                    seen_h.add(ref)
                    ordered_helpers.append(helper_map[ref])
                    _visit_order(helper_map[ref])

        for ent in entries:
            _visit_order(ent)
        for nm in sorted(helper_map.keys()):
            if nm not in seen_h:
                ordered_helpers.append(helper_map[nm])
        alive_defs = entries + ordered_helpers

    # 所有存活顶层函数（含唯一入口函数与被调用 helper）均纳入 Alpha-Renaming，彻底封杀改函数名换皮
    rename_funcs = {
        s.name for s in alive_defs if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    module.body = kept_imports + kept_assigns + alive_defs
    return module, rename_funcs


class _AlphaRenameNormalizer(ast.NodeTransformer):
    """对局部变量、形参与顶层策略/helper 函数执行确定性 Alpha-Renaming 归一化，剥离类型注解并保留常量与外部符号差异。"""

    def __init__(self, *, rename_top_level_funcs: set[str] | None = None) -> None:
        super().__init__()
        self._scopes: list[dict[str, str]] = [{}]
        self._counter: int = 0
        self._rename_top_level_funcs: set[str] = set(rename_top_level_funcs or ())

    def _bind(self, name: str) -> str:
        cur = self._scopes[-1]
        if name not in cur:
            cur[name] = f"_v{self._counter}"
            self._counter += 1
        return cur[name]

    def _lookup(self, name: str) -> str | None:
        for scope in reversed(self._scopes):
            if name in scope:
                return scope[name]
        return None

    def _collect_target_names(self, target: ast.AST) -> None:
        if isinstance(target, ast.Name):
            self._bind(target.id)
        elif isinstance(target, (ast.Tuple, ast.List)):
            for elt in target.elts:
                self._collect_target_names(elt)
        elif isinstance(target, ast.Starred):
            self._collect_target_names(target.value)

    def _rename_arguments(self, args: ast.arguments) -> ast.arguments:
        all_args = list(args.posonlyargs) + list(args.args) + list(args.kwonlyargs)
        for a in all_args:
            a.arg = self._bind(a.arg)
            a.annotation = None  # 剥离参数类型注解，防仅加注解换指纹
        if args.vararg is not None:
            args.vararg.arg = self._bind(args.vararg.arg)
            args.vararg.annotation = None
        if args.kwarg is not None:
            args.kwarg.arg = self._bind(args.kwarg.arg)
            args.kwarg.annotation = None
        args.defaults = [self.visit(d) for d in args.defaults]
        args.kw_defaults = [self.visit(d) if d is not None else None for d in args.kw_defaults]
        return args

    def _strip_docstring(self, body: list[ast.stmt]) -> list[ast.stmt]:
        if body and _is_docstring_stmt(body[0]):
            return body[1:]
        return body

    def _prebind_locals(self, stmts: list[ast.stmt]) -> None:
        """预扫描当前作用域内的局部绑定名，确保先读后写/嵌套引用一致归一。"""
        for stmt in stmts:
            if isinstance(stmt, ast.Assign):
                for tgt in stmt.targets:
                    self._collect_target_names(tgt)
            elif isinstance(stmt, (ast.AugAssign, ast.AnnAssign)):
                self._collect_target_names(stmt.target)
            elif isinstance(stmt, (ast.For, ast.AsyncFor)):
                self._collect_target_names(stmt.target)
                self._prebind_locals(stmt.body)
                self._prebind_locals(stmt.orelse)
            elif isinstance(stmt, (ast.If, ast.While)):
                self._prebind_locals(stmt.body)
                self._prebind_locals(stmt.orelse)
            elif isinstance(stmt, (ast.With, ast.AsyncWith)):
                for item in stmt.items:
                    if item.optional_vars is not None:
                        self._collect_target_names(item.optional_vars)
                self._prebind_locals(stmt.body)
            elif isinstance(stmt, ast.Try):
                self._prebind_locals(stmt.body)
                for h in stmt.handlers:
                    if h.name:
                        self._bind(h.name)
                    self._prebind_locals(h.body)
                self._prebind_locals(stmt.orelse)
                self._prebind_locals(stmt.finalbody)

    def visit_Module(self, node: ast.Module) -> ast.Module:
        node.body = self._strip_docstring(node.body)
        for stmt in node.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name in self._rename_top_level_funcs:
                self._bind(stmt.name)
        self._prebind_locals(node.body)
        node.body = [self.visit(s) for s in node.body]
        return node

    def _visit_func(self, node: ast.FunctionDef | ast.AsyncFunctionDef) -> ast.AST:
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        node.returns = None  # 剥离返回类型注解
        if len(self._scopes) > 1:
            node.name = self._bind(node.name)
        elif node.name in self._rename_top_level_funcs:
            node.name = self._lookup(node.name) or self._bind(node.name)
        self._scopes.append({})
        try:
            node.args = self._rename_arguments(node.args)
            node.body = self._strip_docstring(node.body)
            node.body = _prune_dead_func_body(node.body)
            self._prebind_locals(node.body)
            node.body = [self.visit(s) for s in node.body]
        finally:
            self._scopes.pop()
        return node

    def visit_FunctionDef(self, node: ast.FunctionDef) -> ast.AST:
        return self._visit_func(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> ast.AST:
        return self._visit_func(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> ast.AST:
        node.bases = [self.visit(b) for b in node.bases]
        node.keywords = [self.visit(k) for k in node.keywords]
        node.decorator_list = [self.visit(d) for d in node.decorator_list]
        self._scopes.append({})
        try:
            node.body = self._strip_docstring(node.body)
            node.body = [self.visit(s) for s in node.body]
        finally:
            self._scopes.pop()
        return node

    def visit_Lambda(self, node: ast.Lambda) -> ast.AST:
        self._scopes.append({})
        try:
            node.args = self._rename_arguments(node.args)
            node.body = self.visit(node.body)
        finally:
            self._scopes.pop()
        return node

    def _visit_comp(self, node: ast.AST, generators: list[ast.comprehension], body_attrs: tuple[str, ...]) -> ast.AST:
        self._scopes.append({})
        try:
            for gen in generators:
                gen.iter = self.visit(gen.iter)
                self._collect_target_names(gen.target)
                gen.target = self.visit(gen.target)
                gen.ifs = [self.visit(cond) for cond in gen.ifs]
            for attr in body_attrs:
                setattr(node, attr, self.visit(getattr(node, attr)))
        finally:
            self._scopes.pop()
        return node

    def visit_ListComp(self, node: ast.ListComp) -> ast.AST:
        return self._visit_comp(node, node.generators, ("elt",))

    def visit_SetComp(self, node: ast.SetComp) -> ast.AST:
        return self._visit_comp(node, node.generators, ("elt",))

    def visit_GeneratorExp(self, node: ast.GeneratorExp) -> ast.AST:
        return self._visit_comp(node, node.generators, ("elt",))

    def visit_DictComp(self, node: ast.DictComp) -> ast.AST:
        return self._visit_comp(node, node.generators, ("key", "value"))

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> ast.AST:
        if node.type is not None:
            node.type = self.visit(node.type)
        if node.name:
            mapped = self._lookup(node.name) or self._bind(node.name)
            node.name = mapped
        node.body = [self.visit(s) for s in node.body]
        return node

    def visit_NamedExpr(self, node: ast.NamedExpr) -> ast.AST:
        node.value = self.visit(node.value)
        self._collect_target_names(node.target)
        node.target = self.visit(node.target)
        return node

    def visit_Name(self, node: ast.Name) -> ast.AST:
        if isinstance(node.ctx, ast.Store):
            mapped = self._lookup(node.id) or self._bind(node.id)
            node.id = mapped
        else:
            mapped = self._lookup(node.id)
            if mapped is not None:
                node.id = mapped
        return node


def _hash_normalized_module(tree: ast.Module) -> str:
    pruned, rename_funcs = _prune_dead_top_level(tree)
    normalized = _AlphaRenameNormalizer(rename_top_level_funcs=rename_funcs).visit(pruned)
    ast.fix_missing_locations(normalized)
    dumped = ast.dump(normalized, include_attributes=False)
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:16]


def canonical_code_fingerprint(strategy_code: str) -> str:
    """提取死代码剪枝 + Alpha-Renaming 规范化 AST 语义指纹，防改名/注水死函数/换皮洗白变异深度。"""
    src = str(strategy_code or "").strip()
    if not src:
        return "empty"
    try:
        tree = ast.parse(src)
        return _hash_normalized_module(tree)
    except SyntaxError:
        dumped = " ".join(src.split())
        return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:16]


def extract_canonical_unit_fingerprints(strategy_code: str) -> tuple[str, ...]:
    """提取主语义指纹及各独立顶层函数闭包子指纹，彻底封杀追加带参非空壳诱饵函数（如 def decoy(a): return a+1）绕过 FROZEN。"""
    src = str(strategy_code or "").strip()
    if not src:
        return ("empty",)
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return (canonical_code_fingerprint(src),)

    primary = _hash_normalized_module(copy.deepcopy(tree))
    out: list[str] = [primary]

    pruned_base, _ = _prune_dead_top_level(copy.deepcopy(tree))
    top_funcs = [s for s in pruned_base.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
    if len(top_funcs) >= 2:
        in_refs = _build_top_level_in_refs(pruned_base.body)
        # 对每一个入度为 0 的独立顶层函数，提取其独立可达闭包子模块指纹
        entries = [fn for fn in top_funcs if not in_refs.get(fn.name)]
        support_stmts = [s for s in pruned_base.body if not isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        func_by_name = {fn.name: fn for fn in top_funcs}
        for ent in entries:
            reach: set[str] = {ent.name}
            q = [ent.name]
            while q:
                cur = q.pop()
                nd = func_by_name.get(cur)
                if nd is None:
                    continue
                for ref in _collect_free_load_names(nd):
                    if ref in func_by_name and ref not in reach:
                        reach.add(ref)
                        q.append(ref)
            sub_body = [copy.deepcopy(s) for s in support_stmts] + [
                copy.deepcopy(fn) for fn in top_funcs if fn.name in reach
            ]
            sub_fp = _hash_normalized_module(ast.Module(body=sub_body, type_ignores=[]))
            if sub_fp not in out:
                out.append(sub_fp)
    return tuple(out)


@dataclass(frozen=True)
class TriggerEvent:
    event_id: str
    event_type: TriggerEventType
    priority: int  # 0 最高，数值越大优先级越低
    timestamp_utc: datetime
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HypothesisTask:
    trial_id: str
    batch_id: str
    hypothesis_id: str
    trigger_event: TriggerEventType
    strategy_code: str
    params: dict[str, Any]
    data_end_date: str  # ISO 日期 YYYY-MM-DD，用于双轨气隙锁校验
    parent_trial_id: str | None = None
    mutation_depth: int = 0
    air_gap_mode: AirGapMode = AirGapMode.ARCHIVE
    data_path: str = ""
    reference_now_date: str | None = None  # 滚动轨测试/运行时可显式注入参考当日 ISO 日期（禁止大于服务器 UTC 当日）
    actual_data_max_date: str | None = None  # 由实际数据面板/文件扫描得出的真实最大 UTC 日期（用于防止元数据伪造）


@dataclass(frozen=True)
class StageResult:
    stage: FunnelStage
    passed: bool
    kill_reason_code: str | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    token_cost: int = 0
    detail: str = ""


@dataclass(frozen=True)
class TrialRecord:
    trial_id: str
    batch_id: str
    trigger_event: str
    hypothesis_id: str
    parent_trial_id: str
    mutation_depth: int
    max_stage_reached: str
    status: str
    kill_reason_code: str
    effective_n_weight: float
    sharpe_raw: float | None
    dsr_score: float | None
    token_cost: int
    timestamp_utc: str
    code_fingerprint: str = ""


# ------------------------------------------------------------------
# 零魔术方法精确类型校验与纯数据沙箱描述符（彻底杜绝父进程 pickle / 魔术方法 RCE）
# ------------------------------------------------------------------
_IMPORT_MODULE_RE = re.compile(r"^quant_system(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
_QUALNAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*$")
_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _safe_type_name(val: Any) -> str:
    """不触发任何用户魔术方法地读取对象真实类型名。"""
    try:
        return str(type.__getattribute__(type(val), "__name__"))
    except Exception:  # noqa: BLE001
        return "<unknown>"


def validate_strict_json_value(
    val: Any,
    *,
    field_name: str = "value",
    max_depth: int = 12,
    max_nodes: int = 10_000,
    max_str_len: int = 65_536,
    max_key_len: int = 256,
    max_int_bits: int = 256,
) -> Any:
    """零魔术方法严格校验并深克隆纯 JSON 原生值（拒绝一切自定义对象与内置类型子类）。"""
    nodes = 0

    def _walk(x: Any, depth: int) -> Any:
        nonlocal nodes
        if depth > max_depth:
            raise HoldoutAirGapError(f"{field_name} 嵌套层级超过硬上限 ({max_depth})")
        nodes += 1
        if nodes > max_nodes:
            raise HoldoutAirGapError(f"{field_name} JSON 节点数超过硬上限 ({max_nodes})")

        tx = type(x)
        if tx is type(None):
            return None
        if tx is bool:
            return x
        if tx is int:
            if x.bit_length() > max_int_bits:
                raise HoldoutAirGapError(f"{field_name} 整数位宽超限 (>{max_int_bits} bits)")
            return x
        if tx is float:
            if not math.isfinite(x):
                raise HoldoutAirGapError(f"{field_name} 包含非有限浮点数 (NaN/Inf)")
            return x
        if tx is str:
            if len(x) > max_str_len:
                raise HoldoutAirGapError(f"{field_name} 字符串长度超限 (>{max_str_len})")
            return x
        if tx is list:
            return [_walk(item, depth + 1) for item in x]
        if tx is dict:
            out: dict[str, Any] = {}
            for k, v in dict.items(x):
                if type(k) is not str:
                    raise HoldoutAirGapError(
                        f"{field_name} 仅允许原生 str 键，拒绝类型 {_safe_type_name(k)}"
                    )
                if len(k) > max_key_len:
                    raise HoldoutAirGapError(f"{field_name} 字典键长度超限 (>{max_key_len})")
                out[k] = _walk(v, depth + 1)
            return out

        raise HoldoutAirGapError(
            f"{field_name} 包含非严格 JSON 原生类型 {_safe_type_name(x)}，父进程零 pickle/零魔术方法拒绝放行"
        )

    return _walk(val, 0)


def validate_strict_panel_structure(
    panel_by_sym: Any,
    *,
    clone_for_json: bool = False,
    max_symbols: int = 512,
    max_bars_per_symbol: int = 200_000,
    max_fields_per_bar: int = 64,
    max_str_len: int = 4096,
) -> dict[str, list[dict[str, Any]]] | None:
    """零魔术方法校验内存行情面板结构，拒绝恶意自定义对象与 dict/list/str/int 子类。"""
    if type(panel_by_sym) is not dict or len(panel_by_sym) == 0:
        raise HoldoutAirGapError(
            f"评估面板必须为非空原生 dict，拒绝类型 {_safe_type_name(panel_by_sym)}"
        )
    if len(panel_by_sym) > max_symbols:
        raise HoldoutAirGapError(f"评估面板标的数超过硬上限 ({len(panel_by_sym)} > {max_symbols})")

    cloned: dict[str, list[dict[str, Any]]] | None = {} if clone_for_json else None
    for sym, bars in dict.items(panel_by_sym):
        if type(sym) is not str or not sym or len(sym) > 128:
            raise HoldoutAirGapError(
                f"评估面板标的键必须为非空短原生 str，拒绝类型 {_safe_type_name(sym)}"
            )
        t_bars = type(bars)
        if t_bars is not list and t_bars is not tuple:
            raise HoldoutAirGapError(
                f"评估面板标的 {sym!r} 的 K 线序列必须为原生 list/tuple，拒绝类型 {_safe_type_name(bars)}"
            )
        if len(bars) > max_bars_per_symbol:
            raise HoldoutAirGapError(
                f"评估面板标的 {sym!r} K 线数超过硬上限 ({len(bars)} > {max_bars_per_symbol})"
            )
        out_bars: list[dict[str, Any]] | None = [] if clone_for_json else None
        for b in bars:
            if type(b) is not dict:
                raise HoldoutAirGapError(
                    f"评估面板单根 bar 必须为原生 dict，拒绝类型 {_safe_type_name(b)}"
                )
            if len(b) > max_fields_per_bar:
                raise HoldoutAirGapError(
                    f"评估面板单根 bar 字段数超过硬上限 ({len(b)} > {max_fields_per_bar})"
                )
            out_b: dict[str, Any] | None = {} if clone_for_json else None
            for k, v in dict.items(b):
                if type(k) is not str or not k or len(k) > 128:
                    raise HoldoutAirGapError(
                        f"评估面板 bar 字段键必须为非空短原生 str，拒绝类型 {_safe_type_name(k)}"
                    )
                tv = type(v)
                if tv is type(None) or tv is bool:
                    val_out: Any = v
                elif tv is int:
                    if v.bit_length() > 256:
                        raise HoldoutAirGapError(f"评估面板字段 {k!r} 整数位宽超限")
                    val_out = v
                elif tv is float:
                    if not math.isfinite(v):
                        raise HoldoutAirGapError(f"评估面板字段 {k!r} 包含非有限浮点数")
                    val_out = v
                elif tv is str:
                    if len(v) > max_str_len:
                        raise HoldoutAirGapError(f"评估面板字段 {k!r} 字符串长度超限")
                    val_out = v
                elif tv is date or tv is datetime:
                    val_out = v.isoformat() if clone_for_json else v
                else:
                    raise HoldoutAirGapError(
                        f"评估面板字段 {k!r} 包含禁止类型 {_safe_type_name(v)}，父进程零魔术方法拒绝放行"
                    )
                if out_b is not None:
                    out_b[k] = val_out
            if out_bars is not None and out_b is not None:
                out_bars.append(out_b)
        if cloned is not None and out_bars is not None:
            cloned[sym] = out_bars
    return cloned


def validate_hypothesis_task_strict(
    task: Any,
    *,
    allow_none_params: bool = False,
) -> dict[str, Any] | None:
    """零魔术方法校验 HypothesisTask 全部 13 个字段（拒绝子类与非原生字段），返回深克隆 params 或 None。"""
    if type(task) is not HypothesisTask:
        raise HoldoutAirGapError(
            f"任务对象必须为原生 HypothesisTask，拒绝类型 {_safe_type_name(task)}"
        )

    for fname, max_len in (
        ("trial_id", 256),
        ("batch_id", 256),
        ("hypothesis_id", 256),
        ("data_end_date", 128),
        ("data_path", 4096),
        ("strategy_code", 262_144),
    ):
        val = object.__getattribute__(task, fname)
        if type(val) is not str:
            raise HoldoutAirGapError(
                f"HypothesisTask.{fname} 必须为原生 str，拒绝类型 {_safe_type_name(val)}"
            )
        if len(val) > max_len:
            raise HoldoutAirGapError(f"HypothesisTask.{fname} 长度超限 (>{max_len})")

    for fname, max_len in (
        ("parent_trial_id", 256),
        ("reference_now_date", 128),
        ("actual_data_max_date", 128),
    ):
        val = object.__getattribute__(task, fname)
        if val is not None:
            if type(val) is not str:
                raise HoldoutAirGapError(
                    f"HypothesisTask.{fname} 必须为原生 str 或 None，拒绝类型 {_safe_type_name(val)}"
                )
            if len(val) > max_len:
                raise HoldoutAirGapError(f"HypothesisTask.{fname} 长度超限 (>{max_len})")

    depth = object.__getattribute__(task, "mutation_depth")
    if type(depth) is not int or abs(depth) > 10**9:
        raise HoldoutAirGapError(
            f"HypothesisTask.mutation_depth 必须为原生 int，拒绝类型 {_safe_type_name(depth)}"
        )

    trig = object.__getattribute__(task, "trigger_event")
    if type(trig) is not TriggerEventType:
        raise HoldoutAirGapError(
            f"HypothesisTask.trigger_event 必须为原生 TriggerEventType，拒绝类型 {_safe_type_name(trig)}"
        )

    mode = object.__getattribute__(task, "air_gap_mode")
    if type(mode) is not AirGapMode:
        raise HoldoutAirGapError(
            f"HypothesisTask.air_gap_mode 必须为原生 AirGapMode，拒绝类型 {_safe_type_name(mode)}"
        )

    raw_params = object.__getattribute__(task, "params")
    if raw_params is None and allow_none_params:
        return None
    if type(raw_params) is not dict:
        raise HoldoutAirGapError(
            f"HypothesisTask.params 必须为原生 dict，拒绝类型 {_safe_type_name(raw_params)}"
        )
    return validate_strict_json_value(raw_params, field_name="HypothesisTask.params")


def serialize_hypothesis_task_strict(task: HypothesisTask) -> dict[str, Any]:
    """将已验证的 HypothesisTask 转换为 100% 严格纯 JSON 字典供跨进程传输。"""
    clean_params = validate_hypothesis_task_strict(task, allow_none_params=False)
    assert clean_params is not None
    return {
        "trial_id": object.__getattribute__(task, "trial_id"),
        "batch_id": object.__getattribute__(task, "batch_id"),
        "hypothesis_id": object.__getattribute__(task, "hypothesis_id"),
        "trigger_event": object.__getattribute__(task, "trigger_event").value,
        "strategy_code": object.__getattribute__(task, "strategy_code"),
        "params": clean_params,
        "data_end_date": object.__getattribute__(task, "data_end_date"),
        "parent_trial_id": object.__getattribute__(task, "parent_trial_id"),
        "mutation_depth": object.__getattribute__(task, "mutation_depth"),
        "air_gap_mode": object.__getattribute__(task, "air_gap_mode").value,
        "data_path": object.__getattribute__(task, "data_path"),
        "reference_now_date": object.__getattribute__(task, "reference_now_date"),
        "actual_data_max_date": object.__getattribute__(task, "actual_data_max_date"),
    }


def deserialize_hypothesis_task_strict(payload: dict[str, Any]) -> HypothesisTask:
    """在 AppContainer 子进程中将纯 JSON 字典还原为 HypothesisTask。"""
    return HypothesisTask(
        trial_id=str(payload["trial_id"]),
        batch_id=str(payload["batch_id"]),
        hypothesis_id=str(payload["hypothesis_id"]),
        trigger_event=TriggerEventType(str(payload["trigger_event"])),
        strategy_code=str(payload["strategy_code"]),
        params=dict(payload["params"]),
        data_end_date=str(payload["data_end_date"]),
        parent_trial_id=payload["parent_trial_id"],
        mutation_depth=int(payload["mutation_depth"]),
        air_gap_mode=AirGapMode(str(payload["air_gap_mode"])),
        data_path=str(payload["data_path"]),
        reference_now_date=payload["reference_now_date"],
        actual_data_max_date=payload["actual_data_max_date"],
    )


@dataclass(frozen=True)
class SandboxEvaluatorSpec:
    """纯数据可 JSON 化的沙箱评估器描述符（父进程绝不 import、绝不 exec、绝不 pickle 任何用户对象）。"""

    kind: Literal["import", "source"]
    module: str | None = None
    qualname: str | None = None
    source: str | None = None
    entrypoint: str | None = None
    config: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        kind = object.__getattribute__(self, "kind")
        if type(kind) is not str or kind not in ("import", "source"):
            raise HoldoutAirGapError(
                f"SandboxEvaluatorSpec.kind 非法，仅允许 'import' 或 'source'，收到类型 {_safe_type_name(kind)}"
            )
        module = object.__getattribute__(self, "module")
        qualname = object.__getattribute__(self, "qualname")
        source = object.__getattribute__(self, "source")
        entrypoint = object.__getattribute__(self, "entrypoint")
        raw_cfg = object.__getattribute__(self, "config")
        if type(raw_cfg) is not dict:
            raise HoldoutAirGapError(
                f"SandboxEvaluatorSpec.config 必须为原生 dict，拒绝类型 {_safe_type_name(raw_cfg)}"
            )
        clean_cfg = validate_strict_json_value(raw_cfg, field_name="SandboxEvaluatorSpec.config")
        object.__setattr__(self, "config", clean_cfg)

        if kind == "import":
            if source is not None or entrypoint is not None:
                raise HoldoutAirGapError("SandboxEvaluatorSpec(kind='import') 不允许附带 source/entrypoint")
            if type(module) is not str or len(module) > 256 or not _IMPORT_MODULE_RE.match(module):
                raise HoldoutAirGapError(
                    "SandboxEvaluatorSpec.module 必须位于白名单 quant_system.* 命名空间且符合严格标识符格式"
                )
            if type(qualname) is not str or len(qualname) > 256 or not _QUALNAME_RE.match(qualname):
                raise HoldoutAirGapError("SandboxEvaluatorSpec.qualname 必须为合法点分标识符")
        else:
            if module is not None or qualname is not None:
                raise HoldoutAirGapError("SandboxEvaluatorSpec(kind='source') 不允许附带 module/qualname")
            if type(source) is not str or not source.strip() or len(source) > 65_536:
                raise HoldoutAirGapError("SandboxEvaluatorSpec.source 必须为非空原生 str 且长度 <= 65536")
            if type(entrypoint) is not str or len(entrypoint) > 128 or not _IDENTIFIER_RE.match(entrypoint):
                raise HoldoutAirGapError("SandboxEvaluatorSpec.entrypoint 必须为合法标识符原生 str")

    @classmethod
    def from_import(
        cls,
        module: str,
        qualname: str,
        *,
        config: dict[str, Any] | None = None,
    ) -> "SandboxEvaluatorSpec":
        """构造白名单模块入口引用描述符（父进程仅做正则校验，绝不执行 import）。"""
        return cls(
            kind="import",
            module=module,
            qualname=qualname,
            config={} if config is None else config,
        )

    @classmethod
    def from_source(
        cls,
        source: str,
        *,
        entrypoint: str = "evaluate",
        config: dict[str, Any] | None = None,
    ) -> "SandboxEvaluatorSpec":
        """构造纯源码文本描述符（父进程仅做长度与 JSON 参数校验，由 AppContainer 子进程自行编译执行）。"""
        return cls(
            kind="source",
            source=source,
            entrypoint=entrypoint,
            config={} if config is None else config,
        )

    def to_wire_dict(self) -> dict[str, Any]:
        """再次执行零魔术方法校验并输出纯 JSON 线缆字典（防止构造后原地篡改 config 引用）。"""
        raw_cfg = object.__getattribute__(self, "config")
        if type(raw_cfg) is not dict:
            raise HoldoutAirGapError("SandboxEvaluatorSpec.config 遭到非法篡改")
        clean_cfg = validate_strict_json_value(raw_cfg, field_name="SandboxEvaluatorSpec.config")
        kind = object.__getattribute__(self, "kind")
        if kind == "import":
            return {
                "kind": "import",
                "module": object.__getattribute__(self, "module"),
                "qualname": object.__getattribute__(self, "qualname"),
                "config": clean_cfg,
            }
        return {
            "kind": "source",
            "source": object.__getattribute__(self, "source"),
            "entrypoint": object.__getattribute__(self, "entrypoint"),
            "config": clean_cfg,
        }
