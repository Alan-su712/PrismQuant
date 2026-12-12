"""EDFS Phase 1 验收测试：策略强校验、Append-Only 无偏账本与防换皮谱系追踪。"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from quant_system.research_os.edfs.ledger import (
    AppendOnlyTrialLedger,
    compute_effective_n_weight,
)
from quant_system.research_os.edfs.models import (
    FunnelStage,
    PolicyValidationError,
    TrialRecord,
    TrialStatus,
    canonical_code_fingerprint,
)
from quant_system.research_os.edfs.policy import DEFAULT_POLICY_PATH, load_edfs_policy, parse_policy_dict
from quant_system.research_os.evidence_ledger import build_evidence_payload


def _make_record(
    trial_id: str,
    *,
    hypothesis_id: str = "H_demo",
    mutation_depth: int = 0,
    max_stage: FunnelStage = FunnelStage.L1_FAST_SCREEN,
    status: TrialStatus = TrialStatus.KILLED_L1,
    token_cost: int = 0,
    ts: str = "2026-12-12T06:00:00Z",
    code_fp: str = "",
) -> TrialRecord:
    w = compute_effective_n_weight(
        max_stage_reached=max_stage,
        status=status,
        mutation_depth=mutation_depth,
    )
    return TrialRecord(
        trial_id=trial_id,
        batch_id="batch_1",
        trigger_event="DATA_INGESTED",
        hypothesis_id=hypothesis_id,
        parent_trial_id="",
        mutation_depth=mutation_depth,
        max_stage_reached=max_stage.value,
        status=status.value,
        kill_reason_code="FEE_DRAG" if status == TrialStatus.KILLED_L1 else "",
        effective_n_weight=w,
        sharpe_raw=0.45,
        dsr_score=None,
        token_cost=token_cost,
        timestamp_utc=ts,
        code_fingerprint=code_fp,
    )


def test_default_policy_loads_cleanly() -> None:
    policy = load_edfs_policy(DEFAULT_POLICY_PATH)
    assert policy.mode == "event_driven_funnel"
    assert policy.allow_idle_polling is False
    assert policy.breakers.holdout_accessible_by_scheduler is False
    assert policy.breakers.holdout_seal_after_date == "2025-01-01"
    assert policy.breakers.max_daily_l1_trials == 50
    assert policy.breakers.max_mutation_depth == 2
    assert policy.breakers.max_daily_tokens == 5_000_000
    assert policy.breakers.max_consecutive_errors == 3
    assert policy.accounting.adaptive_mutation_penalty == 1.5


def test_policy_rejects_idle_polling_enabled() -> None:
    raw = yaml.safe_load(DEFAULT_POLICY_PATH.read_text(encoding="utf-8"))
    bad = copy.deepcopy(raw)
    bad["scheduler"]["allow_idle_polling"] = True
    with pytest.raises(PolicyValidationError, match="allow_idle_polling"):
        parse_policy_dict(bad)

    bad_airgap = copy.deepcopy(raw)
    bad_airgap["circuit_breakers"]["holdout_accessible_by_scheduler"] = True
    with pytest.raises(PolicyValidationError, match="holdout_accessible_by_scheduler"):
        parse_policy_dict(bad_airgap)

    bad_l1_llm = copy.deepcopy(raw)
    bad_l1_llm["funnel_quotas"]["L1_fast_screen"]["allow_llm"] = True
    with pytest.raises(PolicyValidationError, match="allow_llm"):
        parse_policy_dict(bad_l1_llm)


def test_ledger_append_only_integrity(tmp_path: Path) -> None:
    csv_path = tmp_path / "edfs_trials.csv"
    ledger = AppendOnlyTrialLedger(csv_path)

    # 绝不暴露任何删除或覆盖方法
    for forbidden in ("delete", "remove", "truncate", "update", "clear", "overwrite"):
        assert not hasattr(ledger, forbidden), f"Ledger must not expose {forbidden}()"

    for i in range(5):
        ledger.append(_make_record(f"t_{i}"))
        lines = [ln for ln in csv_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert len(lines) == 1 + (i + 1)

    assert len(ledger.read_all()) == 5


def test_ledger_weight_l0_killed_is_zero(tmp_path: Path) -> None:
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    rec = _make_record(
        "t_l0",
        max_stage=FunnelStage.L0_STATIC,
        status=TrialStatus.KILLED_L0,
        mutation_depth=2,
    )
    assert rec.effective_n_weight == 0.0
    ledger.append(rec)
    assert ledger.get_cumulative_effective_n() == 0.0
    assert ledger.get_daily_l1_count("2026-12-12") == 0


def test_ledger_weight_l1_killed_counts_one(tmp_path: Path) -> None:
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    rec = _make_record(
        "t_l1",
        max_stage=FunnelStage.L1_FAST_SCREEN,
        status=TrialStatus.KILLED_L1,
        mutation_depth=0,
    )
    assert rec.effective_n_weight == 1.0
    ledger.append(rec)
    assert ledger.get_cumulative_effective_n() == 1.0
    assert ledger.get_daily_l1_count("2026-12-12") == 1


def test_ledger_weight_adaptive_mutation_penalty(tmp_path: Path) -> None:
    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    rec_base = _make_record("t_base", mutation_depth=0, token_cost=1000)
    rec_mut1 = _make_record("t_m1", mutation_depth=1, max_stage=FunnelStage.L2_ROBUSTNESS, status=TrialStatus.KILLED_L2, token_cost=2500)
    rec_mut2 = _make_record("t_m2", mutation_depth=2, max_stage=FunnelStage.L3_REDTEAM, status=TrialStatus.KILLED_L3, token_cost=8000)
    assert rec_base.effective_n_weight == 1.0
    assert rec_mut1.effective_n_weight == 1.5
    assert rec_mut2.effective_n_weight == 1.5

    ledger.append(rec_base)
    ledger.append(rec_mut1)
    ledger.append(rec_mut2)
    assert ledger.get_cumulative_effective_n() == 4.0
    assert ledger.get_daily_l1_count("2026-12-12") == 3
    assert ledger.get_daily_token_cost("2026-12-12") == 11500
    assert ledger.get_family_max_depth("H_demo") == 2


def test_canonical_code_fingerprint_catches_cosmetic_reskin(tmp_path: Path) -> None:
    src_a = '"""Doc A"""\ndef signal(x):\n    # comment a\n    return x * 2 + 1\n'
    src_b = '"""Different Doc"""\ndef signal(x):\n    return (x * 2) + 1\n'
    fp_a = canonical_code_fingerprint(src_a)
    fp_b = canonical_code_fingerprint(src_b)
    assert fp_a == fp_b

    ledger = AppendOnlyTrialLedger(tmp_path / "edfs_trials.csv")
    ledger.append(_make_record("t_orig", hypothesis_id="H_fam_1", mutation_depth=1, code_fp=fp_a))
    lineage = ledger.resolve_lineage_by_fingerprint(fp_b)
    assert lineage == ("H_fam_1", 1)


def test_legacy_evidence_ledger_unbroken() -> None:
    payload = build_evidence_payload()
    assert payload.get("project") == "PrismQuant"
    assert payload["headline"]["hypotheses_total"] >= 35
    assert payload["headline"]["hypotheses_passed"] == 0
    assert payload["headline"]["logged_trials"] >= 7000
