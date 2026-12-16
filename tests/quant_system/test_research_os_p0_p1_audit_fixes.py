"""Research OS 全链路 P0/P1 深度修复离线回归测试套件：
1. 平局中位秩与零方差守卫（cross_sectional._rank_1d / factor_lab._rankdata）；
2. Newey-West HAC 有效样本量与 t-stat（消除双重压缩）；
3. LLM 自动挖因子闭环（get_snapshot 替代不存在的 get_status）与定时空转去重；
4. 两阶段快速回测：禁止对已标准化公式 Double Z-score、加密真实方向敏感资金费率、P1-8 硬锁不变性；
5. DuckDB $TNX 10 倍量纲修正、tradfi 4h 真实盘中聚合与 maintain_warehouse 脏 4h 行自愈清理；
6. 仪表盘路由 0.0 数值保真（不被 `or` 吞掉）。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pytest

from quant_system.research_os.cross_sectional import _rank_1d, _spearman_1d, cs_zscore
from quant_system.research_os.data_warehouse import (
    _enrich_tradfi_macro_fields,
    _fetch_tradfi_deep_bars,
    maintain_warehouse,
    warehouse_connection,
)
from quant_system.research_os.factor_lab import (
    _rankdata,
    _spearman,
    _spearman_newey_west_hac,
    evaluate_factor_expression,
)
from quant_system.research_os.two_stage_sim import (
    _build_signal_z,
    _has_outer_standardizer,
    _run_stage_b_sim_core,
)


def test_midrank_and_zero_variance_guard_eliminate_phantom_alpha() -> None:
    """常数/全零数组必须严格返回 Spearman=0.0，带平局数组必须与标准中位秩一致。"""
    zeros = np.zeros(200, dtype=np.float64)
    trend = np.linspace(-1.0, 1.0, 200)

    assert _spearman(zeros, trend) == 0.0
    assert _spearman_1d(zeros, trend) == 0.0

    arr_ties = np.array([10.0, 20.0, 20.0, 30.0, 30.0, 30.0], dtype=np.float64)
    expected_midrank = np.array([1.0, 2.5, 2.5, 5.0, 5.0, 5.0], dtype=np.float64)
    assert np.allclose(_rankdata(arr_ties), expected_midrank, atol=1e-12)
    assert np.allclose(_rank_1d(arr_ties), expected_midrank, atol=1e-12)

    # cs_zscore 相对方差守卫：跨标的同步宏观字段极微小浮点差不得被放大为虚假二值信号
    tiny_drift = np.array([[0.000173000001, 0.000173000001, 0.000173000001, 0.000173000002]])
    z = cs_zscore(tiny_drift)
    assert np.allclose(z, 0.0, atol=1e-12)


def test_factor_lab_newey_west_hac_replaces_double_compression() -> None:
    """验证 Newey-West HAC 对平滑真实信号不再双重压扁 t-stat，同时对零方差因子返回 0。"""
    rng = np.random.default_rng(20261216)
    n = 1500
    # 构造高度平滑（AR(1) rho=0.90）且对未来收益具有真实微弱预测力（RankIC ~ 0.12）的因子
    f = np.zeros(n, dtype=np.float64)
    for i in range(1, n):
        f[i] = 0.90 * f[i - 1] + rng.normal(0.0, 0.435)
    r = 0.14 * f + rng.normal(0.0, 1.0, size=n)

    ric = _spearman(f, r)
    assert ric > 0.08
    neff, t_nw = _spearman_newey_west_hac(f, r, horizon=8)
    # 旧双重压缩公式 (1500/8)*((1-0.9)/(1+0.9)) ≈ 9.8 -> t ≈ 0.35；Newey-West HAC 应准确识别强显著
    assert t_nw > 2.0
    assert 10.0 < neff <= float(n)

    # 常数因子必须严格返回 t=0.0
    _neff_z, t_zero = _spearman_newey_west_hac(np.zeros(n), r, horizon=8)
    assert t_zero == 0.0


def test_factor_lab_zero_formula_never_produces_fake_rank_ic() -> None:
    """全零公式在 evaluate_factor_expression 中 RankIC 必须严格为 0.0、评级为 D/noise。"""
    rng = np.random.default_rng(7)
    base_ts = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    px = 100.0
    bars = []
    for i in range(260):
        o = px
        c = max(1.0, px * math.exp(float(rng.normal(0.0, 0.01))))
        bars.append(
            {
                "t": base_ts + i * 3600,
                "o": o,
                "h": max(o, c) * 1.005,
                "l": min(o, c) * 0.995,
                "c": c,
                "v": 1000.0,
                "qv": 1000.0 * c,
                "trades": 100,
                "tbv": 500.0,
                "tbqv": 500.0 * c,
                "oi": 0.0,
                "funding_rate": 0.0,
            }
        )
        px = c
    ev = evaluate_factor_expression(bars, "oi_change_z * 0.0", forward_horizon=8, rolling_window=48)
    assert ev["ok"] is True
    assert ev["metrics"]["rank_ic"] == 0.0
    assert ev["metrics"]["neff_t_stat"] == 0.0
    assert ev["lifecycle"]["decay_ratio"] == 0.5


def test_two_stage_sim_no_double_zscore_and_directional_crypto_funding() -> None:
    """验证外层已标准化公式不重复套 Z-score，且加密资金费率按真实持仓方向结算。"""
    assert _has_outer_standardizer("ts_zscore(ts_ema(orderflow_imbalance, 6), 20)") is True
    assert _has_outer_standardizer("-ts_zscore(vwap_dist, 24)") is True
    assert _has_outer_standardizer("clip(ts_ret(close, 12) / (rv_14 + 0.0005), -4.0, 4.0)") is True
    assert _has_outer_standardizer("ts_ret(close, 12)") is False

    # 验证直接透传已标准化序列不因 36-bar 滚动均值偏移而反转符号
    n = 120
    fields = {"ret_1": np.full(n, 2.0, dtype=np.float64)}
    z_clip = _build_signal_z("clip(ret_1, -4.0, 4.0)", fields, signal_direction=1)
    assert np.allclose(z_clip, 2.0)

    # 验证加密资金费率方向敏感：正资金费率下，空头（w=-1）收取正 Carry（cost_funding_acc < 0），多头支付正成本（> 0）
    opens = np.full(40, 100.0)
    closes = np.full(40, 100.0)
    highs = np.full(40, 100.1)
    lows = np.full(40, 99.9)
    vols = np.full(40, 100_000.0)
    rv = np.full(40, 0.005)
    pos_long = np.ones(40)
    pos_short = -np.ones(40)
    real_fr = np.full(40, 0.0005)  # +5 bps / 8h

    sim_long = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_long, ["range"] * 40,
        interval="1h", market="crypto",
        taker_fee_bps=0.0, maker_fee_bps=0.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=1.0, funding_annual_bps=900.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, liquidate_end=False, funding_rates=real_fr,
    )
    sim_short = _run_stage_b_sim_core(
        opens, highs, lows, closes, vols, rv, pos_short, ["range"] * 40,
        interval="1h", market="crypto",
        taker_fee_bps=0.0, maker_fee_bps=0.0, base_spread_bps=0.0, impact_coeff=0.0,
        queue_fill_prob=1.0, funding_annual_bps=900.0, target_vol_ann=10.0, high_vol_scale=1.0,
        max_dd_halt_pct=50.0, liquidate_end=False, funding_rates=real_fr,
    )
    assert sim_long["cost_funding_acc"] > 0.0
    assert sim_short["cost_funding_acc"] < 0.0
    assert float(np.sum(sim_short["ret_sim"])) > 0.0


def test_tradfi_tnx_scale_and_4h_intraday_aggregation_and_cleanup(tmp_path: Path) -> None:
    """验证 $TNX 除以 1000 还原真实年化利率、tradfi 4h 不再冒充日线、以及 maintain_warehouse 自动清脏行。"""
    t0 = 1770004800  # 4h (14400s) 整点对齐
    bars = [{"t": t0 + i * 86400, "qv": 1_000_000.0} for i in range(5)]
    vix_pts = [(t0 + 86400, 18.5)]
    tnx_pts = [(t0 + 86400, 43.5)]  # CBOE $TNX 43.5 代表 4.35% 年化
    _enrich_tradfi_macro_fields(bars, vix_pts, tnx_pts)

    # t0 早于首个宏观观测点，严格因果不前视回填
    assert "oi" not in bars[0] and "funding_rate" not in bars[0]
    # t0+86400 起 4.35% / 252 ≈ 0.000173（绝不是 0.001726）
    assert bars[1]["oi"] == pytest.approx(18.5)
    assert bars[1]["funding_rate"] == pytest.approx(0.0435 / 252.0, abs=1e-6)
    assert bars[1]["funding_rate"] < 0.0003

    # 验证 tradfi 4h 走 60m Yahoo 聚合分支而不是 1d 日线分支
    requested_urls: list[str] = []

    def _fake_http(url: str, timeout: float = 8.0) -> dict:
        requested_urls.append(url)
        ts_list = [t0 + i * 3600 for i in range(24)]
        return {
            "chart": {
                "result": [
                    {
                        "timestamp": ts_list,
                        "indicators": {
                            "quote": [
                                {
                                    "open": [100.0 + i * 0.1 for i in range(24)],
                                    "high": [101.0 + i * 0.1 for i in range(24)],
                                    "low": [99.0 + i * 0.1 for i in range(24)],
                                    "close": [100.5 + i * 0.1 for i in range(24)],
                                    "volume": [10000.0] * 24,
                                }
                            ]
                        },
                    }
                ]
            }
        }

    bars_4h, src_4h = _fetch_tradfi_deep_bars(
        "AAPL",
        interval="4h",
        vix_pts=[],
        tnx_pts=[],
        use_schwab_1m=False,
        http_get_json=_fake_http,
    )
    assert src_4h == "yahoo_1h_4h_bvc"
    assert len(bars_4h) == 6  # 24 根 1h 聚合成 6 根真实 4h
    assert any("interval=60m" in u for u in requested_urls)
    assert not any("interval=1d" in u for u in requested_urls)

    # 验证 maintain_warehouse 自动清除历史误落盘的 tradfi 4h *_1d_bvc 假行
    db_path = tmp_path / "wh_clean.duckdb"
    with warehouse_connection(db_path) as con:
        con.execute(
            """
            INSERT INTO rich_bars (market, symbol, interval, ts, o, h, l, c, v, source)
            VALUES
              ('tradfi', 'AAPL', '4h', 1770000000, 100, 101, 99, 100.5, 1000, 'schwab_1d_bvc'),
              ('tradfi', 'AAPL', '1d', 1770000000, 100, 101, 99, 100.5, 1000, 'schwab_1d_bvc'),
              ('tradfi', 'AAPL', '4h', 1770014400, 100, 101, 99, 100.5, 1000, 'schwab_30m_4h_bvc')
            """
        )
    res = maintain_warehouse(db_path=db_path)
    assert res["purged_mixed_source_bars"] == 1
    with warehouse_connection(db_path) as con:
        rem = con.execute("SELECT interval, source FROM rich_bars ORDER BY interval, source").fetchall()
    assert rem == [("1d", "schwab_1d_bvc"), ("4h", "schwab_30m_4h_bvc")]


def test_dispatcher_llm_mining_uses_get_snapshot_and_skips_idle_autopilot_trials(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 ai_central_dispatcher 不再报 get_status AttributeError，且定时空转不无限累加 cumulative_trials。"""
    from quant_system.research_os.ai_central_dispatcher import ResearchCentralDispatcher
    from quant_system.research_os import llm_analyst

    called = {"count": 0}

    def _fake_propose(**kwargs) -> dict:
        called["count"] += 1
        return {"ok": True, "mode": "rules", "blueprints": [], "rejected": 0}

    monkeypatch.setattr(llm_analyst, "propose_llm_factor_blueprints", _fake_propose)

    # 准备小型本地真实 DuckDB 避免进入 synthetic_data 分支
    db_path = tmp_path / "disp.duckdb"
    rng = np.random.default_rng(123)
    base_ts = int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "AVAXUSDT"]
    with warehouse_connection(db_path) as con:
        rows = []
        for idx, sym in enumerate(syms):
            px = 100.0 + idx * 20.0
            for i in range(180):
                o = px
                c = max(1.0, px * math.exp(float(rng.normal(0.0005, 0.01))))
                rows.append((
                    "crypto", sym, "1h", base_ts + i * 3600,
                    o, max(o, c) * 1.003, min(o, c) * 0.997, c,
                    5000.0, 5000.0 * c, 120, 2600.0, 2600.0 * c,
                    1_000_000.0, 1_000_000.0 * c, 0.0001, 1.05, "binance_fapi_rich",
                ))
                px = c
        con.executemany(
            """
            INSERT INTO rich_bars (
                market, symbol, interval, ts, o, h, l, c, v, qv,
                trades, tbv, tbqv, oi, oi_usd, funding_rate, taker_ls_ratio, source
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )

    disp = ResearchCentralDispatcher(
        base_dir=tmp_path / "ros",
        warehouse_path=db_path,
    )
    disp.update_config({"market_mode": "crypto", "interval": "1h", "auto_sync_if_stale": False, "use_llm_audit": True})

    r1 = disp.run_cycle_sync(market="crypto", interval="1h", use_llm=True, trigger="scheduled_autopilot")
    assert r1["ok"] is True
    warns1 = [w for w in (r1.get("stage_warnings") or []) if w.get("stage") == "llm_factor_mining"]
    assert warns1 == [], f"LLM mining should not raise AttributeError: {warns1}"
    assert called["count"] == 1
    trials_1 = int(r1["evolution"]["cumulative_trials"])
    assert trials_1 > 0

    # 同一数据快照再次触发 scheduled_autopilot 空转：cumulative_trials 不应无限累加
    r2 = disp.run_cycle_sync(market="crypto", interval="1h", use_llm=True, trigger="scheduled_autopilot")
    assert r2["ok"] is True
    assert int(r2["evolution"]["cumulative_trials"]) == trials_1


def test_routes_preserve_explicit_zero_params(monkeypatch: pytest.MonkeyPatch) -> None:
    """验证 /api/research/cross-sectional 与 /api/research/simulate 不再用 `or` 吞掉合法 0.0。"""
    from quant_system.dashboard import routes_research_os

    captured: dict = {}

    def _fake_cs(**kwargs):
        captured["cs"] = kwargs
        return {"ok": True}

    def _fake_sim(**kwargs):
        captured["sim"] = kwargs
        return {"ok": True}

    monkeypatch.setattr(routes_research_os, "run_cross_sectional_service", _fake_cs)
    monkeypatch.setattr(routes_research_os, "run_two_stage_simulation_service", _fake_sim)

    class _FakeHandler:
        def _send_json(self, payload, status=200):
            captured["last_status"] = status

    h = _FakeHandler()
    srv = object()
    routes_research_os.handle_research_os_post(
        h, srv, "/api/research/cross-sectional", {"market": "crypto", "interval": "1h", "fee_bps_one_way": 0.0}
    )
    assert captured["cs"]["fee_bps_one_way"] == 0.0

    routes_research_os.handle_research_os_post(
        h,
        srv,
        "/api/research/simulate",
        {
            "market": "crypto",
            "symbol": "BTCUSDT",
            "interval": "1h",
            "taker_fee_bps": 0.0,
            "maker_fee_bps": 0.0,
            "base_spread_bps": 0.0,
            "funding_annual_bps": 0.0,
            "exit_z": 0.0,
        },
    )
    assert captured["sim"]["taker_fee_bps"] == 0.0
    assert captured["sim"]["maker_fee_bps"] == 0.0
    assert captured["sim"]["base_spread_bps"] == 0.0
    assert captured["sim"]["funding_annual_bps"] == 0.0
    assert captured["sim"]["exit_z"] == 0.0
