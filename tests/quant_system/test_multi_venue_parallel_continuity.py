"""全渠道（嘉信/盈透/币安/Bybit/OKX 永续+现货）零断连双向并行常驻专项测试。"""

from __future__ import annotations

import contextlib
import json
import threading
import time
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.engine import runner as runner_mod
from quant_system.prism_core.alpha_x.execution_fsm import ConvexityExecutionFSM
from quant_system.prism_core.realtime.ws_stream import CryptoRealtimeFeed
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


@pytest.mark.parametrize("venue_id", ["binance", "bybit", "okx"])
def test_ws_stop_then_immediate_start_never_leaves_feed_dead(venue_id: str) -> None:
    """模拟热切换 0ms stop()->start() 竞态：旧线程退出后必须拉起健康新线程，严禁永久断连。"""
    feed = CryptoRealtimeFeed(venue_id, ["BTCUSDT", "ETHUSDT"])
    entered_count = {"n": 0}
    second_entered = threading.Event()

    def _fake_stream_once() -> None:
        entered_count["n"] += 1
        idx = entered_count["n"]
        feed._connected = True
        if idx >= 2:
            second_entered.set()
        # 模拟 sock.recv 周期阻塞，直到 _stop_ev 被置位
        while not feed._stop_ev.is_set():
            time.sleep(0.03)
        feed._connected = False

    feed._connect_and_stream_once = _fake_stream_once  # type: ignore[method-assign]
    try:
        feed.start()
        deadline = time.monotonic() + 2.0
        while entered_count["n"] < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        assert entered_count["n"] == 1
        assert feed._connected is True

        # 关键竞态场景：先非阻塞 stop()，0ms 内立即 start()
        feed.stop(wait=False)
        feed.start()

        assert second_entered.wait(timeout=3.0), f"{venue_id} WS 在 stop->start 竞态下未能重生"
        assert feed._stop_ev.is_set() is False
        assert feed._thread is not None and feed._thread.is_alive()
        assert feed._connected is True
    finally:
        feed.stop(wait=True, timeout=2.0)


def test_all_venue_sidecar_targets_cover_perp_and_spot_across_exchanges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切回嘉信/盈透时自动识别 binance/bybit/okx 永续与现货；切入 binance 时仍守护有持仓的副所。"""
    paper_ledger = tmp_path / "paper" / "ledger.json"
    monkeypatch.setattr(runner_mod, "PAPER_LEDGER_PATH", paper_ledger)

    alpha_paths = {
        "binance": tmp_path / "crypto" / "binance" / "alpha_x_state.json",
        "bybit": tmp_path / "crypto" / "bybit" / "alpha_x_state.json",
        "okx": tmp_path / "crypto" / "okx" / "alpha_x_state.json",
    }
    monkeypatch.setattr("quant_system.paths.crypto_alpha_state_path", lambda v: alpha_paths[v])

    # binance 有永续持仓；okx 有永续持仓；bybit 有现货持仓
    f_bn = ConvexityExecutionFSM(venue_id="binance", state_path=alpha_paths["binance"])
    f_bn.state["positions"]["ETHUSDT"] = {"symbol": "ETHUSDT", "side": "SHORT", "quantity": 1.0}
    f_bn.save()

    f_okx = ConvexityExecutionFSM(venue_id="okx", state_path=alpha_paths["okx"])
    f_okx.state["positions"]["SOLUSDT"] = {"symbol": "SOLUSDT", "side": "LONG", "quantity": 5.0}
    f_okx.save()

    bybit_spot = tmp_path / "crypto_bybit" / "paper" / "ledger.json"
    bybit_spot.parent.mkdir(parents=True, exist_ok=True)
    bybit_spot.write_text(json.dumps({"positions": {"BTCUSDT": {"quantity": 0.1}}}), encoding="utf-8")

    rt_cfg = UserRuntimeConfig(venue="schwab", crypto_exec_mode="usdm_futures")
    targets_from_tradfi = runner_mod._resolve_sidecar_crypto_targets(rt_cfg, exclude_venue="", include_idle_existing=True)
    assert ("binance", "usdm_futures") in targets_from_tradfi
    assert ("bybit", "spot") in targets_from_tradfi
    assert ("okx", "usdm_futures") in targets_from_tradfi

    # 当主循环位于 binance 时，排除 binance 但继续照看有持仓的 bybit(spot) 与 okx(usdm_futures)
    targets_from_bn = runner_mod._resolve_sidecar_crypto_targets(
        UserRuntimeConfig(venue="binance", crypto_exec_mode="usdm_futures"),
        exclude_venue="binance",
        include_idle_existing=False,
    )
    assert ("binance", "usdm_futures") not in targets_from_bn
    assert ("bybit", "spot") in targets_from_bn
    assert ("okx", "usdm_futures") in targets_from_bn


def test_attach_parallel_sidecars_bidirectional_and_clean_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证双向伴生守护：美股主循环挂载全加密伴生；加密主循环挂载美股+副所伴生；退出时全释放。"""
    launched: list[tuple[str, str]] = []
    stopped_events: list[threading.Event] = []

    def _spawn_dummy(tag: str, vid: str, ev: threading.Event) -> threading.Thread:
        launched.append((tag, vid))
        stopped_events.append(ev)
        t = threading.Thread(target=lambda: ev.wait(2.0), daemon=True)
        t.start()
        return t

    monkeypatch.setattr(
        runner_mod,
        "_resolve_sidecar_crypto_targets",
        lambda cfg, exclude_venue="", include_idle_existing=True: (
            [("okx", "usdm_futures")] if exclude_venue == "binance" else [("binance", "usdm_futures"), ("bybit", "spot")]
        ),
    )
    monkeypatch.setattr(
        runner_mod,
        "_start_tradfi_paper_sidecar",
        lambda *, stop_event, rt_cfg: _spawn_dummy("tradfi", "schwab", stop_event),
    )
    monkeypatch.setattr(
        runner_mod,
        "_start_crypto_alpha_x_sidecar",
        lambda *, stop_event, rt_cfg, venue_id=None: _spawn_dummy("perp", str(venue_id), stop_event),
    )
    monkeypatch.setattr(
        runner_mod,
        "_start_crypto_spot_sidecar",
        lambda *, venue_id, stop_event, rt_cfg: _spawn_dummy("spot", str(venue_id), stop_event),
    )

    # 1) 加密主循环 (binance) -> 挂载美股伴生 + okx 伴生
    with contextlib.ExitStack() as st1:
        ths1 = runner_mod._attach_parallel_sidecars(
            st1,
            current_venue="binance",
            is_crypto_track=True,
            rt_cfg=UserRuntimeConfig(venue="binance"),
        )
        assert len(ths1) == 2
        assert ("tradfi", "schwab") in launched
        assert ("perp", "okx") in launched
    assert all(ev.is_set() for ev in stopped_events)

    # 2) 美股主循环 (schwab) -> 挂载 binance(perp) + bybit(spot)
    launched.clear()
    stopped_events.clear()
    with contextlib.ExitStack() as st2:
        ths2 = runner_mod._attach_parallel_sidecars(
            st2,
            current_venue="schwab",
            is_crypto_track=False,
            rt_cfg=UserRuntimeConfig(venue="schwab"),
        )
        assert len(ths2) == 2
        assert ("perp", "binance") in launched
        assert ("spot", "bybit") in launched
    assert all(ev.is_set() for ev in stopped_events)


@pytest.mark.parametrize("tradfi_venue", ["schwab", "ibkr"])
def test_autopilot_crypto_jobs_stay_active_when_switched_to_schwab_or_ibkr(
    tradfi_venue: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """切回嘉信/盈透时，调度中心 3 项加密只读定时任务不得 skipped 停摆，且严禁写 Alpha-X 账本。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue=tradfi_venue, crypto_scan_pool="crypto_major"), cfg_p)

    monkeypatch.setattr(
        "quant_system.crypto_derivs.omni_scanner.scan_crypto_omni_matrix",
        lambda **kwargs: {"rows": [{"symbol": "BTCUSDT"}, {"symbol": "ETHUSDT"}]},
    )
    monkeypatch.setattr(
        "quant_system.dashboard.kernel_handlers.evaluate_crypto_arb_scan",
        lambda body, default_allow_network=True: {
            "ok": True,
            "arb": {"opportunity_count": 4, "actionable_count": 1, "best_opportunity": {"symbol": "DOGEUSDT", "net_apr_pct": 9.1}},
        },
    )
    monkeypatch.setattr(
        "quant_system.experimental.leverage_ruin_audit.run_leverage_ruin_audit",
        lambda **kwargs: {"ok": True, "symbol": "BTCUSDT"},
    )
    monkeypatch.setattr(
        "quant_system.prism_core.alpha_x.crypto_runner.run_alpha_x_cycle",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("禁止看板进程调用 run_alpha_x_cycle")),
    )

    orch = AutopilotOrchestrator(runtime_config_path=cfg_p, auto_register_defaults=False)
    r_omni = orch._job_crypto_omni_autopilot()
    r_arb = orch._job_crypto_pulse_arb()
    r_lev = orch._job_crypto_lev_audit()

    for res in (r_omni, r_arb, r_lev):
        assert res.get("skipped") is not True
        assert res.get("ok") is True


def test_runner_no_mod3_hot_reload_deadlock_for_2s_strategies() -> None:
    """确保 engine/runner.py 已彻底移除在 loop_seconds=2 时永假的 (sec_i + 1) % 3 == 0 热切换死穴。"""
    src = Path(runner_mod.__file__).read_text(encoding="utf-8")
    assert "(sec_i + 1) % 3 == 0" not in src
    assert "(time.monotonic() - last_reload_check) >= 3.0" in src


def test_hot_reload_lock_handoff_waits_for_sidecar_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """热切换抢锁须等待同进程伴生线程同线程拿放释放锁再接管，且无 RLock 跨线程释放异常。"""
    lp = tmp_path / "paper_binance.lock"
    acquired = threading.Event()
    release_now = threading.Event()

    def _sidecar_lock_holder() -> None:
        fh = runner_mod._acquire_single_instance_lock(lp)
        assert fh is not None
        acquired.set()
        try:
            release_now.wait(timeout=3.0)
            time.sleep(0.2)
        finally:
            runner_mod._release_single_instance_lock(fh)

    t = threading.Thread(target=_sidecar_lock_holder, daemon=True)
    t.start()
    assert acquired.wait(timeout=2.0)

    # 1) 真实跨线程同进程交接：通知伴生线程释放锁 -> 主线程平滑接管且零异常/零警告
    release_now.set()
    fh2 = runner_mod._acquire_lock_with_handoff(lp, is_hot_reload=True)
    assert fh2 is not None
    runner_mod._release_single_instance_lock(fh2)
    t.join(timeout=2.0)

    # 2) 验证非热切换立即拒绝 vs 热切换自动重试直到拿到锁
    attempts = {"n": 0}

    def _flaky_acquire(_p: Path):
        attempts["n"] += 1
        return None if attempts["n"] < 3 else "LOCK_OK"

    monkeypatch.setattr(runner_mod, "_acquire_single_instance_lock", _flaky_acquire)
    assert runner_mod._acquire_lock_with_handoff(lp, is_hot_reload=False) is None
    assert attempts["n"] == 1
    assert runner_mod._acquire_lock_with_handoff(lp, is_hot_reload=True) == "LOCK_OK"
    assert attempts["n"] == 3

