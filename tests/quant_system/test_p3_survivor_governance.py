"""PrismQuant Phase III Lane 2：10 条先验假说扩容 + 诚实多重检验计数 + EDFS 试错记账 + Fail-Closed 幸存者影跑晋级桥测试。"""

from __future__ import annotations

import copy
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.research_os import hypothesis_registry as hr_mod
from quant_system.research_os.data_warehouse import warehouse_connection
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
    REQUIRED_PAPER_SOAK_DAYS,
    build_edfs_tasks_from_registry,
    load_hypothesis_registry,
    promote_survivor_to_shadow_proposal,
    record_audit_to_edfs_ledger,
    run_registry_falsification_audit,
    validate_hypothesis_entry,
)


def _seed_phase3_warehouse(
    db_path: Path,
    *,
    tradfi_bars: int = 300,
    crypto_1h_bars: int = 300,
    crypto_4h_bars: int = 340,
) -> None:
    """构建 100% 离线确定性 DuckDB：tradfi 1d (含避风港 SHY/IEF/TLT/GLD) + crypto 1h + crypto 4h (12 币)。"""
    rng = np.random.default_rng(2026121609)
    base_ts_tradfi = int(datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp())
    base_ts_c1h = int(datetime(2025, 10, 1, tzinfo=timezone.utc).timestamp())
    base_ts_c4h = int(datetime(2024, 8, 1, tzinfo=timezone.utc).timestamp())

    tradfi_syms = [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN",
        "SHY", "IEF", "TLT", "GLD",
    ]
    crypto_syms = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT",
        "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT",
        "LINKUSDT", "LTCUSDT", "DOTUSDT", "NEARUSDT",
    ]

    rows: list[tuple[Any, ...]] = []
    for idx, sym in enumerate(tradfi_syms):
        px = 80.0 + idx * 20.0
        is_haven = sym in {"SHY", "IEF", "TLT", "GLD"}
        vol_step = 0.003 if sym == "SHY" else (0.007 if is_haven else 0.012)
        drift = 0.00025 if sym == "SHY" else (0.00035 if is_haven else 0.00055)
        for i in range(tradfi_bars):
            o = px
            ret = drift + float(rng.normal(0.0, vol_step))
            c = max(2.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.002))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.002))))
            vol = 1_500_000.0 + float(rng.uniform(0.0, 350_000.0))
            rows.append((
                "tradfi", sym, "1d", base_ts_tradfi + i * 86400,
                o, h, lo, c, vol, vol * c, 1000, vol * 0.51, vol * 0.51 * c,
                0.0, 0.0, 0.0, 1.0, "offline_p3_tradfi",
            ))
            px = c

    for iv, step_sec, n_bars, base_ts in (
        ("1h", 3600, crypto_1h_bars, base_ts_c1h),
        ("4h", 14400, crypto_4h_bars, base_ts_c4h),
    ):
        for idx, sym in enumerate(crypto_syms):
            px = 30.0 + idx * 28.0
            oi_val = 2_200_000.0 + idx * 250_000.0
            drift = 0.0003 * (1 if idx % 2 == 0 else -0.4)
            for i in range(n_bars):
                o = px
                ret = drift + float(rng.normal(0.0, 0.011))
                c = max(1.0, o * math.exp(ret))
                h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.0025))))
                lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.0025))))
                vol = 6000.0 + float(rng.uniform(0.0, 2000.0))
                oi_val = max(120_000.0, oi_val * (1.0 + float(rng.normal(0.0002, 0.01))))
                fr = float(rng.normal(0.00010 * (idx - 5.5), 0.00006))
                rows.append((
                    "crypto", sym, iv, base_ts + i * step_sec,
                    o, h, lo, c, vol, vol * c, 260, vol * 0.52, vol * 0.52 * c,
                    oi_val, oi_val * c, fr, 1.02, f"offline_p3_crypto_{iv}",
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


def _make_stub_inst_report(
    *,
    preset: str,
    market: str,
    interval: str,
    rebalance_bars: int,
    vol_target_ann: float,
    execution_fee_mode: str,
    n_trials_audit: int,
    survived: bool = True,
    n_bars: int = 300,
    seed: int = 7,
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    base_ts = int(datetime(2024, 6, 1, tzinfo=timezone.utc).timestamp())
    step = 86400 if interval == "1d" else (14400 if interval == "4h" else 3600)
    rets = [float(x) for x in rng.normal(0.0004, 0.006, size=n_bars)]
    ts_list = [base_ts + i * step for i in range(n_bars)]
    return {
        "ok": True,
        "strategy_preset": preset,
        "market": market,
        "db_market": "tradfi" if market.startswith("tradfi") else "crypto",
        "interval": interval,
        "universe_size": 10,
        "aligned_bars": n_bars,
        "oos_split_idx": int(n_bars * 0.8),
        "oos_bars": n_bars - int(n_bars * 0.8),
        "fee_bps_one_way": 3.05 if execution_fee_mode == "maker_mixed" else (1.5 if market.startswith("tradfi") else 5.0),
        "execution_fee_mode": execution_fee_mode,
        "rebalance_bars": rebalance_bars,
        "vol_target_ann": vol_target_ann,
        "slippage_mult": 1.0,
        "summary": {
            "is_sharpe": 1.25 if survived else 0.15,
            "oos_sharpe": 0.96 if survived else -0.10,
            "oos_net_return_pct": 9.8 if survived else -3.2,
            "oos_max_dd_pct": 8.4 if survived else 29.0,
            "oos_calmar": 1.55 if survived else -0.12,
            "hrp_avg_effective_n": 6.1,
            "avg_safe_haven_weight": 0.325 if preset == "bridgewater_antonacci_allweather" else None,
            "bankrupt": False,
        },
        "dsr": {
            "dsr_prob": 0.86 if survived else 0.12,
            "dsr_pct": 86.0 if survived else 12.0,
            "n_trials": n_trials_audit,
            "verdict": "MODERATE_80" if survived else "UNRELIABLE_OVERFIT",
        },
        "cscv_pbo": {
            "ok": True,
            "pbo": 0.16 if survived else 0.62,
            "pbo_pct": 16.0 if survived else 62.0,
            "verdict": "ROBUST_LOW_PBO" if survived else "HIGH_OVERFIT_RISK",
        },
        "stress_2x": {
            "oos_net_return_pct": 6.4 if survived else -5.1,
            "oos_sharpe": 0.62 if survived else -0.42,
            "bankrupt": False,
            "passed": survived,
        },
        # 重型序列：仅内部 Multi-Pod 消费，必须彻底从 JSON 响应剥离
        "net_returns_series": rets,
        "timestamps_series": ts_list,
        "target_weights_history": [[0.1] * 10 for _ in range(n_bars)],
    }


def _make_valid_survived_inst_entry(
    hypothesis_id: str = "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
) -> dict[str, Any]:
    return {
        "hypothesis_id": hypothesis_id,
        "title_cn": "桥水全天候避风港与 Antonacci 双动量 HRP 组合",
        "title_en": "Bridgewater All-Weather Safe-Haven & Antonacci Dual Momentum HRP",
        "institution_lineage": "Bridgewater / Antonacci / AQR / López de Prado",
        "market_track": "tradfi",
        "universe": "tradfi_50",
        "interval": "1d",
        "evaluation_mode": "institutional_portfolio",
        "strategy_preset": "bridgewater_antonacci_allweather",
        "formula_or_factor": "bridgewater_antonacci_allweather",
        "rebalance_bars": 10,
        "vol_target_ann": 0.10,
        "execution_fee_mode": "taker",
        "verdict": "SURVIVED",
        "metrics": {
            "oos_sharpe": 0.96,
            "is_sharpe": 1.22,
            "oos_net_return_pct": 9.8,
            "oos_max_dd_pct": 8.4,
            "dsr_prob": 0.86,
            "dsr_pct": 86.0,
            "pbo": 0.16,
            "pbo_pct": 16.0,
            "stress_2x_oos_net_return_pct": 6.4,
            "stress_2x_passed": True,
            "bankrupt": False,
            "aligned_bars": 300,
            "execution_fee_mode": "taker",
            "rebalance_bars": 10,
            "vol_target_ann": 0.10,
            "avg_safe_haven_weight": 0.325,
        },
        "kill_checks": [
            {"metric": "oos_sharpe", "actual": 0.96, "threshold": 0.40, "op": ">=", "passed": True},
            {"metric": "dsr_prob", "actual": 0.86, "threshold": 0.50, "op": ">=", "passed": True},
            {"metric": "pbo", "actual": 0.16, "threshold": 0.35, "op": "<=", "passed": True},
            {"metric": "stress_2x_oos_net_return_pct", "actual": 6.4, "threshold": 0.0, "op": ">", "passed": True},
            {"metric": "oos_max_dd_pct", "actual": 8.4, "threshold": 15.0, "op": "<=", "passed": True},
        ],
        "failed_checks": [],
    }


def test_ten_hypotheses_schema_new_fields_validation_and_edfs_l0() -> None:
    """验证 14 条假说 Schema（含既有 12 条完整保留 + H_MS08/H_MS09）、H_MS04/H_MS05 精确配置、新字段边界校验与 EDFS L0 全通。"""
    hyps = load_hypothesis_registry()
    assert len(hyps) == 14
    by_id = {h.hypothesis_id: h for h in hyps}

    # 按赛道与模式计数核对
    assert sum(1 for h in hyps if h.market_track == "crypto") == 5
    assert sum(1 for h in hyps if h.market_track == "tradfi") == 7
    assert sum(1 for h in hyps if h.market_track == "prediction") == 1
    assert sum(1 for h in hyps if h.market_track == "tradfi_shadow_perp") == 1
    assert sum(1 for h in hyps if h.evaluation_mode == "institutional_portfolio") == 8
    assert all(1 <= h.free_params <= 4 for h in hyps)

    # H_MS04 精准契约
    h4 = by_id["H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META"]
    assert h4.institution_lineage == "López de Prado / Wintermute / Crypto Desk"
    assert h4.market_track == "crypto"
    assert h4.universe == "crypto_broad"
    assert h4.interval == "4h"
    assert h4.evaluation_mode == "institutional_portfolio"
    assert h4.strategy_preset == "lopez_meta_crypto_carry_trend"
    assert h4.formula_or_factor == "lopez_meta_crypto_carry_trend"
    assert h4.free_params == 4
    assert h4.rebalance_bars == 4
    assert h4.vol_target_ann == pytest.approx(0.12)
    assert h4.execution_fee_mode == "maker_mixed"
    assert h4.load_limit == 4500
    assert h4.expected_half_life_bars == 12
    assert h4.forward_horizon == 4
    assert h4.min_symbols == 12
    assert h4.min_bars_per_symbol == 300
    assert h4.kill_criteria["min_oos_sharpe"] == pytest.approx(0.40)
    assert h4.kill_criteria["min_dsr_prob"] == pytest.approx(0.50)
    assert h4.kill_criteria["max_pbo"] == pytest.approx(0.35)
    assert h4.kill_criteria["require_stress_2x_positive"] is True
    assert h4.kill_criteria["max_oos_dd_pct"] == pytest.approx(25.0)
    d4 = h4.to_dict()
    assert d4["rebalance_bars"] == 4
    assert d4["vol_target_ann"] == pytest.approx(0.12)
    assert d4["execution_fee_mode"] == "maker_mixed"

    # H_MS05 精准契约
    h5 = by_id["H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"]
    assert h5.institution_lineage == "Bridgewater / Antonacci / AQR / López de Prado"
    assert h5.market_track == "tradfi"
    assert h5.universe == "tradfi_50"
    assert h5.interval == "1d"
    assert h5.evaluation_mode == "institutional_portfolio"
    assert h5.strategy_preset == "bridgewater_antonacci_allweather"
    assert h5.formula_or_factor == "bridgewater_antonacci_allweather"
    assert h5.free_params == 3
    assert h5.rebalance_bars == 10
    assert h5.vol_target_ann == pytest.approx(0.10)
    assert h5.execution_fee_mode == "taker"
    assert h5.load_limit == 4000
    assert h5.expected_half_life_bars == 20
    assert h5.forward_horizon == 5
    assert h5.min_symbols == 8
    assert h5.min_bars_per_symbol == 250
    assert h5.kill_criteria["min_oos_sharpe"] == pytest.approx(0.40)
    assert h5.kill_criteria["min_dsr_prob"] == pytest.approx(0.50)
    assert h5.kill_criteria["max_pbo"] == pytest.approx(0.35)
    assert h5.kill_criteria["require_stress_2x_positive"] is True
    assert h5.kill_criteria["max_oos_dd_pct"] == pytest.approx(15.0)

    # 既有 8 条保持向后兼容默认值
    h1 = by_id["H_MS01_AQR_MAN_HRP_VOL_TREND"]
    assert h1.rebalance_bars == 5
    assert h1.vol_target_ann == pytest.approx(0.12)
    assert h1.execution_fee_mode == "taker"

    # 新字段边界校验：越界与非法类型全部抛 ValueError
    base_raw: dict[str, Any] = {
        "hypothesis_id": "H_TEST_BOUNDS",
        "title_cn": "边界测试假说",
        "title_en": "Bounds Test",
        "market_track": "tradfi",
        "universe": "tradfi_50",
        "interval": "1d",
        "economic_mechanism": "测试参数范围边界校验",
        "counterparty": "静态配置资金",
        "required_data": ["rich_bars(tradfi,1d)"],
        "formula_or_factor": "residual_momentum",
        "signal_direction": 1,
        "expected_half_life_bars": 20,
        "free_params": 2,
        "kill_criteria": {"min_oos_sharpe": 0.4},
        "status": "READY_FOR_AUDIT",
    }
    for bad_rebal in (0, -3, 61, True, 4.5, "abc"):
        c = copy.deepcopy(base_raw)
        c["rebalance_bars"] = bad_rebal
        with pytest.raises(ValueError, match="rebalance_bars"):
            validate_hypothesis_entry(c)

    for bad_vol in (0.019, 0.61, -0.1, float("nan"), float("inf"), True, "high"):
        c = copy.deepcopy(base_raw)
        c["vol_target_ann"] = bad_vol
        with pytest.raises(ValueError, match="vol_target_ann"):
            validate_hypothesis_entry(c)

    for bad_fee in ("", "zero_fee", "maker_only", 123):
        c = copy.deepcopy(base_raw)
        c["execution_fee_mode"] = bad_fee
        with pytest.raises(ValueError, match="execution_fee_mode"):
            validate_hypothesis_entry(c)

    # 全部 14 条编译为 EDFS 任务并通过 L0 物理门禁
    tasks = build_edfs_tasks_from_registry(air_gap_mode=AirGapMode.ROLLING)
    assert len(tasks) == 14
    l0 = PrismQuantL0Adapter()
    for t in tasks:
        validate_hypothesis_task_strict(t, allow_none_params=False)
        res = l0.run(t, max_free_params=4)
        assert res.passed is True, f"{t.hypothesis_id}: {res.detail}"


def test_passthrough_params_honest_n_trials_audit_and_multipod_lightweight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 rebalance_bars/vol_target_ann/execution_fee_mode 精准透传、n_trials_audit 诚实累加与 Multi-Pod 零大矩阵泄漏。"""
    db_path = tmp_path / "p3_audit.duckdb"
    _seed_phase3_warehouse(db_path, tradfi_bars=280, crypto_1h_bars=220, crypto_4h_bars=320)

    # 预先写入 48 条 EDFS 历史有效试错记录（48 > 10*3 = 30），核查 n_trials_audit 必须诚实取 >= 48
    ledger_path = tmp_path / "edfs_trials.csv"
    ledger = AppendOnlyTrialLedger(ledger_path)
    for i in range(48):
        ledger.append(
            TrialRecord(
                trial_id=f"hist_trial_{i:03d}",
                batch_id="hist_batch",
                trigger_event=TriggerEventType.MANUAL_HYPOTHESIS.value,
                hypothesis_id="H_HIST",
                parent_trial_id="",
                mutation_depth=0,
                max_stage_reached=FunnelStage.L3_REDTEAM.value,
                status=TrialStatus.KILLED_L3.value,
                kill_reason_code="KILLED_TEST",
                effective_n_weight=1.0,
                sharpe_raw=0.1,
                dsr_score=0.2,
                token_cost=0,
                timestamp_utc="2026-12-01T00:00:00Z",
                code_fingerprint=f"fp_{i:03d}",
            )
        )

    captured_bt_calls: list[dict[str, Any]] = []

    def _stub_bt(panel: Any, **kwargs: Any) -> dict[str, Any]:
        captured_bt_calls.append({"n_syms": len(panel), **kwargs})
        idx = len(captured_bt_calls)
        return _make_stub_inst_report(
            preset=str(kwargs["strategy_preset"]),
            market=str(kwargs["market"]),
            interval=str(kwargs["interval"]),
            rebalance_bars=int(kwargs["rebalance_bars"]),
            vol_target_ann=float(kwargs["vol_target_ann"]),
            execution_fee_mode=str(kwargs["execution_fee_mode"]),
            n_trials_audit=int(kwargs["n_trials_audit"]),
            survived=True,
            n_bars=300,
            seed=100 + idx,
        )

    captured_mp_calls: list[dict[str, Any]] = []

    def _stub_mp(pod_returns_map: Any, **kwargs: Any) -> dict[str, Any]:
        captured_mp_calls.append({"pods": list(pod_returns_map.keys()), **kwargs})
        return {
            "ok": True,
            "pod_ids": list(pod_returns_map.keys()),
            "diversification_ratio": 1.42,
            "avg_pod_weights": {pid: round(1.0 / len(pod_returns_map), 4) for pid in pod_returns_map},
            "pod_correlation_matrix": {
                pid: {pid2: (1.0 if pid == pid2 else 0.12) for pid2 in pod_returns_map}
                for pid in pod_returns_map
            },
            "summary": {
                "diversification_ratio": 1.42,
                "oos_sharpe": 1.28,
                "is_sharpe": 1.35,
                "oos_net_return_pct": 11.2,
                "oos_max_dd_pct": 6.5,
                "full_net_return_pct": 34.0,
                "full_max_dd_pct": 8.9,
            },
            "dsr": {"dsr_prob": 0.91, "dsr_pct": 91.0, "n_trials": kwargs.get("n_trials_audit")},
            "cscv_pbo": {"ok": True, "pbo": 0.12, "pbo_pct": 12.0, "verdict": "ROBUST_LOW_PBO"},
            # 故意混入重型序列验证消毒剥离
            "net_returns_series": [0.001] * 300,
            "timestamps_series": list(range(300)),
            "target_weights_history": [[0.2] * 5 for _ in range(300)],
        }

    monkeypatch.setattr(hr_mod, "run_institutional_portfolio_backtest", _stub_bt)
    monkeypatch.setattr(hr_mod, "run_multi_pod_risk_parity_allocator", _stub_mp)

    # 1) 不带历史大账本（空路径）单跑 1 条假说 -> 仍必须至少取 max(12, 14*3) == 42
    empty_ledger = tmp_path / "nonexistent_ledger.csv"
    single_audit = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=["H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"],
        ledger_path=empty_ledger,
    )
    assert single_audit["ok"] is True
    assert single_audit["n_trials_audit"] == 42
    assert not empty_ledger.exists()  # 只读核查绝不副作用创建账本文件
    assert captured_bt_calls[0]["n_trials_audit"] == 42
    assert captured_bt_calls[0]["rebalance_bars"] == 10
    assert captured_bt_calls[0]["vol_target_ann"] == pytest.approx(0.10)
    assert captured_bt_calls[0]["execution_fee_mode"] == "taker"
    m_single = single_audit["results"][0]["metrics"]
    assert m_single["execution_fee_mode"] == "taker"
    assert m_single["rebalance_bars"] == 10
    assert m_single["vol_target_ann"] == pytest.approx(0.10)
    assert m_single["avg_safe_haven_weight"] == pytest.approx(0.325)

    # 2) 带 48 条历史 EDFS 账本 + 全量机构假说 + include_multi_pod=True + record_edfs_ledger=True
    captured_bt_calls.clear()
    audit_full = run_registry_falsification_audit(
        warehouse_path=db_path,
        evaluation_mode="institutional_portfolio",
        include_multi_pod=True,
        record_edfs_ledger=True,
        ledger_path=ledger_path,
    )
    assert audit_full["ok"] is True
    assert audit_full["n_trials_audit"] == 48
    assert audit_full["summary"]["total"] == 8
    assert audit_full["summary"]["data_building"] == 1
    assert audit_full["summary"]["survived"] + audit_full["summary"]["falsified"] == 7

    # 精准透传核对（重点 H_MS04 与 H_MS05/H_MS07）
    by_preset_iv = {(c["strategy_preset"], c["interval"]): c for c in captured_bt_calls}
    c_ms04 = by_preset_iv[("lopez_meta_crypto_carry_trend", "4h")]
    assert c_ms04["rebalance_bars"] == 4
    assert c_ms04["vol_target_ann"] == pytest.approx(0.12)
    assert c_ms04["execution_fee_mode"] == "maker_mixed"
    assert c_ms04["n_trials_audit"] == 48

    c_ms05 = by_preset_iv[("bridgewater_antonacci_allweather", "1d")]
    assert c_ms05["rebalance_bars"] == 10
    assert c_ms05["vol_target_ann"] == pytest.approx(0.10)
    assert c_ms05["execution_fee_mode"] == "taker"
    assert c_ms05["n_trials_audit"] == 48

    # Multi-Pod 轻量摘要校验 & 严格禁止大序列泄漏（P2-1：仅 SURVIVED Pod 进入母组合，FALSIFIED 诚实进 excluded_pods）
    survived_ids = [
        r["hypothesis_id"]
        for r in audit_full["results"]
        if r.get("verdict") == "SURVIVED"
    ]
    falsified_ids = [
        r["hypothesis_id"]
        for r in audit_full["results"]
        if r.get("verdict") == "FALSIFIED"
    ]
    assert len(survived_ids) >= 6
    assert len(captured_mp_calls) == 1
    assert captured_mp_calls[0]["n_trials_audit"] == 48
    assert set(captured_mp_calls[0]["pods"]) == set(survived_ids)
    mp = audit_full["multi_pod_portfolio"]
    assert mp["ok"] is True
    assert set(mp["pod_ids"]) == set(survived_ids)
    assert {e["hypothesis_id"] for e in mp.get("excluded_pods", [])} == set(falsified_ids)
    assert mp["selection_sample_mode"] == "is_only"
    assert mp["summary"]["diversification_ratio"] == pytest.approx(1.42)
    assert mp["summary"]["oos_sharpe"] == pytest.approx(1.28)
    assert mp["dsr"]["dsr_prob"] == pytest.approx(0.91)
    assert mp["cscv_pbo"]["pbo"] == pytest.approx(0.12)

    serialized = json.dumps(audit_full, ensure_ascii=False)
    for forbidden in ("net_returns_series", "timestamps_series", "target_weights_history"):
        assert forbidden not in serialized

    # EDFS 账本记录统计（48 原有 + 7 新记录 = 55；H_MS09 DATA_BUILDING 跳过记账）
    edfs_stat = audit_full["edfs_ledger_recorded"]
    assert edfs_stat["ok"] is True
    assert edfs_stat["recorded"] == 7
    assert edfs_stat["skipped_duplicate"] == 0
    assert edfs_stat["cumulative_effective_n"] == pytest.approx(55.0)


def test_edfs_ledger_recording_skips_data_building_and_is_idempotent(tmp_path: Path) -> None:
    """验证 record_audit_to_edfs_ledger 跳过 DATA_BUILDING、确定性幂等去重、跨日/变样本量可正常累加。"""
    ledger_path = tmp_path / "edfs_idempotent.csv"
    audit_report = {
        "ok": True,
        "audit_utc": "2026-12-16T12:00:00Z",
        "results": [
            {
                "hypothesis_id": "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
                "evaluation_mode": "institutional_portfolio",
                "strategy_preset": "bridgewater_antonacci_allweather",
                "formula_or_factor": "bridgewater_antonacci_allweather",
                "verdict": "SURVIVED",
                "metrics": {"aligned_bars": 300, "oos_sharpe": 0.95, "dsr_prob": 0.85},
                "failed_checks": [],
            },
            {
                "hypothesis_id": "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
                "evaluation_mode": "institutional_portfolio",
                "strategy_preset": "lopez_meta_crypto_carry_trend",
                "formula_or_factor": "lopez_meta_crypto_carry_trend",
                "verdict": "FALSIFIED",
                "metrics": {"aligned_bars": 340, "oos_sharpe": 0.12, "dsr_prob": 0.21},
                "failed_checks": ["oos_sharpe (0.12) < 0.40"],
            },
            {
                "hypothesis_id": "H_GS04_TRADFI_OPRA_SKEW_DEFENSE",
                "evaluation_mode": "cross_sectional",
                "formula_or_factor": "opra_skew_gex_defense",
                "verdict": "DATA_BUILDING",
                "metrics": {"opra_days": 6},
                "failed_checks": [],
            },
        ],
    }

    # 首次写入：仅录 2 条（跳过 DATA_BUILDING）
    r1 = record_audit_to_edfs_ledger(audit_report, ledger_path=ledger_path)
    assert r1["ok"] is True
    assert r1["recorded"] == 2
    assert r1["skipped_duplicate"] == 0
    assert r1["cumulative_effective_n"] == pytest.approx(2.0)

    store = AppendOnlyTrialLedger(ledger_path)
    rows = store.read_all()
    assert len(rows) == 2
    by_hid = {r.hypothesis_id: r for r in rows}
    assert by_hid["H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"].status == TrialStatus.CANDIDATE_PAPER.value
    assert by_hid["H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META"].status == TrialStatus.KILLED_L3.value
    assert "H_GS04_TRADFI_OPRA_SKEW_DEFENSE" not in by_hid

    # 同一天同样本量重复写入 -> 100% 幂等去重，绝不双计
    r2 = record_audit_to_edfs_ledger(audit_report, ledger_path=ledger_path)
    assert r2["ok"] is True
    assert r2["recorded"] == 0
    assert r2["skipped_duplicate"] == 2
    assert r2["cumulative_effective_n"] == pytest.approx(2.0)

    # 数据增长导致 aligned_bars 变化 -> 诚实计入新试验
    audit_next = copy.deepcopy(audit_report)
    audit_next["results"][0]["metrics"]["aligned_bars"] = 305
    r3 = record_audit_to_edfs_ledger(audit_next, ledger_path=ledger_path)
    assert r3["ok"] is True
    assert r3["recorded"] == 1
    assert r3["skipped_duplicate"] == 1
    assert r3["cumulative_effective_n"] == pytest.approx(3.0)


def test_fail_closed_survivor_promotion_blocks_all_forgeries_and_writes_paper_only(
    tmp_path: Path,
) -> None:
    """Fail-Closed 红队测试：拦截 FALSIFIED / DATA_BUILDING / 伪造 SURVIVED 各类篡改；真 SURVIVED 仅产 paper_only 草案。"""
    proposals_path = tmp_path / "survivor_shadow_proposals.json"
    valid_entry = _make_valid_survived_inst_entry()

    # 1) FALSIFIED 被严拒
    falsified = copy.deepcopy(valid_entry)
    falsified["verdict"] = "FALSIFIED"
    res = promote_survivor_to_shadow_proposal(falsified, proposals_path=proposals_path)
    assert res["ok"] is False and res["error"] == "FAIL_CLOSED_NOT_SURVIVED"

    # 2) DATA_BUILDING 被严拒
    building = copy.deepcopy(valid_entry)
    building["verdict"] = "DATA_BUILDING"
    res = promote_survivor_to_shadow_proposal(building, proposals_path=proposals_path)
    assert res["ok"] is False and res["error"] == "FAIL_CLOSED_NOT_SURVIVED"

    # 3) 伪造 SURVIVED 但 kill_checks 为空或含未通过项（含非布尔 truthy 绕过尝试）
    for bad_checks in (
        [],
        [{"metric": "oos_sharpe", "passed": True}, {"metric": "pbo", "passed": False}],
        [{"metric": "oos_sharpe", "passed": "true"}],
    ):
        forged = copy.deepcopy(valid_entry)
        forged["kill_checks"] = bad_checks
        res = promote_survivor_to_shadow_proposal(forged, proposals_path=proposals_path)
        assert res["ok"] is False and res["error"] == "FAIL_CLOSED_NOT_SURVIVED"

    # 4) 伪造 SURVIVED 但 failed_checks 非空或缺失
    for bad_failed in (["pbo (0.45) > 0.35"], None):
        forged = copy.deepcopy(valid_entry)
        if bad_failed is None:
            forged.pop("failed_checks")
        else:
            forged["failed_checks"] = bad_failed
        res = promote_survivor_to_shadow_proposal(forged, proposals_path=proposals_path)
        assert res["ok"] is False and res["error"] == "FAIL_CLOSED_NOT_SURVIVED"

    # 5) 伪造 SURVIVED 但 metrics.bankrupt = True
    bankrupt_entry = copy.deepcopy(valid_entry)
    bankrupt_entry["metrics"]["bankrupt"] = True
    res = promote_survivor_to_shadow_proposal(bankrupt_entry, proposals_path=proposals_path)
    assert res["ok"] is False and res["error"] == "FAIL_CLOSED_NOT_SURVIVED"

    # 6) institutional_portfolio 伪造 SURVIVED 但缺失 stress_2x_passed / pbo / dsr_prob 或 NaN
    for patch in (
        {"stress_2x_passed": False},
        {"stress_2x_passed": "yes"},
        {"pbo": None},
        {"pbo": float("nan")},
        {"dsr_prob": None},
        {"dsr_prob": float("inf")},
    ):
        forged = copy.deepcopy(valid_entry)
        forged["metrics"].update(patch)
        res = promote_survivor_to_shadow_proposal(forged, proposals_path=proposals_path)
        assert res["ok"] is False and res["error"] == "FAIL_CLOSED_NOT_SURVIVED", f"should reject {patch}"

    # 以上任何失败均绝不落盘
    assert not proposals_path.exists()

    # 7) 真 SURVIVED 顺利通过并原子写入 paper_only 草案
    ok_res = promote_survivor_to_shadow_proposal(valid_entry, proposals_path=proposals_path)
    assert ok_res["ok"] is True
    assert ok_res["paper_only"] is True
    assert ok_res["live_unlock_allowed"] is False
    assert ok_res["status"] == "PENDING_PAPER_SOAK"
    assert ok_res["required_paper_days"] == REQUIRED_PAPER_SOAK_DAYS == 90
    assert ok_res["updated_existing"] is False
    assert ok_res["total_proposals"] == 1

    prop = ok_res["proposal"]
    assert prop["hypothesis_id"] == valid_entry["hypothesis_id"]
    assert prop["paper_only"] is True
    assert prop["live_unlock_allowed"] is False
    assert prop["status"] == "PENDING_PAPER_SOAK"
    assert prop["required_paper_days"] == 90
    assert proposals_path.is_file()

    disk_data = json.loads(proposals_path.read_text(encoding="utf-8"))
    assert isinstance(disk_data, list) and len(disk_data) == 1
    assert disk_data[0]["paper_only"] is True
    assert disk_data[0]["live_unlock_allowed"] is False

    # 8) 同一 hypothesis_id 幂等更新（不产生重复行，保留 created_utc）
    first_created = disk_data[0]["created_utc"]
    updated_entry = copy.deepcopy(valid_entry)
    updated_entry["metrics"]["oos_sharpe"] = 1.12
    ok_res2 = promote_survivor_to_shadow_proposal(updated_entry, proposals_path=proposals_path)
    assert ok_res2["ok"] is True
    assert ok_res2["updated_existing"] is True
    assert ok_res2["total_proposals"] == 1
    assert ok_res2["proposal"]["created_utc"] == first_created
    assert ok_res2["proposal"]["metrics_snapshot"]["oos_sharpe"] == pytest.approx(1.12)


def test_real_engine_end_to_end_h_ms04_h_ms05_multipod_and_edfs_ledger(tmp_path: Path) -> None:
    """不打任何 mock：端到端直连真实引擎实跑 H_MS04 (4h maker_mixed) + H_MS05 (All-Weather) + Multi-Pod + EDFS 记账。"""
    db_path = tmp_path / "p3_e2e.duckdb"
    ledger_path = tmp_path / "p3_e2e_ledger.csv"
    _seed_phase3_warehouse(db_path, tradfi_bars=300, crypto_1h_bars=240, crypto_4h_bars=340)

    audit = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=[
            "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
            "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
        ],
        include_multi_pod=True,
        record_edfs_ledger=True,
        ledger_path=ledger_path,
    )
    assert audit["ok"] is True
    assert audit["n_trials_audit"] >= 30
    assert audit["summary"]["total"] == 2
    assert audit["summary"]["data_building"] == 0

    by_id = {r["hypothesis_id"]: r for r in audit["results"]}
    r4 = by_id["H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META"]
    r5 = by_id["H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM"]
    assert r4["verdict"] in {"SURVIVED", "FALSIFIED"}
    assert r5["verdict"] in {"SURVIVED", "FALSIFIED"}

    assert r4["metrics"]["execution_fee_mode"] == "maker_mixed"
    assert r4["metrics"]["fee_bps_one_way"] == pytest.approx(3.05)
    assert r4["metrics"]["rebalance_bars"] == 4
    assert r4["metrics"]["vol_target_ann"] == pytest.approx(0.12)

    assert r5["metrics"]["execution_fee_mode"] == "taker"
    assert r5["metrics"]["fee_bps_one_way"] == pytest.approx(1.5)
    assert r5["metrics"]["rebalance_bars"] == 10
    assert r5["metrics"]["vol_target_ann"] == pytest.approx(0.10)
    assert "avg_safe_haven_weight" in r5["metrics"]
    assert 0.0 <= float(r5["metrics"]["avg_safe_haven_weight"]) <= 1.0

    # 真实跨市场 Multi-Pod 母组合结果（P2-1 严格门禁：仅当两条假说均 SURVIVED 时才构建母组合，否则诚实拦截进 excluded_pods）
    mp = audit["multi_pod_portfolio"]
    survived_e2e = [r["hypothesis_id"] for r in (r4, r5) if r["verdict"] == "SURVIVED"]
    falsified_e2e = [r["hypothesis_id"] for r in (r4, r5) if r["verdict"] != "SURVIVED"]
    if len(survived_e2e) >= 2:
        assert mp["ok"] is True
        assert set(mp["pod_ids"]) == set(survived_e2e)
        assert math.isfinite(float(mp["summary"]["diversification_ratio"]))
        assert math.isfinite(float(mp["summary"]["oos_sharpe"]))
    else:
        assert mp["ok"] is False
        assert set(mp["pod_ids"]).issubset(set(survived_e2e))
        assert {e["hypothesis_id"] for e in mp.get("excluded_pods", [])} == set(falsified_e2e)

    # 彻底剥离大序列，零泄漏
    raw_json = json.dumps(audit, ensure_ascii=False)
    for forbidden in ("net_returns_series", "timestamps_series", "target_weights_history"):
        assert forbidden not in raw_json

    # EDFS 账本真实落盘 2 条
    edfs = audit["edfs_ledger_recorded"]
    assert edfs["ok"] is True
    assert edfs["recorded"] == 2
    assert edfs["skipped_duplicate"] == 0
    assert edfs["cumulative_effective_n"] == pytest.approx(2.0)

