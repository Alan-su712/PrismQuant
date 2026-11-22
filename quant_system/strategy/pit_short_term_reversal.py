"""H8 PIT 标普500 日频 RSI(2) 超跌反转（流动性提供）：纯函数（零未来函数）。

所有函数在行索引 `t` 的输出只依赖 `[:t+1]` 的数据，传入更晚的行不会改变结果。
对应研究登记：docs/research/H8_pit_short_term_reversal_registration.md（参数写死，不得调参）。
参考：Lehmann (1990)；Nagel (2012)；Avramov-Chordia-Goyal (2006)；Connors & Alvarez (2009)。
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd


@dataclass(frozen=True)
class ReversalParams:
    max_positions: int = 10
    slot_pct: float = 0.10
    rsi_period: int = 2
    rsi_entry: float = 10.0
    sma_trend: int = 200
    sma_exit: int = 5
    max_hold_days: int = 10
    min_dollar_volume: float = 20e6
    dollar_volume_window: int = 20
    idle_in_spy: bool = False


def wilder_rsi_matrix(adj: np.ndarray, period: int = 2) -> np.ndarray:
    """Wilder RSI（因果）。任何一行价格缺失即重置该列的平滑状态。"""
    total, n = adj.shape
    out = np.full((total, n), np.nan)
    count = np.zeros(n, dtype=int)
    avg_gain = np.zeros(n)
    avg_loss = np.zeros(n)
    sum_gain = np.zeros(n)
    sum_loss = np.zeros(n)
    for t in range(1, total):
        cur, prev = adj[t], adj[t - 1]
        ok = np.isfinite(cur) & np.isfinite(prev)
        bad = ~ok
        count[bad] = 0
        sum_gain[bad] = 0.0
        sum_loss[bad] = 0.0
        avg_gain[bad] = 0.0
        avg_loss[bad] = 0.0
        diff = np.where(ok, cur - prev, 0.0)
        gain = np.where(diff > 0, diff, 0.0)
        loss = np.where(diff < 0, -diff, 0.0)
        warm = ok & (count < period)
        sum_gain[warm] += gain[warm]
        sum_loss[warm] += loss[warm]
        count[ok] += 1
        init = ok & (count == period)
        avg_gain[init] = sum_gain[init] / period
        avg_loss[init] = sum_loss[init] / period
        run = ok & (count > period)
        avg_gain[run] = (avg_gain[run] * (period - 1) + gain[run]) / period
        avg_loss[run] = (avg_loss[run] * (period - 1) + loss[run]) / period
        ready = ok & (count >= period)
        with np.errstate(divide="ignore", invalid="ignore"):
            rs = avg_gain / avg_loss
            rsi = 100.0 - 100.0 / (1.0 + rs)
        rsi = np.where(avg_loss[:] <= 0, np.where(avg_gain > 0, 100.0, 50.0), rsi)
        out[t] = np.where(ready, rsi, np.nan)
    return out


def compute_indicators(adj: np.ndarray, dollar_volume: np.ndarray, params: ReversalParams) -> dict[str, np.ndarray]:
    """所有指标矩阵都是因果的：第 t 行只用到 [:t+1]。"""
    frame = pd.DataFrame(adj)
    valid = (frame.notna() & (frame > 0)).astype(float)
    window = params.sma_trend + 1
    complete = valid.rolling(window, min_periods=window).sum().to_numpy() == window
    sma_trend = frame.rolling(params.sma_trend, min_periods=params.sma_trend).mean().to_numpy()
    sma_exit = frame.rolling(params.sma_exit, min_periods=params.sma_exit).mean().to_numpy()
    dvol = (
        pd.DataFrame(dollar_volume)
        .rolling(params.dollar_volume_window, min_periods=params.dollar_volume_window)
        .median()
        .to_numpy()
    )
    ret3 = np.full(adj.shape, np.nan)
    with np.errstate(divide="ignore", invalid="ignore"):
        ret3[3:] = adj[3:] / adj[:-3] - 1.0
    down = np.zeros(adj.shape, dtype=bool)
    with np.errstate(invalid="ignore"):
        down[1:] = adj[1:] < adj[:-1]
    with np.errstate(invalid="ignore"):
        above_exit = adj > sma_exit
    return {
        "rsi": wilder_rsi_matrix(adj, params.rsi_period),
        "sma_trend": sma_trend,
        "sma_exit": sma_exit,
        "above_exit": above_exit,
        "dvol": dvol,
        "ret3": ret3,
        "down": down,
        "complete": complete,
    }


def uptrend_eligible_cols(adj: np.ndarray, ind: dict[str, np.ndarray], member: np.ndarray, t: int, params: ReversalParams) -> np.ndarray:
    with np.errstate(invalid="ignore"):
        mask = (
            member
            & ind["complete"][t]
            & (ind["dvol"][t] >= params.min_dollar_volume)
            & (adj[t] > ind["sma_trend"][t])
        )
    return np.flatnonzero(mask)


def rank_reversal_entries(
    adj: np.ndarray,
    ind: dict[str, np.ndarray],
    member: np.ndarray,
    t: int,
    held_cols: set[int] | frozenset[int],
    params: ReversalParams,
) -> tuple[list[int], np.ndarray]:
    """返回（按优先级排序的入场候选列, 全部满足上升趋势+流动性的资格列）。"""
    elig = uptrend_eligible_cols(adj, ind, member, t, params)
    if len(elig) == 0:
        return [], elig
    rsi = ind["rsi"][t, elig]
    with np.errstate(invalid="ignore"):
        hit = (rsi < params.rsi_entry) & ind["down"][t, elig]
    cols = elig[hit]
    if len(cols) == 0:
        return [], elig
    r = ind["rsi"][t, cols]
    r3 = np.where(np.isfinite(ind["ret3"][t, cols]), ind["ret3"][t, cols], np.inf)
    order = np.lexsort((cols, r3, r))
    ranked = [int(cols[i]) for i in order if int(cols[i]) not in held_cols]
    return ranked, elig


def should_exit_position(adj_col: np.ndarray, t: int, entry_exec_idx: int, params: ReversalParams) -> bool:
    """首个满足「收盘高于 SMA5」或「持有满 max_hold_days 个交易日」的日子 t 触发出场。"""
    if t - entry_exec_idx >= params.max_hold_days - 1:
        return True
    n = params.sma_exit
    if t < n - 1:
        return False
    win = adj_col[t - n + 1 : t + 1]
    if not np.all(np.isfinite(win)):
        return False
    return bool(adj_col[t] > win.mean())
