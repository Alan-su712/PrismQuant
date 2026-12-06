"""微内核插件自动发现加载器（内置插件 + Python entry_points + plugins/ 开放目录包 + .prismquant/plugins/ 热插拔）。"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import logging
import os
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

from quant_system.harness.protocols import PluginKind
from quant_system.harness.registry import HarnessRegistry, register_builtin_plugins

logger = logging.getLogger(__name__)
ENTRYPOINT_GROUP = "prismquant.plugins"
TRUST_USER_PLUGINS_ENV = "PRISMQUANT_TRUST_USER_PLUGINS"
_REPO_ROOT = Path(__file__).resolve().parents[2]


def trust_user_plugins() -> bool:
    """是否允许执行当前工作目录 `.prismquant/plugins/` 内的任意 Python 插件。

    仓库自带的 `plugins/`（一等公民代码）与已安装包的 entry_points 仍默认启用；
    工作目录下的用户插件目录默认不执行，因为任何能写入该目录的进程/解压动作都可能
    借此在 Dashboard/MCP 服务进程内获得代码执行权限。需显式设置环境变量
    `PRISMQUANT_TRUST_USER_PLUGINS=1` 才开启。
    """
    return str(os.environ.get(TRUST_USER_PLUGINS_ENV, "")).strip().lower() in {"1", "true", "yes", "on"}


def default_workspace_plugins_dir() -> Path:
    """项目根公开插件目录 `plugins/`，供后续开发者直接放入独立插件包热插拔扩展。"""
    return _REPO_ROOT / "plugins"


PLUGIN_PERMISSIONS_ENV = "PRISMQUANT_PLUGIN_PERMISSIONS"
KNOWN_PLUGIN_PERMISSIONS = frozenset(
    {
        "market:read",
        "market:write",
        "secrets:read",
        "fs:read",
        "fs:write",
        "network",
        "process",
        "hooks:risk",
    }
)
# 一旦信任了工作目录用户插件（trust_user_plugins），默认只授予只读行情权限；
# 其余权限必须在 plugin.json 的 "permissions" 中声明，并通过环境变量逐项授予。
DEFAULT_USER_PLUGIN_PERMISSIONS = frozenset({"market:read"})
_PLUGIN_SECURITY: dict[str, dict[str, Any]] = {}


def granted_plugin_permissions() -> set[str]:
    """读取 `PRISMQUANT_PLUGIN_PERMISSIONS`（逗号分隔，`*` 表示全部已知权限）。"""
    raw = str(os.environ.get(PLUGIN_PERMISSIONS_ENV, "")).strip()
    if not raw:
        return set()
    items = {part.strip() for part in raw.split(",") if part.strip()}
    if "*" in items:
        return set(KNOWN_PLUGIN_PERMISSIONS)
    return {p for p in items if p in KNOWN_PLUGIN_PERMISSIONS}


def _declared_permissions(meta: dict[str, Any] | None) -> tuple[str, ...]:
    raw = (meta or {}).get("permissions")
    if raw is None:
        return ()
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, (list, tuple)):
        return ()
    return tuple(sorted({str(p).strip() for p in raw if str(p).strip()}))


def _permission_gate(
    *, source: str, declared: tuple[str, ...], path: Path
) -> tuple[bool, tuple[str, ...]]:
    """来源信任 + 权限最小化：workspace/entry_point 视为已审代码全信任；
    用户插件在 trust_user_plugins 之上，声明的额外权限必须由环境变量逐项授予。"""
    if source in {"workspace_plugins", "entry_point"}:
        return True, declared
    if not declared:
        return True, tuple(sorted(DEFAULT_USER_PLUGIN_PERMISSIONS))
    allowed = set(DEFAULT_USER_PLUGIN_PERMISSIONS) | granted_plugin_permissions()
    missing = [p for p in declared if p not in allowed]
    if missing:
        logger.warning(
            "Blocked user plugin %s: permissions %s not granted. Set %s=%s to allow.",
            path,
            ",".join(missing),
            PLUGIN_PERMISSIONS_ENV,
            ",".join(missing),
        )
        return False, ()
    return True, declared


def plugin_security_report() -> list[dict[str, Any]]:
    """返回本次进程内已加载插件的权限/来源审计表（供 `pquant plugin audit` 与看板展示）。"""
    return [dict(item) for item in sorted(_PLUGIN_SECURITY.values(), key=lambda r: r.get("plugin_id", ""))]


def _tag_newly_registered(
    registry: HarnessRegistry,
    before: set[str],
    *,
    source: str,
    source_path: Path,
    manifest_meta: dict[str, Any] | None = None,
) -> list[str]:
    after = {row["plugin_id"] for row in registry.list_plugins()}
    added = sorted(after - before)
    meta = manifest_meta if isinstance(manifest_meta, dict) else {}
    declared = _declared_permissions(meta)
    trusted = source in {"workspace_plugins", "entry_point"}
    for pid in added:
        plug = registry.get(pid)
        if plug is None:
            continue
        author = str(meta.get("author") or plug.manifest.author or "").strip()
        desc = str(meta.get("description") or plug.manifest.description or "").strip()
        ver = str(meta.get("version") or plug.manifest.version or "0.1.0").strip()
        plug.manifest = replace(
            plug.manifest,
            author=author,
            description=desc,
            version=ver,
            builtin=False,
            source=source,
            source_path=str(source_path),
        )
        actual = tuple(plug.manifest.permissions or ())
        undeclared = [p for p in actual if declared and p not in declared]
        if undeclared:
            logger.warning(
                "Plugin %s requested permissions not declared in plugin.json: %s",
                pid,
                ",".join(undeclared),
            )
        _PLUGIN_SECURITY[pid] = {
            "plugin_id": pid,
            "source": source,
            "trusted": trusted,
            "declared_permissions": list(declared),
            "manifest_permissions": list(actual),
            "undeclared_permissions": undeclared,
            "source_path": str(source_path),
        }
    return added


def _load_local_plugin_file(
    path: Path,
    registry: HarnessRegistry,
    *,
    source: str = "user_plugins",
    manifest_meta: dict[str, Any] | None = None,
) -> list[str]:
    loaded: list[str] = []
    safe_stem = re.sub(r"[^a-zA-Z0-9_]", "_", f"{path.parent.name}_{path.stem}")
    mod_name = f"prismquant_ext_plugin_{safe_stem}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        return loaded
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    reg_fn = getattr(mod, "register_plugins", None)
    if callable(reg_fn):
        before = {row["plugin_id"] for row in registry.list_plugins()}
        reg_fn(registry)
        loaded.extend(
            _tag_newly_registered(
                registry,
                before,
                source=source,
                source_path=path,
                manifest_meta=manifest_meta,
            )
        )
    return loaded


def _scan_plugins_directory(pdir: Path, registry: HarnessRegistry, *, source: str) -> list[str]:
    """扫描插件目录：支持标准子目录包 `<name>/plugin.json + plugin.py` 与单文件 `<name>.py`。"""
    loaded: list[str] = []
    if not pdir.exists() or not pdir.is_dir():
        return loaded

    # 1) 标准开发者插件目录包（plugins/<my_plugin>/plugin.json + plugin.py）
    for child in sorted(pdir.iterdir()):
        if not child.is_dir() or child.name.startswith(("_", ".")):
            continue
        meta_path = child / "plugin.json"
        meta: dict[str, Any] = {}
        entry_rel = "plugin.py"
        if meta_path.exists() and meta_path.is_file():
            try:
                parsed = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    meta = parsed
                    entry_rel = str(parsed.get("entry") or "plugin.py").strip() or "plugin.py"
            except Exception as err:  # noqa: BLE001
                logger.warning("Invalid plugin.json in %s: %s", child, err)
                continue
        entry_file = (child / entry_rel).resolve()
        try:
            entry_file.relative_to(child.resolve())
        except ValueError:
            logger.warning("Blocked unsafe plugin entry path outside %s: %s", child, entry_rel)
            continue
        if not entry_file.exists() or not entry_file.is_file():
            continue
        declared = _declared_permissions(meta)
        allowed, granted = _permission_gate(source=source, declared=declared, path=entry_file)
        if not allowed:
            continue
        if granted and granted != declared:
            meta = dict(meta)
            meta["permissions"] = list(granted)
        try:
            loaded.extend(_load_local_plugin_file(entry_file, registry, source=source, manifest_meta=meta))
        except Exception as err:  # noqa: BLE001
            logger.warning("Failed loading plugin package %s: %s", child, err)

    # 2) 单文件快捷插件（*.py）
    for py_file in sorted(pdir.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        try:
            loaded.extend(_load_local_plugin_file(py_file, registry, source=source))
        except Exception as err:  # noqa: BLE001
            logger.warning("Failed loading local plugin %s: %s", py_file, err)
    return loaded


def discover_and_load_plugins(
    *,
    runtime_config: Any = None,
    local_plugins_dir: Path | None = None,
    workspace_plugins_dir: Path | None = None,
    include_entry_points: bool = True,
    include_workspace_plugins: bool | None = None,
) -> HarnessRegistry:
    """构建完整 HarnessRegistry：内置 → entry_points → 仓库 plugins/ → 显式/授权的工作目录用户插件。

    工作目录 `.prismquant/plugins/` 默认**不**自动执行（见 trust_user_plugins）；测试或调用方
    传入显式 local_plugins_dir 时视为已授权。
    """
    reg = HarnessRegistry(runtime_config=runtime_config)
    register_builtin_plugins(reg)

    if include_entry_points:
        try:
            eps = importlib.metadata.entry_points(group=ENTRYPOINT_GROUP)
            for ep in eps:
                try:
                    before = {row["plugin_id"] for row in reg.list_plugins()}
                    fn = ep.load()
                    if callable(fn):
                        fn(reg)
                        _tag_newly_registered(
                            reg,
                            before,
                            source="entry_point",
                            source_path=Path(str(ep.value)),
                        )
                except Exception as err:  # noqa: BLE001
                    logger.warning("Failed loading entry_point plugin %s: %s", ep.name, err)
        except Exception as err:  # noqa: BLE001
            logger.debug("entry_points scan skipped: %s", err)

    # 若调用方显式指定了隔离测试用的 local_plugins_dir 且未显式开启 workspace 扫描，则仅扫该隔离目录
    want_workspace = (
        include_workspace_plugins
        if include_workspace_plugins is not None
        else (workspace_plugins_dir is not None or local_plugins_dir is None)
    )
    if want_workspace:
        wdir = workspace_plugins_dir if workspace_plugins_dir is not None else default_workspace_plugins_dir()
        _scan_plugins_directory(wdir, reg, source="workspace_plugins")

    if local_plugins_dir is not None or trust_user_plugins():
        pdir = local_plugins_dir if local_plugins_dir is not None else (Path.cwd() / ".prismquant" / "plugins")
        _scan_plugins_directory(pdir, reg, source="user_plugins")
    else:
        logger.debug(
            "Skipping cwd user plugins; set %s=1 to opt in to executing %s",
            TRUST_USER_PLUGINS_ENV,
            Path.cwd() / ".prismquant" / "plugins",
        )
    return reg


def scaffold_plugin(
    name: str,
    *,
    kind: str = "strategy_operator",
    target_dir: Path | None = None,
    package_mode: bool = False,
    author: str = "community",
    description: str = "",
) -> Path:
    """一键生成符合 PrismQuant Microkernel 协议的开发者插件脚手架（支持单文件或标准 plugins/<name>/ 目录包）。"""
    clean = re.sub(r"[^a-zA-Z0-9_]+", "_", str(name or "custom_plugin").strip().lower()).strip("_") or "custom_plugin"
    pkind = PluginKind(str(kind or "strategy_operator").strip().lower())
    desc = str(description or "").strip() or f"Custom {pkind.value} plugin for PrismQuant Harness"

    cls_name = "".join(part.capitalize() for part in clean.split("_")) + "Plugin"
    extra_imports = ""
    extra_method = ""
    if pkind == PluginKind.RISK_HOOK:
        extra_method = '''
    def evaluate_risk(self, intent: dict) -> RiskHookDecision:
        """Return ALLOW, TIGHTEN(size_scale<=1.0), or REJECT (cannot bypass kernel KILL_SWITCH)."""
        notional = float(intent.get("notional_usd") or 0.0)
        if notional > 50_000.0:
            return RiskHookDecision(action="TIGHTEN", size_scale=0.5, reason="Custom cap tightened >$50k order")
        return RiskHookDecision(action="ALLOW", reason="ok")
'''
    elif pkind == PluginKind.AGENT_CHANNEL:
        extra_imports = "    PluginToolSpec,\n"
        extra_method = f'''
    def register_mcp_tools(self) -> list[PluginToolSpec]:
        """Register custom MCP tools immediately callable by local AI Agents & Dashboard."""
        def _run_tool(args: dict) -> dict:
            symbol = str(args.get("symbol") or "SPY").strip().upper()
            return {{
                "ok": True,
                "plugin_id": self.manifest.plugin_id,
                "symbol": symbol,
                "note": "Custom agent tool executed cleanly via PrismQuant Harness",
            }}

        return [
            PluginToolSpec(
                name="plugin_{clean}_inspect",
                tier=0,
                description="Custom Tier-0 read-only research tool provided by plugin user.{clean}.",
                input_schema={{
                    "type": "object",
                    "properties": {{"symbol": {{"type": "string", "default": "SPY"}}}},
                    "additionalProperties": False,
                }},
                handler=_run_tool,
            )
        ]
'''
    elif pkind == PluginKind.STRATEGY_OPERATOR:
        extra_method = '''
    def compute_signal(self, context: dict) -> dict:
        """Compute custom factor scores or portfolio weights without touching core code."""
        symbols = list(context.get("symbols") or ["SPY", "QQQ"])
        w = round(1.0 / max(1, len(symbols)), 4)
        return {"ok": True, "plugin_id": self.manifest.plugin_id, "weights": {s: w for s in symbols}}
'''

    content = f'''"""External developer plugin generated by PrismQuant Harness (`pquant plugin scaffold`)."""

from __future__ import annotations

from quant_system.harness.protocols import (
    PluginContext,
    PluginKind,
    PluginManifest,
{extra_imports}    PrismPlugin,
    RiskHookDecision,
)
from quant_system.harness.registry import HarnessRegistry


class {cls_name}(PrismPlugin):
    manifest = PluginManifest(
        plugin_id="user.{clean}",
        name="{clean}",
        version="0.1.0",
        kind=PluginKind.{pkind.name},
        description={json.dumps(desc, ensure_ascii=False)},
        permissions=("market:read",),
        author={json.dumps(str(author or "community"), ensure_ascii=False)},
        builtin=False,
        enabled_by_default=True,
    )

    def on_load(self, ctx: PluginContext) -> None:
        super().on_load(ctx)

    def health(self) -> dict:
        return {{"ok": True, "plugin_id": self.manifest.plugin_id, "kind": self.manifest.kind.value}}
{extra_method}

def register_plugins(registry: HarnessRegistry) -> None:
    registry.register({cls_name}())
'''

    if package_mode:
        base_dir = target_dir if target_dir is not None else default_workspace_plugins_dir()
        pkg_dir = base_dir / clean
        pkg_dir.mkdir(parents=True, exist_ok=True)
        manifest_json = {
            "id": f"user.{clean}",
            "name": clean,
            "version": "0.1.0",
            "kind": pkind.value,
            "entry": "plugin.py",
            "author": str(author or "community"),
            "description": desc,
        }
        (pkg_dir / "plugin.json").write_text(
            json.dumps(manifest_json, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        out_file = pkg_dir / "plugin.py"
        out_file.write_text(content, encoding="utf-8")
        (pkg_dir / "README.md").write_text(
            f"# {clean}\n\n"
            f"- **Plugin ID**: `user.{clean}`\n"
            f"- **Kind**: `{pkind.value}`\n"
            f"- **Entry**: `plugin.py`\n\n"
            "Drop this folder inside PrismQuant's `plugins/` directory and click **Rescan Plugins** in the Dashboard "
            "(or restart MCP / CLI) — zero core code changes required.\n",
            encoding="utf-8",
        )
        return out_file

    out_dir = target_dir if target_dir is not None else (Path.cwd() / ".prismquant" / "plugins")
    out_dir.mkdir(parents=True, exist_ok=True)
    out_file = out_dir / f"{clean}.py"
    out_file.write_text(content, encoding="utf-8")
    return out_file
