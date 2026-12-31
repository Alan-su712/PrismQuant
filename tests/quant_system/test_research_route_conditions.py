"""调度与影跑的条件提交，所有配置、线程和试验均隔离。"""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from quant_system.dashboard import routes_research_os as routes
from quant_system.research_os import ai_central_dispatcher as dispatch
from tests.quant_system.test_research_dispatch_authorization import pair as pair


def _post(tail, body):
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, status=200: replies.append((status, data)))
    assert routes.handle_research_os_post(handler, SimpleNamespace(), "/api/research/" + tail, body)
    assert len(replies) == 1
    return replies[0]


@pytest.mark.parametrize("endpoint,method,body", [
    ("step", "step_forward_paper", {}),
    ("toggle", "toggle_active", {"active": False}),
    ("parity-audit", "audit_paper_backtest_parity", {}),
    ("promote-candidate", "promote_to_live_candidate", {"note": "模拟预览", "force": True}),
])
@pytest.mark.parametrize("conditional", [False, True])
def test_shadow_rejects_dispatch_version_before_action(monkeypatch, endpoint, method, body, conditional):
    action = Mock(return_value={"ok": True})
    monkeypatch.setattr(routes, "_shadow_for", lambda _: SimpleNamespace(**{method: action}))
    expected = {"deployment_id": "fixture", "state_generation": 1}
    params = dict(body, expected=expected) if conditional else body
    path = "shadow/" + endpoint
    status, res = _post(path, dict(params, expected_revision="f" * 32))
    assert status == 400 and not res["ok"]
    action.assert_not_called()
    assert _post(path, params)[0] == 200
    action.assert_called_once()
    assert action.call_args.kwargs.get("expected") == (expected if conditional else None)


@pytest.fixture
def local_dispatch(pair, monkeypatch):
    app, _, calls = pair
    work = []
    monkeypatch.setattr(routes, "_dispatcher_for", lambda _: app)
    monkeypatch.setattr(dispatch, "threading", SimpleNamespace(
        Thread=lambda **kw: SimpleNamespace(start=lambda: work.append(kw["target"]))))
    app.update_config({"market_mode": "tradfi", "interval": "1h"})
    return app, calls, work


@pytest.mark.parametrize("endpoint", ["run-now", "config"])
@pytest.mark.parametrize("patch", [
    {"market_mode": "other"}, {"market_mode": False}, {"market": "crypto", "market_mode": "tradfi"},
    {"interval": "17m"}, {"interval": "1m"}, {"interval": "1w"}, {"interval": None},
    {"expected": {}}, {"unknown_flag": True},
])
def test_invalid_dispatch_does_not_run_or_change_revision(local_dispatch, endpoint, patch):
    app, calls, work = local_dispatch
    before = app.config_path.read_bytes()
    body = {"expected_revision": app.get_status()["config_revision"], "use_llm": False, **patch}
    status, res = _post("dispatcher/" + endpoint, body)
    assert status == 400 and not res["ok"]
    assert not work and not calls and app.config_path.read_bytes() == before


@pytest.mark.parametrize("patch", [
    {"market": "crypto"}, {"tradfi_market_pool": "crypto"}, {"crypto_market_pool": "tradfi_50"},
    {"tradfi_interval": "1m"}, {"crypto_interval": "3h"},
    {"cycle_minutes": True}, {"cycle_minutes": None}, {"cycle_minutes": 15.7},
    {"limit": False}, {"limit": []}, {"limit": "wrong"},
])
def test_config_does_not_substitute_defaults(local_dispatch, patch):
    app, _, _ = local_dispatch
    before = app.config_path.read_bytes()
    assert _post("dispatcher/config", patch)[0] == 400
    assert app.config_path.read_bytes() == before


@pytest.mark.parametrize("patch", [
    {"auto_enabled": False}, {"allow_factor_incubation": False}, {"auto_shadow_sync": False},
    {"market_mode": "tradfi"}, {"cycle_minutes": 45}, {"cycle_minutes": 60.0, "limit": 1500},
    {"auto_enabled": False, "market_mode": "both", "cycle_minutes": 60, "interval": "15m"},
    {"tradfi_market_pool": "tradfi_50", "tradfi_interval": "1d",
     "crypto_market_pool": "crypto_broad", "crypto_interval": "5m"},
])
def test_legacy_and_conditional_config(local_dispatch, patch):
    app, _, _ = local_dispatch
    for conditional in (False, True):
        params = {"expected_revision": app.get_status()["config_revision"]} if conditional else {}
        code, out = _post("dispatcher/config", {**patch, **params})
        assert code == 200 and out["ok"]
        assert all(out["config"][k] == v for k, v in patch.items())


@pytest.mark.parametrize("minutes,count,expected", [
    ("10", "5_000", (10, 5000)), (1440.0, 500, (1440, 500)), (5, "6000", (10, 5000)), (2000, 1, (1440, 500)),
])
def test_config_preserves_integer_limits(local_dispatch, minutes, count, expected):
    app, _, _ = local_dispatch
    body = {"cycle_minutes": minutes, "limit": count, "expected_revision": app.get_status()["config_revision"]}
    status, res = _post("dispatcher/config", body)
    assert status == 200 and (res["config"]["cycle_minutes"], res["config"]["limit"]) == expected


def test_dispatch_same_selection_and_default_run(local_dispatch):
    app, calls, work = local_dispatch
    code, out = _post("dispatcher/config", {"market": "CRYPTO", "market_mode": "crypto", "cycle_minutes": "45"})
    assert code == 200 and out["config"]["market_mode"] == "crypto"
    assert out["config"]["cycle_minutes"] == 45
    assert _post("dispatcher/run-now", {})[0] == 200
    assert app.get_status()["active_run"]["interval"] == "1h"
    work.pop()()
    assert calls[0]["market_mode"] == "crypto" and calls[0]["interval"] is None
    assert app.get_status()["config_revision"] == out["status"]["config_revision"]


@pytest.mark.parametrize("market,interval", [
    ("tradfi", "5m"), ("tradfi_50", "15m"), ("crypto", "1h"), ("crypto_broad", "4h"), ("both", "1d"),
])
def test_dispatch_honors_explicit_selection(local_dispatch, market, interval):
    app, calls, work = local_dispatch
    for params in ({"market_mode": market}, {"market": market}, {
        "market": market, "market_mode": market.upper(), "use_llm": False,
        "expected_revision": app.get_status()["config_revision"], "force_sync": False,
    }):
        assert _post("dispatcher/run-now", dict(params, interval=interval))[0] == 200
        work.pop()()
        data = calls.pop()
        assert data["market_mode"] == market and data["interval"] == interval and data["use_llm"] is False
