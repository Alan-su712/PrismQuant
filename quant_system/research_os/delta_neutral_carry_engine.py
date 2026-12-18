"""Delta-Neutral 加密期现资金费率收租组合回测引擎（L2 研究层 · 严守零未来函数与 1.5× 资本约束）。

核心经济学机制：
- 1:1 现货多头 + 2× 逐仓永续空头（总资本占用 = 1.0x 现货 + 0.5x 保证金 = 1.5x），
  对冲标的涨跌方向风险（Delta-Neutral 净 Beta ≈ 0），专门收割加密永续合约牛市/动量期
  杠杆多头持续支付的结构性正资金费率溢价；
- 严格点时因果（Strong PIT Causality）：
  * 复用 `_align_institutional_panel` 对齐多标的面板，未上市前绝不 `bfill`、绝不交易；
  * 仅使用 `<= t` 历史计算 `funding_ma_bars` 因果滚动均值费率，折算真实 8h 结算步长
    (`bar_sec / 28800`) 年化毛费率，减去 14 天摊薄双边成本后除以 `capital_multiplier`；
  * 严格 `t` 决策、`t+1` 生效执行：已持有对连续 `neg_exit_streak` 根费率为负（或连续
    非正费率且因果净年化 < 0）则于下期平仓并扣半边出场摩擦；空余槽位按因果净年化从高
    到低择优建仓（净年化 >= risk_free_apy_pct + safety_margin_pct）并扣半边入场摩擦；
  * 每期收益扣除真实换手摩擦与保守基差波动再平衡滑点（`0.02 * |ret_1[t]| * |Δw| + 0.5 bps/rebal`），
    并执行 `nav <= 0.01` 破产即停防线；
- 完整四重防过拟合审计内置：
  1) 80/20 硬锁样本外盲测（IS / OOS / Full 完整绩效）；
  2) Pure-OOS Deflated Sharpe Ratio（DSR，真实偏度、原始峰度与累计试验次数）；
  3) 9 邻域 `(safety_margin_pct × funding_ma_bars)` CSCV / PBO（带边界 Purge + Embargo）；
  4) 2× 摩擦极限压力测试（48 bps 双边成本同路径独立复跑）。
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.hmm_regime import _bars_per_year
from quant_system.research_os.institutional_math import compute_cscv_pbo_and_cpcv
from quant_system.research_os.institutional_portfolio_engine import (
    _align_institutional_panel,
    _bar_seconds,
    _compute_segment_metrics,
    _rolling_mean_causal,
)
from quant_system.research_os.overfit_metrics import compute_deflated_sharpe_ratio

STRATEGY_PRESET_NAME = "delta_neutral_funding_carry"
STRATEGY_FAMILY_NAME = "DELTA_NEUTRAL_CARRY"

_BANKRUPTCY_NAV_FLOOR: float = 0.01
_HOLDING_AMORTIZATION_DAYS: float = 14.0
_BASIS_VOL_SLIPPAGE_COEFF: float = 0.02
_REBAL_BASIS_DRAG_RATE: float = 0.5e-4  # 0.5 bps / rebalance unit notional
_ISOLATED_REBAL_RALLY_THR: float = 0.25  # 2x 逐仓永续空头累计涨幅 >= 25% 强制跨账户保证金再平衡
_ISOLATED_LIQ_JUMP_THR: float = 0.45  # 单步跳涨或未再平衡累计涨幅 >= 45% 触发 2x 逐仓强平爆仓
_ISOLATED_LIQ_BASE_PENALTY: float = 0.05  # 强平清算罚金与脱对冲基础冲击（按仓位名义计）
_ISOLATED_LIQ_EXCESS_COEFF: float = 0.15  # 超过 45% 跳涨部分的附加穿仓/滑点冲击系数
_HOLDING_BASIS_QUAD_COEFF: float = 0.012  # 持仓期常规波动基差拖拽系数（与 r^2 对称，零方向 Beta）
_HOLDING_BASIS_TAIL_COEFF: float = 0.025  # 持仓期大幅波动（|r| > 6%）保守基差冲击系数
_HOLDING_BASIS_TAIL_THR: float = 0.06
_DEFAULT_FUNDING_INTERVAL_SEC: float = 28_800.0
_MIN_VALID_FUNDING_INTERVAL_SEC: float = 900.0
_MAX_VALID_FUNDING_INTERVAL_SEC: float = 86_400.0

__all__ = [
    "STRATEGY_PRESET_NAME",
    "STRATEGY_FAMILY_NAME",
    "run_delta_neutral_carry_backtest",
]


def _extract_funding_interval_matrix(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
    symbols: Sequence[str],
    timestamps: np.ndarray,
) -> np.ndarray:
    """从原始面板提取各标的逐期真实 `funding_interval_sec`（缺省回退 28800s，严格因果前向填充）。"""
    t_len = int(timestamps.size)
    n_cols = len(symbols)
    iv_mat = np.full((t_len, n_cols), _DEFAULT_FUNDING_INTERVAL_SEC, dtype=np.float64)
    ts_to_idx = {int(ts_val): idx for idx, ts_val in enumerate(timestamps)}

    for j, sym in enumerate(symbols):
        bars = panel.get(sym)
        if not bars:
            continue
        obs_iv: dict[int, float] = {}
        for bar in bars:
            if not isinstance(bar, Mapping):
                continue
            raw_t = bar.get("t") if "t" in bar else bar.get("ts")
            raw_iv = bar.get("funding_interval_sec")
            if raw_t is None or raw_iv is None or isinstance(raw_iv, bool):
                continue
            try:
                t_int = int(float(raw_t))
                iv_val = float(raw_iv)
            except (TypeError, ValueError):
                continue
            if (
                t_int in ts_to_idx
                and math.isfinite(iv_val)
                and _MIN_VALID_FUNDING_INTERVAL_SEC <= iv_val <= _MAX_VALID_FUNDING_INTERVAL_SEC
            ):
                obs_iv[ts_to_idx[t_int]] = iv_val
        if not obs_iv:
            continue
        last_iv = _DEFAULT_FUNDING_INTERVAL_SEC
        has_seen = False
        for i in range(t_len):
            if i in obs_iv:
                last_iv = obs_iv[i]
                has_seen = True
                iv_mat[i, j] = last_iv
            elif has_seen:
                iv_mat[i, j] = last_iv
    return iv_mat


def _build_carry_neighborhood_grid(
    safety_margin_pct: float,
    funding_ma_bars: int,
) -> list[tuple[float, int]]:
    """构造围绕主配置的 9 个低自由度结构邻域 `(safety_margin_pct, funding_ma_bars)`。"""
    m0 = max(0.0, float(safety_margin_pct))
    if m0 >= 1.0:
        m_vals = [
            round(max(0.25, m0 - 1.0), 4),
            round(m0, 4),
            round(m0 + 1.0, 4),
        ]
    elif m0 > 0.0:
        m_vals = [
            round(max(0.0, m0 * 0.5), 4),
            round(m0, 4),
            round(m0 + 1.0, 4),
        ]
    else:
        m_vals = [0.0, 0.75, 1.5]
    # 去重保序且确保恰好 3 个不同门槛
    m_grid: list[float] = []
    for mv in m_vals:
        if mv not in m_grid:
            m_grid.append(mv)
    while len(m_grid) < 3:
        m_grid.append(round(m_grid[-1] + 1.0, 4))

    w0 = max(1, int(funding_ma_bars))
    if w0 <= 2:
        w_set = sorted({1, 2, 4, w0})[:3]
        if w0 not in w_set:
            w_set[-1] = w0
            w_set.sort()
        w_grid = w_set
    else:
        w_lo = max(2, int(round(w0 * 0.5)))
        if w_lo == w0:
            w_lo = max(1, w0 - 1)
        w_hi = max(w0 + 2, int(round(w0 * 1.5)))
        w_grid = sorted({w_lo, w0, w_hi})
        while len(w_grid) < 3:
            w_grid.append(w_grid[-1] + 2)

    grid: list[tuple[float, int]] = []
    for mv in m_grid:
        for wv in w_grid:
            grid.append((float(mv), int(wv)))
    return grid


def _compute_causal_net_apy_matrix(
    fr_bar: np.ndarray,
    listed_mask: np.ndarray,
    *,
    ppy: float,
    funding_ma_bars: int,
    roundtrip_cost_bps: float,
    capital_multiplier: float,
    slippage_mult: float = 1.0,
) -> np.ndarray:
    """严格因果计算 `(T, N)` 净年化资本收益率矩阵（仅使用 `<= t` 历史，入场摊薄成本按 `slippage_mult` 真实放大）。"""
    w = max(1, int(funding_ma_bars))
    min_p = max(1, min(w, max(2, w // 2)))
    fr_bar_ma = _rolling_mean_causal(
        fr_bar,
        window=w,
        min_periods=min_p,
        valid_mask=listed_mask,
    )
    gross_apy_notional_pct = fr_bar_ma * float(ppy) * 100.0
    eff_rt_bps = max(0.0, float(roundtrip_cost_bps)) * max(0.0, float(slippage_mult))
    amortized_fee_apy_pct = (eff_rt_bps / 100.0) * (
        365.0 / _HOLDING_AMORTIZATION_DAYS
    )
    cap_mult = max(1.0, float(capital_multiplier))
    return (gross_apy_notional_pct - amortized_fee_apy_pct) / cap_mult


def _simulate_delta_neutral_carry_ledger(
    aligned: Mapping[str, Any],
    *,
    interval: str,
    ppy: float,
    risk_free_apy_pct: float,
    safety_margin_pct: float,
    max_open_pairs: int,
    roundtrip_cost_bps: float,
    slippage_mult: float,
    capital_multiplier: float,
    funding_ma_bars: int,
    neg_exit_streak: int,
    net_apy_on_capital: np.ndarray | None = None,
    funding_interval_sec_mat: np.ndarray | None = None,
) -> dict[str, Any]:
    """执行严格 `t` 决策 `t+1` 生效、1.5× 资本约束、2× 逐仓保证金再平衡/强平与真实摩擦的 Delta-Neutral Carry 逐期账本。"""
    ret_1: np.ndarray = aligned["ret_1"]
    close_ff: np.ndarray = aligned["close_ff"]
    listed_mask: np.ndarray = aligned["listed_mask"]
    observed_mask: np.ndarray = aligned["observed_mask"]
    funding_rate: np.ndarray = aligned["funding_rate"]
    t_len, n_cols = ret_1.shape

    ret_clean = np.nan_to_num(ret_1, nan=0.0, posinf=0.0, neginf=0.0)
    bar_sec = float(_bar_seconds(interval))
    if funding_interval_sec_mat is not None and funding_interval_sec_mat.shape == funding_rate.shape:
        iv_safe = np.where(
            np.isfinite(funding_interval_sec_mat) & (funding_interval_sec_mat > 0.0),
            funding_interval_sec_mat,
            _DEFAULT_FUNDING_INTERVAL_SEC,
        )
        fr_bar = funding_rate * (bar_sec / iv_safe)
    else:
        fr_bar = funding_rate * (bar_sec / _DEFAULT_FUNDING_INTERVAL_SEC)

    eff_cap_mult = max(1.0, float(capital_multiplier))
    eff_max_pairs = max(1, int(max_open_pairs))
    eff_rt_bps = max(0.0, float(roundtrip_cost_bps))
    eff_slip = max(0.0, float(slippage_mult))
    eff_neg_streak = max(1, int(neg_exit_streak))
    hurdle_apy_pct = float(risk_free_apy_pct) + max(0.0, float(safety_margin_pct))

    pair_capital_budget = 1.0 / float(eff_max_pairs)
    pair_notional_weight = pair_capital_budget / eff_cap_mult
    max_total_notional = 1.0 / eff_cap_mult
    half_rt_fee_rate = eff_rt_bps * 0.5 * 1e-4 * eff_slip
    full_rt_fee_rate = eff_rt_bps * 1e-4 * eff_slip

    if net_apy_on_capital is None:
        net_apy_mat = _compute_causal_net_apy_matrix(
            fr_bar,
            listed_mask,
            ppy=ppy,
            funding_ma_bars=funding_ma_bars,
            roundtrip_cost_bps=eff_rt_bps,
            capital_multiplier=eff_cap_mult,
            slippage_mult=eff_slip,
        )
    else:
        net_apy_mat = net_apy_on_capital

    weights_hist = np.zeros((t_len, n_cols), dtype=np.float64)
    net_returns = np.zeros(t_len, dtype=np.float64)
    turnovers = np.zeros(t_len, dtype=np.float64)
    fee_drags = np.zeros(t_len, dtype=np.float64)
    basis_drags = np.zeros(t_len, dtype=np.float64)
    funding_pnls = np.zeros(t_len, dtype=np.float64)
    liquidation_losses = np.zeros(t_len, dtype=np.float64)
    equity_curve = np.ones(t_len, dtype=np.float64)

    nav = 1.0
    w_prev = np.zeros(n_cols, dtype=np.float64)
    anchor_prices = np.zeros(n_cols, dtype=np.float64)
    neg_fr_streaks = np.zeros(n_cols, dtype=np.int32)
    neg_apy_streaks = np.zeros(n_cols, dtype=np.int32)
    bankrupt = False
    neg_exit_count = 0
    open_entry_count = 0
    margin_rebalance_count = 0
    liquidation_count = 0
    max_cum_rally_observed = 0.0

    for t in range(t_len):
        if bankrupt:
            weights_hist[t] = 0.0
            net_returns[t] = 0.0
            equity_curve[t] = nav
            continue

        forced_liquidated_this_bar: set[int] = set()
        rebal_turnover_t = 0.0
        rebal_fee_t = 0.0
        rebal_basis_t = 0.0
        holding_basis_t = 0.0
        liq_loss_t = 0.0

        # 1) 结算 [t-1, t] 期实际持仓的资金费率、2x 逐仓空头累计涨幅（强平/再平衡）与持仓期基差冲击
        if t > 0:
            funding_pnl_t = float(np.dot(w_prev, fr_bar[t]))
            for j in range(n_cols):
                wj = float(w_prev[j])
                if wj <= 1e-12:
                    continue
                step_r = float(ret_clean[t, j])
                abs_r = abs(step_r)
                # 保守持仓期基差冲击（与标的实际波动关联，对涨跌方向对称以保持 Delta-Neutral 净 Beta ≈ 0）
                holding_basis_t += (
                    wj
                    * (
                        _HOLDING_BASIS_QUAD_COEFF * (step_r * step_r)
                        + _HOLDING_BASIS_TAIL_COEFF * max(0.0, abs_r - _HOLDING_BASIS_TAIL_THR)
                    )
                    * eff_slip
                )

                px_t = float(close_ff[t, j]) if math.isfinite(close_ff[t, j]) else 0.0
                px_prev = float(close_ff[t - 1, j]) if math.isfinite(close_ff[t - 1, j]) else 0.0
                if anchor_prices[j] <= 1e-12 and px_prev > 1e-12:
                    anchor_prices[j] = px_prev

                cum_rally = (
                    (px_t / anchor_prices[j] - 1.0)
                    if (anchor_prices[j] > 1e-12 and px_t > 1e-12)
                    else step_r
                )
                if math.isfinite(cum_rally) and cum_rally > max_cum_rally_observed:
                    max_cum_rally_observed = float(cum_rally)

                # 单步跳涨 >= 45%（或累计未及再平衡直接击穿 >= 45%）：触发 2x 逐仓空头强平爆仓损益并强制平仓
                if step_r >= _ISOLATED_LIQ_JUMP_THR or cum_rally >= _ISOLATED_LIQ_JUMP_THR:
                    breach_excess = max(0.0, max(step_r, cum_rally) - _ISOLATED_LIQ_JUMP_THR)
                    liq_loss_t += wj * (
                        _ISOLATED_LIQ_BASE_PENALTY
                        + _ISOLATED_LIQ_EXCESS_COEFF * breach_excess * max(1.0, eff_slip)
                    )
                    forced_liquidated_this_bar.add(j)
                    liquidation_count += 1
                    anchor_prices[j] = 0.0
                elif cum_rally >= _ISOLATED_REBAL_RALLY_THR:
                    # 距上次建仓/再平衡累计上涨 >= 25%：强制触发跨账户保证金再平衡并扣真实双边摩擦成本
                    margin_rebalance_count += 1
                    rebal_turnover_t += wj
                    rebal_fee_t += wj * full_rt_fee_rate
                    rebal_basis_t += (
                        wj * (_BASIS_VOL_SLIPPAGE_COEFF * abs_r + _REBAL_BASIS_DRAG_RATE) * eff_slip
                    )
                    if px_t > 1e-12:
                        anchor_prices[j] = px_t

            pre_trade_pnl_t = funding_pnl_t - liq_loss_t - holding_basis_t - rebal_fee_t - rebal_basis_t
            gross_end = 1.0 + pre_trade_pnl_t
            if (
                (not math.isfinite(gross_end))
                or gross_end <= 1e-6
                or (nav * gross_end) <= _BANKRUPTCY_NAV_FLOOR
            ):
                if (not math.isfinite(gross_end)) or gross_end <= 1e-6:
                    realized_ret = -1.0
                    nav = 0.0
                else:
                    realized_ret = max(-0.999999, pre_trade_pnl_t)
                    nav = max(0.0, nav * (1.0 + realized_ret))
                bankrupt = True
                net_returns[t] = realized_ret
                turnovers[t] = rebal_turnover_t
                fee_drags[t] = rebal_fee_t
                basis_drags[t] = holding_basis_t + rebal_basis_t
                funding_pnls[t] = funding_pnl_t
                liquidation_losses[t] = liq_loss_t
                equity_curve[t] = nav
                w_prev = np.zeros(n_cols, dtype=np.float64)
                anchor_prices = np.zeros(n_cols, dtype=np.float64)
                weights_hist[t] = 0.0
                continue
        else:
            funding_pnl_t = 0.0

        # 2) 在时刻 t 收盘执行纯因果持仓管理决策（仅用 <= t 信息，于 t+1 生效）
        w_new = w_prev.copy()
        exited_this_bar: set[int] = set(forced_liquidated_this_bar)

        for j in forced_liquidated_this_bar:
            w_new[j] = 0.0
            neg_fr_streaks[j] = 0
            neg_apy_streaks[j] = 0
            anchor_prices[j] = 0.0

        for j in range(n_cols):
            if j in forced_liquidated_this_bar:
                continue
            if not listed_mask[t, j]:
                w_new[j] = 0.0
                anchor_prices[j] = 0.0
                neg_fr_streaks[j] = 0
                neg_apy_streaks[j] = 0
                continue

            if w_prev[j] <= 1e-12:
                anchor_prices[j] = 0.0
                neg_fr_streaks[j] = 0
                neg_apy_streaks[j] = 0
                continue

            if not observed_mask[t, j]:
                # 缺口/停牌期不强行交易，保留原仓位
                continue

            fr_now = float(funding_rate[t, j])
            apy_now = float(net_apy_mat[t, j]) if math.isfinite(net_apy_mat[t, j]) else math.nan

            if fr_now < 0.0:
                neg_fr_streaks[j] += 1
            else:
                neg_fr_streaks[j] = 0

            if fr_now <= 0.0 and math.isfinite(apy_now) and apy_now < 0.0:
                neg_apy_streaks[j] += 1
            else:
                neg_apy_streaks[j] = 0

            # 连续 neg_exit_streak 期负费率（或连续非正费率且净年化 < 0）触发下期平仓
            if neg_fr_streaks[j] >= eff_neg_streak or neg_apy_streaks[j] >= eff_neg_streak:
                w_new[j] = 0.0
                anchor_prices[j] = 0.0
                neg_fr_streaks[j] = 0
                neg_apy_streaks[j] = 0
                exited_this_bar.add(j)
                neg_exit_count += 1

        # 3) 空余槽位按严格因果 net_apy_on_capital >= RF + margin 从高到低择优建仓
        active_count = int(np.sum(w_new > 1e-12))
        free_slots = max(0, eff_max_pairs - active_count)
        if free_slots > 0:
            candidates: list[tuple[float, int]] = []
            for j in range(n_cols):
                if w_new[j] > 1e-12 or j in exited_this_bar:
                    continue
                if not (listed_mask[t, j] and observed_mask[t, j]):
                    continue
                if float(funding_rate[t, j]) <= 0.0:
                    continue
                apy_val = float(net_apy_mat[t, j])
                if not math.isfinite(apy_val) or apy_val < hurdle_apy_pct:
                    continue
                candidates.append((apy_val, j))

            if candidates:
                candidates.sort(key=lambda item: (-item[0], item[1]))
                for _apy_val, j in candidates[:free_slots]:
                    w_new[j] = pair_notional_weight
                    px_open = float(close_ff[t, j]) if math.isfinite(close_ff[t, j]) else 0.0
                    anchor_prices[j] = px_open if px_open > 1e-12 else 0.0
                    neg_fr_streaks[j] = 0
                    neg_apy_streaks[j] = 0
                    open_entry_count += 1

        # 硬保证名义权重非负、总名义敞口 <= 1 / capital_multiplier（总资本占用 <= 1.0）
        w_new = np.maximum(0.0, w_new)
        total_notional = float(np.sum(w_new))
        if total_notional > max_total_notional + 1e-12 and total_notional > 1e-12:
            w_new *= max_total_notional / total_notional

        # 4) 计算半边开平仓摩擦 + 保守基差波动滑点 + 跨账户再平衡摩擦 + 2x 逐仓强平损益
        delta_w = np.abs(w_new - w_prev)
        trade_turnover_t = float(np.sum(delta_w))
        turnover_t = trade_turnover_t + rebal_turnover_t
        fee_cost_t = trade_turnover_t * half_rt_fee_rate + rebal_fee_t
        trade_basis_t = (
            float(np.sum(_BASIS_VOL_SLIPPAGE_COEFF * np.abs(ret_clean[t]) * delta_w))
            + _REBAL_BASIS_DRAG_RATE * trade_turnover_t
        ) * eff_slip
        basis_slip_t = trade_basis_t + holding_basis_t + rebal_basis_t

        net_ret_t = funding_pnl_t - fee_cost_t - basis_slip_t - liq_loss_t
        next_nav = nav * (1.0 + net_ret_t)
        if (not math.isfinite(next_nav)) or next_nav <= _BANKRUPTCY_NAV_FLOOR:
            nav = max(0.0, next_nav) if math.isfinite(next_nav) else 0.0
            bankrupt = True
            w_new = np.zeros(n_cols, dtype=np.float64)
            anchor_prices = np.zeros(n_cols, dtype=np.float64)
        else:
            nav = float(next_nav)

        w_prev = w_new
        weights_hist[t] = w_new
        net_returns[t] = net_ret_t
        turnovers[t] = turnover_t
        fee_drags[t] = fee_cost_t
        basis_drags[t] = basis_slip_t
        funding_pnls[t] = funding_pnl_t
        liquidation_losses[t] = liq_loss_t
        equity_curve[t] = nav

    return {
        "weights_hist": weights_hist,
        "net_returns": net_returns,
        "turnovers": turnovers,
        "fee_drags": fee_drags,
        "basis_drags": basis_drags,
        "funding_pnls": funding_pnls,
        "liquidation_losses": liquidation_losses,
        "equity_curve": equity_curve,
        "bankrupt": bankrupt,
        "final_nav": float(nav),
        "neg_exit_count": int(neg_exit_count),
        "open_entry_count": int(open_entry_count),
        "margin_rebalance_count": int(margin_rebalance_count),
        "liquidation_count": int(liquidation_count),
        "max_cum_rally_observed": float(max_cum_rally_observed),
    }


def _compute_portfolio_market_beta(
    net_returns: np.ndarray,
    ret_1: np.ndarray,
    listed_mask: np.ndarray,
) -> float:
    """计算策略净收益相对等权标的池收益的线性回归 Beta（验证 Delta-Neutral 净 Beta ≈ 0）。"""
    fin = np.isfinite(ret_1) & listed_mask
    counts = np.sum(fin, axis=1)
    safe_r = np.where(fin, ret_1, 0.0)
    ew_ret = np.where(counts > 0, np.sum(safe_r, axis=1) / np.maximum(counts, 1), 0.0)
    if net_returns.size < 5:
        return 0.0
    x = ew_ret[1:]
    y = net_returns[1:]
    var_x = float(np.var(x, ddof=1))
    if not math.isfinite(var_x) or var_x <= 1e-12:
        return 0.0
    cov_xy = float(np.cov(x, y, ddof=1)[0, 1])
    if not math.isfinite(cov_xy):
        return 0.0
    return float(cov_xy / var_x)


def run_delta_neutral_carry_backtest(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    interval: str = "4h",
    oos_ratio: float = 0.20,
    risk_free_apy_pct: float = 4.5,
    safety_margin_pct: float = 2.5,
    max_open_pairs: int = 6,
    roundtrip_cost_bps: float = 24.0,
    slippage_mult: float = 1.0,
    capital_multiplier: float = 1.5,
    funding_ma_bars: int = 24,
    neg_exit_streak: int = 2,
    run_pbo_audit: bool = True,
    run_stress_2x: bool = True,
    n_trials_audit: int = 14,
) -> dict[str, Any]:
    """执行 Delta-Neutral 加密期现资金费率收租组合回测与四重防过拟合审计。

    返回字典与 `run_institutional_portfolio_backtest` 高度同构，并明确标注
    `strategy_preset="delta_neutral_funding_carry"` 与 `strategy_family="DELTA_NEUTRAL_CARRY"`。
    """
    eff_interval = str(interval or "4h").strip().lower()
    aligned = _align_institutional_panel(panel)
    if not aligned.get("ok"):
        return {
            "ok": False,
            "error": str(aligned.get("error", "面板对齐失败")),
            "strategy_preset": STRATEGY_PRESET_NAME,
            "strategy_family": STRATEGY_FAMILY_NAME,
            "market": "crypto_broad",
            "db_market": "crypto",
            "interval": eff_interval,
            "execution_fee_mode": "vip0_carry_roundtrip",
        }

    ppy = float(_bars_per_year(eff_interval, market="crypto"))
    eff_oos_ratio = max(0.05, min(0.50, float(oos_ratio)))
    eff_rf = float(risk_free_apy_pct)
    eff_margin = max(0.0, float(safety_margin_pct))
    eff_max_pairs = max(1, int(max_open_pairs))
    eff_rt_bps = max(0.0, float(roundtrip_cost_bps))
    eff_slip = max(0.0, float(slippage_mult))
    eff_cap_mult = max(1.0, float(capital_multiplier))
    eff_ma_bars = max(1, int(funding_ma_bars))
    eff_neg_streak = max(1, int(neg_exit_streak))

    t_len = int(aligned["T"])
    n_syms = int(aligned["N"])
    oos_split_idx = max(1, min(t_len - 1, int(t_len * (1.0 - eff_oos_ratio))))
    oos_bars = t_len - oos_split_idx

    bar_sec = float(_bar_seconds(eff_interval))
    funding_iv_mat = _extract_funding_interval_matrix(panel, aligned["symbols"], aligned["ts"])
    fr_bar = aligned["funding_rate"] * (bar_sec / funding_iv_mat)

    # 1) 预计算主配置的因果净年化矩阵（按真实 slippage_mult 放大入场成本门槛）并执行主策略逐期账本
    main_net_apy = _compute_causal_net_apy_matrix(
        fr_bar,
        aligned["listed_mask"],
        ppy=ppy,
        funding_ma_bars=eff_ma_bars,
        roundtrip_cost_bps=eff_rt_bps,
        capital_multiplier=eff_cap_mult,
        slippage_mult=eff_slip,
    )
    main_ledger = _simulate_delta_neutral_carry_ledger(
        aligned,
        interval=eff_interval,
        ppy=ppy,
        risk_free_apy_pct=eff_rf,
        safety_margin_pct=eff_margin,
        max_open_pairs=eff_max_pairs,
        roundtrip_cost_bps=eff_rt_bps,
        slippage_mult=eff_slip,
        capital_multiplier=eff_cap_mult,
        funding_ma_bars=eff_ma_bars,
        neg_exit_streak=eff_neg_streak,
        net_apy_on_capital=main_net_apy,
        funding_interval_sec_mat=funding_iv_mat,
    )

    net_rets: np.ndarray = main_ledger["net_returns"]
    turnovers: np.ndarray = main_ledger["turnovers"]
    weights_hist: np.ndarray = main_ledger["weights_hist"]

    is_stats = _compute_segment_metrics(net_rets[:oos_split_idx], turnovers[:oos_split_idx], ppy)
    oos_stats = _compute_segment_metrics(net_rets[oos_split_idx:], turnovers[oos_split_idx:], ppy)
    full_stats = _compute_segment_metrics(net_rets, turnovers, ppy)

    # 2) 9 邻域 (safety_margin_pct × funding_ma_bars) 全组合 CSCV / PBO（含边界 Purge + Embargo）
    variant_grid = _build_carry_neighborhood_grid(eff_margin, eff_ma_bars)
    if run_pbo_audit:
        apy_cache_by_ma: dict[int, np.ndarray] = {eff_ma_bars: main_net_apy}
        variant_returns: list[np.ndarray] = []
        for m_v, w_v in variant_grid:
            if abs(m_v - eff_margin) <= 1e-9 and w_v == eff_ma_bars:
                variant_returns.append(net_rets)
                continue
            if w_v not in apy_cache_by_ma:
                apy_cache_by_ma[w_v] = _compute_causal_net_apy_matrix(
                    fr_bar,
                    aligned["listed_mask"],
                    ppy=ppy,
                    funding_ma_bars=w_v,
                    roundtrip_cost_bps=eff_rt_bps,
                    capital_multiplier=eff_cap_mult,
                    slippage_mult=eff_slip,
                )
            led_v = _simulate_delta_neutral_carry_ledger(
                aligned,
                interval=eff_interval,
                ppy=ppy,
                risk_free_apy_pct=eff_rf,
                safety_margin_pct=m_v,
                max_open_pairs=eff_max_pairs,
                roundtrip_cost_bps=eff_rt_bps,
                slippage_mult=eff_slip,
                capital_multiplier=eff_cap_mult,
                funding_ma_bars=w_v,
                neg_exit_streak=eff_neg_streak,
                net_apy_on_capital=apy_cache_by_ma[w_v],
                funding_interval_sec_mat=funding_iv_mat,
            )
            variant_returns.append(led_v["net_returns"])

        ret_matrix = np.column_stack(variant_returns)
        # Purge/Embargo 至少覆盖 max(funding_ma_bars, 24)（>= 4 天 4h bar），并随极短样本安全封顶防分块不足
        max_safe_pe = max(5, (t_len // 4 - 8) // 2)
        eff_pe = min(max_safe_pe, max(eff_ma_bars, 24))
        cscv_raw = compute_cscv_pbo_and_cpcv(
            ret_matrix,
            n_blocks=8,
            purge_bars=eff_pe,
            embargo_bars=eff_pe,
            periods_per_year=ppy,
        )
        cscv_pbo = {
            k: (
                float(v)
                if isinstance(v, np.floating)
                else (int(v) if isinstance(v, np.integer) else v)
            )
            for k, v in cscv_raw.items()
        }
        cscv_pbo["n_variants"] = len(variant_returns)
    else:
        cscv_pbo = {
            "ok": False,
            "skipped": True,
            "pbo": None,
            "pbo_pct": None,
            "verdict": "SKIPPED",
            "n_variants": 0,
        }

    # 3) Pure-OOS Deflated Sharpe Ratio（严格基于样本外逐期净收益与真实 n_trials_audit）
    eff_n_trials = max(1, int(n_trials_audit), len(variant_grid) if run_pbo_audit else 1)
    if oos_stats["n_obs"] >= 2:
        dsr_res = compute_deflated_sharpe_ratio(
            oos_stats["sharpe"],
            n_obs=int(oos_stats["n_obs"]),
            n_trials=eff_n_trials,
            skewness=oos_stats["skewness"],
            kurtosis=oos_stats["kurtosis"],
            periods_per_year=ppy,
            is_annualized=True,
        )
    else:
        dsr_res = {
            "dsr_prob": 0.0,
            "dsr_pct": 0.0,
            "z_score": 0.0,
            "observed_sharpe": 0.0,
            "n_trials": eff_n_trials,
            "n_obs": int(oos_stats["n_obs"]),
            "verdict": "INSUFFICIENT_OOS",
        }

    # 4) 2× 摩擦极限压力测试（slippage_mult = 2.0 * eff_slip，入场净年化门槛同步按 2x 滑点成本折算）
    if run_stress_2x:
        s2_slip = 2.0 * eff_slip
        s2_ledger = _simulate_delta_neutral_carry_ledger(
            aligned,
            interval=eff_interval,
            ppy=ppy,
            risk_free_apy_pct=eff_rf,
            safety_margin_pct=eff_margin,
            max_open_pairs=eff_max_pairs,
            roundtrip_cost_bps=eff_rt_bps,
            slippage_mult=s2_slip,
            capital_multiplier=eff_cap_mult,
            funding_ma_bars=eff_ma_bars,
            neg_exit_streak=eff_neg_streak,
            net_apy_on_capital=None,
            funding_interval_sec_mat=funding_iv_mat,
        )
        s2_net = s2_ledger["net_returns"]
        s2_tv = s2_ledger["turnovers"]
        s2_oos = _compute_segment_metrics(s2_net[oos_split_idx:], s2_tv[oos_split_idx:], ppy)
        s2_full = _compute_segment_metrics(s2_net, s2_tv, ppy)
        stress_2x: dict[str, Any] = {
            "slippage_mult": round(s2_slip, 4),
            "effective_fee_bps": round(eff_rt_bps * 0.5 * s2_slip, 4),
            "effective_roundtrip_cost_bps": round(eff_rt_bps * s2_slip, 4),
            "oos_net_return_pct": round(s2_oos["net_return_pct"], 2),
            "oos_sharpe": round(s2_oos["sharpe"], 3),
            "oos_max_dd_pct": round(s2_oos["max_dd_pct"], 2),
            "full_net_return_pct": round(s2_full["net_return_pct"], 2),
            "full_sharpe": round(s2_full["sharpe"], 3),
            "bankrupt": bool(s2_ledger["bankrupt"]),
            "passed": bool(
                (not bool(s2_ledger["bankrupt"]))
                and s2_oos["net_return_pct"] > 0.0
                and s2_oos["sharpe"] > 0.0
            ),
        }
    else:
        s2_slip = 2.0 * eff_slip
        stress_2x = {
            "skipped": True,
            "slippage_mult": round(s2_slip, 4),
            "effective_fee_bps": round(eff_rt_bps * 0.5 * s2_slip, 4),
            "effective_roundtrip_cost_bps": round(eff_rt_bps * s2_slip, 4),
            "oos_net_return_pct": None,
            "oos_sharpe": None,
            "oos_max_dd_pct": None,
            "full_net_return_pct": None,
            "full_sharpe": None,
            "bankrupt": False,
            "passed": None,
        }

    notional_series = np.sum(np.abs(weights_hist), axis=1)
    capital_util_series = notional_series * eff_cap_mult
    open_pairs_series = np.sum(weights_hist > 1e-12, axis=1)
    market_beta = _compute_portfolio_market_beta(
        net_rets,
        aligned["ret_1"],
        aligned["listed_mask"],
    )

    summary: dict[str, Any] = {
        "is_sharpe": round(is_stats["sharpe"], 3),
        "is_net_return_pct": round(is_stats["net_return_pct"], 2),
        "is_cagr_pct": round(is_stats["cagr_pct"], 2),
        "is_max_dd_pct": round(is_stats["max_dd_pct"], 2),
        "is_calmar": round(is_stats["calmar"], 3),
        "is_annual_turnover": round(is_stats["annual_turnover"], 2),
        "oos_sharpe": round(oos_stats["sharpe"], 3),
        "oos_net_return_pct": round(oos_stats["net_return_pct"], 2),
        "oos_cagr_pct": round(oos_stats["cagr_pct"], 2),
        "oos_max_dd_pct": round(oos_stats["max_dd_pct"], 2),
        "oos_calmar": round(oos_stats["calmar"], 3),
        "oos_annual_turnover": round(oos_stats["annual_turnover"], 2),
        "oos_skewness": round(oos_stats["skewness"], 3),
        "oos_kurtosis": round(oos_stats["kurtosis"], 3),
        "full_sharpe": round(full_stats["sharpe"], 3),
        "full_net_return_pct": round(full_stats["net_return_pct"], 2),
        "full_cagr_pct": round(full_stats["cagr_pct"], 2),
        "full_max_dd_pct": round(full_stats["max_dd_pct"], 2),
        "full_calmar": round(full_stats["calmar"], 3),
        "full_annual_turnover": round(full_stats["annual_turnover"], 2),
        "total_turnover": round(float(np.sum(turnovers)), 3),
        "total_fee_drag_pct": round(float(np.sum(main_ledger["fee_drags"])) * 100.0, 4),
        "total_basis_drag_pct": round(float(np.sum(main_ledger["basis_drags"])) * 100.0, 4),
        "total_funding_pnl_pct": round(float(np.sum(main_ledger["funding_pnls"])) * 100.0, 4),
        "total_liquidation_loss_pct": round(float(np.sum(main_ledger["liquidation_losses"])) * 100.0, 4),
        "margin_rebalance_count": int(main_ledger["margin_rebalance_count"]),
        "liquidation_count": int(main_ledger["liquidation_count"]),
        "high_risk_liquidation": bool(int(main_ledger["liquidation_count"]) > 0),
        "max_cum_rally_observed_pct": round(float(main_ledger["max_cum_rally_observed"]) * 100.0, 2),
        "avg_gross_exposure": round(float(np.mean(notional_series)), 6),
        "max_gross_exposure": round(float(np.max(notional_series)), 6),
        "avg_capital_utilization": round(float(np.mean(capital_util_series)), 6),
        "max_capital_utilization": round(float(np.max(capital_util_series)), 6),
        "avg_open_pairs": round(float(np.mean(open_pairs_series)), 3),
        "min_weight_actual": round(float(np.min(weights_hist)), 6),
        "max_weight_actual": round(float(np.max(weights_hist)), 6),
        "market_beta_vs_ew_crypto": round(float(market_beta), 4),
        "neg_funding_exit_count": int(main_ledger["neg_exit_count"]),
        "open_entry_count": int(main_ledger["open_entry_count"]),
        "bankrupt": bool(main_ledger["bankrupt"]),
    }

    net_returns_list = [float(x) for x in net_rets]
    timestamps_list = [int(x) for x in aligned["timestamps"]]

    return {
        "ok": True,
        "strategy_preset": STRATEGY_PRESET_NAME,
        "strategy_family": STRATEGY_FAMILY_NAME,
        "market": "crypto_broad",
        "db_market": "crypto",
        "interval": eff_interval,
        "periods_per_year": round(ppy, 2),
        "universe_size": n_syms,
        "symbols": list(aligned["symbols"]),
        "aligned_bars": t_len,
        "oos_split_idx": oos_split_idx,
        "oos_bars": oos_bars,
        "fee_bps_one_way": round(eff_rt_bps * 0.5, 4),
        "roundtrip_cost_bps": round(eff_rt_bps, 4),
        "execution_fee_mode": "vip0_carry_roundtrip",
        "slippage_mult": round(eff_slip, 4),
        "capital_multiplier": round(eff_cap_mult, 4),
        "max_open_pairs": eff_max_pairs,
        "funding_ma_bars": eff_ma_bars,
        "neg_exit_streak": eff_neg_streak,
        "risk_free_apy_pct": round(eff_rf, 4),
        "safety_margin_pct": round(eff_margin, 4),
        "bankrupt": bool(main_ledger["bankrupt"]),
        "summary": summary,
        "dsr": dsr_res,
        "cscv_pbo": cscv_pbo,
        "stress_2x": stress_2x,
        "net_returns": net_returns_list,
        "net_returns_series": list(net_returns_list),
        "timestamps_series": timestamps_list,
        "equity_curve": [float(x) for x in main_ledger["equity_curve"]],
        "target_weights_history": weights_hist,
    }
