"""单例防多开锁、Autopilot 内存水位守卫与 Dashboard 有界 LRU 缓存单元测试。"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
import uuid
from collections import OrderedDict
from pathlib import Path
from unittest.mock import patch

import pytest

from quant_system import __main__ as cli_main
from quant_system.dashboard import (
    autopilot_orchestrator as ao_mod,
    kline_service,
    routes_institutional,
    routes_trading_settings,
    status_builder,
)


def test_single_instance_lock_same_port_blocks_and_different_ports_allow(tmp_path: Path) -> None:
    scope = f"t_{uuid.uuid4().hex[:10]}"
    lock1 = cli_main.acquire_single_instance_lock("up", port=18770, scope=scope, lock_dir=tmp_path)
    try:
        assert lock1.acquired is True
        # 同角色同端口第二次获取必须被拦截
        lock2 = cli_main.acquire_single_instance_lock("up", port=18770, scope=scope, lock_dir=tmp_path)
        assert lock2.acquired is False

        # 不同端口允许并行
        lock_other_port = cli_main.acquire_single_instance_lock("up", port=18771, scope=scope, lock_dir=tmp_path)
        try:
            assert lock_other_port.acquired is True
        finally:
            lock_other_port.release()

        # 同端口不同角色（up vs dashboard）允许并存，避免 up 拉起自身 dashboard 子进程时自锁
        lock_dash = cli_main.acquire_single_instance_lock("dashboard", port=18770, scope=scope, lock_dir=tmp_path)
        try:
            assert lock_dash.acquired is True
        finally:
            lock_dash.release()
    finally:
        lock1.release()

    # 释放后同端口可重新获取
    lock3 = cli_main.acquire_single_instance_lock("up", port=18770, scope=scope, lock_dir=tmp_path)
    try:
        assert lock3.acquired is True
    finally:
        lock3.release()


def test_single_instance_lock_cross_process_mutex(tmp_path: Path) -> None:
    scope = f"xp_{uuid.uuid4().hex[:10]}"
    lock1 = cli_main.acquire_single_instance_lock("dashboard", port=18870, scope=scope, lock_dir=tmp_path)
    try:
        assert lock1.acquired is True
        code = (
            "from pathlib import Path; "
            "from quant_system.__main__ import acquire_single_instance_lock; "
            f"lk = acquire_single_instance_lock('dashboard', port=18870, scope='{scope}', lock_dir=Path(r'{tmp_path}')); "
            "print('ACQUIRED' if lk.acquired else 'BLOCKED'); "
            "lk.release()"
        )
        proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=20, check=False)
        assert proc.returncode == 0
        assert "BLOCKED" in proc.stdout
    finally:
        lock1.release()


def test_single_instance_file_lock_fallback(tmp_path: Path) -> None:
    scope = f"fl_{uuid.uuid4().hex[:10]}"
    lock1 = cli_main.SingleInstanceLock("up", port=18970, scope=scope, lock_dir=tmp_path)
    lock2 = cli_main.SingleInstanceLock("up", port=18970, scope=scope, lock_dir=tmp_path)
    assert lock1._acquire_file_lock() is True
    try:
        assert lock2._acquire_file_lock() is False
    finally:
        lock1.release()
    assert lock2._acquire_file_lock() is True
    lock2.release()


def test_cli_up_and_dashboard_exit_gracefully_when_locked(capsys: pytest.CaptureFixture[str]) -> None:
    dummy_lock = cli_main.SingleInstanceLock("up", port=8779)
    dummy_lock.acquired = False
    with (
        patch.object(cli_main, "acquire_single_instance_lock", return_value=dummy_lock),
        patch("quant_system.ops.init_supervisor.run_up", side_effect=AssertionError("should not start second up")),
    ):
        rc_up = cli_main.main(["up", "--port", "8779", "--no-open"])
    assert rc_up == 0
    assert "优雅退出" in capsys.readouterr().out

    with (
        patch.object(cli_main, "acquire_single_instance_lock", return_value=dummy_lock),
        patch.object(cli_main, "serve", side_effect=AssertionError("should not start second dashboard")),
    ):
        rc_dash = cli_main.main(["dashboard", "--port", "8779"])
    assert rc_dash == 0
    assert "优雅退出" in capsys.readouterr().out


def test_blas_thread_caps_default_set() -> None:
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        val = os.environ.get(key)
        assert val is not None
        assert int(val) <= 2


def test_autopilot_worker_cap_and_heavy_job_memory_guard(tmp_path: Path) -> None:
    orch = ao_mod.AutopilotOrchestrator(
        runtime_config_path=tmp_path / "runtime_config.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        auto_register_defaults=False,
    )
    assert 1 <= orch._max_workers <= 3

    calls = 0

    def _heavy_fn() -> dict:
        nonlocal calls
        calls += 1
        return {
            "ok": True,
            "summary": "heavy ok",
            "payload": {"ok": True, "big_list": list(range(500)), "raw": b"x" * 1024},
        }

    orch.register_job(
        job_id="research_os_central_cycle",
        label_cn="重型测试",
        label_en="Heavy Test",
        interval_sec=600.0,
        initial_delay_sec=0.0,
        fn=_heavy_fn,
        group="research_os",
    )

    # 1) 超过内存水位阈值：跳过/延后执行并触发 gc.collect()
    orch._heavy_job_max_rss_mb = 512.0
    with (
        patch.object(ao_mod, "_get_process_rss_mb", return_value=900.0),
        patch.object(ao_mod.gc, "collect", wraps=ao_mod.gc.collect) as gc_spy,
    ):
        res_skip = orch.run_job_now("research_os_central_cycle")
    assert res_skip["ok"] is True
    assert res_skip["skipped"] is True
    assert res_skip["reason"] == "memory_watermark"
    assert calls == 0
    assert gc_spy.call_count >= 1
    assert orch.get_status()["memory_skip_count"] == 1

    # 2) 低于阈值：正常执行，大列表裁剪且 bytes 剔除，并在 finally 触发 gc.collect()
    with (
        patch.object(ao_mod, "_get_process_rss_mb", return_value=200.0),
        patch.object(ao_mod.gc, "collect", wraps=ao_mod.gc.collect) as gc_spy_ok,
    ):
        res_ok = orch.run_job_now("research_os_central_cycle")
    assert res_ok["ok"] is True
    assert res_ok["skipped"] is False
    assert calls == 1
    assert gc_spy_ok.call_count >= 1
    cached = orch.get_cached_payload("research_os_central_cycle")
    assert cached is not None
    assert cached["ok"] is True
    assert "raw" not in cached
    assert len(cached["big_list"]) == 200
    assert cached["big_list"][-1] == 499

    # 3) LLM 缓存有界 LRU 修剪
    with orch._lock:
        for i in range(ao_mod._MAX_LLM_CACHE_ENTRIES + 40):
            orch._llm_market_cache[f"m{i}"] = (float(i), 0.5, {})
            orch._llm_tradfi_cache[f"t{i}"] = (float(i), {})
        orch._trim_llm_caches_locked()
        assert len(orch._llm_market_cache) == ao_mod._MAX_LLM_CACHE_ENTRIES
        assert len(orch._llm_tradfi_cache) == ao_mod._MAX_LLM_CACHE_ENTRIES
        assert "m0" not in orch._llm_market_cache
        assert "t0" not in orch._llm_tradfi_cache


def test_dashboard_caches_are_bounded_lru() -> None:
    assert isinstance(kline_service._KLINE_CACHE, OrderedDict)
    assert isinstance(routes_institutional._OPT_CHAIN_CACHE, OrderedDict)
    assert isinstance(routes_trading_settings._STATUS_SWR_CACHE, OrderedDict)
    assert isinstance(status_builder._JSON_FILE_CACHE, OrderedDict)
    assert isinstance(status_builder._OPTIONS_SUMMARY_CACHE, OrderedDict)
    assert isinstance(status_builder._SPY_SPOTS_CACHE, OrderedDict)
    assert isinstance(status_builder._OLLAMA_PROBE_CACHE, OrderedDict)

    assert 64 <= kline_service._MAX_CACHE_ENTRIES <= 256
    assert 64 <= routes_institutional._MAX_OPT_CHAIN_CACHE_ENTRIES <= 256
    assert 64 <= routes_trading_settings._MAX_STATUS_SWR_ENTRIES <= 256
    assert 64 <= status_builder._MAX_JSON_FILE_CACHE_ENTRIES <= 256
    assert 64 <= status_builder._MAX_OPTIONS_SUMMARY_CACHE_ENTRIES <= 256
    assert 64 <= status_builder._MAX_SPY_SPOTS_CACHE_ENTRIES <= 256
    assert 64 <= status_builder._MAX_OLLAMA_PROBE_CACHE_ENTRIES <= 256

    # 验证 status_builder LRU 淘汰语义（保留热点键）
    tmp_cache: OrderedDict[str, int] = OrderedDict()
    for i in range(64):
        status_builder._lru_set_locked(tmp_cache, f"k{i}", i, 64)
    assert status_builder._lru_get_locked(tmp_cache, "k0") == 0
    status_builder._lru_set_locked(tmp_cache, "k64", 64, 64)
    assert len(tmp_cache) == 64
    assert "k0" in tmp_cache
    assert "k1" not in tmp_cache

    # 验证 routes_trading_settings SWR 缓存写入严格有界（含后台刷新复用 helper）
    orig_swr = OrderedDict(routes_trading_settings._STATUS_SWR_CACHE)
    try:
        with routes_trading_settings._STATUS_SWR_LOCK:
            routes_trading_settings._STATUS_SWR_CACHE.clear()
            for i in range(routes_trading_settings._MAX_STATUS_SWR_ENTRIES + 25):
                routes_trading_settings._set_status_swr_cache_locked((1, f"v{i}"), (float(i), {"i": i}))
            assert len(routes_trading_settings._STATUS_SWR_CACHE) == routes_trading_settings._MAX_STATUS_SWR_ENTRIES
            assert (1, "v0") not in routes_trading_settings._STATUS_SWR_CACHE
            assert (1, f"v{routes_trading_settings._MAX_STATUS_SWR_ENTRIES + 24}") in routes_trading_settings._STATUS_SWR_CACHE
    finally:
        with routes_trading_settings._STATUS_SWR_LOCK:
            routes_trading_settings._STATUS_SWR_CACHE.clear()
            routes_trading_settings._STATUS_SWR_CACHE.update(orig_swr)


def test_causal_maker_backtest_is_bounded_and_deferred(tmp_path: Path) -> None:
    assert ao_mod._DEFAULT_HEAVY_JOB_MAX_RSS_MB <= 1280.0

    snap_dir = tmp_path / "l2_snapshots"
    snap_dir.mkdir(parents=True)
    # 写入一个旧大文件与一个最新小文件，确认仅流式读取最新 1 个且严格受帧数与标量字段限制
    old_fp = snap_dir / "l2_ticks_2026-12-01.jsonl.gz"
    new_fp = snap_dir / "l2_ticks_2026-12-21.jsonl.gz"
    with gzip.open(old_fp, "wt", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts_utc": "2026-12-01T00:00:00Z", "markets": [{"market_id": "OLD", "clob_best_bid_yes": 0.4, "clob_best_ask_yes": 0.5}]}) + "\n")
    with gzip.open(new_fp, "wt", encoding="utf-8") as fh:
        for i in range(60):
            fh.write(
                json.dumps(
                    {
                        "ts_utc": f"2026-12-21T00:00:{i:02d}Z",
                        "markets": [
                            {
                                "market_id": "M1",
                                "underlying_symbol": "BTCUSDT",
                                "clob_best_bid_yes": 0.49,
                                "clob_best_ask_yes": 0.51,
                                "spot_price": 95000.0 + i,
                                "seconds_to_expiry": max(5, 300 - i * 4),
                                "short_interval_sec": 300,
                                "market_prob_yes": 0.5,
                                "extra_bloat": "X" * 4096,
                            }
                        ],
                    }
                )
                + "\n"
            )

    mkt_series, src_name, sig, raw_frames = ao_mod._load_bounded_l2_frames(
        snap_dir,
        max_raw_frames=25,
        max_markets=5,
        max_frames_per_market=20,
        max_read_sec=5.0,
    )
    assert src_name == "l2_ticks_2026-12-21.jsonl.gz"
    assert sig is not None and sig[0] == src_name
    assert raw_frames == 25
    assert "OLD" not in mkt_series
    assert "M1" in mkt_series and len(mkt_series["M1"]) == 20
    assert "extra_bloat" not in mkt_series["M1"][0]

    orch = ao_mod.AutopilotOrchestrator(
        runtime_config_path=tmp_path / "runtime_config.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        auto_register_defaults=True,
    )
    job = orch._jobs["prism_make_causal_backtest"]
    assert job.initial_delay_sec >= 180.0
    assert job.interval_sec >= 1800.0

    # 手动触发一次走通真实回测；随后非手动再触发应命中文件指纹去重跳过
    res1 = orch.run_job_now("prism_make_causal_backtest")
    assert res1["ok"] is True and res1["skipped"] is False
    cached = orch.get_cached_payload("prism_make_causal_backtest")
    assert cached is not None and cached["bounded_window"] is True
    assert cached["source_file"] == "l2_ticks_2026-12-21.jsonl.gz"

    res2 = orch._job_prism_make_causal_backtest()
    assert res2["ok"] is True and res2["skipped"] is True
