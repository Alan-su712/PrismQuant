"""PrismQuant 高盛 QIS Pillar 3：预注册经济学假说库 + EDFS 闭环 + API 路由全离线回归测试。"""

from __future__ import annotations

import copy
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.dashboard import routes_research_os
from quant_system.research_os.data_warehouse import (
    upsert_options_surface_snapshot,
    warehouse_connection,
)
from quant_system.research_os.edfs.adapters import PrismQuantL0Adapter
from quant_system.research_os.edfs.models import (
    AirGapMode,
    HypothesisTask,
    TriggerEventType,
    validate_hypothesis_task_strict,
)
from quant_system.research_os.hypothesis_registry import (
    DEFAULT_REGISTRY_PATH,
    OPRA_REQUIRED_DAYS,
    PreRegisteredHypothesis,
    assess_hypothesis_data_readiness,
    build_edfs_tasks_from_registry,
    load_hypothesis_registry,
    run_registry_falsification_audit,
    validate_hypothesis_entry,
)


def _seed_offline_warehouse(
    db_path: Path,
    *,
    opra_days: int = 6,
    crypto_bars: int = 200,
    tradfi_bars: int = 200,
) -> None:
    """构建 100% 离线合成 DuckDB：crypto 1h (8标的) + tradfi 1d (10标的) + OPRA 曲面快照。"""
    rng = np.random.default_rng(20261216)
    base_ts_crypto = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    base_ts_tradfi = int(datetime(2025, 1, 2, tzinfo=timezone.utc).timestamp())

    crypto_syms = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT",
        "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT",
    ]
    tradfi_syms = [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT",
        "AMZN", "META", "TSLA", "AMD", "AVGO",
    ]

    rows: list[tuple[Any, ...]] = []
    for idx, sym in enumerate(crypto_syms):
        px = 50.0 + idx * 35.0
        oi_val = 2_000_000.0 + idx * 300_000.0
        drift = 0.0004 * (1 if idx % 2 == 0 else -1)
        for i in range(crypto_bars):
            o = px
            ret = drift + float(rng.normal(0.0, 0.011))
            c = max(1.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.002))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.002))))
            vol = 4000.0 + float(rng.uniform(0.0, 1500.0))
            oi_val = max(100_000.0, oi_val * (1.0 + float(rng.normal(0.0005, 0.012))))
            fr = float(rng.normal(0.00015 * (idx - 3.5), 0.00008))
            rows.append((
                "crypto", sym, "1h", base_ts_crypto + i * 3600,
                o, h, lo, c, vol, vol * c, 180, vol * 0.52, vol * 0.52 * c,
                oi_val, oi_val * c, fr, 1.03, "offline_test_rich",
            ))
            px = c

    for idx, sym in enumerate(tradfi_syms):
        px = 100.0 + idx * 25.0
        drift = 0.0006 * (1 if idx < 5 else -0.5)
        for i in range(tradfi_bars):
            o = px
            ret = drift + float(rng.normal(0.0, 0.013))
            c = max(2.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.003))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.003))))
            vol = 1_500_000.0 + float(rng.uniform(0.0, 400_000.0))
            rows.append((
                "tradfi", sym, "1d", base_ts_tradfi + i * 86400,
                o, h, lo, c, vol, vol * c, 900, vol * 0.51, vol * 0.51 * c,
                0.0, 0.0, 0.0, 1.0, "offline_test_tradfi",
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

    base_day = datetime(2026, 2, 1, tzinfo=timezone.utc)
    for d in range(opra_days):
        day_str = (base_day + timedelta(days=d)).strftime("%Y-%m-%d")
        upsert_options_surface_snapshot(
            [
                {
                    "symbol": "SPY",
                    "as_of_date": day_str,
                    "spot": 580.0 + d,
                    "iv_30d": 0.16 + d * 0.002,
                    "iv_90d": 0.18,
                    "term_ratio_30_90": (0.16 + d * 0.002) / 0.18,
                    "skew_25d": 0.045,
                    "total_net_gex_m": 120.0 - d * 25.0,
                    "gamma_regime": "POSITIVE_PINNING" if d < 4 else "NEGATIVE_ACCELERATION",
                    "left_tail_prob": 0.03 + d * 0.004,
                    "n_contracts": 420,
                    "data_source": "offline_test_opra",
                },
                {
                    "symbol": "QQQ",
                    "as_of_date": day_str,
                    "spot": 495.0 + d,
                    "iv_30d": 0.21,
                    "iv_90d": 0.22,
                    "term_ratio_30_90": 0.954,
                    "skew_25d": 0.052,
                    "total_net_gex_m": 85.0 - d * 15.0,
                    "gamma_regime": "TRANSITION_ZONE",
                    "left_tail_prob": 0.04,
                    "n_contracts": 360,
                    "data_source": "offline_test_opra",
                },
            ],
            as_of_date=day_str,
            db_path=db_path,
        )


def test_default_hypothesis_registry_loads_and_validates_all_five() -> None:
    """默认 configs/hypothesis_registry.yaml 的 14 条跨机构预注册假说（5 高盛 QIS + 9 多私募融合）必须全量校验通过。"""
    assert DEFAULT_REGISTRY_PATH.is_file()
    hyps = load_hypothesis_registry()
    assert len(hyps) == 14
    assert all(isinstance(h, PreRegisteredHypothesis) for h in hyps)

    by_id = {h.hypothesis_id: h for h in hyps}
    expected = {
        "H_GS01_CRYPTO_FUNDING_CROWDING": ("crypto", "crypto_broad", "1h", "funding_carry_slow", 2),
        "H_GS02_CRYPTO_OI_DELEVERAGE": ("crypto", "crypto_broad", "1h", "oi_price_divergence_slow", 3),
        "H_GS03_TRADFI_VOL_MANAGED_MOM": ("tradfi", "tradfi_50", "1d", "residual_momentum", 3),
        "H_GS04_TRADFI_OPRA_SKEW_DEFENSE": ("tradfi", "tradfi_50", "1d", "opra_skew_gex_defense", 3),
        "H_GS05_PRED_DERIBIT_MISPRICING": ("prediction", "polymarket_route_a", "1h", "deribit_implied_vs_clob_mid", 2),
        "H_MS01_AQR_MAN_HRP_VOL_TREND": ("tradfi", "tradfi_50", "1d", "aqr_man_hrp_vol_trend", 3),
        "H_MS02_TWOSIGMA_ORTHO_MULTI_ALPHA": ("tradfi", "tradfi_50", "1d", "twosigma_ortho_multi_alpha", 3),
        "H_MS03_LP_META_CRYPTO_CARRY_TREND": ("crypto", "crypto_broad", "1h", "lopez_meta_crypto_carry_trend", 4),
        "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META": ("crypto", "crypto_broad", "4h", "lopez_meta_crypto_carry_trend", 4),
        "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM": ("tradfi", "tradfi_50", "1d", "bridgewater_antonacci_allweather", 3),
        "H_MS06_TRADFI_SHADOW_PERP_L2_BASIS": ("tradfi_shadow_perp", "tradfi_shadow_perp", "1d", "tradfi_shadow_perp_overnight_l2_basis", 3),
        "H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP": ("tradfi", "tradfi_50", "1d", "bridgewater_antonacci_allweather", 4),
        "H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY": ("crypto", "crypto_broad", "4h", "delta_neutral_funding_carry", 4),
        "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER": ("tradfi", "tradfi_50", "1d", "sec_event_pead_insider", 4),
    }
    assert set(by_id.keys()) == set(expected.keys())

    for hid, (track, univ, iv, factor, fparams) in expected.items():
        h = by_id[hid]
        assert h.market_track == track
        assert h.universe == univ
        assert h.interval == iv
        assert h.formula_or_factor == factor
        assert h.free_params == fparams
        assert 1 <= h.free_params <= 4
        assert h.signal_direction in {-1, 1}
        assert len(h.economic_mechanism) > 10
        assert len(h.counterparty) > 5
        assert len(h.required_data) >= 1
        assert isinstance(h.kill_criteria, dict) and len(h.kill_criteria) >= 1

    # 关键约束文案与门槛核对
    assert by_id["H_GS04_TRADFI_OPRA_SKEW_DEFENSE"].min_opra_days >= OPRA_REQUIRED_DAYS
    assert "60" in by_id["H_GS04_TRADFI_OPRA_SKEW_DEFENSE"].kill_criteria.get("rule_summary", "")
    assert by_id["H_GS05_PRED_DERIBIT_MISPRICING"].kill_criteria.get("require_online_brier_gate") is True
    assert by_id["H_GS05_PRED_DERIBIT_MISPRICING"].kill_criteria.get("require_combinatorial_arb_leg_check") is True


def test_invalid_hypothesis_entries_are_strictly_rejected() -> None:
    """违反自由参数上限(>4)、缺少对手盘/经济机制/数据依赖/证伪标准或非法轨道必须抛 ValueError。"""
    valid_raw: dict[str, Any] = {
        "hypothesis_id": "H_TEST_VALID",
        "title_cn": "测试假说",
        "title_en": "Test Hypothesis",
        "market_track": "crypto",
        "universe": "crypto_broad",
        "interval": "1h",
        "economic_mechanism": "结构性风险溢价机制说明",
        "counterparty": "高杠杆散户对手盘",
        "required_data": ["rich_bars(crypto,1h): close, funding_rate"],
        "formula_or_factor": "funding_carry_slow",
        "signal_direction": 1,
        "expected_half_life_bars": 24,
        "free_params": 2,
        "kill_criteria": {"min_oos_rank_ic": 0.015},
        "status": "READY_FOR_AUDIT",
    }
    assert validate_hypothesis_entry(valid_raw).hypothesis_id == "H_TEST_VALID"

    # 1) free_params = 5 超出 EDFS L0 上限 4
    bad_params = copy.deepcopy(valid_raw)
    bad_params["free_params"] = 5
    with pytest.raises(ValueError, match="free_params"):
        validate_hypothesis_entry(bad_params)

    # 2) free_params = 0 / bool 被拦截
    for bad_fp in (0, -1, True):
        c = copy.deepcopy(valid_raw)
        c["free_params"] = bad_fp
        with pytest.raises(ValueError, match="free_params"):
            validate_hypothesis_entry(c)

    # 3) 缺少 counterparty / economic_mechanism / required_data / kill_criteria
    for missing_field in ("counterparty", "economic_mechanism", "required_data", "kill_criteria"):
        c = copy.deepcopy(valid_raw)
        c.pop(missing_field)
        with pytest.raises(ValueError, match=missing_field):
            validate_hypothesis_entry(c)

    # 4) 非法 market_track 与 signal_direction
    bad_track = copy.deepcopy(valid_raw)
    bad_track["market_track"] = "forex_unknown"
    with pytest.raises(ValueError, match="market_track"):
        validate_hypothesis_entry(bad_track)

    bad_dir = copy.deepcopy(valid_raw)
    bad_dir["signal_direction"] = 0
    with pytest.raises(ValueError, match="signal_direction"):
        validate_hypothesis_entry(bad_dir)


def test_build_edfs_tasks_from_registry_passes_strict_and_l0_gate() -> None:
    """编译产出的 EDFS HypothesisTask 必须通过严格契约校验和 PrismQuantL0Adapter 静态物理门禁。"""
    all_tasks = build_edfs_tasks_from_registry(air_gap_mode=AirGapMode.ROLLING)
    assert len(all_tasks) == 14

    l0 = PrismQuantL0Adapter()
    for task in all_tasks:
        assert isinstance(task, HypothesisTask)
        assert task.trigger_event == TriggerEventType.MANUAL_HYPOTHESIS
        assert task.mutation_depth == 0
        assert 1 <= len(task.params) <= 4
        validate_hypothesis_task_strict(task, allow_none_params=False)
        res = l0.run(task, max_free_params=4)
        assert res.passed is True, f"{task.hypothesis_id} failed L0 gate: {res.detail}"

    crypto_tasks = build_edfs_tasks_from_registry(market_track="crypto", air_gap_mode=AirGapMode.ARCHIVE)
    assert len(crypto_tasks) == 5
    assert all(t.air_gap_mode == AirGapMode.ARCHIVE for t in crypto_tasks)
    assert all(t.data_end_date == "2024-12-31" for t in crypto_tasks)


def test_assess_readiness_and_falsification_audit_on_offline_duckdb(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """合成离线 DuckDB：六个缺报价时间的归档日标 DATA_BUILDING，预测轨标 DATA_BUILDING，达标截面假说真实走 GP 因果证伪。"""
    db_path = tmp_path / "gs_registry_test.duckdb"
    _seed_offline_warehouse(db_path, opra_days=6, crypto_bars=200, tradfi_bars=200)

    hyps = {h.hypothesis_id: h for h in load_hypothesis_registry()}

    # 两标的摘要含休市日且没有逐合约时间，只能算归档，不能充当八标的合格日。
    rd_opra = assess_hypothesis_data_readiness(
        hyps["H_GS04_TRADFI_OPRA_SKEW_DEFENSE"], warehouse_path=db_path
    )
    assert rd_opra["ready"] is False
    assert rd_opra["status"] == "DATA_BUILDING"
    assert rd_opra["opra_required"] is True
    assert rd_opra["opra_stored_days"] == 6
    assert rd_opra["opra_days"] == 0
    assert rd_opra["opra_target_days"] == 60
    assert rd_opra["opra_progress_pct"] == 0.0
    assert "0/60" in rd_opra["gap_reason"]

    # 2) 预测市场在线校准轨道严格判定 DATA_BUILDING
    rd_pred = assess_hypothesis_data_readiness(
        hyps["H_GS05_PRED_DERIBIT_MISPRICING"], warehouse_path=db_path
    )
    assert rd_pred["ready"] is False
    assert rd_pred["status"] == "DATA_BUILDING"

    # 3) 加密与美股本地仓达标
    rd_c1 = assess_hypothesis_data_readiness(
        hyps["H_GS01_CRYPTO_FUNDING_CROWDING"], warehouse_path=db_path
    )
    rd_t3 = assess_hypothesis_data_readiness(
        hyps["H_GS03_TRADFI_VOL_MANAGED_MOM"], warehouse_path=db_path
    )
    assert rd_c1["ready"] is True
    assert rd_c1["qualified_symbols"] == 8
    assert rd_t3["ready"] is True
    assert rd_t3["qualified_symbols"] == 10

    # 4) 真实全量离线证伪审计（强制 gp_dynamic）
    audit = run_registry_falsification_audit(warehouse_path=db_path)
    assert audit["ok"] is True
    assert audit["rebalance_mode"] == "gp_dynamic"
    summary = audit["summary"]
    assert summary["total"] == 14
    assert summary["survived"] + summary["falsified"] + summary["data_building"] == 14
    assert summary["data_building"] == 8

    res_by_id = {r["hypothesis_id"]: r for r in audit["results"]}
    assert res_by_id["H_GS04_TRADFI_OPRA_SKEW_DEFENSE"]["verdict"] == "DATA_BUILDING"
    assert res_by_id["H_GS05_PRED_DERIBIT_MISPRICING"]["verdict"] == "DATA_BUILDING"

    for active_id in (
        "H_GS01_CRYPTO_FUNDING_CROWDING",
        "H_GS02_CRYPTO_OI_DELEVERAGE",
        "H_GS03_TRADFI_VOL_MANAGED_MOM",
    ):
        rec = res_by_id[active_id]
        assert rec["verdict"] in {"SURVIVED", "FALSIFIED"}
        assert rec["rebalance_mode"] == "gp_dynamic"
        m = rec["metrics"]
        assert "oos_rank_ic" in m
        assert "oos_t_stat" in m
        assert "cta_net_return_pct" in m
        assert "oos_sharpe" in m
        assert len(rec["kill_checks"]) >= 4

    # 5) 严格核对 kill_criteria 裁决一致性：全达标 -> SURVIVED，任意项失守 -> FALSIFIED
    from quant_system.research_os import hypothesis_registry as hr_mod

    def _stub_strong_study(**kwargs: Any) -> dict[str, Any]:
        assert kwargs.get("rebalance_mode") == "gp_dynamic"
        return {
            "ok": True,
            "oos_rank_ic": 0.042,
            "oos_t_stat": 2.45,
            "oos_t_stat_valid": True,
            "oos_hac_status": "OK",
            "cta_net_return_pct": 12.8,
            "oos_sharpe": 1.35,
            "ls_sharpe_oos": 1.10,
            "gp_net_return_pct": 9.4,
            "turnover_reduction_pct": 38.0,
            "is_mean_ic": 0.051,
            "aligned_bars": 200,
            "universe_size": 8,
            "fee_bps_one_way": 5.0,
            "solvency_audit": {"gp_ls_bankrupt": False, "cta_bankrupt": False},
        }

    monkeypatch.setattr(hr_mod, "run_cross_sectional_study", _stub_strong_study)
    audit_pass = run_registry_falsification_audit(
        warehouse_path=db_path,
        hypothesis_ids=["H_GS01_CRYPTO_FUNDING_CROWDING"],
    )
    assert audit_pass["summary"] == {"total": 1, "survived": 1, "falsified": 0, "data_building": 0}
    assert audit_pass["results"][0]["verdict"] == "SURVIVED"


def test_routes_hypotheses_get_post_and_simulate_tradfi_friction_defaults(
    tmp_path: Path,
) -> None:
    """验证 GET /api/research/hypotheses、POST /api/research/hypotheses/run 及 /api/research/simulate 美股默认 0.5/0.2 bps。"""
    rt_dir = tmp_path / "rt"
    wh_dir = rt_dir / "research_os"
    wh_dir.mkdir(parents=True, exist_ok=True)
    db_path = wh_dir / "market_warehouse.duckdb"
    _seed_offline_warehouse(db_path, opra_days=6, crypto_bars=180, tradfi_bars=180)

    class _FakeSrv:
        runtime_config_path = rt_dir / "runtime_config.json"
        secrets_path = rt_dir / "secrets.json"

    class _FakeHandler:
        def __init__(self) -> None:
            self.status: int | None = None
            self.payload: dict[str, Any] | None = None

        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            self.status = status
            self.payload = payload

    srv = _FakeSrv()

    # 1) GET /api/research/hypotheses 返回 200 和完整结构
    h_get = _FakeHandler()
    handled = routes_research_os.handle_research_os_get(h_get, srv, "/api/research/hypotheses", {})
    assert handled is True
    assert h_get.status == 200
    assert h_get.payload is not None and h_get.payload["ok"] is True
    assert h_get.payload["total"] == 14
    assert h_get.payload["opra_progress"]["opra_stored_days"] == 6
    assert h_get.payload["opra_progress"]["opra_days"] == 0
    assert h_get.payload["opra_progress"]["target_days"] == 60
    assert h_get.payload["opra_progress"]["progress_pct"] == 0.0
    assert len(h_get.payload["hypotheses"]) == 14
    for item in h_get.payload["hypotheses"]:
        assert "hypothesis_id" in item
        assert "readiness" in item
        assert "kill_criteria" in item

    # 2) POST /api/research/hypotheses/run 返回 200 和完整审计报告
    h_run = _FakeHandler()
    handled_run = routes_research_os.handle_research_os_post(
        h_run,
        srv,
        "/api/research/hypotheses/run",
        {"hypothesis_id": "H_GS04_TRADFI_OPRA_SKEW_DEFENSE"},
    )
    assert handled_run is True
    assert h_run.status == 200
    assert h_run.payload is not None and h_run.payload["ok"] is True
    assert h_run.payload["summary"]["data_building"] == 1
    assert h_run.payload["results"][0]["verdict"] == "DATA_BUILDING"

    # 3) POST /api/research/simulate 在美股下未传费率 -> 自动解析为 0.5 / 0.2 bps（含 min_hold_bars 透传）
    h_sim = _FakeHandler()
    handled_sim = routes_research_os.handle_research_os_post(
        h_sim,
        srv,
        "/api/research/simulate",
        {
            "market": "tradfi",
            "symbol": "SPY",
            "interval": "1d",
            "limit": 180,
            "formula": "clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)",
            "min_hold_bars": 3,
        },
    )
    assert handled_sim is True
    assert h_sim.status == 200
    assert h_sim.payload is not None and h_sim.payload["ok"] is True
    applied = h_sim.payload.get("applied_friction") or {}
    assert applied.get("market") == "tradfi"
    assert applied.get("taker_fee_bps") == pytest.approx(0.5)
    assert applied.get("maker_fee_bps") == pytest.approx(0.2)
    assert applied.get("base_spread_bps") == pytest.approx(1.5)
    assert applied.get("impact_coeff") == pytest.approx(1.2)
    assert applied.get("funding_annual_bps") == pytest.approx(0.0)
    assert applied.get("min_hold_bars") == 3
