"""H22 PIT 标普500 QVM + 股东总回报四柱/五柱综合：纯函数打分（零拟合参数）。

对应研究登记：docs/research/H22_pit_qvm_payout_registration.md（参数写死，不得调参）。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from quant_system.strategy.pit_qvm_features import ALL_31_FEATURES

_IDX = {name: i for i, name in enumerate(ALL_31_FEATURES)}
PILLAR_QUALITY = (_IDX["cfo_to_assets"], _IDX["roa"], _IDX["op_margin"], _IDX["low_asset_growth"])
PILLAR_VALUE = (_IDX["fcf_yield"], _IDX["ebit_yield"])
PILLAR_PAYOUT = (_IDX["buyback_yield"], _IDX["div_yield"])
PILLAR_MOM = (_IDX["res_alpha_12m"], _IDX["high_52w"], _IDX["fip_12m"])
PILLAR_GROWTH = (_IDX["rev_growth"], _IDX["sue_q"])
PILLAR_NAMES_5: tuple[str, ...] = ("quality_cma", "valuation", "payout", "momentum", "growth_sue")


@dataclass(frozen=True)
class QvmPayoutParams:
    top_k: int = 20
    keep_rank: int = 35
    dvol_power: float = 0.75
    weight_cap: float = 0.10
    equal_weight: bool = False
    include_growth: bool = False


def compute_5_pillar_matrix(X_31: np.ndarray) -> np.ndarray:
    """将 31 特征矩阵聚合为 5 个严格因果、经济符号向上的正交因子柱 (N, 5)。"""
    if len(X_31) == 0:
        return np.zeros((0, 5), dtype=float)
    return np.column_stack([
        X_31[:, PILLAR_QUALITY].mean(axis=1),
        X_31[:, PILLAR_VALUE].mean(axis=1),
        X_31[:, PILLAR_PAYOUT].mean(axis=1),
        X_31[:, PILLAR_MOM].mean(axis=1),
        X_31[:, PILLAR_GROWTH].mean(axis=1),
    ])


def score_qvm_payout(X_31: np.ndarray, include_growth: bool = False) -> np.ndarray:
    P = compute_5_pillar_matrix(X_31)
    if len(P) == 0:
        return np.zeros(0, dtype=float)
    return P.mean(axis=1) if include_growth else P[:, :4].mean(axis=1)
