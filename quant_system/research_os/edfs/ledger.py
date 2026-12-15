"""EDFS Append-Only 无偏试验账本（严禁删除或覆盖，确保全局 DSR 分母零幸存者偏差）。"""

from __future__ import annotations

import csv
import json
import math
import os
import tempfile
import threading
from pathlib import Path
from typing import Any, Protocol

from quant_system.research_os.edfs.models import (
    CircuitBreakerTrippedError,
    DuplicateTrialIdError,
    FunnelStage,
    TrialRecord,
    TrialStatus,
    reentrant_file_lock,
)

LEDGER_COLUMNS: tuple[str, ...] = (
    "trial_id",
    "batch_id",
    "trigger_event",
    "hypothesis_id",
    "parent_trial_id",
    "mutation_depth",
    "max_stage_reached",
    "status",
    "kill_reason_code",
    "effective_n_weight",
    "sharpe_raw",
    "dsr_score",
    "token_cost",
    "timestamp_utc",
    "code_fingerprint",
)


def compute_effective_n_weight(
    *,
    max_stage_reached: FunnelStage | str,
    status: TrialStatus | str,
    mutation_depth: int,
    weight_l0_killed: float = 0.0,
    weight_l1_plus: float = 1.0,
    adaptive_mutation_penalty: float = 1.5,
) -> float:
    """严格计算单次试验对全局 DSR 分母 N 的无偏权重。

    - KILLED_L0（或未进入 L1）：0.0（纯语法/静态检查拦截，完全未触碰价格数据）
    - 进入 L1 及以上（含早停 KILLED_L1 / L2 / L3 / CANDIDATE_PAPER）：基础权重 1.0
    - mutation_depth >= 1（自适应路径依赖变异）：乘以 adaptive_mutation_penalty (默认 1.5)
    """
    st_val = status.value if isinstance(status, TrialStatus) else str(status)
    stg_val = max_stage_reached.value if isinstance(max_stage_reached, FunnelStage) else str(max_stage_reached)
    if st_val == TrialStatus.KILLED_L0.value or stg_val == FunnelStage.L0_STATIC.value:
        return round(float(weight_l0_killed), 4)
    base = float(weight_l1_plus)
    if int(mutation_depth) >= 1:
        base *= float(adaptive_mutation_penalty)
    return round(base, 4)


class TrialLedgerStore(Protocol):
    """Append-Only 账本接口，禁止提供 delete 或 update 方法。"""

    def append(self, record: TrialRecord) -> None: ...
    def has_trial_id(self, trial_id: str) -> bool: ...
    def has_active_reservation(self, trial_id: str) -> bool: ...
    def acquire_execution_slot(
        self,
        trial_id: str,
        date_utc: str,
        *,
        max_daily_l1: int,
        max_daily_tokens: int,
        effective_n_weight: float = 1.0,
        hypothesis_id: str = "",
        mutation_depth: int = 0,
    ) -> tuple[bool, str]: ...
    def reserve_stage_tokens(
        self,
        trial_id: str,
        date_utc: str,
        *,
        share_pct: float,
        max_daily_tokens: int,
        spent_so_far: int = 0,
    ) -> tuple[int, int]: ...
    def get_daily_reserved_tokens(self, date_utc: str, *, exclude_trial_id: str = "") -> int: ...
    def commit_and_release_reservation(self, record: TrialRecord) -> bool: ...
    def release_reservation(self, trial_id: str) -> None: ...
    def get_cumulative_effective_n(
        self,
        *,
        include_legacy_count: bool = True,
        exclude_trial_id: str = "",
    ) -> float: ...
    def get_daily_l1_count(self, date_utc: str) -> int: ...
    def get_daily_token_cost(self, date_utc: str) -> int: ...
    def get_family_max_depth(self, hypothesis_id: str) -> int: ...
    def is_family_frozen(self, hypothesis_id: str) -> bool: ...
    def resolve_lineage_by_fingerprint(self, code_fingerprint: str) -> tuple[str, int] | None: ...
    def resolve_lineage_by_parent(self, parent_trial_id: str) -> tuple[str, int] | None: ...


class AppendOnlyTrialLedger:
    """只追加（Append-Only）的 CSV 试验账本实现。

    特性：
    - 仅暴露 append() 与只读查询，彻底不提供 delete/update/truncate；
    - 跨进程可重入文件锁 + flush/fsync 保证并发与断电安全；
    - trial_id 全局唯一幂等防重（重复 append 为 no-op，绝不双计 N 或日次数）；
    - 默认计入 legacy_trials_path 历史试验（只计一次，绝不重复累加）；
    - 内置基于 code_fingerprint 与 parent_trial_id 的语义谱系反查，防“换皮改名”洗白变异深度；
    - 内置跨进程原子配额预占机制，消灭日 50 次与 Token 预算 TOCTOU 竞争条件。
    """

    def __init__(self, ledger_path: Path | str, *, legacy_trials_path: Path | str | None = None) -> None:
        self.ledger_path = Path(ledger_path)
        self.legacy_trials_path = Path(legacy_trials_path) if legacy_trials_path is not None else None
        self._lock = threading.RLock()
        self._file_lock_path = self.ledger_path.with_suffix(self.ledger_path.suffix + ".lock")
        self._reservations_path = self.ledger_path.with_suffix(self.ledger_path.suffix + ".reservations.json")
        self._ensure_header()

    def _ensure_header(self) -> None:
        with self._lock, reentrant_file_lock(self._file_lock_path):
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.ledger_path.exists() or self.ledger_path.stat().st_size == 0:
                with self.ledger_path.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=list(LEDGER_COLUMNS))
                    writer.writeheader()
                    f.flush()
                    os.fsync(f.fileno())

    def _read_all_unlocked(self) -> list[TrialRecord]:
        if not self.ledger_path.exists():
            return []
        out: list[TrialRecord] = []
        seen_ids: set[str] = set()
        with self.ledger_path.open("r", encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            for row in reader:
                tid = str((row or {}).get("trial_id") or "").strip()
                if not tid or tid in seen_ids:
                    continue
                seen_ids.add(tid)
                out.append(
                    TrialRecord(
                        trial_id=tid,
                        batch_id=str(row.get("batch_id") or ""),
                        trigger_event=str(row.get("trigger_event") or ""),
                        hypothesis_id=str(row.get("hypothesis_id") or ""),
                        parent_trial_id=str(row.get("parent_trial_id") or ""),
                        mutation_depth=int(float(row.get("mutation_depth") or 0)),
                        max_stage_reached=str(row.get("max_stage_reached") or "L0"),
                        status=str(row.get("status") or ""),
                        kill_reason_code=str(row.get("kill_reason_code") or ""),
                        effective_n_weight=float(row.get("effective_n_weight") or 0.0),
                        sharpe_raw=float(row["sharpe_raw"]) if row.get("sharpe_raw") not in (None, "") else None,
                        dsr_score=float(row["dsr_score"]) if row.get("dsr_score") not in (None, "") else None,
                        token_cost=int(float(row.get("token_cost") or 0)),
                        timestamp_utc=str(row.get("timestamp_utc") or ""),
                        code_fingerprint=str(row.get("code_fingerprint") or ""),
                    )
                )
        return out

    def _append_unlocked(self, record: TrialRecord) -> bool:
        tid = str(record.trial_id or "").strip()
        if not tid:
            raise ValueError("TrialRecord.trial_id 不能为空")
        self._ensure_header()
        existing = self._read_all_unlocked()
        if any(r.trial_id == tid for r in existing):
            # 幂等去重：相同 trial_id 重试/崩溃重放绝不重复记账
            return False

        row = {
            "trial_id": tid,
            "batch_id": record.batch_id,
            "trigger_event": record.trigger_event,
            "hypothesis_id": record.hypothesis_id,
            "parent_trial_id": record.parent_trial_id or "",
            "mutation_depth": int(record.mutation_depth),
            "max_stage_reached": record.max_stage_reached,
            "status": record.status,
            "kill_reason_code": record.kill_reason_code or "",
            "effective_n_weight": f"{float(record.effective_n_weight):.4f}",
            "sharpe_raw": "" if record.sharpe_raw is None else f"{float(record.sharpe_raw):.6f}",
            "dsr_score": "" if record.dsr_score is None else f"{float(record.dsr_score):.6f}",
            "token_cost": int(record.token_cost),
            "timestamp_utc": record.timestamp_utc,
            "code_fingerprint": record.code_fingerprint or "",
        }
        with self.ledger_path.open("a", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(LEDGER_COLUMNS))
            writer.writerow(row)
            f.flush()
            os.fsync(f.fileno())
        return True

    def append(self, record: TrialRecord) -> None:
        with self._lock, reentrant_file_lock(self._file_lock_path):
            self._append_unlocked(record)

    def read_all(self) -> list[TrialRecord]:
        with self._lock, reentrant_file_lock(self._file_lock_path):
            return self._read_all_unlocked()

    def _read_reservations_unlocked(self) -> dict[str, dict[str, Any]]:
        if not self._reservations_path.exists():
            return {}
        try:
            raw = json.loads(self._reservations_path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise CircuitBreakerTrippedError(
                f"corrupt_reservations_state({type(exc).__name__}): {self._reservations_path}"
            ) from exc
        if not isinstance(raw, dict):
            raise CircuitBreakerTrippedError(f"corrupt_reservations_state(not_dict): {self._reservations_path}")
        out: dict[str, dict[str, Any]] = {}
        for k, v in raw.items():
            if not isinstance(v, dict):
                raise CircuitBreakerTrippedError(f"corrupt_reservations_state(bad_entry): {self._reservations_path}")
            if "effective_n_weight" in v:
                w_raw = v["effective_n_weight"]
                if isinstance(w_raw, bool) or not isinstance(w_raw, (int, float)) or not math.isfinite(float(w_raw)) or float(w_raw) < 0.0:
                    raise CircuitBreakerTrippedError(
                        f"corrupt_reservations_state(bad_weight): {self._reservations_path}"
                    )
            out[str(k)] = dict(v)
        return out

    def _write_reservations_unlocked(self, data: dict[str, dict[str, Any]]) -> None:
        self._reservations_path.parent.mkdir(parents=True, exist_ok=True)
        encoded = json.dumps(data, ensure_ascii=False, indent=2)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self._reservations_path.parent,
                prefix=".edfs-res-",
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(encoded)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_path, self._reservations_path)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink(missing_ok=True)
                except OSError:
                    pass

    def has_trial_id(self, trial_id: str) -> bool:
        """检查 trial_id 是否已入账（含 KILLED_L0 等全部状态）。"""
        tid = str(trial_id or "").strip()
        if not tid:
            return False
        with self._lock, reentrant_file_lock(self._file_lock_path):
            return any(r.trial_id == tid for r in self._read_all_unlocked())

    def has_active_reservation(self, trial_id: str) -> bool:
        """检查 trial_id 是否存在活跃并发执行预占（先剔除已落账陈旧项）。"""
        tid = str(trial_id or "").strip()
        if not tid:
            return False
        with self._lock, reentrant_file_lock(self._file_lock_path):
            reservations = self._read_reservations_unlocked()
            if tid not in reservations:
                return False
            done_ids = {r.trial_id for r in self._read_all_unlocked()}
            return tid not in done_ids

    def acquire_execution_slot(
        self,
        trial_id: str,
        date_utc: str,
        *,
        max_daily_l1: int,
        max_daily_tokens: int,
        effective_n_weight: float = 1.0,
        hypothesis_id: str = "",
        mutation_depth: int = 0,
    ) -> tuple[bool, str]:
        """跨进程原子预占当日 L1+ 执行名额并持久化带 effective_n_weight 的 trial intent，防重放与硬中断漏计 N。"""
        tid = str(trial_id or "").strip()
        prefix = str(date_utc or "").strip()[:10]
        if not tid:
            raise ValueError("trial_id 不能为空")
        intent_weight = max(0.0, float(effective_n_weight))
        with self._lock, reentrant_file_lock(self._file_lock_path):
            records = self._read_all_unlocked()
            reservations = self._read_reservations_unlocked()
            # 清理已完成落账的残留预占
            done_ids = {r.trial_id for r in records}
            cleaned = False
            for stale_tid in list(reservations.keys()):
                if stale_tid in done_ids:
                    reservations.pop(stale_tid, None)
                    cleaned = True
            if cleaned:
                self._write_reservations_unlocked(reservations)

            # R3: 严禁重放已存在于账本（含 KILLED_L0/weight=0）或正在并发执行中的 trial_id
            if tid in done_ids:
                raise DuplicateTrialIdError(f"trial_id 已存在于账本记录，禁止重放执行: {tid}")
            if tid in reservations:
                raise DuplicateTrialIdError(f"trial_id 已存在活跃执行预占，禁止并发重复执行: {tid}")

            daily_l1 = sum(1 for r in records if r.timestamp_utc.startswith(prefix) and r.effective_n_weight > 0.0)
            reserved_l1 = sum(
                int(v.get("l1_slots", 0))
                for k, v in reservations.items()
                if k != tid and str(v.get("date_utc") or "").startswith(prefix)
            )
            if daily_l1 + reserved_l1 >= int(max_daily_l1):
                return False, f"daily_l1_cap_reached({daily_l1 + reserved_l1}/{int(max_daily_l1)})"

            daily_tok = sum(r.token_cost for r in records if r.timestamp_utc.startswith(prefix))
            reserved_tok = sum(
                int(v.get("reserved_tokens", 0))
                for k, v in reservations.items()
                if k != tid and str(v.get("date_utc") or "").startswith(prefix)
            )
            if daily_tok + reserved_tok >= int(max_daily_tokens):
                return False, f"daily_token_cap_reached({daily_tok + reserved_tok}/{int(max_daily_tokens)})"

            reservations[tid] = {
                "date_utc": prefix,
                "l1_slots": 1,
                "reserved_tokens": 0,
                "effective_n_weight": round(intent_weight, 4),
                "hypothesis_id": str(hypothesis_id or ""),
                "mutation_depth": int(mutation_depth),
            }
            self._write_reservations_unlocked(reservations)
            return True, "reserved"

    def reserve_stage_tokens(
        self,
        trial_id: str,
        date_utc: str,
        *,
        share_pct: float,
        max_daily_tokens: int,
        spent_so_far: int = 0,
    ) -> tuple[int, int]:
        """跨进程原子预留 L2/L3 阶段 Token 配额，防止并发试验共享花掉同一份剩余额度或对已入账 ID 继续烧钱。"""
        tid = str(trial_id or "").strip()
        if not tid:
            raise ValueError("trial_id 不能为空")
        prefix = str(date_utc or "").strip()[:10]
        spent = max(0, int(spent_so_far))
        with self._lock, reentrant_file_lock(self._file_lock_path):
            records = self._read_all_unlocked()
            reservations = self._read_reservations_unlocked()
            done_ids = {r.trial_id for r in records}
            cleaned = False
            for stale_tid in list(reservations.keys()):
                if stale_tid in done_ids:
                    reservations.pop(stale_tid, None)
                    cleaned = True
            if cleaned:
                self._write_reservations_unlocked(reservations)
            # R3: 若该 trial_id 在阶段推进期间已被其他并发实例写入账本，立即终止并拒绝烧 Token
            if tid in done_ids:
                raise DuplicateTrialIdError(f"trial_id 已在阶段间被写入账本，拒绝继续执行并消耗 Token: {tid}")

            daily_tok = sum(r.token_cost for r in records if r.timestamp_utc.startswith(prefix))
            other_reserved = sum(
                int(v.get("reserved_tokens", 0))
                for k, v in reservations.items()
                if k != tid and str(v.get("date_utc") or "").startswith(prefix)
            )
            remaining = max(0, int(max_daily_tokens) - daily_tok - other_reserved - spent)
            stage_cap = int(remaining * (float(share_pct) / 100.0)) if remaining > 0 else 0
            cur = dict(reservations.get(tid) or {"date_utc": prefix, "l1_slots": 1})
            cur["date_utc"] = prefix
            cur["reserved_tokens"] = spent + stage_cap
            reservations[tid] = cur
            self._write_reservations_unlocked(reservations)
            return remaining, stage_cap

    def get_daily_reserved_tokens(self, date_utc: str, *, exclude_trial_id: str = "") -> int:
        prefix = str(date_utc or "").strip()[:10]
        excl = str(exclude_trial_id or "").strip()
        if not prefix:
            return 0
        with self._lock, reentrant_file_lock(self._file_lock_path):
            reservations = self._read_reservations_unlocked()
            return sum(
                int(v.get("reserved_tokens", 0))
                for k, v in reservations.items()
                if k != excl and str(v.get("date_utc") or "").startswith(prefix)
            )

    def commit_and_release_reservation(self, record: TrialRecord) -> bool:
        """原子提交账本记录并释放预占槽位，返回是否实际插入新记录（False 表示 trial_id 重复被拒）。"""
        tid = str(record.trial_id or "").strip()
        with self._lock, reentrant_file_lock(self._file_lock_path):
            inserted = self._append_unlocked(record)
            if self._reservations_path.exists():
                reservations = self._read_reservations_unlocked()
                if tid in reservations:
                    reservations.pop(tid, None)
                    self._write_reservations_unlocked(reservations)
            return inserted

    def release_reservation(self, trial_id: str) -> None:
        """在预检失败或未落账提前终止时释放预占槽位。"""
        tid = str(trial_id or "").strip()
        if not tid:
            return
        with self._lock, reentrant_file_lock(self._file_lock_path):
            if self._reservations_path.exists():
                reservations = self._read_reservations_unlocked()
                if tid in reservations:
                    reservations.pop(tid, None)
                    self._write_reservations_unlocked(reservations)

    def _count_legacy_trials_unlocked(self) -> int:
        if not self.legacy_trials_path or not self.legacy_trials_path.exists():
            return 0
        with self.legacy_trials_path.open("r", encoding="utf-8", errors="ignore", newline="") as f:
            non_empty = sum(1 for row in csv.reader(f) if any(str(c).strip() for c in row))
        return max(0, non_empty - 1)

    def get_cumulative_effective_n(
        self,
        *,
        include_legacy_count: bool = True,
        exclude_trial_id: str = "",
    ) -> float:
        """计算全局累计有效试验次数 N = 已落账权 + 活跃/硬中断未落账 trial intent 权 (+ legacy)，同一 trial_id 绝不双计。"""
        excl = str(exclude_trial_id or "").strip()
        with self._lock, reentrant_file_lock(self._file_lock_path):
            records = self._read_all_unlocked()
            done_ids = {r.trial_id for r in records}
            committed_n = sum(r.effective_n_weight for r in records)
            reservations = self._read_reservations_unlocked()
            pending_n = sum(
                max(0.0, float(v.get("effective_n_weight", 1.0)))
                for k, v in reservations.items()
                if k not in done_ids and (not excl or k != excl)
            )
            total = committed_n + pending_n
            if include_legacy_count:
                total += self._count_legacy_trials_unlocked()
            return round(float(total), 4)

    def get_daily_l1_count(self, date_utc: str) -> int:
        prefix = str(date_utc or "").strip()[:10]
        if not prefix:
            return 0
        cnt = 0
        for r in self.read_all():
            if r.timestamp_utc.startswith(prefix) and r.effective_n_weight > 0.0:
                cnt += 1
        return cnt

    def get_daily_token_cost(self, date_utc: str) -> int:
        prefix = str(date_utc or "").strip()[:10]
        if not prefix:
            return 0
        return sum(r.token_cost for r in self.read_all() if r.timestamp_utc.startswith(prefix))

    def get_family_max_depth(self, hypothesis_id: str) -> int:
        hid = str(hypothesis_id or "").strip()
        depths = [r.mutation_depth for r in self.read_all() if r.hypothesis_id == hid]
        return max(depths) if depths else -1

    def is_family_frozen(self, hypothesis_id: str) -> bool:
        hid = str(hypothesis_id or "").strip()
        return any(r.hypothesis_id == hid and r.status == TrialStatus.FROZEN.value for r in self.read_all())

    def resolve_lineage_by_fingerprint(self, code_fingerprint: str) -> tuple[str, int] | None:
        """若新假设与历史某试验语义指纹相同，返回其原属 (hypothesis_id, max_mutation_depth) 防换皮洗白。"""
        hit = self.resolve_lineage_families_by_fingerprint(code_fingerprint)
        if hit is None:
            return None
        return hit[0], hit[1]

    def resolve_lineage_families_by_fingerprint(self, code_fingerprint: str) -> tuple[str, int, set[str]] | None:
        """返回命中该语义指纹的原属家族、历史最大深度及全部历史关联家族集合。"""
        fp = str(code_fingerprint or "").strip()
        if not fp or fp == "empty":
            return None
        matches = [
            r
            for r in self.read_all()
            if r.code_fingerprint == fp and (r.effective_n_weight > 0.0 or r.status == TrialStatus.FROZEN.value)
        ]
        if not matches:
            return None
        orig_family = matches[0].hypothesis_id
        max_d = max(r.mutation_depth for r in matches)
        all_fams = {r.hypothesis_id for r in matches if r.hypothesis_id}
        return orig_family, max_d, all_fams

    def resolve_lineage_ancestry_families(self, parent_trial_id: str) -> set[str]:
        """收集沿 parent_trial_id 完整祖先链上的全部 hypothesis_id（含中间节点与根节点），防中间冻结被跳过。"""
        pid = str(parent_trial_id or "").strip()
        if not pid:
            return set()
        by_id = {r.trial_id: r for r in self.read_all()}
        cur = by_id.get(pid)
        fams: set[str] = set()
        visited: set[str] = set()
        while cur is not None and cur.trial_id not in visited:
            visited.add(cur.trial_id)
            if cur.hypothesis_id:
                fams.add(cur.hypothesis_id)
            if not cur.parent_trial_id:
                break
            cur = by_id.get(cur.parent_trial_id)
        return fams

    def resolve_lineage_by_parent(self, parent_trial_id: str) -> tuple[str, int] | None:
        """沿 parent_trial_id 链推导原属家族与真实变异深度（防调用方谎报 mutation_depth）。"""
        pid = str(parent_trial_id or "").strip()
        if not pid:
            return None
        by_id = {r.trial_id: r for r in self.read_all()}
        parent = by_id.get(pid)
        if parent is None:
            return None

        root = parent
        chain_steps = 1
        max_seen_depth = int(parent.mutation_depth)
        visited: set[str] = {parent.trial_id}
        cur = parent
        while cur.parent_trial_id and cur.parent_trial_id not in visited:
            nxt = by_id.get(cur.parent_trial_id)
            if nxt is None:
                break
            visited.add(nxt.trial_id)
            root = nxt
            chain_steps += 1
            max_seen_depth = max(max_seen_depth, int(nxt.mutation_depth))
            cur = nxt

        derived_depth = max(int(parent.mutation_depth) + 1, chain_steps, max_seen_depth + 1)
        return root.hypothesis_id, derived_depth
