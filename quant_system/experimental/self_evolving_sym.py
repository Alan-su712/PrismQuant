"""SE-SymEvo: Dimensionally-Typed Symbolic GP + Shadow Probationary Nursery.

Proprietary Self-Evolving Engine #2:
  - Evolves dimensionally-typed symbolic AST expression trees (depth 2-3) over
    7 dimensionless normalized basis features:
      ("BaseScore", "HermLevy", "KalmanSNR", "HurstAlign", "KoopmanMode",
       "RelMomRS", "MeanRevZ")
    using 6 bounded dimensionless operators:
      ("inter_prod", "diff_gate", "harmonic", "regime_cond",
       "signed_pow_sum", "soft_rank_diff").
  - Fitness incorporates MDL complexity penalty ``-0.004 * complexity`` and
    mutual-correlation orthogonality penalty against top elites.
  - Shadow Probationary Nursery (影子育苗观察舱): every newborn mutated,
    crossed, or immigrant organism starts with ``is_graduated == False`` and
    strictly ``0.0`` active weight until:
      ``n_settled >= 25`` AND ``ema_ic > 0.02`` AND ``oos_t_stat >= 1.6``.
  - Purged 5-bar cross-sectional Rank IC settlement queue + Speciation Epoch
    every 25 settled steps culling the bottom 25% mature underperformers,
    breeding top elites via crossover/mutation + 1 fresh immigrant.
"""

from __future__ import annotations

import copy
import math
import random
from typing import Mapping, Sequence

import numpy as np

BASIS_FEATURES: tuple[str, ...] = (
    "BaseScore",
    "HermLevy",
    "KalmanSNR",
    "HurstAlign",
    "KoopmanMode",
    "RelMomRS",
    "MeanRevZ",
)

OPERATORS: tuple[str, ...] = (
    "inter_prod",
    "diff_gate",
    "harmonic",
    "regime_cond",
    "signed_pow_sum",
    "soft_rank_diff",
)


def _average_ranks(x: np.ndarray) -> np.ndarray:
    """Fast pure-NumPy average-tie ranking for Spearman Rank IC."""
    arr = np.asarray(x, dtype=np.float64)
    n = len(arr)
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(arr, kind="mergesort")
    sorted_vals = arr[order]
    ranks = np.empty(n, dtype=np.float64)
    i = 0
    while i < n:
        j = i + 1
        while j < n and sorted_vals[j] == sorted_vals[i]:
            j += 1
        avg_r = 0.5 * (i + j - 1)
        ranks[order[i:j]] = avg_r
        i = j
    return ranks


def spearman_rank_ic(pred: np.ndarray, target: np.ndarray) -> float:
    """Cross-sectional Spearman Rank IC in ``[-1.0, 1.0]``."""
    p = np.asarray(pred, dtype=np.float64)
    y = np.asarray(target, dtype=np.float64)
    if len(p) < 3 or len(p) != len(y):
        return 0.0
    mask = np.isfinite(p) & np.isfinite(y)
    if int(np.sum(mask)) < 3:
        return 0.0
    rp = _average_ranks(p[mask])
    ry = _average_ranks(y[mask])
    rpc = rp - float(np.mean(rp))
    ryc = ry - float(np.mean(ry))
    denom = float(np.linalg.norm(rpc) * np.linalg.norm(ryc))
    if denom <= 1e-12:
        return 0.0
    return float(np.clip(np.dot(rpc, ryc) / denom, -1.0, 1.0))


def _pearson_corr(a: np.ndarray, b: np.ndarray) -> float:
    if len(a) < 3 or len(a) != len(b):
        return 0.0
    ac = a - float(np.mean(a))
    bc = b - float(np.mean(b))
    denom = float(np.linalg.norm(ac) * np.linalg.norm(bc))
    if denom <= 1e-12:
        return 0.0
    return float(np.clip(np.dot(ac, bc) / denom, -1.0, 1.0))


def _eval_ast(node: dict, feat_map: Mapping[str, np.ndarray], n_obs: int) -> np.ndarray:
    op = node["op"]
    if op == "var":
        name = str(node["name"])
        sign = float(node.get("sign", 1.0))
        arr = feat_map.get(name)
        if arr is None:
            return np.zeros(n_obs, dtype=np.float64)
        clean = np.where(np.isfinite(arr), arr, 0.0)
        return np.clip(sign * clean, -3.0, 3.0)

    a = _eval_ast(node["left"], feat_map, n_obs)
    b = _eval_ast(node["right"], feat_map, n_obs)

    if op == "inter_prod":
        out = np.tanh(a * b)
    elif op == "diff_gate":
        sig_b = 1.0 / (1.0 + np.exp(-np.clip(2.0 * b, -20.0, 20.0)))
        out = a * sig_b
    elif op == "harmonic":
        out = (2.0 * a * b) / (np.abs(a) + np.abs(b) + 0.5)
    elif op == "regime_cond":
        out = np.where(b >= 0.0, a, -0.5 * a)
    elif op == "signed_pow_sum":
        s = a + b
        out = np.sign(s) * np.sqrt(np.abs(s) + 1e-8) * 0.75
    elif op == "soft_rank_diff":
        out = np.tanh(a - b)
    else:
        out = 0.5 * (a + b)

    return np.clip(np.where(np.isfinite(out), out, 0.0), -3.0, 3.0)


def _ast_complexity(node: dict) -> int:
    if node["op"] == "var":
        return 1
    return 1 + _ast_complexity(node["left"]) + _ast_complexity(node["right"])


def _ast_depth(node: dict) -> int:
    if node["op"] == "var":
        return 0
    return 1 + max(_ast_depth(node["left"]), _ast_depth(node["right"]))


def _ast_formula(node: dict) -> str:
    op = node["op"]
    if op == "var":
        sign = float(node.get("sign", 1.0))
        return f"-{node['name']}" if sign < 0.0 else str(node["name"])
    lf = _ast_formula(node["left"])
    rf = _ast_formula(node["right"])
    if op == "inter_prod":
        return f"tanh({lf} * {rf})"
    if op == "diff_gate":
        return f"({lf} * sig(2*{rf}))"
    if op == "harmonic":
        return f"harm({lf}, {rf})"
    if op == "regime_cond":
        return f"cond({rf}>=0 ? {lf} : -0.5*{lf})"
    if op == "signed_pow_sum":
        return f"spow({lf} + {rf})"
    if op == "soft_rank_diff":
        return f"tanh({lf} - {rf})"
    return f"{op}({lf}, {rf})"


def _random_tree(rng: random.Random, target_depth: int, cur_depth: int = 0) -> dict:
    if cur_depth >= target_depth:
        return {
            "op": "var",
            "name": rng.choice(BASIS_FEATURES),
            "sign": rng.choice((1.0, 1.0, 1.0, -1.0)),
        }
    op = rng.choice(OPERATORS)
    # Keep trees balanced within depth 2..3
    if cur_depth == 0:
        left_depth = target_depth
        right_depth = rng.choice((target_depth, max(1, target_depth - 1)))
    else:
        left_depth = target_depth
        right_depth = rng.choice((cur_depth + 1, target_depth))
    return {
        "op": op,
        "left": _random_tree(rng, left_depth, cur_depth + 1),
        "right": _random_tree(rng, right_depth, cur_depth + 1),
    }


def _collect_paths(node: dict, prefix: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], int]]:
    paths = [(prefix, len(prefix))]
    if node["op"] != "var":
        paths.extend(_collect_paths(node["left"], prefix + ("left",)))
        paths.extend(_collect_paths(node["right"], prefix + ("right",)))
    return paths


def _get_subtree(tree: dict, path: tuple[str, ...]) -> dict:
    cur = tree
    for step in path:
        cur = cur[step]
    return cur


def _set_subtree(tree: dict, path: tuple[str, ...], new_sub: dict) -> dict:
    if not path:
        return copy.deepcopy(new_sub)
    out = copy.deepcopy(tree)
    cur = out
    for step in path[:-1]:
        cur = cur[step]
    cur[path[-1]] = copy.deepcopy(new_sub)
    return out


def _clamp_tree_depth(node: dict, rng: random.Random, max_depth: int = 3, cur_depth: int = 0) -> dict:
    if node["op"] == "var":
        return copy.deepcopy(node)
    if cur_depth >= max_depth:
        # Collapse deeper subtree into a terminal feature leaf
        return {
            "op": "var",
            "name": rng.choice(BASIS_FEATURES),
            "sign": rng.choice((1.0, -1.0)),
        }
    return {
        "op": node["op"],
        "left": _clamp_tree_depth(node["left"], rng, max_depth, cur_depth + 1),
        "right": _clamp_tree_depth(node["right"], rng, max_depth, cur_depth + 1),
    }


def _ensure_min_depth(node: dict, rng: random.Random, min_depth: int = 2) -> dict:
    tree = copy.deepcopy(node)
    if _ast_depth(tree) >= min_depth:
        return tree
    while _ast_depth(tree) < min_depth:
        tree = {
            "op": rng.choice(OPERATORS),
            "left": tree,
            "right": _random_tree(rng, min_depth - 1, cur_depth=0),
        }
    return _clamp_tree_depth(tree, rng, max_depth=3)


class SymbolicOrganism:
    """Single symbolic alpha AST organism with Probationary Nursery tracking."""

    def __init__(
        self,
        organism_id: str,
        tree: dict,
        *,
        generation_born: int = 0,
        is_graduated: bool = False,
        n_settled: int = 0,
        ema_ic: float = 0.0,
        ic_sum: float = 0.0,
        ic_sq_sum: float = 0.0,
        ic_history: Sequence[float] = (),
        mdl_penalty: float = 0.004,
    ) -> None:
        self.organism_id = str(organism_id)
        self.tree = copy.deepcopy(tree)
        self.generation_born = int(generation_born)
        self.is_graduated = bool(is_graduated)
        self.n_settled = int(n_settled)
        self.ema_ic = float(ema_ic)
        self.ic_sum = float(ic_sum)
        self.ic_sq_sum = float(ic_sq_sum)
        self.ic_history = [float(x) for x in ic_history][-80:]
        self.mdl_penalty = float(mdl_penalty)
        self.last_ortho_penalty: float = 0.0

    def complexity(self) -> int:
        return _ast_complexity(self.tree)

    def depth(self) -> int:
        return _ast_depth(self.tree)

    def formula(self) -> str:
        return _ast_formula(self.tree)

    def oos_t_stat(self) -> float:
        """Out-of-sample t-statistic across all settled cross-sectional Rank ICs."""
        n = self.n_settled
        if n < 2:
            return 0.0
        mean_ic = self.ic_sum / float(n)
        var_ic = max(0.0, (self.ic_sq_sum - float(n) * mean_ic * mean_ic) / float(n - 1))
        se = math.sqrt(var_ic / float(n))
        if se <= 1e-8:
            if abs(mean_ic) <= 1e-12:
                return 0.0
            return float(np.clip(math.copysign(10.0, mean_ic), -10.0, 10.0))
        return float(np.clip(mean_ic / se, -15.0, 15.0))

    def fitness(self, corr_penalty: float | None = None) -> float:
        """MDL & orthogonality penalized fitness: ``ema_ic - 0.004 * complexity - corr_penalty``."""
        cp = self.last_ortho_penalty if corr_penalty is None else float(corr_penalty)
        return float(self.ema_ic - self.mdl_penalty * float(self.complexity()) - cp)

    def evaluate(self, feature_matrix: Mapping[str, np.ndarray]) -> np.ndarray:
        """Evaluate AST over dict ``{feature_name: (N,) array}`` -> standardized ``(N,)``."""
        if not feature_matrix:
            return np.zeros(0, dtype=np.float64)
        first = next(iter(feature_matrix.values()))
        n_obs = len(first)
        if n_obs == 0:
            return np.zeros(0, dtype=np.float64)
        raw = _eval_ast(self.tree, feature_matrix, n_obs)
        if n_obs >= 2:
            std = float(np.std(raw))
            if std > 1e-10:
                raw = (raw - float(np.mean(raw))) / std
        return np.clip(raw, -3.0, 3.0)

    def update_ic(
        self,
        rank_ic: float,
        *,
        ema_alpha: float = 0.12,
        probation_min_settled: int = 25,
        graduation_min_ic: float = 0.02,
        graduation_min_tstat: float = 1.6,
    ) -> bool:
        """Update OOS IC statistics and evaluate Probationary Nursery graduation.

        Returns ``True`` iff this settlement newly graduated the organism.
        """
        ic = float(np.clip(rank_ic if math.isfinite(rank_ic) else 0.0, -1.0, 1.0))
        self.n_settled += 1
        self.ic_sum += ic
        self.ic_sq_sum += ic * ic
        if self.n_settled == 1:
            self.ema_ic = ic
        else:
            self.ema_ic = (1.0 - ema_alpha) * self.ema_ic + ema_alpha * ic
        self.ic_history.append(ic)
        if len(self.ic_history) > 80:
            self.ic_history = self.ic_history[-80:]

        if (
            not self.is_graduated
            and self.n_settled >= probation_min_settled
            and self.ema_ic > graduation_min_ic
            and self.oos_t_stat() >= graduation_min_tstat
        ):
            self.is_graduated = True
            return True
        return False

    def to_dict(self) -> dict:
        return {
            "organism_id": self.organism_id,
            "tree": copy.deepcopy(self.tree),
            "generation_born": int(self.generation_born),
            "is_graduated": bool(self.is_graduated),
            "n_settled": int(self.n_settled),
            "ema_ic": float(self.ema_ic),
            "ic_sum": float(self.ic_sum),
            "ic_sq_sum": float(self.ic_sq_sum),
            "ic_history": [float(x) for x in self.ic_history],
            "mdl_penalty": float(self.mdl_penalty),
            "last_ortho_penalty": float(self.last_ortho_penalty),
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> SymbolicOrganism:
        org = cls(
            organism_id=str(data["organism_id"]),
            tree=dict(data["tree"]),
            generation_born=int(data.get("generation_born", 0)),
            is_graduated=bool(data.get("is_graduated", False)),
            n_settled=int(data.get("n_settled", 0)),
            ema_ic=float(data.get("ema_ic", 0.0)),
            ic_sum=float(data.get("ic_sum", 0.0)),
            ic_sq_sum=float(data.get("ic_sq_sum", 0.0)),
            ic_history=data.get("ic_history", ()),
            mdl_penalty=float(data.get("mdl_penalty", 0.004)),
        )
        org.last_ortho_penalty = float(data.get("last_ortho_penalty", 0.0))
        return org


class SelfEvolvingSymbolicEngine:
    """Self-evolving symbolic GP population with Shadow Probationary Nursery."""

    def __init__(
        self,
        *,
        population_size: int = 12,
        horizon_bars: int = 5,
        probation_min_settled: int = 25,
        graduation_min_ic: float = 0.02,
        graduation_min_tstat: float = 1.6,
        speciation_interval: int = 25,
        mdl_penalty: float = 0.004,
        ortho_penalty_weight: float = 0.03,
        ema_alpha: float = 0.12,
        seed: int = 42,
        init_population: bool = True,
    ) -> None:
        self.population_size = max(4, int(population_size))
        self.horizon_bars = max(1, int(horizon_bars))
        self.probation_min_settled = max(1, int(probation_min_settled))
        self.graduation_min_ic = float(graduation_min_ic)
        self.graduation_min_tstat = float(graduation_min_tstat)
        self.speciation_interval = max(1, int(speciation_interval))
        self.mdl_penalty = float(mdl_penalty)
        self.ortho_penalty_weight = float(ortho_penalty_weight)
        self.ema_alpha = float(ema_alpha)
        self.seed = int(seed)
        self._rng = random.Random(self.seed)

        self.generation: int = 0
        self.settled_steps: int = 0
        self.total_culled: int = 0
        self.total_graduated: int = 0
        self._next_org_seq: int = 0

        self.organisms: list[SymbolicOrganism] = []
        self.pending_queue: list[dict] = []
        self._last_cross_preds: dict[str, list[float]] = {}

        if init_population:
            self._seed_initial_population()

    def _new_org_id(self, prefix: str = "org") -> str:
        self._next_org_seq += 1
        return f"{prefix}_g{self.generation}_{self._next_org_seq}"

    def _seed_initial_population(self) -> None:
        # Domain-informed initial blueprints (depth 2) + random depth 2-3 explorers;
        # ALL start in the Shadow Probationary Nursery (is_graduated=False, weight=0.0).
        seed_trees: list[dict] = [
            {
                "op": "diff_gate",
                "left": {"op": "signed_pow_sum", "left": {"op": "var", "name": "KalmanSNR", "sign": 1.0}, "right": {"op": "var", "name": "RelMomRS", "sign": 1.0}},
                "right": {"op": "var", "name": "HurstAlign", "sign": 1.0},
            },
            {
                "op": "harmonic",
                "left": {"op": "var", "name": "BaseScore", "sign": 1.0},
                "right": {"op": "signed_pow_sum", "left": {"op": "var", "name": "HermLevy", "sign": 1.0}, "right": {"op": "var", "name": "KoopmanMode", "sign": 1.0}},
            },
            {
                "op": "regime_cond",
                "left": {"op": "soft_rank_diff", "left": {"op": "var", "name": "KalmanSNR", "sign": 1.0}, "right": {"op": "var", "name": "MeanRevZ", "sign": -1.0}},
                "right": {"op": "var", "name": "KoopmanMode", "sign": 1.0},
            },
            {
                "op": "inter_prod",
                "left": {"op": "var", "name": "HermLevy", "sign": 1.0},
                "right": {"op": "diff_gate", "left": {"op": "var", "name": "BaseScore", "sign": 1.0}, "right": {"op": "var", "name": "HurstAlign", "sign": 1.0}},
            },
        ]
        for tree in seed_trees[: self.population_size]:
            self.organisms.append(
                SymbolicOrganism(
                    self._new_org_id("seed"),
                    tree,
                    generation_born=0,
                    is_graduated=False,
                    mdl_penalty=self.mdl_penalty,
                )
            )
        while len(self.organisms) < self.population_size:
            depth = self._rng.choice((2, 2, 3))
            tree = _random_tree(self._rng, target_depth=depth)
            self.organisms.append(
                SymbolicOrganism(
                    self._new_org_id("init"),
                    tree,
                    generation_born=0,
                    is_graduated=False,
                    mdl_penalty=self.mdl_penalty,
                )
            )

    def add_organism(self, tree: dict, *, organism_id: str | None = None) -> SymbolicOrganism:
        """Add an explicit candidate AST into the Shadow Probationary Nursery."""
        oid = organism_id or self._new_org_id("custom")
        org = SymbolicOrganism(
            oid,
            tree,
            generation_born=self.generation,
            is_graduated=False,
            mdl_penalty=self.mdl_penalty,
        )
        self.organisms.append(org)
        return org

    def active_weights(self) -> dict[str, float]:
        """Compute active ensemble weights across organisms.

        Hard Probationary Nursery Invariant:
          Any organism with ``is_graduated == False`` or
          ``n_settled < probation_min_settled`` receives STRICTLY ``0.0`` weight.
        """
        weights = {org.organism_id: 0.0 for org in self.organisms}
        eligible = [
            org
            for org in self.organisms
            if org.is_graduated and org.n_settled >= self.probation_min_settled
        ]
        if not eligible:
            return weights

        raw_scores: list[tuple[SymbolicOrganism, float]] = []
        for org in eligible:
            fit = org.fitness()
            if fit > 0.0:
                raw_scores.append((org, fit))
        if not raw_scores:
            # All graduated organisms temporarily <= 0 fitness: use softmax over positive ema_ic
            pos = [(org, max(0.0, org.ema_ic)) for org in eligible if org.ema_ic > 0.0]
            if not pos:
                return weights
            raw_scores = pos

        vals = np.array([s for _, s in raw_scores], dtype=np.float64)
        # Mild temperature softmax weighted by positive fitness
        shifted = (vals - float(np.max(vals))) * 15.0
        probs = np.exp(np.clip(shifted, -50.0, 0.0)) * np.maximum(vals, 1e-6)
        tot = float(np.sum(probs))
        if tot <= 1e-15:
            return weights
        for (org, _), p in zip(raw_scores, probs / tot):
            weights[org.organism_id] = float(p)
        return weights

    def _to_feature_matrix(
        self,
        symbols: Sequence[str],
        features_by_sym: Mapping[str, Mapping[str, float]],
    ) -> dict[str, np.ndarray]:
        return {
            fname: np.array(
                [float(features_by_sym[s].get(fname, 0.0)) for s in symbols],
                dtype=np.float64,
            )
            for fname in BASIS_FEATURES
        }

    def predict_ensemble(
        self,
        features_by_sym: Mapping[str, Mapping[str, float]],
    ) -> dict[str, float]:
        """Evaluate graduated symbolic alpha ensemble without mutating queues."""
        symbols = sorted(features_by_sym.keys())
        if not symbols:
            return {}
        w_map = self.active_weights()
        active_orgs = [(org, w_map[org.organism_id]) for org in self.organisms if w_map.get(org.organism_id, 0.0) > 0.0]
        if not active_orgs:
            return {s: 0.0 for s in symbols}

        feat_mat = self._to_feature_matrix(symbols, features_by_sym)
        agg = np.zeros(len(symbols), dtype=np.float64)
        for org, w in active_orgs:
            agg += w * org.evaluate(feat_mat)
        agg = np.clip(agg, -3.0, 3.0)
        return {s: float(v) for s, v in zip(symbols, agg)}

    def score_and_enqueue(
        self,
        step_t: int,
        features_by_sym: Mapping[str, Mapping[str, float]],
        prices_by_sym: Mapping[str, float] | None = None,
        *,
        enqueue: bool = True,
    ) -> dict[str, float]:
        """Compute active symbolic scores and push all organisms onto purged IC queue."""
        symbols = sorted(features_by_sym.keys())
        if not symbols:
            return {}
        feat_mat = self._to_feature_matrix(symbols, features_by_sym)
        w_map = self.active_weights()

        agg = np.zeros(len(symbols), dtype=np.float64)
        org_preds: dict[str, list[float]] = {}
        for org in self.organisms:
            vec = org.evaluate(feat_mat)
            w = w_map.get(org.organism_id, 0.0)
            if w > 0.0:
                agg += w * vec
            if enqueue:
                org_preds[org.organism_id] = [float(x) for x in vec]

        agg = np.clip(agg, -3.0, 3.0)

        if enqueue and prices_by_sym is not None:
            valid_syms = [
                s for s in symbols
                if s in prices_by_sym and math.isfinite(float(prices_by_sym[s])) and float(prices_by_sym[s]) > 0.0
            ]
            if len(valid_syms) >= 3:
                sym_idx = [symbols.index(s) for s in valid_syms]
                self.pending_queue.append(
                    {
                        "step_t": int(step_t),
                        "settle_step": int(step_t) + self.horizon_bars,
                        "symbols": valid_syms,
                        "entry_prices": {s: float(prices_by_sym[s]) for s in valid_syms},
                        "org_preds": {
                            oid: [vals[i] for i in sym_idx]
                            for oid, vals in org_preds.items()
                        },
                    }
                )

        return {s: float(v) for s, v in zip(symbols, agg)}

    def _update_orthogonality_penalties(self) -> None:
        """Compute mutual-correlation orthogonality penalty against top elites."""
        if not self._last_cross_preds or len(self.organisms) < 2:
            for org in self.organisms:
                org.last_ortho_penalty = 0.0
            return

        # Order by base MDL-adjusted EMA IC so elites are never penalized by weaker copies
        ranked = sorted(
            self.organisms,
            key=lambda o: (o.ema_ic - o.mdl_penalty * o.complexity(), o.n_settled, o.organism_id),
            reverse=True,
        )
        elite_vecs: list[np.ndarray] = []
        for idx, org in enumerate(ranked):
            vec_list = self._last_cross_preds.get(org.organism_id)
            if vec_list is None or len(vec_list) < 3:
                org.last_ortho_penalty = 0.0
                continue
            vec = np.asarray(vec_list, dtype=np.float64)
            if idx == 0 or not elite_vecs:
                org.last_ortho_penalty = 0.0
            else:
                max_abs_corr = max(abs(_pearson_corr(vec, ev)) for ev in elite_vecs[:3])
                org.last_ortho_penalty = float(self.ortho_penalty_weight * (max_abs_corr ** 2))
            if len(elite_vecs) < 3:
                elite_vecs.append(vec)

    def _crossover(self, parent_a: SymbolicOrganism, parent_b: SymbolicOrganism) -> dict:
        paths_a = _collect_paths(parent_a.tree)
        paths_b = _collect_paths(parent_b.tree)
        non_root_a = [p for p, d in paths_a if d >= 1]
        non_root_b = [p for p, d in paths_b if d >= 1]
        pa = self._rng.choice(non_root_a) if non_root_a else ()
        pb = self._rng.choice(non_root_b) if non_root_b else ()
        child = _set_subtree(parent_a.tree, pa, _get_subtree(parent_b.tree, pb))
        child = _clamp_tree_depth(child, self._rng, max_depth=3)
        return _ensure_min_depth(child, self._rng, min_depth=2)

    def _mutate(self, tree: dict) -> dict:
        out = copy.deepcopy(tree)
        paths = _collect_paths(out)
        path, depth = self._rng.choice(paths)
        sub = _get_subtree(out, path)
        roll = self._rng.random()
        if sub["op"] == "var":
            if roll < 0.65:
                sub_new = {
                    "op": "var",
                    "name": self._rng.choice(BASIS_FEATURES),
                    "sign": self._rng.choice((1.0, -1.0)),
                }
            else:
                sub_new = {
                    "op": "var",
                    "name": sub["name"],
                    "sign": -float(sub.get("sign", 1.0)),
                }
        else:
            if roll < 0.55:
                sub_new = copy.deepcopy(sub)
                sub_new["op"] = self._rng.choice(OPERATORS)
            else:
                rem_depth = max(1, min(2, 3 - depth))
                sub_new = _random_tree(self._rng, target_depth=rem_depth)
        mutated = _set_subtree(out, path, sub_new)
        mutated = _clamp_tree_depth(mutated, self._rng, max_depth=3)
        return _ensure_min_depth(mutated, self._rng, min_depth=2)

    def _run_speciation_epoch(self) -> dict[str, int]:
        """Cull bottom 25% mature underperformers and breed elite offspring + immigrant."""
        self._update_orthogonality_penalties()
        mature = [o for o in self.organisms if o.n_settled >= self.probation_min_settled]
        culled_count = 0

        if len(mature) >= 2:
            # Sort mature organisms worst-first by fitness
            mature_worst = sorted(
                mature,
                key=lambda o: (o.fitness(), o.ema_ic, o.organism_id),
            )
            n_cull = max(1, int(round(len(mature) * 0.25)))
            # Never cull below 2 survivors
            n_cull = min(n_cull, max(0, len(self.organisms) - 2))
            cull_ids = {o.organism_id for o in mature_worst[:n_cull]}
            if cull_ids:
                self.organisms = [o for o in self.organisms if o.organism_id not in cull_ids]
                culled_count = len(cull_ids)
                self.total_culled += culled_count

        self.generation += 1

        # Select top elites to breed replacements
        elites = sorted(
            self.organisms,
            key=lambda o: (o.fitness(), o.ema_ic, o.n_settled, o.organism_id),
            reverse=True,
        )
        breed_pool = elites[: max(2, min(4, len(elites)))]

        target_size = max(self.population_size, len(self.organisms))
        slots_to_fill = max(0, target_size - len(self.organisms))

        # Always add at least 1 fresh random immigrant when slots open (or maintain target_size)
        if slots_to_fill > 0:
            # 1 fresh immigrant
            imm_depth = self._rng.choice((2, 3))
            self.organisms.append(
                SymbolicOrganism(
                    self._new_org_id("imm"),
                    _random_tree(self._rng, target_depth=imm_depth),
                    generation_born=self.generation,
                    is_graduated=False,
                    mdl_penalty=self.mdl_penalty,
                )
            )
            # Remaining slots bred via crossover + mutation of top elites
            for _ in range(slots_to_fill - 1):
                pa = self._rng.choice(breed_pool)
                pb = self._rng.choice(breed_pool)
                child_tree = self._crossover(pa, pb)
                if self._rng.random() < 0.70:
                    child_tree = self._mutate(child_tree)
                self.organisms.append(
                    SymbolicOrganism(
                        self._new_org_id("evo"),
                        child_tree,
                        generation_born=self.generation,
                        is_graduated=False,
                        mdl_penalty=self.mdl_penalty,
                    )
                )

        return {"culled": culled_count, "generation": self.generation}

    def settle(
        self,
        current_step: int,
        current_prices: Mapping[str, float] | None = None,
        *,
        realized_returns: Mapping[str, float] | None = None,
    ) -> dict[str, int]:
        """Settle matured purged 5-bar cross-sections and trigger speciation epochs."""
        cur_step = int(current_step)
        if not self.pending_queue:
            return {"settled": 0, "graduated": 0, "speciations": 0, "culled": 0}

        matured: list[dict] = []
        still_pending: list[dict] = []
        for item in self.pending_queue:
            if cur_step >= int(item["settle_step"]):
                matured.append(item)
            else:
                still_pending.append(item)

        if not matured:
            return {"settled": 0, "graduated": 0, "speciations": 0, "culled": 0}

        self.pending_queue = still_pending
        org_by_id = {o.organism_id: o for o in self.organisms}

        n_settled = 0
        n_graduated = 0
        n_speciations = 0
        n_culled = 0

        for item in matured:
            symbols: list[str] = item["symbols"]
            entry_prices: dict[str, float] = item["entry_prices"]
            org_preds: dict[str, list[float]] = item["org_preds"]

            valid_idx: list[int] = []
            rets: list[float] = []
            for idx, sym in enumerate(symbols):
                if realized_returns is not None and sym in realized_returns:
                    r = float(realized_returns[sym])
                    if math.isfinite(r):
                        valid_idx.append(idx)
                        rets.append(r)
                elif current_prices is not None and sym in current_prices and sym in entry_prices:
                    p_now = float(current_prices[sym])
                    p_ent = float(entry_prices[sym])
                    if math.isfinite(p_now) and p_now > 0.0 and p_ent > 0.0:
                        valid_idx.append(idx)
                        rets.append(p_now / p_ent - 1.0)

            if len(valid_idx) < 3:
                continue

            ret_vec = np.asarray(rets, dtype=np.float64)
            latest_preds: dict[str, list[float]] = {}
            for oid, pred_full in org_preds.items():
                org = org_by_id.get(oid)
                if org is None:
                    continue
                pred_sub = np.asarray([pred_full[i] for i in valid_idx], dtype=np.float64)
                latest_preds[oid] = [float(x) for x in pred_sub]
                ic = spearman_rank_ic(pred_sub, ret_vec)
                newly_grad = org.update_ic(
                    ic,
                    ema_alpha=self.ema_alpha,
                    probation_min_settled=self.probation_min_settled,
                    graduation_min_ic=self.graduation_min_ic,
                    graduation_min_tstat=self.graduation_min_tstat,
                )
                if newly_grad:
                    self.total_graduated += 1
                    n_graduated += 1

            self._last_cross_preds = latest_preds
            self._update_orthogonality_penalties()
            self.settled_steps += 1
            n_settled += 1

            if self.settled_steps % self.speciation_interval == 0:
                spec_info = self._run_speciation_epoch()
                n_speciations += 1
                n_culled += spec_info["culled"]
                org_by_id = {o.organism_id: o for o in self.organisms}

        return {
            "settled": n_settled,
            "graduated": n_graduated,
            "speciations": n_speciations,
            "culled": n_culled,
        }

    def top_formulas(self, k: int = 3) -> list[dict]:
        """Export top ``k`` symbolic alpha formulas with fitness & nursery status."""
        w_map = self.active_weights()
        ranked = sorted(
            self.organisms,
            key=lambda o: (
                1 if o.is_graduated else 0,
                o.fitness(),
                o.ema_ic,
                o.n_settled,
                o.organism_id,
            ),
            reverse=True,
        )
        out: list[dict] = []
        for org in ranked[: max(1, int(k))]:
            out.append(
                {
                    "organism_id": org.organism_id,
                    "formula": org.formula(),
                    "ema_ic": round(float(org.ema_ic), 5),
                    "oos_t_stat": round(float(org.oos_t_stat()), 4),
                    "n_settled": int(org.n_settled),
                    "is_graduated": bool(org.is_graduated),
                    "complexity": int(org.complexity()),
                    "depth": int(org.depth()),
                    "fitness": round(float(org.fitness()), 5),
                    "active_weight": round(float(w_map.get(org.organism_id, 0.0)), 6),
                    "generation_born": int(org.generation_born),
                }
            )
        return out

    def to_dict(self) -> dict:
        """Serialize complete engine state (including RNG state) to JSON dict."""
        rng_ver, rng_internal, rng_gauss = self._rng.getstate()
        return {
            "population_size": self.population_size,
            "horizon_bars": self.horizon_bars,
            "probation_min_settled": self.probation_min_settled,
            "graduation_min_ic": self.graduation_min_ic,
            "graduation_min_tstat": self.graduation_min_tstat,
            "speciation_interval": self.speciation_interval,
            "mdl_penalty": self.mdl_penalty,
            "ortho_penalty_weight": self.ortho_penalty_weight,
            "ema_alpha": self.ema_alpha,
            "seed": self.seed,
            "rng_state": [int(rng_ver), [int(x) for x in rng_internal], rng_gauss],
            "generation": int(self.generation),
            "settled_steps": int(self.settled_steps),
            "total_culled": int(self.total_culled),
            "total_graduated": int(self.total_graduated),
            "next_org_seq": int(self._next_org_seq),
            "organisms": [o.to_dict() for o in self.organisms],
            "pending_queue": copy.deepcopy(self.pending_queue),
            "last_cross_preds": {k: [float(x) for x in v] for k, v in self._last_cross_preds.items()},
        }

    @classmethod
    def from_dict(cls, data: Mapping) -> SelfEvolvingSymbolicEngine:
        """Restore exact ``SelfEvolvingSymbolicEngine`` state from JSON dict."""
        obj = cls(
            population_size=int(data.get("population_size", 12)),
            horizon_bars=int(data.get("horizon_bars", 5)),
            probation_min_settled=int(data.get("probation_min_settled", 25)),
            graduation_min_ic=float(data.get("graduation_min_ic", 0.02)),
            graduation_min_tstat=float(data.get("graduation_min_tstat", 1.6)),
            speciation_interval=int(data.get("speciation_interval", 25)),
            mdl_penalty=float(data.get("mdl_penalty", 0.004)),
            ortho_penalty_weight=float(data.get("ortho_penalty_weight", 0.03)),
            ema_alpha=float(data.get("ema_alpha", 0.12)),
            seed=int(data.get("seed", 42)),
            init_population=False,
        )
        rng_state = data.get("rng_state")
        if rng_state is not None and len(rng_state) == 3:
            obj._rng.setstate((int(rng_state[0]), tuple(int(x) for x in rng_state[1]), rng_state[2]))
        obj.generation = int(data.get("generation", 0))
        obj.settled_steps = int(data.get("settled_steps", 0))
        obj.total_culled = int(data.get("total_culled", 0))
        obj.total_graduated = int(data.get("total_graduated", 0))
        obj._next_org_seq = int(data.get("next_org_seq", 0))
        obj.organisms = [SymbolicOrganism.from_dict(od) for od in data.get("organisms", [])]
        obj.pending_queue = copy.deepcopy(list(data.get("pending_queue", [])))
        obj._last_cross_preds = {
            str(k): [float(x) for x in v]
            for k, v in data.get("last_cross_preds", {}).items()
        }
        return obj
