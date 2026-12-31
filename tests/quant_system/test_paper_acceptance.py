"""本地合成验收证据，只到启动条件检查为止。"""

import json
import os
from datetime import datetime, timedelta, timezone

import pytest

from quant_system import __main__ as cli
from quant_system.broker.base import BrokerError, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET
from quant_system.config import Settings
from quant_system.engine import paper_validation as validation


SCOPE = dict(market="us_equity", venue="schwab", strategy_mode="core_index", paper_id="a" * 32)


@pytest.fixture
def evidence(tmp_path, monkeypatch):
    logs = tmp_path / "logs"
    logs.mkdir()
    ledger = tmp_path / "ledger.json"
    report = tmp_path / "report.json"
    monkeypatch.setattr(validation, "LOGS_DIR", logs)
    monkeypatch.setattr(validation, "PAPER_LEDGER_PATH", ledger)
    monkeypatch.setattr(validation, "PAPER_VALIDATION_PATH", report)
    monkeypatch.setattr(cli, "PAPER_VALIDATION_PATH", report)
    ledger.write_text(json.dumps(dict(initial_capital=100, cash=100, positions={}, fills=[], paper_scope=SCOPE,
                                      updated_at="2024-04-30T00:00:00Z")), encoding="utf8")
    return logs, ledger, report


def write_loops(logs, start=datetime(2024, 1, 2, 10, tzinfo=ET), count=96, mode="paper"):
    rows = [dict(event="loop", data=dict(mode=mode, **SCOPE), time=(start + timedelta(days=i)).isoformat())
            for i in range(count)]
    (logs / "loops.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf8")


def allowed():
    return cli.check_live_gate(isatty_fn=lambda: True, read_line_fn=lambda _: cli.LIVE_CONFIRM_PHRASE)[0]


@pytest.mark.parametrize("case", ["closed", "future", "naive", "missing_mode", "early_close"])
def test_only_identifiable_past_paper_sessions_count(evidence, case):
    logs, _, _ = evidence
    start = {
        "closed": datetime(2024, 1, 2, 20, 30, tzinfo=ET),
        "future": datetime.now(timezone.utc) + timedelta(days=5),
        "naive": datetime(2024, 1, 2, 10),
        "early_close": datetime(2024, 11, 29, 13, 0, tzinfo=ET),
        "missing_mode": datetime(2024, 1, 2, 10, tzinfo=ET),
    }[case]
    write_loops(logs, start, count=1 if case == "early_close" else 96)
    if case == "missing_mode":
        path = logs / "loops.jsonl"
        path.write_text(path.read_text(encoding="utf8").replace('"mode": "paper", ', ""), encoding="utf8")
    result = validation.validate_paper()
    assert not result["pass"] and result["trading_days"] == 0
    assert not allowed()


@pytest.mark.parametrize("case", ["short", "invalid_flag", "not_object", "crash", "future_report", "stale", "inflated"])
def test_report_alone_cannot_authorize_live_gate(evidence, case):
    logs, _, report = evidence
    write_loops(logs, count=1 if case == "short" else 96)
    result = validation.validate_paper(min_calendar_days=1, min_trading_days=1)
    assert result["pass"]
    if case == "invalid_flag":
        result["pass"] = "false"
    elif case == "not_object":
        result = []
    elif case == "crash":
        result["crashes"] = 1
    elif case == "inflated":
        result["calendar_days"] += 1
    elif case == "future_report":
        result["checked_at"] = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    elif case == "stale":
        assert allowed()
        path = logs / "loops.jsonl"
        stamp = path.stat().st_mtime_ns
        with path.open("a", encoding="utf8") as f:
            f.write('{"event":"fatal","data":{"mode":"paper"}}\n')
        os.utime(path, ns=(stamp, stamp))
    report.write_text(json.dumps(result), encoding="utf8")
    assert not allowed()
    if case == "stale":
        assert not validation.validate_paper()["pass"]


@pytest.mark.parametrize("where", ["logs", "report"])
def test_invalid_timezone_offset_rejects_evidence(evidence, where):
    logs, _, report = evidence
    write_loops(logs)
    result = validation.validate_paper()
    assert result["pass"]
    if where == "logs":
        path = logs / "loops.jsonl"
        path.write_text(path.read_text(encoding="utf8").replace("-05:00", "-04:60", 1), encoding="utf8")
    else:
        result["checked_at"] = "2024-05-10T10:00:00-04:60"
        report.write_text(json.dumps(result), encoding="utf8")
    assert not allowed()


@pytest.mark.parametrize("change", ["ledger", "report"])
def test_recheck_evidence_when_confirmation_returns(evidence, change):
    logs, ledger, report = evidence
    write_loops(logs)
    assert validation.validate_paper()["pass"] and allowed()

    def confirm(_):
        (ledger if change == "ledger" else report).write_text("{}", encoding="utf8")
        return cli.LIVE_CONFIRM_PHRASE

    assert not cli.check_live_gate(isatty_fn=lambda: True, read_line_fn=confirm)[0]


@pytest.mark.parametrize("capital", [float("nan"), 0, -1, True])
def test_invalid_capital_never_reaches_confirmation(evidence, capital):
    write_loops(evidence[0])
    assert validation.validate_paper()["pass"]
    cfg = Settings(capital_usd=capital, strategy_mode=cli.DEFAULT_STRATEGY_MODE, mode="live")
    assert not cli.check_live_gate(settings=cfg, isatty_fn=lambda: True,
                                   read_line_fn=lambda _: pytest.fail("不应进入确认"))[0]


def test_failed_report_write_cannot_return_pass(evidence):
    write_loops(evidence[0])
    assert not validation.validate_paper(output_path=evidence[0])["pass"]


def test_valid_micro_fill_and_display_rounding(evidence):
    logs, ledger, _ = evidence
    write_loops(logs)
    fill = dict(symbol="SPY", side="BUY", quantity=0.000001, price=10, notional=0, timestamp="2024-01-02T15:00:00Z")
    ledger.write_text(json.dumps(dict(initial_capital=100, cash=99.99999, fills=[fill], paper_scope=SCOPE,
                                      updated_at="2024-04-30T00:00:00Z",
                                      positions={"SPY": {"quantity": 0.000001}})), encoding="utf8")
    assert validation.validate_paper()["pass"] and allowed()


def test_last_unit_remains_sellable_exactly_once(evidence):
    logs, ledger, _ = evidence
    write_loops(logs)
    now = datetime(2024, 2, 1, 10, tzinfo=ET)
    broker = PaperBroker(ledger, clock=lambda: now, paper_scope=validation.paper_scope("schwab", "core_index"))
    quotes = {"SPY": Quote("SPY", 100, 100, 100, now)}
    broker.submit_limit("SPY", "BUY", 0.000002, 100)
    broker.sync(quotes)
    broker.submit_limit("SPY", "SELL", 0.000001, 100)
    broker.sync(quotes)
    assert broker.positions()["SPY"].quantity == 0.000001
    assert broker.mark_equity(quotes) == 100
    assert validation.validate_paper()["pass"]
    broker.submit_limit("SPY", "SELL", 0.000001, 100)
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "SELL", 0.000001, 100)
    broker.sync(quotes)
    assert not broker.positions() and len(broker.fills()) == 3
    assert validation.validate_paper()["pass"]


def test_zero_holdings_cannot_create_zero_size_order(evidence):
    broker = PaperBroker(evidence[1])
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "SELL", 0.000001, 100)
    assert not broker.open_orders()


@pytest.mark.parametrize("reserved", [0, 0.000001, 0.000049])
def test_cash_limit_uses_actual_micro_units(evidence, reserved):
    logs, ledger, _ = evidence
    write_loops(logs)
    now = datetime(2024, 2, 1, 10, tzinfo=ET)
    broker = PaperBroker(ledger, clock=lambda: now, paper_scope=validation.paper_scope("schwab", "core_index"))
    if reserved:
        broker.submit_limit("SPY", "BUY", reserved, 1)
    with pytest.raises(BrokerError):
        broker.submit_limit("SPY", "BUY", 100 - reserved + 0.000001, 1)
    broker.submit_limit("SPY", "BUY", 100 - reserved, 1)
    broker.sync({"SPY": Quote("SPY", 1, 1, 1, now)})
    assert broker.positions()["SPY"].quantity == 100 and not broker.open_orders()
    assert validation.validate_paper()["pass"]


def test_existing_order_cannot_spend_missing_cash_unit(evidence):
    _, ledger, _ = evidence
    now = datetime(2024, 2, 1, 10, tzinfo=ET)
    PaperBroker(ledger, clock=lambda: now).submit_limit("SPY", "BUY", 100, 1)
    data = json.loads(ledger.read_text(encoding="utf8"))
    data["cash"] = 99.999999
    ledger.write_text(json.dumps(data), encoding="utf8")
    resumed = PaperBroker(ledger, clock=lambda: now)
    resumed.sync({"SPY": Quote("SPY", 1, 1, 1, now)})
    assert not resumed.fills() and not resumed.positions()


@pytest.mark.parametrize("bad", [
    [], None, {"cash": 100}, {"cash": float("nan")}, {"fees_paid": -1, "cash": 101},
    {"positions": {"SPY": {"quantity": -1}}},
    {"fills": [dict(symbol="SPY", side="OTHER", quantity=1, price=1)]},
    {"fills": [dict(symbol="SPY", side="SELL", quantity=1, price=1)], "cash": 101},
    {"fills": [dict(symbol="SPY", side="BUY", quantity=1, price=10, notional=1)],
     "cash": 99, "positions": {"SPY": {"quantity": 1}}},
    {"fills": [dict(symbol="SPY", side="BUY", quantity=0.000001, price=10)], "cash": 99.99999},
    {"fills": [dict(symbol="SPY", side="BUY", quantity=1, price=10, fee=1)],
     "cash": 90, "positions": {"SPY": {"quantity": 1}}},
    {"fills": [dict(symbol="SPY", side="BUY", quantity=1, price=10, fee=0.01)], "fees_paid": 0.01,
     "cash": 90, "positions": {"SPY": {"quantity": 1}}},
    {"fills": [dict(symbol="SPY", side="BUY", quantity=0.000001, price=10, notional=-0.00001)],
     "cash": 99.99999, "positions": {"SPY": {"quantity": 0.000001}}},
    {"fills": [dict(symbol="SPY", side="BUY", quantity=1, price=10)],
     "cash": 90, "positions": {"SPY": {"quantity": 1, "avg_price": float("nan")}}},
])
def test_unverifiable_paper_cash_or_positions_fail_closed(evidence, bad):
    logs, ledger, _ = evidence
    write_loops(logs)
    if isinstance(bad, dict) and bad != {"cash": 100}:
        bad = json.loads(ledger.read_text(encoding="utf8")) | bad
        for fill in bad.get("fills", []):
            fill["timestamp"] = "2024-01-02T15:00:00Z"
    ledger.write_text(json.dumps(bad), encoding="utf8")
    assert not validation.validate_paper()["pass"]
    assert not allowed()
