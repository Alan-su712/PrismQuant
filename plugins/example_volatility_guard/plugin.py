"""Example external RISK_HOOK plugin in `plugins/example_volatility_guard/`.

Demonstrates how any external developer can drop a folder into `plugins/` to
extend PrismQuant's fail-closed risk chain without modifying core source files.
"""

from __future__ import annotations

from quant_system.harness.protocols import (
    PluginContext,
    PluginKind,
    PluginManifest,
    PrismPlugin,
    RiskHookDecision,
)
from quant_system.harness.registry import HarnessRegistry


class VolatilityGuardPlugin(PrismPlugin):
    manifest = PluginManifest(
        plugin_id="community.volatility_guard",
        name="Volatility Regime Guard (Example Risk Hook)",
        version="1.0.0",
        kind=PluginKind.RISK_HOOK,
        description="Tightens order sizing under elevated annualized volatility (>45% -> 0.65x, >75% -> 0.35x).",
        permissions=("risk:tighten_only",),
        author="PrismQuant Community SDK",
        builtin=False,
        enabled_by_default=True,
    )

    def on_load(self, ctx: PluginContext) -> None:
        super().on_load(ctx)
        self._warn_vol = float(ctx.plugin_config.get("warn_annual_vol", 0.45))
        self._extreme_vol = float(ctx.plugin_config.get("extreme_annual_vol", 0.75))

    def health(self) -> dict:
        return {
            "ok": True,
            "plugin_id": self.manifest.plugin_id,
            "warn_annual_vol": getattr(self, "_warn_vol", 0.45),
            "extreme_annual_vol": getattr(self, "_extreme_vol", 0.75),
        }

    def evaluate_risk(self, intent: dict) -> RiskHookDecision:
        if bool(intent.get("reduce_only", False)):
            return RiskHookDecision(action="ALLOW", reason="Protective exit always allowed")
        ann_vol = float(intent.get("annualized_vol") or 0.0)
        if ann_vol >= getattr(self, "_extreme_vol", 0.75):
            return RiskHookDecision(
                action="TIGHTEN",
                size_scale=0.35,
                reason=f"Extreme annualized vol ({ann_vol:.0%}) tightened to 0.35x",
            )
        if ann_vol >= getattr(self, "_warn_vol", 0.45):
            return RiskHookDecision(
                action="TIGHTEN",
                size_scale=0.65,
                reason=f"Elevated annualized vol ({ann_vol:.0%}) tightened to 0.65x",
            )
        return RiskHookDecision(action="ALLOW", reason="Volatility regime normal")


def register_plugins(registry: HarnessRegistry) -> None:
    registry.register(VolatilityGuardPlugin())
