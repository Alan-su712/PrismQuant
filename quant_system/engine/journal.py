"""按日滚动的 JSONL 审计日志，自动脱敏凭据与令牌。"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from quant_system.calendar import ET
from quant_system.paths import LOGS_DIR

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE),
)


def sanitize_text(text: str) -> str:
    cleaned = str(text)
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[已脱敏]", cleaned)
    return cleaned


def _sanitize_obj(value):
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return {
            str(k): (
                "[已脱敏]"
                if any(s in str(k).lower() for s in ("secret", "token", "api_key", "password", "hashvalue", "accountnumber"))
                else _sanitize_obj(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_obj(v) for v in value]
    return value


class Journal:
    """线程/单进程安全追加写入每日 JSONL 日志。"""

    def __init__(self, logs_dir: Path | None = None) -> None:
        self.logs_dir = Path(logs_dir or LOGS_DIR)

    def path_for(self, moment: datetime) -> Path:
        day_str = moment.astimezone(ET).date().isoformat()
        return self.logs_dir / f"{day_str}.jsonl"

    def record(self, event_type: str, data: dict | None = None, *, now: datetime | None = None) -> dict:
        ts = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        entry = {
            "time": ts.isoformat(),
            "event": str(event_type),
            "data": _sanitize_obj(data or {}),
        }
        target = self.path_for(ts)
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("a", encoding="utf-8", newline="\n") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return entry

    def recent_events(self, limit: int = 50) -> list[dict]:
        if not self.logs_dir.is_dir():
            return []
        files = sorted(self.logs_dir.glob("*.jsonl"))
        rows: list[dict] = []
        for path in reversed(files):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
                if len(rows) >= limit:
                    return list(reversed(rows))
        return list(reversed(rows))
