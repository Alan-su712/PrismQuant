"""CSEvo: Counterfactual Shadow-Ledger Replicator Meta-Allocator.

Proprietary Self-Evolving Engine #3:
  - Runs 3 parallel virtual counterfactual shadow ledgers in real time:
      ("v3_anchor", "v4_wdro", "v45_sym_evo")
    with priors ``(0.18, 0.54, 0.28)``.
  - Accurately deducts ``10 bps`` virtual turnover friction and ``6.5%``
    annual margin financing interest on gross exposure > 1.0x for each
    shadow policy independently.
  - Updates Cover's Discounted Log-Wealth + Drawdown-Penalized Bayesian
    Replicator Posterior ``Pi_p(t)`` and blends candidate slot allocations
    strictly causally.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np

DEFAULT_CSEVO_POLICIES: tuple[str, ...] = ("v3_anchor", "v4_wdro", "v45_sym_evo")
DEFAULT_CSEVO_PRIORS: tuple[float, float, float] = (0.18, 0.54, 0.28)


class CounterfactualShadowLedgerAllocator:
    """Counterfactual virtual-ledger meta-allocator with Bayesian replicator dynamics."""

    def __init__(
        self,
        policies: Sequence[str] = DEFAULT_CSEVO_POLICIES,
        *,
        priors: Sequence[float] = DEFAULT_CSEVO_PRIORS,
        cost_bps: float = 10.0,
        margin_rate_ann: float = 0.065,
        discount_gamma: float = 0.992,
        dd_penalty_lambda: float = 2.5,
        eta_temperature: float = 6.0,
        min_policy_weight: float = 0.05,
    ) -> None:
        pols = tuple(str(p) for p in policies)
        if not pols:
            raise ValueError("policies must be non-empty")
        pr = np.asarray(priors, dtype=np.float64).reshape(-1)
        if len(pr) != len(pols) or np.any(pr <= 0.0) or not np.all(np.isfinite(pr)):
            raise ValueError(f"priors {priors} must be positive and match policies {pols}")
        pr = pr / float(np.sum(pr))

        self.policies: tuple[str, ...] = pols
        self.priors: dict[str, float] = {p: float(v) for p, v in zip(pols, pr)}
        self.cost_bps: float = max(0.0, float(cost_bps))
        self.margin_rate_ann: float = max(0.0, float(margin_rate_ann))
        self.discount_gamma: float = float(np.clip(discount_gamma, 0.5, 1.0))
        self.dd_penalty_lambda: float = max(0.0, float(dd_penalty_lambda))
        self.eta_temperature: float = max(0.1, float(eta_temperature))
        self.min_policy_weight: float = float(np.clip(min_policy_weight, 0.0, 1.0 / len(pols)))

        self.nav: dict[str, float] = {p: 1.0 for p in pols}
        self.hwm: dict[str, float] = {p: 1.0 for p in pols}
        self.drawdown: dict[str, float] = {p: 0.0 for p in pols}
        self.max_drawdown: dict[str, float] = {p: 0.0 for p in pols}
        self.discounted_log_wealth: dict[str, float] = {p: 0.0 for p in pols}
        self.prev_weights: dict[str, dict[str, float]] = {p: {} for p in pols}
        self.cum_turnover: dict[str, float] = {p: 0.0 for p in pols}
        self.cum_margin_interest: dict[str, float] = {p: 0.0 for p in pols}
        self.posterior: dict[str, float] = dict(self.priors)
        self.n_steps: int = 0
        self.nav_history: list[dict[str, float | int]] = []
        self._max_history_len: int = 252

    def _recompute_posterior(self) -> dict[str, float]:
        """Compute Cover's Discounted Log-Wealth + Drawdown-Penalized Replicator Posterior."""
        log_scores = np.array(
            [
                math.log(max(self.priors[p], 1e-12))
                + self.eta_temperature
                * (self.discounted_log_wealth[p] - self.dd_penalty_lambda * self.drawdown[p])
                for p in self.policies
            ],
            dtype=np.float64,
        )
        log_scores -= float(np.max(log_scores))
        raw = np.exp(np.clip(log_scores, -60.0, 0.0))
        probs = raw / float(np.sum(raw))

        # Apply floor min_policy_weight via convex blend with uniform floor preservation
        floor = self.min_policy_weight
        if floor > 0.0:
            probs = np.maximum(probs, floor)
            # Re-project excess onto free weights while maintaining >= floor
            for _ in range(5):
                excess = float(np.sum(probs)) - 1.0
                if abs(excess) <= 1e-12:
                    break
                free = probs > floor + 1e-12
                if not np.any(free):
                    probs = np.full(len(probs), 1.0 / len(probs), dtype=np.float64)
                    break
                slack = probs[free] - floor
                tot_slack = float(np.sum(slack))
                if tot_slack <= 1e-15:
                    break
                probs[free] = np.maximum(floor, probs[free] - excess * (slack / tot_slack))
            probs = probs / float(np.sum(probs))

        self.posterior = {p: float(w) for p, w in zip(self.policies, probs)}
        return dict(self.posterior)

    def mark_returns(self, asset_returns: Mapping[str, float]) -> dict[str, float]:
        """Mark each shadow ledger on its previously held weights using today's returns.

        Strictly causal: uses only ``prev_weights`` decided prior to this bar and
        realized returns at the current bar.
        """
        daily_margin_rate = self.margin_rate_ann / 252.0
        for p in self.policies:
            held = self.prev_weights[p]
            port_ret = 0.0
            gross_w = 0.0
            for sym, w in held.items():
                wf = float(w)
                gross_w += abs(wf)
                r = float(asset_returns.get(sym, 0.0))
                if math.isfinite(r):
                    port_ret += wf * float(np.clip(r, -0.95, 5.0))

            fin_cost = max(0.0, gross_w - 1.0) * daily_margin_rate
            self.cum_margin_interest[p] += fin_cost

            net_ret = max(-0.95, port_ret - fin_cost)
            self.nav[p] = max(1e-6, self.nav[p] * (1.0 + net_ret))
            self.hwm[p] = max(self.hwm[p], self.nav[p])
            dd = max(0.0, (self.hwm[p] - self.nav[p]) / max(self.hwm[p], 1e-12))
            self.drawdown[p] = dd
            self.max_drawdown[p] = max(self.max_drawdown[p], dd)

            log_r = math.log1p(net_ret)
            self.discounted_log_wealth[p] = (
                self.discount_gamma * self.discounted_log_wealth[p] + log_r
            )

            # Drift held weights by realized return for accurate turnover at next rebalance
            if held:
                denom = max(1.0 + net_ret, 1e-4)
                drifted: dict[str, float] = {}
                for sym, w in held.items():
                    r = float(asset_returns.get(sym, 0.0))
                    r = float(np.clip(r, -0.95, 5.0)) if math.isfinite(r) else 0.0
                    dw = float(w) * (1.0 + r) / denom
                    if abs(dw) > 1e-9:
                        drifted[sym] = dw
                self.prev_weights[p] = drifted

        self.n_steps += 1
        snap: dict[str, float | int] = {"step": int(self.n_steps)}
        for p in self.policies:
            snap[p] = round(float(self.nav[p]), 6)
        self.nav_history.append(snap)
        if len(self.nav_history) > self._max_history_len:
            self.nav_history = self.nav_history[-self._max_history_len :]
        return self._recompute_posterior()

    def record_targets(
        self,
        target_weights_by_policy: Mapping[str, Mapping[str, float]],
    ) -> dict[str, float]:
        """Apply 10bps virtual turnover cost and update virtual target holdings."""
        cm = self.cost_bps / 10_000.0
        for p in self.policies:
            if p not in target_weights_by_policy:
                continue
            new_w = {
                str(s): float(v)
                for s, v in target_weights_by_policy[p].items()
                if math.isfinite(float(v)) and abs(float(v)) > 1e-9
            }
            old_w = self.prev_weights[p]
            all_syms = set(old_w.keys()) | set(new_w.keys())
            turnover = sum(abs(new_w.get(s, 0.0) - old_w.get(s, 0.0)) for s in all_syms)
            self.cum_turnover[p] += turnover
            t_cost = min(0.50, turnover * cm)
            if t_cost > 0.0:
                self.nav[p] = max(1e-6, self.nav[p] * (1.0 - t_cost))
                self.hwm[p] = max(self.hwm[p], self.nav[p])
                dd = max(0.0, (self.hwm[p] - self.nav[p]) / max(self.hwm[p], 1e-12))
                self.drawdown[p] = dd
                self.max_drawdown[p] = max(self.max_drawdown[p], dd)
                self.discounted_log_wealth[p] += math.log1p(-t_cost)
            self.prev_weights[p] = new_w

        # 若当前步已有 nav_history 快照，同步扣完换手费后的净值以保证 nav 与历史轨迹末点一致
        if self.nav_history and self.nav_history[-1].get("step") == self.n_steps:
            for p in self.policies:
                self.nav_history[-1][p] = round(float(self.nav[p]), 6)

        return self._recompute_posterior()

    def step_shadow_ledgers(
        self,
        asset_returns: Mapping[str, float],
        target_weights_by_policy: Mapping[str, Mapping[str, float]],
    ) -> dict[str, float]:
        """Convenience single-step update: mark returns on prior weights, then record targets."""
        self.mark_returns(asset_returns)
        return self.record_targets(target_weights_by_policy)

    def blend_slot_weights(
        self,
        weights_by_policy: Mapping[str, Mapping[str, float]],
        *,
        budget: float | None = None,
        min_weight: float = 0.0,
        max_weight: float = 1.5,
    ) -> dict[str, float]:
        """Blend policy slot allocations via current Bayesian replicator posterior ``Pi_p(t)``."""
        active_pols = [p for p in self.policies if p in weights_by_policy]
        if not active_pols:
            return {}
        pol_sum = sum(self.posterior.get(p, 0.0) for p in active_pols)
        if pol_sum <= 1e-12:
            norm_pi = {p: 1.0 / len(active_pols) for p in active_pols}
        else:
            norm_pi = {p: self.posterior.get(p, 0.0) / pol_sum for p in active_pols}

        all_syms = sorted(
            {str(s) for p in active_pols for s in weights_by_policy[p].keys()}
        )
        blended: dict[str, float] = {}
        for sym in all_syms:
            w_val = sum(
                norm_pi[p] * float(weights_by_policy[p].get(sym, 0.0))
                for p in active_pols
            )
            if math.isfinite(w_val) and w_val > 1e-6:
                blended[sym] = min(float(max_weight), max(float(min_weight), w_val))

        if not blended:
            return {}

        if budget is not None and budget > 0.0:
            tot = sum(blended.values())
            if tot > float(budget) + 1e-9:
                scale = float(budget) / tot
                blended = {s: w * scale for s, w in blended.items()}

        return {s: round(float(w), 6) for s, w in blended.items() if w > 1e-6}

    def get_posterior_dict(self) -> dict[str, float]:
        return {p: round(float(self.posterior[p]), 6) for p in self.policies}

    def to_dict(self) -> dict:
        return {
            "policies": list(self.policies),
            "priors": [float(self.priors[p]) for p in self.policies],
            "cost_bps": float(self.cost_bps),
            "margin_rate_ann": float(self.margin_rate_ann),
            "discount_gamma": float(self.discount_gamma),
            "dd_penalty_lambda": float(self.dd_penalty_lambda),
            "eta_temperature": float(self.eta_temperature),
            "min_policy_weight": float(self.min_policy_weight),
            "nav": {p: float(self.nav[p]) for p in self.policies},
            "hwm": {p: float(self.hwm[p]) for p in self.policies},
            "drawdown": {p: float(self.drawdown[p]) for p in self.policies},
            "max_drawdown": {p: float(self.max_drawdown[p]) for p in self.policies},
            "discounted_log_wealth": {p: float(self.discounted_log_wealth[p]) for p in self.policies},
            "prev_weights": {
                p: {str(k): float(v) for k, v in self.prev_weights[p].items()}
                for p in self.policies
            },
            "cum_turnover": {p: float(self.cum_turnover[p]) for p in self.policies},
            "cum_margin_interest": {p: float(self.cum_margin_interest[p]) for p in self.policies},
            "posterior": {p: float(self.posterior[p]) for p in self.policies},
            "n_steps": int(self.n_steps),
            "nav_history": [dict(row) for row in self.nav_history[-self._max_history_len :]],
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> CounterfactualShadowLedgerAllocator:
        pols = tuple(str(p) for p in data.get("policies", DEFAULT_CSEVO_POLICIES))
        priors = data.get("priors", DEFAULT_CSEVO_PRIORS[: len(pols)])
        obj = cls(
            policies=pols,
            priors=priors,
            cost_bps=float(data.get("cost_bps", 10.0)),
            margin_rate_ann=float(data.get("margin_rate_ann", 0.065)),
            discount_gamma=float(data.get("discount_gamma", 0.992)),
            dd_penalty_lambda=float(data.get("dd_penalty_lambda", 2.5)),
            eta_temperature=float(data.get("eta_temperature", 6.0)),
            min_policy_weight=float(data.get("min_policy_weight", 0.05)),
        )
        for p in pols:
            obj.nav[p] = float(data.get("nav", {}).get(p, 1.0))
            obj.hwm[p] = float(data.get("hwm", {}).get(p, obj.nav[p]))
            obj.drawdown[p] = float(data.get("drawdown", {}).get(p, 0.0))
            obj.max_drawdown[p] = float(data.get("max_drawdown", {}).get(p, 0.0))
            obj.discounted_log_wealth[p] = float(data.get("discounted_log_wealth", {}).get(p, 0.0))
            obj.prev_weights[p] = {
                str(k): float(v)
                for k, v in data.get("prev_weights", {}).get(p, {}).items()
            }
            obj.cum_turnover[p] = float(data.get("cum_turnover", {}).get(p, 0.0))
            obj.cum_margin_interest[p] = float(data.get("cum_margin_interest", {}).get(p, 0.0))
            obj.posterior[p] = float(data.get("posterior", {}).get(p, obj.priors[p]))
        obj.n_steps = int(data.get("n_steps", 0))
        raw_hist = data.get("nav_history")
        if isinstance(raw_hist, list):
            parsed_hist: list[dict[str, float | int]] = []
            for row in raw_hist[-obj._max_history_len :]:
                if not isinstance(row, Mapping):
                    continue
                raw_step = row.get("step")
                try:
                    step_num = int(raw_step) if raw_step is not None and not isinstance(raw_step, bool) else (len(parsed_hist) + 1)
                except (TypeError, ValueError):
                    step_num = len(parsed_hist) + 1
                item: dict[str, float | int] = {"step": step_num}
                valid_entry = False
                for p in pols:
                    raw_v = row.get(p)
                    if raw_v is None or isinstance(raw_v, bool):
                        continue
                    try:
                        fv = float(raw_v)
                    except (TypeError, ValueError):
                        continue
                    if math.isfinite(fv) and fv > 0.0:
                        item[p] = round(fv, 6)
                        valid_entry = True
                if valid_entry:
                    parsed_hist.append(item)
            obj.nav_history = parsed_hist
        return obj
