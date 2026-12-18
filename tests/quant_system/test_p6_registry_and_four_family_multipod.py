"""PrismQuant Phase VI (A 路线) Lane 3：14 条预注册假说库 + 新引擎审计分发 + 四大家族正交 Multi-Pod 蓝图离线回归测试。"""

from __future__ import annotations

import copy
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.research_os.data_warehouse import (
    upsert_sec_structured_events,
    warehouse_connection,
)
from quant_system.research_os.edfs.adapters import PrismQuantL0Adapter
from quant_system.research_os.edfs.ledger import AppendOnlyTrialLedger
from quant_system.research_os.edfs.models import (
    AirGapMode,
    FunnelStage,
    TrialRecord,
    TrialStatus,
    TriggerEventType,
    validate_hypothesis_task_strict,
)
from quant_system.research_os.hypothesis_registry import (
    ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS,
    assess_hypothesis_data_readiness,
    build_edfs_tasks_from_registry,
    get_hypothesis_registry_snapshot,
    load_hypothesis_registry,
    run_registry_falsification_audit,
    validate_hypothesis_entry,
)
from quant_system.research_os.multi_pod_service import (
    build_orthogonal_dual_pod_blueprint,
    resolve_strategy_family,
)

FORBIDDEN_HEAVY_KEYS: tuple[str, ...] = (
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "equity_curve",
    "pod_weights_history",
    "aligned_timestamps",
    "target_weights_history",
)


def _seed_p6_four_family_warehouse(
    db_path: Path,
    *,
    tradfi_bars: int = 340,
    crypto_4h_bars: int = 420,
    crypto_1h_bars: int = 360,
) -> tuple[list[str], list[int]]:
    """构建 100% 离线确定性跨市场 DuckDB（美股日线 + 加密 4h/1h 含稳定正费率标的）。"""
    rng_us = np.random.default_rng(2026121701)
    rng_cr = np.random.default_rng(2026121799)

    base_ts_tradfi = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp())
    base_ts_crypto_4h = base_ts_tradfi + (tradfi_bars - 72) * 86400
    base_ts_crypto_1h = base_ts_tradfi + (tradfi_bars - 16) * 86400

    tradfi_syms = [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN", "META", "AMD",
        "SHY", "IEF", "TLT", "GLD",
    ]
    crypto_syms = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT",
        "ADAUSDT", "AVAXUSDT", "LINKUSDT", "SUIUSDT", "DOTUSDT", "LTCUSDT",
    ]

    tradfi_timestamps = [base_ts_tradfi + i * 86400 for i in range(tradfi_bars)]
    us_mkt_factor = 0.0005 + rng_us.normal(0.0, 0.009, size=tradfi_bars)
    rows: list[tuple[Any, ...]] = []

    for idx, sym in enumerate(tradfi_syms):
        is_safe = sym in {"SHY", "IEF", "TLT", "GLD"}
        px = 85.0 + idx * 15.0
        beta = 0.05 if sym == "SHY" else (0.12 if is_safe else 0.90 + 0.04 * (idx % 3))
        idio_vol = 0.0012 if sym == "SHY" else (0.0040 if is_safe else 0.0050)
        alpha = 0.00015 if is_safe else 0.00025 * (1.0 + 0.1 * (idx % 4))
        for i, ts in enumerate(tradfi_timestamps):
            o = px
            ret = alpha + beta * float(us_mkt_factor[i]) + float(rng_us.normal(0.0, idio_vol))
            c = max(2.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng_us.normal(0.0, 0.002))))
            lo = min(o, c) * (1.0 - abs(float(rng_us.normal(0.0, 0.002))))
            vol = 1_800_000.0 + float(rng_us.uniform(0.0, 300_000.0))
            rows.append((
                "tradfi", sym, "1d", ts,
                o, h, lo, c, vol, vol * c, 1200, vol * 0.51, vol * 0.51 * c,
                0.0, 0.0, 0.0, 1.0, "offline_p6_tradfi",
            ))
            px = c

    for interval, n_bars, step_sec, base_ts in (
        ("4h", crypto_4h_bars, 14400, base_ts_crypto_4h),
        ("1h", crypto_1h_bars, 3600, base_ts_crypto_1h),
    ):
        cr_mkt_factor = rng_cr.normal(0.00015, 0.007, size=n_bars)
        for idx, sym in enumerate(crypto_syms):
            px = 20.0 + idx * 32.0
            oi_val = 2_200_000.0 + idx * 200_000.0
            drift = 0.00035 if idx % 2 == 0 else -0.00015
            # 前 6 只标的保持持续正向资金费率，后 6 只低/负费率，构造清晰 Delta-Neutral Carry 分层
            fr_mean = 0.00038 + 0.00004 * idx if idx < 6 else -0.00005
            for i in range(n_bars):
                o = px
                ret = drift + 0.65 * float(cr_mkt_factor[i]) + float(rng_cr.normal(0.0, 0.0085))
                c = max(1.0, o * math.exp(ret))
                h = max(o, c) * (1.0 + abs(float(rng_cr.normal(0.0, 0.002))))
                lo = min(o, c) * (1.0 - abs(float(rng_cr.normal(0.0, 0.002))))
                vol = 6500.0 + float(rng_cr.uniform(0.0, 1800.0))
                oi_val = max(120_000.0, oi_val * (1.0 + float(rng_cr.normal(0.0002, 0.01))))
                fr = float(rng_cr.normal(fr_mean, 0.00004))
                rows.append((
                    "crypto", sym, interval, base_ts + i * step_sec,
                    o, h, lo, c, vol, vol * c, 320, vol * 0.52, vol * 0.52 * c,
                    oi_val, oi_val * c, fr, 1.01, f"offline_p6_crypto_{interval}",
                ))
                px = c

    with warehouse_connection(db_path) as con:
        con.executemany(
            """
            INSERT OR REPLACE INTO rich_bars (
                market, symbol, interval, ts, o, h, l, c, v, qv,
                trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    return tradfi_syms[:8], tradfi_timestamps


def _seed_sec_events(
    db_path: Path,
    symbols: list[str],
    tradfi_timestamps: list[int],
    *,
    count: int = 36,
) -> None:
    """向离线 DuckDB 写入严格 PIT（available_date = filed_date + 1）Form 4 与 8-K 结构化事件。"""
    records: list[dict[str, Any]] = []
    # 均匀分布在 IS 与 OOS 全样本窗口内（含重叠期），确保策略在 IS / OOS 与重叠期均触发事件持仓
    usable_indices = np.linspace(25, len(tradfi_timestamps) - 10, count, dtype=int)
    for idx, bar_i in enumerate(usable_indices):
        sym = symbols[idx % len(symbols)]
        dt_bar = datetime.fromtimestamp(int(tradfi_timestamps[int(bar_i)]), tz=timezone.utc)
        filed_dt = dt_bar - timedelta(days=1)
        filed_str = filed_dt.strftime("%Y-%m-%d")
        avail_str = dt_bar.strftime("%Y-%m-%d")
        is_form4 = (idx % 2 == 0)
        records.append({
            "symbol": sym,
            "form_type": "4" if is_form4 else "8-K",
            "filed_date": filed_str,
            "available_date": avail_str,
            "accession_no": f"0000999{idx:04d}-25-{int(bar_i):06d}",
            "event_type": "INSIDER_OPEN_BUY" if is_form4 else "EARNINGS_BEAT",
            "polarity": 1.0 if is_form4 else 0.7,
            "confidence": 0.95 if is_form4 else 0.85,
            "net_insider_usd": 450_000.0 + idx * 15_000.0 if is_form4 else 0.0,
            "insider_role": "CEO" if is_form4 else "",
            "extractor": "rule_deterministic",
            "summary": f"Offline PIT synthetic {'Form 4 open-market buy' if is_form4 else '8-K earnings beat'} for {sym}",
        })
    res = upsert_sec_structured_events(records, db_path=db_path)
    assert res.get("ok") is not False


def test_resolve_strategy_family_mapping_contract() -> None:
    """验证 6 个机构策略预设严格映射到明确的跨家族 strategy_family 标签。"""
    assert resolve_strategy_family("bridgewater_antonacci_allweather") == "TREND_ALLWEATHER"
    assert resolve_strategy_family("aqr_man_hrp_vol_trend") == "TREND_ALLWEATHER"
    assert resolve_strategy_family("twosigma_ortho_multi_alpha") == "ORTHO_EQUITY"
    assert resolve_strategy_family("lopez_meta_crypto_carry_trend") == "CRYPTO_META_CARRY"
    assert resolve_strategy_family("delta_neutral_funding_carry") == "DELTA_NEUTRAL_CARRY"
    assert resolve_strategy_family("sec_event_pead_insider") == "SEC_EVENT_ALPHA"


def test_fourteen_hypotheses_schema_h_ms08_h_ms09_preset_validation_and_edfs_l0(
    tmp_path: Path,
) -> None:
    """验证 14 条预注册假说、H_MS08/H_MS09 严苛 6 关标准、新预设/字段校验及全量 EDFS L0 物理门禁。"""
    hyps = load_hypothesis_registry()
    assert len(hyps) == 14
    by_id = {h.hypothesis_id: h for h in hyps}

    # 1) 合法策略预设集合已扩容至 6 个
    assert "delta_neutral_funding_carry" in ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS
    assert "sec_event_pead_insider" in ALLOWED_INSTITUTIONAL_STRATEGY_PRESETS
    snap = get_hypothesis_registry_snapshot(warehouse_path=tmp_path / "missing.duckdb")
    assert snap["total"] == 14
    assert "delta_neutral_funding_carry" in snap["institutional_presets"]
    assert "sec_event_pead_insider" in snap["institutional_presets"]

    # 2) 原有 12 条完整保留
    legacy_12 = {
        "H_GS01_CRYPTO_FUNDING_CROWDING",
        "H_GS02_CRYPTO_OI_DELEVERAGE",
        "H_GS03_TRADFI_VOL_MANAGED_MOM",
        "H_GS04_TRADFI_OPRA_SKEW_DEFENSE",
        "H_GS05_PRED_DERIBIT_MISPRICING",
        "H_MS01_AQR_MAN_HRP_VOL_TREND",
        "H_MS02_TWOSIGMA_ORTHO_MULTI_ALPHA",
        "H_MS03_LP_META_CRYPTO_CARRY_TREND",
        "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
        "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
        "H_MS06_TRADFI_SHADOW_PERP_L2_BASIS",
        "H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP",
    }
    assert legacy_12.issubset(by_id.keys())

    # 3) 第 13 条 H_MS08 精准契约与严苛 6 关 Kill Criteria
    h8 = by_id["H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY"]
    assert h8.evaluation_mode == "institutional_portfolio"
    assert h8.strategy_preset == "delta_neutral_funding_carry"
    assert h8.market_track == "crypto"
    assert h8.universe == "crypto_broad"
    assert h8.interval == "4h"
    assert h8.free_params == 4
    assert "Delta-neutral 1:1 spot-long + perpetual-short" in h8.economic_mechanism
    assert "Leveraged crypto retail long traders" in h8.counterparty
    assert h8.kill_criteria["min_oos_sharpe"] == pytest.approx(0.40)
    assert h8.kill_criteria["min_dsr_prob"] == pytest.approx(0.50)
    assert h8.kill_criteria["max_pbo"] == pytest.approx(0.35)
    assert h8.kill_criteria["require_stress_2x_positive"] is True
    assert float(h8.kill_criteria["max_oos_dd_pct"]) <= 25.0

    # 4) 第 14 条 H_MS09 精准契约与严苛 6 关 Kill Criteria
    h9 = by_id["H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER"]
    assert h9.evaluation_mode == "institutional_portfolio"
    assert h9.strategy_preset == "sec_event_pead_insider"
    assert h9.market_track == "tradfi"
    assert h9.universe == "tradfi_50"
    assert h9.interval == "1d"
    assert h9.free_params == 4
    assert h9.min_required_events == 20
    assert h9.to_dict()["min_required_events"] == 20
    assert "Strictly PIT (filed_date+1)" in h9.economic_mechanism
    assert "Slow institutional analyst coverage updates" in h9.counterparty
    assert h9.kill_criteria["min_oos_sharpe"] == pytest.approx(0.40)
    assert h9.kill_criteria["min_dsr_prob"] == pytest.approx(0.50)
    assert h9.kill_criteria["max_pbo"] == pytest.approx(0.35)
    assert h9.kill_criteria["require_stress_2x_positive"] is True
    assert float(h9.kill_criteria["max_oos_dd_pct"]) <= 25.0

    # 5) 校验器严格拦截未知 strategy_preset 与非法 min_required_events
    sample_raw: dict[str, Any] = {
        "hypothesis_id": "H_TEST_P6_VAL",
        "title_cn": "预设校验测试",
        "title_en": "Preset Validation Test",
        "market_track": "tradfi",
        "universe": "tradfi_50",
        "interval": "1d",
        "evaluation_mode": "institutional_portfolio",
        "strategy_preset": "sec_event_pead_insider",
        "economic_mechanism": "严格 PIT SEC 事件驱动机制校验",
        "counterparty": "信息反应滞后机构",
        "required_data": ["rich_bars(tradfi,1d)", "sec_structured_events"],
        "formula_or_factor": "sec_event_pead_insider",
        "signal_direction": 1,
        "expected_half_life_bars": 20,
        "free_params": 4,
        "kill_criteria": {"min_oos_sharpe": 0.40},
        "status": "READY_FOR_AUDIT",
    }
    parsed = validate_hypothesis_entry(sample_raw)
    assert parsed.min_required_events == 20

    bad_preset = copy.deepcopy(sample_raw)
    bad_preset["strategy_preset"] = "unknown_magic_alpha"
    with pytest.raises(ValueError, match="strategy_preset"):
        validate_hypothesis_entry(bad_preset)

    for bad_ev in (-1, True, 12.5, "20"):
        bad_raw = copy.deepcopy(sample_raw)
        bad_raw["min_required_events"] = bad_ev
        with pytest.raises(ValueError, match="min_required_events"):
            validate_hypothesis_entry(bad_raw)

    # 6) 全部 14 条编译为 EDFS HypothesisTask 并 100% 通过 L0 静态物理门禁
    tasks = build_edfs_tasks_from_registry(air_gap_mode=AirGapMode.ROLLING)
    assert len(tasks) == 14
    l0 = PrismQuantL0Adapter()
    for t in tasks:
        validate_hypothesis_task_strict(t, allow_none_params=False)
        res = l0.run(t, max_free_params=4)
        assert res.passed is True, f"{t.hypothesis_id} failed L0: {res.detail}"


def test_registry_audit_dispatches_h_ms08_and_h_ms09_real_engines_and_honest_trials(
    tmp_path: Path,
) -> None:
    """直连真实 Lane 1/Lane 2 引擎：验证 H_MS08 实跑、H_MS09 DATA_BUILDING -> 就绪实跑，以及 n_trials_audit 诚实累加。"""
    db_path = tmp_path / "p6_audit.duckdb"
    symbols, timestamps = _seed_p6_four_family_warehouse(db_path)

    # 1) 空事件库下审计 H_MS08 + H_MS09（无历史账本 -> n_trials_audit == 14 * 3 == 42）
    empty_ledger = tmp_path / "empty_edfs.csv"
    audit_before = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=[
            "H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY",
            "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER",
        ],
        ledger_path=empty_ledger,
    )
    assert audit_before["ok"] is True
    assert audit_before["n_trials_audit"] == 42
    assert not empty_ledger.exists()

    by_id = {r["hypothesis_id"]: r for r in audit_before["results"]}
    r8 = by_id["H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY"]
    assert r8["verdict"] in {"SURVIVED", "FALSIFIED"}
    assert r8["metrics"]["n_trials_audit"] == 42
    for key in ("oos_sharpe", "dsr_prob", "pbo", "stress_2x_oos_net_return_pct", "oos_max_dd_pct"):
        assert key in r8["metrics"] and r8["metrics"][key] is not None
        assert math.isfinite(float(r8["metrics"][key]))
    assert len(r8["kill_checks"]) >= 5

    r9_empty = by_id["H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER"]
    assert r9_empty["verdict"] == "DATA_BUILDING"
    assert r9_empty["status"] == "DATA_BUILDING"
    assert r9_empty["collected_events"] == 0
    assert r9_empty["required_events"] == 20

    # 2) 写入 36 条严格 PIT SEC 事件后，H_MS09 自动切换为 READY 并直连真实事件引擎执行 6 关审计
    _seed_sec_events(db_path, symbols, timestamps, count=36)
    hyps = {h.hypothesis_id: h for h in load_hypothesis_registry()}
    rd9 = assess_hypothesis_data_readiness(
        hyps["H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER"], warehouse_path=db_path
    )
    assert rd9["ready"] is True
    assert rd9["collected_events"] >= 20
    assert rd9["required_events"] == 20

    # 构造 52 条历史 EDFS 账本记录，验证 n_trials_audit 诚实取 max(42, 52) == 52
    ledger_path = tmp_path / "p6_edfs_ledger.csv"
    ledger = AppendOnlyTrialLedger(ledger_path)
    for i in range(52):
        ledger.append(
            TrialRecord(
                trial_id=f"p6_hist_{i:03d}",
                batch_id="p6_hist",
                trigger_event=TriggerEventType.MANUAL_HYPOTHESIS.value,
                hypothesis_id="H_HIST",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached=FunnelStage.L3_REDTEAM.value,
                status=TrialStatus.KILLED_L3.value,
                kill_reason_code="KILLED_TEST",
                effective_n_weight=1.0,
                sharpe_raw=0.08,
                dsr_score=0.15,
                token_cost=0,
                timestamp_utc="2026-12-17T00:00:00Z",
                code_fingerprint=f"p6_fp_{i:03d}",
            )
        )

    audit_after = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=["H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER"],
        ledger_path=ledger_path,
    )
    assert audit_after["ok"] is True
    assert audit_after["n_trials_audit"] == 52
    r9_ready = audit_after["results"][0]
    assert r9_ready["verdict"] in {"SURVIVED", "FALSIFIED"}
    assert r9_ready["metrics"]["n_trials_audit"] == 52
    for key in ("oos_sharpe", "dsr_prob", "pbo", "stress_2x_oos_net_return_pct", "oos_max_dd_pct"):
        assert key in r9_ready["metrics"] and r9_ready["metrics"][key] is not None
        assert math.isfinite(float(r9_ready["metrics"][key]))
    assert len(r9_ready["kill_checks"]) >= 5

    raw_json = json.dumps(audit_after, ensure_ascii=False)
    for bad_key in FORBIDDEN_HEAVY_KEYS:
        assert bad_key not in raw_json


def test_four_family_multipod_blueprint_graceful_skip_and_full_four_families(
    tmp_path: Path,
) -> None:
    """端到端离线验证四大家族正交 Multi-Pod：H_MS09 DATA_BUILDING 优雅跳过 -> 数据就绪后全家族去共线与 DR >= 1.0。"""
    db_path = tmp_path / "p6_multipod.duckdb"
    symbols, timestamps = _seed_p6_four_family_warehouse(db_path)

    # 场景 A：无 SEC 事件，H_MS09 优雅进入 skipped_pods，不影响其余 7 个 Pod（含 H_MS08）
    bp_partial = build_orthogonal_dual_pod_blueprint(
        warehouse_path=db_path,
        max_corr=0.55,
        ledger_path=tmp_path / "unused_edfs.csv",
    )
    assert bp_partial["ok"] is True, f"blueprint failed: {bp_partial}"
    assert bp_partial["paper_only"] is True
    assert bp_partial["live_unlock_allowed"] is False
    assert bp_partial["required_paper_days"] == 90
    assert bp_partial["n_trials_audit"] == 42

    assert "H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY" in bp_partial["candidate_pod_ids"]
    assert "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER" not in bp_partial["candidate_pod_ids"]
    skipped_ids = {s["hypothesis_id"]: s for s in bp_partial["skipped_pods"]}
    assert "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER" in skipped_ids
    assert skipped_ids["H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER"]["status"] == "DATA_BUILDING"
    assert skipped_ids["H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER"]["strategy_family"] == "SEC_EVENT_ALPHA"

    assert float(bp_partial["diversification_ratio"]) >= 1.0
    assert bp_partial["overlap_only_audit"]["ok"] is True
    assert float(bp_partial["overlap_only_audit"]["diversification_ratio"]) >= 1.0
    assert len(bp_partial["selected_families"]) >= 2
    for card in bp_partial["pod_details"]:
        assert card["strategy_family"] == resolve_strategy_family(card["strategy_preset"])

    # 场景 B：写入 >= 36 条严格 PIT SEC 事件，H_MS09 参与全量跨家族去共线与 DR >= 1.0 审计
    _seed_sec_events(db_path, symbols, timestamps, count=36)
    bp_full = build_orthogonal_dual_pod_blueprint(
        warehouse_path=db_path,
        max_corr=0.55,
        ledger_path=tmp_path / "unused_edfs.csv",
    )
    assert bp_full["ok"] is True, f"full four-family blueprint failed: {bp_full}"
    assert bp_full["paper_only"] is True
    assert bp_full["live_unlock_allowed"] is False
    assert bp_full["required_paper_days"] == 90
    assert bp_full["skipped_pods"] == []
    assert "H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY" in bp_full["candidate_pod_ids"]
    assert "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER" in bp_full["candidate_pod_ids"]
    # P0-Q2 严格证伪/偿付过滤：仅 SURVIVED 且未破产 Pod 进入 candidate_pod_ids，其余诚实记入 excluded_pods
    assert len(bp_full["candidate_pod_ids"]) + len(bp_full["excluded_pods"]) == 8
    assert len(bp_full["candidate_pod_ids"]) >= 2
    assert bp_full["selection_sample_mode"] == "is_only"
    assert bp_full["periods_per_year"] == pytest.approx(365.0)
    for excl in bp_full["excluded_pods"]:
        assert excl["verdict"] != "SURVIVED" or excl["bankrupt"] is True
        assert excl["hypothesis_id"] not in bp_full["candidate_pod_ids"]

    # 校验精选 Pod 卡片策略家族标签、selected_families 汇总、去共线相关性约束与 Choueifaty-Coignard DR >= 1.0
    selected = bp_full["selected_pod_ids"]
    assert len(selected) >= 2
    assert len(bp_full["selected_families"]) >= 2
    card_fams = list(dict.fromkeys(c["strategy_family"] for c in bp_full["pod_details"]))
    assert bp_full["selected_families"] == card_fams
    for card in bp_full["pod_details"]:
        assert card["strategy_family"] in {
            "TREND_ALLWEATHER",
            "ORTHO_EQUITY",
            "CRYPTO_META_CARRY",
            "DELTA_NEUTRAL_CARRY",
            "SEC_EVENT_ALPHA",
        }
        assert card["strategy_family"] == resolve_strategy_family(card["strategy_preset"])

    corr_mat = bp_full["pod_correlation_matrix"]
    for pi in selected:
        for pj in selected:
            r_ij = float(corr_mat[pi][pj])
            assert math.isfinite(r_ij)
            if pi != pj:
                assert abs(r_ij) <= 0.55 + 1e-4

    assert float(bp_full["diversification_ratio"]) >= 1.0
    assert bp_full["overlap_only_audit"]["ok"] is True
    assert float(bp_full["overlap_only_audit"]["diversification_ratio"]) >= 1.0

    weights = bp_full["current_causal_pod_weights"]
    assert set(weights.keys()) == set(selected)
    assert all(float(w) >= 0.0 for w in weights.values())
    assert sum(float(w) for w in weights.values()) == pytest.approx(1.0, abs=1e-3)

    # 严禁任何重型数组键泄漏
    raw_json = json.dumps(bp_full, ensure_ascii=False)
    for bad_key in FORBIDDEN_HEAVY_KEYS:
        assert bad_key not in raw_json, f"四大家族蓝图严禁泄漏重型数组键 {bad_key}"
