"""同一张本地模拟账本，网页和命令行必须给出相同的结论。"""

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.cli.console import QuantDeveloperConsole
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


@pytest.fixture
def ledger():
    now = datetime.now(timezone.utc)
    return dict(
        venue="binance", execution_mode="paper", strategy_mode="meta_carry_4h", updated_utc=now.isoformat(),
        equity_usd=9876.5, available_balance_usd=0, positions={}, cycles_run=3,
        meta_carry_meta={"updated_utc": (now - timedelta(seconds=1)).isoformat(), "interval": "4h"},
        meta_carry_summary={"ok": True, "target_count": 0, "pending_count": 0, "symbols_evaluated": 10},
        closed_trades=[{"pnl_usd": 7, "funding_complete": True}, {"pnl_usd": -3, "funding_complete": True},
                       {"pnl_usd": 1, "funding_complete": False, "symbol": "ETHUSDT", "side": "LONG",
                        "exit_notional_usd": 310, "partial_exit_notional_usd": 100, "closed_utc": now.isoformat()}],
    )


def test_read_only_console(tmp_path, ledger, monkeypatch):
    import quant_system.paths as paths

    cfg = tmp_path / "config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance", execution_mode="paper"), cfg)
    path = tmp_path / "state.json"
    monkeypatch.setattr(paths, "crypto_alpha_state_path", lambda venue: path)
    out = []
    con = QuantDeveloperConsole(config_path=cfg, print_fn=out.append, use_rich=False, initial_lang="zh-CN")

    def read(command="perp status"):
        out.clear()
        assert con.execute_line(command + " --json") == 0
        return json.loads("\n".join(out))

    assert not read()["available"] and not path.exists()
    path.write_text(json.dumps(ledger))
    before = path.read_bytes()
    data = read()
    assert data == read("status")["perp_paper"]
    assert data["empty_reason"] == "no_target" and data["available_balance_usd"] == 0
    assert data["closed"] == 3 and data["verified"] == 2 and data["win_rate_pct"] == 50
    assert data["last_exit"]["amount_usd"] == 210 and data["last_exit"]["side"] == "LONG"
    assert "closed_trades" not in data and path.read_bytes() == before
    out.clear()
    assert con.execute_line("perp status") == 0
    text = "\n".join(out)
    assert "9,876.50" in text and "未达" in text and "平多" in text
    for change in ({"venue": "bybit"}, {"execution_mode": "live"}, {"execution_mode": None}):
        path.write_text(json.dumps({**ledger, **change}))
        assert not read()["available"]
    ledger["closed_trades"] = [{"pnl_usd": 2}]
    ledger["meta_carry_meta"]["updated_utc"] = "2020-01-01T00:00:00Z"
    path.write_text(json.dumps(ledger))
    assert read()["win_rate_pct"] is None and read()["health"] == "stale" and not read()["empty_reason"]
    ledger["meta_carry_meta"]["updated_utc"] = "2999-01-01T00:00:00Z"
    path.write_text(json.dumps(ledger))
    assert read()["health"] == "invalid_time"
    ledger["meta_carry_meta"]["updated_utc"] = ledger["updated_utc"]
    ledger["meta_carry_summary"]["ok"] = False
    path.write_text(json.dumps(ledger))
    assert read()["health"] == "failed"


def test_web_paper_ledger(ledger):
    js = Path(__file__).resolve().parents[2] / "quant_system/dashboard/app_panels.js"
    script = """
const assert=require('node:assert/strict'), _activeVenueId='binance';
const d={venue:'binance',config:{venue:'binance',execution_mode:'paper'},alpha_x:LEDGER};
const ax=d.alpha_x, read=()=>paperAccountView(d);
let view=read();
assert.equal(view.all.length,3);
assert.equal(view.verified.length,2);
assert.equal(view.winRate,50);
assert.equal(view.noTarget,10);
ax.meta_carry_meta.updated_utc='2020-01-01T00:00:00Z';
assert.equal(read().health,'stale');
assert(!read().noTarget);
ax.meta_carry_meta.updated_utc='2999-01-01T00:00:00Z';
assert.equal(read().health,'invalid_time');
ax.meta_carry_meta.updated_utc=ax.updated_utc;
ax.meta_carry_summary.ok=false;
assert.equal(read().health,'failed');
ax.closed_trades=[{pnl_usd:1,funding_complete:'true'}];
assert.equal(read().winRate,null);
ax.venue='bybit';
assert(!read().ax);
ax.venue='binance';ax.execution_mode='live';
assert(!read().ax);
d.alpha_x={venue:'binance',equity_usd:10000};
assert(!read().ax);
""".replace("LEDGER", json.dumps(ledger))
    source = js.read_text(encoding="utf-8")
    start = source.index("function paperAccountView(")
    proc = subprocess.run(["node", "-"], input=source[start:source.index("function renderCryptoOmni(", start)] + script,
                          encoding="utf-8", capture_output=True, timeout=12)
    assert proc.returncode == 0, proc.stderr[:360]
