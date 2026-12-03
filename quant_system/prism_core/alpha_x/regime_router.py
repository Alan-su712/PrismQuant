"""PrismCore Alpha-X 五体制自适应信号路由器（微结构脉冲狙击 / 挤压突破 / 清算回归 / 极端费率反转 / 震荡市强制空仓）。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from quant_system.prism_core.alpha_x.feature_bus import MultiTimeframeFeatures


@dataclass(frozen=True)
class AlphaXSignal:
    """Alpha-X 标准化双向执行指令（含体制标签、挂单价、服务端止损与目标盈亏比）。"""

    symbol: str
    venue_id: str
    regime: str  # "PRECISION_MICRO_SNIPE" | "SQUEEZE_BREAKOUT" | "LIQUIDATION_REVERSION" | "FUNDING_REVERSAL" | "CHOP_NO_TRADE"
    action: str  # "LONG" | "SHORT" | "HOLD"
    conviction: float  # 0..100
    expected_rr: float  # 预期盈亏比 (Reward / Risk)
    entry_price: float
    maker_limit_price: float
    stop_price: float
    take_profit_price: float
    stop_dist_pct: float
    recommended_leverage: int
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def route_regime_signal(
    feat: MultiTimeframeFeatures,
    *,
    risk_profile: str = "standard",
    llm_catalyst_bias: float = 0.0,  # [-1.0, +1.0] 异步宏观叙事修正
    llm_veto: bool = False,
) -> AlphaXSignal:
    """根据五体制判别矩阵输出高盈亏比信号；震荡市强过滤，杜绝手续费磨损。"""
    mark = float(feat.mark_price)
    if mark <= 0.0 or llm_veto or feat.l2_spread_bps > 22.0:
        reason = "LLM 事件否决或盘口流动性点差超限" if mark > 0 else "行情价缺失"
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="CHOP_NO_TRADE",
            action="HOLD",
            conviction=0.0,
            expected_rr=0.0,
            entry_price=mark,
            maker_limit_price=mark,
            stop_price=0.0,
            take_profit_price=0.0,
            stop_dist_pct=0.0,
            recommended_leverage=3,
            rationale=reason,
        )

    is_micro = str(risk_profile).lower() == "micro_challenge"
    atr15 = max(0.35, min(5.0, float(feat.atr_15m_pct)))
    atr1h = max(0.60, min(7.0, float(feat.atr_1h_pct)))
    cat_boost = max(-1.0, min(1.0, float(llm_catalyst_bias))) * 10.0

    # --- 体制 0：高倍微结构脉冲狙击 (PRECISION_MICRO_SNIPE) ---
    # 极窄点差 (<=8.5bps) + 低波动紧挤压 (ATR15m<=0.55%) + 高路径效率 (KER>=0.34) + 多周期趋势/CVD/L2 强共振
    # 紧致止损 0.48%..0.82% 天然满足 30x/40x 逐仓 >= 2.2x 强平安全垫，提升保证金周转率而不放大净值单笔风险
    micro_clean = (
        float(feat.l2_spread_bps) <= 8.5
        and float(feat.atr_15m_pct) <= 0.55
        and float(feat.ker_15m) >= 0.34
        and float(feat.squeeze_ratio) <= 0.96
    )
    if micro_clean:
        if (
            feat.trend_4h_bias >= 0.14
            and feat.trend_1h_bias >= 0.14
            and feat.taker_cvd_ratio >= 1.12
            and feat.l2_imbalance >= 0.12
            and feat.breakout_z_15m >= 0.25
        ):
            stop_pct = max(0.48, min(0.82, max(0.25, float(feat.atr_15m_pct)) * 1.45))
            rr = 3.2
            stop_px = round(mark * (1.0 - stop_pct / 100.0), 6)
            tp_px = round(mark * (1.0 + (stop_pct * rr) / 100.0), 6)
            maker_px = round(mark * 0.99985, 6)
            conv = min(
                96.0,
                78.0
                + feat.ker_15m * 18.0
                + max(0.0, feat.l2_imbalance) * 14.0
                + max(0.0, feat.breakout_z_15m) * 4.0
                + max(0.0, cat_boost),
            )
            lev = 24 if is_micro else 18
            return AlphaXSignal(
                symbol=feat.symbol,
                venue_id=feat.venue_id,
                regime="PRECISION_MICRO_SNIPE",
                action="LONG",
                conviction=round(conv, 1),
                expected_rr=rr,
                entry_price=mark,
                maker_limit_price=maker_px,
                stop_price=stop_px,
                take_profit_price=tp_px,
                stop_dist_pct=round(stop_pct, 2),
                recommended_leverage=lev,
                rationale=(
                    f"微结构脉冲狙击做多 · 点差={feat.l2_spread_bps:.1f}bps · KER={feat.ker_15m:.2f} "
                    f"· CVD={feat.taker_cvd_ratio:.2f} · 紧止损={stop_pct:.2f}%"
                ),
            )

        if (
            feat.trend_4h_bias <= -0.14
            and feat.trend_1h_bias <= -0.14
            and feat.taker_cvd_ratio <= 0.88
            and feat.l2_imbalance <= -0.12
            and feat.breakout_z_15m <= -0.25
        ):
            stop_pct = max(0.48, min(0.82, max(0.25, float(feat.atr_15m_pct)) * 1.45))
            rr = 3.2
            stop_px = round(mark * (1.0 + stop_pct / 100.0), 6)
            tp_px = round(mark * (1.0 - (stop_pct * rr) / 100.0), 6)
            maker_px = round(mark * 1.00015, 6)
            conv = min(
                96.0,
                78.0
                + feat.ker_15m * 18.0
                + abs(min(0.0, feat.l2_imbalance)) * 14.0
                + abs(min(0.0, feat.breakout_z_15m)) * 4.0
                + max(0.0, -cat_boost),
            )
            lev = 24 if is_micro else 18
            return AlphaXSignal(
                symbol=feat.symbol,
                venue_id=feat.venue_id,
                regime="PRECISION_MICRO_SNIPE",
                action="SHORT",
                conviction=round(conv, 1),
                expected_rr=rr,
                entry_price=mark,
                maker_limit_price=maker_px,
                stop_price=stop_px,
                take_profit_price=tp_px,
                stop_dist_pct=round(stop_pct, 2),
                recommended_leverage=lev,
                rationale=(
                    f"微结构脉冲狙击做空 · 点差={feat.l2_spread_bps:.1f}bps · KER={feat.ker_15m:.2f} "
                    f"· CVD={feat.taker_cvd_ratio:.2f} · 紧止损={stop_pct:.2f}%"
                ),
            )

    # --- 体制 1：极端清算插针回归 (LIQUIDATION_REVERSION) ---
    # 下影线 >= 1.35 ATR + RSI6 <= 22 + L2 买盘托底 + OI 出清 -> 捕获多头爆仓后的 V 型反抽
    if feat.rsi6_15m <= 22.0 and feat.wick_lower_atr >= 1.25 and feat.l2_imbalance >= 0.08:
        stop_pct = max(0.85, min(3.2, atr15 * 1.45))
        rr = 3.2
        stop_px = round(mark * (1.0 - stop_pct / 100.0), 6)
        tp_px = round(mark * (1.0 + (stop_pct * rr) / 100.0), 6)
        maker_px = round(mark * 0.9997, 6)
        conv = min(96.0, 66.0 + (22.0 - feat.rsi6_15m) * 1.2 + feat.l2_imbalance * 20.0 + max(0.0, cat_boost))
        lev = 7 if is_micro else 4
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="LIQUIDATION_REVERSION",
            action="LONG",
            conviction=round(conv, 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=maker_px,
            stop_price=stop_px,
            take_profit_price=tp_px,
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=lev,
            rationale=f"清算下影线回归 · RSI6={feat.rsi6_15m:.0f} · 下影={feat.wick_lower_atr:.2f}ATR · L2买盘失衡={feat.l2_imbalance:+.2f}",
        )

    if feat.rsi6_15m >= 78.0 and feat.wick_upper_atr >= 1.25 and feat.l2_imbalance <= -0.08:
        stop_pct = max(0.85, min(3.2, atr15 * 1.45))
        rr = 3.2
        stop_px = round(mark * (1.0 + stop_pct / 100.0), 6)
        tp_px = round(mark * (1.0 - (stop_pct * rr) / 100.0), 6)
        maker_px = round(mark * 1.0003, 6)
        conv = min(96.0, 66.0 + (feat.rsi6_15m - 78.0) * 1.2 + abs(feat.l2_imbalance) * 20.0 + max(0.0, -cat_boost))
        lev = 7 if is_micro else 4
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="LIQUIDATION_REVERSION",
            action="SHORT",
            conviction=round(conv, 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=maker_px,
            stop_price=stop_px,
            take_profit_price=tp_px,
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=lev,
            rationale=f"逼空上影线回归 · RSI6={feat.rsi6_15m:.0f} · 上影={feat.wick_upper_atr:.2f}ATR · L2卖压={feat.l2_imbalance:+.2f}",
        )

    # --- 体制 2：波动率挤压多周期趋势突破 (SQUEEZE_BREAKOUT) ---
    # 强过滤低效率震荡市：KER >= 0.34 + 4h/1h 强共振 + 显著突破 Z-Score + 持仓量确认，严防震荡假突破
    trend_long_ok = feat.trend_4h_bias >= 0.12 and feat.trend_1h_bias >= 0.14
    trend_short_ok = feat.trend_4h_bias <= -0.12 and feat.trend_1h_bias <= -0.14
    flow_long_ok = feat.taker_cvd_ratio >= 1.06 and feat.l2_imbalance >= -0.05 and feat.oi_change_pct >= -0.3
    flow_short_ok = feat.taker_cvd_ratio <= 0.94 and feat.l2_imbalance <= 0.05 and feat.oi_change_pct >= -0.3

    if feat.ker_15m >= 0.34 and trend_long_ok and flow_long_ok and (feat.breakout_z_15m >= 0.55 or (feat.squeeze_ratio <= 0.85 and feat.breakout_z_15m >= 0.30)):
        stop_pct = max(1.0, min(4.2, atr1h * 1.35))
        rr = 3.0
        stop_px = round(mark * (1.0 - stop_pct / 100.0), 6)
        tp_px = round(mark * (1.0 + (stop_pct * rr) / 100.0), 6)
        maker_px = round(mark * 0.9998, 6)
        conv = min(
            95.0,
            58.0
            + feat.ker_15m * 28.0
            + min(15.0, feat.breakout_z_15m * 10.0)
            + (6.0 if feat.oi_change_pct > 0.3 else 0.0)
            + max(-8.0, cat_boost),
        )
        lev = 6 if is_micro else 3
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="SQUEEZE_BREAKOUT",
            action="LONG",
            conviction=round(conv, 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=maker_px,
            stop_price=stop_px,
            take_profit_price=tp_px,
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=lev,
            rationale=f"多周期挤压突破多 · 4h/1h共振 · KER={feat.ker_15m:.2f} · 突破Z={feat.breakout_z_15m:+.2f} · CVD={feat.taker_cvd_ratio:.2f}",
        )

    if feat.ker_15m >= 0.34 and trend_short_ok and flow_short_ok and (feat.breakout_z_15m <= -0.55 or (feat.squeeze_ratio <= 0.85 and feat.breakout_z_15m <= -0.30)):
        stop_pct = max(1.0, min(4.2, atr1h * 1.35))
        rr = 3.0
        stop_px = round(mark * (1.0 + stop_pct / 100.0), 6)
        tp_px = round(mark * (1.0 - (stop_pct * rr) / 100.0), 6)
        maker_px = round(mark * 1.0002, 6)
        conv = min(
            95.0,
            58.0
            + feat.ker_15m * 28.0
            + min(15.0, abs(feat.breakout_z_15m) * 10.0)
            + (6.0 if feat.oi_change_pct > 0.3 else 0.0)
            + max(-8.0, -cat_boost),
        )
        lev = 6 if is_micro else 3
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="SQUEEZE_BREAKOUT",
            action="SHORT",
            conviction=round(conv, 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=maker_px,
            stop_price=stop_px,
            take_profit_price=tp_px,
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=lev,
            rationale=f"多周期破位趋势空 · 4h/1h共振 · KER={feat.ker_15m:.2f} · 突破Z={feat.breakout_z_15m:+.2f} · CVD={feat.taker_cvd_ratio:.2f}",
        )

    # --- 体制 2b：低效率震荡盘整均值回归 (RANGE_MEAN_REVERSION) ---
    # 当市场处于无序震荡 (KER < 0.28) 且无强单边大趋势 (|4h| <= 0.25) 时，低杠杆低吸高抛替代盲追突破
    if feat.ker_15m < 0.28 and abs(feat.trend_4h_bias) <= 0.25:
        if feat.rsi6_15m <= 26.0 and (feat.l2_imbalance >= 0.04 or feat.wick_lower_atr >= 0.65) and feat.taker_cvd_ratio >= 0.92:
            stop_pct = max(0.85, min(2.6, atr15 * 1.35))
            rr = 2.2
            stop_px = round(mark * (1.0 - stop_pct / 100.0), 6)
            tp_px = round(mark * (1.0 + (stop_pct * rr) / 100.0), 6)
            conv = min(88.0, 62.0 + (26.0 - feat.rsi6_15m) * 1.1 + max(0.0, feat.l2_imbalance) * 18.0 + max(-6.0, cat_boost))
            return AlphaXSignal(
                symbol=feat.symbol,
                venue_id=feat.venue_id,
                regime="RANGE_MEAN_REVERSION",
                action="LONG",
                conviction=round(conv, 1),
                expected_rr=rr,
                entry_price=mark,
                maker_limit_price=round(mark * 0.9997, 6),
                stop_price=stop_px,
                take_profit_price=tp_px,
                stop_dist_pct=round(stop_pct, 2),
                recommended_leverage=3 if is_micro else 2,
                rationale=f"震荡超卖均值回归多 · KER={feat.ker_15m:.2f} · RSI6={feat.rsi6_15m:.0f} · L2={feat.l2_imbalance:+.2f}",
            )
        if feat.rsi6_15m >= 74.0 and (feat.l2_imbalance <= -0.04 or feat.wick_upper_atr >= 0.65) and feat.taker_cvd_ratio <= 1.08:
            stop_pct = max(0.85, min(2.6, atr15 * 1.35))
            rr = 2.2
            stop_px = round(mark * (1.0 + stop_pct / 100.0), 6)
            tp_px = round(mark * (1.0 - (stop_pct * rr) / 100.0), 6)
            conv = min(88.0, 62.0 + (feat.rsi6_15m - 74.0) * 1.1 + abs(min(0.0, feat.l2_imbalance)) * 18.0 + max(-6.0, -cat_boost))
            return AlphaXSignal(
                symbol=feat.symbol,
                venue_id=feat.venue_id,
                regime="RANGE_MEAN_REVERSION",
                action="SHORT",
                conviction=round(conv, 1),
                expected_rr=rr,
                entry_price=mark,
                maker_limit_price=round(mark * 1.0003, 6),
                stop_price=stop_px,
                take_profit_price=tp_px,
                stop_dist_pct=round(stop_pct, 2),
                recommended_leverage=3 if is_micro else 2,
                rationale=f"震荡超买均值回归空 · KER={feat.ker_15m:.2f} · RSI6={feat.rsi6_15m:.0f} · L2={feat.l2_imbalance:+.2f}",
            )

    # --- 体制 3：极端资金费率轧空 / 拥挤反转 (FUNDING_REVERSAL) ---
    if feat.annualized_funding_pct <= -25.0 and feat.taker_cvd_ratio >= 1.08:
        stop_pct = max(1.1, min(3.8, atr1h * 1.3))
        rr = 2.8
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="FUNDING_REVERSAL",
            action="LONG",
            conviction=round(min(90.0, 62.0 + abs(feat.annualized_funding_pct) * 0.35), 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=round(mark * 0.9998, 6),
            stop_price=round(mark * (1.0 - stop_pct / 100.0), 6),
            take_profit_price=round(mark * (1.0 + (stop_pct * rr) / 100.0), 6),
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=5 if is_micro else 3,
            rationale=f"极端负费率轧空 · 年化费率={feat.annualized_funding_pct:+.1f}% · 买盘CVD={feat.taker_cvd_ratio:.2f}",
        )

    if feat.annualized_funding_pct >= 55.0 and feat.taker_cvd_ratio <= 0.92 and feat.rsi6_15m >= 68.0:
        stop_pct = max(1.1, min(3.8, atr1h * 1.3))
        rr = 2.8
        return AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime="FUNDING_REVERSAL",
            action="SHORT",
            conviction=round(min(90.0, 62.0 + feat.annualized_funding_pct * 0.25), 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=round(mark * 1.0002, 6),
            stop_price=round(mark * (1.0 + stop_pct / 100.0), 6),
            take_profit_price=round(mark * (1.0 - (stop_pct * rr) / 100.0), 6),
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=5 if is_micro else 3,
            rationale=f"极端正费率拥挤回落 · 年化费率={feat.annualized_funding_pct:+.1f}% · 卖压CVD={feat.taker_cvd_ratio:.2f}",
        )

    # --- 体制 4：无序震荡市强制空仓观望 (CHOP_NO_TRADE) ---
    return AlphaXSignal(
        symbol=feat.symbol,
        venue_id=feat.venue_id,
        regime="CHOP_NO_TRADE",
        action="HOLD",
        conviction=round(abs(feat.trend_1h_bias) * 35.0, 1),
        expected_rr=0.0,
        entry_price=mark,
        maker_limit_price=mark,
        stop_price=0.0,
        take_profit_price=0.0,
        stop_dist_pct=0.0,
        recommended_leverage=3,
        rationale=f"震荡过滤观望 · KER={feat.ker_15m:.2f} · 挤压比={feat.squeeze_ratio:.2f} · 4h/1h={feat.trend_4h_bias:+.2f}/{feat.trend_1h_bias:+.2f}",
    )
