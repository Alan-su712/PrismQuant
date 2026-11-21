"""对账取令牌时识别重新授权。日志只留签发时间或 refresh 指纹，不留令牌。"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

_ISSUED_KEYS = (
    "issued_at",
    "issued",
    "issued_on",
    "created_at",
    "created",
    "creation_time",
    "creation",
    "creation_timestamp",
    "iat",
    "refresh_token_issued_at",
    "token_issued_at",
    "refresh_issued_at",
)


def _normalize_time(raw) -> str | None:
    if isinstance(raw, bool) or raw is None or not isinstance(raw, (str, int, float)):
        return None
    if isinstance(raw, (int, float)):
        stamp = float(raw)
        if stamp > 10_000_000_000:
            stamp /= 1000.0
        if stamp <= 0:
            return None
        return datetime.fromtimestamp(stamp, timezone.utc).isoformat()
    text = raw.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat()


def _find_issued(value, depth: int = 0) -> str | None:
    if depth > 6 or not isinstance(value, dict):
        return None
    for key in _ISSUED_KEYS:
        if key in value:
            found = _normalize_time(value.get(key))
            if found:
                return found
    for child in value.values():
        if isinstance(child, dict):
            found = _find_issued(child, depth + 1)
            if found:
                return found
    return None


def _find_refresh(value, depth: int = 0) -> str:
    if depth > 6 or not isinstance(value, dict):
        return ""
    raw = value.get("refresh_token")
    if isinstance(raw, str) and raw:
        return raw
    for child in value.values():
        if isinstance(child, dict):
            found = _find_refresh(child, depth + 1)
            if found:
                return found
    return ""


def marker_from_mapping(data: dict) -> dict:
    if not isinstance(data, dict):
        return {}
    issued = _find_issued(data)
    if issued:
        return {"token_issued_at": issued}
    refresh = _find_refresh(data)
    if not refresh:
        return {}
    digest = hashlib.sha256(refresh.encode("utf-8")).hexdigest()[:12]
    return {"refresh_fingerprint": digest}


def observe_store(path: Path, *, allow_real: bool) -> dict:
    from live_pilot.token_provider import TokenError, _read_store, _reject_real_store
    if not allow_real:
        _reject_real_store(path)
    try:
        data = _read_store(path)
    except TokenError:
        return {}
    return marker_from_mapping(data)


def _rows(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def marker_of_row(row: dict) -> dict:
    issued = row.get("token_issued_at")
    if isinstance(issued, str) and issued:
        return {"token_issued_at": issued}
    fingerprint = row.get("refresh_fingerprint")
    if isinstance(fingerprint, str) and fingerprint:
        return {"refresh_fingerprint": fingerprint}
    return {}


def last_marker(path: Path) -> dict:
    found = {}
    for row in _rows(path):
        marker = marker_of_row(row)
        if marker:
            found = marker
    return found


def _as_datetime(text: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def marker_changed(previous: dict, current: dict) -> bool:
    if not previous or not current:
        return False
    prev_issued = previous.get("token_issued_at")
    curr_issued = current.get("token_issued_at")
    if prev_issued or curr_issued:
        if not prev_issued or not curr_issued:
            return True
        prev_dt = _as_datetime(str(prev_issued))
        curr_dt = _as_datetime(str(curr_issued))
        if prev_dt and curr_dt:
            return curr_dt > prev_dt
        return str(curr_issued) > str(prev_issued)
    prev_fp = str(previous.get("refresh_fingerprint") or "")
    curr_fp = str(current.get("refresh_fingerprint") or "")
    if not prev_fp or not curr_fp:
        return False
    return prev_fp != curr_fp


def append_jsonl(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
