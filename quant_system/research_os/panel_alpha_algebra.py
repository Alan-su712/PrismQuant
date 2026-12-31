"""PrismQuant Research OS — 2D 面板因子代数、严格因果对齐、跨模态特征与池化岭正交评估核（L2 纯数学层）。

核心职责：
1. `PanelFeatureBundle` 与 `build_aligned_feature_panel`：
   - 按时间戳并集严格因果对齐多标的面板（严禁 bfill）；
   - 严格区分 `listed_mask`（已上市且未退市，允许价格因果前向传递供时序指标计算）与
     `tradable_mask`（真实存在该根 bar 且 `volume > 0`，绝非 ffill 僵尸填充 bar）；
   - 生成标准特征与严格因果跨模态/相对特征（`mkt_ret`, `resid_ret_20`, `amihud_shock`），
     并按资产域硬锁加密衍生品特征（`funding_pressure`, `funding_carry_ir`, `oi_change_z`, `oi_price_div`）。
2. 掩码横截面算子（复用 `cross_sectional.py` 单一事实源）：
   - `cs_rank_masked`, `cs_zscore_masked`, `cs_demean_masked`, `cs_winsorize_masked`, `cs_neutralize_masked`；
   - 严格屏蔽 `~tradable_mask` 为 `NaN`，单行有效资产数 `< 4` 时输出 `NaN` 绝不填 `0.0` 稀释方差。
3. `evaluate_panel_orthogonality_and_ic`：
   - 针对小截面（`N = 6~12`）自由度坍缩问题，采用严格滞后滚动窗口 `[t-W, t-1]` 的池化面板岭回归系数
     做时刻 `t` 因果正交投影；早期窗口不足时安全降级为最多 `max(1, N_valid // 3)` 个主基的带岭截面投影；
   - 严格截断前向标签至 `T - horizon`，复用 `_compute_newey_west_tstat` 与
     `_mean_abs_pairwise_cross_sectional_corr` 计算原始/残差 RankIC 与 HAC t-stat。
4. `verify_formula_prefix_invariance`：
   - 篡改 `t > t0` 未来特征为极端值 (`1e7`, `1e-7`, `NaN`)，校验 `<= t0` 输出满足 `atol <= 1e-12` 绝对前缀不变。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.research_os.cross_sectional import (
    _align_universe_panel,
    _compute_newey_west_tstat,
    cs_neutralize,
    cs_rank,
    cs_zscore,
)
from quant_system.research_os.crypto_pit_universe import build_pit_active_windows
from quant_system.research_os.institutional_math import (
    _mean_abs_pairwise_cross_sectional_corr,
    causal_cross_sectional_orthogonalize,
)
from quant_system.research_os.orderflow_features import extract_microstructure_features

STANDARD_PANEL_FIELDS: tuple[str, ...] = (
    "close",
    "open",
    "high",
    "low",
    "volume",
    "ret_1",
    "ret_5",
    "rv_14",
    "vwap_dist",
    "kaufman_er",
    "orderflow_imbalance",
    "buy_ratio",
    "trade_count",
    "amihud_illiq",
    "np_entropy",
)

CROSS_MODAL_COMMON_FIELDS: tuple[str, ...] = (
    "mkt_ret",
    "resid_ret_20",
    "amihud_shock",
)

CRYPTO_ONLY_PANEL_FIELDS: frozenset[str] = frozenset({
    "funding_pressure",
    "funding_carry_ir",
    "oi_change_z",
    "oi_price_div",
})

# 扩展加密原生字段集合（用于在美股/非加密上下文中显式拒绝跨域访问）
CRYPTO_FORBIDDEN_FIELD_NAMES: frozenset[str] = CRYPTO_ONLY_PANEL_FIELDS | frozenset({
    "funding_rate",
    "oi",
    "oi_change",
    "taker_ls_ratio",
    "taker_ls_z",
})

# 仅在真实成交 bar（tradable_mask=True）上有效、停牌/零量 bar 必须置 NaN 的收益、微观结构与衍生品字段
_TRADABLE_ONLY_FIELDS: frozenset[str] = frozenset({
    "ret_1",
    "ret_5",
    "orderflow_imbalance",
    "buy_ratio",
    "trade_count",
    "amihud_illiq",
    "resid_ret_20",
    "amihud_shock",
    "funding_pressure",
    "funding_carry_ir",
    "oi_change_z",
    "oi_price_div",
})

__all__ = [
    "CROSS_MODAL_COMMON_FIELDS",
    "CRYPTO_FORBIDDEN_FIELD_NAMES",
    "CRYPTO_ONLY_PANEL_FIELDS",
    "PanelFeatureBundle",
    "STANDARD_PANEL_FIELDS",
    "build_aligned_feature_panel",
    "cs_demean_masked",
    "cs_neutralize_masked",
    "cs_rank_masked",
    "cs_winsorize_masked",
    "cs_zscore_masked",
    "evaluate_panel_orthogonality_and_ic",
    "is_crypto_market",
    "verify_formula_prefix_invariance",
]


def is_crypto_market(market: str | None) -> bool:
    """判定是否为加密市场域（`market` 以 `"crypto"` 开头）。"""
    return str(market or "").strip().lower().startswith("crypto")


def _to_epoch_sec_int(ts_val: int) -> int:
    return ts_val // 1000 if ts_val > 10_000_000_000 else ts_val


def _safe_float(raw: Any, default: float = math.nan) -> float:
    if raw is None:
        return default
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return default
    return v if math.isfinite(v) else default


@dataclass
class PanelFeatureBundle:
    """严格 Point-In-Time 对齐的多标的 (T, N) 面板特征数据包。"""

    symbols: list[str]
    timestamps: list[int]
    fields: dict[str, np.ndarray]
    listed_mask: np.ndarray
    tradable_mask: np.ndarray
    active_mask: np.ndarray
    market: str = "tradfi"
    interval: str = "1h"

    def get_field(self, name: str) -> np.ndarray:
        """安全按字段名读取 (T, N) 特征张量，非加密域显式拒绝加密专属字段。"""
        key = str(name or "").strip().lower()
        if not is_crypto_market(self.market) and key in CRYPTO_FORBIDDEN_FIELD_NAMES:
            raise ValueError(f"非加密市场 '{self.market}' 禁止访问加密专属字段 '{name}'")
        if key not in self.fields:
            raise ValueError(f"面板中不存在字段 '{name}'，可用字段: {', '.join(sorted(self.fields.keys()))}")
        return self.fields[key]


def _normalize_pit_windows(
    pit_active_windows: Mapping[str, tuple[int, int | None]] | Sequence[Mapping[str, Any]] | None,
    *,
    crypto_domain: bool,
) -> dict[str, tuple[int, int | None]]:
    """标准化 PIT 合约活跃窗口字典 `{SYMBOL: (onboard_ts_sec, delist_ts_sec_or_None)}`。"""
    if pit_active_windows is None:
        if crypto_domain:
            return build_pit_active_windows(None, include_delisted_registry=True)
        return {}

    if isinstance(pit_active_windows, Mapping):
        norm: dict[str, tuple[int, int | None]] = {}
        for raw_sym, bounds in pit_active_windows.items():
            sym = str(raw_sym or "").strip().upper()
            if not sym or bounds is None:
                continue
            if isinstance(bounds, Mapping):
                built = build_pit_active_windows([{"symbol": sym, **bounds}], include_delisted_registry=False)
                if sym in built:
                    norm[sym] = built[sym]
                continue
            if len(bounds) >= 2:
                ob = int(bounds[0]) if bounds[0] is not None else 0
                dl = int(bounds[1]) if bounds[1] is not None else None
                ob_sec = _to_epoch_sec_int(ob) if ob > 0 else 0
                dl_sec = _to_epoch_sec_int(dl) if (dl is not None and dl > 0) else None
                norm[sym] = (ob_sec, dl_sec)
        return norm

    # 传入时点快照记录序列：直接复用 crypto_pit_universe.build_pit_active_windows
    return build_pit_active_windows(pit_active_windows, include_delisted_registry=crypto_domain)


def _causal_rolling_zscore_1d(arr: np.ndarray, window: int = 20, min_obs: int = 4) -> np.ndarray:
    """严格因果 1D 滚动 Z-Score（忽略 NaN，绝不使用未来观测）。"""
    x = np.asarray(arr, dtype=np.float64)
    n = x.shape[0]
    out = np.full(n, np.nan, dtype=np.float64)
    w = max(2, int(window))
    req = max(2, int(min_obs))
    for t in range(n):
        if not math.isfinite(float(x[t])):
            continue
        seg = x[max(0, t - w + 1) : t + 1]
        fin = seg[np.isfinite(seg)]
        if fin.size < req:
            continue
        mu = float(np.mean(fin))
        sd = float(np.std(fin, ddof=0))
        if sd > 1e-12:
            out[t] = float(np.clip((float(x[t]) - mu) / sd, -6.0, 6.0))
        else:
            out[t] = 0.0
    return out


def _compute_causal_resid_ret_20(
    ret_1: np.ndarray,
    mkt_ret_vec: np.ndarray,
    tradable_mask: np.ndarray,
    *,
    window: int = 20,
    min_obs: int = 5,
) -> np.ndarray:
    """严格滞后滚动 20 期因果 OLS（仅用 <= t-1 估计 beta_{t-1, i}）剥离 mkt_ret。"""
    t_len, n_assets = ret_1.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    w = max(4, int(window))
    req = max(3, int(min_obs))

    for t in range(1, t_len):
        m_t = float(mkt_ret_vec[t])
        if not math.isfinite(m_t):
            continue
        lo = max(0, t - w)
        x_hist = mkt_ret_vec[lo:t]
        x_fin = np.isfinite(x_hist)
        if int(np.sum(x_fin)) < req:
            continue
        for j in range(n_assets):
            if not bool(tradable_mask[t, j]):
                continue
            r_tj = float(ret_1[t, j])
            if not math.isfinite(r_tj):
                continue
            y_hist = ret_1[lo:t, j]
            mask = x_fin & tradable_mask[lo:t, j] & np.isfinite(y_hist)
            if int(np.sum(mask)) < req:
                continue
            xv = x_hist[mask]
            yv = y_hist[mask]
            dx = xv - float(np.mean(xv))
            dy = yv - float(np.mean(yv))
            sxx = float(np.dot(dx, dx))
            beta = float(np.clip(float(np.dot(dx, dy)) / sxx, -5.0, 5.0)) if sxx > 1e-12 else 0.0
            out[t, j] = r_tj - beta * m_t
    return out


def _compute_causal_amihud_shock(
    ret_1: np.ndarray,
    notional: np.ndarray,
    tradable_mask: np.ndarray,
    *,
    short_window: int = 5,
    baseline_window: int = 30,
    min_baseline_obs: int = 5,
) -> np.ndarray:
    """短期非流动性相对滚动 30 期中位数脉冲比（严格因果 <= t，~tradable_mask 置 NaN）。"""
    t_len, n_assets = ret_1.shape
    raw_illiq = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    valid = tradable_mask & np.isfinite(ret_1) & np.isfinite(notional)
    safe_notional = np.where(valid, np.maximum(notional, 1.0), 1.0)
    raw_illiq[valid] = np.abs(ret_1[valid]) / safe_notional[valid]

    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    sw = max(1, int(short_window))
    bw = max(sw, int(baseline_window))
    req = max(2, int(min_baseline_obs))

    for j in range(n_assets):
        col = raw_illiq[:, j]
        for t in range(t_len):
            if not bool(tradable_mask[t, j]) or not math.isfinite(float(col[t])):
                continue
            short_seg = col[max(0, t - sw + 1) : t + 1]
            short_fin = short_seg[np.isfinite(short_seg)]
            base_seg = col[max(0, t - bw + 1) : t + 1]
            base_fin = base_seg[np.isfinite(base_seg)]
            if short_fin.size < 1 or base_fin.size < req:
                continue
            short_val = float(np.mean(short_fin))
            med_val = float(np.median(base_fin))
            if med_val <= 1e-18:
                pos_base = base_fin[base_fin > 1e-18]
                med_val = float(np.median(pos_base)) if pos_base.size > 0 else 0.0
            if med_val <= 1e-18:
                out[t, j] = 1.0
            else:
                out[t, j] = float(np.clip(short_val / med_val, 0.0, 20.0))
    return out


def _compute_crypto_funding_carry_ir(
    funding_pressure: np.ndarray,
    tradable_mask: np.ndarray,
    *,
    window: int = 24,
    min_obs: int = 4,
    std_floor_bps: float = 0.25,
) -> np.ndarray:
    """严格因果资金费率套息信息比：滚动 24 期 funding_pressure 均值 / (标准差 + 正则地板)。"""
    t_len, n_assets = funding_pressure.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    w = max(4, int(window))
    req = max(2, int(min_obs))
    floor = max(1e-6, float(std_floor_bps))

    for j in range(n_assets):
        col = funding_pressure[:, j]
        for t in range(t_len):
            if not bool(tradable_mask[t, j]) or not math.isfinite(float(col[t])):
                continue
            seg = col[max(0, t - w + 1) : t + 1]
            fin = seg[np.isfinite(seg)]
            if fin.size < req:
                continue
            mu = float(np.mean(fin))
            sd = float(np.std(fin, ddof=0))
            out[t, j] = float(np.clip(mu / (sd + floor), -6.0, 6.0))
    return out


def _compute_crypto_oi_price_div(
    ret_5: np.ndarray,
    oi_change_z: np.ndarray,
    tradable_mask: np.ndarray,
    *,
    window: int = 20,
) -> np.ndarray:
    """严格因果 OI 杠杆与价格动量背离度：价格 5 期动量滚动 Z - oi_change_z。"""
    t_len, n_assets = ret_5.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    for j in range(n_assets):
        r5_col = np.where(tradable_mask[:, j], ret_5[:, j], np.nan)
        price_z = _causal_rolling_zscore_1d(r5_col, window=window, min_obs=4)
        oi_z = np.where(tradable_mask[:, j], oi_change_z[:, j], np.nan)
        valid = tradable_mask[:, j] & np.isfinite(price_z) & np.isfinite(oi_z)
        out[valid, j] = np.clip(price_z[valid] - oi_z[valid], -6.0, 6.0)
    return out


def build_aligned_feature_panel(
    panel_by_sym: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    market: str = "tradfi",
    interval: str = "1h",
    include_buy_duration: bool = False,
    pit_active_windows: Mapping[str, tuple[int, int | None]] | Sequence[Mapping[str, Any]] | None = None,
) -> PanelFeatureBundle:
    """将多标的 K 线字典严格按时间戳并集因果对齐为 (T, N) `PanelFeatureBundle`。

    因果与 PIT 铁律：
    1. 严禁 `bfill`：资产首次上市前所有特征与掩码均为 NaN / False；
    2. 仅在 `listed_mask` 内允许价格因果前向传递供时序指标计算；
    3. `tradable_mask[t, j]` 仅在当根 bar 真实存在、处于 PIT 活跃窗内、收盘价 > 0 且 `volume > 0` 时为 True；
    4. 美股/非加密域硬锁不生成加密衍生品字段（`funding_pressure`, `funding_carry_ir`, `oi_change_z`, `oi_price_div`）。
    """
    if not isinstance(panel_by_sym, Mapping) or not panel_by_sym:
        raise ValueError("panel_by_sym 不能为空")

    crypto_domain = is_crypto_market(market)
    pit_windows = _normalize_pit_windows(pit_active_windows, crypto_domain=crypto_domain)

    clean_syms: list[str] = []
    sym_bar_maps: dict[str, dict[int, dict[str, Any]]] = {}
    pit_filtered_panel: dict[str, list[dict[str, Any]]] = {}
    union_ts_set: set[int] = set()

    for raw_sym, bars in panel_by_sym.items():
        if not bars:
            continue
        sym_key = str(raw_sym).strip()
        if not sym_key:
            continue
        win_bounds = pit_windows.get(sym_key.upper())
        ob_sec = win_bounds[0] if win_bounds is not None else 0
        dl_sec = win_bounds[1] if win_bounds is not None else None

        bar_map: dict[int, dict[str, Any]] = {}
        for bar in bars:
            if not isinstance(bar, Mapping):
                continue
            try:
                t_val = int(bar["t"])
            except (KeyError, TypeError, ValueError):
                continue
            c_val = _safe_float(bar.get("c"), math.nan)
            if not math.isfinite(c_val) or c_val <= 0.0:
                continue
            t_sec = _to_epoch_sec_int(t_val)
            if ob_sec > 0 and t_sec < ob_sec:
                continue
            if dl_sec is not None and t_sec > dl_sec:
                continue
            bar_map[t_val] = dict(bar)

        if not bar_map:
            continue
        clean_syms.append(sym_key)
        sym_bar_maps[sym_key] = bar_map
        pit_filtered_panel[sym_key] = [bar_map[t_k] for t_k in sorted(bar_map.keys())]
        union_ts_set.update(bar_map.keys())

    if not clean_syms or not union_ts_set:
        raise ValueError("panel_by_sym 中不存在满足 PIT 与价格有效性的 K 线数据")

    union_ts = sorted(union_ts_set)

    # 当标的数 >= 4 且完整并集满足 _align_universe_panel 门槛时，直接复用其对齐核做基础验证与锚定
    base_aligned: dict[str, Any] | None = None
    if len(clean_syms) >= 4:
        probe_aligned = _align_universe_panel(pit_filtered_panel)
        if probe_aligned.get("ok") and len(probe_aligned.get("ts", ())) == len(union_ts):
            base_aligned = probe_aligned

    t_len = len(union_ts)
    n_assets = len(clean_syms)

    listed_mask = np.zeros((t_len, n_assets), dtype=bool)
    tradable_mask = np.zeros((t_len, n_assets), dtype=bool)
    notional_mat = np.full((t_len, n_assets), np.nan, dtype=np.float64)

    field_names: list[str] = list(STANDARD_PANEL_FIELDS) + list(CROSS_MODAL_COMMON_FIELDS)
    if include_buy_duration:
        field_names.append("buy_notional_duration")
    if crypto_domain:
        field_names.extend(sorted(CRYPTO_ONLY_PANEL_FIELDS))

    fields: dict[str, np.ndarray] = {
        fn: np.full((t_len, n_assets), np.nan, dtype=np.float64)
        for fn in field_names
    }

    base_obs_mask = base_aligned["observed_mask"] if base_aligned is not None else None

    for j, sym in enumerate(clean_syms):
        bar_map = sym_bar_maps[sym]
        win_bounds = pit_windows.get(sym.upper())
        ob_sec = win_bounds[0] if win_bounds is not None else 0
        dl_sec = win_bounds[1] if win_bounds is not None else None

        causal_listed_bars: list[dict[str, Any]] = []
        causal_listed_indices: list[int] = []
        last_real_close = math.nan

        for i_t, t_val in enumerate(union_ts):
            t_sec = _to_epoch_sec_int(t_val)
            within_pit = (ob_sec <= 0 or t_sec >= ob_sec) and (dl_sec is None or t_sec <= dl_sec)
            if not within_pit:
                continue

            bar = bar_map.get(t_val)
            if bar is not None:
                c_val = _safe_float(bar.get("c"), math.nan)
                v_val = _safe_float(bar.get("v"), 0.0)
                if not math.isfinite(v_val) or v_val < 0.0:
                    v_val = 0.0
                last_real_close = c_val
                listed_mask[i_t, j] = True
                # 严格要求真实存在该根 bar 且 volume > 0；同步尊重 base_obs_mask 锚定
                is_obs = True if base_obs_mask is None else bool(base_obs_mask[i_t, j])
                is_tradable = bool(is_obs and math.isfinite(c_val) and c_val > 0.0 and v_val > 0.0)
                tradable_mask[i_t, j] = is_tradable
                qv_val = _safe_float(bar.get("qv"), math.nan)
                if not math.isfinite(qv_val) or qv_val <= 0.0:
                    qv_val = v_val * c_val
                if is_tradable:
                    notional_mat[i_t, j] = max(qv_val, 0.0)
                row_copy = dict(bar)
                row_copy["t"] = t_val
                row_copy["c"] = c_val
                row_copy["v"] = v_val
                causal_listed_bars.append(row_copy)
                causal_listed_indices.append(i_t)
            elif math.isfinite(last_real_close):
                # 仅在已上市且未退市区间内允许价格因果前向传递供时序指标计算；绝不将 tradable_mask 置 True
                listed_mask[i_t, j] = True
                tradable_mask[i_t, j] = False
                causal_listed_bars.append({
                    "t": t_val,
                    "o": last_real_close,
                    "h": last_real_close,
                    "l": last_real_close,
                    "c": last_real_close,
                    "v": 0.0,
                    "qv": 0.0,
                    "n": 0,
                    "tbv": 0.0,
                    "tbqv": 0.0,
                    "oi": 0.0,
                    "funding_rate": 0.0,
                    "taker_ls_ratio": 1.0,
                })
                causal_listed_indices.append(i_t)

        if not causal_listed_bars:
            continue

        extracted = extract_microstructure_features(causal_listed_bars)
        ex_fields = extracted["fields"]
        idx_arr = np.asarray(causal_listed_indices, dtype=np.int64)

        for fn in STANDARD_PANEL_FIELDS:
            if fn in ex_fields:
                fields[fn][idx_arr, j] = ex_fields[fn]

        if crypto_domain:
            if "funding_pressure" in ex_fields:
                fields["funding_pressure"][idx_arr, j] = ex_fields["funding_pressure"]
            if "oi_change_z" in ex_fields:
                fields["oi_change_z"][idx_arr, j] = ex_fields["oi_change_z"]

        # 停牌/零成交量 bar 上严禁伪造收益/订单流/成交笔数/非流动性/衍生品读数
        non_tradable_col = ~tradable_mask[:, j]
        if include_buy_duration:
            fields["buy_notional_duration"][idx_arr, j] = ex_fields["buy_notional_duration"]
            fields["buy_notional_duration"][non_tradable_col, j] = np.nan
        for fn in ("ret_1", "ret_5", "orderflow_imbalance", "buy_ratio", "trade_count", "amihud_illiq"):
            fields[fn][non_tradable_col, j] = np.nan
        if crypto_domain:
            fields["funding_pressure"][non_tradable_col, j] = np.nan
            fields["oi_change_z"][non_tradable_col, j] = np.nan

    # 1) mkt_ret：当期 tradable_mask 有效资产池等权收益（广播至当期已上市标的）
    mkt_ret_vec = np.full(t_len, np.nan, dtype=np.float64)
    ret_1_mat = fields["ret_1"]
    for t in range(t_len):
        valid_t = tradable_mask[t] & np.isfinite(ret_1_mat[t])
        if np.any(valid_t):
            mkt_val = float(np.mean(ret_1_mat[t, valid_t]))
            mkt_ret_vec[t] = mkt_val
            fields["mkt_ret"][t, listed_mask[t]] = mkt_val

    # 2) resid_ret_20：滚动 20 期因果 OLS（严格滞后 <= t-1 估计 beta_{t-1, i}）剥离 mkt_ret
    fields["resid_ret_20"] = _compute_causal_resid_ret_20(
        ret_1_mat,
        mkt_ret_vec,
        tradable_mask,
        window=20,
        min_obs=5,
    )

    # 3) amihud_shock：短期非流动性相对滚动 30 期中位数脉冲比
    fields["amihud_shock"] = _compute_causal_amihud_shock(
        ret_1_mat,
        notional_mat,
        tradable_mask,
        short_window=5,
        baseline_window=30,
        min_baseline_obs=5,
    )

    # 4) 仅加密域开放衍生品跨模态特征
    if crypto_domain:
        fields["funding_carry_ir"] = _compute_crypto_funding_carry_ir(
            fields["funding_pressure"],
            tradable_mask,
            window=24,
            min_obs=4,
        )
        fields["oi_price_div"] = _compute_crypto_oi_price_div(
            fields["ret_5"],
            fields["oi_change_z"],
            tradable_mask,
            window=20,
        )

    # 最终掩码不变量守卫：未上市/已退市位置所有字段必为 NaN；非加密域严禁出现加密字段
    for fn, mat in fields.items():
        mat[~listed_mask] = np.nan
        if fn in _TRADABLE_ONLY_FIELDS:
            mat[~tradable_mask] = np.nan
        mat[~np.isfinite(mat)] = np.nan

    return PanelFeatureBundle(
        symbols=clean_syms,
        timestamps=union_ts,
        fields=fields,
        listed_mask=listed_mask,
        tradable_mask=tradable_mask,
        active_mask=tradable_mask.copy(),
        market=str(market),
        interval=str(interval),
    )


# ---------------------------------------------------------------------------
# 2. 横截面算子掩码封装（复用 cross_sectional.py 单一事实源，严守 >=4 门槛与 NaN 屏蔽）
# ---------------------------------------------------------------------------
def _prepare_masked_2d(
    mat: np.ndarray,
    tradable_mask: np.ndarray | None = None,
    *,
    min_valid: int = 4,
) -> tuple[np.ndarray, np.ndarray]:
    arr = np.asarray(mat, dtype=np.float64)
    if arr.ndim != 2:
        raise ValueError(f"横截面算子仅接受 2D (T, N) 矩阵，收到 shape={arr.shape}")
    if tradable_mask is not None:
        tmask = np.asarray(tradable_mask, dtype=bool)
        if tmask.shape != arr.shape:
            raise ValueError(f"tradable_mask 形状 {tmask.shape} 与矩阵 {arr.shape} 不匹配")
        valid = tmask & np.isfinite(arr)
    else:
        valid = np.isfinite(arr)

    min_k = max(1, int(min_valid))
    row_ok = np.sum(valid, axis=1) >= min_k
    eff_valid = valid & row_ok[:, None]
    masked = np.where(eff_valid, arr, np.nan)
    return masked, eff_valid


def cs_rank_masked(
    mat: np.ndarray,
    tradable_mask: np.ndarray | None = None,
    *,
    min_valid: int = 4,
) -> np.ndarray:
    """严格屏蔽 `~tradable_mask` 且单行有效资产 `< 4` 输出 `NaN` 的横截面秩 [-1, +1]。"""
    masked, eff_valid = _prepare_masked_2d(mat, tradable_mask, min_valid=min_valid)
    out = cs_rank(masked)
    out[~eff_valid] = np.nan
    return out


def cs_zscore_masked(
    mat: np.ndarray,
    tradable_mask: np.ndarray | None = None,
    *,
    min_valid: int = 4,
) -> np.ndarray:
    """严格屏蔽 `~tradable_mask` 且单行有效资产 `< 4` 输出 `NaN` 的横截面 Z-Score。"""
    masked, eff_valid = _prepare_masked_2d(mat, tradable_mask, min_valid=min_valid)
    out = cs_zscore(masked)
    out[~eff_valid] = np.nan
    return out


def cs_demean_masked(
    mat: np.ndarray,
    tradable_mask: np.ndarray | None = None,
    *,
    min_valid: int = 4,
) -> np.ndarray:
    """严格屏蔽 `~tradable_mask` 且单行有效资产 `< 4` 输出 `NaN` 的横截面去均值。"""
    masked, eff_valid = _prepare_masked_2d(mat, tradable_mask, min_valid=min_valid)
    t_len, n_assets = masked.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    for t in range(t_len):
        m = eff_valid[t]
        if not np.any(m):
            continue
        vals = masked[t, m]
        out[t, m] = vals - float(np.mean(vals))
    return out


def cs_winsorize_masked(
    mat: np.ndarray,
    limit: float = 3.0,
    tradable_mask: np.ndarray | None = None,
    *,
    min_valid: int = 4,
) -> np.ndarray:
    """严格屏蔽 `~tradable_mask` 且单行有效资产 `< 4` 输出 `NaN` 的横截面 MAD 缩尾。"""
    masked, eff_valid = _prepare_masked_2d(mat, tradable_mask, min_valid=min_valid)
    lim = max(0.5, float(limit))
    t_len, n_assets = masked.shape
    out = np.full((t_len, n_assets), np.nan, dtype=np.float64)
    for t in range(t_len):
        m = eff_valid[t]
        if not np.any(m):
            continue
        vals = masked[t, m]
        med = float(np.median(vals))
        mad = float(np.median(np.abs(vals - med))) * 1.4826
        scale = mad if mad > 1e-12 else float(np.std(vals, ddof=0))
        if scale <= 1e-12:
            out[t, m] = vals
        else:
            out[t, m] = np.clip(vals, med - lim * scale, med + lim * scale)
    return out


def cs_neutralize_masked(
    mat: np.ndarray,
    risk_exposure: np.ndarray,
    tradable_mask: np.ndarray | None = None,
    *,
    min_valid: int = 4,
) -> np.ndarray:
    """严格屏蔽 `~tradable_mask` 且联合有效资产 `< 4` 输出 `NaN` 的横截面线性中性化。"""
    arr_y = np.asarray(mat, dtype=np.float64)
    arr_x = np.asarray(risk_exposure, dtype=np.float64)
    if arr_y.ndim != 2 or arr_x.ndim != 2 or arr_y.shape != arr_x.shape:
        raise ValueError(f"cs_neutralize_masked 需要同形状 2D 矩阵，收到 {arr_y.shape} 与 {arr_x.shape}")
    if tradable_mask is not None:
        tmask = np.asarray(tradable_mask, dtype=bool)
        if tmask.shape != arr_y.shape:
            raise ValueError(f"tradable_mask 形状 {tmask.shape} 与矩阵 {arr_y.shape} 不匹配")
        joint = tmask & np.isfinite(arr_y) & np.isfinite(arr_x)
    else:
        joint = np.isfinite(arr_y) & np.isfinite(arr_x)

    min_k = max(4, int(min_valid))
    row_ok = np.sum(joint, axis=1) >= min_k
    eff_joint = joint & row_ok[:, None]
    masked_y = np.where(eff_joint, arr_y, np.nan)
    masked_x = np.where(eff_joint, arr_x, np.nan)
    out = cs_neutralize(masked_y, masked_x)
    out[~eff_joint] = np.nan
    return out


# ---------------------------------------------------------------------------
# 3. 面板因果池化岭正交化与 RankIC / Newey-West HAC 检验
# ---------------------------------------------------------------------------
def _rank_1d_average(arr: np.ndarray) -> np.ndarray:
    a = np.asarray(arr, dtype=np.float64)
    n = a.size
    if n == 0:
        return np.empty(0, dtype=np.float64)
    order = np.argsort(a, kind="mergesort")
    sorted_a = a[order]
    diff = np.empty(n + 1, dtype=bool)
    diff[0] = True
    diff[1:n] = sorted_a[1:] != sorted_a[:-1]
    diff[n] = True
    idx = np.flatnonzero(diff)
    ranks_sorted = np.empty(n, dtype=np.float64)
    for k in range(idx.size - 1):
        s, e = int(idx[k]), int(idx[k + 1])
        ranks_sorted[s:e] = 0.5 * (s + 1 + e)
    ranks = np.empty(n, dtype=np.float64)
    ranks[order] = ranks_sorted
    return ranks


def _cs_spearman_row(a: np.ndarray, b: np.ndarray, min_valid: int = 4) -> float:
    mask = np.isfinite(a) & np.isfinite(b)
    if int(np.sum(mask)) < min_valid:
        return math.nan
    xa = a[mask]
    xb = b[mask]
    if float(np.std(xa, ddof=0)) <= 1e-12 or float(np.std(xb, ddof=0)) <= 1e-12:
        return 0.0
    rx = _rank_1d_average(xa)
    ry = _rank_1d_average(xb)
    sx = float(np.std(rx, ddof=0))
    sy = float(np.std(ry, ddof=0))
    if sx <= 1e-12 or sy <= 1e-12:
        return 0.0
    xm = rx - float(np.mean(rx))
    ym = ry - float(np.mean(ry))
    return float(np.clip(float(np.mean(xm * ym)) / (sx * sy), -1.0, 1.0))


def _solve_ridge_projection(
    design: np.ndarray,
    target: np.ndarray,
    ridge_lambda: float,
) -> np.ndarray:
    """求解归一化样本量下的带岭线性回归系数 (X^T X / M + lambda * I)^{-1} (X^T y / M)。"""
    n_obs, k_dim = design.shape
    lam = max(0.0, float(ridge_lambda))
    gram = (design.T @ design) / float(max(n_obs, 1))
    rhs = (design.T @ target) / float(max(n_obs, 1))
    gram[np.arange(k_dim), np.arange(k_dim)] += max(lam, 1e-12)
    try:
        coef = np.linalg.solve(gram, rhs)
    except np.linalg.LinAlgError:
        coef, *_ = np.linalg.lstsq(gram, rhs, rcond=None)
    return np.where(np.isfinite(coef), coef, 0.0)


def evaluate_panel_orthogonality_and_ic(
    candidate_mat: np.ndarray,
    elite_mats: Sequence[np.ndarray] | None,
    fwd_ret_mat: np.ndarray,
    *,
    tradable_mask: np.ndarray | None = None,
    horizon: int = 1,
    rolling_window: int = 60,
    ridge_lambda: float = 0.05,
    max_abs_corr: float = 0.35,
    min_resid_hac_t: float = 2.0,
) -> dict[str, Any]:
    """评估候选 2D 面板因子相对精英因子库的正交性、因果残差 RankIC 与 Newey-West HAC 显著性。

    小截面（N=6~12）自由度保护：
    - 当 `elite_mats` 非空且滞后滚动窗口 `[t-W, t-1]` 池化面板样本充足时，用严格滞后
      池化面板岭回归系数 `gamma_{t-1}` 对时刻 `t` 做因果正交投影 `F_{t,perp} = F_t - E_t @ gamma_{t-1}`；
    - 早期窗口样本不足时，安全降级为选取最多 `max(1, N_valid // 3)` 个主基并做带岭截面投影。
    """
    cand = np.asarray(candidate_mat, dtype=np.float64)
    fwd = np.asarray(fwd_ret_mat, dtype=np.float64)
    if cand.ndim != 2 or fwd.ndim != 2 or cand.shape != fwd.shape:
        raise ValueError(f"candidate_mat 与 fwd_ret_mat 必须为同形状 2D (T, N) 矩阵，收到 {cand.shape} 与 {fwd.shape}")

    t_len, n_assets = cand.shape
    if tradable_mask is not None:
        tmask = np.asarray(tradable_mask, dtype=bool)
        if tmask.shape != (t_len, n_assets):
            raise ValueError(f"tradable_mask 形状 {tmask.shape} 与矩阵 {(t_len, n_assets)} 不匹配")
    else:
        tmask = np.isfinite(cand)

    elites_raw = [np.asarray(e, dtype=np.float64) for e in (elite_mats or [])]
    for idx, em in enumerate(elites_raw):
        if em.shape != (t_len, n_assets):
            raise ValueError(f"elite_mats[{idx}] 形状 {em.shape} 与 candidate_mat {(t_len, n_assets)} 不一致")

    h = max(1, int(horizon))
    w = max(5, int(rolling_window))
    lam = max(0.0, float(ridge_lambda))
    eff_t = max(0, t_len - h)

    cand_m = np.where(tmask & np.isfinite(cand), cand, np.nan)
    elites_m = [np.where(tmask & np.isfinite(em), em, np.nan) for em in elites_raw]
    fwd_m = np.where(tmask & np.isfinite(fwd), fwd, np.nan)
    if eff_t < t_len:
        fwd_m[eff_t:, :] = np.nan

    # 1) 计算与既有精英因子库的最大全时序平均截面相关绝对值 |mean_t corr_t|
    # 注：小截面 N=6 时单期 |corr_t| 理论独立底噪高达 ~0.375（Jensen 偏置），故门禁采用无偏的
    # |mean_t corr_t(F_t, E_{k,t})|，同时复用 institutional_math._mean_abs_pairwise_cross_sectional_corr 输出诊断值
    max_abs_corr_actual = 0.0
    mean_period_abs_corr = 0.0
    if elites_m:
        mean_period_abs_corr = float(_mean_abs_pairwise_cross_sectional_corr([cand_m, *elites_m]))
        signed_pair_abs: list[float] = []
        for em in elites_m:
            row_corrs: list[float] = []
            for t in range(t_len):
                m_pair = tmask[t] & np.isfinite(cand_m[t]) & np.isfinite(em[t])
                if int(np.sum(m_pair)) < 4:
                    continue
                x = cand_m[t, m_pair]
                y = em[t, m_pair]
                sx = float(np.std(x, ddof=0))
                sy = float(np.std(y, ddof=0))
                if sx <= 1e-12 or sy <= 1e-12:
                    row_corrs.append(0.0)
                    continue
                xm = x - float(np.mean(x))
                ym = y - float(np.mean(y))
                row_corrs.append(float(np.clip(float(np.mean(xm * ym)) / (sx * sy), -1.0, 1.0)))
            if row_corrs:
                signed_pair_abs.append(abs(float(np.mean(row_corrs))))
        max_abs_corr_actual = float(max(signed_pair_abs)) if signed_pair_abs else 0.0

    # 2) 严格因果正交残差投影
    if not elites_m:
        resid_matrix = cand_m.copy()
    else:
        cand_z = cs_zscore_masked(cand_m, tmask, min_valid=4)
        elites_z = [cs_zscore_masked(em, tmask, min_valid=4) for em in elites_m]
        k_total = len(elites_z)
        elites_cube = np.stack(elites_z, axis=-1)  # (T, N, K)
        resid_matrix = np.full((t_len, n_assets), np.nan, dtype=np.float64)
        # 防止纯线性共线克隆在岭正则下凭微小残差保留原 RankIC
        collinear_std_ratio_floor = max(0.05, 1.5 * lam / (1.0 + lam))

        for t in range(t_len):
            valid_t = tmask[t] & np.isfinite(cand_z[t])
            n_valid = int(np.sum(valid_t))
            if n_valid < 4:
                continue

            y_t = cand_z[t, valid_t]
            y_t_std = float(np.std(y_t, ddof=0))
            if y_t_std <= 1e-12:
                resid_matrix[t, valid_t] = 0.0
                continue

            # 仅纳入在当前截面 t 具有有效离散度的精英因子列
            e_t_all = elites_cube[t, valid_t, :]  # (n_valid, K)
            active_cols: list[int] = []
            for k in range(k_total):
                col_k = e_t_all[:, k]
                fin_k = np.isfinite(col_k)
                if int(np.sum(fin_k)) >= 4 and float(np.std(col_k[fin_k], ddof=0)) > 1e-12:
                    active_cols.append(k)

            if not active_cols:
                resid_matrix[t, valid_t] = y_t
                continue

            k_t = len(active_cols)
            e_t = np.nan_to_num(e_t_all[:, active_cols], nan=0.0, posinf=0.0, neginf=0.0)

            # 主路径：严格滞后窗口 [max(0, t-W), t-1] 池化面板岭回归（样本自由度从 N 扩至 W * N）
            used_pooled = False
            if t >= 1:
                lo = max(0, t - w)
                y_win = cand_z[lo:t]  # (L, N)
                m_win = tmask[lo:t] & np.isfinite(y_win)
                n_pool = int(np.sum(m_win))
                min_pool_needed = max(20, 3 * k_t)
                if t >= min(w, 10) and n_pool >= min_pool_needed:
                    e_win = elites_cube[lo:t, :, :][:, :, active_cols]  # (L, N, K_t)
                    x_pool = np.nan_to_num(e_win[m_win], nan=0.0, posinf=0.0, neginf=0.0)
                    y_pool = y_win[m_win]
                    # 仅保留在滞后窗口内真实非零方差的精英列，避免全零列干扰
                    col_stds = np.std(x_pool, axis=0, ddof=0)
                    keep = np.flatnonzero(col_stds > 1e-12)
                    if keep.size > 0:
                        gamma = _solve_ridge_projection(x_pool[:, keep], y_pool, lam)
                        resid_t = y_t - e_t[:, keep] @ gamma
                        used_pooled = True

            # 早期窗口不足降级路径：对最多 max(1, n_valid // 3) 个主基做带岭截面投影
            if not used_pooled:
                max_basis = max(1, n_valid // 3)
                if k_t > max_basis:
                    corrs = []
                    y_centered = y_t - float(np.mean(y_t))
                    for idx_c in range(k_t):
                        ec = e_t[:, idx_c]
                        esd = float(np.std(ec, ddof=0))
                        if esd > 1e-12:
                            c_val = abs(float(np.mean((ec - float(np.mean(ec))) * y_centered)) / (esd * y_t_std))
                        else:
                            c_val = 0.0
                        corrs.append((c_val, idx_c))
                    corrs.sort(key=lambda item: item[0], reverse=True)
                    sel_idx = [item[1] for item in corrs[:max_basis]]
                else:
                    sel_idx = list(range(k_t))

                # 复用 institutional_math.causal_cross_sectional_orthogonalize 构造正交主基，避免多基共线
                basis_mats = [e_t[:, c_idx].reshape(1, n_valid) for c_idx in sel_idx]
                ortho_res = causal_cross_sectional_orthogonalize(basis_mats, standardize=True)
                ortho_cols = [
                    q[0] for q in ortho_res["factors"]
                    if np.all(np.isfinite(q[0])) and float(np.std(q[0], ddof=0)) > 1e-12
                ]
                if ortho_cols:
                    design_t = np.column_stack(ortho_cols)
                    gamma_t = _solve_ridge_projection(design_t, y_t, lam)
                    resid_t = y_t - design_t @ gamma_t
                else:
                    resid_t = y_t

            resid_t = resid_t - float(np.mean(resid_t))
            r_std = float(np.std(resid_t, ddof=0))
            if r_std <= max(1e-12, collinear_std_ratio_floor * y_t_std):
                resid_matrix[t, valid_t] = 0.0
            else:
                resid_matrix[t, valid_t] = resid_t

        resid_matrix[~tmask] = np.nan

    # 3) 逐期横截面 RankIC（严格截断至 T - horizon）与 Newey-West HAC 统计量
    ic_series = np.full(t_len, np.nan, dtype=np.float64)
    resid_ic_series = np.full(t_len, np.nan, dtype=np.float64)
    for t in range(eff_t):
        ic_series[t] = _cs_spearman_row(cand_m[t], fwd_m[t], min_valid=4)
        resid_ic_series[t] = _cs_spearman_row(resid_matrix[t], fwd_m[t], min_valid=4)

    valid_ic = ic_series[:eff_t][np.isfinite(ic_series[:eff_t])]
    valid_ric = resid_ic_series[:eff_t][np.isfinite(resid_ic_series[:eff_t])]

    gross_ic_mean = float(np.mean(valid_ic)) if valid_ic.size > 0 else 0.0
    resid_ic_mean = float(np.mean(valid_ric)) if valid_ric.size > 0 else 0.0

    gross_nw = _compute_newey_west_tstat(valid_ic, horizon=h)
    resid_nw = _compute_newey_west_tstat(valid_ric, horizon=h)

    gross_hac_valid = bool(gross_nw.get("t_stat_valid")) and gross_nw.get("t_stat") is not None
    resid_hac_valid = bool(resid_nw.get("t_stat_valid")) and resid_nw.get("t_stat") is not None
    gross_hac_t = float(gross_nw["t_stat"]) if gross_hac_valid else 0.0
    resid_hac_t = float(resid_nw["t_stat"]) if resid_hac_valid else 0.0

    orthogonal_passed = bool(
        (max_abs_corr_actual <= float(max_abs_corr))
        and (mean_period_abs_corr <= float(max_abs_corr))
        and resid_hac_valid
        and (abs(resid_hac_t) >= float(min_resid_hac_t))
    )

    return {
        "gross_ic_mean": gross_ic_mean,
        "gross_hac_t": gross_hac_t,
        "resid_ic_mean": resid_ic_mean,
        "resid_hac_t": resid_hac_t,
        "max_abs_corr": max_abs_corr_actual,
        "mean_abs_pairwise_corr": mean_period_abs_corr,
        "orthogonal_passed": orthogonal_passed,
        "resid_matrix": resid_matrix,
        "ic_series": ic_series,
        "resid_ic_series": resid_ic_series,
        "gross_hac_valid": gross_hac_valid,
        "resid_hac_valid": resid_hac_valid,
        "n_valid_ic_obs": int(valid_ic.size),
        "n_valid_resid_ic_obs": int(valid_ric.size),
        "effective_horizon": h,
        "effective_eval_end": eff_t,
        "elite_count": len(elites_m),
    }


# ---------------------------------------------------------------------------
# 4. 严格前缀因果不变性红队探针
# ---------------------------------------------------------------------------
def verify_formula_prefix_invariance(
    formula: str,
    bundle: PanelFeatureBundle,
    *,
    check_points: Sequence[int] = (60, 120),
    atol: float = 1e-12,
) -> dict[str, Any]:
    """篡改 `t > t0` 的全部特征行为极端值 (`1e7`, `1e-7`, `NaN`)，校验 `<= t0` 输出绝对不变。"""
    from quant_system.research_os.factor_lab import compile_and_eval_panel_factor

    tmask = np.asarray(bundle.tradable_mask, dtype=bool)
    if tmask.ndim != 2:
        raise ValueError(f"bundle.tradable_mask 必须为 2D (T, N)，收到 shape={tmask.shape}")
    t_len, _ = tmask.shape
    if t_len < 3:
        raise ValueError(f"面板长度 T={t_len} 过短，无法执行前缀因果不变性检验")

    tol = max(0.0, float(atol))
    base_out = compile_and_eval_panel_factor(
        formula,
        bundle.fields,
        tradable_mask=tmask,
        market=bundle.market,
    )

    valid_cps = sorted({int(cp) for cp in check_points if 0 <= int(cp) < t_len - 1})
    if not valid_cps:
        # 轻量短面板（如 48-bar 预检探针）自动降级取内部分位检查点，绝不空跑放行
        auto_cps = sorted({
            max(1, min(t_len - 2, t_len // 3)),
            max(1, min(t_len - 2, (2 * t_len) // 3)),
        })
        valid_cps = [cp for cp in auto_cps if 0 <= cp < t_len - 1]

    extremes: tuple[tuple[str, float], ...] = (
        ("pos_1e7", 1e7),
        ("pos_1e-7", 1e-7),
        ("nan", math.nan),
    )

    details: list[dict[str, Any]] = []
    all_passed = True
    max_diff_overall = 0.0

    for t0 in valid_cps:
        prefix_base = base_out[: t0 + 1]
        for label, fill_val in extremes:
            mut_fields: dict[str, np.ndarray] = {}
            for k, mat in bundle.fields.items():
                copied = np.asarray(mat, dtype=np.float64).copy()
                copied[t0 + 1 :, :] = fill_val
                mut_fields[k] = copied
            mut_out = compile_and_eval_panel_factor(
                formula,
                mut_fields,
                tradable_mask=tmask,
                market=bundle.market,
            )
            prefix_mut = mut_out[: t0 + 1]
            is_close = bool(np.allclose(prefix_base, prefix_mut, rtol=0.0, atol=tol, equal_nan=True))

            both_nan = np.isnan(prefix_base) & np.isnan(prefix_mut)
            both_fin = np.isfinite(prefix_base) & np.isfinite(prefix_mut)
            mismatch_mask = ~(both_nan | both_fin)
            if np.any(mismatch_mask):
                diff_val = float("inf")
            elif np.any(both_fin):
                diff_val = float(np.max(np.abs(prefix_base[both_fin] - prefix_mut[both_fin])))
            else:
                diff_val = 0.0

            if diff_val > max_diff_overall:
                max_diff_overall = diff_val
            if not is_close:
                all_passed = False

            details.append({
                "check_point": int(t0),
                "perturbation": label,
                "passed": is_close,
                "max_abs_diff": diff_val,
            })

    return {
        "ok": True,
        "passed": all_passed,
        "prefix_invariant": all_passed,
        "max_abs_diff": max_diff_overall,
        "atol": tol,
        "checked_points": valid_cps,
        "details": details,
        "formula": str(formula).strip(),
    }
