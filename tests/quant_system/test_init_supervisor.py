"""Init 进程（M1）hermetic 测试：不联网、不依赖真实看板。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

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

    pid = state.pid
    stopped = supervisor.stop("sleeper")
    assert stopped.status == "stopped"
    assert not svc.pid_alive(pid)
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
        supervisor.stop_all()
        assert svc.pid_alive(proc.pid)
        assert svc.read_state(tmp_path)["services"]["shared"]["pid"] == proc.pid
        assert svc.role_pid_path(tmp_path, "shared").is_file()
        proc.terminate()
        proc.wait(timeout=5)
        supervisor.poll()
        saved = svc.read_state(tmp_path)["services"]["shared"]
        assert saved["status"] == "stopped" and saved["pid"] is None
        assert not svc.role_pid_path(tmp_path, "shared").exists()
    finally:
        proc.terminate()
        proc.wait(timeout=5)
        svc.role_pid_path(tmp_path, "shared").unlink(missing_ok=True)


def test_concurrent_cold_start_has_one_owner(tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier, Event

    barrier = Barrier(2)
    second_spawn = Event()
    started = []

    def spawn(*args, **kwargs):
        pid = 424240 + len(started)
        started.append(pid)
        if len(started) > 1:
            second_spawn.set()
        second_spawn.wait(0.25)
        return SimpleNamespace(pid=pid)

    def cold_start(_):
        supervisor = svc.InitSupervisor(app_dir=tmp_path, popen=spawn)
        barrier.wait(timeout=5)
        return supervisor.start(svc.ServiceSpec(name="paper", argv=["模拟"]))

    monkeypatch.setattr(svc, "pid_alive", lambda pid: pid in started)
    monkeypatch.setattr(svc, "_process_cmdline", lambda pid: "python -m prismquant paper")
    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(cold_start, range(2)))
    assert len(started) == 1
    assert {result.pid for result in results} == set(started)
    assert sum(result.attached for result in results) == 1


def test_live_pid_without_readable_identity_prevents_second_start(tmp_path, monkeypatch):
    svc._write_pid(svc.role_pid_path(tmp_path, "paper"), 424240)
    monkeypatch.setattr(svc, "pid_alive", lambda pid: True)
    monkeypatch.setattr(svc, "_process_cmdline", lambda pid: "")
    sup = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *a, **kw: pytest.fail("重复启动"))
    with pytest.raises(RuntimeError):
        sup.start(svc.ServiceSpec(name="paper", argv=["模拟"]))


def test_reattach_drops_old_child_handle(tmp_path, monkeypatch):
    old = SimpleNamespace(pid=424240, returncode=0, poll=lambda: 0)
    sup = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *a, **kw: old)
    spec = svc.ServiceSpec(name="paper", argv=["模拟"])
    monkeypatch.setattr(svc, "pid_alive", lambda pid: pid == 424241)
    monkeypatch.setattr(svc, "_process_cmdline", lambda pid: "python -m prismquant paper")
    sup.start(spec)
    path = svc.role_pid_path(tmp_path, "paper")
    svc._write_pid(path, 424241)
    assert sup.start(spec).attached
    sup.poll()
    assert svc._read_pid(path) == 424241
    assert svc.read_state(tmp_path)["services"]["paper"]["pid"] == 424241


def test_force_start_cannot_ignore_live_state_when_pid_file_missing(tmp_path, monkeypatch):
    svc._atomic_write_json(svc.state_path(tmp_path), {"schema": svc.STATE_SCHEMA, "services": {"paper": {"pid": 424240}}})
    monkeypatch.setattr(svc, "pid_alive", lambda pid: pid == 424240)
    monkeypatch.setattr(svc, "_process_cmdline", lambda pid: "python -m prismquant paper")
    sup = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *a, **kw: pytest.fail("重复启动"))
    with pytest.raises(RuntimeError):
        sup.start(svc.ServiceSpec(name="paper", argv=["模拟"]), attach=False)


def test_old_observer_cannot_erase_replacement_on_exit(tmp_path, monkeypatch):
    old_pid, new_pid = 424241, 424242
    path = svc.role_pid_path(tmp_path, "paper")
    svc._write_pid(path, old_pid)
    monkeypatch.setattr(svc, "pid_alive", lambda pid: pid == old_pid)
    monkeypatch.setattr(svc, "_process_cmdline", lambda pid: "python -m prismquant paper")
    observer = svc.InitSupervisor(app_dir=tmp_path)
    spec = svc.ServiceSpec(name="paper", argv=["模拟"])
    assert observer.start(spec).attached
    monkeypatch.setattr(svc, "pid_alive", lambda pid: pid == new_pid)
    owner = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *a, **kw: SimpleNamespace(pid=new_pid))
    owner.start(spec, attach=False)
    observer.poll()
    observer.stop_all()
    assert svc._read_pid(path) == new_pid
    saved = svc.read_state(tmp_path)["services"]["paper"]
    assert saved["pid"] == new_pid and saved["status"] == "running"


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


def test_failed_stop_keeps_pid_for_retry(tmp_path, monkeypatch, capsys):
    pid = 424242
    path = svc.role_pid_path(tmp_path, "paper")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(pid), encoding="utf-8")
    svc._atomic_write_json(svc.state_path(tmp_path), {
        "schema": svc.STATE_SCHEMA,
        "services": {"paper": {"name": "paper", "pid": pid, "status": "running"}},
    })
    monkeypatch.setattr(svc, "pid_alive", lambda value: value == pid)
    monkeypatch.setattr(svc, "_process_cmdline", lambda value: "python -m prismquant paper")
    monkeypatch.setattr(svc, "terminate_pid", lambda value, force=False: False)
    rc = svc.cli_service(SimpleNamespace(action="stop", json=True, app_dir=str(tmp_path), force=False))
    report = json.loads(capsys.readouterr().out)
    assert rc != 0
    assert report["failed"] == ["paper"] and report["stopped"] == []
    assert path.read_text(encoding="utf-8") == str(pid)
    saved = svc.read_state(tmp_path)["services"]["paper"]
    assert saved["pid"] == pid and saved["status"] != "stopped"


def test_signal_acknowledged_but_pid_still_running(monkeypatch):
    monkeypatch.setattr(svc, "pid_alive", lambda pid: True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(os, "kill", lambda *a: None)
    monkeypatch.setattr(time, "sleep", lambda seconds: None)
    assert not svc.terminate_pid(424242)


def test_child_stop_failure_preserves_handle_for_retry(tmp_path):
    class Child:
        pid = 424242
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            raise PermissionError

        kill = terminate

        def wait(self, timeout):
            raise subprocess.TimeoutExpired("测试子进程", timeout)

    child = Child()
    supervisor = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *a, **kw: child)
    spec = svc.ServiceSpec(name="paper", argv=["模拟"])
    supervisor.start(spec, attach=False)
    assert supervisor.stop("paper").status == "stop_failed"
    assert svc.read_state(tmp_path)["services"]["paper"]["pid"] == child.pid
    assert svc.role_pid_path(tmp_path, "paper").exists()
    assert supervisor._procs["paper"] is child
    child.returncode = 1
    assert supervisor.stop("paper").status == "stopped"
    assert not svc.role_pid_path(tmp_path, "paper").exists()


def test_cli_status_json_and_text_render(tmp_path, capsys, monkeypatch):
    # 子进程按当前目录优先查找模块，确保启动休眠替身，避免误启动项目入口。
    monkeypatch.chdir(tmp_path)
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
    monkeypatch.setattr(svc, "_process_cmdline", lambda pid: "editor.exe")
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
    assert res["failed"] == ["paper"]
    assert res["services"]["paper"]["pid"] == 999991


@pytest.mark.parametrize("restart_error", [None, RuntimeError, OSError])
def test_run_up_keeps_both_paper_workers_after_terminal_closes(tmp_path, monkeypatch, restart_error):
    """桌面关闭输出管道后，看板异常退出只能重启看板。"""
    import socket

    cmd = [sys._base_executable, "-c", "import time; time.sleep(30)"]
    specs = [svc.ServiceSpec(role, cmd) for role in ("dashboard", "paper", "crypto_paper")]
    owner = svc.InitSupervisor(app_dir=tmp_path)
    monkeypatch.setattr(svc, "InitSupervisor", lambda: owner)
    monkeypatch.setattr(svc, "build_default_specs", lambda **kwargs: specs)

    def broken_pipe(*args, **kwargs):
        if kwargs.get("flush"):
            raise OSError(22, "前台已退出")

    # 用本机探测替身模拟先空闲、后就绪的监听端口。
    def connect(*args, **kwargs):
        if not owner.state("dashboard"):
            raise ConnectionRefusedError
        return socket.socket()

    clock = [0]
    monkeypatch.setattr(socket, "create_connection", connect)
    monkeypatch.setattr(svc, "time", SimpleNamespace(
        time=time.time, strftime=time.strftime, gmtime=time.gmtime,
        monotonic=lambda: clock[0], sleep=lambda _: clock.__setitem__(0, clock[0] + 0.5)))
    monkeypatch.setattr(svc, "print", broken_pipe, raising=False)
    poll = owner.poll
    running = []
    if restart_error:
        start = owner.start

        def race(spec, **kwargs):
            if spec.name == "dashboard" and running:
                raise restart_error("看板端口已经被接管或启动失败")
            return start(spec, **kwargs)

        monkeypatch.setattr(owner, "start", race)

    def check_workers():
        if not running:
            running.extend(owner.state(k).pid for k in ("paper", "crypto_paper"))
            child = owner._procs["dashboard"]
            child.terminate()
            child.wait(timeout=5)
        states = poll()
        if owner.state("dashboard").restarts:
            assert owner.state("dashboard").status == ("exited" if restart_error else "running")
            assert [owner.state(k).pid for k in ("paper", "crypto_paper")] == running
            assert all(svc.pid_alive(pid) for pid in running)
            raise KeyboardInterrupt
        assert clock[0] < 12
        return states

    monkeypatch.setattr(owner, "poll", check_workers)
    assert svc.run_up(no_open=True, all_markets=True) == 0
    assert owner.state("dashboard").restarts == 1
    assert running and not any(svc.pid_alive(pid) for pid in running)


@pytest.mark.skipif(os.name != "nt", reason="仅验证 Windows 进程交接")
def test_handover_tracks_exit_without_duplicate_or_kill(tmp_path):
    spec = svc.ServiceSpec("paper", [sys.executable, "-m", "prismquant", "paper"])
    (tmp_path / "prismquant.py").write_text("import time\ntime.sleep(30)\n", encoding="utf-8")
    proc = subprocess.Popen(spec.argv, cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(tmp_path)})
    try:
        sup = svc.InitSupervisor(app_dir=tmp_path, popen=lambda *_a, **_kw: pytest.fail("不应拉起新进程"))
        svc._write_pid(svc.role_pid_path(tmp_path, "paper"), proc.pid)
        with pytest.raises(RuntimeError):
            sup.adopt(svc.ServiceSpec("paper", [*spec.argv, "--venue", "other"]), proc.pid)
        sup.adopt(spec, proc.pid)
        assert sup.poll()[0].pid == proc.pid
        proc.terminate()
        code = proc.wait(timeout=5)
        state = sup.poll()[0]
        assert state.status == "exited" and state.exit_code == code
        assert sup.poll()[0].exit_code == code
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
