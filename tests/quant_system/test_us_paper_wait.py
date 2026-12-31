"""用模拟时钟阻塞本机风险提示。保留锁定的委托、时点和阈值。"""
import threading
from datetime import timedelta

import pytest

from quant_system.broker.base import Quote
from quant_system.llm.risk_filter import LLMRiskFilter, RiskAssessment
from tests.quant_system.test_dual_speed_runner import _state
from tests.quant_system.test_monthly_paper_state import NEW, OLD, account


@pytest.mark.parametrize("mode", [OLD, NEW])
@pytest.mark.parametrize("why", ["missing", "stale", "future", "invalid", "no_daily"])
def test_unavailable_marks_describe_pool_without_orders(tmp_path, mode, why):
    runner, broker, clock = account(tmp_path, mode)
    runner._swing_targets = lambda *_: {} if why == "no_daily" else {"AAPL": .5}
    quotes = runner.market.quotes

    def feed(symbols):
        rows = quotes(symbols)
        if why == "missing":
            rows.pop("AAPL", None)
        elif why in {"stale", "future"}:
            offset = 1 if why == "future" else -runner.settings.max_quote_age_s - 1
            rows["AAPL"] = Quote("AAPL", 99., 101., 100., clock.now + timedelta(seconds=offset))
        elif why == "invalid":
            rows["AAPL"] = Quote("AAPL", 100., 90., 95., clock.now)
        return rows

    runner.market.quotes = feed
    result = runner.run_cycle()
    assert not runner._last_error and not broker.open_orders() and not broker.fills()
    assert not _state(tmp_path)
    signals = result["signals"]
    assert signals["_swing"]["action"] == "HOLD"
    assert "SHY" in signals and all(s in signals for s in runner.settings.universe)
    for symbol, row in signals.items():
        if symbol.startswith("_"):
            continue
        assert row.get("action") not in ("BUY", "SELL") and "score" not in row
        assert row["reason"]
    if why != "no_daily":
        assert "报价" in signals["AAPL"]["reason"] and "目标" in signals["AAPL"]["reason"]
    else:
        assert "日线" in signals["SHY"]["reason"]
    runner.market.quotes = quotes
    runner._swing_targets = lambda *_: {"AAPL": .5}
    clock.now += timedelta(seconds=60)
    runner.run_cycle()
    assert [(o.symbol, o.side) for o in broker.open_orders()] == [("SHY", "SELL")]


class DelayedLights(LLMRiskFilter):
    def __init__(self, cfg):
        super().__init__(client=self, settings=cfg)
        self.entered = threading.Event()
        self.release = threading.Event()
        self.calls = []
        self.workers = []

    def usage_summary(self):
        return {}

    def refresh(self, symbols, now):
        self.workers.append(threading.current_thread())
        self.calls.append(now)
        if not getattr(self, "in_place", False):
            self._assessments = {}
        self._assessments["AAPL"] = RiskAssessment("AAPL", "red", "示例", now)
        self._last_refresh_at = now
        self.entered.set()
        if not self.release.wait(6):
            raise TimeoutError("人工闸门超时")
        return self._assessments


@pytest.mark.parametrize("mode", [OLD, NEW])
def test_local_lights_never_block_paper_stop_or_publish_too_early(tmp_path, mode):
    runner, broker, clock = account(tmp_path, mode)
    broker._ledger["positions"] = {"AAPL": {"quantity": 1., "avg_price": 100.}}
    broker._save()
    runner._swing_targets = lambda *_: {"AAPL": 1.}
    risk = runner.risk_filter = DelayedLights(runner.settings)
    runner._local_paper_lights = True
    risk.in_place = True
    first = []
    cycle = threading.Thread(target=lambda: first.append(runner.run_cycle()))
    cycle.start()
    try:
        assert risk.entered.wait(3)
        cycle.join(1.5)
        assert not cycle.is_alive(), "等待风险提示卡住下一轮检查"
        assert not first[0]["llm"]["lights"] and not broker.open_orders()
        clock.now += timedelta(seconds=60)
        runner.market.prices["AAPL"] = 75.
        result = runner.run_cycle()
        assert not runner._last_error
        assert not result["llm"]["lights"] and len(risk.calls) == 1
        assert result["heartbeat_utc"] != first[0]["heartbeat_utc"]
        assert [(o.symbol, o.side) for o in broker.open_orders()] == [("AAPL", "SELL")]
        assert result["signals"]["AAPL"]["action"] == "SELL"
    finally:
        risk.release.set()
        cycle.join(3)
        for job in risk.workers:
            job.join(3)


def test_finished_lights_require_receipt_before_cycle_and_same_owner(tmp_path):
    runner, _, clock = account(tmp_path)
    runner._local_paper_lights = True
    runner._swing_targets = lambda *_: {}
    runner.risk_filter = risk = DelayedLights(runner.settings)
    now = clock.now
    runner.run_cycle()
    try:
        assert risk.entered.wait(3)
        clock.now = now + timedelta(minutes=2)
    finally:
        risk.release.set()
    risk.workers[0].join(3)
    assert not risk.workers[0].is_alive()
    clock.now = now + timedelta(minutes=1)
    assert not runner.run_cycle()["llm"]["lights"]
    assert len(risk.calls) == 1
    clock.now = now + timedelta(minutes=2)
    published = runner.run_cycle()
    assert published["llm"]["lights"]["AAPL"]["light"] == "red"
    clock.now = now + timedelta(minutes=1)
    rolled_back = runner.run_cycle()
    assert not rolled_back["llm"]["lights"] and not rolled_back["llm"]["fresh"]
    assert len(risk.calls) == 1


def test_filter_replaced_during_request_does_not_inherit_old_result(tmp_path):
    runner, _, clock = account(tmp_path)
    replacement = runner.risk_filter
    runner._local_paper_lights = True
    runner._swing_targets = lambda *_: {}
    runner.risk_filter = risk = DelayedLights(runner.settings)
    runner.run_cycle()
    try:
        assert risk.entered.wait(3)
        runner.risk_filter = replacement
    finally:
        risk.release.set()
    risk.workers[0].join(3)
    clock.now += timedelta(minutes=1)
    status = runner.run_cycle()
    assert runner.risk_filter is replacement and not status["llm"].get("lights")
    assert not runner._last_error


def test_failure_before_publish_does_not_replace_last_valid_result(tmp_path):
    class Failure(DelayedLights):
        def refresh(self, symbols, now):
            super().refresh(symbols, now)
            raise ValueError("人工错误")

    runner, _, clock = account(tmp_path)
    runner._swing_targets = lambda *_: {}
    runner._local_paper_lights = True
    risk = runner.risk_filter = Failure(runner.settings)
    risk.release.set()
    runner.run_cycle()
    assert risk.entered.wait(3)
    risk.workers[0].join(3)
    clock.now += timedelta(seconds=10)
    assert not runner.run_cycle()["llm"]["lights"]
    assert len(risk.calls) == 1
    assert runner.risk_filter is risk and not runner._last_error


def test_one_shot_still_completes_its_own_refresh(tmp_path):
    runner, _, _ = account(tmp_path)
    runner._swing_targets = lambda *_: {}
    risk = runner.risk_filter = DelayedLights(runner.settings)
    risk.release.set()
    status = runner.run_cycle()
    assert risk.workers == [threading.current_thread()]
    assert status["llm"]["lights"]["AAPL"]["light"] == "red"


def test_missing_all_quotes_does_not_manufacture_an_order(tmp_path):
    runner, broker, _ = account(tmp_path)
    runner._swing_targets = lambda *_: {"MSFT": .3, "AAPL": .5}
    runner.market.quotes = lambda *_: {}
    signals = runner.run_cycle()["signals"]
    assert "已持仓" in signals["SHY"]["reason"]
    for name in ("SHY", "AAPL", "MSFT"):
        assert "该标的缺少有效报价" in signals[name]["reason"]
        assert not signals[name].get("action") and not signals[name].get("score")
    assert runner._last_risk_reject["symbol"] == "AAPL" and not runner._last_error
    assert not _state(tmp_path) and not broker.fills() and not broker.open_orders()


@pytest.mark.parametrize("why", ["daily", "quote"])
def test_rebalanced_month_requires_evidence_for_scores(tmp_path, why):
    runner, broker, clock = account(tmp_path)
    runner._swing_targets = lambda *_: {"SHY": 1.}
    runner.run_cycle()
    month = _state(tmp_path)
    assert month["last_rebalance_ym"]
    if why == "daily":
        runner._swing_targets = lambda *_: {}
    else:
        runner.market.quotes = lambda symbols: {}
    clock.now += timedelta(minutes=1)
    status = runner.run_cycle()
    assert "SHY" in status["signals"]
    assert not any("score" in item for item in status["signals"].values())
    assert _state(tmp_path) == month and not broker.open_orders() and not broker.fills()


@pytest.mark.parametrize("url,once,expected", [
    ("", False, True),
    ("http://127.0.0.1:11434/v1/chat/completions", False, True),
    ("http://localhost:11434/v1/chat/completions", False, True),
    ("http://[::1]:11434/v1/chat/completions", False, True),
    ("https://localhost.example.invalid/", False, False),
    ("https://example.invalid/localhost", False, False),
    ("", True, False),
])
def test_only_continuous_local_refresh_runs_independently(tmp_path, monkeypatch, url, once, expected):
    from quant_system import runtime_config
    from quant_system.broker import schwab_client
    from quant_system.engine import runner as module
    from quant_system.llm import provider_gateway

    cfg = runtime_config.UserRuntimeConfig(venue="schwab", strategy_mode=NEW, llm_provider="ollama", llm_base_url=url)
    monkeypatch.setattr(runtime_config, "load_runtime_config", lambda: cfg)
    monkeypatch.setattr(module, "PAPER_LEDGER_PATH", tmp_path / "paper.json")
    monkeypatch.setattr(module, "LOGS_DIR", tmp_path / "logs")
    monkeypatch.setattr(module, "KILL_SWITCH_PATH", tmp_path / "kill")
    monkeypatch.setattr(module, "resolve_runner_lock_path", lambda *a, **kw: tmp_path / "run.lock")
    monkeypatch.setattr(schwab_client, "SchwabClient", object)
    monkeypatch.setattr(provider_gateway, "UnifiedLLMClient", lambda *a, **kw: object())
    states = []

    def capture(runner, **kwargs):
        states.append(getattr(runner, "_local_paper_lights", False))
        raise KeyboardInterrupt

    monkeypatch.setattr(module.TradingRunner, "run_cycle", capture)
    assert module.run(mode="paper", venue="schwab", once=once) == 0
    assert states == [expected]
