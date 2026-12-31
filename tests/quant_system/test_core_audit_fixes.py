"""Core, Broker, Risk Gate & Runner 深度审计修复（C-1..C-5, H-1..H-4）回归测试套件。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from quant_system.broker import schwab_oauth
from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.paper_broker import PaperBroker
from quant_system.broker.schwab_client import RateLimiter, SchwabClient
from quant_system.calendar import ET
from quant_system.config import settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.engine import paper_validation, runner as runner_mod
from quant_system.engine.journal import Journal
from quant_system.engine.paper_validation import paper_progress, validate_paper
from quant_system.engine.runner import TradingRunner, run
from quant_system.risk.gate import Approved, OrderIntent, RiskState, check_order
from quant_system.secrets_store import (
    delete_secret,
    get_secret,
    get_secret_masked,
    mask_secret,
    set_secret,
)


class _FastLimiter(RateLimiter):
    def acquire(self) -> None:
        return


class _GreenFilter:
    def __init__(self, lights: dict[str, str] | None = None, fresh: bool = True) -> None:
        self.lights = lights or {}
        self.fresh = fresh

    def needs_refresh(self, _now) -> bool:
        return False

    def refresh(self, _universe, _now):
        return {}

    def is_fresh(self, _now) -> bool:
        return self.fresh

    def light_for(self, sym: str, _now) -> str:
        return self.lights.get(sym, "green")

    def snapshot(self, _now) -> dict:
        return {"fresh": self.fresh, "lights": dict(self.lights)}


def _et(y: int, m: int, d: int, h: int = 10, mi: int = 30, s: int = 0) -> datetime:
    return datetime(y, m, d, h, mi, s, tzinfo=ET)


def test_c1_paper_validation_margin_interest_fees_and_mtime_cache(tmp_path: Path) -> None:
    logs_dir = tmp_path / "logs"
    ledger_path = tmp_path / "paper_ledger.json"
    val_path = tmp_path / "paper_validation.json"
    journal = Journal(logs_dir)

    now = _et(2024, 8, 1, 11, 0)
    clock = {"now": now}
    pb = PaperBroker(
        ledger_path,
        paper_scope=paper_validation.paper_scope("schwab", "core_index"),
        initial_capital=10_000.0,
        clock=lambda: clock["now"],
        max_gross_leverage=1.35,
        margin_rate_annual=0.065,
        fee_bps=5.0,
    )
    for offset in range(95):
        dt = _et(2024, 8, 1, 10, 0) + timedelta(days=offset)
        journal.record("loop", {"mode": "paper", **pb.paper_scope()}, now=dt)
    pb.submit_limit("NVDA", "BUY", 70.0, 100.0)
    pb.submit_limit("AMD", "BUY", 64.0, 100.0)
    q_fill = {
        "NVDA": Quote("NVDA", 99.98, 100.0, 100.0, now),
        "AMD": Quote("AMD", 99.98, 100.0, 100.0, now),
    }
    pb.sync(q_fill)
    assert pb.fees_paid() > 0.0

    # 次一交易日计提模拟融资日息
    clock["now"] = _et(2024, 8, 2, 10, 30)
    pb.sync(q_fill)
    assert pb.margin_interest_paid() > 0.0

    paper_validation._PROGRESS_CACHE.clear()  # noqa: SLF001
    p1 = paper_progress(logs_dir=logs_dir, ledger_path=ledger_path)
    assert p1["ready"] is True, p1["reasons"]
    assert len(paper_validation._PROGRESS_CACHE) == 1  # noqa: SLF001

    # 验证浅拷贝隔离与 O(1) 缓存命中：外部篡改返回字典不得污染缓存
    p1["reasons"].append("mutated_by_caller")
    p2 = paper_progress(logs_dir=logs_dir, ledger_path=ledger_path)
    assert p2["ready"] is True and p2["reasons"] == []

    val_res = validate_paper(logs_dir=logs_dir, ledger_path=ledger_path, output_path=val_path)
    assert val_res["pass"] is True
    assert json.loads(val_path.read_text(encoding="utf-8"))["pass"] is True


def test_secrets_store_masking_delete_and_corrupt_oauth_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "secrets.dpapi"
    plain_secret = "sk-deepseek-super-secret-9876"

    assert mask_secret("") == ""
    assert mask_secret("abc") == "****"
    assert mask_secret(plain_secret) == "****9876"
    assert plain_secret not in mask_secret(plain_secret)

    # 未配置态
    none_info = get_secret_masked("deepseek_api_key", env_var="TEST_AIQ_DS_KEY", path=store)
    assert none_info == {"configured": False, "masked": "", "source": "none"}

    # 环境变量回退态（绝不泄露明文）
    monkeypatch.setenv("TEST_AIQ_DS_KEY", "env-token-value-4321")
    env_info = get_secret_masked("deepseek_api_key", env_var="TEST_AIQ_DS_KEY", path=store)
    assert env_info == {"configured": True, "masked": "****4321", "source": "env"}
    assert "env-token-value" not in json.dumps(env_info)

    # DPAPI 加密态优先于环境变量，且绝不暴露明文
    set_secret("deepseek_api_key", plain_secret, path=store)
    assert get_secret("deepseek_api_key", path=store) == plain_secret
    dpapi_info = get_secret_masked("deepseek_api_key", env_var="TEST_AIQ_DS_KEY", path=store)
    assert dpapi_info == {"configured": True, "masked": "****9876", "source": "dpapi"}
    assert plain_secret not in json.dumps(dpapi_info)

    # 删除密钥并验证锁与幂等性
    assert delete_secret("deepseek_api_key", path=store) is True
    assert delete_secret("deepseek_api_key", path=store) is False
    after_del = get_secret_masked("deepseek_api_key", env_var="TEST_AIQ_DS_KEY", path=store)
    assert after_del["source"] == "env"

    # 损坏的 schwab_oauth 存储不得令 has_app_credentials 抛异常崩溃
    corrupt_oauth = tmp_path / "corrupt-oauth.dpapi"
    corrupt_oauth.write_bytes(b"CORRUPT_HEADER_DATA")
    monkeypatch.setattr(schwab_oauth, "STORE_PATH", corrupt_oauth)
    assert schwab_oauth.has_app_credentials() is False


def test_c2_runner_cancels_gapped_down_sell_and_stale_buy_orders(tmp_path: Path) -> None:
    clock = {"now": _et(2026, 11, 19, 10, 30)}
    prices = {"SPY": 95.0, "QQQ": 100.0}

    class _Feed:
        def quotes(self, syms):
            return {
                s: Quote(s, round(prices[s] - 0.01, 2), round(prices[s] + 0.01, 2), prices[s], clock["now"])
                for s in syms
                if s in prices
            }

        def daily_bars(self, sym, _start, end):
            last_day = end.astimezone(ET).date() - timedelta(days=1)
            return [
                Bar(sym, datetime(last_day.year, last_day.month, last_day.day, 5, tzinfo=timezone.utc) - timedelta(days=299 - i), 100.0, 100.0, 100.0, 100.0, 1000.0)
                for i in range(300)
            ]

    # 设置较大 max_order_age_loops 模拟 LiveBroker / 跨多轮挂单场景，专测 Runner C-2 撤单重报逻辑
    broker = PaperBroker(
        tmp_path / "paper.json",
        initial_capital=1000.0,
        clock=lambda: clock["now"],
        max_order_age_loops=50,
    )
    broker._ledger["positions"] = {"SPY": {"quantity": 5.0, "avg_price": 100.0}}  # noqa: SLF001
    broker._ledger["cash"] = 500.0  # noqa: SLF001
    broker._save()  # noqa: SLF001

    # 挂一笔高高在上的旧限价卖单（95.50）与一笔买单（QQQ @ 98.00）
    stale_sell_id = broker.submit_limit("SPY", "SELL", 5.0, 95.50)
    stale_buy_id = broker.submit_limit("QQQ", "BUY", 2.0, 98.00)
    # 标记本月已调仓，隔离测试止损与超时撤单
    swing_path = tmp_path / "swing.json"
    swing_path.write_text(json.dumps({"last_rebalance_ym": "2026-11"}), encoding="utf-8")

    cfg = settings_for_strategy("core_index", capital_usd=1000.0, mode="paper")
    journal = Journal(tmp_path / "logs")
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_Feed(),
        risk_filter=_GreenFilter(),
        settings=cfg,
        journal=journal,
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        swing_state_path=swing_path,
        clock=lambda: clock["now"],
    )

    # SPY 闪崩跳空至 $88.00（较 $100 跌 12% 触发 8% 硬止损，且旧卖单 $95.50 > bid * 1.003）
    # 同时时间推进 4 分钟（240s > max(180, 60*3)），旧买单超时应被自动撤销
    prices["SPY"] = 88.0
    prices["QQQ"] = 102.0
    clock["now"] = _et(2026, 11, 19, 10, 34)
    runner.run_cycle()

    open_orders = broker.open_orders()
    open_ids = {o.order_id for o in open_orders}
    assert stale_sell_id not in open_ids, "跳空踏空的旧限价卖单必须被立即撤销"
    assert stale_buy_id not in open_ids, "超过 180s 未成交的滞留买单必须被自动撤销"

    # 验证硬止损已在同一轮按最新低位 bid (~$87.99) 重新提交保护性卖单
    sells = [o for o in open_orders if o.symbol == "SPY" and o.side == "SELL"]
    assert len(sells) == 1
    assert sells[0].limit_price <= 88.0
    cancels = [e for e in journal.recent_events(limit=20) if e["event"] == "order_cancel"]
    assert {c["data"]["order_id"] for c in cancels} == {stale_sell_id, stale_buy_id}


def test_c5_fake_data_run_leaves_paper_ledger_path_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sentinel_ledger = tmp_path / "prod_paper_ledger_sentinel.json"
    sentinel_payload = {"sentinel": True, "cash": 12345.67, "positions": {"SPY": {"quantity": 10.0}}}
    sentinel_text = json.dumps(sentinel_payload)
    sentinel_ledger.write_text(sentinel_text, encoding="utf-8")
    mtime_before = sentinel_ledger.stat().st_mtime_ns

    created_ledgers: list[Path] = []
    orig_init = PaperBroker.__init__

    def _spy_init(self, ledger_path=None, *args, **kwargs):
        orig_init(self, ledger_path, *args, **kwargs)
        created_ledgers.append(self.ledger_path)

    monkeypatch.setattr(PaperBroker, "__init__", _spy_init)
    monkeypatch.setattr(runner_mod, "PAPER_LEDGER_PATH", sentinel_ledger)
    monkeypatch.setattr(runner_mod, "_DEFAULT_PAPER_LEDGER_PATH", sentinel_ledger)
    monkeypatch.setattr(runner_mod, "STATUS_PATH", tmp_path / "prod_status.json")
    monkeypatch.setattr(runner_mod, "_DEFAULT_STATUS_PATH", tmp_path / "prod_status.json")

    rc = run("paper", once=True, fake_data=True)
    assert rc == 0
    assert created_ledgers and created_ledgers[0] != sentinel_ledger
    assert sentinel_ledger.read_text(encoding="utf-8") == sentinel_text
    assert sentinel_ledger.stat().st_mtime_ns == mtime_before
    assert not (tmp_path / "prod_status.json").exists()


def test_h2_off_hours_status_preserves_mtm_equity_and_survives_io_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = {"now": _et(2026, 11, 19, 15, 50)}

    class _Feed:
        def quotes(self, syms):
            return {s: Quote(s, 149.99, 150.01, 150.0, clock["now"]) for s in syms}

        def daily_bars(self, sym, _s, _e):
            return []

    broker = PaperBroker(tmp_path / "paper.json", initial_capital=10_000.0, clock=lambda: clock["now"])
    broker._ledger["cash"] = 5_000.0  # noqa: SLF001
    broker._ledger["positions"] = {"SPY": {"quantity": 50.0, "avg_price": 100.0}}  # noqa: SLF001
    broker._save()  # noqa: SLF001

    swing_path = tmp_path / "swing.json"
    swing_path.write_text(json.dumps({"last_rebalance_ym": "2026-11"}), encoding="utf-8")
    cfg = settings_for_strategy("core_index", capital_usd=10_000.0, mode="paper")

    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_Feed(),
        risk_filter=_GreenFilter(),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        swing_state_path=swing_path,
        clock=lambda: clock["now"],
    )

    # 盘中 $150 报价：权益 = $5,000 + 50 * $150 = $12,500（而非成本价 $10,000）
    st_open = runner.run_cycle()
    assert st_open["session_open"] is True
    assert st_open["equity"] == 12_500.0

    # 收盘后休市周期（quotes 为空）：必须保留收盘前 MTM 估值 $12,500，绝不退回成本价 $10,000
    clock["now"] = _et(2026, 11, 19, 18, 0)
    st_closed = runner.run_cycle()
    assert st_closed["session_open"] is False
    assert st_closed["equity"] == 12_500.0
    assert st_closed["positions"]["SPY"]["market_value"] == 7_500.0

    # 状态文件临时写入异常不得崩溃守护进程
    def _io_fail(*_a, **_kw):
        raise PermissionError("simulated disk lock")

    monkeypatch.setattr(runner_mod, "atomic_write_json", _io_fail)
    clock["now"] = _et(2026, 11, 19, 18, 10)
    st_resilient = runner.run_cycle()
    assert st_resilient["equity"] == 12_500.0


def test_h1_swing_intents_delta_topup_cash_decrement_and_missing_light_block(tmp_path: Path) -> None:
    clock = {"now": _et(2026, 11, 19, 10, 30)}

    class _Feed:
        def quotes(self, syms):
            return {s: Quote(s, 99.99, 100.01, 100.0, clock["now"]) for s in syms}

        def daily_bars(self, sym, _s, end):
            last_day = end.astimezone(ET).date() - timedelta(days=1)
            return [
                Bar(sym, datetime(last_day.year, last_day.month, last_day.day, 5, tzinfo=timezone.utc) - timedelta(days=299 - i), 100.0, 100.0, 100.0, 100.0, 1000.0)
                for i in range(300)
            ]

    broker = PaperBroker(tmp_path / "paper.json", initial_capital=1000.0, clock=lambda: clock["now"])
    # 账户已有 SPY 1.5 股（市值 $150 = 15% 权重，远低于 core_index 50% 目标权重），可用现金 $550，总权益 $700
    broker._ledger["cash"] = 550.0  # noqa: SLF001
    broker._ledger["positions"] = {"SPY": {"quantity": 1.5, "avg_price": 100.0}}  # noqa: SLF001
    broker._save()  # noqa: SLF001

    cfg = settings_for_strategy("core_index", capital_usd=1000.0, mode="paper")
    rf = _GreenFilter(lights={"SPY": "green", "QQQ": "missing"})
    runner = TradingRunner(
        mode="paper",
        broker=broker,
        market_client=_Feed(),
        risk_filter=rf,
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KILL",
        swing_state_path=tmp_path / "swing.json",
        clock=lambda: clock["now"],
    )

    # 第 1 轮：QQQ 为 missing 灯必须被拦（本月未完结）；SPY 差额补仓（目标 $350 - 现持 $150 = $200）必须放行！
    runner.run_cycle()
    orders = broker.open_orders()
    assert [o.symbol for o in orders] == ["SPY"]
    spy_notional = orders[0].quantity * orders[0].limit_price
    assert 198.0 <= spy_notional <= 200.5
    assert not (tmp_path / "swing.json").exists()

    # 测试多标的 rem_cash 递减：仅有 $400 现金面对两个各需 $300 的目标时，总意图金额不超过 $400
    quotes = _Feed().quotes(("SPY", "QQQ"))
    _exits, entries, _sigs = runner._swing_intents(  # noqa: SLF001
        clock["now"],
        quotes,
        positions={},
        open_orders=[],
        cash=400.0,
        stopped_out=set(),
        llm_lights={"SPY": "green", "QQQ": "green"},
        llm_fresh=True,
    )
    assert len(entries) == 2
    assert sum(it.desired_notional for _, it in entries) <= 400.0 + 1e-6


def test_c3_c4_live_config_sell_rounding_multi_order_sync_and_order_id_lookup(tmp_path: Path) -> None:
    # C-4: live 模式锁死整股，且小本金模拟盘不再被 8500 下限放大
    live_cfg = settings_for_strategy("alpha_stock_swing", mode="live")
    assert live_cfg.allow_fractional is False and live_cfg.qty_decimals == 0
    small_paper = settings_for_strategy("alpha_stock_swing", capital_usd=500.0, mode="paper")
    assert small_paper.max_order_notional_usd == 425.0

    # C-4: SELL 截断绝不向上四舍五入超卖
    now = _et(2026, 11, 19, 11, 0)
    q_spy = Quote("SPY", 100.0, 100.05, 100.02, now)
    st_frac = RiskState(
        now=now,
        kill_switch_active=False,
        cash=100.0,
        positions={"SPY": Position("SPY", 1.75, 100.0, 175.0)},
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
    )
    dec_sell = check_order(OrderIntent("SPY", "SELL", q_spy), st_frac, live_cfg)
    assert isinstance(dec_sell, Approved) and dec_sell.quantity == 1.0

    # SchwabClient: Location 缺失时回查 30s 内未完成订单获取真实单号；若仍查不到则抛 BrokerError
    class _Resp:
        def __init__(self, status_code: int, payload=None, headers=None):
            self.status_code = status_code
            self._payload = payload
            self.headers = headers or {}

        def json(self):
            return self._payload

    now_utc = datetime(2026, 11, 19, 15, 0, tzinfo=timezone.utc)
    open_rows: list[dict] = []

    class _Raw:
        def place_order(self, _acct, _spec):
            nonlocal now_utc
            now_utc += timedelta(seconds=1)
            return _Resp(201, headers={})

        def get_orders_for_account(self, _acct, **_kw):
            return _Resp(200, list(open_rows))

    cli = SchwabClient(client_factory=lambda: _Raw(), rate_limiter=_FastLimiter(), clock=lambda: now_utc)
    with pytest.raises(BrokerError):
        cli.place_limit("H1", "SPY", "BUY", 2.0, 100.0)

    open_rows.append(
        {
            "orderId": "99887766",
            "status": "WORKING",
            "quantity": 2.0,
            "filledQuantity": 0.0,
            "price": 100.0,
            "enteredTime": now_utc.isoformat(),
            "orderLegCollection": [{"instruction": "BUY", "quantity": 2.0, "instrument": {"symbol": "SPY"}}],
        }
    )
    # 同一时间戳无法确认先后，只有发送之后且回查之前的单据可被认领。
    with pytest.raises(BrokerError):
        cli.place_limit("H1", "SPY", "BUY", 2.0, 100.0)
    open_rows[0]["enteredTime"] = (now_utc + timedelta(milliseconds=500)).isoformat()
    assert cli.place_limit("H1", "SPY", "BUY", 2.0, 100.0) == "99887766"

    # C-3: LiveBroker 同标的多笔委托在同一 sync 周期全部成交时聚合对账不误锁
    class _MultiOrderSchwab:
        def __init__(self):
            self.pos: dict[str, Position] = {}
            self.orders: list[OpenOrder] = []
            self._seq = 0

        def account_snapshot(self, _h=None):
            return "H1", 1000.0, dict(self.pos)

        def open_orders(self, _h, now=None):
            return list(self.orders)

        def get_order_status(self, _h, oid):
            return ("FILLED", 2.0 if oid == "O1" else 3.0)

        def place_limit(self, _h, sym, side, qty, px):
            self._seq += 1
            oid = f"O{self._seq}"
            self.orders.append(OpenOrder(oid, sym, side, qty, 0.0, px, "WORKING", now_utc))
            return oid

    fake_sc = _MultiOrderSchwab()
    lb = LiveBroker(fake_sc, tmp_path / "live.json", clock=lambda: now_utc)
    lb.sync()
    lb.submit_limit("SPY", "BUY", 2.0, 100.0)
    lb.submit_limit("SPY", "BUY", 3.0, 100.0)
    # 两笔买单（2 股 + 3 股 = 5 股）同时成交离开 open_orders
    fake_sc.orders.clear()
    fake_sc.pos = {"SPY": Position("SPY", 5.0, 100.0, 500.0)}
    lb.sync()
    assert lb.is_blocked() is False
    assert lb.positions()["SPY"].quantity == 5.0
