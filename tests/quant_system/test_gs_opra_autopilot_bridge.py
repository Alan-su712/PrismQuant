"""高盛 QIS Pillar 1：Schwab OPRA 期权曲面离线历史回灌 + Autopilot 每日同步 + EDFS 桥接离线回归测试。"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.broker.schwab_oauth import SchwabOAuthError
from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.options import schwab_chain
from quant_system.options.schwab_chain import (
    backfill_options_snapshots_to_warehouse,
    parse_schwab_chain,
)
from quant_system.research_os.data_warehouse import query_options_surface_history
from quant_system.research_os.edfs.models import TriggerEvent, TriggerEventType


def _build_synthetic_chain_df(
    *,
    symbol: str,
    spot: float = 500.0,
    iv30_atm: float = 20.0,
    iv90_atm: float = 19.0,
    skew_25d_pts: float = 6.0,
    call_oi_scale: float = 1.4,
    put_oi_scale: float = 0.9,
    captured_utc: str = "2026-06-10T18:00:00+00:00",
):
    call_map_30: dict[str, list[dict[str, Any]]] = {}
    put_map_30: dict[str, list[dict[str, Any]]] = {}
    strikes = [460.0, 480.0, 495.0, 500.0, 505.0, 520.0, 540.0]
    deltas_call = [0.85, 0.72, 0.56, 0.50, 0.44, 0.25, 0.12]
    deltas_put = [-0.12, -0.25, -0.44, -0.50, -0.56, -0.72, -0.85]
    gammas = [0.004, 0.008, 0.014, 0.016, 0.014, 0.008, 0.004]

    for k, dc, dp, gm in zip(strikes, deltas_call, deltas_put, gammas):
        k_key = f"{k:.1f}"
        c_iv = iv30_atm - (0.3 * skew_25d_pts if k > spot else 0.0)
        p_iv = iv30_atm + (0.7 * skew_25d_pts if k < spot else 0.0)
        c_oi = int((6000 if k >= spot else 1500) * call_oi_scale)
        p_oi = int((5500 if k <= spot else 1200) * put_oi_scale)
        call_map_30[k_key] = [
            {
                "symbol": f"{symbol}_30D_C_{int(k)}",
                "strikePrice": k,
                "daysToExpiration": 30,
                "bid": max(0.2, max(0.0, spot - k) + 2.5),
                "ask": max(0.3, max(0.0, spot - k) + 2.8),
                "mark": max(0.25, max(0.0, spot - k) + 2.65),
                "last": max(0.25, max(0.0, spot - k) + 2.65),
                "volatility": c_iv,
                "delta": dc,
                "gamma": gm,
                "theta": -0.12,
                "vega": 0.45,
                "totalVolume": int(c_oi * 0.25),
                "openInterest": c_oi,
                "inTheMoney": k < spot,
            }
        ]
        put_map_30[k_key] = [
            {
                "symbol": f"{symbol}_30D_P_{int(k)}",
                "strikePrice": k,
                "daysToExpiration": 30,
                "bid": max(0.2, max(0.0, k - spot) + 2.4),
                "ask": max(0.3, max(0.0, k - spot) + 2.7),
                "mark": max(0.25, max(0.0, k - spot) + 2.55),
                "last": max(0.25, max(0.0, k - spot) + 2.55),
                "volatility": p_iv,
                "delta": dp,
                "gamma": gm,
                "theta": -0.11,
                "vega": 0.45,
                "totalVolume": int(p_oi * 0.30),
                "openInterest": p_oi,
                "inTheMoney": k > spot,
            }
        ]

    payload = {
        "symbol": symbol,
        "underlyingPrice": spot,
        "callExpDateMap": {
            "2026-07-17:30": call_map_30,
            "2026-09-18:90": {
                f"{spot:.1f}": [
                    {
                        "symbol": f"{symbol}_90D_C_{int(spot)}",
                        "strikePrice": spot,
                        "daysToExpiration": 90,
                        "bid": 15.0,
                        "ask": 15.4,
                        "mark": 15.2,
                        "last": 15.2,
                        "volatility": iv90_atm,
                        "delta": 0.51,
                        "gamma": 0.009,
                        "theta": -0.07,
                        "vega": 0.85,
                        "totalVolume": 1200,
                        "openInterest": 4000,
                        "inTheMoney": False,
                    }
                ]
            },
        },
        "putExpDateMap": {
            "2026-07-17:30": put_map_30,
            "2026-09-18:90": {
                f"{spot:.1f}": [
                    {
                        "symbol": f"{symbol}_90D_P_{int(spot)}",
                        "strikePrice": spot,
                        "daysToExpiration": 90,
                        "bid": 14.5,
                        "ask": 14.9,
                        "mark": 14.7,
                        "last": 14.7,
                        "volatility": iv90_atm,
                        "delta": -0.49,
                        "gamma": 0.009,
                        "theta": -0.07,
                        "vega": 0.85,
                        "totalVolume": 1100,
                        "openInterest": 3800,
                        "inTheMoney": False,
                    }
                ]
            },
        },
    }
    return parse_schwab_chain(payload, captured_utc=captured_utc)


def _make_orchestrator(tmp_path: Path, *, edfs_scheduler: Any | None = None) -> AutopilotOrchestrator:
    return AutopilotOrchestrator(
        runtime_config_path=tmp_path / "rt.json",
        options_snapshots_dir=tmp_path / "options_snapshots",
        pred_scan_path=tmp_path / "scan.json",
        pred_ledger_path=tmp_path / "ledger.json",
        memory_path=tmp_path / "mem.jsonl",
        hypothesis_registry_path=tmp_path / "hyp.json",
        edfs_scheduler=edfs_scheduler,
    )


def test_backfill_multi_day_parquet_pit_reject_and_idempotency(tmp_path: Path) -> None:
    """历史多日 .parquet 离线回灌写入 DuckDB + 生成 summary.json + PIT 拒绝未来目录 + 重复回灌幂等。"""
    snap_dir = tmp_path / "options_snapshots"
    db_path = tmp_path / "warehouse.duckdb"

    # 1) 历史两日合法目录（无 summary.json）
    d1 = snap_dir / "2026-06-10"
    d2 = snap_dir / "2026-06-11"
    d1.mkdir(parents=True)
    d2.mkdir(parents=True)

    _build_synthetic_chain_df(
        symbol="QQQ",
        spot=500.0,
        iv30_atm=18.0,
        iv90_atm=20.0,
        skew_25d_pts=4.0,
        call_oi_scale=1.7,
        put_oi_scale=0.7,
        captured_utc="2026-06-10T18:00:00+00:00",
    ).to_parquet(d1 / "QQQ.parquet", index=False)
    _build_synthetic_chain_df(
        symbol="SPY",
        spot=540.0,
        iv30_atm=26.0,
        iv90_atm=21.0,
        skew_25d_pts=9.0,
        call_oi_scale=0.6,
        put_oi_scale=1.8,
        captured_utc="2026-06-10T18:01:00+00:00",
    ).to_parquet(d1 / "SPY.parquet", index=False)
    _build_synthetic_chain_df(
        symbol="QQQ",
        spot=505.0,
        iv30_atm=22.0,
        iv90_atm=20.0,
        skew_25d_pts=6.0,
        call_oi_scale=1.3,
        put_oi_scale=0.9,
        captured_utc="2026-06-11T18:00:00+00:00",
    ).to_parquet(d2 / "QQQ.parquet", index=False)

    # 2) 未来日期目录（严禁回灌，必须被 PIT 拒绝）与非法目录名（忽略）
    d_future = snap_dir / "2099-01-01"
    d_future.mkdir(parents=True)
    _build_synthetic_chain_df(symbol="QQQ", spot=999.0).to_parquet(d_future / "QQQ.parquet", index=False)

    d_invalid = snap_dir / "2026-02-31"
    d_invalid.mkdir(parents=True)
    _build_synthetic_chain_df(symbol="QQQ", spot=500.0).to_parquet(d_invalid / "QQQ.parquet", index=False)

    d_junk = snap_dir / "not_a_date"
    d_junk.mkdir(parents=True)
    _build_synthetic_chain_df(symbol="QQQ", spot=500.0).to_parquet(d_junk / "QQQ.parquet", index=False)

    res1 = backfill_options_snapshots_to_warehouse(snapshot_dir=snap_dir, warehouse_db_path=db_path)
    assert res1["ok"] is True
    assert res1["days_scanned"] == 2
    assert res1["days_backfilled"] == 2
    assert res1["rows_upserted"] == 3
    assert res1["latest_date"] == "2026-06-11"
    assert res1["future_days_rejected"] == 1

    # 验证 summary.json 已离线生成且字段完整
    s1 = json.loads((d1 / "summary.json").read_text(encoding="utf-8"))
    assert set(s1.keys()) == {"QQQ", "SPY"}
    assert s1["QQQ"]["as_of_date"] == "2026-06-10"
    assert s1["QQQ"]["data_source"] == "schwab_opra_parquet_backfill"
    assert s1["QQQ"]["gamma_regime"] == "POSITIVE_GAMMA"
    assert s1["SPY"]["gamma_regime"] == "NEGATIVE_GAMMA"
    assert s1["SPY"]["skew_25d"] is not None and s1["SPY"]["skew_25d"] > 0.05

    # 验证未来目录与非法目录均未生成 summary.json
    assert not (d_future / "summary.json").exists()
    assert not (d_invalid / "summary.json").exists()
    assert not (d_junk / "summary.json").exists()

    # 验证 DuckDB 已写入合法历史记录，且不包含未来日期
    qqq_hist = query_options_surface_history("QQQ", db_path=db_path)
    assert [r["as_of_date"] for r in qqq_hist] == ["2026-06-10", "2026-06-11"]
    assert qqq_hist[0]["data_source"] == "schwab_opra_parquet_backfill"
    assert qqq_hist[0]["spot"] == pytest.approx(500.0)
    assert qqq_hist[1]["spot"] == pytest.approx(505.0)

    spy_hist = query_options_surface_history("SPY", db_path=db_path)
    assert len(spy_hist) == 1
    assert spy_hist[0]["as_of_date"] == "2026-06-10"
    assert spy_hist[0]["gamma_regime"] == "NEGATIVE_GAMMA"

    # 3) 重复回灌幂等性验证：不重复生成多行；未启用 force_recompute 时不覆盖已有 summary.json 标记
    s1_mod = dict(s1)
    s1_mod["QQQ"] = {**s1["QQQ"], "data_source": "schwab_opra_live"}
    (d1 / "summary.json").write_text(json.dumps(s1_mod), encoding="utf-8")

    res2 = backfill_options_snapshots_to_warehouse(
        snapshot_dir=snap_dir,
        warehouse_db_path=db_path,
        force_recompute=False,
    )
    assert res2["ok"] is True
    assert res2["rows_upserted"] == 3
    qqq_hist_after = query_options_surface_history("QQQ", db_path=db_path)
    assert len(qqq_hist_after) == 2
    assert qqq_hist_after[0]["data_source"] == "schwab_opra_live"

    # force_recompute=True 时强制离线重算并覆盖为 schwab_opra_parquet_backfill
    res3 = backfill_options_snapshots_to_warehouse(
        snapshot_dir=snap_dir,
        warehouse_db_path=db_path,
        force_recompute=True,
    )
    assert res3["ok"] is True
    qqq_hist_forced = query_options_surface_history("QQQ", db_path=db_path)
    assert len(qqq_hist_forced) == 2
    assert qqq_hist_forced[0]["data_source"] == "schwab_opra_parquet_backfill"


def test_autopilot_registers_tradfi_opra_options_sync_job(tmp_path: Path) -> None:
    """验证 tradfi_opra_options_sync 已正确注册在 tradfi_core / tradfi 分区。"""
    orch = _make_orchestrator(tmp_path)
    st_tf = orch.get_status(domain="tradfi")
    by_id = {j["id"]: j for j in st_tf["jobs"]}
    assert "tradfi_opra_options_sync" in by_id
    job = by_id["tradfi_opra_options_sync"]
    assert job["domain"] == "tradfi"
    assert job["group"] == "tradfi_core"
    assert job["interval_sec"] == 3600
    assert job["label_cn"] == "嘉信 OPRA 期权曲面每日同步"
    assert job["label_en"] == "Schwab OPRA Vol & GEX Daily Sync"
    assert job["enabled"] is True


def test_opra_sync_skips_outside_us_rth_and_allows_manual_override(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """休市时段自动巡检优雅跳过并附带回灌摘要；手动触发可绕过休市限制。"""
    orch = _make_orchestrator(tmp_path)

    # 周六 15:00 UTC（休市）
    weekend_utc = datetime(2026, 6, 13, 15, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(orch, "_current_utc_now", lambda: weekend_utc)

    backfill_calls: list[Path] = []
    live_calls: list[dict[str, Any]] = []

    def _fake_backfill(snapshot_dir: Path = schwab_chain.OPTIONS_SNAPSHOT_DIR, **_kw: Any) -> dict[str, Any]:
        backfill_calls.append(Path(snapshot_dir))
        return {"ok": True, "days_scanned": 2, "days_backfilled": 2, "rows_upserted": 4, "latest_date": "2026-06-12"}

    def _fake_collect(*, snapshot_dir: Path, persist_warehouse: bool = True, **_kw: Any) -> list[dict[str, Any]]:
        live_calls.append({"snapshot_dir": snapshot_dir, "persist_warehouse": persist_warehouse})
        return [{"symbol": "QQQ", "as_of_date": "2026-06-13", "data_source": "schwab_opra_live", "n_contracts": 42}]

    monkeypatch.setattr(schwab_chain, "backfill_options_snapshots_to_warehouse", _fake_backfill)
    monkeypatch.setattr(schwab_chain, "collect_live_option_snapshots", _fake_collect)

    # 非手动自动触发 -> 休市跳过，不调 live collect，但已先跑离线回灌
    res_auto = orch._job_tradfi_opra_options_sync()
    assert res_auto["skipped"] is True
    assert "离线回灌 2 日/4 条" in res_auto["summary"]
    assert res_auto["payload"]["reason"] == "outside_us_rth"
    assert len(backfill_calls) == 1
    assert len(live_calls) == 0

    # 工作日美东盘前 08:30 EDT (= 12:30 UTC) -> 休市跳过
    premarket_utc = datetime(2026, 6, 15, 12, 30, tzinfo=timezone.utc)
    monkeypatch.setattr(orch, "_current_utc_now", lambda: premarket_utc)
    res_pre = orch._job_tradfi_opra_options_sync()
    assert res_pre["skipped"] is True
    assert len(live_calls) == 0

    # 手动触发 run_job_now -> 绕过休市限制成功执行
    res_manual = orch.run_job_now("tradfi_opra_options_sync")
    assert res_manual["ok"] is True
    assert res_manual["skipped"] is False
    assert len(live_calls) == 1
    assert live_calls[0]["persist_warehouse"] is True


def test_opra_sync_dedup_within_3h_and_runs_after_3h(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """当日 summary.json 距今 < 3h 时自动触发去重跳过；超过 3h 后恢复拉取。"""
    orch = _make_orchestrator(tmp_path)
    # 周一 15:00 UTC = 11:00 EDT（常规盘中）
    rth_utc = datetime(2026, 6, 15, 15, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(orch, "_current_utc_now", lambda: rth_utc)

    day_dir = Path(orch.options_snapshots_dir) / "2026-06-15"
    day_dir.mkdir(parents=True)
    summary_path = day_dir / "summary.json"
    summary_path.write_text(json.dumps({"QQQ": {"symbol": "QQQ"}}), encoding="utf-8")

    live_calls = 0

    monkeypatch.setattr(
        schwab_chain,
        "backfill_options_snapshots_to_warehouse",
        lambda snapshot_dir=None, **_kw: {
            "ok": True,
            "days_scanned": 1,
            "days_backfilled": 1,
            "rows_upserted": 1,
            "latest_date": "2026-06-15",
        },
    )

    def _fake_collect(*, snapshot_dir: Path, persist_warehouse: bool = True, **_kw: Any) -> list[dict[str, Any]]:
        nonlocal live_calls
        live_calls += 1
        return [{"symbol": "QQQ", "as_of_date": "2026-06-15", "data_source": "schwab_opra_live", "n_contracts": 50}]

    monkeypatch.setattr(schwab_chain, "collect_live_option_snapshots", _fake_collect)

    # 刚刚写入 (<3h) -> 跳过
    res_dup = orch._job_tradfi_opra_options_sync()
    assert res_dup["skipped"] is True
    assert res_dup["payload"]["reason"] == "recent_snapshot_exists"
    assert live_calls == 0

    # 将 mtime 调整为 4 小时前 (>3h) -> 正常采集
    old_ts = time.time() - 4 * 3600
    os.utime(summary_path, (old_ts, old_ts))
    res_fresh = orch._job_tradfi_opra_options_sync()
    assert res_fresh["ok"] is True
    assert not res_fresh.get("skipped")
    assert live_calls == 1


def test_opra_sync_graceful_skip_on_missing_schwab_credentials(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """缺失/未授权 Schwab token 时优雅返回 skipped=True 且不累计 fail_streak。"""
    orch = _make_orchestrator(tmp_path)
    rth_utc = datetime(2026, 6, 15, 16, 0, tzinfo=timezone.utc)  # 周一 12:00 EDT
    monkeypatch.setattr(orch, "_current_utc_now", lambda: rth_utc)
    monkeypatch.setattr(
        schwab_chain,
        "backfill_options_snapshots_to_warehouse",
        lambda snapshot_dir=None, **_kw: {
            "ok": True,
            "days_scanned": 0,
            "days_backfilled": 0,
            "rows_upserted": 0,
            "latest_date": None,
        },
    )

    def _raise_auth(*_a: Any, **_kw: Any) -> list[dict[str, Any]]:
        raise SchwabOAuthError("Schwab OAuth token 未配置或已过期")

    monkeypatch.setattr(schwab_chain, "collect_live_option_snapshots", _raise_auth)

    res = orch.run_job_now("tradfi_opra_options_sync")
    assert res["ok"] is True
    assert res["skipped"] is True
    assert "嘉信未就绪" in res["summary"]

    job = orch._jobs["tradfi_opra_options_sync"]
    assert job.fail_streak == 0
    assert job.last_error == ""
    assert job.skip_count == 1


def test_opra_sync_enqueues_edfs_data_ingested_event_on_success(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """采集成功写入 >=1 条新标的快照时向 edfs_scheduler 推送 DATA_INGESTED 事件；0 条有效标的不推送。"""

    class _MockEDFSScheduler:
        def __init__(self) -> None:
            self.events: list[TriggerEvent] = []

        def enqueue_event(self, event: TriggerEvent) -> tuple[bool, str]:
            self.events.append(event)
            return True, "accepted"

    mock_edfs = _MockEDFSScheduler()
    orch = _make_orchestrator(tmp_path, edfs_scheduler=mock_edfs)
    rth_utc = datetime(2026, 6, 15, 19, 50, tzinfo=timezone.utc)
    monkeypatch.setattr(orch, "_current_utc_now", lambda: rth_utc)
    monkeypatch.setattr(
        schwab_chain,
        "backfill_options_snapshots_to_warehouse",
        lambda snapshot_dir=None, **_kw: {
            "ok": True,
            "days_scanned": 1,
            "days_backfilled": 1,
            "rows_upserted": 2,
            "latest_date": "2026-06-12",
        },
    )

    # 两条合格快照和一条失败请求。盘中摘要不能触发研究。
    ms = int(rth_utc.timestamp()) * 1000 - 500
    verified = dict(quality="verified", spot=100, captured_utc=rth_utc.isoformat(),
                    iv_30d=0.24, iv_90d=0.2, term_ratio_30_90=1.2, skew_25d=0.04,
                    total_net_gex_m=-2, left_tail_prob=0.08, daily_bars=120)
    proof = dict(version=1, realtime=True, min_quote_ms=ms, max_quote_ms=ms, spot_quote_ms=ms)
    monkeypatch.setattr(
        schwab_chain,
        "collect_live_option_snapshots",
        lambda **_kw: [
            {**verified, "symbol": "SPY", "as_of_date": "2026-06-15", "data_source": "schwab_opra_live",
             "n_contracts": 80, "opra_proof": dict(proof, contracts=80)},
            {**verified, "symbol": "QQQ", "as_of_date": "2026-06-15", "data_source": "schwab_opra_live",
             "n_contracts": 65, "opra_proof": dict(proof, contracts=65)},
            {"symbol": "IWM", "error": "HTTP 503"},
        ],
    )

    res = orch._job_tradfi_opra_options_sync()
    assert res["ok"] is True
    assert res["payload"]["symbols_count"] == 2
    assert res["payload"]["edfs_enqueued"] is True
    assert len(mock_edfs.events) == 1

    ev = mock_edfs.events[0]
    assert isinstance(ev, TriggerEvent)
    assert ev.event_type == TriggerEventType.DATA_INGESTED
    assert ev.payload["source"] == "schwab_opra_options_sync"
    assert ev.payload["as_of_date"] == "2026-06-15"
    assert ev.payload["symbols_count"] == 2
    assert ev.payload["symbols"] == ["SPY", "QQQ"]

    # 场景 2：全部返回 error（0 有效标的） -> 不推送新事件
    monkeypatch.setattr(
        schwab_chain,
        "collect_live_option_snapshots",
        lambda **_kw: [{"symbol": "SPY", "error": "HTTP 500"}],
    )
    res_empty = orch._job_tradfi_opra_options_sync()
    assert res_empty["ok"] is True
    assert res_empty["payload"]["symbols_count"] == 0
    assert res_empty["payload"]["edfs_enqueued"] is False
    assert len(mock_edfs.events) == 1
