"""高弹性美股 20 股主动波段择时引擎（alpha_stock_swing V3，零未来函数，模拟盘进攻专用）。

核心架构（高集中度、高频跟踪、右侧抄底 + 强势龙头 + 动态逃顶 + V3 顺风加速与深熊防诱多）：
  1. 20 只高流动性高弹性美股个股池（AI/半导体 + 高贝塔成长龙头），QQQ 仅作大盘强弱与熊市盾牌基准，不买指数；
  2. 大盘机制盾牌（QQQ EMA20/EMA50 + SMA200 长期熊市防死猫跳诱多 + FastBull 极速切牛）；
  3. ScorePower(2.0) 强弱 conviction 归一化配权 + 顺风牛市 1.35x 融资加速（仅模拟盘 paper 开启，VIX 倒挂自动 0.78x 缩容）；
  4. 双入场引擎：
     - DIP_REVERSAL（抄底右侧反转）：RSI(2)/RSI(5)/Z-score 极度超卖 + 右侧止跌回升确认，避免接下跌飞刀；
     - TREND_LEADER（强势龙头启动）：相对 QQQ 强超额收益 + 多头排列 + 风险调整动量/回踩/放量突破；
  5. 六重主动逃顶与风控出场（每 60 秒实时评估，绝不被 AI 红灯拦卖）：
     - 自适应 ATR 初始紧止损（约 -4.5% ~ -8.5%）
     - 浮盈 ≥ +6% 启动吊灯移动止盈（保本以上追踪，浮盈 ≥ +18% 自动收紧锁利）
     - 浮盈 ≥ +15% + RSI(5) ≥ 84 + 冲高回落/跌破 EMA5 主动逃顶
     - 盘中放量冲高回落跌破 VWAP 主动逃顶
     - 跌破 EMA20 且 5 日转弱快切，不硬扛深熊主跌浪
     - DeepSeek AI 红灯突发暴雷且股价转弱时主动保护性卖出
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

import numpy as np

from quant_system.data.bars import Bar

ALPHA_STOCK_UNIVERSE: tuple[str, ...] = (
    # AI & 半导体高弹性核心 (9)
    "NVDA", "MU", "AVGO", "AMD", "TSM", "ARM", "ANET", "LRCX", "KLAC",
    # 高弹性成长龙头 (8)
    "TSLA", "PLTR", "APP", "COIN", "META", "NFLX", "CRWD", "GEV",
    # 科技大盘加速引擎 (3)
    "AMZN", "ORCL", "GOOGL",
)
ALPHA_BENCHMARK_SYMBOL: str = "QQQ"

# 经高原扰动收敛的 8 大正交核心参数（其余字段为结构保护常数）
CORE_PLATEAU_PARAMETERS: tuple[tuple[str, str, str], ...] = (
    ("hard_stop_max_pct", "ATR 硬止损上限", "ATR Hard-Stop Cap"),
    ("trail_activate_gain", "移动止盈激活门槛", "Trailing TP Activation"),
    ("trail_atr_mult", "吊灯ATR追踪倍数", "Chandelier ATR Mult"),
    ("score_power", "龙头配权幂次", "Leader Score Power"),
    ("cautious_target_weight", "震荡市单槽目标权重", "Cautious Slot Weight"),
    ("vix_backwardation_mult", "VIX 倒挂降仓系数", "VIX Backw. De-Risk Mult"),
    ("rotate_min_score_gap", "强弱轮动最低分差", "Rotation Min Score Gap"),
    ("min_hold_days_for_rotate", "轮动最小持有天数", "Rotation Min Hold Days"),
)


@dataclass(frozen=True)
class AlphaParams:
    max_positions: int = 3
    bull_target_weight: float = 0.33
    cautious_target_weight: float = 0.28
    bear_max_positions: int = 0
    bear_target_weight: float = 0.22
    allow_bear_dip: bool = False
    vol_target_ref: float = 0.50
    vol_min_floor: float = 0.30
    min_slot_weight: float = 0.16
    max_slot_weight: float = 0.55
    hard_stop_atr_mult: float = 2.0
    hard_stop_min_pct: float = 0.045
    hard_stop_max_pct: float = 0.085
    trail_activate_gain: float = 0.06
    trail_tight_gain: float = 0.18
    trail_atr_mult: float = 2.2
    trail_tight_atr_mult: float = 1.6
    exhaustion_gain: float = 0.15
    exhaustion_rsi5: float = 84.0
    exhaustion_pullback: float = 0.03
    bear_dip_take_profit: float = 0.065
    # 经高原扫描收敛：持仓至少 1 个完整交易周 (5D) 且分差 >= 24 才轮动换仓，消除频繁换手洼地
    rotate_min_score_gap: float = 24.0
    rotate_rank_cutoff: int = 8
    rotate_rank_pct: float = 0.40
    min_hold_days_for_rotate: int = 5
    # V3 升级参数
    sizing_mode: str = "score_pow"  # "score_pow" | "norm_invvol"
    score_power: float = 2.0
    fast_bull_entry: bool = True
    sma200_bull_guard: bool = True
    secular_bear_panic_vix: float = 28.0
    secular_bear_cautious_vix: float = 24.0
    calm_bull_leverage: float = 1.35
    calm_bull_vix_max: float = 22.0
    calm_bull_vr_max: float = 0.96
    vix_backwardation_th: float = 1.06
    vix_backwardation_mult: float = 0.78
    # V4.5 实验数学流形与自进化引擎模式 ("off" | "wdro" | "sym_evo" | "csevo")
    experimental_mode: str = "csevo"
    # 盘中战术破冰叠加（默认 False 保证历史日线回测 100% 一致；模拟盘盘中可开启防熊市全天死锁）
    intraday_pulse_overlay: bool = False


@dataclass(frozen=True)
class IntradayMicrostructure:
    """盘中 1 分钟 K 线微结构摘要（用于 VWAP 逃顶确认与抄底承接确认）。"""

    session_date: str
    vwap: float
    session_high: float
    session_low: float
    recent_vol_ratio: float
    dist_vwap: float
    peak_above_vwap: float
    pullback_from_high: float
    bounce_from_low: float
    n_bars: int


@dataclass(frozen=True)
class MarketRegime:
    state: str  # "BULL_OFFENSE" | "CAUTIOUS" | "BEAR_CRASH"
    bench_price: float
    ema20: float
    ema50: float
    ret20: float
    ret63: float
    max_positions: int
    target_weight: float
    reason: str
    sma200: float = 0.0
    sma200_falling: bool = False


@dataclass(frozen=True)
class StockSnapshot:
    symbol: str
    price: float
    prev_close: float
    prev_low: float
    ema5: float
    ema10: float
    ema20: float
    ema50: float
    atr14: float
    rsi2: float
    rsi5: float
    z20: float
    ret5: float
    ret20: float
    ret63: float
    rs20: float
    rs63: float
    vol20_ann: float
    vol_ratio: float
    high20: float
    dist_ema20: float
    entry_mode: str  # "DIP_REVERSAL" | "TREND_LEADER" | "WATCH"
    score: float
    reason: str


@dataclass(frozen=True)
class ExitDecision:
    should_exit: bool
    exit_type: str  # "" | "HARD_STOP" | "TRAILING_STOP" | "EXHAUSTION_TOP" | "BEAR_DIP_TP" | "TREND_BREAK" | "AI_RED_EXIT"
    reason: str
    stopped_out: bool
    hard_stop_price: float
    trailing_stop_price: float | None


def _ema_series(values: np.ndarray, span: int) -> np.ndarray:
    alpha = 2.0 / (span + 1.0)
    out = np.empty_like(values, dtype=float)
    out[0] = values[0]
    for i in range(1, len(values)):
        out[i] = alpha * values[i] + (1.0 - alpha) * out[i - 1]
    return out


def _rsi_wilder(closes: np.ndarray, period: int) -> float:
    if len(closes) < period + 2:
        return 50.0
    deltas = np.diff(closes[-(period * 4 + 2) :])
    gains = np.where(deltas > 0, deltas, 0.0)
    losses = np.where(deltas < 0, -deltas, 0.0)
    avg_g = float(gains[:period].mean())
    avg_l = float(losses[:period].mean())
    for g, l in zip(gains[period:], losses[period:]):
        avg_g = (avg_g * (period - 1) + float(g)) / period
        avg_l = (avg_l * (period - 1) + float(l)) / period
    if avg_l <= 1e-12:
        return 100.0 if avg_g > 1e-12 else 50.0
    rs = avg_g / avg_l
    return float(100.0 - 100.0 / (1.0 + rs))


def _atr14(highs: np.ndarray, lows: np.ndarray, closes: np.ndarray, period: int = 14) -> float:
    if len(closes) < period + 1:
        return float(closes[-1] * 0.03) if len(closes) else 0.0
    prev_c = closes[:-1]
    tr = np.maximum(
        highs[1:] - lows[1:],
        np.maximum(np.abs(highs[1:] - prev_c), np.abs(lows[1:] - prev_c)),
    )
    tail = tr[-(period * 3) :]
    val = float(tail[:period].mean())
    for x in tail[period:]:
        val = (val * (period - 1) + float(x)) / period
    return val if math.isfinite(val) and val > 0 else float(closes[-1] * 0.03)


def evaluate_market_regime(
    bench_bars: Sequence[Bar],
    *,
    live_price: float | None = None,
    vix_level: float | None = None,
    params: AlphaParams | None = None,
) -> MarketRegime:
    """用 QQQ 已收盘日线（可选叠盘中现价与 VIX）严格因果判定大盘进攻/防守/深熊防诱多机制。"""
    p = params or AlphaParams()
    closes = np.asarray([float(b.close) for b in bench_bars if b.close > 0], dtype=float)
    if len(closes) < 52:
        px = float(live_price or (closes[-1] if len(closes) else 100.0))
        sma200_short = float(np.mean(closes)) if len(closes) else px
        return MarketRegime(
            state="CAUTIOUS", bench_price=px, ema20=px, ema50=px, ret20=0.0, ret63=0.0,
            max_positions=p.max_positions, target_weight=p.cautious_target_weight,
            reason="基准日线不足 52 根，默认谨慎进攻",
            sma200=sma200_short, sma200_falling=False,
        )
    has_live = live_price is not None and math.isfinite(float(live_price)) and float(live_price) > 0
    px = float(live_price) if has_live else float(closes[-1])
    ema20 = float(_ema_series(closes, 20)[-1])
    ema50 = float(_ema_series(closes, 50)[-1])
    if has_live:
        ret20 = float(px / closes[-20] - 1.0)
        ret63 = float(px / closes[-63] - 1.0) if len(closes) >= 63 else ret20
    else:
        ret20 = float(px / closes[-21] - 1.0)
        ret63 = float(px / closes[-64] - 1.0) if len(closes) >= 64 else ret20
    sma200 = float(np.mean(closes[-200:])) if len(closes) >= 200 else float(np.mean(closes))
    sma200_falling = bool(len(closes) >= 220 and sma200 < float(np.mean(closes[-220:-20])))
    below_falling_200 = bool(p.sma200_bull_guard and len(closes) >= 200 and (px < sma200) and sma200_falling)
    vix_val = (
        float(vix_level)
        if (vix_level is not None and math.isfinite(float(vix_level)))
        else None
    )

    if (px < ema50 and ema20 < ema50) or (
        below_falling_200 and vix_val is not None and vix_val >= p.secular_bear_panic_vix
    ):
        eff_bear_pos = (
            max(2, p.bear_max_positions)
            if p.intraday_pulse_overlay
            else (p.bear_max_positions if p.allow_bear_dip else 0)
        )
        if not (px < ema50 and ema20 < ema50):
            bear_msg = (
                f"深熊恐慌盾牌：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})<下行SMA200({sma200:.1f})且VIX={vix_val:.1f}≥{p.secular_bear_panic_vix:.0f}，"
                "空仓防守、防熊市死猫跳诱多"
            )
        else:
            bear_msg = (
                f"熊市防御：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})<EMA50({ema50:.1f})且均线空头，禁追高，仅狙击极值超跌"
                if p.allow_bear_dip
                else f"熊市盾牌：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})<EMA50({ema50:.1f})且均线空头，空仓防守、绝不接下跌飞刀"
            )
        return MarketRegime(
            state="BEAR_CRASH", bench_price=px, ema20=ema20, ema50=ema50, ret20=ret20, ret63=ret63,
            max_positions=eff_bear_pos, target_weight=p.bear_target_weight,
            reason=bear_msg,
            sma200=sma200, sma200_falling=sma200_falling,
        )

    if px >= ema50 and (ema20 >= ema50 or (p.fast_bull_entry and not below_falling_200 and px >= ema20)):
        if below_falling_200:
            c_slots = min(2, p.max_positions)
            return MarketRegime(
                state="CAUTIOUS", bench_price=px, ema20=ema20, ema50=ema50, ret20=ret20, ret63=ret63,
                max_positions=c_slots, target_weight=0.25,
                reason=(
                    f"熊市反弹防诱多：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})虽站上EMA50({ema50:.1f})但仍位于下行SMA200({sma200:.1f})下方，"
                    f"防熊市死猫跳诱多，降级谨慎（最多 {c_slots} 槽×25%）"
                ),
                sma200=sma200, sma200_falling=sma200_falling,
            )
        fast_tag = "（FastBull极速切牛）" if ema20 < ema50 else ""
        return MarketRegime(
            state="BULL_OFFENSE", bench_price=px, ema20=ema20, ema50=ema50, ret20=ret20, ret63=ret63,
            max_positions=p.max_positions, target_weight=p.bull_target_weight,
            reason=f"牛市全攻{fast_tag}：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})站稳EMA20/EMA50多头，{p.max_positions} 槽满火力狙击",
            sma200=sma200, sma200_falling=sma200_falling,
        )

    c_slots = (
        1
        if (below_falling_200 and vix_val is not None and vix_val >= p.secular_bear_cautious_vix)
        else p.max_positions
    )
    if c_slots < p.max_positions:
        c_reason = (
            f"深熊震荡限仓：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})<下行SMA200({sma200:.1f})且VIX={vix_val:.1f}≥{p.secular_bear_cautious_vix:.0f}，"
            "缩减至 1 槽轻仓试探"
        )
    else:
        c_reason = f"震荡过渡：{ALPHA_BENCHMARK_SYMBOL}({px:.1f})处于EMA20/EMA50分歧带，精选超跌反转与强龙头"
    return MarketRegime(
        state="CAUTIOUS", bench_price=px, ema20=ema20, ema50=ema50, ret20=ret20, ret63=ret63,
        max_positions=c_slots, target_weight=p.cautious_target_weight,
        reason=c_reason,
        sma200=sma200, sma200_falling=sma200_falling,
    )


def compute_calm_bull_multiplier(
    regime: MarketRegime,
    *,
    vix_level: float | None = None,
    vix_term_ratio: float | None = None,
    allow_margin: bool = False,
    params: AlphaParams | None = None,
) -> float:
    """计算目标总仓位倍数：期限倒挂 0.78× 防卫、平静牛市顺风 1.35×（仅 allow_margin=True）、其余 1.0×。"""
    p = params or AlphaParams()
    vr = (
        float(vix_term_ratio)
        if (vix_term_ratio is not None and math.isfinite(float(vix_term_ratio)) and float(vix_term_ratio) > 0.0)
        else 0.92
    )
    vx = (
        float(vix_level)
        if (vix_level is not None and math.isfinite(float(vix_level)) and float(vix_level) > 0.0)
        else 20.0
    )
    if vr >= p.vix_backwardation_th:
        return round(float(p.vix_backwardation_mult), 4)
    above_200 = (regime.sma200 <= 0.0) or (regime.bench_price >= regime.sma200)
    if (
        allow_margin
        and p.calm_bull_leverage > 1.0
        and regime.state == "BULL_OFFENSE"
        and above_200
        and vx <= p.calm_bull_vix_max
        and vr < p.calm_bull_vr_max
    ):
        return round(float(p.calm_bull_leverage), 4)
    return 1.0


def compute_stock_snapshot(
    symbol: str,
    closed_bars: Sequence[Bar],
    regime: MarketRegime,
    *,
    live_price: float | None = None,
    intraday_open: float | None = None,
    params: AlphaParams | None = None,
    ml_bonus: float = 0.0,
) -> StockSnapshot | None:
    """严格因果计算单只美股的技术指标、入场模式（抄底反转 / 强趋势龙头 / 观望）与 0–100 综合分。"""
    p = params or AlphaParams()
    bars = [b for b in closed_bars if b.close > 0 and b.high >= b.low > 0]
    if len(bars) < 52:
        return None
    closes = np.asarray([float(b.close) for b in bars], dtype=float)
    opens = np.asarray([float(b.open) for b in bars], dtype=float)
    highs = np.asarray([float(b.high) for b in bars], dtype=float)
    lows = np.asarray([float(b.low) for b in bars], dtype=float)
    vols = np.asarray([max(0.0, float(b.volume)) for b in bars], dtype=float)

    prev_close = float(closes[-1])
    prev_low = float(lows[-1])
    has_live = live_price is not None and math.isfinite(float(live_price)) and float(live_price) > 0
    px = float(live_price) if has_live else prev_close

    # 拼入当前价用于 RSI/Z-score 瞬时读数（不修改历史柱序列，且盘中只用现价）
    series_for_osc = np.append(closes, px) if has_live else closes
    ema5 = float(_ema_series(closes, 5)[-1])
    ema10 = float(_ema_series(closes, 10)[-1])
    ema20 = float(_ema_series(closes, 20)[-1])
    ema50 = float(_ema_series(closes, 50)[-1])
    atr14 = _atr14(highs, lows, closes, 14)

    rsi2 = _rsi_wilder(series_for_osc, 2)
    rsi5 = _rsi_wilder(series_for_osc, 5)
    sma20 = float(closes[-20:].mean())
    std20 = float(closes[-20:].std(ddof=1))
    z20 = float((px - sma20) / max(std20, px * 0.005))

    if has_live:
        ret5 = float(px / closes[-5] - 1.0)
        ret20 = float(px / closes[-20] - 1.0)
        ret63 = float(px / closes[-63] - 1.0) if len(closes) >= 63 else ret20
    else:
        ret5 = float(px / closes[-6] - 1.0)
        ret20 = float(px / closes[-21] - 1.0)
        ret63 = float(px / closes[-64] - 1.0) if len(closes) >= 64 else ret20
    rs20 = ret20 - regime.ret20
    rs63 = ret63 - regime.ret63

    daily_rets = closes[-21:][1:] / closes[-21:][:-1] - 1.0
    vol20_ann = float(np.std(daily_rets, ddof=1) * math.sqrt(252.0)) if len(daily_rets) >= 5 else 0.35
    avg_vol20 = float(vols[-20:].mean())
    vol_ratio = float(vols[-1] / avg_vol20) if avg_vol20 > 1.0 else 1.0
    high20 = float(highs[-20:].max())
    dist_ema20 = float(px / ema20 - 1.0)

    # 右侧企稳确认：盘中现价高于昨收或相对日内开盘/昨低回升；EOD 回测时用当日收阳或下影线收回确认
    if live_price is not None and live_price > 0:
        right_side_ok = (px >= prev_close * 1.002) or (
            intraday_open is not None and intraday_open > 0 and px >= intraday_open * 1.004
        ) or (px >= prev_low * 1.015)
    else:
        bar_range = max(highs[-1] - lows[-1], 1e-6)
        close_pos = (closes[-1] - lows[-1]) / bar_range
        right_side_ok = (closes[-1] > opens[-1]) or (close_pos >= 0.55) or (
            len(closes) >= 2 and closes[-1] >= closes[-2] * 1.003
        )

    entry_mode = "WATCH"
    score = 40.0 + float(np.clip(rs20 * 80.0, -25.0, 25.0))
    reason = f"观望 RS20={rs20:+.1%} RSI5={rsi5:.0f} Z20={z20:+.2f}"

    # 模式 A：极值超跌 + 右侧止跌反转（V2 在熊市默认关闭接飞刀通道；V1 可通过 allow_bear_dip=True 启用对照）
    is_bear = regime.state == "BEAR_CRASH"
    allow_dip = (not is_bear) or p.allow_bear_dip
    oversold = (rsi2 <= 10.0 and z20 <= -1.9) if is_bear else (rsi2 <= 18.0 or rsi5 <= 28.0 or z20 <= -1.55)
    not_broken = (px >= 0.72 * ema50) if is_bear else (px >= 0.85 * ema50)
    if allow_dip and oversold and not_broken and right_side_ok:
        entry_mode = "DIP_REVERSAL"
        score = (
            64.0
            + float(np.clip((25.0 - rsi2) * 0.85, 0.0, 20.0))
            + float(np.clip((-z20 - 1.0) * 10.0, 0.0, 14.0))
            + float(np.clip(rs63 * 22.0, -8.0, 10.0))
        )
        score = float(np.clip(score, 0.0, 100.0))
        reason = f"抄底反转(右)：RSI2={rsi2:.0f} Z20={z20:+.2f} 止跌企稳，RS63={rs63:+.1%}"

    # 模式 B：强势龙头主升浪 / 缩量回踩 / 放量突破（非熊市启用，或开启盘中战术破冰时允许逆势日内领涨股出击）
    elif (not is_bear) or (
        p.intraday_pulse_overlay
        and has_live
        and rs20 >= 0.04
        and px >= prev_close * 1.003
        and (intraday_open is None or intraday_open <= 0 or px >= intraday_open * 1.001)
    ):
        rs_gate = 0.04 if regime.state in {"CAUTIOUS", "BEAR_CRASH"} else 0.01
        trend_ok = (
            ((px > ema20) and (ema20 > ema50) and (rs20 >= rs_gate) and (rs63 >= -0.02))
            if not is_bear
            else ((px > ema10 or px >= prev_close * 1.006) and (rs20 >= rs_gate))
        )
        if regime.state == "CAUTIOUS":
            trend_ok = trend_ok and (px > ema10)
        not_overheated = (rsi5 <= 82.0) and (dist_ema20 <= 0.22)
        if trend_ok and not_overheated:
            entry_mode = "TREND_LEADER"
            mom_sharpe = ret63 / max(vol20_ann, 0.22)
            breakout_bonus = 9.0 if (px >= high20 * 0.985 and vol_ratio >= 1.10) else 0.0
            pullback_bonus = 8.0 if (-0.018 <= (px / ema10 - 1.0) <= 0.025 and rsi5 <= 62.0) else 0.0
            score = (
                52.0
                + float(np.clip(mom_sharpe * 18.0, -12.0, 26.0))
                + float(np.clip(rs20 * 110.0, -8.0, 18.0))
                + breakout_bonus
                + pullback_bonus
            )
            score = float(np.clip(score, 0.0, 100.0))
            sub_tag = "突破放量" if breakout_bonus > 0 else ("回踩起涨" if pullback_bonus > 0 else "主升龙头")
            reason = f"趋势{sub_tag}：RS20={rs20:+.1%} 63日={ret63:+.1%} RSI5={rsi5:.0f} 量比={vol_ratio:.2f}"
        elif rsi5 >= 83.0 or dist_ema20 > 0.22:
            reason = f"高位过热观望：RSI5={rsi5:.0f} 偏离EMA20={dist_ema20:+.1%}"

    if math.isfinite(ml_bonus) and abs(ml_bonus) > 1e-9:
        score = float(np.clip(score + float(ml_bonus), 0.0, 100.0))
        if abs(ml_bonus) >= 0.5:
            reason = f"{reason} ML{ml_bonus:+.1f}"

    return StockSnapshot(
        symbol=symbol.upper(),
        price=round(px, 4),
        prev_close=round(prev_close, 4),
        prev_low=round(prev_low, 4),
        ema5=round(ema5, 4),
        ema10=round(ema10, 4),
        ema20=round(ema20, 4),
        ema50=round(ema50, 4),
        atr14=round(atr14, 4),
        rsi2=round(rsi2, 2),
        rsi5=round(rsi5, 2),
        z20=round(z20, 3),
        ret5=round(ret5, 4),
        ret20=round(ret20, 4),
        ret63=round(ret63, 4),
        rs20=round(rs20, 4),
        rs63=round(rs63, 4),
        vol20_ann=round(vol20_ann, 4),
        vol_ratio=round(vol_ratio, 3),
        high20=round(high20, 4),
        dist_ema20=round(dist_ema20, 4),
        entry_mode=entry_mode,
        score=round(score, 1),
        reason=reason,
    )


def compute_intraday_microstructure(
    minute_bars: Sequence[Bar],
    live_price: float | None = None,
) -> IntradayMicrostructure | None:
    """从最近一个美东交易日的已收盘 1 分钟 K 线提取实时 VWAP 与盘中量价承接/出货特征。"""
    from quant_system.calendar import ET

    valid = [b for b in minute_bars if b.close > 0 and b.high >= b.low > 0]
    if len(valid) < 5:
        return None
    latest_day = max(b.timestamp.astimezone(ET).date() for b in valid)
    day_bars = sorted(
        (b for b in valid if b.timestamp.astimezone(ET).date() == latest_day),
        key=lambda b: b.timestamp,
    )
    if len(day_bars) < 5:
        return None

    tot_vol = sum(max(0.0, float(b.volume)) for b in day_bars)
    if tot_vol > 0.0:
        vwap = sum(((b.high + b.low + b.close) / 3.0) * max(0.0, float(b.volume)) for b in day_bars) / tot_vol
    else:
        vwap = float(np.mean([float(b.close) for b in day_bars]))
    if not (math.isfinite(vwap) and vwap > 0.0):
        return None

    eff_px = float(live_price) if (live_price is not None and math.isfinite(live_price) and live_price > 0.0) else float(day_bars[-1].close)
    session_high = max(max(float(b.high) for b in day_bars), eff_px)
    session_low = min(min(float(b.low) for b in day_bars), eff_px)
    if len(day_bars) >= 6:
        recent_v = float(np.mean([max(0.0, float(b.volume)) for b in day_bars[-3:]]))
        earlier_v = float(np.mean([max(0.0, float(b.volume)) for b in day_bars[:-3]]))
        recent_vol_ratio = recent_v / max(earlier_v, 1.0)
    else:
        recent_vol_ratio = 1.0

    return IntradayMicrostructure(
        session_date=latest_day.isoformat(),
        vwap=round(vwap, 4),
        session_high=round(session_high, 4),
        session_low=round(session_low, 4),
        recent_vol_ratio=round(recent_vol_ratio, 3),
        dist_vwap=round(eff_px / vwap - 1.0, 5),
        peak_above_vwap=round(session_high / vwap - 1.0, 5),
        pullback_from_high=round(max(0.0, 1.0 - eff_px / max(session_high, 1e-6)), 5),
        bounce_from_low=round(max(0.0, eff_px / max(session_low, 1e-6) - 1.0), 5),
        n_bars=len(day_bars),
    )


def compute_target_weight(
    base_weight: float,
    vol20_ann: float,
    *,
    vol_size_mult: float = 1.0,
    params: AlphaParams | None = None,
) -> float:
    """波动率自适应仓位权重 + 期权恐慌缩放；始终受限于单标的上界 max_slot_weight。"""
    p = params or AlphaParams()
    eff_vol = max(
        float(vol20_ann) if (math.isfinite(vol20_ann) and vol20_ann > 0.0) else p.vol_target_ref,
        p.vol_min_floor,
    )
    raw = float(base_weight) * (p.vol_target_ref / eff_vol) * float(vol_size_mult)
    return round(min(p.max_slot_weight, max(p.min_slot_weight, raw)), 4)


def compute_normalized_slot_weights(
    candidates: Sequence[StockSnapshot],
    *,
    regime: MarketRegime,
    held_weight_ratio: float = 0.0,
    vol_size_mult: float = 1.0,
    params: AlphaParams | None = None,
) -> dict[str, float]:
    """按 V3 强弱 conviction (`score_pow`) 或 V2.1 逆波动率 (`norm_invvol`) 归一化分配剩余可用仓位。"""
    if not candidates or regime.max_positions <= 0 or vol_size_mult <= 0.0:
        return {}
    p = params or AlphaParams()
    if p.sizing_mode == "norm_invvol":
        target_tot = min(0.99, float(regime.target_weight) * int(regime.max_positions) * float(vol_size_mult))
        rem = max(0.0, target_tot - max(0.0, float(held_weight_ratio)))
        if rem <= 1e-6:
            return {}
        raw_inv = [
            1.0
            / max(
                float(c.vol20_ann) if (math.isfinite(c.vol20_ann) and c.vol20_ann > 0.0) else p.vol_target_ref,
                p.vol_min_floor,
            )
            for c in candidates
        ]
        tot_inv = sum(raw_inv)
        if tot_inv <= 1e-12:
            return {}
        eff_min = min(p.min_slot_weight, rem / len(candidates))
        return {
            c.symbol: round(min(p.max_slot_weight, max(eff_min, rem * (r / tot_inv))), 4)
            for c, r in zip(candidates, raw_inv)
        }

    # V3 默认：ScorePower conviction 加权 + 3 轮 cap/floor 再分配
    if regime.state == "BULL_OFFENSE":
        target_tot = float(vol_size_mult) if vol_size_mult > 1.0 else min(0.99, float(vol_size_mult))
    else:
        target_tot = min(0.99, float(regime.target_weight) * int(regime.max_positions) * min(1.0, float(vol_size_mult)))
    budget = max(0.0, target_tot - max(0.0, float(held_weight_ratio)))
    if budget <= 1e-6:
        return {}
    raw = [max(1.0, float(c.score) - 35.0) ** p.score_power for c in candidates]
    tot_raw = sum(raw)
    if tot_raw <= 1e-12:
        return {}
    cap = float(p.max_slot_weight) * max(1.0, float(vol_size_mult))
    fl = min(float(p.min_slot_weight), budget / len(candidates), cap)
    weights = [budget * (r / tot_raw) for r in raw]
    for _ in range(3):
        weights = [min(cap, max(fl, x)) for x in weights]
        diff = budget - sum(weights)
        if abs(diff) <= 1e-9:
            break
        if diff > 0.0:
            free = [i for i, x in enumerate(weights) if x < cap - 1e-9]
            if not free:
                break
            free_raw = sum(raw[i] for i in free)
            if free_raw <= 1e-12:
                add_each = diff / len(free)
                for i in free:
                    weights[i] += add_each
            else:
                for i in free:
                    weights[i] += diff * (raw[i] / free_raw)
        else:
            free = [i for i, x in enumerate(weights) if x > fl + 1e-9]
            if not free:
                break
            free_slack = sum(weights[i] - fl for i in free)
            if free_slack <= 1e-12:
                break
            for i in free:
                weights[i] -= (-diff) * ((weights[i] - fl) / free_slack)
    weights = [min(cap, max(fl, x)) for x in weights]
    return {c.symbol: round(w, 4) for c, w in zip(candidates, weights)}


def compute_stop_levels(
    entry_price: float,
    high_water_mark: float,
    atr14: float,
    *,
    params: AlphaParams | None = None,
) -> tuple[float, float | None]:
    """计算实时初始硬止损价与吊灯移动止盈价（供出场判定与看板展示）。"""
    p = params or AlphaParams()
    if entry_price <= 0:
        return 0.0, None
    eff_atr = atr14 if (math.isfinite(atr14) and atr14 > 0) else entry_price * 0.03
    hard_dist = min(p.hard_stop_max_pct * entry_price, max(p.hard_stop_min_pct * entry_price, p.hard_stop_atr_mult * eff_atr))
    hard_stop = round(max(0.01, entry_price - hard_dist), 2)

    hwm = max(entry_price, high_water_mark)
    peak_gain = hwm / entry_price - 1.0
    if peak_gain < p.trail_activate_gain:
        return hard_stop, None
    if peak_gain >= p.trail_tight_gain:
        t_dist = min(0.08 * hwm, max(0.045 * hwm, p.trail_tight_atr_mult * eff_atr))
    else:
        t_dist = min(0.10 * hwm, max(0.055 * hwm, p.trail_atr_mult * eff_atr))
    trailing = round(max(entry_price * 1.005, hwm - t_dist), 2)
    return hard_stop, trailing


def evaluate_position_exit(
    *,
    entry_price: float,
    high_water_mark: float,
    intraday_high: float,
    bid_price: float,
    snap: StockSnapshot | None,
    entry_mode: str,
    regime: MarketRegime,
    ai_light: str = "green",
    params: AlphaParams | None = None,
    micro: IntradayMicrostructure | None = None,
) -> ExitDecision:
    """六重主动逃顶与风控出场判定（出场永远优先，绝不被 AI 红灯拦卖）。"""
    p = params or AlphaParams()
    atr_val = snap.atr14 if snap is not None else entry_price * 0.03
    hard_stop, trailing_stop = compute_stop_levels(entry_price, high_water_mark, atr_val, params=p)

    if bid_price <= 0 or entry_price <= 0:
        return ExitDecision(False, "", "", False, hard_stop, trailing_stop)

    hwm = max(entry_price, high_water_mark, bid_price)
    peak_gain = hwm / entry_price - 1.0
    cur_gain = bid_price / entry_price - 1.0

    # 1. 自适应硬止损
    if bid_price <= hard_stop:
        return ExitDecision(
            True, "HARD_STOP",
            f"触发紧止损：现价 ${bid_price:.2f} ≤ 止损线 ${hard_stop:.2f}（盈亏 {cur_gain:+.1%}）",
            True, hard_stop, trailing_stop,
        )

    # 2. 吊灯移动止盈（防利润大幅回吐）
    if trailing_stop is not None and bid_price <= trailing_stop:
        return ExitDecision(
            True, "TRAILING_STOP",
            f"触发移动止盈：高点 ${hwm:.2f}({peak_gain:+.1%}) 回撤至 ${bid_price:.2f} ≤ 追踪线 ${trailing_stop:.2f}",
            False, hard_stop, trailing_stop,
        )

    # 3. 熊市抄底快进快出止盈
    if regime.state == "BEAR_CRASH" and entry_mode == "DIP_REVERSAL" and cur_gain >= p.bear_dip_take_profit:
        return ExitDecision(
            True, "BEAR_DIP_TP",
            f"熊市超跌反弹快跑止盈：浮盈 {cur_gain:+.1%} 落袋为安",
            False, hard_stop, trailing_stop,
        )

    # 4. 高位极端超买冲高回落逃顶
    if snap is not None and peak_gain >= p.exhaustion_gain and snap.rsi5 >= p.exhaustion_rsi5:
        day_hi = max(intraday_high, bid_price)
        if bid_price <= day_hi * (1.0 - p.exhaustion_pullback) or bid_price < snap.ema5:
            return ExitDecision(
                True, "EXHAUSTION_TOP",
                f"高位动能衰竭逃顶：RSI5={snap.rsi5:.0f} 浮盈 {cur_gain:+.1%} 跌破短期均线/回落，锁定收益",
                False, hard_stop, trailing_stop,
            )

    # 4b. 盘中冲高放量跌破分时均价 (VWAP) 主动逃顶（跌前先抛）
    if (
        micro is not None
        and cur_gain >= 0.10
        and micro.peak_above_vwap >= 0.025
        and micro.recent_vol_ratio >= 1.8
        and bid_price < micro.vwap
        and micro.pullback_from_high >= 0.025
    ):
        return ExitDecision(
            True, "INTRADAY_VWAP_TOP",
            (
                f"盘中冲高跌破VWAP放量逃顶：浮盈 {cur_gain:+.1%}，"
                f"跌破分时均价 ${micro.vwap:.2f} 且自日高回落 {micro.pullback_from_high:.1%}（量比 {micro.recent_vol_ratio:.1f}）"
            ),
            False, hard_stop, trailing_stop,
        )

    # 5. 趋势破位快切（不扛主跌浪）
    if snap is not None and bid_price < snap.ema20 and snap.ret5 <= -0.045 and snap.rs20 < -0.02:
        return ExitDecision(
            True, "TREND_BREAK",
            f"趋势破位快切：跌破EMA20(${snap.ema20:.2f})且5日{snap.ret5:+.1%}跑输大盘",
            False, hard_stop, trailing_stop,
        )

    # 6. DeepSeek AI 突发暴雷红灯保护性逃生
    if ai_light == "red" and (cur_gain <= -0.015 or bid_price <= hwm * 0.975):
        return ExitDecision(
            True, "AI_RED_EXIT",
            f"AI红灯突发利空保护：现价转弱({cur_gain:+.1%})主动规避暴雷",
            True, hard_stop, trailing_stop,
        )

    return ExitDecision(False, "", "", False, hard_stop, trailing_stop)


def rank_alpha_candidates(
    snapshots: Mapping[str, StockSnapshot],
    *,
    held_symbols: set[str],
    stopped_out: set[str],
    llm_lights: Mapping[str, str],
) -> list[StockSnapshot]:
    """筛选并按综合分降序排列可开仓的强势/抄底个股。"""
    cands: list[StockSnapshot] = []
    for sym, snap in snapshots.items():
        if sym in held_symbols or sym in stopped_out:
            continue
        if snap.entry_mode not in {"DIP_REVERSAL", "TREND_LEADER"}:
            continue
        if llm_lights.get(sym, "missing") == "red":
            continue
        cands.append(snap)
    cands.sort(key=lambda s: (-s.score, -s.rs20, s.symbol))
    return cands
