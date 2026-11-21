"""Share observations.

legacy matches V47: two tags, first namespace with rows wins, no class axis.
v1 keeps the same tags but does not collapse a class dimension into one number.
This module does not select stocks.
"""

from __future__ import annotations

from datetime import date

STANDARD_KEYS = {"start", "end", "val", "accn", "fy", "fp", "form", "filed", "frame"}
SHARE_TAGS = (
    ("dei", "EntityCommonStockSharesOutstanding"),
    ("us-gaap", "CommonStockSharesOutstanding"),
)
ALLOWED_FORMS = ("10-K", "10-Q", "20-F", "40-F")


def _parse_row(raw: dict) -> dict | None:
    try:
        end = date.fromisoformat(raw["end"])
        filed = date.fromisoformat(raw["filed"])
        value = float(raw["val"])
    except (KeyError, TypeError, ValueError):
        return None
    if value <= 0:
        return None
    form = str(raw.get("form") or "")
    if not form.startswith(ALLOWED_FORMS):
        return None
    # This module never returns a fact filed or ended after the research sample.
    if raw["end"] > "2024-12-31" or raw["filed"] > "2024-12-31":
        return None
    start = None
    if raw.get("start"):
        try:
            start = date.fromisoformat(raw["start"])
        except ValueError:
            start = None
    extras = {key: raw.get(key) for key in raw.keys() if key not in STANDARD_KEYS}
    return {
        "start": start,
        "end": end,
        "filed": filed,
        "form": form,
        "value": value,
        "extras": extras,
    }


def iter_tag_rows(payload: dict, namespace: str, tag: str) -> list[dict]:
    taxonomy = (payload.get("facts") or {}).get(namespace) or {}
    units = ((taxonomy.get(tag) or {}).get("units") or {})
    parsed = []
    seen = set()
    for rows in units.values():
        if not isinstance(rows, list):
            continue
        for raw in rows:
            if not isinstance(raw, dict):
                continue
            row = _parse_row(raw)
            if row is None:
                continue
            # Same period and filing with different extra keys are different classes.
            extra_key = tuple(sorted((str(key), str(value)) for key, value in row["extras"].items()))
            key = (row["start"], row["end"], row["filed"], row["form"], extra_key)
            if key in seen:
                continue
            seen.add(key)
            parsed.append(row)
    return parsed


def legacy_share_rows(payload: dict) -> tuple[list[dict], str | None]:
    """First tag with any positive filing. Extras are ignored, matching V47."""
    for namespace, tag in SHARE_TAGS:
        rows = iter_tag_rows(payload, namespace, tag)
        collapsed = []
        seen = set()
        for row in rows:
            key = (row["start"], row["end"], row["filed"], row["form"])
            if key in seen:
                continue
            seen.add(key)
            collapsed.append(row)
        if collapsed:
            return collapsed, f"{namespace}.{tag}"
    return [], None


def v1_share_rows(payload: dict) -> tuple[list[dict], str | None]:
    """Same tag order. Rows that differ only by an extra key are all kept."""
    for namespace, tag in SHARE_TAGS:
        rows = iter_tag_rows(payload, namespace, tag)
        if rows:
            return rows, f"{namespace}.{tag}"
    return [], None


def v1_rows_asof(payload: dict, day: date) -> tuple[list[dict], str | None]:
    """Point-in-time rows from either share tag.

    An old DEI row must not hide a newer GAAP row. A fresh row beats a stale row.
    When both are fresh, the newer period wins, and DEI wins a tie.
    """
    from .calendar_util import filed_older_than_15_months

    fresh = None
    fresh_key = None
    fresh_tag = None
    stale = None
    stale_key = None
    stale_tag = None
    for namespace, tag in SHARE_TAGS:
        rows = shares_asof(iter_tag_rows(payload, namespace, tag), day, None)
        if not rows:
            continue
        row = max(rows, key=lambda item: (item["end"], item["filed"]))
        key = (row["end"], row["filed"])
        label = f"{namespace}.{tag}"
        if filed_older_than_15_months(row["filed"], day):
            if stale_key is None or key > stale_key:
                stale, stale_key, stale_tag = rows, key, label
        elif fresh_key is None or key > fresh_key:
            fresh, fresh_key, fresh_tag = rows, key, label
    if fresh is not None:
        return fresh, fresh_tag
    if stale is not None:
        return stale, stale_tag
    return [], None


def shares_asof(rows: list[dict], day: date, max_end_age: int | None) -> list[dict]:
    """Rows with filed < day and end <= day.

    max_end_age is the legacy 180-day end-date limit. None keeps every point-in-time row.
    The newest end, then newest filed, wins. Multiple extras at that stamp all stay.
    """
    available = [
        row for row in rows
        if row["filed"] < day and row["end"] <= day
        and (max_end_age is None or (day - row["end"]).days <= max_end_age)
    ]
    if not available:
        return []
    stamp = max((row["end"], row["filed"]) for row in available)
    return [row for row in available if (row["end"], row["filed"]) == stamp]


def class_labels(rows: list[dict]) -> list[dict]:
    """Return rows only when every row has a local class key. Otherwise empty."""
    if not rows:
        return []
    if any(not row["extras"] for row in rows):
        return []
    return rows
