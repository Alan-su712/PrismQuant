"""跳跃扩散 Ornstein-Uhlenbeck (OU) 资金费率期限结构与解析滞回最优停时控制器。

核心突破（超越静态阈值套利）：
传统加密套利脚本看到“当期资金费率 > 0.01%”便盲目开仓，常因费率快速均值回归而在第 2 个窗口转负，倒亏双边手续费。
本模块将单所资金费率或跨所费率差 `f_t`（单位：bps / 8h）建模为带复合泊松跳跃的 OU 随机过程：
    df_t = kappa * (theta - f_t) dt + sigma dW_t + J_t dN_t(lambda_J)
在线辨识回归速率 `kappa`、半衰期 `tau_{1/2}`、均衡均值 `theta` 与跳跃强度，闭式积分未来 `H` 个结算周期的
期望累积费率收益与方差，扣除双边进出场摩擦与基差波动惩罚后，解析给出无抖动的滞回最优停时边界 `[b_exit, b_entry]`。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Sequence

import numpy as np


@dataclass(frozen=True)
class FundingOptimalControlPlan:
    """跳跃扩散 OU 资金费率随机最优控制输出。"""

    symbol: str
    current_rate_bps: float            # 当前 8h 费率或跨所费率差（bps，1% = 100 bps，0.01% = 1.0 bps）
    long_run_mean_bps: float           # OU 长期均衡均值 theta (bps)
    reversion_kappa: float             # 每 8h 窗口的均值回归速率 kappa
    half_life_hours: float             # 费率偏离衰减半衰期（小时）
    diffusion_sigma_bps: float         # 扩散波动率 sigma (bps)
    jump_intensity: float              # 每窗口复合泊松跳跃概率 lambda_J
    optimal_horizon_windows: int       # 最优计划持有结算周期数 H* (每周期 8h)
    expected_cum_carry_bps: float      # H* 周期内闭式积分期望总费率收益 (bps)
    risk_adjusted_net_bps: float       # 扣除双边摩擦与方差惩罚后的风险调整净收益 (bps)
    entry_threshold_bps: float         # 最优停时开仓门槛 b_entry (bps)
    exit_threshold_bps: float          # 滞回保持/平仓门槛 b_exit (bps, 严格 < b_entry 防频繁磨损)
    control_action: str                # "ENTER_CARRY" | "HOLD_CARRY" | "EXIT_CARRY" | "WAIT_OUTSIDE"
    directional_crowding_bps: float    # 对方向性交易的费率拥挤度修正（极端拥挤且即将均值回归时提供反向挤压优势）

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class JumpDiffusionOUFundingController:
    """离散 OU-跳跃均值回归辨识与多期均值-方差持有期优化器（按 8h 结算桶去重采样）。"""

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        *,
        window_hours: float = 8.0,
        max_horizon_windows: int = 12,
        risk_aversion: float = 0.35,
    ) -> None:
        self.symbol = str(symbol).upper()
        self.window_hours = float(window_hours)
        self.max_horizon_windows = max(2, int(max_horizon_windows))
        self.risk_aversion = float(risk_aversion)
        self._history_bps: list[float] = []
        self._last_epoch_bucket: int | None = None

    def observe_rate_pct(
        self,
        rate_8h_pct: float,
        *,
        timestamp_s: float | None = None,
        force_new_window: bool = False,
    ) -> None:
        """输入百分比形式的 8h 费率（如 0.01 代表 0.01% = 1.0 bps）。

        自动对同一 8h 结算周期内的 30s 轮询重复读数做桶内原地更新，防止高频轮询同一静态费率
        污染离散 AR(1) 回归系数与 MAD 跳跃检测尺度。
        """
        val_bps = float(rate_8h_pct) * 100.0
        if not math.isfinite(val_bps):
            return
        if not force_new_window and timestamp_s is not None and math.isfinite(timestamp_s) and timestamp_s > 0:
            win_sec = max(60.0, self.window_hours * 3600.0)
            bucket = int(timestamp_s // win_sec)
            if self._last_epoch_bucket == bucket and self._history_bps:
                self._history_bps[-1] = val_bps
                return
            self._last_epoch_bucket = bucket
        elif not force_new_window and self._history_bps and abs(self._history_bps[-1] - val_bps) < 1e-9:
            # 未显式传结算时间戳且连续轮询读到完全一致的未结算费率时，原地保持最新样本防零差分污染
            self._history_bps[-1] = val_bps
            return

        self._history_bps.append(val_bps)
        if len(self._history_bps) > 240:
            self._history_bps = self._history_bps[-240:]

    def observe_series_pct(self, rates_8h_pct: Sequence[float]) -> None:
        for r in rates_8h_pct:
            self.observe_rate_pct(float(r), force_new_window=True)

    def _estimate_ou_jump_params(self) -> tuple[float, float, float, float, float]:
        """返回 (theta_bps, kappa_per_win, sigma_bps, lambda_jump, mean_jump_bps)。"""
        n = len(self._history_bps)
        if n < 5:
            theta = float(np.mean(self._history_bps)) if n > 0 else 1.0
            return theta, 0.28, 0.85, 0.04, 0.0

        arr = np.asarray(self._history_bps, dtype=np.float64)
        x = arr[:-1]
        y = arr[1:]
        dx = y - x

        # 1. MAD 稳健尺度分离复合泊松跳跃（> 2.8 倍稳健标准差视为跳跃事件）
        med_dx = float(np.median(dx))
        mad = float(np.median(np.abs(dx - med_dx)))
        robust_sd = max(0.15, 1.4826 * mad)
        jump_mask = np.abs(dx - med_dx) > (2.8 * robust_sd)

        jump_cnt = int(np.count_nonzero(jump_mask))
        lam_j = min(0.35, jump_cnt / max(1, len(dx)))
        mean_j = float(np.mean(dx[jump_mask])) if jump_cnt > 0 else 0.0

        # 2. 在剔除跳跃的连续扩散样本上做精确离散 OU AR(1) 回归: y = c + phi * x + eps
        clean_mask = ~jump_mask
        if int(np.count_nonzero(clean_mask)) >= 4:
            xc = x[clean_mask]
            yc = y[clean_mask]
        else:
            xc, yc = x, y

        x_mean = float(np.mean(xc))
        y_mean = float(np.mean(yc))
        var_x = float(np.sum((xc - x_mean) ** 2))
        if var_x > 1e-9:
            cov_xy = float(np.sum((xc - x_mean) * (yc - y_mean)))
            phi = cov_xy / var_x
        else:
            phi = 0.75

        # 钳制自回归系数至物理平稳区间 [0.10, 0.96]
        phi = max(0.10, min(0.96, phi))
        kappa = -math.log(phi)
        theta = (y_mean - phi * x_mean) / max(1e-6, 1.0 - phi)
        theta = max(-25.0, min(25.0, theta))

        resid = yc - (theta * (1.0 - phi) + phi * xc)
        var_eps = float(np.mean(resid ** 2)) if len(resid) > 0 else 0.5
        # 精确 OU 离散方差映射: Var(eps) = (sigma^2 / (2*kappa)) * (1 - exp(-2*kappa))
        denom = max(1e-6, 1.0 - math.exp(-2.0 * kappa))
        sigma = math.sqrt(max(0.04, var_eps * 2.0 * kappa / denom))
        return theta, kappa, sigma, lam_j, mean_j

    @staticmethod
    def closed_form_cum_carry(
        f0_bps: float,
        theta_bps: float,
        kappa: float,
        sigma_bps: float,
        lam_j: float,
        mean_j_bps: float,
        horizon_windows: int,
        basis_vol_bps: float = 3.5,
    ) -> tuple[float, float]:
        """闭式积分计算未来 H 个结算窗口的累积费率期望值与标准差（单位：bps）。"""
        h = float(max(1, horizon_windows))
        k = max(1e-4, float(kappa))
        decay_factor = (1.0 - math.exp(-k * h)) / k

        # 连续 OU 积分期望 + 跳跃漂移贡献（取绝对套利方向前的带符号累积值）
        exp_integral = theta_bps * h + (f0_bps - theta_bps) * decay_factor
        jump_drift = lam_j * mean_j_bps * max(0.0, (h * k - (1.0 - math.exp(-k * h))) / (k * k))
        expected_total = exp_integral + jump_drift

        # 连续 OU 积分方差闭式解
        ou_int_var = (sigma_bps ** 2 / (k ** 2)) * max(
            0.0,
            h - 2.0 * decay_factor + (1.0 - math.exp(-2.0 * k * h)) / (2.0 * k),
        )
        total_std = math.sqrt(ou_int_var + basis_vol_bps ** 2)
        return expected_total, total_std

    def solve_optimal_control(
        self,
        current_rate_8h_pct: float,
        *,
        roundtrip_cost_bps: float = 8.0,
        basis_vol_bps: float = 3.5,
        currently_in_position: bool = False,
    ) -> FundingOptimalControlPlan:
        """求解最优持有窗口 H*、滞回进入/退出阈值 `[b_exit, b_entry]` 及控制动作。"""
        f0_bps = float(current_rate_8h_pct) * 100.0
        self.observe_rate_pct(current_rate_8h_pct)
        theta, kappa, sigma, lam_j, mean_j = self._estimate_ou_jump_params()
        half_life_h = (math.log(2.0) / kappa) * self.window_hours

        # 套利可双向建仓（正费率做空永续吃多头费率，负费率做多永续吃空头费率），评估符号对齐后的净收益
        sign = 1.0 if f0_bps >= 0.0 else -1.0
        aligned_f0 = abs(f0_bps)
        aligned_theta = sign * theta
        aligned_mean_j = sign * mean_j

        best_h = 1
        best_net = -1e9
        best_gross = 0.0
        rt_cost = max(1.0, float(roundtrip_cost_bps))

        for h in range(1, self.max_horizon_windows + 1):
            gross_carry, std_carry = self.closed_form_cum_carry(
                aligned_f0,
                aligned_theta,
                kappa,
                sigma,
                lam_j,
                aligned_mean_j,
                h,
                basis_vol_bps=basis_vol_bps,
            )
            net_val = gross_carry - rt_cost - self.risk_aversion * std_carry
            if net_val > best_net:
                best_net = net_val
                best_h = h
                best_gross = gross_carry

        # 反解在最优窗口 best_h 下使风险调整净收益突破等待期权价值的解析开仓阈值 b_entry
        decay_h = (1.0 - math.exp(-kappa * best_h)) / kappa
        _, std_h = self.closed_form_cum_carry(
            aligned_f0, aligned_theta, kappa, sigma, lam_j, aligned_mean_j, best_h, basis_vol_bps=basis_vol_bps
        )
        # 等待期权溢价（波动率越大、回归越快，越需要更高的安全边际才值得付出双边手续费进场）
        waiting_option_bps = 0.45 * sigma * math.sqrt(kappa) + 0.8
        required_from_f0 = rt_cost + self.risk_aversion * std_h + waiting_option_bps - aligned_theta * (best_h - decay_h)
        b_entry = max(1.5, required_from_f0 / max(0.25, decay_h))

        # 已持仓时开仓成本已沉没，仅当未来 2 个窗口边际期望跌破单边平仓摩擦的一部分时才退出 -> 严格 b_exit < b_entry
        decay_2 = (1.0 - math.exp(-2.0 * kappa)) / kappa
        exit_req = (0.20 * rt_cost - aligned_theta * (2.0 - decay_2)) / max(0.25, decay_2)
        b_exit = max(-1.0, min(b_entry * 0.45, exit_req))

        if currently_in_position:
            action = "HOLD_CARRY" if aligned_f0 >= b_exit else "EXIT_CARRY"
        else:
            action = "ENTER_CARRY" if (aligned_f0 >= b_entry and best_net > 0.0) else "WAIT_OUTSIDE"

        # 对方向性交易的费率拥挤度修正：当费率极端偏离长期均值 theta 且回归速率 kappa 高时，拥挤盘面临均值回归反噬
        excess_bps = f0_bps - theta
        crowding_edge = 0.0
        if abs(excess_bps) >= 1.8:
            # 正费率过高 -> 多头极端拥挤 -> 给空头方向加正效用（故取负号代表利空价格）
            crowding_edge = -math.copysign(min(22.0, (abs(excess_bps) - 1.4) * 4.5 * math.sqrt(max(0.15, kappa))), excess_bps)

        return FundingOptimalControlPlan(
            symbol=self.symbol,
            current_rate_bps=round(f0_bps, 3),
            long_run_mean_bps=round(theta, 3),
            reversion_kappa=round(kappa, 4),
            half_life_hours=round(half_life_h, 2),
            diffusion_sigma_bps=round(sigma, 3),
            jump_intensity=round(lam_j, 4),
            optimal_horizon_windows=best_h,
            expected_cum_carry_bps=round(best_gross, 2),
            risk_adjusted_net_bps=round(best_net, 2),
            entry_threshold_bps=round(b_entry, 2),
            exit_threshold_bps=round(b_exit, 2),
            control_action=action,
            directional_crowding_bps=round(crowding_edge, 3),
        )
