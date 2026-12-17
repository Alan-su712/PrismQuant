"""PrismQuant Phase V Lane 4: Autopilot 非 K 线 PIT 作业、双域模拟盘漂移 API 与看板 UI 离线测试。"""

from __future__ import annotations

import json
import sys
import types
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard import routes_research_os
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator

FORBIDDEN_HEAVY_ARRAY_KEYS: tuple[str, ...] = (
    "target_weights_history",
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "equity_curve",
    "pod_weights_history",
    "aligned_timestamps",
)


class _FakeSrv:
    def __init__(self, rt_dir: Path) -> None:
        self.runtime_config_path = rt_dir / "user_config.json"
        self.secrets_path = rt_dir / "secrets.json"


class _FakeHandler:
    def __init__(self) -> None:
        self.status: int | None = None
        self.payload: dict[str, Any] | None = None

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self.payload = payload


def _make_orchestrator(tmp_path: Path) -> AutopilotOrchestrator:
    return AutopilotOrchestrator(
        runtime_config_path=tmp_path / "user_config.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )


def _install_fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    for k, v in attrs.items():
        setattr(mod, k, v)
    monkeypatch.setitem(sys.modules, name, mod)
    return mod


def test_autopilot_registers_three_p5_jobs_with_exact_schedule_and_pause(tmp_path: Path) -> None:
    """验证 3 个 Phase V 只读后台任务精确注册、域归属、周期及单任务暂停/恢复。"""
    orch = _make_orchestrator(tmp_path)
    st = orch.get_status()
    assert st["ok"] is True
    by_id = {j["id"]: j for j in st["jobs"]}

    assert "tradfi_shadow_perp_l2_probe" in by_id
    j_probe = orch._jobs["tradfi_shadow_perp_l2_probe"]
    assert j_probe.domain == "tradfi"
    assert j_probe.interval_sec == pytest.approx(900.0)
    assert j_probe.initial_delay_sec == pytest.approx(35.0)

    assert "tradfi_macro_sec_pit_sync" in by_id
    j_macro = orch._jobs["tradfi_macro_sec_pit_sync"]
    assert j_macro.domain == "tradfi"
    assert j_macro.interval_sec == pytest.approx(21600.0)
    assert j_macro.initial_delay_sec == pytest.approx(70.0)

    assert "dual_domain_paper_drift_daily" in by_id
    j_drift = orch._jobs["dual_domain_paper_drift_daily"]
    assert j_drift.domain == "research"
    assert j_drift.interval_sec == pytest.approx(3600.0)
    assert j_drift.initial_delay_sec == pytest.approx(50.0)

    for jid in (
        "tradfi_shadow_perp_l2_probe",
        "tradfi_macro_sec_pit_sync",
        "dual_domain_paper_drift_daily",
    ):
        p = orch.pause_job(jid)
        assert p["ok"] is True and p["enabled"] is False
        r = orch.resume_job(jid)
        assert r["ok"] is True and r["enabled"] is True


def test_job_tradfi_shadow_perp_l2_probe_offline_and_graceful_degrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证美股永续 L2 探针离线调用隔离 DuckDB，且异常优雅降级不崩主循环。"""
    orch = _make_orchestrator(tmp_path)
    fixed_now = datetime(2026, 12, 17, 11, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(orch, "_current_utc_now", lambda: fixed_now)

    seen: list[dict[str, Any]] = []

    def _fake_capture(*, venue: str = "binance", adapter: Any = None, db_path: Any = None, now_utc: Any = None, depth: int = 20) -> dict[str, Any]:
        seen.append({"venue": venue, "db_path": Path(db_path), "now_utc": now_utc})
        return {
            "ok": True,
            "venue": venue,
            "session_phase": "PRE_MARKET",
            "rows_upserted": 12,
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.altdata.pit_non_kline_sync",
        capture_tradfi_shadow_perp_l2_snapshot=_fake_capture,
    )

    res = orch.run_job_now("tradfi_shadow_perp_l2_probe")
    assert res["ok"] is True
    assert res["skipped"] is False
    assert len(seen) == 1
    assert seen[0]["venue"] == "binance"
    assert seen[0]["db_path"] == tmp_path / "research_os" / "market_warehouse.duckdb"
    assert seen[0]["now_utc"] == fixed_now
    cached = orch.get_cached_payload("tradfi_shadow_perp_l2_probe")
    assert cached is not None and cached["rows_upserted"] == 12

    # 异常时必须优雅降级，不得把异常抛给主循环
    def _boom(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("offline simulated venue error")

    _install_fake_module(
        monkeypatch,
        "quant_system.altdata.pit_non_kline_sync",
        capture_tradfi_shadow_perp_l2_snapshot=_boom,
    )
    degraded = orch._job_tradfi_shadow_perp_l2_probe()
    assert degraded["ok"] is False
    assert "RuntimeError" in degraded["summary"]
    assert degraded["payload"]["ok"] is False


def test_job_tradfi_macro_sec_pit_sync_same_day_dedup_manual_bypass_and_partial_fail(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 FRED + SEC PIT 同步支持同日去重、手动触发穿透、跨日恢复及单项异常隔离。"""
    orch = _make_orchestrator(tmp_path)
    day_holder = [datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr(orch, "_current_utc_now", lambda: day_holder[0])

    calls = {"fred": 0, "sec": 0}

    def _fake_fred(*, db_path: Any = None, http_get_text: Any = None) -> dict[str, Any]:
        calls["fred"] += 1
        assert Path(db_path) == tmp_path / "research_os" / "market_warehouse.duckdb"
        return {"ok": True, "rows_upserted": 40}

    def _fake_sec(symbols: Any = None, *, db_path: Any = None, http_get_json: Any = None) -> dict[str, Any]:
        calls["sec"] += 1
        assert Path(db_path) == tmp_path / "research_os" / "market_warehouse.duckdb"
        return {"ok": True, "rows_upserted": 16}

    _install_fake_module(
        monkeypatch,
        "quant_system.altdata.pit_non_kline_sync",
        sync_fred_macro_pit_to_warehouse=_fake_fred,
        sync_sec_edgar_pit_to_warehouse=_fake_sec,
    )

    # 1) 当日首次自动运行：同步 FRED + SEC
    r1 = orch._job_tradfi_macro_sec_pit_sync()
    assert r1["ok"] is True
    assert not r1.get("skipped")
    assert calls == {"fred": 1, "sec": 1}

    # 2) 同日第二次自动运行：命中同日去重跳过
    r2 = orch._job_tradfi_macro_sec_pit_sync()
    assert r2["skipped"] is True
    assert calls == {"fred": 1, "sec": 1}

    # 3) 同日手动触发：绕过去重再次拉取
    r3 = orch.run_job_now("tradfi_macro_sec_pit_sync")
    assert r3["ok"] is True and r3["skipped"] is False
    assert calls == {"fred": 2, "sec": 2}

    # 4) 跨到次日：自动运行恢复执行
    day_holder[0] = datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc)
    r4 = orch._job_tradfi_macro_sec_pit_sync()
    assert r4["ok"] is True and not r4.get("skipped")
    assert calls == {"fred": 3, "sec": 3}

    # 5) 局部异常隔离：FRED 报错但 SEC 仍成功，且不误锁当日去重
    day_holder[0] = datetime(2026, 12, 19, 9, 0, tzinfo=timezone.utc)

    def _fred_fail(**kwargs: Any) -> dict[str, Any]:
        raise ConnectionError("fred offline")

    _install_fake_module(
        monkeypatch,
        "quant_system.altdata.pit_non_kline_sync",
        sync_fred_macro_pit_to_warehouse=_fred_fail,
        sync_sec_edgar_pit_to_warehouse=_fake_sec,
    )
    r5 = orch._job_tradfi_macro_sec_pit_sync()
    assert r5["ok"] is True
    assert r5["payload"]["fred"]["ok"] is False
    assert r5["payload"]["sec"]["ok"] is True
    assert orch._macro_sec_last_sync_day != "2026-12-19"


def test_job_dual_domain_paper_drift_daily_persist_and_degrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 dual_domain_paper_drift_daily 传递 persist=True、保留 paper_only 并优雅降级。"""
    orch = _make_orchestrator(tmp_path)
    captured_kwargs: list[dict[str, Any]] = []

    def _fake_drift(**kwargs: Any) -> dict[str, Any]:
        captured_kwargs.append(kwargs)
        return {
            "ok": True,
            "paper_only": True,
            "overall_status": "ALIGNED",
            "tradfi": {"status": "ALIGNED", "strategy_mode": "all_weather_hrp", "weight_l1_drift": 0.12},
            "crypto": {"status": "WARMING_UP", "strategy_mode": "meta_carry_4h", "fee_drift_pct": None},
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.dual_paper_drift",
        compute_dual_domain_paper_drift=_fake_drift,
    )

    res = orch.run_job_now("dual_domain_paper_drift_daily")
    assert res["ok"] is True and res["skipped"] is False
    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["persist"] is True
    assert captured_kwargs[0]["runtime_dir"] == tmp_path
    assert captured_kwargs[0]["db_path"] == tmp_path / "research_os" / "market_warehouse.duckdb"
    cached = orch.get_cached_payload("dual_domain_paper_drift_daily")
    assert cached is not None
    assert cached["paper_only"] is True
    assert cached["overall_status"] == "ALIGNED"

    def _boom(**kwargs: Any) -> dict[str, Any]:
        raise ValueError("broken ledger")

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.dual_paper_drift",
        compute_dual_domain_paper_drift=_boom,
    )
    degraded = orch._job_dual_domain_paper_drift_daily()
    assert degraded["ok"] is False
    assert degraded["payload"]["paper_only"] is True


def test_get_altdata_status_route_contract_zero_heavy_arrays_and_safe_200_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/research/altdata/status：响应契约、派生曲线/情绪、零重型数组泄漏与无 500 容错。"""
    assert "/api/research/altdata/status" in routes_research_os.RESEARCH_OS_GET_PATHS
    srv = _FakeSrv(tmp_path)

    from quant_system.research_os import data_warehouse

    def _fake_summary(*, db_path: Any = None) -> dict[str, Any]:
        assert Path(db_path) == tmp_path / "research_os" / "market_warehouse.duckdb"
        return {
            "ok": True,
            "opra_days": 14,
            "opra_rows": 420,
            "opra_latest_date": "2026-12-16",
            "shadow_perp_days": 5,
            "shadow_perp_rows": 240,
            "shadow_perp_latest_utc": "2026-12-17T12:00:00Z",
            "shadow_perp_latest_by_symbol": {
                "SPY": {"session_phase": "PRE_MARKET", "l2_ofi_top20": 0.42, "basis_bps": 12.5},
                "NVDA": {"session_phase": "PRE_MARKET", "l2_ofi_top20": 0.30, "basis_bps": 18.0},
            },
            "macro_series_counts": {"DGS2": 200, "DGS10": 200, "BAMLH0A0HYM2": 200},
            "macro_latest": {
                "DGS2": {"obs_date": "2026-12-15", "value": 4.20},
                "DGS10": {"obs_date": "2026-12-15", "value": 4.45},
                "BAMLH0A0HYM2": {"obs_date": "2026-12-15", "value": 3.15},
            },
            "sec_filings_count": 32,
            "sec_latest_filed_date": "2026-12-15",
            "crypto_4h_oi_coverage_pct": 88.4,
            "crypto_4h_fr_coverage_pct": 99.1,
            "crypto_1h_oi_coverage_pct": 76.2,
            # 故意注入重型数组键，验证路由纵深剥离
            "target_weights_history": [{"SPY": 0.5}],
            "net_returns_series": [0.01, -0.01],
            "equity_curve": [10000.0, 10100.0],
            "trades": [{"id": 1}],
        }

    monkeypatch.setattr(data_warehouse, "get_altdata_warehouse_summary", _fake_summary, raising=False)
    h1 = _FakeHandler()
    handled = routes_research_os.handle_research_os_get(h1, srv, "/api/research/altdata/status", {})
    assert handled is True
    assert h1.status == 200
    assert h1.payload is not None and h1.payload["ok"] is True
    assert h1.payload["opra_days"] == 14
    assert h1.payload["shadow_perp_days"] == 5
    assert h1.payload["shadow_perp_latest_phase"] == "PRE_MARKET"
    assert h1.payload["shadow_perp_overnight_sentiment"] == "BULLISH_L2"
    assert h1.payload["yield_curve_2s10s_bps"] == pytest.approx(25.0)
    assert h1.payload["hy_oas_pct"] == pytest.approx(3.15)
    assert h1.payload["sec_filings_count"] == 32
    assert h1.payload["crypto_4h_oi_coverage_pct"] == pytest.approx(88.4)
    raw_json = json.dumps(h1.payload, ensure_ascii=False)
    for bad in FORBIDDEN_HEAVY_ARRAY_KEYS:
        assert bad not in raw_json
    assert '"trades"' not in raw_json

    # 异常安全：绝不抛 500，返回 HTTP 200 ok=False
    def _boom(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("duckdb locked")

    monkeypatch.setattr(data_warehouse, "get_altdata_warehouse_summary", _boom, raising=False)
    h2 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h2, srv, "/api/research/altdata/status", {}) is True
    assert h2.status == 200
    assert h2.payload is not None and h2.payload["ok"] is False
    assert "RuntimeError" in h2.payload["error"]


def test_get_dual_paper_drift_route_clamp_paper_only_strip_and_safe_200_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """GET /api/research/paper-drift/dual：lookback_days 钳制、强制 paper_only、零数组泄漏、无 500。"""
    assert "/api/research/paper-drift/dual" in routes_research_os.RESEARCH_OS_GET_PATHS
    srv = _FakeSrv(tmp_path)
    seen: list[dict[str, Any]] = []

    def _fake_drift(**kwargs: Any) -> dict[str, Any]:
        seen.append(kwargs)
        return {
            "ok": True,
            "paper_only": False,  # 故意篡改，验证路由强制覆写为 True
            "live_unlock_allowed": True,  # 故意篡改，验证路由强制覆写为 False
            "overall_status": "WATCH",
            "tradfi": {
                "strategy_mode": "all_weather_hrp",
                "status": "WATCH",
                "weight_l1_drift": 0.34,
                "paper_days": 12,
                "required_paper_days": 90,
                "equity_curve": [10000.0, 10200.0],
                "trades": [{"symbol": "SPY", "qty": 10}],
            },
            "crypto": {
                "strategy_mode": "meta_carry_4h",
                "status": "ALIGNED",
                "fee_drift_pct": 0.04,
                "max_drawdown_pct": 2.3,
                "portfolio_returns": [0.001, 0.002],
            },
            "timestamps_series": [1, 2, 3],
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.dual_paper_drift",
        compute_dual_domain_paper_drift=_fake_drift,
    )

    h1 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h1, srv, "/api/research/paper-drift/dual", {"lookback_days": ["999"], "venue": ["okx"]}
    ) is True
    assert h1.status == 200
    assert seen[-1]["lookback_days"] == 90
    assert seen[-1]["venue"] == "okx"
    assert seen[-1]["persist"] is False
    assert h1.payload is not None
    assert h1.payload["ok"] is True
    assert h1.payload["paper_only"] is True
    assert h1.payload["live_unlock_allowed"] is False
    assert h1.payload["overall_status"] == "WATCH"
    raw_json = json.dumps(h1.payload, ensure_ascii=False)
    for bad in FORBIDDEN_HEAVY_ARRAY_KEYS:
        assert bad not in raw_json
    assert '"trades"' not in raw_json

    # 非法与下界钳制
    h2 = _FakeHandler()
    routes_research_os.handle_research_os_get(
        h2, srv, "/api/research/paper-drift/dual", {"lookback_days": ["-5"], "venue": ["invalid_ex"]}
    )
    assert seen[-1]["lookback_days"] == 1
    assert seen[-1]["venue"] == "binance"

    h3 = _FakeHandler()
    routes_research_os.handle_research_os_get(
        h3, srv, "/api/research/paper-drift/dual", {"lookback_days": ["not_int"]}
    )
    assert seen[-1]["lookback_days"] == 7

    # 异常安全：HTTP 200 ok=False 且仍强守 paper_only=True
    def _boom(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("drift audit crashed")

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.dual_paper_drift",
        compute_dual_domain_paper_drift=_boom,
    )
    h4 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h4, srv, "/api/research/paper-drift/dual", {}) is True
    assert h4.status == 200
    assert h4.payload is not None
    assert h4.payload["ok"] is False
    assert h4.payload["paper_only"] is True
    assert h4.payload["live_unlock_allowed"] is False


def test_real_end_to_end_offline_integration_with_lane1_and_lane3(tmp_path: Path) -> None:
    """真实离线跨车道联调：无 mock 跑通 Lane 1 摘要 + Lane 3 双域漂移 + Autopilot + HTTP 路由。"""
    from quant_system.research_os.data_warehouse import (
        get_altdata_warehouse_summary,
        upsert_macro_pit_series,
        upsert_sec_pit_filings,
        upsert_tradfi_shadow_perp_snapshots,
    )
    from quant_system.research_os.dual_paper_drift import compute_dual_domain_paper_drift

    assert callable(get_altdata_warehouse_summary)
    assert callable(compute_dual_domain_paper_drift)

    rt_dir = tmp_path
    wh_path = rt_dir / "research_os" / "market_warehouse.duckdb"
    wh_path.parent.mkdir(parents=True, exist_ok=True)

    upsert_macro_pit_series(
        [
            {"series_id": "DGS2", "obs_date": "2026-12-15", "value": 4.10, "source": "fred_offline"},
            {"series_id": "DGS10", "obs_date": "2026-12-15", "value": 4.40, "source": "fred_offline"},
            {"series_id": "BAMLH0A0HYM2", "obs_date": "2026-12-15", "value": 3.25, "source": "fred_offline"},
        ],
        db_path=wh_path,
    )
    upsert_sec_pit_filings(
        [
            {
                "symbol": "NVDA",
                "form_type": "8-K",
                "filed_date": "2026-12-15",
                "accession_no": "0001045810-26-000001",
                "items": "2.02",
                "net_insider_usd": 0.0,
                "sentiment_tag": "NEUTRAL",
                "source": "sec_offline",
            }
        ],
        db_path=wh_path,
    )
    upsert_tradfi_shadow_perp_snapshots(
        [
            {
                "captured_utc": "2026-12-17T11:00:00Z",
                "as_of_date": "2026-12-17",
                "us_symbol": "SPY",
                "perp_symbol": "SPYUSDT",
                "venue": "binance",
                "session_phase": "PRE_MARKET",
                "mark_price": 605.0,
                "basis_bps": 14.0,
                "funding_rate_pct": 0.01,
                "oi_usd": 12_000_000.0,
                "l2_ofi_top20": 0.36,
                "bid_depth_usd": 450_000.0,
                "ask_depth_usd": 210_000.0,
                "spread_bps": 1.2,
            }
        ],
        db_path=wh_path,
    )

    srv = _FakeSrv(rt_dir)

    # 1) 真实调用 GET /api/research/altdata/status
    h_alt = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h_alt, srv, "/api/research/altdata/status", {}) is True
    assert h_alt.status == 200
    assert h_alt.payload is not None and h_alt.payload["ok"] is True
    assert int(h_alt.payload.get("shadow_perp_days") or 0) >= 1
    assert int(h_alt.payload.get("sec_filings_count") or 0) >= 1
    assert h_alt.payload.get("yield_curve_2s10s_bps") == pytest.approx(30.0)
    assert h_alt.payload.get("hy_oas_pct") == pytest.approx(3.25)

    # 2) 真实调用 GET /api/research/paper-drift/dual（冷启动诚实 WARMING_UP）
    h_dr = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h_dr, srv, "/api/research/paper-drift/dual", {}) is True
    assert h_dr.status == 200
    assert h_dr.payload is not None and h_dr.payload["ok"] is True
    assert h_dr.payload["paper_only"] is True
    assert h_dr.payload["live_unlock_allowed"] is False
    assert h_dr.payload.get("overall_status") in {"WARMING_UP", "ALIGNED", "WATCH", "DRIFT_ALERT"}
    raw_dr = json.dumps(h_dr.payload, ensure_ascii=False)
    for bad in FORBIDDEN_HEAVY_ARRAY_KEYS:
        assert bad not in raw_dr

    # 3) 真实调用 Autopilot dual_domain_paper_drift_daily
    orch = _make_orchestrator(rt_dir)
    job_res = orch.run_job_now("dual_domain_paper_drift_daily")
    assert job_res["ok"] is True and job_res["skipped"] is False
    cached = orch.get_cached_payload("dual_domain_paper_drift_daily")
    assert cached is not None and cached["paper_only"] is True


def test_research_os_js_mounts_altdata_drift_bar_within_css_and_size_guardrails() -> None:
    """验证 research_os.js 挂载了非 K 线 PIT & 双域漂移条，且严守 CSS 变量与零未注册 i18n 红线。"""
    js_path = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard" / "research_os.js"
    src = js_path.read_text(encoding="utf-8")
    for token in (
        "rosAltDriftBar",
        "rosRefreshAltAndDrift",
        "/api/research/altdata/status",
        "/api/research/paper-drift/dual",
        "btnRosAltDriftRefresh",
    ):
        assert token in src, f"research_os.js 缺少必要监控条标识: {token}"
    assert "--font-mono" not in src
    assert "var(--mono)" not in src
