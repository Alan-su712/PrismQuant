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
from quant_system.crypto_derivs.binance_omni_client import BinanceFuturesClient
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
from quant_system.paths import crypto_alpha_state_path
from quant_system.prism_core.alpha_x import crypto_runner
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.prism_core.chronos_kernel import CrossVenuePricingSnapshot
from quant_system.prism_core.exchanges.base import ExchangeProfile, OrderBookImbalance
from quant_system.prism_core.exchanges.binance_adapter import BinanceOmniAdapter
from quant_system.prism_core.exchanges.bybit_adapter import BybitOmniAdapter, bybit_v5_hmac_sha256
from quant_system.prism_core.exchanges.okx_adapter import OKXOmniAdapter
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
        return {"orderId": "live-entry-1", **kwargs}

    def flatten_position(self, symbol: str) -> dict[str, Any]:
        self.flatten_calls.append(symbol)
        if isinstance(self._acct_payload, dict):
            self._acct_payload = {**self._acct_payload, "positions": []}
        return {"symbol": symbol, "closed_orders": [{"status": "FILLED"}]}

    def reduce_position(self, symbol: str, side: str, quantity: float) -> dict[str, Any]:
        self.reduce_calls.append((symbol, side, round(float(quantity), 6)))
        return {"symbol": symbol, "side": side, "quantity": quantity, "status": "FILLED"}


def _write_rt_cfg(path: Path, **overrides: Any) -> Path:
    base = {
        "active_domain": "crypto",
        "venue": "binance",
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
    atomic_write_json(path, base)
    return path


def test_fix1_paper_blocks_silent_live_orders_and_crypto_live_gate(tmp_path: Path) -> None:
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
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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


def test_fix3_ws_fast_path_flattens_orphan_live_and_syncs_partial_tp(tmp_path: Path) -> None:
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
        def __init__(self, px: float) -> None:
            self.px = px

        def all_snapshots(self) -> dict[str, dict[str, Any]]:
            import time as _t

            return {"SOLUSDT": {"mark_price": self.px, "last_update_ms": int(_t.time() * 1000)}}

    ad = _ConfigurablePerpAdapter()
    # 1) 涨至 104.6 (+2.3R >= 2.2R) -> 触发 PARTIAL_TP_40PCT，实盘自动调用 reduce_position 减仓 40%
    r_tp = crypto_runner.step_ws_fast_positions(
        "binance",
        _FakeWSFeed(104.6),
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

    # 2) 随后回落跌破移动止损 (例如跌至 97.5) -> 产生 status=="CLOSED" 事件，WS 快通道立即调 flatten_position！
    r_close = crypto_runner.step_ws_fast_positions(
        "binance",
        _FakeWSFeed(97.5),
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


def test_fix4_idempotent_client_order_ids_all_venues_and_timeout_emergency_flatten(tmp_path: Path) -> None:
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

    # 8) 超时孤儿仓安全对账：place_maker_protected_entry 抛 TimeoutError 且交易所已有成交 -> 立即紧急 flatten_position！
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
    assert ad_timeout_orphan.flatten_calls == ["SOLUSDT"]
    assert any(e.get("event") == "EMERGENCY_FLATTEN_ON_TIMEOUT" for e in res_to["step_events"])
    assert res_to["state"]["positions"] == {}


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
    assert submitted_specs[-1]["price"] == "0.5433"
    assert submitted_specs[-1]["orderLegCollection"][0]["quantity"] == pytest.approx(12.3457)
    assert lb._ledger["pending_orders"]["7701"]["limit_price"] == pytest.approx(0.5433)
    assert lb._ledger["pending_orders"]["7701"]["quantity"] == pytest.approx(12.3457)

    assert sc.place_limit("H1", "AAPL", "BUY", 3.12346, 189.456) == "7701"
    assert submitted_specs[-1]["price"] == "189.46"
    assert submitted_specs[-1]["orderLegCollection"][0]["quantity"] == pytest.approx(3.1235)


def test_fix6_runner_live_lock_unified_crypto_lock_isolated_sell_errors_and_bybit_uta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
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
        rc = run_engine("live", once=True, venue="schwab")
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
    assert st["consecutive_errors"] == 0
    assert "AAPL" in st["last_error"]

    # 4) Bybit UTA 已有其他仓位时绝不强切全局 set-margin-mode，拒绝切换时也优雅降级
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
    uta_res = by_uta.ensure_isolated_and_leverage("SOLUSDT", 5)
    assert uta_res["uta_fallback"] == "existing_positions_preserved"
    assert "/v5/account/set-margin-mode" not in uta_calls
    assert "/v5/position/set-leverage" in uta_calls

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
    uta_res2 = by_uta2.ensure_isolated_and_leverage("SOLUSDT", 5)
    assert "account_mode_switch_rejected" in uta_res2["uta_fallback"]


def test_fix7_no_fake_oi_or_synthetic_depth_and_real_hawkes_snap_wired(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fix 7: 彻底移除 volume_24h * 0.18 假 OI 与伪造深度，并向张量路由器注入真实 hawkes_snap。"""
    from quant_system.prism_core.chronos_kernel.ablation_verifier import _LIVE_TENSOR_ROUTER
    from quant_system.prism_core.chronos_kernel.liquidation_cascade_field import LiquidationCascadeField

    seen_step_oi: list[float] = []
    seen_diag_depths: list[tuple[float, float]] = []
    seen_router_calls: list[dict[str, Any]] = []

    orig_step = LiquidationCascadeField.step_bar_or_tick
    orig_diag = LiquidationCascadeField.diagnose
    orig_route = _LIVE_TENSOR_ROUTER.route

    def _spy_step(self, **kwargs: Any) -> None:
        seen_step_oi.append(float(kwargs["open_interest_usd"]))
        return orig_step(self, **kwargs)

    def _spy_diag(self, **kwargs: Any):
        seen_diag_depths.append((float(kwargs.get("lob_bid_depth_usd", -1.0)), float(kwargs.get("lob_ask_depth_usd", -1.0))))
        return orig_diag(self, **kwargs)

    def _spy_route(feat, **kwargs: Any):
        seen_router_calls.append(kwargs)
        return orig_route(feat, **kwargs)

    monkeypatch.setattr(LiquidationCascadeField, "step_bar_or_tick", _spy_step)
    monkeypatch.setattr(LiquidationCascadeField, "diagnose", _spy_diag)
    monkeypatch.setattr(_LIVE_TENSOR_ROUTER, "route", _spy_route)

    cfg_p = _write_rt_cfg(tmp_path / "rt_paper.json", execution_mode="paper")
    now_t = datetime(2026, 11, 29, 14, 0, tzinfo=timezone.utc)

    # 1) 当 OI 缺失 (0.0) 且盘口缺失 (0.0) 时：绝不伪造 vol_24h*0.18 (90,000,000) 或假深度，跳过 cascade
    crypto_runner._PULSE_SHIELDS.pop("binance", None)
    ad_missing = _ConfigurablePerpAdapter(
        has_creds=False,
        oi_payload={"oi_change_pct": 0.0, "open_interest": 0.0, "open_interest_usd": 0.0},
        l2_book=OrderBookImbalance("SOLUSDT", 0.0, 0.0, 0.0, 0.0, 0.0, 0.0),
    )
    crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        runtime_config_path=cfg_p,
        kill_switch_path=tmp_path / "NO_KS",
        adapter=ad_missing,
        state_path=tmp_path / "m_state.json",
        attribution_path=tmp_path / "m_attr.json",
        now=now_t,
    )
    assert seen_step_oi == []
    assert seen_router_calls[-1]["cascade_diag"] is None
    assert seen_router_calls[-1]["hawkes_snap"] is None
    shield_st = crypto_runner._get_pulse_shield("binance")._get_state("SOLUSDT")
    assert shield_st.last_snapshot is None  # 未注入任何伪造盘口深度

    # 2) 当提供真实 OI (25,000,000) 与真实盘口深度 (150k / 95k) 时：注入真实 OI、真实深度与非空 hawkes_snap
    ad_real = _ConfigurablePerpAdapter(has_creds=False)
    crypto_runner.run_alpha_x_cycle(
        venue_id="binance",
        symbols=["SOLUSDT"],
        runtime_config_path=cfg_p,
        kill_switch_path=tmp_path / "NO_KS",
        adapter=ad_real,
        state_path=tmp_path / "r_state.json",
        attribution_path=tmp_path / "r_attr.json",
        now=now_t + timedelta(minutes=1),
    )
    assert seen_step_oi == [pytest.approx(25_000_000.0)]  # 绝非 500M * 0.18 = 90M！
    assert seen_diag_depths == [(pytest.approx(150_000.0), pytest.approx(95_000.0))]
    assert isinstance(seen_router_calls[-1]["hawkes_snap"], CrossVenuePricingSnapshot)
    assert seen_router_calls[-1]["cascade_diag"] is not None
    # 兼容静默检查签名工具导入
    assert callable(binance_hmac_sha256) and callable(bybit_v5_hmac_sha256)
