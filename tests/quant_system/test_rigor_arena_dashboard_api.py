"""AlphaForge 防过拟合/零未来函数 & 3 槽位影子竞技场 Dashboard HTTP API 端到端测试。"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from quant_system.dashboard.server import DashboardServer


def _http_json(
    base_url: str,
    path: str,
    *,
    method: str = "GET",
    body: dict | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req_headers = {"Accept": "application/json", "Origin": base_url}
    if data is not None:
        req_headers["Content-Type"] = "application/json"
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=req_headers)
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return int(err.code), parsed


@pytest.fixture()
def rigor_server(tmp_path: Path):
    srv = DashboardServer(
        ("127.0.0.1", 0),
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        kill_switch_path=tmp_path / "kill.flag",
        runtime_config_path=tmp_path / "runtime_config.json",
        secrets_path=tmp_path / "secrets.json",
        enable_background_feeds=False,
    )
    srv.research_saved_runs_path = tmp_path / "saved_runs.json"
    srv.research_warehouse_path = tmp_path / "research_os" / "market_warehouse.duckdb"
    port = srv.server_address[1]
    base_url = f"http://127.0.0.1:{port}"
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        yield srv, base_url
    finally:
        srv.shutdown()
        srv.server_close()


def test_rigor_overview_and_prefix_invariance_causal_vs_lookahead(rigor_server):
    srv, base_url = rigor_server
    csrf = {"X-PrismQuant-Token": srv.csrf_token}

    # 1. GET /api/research/rigor/overview
    code, ov = _http_json(base_url, "/api/research/rigor/overview")
    assert code == 200
    assert ov["ok"] is True
    assert ov["paper_only"] is True
    assert ov["live_unlock_allowed"] is False
    assert ov["stage6_gates"]["cpcv_pbo_max"] == 0.25
    assert ov["stage6_gates"]["arena_max_slots"] == 3
    assert "graveyard" in ov and "arena" in ov

    # 2. 严格因果公式应通过前缀不变性校验
    code_ok, res_ok = _http_json(
        base_url,
        "/api/research/rigor/verify-formula",
        method="POST",
        headers=csrf,
        body={"formula": "cs_zscore(ret_5)", "market": "tradfi", "interval": "1h", "n_bars": 120},
    )
    assert code_ok == 200
    assert res_ok["ok"] is True
    assert res_ok["prefix_invariance"]["passed"] is True
    assert float(res_ok["prefix_invariance"]["max_abs_diff"] or 0.0) <= 1e-10
    assert res_ok["verdict"] != "LEAKAGE_BLOCKED"
    assert isinstance(res_ok["gp2013_tau"]["tau_gp"], int)

    # 3. 含未来函数 / 非法前瞻算子公式必须被拦截（编译拒绝或前缀漂移拦截）
    code_bad, res_bad = _http_json(
        base_url,
        "/api/research/rigor/verify-formula",
        method="POST",
        headers=csrf,
        body={"formula": "ts_delay(ret_1, -1)", "market": "tradfi", "interval": "1h", "n_bars": 120},
    )
    assert code_bad == 200
    assert (not res_bad.get("ok")) or (res_bad.get("verdict") in {"LEAKAGE_BLOCKED", "COMPILE_ERROR"})


def test_rigor_autopsy_and_gp2013_tau(rigor_server):
    srv, base_url = rigor_server
    csrf = {"X-PrismQuant-Token": srv.csrf_token}
    code, res = _http_json(
        base_url,
        "/api/research/rigor/autopsy",
        method="POST",
        headers=csrf,
        body={"formula": "cs_rank(ret_1)", "market": "tradfi", "interval": "1h", "fee_bps": 5.0, "n_bars": 140},
    )
    assert code == 200
    assert res["ok"] is True
    assert res["report"]["cause"]
    assert res["report"]["canonical_hash"]
    assert 3 <= int(res["gp2013_tau"]["tau_gp"]) <= 48


def test_arena_enroll_step_evaluate_and_auth_protection(rigor_server, monkeypatch):
    from datetime import datetime, timezone
    from quant_system.research_os import data_warehouse as wh
    from quant_system.research_os import shadow_paper_bridge as shadow

    srv, base_url = rigor_server
    csrf = {"X-PrismQuant-Token": srv.csrf_token}

    # 截面公式不得在单标的引擎中变为另一套时序策略。
    c1, r1 = _http_json(
        base_url,
        "/api/research/arena/enroll",
        method="POST",
        headers=csrf,
        body={
            "formula": "cs_zscore(ret_5)",
            "market": "tradfi",
            "interval": "1h",
            "label_cn": "因果动量挑战者A",
        },
    )
    assert c1 == 200 and not r1["ok"] and r1["code"] == "CROSS_SECTION_REQUIRED"
    c1, r1 = _http_json(base_url, "/api/research/arena/enroll", method="POST", headers=csrf,
                        body={"formula": "ret_5", "symbol": "SPY", "market": "tradfi", "interval": "1m"})
    assert c1 == 200
    assert r1["ok"] is True
    assert r1["slot_id"] == "slot_1"
    assert r1["live_unlock_allowed"] is False

    # 空库不能靠合成价格计步。随后录入临时仓库回执，验证收盘价模拟的成功路径。
    c2, r2 = _http_json(base_url, "/api/research/arena/step", method="POST", headers=csrf, body={})
    assert c2 == 400 and r2["code"] == "UNVERIFIED_PANEL"
    start = 1704292500

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(start + 120 * 60 + 2, tz=tz)

    monkeypatch.setattr(shadow, "datetime", Clock)
    monkeypatch.setattr(wh, "_receipt_ns", lambda: int(Clock.now(timezone.utc).timestamp())*1_000_000_000)
    monkeypatch.setattr(shadow, "_try_fetch_live_quotes", lambda *a: ({}, "warehouse_last_close"))
    rows = [{"t": start + i*60, "o": 100., "h": 102., "l": 99., "v": 500., "c": 100.+(i%4)/4}
            for i in range(120)]
    wh.upsert_rich_bars("tradfi", "SPY", "1m", rows, db_path=srv.research_warehouse_path, source="schwab_1m_bvc")
    with wh.warehouse_connection(srv.research_warehouse_path) as con:
        con.execute("UPDATE rich_bar_versions SET received_ns=(ts+61)*1000000000, available_ts=ts+61")
    c2, r2 = _http_json(base_url, "/api/research/arena/step", method="POST", headers=csrf, body={"fee_bps": 4.0})
    assert c2 == 200
    assert r2["ok"] is True
    assert r2["paper_only"] is True
    assert r2["simulation_only"] and r2["source_verified"] is False
    assert r2["quote_source"] == "warehouse_last_close" and r2["global_step_id"] == 1

    # 3. 排行榜只读评估（强制禁止自动实盘晋升）
    c3, r3 = _http_json(base_url, "/api/research/arena/status")
    assert c3 == 200
    assert r3["ok"] is True
    assert r3["live_unlock_allowed"] is False

    c4, r4 = _http_json(base_url, "/api/research/arena/evaluate", method="POST", headers=csrf, body={"min_steps": 5})
    assert c4 == 200
    assert r4["ok"] is True
    assert r4["live_unlock_allowed"] is False

    # 4. 开启本地管理员密码保护后，未携带会话 Cookie 必须返回 401
    st_auth, _, _ = srv.auth_manager.setup_account(
        enabled=True,
        username="admin",
        password="StrongPassword!123",
        display_name="Admin",
    )
    assert st_auth == 200
    c_unauth, r_unauth = _http_json(base_url, "/api/research/rigor/overview")
    assert c_unauth == 401
    assert r_unauth["code"] == "ADMIN_AUTH_REQUIRED"


@pytest.mark.parametrize("horizon", [1, 4, 24])
def test_autopsy_outside_prices_cannot_change_training_labels(rigor_server, monkeypatch, horizon):
    import numpy as np
    from quant_system.dashboard import routes_research_os as routes
    from quant_system.research_os import autopsy_synthesizer as synth
    from quant_system.research_os.panel_alpha_algebra import PanelFeatureBundle

    srv, base_url = rigor_server
    n, stop = 100, 70
    base = 100. + np.arange(n)[:, None] * np.arange(1., 5.)[None, :]
    mask = np.ones_like(base, dtype=bool)
    mask[40, 0] = False
    records = []

    def diagnose(formula, factor, future, **kwargs):
        records.append((factor.copy(), future.copy(), kwargs["raw_1bar_ret_is"].copy()))
        return {"cause": "合成对照"}

    monkeypatch.setattr(synth, "diagnose_factor_autopsy", diagnose)
    for shock in (.01, 100.):
        prices = base.copy()
        prices[stop:] *= shock
        ret = np.zeros_like(prices)
        ret[1:] = prices[1:] / prices[:-1] - 1
        panel = PanelFeatureBundle(list("ABCD"), list(range(n)), {"close": prices, "ret_1": ret}, mask, mask, mask)
        monkeypatch.setattr(routes, "_load_rigor_panel_bundle", lambda *a, **kw: (panel, "deterministic_benchmark", panel.symbols, False))
        code, payload = _http_json(base_url, "/api/research/rigor/autopsy", method="POST",
                                   headers={"X-PrismQuant-Token": srv.csrf_token},
                                   body={"formula": "ret_1", "horizon": horizon, "n_bars": n})
        assert code == 200 and payload["ok"] and payload["is_bars_slice"] == stop
    for left, right in zip(*records, strict=True):
        np.testing.assert_allclose(left, right, equal_nan=True)
    _, future, one = records[0]
    assert np.isnan(future[-horizon:]).all() and np.isnan(one[-1]).all()
    assert np.isnan(future[40-horizon, 0]) and np.isnan(future[40, 0])
    np.testing.assert_allclose(future[5], base[5+horizon]/base[5]-1)
    np.testing.assert_allclose(one[5], base[6]/base[5]-1)


def test_verification_uses_whole_horizon_and_marks_diagnostics(rigor_server, monkeypatch):
    import numpy as np
    from quant_system.research_os import panel_alpha_algebra as algebra

    srv, base_url = rigor_server
    expected = []
    seen = []
    verify = algebra.verify_formula_prefix_invariance
    evaluate = algebra.evaluate_panel_orthogonality_and_ic

    def record_panel(formula, bundle, **kw):
        px = bundle.fields["close"]
        expected.append(px[4:] / px[:-4] - 1.)
        return verify(formula, bundle, **kw)

    def record_returns(*args, **kw):
        seen.append(kw["fwd_ret_mat"].copy())
        return evaluate(*args, **kw)

    monkeypatch.setattr(algebra, "verify_formula_prefix_invariance", record_panel)
    monkeypatch.setattr(algebra, "evaluate_panel_orthogonality_and_ic", record_returns)
    code, resp = _http_json(base_url, "/api/research/rigor/verify-formula", method="POST",
                            headers={"X-PrismQuant-Token": srv.csrf_token},
                            body={"formula": "ret_1", "n_bars": 120, "horizon": 4})
    assert code == 200 and resp["ok"]
    valid = np.isfinite(seen[0][:-4])
    assert np.sum(valid) > 4
    np.testing.assert_allclose(seen[0][:-4][valid], expected[0][valid])
    assert np.isnan(seen[0][-4:]).all()
    assert resp["data_source"] == "deterministic_benchmark" and resp["diagnostic_only"]
    assert resp["verdict"] != "PASS" and resp["live_unlock_allowed"] is False


@pytest.mark.parametrize("market,interval,periods", [
    ("tradfi", "1m", 98280.), ("tradfi_50", "1h", 1638.), ("crypto", "15m", 35040.), ("crypto_broad", "1d", 365.),
])
def test_diagnostic_periods_match_requested_market_and_interval(rigor_server, monkeypatch, market, interval, periods):
    from quant_system.research_os import autopsy_synthesizer as synth
    from quant_system.research_os import purged_validation as validation

    srv, base_url = rigor_server
    observed = []
    check = validation.check_anti_degeneracy
    diagnose = synth.diagnose_factor_autopsy

    def record_check(*a, **kw):
        observed.append(kw.get("periods_per_year"))
        return check(*a, **kw)

    def record_diagnose(*a, **kw):
        observed.append(kw.get("periods_per_year"))
        return diagnose(*a, **kw)

    monkeypatch.setattr(synth, "diagnose_factor_autopsy", record_diagnose)
    monkeypatch.setattr(validation, "check_anti_degeneracy", record_check)
    for action in ("verify-formula", "autopsy"):
        code, res = _http_json(base_url, "/api/research/rigor/" + action, method="POST",
                               headers={"X-PrismQuant-Token": srv.csrf_token},
                               body={"formula": "ret_1", "market": market, "interval": interval, "n_bars": 100})
        assert code == 200 and res["ok"]
    assert observed == [periods, periods]


def test_rigor_halt_leaves_original_weights_and_blocks_pass(rigor_server, monkeypatch):
    import numpy as np
    from quant_system.dashboard import routes_research_os as routes
    from quant_system.research_os import data_warehouse as dw, purged_validation as pv
    from quant_system.research_os.panel_alpha_algebra import build_aligned_feature_panel

    srv, url = rigor_server
    arrays = []

    def capture(values, **kwargs):
        arrays.append(values.copy())
        return {"passed": True}

    monkeypatch.setattr(pv, "check_anti_degeneracy", capture)
    panel = dw.generate_correlated_universe_benchmark(
        ["SPY", "QQQ", "MSFT", "AAPL", "NVDA"], interval="1h", count=180
    )
    for idx, bars in enumerate(panel.values()):
        for pos in (60, 61):
            p = (50 + idx * 50) * (1.1 if idx == 1 and pos == 61 else 1.0)
            bars[pos].update(c=p, h=p, l=p, o=p, v=1000.)
    for volume in (1000., 0.):
        panel["SPY"][61]["v"] = volume
        bundle = build_aligned_feature_panel(panel, market="tradfi", interval="1h")
        monkeypatch.setattr(routes, "_load_rigor_panel_bundle", lambda *a, **kw: (bundle, "warehouse_duckdb", list(panel), True))
        code, result = _http_json(
            url, "/api/research/rigor/verify-formula", method="POST",
            headers={"X-PrismQuant-Token": srv.csrf_token},
            body={"market": "tradfi", "interval": "1h", "horizon": 1, "formula": "close"},
        )
        assert code == 200 and result["ok"]
    np.testing.assert_allclose(arrays[0][:61], arrays[1][:61])
    assert result["unpriced_positions"] >= 1
    assert result["verdict"] == "DIAGNOSTIC_ONLY" and not result["anti_degeneracy"]["passed"]


def test_shadow_conditional_action_at_confirmed_generation(rigor_server, monkeypatch):
    from quant_system.dashboard import routes_research_os as routes

    srv, url = rigor_server
    bridge = routes._shadow_for(srv)

    def post(name, **body):
        return _http_json(url, "/api/research/shadow/" + name, method="POST", body=body,
                          headers={"X-PrismQuant-Token": srv.csrf_token})

    def status():
        return _http_json(url, "/api/research/shadow/status")[1]

    assert post("deploy-factor", formula="close", symbol="SPY")[0] == 200
    initial = status()
    expected = dict(deployment_id=initial["deployment_id"], state_generation=bridge._state_generation)
    assert post("toggle", active=False, expected=expected)[0] == 200
    assert post("toggle", active=True)[0] == 200
    monkeypatch.setattr(bridge, "_replay_audit", lambda *a: pytest.fail("旧版本不可发起审核"))
    for replacement in (False, True):
        if replacement:
            assert post("deploy-factor", formula="close", symbol="QQQ")[0] == 200
        before = bridge.state_path.read_bytes()
        for action, patch in (("toggle", {"active": False}), ("parity-audit", {}),
                              ("step", {}), ("promote-candidate", {"force": True})):
            code, result = post(action, expected=expected, **patch)
            assert code == 409 and result["code"] == "STALE_STATE"
            assert bridge.state_path.read_bytes() == before and not bridge.candidates_path.exists()
    current = status()
    assert initial["state_generation"] == expected["state_generation"]
    assert current["state_generation"] > initial["state_generation"]
    valid = {k: current[k] for k in expected}
    for invalid in (None, {}, dict(valid, state_generation=True), dict(valid, deployment_id=1),
                    dict(valid, state_generation=1.0), dict(valid, other=True)):
        assert post("toggle", active=False, expected=invalid)[0] == 400
        assert bridge.state_path.read_bytes() == before
    assert post("toggle", active=False, expected=valid)[0] == 200
    assert not status()["active"]


def test_dispatcher_conditional_requests_are_exact(rigor_server, monkeypatch):
    from quant_system.dashboard import routes_research_os as routes

    srv, url = rigor_server
    disp = routes._dispatcher_for(srv)

    def post(name, **body):
        return _http_json(url, "/api/research/dispatcher/" + name, method="POST", body=body,
                          headers={"X-PrismQuant-Token": srv.csrf_token})

    old = _http_json(url, "/api/research/dispatcher/status")[1]["config_revision"]
    code, updated = post("config", expected_revision=old, use_llm=False, cycle_minutes=47)
    new = updated["status"]["config_revision"]
    assert code == 200 and new != old and updated["status"]["config_valid"]
    before = disp.config_path.read_bytes()
    starts = []

    def attempt(**kw):
        disp._authorize_run(kw["use_llm"], kw["force_sync"], kw.get("expected_revision"))
        starts.append(kw)
        return {"ok": True}

    monkeypatch.setattr(disp, "run_now_async", attempt)
    assert post("config", expected_revision=old, cycle_minutes=51)[0] == 409
    assert post("run-now", expected_revision=old, use_llm=False)[0] == 409
    assert post("run-now", expected_revision=new, use_llm=True)[0] == 409
    assert post("run-now", expected_revision=new)[0] == 400
    for bad in (None, 0, "false", []):
        assert post("run-now", use_llm=False, force_sync=bad)[0] == 400
        assert post("run-now", use_llm=bad)[0] == 400
        assert post("config", expected_revision=bad, use_llm=False)[0] == 400
    assert starts == [] and disp.config_path.read_bytes() == before
    assert disp.kill_switch_path == srv.kill_switch_path
    assert post("run-now", expected_revision=new, use_llm=False, force_sync=False)[0] == 200
    assert len(starts) == 1 and starts[0]["expected_revision"] == new
    assert starts[0]["use_llm"] is False and starts[0]["force_sync"] is False
