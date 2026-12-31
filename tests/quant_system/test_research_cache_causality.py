"""研究缓存只可复用与输入、口径及仓库状态相符的结果。"""
from __future__ import annotations

import numpy as np
import pytest

from quant_system.research_os import service
from tests.quant_system.test_hmm_prefix_causality import _bars


@pytest.fixture(autouse=True)
def _empty_caches(monkeypatch):
    for name in ("_HMM_CACHE", "_FEATURES_CACHE", "_GENERIC_RESULT_CACHE", "_CTA_RESULT_CACHE", "_CS_RESULT_CACHE"):
        monkeypatch.setattr(service, name, {})


def test_warm_chart_equals_direct_refit_after_interior_revision(tmp_path, monkeypatch):
    data = _bars()

    def run():
        return service.run_regime_analysis_service(
            candles_override=data, interval="1h", warehouse_path=tmp_path / "test.duckdb",
        )

    original = run()
    for key in ("c", "o", "h", "l"):
        data[201][key] *= 2
    warm = run()
    monkeypatch.setattr(service, "_HMM_CACHE", {})
    direct = run()
    assert original["posteriors"][:201] == direct["posteriors"][:201]
    assert original["posteriors"][201:] != direct["posteriors"][201:]
    for field in ("regimes", "posteriors", "segments"):
        assert warm[field] == direct[field]


@pytest.mark.parametrize("field", [
    "t", "o", "h", "l", "c", "v", "tbv", "qv", "n", "trades", "taker_buy_vol", "oi",
    "funding_rate", "taker_ls_ratio",
])
def test_all_feature_inputs_are_bound_even_away_from_endpoints(field):
    data = _bars()
    assert not service._extract_features_cached(data)[1]
    assert service._extract_features_cached(data)[1]
    data[201][field] = 1.000000001
    revised, reused = service._extract_features_cached(data)
    assert not reused
    direct = service.extract_microstructure_features(data)
    for key, values in direct["fields"].items():
        np.testing.assert_array_equal(revised["fields"][key], values)


def test_missing_zero_boolean_and_close_decimals_do_not_share_cache():
    data = _bars()
    for value in (None, 0, False, "0", 1.000000002, 1.000000003):
        data[201]["tbv"] = value
        assert not service._extract_features_cached(data)[1]


@pytest.mark.parametrize("bad", [float("inf"), float("nan"), object()])
def test_unverifiable_input_does_not_hit_an_earlier_entry(bad):
    data = _bars()
    data[201]["tbv"] = bad
    for _ in range(2):
        assert not service._extract_features_cached(data)[1]


def test_cache_cannot_skip_refit_on_parameter_change_or_leak_caller_edits():
    data = _bars()
    opts = dict(train_end=180, causal_only=True)
    previous, hit = service._fit_hmm_cached_with_status(data, **opts, n_iter=4)
    assert not hit
    current, hit = service._fit_hmm_cached_with_status(data, **opts, n_iter=24)
    assert not hit
    assert previous["posteriors"] != current["posteriors"]
    current["regimes"][55] = "changed"
    untouched, hit = service._fit_hmm_cached_with_status(data, **opts, n_iter=24)
    assert hit and untouched["regimes"][55] != "changed"
    features, _ = service._extract_features_cached(data)
    features["fields"]["close"][55] = 0
    again, hit = service._extract_features_cached(data)
    assert hit and again["fields"]["close"][55] == data[55]["c"]


def test_research_cache_invalidates_if_wal_changes_or_warehouse_unavailable(tmp_path):
    db = tmp_path / "demo.duckdb"
    wal = tmp_path / "demo.duckdb.wal"
    calls = []

    def run():
        def compute():
            calls.append(True)
            return {"ok": True, "version": len(calls)}

        return service._run_cached_research_op("reg", ("test",), db, compute)["version"]

    assert run() == 1
    assert run() == 2
    db.write_bytes(b"test")
    assert run() == run() == 3
    wal.write_bytes(b"1")
    assert run() == 4
    wal.write_bytes(b"2")
    assert run() == 5


@pytest.mark.parametrize("mode", ["order", "parameter", "listing"])
def test_cta_result_cache_requires_exact_order_parameters_and_listing_windows(tmp_path, monkeypatch, mode):
    db = tmp_path / "lab.duckdb"
    db.write_bytes(b"test")
    cutoff = [1]
    calls = []

    def simulate(panel, **kwargs):
        calls.append(True)
        return {"ok": True, "run": len(calls)}

    monkeypatch.setattr(service, "resolve_universe_panel", lambda **kw: ({}, {}))
    monkeypatch.setattr(service, "load_pit_contract_snapshots", lambda: [])
    monkeypatch.setattr(service, "build_pit_active_windows", lambda *a, **kw: {"A": (cutoff[0], None)})
    monkeypatch.setattr(service, "run_pure_math_cta_pipeline", simulate)
    args = dict(symbols=["A", "B", "C", "D"], warehouse_path=db, oos_ratio=0.2)
    assert service.run_pure_math_cta_service(**args)["run"] == 1
    assert service.run_pure_math_cta_service(**args)["run"] == 1
    if mode == "order":
        args["symbols"].reverse()
    elif mode == "parameter":
        args["oos_ratio"] += 0.000001
    else:
        cutoff[0] += 1
    assert service.run_pure_math_cta_service(**args)["run"] == 2


@pytest.mark.parametrize("kind", ["reg", "fac", "sim"])
def test_research_result_never_reuses_old_calculation_version(tmp_path, monkeypatch, kind):
    db = tmp_path / "research.duckdb"
    db.write_bytes(b"test")
    calls = []

    def run():
        def compute():
            calls.append(True)
            return {"ok": True, "version": len(calls)}

        return service._run_cached_research_op(kind, ("test",), db, compute)["version"]

    assert run() == run() == 1
    monkeypatch.setattr(service, "_GENERIC_RESULT_CACHE", {})
    assert run() == 1
    monkeypatch.setattr(service, "CAUSAL_HMM_VERSION", "next", raising=False)
    assert run() == 2
    monkeypatch.setattr(service, "_GENERIC_RESULT_CACHE", {})
    assert run() == 2


def test_replaced_warehouse_same_size_and_timestamp_must_not_reuse_result(tmp_path):
    import os

    db = tmp_path / "research.duckdb"
    db.write_bytes(b"a")
    stamp = db.stat()

    def run():
        return service._run_cached_research_op(
            "sim", ("test",), db, lambda: {"ok": True, "data": db.read_text()},
        )["data"]

    assert run() == "a"
    replacement = tmp_path / "new.duckdb"
    replacement.write_bytes(b"b")
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(db)
    assert run() == "b"


def test_first_result_cannot_mutate_global_regime_metadata(monkeypatch):
    from quant_system.research_os import hmm_regime

    monkeypatch.setattr(hmm_regime, "REGIME_META", {k: v.copy() for k, v in hmm_regime.REGIME_META.items()})
    first, _ = service._fit_hmm_cached_with_status(_bars(), train_end=180)
    first["regime_meta"]["range"]["label_cn"] = "修改"
    assert hmm_regime.REGIME_META["range"]["label_cn"] != "修改"
