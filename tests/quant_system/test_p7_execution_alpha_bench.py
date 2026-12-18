"""Phase VII (B 路线 · Execution Alpha) Lane 2 队列排位回放与 Perold 四维 IS 离线测试套件。"""

from __future__ import annotations

import ast
import copy
import json
import math
from pathlib import Path
from typing import Any

import pytest

from quant_system.research_os.data_warehouse import (
    upsert_rich_bars,
    upsert_tradfi_shadow_perp_snapshots,
)
from quant_system.research_os.execution_alpha_bench import (
    EXECUTION_ALGO_NAMES,
    WARMUP_BARS,
    run_execution_alpha_ab_benchmark,
    run_warehouse_execution_alpha_report,
)

_HEAVY_FORBIDDEN_KEYS: frozenset[str] = frozenset({
    "target_weights_history",
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "equity_curve",
    "pod_weights_history",
    "aligned_timestamps",
    "trades",
    "closed_trades",
})


def _make_oscillating_bars(
    n: int = 220,
    *,
    base_price: float = 50_000.0,
    qv_per_bar: float = 2_000_000.0,
    amp_rate: float = 0.0028,
    include_tbqv: bool = True,
    interval_sec: int = 900,
    start_ts: int = 1_760_000_000,
) -> list[dict[str, Any]]:
    """确定性构造带微观双向震荡与间歇订单流偏度的离线 K 线序列。"""
    bars: list[dict[str, Any]] = []
    px = base_price
    for i in range(n):
        # 均值回归震荡 + 温和周期波，模拟典型 15m 盘口流动性环境
        wave = math.sin(i * 0.55) * amp_rate + math.cos(i * 0.19) * (amp_rate * 0.45)
        revert = -0.25 * (px - base_price) / base_price
        ret = wave + revert
        o = px
        c = max(1.0, o * (1.0 + ret))
        wick = max(o, c) * (amp_rate * 0.85)
        h = max(o, c) + wick
        l = max(0.5, min(o, c) - wick)
        qv = qv_per_bar * (0.85 + 0.30 * abs(math.sin(i * 0.37)))
        v = qv / max(c, 1e-9)
        buy_share = max(0.15, min(0.85, 0.5 + 0.25 * math.sin(i * 0.61)))
        bar: dict[str, Any] = {
            "t": start_ts + i * interval_sec,
            "o": round(o, 6),
            "h": round(h, 6),
            "l": round(l, 6),
            "c": round(c, 6),
            "v": round(v, 6),
        }
        if include_tbqv:
            bar["qv"] = round(qv, 4)
            bar["tbqv"] = round(qv * buy_share, 4)
            bar["tbv"] = round(v * buy_share, 6)
            bar["n"] = 600 + (i % 150)
        bars.append(bar)
        px = c
    return bars


def _make_runaway_rally_bars(
    n: int = 40,
    *,
    warmup: int = 20,
    base_price: float = 100.0,
    step_rally_rate: float = 0.0085,
) -> list[dict[str, Any]]:
    """前 warmup 根平稳震荡，第 warmup 根起强劲单边跳涨且几乎不回踩开盘价（专测踏空机会成本）。"""
    bars = _make_oscillating_bars(
        warmup,
        base_price=base_price,
        qv_per_bar=1_500_000.0,
        amp_rate=0.0015,
    )
    px = bars[-1]["c"]
    last_ts = int(bars[-1]["t"])
    for j in range(n - warmup):
        o = px * (1.0 + 0.0012) if j > 0 else px
        c = o * (1.0 + step_rally_rate)
        # 最低价始终严格高于 o*(1 - 0.00001)，静态买单挂在 bid_0 根本无法触达
        l = o * 1.0001
        h = c * 1.0015
        qv = 2_000_000.0
        bars.append(
            {
                "t": last_ts + (j + 1) * 900,
                "o": round(o, 6),
                "h": round(h, 6),
                "l": round(l, 6),
                "c": round(c, 6),
                "v": round(qv / c, 6),
                "qv": qv,
                "tbqv": qv * 0.88,
                "tbv": (qv / c) * 0.88,
            }
        )
        px = c
    return bars


def _make_toxic_selloff_bars(
    n: int = 44,
    *,
    warmup: int = 20,
    base_price: float = 200.0,
) -> list[dict[str, Any]]:
    """预热期末段出现强卖方毒流失衡（高 VPIN + 负 OFI），随后窗口内持续下探砸盘。"""
    bars = _make_oscillating_bars(
        warmup - 5,
        base_price=base_price,
        qv_per_bar=1_200_000.0,
        amp_rate=0.0018,
    )
    px = bars[-1]["c"]
    last_ts = int(bars[-1]["t"])
    # 5 根预热毒流预警 bar（强主动卖流 92%）+ 后续窗口继续下砸
    for j in range(n - (warmup - 5)):
        o = px
        c = o * (1.0 - 0.0045)
        h = o * 1.0003
        l = c * 0.9985
        qv = 1_800_000.0
        bars.append(
            {
                "t": last_ts + (j + 1) * 900,
                "o": round(o, 6),
                "h": round(h, 6),
                "l": round(l, 6),
                "c": round(c, 6),
                "v": round(qv / c, 6),
                "qv": qv,
                "tbqv": qv * 0.08,  # 92% 主动卖方毒流
                "tbv": (qv / c) * 0.08,
            }
        )
        px = c
    return bars


def _assert_no_heavy_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            assert k not in _HEAVY_FORBIDDEN_KEYS, f"发现禁止透出的重型数组键: {k}"
            _assert_no_heavy_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_heavy_keys(item)


@pytest.mark.parametrize(
    ("market", "symbol", "expected_maker", "expected_taker", "expected_turnover"),
    [
        ("crypto", "BTCUSDT", 2.0, 5.0, 60.0),
        ("tradfi", "SPY", 0.2, 0.5, 12.0),
    ],
)
def test_perold_four_way_identity_all_algos_crypto_and_tradfi(
    market: str,
    symbol: str,
    expected_maker: float,
    expected_taker: float,
    expected_turnover: float,
) -> None:
    bars = _make_oscillating_bars(220, base_price=50_000.0 if market == "crypto" else 520.0)
    res = run_execution_alpha_ab_benchmark(
        bars,
        symbol=symbol,
        market=market,
        interval="15m",
        order_notional_usd=10_000.0,
        horizon_bars=6,
        urgency=0.5,
        n_episodes=30,
    )

    assert res["ok"] is True
    assert res["paper_only"] is True
    assert res["shadow_only"] is True
    assert res["live_unlock_allowed"] is False
    assert res["maker_fee_bps"] == pytest.approx(expected_maker)
    assert res["taker_fee_bps"] == pytest.approx(expected_taker)
    assert res["annual_turnover_one_way"] == pytest.approx(expected_turnover)
    assert tuple(res["algo_order"]) == EXECUTION_ALGO_NAMES
    assert res["n_episodes"] == 30

    naive_is = res["algorithms"]["NAIVE_TAKER"]["total_is_bps"]
    for algo in EXECUTION_ALGO_NAMES:
        row = res["algorithms"][algo]
        four_sum = (
            row["explicit_fee_bps"]
            + row["spread_and_impact_bps"]
            + row["adverse_selection_bps"]
            + row["opportunity_cost_bps"]
        )
        assert abs(four_sum - row["total_is_bps"]) < 1e-4
        assert row["identity_error_bps"] < 1e-4
        assert row["adverse_selection_bps"] >= 0.0
        assert 0.0 <= row["fill_rate"] <= 1.0 + 1e-9
        assert 0.0 <= row["maker_fill_ratio"] <= 1.0 + 1e-9
        assert 0.0 <= row["taker_fill_ratio"] <= 1.0 + 1e-9
        assert abs((row["fill_rate"] + row["unfilled_ratio"]) - 1.0) < 1e-3

        expected_saved = round(naive_is - row["total_is_bps"], 4)
        assert row["saved_vs_taker_bps"] == pytest.approx(expected_saved, abs=1e-4)
        expected_gain = round(expected_saved * expected_turnover / 100.0, 2)
        assert row["estimated_annual_alpha_gain_pct"] == pytest.approx(expected_gain, abs=1e-4)


def test_zero_lookahead_future_bar_mutation_has_zero_effect_on_prefix_episodes() -> None:
    bars_base = _make_oscillating_bars(180, base_price=3_000.0, qv_per_bar=1_500_000.0)
    cut_idx = 100

    bars_mutated = copy.deepcopy(bars_base)
    for i in range(cut_idx, len(bars_mutated)):
        bars_mutated[i]["o"] *= 4.5
        bars_mutated[i]["h"] *= 5.0
        bars_mutated[i]["l"] *= 3.8
        bars_mutated[i]["c"] *= 4.7
        bars_mutated[i]["qv"] *= 80.0
        bars_mutated[i]["tbqv"] = bars_mutated[i]["qv"] * 0.99

    res_base = run_execution_alpha_ab_benchmark(
        bars_base,
        symbol="ETHUSDT",
        market="crypto",
        order_notional_usd=8_000.0,
        horizon_bars=6,
        n_episodes=40,
    )
    res_mut = run_execution_alpha_ab_benchmark(
        bars_mutated,
        symbol="ETHUSDT",
        market="crypto",
        order_notional_usd=8_000.0,
        horizon_bars=6,
        n_episodes=40,
    )

    assert res_base["ok"] is True and res_mut["ok"] is True
    prefix_base = [ep for ep in res_base["episode_diagnostics"] if ep["end_idx"] < cut_idx]
    prefix_mut = [ep for ep in res_mut["episode_diagnostics"] if ep["end_idx"] < cut_idx]
    assert len(prefix_base) >= 10
    assert len(prefix_base) == len(prefix_mut)

    # 严格零未来函数：篡改未来 K 线对所有前置窗口影响严格为 0
    for ep_a, ep_b in zip(prefix_base, prefix_mut):
        assert ep_a["start_idx"] == ep_b["start_idx"]
        assert ep_a["end_idx"] == ep_b["end_idx"]
        assert ep_a["side"] == ep_b["side"]
        assert ep_a["arrival_price"] == ep_b["arrival_price"]
        assert ep_a["end_price"] == ep_b["end_price"]
        for algo in EXECUTION_ALGO_NAMES:
            assert ep_a["total_is_bps"][algo] == ep_b["total_is_bps"][algo]

    # 追加严格截断测试（无后续 K 线 vs 篡改后续 K 线，同样 0 影响）
    res_prefix_only = run_execution_alpha_ab_benchmark(
        bars_base[:cut_idx],
        symbol="ETHUSDT",
        market="crypto",
        order_notional_usd=8_000.0,
        horizon_bars=6,
        n_episodes=100,
    )
    res_full_all = run_execution_alpha_ab_benchmark(
        bars_mutated,
        symbol="ETHUSDT",
        market="crypto",
        order_notional_usd=8_000.0,
        horizon_bars=6,
        n_episodes=100,
    )
    n_pref = len(res_prefix_only["episode_diagnostics"])
    assert n_pref >= 10
    assert res_prefix_only["episode_diagnostics"] == res_full_all["episode_diagnostics"][:n_pref]


def test_adaptive_beats_naive_taker_on_oscillating_market() -> None:
    bars = _make_oscillating_bars(260, base_price=60_000.0, qv_per_bar=3_000_000.0)
    res = run_execution_alpha_ab_benchmark(
        bars,
        symbol="BTCUSDT",
        market="crypto",
        order_notional_usd=15_000.0,
        horizon_bars=6,
        urgency=0.5,
        n_episodes=36,
    )
    assert res["ok"] is True
    naive = res["algorithms"]["NAIVE_TAKER"]
    adaptive = res["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]

    assert adaptive["total_is_bps"] < naive["total_is_bps"]
    assert res["adaptive_vs_taker_saved_bps"] > 2.5
    assert res["estimated_annual_alpha_gain_pct"] > 1.5
    assert adaptive["maker_fill_ratio"] >= 0.75
    assert adaptive["fill_rate"] >= 0.95


def test_adaptive_avoids_static_post_only_unilateral_runaway_bleeding() -> None:
    bars = _make_runaway_rally_bars(40, warmup=WARMUP_BARS, base_price=100.0, step_rally_rate=0.0085)
    # episode 0 为 BUY，直接检验单边急涨下的踏空失血与动态追单收敛
    res = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SOLUSDT",
        market="crypto",
        order_notional_usd=10_000.0,
        horizon_bars=6,
        urgency=0.88,
        n_episodes=1,
    )
    assert res["ok"] is True
    static = res["algorithms"]["STATIC_POST_ONLY"]
    adaptive = res["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]

    # STATIC_POST_ONLY 严禁忽略未成交尾单，必须如实记入巨额踏空机会成本
    assert static["unfilled_ratio"] > 0.8
    assert static["opportunity_cost_bps"] > 100.0

    # ADAPTIVE_AS_OFI_MAKER 触发动态收敛收口，避免单边踏空失血
    assert adaptive["unfilled_ratio"] <= 0.05
    assert adaptive["opportunity_cost_bps"] < 5.0
    assert adaptive["total_is_bps"] < static["total_is_bps"] - 50.0


def test_toxic_flow_triggers_defensive_step_back() -> None:
    bars = _make_toxic_selloff_bars(44, warmup=WARMUP_BARS, base_price=200.0)
    res = run_execution_alpha_ab_benchmark(
        bars,
        symbol="AVAXUSDT",
        market="crypto",
        order_notional_usd=10_000.0,
        horizon_bars=6,
        urgency=0.4,
        n_episodes=1,
    )
    assert res["ok"] is True
    adaptive = res["algorithms"]["ADAPTIVE_AS_OFI_MAKER"]
    naive = res["algorithms"]["NAIVE_TAKER"]

    assert adaptive["action_counts"].get("STEP_BACK_DEFENSIVE", 0) >= 1
    assert adaptive["total_is_bps"] < naive["total_is_bps"]
    # 真实因果 markout 逆向选择（已移除 0.055 放水打折）：砸盘毒流下逆向选择显著为正
    assert adaptive["adverse_selection_bps"] > 5.0
    assert abs(
        (
            adaptive["explicit_fee_bps"]
            + adaptive["spread_and_impact_bps"]
            + adaptive["adverse_selection_bps"]
            + adaptive["opportunity_cost_bps"]
        )
        - adaptive["total_is_bps"]
    ) < 1e-4


def test_larger_order_notional_increases_impact_savings_vs_naive_taker() -> None:
    # 设定中等流动性池 (med_qv ~ $400k)，清晰检验大单平方根冲击放大与拆片省费递增
    bars = _make_oscillating_bars(240, base_price=150.0, qv_per_bar=400_000.0, amp_rate=0.0032)
    r_small = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SOLUSDT",
        market="crypto",
        order_notional_usd=2_000.0,
        horizon_bars=6,
        urgency=0.5,
        n_episodes=30,
    )
    r_mid = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SOLUSDT",
        market="crypto",
        order_notional_usd=35_000.0,
        horizon_bars=6,
        urgency=0.5,
        n_episodes=30,
    )
    r_large = run_execution_alpha_ab_benchmark(
        bars,
        symbol="SOLUSDT",
        market="crypto",
        order_notional_usd=140_000.0,
        horizon_bars=6,
        urgency=0.5,
        n_episodes=30,
    )

    naive_imp_small = r_small["algorithms"]["NAIVE_TAKER"]["spread_and_impact_bps"]
    naive_imp_mid = r_mid["algorithms"]["NAIVE_TAKER"]["spread_and_impact_bps"]
    naive_imp_large = r_large["algorithms"]["NAIVE_TAKER"]["spread_and_impact_bps"]
    assert naive_imp_small < naive_imp_mid < naive_imp_large

    # 随订单规模放大，ADAPTIVE 与 TWAP 相对 NAIVE_TAKER 的节省 bps 均显著增大
    assert r_large["adaptive_vs_taker_saved_bps"] > r_small["adaptive_vs_taker_saved_bps"] + 1.0
    assert (
        r_large["algorithms"]["UNIFORM_TWAP"]["saved_vs_taker_bps"]
        > r_small["algorithms"]["UNIFORM_TWAP"]["saved_vs_taker_bps"] + 1.0
    )


def test_missing_tbqv_fallback_and_l2_context_integration() -> None:
    bars = _make_oscillating_bars(120, base_price=180.0, include_tbqv=False)
    l2_ctx = {
        "spread_bps": 4.2,
        "bid_depth_usd": 85_000.0,
        "ask_depth_usd": 90_000.0,
        "l2_ofi_top20": 0.12,
    }
    res = run_execution_alpha_ab_benchmark(
        bars,
        symbol="NVDA",
        market="tradfi",
        interval="15m",
        order_notional_usd=8_000.0,
        l2_context=l2_ctx,
        n_episodes=15,
    )
    assert res["ok"] is True
    assert res["l2_context_used"] is True
    for algo in EXECUTION_ALGO_NAMES:
        row = res["algorithms"][algo]
        four_sum = (
            row["explicit_fee_bps"]
            + row["spread_and_impact_bps"]
            + row["adverse_selection_bps"]
            + row["opportunity_cost_bps"]
        )
        assert abs(four_sum - row["total_is_bps"]) < 1e-4


def test_insufficient_bars_graceful_degradation() -> None:
    res_empty = run_execution_alpha_ab_benchmark([], symbol="BTCUSDT", market="crypto")
    assert res_empty["ok"] is False
    assert res_empty["reason"] == "insufficient_bars"
    assert res_empty["paper_only"] is True
    assert res_empty["shadow_only"] is True
    assert res_empty["live_unlock_allowed"] is False

    short_bars = _make_oscillating_bars(WARMUP_BARS + 3)
    res_short = run_execution_alpha_ab_benchmark(short_bars, horizon_bars=6)
    assert res_short["ok"] is False
    assert res_short["required_min_bars"] == WARMUP_BARS + 6


def test_warehouse_execution_alpha_report_offline_duckdb_and_persist(tmp_path: Path) -> None:
    db_file = tmp_path / "offline_warehouse.duckdb"
    persist_file = tmp_path / "execution_alpha_report.json"

    # 1) BTCUSDT 写入 15m；ETHUSDT 仅写入 1h（验证 15m -> 1h 自动回退！）
    upsert_rich_bars(
        "crypto",
        "BTCUSDT",
        "15m",
        _make_oscillating_bars(160, base_price=65_000.0, qv_per_bar=4_000_000.0),
        db_path=db_file,
    )
    upsert_rich_bars(
        "crypto",
        "ETHUSDT",
        "1h",
        _make_oscillating_bars(160, base_price=3_200.0, qv_per_bar=5_000_000.0, interval_sec=3600),
        db_path=db_file,
    )
    # 2) 美股 SPY / NVDA 写入 15m + shadow perp L2 快照
    upsert_rich_bars(
        "tradfi",
        "SPY",
        "15m",
        _make_oscillating_bars(160, base_price=550.0, qv_per_bar=15_000_000.0),
        db_path=db_file,
    )
    upsert_rich_bars(
        "tradfi",
        "NVDA",
        "15m",
        _make_oscillating_bars(160, base_price=135.0, qv_per_bar=8_000_000.0),
        db_path=db_file,
    )
    upsert_tradfi_shadow_perp_snapshots(
        [
            {
                "captured_utc": "2026-12-17T10:00:00Z",
                "as_of_date": "2026-12-17",
                "us_symbol": "SPY",
                "perp_symbol": "SPY-PERP",
                "venue": "hyperliquid",
                "session_phase": "RTH",
                "mark_price": 550.0,
                "spread_bps": 1.2,
                "bid_depth_usd": 220_000.0,
                "ask_depth_usd": 210_000.0,
                "l2_ofi_top20": 0.05,
            },
            {
                "captured_utc": "2026-12-17T10:00:00Z",
                "as_of_date": "2026-12-17",
                "us_symbol": "NVDA",
                "perp_symbol": "NVDA-PERP",
                "venue": "hyperliquid",
                "session_phase": "RTH",
                "mark_price": 135.0,
                "spread_bps": 2.1,
                "bid_depth_usd": 180_000.0,
                "ask_depth_usd": 175_000.0,
                "l2_ofi_top20": -0.04,
            },
        ],
        db_path=db_file,
    )

    report = run_warehouse_execution_alpha_report(
        db_path=db_file,
        crypto_symbols=("BTCUSDT", "ETHUSDT"),
        tradfi_symbols=("SPY", "NVDA"),
        order_notional_usd=10_000.0,
        horizon_bars=6,
        urgency=0.5,
        persist_path=persist_file,
        persist=True,
    )

    assert report["ok"] is True
    assert report["paper_only"] is True
    assert report["shadow_only"] is True
    assert report["live_unlock_allowed"] is False
    assert report["shadow_l2_symbols"] == ["NVDA", "SPY"]
    assert report["summary"]["crypto"]["n_symbols"] == 2
    assert report["summary"]["tradfi"]["n_symbols"] == 2
    assert report["summary"]["overall"]["n_symbols"] == 4

    by_sym = {row["symbol"]: row for row in report["per_symbol"]}
    assert by_sym["BTCUSDT"]["interval"] == "15m"
    assert by_sym["ETHUSDT"]["interval"] == "1h"
    assert by_sym["SPY"]["l2_context_used"] is True
    assert by_sym["NVDA"]["l2_context_used"] is True
    assert "episode_diagnostics" not in by_sym["BTCUSDT"]

    # 三域全算法 Perold 四维精准恒等校验
    for domain_key in ("crypto", "tradfi", "overall"):
        dom = report["summary"][domain_key]
        for algo in EXECUTION_ALGO_NAMES:
            row = dom["algorithms"][algo]
            four_sum = (
                row["explicit_fee_bps"]
                + row["spread_and_impact_bps"]
                + row["adverse_selection_bps"]
                + row["opportunity_cost_bps"]
            )
            assert abs(four_sum - row["total_is_bps"]) < 1e-4

    # 绝不含重型数组键
    _assert_no_heavy_keys(report)

    # 原子落盘校验
    assert persist_file.is_file()
    persisted = json.loads(persist_file.read_text(encoding="utf-8"))
    assert persisted["ok"] is True
    assert persisted["paper_only"] is True
    assert persisted["shadow_only"] is True
    assert persisted["live_unlock_allowed"] is False
    assert persisted["summary"]["overall"]["n_symbols"] == 4


def test_warehouse_report_missing_db_graceful(tmp_path: Path) -> None:
    missing_db = tmp_path / "does_not_exist.duckdb"
    rep = run_warehouse_execution_alpha_report(db_path=missing_db, persist=False)
    assert rep["ok"] is False
    assert rep["reason"] == "warehouse_not_found"
    assert rep["paper_only"] is True
    assert rep["shadow_only"] is True
    assert rep["live_unlock_allowed"] is False


def test_lazy_import_architecture_contract_no_module_level_prism_core() -> None:
    src_path = Path(__file__).resolve().parents[2] / "quant_system" / "research_os" / "execution_alpha_bench.py"
    tree = ast.parse(src_path.read_text(encoding="utf-8"), filename=str(src_path))
    top_imports: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            top_imports.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            top_imports.append(node.module)

    assert not any("prism_core" in mod for mod in top_imports)
    assert not any("dashboard" in mod for mod in top_imports)
