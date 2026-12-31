"""只使用临时提案队列，审计在内存中核对，绝不发送委托。"""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest

from quant_system.agent_bridge.mcp_server import PrismQuantMCPServer
from quant_system.agent_bridge.proposal_queue import ProposalQueue
from quant_system.dashboard import routes_agent_harness as routes

_INPUT = dict(venue="schwab", symbol="SPY", side="BUY", notional_usd=100.0, rationale="合成检查")


@pytest.fixture
def queue(tmp_path):
    return ProposalQueue(path=tmp_path / "queue.json")


@pytest.mark.parametrize("case", [
    "approve", "reject", "missing", "string", "number", "repeat", "duplicate", "expired",
    "empty", "no_symbol", "no_amount", "stale_review",
])
def test_decision_targets_one_pending_proposal(monkeypatch, queue, case):
    first = queue.create(actor="test", **_INPUT)
    proposal_id = first["proposal_id"]
    body = {"proposal_id": proposal_id, "approve": case != "reject"}
    if case == "missing":
        body.pop("approve")
    elif case == "string":
        body["approve"] = "false"
    elif case == "number":
        body["approve"] = 1
    elif case == "repeat":
        queue.decide(proposal_id, approve=False)
    elif case == "duplicate":
        queue.path.write_text(json.dumps([first, dict(first, symbol="NVDA")]), encoding="utf-8")
    elif case == "empty":
        queue.path.write_text(json.dumps([{"proposal_id": proposal_id}]), encoding="utf-8")
    elif case in {"expired", "no_symbol", "no_amount", "stale_review"}:
        first.update({
            "expired": {"status": "EXPIRED"}, "no_symbol": {"symbol": ""},
            "no_amount": {"notional_usd": None}, "stale_review": {"reviewed_by": "previous"},
        }[case])
        queue.path.write_text(json.dumps([first]), encoding="utf-8")

    replies, decisions = [], []
    audit = SimpleNamespace(append=lambda *a, **kw: decisions.append(kw["details"]["decision"]))
    handler = SimpleNamespace(_send_json=lambda data, status=200: replies.append((status, data["ok"])))
    monkeypatch.setattr(routes, "TamperEvidentAuditChain", lambda **kw: audit)
    monkeypatch.setattr(routes, "ProposalQueue", lambda: queue)
    before = queue.path.read_bytes()
    assert routes.handle_agent_harness_post(handler, object(), "/api/agent-hub/proposals/decide", body)
    if case in {"approve", "reject"}:
        assert replies == [(200, True)]
        assert decisions == [queue.list()[0]["status"]] == ["APPROVED" if case == "approve" else "REJECTED"]
    else:
        assert replies == [(400, False)]
        assert not decisions and queue.path.read_bytes() == before


@pytest.mark.parametrize("value", [True, "1", float("nan"), float("inf"), 0.001, 0, -1])
def test_invalid_amount_does_not_replace_queue(queue, value):
    queue.create(actor="test", **_INPUT)
    before = queue.path.read_bytes()
    with pytest.raises(ValueError):
        queue.create(actor="test", **dict(_INPUT, notional_usd=value))
    assert queue.path.read_bytes() == before


@pytest.mark.parametrize("field,value", [
    ("stop_price", float("nan")), ("take_profit_price", float("inf")),
    ("stop_price", 0.0000001), ("take_profit_price", True),
])
def test_invalid_prices_do_not_silently_disappear(queue, field, value):
    with pytest.raises(ValueError):
        queue.create(actor="test", **dict(_INPUT, **{field: value}))
    assert not queue.path.exists()


def test_review_preserves_stored_prices_and_amount(queue):
    row = queue.create(actor="test", **dict(_INPUT, notional_usd=1.994), stop_price=0.000001, take_profit_price=2.0)
    saved = queue.decide(row["proposal_id"], approve=True)
    assert saved["notional_usd"] == 1.99 and saved["stop_price"] == 0.000001 and saved["take_profit_price"] == 2.0
    assert queue.list() == [saved]


def test_direct_review_requires_boolean_and_pending_status(queue):
    item = queue.create(actor="test", **_INPUT)
    before = queue.path.read_bytes()
    with pytest.raises(ValueError):
        queue.decide(item["proposal_id"], approve="false")
    assert queue.path.read_bytes() == before
    queue.decide(item["proposal_id"], approve=True)
    before = queue.path.read_bytes()
    with pytest.raises(ValueError):
        queue.decide(item["proposal_id"], approve=False)
    assert queue.path.read_bytes() == before


def test_concurrent_reviews_record_only_one_decision(queue):
    item = queue.create(actor="test", **_INPUT)
    ready = Barrier(2)

    def review(approve):
        target = ProposalQueue(path=queue.path)
        ready.wait(timeout=5)
        try:
            return target.decide(item["proposal_id"], approve=approve)
        except ValueError:
            return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(review, [True, False]))
    assert results.count(None) == 1
    assert queue.list() == [row for row in results if row is not None]


@pytest.mark.parametrize("amount", [True, "1", 1])
def test_mcp_proposal_preserves_amount_type(tmp_path, queue, amount):
    server = PrismQuantMCPServer(
        config_path=tmp_path / "config.json", kill_switch_path=tmp_path / "stop",
        proposals_path=queue.path, audit_chain=SimpleNamespace(append=lambda *a, **kw: None),
    )
    result = server.handle_request({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "pq_propose_live_action", "arguments": dict(_INPUT, notional_usd=amount)},
    })
    if type(amount) is int:
        reply = json.loads(result["result"]["content"][0]["text"])
        assert reply["ok"] and reply["executed"] is False
        assert [row["notional_usd"] for row in queue.list()] == [1.0]
    else:
        assert not queue.path.exists()


def test_research_review_summary_separates_pending_and_human_decisions(queue):
    sample = dict(_INPUT, actor="agent:research_ai_dispatcher", notional_usd=200)
    pending = queue.create(**sample)
    approved = queue.create(**sample, auto_approve=True)
    for _ in range(32):
        queue.create(**_INPUT, actor="agent:test")
    rows = queue.list()
    rows[-1].update(status="APPROVED", reviewed_by="human")
    rows[-2].update(status="REJECTED", reviewed_by="system:research_gate")
    result = routes._proposal_overview(rows)
    assert len(result["proposals"]) == 30
    assert result["pending_proposals"] == 31
    assert result["pending_items"][-1] == pending
    assert result["research_approvals"] == [approved]
    assert queue.list()[0] == pending
