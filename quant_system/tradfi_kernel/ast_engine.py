"""PrismFlow-TradFi 向量化因子 AST 编译器与求值引擎。

在纯 NumPy 二维面板张量 ``(T, N)``（时间步 × 资产数）上提供：
1. 基于 Python 标准库 ``ast`` 的安全公式解析（无 ``eval``/``exec``）。
2. 严格因果的四类向量化算子：时序算子、横截面算子、``PitGate`` 时点守卫、基础算术。
3. 递归 ``required_lookback`` 推导与基于 ``canonical_key`` 的 DAG 公共子表达式缓存。
4. ``Bar`` 序列到对齐面板张量的便捷转换 ``bars_dict_to_panel``。
"""

from __future__ import annotations

import ast
import math
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Sequence

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

from quant_system.data.bars import Bar

VALID_FIELDS: frozenset[str] = frozenset(
    {"open", "high", "low", "close", "volume", "vwap"}
)
_FIELD_TOKEN_RE = re.compile(r"\$(open|high|low|close|volume|vwap)\b")
_SAFE_EPS = 1e-12


def _safe_div(lhs: np.ndarray, rhs: np.ndarray) -> np.ndarray:
    """安全逐元素除法：分母绝对值小于 1e-12 或任一操作数非有限时返回 NaN。"""
    shape = np.broadcast_shapes(lhs.shape, rhs.shape)
    out = np.full(shape, np.nan, dtype=np.float64)
    valid = np.isfinite(lhs) & np.isfinite(rhs) & (np.abs(rhs) >= _SAFE_EPS)
    np.divide(lhs, rhs, out=out, where=valid)
    return out


def _as_float64_2d(arr: np.ndarray, name: str) -> np.ndarray:
    out = np.asarray(arr, dtype=np.float64)
    if out.ndim != 2:
        raise ValueError(f"Field '{name}' must be 2D (T, N), got shape {out.shape}")
    return out


# ---------------------------------------------------------------------------
# 向量化算子内核（全部在 (T, N) float64 上计算，严格因果且无 RuntimeWarning）
# ---------------------------------------------------------------------------


def _op_ref(x: np.ndarray, d: int) -> np.ndarray:
    if d == 0:
        return x.copy()
    out = np.full_like(x, np.nan, dtype=np.float64)
    if d < x.shape[0]:
        out[d:] = x[:-d]
    return out


def _op_delta(x: np.ndarray, d: int) -> np.ndarray:
    return x - _op_ref(x, d)


def _op_ret(x: np.ndarray, d: int) -> np.ndarray:
    prev = _op_ref(x, d)
    return _safe_div(x - prev, prev)


def _op_mean(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if w == 1:
        valid = np.isfinite(x)
        out[valid] = x[valid]
        return out
    if t_len < w:
        return out
    win = sliding_window_view(x, w, axis=0)  # (T - w + 1, N, w)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, 0.0)
    means = safe_win.sum(axis=-1) / float(w)
    out[w - 1 :] = np.where(valid, means, np.nan)
    return out


def _op_std(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if w == 1:
        valid = np.isfinite(x)
        out[valid] = 0.0
        return out
    if t_len < w:
        return out
    win = sliding_window_view(x, w, axis=0)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, 0.0)
    means = safe_win.sum(axis=-1, keepdims=True) / float(w)
    sq_diff = np.where(valid[..., None], (safe_win - means) ** 2, 0.0)
    var = sq_diff.sum(axis=-1) / float(w - 1)
    stds = np.sqrt(np.maximum(var, 0.0))
    out[w - 1 :] = np.where(valid, stds, np.nan)
    return out


def _op_ema(x: np.ndarray, span: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len == 0:
        return out
    alpha = 2.0 / float(span + 1)
    one_minus = 1.0 - alpha
    state = np.full(n_assets, np.nan, dtype=np.float64)
    for t in range(t_len):
        row = x[t]
        finite_row = np.isfinite(row)
        init_mask = finite_row & ~np.isfinite(state)
        upd_mask = finite_row & np.isfinite(state)
        state = np.where(init_mask, row, state)
        state = np.where(upd_mask, alpha * row + one_minus * state, state)
        out[t] = np.where(finite_row, state, np.nan)
    return out


def _op_wilder_rsi(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len <= w:
        return out
    diffs = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    diffs[1:] = x[1:] - x[:-1]

    alpha = 1.0 / float(w)
    one_minus = 1.0 - alpha
    for j in range(n_assets):
        init_gains: list[float] = []
        init_losses: list[float] = []
        avg_gain = math.nan
        avg_loss = math.nan
        initialized = False
        for t in range(1, t_len):
            d = diffs[t, j]
            if not math.isfinite(d):
                continue
            g = d if d > 0.0 else 0.0
            l = -d if d < 0.0 else 0.0
            if not initialized:
                init_gains.append(g)
                init_losses.append(l)
                if len(init_gains) == w:
                    avg_gain = sum(init_gains) / float(w)
                    avg_loss = sum(init_losses) / float(w)
                    initialized = True
                else:
                    continue
            else:
                avg_gain = one_minus * avg_gain + alpha * g
                avg_loss = one_minus * avg_loss + alpha * l

            if avg_loss < _SAFE_EPS and avg_gain < _SAFE_EPS:
                out[t, j] = 50.0
            elif avg_loss < _SAFE_EPS:
                out[t, j] = 100.0
            else:
                rs = avg_gain / avg_loss
                out[t, j] = 100.0 - 100.0 / (1.0 + rs)
    return out


def _op_ts_max(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if w == 1:
        valid = np.isfinite(x)
        out[valid] = x[valid]
        return out
    if t_len < w:
        return out
    win = sliding_window_view(x, w, axis=0)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, -np.inf)
    vals = np.max(safe_win, axis=-1)
    out[w - 1 :] = np.where(valid, vals, np.nan)
    return out


def _op_ts_min(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if w == 1:
        valid = np.isfinite(x)
        out[valid] = x[valid]
        return out
    if t_len < w:
        return out
    win = sliding_window_view(x, w, axis=0)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, np.inf)
    vals = np.min(safe_win, axis=-1)
    out[w - 1 :] = np.where(valid, vals, np.nan)
    return out


def _op_slope(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len < w:
        return out
    k_centered = np.arange(w, dtype=np.float64) - 0.5 * float(w - 1)
    denom = float(np.sum(k_centered**2))
    win = sliding_window_view(x, w, axis=0)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, 0.0)
    centered = safe_win - safe_win.mean(axis=-1, keepdims=True)
    slopes = (centered @ k_centered) / denom
    out[w - 1 :] = np.where(valid, slopes, np.nan)
    return out


def _op_rolling_corr(x: np.ndarray, y: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if t_len < w:
        return out
    wx = sliding_window_view(x, w, axis=0)
    wy = sliding_window_view(y, w, axis=0)
    valid = np.isfinite(wx).all(axis=-1) & np.isfinite(wy).all(axis=-1)
    sx = np.where(np.isfinite(wx), wx, 0.0)
    sy = np.where(np.isfinite(wy), wy, 0.0)
    dx = sx - sx.mean(axis=-1, keepdims=True)
    dy = sy - sy.mean(axis=-1, keepdims=True)
    cov = np.sum(dx * dy, axis=-1)
    vx = np.sum(dx * dx, axis=-1)
    vy = np.sum(dy * dy, axis=-1)
    denom = np.sqrt(np.maximum(vx * vy, 0.0))
    good = valid & (denom >= _SAFE_EPS)
    corr = np.full((t_len - w + 1, n_assets), np.nan, dtype=np.float64)
    np.divide(cov, denom, out=corr, where=good)
    corr = np.where(good, np.clip(corr, -1.0, 1.0), np.nan)
    out[w - 1 :] = corr
    return out


def _op_kaufman_er(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    win_len = w + 1
    if t_len < win_len:
        return out
    win = sliding_window_view(x, win_len, axis=0)  # (T - w, N, w + 1)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, 0.0)
    net_move = np.abs(safe_win[..., -1] - safe_win[..., 0])
    path_len = np.sum(np.abs(np.diff(safe_win, axis=-1)), axis=-1)
    er = np.zeros_like(net_move)
    nonzero = valid & (path_len >= _SAFE_EPS)
    np.divide(net_move, path_len, out=er, where=nonzero)
    er = np.clip(er, 0.0, 1.0)
    out[w:] = np.where(valid, er, np.nan)
    return out


def _op_cs_rank(x: np.ndarray) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    for t in range(t_len):
        row = x[t]
        valid_idx = np.flatnonzero(np.isfinite(row))
        k = valid_idx.size
        if k == 0:
            continue
        if k == 1:
            out[t, valid_idx[0]] = 0.5
            continue
        vals = row[valid_idx]
        order = np.argsort(vals, kind="mergesort")
        sorted_vals = vals[order]
        ranks = np.empty(k, dtype=np.float64)
        i = 0
        while i < k:
            j = i + 1
            while j < k and sorted_vals[j] == sorted_vals[i]:
                j += 1
            avg_rank = 0.5 * float(i + j - 1)
            ranks[order[i:j]] = avg_rank / float(k - 1)
            i = j
        out[t, valid_idx] = ranks
    return out


def _cs_mean_std(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """返回 (valid_mask, count_per_row, mean_per_row, std_per_row)，绝不触发 RuntimeWarning。"""
    t_len, _ = x.shape
    valid = np.isfinite(x)
    cnt = valid.sum(axis=1, keepdims=True)
    safe_x = np.where(valid, x, 0.0)
    mean = np.full((t_len, 1), np.nan, dtype=np.float64)
    np.divide(safe_x.sum(axis=1, keepdims=True), cnt, out=mean, where=cnt > 0)

    diff = np.where(valid, x - np.where(np.isfinite(mean), mean, 0.0), 0.0)
    var = np.full((t_len, 1), np.nan, dtype=np.float64)
    denom = np.maximum(cnt - 1, 1)
    np.divide(np.sum(diff * diff, axis=1, keepdims=True), denom, out=var, where=cnt >= 2)
    std = np.sqrt(np.maximum(np.where(np.isfinite(var), var, 0.0), 0.0))
    std = np.where(cnt >= 2, std, np.nan)
    return valid, cnt, mean, std


def _op_cs_zscore(x: np.ndarray) -> np.ndarray:
    valid, cnt, mean, std = _cs_mean_std(x)
    out = np.full_like(x, np.nan, dtype=np.float64)
    calc_mask = valid & (cnt >= 2) & np.isfinite(std) & (std >= _SAFE_EPS)
    z = np.zeros_like(x, dtype=np.float64)
    np.divide(x - np.where(np.isfinite(mean), mean, 0.0), std, out=z, where=calc_mask)
    z = np.clip(z, -4.0, 4.0)
    flat_mask = valid & ~calc_mask
    out[calc_mask] = z[calc_mask]
    out[flat_mask] = 0.0
    return out


def _op_cs_demean(x: np.ndarray) -> np.ndarray:
    valid, _, mean, _ = _cs_mean_std(x)
    out = np.full_like(x, np.nan, dtype=np.float64)
    safe_mean = np.where(np.isfinite(mean), mean, 0.0)
    demeaned = x - safe_mean
    out[valid] = demeaned[valid]
    return out


def _op_winsorize(x: np.ndarray, limit: float) -> np.ndarray:
    valid, cnt, mean, std = _cs_mean_std(x)
    out = np.full_like(x, np.nan, dtype=np.float64)
    safe_mean = np.where(np.isfinite(mean), mean, 0.0)
    safe_std = np.where(np.isfinite(std), std, 0.0)
    upper = safe_mean + limit * safe_std
    lower = safe_mean - limit * safe_std
    clip_mask = valid & (cnt >= 2) & np.isfinite(std) & (std >= _SAFE_EPS)
    out[valid] = x[valid]
    clipped = np.clip(x, lower, upper)
    out[clip_mask] = clipped[clip_mask]
    return out


def _op_pit_gate(x: np.ndarray, lag_bars: int) -> np.ndarray:
    lag = int(lag_bars)
    if lag < 1:
        raise ValueError(f"PitGate requires lag_bars >= 1 to prevent same-bar/look-ahead leakage, got {lag}")
    return _op_ref(x, lag)


def _op_decay_linear(x: np.ndarray, w: int) -> np.ndarray:
    t_len, n_assets = x.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    if w == 1:
        valid = np.isfinite(x)
        out[valid] = x[valid]
        return out
    if t_len < w:
        return out
    win = sliding_window_view(x, w, axis=0)  # (T - w + 1, N, w)
    valid = np.isfinite(win).all(axis=-1)
    safe_win = np.where(np.isfinite(win), win, 0.0)
    weights = np.arange(1, w + 1, dtype=np.float64)
    weights /= float(weights.sum())
    vals = safe_win @ weights
    out[w - 1 :] = np.where(valid, vals, np.nan)
    return out


def _op_cs_neutralize(x: np.ndarray, g: np.ndarray) -> np.ndarray:
    """横截面正交残差中性化：对共同非 NaN 标的执行带截距简单线性回归并返回残差。"""
    valid = np.isfinite(x) & np.isfinite(g)
    t_len, _ = x.shape
    cnt = valid.sum(axis=1, keepdims=True)
    safe_x = np.where(valid, x, 0.0)
    safe_g = np.where(valid, g, 0.0)

    mean_x = np.zeros((t_len, 1), dtype=np.float64)
    mean_g = np.zeros((t_len, 1), dtype=np.float64)
    has_any = cnt > 0
    np.divide(safe_x.sum(axis=1, keepdims=True), cnt, out=mean_x, where=has_any)
    np.divide(safe_g.sum(axis=1, keepdims=True), cnt, out=mean_g, where=has_any)

    dx = np.where(valid, x - mean_x, 0.0)
    dg = np.where(valid, g - mean_g, 0.0)

    ss_gg = np.sum(dg * dg, axis=1, keepdims=True)
    ss_xg = np.sum(dx * dg, axis=1, keepdims=True)
    denom_n = np.maximum(cnt - 1, 1)
    std_g = np.sqrt(np.maximum(ss_gg / denom_n, 0.0))

    reg_mask = (cnt >= 3) & (std_g >= _SAFE_EPS) & (ss_gg >= _SAFE_EPS * _SAFE_EPS)
    beta = np.zeros((t_len, 1), dtype=np.float64)
    np.divide(ss_xg, ss_gg, out=beta, where=reg_mask)

    resid = dx - beta * dg
    out = np.full_like(x, np.nan, dtype=np.float64)
    out[valid] = resid[valid]
    return out


# ---------------------------------------------------------------------------
# AST 节点体系与上下文
# ---------------------------------------------------------------------------


@dataclass
class PanelTensorContext:
    """二维面板张量 ``(T, N)`` 求值上下文与 DAG 子表达式缓存。"""

    fields: dict[str, np.ndarray]
    timestamps: tuple[Any, ...]
    symbols: tuple[str, ...]
    cache: dict[str, np.ndarray] = field(default_factory=dict)
    cache_hits: int = 0

    def __post_init__(self) -> None:
        self.timestamps = tuple(self.timestamps)
        self.symbols = tuple(self.symbols)
        expected_shape = (len(self.timestamps), len(self.symbols))
        if expected_shape[0] == 0 or expected_shape[1] == 0:
            raise ValueError(
                f"PanelTensorContext requires non-empty (T, N), got {expected_shape}"
            )
        normalized: dict[str, np.ndarray] = {}
        for name, mat in self.fields.items():
            arr = _as_float64_2d(mat, name)
            if arr.shape != expected_shape:
                raise ValueError(
                    f"Field '{name}' shape {arr.shape} != expected {expected_shape}"
                )
            normalized[name] = arr
        self.fields = normalized

    @property
    def shape(self) -> tuple[int, int]:
        return (len(self.timestamps), len(self.symbols))

    def eval_node(self, node: ExprNode) -> np.ndarray:
        """按 ``canonical_key`` 查找并缓存子节点求值结果。"""
        key = node.canonical_key()
        cached = self.cache.get(key)
        if cached is not None:
            self.cache_hits += 1
            return cached
        value = node._compute(self)
        self.cache[key] = value
        return value


class ExprNode:
    """向量化因子 AST 抽象节点基类。"""

    @property
    def required_lookback(self) -> int:
        raise NotImplementedError

    def canonical_key(self) -> str:
        raise NotImplementedError

    def _compute(self, ctx: PanelTensorContext) -> np.ndarray:
        raise NotImplementedError

    def evaluate(self, ctx: PanelTensorContext) -> np.ndarray:
        return ctx.eval_node(self)


@dataclass(frozen=True)
class ConstNode(ExprNode):
    value: float

    def __post_init__(self) -> None:
        val = 0.0 if self.value == 0.0 else float(self.value)
        object.__setattr__(self, "value", val)

    @property
    def required_lookback(self) -> int:
        return 0

    def canonical_key(self) -> str:
        return f"Const({self.value!r})"

    def _compute(self, ctx: PanelTensorContext) -> np.ndarray:
        return np.full(ctx.shape, self.value, dtype=np.float64)


@dataclass(frozen=True)
class FieldNode(ExprNode):
    field_name: str

    def __post_init__(self) -> None:
        if self.field_name not in VALID_FIELDS:
            raise ValueError(f"Unknown field: {self.field_name}")

    @property
    def required_lookback(self) -> int:
        return 1

    def canonical_key(self) -> str:
        return f"Field({self.field_name})"

    def _compute(self, ctx: PanelTensorContext) -> np.ndarray:
        if self.field_name not in ctx.fields:
            raise ValueError(
                f"Field '${self.field_name}' is missing from PanelTensorContext"
            )
        return ctx.fields[self.field_name]


@dataclass(frozen=True)
class UnaryOpNode(ExprNode):
    op: str
    operand: ExprNode

    @property
    def required_lookback(self) -> int:
        return self.operand.required_lookback

    def canonical_key(self) -> str:
        return f"Unary({self.op},{self.operand.canonical_key()})"

    def _compute(self, ctx: PanelTensorContext) -> np.ndarray:
        val = ctx.eval_node(self.operand)
        if self.op == "neg":
            return -val
        raise ValueError(f"Unsupported unary op: {self.op}")


@dataclass(frozen=True)
class BinOpNode(ExprNode):
    op: str
    left: ExprNode
    right: ExprNode

    @property
    def required_lookback(self) -> int:
        return max(self.left.required_lookback, self.right.required_lookback)

    def canonical_key(self) -> str:
        lk = self.left.canonical_key()
        rk = self.right.canonical_key()
        if self.op in ("+", "*") and rk < lk:
            lk, rk = rk, lk
        return f"BinOp({self.op},{lk},{rk})"

    def _compute(self, ctx: PanelTensorContext) -> np.ndarray:
        lhs = ctx.eval_node(self.left)
        rhs = ctx.eval_node(self.right)
        if self.op == "+":
            return lhs + rhs
        if self.op == "-":
            return lhs - rhs
        if self.op == "*":
            return lhs * rhs
        if self.op == "/":
            return _safe_div(lhs, rhs)
        raise ValueError(f"Unsupported binary op: {self.op}")


@dataclass(frozen=True)
class OperatorSpec:
    name: str
    arg_count: int
    param_names: tuple[str, ...]
    param_defaults: tuple[int | float, ...]
    param_types: tuple[type, ...]
    min_values: tuple[int | float, ...]
    lookback_fn: Callable[[tuple[ExprNode, ...], tuple[int | float, ...]], int]
    kernel_fn: Callable[..., np.ndarray]


_OPERATOR_SPECS: dict[str, OperatorSpec] = {
    "Ref": OperatorSpec(
        name="Ref",
        arg_count=1,
        param_names=("d",),
        param_defaults=(),
        param_types=(int,),
        min_values=(0,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]),
        kernel_fn=lambda x, d: _op_ref(x, int(d)),
    ),
    "Delta": OperatorSpec(
        name="Delta",
        arg_count=1,
        param_names=("d",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]),
        kernel_fn=lambda x, d: _op_delta(x, int(d)),
    ),
    "Ret": OperatorSpec(
        name="Ret",
        arg_count=1,
        param_names=("d",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]),
        kernel_fn=lambda x, d: _op_ret(x, int(d)),
    ),
    "Mean": OperatorSpec(
        name="Mean",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, w: _op_mean(x, int(w)),
    ),
    "Std": OperatorSpec(
        name="Std",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, w: _op_std(x, int(w)),
    ),
    "EMA": OperatorSpec(
        name="EMA",
        arg_count=1,
        param_names=("span",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, span: _op_ema(x, int(span)),
    ),
    "WilderRSI": OperatorSpec(
        name="WilderRSI",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]),
        kernel_fn=lambda x, w: _op_wilder_rsi(x, int(w)),
    ),
    "TsMax": OperatorSpec(
        name="TsMax",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, w: _op_ts_max(x, int(w)),
    ),
    "TsMin": OperatorSpec(
        name="TsMin",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, w: _op_ts_min(x, int(w)),
    ),
    "Slope": OperatorSpec(
        name="Slope",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(2,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, w: _op_slope(x, int(w)),
    ),
    "RollingCorr": OperatorSpec(
        name="RollingCorr",
        arg_count=2,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(2,),
        lookback_fn=lambda args, params: (
            max(args[0].required_lookback, args[1].required_lookback) + int(params[0]) - 1
        ),
        kernel_fn=lambda x, y, w: _op_rolling_corr(x, y, int(w)),
    ),
    "KaufmanER": OperatorSpec(
        name="KaufmanER",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]),
        kernel_fn=lambda x, w: _op_kaufman_er(x, int(w)),
    ),
    "CSRank": OperatorSpec(
        name="CSRank",
        arg_count=1,
        param_names=(),
        param_defaults=(),
        param_types=(),
        min_values=(),
        lookback_fn=lambda args, params: args[0].required_lookback,
        kernel_fn=_op_cs_rank,
    ),
    "CSZScore": OperatorSpec(
        name="CSZScore",
        arg_count=1,
        param_names=(),
        param_defaults=(),
        param_types=(),
        min_values=(),
        lookback_fn=lambda args, params: args[0].required_lookback,
        kernel_fn=_op_cs_zscore,
    ),
    "CSDemean": OperatorSpec(
        name="CSDemean",
        arg_count=1,
        param_names=(),
        param_defaults=(),
        param_types=(),
        min_values=(),
        lookback_fn=lambda args, params: args[0].required_lookback,
        kernel_fn=_op_cs_demean,
    ),
    "Winsorize": OperatorSpec(
        name="Winsorize",
        arg_count=1,
        param_names=("limit",),
        param_defaults=(3.0,),
        param_types=(float,),
        min_values=(1e-6,),
        lookback_fn=lambda args, params: args[0].required_lookback,
        kernel_fn=lambda x, limit: _op_winsorize(x, float(limit)),
    ),
    "PitGate": OperatorSpec(
        name="PitGate",
        arg_count=1,
        param_names=("lag_bars",),
        param_defaults=(1,),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]),
        kernel_fn=lambda x, lag_bars: _op_pit_gate(x, int(lag_bars)),
    ),
    "DecayLinear": OperatorSpec(
        name="DecayLinear",
        arg_count=1,
        param_names=("w",),
        param_defaults=(),
        param_types=(int,),
        min_values=(1,),
        lookback_fn=lambda args, params: args[0].required_lookback + int(params[0]) - 1,
        kernel_fn=lambda x, w: _op_decay_linear(x, int(w)),
    ),
    "CSNeutralize": OperatorSpec(
        name="CSNeutralize",
        arg_count=2,
        param_names=(),
        param_defaults=(),
        param_types=(),
        min_values=(),
        lookback_fn=lambda args, params: max(
            args[0].required_lookback, args[1].required_lookback
        ),
        kernel_fn=_op_cs_neutralize,
    ),
}


@dataclass(frozen=True)
class OperatorNode(ExprNode):
    op_name: str
    expr_args: tuple[ExprNode, ...]
    scalar_params: tuple[int | float, ...]

    @property
    def required_lookback(self) -> int:
        spec = _OPERATOR_SPECS[self.op_name]
        return spec.lookback_fn(self.expr_args, self.scalar_params)

    def canonical_key(self) -> str:
        parts = [arg.canonical_key() for arg in self.expr_args]
        parts.extend(repr(p) for p in self.scalar_params)
        return f"{self.op_name}({','.join(parts)})"

    def _compute(self, ctx: PanelTensorContext) -> np.ndarray:
        spec = _OPERATOR_SPECS[self.op_name]
        arrays = [ctx.eval_node(arg) for arg in self.expr_args]
        return spec.kernel_fn(*arrays, *self.scalar_params)


# ---------------------------------------------------------------------------
# AST 安全编译逻辑
# ---------------------------------------------------------------------------


def _extract_scalar(node: ast.AST, expected_type: type, name: str, min_val: int | float) -> int | float:
    sign = 1
    target = node
    if isinstance(target, ast.UnaryOp) and isinstance(target.op, (ast.USub, ast.UAdd)):
        if isinstance(target.op, ast.USub):
            sign = -1
        target = target.operand
    if not isinstance(target, ast.Constant) or isinstance(target.value, bool):
        raise ValueError(f"Parameter '{name}' must be a numeric literal")
    if not isinstance(target.value, (int, float)):
        raise ValueError(f"Parameter '{name}' must be a numeric literal")
    raw_val = sign * target.value
    if not math.isfinite(float(raw_val)):
        raise ValueError(f"Parameter '{name}' must be finite")
    if expected_type is int:
        if isinstance(raw_val, float) and not raw_val.is_integer():
            raise ValueError(f"Parameter '{name}' must be an integer, got {raw_val}")
        val: int | float = int(raw_val)
    else:
        val = float(raw_val)
    if val < min_val:
        raise ValueError(f"Parameter '{name}' must be >= {min_val}, got {val}")
    return val


def _compile_ast_node(node: ast.AST) -> ExprNode:
    if isinstance(node, ast.Expression):
        return _compile_ast_node(node.body)

    if isinstance(node, ast.Constant):
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise ValueError(f"Unsupported constant literal: {node.value!r}")
        fval = float(node.value)
        if not math.isfinite(fval):
            raise ValueError("Non-finite numeric constant is not allowed")
        return ConstNode(fval)

    if isinstance(node, ast.Name):
        if node.id.startswith("_F_"):
            field_name = node.id[3:]
            if field_name in VALID_FIELDS:
                return FieldNode(field_name)
        raise ValueError(f"Unknown identifier in formula: {node.id}")

    if isinstance(node, ast.UnaryOp):
        operand = _compile_ast_node(node.operand)
        if isinstance(node.op, ast.USub):
            if isinstance(operand, ConstNode):
                return ConstNode(-operand.value)
            return UnaryOpNode("neg", operand)
        if isinstance(node.op, ast.UAdd):
            return operand
        raise ValueError(f"Unsupported unary operator: {type(node.op).__name__}")

    if isinstance(node, ast.BinOp):
        op_map = {
            ast.Add: "+",
            ast.Sub: "-",
            ast.Mult: "*",
            ast.Div: "/",
        }
        op_sym = op_map.get(type(node.op))
        if op_sym is None:
            raise ValueError(f"Unsupported binary operator: {type(node.op).__name__}")
        return BinOpNode(
            op_sym,
            _compile_ast_node(node.left),
            _compile_ast_node(node.right),
        )

    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name):
            raise ValueError("Attribute or dynamic function calls are forbidden")
        op_name = node.func.id
        spec = _OPERATOR_SPECS.get(op_name)
        if spec is None:
            raise ValueError(f"Unknown operator: {op_name}")

        for arg in node.args:
            if isinstance(arg, ast.Starred):
                raise ValueError("Starred positional arguments (*args) are forbidden")
        for kw in node.keywords:
            if kw.arg is None:
                raise ValueError("Keyword expansion (**kwargs) is forbidden")

        total_expected = spec.arg_count + len(spec.param_names)
        if len(node.args) > total_expected:
            raise ValueError(
                f"Operator '{op_name}' accepts at most {total_expected} arguments, got {len(node.args)}"
            )
        if len(node.args) < spec.arg_count:
            raise ValueError(
                f"Operator '{op_name}' requires {spec.arg_count} expression argument(s)"
            )

        expr_args = tuple(_compile_ast_node(a) for a in node.args[: spec.arg_count])
        pos_params = node.args[spec.arg_count :]

        kw_map: dict[str, ast.AST] = {}
        for kw in node.keywords:
            assert kw.arg is not None
            if kw.arg not in spec.param_names:
                raise ValueError(
                    f"Operator '{op_name}' received unknown keyword argument '{kw.arg}'"
                )
            if kw.arg in kw_map:
                raise ValueError(f"Duplicate keyword argument '{kw.arg}'")
            kw_map[kw.arg] = kw.value

        resolved_params: list[int | float] = []
        n_default_offset = len(spec.param_names) - len(spec.param_defaults)
        for idx, pname in enumerate(spec.param_names):
            if idx < len(pos_params):
                if pname in kw_map:
                    raise ValueError(
                        f"Operator '{op_name}' got multiple values for argument '{pname}'"
                    )
                raw_ast = pos_params[idx]
                val = _extract_scalar(
                    raw_ast, spec.param_types[idx], pname, spec.min_values[idx]
                )
            elif pname in kw_map:
                val = _extract_scalar(
                    kw_map[pname], spec.param_types[idx], pname, spec.min_values[idx]
                )
            elif idx >= n_default_offset:
                val = spec.param_defaults[idx - n_default_offset]
            else:
                raise ValueError(
                    f"Operator '{op_name}' missing required parameter '{pname}'"
                )
            resolved_params.append(val)

        return OperatorNode(
            op_name=op_name,
            expr_args=expr_args,
            scalar_params=tuple(resolved_params),
        )

    raise ValueError(f"Disallowed syntax node: {type(node).__name__}")


def compile_expression(formula: str) -> ExprNode:
    """安全解析因子公式字符串为向量化 ``ExprNode`` 语法树。"""
    if not isinstance(formula, str) or not formula.strip():
        raise ValueError("Formula must be a non-empty string")
    preprocessed = _FIELD_TOKEN_RE.sub(r"_F_\1", formula.strip())
    if "$" in preprocessed:
        raise ValueError(f"Unsupported field token in formula: {formula}")
    try:
        tree = ast.parse(preprocessed, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"Invalid expression syntax: {exc.msg}") from exc
    return _compile_ast_node(tree)


def bars_dict_to_panel(
    bars_by_sym: Mapping[str, Sequence[Bar]],
) -> PanelTensorContext:
    """将多标的 ``Bar`` 序列按时间戳并集对齐为 ``(T, N)`` ``PanelTensorContext``。"""
    if not bars_by_sym:
        raise ValueError("bars_by_sym cannot be empty")
    symbols = tuple(sorted(bars_by_sym.keys()))
    ts_set = {
        bar.timestamp
        for sym in symbols
        for bar in bars_by_sym[sym]
    }
    if not ts_set:
        raise ValueError("bars_by_sym contains no bars")
    timestamps = tuple(sorted(ts_set))
    ts_index = {ts: idx for idx, ts in enumerate(timestamps)}

    t_len = len(timestamps)
    n_assets = len(symbols)
    fields: dict[str, np.ndarray] = {
        name: np.full((t_len, n_assets), np.nan, dtype=np.float64)
        for name in VALID_FIELDS
    }

    for col_idx, sym in enumerate(symbols):
        for bar in bars_by_sym[sym]:
            row_idx = ts_index[bar.timestamp]
            o = float(bar.open)
            h = float(bar.high)
            l = float(bar.low)
            c = float(bar.close)
            v = float(bar.volume)
            fields["open"][row_idx, col_idx] = o
            fields["high"][row_idx, col_idx] = h
            fields["low"][row_idx, col_idx] = l
            fields["close"][row_idx, col_idx] = c
            fields["volume"][row_idx, col_idx] = v
            raw_vwap = getattr(bar, "vwap", None)
            if raw_vwap is not None and math.isfinite(float(raw_vwap)):
                fields["vwap"][row_idx, col_idx] = float(raw_vwap)
            elif math.isfinite(h) and math.isfinite(l) and math.isfinite(c):
                fields["vwap"][row_idx, col_idx] = (h + l + c) / 3.0

    return PanelTensorContext(
        fields=fields,
        timestamps=timestamps,
        symbols=symbols,
    )
