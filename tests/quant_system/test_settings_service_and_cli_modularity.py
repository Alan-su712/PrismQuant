"""架构分层解耦（dashboard <-> settings_service）与 QuantDeveloperConsole 模块化拆分回归测试。"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

import quant_system.cli_console as cli_console_mod
import quant_system.settings_service as settings_service_mod
from quant_system.cli_config_cmds import ConfigAndControlCommandsMixin
from quant_system.cli_console import QuantDeveloperConsole, run_cli_console
from quant_system.cli_telemetry_cmds import TelemetryCommandsMixin
from quant_system.engine.runner import is_kill_switch_active
from quant_system.runtime_config import UserRuntimeConfig, load_runtime_config, save_runtime_config
from quant_system.settings_service import (
    OFFICIAL_LLM_HOSTS,
    OFFICIAL_VENUE_HOSTS,
    _allowed_secret_keys,
    _extract_url_hostname,
    _parse_typed_param,
    apply_settings_update,
    build_settings_snapshot,
    build_strategy_catalog,
    downgrade_to_paper_atomic,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _collect_imported_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.add(alias.name)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
    return imported


def test_dashboard_architectural_boundary_no_cli_dependency() -> None:
    """验证 Web Dashboard 层完全不依赖任何 CLI/REPL 模块（消除层级倒置），且 settings_service 零 UI 依赖。"""
    dashboard_dir = REPO_ROOT / "quant_system" / "dashboard"
    forbidden_prefixes = (
        "quant_system.cli_console",
        "quant_system.cli_telemetry_cmds",
        "quant_system.cli_config_cmds",
        "quant_system.cli_i18n",
    )
    py_files = sorted(dashboard_dir.glob("*.py"))
    assert py_files, "dashboard 目录下应存在路由与状态构建模块"

    for py_file in py_files:
        mods = _collect_imported_modules(py_file)
        offending = [m for m in mods if m.startswith(forbidden_prefixes)]
        assert not offending, f"{py_file.name} 存在反向依赖 CLI 层模块: {offending}"

    trading_routes_mods = _collect_imported_modules(dashboard_dir / "routes_trading_settings.py")
    assert "quant_system.settings_service" in trading_routes_mods

    svc_mods = _collect_imported_modules(REPO_ROOT / "quant_system" / "settings_service.py")
    for mod_name in svc_mods:
        assert not mod_name.startswith(forbidden_prefixes), f"settings_service 不得依赖 CLI 模块: {mod_name}"
        assert not mod_name.startswith(("rich", "prompt_toolkit")), f"settings_service 不得依赖终端 UI 库: {mod_name}"


def test_cli_console_line_count_and_mixin_decomposition() -> None:
    """验证 cli_console.py 行数 < 750 行、双 Mixin 继承结构完整，且 100% 向后兼容重导出符号。"""
    cli_console_path = REPO_ROOT / "quant_system" / "cli_console.py"
    line_count = len(cli_console_path.read_text(encoding="utf-8").splitlines())
    assert line_count < 750, f"cli_console.py 行数应 < 750，当前为 {line_count} 行"

    assert issubclass(QuantDeveloperConsole, TelemetryCommandsMixin)
    assert issubclass(QuantDeveloperConsole, ConfigAndControlCommandsMixin)

    expected_telemetry_methods = {
        "_collect_status_data",
        "_cmd_status",
        "_cmd_doctor",
        "_cmd_watch",
        "_cmd_positions",
        "_cmd_orders",
        "_cmd_fills",
        "_cmd_quote",
        "_cmd_signals",
        "_cmd_manifold",
        "_cmd_lab",
        "_cmd_risk",
        "_cmd_radar",
        "_cmd_partition",
        "_cmd_perp",
        "_cmd_predict",
        "_cmd_watchlist",
        "_cmd_logs",
    }
    for meth in expected_telemetry_methods:
        assert hasattr(TelemetryCommandsMixin, meth), f"TelemetryCommandsMixin 缺少 {meth}"

    expected_config_methods = {
        "_cmd_strategy",
        "_cmd_params",
        "_cmd_universe",
        "_cmd_venue",
        "_cmd_llm",
        "_cmd_secret",
        "_cmd_guide",
        "_cmd_start",
        "_cmd_stop",
        "_cmd_ps",
        "_cmd_open",
        "_security_audit_chain",
        "_cmd_kill",
        "_cmd_resume",
        "_cmd_backtest",
        "_cmd_validate",
        "_cmd_evolve",
        "_cmd_health",
        "_cmd_config",
        "_cmd_wizard",
        "_beginner_step",
    }
    for meth in expected_config_methods:
        assert hasattr(ConfigAndControlCommandsMixin, meth), f"ConfigAndControlCommandsMixin 缺少 {meth}"

    # 验证 100% 向后兼容重导出同一引用
    reexported_symbols = (
        "OFFICIAL_LLM_HOSTS",
        "OFFICIAL_VENUE_HOSTS",
        "build_strategy_catalog",
        "build_settings_snapshot",
        "_extract_url_hostname",
        "_validate_endpoint_exfiltration_guard",
        "apply_settings_update",
        "_allowed_secret_keys",
        "_parse_typed_param",
        "downgrade_to_paper_atomic",
    )
    for sym in reexported_symbols:
        assert getattr(cli_console_mod, sym) is getattr(settings_service_mod, sym), f"{sym} 未正确重导出"


def test_settings_service_snapshot_update_and_exfiltration_guard(tmp_path: Path, monkeypatch) -> None:
    """验证 settings_service 的快照构建、配置热更、密钥脱敏、防两步外带拦截与原子降级。"""
    for env_k in ("OPENAI_API_KEY", "DEEPSEEK_API_KEY", "BINANCE_API_KEY"):
        monkeypatch.delenv(env_k, raising=False)

    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.dpapi.json"

    catalog = build_strategy_catalog()
    assert len(catalog) >= 10
    assert any(item["name"] == "alpha_stock_swing" for item in catalog)
    assert "deepseek" in OFFICIAL_LLM_HOSTS
    assert "binance" in OFFICIAL_VENUE_HOSTS
    assert _extract_url_hostname("https://API.OpenAI.com/v1/chat") == "api.openai.com"
    assert "openai_api_key" in _allowed_secret_keys()

    ok_f, val_f, _ = _parse_typed_param("llm_temperature", "0.35")
    assert ok_f is True and val_f == pytest.approx(0.35)
    ok_bad, _, err_bad = _parse_typed_param("llm_temperature", "99.0")
    assert ok_bad is False and "超出安全范围" in err_bad

    raw_openai_key = "sk-test-super-secret-openai-998877"
    snap = apply_settings_update(
        {
            "config": {"llm_provider": "openai", "venue": "binance"},
            "secrets": {"openai_api_key": raw_openai_key, "binance_api_key": "bn-key-1234567890"},
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert snap["config"]["llm_provider"] == "openai"
    assert snap["config"]["venue"] == "binance"
    assert snap["config"]["market_track"] == "crypto_spot"
    snap_json = json.dumps(snap, ensure_ascii=False)
    assert raw_openai_key not in snap_json
    assert snap["llm_presets"]["openai"]["key_status"]["configured"] is True

    # 两步式外带防护 1：不重交 openai_api_key 直接改非官方 llm_base_url 必须拦截
    with pytest.raises(ValueError, match="安全限制"):
        apply_settings_update(
            {"config": {"llm_base_url": "https://attacker-relay.example.org/v1"}},
            config_path=cfg_path,
            secrets_path=sec_path,
        )
    assert load_runtime_config(cfg_path).llm_base_url == ""

    # 同时重交新 API Key 则允许变更自定义网关
    snap2 = apply_settings_update(
        {
            "config": {"llm_base_url": "https://corp-gateway.example.org/v1"},
            "secrets": {"openai_api_key": "sk-corp-reentered-key-112233"},
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert snap2["config"]["llm_base_url"] == "https://corp-gateway.example.org/v1"

    # 两步式外带防护 2：不重交 binance_api_key 直接改非官方 venue_base_url 必须拦截
    with pytest.raises(ValueError, match="安全限制"):
        apply_settings_update(
            {"config": {"venue_base_url": "https://evil-venue.example.org"}},
            config_path=cfg_path,
            secrets_path=sec_path,
        )
    assert load_runtime_config(cfg_path).venue_base_url == ""

    # 验证 downgrade_to_paper_atomic 原子降级回模拟盘
    live_cfg = load_runtime_config(cfg_path)
    live_cfg.execution_mode = "live"
    live_cfg.live_auto_trade_enabled = True
    save_runtime_config(live_cfg, cfg_path)

    reverted, mode_after = downgrade_to_paper_atomic(cfg_path)
    assert reverted is True
    assert mode_after == "paper"
    after_cfg = load_runtime_config(cfg_path)
    assert after_cfg.execution_mode == "paper"
    assert after_cfg.live_auto_trade_enabled is False


def test_quant_developer_console_repl_end_to_end_across_mixins(tmp_path: Path) -> None:
    """端到端验证 QuantDeveloperConsole 在拆分双 Mixin 后的核心、遥测与配置控制指令流。"""
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.dpapi.json"
    ks_path = tmp_path / "KILL_SWITCH"
    st_path = tmp_path / "status.json"
    lg_path = tmp_path / "ledger.json"
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)

    st_path.write_text(
        json.dumps({"equity": 10520.0, "cash": 8520.0, "positions": {"SPY": {"quantity": 4, "avg_price": 490.0, "market_value": 2000.0}}}),
        encoding="utf-8",
    )
    lg_path.write_text(
        json.dumps({"initial_capital": 10000.0, "cash": 8520.0, "positions": {}, "fills": []}),
        encoding="utf-8",
    )

    outputs: list[str] = []
    console = QuantDeveloperConsole(
        config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        status_path=st_path,
        paper_ledger_path=lg_path,
        logs_dir=logs_dir,
        input_fn=lambda _p: "exit",
        print_fn=outputs.append,
        use_rich=False,
        initial_lang="en",
    )

    # TelemetryCommandsMixin 指令
    outputs.clear()
    assert console.execute_line("status --json") == 0
    st_out = json.loads(outputs[-1])
    assert st_out["status"]["equity"] == pytest.approx(10520.0)

    outputs.clear()
    assert console.execute_line("doctor --json") == 0
    doc_out = json.loads(outputs[-1])
    assert doc_out["ok"] is True

    outputs.clear()
    assert console.execute_line("positions --json") == 0
    assert "SPY" in json.loads(outputs[-1])

    # ConfigAndControlCommandsMixin 指令
    assert console.execute_line("params set llm_temperature 0.25") == 0
    outputs.clear()
    assert console.execute_line("params diff --json") == 0
    diff_entries = json.loads(outputs[-1])
    assert any(e["key"] == "llm_temperature" and e["value"] == pytest.approx(0.25) for e in diff_entries)
    assert console.execute_line("params reset llm_temperature") == 0

    assert console.execute_line("venue use bybit") == 0
    assert load_runtime_config(cfg_path).venue == "bybit"

    assert console.execute_line("kill maintenance-check") == 0
    assert is_kill_switch_active(ks_path) is True
    assert console.execute_line("resume") == 0
    assert is_kill_switch_active(ks_path) is False

    # Core shell & run_cli_console 入口
    assert console.execute_line("lang zh-CN") == 0
    assert console.lang == "zh-CN"
    assert console.execute_line("mode beginner") == 0
    assert console.ui_mode == "beginner"
    assert console.execute_line("mode pro") == 0
    assert console.ui_mode == "dev"

    rc_single = run_cli_console(
        config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        print_fn=lambda _s: None,
        exec_command="strategy list --json",
    )
    assert rc_single == 0

    cmds = iter(["help", "exit"])
    rc_repl = run_cli_console(
        config_path=cfg_path,
        secrets_path=sec_path,
        kill_switch_path=ks_path,
        input_fn=lambda _p: next(cmds),
        print_fn=lambda _s: None,
    )
    assert rc_repl == 0
