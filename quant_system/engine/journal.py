"""按日滚动的 JSONL 审计日志，自动脱敏凭据与令牌。"""

from __future__ import annotations

import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from quant_system.calendar import ET
from quant_system.paths import LOGS_DIR

_SECRET_PATTERNS = (
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"Bearer\s+[A-Za-z0-9._-]{8,}", re.IGNORECASE),
    re.compile(r"PQSK-[A-Za-z0-9-]+"),
    re.compile(r"otpauth://[^\s\"']+", re.IGNORECASE),
    re.compile(r"signature=[0-9a-fA-F]{16,}", re.IGNORECASE),
    re.compile(r"(?:api[_-]?key|client[_-]?secret|refresh[_-]?token)=[^\s&\"']+", re.IGNORECASE),
    re.compile(r"(https?://[^/\s:@]+:)[^/\s@]+(@)", re.IGNORECASE),
)

_SAFE_TOKEN_COUNTER_KEYS = {
    "max_tokens",
    "prompt_tokens",
    "completion_tokens",
    "total_tokens",
    "input_tokens",
    "output_tokens",
    "alpha_tokens",
}

_SENSITIVE_KEY_SUBSTRINGS = (
    "secret",
    "token",
    "api_key",
    "password",
    "hashvalue",
    "accountnumber",
    "passphrase",
    "totp",
    "mfa",
    "recovery_key",
    "security_answer",
    "pqkey",
)


def sanitize_text(text: str) -> str:
    cleaned = str(text)
    for pat in _SECRET_PATTERNS:
        if pat.groups >= 2:
            cleaned = pat.sub(r"\1[已脱敏]\2", cleaned)
        else:
            cleaned = pat.sub("[已脱敏]", cleaned)
    return cleaned


def _is_sensitive_key(key: str) -> bool:
    kl = str(key).lower()
    if kl in _SAFE_TOKEN_COUNTER_KEYS or kl.endswith("_tokens"):
        return False
    return any(s in kl for s in _SENSITIVE_KEY_SUBSTRINGS)


def _sanitize_obj(value):
    if isinstance(value, str):
        return sanitize_text(value)
    if isinstance(value, dict):
        return {
            str(k): (
                "[已脱敏]"
                if _is_sensitive_key(str(k))
                else _sanitize_obj(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_sanitize_obj(v) for v in value]
    return value


_DAILY_JOURNAL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")
_DEFAULT_TRADE_EVENT_TYPES = frozenset({"fill", "order", "risk_reject", "error", "crash", "rebalance"})
_JOURNAL_CACHE_LOCK = threading.Lock()
_JOURNAL_READ_CACHE: dict[tuple, list[dict]] = {}


class Journal:
    """线程/单进程安全追加写入每日 JSONL 日志。"""

    def __init__(self, logs_dir: Path | None = None) -> None:
        self.logs_dir = Path(logs_dir or LOGS_DIR)
        self._lock = threading.Lock()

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
        line = json.dumps(entry, ensure_ascii=False) + "\n"
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8", newline="\n") as fh:
                fh.write(line)
        return entry

    def _daily_journal_files(self) -> list[Path]:
        if not self.logs_dir.is_dir():
            return []
        return sorted(
            p for p in self.logs_dir.glob("*.jsonl")
            if _DAILY_JOURNAL_RE.match(p.name)
        )

    @staticmethod
    def _files_signature(scan_files: list[Path]) -> tuple | None:
        sigs: list[tuple[str, int, int]] = []
        for p in scan_files:
            try:
                st = p.stat()
                sigs.append((str(p), st.st_mtime_ns, st.st_size))
            except OSError:
                return None
        return tuple(sigs)

    def recent_events(self, limit: int = 50) -> list[dict]:
        files = self._daily_journal_files()
        if not files or limit <= 0:
            return []
        file_sig = self._files_signature(files[-10:])
        cache_key = ("all", str(self.logs_dir), int(limit), file_sig)
        if file_sig is not None:
            with _JOURNAL_CACHE_LOCK:
                cached = _JOURNAL_READ_CACHE.get(cache_key)
                if cached is not None:
                    return [dict(item) for item in cached]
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
                    res = list(reversed(rows))
                    if file_sig is not None:
                        with _JOURNAL_CACHE_LOCK:
                            if len(_JOURNAL_READ_CACHE) > 32:
                                _JOURNAL_READ_CACHE.clear()
                            _JOURNAL_READ_CACHE[cache_key] = [dict(item) for item in res]
                    return res
        res = list(reversed(rows))
        if file_sig is not None:
            with _JOURNAL_CACHE_LOCK:
                if len(_JOURNAL_READ_CACHE) > 32:
                    _JOURNAL_READ_CACHE.clear()
                _JOURNAL_READ_CACHE[cache_key] = [dict(item) for item in res]
        return res

    def recent_trade_events(
        self,
        limit: int = 25,
        *,
        event_types: set[str] | frozenset[str] | tuple[str, ...] | None = None,
        max_days: int = 5,
    ) -> list[dict]:
        """提取近期关键交易/风控/异常事件，防止每分钟 loop 心跳将其冲出前端通知窗。"""
        files = self._daily_journal_files()
        if not files or limit <= 0:
            return []
        allowed = frozenset(event_types) if event_types is not None else _DEFAULT_TRADE_EVENT_TYPES
        scan_files = files[-max(1, int(max_days)):]
        file_sig = self._files_signature(scan_files)
        cache_key = ("trade", str(self.logs_dir), int(limit), int(max_days), allowed, file_sig)
        if file_sig is not None:
            with _JOURNAL_CACHE_LOCK:
                cached = _JOURNAL_READ_CACHE.get(cache_key)
                if cached is not None:
                    return [dict(item) for item in cached]
        rows: list[dict] = []
        for path in reversed(scan_files):
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            for line in reversed(lines):
                if not line.strip():
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(item, dict) and str(item.get("event") or "") in allowed:
                    rows.append(item)
                    if len(rows) >= limit:
                        res = list(reversed(rows))
                        if file_sig is not None:
                            with _JOURNAL_CACHE_LOCK:
                                if len(_JOURNAL_READ_CACHE) > 32:
                                    _JOURNAL_READ_CACHE.clear()
                                _JOURNAL_READ_CACHE[cache_key] = [dict(item) for item in res]
                        return res
        res = list(reversed(rows))
        if file_sig is not None:
            with _JOURNAL_CACHE_LOCK:
                if len(_JOURNAL_READ_CACHE) > 32:
                    _JOURNAL_READ_CACHE.clear()
                _JOURNAL_READ_CACHE[cache_key] = [dict(item) for item in res]
        return res
