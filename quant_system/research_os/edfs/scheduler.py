"""EDFS 事件驱动状态机主控（SLEEPING -> TRIAGING -> FUNNEL_RUNNING -> TRIPPED）。"""

from __future__ import annotations

import threading
from datetime import datetime, timezone
from typing import Any, Callable

from quant_system.research_os.edfs.breakers import CircuitBreakers
from quant_system.research_os.edfs.funnel import FalsificationFunnel
from quant_system.research_os.edfs.ledger import TrialLedgerStore
from quant_system.research_os.edfs.models import (
    CircuitBreakerTrippedError,
    HypothesisTask,
    SchedulerState,
    TrialRecord,
    TriggerEvent,
    TriggerEventType,
)
from quant_system.research_os.edfs.policy import EDFSPolicy
from quant_system.research_os.edfs.triggers import EventTriggerQueue, _to_utc

TaskProviderFn = Callable[[TriggerEvent], list[HypothesisTask]]
PaperDriftHandlerFn = Callable[[TriggerEvent], dict[str, Any]]


class EDFSScheduler:
    """事件驱动漏斗证伪状态机主控。

    核心承诺：
    - 无新事件时 100% 停在 SLEEPING（0 试验、0 Token）；
    - P0 PAPER_DRIFT 到达时抢占处理并暂停一切新假设探索；
    - 触发四道硬熔断任意一道立刻锁死 TRIPPED，必须人工审计备注才可 reset_breaker()。
    """

    def __init__(
        self,
        *,
        policy: EDFSPolicy,
        ledger: TrialLedgerStore,
        breakers: CircuitBreakers,
        funnel: FalsificationFunnel,
        task_provider: TaskProviderFn | None = None,
        paper_drift_handler: PaperDriftHandlerFn | None = None,
    ) -> None:
        self.policy = policy
        self.ledger = ledger
        self.breakers = breakers
        self.funnel = funnel
        self.task_provider = task_provider
        self.paper_drift_handler = paper_drift_handler
        self.trigger_queue = EventTriggerQueue(policy)
        self.trigger_queue.restore_state(breakers.get_saved_trigger_state())
        self._lock = threading.RLock()
        self._state: SchedulerState = (
            SchedulerState.TRIPPED if self.breakers.is_tripped else SchedulerState.SLEEPING
        )
        self._last_event: dict[str, Any] | None = None
        self._last_action: str | None = None

    @property
    def state(self) -> SchedulerState:
        with self._lock:
            if self.breakers.is_tripped:
                self._state = SchedulerState.TRIPPED
            return self._state

    def enqueue_event(self, event: TriggerEvent) -> tuple[bool, str]:
        accepted, reason = self.trigger_queue.push(event)
        self.breakers.persist_trigger_state(self.trigger_queue.export_state())
        return accepted, reason

    def reset_breaker(self, *, operator_note: str) -> None:
        with self._lock:
            self.breakers.reset_breaker(operator_note=operator_note)
            self._state = SchedulerState.SLEEPING
            self.breakers.persist_trigger_state(self.trigger_queue.export_state())

    def tick(self, *, now_utc: datetime | None = None, dry_run: bool = False) -> dict[str, Any]:
        """单步状态机驱动：无事件停在 SLEEPING，有事件走 TRIAGING -> FUNNEL_RUNNING -> SLEEPING。"""
        now = _to_utc(now_utc or datetime.now(timezone.utc))
        with self._lock:
            if self.breakers.is_tripped:
                self._state = SchedulerState.TRIPPED
                return {
                    "ok": False,
                    "action": "tripped",
                    "state": self._state.value,
                    "reason": self.breakers.trip_reason,
                    "records": [],
                }

            ev = self.trigger_queue.pop_next(now_utc=now)
            if ev is None:
                self._state = SchedulerState.SLEEPING
                return {
                    "ok": True,
                    "action": "idle_sleeping",
                    "state": self._state.value,
                    "records": [],
                }

            self._state = SchedulerState.TRIAGING
            self._last_action = None
            self._last_event = {
                "event_id": ev.event_id,
                "event_type": ev.event_type.value,
                "priority": ev.priority,
                "timestamp_utc": ev.timestamp_utc.isoformat(),
            }

            if dry_run:
                self._state = SchedulerState.SLEEPING
                return {
                    "ok": True,
                    "action": "dry_run_triaged",
                    "state": self._state.value,
                    "event": self._last_event,
                    "records": [],
                }

            # P0 最高优抢占：模拟盘偏差验毒，暂不跑新假设探索
            if ev.event_type == TriggerEventType.PAPER_DRIFT:
                audit_out = (
                    self.paper_drift_handler(ev)
                    if self.paper_drift_handler is not None
                    else {"ok": True, "checked": True, "note": "paper_drift_triaged"}
                )
                if bool(ev.payload.get("auto_resume_after_audit", False)):
                    self.trigger_queue.resume_exploration()
                self._state = SchedulerState.SLEEPING
                self.breakers.persist_trigger_state(self.trigger_queue.export_state())
                self._last_action = "paper_drift_audited"
                return {
                    "ok": True,
                    "action": self._last_action,
                    "state": self._state.value,
                    "event": self._last_event,
                    "audit": audit_out,
                    "records": [],
                }

            tasks: list[HypothesisTask] = []
            raw_tasks = ev.payload.get("tasks")
            if isinstance(raw_tasks, list):
                tasks = [t for t in raw_tasks if isinstance(t, HypothesisTask)]
            elif self.task_provider is not None:
                tasks = list(self.task_provider(ev))

            if not tasks:
                self._state = SchedulerState.SLEEPING
                self.breakers.persist_trigger_state(self.trigger_queue.export_state())
                self._last_action = "triaged_no_tasks"
                return {
                    "ok": True,
                    "action": self._last_action,
                    "state": self._state.value,
                    "event": self._last_event,
                    "records": [],
                }

            self._state = SchedulerState.FUNNEL_RUNNING
            records: list[TrialRecord] = []
            try:
                for task in tasks:
                    rec = self.funnel.execute(task, now_utc=now)
                    records.append(rec)
            except CircuitBreakerTrippedError as exc:
                self._state = SchedulerState.TRIPPED if self.breakers.is_tripped else SchedulerState.SLEEPING
                self.breakers.persist_trigger_state(self.trigger_queue.export_state())
                self._last_action = "tripped" if self.breakers.is_tripped else "rejected_frozen"
                return {
                    "ok": False,
                    "action": self._last_action,
                    "state": self._state.value,
                    "reason": str(exc),
                    "event": self._last_event,
                    "records": records,
                }
            except Exception:
                self._state = SchedulerState.TRIPPED if self.breakers.is_tripped else SchedulerState.SLEEPING
                self.breakers.persist_trigger_state(self.trigger_queue.export_state())
                raise

            self._state = SchedulerState.TRIPPED if self.breakers.is_tripped else SchedulerState.SLEEPING
            self.breakers.persist_trigger_state(self.trigger_queue.export_state())
            self._last_action = "funnel_executed"
            return {
                "ok": True,
                "action": "funnel_completed",
                "state": self._state.value,
                "event": self._last_event,
                "records": records,
            }

    def get_status(self, *, now_utc: datetime | None = None) -> dict[str, Any]:
        today = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%d")
        with self._lock:
            event = dict(self._last_event) if self._last_event else None
            action = self._last_action
        return {
            "ok": True,
            "mode": self.policy.mode,
            "allow_idle_polling": self.policy.allow_idle_polling,
            "state": self.state.value,
            "tripped": self.breakers.is_tripped,
            "trip_reason": self.breakers.trip_reason,
            "consecutive_errors": self.breakers.consecutive_errors,
            "pending_events": self.trigger_queue.pending_count(),
            "debounced_events": self.trigger_queue.debounced_count,
            "exploration_suspended": self.trigger_queue.exploration_suspended,
            "daily_l1_trials": self.ledger.get_daily_l1_count(today),
            "max_daily_l1_trials": self.policy.breakers.max_daily_l1_trials,
            "daily_tokens": self.ledger.get_daily_token_cost(today),
            "max_daily_tokens": self.policy.breakers.max_daily_tokens,
            "cumulative_effective_n": self.ledger.get_cumulative_effective_n(),
            "holdout_seal_after_date": self.policy.breakers.holdout_seal_after_date,
            "rolling_holdout_days": self.policy.breakers.rolling_holdout_days,
            "last_event": event,
            "last_action": action,
        }
