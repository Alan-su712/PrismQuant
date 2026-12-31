"""P0/P1 实盘执行硬化全链路回归测试套件（覆盖全部 7 大关键修复项）。"""

from __future__ import annotations

import json
import urllib.parse
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.broker.base import BrokerError, OpenOrder, Position, Quote
from quant_system.broker.live_broker import LiveBroker
from quant_system.broker.schwab_client import RateLimiter, SchwabClient
from quant_system.config import settings_for_strategy
from quant_system.crypto_derivs.futures_risk_guard import CryptoLiveGate
from quant_system.data.bars import Bar
from quant_system.engine.journal import Journal
from quant_system.engine.runner import (
    TradingRunner,
    _acquire_single_instance_lock,
    _release_single_instance_lock,
    resolve_runner_lock_path,
    run as run_engine,
)
from quant_system.io_utils import atomic_write_json
from quant_system.llm.risk_filter import LLMRiskFilter
from quant_system.prism_core.alpha_x import crypto_runner
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.venues.perps.base import ExchangeProfile, OrderBookImbalance
from quant_system.venues.perps.binance_perp import BinanceOmniAdapter
from quant_system.venues.perps.bybit_perp import BybitOmniAdapter, bybit_v5_hmac_sha256
from quant_system.venues.perps.okx_perp import OKXOmniAdapter
from quant_system.venues.binance_client import BinanceSpotClient, binance_hmac_sha256
from quant_system.venues.bybit_client import BybitSpotClient
from quant_system.venues.okx_client import OKXSpotClient


def _make_breakout_bars(symbol: str, *, n: int, start: float, step: float, minutes: int, spike_last: bool = False) -> list[Bar]:
    t0 = datetime(2026, 11, 20, 0, 0, tzinfo=timezone.utc)
    out: list[Bar] = []
    for idx in range(n):
        c = round(start + idx * step, 4)
        out.append(
            Bar(
                symbol=symbol,
                timestamp=t0 + timedelta(minutes=idx * minutes),
                open=round(c - step * 0.4, 4),
                high=round(c + abs(step) * 0.6 + 0.15, 4),
                low=round(c - abs(step) * 0.5 - 0.1, 4),
                close=c,
                volume=1200.0 + idx * 10.0,
            )
        )
    if spike_last and out:
        prev = out[-1]
        out[-1] = Bar(
            symbol=symbol,
            timestamp=prev.timestamp,
            open=prev.open,
            high=round(prev.close + 2.5, 4),
            low=round(prev.close - 0.1, 4),
            close=round(prev.close + 2.2, 4),
            volume=4500.0,
        )
    return out


class _ConfigurablePerpAdapter:
    """支持模拟实盘开平仓、减仓、超时、账户查询与盘口/OI 缺失的测试适配器。"""

    observed_at = datetime(2026, 11, 28, 0, 0, tzinfo=timezone.utc)

    def __init__(
        self,
        *,
        has_creds: bool = True,
        acct_payload: dict[str, Any] | Exception | None = None,
        entry_exc: Exception | None = None,
        post_timeout_orphan_qty: float = 0.0,
        oi_payload: dict[str, Any] | None = None,
        l2_book: OrderBookImbalance | None = None,
    ) -> None:
        self._has_creds = has_creds
        self._acct_payload = (
            acct_payload
            if acct_payload is not None
            else {
                "status": "ready",
                "configured": True,
                "wallet_balance_usd": 80.0,
                "margin_balance_usd": 80.0,
                "available_balance_usd": 80.0,
                "positions": [],
            }
        )
        self._entry_exc = entry_exc
        self._post_timeout_orphan_qty = post_timeout_orphan_qty
        self._b15 = _make_breakout_bars("SOLUSDT", n=64, start=150.0, step=0.4, minutes=15, spike_last=True)
        self._b1h = _make_breakout_bars("SOLUSDT", n=64, start=140.0, step=0.9, minutes=60)
        self._b4h = _make_breakout_bars("SOLUSDT", n=48, start=130.0, step=1.5, minutes=240)
        self.mark = float(self._b15[-1].close)
        self._oi_payload = oi_payload if oi_payload is not None else {"oi_change_pct": 1.5, "open_interest_usd": 25_000_000.0}
        self._l2_book = (
            l2_book
            if l2_book is not None
            else OrderBookImbalance(
                symbol="SOLUSDT",
                best_bid=round(self.mark - 0.02, 6),
                best_ask=round(self.mark + 0.02, 6),
                spread_bps=2.2,
                bid_notional_top10=150_000.0,
                ask_notional_top10=95_000.0,
                imbalance_ratio=0.22,
            )
        )
        self.profile = ExchangeProfile(
            venue_id="binance",
            display_name="Binance Futures",
            display_name_zh="币安合约",
            domain="crypto",
            perp_api_label="FAPI",
            supports_perpetuals=True,
            supports_tradfi_perps=True,
            supports_options=True,
            supports_alpha_pool=True,
            supports_funding_arb=True,
            maker_fee_bps=2.0,
            taker_fee_bps=5.0,
        )
        self.entry_calls: list[dict[str, Any]] = []
        self.stop_sequence = 0
        self.flatten_calls: list[str] = []
        self.reduce_calls: list[tuple[str, str, float]] = []

    def has_credentials(self) -> bool:
        return self._has_creds

    def exchange_info(self) -> dict[str, Any]:
        return {"symbols": {"SOLUSDT": {"min_notional": 5.0}}}

    def premium_index(self, symbol: str | None = None) -> dict[str, Any]:
        return {"SOLUSDT": {"mark_price": self.mark, "last_funding_pct": 0.01, "annualized_funding_pct": 10.95}}

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, Any]:
        return {"SOLUSDT": {"last_price": self.mark, "quote_volume_usd": 500_000_000.0}}

    def open_interest_change(self, symbol: str, *, period: str = "15m", limit: int = 8) -> dict[str, Any]:
        return dict(self._oi_payload)

    def taker_long_short_ratio(self, symbol: str, *, period: str = "15m", limit: int = 4) -> dict[str, Any]:
        return {"window_ratio": 1.25}

    def orderbook_imbalance(self, symbol: str, *, depth: int = 20) -> OrderBookImbalance:
        return self._l2_book

    def klines(self, symbol: str, *, interval: str = "1h", limit: int = 120, closed_only: bool = True) -> list[Bar]:
        if interval == "15m":
            return self._b15[-limit:]
        if interval == "1h":
            return self._b1h[-limit:]
        return self._b4h[-limit:]

    def options_iv_summary(self, underlying: str = "BTCUSDT") -> None:
        return None

    def alpha_hot_tokens(self, limit: int = 15) -> list[dict[str, Any]]:
        return []

    def account_summary(self) -> dict[str, Any]:
        if isinstance(self._acct_payload, Exception):
            raise self._acct_payload
        return dict(self._acct_payload)

    def place_maker_protected_entry(self, **kwargs: Any) -> dict[str, Any]:
        self.entry_calls.append(kwargs)
        if self._entry_exc is not None:
            if self._post_timeout_orphan_qty > 0 and isinstance(self._acct_payload, dict):
                self._acct_payload = {
                    **self._acct_payload,
                    "positions": [{"symbol": str(kwargs["symbol"]), "side": str(kwargs["side"]), "quantity": self._post_timeout_orphan_qty}],
                }
            raise self._entry_exc
        return {"entry_order": {"orderId": "live-entry-1", "status": "NEW"},
                "stop_order": {"orderId": "initial-stop", "status": "NEW"}, **kwargs}

    def place_stop_market_order(self, **kwargs: Any) -> dict[str, Any]:
        self.stop_sequence += 1
        return {"orderId": f"new-stop-{self.stop_sequence}", "status": "NEW", **kwargs}

    def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
        return []

    def cancel_open_entry_order(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "symbol": symbol,
            "order_id": str(order_id or ""),
            "client_order_id": str(client_order_id or ""),
            "status": "CANCELED",
        }

    def get_entry_order_status(
        self,
        symbol: str,
        *,
        order_id: str | None = None,
        client_order_id: str | None = None,
    ) -> dict[str, Any]:
        return {
            "found": False,
            "terminal": True,
            "symbol": symbol,
            "order_id": str(order_id or ""),
            "client_order_id": str(client_order_id or ""),
            "status": "NOT_FOUND",
        }

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        self.flatten_calls.append(symbol)
        if isinstance(self._acct_payload, dict):
            self._acct_payload = {**self._acct_payload, "positions": []}
        return {"symbol": symbol, "flat_confirmed": True, "closed_orders": [{"status": "FILLED", "executedQty": 1}]}

    def reduce_position(self, symbol: str, side: str, quantity: float, *, client_order_id: str | None = None) -> dict[str, Any]:
        self.reduce_calls.append((symbol, side, round(float(quantity), 6)))
        return {"symbol": symbol, "side": side, "quantity": quantity, "status": "FILLED", "client_order_id": client_order_id,
                "executedQty": quantity, "orderId": 12, "reduceOnly": True}


def _write_rt_cfg(path: Path, **overrides: Any) -> Path:
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    base = {
        "active_domain": "crypto",
        "venue": "binance",
        "crypto_strategy_mode": "alpha_x",
        "crypto_exec_mode": "usdm_futures",
        "crypto_trade_scope": "crypto_major",
        "crypto_leverage_mode": "auto",
        "execution_mode": "live",
        "live_auto_trade_enabled": True,
        "dry_run_orders": False,
        "futures_margin_mode": "ISOLATED",
        "futures_leverage": 5,
        "futures_allow_high_leverage_sandbox": False,
        "futures_live_capital_cap_usd": 100.0,
        "crypto_paper_capital_usd": 10000.0,
        "crypto_risk_profile": "micro_challenge",
        "crypto_ws_fast_mode": False,
    }
    base.update(overrides)
    return save_runtime_config(UserRuntimeConfig.from_dict(base), path)


def test_fix1_paper_blocks_silent_live_orders_and_crypto_live_gate(tmp_path: Path, futures_history) -> None:
    """Fix 1: 默认 allow_live_execution=False 严禁模拟进程偷偷下实盘单，且激活实盘必须通过 CryptoLiveGate。"""
    cfg_live = _write_rt_cfg(tmp_path / "rt_live.json")
    sec_p = tmp_path / "secrets.json"
    ks_p = tmp_path / "KILL_SWITCH"
    now_t = datetime(2026, 11, 29, 10, 0, tzinfo=timezone.utc)

    # 1) 默认 allow_live_execution=False -> 即使配置了 execution_mode="live" 也强制运行于 paper，绝不调实盘下单接口
    ad_paper = _ConfigurablePerpAdapter()
    res_paper = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        runtime_config_path=cfg_live,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=ad_paper,
        state_path=tmp_path / "paper_state.json",
        attribution_path=tmp_path / "paper_attr.json",
        now=now_t,
    )
    assert res_paper["execution_mode"] == "paper"
    assert ad_paper.entry_calls == []

    # 2) allow_live_execution=True 但保证金为 CROSS -> CryptoLiveGate 拦截实盘激活
    cfg_cross = _write_rt_cfg(tmp_path / "rt_cross.json", futures_margin_mode="CROSS")
    # 直接校验底层门禁与透传行为（即使 runtime_config 归一化，CryptoLiveGate.check 必须硬拦 CROSS 与超限杠杆）
    gate_cross = CryptoLiveGate.check(
        kill_switch_path=ks_p,
        requested_capital_usd=50.0,
        live_capital_cap_usd=100.0,
        requested_leverage=5,
        margin_mode="CROSS",
        min_paper_trades=0,
    )
    assert gate_cross["passed"] is False
    assert any("ISOLATED" in r for r in gate_cross["reasons"])

    # 3) allow_live_execution=True 但 leverage_override=25 (>20x) -> CryptoLiveGate 拦截实盘激活
    ad_bad_lev = _ConfigurablePerpAdapter()
    res_bad_lev = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        leverage_override=25,
        allow_live_execution=True,
        runtime_config_path=cfg_cross,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=ad_bad_lev,
        state_path=tmp_path / "bad_lev_state.json",
        attribution_path=tmp_path / "bad_lev_attr.json",
        now=now_t + timedelta(minutes=1),
    )
    assert res_bad_lev["execution_mode"] == "paper"
    assert ad_bad_lev.entry_calls == []
    assert any("CryptoLiveGate" in err for err in res_bad_lev["live_errors"])

    # 4) 合规参数 + allow_live_execution=True -> 通过门禁并提交实盘保护单
    ad_ok = _ConfigurablePerpAdapter()
    res_ok = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_live,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=ad_ok,
        state_path=tmp_path / "ok_live_state.json",
        attribution_path=tmp_path / "ok_live_attr.json",
        now=now_t + timedelta(minutes=2),
    )
    assert res_ok["execution_mode"] == "live"
    assert len(ad_ok.entry_calls) == 1


def test_fix2_separate_paper_live_state_fail_closed_and_balance_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, futures_history
) -> None:
    """Fix 2: paper/live 状态文件严格分离；account_summary 失败触发 Fail-Closed；历史虚高状态也受真实余额硬封顶。"""
    monkeypatch.setattr(
        crypto_runner,
        "crypto_alpha_state_path",
        lambda venue, mode="paper": tmp_path / f"{venue}_{mode}_state.json",
    )
    monkeypatch.setattr(
        crypto_runner,
        "crypto_attribution_path",
        lambda venue: tmp_path / f"{venue}_attr.json",
    )
    cfg_p = _write_rt_cfg(tmp_path / "rt.json", futures_live_capital_cap_usd=100.0)
    sec_p = tmp_path / "sec.json"
    ks_p = tmp_path / "KILL_SWITCH"
    now_t = datetime(2026, 11, 29, 11, 0, tzinfo=timezone.utc)

    # 1) Paper 与 Live 默认分别落入独立状态文件
    crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=False,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=_ConfigurablePerpAdapter(),
        now=now_t,
    )
    assert (tmp_path / "binance_paper_state.json").is_file()
    assert not (tmp_path / "binance_live_state.json").is_file()
    # 当前模拟状态优先于通用文件。完成同一账本的五笔合成闭环后再测试账户失败。
    paper_path = tmp_path / "binance_paper_state.json"
    state = json.loads(paper_path.read_text(encoding="utf8"))
    seeded = json.loads(futures_history().read_text(encoding="utf8"))
    state["closed_trades"] = [dict(row, paper_scope=state["paper_scope"]) for row in seeded["closed_trades"]]
    atomic_write_json(paper_path, state)

    # 2) account_summary 抛异常或返回 error 状态 -> Fail-Closed 降级，绝不盲下实盘单
    for bad_acct in (RuntimeError("RPC down"), {"status": "error", "message": "timeout"}):
        ad_fail = _ConfigurablePerpAdapter(acct_payload=bad_acct)
        res_fail = crypto_runner.run_alpha_x_cycle(
            venue_id="binance",
            symbols=["SOLUSDT"],
            allow_live_execution=True,
            runtime_config_path=cfg_p,
            secrets_path=sec_p,
            kill_switch_path=ks_p,
            adapter=ad_fail,
            now=now_t + timedelta(minutes=1),
        )
        assert res_fail["execution_mode"] == "paper"
        assert ad_fail.entry_calls == []
        assert any("Fail-Closed" in e for e in res_fail["live_errors"])

    # 3) 即使磁盘已存在 $10,000 虚高 live_state，真实账户只有 $40 时仓位保证金严格 <= $40 * 0.45
    live_state_file = tmp_path / "binance_live_state.json"
    atomic_write_json(
        live_state_file,
        {
            "schema_version": 2,
            "venue": "binance",
            "wallet_balance_usd": 10_000.0,
            "available_balance_usd": 10_000.0,
            "equity_usd": 10_000.0,
            "peak_equity_usd": 10_000.0,
            "positions": {},
            "closed_trades": [],
        },
    )
    ad_real40 = _ConfigurablePerpAdapter(
        acct_payload={
            "status": "ready",
            "configured": True,
            "wallet_balance_usd": 40.0,
            "margin_balance_usd": 40.0,
            "available_balance_usd": 40.0,
            "positions": [],
        }
    )
    res_capped = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=ad_real40,
        now=now_t + timedelta(minutes=2),
    )
    assert res_capped["execution_mode"] == "live"
    assert len(ad_real40.entry_calls) == 1
    opened_pos = res_capped["opened"][0]
    assert opened_pos["isolated_margin_usd"] <= 40.0 * 0.45 + 1e-3
    assert opened_pos["notional_usd"] <= 40.0 * 0.45 * opened_pos["leverage"] + 0.1


@pytest.mark.parametrize("reject_stop", [False, True])
def test_fix3_ws_fast_path_flattens_orphan_live_and_syncs_partial_tp(tmp_path: Path, futures_history, reject_stop) -> None:
    """Fix 3: WS 1s 快通道在实盘触发 CLOSED 必调 flatten_position，且 2.2R 分批止盈自动下 reduceOnly 减仓单。"""
    cfg_p = _write_rt_cfg(tmp_path / "rt.json")
    sec_p = tmp_path / "sec.json"
    ks_p = tmp_path / "KILL_SWITCH"
    live_st = tmp_path / "live_state.json"
    attr_p = tmp_path / "attr.json"
    t0 = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)

    fsm = ConvexityExecutionFSM("binance", state_path=live_st, attribution_path=attr_p, initial_capital_usd=100.0)
    sig = AlphaXSignal(
        symbol="SOLUSDT",
        venue_id="binance",
        regime="SQUEEZE_BREAKOUT",
        action="LONG",
        conviction=86.0,
        expected_rr=3.0,
        entry_price=100.0,
        maker_limit_price=100.0,
        stop_price=98.0,
        take_profit_price=110.0,
        stop_dist_pct=2.0,
        recommended_leverage=5,
        rationale="test partial tp & stop",
    )
    opened = fsm.try_open_from_signal(sig, now=t0)
    assert opened["ok"] is True
    init_qty = float(opened["position"]["quantity"])

    class _FakeWSFeed:
        def __init__(self, px: float, now: datetime) -> None:
            self.px = px
            self.now = now

        def all_snapshots(self) -> dict[str, dict[str, Any]]:
            return {"SOLUSDT": {"mark_price": self.px, "last_update_ms": int(self.now.timestamp() * 1000)}}

    ad = _ConfigurablePerpAdapter()
    if reject_stop:
        ad.place_stop_market_order = lambda **kw: {"orderId": "bad", "status": "REJECTED"}
    # 1) 涨至 104.6 (+2.3R >= 2.2R) -> 触发 PARTIAL_TP_40PCT，实盘自动调用 reduce_position 减仓 40%
    r_tp = crypto_runner.step_ws_fast_positions(
        "binance",
        _FakeWSFeed(104.6, t0 + timedelta(seconds=10)),
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=ad,
        state_path=live_st,
        attribution_path=attr_p,
        now=t0 + timedelta(seconds=10),
    )
    assert any(e["event"] == "PARTIAL_TP_40PCT" for e in r_tp["events"])
    assert len(ad.reduce_calls) == 1
    assert ad.reduce_calls[0][0] == "SOLUSDT"
    assert ad.reduce_calls[0][1] == "SELL"
    assert ad.reduce_calls[0][2] == pytest.approx(round(init_qty * 0.40, 6))
    disk = json.loads(live_st.read_text(encoding="utf-8"))
    remaining = disk["positions"]["SOLUSDT"]
    assert remaining["quantity"] == pytest.approx(init_qty - ad.reduce_calls[0][2], abs=1e-6)
    if reject_stop:
        assert r_tp["live_errors"] and remaining["unprotected_warning"] and remaining["pending_reconcile"]
        assert disk["pending_live_intents"]["SOLUSDT"]["intent_type"] == "STOP_SYNC_FAILED"
        return
    assert remaining["stop_order_id"] == f"new-stop-{ad.stop_sequence}"

    # 2) 随后回落跌破移动止损 (例如跌至 97.5) -> 产生 status=="CLOSED" 事件，WS 快通道立即调 flatten_position！
    r_close = crypto_runner.step_ws_fast_positions(
        "binance",
        _FakeWSFeed(97.5, t0 + timedelta(seconds=20)),
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=sec_p,
        kill_switch_path=ks_p,
        adapter=ad,
        state_path=live_st,
        attribution_path=attr_p,
        now=t0 + timedelta(seconds=20),
    )
    assert any(e.get("status") == "CLOSED" for e in r_close["events"])
    assert ad.flatten_calls == ["SOLUSDT"]


def test_fix4_idempotent_client_order_ids_all_venues_and_timeout_emergency_flatten(tmp_path: Path, futures_history) -> None:
    """Fix 4: 全部 7 个现货/合约客户端与适配器必带幂等客户端订单号；开仓超时若已成交则紧急全平保护。"""
    # 1) BinanceSpotClient -> newClientOrderId
    bn_spot_qs: list[dict[str, list[str]]] = []

    def _bn_spot_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/api/v3/order" and method == "POST":
            bn_spot_qs.append(urllib.parse.parse_qs(p.query))
            return {"orderId": 101, "status": "NEW"}
        return {}

    bns = BinanceSpotClient(api_key="k", api_secret="s", transport=_bn_spot_tr)
    bns.place_limit("BTCUSDT", "BUY", 0.01, 60000.0)
    assert bn_spot_qs[0]["newClientOrderId"][0].startswith("PQ")

    # 2) BybitSpotClient -> orderLinkId
    by_spot_bodies: list[dict[str, Any]] = []

    def _by_spot_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body:
            by_spot_bodies.append(json.loads(body.decode("utf-8")))
        return {"retCode": 0, "retMsg": "OK", "result": {"orderId": "by-s-1"}}

    bys = BybitSpotClient(api_key="k", api_secret="s", transport=_by_spot_tr)
    bys.place_limit("BTCUSDT", "BUY", 0.01, 60000.0)
    assert by_spot_bodies[0]["orderLinkId"].startswith("PQ")

    # 3) OKXSpotClient -> clOrdId
    ok_spot_bodies: list[dict[str, Any]] = []

    def _ok_spot_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body:
            ok_spot_bodies.append(json.loads(body.decode("utf-8")))
        return {"code": "0", "msg": "", "data": [{"ordId": "ok-s-1", "sCode": "0", "sMsg": ""}]}

    oks = OKXSpotClient(api_key="k", api_secret="s", passphrase="p", transport=_ok_spot_tr)
    oks.place_limit("BTCUSDT", "BUY", 0.01, 60000.0)
    assert ok_spot_bodies[0]["clOrdId"].startswith("PQ")
    assert ok_spot_bodies[0]["clOrdId"].isalnum()

    # 4 & 5) BinanceFuturesClient & BinanceOmniAdapter -> newClientOrderId (含 reduce_position)
    bn_fapi_qs: list[dict[str, list[str]]] = []

    def _bn_fapi_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/fapi/v1/order" and method == "POST":
            bn_fapi_qs.append(urllib.parse.parse_qs(p.query))
            return {"orderId": len(bn_fapi_qs), "status": "NEW"}
        return {"code": 200, "msg": "OK"}

    bn_ad = BinanceOmniAdapter(api_key="k", api_secret="s", transport=_bn_fapi_tr)
    bn_ad.place_maker_protected_entry(
        symbol="SOLUSDT", side="LONG", quantity=1.0, leverage=5, limit_price=150.0, stop_price=145.0
    )
    bn_ad.reduce_position("SOLUSDT", "LONG", 0.4)
    assert len(bn_fapi_qs) == 3  # entry + stop + reduce
    assert all("newClientOrderId" in q and q["newClientOrderId"][0].startswith("PQ") for q in bn_fapi_qs)

    # 6) BybitOmniAdapter -> orderLinkId (entry + reduce_position)
    by_lin_bodies: list[dict[str, Any]] = []

    def _by_lin_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body and "/v5/order/create" in url:
            by_lin_bodies.append(json.loads(body.decode("utf-8")))
        return {"retCode": 0, "retMsg": "OK", "result": {"orderId": "by-l-1"}}

    by_ad = BybitOmniAdapter(api_key="k", api_secret="s", transport=_by_lin_tr)
    by_ad.place_maker_protected_entry(
        symbol="SOLUSDT", side="LONG", quantity=1.0, leverage=5, limit_price=150.0, stop_price=145.0
    )
    by_ad.reduce_position("SOLUSDT", "LONG", 0.4)
    assert len(by_lin_bodies) == 2
    assert all(b["orderLinkId"].startswith("PQ") for b in by_lin_bodies)
    assert by_lin_bodies[1]["reduceOnly"] is True

    # 7) OKXOmniAdapter -> clOrdId (entry + reduce_position)
    ok_swap_bodies: list[dict[str, Any]] = []

    def _ok_swap_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body and "/api/v5/trade/order" in url:
            ok_swap_bodies.append(json.loads(body.decode("utf-8")))
        return {"code": "0", "msg": "", "data": [{"ordId": "ok-l-1", "sCode": "0", "sMsg": ""}]}

    ok_ad = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_ok_swap_tr)
    ok_ad.place_maker_protected_entry(
        symbol="SOLUSDT", side="LONG", quantity=2.0, leverage=5, limit_price=150.0, stop_price=145.0
    )
    ok_ad.reduce_position("SOLUSDT", "LONG", 1.0)
    assert len(ok_swap_bodies) == 2
    assert all(b["clOrdId"].startswith("PQ") and b["clOrdId"].isalnum() for b in ok_swap_bodies)
    assert ok_swap_bodies[1]["reduceOnly"] is True

    # 8) 超时后查单查无此单/NOT_FOUND 不是终态证据：绝不全局 flatten，保留未决与本地仓，等后续正证据。
    cfg_p = _write_rt_cfg(tmp_path / "rt.json")
    ad_timeout_orphan = _ConfigurablePerpAdapter(
        entry_exc=TimeoutError("read timed out after POST"),
        post_timeout_orphan_qty=1.2,
    )
    res_to = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        adapter=ad_timeout_orphan,
        state_path=tmp_path / "to_state.json",
        attribution_path=tmp_path / "to_attr.json",
        now=datetime(2026, 11, 29, 13, 0, tzinfo=timezone.utc),
    )
    assert ad_timeout_orphan.flatten_calls == []
    assert ad_timeout_orphan.reduce_calls == []
    assert not any(e.get("event") == "EMERGENCY_FLATTEN_ON_TIMEOUT" for e in res_to["step_events"])
    assert res_to["state"]["pending_live_intents"]["SOLUSDT"]["status"] == "UNKNOWN"
    assert "SOLUSDT" in res_to["state"]["positions"]


def test_fix5_spot_cost_basis_lot_tick_quantization_and_schwab_sub_dollar(tmp_path: Path) -> None:
    """Fix 5: Binance/Bybit 现货真实成本持久化与 myTrades 对账 + exchangeInfo 步进规整 + Schwab <$1 4位精度对齐。"""
    cb_bn_path = tmp_path / "bn_cost_basis.json"
    current_book_px = [90000.0]
    placed_qs: list[dict[str, list[str]]] = []
    enable_my_trades = [False]

    def _bn_tr(method: str, url: str, headers: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/api/v3/exchangeInfo":
            return {
                "symbols": [
                    {
                        "symbol": "BTCUSDT",
                        "filters": [
                            {"filterType": "LOT_SIZE", "stepSize": "0.001", "minQty": "0.005"},
                            {"filterType": "PRICE_FILTER", "tickSize": "0.10"},
                        ],
                    }
                ]
            }
        if p.path == "/api/v3/ticker/bookTicker":
            px = current_book_px[0]
            return [{"symbol": "BTCUSDT", "bidPrice": str(px - 5.0), "askPrice": str(px + 5.0)}]
        if p.path == "/api/v3/order" and method == "POST":
            qs = urllib.parse.parse_qs(p.query)
            placed_qs.append(qs)
            return {
                "orderId": 5001,
                "status": "FILLED",
                "executedQty": qs["quantity"][0],
                "price": qs["price"][0],
                "cummulativeQuoteQty": str(float(qs["quantity"][0]) * float(qs["price"][0])),
            }
        if p.path == "/api/v3/account":
            return {"balances": [{"asset": "USDT", "free": "1000.0", "locked": "0"}, {"asset": "BTC", "free": "0.012", "locked": "0"}]}
        if p.path == "/api/v3/myTrades":
            if not enable_my_trades[0]:
                raise BrokerError("other", "myTrades disabled")
            return [{"symbol": "BTCUSDT", "qty": "0.012", "price": "88500.0", "time": 1700000000000, "isBuyer": True}]
        return {}

    bn1 = BinanceSpotClient(api_key="k", api_secret="s", transport=_bn_tr, cost_basis_path=cb_bn_path)
    # 低于 minQty=0.005 必须被拒绝
    with pytest.raises(BrokerError, match="minQty"):
        bn1.place_limit("BTCUSDT", "BUY", 0.0039, 90000.19)
    # 0.0129 -> floor 到 0.012，90000.19 -> floor 到 90000.1
    bn1.place_limit("BTCUSDT", "BUY", 0.0129, 90000.19)
    assert placed_qs[-1]["quantity"] == ["0.012"]
    assert placed_qs[-1]["price"] == ["90000.1"]

    # 行情暴跌至 75,000，新建客户端实例读取持久化成本，avg_price 仍必须为 90000.1 而非 75000！
    current_book_px[0] = 75000.0
    bn2 = BinanceSpotClient(api_key="k", api_secret="s", transport=_bn_tr, cost_basis_path=cb_bn_path)
    bn2.quotes(["BTCUSDT"])
    _, _, pos_map = bn2.account_snapshot()
    assert pos_map["BTCUSDT"].avg_price == pytest.approx(90000.1)
    assert pos_map["BTCUSDT"].market_value == pytest.approx(0.012 * 75000.0, rel=1e-3)

    # 若无本地成本文件，自动通过 /api/v3/myTrades 对账还原 88500.0
    enable_my_trades[0] = True
    bn3 = BinanceSpotClient(api_key="k", api_secret="s", transport=_bn_tr, cost_basis_path=tmp_path / "fresh_cb.json")
    bn3.quotes(["BTCUSDT"])
    _, _, pos_reconciled = bn3.account_snapshot()
    assert pos_reconciled["BTCUSDT"].avg_price == pytest.approx(88500.0)

    # Bybit 现货：wallet-balance avgPrice 为 "0" 时，使用本地持久化成本还原而非 last_price
    cb_by_path = tmp_path / "by_cost_basis.json"
    atomic_write_json(cb_by_path, {"ETHUSDT": {"avg_price": 3100.0, "quantity": 0.5}})

    def _by_tr(_m: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        if "/v5/market/tickers" in url:
            return {"retCode": 0, "result": {"list": [{"symbol": "ETHUSDT", "bid1Price": "2599", "ask1Price": "2601", "lastPrice": "2600"}]}}
        return {
            "retCode": 0,
            "result": {"list": [{"coin": [{"coin": "ETH", "walletBalance": "0.5", "avgPrice": "0", "usdValue": "1300", "borrowAmount": "0"}]}]},
        }

    bys = BybitSpotClient(api_key="k", api_secret="s", transport=_by_tr, cost_basis_path=cb_by_path)
    bys.quotes(["ETHUSDT"])
    _, _, by_pos = bys.account_snapshot()
    assert by_pos["ETHUSDT"].avg_price == pytest.approx(3100.0)

    # Schwab < $1.00 与 >= $1.00 价格/数量精度在 SchwabClient 与 LiveBroker 完全一致
    submitted_specs: list[dict[str, Any]] = []

    class _Resp:
        status_code = 201
        headers = {"Location": "https://api.schwabapi.com/trader/v1/accounts/H1/orders/7701"}

        def json(self) -> Any:
            return {}

    class _JsonResp:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, data: Any) -> None:
            self._data = data

        def json(self) -> Any:
            return self._data

    class _RawSchwab:
        def __init__(self) -> None:
            self.working: list[dict[str, Any]] = []

        def get_account_numbers(self):
            return _JsonResp([{"accountNumber": "123", "hashValue": "H1"}])

        def get_account(self, _h: str, fields=None):
            return _JsonResp({"securitiesAccount": {"currentBalances": {"cashAvailableForTrading": 5000.0}, "positions": []}})

        def get_orders_for_account(self, _h: str, **kwargs: Any):
            return _JsonResp(list(self.working))

        def get_order(self, _oid: str, _h: str):
            return _JsonResp({"status": "WORKING", "filledQuantity": 0.0})

        def place_order(self, _h: str, spec: dict[str, Any]):
            submitted_specs.append(spec)
            leg = spec["orderLegCollection"][0]
            self.working.append(
                {
                    "orderId": 7701,
                    "status": "WORKING",
                    "quantity": leg["quantity"],
                    "filledQuantity": 0.0,
                    "price": float(spec["price"]),
                    "enteredTime": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000"),
                    "orderLegCollection": [leg],
                }
            )
            return _Resp()

    raw_sc = _RawSchwab()
    sc = SchwabClient(client_factory=lambda: raw_sc, rate_limiter=RateLimiter(1000.0), sleep_fn=lambda _s: None)
    lb = LiveBroker(sc, ledger_path=tmp_path / "schwab_live.json")
    oid_sub = lb.submit_limit("SNDL", "BUY", 12.34567, 0.54329)
    assert oid_sub == "7701"
    assert submitted_specs[-1]["price"] == "0.5432"
    assert submitted_specs[-1]["orderLegCollection"][0]["quantity"] == 12.3456
    assert lb._ledger["pending_orders"]["7701"]["limit_price"] == 0.5432
    assert lb._ledger["pending_orders"]["7701"]["quantity"] == 12.3456

    assert sc.place_limit("H1", "AAPL", "BUY", 3.12346, 189.456) == "7701"
    assert submitted_specs[-1]["price"] == "189.45"
    assert submitted_specs[-1]["orderLegCollection"][0]["quantity"] == 3.1234
    assert sc.place_limit("H1", "AAPL", "SELL", 3.12346, 189.456) == "7701"
    assert submitted_specs[-1]["price"] == "189.46"
    assert submitted_specs[-1]["orderLegCollection"][0]["quantity"] == 3.1234
    assert sc.place_limit("H1", "AAPL", "BUY", 3.1235, 189.46) == "7701"
    assert submitted_specs[-1]["price"] == "189.46"
    assert submitted_specs[-1]["orderLegCollection"][0]["quantity"] == 3.1235


def test_fix6_runner_live_lock_unified_crypto_lock_isolated_sell_errors_and_bybit_uta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, automatic_history
) -> None:
    """Fix 6: Live 单实例锁 + 统一加密模拟锁 + 单标的 SELL 抛错不阻断其余保护性出场 + Bybit UTA 安全容错。"""
    import quant_system.engine.runner as runner_mod

    monkeypatch.setattr(runner_mod, "LIVE_DIR", tmp_path / "live_locks")
    monkeypatch.setattr(runner_mod, "PAPER_LOCK_PATH", tmp_path / "paper_locks" / "paper.lock")

    # 1) Live 锁路径与单实例互斥拦截
    live_lock = resolve_runner_lock_path("live", "schwab", is_crypto_track=False)
    assert live_lock == tmp_path / "live_locks" / "live_schwab.lock"
    held = _acquire_single_instance_lock(live_lock)
    assert held is not None
    try:
        from types import SimpleNamespace

        monkeypatch.setattr(runner_mod, "default_secrets_path", lambda: tmp_path / "demo.json")
        monkeypatch.setattr(runner_mod, "get_vault_for_secrets_path", lambda _: SimpleNamespace(
            is_enrolled=lambda: True, status=lambda: {"sealed": False},
        ))
        rc = run_engine("live", once=True, venue="schwab", strategy="core_index")
        assert rc == 2
    finally:
        _release_single_instance_lock(held)

    # 2) runner.run 与 run_crypto_paper_daemon 加密模拟盘锁路径完全一致
    runner_cry_lock = resolve_runner_lock_path("paper", "binance", is_crypto_track=True)
    daemon_cry_lock = crypto_runner.crypto_paper_lock_path("binance", base_lock_path=runner_mod.PAPER_LOCK_PATH)
    assert runner_cry_lock == daemon_cry_lock == (tmp_path / "paper_locks" / "paper_binance.lock")

    # 3) TradingRunner 单笔 SELL 出场抛 BrokerError 时记录日志并继续执行其余标的保护性 SELL
    now_et = datetime(2026, 11, 25, 15, 30, tzinfo=timezone.utc)

    class _PartialFailBroker:
        def __init__(self) -> None:
            self.sell_attempts: list[str] = []

        def cash(self) -> float:
            return 5_000.0

        def available_cash(self) -> float:
            return 5_000.0

        def positions(self) -> dict[str, Position]:
            return {
                "AAPL": Position(symbol="AAPL", quantity=10.0, avg_price=200.0, market_value=1800.0),
                "MSFT": Position(symbol="MSFT", quantity=8.0, avg_price=400.0, market_value=2880.0),
            }

        def open_orders(self) -> list[OpenOrder]:
            return []

        def fills(self) -> list[dict]:
            return []

        def stopped_out_symbols(self) -> set[str]:
            return set()

        def sync(self, _quotes=None) -> None:
            pass

        def submit_limit(self, symbol: str, side: str, qty: float, limit_price: float) -> str:
            self.sell_attempts.append(symbol)
            if symbol == "AAPL":
                raise BrokerError("rejected", "AAPL temporary trading halt")
            return f"ord-{symbol}"

    class _CrashMarket:
        def quotes(self, symbols) -> dict[str, Quote]:
            return {
                "AAPL": Quote(symbol="AAPL", bid=179.9, ask=180.1, last=180.0, timestamp=now_et),
                "MSFT": Quote(symbol="MSFT", bid=359.9, ask=360.1, last=360.0, timestamp=now_et),
                "SPY": Quote(symbol="SPY", bid=500.0, ask=500.1, last=500.0, timestamp=now_et),
            }

        def minute_bars(self, symbol: str, start: datetime, end: datetime) -> list[Bar]:
            return []

        def daily_bars(self, symbol: str, start: datetime | None = None, end: datetime | None = None, *, days: int = 400) -> list[Bar]:
            return []

    pf_broker = _PartialFailBroker()
    cfg = settings_for_strategy("intraday", mode="paper")
    tr = TradingRunner(
        mode="paper",
        broker=pf_broker,
        market_client=_CrashMarket(),
        risk_filter=LLMRiskFilter(None, settings=cfg, enabled=False),
        settings=cfg,
        journal=Journal(tmp_path / "jlogs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "NO_KS",
        swing_state_path=tmp_path / "swing.json",
        alpha_state_path=tmp_path / "alpha.json",
        clock=lambda: now_et,
    )
    st = tr.run_cycle(force_active=True)
    assert pf_broker.sell_attempts == ["AAPL", "MSFT"]
    assert st["consecutive_errors"] >= 1
    assert "AAPL" in st["last_error"]

    # 4) Bybit UTA 已有其他仓位或切逐仓被拒时，必须 Fail-Closed 抛 BrokerError('rejected') 拒绝静默全仓下单
    uta_calls: list[str] = []

    def _uta_existing_pos_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        path = urllib.parse.urlparse(url).path
        uta_calls.append(path)
        if path == "/v5/position/switch-isolated":
            return {"retCode": 100028, "retMsg": "Unified account is forbidden"}
        if path == "/v5/position/list":
            return {"retCode": 0, "result": {"list": [{"symbol": "BTCUSDT", "size": "0.25", "side": "Buy"}]}}
        if path == "/v5/account/set-margin-mode":
            raise AssertionError("存在其他持仓时严禁调用账户级 set-margin-mode！")
        return {"retCode": 0, "retMsg": "OK", "result": {}}

    by_uta = BybitOmniAdapter(api_key="k", api_secret="s", transport=_uta_existing_pos_tr)
    with pytest.raises(BrokerError) as uta_err1:
        by_uta.ensure_isolated_and_leverage("SOLUSDT", 5)
    assert uta_err1.value.category == "rejected"
    assert "/v5/account/set-margin-mode" not in uta_calls
    assert "/v5/position/set-leverage" not in uta_calls

    def _uta_reject_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        path = urllib.parse.urlparse(url).path
        if path == "/v5/position/switch-isolated":
            return {"retCode": 100028, "retMsg": "Unified account is forbidden"}
        if path == "/v5/position/list":
            return {"retCode": 0, "result": {"list": []}}
        if path == "/v5/account/set-margin-mode":
            return {"retCode": 110075, "retMsg": "Active orders exist, cannot switch margin mode"}
        return {"retCode": 0, "retMsg": "OK", "result": {}}

    by_uta2 = BybitOmniAdapter(api_key="k", api_secret="s", transport=_uta_reject_tr)
    with pytest.raises(BrokerError) as uta_err2:
        by_uta2.ensure_isolated_and_leverage("SOLUSDT", 5)
    assert uta_err2.value.category == "rejected"
    assert callable(binance_hmac_sha256) and callable(bybit_v5_hmac_sha256)


# =============================================================================
# P0 / P1 Live Execution Safety Regression Suite (FIX-1 ~ FIX-5)
# =============================================================================


def test_fix1_real_omni_perp_adapters_kill_switch_cancel_and_daemon_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, futures_history
) -> None:
    """FIX-1: 全部 7 个真实 omni perp 适配器离线 fake-transport 急停只撤开仓单不撤 reduceOnly；Hyperliquid 显式 fail-closed；daemon 持续重试且用实际 kill path。"""
    from quant_system.prism_core.alpha_x.crypto_runner import (
        cancel_crypto_open_entries_on_kill,
        run_crypto_paper_daemon,
    )
    from quant_system.venues.perps.alt_perps import (
        BitgetOmniAdapter,
        GateIOOmniAdapter,
        HyperliquidOmniAdapter,
        KuCoinOmniAdapter,
    )

    # 1) BinanceOmniAdapter: 只撤非 reduceOnly 单笔 DELETE /fapi/v1/order，绝不调 /fapi/v1/allOpenOrders
    bn_orders = [
        {"symbol": "BTCUSDT", "orderId": 1001, "clientOrderId": "AXBN1", "side": "BUY", "type": "LIMIT", "status": "NEW", "reduceOnly": False, "price": "60000", "origQty": "0.01", "executedQty": "0"},
        {"symbol": "BTCUSDT", "orderId": 1002, "clientOrderId": "PQSL1", "side": "SELL", "type": "STOP_MARKET", "status": "NEW", "reduceOnly": True, "stopPrice": "58000", "origQty": "0.01", "executedQty": "0"},
    ]
    bn_calls: list[tuple[str, str]] = []

    def _bn_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        bn_calls.append((method, p.path))
        if method == "DELETE" and p.path == "/fapi/v1/allOpenOrders":
            raise AssertionError("禁止调用 allOpenOrders 全撤接口误伤 reduceOnly 保护单！")
        if method == "GET" and p.path == "/fapi/v1/openOrders":
            return list(bn_orders)
        if method == "DELETE" and p.path == "/fapi/v1/order":
            qs = urllib.parse.parse_qs(p.query)
            oid = str((qs.get("orderId") or [""])[0])
            bn_orders[:] = [o for o in bn_orders if str(o["orderId"]) != oid]
            return {"symbol": "BTCUSDT", "orderId": int(oid), "status": "CANCELED"}
        return {}

    bn_ad = BinanceOmniAdapter(api_key="k", api_secret="s", transport=_bn_tr)
    res_bn = cancel_crypto_open_entries_on_kill(bn_ad, venue="binance")
    assert res_bn["ok"] is True and res_bn["completed"] is True
    assert res_bn["cancelled_count"] == 1 and res_bn["preserved_reduce_only"] == 1
    assert [o["orderId"] for o in bn_orders] == [1002]
    assert not any(p == "/fapi/v1/allOpenOrders" for _, p in bn_calls)

    # 2) BybitOmniAdapter: 只撤非 reduceOnly POST /v5/order/cancel，绝不调 cancel-all
    by_orders = [
        {"symbol": "ETHUSDT", "orderId": "BY1", "orderLinkId": "AXBY1", "side": "Buy", "orderType": "Limit", "orderStatus": "New", "reduceOnly": False, "price": "3000", "qty": "0.2", "cumExecQty": "0"},
        {"symbol": "ETHUSDT", "orderId": "BY2", "orderLinkId": "PQSL2", "side": "Sell", "orderType": "Market", "orderStatus": "Untriggered", "reduceOnly": True, "price": "2900", "qty": "0.2", "cumExecQty": "0"},
    ]

    def _by_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if "cancel-all" in p.path:
            raise AssertionError("Bybit 禁止调 cancel-all 误伤保护单！")
        if method == "GET" and p.path == "/v5/order/realtime":
            return {"retCode": 0, "retMsg": "OK", "result": {"list": list(by_orders)}}
        if method == "POST" and p.path == "/v5/order/cancel":
            payload = json.loads((body or b"{}").decode("utf-8"))
            oid = str(payload.get("orderId") or "")
            by_orders[:] = [o for o in by_orders if o["orderId"] != oid]
            return {"retCode": 0, "retMsg": "OK", "result": {"orderId": oid}}
        return {"retCode": 0, "retMsg": "OK", "result": {}}

    by_ad = BybitOmniAdapter(api_key="k", api_secret="s", transport=_by_tr)
    res_by = cancel_crypto_open_entries_on_kill(by_ad, venue="bybit")
    assert res_by["ok"] is True and res_by["completed"] is True
    assert res_by["cancelled_count"] == 1 and res_by["preserved_reduce_only"] == 1
    assert [o["orderId"] for o in by_orders] == ["BY2"]

    # 3) OKXOmniAdapter
    ok_orders = [
        {"instId": "SOL-USDT-SWAP", "ordId": "OK1", "clOrdId": "AXOK1", "side": "buy", "ordType": "post_only", "state": "live", "reduceOnly": "false", "px": "150", "sz": "1", "accFillSz": "0"},
        {"instId": "SOL-USDT-SWAP", "ordId": "OK2", "clOrdId": "PQSLOK", "side": "sell", "ordType": "conditional", "state": "live", "reduceOnly": "true", "px": "145", "sz": "1", "accFillSz": "0"},
    ]

    def _ok_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if method == "GET" and p.path == "/api/v5/trade/orders-pending":
            return {"code": "0", "msg": "", "data": list(ok_orders)}
        if method == "POST" and p.path == "/api/v5/trade/cancel-order":
            payload = json.loads((body or b"{}").decode("utf-8"))
            oid = str(payload.get("ordId") or "")
            ok_orders[:] = [o for o in ok_orders if o["ordId"] != oid]
            return {"code": "0", "msg": "", "data": [{"ordId": oid, "sCode": "0", "sMsg": ""}]}
        return {"code": "0", "msg": "", "data": []}

    ok_ad = OKXOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_ok_tr)
    res_ok = cancel_crypto_open_entries_on_kill(ok_ad, venue="okx")
    assert res_ok["ok"] is True and res_ok["completed"] is True
    assert res_ok["cancelled_count"] == 1 and res_ok["preserved_reduce_only"] == 1
    assert [o["ordId"] for o in ok_orders] == ["OK2"]

    # 4) BitgetOmniAdapter
    bg_orders = [
        {"symbol": "BTCUSDT", "orderId": "BG1", "clientOid": "AXBG1", "side": "buy", "tradeSide": "open", "orderType": "limit", "status": "live", "reduceOnly": "NO", "price": "60000", "size": "0.01", "baseVolume": "0"},
        {"symbol": "BTCUSDT", "orderId": "BG2", "clientOid": "PQSLBG", "side": "sell", "tradeSide": "close", "orderType": "limit", "status": "live", "reduceOnly": "YES", "price": "58000", "size": "0.01", "baseVolume": "0"},
    ]

    def _bg_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if method == "GET" and p.path == "/api/v2/mix/order/orders-pending":
            return {"code": "00000", "msg": "success", "data": {"entrustedList": list(bg_orders)}}
        if method == "POST" and p.path == "/api/v2/mix/order/cancel-order":
            payload = json.loads((body or b"{}").decode("utf-8"))
            oid = str(payload.get("orderId") or "")
            bg_orders[:] = [o for o in bg_orders if o["orderId"] != oid]
            return {"code": "00000", "msg": "success", "data": {"orderId": oid}}
        return {"code": "00000", "msg": "success", "data": {}}

    bg_ad = BitgetOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_bg_tr)
    res_bg = cancel_crypto_open_entries_on_kill(bg_ad, venue="bitget")
    assert res_bg["ok"] is True and res_bg["completed"] is True
    assert res_bg["cancelled_count"] == 1 and res_bg["preserved_reduce_only"] == 1
    assert [o["orderId"] for o in bg_orders] == ["BG2"]

    # 5) GateIOOmniAdapter
    gt_orders = [
        {"id": 9001, "contract": "BTC_USDT", "text": "t-AXGT1", "size": 5, "left": 5, "price": "60000", "status": "open", "is_reduce_only": False, "is_close": False},
        {"id": 9002, "contract": "BTC_USDT", "text": "t-PQSLGT", "size": -5, "left": -5, "price": "58000", "status": "open", "is_reduce_only": True, "is_close": True},
    ]

    def _gt_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if method == "GET" and p.path == "/api/v4/futures/usdt/orders":
            return list(gt_orders)
        if method == "DELETE" and p.path.startswith("/api/v4/futures/usdt/orders/"):
            oid = p.path.rsplit("/", 1)[-1]
            gt_orders[:] = [o for o in gt_orders if str(o["id"]) != oid]
            return {"id": int(oid), "status": "finished", "finish_as": "cancelled"}
        return {}

    gt_ad = GateIOOmniAdapter(api_key="k", api_secret="s", transport=_gt_tr)
    res_gt = cancel_crypto_open_entries_on_kill(gt_ad, venue="gateio")
    assert res_gt["ok"] is True and res_gt["completed"] is True
    assert res_gt["cancelled_count"] == 1 and res_gt["preserved_reduce_only"] == 1
    assert [o["id"] for o in gt_orders] == [9002]

    # 6) KuCoinOmniAdapter
    kc_orders = [
        {"id": "KC1", "symbol": "XBTUSDTM", "clientOid": "AXKC1", "side": "buy", "type": "limit", "status": "active", "reduceOnly": False, "closeOrder": False, "price": "60000", "size": 1, "dealSize": 0},
        {"id": "KC2", "symbol": "XBTUSDTM", "clientOid": "PQSLKC", "side": "sell", "type": "limit", "status": "active", "reduceOnly": True, "closeOrder": True, "price": "58000", "size": 1, "dealSize": 0},
    ]

    def _kc_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if method == "GET" and p.path == "/api/v1/orders":
            return {"code": "200000", "data": {"items": list(kc_orders)}}
        if method == "DELETE" and p.path.startswith("/api/v1/orders/"):
            oid = p.path.rsplit("/", 1)[-1]
            kc_orders[:] = [o for o in kc_orders if o["id"] != oid]
            return {"code": "200000", "data": {"cancelledOrderIds": [oid]}}
        return {"code": "200000", "data": {}}

    kc_ad = KuCoinOmniAdapter(api_key="k", api_secret="s", passphrase="p", transport=_kc_tr)
    res_kc = cancel_crypto_open_entries_on_kill(kc_ad, venue="kucoin")
    assert res_kc["ok"] is True and res_kc["completed"] is True
    assert res_kc["cancelled_count"] == 1 and res_kc["preserved_reduce_only"] == 1
    assert [o["id"] for o in kc_orders] == ["KC2"]

    # 7) HyperliquidOmniAdapter: 无可靠撤单签名链路 -> 显式 fail-closed，绝不静默返回 0/成功，且禁止实盘开仓
    def _hl_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        req = json.loads((body or b"{}").decode("utf-8"))
        if req.get("type") == "frontendOpenOrders":
            return [{"coin": "BTC", "oid": 77, "side": "B", "reduceOnly": False, "limitPx": "60000", "sz": "0.01"}]
        if req.get("type") == "metaAndAssetCtxs":
            return [{"universe": [{"name": "BTC"}]}, [{"markPx": "60000", "funding": "0.0001", "dayNtlVlm": "1000000000"}]]
        return {}

    hl_ad = HyperliquidOmniAdapter(wallet_address="0x" + "1" * 40, transport=_hl_tr)
    res_hl = cancel_crypto_open_entries_on_kill(hl_ad, venue="hyperliquid")
    assert res_hl["ok"] is False and res_hl["completed"] is False and res_hl["unsupported"] is True
    assert res_hl["errors"]

    cfg_hl = _write_rt_cfg(tmp_path / "rt_hl.json", venue="hyperliquid")
    futures_history(venue="hyperliquid")
    res_hl_cycle = crypto_runner.run_alpha_x_cycle(
        venue_id="hyperliquid",
        symbols=["BTCUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_hl,
        secrets_path=tmp_path / "sec_hl.json",
        kill_switch_path=tmp_path / "KS_HL",
        adapter=hl_ad,
        state_path=tmp_path / "hl_state.json",
        attribution_path=tmp_path / "hl_attr.json",
        now=datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc),
    )
    assert res_hl_cycle["execution_mode"] == "paper"
    assert any("禁止实盘开仓" in e for e in res_hl_cycle["live_errors"])

    # 8) run_crypto_paper_daemon 使用实际 kill_switch_path 并在首次撤单报错/返回 0 时持续重试直到成功清空
    custom_ks = tmp_path / "CUSTOM_KILL_SWITCH"
    custom_ks.write_text("kill now\n", encoding="utf-8")
    retry_orders = [
        {"symbol": "BTCUSDT", "orderId": 2001, "clientOrderId": "AXRT1", "side": "BUY", "type": "LIMIT", "status": "NEW", "reduceOnly": False, "price": "60000", "origQty": "0.01", "executedQty": "0"},
        {"symbol": "BTCUSDT", "orderId": 2002, "clientOrderId": "PQSLRT", "side": "SELL", "type": "STOP_MARKET", "status": "NEW", "reduceOnly": True, "stopPrice": "58000", "origQty": "0.01", "executedQty": "0"},
    ]
    cancel_attempts = {"n": 0}

    def _retry_bn_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if method == "GET" and p.path == "/fapi/v1/openOrders":
            return list(retry_orders)
        if method == "DELETE" and p.path == "/fapi/v1/order":
            cancel_attempts["n"] += 1
            if cancel_attempts["n"] <= 3:
                # 模拟第 1 轮全部尝试均瞬断失败 -> 绝不能把 kill_cancelled_this_wait 置 True！
                raise BrokerError("network", "transient cancel timeout")
            qs = urllib.parse.parse_qs(p.query)
            oid = str((qs.get("orderId") or [""])[0])
            retry_orders[:] = [o for o in retry_orders if str(o["orderId"]) != oid]
            return {"symbol": "BTCUSDT", "orderId": int(oid), "status": "CANCELED"}
        return {}

    retry_ad = BinanceOmniAdapter(api_key="k", api_secret="s", transport=_retry_bn_tr)
    sleep_ticks = {"n": 0}

    def _fast_sleep(_s: float) -> None:
        sleep_ticks["n"] += 1
        if sleep_ticks["n"] >= 6:
            raise KeyboardInterrupt()

    monkeypatch.setattr(crypto_runner.time, "sleep", _fast_sleep)
    monkeypatch.setattr(
        crypto_runner,
        "run_alpha_x_cycle",
        lambda **_kw: {
            "state": {"updated_utc": "2026-11-29T12:00:00+00:00", "equity_usd": 100.0, "positions": {}},
            "attribution": {"total_return_pct": 0.0, "closed_trades_count": 0, "win_rate_pct": 0.0, "fees_paid_usd": 0.0},
        },
    )
    monkeypatch.setattr(
        crypto_runner,
        "crypto_paper_lock_path",
        lambda _v: tmp_path / "daemon.lock",
    )
    cfg_daemon = _write_rt_cfg(tmp_path / "rt_daemon.json", crypto_ws_fast_mode=False)
    rc = run_crypto_paper_daemon(
        venue_id="binance",
        interval_seconds=10,
        once=False,
        allow_live_execution=True,
        kill_switch_path=custom_ks,
        runtime_config_path=cfg_daemon,
        adapter=retry_ad,
    )
    assert rc == 0
    # 必须经历首次失败后继续重试，最终成功撤销 2001 且完整保留 reduceOnly 2002
    assert cancel_attempts["n"] >= 4
    assert [o["orderId"] for o in retry_orders] == [2002]


def test_fix2_crypto_timeout_orphan_limit_reconcile_and_no_all_open_orders(tmp_path: Path, futures_history) -> None:
    """FIX-2: 下单前持久化意图并透传确定性 client_order_id；响应超时未成交 LIMIT(positions=0) 按单号查单撤单确认终态才回滚；查单不确定阻断下轮重开；保护单失败绝不调 allOpenOrders。"""
    # 1) Binance 保护单失败回滚分支：绝不调用 /fapi/v1/allOpenOrders，保护账户上已有其他 reduceOnly 单
    existing_sl = {"symbol": "SOLUSDT", "orderId": 999, "clientOrderId": "PQSL_OTHER", "side": "SELL", "type": "STOP_MARKET", "status": "NEW", "reduceOnly": True}
    open_book: list[dict[str, Any]] = [existing_sl]
    bn_paths: list[tuple[str, str]] = []
    seen_entry_cids: list[str] = []

    def _stop_fail_tr(method: str, url: str, _h: dict, _b: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        qs = urllib.parse.parse_qs(p.query)
        bn_paths.append((method, p.path))
        if method == "DELETE" and p.path == "/fapi/v1/allOpenOrders":
            raise AssertionError("保护单失败回滚绝不能调用 /fapi/v1/allOpenOrders！")
        if method == "POST" and p.path == "/fapi/v1/order":
            otype = (qs.get("type") or [""])[0]
            if otype == "LIMIT":
                cid = (qs.get("newClientOrderId") or [""])[0]
                seen_entry_cids.append(cid)
                open_book.append({"symbol": "SOLUSDT", "orderId": 5001, "clientOrderId": cid, "side": "BUY", "type": "LIMIT", "status": "NEW", "reduceOnly": False, "executedQty": "0"})
                return {"orderId": 5001, "clientOrderId": cid, "status": "NEW", "executedQty": "0"}
            if otype == "STOP_MARKET":
                raise BrokerError("rejected", "simulated STOP_MARKET reject")
        if method == "DELETE" and p.path == "/fapi/v1/order":
            oid = (qs.get("orderId") or [""])[0]
            open_book[:] = [o for o in open_book if str(o["orderId"]) != oid]
            return {"orderId": 5001, "status": "CANCELED", "executedQty": "0"}
        if method == "GET" and p.path == "/fapi/v2/positionRisk":
            return [{"symbol": "SOLUSDT", "positionAmt": "0"}]
        return {"code": 200, "msg": "OK"}

    bn_ad = BinanceOmniAdapter(api_key="k", api_secret="s", transport=_stop_fail_tr)
    with pytest.raises(BrokerError):
        bn_ad.place_maker_protected_entry(
            symbol="SOLUSDT",
            side="LONG",
            quantity=1.0,
            leverage=5,
            limit_price=150.0,
            stop_price=145.0,
            client_order_id="AXFIXEDCID001",
        )
    assert seen_entry_cids == ["AXFIXEDCID001"]
    assert not any(path == "/fapi/v1/allOpenOrders" for _, path in bn_paths)
    assert [o["orderId"] for o in open_book] == [999]

    # 2) 开仓响应超时但交易所已受理未成交 LIMIT (positions=[]): 必须按 client_order_id 查单+精准撤开仓单+确认终态后才回滚
    class _TimeoutOrphanLimitAdapter(_ConfigurablePerpAdapter):
        def __init__(self, *, uncertain_query: bool = False) -> None:
            super().__init__()
            self.uncertain_query = uncertain_query
            self.remote_orders: list[dict[str, Any]] = [
                {"symbol": "SOLUSDT", "order_id": "SL900", "client_order_id": "PQSL900", "side": "SELL", "type": "STOP_MARKET", "status": "NEW", "reduce_only": True, "reduceOnly": True},
            ]
            self.status_queries: list[str] = []
            self.cancelled_ids: list[str] = []
            self.persisted_before_send: bool = False
            self.state_file_ref: Path | None = None

        def place_maker_protected_entry(self, **kwargs: Any) -> dict[str, Any]:
            self.entry_calls.append(kwargs)
            cid = str(kwargs.get("client_order_id") or "")
            assert cid, "必须向适配器传入确定性 client_order_id"
            if self.state_file_ref and self.state_file_ref.is_file():
                disk_st = json.loads(self.state_file_ref.read_text(encoding="utf-8"))
                pend = (disk_st.get("pending_live_intents") or {}).get("SOLUSDT") or {}
                self.persisted_before_send = (pend.get("status") == "SUBMITTING" and pend.get("client_order_id") == cid)
            # 模拟交易所已受理 LIMIT 单（未成交 -> positions 仍为空），但响应超时！
            self.remote_orders.append({
                "symbol": "SOLUSDT",
                "order_id": "LIM7001",
                "client_order_id": cid,
                "quantity": kwargs["quantity"],
                "price": kwargs["limit_price"],
                "filled_quantity": 0.,
                "side": "BUY",
                "type": "LIMIT",
                "status": "NEW",
                "reduce_only": False,
                "reduceOnly": False,
            })
            raise TimeoutError("simulated read timeout after exchange accepted LIMIT")

        def get_entry_order_status(self, symbol: str, *, order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
            self.status_queries.append(str(client_order_id or order_id or ""))
            if self.uncertain_query:
                raise BrokerError("network", "order status endpoint unreachable")
            for o in self.remote_orders:
                if (client_order_id and o["client_order_id"] == client_order_id) or (order_id and o["order_id"] == order_id):
                    return {**o, "found": True, "terminal": o["status"] in {"FILLED", "CANCELED", "EXPIRED", "REJECTED"}}
            if order_id and order_id in self.cancelled_ids:
                return {**self.cancelled_entry, "found": True, "terminal": True, "status": "CANCELED"}
            return {"found": False, "terminal": False, "status": "NOT_FOUND"}

        def list_open_orders(self, symbol: str | None = None) -> list[dict[str, Any]]:
            # 开仓前查单正常，超时后才中断，确保仍走到已受理但无回执的路径。
            if self.uncertain_query and self.entry_calls:
                raise BrokerError("network", "open orders unreachable")
            return list(self.remote_orders)

        def cancel_open_entry_order(self, symbol: str, *, order_id: str | None = None, client_order_id: str | None = None) -> dict[str, Any]:
            self.cancelled_ids.append(str(order_id or client_order_id or ""))
            self.cancelled_entry = next(o for o in self.remote_orders if o["order_id"] == order_id)
            self.remote_orders[:] = [
                o for o in self.remote_orders
                if not ((order_id and o["order_id"] == order_id) or (client_order_id and o["client_order_id"] == client_order_id))
            ]
            return {"symbol": symbol, "order_id": str(order_id or ""), "client_order_id": str(client_order_id or ""), "status": "CANCELED"}

    cfg_p = _write_rt_cfg(tmp_path / "rt_fix2.json")
    st_p = tmp_path / "fix2_state.json"
    ad_ok = _TimeoutOrphanLimitAdapter(uncertain_query=False)
    ad_ok.state_file_ref = st_p
    res1 = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KS",
        adapter=ad_ok,
        state_path=st_p,
        attribution_path=tmp_path / "fix2_attr.json",
        now=datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc),
    )
    assert ad_ok.persisted_before_send is True
    assert len(ad_ok.status_queries) >= 2  # 查单 + 撤后复查终态
    assert "LIM7001" in ad_ok.cancelled_ids
    # 孤儿 LIMIT 已被精准撤销，原有 reduceOnly 保护单 SL900 完整保留，本地状态已干净回滚
    assert [o["order_id"] for o in ad_ok.remote_orders] == ["SL900"]
    assert "SOLUSDT" not in res1["state"]["positions"]
    assert not res1["state"].get("pending_live_intents")

    # 3) 查单不确定时：保留本地未决状态并阻断下一轮重复开仓！
    st_unc = tmp_path / "fix2_uncertain_state.json"
    ad_unc = _TimeoutOrphanLimitAdapter(uncertain_query=True)
    ad_unc.state_file_ref = st_unc
    res_u1 = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KS",
        adapter=ad_unc,
        state_path=st_unc,
        attribution_path=tmp_path / "fix2_unc_attr.json",
        now=datetime(2026, 11, 29, 14, 5, tzinfo=timezone.utc),
    )
    assert len(ad_unc.entry_calls) == 1
    assert res_u1["state"]["pending_live_intents"]["SOLUSDT"]["status"] == "UNKNOWN"
    assert "SOLUSDT" in res_u1["state"]["positions"]

    # 下一轮查单仍不确定：绝对禁止再发第二笔开仓单！
    res_u2 = crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        allow_live_execution=True,
        runtime_config_path=cfg_p,
        secrets_path=tmp_path / "sec.json",
        kill_switch_path=tmp_path / "KS",
        adapter=ad_unc,
        state_path=st_unc,
        attribution_path=tmp_path / "fix2_unc_attr.json",
        now=datetime(2026, 11, 29, 14, 10, tzinfo=timezone.utc),
    )
    assert len(ad_unc.entry_calls) == 1  # 严禁重复开仓！
    assert res_u2["state"]["pending_live_intents"]["SOLUSDT"]["status"] == "UNKNOWN"


def test_fix3_live_broker_sync_never_settles_working_or_unknown_after_15s(tmp_path: Path) -> None:
    """FIX-3: LiveBroker.sync 超过 15s（如 120s）后 WORKING 或查单异常挂单绝不得被结算删除，且持续阻断同标的二次 BUY。"""
    from quant_system.broker.live_broker import LiveBroker
    from quant_system.config import Settings
    from quant_system.risk.gate import OrderIntent, Rejected, RiskState, check_order

    now_ref = [datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)]

    class _LeakyOpenOrdersClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.status: tuple[str, float] | Exception = ("WORKING", 0.0)
            self.place_calls = 0

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H1", 20_000.0, {}

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            # 故意漏掉挂单（模拟缓存/接口漏单）
            return []

        def get_order_status(self, _h: str, _oid: str) -> tuple[str, float]:
            if isinstance(self.status, Exception):
                raise self.status
            return self.status

        def place_limit(self, _h: str, _sym: str, _side: str, _qty: float, _px: float, **_kw: Any) -> str:
            self.place_calls += 1
            return f"OID-{self.place_calls}"

    cli = _LeakyOpenOrdersClient()
    lb = LiveBroker(cli, ledger_path=tmp_path / "live_fix3.json", clock=lambda: now_ref[0])
    lb.sync()
    oid1 = lb.submit_limit("SPY", "BUY", 5.0, 500.0)
    assert oid1 == "OID-1" and cli.place_calls == 1

    # 1) 推进 120s（远超原 15s 漏洞阈值），状态仍为 WORKING：必须保留 pending 且阻断同标的二次 BUY
    now_ref[0] += timedelta(seconds=120)
    lb.sync()
    assert oid1 in lb._ledger["pending_orders"]  # noqa: SLF001
    assert "SPY" in lb.blocked_symbols()
    assert any(o.order_id == oid1 and o.symbol == "SPY" and o.side == "BUY" for o in lb.open_orders())

    # check_order 与 LiveBroker.submit_limit 均必须拒绝第二张 BUY
    r_state = RiskState(
        now=now_ref[0],
        kill_switch_active=False,
        cash=lb.cash(),
        positions=lb.positions(),
        open_orders=lb.open_orders(),
        orders_today=lb.orders_today(),
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
    )
    dec = check_order(
        OrderIntent(symbol="SPY", side="BUY", quote=Quote("SPY", 499.9, 500.1, 500.0, now_ref[0]), desired_notional=1000.0, reason="dup"),
        r_state,
        Settings(mode="live", universe=("SPY",)),
    )
    assert isinstance(dec, Rejected)
    with pytest.raises(BrokerError) as exc_blk:
        lb.submit_limit("SPY", "BUY", 5.0, 500.0)
    assert exc_blk.value.category == "blocked"
    assert cli.place_calls == 1

    # 2) get_order_status 抛网络异常，再推进 120s：仍必须保留 pending 并持续阻断
    cli.status = BrokerError("network", "get_order timeout")
    now_ref[0] += timedelta(seconds=120)
    lb.sync()
    assert oid1 in lb._ledger["pending_orders"]  # noqa: SLF001
    assert "SPY" in lb.blocked_symbols()

    # 3) 仅当明确返回终态 CANCELED 才允许结算并清除 pending
    cli.status = ("CANCELED", 0.0)
    now_ref[0] += timedelta(seconds=10)
    lb.sync()
    assert oid1 not in lb._ledger["pending_orders"]  # noqa: SLF001
    assert "SPY" not in lb.blocked_symbols()


def test_fix4_us_kill_switch_during_blocking_run_cycle_cancels_within_1s_and_blocks_buy(tmp_path: Path) -> None:
    """FIX-4: KILL 在阻塞中的 run_cycle 期间创建 -> 不依赖 run_cycle 返回在 <=1s 内刷新真实挂单并撤 BUY、保留 SELL，且最终责任层禁止发出新 BUY。"""
    import threading
    import time

    from quant_system.broker.live_broker import LiveBroker
    from quant_system.config import Settings
    from quant_system.engine.journal import Journal
    from quant_system.engine.runner import TradingRunner, enable_kill_switch

    now_et = datetime(2026, 11, 20, 15, 30, tzinfo=timezone.utc)
    buy_cancelled_ev = threading.Event()
    refresh_entered_ev = threading.Event()
    release_refresh_ev = threading.Event()

    class _ThreadSafeFakeSchwab:
        market_track = "us_equity"

        def __init__(self) -> None:
            self._lock = threading.Lock()
            self.orders: list[OpenOrder] = [
                OpenOrder("BUY-STALE-1", "QQQ", "BUY", 2.0, 0.0, 99.5, "WORKING", now_et),
                OpenOrder("SELL-PROT-1", "AAPL", "SELL", 5.0, 0.0, 100.2, "WORKING", now_et),
            ]
            self.positions: dict[str, Position] = {"AAPL": Position("AAPL", 5.0, 100.0, 500.0)}
            self.cancelled: list[str] = []
            self.placed: list[tuple[str, str]] = []
            self.open_orders_calls = 0

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            with self._lock:
                return "H1", 20_000.0, dict(self.positions)

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            with self._lock:
                self.open_orders_calls += 1
                return list(self.orders)

        def get_order_status(self, _h: str, oid: str) -> tuple[str, float]:
            with self._lock:
                if any(o.order_id == oid for o in self.orders):
                    return "WORKING", 0.0
                return "CANCELED", 0.0

        def cancel(self, _h: str, oid: str) -> None:
            with self._lock:
                self.cancelled.append(oid)
                self.orders = [o for o in self.orders if o.order_id != oid]
                if oid == "BUY-STALE-1":
                    buy_cancelled_ev.set()

        def place_limit(self, _h: str, sym: str, side: str, _qty: float, _px: float, **_kw: Any) -> str:
            with self._lock:
                self.placed.append((sym, side))
                return f"LIVE-{len(self.placed)}"

    class _BlockingRiskFilter(LLMRiskFilter):
        def needs_refresh(self, _now: datetime) -> bool:
            return True

        def refresh(self, _symbols: Any, _now: datetime, **_kw: Any) -> dict[str, Any]:
            refresh_entered_ev.set()
            release_refresh_ev.wait(timeout=4.0)
            return {}

        def is_fresh(self, _now: datetime) -> bool:
            return True

        def lights(self) -> dict[str, str]:
            return {"SPY": "green", "QQQ": "green", "AAPL": "green"}

    class _BullMarket:
        def quotes(self, syms: list[str]) -> dict[str, Quote]:
            return {s: Quote(s, 99.99, 100.01, 100.0, now_et) for s in syms}

        def daily_bars(self, sym: str, days: int = 300) -> list[Bar]:
            return _make_breakout_bars(sym, n=120, start=80.0, step=0.2, minutes=1440)

    cli = _ThreadSafeFakeSchwab()
    lb = LiveBroker(cli, ledger_path=tmp_path / "live_fix4.json", clock=lambda: now_et)
    # 故意让本地缓存滞后：不提前把 BUY-STALE-1 同步进 _open_orders，验证撤单前强制刷新真实 open_orders
    ks_path = tmp_path / "KILL_SWITCH"
    cfg = Settings(mode="live", universe=("SPY", "AAPL"), strategy_mode="core_index")
    runner = TradingRunner(
        mode="live",
        broker=lb,
        market_client=_BullMarket(),
        risk_filter=_BlockingRiskFilter(None, settings=cfg, enabled=False),
        settings=cfg,
        journal=Journal(tmp_path / "jlogs"),
        status_path=tmp_path / "status.json",
        kill_switch_path=ks_path,
        swing_state_path=tmp_path / "swing.json",
        alpha_state_path=tmp_path / "alpha.json",
        clock=lambda: now_et,
    )

    cycle_done = threading.Event()
    cycle_out: dict[str, Any] = {}

    def _run() -> None:
        try:
            cycle_out["status"] = runner.run_cycle(force_active=True)
        finally:
            cycle_done.set()

    th = threading.Thread(target=_run, daemon=True)
    th.start()
    assert refresh_entered_ev.wait(timeout=3.0), "run_cycle 应进入阻塞的 LLM refresh"

    # 在 run_cycle 仍处于阻塞态时创建 KILL_SWITCH！
    t0 = time.monotonic()
    enable_kill_switch("mid_cycle_emergency", path=ks_path)
    assert buy_cancelled_ev.wait(timeout=1.0), "KILL_SWITCH 创建后必须在 <=1s 内触发撤销 BUY（不依赖 run_cycle 返回）"
    elapsed = time.monotonic() - t0
    assert elapsed <= 1.0
    assert not cycle_done.is_set(), "撤单应在 run_cycle 返回前就已完成"
    assert cli.cancelled == ["BUY-STALE-1"]
    assert any(o.order_id == "SELL-PROT-1" for o in cli.orders), "保护性 SELL 挂单必须完好保留！"

    # 放行阻塞的 run_cycle：最终责任层重读 KILL_SWITCH 后绝不得发出新 BUY！
    release_refresh_ev.set()
    th.join(timeout=5.0)
    assert cycle_done.is_set()
    assert cycle_out["status"]["consecutive_errors"] == 0
    assert all(side != "BUY" for _sym, side in cli.placed)
    assert cycle_out["status"]["kill_switch"] is True

    # 额外直测最终责任层：即使调用 _execute_intent 时传入旧的 kill_switch_active=False 的 RiskState，仍必须重读磁盘 KILL_SWITCH 拦截 BUY
    from quant_system.risk.gate import OrderIntent, RiskState

    stale_state = RiskState(
        now=now_et,
        kill_switch_active=False,
        cash=20_000.0,
        positions=lb.positions(),
        open_orders=[],
        orders_today=0,
        daily_pnl=0.0,
        llm_fresh=True,
        llm_lights={"SPY": "green"},
    )
    runner._execute_intent(  # noqa: SLF001
        OrderIntent("SPY", "BUY", Quote("SPY", 99.99, 100.01, 100.0, now_et), desired_notional=500.0, reason="stale_state_buy"),
        stale_state,
        now_et,
        stopped_out=False,
    )
    assert all(side != "BUY" for _sym, side in cli.placed)


def test_fix5_us_live_broker_prewrite_intent_unknown_save_error_restart_and_native_cids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FIX-5: 提交前 fsync 预写意图；超时且查单短时看不到保持 UNKNOWN 阻断不重放 POST；_save OSError 立即内存封停；重启 fail-closed 恢复；原生 client_order_id 真实进入请求。"""
    import quant_system.broker.live_broker as live_broker_mod
    from quant_system.broker.live_broker import LiveBroker
    from quant_system.broker.schwab_client import RateLimiter, SchwabClient
    from quant_system.venues.alpaca_client import AlpacaClient
    from quant_system.venues.bitget_client import BitgetSpotClient
    from quant_system.venues.gateio_client import GateIOSpotClient
    from quant_system.venues.ibkr_client import IBKRClient
    from quant_system.venues.kucoin_client import KuCoinSpotClient
    from quant_system.venues.tradier_client import TradierClient

    class _FastLimiter(RateLimiter):
        def acquire(self) -> None:
            return

    class _Resp:
        def __init__(self, status_code: int, payload: Any = None, headers: dict[str, str] | None = None) -> None:
            self.status_code = status_code
            self._payload = payload
            self.headers = headers or {}

        def json(self) -> Any:
            return self._payload

    now_ref = [datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)]
    ledger_p = tmp_path / "schwab_fix5.json"

    class _TimeoutThenVisibleRawSchwab:
        def __init__(self) -> None:
            self.place_calls = 0
            self.placed_specs: list[dict[str, Any]] = []
            self.prewritten_submitting_seen = False
            self.visible_order: dict[str, Any] | None = None
            self.order_visible = False

        def get_account_numbers(self) -> _Resp:
            return _Resp(200, [{"accountNumber": "1234", "hashValue": "HASH5"}])

        def get_account(self, _h: str, *, fields: Any = None) -> _Resp:
            return _Resp(200, {"securitiesAccount": {"currentBalances": {"cashAvailableForTrading": 10_000.0}, "positions": []}})

        def get_orders_for_account(self, _h: str, **_kw: Any) -> _Resp:
            if self.order_visible and self.visible_order is not None:
                return _Resp(200, [self.visible_order])
            return _Resp(200, [])

        def get_order(self, oid: str, _h: str) -> _Resp:
            return _Resp(200, {"orderId": oid, "status": "WORKING", "filledQuantity": 0.0})

        def place_order(self, _h: str, order_spec: dict[str, Any]) -> _Resp:
            self.place_calls += 1
            self.placed_specs.append(order_spec)
            # 1) 验证 SchwabClient 绝不捏造 clientOrderId
            assert "clientOrderId" not in order_spec
            # 2) 验证 POST 发出前磁盘已 fsync 持久化 SUBMITTING 意图
            disk = json.loads(ledger_p.read_text(encoding="utf-8"))
            intents = disk.get("pending_intents") or {}
            self.prewritten_submitting_seen = any(
                rec.get("status") == "SUBMITTING" and rec.get("symbol") == "SPY"
                for rec in intents.values()
            )
            # 交易所实际受理了订单，但响应超时且短时查单看不到！
            now_ref[0] += timedelta(seconds=1)
            self.visible_order = {
                "orderId": "990011",
                "status": "WORKING",
                "quantity": 2.0,
                "filledQuantity": 0.0,
                "price": 500.0,
                "enteredTime": now_ref[0].isoformat(),
                "orderLegCollection": [{"instruction": "BUY", "quantity": 2.0, "instrument": {"symbol": "SPY"}}],
            }
            raise TimeoutError("simulated read timeout after Schwab accepted POST")

    raw = _TimeoutThenVisibleRawSchwab()
    sc = SchwabClient(client_factory=lambda: raw, rate_limiter=_FastLimiter(), sleep_fn=lambda _s: None, clock=lambda: now_ref[0])
    assert sc.supports_native_client_order_id is False
    lb = LiveBroker(sc, ledger_path=ledger_p, clock=lambda: now_ref[0])
    lb.sync()

    # 1) 响应超时且查单短时看不到 -> 不重放 POST，意图标记 UNKNOWN 并阻断同标的再次下单
    with pytest.raises(BrokerError) as exc_net:
        lb.submit_limit("SPY", "BUY", 2.0, 500.0, client_intent_id="PQ-DET-INTENT-1")
    assert exc_net.value.category == "network"
    assert raw.place_calls == 1
    assert raw.prewritten_submitting_seen is True
    assert lb._ledger["pending_intents"]["PQ-DET-INTENT-1"]["status"] == "UNKNOWN"  # noqa: SLF001

    with pytest.raises(BrokerError) as exc_dup:
        lb.submit_limit("SPY", "BUY", 2.0, 500.0, client_intent_id="PQ-DET-INTENT-2")
    assert exc_dup.value.category == "blocked"
    assert raw.place_calls == 1

    # 2) 模拟进程重启遇到未决 UNKNOWN 意图：启动必须 fail-closed；查单仍看不到则持续阻断；查单可见后只读接管不重复 POST
    lb_restart = LiveBroker(sc, ledger_path=ledger_p, clock=lambda: now_ref[0])
    assert lb_restart.is_blocked() is True
    with pytest.raises(BrokerError) as exc_rst_blk:
        lb_restart.submit_limit("AAPL", "BUY", 1.0, 200.0)
    assert exc_rst_blk.value.category == "blocked"
    assert raw.place_calls == 1

    # 交易所订单索引追上变得可见 -> sync 通过只读 find_recent_matching_order 纳管到 pending_orders 且绝不重放 POST
    raw.order_visible = True
    lb_restart.sync()
    assert lb_restart.is_blocked() is False
    assert "990011" in lb_restart._ledger["pending_orders"]  # noqa: SLF001
    assert not lb_restart._ledger["pending_intents"]  # noqa: SLF001
    assert raw.place_calls == 1

    # 3) 收到 order_id 后 _save 抛 OSError -> 必须立即在内存置 blocked=True，且后续全部交易停机
    ledger_err = tmp_path / "save_err.json"

    class _OkOnceClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.place_calls = 0

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H2", 10_000.0, {}

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            return []

        def place_limit(self, _h: str, _s: str, _side: str, _q: float, _p: float, **_kw: Any) -> str:
            self.place_calls += 1
            return "ORD-AFTER-SAVE-FAIL"

    ok_cli = _OkOnceClient()
    lb_err = LiveBroker(ok_cli, ledger_path=ledger_err, clock=lambda: now_ref[0])
    lb_err.sync()

    real_atomic_write = live_broker_mod.atomic_write_json
    write_counter = {"n": 0}

    def _fail_on_post_order_save(path: Path, data: Any) -> None:
        write_counter["n"] += 1
        # 第 1 次写入是 sync()，第 2 次是预写 SUBMITTING，第 3 次是收到 order_id 后落盘 pending_orders -> 抛 OSError！
        if path == ledger_err and write_counter["n"] == 3:
            raise OSError("simulated ENOSPC on post-order ledger save")
        real_atomic_write(path, data)

    monkeypatch.setattr(live_broker_mod, "atomic_write_json", _fail_on_post_order_save)
    with pytest.raises(BrokerError) as exc_save:
        lb_err.submit_limit("MSFT", "BUY", 1.0, 400.0, client_intent_id="PQ-SAVE-ERR-1")
    assert exc_save.value.category == "blocked"
    assert lb_err.is_blocked() is True
    # 若第 4 次补写成功，磁盘也已持久化阻断态
    persisted_err = json.loads(ledger_err.read_text(encoding="utf-8"))
    assert persisted_err["blocked"] is True
    with pytest.raises(BrokerError):
        lb_err.submit_limit("MSFT", "BUY", 1.0, 400.0)
    assert ok_cli.place_calls == 1
    monkeypatch.setattr(live_broker_mod, "atomic_write_json", real_atomic_write)

    # 4) 验证原生支持 client_order_id 的各场馆真实将该值写入 HTTP 请求体（含经由 LiveBroker 透传）
    alp_bodies: list[dict[str, Any]] = []

    def _alp_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if p.path == "/v2/account":
            return {"id": "ALP1", "cash": "10000"}
        if p.path == "/v2/positions":
            return []
        if method == "GET" and p.path == "/v2/orders":
            return []
        if method == "POST" and p.path == "/v2/orders":
            alp_bodies.append(json.loads((body or b"{}").decode("utf-8")))
            return {"id": "alp-ord-1", "status": "new"}
        if method == "GET" and p.path.startswith("/v2/orders/"):
            return {"id": "alp-ord-1", "status": "new", "filled_qty": "0"}
        return {}

    alp = AlpacaClient(api_key="k", api_secret="s", transport=_alp_tr)
    lb_alp = LiveBroker(alp, ledger_path=tmp_path / "alp_live.json", clock=lambda: now_ref[0])  # type: ignore[arg-type]
    lb_alp.submit_limit("NVDA", "BUY", 1.0, 120.0, client_intent_id="PQ-ALP-DET-77")
    assert alp_bodies[0]["client_order_id"] == "PQ-ALP-DET-77"

    ib_bodies: list[dict[str, Any]] = []

    def _ib_tr(method: str, url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        p = urllib.parse.urlparse(url)
        if "/trsrv/stocks" in p.path:
            return {"AAPL": [{"contracts": [{"conid": 265598, "isUS": True}]}]}
        if method == "POST" and "/orders" in p.path:
            ib_bodies.append(json.loads((body or b"{}").decode("utf-8")))
            return [{"order_id": "ib-1"}]
        return {}

    ib = IBKRClient(account_id="U12345", transport=_ib_tr)
    assert ib.place_limit("U12345", "AAPL", "BUY", 1.0, 200.0, client_order_id="PQ-IBKR-DET-88") == "ib-1"
    assert ib_bodies[0]["orders"][0]["cOID"] == "PQ-IBKR-DET-88"

    tr_forms: list[dict[str, list[str]]] = []

    def _tr_tr(method: str, _url: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if method == "POST" and body:
            tr_forms.append(urllib.parse.parse_qs(body.decode("utf-8")))
            return {"order": {"id": "tr-1"}}
        return {}

    tr_cli = TradierClient(access_token="tok", account_id="T1", transport=_tr_tr)
    assert tr_cli.place_limit("T1", "SPY", "BUY", 1.0, 500.0, client_order_id="PQ-TRADIER-99") == "tr-1"
    assert tr_forms[0]["tag"][0] == "PQ-TRADIER-99"

    bg_bodies: list[dict[str, Any]] = []

    def _bg_spot_tr(_m: str, _u: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body:
            bg_bodies.append(json.loads(body.decode("utf-8")))
        return {"code": "00000", "data": {"orderId": "bg-s-1"}}

    bgs = BitgetSpotClient(api_key="k", api_secret="s", passphrase="p", transport=_bg_spot_tr)
    assert bgs.place_limit("BTCUSDT", "BUY", 0.01, 60000.0, client_order_id="PQBGSPOT1") == "bg-s-1"
    assert bg_bodies[0]["clientOid"] == "PQBGSPOT1"

    gt_bodies: list[dict[str, Any]] = []

    def _gt_spot_tr(_m: str, _u: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body:
            gt_bodies.append(json.loads(body.decode("utf-8")))
        return {"id": "gt-s-1"}

    gts = GateIOSpotClient(api_key="k", api_secret="s", transport=_gt_spot_tr)
    assert gts.place_limit("BTCUSDT", "BUY", 0.01, 60000.0, client_order_id="PQGTSPOT1") == "gt-s-1"
    assert gt_bodies[0]["text"] == "t-PQGTSPOT1"

    kc_bodies: list[dict[str, Any]] = []

    def _kc_spot_tr(_m: str, _u: str, _h: dict, body: bytes | None, _t: float) -> Any:
        if body:
            kc_bodies.append(json.loads(body.decode("utf-8")))
        return {"code": "200000", "data": {"orderId": "kc-s-1"}}

    kcs = KuCoinSpotClient(api_key="k", api_secret="s", passphrase="p", transport=_kc_spot_tr)
    assert kcs.place_limit("BTCUSDT", "BUY", 0.01, 60000.0, client_order_id="PQKCSPOT1") == "kc-s-1"
    assert kc_bodies[0]["clientOid"] == "PQKCSPOT1"


def test_p1_7_reconcile_stale_open_orders_skips_intent_placeholders(tmp_path: Path) -> None:
    """P1-7: _reconcile_stale_open_orders 必须跳过 INTENT: 占位单，绝不将其传给 broker.cancel。"""
    from quant_system.config import Settings

    now_t = datetime(2026, 11, 20, 15, 30, tzinfo=timezone.utc)
    old_t = now_t - timedelta(minutes=15)

    class _StubBroker:
        def __init__(self) -> None:
            self.cancelled: list[str] = []

        def open_orders(self) -> list[OpenOrder]:
            return [
                OpenOrder("INTENT:PQ-BUY-1", "SPY", "BUY", 2.0, 0.0, 500.0, "UNKNOWN", old_t),
                OpenOrder("INTENT:PQ-SELL-1", "AAPL", "SELL", 5.0, 0.0, 260.0, "UNKNOWN", old_t),
                OpenOrder("REAL-STALE-BUY", "QQQ", "BUY", 1.0, 0.0, 480.0, "WORKING", old_t),
            ]

        def cancel(self, order_id: str) -> None:
            self.cancelled.append(order_id)

    class _StubMarket:
        pass

    broker = _StubBroker()
    runner = TradingRunner(
        mode="live",
        broker=broker,
        market_client=_StubMarket(),
        settings=Settings(mode="live", universe=("SPY", "QQQ", "AAPL")),
        journal=Journal(tmp_path / "logs_p1_7"),
        status_path=tmp_path / "status.json",
        kill_switch_path=tmp_path / "KS",
        clock=lambda: now_t,
    )
    quotes = {
        "SPY": Quote("SPY", 499.9, 500.1, 500.0, now_t),
        "AAPL": Quote("AAPL", 200.0, 200.2, 200.1, now_t),
        "QQQ": Quote("QQQ", 480.0, 480.2, 480.1, now_t),
    }
    runner._reconcile_stale_open_orders(now_t, quotes)  # noqa: SLF001
    assert broker.cancelled == ["REAL-STALE-BUY"]


def test_p1_14_kill_monitor_loop_backs_off_and_avoids_blocked_delete_storm(tmp_path: Path) -> None:
    """P1-14: _kill_monitor_loop 清空 BUY 后保留 _kill_cancel_verified=True 并退避 >=2.0s；LiveBroker.is_blocked() 下本地残留 pending BUY 绝不触发无限 DELETE 风暴。"""
    from quant_system.config import Settings
    from quant_system.engine.runner import enable_kill_switch

    now_t = datetime(2026, 11, 20, 15, 30, tzinfo=timezone.utc)
    ks_path = tmp_path / "KILL_SWITCH"
    enable_kill_switch("test_backoff", path=ks_path)

    class _BlockedVenueClient:
        market_track = "us_equity"

        def __init__(self) -> None:
            self.venue_orders: list[OpenOrder] = [
                OpenOrder("BUY-STUCK-1", "SPY", "BUY", 2.0, 0.0, 500.0, "WORKING", now_t),
                OpenOrder("SELL-PROT-1", "AAPL", "SELL", 5.0, 0.0, 200.0, "WORKING", now_t),
            ]
            self.cancelled: list[str] = []
            self.refresh_calls = 0

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H1", 20_000.0, {"AAPL": Position("AAPL", 5.0, 200.0, 1000.0)}

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            self.refresh_calls += 1
            return list(self.venue_orders)

        def get_order_status(self, _h: str, _oid: str) -> tuple[str, float]:
            return "CANCELED", 0.0

        def cancel(self, _h: str, oid: str) -> None:
            self.cancelled.append(oid)
            self.venue_orders = [o for o in self.venue_orders if o.order_id != oid]

    cli = _BlockedVenueClient()
    lb = LiveBroker(cli, ledger_path=tmp_path / "blocked_kill.json", clock=lambda: now_t)
    lb.sync()
    # 模拟 LiveBroker 处于 blocked 状态且本地 pending_orders 残留 BUY-STUCK-1
    lb._ledger["pending_orders"]["BUY-STUCK-1"] = {  # noqa: SLF001
        "symbol": "SPY",
        "side": "BUY",
        "quantity": 2.0,
        "limit_price": 500.0,
        "submitted_at": now_t.isoformat(),
    }
    lb._ledger["blocked"] = True  # noqa: SLF001
    lb._ledger["blocked_reason"] = "simulated mismatch"  # noqa: SLF001
    lb._save()  # noqa: SLF001

    runner = TradingRunner(
        mode="live",
        broker=lb,
        market_client=object(),
        settings=Settings(mode="live", universe=("SPY", "AAPL")),
        journal=Journal(tmp_path / "logs_p1_14"),
        status_path=tmp_path / "status.json",
        kill_switch_path=ks_path,
        clock=lambda: now_t,
    )

    waits: list[float] = []

    class _FakeStopEvent:
        def wait(self, timeout: float | None = None) -> bool:
            waits.append(float(timeout or 0.0))
            # 允许循环体执行 3 轮后干净退出
            return len(waits) > 3

    runner._kill_monitor_stop = _FakeStopEvent()  # type: ignore[assignment]  # noqa: SLF001
    runner._kill_monitor_loop(0.15)  # noqa: SLF001

    assert runner._kill_cancel_verified is True  # noqa: SLF001
    # 即使 LiveBroker.is_blocked() 保留了本地 pending_orders["BUY-STUCK-1"]，3 轮监控中也只发 1 次 DELETE！
    assert cli.cancelled == ["BUY-STUCK-1"]
    assert [o.order_id for o in cli.venue_orders] == ["SELL-PROT-1"]
    # 第 1 次初始等待 0.15s，确认清空后后续等待必须退避至 >= 2.0s
    assert waits[0] == pytest.approx(0.15)
    assert all(w >= 2.0 for w in waits[1:])


def test_p1_10_terminal_service_live_order_uses_live_broker_and_validates_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manual_history
) -> None:
    """P1-10: TradingTerminalService 手动美股实盘单必须经 LiveBroker 落共享实盘账本，且非法 limit_price/amount 干净返回 400。"""
    from quant_system.trading_terminal.service import TradingTerminalService

    now_t = datetime(2026, 11, 20, 15, 30, tzinfo=timezone.utc)
    shared_ledger = tmp_path / "shared_live_ledger.json"

    class _FakePermanentVault:
        def status(self) -> dict[str, Any]:
            return {"enrolled": True, "sealed": False, "never_expire": True}

    class _SharedSchwabClient(SchwabClient):
        market_track = "us_equity"

        def __init__(self) -> None:
            super().__init__(client_factory=lambda: None)
            self.positions: dict[str, Position] = {}
            self.open: list[OpenOrder] = []
            self.status: dict[str, tuple[str, float]] = {}
            self.placed: list[tuple[str, str, float, float]] = []

        def account_snapshot(self, _h: str | None = None) -> tuple[str, float, dict[str, Position]]:
            return "H-TERM", 10_000.0, dict(self.positions)

        def open_orders(self, _h: str, now: Any = None) -> list[OpenOrder]:
            return list(self.open)

        def get_order_status(self, _h: str, oid: str) -> tuple[str, float]:
            return self.status.get(oid, ("FILLED", 1.0))

        def place_limit(self, _h: str, sym: str, side: str, qty: float, px: float, **_kw: Any) -> str:
            self.placed.append((sym, side, qty, px))
            oid = f"TERM-LIVE-{len(self.placed)}"
            self.positions[sym] = Position(sym, qty, px, qty * px)
            self.status[oid] = ("FILLED", qty)
            return oid

    shared_cli = _SharedSchwabClient()
    # 自动交易进程先初始化共享实盘账本（初始空仓）
    auto_broker_init = LiveBroker(shared_cli, ledger_path=shared_ledger, clock=lambda: now_t)
    auto_broker_init.sync()

    rt_cfg_path = tmp_path / "rt_cfg.json"
    from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config

    save_runtime_config(UserRuntimeConfig(venue="schwab", live_tradfi_capital_cap_usd=500.0), rt_cfg_path)

    svc = TradingTerminalService(
        runtime_dir=tmp_path / "terminal",
        kill_switch_path=tmp_path / "NO_KILL_SWITCH",
        runtime_config_path=rt_cfg_path,
        security_vault=_FakePermanentVault(),
        live_ledger_path=shared_ledger,
        live_broker_factory=lambda lp: LiveBroker(shared_cli, ledger_path=lp, clock=lambda: now_t),
    )
    sample_raw = {
        "realtime": True,
        "quote": {
            "bidPrice": 133.60,
            "bidSize": 200,
            "askPrice": 133.63,
            "askSize": 100,
            "lastPrice": 133.62,
            "closePrice": 133.00,
            "quoteTime": int(now_t.timestamp() * 1000),
            "securityStatus": "Normal",
        },
        "reference": {"exchangeName": "NASDAQ"},
    }
    monkeypatch.setattr("quant_system.trading_terminal.service._utc_now", lambda: now_t)
    monkeypatch.setattr(svc, "_fetch_schwab_raw_quote", lambda _sym: sample_raw)
    monkeypatch.setattr(
        "quant_system.trading_terminal.service.fetch_market_klines",
        lambda **_kw: {"ok": True, "candles": []},
    )

    # 1) 非法 limit_price / amount 必须返回结构化 400（绝不抛异常成 500）
    for bad_lp in ("not-a-number", float("nan"), float("inf"), -10.0, 0.0, True):
        st_bad, res_bad = svc.submit_order(
            market="tradfi",
            symbol="NVDA",
            side="BUY",
            order_type="LIMIT",
            size_mode="asset",
            amount=1.0,
            limit_price=bad_lp,  # type: ignore[arg-type]
            mode="paper",
        )
        assert st_bad == 400 and res_bad["ok"] is False

    for bad_amt in ("abc", float("nan"), float("inf"), -1.0, 0.0, True):
        st_amt, res_amt = svc.submit_order(
            market="tradfi",
            symbol="NVDA",
            side="BUY",
            order_type="LIMIT",
            size_mode="asset",
            amount=bad_amt,  # type: ignore[arg-type]
            limit_price=133.63,
            mode="paper",
        )
        assert st_amt == 400 and res_amt["ok"] is False

    # 2) 手动美股实盘委托必须走 LiveBroker 并更新共享实盘账本，后续自动交易 sync() 绝不误触发 _block()
    manual_history(svc)
    st_ok, res_ok = svc.submit_order(
        session_check=lambda: True,
        market="tradfi",
        symbol="NVDA",
        side="BUY",
        order_type="LIMIT",
        size_mode="asset",
        amount=0.5,
        limit_price=133.63,
        mode="live",
        live_confirmed=True,
        confirm_symbol="NVDA",
    )
    assert st_ok == 200 and res_ok["ok"] is True
    assert res_ok["result"]["order_id"] == "TERM-LIVE-1"
    assert shared_cli.placed == [("NVDA", "BUY", 0.5, 133.63)]

    persisted = json.loads(shared_ledger.read_text(encoding="utf-8"))
    assert persisted["positions"]["NVDA"] == pytest.approx(0.5)
    assert persisted["blocked"] is False

    # 自动交易进程重新加载共享账本并 sync()：持仓完全一致，绝不 _block()！
    auto_broker_after = LiveBroker(shared_cli, ledger_path=shared_ledger, clock=lambda: now_t)
    auto_broker_after.sync()
    assert auto_broker_after.is_blocked() is False
    assert auto_broker_after.positions()["NVDA"].quantity == pytest.approx(0.5)
