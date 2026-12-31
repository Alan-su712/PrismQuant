"""主循环、Dashboard 安全校验、日历、7 天模拟验收、回测、guard 回归与静态安全检查。"""

from __future__ import annotations

import ast
import json
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.__main__ import check_live_gate
from quant_system.backtest.runner import run_backtest
from quant_system.broker.base import Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.calendar import ET, is_early_close_day, is_regular_session, is_trading_day
from quant_system.config import Settings
from quant_system.dashboard.server import create_server
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.paper_validation import validate_paper
from quant_system.engine.runner import TradingRunner, disable_kill_switch, enable_kill_switch
from quant_system.llm.deepseek_client import DeepSeekClient
from quant_system.llm.risk_filter import LLMRiskFilter

ROOT = Path(__file__).resolve().parents[2]


def test_calendar_holidays_and_halfdays():
    assert is_trading_day(date(2026, 12, 25)) is False  # 圣诞节
    assert is_trading_day(date(2026, 4, 3)) is False    # 2026 耶稣受难日
    assert is_trading_day(date(2026, 6, 19)) is False   # 六月节
    thanksgiving_fri = date(2026, 11, 27)               # 2026-11-26 为感恩节，次日半日市
    assert is_early_close_day(thanksgiving_fri) is True
    assert is_regular_session(datetime(2026, 11, 27, 12, 59, tzinfo=ET)) is True
    assert is_regular_session(datetime(2026, 11, 27, 13, 0, tzinfo=ET)) is False


def test_runner_kill_switch_llm_cannot_block_sell_and_safe_pause(tmp_path: Path):
    syms = ("SPY",)
    cfg = Settings(universe=syms, llm_cost_cap_usd=10.0)
    now = datetime(2026, 11, 19, 15, 56, tzinfo=ET)  # 触发 15:55 强平测试

    # 构造足够长度的历史柱
    bars = [
        Bar("SPY", (now - timedelta(minutes=30 - i)).astimezone(timezone.utc), 100.0, 100.2, 99.8, 100.0, 1000.0)
        for i in range(30)
    ]

    class _FakeFeed:
        def quotes(self, _syms):
            return {"SPY": Quote("SPY", 100.0, 100.02, 100.01, now)}

        def minute_bars(self, _sym, _s, _e):
            return bars

    broker = PaperBroker(tmp_path / "paper.json", initial_capital=50.0, clock=lambda: now)
    # 预先放入多头持仓
    broker._ledger["positions"]["SPY"] = {"quantity": 0.5, "avg_price": 99.0}  # noqa: SLF001
    broker._save()  # noqa: SLF001

    # LLM 返回红灯，但平仓卖出必须照常执行！
    rf = LLMRiskFilter(
        DeepSeekClient(
            usage_path=tmp_path / "u.json",
            lock_path=tmp_path / "u.lock",
            key_provider=lambda: "sk-x",
            http_post=lambda *_a: {"choices": [{"message": {"content": '{"assessments":{"SPY":{"light":"red","reason":"利空"}}}'}}]},
        ),
        headline_fetcher=lambda _s: ([], None),
        settings=cfg,
    )
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_FakeFeed(),
        risk_filter=rf,
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        clock=lambda: now,
    )
    status = runner.run_cycle()
    assert len(broker.open_orders()) == 1
    assert broker.open_orders()[0].side == "SELL"
    assert status["kill_switch"] is False

    # KILL_SWITCH 激活时，后续新的买单信号必须被拦截
    enable_kill_switch("test", path=tmp_path / "KILL_SWITCH")
    assert runner.run_cycle()["kill_switch"] is True
    disable_kill_switch(path=tmp_path / "KILL_SWITCH")

    # 连续 5 次异常触发 safe_paused，随后正常周期自动恢复
    class _BrokenFeed:
        def quotes(self, _syms):
            raise RuntimeError("boom")

    runner.market = _BrokenFeed()
    for _ in range(5):
        runner.run_cycle()
    assert runner.safe_paused is True
    runner.market = _FakeFeed()
    runner.run_cycle()
    assert runner.safe_paused is False


def test_dashboard_origin_port_and_csrf_protection(tmp_path: Path):
    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        html = urllib.request.urlopen(base + "/").read().decode("utf-8")
        assert srv.csrf_token in html
        status_data = json.loads(urllib.request.urlopen(base + "/api/status").read().decode("utf-8"))
        assert status_data["kill_switch"] is False

        # 缺少或错端口 Origin 必须返回 403
        for bad_origin, token in [
            (None, srv.csrf_token),
            ("http://127.0.0.1:9999", srv.csrf_token),
            (base, "wrong-token"),
        ]:
            headers = {"X-AIQ-Token": token}
            if bad_origin:
                headers["Origin"] = bad_origin
            req = urllib.request.Request(base + "/api/kill", data=b"{}", headers=headers, method="POST")
            with pytest.raises(urllib.error.HTTPError) as err:
                urllib.request.urlopen(req)
            assert err.value.code == 403

        # 正确同端口 Origin + CSRF token 允许操作
        req_ok = urllib.request.Request(
            base + "/api/kill",
            data=b"{}",
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token},
            method="POST",
        )
        assert json.loads(urllib.request.urlopen(req_ok).read().decode("utf-8"))["kill_switch"] is True
        assert (tmp_path / "KILL_SWITCH").exists()
    finally:
        srv.shutdown()
        srv.server_close()


def test_dashboard_radar_h19_options_and_refresh_csrf(tmp_path: Path):
    radar_path = tmp_path / "risk_radar.json"
    h19_path = tmp_path / "h19_watchlist.json"
    opt_dir = tmp_path / "options_snapshots"
    radar_path.write_text(json.dumps({"read_only": True, "venue": "schwab", "market_track": "us_equity",
                                     "account": {"liquidation_value_usd": 10000.0}}), encoding="utf-8")
    h19_path.write_text(json.dumps({"source": "live_schwab_sec", "holdings": [{"rank": 1, "symbol": "AAPL"}]}), encoding="utf-8")

    called = {"n": 0}

    def _fake_refresh():
        called["n"] += 1
        data = {"read_only": True, "venue": "schwab", "market_track": "us_equity",
                "account": {"liquidation_value_usd": 10123.45}}
        radar_path.write_text(json.dumps(data), encoding="utf-8")
        return data

    srv = create_server(
        "127.0.0.1",
        0,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper.json",
        live_ledger_path=tmp_path / "live.json",
        validation_path=tmp_path / "val.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        logs_dir=tmp_path / "logs",
        risk_radar_path=radar_path,
        h19_watchlist_path=h19_path,
        options_snapshots_dir=opt_dir,
        radar_refresher=_fake_refresh,
    )
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{srv.server_port}"
    try:
        st = json.loads(urllib.request.urlopen(base + "/api/status").read().decode("utf-8"))
        assert st["risk_radar"]["account"]["liquidation_value_usd"] == 10000.0
        assert st["h19_watchlist"]["holdings"][0]["symbol"] == "AAPL"
        assert st["options_snapshots"] is None

        # /api/refresh-radar 同样受 Origin + CSRF 保护
        req_bad = urllib.request.Request(
            base + "/api/refresh-radar", data=b"{}", headers={"Origin": base, "X-AIQ-Token": "bad"}, method="POST"
        )
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(req_bad)
        assert err.value.code == 403
        assert called["n"] == 0

        req_ok = urllib.request.Request(
            base + "/api/refresh-radar",
            data=b"{}",
            headers={"Origin": base, "X-AIQ-Token": srv.csrf_token},
            method="POST",
        )
        resp = json.loads(urllib.request.urlopen(req_ok).read().decode("utf-8"))
        assert resp["ok"] is True
        assert resp["risk_radar"]["account"]["liquidation_value_usd"] == 10123.45
        assert called["n"] == 1

        # 回归测试：HTTP/1.1 POST 带请求体 '{}' 后立刻紧跟 GET /api/status 不得出现残留字节导致 400 HTML
        import http.client

        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        try:
            conn.request(
                "POST",
                "/api/refresh-radar",
                body=b"{}",
                headers={"Origin": base, "X-AIQ-Token": srv.csrf_token, "Content-Type": "application/json"},
            )
            r1 = conn.getresponse()
            assert r1.status == 200
            assert json.loads(r1.read().decode("utf-8"))["ok"] is True
            conn.request("GET", "/api/status")
            r2 = conn.getresponse()
            assert r2.status == 200
            assert "application/json" in (r2.getheader("Content-Type") or "")
            assert json.loads(r2.read().decode("utf-8"))["risk_radar"]["account"]["liquidation_value_usd"] == 10123.45
        finally:
            conn.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_validate_paper_and_live_gate(tmp_path: Path, monkeypatch):
    from quant_system.engine.paper_validation import paper_scope

    logs_dir = tmp_path / "logs"
    ledger_path = tmp_path / "paper.json"
    val_path = tmp_path / "paper_validation.json"
    journal = Journal(logs_dir)

    monkeypatch.setattr("quant_system.engine.paper_validation.LOGS_DIR", logs_dir)
    monkeypatch.setattr("quant_system.engine.paper_validation.PAPER_LEDGER_PATH", ledger_path)
    # 使用已过去的合成日期，避免验收依赖运行当天。
    start = datetime(2024, 1, 2, 10, 0, tzinfo=ET)
    pb = PaperBroker(ledger_path, initial_capital=100.0, paper_scope=paper_scope("schwab", "core_index"))
    for offset in range(9):
        dt = start + timedelta(days=offset)
        journal.record("loop", {"mode": "paper", **pb.paper_scope()}, now=dt)

    pb._ledger["fills"] = [{"symbol": "SPY", "side": "BUY", "quantity": 0.1, "price": 500.0,
                            "notional": 50.0, "timestamp": start.isoformat()}]  # noqa: SLF001
    pb._ledger["cash"] = 50.0  # noqa: SLF001
    pb._ledger["positions"] = {"SPY": {"quantity": 0.1, "avg_price": 500.0}}  # noqa: SLF001
    pb._save()  # noqa: SLF001

    # 默认 3 个月（90 日历天 / 60 交易日）门槛下，9 天必须判为未达标
    res_default = validate_paper(logs_dir=logs_dir, ledger_path=ledger_path, output_path=val_path)
    assert res_default["pass"] is False and res_default["calendar_days"] == 9

    # 补足至 95 个日历日（含 >=60 个交易日）后满足默认 3 个月验收门槛
    for offset in range(9, 95):
        dt = start + timedelta(days=offset)
        journal.record("loop", {"mode": "paper", **pb.paper_scope()}, now=dt)

    res = validate_paper(logs_dir=logs_dir, ledger_path=ledger_path, output_path=val_path)
    assert res["pass"] is True and res["calendar_days"] == 95 and res["trading_days"] >= 60

    # 校验通过但非 TTY / 确认句不对时拒绝实盘
    ok, _msg = check_live_gate(validation_path=val_path, isatty_fn=lambda: False)
    assert ok is False
    ok2, _msg2 = check_live_gate(validation_path=val_path, isatty_fn=lambda: True, read_line_fn=lambda _p: "随便")
    assert ok2 is False
    ok3, _msg3 = check_live_gate(validation_path=val_path, isatty_fn=lambda: True, read_line_fn=lambda _p: "我确认使用真实资金交易")
    assert ok3 is True

    # 篡改现金导致复算失败
    pb._ledger["cash"] = 10.0  # noqa: SLF001
    pb._save()  # noqa: SLF001
    res_bad = validate_paper(logs_dir=logs_dir, ledger_path=ledger_path, output_path=val_path)
    assert res_bad["pass"] is False


def test_backtest_synthetic_and_insufficient_skip(tmp_path: Path):
    # 空目录跳过
    empty_res = run_backtest(minute_dir=tmp_path / "empty", output_path=tmp_path / "out_empty.json")
    assert empty_res["status"] == "skipped_insufficient_data"

    # 构造 120 根合成历史 1 分钟 CSV 完整运行回测
    m_dir = tmp_path / "minute"
    m_dir.mkdir()
    start = datetime(2024, 6, 3, 9, 30, tzinfo=ET)
    rows = ["time,open,high,low,close,volume"]
    price = 100.0
    for i in range(120):
        t = start + timedelta(minutes=i)
        delta = -0.05 if i < 25 else 0.08
        price = round(price + delta, 2)
        rows.append(f"{t.isoformat()},{price-0.02},{price+0.05},{price-0.05},{price},2000")
    (m_dir / "spy.csv").write_text("\n".join(rows), encoding="utf-8")

    res = run_backtest(
        minute_dir=m_dir,
        settings=Settings(universe=("SPY",)),
        output_path=tmp_path / "out_ok.json",
    )
    assert res["status"] == "completed"
    assert "spy_buy_hold_return_pct" in res


def test_guard_failed_check_is_not_cached(tmp_path: Path):
    from quant_system.data.pit_guard import OutOfRange, ensure_csv_dates

    bad_csv = tmp_path / "after_2024.csv"
    bad_csv.write_text("date,val\n2025-01-05,1\n", encoding="utf-8")
    with pytest.raises(OutOfRange):
        ensure_csv_dates(bad_csv, ("date",))
    # 修复：第二次调用相同文件仍然必须抛出 OutOfRange，不能被错误缓存绕过
    with pytest.raises(OutOfRange):
        ensure_csv_dates(bad_csv, ("date",))


def test_static_no_place_order_outside_broker_modules():
    allowed = {"live_broker.py", "schwab_client.py"}
    # Terminal HTTP routes / facade are allowed to delegate order actions to the TradingTerminalService only:
    # routes -> `svc.<method>()`, service -> `self.<method>()`. Broker client objects are never touched directly.
    facade_rel_paths = {
        "quant_system/dashboard/routes_trading_terminal.py",
        "quant_system/trading_terminal/service.py",
    }
    facade_receivers = {"svc", "self", "service"}
    for path in (ROOT / "quant_system").rglob("*.py"):
        if path.name in allowed:
            continue
        rel_posix = path.relative_to(ROOT).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                attr = node.func.attr
                if attr not in {"place_order", "cancel_order"}:
                    continue
                recv = node.func.value
                delegated = (
                    rel_posix in facade_rel_paths
                    and isinstance(recv, ast.Name)
                    and recv.id in facade_receivers
                )
                assert delegated, f"{path} 不得直接调用 {attr}（只能经 TradingTerminalService 门面委托）"
