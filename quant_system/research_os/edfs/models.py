"""PrismQuant EDFS (Event-Driven Falsification Scheduler) 核心数据模型与异常定义。"""

from __future__ import annotations

import ast
import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any


class SchedulerState(str, Enum):
    SLEEPING = "SLEEPING"
    TRIAGING = "TRIAGING"
    FUNNEL_RUNNING = "FUNNEL_RUNNING"
    TRIPPED = "TRIPPED"


class TriggerEventType(str, Enum):
    PAPER_DRIFT = "PAPER_DRIFT"              # P0: 模拟盘与回测偏差（最高优抢占）
    DATA_INGESTED = "DATA_INGESTED"          # P1: 新批次行情/财报/资金费率落盘
    REGIME_SHIFT = "REGIME_SHIFT"            # P1: 波动率或相关性换挡
    ALPHA_DECAY = "ALPHA_DECAY"              # P2: 观察池滚动 IC/胜率衰减
    MANUAL_HYPOTHESIS = "MANUAL_HYPOTHESIS"  # P2: 人工预注册新假设


class FunnelStage(str, Enum):
    L0_STATIC = "L0"
    L1_FAST_SCREEN = "L1"
    L2_ROBUSTNESS = "L2"
    L3_REDTEAM = "L3"


class TrialStatus(str, Enum):
    KILLED_L0 = "KILLED_L0"
    KILLED_L1 = "KILLED_L1"
    KILLED_L2 = "KILLED_L2"
    KILLED_L3 = "KILLED_L3"
    CANDIDATE_PAPER = "CANDIDATE_PAPER"
    FROZEN = "FROZEN"
    ABORTED_ERROR = "ABORTED_ERROR"


class AirGapMode(str, Enum):
    ARCHIVE = "archive"  # 历史归档模式：严格早于 holdout_seal_after_date (如 2025-01-01)
    ROLLING = "rolling"  # 实时滚动模式：严格留出尾部滚动窗口（适配 2026+ 实时行情）


class PolicyValidationError(ValueError):
    """EDFS 策略配置文件缺失关键字段或违反安全铁律时抛出。"""


class HoldoutAirGapError(PermissionError):
    """尝试在自动调度中访问封存留出集（2025+ 或滚动封存尾窗）时抛出。"""


class CircuitBreakerTrippedError(RuntimeError):
    """触发每日试验上限、Token 预算、变异深度冻结或连续报错熔断时抛出。"""


def canonical_code_fingerprint(strategy_code: str) -> str:
    """提取规范化 AST 语义指纹，防止通过改变量名/加注释“换皮”洗白变异深度。"""
    src = str(strategy_code or "").strip()
    if not src:
        return "empty"
    try:
        tree = ast.parse(src)
        # 剔除文档字符串与行号差异，仅保留结构化 AST 拓扑
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
                if (
                    node.body
                    and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)
                ):
                    node.body = node.body[1:]
        dumped = ast.dump(tree, include_attributes=False)
    except SyntaxError:
        dumped = " ".join(src.split())
    return hashlib.sha256(dumped.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class TriggerEvent:
    event_id: str
    event_type: TriggerEventType
    priority: int  # 0 最高，数值越大优先级越低
    timestamp_utc: datetime
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HypothesisTask:
    trial_id: str
    batch_id: str
    hypothesis_id: str
    trigger_event: TriggerEventType
    strategy_code: str
    params: dict[str, Any]
    data_end_date: str  # ISO 日期 YYYY-MM-DD，用于双轨气隙锁校验
    parent_trial_id: str | None = None
    mutation_depth: int = 0
    air_gap_mode: AirGapMode = AirGapMode.ARCHIVE
    data_path: str = ""
    reference_now_date: str | None = None  # 滚动轨测试/运行时可显式注入参考当日 ISO 日期


@dataclass(frozen=True)
class StageResult:
    stage: FunnelStage
    passed: bool
    kill_reason_code: str | None = None
    metrics: dict[str, float] = field(default_factory=dict)
    token_cost: int = 0
    detail: str = ""


@dataclass(frozen=True)
class TrialRecord:
    trial_id: str
    batch_id: str
    trigger_event: str
    hypothesis_id: str
    parent_trial_id: str
    mutation_depth: int
    max_stage_reached: str
    status: str
    kill_reason_code: str
    effective_n_weight: float
    sharpe_raw: float | None
    dsr_score: float | None
    token_cost: int
    timestamp_utc: str
    code_fingerprint: str = ""
