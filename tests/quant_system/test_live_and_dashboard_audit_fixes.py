"""线上 P0/P1/P2 审计修复全链路回归单测（美股开盘、加密 FSM/WS、锁与节流、Dashboard 与下单终端）。"""

from __future__ import annotations

import contextlib
import json
import os
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from quant_system.broker.base import Quote
from quant_system.config import Settings, settings_for_strategy
from quant_system.data.bars import Bar
from quant_system.engine import runner as runner_mod
from quant_system.engine.strategy_executors import compute_swing_targets, execute_swing_intents
from quant_system.risk.gate import Approved, OrderIntent, RiskState, check_order
from quant_system.runtime_config import (
    UserRuntimeConfig,
    apply_developer_overrides_to_settings,
    load_runtime_config,
    save_runtime_config,
    update_runtime_config_atomic,
)


def _dummy_quote(sym: str, px: float, now: datetime) -> Quote:
    return Quote(symbol=sym, bid=px * 0.9995, ask=px * 1.0005, last=px, timestamp=now)


# ---------------------------------------------------------------------------
# 组 1：今晚美股开盘 P0（SHY 满仓、LLM 离线不阻断、宽基残留清理、单标容错、影子盘 1d 校验、sidecar 去重）
# ---------------------------------------------------------------------------


def test_pure_math_cta_defensive_leg_full_cap_and_llm_offline_nonblocking(tmp_path: Path) -> None:
    now = datetime(2026, 6, 15, 14, 30, tzinfo=timezone.utc)
    # 即使 user_config.json 里 llm_enabled=True（本机 Ollama 离线），pure_math_cta 也绝不被 LLM 阻断
    rt = UserRuntimeConfig(
        strategy_mode="pure_math_cta",
        llm_enabled=True,
        risk_overrides={"max_position_pct": 0.03, "max_positions": 50},
    )
    base_cfg = settings_for_strategy("pure_math_cta", mode="paper", capital_usd=10_000.0)
    eff_cfg = apply_developer_overrides_to_settings(base_cfg, rt)

    assert eff_cfg.llm_required is False
    # 残留宽基覆写 (0.03 / 50) 被自动忽略，保留 pure_math_cta 合理单仓上限
    assert eff_cfg.max_position_pct >= 0.30
    assert eff_cfg.max_positions <= 10

    # risk/gate 对 pure_math_cta 防御腿 SHY 放开 100% full_cap，且即使手动传 llm_required=True 也不因 LLM 离线拦截
    forced_llm_cfg = Settings(
        mode="paper",
        strategy_mode="pure_math_cta",
        capital_usd=10_000.0,
        max_position_pct=0.32,
        max_positions=6,
        max_order_notional_usd=10_000.0,
        min_order_notional_usd=10.0,
        defensive_symbol="SHY",
        llm_required=True,
    )
    q_shy = _dummy_quote("SHY", 82.0, now)
    rstate = RiskState(
        cash=10_000.0,
        positions={},
        open_orders=[],
        daily_pnl=0.0,
        orders_today=0,
        kill_switch_active=False,
        llm_fresh=False,
        llm_lights={"SHY": "missing"},
        now=now,
    )
    decision = check_order(
        OrderIntent(symbol="SHY", side="BUY", quote=q_shy, desired_notional=9_800.0, reason="防御满仓"),
        rstate,
        forced_llm_cfg,
    )
    assert isinstance(decision, Approved)

    # execute_swing_intents 在 LLM 离线且 target={"SHY": 1.0} 时同样生成满仓防御买单，不被 32% 或 LLM 拦住
    dummy_runner = SimpleNamespace(
        settings=forced_llm_cfg,
        mode="paper", dry_run_orders=False, market=SimpleNamespace(venue_id="schwab"),
        broker=SimpleNamespace(rebalance_id="synthetic"),
        swing_state_path=tmp_path / "swing_state.json",
        journal=SimpleNamespace(record=lambda *a, **kw: None),
        _read_swing_state=lambda: {},
        _swing_targets=lambda _now, _day, _held: {"SHY": 1.0},
    )
    exits, entries, signals = execute_swing_intents(
        dummy_runner,
        now,
        {"SHY": q_shy},
        {},
        [],
        10_000.0,
        set(),
        llm_lights={"SHY": "missing"},
        llm_fresh=False,
    )
    assert not exits
    assert len(entries) == 1
    assert entries[0][1].symbol == "SHY"
    assert entries[0][1].desired_notional >= 9_900.0
    assert signals["SHY"]["action"] == "BUY"


def test_runtime_config_cleans_broad_overrides_on_strategy_switch_preserving_valid_overrides(tmp_path: Path) -> None:
    cfg_path = tmp_path / "user_config.json"
    # 1) 从 broad_quant_50 切换到 pure_math_cta 时，自动清理残留的宽基覆写 (0.03 / 50)
    save_runtime_config(
        UserRuntimeConfig(
            strategy_mode="broad_quant_50",
            risk_overrides={"max_position_pct": 0.03, "max_positions": 50, "max_spread_bps": 40.0},
        ),
        cfg_path,
    )
    updated = update_runtime_config_atomic(lambda c: setattr(c, "strategy_mode", "pure_math_cta"), cfg_path)
    assert updated.strategy_mode == "pure_math_cta"
    assert "max_position_pct" not in updated.risk_overrides
    assert "max_positions" not in updated.risk_overrides
    assert updated.risk_overrides.get("max_spread_bps") == 40.0

    # 2) 合法的非宽基自定义覆写（如 max_position_pct=0.25, max_positions=6）必须完好保留
    save_runtime_config(
        UserRuntimeConfig(
            strategy_mode="pure_math_cta",
            risk_overrides={"max_position_pct": 0.25, "max_positions": 6},
        ),
        cfg_path,
    )
    reloaded = load_runtime_config(cfg_path)
    assert reloaded.risk_overrides["max_position_pct"] == 0.25
    assert reloaded.risk_overrides["max_positions"] == 6


def test_compute_swing_targets_isolates_single_symbol_daily_bar_error() -> None:
    from quant_system.calendar import is_trading_day

    now = datetime(2026, 6, 15, 14, 30, tzinfo=timezone.utc)
    days = [now - timedelta(days=i) for i in range(259, 0, -1)]
    sessions = [d for d in days if is_trading_day(d.date())][-140:]
    assert len(sessions) == 140
    seen_bars: dict[str, list[Bar]] = {}

    class _FlakyMarket:
        unavailable = True

        def daily_bars(self, sym: str, start: datetime, end: datetime) -> list[Bar]:
            if sym == "BADSYM" and self.unavailable:
                raise RuntimeError("upstream 502")
            return [
                Bar(
                    symbol=sym,
                    timestamp=day,
                    open=100.0,
                    high=101.0,
                    low=99.0,
                    close=100.5,
                    volume=10_000.0,
                )
                for day in sessions
            ]

    from quant_system.strategy import registry as reg_mod

    orig_spec = reg_mod.STRATEGY_REGISTRY["pure_math_cta"]

    def _capture_target(bars: dict, held: list[str]) -> dict[str, float]:
        seen_bars.update(bars)
        return {"NVDA": 0.5}

    dummy_runner = SimpleNamespace(
        settings=Settings(mode="paper", strategy_mode="pure_math_cta", universe=("BADSYM", "NVDA", "MSFT")),
        market=_FlakyMarket(),
        _cache_day="",
        _daily_bars_cache={},
        _target_cache={},
    )
    orig_fn = orig_spec.target_fn
    try:
        reg_mod.STRATEGY_REGISTRY["pure_math_cta"] = SimpleNamespace(
            history_days=260,
            target_fn=_capture_target,
        )
        # 缺一条先暂停。不污染其他标的，也不能把缺失值记成当天的目标。
        assert compute_swing_targets(dummy_runner, now, "2026-06-15", {}) == {}
        assert not seen_bars and not dummy_runner._target_cache
        assert set(dummy_runner._daily_bars_cache) == {("NVDA", "2026-06-15"), ("MSFT", "2026-06-15")}
        dummy_runner.market.unavailable = False
        weights = compute_swing_targets(dummy_runner, now, "2026-06-15", {})
    finally:
        reg_mod.STRATEGY_REGISTRY["pure_math_cta"] = orig_spec
        assert orig_fn is not None

    assert weights == {"NVDA": 0.5}
    assert len(seen_bars["BADSYM"]) == 140
    assert len(seen_bars["NVDA"]) == 140
    assert len(seen_bars["MSFT"]) == 140


def test_tradfi_pure_math_cta_shadow_recipe_requires_1d_and_prefers_live_allocation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from quant_system import paths as paths_mod
    from quant_system.research_os import cta_engine as cta_mod
    from quant_system.strategy.registry import _pure_math_cta_target

    monkeypatch.setattr(paths_mod, "RUNTIME", tmp_path)
    sp_dir = tmp_path / "research_os"
    sp_dir.mkdir(parents=True, exist_ok=True)
    sp_file = sp_dir / "shadow_paper_state.json"

    called_kwargs: list[dict] = []

    def _fake_pipeline(panel, **kwargs):
        called_kwargs.append(dict(kwargs))
        return {
            "ok": True,
            "latest_live_allocation": [{"symbol": "NVDA", "side": "LONG", "weight_pct": 80.0}],
            "latest_sim_allocation": [{"symbol": "AAPL", "side": "LONG", "weight_pct": 80.0}],
        }

    monkeypatch.setattr(cta_mod, "run_pure_math_cta_pipeline", _fake_pipeline)
    t0 = datetime(2026, 1, 1, tzinfo=timezone.utc)
    bars = {
        sym: [
            Bar(symbol=sym, timestamp=t0 + timedelta(days=i), open=100.0, high=101.0, low=99.0, close=100.0 + i, volume=1e5)
            for i in range(45)
        ]
        for sym in ("NVDA", "AAPL")
    }

    # 1) 影子盘是 1h 配方 -> 严禁串给美股日线（保持默认 top_k=4, rebalance_bars=12）
    sp_file.write_text(
        json.dumps({"active": True, "deployed_utc": t0.isoformat(),
                    "recipe": {"market": "tradfi", "interval": "1h", "top_k": 9, "rebalance_bars": 2}}),
        encoding="utf-8",
    )
    w1 = _pure_math_cta_target(bars, [])
    assert called_kwargs[-1]["top_k"] == 4
    assert called_kwargs[-1]["rebalance_bars"] == 12
    # 且优先消费 latest_live_allocation (NVDA) 而非 latest_sim_allocation (AAPL)
    assert "NVDA" in w1 and "AAPL" not in w1

    # 2) 影子盘是 tradfi + 1d 配方 -> 正确继承
    sp_file.write_text(
        json.dumps({"active": True, "deployed_utc": t0.isoformat(),
                    "recipe": {"market": "tradfi", "interval": "1d", "top_k": 3, "rebalance_bars": 15}}),
        encoding="utf-8",
    )
    _pure_math_cta_target(bars, [])
    assert called_kwargs[-1]["top_k"] == 3
    assert called_kwargs[-1]["rebalance_bars"] == 15


def test_runner_skips_crypto_sidecars_when_crypto_paper_running_or_env_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[str] = []
    monkeypatch.setattr(
        runner_mod,
        "_resolve_sidecar_crypto_targets",
        lambda cfg, exclude_venue="", include_idle_existing=True: [("binance", "usdm_futures")],
    )
    monkeypatch.setattr(
        runner_mod,
        "_start_crypto_alpha_x_sidecar",
        lambda *, stop_event, rt_cfg, venue_id=None: launched.append(str(venue_id)) or threading.Thread(),
    )

    # 1) services.json 显示 crypto_paper 正在运行（当前进程 pid 存活）-> 跳过
    svc_file = tmp_path / "services.json"
    svc_file.write_text(
        json.dumps({"schema": 1, "services": {"crypto_paper": {"status": "running", "pid": os.getpid()}}}),
        encoding="utf-8",
    )
    monkeypatch.setattr(runner_mod, "STATUS_PATH", tmp_path / "status.json")
    monkeypatch.delenv("PRISMQUANT_DISABLE_PAPER_SIDECAR", raising=False)
    with contextlib.ExitStack() as st:
        ths = runner_mod._attach_parallel_sidecars(
            st, current_venue="schwab", is_crypto_track=False, rt_cfg=UserRuntimeConfig(venue="schwab")
        )
        assert ths == []
        assert launched == []

    # 2) 即使 services.json 不存在，只要设置 PRISMQUANT_DISABLE_PAPER_SIDECAR=1 -> 也跳过
    svc_file.unlink()
    monkeypatch.setenv("PRISMQUANT_DISABLE_PAPER_SIDECAR", "1")
    with contextlib.ExitStack() as st:
        ths = runner_mod._attach_parallel_sidecars(
            st, current_venue="schwab", is_crypto_track=False, rt_cfg=UserRuntimeConfig(venue="schwab")
        )
        assert ths == []
        assert launched == []


# ---------------------------------------------------------------------------
# 组 2 & 组 4：8h 资金费不丢失 + 跨进程状态锁 + 1s WS CTA 参数对齐 + 净值曲线节流
# ---------------------------------------------------------------------------


def test_funding_slot_not_lost_on_empty_ws_rates_and_ws_uses_cta_params_and_curve_throttle(tmp_path: Path) -> None:
    from quant_system.prism_core.alpha_x.crypto_runner import step_ws_fast_positions
    from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
    from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal

    st_path = tmp_path / "alpha_x_state.json"
    att_path = tmp_path / "attribution.json"
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            crypto_strategy_mode="pure_math_cta",
            crypto_breakeven_r=1.5,
            crypto_trailing_atr_mult=2.0,
            crypto_live_max_dd_stop_pct=18.0,
        ),
        cfg_path,
    )

    t_open = datetime(2026, 6, 15, 7, 50, 0, tzinfo=timezone.utc)
    fsm = ConvexityExecutionFSM(
        "binance",
        state_path=st_path,
        attribution_path=att_path,
        initial_capital_usd=10_000.0,
        breakeven_r=1.5,
    )
    sig = AlphaXSignal(
        symbol="BTCUSDT",
        venue_id="binance",
        regime="CTA_AX_TREND_ALIGN",
        action="LONG",
        conviction=90.0,
        expected_rr=2.6,
        entry_price=50_000.0,
        maker_limit_price=50_000.0,
        stop_price=49_000.0,  # R = 1000
        take_profit_price=53_000.0,
        stop_dist_pct=2.0,
        recommended_leverage=2,
        rationale="test funding & curve",
    )
    op = fsm.try_open_from_signal(sig, leverage_override=2, target_notional_usd=4_000.0, now=t_open)
    assert op["ok"] is True
    slot_before = fsm.state["positions"]["BTCUSDT"]["last_funding_slot"]
    curve_len_after_open = len(fsm.state["equity_curve"])

    # 1) 1s 高频心跳（< 60s 无交易事件）必须原地更新而不是疯狂追加历史点
    for sec in (5, 10, 15, 25, 45):
        fsm.update_positions({"BTCUSDT": 50_050.0 + sec}, now=t_open + timedelta(seconds=sec))
    assert len(fsm.state["equity_curve"]) == curve_len_after_open

    # 超过 60s 后才追加一个新采样点
    fsm.update_positions({"BTCUSDT": 50_100.0}, now=t_open + timedelta(seconds=65))
    assert len(fsm.state["equity_curve"]) == curve_len_after_open + 1

    # 2) 跨过 08:00 UTC 资金费槽位，但未传 funding_rates_pct -> 严禁推进 last_funding_slot
    t_after_8h = datetime(2026, 6, 15, 8, 5, 0, tzinfo=timezone.utc)
    evs_empty = fsm.update_positions({"BTCUSDT": 50_100.0}, funding_rates_pct=None, now=t_after_8h)
    assert not any(e["event"] == "FUNDING_SETTLED" for e in evs_empty)
    assert fsm.state["positions"]["BTCUSDT"]["last_funding_slot"] == slot_before

    # 3) 写入 cta_meta.live_funding_rates_pct 后，1s WS step_ws_fast_positions 在 30h 后演进：
    #    - 必须结算 8h 资金费；
    #    - 在 pure_math_cta 模式下（stale_crypto_hours=0, half_risk_r=None）绝不因 30h 持仓被 TIME_STOP_STALE 误杀，
    #      也绝不因 +1.15R 被旧 Alpha-X 的 HALF_RISK_ARMED 误触发！
    fsm.state["cta_meta"] = {"live_funding_rates_pct": {"BTCUSDT": 0.01}}
    fsm.save()

    t_30h = t_open + timedelta(hours=30)
    now_ms = int(t_30h.timestamp() * 1000)

    class _FakeWs:
        def all_snapshots(self):
            return {"BTCUSDT": {"mark_price": 51_150.0, "last_update_ms": now_ms}}

    ws_res = step_ws_fast_positions(
        "binance",
        _FakeWs(),
        runtime_config_path=cfg_path,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        state_path=st_path,
        attribution_path=att_path,
        now=t_30h,
    )
    ev_names = {e["event"] for e in ws_res["events"]}
    assert "FUNDING_SETTLED" in ev_names
    assert "HALF_RISK_ARMED" not in ev_names
    assert not any(e.get("reason") == "TIME_STOP_STALE" for e in ws_res["events"])


def test_alpha_x_state_lock_reentrant_and_thread_safe(tmp_path: Path) -> None:
    from quant_system.prism_core.alpha_x.execution_fsm import alpha_x_state_lock

    st_path = tmp_path / "alpha_x_state.json"
    st_path.write_text(json.dumps({"counter": 0}), encoding="utf-8")

    # 1) 同线程重入绝不死锁
    with alpha_x_state_lock(st_path):
        with alpha_x_state_lock(st_path):
            assert st_path.with_suffix(".lock").is_file()

    # 2) 多线程并发读改写，加锁后零丢失
    errors: list[Exception] = []

    def _worker():
        try:
            for _ in range(15):
                with alpha_x_state_lock(st_path):
                    data = json.loads(st_path.read_text(encoding="utf-8"))
                    data["counter"] += 1
                    st_path.write_text(json.dumps(data), encoding="utf-8")
        except Exception as err:  # noqa: BLE001
            errors.append(err)

    threads = [threading.Thread(target=_worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert not errors
    assert json.loads(st_path.read_text(encoding="utf-8"))["counter"] == 60


# ---------------------------------------------------------------------------
# 组 7：Dashboard 日志刷屏止血与断连静默返回 P1
# ---------------------------------------------------------------------------


def test_dual_ws_feed_vision_url_and_swallows_websockets_recv_messages_noise() -> None:
    from quant_system.prediction.dual_ws_feed import BINANCE_COMBINED_WS_URL, DualWebSocketFeed

    assert BINANCE_COMBINED_WS_URL == "wss://data-stream.binance.vision/stream"

    forwarded: list[dict] = []

    class _FakeLoop:
        def default_exception_handler(self, ctx: dict) -> None:
            forwarded.append(ctx)

    fake_loop = _FakeLoop()
    # websockets 17.4 握手期 RST 噪声 -> 静默吞掉
    DualWebSocketFeed._loop_exception_handler(
        fake_loop,  # type: ignore[arg-type]
        {"exception": AttributeError("'ClientConnection' object has no attribute 'recv_messages'")},
    )
    assert forwarded == []

    # 正常其他异常 -> 仍正常上报 default_exception_handler
    other_ctx = {"exception": ValueError("real bug")}
    DualWebSocketFeed._loop_exception_handler(fake_loop, other_ctx)  # type: ignore[arg-type]
    assert forwarded == [other_ctx]


def test_dashboard_send_helpers_swallow_client_disconnect_errors() -> None:
    from quant_system.dashboard.server import _Handler

    class _BrokenWFile:
        def __init__(self, exc: Exception) -> None:
            self._exc = exc

        def write(self, _data: bytes) -> int:
            raise self._exc

    for exc_cls in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
        h = object.__new__(_Handler)
        h.close_connection = False
        h.wfile = _BrokenWFile(exc_cls("client closed"))
        h.send_response = lambda _code: None
        h.send_header = lambda _k, _v: None
        h._send_security_headers = lambda: None
        h.end_headers = lambda: None

        h._send_json({"ok": True})
        assert h.close_connection is True
        h.close_connection = False
        h._send_html("<html></html>")
        assert h.close_connection is True
        h.close_connection = False
        h._send_svg(b"<svg/>")
        assert h.close_connection is True
        h.close_connection = False
        h._send_css(b"body{}")
        assert h.close_connection is True
        h.close_connection = False
        h._send_js(b"console.log(1);")
        assert h.close_connection is True


# ---------------------------------------------------------------------------
# 组 8：前后端字段与下单终端 P2
# ---------------------------------------------------------------------------


def test_app_panels_js_uses_alpha_x_not_alpha_x_state() -> None:
    js_path = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard" / "app_panels.js"
    text = js_path.read_text(encoding="utf-8")
    assert "_cryptoOmniCache.alpha_x_state" not in text
    assert "_cryptoOmniCache.alpha_x && _cryptoOmniCache.alpha_x.positions" in text


def test_trading_terminal_route_runtime_dir_and_market_capital_cap(tmp_path: Path, manual_history) -> None:
    from quant_system.dashboard.routes_trading_terminal import _service_for
    from quant_system.trading_terminal.service import TradingTerminalService

    # 1) paper_ledger_path 在 .../paper/ledger.json 时，runtime_dir 必须落在 .../trading_terminal 而非 .../paper/trading_terminal
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            live_tradfi_capital_cap_usd=420.0,
            futures_live_capital_cap_usd=180.0,
        ),
        cfg_path,
    )
    fake_vault = SimpleNamespace(status=lambda: {"enrolled": True, "sealed": False, "unsealed": True})
    srv = SimpleNamespace(
        paper_ledger_path=tmp_path / "paper" / "ledger.json",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        runtime_config_path=cfg_path,
        secrets_path=tmp_path / "secrets.json",
        security_vault=fake_vault,
    )

    svcs: list[TradingTerminalService] = []
    threads = [threading.Thread(target=lambda: svcs.append(_service_for(srv))) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({id(s) for s in svcs}) == 1
    svc = svcs[0]
    assert svc._runtime_dir == (tmp_path / "trading_terminal").resolve()

    # 2) check_live_safety 按市场精准读取 live_tradfi_capital_cap_usd / futures_live_capital_cap_usd
    chk_tf = svc.check_live_safety(market="tradfi", notional_usd=300.0, live_confirmed=True, confirm_symbol="NVDA", symbol="NVDA")
    assert chk_tf["max_order_usd"] == 100.0
    assert not chk_tf["can_trade_live"] and chk_tf["gate_code"] == "MAX_ORDER_CAP_EXCEEDED"
    manual_history(svc)
    assert svc.check_live_safety(market="tradfi", notional_usd=100.0, live_confirmed=True,
                                 confirm_symbol="NVDA", symbol="NVDA")["can_trade_live"]

    chk_cr = svc.check_live_safety(market="crypto", notional_usd=200.0, live_confirmed=True, confirm_symbol="BTCUSDT", symbol="BTCUSDT")
    assert chk_cr["max_order_usd"] == 180.0
    assert chk_cr["can_trade_live"] is False
    assert chk_cr["gate_code"] == "MAX_ORDER_CAP_EXCEEDED"
