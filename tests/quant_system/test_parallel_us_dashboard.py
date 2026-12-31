"""切换到并行美股模拟盘时，行情和账户按各自证据返回。"""
import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_system.dashboard import routes_trading_settings as api
from quant_system.dashboard import status_builder
from quant_system.prism_core.realtime import mtm_service
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


@pytest.fixture
def parallel(tmp_path, monkeypatch):
    fields = ("status_path", "paper_ledger_path", "live_ledger_path", "validation_path", "kill_switch_path",
              "logs_dir", "h19_watchlist_path", "options_snapshots_dir", "evolution_report_path", "alpha_state_path",
              "genome_path", "runtime_config_path", "secrets_path")
    srv = SimpleNamespace(**{k: tmp_path/k for k in fields}, security_vault=None, risk_radar_path=None,
                          enable_background_feeds=False)
    save_runtime_config(UserRuntimeConfig(venue="binance"), srv.runtime_config_path)
    stamp = datetime.now(timezone.utc).isoformat()
    status = dict(venue="schwab", mode="paper", domain="tradfi", strategy_mode="pure_math_cta",
                  updated_at=stamp, heartbeat_utc=stamp, cash=3200, equity=4000, daily_pnl=5,
                  positions={"SPY": dict(quantity=2, avg_price=385, market_value=800)}, session_open=True,
                  session_phase="overnight", llm={"lights": {"SPY": {"light": "green"}, "QQQ": {"light": "yellow"}}},
                  signals={"_swing": {"action": "HOLD", "reason": "持仓或目标标的缺少有效报价，本次不调仓"}})
    srv.paper_ledger_path.write_text(json.dumps({"cash": 777, "positions": {"GLD": {"quantity": 7}}}))
    srv.live_ledger_path.write_text(json.dumps({"venue": "ibkr", "cash": 555}))
    monkeypatch.setattr(status_builder, "_system_info", lambda **kw: dict(
        venue=kw["venue_override"], active_domain="tradfi", market_track="us_equity", execution_mode="paper",
        schwab_ready=True, security_vault={"sealed": False, "enrolled": True}))
    monkeypatch.setattr("quant_system.risk_radar.RISK_RADAR_PATH", tmp_path/"radar.json")
    ticks = {}
    for i, sym in enumerate(mtm_service.DEFAULT_TRADFI_WATCH_SYMBOLS):
        ticks[sym] = dict(venue="schwab", symbol=sym, price=410+i, source="schwab_live", change_pct=1.2,
                          quote_time_ms=int(time.time()*1000), updated_ms=int(time.time()*1000))
    monkeypatch.setattr(mtm_service, "peek_tradfi_tick", lambda v, k: ticks.get(k) if v == "schwab" else None)
    monkeypatch.setattr(mtm_service, "get_tradfi_realtime_feed", lambda v, **kw: SimpleNamespace(
        all_snapshots=lambda: ticks if v == "schwab" else {},
        status=lambda: dict(venue=v, connected=True, source=v+"_live")))
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code, **kw: replies.append((data, code)))

    def read(path="status", venue="schwab"):
        srv.status_path.write_text(json.dumps(status), encoding="utf-8")
        params = {"venue": [venue], "fresh": ["1"], "domain": ["tradfi"]}
        assert api.handle_trading_get(handler, srv, "/api/"+path, params)
        data, code = replies.pop()
        assert code == 200
        return data

    return read, status, ticks


def test_parallel_status_has_own_snapshot_not_other_accounts(parallel):
    read, _, _ = parallel
    d = read()
    assert d["status"] and d["status"]["cash"] == 3200
    assert d["account_source"] == "paper_snapshot" and d["system"]["view_only"] is True
    assert d["status"]["signals"]["_swing"]["action"] == "HOLD"
    assert set(d["status"]["llm"]["lights"]) == {"SPY", "QQQ"}
    assert d["paper_ledger"] is d["live_ledger"] is None
    assert not d["paper_validation"] and not d["paper_progress"] and not d["events"]
    mtm = d["tradfi_realtime"]["mtm"]
    assert len(mtm["indices"]) == 3 and all(i["price"] > 0 for i in mtm["indices"])
    assert len(mtm["sectors"]) == 12 and all(i["price"] > 0 for i in mtm["sectors"])
    other = read("realtime/mtm")
    assert other["account_source"] == "paper_snapshot" and other["mtm"]["cash_usd"] == 3200
    assert set(other["mtm"]["positions"]) == {"SPY"}


@pytest.mark.parametrize("overrides", [
    {"venue": "ibkr"}, {"venue": None}, {"domain": "crypto"}, {"mode": "live"},
    {"heartbeat_utc": "2099-01-01T00:00:00Z"}, {"positions": {"SPY": {"broker": "ibkr"}}},
    {"paper_scope": {"venue": "ibkr"}}, {"updated_at": "2099-01-01T00:00:00Z"},
])
def test_wrong_snapshot_never_leaks_accounts_or_blocks_price(parallel, overrides):
    read, status, _ = parallel
    status.update(overrides)
    data = read()
    assert data["account_source"] == "unavailable" and data["status"] is None
    assert data["paper_ledger"] is data["live_ledger"] is None
    assert data["tradfi_realtime"]["mtm"]["quotes"]["SPY"]["price"] == 410
    mtm = read("realtime/mtm")
    assert mtm["account_source"] == "unavailable"
    assert not mtm["mtm"].get("positions") and mtm["mtm"].get("equity_usd") is None
    assert mtm["quotes"]["SPY"]["price"] == 410


def test_parallel_prices_obey_explicit_venue(parallel):
    read, _, _ = parallel
    other = read("realtime/mtm", "ibkr")
    assert other["venue"] == "ibkr" and "SPY" not in other["quotes"]
    assert other["account_source"] == "unavailable" and not other["mtm"].get("positions")


@pytest.mark.parametrize("offset", [-120, 120])
def test_new_download_does_not_make_old_or_future_quote_live(parallel, offset):
    read, _, ticks = parallel
    ticks["SPY"]["quote_time_ms"] += 1000*offset
    for data in (read()["tradfi_realtime"], read("realtime/mtm")):
        assert "SPY" not in data["mtm"]["updated_positions"]
        assert data["mtm"]["equity_usd"] == 4000


def test_cash_and_daily_change_are_not_invented(parallel):
    read, status, _ = parallel
    status.pop("cash")
    data = read("realtime/mtm")["mtm"]
    assert data["cash_usd"] is None
    assert data["equity_usd"] == 4020 and data["daily_pnl_usd"] == 25
    status.pop("daily_pnl")
    assert read("realtime/mtm")["mtm"]["daily_pnl_usd"] is None
    status.pop("equity")
    assert read("realtime/mtm")["mtm"]["equity_usd"] is None


def test_explicitly_flat_snapshot_never_borrows_old_positions():
    current = dict(positions={}, cash=1000, equity=1000, venue="schwab", mode="paper")
    previous = dict(positions={"SPY": dict(quantity=1, avg_price=400, market_value=410)})
    result, mtm = mtm_service.overlay_tradfi_realtime_mtm(current, previous, {})
    assert not result["positions"] and not mtm["positions"] and mtm["equity_usd"] == 1000


@pytest.mark.parametrize("bad", [
    {"source": "public_us_live"}, {"venue": "ibkr"}, {"symbol": "QQQ"},
    {"quote_time_ms": None}, {"updated_ms": int(time.time() * 1000) - 5000},
])
def test_wrong_quote_cannot_move_positions(parallel, bad):
    read, _, ticks = parallel
    ticks["SPY"].update(bad)
    for data in (read()["tradfi_realtime"], read("realtime/mtm")):
        assert not data["mtm"]["updated_positions"] and data["mtm"]["equity_usd"] == 4000
        if "venue" in bad or "symbol" in bad:
            assert "SPY" not in data["mtm"]["quotes"]
    if "quote_time_ms" in bad:
        assert read("realtime/mtm")["quotes"]["SPY"]["ts_ms"] == 0


@pytest.mark.parametrize("params", [
    {"venue": ["schwab", "ibkr"]}, {"domain": ["crypto"], "venue": ["schwab"]},
    {"domain": ["tradfi"], "venue": ["binance"]}, {"domain": ["tradfi", "crypto"]},
])
def test_conflicting_requests_rejected_before_reading_accounts(tmp_path, params):
    srv = SimpleNamespace(runtime_config_path=tmp_path/"settings")
    save_runtime_config(UserRuntimeConfig(venue="binance"), srv.runtime_config_path)
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code, **kw: replies.append((data, code)))
    assert api.handle_trading_get(handler, srv, "/api/realtime/mtm", params)
    result, code = replies.pop()
    assert code == 400 and not result["ok"] and "mtm" not in result


def test_realtime_poll_can_reach_index_renderer():
    """秒级轮询必须能直接更新指数，缺报价时清屏，基金代替指数要写明来源。"""
    node = shutil.which("node")
    if node is None:
        pytest.skip("需要本地网页脚本运行环境")
    core = Path(status_builder.__file__).with_name("app_core.js")
    subprocess.run([node, "-e", """
const fs = require('node:fs'), vm = require('node:vm'), assert = require('node:assert/strict');
const px = {}, detail = {}, env = {
  document: { querySelectorAll: () => [], querySelector: () => null, addEventListener() {},
    getElementById: id => ({usIdxNasdaqPx: px, usIdxNasdaqChg: detail})[id] },
  window: { addEventListener() {} }, localStorage: { getItem: () => null, setItem() {} },
  setInterval() {}, setTimeout() {}, loc: s => s,
};
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), env);
env.renderUsIndicesFromMtm({indices: [{id: 'nasdaq', price: 410}]}, {});
assert.equal(px.textContent, '410.00');
env.renderUsIndicesFromMtm(null, {});
assert.equal(px.textContent, '--');
env.renderUsIndicesFromMtm({quotes: {QQQ: {price: 409}}}, {});
assert.equal(px.textContent, '409.00');
assert.match(detail.textContent, /QQQ/);
""", str(core)], check=True, timeout=15)
