"""独立一级「风控中心」后端聚合器与 /api/risk/overview 路由测试。"""

from __future__ import annotations

import json
import threading
import urllib.request
from pathlib import Path

from quant_system.dashboard.risk_overview import build_risk_center_payload
from quant_system.dashboard.server import create_server
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def test_build_risk_center_payload_aggregates_six_layers_and_kill_state(tmp_path: Path) -> None:
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            llm_provider="deepseek",
            llm_enabled=True,
            risk_overrides={
                "max_positions": 4,
                "max_position_pct": 0.35,
                "intraday_stop_loss_pct": 0.08,
                "daily_loss_limit_pct": 0.06,
            },
        ),
        cfg_path,
    )
    status_file = tmp_path / "status.json"
    status_file.write_text(
        json.dumps(
            {
                "mode": "paper",
                "equity": 10000.0,
                "daily_return_pct": -2.5,
                "positions": {
                    "NVDA": {"qty": 40, "mark_price": 125.0, "market_value": 5000.0, "avg_cost": 120.0},
                },
                "vol_signal": {"panic_level": "BACKWARDATION", "size_multiplier": 0.72, "term_ratio": 1.12},
                "llm": {
                    "lights": {
                        "NVDA": {"light": "red", "reason": "突发监管调查"},
                        "SPY": {"light": "green", "reason": "市场平稳"},
                    },
                    "last_error": "",
                },
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    from quant_system.engine.journal import Journal

    logs_dir = tmp_path / "logs"
    Journal(logs_dir).record("risk_reject", {"symbol": "NVDA", "reason": "单票集中度超限，风控拦截"})
    kill_path = tmp_path / "kill.flag"

    # 1) 警戒态（集中度 50% > 35% + VIX 倒挂 + AI 红灯）
    payload = build_risk_center_payload(
        status_path=status_file,
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=kill_path,
        logs_dir=logs_dir,
        risk_radar_path=tmp_path / "radar.json",
        h19_watchlist_path=tmp_path / "h19.json",
        options_snapshots_dir=tmp_path / "opt",
        evolution_report_path=tmp_path / "evo.json",
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
        futures_ledger_path=tmp_path / "fut.json",
        leverage_audit_path=tmp_path / "lev.json",
    )
    assert payload["overall"]["level"] == "warn"
    assert payload["overall"]["kill_switch"] is False
    assert payload["meters"]["slots"]["used"] == 1
    assert payload["meters"]["slots"]["limit"] == 4
    assert payload["meters"]["concentration"]["max_symbol"] == "NVDA"
    assert payload["meters"]["concentration"]["max_weight_pct"] == 50.0
    assert payload["meters"]["daily_drawdown"]["current_pct"] == 2.5
    assert payload["layers"]["l3_regime"]["panic_level"] == "BACKWARDATION"
    assert payload["layers"]["l5_llm"]["counts"] == {"green": 1, "yellow": 0, "red": 1}
    assert payload["layers"]["l6_security"]["immutable_live_rules"]["max_live_capital_usd"] == 100.0
    assert len(payload["exposures"]) == 2
    assert payload["exposures"][0]["symbol"] == "NVDA"
    assert payload["exposures"][0]["light"] == "red"
    assert any(ev["category"] == "reject" and ev["symbol"] == "NVDA" for ev in payload["risk_events"])

    # 2) KILL 急停激活后立升级为 critical
    kill_path.write_text("manual kill", encoding="utf-8")
    payload_kill = build_risk_center_payload(
        status_path=status_file,
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=kill_path,
        logs_dir=logs_dir,
        risk_radar_path=tmp_path / "radar.json",
        h19_watchlist_path=tmp_path / "h19.json",
        options_snapshots_dir=tmp_path / "opt",
        evolution_report_path=tmp_path / "evo.json",
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
        futures_ledger_path=tmp_path / "fut.json",
        leverage_audit_path=tmp_path / "lev.json",
    )
    assert payload_kill["overall"]["level"] == "critical"
    assert payload_kill["overall"]["kill_switch"] is True


def test_risk_center_http_endpoint_and_static_script(tmp_path: Path) -> None:
    srv = create_server(
        port=0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "kill.flag",
        logs_dir=tmp_path / "logs",
        risk_radar_path=tmp_path / "radar.json",
        h19_watchlist_path=tmp_path / "h19.json",
        options_snapshots_dir=tmp_path / "opt",
        evolution_report_path=tmp_path / "evo.json",
        runtime_config_path=tmp_path / "user_config.json",
        secrets_path=tmp_path / "secrets.json",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"
        with urllib.request.urlopen(f"{base}/api/risk/overview", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
            assert set(data["layers"].keys()) == {
                "l1_gate",
                "l2_futures",
                "l3_regime",
                "l4_radar",
                "l5_llm",
                "l6_security",
            }
        with urllib.request.urlopen(f"{base}/static/risk_center.js", timeout=5) as js_resp:
            assert js_resp.status == 200
            js_text = js_resp.read().decode("utf-8")
            assert "initRiskCenter" in js_text
    finally:
        srv.shutdown()
        srv.server_close()


def test_us_market_indices_extraction_and_etf_fallback() -> None:
    from quant_system.prism_core.realtime.mtm_service import (
        DEFAULT_TRADFI_WATCH_SYMBOLS,
        build_us_market_indices,
        overlay_tradfi_realtime_mtm,
    )

    for sym in ("$COMPX", "$SPX", "$DJI", "QQQ", "SPY", "DIA"):
        assert sym in DEFAULT_TRADFI_WATCH_SYMBOLS

    ticks = {
        "$COMPX": {"price": 23850.72, "prev_close": 23826.04, "net_change": 24.68, "change_pct": 0.10, "source": "schwab_live", "updated_ms": 123},
        "$SPX": {"price": 7215.42, "prev_close": 7222.54, "net_change": -7.12, "change_pct": -0.10, "source": "schwab_live", "updated_ms": 123},
        "QQQ": {"price": 645.25, "change_pct": 0.17},
        "SPY": {"price": 720.41, "change_pct": -0.10},
        # 道琼斯指数本体缺失时自动回退到 DIA 联动报价
        "DIA": {"price": 503.19, "prev_close": 504.42, "net_change": -1.23, "change_pct": -0.24, "source": "public_us_live", "updated_ms": 123},
    }
    indices = build_us_market_indices(ticks)
    assert [x["id"] for x in indices] == ["nasdaq", "sp500", "dow"]
    assert indices[0]["price"] == 23850.72 and indices[0]["etf_symbol"] == "QQQ" and indices[0]["etf_price"] == 645.25
    assert indices[1]["price"] == 7215.42 and indices[1]["change_pct"] == -0.10
    assert indices[2]["is_etf_fallback"] is True and indices[2]["price"] == 503.19

    _, summary = overlay_tradfi_realtime_mtm({"positions": {}, "cash": 10000.0}, None, ticks)
    assert len(summary["indices"]) == 3
