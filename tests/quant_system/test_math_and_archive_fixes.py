"""Regression tests for V5 math hardening, intraday indexing, fail-closed 8-K parsing,
NYSE Rule 7.2 / 24-7 crypto calendar, bar sanitization, and H1-H35 module archiving.
"""

from __future__ import annotations

import importlib
import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from quant_system.altdata.sec_8k_reader import (
    Filing8K,
    is_material_8k_items,
    parse_deepseek_8k_json,
    scan_8k_events,
)
from quant_system.calendar import (
    ET,
    is_crypto_symbol,
    is_market_open,
    is_trading_day,
)
from quant_system.data.bars import (
    Bar,
    filter_closed_bars,
    filter_closed_daily_bars,
    load_minute_csv,
)
from quant_system.experimental.entropic_wdro import solve_entropic_wdro_weights
from quant_system.experimental.koopman_dmd import compute_rolling_koopman_modes
from quant_system.experimental.quantum_lab_pipeline import (
    ExperimentalV45Engine,
    _clip_scalar,
    compute_live_telemetry,
    precompute_experimental_feature_bank,
)
from quant_system.experimental.rough_signature import (
    compute_rolling_rough_hurst,
    estimate_rough_hurst,
)
from quant_system.options.live_vol_signal import LiveVolMonitor
from quant_system.paths import ROOT
from quant_system.strategy.alpha_stock_swing import (
    StockSnapshot,
    compute_stock_snapshot,
    evaluate_market_regime,
)


def _make_daily_bars(symbol: str, start_day: date, closes: list[float]) -> list[Bar]:
    bars: list[Bar] = []
    cur = start_day
    idx = 0
    while idx < len(closes):
        if cur.weekday() < 5:
            c = float(closes[idx])
            bars.append(
                Bar(
                    symbol=symbol,
                    timestamp=datetime(cur.year, cur.month, cur.day, 21, 0, tzinfo=timezone.utc),
                    open=c * 0.997,
                    high=c * 1.008,
                    low=c * 0.992,
                    close=c,
                    volume=2_500_000.0,
                )
            )
            idx += 1
        cur += timedelta(days=1)
    return bars


def test_nyse_rule_7_2_saturday_new_year_and_crypto_24_7_calendar() -> None:
    # Jan 1, 2022 and Jan 1, 2028 fall on Saturday -> Friday Dec 31 MUST stay open!
    assert is_trading_day(date(2021, 12, 31)) is True
    assert is_trading_day(date(2027, 12, 31)) is True
    # Jan 1, 2023 falls on Sunday -> Monday Jan 2, 2023 is observed closed
    assert is_trading_day(date(2023, 1, 2)) is False

    sunday_dt = datetime(2026, 11, 22, 14, 0, tzinfo=ET)
    assert sunday_dt.weekday() == 6
    assert is_market_open(sunday_dt, market_track="crypto_spot") is True
    assert is_market_open(sunday_dt, market_track="us_equity") is False

    assert is_crypto_symbol("BTCUSDT") is True
    assert is_crypto_symbol("ETH-USD") is True
    assert is_crypto_symbol("SOL/USDT") is True
    assert is_crypto_symbol("NVDA") is False
    assert is_crypto_symbol("COIN") is False


def test_parse_deepseek_8k_json_balanced_extraction_and_fail_closed_yellow(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Malformed / missing / unrecognized risk_light MUST fail-closed to "yellow" (never "green")
    for bad in (
        "",
        "not json at all",
        "{broken json: 123}",
        '{"guidance": "up", "summary_cn": "缺省风险灯"}',
        '{"risk_light": "blue", "guidance": "flat", "summary_cn": "非法颜色"}',
        "[1, 2, 3]",
    ):
        res = parse_deepseek_8k_json(bad)
        assert res["risk_light"] == "yellow", f"Expected yellow for {bad!r}, got {res}"

    # Extracts first balanced {...} even when trailing {...} exists or strings contain braces
    noisy = (
        'Reasoning: see schema {"example": 1} -> wait no:\n'
        '```json\n{"risk_light": "red", "guidance": "down", "summary_cn": "重述财报 {警告}"}\n```\n'
        'Footer schema: {"risk_light": "green"}'
    )
    first_check = parse_deepseek_8k_json(
        'Prefix text {"risk_light": "red", "guidance": "down", "summary_cn": "财报重述 {重大}"} '
        'Trailing {"risk_light": "green", "guidance": "up", "summary_cn": "干扰项"}'
    )
    assert first_check["risk_light"] == "red"
    assert first_check["guidance"] == "down"
    assert "财报重述" in first_check["summary_cn"]
    assert parse_deepseek_8k_json(noisy)["risk_light"] == "yellow"  # first object has no risk_light -> yellow!

    # Materiality check: non-empty items without MATERIAL_ITEMS skips LLM calls
    assert is_material_8k_items(["9.01"]) is False
    assert is_material_8k_items(["5.07", "9.01"]) is False
    assert is_material_8k_items(["Item 2.02", "9.01"]) is True
    assert is_material_8k_items([]) is True

    llm_calls = {"n": 0}

    class _DummyDS:
        def chat(self, *_args, **_kwargs):
            llm_calls["n"] += 1

            class _Resp:
                ok = True
                content = '{"risk_light": "green", "guidance": "up", "summary_cn": "正常"}'

            return _Resp()

    monkeypatch.setattr(
        "quant_system.altdata.sec_8k_reader.fetch_recent_8k",
        lambda sym, limit=1, material_only=True: [
            Filing8K(sym, "0000000001", "acc1", "2026-11-20", ["9.01"], "d.htm", "http://x", "trivial exhibit")
        ],
    )
    monkeypatch.setattr("quant_system.llm.deepseek_client.DeepSeekClient", _DummyDS)
    out = scan_8k_events(["AAPL"], use_deepseek=True)
    assert llm_calls["n"] == 0
    assert out[0]["is_material"] is False
    assert out[0]["assessment"] is None


def test_compute_live_telemetry_ignores_unclosed_intraday_bar(tmp_path: Path) -> None:
    rng = np.random.default_rng(123)
    n_closed = 95
    start_d = date(2026, 6, 1)
    qqq_closes = list(450.0 * np.cumprod(1.0 + rng.normal(0.0008, 0.009, size=n_closed)))
    qqq_closed_bars = _make_daily_bars("QQQ", start_d, qqq_closes)
    last_closed_day = qqq_closed_bars[-1].timestamp.astimezone(ET).date()
    today_day = last_closed_day + timedelta(days=1)
    while today_day.weekday() >= 5:
        today_day += timedelta(days=1)
    intraday_now = datetime(today_day.year, today_day.month, today_day.day, 11, 30, tzinfo=ET)

    bars_clean: dict[str, list[Bar]] = {"QQQ": list(qqq_closed_bars)}
    bars_with_intraday: dict[str, list[Bar]] = {
        "QQQ": list(qqq_closed_bars)
        + [
            Bar(
                "QQQ",
                datetime(today_day.year, today_day.month, today_day.day, 15, 0, tzinfo=timezone.utc),
                300.0,
                305.0,
                250.0,
                260.0,  # Huge bogus unclosed intraday crash bar from today
                99_000_000.0,
            )
        ]
    }

    for i, sym in enumerate(("NVDA", "PLTR", "META", "AMZN")):
        sc = list((100.0 + 20.0 * i) * np.cumprod(1.0 + rng.normal(0.0012, 0.016, size=n_closed)))
        sbars = _make_daily_bars(sym, start_d, sc)
        bars_clean[sym] = list(sbars)
        bars_with_intraday[sym] = list(sbars) + [
            Bar(
                sym,
                datetime(today_day.year, today_day.month, today_day.day, 15, 0, tzinfo=timezone.utc),
                50.0,
                55.0,
                40.0,
                42.0,
                88_000_000.0,
            )
        ]

    state_clean = tmp_path / "genome_clean.json"
    state_intra = tmp_path / "genome_intra.json"

    tel_clean = compute_live_telemetry(
        bars_clean,
        bench_symbol="QQQ",
        vix_level=16.5,
        vix_term_ratio=0.91,
        state_path=state_clean,
        now=intraday_now,
    )
    tel_intra = compute_live_telemetry(
        bars_with_intraday,
        bench_symbol="QQQ",
        vix_level=16.5,
        vix_term_ratio=0.91,
        state_path=state_intra,
        now=intraday_now,
    )

    assert tel_intra["as_of_date"] == last_closed_day.isoformat()
    assert tel_intra == tel_clean
    saved_intra = json.loads(state_intra.read_text(encoding="utf-8"))
    assert saved_intra["last_processed_date"] == last_closed_day.isoformat()


def test_alpha_stock_swing_intraday_live_price_matches_eod_return_indexing() -> None:
    qqq_closes = [400.0 * (1.0015 ** i) * (1.0 + 0.003 * ((-1) ** i)) for i in range(80)]
    stk_closes = [120.0 * (1.0035 ** i) * (1.0 + 0.006 * ((i % 5) - 2)) for i in range(80)]
    qqq_bars = _make_daily_bars("QQQ", date(2026, 3, 2), qqq_closes)
    stk_bars = _make_daily_bars("NVDA", date(2026, 3, 2), stk_closes)

    reg_eod = evaluate_market_regime(qqq_bars)
    reg_live = evaluate_market_regime(qqq_bars[:-1], live_price=qqq_bars[-1].close)
    assert reg_live.ret20 == pytest.approx(reg_eod.ret20, abs=1e-12)
    assert reg_live.ret63 == pytest.approx(reg_eod.ret63, abs=1e-12)

    snap_eod = compute_stock_snapshot("NVDA", stk_bars, reg_eod)
    snap_live = compute_stock_snapshot("NVDA", stk_bars[:-1], reg_live, live_price=stk_bars[-1].close)
    assert snap_eod is not None and snap_live is not None
    assert snap_live.ret5 == pytest.approx(snap_eod.ret5, abs=1e-12)
    assert snap_live.ret20 == pytest.approx(snap_eod.ret20, abs=1e-12)
    assert snap_live.ret63 == pytest.approx(snap_eod.ret63, abs=1e-12)
    assert snap_live.rs20 == pytest.approx(snap_eod.rs20, abs=1e-12)
    assert snap_live.rs63 == pytest.approx(snap_eod.rs63, abs=1e-12)


def test_backtest_and_pit_archive_physical_count_and_path_resolution() -> None:
    backtest_dir = ROOT / "quant_system" / "backtest"
    py_files = sorted(p.name for p in backtest_dir.glob("*.py"))
    # 目录体量守卫：用于防止 backtest 目录无节制膨胀。2026-12 新增 cta_cache.py（CTA 结果缓存），
    # 属有意新增的独立职责模块，因此把上限 4 → 5；新增模块必须显式调高上限并说明职责，而不是随手堆文件。
    assert len(py_files) <= 5, f"Expected <= 5 .py files in quant_system/backtest, got {py_files}"

    mod_audit = importlib.import_module("quant_system.backtest.pit_momentum_audit")
    mod_pit = importlib.import_module("quant_system.strategy.pit_momentum")
    mod_loader = importlib.import_module("quant_system.strategy.all_us_stocks_loader")
    assert hasattr(mod_audit, "SAMPLE_END")
    assert Path(mod_audit.__file__).resolve().parent == (ROOT / "research" / "archive_audits").resolve()
    assert Path(mod_pit.__file__).resolve().parent == (ROOT / "research" / "pit_factors").resolve()
    assert Path(mod_loader.__file__).resolve().parent == (ROOT / "research" / "pit_factors").resolve()


def test_experimental_nan_guards_pit_mask_rough_ipo_koopman_and_bars_vol_expiry(tmp_path: Path) -> None:
    # 1. _clip_scalar & hurst_val NaN guards
    assert _clip_scalar(float("nan"), -3.0, 3.0) == 0.0
    assert _clip_scalar(float("inf"), 0.2, 0.8) == pytest.approx(0.5)

    eng = ExperimentalV45Engine(experimental_mode="csevo")
    eng.attach_feature_bank(
        {
            "T": 2,
            "sym_to_idx": {"NVDA": 0},
            "hermitian_impulse": np.array([[np.nan], [np.nan]]),
            "kalman_snr": np.array([[np.inf], [np.inf]]),
            "rough_hurst": np.array([[np.nan], [np.nan]]),
            "koopman_mode": np.array([[-np.inf], [-np.inf]]),
        }
    )
    dummy_snap = StockSnapshot(
        symbol="NVDA", price=100.0, prev_close=99.0, prev_low=98.0,
        ema5=99.0, ema10=98.0, ema20=97.0, ema50=95.0, atr14=2.5,
        rsi2=50.0, rsi5=55.0, z20=0.5, ret5=0.02, ret20=0.06, ret63=0.15,
        rs20=0.03, rs63=0.08, vol20_ann=0.35, vol_ratio=1.1, high20=101.0,
        dist_ema20=0.03, entry_mode="TREND_LEADER", score=75.0, reason="ok",
    )
    feats = eng._extract_basis_features({"NVDA": dummy_snap}, di=1)
    assert all(np.isfinite(v) for v in feats["NVDA"].values())

    # 2. Non-PSD correlation matrix diagonal renormalization in Entropic-WDRO
    bad_corr = np.array([[1.0, 0.95, 0.95], [0.95, 1.0, -0.95], [0.95, -0.95, 1.0]])
    assert float(np.linalg.eigvalsh(bad_corr)[0]) < 0.0
    w = solve_entropic_wdro_weights(
        np.array([80.0, 80.0, 80.0]),
        np.zeros(3),
        bad_corr,
        np.array([0.35, 0.35, 0.35]),
        budget=1.0,
        min_weight=0.10,
        max_weight=0.60,
    )
    assert float(np.sum(w)) == pytest.approx(1.0, abs=1e-9)
    assert np.all(np.isfinite(w))

    # 3. Rough Hurst pre-IPO partial window matches active-slice estimator (no zero-padding cliff)
    rng = np.random.default_rng(77)
    rets = rng.normal(0.0, 0.02, size=(70, 1))
    act = np.zeros((70, 1), dtype=bool)
    act[45:, 0] = True  # Only 25 active bars at t=69 (< window=60)
    rh = compute_rolling_rough_hurst(rets, act, window=60)
    h_exp, i_exp = estimate_rough_hurst(rets[45:, 0])
    assert rh["hurst"][69, 0] == pytest.approx(h_exp, abs=1e-12)
    assert rh["intermittency"][69, 0] == pytest.approx(i_exp, abs=1e-12)

    # 4. Koopman holds ema_ret across single inactive bar instead of resetting to 0.0
    k_rets = np.full((12, 2), 0.02, dtype=np.float64)
    k_act = np.ones((12, 2), dtype=bool)
    k_act[6, 0] = False  # Single inactive bar at t=6 for asset 0
    km = compute_rolling_koopman_modes(k_rets, k_act, window=5)
    assert np.all(np.isfinite(km["mode_signal"]))

    # 5. pit_member_mat masks active_mat in precompute_experimental_feature_bank
    d_list = [date(2024, 1, 2) + timedelta(days=i) for i in range(25)]
    qqq_arr = {"dates": d_list, "c": np.linspace(400.0, 420.0, 25)}
    arr_a = {"dates": d_list, "d2i": {d: i for i, d in enumerate(d_list)}, "c": np.linspace(100.0, 110.0, 25), "v": np.ones(25) * 1e6}
    pit_mat = np.zeros((25, 1), dtype=bool)
    pit_mat[15:, 0] = True
    fb = precompute_experimental_feature_bank({"AAA": arr_a}, qqq_arr, pit_member_mat=pit_mat)
    assert not np.any(fb["active_mat"][:15, 0])
    assert np.all(fb["active_mat"][15:, 0])

    # 6. CSV bar loader sanitization, ns/us epoch parsing, and mixed naive/aware sorting
    csv_path = tmp_path / "sample_1m.csv"
    # 2024-06-03 14:31:00 UTC = 10:31 ET (regular session): 1717425060s
    ts_us = 1_717_425_060_000_000
    ts_ns = 1_717_425_120_000_000_000
    csv_path.write_text(
        "time,open,high,low,close,volume\n"
        f"{ts_us},100.0,101.0,99.5,100.5,1000\n"
        f"{ts_ns},0.0,101.0,99.5,100.5,1000\n"       # o <= 0 -> reject
        f"{ts_ns},100.0,98.0,99.5,99.0,1000\n"        # h < l -> reject
        f"{ts_ns},nan,101.0,99.5,100.5,1000\n"        # NaN -> reject
        f"{ts_ns},100.5,102.0,100.0,101.5,1500\n",    # valid ns row!
        encoding="utf-8",
    )
    loaded = load_minute_csv(csv_path, "NVDA")
    assert len(loaded) == 2
    assert loaded[0].open == 100.0 and loaded[1].close == 101.5

    mixed = [
        Bar("NVDA", datetime(2024, 6, 3, 14, 32), 100, 101, 99, 100, 10),  # naive
        Bar("NVDA", datetime(2024, 6, 3, 14, 31, tzinfo=timezone.utc), 100, 101, 99, 100, 10),  # aware
    ]
    sorted_closed = filter_closed_bars(mixed, datetime(2024, 6, 3, 15, 0, tzinfo=timezone.utc))
    assert len(sorted_closed) == 2
    assert len(filter_closed_daily_bars(mixed, datetime(2024, 6, 4, 15, 0, tzinfo=timezone.utc))) == 1

    # 7. LiveVolMonitor 30-minute expiry of stale option surface
    vol_cache = tmp_path / "cboe.json"
    vol_cache.write_text(json.dumps({"vix": {"2026-11-23": 16.0}, "vix3m": {"2026-11-23": 18.0}, "vvix": {"2026-11-23": 90.0}}), encoding="utf-8")
    mon = LiveVolMonitor(cache_path=vol_cache, allow_network=False)
    t0 = datetime(2026, 11, 23, 10, 0, tzinfo=ET)
    mon._opt_fetched_at = t0  # noqa: SLF001
    mon._opt_term_ratio = 1.12  # noqa: SLF001
    mon._opt_skew_25d = 0.05  # noqa: SLF001
    sig_fresh = mon.get_signal(t0 + timedelta(minutes=20), allow_network=False)
    assert sig_fresh.qqq_opt_term_ratio == 1.12
    sig_expired = mon.get_signal(t0 + timedelta(minutes=31), allow_network=False)
    assert sig_expired.qqq_opt_term_ratio is None
    assert sig_expired.qqq_skew_25d is None
