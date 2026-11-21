"""Date ceiling for loaders.

The default ceiling is 2024-12-31. A file that contains a later date is an
error. Loaders do not drop those rows and continue. Paths under holdout/ are
not a default source.
"""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path

from .paths import ROOT

SAMPLE_END = date(2024, 12, 31)
_CHECKED: set[tuple[str, str, str]] = set()


class OutOfRange(Exception):
    """The input contains a date after the loader ceiling. Callers must not catch this and continue."""


def reject_holdout(path: Path) -> None:
    """Refuse a path inside the sealed holdout directory."""
    holdout = (ROOT / "holdout").resolve()
    resolved = Path(path).resolve()
    if resolved == holdout or holdout in resolved.parents:
        raise OutOfRange(f"loader cannot open holdout: {resolved}")


def require_on_or_before(observed, max_date: date | None = None, label: str = "input") -> None:
    if observed is None:
        return
    if hasattr(observed, "date") and not isinstance(observed, date):
        observed = observed.date()
    limit = SAMPLE_END if max_date is None else max_date
    if observed > limit:
        raise OutOfRange(f"{label} contains {observed.isoformat()} after {limit.isoformat()}")


def _limit(max_date: date | None) -> date:
    return SAMPLE_END if max_date is None else max_date


def _remember(path: Path, limit: date, label: str) -> bool:
    key = (str(Path(path).resolve()), limit.isoformat(), label)
    if key in _CHECKED:
        return True
    _CHECKED.add(key)
    return False


def ensure_parquet_max(path: Path, column: str = "date", max_date: date | None = None) -> None:
    """Raise when a parquet date column extends past the ceiling."""
    import duckdb

    limit = _limit(max_date)
    reject_holdout(path)
    key = (str(Path(path).resolve()), limit.isoformat(), column)
    if key in _CHECKED:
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
    _CHECKED.add(key)


def ensure_glob_max(glob: str, column: str = "date", max_date: date | None = None) -> None:
    """Raise when any file matched by a parquet glob extends past the ceiling."""
    import duckdb

    limit = _limit(max_date)
    if "holdout" in glob.replace("\\", "/").lower():
        raise OutOfRange(f"loader cannot open holdout: {glob}")
    key = (glob, limit.isoformat(), column)
    if key in _CHECKED:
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
    _CHECKED.add(key)


def ensure_csv_dates(path: Path, columns: tuple[str, ...], max_date: date | None = None) -> None:
    """Raise when a named CSV column contains a date past the ceiling."""
    limit = _limit(max_date)
    reject_holdout(path)
    label = ",".join(columns)
    key = (str(Path(path).resolve()), limit.isoformat(), label)
    if key in _CHECKED:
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


def ensure_price_dataset(data_dir: Path, max_date: date | None = None) -> None:
    """Check the price file, the no-trade list, and the event tables together."""
    ensure_parquet_max(data_dir / "prices.parquet", "date", max_date)
    ensure_csv_dates(data_dir / "no_trade_days.csv", ("date",), max_date)
    ensure_csv_dates(
        data_dir / "exit_gaps.csv",
        ("removed", "last_member_day", "last_trade", "next_trade"),
        max_date,
    )
    ensure_csv_dates(data_dir / "recycled_tickers.csv", ("left",), max_date)
