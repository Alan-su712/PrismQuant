"""H1 动量模块：零未来函数、权重上限、市场开关、净值模拟与退市处理的单元测试。"""

from __future__ import annotations

import numpy as np
import pandas as pd

from quant_system.backtest.pit_momentum_audit import Market, build_returns, simulate, stats
from quant_system.strategy.pit_momentum import (
    MomentumParams,
    inverse_vol_weights,
    market_scale,
    rank_candidates,
    select_holdings,
    target_weights,
)


def _walk(t_days=320, n=6, seed=7, drift=0.0008):
    rng = np.random.default_rng(seed)
    rets = rng.normal(drift, 0.01, size=(t_days, n))
    rets[:, 0] += 0.0015  # 让第 0 只明显更强
    return 100.0 * np.cumprod(1.0 + rets, axis=0)


def test_rank_candidates_ignores_future_rows():
    adj = _walk()
    dv = np.full_like(adj, 5e7)
    member = np.ones(adj.shape[1], dtype=bool)
    t = 280
    base = rank_candidates(adj, dv, member, t)
    assert base, "合成上升序列应当有候选"
    future = adj.copy()
    future[t + 1 :] = np.where(np.arange(adj.shape[1]) % 2 == 0, 1e6, 1e-3)  # 极端的未来涨跌
    future_dv = dv.copy()
    future_dv[t + 1 :] = 0.0
    after = rank_candidates(future, future_dv, member, t)
    assert [(c.col, round(c.score, 12)) for c in base] == [(c.col, round(c.score, 12)) for c in after]
    # 把未来整段截掉，结果也必须相同
    cut = rank_candidates(adj[: t + 1], dv[: t + 1], member, t)
    assert [c.col for c in base] == [c.col for c in cut]


def test_target_weights_ignores_future_and_non_members():
    adj = _walk(n=6)
    dv = np.full_like(adj, 5e7)
    member = np.array([True, True, True, True, False, True])
    t = 280
    w1, info1 = target_weights(adj, dv, member, spy_col=5, t=t, current_cols=[])
    spoiled = adj.copy()
    spoiled[t + 1 :] *= 1e3
    w2, _ = target_weights(spoiled, dv, member, spy_col=5, t=t, current_cols=[])
    assert w1 == w2
    assert 4 not in w1  # 非成分不得入选
    assert sum(w1.values()) <= 1.0 + 1e-9


def test_filters_dollar_volume_trend_and_history():
    adj = _walk(n=3)
    dv = np.full_like(adj, 5e7)
    member = np.ones(3, dtype=bool)
    t = 280
    dv[t - 5 : t + 1, 1] = 1e5  # 流动性不足
    adj[t - 30 : t + 1, 2] = adj[t - 31, 2] * np.linspace(1.0, 0.5, 31)  # 跌破 200 日线
    cols = [c.col for c in rank_candidates(adj, dv, member, t)]
    assert 1 not in cols and 2 not in cols
    short = rank_candidates(adj, dv, member, 100)  # 历史不足 252 日
    assert short == []
    adj2 = _walk(n=3)
    adj2[150, 0] = np.nan  # 窗口内缺价
    assert 0 not in [c.col for c in rank_candidates(adj2, np.full_like(adj2, 5e7), member, 280)]


def test_inverse_vol_weights_cap_and_sum():
    p = MomentumParams()
    w = inverse_vol_weights([0.2, 0.25, 0.3, 0.35, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65], p)
    assert abs(w.sum() - 1.0) < 1e-9 and (w <= p.weight_cap + 1e-9).all()
    skew = inverse_vol_weights([0.10] + [1.5] * 9, p)  # 极低波动者被封顶，其余再分配
    assert abs(skew[0] - p.weight_cap) < 1e-9 and abs(skew.sum() - 1.0) < 1e-9
    few = inverse_vol_weights([0.3, 0.3], p)  # 只有 2 只：总仓位 40%，其余留现金
    assert abs(few.sum() - 0.4) < 1e-9
    assert inverse_vol_weights([], p).size == 0


def test_market_scale_regimes():
    n = 260
    bull = 100.0 * np.cumprod(np.full(n, 1.0004))
    assert market_scale(bull, n - 1) == 1.0  # 低波动牛市满仓
    bear = np.concatenate([np.linspace(100, 200, 230), np.linspace(200, 120, 30)])
    assert market_scale(bear, n - 1) == 0.0  # 跌破 200 日线
    rng = np.random.default_rng(3)
    wild = 100.0 * np.cumprod(1.0 + np.concatenate([np.full(239, 0.002), rng.normal(0.0, 0.04, 21)]))
    s = market_scale(wild, n - 1)
    assert 0.0 < s < 1.0  # 高波动缩仓
    assert market_scale(bull, 100) == 0.0  # 历史不足
    spoiled = bull.copy()
    spoiled[n:] = 1.0
    assert market_scale(np.concatenate([bull, spoiled[n:]]), n - 1) == 1.0


def test_select_holdings_buffer():
    from quant_system.strategy.pit_momentum import Candidate

    p = MomentumParams(top_k=3, keep_rank=5)
    cands = [Candidate(col=i, score=10 - i, mom=0.1, vol=0.2, rank=i + 1) for i in range(8)]
    # 既有持仓 6、7 已掉出前 5 名，必须被替换；既有 4 仍在缓冲区内保留
    chosen = select_holdings(cands, [4, 6, 7], p)
    assert chosen[0] == 4 and 6 not in chosen and 7 not in chosen and len(chosen) == 3
    assert chosen[1:] == [0, 1]


def test_simulate_costs_and_drift():
    ret = np.zeros((12, 2))
    ret[:, 0] = 0.01
    nav = simulate(ret, [(0, {0: 1.0})], 0, 10, bps=0.0)
    assert abs(nav[-1] - 1.01 ** 10) < 1e-9
    nav_cost = simulate(ret, [(0, {0: 1.0})], 0, 10, bps=10.0)
    assert abs(nav_cost[0] - (1.0 - 0.001)) < 1e-12  # 一次买入成本 10bps
    # 调仓日成本：全部换成资产 1 的换手 = 2×NAV（卖旧买新）
    nav2 = simulate(ret, [(0, {0: 1.0}), (5, {1: 1.0})], 0, 10, bps=10.0)
    assert nav2[5] < nav2[4] * 1.01  # 调仓日扣了成本
    cash_only = simulate(ret, [], 0, 10, bps=5.0)
    assert (cash_only == 1.0).all()
    st = stats(nav)
    assert st["mdd"] == 0.0 and st["total"] > 0


def _mini_market(prices: np.ndarray) -> Market:
    dates = pd.bdate_range("2020-01-01", periods=prices.shape[0])
    return Market(
        dates=dates, tickers=[f"T{i}" for i in range(prices.shape[1])], adj=prices,
        dollar_volume=np.full_like(prices, 1e8), member_spans=[], spy_col=0, shy_col=0, s0=0,
        end_idx=prices.shape[0] - 1,
    )


def test_delist_shock_after_ten_missing_sessions():
    prices = np.full((40, 2), 100.0)
    prices[6:, 1] = np.nan  # 第 5 行是最后一笔报价
    mkt = _mini_market(prices)
    ret = build_returns(mkt, delist_shock=-0.30)
    hit = 5 + 10 + 1
    assert ret[hit, 1] == -0.30
    assert (ret[:hit, 1] == 0.0).all() and (ret[hit + 1 :, 1] == 0.0).all()
    assert (ret[:, 0] == 0.0).all()
    # 临时缺口之后恢复报价：不是退市，不触发冲击；缺口收益在恢复日一次性补全
    prices2 = np.full((40, 2), 100.0)
    prices2[10:15, 1] = np.nan
    prices2[15:, 1] = 110.0
    ret2 = build_returns(_mini_market(prices2), delist_shock=-0.30)
    assert abs(ret2[15, 1] - 0.10) < 1e-12 and (ret2[:, 1] > -0.2).all()
    # 样本末尾不足 10 日缺价的标的不触发冲击
    prices3 = np.full((40, 2), 100.0)
    prices3[34:, 1] = np.nan
    assert (build_returns(_mini_market(prices3), -0.30)[:, 1] == 0.0).all()
