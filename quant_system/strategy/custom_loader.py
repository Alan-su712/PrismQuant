"""用户自定义 / 第三方 `.py` 策略插件加载器（AST 安全沙箱 + 防未来函数安检 + 热注册）。"""

from __future__ import annotations

import ast
import builtins
import hashlib
import math
import os
import re
import stat
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from quant_system.paths import RUNTIME

USER_STRATEGIES_DIR: Path = RUNTIME / "user_strategies"
MAX_CUSTOM_STRATEGY_BYTES: int = 256 * 1024  # 256 KB

ALLOWED_IMPORTS: frozenset[str] = frozenset({
    "math",
    "statistics",
    "datetime",
    "collections",
    "itertools",
    "functools",
    "typing",
    "dataclasses",
    "decimal",
    "fractions",
    "bisect",
    "heapq",
    "operator",
    "numpy",
    "pandas",
    "scipy",
})

FORBIDDEN_BUILTINS: frozenset[str] = frozenset({
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
    "globals",
    "locals",
    "vars",
    "getattr",
    "setattr",
    "delattr",
    "dir",
    "memoryview",
})

FORBIDDEN_DUNDER_ATTRS: frozenset[str] = frozenset({
    "__subclasses__",
    "__globals__",
    "__builtins__",
    "__code__",
    "__class__",
    "__base__",
    "__bases__",
    "__mro__",
    "__dict__",
    "__import__",
    "__loader__",
    "__spec__",
    "__closure__",
    "__reduce__",
    "__reduce_ex__",
    "__init__",
    "__new__",
    "__getattribute__",
    "__setattr__",
    "__delattr__",
    "__getstate__",
    "__setstate__",
    "gi_frame",
    "cr_frame",
    "ag_frame",
})

# 封禁 pandas / numpy / scipy / pickle 等允许模块上的文件 I/O、反序列化与系统调用方法，防止主进程逃逸与 Pickle RCE
FORBIDDEN_IO_CALLS: frozenset[str] = frozenset({
    "to_csv", "to_parquet", "to_pickle", "to_json", "to_sql", "to_excel",
    "to_feather", "to_hdf", "to_orc", "to_stata", "to_clipboard", "to_xml",
    "to_html", "to_latex", "tofile",
    "read_pickle", "read_csv", "read_parquet", "read_json", "read_sql",
    "read_sql_query", "read_sql_table", "read_excel", "read_hdf", "read_feather",
    "read_orc", "read_stata", "read_clipboard", "read_table", "read_fwf",
    "read_xml", "read_html", "read_gbq", "read_spss", "fromfile",
    "load", "loads", "dump", "dumps",
    "save", "savez", "savez_compressed", "savetxt", "loadtxt", "genfromtxt",
    "memmap", "open_memmap",
    "loadmat", "savemat", "mmread", "mmwrite", "whosmat",
    "HDFStore", "ExcelFile", "ExcelWriter", "SQLDatabase",
    "system", "popen", "remove", "unlink", "rmdir", "mkdir", "makedirs",
    "rename", "chmod", "chown", "symlink",
})

_SAFE_BUILTINS_NAMES: tuple[str, ...] = (
    "abs", "all", "any", "bool", "dict", "divmod", "enumerate", "filter",
    "float", "frozenset", "int", "isinstance", "issubclass", "iter", "len",
    "list", "map", "max", "min", "next", "pow", "range", "repr", "reversed",
    "round", "set", "slice", "sorted", "str", "sum", "tuple", "zip",
    "Exception", "ValueError", "TypeError", "KeyError", "IndexError",
    "ZeroDivisionError", "RuntimeError", "StopIteration",
    "True", "False", "None",
)

_LOCK = threading.RLock()
_REVISION_KEY = os.urandom(32)
_CUSTOM_IDS: set[str] = set()
_LAST_LOADED_META: list[dict[str, Any]] = []
_LAST_REJECTED_META: list[dict[str, Any]] = []
_CUSTOM_SPEC_FACTORY: Callable[..., Any] | None = None


def bind_strategy_spec_factory(factory: Callable[..., Any]) -> None:
    """由 registry.py 注入 StrategySpec 构造器，避免循环导入。"""
    global _CUSTOM_SPEC_FACTORY
    _CUSTOM_SPEC_FACTORY = factory


def default_user_strategies_dir() -> Path:
    return USER_STRATEGIES_DIR


def sanitize_strategy_filename(raw_name: str) -> str:
    """净化上传文件名，严防路径穿越并强制 `.py` 扩展名。"""
    base = Path(str(raw_name or "").strip()).name
    if base.lower().endswith(".py"):
        stem = base[:-3]
    else:
        stem = base
    stem = re.sub(r"[^a-zA-Z0-9_\-]+", "_", stem).strip("_-").lower()
    if not stem:
        stem = "custom_strategy"
    if stem[0].isdigit():
        stem = "s_" + stem
    stem = stem[:48]
    return f"{stem}.py"


def _sanitize_strategy_id(raw_id: str, fallback_stem: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", str(raw_id or "").strip().lower()).strip("_")
    if not clean:
        clean = re.sub(r"[^a-zA-Z0-9_]+", "_", fallback_stem.lower()).strip("_")
    if not clean:
        clean = "strategy"
    if not clean.startswith("custom_"):
        clean = f"custom_{clean}"
    return clean[:52]


def _is_negative_number(node: ast.AST) -> bool:
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        if isinstance(node.operand, ast.Constant) and isinstance(node.operand.value, (int, float)):
            return float(node.operand.value) > 0
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return float(node.value) < 0
    return False


def _build_static_checks(
    violations: list[dict[str, Any]],
    *,
    syntax_ok: bool,
    size_ok: bool,
    has_entry_fn: bool,
    imports_used: list[str],
    line_count: int,
    byte_size: int,
) -> list[dict[str, Any]]:
    """根据静态 AST 扫描结果生成结构化 5 关体检明细。"""
    def _by_codes(codes: set[str]) -> list[dict[str, Any]]:
        return [v for v in violations if str(v.get("code") or "") in codes]

    c1_errs = _by_codes({"EMPTY", "TOO_LARGE", "SYNTAX_ERROR"})
    c2_errs = _by_codes({"FORBIDDEN_IMPORT", "RELATIVE_IMPORT"})
    c3_errs = _by_codes({"FORBIDDEN_ATTR", "FORBIDDEN_CALL"})
    c4_errs = _by_codes({"LOOKAHEAD_BFILL", "LOOKAHEAD_SHIFT"})
    c5_errs = _by_codes({"MISSING_ENTRY"})

    return [
        {
            "key": "size_syntax",
            "title_cn": "文件体积与 Python 语法解析",
            "title_en": "File Size & Python Syntax Parse",
            "status": "passed" if (syntax_ok and size_ok and not c1_errs) else "failed",
            "detail": (
                f"{line_count} 行 · {byte_size} 字节 · AST 语法树完整"
                if (syntax_ok and size_ok and not c1_errs)
                else (c1_errs[0]["message"] if c1_errs else "语法或体积检查未通过")
            ),
            "violations": c1_errs,
        },
        {
            "key": "import_whitelist",
            "title_cn": "纯数学库导入白名单校验",
            "title_en": "Pure-Math Import Whitelist",
            "status": (
                "skipped"
                if not (syntax_ok and size_ok)
                else ("passed" if not c2_errs else "failed")
            ),
            "detail": (
                (f"已验证 {len(imports_used)} 个受信任模块（{', '.join(imports_used[:5])}）" if imports_used else "无外部导入，零依赖污染")
                if (syntax_ok and size_ok and not c2_errs)
                else (c2_errs[0]["message"] if c2_errs else "因前序语法失败跳过")
            ),
            "violations": c2_errs,
        },
        {
            "key": "sandbox_escape",
            "title_cn": "沙箱逃逸与危险内置调用拦截",
            "title_en": "Sandbox Escape & Dangerous Builtins",
            "status": (
                "skipped"
                if not (syntax_ok and size_ok)
                else ("passed" if not c3_errs else "failed")
            ),
            "detail": (
                "未发现 eval/exec/open/网络/系统调用或 dunder 逃逸"
                if (syntax_ok and size_ok and not c3_errs)
                else (c3_errs[0]["message"] if c3_errs else "因前序语法失败跳过")
            ),
            "violations": c3_errs,
        },
        {
            "key": "anti_lookahead",
            "title_cn": "防未来函数静态验毒（PIT 门禁）",
            "title_en": "Anti-Lookahead Static PitGate",
            "status": (
                "skipped"
                if not (syntax_ok and size_ok)
                else ("passed" if not c4_errs else "failed")
            ),
            "detail": (
                "未检测到 shift(-k) / bfill / backfill 等未来函数泄漏"
                if (syntax_ok and size_ok and not c4_errs)
                else (c4_errs[0]["message"] if c4_errs else "因前序语法失败跳过")
            ),
            "violations": c4_errs,
        },
        {
            "key": "entry_contract",
            "title_cn": "入口函数与 STRATEGY_META 契约",
            "title_en": "Entrypoint & STRATEGY_META Contract",
            "status": (
                "skipped"
                if not (syntax_ok and size_ok)
                else ("passed" if (has_entry_fn and not c5_errs) else "failed")
            ),
            "detail": (
                "已识别 compute_target_weights / target_weights 标准入口"
                if (syntax_ok and size_ok and has_entry_fn and not c5_errs)
                else (c5_errs[0]["message"] if c5_errs else "因前序语法失败跳过")
            ),
            "violations": c5_errs,
        },
    ]


def audit_custom_strategy_source(source: str) -> dict[str, Any]:
    """对自定义 `.py` 策略源码执行 AST 安全沙箱 + 防未来函数静态安检。"""
    violations: list[dict[str, Any]] = []
    raw_text = source if isinstance(source, str) else ""
    raw_bytes = raw_text.encode("utf-8", errors="replace")
    byte_size = len(raw_bytes)
    line_count = len(raw_text.splitlines()) if raw_text else 0
    sha256 = hashlib.sha256(raw_bytes).hexdigest()

    if not raw_text.strip():
        violations = [{"line": 1, "code": "EMPTY", "message": "策略源码为空"}]
        return {
            "ok": False,
            "violations": violations,
            "checks": _build_static_checks(
                violations, syntax_ok=False, size_ok=False, has_entry_fn=False,
                imports_used=[], line_count=line_count, byte_size=byte_size,
            ),
            "line_count": line_count,
            "byte_size": byte_size,
            "sha256": sha256,
            "imports_used": [],
        }

    if byte_size > MAX_CUSTOM_STRATEGY_BYTES:
        violations = [{
            "line": 1,
            "code": "TOO_LARGE",
            "message": f"策略文件体积超出上限（{byte_size} > {MAX_CUSTOM_STRATEGY_BYTES} 字节）",
        }]
        return {
            "ok": False,
            "violations": violations,
            "checks": _build_static_checks(
                violations, syntax_ok=False, size_ok=False, has_entry_fn=False,
                imports_used=[], line_count=line_count, byte_size=byte_size,
            ),
            "line_count": line_count,
            "byte_size": byte_size,
            "sha256": sha256,
            "imports_used": [],
        }

    try:
        tree = ast.parse(raw_text)
    except SyntaxError as exc:
        violations = [{
            "line": int(exc.lineno or 1),
            "code": "SYNTAX_ERROR",
            "message": f"Python 语法错误：{exc.msg}",
        }]
        return {
            "ok": False,
            "violations": violations,
            "checks": _build_static_checks(
                violations, syntax_ok=False, size_ok=True, has_entry_fn=False,
                imports_used=[], line_count=line_count, byte_size=byte_size,
            ),
            "line_count": line_count,
            "byte_size": byte_size,
            "sha256": sha256,
            "imports_used": [],
        }

    has_entry_fn = False
    imports_used_set: set[str] = set()
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in {"compute_target_weights", "target_weights"}:
            has_entry_fn = True

    for node in ast.walk(tree):
        # 1. 导入白名单安检（同时拦截子模块与别名导入的 I/O、反序列化模块/函数）
        if isinstance(node, ast.Import):
            for alias in node.names:
                parts = str(alias.name or "").split(".")
                root = parts[0]
                if root not in ALLOWED_IMPORTS:
                    violations.append({
                        "line": int(getattr(node, "lineno", 1)),
                        "code": "FORBIDDEN_IMPORT",
                        "message": f"禁止导入未授权模块 `{alias.name}`（仅允许纯数学/量化库：{', '.join(sorted(ALLOWED_IMPORTS))}）",
                    })
                elif any(seg in {"io", "pickle", "serialization", "formats"} for seg in parts[1:]):
                    violations.append({
                        "line": int(getattr(node, "lineno", 1)),
                        "code": "FORBIDDEN_IMPORT",
                        "message": f"安全沙箱禁止导入 I/O 子模块 `{alias.name}`",
                    })
                else:
                    imports_used_set.add(root)
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                violations.append({
                    "line": int(getattr(node, "lineno", 1)),
                    "code": "RELATIVE_IMPORT",
                    "message": "自定义策略禁止使用相对导入（relative import）",
                })
            else:
                parts = str(node.module or "").split(".")
                root = parts[0]
                if root not in ALLOWED_IMPORTS:
                    violations.append({
                        "line": int(getattr(node, "lineno", 1)),
                        "code": "FORBIDDEN_IMPORT",
                        "message": f"禁止从 `{node.module}` 导入（仅允许纯数学/量化库）",
                    })
                elif any(seg in {"io", "pickle", "serialization", "formats"} for seg in parts[1:]):
                    violations.append({
                        "line": int(getattr(node, "lineno", 1)),
                        "code": "FORBIDDEN_IMPORT",
                        "message": f"安全沙箱禁止从 I/O 子模块 `{node.module}` 导入",
                    })
                else:
                    blocked_names = [
                        alias.name
                        for alias in node.names
                        if alias.name in FORBIDDEN_IO_CALLS or alias.name in {"io", "pickle"} or alias.name == "*"
                    ]
                    if blocked_names:
                        violations.append({
                            "line": int(getattr(node, "lineno", 1)),
                            "code": "FORBIDDEN_IMPORT",
                            "message": f"安全沙箱禁止从 `{node.module}` 导入受限符号：{', '.join(blocked_names)}",
                        })
                    else:
                        imports_used_set.add(root)

        # 2. 禁止 dunder 沙箱逃逸与文件 I/O / 反序列化属性访问（同时封堵别名绑定如 fn = pd.read_pickle）
        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_DUNDER_ATTRS:
                violations.append({
                    "line": int(getattr(node, "lineno", 1)),
                    "code": "FORBIDDEN_ATTR",
                    "message": f"禁止访问受限属性 `{node.attr}`",
                })
            elif node.attr in FORBIDDEN_IO_CALLS:
                violations.append({
                    "line": int(getattr(node, "lineno", 1)),
                    "code": "FORBIDDEN_CALL",
                    "message": f"安全沙箱禁止文件 I/O / 反序列化接口 `.{node.attr}`",
                })

        # 3. 禁止危险内置调用 + 静态防未来函数检查
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_BUILTINS:
                violations.append({
                    "line": int(getattr(node, "lineno", 1)),
                    "code": "FORBIDDEN_CALL",
                    "message": f"安全沙箱禁止调用 `{node.func.id}()`",
                })
            elif isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr in {"bfill", "backfill"}:
                    violations.append({
                        "line": int(getattr(node, "lineno", 1)),
                        "code": "LOOKAHEAD_BFILL",
                        "message": f"防未来函数拦截：禁止使用向后填充 `.{attr}()` 偷看未来数据",
                    })
                elif attr == "fillna":
                    for kw in node.keywords:
                        if kw.arg == "method" and isinstance(kw.value, ast.Constant):
                            if str(kw.value.value).lower() in {"bfill", "backfill"}:
                                violations.append({
                                    "line": int(getattr(node, "lineno", 1)),
                                    "code": "LOOKAHEAD_BFILL",
                                    "message": "防未来函数拦截：禁止 `fillna(method='bfill')` 向后填充未来数据",
                                })
                elif attr == "shift":
                    if node.args and _is_negative_number(node.args[0]):
                        violations.append({
                            "line": int(getattr(node, "lineno", 1)),
                            "code": "LOOKAHEAD_SHIFT",
                            "message": "防未来函数拦截：禁止 `.shift(-k)` 负数滞后偷看未来 K 线",
                        })
                    for kw in node.keywords:
                        if kw.arg == "periods" and _is_negative_number(kw.value):
                            violations.append({
                                "line": int(getattr(node, "lineno", 1)),
                                "code": "LOOKAHEAD_SHIFT",
                                "message": "防未来函数拦截：禁止 `.shift(periods=-k)` 偷看未来 K 线",
                            })

    if not has_entry_fn:
        violations.append({
            "line": 1,
            "code": "MISSING_ENTRY",
            "message": "缺少入口函数：请定义 `def compute_target_weights(bars: dict, held: list[str]) -> dict[str, float]:`",
        })

    imports_used = sorted(imports_used_set)
    return {
        "ok": len(violations) == 0,
        "violations": violations,
        "checks": _build_static_checks(
            violations,
            syntax_ok=True,
            size_ok=True,
            has_entry_fn=has_entry_fn,
            imports_used=imports_used,
            line_count=line_count,
            byte_size=byte_size,
        ),
        "line_count": line_count,
        "byte_size": byte_size,
        "sha256": sha256,
        "imports_used": imports_used,
    }


def _safe_restricted_import(
    name: str,
    globals_: dict[str, Any] | None = None,
    locals_: dict[str, Any] | None = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise ImportError("Relative imports are disabled in custom strategy sandbox")
    root = str(name or "").split(".")[0]
    if root not in ALLOWED_IMPORTS:
        raise ImportError(f"Module `{name}` is not allowed in custom strategy sandbox")
    return builtins.__import__(name, globals_, locals_, fromlist, 0)


def _build_safe_namespace() -> dict[str, Any]:
    safe_builtins: dict[str, Any] = {
        k: getattr(builtins, k) for k in _SAFE_BUILTINS_NAMES if hasattr(builtins, k)
    }
    safe_builtins["__import__"] = _safe_restricted_import
    return {"__builtins__": safe_builtins}


def _normalize_target_weights(raw: Any, max_position_pct: float = 1.0) -> dict[str, float]:
    """Fail-Closed 权重清洗与归一化：剔除 NaN/Inf/负值并夹紧单票上限与总仓位 <= 1.0。"""
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, float] = {}
    cap = max(0.01, min(1.0, float(max_position_pct or 1.0)))
    for sym, val in raw.items():
        s = str(sym or "").strip().upper()
        if not s:
            continue
        try:
            w = float(val)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(w) or w <= 0.0:
            continue
        cleaned[s] = min(w, cap)
    total = sum(cleaned.values())
    if total > 1.0:
        cleaned = {k: round(v / total, 6) for k, v in cleaned.items()}
    else:
        cleaned = {k: round(v, 6) for k, v in cleaned.items()}
    return cleaned


def _wrap_custom_target_fn(
    fn: Callable[..., Any],
    *,
    default_params: dict[str, Any],
    max_position_pct: float,
) -> Callable[[dict, list[str]], dict[str, float]]:
    def _runner(bars: dict, held: list[str]) -> dict[str, float]:
        try:
            try:
                res = fn(bars, held, dict(default_params))
            except TypeError:
                res = fn(bars, held)
            return _normalize_target_weights(res, max_position_pct=max_position_pct)
        except Exception:
            return {}

    return _runner


def _read_strategy_version(path: Path) -> tuple[bytes, str, os.stat_result]:
    """对本次实际读取的文件生成仅本进程可复核的版本，目录不返回路径或内容摘要。"""
    def identity(info: os.stat_result) -> tuple[int, ...]:
        return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size

    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        raise OSError("策略必须是未链接的普通文件")
    with path.open("rb") as handle:
        data = handle.read(MAX_CUSTOM_STRATEGY_BYTES + 1)
    info = path.lstat()
    if identity(before) != identity(info) or info.st_nlink != 1:
        raise OSError("读取期间文件已变化")
    version = hashlib.blake2s(key=_REVISION_KEY, digest_size=16)
    version.update(os.fsencode(path.resolve()) + b"\0")
    version.update(repr(identity(info)).encode())
    version.update(data)
    return data, version.hexdigest(), info


def _load_one_custom_file(
    file_path: Path,
    *,
    builtin_ids: frozenset[str],
) -> tuple[Any | None, dict[str, Any] | None, dict[str, Any] | None]:
    """加载单个自定义策略文件，返回 (StrategySpec | None, loaded_meta | None, rejected_meta | None)。"""
    try:
        data, revision, info = _read_strategy_version(file_path)
        source = data.decode("utf-8")
    except Exception as exc:
        return None, None, {
            "file": file_path.name,
            "ok": False,
            "violations": [{"line": 1, "code": "READ_ERROR", "message": f"读取失败：{exc}"}],
        }

    audit = audit_custom_strategy_source(source)
    if not audit["ok"]:
        return None, None, {
            "file": file_path.name,
            "ok": False,
            "violations": audit["violations"],
        }

    ns = _build_safe_namespace()
    try:
        compiled = compile(source, str(file_path), "exec")
        exec(compiled, ns, ns)  # noqa: S102 - guarded by AST sandbox + restricted builtins
    except Exception as exc:
        return None, None, {
            "file": file_path.name,
            "ok": False,
            "violations": [{"line": 1, "code": "EXEC_ERROR", "message": f"模块初始化失败：{type(exc).__name__}: {exc}"}],
        }

    fn = ns.get("compute_target_weights") or ns.get("target_weights")
    if not callable(fn):
        return None, None, {
            "file": file_path.name,
            "ok": False,
            "violations": [{"line": 1, "code": "MISSING_ENTRY", "message": "入口函数不可调用"}],
        }

    meta = ns.get("STRATEGY_META") if isinstance(ns.get("STRATEGY_META"), dict) else {}
    strat_id = _sanitize_strategy_id(str(meta.get("id") or ""), file_path.stem)
    if strat_id in builtin_ids:
        strat_id = _sanitize_strategy_id(f"user_{strat_id}", file_path.stem)

    label_cn = str(meta.get("name") or meta.get("label_cn") or file_path.stem).strip()[:80]
    summary = str(meta.get("summary") or meta.get("description") or "用户自定义第三方策略插件").strip()[:220]
    raw_syms = meta.get("symbols") or meta.get("universe") or ["SPY", "QQQ", "TLT", "GLD"]
    if isinstance(raw_syms, (list, tuple)):
        universe = tuple(str(x).strip().upper() for x in raw_syms if str(x).strip()) or ("SPY", "QQQ")
    else:
        universe = ("SPY", "QQQ")

    max_pos = max(1, min(200, int(meta.get("max_positions") or min(len(universe), 5))))
    max_pct = max(0.02, min(1.0, float(meta.get("max_position_pct") or round(1.0 / max_pos, 3))))
    stop_loss = max(0.01, min(0.35, float(meta.get("intraday_stop_loss_pct") or 0.08)))
    history_days = max(20, min(1500, int(meta.get("history_days") or 120)))
    defensive_symbol = str(meta.get("defensive_symbol") or "SHY").strip().upper() or "SHY"
    asset_kind = str(meta.get("asset_kind") or "single_stock").strip()
    if asset_kind not in {"etf_basket", "single_stock", "broad_equities"}:
        asset_kind = "single_stock"
    default_params = meta.get("default_params") if isinstance(meta.get("default_params"), dict) else {}

    wrapped_fn = _wrap_custom_target_fn(fn, default_params=default_params, max_position_pct=max_pct)

    if _CUSTOM_SPEC_FACTORY is None:
        raise RuntimeError("StrategySpec factory not bound")

    spec = _CUSTOM_SPEC_FACTORY(
        name=strat_id,
        label_cn=label_cn,
        universe=universe,
        max_positions=max_pos,
        max_position_pct=max_pct,
        defensive_symbol=defensive_symbol,
        intraday_stop_loss_pct=stop_loss,
        history_days=history_days,
        validated=False,
        research_id="custom",
        paper_only=True,
        target_fn=wrapped_fn,
        asset_kind=asset_kind,
        is_custom=True,
        source_file=file_path.name,
        summary=summary,
    )

    mtime_iso = datetime.fromtimestamp(info.st_mtime, tz=timezone.utc).isoformat()
    loaded_meta = {
        "id": strat_id,
        "name": label_cn,
        "summary": summary,
        "file": file_path.name,
        "revision": revision,
        "universe": list(universe),
        "max_positions": max_pos,
        "max_position_pct": max_pct,
        "intraday_stop_loss_pct": stop_loss,
        "paper_only": True,
        "ast_status": "passed",
        "updated_at": mtime_iso,
    }
    return spec, loaded_meta, None


def reload_custom_strategies(
    registry_dict: dict[str, Any],
    *,
    user_dir: Path | None = None,
) -> dict[str, Any]:
    """扫描 `runtime/user_strategies/*.py`，通过 AST 安检后热注入 `STRATEGY_REGISTRY`。"""
    target_dir = Path(user_dir) if user_dir is not None else default_user_strategies_dir()
    with _LOCK:
        for old_id in list(_CUSTOM_IDS):
            registry_dict.pop(old_id, None)
        _CUSTOM_IDS.clear()

        builtin_ids = frozenset(registry_dict.keys())
        loaded: list[dict[str, Any]] = []
        rejected: list[dict[str, Any]] = []

        if target_dir.exists() and target_dir.is_dir():
            for file_path in sorted(target_dir.glob("*.py")):
                if file_path.name.startswith("_"):
                    continue
                spec, meta_ok, meta_err = _load_one_custom_file(file_path, builtin_ids=builtin_ids)
                if spec is not None and meta_ok is not None:
                    registry_dict[spec.name] = spec
                    _CUSTOM_IDS.add(spec.name)
                    loaded.append(meta_ok)
                elif meta_err is not None:
                    rejected.append(meta_err)

        _LAST_LOADED_META[:] = [dict(row) for row in loaded]
        _LAST_REJECTED_META[:] = rejected
        return {
            "directory": "user_strategies",
            "loaded": list(loaded),
            # 详细报错可能包含源码片段或个人路径，仅在显式查看源码时提供。
            "rejected": [
                {"file": row["file"], "ok": False, "violations": [
                    {"line": v["line"], "code": v["code"], "message": "策略未通过加载检查"}
                    for v in row["violations"]
                ]}
                for row in rejected
            ],
            "loaded_count": len(loaded),
            "rejected_count": len(rejected),
        }


def _build_full_audit_report(
    audit: dict[str, Any],
    *,
    sandbox_status: str,
    sandbox_detail: str,
    sandbox_violations: list[dict[str, Any]] | None = None,
    elapsed_ms: int = 0,
) -> dict[str, Any]:
    """组合 5 关静态 AST 检查 + 第 6 关沙箱试加载热注册完整体检报告。"""
    checks = list(audit.get("checks") or [])
    checks.append({
        "key": "sandbox_load",
        "title_cn": "隔离沙箱试加载与策略库热注册",
        "title_en": "Isolated Sandbox Load & Hot Register",
        "status": sandbox_status,
        "detail": sandbox_detail,
        "violations": list(sandbox_violations or []),
    })
    passed_count = sum(1 for c in checks if c.get("status") == "passed")
    return {
        "checks": checks,
        "passed_count": passed_count,
        "total_count": len(checks),
        "line_count": int(audit.get("line_count") or 0),
        "byte_size": int(audit.get("byte_size") or 0),
        "sha256": str(audit.get("sha256") or ""),
        "imports_used": list(audit.get("imports_used") or []),
        "elapsed_ms": max(1, int(elapsed_ms)),
    }


def save_custom_strategy(
    filename: str,
    code: str,
    registry_dict: dict[str, Any],
    *,
    user_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """AST 审校通过后写入 `runtime/user_strategies/` 并热重载，返回完整 6 关安检报告。"""
    t0 = time.perf_counter()
    clean_name = sanitize_strategy_filename(filename)
    audit = audit_custom_strategy_source(code)
    if not audit["ok"]:
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return 400, {
            "ok": False,
            "file": clean_name,
            "error": "自定义策略未通过 AST 安全与防未来函数安检，已拒绝导入。",
            "violations": audit["violations"],
            "audit_report": _build_full_audit_report(
                audit,
                sandbox_status="skipped",
                sandbox_detail="静态安检未通过，已阻断沙箱执行",
                elapsed_ms=elapsed_ms,
            ),
        }

    target_dir = Path(user_dir) if user_dir is not None else default_user_strategies_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    dest = target_dir / clean_name

    # 先在临时副本中试跑加载，确保模块顶层不会抛运行期异常
    with _LOCK:
        tmp = dest.with_suffix(".py.tmp")
        tmp.write_text(code, encoding="utf-8")
        try:
            builtin_ids = frozenset(k for k in registry_dict.keys() if k not in _CUSTOM_IDS)
            spec, meta_ok, meta_err = _load_one_custom_file(tmp, builtin_ids=builtin_ids)
            if spec is None or meta_ok is None:
                tmp.unlink(missing_ok=True)
                elapsed_ms = int((time.perf_counter() - t0) * 1000)
                err_vs = (meta_err or {}).get("violations") or []
                err_msg = err_vs[0].get("message") if err_vs else "沙箱初始化失败"
                return 400, {
                    "ok": False,
                    "file": clean_name,
                    "error": "自定义策略初始化校验失败，请修正后重试。",
                    "violations": err_vs,
                    "audit_report": _build_full_audit_report(
                        audit,
                        sandbox_status="failed",
                        sandbox_detail=str(err_msg),
                        sandbox_violations=err_vs,
                        elapsed_ms=elapsed_ms,
                    ),
                }
            tmp.replace(dest)
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            return 400, {
                "ok": False,
                "file": clean_name,
                "error": f"保存策略失败：{exc}",
                "violations": [],
                "audit_report": _build_full_audit_report(
                    audit,
                    sandbox_status="failed",
                    sandbox_detail=f"保存策略异常：{exc}",
                    elapsed_ms=elapsed_ms,
                ),
            }

        snap = reload_custom_strategies(registry_dict, user_dir=target_dir)
        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        return 200, {
            "ok": True,
            "file": clean_name,
            "strategy": next((row for row in snap["loaded"] if row["file"] == clean_name), None),
            "custom": snap,
            "audit_report": _build_full_audit_report(
                audit,
                sandbox_status="passed",
                sandbox_detail=f"已在受限沙箱初始化成功并热注册为 `{meta_ok.get('id')}`（默认模拟盘准入）",
                elapsed_ms=elapsed_ms,
            ),
        }


def read_custom_strategy_source(
    identifier: str,
    registry_dict: dict[str, Any],
    *,
    user_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """安全读取指定自定义 `.py` 策略（含已加载或被拦截文件）源码、元数据与实时 6 关体检报告。"""
    raw_id = str(identifier or "").strip()
    if not raw_id:
        return 400, {"ok": False, "error": "缺少策略 ID 或文件名参数"}

    target_dir = (Path(user_dir) if user_dir is not None else default_user_strategies_dir()).resolve()
    with _LOCK:
        matched_meta: dict[str, Any] | None = None
        matched_rejected: dict[str, Any] | None = None
        fname = ""

        spec = registry_dict.get(raw_id)
        if spec is not None and getattr(spec, "is_custom", False):
            fname = str(getattr(spec, "source_file", "") or "")
            for item in _LAST_LOADED_META:
                if item.get("id") == raw_id or (fname and item.get("file") == fname):
                    matched_meta = dict(item)
                    break
        else:
            for item in _LAST_LOADED_META:
                if item.get("id") == raw_id or item.get("file") == raw_id:
                    matched_meta = dict(item)
                    fname = str(item.get("file") or "")
                    break
            if not fname:
                for rej in _LAST_REJECTED_META:
                    if rej.get("file") == raw_id:
                        matched_rejected = dict(rej)
                        fname = str(rej.get("file") or "")
                        break
            if not fname:
                if "/" in raw_id or "\\" in raw_id or ".." in raw_id:
                    return 400, {"ok": False, "error": "非法策略文件路径"}
                fname = sanitize_strategy_filename(raw_id)

        if not fname or "/" in fname or "\\" in fname or ".." in fname:
            return 400, {"ok": False, "error": "非法策略文件名"}
        candidate = (target_dir / Path(fname).name).resolve()
        if candidate.parent != target_dir or not candidate.is_file():
            return 404, {"ok": False, "error": f"未找到自定义策略文件：{raw_id}"}

        try:
            code = candidate.read_text(encoding="utf-8", errors="replace")
            st = candidate.stat()
        except Exception as exc:
            return 500, {"ok": False, "error": f"读取策略源码失败：{exc}"}

        audit = audit_custom_strategy_source(code)
        if matched_meta is not None:
            sandbox_status = "passed"
            sandbox_detail = f"已热注册到策略库（ID: {matched_meta.get('id')}），默认受模拟盘与 6 层硬风控约束"
            sandbox_vs: list[dict[str, Any]] = []
        elif matched_rejected is not None:
            sandbox_vs = list(matched_rejected.get("violations") or [])
            sandbox_status = "failed"
            sandbox_detail = sandbox_vs[0].get("message") if sandbox_vs else "策略加载阶段未通过校验"
        else:
            sandbox_status = "passed" if audit["ok"] else "skipped"
            sandbox_detail = "静态安检通过，可点击重新扫描目录热加载" if audit["ok"] else "静态安检未通过"
            sandbox_vs = []

        return 200, {
            "ok": True,
            "file": candidate.name,
            "path": str(candidate),
            "code": code,
            "status": "loaded" if matched_meta is not None else ("rejected" if matched_rejected is not None else ("ready" if audit["ok"] else "rejected")),
            "strategy": matched_meta,
            "rejected": matched_rejected,
            "updated_utc": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(timespec="seconds"),
            "audit_report": _build_full_audit_report(
                audit,
                sandbox_status=sandbox_status,
                sandbox_detail=sandbox_detail,
                sandbox_violations=sandbox_vs,
                elapsed_ms=1,
            ),
        }


def delete_custom_strategy(
    strategy_id: str,
    registry_dict: dict[str, Any],
    *,
    user_dir: Path | None = None,
    expected: dict | None = None,
) -> tuple[int, dict[str, Any]]:
    """安全删除自定义策略文件并从注册表热卸载（绝不触碰内置策略）。"""
    sid = str(strategy_id or "").strip()
    target_dir = Path(user_dir) if user_dir is not None else default_user_strategies_dir()
    with _LOCK:
        spec = registry_dict.get(sid)
        conflict = 409, {"ok": False, "error": "策略文件已变化，请刷新列表后重试"}
        if expected is not None:
            if (not isinstance(expected, dict) or set(expected) != {"file", "revision"}
                    or not all(isinstance(v, str) and v.strip() for v in expected.values())):
                return 400, {"ok": False, "error": "删除条件必须包含文件名和版本"}
            matches = [row for row in _LAST_LOADED_META if row["id"] == sid]
            if (not getattr(spec, "is_custom", False) or spec.source_file != expected["file"]
                    or len(matches) != 1 or any(matches[0][k] != v for k, v in expected.items())):
                return conflict
        if spec is None or not getattr(spec, "is_custom", False):
            return 404, {"ok": False, "error": f"未找到可删除的自定义策略：{sid}"}
        fname = str(getattr(spec, "source_file", "") or "")
        if not fname:
            return 400, {"ok": False, "error": "策略缺少源文件名元数据"}
        candidate = target_dir / Path(fname).name
        if candidate.is_symlink() or candidate.resolve().parent != target_dir.resolve():
            if expected is not None:
                return conflict
            return 400, {"ok": False, "error": "非法文件路径"}
        if expected is not None:
            # 外部编辑器不受进程锁约束。先原子改名，再核对实际取得的对象，绝不直接删除原路径。
            claimed = target_dir / f".strategy-{os.urandom(16).hex()}.pending"
            try:
                reviewed, revision, before = _read_strategy_version(candidate)
                if not before.st_ino or revision != expected["revision"] or os.path.lexists(claimed):
                    return conflict
                candidate.rename(claimed)
            except OSError:
                return conflict
            try:
                actual, _, after = _read_strategy_version(claimed)
                # 改名可能改变元数据更新时间，核对文件身份、修改时间与完整字节。
                if (not os.path.samestat(before, after) or before.st_mtime_ns != after.st_mtime_ns
                        or reviewed != actual):
                    raise OSError("策略已变化")
                # 已打开的写句柄可能随改名继续指向旧对象。按已审核长度回读，不能仅比较时间戳。
                with claimed.open("rb") as handle:
                    current = os.fstat(handle.fileno())
                    if (not os.path.samestat(after, current) or current.st_nlink != 1
                            or handle.read(len(reviewed) + 1) != reviewed):
                        raise OSError("策略已变化")
                if os.path.lexists(candidate):
                    raise OSError("原文件名已被占用")
                claimed.unlink()
            except OSError:
                try:
                    # 恢复时不得覆盖另一份新文件。其他平台的重命名允许覆盖，需用排他建链。
                    if os.name == "nt":
                        claimed.rename(candidate)
                    else:
                        os.link(claimed, candidate, follow_symlinks=False)
                        claimed.unlink()
                except OSError:
                    return 409, {"ok": False, "recovery_required": True,
                                 "error": "未能安全还原策略，已保留暂存件，请核对策略目录中的 .pending 文件"}
                return conflict
        elif candidate.exists():
            try:
                info = candidate.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return 400, {"ok": False, "error": "策略必须是未链接的普通文件"}
                candidate.unlink()
            except OSError:
                return conflict
        snap = reload_custom_strategies(registry_dict, user_dir=target_dir)
        return 200, {"ok": True, "deleted": sid, "file": fname, "custom": snap}


def render_custom_strategy_template() -> str:
    """生成开箱即可通过 AST 安检的标准第三方 `.py` 策略模板。"""
    return '''"""PrismQuant 自定义 / 第三方策略标准模板 (Custom Strategy Plugin)

放置方式：
  1. 在 Web 控制台「设置 → 策略库与标的池 → 自定义 / 第三方策略」直接上传此 .py 文件；
  2. 或放入 runtime/user_strategies/ 目录后点击「重新扫描目录」热加载；
  3. 或在 CLI 操作台执行：strategy import ./my_custom_strategy.py

安全与合规约束（导入时自动执行 AST 双重安检）：
  - 仅允许导入纯数学与量化计算库（math / statistics / numpy / pandas / scipy 等）；
  - 禁止系统/网络/文件 I/O 调用与未来函数（.shift(-k) / .bfill()）；
  - 新导入策略默认模拟盘准入，实盘受六层硬风控与资金上限强制兜底。
"""

import math

STRATEGY_META = {
    "id": "custom_vol_momentum_demo",
    "name": "自定义波动率倒数动量模板 (Demo)",
    "summary": "20日趋势动量过滤 + 波动率倒数加权（纯数学、零未来函数示例模板）",
    "symbols": ["SPY", "QQQ", "GLD", "TLT", "NVDA"],
    "defensive_symbol": "SHY",
    "max_positions": 3,
    "max_position_pct": 0.45,
    "intraday_stop_loss_pct": 0.08,
    "history_days": 90,
    "asset_kind": "single_stock",
    "default_params": {
        "lookback": 20,
        "top_k": 3,
    },
}


def compute_target_weights(bars: dict, held: list[str], params: dict | None = None) -> dict[str, float]:
    """根据历史行情 bars（严禁偷看未来）返回目标仓位权重字典 {symbol: weight}。

    参数说明：
      bars: { "SPY": [{"close": 510.2, ...}, ...], ... } 按时间正序排列的历史 K 线
      held: 当前已持仓标的列表，例如 ["SPY", "QQQ"]
      params: STRATEGY_META["default_params"] 中的参数字典
    返回：
      目标权重字典，所有正权重之和会自动归一化至 <= 1.0；空字典表示空仓观望。
    """
    cfg = params or {}
    lookback = max(5, int(cfg.get("lookback", 20)))
    top_k = max(1, int(cfg.get("top_k", 3)))

    scores: list[tuple[float, str, float]] = []
    for sym, series in (bars or {}).items():
        if not series or len(series) < lookback + 1:
            continue
        closes = [float(b.get("close", 0.0)) for b in series[-(lookback + 1):] if b.get("close")]
        if len(closes) < lookback + 1 or closes[0] <= 0:
            continue
        mom = (closes[-1] / closes[0]) - 1.0
        if mom <= 0:
            continue
        rets = [(closes[i] / closes[i - 1]) - 1.0 for i in range(1, len(closes)) if closes[i - 1] > 0]
        if not rets:
            continue
        mean_r = sum(rets) / len(rets)
        var = sum((r - mean_r) ** 2 for r in rets) / max(1, len(rets) - 1)
        vol = math.sqrt(max(var, 1e-8))
        inv_vol = 1.0 / max(vol, 0.005)
        scores.append((mom * inv_vol, str(sym).upper(), inv_vol))

    if not scores:
        return {"SHY": 1.0}

    scores.sort(key=lambda item: item[0], reverse=True)
    picked = scores[:top_k]
    total_inv_vol = sum(item[2] for item in picked) or 1.0
    return {sym: round(inv_v / total_inv_vol, 4) for _sc, sym, inv_v in picked}
'''
