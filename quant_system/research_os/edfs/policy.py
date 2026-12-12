"""EDFS 策略配置加载器与强安全校验（严禁开启空转轮询或开放留出集访问）。"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from quant_system.paths import ROOT
from quant_system.research_os.edfs.models import PolicyValidationError

DEFAULT_POLICY_PATH = ROOT / "configs" / "scheduler_policy.yaml"


@dataclass(frozen=True)
class TriggerRule:
    priority: int
    cooldown_hours: float
    extra: dict[str, Any]


@dataclass(frozen=True)
class FunnelQuotas:
    l0_allow_llm: bool
    l0_max_free_params: int
    l0_timeout_sec: float
    l1_allow_llm: bool
    l1_fee_multiplier: float
    l1_min_trades: int
    l1_timeout_sec: float
    l2_allow_llm: bool
    l2_model_tier: str
    l2_token_share_pct: float
    l2_param_perturbation_pct: float
    l3_allow_llm: bool
    l3_model_tier: str
    l3_token_share_pct: float
    l3_slippage_multiplier: float
    l3_require_cross_market_blind_test: bool


@dataclass(frozen=True)
class AccountingPolicy:
    ledger_path: str
    legacy_trials_path: str
    append_only: bool
    weight_l0_killed: float
    weight_l1_plus: float
    adaptive_mutation_penalty: float


@dataclass(frozen=True)
class CircuitBreakerPolicy:
    max_daily_l1_trials: int
    max_mutation_depth: int
    max_daily_tokens: int
    max_consecutive_errors: int
    holdout_seal_after_date: str
    holdout_accessible_by_scheduler: bool
    rolling_holdout_days: int
    forbidden_holdout_path_markers: tuple[str, ...]


@dataclass(frozen=True)
class EDFSPolicy:
    mode: str
    allow_idle_polling: bool
    state_path: str
    triggers: dict[str, TriggerRule]
    funnel: FunnelQuotas
    accounting: AccountingPolicy
    breakers: CircuitBreakerPolicy


def _req_section(raw: dict[str, Any], key: str) -> dict[str, Any]:
    val = raw.get(key)
    if not isinstance(val, dict):
        raise PolicyValidationError(f"EDFS 配置缺少必填段: '{key}'")
    return val


def parse_policy_dict(raw: dict[str, Any]) -> EDFSPolicy:
    if not isinstance(raw, dict):
        raise PolicyValidationError("EDFS 配置根节点必须为 YAML 映射对象")

    sched = _req_section(raw, "scheduler")
    trigs_raw = _req_section(raw, "triggers")
    fq = _req_section(raw, "funnel_quotas")
    acc = _req_section(raw, "accounting")
    cb = _req_section(raw, "circuit_breakers")

    # 铁律 1：禁止开启空闲定时轮询
    allow_idle = bool(sched.get("allow_idle_polling", False))
    if allow_idle:
        raise PolicyValidationError("违反 EDFS 铁律：allow_idle_polling 必须为 false，严禁无新事件空转轮询")
    mode = str(sched.get("mode") or "").strip()
    if mode != "event_driven_funnel":
        raise PolicyValidationError(f"不支持的 scheduler.mode: {mode!r}，必须为 'event_driven_funnel'")

    # 触发器规则
    required_trigs = ("paper_drift", "data_ingested", "regime_shift", "alpha_decay")
    triggers: dict[str, TriggerRule] = {}
    for tk in required_trigs:
        if tk not in trigs_raw or not isinstance(trigs_raw[tk], dict):
            raise PolicyValidationError(f"triggers 缺少必填触发器配置: '{tk}'")
    for tk, tv in trigs_raw.items():
        if not isinstance(tv, dict):
            raise PolicyValidationError(f"trigger '{tk}' 必须为映射对象")
        triggers[str(tk).lower()] = TriggerRule(
            priority=int(tv.get("priority", 2)),
            cooldown_hours=max(0.0, float(tv.get("cooldown_hours", 0.0))),
            extra={k: v for k, v in tv.items() if k not in {"priority", "cooldown_hours"}},
        )
    if triggers["paper_drift"].priority != 0:
        raise PolicyValidationError("违反优先级铁律：paper_drift 必须为 P0 (priority=0)")

    # 漏斗配额校验：L0 / L1 严禁调用 LLM，L2 + L3 Token 占比和必须为 100
    l0 = _req_section(fq, "L0_static_gate")
    l1 = _req_section(fq, "L1_fast_screen")
    l2 = _req_section(fq, "L2_robustness_triage")
    l3 = _req_section(fq, "L3_redteam_torture")
    if bool(l0.get("allow_llm", False)) or bool(l1.get("allow_llm", False)):
        raise PolicyValidationError("违反零 Token 粗筛铁律：L0 与 L1 的 allow_llm 必须为 false")
    l2_share = float(l2.get("token_share_pct", 15.0))
    l3_share = float(l3.get("token_share_pct", 85.0))
    if l2_share < 0 or l3_share <= 0 or abs((l2_share + l3_share) - 100.0) > 1e-6:
        raise PolicyValidationError(f"L2({l2_share}%) + L3({l3_share}%) Token 配额占比必须等于 100%")

    funnel = FunnelQuotas(
        l0_allow_llm=False,
        l0_max_free_params=max(1, int(l0.get("max_free_params", 4))),
        l0_timeout_sec=max(0.5, float(l0.get("timeout_sec", 2.0))),
        l1_allow_llm=False,
        l1_fee_multiplier=max(1.0, float(l1.get("fee_multiplier", 1.5))),
        l1_min_trades=max(1, int(l1.get("min_trades", 30))),
        l1_timeout_sec=max(1.0, float(l1.get("timeout_sec", 10.0))),
        l2_allow_llm=bool(l2.get("allow_llm", True)),
        l2_model_tier=str(l2.get("model_tier") or "fast"),
        l2_token_share_pct=l2_share,
        l2_param_perturbation_pct=max(1.0, float(l2.get("param_perturbation_pct", 20.0))),
        l3_allow_llm=bool(l3.get("allow_llm", True)),
        l3_model_tier=str(l3.get("model_tier") or "frontier"),
        l3_token_share_pct=l3_share,
        l3_slippage_multiplier=max(1.0, float(l3.get("slippage_multiplier", 2.0))),
        l3_require_cross_market_blind_test=bool(l3.get("require_cross_market_blind_test", True)),
    )

    # 记账规范校验
    if not bool(acc.get("append_only", True)):
        raise PolicyValidationError("违反无偏记账铁律：accounting.append_only 必须为 true")
    w_l0 = float(acc.get("weight_l0_killed", 0.0))
    w_l1 = float(acc.get("weight_l1_plus", 1.0))
    mut_pen = float(acc.get("adaptive_mutation_penalty", 1.5))
    if w_l0 != 0.0:
        raise PolicyValidationError("weight_l0_killed 必须为 0.0（L0 未触碰价格数据，不污染 DSR 分母）")
    if w_l1 < 1.0 or mut_pen < 1.0:
        raise PolicyValidationError("weight_l1_plus 与 adaptive_mutation_penalty 均不得小于 1.0")

    accounting = AccountingPolicy(
        ledger_path=str(acc.get("ledger_path") or "research/edfs_trials.csv"),
        legacy_trials_path=str(acc.get("legacy_trials_path") or "research/trials.csv"),
        append_only=True,
        weight_l0_killed=w_l0,
        weight_l1_plus=w_l1,
        adaptive_mutation_penalty=mut_pen,
    )

    # 熔断器与气隙锁校验
    if bool(cb.get("holdout_accessible_by_scheduler", False)):
        raise PolicyValidationError("违反气隙锁铁律：holdout_accessible_by_scheduler 必须为 false")
    seal_date = str(cb.get("holdout_seal_after_date") or "").strip()
    try:
        date.fromisoformat(seal_date)
    except ValueError as exc:
        raise PolicyValidationError(f"holdout_seal_after_date 必须为合法 ISO 日期 YYYY-MM-DD，收到: {seal_date!r}") from exc

    max_l1 = int(cb.get("max_daily_l1_trials", 50))
    max_depth = int(cb.get("max_mutation_depth", 2))
    max_tok = int(cb.get("max_daily_tokens", 5_000_000))
    max_err = int(cb.get("max_consecutive_errors", 3))
    if max_l1 <= 0 or max_depth < 0 or max_tok <= 0 or max_err <= 0:
        raise PolicyValidationError("熔断阈值配置非法（必须为正数且 max_mutation_depth >= 0）")

    raw_markers = cb.get("forbidden_holdout_path_markers") or ["holdout", "2025_sealed", "sealed_oos"]
    markers = tuple(str(m).strip().lower() for m in raw_markers if str(m).strip())

    breakers = CircuitBreakerPolicy(
        max_daily_l1_trials=max_l1,
        max_mutation_depth=max_depth,
        max_daily_tokens=max_tok,
        max_consecutive_errors=max_err,
        holdout_seal_after_date=seal_date,
        holdout_accessible_by_scheduler=False,
        rolling_holdout_days=max(7, int(cb.get("rolling_holdout_days", 30))),
        forbidden_holdout_path_markers=markers,
    )

    return EDFSPolicy(
        mode=mode,
        allow_idle_polling=False,
        state_path=str(sched.get("state_path") or "runtime/research_os/edfs_state.json"),
        triggers=triggers,
        funnel=funnel,
        accounting=accounting,
        breakers=breakers,
    )


def load_edfs_policy(path: Path | str | None = None) -> EDFSPolicy:
    target = Path(path) if path is not None else DEFAULT_POLICY_PATH
    if not target.exists():
        raise PolicyValidationError(f"未找到 EDFS 配置文件: {target}")
    raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    return parse_policy_dict(raw)
