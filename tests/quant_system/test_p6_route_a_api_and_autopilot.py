"""PrismQuant Phase VI (Route A) Lane 4: Autopilot SEC 结构化同步、跨所套息摘要、Route A 看板 API 与 UI 离线测试。"""

from __future__ import annotations

import json
import sys
import types
from datetime import UTC, datetime, timedelta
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


def test_autopilot_registers_sec_structured_events_sync_job(tmp_path: Path) -> None:
    """验证 Phase VI 新增任务 sec_structured_events_sync 精确注册、归属 tradfi 及可启停。"""
    orch = _make_orchestrator(tmp_path)
    st = orch.get_status()
    assert st["ok"] is True
    assert st["job_count"] == 26
    by_id = {j["id"]: j for j in st["jobs"]}
    assert "sec_structured_events_sync" in by_id

    job = orch._jobs["sec_structured_events_sync"]
    assert job.domain == "tradfi"
    assert job.interval_sec == pytest.approx(21600.0)
    assert job.initial_delay_sec == pytest.approx(85.0)

    tf_st = orch.get_status(domain="tradfi")
    assert tf_st["job_count"] == 7

    p = orch.pause_job("sec_structured_events_sync")
    assert p["ok"] is True and p["enabled"] is False
    r = orch.resume_job("sec_structured_events_sync")
    assert r["ok"] is True and r["enabled"] is True


def test_job_sec_structured_events_sync_dedup_manual_bypass_and_degrade(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 sec_structured_events_sync 同日去重、手动穿透、跨日恢复、默认关闭 LLM 及异常优雅降级。"""
    orch = _make_orchestrator(tmp_path)
    day_holder = [datetime(2026, 12, 17, 14, 0, tzinfo=UTC)]
    monkeypatch.setattr(orch, "_current_utc_now", lambda: day_holder[0])

    seen_calls: list[dict[str, Any]] = []

    def _fake_sync(symbols: Any = None, *, db_path: Any = None, enable_llm: bool = False, **kwargs: Any) -> dict[str, Any]:
        seen_calls.append({"symbols": symbols, "db_path": Path(db_path), "enable_llm": enable_llm})
        return {"ok": True, "rows_upserted": 9, "form4_count": 4, "form8k_count": 5}

    _install_fake_module(
        monkeypatch,
        "quant_system.altdata.sec_event_extractor",
        sync_sec_structured_events_to_warehouse=_fake_sync,
    )

    # 1) 当日首次自动运行
    r1 = orch._job_sec_structured_events_sync()
    assert r1["ok"] is True
    assert not r1.get("skipped")
    assert len(seen_calls) == 1
    assert seen_calls[0]["db_path"] == tmp_path / "research_os" / "market_warehouse.duckdb"
    assert seen_calls[0]["enable_llm"] is False
    assert r1["payload"]["paper_only"] is True
    assert r1["payload"]["shadow_only"] is True

    # 2) 同日第二次自动运行：命中同日去重跳过
    r2 = orch._job_sec_structured_events_sync()
    assert r2["skipped"] is True
    assert len(seen_calls) == 1

    # 3) 同日手动触发：穿透同日去重
    r3 = orch.run_job_now("sec_structured_events_sync")
    assert r3["ok"] is True and r3["skipped"] is False
    assert len(seen_calls) == 2

    # 4) 跨到次日：自动运行恢复执行
    day_holder[0] = datetime(2026, 12, 18, 9, 0, tzinfo=UTC)
    r4 = orch._job_sec_structured_events_sync()
    assert r4["ok"] is True and not r4.get("skipped")
    assert len(seen_calls) == 3

    # 5) 异常优雅降级：绝不崩溃且不误锁当日去重
    day_holder[0] = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)

    def _boom(*args: Any, **kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("sec edgar offline")

    _install_fake_module(
        monkeypatch,
        "quant_system.altdata.sec_event_extractor",
        sync_sec_structured_events_to_warehouse=_boom,
    )
    r5 = orch._job_sec_structured_events_sync()
    assert r5["ok"] is False
    assert "RuntimeError" in r5["summary"]
    assert r5["payload"]["ok"] is False
    assert r5["payload"]["paper_only"] is True
    assert orch._sec_structured_last_sync_day != "2026-12-19"


def test_job_crypto_carry_shadow_attaches_cross_venue_scan_and_isolates_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 _job_crypto_carry_shadow 安全附加跨所费率扫描摘要与缓存落盘，且扫描失败不影响影子账本。"""
    orch = _make_orchestrator(tmp_path)
    monkeypatch.setattr(orch, "_resolve_crypto_autopilot_venue", lambda: ("binance", types.SimpleNamespace(crypto_scan_pool="crypto_major")))
    monkeypatch.setattr(
        orch,
        "_build_carry_market_snapshots",
        lambda *a, **kw: {
            "BTCUSDT": {
                "spot_price": 90000.0,
                "perp_price": 90090.0,
                "mark_price": 90090.0,
                "funding_rate": 0.0002,
                "funding_interval_sec": 28800,
            }
        },
    )

    from quant_system.prism_core.alpha_x import carry_shadow_ledger, execution_fsm

    monkeypatch.setattr(execution_fsm, "load_alpha_x_state", lambda *a, **kw: {})
    monkeypatch.setattr(
        carry_shadow_ledger,
        "step_carry_shadow_ledger",
        lambda **kw: {
            "ok": True,
            "shadow_only": True,
            "state": {"equity_usd": 10123.45, "positions": {"BTCUSDT": {}}, "funding_earned_usd": 45.67},
        },
    )

    scan_calls: list[int] = []

    def _fake_scan(*, top_n: int = 8, **kwargs: Any) -> dict[str, Any]:
        scan_calls.append(top_n)
        return {
            "ok": True,
            "shadow_only": True,
            "scanned_utc": "2026-12-17T12:00:00+00:00",
            "cash_and_carry_top": [
                {
                    "venue": "binance",
                    "symbol": "BTCUSDT",
                    "funding_rate_dec": 0.00025,
                    "net_apy_on_capital_pct": 14.2,
                    "breakeven_days": 3.2,
                    "eligible": True,
                }
            ],
            "cross_venue_spread_top": [
                {
                    "symbol": "ETHUSDT",
                    "long_venue": "okx",
                    "short_venue": "binance",
                    "spread_fr_dec": 0.0002,
                    "gross_spread_apy_pct": 21.9,
                    "net_spread_apy_pct": 16.5,
                    "breakeven_days": 3.3,
                    "eligible": True,
                }
            ],
            "venue_errors": {},
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.prism_core.alpha_x.cross_venue_funding_arb",
        scan_cross_venue_funding_opportunities=_fake_scan,
    )

    res = orch._job_crypto_carry_shadow()
    assert res["ok"] is True
    assert scan_calls == [5]
    cv = res["payload"]["cross_venue_scan"]
    assert cv["ok"] is True
    assert cv["shadow_only"] is True
    assert cv["eligible_cash_and_carry_count"] == 1
    assert cv["eligible_cross_venue_count"] == 1
    cache_file = tmp_path / "research_os" / "cross_venue_carry_scan_cache.json"
    assert cache_file.is_file()
    saved = json.loads(cache_file.read_text(encoding="utf-8"))
    assert saved["cash_and_carry_top"][0]["symbol"] == "BTCUSDT"

    # 跨所扫描异常时绝不影响原影子账本运行
    def _scan_boom(**kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("all venues down")

    _install_fake_module(
        monkeypatch,
        "quant_system.prism_core.alpha_x.cross_venue_funding_arb",
        scan_cross_venue_funding_opportunities=_scan_boom,
    )
    res_fail = orch._job_crypto_carry_shadow()
    assert res_fail["ok"] is True
    assert "$10,123.45" in res_fail["summary"]
    assert res_fail["payload"]["cross_venue_scan"]["ok"] is False
    assert "RuntimeError" in res_fail["payload"]["cross_venue_scan"]["error"]


def test_get_route_a_alpha_board_contract_cache_live_scan_freeze_and_heavy_strip(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 GET /api/research/route-a/alpha-board 契约：默认零外网读缓存、?live_scan=1、冻结基线、截断与零数组泄漏。"""
    assert "/api/research/route-a/alpha-board" in routes_research_os.RESEARCH_OS_GET_PATHS
    srv = _FakeSrv(tmp_path)

    from quant_system.prism_core.alpha_x import carry_shadow_ledger
    from quant_system.research_os import data_warehouse

    monkeypatch.setattr(
        carry_shadow_ledger,
        "load_carry_shadow_state",
        lambda path=None, **kw: {
            "shadow_only": True,
            "initial_capital_usd": 10000.0,
            "cash_usd": 6000.0,
            "equity_usd": 10250.5,
            "funding_earned_usd": 310.5,
            "fees_paid_usd": 60.0,
            "basis_pnl_usd": 0.0,
            "realized_pnl_usd": 250.5,
            "max_basis_drawdown_usd": -12.0,
            "positions": {
                "BTCUSDT": {
                    "capital_locked_usd": 4000.0,
                    "funding_earned_usd": 310.5,
                    "basis_bps": 5.0,
                    "basis_pnl_usd": 0.0,
                    "expected_net_apy_pct": 12.5,
                    "neg_funding_streak": 0,
                }
            },
            "closed_positions": [],
            "cycles": 18,
            "updated_utc": "2026-12-17T12:00:00+00:00",
            # 故意注入重型数组键验证纵深剥离
            "target_weights_history": [{"BTCUSDT": 0.4}],
        },
    )

    long_summary = "A" * 240

    def _fake_query(symbols: Any = None, *, limit: int = 12, db_path: Any = None, **kw: Any) -> list[dict[str, Any]]:
        assert 12 <= int(limit) <= 500
        assert Path(db_path) == tmp_path / "research_os" / "market_warehouse.duckdb"
        return [
            {
                "symbol": "NVDA",
                "form_type": "4",
                "filed_date": "2026-12-16",
                "available_date": "2026-12-17",
                "event_type": "INSIDER_OPEN_BUY",
                "polarity": 1.0,
                "confidence": 0.95,
                "net_insider_usd": 520000.0,
                "insider_role": "CEO",
                "extractor": "form4_xml",
                "summary": long_summary,
                "net_returns_series": [0.01, 0.02],
                "trades": [{"id": 1}],
            },
            {
                "symbol": "MSFT",
                "form_type": "8-K",
                "filed_date": "2026-12-15",
                "available_date": "2026-12-16",
                "event_type": "BUYBACK",
                "polarity": 0.6,
                "confidence": 0.85,
                "net_insider_usd": None,
                "insider_role": "",
                "extractor": "rule_deterministic",
                "summary": "Board authorized $10B share repurchase program.",
                "equity_curve": [100.0, 102.0],
            },
        ]

    monkeypatch.setattr(data_warehouse, "query_sec_structured_events", _fake_query, raising=False)

    # 1) 默认不带 ?live_scan=1 且无缓存文件：绝不调用跨所扫描（防 HTTP 阻塞外网），未冻结返回 frozen=False
    def _must_not_call(**kwargs: Any) -> dict[str, Any]:
        raise AssertionError("default GET without live_scan=1 must not invoke live cross-venue scan")

    _install_fake_module(
        monkeypatch,
        "quant_system.prism_core.alpha_x.cross_venue_funding_arb",
        scan_cross_venue_funding_opportunities=_must_not_call,
    )

    h1 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h1, srv, "/api/research/route-a/alpha-board", {}) is True
    assert h1.status == 200
    p1 = h1.payload
    assert p1 is not None
    assert p1["ok"] is True
    assert p1["paper_only"] is True
    assert p1["shadow_only"] is True
    assert p1["live_unlock_allowed"] is False
    assert p1["left_track_freeze"]["frozen"] is False
    assert p1["delta_neutral_carry"]["health_grade"] == "HEALTHY"
    assert p1["delta_neutral_carry"]["net_funding_usd"] == pytest.approx(250.5)
    assert p1["delta_neutral_carry"]["cross_venue"]["source"] == "empty"
    assert p1["delta_neutral_carry"]["cross_venue"]["cached"] is False
    assert p1["delta_neutral_carry"]["cross_venue"]["cash_and_carry_top"] == []
    assert p1["sec_event_alpha"]["total_count"] == 2
    assert p1["sec_event_alpha"]["insider_open_buy_count"] == 1
    assert p1["sec_event_alpha"]["form8k_count"] == 1
    assert len(p1["sec_event_alpha"]["events"][0]["summary"]) <= 160
    assert p1["sec_event_alpha"]["events"][0]["summary"].endswith("...")

    raw_json = json.dumps(p1, ensure_ascii=False)
    for bad in FORBIDDEN_HEAVY_ARRAY_KEYS:
        assert bad not in raw_json
    assert '"trades"' not in raw_json

    # 2) 存在 paper_freeze_baseline.json 与缓存文件时：返回冻结进度与缓存榜（依然零外网）
    now_utc = datetime.now(UTC)
    frozen_dt = now_utc - timedelta(days=12, hours=3)
    target_dt = frozen_dt + timedelta(days=90)
    (tmp_path / "paper_freeze_baseline.json").write_text(
        json.dumps(
            {
                "release_version": "v0.34.0",
                "tradfi_strategy_locked": "allweather_hrp_dual_mom",
                "crypto_strategy_locked": "meta_carry_4h",
                "frozen_utc": frozen_dt.isoformat(timespec="seconds"),
                "gate_90d_target_utc": target_dt.isoformat(timespec="seconds"),
            }
        ),
        encoding="utf-8",
    )
    cache_path = tmp_path / "research_os" / "cross_venue_carry_scan_cache.json"
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(
        json.dumps(
            {
                "ok": True,
                "shadow_only": True,
                "scanned_utc": "2026-12-17T12:15:00+00:00",
                "cash_and_carry_top": [
                    {
                        "venue": "bybit",
                        "symbol": "SOLUSDT",
                        "funding_rate_dec": 0.0003,
                        "net_apy_on_capital_pct": 17.5,
                        "breakeven_days": 2.6,
                        "eligible": True,
                    }
                ],
                "cross_venue_spread_top": [],
                "venue_errors": {},
            }
        ),
        encoding="utf-8",
    )

    h2 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h2, srv, "/api/research/route-a/alpha-board", {}) is True
    assert h2.status == 200
    p2 = h2.payload
    assert p2 is not None and p2["ok"] is True
    fz = p2["left_track_freeze"]
    assert fz["frozen"] is True
    assert fz["release_version"] == "v0.34.0"
    assert fz["tradfi_strategy_locked"] == "allweather_hrp_dual_mom"
    assert fz["crypto_strategy_locked"] == "meta_carry_4h"
    assert fz["elapsed_days"] == 12
    assert fz["remaining_days"] == 78
    assert p2["delta_neutral_carry"]["cross_venue"]["source"] == "cache_file"
    assert p2["delta_neutral_carry"]["cross_venue"]["cached"] is True
    assert p2["delta_neutral_carry"]["cash_and_carry_opportunities"] == 1

    # 3) GET ?live_scan=1 严格保持只读幂等（绝不通过 GET 刷 3 所外网），真正实时扫盘由 POST /api/research/route-a/live-scan 执行
    assert "/api/research/route-a/live-scan" in routes_research_os.RESEARCH_OS_POST_PATHS
    live_calls: list[int] = []

    def _live_scan(*, top_n: int = 8, **kw: Any) -> dict[str, Any]:
        live_calls.append(top_n)
        return {
            "ok": True,
            "shadow_only": True,
            "cash_and_carry_top": [
                {
                    "venue": "binance",
                    "symbol": "BTCUSDT",
                    "funding_rate_dec": 0.0002,
                    "net_apy_on_capital_pct": 11.4,
                    "breakeven_days": 4.0,
                    "eligible": True,
                }
            ],
            "cross_venue_spread_top": [
                {
                    "symbol": "BTCUSDT",
                    "long_venue": "okx",
                    "short_venue": "binance",
                    "spread_fr_dec": 0.00018,
                    "gross_spread_apy_pct": 19.7,
                    "net_spread_apy_pct": 14.5,
                    "breakeven_days": 3.7,
                    "eligible": True,
                }
            ],
            "venue_errors": {},
        }

    _install_fake_module(
        monkeypatch,
        "quant_system.prism_core.alpha_x.cross_venue_funding_arb",
        scan_cross_venue_funding_opportunities=_live_scan,
    )

    h3_get = _FakeHandler()
    assert routes_research_os.handle_research_os_get(
        h3_get, srv, "/api/research/route-a/alpha-board", {"live_scan": ["1"]}
    ) is True
    assert h3_get.status == 200
    assert live_calls == []
    assert h3_get.payload is not None
    assert h3_get.payload["read_only_get"] is True
    assert h3_get.payload["live_scan_endpoint"] == "POST /api/research/route-a/live-scan"
    assert "readonly_notice" in h3_get.payload

    h3_post = _FakeHandler()
    assert routes_research_os.handle_research_os_post(
        h3_post, srv, "/api/research/route-a/live-scan", {}
    ) is True
    assert h3_post.status == 200
    assert live_calls == [5]
    p3 = h3_post.payload
    assert p3 is not None and p3["ok"] is True
    assert p3["paper_only"] is True
    assert p3["shadow_only"] is True
    assert p3["live_unlock_allowed"] is False
    assert p3["delta_neutral_carry"]["cross_venue"]["source"] == "live_scan"
    assert p3["delta_neutral_carry"]["cross_venue"]["live_scan"] is True
    assert p3["delta_neutral_carry"]["cross_venue_spread_opportunities"] == 1


def test_get_route_a_alpha_board_safe_200_on_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证任何子模块异常时路由绝不抛 500，统一返回 HTTP 200 + ok=False + paper_only/shadow_only。"""
    srv = _FakeSrv(tmp_path)
    from quant_system.research_os import data_warehouse

    def _boom_sec(**kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError("duckdb unavailable")

    monkeypatch.setattr(data_warehouse, "query_sec_structured_events", _boom_sec, raising=False)

    h1 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h1, srv, "/api/research/route-a/alpha-board", {}) is True
    assert h1.status == 200
    assert h1.payload is not None
    assert h1.payload["ok"] is False
    assert h1.payload["paper_only"] is True
    assert h1.payload["shadow_only"] is True
    assert h1.payload["sec_event_alpha"]["ok"] is False
    assert "RuntimeError" in h1.payload["error"]

    # 外层构建器直接崩溃时依然 HTTP 200 + ok=False
    monkeypatch.setattr(
        routes_research_os,
        "_build_route_a_alpha_board",
        lambda *a, **kw: (_ for _ in ()).throw(ValueError("unexpected crash")),
    )
    h2 = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h2, srv, "/api/research/route-a/alpha-board", {}) is True
    assert h2.status == 200
    assert h2.payload is not None
    assert h2.payload["ok"] is False
    assert h2.payload["paper_only"] is True
    assert h2.payload["shadow_only"] is True
    assert "ValueError" in h2.payload["error"]


def test_research_os_js_mounts_route_a_board_within_budget_and_css_guardrails() -> None:
    """验证 research_os.js 挂载 #rosRouteABar、接入 i18n 刷新且严守 1.75MB 红线与 CSS 变量规范。"""
    repo_root = Path(__file__).resolve().parents[2]
    js_path = repo_root / "quant_system" / "dashboard" / "research_os.js"
    src = js_path.read_text(encoding="utf-8")
    for token in (
        "rosRouteABar",
        "rosRefreshRouteABoard",
        "/api/research/route-a/alpha-board",
        "/api/research/route-a/live-scan",
        "btnRosRouteARefresh",
        "btnRosRouteALiveScan",
        "_renderRosRouteABar",
    ):
        assert token in src, f"research_os.js 缺少右轨 A 路线面板标识: {token}"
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


def test_real_end_to_end_offline_integration_with_lane1_and_lane2(tmp_path: Path) -> None:
    """真实离线跨车道联调：无 mock 跑通 Lane 1 跨所套息 + Carry 影子账本 + Lane 2 SEC DuckDB + Route A HTTP API。"""
    from quant_system.altdata.sec_event_extractor import (
        sync_sec_structured_events_to_warehouse,
    )
    from quant_system.prism_core.alpha_x.carry_shadow_ledger import (
        step_carry_shadow_ledger,
    )
    from quant_system.prism_core.alpha_x.cross_venue_funding_arb import (
        scan_cross_venue_funding_opportunities,
    )
    from quant_system.research_os.data_warehouse import (
        query_sec_structured_events,
        upsert_sec_structured_events,
    )

    assert callable(sync_sec_structured_events_to_warehouse)
    assert callable(scan_cross_venue_funding_opportunities)
    assert callable(query_sec_structured_events)

    rt_dir = tmp_path
    wh_path = rt_dir / "research_os" / "market_warehouse.duckdb"
    wh_path.parent.mkdir(parents=True, exist_ok=True)

    # 1) 真实推进隔离目录的 Carry 影子账本
    carry_state_path = rt_dir / "crypto" / "carry_shadow_ledger.json"
    step_res = step_carry_shadow_ledger(
        {
            "BTCUSDT": {
                "spot_price": 90_000.0,
                "perp_price": 90_045.0,
                "mark_price": 90_045.0,
                "funding_rate": 0.00025,
                "funding_interval_sec": 28_800,
            }
        },
        state_path=carry_state_path,
        persist=True,
    )
    assert step_res["ok"] is True and step_res["shadow_only"] is True

    # 2) 真实调用 Lane 1 跨所费率扫描器（纯内存 fake adapters，零外网）并写入隔离缓存
    class _MemAdapter:
        def __init__(self, rows: dict[str, dict[str, Any]]) -> None:
            self._rows = rows

        def premium_index(self) -> dict[str, dict[str, Any]]:
            return dict(self._rows)

    cv_res = scan_cross_venue_funding_opportunities(
        venues=("binance", "okx"),
        adapters={
            "binance": _MemAdapter(
                {
                    "BTCUSDT": {"mark_price": 90050.0, "index_price": 90000.0, "last_funding_rate": 0.00035, "funding_interval_sec": 28800},
                    "ETHUSDT": {"mark_price": 3200.0, "index_price": 3198.0, "last_funding_rate": 0.00028, "funding_interval_sec": 28800},
                }
            ),
            "okx": _MemAdapter(
                {
                    "BTCUSDT": {"mark_price": 90020.0, "index_price": 90000.0, "last_funding_rate": 0.00005, "funding_interval_sec": 28800},
                    "ETHUSDT": {"mark_price": 3199.0, "index_price": 3198.0, "last_funding_rate": 0.00002, "funding_interval_sec": 28800},
                }
            ),
        },
        top_n=5,
    )
    assert cv_res["ok"] is True
    assert cv_res["shadow_only"] is True
    assert cv_res["cash_and_carry_eligible_count"] >= 1
    assert cv_res["cross_venue_spread_eligible_count"] >= 1

    cache_path = wh_path.parent / "cross_venue_carry_scan_cache.json"
    cache_path.write_text(json.dumps(cv_res), encoding="utf-8")

    # 3) 真实调用 Lane 2 DuckDB 写入 Form 4 真买入 + 8-K 事件（含超长摘要验证 <= 160 截断）
    up_res = upsert_sec_structured_events(
        [
            {
                "symbol": "NVDA",
                "form_type": "4",
                "filed_date": "2026-12-16",
                "accession_no": "0001045810-26-000101",
                "event_type": "INSIDER_OPEN_BUY",
                "polarity": 1.0,
                "confidence": 0.95,
                "net_insider_usd": 750_000.0,
                "insider_role": "CEO",
                "extractor": "form4_xml",
                "summary": "Executive open-market purchase " + ("detail " * 35),
            },
            {
                "symbol": "AAPL",
                "form_type": "8-K",
                "filed_date": "2026-12-15",
                "accession_no": "0000320193-26-000202",
                "event_type": "BUYBACK",
                "polarity": 0.6,
                "confidence": 0.85,
                "extractor": "rule_deterministic",
                "summary": "Authorized new share repurchase program.",
            },
        ],
        db_path=wh_path,
    )
    assert up_res["ok"] is True and up_res["upserted"] == 2

    # 4) 写入隔离左轨冻结基线
    now_utc = datetime.now(UTC)
    (rt_dir / "paper_freeze_baseline.json").write_text(
        json.dumps(
            {
                "release_version": "v0.34.0",
                "tradfi_strategy_locked": "allweather_hrp_dual_mom",
                "crypto_strategy_locked": "meta_carry_4h",
                "frozen_utc": (now_utc - timedelta(days=5, hours=1)).isoformat(timespec="seconds"),
                "gate_90d_target_utc": (now_utc + timedelta(days=84, hours=23)).isoformat(timespec="seconds"),
            }
        ),
        encoding="utf-8",
    )

    # 5) 真实调用 GET /api/research/route-a/alpha-board
    srv = _FakeSrv(rt_dir)
    h = _FakeHandler()
    assert routes_research_os.handle_research_os_get(h, srv, "/api/research/route-a/alpha-board", {}) is True
    assert h.status == 200
    body = h.payload
    assert body is not None
    assert body["ok"] is True
    assert body["paper_only"] is True
    assert body["shadow_only"] is True
    assert body["live_unlock_allowed"] is False

    # 左轨冻结基线
    fz = body["left_track_freeze"]
    assert fz["frozen"] is True
    assert fz["release_version"] == "v0.34.0"
    assert fz["tradfi_strategy_locked"] == "allweather_hrp_dual_mom"
    assert fz["crypto_strategy_locked"] == "meta_carry_4h"
    assert fz["elapsed_days"] == 5
    assert fz["remaining_days"] == 85

    # Delta-Neutral Carry + 跨所缓存
    dn = body["delta_neutral_carry"]
    assert dn["ok"] is True and dn["shadow_only"] is True
    assert dn["open_pairs_count"] == 1
    assert dn["cross_venue"]["source"] == "cache_file"
    assert dn["cross_venue"]["cached"] is True
    assert dn["cash_and_carry_opportunities"] >= 1
    assert dn["cross_venue_spread_opportunities"] >= 1

    # SEC 结构化事件流
    se = body["sec_event_alpha"]
    assert se["ok"] is True
    assert se["total_count"] == 2
    assert se["insider_open_buy_count"] == 1
    assert se["form8k_count"] == 1
    assert all(len(ev["summary"]) <= 160 for ev in se["events"])

    raw_json = json.dumps(body, ensure_ascii=False)
    for bad in FORBIDDEN_HEAVY_ARRAY_KEYS:
        assert bad not in raw_json
    assert '"trades"' not in raw_json

