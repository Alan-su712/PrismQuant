"""EDFS 事件优先级队列、去重与持久化冷却防抖（P0 PAPER_DRIFT 强制抢占）。"""

from __future__ import annotations

import heapq
import threading
from datetime import datetime, timedelta, timezone
from typing import Any

from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType
from quant_system.research_os.edfs.policy import EDFSPolicy

_EXPLORATION_TYPES = frozenset({
    TriggerEventType.MANUAL_HYPOTHESIS,
    TriggerEventType.ALPHA_DECAY,
})


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


class EventTriggerQueue:
    """按 (priority, timestamp_utc) 排序的事件触发器，内置冷却防抖与 P0 抢占挂起机制。"""

    def __init__(self, policy: EDFSPolicy) -> None:
        self.policy = policy
        self._lock = threading.RLock()
        self._heap: list[tuple[int, float, int, TriggerEvent]] = []
        self._seq: int = 0
        self._seen_ids: set[str] = set()
        self._last_accepted_utc: dict[str, datetime] = {}
        self._debounced_count: int = 0
        self._exploration_suspended: bool = False

    def _cooldown_hours(self, etype: TriggerEventType) -> float:
        rule = self.policy.triggers.get(etype.value.lower())
        return float(rule.cooldown_hours) if rule is not None else 0.0

    def _default_priority(self, etype: TriggerEventType) -> int:
        rule = self.policy.triggers.get(etype.value.lower())
        return int(rule.priority) if rule is not None else 2

    def push(self, event: TriggerEvent) -> tuple[bool, str]:
        """推入一条触发事件；若重复或在冷却防抖期内则返回 (False, reason)。"""
        with self._lock:
            if event.event_id in self._seen_ids:
                self._debounced_count += 1
                return False, "duplicate_event_id"

            ts = _to_utc(event.timestamp_utc)
            key = event.event_type.value
            cd_h = self._cooldown_hours(event.event_type)
            last_ts = self._last_accepted_utc.get(key)
            if cd_h > 0.0 and last_ts is not None and (ts - last_ts) < timedelta(hours=cd_h):
                self._debounced_count += 1
                return False, f"cooldown_active:{key}"

            prio = min(int(event.priority), self._default_priority(event.event_type))
            normalized = TriggerEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                priority=prio,
                timestamp_utc=ts,
                payload=dict(event.payload),
            )
            self._seq += 1
            heapq.heappush(self._heap, (prio, ts.timestamp(), self._seq, normalized))
            self._seen_ids.add(event.event_id)
            self._last_accepted_utc[key] = ts

            # P0 PAPER_DRIFT 到达时，立即挂起一切新假设探索任务
            if event.event_type == TriggerEventType.PAPER_DRIFT:
                self._exploration_suspended = True
            return True, "accepted"

    def pop_next(self, *, now_utc: datetime | None = None) -> TriggerEvent | None:
        """弹出优先级最高的合法可执行事件；当 P0 挂起探索时跳过低优探索任务并保留在队列。"""
        cutoff = _to_utc(now_utc or datetime.now(timezone.utc))
        with self._lock:
            if not self._heap:
                return None
            deferred: list[tuple[int, float, int, TriggerEvent]] = []
            chosen: TriggerEvent | None = None
            while self._heap:
                entry = heapq.heappop(self._heap)
                ev = entry[3]
                if ev.timestamp_utc > cutoff or (
                    self._exploration_suspended and ev.event_type in _EXPLORATION_TYPES
                ):
                    deferred.append(entry)
                    continue
                chosen = ev
                break
            for item in deferred:
                heapq.heappush(self._heap, item)
            return chosen

    def resume_exploration(self) -> None:
        """PAPER_DRIFT 排查完毕后解除探索挂起。"""
        with self._lock:
            self._exploration_suspended = False

    @property
    def exploration_suspended(self) -> bool:
        with self._lock:
            return self._exploration_suspended

    @property
    def debounced_count(self) -> int:
        with self._lock:
            return self._debounced_count

    def pending_count(self) -> int:
        with self._lock:
            return len(self._heap)

    def export_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "last_accepted_utc": {k: v.isoformat() for k, v in self._last_accepted_utc.items()},
                "debounced_count": self._debounced_count,
                "exploration_suspended": self._exploration_suspended,
            }

    def restore_state(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        with self._lock:
            raw_last = data.get("last_accepted_utc") or {}
            restored: dict[str, datetime] = {}
            for k, v in raw_last.items():
                try:
                    restored[str(k)] = _to_utc(datetime.fromisoformat(str(v)))
                except Exception:
                    continue
            self._last_accepted_utc = restored
            self._debounced_count = int(data.get("debounced_count") or 0)
            self._exploration_suspended = bool(data.get("exploration_suspended", False))
