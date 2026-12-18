"""PrismQuant 多机构量化科研体系：8 条跨机构预注册假说库 + 三重防过拟合门禁 + HTTP 路由回归测试。"""

from __future__ import annotations

import copy
import inspect
import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from quant_system.dashboard import routes_research_os
from quant_system.research_os import hypothesis_registry as hr_mod
from quant_system.research_os.data_warehouse import warehouse_connection
from quant_system.research_os.edfs.adapters import PrismQuantL0Adapter
from quant_system.research_os.edfs.models import AirGapMode, validate_hypothesis_task_strict
from quant_system.research_os.hypothesis_registry import (
    DEFAULT_LOAD_LIMIT,
    build_edfs_tasks_from_registry,
    load_hypothesis_registry,
    run_cross_sectional_study,
    run_registry_falsification_audit,
    validate_hypothesis_entry,
)


def _seed_multi_fund_offline_warehouse(
    db_path: Path,
    *,
    tradfi_bars: int = 320,
    crypto_bars: int = 360,
) -> None:
    """构建 100% 离线确定性 DuckDB：tradfi 1d (10股) + crypto 1h (8币含真实 funding/oi 字段)。"""
    rng = np.random.default_rng(2026121603)
    base_ts_tradfi = int(datetime(2024, 1, 2, tzinfo=timezone.utc).timestamp())
    base_ts_crypto = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())

    tradfi_syms = [
        "SPY", "QQQ", "NVDA", "AAPL", "MSFT",
        "AMZN", "META", "TSLA", "AMD", "AVGO",
    ]
    crypto_syms = [
        "BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT",
        "XRPUSDT", "DOGEUSDT", "ADAUSDT", "AVAXUSDT",
    ]

    rows: list[tuple[Any, ...]] = []
    for idx, sym in enumerate(tradfi_syms):
        px = 90.0 + idx * 30.0
        drift = 0.0007 if idx < 6 else 0.0002
        for i in range(tradfi_bars):
            o = px
            ret = drift + float(rng.normal(0.0, 0.011 + 0.001 * (idx % 3)))
            c = max(2.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.0025))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.0025))))
            vol = 1_800_000.0 + float(rng.uniform(0.0, 450_000.0))
            rows.append((
                "tradfi", sym, "1d", base_ts_tradfi + i * 86400,
                o, h, lo, c, vol, vol * c, 1200, vol * 0.51, vol * 0.51 * c,
                0.0, 0.0, 0.0, 1.0, "offline_multi_fund_tradfi",
            ))
            px = c

    for idx, sym in enumerate(crypto_syms):
        px = 40.0 + idx * 45.0
        oi_val = 2_500_000.0 + idx * 350_000.0
        drift = 0.00035 * (1 if idx % 2 == 0 else -0.6)
        for i in range(crypto_bars):
            o = px
            ret = drift + float(rng.normal(0.0, 0.010))
            c = max(1.0, o * math.exp(ret))
            h = max(o, c) * (1.0 + abs(float(rng.normal(0.0, 0.002))))
            lo = min(o, c) * (1.0 - abs(float(rng.normal(0.0, 0.002))))
            vol = 5000.0 + float(rng.uniform(0.0, 2000.0))
            oi_val = max(150_000.0, oi_val * (1.0 + float(rng.normal(0.0003, 0.01))))
            fr = float(rng.normal(0.00012 * (idx - 3.5), 0.00006))
            rows.append((
                "crypto", sym, "1h", base_ts_crypto + i * 3600,
                o, h, lo, c, vol, vol * c, 240, vol * 0.52, vol * 0.52 * c,
                oi_val, oi_val * c, fr, 1.02, "offline_multi_fund_crypto",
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


def _make_passing_institutional_report(
    *,
    strategy_preset: str = "aqr_man_hrp_vol_trend",
    market: str = "tradfi_50",
    interval: str = "1d",
) -> dict[str, Any]:
    """构造带庞大 target_weights_history 的标准多机构回测通过报告，验证剥离与门禁逻辑。"""
    return {
        "ok": True,
        "strategy_preset": strategy_preset,
        "market": market,
        "db_market": "tradfi" if market.startswith("tradfi") else "crypto",
        "interval": interval,
        "universe_size": 10,
        "aligned_bars": 320,
        "oos_split_idx": 256,
        "oos_bars": 64,
        "fee_bps_one_way": 1.5 if market.startswith("tradfi") else 5.0,
        "slippage_mult": 1.0,
        "summary": {
            "is_sharpe": 1.15,
            "oos_sharpe": 0.92,
            "oos_net_return_pct": 11.4,
            "oos_max_dd_pct": 9.8,
            "oos_calmar": 1.45,
            "hrp_avg_effective_n": 6.4,
            "ortho_corr_before": 0.42,
            "ortho_corr_after": 0.01,
            "meta_avg_bet_size": 0.68,
            "bankrupt": False,
        },
        "dsr": {
            "dsr_prob": 0.84,
            "dsr_pct": 84.0,
            "verdict": "MODERATE_80",
        },
        "cscv_pbo": {
            "ok": True,
            "pbo": 0.18,
            "pbo_pct": 18.0,
            "verdict": "ROBUST_LOW_PBO",
        },
        "stress_2x": {
            "oos_net_return_pct": 7.6,
            "oos_sharpe": 0.68,
            "oos_max_dd_pct": 11.2,
            "full_net_return_pct": 28.4,
            "passed": True,
        },
        # 故意注入超大权重矩阵，验证序列化输出时必须彻底剥离
        "target_weights_history": [[0.1] * 10 for _ in range(320)],
    }


def test_eight_multi_fund_hypotheses_schema_lineage_and_edfs_l0() -> None:
    """验证 14 条跨机构假说（5 GS QIS + 9 多私募融合，含既有 12 条完整保留 + H_MS08/H_MS09）Schema、流派、模式、load_limit 与 EDFS L0 全通过。"""
    hyps = load_hypothesis_registry()
    assert len(hyps) == 14
    by_id = {h.hypothesis_id: h for h in hyps}

    # 1) 5 条高盛 QIS 保留且标注流派
    for gs_id in (
        "H_GS01_CRYPTO_FUNDING_CROWDING",
        "H_GS02_CRYPTO_OI_DELEVERAGE",
        "H_GS03_TRADFI_VOL_MANAGED_MOM",
        "H_GS04_TRADFI_OPRA_SKEW_DEFENSE",
        "H_GS05_PRED_DERIBIT_MISPRICING",
    ):
        assert by_id[gs_id].institution_lineage == "Goldman Sachs QIS"
        assert by_id[gs_id].evaluation_mode == "cross_sectional"
    assert by_id["H_GS01_CRYPTO_FUNDING_CROWDING"].load_limit == 6000
    assert by_id["H_GS02_CRYPTO_OI_DELEVERAGE"].load_limit == 6000

    # 2) 3 条多私募融合假说精准契约
    ms_specs = {
        "H_MS01_AQR_MAN_HRP_VOL_TREND": (
            "AQR / Man AHL / Bridgewater / López de Prado",
            "tradfi", "tradfi_50", "1d", "aqr_man_hrp_vol_trend", 3, 4000, 25.0,
        ),
        "H_MS02_TWOSIGMA_ORTHO_MULTI_ALPHA": (
            "Two Sigma / WorldQuant / López de Prado",
            "tradfi", "tradfi_50", "1d", "twosigma_ortho_multi_alpha", 3, 4000, 25.0,
        ),
        "H_MS03_LP_META_CRYPTO_CARRY_TREND": (
            "López de Prado / Crypto Desk",
            "crypto", "crypto_broad", "1h", "lopez_meta_crypto_carry_trend", 4, 6000, 30.0,
        ),
        "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META": (
            "López de Prado / Wintermute / Crypto Desk",
            "crypto", "crypto_broad", "4h", "lopez_meta_crypto_carry_trend", 4, 4500, 25.0,
        ),
        "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM": (
            "Bridgewater / Antonacci / AQR / López de Prado",
            "tradfi", "tradfi_50", "1d", "bridgewater_antonacci_allweather", 3, 4000, 15.0,
        ),
    }
    for hid, (lineage, track, univ, iv, preset, fp, limit, max_dd) in ms_specs.items():
        h = by_id[hid]
        assert h.institution_lineage == lineage
        assert h.market_track == track
        assert h.universe == univ
        assert h.interval == iv
        assert h.evaluation_mode == "institutional_portfolio"
        assert h.strategy_preset == preset
        assert h.formula_or_factor == preset
        assert h.free_params == fp
        assert 1 <= h.free_params <= 4
        assert h.load_limit == limit
        kc = h.kill_criteria
        assert kc["min_oos_sharpe"] == pytest.approx(0.40)
        assert kc["min_dsr_prob"] == pytest.approx(0.50)
        assert kc["max_pbo"] == pytest.approx(0.35)
        assert kc["require_stress_2x_positive"] is True
        assert kc["max_oos_dd_pct"] == pytest.approx(max_dd)

    # 3) 全部 14 条假说编译为 EDFS HypothesisTask 均通过严格契约与 L0 静态物理门禁
    tasks = build_edfs_tasks_from_registry(air_gap_mode=AirGapMode.ROLLING)
    assert len(tasks) == 14
    l0 = PrismQuantL0Adapter()
    for t in tasks:
        validate_hypothesis_task_strict(t, allow_none_params=False)
        res = l0.run(t, max_free_params=4)
        assert res.passed is True, f"{t.hypothesis_id} failed L0: {res.detail}"

    # 4) 默认 limit 已升级为 6000 且非法扩展字段会被拦截
    sig = inspect.signature(run_cross_sectional_study)
    assert sig.parameters["limit"].default == DEFAULT_LOAD_LIMIT == 6000

    legacy_raw = {
        "hypothesis_id": "H_LEGACY_COMPAT",
        "title_cn": "旧版兼容假说",
        "title_en": "Legacy Compat",
        "market_track": "tradfi",
        "universe": "tradfi_50",
        "interval": "1d",
        "economic_mechanism": "测试向后兼容默认值",
        "counterparty": "情绪化散户",
        "required_data": ["rich_bars(tradfi, 1d): o,h,l,c,v"],
        "formula_or_factor": "residual_momentum",
        "signal_direction": 1,
        "expected_half_life_bars": 20,
        "free_params": 2,
        "kill_criteria": {"min_oos_sharpe": 0.30},
        "status": "READY_FOR_AUDIT",
    }
    legacy_hyp = validate_hypothesis_entry(legacy_raw)
    assert legacy_hyp.institution_lineage == "Institutional QIS"
    assert legacy_hyp.evaluation_mode == "cross_sectional"
    assert legacy_hyp.strategy_preset == ""
    assert legacy_hyp.load_limit == 6000

    bad_mode = copy.deepcopy(legacy_raw)
    bad_mode["evaluation_mode"] = "magic_overfit"
    with pytest.raises(ValueError, match="evaluation_mode"):
        validate_hypothesis_entry(bad_mode)

    for bad_lim in (0, -100, True, 12.5):
        bad_l = copy.deepcopy(legacy_raw)
        bad_l["load_limit"] = bad_lim
        with pytest.raises(ValueError, match="load_limit"):
            validate_hypothesis_entry(bad_l)


def test_institutional_portfolio_triple_overfit_gates_strictly_enforce_all_redlines(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """三重防过拟合门禁测试：全达标 SURVIVED 且剥离大矩阵；高 PBO / 低 DSR / 2x 转负 / 超回撤 / 破产必拦截 FALSIFIED。"""
    db_path = tmp_path / "inst_gates.duckdb"
    _seed_multi_fund_offline_warehouse(db_path, tradfi_bars=200, crypto_bars=200)

    captured_calls: list[dict[str, Any]] = []

    def _stub_passing(panel: Any, **kwargs: Any) -> dict[str, Any]:
        captured_calls.append({"n_syms": len(panel), **kwargs})
        return _make_passing_institutional_report(
            strategy_preset=str(kwargs.get("strategy_preset")),
            market=str(kwargs.get("market")),
            interval=str(kwargs.get("interval")),
        )

    monkeypatch.setattr(hr_mod, "run_institutional_portfolio_backtest", _stub_passing)

    # 1) 全达标 -> 3 条就绪假说全部 SURVIVED（缺 4h / 不足 250 根 / 缺 SEC 事件的 H_MS04/H_MS05/H_MS07/H_MS08/H_MS09 诚实标为 DATA_BUILDING），校验调用参数与剥离 target_weights_history
    audit_ok = run_registry_falsification_audit(
        warehouse_path=db_path,
        evaluation_mode="institutional_portfolio",
    )
    assert audit_ok["ok"] is True
    assert audit_ok["summary"] == {"total": 8, "survived": 3, "falsified": 0, "data_building": 5}
    assert "target_weights_history" not in json.dumps(audit_ok, ensure_ascii=False)

    call_by_preset = {c["strategy_preset"]: c for c in captured_calls}
    assert call_by_preset["aqr_man_hrp_vol_trend"]["use_hrp"] is True
    assert call_by_preset["aqr_man_hrp_vol_trend"]["use_meta_labeling"] is False
    assert call_by_preset["aqr_man_hrp_vol_trend"]["run_pbo_audit"] is True
    assert call_by_preset["aqr_man_hrp_vol_trend"]["run_stress_2x"] is True
    assert call_by_preset["twosigma_ortho_multi_alpha"]["use_meta_labeling"] is False
    assert call_by_preset["lopez_meta_crypto_carry_trend"]["use_meta_labeling"] is True

    res0 = audit_ok["results"][0]
    assert res0["institution_lineage"] == "AQR / Man AHL / Bridgewater / López de Prado"
    assert res0["evaluation_mode"] == "institutional_portfolio"
    assert res0["strategy_preset"] == "aqr_man_hrp_vol_trend"
    m0 = res0["metrics"]
    for req_key in (
        "pbo_pct", "dsr_pct", "stress_2x_oos_net_return_pct",
        "hrp_avg_effective_n", "oos_max_dd_pct", "oos_net_return_pct", "oos_sharpe",
    ):
        assert req_key in m0 and m0[req_key] is not None

    # 2) 逐一触发单点失守场景：每一项单独失守都必须诚实判 FALSIFIED
    failure_cases: list[tuple[str, dict[str, Any], str]] = [
        ("high_pbo", {"cscv_pbo": {"ok": True, "pbo": 0.49, "pbo_pct": 49.0, "verdict": "HIGH_OVERFIT_RISK"}}, "pbo"),
        ("pbo_unavailable", {"cscv_pbo": {"ok": False, "error": "insufficient blocks"}}, "pbo"),
        ("low_dsr", {"dsr": {"dsr_prob": 0.35, "dsr_pct": 35.0, "verdict": "UNRELIABLE_OVERFIT"}}, "dsr_prob"),
        ("stress_2x_neg", {"stress_2x": {"oos_net_return_pct": -1.25, "oos_sharpe": -0.2, "passed": False}}, "stress_2x_oos_net_return_pct"),
        ("stress_2x_zero", {"stress_2x": {"oos_net_return_pct": 0.0, "oos_sharpe": 0.0, "passed": False}}, "stress_2x_oos_net_return_pct"),
        ("excess_dd", {"summary_patch": {"oos_max_dd_pct": 28.5}}, "oos_max_dd_pct"),
        ("low_sharpe", {"summary_patch": {"oos_sharpe": 0.25}}, "oos_sharpe"),
        ("bankrupt", {"summary_patch": {"bankrupt": True}}, "solvency_breach"),
    ]
    for case_name, patch, expected_token in failure_cases:
        def _make_stub(p: dict[str, Any]):
            def _stub(_panel: Any, **_kwargs: Any) -> dict[str, Any]:
                rep = _make_passing_institutional_report()
                for k, v in p.items():
                    if k == "summary_patch":
                        rep["summary"].update(v)
                    else:
                        rep[k] = v
                return rep
            return _stub

        monkeypatch.setattr(hr_mod, "run_institutional_portfolio_backtest", _make_stub(patch))
        res = run_registry_falsification_audit(
            warehouse_path=db_path,
            hypothesis_ids=["H_MS01_AQR_MAN_HRP_VOL_TREND"],
        )
        assert res["ok"] is True, case_name
        assert res["summary"]["falsified"] == 1, f"{case_name} should be FALSIFIED"
        rec = res["results"][0]
        assert rec["verdict"] == "FALSIFIED", case_name
        assert any(expected_token in msg for msg in rec["failed_checks"]), (
            f"{case_name}: expected {expected_token!r} in {rec['failed_checks']}"
        )


def test_http_routes_return_eight_hypotheses_and_end_to_end_real_engine_audit(
    tmp_path: Path,
) -> None:
    """验证 GET /api/research/hypotheses 返回 8 条含流派字段，且 POST /run 直连真实多机构组合引擎零泄漏大矩阵。"""
    rt_dir = tmp_path / "rt"
    wh_dir = rt_dir / "research_os"
    wh_dir.mkdir(parents=True, exist_ok=True)
    db_path = wh_dir / "market_warehouse.duckdb"
    _seed_multi_fund_offline_warehouse(db_path, tradfi_bars=320, crypto_bars=360)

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

    # 1) GET /api/research/hypotheses 全量返回 14 条与流派/模式字段
    h_all = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h_all, srv, "/api/research/hypotheses", {}) is True
    assert h_all.status == 200
    assert h_all.payload is not None and h_all.payload["ok"] is True
    assert h_all.payload["total"] == 14
    assert len(h_all.payload["hypotheses"]) == 14
    for item in h_all.payload["hypotheses"]:
        assert item.get("institution_lineage")
        assert item.get("evaluation_mode") in {"cross_sectional", "institutional_portfolio"}
        assert "strategy_preset" in item
        assert isinstance(item.get("load_limit"), int) and item["load_limit"] >= 1

    # 2) 按 evaluation_mode 与 market_track 过滤
    h_inst = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_inst, srv, "/api/research/hypotheses", {"evaluation_mode": ["institutional_portfolio"]}
    ) is True
    assert h_inst.status == 200
    assert h_inst.payload is not None and h_inst.payload["total"] == 8
    assert {x["hypothesis_id"] for x in h_inst.payload["hypotheses"]} == {
        "H_MS01_AQR_MAN_HRP_VOL_TREND",
        "H_MS02_TWOSIGMA_ORTHO_MULTI_ALPHA",
        "H_MS03_LP_META_CRYPTO_CARRY_TREND",
        "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
        "H_MS05_BRIDGEWATER_ALLWEATHER_DUAL_MOM",
        "H_MS07_BRIDGEWATER_MACRO_ALLWEATHER_HRP",
        "H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY",
        "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER",
    }

    h_crypto = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_crypto, srv, "/api/research/hypotheses", {"market_track": ["crypto"]}
    ) is True
    assert h_crypto.status == 200
    assert h_crypto.payload is not None and h_crypto.payload["total"] == 5

    h_tradfi = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_tradfi, srv, "/api/research/hypotheses", {"market_track": ["tradfi"]}
    ) is True
    assert h_tradfi.status == 200
    assert h_tradfi.payload is not None and h_tradfi.payload["total"] == 7

    # 3) POST /api/research/hypotheses/run 端到端实跑多机构组合假说（真实调用 institutional_portfolio_engine）
    assert hr_mod.run_institutional_portfolio_backtest is not None, (
        "institutional_portfolio_engine 必须已就绪并可导入"
    )
    h_run = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_run,
        srv,
        "/api/research/hypotheses/run",
        {"evaluation_mode": "institutional_portfolio"},
    ) is True
    assert h_run.status == 200
    assert h_run.payload is not None and h_run.payload["ok"] is True
    assert h_run.payload["summary"]["total"] == 8
    assert h_run.payload["summary"]["data_building"] == 3
    assert "target_weights_history" not in json.dumps(h_run.payload, ensure_ascii=False)

    executed_recs = [r for r in h_run.payload["results"] if r["verdict"] != "DATA_BUILDING"]
    building_recs = [r for r in h_run.payload["results"] if r["verdict"] == "DATA_BUILDING"]
    assert {r["hypothesis_id"] for r in building_recs} == {
        "H_MS04_CRYPTO_4H_SETTLEMENT_CARRY_META",
        "H_MS08_CRYPTO_DELTA_NEUTRAL_CARRY",
        "H_MS09_TRADFI_SEC_EVENT_PEAD_INSIDER",
    }
    assert len(executed_recs) == 5
    for rec in executed_recs:
        assert rec["verdict"] in {"SURVIVED", "FALSIFIED"}
        assert rec["evaluation_mode"] == "institutional_portfolio"
        assert rec["institution_lineage"]
        m = rec["metrics"]
        for k in ("oos_sharpe", "dsr_pct", "pbo_pct", "stress_2x_oos_net_return_pct", "hrp_avg_effective_n", "oos_max_dd_pct", "oos_net_return_pct"):
            assert k in m and m[k] is not None and math.isfinite(float(m[k])), f"{rec['hypothesis_id']} missing/non-finite {k}: {m}"
        assert len(rec["kill_checks"]) >= 5
