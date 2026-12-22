"""PrismQuant Research OS — AI 中央科研调度台 (AI Central Research Orchestrator)。

将研究台全部 7 大能力串联为 7×24 全自动无人值守科研流水线：
  Stage 1: 富数据仓自检与按需补仓（美股 L3 高频子柱 BVC + ^VIX/^TNX · 加密真实订单流）
  Stage 2: 截面 × 动量 6 因子全自动赛马选强
  Stage 3: 高频 Footprint 订单流足迹 & 价值区偏移扫雷
  Stage 4: 候选因子库防泄漏树评估 + 自动相关性去重 + 高分因子自动归档 Saved Runs
  Stage 5: HMM 四体制状态识别与动态风险预算判定
  Stage 6: 纯数学 CTA 权重网格寻优（严守 80% 样本内选参 → 20% 硬锁 OOS 验真）+ 三级数学风险桥对照
  Stage 7: AI 科研审稿官总评 + 过审方案生成待人工审批研究提案（严禁 AI 绕过数学规则直接实盘下单）
"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from quant_system.io_utils import atomic_write_json, safe_read_json
from quant_system.paths import RUNTIME
from quant_system.research_os.asymmetric_scheduler import (
    AsymmetricFactorScheduler,
    build_plain_language_brief,
)
from quant_system.research_os.cross_sectional import _align_universe_panel, run_cross_sectional_momentum_analysis
from quant_system.research_os.crypto_pit_universe import (
    build_pit_active_windows,
    load_pit_contract_snapshots,
)
from quant_system.research_os.cta_engine import (
    run_cross_market_blind_validation,
    run_pure_math_cta_pipeline,
)
from quant_system.research_os.data_warehouse import (
    CRYPTO_BROAD_36_UNIVERSE,
    CRYPTO_RICH_UNIVERSE,
    TRADFI_BROAD_50_UNIVERSE,
    TRADFI_RICH_UNIVERSE,
    audit_panel_data_integrity,
    get_warehouse_status,
    load_rich_bars_many,
)
from quant_system.research_os.factor_lab import (
    compute_factor_correlation_matrix,
    evaluate_factor_expression,
    evaluate_factor_library_with_tree,
    list_saved_factor_runs,
    save_factor_run,
)
from quant_system.research_os.hmm_regime import REGIME_META, fit_hmm_regimes
from quant_system.research_os.nested_validation import evaluate_nested_walk_forward, prepare_incremental_audits
from quant_system.research_os.purged_validation import (
    audit_legacy_champions_fail_closed,
    check_anti_degeneracy,
    evaluate_cpcv_pbo_with_benchmarks,
    evaluate_multiple_testing_gate,
    evaluate_purged_walk_forward,
)
from quant_system.research_os.service import (
    resolve_research_candles,
    resolve_universe_panel,
    run_footprint_service,
    run_llm_diagnose_service,
    run_warehouse_sync_service,
)
from quant_system.research_os.tradfi_alt_factors import compute_tradfi_alt_overlay

def _default_proposals_path_lazy() -> Path:
    """延迟导入 agent_bridge（代理层），保持 research_os 不反向依赖高层包。"""
    from quant_system.agent_bridge.proposal_queue import default_proposals_path

    return default_proposals_path()


STAGE_SPECS: tuple[tuple[str, str], ...] = (
    ("warehouse", "1. 富数据仓自检"),
    ("cross_sectional", "2. 截面动量赛马"),
    ("footprint", "3. 高频 Footprint"),
    ("factor_tree", "4. 不公平因子进化"),
    ("regime", "5. HMM 四体制"),
    ("cta_opt", "6. 精英注入×跨市场盲测"),
    ("llm_audit", "7. 红队审讯×24h托管"),
)

# 基础 4 套 + 受控配方寻优小网格（含高盛 QIS 慢变量专域配方、时空近期度门控与不公平精英因子动态注入变体；严守 80% 样本内选参 → 20% 硬锁 OOS）
_CTA_RECIPES: tuple[dict[str, Any], ...] = (
    {"id": "gp2013_dynamic_cta", "label_cn": "Gârleanu-Pedersen 动态降换手 CTA", "label_en": "GP-2013 Dynamic Rebal CTA", "w_csmom": 0.35, "w_tsmom": 0.35, "w_orderflow": 0.20, "w_oi_fr": 0.10, "w_carry": 0.15, "top_k": 3, "rebalance_bars": 6, "no_trade_band": 0.0, "mtf_trend_filter": True, "recency_gate": False, "use_elite_factors": False, "rebalance_mode": "gp_dynamic", "trend_response_mode": "tanh"},
    {"id": "gp2013_man_ahl_cta", "label_cn": "GP-2013 × Man AHL 钟形防过热 CTA", "label_en": "GP-2013 × Man AHL Bell CTA", "w_csmom": 0.35, "w_tsmom": 0.35, "w_orderflow": 0.20, "w_oi_fr": 0.10, "w_carry": 0.15, "top_k": 3, "rebalance_bars": 6, "no_trade_band": 0.0, "mtf_trend_filter": True, "recency_gate": False, "use_elite_factors": False, "rebalance_mode": "gp_dynamic", "trend_response_mode": "man_ahl_bell"},
    {"id": "crypto_slow_carry_gp", "label_cn": "高盛QIS·加密慢变量Carry×GP动态", "label_en": "GS QIS Crypto Slow Carry × GP", "allowed_markets": ("crypto",), "w_csmom": 0.15, "w_tsmom": 0.15, "w_orderflow": 0.05, "w_oi_fr": 0.25, "w_carry": 0.40, "top_k": 4, "rebalance_bars": 16, "no_trade_band": 0.06, "mtf_trend_filter": True, "recency_gate": False, "use_elite_factors": False, "rebalance_mode": "gp_dynamic", "trend_response_mode": "man_ahl_bell"},
    {"id": "tradfi_slow_vol_managed_gp", "label_cn": "高盛QIS·美股慢变量波控动量×GP", "label_en": "GS QIS TradFi Slow Vol-Managed × GP", "allowed_markets": ("tradfi",), "w_csmom": 0.45, "w_tsmom": 0.45, "w_orderflow": 0.05, "w_oi_fr": 0.0, "w_carry": 0.0, "top_k": 5, "rebalance_bars": 5, "no_trade_band": 0.08, "mtf_trend_filter": True, "recency_gate": False, "use_elite_factors": False, "rebalance_mode": "gp_dynamic", "trend_response_mode": "man_ahl_bell"},
    {"id": "balanced", "label_cn": "均衡全维配方", "label_en": "Balanced Multi-Factor", "w_csmom": 0.35, "w_tsmom": 0.35, "w_orderflow": 0.20, "w_oi_fr": 0.10, "w_carry": 0.15, "top_k": 3, "rebalance_bars": 6, "no_trade_band": 0.0, "mtf_trend_filter": False, "recency_gate": False, "use_elite_factors": False},
    {"id": "momentum_lead", "label_cn": "截面×时序动量主导", "label_en": "CS × TSMOM Momentum Lead", "w_csmom": 0.45, "w_tsmom": 0.40, "w_orderflow": 0.10, "w_oi_fr": 0.05, "w_carry": 0.12, "top_k": 3, "rebalance_bars": 6, "no_trade_band": 0.0, "mtf_trend_filter": False, "recency_gate": False, "use_elite_factors": False},
    {"id": "orderflow_micro", "label_cn": "微观订单流主导", "label_en": "Micro Orderflow Lead", "w_csmom": 0.20, "w_tsmom": 0.25, "w_orderflow": 0.40, "w_oi_fr": 0.15, "w_carry": 0.15, "top_k": 3, "rebalance_bars": 6, "no_trade_band": 0.0, "mtf_trend_filter": False, "recency_gate": False, "use_elite_factors": False},
    {"id": "defensive_wide", "label_cn": "宽池分散防御型", "label_en": "Wide Defensive Diversification", "w_csmom": 0.30, "w_tsmom": 0.30, "w_orderflow": 0.25, "w_oi_fr": 0.15, "w_carry": 0.18, "top_k": 4, "rebalance_bars": 8, "no_trade_band": 0.03, "mtf_trend_filter": False, "recency_gate": False, "use_elite_factors": False},
    {"id": "low_friction_mtf_v1", "label_cn": "低换手死区×多周期滤波", "label_en": "Low-Friction Band × MTF Filter", "w_csmom": 0.35, "w_tsmom": 0.35, "w_orderflow": 0.20, "w_oi_fr": 0.10, "w_carry": 0.15, "top_k": 3, "rebalance_bars": 12, "no_trade_band": 0.05, "mtf_trend_filter": True, "recency_gate": False, "use_elite_factors": False},
    {"id": "low_friction_band8", "label_cn": "深度换手缓冲×动量共振", "label_en": "Deep Turnover Buffer × Momentum", "w_csmom": 0.40, "w_tsmom": 0.40, "w_orderflow": 0.15, "w_oi_fr": 0.05, "w_carry": 0.15, "top_k": 4, "rebalance_bars": 14, "no_trade_band": 0.08, "mtf_trend_filter": True, "recency_gate": False, "use_elite_factors": False},
    {"id": "recency_elite_v1", "label_cn": "不公平精英因子×近期度门控", "label_en": "Asymmetric Elite × Recency Gate", "w_csmom": 0.35, "w_tsmom": 0.35, "w_orderflow": 0.20, "w_oi_fr": 0.10, "w_carry": 0.15, "top_k": 3, "rebalance_bars": 10, "no_trade_band": 0.04, "mtf_trend_filter": True, "recency_gate": True, "use_elite_factors": True},
    {"id": "recency_defensive_v2", "label_cn": "近期度防退潮×深度缓冲", "label_en": "Recency Anti-Fade × Deep Buffer", "w_csmom": 0.30, "w_tsmom": 0.35, "w_orderflow": 0.20, "w_oi_fr": 0.15, "w_carry": 0.18, "top_k": 4, "rebalance_bars": 14, "no_trade_band": 0.07, "mtf_trend_filter": True, "recency_gate": True, "use_elite_factors": True},
)


def _recipe_allowed_for_market(rcp: Mapping[str, Any], db_market: str) -> bool:
    """按配方元数据 allowed_markets 过滤市场域（未标注则默认双域通用，避免浪费 DSR 试验预算）。"""
    allowed = rcp.get("allowed_markets")
    if not allowed:
        return True
    norm_db = "tradfi" if str(db_market or "").strip().lower().startswith("tradfi") else "crypto"
    allowed_set = {
        ("tradfi" if str(m).strip().lower().startswith("tradfi") else "crypto")
        for m in allowed
        if str(m).strip()
    }
    return (not allowed_set) or (norm_db in allowed_set)


def _recipe_fingerprint(rcp: dict[str, Any], market: str, interval: str) -> str:
    return (
        f"{market}|{interval}|{rcp.get('id')}|r{rcp.get('rebalance_bars', 6)}|"
        f"b{round(float(rcp.get('no_trade_band', 0.0)), 3)}|m{int(bool(rcp.get('mtf_trend_filter', False)))}|"
        f"rg{int(bool(rcp.get('recency_gate', False)))}|ef{int(bool(rcp.get('use_elite_factors', False)))}|"
        f"rb{rcp.get('rebalance_mode', 'qp_static')}|tr{rcp.get('trend_response_mode', 'tanh')}"
    )


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _infer_bars_per_year(interval: str, market: str) -> float:
    """与 cta_engine 保持量纲一致的年化 bar 数映射。"""
    iv = str(interval or "1h").strip().lower()
    is_crypto = str(market or "").strip().lower().startswith("crypto")
    if is_crypto:
        return {
            "5m": 105120.0,
            "15m": 35040.0,
            "1h": 8760.0,
            "4h": 2190.0,
            "1d": 365.0,
        }.get(iv, 8760.0)
    return {
        "5m": 19656.0,
        "15m": 6552.0,
        "1h": 1638.0,
        "4h": 410.0,
        "1d": 252.0,
    }.get(iv, 252.0)


def _compute_return_moments(rets: np.ndarray) -> tuple[float, float]:
    """从真实收益序列计算三阶偏度与四阶峰度，避免默认正态偏误。"""
    arr = np.asarray(rets, dtype=np.float64).reshape(-1)
    arr = arr[np.isfinite(arr)]
    if arr.size < 4:
        return 0.0, 3.0
    sd = float(np.std(arr, ddof=0))
    if sd <= 1e-12:
        return 0.0, 3.0
    z = (arr - float(np.mean(arr))) / sd
    skew = float(np.clip(float(np.mean(z ** 3)), -10.0, 10.0))
    kurt = float(np.clip(float(np.mean(z ** 4)), 1.0, 50.0))
    return skew, kurt


def _extract_cta_return_series(
    cta_out: Mapping[str, Any],
    *,
    interval: str,
    market: str,
) -> dict[str, Any]:
    """从 run_pure_math_cta_pipeline 输出抽取无失真 OOS/全段收益序列、换手序列与年化频率。"""
    ppy_oos = float(cta_out.get("bars_per_year") or _infer_bars_per_year(interval, market))
    if not math.isfinite(ppy_oos) or ppy_oos <= 0.0:
        ppy_oos = _infer_bars_per_year(interval, market)

    curves = list(cta_out.get("curves") or [])
    oos_raw = cta_out.get("oos_bar_returns")
    if isinstance(oos_raw, Sequence) and not isinstance(oos_raw, (str, bytes)) and len(oos_raw) > 0:
        oos_returns = np.asarray([float(x) for x in oos_raw], dtype=np.float64)
    elif curves:
        oos_pts = [c for c in curves if isinstance(c, Mapping) and bool(c.get("is_oos"))]
        if len(oos_pts) >= 2 and all("hifi_eq" in c for c in oos_pts):
            eq_o = np.asarray([float(c["hifi_eq"]) for c in oos_pts], dtype=np.float64)
            oos_returns = np.diff(eq_o) / np.maximum(eq_o[:-1], 1e-12)
        else:
            oos_returns = np.asarray(
                [float(c.get("hifi_ret") or 0.0) for c in oos_pts],
                dtype=np.float64,
            )
    else:
        oos_returns = np.empty(0, dtype=np.float64)

    oos_pos_raw = cta_out.get("oos_bar_positions")
    oos_positions: np.ndarray | None = None
    if isinstance(oos_pos_raw, Sequence) and not isinstance(oos_pos_raw, (str, bytes)) and len(oos_pos_raw) == oos_returns.size and oos_returns.size > 0:
        oos_positions = np.asarray(oos_pos_raw, dtype=np.float64)

    oos_turn_raw = cta_out.get("oos_bar_turnover")
    oos_turnover: np.ndarray | None = None
    if isinstance(oos_turn_raw, Sequence) and not isinstance(oos_turn_raw, (str, bytes)) and len(oos_turn_raw) == oos_returns.size and oos_returns.size > 0:
        oos_turnover = np.asarray([abs(float(x)) for x in oos_turn_raw], dtype=np.float64)
    elif curves and oos_returns.size > 0:
        oos_pts_t = [c for c in curves if isinstance(c, Mapping) and bool(c.get("is_oos"))]
        if len(oos_pts_t) == oos_returns.size and all("hifi_turn" in c for c in oos_pts_t):
            oos_turnover = np.asarray([abs(float(c.get("hifi_turn") or 0.0)) for c in oos_pts_t], dtype=np.float64)

    total_bars = int(cta_out.get("total_bars") or 0)
    full_stride = max(1, int(math.ceil(max(1, total_bars - 26) / 280.0))) if total_bars > 26 else 1
    full_returns = np.empty(0, dtype=np.float64)
    full_turnover: np.ndarray | None = None

    if len(curves) >= 2:
        if full_stride == 1 and all(isinstance(c, Mapping) and "hifi_ret" in c for c in curves):
            full_returns = np.asarray([float(c.get("hifi_ret") or 0.0) for c in curves], dtype=np.float64)
            if all("hifi_turn" in c for c in curves):
                full_turnover = np.asarray([abs(float(c.get("hifi_turn") or 0.0)) for c in curves], dtype=np.float64)
        elif all(isinstance(c, Mapping) and "hifi_eq" in c for c in curves):
            eq_all = np.asarray([float(c["hifi_eq"]) for c in curves], dtype=np.float64)
            full_returns = np.diff(eq_all) / np.maximum(eq_all[:-1], 1e-12)
            if all("hifi_turn" in c for c in curves[1:]):
                # curves[k]["hifi_turn"] 已由 cta_engine 按采样区间精确累加，禁止再乘 full_stride 放大
                full_turnover = np.asarray(
                    [abs(float(c.get("hifi_turn") or 0.0)) for c in curves[1:]],
                    dtype=np.float64,
                )
        else:
            full_returns = np.asarray(
                [float(c.get("hifi_ret") or 0.0) for c in curves if isinstance(c, Mapping)],
                dtype=np.float64,
            )

    if full_returns.size < 2 and oos_returns.size >= 2:
        full_returns = oos_returns.copy()
        full_stride = 1
        full_turnover = None

    ppy_full = max(1.0, ppy_oos / float(full_stride))
    return {
        "oos_returns": np.where(np.isfinite(oos_returns), oos_returns, 0.0),
        "oos_positions": oos_positions,
        "oos_turnover": np.where(np.isfinite(oos_turnover), oos_turnover, 0.0) if oos_turnover is not None else None,
        "full_returns": np.where(np.isfinite(full_returns), full_returns, 0.0),
        "full_turnover": full_turnover,
        "ppy_oos": ppy_oos,
        "ppy_full": ppy_full,
        "full_stride": full_stride,
    }


def _aggregate_returns_by_stride(rets: np.ndarray, stride: int) -> np.ndarray:
    """将逐 bar 收益率按 stride 步做无失真复利聚合，以与降采样全段序列同频对齐。"""
    arr = np.asarray(rets, dtype=np.float64).reshape(-1)
    st = max(1, int(stride))
    if st <= 1 or arr.size == 0:
        return arr
    out: list[float] = []
    for i in range(0, arr.size, st):
        chunk = arr[i : i + st]
        if chunk.size == 0:
            continue
        out.append(float(np.prod(np.maximum(1.0 + chunk, 0.01)) - 1.0))
    return np.asarray(out, dtype=np.float64)


def _build_panel_benchmark_returns(
    panel: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    target_len: int,
    stride: int = 1,
    lookback: int = 20,
    fee_bps: float = 5.0,
) -> list[np.ndarray]:
    """基于真实多标的面板构造严格因果的等权基准 + 因果 TSMOM 基准，保证 CPCV 矩阵 M >= 4。"""
    if target_len <= 1 or not isinstance(panel, Mapping) or not panel:
        return []

    ts_set: set[int] = set()
    sym_maps: list[dict[int, float]] = []
    for rows in panel.values():
        if not rows:
            continue
        mp: dict[int, float] = {}
        for r in rows:
            if not isinstance(r, Mapping):
                continue
            try:
                t_v = int(r["t"])
                c_v = float(r["c"])
            except (KeyError, TypeError, ValueError):
                continue
            if math.isfinite(c_v) and c_v > 0.0:
                mp[t_v] = c_v
        if len(mp) >= 10:
            sym_maps.append(mp)
            ts_set.update(mp.keys())

    if not sym_maps or len(ts_set) < 10:
        return []

    ts_sorted = sorted(ts_set)
    t_len = len(ts_sorted)
    n_syms = len(sym_maps)
    close_mat = np.full((t_len, n_syms), np.nan, dtype=np.float64)
    obs_mask = np.zeros((t_len, n_syms), dtype=bool)
    for j, mp in enumerate(sym_maps):
        last_c = math.nan
        for i, t_v in enumerate(ts_sorted):
            if t_v in mp:
                last_c = mp[t_v]
                close_mat[i, j] = last_c
                obs_mask[i, j] = True
            elif math.isfinite(last_c):
                close_mat[i, j] = last_c

    ret_mat = np.zeros((t_len, n_syms), dtype=np.float64)
    valid_ret = np.zeros((t_len, n_syms), dtype=bool)
    for i in range(1, t_len):
        ok = obs_mask[i] & np.isfinite(close_mat[i]) & np.isfinite(close_mat[i - 1]) & (close_mat[i - 1] > 1e-12)
        valid_ret[i] = ok
        ret_mat[i, ok] = (close_mat[i, ok] / close_mat[i - 1, ok]) - 1.0

    # 1) 等权持有基准（仅在有效收益资产上平均）
    ew_ret = np.zeros(t_len, dtype=np.float64)
    for i in range(1, t_len):
        if np.any(valid_ret[i]):
            ew_ret[i] = float(np.mean(ret_mat[i, valid_ret[i]]))

    # 2) 严格因果 TSMOM 基准（第 t 期仓位仅使用 <= t-1 动量信号，扣双边摩擦）
    lb = max(4, int(lookback))
    fee_rate = max(0.0, float(fee_bps)) * 1e-4
    tsmom_ret = np.zeros(t_len, dtype=np.float64)
    prev_w = np.zeros(n_syms, dtype=np.float64)
    for i in range(lb + 1, t_len):
        c_prev = close_mat[i - 1]
        c_lag = close_mat[i - 1 - lb]
        sig_ok = valid_ret[i] & np.isfinite(c_prev) & np.isfinite(c_lag) & (c_lag > 1e-12)
        w_now = np.zeros(n_syms, dtype=np.float64)
        n_ok = int(np.sum(sig_ok))
        if n_ok > 0:
            mom = (c_prev[sig_ok] / c_lag[sig_ok]) - 1.0
            w_now[sig_ok] = np.sign(mom) / float(n_ok)
        turn = float(np.sum(np.abs(w_now - prev_w)))
        tsmom_ret[i] = float(np.dot(w_now, ret_mat[i])) - turn * fee_rate
        prev_w = w_now

    ew_agg = _aggregate_returns_by_stride(ew_ret[1:], stride)
    tsmom_agg = _aggregate_returns_by_stride(tsmom_ret[1:], stride)
    benchmarks: list[np.ndarray] = []
    for arr in (ew_agg, tsmom_agg):
        if arr.size >= target_len:
            benchmarks.append(arr[-target_len:])
        elif arr.size >= max(8, target_len // 2):
            padded = np.zeros(target_len, dtype=np.float64)
            padded[-arr.size :] = arr
            benchmarks.append(padded)
    return benchmarks


class ResearchCentralDispatcher:
    """研究台 AI 中央调度引擎：异步 7 阶段全自动闭环 + 7×24 守护巡航 + 台账持久化。"""

    def __init__(
        self,
        *,
        base_dir: Path | None = None,
        warehouse_path: Path | None = None,
        saved_runs_path: Path | None = None,
        saved_runs_lock: Path | None = None,
        proposals_path: Path | None = None,
        runtime_config_path: Path | None = None,
        secrets_path: Path | None = None,
    ) -> None:
        self.base_dir = Path(base_dir) if base_dir is not None else (RUNTIME / "research_os")
        self.base_dir.mkdir(parents=True, exist_ok=True)
        self.warehouse_path = Path(warehouse_path) if warehouse_path is not None else (self.base_dir / "market_warehouse.duckdb")
        self.saved_runs_path = Path(saved_runs_path) if saved_runs_path is not None else (self.base_dir / "saved_factor_runs.json")
        self.saved_runs_lock = Path(saved_runs_lock) if saved_runs_lock is not None else (self.base_dir / "saved_factor_runs.lock")
        self.proposals_path = (
            Path(proposals_path)
            if proposals_path is not None
            else _default_proposals_path_lazy()
        )
        self.runtime_config_path = runtime_config_path
        self.secrets_path = secrets_path

        self.config_path = self.base_dir / "ai_dispatcher_config.json"
        self.state_path = self.base_dir / "ai_dispatcher_state.json"
        self.evolution_path = self.base_dir / "ai_evolution_ledger.json"
        self.asymmetric_scheduler = AsymmetricFactorScheduler(
            ledger_path=self.base_dir / "asymmetric_evolution_ledger.json"
        )

        self._lock = threading.RLock()
        self._stop_evt = threading.Event()
        self._daemon_thread: threading.Thread | None = None
        self._worker_thread: threading.Thread | None = None

        self._config: dict[str, Any] = self._load_config()
        saved_state = safe_read_json(self.state_path, default={})
        if not isinstance(saved_state, dict):
            saved_state = {}
        evo_raw = safe_read_json(self.evolution_path, default={})
        if not isinstance(evo_raw, dict):
            evo_raw = {}
        self._evolution: dict[str, Any] = {
            "generation": int(evo_raw.get("generation") or 0),
            "cumulative_trials": int(evo_raw.get("cumulative_trials") or 0),
            "effective_trials": float(evo_raw.get("effective_trials") or evo_raw.get("cumulative_trials") or 0.0),
            "champions": dict(evo_raw.get("champions") or {}),
            "dethroned_legacy_champions": list(evo_raw.get("dethroned_legacy_champions") or []),
            "dethroned_degenerate_incumbent": bool(evo_raw.get("dethroned_degenerate_incumbent", False)),
            "failed_fingerprints": list(evo_raw.get("failed_fingerprints") or [])[-80:],
            "promotions": list(evo_raw.get("promotions") or [])[-20:],
            "pending_llm_experiment": dict(evo_raw.get("pending_llm_experiment") or {}) or None,
            "llm_experiments_tested": int(evo_raw.get("llm_experiments_tested") or 0),
            "last_data_snapshot_ids": dict(evo_raw.get("last_data_snapshot_ids") or {}),
        }
        self._running: bool = False
        self._active_run: dict[str, Any] | None = None
        self._latest_report: dict[str, Any] | None = saved_state.get("latest_report") if isinstance(saved_state.get("latest_report"), dict) else None
        self._history: list[dict[str, Any]] = list(saved_state.get("history") or [])[-20:]
        self._next_auto_ts: float = 0.0
        # 启动时立即对历史账本执行 Fail-Closed 退化旧冠军重审清理（保留全部原始备份不删历史）
        self.audit_legacy_champions(persist=self.evolution_path.exists())

    def audit_legacy_champions(self, *, persist: bool = True) -> dict[str, Any]:
        """对 ai_evolution_ledger.json 中的历史冠军执行 Fail-Closed 审查，退位所有退化旧冠军并完整备份留痕。"""
        with self._lock:
            champs = dict(self._evolution.get("champions") or {})
            audit = audit_legacy_champions_fail_closed(champs)
            dethroned = list(audit.get("dethroned_records") or [])
            if dethroned:
                self._evolution["champions"] = dict(audit.get("kept_champions") or {})
                existing_hist = list(self._evolution.get("dethroned_legacy_champions") or [])
                seen_keys = {
                    (
                        str(r.get("key") or ""),
                        str((r.get("original_record") or {}).get("fingerprint") or ""),
                        str((r.get("original_record") or {}).get("promoted_utc") or ""),
                    )
                    for r in existing_hist
                    if isinstance(r, Mapping)
                }
                for rec in dethroned:
                    orig = rec.get("original_record") if isinstance(rec.get("original_record"), Mapping) else {}
                    sig = (
                        str(rec.get("key") or ""),
                        str(orig.get("fingerprint") or ""),
                        str(orig.get("promoted_utc") or ""),
                    )
                    if sig not in seen_keys:
                        existing_hist.append(rec)
                        seen_keys.add(sig)
                self._evolution["dethroned_legacy_champions"] = existing_hist[-100:]
                self._evolution["dethroned_degenerate_incumbent"] = True
                if persist:
                    try:
                        atomic_write_json(self.evolution_path, self._evolution)
                    except Exception:
                        pass
            return audit

    # ------------------------------------------------------------------
    # 配置持久化与更新
    # ------------------------------------------------------------------
    def _default_config(self) -> dict[str, Any]:
        return {
            "auto_enabled": False,
            "market_mode": "tradfi",  # tradfi | crypto | both | tradfi_50 | crypto_broad
            "interval": "1h",
            "tradfi_market_pool": "tradfi_50",  # tradfi | tradfi_50
            "tradfi_interval": "1d",  # 5m | 15m | 1h | 4h | 1d
            "crypto_market_pool": "crypto_broad",  # crypto | crypto_broad
            "crypto_interval": "1h",  # 5m | 15m | 1h | 4h | 1d
            "limit": 4500,
            "cycle_minutes": 60,
            "auto_sync_if_stale": True,
            "use_llm": True,
            "auto_propose_if_pass": True,
            "allow_factor_incubation": True,
            "auto_shadow_sync": False,
            "cross_asset_hard_gate": True,
        }

    def _load_config(self) -> dict[str, Any]:
        cfg = self._default_config()
        raw = safe_read_json(self.config_path, default={})
        if isinstance(raw, dict):
            for k in cfg:
                if k in raw:
                    cfg[k] = raw[k]
        return cfg

    def update_config(self, patch: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cfg = dict(self._config)
            if "auto_enabled" in patch:
                cfg["auto_enabled"] = bool(patch["auto_enabled"])
            if "market_mode" in patch:
                mm = str(patch["market_mode"] or "tradfi").strip().lower()
                cfg["market_mode"] = mm if mm in {"tradfi", "tradfi_50", "crypto", "crypto_broad", "both"} else "tradfi"
            if "interval" in patch:
                iv = str(patch["interval"] or "1h").strip().lower()
                cfg["interval"] = iv if iv in {"5m", "15m", "1h", "4h", "1d"} else "1h"
            if "tradfi_market_pool" in patch:
                tp = str(patch["tradfi_market_pool"] or "tradfi_50").strip().lower()
                cfg["tradfi_market_pool"] = tp if tp in {"tradfi", "tradfi_50"} else "tradfi_50"
            if "tradfi_interval" in patch:
                tiv = str(patch["tradfi_interval"] or "1d").strip().lower()
                cfg["tradfi_interval"] = tiv if tiv in {"5m", "15m", "1h", "4h", "1d"} else "1d"
            if "crypto_market_pool" in patch:
                cp = str(patch["crypto_market_pool"] or "crypto_broad").strip().lower()
                cfg["crypto_market_pool"] = cp if cp in {"crypto", "crypto_broad"} else "crypto_broad"
            if "crypto_interval" in patch:
                civ = str(patch["crypto_interval"] or "1h").strip().lower()
                cfg["crypto_interval"] = civ if civ in {"5m", "15m", "1h", "4h", "1d"} else "1h"
            if "limit" in patch:
                try:
                    cfg["limit"] = max(500, min(5000, int(patch["limit"])))
                except (TypeError, ValueError):
                    pass
            if "cycle_minutes" in patch:
                try:
                    cfg["cycle_minutes"] = max(10, min(1440, int(patch["cycle_minutes"])))
                except (TypeError, ValueError):
                    pass
            if "auto_sync_if_stale" in patch:
                cfg["auto_sync_if_stale"] = bool(patch["auto_sync_if_stale"])
            if "use_llm" in patch:
                cfg["use_llm"] = bool(patch["use_llm"])
            if "auto_propose_if_pass" in patch:
                cfg["auto_propose_if_pass"] = bool(patch["auto_propose_if_pass"])
            if "allow_factor_incubation" in patch:
                cfg["allow_factor_incubation"] = bool(patch["allow_factor_incubation"])
            if "auto_shadow_sync" in patch:
                cfg["auto_shadow_sync"] = bool(patch["auto_shadow_sync"])
            if "cross_asset_hard_gate" in patch:
                cfg["cross_asset_hard_gate"] = bool(patch["cross_asset_hard_gate"])
            self._config = cfg
            if cfg["auto_enabled"]:
                self._next_auto_ts = time.time() + cfg["cycle_minutes"] * 60.0
                self.start_daemon()
            else:
                self._next_auto_ts = 0.0
            atomic_write_json(self.config_path, cfg)
            return dict(cfg)

    def _save_state(self) -> None:
        with self._lock:
            payload = {
                "updated_utc": _utc_now_iso(),
                "latest_report": copy.deepcopy(self._latest_report),
                "history": copy.deepcopy(self._history[-20:]),
            }
            evo_snapshot = copy.deepcopy(self._evolution)
        try:
            atomic_write_json(self.state_path, payload)
            atomic_write_json(self.evolution_path, evo_snapshot)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # 7×24 守护巡航线程
    # ------------------------------------------------------------------
    def start_daemon(self) -> None:
        with self._lock:
            if self._daemon_thread is not None and self._daemon_thread.is_alive():
                return
            self._stop_evt.clear()
            t = threading.Thread(target=self._daemon_loop, name="pq-research-ai-dispatcher", daemon=True)
            self._daemon_thread = t
            t.start()

    def stop_daemon(self) -> None:
        self._stop_evt.set()

    def _daemon_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                with self._lock:
                    enabled = bool(self._config.get("auto_enabled", False))
                    cycle_sec = max(600.0, float(self._config.get("cycle_minutes", 60)) * 60.0)
                    busy = self._running
                    due = enabled and (not busy) and (self._next_auto_ts <= 0.0 or time.time() >= self._next_auto_ts)
                if due:
                    self.run_cycle_sync(trigger="scheduled_autopilot")
                    with self._lock:
                        self._next_auto_ts = time.time() + cycle_sec
            except Exception:
                pass
            self._stop_evt.wait(10.0)

    # ------------------------------------------------------------------
    # 状态快照（供前端实时 1.5s 轮询）
    # ------------------------------------------------------------------
    def get_status(self) -> dict[str, Any]:
        edfs_status: dict[str, Any] = {}
        try:
            from quant_system.research_os.edfs import create_default_edfs_scheduler

            edfs_status = create_default_edfs_scheduler().get_status()
        except Exception:
            edfs_status = {}
        with self._lock:
            cfg = dict(self._config)
            active = dict(self._active_run) if self._active_run else None
            latest = dict(self._latest_report) if self._latest_report else None
            hist = list(self._history[-12:])
            next_in_sec = max(0, int(self._next_auto_ts - time.time())) if (cfg.get("auto_enabled") and self._next_auto_ts > 0) else None
            return {
                "ok": True,
                "running": self._running,
                "config": cfg,
                "next_auto_in_sec": next_in_sec,
                "active_run": active,
                "latest_report": latest,
                "evolution": dict(self._evolution),
                "asymmetric": self.asymmetric_scheduler.get_snapshot(),
                "edfs": edfs_status,
                "history": list(reversed(hist)),
            }

    def get_asymmetric_snapshot(self) -> dict[str, Any]:
        return self.asymmetric_scheduler.get_snapshot()

    def apply_asymmetric_factor_action(self, factor_id: str, action: str) -> tuple[int, dict[str, Any]]:
        return self.asymmetric_scheduler.apply_manual_action(factor_id, action)

    # ------------------------------------------------------------------
    # 异步触发 & 同步执行 7 阶段全自动闭环
    # ------------------------------------------------------------------
    def _resolve_domain_profile(
        self,
        *,
        market_mode: str,
        interval_override: str | None,
        trigger: str,
    ) -> tuple[str, str, str]:
        """解析本轮域级战场与周期（both 模式偶数代走美股宽池×日频，奇数代走加密宽池×小时频）。

        返回: (primary_market, db_market, resolved_interval)
        """
        valid_ivs = {"5m", "15m", "1h", "4h", "1d"}
        explicit_iv = str(interval_override).strip().lower() if interval_override else ""
        has_explicit_iv = explicit_iv in valid_ivs
        with self._lock:
            gen_cursor = int(self._evolution.get("generation", 0))
            cfg = dict(self._config)

        if market_mode == "both":
            if gen_cursor % 2 == 1:
                cp = str(cfg.get("crypto_market_pool") or "crypto_broad").strip().lower()
                primary_market = cp if cp in {"crypto", "crypto_broad"} else "crypto_broad"
                civ = str(cfg.get("crypto_interval") or "1h").strip().lower()
                domain_iv = civ if civ in valid_ivs else "1h"
            else:
                tp = str(cfg.get("tradfi_market_pool") or "tradfi_50").strip().lower()
                primary_market = tp if tp in {"tradfi", "tradfi_50"} else "tradfi_50"
                tiv = str(cfg.get("tradfi_interval") or "1d").strip().lower()
                domain_iv = tiv if tiv in valid_ivs else "1d"
            resolved_iv = (
                explicit_iv
                if (has_explicit_iv and str(trigger) != "scheduled_autopilot")
                else domain_iv
            )
        else:
            if market_mode == "crypto_broad":
                primary_market = "crypto_broad"
            elif market_mode == "crypto":
                primary_market = "crypto"
            elif market_mode == "tradfi_50":
                primary_market = "tradfi_50"
            else:
                primary_market = "tradfi"
            cfg_iv = str(cfg.get("interval") or "1h").strip().lower()
            resolved_iv = explicit_iv if has_explicit_iv else (cfg_iv if cfg_iv in valid_ivs else "1h")

        db_market = "crypto" if primary_market in {"crypto", "crypto_broad"} else "tradfi"
        return primary_market, db_market, resolved_iv

    def run_now_async(
        self,
        *,
        market: str | None = None,
        interval: str | None = None,
        force_sync: bool = False,
        use_llm: bool | None = None,
        trigger: str = "manual_one_click",
    ) -> dict[str, Any]:
        already_run_id: str | None = None
        with self._lock:
            if self._running and self._active_run is not None:
                already_run_id = str(self._active_run["run_id"])
            else:
                run_id = f"ros-auto-{uuid.uuid4().hex[:8]}"
                mkt_mode = market or str(self._config.get("market_mode", "tradfi"))
                _pm, _dbm, resolved_iv = self._resolve_domain_profile(
                    market_mode=mkt_mode,
                    interval_override=interval,
                    trigger=trigger,
                )
                self._running = True
                self._active_run = self._init_run_skeleton(
                    run_id=run_id,
                    market=mkt_mode,
                    interval=resolved_iv,
                    trigger=trigger,
                )
        if already_run_id is not None:
            return {
                "ok": True,
                "already_running": True,
                "run_id": already_run_id,
                "status": self.get_status(),
            }

        def _worker() -> None:
            err_msg = ""
            try:
                self._execute_cycle_internal(
                    run_id=run_id,
                    market_mode=mkt_mode,
                    interval=interval,
                    force_sync=force_sync,
                    use_llm=bool(self._config.get("use_llm", True)) if use_llm is None else bool(use_llm),
                    trigger=trigger,
                )
            except Exception as exc:
                err_msg = f"{type(exc).__name__}: {exc}"
            finally:
                with self._lock:
                    if self._active_run and not self._active_run.get("finished_utc"):
                        self._active_run["finished_utc"] = _utc_now_iso()
                        self._active_run["status"] = "failed"
                        if err_msg:
                            self._active_run["error"] = err_msg
                        for st in self._active_run.get("stages") or []:
                            if st.get("status") == "running":
                                st["status"] = "failed"
                                st["summary_cn"] = f"执行失败：{err_msg or 'unknown_error'}"
                    self._running = False

        t = threading.Thread(target=_worker, name=f"pq-ros-run-{run_id}", daemon=True)
        self._worker_thread = t
        t.start()
        return {"ok": True, "already_running": False, "run_id": run_id, "status": self.get_status()}

    def run_cycle_sync(
        self,
        *,
        market: str | None = None,
        interval: str | None = None,
        force_sync: bool = False,
        use_llm: bool | None = None,
        trigger: str = "sync_call",
    ) -> dict[str, Any]:
        with self._lock:
            if self._running and self._active_run is not None:
                return {"ok": False, "error": "LLM大模型中央调度台正在执行中，请稍候完成当前轮次"}
            run_id = f"ros-auto-{uuid.uuid4().hex[:8]}"
            mkt_mode = market or str(self._config.get("market_mode", "tradfi"))
            _pm, _dbm, resolved_iv = self._resolve_domain_profile(
                market_mode=mkt_mode,
                interval_override=interval,
                trigger=trigger,
            )
            self._running = True
            self._active_run = self._init_run_skeleton(run_id=run_id, market=mkt_mode, interval=resolved_iv, trigger=trigger)
        err_msg = ""
        try:
            return self._execute_cycle_internal(
                run_id=run_id,
                market_mode=mkt_mode,
                interval=interval,
                force_sync=force_sync,
                use_llm=bool(self._config.get("use_llm", True)) if use_llm is None else bool(use_llm),
                trigger=trigger,
            )
        except Exception as exc:
            err_msg = f"{type(exc).__name__}: {exc}"
            raise
        finally:
            with self._lock:
                if self._active_run and not self._active_run.get("finished_utc"):
                    self._active_run["finished_utc"] = _utc_now_iso()
                    self._active_run["status"] = "failed"
                    if err_msg:
                        self._active_run["error"] = err_msg
                    for st in self._active_run.get("stages") or []:
                        if st.get("status") == "running":
                            st["status"] = "failed"
                            st["summary_cn"] = f"执行失败：{err_msg or 'unknown_error'}"
                self._running = False

    def _init_run_skeleton(self, *, run_id: str, market: str, interval: str, trigger: str) -> dict[str, Any]:
        return {
            "run_id": run_id,
            "trigger": trigger,
            "market_mode": market,
            "interval": interval,
            "started_utc": _utc_now_iso(),
            "finished_utc": "",
            "elapsed_sec": 0.0,
            "current_stage": STAGE_SPECS[0][0],
            "stages": [
                {"id": sid, "label_cn": lbl, "status": "pending", "elapsed_ms": 0, "summary_cn": "排队等待中…"}
                for sid, lbl in STAGE_SPECS
            ],
        }

    def _set_stage(self, stage_id: str, status: str, summary_cn: str, elapsed_ms: int = 0) -> None:
        with self._lock:
            if not self._active_run:
                return
            self._active_run["current_stage"] = stage_id
            for st in self._active_run["stages"]:
                if st["id"] == stage_id:
                    st["status"] = status
                    st["summary_cn"] = summary_cn
                    if elapsed_ms > 0:
                        st["elapsed_ms"] = elapsed_ms
                    break

    @staticmethod
    def _build_panel_snapshot_id(db_market: str, interval: str, panel: dict[str, list[dict[str, Any]]]) -> str:
        """基于完整对齐面板构造可复现 16 位 SHA-256 数据快照指纹。"""
        snap_desc = {
            "market": db_market,
            "interval": interval,
            "symbols": [
                (
                    sym,
                    len(rows),
                    int(rows[0].get("t") or 0) if rows else 0,
                    int(rows[-1].get("t") or 0) if rows else 0,
                )
                for sym, rows in sorted(panel.items())
            ],
        }
        return hashlib.sha256(
            json.dumps(snap_desc, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()[:16]

    @staticmethod
    def _record_stage_warning(
        warnings_sink: list[dict[str, str]],
        stage: str,
        err: Exception | str,
    ) -> None:
        """统一收集结构化阶段告警（替代静默 except pass），供前端与审计日志观测。"""
        warnings_sink.append({
            "stage": str(stage),
            "message": str(err)[:240],
        })

    def _run_stage1_warehouse(
        self,
        *,
        market_mode: str,
        primary_market: str,
        db_market: str,
        anchor_sym: str,
        interval: str,
        limit: int,
        force_sync: bool,
        auto_sync: bool,
        stage_warnings: list[dict[str, str]],
    ) -> dict[str, Any]:
        """Stage 1: 富数据仓自检、按需补仓、快照指纹与数据完整性体检。"""
        s1_t0 = time.time()
        self._set_stage("warehouse", "running", f"巡检 {primary_market.upper()} DuckDB 富数据仓…")
        synced_flag = False
        wh_status = get_warehouse_status(market=db_market, interval=interval, db_path=self.warehouse_path)
        ds_list = wh_status.get("datasets") or []
        l2_plus_cnt = sum(
            1 for d in ds_list if str(d.get("richness_level") or "") in {"L2_REAL_ORDERFLOW", "L3_FULL_MICROSTRUCTURE"}
        )
        min_needed = 20 if primary_market == "tradfi_50" else (16 if primary_market == "crypto_broad" else 4)
        need_sync = force_sync or (auto_sync and l2_plus_cnt < min_needed)

        if need_sync:
            try:
                sync_res = run_warehouse_sync_service(
                    market=primary_market,
                    interval=interval,
                    target_bars=max(3000, limit),
                    include_derivatives=True,
                    warehouse_path=self.warehouse_path,
                )
                synced_flag = bool(sync_res.get("ok"))
                if market_mode == "both":
                    opp_pool = (
                        str(self._config.get("crypto_market_pool") or "crypto_broad")
                        if db_market == "tradfi"
                        else str(self._config.get("tradfi_market_pool") or "tradfi_50")
                    )
                    opp_iv = (
                        str(self._config.get("crypto_interval") or "1h")
                        if db_market == "tradfi"
                        else str(self._config.get("tradfi_interval") or "1d")
                    )
                    run_warehouse_sync_service(
                        market=opp_pool,
                        interval=opp_iv,
                        target_bars=max(3000, limit),
                        include_derivatives=True,
                        warehouse_path=self.warehouse_path,
                    )
            except Exception as exc:  # noqa: BLE001
                synced_flag = False
                self._record_stage_warning(stage_warnings, "warehouse_sync", exc)

        effective_primary_market = primary_market
        pool_fallback = False
        if primary_market in {"tradfi_50", "crypto_broad"}:
            broad_panel, broad_meta = resolve_universe_panel(
                market=primary_market,
                interval=interval,
                limit=limit,
                warehouse_path=self.warehouse_path,
                allow_synthetic_fallback=False,
            )
            # 区分 both 自动解耦路由（按宽池门槛 20/16 不足即回退核心池）与显式指定宽池（仓内 >=4 有效标的即保留显式池标识）
            fallback_threshold = min_needed if market_mode == "both" else 4
            if len(broad_panel) >= fallback_threshold:
                panel, panel_meta = broad_panel, broad_meta
            else:
                fallback_market = "tradfi" if primary_market == "tradfi_50" else "crypto"
                effective_primary_market = fallback_market
                pool_fallback = True
                self._record_stage_warning(
                    stage_warnings,
                    "warehouse_pool_fallback",
                    f"{primary_market} ({interval}) 仓内可用标的仅 {len(broad_panel)} 只（低于最低门槛 {fallback_threshold} 只），已安全回退至 {fallback_market} 核心池",
                )
                panel, panel_meta = resolve_universe_panel(
                    market=effective_primary_market,
                    interval=interval,
                    limit=limit,
                    warehouse_path=self.warehouse_path,
                )
        else:
            panel, panel_meta = resolve_universe_panel(
                market=effective_primary_market,
                interval=interval,
                limit=limit,
                warehouse_path=self.warehouse_path,
            )
        data_snapshot_id = self._build_panel_snapshot_id(db_market, interval, panel)
        rich_info = panel_meta.get("richness") or {}
        anchor_bars, anchor_meta = resolve_research_candles(
            market=effective_primary_market,
            symbol=anchor_sym,
            interval=interval,
            limit=limit,
            candles_override=panel.get(anchor_sym),
            warehouse_path=self.warehouse_path,
        )
        s1_ms = int((time.time() - s1_t0) * 1000)
        synthetic_data = bool(panel_meta.get("is_synthetic_fallback"))
        integrity_audit = audit_panel_data_integrity(
            panel,
            market=db_market,
            interval=interval,
            db_path=(self.warehouse_path if (not synthetic_data and isinstance(self.warehouse_path, Path)) else None),
        )
        return {
            "synced_flag": synced_flag,
            "effective_primary_market": effective_primary_market,
            "pool_fallback": pool_fallback,
            "panel": panel,
            "panel_meta": panel_meta,
            "data_snapshot_id": data_snapshot_id,
            "rich_info": rich_info,
            "anchor_bars": anchor_bars,
            "anchor_meta": anchor_meta,
            "s1_ms": s1_ms,
            "synthetic_data": synthetic_data,
            "integrity_audit": integrity_audit,
        }

    def _execute_cycle_internal(
        self,
        *,
        run_id: str,
        market_mode: str,
        interval: str | None,
        force_sync: bool,
        use_llm: bool,
        trigger: str,
    ) -> dict[str, Any]:
        t_start = time.time()
        stage_warnings: list[dict[str, str]] = []
        limit = int(self._config.get("limit", 1500))
        auto_sync = bool(self._config.get("auto_sync_if_stale", True))
        auto_propose = bool(self._config.get("auto_propose_if_pass", True))

        # 若选择 both，按进化代数在美股域（默认 tradfi_50×1d）与加密域（默认 crypto_broad×1h）解耦交替深度进化
        requested_primary_market, db_market, resolved_interval = self._resolve_domain_profile(
            market_mode=market_mode,
            interval_override=interval,
            trigger=trigger,
        )
        interval = resolved_interval
        primary_market = requested_primary_market
        anchor_sym = "BTCUSDT" if db_market == "crypto" else "SPY"

        # --------------------------------------------------------------
        # Stage 1: 富数据仓自检与按需补仓（独立阶段方法）
        # --------------------------------------------------------------
        s1 = self._run_stage1_warehouse(
            market_mode=market_mode,
            primary_market=primary_market,
            db_market=db_market,
            anchor_sym=anchor_sym,
            interval=interval,
            limit=limit,
            force_sync=force_sync,
            auto_sync=auto_sync,
            stage_warnings=stage_warnings,
        )
        primary_market = str(s1.get("effective_primary_market") or primary_market)
        pool_fallback = bool(s1.get("pool_fallback", False))
        resolved_domain_profile = {
            "primary_market": primary_market,
            "db_market": db_market,
            "interval": interval,
            "requested_market": requested_primary_market,
            "pool_fallback": pool_fallback,
        }
        synced_flag = s1["synced_flag"]
        panel = s1["panel"]
        panel_meta = s1["panel_meta"]
        data_snapshot_id = s1["data_snapshot_id"]
        rich_info = s1["rich_info"]
        anchor_bars = s1["anchor_bars"]
        s1_ms = s1["s1_ms"]
        synthetic_data = s1["synthetic_data"]
        integrity_audit = s1["integrity_audit"]
        self._set_stage(
            "warehouse",
            "done",
            f"{rich_info.get('level', 'L1')} · {len(panel)} 标的 × {rich_info.get('bar_count', len(anchor_bars))} 根"
            + (" (已自动补仓)" if synced_flag else " (仓内已达标直读)")
            + (" · 合成演示数据（不参与冠军晋级）" if synthetic_data else ""),
            s1_ms,
        )

        # --------------------------------------------------------------
        # Stage 2: 截面 × 动量 6 因子单次全量赛马（严格按 80% 样本内排序选领跑，绝不偷看 OOS）
        # --------------------------------------------------------------
        s2_t0 = time.time()
        self._set_stage("cross_sectional", "running", "一次全量计算 6 大截面与动量因子 (严格 80% 样本内定向与选优)…")
        best_cs: dict[str, Any] = {}
        cs_board: list[dict[str, Any]] = []
        cs_error: str | None = None
        try:
            base_cs = run_cross_sectional_momentum_analysis(
                panel,
                factor_id="csmom_vol_adj",
                forward_horizon=8,
                interval=interval,
                market=db_market,
            )
            if base_cs.get("ok"):
                best_cs = base_cs
                base_sm = base_cs.get("summary") or {}
                for row in base_cs.get("leaderboard") or []:
                    fid_row = str(row.get("id") or "csmom_vol_adj")
                    cs_board.append({
                        "factor_id": fid_row,
                        "name_cn": str(row.get("name_cn") or fid_row),
                        "name_en": str(row.get("name_en") or fid_row),
                        "applicable": bool(row.get("applicable", True)),
                        "direction": str(row.get("direction") or "momentum"),
                        "is_ic": float(row.get("is_mean_ic") or 0.0),
                        "is_icir": float(row.get("is_icir") or 0.0),
                        "is_t": float(row["is_t_stat"]) if row.get("is_t_stat") is not None else 0.0,
                        "is_t_valid": bool(row.get("is_t_stat_valid", True)),
                        "oos_ic": float(row.get("oos_mean_ic") or 0.0),
                        "oos_icir": float(row.get("oos_icir") or 0.0),
                        "oos_t": float(row["oos_t_stat"]) if row.get("oos_t_stat") is not None else 0.0,
                        "oos_t_valid": bool(row.get("oos_t_stat_valid", True)),
                        "cs_cta_ret_pct": float(base_sm.get("cta_top_total_ret_pct", 0.0)) if fid_row == "csmom_vol_adj" else None,
                    })
                cs_board.sort(
                    key=lambda x: (bool(x.get("applicable", True)), float(x.get("is_icir", 0.0)), float(x.get("is_ic", 0.0))),
                    reverse=True,
                )
                if cs_board and cs_board[0]["factor_id"] != "csmom_vol_adj":
                    lead_res = run_cross_sectional_momentum_analysis(
                        panel,
                        factor_id=cs_board[0]["factor_id"],
                        forward_horizon=8,
                        interval=interval,
                        market=db_market,
                    )
                    if lead_res.get("ok"):
                        best_cs = lead_res
                        lead_sm = lead_res.get("summary") or {}
                        cs_board[0]["cs_cta_ret_pct"] = float(lead_sm.get("cta_top_total_ret_pct", 0.0))
            else:
                cs_error = str(base_cs.get("error") or "cross_sectional_not_ok")
        except Exception as err:
            cs_error = f"{type(err).__name__}: {err}"
        cs_leader = cs_board[0] if cs_board else {"factor_id": "csmom_vol_adj", "name_cn": "波动率调节截面动量", "is_ic": 0.0, "oos_ic": 0.0, "oos_t": 0.0}
        top_longs = [x["symbol"] for x in (best_cs.get("latest_ranking") or [])[:3]]
        s2_ms = int((time.time() - s2_t0) * 1000)
        if cs_error and not cs_board:
            self._set_stage(
                "cross_sectional",
                "error",
                f"截面分析异常：{cs_error}",
                s2_ms,
            )
        else:
            self._set_stage(
                "cross_sectional",
                "done",
                f"领跑：{cs_leader['name_cn']} (IS IC {cs_leader.get('is_ic', 0):+.4f} → OOS IC {cs_leader['oos_ic']:+.4f} · T={cs_leader.get('oos_t', 0.0):+.2f}) · 强势 {', '.join(top_longs) or anchor_sym}",
                s2_ms,
            )

        # --------------------------------------------------------------
        # Stage 3: 高频 Footprint & 价值区偏移扫雷
        # --------------------------------------------------------------
        s3_t0 = time.time()
        self._set_stage("footprint", "running", f"扫描 {anchor_sym} 高频 Footprint 与价值区偏移…")
        try:
            fp_res = run_footprint_service(
                symbol=anchor_sym,
                limit=3000,
                num_bars=16,
                force_fetch=False,
                warehouse_path=self.warehouse_path,
            )
        except Exception as err:
            fp_res = {"ok": False, "error": str(err)}
        vm = fp_res.get("va_migration") or {}
        sweeps = fp_res.get("stop_sweeps") or []
        s3_ms = int((time.time() - s3_t0) * 1000)
        if fp_res.get("ok"):
            self._set_stage(
                "footprint",
                "done",
                f"{anchor_sym}：{vm.get('label_cn', '均衡')} (POC {vm.get('poc_shift_bps', 0):+.1f}bp · 扫单 {len(sweeps)} 处)",
                s3_ms,
            )
        else:
            self._set_stage("footprint", "warn", f"{anchor_sym} Footprint 降级跳过", s3_ms)

        # --------------------------------------------------------------
        # Stage 4: 不公平（非均匀择优）因子自进化调度 + 树评估去重 + 受控孵化新因子
        # --------------------------------------------------------------
        # Stage 4: 动态不公平 4 梯队因子进化 2.0（体制分槽防误杀 + 置信度收缩 + 多标的联合体检 + AI 受控孵化）
        # --------------------------------------------------------------
        # 严守 80/20 因果边界：Stage 5 HMM 仅在 80% 样本内拟合（train_end=oos_split, causal_only=True），
        # 喂给 Stage 4 / Stage 6 的体制与高波缩放严格取自 IS 截止点 oos_split-1，禁止任何 OOS 期末信息反喂！
        # 统一按交易面板时间切分。锚点停牌或晚上市时，不能简单按其自身行数取八成。
        aligned = _align_universe_panel(panel)
        if not aligned.get("ok"):
            raise ValueError("研究面板无可验证的统一时间轴")
        cutoff = int(aligned["ts"][int(aligned["T"] * 0.8)])
        anchor_bars = sorted(anchor_bars, key=lambda b: b["t"])
        n_anchor = len(anchor_bars)
        oos_split = sum(b["t"] < cutoff for b in anchor_bars)
        if not 24 <= oos_split < n_anchor:
            raise ValueError("研究锚点缺少独立的训练和验证区间")
        is_anchor_bars = list(anchor_bars[:oos_split])

        s5_pre_t0 = time.time()
        hmm_res = fit_hmm_regimes(
            anchor_bars, interval=interval, market=db_market, train_end=oos_split, causal_only=True,
        )
        hmm_regimes = list(hmm_res.get("regimes") or [])
        hmm_posteriors = list(hmm_res.get("posteriors") or [])
        if not hmm_res.get("ok") or min(len(hmm_regimes), len(hmm_posteriors)) < oos_split:
            raise ValueError("训练末端缺少因果状态，禁止用期末状态代替")
        cur_regime = str(hmm_regimes[oos_split - 1])
        hmm_prob_val = float(hmm_posteriors[oos_split - 1][cur_regime])
        reg_meta = REGIME_META.get(cur_regime, REGIME_META["range"])
        rec_hv_scale = 0.25 if cur_regime == "high_vol" else (0.35 if cur_regime == "trend_down" else 0.45)
        s5_pre_ms = int((time.time() - s5_pre_t0) * 1000)

        s4_t0 = time.time()
        self._set_stage("factor_tree", "running", "执行动态不公平 4 梯队因子进化（含 LLM 现场造 AST 候选公式 → 纯数学冷酷验毒）…")
        saved_existing = list_saved_factor_runs(self.saved_runs_path)
        allow_inc = bool(self._config.get("allow_factor_incubation", True))

        # 闭环 ①：真正调用 LLM 结合当前 HMM 体制与历史淘汰教训现造 AST 候选因子，再送入纯数学 PSI + 相关性 + 80% IS 验毒机
        llm_mining_res: dict[str, Any] = {"ok": False, "mode": "skipped", "blueprints": [], "rejected": 0}
        extra_llm_blueprints: list[dict[str, Any]] = []
        if use_llm and allow_inc and not synthetic_data:
            try:
                from quant_system.research_os.llm_analyst import propose_llm_factor_blueprints

                prev_asym = self.asymmetric_scheduler.get_snapshot()
                prev_factors = list(prev_asym.get("factors") or [])
                existing_fmls = [str(x.get("formula") or "") for x in prev_factors if x.get("formula")]
                elite_fmls = [
                    str(x.get("formula") or "")
                    for x in prev_factors
                    if str(x.get("tier") or "") == "elite" and x.get("formula")
                ]
                prev_autopsy = list(prev_asym.get("autopsy_reports") or [])[-12:]
                prev_graveyard_hashes = list(prev_asym.get("graveyard_hashes") or [])
                pruned_ctx = [
                    {
                        "id": x.get("id"),
                        "tier": x.get("tier"),
                        "is_rank_ic": x.get("is_rank_ic"),
                        "psi": x.get("psi_median"),
                        "reason": x.get("reason_cn"),
                    }
                    for x in prev_factors
                    if str(x.get("tier") or "") in {"pruned", "probation"}
                ]
                llm_mining_res = propose_llm_factor_blueprints(
                    market=primary_market,
                    interval=interval,
                    current_regime=cur_regime,
                    existing_formulas=existing_fmls,
                    pruned_summary=pruned_ctx,
                    max_candidates=3,
                    runtime_config_path=self.runtime_config_path,
                    secrets_path=self.secrets_path,
                    use_llm=use_llm,
                    autopsy_reports=prev_autopsy,
                    elite_formulas=elite_fmls,
                    graveyard_hashes=prev_graveyard_hashes,
                )
                extra_llm_blueprints = list(llm_mining_res.get("blueprints") or [])
            except Exception as exc:  # noqa: BLE001
                self._record_stage_warning(stage_warnings, "llm_factor_mining", exc)

        asymmetric_res = self.asymmetric_scheduler.run_asymmetric_cycle(
            is_anchor_bars,
            training_only=True,
            saved_factors=saved_existing,
            forward_horizon=4,
            interval=interval,
            allow_incubation=allow_inc,
            max_incubate=2,
            extra_candidate_blueprints=extra_llm_blueprints or None,
            current_regime=cur_regime,
            panel={sym: [b for b in bars if b["t"] < cutoff] for sym, bars in panel.items()},
            market=db_market,
            regime_seq_is=hmm_regimes[:oos_split] if hmm_regimes else None,
            fee_bps=5.0,
        )
        factor_round_trials = float(asymmetric_res.get("round_trials_evaluated") or 0.0)
        asymmetric_res["llm_factor_mining"] = {
            "mode": llm_mining_res.get("mode", "skipped"),
            "model": llm_mining_res.get("model", ""),
            "proposed_count": len(extra_llm_blueprints),
            "rejected_syntax_count": int(llm_mining_res.get("rejected", 0)),
        }
        elite_factors = list(asymmetric_res.get("elite_factors") or [])
        dyn_tel = asymmetric_res.get("dynamic_telemetry") or {}
        dyn_blend_w = float(dyn_tel.get("recommended_elite_blend", 0.28))
        # 树评估、相关性去重与自动保存严格限定在 80% IS 窗口内，彻底杜绝跨代 OOS 泄漏
        tree_res = evaluate_factor_library_with_tree(is_anchor_bars, forward_horizon=4, n_splits=4)
        ranking = tree_res.get("ranking") or [] if tree_res.get("ok") else []
        top_formulas = [e["formula"] for e in elite_factors] + [r["formula"] for r in ranking[:4] if r["formula"] not in {e["formula"] for e in elite_factors}]
        top_formulas = top_formulas[:6]
        kept_formulas: list[str] = []
        pruned_pairs: int = 0
        if len(top_formulas) >= 2:
            corr_res = compute_factor_correlation_matrix(is_anchor_bars, top_formulas)
            red = corr_res.get("redundant_pairs") or [] if corr_res.get("ok") else []
            pruned_pairs = len(red)
            drop_set = {
                str(p.get("b_formula") or p.get("b") or "").strip()
                for p in red
                if isinstance(p, dict) and (p.get("b_formula") or p.get("b"))
            }
            kept_formulas = [f for f in top_formulas if f not in drop_set]
        else:
            kept_formulas = top_formulas

        best_factor_eval: dict[str, Any] = {}
        auto_saved_count = 0
        if kept_formulas:
            best_factor_eval = evaluate_factor_expression(
                is_anchor_bars,
                kept_formulas[0],
                forward_horizon=4,
                interval=interval,
                market=db_market,
            )
            if best_factor_eval.get("ok"):
                comp = best_factor_eval.get("compass") or {}
                if float(comp.get("score") or 0.0) >= 55.0:
                    existing = list_saved_factor_runs(self.saved_runs_path)
                    already = any(r.get("formula") == kept_formulas[0] and r.get("symbol") == anchor_sym for r in existing)
                    if not already:
                        save_factor_run(
                            {
                                "name": f"[AI精选] {kept_formulas[0][:28]}",
                                "formula": kept_formulas[0],
                                "market": primary_market,
                                "symbol": anchor_sym,
                                "interval": interval,
                                "forward_horizon": 4,
                                "compass_score": comp.get("score", 0.0),
                                "verdict": comp.get("verdict", "moderate"),
                                "verdict_cn": comp.get("verdict_cn", ""),
                                "metrics": best_factor_eval.get("metrics") or {},
                            },
                            path=self.saved_runs_path,
                            lock_path=self.saved_runs_lock,
                        )
                        auto_saved_count = 1

        s4_ms = int((time.time() - s4_t0) * 1000)
        asym_counts = asymmetric_res.get("counts") or {}
        asym_alloc = asymmetric_res.get("budget_allocation") or {}
        self._set_stage(
            "factor_tree",
            "done",
            f"动态不公平 2.0：精英 {asym_counts.get('elite', 0)} 条({asym_alloc.get('elite_pct', 0):.0f}%算力 · 候选权重 {int(round(dyn_blend_w * 100))}%) · "
            + (f"LLM现造 {len(extra_llm_blueprints)} 条送审 · " if extra_llm_blueprints else "")
            + f"体制保底 {dyn_tel.get('dormant_protected_count', 0)} · 淘汰 {asym_counts.get('pruned', 0)}",
            s4_ms,
        )

        # --------------------------------------------------------------
        # Stage 5: HMM 四体制状态诊断与动态风险预算（复用 80% IS 因果拟合结果）
        # --------------------------------------------------------------
        self._set_stage(
            "regime",
            "done",
            f"当前体制(IS因果)：{reg_meta['label_cn']} (置信 {round(float(hmm_prob_val) * 100)}%) · 推荐高波降杠 {rec_hv_scale}",
            max(1, s5_pre_ms),
        )

        # --------------------------------------------------------------
        # Stage 6: 纯数学 CTA 受控配方寻优（固定小网格 + 换手死区 + 多周期滤波；严守 80% 样本内选优 → 20% 硬锁 OOS + 冠军/失败记忆库）
        # --------------------------------------------------------------
        s6_t0 = time.time()
        self._set_stage("cta_opt", "running", "80% 样本内受控配方寻优（固定小网格 + 换手死区 + 多周期滤波，非强化学习）+ 20% 盲测对决冠军…")

        # 美股模式自动读取 OPRA GEX + SEC 另类微结构护城河信号（只读透明）
        alt_overlay: dict[str, Any] = {}
        if db_market == "tradfi":
            try:
                alt_overlay = compute_tradfi_alt_overlay(list(panel.keys())[:8])
            except Exception:
                alt_overlay = {}

        # Stage 6 裁决前再次 Fail-Closed 重审历史旧冠军，确保退化旧冠军绝不占据王座
        legacy_audit_res = self.audit_legacy_champions(persist=False)

        evo_key = f"{primary_market}:{interval}"
        with self._lock:
            cur_champ = self._evolution.get("champions", {}).get(evo_key)
            base_trials = int(self._evolution.get("cumulative_trials") or 0)
            base_eff_trials = float(self._evolution.get("effective_trials") or base_trials)

        # 固定每次可重放的候选池。上次样本外失败只作审计，禁止倒灌为本轮选参条件。
        replay_grid = [r for r in _CTA_RECIPES if _recipe_allowed_for_market(r, db_market)]
        candidates = [dict(r) for r in replay_grid]
        if cur_champ and isinstance(cur_champ.get("recipe"), dict):
            champ_rcp = dict(cur_champ["recipe"])
            if _recipe_allowed_for_market(champ_rcp, db_market) and not any(
                c.get("id") == champ_rcp.get("id") for c in candidates
            ):
                candidates.insert(0, champ_rcp)

        # 闭环 ②：将上一轮 Stage 7 LLM 审稿官提出的受控实验单自动投入本轮 Stage 6 公平验毒赛马
        # （定时后台同快照空转且无新挖因子时暂留待新数据到达再测，避免静态快照重复试参膨胀 cumulative_trials）
        with self._lock:
            last_snaps = dict(self._evolution.get("last_data_snapshot_ids") or {})
            pending_llm_exp = self._evolution.get("pending_llm_experiment")
        same_snapshot_autopilot = (
            str(trigger) == "scheduled_autopilot"
            and bool(data_snapshot_id)
            and last_snaps.get(evo_key) == data_snapshot_id
            and not extra_llm_blueprints
        )
        llm_dir_tested: dict[str, Any] | None = None
        if (
            (not same_snapshot_autopilot)
            and isinstance(pending_llm_exp, dict)
            and pending_llm_exp.get("id")
            and _recipe_allowed_for_market(pending_llm_exp, db_market)
        ):
            llm_cand = dict(pending_llm_exp)
            if not any(c.get("id") == llm_cand.get("id") for c in candidates):
                candidates.insert(0, llm_cand)
                llm_dir_tested = llm_cand

        best_recipe = candidates[0]
        best_cta: dict[str, Any] = {}
        best_is_score = -1e9
        recipe_leaderboard: list[dict[str, Any]] = []
        candidate_return_series: list[tuple[str, np.ndarray]] = []
        is_idle_autopilot_rerun = bool(same_snapshot_autopilot and llm_dir_tested is None)
        # 定时后台循环在底层数据快照未推进且无新 LLM 实验/配方时，不重复刷增 cumulative_trials（防止空转膨胀至数千次锁死 DSR）
        # 非空转时将因子侧实际评估与 Autopsy 修复 1:1 实计入 effective_trials / cumulative_trials
        crypto_pit_wins = None
        if db_market == "crypto":
            try:
                crypto_pit_wins = build_pit_active_windows(
                    load_pit_contract_snapshots(), include_delisted_registry=True
                )
            except Exception:
                crypto_pit_wins = None

        # 跨代候选仅供研究。交易配方只能使用独立训练前缀发现且通过增量审核的因子。
        try:
            incremental = prepare_incremental_audits(
                panel, aligned["ts"][aligned["ts"] < cutoff], replay_grid, db_market, interval, crypto_pit_wins,
            )
        except Exception as exc:
            self._record_stage_warning(stage_warnings, "incremental_audit", type(exc).__name__)
            incremental = dict(status="error", by_recipe={}, trials=0)
        factor_round_trials += incremental["trials"]
        round_trials_cta = 0 if is_idle_autopilot_rerun else (len(candidates) + max(6, len(cs_board)))
        round_trials_factor = 0.0 if is_idle_autopilot_rerun else float(factor_round_trials)
        round_trials = int(round(round_trials_cta + round_trials_factor))
        effective_trials_now = round(base_eff_trials + float(round_trials_cta) + round_trials_factor, 4)
        uniform_n_trials_dsr = max(12, int(math.ceil(max(float(base_trials + round_trials), effective_trials_now))))
        incumbent_id = str(((cur_champ or {}).get("recipe") or {}).get("id") or "")
        incumbent_same_win: dict[str, float] | None = None
        trials_this_round = 0
        for idx_c, rcp in enumerate(candidates):
            try:
                trials_this_round += 1
                eligible = incremental["by_recipe"].get(rcp["id"], {})
                out = run_pure_math_cta_pipeline(
                    panel,
                    market=db_market,
                    interval=interval,
                    w_csmom=float(rcp.get("w_csmom", 0.35)),
                    w_tsmom=float(rcp.get("w_tsmom", 0.35)),
                    w_orderflow=float(rcp.get("w_orderflow", 0.20)),
                    w_oi_fr=float(rcp.get("w_oi_fr", 0.10)),
                    w_carry=float(rcp.get("w_carry", 0.15)),
                    top_k=int(rcp.get("top_k", 3)),
                    rebalance_bars=int(rcp.get("rebalance_bars", 6)),
                    no_trade_band=float(rcp.get("no_trade_band", 0.0)),
                    mtf_trend_filter=bool(rcp.get("mtf_trend_filter", False)),
                    recency_gate=bool(rcp.get("recency_gate", False)),
                    elite_factor_formulas=eligible.get("kept", []),
                    elite_blend_weight=eligible.get("blend", 0.0),
                    allow_short=(db_market == "crypto"),
                    high_vol_scale=rec_hv_scale,
                    n_trials_dsr=uniform_n_trials_dsr,
                    pit_active_windows=crypto_pit_wins,
                    rebalance_mode=str(rcp.get("rebalance_mode", "qp_static")),
                    trend_response_mode=str(rcp.get("trend_response_mode", "tanh")),
                    fast_mode=True,
                )
                if not out.get("ok"):
                    continue
                is_m = out.get("stage_b_in_sample_80") or {}
                oos_m = out.get("stage_b_oos_20") or {}
                extracted_c = _extract_cta_return_series(out, interval=interval, market=db_market)
                if extracted_c["full_returns"].size >= 8:
                    candidate_return_series.append((str(rcp.get("id") or f"cand_{idx_c}"), extracted_c["full_returns"]))
                if incumbent_id and rcp.get("id") == incumbent_id:
                    incumbent_same_win = {
                        "oos_sharpe": float(oos_m.get("sharpe", -9.0)),
                        "oos_max_dd_pct": float(oos_m.get("max_drawdown_pct", 99.0)),
                    }
                # 严格只按 80% 样本内风险调整收益选优（绝不拿 20% OOS 选参防过拟合！）
                is_obj = float(is_m.get("sharpe", -5.0)) - 0.08 * float(is_m.get("max_drawdown_pct", 0.0))
                recipe_leaderboard.append({
                    "id": rcp["id"],
                    "label_cn": rcp["label_cn"],
                    "rebalance_bars": int(rcp.get("rebalance_bars", 6)),
                    "no_trade_band": float(rcp.get("no_trade_band", 0.0)),
                    "mtf_trend_filter": bool(rcp.get("mtf_trend_filter", False)),
                    "n_trials_dsr": uniform_n_trials_dsr,
                    "is_sharpe": float(is_m.get("sharpe", 0.0)),
                    "is_ret_pct": float(is_m.get("total_return_pct", 0.0)),
                    "oos_sharpe": float(oos_m.get("sharpe", 0.0)),
                    "oos_ret_pct": float(oos_m.get("total_return_pct", 0.0)),
                    "oos_dd_pct": float(oos_m.get("max_drawdown_pct", 0.0)),
                })
                if is_obj > best_is_score:
                    best_is_score = is_obj
                    best_recipe = rcp
                    best_cta = out
            except Exception:
                continue

        if llm_dir_tested is not None:
            with self._lock:
                self._evolution["llm_experiments_tested"] = int(self._evolution.get("llm_experiments_tested") or 0) + 1
                self._evolution["pending_llm_experiment"] = None

        cta_oos = best_cta.get("stage_b_oos_20") or {}
        cta_full = best_cta.get("stage_b_hifi_full") or {}
        cta_audit = best_cta.get("oos_audit") or {}
        bridge = best_cta.get("three_tier_bridge") or {}

        # Stage 6 科学四重封王硬门禁：反退化 + 5折 Purged/Embargoed WF & 2x 滑点压测 + M>=4 CPCV/PBO + DSR & HLZ
        best_series_info = _extract_cta_return_series(best_cta, interval=interval, market=db_market)
        oos_ret_arr = best_series_info["oos_returns"]
        oos_pos_arr = best_series_info["oos_positions"]
        oos_turn_arr = best_series_info["oos_turnover"]
        full_ret_arr = best_series_info["full_returns"]
        full_turn_arr = best_series_info["full_turnover"]
        ppy_oos = float(best_series_info["ppy_oos"])
        ppy_full = float(best_series_info["ppy_full"])
        full_stride = int(best_series_info["full_stride"])

        # 门禁 1：反退化硬检（事前因果波动率目标归一化 + 真实持仓/换手活跃交易/暴露>=15%/实现波动率/有意义净收益/合理夏普范围）
        anti_deg_res = check_anti_degeneracy(
            oos_ret_arr,
            position_series=oos_pos_arr,
            turnover_series=oos_turn_arr,
            periods_per_year=ppy_oos,
            target_vol_ann=0.15,
            min_oos_trades=12,
            min_exposure_ratio=0.15,
            min_vol_ratio=0.20,
            min_meaningful_return_pct=0.50,
            max_sane_sharpe=7.95,
        )
        reported_sr = float(cta_oos.get("sharpe", 0.0))
        if (not math.isfinite(reported_sr)) or reported_sr <= 0.0 or abs(reported_sr) >= 7.95:
            if "DEGENERATE_NONPOSITIVE_OR_CAPPED_SHARPE" not in anti_deg_res["reason_codes"]:
                anti_deg_res["reason_codes"] = [*anti_deg_res["reason_codes"], "DEGENERATE_NONPOSITIVE_OR_CAPPED_SHARPE"]
            anti_deg_res["passed"] = False
            anti_deg_res["anti_degeneracy_verified"] = False

        # 既有收益路径的稳定性压测仅用于预筛，不把切片当成重新训练结果。
        purge_wf_bars = max(1, int(math.ceil(8.0 / float(full_stride))))
        embargo_wf_bars = max(4, int(0.01 * max(1, full_ret_arr.size)))
        path_check = evaluate_purged_walk_forward(
            full_ret_arr,
            turnover_series=(
                full_turn_arr
                if (full_turn_arr is not None and full_turn_arr.size == full_ret_arr.size)
                else None
            ),
            n_folds=5,
            purge_bars=purge_wf_bars,
            embargo_bars=embargo_wf_bars,
            periods_per_year=ppy_full,
            base_slippage_bps=5.0,
        )

        # 门禁 3：M >= 4 强制拼基准（等权基准 + 因果 TSMOM 基准 + 同轮候选/现任冠军）CPCV PBO <= 0.25
        best_rid = str(best_recipe.get("id") or "")
        peer_returns_list = [arr for rid, arr in candidate_return_series if rid != best_rid]
        benchmark_returns_list = _build_panel_benchmark_returns(
            panel,
            target_len=int(full_ret_arr.size),
            stride=full_stride,
            lookback=20,
            fee_bps=5.0,
        )
        cpcv_pbo_res = evaluate_cpcv_pbo_with_benchmarks(
            full_ret_arr,
            peer_returns_list=peer_returns_list,
            benchmark_returns_list=benchmark_returns_list,
            n_blocks=8,
            purge_bars=purge_wf_bars,
            embargo_bars=max(2, int(math.ceil(5.0 / float(full_stride)))),
            periods_per_year=ppy_full,
            max_pbo=0.25,
        )

        # 门禁 4：基于真实累加 effective_trials 的 DSR + Harvey-Liu-Zhu 多重检验门禁
        mt_n_obs = int(oos_ret_arr.size)
        if mt_n_obs >= 4:
            mt_skew, mt_kurt = _compute_return_moments(oos_ret_arr)
        else:
            mt_skew = float(cta_oos.get("skewness", 0.0) or 0.0)
            mt_kurt = float(cta_oos.get("kurtosis", 3.0) or 3.0)
        vt_sr_opt = (anti_deg_res.get("metrics") or {}).get("oos_vol_targeted_sharpe")
        if vt_sr_opt is not None and math.isfinite(float(vt_sr_opt)) and reported_sr > 0.0 and float(vt_sr_opt) > 0.0:
            mt_obs_sr = min(reported_sr, float(vt_sr_opt))
        else:
            mt_obs_sr = reported_sr

        def _multiple_testing(trials: float) -> dict[str, Any]:
            return evaluate_multiple_testing_gate(
                mt_obs_sr, n_obs=mt_n_obs, effective_trials=max(1.0, trials),
                periods_per_year=ppy_oos, skewness=mt_skew, kurtosis=mt_kurt, min_dsr_prob=0.50,
            )

        mt_gate_res = _multiple_testing(effective_trials_now)

        gate_block_reasons: list[str] = []
        if not bool(anti_deg_res.get("passed")):
            gate_block_reasons.extend([str(r) for r in (anti_deg_res.get("reason_codes") or ["ANTI_DEGENERACY_FAILED"])])
        if not (path_check.get("ok") and path_check.get("passed")):
            gate_block_reasons.extend(path_check.get("reason_codes") or ["RETURN_PATH_FAILED"])
        if not (bool(cpcv_pbo_res.get("ok")) and bool(cpcv_pbo_res.get("passed"))):
            gate_block_reasons.extend([str(r) for r in (cpcv_pbo_res.get("reason_codes") or ["CPCV_PBO_FAILED"])])
        if not (bool(mt_gate_res.get("ok")) and bool(mt_gate_res.get("passed"))):
            gate_block_reasons.extend([str(r) for r in (mt_gate_res.get("reason_codes") or ["MULTIPLE_TESTING_FAILED"])])
        if not cta_audit.get("passed_oos_gate"):
            gate_block_reasons.append("FINAL_OOS_FAILED")
        # 固定可重放候选集合，不把后来提交的配方、失败记忆或手工覆盖注回历史折。
        if incremental["status"] == "error":
            gate_block_reasons.append("INCREMENTAL_AUDIT_FAILED")
        chosen = incremental["by_recipe"].get(best_rid, {})
        kept = chosen.get("kept", [])
        chosen_blend = chosen.get("blend", 0.0)
        if best_cta.get("elite_injected_ids", []) != [f["id"] for f in kept]:
            gate_block_reasons.append("INCOMPLETE_ELITE_INJECTION")
        if len(recipe_leaderboard) != len(candidates):
            gate_block_reasons.append("INCOMPLETE_CANDIDATE_GRID")
        if best_recipe not in replay_grid:
            gate_block_reasons.append("UNREPLAYABLE_RECIPE")
        purged_wf_res = {"ok": False, "passed": False, "status": "skipped", "n_folds": 0,
                         "reason_codes": ["PRECHECK_FAILED"]}
        if not gate_block_reasons and not synthetic_data:
            try:
                purged_wf_res = evaluate_nested_walk_forward(
                    panel, replay_grid, db_market, interval, crypto_pit_wins,
                )
            except Exception as exc:
                self._record_stage_warning(stage_warnings, "nested_walk_forward", type(exc).__name__)
                purged_wf_res = {"ok": False, "passed": False, "n_folds": 0, "status": "error",
                                 "reason_codes": ["NESTED_WF_UNAVAILABLE"]}
        if not (purged_wf_res.get("ok") and purged_wf_res.get("passed") and purged_wf_res.get("n_folds") == 5):
            gate_block_reasons.extend(purged_wf_res.get("reason_codes") or ["NESTED_WF_FAILED"])
        nested_trials = int(purged_wf_res.get("trial_count", 0))
        if nested_trials and not is_idle_autopilot_rerun:
            round_trials += nested_trials
            effective_trials_now += nested_trials
            mt_gate_res = _multiple_testing(effective_trials_now)
            if not (mt_gate_res.get("ok") and mt_gate_res.get("passed")):
                gate_block_reasons.extend(mt_gate_res.get("reason_codes") or ["MULTIPLE_TESTING_FAILED"])
        all_scientific_gates_passed = len(gate_block_reasons) == 0

        scientific_gates_summary: dict[str, Any] = {
            "all_passed": all_scientific_gates_passed,
            "block_reasons": gate_block_reasons,
            "anti_degeneracy": {
                "passed": bool(anti_deg_res.get("passed")),
                "anti_degeneracy_verified": bool(anti_deg_res.get("anti_degeneracy_verified")),
                "reason_codes": list(anti_deg_res.get("reason_codes") or []),
                "metrics": dict(anti_deg_res.get("metrics") or {}),
            },
            "return_path_diagnostic": {
                "passed": bool(path_check.get("passed")),
                "reason_codes": path_check.get("reason_codes", []),
                "stress2x_sharpe": path_check.get("stitched_stress2x_sharpe"),
            },
            "purged_walk_forward": purged_wf_res,
            "cpcv_pbo": {
                "ok": bool(cpcv_pbo_res.get("ok")),
                "passed": bool(cpcv_pbo_res.get("passed")),
                "reason_codes": list(cpcv_pbo_res.get("reason_codes") or []),
                "pbo": cpcv_pbo_res.get("pbo"),
                "max_pbo": float(cpcv_pbo_res.get("max_pbo", 0.25)),
                "n_strategies": int(cpcv_pbo_res.get("n_strategies", 0)),
                "n_peers": int(cpcv_pbo_res.get("n_peers", 0)),
                "n_benchmarks": int(cpcv_pbo_res.get("n_benchmarks", 0)),
                "n_combinations": int(cpcv_pbo_res.get("n_combinations", 0)),
                "verdict": str(cpcv_pbo_res.get("verdict") or ""),
            },
            "multiple_testing": {
                "ok": bool(mt_gate_res.get("ok")),
                "passed": bool(mt_gate_res.get("passed")),
                "dsr_passed": bool(mt_gate_res.get("dsr_passed")),
                "hlz_passed": bool(mt_gate_res.get("hlz_passed")),
                "reason_codes": list(mt_gate_res.get("reason_codes") or []),
                "dsr_prob": mt_gate_res.get("dsr_prob"),
                "observed_t_stat": mt_gate_res.get("observed_t_stat"),
                "hlz_t_threshold": mt_gate_res.get("hlz_t_threshold"),
                "effective_trials": round(effective_trials_now, 4),
                "n_obs": mt_n_obs,
            },
        }

        # Pillar C: 优先执行「同域跨池」独立未见过标的池空间盲测（硬门禁）；若仓内无独立扩展池，则降级为对侧跨资产诊断参考（不误杀同域合格方案）
        opp_mkt = "crypto" if db_market == "tradfi" else "tradfi"
        cross_market_blind: dict[str, Any] = {
            "status": "pending_blind_pool",
            "source_market": db_market,
            "opposite_market": opp_mkt,
            "validation_scope": "same_domain_out_of_pool",
            "is_hard_gate": False,
            "cross_market_passed": None,
        }
        blind_recipe = dict(best_recipe, high_vol_scale=rec_hv_scale, target_vol_ann=0.30)
        blind_recipe["elite_factor_formulas"] = list(kept)
        blind_recipe["elite_blend_weight"] = chosen_blend
        try:
            src_syms = {str(s).upper() for s in panel.keys()}
            same_domain_candidates = (
                [s for s in TRADFI_BROAD_50_UNIVERSE if s.upper() not in src_syms]
                if db_market == "tradfi"
                else [s for s in CRYPTO_BROAD_36_UNIVERSE if s.upper() not in src_syms]
            )
            same_domain_panel: dict[str, list[dict[str, Any]]] = {}
            if same_domain_candidates:
                sd_loaded = load_rich_bars_many(
                    db_market,
                    same_domain_candidates,
                    interval=interval,
                    limit=limit,
                    db_path=self.warehouse_path,
                )
                same_domain_panel = {s: rows for s, rows in sd_loaded.items() if len(rows) >= 160}

            min_same_domain = 6 if db_market == "tradfi" else 4
            if len(same_domain_panel) >= min_same_domain:
                blind_out = run_cross_market_blind_validation(
                    panel,
                    same_domain_panel,
                    source_market=db_market,
                    target_market=db_market,
                    interval=interval,
                    frozen_recipe=blind_recipe,
                    validation_scope="same_domain_out_of_pool",
                )
                if blind_out.get("ok"):
                    cross_market_blind = {
                        "status": "evaluated",
                        **blind_out,
                    }
                else:
                    cross_market_blind["status"] = "error"
                    cross_market_blind["error"] = str(blind_out.get("error") or "blind_validation_not_ok")
            else:
                opp_syms = list(CRYPTO_RICH_UNIVERSE if opp_mkt == "crypto" else TRADFI_RICH_UNIVERSE)
                opp_loaded = load_rich_bars_many(opp_mkt, opp_syms, interval=interval, limit=limit, db_path=self.warehouse_path)
                opp_panel = {s: rows for s, rows in opp_loaded.items() if len(rows) >= 160}
                if len(opp_panel) >= 3:
                    scope_mode = "auto" if bool(self._config.get("cross_asset_hard_gate", True)) else "cross_asset_reference"
                    blind_out = run_cross_market_blind_validation(
                        panel,
                        opp_panel,
                        source_market=db_market,
                        target_market=opp_mkt,
                        interval=interval,
                        frozen_recipe=blind_recipe,
                        validation_scope=scope_mode,
                    )
                    if blind_out.get("ok"):
                        cross_market_blind = {
                            "status": "evaluated",
                            **blind_out,
                        }
                    else:
                        cross_market_blind["status"] = "error"
                        cross_market_blind["error"] = str(blind_out.get("error") or "blind_validation_not_ok")
        except Exception as err:
            cross_market_blind["status"] = "error"
            cross_market_blind["error"] = f"{type(err).__name__}: {err}"

        # 受控配方冠军裁决（反退化 + 5折Purged WF + M>=4 CPCV/PBO + DSR/HLZ + 空间盲测联合裁决；全过仅授 BACKTEST_SURVIVOR）
        promoted = False
        evo_verdict = "保持现任冠军"
        cand_sr = float(cta_oos.get("sharpe", 0.0))
        cand_dd = float(cta_oos.get("max_drawdown_pct", 99.0))
        cand_ret = float(cta_oos.get("total_return_pct", 0.0))
        cand_oos_dsr = float(mt_gate_res.get("dsr_prob") if mt_gate_res.get("ok") else cta_oos.get("dsr_prob", 0.0))
        cand_full_dsr = float(cta_full.get("dsr_prob", 0.0))
        cand_fp = _recipe_fingerprint(best_recipe, primary_market, interval)
        cumulative_trials_now = base_trials + round_trials

        with self._lock:
            self._evolution["generation"] = int(self._evolution.get("generation", 0)) + 1
            self._evolution["cumulative_trials"] = cumulative_trials_now
            self._evolution["effective_trials"] = effective_trials_now
            if data_snapshot_id:
                snap_map = dict(self._evolution.get("last_data_snapshot_ids") or {})
                snap_map[evo_key] = str(data_snapshot_id)
                self._evolution["last_data_snapshot_ids"] = snap_map
            gen_now = self._evolution["generation"]
            blind_failed = (
                cross_market_blind.get("status") == "evaluated"
                and bool(cross_market_blind.get("is_hard_gate", False))
                and cross_market_blind.get("cross_market_passed") is False
            )
            blind_unverified = (
                cross_market_blind.get("status") != "evaluated"
                or (
                    bool(cross_market_blind.get("is_hard_gate", False))
                    and cross_market_blind.get("cross_market_passed") is not True
                )
            )
            if blind_failed:
                promoted = False
                fps = list(self._evolution.get("failed_fingerprints") or [])
                if cand_fp not in fps:
                    fps.append(cand_fp)
                    self._evolution["failed_fingerprints"] = fps[-80:]
                if cross_market_blind.get("validation_scope") == "same_domain_out_of_pool":
                    evo_verdict = f"同域跨池空间盲测失败（{db_market.upper()} 独立标的池崩溃），疑似局部过拟合，拒绝晋级"
                else:
                    evo_verdict = f"跨市场空间盲测失败（{db_market.upper()}→{opp_mkt.upper()} 崩溃），疑似单市场过拟合，拒绝晋级"
            elif blind_unverified:
                promoted = False
                evo_verdict = (
                    f"空间盲测未完成（status={cross_market_blind.get('status')}），Fail-Closed 禁止晋级 BACKTEST_SURVIVOR"
                )
            elif not all_scientific_gates_passed:
                promoted = False
                if cand_fp != (cur_champ.get("fingerprint") if cur_champ else ""):
                    fps = list(self._evolution.get("failed_fingerprints") or [])
                    if cand_fp not in fps:
                        fps.append(cand_fp)
                        self._evolution["failed_fingerprints"] = fps[-80:]
                evo_verdict = (
                    f"科学硬门禁拦截 ({', '.join(gate_block_reasons[:3])} · "
                    f"Gen #{gen_now} · 累计有效试验 {effective_trials_now:.1f})"
                )
            elif cur_champ is None:
                promoted = True
                evo_verdict = (
                    f"授予 BACKTEST_SURVIVOR 初代基准 (Gen #{gen_now} · OOS SR {cand_sr:.2f} · "
                    f"PBO {float(cpcv_pbo_res.get('pbo', 0.0)):.2f} · DSR {cand_oos_dsr:.2f})"
                )
            else:
                ref_sr = (
                    incumbent_same_win["oos_sharpe"]
                    if incumbent_same_win is not None
                    else float(cur_champ.get("oos_sharpe", -9.0))
                )
                ref_dd = (
                    incumbent_same_win["oos_max_dd_pct"]
                    if incumbent_same_win is not None
                    else float(cur_champ.get("oos_max_dd_pct", 99.0))
                )
                same_recipe = bool(incumbent_id and best_recipe.get("id") == incumbent_id)
                if (
                    (not same_recipe)
                    and cand_sr > 0.0
                    and cand_sr > ref_sr + 0.05
                    and cand_dd <= ref_dd + 1.5
                ):
                    promoted = True
                    evo_verdict = (
                        f"授予 BACKTEST_SURVIVOR 新王晋级 (Gen #{gen_now} · 同窗 OOS SR {ref_sr:.2f} → {cand_sr:.2f} · "
                        f"PBO {float(cpcv_pbo_res.get('pbo', 0.0)):.2f} · DSR {cand_oos_dsr:.2f})"
                    )
                else:
                    evo_verdict = f"未击败现任冠军 (累计有效试验 {effective_trials_now:.1f})"

            if synthetic_data:
                promoted = False
                if all_scientific_gates_passed:
                    evo_verdict = "合成演示数据不参与冠军晋级（请先同步真实 DuckDB 富数据仓后再赛马）"
                else:
                    evo_verdict = (
                        f"合成演示数据不参与冠军晋级 · 同时触发科学硬门禁拦截 "
                        f"({', '.join(gate_block_reasons[:3])} · Gen #{gen_now} · 累计有效试验 {effective_trials_now:.1f})"
                    )
            if promoted:
                eff_full_dsr = max(cand_full_dsr, cand_oos_dsr)
                champ_rec = {
                    "market": primary_market,
                    "interval": interval,
                    "generation": gen_now,
                    "cumulative_trials": cumulative_trials_now,
                    "effective_trials": effective_trials_now,
                    "data_snapshot_id": data_snapshot_id,
                    "promoted_utc": _utc_now_iso(),
                    "fingerprint": cand_fp,
                    "promotion_tier": "BACKTEST_SURVIVOR",
                    "anti_degeneracy_verified": True,
                    "live_execution_enabled": False,
                    "recipe": dict(blind_recipe),
                    "oos_sharpe": round(cand_sr, 3),
                    "oos_return_pct": round(cand_ret, 2),
                    "oos_max_dd_pct": round(cand_dd, 2),
                    "oos_dsr_prob": round(cand_oos_dsr, 3),
                    "dsr_prob": round(cand_oos_dsr, 3),
                    "full_dsr_prob": round(eff_full_dsr, 3),
                    "purged_wf_median_sharpe": purged_wf_res.get("median_fold_sharpe"),
                    "purged_wf_stress2x_sharpe": purged_wf_res.get("stitched_stress2x_sharpe"),
                    "cpcv_pbo": cpcv_pbo_res.get("pbo"),
                    "observed_t_stat": mt_gate_res.get("observed_t_stat"),
                    "hlz_t_threshold": mt_gate_res.get("hlz_t_threshold"),
                    "cross_market_passed": cross_market_blind.get("cross_market_passed"),
                }
                self._evolution.setdefault("champions", {})[evo_key] = champ_rec
                promos = list(self._evolution.get("promotions") or [])
                promos.append({
                    "gen": gen_now,
                    "market": primary_market,
                    "recipe_cn": best_recipe["label_cn"],
                    "promotion_tier": "BACKTEST_SURVIVOR",
                    "oos_sharpe": round(cand_sr, 2),
                    "utc": champ_rec["promoted_utc"],
                })
                self._evolution["promotions"] = promos[-20:]
                cur_champ = champ_rec

        s6_ms = int((time.time() - s6_t0) * 1000)
        self._set_stage(
            "cta_opt",
            "done",
            f"最优：{best_recipe['label_cn']} · 20% 盲测 {cand_ret:+.2f}% (Sharpe {cand_sr:.2f} · 死区跳过 {bridge.get('band_skipped_trades', 0)} 次 · {evo_verdict})",
            s6_ms,
        )

        # --------------------------------------------------------------
        # Stage 7: AI 科研审稿官总评 + 过审方案生成待人工审批研究提案
        # --------------------------------------------------------------
        s7_t0 = time.time()
        self._set_stage("llm_audit", "running", "LLM大模型科研审稿官汇总 6 步真实数据出具总评与红队审讯报告…")
        diag = run_llm_diagnose_service(
            {
                "market": primary_market,
                "interval": interval,
                "data_richness": rich_info,
                "data_synthetic": synthetic_data,
                "cumulative_trials": cumulative_trials_now,
                "effective_trials": effective_trials_now,
                "scientific_validation_gates": scientific_gates_summary,
                "cross_market_blind": cross_market_blind if cross_market_blind.get("status") == "evaluated" else None,
                "cross_sectional_summary": (best_cs.get("summary") or {}),
                "cta_summary": best_cta,
                "factor_summary": (best_factor_eval.get("metrics") or {}),
            },
            runtime_config_path=self.runtime_config_path,
            secrets_path=self.secrets_path,
            use_llm=use_llm,
        )
        llm_report = diag.get("report") or {}
        grade = str(llm_report.get("grade") or "CAUTION")

        # 闭环 ② 回写：若 LLM 审稿官输出了合法受控实验指令，自动排队至下一轮 Stage 6 参与公平 80/20 赛马
        next_llm_directive = llm_report.get("next_experiment_directive")
        if isinstance(next_llm_directive, dict) and next_llm_directive.get("id"):
            with self._lock:
                self._evolution["pending_llm_experiment"] = dict(next_llm_directive)

        # 严守铁律：仅当通过 20% 盲测门禁、四重科学硬门禁全过且 AI 审稿 PASS 时，才推一条待人工审批的研究提案（绝不自动实盘下单）
        effective_oos_gate_passed = (all_scientific_gates_passed and not synthetic_data
                                     and not blind_failed and not blind_unverified)
        proposal_created: dict[str, Any] | None = None
        if auto_propose and effective_oos_gate_passed and grade == "PASS":
            allocs = best_cta.get("latest_sim_allocation") or []
            if allocs:
                top_pos = allocs[0]
                try:
                    from quant_system.agent_bridge.proposal_queue import ProposalQueue

                    pq = ProposalQueue(path=self.proposals_path)
                    proposal_created = pq.create(
                        actor="agent:research_ai_dispatcher",
                        venue="schwab" if db_market == "tradfi" else "binance",
                        symbol=str(top_pos["symbol"]),
                        side="BUY" if top_pos["side"] == "LONG" else "SELL",
                        notional_usd=200.0,
                        rationale=(
                            f"AI中央调度台[{run_id}] 过审方案({best_recipe['label_cn']})："
                            f"20% OOS Sharpe {cta_oos.get('sharpe', 0):.2f}, MaxDD -{cta_oos.get('max_drawdown_pct', 0):.2f}%, "
                            f"体制={reg_meta['label_cn']}，待人工审批。"
                        ),
                    )
                except Exception:
                    proposal_created = None

        # 可选：若开启「过审自动影跑同步」且非合成数据且四重科学硬门禁全过，才允许送入平行影子竞技场（绝不放行退化策略，绝不触碰实盘下单）
        shadow_synced = False
        arena_enrolled: dict[str, Any] | None = None
        if (
            bool(self._config.get("auto_shadow_sync", False))
            and effective_oos_gate_passed
        ):
            try:
                from quant_system.research_os.shadow_paper_bridge import get_shadow_paper_bridge

                sb = get_shadow_paper_bridge(base_dir=self.base_dir, warehouse_path=self.warehouse_path)
                flat_recipe_payload = {
                    **blind_recipe,
                    "recipe_id": str(best_recipe.get("id") or "custom_math_cta"),
                    "fingerprint": cand_fp,
                    "market": primary_market,
                    "interval": interval,
                    "high_vol_scale": rec_hv_scale,
                    "expected_oos_return_pct": float(cta_oos.get("total_return_pct", 0.0)),
                    "expected_oos_sharpe": float(cta_oos.get("sharpe", 0.0)),
                    "promotion_tier": "BACKTEST_SURVIVOR" if promoted else "OOS_CANDIDATE",
                    "anti_degeneracy_verified": bool(anti_deg_res.get("passed")),
                    "source": "ai_asymmetric_autopilot",
                }
                if hasattr(sb, "enroll_arena_challenger"):
                    arena_enrolled = sb.enroll_arena_challenger(flat_recipe_payload)
                if hasattr(sb, "deploy_recipe"):
                    deploy_res = sb.deploy_recipe(flat_recipe_payload)
                    shadow_synced = bool(deploy_res.get("ok")) or bool((arena_enrolled or {}).get("ok"))
                else:
                    shadow_synced = bool((arena_enrolled or {}).get("ok"))
            except Exception:
                shadow_synced = False

        plain_brief = build_plain_language_brief(
            market=primary_market,
            regime_label_cn=reg_meta["label_cn"],
            regime_key=cur_regime,
            rec_hv_scale=rec_hv_scale,
            top_longs=top_longs,
            asymmetric=dict(asymmetric_res, approved_blend=chosen_blend),
            cta_recipe_cn=best_recipe["label_cn"],
            cta_oos_sharpe=float(cta_oos.get("sharpe", 0.0)),
            cta_oos_ret_pct=float(cta_oos.get("total_return_pct", 0.0)),
            passed_oos_gate=effective_oos_gate_passed,
            synthetic_data=synthetic_data,
            shadow_synced=shadow_synced,
        )

        s7_ms = int((time.time() - s7_t0) * 1000)
        self._set_stage(
            "llm_audit",
            "done",
            f"总评 {grade} ({diag.get('mode', 'rules')})"
            + (f" · 已推提案 {proposal_created['proposal_id']}" if proposal_created else " · 未达实盘提案门禁（保持观察）"),
            s7_ms,
        )

        total_sec = round(time.time() - t_start, 2)
        finished_iso = _utc_now_iso()

        with self._lock:
            stages_snapshot = list(self._active_run["stages"]) if self._active_run else []
            if self._active_run:
                self._active_run["finished_utc"] = finished_iso
                self._active_run["elapsed_sec"] = total_sec

        report = {
            "ok": True,
            "run_id": run_id,
            "trigger": trigger,
            "market": primary_market,
            "market_mode": market_mode,
            "interval": interval,
            "resolved_domain_profile": resolved_domain_profile,
            "anchor_symbol": anchor_sym,
            "data_snapshot_id": data_snapshot_id,
            "started_utc": self._active_run["started_utc"] if self._active_run else finished_iso,
            "finished_utc": finished_iso,
            "elapsed_sec": total_sec,
            "stages": stages_snapshot,
            "warehouse": {
                "richness_level": rich_info.get("level", "L1_NAKED_OHLCV"),
                "richness_label_cn": rich_info.get("label_cn", ""),
                "source": str(panel_meta.get("source") or ""),
                "data_snapshot_id": data_snapshot_id,
                "data_integrity_audit": integrity_audit,
                "synthetic": synthetic_data,
                "universe_size": len(panel),
                "bar_count": rich_info.get("bar_count", len(anchor_bars)),
                "auto_synced": synced_flag,
            },
            "cross_sectional": {
                "leader": cs_leader,
                "top_longs": top_longs,
                "board": cs_board[:4],
                **({"error": cs_error} if cs_error else {}),
            },
            "footprint": {
                "ok": bool(fp_res.get("ok")),
                "symbol": anchor_sym,
                "source": fp_res.get("source", ""),
                "va_direction": vm.get("direction", "overlap"),
                "va_label_cn": vm.get("label_cn", "--"),
                "poc_shift_bps": vm.get("poc_shift_bps", 0.0),
                "stop_sweep_count": len(sweeps),
            },
            "factor_tree": {
                "tree_combo_oos_rank_ic": tree_res.get("tree_combo_oos_rank_ic", 0.0),
                "nonlinear_gain": tree_res.get("nonlinear_gain", 0.0),
                "pruned_redundant_pairs": pruned_pairs,
                "kept_formulas": kept_formulas,
                "auto_saved_count": auto_saved_count,
            },
            "regime": {
                "current_regime": cur_regime,
                "label_cn": reg_meta["label_cn"],
                "color": reg_meta["color"],
                "confidence_pct": round(float(hmm_prob_val) * 100.0, 1),
                "current_prob": round(float(hmm_prob_val), 4),
                "causal_mode": bool(hmm_res.get("causal_mode", False)),
                "train_end_idx": int(hmm_res.get("train_end_idx", oos_split)),
                "recommended_high_vol_scale": rec_hv_scale,
            },
            "cta_optimization": {
                "selected_recipe": dict(blind_recipe),
                "incremental_audit": incremental,
                "elite_injected_ids": best_cta.get("elite_injected_ids", []),
                "leaderboard": recipe_leaderboard,
                "passed_oos_gate": effective_oos_gate_passed,
                "cta_audit_passed_oos_gate": bool(cta_audit.get("passed_oos_gate")),
                "verdict_cn": cta_audit.get("verdict_cn", ""),
                "oos_return_pct": float(cta_oos.get("total_return_pct", 0.0)),
                "oos_sharpe": float(cta_oos.get("sharpe", 0.0)),
                "oos_max_dd_pct": float(cta_oos.get("max_drawdown_pct", 0.0)),
                "bridge_dd_reduction_pct": float(bridge.get("dd_reduction_by_bridge_pct", 0.0)),
                "bridge_turnover_reduction_pct": float(bridge.get("turnover_reduction_by_bridge_pct", 0.0)),
                "band_skipped_trades": int(bridge.get("band_skipped_trades", 0)),
                "portfolio_risk_layer": best_cta.get("portfolio_risk_layer") or {},
                "orthogonal_carry_attribution": best_cta.get("orthogonal_carry_attribution") or {},
                "execution_optimization": best_cta.get("execution_optimization") or {},
                "latest_sim_allocation": (best_cta.get("latest_sim_allocation") or [])[:6],
                "scientific_validation_gates": scientific_gates_summary,
            },
            "evolution": {
                "generation": self._evolution.get("generation", 1),
                "cumulative_trials": self._evolution.get("cumulative_trials", 0),
                "effective_trials": self._evolution.get("effective_trials", 0.0),
                "promoted": promoted,
                "promotion_tier": "BACKTEST_SURVIVOR" if promoted else "REJECTED",
                "anti_degeneracy_verified": bool(anti_deg_res.get("passed")),
                "live_execution_enabled": False,
                "verdict_cn": evo_verdict,
                "skipped_failed_candidates": 0,
                "failed_memory_size": len(self._evolution.get("failed_fingerprints") or []),
                "cross_market_blind": cross_market_blind,
                "champion": cur_champ,
                "scientific_gate_reasons": gate_block_reasons,
                "dethroned_degenerate_incumbent": bool(self._evolution.get("dethroned_degenerate_incumbent", False)),
                "dethroned_legacy_champions_count": len(self._evolution.get("dethroned_legacy_champions") or []),
                "legacy_champion_audit": {
                    "total_audited": int(legacy_audit_res.get("total_audited", 0)),
                    "kept_count": int(legacy_audit_res.get("kept_count", 0)),
                    "dethroned_count": int(legacy_audit_res.get("dethroned_count", 0)),
                },
                "arena_enrolled": arena_enrolled,
                "llm_directive_tested_this_round": llm_dir_tested,
                "llm_experiments_tested_total": int(self._evolution.get("llm_experiments_tested") or 0),
            },
            "alt_factors": alt_overlay,
            "asymmetric_dispatch": asymmetric_res,
            "plain_brief": plain_brief,
            "stage_warnings": stage_warnings,
            "ai_audit": {
                "mode": diag.get("mode", "rules"),
                "provider": diag.get("provider", ""),
                "model": diag.get("model", ""),
                "grade": grade,
                "headline": llm_report.get("headline", ""),
                "headline_en": llm_report.get("headline_en", ""),
                "next_math_hypotheses": (llm_report.get("next_math_hypotheses") or [])[:4],
                "next_math_hypotheses_en": (llm_report.get("next_math_hypotheses_en") or [])[:4],
                "next_experiment_directive": next_llm_directive if isinstance(next_llm_directive, dict) else None,
                "red_team_interrogation": llm_report.get("red_team_interrogation") or [],
                "audit_governance": llm_report.get("audit_governance") or {},
                "proposal": proposal_created,
            },
        }

        hist_entry = {
            "run_id": run_id,
            "finished_utc": finished_iso,
            "elapsed_sec": total_sec,
            "market": primary_market,
            "interval": interval,
            "trigger": trigger,
            "richness_level": rich_info.get("level", ""),
            "recipe_id": best_recipe.get("id", ""),
            "recipe_cn": best_recipe["label_cn"],
            "recipe_en": best_recipe.get("label_en", best_recipe.get("id", "")),
            "oos_return_pct": float(cta_oos.get("total_return_pct", 0.0)),
            "oos_sharpe": float(cta_oos.get("sharpe", 0.0)),
            "grade": grade,
            "passed_oos_gate": effective_oos_gate_passed,
        }

        with self._lock:
            self._latest_report = report
            self._history.append(hist_entry)
            self._history = self._history[-20:]
        self._save_state()
        return report


_DISPATCHERS_LOCK = threading.Lock()
_DISPATCHERS: dict[str, ResearchCentralDispatcher] = {}


def get_research_dispatcher(
    *,
    base_dir: Path | None = None,
    warehouse_path: Path | None = None,
    saved_runs_path: Path | None = None,
    saved_runs_lock: Path | None = None,
    runtime_config_path: Path | None = None,
    secrets_path: Path | None = None,
) -> ResearchCentralDispatcher:
    root = Path(base_dir) if base_dir is not None else (RUNTIME / "research_os")
    key = str(root.resolve())
    with _DISPATCHERS_LOCK:
        inst = _DISPATCHERS.get(key)
        if inst is None:
            inst = ResearchCentralDispatcher(
                base_dir=root,
                warehouse_path=warehouse_path or (root / "market_warehouse.duckdb"),
                saved_runs_path=saved_runs_path or (root / "saved_factor_runs.json"),
                saved_runs_lock=saved_runs_lock or (root / "saved_factor_runs.lock"),
                runtime_config_path=runtime_config_path,
                secrets_path=secrets_path,
            )
            if inst._config.get("auto_enabled"):
                inst.start_daemon()
            _DISPATCHERS[key] = inst
        return inst
