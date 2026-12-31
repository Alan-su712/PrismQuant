"""临时配置和内存传输，复核等待后的原会话、配置和冻结状态。"""

import json
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_system.dashboard.auth import AUTH_COOKIE_NAME
from quant_system.dashboard.server import _Handler
from quant_system.prism_core.alpha_x import crypto_runner
from test_crypto_live_revocation import cycle as cycle
from test_equity_entry_evidence import automatic, local as local


def _freeze(root):
    value = {"frozen": True, "frozen_utc": datetime.now(timezone.utc).isoformat()}
    (root / "paper_freeze_baseline.json").write_text(json.dumps(value), encoding="utf8")


@pytest.mark.parametrize("change", [
    "valid", "logout", "login_again", "disable_login", "corrupt", "missing", "changed", "freeze", "freeze_on_auth",
])
def test_manual_wait_rechecks_original_session_and_config(local, tmp_path, change):
    auth = SimpleNamespace(enabled=True, current="initial")
    auth.is_enabled = lambda: auth.enabled

    def authenticate(original):
        if local.waiting and change == "freeze_on_auth":
            _freeze(tmp_path)
        return not auth.enabled or original == auth.current

    auth.is_authenticated = authenticate
    auth.session_current = lambda original: auth.enabled and original == auth.current
    handler = _Handler.__new__(_Handler)
    handler.server = SimpleNamespace(server_port=8765, allow_non_loopback=False, auth_manager=auth,
                                     csrf_token="placeholder", dashboard_token="placeholder",
                                     _trading_terminal_service=local.terminal)
    handler.path = "/api/terminal/order"
    body = json.dumps(dict(market="tradfi", venue="schwab", product_type="equity", symbol="SPY", side="BUY",
                           mode="live", order_type="LIMIT", amount=1, limit_price=50.5,
                           live_confirmed=True, confirm_symbol="SPY", session_check=True)).encode()
    handler.headers = {"Host": "127.0.0.1:8765", "Origin": "http://127.0.0.1:8765",
                       "Content-Type": "application/json", "Content-Length": str(len(body)),
                       "Cookie": AUTH_COOKIE_NAME + "=initial", "X-PrismQuant-Auth": "placeholder",
                       "X-PrismQuant-Token": "placeholder"}
    handler.rfile = BytesIO(body)
    result = []
    handler._send_json = lambda payload, status: result.append(status)
    interrupted = []

    def wait():
        if not local.waiting or interrupted:
            return
        interrupted.append(True)
        path = local.terminal._runtime_config_path
        if change == "logout":
            auth.current = None
        elif change == "login_again":
            auth.current = "replacement"
            handler.headers["Cookie"] = AUTH_COOKIE_NAME + "=replacement"
        elif change == "disable_login":
            auth.enabled = False
        elif change == "corrupt":
            path.write_text("{", encoding="utf8")
        elif change == "missing":
            path.unlink()
        elif change == "changed":
            fields = json.loads(path.read_text(encoding="utf8"))
            fields["venue"] = "ibkr"
            path.write_text(json.dumps(fields), encoding="utf8")
        elif change == "freeze":
            _freeze(tmp_path)

    local.venue._limiter.acquire = wait
    handler.do_POST()
    assert interrupted and len(result) == 1
    assert (result[0] == 200) == (change == "valid")
    assert len(local.sent) == int(change == "valid")


def test_final_vault_check_cannot_restore_or_extend_access(tmp_path, monkeypatch):
    from quant_system.security import sovereign_vault
    from test_sovereign_vault_and_mfa import _enroll_sample_vault

    vault, _ = _enroll_sample_vault(tmp_path)
    deadline = vault._unsealed_until
    assert deadline > 0
    monkeypatch.setattr(sovereign_vault.time, "time", lambda: deadline - 1)
    assert vault.unsealed_now() and vault._unsealed_until == deadline
    assert not sovereign_vault.SovereignVault(vault.vault_path).unsealed_now()
    monkeypatch.setattr(sovereign_vault.time, "time", lambda: deadline)
    assert not vault.unsealed_now()
    vault.seal_and_zeroize()
    assert not vault.unsealed_now()


def test_manual_direct_call_requires_session(local):
    status, _ = local.terminal.submit_order(session_key=local.session_key,
        market="tradfi", mode="live", symbol="SPY", side="BUY", order_type="LIMIT",
        amount=1, limit_price=50.5, live_confirmed=True, confirm_symbol="SPY",
    )
    assert status == 403 and not local.sent


@pytest.mark.parametrize("change", ["seal", "report", "logout", "stop"])
def test_waiting_for_local_evidence_cannot_outlive_authorization(local, monkeypatch, change):
    from quant_system.trading_terminal import service

    reached = []
    valid = True
    read_bytes, read_text = Path.read_bytes, Path.read_text

    def config(path):
        nonlocal valid
        if change == "logout" and local.waiting and path == local.terminal._runtime_config_path:
            reached.append("config")
            if len(reached) == 4:
                valid = False
        return read_bytes(path)

    def ledger(path, *args, **kwargs):
        if change == "stop" and local.waiting and path == local.broker.ledger_path:
            reached.append("ledger")
            local.stop.touch()
        return read_text(path, *args, **kwargs)

    def check():
        if change in ("seal", "report") and local.waiting:
            reached.append("session")
            if len(reached) == 2:
                if change == "seal":
                    local.terminal._security_vault.status = lambda: {"enrolled": True, "sealed": True}
                else:
                    monkeypatch.setattr(service, "verified_paper_report", lambda *a, **kw: None)
        return valid

    monkeypatch.setattr(Path, "read_bytes", config)
    monkeypatch.setattr(Path, "read_text", ledger)
    status, _ = local.terminal.submit_order(session_key=local.session_key,
        market="tradfi", mode="live", symbol="SPY", side="BUY", order_type="LIMIT",
        amount=1, limit_price=50.5, live_confirmed=True, confirm_symbol="SPY", session_check=check,
    )
    assert reached and status >= 400 and not local.sent


@pytest.mark.parametrize("change", ["valid", "config", "logout", "stop", "seal"])
def test_manual_change_during_final_ledger_check(local, monkeypatch, change):
    stat = Path.stat
    checked = []
    changed = []

    def current():
        if local.waiting:
            checked.append(True)
        return not (changed and change == "logout")

    def observe(path, *args, **kwargs):
        if path == local.broker.ledger_path and len(checked) >= 2 and not changed and not local.sent:
            changed.append(True)
            if change == "stop":
                local.stop.touch()
            if change == "seal":
                local.terminal._security_vault.status = lambda: {"enrolled": True, "sealed": True}
            if change == "config":
                from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

                save_runtime_config(UserRuntimeConfig(venue="ibkr"), local.terminal._runtime_config_path)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", observe)
    status, _ = local.terminal.submit_order(session_key=local.session_key,
        market="tradfi", mode="live", symbol="SPY", side="BUY", order_type="LIMIT",
        amount=1, limit_price=50.5, live_confirmed=True, confirm_symbol="SPY",
        session_check=lambda: True, session_current=current,
    )
    assert changed and (status == 200) == (change == "valid")
    assert len(local.sent) == int(change == "valid")


@pytest.mark.parametrize("phase", ["session", "report"])
def test_venue_change_during_authorization(local, monkeypatch, phase):
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
    from quant_system.trading_terminal import service

    seen = []
    report = service.verified_paper_report

    def switch(source):
        if source == phase and local.waiting:
            seen.append(source)
            if len(seen) == (4 if phase == "session" else 2):
                save_runtime_config(UserRuntimeConfig(venue="ibkr"), local.terminal._runtime_config_path)
        return True

    def evidence(*a, **kw):
        value = report(*a, **kw)
        switch("report")
        return value

    monkeypatch.setattr(service, "verified_paper_report", evidence)
    status, _ = local.terminal.submit_order(session_key=local.session_key,
        market="tradfi", mode="live", symbol="SPY", side="BUY", order_type="LIMIT",
        amount=1, limit_price=50.5, live_confirmed=True, confirm_symbol="SPY",
        session_check=lambda: switch("session"),
    )
    assert len(seen) >= (4 if phase == "session" else 2)
    assert status >= 400 and not local.sent


@pytest.mark.parametrize("change", ["valid", "config", "stop", "seal", "freeze"])
def test_automatic_change_while_checking_last_ledger_version(local, tmp_path, monkeypatch, change):
    from quant_system import runtime_config as config
    from quant_system.engine import runner

    stat = Path.stat
    checks = []
    report = runner.verified_paper_report
    seen_report = False
    checked = False
    authorized = False

    def evidence(*a, **kw):
        nonlocal authorized, seen_report
        seen_report = local.waiting
        authorized = checked
        return report(*a, **kw)

    def observe(path, *args, **kwargs):
        nonlocal checked
        if path == local.broker.ledger_path and seen_report and not local.sent:
            if authorized and not checks:
                checks.append(True)
                if change == "stop":
                    local.stop.touch()
                elif change == "seal":
                    local.terminal._security_vault.status = lambda: {"enrolled": True, "sealed": True}
                elif change == "config":
                    config.update_runtime_config_atomic(lambda _: {"execution_mode": "paper"})
                elif change == "freeze":
                    _freeze(tmp_path)
            checked = True
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(runner, "verified_paper_report", evidence)
    monkeypatch.setattr(Path, "stat", observe)
    accepted = automatic(local)
    assert checks and accepted == (change == "valid")
    assert len(local.sent) == int(change == "valid")


def test_manual_approval_withdrawn_during_vault_wait(local, monkeypatch):
    from quant_system.trading_terminal import service

    vault = local.terminal._security_vault
    status = vault.status
    waits = []

    def wait():
        if local.waiting:
            waits.append(True)
            if len(waits) == 2:
                monkeypatch.setattr(service, "verified_paper_report", lambda *a, **kw: None)
        return status()

    monkeypatch.setattr(vault, "status", wait)
    code, _ = local.terminal.submit_order(session_key=local.session_key,
        market="tradfi", mode="live", symbol="SPY", side="BUY", order_type="LIMIT",
        amount=1, limit_price=50.5, live_confirmed=True, confirm_symbol="SPY", session_check=lambda: True,
    )
    assert len(waits) >= 2 and code >= 400 and not local.sent


def test_automatic_equity_freeze_after_wait(local, tmp_path):
    local.venue._limiter.acquire = lambda: _freeze(tmp_path) if local.waiting else None
    assert not automatic(local) and not local.sent
    assert (tmp_path / "paper_freeze_baseline.json").is_file()


@pytest.mark.parametrize("strategy", ["alpha_x", "meta_carry_4h"])
def test_futures_freeze_after_intent(cycle, monkeypatch, strategy):
    args = cycle(strategy)
    root = args["runtime_config_path"].parent
    save = crypto_runner.ConvexityExecutionFSM.save

    def delayed(self):
        save(self)
        if self.state.get("pending_live_intents"):
            _freeze(root)

    monkeypatch.setattr(crypto_runner.ConvexityExecutionFSM, "save", delayed)
    crypto_runner.run_alpha_x_cycle(**args)
    assert (root / "paper_freeze_baseline.json").is_file()
    assert not args["adapter"].entry_calls
