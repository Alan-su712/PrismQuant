"""高弹性美股 20 股波段择时引擎（alpha_stock_swing）单元测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from quant_system.data.bars import Bar
from quant_system.strategy.alpha_stock_swing import (
    ALPHA_STOCK_UNIVERSE,
    AlphaParams,
    MarketRegime,
    StockSnapshot,
    compute_calm_bull_multiplier,
    compute_normalized_slot_weights,
    compute_stock_snapshot,
    evaluate_market_regime,
    evaluate_position_exit,
    rank_alpha_candidates,
)
from quant_system.symbol_names import cn_name


def _bars_from_closes(symbol: str, closes: list[float], vol: float = 2_000_000.0) -> list[Bar]:
    start = datetime(2025, 1, 2, 21, 0, tzinfo=timezone.utc)
    out: list[Bar] = []
    for i, c in enumerate(closes):
        o = c * 0.995
        h = c * 1.012
        l = c * 0.988
        out.append(Bar(symbol, start + timedelta(days=i), o, h, l, c, vol))
    return out


def test_universe_has_20_unique_stocks_all_with_chinese_names():
    assert len(ALPHA_STOCK_UNIVERSE) == 20
    assert len(set(ALPHA_STOCK_UNIVERSE)) == 20
    assert "SPY" not in ALPHA_STOCK_UNIVERSE and "QQQ" not in ALPHA_STOCK_UNIVERSE
    missing = [s for s in ALPHA_STOCK_UNIVERSE if not cn_name(s)]
    assert missing == [], f"Missing CN names: {missing}"


def test_market_regime_detects_bull_and_bear_crash():
    bull_closes = [100.0 * (1.003 ** i) for i in range(80)]
    bear_closes = [100.0 * (0.994 ** i) for i in range(80)]
    r_bull = evaluate_market_regime(_bars_from_closes("QQQ", bull_closes))
    r_bear = evaluate_market_regime(_bars_from_closes("QQQ", bear_closes))
    r_bear_v1 = evaluate_market_regime(
        _bars_from_closes("QQQ", bear_closes),
        params=AlphaParams(allow_bear_dip=True, bear_max_positions=2),
    )
    assert r_bull.state == "BULL_OFFENSE" and r_bull.max_positions == 3
    assert r_bear.state == "BEAR_CRASH" and r_bear.max_positions == 0
    assert r_bear_v1.state == "BEAR_CRASH" and r_bear_v1.max_positions == 2


def test_bear_crash_blocks_falling_knife_dip_reversal():
    bear_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (0.994 ** i) for i in range(80)]))
    closes = [100.0 * (1.002 ** i) for i in range(74)]
    peak = closes[-1]
    closes.extend([peak * 0.92, peak * 0.86, peak * 0.80, peak * 0.76])
    bars = _bars_from_closes("NVDA", closes)
    live_px = closes[-1] * 1.004

    # V2 默认禁接熊市下跌飞刀
    snap_v2 = compute_stock_snapshot("NVDA", bars, bear_qqq, live_price=live_px)
    assert snap_v2 is not None and snap_v2.entry_mode == "WATCH"

    # V1 兼容开关允许熊市超跌抄底
    snap_v1 = compute_stock_snapshot(
        "NVDA", bars, bear_qqq, live_price=live_px, params=AlphaParams(allow_bear_dip=True, bear_max_positions=2)
    )
    assert snap_v1 is not None and snap_v1.entry_mode == "DIP_REVERSAL"


def test_dip_reversal_buys_oversold_bounce_not_falling_knife():
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    # Uptrend followed by sharp 4-day flush (-12%)
    closes = [100.0 * (1.004 ** i) for i in range(74)]
    peak = closes[-1]
    closes.extend([peak * 0.97, peak * 0.94, peak * 0.91, peak * 0.89])
    bars = _bars_from_closes("NVDA", closes)

    # Falling knife: live price still below prev_close & prev_low -> WATCH
    snap_fall = compute_stock_snapshot("NVDA", bars, bull_qqq, live_price=closes[-1] * 0.985)
    assert snap_fall is not None and snap_fall.entry_mode == "WATCH"

    # Right-side bounce above prev_close -> DIP_REVERSAL
    snap_bounce = compute_stock_snapshot("NVDA", bars, bull_qqq, live_price=closes[-1] * 1.015)
    assert snap_bounce is not None and snap_bounce.entry_mode == "DIP_REVERSAL"
    assert snap_bounce.score >= 64.0


def test_trend_leader_ranks_strong_outperformer():
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    # Steady strong uptrend beating QQQ with moderate RSI5 (slight pullback near EMA10)
    closes = [100.0 * (1.0055 ** i) for i in range(76)]
    closes.extend([closes[-1] * 0.995, closes[-1] * 0.992, closes[-1] * 0.996, closes[-1] * 1.002])
    snap = compute_stock_snapshot("PLTR", _bars_from_closes("PLTR", closes), bull_qqq)
    assert snap is not None
    assert snap.entry_mode == "TREND_LEADER"
    assert snap.score >= 60.0

    cands = rank_alpha_candidates({"PLTR": snap}, held_symbols=set(), stopped_out=set(), llm_lights={"PLTR": "green"})
    assert [c.symbol for c in cands] == ["PLTR"]
    blocked = rank_alpha_candidates({"PLTR": snap}, held_symbols=set(), stopped_out=set(), llm_lights={"PLTR": "red"})
    assert blocked == []


def test_exits_hard_stop_trailing_stop_exhaustion_and_ai_red():
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    closes = [100.0 * (1.004 ** i) for i in range(80)]
    snap = compute_stock_snapshot("NVDA", _bars_from_closes("NVDA", closes), bull_qqq)
    assert snap is not None

    # 1. Hard stop hit
    d_hard = evaluate_position_exit(
        entry_price=100.0, high_water_mark=101.0, intraday_high=101.0, bid_price=93.0,
        snap=snap, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="green",
    )
    assert d_hard.should_exit and d_hard.exit_type == "HARD_STOP" and d_hard.stopped_out is True

    # 2. Trailing stop activates after +12% peak and locks profit on drawdown
    d_trail = evaluate_position_exit(
        entry_price=100.0, high_water_mark=115.0, intraday_high=115.0, bid_price=104.0,
        snap=snap, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="green",
    )
    assert d_trail.should_exit and d_trail.exit_type == "TRAILING_STOP" and d_trail.trailing_stop_price is not None

    # 3. Exhaustion top exit on huge gain + RSI5 >= 84 + intraday pullback
    parabolic = [100.0 * (1.002 ** i) for i in range(70)] + [115.0 * (1.028 ** k) for k in range(10)]
    snap_hot = compute_stock_snapshot("APP", _bars_from_closes("APP", parabolic), bull_qqq)
    assert snap_hot is not None and snap_hot.rsi5 >= 84.0
    d_top = evaluate_position_exit(
        entry_price=100.0, high_water_mark=130.0, intraday_high=130.0, bid_price=125.0,
        snap=snap_hot, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="green",
    )
    assert d_top.should_exit and d_top.exit_type == "EXHAUSTION_TOP"

    # 4. DeepSeek AI red light protective exit when price weakens
    d_ai = evaluate_position_exit(
        entry_price=100.0, high_water_mark=102.0, intraday_high=102.0, bid_price=98.0,
        snap=snap, entry_mode="TREND_LEADER", regime=bull_qqq, ai_light="red",
    )
    assert d_ai.should_exit and d_ai.exit_type == "AI_RED_EXIT"


def test_audit_regressions_daily_bar_cache_lock_and_journal_redaction(tmp_path: Path):
    from quant_system.broker.base import Quote
    from quant_system.broker.paper_broker import PaperBroker
    from quant_system.calendar import ET
    from quant_system.config import settings_for_strategy
    from quant_system.engine.journal import Journal
    from quant_system.engine.runner import (
        TradingRunner,
        _acquire_single_instance_lock,
        _release_single_instance_lock,
    )

    # 1. Single-instance lock prevents concurrent duplicate paper runners
    lock_file = tmp_path / "paper.lock"
    h1 = _acquire_single_instance_lock(lock_file)
    assert h1 is not None
    h2 = _acquire_single_instance_lock(lock_file)
    assert h2 is None
    _release_single_instance_lock(h1)
    h3 = _acquire_single_instance_lock(lock_file)
    assert h3 is not None
    _release_single_instance_lock(h3)

    # 2. Journal redacts accountNumber and hashValue
    j = Journal(tmp_path / "logs")
    rec = j.record("diag", {"accountNumber": "12345678", "hashValue": "ABCDEF", "safe": "ok"})
    assert rec["data"]["accountNumber"] == "[已脱敏]"
    assert rec["data"]["hashValue"] == "[已脱敏]"
    assert rec["data"]["safe"] == "ok"

    # 3. Transient daily_bars failure must NOT poison daily bar cache with []
    now = datetime(2026, 11, 23, 11, 0, tzinfo=ET)
    calls = {"n": 0}

    class _FlakyFeed:
        def quotes(self, syms):
            return {s: Quote(s, 99.9, 100.1, 100.0, now) for s in syms}

        def daily_bars(self, sym, start, end):
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("transient glitch")
            return _bars_from_closes(sym, [100.0 + i * 0.1 for i in range(60)])

    cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0)
    assert cfg.max_spread_bps == 45.0 and cfg.max_quote_age_s == 45
    runner = TradingRunner(
        mode="paper",
        broker=PaperBroker(tmp_path / "p.json", initial_capital=10_000.0, clock=lambda: now),
        market_client=_FlakyFeed(),
        settings=cfg,
        journal=j,
        status_path=tmp_path / "s.json",
        kill_switch_path=tmp_path / "K",
        alpha_state_path=tmp_path / "a.json",
        clock=lambda: now,
    )
    out1 = runner._load_daily_bars_cached(["NVDA"], now, "2026-11-23", 180)
    assert out1["NVDA"] == []
    assert ("NVDA", "2026-11-23") not in runner._daily_bars_cache
    out2 = runner._load_daily_bars_cached(["NVDA"], now, "2026-11-23", 180)
    assert len(out2["NVDA"]) > 50
    assert ("NVDA", "2026-11-23") in runner._daily_bars_cache

    # 4. PaperBroker 重复 SELL 必须扣除在途卖单，杜绝超卖
    from quant_system.broker.base import BrokerError
    from quant_system.engine.runner import format_status_line

    pb = PaperBroker(tmp_path / "p2.json", initial_capital=1000.0, clock=lambda: now)
    pb.submit_limit("NVDA", "BUY", 2.0, 100.0)
    pb.sync({"NVDA": Quote("NVDA", 99.9, 100.0, 99.95, now)})
    pb.submit_limit("NVDA", "SELL", 2.0, 105.0)
    try:
        pb.submit_limit("NVDA", "SELL", 1.0, 105.0)
        raise AssertionError("应拒绝超额重复卖单")
    except BrokerError:
        pass

    # 5. format_status_line 异常时显示具体错误原因
    line = format_status_line({
        "mode": "paper", "strategy_mode": "alpha_stock_swing", "session_open": True,
        "updated_et": "2026-11-23 12:00:00 ET", "equity": 10000.0, "cash": 10000.0,
        "positions": {}, "open_orders": [], "consecutive_errors": 5, "safe_paused": True,
        "last_error": "BrokerError: ConnectError",
    })
    assert "ConnectError" in line and "已安全暂停" in line


def test_live_vol_signal_states_and_offline_monitor(tmp_path: Path):
    import json
    from quant_system.options.live_vol_signal import LiveVolMonitor, compute_vol_signal

    calm = compute_vol_signal(15.0, 17.5, 92.0)
    assert calm.panic_level == "CALM" and calm.size_multiplier == 1.0

    elev = compute_vol_signal(23.5, 23.6, 102.0)
    assert elev.panic_level == "ELEVATED" and elev.size_multiplier == 1.0

    back_tr = compute_vol_signal(26.5, 24.5, 105.0)
    assert back_tr.panic_level == "BACKWARDATION" and back_tr.size_multiplier == 0.78

    elev_vvix = compute_vol_signal(18.0, 19.0, 118.0)
    assert elev_vvix.panic_level == "ELEVATED" and elev_vvix.size_multiplier == 1.0

    # 嘉信实时 QQQ 期权期限比优先触发倒挂保护
    back_opt = compute_vol_signal(17.0, 18.5, 95.0, qqq_opt_term_ratio=1.08, qqq_skew_25d=0.05)
    assert back_opt.panic_level == "BACKWARDATION" and back_opt.size_multiplier == 0.78 and back_opt.term_ratio == 1.08

    cache_p = tmp_path / "cboe_live_vol.json"
    cache_p.write_text(
        json.dumps({
            "vix": {"2026-11-23": 27.50},
            "vix3m": {"2026-11-23": 25.50},
            "vvix": {"2026-11-23": 117.36},
        }),
        encoding="utf-8",
    )
    mon = LiveVolMonitor(cache_path=cache_p, allow_network=False)
    sig = mon.get_signal(datetime(2026, 11, 24, 15, 0, tzinfo=timezone.utc))
    assert sig.panic_level == "BACKWARDATION" and sig.size_multiplier == 0.78
    assert mon.vix_ratio_by_day("2026-11-24")["2026-11-23"] == round(27.50 / 25.50, 4)


def test_causal_ridge_ml_strict_causality_and_short_history():
    from quant_system.strategy.alpha_ml_scorer import fit_causal_ridge_from_bars, predict_ml_score_bonus

    # 1. 短历史自动降级，绝不报错
    short_map = {"QQQ": _bars_from_closes("QQQ", [100.0 + i * 0.1 for i in range(40)])}
    short_m = fit_causal_ridge_from_bars(short_map, ("NVDA",))
    assert short_m.fitted is False

    # 2. 完整历史拟合 + 未来函数比特级防泄密测试
    syms = ("NVDA", "MU", "AVGO", "AMD", "TSLA", "META")
    bars_a: dict[str, list[Bar]] = {
        "QQQ": _bars_from_closes("QQQ", [100.0 + 0.2 * i + (i % 5) * 0.3 for i in range(160)])
    }
    for s_idx, sym in enumerate(syms):
        bars_a[sym] = _bars_from_closes(
            sym,
            [80.0 + (0.25 + 0.06 * s_idx) * i + ((i * (s_idx + 2)) % 9) * 0.8 for i in range(160)],
        )

    cutoff = datetime(2025, 5, 10, 15, 0, tzinfo=timezone.utc)
    m1 = fit_causal_ridge_from_bars(bars_a, syms, as_of=cutoff, min_samples=100)
    assert m1.fitted is True and m1.n_samples >= 100

    # 修改截止时间之后的“未来 K 线”，模型参数必须比特级完全一致
    bars_future_tampered = {}
    for sym, seq in bars_a.items():
        mutated = []
        for b in seq:
            if b.timestamp >= cutoff:
                mutated.append(Bar(b.symbol, b.timestamp, b.open * 3.0, b.high * 3.0, b.low * 3.0, b.close * 3.0, b.volume))
            else:
                mutated.append(b)
        bars_future_tampered[sym] = mutated
    m2 = fit_causal_ridge_from_bars(bars_future_tampered, syms, as_of=cutoff, min_samples=100)
    assert m1 == m2

    reg = evaluate_market_regime(bars_a["QQQ"][:120])
    snap = compute_stock_snapshot("NVDA", bars_a["NVDA"][:120], reg)
    assert snap is not None
    pred, bonus = predict_ml_score_bonus(m1, snap, reg)
    assert -15.0 <= bonus <= 15.0 and isinstance(pred, float)
    assert predict_ml_score_bonus(short_m, snap, reg) == (0.0, 0.0)


def test_vol_adaptive_weight_and_intraday_vwap_top_exit():
    from quant_system.calendar import ET
    from quant_system.strategy.alpha_stock_swing import (
        StockSnapshot,
        compute_intraday_microstructure,
        compute_normalized_slot_weights,
        compute_target_weight,
    )

    # 波动率自适应控仓：V2.1 上限 42% 兼容验证 + V3 默认上限 55% + 恐慌倒挂乘 0.78
    v21_params = AlphaParams(min_slot_weight=0.20, max_slot_weight=0.42, sizing_mode="norm_invvol")
    w_high_vol = compute_target_weight(0.33, 0.90, params=v21_params)
    w_low_vol = compute_target_weight(0.33, 0.25, params=v21_params)
    w_low_vol_v3 = compute_target_weight(0.33, 0.25)
    w_panic = compute_target_weight(0.33, 0.50, vol_size_mult=0.78, params=v21_params)
    assert w_high_vol < 0.25 and w_low_vol == 0.42 and w_low_vol_v3 == 0.55
    assert abs(w_panic - round(0.33 * 0.78, 4)) < 1e-4

    # V2.1 归一化逆波动率满仓分配（norm_invvol 向后兼容）：低波 > 中波 > 高波、上限 42%、VIX 倒挂按 0.78 缩容
    bull_qqq = evaluate_market_regime(_bars_from_closes("QQQ", [100.0 * (1.001 ** i) for i in range(80)]))
    nvda_seq = [100.0 + i * 0.15 + ((i % 4) - 1.5) * 0.9 for i in range(80)]
    base_s = compute_stock_snapshot("NVDA", _bars_from_closes("NVDA", nvda_seq), bull_qqq)
    assert base_s is not None
    cands = [
        StockSnapshot(**{**base_s.__dict__, "symbol": "LOWV", "vol20_ann": 0.35}),
        StockSnapshot(**{**base_s.__dict__, "symbol": "MIDV", "vol20_ann": 0.55}),
        StockSnapshot(**{**base_s.__dict__, "symbol": "HIV", "vol20_ann": 0.90}),
    ]
    w_norm = compute_normalized_slot_weights(
        cands, regime=bull_qqq, held_weight_ratio=0.0, vol_size_mult=1.0, params=v21_params
    )
    assert sum(w_norm.values()) >= 0.90
    assert w_norm["LOWV"] > w_norm["MIDV"] > w_norm["HIV"]
    assert w_norm["LOWV"] <= 0.42 and w_norm["HIV"] >= 0.20
    w_panic_norm = compute_normalized_slot_weights(
        cands, regime=bull_qqq, held_weight_ratio=0.0, vol_size_mult=0.78, params=v21_params
    )
    assert sum(w_panic_norm.values()) < sum(w_norm.values()) and w_panic_norm["MIDV"] < w_norm["MIDV"]
    even_cands = [StockSnapshot(**{**base_s.__dict__, "symbol": s, "vol20_ann": 0.50}) for s in ("A", "B", "C")]
    w_even_panic = compute_normalized_slot_weights(
        even_cands, regime=bull_qqq, held_weight_ratio=0.0, vol_size_mult=0.78, params=v21_params
    )
    assert sum(w_even_panic.values()) <= 0.78

    # 盘中 1 分钟冲高回落破 VWAP 放量逃顶
    day_open = datetime(2026, 11, 23, 9, 30, tzinfo=ET).astimezone(timezone.utc)
    mbars = []
    for m in range(20):
        if m < 10:
            px, vol = 101.0 + m * 0.12, 1000.0
        elif m < 15:
            px, vol = 102.2 + (m - 10) * 0.90, 1200.0
        else:
            px, vol = 105.2 - (m - 15) * 0.75, 4500.0  # 尾盘放量出货跌破 VWAP
        mbars.append(Bar("NVDA", day_open + timedelta(minutes=m), px, px + 0.2, px - 0.2, px, vol))
    live_px = 101.8
    micro = compute_intraday_microstructure(mbars, live_px)
    assert micro is not None
    assert live_px < micro.vwap and micro.peak_above_vwap >= 0.025
    assert micro.recent_vol_ratio >= 1.8 and micro.pullback_from_high >= 0.025

    snap = base_s
    dec = evaluate_position_exit(
        entry_price=90.0,
        high_water_mark=106.0,
        intraday_high=106.0,
        bid_price=live_px,
        snap=snap,
        entry_mode="TREND_LEADER",
        regime=bull_qqq,
        ai_light="green",
        micro=micro,
    )
    assert dec.should_exit is True and dec.exit_type == "INTRADAY_VWAP_TOP" and dec.stopped_out is False


def test_evolution_report_fifo_and_empty_ledger(tmp_path: Path):
    import json
    from quant_system.calendar import ET
    from quant_system.engine.evolution_report import build_evolution_report, format_evolution_summary
    from quant_system.engine.journal import Journal

    # 1. 空账本安全降级
    empty_rep = build_evolution_report(
        ledger_path=tmp_path / "missing_ledger.json",
        logs_dir=tmp_path / "missing_logs",
        save_path=tmp_path / "evo_empty.json",
    )
    assert empty_rep["n_closed_trades"] == 0 and (tmp_path / "evo_empty.json").is_file()

    # 2. FIFO 交易配对 + 按入场/出场类型精确归因
    j = Journal(tmp_path / "logs")
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=ET)
    j.record("signal", {"symbol": "NVDA", "action": "BUY", "mode": "TREND_LEADER"}, now=t0)
    j.record("order", {"order_id": "O1", "symbol": "NVDA", "side": "BUY"}, now=t0)
    j.record("signal", {"symbol": "NVDA", "action": "SELL", "exit_type": "TRAILING_STOP"}, now=t0 + timedelta(hours=24))
    j.record("order", {"order_id": "O2", "symbol": "NVDA", "side": "SELL"}, now=t0 + timedelta(hours=24))

    j.record("signal", {"symbol": "AMD", "action": "BUY", "mode": "DIP_REVERSAL"}, now=t0 + timedelta(hours=1))
    j.record("order", {"order_id": "O3", "symbol": "AMD", "side": "BUY"}, now=t0 + timedelta(hours=1))
    j.record("signal", {"symbol": "AMD", "action": "SELL", "exit_type": "HARD_STOP"}, now=t0 + timedelta(hours=5))
    j.record("order", {"order_id": "O4", "symbol": "AMD", "side": "SELL"}, now=t0 + timedelta(hours=5))

    ledger_path = tmp_path / "ledger.json"
    ledger_path.write_text(
        json.dumps({
            "initial_capital": 10000.0,
            "cash": 10150.0,
            "positions": {},
            "fills": [
                {"order_id": "O1", "symbol": "NVDA", "side": "BUY", "quantity": 10.0, "price": 100.0, "timestamp": t0.isoformat()},
                {"order_id": "O2", "symbol": "NVDA", "side": "SELL", "quantity": 10.0, "price": 120.0, "timestamp": (t0 + timedelta(hours=24)).isoformat()},
                {"order_id": "O3", "symbol": "AMD", "side": "BUY", "quantity": 10.0, "price": 100.0, "timestamp": (t0 + timedelta(hours=1)).isoformat()},
                {"order_id": "O4", "symbol": "AMD", "side": "SELL", "quantity": 10.0, "price": 95.0, "timestamp": (t0 + timedelta(hours=5)).isoformat()},
            ],
        }),
        encoding="utf-8",
    )
    rep = build_evolution_report(ledger_path=ledger_path, logs_dir=tmp_path / "logs", save_path=tmp_path / "evo.json")
    assert rep["n_closed_trades"] == 2
    assert rep["win_rate"] == 0.5
    assert rep["realized_pnl_usd"] == 150.0
    assert rep["profit_factor"] == 4.0
    assert rep["by_entry_mode"]["TREND_LEADER"]["total_pnl_usd"] == 200.0
    assert rep["by_entry_mode"]["DIP_REVERSAL"]["total_pnl_usd"] == -50.0
    assert rep["by_exit_type"]["TRAILING_STOP"]["trades"] == 1
    assert rep["by_exit_type"]["HARD_STOP"]["trades"] == 1
    summary = format_evolution_summary(rep)
    assert "TREND_LEADER" in summary and "HARD_STOP" in summary


def test_runner_v2_shadow_ml_and_rotate_pct_config(tmp_path: Path):
    import json
    from quant_system.broker.base import Quote
    from quant_system.broker.paper_broker import PaperBroker
    from quant_system.calendar import ET
    from quant_system.config import settings_for_strategy
    from quant_system.engine.journal import Journal
    from quant_system.engine.runner import TradingRunner
    from quant_system.llm.risk_filter import RiskAssessment
    from quant_system.options.live_vol_signal import LiveVolMonitor

    assert AlphaParams().rotate_rank_pct == 0.40

    now = datetime(2026, 11, 23, 11, 0, tzinfo=ET)
    cfg = settings_for_strategy("alpha_stock_swing", capital_usd=10_000.0)
    assert cfg.max_position_pct in (0.45, 0.58)
    cfg = cfg.__class__(**{**cfg.__dict__, "llm_required": False})

    class _MockFeed:
        def quotes(self, syms):
            return {s: Quote(s, 149.9, 150.1, 150.0, now) for s in syms}

        def daily_bars(self, sym, start, end):
            # 确保返回 160 根严格早于 today (2026-11-23) 的日线
            t0 = datetime(2026, 4, 1, 21, 0, tzinfo=timezone.utc)
            idx = 0 if sym == "QQQ" else (ALPHA_STOCK_UNIVERSE.index(sym) + 1)
            return [
                Bar(
                    sym,
                    t0 + timedelta(days=i),
                    100.0 + (0.2 + 0.03 * idx) * i,
                    101.0 + (0.2 + 0.03 * idx) * i,
                    99.0 + (0.2 + 0.03 * idx) * i,
                    100.5 + (0.2 + 0.03 * idx) * i + ((i * (idx + 1)) % 7) * 0.4,
                    2_000_000.0,
                )
                for i in range(160)
            ]

    class _GreenFilter:
        def needs_refresh(self, _now):
            return False

        def is_fresh(self, _now):
            return True

        def light_for(self, _sym, _now):
            return "green"

        def snapshot(self, _now):
            return {"fresh": True, "lights": {s: RiskAssessment(s, "green", "ok").__dict__ for s in cfg.universe}}

    cache_p = tmp_path / "cboe_live_vol.json"
    cache_p.write_text(json.dumps({"vix": {"2026-11-23": 20.0}, "vix3m": {"2026-11-23": 21.0}, "vvix": {"2026-11-23": 98.0}}), encoding="utf-8")

    status_p = tmp_path / "status.json"
    runner = TradingRunner(
        mode="paper",
        broker=PaperBroker(tmp_path / "ledger.json", initial_capital=10_000.0, clock=lambda: now),
        market_client=_MockFeed(),
        risk_filter=_GreenFilter(),
        settings=cfg,
        journal=Journal(tmp_path / "logs"),
        status_path=status_p,
        kill_switch_path=tmp_path / "KILL_SWITCH",
        alpha_state_path=tmp_path / "alpha_state.json",
        vol_monitor=LiveVolMonitor(cache_path=cache_p, allow_network=False),
        clock=lambda: now,
    )
    status = runner.run_cycle()
    assert status["vol_signal"]["panic_level"] == "CALM"
    assert status["ml_model"]["mode"] == "shadow"
    assert status["ml_model"]["fitted"] is True and status["ml_model"]["n_samples"] >= 300
    for sig in status["signals"].values():
        assert sig.get("ml_bonus", 0.0) == 0.0
    disk_status = json.loads(status_p.read_text(encoding="utf-8"))
    assert disk_status["vol_signal"]["source"] == "CBOE"
    assert disk_status["ml_model"]["mode"] == "shadow"


def test_v3_fast_bull_entry_and_market_regime_positional_compat():
    # 1. MarketRegime 保留原 9 个位置参数并向后兼容默认 sma200=0.0, sma200_falling=False
    legacy = MarketRegime("BULL_OFFENSE", 500.0, 495.0, 480.0, 0.04, 0.12, 3, 0.33, "ok")
    assert legacy.sma200 == 0.0 and legacy.sma200_falling is False

    # 2. V 型快速反转（上升 SMA200 上方、短暂回调使 EMA20 < EMA50，随后强劲反弹令 px >= EMA50 且 px >= EMA20）
    closes = [100.0 + 0.45 * i for i in range(215)]  # 稳定多头，SMA200 持续上升
    peak = closes[-1]
    # 12 天急跌回调，将 EMA20 拉低到 EMA50 下方，但整体仍高于 SMA200
    for k in range(1, 13):
        closes.append(peak * (1.0 - 0.012 * k))
    # 4 天 V 型强势反攻，价格站回 EMA50 与 EMA20 上方，但 EMA20 尚未金叉 EMA50
    trough = closes[-1]
    closes.extend([trough * 1.04, trough * 1.08, trough * 1.12, trough * 1.145])
    bars = _bars_from_closes("QQQ", closes)

    r_v3 = evaluate_market_regime(bars)
    assert r_v3.bench_price >= r_v3.ema50 and r_v3.bench_price >= r_v3.ema20
    assert r_v3.ema20 < r_v3.ema50
    assert r_v3.bench_price > r_v3.sma200 and r_v3.sma200_falling is False
    assert r_v3.state == "BULL_OFFENSE" and r_v3.max_positions == 3 and r_v3.target_weight == 0.33

    # 关闭 FastBull（V2.1 模式）则仍处于 CAUTIOUS
    r_v21 = evaluate_market_regime(bars, params=AlphaParams(fast_bull_entry=False))
    assert r_v21.state == "CAUTIOUS"


def test_v3_sma200_secular_bear_anti_bull_trap_guard():
    # 构造 240+ 根 K 线的长期熊市死猫跳：前期高位平台 -> 持续阴跌使 SMA200 下行 -> 短期反弹站上 EMA50 & EMA20 >= EMA50 但仍 < SMA200
    closes = [220.0 - 0.15 * i for i in range(120)]  # 220 -> 202
    closes.extend([200.0 - 0.90 * i for i in range(85)])  # 200 -> 124.4（深熊主跌）
    bottom = closes[-1]
    # 35 天熊市反弹（死猫跳）：足以让 px >= EMA50 且 EMA20 >= EMA50，但仍明显低于下行 SMA200
    closes.extend([bottom + 0.85 * i for i in range(1, 36)])
    bars = _bars_from_closes("QQQ", closes)

    r_trap = evaluate_market_regime(bars, vix_level=21.0)
    assert r_trap.bench_price >= r_trap.ema50 and r_trap.ema20 >= r_trap.ema50
    assert r_trap.bench_price < r_trap.sma200 and r_trap.sma200_falling is True
    # V3 防死猫跳诱多：降级为 CAUTIOUS（限仓 2×25%）
    assert r_trap.state == "CAUTIOUS"
    assert r_trap.max_positions == 2
    assert r_trap.target_weight == 0.25
    assert "防熊市死猫跳诱多" in r_trap.reason

    # 关闭 sma200_bull_guard（V2.1）会被诱多进入 BULL_OFFENSE
    r_v21 = evaluate_market_regime(bars, vix_level=21.0, params=AlphaParams(sma200_bull_guard=False))
    assert r_v21.state == "BULL_OFFENSE" and r_v21.max_positions == 3

    # 同场景下 VIX >= 28.0（深熊恐慌）：直接触发 BEAR_CRASH 空仓防守
    r_panic = evaluate_market_regime(bars, vix_level=29.5)
    assert r_panic.state == "BEAR_CRASH" and r_panic.max_positions == 0 and r_panic.target_weight == 0.22

    # 深熊震荡带（px < ema50 但 ema20 >= ema50，位于下行 SMA200 下方）：VIX >= 24 缩至 1 槽，VIX < 24 保持 3 槽
    mid_px = r_trap.ema50 * 0.995
    r_chop_hi_vix = evaluate_market_regime(bars, live_price=mid_px, vix_level=25.0)
    assert r_chop_hi_vix.state == "CAUTIOUS" and r_chop_hi_vix.max_positions == 1
    r_chop_lo_vix = evaluate_market_regime(bars, live_price=mid_px, vix_level=20.0)
    assert r_chop_lo_vix.state == "CAUTIOUS" and r_chop_lo_vix.max_positions == 3


def test_v3_compute_calm_bull_multiplier():
    bull_above = MarketRegime("BULL_OFFENSE", 520.0, 515.0, 500.0, 0.04, 0.12, 3, 0.33, "ok", sma200=470.0, sma200_falling=False)
    bull_below = MarketRegime("BULL_OFFENSE", 460.0, 455.0, 450.0, 0.02, 0.05, 3, 0.33, "ok", sma200=470.0, sma200_falling=False)
    bull_no200 = MarketRegime("BULL_OFFENSE", 520.0, 515.0, 500.0, 0.04, 0.12, 3, 0.33, "ok")
    cautious = MarketRegime("CAUTIOUS", 500.0, 502.0, 501.0, 0.01, 0.03, 3, 0.28, "ok", sma200=470.0, sma200_falling=False)
    bear = MarketRegime("BEAR_CRASH", 430.0, 445.0, 460.0, -0.06, -0.10, 0, 0.22, "ok", sma200=470.0, sma200_falling=True)

    # 顺风平静牛市 + allow_margin=True -> 1.35x
    assert compute_calm_bull_multiplier(bull_above, vix_level=16.5, vix_term_ratio=0.88, allow_margin=True) == 1.35
    # 默认缺省 VIX/VR (20.0, 0.92) 且 sma200==0 同样触发 1.35x
    assert compute_calm_bull_multiplier(bull_no200, allow_margin=True) == 1.35
    # allow_margin=False 严格封顶 1.0x（不加杠杆）
    assert compute_calm_bull_multiplier(bull_above, vix_level=16.5, vix_term_ratio=0.88, allow_margin=False) == 1.0
    # 期限结构倒挂 >= 1.06 最高优先级触发 0.78x 防卫（无论是否开启 margin）
    assert compute_calm_bull_multiplier(bull_above, vix_level=16.5, vix_term_ratio=1.06, allow_margin=True) == 0.78
    assert compute_calm_bull_multiplier(bull_above, vix_level=28.0, vix_term_ratio=1.12, allow_margin=False) == 0.78
    # 任一顺风条件不满足则退回 1.0x
    assert compute_calm_bull_multiplier(bull_above, vix_level=22.1, vix_term_ratio=0.88, allow_margin=True) == 1.0
    assert compute_calm_bull_multiplier(bull_above, vix_level=18.0, vix_term_ratio=0.96, allow_margin=True) == 1.0
    assert compute_calm_bull_multiplier(bull_below, vix_level=16.5, vix_term_ratio=0.88, allow_margin=True) == 1.0
    assert compute_calm_bull_multiplier(cautious, vix_level=15.0, vix_term_ratio=0.85, allow_margin=True) == 1.0
    assert compute_calm_bull_multiplier(bear, vix_level=15.0, vix_term_ratio=0.85, allow_margin=True) == 1.0


def test_v3_score_pow_vs_norm_invvol_slot_weights():
    bull = MarketRegime("BULL_OFFENSE", 520.0, 515.0, 500.0, 0.04, 0.12, 3, 0.33, "ok", sma200=470.0, sma200_falling=False)
    cautious_trap = MarketRegime("CAUTIOUS", 440.0, 435.0, 430.0, 0.03, -0.08, 2, 0.25, "防熊市死猫跳诱多", sma200=470.0, sma200_falling=True)
    nvda_seq = [100.0 + i * 0.2 for i in range(80)]
    base_s = compute_stock_snapshot("NVDA", _bars_from_closes("NVDA", nvda_seq), bull)
    assert base_s is not None

    # 故意令高分股波动更高、低分股波动更低，验证 score_pow 与 norm_invvol 的排序差异
    cands = [
        StockSnapshot(**{**base_s.__dict__, "symbol": "TOP95", "score": 95.0, "vol20_ann": 0.85}),
        StockSnapshot(**{**base_s.__dict__, "symbol": "MID72", "score": 72.0, "vol20_ann": 0.55}),
        StockSnapshot(**{**base_s.__dict__, "symbol": "LOW50", "score": 50.0, "vol20_ann": 0.32}),
    ]

    # 1. V3 默认 score_pow (1.0x 满仓)：按分数二次幂分配，且 3 轮 cap/floor 再分配后满额至 0.99
    w_v3 = compute_normalized_slot_weights(cands, regime=bull, held_weight_ratio=0.0, vol_size_mult=1.0)
    assert w_v3["TOP95"] > w_v3["MID72"] > w_v3["LOW50"]
    assert all(0.16 <= v <= 0.55 for v in w_v3.values())
    assert abs(sum(w_v3.values()) - 0.99) < 0.002

    # 2. V3 顺风 1.35x 杠杆配权：合计达 1.35，单股上限放宽至 0.55 * 1.35 = 0.7425
    w_lev = compute_normalized_slot_weights(cands, regime=bull, held_weight_ratio=0.0, vol_size_mult=1.35)
    assert w_lev["TOP95"] > w_lev["MID72"] > w_lev["LOW50"]
    assert all(0.16 <= v <= round(0.55 * 1.35, 4) + 1e-4 for v in w_lev.values())
    assert abs(sum(w_lev.values()) - 1.35) < 0.002

    # 3. 极端分数触发 cap 与 floor 同时夹紧，3 轮再分配仍精确用满预算 0.99
    extreme = [
        StockSnapshot(**{**base_s.__dict__, "symbol": "E1", "score": 99.0, "vol20_ann": 0.50}),
        StockSnapshot(**{**base_s.__dict__, "symbol": "E2", "score": 68.0, "vol20_ann": 0.50}),
        StockSnapshot(**{**base_s.__dict__, "symbol": "E3", "score": 40.0, "vol20_ann": 0.50}),
    ]
    w_ext = compute_normalized_slot_weights(extreme, regime=bull, held_weight_ratio=0.0, vol_size_mult=1.0)
    assert w_ext["E1"] == 0.55 and w_ext["E3"] >= 0.16
    assert w_ext["E1"] > w_ext["E2"] > w_ext["E3"]
    assert all(0.16 <= v <= 0.55 for v in w_ext.values())
    assert abs(sum(w_ext.values()) - 0.99) < 0.002

    # 4. 非 BULL_OFFENSE 机制（CAUTIOUS）绝不允许 vol_size_mult > 1.0 突破机制仓位预算
    w_caut = compute_normalized_slot_weights(cands[:2], regime=cautious_trap, held_weight_ratio=0.0, vol_size_mult=1.35)
    assert abs(sum(w_caut.values()) - 0.50) < 0.002

    # 5. 期限倒挂 0.78x 缩容
    w_back = compute_normalized_slot_weights(cands, regime=bull, held_weight_ratio=0.0, vol_size_mult=0.78)
    assert abs(sum(w_back.values()) - 0.78) < 0.002

    # 6. V2.1 norm_invvol 向后兼容分支：逆波动率主导，低波动 LOW50 权重最高
    v21 = AlphaParams(min_slot_weight=0.20, max_slot_weight=0.42, sizing_mode="norm_invvol")
    w_v21 = compute_normalized_slot_weights(cands, regime=bull, held_weight_ratio=0.0, vol_size_mult=1.0, params=v21)
    assert w_v21["LOW50"] > w_v21["MID72"] > w_v21["TOP95"]


def test_v3_backtests_margin_interest_deleverage_trim_and_array_parity():
    from datetime import date
    from quant_system.backtest.alpha_full_cycle_1999_backtest import (
        _regime_from_arrays,
        precompute_stock_arrays,
        simulate_full_cycle,
    )
    from quant_system.backtest.alpha_stock_swing_backtest import simulate_alpha_backtest

    # 构造 320 天严格合成行情：前 275 天平稳震荡慢牛（带自然回踩令 RSI5 健康，触发 1.35x 顺风），第 276 天起 VIX 飙升倒挂（触发 DELEVERAGE_TRIM）
    import math

    n_days = 320
    start_dt = datetime(2023, 1, 2, 21, 0, tzinfo=timezone.utc)
    dates_all = [start_dt + timedelta(days=i) for i in range(n_days)]
    qqq_c = [100.0 * (1.0006 ** i) * (1.0 + 0.004 * math.sin(i * 0.9)) for i in range(n_days)]
    bars_map = {
        "QQQ": [Bar("QQQ", dates_all[i], c * 0.999, c * 1.005, c * 0.995, c, 5_000_000.0) for i, c in enumerate(qqq_c)],
    }
    univ = ("AAA", "BBB", "CCC")
    for idx, sym in enumerate(univ):
        growth = 1.0022 + 0.0003 * idx
        bars_map[sym] = []
        for i in range(n_days):
            c = 100.0 * (growth ** i) * (1.0 + 0.012 * math.sin(i * 1.15 + idx))
            bars_map[sym].append(Bar(sym, dates_all[i], c * 0.998, c * 1.008, c * 0.992, c, 3_000_000.0))

    # 1. 验证 precompute_stock_arrays + _regime_from_arrays 与 evaluate_market_regime 完全一致
    arr_map = {s: precompute_stock_arrays(bl) for s, bl in bars_map.items()}
    p_v3 = AlphaParams()
    for check_i in (60, 210, 250, 319):
        r_ref = evaluate_market_regime(bars_map["QQQ"][: check_i + 1], vix_level=16.0, params=p_v3)
        r_arr = _regime_from_arrays(arr_map["QQQ"], check_i, vix_level=16.0, params=p_v3)
        assert r_ref.state == r_arr.state and r_ref.max_positions == r_arr.max_positions
        assert abs(r_ref.sma200 - r_arr.sma200) <= 1e-6 and r_ref.sma200_falling == r_arr.sma200_falling

    cboe_hist = {"vix": {}, "vix3m": {}}
    for i, ts in enumerate(dates_all):
        ds = ts.date().isoformat()
        if i < 275:
            cboe_hist["vix"][ds] = 15.0
            cboe_hist["vix3m"][ds] = 18.0  # ratio = 0.833 < 0.96 -> 1.35x calm bull
        else:
            cboe_hist["vix"][ds] = 27.0
            cboe_hist["vix3m"][ds] = 24.0  # ratio = 1.125 >= 1.06 -> 0.78x backwardation trim

    eval_start = dates_all[225].date()
    # 2. simulate_alpha_backtest: 0杠杆 vs 1.35x 顺风融资（含日计息与自动降杠杆）
    res_no_lev = simulate_alpha_backtest(
        bars_map, params=p_v3, universe=univ, start_date=eval_start, cost_bps=10.0,
        use_inv_vol=True, use_vix_shield=True, allow_margin=False, cboe_hist=cboe_hist,
    )
    res_lev = simulate_alpha_backtest(
        bars_map, params=p_v3, universe=univ, start_date=eval_start, cost_bps=10.0,
        use_inv_vol=True, use_vix_shield=True, allow_margin=True, margin_rate_ann=0.065, cboe_hist=cboe_hist,
    )
    assert res_no_lev["max_gross_ratio"] <= 1.01 and res_no_lev["margin_interest_usd"] == 0.0
    assert res_lev["max_gross_ratio"] > 1.15 and res_lev["max_gross_ratio"] <= 1.42
    assert res_lev["margin_interest_usd"] > 0.0
    assert res_lev["exit_counts"].get("DELEVERAGE_TRIM", 0) >= 1

    # 3. simulate_full_cycle: 同样的 0杠杆 vs 1.35x 顺风融资、日计息与自动降杠杆
    fc_no_lev = simulate_full_cycle(
        arr_map, arr_map["QQQ"], lambda _y: univ, eval_start, cboe_hist,
        params=p_v3, sizing_mode="score_pow", allow_margin=False, cost_bps=10.0,
    )
    fc_lev = simulate_full_cycle(
        arr_map, arr_map["QQQ"], lambda _y: univ, eval_start, cboe_hist,
        params=p_v3, sizing_mode="score_pow", allow_margin=True, margin_rate_ann=0.065, cost_bps=10.0,
    )
    assert fc_no_lev["max_gross_ratio"] <= 1.01 and fc_no_lev["margin_interest_usd"] == 0.0
    assert fc_lev["max_gross_ratio"] > 1.15 and fc_lev["max_gross_ratio"] <= 1.42
    assert fc_lev["margin_interest_usd"] > 0.0
    assert fc_lev["trim_events"] >= 1
    assert abs(res_lev["final_usd"] - fc_lev["final_usd"]) / max(res_lev["final_usd"], 1.0) < 0.02
