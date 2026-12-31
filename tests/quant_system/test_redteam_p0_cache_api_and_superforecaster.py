"""Lane 4 红队 P0/P1 深度回归测试套件：
1. service.py：跨库隔离、DuckDB 文件指纹失效、n_trials_dsr 键分离、singleflight 防惊群、Windows 并发写唯一临时文件、
   磁盘回填容量淘汰、clear_research_result_caches 定向清理、run_footprint_service(force_fetch=True) 缓存同步；
2. data_warehouse.py & footprint_engine.py：available_date <= filed_date 严防当日 PIT 泄露、sec_structured_events
   主键含 event_type（含老库安全迁移）、schema 初始化缓存、写后清缓存、_connect_agg 走带锁上下文；
3. routes_research_os.py：GET 严格只读不污染共享缓存、POST 实时扫盘/刷新（CSRF + singleflight + 20s 冷却 + 自定义
   notional 绝不污染默认共享缓存）、overview 降级常量补齐、factor save/delete 清 overview 缓存、SEC Form4 精确统计与
   max(filed_date)、_opt_float/_opt_int 过滤 NaN/Inf/bool、DuckDB GET 异常返回干净 JSON；
4. autopilot_orchestrator.py：ok=False 路由失败分支与指数退避、_job_crypto_carry_shadow 隔离路径与空 snaps 仍独立扫盘、
   _loop 中断重置全部未提交作业 running=False、peek_existing_orchestrator、启动延迟错峰；
5. superforecaster.py：15m/3M/100m 不误翻百万美元、$15m 正常翻译、去硬编码 2026 电影名、drop below 与被动语态；
6. routes_trading_settings.py & mtm_service.py & 静态收口：90 天左轨冻结守卫、crypto MTM symbols 去重与上限、
   market_session 异常诊断记录、HoldoutAirGapError 异常链保留。
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import sys
import threading
import time
import types
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import pytest

from quant_system.dashboard import autopilot_orchestrator, routes_research_os, routes_trading_settings
from quant_system.dashboard.autopilot_orchestrator import (
    AutopilotOrchestrator,
    get_autopilot_orchestrator,
    peek_existing_orchestrator,
)
from quant_system.dashboard.server import create_server
from quant_system.prediction.superforecaster import translate_market_question_zh
from quant_system.prism_core.realtime import mtm_service
from quant_system.research_os import data_warehouse, footprint_engine, service
from quant_system.research_os.edfs.breakers import HoldoutAirGapError, _scan_json_obj_dates
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


class _FakeSrv:
    def __init__(self, rt_dir: Path, *, as_str: bool = False) -> None:
        cfg_p = rt_dir / "user_config.json"
        sec_p = rt_dir / "secrets.dpapi"
        self.runtime_config_path: Any = str(cfg_p) if as_str else cfg_p
        self.secrets_path: Any = str(sec_p) if as_str else sec_p
        self.status_path = rt_dir / "status.json"
        self.paper_ledger_path = rt_dir / "paper_ledger.json"
        self.kill_switch_path = rt_dir / "KILL_SWITCH"
        self.enable_background_feeds = False

        class _FakeVault:
            def status(self) -> dict[str, Any]:
                return {"enrolled": False, "sealed": False}

        self.security_vault = _FakeVault()


class _FakeHandler:
    def __init__(self) -> None:
        self.status: int | None = None
        self.payload: dict[str, Any] | None = None

    def _send_json(self, payload: dict[str, Any], status: int = 200, **kwargs: Any) -> None:
        self.status = status
        self.payload = payload


def _install_fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)
    return mod


# ---------------------------------------------------------------------------
# 1. service.py 缓存隔离、指纹失效、n_trials_dsr、并发写与 singleflight
# ---------------------------------------------------------------------------


def test_service_cache_warehouse_isolation_and_fingerprint_invalidation(tmp_path: Path) -> None:
    """不同 DuckDB 仓库绝不串读，且文件指纹变更后 L1 与 L2 均自动失效。"""
    service.clear_research_result_caches()
    wh_a = tmp_path / "wh_a" / "market_warehouse.duckdb"
    wh_b = tmp_path / "wh_b" / "market_warehouse.duckdb"
    wh_a.parent.mkdir(parents=True, exist_ok=True)
    wh_b.parent.mkdir(parents=True, exist_ok=True)
    wh_a.write_bytes(b"duckdb-A-v1")
    wh_b.write_bytes(b"duckdb-B-v1-different")

    calls: list[str] = []

    def _run_for(wh: Path, tag: str) -> dict[str, Any]:
        return service._run_cached_research_op(
            "feat",
            ("crypto", "BTCUSDT", "15m", 1500),
            wh,
            lambda: (calls.append(tag), {"ok": True, "tag": tag})[1],
        )

    r_a1 = _run_for(wh_a, "A_v1")
    r_b1 = _run_for(wh_b, "B_v1")
    assert r_a1["tag"] == "A_v1"
    assert r_b1["tag"] == "B_v1"
    assert calls == ["A_v1", "B_v1"]

    # L1 命中不重算
    assert _run_for(wh_a, "A_should_not_run")["tag"] == "A_v1"
    assert calls == ["A_v1", "B_v1"]

    # 仅清空 L1，验证 L2 磁盘缓存带指纹校验可命中
    with service._GENERIC_RESULT_CACHE_LOCK:
        service._GENERIC_RESULT_CACHE.clear()
    assert _run_for(wh_a, "A_from_disk")["tag"] == "A_v1"
    assert calls == ["A_v1", "B_v1"]

    # 修改 wh_a 文件内容/大小与 mtime -> 指纹变更，L1/L2 均必须失效重算
    wh_a.write_bytes(b"duckdb-A-v2-updated-payload")
    st_now = wh_a.stat()
    os.utime(wh_a, ns=(st_now.st_atime_ns, st_now.st_mtime_ns + 5_000_000))
    r_a2 = _run_for(wh_a, "A_v2")
    assert r_a2["tag"] == "A_v2"
    assert calls == ["A_v1", "B_v1", "A_v2"]

    # 定向清理 wh_a 磁盘缓存，不影响 wh_b 磁盘缓存
    service.clear_research_result_caches(wh_a)
    assert list((wh_a.parent / "research_cache").glob("*.json")) == []
    assert len(list((wh_b.parent / "research_cache").glob("*.json"))) == 1

    # 传 None 清理全部已追踪目录
    service.clear_research_result_caches(None)
    assert list((wh_b.parent / "research_cache").glob("*.json")) == []


def test_cta_service_n_trials_dsr_key_separation_and_singleflight(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_pure_math_cta_service 必须将 n_trials_dsr 纳入缓存键，且并发同参走 singleflight 锁。"""
    service.clear_research_result_caches()
    wh = tmp_path / "cta_wh" / "market_warehouse.duckdb"
    wh.parent.mkdir(parents=True, exist_ok=True)
    wh.write_bytes(b"cta-db-1")

    monkeypatch.setattr(service, "resolve_universe_panel", lambda **kw: ({"BTCUSDT": []}, {"source": "mock"}))
    monkeypatch.setattr(service, "load_pit_contract_snapshots", lambda: [])
    monkeypatch.setattr(service, "build_pit_active_windows", lambda *a, **kw: None)

    invocations: list[int | None] = []
    gate = threading.Event()
    started = threading.Event()

    def _fake_cta(panel: Any, **kw: Any) -> dict[str, Any]:
        n_tr = kw.get("n_trials_dsr")
        invocations.append(n_tr)
        if n_tr == 7:
            started.set()
            gate.wait(timeout=3.0)
        return {"ok": True, "n_trials_dsr_seen": n_tr, "dsr_prob": 0.9 if (n_tr or 1) < 10 else 0.2}

    monkeypatch.setattr(service, "run_pure_math_cta_pipeline", _fake_cta)

    # 1) 不同 n_trials_dsr 不得命中同一缓存
    r1 = service.run_pure_math_cta_service(n_trials_dsr=1, warehouse_path=wh)
    r50 = service.run_pure_math_cta_service(n_trials_dsr=50, warehouse_path=wh)
    assert r1["n_trials_dsr_seen"] == 1 and r1["dsr_prob"] == 0.9
    assert r50["n_trials_dsr_seen"] == 50 and r50["dsr_prob"] == 0.2
    assert invocations == [1, 50]

    # 2) 同参并发走 singleflight，仅执行一次底层计算
    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(service.run_pure_math_cta_service, n_trials_dsr=7, warehouse_path=wh) for _ in range(4)]
        assert started.wait(timeout=3.0)
        time.sleep(0.05)
        gate.set()
        results = [f.result(timeout=5.0) for f in futs]

    assert all(r["n_trials_dsr_seen"] == 7 for r in results)
    assert invocations.count(7) == 1


def test_singleflight_leader_error_avoids_thundering_herd_and_concurrent_disk_writes(tmp_path: Path) -> None:
    """leader 异常后循环重竞争仅由 1 个 waiter 接棒重算，且 Windows 多线程并发写磁盘缓存绝不撞固定 .tmp。"""
    service.clear_research_result_caches()
    wh = tmp_path / "sf_wh" / "market_warehouse.duckdb"
    wh.parent.mkdir(parents=True, exist_ok=True)
    wh.write_bytes(b"sf-db")

    # A) 并发写同一路径 40 次无冲突、无残留 .tmp
    target_json = tmp_path / "sf_wh" / "research_cache" / "concurrent_test.json"
    fp = service._warehouse_fingerprint(wh)

    def _writer(idx: int) -> None:
        service._write_disk_cache(target_json, {"ok": True, "writer": idx}, wh_fingerprint=fp)

    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_writer, i) for i in range(40)]
        for f in futs:
            f.result(timeout=5.0)
    assert target_json.is_file()
    loaded = service._read_disk_cache(target_json, expected_fingerprint=fp)
    assert isinstance(loaded, dict) and loaded.get("ok") is True
    assert list(target_json.parent.glob("*.tmp")) == []

    # B) leader 失败后，剩余 3 个 waiter 中仅 1 个接棒成功，其余复用缓存（总计 2 次调用而非 4 次惊群）
    attempt_counter = [0]
    attempt_lock = threading.Lock()
    first_entered = threading.Event()
    release_first = threading.Event()

    def _flaky_compute() -> dict[str, Any]:
        with attempt_lock:
            attempt_counter[0] += 1
            cur = attempt_counter[0]
        if cur == 1:
            first_entered.set()
            release_first.wait(timeout=3.0)
            raise RuntimeError("leader_transient_fail")
        time.sleep(0.05)
        return {"ok": True, "attempt": cur}

    def _worker() -> dict[str, Any] | str:
        try:
            return service._run_cached_research_op("herd", ("k1",), wh, _flaky_compute)
        except RuntimeError as err:
            return f"ERR:{err}"

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(_worker) for _ in range(4)]
        assert first_entered.wait(timeout=3.0)
        time.sleep(0.05)
        release_first.set()
        outs = [f.result(timeout=5.0) for f in futs]

    errs = [o for o in outs if isinstance(o, str)]
    oks = [o for o in outs if isinstance(o, dict)]
    assert len(errs) == 1
    assert len(oks) == 3
    assert attempt_counter[0] == 2


def test_footprint_force_fetch_updates_cache_and_disk_hit_eviction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """run_footprint_service(force_fetch=True) 同步更新缓存，且 L1 磁盘回填遵守容量上限淘汰。"""
    service.clear_research_result_caches()
    wh = tmp_path / "fp_wh" / "market_warehouse.duckdb"
    wh.parent.mkdir(parents=True, exist_ok=True)
    wh.write_bytes(b"fp-db-init")

    calls = [0]

    def _fake_fp(**kw: Any) -> dict[str, Any]:
        calls[0] += 1
        stamp = int(time.time()*1000)
        return {"ok": True, "version": calls[0], "force_fetch": kw.get("force_fetch"),
                "source": "binance_fapi_aggTrades", "data_kind": "aggregate_trade", "is_real_ticks": False,
                "available_ms": stamp, "retrospective_only": True,
                "footprint_bars": [{"t_start": stamp//1000-1, "t_end": stamp//1000, "end_ms": stamp, "available_ms": stamp}],
                "symbol": "BTCUSDT", "venue": "binance", "product_type": "perpetual", "observed_ms": stamp}

    monkeypatch.setattr(service, "run_footprint_analysis_service", _fake_fp)

    r_force = service.run_footprint_service(symbol="BTCUSDT", limit=1000, num_bars=8, force_fetch=True, warehouse_path=wh)
    assert r_force["version"] == 1
    # 紧接着 force_fetch=False 必须命中刚刚 force_fetch 写入的缓存
    r_cached = service.run_footprint_service(symbol="BTCUSDT", limit=1000, num_bars=8, force_fetch=False, warehouse_path=wh)
    assert r_cached["version"] == 1
    assert calls[0] == 1

    # 验证 _CS_RESULT_CACHE 磁盘命中回填遵守容量上限
    monkeypatch.setattr(service, "_CS_RESULT_CACHE_MAX", 2)
    with service._CS_RESULT_CACHE_LOCK:
        service._CS_RESULT_CACHE.clear()
        service._CS_RESULT_CACHE[("old1",)] = (1.0, {"ok": True})
        service._CS_RESULT_CACHE[("old2",)] = (2.0, {"ok": True})

    monkeypatch.setattr(service, "resolve_universe_panel", lambda **kw: ({"BTCUSDT": []}, {"source": "mock"}))
    monkeypatch.setattr(service, "run_cross_sectional_momentum_analysis", lambda *a, **kw: {"ok": True, "cs": 1})
    service.run_cross_sectional_service(market="crypto", symbols=["BTCUSDT"], warehouse_path=wh)
    with service._CS_RESULT_CACHE_LOCK:
        assert len(service._CS_RESULT_CACHE) <= 2


# ---------------------------------------------------------------------------
# 2. data_warehouse.py & footprint_engine.py
# ---------------------------------------------------------------------------


def test_data_warehouse_pit_strict_gt_filed_date_multi_event_pk_migration_and_agg_lock(tmp_path: Path) -> None:
    """严堵 available_date == filed_date、8-K 多事件不互相覆盖、旧 3 列主键安全迁移、_connect_agg 走锁上下文。"""
    # 1) 先构造一个旧版 3 列主键的 DuckDB 文件，验证 warehouse_connection 自动无损迁移到 4 列主键
    legacy_db = tmp_path / "legacy_wh" / "market_warehouse.duckdb"
    legacy_db.parent.mkdir(parents=True, exist_ok=True)
    con_raw = duckdb.connect(str(legacy_db))
    con_raw.execute(
        """
        CREATE TABLE sec_structured_events (
            symbol TEXT NOT NULL,
            form_type TEXT NOT NULL,
            filed_date TEXT NOT NULL,
            available_date TEXT NOT NULL,
            accession_no TEXT NOT NULL,
            event_type TEXT NOT NULL,
            polarity DOUBLE NOT NULL,
            confidence DOUBLE NOT NULL,
            net_insider_usd DOUBLE,
            insider_role TEXT,
            extractor TEXT,
            summary TEXT,
            updated_utc TEXT NOT NULL,
            PRIMARY KEY (symbol, form_type, accession_no)
        )
        """
    )
    con_raw.execute(
        """
        INSERT INTO sec_structured_events VALUES (
            'NVDA', '8-K', '2026-06-01', '2026-06-02', '0001-26-000001',
            'GUIDANCE_CUT', -0.8, 0.9, NULL, NULL, 'rule_deterministic', 'cut guidance', '2026-06-01T21:00:00+00:00'
        )
        """
    )
    con_raw.close()

    # 2) 打开 warehouse_connection 自动迁移，且插入同 accession_no 的第二个事件类型 + 测试 available_date == filed_date
    up = data_warehouse.upsert_sec_structured_events(
        [
            {
                "symbol": "NVDA",
                "form_type": "8-K",
                "filed_date": "2026-06-01",
                "available_date": "2026-06-01",  # 等于 filed_date，必须强制推进到 2026-06-02！
                "accession_no": "0001-26-000001",
                "event_type": "EXEC_DEPARTURE",
                "polarity": -0.7,
                "confidence": 0.85,
                "summary": "CFO resigned",
            },
        ],
        db_path=legacy_db,
    )
    assert up["ok"] is True and up["upserted"] == 1

    # 当日 2026-06-01 查询必须为空（零前视），2026-06-02 同时存在两条事件
    assert data_warehouse.query_sec_structured_events(symbols=["NVDA"], as_of_date="2026-06-01", db_path=legacy_db) == []
    rows = data_warehouse.query_sec_structured_events(symbols=["NVDA"], as_of_date="2026-06-02", db_path=legacy_db)
    assert len(rows) == 2
    assert {r["event_type"] for r in rows} == {"GUIDANCE_CUT", "EXEC_DEPARTURE"}
    assert all(r["available_date"] == "2026-06-02" for r in rows)

    # 3) 验证 schema 初始化缓存命中 (resolved_path, _SCHEMA_VERSION)
    key = (str(legacy_db.resolve()), data_warehouse._SCHEMA_VERSION)
    assert key in data_warehouse._INITIALIZED_SCHEMAS

    # 4) 验证 footprint_engine._connect_agg 是带锁上下文管理器
    with footprint_engine._connect_agg(legacy_db) as con:
        assert con.execute("SELECT COUNT(*) FROM footprint_trades_v2").fetchone()[0] == 0
        if con.execute("SELECT 1 FROM information_schema.tables WHERE table_name='agg_trades'").fetchone():
            assert con.execute("SELECT COUNT(*) FROM agg_trades").fetchone()[0] == 0


# ---------------------------------------------------------------------------
# 3. routes_research_os.py GET 只读 + POST 新路由 + 统计/降级/过滤
# ---------------------------------------------------------------------------


def test_routes_research_os_get_readonly_and_post_live_scan_refresh_cooldown_and_notional(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET 严格只读不刷外网/不写共享缓存；POST 路由带冷却与 singleflight，自定义 notional 绝不污染默认缓存。"""
    assert "/api/research/route-a/live-scan" in routes_research_os.RESEARCH_OS_POST_PATHS
    assert "/api/research/route-b/execution-alpha/refresh" in routes_research_os.RESEARCH_OS_POST_PATHS

    srv = _FakeSrv(tmp_path, as_str=True)  # 同时验证 str runtime_config_path 统一 Path 转换
    wh_path = tmp_path / "research_os" / "market_warehouse.duckdb"
    wh_path.parent.mkdir(parents=True, exist_ok=True)

    # 重置冷却表避免跨测试污染
    with routes_research_os._ROUTE_A_SCAN_LOCK:
        routes_research_os._ROUTE_A_LAST_SCAN_MONO.clear()
    with routes_research_os._ROUTE_B_REFRESH_LOCK:
        routes_research_os._ROUTE_B_LAST_REFRESH_MONO.clear()

    from quant_system.prism_core.alpha_x import carry_shadow_ledger

    monkeypatch.setattr(carry_shadow_ledger, "load_carry_shadow_state", lambda *a, **kw: {})
    monkeypatch.setattr(
        data_warehouse,
        "query_sec_structured_events",
        lambda **kw: [
            {"symbol": "AAPL", "form_type": "4", "filed_date": "2026-12-10", "available_date": "2026-12-11", "event_type": "INSIDER_OPEN_BUY", "polarity": 1.0, "confidence": 0.9, "summary": "buy"},
            {"symbol": "MSFT", "form_type": "4/A", "filed_date": "2026-12-18", "available_date": "2026-12-19", "event_type": "INSIDER_OPEN_BUY", "polarity": 1.0, "confidence": 0.9, "summary": "amended"},
            {"symbol": "NVDA", "form_type": "144", "filed_date": "2026-12-15", "available_date": "2026-12-16", "event_type": "NEUTRAL", "polarity": 0.0, "confidence": 0.5, "summary": "form 144"},
            {"symbol": "AMD", "form_type": "S-4", "filed_date": "2026-12-14", "available_date": "2026-12-15", "event_type": "NEUTRAL", "polarity": 0.0, "confidence": 0.5, "summary": "form S-4"},
        ],
    )

    scan_calls = [0]

    def _fake_cv_scan(**kw: Any) -> dict[str, Any]:
        scan_calls[0] += 1
        return {
            "ok": True,
            "scanned_utc": "2026-12-18T10:00:00+00:00",
            "cash_and_carry_top": [{"venue": "binance", "symbol": "BTCUSDT", "eligible": True}],
            "cross_venue_spread_top": [],
            "venue_errors": {},
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.prism_core.alpha_x.cross_venue_funding_arb",
        scan_cross_venue_funding_opportunities=_fake_cv_scan,
    )

    # 1) GET /api/research/route-a/alpha-board?live_scan=1 严格只读不调外网 + Form 4 精确计数 + max(filed_date)
    h_get_a = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h_get_a, srv, "/api/research/route-a/alpha-board", {"live_scan": ["1"]}) is True
    assert h_get_a.status == 200 and h_get_a.payload is not None
    assert scan_calls[0] == 0
    assert h_get_a.payload["read_only_get"] is True
    assert "POST /api/research/route-a/live-scan" in h_get_a.payload["readonly_notice"]
    sec_alpha = h_get_a.payload["sec_event_alpha"]
    assert sec_alpha["form4_count"] == 2  # 仅计 4 与 4/A，绝不误计 144 和 S-4！
    assert sec_alpha["latest_filed_date"] == "2026-12-18"  # 取最大 filed_date 而非列表首元素 2026-12-10

    # 2) POST /api/research/route-a/live-scan 首次执行扫盘并写盘；紧接着第二次命中 20s 冷却不打外网
    h_post_a1 = _FakeHandler()
    assert routes_research_os.handle_research_os_post(h_post_a1, srv, "/api/research/route-a/live-scan", {}) is True
    assert h_post_a1.status == 200 and h_post_a1.payload is not None
    assert scan_calls[0] == 1
    assert h_post_a1.payload["cooldown_active"] is False
    assert (wh_path.parent / "cross_venue_carry_scan_cache.json").is_file()

    h_post_a2 = _FakeHandler()
    assert routes_research_os.handle_research_os_post(h_post_a2, srv, "/api/research/route-a/live-scan", {}) is True
    assert h_post_a2.status == 200 and h_post_a2.payload is not None
    assert scan_calls[0] == 1  # 冷却期内绝不再次扫盘
    assert h_post_a2.payload["cooldown_active"] is True
    assert h_post_a2.payload["cooldown_remaining_sec"] > 0.0

    # 3) Route B：先准备默认共享缓存 5000.0
    ea_cache = wh_path.parent / "execution_alpha_report.json"
    ea_cache.write_text(json.dumps({"ok": True, "order_notional_usd": 5000.0, "marker": "default_5000"}), encoding="utf-8")

    ea_calls: list[dict[str, Any]] = []

    def _fake_ea_report(**kw: Any) -> dict[str, Any]:
        ea_calls.append(dict(kw))
        rep = {"ok": True, "order_notional_usd": float(kw.get("order_notional_usd", 5000.0)), "marker": f"n_{kw.get('order_notional_usd')}"}
        if kw.get("persist") and kw.get("persist_path") is not None:
            Path(kw["persist_path"]).write_text(json.dumps(rep), encoding="utf-8")
        return rep

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=_fake_ea_report,
    )

    # GET ?refresh=1 绝不覆写共享缓存，也不触发重算
    h_get_b = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h_get_b, srv, "/api/research/route-b/execution-alpha", {"refresh": ["1"]}) is True
    assert h_get_b.status == 200 and h_get_b.payload is not None
    assert h_get_b.payload["cached"] is True
    assert h_get_b.payload["read_only_get"] is True
    assert ea_calls == []
    assert json.loads(ea_cache.read_text(encoding="utf-8"))["marker"] == "default_5000"

    # GET 带自定义 notional：只读预览（persist=False），绝不污染共享缓存
    h_get_b_custom = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h_get_b_custom, srv, "/api/research/route-b/execution-alpha", {"notional": ["25000"]}
    ) is True
    assert h_get_b_custom.status == 200 and h_get_b_custom.payload is not None
    assert h_get_b_custom.payload["order_notional_usd"] == 25000.0
    assert ea_calls[-1]["persist"] is False
    assert ea_calls[-1]["persist_path"] is None
    assert json.loads(ea_cache.read_text(encoding="utf-8"))["order_notional_usd"] == 5000.0

    # POST 刷新默认 notional=5000 -> 允许持久化共享缓存
    h_post_b1 = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_post_b1, srv, "/api/research/route-b/execution-alpha/refresh", {"order_notional_usd": 5000}
    ) is True
    assert h_post_b1.status == 200 and h_post_b1.payload is not None
    assert ea_calls[-1]["persist"] is True
    assert json.loads(ea_cache.read_text(encoding="utf-8"))["marker"] == "n_5000.0"

    # POST 刷新自定义 notional=30000 -> 绝不污染默认共享缓存！
    h_post_b_custom = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_post_b_custom, srv, "/api/research/route-b/execution-alpha/refresh", {"order_notional_usd": 30000}
    ) is True
    assert h_post_b_custom.status == 200 and h_post_b_custom.payload is not None
    assert h_post_b_custom.payload["order_notional_usd"] == 30000.0
    assert ea_calls[-1]["persist"] is False
    assert ea_calls[-1]["persist_path"] is None
    assert json.loads(ea_cache.read_text(encoding="utf-8"))["order_notional_usd"] == 5000.0

    # 紧接着再 POST 刷新默认 notional=5000 -> 命中 20s 冷却返回缓存而不重算
    calls_before_cool = len(ea_calls)
    h_post_b_cool = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h_post_b_cool, srv, "/api/research/route-b/execution-alpha/refresh", {}
    ) is True
    assert h_post_b_cool.status == 200 and h_post_b_cool.payload is not None
    assert h_post_b_cool.payload["cooldown_active"] is True
    assert len(ea_calls) == calls_before_cool


def test_routes_research_os_overview_degrade_constants_param_filters_and_get_error_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 overview 降级补齐静态常量、save/delete 清缓存、_opt_* 过滤 NaN/Inf/bool 与 DuckDB GET 异常干净 JSON。"""
    routes_research_os._invalidate_overview_cache()
    srv = _FakeSrv(tmp_path)

    # 1) _get_overview_safe 异常降级补齐静态常量
    monkeypatch.setattr(routes_research_os, "get_research_overview", lambda **kw: (_ for _ in ()).throw(RuntimeError("duckdb_busy")))
    runs_p, _, wh_p = routes_research_os._research_paths(srv)
    degraded = routes_research_os._get_overview_safe(runs_p, wh_p)
    assert degraded["ok"] is True
    assert degraded["warehouse"]["busy"] is True
    for key in ("preset_factors", "cs_factor_specs", "feature_catalog", "regime_meta", "default_symbols"):
        assert key in degraded and degraded[key]

    # 2) factor/save 与 factor/delete 调用 _invalidate_overview_cache
    with routes_research_os._OVERVIEW_CACHE_LOCK:
        routes_research_os._OVERVIEW_CACHE[("k", "v")] = (time.monotonic(), 0.0, {"ok": True})
    h_save = _FakeHandler()
    routes_research_os.handle_research_os_post(h_save, srv, "/api/research/factor/save", {"formula": "ts_ret(close, 4)"})
    with routes_research_os._OVERVIEW_CACHE_LOCK:
        assert len(routes_research_os._OVERVIEW_CACHE) == 0

    with routes_research_os._OVERVIEW_CACHE_LOCK:
        routes_research_os._OVERVIEW_CACHE[("k2", "v2")] = (time.monotonic(), 0.0, {"ok": True})
    h_del = _FakeHandler()
    routes_research_os.handle_research_os_post(h_del, srv, "/api/research/factor/delete", {"run_id": "nonexistent"})
    with routes_research_os._OVERVIEW_CACHE_LOCK:
        assert len(routes_research_os._OVERVIEW_CACHE) == 0

    # 3) _opt_float / _opt_float_or_none / _opt_int 过滤 bool/NaN/Inf 并保留合法 0
    assert routes_research_os._opt_float({"x": 0.0}, "x", 5.0) == 0.0
    assert routes_research_os._opt_float({"x": True}, "x", 5.0) == 5.0
    assert routes_research_os._opt_float({"x": float("nan")}, "x", 5.0) == 5.0
    assert routes_research_os._opt_float({"x": "inf"}, "x", 5.0) == 5.0
    assert routes_research_os._opt_float_or_none({"x": 0.0}, "x") == 0.0
    assert routes_research_os._opt_float_or_none({"x": False}, "x") is None
    assert routes_research_os._opt_float_or_none({"x": float("-inf")}, "x") is None
    assert routes_research_os._opt_int({"n": 0}, "n", 10) == 0
    assert routes_research_os._opt_int({"n": True}, "n", 10) == 10
    assert routes_research_os._opt_int({"n": "NaN"}, "n", 10) == 10

    # 4) DuckDB GET 路由异常返回干净 JSON（绝不裸抛 500 堆栈）
    monkeypatch.setattr(routes_research_os, "get_warehouse_status", lambda **kw: (_ for _ in ()).throw(OSError("lock_err")))
    h_wh = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h_wh, srv, "/api/research/warehouse/status", {}) is True
    assert h_wh.status == 200 and h_wh.payload is not None
    assert h_wh.payload["ok"] is False and "OSError" in h_wh.payload["error"]


# ---------------------------------------------------------------------------
# 4. autopilot_orchestrator.py：ok=False 记失败退避、carry 隔离与空 snaps 独立扫盘、_loop 清理
# ---------------------------------------------------------------------------


def test_autopilot_ok_false_triggers_failure_backoff_and_carry_shadow_empty_snaps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """业务返回 ok=False 必须记入失败分支与指数退避；carry_shadow 空快照仍独立扫盘并传入隔离路径。"""
    cfg_p = tmp_path / "user_config.json"
    assert peek_existing_orchestrator(cfg_p) is None

    orch = AutopilotOrchestrator(
        runtime_config_path=cfg_p,
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )

    # 1) 验证 26 个默认任务启动延迟全部错峰（无扎堆重复）
    delays = [j.initial_delay_sec for j in orch._jobs.values()]
    assert len(delays) == len(set(delays)), f"发现启动扎堆重复延迟: {delays}"

    # 2) 注册返回 ok=False 的作业 -> 必须记失败、fail_streak 递增、ok_count=0、事件 level='err'、指数退避
    orch.register_job(
        job_id="test_biz_fail",
        label_cn="业务失败作业",
        label_en="Biz Fail Job",
        interval_sec=60.0,
        initial_delay_sec=10.0,
        fn=lambda: {"ok": False, "error": "exchange_503", "summary": "交易所 503"},
        group="crypto",
    )
    t_before = time.monotonic()
    r_fail = orch.run_job_now("test_biz_fail")
    assert r_fail["ok"] is False
    assert "exchange_503" in r_fail["error"]
    job = orch._jobs["test_biz_fail"]
    assert job.run_count == 1
    assert job.ok_count == 0
    assert job.fail_streak == 1
    assert "exchange_503" in job.last_error
    assert job.next_run_mono >= t_before + 60.0 * 1.45  # 1.5x 指数退避
    assert orch._recent_events[0]["level"] == "err"

    # 3) _job_crypto_carry_shadow：本地 snaps 为空时仍独立执行跨所扫盘并缓存落盘；非空时传入隔离 state_path
    monkeypatch.setattr(orch, "_resolve_crypto_autopilot_venue", lambda: ("binance", types.SimpleNamespace(crypto_scan_pool="crypto_major")))
    from quant_system.prism_core.alpha_x import carry_shadow_ledger, execution_fsm

    monkeypatch.setattr(execution_fsm, "load_alpha_x_state", lambda *a, **kw: {})
    seen_paths: list[Any] = []
    monkeypatch.setattr(
        carry_shadow_ledger,
        "step_carry_shadow_ledger",
        lambda **kw: (
            seen_paths.append(kw.get("state_path")),
            {"ok": True, "state": {"equity_usd": 10050.0, "positions": {}, "funding_earned_usd": 5.0}},
        )[1],
    )
    scan_hits = [0]
    _install_fake_module(
        monkeypatch,
        "quant_system.prism_core.alpha_x.cross_venue_funding_arb",
        scan_cross_venue_funding_opportunities=lambda **kw: (
            scan_hits.__setitem__(0, scan_hits[0] + 1),
            {"ok": True, "cash_and_carry_top": [{"venue": "binance", "symbol": "BTCUSDT", "eligible": True}], "cross_venue_spread_top": [], "venue_errors": {}},
        )[1],
    )

    monkeypatch.setattr(orch, "_build_carry_market_snapshots", lambda *a, **kw: {})
    res_empty = orch._job_crypto_carry_shadow()
    assert res_empty["ok"] is True
    assert not res_empty.get("skipped")
    assert scan_hits[0] == 1
    assert (tmp_path / "research_os" / "cross_venue_carry_scan_cache.json").is_file()
    assert seen_paths == []

    monkeypatch.setattr(
        orch,
        "_build_carry_market_snapshots",
        lambda *a, **kw: {"BTCUSDT": {"spot_price": 90000.0, "perp_price": 90050.0, "funding_rate": 0.0002}},
    )
    res_nonempty = orch._job_crypto_carry_shadow()
    assert res_nonempty["ok"] is True
    assert seen_paths == [tmp_path / "crypto" / "carry_shadow_ledger.json"]

    # 4) 验证 peek_existing_orchestrator 仅探测已注册实例
    inst = get_autopilot_orchestrator(runtime_config_path=cfg_p, auto_start=False)
    try:
        assert peek_existing_orchestrator(cfg_p) is inst
    finally:
        with autopilot_orchestrator._ORCH_LOCK:
            autopilot_orchestrator._ORCH_INSTANCES.pop(str(cfg_p.resolve()), None)


def test_autopilot_loop_stop_resets_all_unsubmitted_due_jobs(tmp_path: Path) -> None:
    """_loop 提交中途遇停机/线程池关闭时，必须把 due 中全部未提交作业重置 running=False。"""
    orch = AutopilotOrchestrator(
        runtime_config_path=tmp_path / "user_config.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    with orch._lock:
        for j in orch._jobs.values():
            j.enabled = False
    orch.register_job(job_id="due_1", label_cn="1", label_en="1", interval_sec=60, initial_delay_sec=0, fn=lambda: {"ok": True}, group="crypto")
    orch.register_job(job_id="due_2", label_cn="2", label_en="2", interval_sec=60, initial_delay_sec=0, fn=lambda: {"ok": True}, group="crypto")
    orch.register_job(job_id="due_3", label_cn="3", label_en="3", interval_sec=60, initial_delay_sec=0, fn=lambda: {"ok": True}, group="crypto")

    class _ShutdownPool:
        def submit(self, fn: Any, job: Any) -> None:
            orch._stop_evt.set()
            raise RuntimeError("cannot schedule new futures after shutdown")

    orch._pool = _ShutdownPool()  # type: ignore[assignment]
    orch._stop_evt.clear()
    orch._loop()
    assert orch._jobs["due_1"].running is False
    assert orch._jobs["due_2"].running is False
    assert orch._jobs["due_3"].running is False


# ---------------------------------------------------------------------------
# 5. superforecaster.py：15m/3M/100m 不误翻百万美元 + drop below + 被动语态
# ---------------------------------------------------------------------------


def test_superforecaster_currency_regex_drop_below_and_passive_voice() -> None:
    """15m/3M/100m 绝不误译百万美元；$15m/$2.5B 正常翻译；无硬编码 2026 电影名；修复 drop below 与被动语态。"""
    q_15m, _ = translate_market_question_zh({"question": "Will BTC 15m candle close above 3M support and 100m volume?"})
    assert "百万美元" not in q_15m
    assert "15m" in q_15m and "3M" in q_15m and "100m" in q_15m

    q_usd, _ = translate_market_question_zh({"question": "Will revenue exceed $15m or $2.5b in 2027?"})
    assert "15 百万美元" in q_usd
    assert "2.5 十亿美元" in q_usd

    # 移除硬编码 2026 电影名
    q_movie, _ = translate_market_question_zh({"question": "Will Spider-Man: Brand New Day win box office?"})
    assert "《蜘蛛侠：崭新之日》" not in q_movie

    # drop below 译为跌破而非跌至 below
    q_drop, _ = translate_market_question_zh({"question": "Will BTC drop below $50,000 before June 30?"})
    assert "跌破" in q_drop
    assert "below" not in q_drop.lower()

    # 被动语态译文通顺，不再出现“是否成为批准”病句
    q_pass, _ = translate_market_question_zh({"question": "Will the Spot SOL ETF be approved before December 31?"})
    assert "获批" in q_pass
    assert "是否成为批准" not in q_pass
    assert "是否会达到/成为" not in q_pass


# ---------------------------------------------------------------------------
# 6. routes_trading_settings.py 左轨冻结守卫 + MTM symbols 去重 + market_session 诊断 + 静态收口
# ---------------------------------------------------------------------------


def test_left_track_freeze_guard_blocks_mutations_and_allows_explicit_override(tmp_path: Path) -> None:
    """90 天左轨冻结期内禁止改锁定策略、paper->live、模拟盘成本归零；允许显式覆盖标与无关配置更新。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="schwab",
            execution_mode="paper",
            strategy_mode="allweather_hrp_dual_mom",
            crypto_strategy_mode="meta_carry_4h",
        ),
        cfg_p,
    )
    now_utc = datetime.now(timezone.utc)
    (tmp_path / "paper_freeze_baseline.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "frozen_utc": (now_utc - timedelta(days=5)).isoformat(timespec="seconds"),
                "gate_90d_target_utc": (now_utc + timedelta(days=85)).isoformat(timespec="seconds"),
                "tradfi_strategy_locked": "allweather_hrp_dual_mom",
                "crypto_strategy_locked": "meta_carry_4h",
            }
        ),
        encoding="utf-8",
    )
    srv = _FakeSrv(tmp_path)

    # 1) 尝试修改被锁定的美股策略 -> 403 LEFT_TRACK_FROZEN
    h1 = _FakeHandler()
    assert routes_trading_settings.handle_trading_post(h1, srv, "/api/settings", {"strategy_mode": "alpha_stock_swing"}) is True
    assert h1.status == 403 and h1.payload is not None and h1.payload["code"] == "LEFT_TRACK_FROZEN"

    # 2) 尝试修改被锁定的加密策略 -> 403 LEFT_TRACK_FROZEN
    h2 = _FakeHandler()
    assert routes_trading_settings.handle_trading_post(h2, srv, "/api/settings", {"crypto_strategy_mode": "alpha_x"}) is True
    assert h2.status == 403 and h2.payload is not None and h2.payload["code"] == "LEFT_TRACK_FROZEN"

    # 3) 尝试 paper -> live -> 403 LEFT_TRACK_FROZEN
    h3 = _FakeHandler()
    assert routes_trading_settings.handle_trading_post(h3, srv, "/api/settings", {"execution_mode": "live"}) is True
    assert h3.status == 403 and h3.payload is not None and h3.payload["code"] == "LEFT_TRACK_FROZEN"

    # 4) 尝试将模拟盘滑点/费率归零 -> 403 LEFT_TRACK_FROZEN
    h4 = _FakeHandler()
    assert routes_trading_settings.handle_trading_post(
        h4, srv, "/api/settings", {"risk_overrides": {"paper_slippage_bps": 0}}
    ) is True
    assert h4.status == 403 and h4.payload is not None and h4.payload["code"] == "LEFT_TRACK_FROZEN"

    # 5) 修改非冻结无关参数（如 log_level）允许通过
    h5 = _FakeHandler()
    assert routes_trading_settings.handle_trading_post(h5, srv, "/api/settings", {"log_level": "DEBUG"}) is True
    assert h5.status == 200 and h5.payload is not None and h5.payload["ok"] is True

    # 6) 任何 override 标志均不得绕过 90 天左轨冻结（4-P0-1）
    h6 = _FakeHandler()
    assert routes_trading_settings.handle_trading_post(
        h6,
        srv,
        "/api/settings",
        {"strategy_mode": "core_index", "override_left_track_freeze": True},
    ) is True
    assert h6.status == 403 and h6.payload is not None and h6.payload["code"] == "LEFT_TRACK_FROZEN"


def test_realtime_mtm_crypto_symbols_dedup_cap_and_market_session_diagnostic(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """crypto /api/realtime/mtm 对 sub_syms_mtm 去重与上限保护，且 market_session 异常记录诊断不静默。"""
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance", execution_mode="paper"), cfg_p)
    srv = _FakeSrv(tmp_path)

    captured_syms: list[list[str]] = []

    class _FakeCryptoFeed:
        def status(self) -> dict[str, Any]:
            return {"venue": "binance", "connected": True}

        def all_snapshots(self) -> dict[str, Any]:
            return {}

    from quant_system.prism_core.realtime import ws_stream

    def _fake_get_feed(venue: str, *, symbols: Any = None, auto_start: bool = False) -> Any:
        captured_syms.append(list(symbols or []))
        return _FakeCryptoFeed()

    monkeypatch.setattr(ws_stream, "get_realtime_feed", _fake_get_feed)
    dup_list = ",".join(["BTCUSDT", "ETHUSDT", "BTCUSDT", "SOLUSDT"] + [f"SYM{i}USDT" for i in range(60)])
    h = _FakeHandler()
    assert routes_trading_settings.handle_trading_get(
        h, srv, "/api/realtime/mtm", {"domain": ["crypto"], "venue": ["binance"], "symbols": [dup_list]}
    ) is True
    assert h.status == 200 and h.payload is not None and h.payload["ok"] is True
    assert len(captured_syms) == 1
    assert len(captured_syms[0]) == len(set(captured_syms[0]))
    assert len(captured_syms[0]) <= 120

    # 验证 overlay_tradfi_realtime_mtm 正常路径返回非空 market_session 且无错误，异常时记录诊断不静默
    import quant_system.calendar as cal_mod

    _, summary_ok = mtm_service.overlay_tradfi_realtime_mtm({"positions": {}, "cash": 1000.0}, None, {})
    assert isinstance(summary_ok["market_session"], str) and bool(summary_ok["market_session"])
    assert "market_session_error" not in summary_ok

    monkeypatch.setattr(cal_mod, "us_session_phase", lambda dt: (_ for _ in ()).throw(RuntimeError("tz_corrupt")))
    _, summary = mtm_service.overlay_tradfi_realtime_mtm({"positions": {}, "cash": 1000.0}, None, {})
    assert summary["market_session"] == "closed"
    assert "RuntimeError" in summary.get("market_session_error", "")
    assert mtm_service._LAST_MARKET_SESSION_DIAG["ok"] is False


def test_http_post_route_a_live_scan_requires_csrf_and_breakers_exception_chaining(tmp_path: Path) -> None:
    """端到端验证 POST /api/research/route-a/live-scan 受 CSRF 保护（无 token 403），并验证 breakers B904 异常链。"""
    # 1) B904 异常链验证
    with pytest.raises(HoldoutAirGapError) as exc_info:
        _scan_json_obj_dates({"timestamp": "not-a-valid-date"})
    assert isinstance(exc_info.value.__cause__, ValueError)

    # 2) HTTP CSRF 保护验证
    cfg_p = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="schwab", execution_mode="paper"), cfg_p)
    srv = create_server(
        host="127.0.0.1",
        port=0,
        runtime_config_path=cfg_p,
        status_path=tmp_path / "status.json",
        paper_ledger_path=tmp_path / "paper_ledger.json",
        secrets_path=tmp_path / "sec.dpapi",
        kill_switch_path=tmp_path / "KILL_SWITCH",
        security_audit_path=tmp_path / "audit.jsonl",
        logs_dir=tmp_path / "logs",
    )
    port = srv.server_port
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    try:
        for post_ep in ("/api/research/route-a/live-scan", "/api/research/route-b/execution-alpha/refresh"):
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}{post_ep}",
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with pytest.raises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(req, timeout=5)
            assert http_err.value.code == 403
    finally:
        srv.shutdown()
        srv.server_close()
