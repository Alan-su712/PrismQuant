"""合约开仓授权只在原配置有效期间可用。全部账户、行情及凭据状态使用离线替身。"""

import json
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from quant_system import runtime_config as config
from quant_system.prism_core.alpha_x import crypto_runner as runner
from test_live_execution_hardening import _ConfigurablePerpAdapter
from test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter


@pytest.fixture
def cycle(tmp_path, monkeypatch, futures_history):
    monkeypatch.setattr(runner, "_PULSE_SHIELDS", {})

    def forbidden(*args, **kwargs):
        pytest.fail("不得加载真实客户端、行情或凭据")

    for name in ("get_secret", "get_omni_adapter", "get_realtime_feed"):
        monkeypatch.setattr(runner, name, forbidden)

    def prepare(strategy="alpha_x", **changes):
        history = futures_history(strategy=strategy)
        cfg = config.UserRuntimeConfig(
            venue="binance", execution_mode="live", live_auto_trade_enabled=True,
            crypto_exec_mode="usdm_futures", crypto_strategy_mode=strategy, dry_run_orders=False,
            futures_leverage=5, futures_live_capital_cap_usd=100.0, crypto_ws_fast_mode=False,
            crypto_risk_profile="micro_challenge",
        )
        adapter = _ConfigurablePerpAdapter()
        symbols = ["SOLUSDT"]
        if strategy == "meta_carry_4h":
            cfg.crypto_risk_profile = "standard"
            cfg.futures_live_capital_cap_usd = 10000.0
            adapter._acct_payload.update(margin_balance_usd=10000.0, available_balance_usd=10000.0)
            market = _FakeMetaCarry4hAdapter(base_time=datetime(2026, 10, 30, 8, 0, tzinfo=timezone.utc))
            market.observed_at = datetime(2026, 11, 29, 10, 2, tzinfo=timezone.utc)
            for key in ("exchange_info", "premium_index", "ticker_24hr", "klines", "observed_at"):
                setattr(adapter, key, getattr(market, key))
            symbols = list(market.exchange_info()["symbols"])
        path = tmp_path / "config.json"
        config.save_runtime_config(replace(cfg, **changes), path)
        return dict(
            venue_id="binance", symbols=symbols, allow_live_execution=True,
            runtime_config_path=path, kill_switch_path=tmp_path / "stop", secrets_path=tmp_path / "unused",
            state_path=tmp_path / "positions.json", attribution_path=tmp_path / "attr.json",
            futures_paper_ledger_path=history, adapter=adapter,
            now=datetime(2026, 11, 29, 10, 2, tzinfo=timezone.utc),
        )

    return prepare


@pytest.mark.parametrize("strategy", ["alpha_x", "meta_carry_4h"])
def test_approved_entry_reaches_adapter(cycle, strategy):
    args = cycle(strategy)
    result = runner.run_alpha_x_cycle(**args)
    assert result["execution_mode"] == "live"
    assert args["adapter"].entry_calls and result["opened"]


@pytest.mark.parametrize("strategy", ["alpha_x", "meta_carry_4h"])
@pytest.mark.parametrize("change", [
    "paper", "disabled", "dry", "venue", "strategy", "product", "scope", "cap",
    "leverage", "leverage_mode", "kill", "cancel_then_restore", "corrupt", "less_history",
])
def test_change_after_intent_cannot_open(cycle, monkeypatch, strategy, change):
    args = cycle(strategy)
    path = args["runtime_config_path"]
    updated = []
    save = runner.ConvexityExecutionFSM.save

    def interrupt(self):
        save(self)
        if not self.state.get("pending_live_intents") or updated:
            return
        updated.append(True)
        patches = {
            "paper": {"execution_mode": "paper"}, "disabled": {"live_auto_trade_enabled": False},
            "dry": {"dry_run_orders": True}, "venue": {"venue": "bybit"},
            "strategy": {"crypto_strategy_mode": "pure_math_cta"}, "product": {"crypto_exec_mode": "spot"},
            "scope": {"crypto_trade_scope": "both"}, "cap": {"futures_live_capital_cap_usd": 1},
            "leverage": {"futures_leverage": 2}, "leverage_mode": {"crypto_leverage_mode": "fixed"},
        }
        if change == "kill":
            args["kill_switch_path"].touch()
        elif change == "corrupt":
            path.write_text("{", encoding="utf8")
        elif change == "less_history":
            args["futures_paper_ledger_path"].write_text("{}", encoding="utf8")
        elif change == "cancel_then_restore":
            previous = config.load_runtime_config(path)
            config.update_runtime_config_atomic(lambda _: patches["paper"], path)
            with pytest.raises(config.RuntimeConfigConflict):
                config.save_runtime_config(previous, path)
            # 即使另一个窗口重新授权，等待中的旧意图也不能复用这份授权。
            config.update_runtime_config_atomic(lambda _: previous, path)
            restored = config.load_runtime_config(path)
            assert restored.execution_mode == "live" and restored.updated_at != previous.updated_at
        else:
            config.update_runtime_config_atomic(lambda _: patches[change], path)

    monkeypatch.setattr(runner.ConvexityExecutionFSM, "save", interrupt)
    result = runner.run_alpha_x_cycle(**args)
    assert updated
    assert not args["adapter"].entry_calls
    state = json.loads(args["state_path"].read_text(encoding="utf8"))
    assert not state["positions"] and not state.get("pending_live_intents")
    assert not result["opened"] and state["execution_mode"] == "live"
    assert state["kill_switch"] is (change == "kill")


@pytest.mark.parametrize("change", ["kill", "paper", "venue", "dry"])
def test_change_while_waiting_for_state_lock(cycle, monkeypatch, change):
    args = cycle()
    original_lock = runner.alpha_x_state_lock
    entered = []

    @contextmanager
    def delayed_lock(path):
        if not entered:
            entered.append(True)
            if change == "kill":
                args["kill_switch_path"].touch()
            else:
                patch = {"paper": {"execution_mode": "paper"}, "venue": {"venue": "bybit"},
                         "dry": {"dry_run_orders": True}}[change]
                config.update_runtime_config_atomic(lambda _: patch, args["runtime_config_path"])
        with original_lock(path):
            yield

    monkeypatch.setattr(runner, "alpha_x_state_lock", delayed_lock)
    result = runner.run_alpha_x_cycle(**args)
    assert entered and not args["adapter"].entry_calls and not result["opened"]
    assert not args["state_path"].exists()


@pytest.mark.parametrize("cfg,request_patch", [
    ({"venue": "bybit"}, {}), ({"venue": "schwab"}, {}), ({"crypto_exec_mode": "spot"}, {}),
    ({"crypto_exec_mode": "carry_arb"}, {}), ({"crypto_trade_scope": "tradfi_perps"}, {}),
    ({}, {"trade_scope": "both"}), ({"crypto_leverage_mode": "fixed"}, {"leverage_override": 7}),
    ({}, {"leverage_mode": "fixed"}), ({}, {"allow_live_execution": "false"}),
    ({}, {"allow_live_execution": 1}), ({"dry_run_orders": True}, {}), ({}, {"allow_live_execution": False}),
])
def test_live_request_must_match_config(cycle, cfg, request_patch):
    args = cycle(**cfg)
    runner.run_alpha_x_cycle(**{**args, **request_patch})
    assert not args["adapter"].entry_calls


def test_mismatched_adapter_cannot_submit(cycle):
    args = cycle()
    adapter = args["adapter"]
    adapter.profile = replace(adapter.profile, venue_id="bybit")
    runner.run_alpha_x_cycle(**args)
    assert not adapter.entry_calls


@pytest.mark.parametrize("missing", [
    "crypto_exec_mode", "crypto_trade_scope", "crypto_leverage_mode", "dry_run_orders",
    "futures_leverage", "futures_live_capital_cap_usd",
    "prediction_live_enabled", "live_tradfi_capital_cap_usd", "live_unlock_all_strategies",
    "strategy_mode", "market_track", "updated_at",
    "crypto_risk_profile", "crypto_maker_only_entry", "futures_max_risk_per_trade_pct",
    "crypto_live_max_dd_stop_pct", "crypto_ws_fast_mode",
])
def test_legacy_defaults_not_new_grants(cycle, missing):
    args = cycle()
    path = args["runtime_config_path"]
    raw = json.loads(path.read_text(encoding="utf8"))
    del raw[missing]
    path.write_text(json.dumps(raw), encoding="utf8")
    runner.run_alpha_x_cycle(**args)
    assert not args["adapter"].entry_calls


@pytest.mark.parametrize("revoke", [False, True])
def test_last_gate_uses_actual_leverage_and_checks_revocation(cycle, monkeypatch, revoke):
    args = cycle()
    seen = []
    check = runner.CryptoLiveGate.check

    def delayed_check(**kwargs):
        result = check(**kwargs)
        seen.append(kwargs["requested_leverage"])
        if len(seen) == 2 and revoke:
            config.update_runtime_config_atomic(lambda _: {"dry_run_orders": True}, args["runtime_config_path"])
        return result

    monkeypatch.setattr(runner.CryptoLiveGate, "check", delayed_check)
    runner.run_alpha_x_cycle(**args)
    assert len(seen) >= 2
    calls = args["adapter"].entry_calls
    if revoke:
        assert not calls
    else:
        assert calls and seen[-1] == calls[0]["leverage"]


@pytest.mark.parametrize("case", ["valid", "other_venue", "spot", "bad_adapter", "dry", "bad_flag"])
def test_fast_channel_never_arms_for_another_account(cycle, case):
    changes = {"other_venue": {"venue": "bybit"}, "spot": {"crypto_exec_mode": "spot"},
               "dry": {"dry_run_orders": True}}
    args = cycle(**changes.get(case, {}))
    args.pop("symbols")
    if case == "bad_flag":
        args["allow_live_execution"] = "false"
    if case == "bad_adapter":
        args["adapter"].profile = replace(args["adapter"].profile, venue_id="bybit")
    result = runner.step_ws_fast_positions(ws_feed=None, **args)
    assert result["live_armed"] is (case == "valid")


@pytest.mark.parametrize("case", ["paper", "wrong_venue", "dry", "bad_state"])
def test_explicit_state_cannot_cross_account_or_mode(cycle, case):
    args = cycle(dry_run_orders=case == "dry")
    state = dict(venue="bybit" if case == "wrong_venue" else "binance",
                 execution_mode="paper" if case == "paper" else "live",
                 wallet_balance_usd=80.0, positions={})
    raw = "{" if case == "bad_state" else json.dumps(state)
    args["state_path"].write_text(raw, encoding="utf8")
    runner.run_alpha_x_cycle(**args)
    assert not args["adapter"].entry_calls
    assert args["state_path"].read_text(encoding="utf8") == raw


@pytest.mark.parametrize("change", ["none", "paper", "venue", "stop", "history"])
def test_fast_channel_rechecks_after_snapshot_wait(cycle, change):
    from types import SimpleNamespace

    args = cycle()
    args.pop("symbols")

    def delayed():
        if change == "paper":
            config.update_runtime_config_atomic(lambda _: {"execution_mode": "paper"}, args["runtime_config_path"])
        if change == "venue":
            config.update_runtime_config_atomic(lambda _: {"venue": "bybit"}, args["runtime_config_path"])
        if change == "stop":
            args["kill_switch_path"].touch()
        if change == "history":
            args["futures_paper_ledger_path"].write_text("{}", encoding="utf-8")
        return {}

    result = runner.step_ws_fast_positions(ws_feed=SimpleNamespace(all_snapshots=delayed), **args)
    assert result["live_armed"] is (change == "none")
    assert not args["adapter"].reduce_calls and not args["adapter"].entry_calls


@pytest.mark.parametrize("strategy", ["meta_carry_4h", "alpha_x"])
@pytest.mark.parametrize("change", ["none", "paper", "dry", "cap", "kill"])
def test_permission_can_be_withdrawn_while_last_gate_is_running(cycle, monkeypatch, strategy, change):
    args = cycle(strategy)
    path = args["runtime_config_path"]
    seen = []
    gate = runner.CryptoLiveGate.check

    def check(**kwargs):
        seen.append(True)
        if len(seen) == 3:
            if change == "kill":
                args["kill_switch_path"].touch()
            elif change != "none":
                patch = {"paper": {"execution_mode": "paper"}, "dry": {"dry_run_orders": True},
                         "cap": {"futures_live_capital_cap_usd": 25}}[change]
                config.update_runtime_config_atomic(lambda _: patch, path)
        return gate(**kwargs)

    monkeypatch.setattr(runner.CryptoLiveGate, "check", check)
    runner.run_alpha_x_cycle(**args)
    assert len(seen) >= 3
    assert bool(args["adapter"].entry_calls) is (change == "none")
