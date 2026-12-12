"""EDFS Append-Only 无偏试验账本（严禁删除或覆盖，确保全局 DSR 分母零幸存者偏差）。"""

from __future__ import annotations

import csv
import os
import threading
from pathlib import Path
from typing import Protocol

from quant_system.research_os.edfs.models import FunnelStage, TrialRecord, TrialStatus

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
    def get_cumulative_effective_n(self) -> float: ...
    def get_daily_l1_count(self, date_utc: str) -> int: ...
    def get_daily_token_cost(self, date_utc: str) -> int: ...
    def get_family_max_depth(self, hypothesis_id: str) -> int: ...
    def is_family_frozen(self, hypothesis_id: str) -> bool: ...
    def resolve_lineage_by_fingerprint(self, code_fingerprint: str) -> tuple[str, int] | None: ...


class AppendOnlyTrialLedger:
    """只追加（Append-Only）的 CSV 试验账本实现。

    特性：
    - 仅暴露 append() 与只读查询，彻底不提供 delete/update/truncate；
    - 线程锁 + flush/fsync 保证并发与断电安全；
    - 独立维护 research/edfs_trials.csv，绝不篡改现有中文表头 research/trials.csv；
    - 内置基于 code_fingerprint 的语义谱系反查，防“换皮改名”洗白变异深度。
    """

    def __init__(self, ledger_path: Path | str, *, legacy_trials_path: Path | str | None = None) -> None:
        self.ledger_path = Path(ledger_path)
        self.legacy_trials_path = Path(legacy_trials_path) if legacy_trials_path is not None else None
        self._lock = threading.RLock()
        self._ensure_header()

    def _ensure_header(self) -> None:
        with self._lock:
            self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
            if not self.ledger_path.exists() or self.ledger_path.stat().st_size == 0:
                with self.ledger_path.open("w", encoding="utf-8", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=list(LEDGER_COLUMNS))
                    writer.writeheader()
                    f.flush()
                    os.fsync(f.fileno())

    def append(self, record: TrialRecord) -> None:
        row = {
            "trial_id": record.trial_id,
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
        with self._lock:
            self._ensure_header()
            with self.ledger_path.open("a", encoding="utf-8", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=list(LEDGER_COLUMNS))
                writer.writerow(row)
                f.flush()
                os.fsync(f.fileno())

    def read_all(self) -> list[TrialRecord]:
        with self._lock:
            if not self.ledger_path.exists():
                return []
            out: list[TrialRecord] = []
            with self.ledger_path.open("r", encoding="utf-8", newline="") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    if not row or not row.get("trial_id"):
                        continue
                    out.append(
                        TrialRecord(
                            trial_id=str(row.get("trial_id") or ""),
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

    def get_cumulative_effective_n(self, *, include_legacy_count: bool = False) -> float:
        total = sum(r.effective_n_weight for r in self.read_all())
        if include_legacy_count and self.legacy_trials_path and self.legacy_trials_path.exists():
            try:
                with self.legacy_trials_path.open("r", encoding="utf-8", errors="ignore", newline="") as f:
                    rows = sum(1 for _ in csv.reader(f)) - 1
                    total += max(0, rows)
            except Exception:
                pass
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
        fp = str(code_fingerprint or "").strip()
        if not fp or fp == "empty":
            return None
        matches = [r for r in self.read_all() if r.code_fingerprint == fp and r.effective_n_weight > 0.0]
        if not matches:
            return None
        orig_family = matches[0].hypothesis_id
        max_d = max(r.mutation_depth for r in matches)
        return orig_family, max_d
