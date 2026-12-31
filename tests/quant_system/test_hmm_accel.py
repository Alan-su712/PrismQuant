"""HMM 可选 numba 加速核的正确性测试。

加速核是可选项（`pip install .[accel-cpu]`）；本测试同时验证：
1) 有 numba 时，加速路径与纯 NumPy 兜底路径在确定性输入上逐位/极小误差等价；
2) 强制“无 numba”时纯 NumPy 路径仍可运行且结果一致（CI 无 numba 场景）；
3) 加速路径的 Viterbi 解码与 pure 路径完全一致（状态标签不允许漂移）。
"""

from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from quant_system.research_os import hmm_regime as hr


def _make_obs(n: int = 600, seed: int = 7) -> np.ndarray:
    rng = np.random.default_rng(seed)
    obs = rng.normal(size=(n, 3))
    obs[:, 1] = np.abs(obs[:, 1])
    return obs


def _run_forced(obs: np.ndarray, *, use_kernels: bool) -> tuple:
    saved = (hr._NUMBA_KERNELS, hr._NUMBA_TRIED)
    try:
        if use_kernels:
            hr._NUMBA_KERNELS = None
            hr._NUMBA_TRIED = False  # 触发惰性加载
        else:
            hr._NUMBA_KERNELS = None
            hr._NUMBA_TRIED = True  # 强制纯 NumPy 兜底
        return hr._baum_welch_diag(obs, n_iter=8)
    finally:
        hr._NUMBA_KERNELS, hr._NUMBA_TRIED = saved


def test_pure_fallback_matches_itself_across_calls():
    obs = _make_obs()
    a = _run_forced(obs, use_kernels=False)
    b = _run_forced(obs, use_kernels=False)
    assert np.array_equal(a[0], b[0])
    for idx in (1, 2, 3, 4):
        np.testing.assert_allclose(a[idx], b[idx], rtol=0.0, atol=0.0)
    assert a[5] == pytest.approx(b[5], abs=1e-12)


def test_kernel_path_matches_pure_path():
    if hr._get_numba_kernels() is None:
        pytest.skip("numba 未安装（可选 accel-cpu extra），仅验证纯 NumPy 路径")
    obs = _make_obs()
    fast = _run_forced(obs, use_kernels=True)
    pure = _run_forced(obs, use_kernels=False)

    # Viterbi 状态标签必须逐位一致（不允许因浮点顺序差异漂移）
    assert np.array_equal(fast[0], pure[0])
    # gamma / A / means / vars 只允许极小浮点误差
    for idx in (1, 2, 3, 4):
        np.testing.assert_allclose(fast[idx], pure[idx], rtol=0.0, atol=1e-7)
    assert fast[5] == pytest.approx(pure[5], abs=1e-6)


def test_kernels_are_lazy_and_reusable():
    kernels = hr._get_numba_kernels()
    if kernels is None:
        pytest.skip("numba 未安装")
    assert set(kernels) == {"forward", "backward", "xi_sum", "viterbi"}
    # 第二次取用应命中缓存，不重复初始化
    assert hr._get_numba_kernels() is kernels


def test_cold_start_without_writable_cache_matches_second_call(monkeypatch):
    def denied(**kwargs):
        assert kwargs["cache"] is True
        raise RuntimeError("cannot cache function: no locator available")

    monkeypatch.setitem(sys.modules, "numba", SimpleNamespace(njit=denied))
    monkeypatch.setattr(hr, "_NUMBA_TRIED", False)
    monkeypatch.setattr(hr, "_NUMBA_KERNELS", None)
    obs = _make_obs(n=80)
    first = hr._baum_welch_diag(obs, n_iter=2)
    second = hr._baum_welch_diag(obs, n_iter=2)
    for a, b in zip(first, second, strict=True):
        np.testing.assert_array_equal(a, b)
