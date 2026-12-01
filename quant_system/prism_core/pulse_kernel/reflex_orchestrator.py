"""PrismPulse-Crypto 策略契约与全天候双引擎协同状态路由器。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from quant_system.prism_core.pulse_kernel.microstructure_book import MicrostructureDiagnostics


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


@dataclass(frozen=True)
class CryptoStrategyManifest:
    """PrismPulse-Crypto 统一策略契约与资本/风控预算约束。"""

    strategy_id: str = "prism_pulse_crypto_v1"
    symbols: tuple[str, ...] = ("BTCUSDT", "ETHUSDT", "SOLUSDT")
    max_directional_budget_pct: float = 80.0
    max_carry_budget_pct: float = 75.0
    min_cash_reserve_pct: float = 10.0
    ker_chop_threshold: float = 0.24
    ker_trend_threshold: float = 0.30
    carry_funding_apr_threshold: float = 18.0
    low_toxicity_vpin_cap: float = 0.55
    drawdown_throttle_pct: float = 6.0
    max_drawdown_halt_pct: float = 12.0
    shield_directional_cap_pct: float = 10.0
    default_maker_offset_bps: float = 1.5

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PulseAllocationPlan:
    """单标的资本预算分配与执行战术指令。"""

    symbol: str
    directional_budget_pct: float
    funding_carry_budget_pct: float
    cash_reserve_pct: float
    execution_tactic: str
    maker_offset_bps: float
    rationale: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class PrismPulseOrchestrator:
    """Alpha-X 方向性凸性与资金费率套利全天候协同路由器。"""

    def __init__(self, manifest: CryptoStrategyManifest | None = None) -> None:
        self.manifest = manifest or CryptoStrategyManifest()

    def allocate(
        self,
        diagnostics: MicrostructureDiagnostics,
        *,
        ker_15m: float,
        annualized_funding_pct: float,
        current_dd_pct: float = 0.0,
    ) -> PulseAllocationPlan:
        """根据微结构护盾状态、15m 趋势效率、年化资金费率与回撤水平动态路由资本预算。"""
        m = self.manifest
        ker = _clamp(float(ker_15m), 0.0, 1.0)
        funding_abs = abs(float(annualized_funding_pct))
        dd = max(0.0, float(current_dd_pct))
        maker_offset = max(m.default_maker_offset_bps, float(diagnostics.recommended_maker_offset_bps))

        # 回撤硬熔断：优先切入全现金防守，若同时微结构告警则维持宽退让护盾战术
        if dd >= m.max_drawdown_halt_pct:
            tactic = "WIDEN_QUOTES_SHIELD" if diagnostics.shield_active else "DEFENSIVE_FLAT"
            return PulseAllocationPlan(
                symbol=diagnostics.symbol,
                directional_budget_pct=0.0,
                funding_carry_budget_pct=0.0,
                cash_reserve_pct=100.0,
                execution_tactic=tactic,
                maker_offset_bps=round(maker_offset, 4),
                rationale=(
                    f"回撤 {dd:.2f}% 触及硬停机阈值 {m.max_drawdown_halt_pct:.2f}%，"
                    f"清空方向性与套利风险暴露并保持 100% 现金防御垫。"
                ),
            )

        dd_scale = self._compute_drawdown_scale(dd)
        avail_cap = max(0.0, (100.0 - m.min_cash_reserve_pct) * dd_scale)

        # 1. 微结构护盾激活：最高优先级防毒流逆向选择
        if diagnostics.shield_active:
            toxicity_damp = 0.0 if diagnostics.vpin_toxicity >= 0.85 else 0.5
            directional = min(
                m.shield_directional_cap_pct * dd_scale * toxicity_damp,
                avail_cap * 0.25,
            )
            carry = min(15.0 * dd_scale, max(0.0, avail_cap - directional))
            return self._finalize_plan(
                symbol=diagnostics.symbol,
                directional=directional,
                carry=carry,
                tactic="WIDEN_QUOTES_SHIELD",
                maker_offset=maker_offset,
                rationale=(
                    f"微结构护盾触发 ({diagnostics.regime_hint}: "
                    f"VPIN={diagnostics.vpin_toxicity:.3f}, Hawkes={diagnostics.hawkes_intensity:.2f}, "
                    f"Spread={diagnostics.spread_bps:.2f}bps)，收缩方向性仓位至 {directional:.1f}% "
                    f"并放大 Maker 退让至 {maker_offset:.2f}bps。"
                ),
            )

        # 2. 低效震荡 + 高资金费率：路由主力预算至 Delta-Neutral Carry Harvesting
        if ker < m.ker_chop_threshold and funding_abs >= m.carry_funding_apr_threshold:
            funding_bonus = min(15.0, (funding_abs - m.carry_funding_apr_threshold) * 0.5)
            target_carry = min(m.max_carry_budget_pct, 60.0 + funding_bonus) * dd_scale
            carry = min(target_carry, avail_cap)
            directional = 0.0
            return self._finalize_plan(
                symbol=diagnostics.symbol,
                directional=directional,
                carry=carry,
                tactic="CARRY_HARVEST",
                maker_offset=maker_offset,
                rationale=(
                    f"低效震荡 (KER={ker:.3f} < {m.ker_chop_threshold:.2f}) 且年化资金费率 "
                    f"|{annualized_funding_pct:.2f}%| >= {m.carry_funding_apr_threshold:.1f}%，"
                    f"将主力预算 {carry:.1f}% 路由至资金费率套利引擎。"
                ),
            )

        # 3. 高趋势效率 + 低微结构毒性：集中预算给 Alpha-X 方向性凸性突破
        if ker >= m.ker_trend_threshold and diagnostics.vpin_toxicity <= m.low_toxicity_vpin_cap:
            trend_strength = _clamp(
                (ker - m.ker_trend_threshold) / max(1e-6, 1.0 - m.ker_trend_threshold),
                0.0,
                1.0,
            )
            target_dir = (55.0 + 25.0 * trend_strength) * dd_scale
            directional = min(m.max_directional_budget_pct * dd_scale, target_dir, avail_cap)
            leftover = max(0.0, avail_cap - directional)
            carry = (
                min(10.0 * dd_scale, leftover)
                if funding_abs >= m.carry_funding_apr_threshold
                else 0.0
            )
            return self._finalize_plan(
                symbol=diagnostics.symbol,
                directional=directional,
                carry=carry,
                tactic="MAKER_POST_ONLY",
                maker_offset=maker_offset,
                rationale=(
                    f"高效趋势突破 (KER={ker:.3f} >= {m.ker_trend_threshold:.2f}) 且微结构低毒 "
                    f"(VPIN={diagnostics.vpin_toxicity:.3f})，集中 {directional:.1f}% 预算至 Alpha-X 方向性凸性。"
                ),
            )

        # 4. 过渡/温和状态：根据震荡与费率折中配置，保护资金效率
        if ker < m.ker_chop_threshold:
            carry = min(25.0 * dd_scale, avail_cap) if funding_abs >= 10.0 else 0.0
            directional = min(10.0 * dd_scale, max(0.0, avail_cap - carry))
            reason = (
                f"低效震荡且费率不足 ({annualized_funding_pct:.2f}%)，"
                f"保留高比例现金防御垫以规避双向磨损。"
            )
        else:
            # 趋势形成过渡区或中等毒性区：适度分配方向性与可选套利
            toxicity_penalty = 0.6 if diagnostics.vpin_toxicity > m.low_toxicity_vpin_cap else 1.0
            directional = min(40.0 * dd_scale * toxicity_penalty, avail_cap)
            leftover = max(0.0, avail_cap - directional)
            carry = (
                min(25.0 * dd_scale, leftover)
                if funding_abs >= m.carry_funding_apr_threshold
                else 0.0
            )
            reason = (
                f"中性过渡态 (KER={ker:.3f}, VPIN={diagnostics.vpin_toxicity:.3f}, "
                f"Funding={annualized_funding_pct:.2f}%)，均衡配置方向性与现金防御垫。"
            )

        return self._finalize_plan(
            symbol=diagnostics.symbol,
            directional=directional,
            carry=carry,
            tactic="MAKER_POST_ONLY",
            maker_offset=maker_offset,
            rationale=reason,
        )

    def _compute_drawdown_scale(self, dd: float) -> float:
        m = self.manifest
        if dd <= m.drawdown_throttle_pct:
            return 1.0
        span = max(1e-6, m.max_drawdown_halt_pct - m.drawdown_throttle_pct)
        ratio = _clamp((dd - m.drawdown_throttle_pct) / span, 0.0, 1.0)
        return _clamp(1.0 - 0.6 * ratio, 0.25, 1.0)

    @staticmethod
    def _finalize_plan(
        *,
        symbol: str,
        directional: float,
        carry: float,
        tactic: str,
        maker_offset: float,
        rationale: str,
    ) -> PulseAllocationPlan:
        dir_pct = round(max(0.0, directional), 4)
        carry_pct = round(max(0.0, min(100.0 - dir_pct, carry)), 4)
        cash_pct = round(max(0.0, 100.0 - dir_pct - carry_pct), 4)
        return PulseAllocationPlan(
            symbol=symbol,
            directional_budget_pct=dir_pct,
            funding_carry_budget_pct=carry_pct,
            cash_reserve_pct=cash_pct,
            execution_tactic=tactic,
            maker_offset_bps=round(maker_offset, 4),
            rationale=rationale,
        )
