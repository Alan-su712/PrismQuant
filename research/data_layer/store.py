"""Cached local reads. v1 uses the pre-2025 extract when that file exists."""

from __future__ import annotations

import json
import sys
import zipfile
from datetime import date
from functools import lru_cache

from .guard import (
    SAMPLE_END,
    OutOfRange,
    assert_payload_dates,
    ensure_glob_max,
    ensure_parquet_max,
    reject_holdout,
)
from .paths import DATA_DIR, DERIVED_READY, FINSABER_GLOB, ROOT, companyfacts_path
from .prices import load_split_suffix, normalize_symbol
from .shares import legacy_share_rows, v1_share_rows

sys.path.append(str(ROOT / ".runtime" / "audit-venv" / "Lib" / "site-packages"))

CUTOFF = date(2024, 12, 31)


def _cik_text(value) -> str:
    text = str(value).strip()
    if text.endswith(".0"):
        text = text[:-2]
    return text.zfill(10)


class Store:
    def __init__(self, version: str) -> None:
        self.version = version
        self.path = companyfacts_path(version)
        self._archive = None
        self._names = None
        self._payloads: dict[str, dict] = {}
        self._share_rows: dict[str, tuple[list[dict], str | None]] = {}
        self._bounds: dict[str, tuple] = {}
        self._suffix = None

    def archive(self):
        if self._archive is None:
            reject_holdout(self.path)
            self._archive = zipfile.ZipFile(self.path)
            self._names = {name.split("/")[-1].split(".")[0].upper(): name for name in self._archive.namelist()}
        return self._archive

    def payload(self, cik: str) -> dict | None:
        cik = _cik_text(cik)
        if cik in self._payloads:
            return self._payloads[cik] or None
        self.archive()
        member = self._names.get(f"CIK{cik}")
        if member is None:
            self._payloads[cik] = {}
            return None
        try:
            payload = json.loads(self.archive().read(member))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._payloads[cik] = {}
            return None
        assert_payload_dates(payload, SAMPLE_END)
        self._payloads[cik] = payload
        return payload

    def share_rows(self, cik: str) -> tuple[list[dict], str | None]:
        cik = _cik_text(cik)
        if cik not in self._share_rows:
            payload = self.payload(cik) or {}
            if self.version == "legacy":
                self._share_rows[cik] = legacy_share_rows(payload)
            else:
                self._share_rows[cik] = v1_share_rows(payload)
        return self._share_rows[cik]

    def filing_bounds(self, cik: str) -> tuple[date | None, date | None]:
        """Earliest and latest filed date at or before the sample end. No values."""
        cik = _cik_text(cik)
        if cik in self._bounds:
            return self._bounds[cik]
        payload = self.payload(cik) or {}
        first = last = None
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
                        filed = str(raw.get("filed") or "")
                        end = str(raw.get("end") or "")
                        if filed > "2024-12-31" or (end and end > "2024-12-31"):
                            raise OutOfRange(
                                f"companyfacts contains {filed or end} after 2024-12-31"
                            )
                        if not filed:
                            continue
                        current = date.fromisoformat(filed)
                        first = current if first is None or current < first else first
                        last = current if last is None or current > last else last
        self._bounds[cik] = (first, last)
        return first, last

    def entity_name(self, cik: str) -> str:
        payload = self.payload(cik) or {}
        return str(payload.get("entityName") or "")

    def suffix(self) -> dict:
        if self._suffix is None:
            self._suffix = load_split_suffix()
        return self._suffix

    def close(self) -> None:
        if self._archive is not None:
            self._archive.close()
            self._archive = None


def query_rows(sql: str, params: list):
    import duckdb

    connection = duckdb.connect()
    frame = connection.execute(sql, params).df()
    connection.close()
    return frame


def vendor_cik_on(symbol: str, day: date, max_date: date | None = None) -> str | None:
    limit = SAMPLE_END if max_date is None else max_date
    if day > limit:
        raise ValueError(f"vendor map does not read dates after {limit.isoformat()}")
    ensure_glob_max(FINSABER_GLOB, "date", limit)
    frame = query_rows(
        """
        SELECT lpad(regexp_replace(CAST(cik AS VARCHAR), '\\.0$', ''), 10, '0') AS cik
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) = ?
          AND upper(replace(replace(CAST(symbol AS VARCHAR), '.', '-'), '/', '-')) = ?
          AND cik IS NOT NULL
        GROUP BY 1
        """,
        [FINSABER_GLOB, day, normalize_symbol(symbol)],
    )
    if frame.empty or frame["cik"].nunique() != 1:
        return None
    return _cik_text(frame["cik"].iloc[0])


def siblings_on(vendor_cik: str, day: date, max_date: date | None = None) -> list[str]:
    limit = SAMPLE_END if max_date is None else max_date
    if day > limit:
        raise ValueError(f"sibling map does not read dates after {limit.isoformat()}")
    ensure_glob_max(FINSABER_GLOB, "date", limit)
    frame = query_rows(
        """
        SELECT DISTINCT upper(replace(replace(CAST(symbol AS VARCHAR), '.', '-'), '/', '-')) AS symbol
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) = ?
          AND lpad(regexp_replace(CAST(cik AS VARCHAR), '\\.0$', ''), 10, '0') = ?
        ORDER BY 1
        """,
        [FINSABER_GLOB, day, _cik_text(vendor_cik)],
    )
    return [str(value) for value in frame["symbol"].tolist()] if not frame.empty else []


def quotes_on(symbols: list[str], day: date, max_date: date | None = None) -> dict[str, float]:
    """Finsaber closes. Used only to see whether two symbols are the same series."""
    limit = SAMPLE_END if max_date is None else max_date
    if day > limit:
        raise ValueError(f"quote request {day.isoformat()} is after {limit.isoformat()}")
    if not symbols:
        return {}
    ensure_glob_max(FINSABER_GLOB, "date", limit)
    frame = query_rows(
        """
        SELECT upper(replace(replace(CAST(symbol AS VARCHAR), '.', '-'), '/', '-')) AS symbol,
               median(CAST(close AS DOUBLE)) AS close
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) = ?
          AND close > 0
          AND upper(replace(replace(CAST(symbol AS VARCHAR), '.', '-'), '/', '-')) IN (SELECT * FROM unnest(?))
        GROUP BY 1
        """,
        [FINSABER_GLOB, day, [normalize_symbol(symbol) for symbol in symbols]],
    )
    if frame.empty:
        return {}
    return {str(row.symbol): float(row.close) for row in frame.itertuples(index=False)}


def closes_on(symbols: list[str], day: date, max_date: date | None = None) -> dict[str, float]:
    limit = SAMPLE_END if max_date is None else max_date
    if day > limit:
        raise ValueError(f"close request {day.isoformat()} is after {limit.isoformat()}")
    if not symbols:
        return {}
    ensure_parquet_max(DATA_DIR / "prices.parquet", "date", limit)
    frame = query_rows(
        """
        SELECT upper(replace(replace(ticker, '.', '-'), '/', '-')) AS ticker,
               median(CAST(close AS DOUBLE)) AS close
        FROM read_parquet(?)
        WHERE CAST(date AS DATE) = ?
          AND close > 0
          AND upper(replace(replace(ticker, '.', '-'), '/', '-')) IN (SELECT * FROM unnest(?))
        GROUP BY 1
        """,
        [str(DATA_DIR / "prices.parquet"), day, [normalize_symbol(symbol) for symbol in symbols]],
    )
    if frame.empty:
        return {}
    return {str(row.ticker): float(row.close) for row in frame.itertuples(index=False)}


@lru_cache(maxsize=1)
def symbol_cik_spans(max_date: date | None = None) -> dict[str, list[tuple[str, date, date]]]:
    limit = SAMPLE_END if max_date is None else max_date
    ensure_glob_max(FINSABER_GLOB, "date", limit)
    frame = query_rows(
        """
        SELECT upper(replace(replace(CAST(symbol AS VARCHAR), '.', '-'), '/', '-')) AS symbol,
               lpad(regexp_replace(CAST(cik AS VARCHAR), '\\.0$', ''), 10, '0') AS cik,
               min(CAST(date AS DATE)) AS first_day,
               max(CAST(date AS DATE)) AS last_day
        FROM read_parquet(?)
        WHERE cik IS NOT NULL AND symbol IS NOT NULL
        GROUP BY 1, 2
        """,
        [FINSABER_GLOB],
    )
    spans: dict[str, list[tuple[str, date, date]]] = {}
    for row in frame.itertuples(index=False):
        first = row.first_day.date() if hasattr(row.first_day, "date") else row.first_day
        last = row.last_day.date() if hasattr(row.last_day, "date") else row.last_day
        spans.setdefault(str(row.symbol), []).append((_cik_text(row.cik), first, last))
    for rows in spans.values():
        rows.sort(key=lambda item: item[1])
    return spans


def using_derived_facts() -> bool:
    return DERIVED_READY.exists()
