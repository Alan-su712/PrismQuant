"""用隔离的两个空看板验证自动风控快照不会跟随启动时的页面。"""
from types import SimpleNamespace

import pytest

from quant_system import github_updater, risk_radar
from quant_system.broker import schwab_oauth
from quant_system.dashboard import autopilot_orchestrator as jobs
from quant_system.dashboard import routes_prediction_lab, server
from quant_system.net import dashboard_egress
from quant_system.prediction import auto_runner


@pytest.mark.parametrize("startup", [True, False])
@pytest.mark.parametrize("override", [False, True])
def test_scheduled_schwab_radar_does_not_write_to_crypto(tmp_path, monkeypatch, startup, override):
    default = tmp_path / "risk_radar.json"
    custom = tmp_path / "local.json" if override else None
    monkeypatch.setattr(risk_radar, "RISK_RADAR_PATH", default)
    crypto = risk_radar.radar_path_for_venue("binance")
    crypto.write_bytes(b"{}")
    config = SimpleNamespace(venue="binance", prediction_auto_enabled=False)
    for module in (jobs, server):
        monkeypatch.setattr(module, "load_runtime_config", lambda _: config)
    monkeypatch.setattr(schwab_oauth, "ready", lambda: True)
    monkeypatch.setattr(schwab_oauth, "warmup_client_async", lambda: None)
    monkeypatch.setattr(auto_runner, "get_prediction_auto_runner", lambda **kw: None)
    monkeypatch.setattr(github_updater, "ensure_github_update_watcher", lambda **kw: None)
    monkeypatch.setattr(dashboard_egress, "install_dashboard_egress", lambda *args: None)

    def write_report(**kw):
        assert kw["venue"] == "schwab" and kw["use_deepseek"] is False
        assert kw["save_path"].parent == tmp_path
        kw["save_path"].write_bytes(b'{"venue":"schwab"}')
        return {}

    def build(**kw):
        task = SimpleNamespace(**kw)
        return SimpleNamespace(start=lambda: jobs.AutopilotOrchestrator._job_tradfi_risk_radar(task), stop=lambda: None)

    monkeypatch.setattr(risk_radar, "build_risk_radar_report", write_report)
    monkeypatch.setattr(jobs, "get_autopilot_orchestrator", build)
    srv = SimpleNamespace(runtime_config_path=tmp_path / "config", secrets_path=None, kill_switch_path=None,
                          risk_radar_path=custom, options_snapshots_dir=None, paper_ledger_path=None,
                          h19_watchlist_path=None, enable_background_feeds=True, server_port=0,
                          server_close=lambda: None, serve_forever=lambda: None)
    srv.resolved_risk_radar_path = lambda: server.DashboardServer.resolved_risk_radar_path(srv)
    assert srv.resolved_risk_radar_path() == (custom or crypto)
    if startup:
        monkeypatch.setattr(server, "create_server", lambda *a, **kw: srv)
        assert server.serve() == 0
    else:
        routes_prediction_lab._get_autopilot_orch(srv).start()
    assert crypto.read_bytes() == b"{}"
    assert (custom or default).read_bytes() == b'{"venue":"schwab"}'
