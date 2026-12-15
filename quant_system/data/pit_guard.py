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
        return
    obs_date = _normalize_date(observed)
    limit = SAMPLE_END if max_date is None else _normalize_date(max_date)
    if obs_date > limit:
        raise OutOfRange(f"{label} contains {obs_date.isoformat()} after {limit.isoformat()}")


def _limit(max_date: date | None) -> date:
    return SAMPLE_END if max_date is None else _normalize_date(max_date)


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
    import duckdb

    limit = _limit(max_date)
    resolved = Path(path).resolve()
    reject_holdout(resolved)
    ident = _file_identity(resolved)
    key = ("parquet", str(resolved), limit.isoformat(), column, ident) if ident is not None else None
    if key is not None and key in _CHECKED:
        return
    connection = duckdb.connect()
    try:
        observed = connection.execute(
            f'SELECT max(CAST("{column}" AS DATE)) FROM read_parquet(?)',
            [str(path)],
        ).fetchone()[0]
    finally:
        connection.close()
    require_on_or_before(observed, limit, f"{Path(path).name}.{column}")
    if key is not None:
        _CHECKED.add(key)


def ensure_glob_max(glob: str, column: str = "date", max_date: date | None = None) -> None:
    """Raise when any file matched by a parquet glob extends past the ceiling."""
    import duckdb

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
    connection = duckdb.connect()
    try:
        observed = connection.execute(
            f'SELECT max(CAST("{column}" AS DATE)) FROM read_parquet(?)',
            [glob],
        ).fetchone()[0]
    finally:
        connection.close()
    require_on_or_before(observed, limit, f"{glob}.{column}")
    if key is not None:
        _CHECKED.add(key)


def ensure_csv_dates(path: Path, columns: tuple[str, ...], max_date: date | None = None) -> None:
    """Raise when a named CSV column contains a date past the ceiling."""
    limit = _limit(max_date)
    resolved = Path(path).resolve()
    reject_holdout(resolved)
    label = ",".join(columns)
    ident = _file_identity(resolved)
    key = ("csv", str(resolved), limit.isoformat(), label, ident) if ident is not None else None
    if key is not None and key in _CHECKED:
        return
    latest = None
    with Path(path).open(encoding="utf-8", newline="") as handle:
        for row in csv.DictReader(handle):
            for column in columns:
                text = str(row.get(column) or "")[:10]
                if len(text) != 10 or text[4] != "-" or text[7] != "-":
                    continue
                try:
                    day = date.fromisoformat(text)
                except ValueError:
                    continue
                if latest is None or day > latest:
                    latest = day
    require_on_or_before(latest, limit, Path(path).name)
    if key is not None:
        _CHECKED.add(key)


def assert_payload_dates(payload: dict, max_date: date | None = None) -> None:
    """Raise when a companyfacts payload still has an end or filed date past the ceiling."""
    limit = _limit(max_date)
    limit_text = limit.isoformat()
    for taxonomy in (payload.get("facts") or {}).values():
        if not isinstance(taxonomy, dict):
            continue
        for body in taxonomy.values():
            if not isinstance(body, dict):
                continue
            for rows in (body.get("units") or {}).values():
                if not isinstance(rows, list):
                    continue
                for raw in rows:
                    if not isinstance(raw, dict):
                        continue
                    for field in ("end", "filed"):
                        text = str(raw.get(field) or "")[:10]
                        if len(text) == 10 and text > limit_text:
                            raise OutOfRange(
                                f"companyfacts {field} contains {text} after {limit_text}"
                            )
