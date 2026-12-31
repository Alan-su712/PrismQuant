"""Date ceiling (Point-in-Time) guard for historical datasets.

The default ceiling is 2024-12-31. A file that contains a later date raises
OutOfRange. Loaders do not drop out-of-range rows and continue. Paths under
holdout/ are never opened by default loaders.
"""

from __future__ import annotations

import csv
import glob as glob_mod
import hashlib
from datetime import date, datetime
from pathlib import Path
from typing import Any

from quant_system.paths import ROOT

SAMPLE_END = date(2024, 12, 31)
_CHECKED: set[tuple] = set()


class OutOfRange(Exception):
    """The input contains a date after the loader ceiling. Callers must not catch this and continue."""


def reject_holdout(path: Path) -> None:
    """Refuse a path inside the sealed holdout directory."""
    holdout = (ROOT / "holdout").resolve()
    resolved = Path(path).resolve()
    if resolved == holdout or holdout in resolved.parents:
        raise OutOfRange(f"loader cannot open holdout: {resolved}")


def _normalize_date(value: Any) -> date:
    """将 datetime / pd.Timestamp / date / 带 .date() 方法的对象统一归一化为 datetime.date。"""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if hasattr(value, "date") and callable(value.date):
        return value.date()
    return value


def require_on_or_before(observed, max_date: date | None = None, label: str = "input") -> None:
    if observed is None:
        raise OutOfRange(f"{label} 没有可验证的日期")
    obs_date = _normalize_date(observed)
    limit = _limit(max_date)
    if obs_date > limit:
        raise OutOfRange(f"{label} contains {obs_date.isoformat()} after {limit.isoformat()}")


def _limit(max_date: date | None) -> date:
    return SAMPLE_END if max_date is None else min(SAMPLE_END, _normalize_date(max_date))


def _read_date(value: Any, label: str) -> date:
    """日期缺失或无法解析时，不能证明记录属于开发期。"""
    text = str(value or "").strip()
    try:
        return datetime.fromisoformat(text).date()
    except ValueError:
        raise OutOfRange(f"{label} 缺少有效日期") from None


def _check_parquet(paths: list[str], column: str, limit: date) -> None:
    import duckdb

    name = column.replace('"', '""')
    with duckdb.connect() as connection:
        latest, missing = connection.execute(
            f'SELECT max(d), count(*) - count(d) FROM (SELECT TRY_CAST("{name}" AS DATE) AS d FROM read_parquet(?))',
            [paths],
        ).fetchone()
    if missing:
        raise OutOfRange(f"{column} 存在缺失或无效日期")
    require_on_or_before(latest, limit, column)


def _file_identity(path: Path) -> tuple[int, int, int, str] | None:
    """获取文件实时全量身份指纹（mtime_ns + size + ino + 全文流式 SHA-256），防中间覆写与 mtime 伪造绕过。"""
    try:
        st = path.stat()
        h = hashlib.sha256()
        with path.open("rb") as fh:
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                h.update(chunk)
        return (int(st.st_mtime_ns), int(st.st_size), int(getattr(st, "st_ino", 0)), h.hexdigest()[:24])
    except OSError:
        return None


def ensure_parquet_max(path: Path, column: str = "date", max_date: date | None = None) -> None:
    """Raise when a parquet date column extends past the ceiling."""
    limit = _limit(max_date)
    resolved = Path(path).resolve()
    reject_holdout(resolved)
    ident = _file_identity(resolved)
    key = ("parquet", str(resolved), limit.isoformat(), column, ident) if ident is not None else None
    if key is not None and key in _CHECKED:
        return
    _check_parquet([str(resolved)], column, limit)
    if key is not None:
        _CHECKED.add(key)


def ensure_glob_max(glob: str, column: str = "date", max_date: date | None = None) -> None:
    """Raise when any file matched by a parquet glob extends past the ceiling."""
    limit = _limit(max_date)
    if "holdout" in glob.replace("\\", "/").lower():
        raise OutOfRange(f"loader cannot open holdout: {glob}")

    matched_paths = sorted(Path(p).resolve() for p in glob_mod.glob(glob, recursive=True))
    file_sigs: list[tuple[str, tuple[int, int, int, str]]] = []
    cacheable = bool(matched_paths)
    for mp in matched_paths:
        reject_holdout(mp)
        ident = _file_identity(mp)
        if ident is None:
            cacheable = False
        else:
            file_sigs.append((str(mp), ident))

    key = ("glob", glob, limit.isoformat(), column, tuple(file_sigs)) if cacheable else None
    if key is not None and key in _CHECKED:
        return
    if not matched_paths:
        raise OutOfRange("没有可验证的历史数据文件")
    _check_parquet([str(path) for path in matched_paths], column, limit)
    if key is not None:
        _CHECKED.add(key)


def ensure_csv_dates(path: Path, columns: tuple[str, ...], max_date: date | None = None) -> None:
    """Raise when a named CSV column contains a date past the ceiling."""
    limit = _limit(max_date)
    resolved = Path(path).resolve()
    reject_holdout(resolved)
    ident = _file_identity(resolved)
    key = ("csv", str(resolved), limit.isoformat(), tuple(columns), ident) if ident is not None else None
    if key is not None and key in _CHECKED:
        return
    latest = None
    with resolved.open(encoding="utf-8-sig", newline="") as handle:
        rows = csv.DictReader(handle)
        if not columns or any((rows.fieldnames or []).count(col) != 1 for col in columns):
            raise OutOfRange("日期列缺失或重复")
        for row in rows:
            if None in row or None in row.values():
                raise OutOfRange("数据列数与表头不符")
            for column in columns:
                day = _read_date(row.get(column), column)
                if latest is None or day > latest:
                    latest = day
    require_on_or_before(latest, limit, Path(path).name)
    if key is not None:
        _CHECKED.add(key)


def assert_payload_dates(payload: dict, max_date: date | None = None) -> None:
    """Raise when a companyfacts payload still has an end or filed date past the ceiling."""
    limit = _limit(max_date)
    for taxonomy in (payload.get("facts") or {}).values():
        if not isinstance(taxonomy, dict):
            continue
        for body in taxonomy.values():
            if not isinstance(body, dict):
                continue
            for rows in (body.get("units") or {}).values():
                if not isinstance(rows, list):
                    raise OutOfRange("财报记录集合格式无效")
                for raw in rows:
                    if not isinstance(raw, dict):
                        raise OutOfRange("财报记录格式无效")
                    for field in ("end", "filed"):
                        require_on_or_before(_read_date(raw.get(field), field), limit, field)
