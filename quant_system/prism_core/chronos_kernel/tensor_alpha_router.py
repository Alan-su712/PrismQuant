"""PrismChronos 多因子门控信号路由器（Multi-Component Gated Alpha Router）。

将三大加密微结构模块与多周期特征总线做带摩擦门槛与风控硬约束的线性叠加融合：
1. `CrossVenueHawkesEngine`：跨所异步信息流滞后错价与逆向选择撤单护盾；
2. `LiquidationCascadeField`：强平级联密度估算（顺势挤压突破 vs 出清反转）；
3. `JumpDiffusionOUFundingController`：离散 OU-跳跃资金费率拥挤度修正。

注：保留历史类名 `TensorAlphaRouter` / `TensorSignalDecision` 以兼容外部接口契约，同时提供准确学术命名别名 `MultiSignalAlphaRouter`。
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from quant_system.prism_core.alpha_x.feature_bus import MultiTimeframeFeatures
from quant_system.prism_core.alpha_x.regime_router import AlphaXSignal
from quant_system.prism_core.chronos_kernel.cross_venue_hawkes import CrossVenuePricingSnapshot
from quant_system.prism_core.chronos_kernel.funding_stochastic_control import FundingOptimalControlPlan
from quant_system.prism_core.chronos_kernel.liquidation_cascade_field import CascadePhaseDiagnostics

# re-exports restored after lint autofix


@dataclass(frozen=True)
class TensorSignalDecision:
    """Alpha-X v2 张量决策包（同时包含可直接执行的 AlphaXSignal 与完整微观归因张量）。"""

    signal: AlphaXSignal
    posterior_edge_bps: float
    hawkes_component_bps: float
    cascade_component_bps: float
    funding_component_bps: float
    structure_component_bps: float
    friction_hurdle_bps: float
    toxicity_shield_triggered: bool
    supercritical_guard_blocked: bool

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["signal"] = self.signal.to_dict()
        return d


class TensorAlphaRouter:
    """基于跨所因果流、强平级联相变与 OU 随机控制的商业级加密信号融合器。"""

    def __init__(self, *, maker_fee_bps: float = 2.0, min_net_edge_bps: float = 3.5) -> None:
        self.maker_fee_bps = float(maker_fee_bps)
        self.min_net_edge_bps = float(min_net_edge_bps)

    def route(
        self,
        feat: MultiTimeframeFeatures,
        *,
        hawkes_snap: CrossVenuePricingSnapshot | None = None,
        cascade_diag: CascadePhaseDiagnostics | None = None,
        funding_plan: FundingOptimalControlPlan | None = None,
        risk_profile: str = "standard",
        llm_catalyst_bias: float = 0.0,
        llm_veto: bool = False,
    ) -> TensorSignalDecision:
        mark = float(feat.mark_price)
        spread_bps = max(0.5, float(feat.l2_spread_bps))
        friction_hurdle = 2.0 * self.maker_fee_bps + 0.55 * spread_bps + self.min_net_edge_bps

        if mark <= 0.0 or llm_veto or spread_bps > 24.0:
            hold_sig = AlphaXSignal(
                symbol=feat.symbol,
                venue_id=feat.venue_id,
                regime="CHOP_NO_TRADE",
                action="HOLD",
                conviction=0.0,
                expected_rr=0.0,
                entry_price=max(0.0, mark),
                maker_limit_price=max(0.0, mark),
                stop_price=0.0,
                take_profit_price=0.0,
                stop_dist_pct=0.0,
                recommended_leverage=3,
                rationale="点差流动性超限或宏观风控否决",
            )
            return TensorSignalDecision(
                signal=hold_sig,
                posterior_edge_bps=0.0,
                hawkes_component_bps=0.0,
                cascade_component_bps=0.0,
                funding_component_bps=0.0,
                structure_component_bps=0.0,
                friction_hurdle_bps=round(friction_hurdle, 2),
                toxicity_shield_triggered=False,
                supercritical_guard_blocked=False,
            )

        # 1. 四维正交 Alpha 分量提取（单位统一折算为预期净价格变动 bps）
        hawkes_bps = 0.0
        toxicity = 0.0
        cancel_bid = False
        cancel_ask = False
        bid_offset_bps = max(1.5, 0.5 * spread_bps)
        ask_offset_bps = max(1.5, 0.5 * spread_bps)

        if hawkes_snap is not None:
            # 跨所影子公允价错价项（高信息纯度短周期先手优势）
            hawkes_bps = float(hawkes_snap.dislocation_bps) * 1.15
            toxicity = float(hawkes_snap.toxicity_score)
            cancel_bid = bool(hawkes_snap.cancel_resting_bid)
            cancel_ask = bool(hawkes_snap.cancel_resting_ask)
            bid_offset_bps = float(hawkes_snap.recommended_bid_offset_bps)
            ask_offset_bps = float(hawkes_snap.recommended_ask_offset_bps)

        cascade_bps = 0.0
        phase = "SUBCRITICAL_NEUTRAL"
        if cascade_diag is not None:
            cascade_bps = float(cascade_diag.net_cascade_edge_bps)
            phase = str(cascade_diag.phase_regime)

        funding_bps = 0.0
        if funding_plan is not None:
            raw_fund_bps = float(funding_plan.directional_crowding_bps)
            # 费率拥挤拐点门控：绝不在主动买盘仍在暴力推升时单凭正费率逆势摸顶，须等待主动流衰竭确认
            if raw_fund_bps < 0.0 and float(feat.taker_cvd_ratio) <= 1.02:
                funding_bps = raw_fund_bps
            elif raw_fund_bps > 0.0 and float(feat.taker_cvd_ratio) >= 0.98:
                funding_bps = raw_fund_bps
            else:
                funding_bps = raw_fund_bps * 0.15

        # 多周期微结构动量与盘口不平衡基准项：低效率布朗震荡市（KER < 0.24）强力压制结构伪突破噪声
        ker = max(0.0, min(1.0, float(feat.ker_15m)))
        chop_dampener = 1.0 if ker >= 0.24 else 0.18
        trend_composite = (0.55 * float(feat.trend_1h_bias) + 0.45 * float(feat.trend_4h_bias)) * ker * 20.0
        flow_composite = ((float(feat.taker_cvd_ratio) - 1.0) * 12.0 + float(feat.l2_imbalance) * 8.0) * chop_dampener
        structure_bps = max(-18.0, min(18.0, (trend_composite + flow_composite) * chop_dampener + float(llm_catalyst_bias) * 6.0))

        # 跨所错价死区滤波：微弱盘口抖动（< 4.5 bps）不计入方向性开仓驱动，仅用于挂单偏移保护
        eff_hawkes_bps = hawkes_bps if abs(hawkes_bps) >= 4.5 else 0.0
        raw_total_bps = eff_hawkes_bps + cascade_bps + funding_bps + structure_bps

        # 2. 硬性物理约束 I：超临界强平雪崩反挡车护栏（绝不在超临界下跌踩踏中逆势抄底，绝不在超临界逼空中逆势摸顶）
        supercritical_blocked = False
        if phase == "SUPERCRITICAL_DOWN" and raw_total_bps > 0.0:
            supercritical_blocked = True
            raw_total_bps = min(0.0, raw_total_bps)
        elif phase == "SUPERCRITICAL_UP" and raw_total_bps < 0.0:
            supercritical_blocked = True
            raw_total_bps = max(0.0, raw_total_bps)

        # 3. 硬性物理约束 II：跨所 Hawkes 反狙击毒性撤单护盾
        shield_triggered = False
        if raw_total_bps > 0.0 and cancel_bid and hawkes_bps < -2.0:
            shield_triggered = True
            raw_total_bps *= 0.20
        elif raw_total_bps < 0.0 and cancel_ask and hawkes_bps > 2.0:
            shield_triggered = True
            raw_total_bps *= 0.20

        # 4. 摩擦门槛判别：期望 Edge 必须严格覆盖双边手续费 + 半点差 + 安全边际
        if abs(raw_total_bps) < friction_hurdle:
            rationale_parts = [f"张量净优势 {raw_total_bps:+.1f}bps 未达摩擦门槛 {friction_hurdle:.1f}bps"]
            if shield_triggered:
                rationale_parts.append("跨所毒流护盾已拦截逆向挂单")
            if supercritical_blocked:
                rationale_parts.append(f"超临界级联保护({phase})禁止逆势接刀")
            hold_sig = AlphaXSignal(
                symbol=feat.symbol,
                venue_id=feat.venue_id,
                regime="CHOP_NO_TRADE",
                action="HOLD",
                conviction=round(min(48.0, abs(raw_total_bps) / max(1.0, friction_hurdle) * 48.0), 1),
                expected_rr=0.0,
                entry_price=mark,
                maker_limit_price=mark,
                stop_price=0.0,
                take_profit_price=0.0,
                stop_dist_pct=0.0,
                recommended_leverage=3,
                rationale=" · ".join(rationale_parts),
            )
            return TensorSignalDecision(
                signal=hold_sig,
                posterior_edge_bps=round(raw_total_bps, 2),
                hawkes_component_bps=round(hawkes_bps, 2),
                cascade_component_bps=round(cascade_bps, 2),
                funding_component_bps=round(funding_bps, 2),
                structure_component_bps=round(structure_bps, 2),
                friction_hurdle_bps=round(friction_hurdle, 2),
                toxicity_shield_triggered=shield_triggered,
                supercritical_guard_blocked=supercritical_blocked,
            )

        action = "LONG" if raw_total_bps > 0.0 else "SHORT"
        net_surplus = abs(raw_total_bps) - friction_hurdle

        # 映射至标准 AlphaX 体制标签，保持与下游执行状态机 100% 兼容
        if phase in ("SUPERCRITICAL_UP", "SUPERCRITICAL_DOWN"):
            regime = "SQUEEZE_BREAKOUT"
            rr = 3.1
        elif phase in ("EXHAUSTION_LONG_REV", "EXHAUSTION_SHORT_REV"):
            regime = "LIQUIDATION_REVERSION"
            rr = 3.4
        elif abs(funding_bps) >= abs(cascade_bps) and abs(funding_bps) >= 6.0:
            regime = "FUNDING_REVERSAL"
            rr = 2.8
        else:
            regime = "SQUEEZE_BREAKOUT"
            rr = 2.9

        atr15 = max(0.35, min(4.5, float(feat.atr_15m_pct)))
        stop_pct = max(0.75, min(3.2, atr15 * (1.28 if regime == "LIQUIDATION_REVERSION" else 1.42)))

        if action == "LONG":
            stop_px = round(mark * (1.0 - stop_pct / 100.0), 6)
            tp_px = round(mark * (1.0 + (stop_pct * rr) / 100.0), 6)
            maker_px = round(mark * (1.0 - bid_offset_bps / 10_000.0), 6)
        else:
            stop_px = round(mark * (1.0 + stop_pct / 100.0), 6)
            tp_px = round(mark * (1.0 - (stop_pct * rr) / 100.0), 6)
            maker_px = round(mark * (1.0 + ask_offset_bps / 10_000.0), 6)

        conviction = min(98.0, 62.0 + net_surplus * 1.45 - toxicity * 8.0)
        is_agg = str(risk_profile).lower() in ("aggressive", "micro_challenge")
        base_lev = 6 if is_agg else 4
        if conviction >= 82.0 and toxicity < 0.45 and stop_pct <= 1.6:
            lev = min(12, base_lev + 3)
        elif toxicity >= 0.70:
            lev = max(2, base_lev - 1)
        else:
            lev = base_lev

        leader_tag = f"Leader={hawkes_snap.leader_venue.upper()}" if hawkes_snap is not None else "SingleVenue"
        rcas_tag = f"R_cas={cascade_diag.dominant_criticality:.2f}({phase})" if cascade_diag is not None else "NoCascade"
        rationale = (
            f"Chronos张量净优 {raw_total_bps:+.1f}bps · {leader_tag} 错价={hawkes_bps:+.1f}bp · "
            f"{rcas_tag} · OU拥挤={funding_bps:+.1f}bp"
        )

        sig = AlphaXSignal(
            symbol=feat.symbol,
            venue_id=feat.venue_id,
            regime=regime,
            action=action,
            conviction=round(conviction, 1),
            expected_rr=rr,
            entry_price=mark,
            maker_limit_price=maker_px,
            stop_price=stop_px,
            take_profit_price=tp_px,
            stop_dist_pct=round(stop_pct, 2),
            recommended_leverage=int(lev),
            rationale=rationale,
        )
        return TensorSignalDecision(
            signal=sig,
            posterior_edge_bps=round(raw_total_bps, 2),
            hawkes_component_bps=round(hawkes_bps, 2),
            cascade_component_bps=round(cascade_bps, 2),
            funding_component_bps=round(funding_bps, 2),
            structure_component_bps=round(structure_bps, 2),
            friction_hurdle_bps=round(friction_hurdle, 2),
            toxicity_shield_triggered=shield_triggered,
            supercritical_guard_blocked=supercritical_blocked,
        )


MultiSignalAlphaRouter = TensorAlphaRouter

