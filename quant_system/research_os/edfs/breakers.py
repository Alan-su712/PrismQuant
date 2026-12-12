"""EDFS 四道硬熔断器、双轨留出集气隙锁与防换皮谱系校验（支持进程重启持久化）。"""

from __future__ import annotations

import json
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from quant_system.research_os.edfs.ledger import TrialLedgerStore
from quant_system.research_os.edfs.models import (
    AirGapMode,
    CircuitBreakerTrippedError,
    HoldoutAirGapError,
    HypothesisTask,
    SchedulerState,
    canonical_code_fingerprint,
)
from quant_system.research_os.edfs.policy import EDFSPolicy


def _utc_today_str(now_utc: datetime | None = None) -> str:
    dt = now_utc or datetime.now(timezone.utc)
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d")


class CircuitBreakers:
    """焊死四道防过拟合与防烧钱硬熔断 + 双轨气隙锁 + 状态原子持久化。"""

    def __init__(
        self,
        policy: EDFSPolicy,
        ledger: TrialLedgerStore,
        *,
        state_path: Path | str | None = None,
    ) -> None:
        self.policy = policy
        self.ledger = ledger
        self.state_path = Path(state_path) if state_path is not None else Path(policy.state_path)
        self._lock = threading.RLock()
        self._tripped: bool = False
        self._trip_reason: str = ""
        self._consecutive_errors: int = 0
        self._frozen_families: set[str] = set()
        self._trigger_state: dict[str, Any] = {}
        self._load_state()

    # ------------------------------------------------------------------
    # 状态持久化（防止进程重启绕过 TRIPPED 与冷却期）
    # ------------------------------------------------------------------
    def _load_state(self) -> None:
        if not self.state_path.exists():
            return
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._tripped = bool(raw.get("tripped", False))
                self._trip_reason = str(raw.get("trip_reason") or "")
                self._consecutive_errors = int(raw.get("consecutive_errors") or 0)
                self._frozen_families = set(str(x) for x in (raw.get("frozen_families") or []))
                self._trigger_state = dict(raw.get("trigger_state") or {})
        except Exception:
            pass

    def persist_state(self, trigger_state: dict[str, Any] | None = None) -> None:
        with self._lock:
            if trigger_state is not None:
                self._trigger_state = dict(trigger_state)
            payload = {
                "tripped": self._tripped,
                "trip_reason": self._trip_reason,
                "state": SchedulerState.TRIPPED.value if self._tripped else SchedulerState.SLEEPING.value,
                "consecutive_errors": self._consecutive_errors,
                "frozen_families": sorted(self._frozen_families),
                "trigger_state": self._trigger_state,
                "updated_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            try:
                self.state_path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.state_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(self.state_path)
            except Exception:
                pass

    def get_saved_trigger_state(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._trigger_state)

    @property
    def is_tripped(self) -> bool:
        with self._lock:
            return self._tripped

    @property
    def trip_reason(self) -> str:
        with self._lock:
            return self._trip_reason

    @property
    def consecutive_errors(self) -> int:
        with self._lock:
            return self._consecutive_errors

    def is_family_frozen(self, hypothesis_id: str) -> bool:
        hid = str(hypothesis_id or "").strip()
        with self._lock:
            return (hid in self._frozen_families) or self.ledger.is_family_frozen(hid)

    def freeze_family(self, hypothesis_id: str) -> None:
        hid = str(hypothesis_id or "").strip()
        if not hid:
            return
        with self._lock:
            self._frozen_families.add(hid)
            self.persist_state()

    def trip(self, reason: str) -> None:
        with self._lock:
            self._tripped = True
            self._trip_reason = str(reason)
            self.persist_state()

    def reset_breaker(self, *, operator_note: str) -> None:
        note = str(operator_note or "").strip()
        if not note:
            raise ValueError("人工解除熔断必须填写非空 operator_note 审计备注")
        with self._lock:
            self._tripped = False
            self._trip_reason = ""
            self._consecutive_errors = 0
            self.persist_state()

    def record_success(self) -> None:
        with self._lock:
            if self._consecutive_errors != 0:
                self._consecutive_errors = 0
                self.persist_state()

    def record_error(self, detail: str = "") -> None:
        with self._lock:
            self._consecutive_errors += 1
            if self._consecutive_errors >= self.policy.breakers.max_consecutive_errors:
                self._tripped = True
                self._trip_reason = f"consecutive_errors({self._consecutive_errors}): {detail}"
                self.persist_state()
                raise CircuitBreakerTrippedError(self._trip_reason)
            self.persist_state()

    # ------------------------------------------------------------------
    # 四道硬熔断 + 双轨气隙锁 + 语义指纹防换皮
    # ------------------------------------------------------------------
    def check_holdout_air_gap(self, task: HypothesisTask) -> None:
        """双轨物理气隙锁：Archive 严封 2025-01-01+；Rolling 严封尾部 rolling_holdout_days 天。"""
        cb = self.policy.breakers
        if cb.holdout_accessible_by_scheduler:
            raise HoldoutAirGapError("策略配置异常：自动调度器绝不允许访问留出集")

        # 路径级气隙校验
        low_path = str(task.data_path or "").replace("\\", "/").lower()
        for marker in cb.forbidden_holdout_path_markers:
            if marker and marker in low_path:
                raise HoldoutAirGapError(f"数据路径命中封存留出集标记 '{marker}': {task.data_path}")

        try:
            end_dt = date.fromisoformat(str(task.data_end_date or "").strip()[:10])
        except ValueError as exc:
            raise HoldoutAirGapError(f"非法 data_end_date: {task.data_end_date!r}，无法通过气隙锁校验") from exc

        if task.air_gap_mode == AirGapMode.ARCHIVE:
            seal_dt = date.fromisoformat(cb.holdout_seal_after_date)
            if end_dt >= seal_dt:
                raise HoldoutAirGapError(
                    f"Archive 气隙锁拦截：data_end_date={end_dt.isoformat()} >= 封存线 {seal_dt.isoformat()}"
                )
        else:
            ref_today = (
                date.fromisoformat(str(task.reference_now_date)[:10])
                if task.reference_now_date
                else date.today()
            )
            rolling_cutoff = ref_today - timedelta(days=cb.rolling_holdout_days)
            if end_dt > rolling_cutoff:
                raise HoldoutAirGapError(
                    f"Rolling 尾部气隙锁拦截：data_end_date={end_dt.isoformat()} 侵入近 {cb.rolling_holdout_days} 天封存窗 (安全线 <= {rolling_cutoff.isoformat()})"
                )

    def resolve_effective_lineage(self, task: HypothesisTask) -> tuple[str, int, str]:
        """防换皮洗白：若新代码语义指纹与历史家族重复，自动归并原家族并追认变异深度。"""
        fp = canonical_code_fingerprint(task.strategy_code)
        eff_hid = task.hypothesis_id
        eff_depth = int(task.mutation_depth)
        if eff_depth == 0:
            hit = self.ledger.resolve_lineage_by_fingerprint(fp)
            if hit is not None:
                orig_fam, prev_max_depth = hit
                eff_hid = orig_fam
                eff_depth = max(eff_depth, prev_max_depth + 1)
        return eff_hid, eff_depth, fp

    def check_pre_execution(self, task: HypothesisTask, *, now_utc: datetime | None = None) -> tuple[str, int, str]:
        """执行前一次性完成全部熔断与气隙校验，返回追认后的 (hypothesis_id, mutation_depth, code_fingerprint)。"""
        with self._lock:
            if self._tripped:
                raise CircuitBreakerTrippedError(f"调度器处于熔断锁死状态 (TRIPPED): {self._trip_reason}")

        # 1) 气隙锁最高优先（哪怕后续熔断也必须第一时间拒绝留出集访问）
        self.check_holdout_air_gap(task)

        # 2) 防换皮谱系归并 + 变异深度家族冻结锁
        eff_hid, eff_depth, fp = self.resolve_effective_lineage(task)
        if self.is_family_frozen(eff_hid):
            raise CircuitBreakerTrippedError(f"假设家族 '{eff_hid}' 已被永久冻结 (FROZEN)，禁止继续变异探索")
        if eff_depth > self.policy.breakers.max_mutation_depth:
            self.freeze_family(eff_hid)
            raise CircuitBreakerTrippedError(
                f"变异深度超限 ({eff_depth} > {self.policy.breakers.max_mutation_depth})，家族 '{eff_hid}' 已永久 FROZEN"
            )

        # 3) 每日 L1+ 试验上限熔断
        today = _utc_today_str(now_utc)
        daily_l1 = self.ledger.get_daily_l1_count(today)
        if daily_l1 >= self.policy.breakers.max_daily_l1_trials:
            self.trip(f"daily_l1_cap_reached({daily_l1}/{self.policy.breakers.max_daily_l1_trials})")
            raise CircuitBreakerTrippedError(self._trip_reason)

        # 4) 每日 Token 硬预算熔断
        daily_tok = self.ledger.get_daily_token_cost(today)
        if daily_tok >= self.policy.breakers.max_daily_tokens:
            self.trip(f"daily_token_cap_reached({daily_tok}/{self.policy.breakers.max_daily_tokens})")
            raise CircuitBreakerTrippedError(self._trip_reason)

        return eff_hid, eff_depth, fp

    def remaining_token_budget(self, *, now_utc: datetime | None = None) -> int:
        today = _utc_today_str(now_utc)
        used = self.ledger.get_daily_token_cost(today)
        return max(0, self.policy.breakers.max_daily_tokens - used)
