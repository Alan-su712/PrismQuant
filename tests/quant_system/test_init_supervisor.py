"""Init 进程（M1）hermetic 测试：不联网、不依赖真实看板。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

from quant_system.ops import init_supervisor as svc


def _sleep_cmd(seconds: int = 30) -> list[str]:
    return [sys.executable, "-c", f"import time; time.sleep({seconds})"]


def _prismquant_sleep_cmd(tmp_path, role: str, seconds: int = 30) -> list[str]:
    """Spawn a process whose cmdline matches the hardened `-m prismquant <role>` shape."""
    mod = tmp_path / "prismquant.py"
    if not mod.exists():
        mod.write_text(f"import time\ntime.sleep({int(seconds)})\n", encoding="utf-8")
    return [sys.executable, "-m", "prismquant", role]


def _wait_status(supervisor: svc.InitSupervisor, name: str, targets: tuple[str, ...], timeout_s: float = 10.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        supervisor.poll()
        state = supervisor.state(name)
        if state is not None and state.status in targets:
            return state
        time.sleep(0.05)
    raise AssertionError(f"{name} 未在 {timeout_s}s 内进入 {targets}，当前={supervisor.state(name)}")


def test_start_status_and_stop_hermetic(tmp_path):
    supervisor = svc.InitSupervisor(app_dir=tmp_path)
    spec = svc.ServiceSpec(name="sleeper", argv=_sleep_cmd(30))
    state = supervisor.start(spec, attach=False)

    assert state.pid and svc.pid_alive(state.pid)
    assert svc.role_pid_path(tmp_path, "sleeper").read_text(encoding="utf-8").strip() == str(state.pid)
    snapshot = svc.read_state(tmp_path)
    assert snapshot["services"]["sleeper"]["status"] == "running"
    assert snapshot["services"]["sleeper"]["pid"] == state.pid

    stopped = supervisor.stop("sleeper")
    assert stopped.status == "stopped"
    assert not svc.pid_alive(state.pid)
    assert svc.read_state(tmp_path)["services"]["sleeper"]["status"] == "stopped"


def test_child_exit_is_classified(tmp_path):
    supervisor = svc.InitSupervisor(app_dir=tmp_path)
    quick = svc.ServiceSpec(name="quick", argv=[sys.executable, "-c", "print('hi')"])
    supervisor.start(quick, attach=False)
    state = _wait_status(supervisor, "quick", ("stopped", "exited"))
    assert state.exit_code == 0
    assert state.status == "stopped"


def test_restart_increments_backoff_without_sleep(tmp_path):
    supervisor = svc.InitSupervisor(app_dir=tmp_path)
    spec = svc.ServiceSpec(name="flap", argv=_sleep_cmd(30))
    supervisor.start(spec, attach=False)
    new_state, delay = supervisor.restart(spec)
    try:
        assert delay == 2.0
        assert new_state.restarts == 1
        assert new_state.pid and svc.pid_alive(new_state.pid)
    finally:
        supervisor.stop_all()


def test_attach_to_existing_pid(tmp_path):
    cmd = _prismquant_sleep_cmd(tmp_path, "shared")
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}
    proc = subprocess.Popen(cmd, cwd=tmp_path, env=env)
    try:
        svc.role_pid_path(tmp_path, "shared").parent.mkdir(parents=True, exist_ok=True)
        svc.role_pid_path(tmp_path, "shared").write_text(str(proc.pid), encoding="utf-8")
        supervisor = svc.InitSupervisor(app_dir=tmp_path)
        state = supervisor.start(svc.ServiceSpec(name="shared", argv=cmd, env=(("PYTHONPATH", str(tmp_path)),)))
        assert state.attached is True
        assert state.pid == proc.pid
        assert svc.pid_alive(proc.pid)
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        svc.role_pid_path(tmp_path, "shared").unlink(missing_ok=True)


def test_stop_from_state_terminates_live_pid(tmp_path):
    cmd = _prismquant_sleep_cmd(tmp_path, "dash")
    proc = subprocess.Popen(cmd, cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path)})
    try:
        state_dir = svc.state_path(tmp_path).parent
        state_dir.mkdir(parents=True, exist_ok=True)
        svc.state_path(tmp_path).write_text(
            json.dumps(
                {
                    "schema": svc.STATE_SCHEMA,
                    "app_dir": str(tmp_path),
                    "services": {"dash": {"name": "dash", "pid": proc.pid, "status": "running"}},
                }
            ),
            encoding="utf-8",
        )
        result = svc.stop_from_state(tmp_path)
        assert "dash" in result["alive"]
        assert "dash" in result["stopped"]
        proc.wait(timeout=5)
        assert not svc.pid_alive(proc.pid)
        assert svc.read_state(tmp_path)["services"]["dash"]["status"] == "stopped"
    finally:
        if proc.poll() is None:
            proc.kill()


def test_cli_status_json_and_text_render(tmp_path, capsys):
    supervisor = svc.InitSupervisor(app_dir=tmp_path)
    cmd = _prismquant_sleep_cmd(tmp_path, "sleeper")
    supervisor.start(
        svc.ServiceSpec(name="sleeper", argv=cmd, env=(("PYTHONPATH", str(tmp_path)),)),
        attach=False,
    )
    try:
        rc = svc.cli_service(SimpleNamespace(action="status", json=True, app_dir=str(tmp_path)))
        assert rc == 0
        payload = json.loads(capsys.readouterr().out)
        assert "sleeper" in payload["services"]
        text = svc.render_status_text(payload)
        assert "sleeper" in text and "running" in text

        rc = svc.cli_service(SimpleNamespace(action="stop", json=True, app_dir=str(tmp_path), force=False))
        assert rc == 0
        stopped = json.loads(capsys.readouterr().out)
        assert "sleeper" in stopped["stopped"]
    finally:
        supervisor.stop_all()


def test_build_default_specs_flags():
    specs = {spec.name: spec for spec in svc.build_default_specs(port=8811, open_browser=True)}
    assert set(specs) == {"dashboard", "paper"}
    assert "--port" in specs["dashboard"].argv and "8811" in specs["dashboard"].argv
    assert "--open" in specs["dashboard"].argv
    assert specs["paper"].argv[-1].endswith("paper")


def test_build_default_specs_all_markets(tmp_path):
    (tmp_path / "user_config.json").write_text('{"venue": "binance"}', encoding="utf-8")
    specs = {spec.name: spec for spec in svc.build_default_specs(port=8770, all_markets=True, app_dir=tmp_path)}
    assert set(specs) == {"dashboard", "paper", "crypto_paper"}
    assert specs["paper"].restartable is True
    assert specs["crypto_paper"].restartable is True
    assert "crypto-paper" in specs["crypto_paper"].argv
    # 主渠道为加密所时，--all-markets 的美股模拟盘必须强制 --venue schwab，避免与 crypto_paper 抢锁互杀
    assert "--venue" in specs["paper"].argv
    v_idx = specs["paper"].argv.index("--venue")
    assert specs["paper"].argv[v_idx + 1] == "schwab"

    (tmp_path / "user_config.json").write_text('{"venue": "ibkr"}', encoding="utf-8")
    specs_ibkr = {spec.name: spec for spec in svc.build_default_specs(port=8770, all_markets=True, app_dir=tmp_path)}
    assert specs_ibkr["paper"].argv[specs_ibkr["paper"].argv.index("--venue") + 1] == "ibkr"


def test_healthy_and_restart_persists_count_and_started_at(tmp_path):
    supervisor = svc.InitSupervisor(app_dir=tmp_path)
    spec = svc.ServiceSpec(name="worker", argv=_sleep_cmd(30))
    supervisor.start(spec, attach=False)
    try:
        assert supervisor.healthy("worker") is True
        new_state, delay = supervisor.restart(spec, timestamp=1_700_000_999.0)
        assert delay == 2.0
        assert new_state.restarts == 1
        assert new_state.started_at == 1_700_000_999.0
        persisted = svc.read_state(tmp_path)["services"]["worker"]
        assert persisted["restarts"] == 1
        assert persisted["started_at"] == 1_700_000_999.0
    finally:
        supervisor.stop_all()


def test_reused_non_python_pid_is_not_attached_or_killed(tmp_path, monkeypatch):
    """OS PID 复用给非 Python 进程（如 IDE/浏览器）时，既不能误附着，也不能误杀。"""
    svc.role_pid_path(tmp_path, "paper").parent.mkdir(parents=True, exist_ok=True)
    svc.role_pid_path(tmp_path, "paper").write_text("999991", encoding="utf-8")
    monkeypatch.setattr(svc, "pid_alive", lambda pid: int(pid or 0) == 999991)
    monkeypatch.setattr(svc, "_is_prismquant_process_pid", lambda pid: False)

    spawned: list[list[str]] = []

    class _FakeProc:
        pid = 424242

        def poll(self):
            return None

    def _fake_popen(argv, **kwargs):
        spawned.append(list(argv))
        return _FakeProc()

    sup = svc.InitSupervisor(app_dir=tmp_path, popen=_fake_popen)
    st = sup.start(svc.ServiceSpec(name="paper", argv=["python", "-m", "prismquant", "paper"]), attach=True)
    assert st.attached is False
    assert st.pid == 424242
    assert len(spawned) == 1

    # stop_from_state 也必须拒绝强杀非 Python 复用的 PID
    killed: list[int] = []
    svc._atomic_write_json(
        svc.state_path(tmp_path),
        {"schema": 1, "services": {"paper": {"name": "paper", "pid": 999991, "status": "running"}}},
    )
    monkeypatch.setattr(svc, "terminate_pid", lambda pid, force=False: killed.append(int(pid)) or True)
    res = svc.stop_from_state(tmp_path)
    assert res["alive"] == []
    assert killed == []



