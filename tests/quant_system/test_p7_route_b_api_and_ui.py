"""Phase VII (B 路线 · Execution Alpha) Autopilot 任务、HTTP API 与前端 UI 回归测试。"""

from __future__ import annotations

import json
import math
import sys
import threading
import types
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard import routes_research_os
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.server import create_server


class _FakeSrv:
    def __init__(self, rt_dir: Path) -> None:
        self.runtime_config_path = rt_dir / "user_config.json"
        self.secrets_path = rt_dir / "secrets.bin"


class _FakeHandler:
    def __init__(self) -> None:
        self.status: int = 0
        self.payload: dict[str, Any] | None = None

    def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
        self.status = status
        self.payload = payload


def _make_orchestrator(tmp_path: Path) -> AutopilotOrchestrator:
    return AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )


def _install_fake_module(monkeypatch: pytest.MonkeyPatch, name: str, **attrs: Any) -> types.ModuleType:
    mod = types.ModuleType(name)
    for key, val in attrs.items():
        setattr(mod, key, val)
    monkeypatch.setitem(sys.modules, name, mod)
    return mod


def _sample_report_payload(*, notional: float = 5000.0) -> dict[str, Any]:
    algos = {
        "NAIVE_TAKER": {
            "algo": "NAIVE_TAKER",
            "total_is_bps": 9.8,
            "explicit_fee_bps": 5.0,
            "spread_and_impact_bps": 4.8,
            "adverse_selection_bps": 0.0,
            "opportunity_cost_bps": 0.0,
            "maker_fill_ratio": 0.0,
            "saved_vs_taker_bps": 0.0,
            "estimated_annual_alpha_gain_pct": 0.0,
        },
        "STATIC_POST_ONLY": {
            "algo": "STATIC_POST_ONLY",
            "total_is_bps": 7.4,
            "explicit_fee_bps": 1.2,
            "spread_and_impact_bps": 0.6,
            "adverse_selection_bps": 1.1,
            "opportunity_cost_bps": 4.5,
            "maker_fill_ratio": 0.62,
            "saved_vs_taker_bps": 2.4,
            "estimated_annual_alpha_gain_pct": 1.05,
        },
        "UNIFORM_TWAP": {
            "algo": "UNIFORM_TWAP",
            "total_is_bps": 7.1,
            "explicit_fee_bps": 3.5,
            "spread_and_impact_bps": 2.8,
            "adverse_selection_bps": 0.6,
            "opportunity_cost_bps": 0.2,
            "maker_fill_ratio": 0.48,
            "saved_vs_taker_bps": 2.7,
            "estimated_annual_alpha_gain_pct": 1.18,
        },
        "ADAPTIVE_AS_OFI_MAKER": {
            "algo": "ADAPTIVE_AS_OFI_MAKER",
            "total_is_bps": 5.55,
            "explicit_fee_bps": 2.25,
            "spread_and_impact_bps": 1.9,
            "adverse_selection_bps": 0.85,
            "opportunity_cost_bps": 0.55,
            "maker_fill_ratio": 0.84,
            "saved_vs_taker_bps": 4.25,
            "estimated_annual_alpha_gain_pct": 1.85,
        },
    }
    return {
        "ok": True,
        "paper_only": True,
        "shadow_only": True,
        "live_unlock_allowed": False,
        "order_notional_usd": notional,
        "algo_order": list(algos.keys()),
        "algorithms": algos,
        "best_algo": "ADAPTIVE_AS_OFI_MAKER",
        "adaptive_vs_taker_saved_bps": 4.25,
        "estimated_annual_alpha_gain_pct": 1.85,
        "summary": {"overall": {"algorithms": algos, "adaptive_vs_taker_saved_bps": 4.25}},
        # 故意注入重型数组验证纵深剥离
        "equity_curve": [100.0, 101.0],
        "net_returns_series": [0.001, 0.002],
        "trades": [{"id": 1}],
        "target_weights_history": [{"BTCUSDT": 0.5}],
    }


def test_autopilot_registers_execution_alpha_shadow_bench_job(tmp_path: Path) -> None:
    """验证 Phase VII 新增任务 execution_alpha_shadow_bench 精确注册、归属 research 及可启停。"""
    orch = _make_orchestrator(tmp_path)
    st = orch.get_status()
    assert st["ok"] is True
    assert st["job_count"] == 26
    assert st["enabled_count"] == 26
    by_id = {j["id"]: j for j in st["jobs"]}
    assert "execution_alpha_shadow_bench" in by_id

    job = orch._jobs["execution_alpha_shadow_bench"]
    assert job.domain == "research"
    assert job.interval_sec == pytest.approx(21600.0)
    assert job.initial_delay_sec == pytest.approx(100.0)

    p = orch.pause_job("execution_alpha_shadow_bench")
    assert p["ok"] is True and p["enabled"] is False
    r = orch.resume_job("execution_alpha_shadow_bench")
    assert r["ok"] is True and r["enabled"] is True


def test_job_execution_alpha_shadow_bench_dedup_manual_bypass_and_degrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 execution_alpha_shadow_bench 同日去重、手动触发穿透与异常/失败不锁去重。"""
    orch = _make_orchestrator(tmp_path)
    fixed_now = datetime(2026, 12, 17, 15, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(orch, "_current_utc_now", lambda: fixed_now)

    calls: list[dict[str, Any]] = []

    def _fake_report(
        *,
        db_path: Any = None,
        persist_path: Any = None,
        persist: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        calls.append({"db_path": db_path, "persist_path": persist_path, "persist": persist, **kwargs})
        rep = _sample_report_payload()
        if persist and persist_path is not None:
            Path(persist_path).parent.mkdir(parents=True, exist_ok=True)
            Path(persist_path).write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
        return rep

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=_fake_report,
    )

    # 1) 首次自动触发：执行、持久化缓存并记录同日去重
    r1 = orch._job_execution_alpha_shadow_bench()
    assert r1["ok"] is True
    assert len(calls) == 1
    assert calls[0]["persist"] is True
    assert Path(calls[0]["db_path"]) == tmp_path / "research_os" / "market_warehouse.duckdb"
    expected_cache = tmp_path / "research_os" / "execution_alpha_report.json"
    assert Path(calls[0]["persist_path"]) == expected_cache
    assert expected_cache.is_file()
    assert r1["payload"]["paper_only"] is True
    assert r1["payload"]["shadow_only"] is True
    assert r1["payload"]["live_unlock_allowed"] is False

    # 2) 同日二次自动触发：去重跳过
    r2 = orch._job_execution_alpha_shadow_bench()
    assert r2["skipped"] is True
    assert r2["payload"]["reason"] == "same_day_dedup"
    assert r2["payload"]["paper_only"] is True
    assert r2["payload"]["shadow_only"] is True
    assert len(calls) == 1

    # 3) 同日手动触发：穿透同日去重
    r3 = orch.run_job_now("execution_alpha_shadow_bench")
    assert r3["ok"] is True
    assert r3.get("skipped") is False
    assert len(calls) == 2

    # 4) 异常优雅降级，且绝不锁同日去重
    orch._exec_alpha_last_bench_day = ""

    def _boom(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("duckdb_locked")

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=_boom,
    )
    r4 = orch._job_execution_alpha_shadow_bench()
    assert r4["ok"] is False
    assert r4["payload"]["paper_only"] is True
    assert r4["payload"]["shadow_only"] is True
    assert r4["payload"]["live_unlock_allowed"] is False
    assert "RuntimeError" in r4["payload"]["error"]
    assert orch._exec_alpha_last_bench_day == ""

    # 5) 业务返回 ok=False 同样不锁去重
    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=lambda **kw: {"ok": False, "error": "empty_warehouse"},
    )
    r5 = orch._job_execution_alpha_shadow_bench()
    assert r5["ok"] is False
    assert orch._exec_alpha_last_bench_day == ""


def test_get_route_b_execution_alpha_cache_refresh_notional_clamp_and_heavy_strip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 GET /api/research/route-b/execution-alpha：缓存秒读、refresh=1、notional 钳制与安全剥离。"""
    assert "/api/research/route-b/execution-alpha" in routes_research_os.RESEARCH_OS_GET_PATHS
    srv = _FakeSrv(tmp_path)
    cache_path = tmp_path / "research_os" / "execution_alpha_report.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(_sample_report_payload(notional=5000.0)), encoding="utf-8")

    # 1) 默认有缓存：秒读缓存文件，绝不调用离线重算，且彻底剥离重型数组
    def _must_not_compute(**kwargs: Any) -> dict[str, Any]:
        raise AssertionError("default GET with valid cache must not recompute")

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=_must_not_compute,
    )
    h1 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h1, srv, "/api/research/route-b/execution-alpha", {}) is True
    assert h1.status == 200
    assert h1.payload is not None
    assert h1.payload["ok"] is True
    assert h1.payload["cached"] is True
    assert h1.payload["paper_only"] is True
    assert h1.payload["shadow_only"] is True
    assert h1.payload["live_unlock_allowed"] is False
    for heavy_key in ("equity_curve", "net_returns_series", "trades", "target_weights_history"):
        assert heavy_key not in h1.payload

    # 2) GET 严格只读（绝不落盘污染共享缓存），真正重算刷新通过 POST /api/research/route-b/execution-alpha/refresh 执行
    assert "/api/research/route-b/execution-alpha/refresh" in routes_research_os.RESEARCH_OS_POST_PATHS
    seen_calls: list[dict[str, Any]] = []

    def _fake_compute(**kwargs: Any) -> dict[str, Any]:
        seen_calls.append(dict(kwargs))
        return _sample_report_payload(notional=float(kwargs.get("order_notional_usd", 5000.0)))

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=_fake_compute,
    )

    h2_get = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_get(
            h2_get,
            srv,
            "/api/research/route-b/execution-alpha",
            {"refresh": ["1"], "notional": ["10"]},
        )
        is True
    )
    assert h2_get.status == 200 and h2_get.payload is not None
    assert h2_get.payload["read_only_get"] is True
    assert h2_get.payload["refresh_endpoint"] == "POST /api/research/route-b/execution-alpha/refresh"
    assert "readonly_notice" in h2_get.payload
    assert h2_get.payload["cached"] is False
    assert h2_get.payload["order_notional_usd"] == pytest.approx(100.0)
    assert seen_calls[-1]["order_notional_usd"] == pytest.approx(100.0)
    assert seen_calls[-1]["persist"] is False

    # POST /refresh：默认 notional 落盘共享缓存，自定义 notional 范围钳制 [100, 1_000_000] 且不污染默认缓存
    routes_research_os._ROUTE_B_LAST_REFRESH_MONO.clear()
    h2_post_default = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_post(
            h2_post_default,
            srv,
            "/api/research/route-b/execution-alpha/refresh",
            {},
        )
        is True
    )
    assert h2_post_default.status == 200 and h2_post_default.payload is not None
    assert h2_post_default.payload["cached"] is False
    assert h2_post_default.payload["order_notional_usd"] == pytest.approx(5000.0)
    assert seen_calls[-1]["order_notional_usd"] == pytest.approx(5000.0)
    assert seen_calls[-1]["persist"] is True

    routes_research_os._ROUTE_B_LAST_REFRESH_MONO.clear()
    h3 = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_post(
            h3,
            srv,
            "/api/research/route-b/execution-alpha/refresh",
            {"notional": 99999999},
        )
        is True
    )
    assert h3.status == 200 and h3.payload is not None
    assert h3.payload["order_notional_usd"] == pytest.approx(1_000_000.0)
    assert seen_calls[-1]["order_notional_usd"] == pytest.approx(1_000_000.0)
    assert seen_calls[-1]["persist"] is False

    # 非法 notional 回退默认 5000.0，且 GET 在缓存缺失时只读预览不落盘
    cache_path.unlink()
    h4 = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_get(
            h4,
            srv,
            "/api/research/route-b/execution-alpha",
            {"notional": ["NaN"]},
        )
        is True
    )
    assert h4.status == 200 and h4.payload is not None
    assert seen_calls[-1]["order_notional_usd"] == pytest.approx(5000.0)
    assert seen_calls[-1]["persist"] is False

    # 3) 底层异常：优雅降级 HTTP 200 ok=False，绝不抛 500
    def _explode(**kwargs: Any) -> dict[str, Any]:
        raise ValueError("corrupted_warehouse")

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_warehouse_execution_alpha_report=_explode,
    )
    routes_research_os._ROUTE_B_LAST_REFRESH_MONO.clear()
    h5 = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_post(
            h5,
            srv,
            "/api/research/route-b/execution-alpha/refresh",
            {},
        )
        is True
    )
    assert h5.status == 200 and h5.payload is not None
    assert h5.payload["ok"] is False
    assert h5.payload["paper_only"] is True
    assert h5.payload["shadow_only"] is True
    assert h5.payload["live_unlock_allowed"] is False
    assert "ValueError" in h5.payload["error"]


def test_post_route_b_execution_alpha_simulate_validation_insufficient_bars_and_l2_context(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 POST /api/research/route-b/execution-alpha/simulate 参数钳制、数据不足优雅 200 与 L2 透传。"""
    assert "/api/research/route-b/execution-alpha/simulate" in routes_research_os.RESEARCH_OS_POST_PATHS
    srv = _FakeSrv(tmp_path)

    from quant_system.research_os import data_warehouse

    # 1) 数据不足 -> 优雅返回 HTTP 200 ok=False，绝不抛 500
    monkeypatch.setattr(data_warehouse, "load_rich_bars_from_warehouse", lambda *a, **kw: [{"ts": 1, "c": 100.0}] * 5)
    h1 = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_post(
            h1,
            srv,
            "/api/research/route-b/execution-alpha/simulate",
            {"market": "crypto", "symbol": "BTCUSDT", "interval": "15m"},
        )
        is True
    )
    assert h1.status == 200 and h1.payload is not None
    assert h1.payload["ok"] is False
    assert h1.payload["error"] == "insufficient_bars"
    assert h1.payload["paper_only"] is True
    assert h1.payload["shadow_only"] is True
    assert h1.payload["live_unlock_allowed"] is False

    # 2) 数据充足 + 越界参数严格钳制 + shadow-perp L2 深度透传 + 重型数组剥离
    fake_bars = [{"ts": 1_700_000_000 + i * 900, "o": 100.0, "h": 101.0, "l": 99.0, "c": 100.5, "qv": 2e6} for i in range(80)]
    monkeypatch.setattr(data_warehouse, "load_rich_bars_from_warehouse", lambda *a, **kw: fake_bars)

    wh_path = tmp_path / "research_os" / "market_warehouse.duckdb"
    wh_path.parent.mkdir(parents=True, exist_ok=True)
    wh_path.write_bytes(b"placeholder")
    monkeypatch.setattr(
        data_warehouse,
        "query_tradfi_shadow_perp_snapshots",
        lambda **kw: {
            "ok": True,
            "rows": [
                {
                    "us_symbol": "NVDA",
                    "perp_symbol": "NVDAUSDT",
                    "venue": "binance",
                    "session_phase": "RTH",
                    "l2_ofi_top20": 0.28,
                    "bid_depth_usd": 120000.0,
                    "ask_depth_usd": 95000.0,
                    "spread_bps": 3.5,
                    "basis_bps": 4.2,
                    "mark_price": 135.5,
                    "captured_utc": "2026-12-17T15:00:00+00:00",
                }
            ],
        },
    )

    captured: dict[str, Any] = {}

    def _fake_ab(bars: Any, **kwargs: Any) -> dict[str, Any]:
        captured["bars_len"] = len(bars)
        captured.update(kwargs)
        return {
            "ok": True,
            "algorithms": _sample_report_payload(notional=kwargs["order_notional_usd"])["algorithms"],
            "equity_curve": [1.0, 2.0],
            "trades": [{"px": 135.0}],
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_execution_alpha_ab_benchmark=_fake_ab,
    )

    h2 = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_post(
            h2,
            srv,
            "/api/research/route-b/execution-alpha/simulate",
            {
                "market": "tradfi",
                "symbol": "nvda",
                "interval": "invalid_iv",
                "order_notional_usd": -50,
                "horizon_bars": 999,
                "urgency": 3.5,
            },
        )
        is True
    )
    assert h2.status == 200 and h2.payload is not None
    assert h2.payload["ok"] is True
    assert h2.payload["market"] == "tradfi"
    assert h2.payload["symbol"] == "NVDA"
    assert h2.payload["interval"] == "15m"
    assert h2.payload["order_notional_usd"] == pytest.approx(100.0)
    assert h2.payload["horizon_bars"] == 24
    assert h2.payload["urgency"] == pytest.approx(1.0)
    assert h2.payload["l2_context_used"] is True
    assert h2.payload["paper_only"] is True
    assert h2.payload["shadow_only"] is True
    assert h2.payload["live_unlock_allowed"] is False
    assert "equity_curve" not in h2.payload
    assert "trades" not in h2.payload
    assert captured["bars_len"] == 80
    assert captured["l2_context"]["bid_depth_usd"] == pytest.approx(120000.0)
    assert captured["l2_context"]["ofi"] == pytest.approx(0.28)

    # 3) 异常优雅返回 HTTP 200 ok=False，绝不抛 500
    def _boom_ab(bars: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("sim_crash")

    _install_fake_module(
        monkeypatch,
        "quant_system.research_os.execution_alpha_bench",
        run_execution_alpha_ab_benchmark=_boom_ab,
    )
    h3 = _FakeHandler()
    assert (
        routes_research_os.handle_research_os_post(
            h3,
            srv,
            "/api/research/route-b/execution-alpha/simulate",
            {"market": "crypto", "symbol": "BTCUSDT"},
        )
        is True
    )
    assert h3.status == 200 and h3.payload is not None
    assert h3.payload["ok"] is False
    assert "RuntimeError" in h3.payload["error"]


def test_research_os_js_mounts_route_b_lab_within_budget_and_css_guardrails() -> None:
    """验证 research_os.js 挂载 #rosRouteBBar、接入 i18n 刷新且严守 1.75MB 红线与 CSS/i18n 规范。"""
    repo_root = Path(__file__).resolve().parents[2]
    js_path = repo_root / "quant_system" / "dashboard" / "research_os.js"
    src = js_path.read_text(encoding="utf-8")
    for token in (
        "rosRouteBBar",
        "rosRefreshExecAlpha",
        "/api/research/route-b/execution-alpha",
        "/api/research/route-b/execution-alpha/refresh",
        "btnRosRouteBRefresh",
        "btnRosRouteBRecalc",
        "_renderRosRouteBBar",
        "NAIVE_TAKER",
        "STATIC_POST_ONLY",
        "UNIFORM_TWAP",
        "ADAPTIVE_AS_OFI_MAKER",
        "Perold",
    ):
        assert token in src, f"research_os.js 缺少右轨 B 路线面板标识: {token}"
    assert "--font-mono" not in src
    assert "var(--mono)" not in src
    assert "var(--bg)" not in src

    sys.path.insert(0, str(repo_root / "scripts"))
    try:
        import frontend_audit  # type: ignore[import-not-found]

        rep = frontend_audit.audit(repo_root)
        assert rep["ok"] is True
        assert rep["budget"]["total_bytes"] < 1_550_000
        assert rep["i18n"]["missing_keys"] == []
    finally:
        sys.path.remove(str(repo_root / "scripts"))


def _make_synthetic_rich_bars(
    *,
    start_ts: int,
    n_bars: int,
    base_price: float,
    base_qv: float,
) -> list[dict[str, Any]]:
    bars: list[dict[str, Any]] = []
    px = base_price
    for i in range(n_bars):
        drift = 0.0012 * math.sin(i * 0.27) + 0.0005 * math.cos(i * 0.13)
        o = px
        c = max(1.0, o * (1.0 + drift))
        rng = max(o * 0.0022, abs(c - o) * 1.4)
        h = max(o, c) + 0.5 * rng
        l = max(0.5, min(o, c) - 0.5 * rng)
        qv = base_qv * (0.85 + 0.30 * abs(math.sin(i * 0.19)))
        v = qv / max(c, 1e-6)
        buy_ratio = max(0.15, min(0.85, 0.5 + 0.25 * math.sin(i * 0.31)))
        tbqv = qv * buy_ratio
        tbv = v * buy_ratio
        bars.append(
            {
                "t": start_ts + i * 900,
                "o": round(o, 4),
                "h": round(h, 4),
                "l": round(l, 4),
                "c": round(c, 4),
                "v": round(v, 4),
                "qv": round(qv, 2),
                "trades": 120 + (i % 40),
                "tbv": round(tbv, 4),
                "tbqv": round(tbqv, 2),
                "source": "test_offline_synth",
            }
        )
        px = c
    return bars


def test_real_end_to_end_offline_integration_route_b(tmp_path: Path) -> None:
    """无 mock 真实跨车道离线联调：DuckDB -> Lane 1 + Lane 2 -> Autopilot -> DashboardServer GET/POST。"""
    from quant_system.research_os.data_warehouse import (
        upsert_rich_bars,
        upsert_tradfi_shadow_perp_snapshots,
    )
    from quant_system.research_os.execution_alpha_bench import EXECUTION_ALGO_NAMES

    rt_cfg = tmp_path / "user_config.json"
    db_path = tmp_path / "research_os" / "market_warehouse.duckdb"
    db_path.parent.mkdir(parents=True, exist_ok=True)

    crypto_bars = _make_synthetic_rich_bars(start_ts=1_730_000_000, n_bars=150, base_price=65000.0, base_qv=4_500_000.0)
    tradfi_bars = _make_synthetic_rich_bars(start_ts=1_730_000_000, n_bars=150, base_price=580.0, base_qv=6_000_000.0)
    upsert_rich_bars("crypto", "BTCUSDT", "15m", crypto_bars, db_path=db_path)
    upsert_rich_bars("tradfi", "SPY", "15m", tradfi_bars, db_path=db_path)
    upsert_tradfi_shadow_perp_snapshots(
        [
            {
                "captured_utc": "2026-12-17T15:00:00+00:00",
                "as_of_date": "2026-12-17",
                "us_symbol": "SPY",
                "perp_symbol": "SPYUSDT",
                "venue": "binance",
                "session_phase": "RTH",
                "mark_price": 582.5,
                "basis_bps": 2.1,
                "funding_rate_pct": 0.008,
                "oi_usd": 12_000_000.0,
                "l2_ofi_top20": 0.22,
                "bid_depth_usd": 180_000.0,
                "ask_depth_usd": 140_000.0,
                "spread_bps": 3.2,
            }
        ],
        db_path=db_path,
    )

    # 1) 真实执行 Autopilot 任务（无 mock）并验证落盘与同日去重
    orch = AutopilotOrchestrator(
        runtime_config_path=rt_cfg,
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
    )
    job_res = orch.run_job_now("execution_alpha_shadow_bench")
    assert job_res["ok"] is True
    assert job_res["skipped"] is False

    report_path = tmp_path / "research_os" / "execution_alpha_report.json"
    assert report_path.is_file()
    cached_payload = orch.get_cached_payload("execution_alpha_shadow_bench")
    assert isinstance(cached_payload, dict)
    assert cached_payload["ok"] is True
    assert cached_payload["paper_only"] is True
    assert cached_payload["shadow_only"] is True
    assert cached_payload["live_unlock_allowed"] is False

    dedup_res = orch._job_execution_alpha_shadow_bench()
    assert dedup_res["skipped"] is True

    # 2) 启动真实 DashboardServer 联调 HTTP GET & POST
    srv = create_server(
        "127.0.0.1",
        0,
        runtime_config_path=rt_cfg,
        secrets_path=tmp_path / "secrets.bin",
        enable_background_feeds=False,
    )
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{srv.server_port}"

        # 2a) GET 默认秒读缓存
        with urllib.request.urlopen(f"{base}/api/research/route-b/execution-alpha", timeout=10) as resp:
            assert resp.status == 200
            rep_cached = json.loads(resp.read().decode("utf-8"))
        assert rep_cached["ok"] is True
        assert rep_cached["cached"] is True
        assert rep_cached["paper_only"] is True
        assert rep_cached["shadow_only"] is True
        assert rep_cached["live_unlock_allowed"] is False
        assert set(rep_cached["algorithms"].keys()) == set(EXECUTION_ALGO_NAMES)

        ad = rep_cached["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]
        perold_sum = (
            ad["explicit_fee_bps"]
            + ad["spread_and_impact_bps"]
            + ad["adverse_selection_bps"]
            + ad["opportunity_cost_bps"]
        )
        assert abs(perold_sum - ad["total_is_bps"]) < 1e-4

        # 2b) POST /refresh (notional=25000) 离线重算（且不覆盖默认 5000 共享缓存）
        req_refresh = urllib.request.Request(
            f"{base}/api/research/route-b/execution-alpha/refresh",
            data=json.dumps({"notional": 25000}).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Origin": base,
                "X-PrismQuant-Token": srv.csrf_token,
            },
        )
        with urllib.request.urlopen(req_refresh, timeout=15) as resp:
            assert resp.status == 200
            rep_live = json.loads(resp.read().decode("utf-8"))
        assert rep_live["ok"] is True
        assert rep_live["cached"] is False
        assert rep_live["order_notional_usd"] == pytest.approx(25000.0)
        # 验证默认共享缓存未被自定义 notional=25000 污染
        with urllib.request.urlopen(f"{base}/api/research/route-b/execution-alpha", timeout=10) as resp:
            assert resp.status == 200
            rep_still_default = json.loads(resp.read().decode("utf-8"))
        assert rep_still_default["cached"] is True
        assert rep_still_default["order_notional_usd"] == pytest.approx(5000.0)

        def _post_sim(payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            req = urllib.request.Request(
                f"{base}/api/research/route-b/execution-alpha/simulate",
                data=json.dumps(payload).encode("utf-8"),
                method="POST",
                headers={
                    "Content-Type": "application/json",
                    "Origin": base,
                    "X-PrismQuant-Token": srv.csrf_token,
                },
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                return r.status, json.loads(r.read().decode("utf-8"))

        # 2c) POST /simulate 真实回放 tradfi SPY（含 shadow-perp L2 深度）
        code_ok, sim_ok = _post_sim(
            {
                "market": "tradfi",
                "symbol": "SPY",
                "interval": "15m",
                "order_notional_usd": 15000,
                "horizon_bars": 6,
                "urgency": 0.55,
            }
        )
        assert code_ok == 200
        assert sim_ok["ok"] is True
        assert sim_ok["l2_context_used"] is True
        assert sim_ok["paper_only"] is True
        assert sim_ok["shadow_only"] is True
        assert sim_ok["live_unlock_allowed"] is False
        assert set(sim_ok["algorithms"].keys()) == set(EXECUTION_ALGO_NAMES)
        ad_sim = sim_ok["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]
        assert (
            abs(
                ad_sim["explicit_fee_bps"]
                + ad_sim["spread_and_impact_bps"]
                + ad_sim["adverse_selection_bps"]
                + ad_sim["opportunity_cost_bps"]
                - ad_sim["total_is_bps"]
            )
            < 1e-4
        )

        # 2d) POST /simulate 缺失标的优雅返回 HTTP 200 ok=False，绝不 500
        code_miss, sim_miss = _post_sim(
            {
                "market": "tradfi",
                "symbol": "NO_SUCH_SYM",
                "interval": "15m",
            }
        )
        assert code_miss == 200
        assert sim_miss["ok"] is False
        assert sim_miss["error"] == "insufficient_bars"
        assert sim_miss["paper_only"] is True
        assert sim_miss["shadow_only"] is True
        assert sim_miss["live_unlock_allowed"] is False
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=3)
