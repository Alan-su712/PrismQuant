"""只用内存行情核对四小时收盘信号与实际调仓边界。"""
from datetime import timedelta
from types import SimpleNamespace

import pytest

from quant_system.prism_core.alpha_x import crypto_runner as runner
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config
from tests.quant_system.test_p5_crypto_meta_carry_and_drift import _FakeMetaCarry4hAdapter


@pytest.mark.parametrize("flag,value", [("halted", True), ("suspended", True), ("tradable", False), ("tradable", True)])
@pytest.mark.parametrize("obj", [False, True])
def test_closed_bar_keeps_market_state(flag, value, obj):
    row = dict(t=1680000000, c=100.0, v=20.0)
    row[flag] = value
    bar = runner._coerce_4h_bar_dict(SimpleNamespace(**row) if obj else row)
    assert bar[flag] is value


@pytest.mark.parametrize("change", [
    "absent", "halted", "stale", "future", "invalid", "unknown",
    "missing_close", "zero_close", "all_stale", "conflicting_close", "conflicting_volume",
])
def test_incomplete_target_never_becomes_an_order(tmp_path, monkeypatch, change):
    import quant_system.research_os.institutional_portfolio_engine as engine

    venue = _FakeMetaCarry4hAdapter()
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]
    cfg = tmp_path / "settings.json"
    save_runtime_config(UserRuntimeConfig(
        venue="binance", execution_mode="paper", crypto_strategy_mode="meta_carry_4h",
    ), cfg)
    fetch = venue.klines

    def bars(symbol, *, interval, limit, closed_only=True):
        items = fetch(symbol, interval=interval, limit=limit, closed_only=closed_only)
        if change == "all_stale":
            return items[:-1]
        if change in {"missing_close", "zero_close", "conflicting_close", "conflicting_volume"}:
            last = items[-1]
            items[-1] = {"t": last.timestamp, "v": last.volume}
            if change != "missing_close":
                items[-1]["c"] = 0.0 if change == "zero_close" else last.close
            if change == "conflicting_close":
                items[-1]["close"] = last.close * 2
            if change == "conflicting_volume":
                items[-1]["volume"] = 0
        if symbol == syms[-1]:
            if change == "absent":
                return []
            if change == "stale":
                return items[:-1]
            if change == "halted":
                last = items[-1]
                items[-1] = {"t": last.timestamp, "c": last.close, "v": last.volume, "halted": True}
        return items

    monkeypatch.setattr(venue, "klines", bars)
    if change in {"future", "invalid", "unknown"}:
        def faulty(panel, **kwargs):
            end = panel[syms[0]][-1]["t"]
            weights = {syms[0]: .25, syms[1]: .15}
            if change == "invalid":
                weights[syms[1]] = float("nan")
            if change == "unknown":
                weights["UNKNOWNUSDT"] = .2
            return {"ok": True, "target_weights": weights, "as_of_ts": end + (14400 if change == "future" else 0)}

        monkeypatch.setattr(engine, "compute_live_crypto_meta_carry_weights", faulty)
    report = runner.run_alpha_x_cycle(
        venue_id="binance", symbols=syms, capital_usd=10_000, allow_live_execution=False,
        adapter=venue, state_path=tmp_path / "state.json", attribution_path=tmp_path / "audit.json",
        kill_switch_path=tmp_path / "stop", runtime_config_path=cfg, now=venue.observed_at + timedelta(minutes=1),
    )
    summary = report["meta_carry_summary"]
    assert not summary["ok"] and not summary["rebalanced"] and not summary["target_count"]
    assert not report["state"]["positions"]
