"""SQLite WAL 增量事件索引与大日志安全轮转归档（纯标准库，零破坏现有 JSONL 哈希链）。

设计目标：
1. 保留现有每日 `YYYY-MM-DD.jsonl` 追加写入与审计链格式 100% 兼容；
2. 通过本地 `.event_index.sqlite`（WAL 模式）按文件字节偏移增量索引最近 JSONL 行，
   让风控中心与日志面板在数万条日志下依然毫秒级查询，无需每次全量扫盘；
3. 提供安全按体积轮转归档（仅压缩历史非当日超大文件），防止长期运行磁盘无限膨胀。
"""

from __future__ import annotations

import gzip
import json
import re
import shutil
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from quant_system.calendar import ET
from quant_system.paths import LOGS_DIR

_DAILY_JSONL_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\.jsonl$")
_INDEX_LOCK = threading.RLock()
_INDEX_CACHE: dict[str, "EventIndex"] = {}


def _extract_symbol_and_msg(event_obj: dict[str, Any]) -> tuple[str, str]:
    data = event_obj.get("data")
    if not isinstance(data, dict):
        return "", str(event_obj.get("event") or "")
    sym = str(data.get("symbol") or "").strip().upper()
    for key in ("reason", "error", "message", "detail", "summary", "action"):
        val = str(data.get(key) or "").strip()
        if val:
            return sym, val[:400]
    return sym, str(event_obj.get("event") or "")[:400]


class EventIndex:
    """基于 SQLite WAL 模式的 JSONL 增量索引查询器。"""

    def __init__(self, logs_dir: Path | None = None, *, db_name: str = ".event_index.sqlite") -> None:
        self.logs_dir = Path(logs_dir or LOGS_DIR)
        self.db_path = self.logs_dir / db_name
        self._lock = threading.RLock()
        self._initialized = False

    def _connect(self) -> sqlite3.Connection:
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self.db_path), timeout=5.0, check_same_thread=False)
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        if not self._initialized:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sync_state (
                    file_name TEXT PRIMARY KEY,
                    byte_offset INTEGER NOT NULL DEFAULT 0,
                    mtime_ns INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_name TEXT NOT NULL,
                    line_offset INTEGER NOT NULL,
                    ts TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    symbol TEXT NOT NULL DEFAULT '',
                    message TEXT NOT NULL DEFAULT '',
                    raw_json TEXT NOT NULL,
                    UNIQUE(file_name, line_offset)
                );
                CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts DESC);
                CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events(event_type, ts DESC);
                """
            )
            conn.commit()
            self._initialized = True
        return conn

    def sync_incremental(self, *, max_files: int = 14) -> int:
        """按字节偏移增量同步近期 JSONL 文件，返回本次新写入条数。"""
        with self._lock:
            if not self.logs_dir.is_dir():
                return 0
            candidates = sorted(
                (p for p in self.logs_dir.iterdir() if p.is_file() and _DAILY_JSONL_RE.match(p.name)),
                key=lambda p: p.name,
            )[-max(1, int(max_files)) :]
            if not candidates:
                return 0

            inserted = 0
            conn = self._connect()
            try:
                cur = conn.cursor()
                for fp in candidates:
                    try:
                        st = fp.stat()
                    except OSError:
                        continue
                    row = cur.execute(
                        "SELECT byte_offset, mtime_ns FROM sync_state WHERE file_name = ?",
                        (fp.name,),
                    ).fetchone()
                    prev_off = int(row[0]) if row else 0
                    prev_mtime = int(row[1]) if row else 0
                    if st.st_size == prev_off and st.st_mtime_ns == prev_mtime:
                        continue
                    # 文件发生截断或重写时重建该文件索引
                    if st.st_size < prev_off:
                        cur.execute("DELETE FROM events WHERE file_name = ?", (fp.name,))
                        prev_off = 0

                    batch: list[tuple[str, int, str, str, str, str, str]] = []
                    new_off = prev_off
                    try:
                        with fp.open("rb") as fh:
                            fh.seek(prev_off)
                            while True:
                                line_start = fh.tell()
                                raw_line = fh.readline()
                                if not raw_line:
                                    break
                                if not raw_line.endswith(b"\n"):
                                    # 尚未落盘完整的末尾行，留待下次增量同步
                                    break
                                new_off = fh.tell()
                                text = raw_line.decode("utf-8", errors="replace").strip()
                                if not text:
                                    continue
                                try:
                                    obj = json.loads(text)
                                except json.JSONDecodeError:
                                    continue
                                if not isinstance(obj, dict):
                                    continue
                                ts = str(obj.get("time") or obj.get("ts") or "")
                                ev_type = str(obj.get("event") or "")
                                sym, msg = _extract_symbol_and_msg(obj)
                                batch.append((fp.name, line_start, ts, ev_type, sym, msg, text))
                    except OSError:
                        continue

                    if batch:
                        cur.executemany(
                            """
                            INSERT OR IGNORE INTO events
                              (file_name, line_offset, ts, event_type, symbol, message, raw_json)
                            VALUES (?, ?, ?, ?, ?, ?, ?)
                            """,
                            batch,
                        )
                        inserted += len(batch)
                    cur.execute(
                        """
                        INSERT INTO sync_state (file_name, byte_offset, mtime_ns)
                        VALUES (?, ?, ?)
                        ON CONFLICT(file_name) DO UPDATE SET
                          byte_offset = excluded.byte_offset,
                          mtime_ns = excluded.mtime_ns
                        """,
                        (fp.name, new_off, st.st_mtime_ns),
                    )
                conn.commit()
            finally:
                conn.close()
            return inserted

    def query_recent(
        self,
        *,
        limit: int = 120,
        event_types: Iterable[str] | None = None,
        since_iso: str | None = None,
        auto_sync: bool = True,
    ) -> list[dict[str, Any]]:
        """毫秒级按时间倒序查询近期事件，再按升序返回以兼容现有事件消费契约。"""
        with self._lock:
            if auto_sync:
                self.sync_incremental()
            if not self.db_path.is_file():
                return []
            lim = max(1, min(2000, int(limit)))
            clauses: list[str] = []
            params: list[Any] = []
            if event_types is not None:
                types_list = [str(t) for t in event_types if str(t).strip()]
                if types_list:
                    placeholders = ",".join("?" for _ in types_list)
                    clauses.append(f"event_type IN ({placeholders})")
                    params.extend(types_list)
            if since_iso:
                clauses.append("ts >= ?")
                params.append(str(since_iso))
            where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            sql = f"SELECT raw_json FROM events {where_sql} ORDER BY ts DESC, id DESC LIMIT ?"
            params.append(lim)

            conn = self._connect()
            try:
                rows = conn.execute(sql, params).fetchall()
            finally:
                conn.close()

            out: list[dict[str, Any]] = []
            for (raw_json,) in reversed(rows):
                try:
                    obj = json.loads(raw_json)
                    if isinstance(obj, dict):
                        out.append(obj)
                except json.JSONDecodeError:
                    continue
            return out

    def stats(self) -> dict[str, Any]:
        with self._lock:
            if not self.db_path.is_file():
                return {"indexed": False, "row_count": 0, "file_count": 0, "db_size_kb": 0.0}
            conn = self._connect()
            try:
                row_count = int(conn.execute("SELECT COUNT(*) FROM events").fetchone()[0])
                file_count = int(conn.execute("SELECT COUNT(*) FROM sync_state").fetchone()[0])
            finally:
                conn.close()
            size_kb = round(self.db_path.stat().st_size / 1024.0, 1)
            return {
                "indexed": True,
                "row_count": row_count,
                "file_count": file_count,
                "db_size_kb": size_kb,
            }


def get_event_index(logs_dir: Path | None = None) -> EventIndex:
    root = Path(logs_dir or LOGS_DIR).resolve()
    key = str(root)
    with _INDEX_LOCK:
        inst = _INDEX_CACHE.get(key)
        if inst is None:
            inst = EventIndex(root)
            _INDEX_CACHE[key] = inst
        return inst


def rotate_oversized_jsonl(
    logs_dir: Path | None = None,
    *,
    max_bytes: int = 20 * 1024 * 1024,
    now: datetime | None = None,
) -> list[str]:
    """安全压缩归档历史超大 JSONL（严禁触碰当日活跃日志）。"""
    root = Path(logs_dir or LOGS_DIR)
    if not root.is_dir():
        return []
    today_name = f"{(now or datetime.now(timezone.utc)).astimezone(ET).date().isoformat()}.jsonl"
    archived: list[str] = []
    archive_dir = root / "archive"
    for fp in sorted(root.iterdir()):
        if not fp.is_file() or not _DAILY_JSONL_RE.match(fp.name) or fp.name == today_name:
            continue
        try:
            if fp.stat().st_size < max_bytes:
                continue
            archive_dir.mkdir(parents=True, exist_ok=True)
            gz_path = archive_dir / f"{fp.name}.gz"
            with fp.open("rb") as src, gzip.open(gz_path, "wb", compresslevel=6) as dst:
                shutil.copyfileobj(src, dst)
            fp.unlink()
            archived.append(gz_path.name)
        except OSError:
            continue
    return archived


__all__ = ["EventIndex", "get_event_index", "rotate_oversized_jsonl"]
