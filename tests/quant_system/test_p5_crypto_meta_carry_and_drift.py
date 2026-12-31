"""Phase V Lane 3 离线回归测试：meta_carry_4h 同源加密执行闭环与双域模拟盘漂移监控。"""

from __future__ import annotations

import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from quant_system.crypto_derivs.futures_risk_guard import FuturesRiskGuard
from quant_system.data.bars import Bar
from quant_system.prism_core.alpha_x.crypto_runner import run_alpha_x_cycle
from quant_system.research_os.data_warehouse import upsert_rich_bars
from quant_system.research_os.dual_paper_drift import compute_dual_domain_paper_drift
from quant_system.research_os.institutional_portfolio_engine import (
    compute_live_allweather_hrp_target_weights,
    compute_live_crypto_meta_carry_weights,
)
from quant_system.runtime_config import (
    VALID_CRYPTO_STRATEGY_MODES,
    UserRuntimeConfig,
    load_runtime_config,
    save_runtime_config,
)
from quant_system.venues.perps.base import ExchangeProfile

_FORBIDDEN_HEAVY_ARRAY_KEYS = frozenset({
    "equity_curve",
    "trades",
    "fills",
    "closed_trades",
    "target_weights_history",
    "net_returns_series",
    "timestamps_series",
    "portfolio_returns",
    "pod_weights_history",
    "aligned_timestamps",
})


def _collect_all_keys(obj: Any) -> set[str]:
    found: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            found.add(str(k))
            found.update(_collect_all_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            found.update(_collect_all_keys(item))
    return found


class _FakeMetaCarry4hAdapter:
    """100% 离线确定性的 4h 多币种永续适配器，用于 meta_carry_4h 联调验证。"""

    def __init__(
        self,
        *,
        base_time: datetime | None = None,
        shift_bars: int = 0,
    ) -> None:
        self.base_time = base_time or datetime(2026, 11, 17, 8, 0, tzinfo=timezone.utc)
        self.shift_bars = int(shift_bars)
        self.observed_at = self.base_time + timedelta(hours=4 * (180 + self.shift_bars))
        self.profile = ExchangeProfile(
            venue_id="binance",
            display_name="Binance Fake 4h",
            display_name_zh="币安假4h适配器",
            domain="crypto",
            perp_api_label="USDT-M",
            supports_perpetuals=True,
            supports_tradfi_perps=False,
            supports_options=False,
            supports_alpha_pool=False,
            supports_funding_arb=True,
            maker_fee_bps=2.0,
            taker_fee_bps=5.0,
            default_min_notional_usd=5.0,
        )
        # 6 只差异化趋势 + 费率 + OI 的加密合约，确保截面 Carry + Trend 产生清晰多空权重
        self._specs: dict[str, dict[str, float]] = {
            "BTCUSDT": {"p0": 60_000.0, "drift": 0.0028, "vol": 0.006, "phase": 0.1, "fr_pct": -0.020, "oi_usd": 4.2e9},
            "ETHUSDT": {"p0": 3_000.0, "drift": 0.0022, "vol": 0.007, "phase": 0.7, "fr_pct": -0.015, "oi_usd": 2.1e9},
            "SOLUSDT": {"p0": 150.0, "drift": 0.0016, "vol": 0.009, "phase": 1.3, "fr_pct": -0.008, "oi_usd": 8.5e8},
            "BNBUSDT": {"p0": 620.0, "drift": -0.0014, "vol": 0.007, "phase": 2.0, "fr_pct": 0.022, "oi_usd": 6.0e8},
            "XRPUSDT": {"p0": 0.65, "drift": -0.0022, "vol": 0.008, "phase": 2.6, "fr_pct": 0.028, "oi_usd": 4.5e8},
            "DOGEUSDT": {"p0": 0.18, "drift": -0.0027, "vol": 0.010, "phase": 3.2, "fr_pct": 0.032, "oi_usd": 3.9e8},
        }
        self._last_prices: dict[str, float] = {}
        for sym in self._specs:
            bars = self._build_bars(sym, limit=180)
            self._last_prices[sym] = bars[-1].close

    def has_credentials(self) -> bool:
        return False

    def exchange_info(self) -> dict[str, Any]:
        return {
            "symbols": {
                sym: {"symbol": sym, "min_notional": 5.0}
                for sym in self._specs
            }
        }

    def premium_index(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for sym, sp in self._specs.items():
            if symbol and sym != symbol.upper():
                continue
            out[sym] = {
                "mark_price": round(self._last_prices[sym], 6),
                "last_funding_pct": sp["fr_pct"],
                "annualized_funding_pct": round(sp["fr_pct"] * 3.0 * 365.0, 2),
                "oi_usd": sp["oi_usd"],
            }
        return out

    def ticker_24hr(self, symbol: str | None = None) -> dict[str, dict[str, Any]]:
        out: dict[str, dict[str, Any]] = {}
        for sym in self._specs:
            if symbol and sym != symbol.upper():
                continue
            out[sym] = {
                "quote_volume_usd": 1.2e9,
                "last_price": round(self._last_prices[sym], 6),
            }
        return out

    def _build_bars(self, symbol: str, *, limit: int) -> list[Bar]:
        sp = self._specs[symbol.upper()]
        px = sp["p0"]
        bars: list[Bar] = []
        total_n = max(120, int(limit))
        for i in range(total_n):
            idx = i + self.shift_bars
            wave = math.sin(idx * 0.27 + sp["phase"]) * sp["vol"] + math.cos(idx * 0.13 + sp["phase"]) * (sp["vol"] * 0.5)
            ret = sp["drift"] + wave
            o_px = px
            c_px = max(1e-4, o_px * math.exp(ret))
            hi = max(o_px, c_px) * (1.0 + sp["vol"] * 0.6)
            lo = min(o_px, c_px) * (1.0 - sp["vol"] * 0.6)
            bars.append(
                Bar(
                    symbol=symbol.upper(),
                    timestamp=self.base_time + timedelta(hours=4 * idx),
                    open=round(o_px, 6),
                    high=round(hi, 6),
                    low=round(lo, 6),
                    close=round(c_px, 6),
                    volume=round(5_000.0 + 300.0 * abs(math.sin(idx + sp["phase"])), 2),
                )
            )
            px = c_px
        return bars[-limit:]

    def klines(
        self,
        symbol: str,
        *,
        interval: str = "4h",
        limit: int = 180,
        closed_only: bool = True,
    ) -> list[Bar]:
        assert interval == "4h"
        assert closed_only is True
        # 查询上限只截断已有历史，不能把未来样本变成本轮最新价。
        bars = self._build_bars(symbol, limit=180)[-limit:]
        self._last_prices[symbol.upper()] = bars[-1].close
        return bars


def _seed_tradfi_duckdb(db_path: Path, *, n_days: int = 95) -> dict[str, list[dict[str, Any]]]:
    """写入离线美股 1d DuckDB 面板（覆盖风险资产与 SHY/IEF/TLT/GLD 避风港）。"""
    base_dt = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)
    specs = {
        "SPY": (520.0, -0.0024, 0.011, 0.2),
        "QQQ": (450.0, -0.0030, 0.014, 0.8),
        "AAPL": (210.0, -0.0020, 0.013, 1.5),
        "MSFT": (410.0, -0.0018, 0.012, 2.1),
        "SHY": (82.0, 0.0004, 0.0012, 0.5),
        "IEF": (95.0, 0.0009, 0.0035, 1.1),
        "TLT": (92.0, 0.0016, 0.0060, 1.7),
        "GLD": (225.0, 0.0012, 0.0050, 2.4),
    }
    panel: dict[str, list[dict[str, Any]]] = {}
    for sym, (p0, drift, vol, phase) in specs.items():
        px = p0
        rows: list[dict[str, Any]] = []
        for i in range(n_days):
            ts = int((base_dt + timedelta(days=i)).timestamp())
            ret = drift + math.sin(i * 0.31 + phase) * vol
            o_px = px
            c_px = max(1.0, o_px * math.exp(ret))
            rows.append({
                "t": ts,
                "o": round(o_px, 4),
                "h": round(max(o_px, c_px) * 1.005, 4),
                "l": round(min(o_px, c_px) * 0.995, 4),
                "c": round(c_px, 4),
                "v": 1_500_000.0,
            })
            px = c_px
        upsert_rich_bars("tradfi", sym, "1d", rows, db_path=db_path)
        panel[sym] = rows
    return panel


def test_runtime_config_supports_meta_carry_4h_and_preserves_default(tmp_path: Path) -> None:
    assert "meta_carry_4h" in VALID_CRYPTO_STRATEGY_MODES
    assert "pure_math_cta" in VALID_CRYPTO_STRATEGY_MODES

    default_cfg = UserRuntimeConfig()
    assert default_cfg.crypto_strategy_mode == "pure_math_cta"

    cfg_path = tmp_path / "user_config.json"
    cfg_mc = UserRuntimeConfig(venue="binance", crypto_strategy_mode="META_CARRY_4H")
    assert cfg_mc.crypto_strategy_mode == "meta_carry_4h"
    save_runtime_config(cfg_mc, cfg_path)
    loaded = load_runtime_config(cfg_path)
    assert loaded.crypto_strategy_mode == "meta_carry_4h"

    # 旧模式与非法值兼容校验
    assert UserRuntimeConfig(crypto_strategy_mode="alpha_x").crypto_strategy_mode == "alpha_x"
    assert UserRuntimeConfig(crypto_strategy_mode="unknown_invalid_mode").crypto_strategy_mode == "pure_math_cta"


def test_meta_carry_4h_runner_uses_live_weights_guard_and_rebalance_cadence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "user_config.json"
    state_path = tmp_path / "alpha_x_state.json"
    attr_path = tmp_path / "attribution.json"
    kill_path = tmp_path / "KILL_SWITCH"

    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="paper",
            crypto_strategy_mode="meta_carry_4h",
            # 这里核验立即成交时的风控和反向换仓。挂单等后续成交的行为单独验证。
            crypto_maker_only_entry=False,
            crypto_paper_capital_usd=10_000.0,
        ),
        cfg_path,
    )

    adapter = _FakeMetaCarry4hAdapter()
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]

    weight_calls: list[dict[str, Any]] = []
    orig_compute_weights = compute_live_crypto_meta_carry_weights

    def _spy_compute_weights(bars_map: Any, **kwargs: Any) -> dict[str, Any]:
        # 验证末根闭盘 bar 附带来自 prem_cache 的实时资金费率与持仓量
        for s_k, b_seq in bars_map.items():
            assert b_seq, f"{s_k} bars empty"
            assert "funding_rate" in b_seq[-1]
            assert float(b_seq[-1].get("oi_usd") or 0.0) > 0.0
        out = orig_compute_weights(bars_map, **kwargs)
        weight_calls.append({"kwargs": kwargs, "result": out})
        return out

    monkeypatch.setattr(
        "quant_system.research_os.institutional_portfolio_engine.compute_live_crypto_meta_carry_weights",
        _spy_compute_weights,
    )

    guard_checks: list[dict[str, Any]] = []
    orig_evaluate_entry = FuturesRiskGuard.evaluate_entry

    def _spy_evaluate_entry(self: FuturesRiskGuard, *args: Any, **kwargs: Any) -> Any:
        chk = orig_evaluate_entry(self, *args, **kwargs)
        guard_checks.append({
            "symbol": kwargs.get("symbol"),
            "requested_leverage": kwargs.get("requested_leverage"),
            "approved": chk.approved,
            "effective_leverage": chk.effective_leverage,
        })
        return chk

    monkeypatch.setattr(FuturesRiskGuard, "evaluate_entry", _spy_evaluate_entry)

    ref_now = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)
    res1 = run_alpha_x_cycle(
        venue_id="binance",
        symbols=syms,
        capital_usd=10_000.0,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=kill_path,
        adapter=adapter,
        state_path=state_path,
        attribution_path=attr_path,
        now=ref_now,
    )

    assert res1["ok"] is True
    assert res1["strategy_mode"] == "meta_carry_4h"
    assert res1["state"]["strategy_mode"] == "meta_carry_4h"
    assert len(weight_calls) == 1
    assert weight_calls[0]["kwargs"]["interval"] == "4h"

    summary1 = res1["meta_carry_summary"]
    assert summary1["ok"] is True
    assert summary1["preset"] == "lopez_meta_crypto_carry_trend"
    for req_k in ("effective_n", "gross_exposure", "net_exposure", "target_count", "oi_coverage_pct"):
        assert req_k in summary1
    assert summary1["target_count"] >= 1
    assert summary1["rebalanced"] is True
    assert summary1["rebalance_skipped_same_bar"] is False

    opened1 = res1["opened"]
    assert len(opened1) >= 1
    assert len(guard_checks) >= len(opened1)

    guard_by_sym = {g["symbol"]: g for g in guard_checks if g["approved"]}
    for pos in opened1:
        sym_p = pos["symbol"]
        assert sym_p in guard_by_sym
        assert pos["guard_approved"] is True
        assert 1 <= int(pos["leverage"]) <= int(guard_by_sym[sym_p]["effective_leverage"])
        assert int(pos["leverage"]) <= 3
        assert float(pos["initial_stop_price"]) > 0.0
        assert float(pos["server_stop_price"]) > 0.0
        if pos["side"] == "LONG":
            assert float(pos["initial_stop_price"]) < float(pos["entry_price"])
        else:
            assert float(pos["initial_stop_price"]) > float(pos["entry_price"])

    # 同一 4h 闭盘窗口内再次触发周期：不重复折腾开平仓
    guard_count_before = len(guard_checks)
    adapter.observed_at = ref_now + timedelta(minutes=10)
    res2 = run_alpha_x_cycle(
        venue_id="binance",
        symbols=syms,
        capital_usd=10_000.0,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=kill_path,
        adapter=adapter,
        state_path=state_path,
        attribution_path=attr_path,
        now=ref_now + timedelta(minutes=10),
    )
    assert res2["ok"] is True
    assert res2["meta_carry_summary"]["rebalance_skipped_same_bar"] is True
    assert res2["opened"] == []
    assert len(guard_checks) == guard_count_before

    # 目标方向反转 + 归零：验证安全平掉对应纸面持仓并记录平仓动作
    held_positions = dict(res2["state"]["positions"])
    assert held_positions
    held_syms = list(held_positions.keys())
    flipped_sym = held_syms[0]
    flipped_side = held_positions[flipped_sym]["side"]
    flipped_w = -0.35 if flipped_side == "LONG" else 0.35
    zeroed_syms = held_syms[1:]

    def _mock_flipped_weights(bars_map: Any, **kwargs: Any) -> dict[str, Any]:
        last_ts = max(int(v[-1]["t"]) for v in bars_map.values() if v)
        tw = {flipped_sym: flipped_w}
        for zs in zeroed_syms:
            tw[zs] = 0.005  # < 0.015 归零阈值
        return {
            "ok": True,
            "target_weights": tw,
            "long_weights": {k: v for k, v in tw.items() if v > 0},
            "short_weights": {k: v for k, v in tw.items() if v < 0},
            "gross_exposure": round(sum(abs(v) for v in tw.values()), 6),
            "net_exposure": round(sum(tw.values()), 6),
            "effective_n": 1.0,
            "oi_coverage_pct": 100.0,
            "meta_active": True,
            "bars_used": 180,
            "symbols_evaluated": len(bars_map),
            "as_of_ts": last_ts,
            "preset": "lopez_meta_crypto_carry_trend",
            "error": None,
        }

    monkeypatch.setattr(
        "quant_system.research_os.institutional_portfolio_engine.compute_live_crypto_meta_carry_weights",
        _mock_flipped_weights,
    )

    # 让行情和目标一起推进一根，不能用凭空提前的目标时间强制调仓。
    adapter.shift_bars += 1
    adapter.observed_at = ref_now + timedelta(hours=4)
    res3 = run_alpha_x_cycle(
        venue_id="binance",
        symbols=syms,
        capital_usd=10_000.0,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=kill_path,
        adapter=adapter,
        state_path=state_path,
        attribution_path=attr_path,
        now=ref_now + timedelta(hours=4),
    )
    assert res3["ok"] is True
    close_events = [e for e in res3["step_events"] if e.get("event") == "META_CARRY_REBALANCE_CLOSE"]
    closed_syms = {e["symbol"] for e in close_events}
    assert flipped_sym in closed_syms
    for zs in zeroed_syms:
        assert zs in closed_syms
        assert zs not in res3["state"]["positions"]
    # 反转标的已按新方向重新建仓
    assert flipped_sym in res3["state"]["positions"]
    assert res3["state"]["positions"][flipped_sym]["side"] == ("SHORT" if flipped_side == "LONG" else "LONG")


def test_meta_carry_4h_kill_switch_fail_closed_and_hard_leverage_redline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="paper",
            crypto_strategy_mode="meta_carry_4h",
            crypto_paper_capital_usd=10_000.0,
        ),
        cfg_path,
    )
    adapter = _FakeMetaCarry4hAdapter()
    syms = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]
    ref_now = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)

    # 1) KILL_SWITCH 激活时绝不开任何新仓
    kill_path = tmp_path / "KILL_SWITCH"
    kill_path.write_text("EMERGENCY STOP\n", encoding="utf-8")
    res_kill = run_alpha_x_cycle(
        venue_id="binance",
        symbols=syms,
        capital_usd=10_000.0,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=kill_path,
        adapter=adapter,
        state_path=tmp_path / "state_kill.json",
        attribution_path=tmp_path / "attr_kill.json",
        now=ref_now,
    )
    assert res_kill["ok"] is True
    assert res_kill["kill_switch"] is True
    assert res_kill["opened"] == []
    assert res_kill["state"]["positions"] == {}

    # 2) 超 30x 硬红线杠杆请求必须被 FuturesRiskGuard 拒绝
    no_kill_path = tmp_path / "NO_KILL_SWITCH"
    res_lev = run_alpha_x_cycle(
        venue_id="binance",
        symbols=syms,
        capital_usd=10_000.0,
        leverage_override=35,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=no_kill_path,
        adapter=adapter,
        state_path=tmp_path / "state_lev.json",
        attribution_path=tmp_path / "attr_lev.json",
        now=ref_now,
    )
    assert res_lev["ok"] is True
    assert res_lev["opened"] == []
    assert res_lev["state"]["positions"] == {}
    assert res_lev["meta_carry_summary"]["guard_rejected_count"] >= 1

    # 3) 权重求解器失败时严格 fail-closed 不开新仓并记录诊断
    monkeypatch.setattr(
        "quant_system.research_os.institutional_portfolio_engine.compute_live_crypto_meta_carry_weights",
        lambda *args, **kwargs: {
            "ok": False,
            "target_weights": {},
            "long_weights": {},
            "short_weights": {},
            "gross_exposure": 0.0,
            "net_exposure": 0.0,
            "effective_n": 0.0,
            "oi_coverage_pct": 0.0,
            "meta_active": False,
            "bars_used": 0,
            "symbols_evaluated": 0,
            "as_of_ts": None,
            "preset": "lopez_meta_crypto_carry_trend",
            "error": "insufficient_4h_bars",
        },
    )
    res_fail = run_alpha_x_cycle(
        venue_id="binance",
        symbols=syms,
        capital_usd=10_000.0,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=no_kill_path,
        adapter=adapter,
        state_path=tmp_path / "state_fail.json",
        attribution_path=tmp_path / "attr_fail.json",
        now=ref_now,
    )
    assert res_fail["ok"] is True
    assert res_fail["opened"] == []
    assert res_fail["meta_carry_summary"]["ok"] is False
    assert res_fail["meta_carry_summary"]["error"] == "insufficient_4h_bars"


def test_dual_paper_drift_cold_start_warming_up_no_fake_alignment(tmp_path: Path) -> None:
    rt_dir = tmp_path / "runtime"
    (rt_dir / "crypto" / "binance").mkdir(parents=True, exist_ok=True)
    (rt_dir / "user_config.json").write_text(
        json.dumps({"strategy_mode": "allweather_hrp", "crypto_strategy_mode": "meta_carry_4h"}),
        encoding="utf-8",
    )
    (rt_dir / "status.json").write_text(
        json.dumps({"mode": "paper", "equity": 10_000.0, "updated_at": "2026-12-17T08:00:00+00:00"}),
        encoding="utf-8",
    )
    (rt_dir / "tradfi_paper_ledger.json").write_text(
        json.dumps({"cash": 10_000.0, "positions": {}, "trades": [], "equity_curve": []}),
        encoding="utf-8",
    )
    (rt_dir / "crypto" / "binance" / "alpha_x_state.json").write_text(
        json.dumps({
            "equity_usd": 10_000.0,
            "current_drawdown_pct": 0.0,
            "max_drawdown_pct": 0.0,
            "positions": {},
            "closed_trades": [],
            "equity_curve": [],
        }),
        encoding="utf-8",
    )

    res = compute_dual_domain_paper_drift(
        runtime_dir=rt_dir,
        venue="binance",
        lookback_days=7,
        persist=False,
        now=datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc),
    )
    assert res["ok"] is True
    assert res["paper_only"] is True
    assert res["overall_status"] == "WARMING_UP"
    assert res["tradfi"]["status"] == "WARMING_UP"
    assert res["tradfi"]["weight_l1_drift"] is None
    assert res["tradfi"]["active_positions_count"] == 0
    assert res["tradfi"]["paper_days"] == 0
    assert res["tradfi"]["live_gate_target_days"] == 90
    assert res["crypto"]["status"] == "WARMING_UP"
    assert res["crypto"]["window_closed_trades"] == 0
    assert res["crypto"]["fee_drift_pct"] is None
    assert res["crypto"]["strategy_mode"] == "meta_carry_4h"
    assert _collect_all_keys(res).isdisjoint(_FORBIDDEN_HEAVY_ARRAY_KEYS)


def test_dual_paper_drift_tradfi_aligned_watch_and_drift_alert(tmp_path: Path) -> None:
    rt_dir = tmp_path / "runtime"
    (rt_dir / "crypto" / "binance").mkdir(parents=True, exist_ok=True)
    db_path = rt_dir / "research_os" / "market_warehouse.duckdb"
    panel = _seed_tradfi_duckdb(db_path, n_days=95)
    theo_weights = compute_live_allweather_hrp_target_weights(panel)
    assert theo_weights, "Expected non-empty theoretical allweather HRP weights"

    last_px = {sym: bars[-1]["c"] for sym, bars in panel.items()}
    ref_now = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

    (rt_dir / "user_config.json").write_text(
        json.dumps({"strategy_mode": "allweather_hrp", "crypto_strategy_mode": "meta_carry_4h"}),
        encoding="utf-8",
    )
    (rt_dir / "status.json").write_text(
        json.dumps({"mode": "paper", "equity": 10_000.0, "updated_at": ref_now.isoformat()}),
        encoding="utf-8",
    )

    # 场景 A：实际持仓与理论权重完全对齐 -> ALIGNED
    aligned_positions: dict[str, Any] = {}
    used_mv = 0.0
    for sym, w in theo_weights.items():
        mv = 10_000.0 * w
        px = last_px[sym]
        aligned_positions[sym] = {"quantity": round(mv / px, 6), "avg_price": px, "market_value": round(mv, 2)}
        used_mv += mv

    eq_curve_15d = [
        {"date": (ref_now - timedelta(days=14 - d)).strftime("%Y-%m-%d"), "equity": 10_000.0 + d}
        for d in range(15)
    ]
    (rt_dir / "tradfi_paper_ledger.json").write_text(
        json.dumps({
            "cash": round(max(0.0, 10_000.0 - used_mv), 2),
            "positions": aligned_positions,
            "trades": [{"symbol": "SHY", "side": "BUY", "timestamp": (ref_now - timedelta(days=14)).isoformat()}],
            "equity_curve": eq_curve_15d,
        }),
        encoding="utf-8",
    )

    persist_out = rt_dir / "research_os" / "dual_paper_drift.json"
    res_aligned = compute_dual_domain_paper_drift(
        runtime_dir=rt_dir,
        db_path=db_path,
        venue="binance",
        persist_path=persist_out,
        persist=True,
        now=ref_now,
    )
    assert res_aligned["tradfi"]["status"] == "ALIGNED"
    assert res_aligned["tradfi"]["weight_l1_drift"] is not None
    assert res_aligned["tradfi"]["weight_l1_drift"] <= 0.05
    assert res_aligned["tradfi"]["paper_days"] == 15
    assert res_aligned["tradfi"]["live_gate_progress_pct"] == pytest.approx(16.67, abs=0.05)
    assert res_aligned["overall_status"] == "ALIGNED"
    assert persist_out.is_file()
    persisted_doc = json.loads(persist_out.read_text(encoding="utf-8"))
    assert persisted_doc["overall_status"] == "ALIGNED"
    assert _collect_all_keys(persisted_doc).isdisjoint(_FORBIDDEN_HEAVY_ARRAY_KEYS)

    # 场景 B：中等偏离（0.25 < weight_l1_drift <= 0.50）-> WATCH
    watch_positions = {k: dict(v) for k, v in aligned_positions.items()}
    top_sym = max(theo_weights.keys(), key=lambda s: theo_weights[s])
    other_sym = "SPY" if top_sym != "SPY" else "AAPL"
    # 搬移 18% 权重至另一只标的：对两只标的各贡献 ~0.18，总 L1 约 ~0.36（落在 (0.25, 0.50] WATCH 区间）
    shift_mv = 1_800.0
    if watch_positions[top_sym]["market_value"] > shift_mv + 100.0:
        watch_positions[top_sym]["market_value"] = round(watch_positions[top_sym]["market_value"] - shift_mv, 2)
        watch_positions[top_sym]["quantity"] = round(watch_positions[top_sym]["market_value"] / last_px[top_sym], 6)
        prev_other_mv = float(watch_positions.get(other_sym, {}).get("market_value") or 0.0)
        new_other_mv = round(prev_other_mv + shift_mv, 2)
        watch_positions[other_sym] = {
            "quantity": round(new_other_mv / last_px[other_sym], 6),
            "avg_price": last_px[other_sym],
            "market_value": new_other_mv,
        }
        (rt_dir / "tradfi_paper_ledger.json").write_text(
            json.dumps({
                "cash": round(max(0.0, 10_000.0 - used_mv), 2),
                "positions": watch_positions,
                "trades": [{"symbol": top_sym, "side": "BUY", "timestamp": ref_now.isoformat()}],
                "equity_curve": eq_curve_15d,
            }),
            encoding="utf-8",
        )
        res_watch = compute_dual_domain_paper_drift(
            runtime_dir=rt_dir,
            db_path=db_path,
            venue="binance",
            persist=False,
            now=ref_now,
        )
        assert res_watch["tradfi"]["status"] == "WATCH"
        assert res_watch["tradfi"]["weight_l1_drift"] is not None
        assert 0.25 < res_watch["tradfi"]["weight_l1_drift"] <= 0.50
        assert res_watch["overall_status"] == "WATCH"

    # 场景 C：完全错配（把全部资金压在理论权重为 0 或极低的单个标的 SPY 上）-> DRIFT_ALERT
    wrong_sym = "SPY" if theo_weights.get("SPY", 0.0) < 0.2 else "AAPL"
    (rt_dir / "tradfi_paper_ledger.json").write_text(
        json.dumps({
            "cash": 0.0,
            "positions": {
                wrong_sym: {
                    "quantity": round(10_000.0 / last_px[wrong_sym], 6),
                    "avg_price": last_px[wrong_sym],
                    "market_value": 10_000.0,
                }
            },
            "trades": [{"symbol": wrong_sym, "side": "BUY", "timestamp": ref_now.isoformat()}],
            "equity_curve": eq_curve_15d,
        }),
        encoding="utf-8",
    )
    res_alert = compute_dual_domain_paper_drift(
        runtime_dir=rt_dir,
        db_path=db_path,
        venue="binance",
        persist=False,
        now=ref_now,
    )
    assert res_alert["tradfi"]["status"] == "DRIFT_ALERT"
    assert res_alert["tradfi"]["weight_l1_drift"] is not None
    assert res_alert["tradfi"]["weight_l1_drift"] > 0.50
    assert res_alert["overall_status"] == "DRIFT_ALERT"


def test_dual_paper_drift_crypto_fee_drift_alert_and_no_heavy_arrays(tmp_path: Path) -> None:
    rt_dir = tmp_path / "runtime"
    c_dir = rt_dir / "crypto" / "binance"
    c_dir.mkdir(parents=True, exist_ok=True)
    ref_now = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

    (rt_dir / "user_config.json").write_text(
        json.dumps({"strategy_mode": "core_index", "crypto_strategy_mode": "meta_carry_4h"}),
        encoding="utf-8",
    )
    (rt_dir / "tradfi_paper_ledger.json").write_text(
        json.dumps({"cash": 10_000.0, "positions": {}, "trades": [], "equity_curve": []}),
        encoding="utf-8",
    )

    # 1) 费用贴合模型（Maker 2bp + Taker 5bp = 7bp -> $10,000 名义理论费 $7.00），低滑点低回撤 -> ALIGNED
    aligned_trades = [
        {
            "symbol": "BTCUSDT",
            "side": "LONG",
            "leverage": 2,
            "notional_usd": 10_000.0,
            "exit_notional_usd": 10_000.0,
            "entry_fee_mode": "MAKER",
            "fee_usd": 7.1,
            "realized_slippage_bps": 1.2,
            "closed_utc": (ref_now - timedelta(hours=6)).isoformat(),
        },
        {
            "symbol": "ETHUSDT",
            "side": "SHORT",
            "leverage": 2,
            "notional_usd": 10_000.0,
            "exit_notional_usd": 10_000.0,
            "entry_fee_mode": "MAKER",
            "fee_usd": 6.9,
            "realized_slippage_bps": 1.5,
            "closed_utc": (ref_now - timedelta(hours=3)).isoformat(),
        },
    ]
    (c_dir / "alpha_x_state.json").write_text(
        json.dumps({
            "strategy_mode": "meta_carry_4h",
            "execution_mode": "paper",
            "equity_usd": 10_180.0,
            "current_drawdown_pct": 1.2,
            "max_drawdown_pct": 3.5,
            "started_utc": (ref_now - timedelta(days=10)).isoformat(),
            "updated_utc": ref_now.isoformat(),
            "positions": {"BTCUSDT": {"side": "LONG", "quantity": 0.1}},
            "closed_trades": aligned_trades,
            "equity_curve": [{"t": ref_now.isoformat(), "equity_usd": 10_180.0}],
        }),
        encoding="utf-8",
    )
    # 原样例只有手续费。缺失资金费必须待核，明确为零时才可报告费用一致。
    pending = compute_dual_domain_paper_drift(
        runtime_dir=rt_dir, venue="binance", lookback_days=7, persist=False, now=ref_now,
    )
    assert pending["crypto"]["status"] == "WATCH"
    assert pending["crypto"]["actual_funding_usd"] is None
    assert not pending["crypto"]["live_gate_passed"]
    book = c_dir / "alpha_x_state.json"
    state = json.loads(book.read_text(encoding="utf-8"))
    for row in state["closed_trades"]:
        row.update(funding_complete=True, funding_net_usd=0.0)
    book.write_text(json.dumps(state), encoding="utf-8")
    res_ok = compute_dual_domain_paper_drift(
        runtime_dir=rt_dir,
        venue="binance",
        lookback_days=7,
        persist=False,
        now=ref_now,
    )
    assert res_ok["crypto"]["status"] == "ALIGNED"
    assert res_ok["crypto"]["verified_trades"] == 2
    assert res_ok["crypto"]["maker_entry_ratio"] == 1.0
    assert res_ok["crypto"]["active_positions_count"] == 1
    assert res_ok["overall_status"] == "ALIGNED"
    assert _collect_all_keys(res_ok).isdisjoint(_FORBIDDEN_HEAVY_ARRAY_KEYS)

    # 2) 实际费用严重偏离模型（理论 $7.00 实付 $15.00，漂移 > 100%）-> DRIFT_ALERT
    drifted_trades = [
        {
            "symbol": "BTCUSDT",
            "side": "LONG",
            "leverage": 2,
            "notional_usd": 10_000.0,
            "exit_notional_usd": 10_000.0,
            "entry_fee_mode": "MAKER",
            "fee_usd": 15.0,
            "realized_slippage_bps": 2.0,
            "closed_utc": (ref_now - timedelta(hours=2)).isoformat(),
        }
    ]
    (c_dir / "alpha_x_state.json").write_text(
        json.dumps({
            "strategy_mode": "meta_carry_4h",
            "execution_mode": "paper",
            "equity_usd": 9_920.0,
            "current_drawdown_pct": 2.0,
            "max_drawdown_pct": 4.0,
            "started_utc": (ref_now - timedelta(days=10)).isoformat(),
            "updated_utc": ref_now.isoformat(),
            "positions": {},
            "closed_trades": drifted_trades,
            "equity_curve": [{"t": ref_now.isoformat(), "equity_usd": 9_920.0}],
        }),
        encoding="utf-8",
    )
    res_drift = compute_dual_domain_paper_drift(
        runtime_dir=rt_dir,
        venue="binance",
        lookback_days=7,
        persist=False,
        now=ref_now,
    )
    assert res_drift["crypto"]["status"] == "DRIFT_ALERT"
    assert res_drift["crypto"]["fee_drift_pct"] is not None
    assert res_drift["crypto"]["fee_drift_pct"] > 20.0
    assert res_drift["overall_status"] == "DRIFT_ALERT"
    assert res_drift["paper_only"] is True
    assert _collect_all_keys(res_drift).isdisjoint(_FORBIDDEN_HEAVY_ARRAY_KEYS)


def test_meta_carry_4h_excludes_tradfi_perps_for_cross_market_orthogonality(tmp_path: Path) -> None:
    """未显式传 symbols 时，meta_carry_4h 必须排除 QQQUSDT/SPYUSDT/NVDAUSDT 等美股永续，保持跨市场正交。"""
    cfg_path = tmp_path / "user_config.json"
    save_runtime_config(
        UserRuntimeConfig(
            venue="binance",
            execution_mode="paper",
            crypto_strategy_mode="meta_carry_4h",
            crypto_paper_capital_usd=10_000.0,
            crypto_ws_fast_mode=False,
            crypto_leverage_mode="auto",
        ),
        cfg_path,
    )
    adapter = _FakeMetaCarry4hAdapter()
    adapter.profile = ExchangeProfile(
        venue_id="binance",
        display_name="Binance Fake 4h TradFi+Crypto",
        display_name_zh="币安混合测试适配器",
        domain="crypto",
        perp_api_label="USDT-M",
        supports_perpetuals=True,
        supports_tradfi_perps=True,
        supports_options=False,
        supports_alpha_pool=False,
        supports_funding_arb=True,
        maker_fee_bps=2.0,
        taker_fee_bps=5.0,
        default_min_notional_usd=5.0,
    )
    # 故意混入高趋势美股永续合约，验证默认模式下被严格剔除出 meta_carry_4h 信号面板与开仓集合
    for eq_sym in ("QQQUSDT", "SPYUSDT", "NVDAUSDT"):
        adapter._specs[eq_sym] = {
            "p0": 500.0,
            "drift": 0.0055,
            "vol": 0.005,
            "phase": 0.2,
            "fr_pct": -0.040,
            "oi_usd": 9.0e8,
        }
        adapter._last_prices[eq_sym] = adapter._build_bars(eq_sym, limit=180)[-1].close

    res = run_alpha_x_cycle(
        venue_id="binance",
        symbols=None,
        trade_scope="all",
        capital_usd=10_000.0,
        allow_live_execution=False,
        runtime_config_path=cfg_path,
        kill_switch_path=tmp_path / "NO_KILL_SWITCH",
        adapter=adapter,
        state_path=tmp_path / "state_ortho.json",
        attribution_path=tmp_path / "attr_ortho.json",
        now=adapter.observed_at,
    )
    assert res["ok"] is True
    assert res["strategy_mode"] == "meta_carry_4h"
    tw = (res["state"].get("meta_carry_meta") or {}).get("target_weights") or {}
    assert len(tw) >= 4
    for forbidden_eq in ("QQQUSDT", "SPYUSDT", "NVDAUSDT"):
        assert forbidden_eq not in tw
        assert forbidden_eq not in (res["state"].get("positions") or {})

