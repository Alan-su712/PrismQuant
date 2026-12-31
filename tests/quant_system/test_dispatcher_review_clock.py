"""仅以合成行情验证审稿提案看到的最后一条行情何时才可用于选参。"""

import json

import pytest

from quant_system.research_os import ai_central_dispatcher as dispatcher, llm_analyst
from quant_system.research_os.data_warehouse import (
    generate_correlated_universe_benchmark, upsert_rich_bars, warehouse_connection,
)


MAIN = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT")
BLIND = ("NEARUSDT", "APTUSDT", "INJUSDT", "OPUSDT", "FILUSDT")
START = 1704067200


@pytest.mark.parametrize("case", ["ready", "late_blind", "boundary", "anchor", "primary", "legacy", "missing"])
def test_review_requires_all_observed_inputs_before_next_train_cutoff(tmp_path, monkeypatch, case):
    db, base = tmp_path / "synthetic.duckdb", tmp_path / "dispatcher"
    bars = generate_correlated_universe_benchmark(list(MAIN + BLIND), interval="1h", count=320)

    def add(symbols, start, end):
        for symbol in symbols:
            rows = [dict(bars[symbol][i], source="binance_fapi_rich", t=START + i * 3600)
                    for i in range(start, end)]
            upsert_rich_bars("crypto", symbol, "1h", rows, source="binance_fapi_rich", db_path=db)
        with warehouse_connection(db) as con:
            # 模拟收盘后一纳秒收到，版本在下一整秒可查询。
            con.execute("UPDATE rich_bar_versions SET available_ts=ts+3601, received_ns=(ts+3600)*1000000000+1")

    blind_end = {"late_blind": 320, "boundary": 224}.get(case, 200)
    add(MAIN, 0, 200)
    add(BLIND, 0, blind_end)
    if case in {"anchor", "primary"}:
        add([MAIN[0 if case == "anchor" else 1]], 200, 240)
    if case == "anchor":
        # 主池只纳入前 200 根，单独读取基准的 240 根合成行情。
        resolve = dispatcher.resolve_universe_panel
        resolve_anchor = dispatcher.resolve_research_candles
        independent = []

        def smaller(**kwargs):
            panel, meta = resolve(**kwargs)
            if len(panel[MAIN[0]]) == 240:
                independent.extend(panel.pop(MAIN[0]))
            return panel, meta

        def anchor(**kwargs):
            if kwargs["candles_override"] is None:
                kwargs["candles_override"] = independent
            return resolve_anchor(**kwargs)

        monkeypatch.setattr(dispatcher, "resolve_universe_panel", smaller)
        monkeypatch.setattr(dispatcher, "resolve_research_candles", anchor)
    if case == "missing":
        timing = dispatcher.check_panel_timing

        def no_receipt(panel, *args, **kwargs):
            proof = timing(panel, *args, **kwargs)
            if BLIND[0] in panel:
                proof.pop("receipts_id", None)
            return proof

        monkeypatch.setattr(dispatcher, "check_panel_timing", no_receipt)

    reviews = []

    def review(snapshot, **kwargs):
        report = snapshot["cross_market_blind"]
        reviews.append(report["target_metrics"]["bars"])
        return {"report": {"next_experiment_directive": {
            "id": f"review_{len(reviews)}_{reviews[-1]}", "label_cn": "合成审稿建议",
            "observed_until": 1, "source_evidence": {},
        }}}

    monkeypatch.setattr(dispatcher, "run_llm_diagnose_service", review)
    monkeypatch.setattr(llm_analyst, "propose_llm_factor_blueprints", lambda **kw: {"blueprints": []})

    def run():
        app = dispatcher.ResearchCentralDispatcher(base_dir=base, warehouse_path=db)
        app.update_config({"market_mode": "crypto", "interval": "1h", "auto_sync_if_stale": False, "use_llm": True})
        result = app.run_cycle_sync(market="crypto", interval="1h", trigger="scheduled_autopilot",
                                    use_llm=True, force_sync=False)
        assert result["ok"] and not result.get("idle")
        return app, result

    first, prior = run()
    assert reviews == [blind_end]
    assert prior["evolution"]["llm_directive_tested_this_round"] is None
    queue = first._evolution["pending_llm_experiments"]
    if case == "missing":
        assert not queue
        assert not prior["cta_optimization"]["scientific_validation_gates"]["bar_availability"]["verified"]
        return
    assert prior["cta_optimization"]["scientific_validation_gates"]["bar_availability"]["verified"]
    (scope,) = queue
    if case == "legacy":
        state = json.loads(first.evolution_path.read_text(encoding="utf-8"))
        state["pending_llm_experiments"][scope] = {
            "id": "old_review", "label_cn": "缺少收据的旧建议", "source_scope": scope, "observed_until": 1,
        }
        first.evolution_path.write_text(json.dumps(state), encoding="utf-8")
    add(MAIN, 200, 280)
    second, result = run()
    # 第二轮的训练截止点固定为第 224 根收盘，尚不可用的建议必须留在队列外或等待。
    tested = result["evolution"]["llm_directive_tested_this_round"]
    if case == "ready":
        assert tested == {"id": "review_1_200", "label_cn": "合成审稿建议"}
    else:
        assert tested is None
    if case == "legacy":
        assert second._evolution["pending_llm_experiments"][scope]["id"] == "review_2_200"
        assert second._evolution["quarantined_llm_experiments"][scope]["id"] == "old_review"
    end = 240 if case in {"anchor", "primary"} else blind_end
    assert queue[scope]["observed_until"] == START + 3600 * end + 1
    if case == "boundary":
        add(MAIN, 280, 300)
        _, third = run()
        assert third["evolution"]["llm_directive_tested_this_round"]["id"] == "review_1_224"


@pytest.mark.parametrize("missing", ["primary", "anchor", "blind"])
@pytest.mark.parametrize("bad", [None, False, 0, 1.1, "1"])
def test_explicitly_missing_or_bad_source_time_is_never_unused(missing, bad):
    proof = {"receipts_id": "a" * 64, "observed_until_ns": 1_000_000_001}
    clocks = {name: dict(proof) for name in ("primary", "anchor", "blind")}
    assert dispatcher._review_observed_until(clocks) == 2
    clocks[missing]["observed_until_ns"] = bad
    assert dispatcher._review_observed_until(clocks) is None
    clocks.pop(missing)
    assert dispatcher._review_observed_until(clocks) is None
