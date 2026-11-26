"""Comprehensive tests for PrismQuant V5 Experimental Frontier Lab."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pytest

from quant_system.cli_console import QuantDeveloperConsole
from quant_system.dashboard.server import create_server
from quant_system.experimental import (
    BLACK_SWAN_SCENARIOS,
    analyze_dealer_gex_and_rnd,
    analyze_rmt_fisher_rao_regime,
    build_parametric_fallback_chain,
    fuse_adversarial_probabilities,
    load_symbol_chain_or_synthetic,
    rmt_denoise_correlation,
    run_adversarial_ic_debate,
    run_black_swan_sandbox,
    spd_fisher_rao_distance,
)


def test_black_swan_sandbox_monotonic_quantiles_and_hard_stop_protection() -> None:
    res1 = run_black_swan_sandbox(
        scenario="lehman_2008",
        portfolio_weights={"NVDA": 0.35, "AVGO": 0.35, "MU": 0.30},
        initial_equity=10_000.0,
        n_paths=800,
        horizon_days=20,
        seed=123,
    )
    res2 = run_black_swan_sandbox(
        scenario="lehman_2008",
        portfolio_weights={"NVDA": 0.35, "AVGO": 0.35, "MU": 0.30},
        initial_equity=10_000.0,
        n_paths=800,
        horizon_days=20,
        seed=123,
    )
    assert res1 == res2
    assert res1["portfolio_source"] == "active_holdings"
    assert res1["cvar_99_pct"] > res1["unhedged_cvar_99_pct"]
    assert res1["stop_saved_tail_pct"] > 0.0

    fc = res1["fan_chart"]
    assert len(fc["days"]) == 21
    for i in range(21):
        assert fc["p5"][i] <= fc["p25"][i] <= fc["p50"][i] <= fc["p75"][i] <= fc["p95"][i]

    # Verify Stationary Block Bootstrap path with historical returns matrix
    rng = np.random.default_rng(7)
    hist = rng.normal(-0.002, 0.025, size=(40, 3))
    for scen_id in BLACK_SWAN_SCENARIOS:
        out = run_black_swan_sandbox(
            scenario=scen_id,
            portfolio_weights={"NVDA": 0.4, "MSFT": 0.3, "QQQ": 0.3},
            historical_returns=hist,
            n_paths=200,
            horizon_days=12,
            seed=9,
        )
        assert out["scenario"] == scen_id
        assert 0.0 <= out["survival_above_85pct_prob"] <= 100.0


def test_dealer_gex_and_breeden_litzenberger_rnd_invariants(tmp_path: Path) -> None:
    low_skew_df = build_parametric_fallback_chain("SPY", spot=600.0, base_iv=0.16, put_skew=-0.03, smile_curv=0.10)
    high_skew_df = build_parametric_fallback_chain("SPY", spot=600.0, base_iv=0.36, put_skew=-0.35, smile_curv=0.35)

    calm = analyze_dealer_gex_and_rnd(low_skew_df, symbol="SPY")
    panic = analyze_dealer_gex_and_rnd(high_skew_df, symbol="SPY")

    assert abs(calm["rnd"]["density_integral"] - 1.0) < 0.02
    assert abs(panic["rnd"]["density_integral"] - 1.0) < 0.02
    assert panic["rnd"]["left_tail_10pct_prob"] > calm["rnd"]["left_tail_10pct_prob"]
    assert calm["put_wall_strike"] < calm["call_wall_strike"]
    assert len(calm["strike_profile"]) >= 8

    # Verify real OPRA parquet loading path
    day_dir = tmp_path / "2026-11-25"
    day_dir.mkdir(parents=True)
    pq_path = day_dir / "NVDA.parquet"
    nvda_df = build_parametric_fallback_chain("NVDA", spot=145.0)
    nvda_df.to_parquet(pq_path, index=False)

    loaded_df, src, snap_date = load_symbol_chain_or_synthetic("NVDA", tmp_path)
    assert src == "opra_parquet"
    assert snap_date == "2026-11-25"
    nvda_res = analyze_dealer_gex_and_rnd(loaded_df, symbol="NVDA", data_source=src, snapshot_date=snap_date)
    assert nvda_res["symbol"] == "NVDA"
    assert nvda_res["spot"] == pytest.approx(145.0)


def test_adversarial_ic_debate_entropy_and_llm_fallback() -> None:
    # High symmetric disagreement -> high Shannon entropy & scaled-down size
    high_conflict = fuse_adversarial_probabilities(0.82, 0.76)
    assert 0.65 <= high_conflict["disagreement_entropy"] <= 1.0
    assert high_conflict["verdict"] in {"SCALE_HALF", "VETO"}
    assert high_conflict["position_scale"] <= 0.65

    # Severe bear risk -> hard VETO
    vetoed = fuse_adversarial_probabilities(0.75, 0.85)
    assert vetoed["verdict"] == "VETO"
    assert vetoed["position_scale"] == 0.0

    # Clear bull edge & low bear risk -> APPROVE
    approved = fuse_adversarial_probabilities(0.82, 0.22)
    assert approved["verdict"] == "APPROVE"
    assert approved["position_scale"] >= 0.70

    # Mock live LLM JSON mode
    live_res = run_adversarial_ic_debate(
        "NVDA",
        context={"return_20d": 0.08},
        mode="llm",
        lang="en",
        llm_complete_fn=lambda _s, _u: {
            "bull_prob": 0.78,
            "bear_risk_prob": 0.28,
            "bull_thesis": ["Strong datacenter demand", "Positive GEX support"],
            "bear_thesis": ["Elevated valuation multiple"],
            "cro_note": "Approved at 0.85x size.",
            "_provider_model": "openai/gpt-6.2-astra",
        },
    )
    assert live_res["engine_mode"] == "llm_live_debate"
    assert live_res["verdict"] == "APPROVE"
    assert live_res["provider_model"] == "openai/gpt-6.2-astra"

    # Failing LLM cleanly degrades to $0 heuristic fallback
    fb_res = run_adversarial_ic_debate(
        "MU",
        mode="llm",
        llm_complete_fn=lambda _s, _u: (_ for _ in ()).throw(RuntimeError("Daily cap exceeded")),
    )
    assert fb_res["engine_mode"] == "heuristic_fallback"
    assert "Daily cap exceeded" in fb_res["fallback_reason"]


def test_rmt_denoising_spd_and_fisher_rao_affine_invariance() -> None:
    rng = np.random.default_rng(2026)
    n_assets = 8
    t_obs = 60
    mkt = rng.normal(0.0, 0.015, size=(t_obs, 1))
    rets = 0.65 * mkt + rng.normal(0.0, 0.018, size=(t_obs, n_assets))

    rmt = rmt_denoise_correlation(rets, detone=False)
    c_den = rmt["denoised_corr"]
    assert c_den.shape == (n_assets, n_assets)
    assert np.allclose(c_den, c_den.T, atol=1e-10)
    assert np.allclose(np.diag(c_den), 1.0, atol=1e-6)
    assert float(np.min(np.linalg.eigvalsh(c_den))) > 0.0

    rmt_detoned = rmt_denoise_correlation(rets, detone=True)
    assert float(np.min(np.linalg.eigvalsh(rmt_detoned["denoised_corr"]))) > 0.0

    cov_a = np.cov(rets[:30], rowvar=False)
    cov_b = np.cov(rets[30:], rowvar=False)
    assert spd_fisher_rao_distance(cov_a, cov_a) == 0.0
    d_ab = spd_fisher_rao_distance(cov_a, cov_b)
    d_ba = spd_fisher_rao_distance(cov_b, cov_a)
    assert d_ab > 0.0
    assert abs(d_ab - d_ba) < 1e-9

    # Affine invariance d_FR(P A P^T, P B P^T) == d_FR(A, B) under ridge=0-like high conditioning
    p_mat = np.eye(n_assets) + 0.15 * rng.standard_normal((n_assets, n_assets))
    d_trans = spd_fisher_rao_distance(p_mat @ cov_a @ p_mat.T, p_mat @ cov_b @ p_mat.T, ridge=1e-9)
    d_orig = spd_fisher_rao_distance(cov_a, cov_b, ridge=1e-9)
    assert abs(d_trans - d_orig) < 1e-3

    # Correlation breakdown shift detection
    calm_seg = rng.normal(0.0, 0.01, size=(45, 6))
    common_crash = rng.normal(-0.02, 0.035, size=(20, 1))
    crash_seg = common_crash + rng.normal(0.0, 0.004, size=(20, 6))
    reg = analyze_rmt_fisher_rao_regime(np.vstack([calm_seg, crash_seg]), recent_window=20, baseline_window=65)
    assert reg["regime"] in {"REGIME_SHIFT", "CORRELATION_BREAKDOWN"}
    assert reg["de_risk_multiplier"] < 1.0


def test_server_lab_endpoints_and_csrf_guards(tmp_path: Path) -> None:
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.dpapi.json"
    ledger_path = tmp_path / "paper_ledger.json"
    ledger_path.write_text(
        json.dumps({"cash": 4000.0, "positions": {"NVDA": {"quantity": 40, "avg_price": 150.0, "market_value": 6000.0}}}),
        encoding="utf-8",
    )

    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=cfg_path,
        secrets_path=sec_path,
        paper_ledger_path=ledger_path,
        options_snapshots_dir=tmp_path / "options",
        risk_radar_path=tmp_path / "radar.json",
        h19_watchlist_path=tmp_path / "h19.json",
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/lab/overview", timeout=5) as r:
            ov = json.loads(r.read().decode("utf-8"))
        assert ov["ok"] is True
        assert ov["stress"]["portfolio_source"] == "active_holdings"
        assert ov["gex"]["symbol"] == "SPY"
        assert "fisher_rao_distance" in ov["rmt"]

        # Missing CSRF token on POST /api/lab/stress -> 403
        bad_req = urllib.request.Request(
            f"{base}/api/lab/stress",
            data=json.dumps({"scenario": "covid_2020"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(bad_req, timeout=5)
        assert exc_info.value.code == 403

        # Valid CSRF + Origin -> 200
        good_headers = {
            "Content-Type": "application/json",
            "Origin": base,
            "X-AIQ-Token": srv.csrf_token,
        }
        st_req = urllib.request.Request(
            f"{base}/api/lab/stress",
            data=json.dumps({"scenario": "covid_2020", "n_paths": 300}).encode("utf-8"),
            headers=good_headers,
            method="POST",
        )
        with urllib.request.urlopen(st_req, timeout=5) as r:
            st_out = json.loads(r.read().decode("utf-8"))
        assert st_out["ok"] is True
        assert st_out["stress"]["scenario"] == "covid_2020"

        db_req = urllib.request.Request(
            f"{base}/api/lab/debate",
            data=json.dumps({"symbol": "NVDA", "mode": "heuristic", "lang": "en"}).encode("utf-8"),
            headers=good_headers,
            method="POST",
        )
        with urllib.request.urlopen(db_req, timeout=5) as r:
            db_out = json.loads(r.read().decode("utf-8"))
        assert db_out["ok"] is True
        assert db_out["debate"]["symbol"] == "NVDA"

        # Toggle experimental flags via /api/settings
        cfg_req = urllib.request.Request(
            f"{base}/api/settings",
            data=json.dumps({"config": {"exp_ic_debate_enabled": True, "exp_black_swan_enabled": False}}).encode("utf-8"),
            headers=good_headers,
            method="POST",
        )
        with urllib.request.urlopen(cfg_req, timeout=5) as r:
            cfg_out = json.loads(r.read().decode("utf-8"))
        assert cfg_out["ok"] is True
        assert cfg_out["settings"]["config"]["exp_ic_debate_enabled"] is True
        assert cfg_out["settings"]["config"]["exp_black_swan_enabled"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_cli_lab_subcommands_trilingual_and_json(tmp_path: Path) -> None:
    outputs: list[str] = []
    cli = QuantDeveloperConsole(
        config_path=tmp_path / "cfg.json",
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "kill.flag",
        paper_ledger_path=tmp_path / "ledger.json",
        risk_radar_path=tmp_path / "radar.json",
        h19_watchlist_path=tmp_path / "h19.json",
        print_fn=outputs.append,
        use_rich=False,
        initial_lang="en",
    )

    for cmd in (
        "lab status --json",
        "lab stress flash_crash_spread --json",
        "lab gex QQQ --json",
        "lab debate NVDA --json",
        "lab rmt --json",
        "lab disable gex --json",
        "lab enable all",
    ):
        outputs.clear()
        rc = cli.execute_line(cmd)
        assert rc == 0, f"CLI failed on {cmd}: {outputs}"
        if "--json" in cmd:
            parsed = json.loads("\n".join(outputs))
            assert isinstance(parsed, dict)


def test_deepseek_reasoning_length_truncation_auto_expands_and_succeeds(tmp_path: Path) -> None:
    from quant_system.llm.provider_gateway import UnifiedLLMClient
    from quant_system.runtime_config import UserRuntimeConfig

    calls: list[dict] = []

    def _mock_http_post(_url: str, _headers: dict[str, str], body: bytes, _timeout: float) -> dict:
        req = json.loads(body.decode("utf-8"))
        calls.append(req)
        if len(calls) == 1:
            return {
                "choices": [{
                    "finish_reason": "length",
                    "message": {
                        "content": '{"bull_prob": 0.65, "bear_risk_prob": 0.45, "cro_note": "truncated',
                        "reasoning_content": "deep thinking...",
                    },
                }],
                "usage": {
                    "prompt_tokens": 180,
                    "completion_tokens": req["max_tokens"],
                    "completion_tokens_details": {"reasoning_tokens": 700},
                },
            }
        return {
            "choices": [{
                "finish_reason": "stop",
                "message": {
                    "content": '{"bull_prob": 0.68, "bear_risk_prob": 0.34, "bull_thesis": ["AI growth"], "bear_thesis": ["High vol"], "cro_note": "Scale cleanly."}',
                },
            }],
            "usage": {
                "prompt_tokens": 180,
                "completion_tokens": 140,
                "completion_tokens_details": {"reasoning_tokens": 40},
            },
        }

    cfg = UserRuntimeConfig(llm_provider="deepseek", llm_model="deepseek-flash", llm_max_tokens=1024, llm_cost_cap_usd=10.0)
    usage_p = tmp_path / "usage.json"
    client = UnifiedLLMClient(
        cfg,
        usage_path=usage_p,
        lock_path=tmp_path / "usage.lock",
        key_provider=lambda: "sk-test",
        http_post=_mock_http_post,
    )

    out = client.complete_json("sys", "user", max_tokens=900)
    assert out["bull_prob"] == pytest.approx(0.68)
    assert len(calls) == 2
    assert calls[0]["max_tokens"] == 900
    assert calls[1]["max_tokens"] >= 2560

    summary = client.usage_summary()
    assert summary["reserved_usd"] == 0.0
    assert summary["spent_usd"] > 0.0
    ledger = json.loads(usage_p.read_text(encoding="utf-8"))
    statuses = [r["status"] for r in ledger["requests"]]
    assert statuses == ["truncated", "ok"]
