"""PrismQuant Lumen OS CLI 交互式操作台全面升级单元测试。"""

from __future__ import annotations

import json
from pathlib import Path

from quant_system.cli.console import QuantDeveloperConsole


def _make_console(tmp_path: Path, inputs: list[str] | None = None) -> tuple[QuantDeveloperConsole, list[str]]:
    out_lines: list[str] = []
    it = iter(inputs or [])
    con = QuantDeveloperConsole(
        config_path=tmp_path / "runtime_config.json",
        secrets_path=tmp_path / "secrets.json",
        kill_switch_path=tmp_path / "KILL",
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        logs_dir=tmp_path / "logs",
        initial_lang="zh-CN",
        use_rich=False,
        input_fn=lambda _p="": next(it, ""),
        print_fn=lambda s="": out_lines.append(str(s)),
    )
    return con, out_lines


def test_cli_six_layer_risk_center_and_json(tmp_path: Path) -> None:
    con, out = _make_console(tmp_path)
    rc = con.execute_line("risk --json")
    assert rc == 0
    payload = json.loads("\n".join(out))
    assert "layers" in payload
    for key in ("l1_gate", "l2_futures", "l3_regime", "l4_radar", "l5_llm", "l6_security"):
        assert key in payload["layers"]

    out.clear()
    rc2 = con.execute_line("risk crypto")
    assert rc2 == 0
    joined = "\n".join(out)
    assert "L1" in joined and "L6" in joined


def test_cli_cta_presets_and_param_tuning(tmp_path: Path) -> None:
    con, out = _make_console(tmp_path)
    assert con.execute_line("cta preset conservative --json") == 0
    applied = json.loads("\n".join(out))
    assert applied["ok"] is True
    assert applied["profile"] == "conservative"

    out.clear()
    assert con.execute_line("cta set cta_lookback_days 35 --json") == 0
    out.clear()
    assert con.execute_line("cta show --json") == 0
    cur = json.loads("\n".join(out))
    assert cur["cta_profile"] == "conservative"
    assert cur["cta_lookback_days"] == 35


def test_cli_agent_11_clients_list_and_export(tmp_path: Path, monkeypatch) -> None:
    con, out = _make_console(tmp_path)
    assert con.execute_line("agent list --json") == 0
    data = json.loads("\n".join(out))
    assert data["ok"] is True
    assert data["count"] == 13
    ids = {c["id"] for c in data["clients"]}
    assert {"openclaw", "hermes", "workbuddy", "qoder", "kimi-code", "zcode", "claude-code", "cursor"}.issubset(ids)

    monkeypatch.chdir(tmp_path)
    out.clear()
    assert con.execute_line("agent init zcode --json") == 0
    exp = json.loads("\n".join(out))
    assert exp["ok"] is True
    assert exp["clients"] == ["zcode"]
    assert any(p.endswith("SKILL.md") for p in exp["files"])
    assert any(p.endswith("zcode.mcp.json") for p in exp["files"])


def test_cli_auth_lifecycle_enable_status_disable(tmp_path: Path) -> None:
    con, out = _make_console(
        tmp_path,
        inputs=["boss", "Boss Admin", "StrongPass99", "StrongPass99", "WrongPass", "StrongPass99"],
    )
    assert con.execute_line("auth enable --json") == 0
    res = json.loads("\n".join(out))
    assert res["ok"] is True
    assert res["enabled"] is True

    out.clear()
    assert con.execute_line("auth status --json") == 0
    st = json.loads("\n".join(out))
    assert st["enabled"] is True
    assert st["username"] == "boss"

    # 错误密码不能直接关闭管理员锁
    out.clear()
    assert con.execute_line("auth disable --json") == 1
    bad = json.loads("\n".join(out))
    assert bad["ok"] is False

    # 输入正确当前密码后方可关闭
    out.clear()
    assert con.execute_line("auth disable --json") == 0
    dis = json.loads("\n".join(out))
    assert dis["enabled"] is False


def test_cli_academy_handbook_and_typo_suggestion(tmp_path: Path) -> None:
    con, out = _make_console(tmp_path)
    assert con.execute_line("academy --json") == 0
    toc = json.loads("\n".join(out))
    assert len(toc["chapters"]) >= 6

    out.clear()
    assert con.execute_line("academy 2") == 0
    assert any("截面" in ln for ln in out)

    out.clear()
    assert con.execute_line("rsk") == 1
    assert any("risk" in ln for ln in out)


def test_cli_book_command_reads_trading_terminal_service(tmp_path: Path, monkeypatch) -> None:
    con, out = _make_console(tmp_path)

    def _fake_book(self, market: str, symbol: str, force: bool = False):
        return {
            "symbol": symbol,
            "display_symbol": symbol,
            "market": market,
            "feed_source": "schwab_l1_live",
            "market_session": "overnight",
            "bid": 133.25,
            "ask": 133.28,
            "bid_size": 200,
            "ask_size": 150,
            "last_price": 133.27,
            "mid_price": 133.265,
            "spread_bps": 2.25,
            "price_decimals": 2,
            "quote_time_str": "17:05:10",
            "recent_trades": [{"time": "17:05:10", "side": "buy", "price": 133.27, "amount": 25}],
        }

    monkeypatch.setattr("quant_system.trading_terminal.service.TradingTerminalService.get_book_and_trades", _fake_book)
    assert con.execute_line("book NVDA tradfi --json") == 0
    bk = json.loads("\n".join(out))
    assert bk["feed_source"] == "schwab_l1_live"
    assert bk["last_price"] == 133.27


def test_cli_perp_phase_0_to_2_drift_carry_pit_offline(tmp_path: Path) -> None:
    con, out = _make_console(tmp_path)

    assert con.execute_line("perp drift --refresh --json") == 0
    drift = json.loads("\n".join(out))
    assert drift["ok"] is True
    assert "drift_detected" in drift
    assert "frozen_strategy_version" in drift

    out.clear()
    assert con.execute_line("perp carry --json") == 0
    carry = json.loads("\n".join(out))
    assert carry["shadow_only"] is True
    assert "cash_usd" in carry

    out.clear()
    assert con.execute_line("perp pit --json") == 0
    pit = json.loads("\n".join(out))
    assert pit["ok"] is True
    assert pit["delisted_tracked_count"] >= 1
    assert "1000PEPEUSDT" in pit["contract_multipliers"]

    # 同时验证非 JSON 表格渲染路径无格式化异常
    out.clear()
    assert con.execute_line("perp pit") == 0
    assert any("1000PEPEUSDT:1000x" in ln for ln in out)
    out.clear()
    assert con.execute_line("perp drift") == 0
    out.clear()
    assert con.execute_line("perp carry") == 0


def test_cli_predict_gates_and_arb_offline(tmp_path: Path, monkeypatch) -> None:
    con, out = _make_console(tmp_path)

    assert con.execute_line("predict gates --json") == 0
    gate = json.loads("\n".join(out))
    assert gate["total_checks"] == 5
    assert isinstance(gate["checks"], list) and len(gate["checks"]) == 5

    fake_arb = {
        "ok": True,
        "events_scanned": 12,
        "executable_count": 1,
        "opportunities": [
            {
                "arb_type": "complete_set",
                "title": "Sample Election Complete Set",
                "guaranteed_roi_pct": 2.4,
                "net_apy_pct": 18.5,
                "executable": True,
            }
        ],
    }
    monkeypatch.setattr("quant_system.prediction.combinatorial_arb.load_combinatorial_arb_scan", lambda: fake_arb)
    out.clear()
    assert con.execute_line("predict arb --json") == 0
    arb = json.loads("\n".join(out))
    assert arb["ok"] is True
    assert arb["executable_count"] == 1


def test_cli_scheduler_and_survival_commands_offline(tmp_path: Path) -> None:
    con, out = _make_console(tmp_path)

    assert con.execute_line("scheduler status --json") == 0
    st = json.loads("\n".join(out))
    assert st["state"] in {"SLEEPING", "TRIAGING", "FUNNEL_RUNNING", "TRIPPED"}
    assert st["allow_idle_polling"] is False

    out.clear()
    assert con.execute_line("scheduler tick --dry-run --json") == 0
    tk = json.loads("\n".join(out))
    assert tk["ok"] is True

    out.clear()
    assert con.execute_line("survival observe 14 --json") == 0
    sv_on = json.loads("\n".join(out))
    assert sv_on["ok"] is True
    assert sv_on["survival_discipline"]["observation_window"]["active"] is True

    out.clear()
    assert con.execute_line("survival clear --json") == 0
    sv_off = json.loads("\n".join(out))
    assert sv_off["ok"] is True
    assert sv_off["survival_discipline"]["observation_window"]["active"] is False


def test_cli_purged_legacy_frontier_and_10mcp_wording() -> None:
    root = Path(__file__).resolve().parents[2]
    i18n_src = (root / "quant_system" / "cli" / "i18n.py").read_text(encoding="utf-8")
    console_src = (root / "quant_system" / "cli" / "console.py").read_text(encoding="utf-8")
    assert "10D Manifold" not in i18n_src
    assert "SE-SymEvo" not in i18n_src
    assert "10-MCP" not in console_src
    assert "MCP 10 Clients" not in console_src
    assert "10 端 Agent" not in console_src

