"""跨交易所互激 Hawkes 强度张量、有向信息传递熵与影子公允价引擎。

核心突破（超越单交易所孤岛策略）：
加密永续合约流动性分布在 Binance / Bybit / OKX 等异构撮合引擎中，价格发现呈毫秒至秒级异步因果传导。
本引擎在线 O(1) 递推维护：
1. 3x3 多变量正/负互激 Hawkes 强度矩阵 `Lambda^{+/-}_{u -> v}(t)`；
2. 离散化微观跳跃状态的在线有向传递熵 `TE(u -> v) = I(Y_t^(v); X_{t-1}^(u) | Y_{t-1}^(v))`；
3. 主特征向量信息份额（Price Discovery Information Share `w_u(t)`）与跨所影子公允价 `P*_shadow(t)`；
4. 跨所滞后错价 Alpha（Dislocation bps）与反狙击毒性撤单护盾（Adverse-Selection Cancel Shield）。
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass
from typing import Any, Dict, Sequence

import numpy as np

DEFAULT_CRYPTO_VENUES: tuple[str, ...] = ("binance", "bybit", "okx")


@dataclass(frozen=True)
class VenueQuoteSample:
    """单交易所瞬时盘口与成交流观测样本。"""

    venue: str
    timestamp_ms: float
    bid: float
    ask: float
    bid_size_usd: float = 50_000.0
    ask_size_usd: float = 50_000.0
    signed_trade_usd: float = 0.0  # >0 主动买单吃单额，<0 主动卖单吃单额

    @property
    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return 0.5 * (self.bid + self.ask)
        return max(self.bid, self.ask, 0.0)

    @property
    def micro_price(self) -> float:
        """深度加权 Stoikov 微价格（盘口买盘越厚，公允微价格越向卖一靠拢）。"""
        if self.bid <= 0 or self.ask <= 0:
            return self.mid
        tot = self.bid_size_usd + self.ask_size_usd
        if tot <= 1e-9:
            return 0.5 * (self.bid + self.ask)
        return (self.bid * self.ask_size_usd + self.ask * self.bid_size_usd) / tot

    @property
    def spread_bps(self) -> float:
        m = self.mid
        if m <= 0 or self.ask < self.bid:
            return 0.0
        return (self.ask - self.bid) / m * 10_000.0


@dataclass(frozen=True)
class CrossVenuePricingSnapshot:
    """跨所因果定价与反毒性护盾决策输出。"""

    symbol: str
    target_venue: str
    leader_venue: str
    shadow_fair_price: float
    target_micro_price: float
    dislocation_bps: float           # (shadow_fair - target_micro) / target_micro * 1e4
    net_executable_edge_bps: float   # 扣除半点差与预期逆向选择后的可执行净优势
    expected_half_life_ms: float     # 跨所错价收敛半衰期估计
    cross_buy_intensity: float       # 跨所向目标所传导的多头互激强度
    cross_sell_intensity: float      # 跨所向目标所传导的空头互激强度
    toxicity_score: float            # [0, 1] 跨所逆向选择毒性指数
    cancel_resting_bid: bool         # 护盾：是否应紧急撤销/下移目标所挂买单
    cancel_resting_ask: bool         # 护盾：是否应紧急撤销/上移目标所挂卖单
    recommended_bid_offset_bps: float
    recommended_ask_offset_bps: float
    information_shares: Dict[str, float]
    transfer_entropy_matrix: Dict[str, Dict[str, float]]

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class CrossVenueHawkesEngine:
    """跨所指数冲击记忆核与在线 3-状态传递熵微结构领先-滞后滤波器（含亚临界谱半径约束）。"""

    def __init__(
        self,
        symbol: str = "BTCUSDT",
        venues: Sequence[str] = DEFAULT_CRYPTO_VENUES,
        *,
        decay_half_life_ms: float = 350.0,
        base_intensity: float = 0.20,
        jump_threshold_bps: float = 1.2,
        te_forgetting: float = 0.992,
    ) -> None:
        self.symbol = str(symbol).upper()
        self.venues: tuple[str, ...] = tuple(str(v).lower() for v in venues)
        self.n_venues = len(self.venues)
        if self.n_venues < 2:
            raise ValueError("跨所引擎至少需要 2 个交易所节点")
        self._venue_idx: Dict[str, int] = {v: i for i, v in enumerate(self.venues)}

        # 指数衰减率 beta (1/ms)：exp(-beta * half_life) = 0.5
        hl = max(25.0, float(decay_half_life_ms))
        self.beta_per_ms: float = math.log(2.0) / hl
        self.base_intensity: float = float(base_intensity)
        self.jump_threshold_bps: float = float(jump_threshold_bps)
        self.te_forgetting: float = float(te_forgetting)

        # 互激耦合矩阵 alpha[u, v]：u 的冲击对 v 的激发系数（总入度严格受亚临界平稳上限 <= 0.88 约束）
        off_init = min(0.22, 0.44 / max(1, self.n_venues - 1))
        self.alpha_matrix = np.full((self.n_venues, self.n_venues), off_init, dtype=np.float64)
        np.fill_diagonal(self.alpha_matrix, 0.28)

        # 源节点单边指数衰减记忆核 mem_pos[u], mem_neg[u]
        self._mem_pos = np.zeros(self.n_venues, dtype=np.float64)
        self._mem_neg = np.zeros(self.n_venues, dtype=np.float64)
        self._last_ts_ms: float | None = None

        # 各所最新盘口快照与上一拍微价格
        self._latest_quotes: Dict[int, VenueQuoteSample] = {}
        self._prev_micro: np.ndarray = np.zeros(self.n_venues, dtype=np.float64)
        self._ewma_depth_usd: np.ndarray = np.full(self.n_venues, 100_000.0, dtype=np.float64)

        # 在线有向传递熵 3-状态 {-1->0, 0->1, +1->2} 条件频数张量：
        # counts[u, v, y_curr_v, y_prev_v, x_prev_u]，初始化极小 Dirichlet 先验 0.05 防除零
        self._prev_state = np.ones(self.n_venues, dtype=np.int32)  # 1 代表中性态 0
        self._cur_step_state = np.ones(self.n_venues, dtype=np.int32)
        self._te_counts = np.full((self.n_venues, self.n_venues, 3, 3, 3), 0.05, dtype=np.float64)
        self._last_te_bucket_ms: float | None = None

    def _decay_to(self, ts_ms: float) -> None:
        if self._last_ts_ms is None:
            self._last_ts_ms = ts_ms
            return
        dt = max(0.0, ts_ms - self._last_ts_ms)
        if dt > 0.0:
            factor = math.exp(-self.beta_per_ms * min(dt, 60_000.0))
            self._mem_pos *= factor
            self._mem_neg *= factor
            self._last_ts_ms = ts_ms

    def _advance_te_bucket(self, ts_ms: float) -> None:
        """每推进一个因果微时间桶（>= 50ms），根据上一桶跨所状态转移在线更新传递熵频数张量。"""
        if self._last_te_bucket_ms is None:
            self._last_te_bucket_ms = ts_ms
            return
        if ts_ms - self._last_te_bucket_ms < 50.0:
            return
        self._te_counts *= self.te_forgetting
        for u in range(self.n_venues):
            x_prev = int(self._prev_state[u])
            for v in range(self.n_venues):
                if u == v:
                    continue
                y_prev = int(self._prev_state[v])
                y_curr = int(self._cur_step_state[v])
                self._te_counts[u, v, y_curr, y_prev, x_prev] += 1.0
        self._prev_state[:] = self._cur_step_state
        self._cur_step_state.fill(1)
        self._last_te_bucket_ms = ts_ms

    def ingest_quote(self, sample: VenueQuoteSample) -> None:
        """摄入单所最新盘口/成交流样本，O(1) 更新 Hawkes 互激记忆核与传递熵转移张量。"""
        v_key = str(sample.venue).lower()
        if v_key not in self._venue_idx:
            return
        idx = self._venue_idx[v_key]
        ts = float(sample.timestamp_ms)
        self._decay_to(ts)
        self._advance_te_bucket(ts)

        mp = sample.micro_price
        if mp <= 0.0:
            return

        prev_mp = float(self._prev_micro[idx])
        ret_bps = ((mp - prev_mp) / prev_mp * 10_000.0) if prev_mp > 0.0 else 0.0
        self._prev_micro[idx] = mp
        self._latest_quotes[idx] = sample

        tot_depth = max(1_000.0, sample.bid_size_usd + sample.ask_size_usd)
        self._ewma_depth_usd[idx] = 0.90 * self._ewma_depth_usd[idx] + 0.10 * tot_depth

        # 归一化微观冲击强度：融合微价格突变与主动吃单流冲击
        flow_ratio = sample.signed_trade_usd / max(10_000.0, self._ewma_depth_usd[idx] * 0.5)
        signed_impulse = (ret_bps / max(0.4, self.jump_threshold_bps)) + 1.35 * flow_ratio

        if signed_impulse >= 0.65:
            mag = min(6.0, signed_impulse)
            # 若其他所 u 此前已有正记忆核激活，在线自适应微调跨所传导耦合，同时强制列和 <= 0.88 维持平稳亚临界性
            for u in range(self.n_venues):
                if u != idx and self._mem_pos[u] > 0.35:
                    boost = min(0.025, 0.006 * self._mem_pos[u] * mag)
                    self.alpha_matrix[u, idx] = min(0.65, self.alpha_matrix[u, idx] * 0.995 + boost)
            col_sum = float(np.sum(self.alpha_matrix[:, idx]))
            if col_sum > 0.88:
                self.alpha_matrix[:, idx] *= 0.88 / col_sum
            self._mem_pos[idx] += mag
            self._cur_step_state[idx] = 2  # +1 状态
        elif signed_impulse <= -0.65:
            mag = min(6.0, -signed_impulse)
            for u in range(self.n_venues):
                if u != idx and self._mem_neg[u] > 0.35:
                    boost = min(0.025, 0.006 * self._mem_neg[u] * mag)
                    self.alpha_matrix[u, idx] = min(0.65, self.alpha_matrix[u, idx] * 0.995 + boost)
            col_sum = float(np.sum(self.alpha_matrix[:, idx]))
            if col_sum > 0.88:
                self.alpha_matrix[:, idx] *= 0.88 / col_sum
            self._mem_neg[idx] += mag
            self._cur_step_state[idx] = 0  # -1 状态

    def ingest_multi_venue_batch(self, samples: Sequence[VenueQuoteSample]) -> None:
        for s in sorted(samples, key=lambda x: x.timestamp_ms):
            self.ingest_quote(s)

    def compute_transfer_entropy_matrix(self) -> np.ndarray:
        """计算 N x N 有向传递熵矩阵 TE[u, v] >= 0（单位：nats）。

        TE(u -> v) = sum_{y_t, y_{t-1}, x_{t-1}} p(y_t, y_{t-1}, x_{t-1})
                     * log( p(y_t | y_{t-1}, x_{t-1}) / p(y_t | y_{t-1}) )
        """
        te = np.zeros((self.n_venues, self.n_venues), dtype=np.float64)
        for u in range(self.n_venues):
            for v in range(self.n_venues):
                if u == v:
                    continue
                joint = self._te_counts[u, v]  # shape (3, 3, 3): (y_curr, y_prev, x_prev)
                total = float(np.sum(joint))
                if total <= 0.0:
                    continue
                p_joint = joint / total
                # p(y_prev, x_prev) -> shape (1, 3, 3)
                p_yp_xp = np.sum(p_joint, axis=0, keepdims=True)
                # p(y_curr, y_prev) -> shape (3, 3, 1)
                p_yc_yp = np.sum(p_joint, axis=2, keepdims=True)
                # p(y_prev) -> shape (1, 3, 1)
                p_yp = np.sum(p_yc_yp, axis=0, keepdims=True)

                cond_full = np.divide(p_joint, np.maximum(p_yp_xp, 1e-12))
                cond_marg = np.divide(p_yc_yp, np.maximum(p_yp, 1e-12))
                ratio = np.divide(np.maximum(cond_full, 1e-12), np.maximum(cond_marg, 1e-12))
                val = float(np.sum(p_joint * np.log(ratio)))
                te[u, v] = max(0.0, val)
        return te

    def compute_information_shares(self, te_mat: np.ndarray | None = None) -> np.ndarray:
        """融合净传递熵流出度、跨所互激影响力与盘口有效深度，计算归一化价格发现信息份额 w_u。"""
        te = te_mat if te_mat is not None else self.compute_transfer_entropy_matrix()
        # 每个节点对外总信息传导力 = sum_v TE(u -> v) + 跨所互激权重外向和
        te_out = np.sum(te, axis=1)
        te_in = np.sum(te, axis=0)
        net_te_adv = np.maximum(0.0, te_out - 0.5 * te_in)

        alpha_off = self.alpha_matrix.copy()
        np.fill_diagonal(alpha_off, 0.0)
        hawkes_influence = np.sum(alpha_off, axis=1)

        depth_score = np.sqrt(np.maximum(1.0, self._ewma_depth_usd))
        depth_norm = depth_score / max(1e-9, float(np.sum(depth_score)))

        # 综合信息领导力得分（当某所显著领先传导时，TE 与 Hawkes 项主导特征权重）
        raw = 0.25 * depth_norm + 0.35 * (hawkes_influence / max(1e-9, float(np.sum(hawkes_influence)))) + 2.40 * net_te_adv
        # 仅对当前已有有效报价的交易所分配份额
        active_mask = np.array([1.0 if i in self._latest_quotes else 0.0 for i in range(self.n_venues)], dtype=np.float64)
        masked = raw * active_mask
        s = float(np.sum(masked))
        if s <= 1e-12:
            cnt = max(1.0, float(np.sum(active_mask)))
            return active_mask / cnt if np.sum(active_mask) > 0 else np.full(self.n_venues, 1.0 / self.n_venues)
        return masked / s

    def evaluate(self, target_venue: str = "binance", *, maker_fee_bps: float = 2.0) -> CrossVenuePricingSnapshot:
        """解算目标交易所的跨所影子公允价、滞后错价 Alpha 及反狙击毒性撤单护盾指令。"""
        t_key = str(target_venue).lower()
        t_idx = self._venue_idx.get(t_key, 0)
        te_mat = self.compute_transfer_entropy_matrix()
        shares = self.compute_information_shares(te_mat)
        leader_idx = int(np.argmax(shares))
        leader_venue = self.venues[leader_idx]

        target_q = self._latest_quotes.get(t_idx)
        target_mp = target_q.micro_price if target_q is not None else 0.0
        target_spread = target_q.spread_bps if target_q is not None else 2.0

        # 1. 跨所信息份额加权基准公允价
        weighted_px = 0.0
        w_sum = 0.0
        for i, q in self._latest_quotes.items():
            mp = q.micro_price
            if mp > 0.0 and shares[i] > 0.0:
                weighted_px += shares[i] * mp
                w_sum += shares[i]
        base_shadow_px = (weighted_px / w_sum) if w_sum > 1e-9 else target_mp

        # 2. 计算其他所向目标所传导的【尚未被目标所自身吸收】的净领先互激强度
        cross_pos = 0.0
        cross_neg = 0.0
        self_pos = float(self._mem_pos[t_idx])
        self_neg = float(self._mem_neg[t_idx])
        for u in range(self.n_venues):
            if u == t_idx:
                continue
            weight_u = float(0.5 + shares[u])
            unabsorbed_pos = max(0.0, float(self._mem_pos[u]) - self_pos)
            unabsorbed_neg = max(0.0, float(self._mem_neg[u]) - self_neg)
            cross_pos += float(self.alpha_matrix[u, t_idx]) * unabsorbed_pos * weight_u
            cross_neg += float(self.alpha_matrix[u, t_idx]) * unabsorbed_neg * weight_u

        lam_buy = float(self.base_intensity + self.alpha_matrix[t_idx, t_idx] * self_pos * 0.35 + cross_pos)
        lam_sell = float(self.base_intensity + self.alpha_matrix[t_idx, t_idx] * self_neg * 0.35 + cross_neg)

        # 净跨所互激不平衡带来的瞬时预期漂移修正常数（限幅 +/- 18 bps，防极端异常发散）
        net_cross_imbalance = cross_pos - cross_neg
        hawkes_drift_bps = max(-18.0, min(18.0, 1.65 * net_cross_imbalance))
        shadow_px = base_shadow_px * (1.0 + hawkes_drift_bps / 10_000.0) if base_shadow_px > 0 else 0.0

        disloc_bps = ((shadow_px - target_mp) / target_mp * 10_000.0) if target_mp > 0 else 0.0

        # 3. 逆向选择毒性评分 [0, 1] 与反狙击撤单护盾
        directional_clash = abs(cross_pos - cross_neg) + 0.35 * (cross_pos + cross_neg)
        toxicity = 1.0 - math.exp(-0.42 * directional_clash)
        toxicity = max(0.0, min(1.0, toxicity))

        # 若影子公允价已显著跌破当前微价格（或跨所空头毒流猛烈），挂在买一的 Maker 单极易被延迟套利者精准狙击打穿
        adverse_thresh_bps = max(1.8, 0.55 * target_spread + 1.0)
        cancel_bid = bool(disloc_bps <= -adverse_thresh_bps or (cross_neg - cross_pos) >= 1.15)
        cancel_ask = bool(disloc_bps >= adverse_thresh_bps or (cross_pos - cross_neg) >= 1.15)

        base_offset = max(0.8, 0.5 * target_spread)
        # 顺风侧积极靠拢盘口抢成交，逆风毒流侧大幅后撤挂单防被毒打
        bid_offset = base_offset + max(0.0, -disloc_bps) * 1.15 + toxicity * 3.5 - max(0.0, disloc_bps) * 0.25
        ask_offset = base_offset + max(0.0, disloc_bps) * 1.15 + toxicity * 3.5 - max(0.0, -disloc_bps) * 0.25
        bid_offset = round(max(0.5, min(35.0, bid_offset)), 2)
        ask_offset = round(max(0.5, min(35.0, ask_offset)), 2)

        friction_bps = 0.5 * target_spread + maker_fee_bps
        raw_edge = abs(disloc_bps) - friction_bps
        signed_net_edge = math.copysign(max(0.0, raw_edge), disloc_bps) if raw_edge > 0 else 0.0

        eff_half_life = math.log(2.0) / max(1e-6, self.beta_per_ms * (1.0 + 0.3 * toxicity))
        shares_dict = {self.venues[i]: round(float(shares[i]), 4) for i in range(self.n_venues)}
        te_dict = {
            self.venues[u]: {self.venues[v]: round(float(te_mat[u, v]), 5) for v in range(self.n_venues)}
            for u in range(self.n_venues)
        }

        return CrossVenuePricingSnapshot(
            symbol=self.symbol,
            target_venue=t_key,
            leader_venue=leader_venue,
            shadow_fair_price=round(float(shadow_px), 6),
            target_micro_price=round(float(target_mp), 6),
            dislocation_bps=round(float(disloc_bps), 3),
            net_executable_edge_bps=round(float(signed_net_edge), 3),
            expected_half_life_ms=round(float(eff_half_life), 1),
            cross_buy_intensity=round(float(lam_buy), 4),
            cross_sell_intensity=round(float(lam_sell), 4),
            toxicity_score=round(float(toxicity), 4),
            cancel_resting_bid=cancel_bid,
            cancel_resting_ask=cancel_ask,
            recommended_bid_offset_bps=float(bid_offset),
            recommended_ask_offset_bps=float(ask_offset),
            information_shares=shares_dict,
            transfer_entropy_matrix=te_dict,
        )
