"""为离线交易链路提供独立的模拟验收材料。"""

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest


@pytest.fixture
def paper_history():
    from quant_system.engine import paper_validation as validation
    from quant_system.engine.journal import Journal

    def prepare(broker, logs, output):
        scope = broker.paper_scope()
        journal = Journal(logs)
        for day in range(96):
            journal.record("loop", {"mode": "paper", **scope},
                           now=datetime(2024, 1, 2, 15, tzinfo=timezone.utc) + timedelta(days=day))
        report = validation.validate_paper(
            logs_dir=logs, ledger_path=broker.ledger_path, output_path=output,
            venue=scope["venue"], strategy_mode=scope["strategy_mode"],
        )
        assert report["pass"]
        return report

    return prepare


@pytest.fixture
def manual_history(paper_history):
    def prepare(terminal):
        from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

        if not terminal._runtime_config_path.exists():
            save_runtime_config(UserRuntimeConfig(venue="schwab"), terminal._runtime_config_path)
        root = terminal._runtime_dir
        report = paper_history(terminal._tradfi_paper, root / "logs", root / "paper_validation.json")
        terminal.set_manual_live(market="tradfi", enabled=True, session_key=b"local",
                                 session_check=lambda: True, live_confirmed=True, confirm_venue="schwab")
        return report

    return prepare


@pytest.fixture
def automatic_history(tmp_path, monkeypatch, paper_history, request):
    from quant_system import runtime_config as config
    from quant_system.broker.paper_broker import PaperBroker
    from quant_system.engine import paper_validation as validation, runner

    root = tmp_path / "automatic"
    monkeypatch.setattr(validation, "LOGS_DIR", root / "logs")
    monkeypatch.setattr(validation, "PAPER_LEDGER_PATH", root / "ledger.json")
    monkeypatch.setattr(validation, "PAPER_VALIDATION_PATH", root / "report.json")
    venue = getattr(request, "param", "schwab")
    logs, ledger, output = validation.paper_paths(venue, "core_index")
    broker = PaperBroker(ledger, paper_scope=validation.paper_scope(venue, "core_index"))
    report = paper_history(broker, logs, output)
    monkeypatch.setattr(config, "DEFAULT_RUNTIME_CONFIG_PATH", tmp_path / "user_config.json")
    config.save_runtime_config(config.UserRuntimeConfig(
        venue=venue, execution_mode="live", live_auto_trade_enabled=True, crypto_exec_mode="spot",
    ))
    snapshot = runner.auto_execution_snapshot(venue, "core_index")
    assert snapshot is not None
    handle = runner._live_admission.set((venue, "core_index", tmp_path / "demo.json", report, snapshot))
    try:
        yield
    finally:
        runner._live_admission.reset(handle)


@pytest.fixture
def futures_history(tmp_path, monkeypatch):
    from quant_system.prism_core.alpha_x import crypto_runner

    vault = SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False})
    monkeypatch.setattr(crypto_runner, "get_vault_for_secrets_path", lambda _: vault)

    def seed(root=tmp_path, venue="binance", strategy="alpha_x", count=5):
        scope = dict(venue=venue, strategy_mode=strategy, market="usdm_futures", paper_id="c" * 32)
        trades = [
            dict(paper_scope=scope, trade_id=f"{i:032x}", opened_utc="2024-01-02T14:00:00+00:00",
                 closed_utc=f"2024-01-02T15:{i:02}:00+00:00", symbol="BTCUSDT", side="LONG",
                 quantity=1, entry_price=100, exit_price=101, pnl_usd=1)
            for i in range(count)
        ]
        path = root / "futures_paper_ledger.json"
        path.write_text(json.dumps(dict(venue=venue, execution_mode="paper", strategy_mode=strategy,
                                        paper_scope=scope, closed_trades=trades)), encoding="utf8")
        return path

    seed()
    return seed
