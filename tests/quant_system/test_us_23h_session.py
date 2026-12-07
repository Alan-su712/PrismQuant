"""美股 5×23（23 小时交易）全链路日历、微结构风控、券商路由与执行器专项回归测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from quant_system.broker.base import Position, Quote
from quant_system.broker.paper_broker import PaperBroker
from quant_system.broker.schwab_client import SchwabClient
from quant_system.calendar import (
    ET,
    effective_us_trading_date,
    is_extended_23h_session,
    is_us_auction_buffer,
    is_us_session_open,
    next_session_info,
    us_session_phase,
)
from quant_system.config import Settings
from quant_system.engine.runner import format_status_line, should_hot_reload_paper
from quant_system.risk.gate import (
    Approved,
    OrderIntent,
    Rejected,
    RiskState,
    check_order,
    us_session_position_scale,
)
from quant_system.runtime_config import UserRuntimeConfig, apply_developer_overrides_to_settings
from quant_system.settings_service import apply_settings_update


def _et(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=ET)


def _quote(sym: str, bid: float, ask: float, now: datetime, last: float | None = None) -> Quote:
    mid = (bid + ask) / 2.0
    return Quote(
        symbol=sym,
        bid=bid,
        ask=ask,
        last=mid if last is None else last,
        timestamp=now.astimezone(timezone.utc),
    )


def test_us_5x23_calendar_phases_and_trading_date():
    # 2026-12-06 是周日，2026-12-07 是周一（常规交易日）
    assert us_session_phase(_et(2026, 12, 6, 20, 30)) == "closed"
    assert us_session_phase(_et(2026, 12, 6, 21, 0)) == "overnight"
    assert effective_us_trading_date(_et(2026, 12, 6, 21, 15)).isoformat() == "2026-12-07"

    assert us_session_phase(_et(2026, 12, 7, 1, 30)) == "overnight"
    assert effective_us_trading_date(_et(2026, 12, 7, 1, 30)).isoformat() == "2026-12-07"
    assert us_session_phase(_et(2026, 12, 7, 6, 35)) == "pre_market"
    assert us_session_phase(_et(2026, 12, 7, 10, 0)) == "regular"
    assert us_session_phase(_et(2026, 12, 7, 17, 30)) == "after_hours"
    assert us_session_phase(_et(2026, 12, 7, 20, 30)) == "maintenance"
    assert us_session_phase(_et(2026, 12, 7, 21, 30)) == "overnight"
    assert effective_us_trading_date(_et(2026, 12, 7, 21, 30)).isoformat() == "2026-12-08"

    # 周五 20:00 后（次日周六休市）应直接 closed，而非 maintenance 或 overnight
    assert us_session_phase(_et(2026, 12, 11, 20, 30)) == "closed"
    assert us_session_phase(_et(2026, 12, 11, 21, 30)) == "closed"

    # 三档模式判定
    pre_t = _et(2026, 12, 7, 6, 35)
    ov_t = _et(2026, 12, 7, 22, 0)
    maint_t = _et(2026, 12, 7, 20, 30)
    assert not is_us_session_open(pre_t, "regular")
    assert is_us_session_open(pre_t, "extended")
    assert is_us_session_open(pre_t, "23h")
    assert not is_us_session_open(ov_t, "extended")
    assert is_us_session_open(ov_t, "23h")
    assert is_extended_23h_session(ov_t)
    assert not is_us_session_open(maint_t, "23h")
    assert not is_extended_23h_session(maint_t)

    # 竞价缓冲窗
    assert is_us_auction_buffer(_et(2026, 12, 7, 9, 29))
    assert is_us_auction_buffer(_et(2026, 12, 7, 15, 59))
    assert not is_us_auction_buffer(_et(2026, 12, 7, 10, 15))

    info = next_session_info(pre_t, session_mode="23h")
    assert info["session_open"] is True
    assert info["regular_session_open"] is False
    assert info["session_phase"] == "pre_market"
    assert info["is_extended_hours"] is True


def test_risk_gate_23h_microstructure_guards():
    s23 = Settings(
        capital_usd=10_000.0,
        max_order_notional_usd=10_000.0,
        max_positions=4,
        max_position_pct=0.50,
        max_spread_bps=60.0,
        limit_offset_bps=8.0,
        llm_required=False,
        us_session_mode="23h",
        extended_max_spread_bps=35.0,
        overnight_max_spread_bps=50.0,
        extended_position_scale=0.75,
        overnight_position_scale=0.50,
        extended_limit_offset_bps=2.0,
        extended_auction_buffer_enabled=True,
    )

    # 1) 清算维护窗 (20:30 ET) 严格禁止开仓
    maint_now = _et(2026, 12, 7, 20, 30)
    st_maint = RiskState(now=maint_now, cash=10_000.0, positions={}, open_orders=[], daily_pnl=0.0, orders_today=0, llm_fresh=True, llm_lights={"SPY": "green"}, kill_switch_active=False)
    dec = check_order(OrderIntent(symbol="SPY", side="BUY", quote=_quote("SPY", 599.9, 600.1, maint_now), desired_notional=1000.0), st_maint, s23)
    assert isinstance(dec, Rejected)
    assert "维护" in dec.reason

    # 2) 盘前 (06:35 ET)：点差 <= 35 bps 放行，仓位折减 0.75x (10000*0.5*0.75 = 3750)，限价偏移被钳制在 <= 2 bps
    pre_now = _et(2026, 12, 7, 6, 35)
    st_pre = RiskState(now=pre_now, cash=10_000.0, positions={}, open_orders=[], daily_pnl=0.0, orders_today=0, llm_fresh=True, llm_lights={"SPY": "green"}, kill_switch_active=False)
    # 超过 3750 折减上限会被拦
    dec_over = check_order(OrderIntent(symbol="SPY", side="BUY", quote=_quote("SPY", 599.95, 600.05, pre_now), desired_notional=4500.0), st_pre, s23)
    assert isinstance(dec_over, Rejected)
    # 在 3750 以内放行，且限价偏移 <= 2 bps (600.05 * 1.0002 = 600.17)
    dec_ok = check_order(OrderIntent(symbol="SPY", side="BUY", quote=_quote("SPY", 599.95, 600.05, pre_now), desired_notional=3500.0), st_pre, s23)
    assert isinstance(dec_ok, Approved)
    assert dec_ok.session_phase == "pre_market"
    assert dec_ok.limit_price <= round(600.05 * 1.0002, 2) + 1e-6

    # 3) 盘前点差超 35 bps (40 bps) 被独立熔断
    dec_wide = check_order(OrderIntent(symbol="SPY", side="BUY", quote=_quote("SPY", 598.8, 601.2, pre_now), desired_notional=1000.0), st_pre, s23)
    assert isinstance(dec_wide, Rejected)
    assert "点差" in dec_wide.reason

    # 4) 夜盘 (22:00 ET)：仓位折减 0.50x (max 2500)
    ov_now = _et(2026, 12, 7, 22, 0)
    assert us_session_position_scale("overnight", s23) == 0.50
    st_ov = RiskState(now=ov_now, cash=10_000.0, positions={}, open_orders=[], daily_pnl=0.0, orders_today=0, llm_fresh=True, llm_lights={"SPY": "green"}, kill_switch_active=False)
    assert isinstance(check_order(OrderIntent(symbol="SPY", side="BUY", quote=_quote("SPY", 599.9, 600.1, ov_now), desired_notional=3000.0), st_ov, s23), Rejected)
    dec_ov = check_order(OrderIntent(symbol="SPY", side="BUY", quote=_quote("SPY", 599.9, 600.1, ov_now), desired_notional=2400.0), st_ov, s23)
    assert isinstance(dec_ov, Approved)
    assert dec_ov.session_phase == "overnight"

    # 5) 集合竞价缓冲窗 (09:29 ET)：BUY 被拦，但保护性 SELL 放行
    auc_now = _et(2026, 12, 7, 9, 29)
    st_auc = RiskState(
        now=auc_now,
        cash=5_000.0,
        positions={"SPY": Position(symbol="SPY", quantity=5.0, avg_price=600.0)},
        open_orders=[],
        daily_pnl=0.0,
        orders_today=0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
        kill_switch_active=False,
    )
    dec_buy_auc = check_order(OrderIntent(symbol="QQQ", side="BUY", quote=_quote("QQQ", 499.95, 500.05, auc_now), desired_notional=1000.0), st_auc, s23)
    assert isinstance(dec_buy_auc, Rejected)
    assert "竞价" in dec_buy_auc.reason
    dec_sell_auc = check_order(OrderIntent(symbol="SPY", side="SELL", quote=_quote("SPY", 599.95, 600.05, auc_now), desired_quantity=5.0), st_auc, s23)
    assert isinstance(dec_sell_auc, Approved)

    # 6) 加密货币 7×24 绝不受美股维护窗影响
    st_cry = RiskState(now=maint_now, cash=10_000.0, positions={}, open_orders=[], daily_pnl=0.0, orders_today=0, llm_fresh=True, llm_lights={"BTCUSDT": "green"}, kill_switch_active=False)
    dec_cry = check_order(OrderIntent(symbol="BTCUSDT", side="BUY", quote=_quote("BTCUSDT", 99990.0, 100010.0, maint_now), desired_notional=1000.0), st_cry, s23)
    assert isinstance(dec_cry, Approved)
    assert dec_cry.session_phase == "crypto_24_7"


def test_schwab_extended_quote_merge_and_seamless_order():
    pre_now = _et(2026, 12, 7, 6, 35).astimezone(timezone.utc)
    old_rth_ms = int(_et(2026, 12, 4, 16, 0).timestamp() * 1000)
    fresh_ext_ms = int(pre_now.timestamp() * 1000)
    captured_specs: list[dict] = []

    class _FakeResp:
        status_code = 200
        headers = {"Location": "/orders/987654"}

        def __init__(self, body):
            self._body = body

        def json(self):
            return self._body

    class _FakeRawClient:
        def get_quotes(self, symbols):
            return _FakeResp({
                "SPY": {
                    "quote": {"bidPrice": 595.0, "askPrice": 595.1, "lastPrice": 595.05, "quoteTime": old_rth_ms},
                    "extended": {"bidPrice": 601.0, "askPrice": 601.2, "lastPrice": 601.1, "quoteTime": fresh_ext_ms},
                }
            })

        def place_order(self, account_hash, spec):
            captured_specs.append(spec)
            return _FakeResp({})

    sc = SchwabClient(client_factory=lambda: _FakeRawClient(), clock=lambda: pre_now)
    qs = sc.quotes(["SPY"])
    assert qs["SPY"].bid == 601.0
    assert qs["SPY"].ask == 601.2
    assert qs["SPY"].age_seconds(pre_now) < 2.0

    oid1 = sc.place_limit("HASH1", "SPY", "BUY", 2, 601.25, session_phase="pre_market")
    oid2 = sc.place_limit("HASH1", "SPY", "BUY", 2, 601.25, session_phase="regular")
    assert oid1 == "987654" and oid2 == "987654"
    assert captured_specs[0]["session"] == "SEAMLESS"
    assert captured_specs[0]["orderType"] == "LIMIT"
    assert captured_specs[1]["session"] == "NORMAL"


def test_paper_broker_extended_friction_and_runner_hot_reload(tmp_path: Path):
    ov_now = _et(2026, 12, 7, 22, 0).astimezone(timezone.utc)
    pb = PaperBroker(
        tmp_path / "ledger.json",
        initial_capital=10_000.0,
        clock=lambda: ov_now,
        extended_extra_slip_bps=3.0,
        overnight_extra_slip_bps=6.0,
    )
    pb.submit_limit("SPY", "BUY", 1.0, 601.0)
    pb.sync({"SPY": Quote(symbol="SPY", bid=599.9, ask=600.0, last=600.0, timestamp=ov_now)})
    fills = pb.fills()
    assert len(fills) == 1
    assert fills[0]["session_phase"] == "overnight"
    assert fills[0]["price"] == round(600.0 * 1.0006, 4)

    # 热重载检测美股时段模式变更
    assert should_hot_reload_paper(
        mode="paper",
        fake_data=False,
        once=False,
        pinned_venue=None,
        pinned_strategy=None,
        custom_settings=None,
        current_venue="schwab",
        current_strategy="pure_math_cta",
        latest_venue="schwab",
        latest_strategy="pure_math_cta",
        current_session_sig=("regular", 35.0, 50.0, 0.75, 0.50),
        latest_session_sig=("23h", 35.0, 50.0, 0.75, 0.50),
    )

    line = format_status_line({
        "mode": "paper",
        "strategy_mode": "pure_math_cta",
        "updated_et": "2026-12-07 06:35:00 ET",
        "session_open": True,
        "session_phase": "pre_market",
        "us_session_mode": "23h",
        "equity": 10000.0,
        "cash": 10000.0,
        "positions": {},
        "open_orders": [],
    })
    assert "交易中(盘前/23h)" in line


def test_runtime_config_and_settings_service_us_session_mode(tmp_path: Path):
    cfg_path = tmp_path / "user_config.json"
    sec_path = tmp_path / "secrets.json"
    snap = apply_settings_update(
        {
            "config": {
                "us_session_mode": "23h",
                "risk_overrides": {
                    "extended_max_spread_bps": 30.0,
                    "overnight_position_scale": 0.45,
                },
            }
        },
        config_path=cfg_path,
        secrets_path=sec_path,
    )
    assert snap["config"]["us_session_mode"] == "23h"
    assert snap["config"]["risk_overrides"]["extended_max_spread_bps"] == 30.0
    assert snap["config"]["risk_overrides"]["overnight_position_scale"] == 0.45

    rt = UserRuntimeConfig.from_dict(snap["config"])
    s = apply_developer_overrides_to_settings(Settings(mode="paper"), rt)
    assert s.us_session_mode == "23h"
    assert s.extended_max_spread_bps == 30.0
    assert s.overnight_position_scale == 0.45
