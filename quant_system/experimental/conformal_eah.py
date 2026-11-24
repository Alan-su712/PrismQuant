"""FACI-AdaHedge: Feedback-Purged Adaptive Conformal Inference + AdaHedge Meta-Learner.

Proprietary Self-Evolving Engine #1:
  - Strict Purged Embargo Queue: predictions logged at ``step_t`` carry
    ``settle_step = step_t + horizon_bars`` (default ``5``) and NEVER update
    expert weights or conformal residuals until ``current_step >= settle_step``.
  - Parameter-free AdaHedge (de Rooij et al. 2014): adaptive learning rate
    ``eta_t = ln(E) / max(Delta_t, 0.05)`` from cumulative mixability gap
    ``Delta_t``, combined with Prior-Anchored KL projection keeping at least
    ``anchor_weight = 0.58`` on Expert 0 (``BaseScore``).
  - Gibbs-Candès Adaptive Conformal Inference (ACI): online miscoverage
    controller ``alpha_{t+1} = clip(alpha_t + gamma * (alpha_target - err_ind), 0.05, 0.35)``
    producing uncertainty-calibrated lower-confidence-bound (LCB) edges.
"""

from __future__ import annotations

import math
from typing import Mapping, Sequence

import numpy as np

DEFAULT_FACI_EXPERTS: tuple[str, ...] = (
    "BaseScore",
    "HermLevy",
    "KalmanSNR",
    "HurstAlign",
    "KoopmanMode",
    "SymEvo",
)


def _cross_sectional_zscore(vals: np.ndarray) -> np.ndarray:
    """Standardize a cross-sectional vector cleanly with finite clipping."""
    arr = np.asarray(vals, dtype=np.float64)
    arr = np.where(np.isfinite(arr), arr, 0.0)
    if len(arr) <= 1:
        return np.clip(arr, -3.0, 3.0)
    std = float(np.std(arr))
    if std <= 1e-10:
        return np.zeros_like(arr)
    return np.clip((arr - float(np.mean(arr))) / std, -3.0, 3.0)


def _alignment_loss(pred: np.ndarray, realized: np.ndarray) -> float:
    """Bounded directional/cross-sectional alignment loss in ``[0.0, 1.0]``."""
    p = np.asarray(pred, dtype=np.float64)
    y = np.asarray(realized, dtype=np.float64)
    if len(p) == 0:
        return 0.5
    if len(p) == 1:
        # Scalar sign/magnitude agreement loss
        prod = float(np.tanh(p[0]) * np.tanh(y[0]))
        return float(np.clip(0.5 * (1.0 - prod), 0.0, 1.0))
    pc = p - float(np.mean(p))
    yc = y - float(np.mean(y))
    pn = float(np.linalg.norm(pc))
    yn = float(np.linalg.norm(yc))
    if pn <= 1e-10 or yn <= 1e-10:
        return 0.5
    corr = float(np.dot(pc, yc) / (pn * yn))
    return float(np.clip(0.5 * (1.0 - corr), 0.0, 1.0))


class FACIAdaHedgeEngine:
    """Purged-Embargo AdaHedge expert combiner + Gibbs-Candès ACI calibrator."""

    def __init__(
        self,
        expert_names: Sequence[str] = DEFAULT_FACI_EXPERTS,
        *,
        horizon_bars: int = 5,
        anchor_weight: float = 0.58,
        alpha_target: float = 0.15,
        aci_gamma: float = 0.04,
        conformal_window: int = 80,
        mixability_floor: float = 0.05,
        lcb_scale: float = 0.25,
    ) -> None:
        names = tuple(str(x) for x in expert_names)
        if not names:
            raise ValueError("expert_names must be non-empty")
        self.expert_names: tuple[str, ...] = names
        self.n_experts: int = len(names)
        self.horizon_bars: int = max(1, int(horizon_bars))
        self.anchor_weight: float = float(np.clip(anchor_weight, 0.0, 1.0))
        self.alpha_target: float = float(np.clip(alpha_target, 0.05, 0.35))
        self.aci_gamma: float = max(1e-4, float(aci_gamma))
        self.conformal_window: int = max(10, int(conformal_window))
        self.mixability_floor: float = max(1e-4, float(mixability_floor))
        self.lcb_scale: float = max(0.0, float(lcb_scale))

        # Prior distribution anchored on Expert 0 (BaseScore)
        self.prior: np.ndarray = self._build_prior(self.n_experts, self.anchor_weight)
        self.weights: np.ndarray = self.prior.copy()
        self.cum_losses: np.ndarray = np.zeros(self.n_experts, dtype=np.float64)
        self.mixability_gap: float = 0.0

        # Gibbs-Candès ACI state
        self.alpha_t: float = self.alpha_target
        self.residuals: list[float] = []

        # Strictly purged embargo queue
        self.pending_queue: list[dict] = []
        self.n_settled: int = 0
        self.last_settled_step: int = -1

    @staticmethod
    def _build_prior(n_experts: int, anchor_weight: float) -> np.ndarray:
        if n_experts == 1:
            return np.array([1.0], dtype=np.float64)
        p = np.full(n_experts, (1.0 - anchor_weight) / float(n_experts - 1), dtype=np.float64)
        p[0] = anchor_weight
        return p / float(np.sum(p))

    def _prior_anchored_kl_project(self, raw_weights: np.ndarray) -> np.ndarray:
        """Exact KL projection of ``raw_weights`` onto ``{w in Simplex: w[0] >= anchor_weight}``."""
        w = np.maximum(np.asarray(raw_weights, dtype=np.float64), 1e-15)
        w = w / float(np.sum(w))
        if self.n_experts == 1:
            return np.array([1.0], dtype=np.float64)
        if float(w[0]) >= self.anchor_weight - 1e-12:
            return w
        rest_sum = float(np.sum(w[1:]))
        out = np.empty_like(w)
        out[0] = self.anchor_weight
        if rest_sum <= 1e-15:
            out[1:] = (1.0 - self.anchor_weight) / float(self.n_experts - 1)
        else:
            out[1:] = (1.0 - self.anchor_weight) * (w[1:] / rest_sum)
        return out / float(np.sum(out))

    def current_eta(self) -> float:
        """Parameter-free AdaHedge learning rate ``ln(E) / max(Delta_t, 0.05)``."""
        return float(math.log(max(self.n_experts, 2)) / max(self.mixability_gap, self.mixability_floor))

    def current_quantile(self) -> float:
        """Empirical ``(1 - alpha_t)`` conformal nonconformity quantile."""
        if len(self.residuals) < 3:
            return 0.85
        q_level = float(np.clip(1.0 - self.alpha_t, 0.0, 1.0))
        arr = np.asarray(self.residuals, dtype=np.float64)
        return float(np.quantile(arr, q_level))

    def get_weights_dict(self) -> dict[str, float]:
        """Return expert weights as a JSON-friendly dictionary."""
        return {name: round(float(w), 6) for name, w in zip(self.expert_names, self.weights)}

    def _extract_expert_vector(self, sig: Sequence[float] | Mapping[str, float]) -> np.ndarray:
        if isinstance(sig, Mapping):
            vec = np.array(
                [float(sig.get(name, 0.0)) for name in self.expert_names],
                dtype=np.float64,
            )
        else:
            vec = np.asarray(sig, dtype=np.float64).reshape(-1)
            if len(vec) != self.n_experts:
                raise ValueError(f"Expected {self.n_experts} expert values, got {len(vec)}")
        return np.clip(np.where(np.isfinite(vec), vec, 0.0), -4.0, 4.0)

    def predict_and_enqueue(
        self,
        step_t: int,
        signals_by_sym: Mapping[str, Sequence[float] | Mapping[str, float]],
        prices_by_sym: Mapping[str, float] | None = None,
        *,
        enqueue: bool = True,
    ) -> dict[str, dict[str, float]]:
        """Combine expert signals into conformal LCB edges and push onto embargo queue."""
        q_hat = self.current_quantile()
        out: dict[str, dict[str, float]] = {}
        queued_signals: dict[str, list[float]] = {}
        queued_preds: dict[str, float] = {}
        queued_prices: dict[str, float] = {}

        for sym in sorted(signals_by_sym.keys()):
            vec = self._extract_expert_vector(signals_by_sym[sym])
            pred = float(np.dot(self.weights, vec))
            lcb = float(pred - self.lcb_scale * q_hat)
            out[sym] = {
                "score_adj": pred,
                "lcb_edge": lcb,
                "conformal_radius": q_hat,
            }
            if enqueue and prices_by_sym is not None and sym in prices_by_sym:
                px = float(prices_by_sym[sym])
                if math.isfinite(px) and px > 0.0:
                    queued_signals[sym] = [float(x) for x in vec]
                    queued_preds[sym] = pred
                    queued_prices[sym] = px

        if enqueue and queued_prices:
            self.pending_queue.append(
                {
                    "step_t": int(step_t),
                    "settle_step": int(step_t) + self.horizon_bars,
                    "signals_by_sym": queued_signals,
                    "pred_by_sym": queued_preds,
                    "entry_prices": queued_prices,
                }
            )
        return out

    def settle(
        self,
        current_step: int,
        current_prices: Mapping[str, float] | None = None,
        *,
        realized_returns: Mapping[str, float] | None = None,
    ) -> int:
        """Settle ONLY matured embargoed items where ``current_step >= settle_step``.

        Returns the number of settled records.
        """
        cur_step = int(current_step)
        if not self.pending_queue:
            return 0

        matured: list[dict] = []
        still_pending: list[dict] = []
        for item in self.pending_queue:
            if cur_step >= int(item["settle_step"]):
                matured.append(item)
            else:
                still_pending.append(item)

        if not matured:
            return 0

        self.pending_queue = still_pending
        settled_count = 0

        for item in matured:
            entry_prices: dict[str, float] = item["entry_prices"]
            sig_map: dict[str, list[float]] = item["signals_by_sym"]
            pred_map: dict[str, float] = item["pred_by_sym"]

            syms: list[str] = []
            rets_list: list[float] = []
            for sym in sorted(sig_map.keys()):
                if realized_returns is not None and sym in realized_returns:
                    r = float(realized_returns[sym])
                    if math.isfinite(r):
                        syms.append(sym)
                        rets_list.append(r)
                elif current_prices is not None and sym in current_prices and sym in entry_prices:
                    p_now = float(current_prices[sym])
                    p_ent = float(entry_prices[sym])
                    if math.isfinite(p_now) and p_now > 0.0 and p_ent > 0.0:
                        syms.append(sym)
                        rets_list.append(p_now / p_ent - 1.0)

            if not syms:
                continue

            raw_rets = np.asarray(rets_list, dtype=np.float64)
            if len(syms) >= 2:
                y_z = _cross_sectional_zscore(raw_rets)
            else:
                y_z = np.clip(raw_rets / 0.03, -3.0, 3.0)

            mat = np.asarray([sig_map[s] for s in syms], dtype=np.float64)  # (K, E)
            losses = np.array(
                [_alignment_loss(mat[:, e], y_z) for e in range(self.n_experts)],
                dtype=np.float64,
            )

            # 1. AdaHedge parameter-free update
            eta_t = self.current_eta()
            hedge_loss = float(np.dot(self.weights, losses))

            # Log-sum-exp stabilized mix loss: m_t = -(1/eta) * ln(sum w_e exp(-eta l_e))
            scaled = -eta_t * losses
            shift = float(np.max(scaled))
            weighted_exp = float(np.dot(self.weights, np.exp(scaled - shift)))
            mix_loss = -(shift + math.log(max(weighted_exp, 1e-300))) / eta_t
            delta_t = max(0.0, hedge_loss - mix_loss)

            self.mixability_gap += delta_t
            self.cum_losses += losses

            eta_next = self.current_eta()
            # Prior-anchored exponential weights -> KL projection onto w[0] >= anchor_weight
            shifted_L = self.cum_losses - float(np.min(self.cum_losses))
            log_w_raw = np.log(np.maximum(self.prior, 1e-15)) - eta_next * shifted_L
            log_w_raw -= float(np.max(log_w_raw))
            w_tilde = np.exp(np.clip(log_w_raw, -500.0, 0.0))
            self.weights = self._prior_anchored_kl_project(w_tilde)

            # 2. Gibbs-Candès Adaptive Conformal Inference (ACI)
            pred_vec = np.asarray([float(pred_map[s]) for s in syms], dtype=np.float64)
            err_t = float(np.clip(np.mean(np.abs(y_z - pred_vec)), 0.0, 4.0))
            q_hat = self.current_quantile()
            err_ind = 1.0 if err_t > q_hat else 0.0
            self.alpha_t = float(
                np.clip(
                    self.alpha_t + self.aci_gamma * (self.alpha_target - err_ind),
                    0.05,
                    0.35,
                )
            )
            self.residuals.append(err_t)
            if len(self.residuals) > self.conformal_window:
                self.residuals = self.residuals[-self.conformal_window :]

            self.n_settled += 1
            self.last_settled_step = cur_step
            settled_count += 1

        return settled_count

    def to_dict(self) -> dict:
        """Serialize full engine state to a JSON-compatible dictionary."""
        return {
            "expert_names": list(self.expert_names),
            "horizon_bars": self.horizon_bars,
            "anchor_weight": self.anchor_weight,
            "alpha_target": self.alpha_target,
            "aci_gamma": self.aci_gamma,
            "conformal_window": self.conformal_window,
            "mixability_floor": self.mixability_floor,
            "lcb_scale": self.lcb_scale,
            "weights": [float(x) for x in self.weights],
            "cum_losses": [float(x) for x in self.cum_losses],
            "mixability_gap": float(self.mixability_gap),
            "alpha_t": float(self.alpha_t),
            "residuals": [float(x) for x in self.residuals],
            "pending_queue": [
                {
                    "step_t": int(it["step_t"]),
                    "settle_step": int(it["settle_step"]),
                    "signals_by_sym": {k: [float(v) for v in vals] for k, vals in it["signals_by_sym"].items()},
                    "pred_by_sym": {k: float(v) for k, v in it["pred_by_sym"].items()},
                    "entry_prices": {k: float(v) for k, v in it["entry_prices"].items()},
                }
                for it in self.pending_queue
            ],
            "n_settled": int(self.n_settled),
            "last_settled_step": int(self.last_settled_step),
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> FACIAdaHedgeEngine:
        """Restore exact ``FACIAdaHedgeEngine`` state from serialized dict."""
        obj = cls(
            expert_names=data.get("expert_names", DEFAULT_FACI_EXPERTS),
            horizon_bars=int(data.get("horizon_bars", 5)),
            anchor_weight=float(data.get("anchor_weight", 0.58)),
            alpha_target=float(data.get("alpha_target", 0.15)),
            aci_gamma=float(data.get("aci_gamma", 0.04)),
            conformal_window=int(data.get("conformal_window", 80)),
            mixability_floor=float(data.get("mixability_floor", 0.05)),
            lcb_scale=float(data.get("lcb_scale", 0.25)),
        )
        w = np.asarray(data.get("weights", obj.prior), dtype=np.float64)
        if len(w) == obj.n_experts and np.all(np.isfinite(w)):
            w_sum = float(np.sum(w))
            if w_sum > 0.0:
                obj.weights = w.copy() if abs(w_sum - 1.0) <= 1e-12 else (w / w_sum)
        cl = np.asarray(data.get("cum_losses", np.zeros(obj.n_experts)), dtype=np.float64)
        if len(cl) == obj.n_experts and np.all(np.isfinite(cl)):
            obj.cum_losses = cl
        obj.mixability_gap = max(0.0, float(data.get("mixability_gap", 0.0)))
        obj.alpha_t = float(np.clip(float(data.get("alpha_t", obj.alpha_target)), 0.05, 0.35))
        obj.residuals = [float(x) for x in data.get("residuals", []) if math.isfinite(float(x))]
        obj.pending_queue = [
            {
                "step_t": int(it["step_t"]),
                "settle_step": int(it["settle_step"]),
                "signals_by_sym": {str(k): [float(v) for v in vals] for k, vals in it["signals_by_sym"].items()},
                "pred_by_sym": {str(k): float(v) for k, v in it["pred_by_sym"].items()},
                "entry_prices": {str(k): float(v) for k, v in it["entry_prices"].items()},
            }
            for it in data.get("pending_queue", [])
        ]
        obj.n_settled = int(data.get("n_settled", 0))
        obj.last_settled_step = int(data.get("last_settled_step", -1))
        return obj
