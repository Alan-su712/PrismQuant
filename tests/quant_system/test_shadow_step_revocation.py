"""撤回时只保留隔离模拟账本的对账记录，不得形成晋级凭证。"""

from datetime import datetime, timezone

import pytest

from quant_system.broker.base import Quote
from quant_system.research_os import data_warehouse as warehouse, shadow_paper_bridge as shadow
from tests.quant_system import test_status_and_autopilot_revocation as controls

scheduler = controls.scheduler


@pytest.mark.parametrize("sell", [False, True])
@pytest.mark.parametrize("stage,action", [
    ("sync", "ok"), ("sync", "global"), ("generation", "kill"), ("state", "resume"),
])
def test_shadow_withdrawn_before_step_commit(tmp_path, scheduler, monkeypatch, stage, action, sell):
    start = int(datetime(2024, 1, 3, 14, 35, tzinfo=timezone.utc).timestamp())
    now = start + 300 * 60 + 2

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(now, tz=tz)

    def quotes(market, symbols, prices):
        assert market == "tradfi" and symbols == ["SPY"]
        quote = Quote(symbol="SPY", bid=99.99, ask=100.01, last=100, timestamp=Clock.now(timezone.utc))
        return {"SPY": quote}, "schwab_live_quotes"

    def bar(i):
        close = 99.5 if sell and i == 303 else 101.0 if i == 299 else 100.5
        return {"t": start + i * 60, "o": 100, "h": 102, "l": 99, "v": 100000, "c": close}

    db = tmp_path / "local.duckdb"
    bridge = shadow.ShadowPaperBridge(base_dir=tmp_path / "paper", warehouse_path=db)
    monkeypatch.setattr(shadow, "datetime", Clock)
    monkeypatch.setattr(shadow, "_try_fetch_live_quotes", quotes)
    monkeypatch.setattr(warehouse, "_receipt_ns", lambda: now * 1_000_000_000)
    assert bridge.deploy_factor_strategy({
        "formula": "clip(close - 100, -3, 3)", "market": "tradfi", "symbol": "SPY", "interval": "1m",
    })["ok"]
    warehouse.upsert_rich_bars("tradfi", "SPY", "1m", [bar(i) for i in range(300)], db_path=db, source="schwab_1m_bvc")
    with warehouse.warehouse_connection(db) as conn:
        conn.execute("UPDATE rich_bar_versions SET received_ns=(ts+61)*1000000000, available_ts=ts+61")

    # 前四步有逐条可得时间，仍不足五步审批门槛。第五步分别持仓不动或卖出平仓。
    for i in range(299, 304):
        now = start + (i + 1) * 60 + 2
        if i >= 300:
            warehouse.upsert_rich_bars("tradfi", "SPY", "1m", [bar(i)], db_path=db, source="schwab_1m_bvc")
        if i < 303:
            assert bridge.step_forward_paper()["ok"]
    assert len(bridge._state["parity_history"]) == 4
    assert not bridge.promote_to_live_candidate()["ok"]

    job = scheduler._jobs["research_os_shadow_paper"]
    job.running = job.enabled = True
    monkeypatch.setattr(shadow, "get_shadow_paper_bridge", lambda **kw: bridge)
    broker = bridge._broker()
    monkeypatch.setattr(bridge, "_broker", lambda: broker)
    original_sync, original_write = broker.sync, shadow.atomic_write_json
    hit = []

    def withdraw(tag):
        if tag == stage and not hit:
            hit.append(tag)
            controls._withdraw(scheduler, job, action)

    def sync(*args, **kwargs):
        original_sync(*args, **kwargs)
        withdraw("sync")

    def write(path, *args, **kwargs):
        if path == bridge.state_generation_path:
            withdraw("generation")
        if path == bridge.state_path:
            withdraw("state")
        return original_write(path, *args, **kwargs)

    monkeypatch.setattr(broker, "sync", sync)
    monkeypatch.setattr(shadow, "atomic_write_json", write)
    result = scheduler._execute_job(job)
    assert hit
    restored = shadow.ShadowPaperBridge(base_dir=bridge.base_dir, warehouse_path=db)
    assert restored._state_is_current()
    latest = restored._state["parity_history"][-1]
    assert latest["orders"] == int(sell)
    assert bool(restored._broker().positions()) is not sell
    assert latest["ledger_id"] == bridge._evidence_id(shadow.safe_read_json(bridge.ledger_path, default=None))
    authorized = action == "ok"
    assert latest["source_verified"] is authorized
    assert job.ok_count == int(authorized) and result["ok"] is authorized
    audit = restored.audit_paper_backtest_parity()
    assert (audit["verdict"] == "VERIFIED_CLEAN") is authorized
    assert restored.promote_to_live_candidate()["ok"] is authorized
