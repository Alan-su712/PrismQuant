"""指标计算精度、日内趋势策略信号与严禁未来函数单元测试。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from quant_system.broker.base import Position
from quant_system.calendar import ET
from quant_system.config import Settings
from quant_system.data.bars import Bar, filter_closed_bars
from quant_system.strategy.indicators import atr, ema, rsi, session_vwap
from quant_system.strategy.intraday_trend import IntradayTrendStrategy


def _bar(ts_et: datetime, o: float, h: float, l: float, c: float, v: float = 1000.0, sym: str = "SPY") -> Bar:
    return Bar(
        symbol=sym,
        timestamp=ts_et.astimezone(timezone.utc),
        open=o,
        high=h,
        low=l,
        close=c,
        volume=v,
    )


def test_indicators_basic_math():
    vals = [10.0, 11.0, 12.0, 13.0, 14.0]
    e = ema(vals, 3)
    assert e[:2] == [None, None]
    assert abs(e[2] - 11.0) < 1e-9
    # k = 2/(3+1) = 0.5 -> 11 + 0.5*(13-11)=12, 12 + 0.5*(14-12)=13
    assert abs(e[3] - 12.0) < 1e-9
    assert abs(e[4] - 13.0) < 1e-9

    up_series = [float(100 + i) for i in range(20)]
    r = rsi(up_series, 14)
    assert r[14] == 100.0

    # 跨日 VWAP 必须在美东新交易日重置
    d1 = datetime(2026, 11, 18, 10, 0, tzinfo=ET)
    d2 = datetime(2026, 11, 19, 9, 30, tzinfo=ET)
    bars = [
        _bar(d1, 100, 100, 100, 100, 1000),
        _bar(d2, 200, 200, 200, 200, 500),
    ]
    vw = session_vwap(bars)
    assert abs(vw[0] - 100.0) < 1e-9
    assert abs(vw[1] - 200.0) < 1e-9

    a = atr([_bar(d1 + timedelta(minutes=i), 100, 102, 99, 101) for i in range(16)], 14)
    assert a[13] is not None and abs(a[13] - 3.0) < 1e-9


def _make_crossover_bars() -> tuple[list[Bar], datetime]:
    # 2026-11-19 为周四常规交易日
    start = datetime(2026, 11, 19, 9, 30, tzinfo=ET)
    bars: list[Bar] = []
    # 前 25 根微跌后走平，压低 EMA9 < EMA21
    price = 100.0
    for i in range(25):
        price = round(100.0 - i * 0.02, 4)
        bars.append(_bar(start + timedelta(minutes=i), price + 0.01, price + 0.04, price - 0.04, price, 1000.0))
    # 随后 6 根稳步拉升，制造 EMA9 上穿 EMA21 且价格站上当日 VWAP、RSI 在 50-70
    for j in range(6):
        price = round(price + 0.08, 4)
        bars.append(_bar(start + timedelta(minutes=25 + j), price - 0.03, price + 0.05, price - 0.03, price, 2000.0))
    now_et = start + timedelta(minutes=31)  # 10:01 ET，前 31 根均已收盘
    return bars, now_et


def test_strategy_entry_no_lookahead_and_exits():
    bars, now_et = _make_crossover_bars()
    strat = IntradayTrendStrategy()
    settings = Settings()

    sig = strat.evaluate(
        "SPY",
        bars,
        now_et,
        settings=settings,
        position=None,
        available_cash=100.0,
        llm_light="green",
    )
    assert sig is not None
    assert sig.action == "BUY"
    assert sig.target_notional == 60.0

    # 黄灯仓位减半
    sig_yellow = strat.evaluate(
        "SPY",
        bars,
        now_et,
        settings=settings,
        position=None,
        available_cash=100.0,
        llm_light="yellow",
    )
    assert sig_yellow is not None and sig_yellow.target_notional == 30.0

    # 加入一根尚未收盘的未来暴跌柱（timestamp == now_et），信号必须完全不受影响！
    unclosed_bar = _bar(now_et, 50.0, 50.0, 50.0, 50.0, 99999.0)
    assert len(filter_closed_bars(bars + [unclosed_bar], now_et)) == len(bars)
    sig_with_unclosed = strat.evaluate(
        "SPY",
        bars + [unclosed_bar],
        now_et,
        settings=settings,
        position=None,
        available_cash=100.0,
        llm_light="green",
    )
    assert sig_with_unclosed == sig

    # 当日止损过不再买入
    assert (
        strat.evaluate(
            "SPY",
            bars,
            now_et,
            settings=settings,
            position=None,
            available_cash=100.0,
            stopped_out_today=True,
        )
        is None
    )

    # 测试硬止损触发
    last_close = bars[-1].close
    pos_sl = Position(symbol="SPY", quantity=0.5, avg_price=last_close + 5.0)
    exit_sl = strat.evaluate("SPY", bars, now_et, settings=settings, position=pos_sl)
    assert exit_sl is not None and exit_sl.action == "SELL" and exit_sl.stopped_out is True

    # 测试 15:55 强平
    flatten_now = datetime(2026, 11, 19, 15, 55, tzinfo=ET)
    # 延长 bars 到 15:54 使其贴合常规时间
    bars_late = bars + [
        _bar(datetime(2026, 11, 19, 15, 50 + k, tzinfo=ET), last_close, last_close + 0.05, last_close - 0.05, last_close)
        for k in range(5)
    ]
    pos_ok = Position(symbol="SPY", quantity=0.5, avg_price=last_close)
    exit_flat = strat.evaluate("SPY", bars_late, flatten_now, settings=settings, position=pos_ok)
    assert exit_flat is not None and exit_flat.action == "SELL" and "平仓" in exit_flat.reason
