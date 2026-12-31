"""第二轮加固（2026-11-22）的回归测试。"""

from __future__ import annotations

import ast
import json
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.broker.base import BrokerError, Position
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.schwab_client import SchwabClient
from quant_system.calendar import ET, next_session_info
from quant_system.dashboard.server import create_server
from quant_system.engine import paper_validation
from quant_system.engine.journal import Journal
from quant_system.engine.paper_validation import paper_progress, validate_paper
from quant_system.llm.news import fetch_recent_headlines

ROOT = Path(__file__).resolve().parents[2]


# 永久防止"同名方法被后者悄悄覆盖"（上一轮 daily_bars 重复定义就是这样漏掉的）
def test_no_duplicate_definitions_anywhere():
    problems = []
    for path in (ROOT / "quant_system").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        top = [n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for name in {n for n in top if top.count(n) > 1}:
            problems.append(f"{path.name}: 重复的顶层函数 {name}")
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            names = []
            for fn in cls.body:
                if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    decorated = any(
                        isinstance(d, ast.Attribute) and d.attr in {"setter", "getter", "deleter"} for d in fn.decorator_list
                    ) or any(isinstance(d, ast.Name) and d.id == "overload" for d in fn.decorator_list)
                    if not decorated:
                        names.append(fn.name)
            for name in {n for n in names if names.count(n) > 1}:
                problems.append(f"{path.name}: 类 {cls.name} 重复的方法 {name}")
    assert not problems, problems


class _Resp:
    def __init__(self, code=200, payload=None, headers=None):
        self.status_code, self._p, self.headers = code, payload, headers or {}

    def json(self):
        return self._p


def _candles(n=3):
    return {"candles": [
        {"datetime": 1_700_000_000_000 + i * 86_400_000, "open": 1, "high": 2, "low": 1, "close": 1.5 + i, "volume": 10}
        for i in range(n)
    ]}


def test_daily_bars_both_call_styles():
    seen = []

    class _C:
        def get_price_history_every_day(self, sym, **kw):
            seen.append(kw)
            return _Resp(200, _candles())

    cli = SchwabClient(client_factory=lambda: _C(), clock=lambda: datetime(2026, 11, 20, tzinfo=timezone.utc))
    start, end = datetime(2026, 1, 1, tzinfo=timezone.utc), datetime(2026, 2, 1, tzinfo=timezone.utc)
    assert len(cli.daily_bars("SPY", start, end)) == 3
    assert seen[-1]["start_datetime"] == start and seen[-1]["end_datetime"] == end
    assert len(cli.daily_bars("SPY", days=30)) == 3
    assert seen[-1]["end_datetime"] == datetime(2026, 11, 20, tzinfo=timezone.utc)
    assert seen[-1]["end_datetime"] - seen[-1]["start_datetime"] == timedelta(days=30)


def test_retry_only_on_idempotent_network_errors():
    sleeps = []

    class _Flaky:
        def __init__(self, fail_times, exc=None):
            self.n = 0
            self.fail_times = fail_times
            self.exc = exc or ConnectionError("x")

        def get_quotes(self, syms):
            self.n += 1
            if self.n <= self.fail_times:
                raise self.exc
            return _Resp(200, {"SPY": {"quote": {"bidPrice": 1, "askPrice": 1.01, "lastPrice": 1,
                                               "quoteTime": 1700000000000}}})

        def place_order(self, *_a):
            self.n += 1
            raise ConnectionError("x")

        def cancel_order(self, *_a):
            self.n += 1
            raise ConnectionError("x")

    flaky = _Flaky(1)
    cli = SchwabClient(client_factory=lambda: flaky, sleep_fn=sleeps.append)
    assert "SPY" in cli.quotes(["SPY"])
    assert flaky.n == 2 and sleeps == [0.5]

    # 鉴权/限流/拒绝不重试
    for code in (401, 403, 429, 400):
        class _Bad:
            n = 0

            def get_quotes(self, syms, _c=code):
                _Bad.n += 1
                return _Resp(_c, {})

        with pytest.raises(BrokerError):
            SchwabClient(client_factory=lambda: _Bad(), sleep_fn=sleeps.append).quotes(["SPY"])
        assert _Bad.n == 1

    # 一直失败：最多 3 次
    always = _Flaky(99)
    with pytest.raises(BrokerError):
        SchwabClient(client_factory=lambda: always, sleep_fn=lambda _s: None).quotes(["SPY"])
    assert always.n == 3

    # 下单、撤单绝不重试
    po = _Flaky(0)
    with pytest.raises(BrokerError):
        SchwabClient(client_factory=lambda: po, sleep_fn=lambda _s: None).place_limit("h", "SPY", "BUY", 1.0, 10.0)
    assert po.n == 1
    po2 = _Flaky(0)
    with pytest.raises(BrokerError):
        SchwabClient(client_factory=lambda: po2, sleep_fn=lambda _s: None).cancel("h", "1")
    assert po2.n == 1


class _FakeSchwab:
    def __init__(self):
        self.positions: dict[str, Position] = {}
        self.orders: list = []
        self.status = ("WORKING", 0.0)

    def account_snapshot(self, acct_hash=None):
        return "H", 100.0, dict(self.positions)

    def open_orders(self, acct_hash, now=None):
        return list(self.orders)

    def get_order_status(self, acct_hash, oid):
        return self.status

    def place_limit(self, acct_hash, sym, side, qty, px):
        return "OID1"


def test_live_broker_filled_but_snapshot_lagging_does_not_lock(tmp_path):
    now = [datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)]
    fake = _FakeSchwab()
    broker = LiveBroker(fake, tmp_path / "live.json", clock=lambda: now[0])
    broker.sync()  # 初始化账本
    fake.status = ("FILLED", 0.1)  # 券商已确认成交，但持仓快照还没更新
    broker.submit_limit("SPY", "BUY", 0.1, 100.0)
    assert not broker.is_blocked()
    now[0] += timedelta(seconds=20)
    broker.sync()
    assert not broker.is_blocked()  # 仍在宽限期内，继续等待
    fake.positions = {"SPY": Position("SPY", 0.1, 100.0, 10.0)}  # 快照追上
    now[0] += timedelta(seconds=5)
    broker.sync()
    assert not broker.is_blocked()
    assert broker._ledger["positions"] == {"SPY": 0.1}  # noqa: SLF001
    assert not broker._ledger["pending_orders"]  # noqa: SLF001


def test_rebalance_not_marked_while_buy_open_and_retries_after_autocancel(tmp_path):
    from tests.quant_system.test_dual_speed_runner import _at, _Clock, _Feed, _runner, _state

    clock = _Clock(_at(2026, 11, 19))
    feed = _Feed(clock)
    runner, broker = _runner(tmp_path, "core_index", clock, feed)
    runner.run_cycle()
    assert {o.symbol for o in broker.open_orders()} == {"SPY", "QQQ"}
    feed.prices = {"SPY": 105.0, "QQQ": 105.0}  # 价格跳升，限价单成交不了
    clock.now = _at(2026, 11, 19, 10, 31)
    runner.run_cycle()
    assert broker.open_orders() and not broker.positions() and not _state(tmp_path)
    clock.now = _at(2026, 11, 19, 10, 32)
    runner.run_cycle()  # 旧单已自动撤销 → 重新提交
    assert {o.symbol for o in broker.open_orders()} == {"SPY", "QQQ"}
    assert not _state(tmp_path)
    clock.now = _at(2026, 11, 19, 10, 33)
    runner.run_cycle()
    assert set(broker.positions()) == {"SPY", "QQQ"}
    clock.now = _at(2026, 11, 19, 10, 34)
    runner.run_cycle()
    assert _state(tmp_path)["last_rebalance_ym"] == "2026-11"


def test_news_uses_etf_query_and_filters_option_spam():
    urls = []
    rss = """<rss><channel>
      <item><title>SPY Nov 2026 670.000 put (SPY261123P00670000) stock price</title></item>
      <item><title>Option 650 call quote</title></item>
      <item><title>Stocks rally as S&amp;P 500 hits record</title></item>
    </channel></rss>""".encode()

    def fetcher(url, timeout):
        urls.append(url)
        return rss

    for sym in ("SPY", "QQQ"):
        items, err = fetch_recent_headlines(sym, fetcher=fetcher)
        assert err is None
        assert [i["title"] for i in items] == ["Stocks rally as S&P 500 hits record"]
    q_spy = urllib.parse.parse_qs(urllib.parse.urlparse(urls[0]).query)["q"][0]
    q_qqq = urllib.parse.parse_qs(urllib.parse.urlparse(urls[1]).query)["q"][0]
    assert "ETF" in q_spy and "S&P 500" in q_spy and "stock when" not in q_spy
    assert "Nasdaq 100" in q_qqq
    fetch_recent_headlines("AAPL", fetcher=fetcher)
    assert "AAPL stock" in urllib.parse.parse_qs(urllib.parse.urlparse(urls[2]).query)["q"][0]


def test_trading_day_needs_loop_and_progress_is_read_only(tmp_path, monkeypatch):
    from quant_system.broker.paper_broker import PaperBroker

    val_path = tmp_path / "val.json"
    monkeypatch.setattr(paper_validation, "PAPER_VALIDATION_PATH", val_path)
    logs = tmp_path / "logs"
    journal = Journal(logs)
    ledger = tmp_path / "ledger.json"
    broker = PaperBroker(ledger, paper_scope=paper_validation.paper_scope("schwab", "core_index"))
    data = {"mode": "paper", **broker.paper_scope()}
    for offset in range(9):
        journal.record("heartbeat", data, now=datetime(2024, 1, 2, 10, 0, tzinfo=ET) + timedelta(days=offset))
    assert paper_progress(logs_dir=logs, ledger_path=tmp_path / "none.json")["calendar_days"] == 0
    prog = paper_progress(logs_dir=logs, ledger_path=ledger)
    assert prog["calendar_days"] == 9 and prog["trading_days"] == 0 and prog["ready"] is False
    assert not val_path.exists()  # 只读：不写验收文件
    res = validate_paper(logs_dir=logs, ledger_path=tmp_path / "none.json", output_path=val_path)
    assert res["pass"] is False and val_path.exists()
    for offset in range(9):
        journal.record("loop", data, now=datetime(2024, 1, 2, 10, 0, tzinfo=ET) + timedelta(days=offset))
    assert paper_progress(logs_dir=logs, ledger_path=ledger)["trading_days"] >= 5


def test_next_session_info_detects_thanksgiving_week():
    info = next_session_info(datetime(2026, 11, 22, 12, 0, tzinfo=ET))
    assert info["session_open"] is False
    assert info["current_or_next_open_et"] == "2026-11-23 09:30"
    assert info["current_or_next_open_bj"] == "2026-11-23 22:30"
    assert any("2026-11-26" in a and "休市" in a for a in info["upcoming_alerts"])
    assert any("2026-11-27" in a and "半日市" in a for a in info["upcoming_alerts"])
    open_info = next_session_info(datetime(2026, 11, 23, 10, 0, tzinfo=ET))
    assert open_info["session_open"] is True


def test_dashboard_status_has_progress_and_system(tmp_path):
    srv = create_server(
        "127.0.0.1", 0,
        status_path=tmp_path / "s.json", paper_ledger_path=tmp_path / "p.json",
        live_ledger_path=tmp_path / "l.json", validation_path=tmp_path / "v.json",
        kill_switch_path=tmp_path / "K", logs_dir=tmp_path / "logs",
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        html = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert "sysBar" in html and srv.csrf_token in html
        data = json.loads(urllib.request.urlopen(base + "/api/status").read().decode("utf-8"))
        assert data["paper_progress"]["min_calendar_days"] == 90
        assert data["paper_progress"]["min_trading_days"] == 60
        assert {"schwab_ready", "deepseek_configured", "session_info"} <= set(data["system"])
    finally:
        srv.shutdown()
        srv.server_close()
