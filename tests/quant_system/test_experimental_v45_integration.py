"""End-to-end integration tests for AI Quant V4.5 Experimental & Self-Evolving Suite.

Covers:
  1. AlphaParams & STRATEGY_REGISTRY V4.5 contract;
  2. simulate_alpha_backtest & simulate_full_cycle across ("off", "wdro", "sym_evo", "csevo")
     with telemetry generation, legacy V2.1 baseline preservation, and exact reproducibility;
  3. TradingRunner (mode="paper", strategy="alpha_stock_swing", FakeMarketFeed) online cycles,
     evolved_genome.json & status["experimental_v45"] persistence, exception fallback to V3,
     and strict mode="live" max_gross_leverage == 1.0 hard lock;
  4. evolution_report with missing vs populated evolved_genome.json;
  5. Dashboard /api/state & /api/status fallback resolution + HTML V4.5 Lab rendering.
"""

from __future__ import annotations

import json
import math
import threading
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from quant_system.__main__ import check_live_gate
from quant_system.backtest.alpha_full_cycle_1999_backtest import (
    precompute_stock_arrays,
    simulate_full_cycle,
)
from quant_system.backtest.alpha_stock_swing_backtest import (
    _build_exp_feature_bank_from_bars,
    simulate_alpha_backtest,
)
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import Settings, settings_for_strategy
from quant_system.dashboard.server import build_status_payload, create_server
from quant_system.data.bars import Bar
from quant_system.engine.evolution_report import (
    build_evolution_report,
    format_evolution_summary,
)
from quant_system.engine.journal import Journal
from quant_system.engine.runner import FakeMarketFeed, TradingRunner
from quant_system.experimental.quantum_lab_pipeline import (
    ExperimentalV45Engine,
    compute_live_telemetry,
    precompute_experimental_feature_bank,
)
from quant_system.options.live_vol_signal import LiveVolMonitor
from quant_system.strategy.alpha_stock_swing import ALPHA_STOCK_UNIVERSE, AlphaParams
from quant_system.strategy.registry import STRATEGY_REGISTRY


def _build_synthetic_multi_stock_bars(
    *,
    n_days: int = 280,
    universe: tuple[str, ...] = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF"),
    seed: int = 2026,
) -> tuple[dict[str, list[Bar]], dict[str, dict[str, float]], date]:
    rng = np.random.default_rng(seed)
    start_d = date(2023, 1, 2)
    dates: list[date] = []
    cur = start_d
    while len(dates) < n_days:
        if cur.weekday() < 5:
            dates.append(cur)
        cur += timedelta(days=1)

    q_rets = rng.normal(0.0007, 0.0085, size=n_days)
    q_rets[0] = 0.0
    q_close = 380.0 * np.cumprod(1.0 + q_rets)
    bars_map: dict[str, list[Bar]] = {
        "QQQ": [
            Bar(
                "QQQ",
                datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc),
                float(q_close[i] * 0.998),
                float(q_close[i] * 1.006),
                float(q_close[i] * 0.994),
                float(q_close[i]),
                5_000_000.0,
            )
            for i, d in enumerate(dates)
        ]
    }

    for idx, sym in enumerate(universe):
        drift = 0.0011 + 0.00025 * (idx % 4)
        beta = 0.85 + 0.12 * (idx % 3)
        idio = rng.normal(drift, 0.015, size=n_days)
        rets = np.clip(beta * q_rets + idio, -0.15, 0.15)
        rets[0] = 0.0
        closes = (60.0 + 18.0 * idx) * np.cumprod(1.0 + rets)
        vols = rng.uniform(1.5e6, 4.5e6, size=n_days)
        bars_map[sym] = [
            Bar(
                sym,
                datetime(d.year, d.month, d.day, 21, 0, tzinfo=timezone.utc),
                float(closes[i] * 0.997),
                float(closes[i] * 1.010),
                float(closes[i] * 0.990),
                float(closes[i]),
                float(vols[i]),
            )
            for i, d in enumerate(dates)
        ]

    cboe_hist: dict[str, dict[str, float]] = {"vix": {}, "vix3m": {}}
    for i, d in enumerate(dates):
        ds = d.isoformat()
        if 210 <= i < 225:
            cboe_hist["vix"][ds] = 26.5
            cboe_hist["vix3m"][ds] = 24.0
        else:
            cboe_hist["vix"][ds] = 15.5
            cboe_hist["vix3m"][ds] = 18.0

    eval_start = dates[min(150, max(55, n_days // 2))]
    return bars_map, cboe_hist, eval_start


class _AlwaysGreenFilter:
    def needs_refresh(self, _now):
        return False

    def is_fresh(self, _now):
        return True

    def light_for(self, _sym, _now):
        return "green"

    def snapshot(self, _now):
        return {"fresh": True, "lights": {}, "usage": {"spent_usd": 0.0, "cap_usd": 10.0}}


def test_alpha_params_and_registry_v45_contract() -> None:
    p = AlphaParams()
    assert p.experimental_mode == "csevo"
    spec = STRATEGY_REGISTRY["alpha_stock_swing"]
    assert spec.label_cn == (
        "高弹性美股 20 股波段择时 1.0（十维实验流形·SE-SymEvo符号自进化·CSEvo三轨赛马·1.35×顺风）"
    )
    assert spec.paper_only is True


def test_simulate_alpha_backtest_modes_telemetry_and_reproducibility() -> None:
    univ = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")
    bars_map, cboe_hist, eval_start = _build_synthetic_multi_stock_bars(n_days=270, universe=univ, seed=101)
    shared_fb = _build_exp_feature_bank_from_bars(bars_map, univ, cboe_hist=cboe_hist)

    results: dict[str, dict] = {}
    for mode in ("off", "wdro", "sym_evo", "csevo"):
        p = AlphaParams(experimental_mode=mode)
        res = simulate_alpha_backtest(
            bars_map,
            params=p,
            universe=univ,
            start_date=eval_start,
            cost_bps=10.0,
            use_inv_vol=True,
            use_vix_shield=True,
            allow_margin=True,
            cboe_hist=cboe_hist,
            experimental_mode=mode,
            exp_feature_bank=(shared_fb if mode != "off" else None),
        )
        results[mode] = res
        assert res["experimental_mode"] == mode
        assert res["final_usd"] > 0.0
        assert math.isfinite(res["stats"]["cagr"])

    assert results["off"]["experimental"] is None

    for mode in ("wdro", "sym_evo", "csevo"):
        exp = results[mode]["experimental"]
        assert isinstance(exp, dict)
        assert exp["experimental_mode"] == mode
        assert exp["generation"] >= 1
        assert exp["n_settled_sym"] >= 25
        assert isinstance(exp["top_formula"], str) and len(exp["top_formula"]) > 0
        assert math.isfinite(float(exp["top_formula_ic"]))
        assert sum(exp["csevo_weights"].values()) == pytest.approx(1.0, abs=1e-4)
        assert sum(exp["adahedge_weights"].values()) == pytest.approx(1.0, abs=1e-4)
        assert exp["adahedge_weights"]["BaseScore"] >= 0.58 - 1e-4
        json.dumps(exp, allow_nan=False)

    # Exact bit-for-bit reproducibility (including without passing precomputed exp_feature_bank,
    # and verifying shared exp_signal_cache replay is 100% bit-identical to uncached execution)
    sig_cache: dict = {}
    cached_wdro = simulate_alpha_backtest(
        bars_map,
        params=AlphaParams(experimental_mode="wdro"),
        universe=univ,
        start_date=eval_start,
        cost_bps=10.0,
        use_inv_vol=True,
        use_vix_shield=True,
        allow_margin=True,
        cboe_hist=cboe_hist,
        experimental_mode="wdro",
        exp_feature_bank=shared_fb,
        exp_signal_cache=sig_cache,
    )
    cached_csevo = simulate_alpha_backtest(
        bars_map,
        params=AlphaParams(experimental_mode="csevo"),
        universe=univ,
        start_date=eval_start,
        cost_bps=10.0,
        use_inv_vol=True,
        use_vix_shield=True,
        allow_margin=True,
        cboe_hist=cboe_hist,
        experimental_mode="csevo",
        exp_feature_bank=shared_fb,
        exp_signal_cache=sig_cache,
    )
    assert cached_wdro == results["wdro"]
    assert cached_csevo == results["csevo"]

    repeat_csevo = simulate_alpha_backtest(
        bars_map,
        params=AlphaParams(experimental_mode="csevo"),
        universe=univ,
        start_date=eval_start,
        cost_bps=10.0,
        use_inv_vol=True,
        use_vix_shield=True,
        allow_margin=True,
        cboe_hist=cboe_hist,
    )
    assert repeat_csevo == results["csevo"]


def test_simulate_full_cycle_modes_legacy_compat_and_reproducibility() -> None:
    univ = ("AAA", "BBB", "CCC", "DDD", "EEE", "FFF")
    bars_map, cboe_hist, eval_start = _build_synthetic_multi_stock_bars(n_days=270, universe=univ, seed=202)
    arrays = {s: precompute_stock_arrays(bl) for s, bl in bars_map.items()}
    shared_fb = precompute_experimental_feature_bank(
        {s: v for s, v in arrays.items() if s != "QQQ"},
        arrays["QQQ"],
        cboe_hist=cboe_hist,
    )

    # Legacy norm_invvol defaults experimental_mode -> "off" when not explicitly specified
    legacy_v21 = simulate_full_cycle(
        arrays,
        arrays["QQQ"],
        lambda _y: univ,
        eval_start,
        cboe_hist,
        params=AlphaParams(sizing_mode="norm_invvol", min_slot_weight=0.20, max_slot_weight=0.42),
        sizing_mode="norm_invvol",
        allow_margin=False,
    )
    assert legacy_v21["experimental_mode"] == "off"
    assert legacy_v21["experimental"] is None

    results: dict[str, dict] = {}
    for mode in ("off", "wdro", "sym_evo", "csevo"):
        res = simulate_full_cycle(
            arrays,
            arrays["QQQ"],
            lambda _y: univ,
            eval_start,
            cboe_hist,
            params=AlphaParams(experimental_mode=mode),
            sizing_mode="score_pow",
            allow_margin=True,
            cost_bps=10.0,
            experimental_mode=mode,
            exp_feature_bank=(shared_fb if mode != "off" else None),
        )
        results[mode] = res
        assert res["experimental_mode"] == mode
        assert res["final_usd"] > 0.0

    assert results["off"]["experimental"] is None
    for mode in ("wdro", "sym_evo", "csevo"):
        exp = results[mode]["experimental"]
        assert isinstance(exp, dict)
        assert exp["generation"] >= 1
        assert exp["top_formula"]
        assert sum(exp["csevo_weights"].values()) == pytest.approx(1.0, abs=1e-4)
        assert sum(exp["adahedge_weights"].values()) == pytest.approx(1.0, abs=1e-4)

    repeat_csevo = simulate_full_cycle(
        arrays,
        arrays["QQQ"],
        lambda _y: univ,
        eval_start,
        cboe_hist,
        params=AlphaParams(experimental_mode="csevo"),
        sizing_mode="score_pow",
        allow_margin=True,
        cost_bps=10.0,
    )
    assert repeat_csevo == results["csevo"]


def test_trading_runner_paper_v45_persistence_fallback_and_live_hard_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 11, 23, 11, 0, tzinfo=ET)
    clock = {"now": now}

    cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0, mode="paper")
    cfg = cfg.__class__(**{**cfg.__dict__, "llm_required": False})

    vol_cache = tmp_path / "cboe_vol.json"
    vol_cache.write_text(
        json.dumps({"vix": {"2026-11-23": 15.0}, "vix3m": {"2026-11-23": 18.0}, "vvix": {"2026-11-23": 92.0}}),
        encoding="utf-8",
    )

    broker = PaperBroker(
        tmp_path / "paper_ledger.json",
        initial_capital=10_000.0,
        clock=lambda: clock["now"],
        max_gross_leverage=1.35,
    )
    status_path = tmp_path / "status.json"
    alpha_state_path = tmp_path / "alpha_state.json"
    genome_path = alpha_state_path.parent / "evolved_genome.json"

    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=FakeMarketFeed(cfg.universe),
        risk_filter=_AlwaysGreenFilter(),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=status_path,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        alpha_state_path=alpha_state_path,
        vol_monitor=LiveVolMonitor(cache_path=vol_cache, allow_network=False),
        clock=lambda: clock["now"],
    )

    st1 = runner.run_cycle(force_active=True)
    assert genome_path.is_file(), "evolved_genome.json must be persisted atomically"
    assert isinstance(st1.get("experimental_v45"), dict)
    exp = st1["experimental_v45"]
    assert exp["experimental_mode"] == "csevo"
    assert exp["generation"] >= 1
    assert "csevo_weights" in exp and "adahedge_weights" in exp
    assert "hawkes_eta" in exp and "wasserstein_sw2" in exp and "tda_h1_loop" in exp
    assert "koopman_radius" in exp and "lw_shrinkage_delta" in exp and "nursery_count" in exp
    json.dumps(exp, allow_nan=False)

    # Disk persistence in both status.json and alpha_state.json
    disk_status = json.loads(status_path.read_text(encoding="utf-8"))
    disk_alpha = json.loads(alpha_state_path.read_text(encoding="utf-8"))
    disk_genome = json.loads(genome_path.read_text(encoding="utf-8"))
    assert disk_status["experimental_v45"]["generation"] == exp["generation"]
    assert disk_alpha["experimental_v45"]["generation"] == exp["generation"]
    assert disk_genome["telemetry"]["generation"] == exp["generation"]

    # Second cycle on the same day stays idempotent (no double-stepping!)
    clock["now"] = datetime(2026, 11, 23, 11, 1, tzinfo=ET)
    st2 = runner.run_cycle(force_active=True)
    assert st2["experimental_v45"]["n_settled_sym"] == exp["n_settled_sym"]

    # Unexpected exception in V4.5 engine must cleanly fall back to V3 without interrupting trading
    def _boom(*_args, **_kwargs):
        raise RuntimeError("simulated experimental math fault")

    monkeypatch.setattr(ExperimentalV45Engine, "compute_live_telemetry", _boom)
    runner._exp_engine = None  # noqa: SLF001
    runner._exp_cache_key = None  # noqa: SLF001
    clock["now"] = datetime(2026, 11, 23, 11, 2, tzinfo=ET)
    st3 = runner.run_cycle(force_active=True)
    assert st3["consecutive_errors"] == 0
    assert st3["safe_paused"] is False

    # Hard governance lock: mode="live" MUST lock max_gross_leverage == 1.0 even with paper margin cfg
    live_broker = PaperBroker(tmp_path / "live_mock.json", initial_capital=100.0, max_gross_leverage=1.35)
    live_runner = TradingRunner(
        mode="live",
        broker=live_broker,
        market_client=FakeMarketFeed(cfg.universe),
        risk_filter=_AlwaysGreenFilter(),
        settings=cfg,
        journal=Journal(tmp_path / "live_logs"),
        status_path=tmp_path / "live_status.json",
        kill_switch_path=tmp_path / "LIVE_KILL",
        alpha_state_path=tmp_path / "live_alpha_state.json",
        vol_monitor=LiveVolMonitor(cache_path=vol_cache, allow_network=False),
        clock=lambda: now,
    )
    assert live_runner.settings.mode == "live"
    assert live_runner.settings.paper_calm_bull_margin_enabled is False
    assert live_runner.settings.paper_max_gross_leverage == 1.0
    assert live_broker.max_gross_leverage() == 1.0
    ok_live, _msg = check_live_gate(validation_path=tmp_path / "missing_val.json", settings=Settings(mode="live", capital_usd=100.0))
    assert ok_live is False


def test_evolution_report_missing_and_populated_genome(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.json"
    logs_dir = tmp_path / "logs"

    # 1. Missing evolved_genome.json -> graceful initial seed status
    rep_empty = build_evolution_report(
        ledger_path=ledger_path,
        logs_dir=logs_dir,
        save_path=tmp_path / "evo_empty.json",
    )
    g_empty = rep_empty["self_evolving_genome"]
    assert g_empty["initialized"] is False
    assert g_empty["generation"] == 0
    assert sum(g_empty["csevo_weights"].values()) == pytest.approx(1.0, abs=1e-6)
    txt_empty = format_evolution_summary(rep_empty)
    assert "V4.5 自研自进化基因舱与反事实平行宇宙诊断" in txt_empty
    assert "初始种子育苗待命" in txt_empty

    # 2. Populated evolved_genome.json alongside ledger_path
    bars_map, _, _ = _build_synthetic_multi_stock_bars(n_days=140, seed=303)
    genome_path = ledger_path.parent / "evolved_genome.json"
    tel = compute_live_telemetry(
        bars_map,
        bench_symbol="QQQ",
        vix_level=16.0,
        vix_term_ratio=0.90,
        state_path=genome_path,
    )
    assert genome_path.is_file()

    rep_pop = build_evolution_report(
        ledger_path=ledger_path,
        logs_dir=logs_dir,
        save_path=tmp_path / "evo_pop.json",
    )
    g_pop = rep_pop["self_evolving_genome"]
    assert g_pop["initialized"] is True
    assert g_pop["generation"] == tel["generation"]
    assert g_pop["total_culled"] == tel["total_culled"]
    assert g_pop["total_graduated"] == tel["total_graduated"]
    assert g_pop["nursery_count"] == tel["nursery_count"]
    assert len(g_pop["top_formulas"]) >= 1
    assert sum(g_pop["csevo_weights"].values()) == pytest.approx(1.0, abs=1e-4)
    assert sum(g_pop["adahedge_weights"].values()) == pytest.approx(1.0, abs=1e-4)

    txt_pop = format_evolution_summary(rep_pop)
    assert "V4.5 自研自进化基因舱与反事实平行宇宙诊断" in txt_pop
    assert f"第 {g_pop['generation']} 代" in txt_pop
    assert g_pop["top_formulas"][0]["formula"] in txt_pop
    assert "CSEvo 反事实影子账本权重" in txt_pop


def test_dashboard_api_state_fallbacks_and_v45_html_rendering(tmp_path: Path) -> None:
    sample_v45 = {
        "experimental_mode": "csevo",
        "as_of_date": "2026-11-23",
        "generation": 4,
        "total_culled": 9,
        "total_graduated": 2,
        "nursery_count": 10,
        "graduated_active_count": 2,
        "population_size": 12,
        "top_formula": "spow(KalmanSNR + BaseScore)",
        "top_formula_ic": 0.0842,
        "top_formulas": [
            {
                "organism_id": "evo_1",
                "formula": "spow(KalmanSNR + BaseScore)",
                "ema_ic": 0.0842,
                "oos_t_stat": 2.31,
                "is_graduated": True,
            }
        ],
        "csevo_weights": {"v3_anchor": 0.16, "v4_wdro": 0.52, "v45_sym_evo": 0.32},
        "adahedge_weights": {"BaseScore": 0.62, "HermLevy": 0.12, "SymEvo": 0.26},
        "conformal_alpha": 0.14,
        "conformal_quantile": 0.42,
        "hawkes_eta": 0.31,
        "wasserstein_sw2": 0.88,
        "wasserstein_fragility": 0.45,
        "tda_h1_loop": 0.27,
        "tda_instability_ratio": 1.08,
        "koopman_radius": 0.94,
        "lw_shrinkage_delta": 0.33,
        "top_lead_lag_pair": "NVDA->AMD (+0.412)",
    }

    # 1. Fallback to evolved_genome.json when status.json & alpha_state.json do not exist yet
    d1 = tmp_path / "case_genome"
    d1.mkdir()
    (d1 / "evolved_genome.json").write_text(json.dumps({"telemetry": sample_v45}), encoding="utf-8")
    p1 = build_status_payload(
        status_path=d1 / "status.json",
        paper_ledger_path=d1 / "paper.json",
        logs_dir=d1 / "logs",
    )
    assert p1["experimental_v45"]["generation"] == 4
    assert p1["experimental_v45"]["top_formula"] == "spow(KalmanSNR + BaseScore)"

    # 2. Fallback to alpha_state.json when status.json is absent
    d2 = tmp_path / "case_alpha"
    d2.mkdir()
    (d2 / "alpha_state.json").write_text(
        json.dumps({"day": "2026-11-23", "experimental_v45": {**sample_v45, "generation": 5}}),
        encoding="utf-8",
    )
    p2 = build_status_payload(
        status_path=d2 / "status.json",
        paper_ledger_path=d2 / "paper.json",
        logs_dir=d2 / "logs",
    )
    assert p2["experimental_v45"]["generation"] == 5

    # 3. Live HTTP server /api/state, /api/status, and / HTML card rendering
    d3 = tmp_path / "case_http"
    d3.mkdir()
    status_path = d3 / "status.json"
    status_path.write_text(
        json.dumps({
            "mode": "paper",
            "strategy_mode": "alpha_stock_swing",
            "cash": 10_000.0,
            "equity": 10_000.0,
            "experimental_v45": sample_v45,
        }),
        encoding="utf-8",
    )
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=status_path,
        paper_ledger_path=d3 / "paper.json",
        live_ledger_path=d3 / "live.json",
        validation_path=d3 / "val.json",
        kill_switch_path=d3 / "KILL_SWITCH",
        logs_dir=d3 / "logs",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        for ep in ("/api/state", "/api/status"):
            data = json.loads(urllib.request.urlopen(base + ep).read().decode("utf-8"))
            assert data["experimental_v45"]["generation"] == 4
            assert data["experimental_v45"]["top_lead_lag_pair"] == "NVDA->AMD (+0.412)"
            assert data["experimental_v45"]["csevo_weights"]["v45_sym_evo"] == pytest.approx(0.32)

        bundle = "\n".join(
            urllib.request.urlopen(base + route).read().decode("utf-8")
            for route in ("/", "/static/styles.css", "/static/i18n.js", "/static/app_core.js", "/static/app_panels.js")
        )
        for token in (
            "实验数学流形 & 自进化基因舱 1.0",
            "Experimental Math",
            "SE-SymEvo 符号基因演化舱",
            "育苗观察舱 (t≥1.6 锁)",
            "CSEvo 反事实平行影子账本权重条",
            "轨道 A · 规则基线",
            "轨道 B · 拓扑鲁棒 WDRO",
            "轨道 C · 谱同调符号自进化",
            "Hawkes 传染临界度",
            "Sliced-Wasserstein SW",
            "TDA 持续同调环流",
            "Koopman 谱半径",
            "ACI 保形覆盖率",
            "Ledoit-Wolf 收缩强度",
            "厄米特 Lévy 领涨→补涨对",
            "renderExperimentalV45",
        ):
            assert token in bundle, f"Missing V4.5 dashboard token: {token}"
    finally:
        srv.shutdown()
        srv.server_close()
