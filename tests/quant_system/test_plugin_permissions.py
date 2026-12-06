"""插件权限门禁测试：用户插件默认最小权限、危险权限需显式授予、审计表可查。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quant_system.harness import (
    PLUGIN_PERMISSIONS_ENV,
    discover_and_load_plugins,
    plugin_security_report,
    scaffold_plugin,
)


def _make_user_plugin(tmp_path: Path, *, declared: list[str] | None = None) -> Path:
    """生成标准目录包插件；可覆盖 plugin.json 的 permissions 声明。"""
    user_dir = tmp_path / "user_plugins"
    scaffold_plugin("perm_probe", kind="strategy_operator", target_dir=user_dir, package_mode=True)
    meta_path = user_dir / "perm_probe" / "plugin.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if declared is not None:
        meta["permissions"] = declared
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    return user_dir


def _load(local_dir: Path, monkeypatch: pytest.MonkeyPatch, perms: str | None = None) -> set[str]:
    monkeypatch.delenv(PLUGIN_PERMISSIONS_ENV, raising=False)
    if perms is not None:
        monkeypatch.setenv(PLUGIN_PERMISSIONS_ENV, perms)
    reg = discover_and_load_plugins(include_entry_points=False, local_plugins_dir=local_dir)
    return {row["plugin_id"] for row in reg.list_plugins()}


def test_user_plugin_without_permissions_manifest_loads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_dir = _make_user_plugin(tmp_path)
    assert "user.perm_probe" in _load(user_dir, monkeypatch)


def test_user_plugin_dangerous_permission_blocked_until_granted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_dir = _make_user_plugin(tmp_path, declared=["market:read", "network"])
    assert "user.perm_probe" not in _load(user_dir, monkeypatch)
    assert "user.perm_probe" in _load(user_dir, monkeypatch, perms="network")


def test_user_plugin_wildcard_grant(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_dir = _make_user_plugin(tmp_path, declared=["secrets:read"])
    assert "user.perm_probe" not in _load(user_dir, monkeypatch)
    assert "user.perm_probe" in _load(user_dir, monkeypatch, perms="*")


def test_workspace_plugin_is_trusted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws_dir = tmp_path / "ws_plugins"
    scaffold_plugin("trusted_probe", kind="strategy_operator", target_dir=ws_dir, package_mode=True)
    meta_path = ws_dir / "trusted_probe" / "plugin.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["permissions"] = ["secrets:read"]
    meta_path.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    monkeypatch.delenv(PLUGIN_PERMISSIONS_ENV, raising=False)
    reg = discover_and_load_plugins(
        include_entry_points=False,
        workspace_plugins_dir=ws_dir,
        local_plugins_dir=tmp_path / "empty_user",
    )
    ids = {row["plugin_id"] for row in reg.list_plugins()}
    assert "user.trusted_probe" in ids


def test_security_report_records_source_and_undeclared(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    user_dir = _make_user_plugin(tmp_path, declared=["market:read"])
    # 运行时 manifest 声明的权限多于 plugin.json 声明 → 审计表应记录 undeclared
    plugin_py = user_dir / "perm_probe" / "plugin.py"
    text = plugin_py.read_text(encoding="utf-8")
    plugin_py.write_text(
        text.replace('permissions=("market:read",)', 'permissions=("market:read", "secrets:read")'),
        encoding="utf-8",
    )
    _load(user_dir, monkeypatch)
    rows = {r["plugin_id"]: r for r in plugin_security_report()}
    row = rows["user.perm_probe"]
    assert row["source"] == "user_plugins"
    assert row["trusted"] is False
    assert "secrets:read" in row["undeclared_permissions"]
