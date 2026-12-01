"""贝叶斯强平级联势能场与反射性临界相变引擎（Bayesian Liquidation Cascade Potential Field）。

核心突破（加密衍生品原生非线性动力学）：
加密永续合约 70% 的极端行情并非基本面平滑定价，而是高倍杠杆密集区的链式强平踩踏（Liquidation Cascade）。
本引擎将：
1. 未平仓合约净增量 `Delta OI` + 主动成交流偏度 `CVD` + 资金费率偏度 -> 贝叶斯反演多空各杠杆档位建仓体积；
2. 交易所真实分级维持保证金率（Tiered MMR）-> 映射至对数价格网格上的多头强平燃料密度 `rho_long(p)` 与空头强平燃料密度 `rho_short(p)`；
3. 价格极值扫荡守恒律（Price-Sweep Annihilation）-> 实时引爆并清零已被触及的强平簇，累积近期爆仓释放能；
4. 反射性级联临界分支比 `R_cas = 射程内待爆仓强平市价单量 / 盘口深度可吸收容量`：
   - `R_cas >= 1.0`：进入超临界链式雪崩相变（Supercritical Cascade Squeeze），顺势追击凸性突破，严禁逆势接飞刀；
   - 近期爆仓释放剧烈且前方残余 `R_cas < 0.30`：进入燃料耗尽真空态（Cascade Exhaustion Vacuum），精准捕捉高赔率反转。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Sequence

import numpy as np

# 典型加密永续合约杠杆谱与对应基准先验权重 (5x, 10x, 20x, 35x, 50x, 75x)
LEVERAGE_TIERS: tuple[float, ...] = (5.0, 10.0, 20.0, 35.0, 50.0, 75.0)
BASE_LEVERAGE_PRIORS: tuple[float, ...] = (0.14, 0.24, 0.28, 0.16, 0.12, 0.06)


def tiered_maintenance_margin_rate(leverage: float, notional_tier_usd: float = 50_000.0) -> float:
    """交易所分级维持保证金率近似函数（兼容 Binance / Bybit / OKX USD-M 永续标准）。"""
    lev = max(1.0, float(leverage))
    if lev >= 65.0:
        base_mmr = 0.004
    elif lev >= 40.0:
        base_mmr = 0.005
    elif lev >= 20.0:
        base_mmr = 0.010
    elif lev >= 10.0:
        base_mmr = 0.015
    else:
        base_mmr = 0.025
    size_addon = min(0.02, math.log10(max(1.0, notional_tier_usd / 50_000.0)) * 0.004)
    return min(0.5 / lev, base_mmr + max(0.0, size_addon))


def isolated_liquidation_price(entry_price: float, leverage: float, *, is_long: bool) -> float:
    """计算逐仓永续精确强平触发价。"""
    p0 = float(entry_price)
    lev = max(1.05, float(leverage))
    mmr = tiered_maintenance_margin_rate(lev)
    if is_long:
        # 多头：保证金耗尽至维持保证金线时触发强平卖单
        return p0 * max(0.05, (1.0 - 1.0 / lev) / max(1e-6, 1.0 - mmr))
    # 空头：价格上涨侵蚀保证金至维持保证金线时触发强平买单
    return p0 * ((1.0 + 1.0 / lev) / (1.0 + mmr))


@dataclass(frozen=True)
class CascadePhaseDiagnostics:
    """强平级联拓扑场实时相变诊断快照。"""

    symbol: str
    mark_price: float
    phase_regime: str                  # "SUPERCRITICAL_UP" | "SUPERCRITICAL_DOWN" | "EXHAUSTION_LONG_REV" | "EXHAUSTION_SHORT_REV" | "SUBCRITICAL_NEUTRAL"
    criticality_up: float              # R_cas_up (上方空头强平射程燃料 / 卖盘深度吸收力)
    criticality_down: float            # R_cas_down (下方多头强平射程燃料 / 买盘深度吸收力)
    dominant_criticality: float        # max(R_cas_up, R_cas_down)
    fuel_up_horizon_usd: float         # 上方邻域待引爆空头强平额
    fuel_down_horizon_usd: float       # 下方邻域待引爆多头强平额
    nearest_short_cluster_px: float    # 上方最大空头强平密集峰价格
    nearest_long_cluster_px: float     # 下方最大多头强平密集峰价格
    exhaustion_long_score: float       # [0, 1] 多头爆仓出清真空度（越高越利好抄底反抽）
    exhaustion_short_score: float      # [0, 1] 空头逼空出清真空度（越高越利好摸顶回落）
    net_cascade_edge_bps: float        # 级联势能场给出的方向性预期净优势 (>0 看涨, <0 看跌)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class LiquidationCascadeField:
    """对数价格网格上的在线贝叶斯杠杆仓位谱与强平级联相变场。"""

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        *,
        grid_size: int = 161,
        log_span: float = 0.20,  # 覆盖约 [-18.1%, +22.1%] 价格区间，步长 ~25 bps
        exhaustion_decay: float = 0.78,
    ) -> None:
        self.symbol = str(symbol).upper()
        self.grid_size = int(grid_size) | 1  # 确保奇数含中心点
        self.log_span = float(log_span)
        self.exhaustion_decay = float(exhaustion_decay)

        self._anchor_px: float = 0.0
        self._grid_offsets = np.linspace(-self.log_span, self.log_span, self.grid_size, dtype=np.float64)
        self._dlog = float(self._grid_offsets[1] - self._grid_offsets[0])
        # 每个网格桶存储的待强平美元燃料：多头强平簇位于现价下方，空头强平簇位于现价上方
        self._rho_long_usd = np.zeros(self.grid_size, dtype=np.float64)
        self._rho_short_usd = np.zeros(self.grid_size, dtype=np.float64)

        self._prev_oi_usd: float | None = None
        self._prev_mark_px: float = 0.0
        self._recent_long_liq_usd: float = 0.0
        self._recent_short_liq_usd: float = 0.0
        self._ewma_liq_scale_usd: float = 100_000.0

    @property
    def price_grid(self) -> np.ndarray:
        if self._anchor_px <= 0.0:
            return np.zeros(self.grid_size, dtype=np.float64)
        return self._anchor_px * np.exp(self._grid_offsets)

    def _recenter_grid_if_needed(self, current_px: float) -> None:
        if current_px <= 0.0:
            return
        if self._anchor_px <= 0.0:
            self._anchor_px = current_px
            return
        drift = abs(math.log(current_px / self._anchor_px))
        if drift < self.log_span * 0.35:
            return
        # 价格大幅位移超过网格 35% 时，利用对数坐标线性插值无损平移势能密度并保持总燃料守恒
        old_log_prices = math.log(self._anchor_px) + self._grid_offsets
        new_log_prices = math.log(current_px) + self._grid_offsets

        total_l_before = float(np.sum(self._rho_long_usd))
        total_s_before = float(np.sum(self._rho_short_usd))
        new_l = np.interp(new_log_prices, old_log_prices, self._rho_long_usd, left=0.0, right=0.0)
        new_s = np.interp(new_log_prices, old_log_prices, self._rho_short_usd, left=0.0, right=0.0)

        sum_l = float(np.sum(new_l))
        sum_s = float(np.sum(new_s))
        if sum_l > 1e-9 and total_l_before > 0:
            new_l *= min(1.0, total_l_before / sum_l)
        if sum_s > 1e-9 and total_s_before > 0:
            new_s *= min(1.0, total_s_before / sum_s)

        self._rho_long_usd = new_l
        self._rho_short_usd = new_s
        self._anchor_px = current_px

    def _posterior_leverage_weights(self, funding_8h_pct: float, realized_vol_pct: float, *, is_long: bool) -> np.ndarray:
        """贝叶斯更新多/空建仓者的杠杆档位后验概率分布。

        当资金费率极端正偏或短期波动率极低（挤压期）时，投机盘倾向于加高杠杆（20x-75x 权重上升）。
        """
        w = np.array(BASE_LEVERAGE_PRIORS, dtype=np.float64)
        levs = np.array(LEVERAGE_TIERS, dtype=np.float64)
        speculative_tilt = 0.0
        if is_long and funding_8h_pct > 0.01:
            speculative_tilt += min(1.2, (funding_8h_pct - 0.01) * 18.0)
        elif (not is_long) and funding_8h_pct < -0.005:
            speculative_tilt += min(1.2, (-0.005 - funding_8h_pct) * 18.0)
        if realized_vol_pct < 0.8:
            speculative_tilt += 0.35

        log_tilt = speculative_tilt * (np.log(levs / 15.0) * 0.45)
        w = w * np.exp(np.clip(log_tilt, -1.5, 1.5))
        return w / float(np.sum(w))

    def _deposit_gaussian_cluster(self, density_arr: np.ndarray, target_px: float, amount_usd: float) -> None:
        if amount_usd <= 0.0 or target_px <= 0.0 or self._anchor_px <= 0.0:
            return
        rel_log = math.log(target_px / self._anchor_px)
        if abs(rel_log) >= self.log_span:
            return
        # 高斯核带宽约 1.8 个网格步长，模拟同批建仓者在相邻价位的分布平滑度
        sigma = self._dlog * 1.8
        kernel = np.exp(-0.5 * ((self._grid_offsets - rel_log) / sigma) ** 2)
        ksum = float(np.sum(kernel))
        if ksum > 1e-12:
            density_arr += amount_usd * (kernel / ksum)

    def seed_equilibrium_open_interest(
        self,
        *,
        mark_price: float,
        open_interest_usd: float,
        funding_8h_pct: float = 0.01,
        atr_pct: float = 1.2,
    ) -> None:
        """冷启动初始化：将存量未平仓合约按历史成交均衡分布投射至强平势能网格。"""
        if mark_price <= 0.0 or open_interest_usd <= 0.0:
            return
        self._recenter_grid_if_needed(mark_price)
        self._rho_long_usd.fill(0.0)
        self._rho_short_usd.fill(0.0)

        # 只有高杠杆投机盘部分（约占总 OI 的 32%）处于近场可引爆强平带内
        active_oi = float(open_interest_usd) * 0.32
        long_bias = 0.5 + max(-0.22, min(0.22, funding_8h_pct * 4.5))
        long_pool = active_oi * long_bias
        short_pool = active_oi * (1.0 - long_bias)

        w_long = self._posterior_leverage_weights(funding_8h_pct, atr_pct, is_long=True)
        w_short = self._posterior_leverage_weights(funding_8h_pct, atr_pct, is_long=False)

        # 模拟围绕当前价上下小幅历史建仓带 [-0.8*ATR, +0.8*ATR]
        entry_shifts = (-0.006, 0.0, 0.006)
        for shift in entry_shifts:
            p_entry = mark_price * (1.0 + shift)
            for lev, wl, ws in zip(LEVERAGE_TIERS, w_long, w_short):
                p_liq_l = isolated_liquidation_price(p_entry, lev, is_long=True)
                p_liq_s = isolated_liquidation_price(p_entry, lev, is_long=False)
                if p_liq_l < mark_price * 0.998:
                    self._deposit_gaussian_cluster(self._rho_long_usd, p_liq_l, (long_pool / 3.0) * float(wl))
                if p_liq_s > mark_price * 1.002:
                    self._deposit_gaussian_cluster(self._rho_short_usd, p_liq_s, (short_pool / 3.0) * float(ws))

        self._prev_oi_usd = float(open_interest_usd)
        self._prev_mark_px = float(mark_price)
        self._ewma_liq_scale_usd = max(25_000.0, active_oi * 0.06)

    def step_bar_or_tick(
        self,
        *,
        mark_price: float,
        high_price: float | None = None,
        low_price: float | None = None,
        open_interest_usd: float,
        taker_cvd_ratio: float = 1.0,
        funding_8h_pct: float = 0.01,
        atr_pct: float = 1.2,
        explicit_long_liq_usd: float = 0.0,
        explicit_short_liq_usd: float = 0.0,
    ) -> None:
        """执行一步物理势能场演化：价格扫荡强平湮灭 -> 存量平仓衰减 -> 新增杠杆建仓投射。"""
        if mark_price <= 0.0:
            return
        if self._prev_oi_usd is None:
            self.seed_equilibrium_open_interest(
                mark_price=mark_price,
                open_interest_usd=max(100_000.0, open_interest_usd),
                funding_8h_pct=funding_8h_pct,
                atr_pct=atr_pct,
            )
            return

        self._recenter_grid_if_needed(mark_price)
        hi = max(mark_price, float(high_price or mark_price))
        lo = min(mark_price, float(low_price or mark_price))
        grid_px = self.price_grid

        # 1. 衰减历史爆仓能量记忆，并执行价格极值扫荡湮灭（Price-Sweep Annihilation）
        self._recent_long_liq_usd *= self.exhaustion_decay
        self._recent_short_liq_usd *= self.exhaustion_decay

        # 价格下探至 lo：所有强平触发价 >= lo 的多头仓位已被打爆清零！
        swept_long_mask = grid_px >= lo
        swept_long_fuel = float(np.sum(self._rho_long_usd[swept_long_mask]))
        self._rho_long_usd[swept_long_mask] = 0.0

        # 价格上冲至 hi：所有强平触发价 <= hi 的空头仓位已被逼空打爆清零！
        swept_short_mask = grid_px <= hi
        swept_short_fuel = float(np.sum(self._rho_short_usd[swept_short_mask]))
        self._rho_short_usd[swept_short_mask] = 0.0

        realized_long_liq = swept_long_fuel + max(0.0, float(explicit_long_liq_usd))
        realized_short_liq = swept_short_fuel + max(0.0, float(explicit_short_liq_usd))
        self._recent_long_liq_usd += realized_long_liq
        self._recent_short_liq_usd += realized_short_liq

        # 2. 根据未平仓量变化 Delta OI 注入新燃料或衰减主动平仓
        delta_oi = float(open_interest_usd) - float(self._prev_oi_usd)
        if delta_oi > 0.0:
            # 贝叶斯多空开仓归因：主动买盘越强、费率越正，新开仓中激进多头占比越高
            cvd_tilt = math.tanh((float(taker_cvd_ratio) - 1.0) * 2.2)
            fund_tilt = math.tanh(float(funding_8h_pct) * 12.0)
            p_long = 0.5 + 0.28 * cvd_tilt + 0.12 * fund_tilt
            p_long = max(0.12, min(0.88, p_long))

            # 仅高倍杠杆子集进入近场强平网格
            near_share = 0.55
            add_long = delta_oi * near_share * p_long
            add_short = delta_oi * near_share * (1.0 - p_long)

            w_long = self._posterior_leverage_weights(funding_8h_pct, atr_pct, is_long=True)
            w_short = self._posterior_leverage_weights(funding_8h_pct, atr_pct, is_long=False)
            for lev, wl, ws in zip(LEVERAGE_TIERS, w_long, w_short):
                p_liq_l = isolated_liquidation_price(mark_price, lev, is_long=True)
                p_liq_s = isolated_liquidation_price(mark_price, lev, is_long=False)
                if p_liq_l < lo:
                    self._deposit_gaussian_cluster(self._rho_long_usd, p_liq_l, add_long * float(wl))
                if p_liq_s > hi:
                    self._deposit_gaussian_cluster(self._rho_short_usd, p_liq_s, add_short * float(ws))
        elif delta_oi < 0.0 and self._prev_oi_usd > 1e-6:
            # 扣除已被强平湮灭的量后，剩余 OI 缩减按自主平仓比例均匀衰减
            unexplained_drop = max(0.0, (-delta_oi) - (swept_long_fuel + swept_short_fuel))
            retention = max(0.55, 1.0 - unexplained_drop / max(1.0, float(self._prev_oi_usd)))
            self._rho_long_usd *= retention
            self._rho_short_usd *= retention

        total_remaining = float(np.sum(self._rho_long_usd) + np.sum(self._rho_short_usd))
        if total_remaining > 0.0:
            self._ewma_liq_scale_usd = 0.92 * self._ewma_liq_scale_usd + 0.08 * max(10_000.0, total_remaining * 0.18)
        self._prev_oi_usd = float(open_interest_usd)
        self._prev_mark_px = float(mark_price)

    def diagnose(
        self,
        *,
        mark_price: float,
        lob_bid_depth_usd: float = 150_000.0,
        lob_ask_depth_usd: float = 150_000.0,
        horizon_pct: float = 2.2,
        price_momentum_bps: float = 0.0,
    ) -> CascadePhaseDiagnostics:
        """计算当前价格上下的强平级联临界分支比 `R_cas`、最近强平峰及相变状态。"""
        mp = float(mark_price) if mark_price > 0 else self._prev_mark_px
        if mp <= 0.0 or self._anchor_px <= 0.0:
            return CascadePhaseDiagnostics(
                symbol=self.symbol,
                mark_price=max(0.0, mp),
                phase_regime="SUBCRITICAL_NEUTRAL",
                criticality_up=0.0,
                criticality_down=0.0,
                dominant_criticality=0.0,
                fuel_up_horizon_usd=0.0,
                fuel_down_horizon_usd=0.0,
                nearest_short_cluster_px=0.0,
                nearest_long_cluster_px=0.0,
                exhaustion_long_score=0.0,
                exhaustion_short_score=0.0,
                net_cascade_edge_bps=0.0,
            )

        grid_px = self.price_grid
        hz = max(0.005, float(horizon_pct) / 100.0)
        up_mask = (grid_px > mp) & (grid_px <= mp * (1.0 + hz))
        dn_mask = (grid_px < mp) & (grid_px >= mp * (1.0 - hz))

        # 距离现价越近的强平簇越容易被率先点燃（指数距离核加权有效点火燃料）
        dist_up = np.maximum(0.0, (grid_px - mp) / mp)
        dist_dn = np.maximum(0.0, (mp - grid_px) / mp)
        prox_up = np.exp(-dist_up / max(0.004, hz * 0.55))
        prox_dn = np.exp(-dist_dn / max(0.004, hz * 0.55))

        fuel_up_raw = float(np.sum(self._rho_short_usd[up_mask]))
        fuel_dn_raw = float(np.sum(self._rho_long_usd[dn_mask]))
        eff_fuel_up = float(np.sum(self._rho_short_usd * prox_up * (grid_px > mp)))
        eff_fuel_dn = float(np.sum(self._rho_long_usd * prox_dn * (grid_px < mp)))

        # 盘口在射程内的累积承接深度：顶层深度约覆盖 ~10bps，考虑级联撤单折损后每 ~18bps 等效一倍顶层承接力
        hz_bps = hz * 10_000.0
        depth_integral_mult = max(1.0, hz_bps / 18.0)
        cap_ask = max(10_000.0, float(lob_ask_depth_usd) * depth_integral_mult)
        cap_bid = max(10_000.0, float(lob_bid_depth_usd) * depth_integral_mult)

        r_up = eff_fuel_up / cap_ask
        r_dn = eff_fuel_dn / cap_bid

        # 定位上下最强清算簇中心价
        short_above = np.where(grid_px > mp, self._rho_short_usd, 0.0)
        long_below = np.where(grid_px < mp, self._rho_long_usd, 0.0)
        short_peak_px = float(grid_px[int(np.argmax(short_above))]) if np.max(short_above) > 1.0 else round(mp * 1.02, 6)
        long_peak_px = float(grid_px[int(np.argmax(long_below))]) if np.max(long_below) > 1.0 else round(mp * 0.98, 6)

        scale = max(15_000.0, self._ewma_liq_scale_usd)
        exh_long = 1.0 - math.exp(-self._recent_long_liq_usd / scale)
        exh_short = 1.0 - math.exp(-self._recent_short_liq_usd / scale)

        # 相变判别：超临界挤压 vs 燃料耗尽真空反转 vs 亚临界中性
        regime = "SUBCRITICAL_NEUTRAL"
        edge_bps = 0.0

        if r_up >= 0.90 and r_up >= r_dn * 1.12 and price_momentum_bps >= 2.5:
            regime = "SUPERCRITICAL_UP"
            edge_bps = min(45.0, 14.0 * r_up + price_momentum_bps * 0.25)
        elif r_dn >= 0.90 and r_dn >= r_up * 1.12 and price_momentum_bps <= -2.5:
            regime = "SUPERCRITICAL_DOWN"
            edge_bps = -min(45.0, 14.0 * r_dn + abs(price_momentum_bps) * 0.25)
        elif exh_long >= 0.58 and r_dn < 0.42:
            # 多头已被大规模强平出清，且下方残余多头燃料极少 -> 卖压真空，高胜率看涨反抽
            regime = "EXHAUSTION_LONG_REV"
            edge_bps = min(38.0, 26.0 * exh_long * (1.0 - r_dn))
        elif exh_short >= 0.58 and r_up < 0.42:
            # 空头已被大规模逼空出清，且上方残余空头燃料极少 -> 买压真空，高胜率看跌回落
            regime = "EXHAUSTION_SHORT_REV"
            edge_bps = -min(38.0, 26.0 * exh_short * (1.0 - r_up))
        else:
            # 亚临界平衡态：强平簇远未达到链式引爆阈值，不输出伪方向噪声，防止震荡市过度交易
            diff_r = r_up - r_dn
            edge_bps = max(-3.0, min(3.0, 1.5 * diff_r)) if abs(diff_r) >= 0.45 else 0.0

        return CascadePhaseDiagnostics(
            symbol=self.symbol,
            mark_price=round(mp, 6),
            phase_regime=regime,
            criticality_up=round(r_up, 4),
            criticality_down=round(r_dn, 4),
            dominant_criticality=round(max(r_up, r_dn), 4),
            fuel_up_horizon_usd=round(fuel_up_raw, 2),
            fuel_down_horizon_usd=round(fuel_dn_raw, 2),
            nearest_short_cluster_px=round(short_peak_px, 6),
            nearest_long_cluster_px=round(long_peak_px, 6),
            exhaustion_long_score=round(exh_long, 4),
            exhaustion_short_score=round(exh_short, 4),
            net_cascade_edge_bps=round(edge_bps, 3),
        )
