"""回测加速相关契约：批量数据读取、结果缓存、轻量模式（不改变主回测指标）。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from quant_system.backtest import cta_cache
from quant_system.backtest.runner import run_cta_backtest
from quant_system.research_os.data_warehouse import (
    generate_correlated_universe_benchmark,
    load_rich_bars_from_warehouse,
    load_rich_bars_many,
)
from quant_system.research_os.onboarding import init_demo_warehouse
from quant_system.research_os.service import run_pure_math_cta_service


def _fake_cta_result(market: str = "crypto", interval: str = "15m") -> dict:
    return {
        "ok": True,
        "engine_version": "test_engine",
        "fast_mode": False,
        "skipped": [],
        "causal_hmm": True,
        "full_cov_vol_targeting": True,
        "alphax_tactical_enabled": True,
        "alphax_stops_triggered": 0,
        "max_gross_leverage": 1.0,
        "market": market,
        "interval": interval,
        "universe_size": 4,
        "total_bars": 120,
        "stage_b_in_sample_80": {"sharpe": 1.0, "max_drawdown_pct": -3.0},
        "stage_b_oos_20": {"sharpe": 0.5, "max_drawdown_pct": -2.0},
        "walk_forward": {"folds": [], "wf_passed": False},
        "oos_audit": {"passed_oos_gate": False},
        "three_tier_bridge": {"dd_reduction_by_bridge_pct": 1.0, "turnover_reduction_by_bridge_pct": 2.0},
        "cost_breakdown": [],
        "data_meta": {"source": "test_source"},
    }


def test_batch_warehouse_loader_matches_single_symbol_reads(tmp_path: Path) -> None:
    db = tmp_path / "warehouse.duckdb"
    symbols = ["BTCUSDT", "ETHUSDT", "SUIUSDT"]
    init_demo_warehouse(market="crypto", interval="15m", bars=300, symbols=symbols, db_path=db)

    batch = load_rich_bars_many("crypto", symbols, "15m", limit=300, db_path=db)
    assert set(batch) == set(symbols)
    for sym in symbols:
        single = load_rich_bars_from_warehouse("crypto", sym, "15m", limit=300, db_path=db)
        assert batch[sym] == single
        assert len(batch[sym]) == 300


def test_cta_cache_hits_and_invalidates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict] = []

    def fake_service(**kwargs):
        calls.append(dict(kwargs))
        return _fake_cta_result(kwargs.get("market", "crypto"), kwargs.get("interval", "15m"))

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", fake_service)
    monkeypatch.delenv(cta_cache.CACHE_ENV, raising=False)
    cache_dir = tmp_path / "cache"

    first = run_cta_backtest(limit=500, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r1.json")
    assert first["cache"]["hit"] is False
    assert len(calls) == 1

    second = run_cta_backtest(limit=500, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r2.json")
    assert second["cache"]["hit"] is True
    assert len(calls) == 1  # 命中缓存不再跑引擎
    assert second["in_sample_80"] == first["in_sample_80"]

    third = run_cta_backtest(limit=600, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r3.json")
    assert third["cache"]["hit"] is False
    assert len(calls) == 2  # 输入变化 → 重新计算

    monkeypatch.setenv(cta_cache.CACHE_ENV, "0")
    fourth = run_cta_backtest(limit=500, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r4.json")
    assert "cache" not in fourth
    assert len(calls) == 3  # 环境变量禁用缓存


def test_cta_cache_corrupted_file_is_recomputed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []

    def fake_service(**kwargs):
        calls.append(1)
        return _fake_cta_result()

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", fake_service)
    monkeypatch.delenv(cta_cache.CACHE_ENV, raising=False)
    cache_dir = tmp_path / "cache"
    key = cta_cache.build_cache_key(market="crypto", interval="15m", limit=400, allow_short=True, fast=False)
    path = cta_cache.cache_file(key, cache_dir=cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json", encoding="utf-8")

    result = run_cta_backtest(limit=400, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r.json")
    assert result["cache"]["hit"] is False
    assert len(calls) == 1
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert payload["key"] == key


def test_fast_mode_skips_benchmark_without_changing_core_metrics() -> None:
    panel = generate_correlated_universe_benchmark(
        ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"],
        interval="15m",
        count=420,
    )
    full = run_pure_math_cta_service(market="crypto", interval="15m", panel_override=panel)
    fast = run_pure_math_cta_service(market="crypto", interval="15m", panel_override=panel, fast_mode=True)

    assert full["ok"] and fast["ok"]
    assert full["fast_mode"] is False and fast["fast_mode"] is True
    assert fast["skipped"] == ["btc_vs_universe_benchmark"]
    assert fast["btc_vs_universe_benchmark"]["skipped"] is True
    assert full["btc_vs_universe_benchmark"]["skipped"] is False
    # 轻量模式只跳过报告增强项，主回测（80/20 段指标与 OOS 闸门）必须完全一致
    assert fast["stage_b_in_sample_80"] == full["stage_b_in_sample_80"]
    assert fast["stage_b_oos_20"] == full["stage_b_oos_20"]
    assert fast["oos_audit"] == full["oos_audit"]
    assert fast["walk_forward"] == full["walk_forward"]


def test_runner_passes_fast_mode_flag(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    captured: list[dict] = []

    def fake_service(**kwargs):
        captured.append(dict(kwargs))
        return _fake_cta_result()

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", fake_service)
    monkeypatch.delenv(cta_cache.CACHE_ENV, raising=False)

    result = run_cta_backtest(limit=500, fast=True, use_cache=False, output_path=tmp_path / "r.json")
    assert captured and captured[0]["fast_mode"] is True
    assert result["fast_mode"] is True
    assert result["skipped"] == []


def test_warehouse_fingerprint_invalidates_on_wal_change(tmp_path: Path) -> None:
    """DuckDB WAL 文件新增或变更时，缓存指纹必须立即变化。"""
    db = tmp_path / "warehouse.duckdb"
    db.write_bytes(b"main-db")
    fp_no_wal = cta_cache.warehouse_fingerprint(db)
    wal = tmp_path / "warehouse.duckdb.wal"
    wal.write_bytes(b"wal-v1")
    fp_wal_v1 = cta_cache.warehouse_fingerprint(db)
    wal.write_bytes(b"wal-v2-longer")
    fp_wal_v2 = cta_cache.warehouse_fingerprint(db)
    assert fp_no_wal != fp_wal_v1
    assert fp_wal_v1 != fp_wal_v2


def test_runner_skips_caching_offline_deterministic_benchmark(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """离线合成基准结果不得写入 CTA 磁盘缓存。"""
    calls: list[int] = []

    def fake_service(**kwargs):
        calls.append(1)
        payload = _fake_cta_result()
        payload["data_meta"] = {"source": "offline_deterministic_benchmark"}
        return payload

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", fake_service)
    monkeypatch.delenv(cta_cache.CACHE_ENV, raising=False)
    cache_dir = tmp_path / "cache"

    first = run_cta_backtest(limit=500, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r1.json")
    second = run_cta_backtest(limit=500, use_cache=True, cache_dir=cache_dir, output_path=tmp_path / "r2.json")
    assert first["cache"]["skipped"] is True
    assert second["cache"]["hit"] is False
    assert len(calls) == 2


