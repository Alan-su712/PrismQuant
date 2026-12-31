"""用合成成交检验同目录并发、整拍提交和来源时点。"""

import copy
import json
from datetime import datetime, timedelta, timezone

import pytest

from quant_system.broker.base import Quote
from quant_system.research_os import shadow_paper_bridge as shadow


def _app(tmp_path):
    return shadow.ShadowPaperBridge(base_dir=tmp_path, warehouse_path=tmp_path / "bars.db")


def _add(app, sym="SPY", **extra):
    return app.enroll_arena_challenger({"market": "tradfi", "interval": "1h", "target_weights": {sym: .8}, **extra})


@pytest.mark.parametrize("action", ["enroll", "step", "wait", "read", "other"])
def test_arena_stale_writer_cannot_erase_step(tmp_path, monkeypatch, action):
    app = _app(tmp_path)
    assert _add(app)["ok"]
    peer = _app(tmp_path / "other" if action == "other" else tmp_path)
    if action == "other":
        assert _add(peer, "WIN")["ok"]
        assert len(app.evaluate_arena_leaderboard()["leaderboard"]) == 1
        return

    def publish():
        assert _add(peer, "QQQ")["ok"]
        assert peer.step_arena_forward(quotes_override={"SPY": 100., "QQQ": 100.})["ok"]

    if action == "wait":
        execute = app._execute_virtual_slot_step

        def delayed(*a, **kw):
            if not peer._arena_state["global_step_id"]:
                publish()
            return execute(*a, **kw)

        monkeypatch.setattr(app, "_execute_virtual_slot_step", delayed)
    else:
        publish()
    if action == "read":
        assert len(app.evaluate_arena_leaderboard()["leaderboard"]) == 2
        return
    result = _add(app, "MSFT") if action == "enroll" else app.step_arena_forward(quotes_override={"SPY": 103.})
    assert not result["ok"]
    restored = _app(tmp_path)
    assert restored._arena_state == peer._arena_state
    assert restored._arena_state["global_step_id"] == 1


def test_enrollment_response_cannot_mutate_subsequent_positions(tmp_path):
    app = _app(tmp_path)
    result = _add(app)
    result["slot"]["recipe"]["target_weights"]["QQQ"] = 1.0
    assert app._arena_state == _app(tmp_path)._arena_state
    assert app.step_arena_forward(quotes_override={"SPY": 104.})["ok"]


@pytest.mark.parametrize("phase", ["first_slot", "save", "missing", "syntax", "duplicate", "count", "balance",
                                   "quotes", "bad_record"])
def test_incomplete_step_never_reappears(tmp_path, monkeypatch, phase):
    app = _app(tmp_path)
    assert _add(app)["ok"]
    path = app.arena_state_path
    baseline = copy.deepcopy(app._arena_state)
    if phase in {"first_slot", "save"}:
        def interrupt(*args, **kw):
            raise OSError("模拟写入中断")

        if phase == "first_slot":
            execute = app._execute_virtual_slot_step

            def fail(slot, *a, **kw):
                if slot["slot_id"] == "slot_1":
                    interrupt()
                return execute(slot, *a, **kw)

            monkeypatch.setattr(app, "_execute_virtual_slot_step", fail)
        else:
            monkeypatch.setattr(shadow, "atomic_write_json", interrupt)
        with pytest.raises(OSError):
            app.step_arena_forward(quotes_override={"SPY": 104.})
        assert app._arena_state == baseline == _app(tmp_path)._arena_state
        return
    if phase == "missing":
        path.unlink()
    else:
        data = json.loads(path.read_bytes())
        if phase == "count":
            data["global_step_id"] = 20
        if phase == "balance":
            data["slots"]["slot_1"]["cash"] = None
        if phase == "quotes":
            data["last_quotes_snapshot"] = {"SPY": [1., 1., 1., "not_a_date"]}
        if phase == "bad_record":
            data["slots"]["slot_1"]["step_records"] = [{"step_id": 5, "return": 1.}]
        raw = json.dumps(data)
        if phase == "duplicate":
            raw = '{"global_step_id":0,' + raw[1:]
        path.write_text("{" if phase == "syntax" else raw, encoding="utf-8")
        app = _app(tmp_path)
    before = path.read_bytes() if path.exists() else None
    assert not _add(app, "QQQ")["ok"]
    assert not app.step_arena_forward(quotes_override={"SPY": 104.})["ok"]
    assert (path.read_bytes() if path.exists() else None) == before
    assert not app.ledger_path.exists()


@pytest.mark.parametrize("case", ["ok", "stock", "mixed", "other", "symbol", "bool", "future",
                                  "bad_time", "backward", "quote_bool", "zero_volume", "stopped"])
def test_arena_rejects_conflicts_before_advancing(tmp_path, case):
    app = _app(tmp_path)
    if case in {"stock", "mixed", "other"}:
        weights = {"BTCUSDT": .5}
        if case != "stock":
            weights["SPY"] = .3
        assert not _add(app, target_weights=weights, market="crypto" if case == "other" else "tradfi")["ok"]
        return
    assert _add(app)["ok"]
    now = datetime.now(timezone.utc)
    stamp = now - timedelta(seconds=2)
    val = {"symbol": "SPY", "last": 100., "bid": 99., "ask": 101., "timestamp": stamp.isoformat()}
    if case == "symbol":
        val["symbol"] = "QQQ"
    if case == "bool":
        val["bid"] = True
    if case == "future":
        val["timestamp"] = (now + timedelta(hours=1)).isoformat()
    if case == "bad_time":
        val["timestamp"] = "bad"
    if case == "quote_bool":
        val = Quote("SPY", True, 100., 99., stamp)
    if case == "backward":
        assert app.step_arena_forward(quotes_override={"SPY": Quote("SPY", 100., 101., 100., now)})["ok"]
        val = Quote("SPY", 101., 102., 101., stamp)
    panel = None
    if case in {"zero_volume", "stopped"}:
        panel = {"SPY": [{"t": 1000, "c": 100., "v": 0. if case == "zero_volume" else 1., "halted": case == "stopped"}]}
    before = app.arena_state_path.read_bytes()
    result = app.step_arena_forward(quotes_override={"SPY": val}, panel_override=panel)
    assert result["ok"] is (case == "ok")
    if case != "ok":
        assert app.arena_state_path.read_bytes() == before
