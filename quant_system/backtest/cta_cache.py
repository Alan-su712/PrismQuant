"""CTA 回测结果缓存（确定性输入 → 快速复用；默认仅 CLI 开启，程序化调用需显式 use_cache=True）。

设计原则：
1. 只缓存"输入完全确定"的回测结果：市场池、周期、深度、方向、轻量模式、引擎代码指纹、DuckDB 富数据仓指纹；
2. 缓存未命中/损坏/被禁用时静默重算，绝不影响回测正确性；
3. 缓存目录默认在运行时 BACKTEST_DIR/cta_cache，可用 PRISMQUANT_BACKTEST_CACHE_DIR 覆盖；
4. 环境变量 PRISMQUANT_BACKTEST_CACHE=0/false/off/no 可整体禁用（CI 与调试场景）。
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from quant_system.paths import BACKTEST_DIR
from quant_system.research_os.data_warehouse import DEFAULT_WAREHOUSE_PATH

CACHE_SCHEMA = 1
CACHE_ENV = "PRISMQUANT_BACKTEST_CACHE"
CACHE_DIR_ENV = "PRISMQUANT_BACKTEST_CACHE_DIR"
ENGINE_VERSION = "pure_math_cta_alphax_v2"

# 这些文件的修改都会改变回测数值，必须纳入缓存指纹
_CODE_FILES: tuple[str, ...] = (
    "research_os/cta_engine.py",
    "research_os/cross_sectional.py",
    "research_os/data_warehouse.py",
    "research_os/hmm_regime.py",
    "research_os/orderflow_features.py",
    "research_os/service.py",
    "research_os/two_stage_sim.py",
    "backtest/runner.py",
    "backtest/cta_cache.py",
)

_DISABLED_VALUES = {"0", "false", "off", "no"}


def cache_enabled_from_env() -> bool:
    """环境变量是否允许缓存（默认允许）。"""
    raw = os.environ.get(CACHE_ENV, "1").strip().lower()
    return raw not in _DISABLED_VALUES


def _package_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def _file_fingerprint(path: Path) -> str:
    try:
        stat = path.stat()
    except OSError:
        return "missing"
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def code_fingerprint() -> str:
    """回测相关源码文件的大小+mtime 指纹（任何逻辑改动都会使缓存失效）。"""
    digest = hashlib.sha256()
    base = _package_dir()
    for rel in _CODE_FILES:
        digest.update(rel.encode("utf-8"))
        digest.update(b":")
        digest.update(_file_fingerprint(base / rel).encode("utf-8"))
        digest.update(b";")
    return digest.hexdigest()


def warehouse_fingerprint(warehouse_path: Path = DEFAULT_WAREHOUSE_PATH) -> str:
    """富数据仓指纹：主库路径 + 大小/mtime + 同级 DuckDB WAL 文件指纹（防未 checkpoint 命中旧缓存）。"""
    path = Path(warehouse_path)
    if not path.is_file():
        return "missing"
    wal_path = Path(f"{path}.wal")
    wal_fp = _file_fingerprint(wal_path) if wal_path.is_file() else "no-wal"
    return f"{path}:{_file_fingerprint(path)}|wal:{wal_fp}"


def build_cache_key(
    *,
    market: str,
    interval: str,
    limit: int,
    allow_short: bool,
    fast: bool = False,
    warehouse_path: Path = DEFAULT_WAREHOUSE_PATH,
) -> str:
    """构造确定性缓存键（相同输入 + 相同代码/数据 → 相同结果）。"""
    payload = {
        "schema": CACHE_SCHEMA,
        "engine_version": ENGINE_VERSION,
        "market": str(market).lower(),
        "interval": str(interval).lower(),
        "limit": int(limit),
        "allow_short": bool(allow_short),
        "fast": bool(fast),
        "code": code_fingerprint(),
        "warehouse": warehouse_fingerprint(warehouse_path),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def default_cache_dir() -> Path:
    override = os.environ.get(CACHE_DIR_ENV, "").strip()
    if override:
        return Path(override)
    return Path(BACKTEST_DIR) / "cta_cache"


def cache_file(key: str, cache_dir: Path | None = None) -> Path:
    return Path(cache_dir or default_cache_dir()) / f"{key}.json"


def load_cached_result(key: str, *, cache_dir: Path | None = None) -> tuple[dict[str, Any], str] | None:
    """读取缓存；未命中/损坏/schema 不符时返回 None（不抛异常）。"""
    if not key:
        return None
    path = cache_file(key, cache_dir)
    if not path.is_file():
        return None
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    if record.get("schema") != CACHE_SCHEMA or record.get("key") != key:
        return None
    result = record.get("result")
    if not isinstance(result, dict):
        return None
    created = str(record.get("created_utc") or "")
    return result, created


def store_cached_result(
    key: str,
    result: dict[str, Any],
    *,
    cache_dir: Path | None = None,
) -> Path | None:
    """原子写入缓存文件；失败返回 None（缓存是尽力优化，绝不影响回测主流程）。"""
    if not key or not isinstance(result, dict):
        return None
    path = cache_file(key, cache_dir)
    record = {
        "schema": CACHE_SCHEMA,
        "key": key,
        "created_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "result": result,
    }
    tmp_name: str | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=f".{key[:12]}-", suffix=".tmp", dir=str(path.parent))
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(record, fh, ensure_ascii=False)
        os.replace(tmp_name, path)
    except OSError:
        return None
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return path


def clear_cache(cache_dir: Path | None = None) -> int:
    """删除缓存目录下所有 .json 缓存文件，返回删除数量。"""
    target = Path(cache_dir or default_cache_dir())
    if not target.is_dir():
        return 0
    removed = 0
    for path in target.glob("*.json"):
        try:
            path.unlink()
            removed += 1
        except OSError:
            continue
    return removed
