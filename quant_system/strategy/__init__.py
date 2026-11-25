"""量化指标与日内/波段趋势策略模块（离线 PIT 因子研究模块已归档至 research/pit_factors）。"""

from pathlib import Path

_PIT_FACTORS_DIR = str(Path(__file__).resolve().parents[2] / "research" / "pit_factors")
if _PIT_FACTORS_DIR not in __path__:
    __path__.append(_PIT_FACTORS_DIR)
