"""旧实验不能在变更时序证据或回滚一侧文件后恢复候选资格。"""

import hashlib
import json

import pytest

from quant_system.research_os import ai_central_dispatcher as dispatcher


@pytest.mark.parametrize("location", ["latest_report", "history"])
@pytest.mark.parametrize("key", ["generation", "cumulative_trials", "effective_trials"])
def test_saved_report_is_a_floor_for_trial_counts(tmp_path, location, key):
    counts = {"generation": 2, "cumulative_trials": 46, "effective_trials": 44.5}
    state = {"latest_report": {"evolution": counts}} if location == "latest_report" else {"history": [counts]}
    (tmp_path / "ai_dispatcher_state.json").write_text(json.dumps(state), encoding="utf-8")
    path = tmp_path / "ai_evolution_ledger.json"
    before = json.dumps({**counts, key: counts[key]-1})
    path.write_text(before, encoding="utf-8")
    with pytest.raises(ValueError, match="账本"):
        dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)
    assert path.read_text(encoding="utf-8") == before


@pytest.fixture
def changed_evidence(tmp_path, monkeypatch):
    cls = dispatcher.ResearchCentralDispatcher
    scope = hashlib.sha256(b"tradfi:1d:False").hexdigest()[:16]
    counts = {"generation": 1, "cumulative_trials": 35, "effective_trials": 35.}
    monkeypatch.setattr(cls, "audit_legacy_champions", lambda *a, **k: {})
    disp = cls(base_dir=tmp_path)
    disp._evolution.update(
        **counts, last_data_snapshot_ids={scope: "old"}, last_validation_ids={scope: "oldproof"},
        champions={"tradfi:1d": {"data_snapshot_id": "old"}, "crypto:1h": {"data_snapshot_id": "other"}},
        pending_llm_experiments={scope: {"id": "old_suggestion"}},
    )
    disp._latest_report = {
        "market": "tradfi", "interval": "1d", "data_snapshot_id": "old", "run_id": "first",
        "evolution": dict(counts, promoted=True, champion={"data_snapshot_id": "old"}),
        "cta_optimization": {"passed_oos_gate": True, "scientific_validation_gates": {
            "all_passed": True, "bar_availability": {"verified": True},
        }},
    }
    disp._history = [{"run_id": "first", "passed_oos_gate": True}]
    disp._save_evolution()
    disp._save_state()
    original = disp.state_path.read_bytes()
    monkeypatch.setattr(cls, "_load_blind_panel", lambda *a: None)
    monkeypatch.setattr(cls, "_run_stage1_warehouse", lambda *a, **k: dict(
        synced_flag=False, panel={"SPY": [{"t": 1}]}, panel_meta={}, data_snapshot_id="old",
        rich_info={}, anchor_bars=[{"t": 1}], s1_ms=0, synthetic_data=False, integrity_audit={},
    ))
    monkeypatch.setattr(dispatcher, "check_panel_timing", lambda *a, **kw: {"verified": False, "late": 1})
    return disp, counts, original


def test_revalidation_revokes_old_status_and_inheritance_without_reroll(tmp_path, changed_evidence):
    _, counts, original = changed_evidence
    cls = dispatcher.ResearchCentralDispatcher
    for _ in range(2):
        restored = cls(base_dir=tmp_path)
        res = restored.run_cycle_sync(market="tradfi", interval="1d", force_sync=False,
                                      use_llm=False, trigger="scheduled_autopilot")
        assert res["idle"] and res["requires_revalidation"] and not res["bar_availability"]["verified"]
        for obj in (restored, cls(base_dir=tmp_path)):
            status = obj.get_status()
            report = status["latest_report"]
            assert report["requires_revalidation"]
            assert not report["cta_optimization"]["passed_oos_gate"]
            assert not report["cta_optimization"]["scientific_validation_gates"]["all_passed"]
            assert not report["evolution"]["promoted"] and not report["evolution"]["champion"]
            assert not status["history"][0]["passed_oos_gate"]
            assert set(status["evolution"]["champions"]) == {"crypto:1h"}
            assert not status["evolution"]["pending_llm_experiments"]
            assert all(status["evolution"][k] == v for k, v in counts.items())
            assert obj.state_path.read_bytes() == original


def _revalidate(app):
    return app.run_cycle_sync(market="tradfi", interval="1d", force_sync=False,
                              use_llm=False, trigger="scheduled_autopilot")


@pytest.mark.parametrize("newer", [("B",), ("B", "C")])
@pytest.mark.parametrize("completed", [False, True])
def test_revocation_survives_intervening_snapshots(changed_evidence, tmp_path, monkeypatch, newer, completed):
    app, counts, _ = changed_evidence
    cls = dispatcher.ResearchCentralDispatcher
    source = cls._run_stage1_warehouse
    scope, = app._evolution["last_data_snapshot_ids"]
    seen = []

    class Interrupted(BaseException):
        pass

    def stop(*args, **kwargs):
        seen.append(1)
        raise Interrupted

    monkeypatch.setattr(dispatcher, "run_cross_sectional_momentum_analysis", stop)
    for snapshot in newer:
        monkeypatch.setattr(cls, "_run_stage1_warehouse",
                            lambda *a, **kw: dict(source(*a, **kw), data_snapshot_id=snapshot))
        with pytest.raises(Interrupted):
            _revalidate(app)
        app = cls(base_dir=tmp_path)
        if completed:
            # 模拟同一市场已有更新报告，冠军仍出自更早快照，新提案则有独立归属。
            app._latest_report = dict(market="tradfi", interval="1d", data_snapshot_id=snapshot, run_id=snapshot,
                                      evolution={"promoted": False, "champion": {"data_snapshot_id": "old"}})
            app._history.append(dict(run_id=snapshot, passed_oos_gate=True, data_snapshot_id=snapshot))
            app._evolution["pending_llm_experiments"][scope] = dict(id=snapshot, source_snapshot_id=snapshot)
            app._save_evolution()
            app._save_state()

    spent = counts["cumulative_trials"] + len(newer) * len(dispatcher.CS_FACTOR_SPECS)
    monkeypatch.setattr(cls, "_run_stage1_warehouse", source)
    for _ in range(2):
        app = cls(base_dir=tmp_path)
        result = _revalidate(app)
        assert result["idle"] and result["requires_revalidation"] and not result["evolution"]["promoted"]
        assert result["evolution"]["cumulative_trials"] == spent and len(seen) == len(newer)
        status = app.get_status()
        assert not status["latest_report"]["evolution"]["champion"]
        assert "tested_inputs" not in status["evolution"]
        assert not status["history"][-1]["passed_oos_gate"]
        assert set(status["evolution"]["champions"]) == {"crypto:1h"}
        pending = app._evolution["pending_llm_experiments"]
        if completed:
            assert pending[scope]["id"] == newer[-1] and status["history"][0]["passed_oos_gate"]
        else:
            assert scope not in pending and not status["latest_report"]["evolution"]["promoted"]


def test_interrupted_inputs_not_drawn_again_when_evidence_unchanged(changed_evidence, tmp_path, monkeypatch):
    app, counts, _ = changed_evidence
    cls = dispatcher.ResearchCentralDispatcher
    source = cls._run_stage1_warehouse

    class Interrupted(BaseException):
        pass

    def stop(*args, **kwargs):
        raise Interrupted

    monkeypatch.setattr(dispatcher, "run_cross_sectional_momentum_analysis", stop)
    for snapshot in ("X", "Y", "Z", "X"):
        monkeypatch.setattr(cls, "_run_stage1_warehouse",
                            lambda *a, **kw: dict(source(*a, **kw), data_snapshot_id=snapshot))
        app = cls(base_dir=tmp_path)
        if snapshot == "X" and app._evolution["cumulative_trials"] > counts["cumulative_trials"]:
            result = _revalidate(app)
            assert result["idle"] and not result["requires_revalidation"]
            assert result["evolution"]["cumulative_trials"] == counts["cumulative_trials"] + 3*len(dispatcher.CS_FACTOR_SPECS)
        else:
            with pytest.raises(Interrupted):
                _revalidate(app)


def test_first_charge_incomplete_receipt_blocks_restart(tmp_path, changed_evidence, monkeypatch):
    app, counts, _ = changed_evidence
    scope, = app._evolution["last_data_snapshot_ids"]
    source = type(app)._run_stage1_warehouse
    monkeypatch.setattr(type(app), "_run_stage1_warehouse",
                        lambda *a, **kw: dict(source(*a, **kw), data_snapshot_id="new"))
    monkeypatch.setattr(dispatcher, "run_cross_sectional_momentum_analysis",
                        lambda *a, **kw: pytest.fail("旁证未完成不得启动新试验"))
    write = dispatcher.atomic_write_json

    def fail(path, *args, **kwargs):
        if path == app.trial_floor_path:
            raise OSError("模拟首次记账中断")
        return write(path, *args, **kwargs)

    monkeypatch.setattr(dispatcher, "atomic_write_json", fail)
    with pytest.raises(OSError):
        _revalidate(app)
    partial = json.loads(app.evolution_path.read_bytes())
    assert partial["cumulative_trials"] == counts["cumulative_trials"] + len(dispatcher.CS_FACTOR_SPECS)
    assert set(partial["tested_inputs"][scope]) == {"old", "new"}
    assert not app.get_status()["ok"]
    with pytest.raises(ValueError, match="账本"):
        type(app)(base_dir=tmp_path)


@pytest.mark.parametrize("market,synthetic", [("tradfi_50", False), ("tradfi", True)])
def test_identical_panel_revokes_only_its_scope(changed_evidence, tmp_path, market, synthetic):
    app, counts, _ = changed_evidence
    app._latest_report = dict(market=market, interval="1d", warehouse={"synthetic": synthetic},
                              data_snapshot_id="old", run_id="different", evolution=dict(counts, promoted=not synthetic))
    app._history.append(dict(market=market, interval="1d", synthetic=synthetic, data_snapshot_id="old",
                             run_id="different", passed_oos_gate=not synthetic))
    app._save_state()
    assert _revalidate(app)["requires_revalidation"]
    status = type(app)(base_dir=tmp_path).get_status()
    assert status["latest_report"]["evolution"]["promoted"] == (not synthetic)
    assert status["history"][0]["passed_oos_gate"] == (not synthetic)
    assert not status["history"][0].get("requires_revalidation")


@pytest.mark.parametrize("origin", ["champion", "history", "pending"])
def test_unverifiable_legacy_snapshot_cannot_be_retried(tmp_path, changed_evidence, monkeypatch, origin):
    app, counts, _ = changed_evidence
    scope, = app._evolution["last_data_snapshot_ids"]
    old = json.loads(app.evolution_path.read_bytes())
    old.pop("tested_inputs", None)
    old["last_data_snapshot_ids"][scope] = "new"
    old["last_validation_ids"][scope] = "newproof"
    if origin != "champion":
        del old["champions"]["tradfi:1d"]
    if origin == "pending":
        old["pending_llm_experiments"][scope]["source_snapshot_id"] = "old"
    app.evolution_path.write_text(json.dumps(old), encoding="utf-8")
    app.trial_floor_path.write_text(json.dumps(dispatcher._trial_receipt(old)), encoding="utf-8")
    history = [dict(data_snapshot_id="old", market="tradfi", interval="1d")] if origin == "history" else []
    app.state_path.write_text(json.dumps({"history": history}), encoding="utf-8")
    monkeypatch.setattr(dispatcher, "run_cross_sectional_momentum_analysis",
                        lambda *a, **kw: pytest.fail("缺少原验证号的旧输入不得再试"))
    restored = type(app)(base_dir=tmp_path)
    result = _revalidate(restored)
    assert result["idle"] and result["requires_revalidation"]
    assert result["evolution"]["cumulative_trials"] == counts["cumulative_trials"]
    assert not restored._evolution["pending_llm_experiments"]
    assert set(restored._evolution["champions"]) == {"crypto:1h"}


@pytest.mark.parametrize("tamper", ["remove", "replace", "drop_index"])
def test_tested_snapshots_cannot_be_overwritten(tmp_path, changed_evidence, tamper):
    app, _, _ = changed_evidence
    _revalidate(app)
    scope, = app._evolution["tested_inputs"]
    before = app.evolution_path.read_bytes()
    if tamper == "drop_index":
        old = json.loads(before)
        old.pop("tested_inputs")
        app.evolution_path.write_text(json.dumps(old), encoding="utf-8")
        with pytest.raises(ValueError, match="账本"):
            type(app)(base_dir=tmp_path)
        return
    if tamper == "remove":
        del app._evolution["tested_inputs"][scope]
    else:
        app._evolution["tested_inputs"][scope]["old"] = "other"
    with pytest.raises(ValueError, match="账本"):
        app._save_evolution()
    assert app.evolution_path.read_bytes() == before


@pytest.mark.parametrize("fault", ["restore_ledger", "restore_floor", "remove_floor", "remove_ledger"])
def test_equal_counters_cannot_undo_revocation(tmp_path, changed_evidence, fault):
    app, counts, report = changed_evidence
    path = app.trial_floor_path if fault.endswith("floor") else app.evolution_path
    old = path.read_bytes()
    assert _revalidate(app)["requires_revalidation"]
    assert all(app._evolution[k] == v for k, v in counts.items())
    if fault.startswith("restore"):
        path.write_bytes(old)
    else:
        path.unlink()
    with pytest.raises(ValueError, match="账本"):
        dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)
    assert app.state_path.read_bytes() == report


@pytest.mark.parametrize("fault", ["legacy_ledger", "legacy_floor", "missing_scope"])
def test_mixed_evidence_must_not_open_new_trials(tmp_path, changed_evidence, fault):
    app, counts, _ = changed_evidence
    data = json.loads(app.evolution_path.read_bytes())
    if fault == "legacy_floor":
        app.trial_floor_path.write_text(json.dumps(counts), encoding="utf-8")
    elif fault == "legacy_ledger":
        data.pop("trial_floor_version")
    else:
        data.pop("last_data_snapshot_ids")
    app.evolution_path.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError, match="账本"):
        dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)


def test_stale_reader_sees_newer_valid_revocation(tmp_path, changed_evidence):
    app, _, _ = changed_evidence
    reader = dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)
    assert reader.get_status()["latest_report"]["evolution"]["promoted"]
    _revalidate(app)
    current = reader.get_status()
    assert current["ok"] and not current["latest_report"]["evolution"]["promoted"]
    assert set(current["evolution"]["champions"]) == {"crypto:1h"}
    assert _revalidate(reader)["requires_revalidation"]


def test_stale_draft_cannot_remove_revocations(changed_evidence):
    app, _, _ = changed_evidence
    _revalidate(app)
    original = app.evolution_path.read_bytes()
    app._evolution.update(invalidated_inputs={}, invalidated_run_ids=[])
    with pytest.raises(ValueError, match="账本"):
        app._save_evolution()
    assert app.evolution_path.read_bytes() == original


@pytest.mark.parametrize("legacy", [False, True])
def test_revocation_stays_visible_after_other_market_report(tmp_path, changed_evidence, legacy):
    app, counts, _ = changed_evidence
    assert _revalidate(app)["requires_revalidation"]
    if legacy:
        data = json.loads(app.evolution_path.read_bytes())
        data.pop("trial_floor_version")
        data.pop("invalidated_run_ids")
        app.evolution_path.write_text(json.dumps(data), encoding="utf-8")
        app.trial_floor_path.write_text(json.dumps(counts), encoding="utf-8")
        app = dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)
    app._latest_report = dict(market="crypto", interval="1h", run_id="next", data_snapshot_id="new",
                              evolution=dict(counts, promoted=True))
    app._history.append(dict(counts, run_id="next", passed_oos_gate=True))
    app._save_state()
    before = app.state_path.read_bytes()
    for instance in (app, dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)):
        status = instance.get_status()
        assert status["latest_report"]["evolution"]["promoted"]
        new, old = status["history"]
        assert new["passed_oos_gate"] and not old["passed_oos_gate"] and old["requires_revalidation"]
    assert app.state_path.read_bytes() == before


def test_failed_receipt_cannot_leave_promoted_state(tmp_path, monkeypatch, changed_evidence):
    app, _, report = changed_evidence
    original = dispatcher.atomic_write_json

    def fail(path, *args, **kwargs):
        if path == app.trial_floor_path:
            raise OSError("模拟旁证写入中断")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(dispatcher, "atomic_write_json", fail)
    with pytest.raises(OSError):
        _revalidate(app)
    status = app.get_status()
    assert not status["latest_report"]["evolution"]["promoted"]
    assert not status["history"][0]["passed_oos_gate"]
    assert not status["evolution"]["champions"] and not status["ok"]
    with pytest.raises(RuntimeError, match="账本"):
        _revalidate(app)
    with pytest.raises(ValueError, match="账本"):
        dispatcher.ResearchCentralDispatcher(base_dir=tmp_path)
    assert app.state_path.read_bytes() == report


def test_failed_report_never_publishes_draft(monkeypatch, changed_evidence):
    app, _, report = changed_evidence
    app._latest_report["run_id"] = "draft"

    def fail(*args, **kwargs):
        raise OSError("报告保存失败")

    monkeypatch.setattr(dispatcher, "atomic_write_json", fail)
    with pytest.raises(OSError):
        app._save_state()
    status = app.get_status()
    assert not status["ok"] and not status["latest_report"]["evolution"]["promoted"]
    assert app.state_path.read_bytes() == report


@pytest.mark.parametrize("interrupt", [False, True])
def test_incremental_discovery_counted_once_before_audit(tmp_path, monkeypatch, interrupt):
    from quant_system.research_os import nested_validation as nested
    from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS
    from quant_system.research_os.data_warehouse import (
        generate_correlated_universe_benchmark, upsert_rich_bars, warehouse_connection,
    )

    db = tmp_path / "proof.duckdb"
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT"], interval="1h", count=500,
    )
    for symbol, bars in panel.items():
        values = [dict(bar, source="binance_fapi_rich", t=1704067200 + i * 3600) for i, bar in enumerate(bars)]
        upsert_rich_bars("crypto", symbol, "1h", values, db_path=db, source="binance_fapi_rich")
    with warehouse_connection(db) as con:
        con.execute("UPDATE rich_bar_versions SET available_ts=ts+3601, received_ns=(ts+3601)*1000000000")

    observed = []
    audit = nested._audit_recipes

    def check(train, ts, recipes, market, interval, discovery, scale):
        observed.append(discovery["round_trials_evaluated"])
        if interrupt:
            raise ValueError("模拟因子发现后审查中断")
        return audit(train, ts, recipes, market, interval, discovery, scale)

    def counted(fn):
        def call(*args, **kwargs):
            observed.append(1)
            return fn(*args, **kwargs)
        return call

    monkeypatch.setattr(nested, "_audit_recipes", check)
    for mod in (nested, dispatcher):
        monkeypatch.setattr(mod, "run_pure_math_cta_pipeline", counted(mod.run_pure_math_cta_pipeline))
    monkeypatch.setattr(dispatcher, "run_llm_diagnose_service", lambda *a, **kw: {"report": {}})
    params = dict(base_dir=tmp_path, warehouse_path=db)
    app = dispatcher.ResearchCentralDispatcher(**params)
    app.update_config({"auto_sync_if_stale": False})
    args = dict(market="crypto", interval="1h", force_sync=False, use_llm=False, trigger="scheduled_autopilot")
    result = app.run_cycle_sync(**args)
    assert observed[0] > 0
    if interrupt:
        assert not result["evolution"]["promoted"]
    child = app.asymmetric_scheduler.get_snapshot()
    restored = dispatcher.ResearchCentralDispatcher(**params)
    replay = restored.run_cycle_sync(**args)
    assert replay["idle"] and not replay["evolution"]["promoted"]
    for key in ("cumulative_trials", "effective_trials"):
        expected = child[key] + len(CS_FACTOR_SPECS) + sum(observed)
        assert restored._evolution[key] == result["evolution"][key] == replay["evolution"][key] == expected


@pytest.mark.parametrize("interrupt", [False, True])
def test_nested_folds_report_charges_once_even_if_next_fold_stops(monkeypatch, interrupt):
    from quant_system.research_os import nested_validation as nested
    from quant_system.research_os.data_warehouse import generate_correlated_universe_benchmark

    panel = generate_correlated_universe_benchmark(
        ["SPY", "QQQ", "XLE", "GLD", "XLB", "XLF"], interval="1d", count=500,
    )
    for rows in panel.values():
        for i, row in enumerate(rows):
            row["t"] = 1609459200 + i * 86400
    charged = []
    observed = []
    original = nested._fresh_discovery

    def discover(*args, **kwargs):
        result = original(*args, **kwargs)
        observed.append(result[0]["round_trials_evaluated"])
        if interrupt and len(observed) == 2:
            raise ValueError("第二折发现后中断")
        return result

    monkeypatch.setattr(nested, "_fresh_discovery", discover)
    recipes = dispatcher._CTA_RECIPES[-2:]
    with nested.account_nested_trials(charged.append):
        if interrupt:
            with pytest.raises(ValueError, match="第二折"):
                nested.evaluate_nested_walk_forward(panel, recipes, "tradfi", "1d")
            complete = 1
        else:
            result = nested.evaluate_nested_walk_forward(panel, recipes, "tradfi", "1d")
            assert result["trial_count"] == sum(charged)
            complete = 5
    # 本样例每折的审核尾段不足六十根，仅执行两个内层配方与一次外层回放。
    assert sum(charged) == sum(observed) + complete * (len(recipes) + 1)


def _factor_sample(tmp_path, verified):
    from quant_system.research_os.data_warehouse import (
        generate_correlated_universe_benchmark, upsert_rich_bars, warehouse_connection,
    )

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
    return dict(base_dir=tmp_path, warehouse_path=db)


@pytest.mark.parametrize("pending", [True, False])
def test_latest_manual_replay_charges_diagnostics_only(tmp_path, monkeypatch, pending):
    params = _factor_sample(tmp_path, verified=True)
    cls = dispatcher.ResearchCentralDispatcher
    monkeypatch.setattr(cls, "audit_legacy_champions", lambda *a, **kw: {})
    first = cls(**params)
    first.update_config({"auto_sync_if_stale": False})
    args = dict(market="crypto", interval="1h", force_sync=False, use_llm=False)
    champions = {"crypto:1h": {"data_snapshot_id": "prior", "recipe": {"id": "incumbent"}}}
    scope = hashlib.sha256(b"crypto:1h:False").hexdigest()[:16]
    evidence = {"primary": {"observed_until_ns": 10**9, "receipts_id": "a"*64},
                "blind": "unused", "anchor": "unused"}
    queue = {scope: {"id": "prior_review", "label_cn": "已排队", "source_snapshot_id": "prior",
                     "source_scope": scope, "source_evidence": evidence, "observed_until": 1}} if pending else {}
    first._evolution.update(champions=champions, pending_llm_experiments=queue,
                            last_data_snapshot_ids={scope: "prior"}, last_validation_ids={scope: "prior_proof"})
    first._save_evolution()

    def stop(*a, **kw):
        raise RuntimeError("首笔试验后中断")

    with monkeypatch.context() as patch:
        patch.setattr(dispatcher, "fit_hmm_regimes", stop)
        with pytest.raises(RuntimeError, match="首笔试验后中断"):
            first.run_cycle_sync(**args, trigger="scheduled_autopilot")

    def review(*a, **kw):
        return {"report": {"grade": "PASS", "next_experiment_directive": {"id": "replay"}}}

    monkeypatch.setattr(dispatcher, "run_llm_diagnose_service", review)
    replay = cls(**params)
    repeat = replay.run_cycle_sync(**args, trigger="manual_one_click")
    restored = cls(**params)
    audit = repeat["evolution"]
    assert restored._evolution["pending_llm_experiments"] == queue
    child = json.loads(replay.asymmetric_scheduler.ledger_path.read_bytes())
    assert child["cumulative_trials"] > 0 and child["generation"] == 0 and not child["pool"]
    assert repeat["diagnostic_only"] and not audit["llm_directive_tested_this_round"]
    assert not audit["promoted"] and not audit["arena_enrolled"]
    assert "REPLAYED_INPUT" in audit["scientific_gate_reasons"]
    assert not repeat["cta_optimization"]["passed_oos_gate"]
    assert not repeat["ai_audit"]["proposal"] and not repeat["ai_audit"]["next_experiment_directive"]
    assert restored._evolution["champions"] == champions
    assert restored.get_status()["history"][0]["diagnostic_only"]
    scheduled = restored.run_cycle_sync(**args, trigger="scheduled_autopilot")
    assert scheduled["idle"] and not scheduled["requires_revalidation"]
    for key in ("cumulative_trials", "effective_trials"):
        assert scheduled["evolution"][key] == audit[key] > first._evolution[key]


@pytest.mark.parametrize("verified", [True, False])
def test_interrupted_factor_commit_never_refunds_trials(tmp_path, monkeypatch, verified):
    params = _factor_sample(tmp_path, verified)

    def interrupt(*args, **kwargs):
        raise RuntimeError("中断树评估")

    monkeypatch.setattr(dispatcher, "evaluate_factor_library_with_tree", interrupt)
    runner = dispatcher.ResearchCentralDispatcher(**params)
    runner.update_config({"auto_sync_if_stale": False})
    args = dict(market="crypto", interval="1h", force_sync=False, use_llm=False)
    records = []
    commit = runner._save_evolution

    def checkpoint():
        commit()
        records.append(runner.evolution_path.read_bytes())

    monkeypatch.setattr(runner, "_save_evolution", checkpoint)
    with pytest.raises(RuntimeError, match="中断树评估"):
        runner.run_cycle_sync(**args)
    from quant_system.research_os.cross_sectional import CS_FACTOR_SPECS

    assert json.loads(records[0])["cumulative_trials"] == len(CS_FACTOR_SPECS)
    child = json.loads(runner.asymmetric_scheduler.ledger_path.read_text(encoding="utf-8"))
    assert child["cumulative_trials"] > 0 and bool(child["generation"]) is verified
    restart = dispatcher.ResearchCentralDispatcher(**params)
    for key in ("cumulative_trials", "effective_trials"):
        assert restart._evolution[key] == child[key] + len(CS_FACTOR_SPECS)
        assert runner._evolution[key] == restart._evolution[key]
    replay = restart.run_cycle_sync(**args, trigger="scheduled_autopilot")
    assert replay["idle"] and not replay["evolution"]["promoted"]
    assert replay["evolution"]["cumulative_trials"] == restart._evolution["cumulative_trials"]
    runner.evolution_path.write_bytes(records[0])
    with pytest.raises(ValueError, match="账本"):
        dispatcher.ResearchCentralDispatcher(**params)
    assert runner.evolution_path.read_bytes() == records[0]


@pytest.mark.parametrize(("counter", "value"), [
    ("generation", True), ("generation", -1), ("cumulative_trials", -1),
    ("cumulative_trials", 2.5), ("effective_trials", -1), ("effective_trials", float("inf")),
    ("effective_trials", False), ("cumulative_trials", "10"),
])
def test_invalid_factor_budget_must_not_reset_to_zero(tmp_path, counter, value):
    path = tmp_path / "factor.json"
    raw = json.dumps({"generation": 0, "pool": {}, counter: value})
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError, match="账本"):
        dispatcher.AsymmetricFactorScheduler(ledger_path=path)
    assert path.read_text(encoding="utf-8") == raw


def test_revalidation_keeps_older_revocations_and_supports_legacy_reports(tmp_path, monkeypatch):
    cls = dispatcher.ResearchCentralDispatcher
    scope = hashlib.sha256(b"tradfi:1d:False").hexdigest()[:16]
    disp = cls(base_dir=tmp_path)
    disp._evolution.update(last_data_snapshot_ids={scope: "new"}, last_validation_ids={scope: "oldproof"},
                           invalidated_inputs={scope: "old"})
    disp._latest_report = {"data_snapshot_id": "old", "run_id": "old"}
    disp._save_evolution()
    disp._save_state()
    monkeypatch.setattr(cls, "_load_blind_panel", lambda *a: None)
    monkeypatch.setattr(dispatcher, "check_panel_timing", lambda *a, **kw: {"verified": False, "late": 1})
    for snapshot in ("new", "old"):
        monkeypatch.setattr(cls, "_run_stage1_warehouse", lambda *a, **k: dict(
            synced_flag=False, panel={"SPY": [{"t": 1}]}, panel_meta={}, data_snapshot_id=snapshot,
            rich_info={}, anchor_bars=[{"t": 1}], s1_ms=0, synthetic_data=False, integrity_audit={},
        ))
        obj = cls(base_dir=tmp_path)
        res = obj.run_cycle_sync(market="tradfi", interval="1d", use_llm=False)
        assert res["idle"] and res["requires_revalidation"]
        assert obj.get_status()["latest_report"]["requires_revalidation"]
        assert obj._evolution["cumulative_trials"] == 0
