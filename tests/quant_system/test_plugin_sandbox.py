"""M2 插件沙箱的 hermetic 测试（子进程 worker + 权限门禁 + 超时/崩溃边界）。"""

from __future__ import annotations

import json
import textwrap
import time
from argparse import Namespace
from pathlib import Path
from typing import Any

import pytest

from quant_system.harness.plugin_sandbox import (
    PluginSandbox,
    SandboxError,
    SandboxLimits,
    SandboxPermissionError,
    SandboxTimeout,
    declared_permissions,
    load_plugin_manifest,
    run_sandbox_cli,
    validate_permissions,
)

APP_DIR = Path(__file__).resolve().parents[2]


def _plugin_dir(
    tmp_path: Path,
    *,
    permissions: tuple[str, ...] = ("market:read",),
    imports: str = "",
    risk: str = "return {'action': 'pass'}",
    signal: str = "return {'signal': 1.0}",
    health: str = "return {'ok': True}",
) -> Path:
    target = tmp_path / "demo_plugin"
    target.mkdir()
    (target / "plugin.json").write_text(
        json.dumps(
            {
                "plugin_id": "demo.simple",
                "name": "Demo",
                "version": "1.0.0",
                "kind": "risk_hook",
                "permissions": list(permissions),
            }
        ),
        encoding="utf-8",
    )
    source = "\n".join(
        [
            imports,
            "",
            '_MANIFEST = type("M", (), {"plugin_id": "demo.simple", "kind": "risk_hook"})',
            "",
            "class DemoPlugin:",
            "    manifest = _MANIFEST",
            "    def health(self):",
            textwrap.indent(health, "        "),
            "    def evaluate_risk(self, intent):",
            textwrap.indent(risk, "        "),
            "    def compute_signal(self, ctx):",
            textwrap.indent(signal, "        "),
            "",
            "def register_plugins(registry):",
            "    registry.register(DemoPlugin())",
            "",
        ]
    )
    (target / "plugin.py").write_text(source, encoding="utf-8")
    return target


def _sandbox(plugin_dir: Path, **kwargs: Any) -> PluginSandbox:
    limits = kwargs.pop("limits", SandboxLimits(invoke_timeout_s=6.0, startup_timeout_s=20.0))
    return PluginSandbox(plugin_dir, app_dir=APP_DIR, limits=limits, **kwargs)


# ---- 权限清单 ---------------------------------------------------------
def test_manifest_declared_permissions_and_validation() -> None:
    manifest = {"plugin_id": "x", "permissions": ["market:read", "network"]}
    declared = declared_permissions(manifest)
    assert declared == ("market:read", "network")
    assert validate_permissions(["market:read"], declared) == ("market:read",)
    with pytest.raises(SandboxPermissionError, match="not declared"):
        validate_permissions(["secrets:read"], declared)
    with pytest.raises(SandboxPermissionError, match="unknown permissions"):
        validate_permissions(["unknown:thing"], declared)


def test_missing_manifest_is_clear_error(tmp_path: Path) -> None:
    with pytest.raises(SandboxError, match="manifest"):
        load_plugin_manifest(tmp_path / "nope")


# ---- 正常调用 ---------------------------------------------------------
def test_health_and_signal_in_sandbox(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(tmp_path, permissions=("market:read",))
    with _sandbox(plugin_dir, permissions=("market:read",)) as sandbox:
        assert sandbox.plugin_id == "demo.simple"
        assert sandbox.kind == "risk_hook"
        assert sandbox.call("health") == {"ok": True}
        assert sandbox.call("compute_signal", {"symbol": "BTCUSDT"}) == {"signal": 1.0}
    assert not sandbox.alive


def test_dataclass_result_is_serialized(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(
        tmp_path,
        imports=(
            "from dataclasses import dataclass\n"
            "\n"
            "@dataclass\n"
            "class _Decision:\n"
            "    ok: bool\n"
            "    reason: str"
        ),
        signal="return _Decision(True, 'ok')",
    )
    with _sandbox(plugin_dir, permissions=("market:read",)) as sandbox:
        assert sandbox.call("compute_signal", {}) == {"ok": True, "reason": "ok"}


def test_host_call_clock_is_allowed_without_extra_permission(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(
        tmp_path,
        imports="from quant_system.harness.sandbox_api import host_call",
        risk="return {'now': host_call('clock.now')}",
    )
    with _sandbox(plugin_dir, permissions=("market:read",)) as sandbox:
        result = sandbox.call("evaluate_risk", {"symbol": "BTCUSDT"})
    assert result.get("now", {}).get("utc")


def test_host_call_secrets_denied_without_permission(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(
        tmp_path,
        imports="from quant_system.harness.sandbox_api import host_call",
        risk=(
            "try:\n"
            "    return {'secret': host_call('secrets.get', {'name': 'binance_api_key'})}\n"
            "except Exception as exc:\n"
            "    return {'denied': type(exc).__name__}"
        ),
    )
    with _sandbox(plugin_dir, permissions=("market:read",)) as sandbox:
        result = sandbox.call("evaluate_risk", {})
    assert result["denied"] in {"SandboxPermissionError", "PermissionError"}


# ---- 能力门禁 ---------------------------------------------------------
def test_fs_write_denied_without_permission(tmp_path: Path) -> None:
    target = APP_DIR / "should_not_exist_sandbox_test.txt"
    plugin_dir = _plugin_dir(
        tmp_path,
        risk=(
            "try:\n"
            f"    open({str(target)!r}, 'w').write('x')\n"
            "    return {'written': True}\n"
            "except Exception as exc:\n"
            "    return {'denied': type(exc).__name__}"
        ),
    )
    with _sandbox(plugin_dir, permissions=("market:read",)) as sandbox:
        result = sandbox.call("evaluate_risk", {})
    assert result["denied"] == "PermissionError"
    assert not target.exists()


def test_network_denied_without_permission(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(
        tmp_path,
        imports="import socket",
        risk=(
            "try:\n"
            "    socket.getaddrinfo('example.com', 443)\n"
            "    return {'network': True}\n"
            "except Exception as exc:\n"
            "    return {'denied': type(exc).__name__}"
        ),
    )
    with _sandbox(plugin_dir, permissions=("market:read",)) as sandbox:
        result = sandbox.call("evaluate_risk", {})
    assert result["denied"] == "PermissionError"


def test_ctypes_import_is_blocked_at_startup(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(tmp_path, imports="import ctypes")
    sandbox = _sandbox(plugin_dir, permissions=("market:read",))
    with pytest.raises(SandboxError, match="(fatal|not permitted|ctypes)"):
        sandbox.start()
    sandbox.close()


# ---- 超时与崩溃 -------------------------------------------------------
def test_timeout_kills_worker(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(tmp_path, imports="import time", signal="time.sleep(3); return {'signal': 1.0}")
    sandbox = _sandbox(plugin_dir, permissions=("market:read",))
    sandbox.start()
    started = time.monotonic()
    with pytest.raises(SandboxTimeout):
        sandbox.call("compute_signal", {}, timeout=0.4)
    assert time.monotonic() - started < 2.5
    sandbox.close()


def test_worker_crash_is_reported(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(tmp_path, imports="import os", risk="os._exit(7)")
    sandbox = _sandbox(plugin_dir, permissions=("market:read",))
    sandbox.start()
    with pytest.raises(SandboxError, match="exited"):
        sandbox.call("evaluate_risk", {})
    sandbox.close()


def test_unsupported_method_rejected(tmp_path: Path) -> None:
    plugin_dir = _plugin_dir(tmp_path)
    sandbox = _sandbox(plugin_dir, permissions=("market:read",))
    with sandbox:
        with pytest.raises(ValueError, match="unsupported sandbox method"):
            sandbox.call("run_anything", {})


# ---- CLI --------------------------------------------------------------
def test_cli_sandbox_health(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    plugin_dir = _plugin_dir(tmp_path)
    ns = Namespace(path=str(plugin_dir), permissions="market:read", method="health", payload="{}", timeout=6.0)
    code = run_sandbox_cli(ns)
    captured = capsys.readouterr()
    assert code == 0
    payload = json.loads(captured.out)
    assert payload["plugin_id"] == "demo.simple"
    assert payload["result"] == {"ok": True}


def test_cli_sandbox_requires_path(capsys: pytest.CaptureFixture[str]) -> None:
    code = run_sandbox_cli(Namespace(path="", permissions="", method="health", payload="{}", timeout=5.0))
    assert code == 2
    assert "用法" in capsys.readouterr().out


def test_worker_module_importable() -> None:
    from quant_system.harness import sandbox_worker

    assert sandbox_worker.PROTOCOL_VERSION == 1


def test_plugin_cannot_overwrite_own_plugin_dir(tmp_path: Path) -> None:
    """即使在 plugin_dir 内部，也不允许插件写/篡改自身代码或 manifest。"""
    plugin_dir = _plugin_dir(
        tmp_path,
        permissions=("market:read", "fs:write"),
        imports="from pathlib import Path",
        risk="(Path(__file__).parent / 'pwn.py').write_text('hacked', encoding='utf-8')",
    )
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    sandbox = PluginSandbox(
        plugin_dir,
        app_dir=app_dir,
        permissions=("market:read", "fs:write"),
        limits=SandboxLimits(invoke_timeout_s=6.0, startup_timeout_s=20.0),
    )
    with sandbox:
        with pytest.raises(SandboxError, match="forbidden|denied"):
            sandbox.call("evaluate_risk", {})
    assert not (plugin_dir / "pwn.py").exists()


def test_fs_write_cannot_remove_outside_app_dir(tmp_path: Path) -> None:
    """即便拥有 fs:write 权限，os.remove / os.rename 也不得越出 app_dir 删除外部文件。"""
    outside = tmp_path / "victim.txt"
    outside.write_text("keep", encoding="utf-8")
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    plugin_dir = _plugin_dir(
        tmp_path,
        permissions=("market:read", "fs:write"),
        imports="import os",
        risk=f"os.remove({str(outside)!r})",
    )
    sandbox = PluginSandbox(
        plugin_dir,
        app_dir=app_dir,
        permissions=("market:read", "fs:write"),
        limits=SandboxLimits(invoke_timeout_s=6.0, startup_timeout_s=20.0),
    )
    with sandbox:
        with pytest.raises(SandboxError, match="outside app_dir|denied"):
            sandbox.call("evaluate_risk", {})
    assert outside.is_file()


def test_os_open_write_flags_and_listdir_blocked_without_permission(tmp_path: Path) -> None:
    """os.open 写标志绕过与无 fs:read 的 os.listdir(app_dir) 必须被拒绝。"""
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    target = app_dir / "bypass_os_open.txt"
    plugin_dir = _plugin_dir(
        tmp_path,
        permissions=("market:read",),
        imports="import os",
        risk=(
            "out = {}\n"
            "try:\n"
            f"    os.close(os.open({str(target)!r}, os.O_WRONLY | os.O_CREAT))\n"
            "    out['open'] = 'ok'\n"
            "except PermissionError:\n"
            "    out['open'] = 'denied'\n"
            "try:\n"
            f"    os.listdir({str(app_dir)!r})\n"
            "    out['listdir'] = 'ok'\n"
            "except PermissionError:\n"
            "    out['listdir'] = 'denied'\n"
            "return out"
        ),
    )
    sandbox = PluginSandbox(
        plugin_dir,
        app_dir=app_dir,
        permissions=("market:read",),
        limits=SandboxLimits(invoke_timeout_s=6.0, startup_timeout_s=20.0),
    )
    with sandbox:
        result = sandbox.call("evaluate_risk", {})
    assert result == {"open": "denied", "listdir": "denied"}
    assert not target.exists()


