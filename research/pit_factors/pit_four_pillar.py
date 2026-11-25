"""H19 PIT 标普500 四柱学术因子综合（零拟合参数）：纯函数打分。

对应研究登记：docs/research/H19_pit_four_pillar_factor_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.strategy.pit_ml_fund_features import ALL_26_FEATURES

_IDX = {name: i for i, name in enumerate(ALL_26_FEATURES)}
QUALITY_IDX = (_IDX["cfo_to_assets"], _IDX["roa"], _IDX["op_margin"])
GROWTH_IDX = (_IDX["rev_growth"], _IDX["sue_q"])
MOMENTUM_IDX = (_IDX["res_alpha_12m"], _IDX["high_52w"], _IDX["fip_12m"])
SAFETY_NEG_IDX = (_IDX["beta_252d"], _IDX["ivol_252d"], _IDX["max_ret_21d"])


@dataclass(frozen=True)
class FourPillarParams:
    top_k: int = 20
    keep_rank: int = 35
    dvol_power: float = 0.75
    weight_cap: float = 0.10
    equal_weight: bool = False
    include_safety: bool = True


def score_four_pillars(X_26: np.ndarray, include_safety: bool = True) -> np.ndarray:
    """对 26 特征截面秩矩阵（[-0.5, +0.5]）做四柱等权打分，零拟合参数。"""
    if len(X_26) == 0:
        return np.zeros(0, dtype=float)
    p_qual = X_26[:, QUALITY_IDX].mean(axis=1)
    p_grow = X_26[:, GROWTH_IDX].mean(axis=1)
    p_mom = X_26[:, MOMENTUM_IDX].mean(axis=1)
    if not include_safety:
        return (p_qual + p_grow + p_mom) / 3.0
    p_safe = (-X_26[:, SAFETY_NEG_IDX]).mean(axis=1)
    return 0.25 * (p_qual + p_grow + p_mom + p_safe)
