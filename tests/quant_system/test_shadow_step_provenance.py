"""合成面板与隔离候选队列，仅用于复现影跑审核边界。"""
import json
from datetime import datetime, timezone

import pytest

from quant_system.broker.base import Quote
from quant_system.research_os import shadow_paper_bridge as shadow
from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    def forbid_live(*args, **kwargs):
        pytest.fail("测试不得访问外部报价")

    monkeypatch.setattr(shadow, "_try_fetch_live_quotes", forbid_live)
    return shadow.ShadowPaperBridge(base_dir=tmp_path / "paper", warehouse_path=tmp_path / "local.duckdb")


@pytest.fixture
def panel(bridge):
    return _five_steps(bridge)


def _five_steps(bridge, periodic=False):
    bars = generate_correlated_universe_benchmark(
        ["SPY", "QQQ", "NVDA", "AAPL", "MSFT", "AMZN"], interval="15m", count=420,
    )
    if periodic:
        bars = {
            s: [dict(rows[i % 160], t=row["t"]) for i, row in enumerate(rows)]
            for s, rows in bars.items()
        }
    bridge.deploy_recipe({
        "recipe_id": "synthetic", "market": "tradfi", "interval": "15m",
        "rebalance_bars": 6, "no_trade_band": 0.04, "mtf_trend_filter": True,
        "expected_slippage_bps": 3.0,
    })
    for stop in range(256, 261):
        prefix = {s: rows[:stop] for s, rows in bars.items()}
        quotes = {
            s: Quote(symbol=s, bid=r[-1]["c"] * 0.9998, ask=r[-1]["c"] * 1.0002, last=r[-1]["c"],
                     timestamp=datetime.fromtimestamp(r[-1]["t"], tz=timezone.utc))
            for s, r in prefix.items()
        }
        assert bridge.step_forward_paper(quotes_override=quotes, panel_override=prefix)["ok"]
    assert len(bridge._state["parity_history"]) == 5
    return bars


@pytest.mark.parametrize("case", ["complete", "short", "missing_time"])
def test_audit_must_never_replay_future(bridge, panel, monkeypatch, case):
    _check_window(bridge, panel, monkeypatch, case)


def test_short_repeating_panel_cannot_pass(bridge, monkeypatch):
    panel = _five_steps(bridge, periodic=True)
    _check_window(bridge, panel, monkeypatch, "complete")
    _check_window(bridge, panel, monkeypatch, "periodic")


def _check_window(bridge, panel, monkeypatch, case):
    rec = bridge._state["parity_history"][-1]
    cutoff = rec["last_bar_ts"]
    assert cutoff == panel["SPY"][259]["t"]
    if case == "missing_time":
        rec.pop("last_bar_ts")
    start = 160 if case in ("short", "periodic") else 0
    window = {s: rows[start:] for s, rows in panel.items()}
    original = shadow.run_pure_math_cta_pipeline
    future_counts = []

    def observe(replay, *args, **kwargs):
        future_counts.append(max(sum(row["t"] > cutoff for row in rows) for rows in replay.values()))
        return original(replay, *args, **kwargs)

    with monkeypatch.context() as capture:
        capture.setattr(shadow, "run_pure_math_cta_pipeline", observe)
        result = bridge.audit_paper_backtest_parity(panel_override=window)
    assert not any(future_counts)
    if case == "complete":
        assert future_counts and result["verdict"] == "DIAGNOSTIC_ONLY"
        assert result["weight_l1_drift"] == 0 and result["checked_steps"] == 5
    else:
        assert result.get("verdict") == "UNVERIFIED"


@pytest.mark.parametrize("step", [-1, -2])
def test_audit_must_detect_changed_step(bridge, panel, step):
    bridge._state["parity_history"][step]["target_weights"] = {"TSLA": 0.90}
    result = bridge.audit_paper_backtest_parity(panel_override={s: r[:260] for s, r in panel.items()})
    assert result["verdict"] == "POISON_DETECTED_BLOCK"
    assert not bridge.promote_to_live_candidate(force=False)["ok"]


def test_unversioned_panel_cannot_qualify(bridge, panel):
    assert not bridge.promote_to_live_candidate(force=False)["ok"]
    result = bridge.audit_paper_backtest_parity(panel_override={s: r[:260] for s, r in panel.items()})
    assert result["verdict"] == "DIAGNOSTIC_ONLY" and not result["timing_verified"]
    exported = bridge.promote_to_live_candidate(force=False)
    assert not exported["ok"] and not bridge.list_live_candidates()


@pytest.mark.parametrize("blocked", [True, False], ids=["poison", "missing"])
def test_arena_requires_audit(bridge, blocked):
    for symbol in ("STAR", "DRAG"):
        bridge.enroll_arena_challenger({
            "recipe_id": symbol, "market": "tradfi", "interval": "1h",
            "no_trade_band": 0.01, "target_weights": {symbol: 0.92},
        })
    star = drag = 100.0
    for i in range(15):
        star *= 1.016 if i % 2 == 0 else 1.008
        drag *= 0.992 if i % 2 == 0 else 0.996
        assert bridge.step_arena_forward(quotes_override={"STAR": star, "DRAG": drag}, fee_bps=4.0)["ok"]
    slot = bridge._arena_state["slots"]["slot_1"]
    assert not slot.get("last_parity_audit")
    if blocked:
        slot["last_parity_audit"] = {"verdict": "POISON_DETECTED_BLOCK"}
    out = bridge.evaluate_arena_leaderboard(auto_promote=True)
    top = out["leaderboard"][0]
    assert top["slot_id"] == "slot_1" and top["z_score"] >= 1.65
    assert not out["live_execution_enabled"]
    assert not top["eligible_for_live_candidate"]
    assert not out["promoted_candidates"] and not bridge.list_live_candidates()


@pytest.mark.parametrize("passed,confirmed", [(False, True), (True, False), (True, True)])
def test_legacy_candidate_needs_proof(bridge, passed, confirmed):
    candidate = {
        "candidate_id": "legacy", "status": "pending_human_approval", "requires_human_unlock": True,
        "shadow_metrics": {"step_count": 10, "gate_passed": passed},
    }
    bridge.candidates_path.write_text(json.dumps([candidate]), encoding="utf-8")
    out = bridge.decide_live_candidate(candidate_id="legacy", decision="approve", confirm_approval=confirmed)
    saved = bridge.list_live_candidates()[0]
    assert not saved.get("live_execution_enabled")
    assert not out["ok"] and saved["status"] != "approved"


def _versioned_steps(bridge, monkeypatch):
    """在隔离仓内模拟按分钟接收的完整快照，不接入任何行情服务。"""
    from quant_system.research_os import data_warehouse as wh

    start = int(datetime(2024, 1, 3, 14, 35, tzinfo=timezone.utc).timestamp())
    now = [start + 300 * 60 + 2]

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now[0], tz=tz)

    def quotes(market, symbols, prices):
        assert market == "tradfi" and symbols == ["SPY"]
        return {"SPY": Quote(symbol="SPY", bid=99.99, ask=100.01, last=100,
                             timestamp=Clock.now(timezone.utc))}, "schwab_live_quotes"

    def bar(i):
        return {"t": start + i * 60, "o": 100, "h": 102, "l": 99, "v": 100000,
                "c": 101.0 if i == 299 else 100.5}

    monkeypatch.setattr(shadow, "datetime", Clock)
    monkeypatch.setattr(shadow, "_try_fetch_live_quotes", quotes)
    monkeypatch.setattr(wh, "_receipt_ns", lambda: now[0] * 1_000_000_000)
    assert bridge.deploy_factor_strategy({
        "formula": "clip(close - 100, -3, 3)", "market": "tradfi", "symbol": "SPY", "interval": "1m",
    })["ok"]
    db = bridge.warehouse_path
    wh.upsert_rich_bars("tradfi", "SPY", "1m", [bar(i) for i in range(300)], db_path=db, source="schwab_1m_bvc")
    with wh.warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET received_ns=(ts+61)*1000000000, available_ts=ts+61")

    def advance(i):
        now[0] = start + (i+1)*60 + 2
        if i >= 300:
            wh.upsert_rich_bars("tradfi", "SPY", "1m", [bar(i)], db_path=db, source="schwab_1m_bvc")
        assert bridge.step_forward_paper()["ok"]

    for i in range(299, 304):
        advance(i)
    history = bridge._state["parity_history"]
    assert [r["held_at_step"] for r in history] == [False, True, True, True, True]
    assert all(r["target_weights"] == {"SPY": 0.85} for r in history)
    result = bridge.audit_paper_backtest_parity()
    assert result["timing_verified"] is True and result["checked_steps"] == 5
    assert result["verdict"] == "VERIFIED_CLEAN" and result["weight_l1_drift"] == 0
    return advance


def test_verified_approval_and_replay_lock(bridge, monkeypatch):
    _versioned_steps(bridge, monkeypatch)
    candidate = bridge.promote_to_live_candidate()["candidate"]
    assert candidate["preview_only"] is False
    params = {"candidate_id": candidate["candidate_id"], "decision": "approve"}
    assert not bridge.decide_live_candidate(**params, confirm_approval="false")["ok"]
    approved = bridge.decide_live_candidate(**params, confirm_approval=True)
    assert approved["ok"] and approved["candidate"]["status"] == "approved"
    assert approved["candidate"]["live_execution_enabled"] is False
    assert not bridge.decide_live_candidate(**params, confirm_approval=True)["ok"]


def test_new_step_invalidates_approval_even_after_restart(bridge, monkeypatch):
    advance = _versioned_steps(bridge, monkeypatch)
    old = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    candidate = bridge.promote_to_live_candidate()["candidate"]
    advance(304)
    assert not bridge.promote_to_live_candidate()["ok"]
    params = {"candidate_id": candidate["candidate_id"], "decision": "approve", "confirm_approval": True}
    assert not bridge.decide_live_candidate(**params)["ok"]
    assert not old.decide_live_candidate(**params)["ok"]
    assert not old.promote_to_live_candidate()["ok"]


def test_changed_history_is_not_a_match_even_with_equal_signal(bridge, panel):
    panel["SPY"][17]["v"] += 1
    result = bridge.audit_paper_backtest_parity(panel_override=panel)
    assert result["verdict"] == "UNVERIFIED"
    assert not bridge.promote_to_live_candidate()["ok"]


@pytest.mark.parametrize("bad", [True, 0, 99999999999, None])
def test_bad_step_time_is_not_diagnostic_success(bridge, panel, bad):
    bridge._state["parity_history"][1]["decision_ts"] = bad
    result = bridge.audit_paper_backtest_parity(panel_override=panel)
    assert result["verdict"] == "UNVERIFIED"


@pytest.mark.parametrize("value", ["false", "true", 1, {"value": True}])
def test_route_rejects_truthy_non_boolean_confirmation(bridge, monkeypatch, value):
    from types import SimpleNamespace

    from quant_system.dashboard import routes_research_os as routes

    monkeypatch.setattr(routes, "_shadow_for", lambda _: bridge)
    results = []
    handler = SimpleNamespace(_send_json=lambda payload, status: results.append((status, payload)))
    body = {"candidate_id": "missing", "decision": "approve", "confirm_approval": value}
    assert routes.handle_research_os_post(handler, SimpleNamespace(), "/api/research/shadow/decide-candidate", body)
    status, payload = results[0]
    assert status == 403 and payload["code"] == "APPROVAL_CONFIRM_REQUIRED"


@pytest.mark.parametrize("change", ["late", "nano", "missing", "inactive", "candidate", "rejected"])
def test_approval_must_revalidate_receipts_at_decision(bridge, monkeypatch, change):
    from quant_system.research_os.data_warehouse import warehouse_connection

    _versioned_steps(bridge, monkeypatch)
    candidate = bridge.promote_to_live_candidate()["candidate"]
    cid = candidate["candidate_id"]
    if change in ("late", "nano"):
        with warehouse_connection(bridge.warehouse_path) as db:
            if change == "late":
                db.execute("""UPDATE rich_bar_versions SET available_ts=ts+180, received_ns=(ts+180)*1000000000
                               WHERE ts=(SELECT MIN(ts) FROM rich_bar_versions)""")
            else:
                db.execute("UPDATE rich_bar_versions SET received_ns=received_ns+1")
    elif change == "missing":
        bridge.warehouse_path = bridge.base_dir / "other.duckdb"
    elif change == "inactive":
        bridge.toggle_active(False)
    elif change == "candidate":
        candidate["formula"] = "close"
        bridge.candidates_path.write_text(json.dumps([candidate]), encoding="utf-8")
    else:
        assert bridge.decide_live_candidate(candidate_id=cid, decision="reject")["ok"]
        assert not bridge.decide_live_candidate(candidate_id=cid, decision="reject")["ok"]
    if change != "rejected":
        assert bridge.review_queue(verify_id=cid)[0]["review_block"]
    assert not bridge.decide_live_candidate(candidate_id=cid, decision="approve", confirm_approval=True)["ok"]
    assert bridge.list_live_candidates()[0]["status"] != "approved"
    if change in ("late", "nano", "missing"):
        assert not bridge.promote_to_live_candidate()["ok"]
        out = bridge.audit_paper_backtest_parity()
        assert not out["timing_verified"] and out["verdict"] != "VERIFIED_CLEAN"


@pytest.mark.parametrize("change", ["missing", "different", "duplicate", "cash", "resume", "used"])
def test_new_audit_cannot_rehabilitate_unrelated_ledger_or_approval(bridge, monkeypatch, change):
    _versioned_steps(bridge, monkeypatch)
    original = bridge.promote_to_live_candidate()["candidate"]

    def approve(candidate):
        return bridge.decide_live_candidate(candidate_id=candidate["candidate_id"],
                                            decision="approve", confirm_approval=True)["ok"]

    if change in {"missing", "different", "duplicate", "cash"}:
        original_book = json.loads(bridge.ledger_path.read_text(encoding="utf-8"))
        assert original_book["fills"]
        if change == "missing":
            bridge.ledger_path = bridge.base_dir / "absent.json"
        else:
            if change == "different":
                original_book["fills"][0]["symbol"] = "QQQ"
            elif change == "duplicate":
                original_book["fills"].append(original_book["fills"][0])
            else:
                original_book["cash"] += 1
            bridge.ledger_path.write_text(json.dumps(original_book), encoding="utf-8")
        assert not bridge.audit_paper_backtest_parity().get("timing_verified")
        assert not bridge.promote_to_live_candidate()["ok"]
        assert not approve(original)
    elif change == "resume":
        bridge.toggle_active(False)
        bridge.toggle_active(True)
        bridge.audit_paper_backtest_parity()
        assert not approve(original)
    else:
        assert approve(original)
        again = bridge.promote_to_live_candidate()
        assert not again["ok"] or not approve(again["candidate"])


@pytest.mark.parametrize("value", ["false", "true", 1, None])
def test_shadow_pause_stops_stepping_and_rejects_non_boolean(bridge, monkeypatch, value):
    from types import SimpleNamespace

    from quant_system.dashboard import routes_research_os as routes

    assert bridge.deploy_factor_strategy({"formula": "close", "symbol": "SPY", "interval": "1m"})["ok"]
    bridge.toggle_active(False)
    monkeypatch.setattr(routes, "_shadow_for", lambda _: bridge)
    replies = []
    handler = SimpleNamespace(_send_json=lambda data, code: replies.append((code, data)))
    assert routes.handle_research_os_post(handler, SimpleNamespace(), "/api/research/shadow/toggle", {"active": value})
    assert replies[0][0] == 400 and not bridge._state["active"]
    assert not bridge.toggle_active(value)["ok"]
    monkeypatch.setattr(bridge, "_compute_factor_target_weights", lambda *a, **kw: pytest.fail("停用后仍在跑策略"))
    assert not bridge.step_forward_paper()["ok"]


@pytest.mark.parametrize("case", ["ok", "wrong", "nested", "no_realtime", "conflict_time", "suspended",
                                  "bad_clock", "alias", "old", "fake"])
def test_shadow_requires_unambiguous_live_symbol_and_time(monkeypatch, case):
    from types import SimpleNamespace

    from quant_system.broker import schwab_client

    clock = datetime(2024, 1, 3, 16, 1, 30, tzinfo=timezone.utc)
    stamp = int(clock.timestamp() * 1000)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz)

    quote = {"bidPrice": 99.99, "askPrice": 100.01, "lastPrice": 100, "quoteTime": stamp}
    node = {"symbol": "SPY", "realtime": True, "quote": quote}
    if case == "wrong":
        node["symbol"] = "QQQ"
    if case == "nested":
        quote["symbol"] = "QQQ"
    if case == "no_realtime":
        del node["realtime"]
    if case == "conflict_time":
        quote["quoteTimeInLong"] = stamp + 1000
    if case == "bad_clock":
        quote["quoteTime"] = stamp + 0.25
    if case == "old":
        quote["quoteTime"] = stamp - 15001
    if case == "alias":
        quote["bid"] = 1
    if case == "fake":
        quote["adapted"] = True
    if case == "suspended":
        node["securityStatus"] = "Halted"
    real = schwab_client.SchwabClient.quotes
    client = SimpleNamespace(_clock=lambda: clock, _call_client=lambda *a, **kw: None,
                             _json=lambda *a: {"SPY": node})
    client.quotes = lambda syms, **kw: real(client, syms, **kw)
    monkeypatch.setattr(schwab_client, "SchwabClient", lambda: client)
    monkeypatch.setattr(shadow, "datetime", Clock)
    quotes, source = shadow._try_fetch_live_quotes("tradfi", ["SPY"], {})
    assert (source == "schwab_live_quotes") is (case == "ok")
    assert bool(quotes) is (case == "ok")


@pytest.mark.parametrize("purpose", ["reset", "redeploy", "invalid_switch"])
def test_ledger_reset_keeps_the_original_and_requires_real_boolean(bridge, purpose):
    params = {"formula": "close", "symbol": "SPY", "interval": "1m"}
    assert bridge.deploy_factor_strategy(params)["ok"]
    original = bridge.ledger_path.read_bytes()
    if purpose == "invalid_switch":
        assert not bridge.deploy_factor_strategy({**params, "reset_ledger": "false"})["ok"]
        assert bridge.ledger_path.read_bytes() == original
        return
    out = bridge.reset_ledger() if purpose == "reset" else bridge.deploy_factor_strategy(params)
    assert out["ok"]
    saved = list((bridge.base_dir / "archive").glob("*/shadow_paper_ledger.json"))
    assert len(saved) == 1 and saved[0].read_bytes() == original


def test_future_warehouse_version_cannot_change_positions(bridge, monkeypatch):
    from quant_system.research_os import data_warehouse as wh

    _versioned_steps(bridge, monkeypatch)
    before = bridge.ledger_path.read_bytes()
    step = bridge._state["step_count"]
    t = bridge._state["last_step_bar_ts"] + 60
    row = {"t": t, "o": 100, "h": 102, "l": 95, "v": 100000, "c": 95.0}
    wh.upsert_rich_bars("tradfi", "SPY", "1m", [row], db_path=bridge.warehouse_path, source="schwab_1m_bvc")
    assert not bridge.step_forward_paper()["ok"]
    assert bridge.ledger_path.read_bytes() == before and bridge._state["step_count"] == step


@pytest.mark.parametrize("decision", ["approve", "reject"])
@pytest.mark.parametrize("rollback", [False, True])
def test_decision_follows_same_evidence_across_packages(bridge, monkeypatch, decision, rollback):
    _versioned_steps(bridge, monkeypatch)
    first = bridge.promote_to_live_candidate()["candidate"]
    second = bridge.promote_to_live_candidate()["candidate"]
    original = bridge.state_path.read_bytes()
    assert bridge.decide_live_candidate(
        candidate_id=first["candidate_id"], decision=decision, confirm_approval=True,
    )["ok"]
    if rollback:
        bridge.state_path.write_bytes(original)
    restarted = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    assert not restarted.decide_live_candidate(
        candidate_id=second["candidate_id"], decision="approve", confirm_approval=True,
    )["ok"]
    assert not restarted.promote_to_live_candidate()["ok"]


def test_preview_rejection_does_not_reject_official_evidence(bridge, monkeypatch):
    _versioned_steps(bridge, monkeypatch)
    preview = bridge.promote_to_live_candidate(force=True)["candidate"]
    assert bridge.decide_live_candidate(candidate_id=preview["candidate_id"], decision="reject")["ok"]
    current = bridge.promote_to_live_candidate()["candidate"]
    assert bridge.decide_live_candidate(
        candidate_id=current["candidate_id"], decision="approve", confirm_approval=True,
    )["ok"]


@pytest.mark.parametrize("first", ["approve", "reject"])
@pytest.mark.parametrize("recovery", ["restart", "candidates", "state", "rotate", "sibling"])
def test_one_decision_per_deployment_step_survives_restart(bridge, monkeypatch, first, recovery):
    _versioned_steps(bridge, monkeypatch)
    a, b = [bridge.promote_to_live_candidate()["candidate"] for _ in range(2)]
    state = bridge.state_path.read_bytes()
    pending = bridge.candidates_path.read_bytes()
    assert bridge.decide_live_candidate(
        candidate_id=a["candidate_id"], decision=first, confirm_approval=True,
    )["ok"]
    if recovery == "sibling":
        assert not bridge.decide_live_candidate(candidate_id=b["candidate_id"], decision="reject")["ok"]
    elif recovery == "candidates":
        bridge.candidates_path.write_bytes(pending)
    elif recovery in ("state", "rotate"):
        if recovery == "rotate":
            bridge.toggle_active(False)
            for _ in range(31):
                assert bridge.promote_to_live_candidate(force=True)["ok"]
        bridge.state_path.write_bytes(state)
    current = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    current.toggle_active(False)
    current.toggle_active(True)
    assert current.audit_paper_backtest_parity()["timing_verified"]
    assert not current.promote_to_live_candidate()["ok"]
    assert current._state["step_count"] == 5


@pytest.mark.parametrize("rollback", ["state", "head", "missing", "corrupt"])
def test_paused_generation_stays_readable_but_cannot_be_approved(bridge, monkeypatch, rollback):
    _versioned_steps(bridge, monkeypatch)
    package = bridge.promote_to_live_candidate()["candidate"]
    before = bridge.state_path.read_bytes()
    marker = bridge.base_dir / "shadow_state_generation.json"
    prior_head = marker.read_bytes() if marker.exists() else b"{}"
    assert not bridge.toggle_active(False)["active"]
    if rollback == "state":
        bridge.state_path.write_bytes(before)
    elif rollback == "head":
        marker.write_bytes(prior_head)
    elif rollback == "missing":
        if marker.exists():
            marker.unlink()
    else:
        marker.write_bytes(b"{")
    frozen = bridge.state_path.read_bytes()
    restored = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    status = restored.get_status()
    assert status["step_count"] == 5 and status["recipe"] == package["recipe"]
    assert not status["active"] and not status["live_promotion"]["ready"]
    assert not restored.decide_live_candidate(
        candidate_id=package["candidate_id"], decision="approve", confirm_approval=True,
    )["ok"]
    assert not restored.toggle_active(True)["ok"]
    assert bridge.state_path.read_bytes() == frozen
    assert not restored.toggle_active(False)["active"]


def test_pause_from_old_instance_preserves_latest_deployment_and_steps(bridge, monkeypatch):
    stale = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    _versioned_steps(bridge, monkeypatch)
    old = bridge.get_status()
    status = stale.toggle_active(False)
    assert not status["active"] and status["step_count"] == old["step_count"]
    assert status["deployment_id"] == old["deployment_id"]
    assert status["recipe"] == old["recipe"]


def test_legacy_shadow_state_upgrades_only_after_explicit_change(bridge):
    old = {"deployment_id": "legacy", "active": True, "step_count": 3, "recipe": {"id": "legacy"}}
    bridge.state_path.write_text(json.dumps(old), encoding="utf-8")
    restored = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    assert restored.get_status()["active"]
    assert json.loads(bridge.state_path.read_bytes()) == old
    assert not restored.toggle_active(False)["active"]
    assert (bridge.base_dir / "shadow_state_generation.json").exists()
    restarted = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    assert restarted.get_status()["deployment_id"] == "legacy"
    assert restarted.toggle_active(True)["active"]


@pytest.mark.parametrize("target", ["state_generation_path", "state_path"])
@pytest.mark.parametrize("action", ["first", "deploy", "resume"])
def test_failed_shadow_write_cannot_activate_in_memory(bridge, monkeypatch, target, action):
    if action != "first":
        bridge.deploy_recipe({"recipe_id": "existing"})
        bridge.toggle_active(False)
    old = bridge.get_status()
    save = shadow.atomic_write_json

    def interrupted(path, *args, **kwargs):
        if path == getattr(bridge, target):
            raise OSError("模拟写盘中断")
        return save(path, *args, **kwargs)

    monkeypatch.setattr(shadow, "atomic_write_json", interrupted)
    with pytest.raises(OSError):
        if action == "resume":
            bridge.toggle_active(True)
        else:
            bridge.deploy_recipe({"recipe_id": "new"})
    restored = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    for instance in (bridge, restored):
        status = instance.get_status()
        assert not status["active"] and not status["live_promotion"]["ready"]
        assert status["deployment_id"] == old["deployment_id"] and status["recipe"] == old["recipe"]


def test_pause_survives_generation_write_failure(bridge, monkeypatch):
    bridge.deploy_recipe({"recipe_id": "existing"})
    save = shadow.atomic_write_json

    def interrupted(path, *args, **kwargs):
        if path == bridge.state_generation_path:
            raise OSError("模拟代次写入失败")
        return save(path, *args, **kwargs)

    monkeypatch.setattr(shadow, "atomic_write_json", interrupted)
    assert not bridge.toggle_active(False)["active"]
    assert not json.loads(bridge.state_path.read_bytes())["active"]
    restored = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=bridge.warehouse_path)
    assert not restored.get_status()["state_current"]
    assert not restored.toggle_active(True)["ok"]


@pytest.mark.parametrize("key,value", [
    ("activation_seq", 1), ("step_count", 2), ("deployment_id", "other"), ("state_generation", True),
])
def test_inconsistent_generation_fields_fail_closed(bridge, key, value):
    bridge.deploy_recipe({"recipe_id": "existing"})
    marker = bridge.state_generation_path
    data = json.loads(marker.read_bytes())
    data[key] = value
    marker.write_text(json.dumps(data), encoding="utf-8")
    status = bridge.get_status()
    assert not status["state_current"] and not status["active"] and not status["live_promotion"]["ready"]


def test_new_step_allows_fresh_decision_after_rejection(bridge, monkeypatch):
    advance = _versioned_steps(bridge, monkeypatch)
    candidate = bridge.promote_to_live_candidate()["candidate"]
    assert bridge.decide_live_candidate(candidate_id=candidate["candidate_id"], decision="reject")["ok"]
    advance(304)
    assert bridge.audit_paper_backtest_parity()["timing_verified"]
    newer = bridge.promote_to_live_candidate()["candidate"]
    assert newer["shadow_metrics"]["step_count"] == 6
    result = bridge.decide_live_candidate(candidate_id=newer["candidate_id"], decision="approve", confirm_approval=True)
    assert result["ok"] and result["candidate"]["live_execution_enabled"] is False


@pytest.mark.parametrize("formula", ["cs_zscore(ret_5)", "clip(cs_rank (ret_1), 0, 1)", "cs_neutralize(ret_5, ret_1)"])
def test_arena_must_not_translate_a_cross_section_to_a_time_series(bridge, formula):
    result = bridge.enroll_arena_challenger({"formula": formula, "market": "tradfi", "symbol": "SPY"})
    assert not result["ok"] and result["code"] == "CROSS_SECTION_REQUIRED"
    assert not bridge.arena_state_path.exists()


@pytest.mark.parametrize("market,interval,ok", [
    ("tradfi", "1h", True), ("tradfi_50", "1h", True), ("crypto", "1h", False), ("tradfi", "1m", False),
])
def test_arena_requires_one_comparable_market_and_clock(bridge, market, interval, ok):
    assert bridge.enroll_arena_challenger({"formula": "ret_5", "market": "tradfi", "interval": "1h"})["ok"]
    before = bridge.arena_state_path.read_bytes()
    out = bridge.enroll_arena_challenger({"formula": "ret_1", "market": market, "interval": interval})
    assert out["ok"] is ok
    if not ok:
        assert out["code"] == "INCOMPATIBLE_ARENA"
        assert bridge.arena_state_path.read_bytes() == before


@pytest.mark.parametrize("case", ["incomplete", "future", "mismatch", "crossed", "nan", "skewed", "missing"])
def test_arena_unusable_snapshot_cannot_advance_the_control(bridge, case):
    for sym in ("SPY", "QQQ"):
        assert bridge.enroll_arena_challenger({"id": sym, "target_weights": {sym: .8}})["ok"]
    before = bridge.arena_state_path.read_bytes()
    quotes = {"SPY": 100., "QQQ": 200.}
    panel = {s: [{"t": 1000, "c": px}] for s, px in quotes.items()}
    if case == "incomplete":
        del quotes["SPY"]
    elif case == "future":
        panel["QQQ"][0]["t"] = 253402300797
    elif case == "skewed":
        panel["SPY"][0]["t"] = 500
    elif case == "missing":
        panel["SPY"][0].pop("t")
    elif case == "mismatch":
        quotes["SPY"] = Quote("SPX", 99., 101., 100., datetime.now(timezone.utc))
    elif case == "nan":
        quotes["SPY"] = {"last": 1., "bid": float("nan"), "ask": 2.}
    else:
        quotes["SPY"] = {"last": 1., "bid": 3., "ask": 2.}
    result = bridge.step_arena_forward(quotes_override=quotes, panel_override=panel)
    assert not result["ok"]
    assert bridge.arena_state_path.read_bytes() == before and bridge._arena_state["global_step_id"] == 0


@pytest.mark.parametrize("case", ["synthetic", "late", "unclosed", "stale", "valid", "revised"])
def test_single_arena_observation_must_have_one_clock_and_source(bridge, monkeypatch, case):
    from quant_system.research_os import data_warehouse as wh

    start = int(datetime(2024, 1, 3, 14, 35, tzinfo=timezone.utc).timestamp())
    as_of = start + 120 * 60 + (123 if case == "stale" else -1 if case == "unclosed" else 2)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(as_of, tz=tz)

    rows = [{"t": start + i*60, "o": 100., "h": 102., "l": 98., "v": 500., "c": 100.+(i%4)/4}
            for i in range(120)]
    monkeypatch.setattr(shadow, "datetime", Clock)
    monkeypatch.setattr(wh, "_receipt_ns", lambda: as_of * 1_000_000_000)
    db = bridge.warehouse_path
    src = "offline_deterministic_benchmark" if case == "synthetic" else "schwab_1m_bvc"
    wh.upsert_rich_bars("tradfi", "SPY", "1m", rows, db_path=db, source=src)
    with wh.warehouse_connection(db) as con:
        if case != "late":
            con.execute("UPDATE rich_bar_versions SET received_ns=(ts+61)*1000000000, available_ts=ts+61")
    assert bridge.enroll_arena_challenger({"formula": "ret_5", "symbol": "SPY", "interval": "1m"})["ok"]
    before = bridge.arena_state_path.read_bytes()
    reads = []

    def old_request(**kw):
        reads.append(kw["limit"])
        if case == "revised" and len(reads) > 1:
            return rows + [dict(rows[-1], t=rows[-1]["t"]+60)], {"source": src}
        return rows, {"source": src, "is_synthetic_fallback": case == "synthetic"}

    def quote(market, symbols, prices):
        assert market == "tradfi" and symbols == ["SPY"]
        return {"SPY": Quote("SPY", 99., 101., 100., Clock.now(timezone.utc))}, "schwab_live_quotes"

    monkeypatch.setattr(shadow, "resolve_research_candles", old_request)
    monkeypatch.setattr(shadow, "_try_fetch_live_quotes", quote)
    out = bridge.step_arena_forward()
    if case in ("valid", "revised", "unclosed"):
        # 还未收盘时，至多推进至上一根已经收齐的版本。
        expected = rows[-2 if case == "unclosed" else -1]["t"]
        assert out["ok"] and out["last_step_bar_ts"] == expected
        assert out["source_verified"] and out["simulation_only"] and out["data_source"] == "warehouse_duckdb"
        assert len(reads) <= 1
        assert not bridge.step_arena_forward()["ok"]
    else:
        assert not out["ok"] and out["code"] == "UNVERIFIED_PANEL"
        assert bridge.arena_state_path.read_bytes() == before and bridge._arena_state["global_step_id"] == 0


def test_review_queue_distinguishes_old_and_current_proofs(bridge, monkeypatch):
    advance = _versioned_steps(bridge, monkeypatch)
    candidate = bridge.promote_to_live_candidate()["candidate"]
    legacy = {"candidate_id": "legacy", "status": "pending_human_approval"}
    preview = dict(legacy, candidate_id="preview", preview_only=True)
    bridge._save_candidates([candidate, legacy, preview, dict(legacy, status="pending_approval")])
    assert [r["review_block"] for r in bridge.review_queue()] == ["", "LEGACY", "PREVIEW", "LEGACY"]
    assert "review_block" not in bridge.list_live_candidates()[0]
    advance(304)
    assert bridge.review_queue()[0]["review_block"] == "STALE_EVIDENCE"


@pytest.mark.parametrize("decision,status", [("approve", "approved"), ("reject", "rejected")])
def test_desktop_review_route_receipt(bridge, monkeypatch, decision, status):
    from quant_system.dashboard import routes_research_os as routes

    _versioned_steps(bridge, monkeypatch)
    candidate = bridge.promote_to_live_candidate()["candidate"]
    monkeypatch.setattr(routes, "_research_paths", lambda srv: (None, None, bridge.warehouse_path))
    monkeypatch.setattr(routes, "_shadow_for", lambda srv: bridge)
    replies = []

    class Handler:
        def _send_json(self, data, code=200):
            replies.append((code, data))

    handler = Handler()
    url = "/api/research/shadow/"
    assert routes.handle_research_os_get(handler, None, url + "live-candidates", {})
    row = replies[-1][1]["live_candidates"][0]
    assert not row["review_block"] and candidate["candidate_id"] == row["candidate_id"]
    body = dict(candidate_id=row["candidate_id"], decision=decision, confirm_approval=decision == "approve")
    assert routes.handle_research_os_post(handler, None, url + "decide-candidate", body)
    code, result = replies[-1]
    assert code == 200 and result["ok"] is True
    receipt = result["candidate"]
    assert receipt["candidate_id"] == row["candidate_id"] and receipt["status"] == status
    assert receipt["live_execution_enabled"] is False
    assert routes.handle_research_os_get(handler, None, url + "live-candidates", {})
    assert replies[-1][1]["live_candidates"][0]["status"] == status
    assert routes.handle_research_os_post(handler, None, url + "decide-candidate", body)
    assert replies[-1][1]["code"] == "ALREADY_REVIEWED"
