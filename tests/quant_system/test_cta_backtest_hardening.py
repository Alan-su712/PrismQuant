"""快速回测（Stage A / CTA）收尾回归：校准夏普、DSR 观测数、因果 HMM、OOS 样本量闸门与 CLI runner。

背景：快速回测系统（`two_stage_sim.py` + `cta_engine.py` + `backtest/runner.py`）的
“日频校准夏普 / 因果 HMM / CTA CLI” 改动此前只落盘、未验证。本文件把关键不变量固定下来：

1. 15m bar 收益不得直接年化到 ±15 顶格，必须按 UTC 自然日重采样并做短样本收缩；
2. DSR 的独立观测数必须随样本天数增长（旧实现 *4 会系统性高估置信度）；
3. 因果 HMM 的参数只由 `train_end` 之前的数据决定，未来 bar 不得改变历史 regime；
4. OOS 闸门必须先通过样本量关（<20 天只允许观察，禁止实盘）；
5. `run_cta_backtest` 的组装/落盘/失败路径稳定；
6. 实时行情回退有硬截止，半死代理/网络黑洞不得把研究 HTTP 端点挂死。
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path

import numpy as np
import pytest

from quant_system.backtest import runner as bt_runner
from quant_system.research_os import service as research_service
from quant_system.research_os.cta_engine import run_pure_math_cta_pipeline
from quant_system.research_os.hmm_regime import fit_hmm_regimes
from quant_system.research_os.service import generate_deterministic_benchmark_candles
from quant_system.research_os.two_stage_sim import _deflated_sharpe_ratio, compute_calibrated_sharpe


def _daily_profile_returns(n_days: int, bars_per_day: int = 96) -> tuple[np.ndarray, np.ndarray]:
    """构造“日收益有真实波动、bar 级均匀摊开”的收益序列与 15m UTC 时间戳。"""
    day_rets = np.array([0.0005 + 0.004 * math.sin(2.0 * math.pi * i / 7.0) for i in range(n_days)])
    bar_rets = np.repeat(day_rets / bars_per_day, bars_per_day)
    day_start = (1_600_000_000 // 86400) * 86400
    ts = day_start + np.arange(n_days * bars_per_day, dtype=np.int64) * 900
    return bar_rets, ts


def test_calibrated_sharpe_resamples_by_day_and_damps_short_windows() -> None:
    bar_rets, ts = _daily_profile_returns(60)
    cal, raw, days, warn = compute_calibrated_sharpe(bar_rets, "15m", market="crypto", timestamps=ts)
    assert days == pytest.approx(60.0, abs=0.2)
    assert warn is False
    # 旧口径（15m bar 直接乘 sqrt(35040)）会顶到 ±15；校准后必须落在可解释区间且不顶格。
    assert raw == pytest.approx(15.0, abs=1e-6)
    assert abs(cal) < 8.0

    short_rets, short_ts = _daily_profile_returns(5)
    cal_short, raw_short, days_short, warn_short = compute_calibrated_sharpe(
        short_rets, "15m", market="crypto", timestamps=short_ts
    )
    assert days_short == pytest.approx(5.0, abs=0.2)
    assert warn_short is True
    assert raw_short == pytest.approx(15.0, abs=1e-6)
    assert abs(cal_short) <= 8.0


def test_calibrated_sharpe_falls_back_to_block_aggregation_without_timestamps() -> None:
    day_rets = np.array([0.002 + 0.004 * math.sin(2.0 * math.pi * i / 7.0) for i in range(10)])
    bar_rets = np.repeat(day_rets / 24.0, 24)  # 1h bar，24 根/天
    cal, raw, days, warn = compute_calibrated_sharpe(bar_rets, "1h", market="crypto")
    assert days == pytest.approx(10.0, abs=0.2)
    assert warn is True
    assert -8.0 <= cal <= 8.0
    assert raw == pytest.approx(15.0, abs=1e-6)


def test_deflated_sharpe_penalizes_trials_and_rewards_more_observations() -> None:
    sharpe = 1.2
    few = _deflated_sharpe_ratio(sharpe, 200, n_trials=1)
    many = _deflated_sharpe_ratio(sharpe, 200, n_trials=60)
    assert 0.0 <= few <= 1.0
    assert 0.0 <= many <= 1.0
    assert few >= many
    assert _deflated_sharpe_ratio(sharpe, 200, n_trials=12) >= _deflated_sharpe_ratio(
        sharpe, 20, n_trials=12
    )
    assert _deflated_sharpe_ratio(sharpe, 10, n_trials=12) == 0.0


def test_causal_hmm_does_not_look_at_future_bars() -> None:
    candles = generate_deterministic_benchmark_candles("BTCUSDT", "15m", 240)
    train_end = 160
    base = fit_hmm_regimes(candles, interval="15m", train_end=train_end, causal_only=True)
    assert base.get("ok"), base
    assert base.get("causal_mode") is True
    assert int(base.get("train_end_idx") or 0) == train_end
    assert len(base["regimes"]) == len(candles)

    perturbed = [dict(c) for c in candles]
    for row in perturbed[train_end:]:
        for key in ("o", "h", "l", "c"):
            row[key] = float(row[key]) * 3.0
        row["v"] = float(row["v"]) * 20.0
    again = fit_hmm_regimes(perturbed, interval="15m", train_end=train_end, causal_only=True)
    assert again.get("ok"), again

    # 参数与历史 regime 只能由 train_end 之前的数据决定。
    assert again["regimes"][:train_end] == base["regimes"][:train_end]
    for left, right in zip(base["posteriors"][:train_end], again["posteriors"][:train_end]):
        for regime_key in left:
            assert left[regime_key] == pytest.approx(right[regime_key], abs=1e-9)


def test_cta_pipeline_blocks_oos_gate_when_sample_is_too_short() -> None:
    symbols = ("BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT")
    panel = {sym: generate_deterministic_benchmark_candles(sym, "15m", 240) for sym in symbols}
    res = run_pure_math_cta_pipeline(panel, market="crypto", interval="15m", top_k=3, enable_alphax_tactical=False)
    assert res.get("ok"), res.get("error")
    audit = res["oos_audit"]
    assert audit["passed_oos_gate"] is False
    assert audit["oos_sample_sufficient"] is False
    assert audit["min_required_oos_days"] == pytest.approx(20.0)
    assert audit["oos_sample_days"] < 20.0
    verdict = str(audit.get("verdict_cn") or "")
    assert "样本外样本不足" in verdict
    assert "禁止实盘" in verdict

    # 样本外不足 4×16 根时，Walk-Forward 退回全样本回放且显式标注，不得宣称通过。
    wf = res["walk_forward"]
    assert wf["sample_region"] == "full_range_fallback"
    assert wf["wf_passed"] is False
    assert "非严格 Walk-Forward" in str(wf.get("note_cn") or "")


def test_run_cta_backtest_assembles_summary_and_persists(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    canned = {
        "ok": True,
        "engine_version": "pure_math_cta_alphax_v2",
        "causal_hmm": True,
        "full_cov_vol_targeting": True,
        "alphax_tactical_enabled": True,
        "alphax_stops_triggered": 3,
        "max_gross_leverage": 1.8,
        "market": "crypto",
        "interval": "15m",
        "universe_size": 5,
        "total_bars": 240,
        "stage_b_in_sample_80": {"sharpe": 1.0},
        "stage_b_oos_20": {"sharpe": 0.4},
        "walk_forward": {"wf_passed": False, "sample_region": "oos_20"},
        "oos_audit": {"passed_oos_gate": False},
        "three_tier_bridge": {"dd_reduction_by_bridge_pct": 12.5, "turnover_reduction_by_bridge_pct": 3.5},
        "cost_breakdown": {"fees_bps": 5.0},
        "data_meta": {"source": "duckdb:test"},
    }
    calls: dict[str, object] = {}

    def fake_service(**kwargs: object) -> dict[str, object]:
        calls.update(kwargs)
        return dict(canned)

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", fake_service)
    target = tmp_path / "cta_result.json"
    out = bt_runner.run_cta_backtest(market="crypto", interval="15m", limit=120, output_path=target)

    assert calls["limit"] == 200  # CLI 下限保护：过小窗口不得直接跑
    assert out["status"] == "completed"
    assert out["mode"] == "cta"
    assert out["data_source"] == "duckdb:test"
    assert out["three_tier_summary"]["dd_reduction_by_bridge_pct"] == 12.5
    saved = json.loads(target.read_text(encoding="utf-8"))
    assert saved["status"] == "completed"
    assert saved["engine_version"] == "pure_math_cta_alphax_v2"

    def failing_service(**kwargs: object) -> dict[str, object]:
        return {"ok": False, "error": "boom"}

    monkeypatch.setattr("quant_system.research_os.service.run_pure_math_cta_service", failing_service)
    failed = bt_runner.run_cta_backtest(output_path=target)
    assert failed["status"] == "failed"
    assert failed["error"] == "boom"
    assert json.loads(target.read_text(encoding="utf-8"))["status"] == "failed"


def test_research_network_fallback_has_hard_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRISMQUANT_RESEARCH_NET_DEADLINE_S", "1.0")
    monkeypatch.setattr(
        research_service,
        "fetch_market_klines",
        lambda **kwargs: (time.sleep(4.0), {"ok": False, "candles": []})[1],
    )
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        research_service._fetch_market_klines_bounded(market="crypto", symbol="BTCUSDT")
    assert time.monotonic() - started < 3.0


def test_resolve_research_candles_degrades_to_offline_when_network_stalls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PRISMQUANT_RESEARCH_NET_DEADLINE_S", "1.0")
    monkeypatch.setattr(
        research_service,
        "fetch_market_klines",
        lambda **kwargs: (time.sleep(4.0), {"ok": False, "candles": []})[1],
    )
    runtime_cfg = tmp_path / "runtime.json"
    runtime_cfg.write_text("{}", encoding="utf-8")
    bars, meta = research_service.resolve_research_candles(
        market="crypto",
        symbol="BTCUSDT",
        interval="15m",
        limit=300,
        runtime_config_path=runtime_cfg,
        warehouse_path=tmp_path / "missing_warehouse.duckdb",
    )
    assert meta["source"] == "offline_deterministic_benchmark"
    assert meta["is_synthetic_fallback"] is True
    assert len(bars) >= 120
