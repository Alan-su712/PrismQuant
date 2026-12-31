"""试验已开始就要计入预算，异常退出不能留下可继承的半成品。"""

import numpy as np
import pytest

from quant_system.research_os import ai_central_dispatcher as dispatcher
from quant_system.research_os import asymmetric_scheduler as factors
from quant_system.research_os import nested_validation as nested
from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS
from quant_system.research_os.data_warehouse import (
    generate_correlated_universe_benchmark, upsert_rich_bars, warehouse_connection,
)


def _bars(n):
    return [dict(t=1600000000 + i*86400, c=100+i, v=1e6, o=99+i, l=98+i, h=101+i)
            for i in range(n)]


@pytest.mark.parametrize("persist", [False, True])
@pytest.mark.parametrize("phase", ["ok", "before", "allocation", "cancel", "total_failed", "child_failed"])
def test_interrupted_batch_counts_once_without_inheriting_draft(tmp_path, monkeypatch, phase, persist):
    path = tmp_path / "trials.json"
    scheduler = factors.AsymmetricFactorScheduler(path)
    opts = dict(training_only=True, interval="1d", allow_incubation=False)
    scheduler.run_asymmetric_cycle(_bars(160), **opts, trial_budget=2)
    saved = scheduler.get_snapshot()
    debits = []

    def stop(*args, **kwargs):
        if phase == "cancel":
            raise KeyboardInterrupt
        raise RuntimeError("模拟中断")

    def debit(n):
        debits.append(n)
        if phase == "total_failed":
            stop()

    if phase in {"allocation", "cancel"}:
        monkeypatch.setattr(factors, "_compute_dynamic_budgets", stop)
    elif phase == "before":
        monkeypatch.setattr(factors, "extract_microstructure_features", stop)
    elif phase == "child_failed":
        monkeypatch.setattr(factors, "atomic_write_json", stop)
    opts.update(trial_budget=3, persist_memory=persist, charge_trials=debit)
    if phase == "ok":
        result = scheduler.run_asymmetric_cycle(_bars(180), **opts)
        assert result["round_trials_evaluated"] == 3
    else:
        with pytest.raises(KeyboardInterrupt if phase == "cancel" else RuntimeError):
            scheduler.run_asymmetric_cycle(_bars(180), **opts)
    assert debits == ([] if phase == "before" else [3])
    count = 2 if phase in {"before", "total_failed", "child_failed"} else 5
    for obj in (scheduler, factors.AsymmetricFactorScheduler(path)):
        snap = obj.get_snapshot()
        assert snap["effective_trials"] == snap["cumulative_trials"] == count
        if phase == "ok" and persist:
            assert snap["generation"] == 2
        else:
            assert snap["generation"] == saved["generation"] == 1
            assert snap["last_dispatch"] == saved["last_dispatch"]


def test_stop_during_second_trial_counts_only_started_evaluations(tmp_path, monkeypatch):
    path = tmp_path / "trials.json"
    scheduler = factors.AsymmetricFactorScheduler(path)
    evaluate = factors.evaluate_factor_expression
    attempts = []

    def stop(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 2:
            raise KeyboardInterrupt
        return evaluate(*args, **kwargs)

    monkeypatch.setattr(factors, "evaluate_factor_expression", stop)
    with pytest.raises(KeyboardInterrupt):
        scheduler.run_asymmetric_cycle(_bars(160), training_only=True, trial_budget=5)
    restored = factors.AsymmetricFactorScheduler(path).get_snapshot()
    assert restored["generation"] == 0
    assert restored["cumulative_trials"] == restored["effective_trials"] == len(attempts) == 2


@pytest.mark.parametrize("verified", [False, True])
def test_allocation_error_debits_both_ledgers_and_prevents_automatic_retry(tmp_path, monkeypatch, verified):
    db = tmp_path / "proof.duckdb"
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT"], interval="1h", count=180,
    )
    for symbol, bars in panel.items():
        if verified:
            bars = [dict(bar, source="binance_fapi_rich") for bar in bars]
        upsert_rich_bars("crypto", symbol, "1h", bars, db_path=db, source="binance_fapi_rich")
    with warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET available_ts=ts+3601, received_ns=(ts+3601)*1000000000")

    def stop(*args, **kwargs):
        raise RuntimeError("模拟分配中断")

    monkeypatch.setattr(factors, "_compute_dynamic_budgets", stop)
    kwargs = dict(base_dir=tmp_path, warehouse_path=db)
    app = dispatcher.ResearchCentralDispatcher(**kwargs)
    app.update_config({"auto_sync_if_stale": False})
    params = dict(market="crypto", interval="1h", force_sync=False, use_llm=False, trigger="scheduled_autopilot")
    with pytest.raises(RuntimeError, match="模拟分配中断"):
        app.run_cycle_sync(**params)
    restarted = dispatcher.ResearchCentralDispatcher(**kwargs)
    child = factors.AsymmetricFactorScheduler(app.asymmetric_scheduler.ledger_path).get_snapshot()
    assert child["generation"] == 0 and child["cumulative_trials"] > 0
    for key in ("cumulative_trials", "effective_trials"):
        assert restarted._evolution[key] == app._evolution[key] == len(CS_FACTOR_SPECS) + child[key]
    replay = restarted.run_cycle_sync(**params)
    assert replay["idle"] and not replay["evolution"]["promoted"]
    assert replay["evolution"]["cumulative_trials"] == app._evolution["cumulative_trials"]


@pytest.mark.parametrize("interrupt", [False, True])
def test_nested_discovery_charges_each_prefix_once(tmp_path, monkeypatch, interrupt):
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT"], interval="1h", count=240,
    )
    times = np.array([bar["t"] for bar in panel["BTCUSDT"]])
    path = tmp_path / "nested.json"
    scheduler = factors.AsymmetricFactorScheduler(path)
    debits = []

    def stop(*args, **kwargs):
        raise RuntimeError("第二折分配中断")

    with nested.account_nested_trials(debits.append):
        first, _, _ = nested.discover_prefix(panel, times, 180, "crypto", "1h", scheduler, budget=3)
        assert debits == [first["round_trials_evaluated"]] == [3]
        if interrupt:
            monkeypatch.setattr(factors, "_compute_dynamic_budgets", stop)
            with pytest.raises(RuntimeError, match="第二折分配中断"):
                nested.discover_prefix(panel, times, 220, "crypto", "1h", scheduler, budget=4)
        else:
            second, _, _ = nested.discover_prefix(panel, times, 220, "crypto", "1h", scheduler, budget=4)
            assert second["round_trials_evaluated"] == 4
    assert debits == [3, 4]
    snapshot = factors.AsymmetricFactorScheduler(path).get_snapshot()
    assert snapshot["cumulative_trials"] == snapshot["effective_trials"] == 7
    assert snapshot["generation"] == (1 if interrupt else 2)
