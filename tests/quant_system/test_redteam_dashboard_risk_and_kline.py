"""红队深度加固回归测试（Lane 5）：
1. 六层风控中心（risk_overview.py）兼容 runner/paper_broker/futures_paper_broker 真实 schema，救活持仓权重与当日回撤警戒/熔断；
2. Autopilot Carry 影子账本行情构造严格区分独立 index_price/spot_price 与 mark_price/perp_price，真实追踪基差回撤，缺失时显式标注 basis_estimated=False；
3. Autopilot 纸面漂移审计（_job_crypto_paper_drift_audit）透传/lazy 获取 edfs_scheduler，消除与 EDFS 断联；
4. 美股 K 线持仓叠加层（kline_service.py）兼容 avg_price/avg_cost/entry_price，缺失显式止损价时由 high_water_mark + 运行时止损比例推导追踪止损线；
5. Research OS 路由（routes_research_os.py）数值参数 0/0.0 保真，以及前端（research_os.js）一键部署影跑参数与 8 截面因子双语文案对齐。
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.dashboard.autopilot_orchestrator import AutopilotOrchestrator
from quant_system.dashboard.kline_service import _build_tradfi_overlays, fetch_market_klines
from quant_system.dashboard.risk_overview import build_risk_center_payload
from quant_system.prism_core.alpha_x.carry_shadow_ledger import step_carry_shadow_ledger
from quant_system.runtime_config import UserRuntimeConfig, save_runtime_config


def _risk_center_kwargs(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "status_path": tmp_path / "status.json",
        "paper_ledger_path": tmp_path / "paper_ledger.json",
        "live_ledger_path": tmp_path / "live_ledger.json",
        "validation_path": tmp_path / "val.json",
        "kill_switch_path": tmp_path / "kill.flag",
        "logs_dir": tmp_path / "logs",
        "risk_radar_path": tmp_path / "radar.json",
        "h19_watchlist_path": tmp_path / "h19.json",
        "options_snapshots_dir": tmp_path / "opt",
        "evolution_report_path": tmp_path / "evo.json",
        "runtime_config_path": tmp_path / "user_config.json",
        "secrets_path": tmp_path / "secrets.json",
        "futures_ledger_path": tmp_path / "futures_ledger.json",
        "leverage_audit_path": tmp_path / "lev_audit.json",
    }
    base.update(overrides)
    return base


def test_risk_center_reads_runner_and_paper_broker_real_schema_and_triggers_drawdown_gates(tmp_path: Path) -> None:
    """验证风控中心兼容 runner/paper_broker/futures_paper_broker 真实 schema，并激活当日回撤警戒/熔断。"""
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="schwab",
            risk_overrides={
                "max_positions": 4,
                "max_position_pct": 0.65,
                "intraday_stop_loss_pct": 0.08,
                "daily_loss_limit_pct": 0.08,
            },
        ),
        cfg_path,
    )

    # 1) runner.py 真实 schema（仅有 quantity/avg_price/daily_pnl=-1200，无 qty/avg_cost/daily_return_pct）
    status_path = tmp_path / "status.json"
    status_path.write_text(
        json.dumps(
            {
                "mode": "paper",
                "equity": 8800.0,
                "daily_pnl": -1200.0,
                "positions": {
                    "NVDA": {"quantity": 40.0, "avg_price": 120.0, "mark_price": 125.0},
                },
            }
        ),
        encoding="utf-8",
    )

    # futures_paper_broker.py 真实 schema（equity_usd / wallet_balance_usd / quantity）
    fut_path = tmp_path / "futures_ledger.json"
    fut_path.write_text(
        json.dumps(
            {
                "wallet_balance_usd": 12000.0,
                "equity_usd": 12345.67,
                "positions": {
                    "BTCUSDT": {"quantity": 0.25, "side": "LONG"},
                    "ETHUSDT": {"qty": 1.5, "side": "SHORT"},
                },
            }
        ),
        encoding="utf-8",
    )

    payload_crit = build_risk_center_payload(**_risk_center_kwargs(tmp_path))
    assert payload_crit["meters"]["slots"]["used"] == 1
    assert payload_crit["meters"]["concentration"]["max_symbol"] == "NVDA"
    assert payload_crit["meters"]["concentration"]["max_weight_pct"] == pytest.approx(56.82, abs=0.01)
    assert payload_crit["exposures"][0]["qty"] == 40.0
    assert payload_crit["exposures"][0]["market_value_usd"] == 5000.0
    assert payload_crit["exposures"][0]["unrealized_pnl_pct"] == pytest.approx(4.17, abs=0.01)
    # start_equity = 8800 - (-1200) = 10000 -> daily_dd_pct = 12.0% >= 8.0% -> critical 熔断
    assert payload_crit["meters"]["daily_drawdown"]["current_pct"] == pytest.approx(12.0, abs=0.01)
    assert payload_crit["overall"]["level"] == "critical"
    # L2 合约持仓数与权益准确读出
    assert payload_crit["layers"]["l2_futures"]["open_futures_positions"] == 2
    assert payload_crit["layers"]["l2_futures"]["futures_equity_usd"] == pytest.approx(12345.67, abs=0.01)

    # 2) 当日回撤处于警戒区间（8.0% * 0.65 = 5.2% <= 6.0% < 8.0%）-> 精准触发 warn
    status_path.write_text(
        json.dumps(
            {
                "mode": "paper",
                "equity": 9400.0,
                "daily_pnl": -600.0,
                "positions": {
                    "AAPL": {"quantity": 10.0, "avg_price": 200.0},
                },
            }
        ),
        encoding="utf-8",
    )
    # 同时验证 futures_ledger 回退 wallet_balance_usd
    fut_path.write_text(
        json.dumps({"wallet_balance_usd": 9876.5, "positions": {"SOLUSDT": {"quantity": 12.0}}}),
        encoding="utf-8",
    )
    payload_warn = build_risk_center_payload(**_risk_center_kwargs(tmp_path))
    assert payload_warn["meters"]["daily_drawdown"]["current_pct"] == pytest.approx(6.0, abs=0.01)
    assert payload_warn["overall"]["level"] == "warn"
    assert payload_warn["meters"]["concentration"]["max_symbol"] == "AAPL"
    assert payload_warn["meters"]["concentration"]["max_weight_pct"] == pytest.approx(21.28, abs=0.01)
    assert payload_warn["layers"]["l2_futures"]["open_futures_positions"] == 1
    assert payload_warn["layers"]["l2_futures"]["futures_equity_usd"] == pytest.approx(9876.5, abs=0.01)

    # 3) 纯 paper_broker.py 账本 fallback（无 status.json，仅 cash + positions[quantity/avg_price]）
    status_path.unlink()
    (tmp_path / "paper_ledger.json").write_text(
        json.dumps(
            {
                "cash": 4000.0,
                "positions": {"MSFT": {"quantity": 15.0, "avg_price": 400.0}},
            }
        ),
        encoding="utf-8",
    )
    # futures equity_usd == 0.0 必须保真，不被 wallet_balance_usd 掩盖
    fut_path.write_text(
        json.dumps({"equity_usd": 0.0, "wallet_balance_usd": 5000.0, "positions": {}}),
        encoding="utf-8",
    )
    payload_pb = build_risk_center_payload(**_risk_center_kwargs(tmp_path))
    assert payload_pb["meters"]["slots"]["used"] == 1
    assert payload_pb["meters"]["concentration"]["max_symbol"] == "MSFT"
    assert payload_pb["meters"]["concentration"]["max_weight_pct"] == pytest.approx(60.0, abs=0.01)
    assert payload_pb["layers"]["l2_futures"]["futures_equity_usd"] == 0.0


def test_carry_shadow_separates_index_and_mark_price_and_tracks_basis_drawdown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 Carry 影子账本区分独立 index_price 与 mark_price 产生非零基差与基差回撤，缺失现货价时标注 basis_estimated=False。"""
    ax_state = {
        "cta_meta": {
            "live_funding_rates_pct": {"BTCUSDT": 0.05, "ETHUSDT": 0.04},
            "live_funding_intervals_sec": {"BTCUSDT": 28800, "ETHUSDT": 28800},
        },
        "positions": {
            "ETHUSDT": {"mark_price": 3000.0, "entry_price": 2990.0},
        },
        "last_signals": [],
    }
    ws_snaps_t1 = {
        "BTCUSDT": {"index_price": 100.0, "mark_price": 100.5},
        # ETHUSDT 没有独立 index_price，仅有 mark_price
        "ETHUSDT": {"index_price": 0.0, "mark_price": 3000.0},
    }

    snaps_t1 = AutopilotOrchestrator._build_carry_market_snapshots(ax_state, ws_snapshots=ws_snaps_t1)
    assert snaps_t1["BTCUSDT"]["spot_price"] == pytest.approx(100.0)
    assert snaps_t1["BTCUSDT"]["perp_price"] == pytest.approx(100.5)
    assert snaps_t1["BTCUSDT"]["basis_estimated"] is True
    assert snaps_t1["ETHUSDT"]["spot_price"] == pytest.approx(3000.0)
    assert snaps_t1["ETHUSDT"]["perp_price"] == pytest.approx(3000.0)
    assert snaps_t1["ETHUSDT"]["basis_estimated"] is False

    # 推演 Carry 影子账本：第一拍开仓产生非零基差 50 bps；第二拍永续溢价扩至 150 bps 真实记入基差回撤
    carry_path = tmp_path / "carry_shadow.json"
    t1 = datetime(2026, 12, 16, 0, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 16, 1, 0, tzinfo=timezone.utc)
    r1 = step_carry_shadow_ledger(
        {"BTCUSDT": snaps_t1["BTCUSDT"]},
        state_path=carry_path,
        persist=True,
        now=t1,
    )
    pos_t1 = r1["state"]["positions"]["BTCUSDT"]
    assert pos_t1["entry_spot"] == pytest.approx(100.0)
    assert pos_t1["entry_perp"] == pytest.approx(100.5)
    assert pos_t1["basis_bps"] == pytest.approx(50.0, abs=0.05)

    snaps_t2 = AutopilotOrchestrator._build_carry_market_snapshots(
        ax_state,
        ws_snapshots={"BTCUSDT": {"index_price": 100.0, "mark_price": 101.5}},
    )
    r2 = step_carry_shadow_ledger(
        {"BTCUSDT": snaps_t2["BTCUSDT"]},
        state_path=carry_path,
        persist=True,
        now=t2,
    )
    assert r2["state"]["positions"]["BTCUSDT"]["basis_bps"] == pytest.approx(150.0, abs=0.05)
    assert r2["basis_pnl_usd"] < 0.0
    assert r2["max_basis_drawdown_usd"] < 0.0

    # 端到端检验 _job_crypto_carry_shadow 零网络走通并透传独立基差快照
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_path)
    orch = AutopilotOrchestrator(runtime_config_path=cfg_path, auto_register_defaults=False)

    class _FakeFeed:
        def snapshots(self) -> dict[str, dict[str, float]]:
            return {"BTCUSDT": {"index_price": 200.0, "mark_price": 201.0}}

    captured: dict[str, Any] = {}

    def _fake_step(*, market_snapshots: dict[str, Any], persist: bool = True, **kwargs: Any) -> dict[str, Any]:
        captured["snaps"] = market_snapshots
        return step_carry_shadow_ledger(
            market_snapshots=market_snapshots,
            state_path=tmp_path / "carry_e2e.json",
            persist=persist,
            now=t1,
        )

    monkeypatch.setattr("quant_system.prism_core.alpha_x.execution_fsm.load_alpha_x_state", lambda vid, state_path=None: ax_state)
    monkeypatch.setattr("quant_system.prism_core.realtime.ws_stream.get_realtime_feed", lambda vid, auto_start=False: _FakeFeed())
    monkeypatch.setattr("quant_system.prism_core.alpha_x.carry_shadow_ledger.step_carry_shadow_ledger", _fake_step)
    monkeypatch.setattr("quant_system.paths.crypto_scan_path", lambda vid, mode: tmp_path / f"missing_{vid}_{mode}.json")

    job_res = orch._job_crypto_carry_shadow()
    assert job_res["ok"] is True
    assert captured["snaps"]["BTCUSDT"]["spot_price"] == pytest.approx(200.0)
    assert captured["snaps"]["BTCUSDT"]["perp_price"] == pytest.approx(201.0)
    assert captured["snaps"]["BTCUSDT"]["basis_estimated"] is True
    assert captured["snaps"]["ETHUSDT"]["basis_estimated"] is False
    assert job_res["payload"]["state"]["positions"]["BTCUSDT"]["basis_bps"] == pytest.approx(50.0, abs=0.05)


def test_autopilot_paper_drift_audit_passes_edfs_scheduler_and_enqueues_event(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 _job_crypto_paper_drift_audit 将 edfs_scheduler 透传给审计函数并在漂移时入队 PAPER_DRIFT 事件。"""
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(UserRuntimeConfig(venue="binance"), cfg_path)

    enqueued: list[Any] = []

    class _FakeEdfsScheduler:
        def enqueue_event(self, ev: Any) -> tuple[bool, str]:
            enqueued.append(ev)
            return True, "queued"

    fake_sched = _FakeEdfsScheduler()

    # 1) 外部注入 edfs_scheduler 时，漂移真实入队 EDFS
    from quant_system.prism_core.alpha_x import paper_drift_audit as pda

    real_audit = pda.audit_alpha_x_paper_drift
    drifted_state = {
        "closed_trades": [
            {
                "symbol": "BTCUSDT",
                "notional_usd": 1000.0,
                "fee_usd": 2.5,  # 远高于模型 0.70 USD（2bp+5bp），触发 FEE_DRIFT
                "entry_fee_mode": "MAKER",
                "realized_slippage_bps": 9.0,  # 3.0x > 1.5x，触发 SLIPPAGE_MULT
                "closed_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        ],
        "funding_net_usd": 0.0,
    }

    def _wrapped_audit(*, venue: str = "binance", persist: bool = True, edfs_scheduler: Any = None, **kwargs: Any) -> dict[str, Any]:
        return real_audit(
            state=drifted_state,
            venue=venue,
            save_path=tmp_path / "drift_report.json",
            persist=persist,
            edfs_scheduler=edfs_scheduler,
        )

    monkeypatch.setattr(pda, "audit_alpha_x_paper_drift", _wrapped_audit)
    orch_injected = AutopilotOrchestrator(
        runtime_config_path=cfg_path,
        edfs_scheduler=fake_sched,
        auto_register_defaults=False,
    )
    out = orch_injected._job_crypto_paper_drift_audit()
    assert out["ok"] is True
    assert out["payload"]["drift_detected"] is True
    assert out["payload"]["edfs_enqueued"] is True
    assert len(enqueued) == 1
    assert enqueued[0].event_type.value == "PAPER_DRIFT"
    assert enqueued[0].priority == 0

    # 2) 未显式注入时，通过 create_default_edfs_scheduler 安全 lazy 获取并透传
    lazy_called = {"count": 0}
    enqueued_lazy: list[Any] = []

    class _LazySched:
        def enqueue_event(self, ev: Any) -> tuple[bool, str]:
            enqueued_lazy.append(ev)
            return True, "lazy_queued"

    def _fake_create_default_edfs_scheduler() -> Any:
        lazy_called["count"] += 1
        return _LazySched()

    monkeypatch.setattr("quant_system.research_os.edfs.create_default_edfs_scheduler", _fake_create_default_edfs_scheduler)
    orch_lazy = AutopilotOrchestrator(runtime_config_path=cfg_path, auto_register_defaults=False)
    out_lazy = orch_lazy._job_crypto_paper_drift_audit()
    assert lazy_called["count"] == 1
    assert out_lazy["payload"]["edfs_enqueued"] is True
    assert len(enqueued_lazy) == 1


def test_kline_tradfi_overlay_reads_avg_price_and_derives_hwm_trailing_stop(tmp_path: Path) -> None:
    """验证美股模拟盘 K 线持仓叠加层读出 paper_broker 的 avg_price 并由 high_water_mark 推导追踪止损线。"""
    cfg_p = tmp_path / "user_config.json"
    led_p = tmp_path / "paper_ledger.json"
    ast_p = tmp_path / "alpha_state.json"

    save_runtime_config(
        UserRuntimeConfig(
            venue="schwab",
            risk_overrides={"intraday_stop_loss_pct": 0.08},
        ),
        cfg_p,
    )
    # 真实 paper_broker.py schema：仅有 quantity 与 avg_price（无 avg_cost / entry_price）
    led_p.write_text(
        json.dumps(
            {
                "cash": 5000.0,
                "positions": {
                    "NVDA": {"quantity": 25.0, "avg_price": 140.0},
                },
                "fills": [],
            }
        ),
        encoding="utf-8",
    )
    # 真实 strategy_executors.py 落盘的 alpha_state.json：仅有 high_water_mark，无显式 stop_price/trailing_stop
    ast_p.write_text(
        json.dumps(
            {
                "positions": {
                    "NVDA": {"high_water_mark": 160.0, "entry_mode": "TREND_LEADER"},
                }
            }
        ),
        encoding="utf-8",
    )

    ov = _build_tradfi_overlays(
        "NVDA",
        paper_ledger_path=led_p,
        alpha_state_path=ast_p,
        runtime_config_path=cfg_p,
    )
    pos = ov["position"]
    assert pos is not None
    assert pos["entry"] == pytest.approx(140.0)
    # 160.0 * (1 - 0.08) = 147.20，不再永久为 0.0
    assert pos["stop"] == pytest.approx(147.2, abs=1e-4)
    assert pos["stop_label"] == "TRAIL"

    # 通过 fetch_market_klines 全路径离线验证（Yahoo mock，零外网）
    yahoo_payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [1764600000 + i * 900 for i in range(35)],
                    "indicators": {
                        "quote": [
                            {
                                "open": [150.0 + i * 0.1 for i in range(35)],
                                "high": [151.0 + i * 0.1 for i in range(35)],
                                "low": [149.5 + i * 0.1 for i in range(35)],
                                "close": [150.5 + i * 0.1 for i in range(35)],
                                "volume": [10000] * 35,
                            }
                        ]
                    },
                }
            ]
        }
    }

    class _NoBroker:
        def minute_bars(self, *args: Any, **kwargs: Any) -> list[Any]:
            raise RuntimeError("offline")

    bundle = fetch_market_klines(
        market="tradfi",
        symbol="NVDA",
        interval="15m",
        venue="schwab",
        limit=35,
        runtime_config_path=cfg_p,
        paper_ledger_path=led_p,
        alpha_state_path=ast_p,
        equity_client_override=_NoBroker(),
        yahoo_http_get=lambda url, timeout: json.dumps(yahoo_payload).encode("utf-8"),
        bypass_cache=True,
    )
    assert bundle["ok"] is True
    pos_b = bundle["overlays"]["position"]
    assert pos_b["entry"] == pytest.approx(140.0)
    assert pos_b["stop"] == pytest.approx(147.2, abs=1e-4)
    assert pos_b["stop_label"] == "TRAIL"
    assert pos_b["unrealized_pnl_usd"] > 0.0

    # 验证显式 stop_price 优先于 high_water_mark 推导
    ast_p.write_text(
        json.dumps({"positions": {"NVDA": {"stop_price": 135.5, "high_water_mark": 160.0}}}),
        encoding="utf-8",
    )
    ov_explicit = _build_tradfi_overlays(
        "NVDA",
        paper_ledger_path=led_p,
        alpha_state_path=ast_p,
        runtime_config_path=cfg_p,
    )
    assert ov_explicit["position"]["stop"] == pytest.approx(135.5)
    assert ov_explicit["position"]["stop_label"] == "SL"


def test_routes_research_os_preserves_zero_for_cta_and_correlation(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 /api/research/cta/run、/api/research/factor/correlation 等路由不再用 `or` 吞掉合法 0 / 0.0。"""
    from quant_system.dashboard import routes_research_os

    captured: dict[str, Any] = {}

    def _fake_cta(**kwargs: Any) -> dict[str, Any]:
        captured["cta"] = kwargs
        return {"ok": True}

    def _fake_corr(**kwargs: Any) -> dict[str, Any]:
        captured["corr"] = kwargs
        return {"ok": True}

    def _fake_maintain(**kwargs: Any) -> dict[str, Any]:
        captured["maintain"] = kwargs
        return {"ok": True}

    monkeypatch.setattr(routes_research_os, "run_pure_math_cta_service", _fake_cta)
    monkeypatch.setattr(routes_research_os, "run_factor_correlation_service", _fake_corr)
    monkeypatch.setattr(routes_research_os, "maintain_warehouse", _fake_maintain)

    class _FakeHandler:
        def _send_json(self, payload: dict[str, Any], status: int = 200) -> None:
            captured["status"] = status

    h = _FakeHandler()
    srv = object()

    routes_research_os.handle_research_os_post(
        h,
        srv,
        "/api/research/cta/run",
        {
            "market": "crypto",
            "interval": "1h",
            "w_carry": 0.0,
            "corr_cluster_threshold": 0.0,
            "no_trade_band": 0.0,
            "target_vol_ann": 0.0,
            "high_vol_scale": 0.0,
            "taker_fee_bps": 0.0,
            "slippage_bps": 0.0,
            "funding_annual_bps": 0.0,
            "max_dd_halt_pct": 0.0,
            "oos_ratio": 0.0,
        },
    )
    for k in (
        "w_carry",
        "corr_cluster_threshold",
        "no_trade_band",
        "target_vol_ann",
        "high_vol_scale",
        "taker_fee_bps",
        "slippage_bps",
        "funding_annual_bps",
        "max_dd_halt_pct",
        "oos_ratio",
    ):
        assert captured["cta"][k] == 0.0, f"{k} 被静默替换为默认值: {captured['cta'][k]}"

    routes_research_os.handle_research_os_post(
        h,
        srv,
        "/api/research/factor/correlation",
        {
            "market": "crypto",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "formulas": ["ret_1", "ret_4"],
            "redundancy_threshold": 0.0,
        },
    )
    assert captured["corr"]["redundancy_threshold"] == 0.0

    routes_research_os.handle_research_os_post(
        h,
        srv,
        "/api/research/warehouse/maintain",
        {"max_agg_age_days": 0},
    )
    assert captured["maintain"]["max_agg_age_days"] == 0


def test_research_os_js_deploy_payload_and_8_cs_factors_copy() -> None:
    """验证 research_os.js 一键部署影跑补传 w_carry 与 corr_cluster_threshold，且中英双语同步为 8 截面因子。"""
    js_path = Path(__file__).resolve().parents[2] / "quant_system" / "dashboard" / "research_os.js"
    text = js_path.read_text(encoding="utf-8")

    # 1) 提取 rosDeployChampionToShadow 函数体并核查补传字段
    m = re.search(
        r"window\.rosDeployChampionToShadow\s*=\s*async\s+function\s+rosDeployChampionToShadow\(\)\s*\{(?P<body>.*?)^\s*\};",
        text,
        flags=re.DOTALL | re.MULTILINE,
    )
    assert m is not None, "未找到 rosDeployChampionToShadow 定义"
    body = m.group("body")
    assert "w_carry:" in body and "rcp.w_carry != null" in body
    assert "corr_cluster_threshold:" in body and "rcp.corr_cluster_threshold != null" in body

    # 2) 验证右上角元数据文案与流水线阶段默认文案均已同步为 8 截面因子（中英双语一致，不再残留 6 因子旧文案）
    assert "17 维特征 · 8 截面因子" in text
    assert "17 Microstructure · 8 CS" in text
    assert "8 截面因子 80/20 盲测自动选强" in text
    assert "Rank 8 CS factors across 80/20 OOS split" in text
    assert "6 截面因子" not in text
    assert "6 因子 80/20" not in text
    assert "Rank 6 CS factors" not in text
