"""Phase VI (A 路线) Lane 1 单元测试：Delta-Neutral 期现资金费率收租引擎与跨所费率扫描器。

100% 离线确定性测试，重点覆盖：
1. 零未来函数（未来价格与资金费率极端篡改 -> 截点前权重与净收益 max abs diff == 0.0）；
2. 1.5x 资本占用与 max_open_pairs 硬约束（总名义 <= 1/capital_multiplier、总资本 <= 1.0）；
3. 2x 摩擦压测严格单调性（48 bps 双边成本同路径收益严格低于 24 bps）；
4. 负费率连续 neg_exit_streak 自动退场与单期毛刺容忍；
5. Delta-Neutral 方向解耦（价格暴跌期净 Beta ≈ 0）与 nav <= 0.01 破产即停防线；
6. 四重防过拟合审计结构同构（80/20 OOS + Pure-OOS DSR + 9 邻域 CSCV/PBO + 2x 压测）；
7. 跨交易所资金费率扫描器：现永榜、跨所永续-永续费率差榜排序精确性、单所容灾与 shadow_only=True。
"""

from __future__ import annotations

import copy
import math
from typing import Any

import numpy as np
import pytest

from quant_system.prism_core.alpha_x.cross_venue_funding_arb import (
    scan_cross_venue_funding_opportunities,
)
from quant_system.research_os.delta_neutral_carry_engine import (
    STRATEGY_FAMILY_NAME,
    STRATEGY_PRESET_NAME,
    run_delta_neutral_carry_backtest,
)


def _make_crypto_panel(
    *,
    n_bars: int = 240,
    symbols: list[str] | None = None,
    seed: int = 42,
    base_fr_map: dict[str, float] | None = None,
    price_drift: float = 0.0,
    price_vol: float = 0.02,
    late_listing_map: dict[str, int] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """构造 100% 离线确定性加密永续 4h 面板。"""
    rng = np.random.default_rng(seed)
    syms = symbols or [
        "BTCUSDT",
        "ETHUSDT",
        "SOLUSDT",
        "BNBUSDT",
        "XRPUSDT",
        "ADAUSDT",
        "DOGEUSDT",
        "LINKUSDT",
    ]
    start_ts = 1_704_067_200  # 2024-01-01T00:00:00Z
    step_sec = 14_400  # 4h
    late_map = late_listing_map or {}
    panel: dict[str, list[dict[str, Any]]] = {}

    for idx, sym in enumerate(syms):
        start_idx = int(late_map.get(sym, 0))
        px = 100.0 * (1.0 + 0.15 * idx)
        base_fr = (
            float(base_fr_map[sym])
            if base_fr_map and sym in base_fr_map
            else (0.00028 + 0.00004 * (idx % 4))
        )
        bars: list[dict[str, Any]] = []
        for t in range(start_idx, n_bars):
            r = float(price_drift + rng.normal(0.0, price_vol))
            px = max(1.0, px * math.exp(r))
            fr_noise = float(rng.normal(0.0, 0.00003))
            fr = base_fr + fr_noise
            bars.append(
                {
                    "t": start_ts + t * step_sec,
                    "o": px,
                    "h": px * 1.01,
                    "l": px * 0.99,
                    "c": px,
                    "v": 1_000_000.0,
                    "funding_rate": fr,
                }
            )
        panel[sym] = bars
    return panel


class _MockPerpAdapter:
    def __init__(self, payload: Any = None, *, error: Exception | None = None) -> None:
        self._payload = payload
        self._error = error

    def premium_index(self, symbol: str | None = None) -> Any:
        del symbol
        if self._error is not None:
            raise self._error
        return self._payload


def test_delta_neutral_carry_backtest_schema_and_four_audits() -> None:
    panel = _make_crypto_panel(n_bars=240, seed=101)
    res = run_delta_neutral_carry_backtest(
        panel,
        interval="4h",
        oos_ratio=0.20,
        n_trials_audit=14,
    )

    assert res["ok"] is True
    assert res["strategy_preset"] == STRATEGY_PRESET_NAME == "delta_neutral_funding_carry"
    assert res["strategy_family"] == STRATEGY_FAMILY_NAME == "DELTA_NEUTRAL_CARRY"
    assert res["market"] == "crypto_broad"
    assert res["db_market"] == "crypto"
    assert res["interval"] == "4h"
    assert res["universe_size"] == 8
    assert res["aligned_bars"] == 240
    assert res["oos_split_idx"] == 192
    assert res["oos_bars"] == 48
    assert len(res["symbols"]) == 8
    assert len(res["net_returns_series"]) == 240
    assert len(res["timestamps_series"]) == 240
    assert isinstance(res["target_weights_history"], np.ndarray)
    assert res["target_weights_history"].shape == (240, 8)

    summary = res["summary"]
    for key in (
        "is_sharpe",
        "is_net_return_pct",
        "is_cagr_pct",
        "is_max_dd_pct",
        "is_calmar",
        "is_annual_turnover",
        "oos_sharpe",
        "oos_net_return_pct",
        "oos_cagr_pct",
        "oos_max_dd_pct",
        "oos_calmar",
        "oos_annual_turnover",
        "full_sharpe",
        "full_net_return_pct",
        "full_cagr_pct",
        "full_max_dd_pct",
        "full_calmar",
        "full_annual_turnover",
        "bankrupt",
    ):
        assert key in summary, f"missing summary key: {key}"

    assert summary["bankrupt"] is False
    assert summary["full_net_return_pct"] > 0.0
    assert summary["oos_net_return_pct"] > 0.0

    # Pure-OOS DSR 审计
    dsr = res["dsr"]
    assert dsr["n_obs"] == 48
    assert dsr["n_trials"] == 14
    assert 0.0 <= dsr["dsr_prob"] <= 1.0

    # 9 邻域 CSCV / PBO 审计
    cscv = res["cscv_pbo"]
    assert cscv["ok"] is True
    assert cscv["n_variants"] == 9
    assert cscv["purge_bars"] >= 5
    assert cscv["embargo_bars"] >= 5
    assert 0.0 <= cscv["pbo"] <= 1.0

    # 2x 摩擦压测（48 bps 双边成本）
    s2 = res["stress_2x"]
    assert s2["slippage_mult"] == pytest.approx(2.0)
    assert s2["effective_roundtrip_cost_bps"] == pytest.approx(48.0)
    assert s2["bankrupt"] is False
    assert s2["passed"] is True


def test_delta_neutral_carry_zero_lookahead_future_tampering() -> None:
    panel = _make_crypto_panel(
        n_bars=220,
        seed=7,
        late_listing_map={"LINKUSDT": 60},
    )
    cut = 130

    tampered = copy.deepcopy(panel)
    for sym, bars in tampered.items():
        for bar in bars:
            # 截点及之后极端篡改价格和资金费率
            if bar["t"] >= panel["BTCUSDT"][cut]["t"]:
                bar["c"] = bar["c"] * (0.15 if sym.startswith("B") else 5.5)
                bar["funding_rate"] = -0.05 if sym.startswith(("B", "E")) else 0.08

    res_base = run_delta_neutral_carry_backtest(
        panel,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_tampered = run_delta_neutral_carry_backtest(
        tampered,
        run_pbo_audit=False,
        run_stress_2x=False,
    )

    assert res_base["ok"] is True
    assert res_tampered["ok"] is True

    w_base = res_base["target_weights_history"][:cut]
    w_tamp = res_tampered["target_weights_history"][:cut]
    r_base = np.asarray(res_base["net_returns_series"][:cut], dtype=np.float64)
    r_tamp = np.asarray(res_tampered["net_returns_series"][:cut], dtype=np.float64)

    assert float(np.max(np.abs(w_base - w_tamp))) == 0.0
    assert float(np.max(np.abs(r_base - r_tamp))) == 0.0

    # 晚上市标的在上市前严格 0 权重（零 bfill 泄漏）
    link_idx = res_base["symbols"].index("LINKUSDT")
    assert float(np.max(np.abs(res_base["target_weights_history"][:60, link_idx]))) == 0.0


def test_delta_neutral_carry_capital_multiplier_hard_cap() -> None:
    syms = [f"COIN{i}USDT" for i in range(10)]
    base_fr = {s: 0.0006 + i * 0.00005 for i, s in enumerate(syms)}
    panel = _make_crypto_panel(n_bars=160, symbols=syms, base_fr_map=base_fr, seed=19)

    for cap_mult, max_pairs in ((1.5, 6), (2.0, 4)):
        res = run_delta_neutral_carry_backtest(
            panel,
            max_open_pairs=max_pairs,
            capital_multiplier=cap_mult,
            run_pbo_audit=False,
            run_stress_2x=False,
        )
        assert res["ok"] is True
        w = res["target_weights_history"]

        # 所有名义权重严格非负
        assert float(np.min(w)) >= 0.0
        # 任意时刻持仓对数 <= max_open_pairs
        open_counts = np.sum(w > 1e-12, axis=1)
        assert int(np.max(open_counts)) == max_pairs
        # 任意时刻总名义敞口 <= 1 / capital_multiplier
        notional_sum = np.sum(w, axis=1)
        assert float(np.max(notional_sum)) <= (1.0 / cap_mult) + 1e-12
        # 任意时刻总资本占用 <= 1.0
        cap_util = notional_sum * cap_mult
        assert float(np.max(cap_util)) <= 1.0 + 1e-12
        # 单对权重不超过 (1 / max_open_pairs) / capital_multiplier
        assert float(np.max(w)) <= (1.0 / (max_pairs * cap_mult)) + 1e-12


def test_delta_neutral_carry_stress_2x_monotonicity() -> None:
    # 制造周期性费率切换以产生真实换手，检验 0x > 1x > 2x 摩擦严格单调性
    panel = _make_crypto_panel(n_bars=200, seed=55)
    for t in range(80, 110):
        panel["BTCUSDT"][t]["funding_rate"] = -0.0004
        panel["ETHUSDT"][t]["funding_rate"] = -0.0004
    for t in range(150, 170):
        panel["SOLUSDT"][t]["funding_rate"] = -0.0005

    res_0x = run_delta_neutral_carry_backtest(
        panel,
        slippage_mult=0.0,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    res_1x = run_delta_neutral_carry_backtest(
        panel,
        slippage_mult=1.0,
        run_pbo_audit=False,
        run_stress_2x=True,
    )
    res_2x = run_delta_neutral_carry_backtest(
        panel,
        slippage_mult=2.0,
        run_pbo_audit=False,
        run_stress_2x=False,
    )

    assert res_1x["summary"]["total_turnover"] > 0.0
    # 相同交易路径下，滑点越大收益严格越低
    assert float(np.max(np.abs(res_1x["target_weights_history"] - res_2x["target_weights_history"]))) == 0.0
    assert res_0x["summary"]["full_net_return_pct"] > res_1x["summary"]["full_net_return_pct"]
    assert res_1x["summary"]["full_net_return_pct"] > res_2x["summary"]["full_net_return_pct"]
    assert res_1x["summary"]["full_net_return_pct"] > res_1x["stress_2x"]["full_net_return_pct"]
    assert res_1x["stress_2x"]["full_net_return_pct"] == pytest.approx(
        res_2x["summary"]["full_net_return_pct"], abs=1e-6
    )
    assert res_1x["stress_2x"]["oos_net_return_pct"] == pytest.approx(
        res_2x["summary"]["oos_net_return_pct"], abs=1e-6
    )


def test_delta_neutral_carry_negative_funding_auto_exit() -> None:
    panel = _make_crypto_panel(
        n_bars=150,
        symbols=["ALPHACOIN", "BETACOIN"],
        base_fr_map={"ALPHACOIN": 0.0005, "BETACOIN": 0.0005},
        seed=3,
    )
    # 去掉随机扰动，精准构造毛刺与连续负费率事件
    for t in range(150):
        panel["ALPHACOIN"][t]["funding_rate"] = 0.0005
        panel["BETACOIN"][t]["funding_rate"] = 0.0005

    # 单期负费率毛刺（neg_exit_streak=2 时不应误退场）
    panel["BETACOIN"][50]["funding_rate"] = -0.0006
    # 连续两期负费率 -> 应在 t=81 收盘触发平仓，t=82 起空仓
    panel["BETACOIN"][80]["funding_rate"] = -0.0006
    panel["BETACOIN"][81]["funding_rate"] = -0.0006
    for t in range(82, 110):
        panel["BETACOIN"][t]["funding_rate"] = -0.0006

    res = run_delta_neutral_carry_backtest(
        panel,
        max_open_pairs=2,
        funding_ma_bars=12,
        neg_exit_streak=2,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res["ok"] is True
    w = res["target_weights_history"]
    idx_a = res["symbols"].index("ALPHACOIN")
    idx_b = res["symbols"].index("BETACOIN")

    # 两只均已成功建仓
    assert w[40, idx_a] > 0.0
    assert w[40, idx_b] > 0.0
    # 单期负费率毛刺不退出
    assert w[50, idx_b] > 0.0
    # 连续负费率第 1 根不提前退出，第 2 根收盘平仓
    assert w[80, idx_b] > 0.0
    assert w[81, idx_b] == 0.0
    assert w[82, idx_b] == 0.0
    # 期间稳健标的始终持有
    assert w[81, idx_a] > 0.0
    assert res["summary"]["neg_funding_exit_count"] >= 1


def test_delta_neutral_market_beta_and_bankruptcy_guard() -> None:
    # 1) 强方向性暴跌（-60% 熊市），正费率仍在时 Delta-Neutral 净 Beta ≈ 0 且净收益为正
    bear_panel = _make_crypto_panel(
        n_bars=180,
        seed=88,
        price_drift=-0.008,
        price_vol=0.035,
    )
    res_bear = run_delta_neutral_carry_backtest(
        bear_panel,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_bear["ok"] is True
    assert res_bear["summary"]["full_net_return_pct"] > 0.0
    assert abs(res_bear["summary"]["market_beta_vs_ew_crypto"]) < 0.05

    # 2) 破产即停防线（nav <= 0.01 锁定清仓）
    crash_panel = _make_crypto_panel(
        n_bars=120,
        symbols=["SYMA", "SYMB"],
        seed=9,
    )
    for t in range(120):
        fr_val = 0.0010 if t < 30 else -0.20
        crash_panel["SYMA"][t]["funding_rate"] = fr_val
        crash_panel["SYMB"][t]["funding_rate"] = fr_val

    res_crash = run_delta_neutral_carry_backtest(
        crash_panel,
        interval="1d",  # bar_sec/28800 = 3.0，极端负费率快速击穿净值防线
        max_open_pairs=2,
        capital_multiplier=1.0,
        funding_ma_bars=6,
        neg_exit_streak=10,
        run_pbo_audit=False,
        run_stress_2x=False,
    )
    assert res_crash["ok"] is True
    assert res_crash["bankrupt"] is True
    assert res_crash["summary"]["bankrupt"] is True
    assert res_crash["equity_curve"][-1] <= 0.01
    # 破产后尾部权重和收益完全锁定归零
    assert float(np.max(np.abs(res_crash["target_weights_history"][-10:]))) == 0.0
    assert float(np.max(np.abs(res_crash["net_returns_series"][-10:]))) == 0.0


def test_cross_venue_funding_scanner_rankings_and_math() -> None:
    adapters = {
        "binance": _MockPerpAdapter(
            {
                "BTCUSDT": {
                    "symbol": "BTCUSDT",
                    "mark_price": 65010.0,
                    "index_price": 65000.0,
                    "last_funding_rate": 0.00010,  # 低费率所 -> 做多腿
                    "funding_interval_sec": 28_800,
                },
                "ETHUSDT": {
                    "symbol": "ETHUSDT",
                    "mark_price": 3205.0,
                    "index_price": 3200.0,
                    "last_funding_rate": 0.00050,  # 高费率所 -> 做空腿 & 现永冠军
                    "funding_interval_sec": 28_800,
                },
                "SOLOUSDT": {
                    "symbol": "SOLOUSDT",
                    "mark_price": 100.0,
                    "index_price": 100.0,
                    "last_funding_rate": 0.00025,  # 单所独有，不得进入跨所榜
                    "funding_interval_sec": 28_800,
                },
            }
        ),
        "bybit": _MockPerpAdapter(
            {
                "BTCUSDT": {
                    "symbol": "BTCUSDT",
                    "mark_price": 65040.0,
                    "index_price": 65000.0,
                    "last_funding_rate": 0.00070,  # 最高费率所 -> 做空腿 & 现永第一
                    "funding_interval_sec": 28_800,
                },
                "ETHUSDT": {
                    "symbol": "ETHUSDT",
                    "mark_price": 3201.0,
                    "index_price": 3200.0,
                    "last_funding_rate": 0.00020,
                    "funding_interval_sec": 28_800,
                },
            }
        ),
        "okx": _MockPerpAdapter(
            {
                "BTC-USDT-SWAP": {
                    "symbol": "BTC-USDT-SWAP",
                    "mark_price": 65020.0,
                    "index_price": 65000.0,
                    "last_funding_rate": 0.00030,
                    "funding_interval_sec": 28_800,
                },
                "ETH-USDT-SWAP": {
                    "symbol": "ETH-USDT-SWAP",
                    "mark_price": 3199.0,
                    "index_price": 3200.0,
                    "last_funding_rate": -0.00010,  # 最低费率所 -> 做多腿
                    "funding_interval_sec": 28_800,
                },
            }
        ),
    }

    res = scan_cross_venue_funding_opportunities(
        venues=("binance", "bybit", "okx"),
        adapters=adapters,
        holding_days=14.0,
        roundtrip_cost_bps=24.0,
        cross_venue_roundtrip_bps=20.0,
        risk_free_apy_pct=4.5,
        safety_margin_pct=2.5,
        top_n=8,
    )

    assert res["ok"] is True
    assert res["shadow_only"] is True
    assert res["paper_only"] is True
    assert res["venues_ok"] == ["binance", "bybit", "okx"]
    assert res["venue_errors"] == {}
    assert res["symbols_scanned"] == 3
    assert res["multi_venue_symbols"] == 2

    # 1) 现永 Cash-and-Carry 榜：BTC(bybit 0.0007) > ETH(binance 0.0005) > SOLO(binance 0.00025)
    cc_top = res["cash_and_carry_top"]
    assert [r["symbol"] for r in cc_top] == ["BTCUSDT", "ETHUSDT", "SOLOUSDT"]
    assert cc_top[0]["venue"] == "bybit"
    assert cc_top[0]["funding_rate_dec"] == pytest.approx(0.0007)
    assert cc_top[0]["eligible"] is True
    assert cc_top[0]["breakeven_days"] is not None
    assert cc_top[1]["venue"] == "binance"
    assert cc_top[0]["net_apy_on_capital_pct"] > cc_top[1]["net_apy_on_capital_pct"] > cc_top[2]["net_apy_on_capital_pct"]

    # 校验净年化公式与 carry_shadow_ledger 一致：
    # gross = 0.0007 * 3 * 365 * 100 = 76.65%, fee = 0.24 * 365 / 14 = 6.2571%, net = (76.65 - 6.2571) / 1.5 = 46.93%
    assert cc_top[0]["net_apy_on_capital_pct"] == pytest.approx(46.93, abs=0.05)

    # 2) 跨所永续-永续费率差榜：仅含 >=2 所上市标的（不含 SOLOUSDT）
    sp_top = res["cross_venue_spread_top"]
    assert len(sp_top) == 2
    assert all(r["symbol"] != "SOLOUSDT" for r in sp_top)
    # BTC spread = 0.0007 - 0.0001 = 0.0006；ETH spread = 0.0005 - (-0.0001) = 0.0006（同差值，字典序 BTC 在前）
    by_sym = {r["symbol"]: r for r in sp_top}
    assert by_sym["BTCUSDT"]["long_venue"] == "binance"
    assert by_sym["BTCUSDT"]["short_venue"] == "bybit"
    assert by_sym["BTCUSDT"]["spread_fr_dec"] == pytest.approx(0.0006)
    assert by_sym["ETHUSDT"]["long_venue"] == "okx"
    assert by_sym["ETHUSDT"]["short_venue"] == "binance"
    assert by_sym["ETHUSDT"]["spread_fr_dec"] == pytest.approx(0.0006)
    # gross = 0.0006 * 3 * 365 * 100 = 65.70%, fee = 0.20 * 365 / 14 = 5.2143%,
    # 跨所双边保证金资本占用 >= 1.5x -> net = (65.70 - 5.2143) / 1.5 = 40.32%
    assert by_sym["BTCUSDT"]["gross_spread_apy_pct"] == pytest.approx(65.70, abs=0.05)
    assert by_sym["BTCUSDT"]["net_spread_apy_pct"] == pytest.approx(40.32, abs=0.05)
    assert by_sym["BTCUSDT"]["capital_multiplier"] == pytest.approx(1.5)
    assert by_sym["BTCUSDT"]["interval_verified"] is True
    assert by_sym["BTCUSDT"]["breakeven_days"] == pytest.approx(20.0 / (0.0006 * 3.0 * 10_000.0), abs=0.02)
    assert by_sym["BTCUSDT"]["eligible"] is True


def test_cross_venue_funding_scanner_failover_and_symbol_filter() -> None:
    adapters = {
        "binance": _MockPerpAdapter(
            {
                "BTCUSDT": {"mark_price": 65000.0, "last_funding_rate": 0.00015, "funding_interval_sec": 28_800},
                "ETHUSDT": {"mark_price": 3200.0, "last_funding_rate": 0.00040, "funding_interval_sec": 28_800},
                "SOLUSDT": {"mark_price": 150.0, "last_funding_rate": 0.00080, "funding_interval_sec": 28_800},
            }
        ),
        "bybit": _MockPerpAdapter(error=RuntimeError("503 upstream timeout")),
        "okx": _MockPerpAdapter(
            {
                "BTCUSDT": {"mark_price": 65010.0, "last_funding_rate": 0.00055, "funding_interval_sec": 28_800},
                "ETHUSDT": {"mark_price": 3201.0, "last_funding_rate": 0.00010, "funding_interval_sec": 28_800},
                "SOLUSDT": {"mark_price": 150.2, "last_funding_rate": 0.00010, "funding_interval_sec": 28_800},
            }
        ),
    }

    # 单所容灾 + symbols 过滤 + top_n 截断
    res = scan_cross_venue_funding_opportunities(
        venues=("binance", "bybit", "okx"),
        adapters=adapters,
        symbols=("BTC", "ETHUSDT"),
        top_n=1,
    )
    assert res["ok"] is True
    assert res["shadow_only"] is True
    assert res["venues_ok"] == ["binance", "okx"]
    assert "bybit" in res["venue_errors"]
    assert "503" in res["venue_errors"]["bybit"]
    assert res["symbols_scanned"] == 2
    assert len(res["cash_and_carry_top"]) == 1
    assert res["cash_and_carry_top"][0]["symbol"] == "BTCUSDT"
    assert res["cash_and_carry_top"][0]["venue"] == "okx"
    assert len(res["cross_venue_spread_top"]) == 1
    assert res["cross_venue_spread_top"][0]["symbol"] == "BTCUSDT"
    assert res["cross_venue_spread_top"][0]["long_venue"] == "binance"
    assert res["cross_venue_spread_top"][0]["short_venue"] == "okx"

    # 全部交易所不可用时优雅返回 ok=False，绝不抛未捕获异常
    all_fail = scan_cross_venue_funding_opportunities(
        venues=("binance", "bybit"),
        adapters={
            "binance": _MockPerpAdapter(error=ConnectionError("dns failed")),
            "bybit": _MockPerpAdapter(error=TimeoutError("read timed out")),
        },
    )
    assert all_fail["ok"] is False
    assert all_fail["shadow_only"] is True
    assert all_fail["venues_ok"] == []
    assert set(all_fail["venue_errors"].keys()) == {"binance", "bybit"}
    assert all_fail["cash_and_carry_top"] == []
    assert all_fail["cross_venue_spread_top"] == []


def test_delta_neutral_carry_edge_cases_and_lazy_registry_import(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1) 空面板与全负费率面板均优雅处理、不报错
    empty_res = run_delta_neutral_carry_backtest({})
    assert empty_res["ok"] is False
    assert empty_res["strategy_preset"] == STRATEGY_PRESET_NAME
    assert empty_res["strategy_family"] == STRATEGY_FAMILY_NAME

    neg_panel = _make_crypto_panel(
        n_bars=120,
        symbols=["NEGA", "NEGB"],
        base_fr_map={"NEGA": -0.0002, "NEGB": -0.0003},
        seed=11,
    )
    for sym in ("NEGA", "NEGB"):
        for bar in neg_panel[sym]:
            bar["funding_rate"] = -0.0002
    neg_res = run_delta_neutral_carry_backtest(
        neg_panel,
        run_pbo_audit=True,
        run_stress_2x=True,
    )
    assert neg_res["ok"] is True
    assert float(np.max(np.abs(neg_res["target_weights_history"]))) == 0.0
    assert neg_res["summary"]["total_turnover"] == 0.0
    assert neg_res["bankrupt"] is False

    # 2) adapters=None 时函数内 lazy import get_omni_adapter，且支持 4h vs 8h 不同资金费周期等效换算
    called_venues: list[str] = []

    def _fake_get_omni_adapter(venue_id: str) -> _MockPerpAdapter:
        called_venues.append(venue_id)
        if venue_id == "binance":
            return _MockPerpAdapter(
                {
                    "BTCUSDT": {
                        "mark_price": 70000.0,
                        "last_funding_rate": 0.00025,
                        "funding_interval_sec": 14_400,  # 4h 结算 -> 等效 8h 0.00050
                    }
                }
            )
        return _MockPerpAdapter(
            {
                "BTCUSDT": {
                    "mark_price": 70000.0,
                    "last_funding_rate": 0.00010,
                    "funding_interval_sec": 28_800,  # 8h 结算 -> 等效 8h 0.00010
                }
            }
        )

    import quant_system.venues.perps.registry as perps_reg

    monkeypatch.setattr(perps_reg, "get_omni_adapter", _fake_get_omni_adapter)
    lazy_res = scan_cross_venue_funding_opportunities(venues=("binance", "bybit"))
    assert lazy_res["ok"] is True
    assert lazy_res["shadow_only"] is True
    assert called_venues == ["binance", "bybit"]
    assert lazy_res["cash_and_carry_top"][0]["venue"] == "binance"
    assert lazy_res["cross_venue_spread_top"][0]["short_venue"] == "binance"
    assert lazy_res["cross_venue_spread_top"][0]["long_venue"] == "bybit"
    assert lazy_res["cross_venue_spread_top"][0]["spread_fr_dec"] == pytest.approx(0.0004)

